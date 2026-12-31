"""单片 badcase 指标：raw_results.json 行 → 逐片 P/R/Spearman 与明细三表（纯函数）。

对账口径：与闭环网格/节（`closed_ranking.evaluate_closed`）共用同一套
原语（`ranking.precision_at_k` / `recall_at_k` / `ndcg_at_k`、
`closed_ranking.spearman` / `gt_top_ids` / `window_hits` / `make_grader`）
与同一样本构造（ranked=计分清单 tuple、relevance=gt∩库、system_scores=
产出 sf），因此单片五指标与 n_grid / ndcg 节值可精确对账
（test_reconciliation_with_grid 钉死）；该 θ 下相关集为空的影片，网格靠
valid_theta 预滤、单片自管 null，两侧都不进平均。

门参（报告重设计 2026-12-01）：theta1/theta2/k/n 四参缺省走常量
（0.2 / 0.8 / 10 / 3，与记录行同源，closed_ranking 常量）——P 门=θ1、
R 门=θ2、名次窗=gt 前 n·k；p 对账 (θ1, k) 格、r 对账 (θ2, k) 格、
p_n/r_n 对账 n_grid (k, n) 格、ndcg 对账 ndcg_graded ((θ1,θ2), k) 点；
n_relevant 跟 θ2；produced 双 hit 门（hit_theta1=gt≥θ1、hit_n=∈窗）；
misses 一表双标记（miss_theta2 / miss_n——漏检语义 = 相关 ∧ 不在系统
top-K，含「产出但排序在 K 外」，其 lost_at 归 "kept_below_k" 档）；
Spearman 与门参无关。
已知取舍：precision/recall 原语对空相关集记 0.0，本模块先判 θ-相关集
为空 → None、非空才调（None≠0）；计分清单空的 ok 片 p_n/r_n 记 0.0
（真实零产出非缺数据，不占 None）；计分清单与明细顺序防御性按
(-sf, tag_id) 重排，不信任输入序。
管线追踪（2026-11-26，funnel trace）：closed 干跑的 raw 行可选带 "trace"
键（ProduceTrace.snapshot 形状：max_tags/candidates/batches/fabricated，
见 generation/trace.py）。读侧纪律：漏斗计数一律由候选行纯派生
（funnel_counts——落盘只存逐候选行，单一事实源），trace 缺失（老 run/
失败片）→ funnel/trace/lost_at 全 None（「暂无」，None≠0）且键恒在；
misses 的 lost_at 与 trace 交叉定位丢失环节（unrecalled=不在候选，含
dir_asset/dir_online 来源目录召回口径剔除——本就不入册；kept_below_k=
产出但名次≥k，不依赖 trace）。

分层红线：只用标准库 + 上述两个 eval 模块，不 import fastapi / numpy /
scipy（与 closed_ranking.py 同款约束）。
"""

from __future__ import annotations

from tagplatform.services.eval.closed_ranking import (
    DEFAULT_K_P,
    DEFAULT_KS,
    DEFAULT_N,
    DEFAULT_NS,
    DEFAULT_THETA_P,
    DEFAULT_THETA_R,
    DEFAULT_THETAS,
    gt_top_ids,
    make_grader,
    spearman,
    window_hits,
)
from tagplatform.services.eval.ranking import (
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
)

__all__ = [
    "breakdown_movie",
    "funnel_counts",
    "summarize_movies",
]


# ---------------------------------------------------------------- 内部口径

def _gt_space(rows: list[dict]) -> set[str]:
    """GT 空间：本批各行 gt 键的并集（produced 的计分资格以批内 gt 为准）。"""
    space: set[str] = set()
    for row in rows:
        space |= set(row.get("gt") or {})
    return space


def _relevance(row: dict, library_ids: set[str]) -> dict[str, float]:
    """该片相关度表：gt ∩ 库（库外标签无基准分，不可评）。"""
    return {tag: float(score) for tag, score in (row.get("gt") or {}).items()
            if tag in library_ids}


def _scoring(row: dict, gt_space: set[str]) -> list[dict]:
    """计分清单：produced 代表制去重（拍板 6）后防御性按 (-sf, tag_id) 排。

    同标签多实例（Phase 3：场景/角色级）取 sf 最高的实例代表进计分
    清单——标签在计分清单恰出现一次（GT 是影片级，与现有指标口径兼容
    ）；明细层（breakdown produced 表）保留全实例不去重。空间外条目
    剔除（不占 P@K 的坑），由调用方另行列名。
    """
    best: dict[str, dict] = {}
    for entry in (row.get("produced") or []):
        tag_id = entry.get("tag_id")
        if tag_id not in gt_space:
            continue
        kept = best.get(tag_id)
        if kept is None or float(entry.get("sf", 0.0)) > float(
                kept.get("sf", 0.0)):
            best[tag_id] = entry
    entries = list(best.values())
    entries.sort(key=lambda e: (-float(e.get("sf", 0.0)), e["tag_id"]))
    return entries


def _movie_metrics(row: dict, gt_space: set[str], relevance: dict[str, float],
                   theta1: float, theta2: float, k: int, n: int
                   ) -> tuple[float | None, float | None, float | None,
                              float | None, float | None, float | None]:
    """单片 (p@θ1, r@θ2, spearman, p_n, r_n固k, ndcg三档)；None=算不出。

    - 失败片或无交集（relevance 空）→ 六项全 None；
    - p 与 r 各用各的门：θ1-相关集为空 → p=None、θ2-相关集为空 →
      r=None（原语对空相关集记 0.0，网格靠 valid_theta 预滤规避，单片
      必须先判空再调；各 θ 各对齐各 θ 的网格排除规则）；
    - p_n / r_n：名次窗（gt 前 n·k）两指标——口径统一 2026-12-02（与 θ 系
      同形）：p_n = hits/k（固定分母）、r_n = hits/实际窗大小（真值数量）；
      恒有定义；计分清单空 → 0.0（真实零产出，非缺数据）；
    - ndcg：三档分级（gain=make_grader(theta1, theta2)）——全零增益片
      （IDCG≤0）None 剔除（None≠0）；
    - spearman 与门参无关、与 assemble_report 同式：sorted(relevance) 上
      [计分 sf.get(t, 0.0)] × [gt 分]（未产出的交集标签按 0 分补位）。
    """
    if not row.get("ok") or not relevance:
        return (None, None, None, None, None, None)
    scoring = _scoring(row, gt_space)
    ranked = tuple(e["tag_id"] for e in scoring)
    p = (precision_at_k(ranked, relevance, k, relevant_grade=theta1)
         if any(s >= theta1 for s in relevance.values()) else None)
    r = (recall_at_k(ranked, relevance, k, relevant_grade=theta2)
         if any(s >= theta2 for s in relevance.values()) else None)
    window = gt_top_ids(relevance, n * k)
    hits = window_hits(ranked, window, k)
    # 口径统一 2026-12-02：P 固定 K 分母（短表罚分）、R 实际窗大小
    # （relevance 非空 → 窗恒非空，无除零）；清单空 → hits=0 双指标 0.0
    p_n = hits / k if k > 0 else 0.0
    r_n = hits / len(window)
    grader = make_grader(theta1, theta2)
    ndcg = (ndcg_at_k(ranked, relevance, k, gain=grader)
            if any(grader(v) > 0 for v in relevance.values()) else None)
    system_scores = {e["tag_id"]: float(e.get("sf", 0.0)) for e in scoring}
    keys = sorted(relevance)
    sp = spearman([system_scores.get(t, 0.0) for t in keys],
                  [relevance[t] for t in keys])
    return (p, r, sp, p_n, r_n, ndcg)


# ---------------------------------------------------------------- 管线追踪读侧（funnel trace）

def funnel_counts(trace: dict | None) -> dict | None:
    """从 trace snapshot 纯派生漏斗计数（十键全 int）；trace 缺失 → None。

    None≠0「暂无」纪律：trace=None / 老行无键 → None（暂无），不是全 0；
    trace 存在（哪怕空 dict）→ 十键恒在的计数 dict。形状残缺防御：候选/
    批次/编造表缺键按空表、max_tags 缺键按 0 处理，不炸。

    十键口径（候选行 = ProduceTrace.snapshot 形状）：
    - n_recall：候选总数（召回在册，含各结局；dir_asset/dir_online
      来源目录剔除属召回口径，本就不入册不计数）；
    - n_mentioned：applicability 非 None 的候选数（模型给了适用度的才算
      "提及"；unmentioned 候选 applicability/sf 双 None）；
    - n_kept/n_gate/n_unmountable/n_m_cap：outcome 六值里四类丢弃/保留
      分流的各自计数（trace.py 的六值枚举——scored 是 v5 臂 relevance
      腿出分后的瞬态中间态，终局由选择阶段覆盖回填、不进 snapshot，
      计数不受影响；unmentioned 不单设键，= n_recall − 其余四类）；
    - n_fabricated：编造/越组 id 条数（trace 内按出现次序累积、不去重，
      原样计数）；n_batches：批次数；parse_retries：批次里 parse_retried
      真值计数；max_tags：全局输出上限 M（策略原值）。
    """
    if not isinstance(trace, dict):
        return None
    candidates = trace.get("candidates") or []
    batches = trace.get("batches") or []
    return {
        "n_recall": len(candidates),
        "n_mentioned": sum(1 for c in candidates
                           if c.get("applicability") is not None),
        "n_kept": sum(1 for c in candidates if c.get("outcome") == "kept"),
        "n_gate": sum(1 for c in candidates if c.get("outcome") == "gate"),
        "n_unmountable": sum(1 for c in candidates
                             if c.get("outcome") == "unmountable"),
        "n_m_cap": sum(1 for c in candidates
                       if c.get("outcome") == "m_cap"),
        "n_fabricated": len(trace.get("fabricated") or []),
        "n_batches": len(batches),
        "parse_retries": sum(1 for b in batches if b.get("parse_retried")),
        "max_tags": int(trace.get("max_tags") or 0),
    }


def _lost_at(tag_id: str, outcome_by_tag: dict[str, str | None] | None,
             rank_of: dict[str, int], k: int) -> str | None:
    """漏检交叉：该 tag 死在漏斗/排序哪一环（misses 行的 lost_at 口径）。

    - 产出但名次 ≥ k → "kept_below_k"（管线无罪、排序不力——不依赖
      trace，名次自计分清单可算；报告重设计 2026-12-01 新档）；
    - 未产出：outcome_by_tag=None（trace 缺失：老 run/失败片）→ None
      「暂无」，不得与 unrecalled 混淆（没数据 ≠ 没召回）；
    - 未产出且不在 trace 候选 → "unrecalled"（召回就没捞到，含
      dir_asset/dir_online 召回口径剔除——本就不入册）；
    - 在候选 → outcome 原样透传（gate/unmountable/m_cap/unmentioned）；
    - outcome 为 "kept" 却未产出属数据不自洽（kept 必产出），防御性回
      None，不让脏数据伪装成合法环节。
    """
    rank = rank_of.get(tag_id)
    if rank is not None and rank >= k:
        return "kept_below_k"
    if outcome_by_tag is None:
        return None
    if tag_id not in outcome_by_tag:
        return "unrecalled"
    outcome = outcome_by_tag[tag_id]
    return None if outcome == "kept" else outcome


def _outcome_by_tag(trace: dict) -> dict[str, str | None]:
    """trace 候选行 → tag_id 键控结局表（Phase 3 多实例聚合口径）。

    同 tag_id 多实例（scene/character 池复合键行）时取「任一非 kept
    结局代表该标签」：全部 kept → "kept"（标签有产出——明细层证据在
    instances 表可查）；任一非 kept（gate/m_cap/unmountable 等）→ 取
    该非 kept 结局（漏检定位优先暴露丢失环节）。首遇非 kept 胜出，
    全 kept 回 "kept"。老快照行无 target 键 → 天然单行同构。
    """
    by_tag: dict[str, str | None] = {}
    for c in trace.get("candidates") or []:
        tag_id = c.get("tag_id")
        outcome = c.get("outcome")
        if tag_id is None:
            continue
        current = by_tag.get(tag_id)
        if current == "kept" and outcome != "kept":
            # kept 代表被非 kept 实例覆盖（丢失环节优先暴露）
            by_tag[tag_id] = outcome
        elif tag_id not in by_tag:
            by_tag[tag_id] = outcome
    return by_tag


# ---------------------------------------------------------------- 公共入口

def summarize_movies(rows: list[dict], library_ids: set[str], *,
                     theta1: float | None = None,
                     theta2: float | None = None, k: int | None = None,
                     n: int | None = None) -> dict:
    """逐片摘要（badcase 视图主表）：五指标 + 计数 + 排序。

    - 门参缺省 None → 模块常量（theta1=0.2 / theta2=0.8 / k=10 / n=3，
      与记录行同源；报告重设计 2026-12-01 起档位全局固定、无 run meta
      取格）；`thetas`/`ks`/`ns` 回传常量档（选择器选项源）；
    - 每片一行：五指标（p@θ1 / r@θ2 / p_n / r_n固k / ndcg三档，
      float | None，None=算不出）+ n_produced（原始产出条数含空间外）+
      n_relevant（gt∩库 ≥**theta2** 计数，与漏检分类同门；失败片也照
      数）+ funnel（漏斗计数 dict 或 None——funnel_counts 派生，恒写键，
      不参与排序）+ scene_scope（场景池口径 gt/highlight/all——闭环
      优化 2027-01 raw 行条件键，老 run/失败片无键 → None「暂无」，
      不参与排序）；
    - 排序：失败置顶 → p_at_k 非空升序 → null 垫底 → 同分按 tt 字典序
      （垫底键只看 p，θ2 不参与排序）。
    """
    theta1 = DEFAULT_THETA_P if theta1 is None else float(theta1)
    theta2 = DEFAULT_THETA_R if theta2 is None else float(theta2)
    k = DEFAULT_K_P if k is None else int(k)
    n = DEFAULT_N if n is None else int(n)
    gt_space = _gt_space(rows)
    out: list[dict] = []
    for row in rows:
        relevance = _relevance(row, library_ids)
        p, r, sp, p_n, r_n, ndcg = _movie_metrics(
            row, gt_space, relevance, theta1, theta2, k, n)
        out.append({
            "tt": row["tt"],
            "title": row.get("title"),
            "ok": row.get("ok"),
            "error": row.get("error"),
            "spearman": sp,
            "p_at_k": p,
            "r_at_k": r,
            "p_n_at_k": p_n,
            "r_n_at_k": r_n,
            "ndcg_at_k": ndcg,
            "elapsed_ms": row.get("elapsed_ms"),
            "n_produced": len(row.get("produced") or []),
            "n_relevant": sum(1 for s in relevance.values() if s >= theta2),
            "funnel": funnel_counts(row.get("trace")),
            "scene_scope": row.get("scene_scope"),
        })
    out.sort(key=lambda r: (r["ok"] is True, r["p_at_k"] is None,
                            r["p_at_k"] if r["p_at_k"] is not None else 0.0,
                            r["tt"]))
    return {"theta1": theta1, "theta2": theta2, "k": k, "n": n,
            "thetas": list(DEFAULT_THETAS), "ks": list(DEFAULT_KS),
            "ns": list(DEFAULT_NS), "rows": out}


def breakdown_movie(rows: list[dict], tt: str, library_ids: set[str],
                    library_names: dict[str, str], *,
                    theta1: float | None = None,
                    theta2: float | None = None, k: int | None = None,
                    n: int | None = None) -> dict | None:
    """单片明细：计分清单（双 hit 门）+ 空间外 + misses（双门一表）三表。

    - 门参同 summarize（缺省 → 常量）；**门参只决定分类，明细行内
      GT 原分可见，别的门槛肉眼可判**；
    - `produced`：计分条目（GT 空间 = 各行 gt 键并集；防御性 (-sf, tag_id)
      排），每条附 `gt_score`（该片 gt 原分，不在该片 gt → None）与双
      hit 门：`hit_theta1`（gt_score 非 None 且 ≥ theta1，P@K(θ1) 命中）、
      `hit_n`（∈名次窗 top-n·k，P@K(N) 命中）；
    - `out_of_space`：produced 中不在 GT 空间的条目（不计分只列名，
      与门参无关）；
    - `misses`：**漏检 = 相关 ∧ 不在系统 top-K**（报告重设计语义变更，
      原=相关未产出）：θ2 门（gt∩库 ≥theta2）与 N 门（∈名次窗）一表
      双标记（`miss_theta2` / `miss_n`，任一命中即入表），按 (-gt_score,
      tag_id) 排，tag_name 从 library_names 回填（缺 → None）；每行附
      `lost_at` 丢失环节（与 trace 交叉派生，见 _lost_at：kept_below_k /
      unrecalled / outcome 透传 / trace 缺失或不自洽 → None，恒写键）；
    - `trace`：管线追踪透出（raw 行 "trace" 键）——成功片且 trace 为
      dict 才组装 {counts, candidates, batches, fabricated, max_tags}
      （counts=funnel_counts 同数；候选行原样透传，服务端序=召回序），
      老 run/失败片 → None（键恒在）；
    - 失败片三表全空、error 原样、trace=None；未知 tt → None。
    """
    row = next((r for r in rows if r.get("tt") == tt), None)
    if row is None:
        return None
    theta1 = DEFAULT_THETA_P if theta1 is None else float(theta1)
    theta2 = DEFAULT_THETA_R if theta2 is None else float(theta2)
    k = DEFAULT_K_P if k is None else int(k)
    n = DEFAULT_N if n is None else int(n)
    trace = row.get("trace")
    if not isinstance(trace, dict):
        trace = None
    outcome_by_tag = (None if trace is None else
                      _outcome_by_tag(trace))
    detail = {
        "tt": row["tt"],
        "title": row.get("title"),
        "ok": row.get("ok"),
        "error": row.get("error"),
        "elapsed_ms": row.get("elapsed_ms"),
        "theta1": theta1,
        "theta2": theta2,
        "k": k,
        "n": n,
        "produced": [],
        "out_of_space": [],
        "misses": [],
        "trace": None,
    }
    if not row.get("ok"):
        return detail  # 失败片：三表全空、error 原样、trace=None
    gt = row.get("gt") or {}
    gt_space = _gt_space(rows)
    relevance = _relevance(row, library_ids)
    scoring = _scoring(row, gt_space)
    ranked = tuple(e["tag_id"] for e in scoring)
    rank_of = {tag: index for index, tag in enumerate(ranked)}
    top_k = set(ranked[:k])
    window = gt_top_ids(relevance, n * k)
    theta2_set = {t for t, s in relevance.items() if s >= theta2}
    for entry in scoring:
        gt_score = gt.get(entry["tag_id"])
        detail["produced"].append({
            "tag_id": entry["tag_id"],
            "tag_name": entry.get("tag_name"),
            "sf": entry.get("sf"),
            "confidence": entry.get("confidence"),
            "evidence_count": entry.get("evidence_count"),
            "gt_score": gt_score,
            "hit_theta1": gt_score is not None and gt_score >= theta1,
            "hit_n": entry["tag_id"] in window,
            # Phase 3 实例维度（明细层保留全实例的代表行 + 旧字段兼容）：
            # 代表制下该行是最高 sf 实例；多实例明细见 instances
            "target_type": entry.get("target_type", "content"),
            "target_id": entry.get("target_id", ""),
            "evidence": list(entry.get("evidence") or []),
        })
    out_of_space = [{"tag_id": e["tag_id"], "tag_name": e.get("tag_name"),
                     "sf": e.get("sf")}
                    for e in (row.get("produced") or [])
                    if e.get("tag_id") not in gt_space]
    out_of_space.sort(key=lambda e: (-float(e.get("sf", 0.0)), e["tag_id"]))
    # Phase 3 明细层：同标签全实例清单（含空间内/外——明细不去重，拍
    # 板 6 的另一面：明细保留全实例，计分才用代表制）
    all_instances = sorted(
        (row.get("produced") or []),
        key=lambda e: (-float(e.get("sf", 0.0)), e.get("tag_id", "")))
    detail["instances"] = [
        {"tag_id": e.get("tag_id"), "tag_name": e.get("tag_name"),
         "sf": e.get("sf"),
         "target_type": e.get("target_type", "content"),
         "target_id": e.get("target_id", ""),
         "evidence": list(e.get("evidence") or []),
         "in_gt_space": e.get("tag_id") in gt_space}
        for e in all_instances]
    detail["out_of_space"] = out_of_space
    miss_sources = (theta2_set | window) - top_k
    misses = sorted(
        ({"tag_id": t, "gt_score": relevance[t],
          "miss_theta2": t in theta2_set, "miss_n": t in window}
         for t in miss_sources),
        key=lambda m: (-m["gt_score"], m["tag_id"]))
    detail["misses"] = [
        {"tag_id": m["tag_id"],
         "tag_name": library_names.get(m["tag_id"]),
         "gt_score": m["gt_score"],
         "miss_theta2": m["miss_theta2"],
         "miss_n": m["miss_n"],
         "lost_at": _lost_at(m["tag_id"], outcome_by_tag, rank_of, k)}
        for m in misses]
    if trace is not None:
        counts = funnel_counts(trace)  # trace 为 dict 时必非 None
        detail["trace"] = {"counts": counts,
                           "candidates": list(trace.get("candidates") or []),
                           "batches": list(trace.get("batches") or []),
                           "fabricated": list(trace.get("fabricated") or []),
                           "max_tags": counts["max_tags"],
                           # 四阶段 token 用量（旧 run trace 无此键 → {}）
                           "stage_usage": {
                               stage: dict(total)
                               for stage, total in
                               (trace.get("stage_usage") or {}).items()},
                           # 四阶段调用耗时（旧 run trace 无此键 → {}）
                           "stage_timing": {
                               stage: dict(total)
                               for stage, total in
                               (trace.get("stage_timing") or {}).items()}}
    return detail
