"""联网搜索评测报告：produce 统计型（无评审，报告重设计 2026-12 同期）。

开放评测报告有评审段（judge 三维分/通过率/数量漏斗）；联网搜索没有
评审步骤——产出是「检索 + 抽取」的统计型事实（奖项新词 + 库内素材
来源命中），本报告只做 produce 统计：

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

banner 口径与闭环/开放同款：非 succeeded 或 done < total → 部分运行
警示；失败超 10% 小样本警示。行序按 tt 稳定排序（运行器 results 是
线程池完成序，报告落盘要可跨 run 对比，不随并发调度漂移）。

历史摘要五键（`_read_websearch_summary`，history() 消费）：
awards / sources / new_ratio / confidence_with_hits / avg_per_movie
（片均产出 = 总行数 / 成功片数）——report.json 缺失/截断 → 全 None
（宁缺勿假）。
"""

from __future__ import annotations

import csv
import json
import statistics
from pathlib import Path

from tagplatform.services.eval.report import BANNER_PARTIAL, _dump_json

__all__ = [
    "WEBSEARCH_REPORT_SCHEMA_VERSION",
    "assemble_websearch_report",
    "render_websearch_report_md",
    "write_websearch_report",
]

# report.json 口径版本（读侧按此容错；首版即 1）
WEBSEARCH_REPORT_SCHEMA_VERSION = 1

# 小样本警示（与开放报告同文案口径）
_BANNER_SMALL_SAMPLE = ("小样本警示：{detail}，占比超 10%——成功样本少，"
                        "指标代表性有限，谨慎引用")

# metrics.csv 长表列（统计型：metric,value,n）
_CSV_HEADER = ("metric", "value", "n")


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
                              meta: dict) -> dict:
    """干跑结果 → report.json 结构（produce 统计型，report.md 同数据）。

    汇总口径：全部 ok 片产出计 awards/sources/new_ratio/
    avg_per_movie；置信度分母 = ok 片（失败片 None 不进分母——
    None≠0）。行序按 tt 稳定排序（跨 run 可比，不随并发调度漂移）。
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
        },
        "produced_stats": _produced_stats(results),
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

    长表行 `metric,value,n`：五统计键。写序在 meta/raw 之后（worker
    终态序），读侧（history → _read_websearch_summary）对缺失/截断的
    report.json 容错。
    """
    _dump_json(run_dir / "report.json", report)
    (run_dir / "report.md").write_text(render_websearch_report_md(report),
                                       encoding="utf-8")
    summary = report.get("summary") or {}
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
                 report.get("sample_accounting", {}).get("ok"))):
            writer.writerow([metric, value if value is not None else "", n])


def _read_websearch_summary(run_dir: Path) -> dict:
    """report.json → 历史摘要五键（awards / sources / new_ratio /
    confidence_with_hits / avg_per_movie）。

    直读 summary；report.json 缺失/损坏/缺段 → 对应键 None，不报错
    （宁缺勿假）。schema 首版即当前版，无升级分支。
    """
    summary = {"awards": None, "sources": None, "new_ratio": None,
               "confidence_with_hits": None, "avg_per_movie": None}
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
