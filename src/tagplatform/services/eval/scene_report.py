"""场景级闭环评测报告：样本构造 → θ×K 网格打分 → report.json / report.md / metrics.csv。

为什么需要这个模块
==================

场景级 GT（四列 movieId,sceneId,tagId,relevance）把闭环评测单元从「影片」
下沉为「影片 × 场景」（scene-level-closed-eval spec §4）：系统对每个 GT
场景独立打 Top 2 标签，指标要回答的是「单场景内排得准不准」，主指标
P@2/R@2/nDCG@2/HitRate@2。内容级报告（report.py + closed_ranking.py）的
样本以影片为单位、θ×K 网格配 N×K 名次窗——名次窗对「每场景 Top 2」没有
意义（候选池只有 2 条），影片级聚合也会把「哪个场景没打准」抹平。所以
样本构造、计分与聚合在这里独立成模块（不走 ClosedSample/evaluate_closed，
那是内容级 θ×K + N×K 口径），与内容级共享的只有 ranking 原语与落盘/
文案常量。

口径纪律
========

- **实例级计分**：同标签跨场景不去重、不做同标签代表制
  （movie_breakdown._scoring 的代表制绝不用于场景样本）；每场景 P@2
  固定分母 2（短产出罚分，`precision_at_k` 同款）；
- **None≠0**：某 θ 下无有效场景（相关集全空）→ 该格四值 None 且
  n_valid=0，与「得 0 分」严格区分；no_output（GT 非空、产出空）是
  「测出来的 0 分」，四值自然 0.0 参与平均、进 valid 不进 invalid；
- **双宏平均**：主口径 = 场景直平均（每场景权重相同，grid）；辅助口径
  `macro_movie` = 场景值按片分组先片内均值、再跨片均值（观察单片场景
  数是否主导结果，spec §4.4）；
- **基线只进报告**：随机基线 = `random_precision_recall` 解析期望
  （E[P]=r/n、E[R]=min(k,n)/n，不采样可复现）；先验基线 = 场景 GT 全表
  标签均值降序、每场景取全局 Top 2，与系统同管线计分——两者都是参照行
  （禁先验纪律：数据集统计量不入系统侧）。

分层红线：本层不 import fastapi（设计文档 §9.4）；MovieResult 以类型
标注消费（TYPE_CHECKING 引用，运行时零反向依赖 service）；`_dump_json` /
`NOTE_SILVER` / `BANNER_PARTIAL` 从 report.py import（不复制）——脚本与
未来离线工具可独立复用（与 closed_ranking.py §9.4 同款约束）。
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Sequence

from tagplatform.services.eval.closed_ranking import random_precision_recall
from tagplatform.services.eval.ranking import (
    bootstrap_ci,
    hit_rate_at_k,
    macro_average,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
)
from tagplatform.services.eval.report import (
    BANNER_PARTIAL,
    NOTE_SILVER,
    _dump_json,
)

if TYPE_CHECKING:
    from tagplatform.services.eval.service import MovieResult

__all__ = [
    "SCENE_KS",
    "SCENE_PRIMARY_K",
    "SCENE_PRIMARY_THETA",
    "SCENE_SCHEMA_VERSION",
    "SCENE_THETAS",
    "SCENE_TOP_K",
    "SceneSample",
    "assemble_scene_report",
    "render_scene_report_md",
    "write_scene_report",
]

# ---------------------------------------------------------------- 常量

# report.json 口径版本（schema 3：场景级独立 schema，不与内容级 schema 2 混排）
SCENE_SCHEMA_VERSION = 3
# 相关门槛网格（分级 GT 主看 0.8、辅助 0.5；0/1 GT 主看 1——0/1 下 0.8 与
# 1 的相关集相同，两行格值一致）
SCENE_THETAS: tuple[float, ...] = (0.5, 0.8, 1.0)
# 截断位置网格（主 K=2 = 产品口径每场景 Top 2；K=1 诊断「Top 1 就对」）
SCENE_KS: tuple[int, ...] = (1, 2)
# 每场景产出入样上限（产品口径：anchor_top_select 每场景 Top 2——超产
# 截断与 k 网格无关，k>2 的诊断格按短产出罚分语义计）
SCENE_TOP_K = 2
# macro_movie 辅助口径的取格（主格：分级 GT 主门槛 0.8 × 主 K=2；0/1 GT
# 下 θ=0.8 与 θ=1.0 相关集相同，主格对两种 GT 形制都有定义；调用方网格
# 不含主格时四值 None——宁缺勿假）
SCENE_PRIMARY_THETA = 0.8
SCENE_PRIMARY_K = 2

# 网格四指标（grid 行、macro_movie、metrics.csv 行序共用）
_SCENE_METRICS = ("precision", "recall", "ndcg", "hit_rate")
# metrics.csv 长表列（spec §4.6：section ∈ {scene, prior}；random_baseline
# 仅 scene 行填解析随机值——nDCG/HitRate 无解析式留空）
_CSV_HEADER = ("section", "theta", "k", "metric", "macro", "ci_low",
               "ci_high", "random_baseline")


# ---------------------------------------------------------------- 样本构造

@dataclass(frozen=True)
class SceneSample:
    """一条场景评测样本：该场景的系统产出排序 + 场景 GT 相关度表。

    - `ranked`：系统给该场景打出的 tag_id，**按系统分从高到低**，至多
      `SCENE_TOP_K` 条（产品口径每场景 Top 2）；
    - `relevance`：场景 GT 向量 ∩ 标签库（`{tag_id: gt 分}`）——空表表示
      该场景 GT 全在库外（invalid，不进任何平均，只进核算）；
    - `label`：仅用于输出的样本标识 `"{tt}:{scene_id}"`——每个计分样本
      可追溯到 (movieId, sceneId)。
    """

    tt: str
    scene_id: str
    ranked: tuple[str, ...]
    relevance: dict[str, float]
    label: str


def _scene_samples(results: list[MovieResult],
                   scene_gt: dict[str, dict[str, dict[str, float]]],
                   universe: set[str]) -> tuple[list[SceneSample], dict]:
    """ok 片 × 该片 GT 场景 → 计分样本 + 场景核算（不进平均的单独计数）。

    - `ranked` = produced 行中 `target_type=="scene"` 且
      `target_id==scene_id` 且 tag_id 在库内的条目，防御性排
      `(-sf, tag_id)`（produced 本已排好，但本函数是公共入口，不信任输入
      序）后取前 `SCENE_TOP_K`；非 GT 场景的产出行不参与任何样本（评测
      过滤后恒为零产出，即便出现也不计分）；
    - `relevance` = 场景 GT 向量 ∩ universe（空 → invalid，不进平均）；
    - 跨场景不去重、不做同标签代表制——场景计分是实例级；
    - no_output（GT 非空、入库产出为空）进 valid 且记 no_output。

    核算口径：`total` = 已处理影片（ok+失败）的 GT 场景数；`failed_scenes`
    = 失败片的 GT 场景数（不进 valid/invalid）——恒等式
    valid + invalid + failed_scenes = total；部分 run 未启动影片的场景
    不在核算内（banner 已声明部分口径）。样本按 (tt, scene_id) 排序：
    bootstrap 种子固定、样本序影响重采样序列，排序使同输入同 CI（完成序
    不该进指标）。
    """
    samples: list[SceneSample] = []
    scenes_total = failed_scenes = valid = invalid = no_output = 0
    for result in results:
        scenes = scene_gt.get(result.tt, {})
        scenes_total += len(scenes)
        if not result.ok:
            failed_scenes += len(scenes)
            continue
        for scene_id, tags in scenes.items():
            relevance = {tag: score for tag, score in tags.items()
                         if tag in universe}
            if not relevance:
                invalid += 1
                continue
            rows = [row for row in result.produced
                    if row.get("tag_id") in universe
                    and row.get("target_type") == "scene"
                    and row.get("target_id") == scene_id]
            rows.sort(key=lambda row: (-float(row.get("sf", 0.0)),
                                       row["tag_id"]))
            ranked = tuple(row["tag_id"] for row in rows[:SCENE_TOP_K])
            if not ranked:
                no_output += 1
            valid += 1
            samples.append(SceneSample(
                tt=result.tt, scene_id=scene_id, ranked=ranked,
                relevance=relevance, label=f"{result.tt}:{scene_id}"))
    samples.sort(key=lambda s: (s.tt, s.scene_id))
    accounting = {"total": scenes_total, "valid": valid, "invalid": invalid,
                  "no_output": no_output, "failed_scenes": failed_scenes}
    return samples, accounting


# ---------------------------------------------------------------- 网格计分

def _cell_values(samples: list[SceneSample], theta: float,
                 k: int) -> tuple[list[SceneSample], dict, list]:
    """某（θ, k）格的逐场景四指标值 + 解析随机值（只对 valid_θ 场景）。

    `valid_θ` = 存在 ≥θ 相关标签的场景（该 θ 下相关集全空的场景不进该格
    平均）；no_output 场景四值自然 0.0 参与平均（零产出是测出来的 0 分）。
    nDCG 用原分增益（分级 GT 的 0.5/0.8 原分进增益，区分 Top 1 与 Top 2
    的排序质量）。`random_precision_recall` 只依赖 (n=|relevance|,
    r=#≥θ, k)，与 ranked 无关——系统/先验两条管线的随机值同源。
    """
    valid = [s for s in samples
             if any(v >= theta for v in s.relevance.values())]
    values = {
        "precision": [precision_at_k(s.ranked, s.relevance, k,
                                     relevant_grade=theta) for s in valid],
        "recall": [recall_at_k(s.ranked, s.relevance, k,
                               relevant_grade=theta) for s in valid],
        "ndcg": [ndcg_at_k(s.ranked, s.relevance, k) for s in valid],
        "hit_rate": [hit_rate_at_k(s.ranked, s.relevance, k,
                                   relevant_grade=theta) for s in valid],
    }
    randoms = [random_precision_recall(
        len(s.relevance),
        sum(1 for v in s.relevance.values() if v >= theta), k)
        for s in valid]
    return valid, values, randoms


def _movie_means(valid: list[SceneSample], values: dict) -> dict:
    """辅助口径：场景值按片分组先片内均值、再跨片均值（spec §4.4）。

    片内无该 θ 有效场景的影片不进跨片平均（片均值 None≠0，不占位）。
    """
    out = {}
    for metric, vals in values.items():
        by_movie: dict[str, list[float]] = {}
        for sample, value in zip(valid, vals):
            by_movie.setdefault(sample.tt, []).append(value)
        means = [macro_average(vs) for vs in by_movie.values()]
        out[metric] = macro_average([m for m in means if m is not None])
    return out


def _grid_rows(samples: list[SceneSample], thetas: Sequence[float],
               ks: Sequence[int]) -> tuple[list[dict], dict]:
    """θ×K 网格行（θ 循环在外 k 在内）+ 主格片内均值（macro_movie 取数）。

    格值为 None 表示该 θ 下无有效场景（None≠0）；`*_ci` 为逐场景值的
    百分位自举置信区间（复用 ranking 默认 n_boot/seed）；`*_random` 为
    逐场景解析随机基线（`random_precision_recall`）的宏平均。
    """
    rows: list[dict] = []
    movie_macro = None

    def _ci(value):
        return None if value is None else [value[0], value[1]]

    for theta in thetas:
        for k in ks:
            valid, values, randoms = _cell_values(samples, theta, k)
            rows.append({
                "theta": theta, "k": k, "n_valid": len(valid),
                "precision": macro_average(values["precision"]),
                "recall": macro_average(values["recall"]),
                "ndcg": macro_average(values["ndcg"]),
                "hit_rate": macro_average(values["hit_rate"]),
                "precision_ci": _ci(bootstrap_ci(values["precision"])),
                "recall_ci": _ci(bootstrap_ci(values["recall"])),
                "ndcg_ci": _ci(bootstrap_ci(values["ndcg"])),
                "hit_rate_ci": _ci(bootstrap_ci(values["hit_rate"])),
                "precision_random": macro_average([p for p, _ in randoms]),
                "recall_random": macro_average([r for _, r in randoms]),
            })
            if theta == SCENE_PRIMARY_THETA and k == SCENE_PRIMARY_K:
                movie_macro = _movie_means(valid, values)
    return rows, (movie_macro if movie_macro is not None
                  else {metric: None for metric in _SCENE_METRICS})


# ---------------------------------------------------------------- 基线

def _prior_ranking(scene_gt: dict[str, dict[str, dict[str, float]]],
                   universe: set[str]) -> tuple[str, ...]:
    """先验序：场景 GT 全表标签均值降序（并列 tag_id 字典序）。

    均值用 gt **全表**（数据集全部影片/场景，非仅选片/成功片——与内容级
    `_prior_ranking` 同款拍板：先验基线衡量「不看电影只看先验」能到哪）。
    按「有分的场景」取均值：稀疏 gt 里缺行 = 没评过，不是「不相关」
    （缺行不计入均值分母；universe 外标签不入序）。
    """
    means: dict[str, float] = {}
    for tag in universe:
        values = [tags[tag] for scenes in scene_gt.values()
                  for tags in scenes.values() if tag in tags]
        means[tag] = sum(values) / len(values) if values else 0.0
    return tuple(sorted(universe, key=lambda tag: (-means[tag], tag)))


def _random_rows(grid: list[dict]) -> list[dict]:
    """随机基线行（与 grid 同 θ×K 同形）：P/R = 逐场景解析期望宏平均
    （只依赖 relevance/θ/k，与 ranked 无关）；nDCG/HitRate 无解析式 →
    None（None≠0）；`*_random` 镜像同值（随机基线的随机基线是它自己）。"""
    return [{**row, "precision": row["precision_random"],
             "recall": row["recall_random"],
             "ndcg": None, "hit_rate": None,
             "precision_ci": None, "recall_ci": None,
             "ndcg_ci": None, "hit_rate_ci": None}
            for row in grid]


# ---------------------------------------------------------------- 报告组装

def assemble_scene_report(results: list[MovieResult],
                          scene_gt: dict[str, dict[str, dict[str, float]]],
                          tag_universe: Sequence[str],
                          *,
                          thetas: Sequence[float] = SCENE_THETAS,
                          ks: Sequence[int] = SCENE_KS,
                          meta: dict) -> dict:
    """干跑结果 × 场景 GT → report.json 结构（schema 3，spec §4.6 + CI 扩展）。

    样本构造 / 计分 / 双宏平均 / 基线 / 核算口径见各 helper 与模块
    docstring——本函数只做装配：系统与先验两条管线喂同一套
    `_grid_rows`（基线与系统吃完全相同的指标管线，格值才可比）。

    banner / warning 语义与内容级一致：status != succeeded 或
    done < total → 部分运行 banner（取消/中止/缩量跑都不可与全量横比）；
    失败率（failed/movies total）> 10% → 小样本警示，否则 None。
    `calibre` 字段与内容级同款（口径三件套随报告落盘，跨 run 可归因）。
    """
    universe = set(tag_universe)
    samples, scenes_acc = _scene_samples(results, scene_gt, universe)
    grid, movie_macro = _grid_rows(samples, thetas, ks)

    prior_ranked = _prior_ranking(scene_gt, universe)
    prior_samples = [SceneSample(tt=s.tt, scene_id=s.scene_id,
                                 ranked=prior_ranked[:SCENE_TOP_K],
                                 relevance=s.relevance, label=s.label)
                     for s in samples]
    prior_grid, _ = _grid_rows(prior_samples, thetas, ks)

    movies_total = meta.get("total")
    if not isinstance(movies_total, int):
        movies_total = len(results)
    done = meta.get("done")
    if not isinstance(done, int):
        done = len(results)
    n_ok = sum(1 for r in results if r.ok)
    n_failed = len(results) - n_ok
    banner = (None
              if meta.get("status") == "succeeded" and done >= movies_total
              else BANNER_PARTIAL)
    warning = None
    if movies_total and n_failed / movies_total > 0.1:
        warning = (f"失败率 {n_failed / movies_total:.0%}（{n_failed}/"
                   f"{movies_total}）超过 10%：成功样本少，指标波动大，勿"
                   "单独引用；失败影片见 failed_movies")
    return {
        "schema": SCENE_SCHEMA_VERSION,
        "evaluation_scope": "scene",
        "banner": banner,
        "warning": warning,
        "sample_accounting": {
            "movies": {"total": movies_total, "ok": n_ok,
                       "failed": n_failed},
            "scenes": scenes_acc,
        },
        "grid": grid,
        "macro_movie": movie_macro,
        "baselines": {"random": _random_rows(grid), "prior": prior_grid},
        "failed_movies": [{"tt": r.tt, "error": r.error}
                          for r in results if not r.ok],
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


# ---------------------------------------------------------------- md 渲染

def _fmt(value) -> str:
    """md 数值格：None → 暂无（None≠0 纪律的报表侧），浮点保留三位。"""
    return "暂无" if value is None else f"{value:.3f}"


def _fmt_ci(ci) -> str:
    """md 置信区间格：[lo, hi]；None → 暂无。"""
    return "暂无" if not ci else f"[{ci[0]:.3f}, {ci[1]:.3f}]"


def _fmt_cal(value) -> str:
    """md 口径格：None / 空串 → 暂无，其余原样。"""
    return "暂无" if value is None or value == "" else str(value)


def render_scene_report_md(report: dict) -> str:
    """report dict → 人读 markdown（report.md，与 report.json 同数据）。

    头部固定渲染 banner / warning（部分口径不藏在正文里）与样本核算 +
    银标准警示（note）；节序：θ×K 网格（四指标 ± CI）、双宏平均对照、
    随机/先验基线表、失败清单、口径。None 一律「暂无」。
    """
    lines: list[str] = ["# 场景级闭环评测报告", ""]
    if report.get("banner"):
        lines += [f"> ⚠ {report['banner']}", ""]
    if report.get("warning"):
        lines += [f"> ⚠ {report['warning']}", ""]
    movies = report["sample_accounting"]["movies"]
    scenes = report["sample_accounting"]["scenes"]
    lines += [
        (f"样本核算：影片共 {movies['total']} 部——成功 {movies['ok']}、"
         f"失败 {movies['failed']}；场景共 {scenes['total']} 个——有效 "
         f"{scenes['valid']}、无交集不可评 {scenes['invalid']}、零产出 "
         f"{scenes['no_output']}、失败片场景 {scenes['failed_scenes']}。"),
        "",
        "## θ×K 网格（场景宏平均 ± 95% 自举 CI）",
        "",
        "| θ | K | n | P@K | R@K | nDCG@K | HitRate@K | 随机P | 随机R |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for g in report["grid"]:
        lines.append(
            f"| {g['theta']} | {g['k']} | {g['n_valid']} | "
            f"{_fmt(g['precision'])} {_fmt_ci(g['precision_ci'])} | "
            f"{_fmt(g['recall'])} {_fmt_ci(g['recall_ci'])} | "
            f"{_fmt(g['ndcg'])} {_fmt_ci(g['ndcg_ci'])} | "
            f"{_fmt(g['hit_rate'])} {_fmt_ci(g['hit_rate_ci'])} | "
            f"{_fmt(g['precision_random'])} | {_fmt(g['recall_random'])} |")
    mm = report["macro_movie"]
    primary = next((g for g in report["grid"]
                    if g["theta"] == SCENE_PRIMARY_THETA
                    and g["k"] == SCENE_PRIMARY_K), None)
    lines += [
        "",
        f"## 双宏平均对照（主格 θ={SCENE_PRIMARY_THETA}、"
        f"K={SCENE_PRIMARY_K}）",
        "",
        "| 口径 | P@K | R@K | nDCG@K | HitRate@K |",
        "|---|---|---|---|---|",
    ]
    if primary:
        lines.append(
            f"| 场景直平均（主口径，每场景权重相同）| "
            f"{_fmt(primary['precision'])} | {_fmt(primary['recall'])} | "
            f"{_fmt(primary['ndcg'])} | {_fmt(primary['hit_rate'])} |")
    else:
        lines.append("| 场景直平均（主口径，每场景权重相同）| 暂无 | 暂无 "
                     "| 暂无 | 暂无 |")
    lines.append(
        f"| 片内均值→跨片均值（观察单片场景数是否主导）| "
        f"{_fmt(mm['precision'])} | {_fmt(mm['recall'])} | "
        f"{_fmt(mm['ndcg'])} | {_fmt(mm['hit_rate'])} |")
    lines += [
        "",
        "## 随机基线（不放回均匀抽 k 个的解析期望，不采样）",
        "",
        "| θ | K | n | 随机P | 随机R |",
        "|---|---|---|---|---|",
    ]
    for g in report["baselines"]["random"]:
        lines.append(
            f"| {g['theta']} | {g['k']} | {g['n_valid']} | "
            f"{_fmt(g['precision'])} | {_fmt(g['recall'])} |")
    lines += [
        "",
        "## 先验基线（场景 GT 全表标签均值降序，每场景取全局 Top 2，"
        "同管线计分）",
        "",
        "| θ | K | n | P@K | R@K | nDCG@K | HitRate@K |",
        "|---|---|---|---|---|---|---|",
    ]
    for g in report["baselines"]["prior"]:
        lines.append(
            f"| {g['theta']} | {g['k']} | {g['n_valid']} | "
            f"{_fmt(g['precision'])} | {_fmt(g['recall'])} | "
            f"{_fmt(g['ndcg'])} | {_fmt(g['hit_rate'])} |")
    if report["failed_movies"]:
        lines += ["", f"## 失败影片（{len(report['failed_movies'])} 部）",
                  "", "| tt | 错误 |", "|---|---|"]
        for row in report["failed_movies"]:
            lines.append(f"| {row['tt']} | {row['error']} |")
    cal = report["calibre"]
    lines += [
        "",
        "## 口径",
        "",
        (f"- LLM `{_fmt_cal(cal['llm_model'])}`；嵌入"
         f" `{_fmt_cal(cal['embedding_model'])}`；prompt"
         f" v{_fmt_cal(cal['prompt_version'])}；输入档位"
         f" {_fmt_cal(cal['input_modality'])}；标签库"
         f" v{_fmt_cal(cal['library_version'])}"),
        (f"- 数据集 `{_fmt_cal(cal['dataset_id'])}`（gt sha8"
         f" `{_fmt_cal(cal['gt_sha8'])}`）"),
        "",
        f"> {report['note']}",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- 落盘

def write_scene_report(run_dir: Path, report: dict) -> None:
    """场景报告三件套落盘：report.json / report.md / metrics.csv。

    与内容级 `write_report` 同构（写序在 meta/raw 之后由 worker 调用；
    报告层只读写文件，DB 零写入）。metrics.csv 长表 section ∈
    {scene, prior}：grid 四指标行（random_baseline 填解析随机值——
    nDCG/HitRate 无解析式留空）+ 先验基线四指标行（random_baseline 空）；
    None → 空格。
    """

    def _cell(value) -> str:
        return "" if value is None else str(value)

    def _ci_cells(ci) -> tuple[str, str]:
        return ("", "") if not ci else (str(ci[0]), str(ci[1]))

    _dump_json(run_dir / "report.json", report)
    (run_dir / "report.md").write_text(render_scene_report_md(report),
                                       encoding="utf-8")
    with open(run_dir / "metrics.csv", "w", encoding="utf-8",
              newline="") as f:
        writer = csv.writer(f)
        writer.writerow(_CSV_HEADER)
        for section, rows, with_random in (
                ("scene", report["grid"], True),
                ("prior", (report.get("baselines") or {}).get("prior")
                 or [], False)):
            for g in rows:
                for metric in _SCENE_METRICS:
                    lo, hi = _ci_cells(g.get(f"{metric}_ci"))
                    random_cell = (_cell(g.get(f"{metric}_random"))
                                   if with_random else "")
                    writer.writerow([section, g["theta"], g["k"], metric,
                                     _cell(g[metric]), lo, hi, random_cell])
