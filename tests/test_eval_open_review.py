"""开放评测复判评审（复判 Task 6）：与生产 judge 同构调用 + 双 dict 返回契约。

评审侧与 judge 共用统一请求 builder（render_verdict_request 单 user 消息）、
同一解析器与同一批循环（run_verdicts，judge 同款策略：固定 20 条一批、
漏判带提示补试一轮、名称兜底开）——引擎行为本身已在 test_mtg_verdicts.py
钉死，这里钉的是 open_review 包装层的：

- 请求形状（B 请求与 judge 同构：单 user 消息、统一 header、8 键条目表
  JSON、共享 criteria/输出规范、无 system 消息、无旧「## 待评估标签」节）；
- 返回契约：({entry id: 终判}, {entry id: 错误串})——终判顶层恰 4 键
  （relevance/semantics/value/reason），失败行/漏判不再回填进行、不再抛
  ReviewRequestError（引擎 errors dict 语义）；
- calibre：same_model 基准 = settings.mtg_judge_model、pass_mode =
  agreement、batch_mode = batch；
- mock 路径（MockLLMClient 统一分流）消化 8 键条目表。
"""
from __future__ import annotations

import json

import pytest

from tagplatform.capabilities.llm import LLMResponse, MockLLMClient, OpenAIClient
from tagplatform.capabilities.prompts.open_review import (
    REVIEW_PROMPT_VERSION as _CANONICAL_VERSION,
)
from tagplatform.schemas import ContentJSON
from tagplatform.services.eval.open_review import (
    REVIEW_PROMPT_VERSION,
    ReviewRequestError,
    make_review_client,
    review_calibre,
    review_movie_tags,
)
from tagplatform.settings import Settings

QUOTE = "我要逃离这个被安排好的世界"


def _content() -> ContentJSON:
    return ContentJSON.model_validate({
        "schema_version": "1.0",
        "asset": {"asset_id": "m1", "asset_type": "movie", "title": "逃离摄影棚",
                  "duration_ms": 60000},
        "content": {
            "summary": "一名察觉生活处处被安排的男子决意查出真相并逃离。",
            "characters": [{"character_id": "c1", "name": "陈晓",
                            "description": "察觉异常的男主角"}],
            "scenes": [{
                "scene_id": "scene_001",
                "time_range": {"start_ms": 0, "end_ms": 30000},
                "description": "陈晓在小镇街道晨跑，电台广播精准说出他的行踪",
                "dialogues": [{"speaker": "陈晓", "text": QUOTE + "。",
                               "start_ms": 1000, "end_ms": 2000}],
            }, {"scene_id": "scene_002",
                "time_range": {"start_ms": 30000, "end_ms": 60000},
                "description": "陈晓从摄影棚出口逃离"}],
        },
        "metadata": {"source": "test", "recognition_status": "done"},
    })


def _entries(count: int = 2) -> list[dict]:
    """统一条目表 8 键行（audit judge_payload 的 A 放行子集形状）。"""
    head = [
        {"id": "t0", "name": "逃离安排", "desc": "主角察觉生活被全程安排并决意逃离",
         "level": "film", "target_type": "content",
         "dir_path": "内容类标签/主题", "dir_description": "描述影片的核心主题",
         "scene_ids": []},
        {"id": "t1", "name": "街道晨跑", "desc": "清晨在小镇街道跑步的情节",
         "level": "scene", "target_type": "scene",
         "dir_path": "补充类标签/场景桥段", "dir_description": "描述关键剧情桥段",
         "scene_ids": ["scene_001"]},
    ]
    tail = [{"id": f"t{i}", "name": f"标签{i}", "desc": f"第 {i} 条测试标签",
             "level": "film", "target_type": "content", "dir_path": None,
             "dir_description": None, "scene_ids": []} for i in range(2, count)]
    return (head + tail)[:count]


def _v(r=4, s=3, v=3, scenes=("scene_001", "scene_002"), quote=QUOTE,
       confidence=0.85, reason="台词有据"):
    """融合判决条目（VERDICT_OUTPUT_SPEC 形状 + 退役字段容忍）：无 pass、
    无总评 reason。value 为三方向对象（v 传 dict 时整体覆盖）。"""
    if isinstance(v, dict):
        value_block = v
    else:
        value_block = {
            "presentation": {"score": v, "reason": "呈现理由"},
            "search": {"score": v, "reason": "搜索理由"},
            "recommendation": {"score": v, "reason": "推荐理由"},
        }
    return {"relevance": {"score": r, "reason": reason},
            "semantics": {"score": s, "reason": "名称清晰"},
            "value": value_block,
            "quote": quote,
            "scenes": list(scenes),
            "confidence": confidence}


class StubClient:
    """按条目 id 返回整批固定判决（融合协议 {"verdicts": [...]}）。

    by_id 映射条目 id →判决 dict（或 Exception 抛出 / None 漏判）；default
    兜底。handler 给出时优先（信封/截断/畸形用例）。记录每次调用消息。
    """

    def __init__(self, by_id=None, default=None, handler=None):
        self.by_id = by_id or {}
        self.default = default
        self.handler = handler
        self.calls: list[list[dict]] = []
        self.run_ids: list[str] = []

    def complete(self, messages, run_id):
        self.calls.append(messages)
        self.run_ids.append(run_id)
        if self.handler is not None:
            return self.handler(len(self.calls), messages)
        rows = []
        for entry in _request_entries(messages):
            verdict = self.by_id.get(entry["id"], self.default)
            if isinstance(verdict, Exception):
                raise verdict
            if verdict is not None:
                rows.append({"id": entry["id"], **verdict})
        return json.dumps({"verdicts": rows}, ensure_ascii=False)


def _request_entries(messages):
    """解析统一请求里的条目表 JSON（单 user 消息，「## 待评估条目」节后）。"""
    text = messages[0]["content"]
    _, _, tail = text.rpartition("## 待评估条目\n")
    return json.JSONDecoder().raw_decode(tail)[0]


class MainLLM:
    model = "main-model"


# ---- 请求形状（B 与 judge 同构）----


def test_request_is_single_user_message_with_unified_sections():
    entries = [dict(row, judge_reference={"relevance": 4}) for row in _entries()]
    client = StubClient(default=_v())
    review_movie_tags(client, _content(), entries, run_id="r1:m1")
    assert len(client.calls) == 1
    assert client.run_ids == ["r1:m1:t0-t1"]
    messages = client.calls[0]
    # 单条 user 消息：无 system 消息（旧 REVIEW_PROMPT 随统一模板退役）
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    user = messages[0]["content"]
    # 统一 header（mock 分流标志）+ 影片材料在前
    assert user.startswith("## 标签质量评估")
    assert "电影：《逃离摄影棚》" in user
    assert "- scene_001 [0-30000]" in user
    # 统一 builder 三件套：条目表节 + 共享评分标准 + v2 输出规范
    assert "\n\n## 待评估条目\n" in user
    assert "## 评分标准" in user
    assert "## 输出字段要求" in user
    # 旧节名退役
    assert "## 待评估标签" not in user
    # 条目表 JSON = 恰 8 键行（judge_reference 等多余键不进请求）
    sent = _request_entries(messages)
    assert [entry["id"] for entry in sent] == ["t0", "t1"]
    assert set(sent[0]) == {"id", "name", "desc", "level", "target_type",
                            "dir_path", "dir_description", "scene_ids"}
    assert sent[1]["scene_ids"] == ["scene_001"]
    assert sent[0]["dir_path"] == "内容类标签/主题"
    assert sent[0]["dir_description"] == "描述影片的核心主题"


def test_retry_hint_appended_only_on_retry():
    seen: list[str] = []

    def handler(_i, messages):
        seen.append(messages[0]["content"])
        if len(seen) == 1:
            return "不是 JSON"
        return json.dumps({"verdicts": [{"id": "t0", **_v()}]}, ensure_ascii=False)

    review_movie_tags(StubClient(handler=handler), _content(), _entries(1),
                      run_id="r1:m1")
    assert "上一响应缺少可用判决" not in seen[0]
    assert "上一响应缺少可用判决" in seen[1]


def test_name_fallback_matches_when_id_missing():
    client = StubClient(handler=lambda *_: json.dumps(
        {"verdicts": [{"tag": "逃离安排", **_v()}]}, ensure_ascii=False))
    verdicts, errors = review_movie_tags(client, _content(), _entries(1),
                                         run_id="r1:m1")
    assert errors == {}
    assert set(verdicts) == {"t0"}


# ---- 返回契约：({id: 终判}, {id: 错误})，终判顶层恰 4 键 ----


def test_returns_verdicts_and_errors_keyed_by_entry_id():
    client = StubClient(by_id={"t0": _v(), "t1": _v(r=2, s=4)})
    verdicts, errors = review_movie_tags(client, _content(), _entries(),
                                         run_id="r1:m1")
    assert errors == {}
    assert set(verdicts) == {"t0", "t1"}
    v0 = verdicts["t0"]
    assert set(v0) == {"relevance", "semantics", "value", "reason"}
    assert v0["relevance"] == {"score": 4, "reason": "台词有据"}
    assert v0["semantics"] == {"score": 3, "reason": "名称清晰"}
    assert v0["value"]["score"] == 3.0
    assert v0["value"]["tag_kind"] == "content"
    assert v0["value"]["dimensions"]["presentation"] == {"score": 3, "reason": "呈现理由"}
    assert v0["reason"] == ("相关性(4)：台词有据；语义(3)：名称清晰；"
                            "内容呈现(3)：呈现理由；内容搜索(3)：搜索理由；"
                            "内容推荐(3)：推荐理由")
    # 低分原样通过（无核验路径、无 pass 复算——报告侧消费）
    assert verdicts["t1"]["relevance"]["score"] == 2


def test_request_forwards_directory_and_aggregates_value_by_tag_kind():
    entries = [
        {"id": "t0", "name": "逃离安排", "desc": "通用释义", "level": "film",
         "target_type": "content", "dir_path": "内容类/主题", "dir_description": "主题定义",
         "scene_ids": []},
        {"id": "t1", "name": "街道晨跑", "desc": "通用释义", "level": "scene",
         "target_type": "scene", "dir_path": "补充类/场景", "dir_description": "场景定义",
         "scene_ids": ["scene_001"]},
        {"id": "t2", "name": "警觉逃亡者", "desc": "通用释义", "level": "scene",
         "target_type": "character", "dir_path": "补充类/角色", "dir_description": "角色定义",
         "scene_ids": ["scene_001"]},
    ]
    raw_value = {
        "presentation": {"score": 4, "reason": "看点鲜明"},
        "search": {"score": 2, "reason": "可检索"},
        "recommendation": {"score": 0, "reason": "无推荐语境"},
    }
    client = StubClient(default=_v(v=raw_value))
    verdicts, errors = review_movie_tags(client, _content(), entries, run_id="r1:m1")
    assert errors == {}
    sent = _request_entries(client.calls[0])
    assert sent[0]["dir_path"] == "内容类/主题"
    assert sent[0]["dir_description"] == "主题定义"
    assert [item["target_type"] for item in sent] == ["content", "scene", "character"]
    # content: 0.30*4 + 0.40*2 + 0.30*0 = 2.0
    assert verdicts["t0"]["value"]["score"] == 2.0
    assert verdicts["t0"]["value"]["tag_kind"] == "content"
    # scene: 0.50*4 + 0.40*2 + 0.10*0 = 2.8
    assert verdicts["t1"]["value"]["score"] == 2.8
    assert verdicts["t1"]["value"]["tag_kind"] == "scene"
    # character: 0.55*4 + 0.30*2 + 0.15*0 = 2.8
    assert verdicts["t2"]["value"]["score"] == 2.8
    assert verdicts["t2"]["value"]["tag_kind"] == "character"


def test_value_weights_passthrough_to_aggregation():
    raw_value = {
        "presentation": {"score": 4, "reason": "看点鲜明"},
        "search": {"score": 2, "reason": "可检索"},
        "recommendation": {"score": 0, "reason": "无推荐语境"},
    }
    verdicts, _ = review_movie_tags(
        StubClient(default=_v(v=raw_value)), _content(), _entries(1),
        run_id="r1:m1", value_weights={"content": (1.0, 0.0, 0.0)})
    # presentation 4 * 1.0 = 4.0（自定义权重覆盖默认三方向权重）
    assert verdicts["t0"]["value"]["score"] == 4.0


def test_explicit_null_semantics_passthrough():
    verdicts, errors = review_movie_tags(StubClient(default=_v(s=None)),
                                         _content(), _entries(1), run_id="r1:m1")
    assert errors == {}
    assert verdicts["t0"]["semantics"]["score"] is None


def test_missing_desc_semantics_passthrough():
    """缺释义不再置 null（核验层退役）：desc 缺失行低分照旧落分。"""
    entries = [{"id": "t0", "name": "不合目录词", "desc": None, "level": "film",
                "target_type": "content", "dir_path": None,
                "dir_description": None, "scene_ids": []}]
    verdicts, _ = review_movie_tags(StubClient(default=_v(s=1)), _content(),
                                    entries, run_id="r1:m1")
    assert verdicts["t0"]["semantics"]["score"] == 1


# ---- 失败语义：errors dict（引擎口径），不再抛零判决错误 ----


def test_missed_entry_lands_in_errors_dict():
    client = StubClient(by_id={"t0": _v(), "t1": None})
    verdicts, errors = review_movie_tags(client, _content(), _entries(),
                                         run_id="r1:m1")
    assert set(verdicts) == {"t0"}
    assert set(errors) == {"t1"}
    assert errors["t1"]


def test_partial_miss_retries_missing_subset_once_then_errors():
    seen: list[list[dict]] = []

    def handler(_i, messages):
        entries = _request_entries(messages)
        seen.append([entry["id"] for entry in entries])
        rows = [{"id": entry["id"], **_v()} for entry in entries if entry["id"] == "t0"]
        return json.dumps({"verdicts": rows}, ensure_ascii=False)

    client = StubClient(handler=handler)
    verdicts, errors = review_movie_tags(client, _content(), _entries(), run_id="r1:m1")
    # judge 口径：漏判子集带 hint 补试一轮后直接记 errors（不拆批恢复）
    assert seen == [["t0", "t1"], ["t1"]]
    assert "上一响应缺少可用判决" in client.calls[1][0]["content"]
    assert set(verdicts) == {"t0"}
    assert set(errors) == {"t1"}


def test_all_missed_returns_errors_without_raising():
    verdicts, errors = review_movie_tags(StubClient(default=None), _content(),
                                         _entries(), run_id="r1:m1")
    assert verdicts == {}
    assert set(errors) == {"t0", "t1"}


def test_call_failure_envelope_records_errors():
    client = StubClient(handler=lambda *_: LLMResponse(
        "", {}, {"error": "maximum context length exceeded"}, False))
    verdicts, errors = review_movie_tags(client, _content(), _entries(),
                                         run_id="r1:m1")
    assert verdicts == {}
    assert set(errors) == {"t0", "t1"}
    assert all("评审调用失败" in error for error in errors.values())
    assert len(client.calls) == 1


def test_transport_exception_records_errors():
    verdicts, errors = review_movie_tags(StubClient(default=RuntimeError("端点宕机")),
                                         _content(), _entries(4), run_id="r1:m1")
    assert verdicts == {}
    assert set(errors) == {"t0", "t1", "t2", "t3"}
    assert all("评审调用失败" in error for error in errors.values())


def test_duplicate_id_never_accepted():
    client = StubClient(handler=lambda *_: json.dumps(
        {"verdicts": [{"id": "t0", **_v()}] * 3}))
    verdicts, errors = review_movie_tags(client, _content(), _entries(1),
                                         run_id="r1:m1")
    assert verdicts == {}
    assert set(errors) == {"t0"}


def test_budget_stays_within_cap():
    client = StubClient(handler=lambda *_: json.dumps({"verdicts": []}))
    verdicts, errors = review_movie_tags(client, _content(), _entries(4),
                                         run_id="r1:m1")
    assert len(client.calls) <= 2 * 4 + 2
    assert verdicts == {}
    assert set(errors) == {"t0", "t1", "t2", "t3"}


# ---- 批策略与模态（judge 同款）----


def test_batch_size_20_splits_25_entries_into_two_batches():
    client = StubClient(default=_v())
    verdicts, errors = review_movie_tags(client, _content(), _entries(25),
                                         run_id="r1:m1")
    assert errors == {}
    assert len(client.calls) == 2
    assert [len(_request_entries(messages)) for messages in client.calls] == [20, 5]
    assert set(verdicts) == {f"t{i}" for i in range(25)}


def test_honors_modalities():
    client = StubClient(default=_v())
    review_movie_tags(client, _content(), _entries(1), run_id="r1:m1",
                      modalities=("script",))
    assert "台词：" not in client.calls[0][0]["content"]


def test_empty_material_raises():
    with pytest.raises(ReviewRequestError, match="评审材料为空"):
        review_movie_tags(StubClient(default=_v()), _content(), _entries(),
                          run_id="r1:m1", modalities=("dialogue",))


def test_empty_entries_returns_empty_pair():
    assert review_movie_tags(StubClient(), _content(), [], run_id="r1:m1") == ({}, {})


# ---- trace 透传（引擎统一键族）----


def test_trace_records_batches_and_no_errors_on_success():
    trace: dict = {}
    review_movie_tags(StubClient(default=_v()), _content(), _entries(1),
                      run_id="r1:m1", trace=trace)
    assert len(trace["batches"]) == 1
    assert trace["batches"][0]["error"] is None
    assert trace["batches"][0]["missing"] == []
    assert json.loads(trace["batches"][0]["raw"])["verdicts"]
    assert trace["errors"] == {} and trace["salvaged"] == 0


def test_trace_keeps_raw_responses_and_failure_reasons():
    trace: dict = {}
    review_movie_tags(StubClient(handler=lambda *_: "不是 JSON"), _content(),
                      _entries(1), run_id="r1:m1", trace=trace)
    assert [row["raw"] for row in trace["batches"]] == ["不是 JSON", "不是 JSON"]
    assert trace["errors"]["t0"].startswith("评审响应无法解析")
    assert trace["salvaged"] == 0


# ---- mock 客户端路径（MockLLMClient 统一分流咬合 8 键条目表）----


def test_mock_client_review_path_produces_verdicts():
    verdicts, errors = review_movie_tags(MockLLMClient(), _content(), _entries(),
                                         run_id="r1:m1")
    assert errors == {}
    assert set(verdicts) == {"t0", "t1"}
    v0 = verdicts["t0"]
    assert set(v0) == {"relevance", "semantics", "value", "reason"}
    assert v0["relevance"]["score"] == 4
    assert v0["semantics"]["score"] == 3
    assert v0["value"]["score"] == 3.0
    assert v0["value"]["dimensions"]["presentation"] == {"score": 3, "reason": ""}


def test_mock_client_without_scenes_scores_fixed_verdicts():
    """统一分流：无场景行的条目同样落固定过线分（确定性即可）。"""
    content = ContentJSON.model_validate({
        "schema_version": "1.0",
        "asset": {"asset_id": "m2", "asset_type": "movie", "title": "空场景",
                  "duration_ms": 60000},
        "content": {"summary": "只有摘要没有场景。", "characters": [], "scenes": []},
        "metadata": {"source": "test", "recognition_status": "done"},
    })
    entry = {"id": "t0", "name": "摘要标签", "desc": "通用释义", "level": "film",
             "target_type": "content", "dir_path": None, "dir_description": None,
             "scene_ids": []}
    verdicts, errors = review_movie_tags(MockLLMClient(), content, [entry],
                                         run_id="r1:m2")
    assert errors == {}
    assert verdicts["t0"]["relevance"]["score"] == 4
    assert verdicts["t0"]["semantics"]["score"] == 3
    assert verdicts["t0"]["value"]["score"] == 3.0


# ---- 客户端工厂与评审口径 ----


def test_make_review_client_same_model_uses_low_and_output_cap():
    settings = Settings(use_mock_llm=False, llm_model="main-model")
    client = make_review_client(settings, MainLLM())
    assert client.model == "main-model"
    assert client.extra_body["reasoning_effort"] == "low"
    assert client.max_tokens == 8192


def test_make_review_client_mock_and_zero_network_reuse_llm():
    llm = MockLLMClient()
    assert make_review_client(Settings(use_mock_llm=True,
                                       open_eval_review_model="review-x"), llm) is llm
    assert make_review_client(Settings(open_eval_review_model="review-x"), llm) is llm


def test_make_review_client_builds_independent_client():
    settings = Settings(open_eval_review_model="review-x",
                        open_eval_review_base_url_env="REVIEW_BASE",
                        open_eval_review_api_key_env="REVIEW_KEY",
                        llm_base_url_env="MAIN_BASE", llm_api_key_env="MAIN_KEY",
                        llm_request_interval=0.7)
    client = make_review_client(settings, MainLLM())
    assert isinstance(client, OpenAIClient)
    assert client.model == "review-x"
    assert client.base_url_env == "REVIEW_BASE"
    assert client.api_key_env == "REVIEW_KEY"
    assert client.temperature == 0.0
    assert client.max_tokens == 8192
    assert client.request_interval == 0.7
    assert client.extra_body == {"reasoning_effort": "low"}


def test_make_review_client_reasoning_effort_empty_omits_extra_body():
    settings = Settings(open_eval_review_model="review-x",
                        open_eval_review_reasoning_effort="")
    client = make_review_client(settings, MainLLM())
    assert client.extra_body == {}


def test_make_review_client_env_names_fall_back_to_main():
    settings = Settings(open_eval_review_model="review-x")
    client = make_review_client(settings, MainLLM())
    assert client.base_url_env == settings.llm_base_url_env
    assert client.api_key_env == settings.llm_api_key_env


def test_review_calibre_agreement_mode_with_judge_model_baseline():
    settings = Settings(open_eval_review_model="review-x", llm_model="main-model")
    calibre = review_calibre(settings, MainLLM())
    assert calibre["model"] == "review-x"
    # 复判同模基准：review-x != 默认 judge 模型（settings.mtg_judge_model）
    assert calibre["same_model"] is False
    assert calibre["pass_mode"] == "agreement"
    assert calibre["batch_mode"] == "batch"


def test_review_calibre_same_model_against_judge_model():
    settings = Settings(open_eval_review_model="judge-m",
                        mtg_judge_model="judge-m", llm_model="main-model")
    assert review_calibre(settings, MainLLM())["same_model"] is True


def test_review_calibre_fallback_model_compared_to_judge_model():
    # 未配独立评审端点 → 回落主模型；与 judge 模型不同 → False
    settings = Settings(llm_model="main-model")
    calibre = review_calibre(settings, MainLLM())
    assert calibre["model"] == "main-model"
    assert calibre["same_model"] is False


def test_review_prompt_version_reexport():
    assert REVIEW_PROMPT_VERSION == "open-review-v15"
    assert REVIEW_PROMPT_VERSION is _CANONICAL_VERSION
