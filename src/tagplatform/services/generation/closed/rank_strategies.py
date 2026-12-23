"""闭环 v2 排序策略（相关性估计 / LLM 重排）与 RRF 组合器（T5）。

- relevance_est：现 v5 内容池链原样抽线（Srel 批评分 → 门控 →
  desc/dialogue/visual 证据腿 → fuse_sevi → Sf=0.2·Semb+0.5·Srel+
  0.3·Sevi）——门控与证据腿是该策略的内部步骤（成本控制+降噪）；
  返回 RelevanceRanking（rows 按 Sf 降序 + leg_scores/sevi/verdict
  按 (tag_id, target_type, target_id) 键 + 过门序），供 producer v2
  的 ProducedTag 映射复用（T1 台账裁决：二元组会让 T6 重复打分）。
- llm_rank：带 reason 重排（区间 k=min(RERANK_MAX_K, |输入|)、下限
  min(k, max(5, k//2))、1 次修复重试——12-23 实验修复轮 59/59 零失败；
  reason 是合规锚+精度锚，不可去）。输入域由 producer 决定：单独使用=
  全部内容候选；与 relevance_est 组合=过门者。score=(k−i)/k。
- rrf_combine：score=Σ 1/(k+rank_i)，归一化除以 n_lists/(k+1) → [0,1]
  （实验口径：RRF 纯 top-10；归一后 0.5 阈值语义几乎不触发）。

视觉腿判据 `_visual_leg_on` 与 producer 同逻辑本地实现（避免环依赖：
producer 将 import 本模块——T6 接线；判据三行，与 `_produce_v5` 严格
同式，漂移由 T6 端到端用例钉住）。

分层红线：本模块不得 import fastapi（recall.py 同款）。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from tagplatform.capabilities.prompts.templates import (
    DIRECT_CONTENT_HEADER, DIRECT_RETRY_HEAD, DIRECT_STAND,
    DIRECT_STAND_HEADER, RERANK_FORMAT, RERANK_GOAL, RERANK_RETRY_TAIL)
from tagplatform.services.generation.closed.parse import (
    LLMParseError, _strip_code_fence, build_name_index,
    parse_direct_output)
from tagplatform.services.generation.closed.scorer import (
    extract_evidence, fuse_sevi, relevance_material, score_evidence,
    score_relevance)
from tagplatform.services.generation.closed.selection import SelectionRow
from tagplatform.services.generation.closed.tag_block import (
    group_tags_by_dir, render_multi_dir_candidate_block)
from tagplatform.services.generation.trace import ProduceTrace
from tagplatform.services.tags.library import SCOPE_CONTENT, TagDef
from tagplatform.services.tags.mounting import Mount

logger = logging.getLogger(__name__)

# LLM 重排输出条数上限（12-23 实验口径：重排序取前 20 进 RRF）
RERANK_MAX_K = 20

# trace 批次行的目录标识（与 direct / llm_recall 同款语义）
TRACE_DIR = "llm_rank"

# 首跑 + 1 次修复重试（12-23 实验修复轮口径）；429 退避不消耗 attempt——
# 连续 429 达 _MAX_429 次即放弃（同 llm_recall，防配额耗尽型挂死）
_MAX_ATTEMPTS = 2
_MAX_429 = 3
_SLEEP = time.sleep

# 节头与 llm_recall 同款（实验验证过的五节文案）
_GOAL_HEADER = "# 任务"
_TAGS_HEADER = "# 候选标签"
_FORMAT_HEADER = "# 输出格式"


@dataclass(frozen=True)
class RelevanceRanking:
    """relevance_est 策略产物：rows（Sf 降序）+ 映射副产物（键 =
    (tag_id, target_type, target_id)，与 _produce_v5 的局部 dict 同款），
    ProducedTag 映射与置信度腿直接复用，不重复打分。"""

    rows: list[SelectionRow]
    passed_ids: list[str]
    leg_scores_by_key: dict[tuple[str, str, str], dict[str, int]] = field(
        default_factory=dict)
    sevi_by_key: dict[tuple[str, str, str], float] = field(
        default_factory=dict)
    verdict_by_key: dict[tuple[str, str, str], dict] = field(
        default_factory=dict)


def _visual_leg_on(cfg, spec) -> bool:
    """v5 视觉腿启用判据（与 producer._visual_leg_on 同式，本地副本）：
    权重 > 0 且帧模态在输入档位内。"""
    if cfg.scorer_evi_weights[2] <= 0:
        return False
    modalities = spec.input_modalities
    return modalities is None or "frame" in modalities


def rank_relevance_est(spec, llm, cfg, candidates, by_id,
                       trace: ProduceTrace | None = None) -> RelevanceRanking:
    """相关性估计排序：v5 内容池链抽线（语义零变化）。

    门控丢弃 trace "gate"；证据腿空过门集零调用（score_evidence 空入
    既有退化路径）；rows 按 Sf 降序，passed_ids 与行序一致。
    """
    verdicts = score_relevance(llm, spec, candidates, cfg, trace)
    passing: list[dict] = []
    for verdict in verdicts:
        s_rel = (verdict["score"] - 1) / 4
        if s_rel < cfg.gate_threshold:
            if trace is not None:
                trace.resolve(verdict["tag_id"], "gate",
                              applicability=verdict["score"])
            logger.debug(
                "relevance_est 标签 %s 门控不过（relevance=%d，Srel=%.2f "
                "< 阈值 %.2f），已丢弃", verdict["tag_id"], verdict["score"],
                s_rel, cfg.gate_threshold)
            continue
        passing.append(verdict)
    visual_on = _visual_leg_on(cfg, spec)
    desc_by_tag = {v["tag_id"]: v["score"]
                   for v in score_evidence(llm, spec, passing, "desc",
                                           cfg, trace)}
    dialogue_by_tag = {v["tag_id"]: v["score"]
                       for v in score_evidence(llm, spec, passing,
                                               "dialogue", cfg, trace)}
    visual_by_tag = ({v["tag_id"]: v["score"]
                      for v in score_evidence(llm, spec, passing, "visual",
                                              cfg, trace)}
                     if visual_on else {})
    evi_weights = {"desc": cfg.scorer_evi_weights[0],
                   "dialogue": cfg.scorer_evi_weights[1],
                   "visual": cfg.scorer_evi_weights[2]}
    a, b, c = cfg.sf_weights
    scenes_by_id = {scene.scene_id: scene
                    for scene in spec.content.content.scenes}
    rows: list[SelectionRow] = []
    leg_scores_by_key: dict[tuple[str, str, str], dict[str, int]] = {}
    sevi_by_key: dict[tuple[str, str, str], float] = {}
    verdict_by_key: dict[tuple[str, str, str], dict] = {}
    for verdict in passing:
        tag_id = verdict["tag_id"]
        candidate = by_id[tag_id]
        s_rel = (verdict["score"] - 1) / 4
        leg_scores = {"desc": desc_by_tag[tag_id],
                      "dialogue": dialogue_by_tag[tag_id]}
        if visual_on:
            leg_scores["visual"] = visual_by_tag[tag_id]
        sevi = fuse_sevi(leg_scores, evi_weights)
        sf = a * candidate.score + b * s_rel + c * sevi
        evidence = extract_evidence(verdict["reason"], scenes_by_id)
        key = (tag_id, SCOPE_CONTENT, "")
        rows.append(SelectionRow(
            sf=sf,
            tag_id=tag_id,
            dir_id=candidate.dir_id,
            applicability=verdict["score"],
            evidence=evidence,
            mount=Mount(SCOPE_CONTENT, spec.asset_id),
        ))
        leg_scores_by_key[key] = leg_scores
        sevi_by_key[key] = sevi
        verdict_by_key[key] = verdict
    rows.sort(key=lambda row: -row.sf)
    passed_ids = [row.tag_id for row in rows]
    return RelevanceRanking(rows=rows, passed_ids=passed_ids,
                            leg_scores_by_key=leg_scores_by_key,
                            sevi_by_key=sevi_by_key,
                            verdict_by_key=verdict_by_key)


def _build_rerank_prompt(spec, tags: list[TagDef], k: int,
                         min_n: int) -> str:
    """五节重排提示词：goal=RERANK_GOAL、stand=DIRECT_STAND、候选块、
    内容、format=RERANK_FORMAT（区间 + reason 非空契约）。"""
    return "\n\n".join([
        _GOAL_HEADER + "\n" + RERANK_GOAL.format(k=k),
        DIRECT_STAND_HEADER + "\n" + DIRECT_STAND.format(k=k),
        _TAGS_HEADER + "\n" + render_multi_dir_candidate_block(
            group_tags_by_dir(spec.library, tags)),
        DIRECT_CONTENT_HEADER + "\n" + relevance_material(spec),
        _FORMAT_HEADER + "\n" + RERANK_FORMAT.format(k=k, min_n=min_n),
    ])


def _error_body(text: str | None) -> str | None:
    """网关错误体识别（ok=True 的 content 是 {"error": ...}）。"""
    s = _strip_code_fence(text or "").lstrip()
    if s.startswith("{") and ('"error"' in s[:200] or '"code"' in s[:200]):
        return "429" if '"code": 429' in s[:200] else "error"
    return None


def llm_rank_result(spec, llm, candidate_ids: list[str],
                    by_id: dict[str, TagDef], *,
                    k_cap: int = RERANK_MAX_K,
                    trace: ProduceTrace | None = None,
                    ) -> tuple[list[str], dict[str, str]]:
    """LLM 重排：返回 (有序 id 列表, {tag_id: reason})——reason 供仅
    llm_rank 路径的 evidence/applicability_reason（闭环策略化 T6；
    组合路径只需序，用 `llm_rank_order`）。

    - k=min(k_cap, |输入|)；下限 min_n=min(k, max(5, k//2))（k<10 时
      收敛到 k——区间话术不出现「下限>上限」的自相矛盾）；
    - 解析复用 parse_direct_output（min_count 区间放宽——T5）；
    - _MAX_ATTEMPTS=2 修复重试（错误原文回拼 RERANK_RETRY_TAIL）；
      429 退避不消耗 attempt；额度耗尽抛 LLMParseError；
    - trace 非空时记一批（dir_id=TRACE_DIR）。
    """
    if not candidate_ids:
        return [], {}
    tags = [by_id[tid] for tid in candidate_ids if tid in by_id]
    k = min(k_cap, len(tags))
    min_n = min(k, max(5, k // 2))
    name_index = build_name_index(
        (tag.tag_id, tag.tag_name, tag.aliases) for tag in tags)
    candidate_set = [tag.tag_id for tag in tags]
    prompt = _build_rerank_prompt(spec, tags, k, min_n)
    attempt = 0
    n429 = 0
    last_error: str | None = None
    while attempt < _MAX_ATTEMPTS:
        if attempt == 0:
            text = prompt
        else:
            text = (prompt + DIRECT_RETRY_HEAD + str(last_error)
                    + RERANK_RETRY_TAIL.format(k=k, min_n=min_n))
        resp = llm.complete([{"role": "user", "content": text}],
                            spec.run_id)
        if not resp.ok:
            raise RuntimeError(
                f"LLM 调用失败（LLM 重排）: {resp.raw.get('error')}")
        kind = _error_body(resp.content)
        if kind == "429":
            n429 += 1
            if n429 > _MAX_429:
                raise RuntimeError(
                    f"LLM 重排连续 429 限流超 {_MAX_429} 次（run="
                    f"{spec.run_id}），放弃该片")
            wait = min(330, 65 * n429)
            logger.warning("LLM 重排 429 限流，退避 %ds（run=%s）",
                           wait, spec.run_id)
            _SLEEP(wait)
            continue
        if kind is None:
            try:
                parsed = parse_direct_output(
                    resp.content, candidate_set, k, name_index,
                    min_count=min_n)
                if trace is not None:
                    trace.note_batch(TRACE_DIR, 0, len(parsed),
                                     attempt > 0, resp.content or "")
                return ([item["tag_id"] for item in parsed],
                        {item["tag_id"]: item["reason"] for item in parsed})
            except LLMParseError as exc:
                last_error = str(exc)
        else:
            last_error = ("模型拒答: "
                          + _strip_code_fence(resp.content or "")
                          .lstrip()[:120])
        attempt += 1
    raise LLMParseError(
        f"LLM 重排重试 {_MAX_ATTEMPTS} 次后仍不合格: {last_error}")


def llm_rank_order(spec, llm, candidate_ids: list[str],
                   by_id: dict[str, TagDef], *,
                   k_cap: int = RERANK_MAX_K,
                   trace: ProduceTrace | None = None) -> list[str]:
    """LLM 重排（只回序；reason 版见 `llm_rank_result`）。"""
    return llm_rank_result(spec, llm, candidate_ids, by_id,
                           k_cap=k_cap, trace=trace)[0]


def rrf_combine(ranked_lists: list[list[str]], *, k: int = 60) -> dict[str, float]:
    """RRF 融合：score=Σ 1/(k+rank_i)（1 基名次），归一化除以理论最大值
    n_lists/(k+1) → [0,1]（保留策略阈值的分数域统一，spec §5.6）。"""
    n_lists = len(ranked_lists)
    if n_lists == 0:
        return {}
    raw: dict[str, float] = {}
    for ranked in ranked_lists:
        for rank, tid in enumerate(ranked, start=1):
            raw[tid] = raw.get(tid, 0.0) + 1.0 / (k + rank)
    scale = n_lists / (k + 1)
    return {tid: score / scale for tid, score in raw.items()}
