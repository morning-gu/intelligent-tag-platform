"""模式 B（开放式生成）测试：MovieTagGen 移植版流水线。

覆盖契约（2026-11 替换后）：
- 多轮生成 → 跨轮归一/语义合并 → judge 三维评分过滤 → 证据校验 → ProducedTag；
- 只有三维分数（relevance≥3 / semantics≥3 / value≥2）与置信度都过线的候选才产出；
- 证据锚点必须落在资产真实场景里，编造的 scene_id 一律淘汰；
- 空目录不报错（全部 generated）；命中目录（相似度 ≥ 阈值）标 catalog；
- LLM / judge 失败显式抛错（任务置 failed，不静默放行）；
- `builds_prompt=True`：runner 不再取 DB 模板。

Mock 说明：`MOCK_LLM` 对生成 prompt 固定返回三个候选（多线叙事/情感张力/
视听风格），对审核 prompt 全部给过线三维分（4/3/3）、confidence=0.9；`MOCK_EMBEDDER`
是哈希伪向量，不同标签近似正交，所以语义合并不额外合并——归一化去重负责合并同名词。
"""

import json
from concurrent.futures import Future
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from conftest import MOCK_EMBEDDER, MOCK_LLM

from tagplatform.capabilities.prompts.open_review import REVIEW_PROMPT
from tagplatform.services.generation import GenerationPolicy, GenerationSpec, movie_memes
from tagplatform.services.generation.base import Evidence
from tagplatform.services.generation.open.mtg import keyframes as keyframes_mod
from tagplatform.services.generation.open.mtg import pipeline as mtg_pipeline
from tagplatform.services.generation.open.mtg import web_candidates
from tagplatform.services.generation.open.mtg.catalog_align import Alignment, BAND_DUPLICATE, BAND_NEW
from tagplatform.services.generation.open.mtg.merge import MergedCandidate
from tagplatform.services.generation.open.mtg.mount_review import review_film_mounts
from tagplatform.services.generation.open.mtg.web_candidates import WebSearch
from tagplatform.services.generation.open.producer import OpenTagProducer
from tagplatform.services.runs.protocol import generation_audit_root
from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.services.tags.library import library_index, try_load_library
from tagplatform.settings import Settings
from tests.library_fixture import DEFAULT_DIRS, add_tags, write_library


def _build_spec(session, content_fixture, run_id: str, policy=None) -> GenerationSpec:
    """组装 spec：open 自拼 prompt，prompt_text 恒为空串（保留签名兼容旧测试）。"""
    return GenerationSpec(
        task_id=f"t-{run_id}", asset_id=content_fixture.asset.asset_id,
        content=content_fixture, policy=policy or GenerationPolicy(),
        prompt_text="", run_id=run_id, library=try_load_library(),
    )


@pytest.fixture
def mtg_settings(tmp_path, monkeypatch):
    """隔离 settings：mock 判定、输出根落临时目录。

    审计落盘目录 = output_root/generation/audit（无 run 目录时的兜底，
    数据层重构 Task 2），读侧经 `_audit_dir(tmp_path)` 取同一路径。
    """
    settings = Settings(
        use_mock_llm=True,
        output_root=str(tmp_path / "outputs"),
    )
    monkeypatch.setattr(mtg_pipeline, "get_settings", lambda: settings)
    return settings


def _audit_dir(tmp_path) -> Path:
    """mtg_settings 夹具下流水线审计的落盘目录（output_root 派生）。"""
    return generation_audit_root(tmp_path / "outputs")


class _JudgeClient:
    """按输入 ID 返回评分，echo_full 模拟旧响应的标签名称回显。"""

    def __init__(self, relevance=4, semantics=3, value=3, confidence=0.9,
                 scenes=None, omit: str | None = None, echo_full: bool = False,
                 quote: str | None = None, value_map: dict | None = None,
                 web_support: dict | None = None):
        self.relevance = relevance
        self.semantics = semantics
        self.value = value
        self.confidence = confidence
        self.scenes = scenes
        self.omit = omit
        self.echo_full = echo_full
        self.quote = quote
        self.value_map = value_map or {}
        self.web_support = web_support or {}
        self.calls = 0

    def complete(self, messages, run_id):
        self.calls += 1
        material = messages[1]["content"]
        if isinstance(material, list):
            material = material[-1]["text"]
        text = material.rsplit("## 待评估标签\n", 1)[1]
        rows, _ = json.JSONDecoder().raw_decode(text)
        items = []
        for row in rows:
            tag = row["name"]
            if tag == self.omit:
                continue
            val = self.value_map.get(tag, self.value)
            value_scores = (
                val if isinstance(val, dict)
                else {"presentation": val, "search": val, "recommendation": val}
            )
            items.append({
                **({"candidate_id": row["id"], "tag": f"{tag}｜旧维度｜旧理由"}
                   if self.echo_full else {"id": row["id"]}),
                "relevance": self.relevance,
                "semantics": self.semantics,
                "value_scores": value_scores,
                "confidence": self.confidence,
                "evidence_scene_ids": self.scenes or [],
                **({"quote": self.quote} if self.quote is not None else {}),
                **({"web_usage_supported": self.web_support.get(tag, False)} if "web_meme" in row else {}),
                "reason": "桩判定",
            })
        content = json.dumps(items, ensure_ascii=False)
        return LLMResponse(content=content, usage={"prompt_tokens": 10,
                                                  "completion_tokens": 5},
                           raw={}, ok=True)


class _FailingLLM:
    def complete(self, messages, run_id):
        return LLMResponse(content="", usage={}, raw={"error": "boom"}, ok=False)


class _GarbageJudge:
    def complete(self, messages, run_id):
        return LLMResponse(content="不是 JSON", usage={}, raw={}, ok=True)


class _FixedGenLLM:
    """固定生成输出的桩：每轮返回给定候选（用于证据/去重用例）。"""

    def __init__(self, items):
        self.items = items

    def complete(self, messages, run_id):
        if run_id.endswith(":semantic-dedup"):
            return LLMResponse(content='{"groups":[]}', usage={}, raw={}, ok=True)
        items = self.items(run_id) if callable(self.items) else self.items
        items = [{"desc": f"{item['tag']}的通用释义", **item} for item in items]
        return LLMResponse(content=json.dumps(items, ensure_ascii=False),
                           usage={"prompt_tokens": 100, "completion_tokens": 20},
                           raw={}, ok=True)


# ---- 主链路 ----


def test_open_end_to_end(session, content_fixture, mtg_settings, tmp_path):
    """单场资产只生成场景级标签，judge 全过后输出带证据的候选。"""
    spec = _build_spec(session, content_fixture, run_id="r1")
    out = OpenTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)

    assert len(out) == 1
    assert out[0].tag_name in {"多线叙事", "情感张力", "视听风格"}
    assert all(t.origin == "generated" and t.tag_id is None for t in out)
    assert all(t.confidence == 0.9 for t in out)
    assert all(t.candidate_type and t.candidate_description for t in out)
    assert all(t.evidence for t in out)
    scene_ids = {s.scene_id for s in content_fixture.content.scenes}
    assert all(e.scene_id in scene_ids for t in out for e in t.evidence)

    # 单场不具备全片级标签的跨场证据条件。
    report = json.loads((_audit_dir(tmp_path) / f"{spec.asset_id}.json").read_text(encoding="utf-8"))
    assert report["version"] == OpenTagProducer.prompt_version
    assert [run["scope"] for run in report["runs"]] == ["scene"]
    assert {m["runs"] for m in report["merged"]} == {1}
    assert {tag.level for tag in out} == {"scene"}
    assert len(report["accepted"]) == 1
    assert report["clustering"]["input"] == 9
    assert len(report["clustering"]["clusters"]) == 1
    timing = report["timing"]
    assert {"generation", "judge", "clustering", "semantic_dedup", "library_alignment"} <= set(
        timing["stages_ms"])
    assert all(value >= 0 for value in timing["stages_ms"].values())
    assert {row["stage"] for row in timing["model_calls"]} >= {"generation", "judge"}
    # judge 原始响应随审计落盘：整片归零时能分清 null / 漏字段 / 格式漂移。
    assert [row["attempt"] for row in report["judge_trace"]["raw"]] == [0]
    assert json.loads(report["judge_trace"]["raw"][0]["content"])


def test_open_judge_rejected_dropped(session, content_fixture, mtg_settings):
    """judge 给低 relevance 分（<3）→ 不进审核队列。"""
    spec = _build_spec(session, content_fixture, run_id="r2")
    out = OpenTagProducer().produce(
        spec, MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(relevance=1))
    assert out == []


def test_open_judge_null_score_dropped(session, content_fixture, mtg_settings):
    """judge 某维给 null（材料不足以区分相邻档）→ 按未过线淘汰，不猜分放行。"""
    spec = _build_spec(session, content_fixture, run_id="r2b")
    out = OpenTagProducer().produce(
        spec, MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(relevance=None))
    assert out == []


def test_open_judge_semantics_floor(session, content_fixture, mtg_settings):
    """semantics=2（名称边界模糊）< 3 → 淘汰；=3 保留。"""
    spec = _build_spec(session, content_fixture, run_id="r2c")
    out = OpenTagProducer().produce(
        spec, MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(semantics=2))
    assert out == []
    kept = OpenTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r2d"), MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(semantics=3))
    assert len(kept) == 1


def test_open_judge_value_floor(session, content_fixture, mtg_settings):
    """加权聚合价值分 < 2.0 → 淘汰；>= 2.0 → 保留（支持两位小数阈值）。"""
    spec = _build_spec(session, content_fixture, run_id="r2e")
    out = OpenTagProducer().produce(
        spec, MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(value=1))
    assert out == []
    # content 权重 (0.30, 0.40, 0.30): (2, 2, 1) -> 1.70 < 2.0 淘汰
    out_float = OpenTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r2e2",
                    policy=GenerationPolicy(dir_ids=["dir_theme"])), MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(
            value={"presentation": 2, "search": 2, "recommendation": 1}))
    assert out_float == []
    # content 权重 (0.30, 0.40, 0.30): (3, 2, 1) -> 2.00 >= 2.0 保留
    kept = OpenTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r2f",
                    policy=GenerationPolicy(dir_ids=["dir_theme"])), MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(
            value={"presentation": 3, "search": 2, "recommendation": 1}))
    assert len(kept) == 1


def test_open_judge_low_confidence_not_dropped(session, content_fixture, mtg_settings):
    """judge 只按三维分/摘录/目录契合过滤，低 confidence 不再触发淘汰。"""
    spec = _build_spec(session, content_fixture, run_id="r3")
    low = OpenTagProducer().produce(
        spec, MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(confidence=0.2))
    assert len(low) == 1
    assert {t.confidence for t in low} == {0.2}

    kept = OpenTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r3b"), MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(confidence=0.6))
    assert len(kept) == 1
    assert {t.confidence for t in kept} == {0.6}


def test_open_missing_verdict_dropped(session, content_fixture, mtg_settings):
    """judge 漏判某候选（omit）→ 该候选按未返回处理，淘汰。"""
    spec = _build_spec(session, content_fixture, run_id="r4")
    out = OpenTagProducer().produce(
        spec, MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(omit="情感张力"))
    assert len(out) == 1 and out[0].tag_name in {"多线叙事", "视听风格"}


def test_open_judge_echoing_full_line_still_matches(session, content_fixture,
                                                   mtg_settings):
    """judge 把整行候选抄进 tag（真实调用出现过）→ 仍能对齐，不误判"未返回"。"""
    spec = _build_spec(session, content_fixture, run_id="r10")
    out = OpenTagProducer().produce(
        spec, MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(echo_full=True))
    assert len(out) == 1
    assert out[0].tag_name in {"多线叙事", "情感张力", "视听风格"}


def test_open_judge_object_wrapped_output_still_parsed(session, content_fixture,
                                                       mtg_settings):
    """判决数组及按 ID 索引的对象均可解析。"""
    class WrappedJudge(_JudgeClient):
        def __init__(self, keyed):
            super().__init__()
            self.keyed = keyed

        def complete(self, messages, run_id):
            assert messages[0] == {"role": "system", "content": REVIEW_PROMPT}
            response = super().complete(messages, run_id)
            verdicts = json.loads(response.content)
            for row in verdicts:
                for key in ("relevance", "semantics"):
                    row[key] = {"reason": "桩判定", "score": row[key]}
                row["value_scores"] = {
                    key: {"reason": "桩判定", "score": score}
                    for key, score in row["value_scores"].items()
                }
            payload = {"reviews": ({row["id"]: row for row in verdicts}
                                   if self.keyed else verdicts)}
            return LLMResponse(content=json.dumps(payload), usage=response.usage,
                               raw={}, ok=True)

    for keyed in (False, True):
        spec = _build_spec(session, content_fixture, run_id="r11")
        out = OpenTagProducer().produce(
            spec, MOCK_LLM, MOCK_EMBEDDER, judge_client=WrappedJudge(keyed))
        assert len(out) == 1


def test_open_scene_evidence_stays_with_source(session, content_fixture, mtg_settings):
    """场景级标签只挂原候选的证据场景。"""
    content = _scene_content(content_fixture, "tt0000003", 2)
    item = {"tag": "多线叙事", "dimension": "叙事",
            "scenes": ["tt0000003_story_001"], "reason": "生成侧"}
    generated = _FixedGenLLM(lambda run: [item] if ":scene-001-" in run else [])
    spec = _build_spec(session, content, "r12", GenerationPolicy(dir_ids=["dir_scene"]))
    out = OpenTagProducer().produce(
        spec, generated, MOCK_EMBEDDER,
        judge_client=_JudgeClient(scenes=["tt0000003_story_001"]))
    assert len(out) == 1
    assert [e.scene_id for e in out[0].evidence] == ["tt0000003_story_000"]


def test_open_film_without_valid_evidence_dropped(session, content_fixture, mtg_settings):
    """全片生成无法引用两个真实场景，输出在进入 Judge 前淘汰。"""
    content = _scene_content(content_fixture, "tt0000005", 2)
    items = [{"tag": "空中楼阁", "dimension": "主题", "scenes": ["不存在_scene"]}]
    garbage = _FixedGenLLM(lambda run: items if ":film-dir-" in run else [])
    spec = _build_spec(session, content, "r5", GenerationPolicy(dir_ids=["dir_theme"]))
    judge = _JudgeClient()
    assert OpenTagProducer().produce(
        spec, garbage, MOCK_EMBEDDER, judge_client=judge) == []
    assert judge.calls == 0


def test_open_catalog_match_sets_catalog_origin(session, content_fixture, mtg_settings):
    """目录里有同名标签 → 按同名规则命中并落 origin=catalog。"""
    add_tags([{"tag_id": "tag_cat_1", "dir_id": "dir_theme",
               "tag_name": "多线叙事", "tag_type": "val_fixed",
               "description": "多线叙事", "status": "active"}])
    spec = _build_spec(session, content_fixture, run_id="r6")
    out = OpenTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)
    hits = [t for t in out if t.origin == "catalog"]
    assert len(hits) == 1
    assert hits[0].tag_id == "tag_cat_1"
    assert isinstance(hits[0].relevance_score, float)
    assert -1.0 <= hits[0].relevance_score <= 1.0
    assert hits[0].candidate_type is None and hits[0].candidate_description is None


# ---- 层级约束（内部把关 + 层级落库） ----


def test_open_film_scope_needs_two_scenes(session, content_fixture, mtg_settings):
    """二阶段候选至少需要两个来源场景，产出保留 film 阶段标记。"""
    content = _scene_content(content_fixture, "tt0000009", 2)
    spec = _build_spec(session, content, "rf", GenerationPolicy(dir_ids=["dir_theme"]))
    scenes = [s.scene_id for s in content.content.scenes]
    film_items = [
        {"tag": "道德堕落", "scenes": scenes[:1]},
        {"tag": "家族权力更迭", "scenes": scenes, "reason": "两场共同支撑"},
    ]
    llm = _FixedGenLLM(lambda run: film_items if ":film-dir-" in run else [])
    out = OpenTagProducer().produce(spec, llm, MOCK_EMBEDDER,
                                    judge_client=_JudgeClient())
    assert [(tag.tag_name, tag.level) for tag in out] == [("家族权力更迭", "film")]


def test_open_film_keeps_scene_gate_after_passing_scores(
        session, content_fixture, mtg_settings, tmp_path):
    content = _scene_content(content_fixture, "tt0000010", 2)
    scenes = [scene.scene_id for scene in content.content.scenes]
    llm = _FixedGenLLM(lambda run: [{"tag": "家族权力更迭", "scenes": scenes}]
                       if ":film-dir-" in run else [])
    spec = _build_spec(session, content, "film-judge-scenes", GenerationPolicy(dir_ids=["dir_theme"]))
    out = OpenTagProducer().produce(
        spec, llm, MOCK_EMBEDDER,
        judge_client=_JudgeClient(scenes=[scenes[0], scenes[0], "不存在的场景"]))
    assert out == []
    report = json.loads(
        (_audit_dir(tmp_path) / f"{spec.asset_id}.json").read_text(encoding="utf-8"))
    assert report["verdicts"][0]["score_pass"] is True
    assert report["verdicts"][0]["relevance"] == 4
    assert report["dropped"][0]["why"] == "全片级但只有单场支撑"


def test_open_two_rounds_use_isolated_scenes_and_share_content_directory_budget(
        session, content_fixture, mtg_settings, tmp_path, monkeypatch):
    content = _scene_content(content_fixture, "tt0000018", 3)
    for index, scene in enumerate(content.content.scenes):
        scene.description = f"仅属于场景{index}的独立识别文字"
    scenes = content.content.scenes
    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"test frame")
    monkeypatch.setattr(keyframes_mod, "plan_scene_frames",
                        lambda *args, **kwargs: {scenes[0].scene_id: (frame,)})
    spec = _build_spec(session, content, "two-rounds", GenerationPolicy(dir_ids=["dir_theme"]))
    calls = []

    class TwoRoundLLM:
        def complete(self, messages, run_id):
            if ":film-dir-" not in run_id and ":scene-" not in run_id:
                return MOCK_LLM.complete(messages, run_id)
            parts = messages[0]["content"]
            text = parts[0]["text"]
            calls.append(run_id)
            if ":film-dir-" in run_id:
                assert content.asset.title in text
                assert all(scene.description in text for scene in scenes)
                context = json.loads(text.split("## 第一轮逐场候选\n")[1])
                assert [item["scene_id"] for item in context] == [s.scene_id for s in scenes]
                assert [len(item["tags"]) for item in context] == [1, 1, 0]
                assert context[0]["tags"][0]["tag"] == "开场冲突"
                assert context[0]["tags"][0]["reason"] == "场景理由"
                assert "最多 5 条" in parts[-1]["text"]
                items = [
                    {"tag": "伪跨场", "scope": "film", "scenes": [scenes[0].scene_id, "ghost"]},
                    *[{"tag": tag, "scope": "film", "scenes": [s.scene_id for s in scenes]}
                      for tag in ("秩序崩解", "人物蜕变", "超出预算")],
                ]
            elif ":scene-" in run_id:
                index = int(run_id.split(":scene-", 1)[1].split("-dir-", 1)[0]) - 1
                assert scenes[index].description in text
                assert content.asset.title in text
                assert content.content.summary in text
                assert all(s.description not in text for s in scenes if s != scenes[index])
                assert sum(p["type"] == "image_url" for p in parts) == (1 if index == 0 else 0)
                assert "最多 3 条" in parts[-1]["text"]
                tags = ["开场冲突", "孤立处境"]
                items = ([{"tag": tags[index], "scope": "scene",
                           "scenes": [scenes[index].scene_id], "reason": "场景理由"}]
                         if index < 2 else [])
            items = [{"desc": f"{item['tag']}的通用释义", **item} for item in items]
            return LLMResponse(content=json.dumps({"tags": items}), usage={}, raw={}, ok=True)

    out = OpenTagProducer().produce(spec, TwoRoundLLM(), MOCK_EMBEDDER,
                                    judge_client=_JudgeClient())
    assert [call.rsplit(":", 1)[1] for call in calls[:4]] == [
        "scene-001-dir-001", "scene-002-dir-001", "scene-003-dir-001", "film-dir-001"]
    assert {(tag.tag_name, tag.level) for tag in out} == {
        ("秩序崩解", "film"), ("人物蜕变", "film")}
    report = json.loads((_audit_dir(tmp_path) / f"{spec.asset_id}.json").read_text(encoding="utf-8"))
    assert [(run["scope"], run["calls"], run["items"]) for run in report["runs"]] == [
        ("scene", 3, 2), ("film", 1, 3)]
    assert any(row["tag"] == "超出预算" and "2 条产出上限" in row["why"]
               for row in report["dropped"])


def test_open_web_candidates_share_judge_and_content_directory_cap(
        session, content_fixture, mtg_settings, tmp_path, monkeypatch):
    content = _scene_content(content_fixture, "tt0000019", 3)
    content.content.scenes[0].description = "完整的影片证据" * 50
    scenes = [scene.scene_id for scene in content.content.scenes]
    spec = _build_spec(session, content, "web", GenerationPolicy(
        max_tags_per_dir=1, dir_ids=["dir_theme"],
        web_memes_enabled=True, web_memes_provider="qianfan",
    ))

    def web_candidate(index, term, level="highlight"):
        meme = movie_memes.Candidate(
            term=term, hint="定型说法", category="film_derived", scope="this_film", film_link="影片线索",
            usage_claim="观众二创", confidence="corroborated",
            evidence=[{"url": "https://example.com/a", "title": "二创", "quotation": "观众用法"}],
        )
        return MergedCandidate(term, None, (), 1, (), meme.film_link, desc=meme.hint, scope=level,
                               dir_raw="dir_theme", candidate_id=f"web-{index}", web_meme=meme)

    web_rows = [web_candidate(1, "全场、都懂"), web_candidate(2, "名场面热句"),
                web_candidate(3, "无网络用例"), web_candidate(4, "无足够全片依据", "film"),
                web_candidate(5, "观众流行简称"), web_candidate(6, "戏外复用热词")]
    future = Future()
    future.set_result((web_rows, {"status": "completed", "submitted": 6, "bound": 6}))
    def mock_web_search(*args, enabled, provider):
        assert enabled
        return WebSearch({}, future=future)

    monkeypatch.setattr(mtg_pipeline, "start_web_search", mock_web_search)
    generated = _FixedGenLLM(
        lambda run_id: [{"tag": name, "scope": "film", "scenes": scenes}
                        for name in ("全场都懂", "生成配额淘汰")]
        if "film-dir-" in run_id else [],
    )
    judge = _JudgeClient(
        scenes=scenes[:1], value_map={"全场都懂": 4, "全场、都懂": 4, "名场面热句": {
            "presentation": 4, "search": 4, "recommendation": 3,
        }},
        web_support={row.tag: row.tag != "无网络用例" for row in web_rows},
    )
    complete = judge.complete

    def judge_with_two_film_scenes(messages, run_id):
        result = complete(messages, run_id)
        material = messages[1]["content"]
        labels = json.loads(material.rsplit("## 待评估标签\n", 1)[1])
        scores = json.loads(result.content)
        for label, score in zip(labels, scores, strict=True):
            if label["name"] in ("全场都懂", "生成配额淘汰"):
                score["evidence_scene_ids"] = scenes[:2]
        result.content = json.dumps(scores)
        return result

    judge.complete = judge_with_two_film_scenes
    out = OpenTagProducer().produce(spec, generated, MOCK_EMBEDDER, judge_client=judge)
    assert {t.tag_name: t.candidate_sources for t in out} == {
        "全场都懂": ["film", "web"], "名场面热句": ["web"],
    }
    assert {t.dir_id for t in out} == {"dir_theme"}
    by_name = {t.tag_name: t for t in out}
    assert by_name["全场都懂"].web_memes[0]["term"] == "全场、都懂"
    assert by_name["名场面热句"].level == "highlight"
    assert [item.scene_id for item in by_name["名场面热句"].evidence] == scenes[:1]
    assert by_name["名场面热句"].evidence[0].description == content.content.scenes[0].description
    report = json.loads((_audit_dir(tmp_path) / f"{spec.asset_id}.json").read_text(encoding="utf-8"))
    assert report["accepted"][0]["merged_candidate_ids"] == ["web-1"]
    assert {row["tag"]: row["why"] for row in report["dropped"]
            if "2 条产出上限" not in row["why"]} == {
        "全场、都懂": "同一挂载点已有本次产出的相同标签",
        "无网络用例": "网页摘录不足以支撑实际用法",
        "无足够全片依据": "全片级但只有单场支撑",
    }
    assert {row["tag"] for row in report["dropped"] if "2 条产出上限" in row["why"]} == {
        "生成配额淘汰", "观众流行简称", "戏外复用热词",
    }


@pytest.mark.parametrize("response_kind", ["valid", "unknown_id", "truncated"])
def test_open_semantic_dedup_filters_all_sources_before_library_alignment(
        session, content_fixture, mtg_settings, tmp_path, monkeypatch, response_kind):
    content = _scene_content(content_fixture, "tt0000061", 3)
    scene_ids = [scene.scene_id for scene in content.content.scenes]
    spec = _build_spec(session, content, "semantic-dedup", GenerationPolicy(
        dir_ids=["dir_theme"], web_memes_enabled=True, web_memes_provider="qianfan",
    ))
    mtg_settings.open_library_verify_enabled = False
    meme = movie_memes.Candidate(
        term="复仇终成空", hint="复仇计划失败", category="film_derived",
        scope="this_film", film_link="影片线索", usage_claim="观众二创", confidence="corroborated",
        evidence=[{"url": "https://example.com/a", "title": "二创", "quotation": "观众用法"}],
    )
    future = Future()
    future.set_result(([MergedCandidate(
        meme.term, None, (), 1, (), meme.film_link, desc=meme.hint, scope="highlight",
        dir_raw="dir_theme", candidate_id="web-1", web_meme=meme,
    )], {"status": "completed"}))
    monkeypatch.setattr(mtg_pipeline, "start_web_search",
                        lambda *args, **kwargs: WebSearch({}, future=future))

    scene_names = {"踏上复仇路", "替父寻仇"}
    gen = _FixedGenLLM(lambda run_id: [
        {"tag": "复仇失败", "scope": "film", "scenes": scene_ids},
        {"tag": "未过审词", "scope": "film", "scenes": scene_ids},
    ] if ":film-dir-" in run_id else [{"tag": name} for name in sorted(scene_names)])
    judge = _JudgeClient(scenes=scene_ids[:2], value_map={"复仇失败": 4, "未过审词": 1},
                         web_support={meme.term: True})
    judge_complete = judge.complete
    gen_complete = gen.complete
    dedup_inputs = []
    alignment_inputs = []
    align = mtg_pipeline._align_and_verify_candidates

    def score(messages, run_id):
        result = judge_complete(messages, run_id)
        rows = json.loads(messages[1]["content"].rsplit("## 待评估标签\n", 1)[1])
        scores = json.loads(result.content)
        for row, verdict in zip(rows, scores, strict=True):
            if row["name"] == "复仇失败":
                verdict["relevance"] = 3
            if row["name"] == meme.term:
                verdict["semantics"] = 4
        result.content = json.dumps(scores)
        return result

    def group(messages, run_id):
        if not run_id.endswith(":semantic-dedup"):
            return gen_complete(messages, run_id)
        candidates = json.loads(messages[1]["content"])
        dedup_inputs.append(candidates)
        # 模型先写两个生成词，再报告与网络热梗重复的一对。
        groups = [[1, 2], [2, 99 if response_kind == "unknown_id" else 3]]
        raw = {"choices": [{"finish_reason": "length"}]} if response_kind == "truncated" else {}
        return LLMResponse(content=json.dumps({"groups": groups}), usage={}, raw=raw, ok=True)

    def record_alignment(settings, spec, llm, embedder, library, accepted, **kwargs):
        alignment_inputs.append([(candidate.tag, candidate.source, candidate.dir_raw)
                                 for candidate, _, _ in accepted])
        return align(settings, spec, llm, embedder, library, accepted, **kwargs)

    judge.complete = score
    gen.complete = group
    monkeypatch.setattr(mtg_pipeline, "_align_and_verify_candidates", record_alignment)
    out = OpenTagProducer().produce(spec, gen, MOCK_EMBEDDER, judge_client=judge)

    (request,) = dedup_inputs
    assert all(set(row) == {"id", "name", "description"} for row in request)
    scene_rep, film_name, web_name = [row["name"] for row in request]
    assert scene_rep in scene_names
    assert (film_name, web_name) == ("复仇失败", meme.term)
    report = json.loads((_audit_dir(tmp_path) / f"{spec.asset_id}.json").read_text(encoding="utf-8"))
    assert report["clustering"]["input"] == 2
    dedup = report["semantic_dedup"]
    assert dedup["usage"]["calls"] == 1
    (call,) = [call for call in report["timing"]["model_calls"] if call["stage"] == "semantic_dedup"]
    assert call["elapsed_ms"] >= 0 and call["attempt"] == 0
    if response_kind == "valid":
        assert alignment_inputs == [[(meme.term, "web", "dir_theme")]]
        assert [(tag.tag_name, tag.candidate_sources, tag.dir_id) for tag in out] == [
            (meme.term, ["web"], "dir_theme"),
        ]
        assert dedup["status"] == "completed" and dedup["kept"] == 1
        (decision,) = dedup["groups"]
        assert decision["kept_candidate_id"] == "web-1"
        assert {row["tag"]: row["score"] for row in decision["members"]} == {
            scene_rep: 3.3, "复仇失败": 3.4, meme.term: 3.6,
        }
        assert {row["tag"] for row in report["dropped"] if row["why"] == "语义判重淘汰"} == {
            scene_rep, "复仇失败",
        }
    else:
        assert [row[0] for row in alignment_inputs[0]] == [scene_rep, film_name, web_name]
        assert dedup["status"] == "failed" and dedup["kept"] == 3
        assert dedup["groups"] == []


@pytest.mark.parametrize("provider", ["qianfan", "bocha"])
@pytest.mark.parametrize("selected_key", ["selected-test-key", ""])
def test_open_web_search_uses_only_selected_provider(
        content_fixture, monkeypatch, provider, selected_key):
    settings = Settings(
        _env_file=None, use_mock_llm=False, mtg_judge_enabled=True,
        baidu_search_api_key=selected_key if provider == "qianfan" else "other-test-key",
        bocha_search_api_key=selected_key if provider == "bocha" else "other-test-key",
    )
    scheduled = []
    pending = Future()

    def submit(fn, *args):
        scheduled.append(args[3])
        return pending

    monkeypatch.setattr(web_candidates._pool, "submit", submit)
    search = web_candidates.start_web_search(
        settings, content_fixture, [], object(), enabled=True, provider=provider,
    )

    assert search.audit["provider"] == provider
    if selected_key:
        assert scheduled == [provider]
    else:
        assert scheduled == []
        assert search.audit["status"] == "unconfigured"


def test_open_producer_passes_policy_web_memes_provider_to_web_search(
        session, content_fixture, mtg_settings, monkeypatch):
    seen_providers = []

    def fake_start_web_search(*args, enabled, provider):
        assert enabled is True
        seen_providers.append(provider)
        return WebSearch({"status": "skipped", "provider": provider})

    monkeypatch.setattr(mtg_pipeline, "start_web_search", fake_start_web_search)
    spec = _build_spec(session, content_fixture, "web-provider", GenerationPolicy(
        dir_ids=["dir_theme"], web_memes_enabled=True, web_memes_provider="bocha",
    ))
    OpenTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)
    assert seen_providers == ["bocha"]


def test_open_web_search_uses_complete_film_summary(content_fixture, monkeypatch):
    content_fixture.content.summary = "剧情摘要" * 350 + "片尾线索"
    monkeypatch.setattr(movie_memes, "model_client", lambda _: nullcontext(object()))
    monkeypatch.delenv("TAGPLT_MTG_WEB_MEMES_SEARCH_BUDGET", raising=False)

    def run_search(client, session):
        assert session.messages[1]["content"].endswith(content_fixture.content.summary)
        assert session.trace["remaining_searches"] == 10
        assert session.trace["require_full_budget"] is True
        return {"candidates": []}

    monkeypatch.setattr(movie_memes, "run_search", run_search)
    settings = Settings(_env_file=None, mtg_modalities="script")
    candidates, audit = web_candidates._discover(settings, content_fixture, [], "qianfan", float("inf"))
    assert candidates == [] and audit["status"] == "completed"


_VALID_WEB_BINDING = ' {"bindings":[{"id":"web-1","dir_id":"dir_theme","level":"highlight","desc":"名场面"}]} '


@pytest.mark.parametrize(("responses", "status"), [
    ([(_VALID_WEB_BINDING, "stop")], "completed"),
    ([("  \n", "stop"), (_VALID_WEB_BINDING, "stop")], "completed"),
    ([(_VALID_WEB_BINDING, "length"), (_VALID_WEB_BINDING, "stop")], "completed"),
    ([('{"bindings":[{"desc":"未闭合', "stop"), (_VALID_WEB_BINDING, "stop")], "completed"),
    ([("", "length"), ('{"bindings":[', None)], "failed"),
    ([('{"unexpected":[]}', "stop")], "failed"),
], ids=["success", "empty", "length", "unmarked-truncation", "retry-exhausted", "wrong-schema"])
def test_web_binding_retry_and_raw_response_audit(content_fixture, monkeypatch, responses, status):
    submitted = {
        "term": "测试热梗", "hint": "名场面称呼", "category": "film_derived", "scope": "this_film",
        "film_link": "影片里的名场面", "usage_claim": "观众讨论", "confidence": "corroborated",
        "evidence": [{"url": "https://example.com/a", "title": "影评", "quotation": "用法原文"}],
    }
    monkeypatch.setattr(movie_memes, "run_search", lambda *_: {"candidates": [submitted]})

    streams = []
    for raw, finish_reason in responses:
        parts = [SimpleNamespace(delta=SimpleNamespace(content=part), finish_reason=None)
                 for part in (raw[:5], raw[5:])]
        parts.append(SimpleNamespace(delta=SimpleNamespace(content=None), finish_reason=finish_reason))
        streams.append(nullcontext([SimpleNamespace(model="test-model", choices=[part]) for part in parts]))
    create = Mock(side_effect=streams)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(movie_memes, "model_client", lambda _: nullcontext(client))
    settings = Settings(_env_file=None, use_mock_llm=False, mtg_judge_enabled=True,
                        baidu_search_api_key="test")
    search = web_candidates.start_web_search(
        settings, content_fixture, [{"dir_id": "dir_theme"}], object(),
        enabled=True, provider="qianfan")
    tags = search.collect()

    assert search.audit["status"] == status
    assert [tag.tag for tag in tags] == (["测试热梗"] if status == "completed" else [])
    limits = [24000, 32000][:len(responses)]
    assert [invocation.kwargs["max_tokens"] for invocation in create.call_args_list] == limits
    calls = search.audit["binding_calls"]
    assert [(call["raw"], call["finish_reason"]) for call in calls] == responses
    assert [call["max_tokens"] for call in calls] == limits
    assert [call["attempt"] for call in calls] == list(range(len(responses)))
    assert [("parse_error" in call) for call in calls] == [
        i < len(responses) - 1 or status == "failed" for i in range(len(responses))
    ]
    assert all(call["ok"] and call["elapsed_ms"] >= 0 for call in calls)


def test_web_search_timeout_preserves_completed_binding_attempt():
    running = Future()
    assert running.set_running_or_notify_cancel()
    first_call = {"raw": "", "finish_reason": "length", "max_tokens": 24000}
    calls = [first_call]
    search = WebSearch({"status": "running"}, future=running, binding_calls=calls)

    assert search.collect() == []
    assert search.audit["status"] == "timeout"
    calls.append({"max_tokens": 32000})
    assert search.audit["binding_calls"] == [first_call]


def test_web_search_timeout_cancels_pending_work():
    pending = Future()
    search = WebSearch({"status": "running"}, future=pending)

    assert search.collect() == []
    assert search.audit["status"] == "timeout"
    assert pending.cancelled()


# ---- 队列治理：Judge 评分门槛和价值排序 ----


@pytest.mark.parametrize("quote", [None, "这句原文根本不在影片内容里"])
def test_open_judge_score_does_not_depend_on_quote(session, content_fixture,
                                                    mtg_settings, tmp_path, quote):
    spec = _build_spec(session, content_fixture, run_id="rq1")
    out = OpenTagProducer().produce(
        spec, MOCK_LLM, MOCK_EMBEDDER,
        judge_client=_JudgeClient(quote=quote))
    assert len(out) == 1
    report = json.loads((_audit_dir(tmp_path) / f"{spec.asset_id}.json").read_text(encoding="utf-8"))
    assert all(row["relevance"] == 4 and "quote" not in row for row in report["verdicts"])


def test_open_judge_requires_one_specific_use(session, content_fixture, mtg_settings, tmp_path):
    spec = _build_spec(session, content_fixture, run_id="rq3")
    out = OpenTagProducer().produce(
        spec, MOCK_LLM, MOCK_EMBEDDER, judge_client=_JudgeClient(value=2))
    assert out == []
    report = json.loads((_audit_dir(tmp_path) / f"{spec.asset_id}.json").read_text(encoding="utf-8"))
    assert all(row["value"] == 2 and row["score_pass"] is False for row in report["verdicts"])
    assert all("呈现、搜索、推荐均低于 3 分" in row["why"] for row in report["dropped"])


def test_open_value_orders_queue(session, content_fixture, mtg_settings):
    """队列先按 judge 加权 value 精确小数分降序排：3.10 排在 2.80 前。"""
    content = _scene_content(content_fixture, "tt0000030", 2)
    spec = _build_spec(session, content, "rq2", GenerationPolicy(dir_ids=["dir_theme"]))
    scenes = [s.scene_id for s in content.content.scenes]
    items = [{"tag": tag, "desc": f"{tag}通用释义", "scenes": scenes} for tag in ("次要标签", "核心标签")]
    llm = _FixedGenLLM(lambda run: items if ":film-dir-" in run else [])
    out = OpenTagProducer().produce(
        spec, llm, MOCK_EMBEDDER,
        judge_client=_JudgeClient(value_map={
            # content 权重 0.30/0.40/0.30 -> 核心标签=3.10, 次要标签=2.80
            "核心标签": {"presentation": 3, "search": 4, "recommendation": 2},
            "次要标签": {"presentation": 4, "search": 2, "recommendation": 2},
        }))
    assert [tag.tag_name for tag in out] == ["核心标签", "次要标签"]


def test_content_top_ten_and_final_directory_caps_in_mixed_scope_task(
        session, content_fixture, mtg_settings):
    content = _scene_content(content_fixture, "tt0000062", 4)
    scene = content.content.scenes[0]
    scene.character_ids = ["character-1"]
    content_dirs = ["dir_theme", *(f"dir_extra_{index}" for index in range(5))]
    write_library(dirs=[*DEFAULT_DIRS, *(
        {"dir_id": dir_id, "dir_name": dir_id, "dir_type": "dir_dynamic",
         "applicable_scope": "content", "level": 1} for dir_id in content_dirs[1:]
    )])
    spec = _build_spec(session, content, "mixed-content-quota")
    library = library_index(spec.library, MOCK_EMBEDDER)
    accepted, alignment, cluster_sizes = [], {}, {}
    evidence = [Evidence(scene.scene_id, 0, 1000, "测试证据")]

    def add(name, directory, stage, value, similarity, *, matched_id=None):
        candidate_id = f"{stage}-{len(accepted)}"
        accepted.append((MergedCandidate(
            name, None, (scene.scene_id,), 1, (), "证据", scope=stage,
            dir_raw=directory, candidate_id=candidate_id,
        ), {"confidence": 0.9, "value": value}, evidence))
        cluster_sizes[candidate_id] = 3
        if matched_id:
            alignment[name] = Alignment(BAND_DUPLICATE, "同名", name, matched_id, similarity)
        else:
            alignment[name] = Alignment(BAND_NEW, "新词", cosine=similarity)

    add("二阶段低分", "dir_theme", "film", 3, 0.1)
    add("二阶段高相似度", "dir_theme", "film", 4, 0.9)
    add("一阶段高分", "dir_theme", "scene", 4, 0.25)
    # 库内命中移到 dir_theme，应与其中的新词共享两个名额。
    add("复仇", "dir_scene", "scene", 4, 0.1, matched_id="tag_revenge")
    # 二阶段库词改挂场景，使用二阶段的非全片级配额。
    add("剧情反转", "dir_theme", "film", 3.5, 0.2, matched_id="tag_twist")
    for index, directory in enumerate(content_dirs[1:]):
        value = 3 if index == 4 else 4
        for position in range(2):
            add(f"全片候选{index}-{position}", directory, "film", value, 0.30 + position / 10)
    for directory in ("dir_scene", "dir_char"):
        for position in range(2 if directory == "dir_scene" else 3):
            add(f"{directory}-{position}", directory, "scene", 3, 0.5)

    plans = {candidate.tag: mtg_pipeline._plan(alignment, mtg_settings, candidate)
             for candidate, _, _ in accepted}
    tags, _, _, truncated = mtg_pipeline._assign_tag_dirs(
        spec, content, library, spec.library, accepted, plans, alignment, [],
        stage_limits=mtg_pipeline._plan_generation_limits(content),
        cluster_sizes=cluster_sizes,
    )
    content_tags = [tag for tag in tags if tag.target_type == "content"]
    assert len(content_tags) == 10
    assert [(tag.tag_name, tag.origin) for tag in content_tags[:2]] == [
        ("复仇", "catalog"), ("一阶段高分", "generated"),
    ]
    assert {tag.dir_id for tag in content_tags} == set(content_dirs[:-1])
    assert all(sum(tag.dir_id == directory for tag in content_tags) == 2
               for directory in content_dirs[:-1])
    other_scopes = [(tag.dir_id, tag.target_type) for tag in tags if tag.target_type != "content"]
    assert other_scopes == [("dir_scene", "scene")] * 3 + [("dir_char", "character")] * 3
    assert {candidate.tag for candidate, _, _ in truncated} >= {"全片候选4-0", "全片候选4-1"}


def test_film_mount_review_uses_final_tags_and_leaves_quota_for_backfill(
        session, content_fixture, mtg_settings):
    content = _scene_content(content_fixture, "tt0000063", 2)
    spec = _build_spec(session, content, "mount-review")
    scenes = tuple(scene.scene_id for scene in content.content.scenes)
    evidence = [Evidence(scenes[0], 0, 1, "局部依据")]
    rows = [
        ("标准标签的别名", "dir_scene", "film", 4.0),
        ("未返回判定", "dir_theme", "film", 3.9),
        ("全片候选甲", "dir_theme", "film", 3.8),
        ("全片候选乙", "dir_theme", "film", 3.7),
        ("局部事件", "dir_scene", "scene", 3.6),
    ]
    accepted = [
        (MergedCandidate(name, None, scenes, 1, (), "生成理由", scope=stage,
                         dir_raw=directory, candidate_id=f"{stage}-{index}"),
         {"confidence": 0.9, "value": value}, evidence)
        for index, (name, directory, stage, value) in enumerate(rows)
    ]
    alignment = {"标准标签的别名": Alignment(BAND_DUPLICATE, "库内词", "复仇", "tag_revenge", 1.0)}
    plans = {candidate.tag: mtg_pipeline._plan(alignment, mtg_settings, candidate)
             for candidate, _, _ in accepted}
    calls = []

    class MountClient:
        def complete(self, messages, run_id):
            assert messages[0]["content"].startswith("## 全片级标签挂载复核")
            body, labels = messages[1]["content"].split("## 待复核挂载\n")
            assert "整片内容" in body
            labeled = json.loads(labels)
            calls.append(labeled)
            reviews = [{"id": row["id"], "keep": row["name"] != "复仇", "reason": "复核理由"}
                       for row in labeled if row["name"] != "未返回判定"]
            return LLMResponse(json.dumps({"reviews": reviews}), usage={}, raw={}, ok=True)

    audit = {"calls": [], "decisions": [], "usage": {}}
    dropped = []
    tags, _, replacements, _ = mtg_pipeline._assign_tag_dirs(
        spec, content, library_index(spec.library, MOCK_EMBEDDER), spec.library,
        accepted, plans, alignment, dropped,
        stage_limits=mtg_pipeline._plan_generation_limits(content), cluster_sizes={},
        mount_reviewer=partial(review_film_mounts, MountClient(), "整片内容", []),
        mount_review_audit=audit,
    )

    assert [(row["name"], row["dir_id"], row["target_type"]) for row in calls[0]] == [
        ("复仇", "dir_theme", "content"), ("未返回判定", "dir_theme", "content"),
        ("全片候选甲", "dir_theme", "content"), ("全片候选乙", "dir_theme", "content"),
    ]
    assert [row["name"] for row in calls[1]] == ["未返回判定"]
    assert [(tag.tag_name, tag.target_type) for tag in tags] == [
        ("全片候选甲", "content"), ("全片候选乙", "content"), ("局部事件", "scene"),
    ]
    assert replacements == []
    assert [row["why"] for row in dropped] == [
        "全片级挂载复核未通过", "全片级挂载复核未取得判定",
    ]
    assert [row["keep"] for row in audit["decisions"]] == [False, None, True, True]
    assert audit["usage"]["calls"] == 2


# ---- 失败语义 ----


def test_open_llm_failure_raises(session, content_fixture, mtg_settings):
    spec = _build_spec(session, content_fixture, run_id="r8")
    with pytest.raises(RuntimeError, match="LLM 调用失败"):
        OpenTagProducer().produce(spec, _FailingLLM(), MOCK_EMBEDDER)


def test_open_judge_parse_failure_raises(session, content_fixture, mtg_settings, tmp_path):
    """judge 两次都解析失败 → JudgeError（任务应 failed，不放行）。"""
    from tagplatform.services.generation.open.mtg.judge import JudgeError
    spec = _build_spec(session, content_fixture, run_id="r9")
    with pytest.raises(JudgeError):
        OpenTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER,
                                  judge_client=_GarbageJudge())

    audit = json.loads((_audit_dir(tmp_path) / f"{spec.asset_id}.json").read_text(encoding="utf-8"))
    assert {row["tag"] for row in audit["merged"]} == {"多线叙事", "情感张力", "视听风格"}
    assert all(row["scope"] == "scene" for row in audit["merged"])
    assert len(audit["judge_trace"]["errors"]) == 2


# ---- 关键帧装配 ----


def _scene_content(content_fixture, movie_id: str, count: int):
    """复制 fixture 的首场景成 count 个场景，场景 id 用 movie_id 前缀。"""
    content = content_fixture.model_copy(deep=True)
    content.asset.asset_id = f"movie_{movie_id}"
    base = content.content.scenes[0]
    scenes = []
    for i in range(count):
        scene = base.model_copy(deep=True)
        scene.scene_id = f"{movie_id}_story_{i:03d}"
        scene.time_range.start_ms = i * 60000
        scene.time_range.end_ms = i * 60000 + 60000
        scenes.append(scene)
    content.content.scenes = scenes
    return content


def test_plan_scene_frames_caps_per_scene_then_shares_total(tmp_path, content_fixture):
    content = _scene_content(content_fixture, "tt0000001", 3)
    first, second, missing = [scene.scene_id for scene in content.content.scenes]
    frames = tmp_path / "frames"
    frames.mkdir()
    for scene_id in (first, second, "unused_scene"):
        for i in (1, 2, 3):
            (frames / f"{scene_id}_frame_{i}.jpg").touch()
    available = keyframes_mod.plan_scene_frames(content, tmp_path, per_scene=2)
    assert available == {
        first: (frames / f"{first}_frame_1.jpg", frames / f"{first}_frame_2.jpg"),
        second: (frames / f"{second}_frame_1.jpg", frames / f"{second}_frame_2.jpg"),
        missing: (),
    }
    limited = keyframes_mod.plan_scene_frames(content, tmp_path, per_scene=2, max_frames=3)
    assert limited == {first: available[first], second: available[second][:1], missing: ()}


# ---- settings 透传（开放评测 per-run 副本的传递通路） ----


def test_run_open_generation_honors_explicit_settings(session, content_fixture,
                                                     mtg_settings, tmp_path):
    """显式传 run 级 settings 副本 + report_dir：审计重定向 + 文本模态，
    回退目录零写入。

    开放评测给每次 run 传 `get_settings()` 的 model_copy（只改模态）与
    report_dir=run 的 audit/（Task 2 参数化），不得影响进程级配置——
    所以重定向生效的同时，get_settings 兜底的审计目录必须一个字节都
    不写。
    """
    spec = _build_spec(session, content_fixture, run_id="r-explicit")
    run_settings = mtg_settings.model_copy(update={
        "mtg_modalities": "script,dialogue"})
    out = OpenTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER,
                                    settings=run_settings, report_dir=tmp_path)

    assert len(out) == 1
    assert out[0].tag_name in {"多线叙事", "情感张力", "视听风格"}
    # 1) 审计恰一份，落在重定向目录（按 spec 资产维度命名，Task 7 起）。
    audits = list(tmp_path.glob("*.json"))
    assert [p.name for p in audits] == [f"{spec.asset_id}.json"]
    # 2) 文本模态：视频帧相关字段为 0 / 只剩文本两模态。
    report = json.loads(audits[0].read_text(encoding="utf-8"))
    assert report["frames"] == 0
    assert report["params"]["modalities"] == ["dialogue", "script"]
    # 3) report_dir 未传时的兜底目录（output_root/generation/audit）无新
    #    文件——连目录都不该建出来。
    audit_dir = _audit_dir(tmp_path)
    assert not audit_dir.exists() or list(audit_dir.iterdir()) == []


def test_run_open_generation_settings_none_falls_back(session, content_fixture,
                                                      mtg_settings, tmp_path):
    """settings=None：回落 get_settings()，审计落兜底目录。

    沿用 `mtg_settings` 夹具的 monkeypatch 风格：get_settings 返回定制
    settings，settings=None 时审计必须落进它派生的
    output_root/generation/audit——证明回退被使用。
    """
    spec = _build_spec(session, content_fixture, run_id="r-fallback")
    out = mtg_pipeline.run_open_generation(spec, MOCK_LLM,
                                           MOCK_EMBEDDER, settings=None)

    assert len(out) == 1
    assert out[0].tag_name in {"多线叙事", "情感张力", "视听风格"}
    assert (_audit_dir(tmp_path) / f"{spec.asset_id}.json").exists()
