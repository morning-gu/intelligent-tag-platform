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
from tagplatform.settings import Settings


def candidate(key, name, source, level="content"):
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
    rows = [candidate(str(i), str(i), "stage1", "scene") for i in range(6)]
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
    frequent = replace(candidate("a", "科幻", "stage1", "scene"), scenes=("s1", "s2", "s3"))
    rare = replace(candidate("b", "军事", "stage1", "scene"), scenes=("s1", "s2"))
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
            evidence_scene_ids=("second", spec.content.content.scenes[0].scene_id),
            confidence=0.9,
            relevance_reason="取证",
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


@pytest.mark.parametrize("small", [False, True])
def test_stage2_sees_all_merged_tags_but_judge_never_backfills(tmp_path, content_fixture, small):
    spec = make_spec(content_fixture)
    cfg = Settings(use_mock_llm=True, open_library_enabled=False, mtg_modalities="script")
    calls = []

    class Model(MockLLMClient):
        def complete(self, messages, run_id):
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
                calls.extend(r["tag"] for r in data["reviews"])
                for review in data["reviews"]:
                    review["relevance"]["score"] = 1
                response.content = json.dumps(data)
            return response

    assert pipeline.run_open_generation(
        spec, Model(), MockEmbedder(), settings=cfg, report_dir=tmp_path
    ) == []
    audit = json.loads((tmp_path / "asset.json").read_text(encoding="utf8"))
    assert audit["clustering"]["input"] == (2 if small else 6)
    assert len(calls) == len(audit["judge"]["input_ids"]) == (0 if small else 1)
    assert [d["stage"] for d in audit["dropped"]] == (
        ["clustering"] if small else ["clustering", "clustering", "judge"]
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
        ("stage1", "scene", "content"),
        ("stage2", "content", "content"),
        ("web_generic", "content", "content"),
        ("web_derived", "content", "content"),
        ("web_derived", "scene", "scene"),
    }
    assert len(tags) == 5

    class OnlyOneScene(MockLLMClient):
        def complete(self, messages, run_id):
            assert all(
                word not in str(messages)
                for word in ("secret", "生成侧提示", "web_derived", "stage1")
            )
            response = super().complete(messages, run_id)
            payload = json.loads(response.content)
            for r in payload["reviews"]:
                r["evidence_scene_ids"] = []
                r["relevance"]["reason"] = "second"
            response.content = json.dumps(payload)
            return response

    rows = [
        dict(
            name=t.tag_name,
            desc=t.candidate_description,
            target_type=t.target_type,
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
    assert all(a["evidence_scene_ids"] == ["second"] for a in answers)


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
        def complete(self, messages, run_id):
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
    checkpoint_snapshot = {}

    class SpyJudge(MockLLMClient):
        def complete(self, messages, run_id):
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
    assert len(submitted) == 2
    assert checkpoint_snapshot["clustering"]["input"] == 6
    assert checkpoint_snapshot["clustering"]["clusters"][0]["size"] == 6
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
