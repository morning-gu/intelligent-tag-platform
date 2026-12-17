"""eval/movie_breakdown 的单测：单片 badcase 五指标与双门明细的口径钉死。

夹具为手造 raw_results.json 行 dict；门参缺省走常量（theta1=0.2 /
theta2=0.8 / k=10 / n=3，与记录行同源——报告重设计 2026-12-01 起档位
全局固定，无 run meta 取格）。这里钉死几件容易写错的事：

1. **None≠0**——θ-空 / 无交集 / 失败片的 p/r/spearman/ndcg 是 None（算
   不出），不是 0（得 0 分）；计分清单空的 ok 片 p_n/r_n 记 0.0（真实
   零产出，非缺数据）；
2. **对账**——单片五指标与闭环网格/节用同一原语、同一样本构造，均值
   精确相等（θ-空/无交集/失败片两侧同被排除）；
3. **防御性**——produced 输入序不影响指标与明细；空间外条目不占 P@K
   的坑、不进计分清单；
4. **双门明细**——produced 双 hit 门（hit_theta1=gt≥θ1、hit_n=∈窗）、
   misses 一表双标记（漏检=相关 ∧ ∉top-K）、lost_at 的 kept_below_k
   档（产出但名次 ≥k，不依赖 trace）。
"""

from __future__ import annotations

import pytest

from tagplatform.services.eval.closed_ranking import ClosedSample, evaluate_closed
from tagplatform.services.eval.movie_breakdown import (
    breakdown_movie,
    funnel_counts,
    summarize_movies,
)


# ---------------------------------------------------------------- 夹具

def _row(tt, gt, produced, *, ok=True, error=None, title=None, elapsed_ms=100):
    """手造一条 raw_results.json 行（形状见 brief Interfaces）。"""
    return {"tt": tt, "title": title if title is not None else f"片名 {tt}",
            "ok": ok, "error": error, "produced": produced,
            "gt": dict(gt), "elapsed_ms": elapsed_ms}


def _prod(tag_id, sf, *, tag_name=None, confidence=0.9, evidence_count=1):
    """手造一条 produced 条目。"""
    return {"tag_id": tag_id, "tag_name": tag_name or tag_id, "sf": sf,
            "confidence": confidence, "evidence_count": evidence_count}


# ---------------------------------------------------------------- 五指标 / 双门分类

def test_five_metrics_and_dual_gates():
    gt = {"gA": 0.81, "gB": 0.77, "gC": 0.61, "gD": 0.1}
    row = _row("m1", gt, [_prod("gC", 0.95), _prod("gD", 0.90),
                          _prod("out1", 0.50)])
    library_ids = set(gt) | {"out1"}

    summary = summarize_movies([row], library_ids)
    assert (summary["theta1"], summary["theta2"], summary["k"],
            summary["n"]) == (0.2, 0.8, 10, 3)
    assert summary["thetas"] == [0.2, 0.5, 0.8]
    assert summary["ks"] == [10, 15, 20]
    assert summary["ns"] == [1, 2, 3]
    srow = summary["rows"][0]
    assert {"p_at_k", "r_at_k", "p_n_at_k", "r_n_at_k",
            "ndcg_at_k"} <= set(srow)
    # 手算（θ1=0.2/θ2=0.8/k=10/n=3）：top-10 计分 2 条，命中 gC → p=1/10；
    # θ2 相关集 {gA}，未产出 → r=0/1=0.0；窗 top-30=全 gt → hits=2、
    # p_n=2/10（固定分母，2026-12-02 口径统一）、r_n=2/4（实际窗大小）
    assert srow["p_at_k"] == pytest.approx(0.1)
    assert srow["r_at_k"] == pytest.approx(0.0)
    assert srow["p_n_at_k"] == pytest.approx(0.2)
    assert srow["r_n_at_k"] == pytest.approx(0.5)
    # 手算：keys=[gA,gB,gC,gD]，xs=[0,0,0.95,0.9] 秩 [1.5,1.5,4,3]，
    # ys 秩 [4,3,2,1] → -3.5/√22.5 ≈ -0.7379
    assert srow["spearman"] == pytest.approx(-0.7379, abs=1e-3)
    assert (srow["n_produced"], srow["n_relevant"]) == (3, 1)

    detail = breakdown_movie([row], "m1", library_ids, {})
    assert (detail["theta1"], detail["theta2"], detail["k"],
            detail["n"]) == (0.2, 0.8, 10, 3)
    produced = detail["produced"]
    assert [p["tag_id"] for p in produced] == ["gC", "gD"]
    # 双 hit 门：gC gt 0.61 ≥θ1 且 ∈窗 → 双 True；gD gt 0.1 <θ1 但 ∈窗
    assert produced[0]["hit_theta1"] is True
    assert produced[0]["hit_n"] is True
    assert produced[0]["gt_score"] == 0.61
    assert produced[1]["hit_theta1"] is False
    assert produced[1]["hit_n"] is True  # 窗含全部 gt（n·k=30 ≥ 4）
    assert produced[1]["gt_score"] == 0.1  # 原样透传
    assert [o["tag_id"] for o in detail["out_of_space"]] == ["out1"]
    assert detail["out_of_space"][0]["sf"] == 0.50
    # misses（θ2 门 {gA} ∪ 窗 全 gt − top-K {gC,gD}）按 gt 分降序；
    # 双标记：gA 两门都命中、gB 仅 N 门
    assert [(m["tag_id"], m["gt_score"], m["miss_theta2"], m["miss_n"])
            for m in detail["misses"]] == [
        ("gA", 0.81, True, True), ("gB", 0.77, False, True)]


# ---------------------------------------------------------------- 空集语义区分

def test_empty_theta2_set_vs_empty_scoring_list():
    # 片 A：gt={t0:0.5}、produced=[t0] → θ2=0.8 集空 → r_at_k=None
    # （None≠0）；窗(top-30)={t0} → p_n=1/10（固定分母）、r_n=1/1（实际窗
    # 大小）照算
    rows_a = [_row("A", {"t0": 0.5}, [_prod("t0", 0.9)])]
    row = summarize_movies(rows_a, {"t0"})["rows"][0]
    assert row["r_at_k"] is None
    assert row["p_n_at_k"] == pytest.approx(0.1)
    assert row["r_n_at_k"] == pytest.approx(1.0)
    # 片 B：ok=True、produced=[]、gt={t0:0.5} → 计分清单空 → 零产出非
    # 缺数据：p_n=r_n=0.0（p_at_k 走原语 0/10=0.0）
    rows_b = [_row("B", {"t0": 0.5}, [])]
    row_b = summarize_movies(rows_b, {"t0"})["rows"][0]
    assert row_b["p_at_k"] == pytest.approx(0.0)
    assert row_b["p_n_at_k"] == 0.0 and row_b["r_n_at_k"] == 0.0
    assert row_b["r_at_k"] is None  # θ2 集空


def test_ndcg_graded_none_when_all_grades_zero():
    # 全部 gt < θ1=0.2 → (0.2,0.8) 分级全 0 → IDCG≤0 → None（None≠0）
    row = _row("m1", {"a": 0.15, "b": 0.1}, [_prod("a", 0.9)])
    srow = summarize_movies([row], {"a", "b"})["rows"][0]
    assert srow["ndcg_at_k"] is None
    # 有 ≥0.2 的分 → 照算（≥θ1 记 1 分；θ1 边界 0.2 本身也记 1）
    row2 = _row("m2", {"a": 0.3, "b": 0.2}, [_prod("a", 0.9)])
    srow2 = summarize_movies([row2], {"a", "b"})["rows"][0]
    assert srow2["ndcg_at_k"] is not None


# ---------------------------------------------------------------- 漏检语义 + kept_below_k

def test_miss_semantics_below_k_and_lost_at():
    # 漏检 = 相关 ∧ ∉top-K（含产出但排在 K 外）；k=1、θ2=0.8、n=1
    # gt={t0:0.9,t1:0.85,t2:0.3,t3:0.82}；produced 按 sf 序 t1 在前 →
    # top-1={t1}
    gt = {"t0": 0.9, "t1": 0.85, "t2": 0.3, "t3": 0.82}
    row = _row("m1", gt, [_prod("t1", 0.9), _prod("t0", 0.8)])
    library_ids = set(gt)

    detail = breakdown_movie([row], "m1", library_ids, {},
                             theta1=0.2, theta2=0.8, k=1, n=1)
    # 窗(top-1)={t0}；θ2 集={t0,t1,t3}；misses = ({t0,t1,t3} ∪ {t0}) −
    # top-1{t1} = {t0, t3}，按 -gt 排
    assert [(m["tag_id"], m["miss_theta2"], m["miss_n"], m["lost_at"])
            for m in detail["misses"]] == [
        ("t0", True, True, "kept_below_k"),   # 产出但名次 2 ≥ k=1
        ("t3", True, False, None)]            # 未产出且无 trace → 暂无
    # t1 ∈top-1 不入表；t2 两门都不命中不入表
    # 分级 nDCG@1（0.2/0.8）：top-1=t1 分级 2；理想 top-1 分级 2 → 1.0
    srow = summarize_movies([row], library_ids,
                            theta1=0.2, theta2=0.8, k=1, n=1)["rows"][0]
    assert srow["ndcg_at_k"] == pytest.approx(1.0)


# ---------------------------------------------------------------- 空间外不占坑

def test_out_of_space_excluded_from_metrics_but_listed():
    gt = {f"s{i}": 0.9 for i in range(1, 11)}  # s1..s10 全部 ≥θ
    produced = ([_prod("zzz_out", 100)]
                + [_prod(f"s{i}", 20 - i) for i in range(1, 11)])
    row = _row("m1", gt, produced)
    library_ids = set(gt) | {"zzz_out"}

    detail = breakdown_movie([row], "m1", library_ids, {})
    # 空间外条目 sf 最高排第一，但不进计分清单
    assert [p["tag_id"] for p in detail["produced"]] == [
        f"s{i}" for i in range(1, 11)]
    assert detail["out_of_space"] == [
        {"tag_id": "zzz_out", "tag_name": "zzz_out", "sf": 100}]
    assert detail["misses"] == []

    summary = summarize_movies([row], library_ids)
    # 空间外不占坑：top-10 恰好 10 条相关计分条 → P=1.0（若占坑则 0.9）
    assert summary["rows"][0]["p_at_k"] == pytest.approx(1.0)
    assert summary["rows"][0]["r_at_k"] == pytest.approx(1.0)
    assert summary["rows"][0]["n_produced"] == 11
    assert summary["rows"][0]["n_relevant"] == 10


# ---------------------------------------------------------------- θ-空：P/R 为 None、Spearman 保留

def test_theta_empty_relevant_nulls_pr_keeps_spearman():
    cold = _row("m-cold", {"low1": 0.15, "low2": 0.05}, [_prod("low1", 0.9)])
    hot = _row("m-hot", {"h1": 0.9, "h2": 0.8},
               [_prod("h1", 0.95), _prod("h2", 0.90)])
    library_ids = {"low1", "low2", "h1", "h2"}

    summary = summarize_movies([cold, hot], library_ids)
    by_tt = {r["tt"]: r for r in summary["rows"]}
    assert by_tt["m-cold"]["p_at_k"] is None  # gt∩库非空但全 <θ1 → None≠0
    assert by_tt["m-cold"]["r_at_k"] is None
    # 手算：两点 xs=[0.9,0]、ys=[0.15,0.05] 完全同向 → 1.0
    assert by_tt["m-cold"]["spearman"] == 1.0
    assert by_tt["m-cold"]["n_relevant"] == 0
    # 排序：p=None 垫底，位于非空 P 行之后
    assert [r["tt"] for r in summary["rows"]] == ["m-hot", "m-cold"]


# ---------------------------------------------------------------- 无交集 / 失败片

def test_no_intersection_and_failed_rows_null():
    empty = _row("m-empty", {}, [_prod("x1", 0.9)])
    failed = _row("m-fail", {"f1": 0.9}, [], ok=False, error="boom")
    library_ids = {"f1"}

    summary = summarize_movies([empty, failed], library_ids)
    by_tt = {r["tt"]: r for r in summary["rows"]}
    for key in ("spearman", "p_at_k", "r_at_k", "p_n_at_k", "r_n_at_k",
                "ndcg_at_k"):
        assert by_tt["m-empty"][key] is None  # gt 空 → 全 None
        assert by_tt["m-fail"][key] is None  # 失败 → 全 None
    assert by_tt["m-empty"]["n_relevant"] == 0
    assert by_tt["m-fail"]["n_relevant"] == 1  # gt∩库 ≥θ2 仍计数（失败也不例外）
    assert by_tt["m-fail"]["error"] == "boom"

    detail = breakdown_movie([empty, failed], "m-fail", library_ids, {})
    assert detail["ok"] is False
    assert detail["error"] == "boom"  # error 原样透传
    assert detail["produced"] == []  # 失败片三表全空
    assert detail["out_of_space"] == []
    assert detail["misses"] == []


# ---------------------------------------------------------------- 摘要排序

def test_summary_sort_failed_first_p_asc_nulls_last():
    fail = _row("z9", {}, [], ok=False, error="e")
    b2 = _row("a2", {"r3": 0.9, "r4": 0.8},
              [_prod("r3", 0.9), _prod("r4", 0.8)])
    m1 = _row("m1", {"r1": 0.9, "r2": 0.8},
              [_prod("r1", 0.9), _prod("r2", 0.8)])
    n1 = _row("s3", {"c1": 0.15}, [_prod("c1", 0.9)])
    library_ids = {"r1", "r2", "r3", "r4", "c1"}

    summary = summarize_movies([fail, b2, m1, n1], library_ids)
    rows = summary["rows"]
    assert [r["tt"] for r in rows] == ["z9", "a2", "m1", "s3"]
    assert rows[0]["ok"] is False  # 失败置顶
    assert rows[1]["p_at_k"] == pytest.approx(0.2)
    assert rows[2]["p_at_k"] == pytest.approx(0.2)  # 同 p → tt 字典序 a2 < m1
    assert rows[3]["p_at_k"] is None  # null 垫底


# ---------------------------------------------------------------- 防御性重排

def test_produced_order_defensive_resort():
    gt = {"p1": 0.9, "p2": 0.8, "p3": 0.7, "p4": 0.1}
    ordered = [_prod("p1", 0.95), _prod("p2", 0.90), _prod("p3", 0.85),
               _prod("p4", 0.80)]
    row_a = _row("m1", gt, ordered)
    row_b = _row("m1", gt, list(reversed(ordered)))  # 逆序传入
    library_ids = set(gt)

    d1 = breakdown_movie([row_a], "m1", library_ids, {})
    d2 = breakdown_movie([row_b], "m1", library_ids, {})
    assert [p["tag_id"] for p in d1["produced"]] == ["p1", "p2", "p3", "p4"]
    assert d1 == d2  # 明细与输入序无关
    s1 = summarize_movies([row_a], library_ids)["rows"][0]
    s2 = summarize_movies([row_b], library_ids)["rows"][0]
    assert s1 == s2  # 指标与输入序无关


# ---------------------------------------------------------------- misses 的名称回填

def test_misses_name_join_missing_none():
    row = _row("m1", {"m1": 0.9, "m2": 0.8}, [])
    detail = breakdown_movie([row], "m1", {"m1", "m2"},
                             {"m1": "Tag One"})
    assert [(m["tag_id"], m["tag_name"], m["gt_score"])
            for m in detail["misses"]] == [
        ("m1", "Tag One", 0.9), ("m2", None, 0.8)]  # 缺名 → None


# ---------------------------------------------------------------- 与网格/节对账

def test_reconciliation_with_grid():
    rows = [
        _row("mA", {"a1": 0.9, "a2": 0.7, "a3": 0.1},
             [_prod("a1", 0.95), _prod("a3", 0.90)]),
        _row("mB", {"b1": 0.9, "b2": 0.8}, [_prod("b1", 0.90), _prod("b2", 0.85)]),
        _row("mC", {"c1": 0.15}, [_prod("c1", 0.90)]),  # θ-空：0.15 < 0.2
        _row("mD", {}, []),  # 无交集
        _row("mE", {"e1": 0.9}, [], ok=False, error="x"),  # 失败片
    ]
    # library_ids ⊇ 全部 gt / produced 标签 → relevance = gt 全表、无空间外
    all_tags = set()
    for r in rows:
        all_tags |= set(r["gt"])
        all_tags |= {p["tag_id"] for p in r["produced"]}
    library_ids = all_tags

    summary = summarize_movies(rows, library_ids)
    by_tt = {r["tt"]: r for r in summary["rows"]}
    assert by_tt["mA"]["p_at_k"] == pytest.approx(0.1)  # 命中 a1 / k=10
    assert by_tt["mB"]["p_at_k"] == pytest.approx(0.2)
    assert by_tt["mC"]["p_at_k"] is None  # 单片侧 θ1-空 → null
    assert by_tt["mD"]["p_at_k"] is None
    assert by_tt["mE"]["p_at_k"] is None

    # 网格侧同法构样本（assemble_report 口径：失败片跳过；relevance = gt∩库）
    def _sample(r, ranked, system_scores):
        return ClosedSample(
            ranked=ranked,
            relevance={t: s for t, s in r["gt"].items() if t in library_ids},
            system_scores=system_scores, label=r["tt"])

    samples = [
        _sample(rows[0], ("a1", "a3"), {"a1": 0.95, "a3": 0.90}),
        _sample(rows[1], ("b1", "b2"), {"b1": 0.90, "b2": 0.85}),
        _sample(rows[2], ("c1",), {"c1": 0.90}),
        _sample(rows[3], (), {}),
    ]
    report = evaluate_closed(samples, thetas=(0.2,), ks=(10,), ns=(3,),
                             pairs=((0.2, 0.8),))
    gp = next(g for g in report.grid if g.theta == 0.2 and g.k == 10)
    assert gp.n_valid == 2  # 网格侧：θ0.2-空片被 valid_theta 预滤
    assert report.n_invalid == 1  # 无交集片计 invalid

    # 双路过算：非空 p 均值（按原始行序求和，与网格同序）精确相等
    pvals = [by_tt[r["tt"]]["p_at_k"] for r in rows
             if r["ok"] and by_tt[r["tt"]]["p_at_k"] is not None]
    assert pvals == [0.1, 0.2]
    assert sum(pvals) / len(pvals) == gp.precision

    # N 系对账：单片 p_n/r_n 与 n_grid (k=10, n=3) 格逐值相等
    # （口径统一 2026-12-02：P=hits/K、R=hits/实际窗大小；mA/mB/mC 的窗
    # =各自全 gt（≤3 标签 < n·k=30）——mC relevance 非空照入 usable）
    ng = report.n_grid[0]
    assert (ng.k, ng.n) == (10, 3)
    for r in rows[:3]:
        srow = by_tt[r["tt"]]
        expected_hits = sum(1 for p in r["produced"] if p["tag_id"] in r["gt"])
        assert srow["p_n_at_k"] == pytest.approx(expected_hits / 10)
        assert srow["r_n_at_k"] == pytest.approx(expected_hits / len(r["gt"]))
    assert ng.hits == 5  # mA 2 + mB 2 + mC 1
    assert ng.p == pytest.approx((0.2 + 0.2 + 0.1) / 3)  # hits/k=10 均值
    assert ng.r == pytest.approx((2 / 3 + 1.0 + 1.0) / 3)  # hits/实际窗大小  # hits/k 均值

    # 分级 nDCG 对账：单片 ndcg_at_k 与 ndcg_graded (0.2,0.8)@10 逐值相等
    # （mC 全零增益 → 两侧同 None 剔除）
    graded = report.ndcg_graded[0]
    assert graded.n_valid == 2
    ndvals = [by_tt[r["tt"]]["ndcg_at_k"] for r in rows[:3]
              if by_tt[r["tt"]]["ndcg_at_k"] is not None]
    assert len(ndvals) == 2
    assert sum(ndvals) / len(ndvals) == graded.ndcg


# ---------------------------------------------------------------- 门参可拆（theta1/theta2）

def test_split_theta_classification_follows_theta2():
    """theta1 只管 p_at_k/hit_theta1；theta2 管 r_at_k/n_relevant/miss_theta2。"""
    gt = {"lo": 0.25, "hi": 0.9}  # lo ∈ [0.2,0.4)、hi ≥ 0.8
    row = _row("m1", gt, [_prod("lo", 0.9)])
    library_ids = set(gt)

    summary = summarize_movies([row], library_ids, theta1=0.2, theta2=0.8)
    srow = summary["rows"][0]
    assert (summary["theta1"], summary["theta2"]) == (0.2, 0.8)
    assert srow["p_at_k"] == pytest.approx(0.1)  # θ1=0.2：lo 算 hit → 1/10
    assert srow["r_at_k"] == pytest.approx(0.0)  # θ2=0.8：分母只有 hi，未产出
    assert srow["n_relevant"] == 1  # 只数 ≥0.8

    detail = breakdown_movie([row], "m1", library_ids, {},
                             theta1=0.2, theta2=0.8)
    assert detail["theta1"] == 0.2 and detail["theta2"] == 0.8
    # 双 hit：lo gt 0.25 ≥θ1 → hit_theta1 True；lo ∈窗 → hit_n True
    assert [(p["tag_id"], p["gt_score"], p["hit_theta1"], p["hit_n"])
            for p in detail["produced"]] == [("lo", 0.25, True, True)]
    # 漏检：θ2 门 {hi} ∪ 窗 {lo,hi} − top-K {lo} = {hi}（双标记全真）
    assert [(m["tag_id"], m["miss_theta2"], m["miss_n"])
            for m in detail["misses"]] == [("hi", True, True)]

    # 对照：θ2 放到 0.2 → n_relevant 翻倍、misses 仍只有 hi
    detail02 = breakdown_movie([row], "m1", library_ids, {},
                               theta1=0.2, theta2=0.2)
    assert detail02["produced"][0]["hit_theta1"] is True
    assert [m["tag_id"] for m in detail02["misses"]] == ["hi"]


def test_reconciliation_split_theta():
    """拆门对账：非空 p 均值 == 网格 (θ1, k) 格 precision、非空 r 均值 ==
    (θ2, k) 格 recall——null 排除集各对各 θ 的 valid_theta。"""
    rows = [
        _row("mA", {"a1": 0.25, "a2": 0.9},
             [_prod("a1", 0.95), _prod("a2", 0.90)]),
        _row("mB", {"b1": 0.3, "b2": 0.85}, [_prod("b1", 0.90)]),
        _row("mC", {"c1": 0.3}, [_prod("c1", 0.90)]),  # 只在 0.2 门非空
        _row("mD", {}, []),  # 无交集
        _row("mE", {"e1": 0.9}, [], ok=False, error="x"),  # 失败片
    ]
    all_tags = set()
    for r in rows:
        all_tags |= set(r["gt"])
        all_tags |= {p["tag_id"] for p in r["produced"]}
    library_ids = all_tags

    summary = summarize_movies(rows, library_ids, theta1=0.2, theta2=0.8)
    by_tt = {r["tt"]: r for r in summary["rows"]}
    # 手算：p@0.2 → mA 2/10、mB 1/10、mC 1/10、mD/mE null
    assert [by_tt[r["tt"]]["p_at_k"] for r in rows[:3]] == [
        pytest.approx(0.2), pytest.approx(0.1), pytest.approx(0.1)]
    # r@0.8 → mA 1.0（a2 命中）、mB 0.0（b2 漏）、mC null（θ-空）、mD/mE null
    assert by_tt["mA"]["r_at_k"] == pytest.approx(1.0)
    assert by_tt["mB"]["r_at_k"] == pytest.approx(0.0)
    assert by_tt["mC"]["r_at_k"] is None

    samples = []
    for r in rows:
        if not r["ok"]:
            continue
        ranked = tuple(p["tag_id"] for p in r["produced"])
        scores = {p["tag_id"]: p["sf"] for p in r["produced"]}
        samples.append(ClosedSample(
            ranked=ranked, relevance=r["gt"], system_scores=scores,
            label=r["tt"]))
    report = evaluate_closed(samples, thetas=(0.2, 0.8), ks=(10,))
    g_p = next(g for g in report.grid if g.theta == 0.2 and g.k == 10)
    g_r = next(g for g in report.grid if g.theta == 0.8 and g.k == 10)
    pvals = [by_tt[r["tt"]]["p_at_k"] for r in rows
             if r["ok"] and by_tt[r["tt"]]["p_at_k"] is not None]
    rvals = [by_tt[r["tt"]]["r_at_k"] for r in rows
             if r["ok"] and by_tt[r["tt"]]["r_at_k"] is not None]
    assert g_p.n_valid == 3 and g_r.n_valid == 2  # 各 θ 各的 valid 集
    assert sum(pvals) / len(pvals) == g_p.precision
    assert sum(rvals) / len(rvals) == g_r.recall


def test_split_theta_null_rules_independent():
    """θ1 门非空、θ2 门空 → p 非 null、r null、spearman 照算；排序垫底只看 p。"""
    m1 = _row("m1", {"x1": 0.3, "x2": 0.5}, [_prod("x1", 0.9)])
    n1 = _row("null-p", {"y1": 0.1}, [_prod("y1", 0.9)])  # 0.1 连 0.2 门都空
    library_ids = {"x1", "x2", "y1"}

    summary = summarize_movies([m1, n1], library_ids, theta1=0.2, theta2=0.8)
    by_tt = {r["tt"]: r for r in summary["rows"]}
    assert by_tt["m1"]["p_at_k"] == pytest.approx(0.1)  # x1 命中 1/10
    assert by_tt["m1"]["r_at_k"] is None  # 全 <0.8 → θ2 空独立判
    # 手算：xs=[0.9,0]、ys=[0.3,0.5] → 秩反序 → -1.0
    assert by_tt["m1"]["spearman"] == pytest.approx(-1.0)
    assert by_tt["m1"]["n_relevant"] == 0
    assert by_tt["null-p"]["p_at_k"] is None
    # 垫底键只看 p：p 非空的 m1 排在 p null 的 null-p 之前
    assert [r["tt"] for r in summary["rows"]] == ["m1", "null-p"]


# ---------------------------------------------------------------- 管线追踪读侧（funnel trace）

def _cand(tag_id, outcome, *, applicability=None, sf=None, batch=0,
          recall=0.9, dir_id="d1"):
    """手造一条 trace 候选行（ProduceTrace.snapshot 形状，outcome 五值枚举）。"""
    return {"tag_id": tag_id, "tag_name": tag_id, "dir_id": dir_id,
            "recall": recall, "batch": batch, "outcome": outcome,
            "applicability": applicability, "sf": sf}


def _trace(candidates, *, batches=None, fabricated=None, max_tags=10):
    """手造一份 trace snapshot dict（Task 2 raw 行 "trace" 键落盘形状）。"""
    return {"max_tags": max_tags, "candidates": list(candidates),
            "batches": list(batches or []),
            "fabricated": list(fabricated or [])}


def test_funnel_counts_channels():
    """十键逐通道对账：各 outcome 手工计数；trace=None → None（暂无≠0）；
    形状残缺（空 dict）→ 不炸、十键全 0。"""
    trace = _trace(
        [_cand("k1", "kept", applicability=5, sf=0.9),
         _cand("k2", "kept", applicability=4, sf=0.8, batch=1),
         _cand("g1", "gate", applicability=2),
         _cand("u1", "unmountable", applicability=5, sf=0.7, batch=1),
         _cand("c1", "m_cap", applicability=4, sf=0.6),
         _cand("n1", "unmentioned")],  # 未提及：applicability/sf 双 None
        batches=[{"dir_id": "d1", "batch": 0, "n": 3, "parse_retried": False},
                 {"dir_id": "d1", "batch": 1, "n": 2, "parse_retried": True},
                 {"dir_id": "d2", "batch": 0, "n": 1, "parse_retried": True}],
        fabricated=["fab1", "fab2"], max_tags=8)
    assert funnel_counts(trace) == {
        "n_recall": 6, "n_mentioned": 5,  # 提及 = applicability 非 None（n1 除外）
        "n_kept": 2, "n_gate": 1, "n_unmountable": 1, "n_m_cap": 1,
        "n_fabricated": 2, "n_batches": 3, "parse_retries": 2, "max_tags": 8}
    assert funnel_counts(None) is None  # 老 run：暂无（None≠0）
    assert funnel_counts({}) == {k: 0 for k in funnel_counts(trace)}


def test_summarize_rows_carry_funnel():
    """summary 行恒写 funnel 键：有 trace → 计数 dict；老行/失败片 → None；
    既有排序键不动（失败置顶 → p 升序同分 tt 序）。"""
    traced = _row("m1", {"r1": 0.9, "r2": 0.8}, [_prod("r1", 0.9)])
    traced["trace"] = _trace(
        [_cand("r1", "kept", applicability=5, sf=0.9),
         _cand("r2", "gate", applicability=2),
         _cand("x9", "unmentioned")],
        fabricated=["fab"], max_tags=5)
    old = _row("m2", {"o1": 0.9}, [_prod("o1", 0.9)])  # 老 run：无 trace 键
    fail = _row("z9", {"f1": 0.9}, [], ok=False, error="e")
    library_ids = {"r1", "r2", "o1", "f1"}

    summary = summarize_movies([old, traced, fail], library_ids)
    rows = summary["rows"]
    assert [r["tt"] for r in rows] == ["z9", "m1", "m2"]  # 排序不受新键影响
    assert all("funnel" in r for r in rows)  # 恒写键
    assert rows[0]["funnel"] is None  # 失败片无 trace → None
    assert rows[1]["funnel"] == funnel_counts(traced["trace"])
    assert rows[1]["funnel"]["n_kept"] == 1
    assert rows[2]["funnel"] is None  # 老 run → None


def test_breakdown_trace_passthrough_and_lost_at():
    """lost_at 四象限：不在候选 → unrecalled；在 → outcome 透传（gate/
    unmentioned）；kept 却未产出属不自洽 → 防御 None；老 run（无 trace）→
    None。detail trace 组装：counts 与 funnel_counts 同数、候选行原样透传。"""
    gt = {"gA": 0.81, "gB": 0.77, "gU": 0.75, "gK": 0.7, "gC": 0.61}
    row = _row("m1", gt, [_prod("gC", 0.95)])
    row["trace"] = _trace(
        [_cand("gA", "gate", applicability=2),
         _cand("gB", "unmentioned"),
         _cand("gC", "kept", applicability=5, sf=0.95),
         _cand("gK", "kept", applicability=4, sf=0.9)])  # kept 却未产出：不自洽
    library_ids = set(gt)

    detail = breakdown_movie([row], "m1", library_ids, {"gA": "Tag A"})
    assert detail["trace"]["counts"] == funnel_counts(row["trace"])
    assert detail["trace"]["candidates"] == row["trace"]["candidates"]  # 原样透传
    assert detail["trace"]["batches"] == []
    assert detail["trace"]["fabricated"] == []
    assert detail["trace"]["max_tags"] == 10
    lost = {m["tag_id"]: m["lost_at"] for m in detail["misses"]}
    # k=10：top-K={gC}（唯一产出）→ 四个全 ∉top-K
    assert lost == {"gA": "gate", "gB": "unmentioned", "gU": "unrecalled",
                    "gK": None}  # gC 已产出不算漏检
    assert detail["misses"][0]["tag_name"] == "Tag A"  # 名称回填不丢

    old = _row("m2", {"o1": 0.9}, [])  # 老 run：raw 行无 trace 键
    d_old = breakdown_movie([old], "m2", {"o1"}, {})
    assert d_old["trace"] is None  # trace 键恒在、值 None
    assert [(m["tag_id"], m["lost_at"]) for m in d_old["misses"]] == [
        ("o1", None)]  # lost_at 恒写键：暂无 → None


def test_breakdown_failed_movie_trace_none():
    """失败片：detail trace=None（组装只在成功片分支）、misses 恒空。"""
    failed = _row("m-fail", {"f1": 0.9}, [], ok=False, error="boom")
    detail = breakdown_movie([failed], "m-fail", {"f1"}, {})
    assert detail["error"] == "boom"  # error 原样透传
    assert detail["trace"] is None
    assert detail["misses"] == []
    # 防御：异常数据失败片竟带 trace 也不组装（Task 2 口径失败片不落 trace）
    haunted = _row("m-haunt", {"h1": 0.9}, [], ok=False, error="x")
    haunted["trace"] = _trace([_cand("h1", "kept", applicability=5, sf=0.9)])
    assert breakdown_movie([haunted], "m-haunt", {"h1"},
                           {})["trace"] is None

# ---------------------------------------------------------------- Phase 3 多实例（代表制 / 实例表 / 聚合）


def _prod3(tag_id, sf, *, target_type="content", target_id="",
           evidence=None, tag_name=None):
    """手造一条 Phase 3 八键 produced 行（实例维度 + 证据列表）。"""
    return {"tag_id": tag_id, "tag_name": tag_name or tag_id, "sf": sf,
            "confidence": 0.9, "evidence_count": len(evidence or []),
            "target_type": target_type, "target_id": target_id,
            "evidence": list(evidence or [])}


def _ev(scene_id, start_ms=1000, end_ms=2000, description="证据描述"):
    return {"scene_id": scene_id, "start_ms": start_ms, "end_ms": end_ms,
            "description": description}


def test_representative_dedup_same_tag_multi_instances():
    """代表制：同标签多实例（场景/角色级）取 sf 最高实例进计分清单，
    标签在 produced 恰出现一次；instances 表保留全实例不去重。"""
    gt = {"m1": 0.9}
    rows = [_row("mA", gt, [
        _prod3("m1", 0.5, target_type="scene", target_id="scene_001"),
        _prod3("m1", 0.9, target_type="scene", target_id="scene_002"),
        _prod3("m1", 0.3, target_type="character", target_id="char_001"),
    ])]
    detail = breakdown_movie(rows, "mA", set(gt), {})
    # 计分清单代表制：唯一一行，且代表是 sf 最高的 scene_002 实例
    assert len(detail["produced"]) == 1
    rep = detail["produced"][0]
    assert (rep["tag_id"], rep["sf"], rep["target_type"],
            rep["target_id"]) == ("m1", 0.9, "scene", "scene_002")
    # 实例表：三实例全保留（明细层不去重，拍板 6）
    assert len(detail["instances"]) == 3
    assert {(i["target_type"], i["target_id"]) for i in detail["instances"]} == {
        ("scene", "scene_001"), ("scene", "scene_002"),
        ("character", "char_001")}
    assert all(i["in_gt_space"] for i in detail["instances"])


def test_representative_tie_first_wins_and_evidence_transferred():
    """代表制平分：先遇胜出（严格 > 才覆盖）；代表实例的证据列表
    随 produced 行透出（前端 EvidenceCard 消费形状）。"""
    gt = {"m1": 0.9}
    ev_a = [_ev("scene_001", 100, 200, "先出现的证据")]
    ev_b = [_ev("scene_002", 300, 400, "后出现的证据")]
    rows = [_row("mA", gt, [
        _prod3("m1", 0.9, target_type="scene", target_id="scene_001",
               evidence=ev_a),
        _prod3("m1", 0.9, target_type="scene", target_id="scene_002",
               evidence=ev_b),
    ])]
    detail = breakdown_movie(rows, "mA", set(gt), {})
    rep = detail["produced"][0]
    assert rep["target_id"] == "scene_001"  # 平分先遇胜出
    assert rep["evidence"] == ev_a  # 证据跟随代表实例
    assert len(detail["instances"]) == 2  # 明细层全保留


def test_instances_include_out_of_space_and_sorted():
    """实例表含空间外条目（in_gt_space=False 标志），按 (-sf, tag_id) 序。"""
    gt = {"in1": 0.9}
    rows = [_row("mA", gt, [
        _prod3("out1", 0.8, target_type="scene", target_id="scene_001"),
        _prod3("in1", 0.7, target_type="character", target_id="char_001"),
        _prod3("in2", 0.6, target_type="content", target_id=""),
    ])]
    detail = breakdown_movie(rows, "mA", set(gt), {})
    inst = detail["instances"]
    assert [(i["tag_id"], i["in_gt_space"]) for i in inst] == [
        ("out1", False), ("in1", True), ("in2", False)]
    # 计分清单不含空间外标签；out_of_space 列名表保留
    assert [p["tag_id"] for p in detail["produced"]] == ["in1"]
    assert [o["tag_id"] for o in detail["out_of_space"]] == ["out1", "in2"]


def test_outcome_by_tag_multi_instance_aggregation():
    """多实例聚合：全部 kept → kept；任一非 kept（gate/m_cap）代表该
    标签（漏检定位优先暴露丢失环节）；trace 缺该标签 → unrecalled。"""
    gt = {"m1": 0.9, "m2": 0.8, "m3": 0.7}
    # 场景行多实例：同 tag_id 两行
    cand_rows = [
        {**_cand("m1", "kept", applicability=5, sf=0.9),
         "target_type": "scene", "target_id": "scene_001"},
        {**_cand("m1", "gate", applicability=2),
         "target_type": "scene", "target_id": "scene_002"},
        {**_cand("m2", "kept", applicability=4, sf=0.8),
         "target_type": "character", "target_id": "char_001"},
        {**_cand("m3", "kept", applicability=3, sf=0.7),
         "target_type": "scene", "target_id": "scene_001"},
    ]
    row = _row("mA", gt, [
        _prod3("m2", 0.8, target_type="character", target_id="char_001"),
        _prod3("m3", 0.7, target_type="scene", target_id="scene_001"),
    ])
    row["trace"] = _trace(cand_rows)
    detail = breakdown_movie([row], "mA", set(gt), {})
    lost = {m["tag_id"]: m["lost_at"] for m in detail["misses"]}
    # m1：任一实例 gate → 非 kept 覆盖（m1 未产出，走漏检表定位）
    assert lost["m1"] == "gate"
    # m2：产出（kept 代表）不入漏检表；m3 产出且名次 <k（k 缺省 10）→
    # 不入漏检表也不占 kept_below_k 档
    assert "m2" not in lost
    assert "m3" not in lost
    # 压缩 k=1：m3 名次 0 ≥ k=1 之外 → K 外（kept_below_k 不依赖实例
    # 聚合，名次自计分清单可算）；m1 实例聚合档不受门参影响
    detail_k1 = breakdown_movie([row], "mA", set(gt), {}, k=1)
    lost_k1 = {m["tag_id"]: m["lost_at"] for m in detail_k1["misses"]}
    assert lost_k1["m3"] == "kept_below_k"
    assert lost_k1["m1"] == "gate"


def test_representative_defensive_missing_target_keys():
    """旧 run 数据（无 target_type/target_id/evidence 键）防御：缺省
    content 形态；无实例字段时行为与代表制前完全一致。"""
    gt = {"m1": 0.9}
    legacy = [_prod("m1", 0.5), _prod("m1", 0.9)]  # 旧五键行
    rows = [_row("mA", gt, legacy)]
    detail = breakdown_movie(rows, "mA", set(gt), {})
    # 旧数据同标签多行也按代表制收敛为一行（最高 sf）
    assert [p["tag_id"] for p in detail["produced"]] == ["m1"]
    rep = detail["produced"][0]
    assert rep["target_type"] == "content"
    assert rep["target_id"] == ""
    assert rep["evidence"] == []
    assert detail["instances"][0]["in_gt_space"] is True
