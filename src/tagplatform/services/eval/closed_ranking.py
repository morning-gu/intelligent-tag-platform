"""闭环评测指标装配：系统产出排序 × MovieTags 基准的 θ×K 网格打分（纯标准库）。

为什么需要这个模块
==================

闭环链路里系统只打出它认为值得打的标签（`ClosedSample.ranked`，按系统分
降序），而 MovieTags genome 侧对同一影片有一份 0–1 连续相关度表
（`ClosedSample.relevance`，只覆盖系统产出与基准的交集标签）。离线评测
要回答三个问题，缺一不可：

1. **排得准不准**：P/R/NDCG@k 在（相关门槛 θ × 截断 k）网格上的宏平均。
   θ 的选取是主观的——拍一个 θ 报一组数，结论会随拍法漂移；一次算完整
   网格，让"结论是否随 θ 稳健"本身成为结果的一部分；
2. **分数有没有排序意义**：系统分（`system_scores`）与 gt 分的 Spearman
   秩相关——指标只看"过没过门槛"，Spearman 看的是连续分的一致性；
3. **比随机好多少**：与"不放回均匀抽 k 个"的解析期望（`r/n`、
   `min(k,n)/n`）对比。解析解不采样、完全可复现，逐片算好再宏平均。

口径纪律
========

- **None≠0**：分母为 0（空输入、该 θ 下相关集为空的影片被剔除后无剩余、
  全部影片 Spearman 算不出）时报 None，与"得 0 分"严格区分；
- **无效影片单独报**（spec §7）：`relevance` 为空（影片无交集标签）的
  样本不进任何平均，只计 `n_invalid`；某 θ 下相关集为空的影片不进该 θ
  的格平均（`GridPoint.n_valid` 记实际参与数）；
- **coverage 与 θ 无关**：`len(ranked)/len(relevance)` 衡量系统产出对
  gt 交集的覆盖面，按"有交集"的样本算一次，不做 θ 上的重复计算。

分层红线：本模块只用标准库，平台侧只 import `tagplatform.services.eval.ranking`
的既有原语（precision_at_k / recall_at_k / ndcg_at_k / macro_average /
bootstrap_ci），不 import fastapi / numpy / scipy——脚本与未来离线工具
可独立复用（与 ranking.py §9.4 同款约束）。
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Callable, Collection, Sequence

from tagplatform.services.eval.ranking import (
    bootstrap_ci,
    macro_average,
    ndcg_at_k,
    precision_at_k,
    random_baseline,
    recall_at_k,
)

__all__ = [
    "DEFAULT_KS",
    "DEFAULT_K_P",
    "DEFAULT_N",
    "DEFAULT_NS",
    "DEFAULT_PAIRS",
    "DEFAULT_THETA_P",
    "DEFAULT_THETA_R",
    "DEFAULT_THETAS",
    "PER_MOVIE_METRIC_KEYS",
    "ClosedReport",
    "ClosedSample",
    "GridPoint",
    "NGridPoint",
    "NdcgPoint",
    "evaluate_closed",
    "gt_top_ids",
    "make_grader",
    "per_movie_metrics",
    "random_precision_recall",
    "spearman",
    "window_hits",
]

# ---------------------------------------------------------------- 统一取格约定
# 三处展示位（评测历史 _read_summary、报告汇总卡/基线对照 pickField、单片
# 明细 movie_breakdown 缺省）共用的取格目标（2026-11-22 用户拍板）：
# K=10 类指标（P@10/nDCG@10）取 θ≈0.2 行、R@20 取 θ≈0.8 行；取格规则
# 「最接近目标的有值格、并列取小、无有值格 → None」。前端 ClosedEvalReport
# 以常量镜像本约定（TS 无法 import，值变更须两侧同步）。
DEFAULT_THETA_P: float = 0.2
DEFAULT_THETA_R: float = 0.8
DEFAULT_K_P: int = 10

# 相关门槛网格（报告重设计 2026-12-01 收敛三档：0.5 为 genome 校准锚
# 「标签适用于影片」，0.4/0.6 无判别信息退役）：gt 分 ≥θ 才算相关，
# θ 拍一个数会漂移，整条网格一起看
DEFAULT_THETAS: tuple[float, ...] = (0.2, 0.5, 0.8)
# 截断位置网格（收敛 10/15/20——贴近产出现实中位 16 条/片；5/40 退役）
DEFAULT_KS: tuple[int, ...] = (10, 15, 20)
# GT 名次窗倍数网格（N 轴：名次真值=对分数标定噪声免疫的稳健性补充；
# 网格双 R 列，行级 R 口径 = 交集/K）
DEFAULT_NS: tuple[int, ...] = (1, 2, 3)
# 行级缺省 N（记录行 R@10(N=3)/单片明细缺省；DEFAULT_NS 末档）
DEFAULT_N: int = 3
# 分级 nDCG 三档 (θ1, θ2) 组合（θ1<θ2；记录行/缺省用 (0.2, 0.8)）
DEFAULT_PAIRS: tuple[tuple[float, float], ...] = (
    (0.2, 0.5), (0.2, 0.8), (0.5, 0.8))


# ---------------------------------------------------------------- Spearman

def _average_ranks(values: Sequence[float]) -> list[float]:
    """并列值取平均秩（1 起）：[1, 1, 2] → [1.5, 1.5, 3.0]。"""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start
        while (end + 1 < len(order)
               and values[order[end + 1]] == values[order[start]]):
            end += 1
        # 0-based 位次 start..end 对应 1-based 秩 start+1..end+1，并列取均值
        average = (start + end) / 2 + 1
        for index in order[start:end + 1]:
            ranks[index] = average
        start = end + 1
    return ranks


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Spearman 秩相关：两侧各自换平均秩（并列取均值）后在秩上做 Pearson。

    任一侧秩方差为 0（全并列）→ 算不出，返回 None（None≠0）；长度不等
    或为空同样返回 None。值域 [-1, 1]。
    """
    if len(xs) != len(ys) or not xs:
        return None
    rank_x = _average_ranks(xs)
    rank_y = _average_ranks(ys)
    mean_x = sum(rank_x) / len(rank_x)
    mean_y = sum(rank_y) / len(rank_y)
    dx = [v - mean_x for v in rank_x]
    dy = [v - mean_y for v in rank_y]
    ss_x = sum(d * d for d in dx)
    ss_y = sum(d * d for d in dy)
    if ss_x <= 0 or ss_y <= 0:
        return None
    numerator = sum(a * b for a, b in zip(dx, dy))
    return numerator / math.sqrt(ss_x * ss_y)


# ---------------------------------------------------------------- 随机基线

def random_precision_recall(n_candidates: int, n_relevant: int,
                            k: int) -> tuple[float, float]:
    """不放回均匀抽 k 个的解析期望：E[P@k] = r/n，E[R@k] = min(k, n)/n。

    n=0（无交集候选）或 r=0（无相关项）→ (0.0, 0.0)。
    """
    if n_candidates <= 0 or n_relevant <= 0 or k <= 0:
        return (0.0, 0.0)
    precision = n_relevant / n_candidates
    recall = min(k, n_candidates) / n_candidates
    return (precision, recall)


# ---------------------------------------------------------------- N 系窗口与分级原语（报告重设计 2026-12-01）

def gt_top_ids(relevance: dict[str, float], n: int) -> frozenset[str]:
    """GT 名次窗：按 (-gt分, tag_id) 确定性排序取前 n 个 tag_id。

    n 超界 → 全集（窗口只缩不放，不报错）；空表 → 空集。tie-break 与
    全口径一致（(-分, tag_id)），同输入同输出（审阅焦点：确定性）。
    """
    ranked = sorted(relevance.items(), key=lambda kv: (-kv[1], kv[0]))
    return frozenset(tag for tag, _ in ranked[:n])


def window_hits(ranked: Sequence[str], window: Collection[str],
                k: int) -> int:
    """系统 top-K 落在名次窗内的条数——N 系三指标（P/R固k/R真值窗）公共分子。"""
    return sum(1 for tag in ranked[:k] if tag in window)


def make_grader(lo: float, hi: float) -> Callable[[float], float]:
    """三档分级增益（不相关/有相关/高相关 → 0/1/2，线性）。

    边界约定 ≥（平台 θ 网格同款）：v ≥ hi → 2.0；v ≥ lo → 1.0；否则 0.0。
    供 `ranking.ndcg_at_k` 的 gain 参数消费（分级 nDCG）。
    """
    def grade(value: float) -> float:
        if value >= hi:
            return 2.0
        if value >= lo:
            return 1.0
        return 0.0

    return grade


# ---------------------------------------------------------------- 单片五指标（配对对比取数，Task 9）

# 逐片五指标的键与输出序（scripts/eval_closed_compare.py 按此序逐指标配对；
# 与 per_movie_metrics 返回 dict 的插入序一致，测试钉死）
PER_MOVIE_METRIC_KEYS: tuple[str, ...] = (
    "P@10(θ.2)", "R@10(θ.8)", "P@10(N=3)", "R@10(N=3)", "nDCG@10")


def per_movie_metrics(ranked: tuple[str, ...],
                      relevance: dict[str, float]) -> dict[str, float | None]:
    """单片五指标：配对对比脚本（scripts/eval_closed_compare.py）的取数原语。

    口径与 `evaluate_closed` 的对应格完全一致（同一批原语 + 同一批缺省
    常数：K=DEFAULT_K_P、θ 取 DEFAULT_THETA_P/DEFAULT_THETA_R、N 取
    DEFAULT_N），脚本逐片取值后做配对 bootstrap，宏平均才有对应的逐片
    原值可比：

    - P@10(θ.2) / R@10(θ.8)：θ 系指标按格平均同款——该 θ 下相关集为空
      的影片不进网格格平均（GridPoint.n_valid 只记非空片），这里同样记
      None（None≠0）；配对脚本据此只在两侧都有值的影片上做差；
    - P@10(N=3) / R@10(N=3)：N×K 网格 (k=K, n=N) 格同款——P = 交集/K
      （固定分母）、R = 交集/实际窗大小；relevance 非空则窗恒非空，两值
      恒有定义（计分清单空的 ok 片 hits=0，记 0.0 与 n_grid 同款）；
    - nDCG@10：连续增益 nDCG（k=K）。ndcg_at_k 不返回 None（空表/理想
      DCG≤0 记 0.0），空 relevance 已在入口整体置 None，无需再判。

    relevance 为空（影片无交集标签）：五项全 None——与网格把这类影片
    剔出所有平均的口径一致，调用方（脚本）按指标逐片剔除。
    """
    if not relevance:
        return {key: None for key in PER_MOVIE_METRIC_KEYS}
    strong_p = any(v >= DEFAULT_THETA_P for v in relevance.values())
    strong_r = any(v >= DEFAULT_THETA_R for v in relevance.values())
    window = gt_top_ids(relevance, DEFAULT_N * DEFAULT_K_P)
    hits = window_hits(ranked, window, DEFAULT_K_P)
    return {
        "P@10(θ.2)": (precision_at_k(ranked, relevance, DEFAULT_K_P,
                                     relevant_grade=DEFAULT_THETA_P)
                      if strong_p else None),
        "R@10(θ.8)": (recall_at_k(ranked, relevance, DEFAULT_K_P,
                                  relevant_grade=DEFAULT_THETA_R)
                      if strong_r else None),
        "P@10(N=3)": hits / DEFAULT_K_P,
        "R@10(N=3)": hits / len(window),
        "nDCG@10": ndcg_at_k(ranked, relevance, DEFAULT_K_P),
    }


# ---------------------------------------------------------------- 样本与报告

@dataclass(frozen=True)
class ClosedSample:
    """一条闭环评测样本：系统产出排序 + 该影片的 gt 相关度表。

    - `ranked`：系统产出的 tag_id，**按系统分从高到低**；
    - `relevance`：`{tag_id: gt 分}`（0–1 连续），覆盖该影片全部交集
      标签——空表表示影片无交集（不可评，只计 `n_invalid`，不混入任何
      平均）；
    - `system_scores`：系统给每个产出标签的分数（Sf，仅产出标签）；
      交集里缺失的标签在 Spearman 里按 0.0 参与；
    - `label`：仅用于输出的样本标识（影片 id 等）。
    """

    ranked: tuple[str, ...]
    relevance: dict[str, float]
    system_scores: dict[str, float]
    label: str = ""


@dataclass
class GridPoint:
    """网格上的一格：某（θ, k）组合下的宏平均与置信区间。

    - `n_valid`：该 θ 下相关集非空的影片数（实际参与平均的样本数）；
    - `precision/recall`：`valid_θ` 上的宏平均；该 θ 下无有效影片时为
      None（None≠0）；
    - `*_ci`：逐样本值的百分位自举置信区间（复用 ranking 默认
      n_boot=2000、seed）；无有效影片时为 None；
    - `*_random`：逐片解析随机基线（`random_precision_recall`）的宏平均。
    - nDCG 不在格内（报告重设计 2026-12-01 迁独立节 `NdcgPoint`——θ 行
      只改 n_valid 的「同指标多连发」退役）。
    """

    theta: float
    k: int
    n_valid: int
    precision: float | None
    recall: float | None
    precision_ci: tuple[float, float] | None
    recall_ci: tuple[float, float] | None
    precision_random: float | None
    recall_random: float | None


@dataclass
class NGridPoint:
    """N×K 网格一格：某（k, n 倍数）名次窗组合下的宏平均与置信区间。

    口径统一（2026-12-02）：与 θ×K 网格同形——relevant set 换成「名次窗」
    （gt 按 (-分, tag_id) 前 n·k 个，见 `gt_top_ids`）：
    - `p` = 交集 / K（**固定分母**——短列表罚分，`precision_at_k` 同款）；
    - `r` = 交集 / **实际窗大小**（真值数量——`recall_at_k` 分母=相关集实际
      计数同款；稠密 gt（|gt| ≥ n·k）下 = 交集/(n·k)）；
    - `n_valid`：参与样本数——N 系两指标恒有定义，计分清单空的 ok 片记
      0.0（零产出非缺数据，None≠0 不占位）；
    - `hits`：全 run 命中总数 Σ|top-K∩窗|（对账锚）；
    - `*_random`：逐片解析随机基线宏平均（`random_precision_recall`：
      E[P]=w/n、E[R]=min(k,n)/n，w=实际窗大小）。
    """

    k: int
    n: int
    n_valid: int
    p: float | None
    p_ci: tuple[float, float] | None
    r: float | None
    r_ci: tuple[float, float] | None
    hits: int
    p_random: float | None
    r_random: float | None


@dataclass
class NdcgPoint:
    """nDCG 节一点：某 k（连续，lo/hi=None）或（lo, hi, k）三档分级。

    - `n_valid`：IDCG>0 的样本数——分级下全零增益片剔出（设计 §5
      None≠0：IDCG≤0 是「算不出」，与旧 θ 网格把 0.0 混入平均不同）；
    - `ndcg_random`：逐片解析随机期望宏平均（`ranking.random_baseline`：
      均值增益 × 折扣和 / IDCG），与值同一样本集；连续节用原分、分级节
      过 make_grader 后喂入。
    """

    k: int
    lo: float | None = None
    hi: float | None = None
    n_valid: int = 0
    ndcg: float | None = None
    ndcg_ci: tuple[float, float] | None = None
    ndcg_random: float | None = None


@dataclass
class ClosedReport:
    """一次闭环评测的完整结果：样本计数 + θ×K/N×K 网格 + nDCG 节 +
    coverage/Spearman（报告重设计 2026-12-01：nDCG 从 θ 网格格内迁
    独立节，θ 网格纯集合指标 P/R）。"""

    n_total: int
    n_valid: int
    n_invalid: int
    grid: list[GridPoint] = field(default_factory=list)
    n_grid: list[NGridPoint] = field(default_factory=list)
    ndcg_continuous: list[NdcgPoint] = field(default_factory=list)
    ndcg_graded: list[NdcgPoint] = field(default_factory=list)
    coverage: list[float] = field(default_factory=list)
    coverage_min: float | None = None
    coverage_median: float | None = None
    coverage_max: float | None = None
    spearman_macro: float | None = None
    warnings: list[str] = field(default_factory=list)


def _n_relevant(sample: ClosedSample, theta: float) -> int:
    """该影片在门槛 θ 下的相关标签数（relevance 值 ≥θ 的条数）。"""
    return sum(1 for v in sample.relevance.values() if v >= theta)


def evaluate_closed(samples: list[ClosedSample],
                    thetas: Sequence[float] = DEFAULT_THETAS,
                    ks: Sequence[int] = DEFAULT_KS,
                    ns: Sequence[int] = DEFAULT_NS,
                    pairs: Sequence[tuple[float, float]] = DEFAULT_PAIRS
                    ) -> ClosedReport:
    """对一批闭环样本算完整报告（θ×K/N×K 网格 + nDCG 节 + coverage + Spearman）。

    - 逐 θ 先筛出相关集非空（存在 gt 分 ≥θ）的影片再进该格平均——该 θ
      下无相关的影片不拉低该格（`GridPoint.n_valid` 记实际参与数）；
    - `relevance` 为空的影片（无交集）不进任何平均，只计 `n_invalid`；
    - 格值为 None 表示该格无有效影片（None≠0）；N×K 网格与 nDCG 节为
      报告重设计（2026-12-01）新增：N 系三指标恒有定义（n_valid = ok 片数）、
      nDCG 节 IDCG≤0 的片剔出（n_valid 随降）。
    """
    usable = [s for s in samples if s.relevance]
    report = ClosedReport(
        n_total=len(samples),
        n_valid=len(usable),
        n_invalid=len(samples) - len(usable),
    )

    if not samples:
        report.warnings.append("没有样本可评")
    if report.n_invalid:
        invalid_labels = [s.label for s in samples if not s.relevance]
        report.warnings.append(
            f"{report.n_invalid} 条样本无交集标签（不计入任何平均，只计 "
            f"n_invalid）：{', '.join(invalid_labels[:5])}")

    # coverage 与 θ 无关：按"有交集"的样本算一次
    coverage = [len(s.ranked) / len(s.relevance) for s in usable]
    report.coverage = coverage
    if coverage:
        report.coverage_min = min(coverage)
        report.coverage_median = statistics.median(coverage)
        report.coverage_max = max(coverage)

    # Spearman：逐片在交集标签上比系统分与 gt 分；零方差等算不出的片
    # 过滤掉再宏平均——全部算不出就是 None（None≠0）
    spearman_values = []
    for s in usable:
        keys = list(s.relevance)
        value = spearman([s.system_scores.get(t, 0.0) for t in keys],
                         [s.relevance[t] for t in keys])
        if value is not None:
            spearman_values.append(value)
    report.spearman_macro = macro_average(spearman_values)

    grid: list[GridPoint] = []
    for theta in thetas:
        valid_theta = [s for s in usable
                       if any(v >= theta for v in s.relevance.values())]
        if not valid_theta:
            report.warnings.append(f"θ={theta} 下无有效影片（该 θ 各格值为 None）")
        for k in ks:
            precisions = [precision_at_k(s.ranked, s.relevance, k,
                                         relevant_grade=theta)
                          for s in valid_theta]
            recalls = [recall_at_k(s.ranked, s.relevance, k,
                                   relevant_grade=theta)
                       for s in valid_theta]
            random_pairs = [
                random_precision_recall(len(s.relevance), _n_relevant(s, theta), k)
                for s in valid_theta
            ]
            grid.append(GridPoint(
                theta=theta,
                k=k,
                n_valid=len(valid_theta),
                precision=macro_average(precisions),
                recall=macro_average(recalls),
                precision_ci=bootstrap_ci(precisions),
                recall_ci=bootstrap_ci(recalls),
                precision_random=macro_average([p for p, _ in random_pairs]),
                recall_random=macro_average([r for _, r in random_pairs]),
            ))
    report.grid = grid

    # N×K 网格（口径统一 2026-12-02：与 θ×K 同形——relevant set = 名次窗，
    # P=交集/K 固定分母、R=交集/实际窗大小）——恒有定义
    n_grid: list[NGridPoint] = []
    for k in ks:
        for n_mult in ns:
            hits_total = 0
            ps: list[float] = []
            rs: list[float] = []
            p_randoms: list[float] = []
            r_randoms: list[float] = []
            for s in usable:
                window = gt_top_ids(s.relevance, n_mult * k)
                hits = window_hits(s.ranked, window, k)
                hits_total += hits
                # P 固定 K 分母（短表罚分）；R 实际窗大小（真值数量——
                # usable 片窗恒非空，无除零）；计分清单空 → hits=0 双指标
                # 记 0.0（零产出非缺数据）
                ps.append(hits / k if k > 0 else 0.0)
                rs.append(hits / len(window))
                p_rand, r_rand = random_precision_recall(
                    len(s.relevance), len(window), k)
                p_randoms.append(p_rand)
                r_randoms.append(r_rand)
            n_grid.append(NGridPoint(
                k=k, n=n_mult, n_valid=len(usable),
                p=macro_average(ps), p_ci=bootstrap_ci(ps),
                r=macro_average(rs), r_ci=bootstrap_ci(rs),
                hits=hits_total,
                p_random=macro_average(p_randoms),
                r_random=macro_average(r_randoms)))
    report.n_grid = n_grid

    # nDCG 节：连续（原分）+ 三档分级（make_grader）——IDCG≤0 → None 剔除
    def _ndcg_point(k: int, lo: float | None, hi: float | None,
                    gain: Callable[[float], float] | None) -> NdcgPoint:
        values: list[float] = []
        randoms: list[float] = []
        for s in usable:
            grades = ({tag: gain(score)
                       for tag, score in s.relevance.items()}
                      if gain is not None else dict(s.relevance))
            if not any(g > 0 for g in grades.values()):
                continue  # IDCG≤0：算不出，剔出（None≠0）
            values.append(ndcg_at_k(s.ranked, s.relevance, k, gain=gain))
            randoms.append(random_baseline(
                len(s.relevance), grades, k)["ndcg"])
        return NdcgPoint(
            k=k, lo=lo, hi=hi, n_valid=len(values),
            ndcg=macro_average(values), ndcg_ci=bootstrap_ci(values),
            ndcg_random=macro_average(randoms))

    report.ndcg_continuous = [
        _ndcg_point(k, None, None, None) for k in ks]
    report.ndcg_graded = [
        _ndcg_point(k, lo, hi, make_grader(lo, hi))
        for lo, hi in pairs for k in ks]
    return report
