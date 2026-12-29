"""闭环 v2 排序策略（相关性估计 / LLM 重排）与 RRF 组合器（T5）。

- relevance_est：现 v5 内容池链原样抽线（Srel 批评分 → 门控 →
  desc/dialogue/visual 证据腿 → fuse_sevi → Sf=0.2·Semb+0.5·Srel+
  0.3·Sevi）——门控与证据腿是该策略的内部步骤（成本控制+降噪）；
  返回 RelevanceRanking（rows 按 Sf 降序 + leg_scores/sevi/verdict
  按 (tag_id, target_type, target_id) 键 + 过门序），供 producer v2
  的 ProducedTag 映射复用（T1 台账裁决：二元组会让 T6 重复打分）。
- llm_rank：带 reason 重排（区间 k=min(RERANK_MAX_K, |输入|)、下限
  min(k, max(5, k//2))、1 次修复重试——12-23 实验修复轮 59/59 零失败；
  reason 是合规锚+精度锚，不可去）。判据/输入域可配（统一比较式重排腿
  2026-12-25：criterion relevance/audience、input_domain gated/pool，
  缺省=REF 口径逐字节）。输入域由 producer 决定：单独使用=全部内容候选；
  与 relevance_est 组合=过门者（input_domain="pool" 恒全池）。
  score=(k−i)/k。
- rrf_combine：score=Σ 1/(k+rank_i)，归一化除以 n_lists/(k+1) → [0,1]
  （实验口径：RRF 纯 top-10；归一后 0.5 阈值语义几乎不触发）。

视觉腿判据 `_visual_leg_on` 与 producer 同逻辑本地实现（避免环依赖：
producer 将 import 本模块——T6 接线；判据三行，与 `_produce_v5` 严格
同式，漂移由 T6 端到端用例钉住）。

分层红线：本模块不得 import fastapi（recall.py 同款）。
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field

from tagplatform.capabilities.prompts.templates import (
    DIRECT_CONTENT_HEADER, DIRECT_RETRY_HEAD, DIRECT_STAND,
    DIRECT_STAND_HEADER, RERANK_FORMAT, RERANK_LEAD_GATED, RERANK_LEAD_POOL,
    RERANK_RETRY_TAIL, RERANK_STAND_AUDIENCE, RERANK_TASK_AUDIENCE,
    RERANK_TASK_RELEVANCE)
from tagplatform.services.generation.closed.parse import (
    LLMParseError, _strip_code_fence, build_name_index,
    parse_direct_output)
from tagplatform.services.generation.closed.scorer import (
    extract_evidence, fuse_sevi, relevance_material, score_evidence,
    score_evidence_legs, score_relevance)
from tagplatform.services.generation.closed.selection import SelectionRow
from tagplatform.services.generation.closed.tag_block import (
    group_tags_by_dir, render_multi_dir_candidate_block)
from tagplatform.services.generation.trace import ProduceTrace
from tagplatform.services.tags.library import (
    SCOPE_CONTENT, TagDef, tag_embedding_text)
from tagplatform.services.tags.mounting import Mount

logger = logging.getLogger(__name__)

# LLM 重排输出条数上限（12-23 实验口径：重排序取前 20 进 RRF）
RERANK_MAX_K = 20

# trace 批次行的目录标识（与 direct / llm_recall 同款语义）
TRACE_DIR = "llm_rank"

# rerank_model 腿（网关交叉编码器重排，2026-12-24）：trace 目录标识与
# 重试口径（传输/HTTP 错重试 2 次；429 退避不消耗 attempt——同 llm_rank）
TRACE_DIR_RERANK = "rerank_model"
_RERANK_ATTEMPTS = 2


class _RerankHTTPStatus(Exception):
    """/rerank 非 2xx 状态收拢（429 退避判定用；_post_rerank 抛）。"""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code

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
    leg_reasons_by_key: dict[tuple[str, str, str], dict[str, str]] = field(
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
    # 三腿经 score_evidence_legs 腿间+批级扁平化并行（2027-01 拍板），
    # 总在飞数 ≤ cfg.inner_concurrency
    legs = ["desc", "dialogue"] + (["visual"] if visual_on else [])
    evi_by_leg = score_evidence_legs(llm, spec, passing, legs, cfg, trace)
    desc_verdicts = evi_by_leg.get("desc", [])
    dialogue_verdicts = evi_by_leg.get("dialogue", [])
    visual_verdicts = evi_by_leg.get("visual", [])
    desc_by_tag = {v["tag_id"]: v["score"] for v in desc_verdicts}
    dialogue_by_tag = {v["tag_id"]: v["score"] for v in dialogue_verdicts}
    visual_by_tag = {v["tag_id"]: v["score"] for v in visual_verdicts}
    reasons = {
        "desc": {v["tag_id"]: v["reason"] for v in desc_verdicts},
        "dialogue": {v["tag_id"]: v["reason"] for v in dialogue_verdicts},
        "visual": {v["tag_id"]: v["reason"] for v in visual_verdicts},
    }
    evi_weights = {"desc": cfg.scorer_evi_weights[0],
                   "dialogue": cfg.scorer_evi_weights[1],
                   "visual": cfg.scorer_evi_weights[2]}
    a, b, c = cfg.sf_weights
    scenes_by_id = {scene.scene_id: scene
                    for scene in spec.content.content.scenes}
    rows: list[SelectionRow] = []
    leg_scores_by_key: dict[tuple[str, str, str], dict[str, int]] = {}
    leg_reasons_by_key: dict[tuple[str, str, str], dict[str, str]] = {}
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
        leg_reasons_by_key[key] = {
            leg: reason_by_tag[tag_id]
            for leg, reason_by_tag in reasons.items()
            if leg in leg_scores
        }
        sevi_by_key[key] = sevi
        verdict_by_key[key] = verdict
    rows.sort(key=lambda row: -row.sf)
    passed_ids = [row.tag_id for row in rows]
    return RelevanceRanking(rows=rows, passed_ids=passed_ids,
                            leg_scores_by_key=leg_scores_by_key,
                            leg_reasons_by_key=leg_reasons_by_key,
                            sevi_by_key=sevi_by_key,
                            verdict_by_key=verdict_by_key)


def _build_rerank_prompt(spec, tags: list[TagDef], k: int, min_n: int,
                         criterion: str = "relevance",
                         input_domain: str = "gated") -> str:
    """五节重排提示词：goal=引导句×判据节拆分重组（统一比较式重排腿
    2026-12-25——input_domain 选引导句、criterion 选判据节；缺省组合
    逐字节等于原 RERANK_GOAL，REF 文本不变）、stand 按判据选择（观众
    认可判据换 RERANK_STAND_AUDIENCE）、候选块、内容、format=RERANK_FORMAT
    （区间 + reason 非空契约）。"""
    lead = (RERANK_LEAD_GATED if input_domain == "gated"
            else RERANK_LEAD_POOL)
    task = (RERANK_TASK_RELEVANCE if criterion == "relevance"
            else RERANK_TASK_AUDIENCE)
    stand = DIRECT_STAND if criterion == "relevance" else RERANK_STAND_AUDIENCE
    return "\n\n".join([
        _GOAL_HEADER + "\n" + (lead + task).format(k=k),
        DIRECT_STAND_HEADER + "\n" + stand.format(k=k),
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
                    criterion: str = "relevance",
                    input_domain: str = "gated",
                    trace: ProduceTrace | None = None,
                    ) -> tuple[list[str], dict[str, str]]:
    """LLM 重排：返回 (有序 id 列表, {tag_id: reason})——reason 供仅
    llm_rank 路径的 evidence/applicability_reason（闭环策略化 T6；
    组合路径只需序，用 `llm_rank_order`）。

    - k=min(k_cap, |输入|)；下限 min_n=min(k, max(5, k//2))（k<10 时
      收敛到 k——区间话术不出现「下限>上限」的自相矛盾）；
    - criterion/input_domain（统一比较式重排腿 2026-12-25）：判据
      （relevance=内容相关 REF 口径 / audience=观众认可）与引导句输入域
      （gated=过门口径 / pool=召回池口径）；缺省组合=legacy 文本逐字节；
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
    prompt = _build_rerank_prompt(spec, tags, k, min_n,
                                  criterion=criterion,
                                  input_domain=input_domain)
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
        if trace is not None:
            # 重试/429 退避轮都是真调用，各计一次（usage 缺失按零
            # tokens 计 calls）
            trace.note_usage("recall", resp.usage)
            trace.note_timing("recall", getattr(resp, "latency_ms", None))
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
                   criterion: str = "relevance",
                   input_domain: str = "gated",
                   trace: ProduceTrace | None = None) -> list[str]:
    """LLM 重排（只回序；reason 版见 `llm_rank_result`）。"""
    return llm_rank_result(spec, llm, candidate_ids, by_id, k_cap=k_cap,
                           criterion=criterion, input_domain=input_domain,
                           trace=trace)[0]


def _rerank_endpoint() -> tuple[str, str]:
    """/rerank 端点：base/key 复用 LLM 端点两环境变量（settings 指向名）。
    base 缺失显式 RuntimeError（不静默降级）。"""
    from tagplatform.settings import Settings

    s = Settings()
    base = (os.environ.get(s.llm_base_url_env) or "").rstrip("/")
    key = os.environ.get(s.llm_api_key_env) or ""
    if not base:
        raise RuntimeError(
            f"rerank 端点未配置（环境变量 {s.llm_base_url_env} 缺失）")
    return base, key


def _post_rerank(base_url, api_key, payload, connect_timeout, read_timeout,
                 call_timeout) -> dict:
    """网关 POST {base}/rerank（Cohere 风格）：results[{index,
    relevance_score}] 按分降序。HTTP 状态错收拢 _RerankHTTPStatus，
    其余异常原样上抛。超时三件套沿用 LLM 传输口径。"""
    import httpx2

    try:
        with httpx2.Client(timeout=httpx2.Timeout(
                call_timeout, connect=connect_timeout,
                read=read_timeout)) as client:
            resp = client.post(
                f"{base_url}/rerank", json=payload,
                headers={"Authorization": f"Bearer {api_key}"})
            resp.raise_for_status()
            return resp.json()
    except httpx2.HTTPStatusError as exc:
        raise _RerankHTTPStatus(exc.response.status_code,
                                str(exc)) from exc


# rerank 单请求 query 上限（2026-12-25 c606 实证：query=整部剧情台词
# 不截断时，>29.7k 字符的 /rerank 确定性 502——网关上游时限随 query×docs
# 计算量增长，同 payload 重试必败；24k 留 ~18% 余量。分块间 max 合成——
# 任一片段命中即算支持，均值会被无关片段稀释）
_RERANK_QUERY_CHUNK = 24_000


def _chunk_query(query: str) -> list[str]:
    """等宽分块：≤24k 单块原样（其余腿/多数片零行为变化），超长切片不丢字。"""
    if len(query) <= _RERANK_QUERY_CHUNK:
        return [query]
    return [query[i:i + _RERANK_QUERY_CHUNK]
            for i in range(0, len(query), _RERANK_QUERY_CHUNK)]


def rerank_model_result(spec, candidate_ids: list[str],
                        by_id: dict[str, TagDef], *, model: str,
                        k_cap: int = RERANK_MAX_K,
                        trace: ProduceTrace | None = None,
                        _post=None) -> tuple[list[str], dict[str, float]]:
    """rerank_model 腿：网关交叉编码器对（query=完整剧情台词材料按
    _RERANK_QUERY_CHUNK 分块, document=标签名。描述）打连续相关分。

    - 返回 (前 k_cap 有序 id, 全池 {tag_id: 分})——序供 RRF（与 llm_rank
      同截前 20），全量分进 trace 持久化（rerank 臂拍板：产物保留 rerank
      结果，离线可补算单腿口径）；分块间 max 合成；
    - documents 用 tag_embedding_text（名。描述——与向量召回同源文本）；
      query 用 relevance_material（档位决定台词行）；
    - 网关漏报候选 0 分垫底（全池覆盖，不消失）；
    - 重试（逐块）：传输/HTTP 错 2 次；429 退避不消耗 attempt（同
      llm_rank）；耗尽抛 RuntimeError（worker 按片失败处理）；
    - trace 一批：dir_id=rerank_model、content=JSON（model/scores=合并分/
      ordered/n_chunks/chunk_scores）。
    """
    if not candidate_ids:
        return [], {}
    tags = [by_id[tid] for tid in candidate_ids if tid in by_id]
    if not tags:
        return [], {}
    base, key = _rerank_endpoint()
    from tagplatform.settings import Settings

    s = Settings()
    documents = [tag_embedding_text(t.tag_name, t.description) for t in tags]
    post = _post if _post is not None else _post_rerank
    combined: dict[str, float] = {t.tag_id: 0.0 for t in tags}
    chunk_scores: list[dict] = []
    retried = False
    for ci, chunk in enumerate(_chunk_query(relevance_material(spec))):
        payload = {"model": model, "query": chunk, "documents": documents}
        attempt = 0
        n429 = 0
        last_error: str | None = None
        while attempt < _RERANK_ATTEMPTS:
            try:
                data = post(base, key, payload, s.llm_connect_timeout,
                            s.llm_read_timeout, s.llm_call_timeout)
            except _RerankHTTPStatus as exc:
                if exc.status_code == 429:
                    n429 += 1
                    if n429 > _MAX_429:
                        raise RuntimeError(
                            f"rerank 连续 429 限流超 {_MAX_429} 次（run="
                            f"{spec.run_id}），放弃该片") from exc
                    wait = min(330, 65 * n429)
                    logger.warning("rerank 429 限流，退避 %ds（run=%s）",
                                   wait, spec.run_id)
                    _SLEEP(wait)
                    continue
                last_error = f"HTTP {exc.status_code}: {exc}"
            except Exception as exc:  # 传输层（连接/超时/解析）统一重试
                last_error = repr(exc)
            else:
                results = (data.get("results")
                           if isinstance(data, dict) else None)
                if isinstance(results, list):
                    block: dict[str, float] = {}
                    for item in results:
                        idx = (item.get("index")
                               if isinstance(item, dict) else None)
                        score = (item.get("relevance_score")
                                 if isinstance(item, dict) else None)
                        if (isinstance(idx, int) and 0 <= idx < len(tags)
                                and isinstance(score, (int, float))):
                            block[tags[idx].tag_id] = float(score)
                    chunk_scores.append({"chunk": ci, "chars": len(chunk),
                                         "scores": block})
                    for tid, score in block.items():
                        combined[tid] = max(combined.get(tid, 0.0), score)
                    retried = retried or attempt > 0
                    break
                last_error = (f"rerank 响应缺 results 列表: "
                              f"{str(data)[:120]}")
            attempt += 1
        else:
            raise RuntimeError(
                f"rerank 分块 {ci}（{len(chunk)} 字符）重试 "
                f"{_RERANK_ATTEMPTS} 次后仍失败: {last_error}")
    ordered = sorted(combined, key=lambda tid: -combined[tid])
    if trace is not None:
        trace.note_batch(
            TRACE_DIR_RERANK, 0, len(combined), retried,
            json.dumps({"model": model, "scores": combined,
                        "ordered": ordered[:k_cap],
                        "n_chunks": len(chunk_scores),
                        "chunk_scores": chunk_scores},
                       ensure_ascii=False, sort_keys=True))
    return ordered[:k_cap], combined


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


def weighted_fuse(weights: dict[str, float], sf_scores: dict[str, float],
                  *, llm_order: list[str] | None = None,
                  rerank_scores: dict[str, float] | None = None,
                  ) -> dict[str, float]:
    """加权分数融合（weighted fusion 2026-12-26）：score = Σ w_i·s_i。

    - Sf 为主分槽位（键域 = sf_scores 键集 = 过门行）；llm_rank 贡献
      名次分 (K+1−rank)/K（K=|llm_order|）；rerank_model 贡献网关连续
      分原样；权重键集与各腿在场一致性由 config 层 `_finalize_fusion`
      收口（缺权重键 KeyError 显性失败）；
    - 规则 b（拍板 2026-12-26）：仅单一策略评分的标签取该策略分数为最终
      分——未进 llm 序/网关未覆盖的行保持 Sf 原样（不发生权重稀释）；
    - 键域= sf_scores：llm/rerank 域外分（如 pool 输入域的未过门标签）
      不产行。
    """
    from tagplatform.services.generation.closed.run_config import (
        RANK_LLM_RANK, RANK_RELEVANCE_EST, RANK_RERANK_MODEL)
    k = len(llm_order) if llm_order else 0
    rank_score = ({tid: (k + 1 - rank) / k
                   for rank, tid in enumerate(llm_order, start=1)}
                  if llm_order else {})
    fused: dict[str, float] = {}
    for tid, sf in sf_scores.items():
        parts: list[tuple[float, float]] = [(weights[RANK_RELEVANCE_EST], sf)]
        if tid in rank_score:
            parts.append((weights[RANK_LLM_RANK], rank_score[tid]))
        if rerank_scores is not None and tid in rerank_scores:
            parts.append((weights[RANK_RERANK_MODEL], rerank_scores[tid]))
        fused[tid] = (parts[0][1] if len(parts) == 1
                      else sum(w * s for w, s in parts))
    return fused
