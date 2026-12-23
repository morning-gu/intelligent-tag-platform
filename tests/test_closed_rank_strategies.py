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

from tagplatform.services.generation.closed.parse import (
    LLMParseError, build_name_index)
from tagplatform.services.generation.closed.rank_strategies import (
    llm_rank_order, rank_relevance_est, rrf_combine)
from tagplatform.services.generation.closed.recall import RecallCandidate
from tagplatform.services.generation.closed.run_config import ClosedRunConfig
from tagplatform.services.generation.trace import ProduceTrace
from tests.eval_fixture import _eval_library
from tests.library_fixture import library_root, write_library
from tests.test_closed_scorer import _FlakyLLM, _spec
from tagplatform.services.generation.closed.direct_select import eligible_tags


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


# ---- rank_relevance_est ----

def test_rank_relevance_est_gate_and_sf():
    """v5 内容池链抽线：Srel<0.75 门控丢弃（trace gate）；Sf 手算锚
    = 0.2·0.6 + 0.5·1.0 + 0.3·0.75（desc/dialogue 均 4 分 →
    fuse_sevi=0.5·(3/4)+0.5·(3/4)=0.75）。"""
    candidates = [_cand("t1", 0.6), _cand("t2", 0.4)]
    by_id = {c.tag_id: c for c in candidates}
    cfg = ClosedRunConfig()  # gate=0.75、sf=(0.2,0.5,0.3)、evi=(0.5,0.5,0)
    stub = _FlakyLLM([_rel_body({"t1": 5, "t2": 2}),
                      _evi_body("t1", 4), _evi_body("t1", 4)])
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
    stub = _FlakyLLM([_rel_body({"t1": 4}), _evi_body("t1", 4),
                      _evi_body("t1", 2)])
    ranking = rank_relevance_est(_spec(library=_eval_library()), stub, cfg,
                                 candidates, by_id, None)
    assert len(stub.requests) == 3  # relevance + desc + dialogue
    assert ranking.leg_scores_by_key[("t1", "content", "")] == {
        "desc": 4, "dialogue": 2}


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
