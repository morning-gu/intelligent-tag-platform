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
文案常量；读侧（Phase 3b badcase 场景视图）另与 movie_breakdown 共享
`_lost_at`（丢失环节语义内容/场景两粒度同款——单一事实源，场景侧传
挂载过滤后的结局表）与 `funnel_counts`（场景过滤候选子集同数）。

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
  （E[P]=r/n、E[R]=min(k,n)/n，不采样可复现；n = 随机抽样池 = 库场景
  标签全集——0/1「只写相关行」GT 下 n=|relevance|=r 会使 E[P] 恒 1.0
  退化，拍板 2026-12-21 改抽样池）；先验基线 = 场景 GT 全表
  标签均值降序、每场景取全局 Top 2，与系统同管线计分——两者都是参照行
  （禁先验纪律：数据集统计量不入系统侧）。

分层红线：本层不 import fastapi（设计文档 §9.4）；MovieResult 以类型
标注消费（TYPE_CHECKING 引用，运行时零反向依赖 service）；`_dump_json` /
`NOTE_SILVER` / `BANNER_PARTIAL` 从 report.py import（不复制）——脚本与
未来离线工具可独立复用（与 closed_ranking.py §9.4 同款约束）。

泛化口径（character-closed-eval）：报告三件套按挂载粒度（mount）抽核
——`_assemble_mount_report` / `_render_mount_md` / `_write_mount_report`
是与粒度无关的私有核，公开面全是场景薄壳（挂载身份：target_type /
evaluation_scope / 报告标题 / metrics.csv section + 措辞粒度词
unit_label / 核算键 accounting_key——scene 薄壳传 "场景"/"scenes"）；
角色级（character_report 薄壳）复用同核。口径常量随之 MOUNT 化：MOUNT_*
是单一事实源（两粒度共用同一 schema / θ×K 网格 / 主格），SCENE_* 为同物
旧名别名（兼容旧引用保留导出，__all__ 双名都在）。读侧挂载相关 helper
（`_mounted`/`_eligible`/`_outcome_by_mount`/`_scene_samples`）同样带
target_type 形参（缺省 "scene"）——角色读侧复用同款复合键过滤。
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Sequence

from tagplatform.services.eval.closed_ranking import random_precision_recall
from tagplatform.services.eval.movie_breakdown import _lost_at, funnel_counts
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
    from tagplatform.schemas.content import ContentJSON
    from tagplatform.services.eval.service import MovieResult

__all__ = [
    "MOUNT_KS",
    "MOUNT_PRIMARY_K",
    "MOUNT_PRIMARY_THETA",
    "MOUNT_SCHEMA_VERSION",
    "MOUNT_THETAS",
    "MOUNT_TOP_K",
    "SCENE_KS",
    "SCENE_PRIMARY_K",
    "SCENE_PRIMARY_THETA",
    "SCENE_SCHEMA_VERSION",
    "SCENE_THETAS",
    "SCENE_TOP_K",
    "SceneSample",
    "assemble_scene_report",
    "render_scene_report_md",
    "scene_detail",
    "scene_summaries",
    "write_scene_report",
]

# ---------------------------------------------------------------- 常量
#
# 口径常量按挂载粒度（mount）命名单一事实源：场景级（本模块薄壳）与角
# 色级（character_report 薄壳）共用同一套 schema / θ×K 网格 / 主格——
# 两粒度报告的唯一差异是挂载身份四参（target_type / evaluation_scope /
# 报告标题 / metrics.csv section）。SCENE_* 是 MOUNT_* 的同物旧名别名
# （同物同值，兼容旧引用保留导出；仓内引用已迁 MOUNT_*）。

# report.json 口径版本（schema 3：挂载级独立 schema，不与内容级 schema 2 混排）
MOUNT_SCHEMA_VERSION = 3
SCENE_SCHEMA_VERSION = MOUNT_SCHEMA_VERSION
# 相关门槛网格（分级 GT 主看 0.8、辅助 0.5；0/1 GT 主看 1——0/1 下 0.8 与
# 1 的相关集相同，两行格值一致）
MOUNT_THETAS: tuple[float, ...] = (0.5, 0.8, 1.0)
SCENE_THETAS = MOUNT_THETAS
# 截断位置网格（主 K=2 = 产品口径每挂载 Top 2；K=1 诊断「Top 1 就对」）
MOUNT_KS: tuple[int, ...] = (1, 2)
SCENE_KS = MOUNT_KS
# 每挂载产出入样上限（产品口径：anchor_top_select 每场景 Top 2——超产
# 截断与 k 网格无关，k>2 的诊断格按短产出罚分语义计）
MOUNT_TOP_K = 2
SCENE_TOP_K = MOUNT_TOP_K
# macro_movie 辅助口径的取格（主格：分级 GT 主门槛 0.8 × 主 K=2；0/1 GT
# 下 θ=0.8 与 θ=1.0 相关集相同，主格对两种 GT 形制都有定义；调用方网格
# 不含主格时四值 None——宁缺勿假）
MOUNT_PRIMARY_THETA = 0.8
MOUNT_PRIMARY_K = 2
SCENE_PRIMARY_THETA = MOUNT_PRIMARY_THETA
SCENE_PRIMARY_K = MOUNT_PRIMARY_K

# 场景薄壳的报告标题（md 一级标题；assemble/render/write 三壳同值）
_SCENE_REPORT_TITLE = "场景级闭环评测报告"

# 网格四指标（grid 行、macro_movie、metrics.csv 行序共用）
_SCENE_METRICS = ("precision", "recall", "ndcg", "hit_rate")
# metrics.csv 长表列（spec §4.6：grid 行 section 随薄壳 csv_section——
# 场景 "scene"、角色 "character"，先验行恒 "prior"；random_baseline 仅
# grid 行填解析随机值——nDCG/HitRate 无解析式留空）
_CSV_HEADER = ("section", "theta", "k", "metric", "macro", "ci_low",
               "ci_high", "random_baseline")


# ---------------------------------------------------------------- 样本构造

@dataclass(frozen=True)
class SceneSample:
    """一条场景评测样本：该场景的系统产出排序 + 场景 GT 相关度表。

    - `ranked`：系统给该场景打出的 tag_id，**按系统分从高到低**，至多
      `MOUNT_TOP_K` 条（产品口径每场景 Top 2）；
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
                   universe: set[str],
                   target_type: str = "scene") -> tuple[list[SceneSample], dict]:
    """ok 片 × 该片 GT 场景 → 计分样本 + 场景核算（不进平均的单独计数）。

    - `ranked` = produced 行中 `target_type==target_type`（挂载粒度形参，
      缺省 "scene"——角色级薄壳同核传 "character"，ranked 过滤随粒度走）
      且 `target_id==scene_id` 且 tag_id 在库内的条目，防御性排
      `(-sf, tag_id)`（produced 本已排好，但本函数是公共入口，不信任输入
      序）后取前 `MOUNT_TOP_K`；非 GT 场景的产出行不参与任何样本（评测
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
                    and row.get("target_type") == target_type
                    and row.get("target_id") == scene_id]
            rows.sort(key=lambda row: (-float(row.get("sf", 0.0)),
                                       row["tag_id"]))
            ranked = tuple(row["tag_id"] for row in rows[:MOUNT_TOP_K])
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
                 k: int, random_pool: int) -> tuple[list[SceneSample], dict, list]:
    """某（θ, k）格的逐场景四指标值 + 解析随机值（只对 valid_θ 场景）。

    `valid_θ` = 存在 ≥θ 相关标签的场景（该 θ 下相关集全空的场景不进该格
    平均）；no_output 场景四值自然 0.0 参与平均（零产出是测出来的 0 分）。
    nDCG 用原分增益（分级 GT 的 0.5/0.8 原分进增益，区分 Top 1 与 Top 2
    的排序质量）。`random_precision_recall` 只依赖 (n=随机抽样池,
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
        random_pool,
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
               ks: Sequence[int], random_pool: int) -> tuple[list[dict], dict]:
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
            valid, values, randoms = _cell_values(samples, theta, k, random_pool)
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
            if theta == MOUNT_PRIMARY_THETA and k == MOUNT_PRIMARY_K:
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

def _assemble_mount_report(results: list[MovieResult],
                           gt: dict[str, dict[str, dict[str, float]]],
                           universe: set[str],
                           *,
                           thetas: Sequence[float],
                           ks: Sequence[int],
                           random_pool_size: int | None,
                           meta: dict,
                           target_type: str,
                           evaluation_scope: str,
                           report_title: str,
                           csv_section: str,
                           unit_label: str,
                           accounting_key: str) -> dict:
    """干跑结果 × 挂载粒度 GT → report.json 结构（schema 3，spec §4.6 +
    CI 扩展）——粒度无关报告核：`assemble_scene_report`（场景薄壳）与
    `assemble_character_report`（角色薄壳，character_report）喂同一套
    形参，系统与先验两条管线喂同一套 `_grid_rows`（基线与系统吃完全相同
    的指标管线，格值才可比）。样本构造 / 计分 / 双宏平均 / 基线 / 核算
    口径见各 helper 与模块 docstring——本函数只做装配。

    - `target_type`：样本 ranked 过滤的挂载粒度（`_scene_samples` 形参）；
    - `evaluation_scope`：report dict 自描述键（历史行按粒度分组的依据）；
    - `report_title` / `csv_section` / `unit_label`：mount 身份声明——
      md 标题与正文粒度词由 `_render_mount_md`、metrics.csv grid 行
      section 由 `_write_mount_report` 以薄壳传入的同值取用，本函数不
      消费（身份形参集中一处声明，两粒度差异一目了然）；
    - `accounting_key`：`sample_accounting` 的粒度核算键（"scenes"/
      "characters"）——本函数唯一消费的身份形参：外层核算键与内层失败
      计数键（`failed_{accounting_key}`，spec §4.6 failed_characters）
      都由它派生，输出面不残留 scene 字样；accounting_key=="characters"
      时再补角色专属核算键 `ignored_character_instances`（ok 片产出行中
      target_id 不在该片 GT 角色集的条数——角色级无过滤，非 GT 角色的
      产出行真实存在，不进指标只进核算；scene 版继续省略该字段，scene
      修复波裁定的退役语义）；
    - `universe`：标签库全集（已 ∩ GT 标签，薄壳传 `set(tag_universe)`），
      样本 relevance 与先验序都以此为域；
    - `random_pool_size`（拍板 2026-12-21）：随机基线的抽样池 = 库挂载
      粒度标签全集（服务传库对应粒度标签数）。0/1「只写相关行」GT 下
      单实例 n=|relevance|=r 会使 E[P] 恒 1.0 退化（示例 run 实测）——
      分母改抽样池后恢复信息量。缺省 None → 回落 |universe|（GT∩库，
      仍优于旧口径的 n=|relevance|；直接调用方不传时的合理近似）。

    banner / warning 语义与内容级一致：status != succeeded 或
    done < total → 部分运行 banner（取消/中止/缩量跑都不可与全量横比）；
    失败率（failed/movies total）> 10% → 小样本警示，否则 None。
    `calibre` 字段与内容级同款（口径三件套随报告落盘，跨 run 可归因）。
    """
    samples, scenes_acc = _scene_samples(results, gt, universe,
                                         target_type=target_type)
    # 内层失败计数键随粒度走（输出面不得出现 scene 字样）：场景薄壳
    # accounting_key="scenes" → failed_scenes（原键原位）；角色薄壳
    # "characters" → failed_characters（spec §4.6 核算键）。
    scenes_acc[f"failed_{accounting_key}"] = scenes_acc.pop("failed_scenes")
    if accounting_key == "characters":
        # 角色级核算补键（spec §4.6 + 裁决）：ok 片产出行中 target_id 不
        # 在该片 GT 角色集的条数（按行计数，含空间外标签；失败片 produced
        # 恒空不参与）。scene 版不进此分支——核算 dict 五键不变、JSON 键
        # 序零变化（修复波裁定的退役语义）。
        scenes_acc["ignored_character_instances"] = sum(
            1 for result in results if result.ok
            for row in result.produced
            if row.get("target_type") == target_type
            and row.get("target_id") not in gt.get(result.tt, {}))
    random_pool = (random_pool_size
                   if isinstance(random_pool_size, int) and random_pool_size > 0
                   else len(universe))
    grid, movie_macro = _grid_rows(samples, thetas, ks, random_pool)

    prior_ranked = _prior_ranking(gt, universe)
    prior_samples = [SceneSample(tt=s.tt, scene_id=s.scene_id,
                                 ranked=prior_ranked[:MOUNT_TOP_K],
                                 relevance=s.relevance, label=s.label)
                     for s in samples]
    prior_grid, _ = _grid_rows(prior_samples, thetas, ks, random_pool)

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
        "schema": MOUNT_SCHEMA_VERSION,
        "evaluation_scope": evaluation_scope,
        "banner": banner,
        "warning": warning,
        "sample_accounting": {
            "movies": {"total": movies_total, "ok": n_ok,
                       "failed": n_failed},
            accounting_key: scenes_acc,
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


def assemble_scene_report(results: list[MovieResult],
                          scene_gt: dict[str, dict[str, dict[str, float]]],
                          tag_universe: Sequence[str],
                          *,
                          thetas: Sequence[float] = MOUNT_THETAS,
                          ks: Sequence[int] = MOUNT_KS,
                          random_pool_size: int | None = None,
                          meta: dict) -> dict:
    """干跑结果 × 场景 GT → report.json 结构（schema 3，spec §4.6 + CI 扩展）。

    场景薄壳（`_assemble_mount_report` + 场景身份：挂载
    target_type="scene"、evaluation_scope="scene"、报告标题「场景级闭环
    评测报告」、metrics.csv section "scene"、措辞粒度词 "场景"/核算键
    "scenes"）；口径细节见核 docstring。
    """
    return _assemble_mount_report(results, scene_gt, set(tag_universe),
                                  thetas=thetas, ks=ks,
                                  random_pool_size=random_pool_size,
                                  meta=meta, target_type="scene",
                                  evaluation_scope="scene",
                                  report_title=_SCENE_REPORT_TITLE,
                                  csv_section="scene",
                                  unit_label="场景",
                                  accounting_key="scenes")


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


def _render_mount_md(report: dict, title: str, unit_label: str = "场景",
                     accounting_key: str = "scenes") -> str:
    """report dict → 人读 markdown（粒度无关渲染核，report.md 与
    report.json 同数据）：标题随 `title` 形参走、正文粒度词随 `unit_label`
    走（「场景宏平均/直平均」「角色宏平均/直平均」…），核算节读
    `sample_accounting[accounting_key]`（内层失败键
    failed_{accounting_key} 同源派生——与 `_assemble_mount_report` 的
    键派生一致）。缺省 = 场景措辞（场景薄壳零传参）。

    头部固定渲染 banner / warning（部分口径不藏在正文里）与样本核算 +
    银标准警示（note）；节序：θ×K 网格（四指标 ± CI）、双宏平均对照、
    随机/先验基线表、失败清单、口径。None 一律「暂无」。
    """
    failed_key = f"failed_{accounting_key}"
    lines: list[str] = [f"# {title}", ""]
    if report.get("banner"):
        lines += [f"> ⚠ {report['banner']}", ""]
    if report.get("warning"):
        lines += [f"> ⚠ {report['warning']}", ""]
    movies = report["sample_accounting"]["movies"]
    units = report["sample_accounting"][accounting_key]
    lines += [
        (f"样本核算：影片共 {movies['total']} 部——成功 {movies['ok']}、"
         f"失败 {movies['failed']}；{unit_label}共 {units['total']} 个——"
         f"有效 {units['valid']}、无交集不可评 {units['invalid']}、零产出 "
         f"{units['no_output']}、失败片{unit_label} {units[failed_key]}。"),
        "",
        f"## θ×K 网格（{unit_label}宏平均 ± 95% 自举 CI）",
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
                    if g["theta"] == MOUNT_PRIMARY_THETA
                    and g["k"] == MOUNT_PRIMARY_K), None)
    lines += [
        "",
        f"## 双宏平均对照（主格 θ={MOUNT_PRIMARY_THETA}、"
        f"K={MOUNT_PRIMARY_K}）",
        "",
        "| 口径 | P@K | R@K | nDCG@K | HitRate@K |",
        "|---|---|---|---|---|",
    ]
    if primary:
        lines.append(
            f"| {unit_label}直平均（主口径，每{unit_label}权重相同）| "
            f"{_fmt(primary['precision'])} | {_fmt(primary['recall'])} | "
            f"{_fmt(primary['ndcg'])} | {_fmt(primary['hit_rate'])} |")
    else:
        lines.append(f"| {unit_label}直平均（主口径，每{unit_label}权重相同）"
                     "| 暂无 | 暂无 | 暂无 | 暂无 |")
    lines.append(
        f"| 片内均值→跨片均值（观察单片{unit_label}数是否主导）| "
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
        f"## 先验基线（{unit_label} GT 全表标签均值降序，每{unit_label}取"
        "全局 Top 2，同管线计分）",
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


def render_scene_report_md(report: dict) -> str:
    """report dict → 人读 markdown（场景薄壳：`_render_mount_md` + 场景
    标题与场景措辞缺省值——正文粒度词「场景宏平均」等由核缺省给出）。"""
    return _render_mount_md(report, _SCENE_REPORT_TITLE)


# ---------------------------------------------------------------- 落盘

def _write_mount_report(run_dir: Path, report: dict, csv_section: str,
                        title: str, unit_label: str = "场景",
                        accounting_key: str = "scenes") -> None:
    """挂载报告三件套落盘核（粒度无关）：report.json / report.md /
    metrics.csv。与内容级 `write_report` 同构（写序在 meta/raw 之后由
    worker 调用；报告层只读写文件，DB 零写入）。metrics.csv 长表
    section：grid 四指标行 = `csv_section` 形参（场景 "scene"/角色
    "character"——薄壳各传各的，random_baseline 填解析随机值——nDCG/
    HitRate 无解析式留空）+ 先验基线四指标行（恒 "prior"，random_baseline
    空）；md = `_render_mount_md` 以 `title` + `unit_label`/`accounting_key`
    形参渲染（薄壳传入的同值透传——md 正文措辞随粒度走）；None → 空格。
    """

    def _cell(value) -> str:
        return "" if value is None else str(value)

    def _ci_cells(ci) -> tuple[str, str]:
        return ("", "") if not ci else (str(ci[0]), str(ci[1]))

    _dump_json(run_dir / "report.json", report)
    (run_dir / "report.md").write_text(
        _render_mount_md(report, title, unit_label=unit_label,
                         accounting_key=accounting_key),
        encoding="utf-8")
    with open(run_dir / "metrics.csv", "w", encoding="utf-8",
              newline="") as f:
        writer = csv.writer(f)
        writer.writerow(_CSV_HEADER)
        for section, rows, with_random in (
                (csv_section, report["grid"], True),
                ("prior", (report.get("baselines") or {}).get("prior")
                 or [], False)):
            for g in rows:
                for metric in _SCENE_METRICS:
                    lo, hi = _ci_cells(g.get(f"{metric}_ci"))
                    random_cell = (_cell(g.get(f"{metric}_random"))
                                   if with_random else "")
                    writer.writerow([section, g["theta"], g["k"], metric,
                                     _cell(g[metric]), lo, hi, random_cell])


def write_scene_report(run_dir: Path, report: dict) -> None:
    """场景报告三件套落盘（薄壳：`_write_mount_report` + 场景身份——
    grid 行 section="scene"、标题「场景级闭环评测报告」）。"""
    _write_mount_report(run_dir, report, "scene", _SCENE_REPORT_TITLE)


# ------------------------------------------------ 读侧（badcase 场景视图，Phase 3b）
#
# 消费 raw_results.json 行（gt 嵌套 {scene_id: {tag_id: rel}}、produced
# 八键含 target_type/target_id/evidence、trace 候选行带复合键）+ meta 起跑
# 留痕，出逐场景摘要行与单场景明细两表。计分资格域 = meta.tag_universe
# （scene run 起跑留痕 = 全数据集 gt 标签 ∩ 库 scene 粒度——与写侧
# _scene_samples 的 universe 同源，编排层把 meta 传入，`_scoring_space`
# 单一入口；修复波 I-2 前用「批内 gt 键并集 ∩ 库」，子集 run 上是写侧
# universe 的真子集，同一标签会「网格计分、抽屉空间外」）；旧 run meta
# 无键 → 回落批内 gt_space ∩ 库 scene 粒度（现行为）。同源限定成立时
# （meta.tag_universe 与写侧 job.tag_universe 同源落盘）逐场景四指标可与
# schema 3 网格值逐字节对账；零产出是测出来的 0 分（原语对空 ranked 自然
# 记 0），θ-空相关集/无交集/失败片指标 None（None≠0）。分层红线不变：
# 不 import fastapi（404/400 映射在 orchestration 层做），MovieResult/
# ContentJSON 以类型标注消费。

def _scene_gt_space(rows: list[dict]) -> set[str]:
    """批内场景 gt 标签键并集（各行嵌套 gt 内层键的并集，与
    movie_breakdown._gt_space 同手法，下一层取键）。

    只作旧 run 回落域的原料（meta 无 tag_universe 时 `_scoring_space` 取
    ∩ 库 scene 粒度）——现行主资格域是 meta.tag_universe（写侧 universe
    同源）：批内并集只是全数据集 gt 的真子集（preset30/custom 子集 run），
    当主域会把「批外片贡献的 universe 标签」产出错列空间外（修复波 I-2）。
    """
    space: set[str] = set()
    for row in rows:
        for tags in (row.get("gt") or {}).values():
            space |= set(tags or {})
    return space


def _scoring_space(rows: list[dict], scene_library_ids: set[str],
                   universe: Sequence[str] | None) -> set[str]:
    """计分资格域（读侧对账写侧 universe 的单一入口，修复波 I-2）：

    - `universe` 给定（编排层自 meta.tag_universe 转传——scene run 起跑
      留痕 = 全数据集 gt 标签 ∩ 库 scene 粒度，与写侧 `_scene_samples` 的
      universe 同源）→ 原样即资格域：子集 run 的批内 gt 键并集不再参与，
      「网格计分、抽屉空间外」的漂移消失；
    - `None`（旧 run meta 无该键）→ 回落现行为：批内 gt_space
      （`_scene_gt_space`）∩ 库 scene 粒度——无起跑留痕可依，批内近似是
      当时唯一可算的口径。
    """
    if universe is not None:
        return set(universe)
    return _scene_gt_space(rows) & set(scene_library_ids)


def _mounted(row: dict, target_id: str,
             target_type: str = "scene") -> list[dict]:
    """该挂载实例的产出行（target_type==target_type ∧ target_id==target_id，
    挂载粒度形参缺省 "scene"——角色级薄壳同核传 "character"；全实例不去
    重、含空间外——n_produced 与 out_of_space 的口径源）。"""
    return [entry for entry in (row.get("produced") or [])
            if entry.get("target_type") == target_type
            and entry.get("target_id") == target_id]


def _eligible(row: dict, target_id: str, space: set[str],
              target_type: str = "scene") -> list[dict]:
    """计分资格条目：挂载（target_type 形参，`_mounted` 透传）∧ tag_id ∈
    计分资格域（`_scoring_space`——meta.tag_universe 同源或旧 run 回落域），
    防御性 (-sf, tag_id) 排（不信任输入序）。返回截断前列表——rank_of 取
    全表名次，kept_below_k（产出但名次 ≥k）才可判。"""
    entries = [entry for entry in _mounted(row, target_id, target_type)
               if entry.get("tag_id") in space]
    entries.sort(key=lambda entry: (-float(entry.get("sf", 0.0)),
                                    entry["tag_id"]))
    return entries


def _scene_metrics(ranked: tuple[str, ...], relevance: dict[str, float],
                   theta: float, k: int) -> tuple[
        float | None, float | None, float | None, bool | None]:
    """场景四指标 (P@k, R@k, nDCG@k, Hit@k)，θ 门统一：该 θ 下相关集全空
    → 四值 None（None≠0，与写侧 _cell_values 的 valid_θ 预滤同口径）；
    非空才调原语。nDCG 用原分增益（写侧同款）；hit 转 bool（False=测出
    的未命中，True/False 与 1.0/0.0 同值——摘要行按 spec §6.4 语义出）。"""
    if not any(score >= theta for score in relevance.values()):
        return (None, None, None, None)
    p = precision_at_k(ranked, relevance, k, relevant_grade=theta)
    r = recall_at_k(ranked, relevance, k, relevant_grade=theta)
    ndcg = ndcg_at_k(ranked, relevance, k)
    hit = hit_rate_at_k(ranked, relevance, k, relevant_grade=theta)
    return (p, r, ndcg, bool(hit))


def _outcome_by_mount(trace: dict, target_id: str,
                      target_type: str = "scene") -> dict[str, str | None]:
    """trace 候选行 → 该挂载的 tag_id 键控结局表（Phase 3b 读侧新增）。

    按 (tag_id, target_type, target_id) 复合键过滤候选（`target_type`
    挂载粒度形参，缺省 "scene"——角色级薄壳同核传 "character"）——同标签
    跨实例结局互不串扰：他场景的 kept 不掩护本场景的 unrecalled（
    movie_breakdown._outcome_by_tag 的场景级对应物，那里按 tag_id 跨挂载
    聚合、不改）。ProduceTrace 候选按复合键去重在册（同挂载同标签至多
    一行），防御性首遇胜出。老快照行缺 target 键 → 天然滤空（回空表 →
    unrecalled，「没召回」语义不因缺键误判成 kept）。"""
    by_tag: dict[str, str | None] = {}
    for candidate in trace.get("candidates") or []:
        if (candidate.get("target_type") != target_type
                or candidate.get("target_id") != target_id):
            continue
        tag_id = candidate.get("tag_id")
        if tag_id is None:
            continue
        by_tag.setdefault(tag_id, candidate.get("outcome"))
    return by_tag


def _scene_meta(content: "ContentJSON | None",
                scene_id: str) -> dict | None:
    """content（编排层现读的 ContentJSON）中该场景的元信息四键；content
    缺失（root 缺失/读不了——编排层已兜 None）或场景不在 content → None
    （None≠0「暂无」，元信息失败不弄挂明细端点）。"""
    if content is None:
        return None
    for scene in (getattr(getattr(content, "content", None), "scenes",
                          None) or []):
        if getattr(scene, "scene_id", None) == scene_id:
            return {"scene_id": scene.scene_id,
                    "start_ms": scene.time_range.start_ms,
                    "end_ms": scene.time_range.end_ms,
                    "description": scene.description}
    return None


def scene_summaries(rows: list[dict], scene_library_ids: set[str], *,
                    universe: Sequence[str] | None = None,
                    theta: float = MOUNT_PRIMARY_THETA,
                    k: int = MOUNT_PRIMARY_K) -> dict:
    """逐场景摘要（badcase 场景视图主表，spec §5.2/§6.4）：raw 行 × 该行
    嵌套 gt 的每个场景一行。

    - 每行：四指标（p_at_k/r_at_k/ndcg_at_k/hit_at_k，θ 门统一——该 θ 下
      相关集全空或失败片 → None；零产出自然 0 分）+ n_produced（该场景
      挂载条数，含空间外）+ n_relevant（场景 gt∩库 ≥θ 计数，失败片也照
      数，与 summarize_movies 同纪律）+ elapsed_ms；
    - `universe`：计分资格域（meta.tag_universe 转传，`_scoring_space`；
      None = 旧 run 回落批内 gt_space ∩ 库）；
    - ranked = 计分资格条目（_eligible）前 k——实例级计分，同标签跨场景
      不去重不做代表制（写侧 _scene_samples 同口径）；
    - 排序仿 summarize_movies：失败置顶 → p_at_k 升序 → null 垫底 →
      同分 tt/scene_id 字典序（垫底键只看 p）；
    - 载荷恰三键 {theta, k, rows}（spec §5.2 形状）。
    """
    theta = float(theta)
    k = int(k)
    space = _scoring_space(rows, scene_library_ids, universe)
    out: list[dict] = []
    for row in rows:
        ok = row.get("ok")
        for scene_id, tags in (row.get("gt") or {}).items():
            relevance = {tag: float(score)
                         for tag, score in (tags or {}).items()
                         if tag in scene_library_ids}
            entries = _eligible(row, scene_id, space)
            if ok:
                p, r, ndcg, hit = _scene_metrics(
                    tuple(entry["tag_id"] for entry in entries[:k]),
                    relevance, theta, k)
            else:  # 失败片场景行：指标 None（与 summarize_movies 同纪律）
                p = r = ndcg = hit = None
            out.append({
                "tt": row["tt"],
                "title": row.get("title"),
                "scene_id": scene_id,
                "ok": ok,
                "n_produced": len(_mounted(row, scene_id)),
                "n_relevant": sum(1 for score in relevance.values()
                                  if score >= theta),
                "p_at_k": p,
                "r_at_k": r,
                "ndcg_at_k": ndcg,
                "hit_at_k": hit,
                "elapsed_ms": row.get("elapsed_ms"),
            })
    out.sort(key=lambda item: (item["ok"] is True, item["p_at_k"] is None,
                               item["p_at_k"] if item["p_at_k"] is not None
                               else 0.0,
                               item["tt"], item["scene_id"]))
    return {"theta": theta, "k": k, "rows": out}


def scene_detail(rows: list[dict], tt: str, scene_id: str,
                 library_ids: set[str], library_names: dict[str, str], *,
                 universe: Sequence[str] | None = None,
                 theta: float = MOUNT_PRIMARY_THETA,
                 k: int = MOUNT_PRIMARY_K,
                 content: "ContentJSON | None" = None) -> dict | None:
    """单场景明细（badcase 场景视图抽屉载荷，spec §5.3/§6.5）。

    - 包层：tt/title/ok/error/elapsed_ms/theta/k + scene 元信息四键
      （content 提供且场景在册时；缺失 → None）；
    - `universe`：计分资格域（meta.tag_universe 转传，`_scoring_space`；
      None = 旧 run 回落批内 gt_space ∩ 库）；
    - `top`：计分资格条目前 k（rank 1 起）——标签/Sf/GT 原分（本场景 gt
      无该标签 → None：资格域资格 ≠ 本场景相关）/命中（gt_score ≥ θ
      门）/证据（EvidenceCard 四字段列表原样）；
    - `misses`：≥θ 相关 ∧ 不在系统 top-k（R@k 语义的漏检面；GT 原分可见，
      别的门槛肉眼可判），按 (-gt_score, tag_id) 排，tag_name 从库回填
      （缺 → None）；`lost_at` 复用 movie_breakdown._lost_at（kept_below_k
      / unrecalled / outcome 透传 / trace 缺失 → None，恒写键）——outcome
      按 (tag_id, "scene", scene_id) 复合键取（_outcome_by_mount），名次
      取截断前全表（rank_of），kept_below_k 不依赖 trace；
    - `out_of_space`：挂载产出中不在计分资格域的条目（meta.tag_universe
      同源——与网格计分同一资格口径，不计分只列名，与门参无关）；
    - `trace`：场景过滤候选（target_type=="scene" ∧ target_id==scene_id，
      服务端序=召回序）+ 过滤子集漏斗十键（funnel_counts 同数；batches/
      fabricated/max_tags 为影片级上下文原样带入——批次与编造不挂场景
      维度）；trace 缺失（老 run/失败片）→ None（键恒在）；
    - 失败片三表全空、error 原样、trace=None（scene 元信息照常——数据集
      元信息与 run 成败无关）；未知 tt 或 scene_id 不在该行嵌套 gt（含
      他片场景）→ None（编排层 404）。
    """
    row = next((item for item in rows if item.get("tt") == tt), None)
    if row is None or scene_id not in (row.get("gt") or {}):
        return None
    theta = float(theta)
    k = int(k)
    gt_scene = row.get("gt").get(scene_id) or {}
    relevance = {tag: float(score) for tag, score in gt_scene.items()
                 if tag in library_ids}
    space = _scoring_space(rows, library_ids, universe)
    entries = _eligible(row, scene_id, space)
    rank_of = {entry["tag_id"]: index
               for index, entry in enumerate(entries)}
    detail = {
        "tt": row["tt"],
        "title": row.get("title"),
        "ok": row.get("ok"),
        "error": row.get("error"),
        "elapsed_ms": row.get("elapsed_ms"),
        "theta": theta,
        "k": k,
        "scene": _scene_meta(content, scene_id),
        "top": [],
        "misses": [],
        "out_of_space": [],
        "trace": None,
    }
    if not row.get("ok"):
        return detail  # 失败片：三表全空、error 原样、trace=None
    for index, entry in enumerate(entries[:k]):
        gt_score = gt_scene.get(entry["tag_id"])
        detail["top"].append({
            "rank": index + 1,
            "tag_id": entry["tag_id"],
            "tag_name": entry.get("tag_name"),
            "sf": entry.get("sf"),
            "gt_score": gt_score,
            "hit": gt_score is not None and gt_score >= theta,
            "evidence": list(entry.get("evidence") or []),
        })
    detail["out_of_space"] = sorted(
        ({"tag_id": entry["tag_id"], "tag_name": entry.get("tag_name"),
          "sf": entry.get("sf")}
         for entry in _mounted(row, scene_id)
         if entry["tag_id"] not in space),
        key=lambda item: (-float(item.get("sf", 0.0)), item["tag_id"]))
    top_k = {entry["tag_id"] for entry in entries[:k]}
    trace = row.get("trace")
    if not isinstance(trace, dict):
        trace = None
    outcome_by_mount = (None if trace is None
                        else _outcome_by_mount(trace, scene_id))
    detail["misses"] = [
        {"tag_id": tag,
         "tag_name": library_names.get(tag),
         "gt_score": relevance[tag],
         "lost_at": _lost_at(tag, outcome_by_mount, rank_of, k)}
        for tag in sorted((t for t, score in relevance.items()
                           if score >= theta and t not in top_k),
                          key=lambda t: (-relevance[t], t))]
    if trace is not None:
        scene_candidates = [c for c in (trace.get("candidates") or [])
                            if c.get("target_type") == "scene"
                            and c.get("target_id") == scene_id]
        detail["trace"] = {
            # 过滤子集漏斗：候选键替换为场景子集、影片级批次/编造/上限
            # 原样带入（funnel_counts 对形状残缺键有缺省防御）
            "counts": funnel_counts(
                {**trace, "candidates": scene_candidates}),
            "candidates": scene_candidates,
        }
    return detail
