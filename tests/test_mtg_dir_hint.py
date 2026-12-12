"""逐目录开放生成的请求、滤除、聚类和挂载契约。"""
import json
from functools import partial
from pathlib import Path

import numpy as np
import pytest
from conftest import MOCK_EMBEDDER, MOCK_LLM

from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.services.generation import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.open.mtg import pipeline
from tagplatform.services.generation.open.mtg.catalog_align import Alignment, BAND_NEW
from tagplatform.services.generation.open.mtg.clustering import (
    agglomerative_cosine_average, cluster_scene_candidates, hdbscan_cosine, kmeans,
)
from tagplatform.services.generation.open.producer import OpenTagProducer
from tagplatform.services.runs.protocol import generation_audit_root
from tagplatform.services.tags.library import try_load_library
from tagplatform.settings import Settings
from tests.library_fixture import add_dirs, add_tags


def _scenes(content, count):
    template = content.content.scenes[0]
    scenes = [template.model_copy(update={
        "scene_id": f"scene_{index:03d}",
        "description": f"第{index}个场景的可核验原文描述",
    }) for index in range(1, count + 1)]
    return content.model_copy(update={"content": content.content.model_copy(update={"scenes": scenes})})


def _spec(content, run_id, policy=None):
    return GenerationSpec(
        task_id=f"t-{run_id}", asset_id=content.asset.asset_id,
        content=content, policy=policy or GenerationPolicy(), prompt_text="",
        run_id=run_id, library=try_load_library(),
    )


def _report(settings, _run):
    """读本测试唯一的 mtg 审计（Task 7 起按 spec 资产维度命名——本文件
    各用例单次 produce 单份审计，取目录内唯一 json；_run 形参保留调用点
    兼容）。"""
    audit_dir = generation_audit_root(settings.output_root)
    (path,) = audit_dir.glob("*.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _text(messages):
    return "\n".join(part["text"] for part in messages[0]["content"] if part["type"] == "text")


def _result(items):
    return LLMResponse(content=json.dumps(items, ensure_ascii=False), usage={}, raw={}, ok=True)


def _scored_labels(messages, run_id):
    text = messages[1]["content"].rsplit("## 待评估标签\n", 1)[1]
    labels, _ = json.JSONDecoder().raw_decode(text)
    names = {label["id"]: label["name"] for label in labels}
    response = json.loads(MOCK_LLM.complete(messages, run_id).content)
    return response, names


class _GenLLM:
    def __init__(self, items):
        self.items = items

    def complete(self, messages, run_id):
        return _result(self.items)


class _GenerationScript:
    def __init__(self, outputs):
        self.outputs = outputs
        self.generation_calls = []

    def complete(self, messages, run_id):
        if not isinstance(messages[0]["content"], list):
            return MOCK_LLM.complete(messages, run_id)
        key = run_id.rsplit(":", 1)[-1]
        self.generation_calls.append((key, messages))
        return _result(self.outputs(key, messages))


def _items(names, *, scenes=()):
    return [{"tag": name, "desc": f"{name}的通用释义",
             "scenes": list(scenes), "reason": "生成理由"} for name in names]


@pytest.fixture
def dir_settings(tmp_path, monkeypatch):
    settings = Settings(use_mock_llm=True, output_root=str(tmp_path / "outputs"),
                        mtg_modalities="script,dialogue")
    monkeypatch.setattr(pipeline, "get_settings", lambda: settings)
    return settings


@pytest.mark.parametrize("clusterer", [None, agglomerative_cosine_average, hdbscan_cosine],
                         ids=["default-kmeans", "agglomerative", "hdbscan"])
def test_directory_requests_and_film_context_before_clustering(
        session, content_fixture, dir_settings, clusterer):
    add_dirs([
        {"dir_id": "dir_parent", "level": 1, "dir_name": "动态父目录", "dir_type": "dir_dynamic"},
        {"dir_id": "dir_combined", "parent_id": "dir_parent", "level": 2,
         "dir_name": "全片扩展目录", "dir_type": "dir_dynamic",
         "applicable_scope": "content", "description": "全片扩展目录的定义"},
        {"dir_id": "dir_asset_only", "level": 1, "dir_name": "资产目录", "dir_type": "dir_asset"},
    ])
    add_tags([
        {"tag_id": "tag_parent", "dir_id": "dir_parent", "tag_name": "异国风情"},
        {"tag_id": "tag_combined", "dir_id": "dir_combined", "tag_name": "时空交错"},
        {"tag_id": "tag_asset", "dir_id": "dir_asset_only", "tag_name": "甲方公司"},
    ])
    content = _scenes(content_fixture, 3)
    ids = [scene.scene_id for scene in content.content.scenes]

    def output(key, messages):
        prompt = _text(messages)
        assert prompt.count("## 目标目录") == 1
        assert "主类型" not in prompt
        if key.startswith("scene-"):
            assert "## 相似影片的参考标签" not in prompt
            assert "最多 3 条" in prompt
            assert "适用范围" not in prompt and '"scope"' not in prompt
            assert "场景搜索" not in prompt and "全片级" not in prompt and "挂载粒度" not in prompt
            return _items(("贯穿线索", "AI", "ai", "超过单次上限"))
        assert "最多 5 条" in prompt
        part = messages[0]["content"][0]["text"]
        context = json.loads(part.partition("## 第一轮逐场候选\n")[2])
        assert [row["scene_id"] for row in context] == ids
        for row in context:
            repeated = [tag["dir"] for tag in row["tags"] if tag["tag"] == "贯穿线索"]
            assert set(repeated) == {"dir_combined", "dir_scene", "dir_theme", "dir_char"}
            assert len(row["tags"]) == 12
        assert all(scene.description in part for scene in content.content.scenes)
        group = "甲组" if "全片扩展目录" in prompt else "乙组"
        assert ("## 相似影片的参考标签" in prompt) == (group == "甲组")
        assert ("他片参考词" in prompt) == (group == "甲组")
        return _items([f"{group}全片词{i}" for i in range(6)], scenes=ids)

    llm = _GenerationScript(output)
    spec = _spec(content, "directory")
    spec.film_reference_tags = {"dir_combined": ("他片参考词",)}
    if clusterer is None:
        out = OpenTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    else:
        out = pipeline.run_open_generation(spec, llm, MOCK_EMBEDDER, clusterer=clusterer)
    report = _report(dir_settings, "directory")
    scene_run, film_run = report["runs"]
    assert [(r["calls"], r["items"]) for r in report["runs"]] == [(12, 36), (2, 10)]
    assert {r["dir_id"] for r in scene_run["requests"]} == {
        "dir_combined", "dir_scene", "dir_theme", "dir_char",
    }
    assert scene_run["after_exact_dedup"] == 12
    assert {r["dir_id"] for r in film_run["requests"]} == {"dir_theme", "dir_combined"}
    scene_rows = [row for row in report["merged"] if row["stage"] == 1]
    repeated = [row for row in scene_rows if row["tag"] == "贯穿线索"]
    assert len(repeated) == 4 and all(row["scenes"] == ids for row in repeated)
    assert {row["tag"] for row in scene_rows} == {"贯穿线索", "AI", "ai"}
    assert len({row["candidate_id"] for row in report["merged"]}) == 22
    assert len(report["verdicts"]) == 22 and report["judge_usage"]["calls"] == 2
    clustering = report["clustering"]
    assert clustering["algorithm"] == (clusterer or kmeans).__name__
    assert clustering["input"] == 12
    if clusterer is None:
        assert clustering["target"] == report["params"]["cluster_target"] == 4
    else:
        assert "target" not in clustering and "cluster_target" not in report["params"]
    # mock 对 AI 和 ai 编出相同向量，同名标签也跨目录进入同一个簇。
    assert sorted(len(row["members"]) for row in clustering["clusters"]) == [4, 8]
    assert all(tag.level == "film" and tag.target_type == "content" for tag in out)
    assert sorted(tag.dir_id for tag in out) == [
        "dir_combined", "dir_combined", "dir_theme", "dir_theme",
    ]
    assert any(row["tag"] == "贯穿线索" and "2 条产出上限" in row["why"]
               for row in report["dropped"])


def test_generation_batches_keep_independent_slots_and_film_scope(content_fixture):
    from tagplatform.services.generation.open.mtg.directory_candidates import generate_directory_candidates

    content = _scenes(content_fixture, 3)
    ids = [scene.scene_id for scene in content.content.scenes]
    directories = [
        {"dir_id": "d1", "path": "甲", "scope": "content"},
        {"dir_id": "d2", "path": "乙", "scope": "content"},
        {"dir_id": "d3", "path": "丙", "scope": "scene"},
    ]

    def output(key, messages):
        prompt = _text(messages)
        if key.startswith("film-"):
            assert "## 库里已有的标签" not in prompt
            assert "## 相似影片的参考标签" in prompt
            assert '{"目录": "甲", "参考标签": ["甲参考"]}' in prompt
            assert '{"目录": "乙", "参考标签": ["乙参考"]}' in prompt
            assert "批次外参考" not in prompt
            assert "ID：d1" in prompt and "ID：d2" in prompt and "ID：d3" not in prompt
            assert "每个目录最多 5 条" in prompt
            return [{"tag": "全片词", "dir": d, "scenes": ids[:2]} for d in ("d1", "d2", "d3")]
        assert "## 相似影片的参考标签" not in prompt
        scene_num, dir_num = (int(part) for part in key.split("-")[1::2])
        if (scene_num, dir_num) == (2, 2):
            assert "路径：丙" in prompt and "当前场景" in prompt
            return [{"tag": "边界单格"}]
        scene_ids = ids[:2] if scene_num == 1 else ids[2:]
        assert all(scene_id in prompt for scene_id in scene_ids)
        dir_ids = ["d1", "d2"] if dir_num == 1 else ["d3"]
        return [
            {"tag": tag, "dir": directory, "scenes": [scene_id]}
            for scene_id in [*scene_ids, "unknown"] for directory in dir_ids
            for tag in ("共用词", "共用词", "第二词", "第三词", "超上限")
        ] + [{"tag": "多场污染", "dir": dir_ids[0], "scenes": ids[:2]}]

    client = _GenerationScript(output)
    usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    runs, candidates = generate_directory_candidates(
        client, client, content, {}, {"script"}, directories=directories,
        run_id="batch", usage=usage, scene_batch_size=2, directory_batch_size=2,
        film_reference_tags={"d1": ("甲参考",), "d2": ("乙参考",), "d3": ("批次外参考",)})

    assert [(run["calls"], run["items"]) for run in runs] == [(4, 25), (1, 2)]
    assert runs[0]["requests"][0]["covered_slots"] == 4
    assert runs[0]["requests"][0]["invalid_routes"] == 11
    assert runs[1]["requests"][0]["invalid_routes"] == 1
    assert [(row.dir_raw, row.scenes) for row in candidates if row.tag == "共用词"] == [
        ("d1", tuple(ids)), ("d2", tuple(ids)), ("d3", tuple(ids[:2])),
    ]
    assert {row.tag for row in candidates} == {"共用词", "第二词", "第三词", "边界单格", "全片词"}


def test_filter_rejects_out_of_directory_via_semantics_even_when_label_exists(
        session, content_fixture, dir_settings):
    """目标目录匹配度已融合进 semantics：不符目标目录的标签按低 semantics 淘汰。"""
    class Judge:
        def complete(self, messages, run_id):
            response, names = _scored_labels(messages, run_id)
            for row in response["reviews"]:
                if names[row["id"]] == "复仇":
                    row["semantics"] = 1
            return _result(response)

    spec = _spec(content_fixture, "mismatch", GenerationPolicy(dir_ids=["dir_theme", "dir_scene"]))
    llm = _GenerationScript(lambda key, messages: _items(("复仇", "名字合格"))
                            if "微观语义标签" in _text(messages) else [])
    out = OpenTagProducer().produce(spec, llm, MOCK_EMBEDDER, judge_client=Judge())
    assert [(tag.tag_name, tag.dir_id) for tag in out] == [("名字合格", "dir_scene")]
    report = _report(dir_settings, "mismatch")
    assert report["clustering"]["input"] == 1
    assert [row["tag"] for row in report["library"]["align"]] == ["名字合格"]
    assert [(row["tag"], row["why"]) for row in report["dropped"]] == [
        ("复仇", "judge 评分未过线（语义准确性 1 < 3）")]
    assert report["accepted"][0]["dir_source"] == "request"


@pytest.mark.parametrize("size", [1, 2, 3])
def test_stage_one_generated_content_requires_three_cluster_members(
        session, content_fixture, dir_settings, size):
    spec = _spec(content_fixture, "content-cluster", GenerationPolicy(dir_ids=["dir_theme"]))
    llm = _GenerationScript(lambda key, messages: _items(("城门失守", "防线崩塌", "城防瓦解")[:size]))
    out = OpenTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    report = _report(dir_settings, "content-cluster")
    cluster, = report["clustering"]["clusters"]
    assert len(cluster["members"]) == size
    if size < 3:
        assert out == []
        dropped, = report["dropped"]
        assert dropped["candidate_id"] == cluster["representative"]
        assert dropped["cluster_size"] == size and dropped["target_type"] == "content"
        assert "簇内至少 3 个样本" in dropped["why"]
    else:
        assert [(tag.level, tag.target_type, tag.origin) for tag in out] == [
            ("scene", "content", "generated")]


@pytest.mark.parametrize(("requested_dir", "name", "expected_mount"), [
    ("微观语义标签", "复仇", None),
    ("细分题材", "剧情反转", "scene"),
    ("细分题材", "英雄", "character"),
])
@pytest.mark.parametrize("clusterer", [kmeans, hdbscan_cosine])
def test_stage_one_cluster_gate_uses_catalog_tags_final_mount(
        session, content_fixture, dir_settings, requested_dir, name, expected_mount, clusterer):
    content_fixture.content.scenes[0].character_ids = ["char_1"]
    spec = _spec(content_fixture, "catalog-cluster")
    llm = _GenerationScript(lambda key, messages: _items((name,))
                            if requested_dir in _text(messages) else [])
    out = pipeline.run_open_generation(spec, llm, MOCK_EMBEDDER, clusterer=clusterer)
    report = _report(dir_settings, "catalog-cluster")
    assert report["clustering"]["input"] == 1
    assert report["clustering"]["algorithm"] == clusterer.__name__
    if clusterer is hdbscan_cosine:
        cluster, = report["clustering"]["clusters"]
        assert cluster["noise"] is True and cluster["members"] == [cluster["representative"]]
    if expected_mount is None:
        assert out == []
        dropped, = report["dropped"]
        assert dropped["cluster_size"] == 1 and dropped["target_type"] == "content"
    else:
        assert [(tag.tag_name, tag.target_type, tag.origin) for tag in out] == [
            (name, expected_mount, "catalog")]


@pytest.mark.parametrize(("requested_dir", "stage_one"), [
    ("细分题材", "替父寻仇"),
    ("微观语义标签", "替父复仇"),
])
def test_small_content_cluster_cannot_displace_stage_two_in_semantic_dedup(
        session, content_fixture, dir_settings, requested_dir, stage_one):
    content = _scenes(content_fixture, 2)
    scene_ids = [scene.scene_id for scene in content.content.scenes]
    stage_two = "寻仇之路"
    unrelated = "异域冒险"
    dir_settings.open_library_verify_enabled = True
    dir_settings.open_library_replace_enabled = True

    def output(key, messages):
        if key.startswith("film-"):
            return _items((stage_two, unrelated), scenes=scene_ids)
        return _items((stage_one,)) if requested_dir in _text(messages) else []

    class Generator(_GenerationScript):
        def complete(self, messages, run_id):
            if run_id.endswith(":verify"):
                assert f"{stage_one}｜复仇｜" in messages[0]["content"]
                return _result({"results": [{"candidate": stage_one, "same": True}]})
            if run_id.endswith(":semantic-dedup"):
                candidates = {row["name"]: row["id"] for row in json.loads(messages[1]["content"])}
                group = [candidates[stage_one], candidates[stage_two]] if stage_one in candidates else []
                return _result({"groups": [group] if group else []})
            return super().complete(messages, run_id)

    class Judge:
        def complete(self, messages, run_id):
            response, names = _scored_labels(messages, run_id)
            for row in response["reviews"]:
                if names[row["id"]] == stage_one:
                    row["value_scores"] = dict.fromkeys(("presentation", "search", "recommendation"), 4)
            return _result(response)

    policy = GenerationPolicy(dir_ids=["dir_theme", "dir_scene"])
    spec = _spec(content, "cluster-before-dedup", policy)
    out = OpenTagProducer().produce(spec, Generator(output), MOCK_EMBEDDER, judge_client=Judge())
    assert {(tag.tag_name, tag.level, tag.target_type) for tag in out} == {
        (stage_two, "film", "content"), (unrelated, "film", "content"),
    }
    report = _report(dir_settings, spec.run_id)
    dedup = report["semantic_dedup"]
    assert dedup["status"] == "completed" and dedup["input"] == dedup["kept"] == 2
    dropped, = report["dropped"]
    assert dropped["tag"] == stage_one and dropped["cluster_size"] == 1
    assert dropped["target_type"] == "content"


def test_content_collision_keeps_first_candidate_and_respects_directory_cap(
        session, content_fixture, dir_settings):
    extra_dirs = ["dir_extra_1", "dir_extra_2"]
    add_dirs([{"dir_id": dir_id, "dir_name": f"扩展目录{index}", "dir_type": "dir_dynamic",
               "applicable_scope": "content", "level": 1}
              for index, dir_id in enumerate(extra_dirs)])
    add_tags([{"tag_id": f"tag_extra_{index}", "dir_id": dir_id, "tag_name": name}
              for index, (dir_id, name) in enumerate(zip(extra_dirs, ("人生道路", "异域冒险"), strict=True))])
    content = _scenes(content_fixture, 3)
    ids = [scene.scene_id for scene in content.content.scenes]

    def output(key, messages):
        is_theme = "细分题材" in _text(messages)
        if key.startswith("film-"):
            return _items(("共同标签", "全片主题"), scenes=ids) if is_theme else []
        names = ("共同标签", "逐场备选", "偶发细节") if is_theme else ("共同标签", "逐场备选")
        return _items(names)

    class Judge:
        def complete(self, messages, run_id):
            response, names = _scored_labels(messages, run_id)
            for row in response["reviews"]:
                if names[row["id"]] in {"共同标签", "偶发细节"}:
                    row["value_scores"] = {"presentation": 4, "search": 4, "recommendation": 4}
            return _result(response)

    policy = GenerationPolicy(dir_ids=["dir_theme", *extra_dirs])
    spec = _spec(content, "collision", policy)
    out = OpenTagProducer().produce(spec, _GenerationScript(output), MOCK_EMBEDDER,
                                    judge_client=Judge())
    assert [(tag.tag_name, tag.level) for tag in out] == [
        ("共同标签", "scene"), ("全片主题", "film"),
    ]
    assert out[0].candidate_sources == ["scene", "film"]
    report = _report(dir_settings, "collision")
    assert sorted(len(row["members"]) for row in report["clustering"]["clusters"]) == [1, 3, 3]
    dropped = {row["tag"]: row for row in report["dropped"]}
    assert dropped["共同标签"]["stage"] == 2 and "同一挂载点" in dropped["共同标签"]["why"]
    assert dropped["偶发细节"]["cluster_size"] == 1
    assert "2 条产出上限" in dropped["逐场备选"]["why"]


def test_second_stage_uses_value_then_minimum_similarity(
        session, content_fixture, dir_settings, monkeypatch):
    content = _scenes(content_fixture, 2)
    names = ("高余弦高价值", "低余弦高价值", "最低余弦低价值")
    ids = [scene.scene_id for scene in content.content.scenes]
    llm = _GenerationScript(lambda key, messages: _items(names, scenes=ids)
                            if key.startswith("film-") else [])
    cosines = dict(zip(names, (0.72, 0.45, 0.21)))

    class Judge:
        def complete(self, messages, run_id):
            response, names_by_id = _scored_labels(messages, run_id)
            for row in response["reviews"]:
                score = 3 if names_by_id[row["id"]] == names[2] else 4
                row["value_scores"] = {
                    "presentation": score, "search": score, "recommendation": score,
                }
            return _result(response)

    monkeypatch.setattr(pipeline, "align_candidates", lambda library, embedder, names, **kwargs: {
        name: Alignment(BAND_NEW, "测试相似度", cosine=cosines[name]) for name in names})
    spec = _spec(content, "sort", GenerationPolicy(dir_ids=["dir_theme"]))
    out = OpenTagProducer().produce(spec, llm, MOCK_EMBEDDER, judge_client=Judge())
    assert [tag.tag_name for tag in out] == [names[1], names[0]]
    dropped = _report(dir_settings, "sort")["dropped"]
    assert any(row["tag"] == names[2] and "2 条产出上限" in row["why"] for row in dropped)


def test_scene_quota_caps_at_ten(session, content_fixture, dir_settings):
    content = _scenes(content_fixture, 12)

    def output(key, messages):
        if key.startswith("scene-") and "微观语义标签" in _text(messages):
            return _items((f"现象{key.split('-')[1]}",))
        return []

    out = OpenTagProducer().produce(_spec(content, "cap"),
                                    _GenerationScript(output), MOCK_EMBEDDER)
    assert len(out) == 10 and all(tag.level == "scene" for tag in out)
    report = _report(dir_settings, "cap")
    assert len(report["clustering"]["clusters"]) == 12
    assert len(report["library"]["truncated"]) == 2


@pytest.mark.parametrize("detailed_audit", [False, True])
def test_scene_only_directory_has_no_film_request(session, content_fixture, dir_settings, detailed_audit):
    content = _scenes(content_fixture, 2)
    spec = _spec(content, "scene-only", GenerationPolicy(dir_ids=["dir_scene"]))
    llm = _GenerationScript(lambda key, messages: _items(("开场对峙",)))
    settings = dir_settings.model_copy(update={"open_eval_detailed_audit": detailed_audit})
    out = OpenTagProducer().produce(spec, llm, MOCK_EMBEDDER, settings=settings)
    assert len(out) == 1 and out[0].target_type == "scene"
    assert len(llm.generation_calls) == 2
    report = _report(dir_settings, "scene-only")
    assert [run["scope"] for run in report["runs"]] == ["scene"]
    assert ("stage_details" in report["timing"]) == detailed_audit
    if detailed_audit:
        assert report["runs"][0]["requests"][0]["routed_tags"][0]["tag"] == "开场对峙"
        assert report["timing"]["model_calls"][0]["response"]["content"]
        filtered = report["timing"]["stage_details"]["filter"]["tags"]
        assert filtered[0]["tag"] == "开场对峙"
        assert filtered[0]["evidence_count"] == len(filtered[0]["evidence"]) > 0


def test_static_scope_skips_open_generation(
        session, content_fixture, dir_settings):
    """范围内仅有静态目录（无可扩充目录）→ 开放生成直接返回空，不调用 LLM。"""
    content = _scenes(content_fixture, 2)
    spec = _spec(content, "static", GenerationPolicy(dir_ids=["dir_genre"]))
    messages_by_run = {}

    class RecordingLLM(_GenLLM):
        def complete(self, messages, run_id):
            messages_by_run[run_id] = messages
            return super().complete(messages, run_id)

    assert OpenTagProducer().produce(
        spec, RecordingLLM([]), MOCK_EMBEDDER) == []
    assert messages_by_run == {}


@pytest.mark.parametrize("clusterer", [kmeans, agglomerative_cosine_average])
def test_cluster_representative_is_central_member(clusterer):
    from tagplatform.services.generation.open.mtg.merge import MergedCandidate

    class Embedder:
        def embed(self, names, *, role):
            assert names == ["第一个", "最居中", "第三个"]
            assert role == "query"
            angles = np.radians([0, 15, 37])
            return np.column_stack((np.cos(angles), np.sin(angles)))

    names = ["第一个", "最居中", "第三个", "全片词"]
    rows = [
        (MergedCandidate(name, None, (), 1, (name,), "", scope="scene" if i < 3 else "film",
                         candidate_id=str(i)), {"value": 2 if i == 1 else 4}, [])
        for i, name in enumerate(names)
    ]
    kept, audit, _ = cluster_scene_candidates(rows, Embedder(), scene_count=2, directory_count=2,
                                              clusterer=clusterer)
    assert [row[0].tag for row in kept] == ["最居中", "全片词"]
    assert audit["clusters"] == [{"representative": "1", "members": ["0", "1", "2"]}]


@pytest.mark.parametrize(("angles", "threshold", "expected"), [
    # Complete linkage 在第二步会把第 3、4 个点合为一簇。
    ([0, 15, 37, 70], 0.15, [(0, 1, 2), (3,)]),
    # 欧氏距离的 average linkage 在第二步会把第 3 个点并入前两个点的簇。
    ([0, 40, 82, 144], 0.54, [(0, 1), (2, 3)]),
])
def test_agglomerative_uses_cosine_average_linkage(angles, threshold, expected):
    radians = np.radians(angles)
    vectors = np.column_stack((np.cos(radians), np.sin(radians)))
    result = agglomerative_cosine_average(vectors, distance_threshold=threshold)
    assert sorted(tuple(cluster.members) for cluster in result.clusters) == expected


@pytest.mark.parametrize(("vectors", "expected"), [
    ([[0., 0.]], [(0,)]),
    ([[0., 0.], [1., 0.], [1., 0.]], [(0,), (1, 2)]),
])
def test_agglomerative_accepts_single_rows_and_zero_vectors(vectors, expected):
    result = agglomerative_cosine_average(np.array(vectors))
    assert sorted(tuple(cluster.members) for cluster in result.clusters) == expected


@pytest.mark.parametrize(("threshold", "cluster_sizes"), [(0.001, [1, 1, 1, 1]), (0.25, [2, 2])])
def test_agglomerative_cut_uses_threshold_instead_of_scene_count(threshold, cluster_sizes):
    from tagplatform.services.generation.open.mtg.merge import MergedCandidate

    rows = [(MergedCandidate(str(i), None, (), 1, (), "", scope="scene", candidate_id=str(i)),
             {}, []) for i in range(4)]

    class Embedder:
        def embed(self, names, *, role):
            radians = np.radians([0, 5, 100, 105])
            return np.column_stack((np.cos(radians), np.sin(radians)))

    clusterer = partial(agglomerative_cosine_average, distance_threshold=threshold)
    kept, audit, _ = cluster_scene_candidates(
        rows, Embedder(), scene_count=1, directory_count=1, clusterer=clusterer,
    )

    assert audit["algorithm"] == "agglomerative_cosine_average"
    assert audit["distance_threshold"] == threshold
    assert "target" not in audit
    assert sorted(len(row["members"]) for row in audit["clusters"]) == cluster_sizes
    assert len(kept) == len(cluster_sizes)


def test_hdbscan_finds_dense_clusters_and_keeps_noise_separate():
    radians = np.radians([0, 2, 8, 89, 90, 95, 230])
    directions = np.column_stack((np.cos(radians), np.sin(radians)))
    vectors = np.vstack((directions, [[0., 0.]]))

    clusters = hdbscan_cosine(vectors).clusters

    assert sorted((tuple(cluster.members), cluster.representative) for cluster in clusters
                  if not cluster.is_noise) == [((0, 1, 2), 1), ((3, 4, 5), 4)]
    assert sorted((tuple(cluster.members), cluster.representative) for cluster in clusters
                  if cluster.is_noise) == [((6,), 6), ((7,), 7)]


def test_hdbscan_keeps_two_candidates_as_separate_noise_points():
    clusters = hdbscan_cosine(np.eye(2)).clusters

    assert [(cluster.representative, cluster.is_noise) for cluster in clusters] == [(0, True), (1, True)]


def test_same_name_in_two_mounted_directories_gets_its_own_definition(
        session, content_fixture, dir_settings):
    content = _scenes(content_fixture, 2)
    scene_ids = [scene.scene_id for scene in content.content.scenes]
    descriptions = {
        "dir_theme": "以长久延宕的仇怨推动情节发展的叙事母题",
        "dir_scene": "以冷色光线和低饱和画面形成疏离感的视觉处理",
    }

    class LLM(_GenerationScript):
        def complete(self, messages, run_id):
            if run_id.endswith(":desc"):
                text = messages[0]["content"]
                directory = "dir_scene" if "微观语义标签" in text else "dir_theme"
                return _result({"items": [{"tag": "边界感", "desc": descriptions[directory]}]})
            return super().complete(messages, run_id)

    def output(key, messages):
        if key.startswith("film-"):
            return _items(("边界感",), scenes=scene_ids)
        if key.startswith("scene-001") and "微观语义标签" in _text(messages):
            return _items(("边界感",))
        return []

    spec = _spec(content, "descriptions", GenerationPolicy(dir_ids=["dir_theme", "dir_scene"]))
    out = OpenTagProducer().produce(spec, LLM(output), MOCK_EMBEDDER)
    assert {tag.target_type for tag in out} == {"content", "scene"}
    assert {tag.dir_id: tag.candidate_description for tag in out} == descriptions
    assert _report(dir_settings, "descriptions")["descriptions"]["filled"] == 2
