"""联网搜索评测报告（v6：按目录指标 + 过滤漏斗，报告重设计 2026-12 同期）。

联网评测以「影片 × 目录」为比对单元：真值是 Task 7 新格式的
`{movieId: {dirName: [tagName, …]}}`，产出按目录分组（单片结果行的
directories 列表，Task 10 运行器经 `_movie_directories` 组装）。报告做
三段：总体三键 + 目录指标表 + 过滤漏斗。口径钉死：

- **归一化名称匹配**：比对沿用 `_normalize_name`（NFKC + 去全部空白 +
  去尾缀「奖」0..n 次）——检索抽取的名称与真值名称存在系统性措辞微差
  （实测 Godfather 约 10/13 条仅差尾缀「奖」或全半角），精确匹配会严重
  低估；
- **单片 × 单目录集合指标**（`_prf`，None≠0 纪律）：该组合 GT 为空 →
  不进分母（不是 0 分）；GT 非空而产出空 → precision None（分母 0）
  + recall 0.0（真零分）；F1 先按单片算再平均；
- **目录级 / 列表级宏平均**：各自有效组合指标的算术平均（precision /
  recall / f1 分别平均，None 不进平均）；`n_movies` = 该目录下 GT 非空
  且 produce 成功的片数；
- **漏斗**（v6 行才有）：kept = 全部产出标签数；raw = kept + 被过滤
  条数；tag_valid = kept + 过滤原因不等于 CAUSE_CITATION 的条数——
  引用过滤（未引用有效资料）是「资料没引到」的正常丢失，格式/重名/
  越清单等过滤才是管线缺陷，与保留标签同侧计入 tag_valid；没有任何
  目录条目带 keyword_source 键（v5 行）→ funnel None；
- **被过滤标签**（dropped）：全部被过滤行带 tt / dir_name 落盘（单片
  行里逐目录已有，顶层是跨片汇总）；
- **mismatched_gt_tags**：真值里不在固定值目录标签清单内的名称
  （起跑时记入 meta["gt"]["mismatched"]，报告原样透出）。

banner 口径与闭环/开放同款：非 succeeded 或 done < total → 部分运行
警示；失败超 10% 小样本警示。行序按 tt 稳定排序（运行器 results 是
线程池完成序，报告落盘要可跨 run 对比，不随并发调度漂移）。

历史摘要键（`_read_websearch_summary`，history() 消费）：precision /
recall / f1（列表级宏平均）——report.json 缺失/截断 → 全 None（宁缺勿假）。
"""

from __future__ import annotations

import csv
import json
import re
import unicodedata
from pathlib import Path

from tagplatform.services.eval.report import BANNER_PARTIAL, _dump_json
from tagplatform.services.generation.websearch.parse import CAUSE_CITATION

__all__ = [
    "WEBSEARCH_REPORT_SCHEMA_VERSION",
    "assemble_websearch_report",
    "render_websearch_report_md",
    "write_websearch_report",
]

# report.json 口径版本（读侧按此容错）。3 = 按目录指标 + 过滤漏斗重构
# （v6 新流程）；旧 schema 报告读侧 410 停用（无升级路径——结果行形态
# 已变，旧 raw 不可重算，见 orchestration.get_websearch_run_report）
WEBSEARCH_REPORT_SCHEMA_VERSION = 3

# 小样本警示（与开放报告同文案口径）
_BANNER_SMALL_SAMPLE = ("小样本警示：{detail}，占比超 10%——成功样本少，"
                        "指标代表性有限，谨慎引用")

# metrics.csv 长表列（metric,value,n）
_CSV_HEADER = ("metric", "value", "n")

# ---------------------------------------------------------------- 名称归一化

# 归一化去尾缀「奖」：0..n 次（「金球奖」→「金球」，真值侧部分名称本身
# 不带「奖」、产出侧常带，双向归一后精确比对）
_AWARD_SUFFIX = re.compile(r"奖+$")


def _normalize_name(name: str) -> str:
    """真值/产出名称 → 归一化形态（比对键）。

    检索抽取的名称与真值名称存在系统性措辞微差（实测 Godfather 约
    10/13 条仅差尾缀「奖」或全半角），精确匹配会严重低估。归一化 =
    NFKC（全半角/兼容形态统一）+ 去全部空白 + 去尾缀「奖」（0..n 次）。
    措辞别名（最佳原创配乐↔最佳配乐等）**不走代码折叠**（2026-12-18
    用户拍板：别名加在 GT 文件的多名称行里，"|"分隔命中任一算对）——
    别名清单是评测数据的一部分，显式可编辑，不藏在比对逻辑里。
    """
    folded = unicodedata.normalize("NFKC", str(name or ""))
    folded = "".join(folded.split())  # 去全部空白（含全角空格）
    return _AWARD_SUFFIX.sub("", folded)


def _prf(hits_prod: int, hits_gt: int, prod_n: int, gt_n: int) -> dict | None:
    """集合 P/R/F1（None≠0：该维度 GT 与产出双空 → None 不占位）。

    计数口径（2026-12-18 多真值行起）分侧而异：precision 分子=命中的
    **产出键数**（一条产出至多消掉一行真值，重复真值行不虚增）；recall
    分子=命中的**真值条目数**（一条含 `|` 的多名称真值是一行，命中任一
    别名整行命中，分母不因别名数膨胀）。GT 条目 0（该片该目录无真值）
    → None（组合不进宏平均）；GT 非空而产出空 → precision None（分母 0
    算不出）+ recall 0.0（真值一个没覆盖，是真实 0 分）；F1 双 None 时
    None，P+R=0 时 0.0。
    """
    if not gt_n:
        return None
    precision = (hits_prod / prod_n) if prod_n else None
    recall = hits_gt / gt_n
    if precision is None or recall is None:
        f1 = None
    elif precision + recall == 0:
        f1 = 0.0
    else:
        f1 = 2 * precision * recall / (precision + recall)
    return {"precision": precision, "recall": recall, "f1": f1}


def _gt_items(gt_names: list) -> list[tuple[str, set[str]]]:
    """真值清单 → [(原名, 可接受归一键集合)]。

    名称支持 `|` 分隔多个可接受写法（2026-12-18 用户口径：命中任一别名
    整行算对）——一行多名称是**一条真值**，召回分母按条目数计。归一后
    为空的写法跳过；整个条目所有写法都为空 → 不进条目（与旧行为一致：
    空键真值不影响分母）。
    """
    items: list[tuple[str, set[str]]] = []
    for name in gt_names:
        keys = {k for k in (_normalize_name(part)
                            for part in str(name or "").split("|")) if k}
        if keys:
            items.append((name, keys))
    return items


def _compare_dir(gt_names: list, produced_names: list) -> dict:
    """单片 × 单目录的集合比对（_prf 口径 + 命中/漏检/多检清单）。

    比对键一律经 `_normalize_name`；真值按 `_gt_items` 展开（`|` 多名称
    一条真值，命中任一别名算对）；命中/漏检取**真值原名**（与漏检同侧
    可读，多名称行显示原始 `a|b` 串）、多检取产出原名。GT 为空（该片该
    目录无真值）→ 不比对（None≠0）：指标全 None、三个清单为空——产出
    行本身仍随 tags 展示。
    """
    gt_items = _gt_items(gt_names)
    covered: set[str] = set()
    for _, keys in gt_items:
        covered |= keys
    prod_norm: dict[str, str] = {}
    for name in produced_names:
        key = _normalize_name(name)
        if key and key not in prod_norm:
            prod_norm[key] = name
    base = {"n_gt": len(gt_names), "n_produced": len(produced_names)}
    if not gt_items:
        return {**base, "hits": [], "missed": [], "false_positives": [],
                "precision": None, "recall": None, "f1": None}
    hit_keys = covered & prod_norm.keys()
    hits = sorted(name for name, keys in gt_items if keys & prod_norm.keys())
    missed = sorted(name for name, keys in gt_items
                    if not (keys & prod_norm.keys()))
    return {**base,
            "hits": hits,
            "missed": missed,
            "false_positives": sorted(prod_norm[key]
                                      for key in prod_norm.keys()
                                      - covered),
            **_prf(len(hit_keys), len(hits), len(prod_norm), len(gt_items))}


def _macro(values: list, key: str) -> float | None:
    """宏平均：有效组合指标的算术平均（None 不进平均；全空 → None）。"""
    nums = [value[key] for value in values if value[key] is not None]
    return (sum(nums) / len(nums)) if nums else None


def _banner(meta: dict, total: int, done: int, n_failed: int) -> list[str]:
    """banner 聚合（list[str]）：部分运行 → 小样本（无评审段即无同模警示）。"""
    banner: list[str] = []
    if not (meta.get("status") == "succeeded" and done >= total):
        banner.append(BANNER_PARTIAL)
    if total and n_failed / total > 0.1:
        banner.append(_BANNER_SMALL_SAMPLE.format(
            detail=f"produce 失败 {n_failed}/{total}"))
    return banner


def _calibre_provider(meta: dict) -> str | None:
    """calibre 的搜索供应商归一：多选列表 join（如「bocha、baidu」），
    旧 run 的单值 str 直通，缺省 → None（前端 WebSearchRunDetail 吃字符串）。"""
    policy = meta.get("policy") or {}
    providers = policy.get("search_providers")
    if isinstance(providers, list) and providers:
        return "、".join(str(p) for p in providers)
    return policy.get("search_provider")


# ---------------------------------------------------------------- 报告组装

def assemble_websearch_report(results: list["WebSearchMovieResult"],  # noqa: F821
                              meta: dict,
                              gt: dict | None = None) -> dict:
    """干跑结果 → report.json 结构（按目录指标 + 过滤漏斗）。

    `gt` 即运行器写入的 meta["gt"] 快照：`{"directories": [dirName, …],
    "tags": {movieId: {dirName: [tagName, …]}}, "mismatched": […]}`。
    目录指标表按 gt["directories"] 的顺序出（起跑时按库序固化）；无 gt
    快照（gt=None）时按结果行里首次出现的目录序兜底。单片行的目录条目
    原样保留（dir_id/keyword_source/queries/hit_count/note/tags/dropped
    ——v5 行没有 keyword_source/keywords/elapsed_ms 键）并补上比对
    八键（n_gt/n_produced/hits/missed/false_positives/P/R/F1）。
    行序按 tt 稳定排序（跨 run 可比，不随并发调度漂移）。
    """
    results = sorted(results, key=lambda r: r.tt)
    gt_tags = (gt or {}).get("tags") or {}
    combos: dict[str, list[dict]] = {}
    movies: list[dict] = []
    n_failed = 0
    n_ok = 0
    kept = 0
    raw_count = 0
    tag_valid_count = 0
    has_flow_key = False
    dropped_rows: list[dict] = []
    for result in results:
        row = {"tt": result.tt, "title": result.title, "ok": result.ok,
               "error": result.error, "elapsed_ms": result.elapsed_ms,
               "directories": [dict(entry) for entry in result.directories]}
        if result.ok:
            n_ok += 1
            for entry in row["directories"]:
                tags = entry.get("tags") or []
                dropped = entry.get("dropped") or []
                # 漏斗是 v6/v7 口径（v5 行 → None）：v6 行带 keyword_source
                # 键、v7 行带 tool_rounds 键（二者都由 producer 落审计）
                if "keyword_source" in entry or "tool_rounds" in entry:
                    has_flow_key = True
                kept += len(tags)
                raw_count += len(tags) + len(dropped)
                tag_valid_count += len(tags) + sum(
                    1 for item in dropped
                    if item.get("cause") != CAUSE_CITATION)
                for item in dropped:
                    dropped_rows.append({"tt": result.tt,
                                         "dir_name": entry.get("dir_name"),
                                         **item})
                produced_names = [tag.get("tag_name") or "" for tag in tags]
                gt_names = (gt_tags.get(result.tt) or {}).get(
                    entry.get("dir_name")) or []
                entry.update(_compare_dir(gt_names, produced_names))
                combos.setdefault(entry.get("dir_name"), []).append(entry)
        else:
            n_failed += 1
        movies.append(row)

    # 目录指标表：gt["directories"] 顺序优先（起跑库序固化），结果行里
    # 出现但真值未列的目录（无真值口径）按首现序排在后面
    order = list((gt or {}).get("directories") or [])
    order += [name for name in combos if name not in order]
    directories = []
    all_precisions: list[float] = []
    all_recalls: list[float] = []
    all_f1s: list[float] = []
    for dir_name in order:
        rows = combos.get(dir_name, [])
        metrics = {"precision": _macro(rows, "precision"),
                   "recall": _macro(rows, "recall"),
                   "f1": _macro(rows, "f1")}
        directories.append({"dir_name": dir_name,
                            "n_movies": sum(1 for r in rows if r["n_gt"]),
                            **metrics})
        all_precisions += [r["precision"] for r in rows
                           if r["precision"] is not None]
        all_recalls += [r["recall"] for r in rows if r["recall"] is not None]
        all_f1s += [r["f1"] for r in rows if r["f1"] is not None]

    total = meta.get("total")
    if not isinstance(total, int):
        total = len(results)
    done = meta.get("done")
    if not isinstance(done, int):
        done = len(results)
    return {
        "schema_version": WEBSEARCH_REPORT_SCHEMA_VERSION,
        "status": meta.get("status"),
        "banner": _banner(meta, total, done, n_failed),
        "sample_accounting": {
            "total": total,
            "ok": n_ok,
            "failed": n_failed,
        },
        "summary": {
            "precision": (sum(all_precisions) / len(all_precisions))
            if all_precisions else None,
            "recall": (sum(all_recalls) / len(all_recalls))
            if all_recalls else None,
            "f1": (sum(all_f1s) / len(all_f1s)) if all_f1s else None,
        },
        "directories": directories,
        # 漏斗是 v6/v7 口径（目录条目带 keyword_source/tool_rounds 才有；
        # v5 行 → None）
        "funnel": ({"raw": raw_count, "tag_valid": tag_valid_count,
                    "kept": kept} if has_flow_key else None),
        "dropped": dropped_rows,
        "mismatched_gt_tags": list((gt or {}).get("mismatched") or []),
        "calibre": {
            "llm_model": meta.get("llm_model", ""),
            "embedding_model": meta.get("embedding_model", ""),
            "prompt_version": (meta.get("prompt") or {}).get("version"),
            "flow": (meta.get("prompt") or {}).get("flow"),
            "keyword_source": (meta.get("prompt") or {}).get("keyword_source"),
            "library_version": (meta.get("library") or {}).get("version"),
            "dataset_id": (meta.get("dataset") or {}).get("id"),
            "search_provider": _calibre_provider(meta),
        },
        "movies": movies,
        "failed_movies": [{"tt": r.tt, "error": r.error}
                          for r in results if not r.ok],
        "warnings": [str(meta["warning"])] if meta.get("warning") else [],
    }


# ---------------------------------------------------------------- 渲染

def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def render_websearch_report_md(report: dict) -> str:
    """report.json → report.md（Markdown，与闭环/开放同款分段式）。"""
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
        "## 总体指标",
        "",
        f"- 精确率：{_fmt(summary.get('precision'))}",
        f"- 召回率：{_fmt(summary.get('recall'))}",
        f"- F1：{_fmt(summary.get('f1'))}",
        "",
        "## 目录指标",
        "",
        "按片 × 目录集合比对后取算术平均（F1 先按单片算再平均；"
        "None≠0：该片该目录无真值 → 不进分母）：",
        "",
        "| 目录 | 片数 | precision | recall | F1 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in report.get("directories") or []:
        lines.append(
            f"| {row.get('dir_name')} | {_fmt(row.get('n_movies'))} "
            f"| {_fmt(row.get('precision'))} | {_fmt(row.get('recall'))} "
            f"| {_fmt(row.get('f1'))} |")
    lines.append("")
    funnel = report.get("funnel")
    if funnel is not None:
        dropped = report.get("dropped") or []
        lines += [
            "## 漏斗",
            "",
            f"- 原始产出：{_fmt(funnel.get('raw'))}"
            f"（含被过滤 {_fmt(len(dropped))} 条）",
            f"- 有效标签：{_fmt(funnel.get('tag_valid'))}"
            "（保留 + 非引用原因过滤——引用过滤是「资料没引到」的正常丢失）",
            f"- 保留：{_fmt(funnel.get('kept'))}",
            "",
        ]
    dropped = report.get("dropped") or []
    if dropped:
        lines += [
            "## 被过滤标签",
            "",
            "| 影片 | 目录 | 标签 | 原因 | cause |",
            "| --- | --- | --- | --- | --- |",
        ]
        for row in dropped:
            lines.append(
                f"| {row.get('tt')} | {row.get('dir_name')} "
                f"| {row.get('tag_name')} | {_fmt(row.get('reason'))} "
                f"| {_fmt(row.get('cause'))} |")
        lines.append("")
    mismatched = report.get("mismatched_gt_tags") or []
    if mismatched:
        lines += [
            "## 真值不一致名称",
            "",
            "以下真值名称不在所在固定值目录的标签清单里"
            "（起跑时记录，报告不参与比对排除）：",
            "",
        ]
        for row in mismatched:
            lines.append(f"- {row.get('dir_name')}：{row.get('tag_name')}")
        lines.append("")
    calibre = report.get("calibre") or {}
    flow = calibre.get("flow")
    if flow == "v7":
        flow_line = "流程：v7（function calling 智能体，检索词由模型自主决定）"
    else:
        flow_line = (f"流程：{_fmt(flow)}"
                     f"（关键字来源：{_fmt(calibre.get('keyword_source'))}）")
    lines += [
        "## 口径",
        "",
        f"- {flow_line}",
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
        for entry in row.get("directories") or []:
            hits = entry.get("hits") or []
            missed = entry.get("missed") or []
            fps = entry.get("false_positives") or []
            elapsed = ("" if entry.get("elapsed_ms") is None
                       else f"；耗时 {entry['elapsed_ms']}ms")
            rounds = entry.get("tool_round_count")
            tools = ("" if rounds is None
                     else f"；检索轮次 {rounds}"
                     f"（命中 {entry.get('hit_count')}）")
            lines.append(
                f"- {entry.get('dir_name')}"
                f"（P={_fmt(entry.get('precision'))} / "
                f"R={_fmt(entry.get('recall'))} / "
                f"F1={_fmt(entry.get('f1'))}；"
                f"命中 {len(hits)} / 漏检 {len(missed)} / 多检 {len(fps)}"
                f"{elapsed}{tools}）")
            if hits:
                lines.append(f"  - 命中：{'、'.join(hits)}")
            if missed:
                lines.append(f"  - 漏检：{'、'.join(missed)}")
            if fps:
                lines.append(f"  - 多检：{'、'.join(fps)}")
            note = entry.get("note")
            if note:
                lines.append(f"  - 备注：{note}")
            for tag in entry.get("tags") or []:
                lines.append(f"  - {tag.get('tag_name')}"
                             f"（{tag.get('tag_id') or '新词'}，"
                             f"{tag.get('tag_type') or '—'}）："
                             f"{tag.get('reason') or '—'}")
            for item in entry.get("dropped") or []:
                lines.append(f"  - [被过滤] {item.get('tag_name')}："
                             f"{item.get('reason') or '—'}"
                             f"（{item.get('cause') or '—'}）")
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

    长表行 `metric,value,n`：总体三键（n = 各指标的有效组合数）+ 目录
    三键（n = 目录参与片数）+ 漏斗三键。写序在 meta/raw 之后（worker
    终态序），读侧（history → _read_websearch_summary）对缺失/截断的
    report.json 容错。
    """
    _dump_json(run_dir / "report.json", report)
    (run_dir / "report.md").write_text(render_websearch_report_md(report),
                                       encoding="utf-8")
    movies = report.get("movies") or []
    entries = [entry for row in movies for entry in row.get("directories") or []]
    summary = report.get("summary") or {}
    with open(run_dir / "metrics.csv", "w", encoding="utf-8",
              newline="") as f:
        writer = csv.writer(f)
        writer.writerow(_CSV_HEADER)
        rows: list[tuple] = []
        for key in ("precision", "recall", "f1"):
            n = sum(1 for entry in entries if entry.get(key) is not None)
            rows.append((key, summary.get(key), n))
        for directory in report.get("directories") or []:
            for key in ("precision", "recall", "f1"):
                rows.append((f"{directory.get('dir_name')}/{key}",
                             directory.get(key), directory.get("n_movies")))
        funnel = report.get("funnel") or {}
        for key in ("raw", "tag_valid", "kept"):
            if key in funnel:
                rows.append((key, funnel.get(key), ""))
        for metric, value, n in rows:
            writer.writerow([metric, value if value is not None else "", n])


def _read_websearch_summary(run_dir: Path) -> dict:
    """report.json → 历史摘要键（总体三键 precision / recall / f1）。

    直读 summary；report.json 缺失/损坏/缺段 → 对应键 None，不报错
    （宁缺勿假）。schema<3 的旧报告无该三键 → None。
    """
    summary = {"precision": None, "recall": None, "f1": None}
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
