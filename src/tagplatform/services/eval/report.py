"""闭环评测报告层：样本构造 → 网格打分 → report.json / report.md / metrics.csv 三件套。

报告组装（Task 5；closed_eval 三分后本层负责组装 + 渲染 + 写）
==============================================================

`assemble_report` 把 ok 片构造成 ClosedSample 喂 `evaluate_closed`：
`ranked` = 产出行限「库∩gt」交集、防御性再排 (-sf, tag_id)；交集外
产出条目剔除、只计 `sample_accounting.no_gt`（spec §5 保护原则——白给
precision / 冤枉 recall 都不要）；先验基线（tag_universe 按 gt 全影片
均值降序、并列 tag_id 字典序）用同一机制并排给出，格值才可比。部分
口径响亮：status != succeeded 或 done < total → banner 明写「部分运行」；
失败率 > 10% → 小样本警示；样本核算（total/ok/failed/invalid/no_gt）
永远随报告落盘。整库直选 run（meta.config.strategy 为 direct）多一个
顶层键 `strategy`，report.md 在 banner / warning 之后加一行说明
（`NOTE_DIRECT`：分数全为 1、落盘序为标签 ID 序，nDCG 与 Spearman 不
反映模型排序）；多腿打分 run 与没有该留痕的旧 run 的报告不变。

写盘纪律：报告层只读写文件，DB 零写入；`write_report` 三件套写序在
meta/raw 之后（worker 终态序），读侧（service.history）对缺失/截断的
report.json 按「该 run 无报告」容错。`_dump_json` 是本层的 JSON 落盘
原语——service 终态写 meta.json / raw_results.json 共用（closed_eval
三分，原函数随「写」职责归本层）。

分层红线：本层不 import fastapi（设计文档 §9.4）；MovieResult 以类型
标注消费（TYPE_CHECKING 引用，运行时零反向依赖 service）。
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import TYPE_CHECKING, Sequence

from tagplatform.services.eval.closed_ranking import (
    DEFAULT_NS,
    DEFAULT_PAIRS,
    ClosedSample,
    evaluate_closed,
    spearman,
)
if TYPE_CHECKING:
    from tagplatform.services.eval.service import MovieResult

__all__ = [
    "assemble_report",
    "render_report_md",
    "write_report",
]


def _dump_json(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


# ---------------------------------------------------------------- 报告组装与历史扫描

# 部分运行口径（banner 文案）
BANNER_PARTIAL = "部分运行：指标仅覆盖完成影片，与全量口径不可直接横比"
# 银标准警示（MovieTags README §6.5 同口径）：gt 是相关性模型输出非人工标注
NOTE_SILVER = (
    "银标准警示：genome relevance 是相关性模型输出，近似而非人工标注"
    "（MovieTags README §6.5 同口径）——指标衡量的是系统与该模型口径的一致"
    "性，不是与人工真理的一致；不同口径（LLM/嵌入/模板/标签库/数据集）的"
    "分数不可跨组比较。")
# 整库直选 run 的报告说明（report.md 标题下、banner / warning 之后的一行）：
# 直选产出分数全为 1、按标签 ID 顺序落盘（closed/direct_select），nDCG 与
# Spearman 读的是落盘顺序，对直选 run 不反映模型给出的排序；P、R 只看前 K
# 位的集合，不受影响。
NOTE_DIRECT = (
    "整库直选 run：产出标签分数相同（均为 1），落盘顺序为标签 ID 顺序；"
    "nDCG 与 Spearman 两栏不反映模型给出的排序，P、R 各表不受影响。")
# 召回序直通 run 的报告说明（NOTE_DIRECT 同款机制）：直通行 sf=召回池
# 名次分 (k−rank)/k（单调降，落盘序 = 召回池原序）；θ 列按名次分阈值口径
# 解读——k50 池 top-10 名次分 ≥0.8 全过 θ（无阈直取），k10 池 θ.8 仅前 2 名。
NOTE_RECALL_ORDER = (
    "召回序直通 run：排序分数为召回池名次分（(k−名次)/k，单调降），"
    "输出序 = 召回池原序，nDCG 与 Spearman 反映召回池序质量；P/R 各表的"
    " θ 列按名次分阈值口径解读（k50 池前 10 名 ≥0.8 即无阈直取，k10 池"
    " θ.8 仅前 2 名）。")

# metrics.csv 长表列（报告重设计 schema v2：三节长表——grid / n_grid / ndcg；
# n_mult = N 倍数、lo/hi = 分级门（连续行为空）；Excel/后续分析消费）
_CSV_HEADER = ("section", "theta", "k", "n_mult", "lo", "hi", "metric",
               "macro", "ci_low", "ci_high", "random_baseline")

# report.json 口径版本（读侧按此容错：旧 schema 无新节 → 键缺失 → None 暂无）
_SCHEMA_VERSION = 2


def _grid_rows(grid) -> list[dict]:
    """ClosedReport.grid → report.json 格列表（CI 元组 → [lo, hi] 列表）。"""
    def _ci(value):
        return None if value is None else [value[0], value[1]]

    return [{"theta": gp.theta, "k": gp.k, "n_valid": gp.n_valid,
             "precision": gp.precision, "recall": gp.recall,
             "precision_ci": _ci(gp.precision_ci),
             "recall_ci": _ci(gp.recall_ci),
             "precision_random": gp.precision_random,
             "recall_random": gp.recall_random}
            for gp in grid]


def _n_grid_rows(grid) -> list[dict]:
    """ClosedReport.n_grid → report.json N×K 网格列表（同 CI 转换；口径
    统一 2026-12-02：P/R 双指标——与 θ×K 网格同形）。"""
    def _ci(value):
        return None if value is None else [value[0], value[1]]

    return [{"k": gp.k, "n": gp.n, "n_valid": gp.n_valid,
             "p": gp.p, "p_ci": _ci(gp.p_ci),
             "r": gp.r, "r_ci": _ci(gp.r_ci),
             "hits": gp.hits,
             "p_random": gp.p_random, "r_random": gp.r_random}
            for gp in grid]


def _ndcg_rows(points) -> list[dict]:
    """ClosedReport.ndcg_continuous / ndcg_graded → report.json 节列表。"""
    def _ci(value):
        return None if value is None else [value[0], value[1]]

    return [{"k": gp.k, "lo": gp.lo, "hi": gp.hi, "n_valid": gp.n_valid,
             "ndcg": gp.ndcg, "ndcg_ci": _ci(gp.ndcg_ci),
             "ndcg_random": gp.ndcg_random}
            for gp in points]


def _ndcg_section(closed) -> dict:
    """evaluate_closed 结果 → report.json「ndcg」节（连续 + 三档分级）。"""
    return {"continuous": _ndcg_rows(closed.ndcg_continuous),
            "graded": _ndcg_rows(closed.ndcg_graded)}


def _prior_ranking(gt: dict[str, dict[str, float]],
                   tag_universe: Sequence[str]
                   ) -> tuple[tuple[str, ...], dict[str, float]]:
    """先验序：tag_universe 按 gt 全影片均值降序（并列 tag_id 字典序）。

    均值用 gt **全表**（数据集全部影片，非仅选片/成功片——spec 决定清单
    #7：先验基线衡量「不看电影只看先验」能到哪）。按「有分的影片」取
    均值：genome 矩阵稠密无缺失，两种算法同数；稀疏 gt 里缺行 = 没评过
    ，不是「不相关」（None≠0 的均值版）。universe ⊆ gt 标签集，均值分母
    恒 ≥ 1。
    """
    means: dict[str, float] = {}
    for tag in tag_universe:
        values = [scores[tag] for scores in gt.values() if tag in scores]
        means[tag] = sum(values) / len(values) if values else 0.0
    order = tuple(sorted(tag_universe, key=lambda tag: (-means[tag], tag)))
    return order, means


def assemble_report(results: list[MovieResult],
                    gt: dict[str, dict[str, float]],
                    tag_universe: Sequence[str],
                    thetas: Sequence[float],
                    ks: Sequence[int],
                    ns: Sequence[int] = DEFAULT_NS,
                    pairs: Sequence[tuple[float, float]] = DEFAULT_PAIRS,
                    *, meta: dict) -> dict:
    """干跑结果 → report.json 结构（schema v2，前端 Task 7/8 契约）。

    样本构造（spec §5/§7 钉死）：每部 ok 片一条 ClosedSample——

    - `ranked` = 产出行中 tag_universe 内的条目，防御性再排
      (-sf, tag_id)（produced 本已排好，但本函数是公共入口，不信任输入序）；
      交集外产出条目剔除、计入 `sample_accounting.no_gt`（白给 precision /
      冤枉 recall 都不要）；失败片 produced 已清空，只进 failed_movies；
      内容级样本只收 target_type=="content" 实例行（缺键旧行按 content），
      同 tag 多 content 实例结构性不可能（content 实例键 =
      (tag_id, "content", asset_id) 唯一），无需代表制去重；
    - `relevance` = gt 影片向量限 tag_universe（空表 → evaluate_closed 记
      invalid，不进任何平均）；
    - `system_scores` = {tag_id: sf}（Spearman 里未产出的交集标签按 0 分
      补位）。

    先验基线（钉死）：先验序 = `_prior_ranking`，每部 ok 片用**同一
    ranked** 构造先验样本、同机制喂 `evaluate_closed`（含 N×K 网格与
    nDCG 节）——基线与系统吃完全相同的指标管线，节值才可比。

    schema v2 节（报告重设计 2026-12-01）：`schema`=2；θ×K 网格纯 P/R
    （nDCG 退役）；`n_grid` 三指标（P/R固k/R真值窗）；`ndcg`
    {continuous, graded}；`baselines.prior` 为 {grid, n_grid, ndcg} 三节
    同形 dict（旧 schema 是裸 grid 列表——读侧按键缺失容错）。

    banner / warning 语义：status != succeeded 或 done < total → 部分运行
    banner（取消/中止/缩量跑都不可与全量横比）；失败率（failed/total）
    > 10% → 小样本警示，否则 None。

    打标策略留痕（整库直选对照臂 2026-12-20）：`meta["config"]` 是
    `run_config.meta_config` 写出的生效值全集，其顶层 `strategy` 为
    "direct" 时返回字典多一个顶层键
    `strategy`（值为 direct，读侧据此显示说明）；多腿打分 run 与没有该
    留痕的旧 run（没有 config 键、config 不是字典、或字典里没有
    strategy）不带此键。策略只影响这一个键——指标计算不随策略分支。
    """
    universe = set(tag_universe)
    n_failed = sum(1 for r in results if not r.ok)
    no_gt = 0
    samples: list[ClosedSample] = []
    per_movie: list[dict] = []
    for result in results:
        if not result.ok:
            continue
        rows = [row for row in result.produced
                if row.get("tag_id") in universe
                and row.get("target_type", "content") == "content"]
        no_gt += len(result.produced) - len(rows)
        rows.sort(key=lambda row: (-float(row.get("sf", 0.0)),
                                   row["tag_id"]))
        system_scores = {row["tag_id"]: float(row.get("sf", 0.0))
                         for row in rows}
        relevance = {tag: score for tag, score
                     in gt.get(result.tt, {}).items() if tag in universe}
        samples.append(ClosedSample(
            ranked=tuple(row["tag_id"] for row in rows),
            relevance=relevance, system_scores=system_scores,
            label=result.tt))
        if relevance:  # 无交集影片 Spearman 算不出，不入 per_movie
            keys = sorted(relevance)
            per_movie.append({"tt": result.tt, "spearman": spearman(
                [system_scores.get(tag, 0.0) for tag in keys],
                [relevance[tag] for tag in keys])})
    closed = evaluate_closed(samples, thetas, ks, ns, pairs)

    prior_ranked, prior_means = _prior_ranking(gt, tag_universe)
    prior_closed = evaluate_closed(
        [ClosedSample(ranked=prior_ranked, relevance=s.relevance,
                      system_scores={tag: prior_means[tag]
                                     for tag in s.relevance},
                      label=s.label)
         for s in samples], thetas, ks, ns, pairs)

    total = meta.get("total")
    if not isinstance(total, int):
        total = len(results)
    done = meta.get("done")
    if not isinstance(done, int):
        done = len(results)
    banner = (None
              if meta.get("status") == "succeeded" and done >= total
              else BANNER_PARTIAL)
    warning = None
    if total and n_failed / total > 0.1:
        warning = (f"失败率 {n_failed / total:.0%}（{n_failed}/{total}）超过"
                   " 10%：成功样本少，指标波动大，勿单独引用；失败影片见"
                   " failed_movies")
    report = {
        "schema": _SCHEMA_VERSION,
        "banner": banner,
        "sample_accounting": {"total": total, "ok": len(samples),
                              "failed": n_failed,
                              "invalid": closed.n_invalid, "no_gt": no_gt},
        "grid": _grid_rows(closed.grid),
        "n_grid": _n_grid_rows(closed.n_grid),
        "ndcg": _ndcg_section(closed),
        "baselines": {"prior": {
            "grid": _grid_rows(prior_closed.grid),
            "n_grid": _n_grid_rows(prior_closed.n_grid),
            "ndcg": _ndcg_section(prior_closed),
        }},
        "coverage": {"min": closed.coverage_min,
                     "median": closed.coverage_median,
                     "max": closed.coverage_max,
                     "values": closed.coverage},
        "spearman": {"macro": closed.spearman_macro, "per_movie": per_movie},
        "failed_movies": [{"tt": r.tt, "error": r.error}
                          for r in results if not r.ok],
        "warning": warning,
        "calibre": {
            "llm_model": meta.get("llm_model", ""),
            "embedding_model": meta.get("embedding_model", ""),
            "prompt_version": (meta.get("prompt") or {}).get("version"),
            "input_modality": meta.get("input_modality"),
            "library_version": (meta.get("library") or {}).get("version"),
            "dataset_id": (meta.get("dataset") or {}).get("id"),
            "gt_sha8": (meta.get("dataset") or {}).get("gt_sha8"),
        },
        "note": NOTE_SILVER,
    }
    # 只在整库直选 run 上加 strategy 键（docstring「打标策略留痕」）；
    # config 不是字典时按无留痕处理，不抛异常。字面量而非
    # run_config.STRATEGY_DIRECT：后者会把整个 generation 包拖进报告层
    # 的 import 图（仅为一个字符串），分层红线只禁 fastapi 但依赖面越窄越好
    config = meta.get("config")
    if isinstance(config, dict) and config.get("strategy") == "direct":
        report["strategy"] = "direct"
    # 召回序直通 run（ranking.strategies 含 recall_order）：说明行留痕。
    # 字面量判定，同上不 import generation 包（分层红线）。触发面=实际
    # 使用（direct run 不执行排序，不出说明行）；ranking 子组非 dict
    # （手工改/外来 meta）按无留痕处理——docstring「不抛异常」契约。
    ranking_cfg = (config.get("ranking")
                   if isinstance(config, dict) else None)
    if (isinstance(ranking_cfg, dict) and config.get("strategy") != "direct"
            and any(s.get("type") == "recall_order"
                    for s in (ranking_cfg.get("strategies") or [])
                    if isinstance(s, dict))):
        report["ranking_passthrough"] = True
    return report


def _fmt(value) -> str:
    """md 数值格：None → 暂无（None≠0 纪律的报表侧），浮点保留三位。"""
    return "暂无" if value is None else f"{value:.3f}"


def _fmt_ci(ci) -> str:
    """md 置信区间格：[lo, hi]；None → 暂无。"""
    return "暂无" if not ci else f"[{ci[0]:.3f}, {ci[1]:.3f}]"


def _fmt_cal(value) -> str:
    """md 口径格：None / 空串 → 暂无，其余原样。"""
    return "暂无" if value is None or value == "" else str(value)


def _fmt_version(value) -> str:
    """md 版本格（口径一栏的 prompt 版本）：整数版本前加「v」（多腿打分
    run 的版本是整数，显示 v7）；其余原样——字符串版本自带标识（整库直选
    run 的 direct-1，不显示成 vdirect-1），None / 空串 → 暂无。bool 是
    int 的子类，不算整数版本。
    """
    label = _fmt_cal(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return f"v{label}"
    return label


# 消融档位（2027-01）的中文展示名；老 run / null → None（_fmt_cal → 暂无）
_MODALITY_LABEL = {
    "plot": "剧情",
    "plot_dialogue": "剧情+台词",
    "plot_dialogue_frame": "剧情+台词+关键帧",
}


def _modality_label(value) -> str | None:
    """档位值 → 中文标签（未知值原样透传，老 run None → None）。"""
    return _MODALITY_LABEL.get(value, value)


def render_report_md(report: dict) -> str:
    """report dict → 人读 markdown（report.md，与 report.json 同数据）。

    头部固定渲染 banner / warning（部分口径不藏在正文里）与口径三件套
    （calibre）+ 银标准警示（note）；整库直选 run（顶层 `strategy` 为
    direct）在 banner / warning 之后加一行说明（`NOTE_DIRECT`）；schema
    v2 节序：θ×K 网格（P/R）、N×K 网格（P/R固k/R真值窗）、nDCG 节
    （连续+三档）、先验基线三表，覆盖率/Spearman/失败清单各一节。None
    一律「暂无」。口径一栏的 prompt 版本经 `_fmt_version`（整数前加
    「v」，其余原样）。
    """
    lines: list[str] = ["# 闭环排序评测报告", ""]
    if report.get("banner"):
        lines += [f"> ⚠ {report['banner']}", ""]
    if report.get("warning"):
        lines += [f"> ⚠ {report['warning']}", ""]
    if report.get("strategy") == "direct":
        lines += [f"> ℹ {NOTE_DIRECT}", ""]
    if report.get("ranking_passthrough"):
        lines += [f"> ℹ {NOTE_RECALL_ORDER}", ""]
    acc = report["sample_accounting"]
    lines += [
        (f"样本核算：共 {acc['total']} 部——成功 {acc['ok']}、失败"
         f" {acc['failed']}、无交集不可评 {acc['invalid']}；产出行落在"
         f" 库∩gt 交集外 {acc['no_gt']} 条（不计分只计数）。"),
        "",
        "## θ×K 网格（宏平均 ± 95% 自举 CI）",
        "",
        "| θ | K | n | P@K | R@K | 随机P | 随机R |",
        "|---|---|---|---|---|---|---|",
    ]
    for g in report["grid"]:
        lines.append(
            f"| {g['theta']} | {g['k']} | {g['n_valid']} | "
            f"{_fmt(g['precision'])} {_fmt_ci(g['precision_ci'])} | "
            f"{_fmt(g['recall'])} {_fmt_ci(g['recall_ci'])} | "
            f"{_fmt(g['precision_random'])} | {_fmt(g['recall_random'])} |")
    lines += [
        "",
        "## N×K 网格（名次窗 P/R ± 95% 自举 CI）",
        "",
        "| K | N | n | P | R | 随机P | 随机R |",
        "|---|---|---|---|---|---|---|",
    ]
    for g in report.get("n_grid") or []:
        lines.append(
            f"| {g['k']} | {g['n']} | {g['n_valid']} | "
            f"{_fmt(g['p'])} {_fmt_ci(g['p_ci'])} | "
            f"{_fmt(g['r'])} {_fmt_ci(g['r_ci'])} | "
            f"{_fmt(g['p_random'])} | {_fmt(g['r_random'])} |")
    lines += [
        "",
        "> 口径统一（2026-12-02）：与 θ×K 网格同形（relevant set = 名次窗）"
        "——P = 交集/K（固定分母）、R = 交集/实际窗大小（真值数量，稠密 gt"
        " 下 = 交集/(N·K)）。(K=20, N=3) 真值窗 = top-60/83（宇宙 72%），"
        "解释力弱；论文引用口径建议 N≤2。",
        "",
        "## nDCG（连续增益）",
        "",
        "| K | n | nDCG | 随机 |",
        "|---|---|---|---|",
    ]
    for g in (report.get("ndcg") or {}).get("continuous") or []:
        lines.append(
            f"| {g['k']} | {g['n_valid']} | "
            f"{_fmt(g['ndcg'])} {_fmt_ci(g['ndcg_ci'])} | "
            f"{_fmt(g['ndcg_random'])} |")
    lines += [
        "",
        "## nDCG（三档分级 θ1/θ2）",
        "",
        "| θ1 | θ2 | K | n | nDCG | 随机 |",
        "|---|---|---|---|---|---|",
    ]
    for g in (report.get("ndcg") or {}).get("graded") or []:
        lines.append(
            f"| {g['lo']} | {g['hi']} | {g['k']} | {g['n_valid']} | "
            f"{_fmt(g['ndcg'])} {_fmt_ci(g['ndcg_ci'])} | "
            f"{_fmt(g['ndcg_random'])} |")
    prior = report.get("baselines", {}).get("prior") or {}
    lines += [
        "",
        "## 先验基线（tag_universe 按 gt 全影片均值降序，同机制并排）",
        "",
        "| θ | K | n | P@K | R@K |",
        "|---|---|---|---|---|",
    ]
    for g in prior.get("grid") or []:
        lines.append(
            f"| {g['theta']} | {g['k']} | {g['n_valid']} | "
            f"{_fmt(g['precision'])} | {_fmt(g['recall'])} |")
    lines += [
        "",
        "| K | N | P | R |",
        "|---|---|---|---|",
    ]
    for g in prior.get("n_grid") or []:
        lines.append(
            f"| {g['k']} | {g['n']} | "
            f"{_fmt(g['p'])} | {_fmt(g['r'])} |")
    lines += [
        "",
        "| θ1 | θ2 | K | nDCG |",
        "|---|---|---|---|",
    ]
    for g in (prior.get("ndcg") or {}).get("graded") or []:
        lines.append(
            f"| {g['lo']} | {g['hi']} | {g['k']} | {_fmt(g['ndcg'])} |")
    coverage = report["coverage"]
    lines += [
        "",
        "## 覆盖率（产出行数 / 交集标签数）",
        "",
        (f"- min {_fmt(coverage['min'])} / 中位 {_fmt(coverage['median'])}"
         f" / max {_fmt(coverage['max'])}"
         f"（{len(coverage['values'])} 部有交集）——R@K 上限被产出行数封顶，"
         "读召回必须同读覆盖率。"),
        "",
        "## Spearman 秩相关（系统分 vs gt 分，未产出交集标签按 0 分补位）",
        "",
        f"- 宏平均：{_fmt(report['spearman']['macro'])}",
        "",
        "| tt | Spearman |",
        "|---|---|",
    ]
    for row in report["spearman"]["per_movie"]:
        lines.append(f"| {row['tt']} | {_fmt(row['spearman'])} |")
    if report["failed_movies"]:
        lines += ["", f"## 失败影片（{len(report['failed_movies'])} 部）", "",
                  "| tt | 错误 |", "|---|---|"]
        for row in report["failed_movies"]:
            lines.append(f"| {row['tt']} | {row['error']} |")
    cal = report["calibre"]
    lines += [
        "",
        "## 口径",
        "",
        (f"- LLM `{_fmt_cal(cal['llm_model'])}`；嵌入"
         f" `{_fmt_cal(cal['embedding_model'])}`；prompt"
         f" {_fmt_version(cal['prompt_version'])}；输入档位"
         f" {_fmt_cal(_modality_label(cal['input_modality']))}；标签库"
         f" v{_fmt_cal(cal['library_version'])}"),
        (f"- 数据集 `{_fmt_cal(cal['dataset_id'])}`（gt sha8"
         f" `{_fmt_cal(cal['gt_sha8'])}`）"),
        "",
        f"> {report['note']}",
        "",
    ]
    return "\n".join(lines)


def write_report(run_dir: Path, report: dict) -> None:
    """报告三件套落盘：report.json / report.md / metrics.csv。

    schema v2 长表行 `section,theta,k,n_mult,lo,hi,metric,macro,ci_low,
    ci_high,random_baseline`——grid 节（precision/recall）、n_grid 节
    （p/r_fixk/r_gtwin）、ndcg 节（连续行 lo/hi 空 + 分级行带 lo/hi）；
    None → 空格。写序在 meta/raw 之后（worker 终态序）；读侧（history）
    对缺失/截断的 report.json 容错。
    """

    def _cell(value) -> str:
        return "" if value is None else str(value)

    def _ci_cells(ci) -> tuple[str, str]:
        return ("", "") if not ci else (str(ci[0]), str(ci[1]))

    _dump_json(run_dir / "report.json", report)
    (run_dir / "report.md").write_text(render_report_md(report),
                                       encoding="utf-8")
    with open(run_dir / "metrics.csv", "w", encoding="utf-8",
              newline="") as f:
        writer = csv.writer(f)
        writer.writerow(_CSV_HEADER)
        for g in report["grid"]:
            for metric, random_key in (("precision", "precision_random"),
                                       ("recall", "recall_random")):
                ci = g.get(f"{metric}_ci")
                lo, hi = _ci_cells(ci)
                writer.writerow(["grid", g["theta"], g["k"], "", "", "",
                                 metric, _cell(g[metric]), lo, hi,
                                 _cell(g.get(random_key))])
        for g in report.get("n_grid") or []:
            for metric, random_key in (("p", "p_random"),
                                       ("r", "r_random")):
                ci = g.get(f"{metric}_ci")
                lo, hi = _ci_cells(ci)
                writer.writerow(["n_grid", "", g["k"], g["n"], "", "",
                                 metric, _cell(g[metric]), lo, hi,
                                 _cell(g.get(random_key))])
        ndcg = report.get("ndcg") or {}
        for kind, rows_key in (("continuous", "continuous"),
                               ("graded", "graded")):
            for g in ndcg.get(rows_key) or []:
                ci = g.get("ndcg_ci")
                lo, hi = _ci_cells(ci)
                writer.writerow(["ndcg", "", g["k"], "",
                                 _cell(g.get("lo")), _cell(g.get("hi")),
                                 "ndcg", _cell(g["ndcg"]), lo, hi,
                                 _cell(g.get("ndcg_random"))])
