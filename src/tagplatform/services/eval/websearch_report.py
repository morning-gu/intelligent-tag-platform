"""联网搜索评测报告：produce 统计型 + GT 名称对比（无评审，报告重设计
2026-12 同期）。

开放评测报告有评审段（judge 三维分/通过率/数量漏斗）；联网搜索没有
评审步骤——产出是「检索 + 抽取」的统计型事实（奖项新词 + 库内素材
来源命中），本报告做 produce 统计 + GT 对比两段：

- **奖项总数 / 来源命中总数**（awards / sources：全部成功片的行数和）；
- **新词占比**（new_ratio = awards / (awards + sources)：产出里新词
  的占比——联网搜索的价值主张就是补库外奖项，占比是核心健康度）；
- **置信度两档分布**（confidence_with_hits = 片级置信度 1.0 的成功片
  占比：检索到资料 vs 无资料——producer 同口径「有检索资料 1.0 / 无
  0.0」）；produce 失败片不进分母（None≠0：不是「无资料」，是「没跑
  出结果」）；
- **逐片明细**（movies：每成功片 awards 行 + sources 行全量展示，
  含 reason 检索理由）；
- **产出量分布**（produced_stats：min/median/max——镜像开放报告，
  检索抽取的产出量健康度）。

**GT 对比段（gt，与闭环评测同款「对照真值」纪律）**：websearch-scores
GT 是**集合型真值**（relevance 全 1.0，无连续分无排序），按片产出二分
（awards=generated 新词、sources=catalog 库内命中）与 GT 的 award /
source_material 两类做集合比对。口径钉死：

- **归一化名称匹配**：GT tagId（award 1129-1253 / source_material
  1254-1261）不在标签库 id 命名空间，两侧只有中文名可比。检索抽取的
  名称与 GT 名称存在系统性措辞微差（实测 Godfather：约 10/13 条仅差
  尾缀「奖」或机构缩略，如「英国学院奖」vs「英国电影学院奖」），精确
  匹配会严重低估。归一化 = NFKC（全半角统一）+ 去除全部空白 + 措辞
  变体归一（`_VARIANT_RULES`：如「第30届美国金球奖剧情类最佳影片」
  与「第30届金球奖电影类最佳剧情片」归一后相等）+ 去尾缀「奖」
  （0..n 次）后精确比对；
- **按片集合指标**：precision = |产出 ∩ GT| / |产出|、recall =
  |产出 ∩ GT| / |GT|、F1；**分维度出**（awards / sources 各一套 +
  combined 合并一套）——GT 侧 category 可分、产出侧 origin 可分，
  分维度才能定位「奖项抽取弱」还是「来源识别弱」；
- **None≠0**：该维度 GT 为空的片不进该维度的分母（GT 缺失片/无名称
  映射不参与，整段可 None）；宏平均（macro）与 coverage（GT 被产出
  覆盖比例）同闭环纪律；GT 无连续分 → 无 θ 网格、无 NDCG/Spearman；
- GT 行集/名称映射由运行器起跑时快照传入（`assemble_websearch_report`
  的 gt/gt_names 形参）；无映射文件/映射不含 GT 侧任何 id → gt 段
  整体 None（对比是增强项，不阻断评测）。

banner 口径与闭环/开放同款：非 succeeded 或 done < total → 部分运行
警示；失败超 10% 小样本警示。行序按 tt 稳定排序（运行器 results 是
线程池完成序，报告落盘要可跨 run 对比，不随并发调度漂移）。

历史摘要键（`_read_websearch_summary`，history() 消费）：
awards / sources / new_ratio / confidence_with_hits / avg_per_movie /
gt_precision / gt_recall / gt_f1（合并口径宏平均）——report.json
缺失/截断 → 全 None（宁缺勿假）。
"""

from __future__ import annotations

import csv
import json
import re
import statistics
import unicodedata
from pathlib import Path

from tagplatform.services.eval.report import BANNER_PARTIAL, _dump_json

__all__ = [
    "WEBSEARCH_REPORT_SCHEMA_VERSION",
    "assemble_websearch_report",
    "render_websearch_report_md",
    "upgrade_websearch_report",
    "write_websearch_report",
]

# report.json 口径版本（读侧按此容错）。3 = 归一化名称比对扩展措辞
# 变体归一（`_VARIANT_RULES`：金球奖/威尼斯柏林缺「国际」/剧情类
# 措辞/化装/音响系），gt 段集合口径随之变化 → 旧 v2 报告惰性升级重建
# （见 upgrade_websearch_report）。2 = 新增 GT 对比段（gt 键：无 GT
# 快照的旧报告无该段，读侧惰性升级）
WEBSEARCH_REPORT_SCHEMA_VERSION = 3

# 小样本警示（与开放报告同文案口径）
_BANNER_SMALL_SAMPLE = ("小样本警示：{detail}，占比超 10%——成功样本少，"
                        "指标代表性有限，谨慎引用")

# metrics.csv 长表列（统计型：metric,value,n）
_CSV_HEADER = ("metric", "value", "n")


# ---------------------------------------------------------------- GT 对比

# 归一化去尾缀「奖」：0..n 次（「金球奖」→「金球」，实测 GT 侧部分名称
# 本身不带「奖」、产出侧常带，双向归一后精确比对）
_AWARD_SUFFIX = re.compile(r"奖+$")

# 措辞变体归一规则（序敏感——前序规则的产物是后序规则的输入）：
# 检索抽取的奖项名与 GT canonical 名之间的系统性措辞微差（实测
# run-20261214：约 6 对奖项仅差下列变体而漏配）。目标形态 = GT 侧
# canonical：金球奖带「电影类」前缀、威尼斯/柏林补「国际」、化妆、
# 音效剪辑、音响。幂等性与 source_material 名称零触碰已对 GT 141 个
# award 名 + 产出 62 个名全量验证。
_VARIANT_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), replacement)
    for pattern, replacement in (
        (r"美国电影金球奖|美国金球奖", "金球奖"),
        (r"威尼斯(?!国际)电影节", "威尼斯国际电影节"),
        (r"柏林(?!国际)电影节", "柏林国际电影节"),
        (r"戏剧类", "剧情类"),
        (r"音乐/喜剧类", "音乐/喜剧片"),
        (r"剧情类最佳影片|最佳剧情类影片|最佳剧情类电影|最佳剧情电影",
         "最佳剧情片"),
        (r"剧情类最佳(?!影片)", "剧情片最佳"),
        (r"金球奖最佳剧情片", "金球奖电影类最佳剧情片"),
        (r"金球奖最佳音乐/喜剧片", "金球奖电影类最佳音乐/喜剧片"),
        (r"金球奖音乐/喜剧片最佳", "金球奖电影类音乐/喜剧片最佳"),
        (r"金球奖剧情片最佳", "金球奖电影类剧情片最佳"),
        (r"化装", "化妆"),
        (r"电影剪辑", "剪辑"),
        (r"音响剪辑", "音效剪辑"),
        (r"混音", "音响"),
        (r"音效(?!剪辑)", "音响"),
    )
)


def _normalize_name(name: str) -> str:
    """GT/产出名称 → 归一化形态（比对键）。

    检索抽取的名称与 GT 名称存在系统性措辞微差（实测 Godfather 约
    10/13 条仅差尾缀「奖」或全半角），精确匹配会严重低估。归一化 =
    NFKC（全半角/兼容形态统一）+ 去全部空白 + 措辞变体归一（见
    `_VARIANT_RULES`，序敏感）+ 去尾缀「奖」（0..n 次）。
    """
    folded = unicodedata.normalize("NFKC", str(name or ""))
    folded = "".join(folded.split())  # 去全部空白（含全角空格）
    for pattern, replacement in _VARIANT_RULES:
        folded = pattern.sub(replacement, folded)
    return _AWARD_SUFFIX.sub("", folded)


def _gt_compare(results: list, gt: dict[str, dict[str, float]] | None,
                gt_names: dict[str, tuple[str, str]] | None) -> dict | None:
    """产出 vs GT 的集合对比（按片分维度 P/R/F1 + 宏平均 + coverage）。

    输入：`gt` = {movieId: {tagId: relevance}}（集合型真值，relevance
    不参与——全 1.0）；`gt_names` = {tagId: (名称, category)}——名称
    映射是对比的唯一桥梁（GT id 不在标签库命名空间），缺失 → None。
    GT 侧 category 分两类参与：award（对比产出 awards 维度）与
    source_material（对比产出 sources 维度）；其他 category 不参与。

    口径（None≠0 纪律）：
    - 片不在 GT / 该维度 GT 为空 → 该片不进该维度分母（不是 0 分）；
    - produce 失败片（ok=False）不参与——半截产出不可信；
    - 宏平均 = 有效片指标的算术平均（分维度各自的宏平均）；
    - coverage = GT 全集被产出覆盖的标签比例（全局一对多：产出任一片
      命中即算覆盖）；
    - 全程无有效片/无名称映射 → 整段 None。

    输出结构（report.json 的 gt 键；对齐三套维度 × 三指标 + 计数）：
    {dimensions: {awards/sources/combined: {precision/recall/f1, n}},
     coverage, gt_movies, produced_movies, per_movie: [{tt, hits, missed,
     false_positives}]}
    per_movie 只放 combined 口径的命中/漏检/假阳性名称清单（明细表用，
    awards/sources 的逐维度明细由前端从 movies 行 + gt_names 自行展开
    不现实——两端名称微差必须经 _normalize_name，落盘固化）。
    """
    if not gt or not gt_names:
        return None
    # GT 侧 id → (归一化名称, category)；category 不在两类参与集内的剔除
    gt_items: dict[str, tuple[str, str]] = {}
    for tag_id, (name, category) in gt_names.items():
        if category not in ("award", "source_material"):
            continue
        norm = _normalize_name(name)
        if norm:
            gt_items[tag_id] = (norm, category)

    # 逐片集合比对（分维度）
    dim_names = {"awards": "award", "sources": "source_material"}
    per_movie: list[dict] = []
    dim_metrics: dict[str, dict] = {"awards": {}, "sources": {},
                                    "combined": {}}
    # coverage 累计：GT 全集（归一化名称去重）被任一片产出覆盖的比例
    gt_all: set[str] = set()
    gt_covered: set[str] = set()
    n_gt_movies = 0
    for result in results:
        if not result.ok:
            continue
        movie_gt = gt.get(result.tt) or {}
        if not movie_gt:
            continue  # GT 缺失片：不进分母（None≠0）
        n_gt_movies += 1
        # GT 侧两维度归一化名称集（映射缺失的 id 容错跳过）
        gt_by_dim: dict[str, set[str]] = {"award": set(),
                                          "source_material": set()}
        for tag_id in movie_gt:
            item = gt_items.get(tag_id)
            if item is None:
                continue
            norm, category = item
            gt_by_dim[category].add(norm)
            gt_all.add(norm)
        # 产出侧两维度归一化名称集
        prod_by_dim: dict[str, set[str]] = {"award": set(),
                                            "source_material": set()}
        for award in result.awards:
            norm = _normalize_name(award.get("name") or "")
            if norm:
                prod_by_dim["award"].add(norm)
        for source in result.sources:
            norm = _normalize_name(source.get("tag_name") or "")
            if norm:
                prod_by_dim["source_material"].add(norm)
        hits_all: set[str] = set()
        row: dict = {"tt": result.tt, "hits": [], "missed": [],
                     "false_positives": []}
        for dim, gt_cat in dim_names.items():
            gt_set = gt_by_dim[gt_cat]
            prod_set = prod_by_dim[gt_cat]
            hits = gt_set & prod_set
            hits_all |= hits
            gt_covered |= hits
            metrics = _prf(gt_set, prod_set, hits)
            if metrics is not None:
                dim_metrics[dim].setdefault("values", []).append(metrics)
        combined_metrics = _prf(
            gt_by_dim["award"] | gt_by_dim["source_material"],
            prod_by_dim["award"] | prod_by_dim["source_material"],
            hits_all)
        if combined_metrics is not None:
            dim_metrics["combined"].setdefault("values", []).append(
                combined_metrics)
        # combined 口径明细（名称经归一化，展示侧可用 gt_names 反查原名）
        gt_combined = (gt_by_dim["award"] | gt_by_dim["source_material"])
        prod_combined = (prod_by_dim["award"] | prod_by_dim["source_material"])
        row["hits"] = sorted(gt_combined & prod_combined)
        row["missed"] = sorted(gt_combined - prod_combined)
        row["false_positives"] = sorted(prod_combined - gt_combined)
        per_movie.append(row)

    def _macro(dim: str) -> dict | None:
        values = dim_metrics[dim].get("values") or []
        if not values:
            return None
        precisions = [v["precision"] for v in values
                      if v["precision"] is not None]
        recalls = [v["recall"] for v in values if v["recall"] is not None]
        f1s = [v["f1"] for v in values if v["f1"] is not None]
        return {
            "precision": (sum(precisions) / len(precisions))
            if precisions else None,
            "recall": (sum(recalls) / len(recalls)) if recalls else None,
            "f1": (sum(f1s) / len(f1s)) if f1s else None,
            "n": len(values),
        }

    awards_macro = _macro("awards")
    sources_macro = _macro("sources")
    combined_macro = _macro("combined")
    if not per_movie or (awards_macro is None and sources_macro is None
                        and combined_macro is None):
        return None  # 全程无有效片：整段 None（宁缺勿假）
    return {
        "dimensions": {
            "awards": awards_macro,
            "sources": sources_macro,
            "combined": combined_macro,
        },
        "coverage": (len(gt_covered) / len(gt_all)) if gt_all else None,
        "gt_movies": n_gt_movies,
        "produced_movies": len(per_movie),
        "per_movie": per_movie,
    }


def _prf(gt_set: set[str], prod_set: set[str],
         hits: set[str]) -> dict | None:
    """集合 P/R/F1（None≠0：该维度 GT 与产出双空 → None 不占位）。

    GT 空（该维度该片无真值）→ None（片不进该维度宏平均）；GT 非空而
    产出空 → precision None（分母 0 算不出）+ recall 0.0（真值一个没
    覆盖，是真实 0 分）；F1 双 None 时 None。
    """
    if not gt_set:
        return None
    precision = (len(hits) / len(prod_set)) if prod_set else None
    recall = len(hits) / len(gt_set)
    if precision is None or recall is None:
        f1 = None
    elif precision + recall == 0:
        f1 = 0.0
    else:
        f1 = 2 * precision * recall / (precision + recall)
    return {"precision": precision, "recall": recall, "f1": f1}


def _banner(meta: dict, total: int, done: int, n_failed: int) -> list[str]:
    """banner 聚合（list[str]）：部分运行 → 小样本（无评审段即无同模警示）。"""
    banner: list[str] = []
    if not (meta.get("status") == "succeeded" and done >= total):
        banner.append(BANNER_PARTIAL)
    if total and n_failed / total > 0.1:
        banner.append(_BANNER_SMALL_SAMPLE.format(
            detail=f"produce 失败 {n_failed}/{total}"))
    return banner


def _movie_row(result: "WebSearchMovieResult") -> dict:  # noqa: F821
    """单片行（movies 明细）：产出二分全量展示，含片级置信度、理由与证据。"""
    return {
        "tt": result.tt,
        "title": result.title,
        "ok": result.ok,
        "error": result.error,
        "awards": result.awards,
        "sources": result.sources,
        "evidence": result.evidence,
        "confidence": result.confidence,
        "elapsed_ms": result.elapsed_ms,
    }


def assemble_websearch_report(results: list["WebSearchMovieResult"],  # noqa: F821
                              meta: dict,
                              gt: dict[str, dict[str, float]] | None = None,
                              gt_names: dict[str, tuple[str, str]] | None = None
                              ) -> dict:
    """干跑结果 → report.json 结构（produce 统计型 + GT 对比段）。

    汇总口径：全部 ok 片产出计 awards/sources/new_ratio/
    avg_per_movie；置信度分母 = ok 片（失败片 None 不进分母——
    None≠0）。行序按 tt 稳定排序（跨 run 可比，不随并发调度漂移）。

    GT 对比：gt/gt_names 由运行器起跑快照传入（meta 不走 JSON 大对象
    派发链——运行时直接闭包进 job）；计算与口径见 `_gt_compare`。
    摘要三键（gt_precision/gt_recall/gt_f1）取 combined 宏平均（history
    单段读——与 produce 统计键同段，旧报告缺键 → None）。
    """
    results = sorted(results, key=lambda r: r.tt)
    movies: list[dict] = []
    ok_films: list[str] = []
    n_failed = 0
    n_awards = 0
    n_sources = 0
    n_with_hits = 0
    for result in results:
        if result.ok:
            ok_films.append(result.tt)
            n_awards += len(result.awards)
            n_sources += len(result.sources)
            if result.confidence == 1.0:
                n_with_hits += 1
        else:
            n_failed += 1
        movies.append(_movie_row(result))

    gt_section = _gt_compare(results, gt, gt_names)
    combined = (gt_section or {}).get("dimensions", {}).get("combined") or {}

    total = meta.get("total")
    if not isinstance(total, int):
        total = len(results)
    done = meta.get("done")
    if not isinstance(done, int):
        done = len(results)
    produced_total = n_awards + n_sources
    return {
        "schema_version": WEBSEARCH_REPORT_SCHEMA_VERSION,
        "status": meta.get("status"),
        "banner": _banner(meta, total, done, n_failed),
        "sample_accounting": {
            "total": total,
            "ok": len(ok_films),
            "failed": n_failed,
        },
        "summary": {
            "awards": n_awards,
            "sources": n_sources,
            "produced_total": produced_total,
            "new_ratio": (n_awards / produced_total) if produced_total else None,
            "confidence_with_hits": (n_with_hits / len(ok_films))
            if ok_films else None,
            "avg_per_movie": (produced_total / len(ok_films))
            if ok_films else None,
            "gt_precision": combined.get("precision"),
            "gt_recall": combined.get("recall"),
            "gt_f1": combined.get("f1"),
        },
        "produced_stats": _produced_stats(results),
        "gt": gt_section,
        "calibre": {
            "llm_model": meta.get("llm_model", ""),
            "embedding_model": meta.get("embedding_model", ""),
            "prompt_version": (meta.get("prompt") or {}).get("version"),
            "library_version": (meta.get("library") or {}).get("version"),
            "dataset_id": (meta.get("dataset") or {}).get("id"),
            "search_provider": (meta.get("policy") or {}).get("search_provider"),
        },
        "movies": movies,
        "failed_movies": [{"tt": r.tt, "error": r.error}
                           for r in results if not r.ok],
        "warnings": [str(meta["warning"])] if meta.get("warning") else [],
    }


def _produced_stats(results: list) -> dict:
    """产出量分布（成功片：awards+sources 的 min/median/max）。"""
    totals = [len(r.awards) + len(r.sources)
              for r in results if r.ok]
    return {
        "min": min(totals) if totals else None,
        "median": statistics.median(totals) if totals else None,
        "max": max(totals) if totals else None,
    }


# ---------------------------------------------------------------- 渲染

def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _pct(value) -> str:
    return "—" if value is None else f"{value:.1%}"


def render_websearch_report_md(report: dict) -> str:
    """report.json → report.md（Markdown，与闭环/开放同款三段式）。"""
    summary = report.get("summary") or {}
    banner = report.get("banner") or []
    lines: list[str] = ["# 联网搜索评测报告", ""]
    if banner:
        lines.append("> " + "  \n> ".join(banner))
        lines.append("")
    accounting = report.get("sample_accounting") or {}
    lines += [
        "## 样本",
        "",
        f"- 总片数：{accounting.get('total', '—')}"
        f"（成功 {_fmt(accounting.get('ok'))}"
        f" / 失败 {_fmt(accounting.get('failed'))}）",
        "",
        "## 汇总指标",
        "",
        f"- 奖项总数：{_fmt(summary.get('awards'))}",
        f"- 素材来源命中数：{_fmt(summary.get('sources'))}",
        f"- 产出总数：{_fmt(summary.get('produced_total'))}",
        f"- 新词占比：{_pct(summary.get('new_ratio'))}"
        "（奖项 / 产出总数）",
        f"- 有检索资料片占比：{_pct(summary.get('confidence_with_hits'))}"
        "（置信度 1.0 档）",
        f"- 片均产出：{_fmt(summary.get('avg_per_movie'))}",
        "",
    ]
    stats = report.get("produced_stats") or {}
    lines += [
        "## 产出量分布（成功片）",
        "",
        f"- 最少 {_fmt(stats.get('min'))} / 中位 {_fmt(stats.get('median'))}"
        f" / 最多 {_fmt(stats.get('max'))}",
        "",
    ]
    gt = report.get("gt")
    if gt:
        dims = gt.get("dimensions") or {}
        lines += [
            "## GT 对比（websearch-scores 真值，名称归一化匹配）",
            "",
            "分维度按片集合 P/R/F1 宏平均（None≠0：该维度 GT 空的片不进分母）：",
            "",
            "| 维度 | precision | recall | F1 | 参与片数 |",
            "| --- | --- | --- | --- | --- |",
        ]
        for dim in ("awards", "sources", "combined"):
            m = dims.get(dim) or {}
            lines.append(
                f"| {dim} | {_fmt(m.get('precision'))} | {_fmt(m.get('recall'))} "
                f"| {_fmt(m.get('f1'))} | {_fmt(m.get('n'))} |")
        lines += [
            "",
            f"- GT 覆盖率（GT 标签被任一片产出命中）：{_pct(gt.get('coverage'))}",
            f"- 参与对比：GT 片 {_fmt(gt.get('gt_movies'))}"
            f" / 产出片 {_fmt(gt.get('produced_movies'))}",
            "- 匹配口径：NFKC + 去空白 + 措辞变体归一 + 去尾缀「奖」后"
            "精确比对（GT 名称与检索抽取名称存在系统性措辞微差——如"
            "「美国金球奖」/金球奖缺「电影类」、威尼斯/柏林缺「国际」、"
            "化装/化妆、音响/混音，精确匹配会低估）",
            "",
        ]
        per_movie = gt.get("per_movie") or []
        if per_movie:
            lines += [
                "### GT 逐片对比",
                "",
                "| 影片 | 命中 | 漏检（GT 有 / 产出无） | 假阳性（产出有 / GT 无） |",
                "| --- | --- | --- | --- |",
            ]
            for row in per_movie:
                hits = row.get("hits") or []
                missed = row.get("missed") or []
                fps = row.get("false_positives") or []
                lines.append(
                    f"| {row.get('tt')} | {'、'.join(hits) if hits else '—'}"
                    f" | {'、'.join(missed) if missed else '—'}"
                    f" | {'、'.join(fps) if fps else '—'} |")
            lines.append("")
    calibre = report.get("calibre") or {}
    lines += [
        "## 口径",
        "",
        f"- LLM 模型：{calibre.get('llm_model') or '—'}",
        f"- 嵌入模型：{calibre.get('embedding_model') or '—'}",
        f"- prompt 版本：{calibre.get('prompt_version') or '—'}"
        f"（mode=websearch）",
        f"- 标签库版本：{calibre.get('library_version') or '—'}",
        f"- 数据集：{calibre.get('dataset_id') or '—'}",
        f"- 搜索供应商：{calibre.get('search_provider') or '—'}",
        "",
        "## 逐片明细",
        "",
    ]
    for row in report.get("movies") or []:
        if not row.get("ok"):
            continue
        lines.append(f"### {row.get('tt')} {_fmt(row.get('title'))}")
        lines.append("")
        lines.append(f"- 置信度：{_fmt(row.get('confidence'))}"
                     f"（1=有检索资料）；耗时 {row.get('elapsed_ms', '—')}ms")
        awards = row.get("awards") or []
        if awards:
            lines.append(f"- 奖项新词（{len(awards)} 条）：")
            lines += [f"  - {a.get('name')}：{a.get('reason') or '—'}"
                      for a in awards]
        else:
            lines.append("- 奖项新词：无")
        sources = row.get("sources") or []
        if sources:
            lines.append(f"- 素材来源（{len(sources)} 条）：")
            lines += [f"  - {s.get('tag_name')}（{s.get('tag_id')}）："
                      f"{s.get('reason') or '—'}" for s in sources]
        else:
            lines.append("- 素材来源：无")
        evidence = row.get("evidence") or []
        if evidence:
            lines.append(f"- 检索证据（{len(evidence)} 条）：")
            for ev in evidence:
                desc = ev.get("description") or "—"
                url = ev.get("url")
                if url:
                    lines.append(f"  - {desc}\n    <{url}>")
                else:
                    lines.append(f"  - {desc}")
        else:
            lines.append("- 检索证据：无")
        lines.append("")
    failed = report.get("failed_movies") or []
    if failed:
        lines += [
            "",
            "## 失败影片",
            "",
        ]
        for row in failed:
            lines.append(f"- {row.get('tt')}：{row.get('error')}")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- 落盘与历史摘要

def write_websearch_report(run_dir: Path, report: dict) -> None:
    """报告三件套落盘：report.json / report.md / metrics.csv。

    长表行 `metric,value,n`：五统计键 + GT 三键（combined 宏平均）。
    写序在 meta/raw 之后（worker 终态序），读侧（history →
    _read_websearch_summary）对缺失/截断的 report.json 容错。
    """
    _dump_json(run_dir / "report.json", report)
    (run_dir / "report.md").write_text(render_websearch_report_md(report),
                                       encoding="utf-8")
    summary = report.get("summary") or {}
    gt = report.get("gt") or {}
    dims = gt.get("dimensions") or {}
    combined = dims.get("combined") or {}
    gt_n = combined.get("n")
    with open(run_dir / "metrics.csv", "w", encoding="utf-8",
              newline="") as f:
        writer = csv.writer(f)
        writer.writerow(_CSV_HEADER)
        for metric, value, n in (
                ("awards", summary.get("awards"),
                 report.get("sample_accounting", {}).get("ok")),
                ("sources", summary.get("sources"),
                 report.get("sample_accounting", {}).get("ok")),
                ("new_ratio", summary.get("new_ratio"),
                 summary.get("produced_total")),
                ("confidence_with_hits",
                 summary.get("confidence_with_hits"),
                 report.get("sample_accounting", {}).get("ok")),
                ("avg_per_movie", summary.get("avg_per_movie"),
                 report.get("sample_accounting", {}).get("ok")),
                ("gt_precision", summary.get("gt_precision"), gt_n),
                ("gt_recall", summary.get("gt_recall"), gt_n),
                ("gt_f1", summary.get("gt_f1"), gt_n)):
            writer.writerow([metric, value if value is not None else "", n])


def _read_websearch_summary(run_dir: Path) -> dict:
    """report.json → 历史摘要键（produce 五统计键 + GT 三键）。

    直读 summary；report.json 缺失/损坏/缺段 → 对应键 None，不报错
    （宁缺勿假）。schema<2 的旧报告无 GT 键 → None（调用方先经
    `upgrade_websearch_report` 惰性升级可补全——见 orchestration）。
    """
    summary = {"awards": None, "sources": None, "new_ratio": None,
               "confidence_with_hits": None, "avg_per_movie": None,
               "gt_precision": None, "gt_recall": None, "gt_f1": None}
    try:
        report = json.loads((run_dir / "report.json")
                            .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return summary
    if not isinstance(report, dict):
        return summary

    def _numeric(value):
        return value if isinstance(value, (int, float)) and not isinstance(
            value, bool) else None

    head = report.get("summary")
    if isinstance(head, dict):
        for key in summary:
            summary[key] = _numeric(head.get(key))
    return summary


def upgrade_websearch_report(run_dir: Path) -> bool:
    """schema<2 的旧 report 三件套惰性升级（读侧触发，镜像开放报告）。

    旧运行（v1）无 GT 对比段；读取历史/报告时若 schema_version<2 且
    meta.json 存在 gt 快照（v2 起运行器写入 meta），从 raw_results.json
    重建三件套补全 gt 段。无 gt 快照（真·旧 run）→ 仅升 schema 号重落
    盘（gt 键为 None，摘要三键 None——「暂无」而非报错）。

    返回是否发生了升级（v2 原样 / 不可恢复 → False 不动盘上文件）。
    """
    try:
        report = json.loads((run_dir / "report.json")
                            .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(report, dict):
        return False
    if report.get("schema_version") == WEBSEARCH_REPORT_SCHEMA_VERSION:
        return False
    try:
        meta = json.loads((run_dir / "meta.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        meta = None
    raw: list = []
    try:
        raw = json.loads((run_dir / "raw_results.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    if not isinstance(raw, list):
        return False  # 无原始产出可重建：宁可不升级也不造数据
    # 局部 import 防循环（websearch_service 顶层 import 本模块）
    from tagplatform.services.eval.websearch_service import (
        WebSearchMovieResult,
    )
    results = [WebSearchMovieResult(**row) for row in raw]
    gt_snapshot = (meta or {}).get("gt") if isinstance(meta, dict) else None
    gt = gt_names = None
    if isinstance(gt_snapshot, dict):
        gt = gt_snapshot.get("movies")
        names = gt_snapshot.get("names")
        if isinstance(names, dict):
            gt_names = {str(k): (v.get("name"), v.get("category"))
                        for k, v in names.items()
                        if isinstance(v, dict) and v.get("name")}
    report = assemble_websearch_report(results, meta or {}, gt=gt,
                                       gt_names=gt_names)
    write_websearch_report(run_dir, report)
    return True
