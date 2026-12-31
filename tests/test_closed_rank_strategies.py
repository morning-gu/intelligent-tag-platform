"""闭环排序策略测试（闭环策略化 2026-12-23 T5）。

覆盖契约（spec §5.5/§5.6）：
- rank_relevance_est：现 v5 内容池链抽线（Srel 批评分 → 门控 →
  desc/dialogue 证据腿 → fuse_sevi → Sf=0.2·Semb+0.5·Srel+0.3·Sevi）；
  门控丢弃 trace "gate"；rows 按 Sf 降序、过门序同行序；
- llm_rank_order：带 reason 重排（区间 k=min(20, |输入|)、下限
  min(k, max(5, k//2))、1 次修复重试）；reason 非空违规触发重试；
- rrf_combine：score=Σ 1/(k+rank_i)，归一化除以 n_lists/(k+1)。
"""

import json

import pytest

import tagplatform.services.generation.closed.rank_strategies as rerank_mod
from tagplatform.services.generation.closed.parse import (
    LLMParseError, build_name_index)
from tagplatform.services.generation.closed.rank_strategies import (
    TRACE_DIR_RERANK, _RerankHTTPStatus, llm_rank_order, llm_rank_result,
    rank_relevance_est, rerank_model_result, rrf_combine, weighted_fuse)
from tagplatform.services.generation.closed.recall import RecallCandidate
from tagplatform.services.generation.closed.run_config import ClosedRunConfig
from tagplatform.services.generation.trace import ProduceTrace
from tests.eval_fixture import _eval_library
from tests.library_fixture import library_root, write_library
from tests.test_closed_scorer import _FlakyLLM, _spec
from tagplatform.services.generation.closed.tag_block import eligible_tags


def _cand(tag_id: str, score: float) -> RecallCandidate:
    return RecallCandidate(tag_id=tag_id, tag_name=f"名{tag_id}",
                           tag_type="情绪", description=f"{tag_id} 描述",
                           dir_id="dir_eval", scope="content", score=score)


def _rel_body(scores: dict[str, int]) -> str:
    return json.dumps({"tags": [
        {"tag_id": tid, "score": score, "reason": "scene_001 争执"}
        for tid, score in scores.items()]}, ensure_ascii=False)


def _evi_body(tid: str, score: int) -> str:
    return json.dumps({"tags": [
        {"tag_id": tid, "score": score,
         "reason": "scene_001 争执展现冲突"}]}, ensure_ascii=False)


def _rerank_body(ids_reasons: list[tuple[str, str]]) -> str:
    return json.dumps({"tags": [
        {"tag_id": tid, "reason": reason} for tid, reason in ids_reasons]},
        ensure_ascii=False)


class _LegAwareLLM:
    """腿感知脚本桩（2027-01 腿间并行适配）：按 system 角色段「仅根据」
    子句的模态词判腿（镜像 mock.py _scorer_leg_of_role 判别口径——材料
    渲染方案 Task 5 起 [system, user] 两消息），relevance 走专属响应
    ——腿间并行下响应归属不再依赖到达序（pop(0) 顺序桩对并行作业是
    时序竞态）。"""

    _MODALITY_TOKENS = (("场景描述", "desc"), ("关键帧", "visual"),
                        ("台词", "dialogue"))

    def __init__(self, relevance_body: str, evi_bodies: dict[str, str]):
        self._relevance_body = relevance_body
        self._evi_bodies = evi_bodies
        self.requests = []

    def complete(self, messages, run_id, json_mode=True):
        self.requests.append(messages)
        text = _first_text(messages)
        role = text.partition("评分标准（1-5）：")[0]
        if "仅根据" not in role:
            body = self._relevance_body
        else:
            clause = role.partition("仅根据")[2].partition("，")[0]
            leg = next((name for token, name in self._MODALITY_TOKENS
                        if token in clause), None)
            body = self._evi_bodies[leg]
        from tagplatform.capabilities.llm.client import LLMResponse
        return LLMResponse(content=body, usage={}, raw={}, ok=True)


def _first_text(messages) -> str:
    """消息全文拼接（与 mock._extract_text 同口径——多模态 parts 取
    text 键，图像 part 无 text 键自然跳过）。"""
    parts = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.extend(p.get("text", "") for p in content
                         if isinstance(p, dict))
    return "\n".join(parts)


# ---- rank_relevance_est ----

def test_rank_relevance_est_gate_and_sf():
    """v5 内容池链抽线：Srel<0.75 门控丢弃（trace gate）；Sf 手算锚
    = 0.2·0.6 + 0.5·1.0 + 0.3·0.75（desc/dialogue 均 4 分 →
    fuse_sevi=0.5·(3/4)+0.5·(3/4)=0.75）。"""
    candidates = [_cand("t1", 0.6), _cand("t2", 0.4)]
    by_id = {c.tag_id: c for c in candidates}
    cfg = ClosedRunConfig()  # gate=0.75、sf=(0.2,0.5,0.3)、evi=(0.5,0.5,0)
    stub = _LegAwareLLM(_rel_body({"t1": 5, "t2": 2}),
                        {"desc": _evi_body("t1", 4),
                         "dialogue": _evi_body("t1", 4)})
    trace = ProduceTrace()
    # 镜像 producer 顺序：候选先入册（resolve 只更新已入册行）
    from tagplatform.services.generation.trace import TraceCandidate
    trace.add_candidates([TraceCandidate(tag_id="t1", tag_name="名t1",
                                         dir_id="dir_eval", recall=0.6,
                                         batch=0),
                          TraceCandidate(tag_id="t2", tag_name="名t2",
                                         dir_id="dir_eval", recall=0.4,
                                         batch=0)])
    ranking = rank_relevance_est(_spec(library=_eval_library()), stub, cfg,
                                 candidates, by_id, trace)
    assert [row.tag_id for row in ranking.rows] == ["t1"]
    assert ranking.passed_ids == ["t1"]
    row = ranking.rows[0]
    assert row.applicability == 5
    assert row.sf == pytest.approx(0.2 * 0.6 + 0.5 * 1.0 + 0.3 * 0.75)
    assert row.mount.target_type == "content"
    # 门控行：trace "gate" + rows 不含
    row_t2 = next(c for c in trace.snapshot()["candidates"]
                  if c["tag_id"] == "t2")
    assert row_t2["outcome"] == "gate"


def test_rank_relevance_est_visual_leg_off_by_default():
    """evi 权重 visual=0（缺省）→ 只发 desc/dialogue 两次证据调用。"""
    candidates = [_cand("t1", 0.8)]
    by_id = {c.tag_id: c for c in candidates}
    cfg = ClosedRunConfig()
    stub = _LegAwareLLM(_rel_body({"t1": 4}),
                        {"desc": _evi_body("t1", 4),
                         "dialogue": _evi_body("t1", 2)})
    ranking = rank_relevance_est(_spec(library=_eval_library()), stub, cfg,
                                 candidates, by_id, None)
    assert len(stub.requests) == 3  # relevance + desc + dialogue
    assert ranking.leg_scores_by_key[("t1", "content", "")] == {
        "desc": 4, "dialogue": 2}


def test_rank_relevance_est_retains_evidence_reasons():
    candidates = [_cand("t1", 0.6)]
    by_id = {candidate.tag_id: candidate for candidate in candidates}
    cfg = ClosedRunConfig()
    stub = _FlakyLLM([
        _rel_body({"t1": 4}),
        _evi_body("t1", 5),
        _evi_body("t1", 4),
    ])
    ranking = rank_relevance_est(
        _spec(library=_eval_library()), stub, cfg, candidates, by_id)
    key = ("t1", "content", "")
    assert ranking.leg_reasons_by_key[key] == {
        "desc": "scene_001 争执展现冲突",
        "dialogue": "scene_001 争执展现冲突",
    }


# ---- llm_rank_order ----

def test_llm_rank_order_reason_contract_and_retry():
    """reason 为空违规 → 1 次修复重试 → 成功；修复提示重申区间与
    reason 非空契约。"""
    library = _eval_library()
    tags = eligible_tags(library, None)
    by_id = {t.tag_id: t for t in tags}
    ids = [t.tag_id for t in tags]  # t1/t2/t7/t9 → k=4、min_n=4
    stub = _FlakyLLM([
        _rerank_body([("t1", " "), ("t2", "台词支撑"), ("t7", "基调贴切"),
                      ("t9", "情感线")]),
        _rerank_body([("t1", "全片主线"), ("t7", "喜剧基调"),
                      ("t2", "动作场面"), ("t9", "感情戏")]),
    ])
    order = llm_rank_order(_spec(library=library), stub, ids, by_id)
    assert order == ["t1", "t7", "t2", "t9"]
    retry_prompt = stub.requests[1][0]["content"]
    assert "上一次输出不符合契约" in retry_prompt
    assert "最多 4 个" in retry_prompt and "至少 4 个" in retry_prompt
    assert "非空" in retry_prompt


def test_llm_rank_range_k_min_n():
    """区间契约：k=min(20, |输入|)、下限 min(k, max(5, k//2)) 进提示词；
    输出条数 ∈ [min_n, k] 均合法（8 条 < 12 → 收）。"""
    tags = [(f"t{i:02d}", f"标签{i}", "dir_eval", "评测夹具标签")
            for i in range(1, 13)]
    write_library(library_root(), dirs=[{
        "dir_id": "dir_eval", "parent_id": None, "level": 1,
        "dir_name": "评测标签", "dir_type": "dir_static",
        "applicable_scope": "content", "description": "闭环评测单测用",
        "aliases": []}], tags=[
        {"tag_id": tid, "dir_id": "dir_eval", "tag_name": name,
         "tag_type": "val_fixed", "description": desc, "status": "active"}
        for tid, name, _, desc in tags])
    from tagplatform.services.tags.library import try_load_library
    library = try_load_library()
    all_tags = eligible_tags(library, None)
    by_id = {t.tag_id: t for t in all_tags}
    ids = [t.tag_id for t in all_tags]
    stub = _FlakyLLM([_rerank_body(
        [(tid, f"依据{tid}") for tid in
         ("t01", "t03", "t02", "t05", "t04", "t07", "t06", "t08")])])
    order = llm_rank_order(_spec(library=library), stub, ids, by_id)
    assert order == ["t01", "t03", "t02", "t05", "t04", "t07", "t06", "t08"]
    prompt = stub.requests[0][0]["content"]
    assert "最多包含 12 个" in prompt and "至少 6 个" in prompt
    assert "reason" in prompt


def test_llm_rank_exhausted_raises():
    """两轮全违规 → LLMParseError（重试额度耗尽）。"""
    library = _eval_library()
    tags = eligible_tags(library, None)
    by_id = {t.tag_id: t for t in tags}
    ids = [t.tag_id for t in tags]
    stub = _FlakyLLM([_rerank_body([("t1", " ")]),
                      _rerank_body([("zz", "编造 id")])])
    with pytest.raises(LLMParseError):
        llm_rank_order(_spec(library=library), stub, ids, by_id)
    assert len(stub.requests) == 2


# ---- rrf_combine ----

def test_rrf_combine_math():
    """RRF 手算锚：score=Σ 1/(60+rank)，归一除以 n_lists/61。
    A 双列表头部 2/61 → 1.0；B 双列表次席 2/62 → 61/62；
    C 单列表第 3 席 (1/63)/(2/61) = 61/126。"""
    scores = rrf_combine([["A", "B", "C"], ["A", "B"]], k=60)
    assert scores["A"] == pytest.approx(1.0)
    assert scores["B"] == pytest.approx(61 / 62)
    assert scores["C"] == pytest.approx(61 / 126)
    assert rrf_combine([], k=60) == {}


def test_rrf_combine_one_list_single_source():
    """单列表归一：除数 = 1/(k+1) → 榜首 1.0、次席 61/62。"""
    scores = rrf_combine([["X", "Y"]], k=60)
    assert scores["X"] == pytest.approx(1.0)
    assert scores["Y"] == pytest.approx(61 / 62)


# ---- rerank_model（网关交叉编码器重排腿 2026-12-24）----

def _rerank_ok(scores_by_index: list[float]) -> dict:
    """网关 /rerank 响应桩：results 按 index 乱序回放（网关按分降序输出）。"""
    order = sorted(range(len(scores_by_index)),
                   key=lambda i: -scores_by_index[i])
    return {"results": [{"index": i, "relevance_score": scores_by_index[i]}
                        for i in order]}


def test_rerank_model_result_chunks_long_query(monkeypatch):
    """超长 query 分块（2026-12-25 c606 实证：>29.7k 字符确定性 502——
    网关上游时限随 query×docs 计算量增长）：24k/块多次调用、块不丢字、
    分块间 max 合成（任一片段命中即算支持）、trace 记合并分。"""
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gw.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k-test")
    monkeypatch.setattr(rerank_mod, "relevance_material",
                        lambda spec: "甲" * 50_000)
    candidates = [_cand("t1", 0.6), _cand("t2", 0.4)]
    by_id = {c.tag_id: c for c in candidates}
    captured: list[str] = []
    trace = ProduceTrace()

    def fake_post(base, key, payload, connect, read, call):
        captured.append(payload["query"])
        if len(captured) == 1:
            return _rerank_ok([0.8, 0.1])
        if len(captured) == 2:
            return _rerank_ok([0.2, 0.9])
        return _rerank_ok([0.0, 0.0])

    ordered, scores = rerank_model_result(
        _spec(), ["t1", "t2"], by_id, model="R1", trace=trace,
        _post=fake_post)
    assert len(captured) == 3
    assert all(len(q) <= rerank_mod._RERANK_QUERY_CHUNK for q in captured)
    assert "".join(captured) == "甲" * 50_000
    assert scores == {"t1": pytest.approx(0.8), "t2": pytest.approx(0.9)}
    assert ordered == ["t2", "t1"]
    body = json.loads(trace.raw_rows()[0]["content"])
    assert body["scores"] == {"t1": 0.8, "t2": 0.9}
    assert body["n_chunks"] == 3


def test_rerank_model_result_orders_by_gateway_score(monkeypatch):
    """请求形（model/query=relevance 材料/documents=名。描述序）+ 按网关分
    降序回序。"""
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gw.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k-test")
    candidates = [_cand("t1", 0.6), _cand("t2", 0.4), _cand("t3", 0.5)]
    by_id = {c.tag_id: c for c in candidates}
    captured: dict = {}

    def fake_post(base, key, payload, connect, read, call):
        captured.update(base=base, key=key, payload=payload,
                        timeouts=(connect, read, call))
        return _rerank_ok([0.4, 0.9, 0.2])

    ordered, scores = rerank_model_result(
        _spec(), ["t1", "t2", "t3"], by_id, model="R1", _post=fake_post)
    assert captured["base"] == "http://gw.test/v1"
    assert captured["key"] == "k-test"
    assert captured["payload"]["model"] == "R1"
    assert captured["payload"]["documents"] == [
        "名t1。t1 描述", "名t2。t2 描述", "名t3。t3 描述"]
    assert captured["payload"]["query"]
    assert ordered == ["t2", "t1", "t3"]
    assert scores == {"t2": pytest.approx(0.9), "t1": pytest.approx(0.4),
                      "t3": pytest.approx(0.2)}


def test_rerank_model_result_missing_entry_zero_scored(monkeypatch):
    """网关漏报候选 0 分垫底（不消失——全池覆盖，离线补算口径完整）。"""
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gw.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k-test")
    candidates = [_cand("t1", 0.6), _cand("t2", 0.4)]
    by_id = {c.tag_id: c for c in candidates}
    ordered, scores = rerank_model_result(
        _spec(), ["t1", "t2"], by_id, model="R1",
        _post=lambda *a: {"results": [{"index": 0,
                                       "relevance_score": 0.7}]})
    assert ordered == ["t1", "t2"]
    assert scores["t2"] == 0.0


def test_rerank_model_result_persists_scores_in_trace(monkeypatch):
    """trace 持久化：raw 行 dir_id=rerank_model、content=JSON（model +
    全量 scores + 截前 k_cap 的 ordered）——离线补算 rerank 单腿口径的
    数据源（rerank 臂拍板：产物保留 rerank 结果）。"""
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gw.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k-test")
    candidates = [_cand("t1", 0.6), _cand("t2", 0.4), _cand("t3", 0.5)]
    by_id = {c.tag_id: c for c in candidates}
    trace = ProduceTrace()
    ordered, scores = rerank_model_result(
        _spec(), ["t1", "t2", "t3"], by_id, model="R1", k_cap=2,
        trace=trace, _post=lambda *a: _rerank_ok([0.4, 0.9, 0.2]))
    assert ordered == ["t2", "t1"]
    rows = trace.raw_rows()
    assert len(rows) == 1
    assert rows[0]["dir_id"] == TRACE_DIR_RERANK
    assert rows[0]["n"] == 3
    assert rows[0]["parse_retried"] is False
    body = json.loads(rows[0]["content"])
    assert body["model"] == "R1"
    assert body["scores"] == {"t2": 0.9, "t1": 0.4, "t3": 0.2}
    assert body["ordered"] == ["t2", "t1"]


def test_rerank_model_result_empty_input_no_call(monkeypatch):
    """空候选直接短路（不解析端点、不发起调用）。"""
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    def boom(*a):
        raise AssertionError("空候选不应发起调用")

    assert rerank_model_result(_spec(), [], {}, model="R",
                               _post=boom) == ([], {})


def test_rerank_model_result_missing_endpoint_raises(monkeypatch):
    """base url 环境变量缺失 → RuntimeError（显式失败，不静默降级）。"""
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    candidates = [_cand("t1", 0.6)]
    with pytest.raises(RuntimeError, match="端点"):
        rerank_model_result(_spec(), ["t1"],
                            {c.tag_id: c for c in candidates}, model="R",
                            _post=lambda *a: {})


def test_rerank_model_result_retries_transport_error(monkeypatch):
    """传输异常重试 1 次成功；parse_retried=True 留痕。"""
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gw.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k-test")
    calls = {"n": 0}

    def flaky(*a):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("connection reset")
        return _rerank_ok([0.8, 0.1])

    candidates = [_cand("t1", 0.6), _cand("t2", 0.4)]
    ordered, _ = rerank_model_result(
        _spec(), ["t1", "t2"], {c.tag_id: c for c in candidates},
        model="R1", _post=flaky)
    assert calls["n"] == 2
    assert ordered == ["t1", "t2"]


def test_rerank_model_result_429_backoff_does_not_consume_attempt(
        monkeypatch):
    """429 退避不消耗 attempt（同 llm_rank 语义）：退避两次后成功仍算
    首跑（parse_retried=False）。"""
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gw.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k-test")
    sleeps: list[int] = []
    monkeypatch.setattr(rerank_mod, "_SLEEP",
                        lambda s: sleeps.append(s))
    calls = {"n": 0}

    def flaky(*a):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise _RerankHTTPStatus(429, "rate limited")
        return _rerank_ok([0.8, 0.1])

    candidates = [_cand("t1", 0.6), _cand("t2", 0.4)]
    trace = ProduceTrace()
    rerank_model_result(
        _spec(), ["t1", "t2"], {c.tag_id: c for c in candidates},
        model="R1", trace=trace, _post=flaky)
    assert calls["n"] == 3
    assert len(sleeps) == 2
    assert trace.raw_rows()[0]["parse_retried"] is False


def test_rerank_model_result_http_error_consumes_attempt(monkeypatch):
    """非 429 HTTP 状态错消耗 attempt：两次失败后 RuntimeError。"""
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gw.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k-test")
    calls = {"n": 0}

    def flaky(*a):
        calls["n"] += 1
        raise _RerankHTTPStatus(500, "boom")

    candidates = [_cand("t1", 0.6)]
    with pytest.raises(RuntimeError, match="重试"):
        rerank_model_result(
            _spec(), ["t1"], {c.tag_id: c for c in candidates},
            model="R1", _post=flaky)
    assert calls["n"] == 2


# ---- llm_rank 判据/输入域变体（统一比较式重排腿 2026-12-25）----

def test_rerank_goal_composition_identity():
    """RERANK_GOAL = LEAD_GATED + TASK_RELEVANCE 逐字节合成——REF 过门
    口径文本不变红线；新常量只做拆分重组，「整体重排」锚保留。"""
    from tagplatform.capabilities.prompts.templates import (
        RERANK_GOAL, RERANK_LEAD_GATED, RERANK_TASK_RELEVANCE)
    assert RERANK_GOAL == RERANK_LEAD_GATED + RERANK_TASK_RELEVANCE
    assert RERANK_GOAL.startswith(
        "下方候选标签已通过相关性门控，按相关性分数降序排列。")
    assert "整体重排" in RERANK_GOAL


def test_llm_rank_audience_criterion_pool_lead():
    """criterion="audience" + input_domain="pool"（统一腿实验格）：判据
    节换观众认可（保留「整体重排」锚——mock/桩分流依赖）、引导句换召回
    池口径；相关程度字样不再出现。"""
    library = _eval_library()
    tags = eligible_tags(library, None)
    by_id = {t.tag_id: t for t in tags}
    ids = [t.tag_id for t in tags]
    stub = _FlakyLLM([_rerank_body([("t1", "广为认可"), ("t2", "常用"),
                                    ("t7", "部分观众"), ("t9", "情感线")])])
    order = llm_rank_result(_spec(library=library), stub, ids, by_id,
                            criterion="audience", input_domain="pool")[0]
    assert order == ["t1", "t2", "t7", "t9"]
    prompt = stub.requests[0][0]["content"]
    assert "整体重排" in prompt
    assert "普通观众最可能用来描述" in prompt
    assert "认可程度（从高到低）" in prompt
    assert "相关程度（从高到低）" not in prompt
    assert "已通过相关性门控" not in prompt
    assert "召回得到的候选标签" in prompt


def test_llm_rank_input_domain_pool_relevance_prompt():
    """input_domain="pool"（criterion 缺省 relevance）：引导句换召回池
    口径、判据节保持相关性；缺省（gated）保持 legacy 文本（门控句）。"""
    library = _eval_library()
    tags = eligible_tags(library, None)
    by_id = {t.tag_id: t for t in tags}
    ids = [t.tag_id for t in tags]
    stub = _FlakyLLM([_rerank_body([("t1", "a"), ("t2", "b"),
                                    ("t7", "c"), ("t9", "d")])])
    llm_rank_result(_spec(library=library), stub, ids, by_id,
                    input_domain="pool")
    prompt = stub.requests[0][0]["content"]
    assert "召回得到的候选标签" in prompt
    assert "已通过相关性门控" not in prompt
    assert "与影片内容最相关" in prompt
    assert "相关程度（从高到低）" in prompt
    stub2 = _FlakyLLM([_rerank_body([("t1", "a"), ("t2", "b"),
                                     ("t7", "c"), ("t9", "d")])])
    llm_rank_result(_spec(library=library), stub2, ids, by_id)
    assert "已通过相关性门控" in stub2.requests[0][0]["content"]


def test_llm_rank_topk_cap_ten():
    """k_cap=10（统一腿输出 top-10）：12 输入 → 区间话术 最多 10/至少 5；
    输出条数在区间内照常收单。"""
    tags = [(f"t{i:02d}", f"标签{i}", "dir_eval", "评测夹具标签")
            for i in range(1, 13)]
    write_library(library_root(), dirs=[{
        "dir_id": "dir_eval", "parent_id": None, "level": 1,
        "dir_name": "评测标签", "dir_type": "dir_static",
        "applicable_scope": "content", "description": "闭环评测单测用",
        "aliases": []}], tags=[
        {"tag_id": tid, "dir_id": "dir_eval", "tag_name": name,
         "tag_type": "val_fixed", "description": desc, "status": "active"}
        for tid, name, _, desc in tags])
    from tagplatform.services.tags.library import try_load_library
    library = try_load_library()
    all_tags = eligible_tags(library, None)
    by_id = {t.tag_id: t for t in all_tags}
    ids = [t.tag_id for t in all_tags]
    stub = _FlakyLLM([_rerank_body(
        [(tid, f"依据{tid}") for tid in
         ("t01", "t03", "t02", "t05", "t04", "t07", "t06", "t08")])])
    order = llm_rank_result(_spec(library=library), stub, ids, by_id,
                            k_cap=10)[0]
    assert order == ["t01", "t03", "t02", "t05", "t04", "t07", "t06", "t08"]
    prompt = stub.requests[0][0]["content"]
    assert "最多包含 10 个" in prompt and "至少 5 个" in prompt


# ---- weighted_fuse（加权分数融合 2026-12-26）----

def test_weighted_fuse_two_legs_math():
    """手算锚（weights sf0.9/llm0.1）：覆盖标签 = 0.9·Sf + 0.1·名次分
    （名次分=(K+1−rank)/K，K=|llm 序|）；未进 llm 序的标签规则 b=单一
    评分源取该源分数（Sf 原样——0.9 稀释不发生）。"""
    fused = weighted_fuse({"relevance_est": 0.9, "llm_rank": 0.1},
                          {"t1": 1.0, "t2": 0.8, "t3": 0.6},
                          llm_order=["t2", "t3"])
    assert fused["t2"] == pytest.approx(0.9 * 0.8 + 0.1 * 1.0)
    assert fused["t3"] == pytest.approx(0.9 * 0.6 + 0.1 * 0.5)
    assert fused["t1"] == pytest.approx(1.0)


def test_weighted_fuse_three_legs_math():
    """三腿手算锚（weights sf0.8/llm0.1/rerank0.1）：llm 名次分 +
    rerank 网关连续分原样相加；rerank 未覆盖的标签只有双源时双源加权和。"""
    fused = weighted_fuse(
        {"relevance_est": 0.8, "llm_rank": 0.1, "rerank_model": 0.1},
        {"t1": 0.5, "t2": 0.4},
        llm_order=["t1", "t2"], rerank_scores={"t1": 0.7})
    assert fused["t1"] == pytest.approx(0.8 * 0.5 + 0.1 * 1.0 + 0.1 * 0.7)
    assert fused["t2"] == pytest.approx(0.8 * 0.4 + 0.1 * 0.5)


def test_weighted_fuse_no_extra_legs_passthrough():
    """无重排腿（仅 sf 源）：全部标签规则 b=Sf 原样（键域不变）。"""
    sf = {"t1": 0.9, "t2": 0.3}
    fused = weighted_fuse({"relevance_est": 1.0}, sf)
    assert fused == sf
