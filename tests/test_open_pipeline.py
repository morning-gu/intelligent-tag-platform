import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from tagplatform.capabilities.embed.embedding import MockEmbedder
from tagplatform.capabilities.llm.mock import MockLLMClient
from tagplatform.services.eval.open_review import review_movie_tags
from tagplatform.services.generation.base import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.open import clustering, pipeline
from tagplatform.services.generation.open.mount import mount
from tagplatform.services.generation.open.types import (
    AlignmentResult,
    OpenCandidate,
    PipelineAudit,
)
from tagplatform.services.tags.library import DIR_DYNAMIC, Directory, TagDef, TagLibrary
from tagplatform.services.tags.open_scoring import Target
from tagplatform.settings import Settings


def candidate(key, name, source, level="content", target=None):
    private = source == "web_derived"
    return OpenCandidate(
        key,
        name,
        "词义",
        None if private else "secret",
        "热梗" if private else "主题",
        "定义",
        ("scene_001",),
        "生成侧提示",
        source,
        level,
        target or Target("content", "asset"),
    )


def make_spec(film, quota=10):
    film.content.scenes.append(film.content.scenes[0].model_copy(update={"scene_id": "second"}))
    lib = TagLibrary(
        [Directory("secret", "主题", DIR_DYNAMIC)],
        [TagDef("hit", "secret", "片名梗", description="库义")],
    )
    return GenerationSpec(
        "task", "asset", film, GenerationPolicy(max_tags_per_dir=quota), "", "run", library=lib
    )


@pytest.mark.parametrize(
    "method",
    [clustering.kmeans, clustering.agglomerative_cosine_average, clustering.hdbscan_cosine],
)
def test_representatives(method):
    rows = [candidate(str(i), str(i), "stage1") for i in range(6)]
    samples = [r.candidate_id for r in rows]
    audit, dropped = {}, []
    vectors = SimpleNamespace(embed=lambda names, role: [[1, 0]] * 3 + [[0, 1]] * 3)
    selected, cache = clustering.select_representatives(
        rows, samples, vectors, 6, 1, audit, dropped, method
    )
    assert [r.candidate_id for r in selected] == ["0", "3"]
    assert len(cache) == 6 and len(dropped) == 4
    assert all(d["cluster_size"] == 3 and d["representative_tag"] in {"0", "3"} for d in dropped)
    selected, _ = clustering.select_representatives(
        rows[:2], samples[:2], MockEmbedder(), 6, 1, audit, dropped, method
    )
    assert selected == []
    if method is clustering.hdbscan_cosine:
        assert audit["clusters"] == []
        assert audit["noise_by_candidate"] == {"0": 1, "1": 1}


@pytest.mark.parametrize(
    "method",
    [clustering.kmeans, clustering.agglomerative_cosine_average, clustering.hdbscan_cosine],
)
def test_cluster_uses_scene_occurrences_and_returns_unique_candidates(method):
    frequent = replace(candidate("a", "科幻", "stage1"), scenes=("s1", "s2", "s3"))
    rare = replace(candidate("b", "军事", "stage1"), scenes=("s1", "s2"))
    audit, dropped = {}, []

    def embed(names, role):
        assert names == ["科幻", "军事"] and role == "query"
        return [[1, 0], [0, 1]]

    selected, _ = clustering.select_representatives(
        [frequent, rare], ["a", "b", "a", "b", "a"],
        SimpleNamespace(embed=embed), 3, 5, audit, dropped, method
    )
    assert selected == [frequent]
    assert [d["candidate_id"] for d in dropped] == ["b"]
    assert audit["input"] == 5 and audit["candidate_count"] == 2
    if method is clustering.kmeans:
        assert audit["parameters"] == {"target": 5, "k": 2, "unique_vectors": 2}
    if method is clustering.hdbscan_cosine:
        assert audit["noise_by_candidate"] == {"b": 2}
        assert len(audit["clusters"]) == 1
        assert dropped[0]["noise_samples"] == 2
        assert "representative" not in dropped[0] and "cluster_size" not in dropped[0]
    group = next(g for g in audit["clusters"] if g["representative"] == "a")
    assert group["members"] == ["a"] and group["size"] == 3
    assert "scene_ids" not in group


def test_hdbscan_allows_one_dense_group_but_rejects_diffuse_root():
    import numpy as np

    labels, _, _ = clustering.hdbscan_cosine(np.eye(3), 1)
    assert list(labels) == [-1, -1, -1]
    vectors = np.array([[1, 0], [1, 0.02], [1, -0.02], [0, 1]], dtype=float)
    labels, _, params = clustering.hdbscan_cosine(vectors, 1)
    assert list(labels) == [0, 0, 0, -1]
    assert params["max_reachability"] == 0.25
    # select_representatives 缺省应走 hdbscan_cosine
    rows = [candidate(str(i), str(i), "stage1") for i in range(4)]
    audit, dropped = {}, []
    selected, _ = clustering.select_representatives(
        rows, [r.candidate_id for r in rows], SimpleNamespace(embed=lambda names, role: vectors), 4, 1, audit, dropped
    )
    assert audit["algorithm"] == "hdbscan_cosine"
    assert [r.candidate_id for r in selected] == ["0"]
    assert audit["noise_by_candidate"] == {"3": 1}


def test_hdbscan_preserves_separate_stable_groups_within_distance_limit():
    import numpy as np

    angles = np.deg2rad([0, 1, 2, 15, 16, 17])
    vectors = np.column_stack((np.cos(angles), np.sin(angles)))
    labels, distances, _ = clustering.hdbscan_cosine(vectors, 1)
    assert distances.max() < 0.25
    assert list(labels) == [0, 0, 0, 1, 1, 1]


def test_noise_does_not_count_toward_cluster_or_hide_membership():
    import numpy as np

    def mixed(vectors, target):
        return np.array([-1, 0, 0, 0, -1, -1, -1]), np.array([0, 0, 1, 1, 0, 0, 0]), {}

    rows = [candidate(k, k, "stage1") for k in "abc"]
    audit, dropped = {}, []
    selected, _ = clustering.select_representatives(
        rows, list("babbccc"), MockEmbedder(), 3, 1, audit, dropped, mixed
    )
    assert selected == rows[:1]
    assert audit["noise_by_candidate"] == {"b": 1, "c": 3}
    assert dropped[0]["representative"] == "a" and dropped[0]["cluster_size"] == 3
    assert dropped[1]["noise_samples"] == 3 and dropped[1]["why"] == "未归入有效簇"


def test_mount_quota_orders_by_value_semantics_relevance_then_similarity(content_fixture):
    spec = make_spec(content_fixture, quota=4)
    scores = [
        # 候选、价值、语义准确性、内容相关性、库相似度
        ("相似度高", 4.5, 4, 4, 0.3),
        ("相似度低", 4.5, 4, 4, 0.1),
        ("相关性高", 4.5, 4, 5, 0.4),
        ("语义高", 4.5, 5, 4, 0.5),
        ("价值高", 5.0, 4, 4, 0.6),
    ]
    common = []
    verdicts = {}
    matches = {}
    for key, value, semantics, relevance, similarity in scores:
        common.append(candidate(key, key, "stage2"))
        verdicts[key] = SimpleNamespace(
            value=value, semantics=semantics, relevance=relevance,
            evidence_scene_ids=("second",), relevance_reason="取证",
            semantics_reason="语义依据",
            value_scores={},
            value_reasons={},
            score_pass=True,
            score_reason="达标",
        )
        matches[key] = AlignmentResult("new", similarity)
    audit = PipelineAudit("asset", "task", "m", "j", library=dict(size=1, truncated=[]))

    output = mount(spec, common, [], verdicts, matches, audit)

    assert [tag.tag_name for tag in output] == ["价值高", "语义高", "相关性高", "相似度低"]
    assert audit.library["truncated"] == ["相似度高"]


def test_replacement_and_limits(content_fixture):
    spec = make_spec(content_fixture, quota=1)
    common = [
        candidate("a", "原词", "stage2"),
        candidate("b", "别名", "web_generic"),
        candidate("c", "超额", "stage1"),
    ]
    private = [
        candidate("d", "片名梗", "web_derived", "scene"),
        candidate("e", "片名梗！", "web_derived", "scene"),
        candidate("f", "超额", "web_derived"),
    ]
    rows = common + private
    hit = AlignmentResult("suspect", 0.9, "hit", "片名梗", "secret", True)
    verdicts = {
        r.candidate_id: SimpleNamespace(
            value=5 - i * 0.1,
            relevance=5,
            relevance_reason="取证",
            semantics=5,
            semantics_reason="语义",
            value_scores={},
            value_reasons={},
            score_pass=True,
            score_reason="通过",
            evidence_scene_ids=("second", spec.content.content.scenes[0].scene_id),
        )
        for i, r in enumerate(rows)
    }
    audit = PipelineAudit("a", "t", "m", "j", library=dict(size=1, truncated=[]))
    output = mount(
        spec,
        common,
        private,
        verdicts,
        dict(a=hit, b=hit, c=AlignmentResult("new", 0)),
        audit,
    )
    assert [t.tag_name for t in output] == ["片名梗", "片名梗！", "超额"]
    assert output[0].candidate_sources == ["stage2"]
    assert output[1].target_id == "second" and output[1].dir_id is None
    assert output[2].candidate_description == "词义"
    assert audit.library["truncated"] == ["c"]
    assert audit.dropped[-1]["kept"] == "a"
    assert audit.dropped[0]["kept_tag"] == "片名梗"


def test_open_mount_passes_review_projection_to_produced_tag(content_fixture):
    spec = make_spec(content_fixture)
    common = [candidate("a", "新词", "stage1")]
    verdict = SimpleNamespace(
        relevance=4,
        relevance_reason="相关",
        semantics=4,
        semantics_reason="语义",
        value=3.8,
        value_scores={"presentation": 4, "search": 4},
        value_reasons={"presentation": "呈现", "search": "搜索"},
        score_pass=True,
        score_reason="达标",
        evidence_scene_ids=("scene_001",),
    )
    audit = PipelineAudit("a", "t", "m", "j", library=dict(size=0, truncated=[]))
    tag, = mount(spec, common, [], {"a": verdict}, {"a": AlignmentResult("new", 0)}, audit)
    assert tag.content_relevance_score == 4
    assert tag.content_relevance_reason == "相关"
    assert tag.semantic_quality_score == 4
    assert tag.semantic_quality_reason == "语义"
    assert tag.tag_value_score == 3.8
    assert tag.quality_passed is True
    assert tag.quality_decision_reason == "达标"


@pytest.mark.parametrize("small", [False, True])
def test_stage2_sees_all_merged_tags_but_judge_never_backfills(tmp_path, content_fixture, small):
    spec = make_spec(content_fixture)
    n_scenes = len(spec.content.content.scenes)
    cfg = Settings(use_mock_llm=True, open_library_enabled=False, mtg_modalities="script")
    calls = []

    class Model(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            response = super().complete(messages, run_id)
            if ":stage1:" in run_id:
                tags = json.loads(response.content)["tags"]
                # 重复的同场同名记录不贡献样本。
                tags = [t for t in tags if not small or t["tag"] == "情感张力"]
                response.content = json.dumps({"tags": [tags[0], *tags]})
            elif ":stage2:" in run_id:
                context = messages[-1]["content"]
                assert context.count("情感张力（来源场景：") == 1
                assert "、second）" in context
                assert ("人物冲突（来源场景：" in context) == (not small)
                response.content = '{"tags":[]}'
            elif ":judge:" in run_id:
                data = json.loads(response.content)
                # 三轮评分：语义/价值质量轮按候选编号 id 键返回且无相关性，
                # 只有相关性轮行携带 tag，统计后压分淘汰。
                calls.extend(r["tag"] for r in data["reviews"] if "tag" in r)
                for review in data["reviews"]:
                    if "relevance" in review:
                        review["relevance"]["score"] = 1
                response.content = json.dumps(data)
            return response

    embedder = SimpleNamespace(embed=lambda names, role="query": [[1.0, 0.0]] * len(names))
    assert pipeline.run_open_generation(
        spec, Model(), embedder, settings=cfg, report_dir=tmp_path
    ) == []
    audit = json.loads((tmp_path / "asset.json").read_text(encoding="utf8"))
    assert audit["clustering"]["algorithm"] == "hdbscan_cosine"
    # 候选 = 每场景 3 个 mock 名(small 只留情感张力)× 跨场景同名合并
    assert audit["clustering"]["input"] == ((1 if small else 3) * n_scenes)
    # 两场景夹具下 small 也产出 1 个合并代表进 judge(旧单场景行为是 0)
    assert len(calls) == len(audit["judge"]["input_ids"]) == 1
    assert [d["stage"] for d in audit["dropped"]] == (
        ["judge"] if small else ["clustering", "clustering", "judge"]
    )


def test_judge_mount_and_blind_review(tmp_path, content_fixture, monkeypatch):
    class Web:
        def __init__(self, *args):
            self.audit = {}

        async def collect_async(self, dropped):
            return [
                candidate("g", "通用热词", "web_generic"),
                candidate("w", "全片梗", "web_derived"),
                candidate("s", "场景梗", "web_derived", "scene"),
            ]

    monkeypatch.setattr(pipeline, "WebSearch", Web)
    spec = make_spec(content_fixture)
    cfg = Settings(use_mock_llm=True, open_library_enabled=False, mtg_modalities="script")
    tags = pipeline.run_open_generation(
        spec, MockLLMClient(), MockEmbedder(), settings=cfg, report_dir=tmp_path
    )
    audit = json.loads((tmp_path / "asset.json").read_text(encoding="utf8"))
    verdicts = audit["judge"]["verdicts"]
    assert {
        (r["candidate_sources"][0], verdicts[r["candidate_id"]]["level"], r["target_type"])
        for r in audit["accepted"]
    } == {
        ("stage1", "content", "content"),
        ("stage2", "content", "content"),
        ("web_generic", "content", "content"),
        ("web_derived", "content", "content"),
        ("web_derived", "scene", "scene"),
    }
    assert len(tags) == 7
    scene_id = next(t.target_id for t in tags if t.target_type == "scene")

    class OnlyOneScene(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            assert all(
                word not in str(messages)
                for word in ("secret", "生成侧提示", "web_derived", "stage1")
            )
            response = super().complete(messages, run_id)
            # 相关性轮行携带 relevance；质量轮（语义/价值）按编号键返回无此键。
            payload = json.loads(response.content)
            for r in payload["reviews"]:
                if "relevance" in r:
                    r["relevance"]["reason"] = scene_id
            response.content = json.dumps(payload)
            return response

    rows = [
        dict(
            name=t.tag_name,
            desc=t.candidate_description,
            target_type=t.target_type,
            target_id=t.target_id,
            reason="生成侧提示",
            judge_reference={"score": 5},
            candidate_sources=t.candidate_sources,
        )
        for t in tags
    ]
    answers = review_movie_tags(
        OnlyOneScene(), spec.content, rows, run_id="blind", modalities={"script"}
    )
    assert [a["pass"] for a in answers] == [r["target_type"] == "scene" for r in rows]
    assert all(a["evidence_scene_ids"] == [scene_id] for a in answers)


def test_semantic_groups_and_verify(content_fixture):
    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.services.generation.open.align import align
    from tagplatform.services.generation.open.dedup import deduplicate

    spec = make_spec(content_fixture)
    rows = [
        candidate("a", "片名梗重现", "stage1"),
        candidate("b", "片 名 梗 重 现", "stage2"),
        candidate("c", "片名玩笑", "web_generic"),
        candidate("d", "片名双关", "stage2"),
    ]

    class Model:
        def complete(self, messages, run_id, json_mode=True):
            text = messages[-1]["content"]
            assert "secret" not in text and "生成侧提示" not in text
            if "semantic_dedup" in run_id:
                assert "片 名 梗" not in text
                data = {"groups": [["片名玩笑", "片名双关"], ["片名梗重现", "片名玩笑"]]}
            else:
                assert "- 候选标签：片名梗重现" in text and "已有标签：片名梗" in text
                data = {"results": [{"candidate": "片名梗重现", "same": True}]}
            return LLMResponse(json.dumps(data), {}, {}, True)

    verdicts = {
        r.candidate_id: SimpleNamespace(relevance=5, semantics=4, value=5 - i * 0.2)
        for i, r in enumerate(rows)
    }
    unique = deduplicate(spec, Model(), rows, verdicts, {}, [])
    assert unique == rows[:1] and unique[0].source == "stage1"
    cfg = Settings(
        open_library_enabled=True,
        open_library_verify_enabled=True,
        open_library_replace_enabled=True,
    )
    audit = {}
    match = align(spec, cfg, Model(), unique, MockEmbedder(), {}, audit)["a"]
    assert match.replace and match.tag_id == "hit"

    cfg.open_library_replace_enabled = False
    exact = candidate("e", "片名梗", "stage2")
    marked = align(spec, cfg, Model(), [*unique, exact], MockEmbedder(), {}, audit)
    assert marked["a"].band == "suspect" and marked["e"].band == "duplicate"
    assert not any(m.replace for m in marked.values()) and not audit["replacements"]

    from tagplatform.services.eval.open_service import _judge_references

    refs = _judge_references(
        dict(accepted=[dict(candidate_id="a", tag=match.name)], judge=dict(verdicts=verdicts))
    )
    assert refs["a"] == verdicts["a"]


def test_pre_judge_checkpoint_publishes_candidates_and_keeps_usage_idempotent(
    tmp_path, content_fixture
):
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.services.generation.open import pipeline

    spec = make_spec(content_fixture)
    n_scenes = len(spec.content.content.scenes)
    checkpoint_snapshot = {}

    class SpyJudge(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            if ":judge" in run_id and not checkpoint_snapshot:
                audit_path = tmp_path / f"{spec.asset_id}.json"
                assert audit_path.is_file()
                checkpoint_snapshot.update(json.loads(audit_path.read_text(encoding="utf-8")))
            return super().complete(messages, run_id)

    callbacks = []
    cfg = Settings(use_mock_llm=True, open_library_enabled=False, mtg_modalities="script")
    pipeline.run_open_generation(
        spec,
        MockLLMClient(),
        MockEmbedder(),
        judge_client=SpyJudge(),
        settings=cfg,
        report_dir=tmp_path,
        on_candidates_ready=lambda a: callbacks.append(len(a.candidates)),
    )
    assert callbacks and callbacks[0] == len(checkpoint_snapshot["candidates"])
    assert checkpoint_snapshot["stage"] == "judging"
    assert checkpoint_snapshot["candidates"]
    submitted = checkpoint_snapshot["judge"]["input_ids"]
    assert len(submitted) == 4
    assert checkpoint_snapshot["clustering"]["algorithm"] == "hdbscan_cosine"
    assert checkpoint_snapshot["clustering"]["input"] == 3 * n_scenes
    assert [g["size"] for g in checkpoint_snapshot["clustering"]["clusters"]] == [n_scenes] * 3
    assert {d["candidate_id"] for d in checkpoint_snapshot["dropped"]} == {
        c["candidate_id"] for c in checkpoint_snapshot["candidates"]
    } - set(submitted)

    final_audit = json.loads((tmp_path / f"{spec.asset_id}.json").read_text(encoding="utf-8"))
    assert final_audit["stage"] is None
    assert list(final_audit["judge"]["verdicts"]) == submitted
    expected_calls = sum(
        block.get("usage", {}).get("calls", 0)
        for block in (
            final_audit["stage1"],
            final_audit["stage2"],
            final_audit["judge"],
            final_audit["semantic_dedup"],
            final_audit["web_search"].get("derived", {}),
            final_audit["web_search"].get("generic", {}),
            final_audit["library"].get("verify_trace", {}),
        )
    )
    assert final_audit["usage"].get("calls", 0) == expected_calls


def test_scene_dedup_isolates_scopes_and_preserves_cross_scene_mounts(content_fixture):
    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.services.generation.open.dedup import deduplicate

    spec = make_spec(content_fixture)
    content_rows = [
        candidate("c1", "紧张压抑", "stage2", "content"),
        candidate("c2", "压抑感", "stage2", "content"),
    ]
    scene_rows = [
        replace(candidate("s1_a", "激烈打斗", "stage1", "scene", Target("scene", "s1")), scenes=("s1",)),
        replace(candidate("s1_b", "火爆格斗", "stage1", "scene", Target("scene", "s1")), scenes=("s1",)),
        replace(candidate("s2_a", "激烈打斗", "stage1", "scene", Target("scene", "s2")), scenes=("s2",)),
        replace(candidate("s3_b", "火爆格斗", "stage1", "scene", Target("scene", "s3")), scenes=("s3",)),
    ]
    all_rows = content_rows + scene_rows
    verdicts = {
        r.candidate_id: SimpleNamespace(relevance=5, semantics=4, value=5 - i * 0.1)
        for i, r in enumerate(all_rows)
    }
    calls = []

    class Model:
        def complete(self, messages, run_id, json_mode=True):
            text = messages[-1]["content"]
            calls.append((run_id, text))
            if "激烈打斗" in text:
                assert "紧张压抑" not in text and "压抑感" not in text
                data = {"groups": [["激烈打斗", "火爆格斗"]]}
            else:
                assert "激烈打斗" not in text and "火爆格斗" not in text
                data = {"groups": [["紧张压抑", "压抑感"]]}
            return LLMResponse(json.dumps(data), {"prompt_tokens": 10, "completion_tokens": 5}, {}, True)

    audit, dropped = {}, []
    unique = deduplicate(spec, Model(), content_rows + scene_rows, verdicts, audit, dropped)
    # 仅全片组与 s1 组（各自 >=2 条）发模型请求，s2/s3 单条跳过；不同场景不跨场合并
    assert len(calls) == 2
    assert {c.candidate_id for c in unique} == {"c1", "s1_a", "s2_a", "s3_b"}
    assert {d["candidate_id"] for d in dropped} == {"c2", "s1_b"}
    assert audit["usage"]["calls"] == 2
    assert "content" not in audit and "scene" not in audit

    # 仅同名场景词分布在不同场景时各场均 <2 条，跳过模型调用，保留不同场景挂载
    calls.clear()
    same_only = [scene_rows[0], scene_rows[2]]
    audit_same, dropped_same = {}, []
    kept = deduplicate(spec, Model(), same_only, verdicts, audit_same, dropped_same)
    assert kept == same_only and calls == [] and dropped_same == []

    # 多场景判重中部分批次返回非法 JSON 时保留失败批次、场景、错误与原始响应
    s2_extra = replace(candidate("s2_b", "追车戏", "stage1", "scene", Target("scene", "s2")), scenes=("s2",))
    verdicts["s2_b"] = SimpleNamespace(relevance=5, semantics=4, value=4.0)

    class PartialFailModel:
        def complete(self, messages, run_id, json_mode=True):
            if run_id.endswith(":semantic_dedup:2:0"):
                return LLMResponse("not-json", {"prompt_tokens": 5, "completion_tokens": 2}, {}, True)
            return LLMResponse('{"groups":[]}', {"prompt_tokens": 5, "completion_tokens": 2}, {}, True)

    fail_audit, fail_dropped = {}, []
    deduplicate(
        spec,
        PartialFailModel(),
        [scene_rows[0], scene_rows[1], scene_rows[2], s2_extra],
        verdicts,
        fail_audit,
        fail_dropped,
    )
    assert fail_audit["status"] == "failed" and fail_audit["error"]
    assert len(fail_audit["failures"]) == 1
    assert fail_audit["failures"][0]["batch"] == 2
    assert fail_audit["failures"][0]["scene"] == "s2"
    assert fail_audit["failures"][0]["target"] == {"scope": "scene", "id": "s2"}
    assert fail_audit["failures"][0]["raw"] == "not-json"

    # 场景与角色 ID 字符串相同也按 Target(scope, id) 分桶，互不碰撞
    same_id_rows = [
        candidate("sc_1", "重信守诺", "stage1", "scene", Target("scene", "ID1")),
        candidate("ch_1", "重信守诺", "stage1", "character", Target("character", "ID1")),
    ]
    verdicts_id = {r.candidate_id: SimpleNamespace(relevance=5, semantics=4, value=4.5) for r in same_id_rows}
    calls.clear()
    kept_id = deduplicate(spec, Model(), same_id_rows, verdicts_id, {}, [])
    assert [c.candidate_id for c in kept_id] == ["sc_1", "ch_1"] and calls == []


def test_align_matches_within_candidate_directory_and_fans_out_verify(content_fixture):
    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.services.generation.open.align import align

    lib = TagLibrary(
        [
            Directory("dc", "主题", DIR_DYNAMIC, "content"),
            Directory("ds", "名场面", DIR_DYNAMIC, "scene"),
        ],
        [
            TagDef("tc_same", "dc", "宿命对决", description="全片宿命"),
            TagDef("ts_exact", "ds", "剧情反转", description="单场反转"),
            TagDef("ts_sim", "ds", "高能打斗", description="精彩打斗"),
        ],
    )
    spec = GenerationSpec("t", "a", content_fixture, GenerationPolicy(), "", "run", library=lib)
    rows = [
        # 场景目录候选「宿命对决」与全片目录同名，但按目录隔离不得跨目录命中 dc 的 tc_same
        OpenCandidate("s1_cross", "宿命对决", "释义", "ds", "名场面", "定义", ("s1",), "", "stage1", "scene", Target("scene", "s1")),
        # 同目录精确命中
        OpenCandidate("s1_hit", "剧情反转", "释义", "ds", "名场面", "定义", ("s1",), "", "stage1", "scene", Target("scene", "s1")),
        # 两个不同场景的同名词同时疑似命中 ts_sim，复核一次并一致回填
        OpenCandidate("s1_sim", "高能打斗戏", "释义", "ds", "名场面", "定义", ("s1",), "", "stage1", "scene", Target("scene", "s1")),
        OpenCandidate("s2_sim", "高能打斗戏", "释义", "ds", "名场面", "定义", ("s2",), "", "stage1", "scene", Target("scene", "s2")),
    ]
    verify_calls = []

    class Model:
        def complete(self, messages, run_id, json_mode=True):
            text = messages[-1]["content"]
            verify_calls.append(text)
            assert "- 候选标签：高能打斗戏" in text and "已有标签：高能打斗" in text
            assert "已有释义：精彩打斗" in text and "相似度：" not in text
            assert "目录路径：名场面" in text and "目录定义：定义" in text
            assert "候选释义：释义" in text or "候选释义：幕后排练" in text
            return LLMResponse(
                json.dumps({"results": [{"candidate": "高能打斗戏", "same": "幕后排练" not in text}]}),
                {},
                {},
                True,
            )

    cfg = Settings(
        open_library_enabled=True,
        open_library_verify_enabled=True,
        open_library_replace_enabled=True,
    )
    audit = {}
    matches = align(spec, cfg, Model(), rows, MockEmbedder(), {}, audit)
    assert matches["s1_cross"].band == "new" and matches["s1_cross"].tag_id != "tc_same"
    assert matches["s1_hit"].replace and matches["s1_hit"].tag_id == "ts_exact"
    assert matches["s1_sim"].replace and matches["s1_sim"].tag_id == "ts_sim"
    assert matches["s2_sim"].replace and matches["s2_sim"].tag_id == "ts_sim"
    assert len(verify_calls) == 1

    from dataclasses import replace

    other = replace(rows[-1], candidate_id="s3_sim", desc="幕后排练", target=Target("scene", "s3"))
    verify_calls.clear()
    compared = align(spec, cfg, Model(), [*rows, other], MockEmbedder(), {}, {})
    assert len(verify_calls) == 2
    assert compared["s1_sim"].replace and not compared["s3_sim"].replace


def test_align_recalls_by_description_and_records_rejected_match(content_fixture):
    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.services.generation.open.align import align

    class Embedder(MockEmbedder):
        def embed(self, texts, *, role):
            # 只有带释义的候选向量与库词相近。
            return super().embed(
                ["Action。动作题材" if t == "动作。动作题材" else t for t in texts], role=role
            )

    class Model:
        def complete(self, messages, run_id, json_mode=True):
            return LLMResponse('{"results":[{"candidate":"动作","same":false}]}', {}, {}, True)

    lib = TagLibrary(
        [Directory("secret", "题材类型", DIR_DYNAMIC, "content")],
        [TagDef("10001", "secret", "Action", description="动作题材")],
    )
    spec = GenerationSpec("t", "asset", content_fixture, GenerationPolicy(), "", "run", library=lib)
    row = replace(candidate("c1", "动作", "stage1"), desc="动作题材")
    audit = {}
    align(spec, Settings(open_library_verify_enabled=True), Model(), [row], Embedder(), {}, audit)
    record = audit["align"][0]
    assert audit["initial_bands"] == {"suspect": 1}
    assert record["initial_band"] == "suspect" and record["band"] == "new"
    assert record["verified_same"] is False and not record["replace"]


def test_mount_quotas_per_target_and_multi_scene_same_tag(content_fixture):
    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}"}) for i in (1, 2)
    ]
    lib = TagLibrary(
        [
            Directory("dc", "主题", DIR_DYNAMIC, "content"),
            Directory("ds", "名场面", DIR_DYNAMIC, "scene"),
        ],
        [TagDef("ts_hit", "ds", "剧情反转", description="库义")],
    )
    spec = GenerationSpec(
        "t", "asset", film, GenerationPolicy(max_tags_per_dir=2), "", "run", library=lib
    )
    common = [
        # 全片级 2 条（占满 dc 配额）
        OpenCandidate("c1", "全片1", "义", "dc", "主题", "定", ("s1", "s2"), "", "stage2", "content", Target("content", "asset")),
        OpenCandidate("c2", "全片2", "义", "dc", "主题", "定", ("s1", "s2"), "", "stage2", "content", Target("content", "asset")),
        # 场景 s1 的 3 条（同目录限额 2，应截断第 3 条）
        OpenCandidate("s1_1", "反转甲", "义", "ds", "名场面", "定", ("s1",), "", "stage1", "scene", Target("scene", "s1")),
        OpenCandidate("s1_2", "新词乙", "义", "ds", "名场面", "定", ("s1",), "", "stage1", "scene", Target("scene", "s1")),
        OpenCandidate("s1_3", "超额丙", "义", "ds", "名场面", "定", ("s1",), "", "stage1", "scene", Target("scene", "s1")),
        # 场景 s2 挂载同一个库词 ts_hit 和同一个新词「新词乙」，配额独立且允许跨场重复挂载
        OpenCandidate("s2_1", "反转甲", "义", "ds", "名场面", "定", ("s2",), "", "stage1", "scene", Target("scene", "s2")),
        OpenCandidate("s2_2", "新词乙", "义", "ds", "名场面", "定", ("s2",), "", "stage1", "scene", Target("scene", "s2")),
    ]
    verdicts = {
        c.candidate_id: SimpleNamespace(
            value=5.0 - i * 0.1,
            relevance=5,
            relevance_reason="依据",
            semantics=5,
            semantics_reason="语义",
            value_scores={},
            value_reasons={},
            score_pass=True,
            score_reason="通过",
            evidence_scene_ids=c.scenes,
        )
        for i, c in enumerate(common)
    }
    hit = AlignmentResult("duplicate", 1.0, "ts_hit", "剧情反转", "ds", True)
    matches = {
        c.candidate_id: hit if c.candidate_id in ("s1_1", "s2_1") else AlignmentResult("new", 0.0)
        for c in common
    }
    audit = PipelineAudit("asset", "t", "m", "j", library=dict(size=1, truncated=[]))
    output = mount(spec, common, [], verdicts, matches, audit)
    mounted = [(t.target_type, t.target_id, t.tag_name, t.tag_id) for t in output]
    assert mounted == [
        ("content", "asset", "全片1", None),
        ("content", "asset", "全片2", None),
        ("scene", "s1", "剧情反转", "ts_hit"),
        ("scene", "s1", "新词乙", None),
        ("scene", "s2", "剧情反转", "ts_hit"),
        ("scene", "s2", "新词乙", None),
    ]
    assert audit.library["truncated"] == ["s1_3"]


@pytest.mark.parametrize("mode", ["content", "scene", "mixed"])
def test_end_to_end_pipeline_supports_content_scene_and_mixed_dirs(tmp_path, content_fixture, mode):
    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}", "description": f"剧情{i}"})
        for i in (1, 2, 3)
    ]
    lib = TagLibrary(
        [
            Directory("dc", "全片主题", DIR_DYNAMIC, "content"),
            Directory("ds", "名场面", DIR_DYNAMIC, "scene"),
        ],
        [
            TagDef("tc", "dc", "多线叙事", description="全片词"),
            TagDef("ts", "ds", "情感张力", description="场景词"),
        ],
    )
    dir_ids = {"content": ["dc"], "scene": ["ds"], "mixed": ["dc", "ds"]}[mode]
    cfg = Settings(
        use_mock_llm=True,
        open_library_enabled=True,
        mtg_modalities="script",
        mtg_scene_batch_size=3,
        mtg_directory_batch_size=1,
    )
    spec = GenerationSpec("t", mode, film, GenerationPolicy(dir_ids=dir_ids), "", f"r-{mode}", library=lib)
    tags = pipeline.run_open_generation(
        spec, MockLLMClient(), MockEmbedder(), settings=cfg, report_dir=tmp_path
    )
    audit = json.loads((tmp_path / f"{mode}.json").read_text(encoding="utf8"))
    target_types = {t.target_type for t in tags}
    if mode == "content":
        assert target_types == {"content"}
    elif mode == "scene":
        assert target_types == {"scene"}
        # 同名场景标签跨 s1/s2/s3 分别挂载
        scene_ids_for_hit = [t.target_id for t in tags if t.tag_id == "ts"]
        assert sorted(scene_ids_for_hit) == ["s1", "s2", "s3"]
    else:
        assert target_types == {"content", "scene"}
    expected_calls = sum(
        block.get("usage", {}).get("calls", 0)
        for block in (
            audit["stage1"],
            audit["stage2"],
            audit["character"],
            audit["judge"],
            audit["semantic_dedup"],
            audit["web_search"].get("derived", {}),
            audit["web_search"].get("generic", {}),
            audit["library"].get("verify_trace", {}),
        )
    )
    assert audit["usage"].get("calls", 0) == expected_calls


@pytest.mark.parametrize("mode", ["character_only", "three_way", "no_eligible_chars", "no_char_dir"])
def test_end_to_end_character_pipeline_modes_and_regressions(tmp_path, content_fixture, mode):
    from tagplatform.schemas.content import Character

    film = content_fixture.model_copy(deep=True)
    film.asset.title = "渡口"
    if mode == "no_eligible_chars":
        film.content.characters = [
            Character(character_id="c_passerby", name="路人丙", description="   "),
        ]
    else:
        film.content.characters = [
            Character(character_id="c1", name="林舟", description="老船长"),
            Character(character_id="c2", name="许宁", description="新船员"),
            # 出场最多的无描述路人，绝不能出现在角色候选或角色评分中
            Character(character_id="c_passerby", name="路人丙", description=""),
        ]
    base = film.content.scenes[0]
    film.content.scenes = [
        base.model_copy(update={"scene_id": "s1", "description": "s1剧情", "character_ids": ["c1", "c_passerby"]}),
        base.model_copy(update={"scene_id": "s2", "description": "s2剧情", "character_ids": ["c1", "c2", "c_passerby"]}),
        base.model_copy(update={"scene_id": "s3", "description": "s3剧情", "character_ids": ["c2", "c_passerby"]}),
    ]
    lib = TagLibrary(
        [
            Directory("dc", "全片主题", DIR_DYNAMIC, "content"),
            Directory("ds", "名场面", DIR_DYNAMIC, "scene"),
            Directory("dch", "人物性格", DIR_DYNAMIC, "character"),
        ],
        [
            TagDef("tc", "dc", "多线叙事", description="全片词"),
            TagDef("ts", "ds", "情感张力", description="场景词"),
            TagDef("tch", "dch", "重信守诺", description="角色词"),
        ],
    )
    dir_ids = {
        "character_only": ["dch"],
        "three_way": ["dc", "ds", "dch"],
        "no_eligible_chars": ["dc", "dch"],
        "no_char_dir": ["dc", "ds"],
    }[mode]
    seen_stages = []

    class SpyMock(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            seen_stages.append((run_id, messages[0]["content"], messages[-1]["content"]))
            return super().complete(messages, run_id)

    cfg = Settings(
        use_mock_llm=True,
        open_library_enabled=True,
        mtg_modalities="script",
        mtg_scene_batch_size=3,
        mtg_directory_batch_size=1,
    )
    spec = GenerationSpec(
        "t", mode, film, GenerationPolicy(dir_ids=dir_ids), "", f"r-{mode}", library=lib
    )
    tags = pipeline.run_open_generation(
        spec, SpyMock(), MockEmbedder(), settings=cfg, report_dir=tmp_path
    )
    audit = json.loads((tmp_path / f"{mode}.json").read_text(encoding="utf8"))

    # 校验无描述路人从未出现在任何角色生成或角色评分提示词中
    for rid, sys_prompt, user_body in seen_stages:
        if sys_prompt.startswith(("## 角色级标签生成任务", "## 开放标签角色级评分")):
            assert "路人丙" not in user_body and "c_passerby" not in user_body

    if mode == "character_only":
        assert not audit["stage1"] and not audit["stage2"] and not audit["clustering"]
        assert audit["character"]["eligible_characters"] == 2
        assert audit["character"]["sent_characters"] == 2
        # 甲乙都命中同一个库词 tch，应落两条不同角色挂载
        assert [(t.target_type, t.target_id, t.target_name, t.tag_id, t.tag_name) for t in tags] == [
            ("character", "c1", "林舟", "tch", "重信守诺"),
            ("character", "c2", "许宁", "tch", "重信守诺"),
        ]
        assert [r.get("target_name") for r in audit["accepted"]] == ["林舟", "许宁"]
    elif mode == "three_way":
        assert {t.target_type for t in tags} == {"content", "scene", "character"}
        assert sorted(t.target_id for t in tags if t.target_type == "character") == ["c1", "c2"]
        # 角色候选不进入一阶段聚类
        assert all(c["source"] != "character" for c in audit["candidates"] if c["candidate_id"] in audit["clustering"].get("members", []))
    elif mode == "no_eligible_chars":
        assert audit["character"]["eligible_characters"] == 0
        assert audit["character"]["items"] == 0
        assert {t.target_type for t in tags} == {"content"}
    else:
        # 移除角色目录后，既有全片与场景协议不增加任何角色请求
        assert audit["character"] == {}
        assert not any(":character:" in rid for rid, _, _ in seen_stages)
        assert {t.target_type for t in tags} == {"content", "scene"}

    expected_calls = sum(
        block.get("usage", {}).get("calls", 0)
        for block in (
            audit["stage1"],
            audit["stage2"],
            audit["character"],
            audit["judge"],
            audit["semantic_dedup"],
            audit["web_search"].get("derived", {}),
            audit["web_search"].get("generic", {}),
            audit["library"].get("verify_trace", {}),
        )
    )
    assert audit["usage"].get("calls", 0) == expected_calls


def test_character_whitespace_name_raw_display_and_clean_key_binding(tmp_path, content_fixture):
    """终审 Minor #3 钉现状（行为不改）：目标角色姓名带首尾空白时，材料
    目标角色行显示原文姓名（raw），id_by_name 以清洗名为键（verbatim raw
    名不是键——绑定位对未归一回显会拒绝）。现状收场：统一生成协议 parse
    侧（open/parse.py Proposal.read）先 clean() 归一模型回显，raw 回显实绑
    成功（invalid_routes 不触发）——优雅收场靠协议归一而非弃权；全程无崩溃。
    若移除 parse 归一，绑定位将经 invalid_routes 优雅弃权（generate_characters
    的 character_id None 分支）。"""
    from tagplatform.schemas.content import Character
    from tagplatform.services.content.rendering import FilmMaterial

    film = content_fixture.model_copy(deep=True)
    film.asset.title = "渡口"
    film.content.characters = [
        Character(character_id="c2", name=" 沈川 ", description="负责核对运单的新船员"),
    ]
    base = film.content.scenes[0]
    film.content.scenes = [
        base.model_copy(update={"scene_id": "s1", "description": "s1剧情", "character_ids": ["c2"]}),
        base.model_copy(update={"scene_id": "s2", "description": "s2剧情", "character_ids": ["c2"]}),
        base.model_copy(update={"scene_id": "s3", "description": "s3剧情", "character_ids": []}),
    ]
    lib = TagLibrary(
        [Directory("dch", "人物性格", DIR_DYNAMIC, "character")],
        [TagDef("tch", "dch", "重信守诺", description="角色词")],
    )
    seen_stages = []

    class SpyMock(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            seen_stages.append((run_id, messages[0]["content"], messages[-1]["content"]))
            return super().complete(messages, run_id)

    cfg = Settings(
        use_mock_llm=True,
        open_library_enabled=True,
        mtg_modalities="script",
        mtg_scene_batch_size=3,
        mtg_directory_batch_size=1,
    )
    spec = GenerationSpec("t", "char_ws", film, GenerationPolicy(dir_ids=["dch"]), "", "r-ws", library=lib)
    tags = pipeline.run_open_generation(
        spec, SpyMock(), MockEmbedder(), settings=cfg, report_dir=tmp_path
    )
    audit = json.loads((tmp_path / "char_ws.json").read_text(encoding="utf8"))

    # 材料目标角色行显示原文姓名（raw，含首尾空白），mock 原样回显该 raw 名
    char_bodies = [b for _, sys_prompt, b in seen_stages if sys_prompt.startswith("## 角色级标签生成任务")]
    assert len(char_bodies) == 1
    assert "目标角色：\n-  沈川 ：负责核对运单的新船员" in char_bodies[0]
    assert '"character": " 沈川 "' in audit["character"]["requests"][0]["raw"]
    # id_by_name 以清洗名为键：verbatim raw 名不是键（绑定位拒绝未归一回显）
    material = FilmMaterial.build(film, {"script"}, ()).for_character("c2")
    assert material.id_by_name == {"沈川": "c2"}
    assert " 沈川 " not in material.id_by_name
    # 现状：parse 侧 clean() 先归一回显 → raw 回显实绑成功，无 invalid_routes、无崩溃
    assert not audit["character"].get("invalid_routes")
    assert [(t.target_type, t.target_id, t.target_name, t.tag_id, t.tag_name) for t in tags] == [
        ("character", "c2", "沈川", "tch", "重信守诺")
    ]


def test_mount_catalog_hits_quota_toggle(content_fixture):
    from tagplatform.services.generation.open.mount import mount
    from tagplatform.services.generation.open.types import AlignmentResult, PipelineAudit
    from tagplatform.services.tags.open_scoring import JudgeVerdict

    film = content_fixture.model_copy(deep=True)
    sid = film.content.scenes[0].scene_id
    lib = TagLibrary(
        [Directory("d1", "主题", DIR_DYNAMIC, "content")],
        [
            TagDef("t1", "d1", "库词甲", description="释义甲"),
            TagDef("t2", "d1", "库词乙", description="释义乙"),
        ],
    )
    cands = [
        OpenCandidate("h1", "库词甲", "释义甲", "d1", "主题", "定", (sid,), "r", "stage2", "content", Target("content", "asset")),
        OpenCandidate("h2", "库词乙", "释义乙", "d1", "主题", "定", (sid,), "r", "stage2", "content", Target("content", "asset")),
        OpenCandidate("n1", "新词一", "释义1", "d1", "主题", "定", (sid,), "r", "stage2", "content", Target("content", "asset")),
        OpenCandidate("n2", "新词二", "释义2", "d1", "主题", "定", (sid,), "r", "stage2", "content", Target("content", "asset")),
        OpenCandidate("n3", "新词三", "释义3", "d1", "主题", "定", (sid,), "r", "stage2", "content", Target("content", "asset")),
    ]
    verdicts = {
        c.candidate_id: JudgeVerdict(
            c.candidate_id, c.tag, 5, "ok", 5, "ok",
            {"presentation": 5, "search": 5, "recommendation": 5},
            {"presentation": "ok", "search": "ok", "recommendation": "ok"},
            5.0 - idx * 0.1, (sid,), True, "pass",
        )
        for idx, c in enumerate(cands)
    }
    matches = {
        "h1": AlignmentResult("duplicate", 1.0, "t1", "库词甲", "d1", True),
        "h2": AlignmentResult("duplicate", 1.0, "t2", "库词乙", "d1", True),
        "n1": AlignmentResult("new", 0.0),
        "n2": AlignmentResult("new", 0.0),
        "n3": AlignmentResult("new", 0.0),
    }

    # 默认 catalog_hits_consume_quota=True：两个命中库词占满单目录配额 2，新词全部被截断
    spec_on = GenerationSpec(
        "t", "asset", film, GenerationPolicy(max_tags_per_dir=2, catalog_hits_consume_quota=True), "", "r1", library=lib
    )
    audit_on = PipelineAudit("asset", "t", "m", "j", library=dict(size=2, truncated=[]))
    out_on = mount(spec_on, cands, [], verdicts, matches, audit_on)
    assert [(t.tag_name, t.origin) for t in out_on] == [("库词甲", "catalog"), ("库词乙", "catalog")]
    assert audit_on.library["truncated"] == ["n1", "n2", "n3"]

    # 关闭 catalog_hits_consume_quota=False：命中库词正常展示且不占配额，新词仍可拿到完整 2 个配额，第 3 个新词截断
    spec_off = GenerationSpec(
        "t", "asset", film, GenerationPolicy(max_tags_per_dir=2, catalog_hits_consume_quota=False), "", "r2", library=lib
    )
    audit_off = PipelineAudit("asset", "t", "m", "j", library=dict(size=2, truncated=[]))
    out_off = mount(spec_off, cands, [], verdicts, matches, audit_off)
    assert [(t.tag_name, t.origin) for t in out_off] == [
        ("库词甲", "catalog"),
        ("库词乙", "catalog"),
        ("新词一", "generated"),
        ("新词二", "generated"),
    ]
    assert audit_off.library["truncated"] == ["n3"]
