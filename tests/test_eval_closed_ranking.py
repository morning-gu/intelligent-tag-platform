"""eval/closed_ranking 的单测：闭环评测指标装配的口径钉死。

被测模块纯标准库、可被脚本与未来离线工具独立复用，测试同样只依赖
pytest 与被测模块本身。这里钉死的是几件容易写错的事：

1. **None≠0**——零方差 Spearman、空输入、该 θ 下无有效影片，格值都是
   None（"算不出"），不是 0（"得 0 分"）；
2. **无效影片不混进平均**——relevance 为空（无交集标签）的样本只计
   `n_invalid`；某 θ 下相关集为空的影片不进该 θ 的格平均；
3. **手算例**——网格值与解析随机基线逐个对得上手工数字，防止公式漂移。
"""

from __future__ import annotations

import pytest

from tagplatform.services.eval.closed_ranking import (
    DEFAULT_KS,
    DEFAULT_NS,
    DEFAULT_PAIRS,
    DEFAULT_THETAS,
    PER_MOVIE_METRIC_KEYS,
    ClosedSample,
    evaluate_closed,
    gt_top_ids,
    make_grader,
    per_movie_metrics,
    random_precision_recall,
    spearman,
    window_hits,
)
from tagplatform.services.eval.ranking import ndcg_at_k


# ---------------------------------------------------------------- spearman

def test_spearman_perfect_reversed_and_none():
    assert spearman([1, 2, 3], [10, 20, 30]) == 1.0
    assert spearman([1, 2, 3], [30, 20, 10]) == -1.0
    assert spearman([1, 1, 1], [1, 2, 3]) is None  # 零方差 → 算不出，None≠0


def test_spearman_ties_average_ranks():
    # 秩 xs=[1.5,1.5,3]、ys=[1,2,3] → Pearson-on-ranks = 1.5/√3
    assert spearman([1, 1, 2], [1, 2, 3]) == pytest.approx(0.866, abs=1e-3)


def test_spearman_mismatched_or_empty_is_none():
    # 长度不等 / 空 → None（None≠0 纪律的输入侧）
    assert spearman([1, 2], [1, 2, 3]) is None
    assert spearman([], []) is None


# ---------------------------------------------------------------- 随机基线

def test_random_precision_recall_edges():
    # 解析期望：E[P@K] = r/n、E[R@K] = min(k, n)/n；n=0 或 r=0 → (0.0, 0.0)
    assert random_precision_recall(10, 3, 5) == pytest.approx((0.3, 0.5))
    assert random_precision_recall(10, 3, 20) == pytest.approx((0.3, 1.0))
    assert random_precision_recall(0, 0, 5) == (0.0, 0.0)
    assert random_precision_recall(10, 0, 5) == (0.0, 0.0)


# ---------------------------------------------------------------- 网格手算例

def test_grid_hand_case():
    # 10 标签：前 3 个 gt=0.9，其余 0.1；ranked 前 5 恰含前 3
    rel = {f"t{i}": (0.9 if i < 3 else 0.1) for i in range(10)}
    s = ClosedSample(ranked=("t0", "t1", "t2", "t3", "t4"), relevance=rel,
                     system_scores={"t0": 1.0, "t1": 0.9, "t2": 0.8,
                                    "t3": 0.7, "t4": 0.6})
    r = evaluate_closed([s], thetas=(0.5,), ks=(5,))
    gp = r.grid[0]
    assert gp.precision == pytest.approx(0.6)   # 3/5
    assert gp.recall == pytest.approx(1.0)      # 3/3
    assert gp.precision_random == pytest.approx(0.3)  # r/n = 3/10
    assert gp.recall_random == pytest.approx(0.5)     # min(k,n)/n


def test_ndcg_identical_ranking_is_one():
    rel = {"a": 0.9, "b": 0.7, "c": 0.5, "d": 0.3}
    s = ClosedSample(ranked=("a", "b", "c", "d"), relevance=rel,
                     system_scores={})
    r = evaluate_closed([s], thetas=(0.4,), ks=(4,))
    assert r.ndcg_continuous[0].ndcg == pytest.approx(1.0)


def test_invalid_sample_excluded_not_averaged():
    good = ClosedSample(ranked=("t0",), relevance={"t0": 0.9},
                        system_scores={"t0": 1.0})
    bad = ClosedSample(ranked=(), relevance={}, system_scores={})  # 无交集
    r = evaluate_closed([good, bad], thetas=(0.5,), ks=(1,))
    assert (r.n_total, r.n_valid, r.n_invalid) == (2, 1, 1)
    assert r.grid[0].precision == pytest.approx(1.0)


def test_theta_empty_relevant_excluded_per_grid():  # spec §7：该 θ 下相关集空的影片不混进平均
    hot = ClosedSample(ranked=("t0", "t1"),
                       relevance={"t0": 0.9, "t1": 0.8},
                       system_scores={"t0": 1.0, "t1": 0.5})
    cold = ClosedSample(ranked=("t0",), relevance={"t0": 0.3},
                        system_scores={"t0": 1.0})  # 0.3 < θ → 该 θ 下无相关
    r = evaluate_closed([hot, cold], thetas=(0.5,), ks=(2,))
    assert r.grid[0].n_valid == 1
    assert r.grid[0].precision == pytest.approx(1.0)  # 只算 hot：前 2 含 2 相关


def test_empty_samples_none_not_zero():
    r = evaluate_closed([], thetas=(0.5,), ks=(5,))
    assert r.grid[0].precision is None  # 分母为 0 → None（None≠0 纪律）
    assert (r.n_total, r.n_valid, r.n_invalid) == (0, 0, 0)
    assert (r.coverage_min, r.coverage_median, r.coverage_max) == (None, None, None)


# ---------------------------------------------------------------- coverage / CI / 常量

def test_coverage_stats():
    # 三样本 coverage = 0.5 / 0.25 / 1.0（relevance 4 键，ranked 2/1/4 条）
    rel = {"t0": 0.9, "t1": 0.8, "t2": 0.7, "t3": 0.6}
    samples = [
        ClosedSample(ranked=("t0", "t1"), relevance=rel, system_scores={}),
        ClosedSample(ranked=("t0",), relevance=rel, system_scores={}),
        ClosedSample(ranked=("t0", "t1", "t2", "t3"), relevance=rel,
                     system_scores={}),
    ]
    r = evaluate_closed(samples, thetas=(0.5,), ks=(4,))
    assert (r.coverage_min, r.coverage_median, r.coverage_max) == (0.25, 0.5, 1.0)


def test_bootstrap_ci_constant_samples():
    # 5 个完全同样本 → 每格 CI 退化为 (值, 值)
    rel = {f"t{i}": (0.9 if i < 3 else 0.1) for i in range(10)}
    s = ClosedSample(ranked=("t0", "t1", "t2", "t3", "t4"), relevance=rel,
                     system_scores={"t0": 1.0, "t1": 0.9, "t2": 0.8,
                                    "t3": 0.7, "t4": 0.6})
    r = evaluate_closed([s] * 5, thetas=(0.5,), ks=(5,))
    gp = r.grid[0]
    assert gp.precision_ci == pytest.approx((0.6, 0.6))
    assert gp.recall_ci == pytest.approx((1.0, 1.0))
    assert r.ndcg_continuous[0].ndcg_ci == pytest.approx((1.0, 1.0))


# ---------------------------------------------------------------- N 系窗口/分级原语（Task 1）

def test_gt_top_ids_tie_break():
    rel = {"b": 0.5, "a": 0.5, "c": 0.9}
    assert gt_top_ids(rel, 2) == frozenset({"c", "a"})   # 并列 0.5 取 tag_id 小者
    assert gt_top_ids(rel, 5) == frozenset(rel)          # n 超界 → 全集
    assert gt_top_ids({}, 3) == frozenset()              # 空表 → 空集


def test_window_hits_counts_top_k_only():
    assert window_hits(("t0", "t1", "t2", "t3"), {"t1", "t3"}, 2) == 1
    assert window_hits((), {"t1"}, 2) == 0
    assert window_hits(("t0", "t1"), frozenset(), 2) == 0


def test_make_grader_boundaries():
    g = make_grader(0.2, 0.8)
    assert g(0.79) == 1.0 and g(0.8) == 2.0 and g(0.2) == 1.0 and g(0.19) == 0.0


def test_ndcg_gain_graded():
    import math as _math

    from tagplatform.services.eval.ranking import ndcg_at_k
    rel = {"a": 0.9, "b": 0.5, "c": 0.1}
    g = make_grader(0.2, 0.8)
    v = ndcg_at_k(("b", "c", "a"), rel, 3, gain=g)
    # 分级：a→2、b→1、c→0；理想 [2,1,0]、实际 [1,0,2]（折扣 1/log2(i+1)）
    lg3 = _math.log2(3)
    assert v == pytest.approx((1 + 0 + 2 / 2) / (2 + 1 / lg3))


def test_ndcg_gain_none_is_byte_identical():
    # gain 缺省 = 恒等：与既有行为逐位一致（既有测试不许动的守护用例）
    from tagplatform.services.eval.ranking import ndcg_at_k
    rel = {"a": 0.9, "b": 0.5, "c": 0.1}
    assert ndcg_at_k(("b", "c", "a"), rel, 3) == ndcg_at_k(
        ("b", "c", "a"), rel, 3, gain=None)


# ---------------------------------------------------------------- N 系网格 / nDCG 节（Task 2）

def test_n_grid_hand_case():
    # 10 标签：前 4 个 gt 0.9..0.6、其余 0.1；系统前 5 = t0,t2,t4,t6,t8
    rel = {f"t{i}": (0.9 - 0.1 * i if i < 4 else 0.1) for i in range(10)}
    s = ClosedSample(ranked=("t0", "t2", "t4", "t6", "t8"), relevance=rel,
                     system_scores={"t0": 1.0, "t2": 0.9, "t4": 0.8,
                                    "t6": 0.7, "t8": 0.6})
    r = evaluate_closed([s], thetas=(0.5,), ks=(5,), ns=(2,),
                        pairs=((0.2, 0.8),))
    ng = r.n_grid[0]        # k=5, n=2 → 窗 = gt 前 10 = 全部
    assert (ng.k, ng.n) == (5, 2)
    assert ng.hits == 5     # 前 5 全在窗内
    # 口径统一（2026-12-02）：P = 交集/K（固定分母）、R = 交集/实际窗大小
    assert ng.p == pytest.approx(1.0)
    assert ng.r == pytest.approx(5 / 10)  # 实际窗大小 10
    assert ng.p_random == pytest.approx(10 / 10)   # w/n = 10/10
    assert ng.r_random == pytest.approx(5 / 10)    # min(k,n)/n
    assert ng.n_valid == 1


def test_n_grid_p_fixed_k_r_actual_window():
    # 产出仅 3 条（< k=5）：P=hits/5（固定分母——短表罚分，与 θ 系同款，
    # 2026-12-02 口径统一）；R=hits/实际窗大小（窗=gt 前 5 = t0..t4）
    rel = {f"t{i}": 0.9 - 0.1 * i for i in range(10)}
    s = ClosedSample(ranked=("t0", "t1", "t5"), relevance=rel,
                     system_scores={})
    r = evaluate_closed([s], thetas=(0.5,), ks=(5,), ns=(1,),
                        pairs=((0.2, 0.8),))
    ng = r.n_grid[0]
    assert ng.hits == 2
    assert ng.p == pytest.approx(2 / 5)
    assert ng.r == pytest.approx(2 / 5)  # 实际窗大小 5


def test_n_grid_empty_scoring_list_records_zero():
    # ok 片产出 0 条（计分清单空）→ 零产出非缺数据：P/R 记 0.0、n_valid 照计
    rel = {"t0": 0.9, "t1": 0.5}
    s = ClosedSample(ranked=(), relevance=rel, system_scores={})
    r = evaluate_closed([s], thetas=(0.2,), ks=(5,), ns=(1,),
                        pairs=((0.2, 0.8),))
    ng = r.n_grid[0]
    assert ng.hits == 0
    assert (ng.p, ng.r) == (0.0, 0.0)
    assert ng.n_valid == 1


def test_ndcg_graded_idcg_zero_excluded():
    # 全部 gt < 0.5 → (0.5,0.8) 分级全 0 → 该片 None 剔除；n_valid=0 → None
    rel = {"a": 0.3, "b": 0.2}
    s = ClosedSample(ranked=("a", "b"), relevance=rel, system_scores={})
    r = evaluate_closed([s], thetas=(0.2,), ks=(2,), ns=(1,),
                        pairs=((0.5, 0.8),))
    assert r.ndcg_graded[0].ndcg is None and r.ndcg_graded[0].n_valid == 0
    # 连续节不受分级影响（gt 有正值）→ 照算
    assert r.ndcg_continuous[0].ndcg is not None


def test_ndcg_sections_and_grid_constants():
    r = evaluate_closed([], ns=(1,), pairs=((0.2, 0.8),))
    assert DEFAULT_THETAS == (0.2, 0.5, 0.8)
    assert DEFAULT_KS == (10, 15, 20)
    assert DEFAULT_NS == (1, 2, 3)
    assert DEFAULT_PAIRS == ((0.2, 0.5), (0.2, 0.8), (0.5, 0.8))
    # 连续节 lo/hi=None；分级节按 pairs 序展开
    assert r.ndcg_continuous[0].lo is None and r.ndcg_continuous[0].hi is None
    assert (r.ndcg_graded[0].lo, r.ndcg_graded[0].hi) == (0.2, 0.8)
    # 空样本：n_grid 恒在（n_valid=0 → None≠0），档位序 ks×ns
    assert r.n_grid[0].p is None and r.n_grid[0].n_valid == 0


# ---------------------------------------------------------------- 单片五指标（Task 9：配对对比脚本取数）

def test_per_movie_metrics_values_and_empty_strong_set():
    relevance = {"a": 0.9, "b": 0.85, "c": 0.3, "d": 0.1}
    metrics = per_movie_metrics(("a", "x", "c"), relevance)
    assert metrics["P@10(θ.2)"] == pytest.approx(2 / 10)
    assert metrics["R@10(θ.8)"] == pytest.approx(1 / 2)
    assert metrics["P@10(N=3)"] == pytest.approx(2 / 10)
    assert metrics["R@10(N=3)"] == pytest.approx(2 / 4)
    assert metrics["nDCG@10"] == ndcg_at_k(("a", "x", "c"), relevance, 10)
    # θ.8 下没有强标签的影片：强端召回无定义，记 None 而不是 0
    assert per_movie_metrics(("a",), {"a": 0.3})["R@10(θ.8)"] is None


def test_per_movie_metrics_empty_relevance_all_none():
    # 无交集影片：五项全 None（配对脚本据此逐指标剔除，不混进任何一格）；
    # 键序钉死 = 脚本输出序
    metrics = per_movie_metrics(("a",), {})
    assert all(value is None for value in metrics.values())
    assert tuple(metrics) == PER_MOVIE_METRIC_KEYS
