"""闭环 LLM 召回两腿（无 reason 契约）测试（闭环策略化 2026-12-23 T4）。

机制移植自 2026-12-23 无 reason 召回臂实验（127/131 成功、输出 −81%、
区间话术重试恢复 13% 首轮拒答——run 间对照见
recall-rank-experiment-2026-12-23 记忆）：
- parse_id_array 宽容链：JSON 数组 / 单 list 值 dict / 键值对 dict 按
  命中率取序 / 名称回填去重；有效数 < min_n → LLMParseError；
- llm_recall_candidates：五节 prompt（goal/stand 原文沿用 DIRECT_*，
  节头沿用实验验证过的「# 任务/# 选择标准/# 候选标签/# 影视内容/
  # 输出格式」），_MAX_ATTEMPTS=2（429 退避不消耗 attempt），
  score=(k−i)/k（i 为 1 基名次，末名 0 分）；
- llm_recall_per_dir：共享配额器 per_dir_budgets 分各 dir K=n_i，
  dir 内 (n_i−i)/n_i，拼接按目录库序。
"""

import json

import pytest

from tagplatform.services.generation.closed.llm_recall import (
    llm_recall_candidates,
    llm_recall_per_dir,
    parse_id_array,
)
from tagplatform.services.generation.closed.parse import (
    LLMParseError, build_name_index)
from tagplatform.services.generation.trace import ProduceTrace
from tests.eval_fixture import _eval_library
from tests.library_fixture import library_root, write_library
from tests.test_closed_scorer import _FlakyLLM, _spec

_IDS = ("101", "102", "103", "104")
_NAMES = (("101", "悬疑", ()), ("102", "动作", ()),
          ("103", "喜剧", ()), ("104", "爱情", ()))


def _refusal(message="候选列表不完整") -> str:
    """网关错误体（ok=True 的 content——2026-12 实验期实锤形态）。"""
    return json.dumps({"error": {"code": 400, "message": message}},
                      ensure_ascii=False)


def _rate_limited() -> str:
    return json.dumps({"error": {"code": 429, "message": "quota"}})


# ---- parse_id_array ----

def test_parse_id_array_tolerant_chain():
    valid_ids = set(_IDS)
    index = build_name_index(_NAMES)
    # JSON 数组
    assert parse_id_array(json.dumps(["101", "103"]), valid_ids, index,
                          4, 2) == ["101", "103"]
    # 单 list 值 dict（模型常见变体）
    assert parse_id_array(json.dumps({"tags": ["101", "102"]}), valid_ids,
                          index, 4, 2) == ["101", "102"]
    # 键值对 dict：键序=相关度序，按命中率取键
    assert parse_id_array(
        json.dumps({"101": "悬疑", "102": "动作"}), valid_ids, index,
        4, 2) == ["101", "102"]
    # 名称回填 + 去重（已回填的 id 再出现不重复计）
    assert parse_id_array(json.dumps(["悬疑", "动作", "101"]), valid_ids,
                          index, 4, 2) == ["101", "102"]
    # 非法 JSON
    with pytest.raises(LLMParseError):
        parse_id_array("这不是 JSON", valid_ids, index, 4, 2)


def test_parse_id_array_min_n_guard():
    valid_ids = set(_IDS)
    index = build_name_index(_NAMES)
    with pytest.raises(LLMParseError, match="仅 1 个有效"):
        parse_id_array(json.dumps(["101"]), valid_ids, index, 4, 3)


# ---- llm_recall_candidates ----

def _eligible(library):
    """直选同款 eligible 口径的内容标签（与生产调用一致）。"""
    from tagplatform.services.generation.closed.tag_block import (
        eligible_tags)
    return eligible_tags(library, None)


def test_llm_recall_happy_scores_desc():
    """合法数组 → 保持模型序、score=(k−i)/k（末名 0 分）；trace 记批。"""
    library = _eval_library()
    stub = _FlakyLLM([json.dumps(["t1", "t7", "t2"])])
    trace = ProduceTrace()
    out = llm_recall_candidates(library=library, spec=_spec(), llm=stub,
                                tags=_eligible(library), k=3, trace=trace)
    assert [c.tag_id for c in out] == ["t1", "t7", "t2"]
    assert [round(c.score, 6) for c in out] == [
        round(2 / 3, 6), round(1 / 3, 6), 0.0]
    assert out[0].tag_name == "悬疑" and out[0].scope == "content"
    batch = trace.snapshot()["batches"][0]
    assert batch["dir_id"] == "llm_recall" and batch["n"] == 3
    assert batch["parse_retried"] is False


def test_llm_recall_completes_without_json_object():
    """召回腿（裸数组契约，2026-12-24 修复）以 json_mode=False 调用——
    json_object 强制对象包装与裸数组契约冲突，流式下模型会以
    {"error": ...} 包装拒答（9e16 8/8 全灭复现）。"""
    modes = []

    class _Cap:
        def complete(self, messages, run_id, json_mode=True):
            modes.append(json_mode)
            return LLMResponse(content=json.dumps(["t1", "t7"]),
                               usage={}, raw={}, ok=True)

    from tagplatform.capabilities.llm.client import LLMResponse
    library = _eval_library()
    out = llm_recall_candidates(library=library, spec=_spec(), llm=_Cap(),
                                tags=_eligible(library), k=2)
    assert [c.tag_id for c in out] == ["t1", "t7"]
    assert modes == [False]


def test_llm_recall_retry_then_success():
    """首轮拒答（错误体）→ 1 次纠正重试（区间话术）→ 成功；
    trace parse_retried=True。"""
    library = _eval_library()
    stub = _FlakyLLM([_refusal(), json.dumps(["t1", "t2", "t7", "t9"])])
    trace = ProduceTrace()
    out = llm_recall_candidates(library=library, spec=_spec(), llm=stub,
                                tags=_eligible(library), k=4, trace=trace)
    assert [c.tag_id for c in out] == ["t1", "t2", "t7", "t9"]
    assert trace.snapshot()["batches"][0]["parse_retried"] is True
    assert len(stub.requests) == 2
    retry_prompt = stub.requests[1][0]["content"]
    assert "上一次输出不符合契约" in retry_prompt
    assert "至少给出 4 个" in retry_prompt  # 区间话术下限 lo=ceil(0.8*4)
    assert stub.requests[0][0]["content"].count("至少给出") >= 1


def test_llm_recall_429_backoff(monkeypatch):
    """429 错误体：退避 65s×n（上限 330）且不消耗 attempt。"""
    import tagplatform.services.generation.closed.llm_recall as mod

    library = _eval_library()
    stub = _FlakyLLM([_rate_limited(), _rate_limited(),
                      json.dumps(["t1", "t2"])])
    waits: list[float] = []
    monkeypatch.setattr(mod, "_SLEEP", waits.append)
    out = llm_recall_candidates(library=library, spec=_spec(), llm=stub,
                                tags=_eligible(library), k=2)
    assert [c.tag_id for c in out] == ["t1", "t2"]
    assert waits == [65, 130]
    assert len(stub.requests) == 3  # 两次 429 + 一次成功（attempt 未消耗）


def test_llm_recall_exhausted_raises():
    """两轮全拒答 → LLMParseError（评测侧按该片失败处理）。"""
    library = _eval_library()
    stub = _FlakyLLM([_refusal(), _refusal()])
    with pytest.raises(LLMParseError, match="仍不合格"):
        llm_recall_candidates(library=library, spec=_spec(), llm=stub,
                              tags=_eligible(library), k=4)
    assert len(stub.requests) == 2


# ---- llm_recall_per_dir ----

_PD_DIRS = [
    {"dir_id": "dir_a", "parent_id": None, "level": 1,
     "dir_name": "甲目录", "dir_type": "dir_static",
     "applicable_scope": "content", "description": "甲目录", "aliases": []},
    {"dir_id": "dir_b", "parent_id": None, "level": 1,
     "dir_name": "乙目录", "dir_type": "dir_dynamic",
     "applicable_scope": "content", "description": "乙目录", "aliases": []},
]
_PD_TAGS = [
    {"tag_id": "a1", "dir_id": "dir_a", "tag_name": "甲一",
     "tag_type": "val_fixed", "description": "甲一", "status": "active"},
    {"tag_id": "a2", "dir_id": "dir_a", "tag_name": "甲二",
     "tag_type": "val_fixed", "description": "甲二", "status": "active"},
    {"tag_id": "a3", "dir_id": "dir_a", "tag_name": "甲三",
     "tag_type": "val_fixed", "description": "甲三", "status": "active"},
    {"tag_id": "b1", "dir_id": "dir_b", "tag_name": "乙一",
     "tag_type": "val_fixed", "description": "乙一", "status": "active"},
    {"tag_id": "b2", "dir_id": "dir_b", "tag_name": "乙二",
     "tag_type": "val_fixed", "description": "乙二", "status": "active"},
]


def _two_dir_library():
    write_library(library_root(), dirs=_PD_DIRS, tags=_PD_TAGS)
    from tagplatform.services.tags.library import try_load_library
    return try_load_library()


def test_llm_recall_per_dir_scores():
    """共享配额器分各 dir K=n_i（3/2）→ dir 内 (n_i−i)/n_i；拼接按
    目录库序；每 dir 一次调用。"""
    library = _two_dir_library()
    stub = _FlakyLLM([json.dumps(["a1", "a3", "a2"]),
                      json.dumps(["b2", "b1"])])
    out = llm_recall_per_dir(library=library, spec=_spec(), llm=stub,
                             top_k=50, multiplier=5, per_dir_cap=50,
                             batch=5, lambda_=6, dir_ids=None)
    assert [c.tag_id for c in out] == ["a1", "a3", "a2", "b2", "b1"]
    assert [round(c.score, 6) for c in out] == [
        round(2 / 3, 6), round(1 / 3, 6), 0.0, 0.5, 0.0]
    assert len(stub.requests) == 2
    # 第一次调用的标签块只含 dir_a 的标签（目录隔离）
    first_prompt = stub.requests[0][0]["content"]
    assert "甲一" in first_prompt and "乙一" not in first_prompt


def test_llm_recall_degrades_on_mount_only_library():
    """内容级候选域为空（纯挂载粒度库）→ 腿降级空列表不抛错、零 LLM
    调用（T6 裁决：镜像生成腿哑火先例；池全空由 entry 判空兜底）。"""
    from tests.eval_fixture import _scene_eval_library
    stub = _FlakyLLM([])
    out = llm_recall_per_dir(library=_scene_eval_library(), spec=_spec(),
                             llm=stub, top_k=50, multiplier=5,
                             per_dir_cap=50, batch=5, lambda_=6, dir_ids=None)
    assert out == []
    assert stub.requests == []


def test_llm_recall_429_storm_gives_up(monkeypatch):
    """连续 429 达上限（3 次）→ 放弃该片抛 RuntimeError（终评 I3：
    无上限退避会让 worker 永久挂起——配额耗尽型持续 429 不是瞬时限流）。"""
    import tagplatform.services.generation.closed.llm_recall as mod

    library = _eval_library()
    stub = _FlakyLLM([_rate_limited()] * 4)
    waits: list[float] = []
    monkeypatch.setattr(mod, "_SLEEP", waits.append)
    with pytest.raises(RuntimeError, match="429"):
        llm_recall_candidates(library=library, spec=_spec(), llm=stub,
                              tags=_eligible(library), k=2)
    assert waits == [65, 130, 195]
    assert len(stub.requests) == 4  # 3 次退避后第 4 次 429 触发放弃


def test_mock_llm_recall_array_contract_ok():
    """回归锚（f15c0a7 存量回归，2026-12-24 修复）：LLM 召回裸数组契约经
    MockLLMClient 统一出口不崩——out 为 list 时 dict 专用的
    pop("tool_calls", ...) 非法，须按形态分流。"""
    from tagplatform.capabilities.llm.mock import MockLLMClient
    resp = MockLLMClient().complete(
        [{"role": "user",
          "content": "# 任务\n召回候选标签。\n\n# 输出格式\n"
                     "只输出 JSON 数组，不要其他文字。"}], "run-rt1")
    assert resp.ok
    parsed = json.loads(resp.content)
    assert isinstance(parsed, list)


# ---- prompt 变体（情感氛围近义消歧，弱模型提升实验 2026-12-29）----

def test_build_prompt_emotion_synonym_variant():
    """prompt 变体贯通：emotion_synonym → 选择标准段换消歧口径（情感氛围
    情绪多维并存例外 + 以标签描述判定）；default（缺省）→ REF 原文。"""
    from tagplatform.capabilities.prompts.templates import (
        DIRECT_STAND, DIRECT_STAND_EMO_SYNONYM)
    from tagplatform.services.generation.closed.llm_recall import _build_prompt
    library = _eval_library()
    tags = _eligible(library)
    default_prompt = _build_prompt(_spec(), tags, 50, 40)
    assert DIRECT_STAND.format(k=50) in default_prompt
    assert "情绪基调多维并存" not in default_prompt
    variant = _build_prompt(_spec(), tags, 50, 40,
                            prompt_variant="emotion_synonym")
    assert DIRECT_STAND_EMO_SYNONYM.format(k=50) in variant
    assert "情绪基调多维并存" in variant
    assert "不要只保留一个" in variant


def test_llm_recall_candidates_prompt_passthrough():
    """llm_recall_candidates 把 prompt_variant 传进 prompt（stub 捕获）。"""
    library = _eval_library()
    stub = _FlakyLLM([json.dumps(["t1", "t7", "t2"])])
    llm_recall_candidates(library=library, spec=_spec(), llm=stub,
                          tags=_eligible(library), k=3,
                          prompt_variant="emotion_synonym")
    assert "情绪基调多维并存" in stub.requests[0][0]["content"]
