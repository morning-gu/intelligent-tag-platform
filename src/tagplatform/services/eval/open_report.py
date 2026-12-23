"""从最终挂载与独立评审汇总。生产漏斗仅消费同版本审计。"""

import csv
import json
from collections import Counter
from dataclasses import asdict
from statistics import median

from tagplatform.services.generation.open import OPEN_PIPELINE_VERSION
from tagplatform.services.tags.value_scoring import format_score

from .report import _dump_json
from .tag_quality import DIMENSIONS, dimension, quality_metrics, ratio

OPEN_REPORT_SCHEMA_VERSION = 4
SOURCES = dict(
    stage1="一阶段",
    stage2="二阶段",
    character="角色生成",
    web_derived="衍生梗",
    web_generic="通用热梗",
)
RATES = {
    "merge_keep_rate": ("merged", "raw"),
    "judge_coverage": ("verdicts", "judge_input"),
    "judge_pass_rate": ("judge_passed", "judge_input"),
    "judge_pass_rate_scored": ("judge_passed", "verdicts"),
    "cluster_keep_rate": ("cluster_kept", "judge_passed"),
    "semantic_dedup_keep_rate": ("semantic_dedup_kept", "semantic_dedup_input"),
    "rank_keep_rate": ("rank_kept", "semantic_dedup_kept"),
    "dir_mount_rate": ("final", "rank_kept"),
    "final_keep_rate": ("final", "raw"),
}


def _audit_summary(a):
    """舍弃请求原文与关键帧，实时报告仅缓存计数与三维分。"""
    if a.get("version") != OPEN_PIPELINE_VERSION:
        raise ValueError("审计版本不符")
    char_audit = a.get("character") or {}
    char_requests = char_audit.get("requests") or ()
    char_raw = (
        sum(r.get("items", 0) for r in char_requests)
        if char_requests
        else char_audit.get("items", 0)
    )
    raw = (
        a["stage1"].get("raw_items", 0)
        + a["stage2"].get("items", 0)
        + char_raw
        + sum(a["web_search"].get(k, {}).get("submitted", 0) for k in ("derived", "generic"))
    )
    verdict_map = a["judge"].get("verdicts", {})
    scores = list(verdict_map.values())
    passed = sum(v["score_pass"] is True for v in scores)
    stages = Counter(d["stage"] for d in a["dropped"])
    before_judge = a.get("params", {}).get("cluster_before_judge", False)
    submitted = set(a["judge"].get("input_ids", ()))
    dedup_input = passed if before_judge else passed - stages["clustering"]
    final = len(a["accepted"])
    counts = dict(
        raw=raw,
        merged=len(a["candidates"]),
        judge_input=len(submitted) if before_judge else len(a["candidates"]),
        verdicts=len(scores),
        judge_passed=passed,
        semantic_dedup_input=dedup_input,
        semantic_dedup_kept=dedup_input - stages["semantic_dedup"],
        rank_kept=final,
        final=final,
    )
    if "initial_bands" in a["library"]:
        counts.update(
            library_suspects=a["library"]["initial_bands"].get("suspect", 0),
            library_verified=sum(row.get("verified_same") is not None for row in a["library"]["align"]),
            library_equivalent=sum(row.get("verified_same") is True for row in a["library"]["align"]),
        )
    if before_judge:
        if "clustering" in a:
            stage1_merged = a["clustering"].get("candidate_count", 0)
            stage1_kept = stage1_merged - stages["clustering"]
        else:
            first = {c["candidate_id"] for c in a["candidates"] if c["source"] == "stage1"}
            stage1_merged = len(first)
            stage1_kept = len(first & submitted)
        counts.update(stage1_merged=stage1_merged, stage1_kept=stage1_kept)
    char_cids = {
        c["candidate_id"] for c in a.get("candidates", ()) if c.get("source") == "character"
    }
    char_submitted = char_cids & submitted if submitted else char_cids
    char_verdicts = [verdict_map[cid] for cid in char_submitted if cid in verdict_map]
    char_stats = dict(
        eligible_characters=char_audit.get("eligible_characters", 0),
        sent_characters=char_audit.get("sent_characters", 0),
        covered_characters=len(
            {
                r["target_id"]
                for r in a.get("accepted", ())
                if r.get("target_type") == "character" and r.get("target_id")
            }
        ),
        judge_input=len(char_submitted),
        verdicts=len(char_verdicts),
        judge_passed=sum(v["score_pass"] is True for v in char_verdicts),
    )
    return (
        counts,
        a["library"].get("bands", {}),
        Counter(d["why"] for d in a["dropped"]),
        [{k: v[k] for k in DIMENSIONS} for v in scores],
        char_stats,
    )


def summarize_open_judge(audits):
    return _combine(_audit_summary(a) for a in audits)


def _combine(summaries):
    counts, bands, drops, char_counts = Counter(), Counter(), Counter(), Counter()
    verdicts = []
    for entry in summaries:
        funnel, matches, reasons, rows = entry[:4]
        char_stats = entry[4] if len(entry) > 4 else {}
        counts.update(funnel)
        bands.update(matches)
        drops.update(reasons)
        verdicts.extend(rows)
        char_counts.update(char_stats)
    scores = {}
    for axis in DIMENSIONS:
        m = dimension([v[axis] for v in verdicts])
        scores[axis] = dict(
            n=len(verdicts) - m.undetermined,
            average=m.average,
            distribution=m.distribution,
            null=m.undetermined,
        )
    funnel = None
    if counts:
        # 重试后每片只汇总最终结果。沿用旧片实际送评和进入判重的数量。
        before_judge = "stage1_merged" in counts
        counts["cluster_kept"] = counts["judge_input" if before_judge else "semantic_dedup_input"]
        rates = RATES.copy()
        if before_judge:
            rates["cluster_keep_rate"] = ("cluster_kept", "merged")
            rates["stage1_cluster_keep_rate"] = ("stage1_kept", "stage1_merged")
        funnel = dict(counts, cluster_before_judge=before_judge)
        funnel.update({k: ratio(counts[x], counts[y]) for k, (x, y) in rates.items()})
    character = None
    if any(char_counts.values()):
        character = dict(
            eligible_characters=char_counts["eligible_characters"],
            sent_characters=char_counts["sent_characters"],
            covered_characters=char_counts["covered_characters"],
            coverage_rate=ratio(
                char_counts["covered_characters"], char_counts["eligible_characters"]
            ),
            judge_input=char_counts["judge_input"],
            verdicts=char_counts["verdicts"],
            judge_passed=char_counts["judge_passed"],
            judge_pass_rate=ratio(char_counts["judge_passed"], char_counts["judge_input"]),
            judge_pass_rate_scored=ratio(char_counts["judge_passed"], char_counts["verdicts"]),
        )
    result = dict(funnel=funnel, scores=scores, bands=dict(bands), dropped=dict(drops))
    if character is not None:
        result["character"] = character
    return result


def _summary(hits, new, failed=0):
    rows = hits + new
    reviews = [r["review"] for r in rows if (r.get("review") or {}).get("evaluated")]
    unreviewable = sum(bool((r.get("review") or {}).get("unreviewable")) for r in rows)
    result = dict(
        total_tags=len(rows),
        reviewed_tags=len(reviews),
        hits=len(hits),
        new_words=len(new),
        new_ratio=ratio(len(new), len(rows)),
        metrics=quality_metrics(len(rows), reviews).model_dump() if rows else None,
        review_pending=sum(r["review"] is None for r in rows) - failed,
        review_missing=failed
        + sum(
            r["review"] is not None
            and not r["review"]["evaluated"]
            and not r["review"].get("unreviewable")
            for r in rows
        ),
        review_unreviewable=unreviewable,
    )
    for prefix, group in (("hit_", hits), ("new_", new), ("", rows)):
        judged = [
            r["review"]["pass"] for r in group if (r.get("review") or {}).get("pass") is not None
        ]
        result[prefix + "judged_tags"] = len(judged)
        result[prefix + "pass" if prefix else "pass_rate"] = ratio(sum(judged), len(judged))
    result["passed_tags"] = sum(r["pass"] is True for r in reviews)
    return result


def assemble_open_report(results, meta, *, audit_dir=None, audit_cache=None):
    cache = {} if audit_cache is None else audit_cache
    failed = []
    review_failed = []
    movies = []
    warnings = []
    counts = []
    audits = []
    hits, new = [], []
    missing = 0
    for result in results:
        if not result.ok:
            failed.append(dict(tt=result.tt, error=result.error))
            continue
        in_progress = bool(getattr(result, "stage", None))
        n = len(result.hits) + len(result.new_words)
        if result.review_error:
            review_failed.append(dict(tt=result.tt, review_error=result.review_error))
            missing += n
        stats = _summary(result.hits, result.new_words, n if result.review_error else 0)
        movies.append(
            dict(
                asdict(result),
                n_hits=len(result.hits),
                n_new_words=len(result.new_words),
                **{
                    k: stats[k]
                    for k in (
                        "metrics",
                        "review_pending",
                        "review_missing",
                        "review_unreviewable",
                        "pass_rate",
                        "new_pass",
                        "hit_pass",
                    )
                },
            )
        )
        if not in_progress:
            counts.append(
                dict(tt=result.tt, hits=len(result.hits), new_words=len(result.new_words))
            )
            hits.extend(result.hits)
            new.extend(result.new_words)
        # 终态保留未完成影片供查看候选，只有完成生产的影片才计入最终漏斗。
        if audit_dir and (result.stage != "judging" or meta.get("status") == "running"):
            try:
                if result.tt not in cache:
                    cache[result.tt] = _audit_summary(
                        json.loads((audit_dir / f"{result.tt}.json").read_text(encoding="utf8"))
                    )
                audits.append(cache[result.tt])
            except (OSError, ValueError, KeyError, AttributeError, TypeError):
                warnings.append(f"{result.tt} 缺少可读生产审计")
    totals = [c["hits"] + c["new_words"] for c in counts]
    review = meta.get("review", {})
    total = meta.get("total", len(meta.get("movies", {}).get("ids", results)))
    ok_finished = len(counts)
    banner = []
    if ok_finished < total or review_failed:
        banner.append("部分影片未完成生成或评审")
    if review.get("same_model"):
        banner.append("独立评审与生成使用相同模型")
    if ok_finished < 10:
        banner.append("有效影片少于 10 部，请谨慎解读")
    calibre = {
        k: meta.get(k)
        for k in (
            "concurrency",
            "llm_model",
            "embedding_model",
            "modalities",
            "web_memes_enabled",
            "web_memes_provider",
        )
    }
    calibre.update(
        prompt_version=meta.get("prompt", {}).get("version"),
        review_model=review.get("model"),
        review_same_model=review.get("same_model"),
        review_config=review,
        review_prompt_version=review.get("prompt_version"),
        library_version=meta.get("library", {}).get("version"),
        dataset_id=meta.get("dataset", {}).get("id"),
    )
    return dict(
        schema_version=OPEN_REPORT_SCHEMA_VERSION,
        movies=movies,
        banner=banner,
        warnings=warnings,
        sample_accounting=dict(
            total=total, ok=ok_finished, failed=len(failed), review_failed=len(review_failed)
        ),
        failed_movies=failed,
        review_failed_movies=review_failed,
        summary=_summary(hits, new, missing),
        judge=_combine(audits),
        calibre=calibre,
        produced_stats=dict(
            counts=counts,
            min=min(totals, default=None),
            max=max(totals, default=None),
            median=median(totals) if totals else None,
        ),
        **{k: meta.get(k) for k in ("status", "source_run_id", "started_at", "finished_at", "elapsed_ms")},
    )


def _read_open_summary(run_dir):
    blank = dict.fromkeys(("pass_rate", "hit_pass", "new_pass", "new_ratio", "three_high"))
    try:
        report = json.loads((run_dir / "report.json").read_text(encoding="utf8"))
        if report["schema_version"] != OPEN_REPORT_SCHEMA_VERSION:
            return blank
        summary = {k: report["summary"].get(k) for k in blank}
        summary["has_review_snapshot"] = any(
            m.get("ok") and m.get("stage") in (None, "reviewing") for m in report.get("movies", [])
        )
        return summary
    except (KeyError, OSError, TypeError, ValueError, AttributeError):
        return blank


def table_row(*cells):
    return (
        "| "
        + " | ".join(
            str(x if x is not None else "—").replace("|", r"\|").replace("\n", " ") for x in cells
        )
        + " |"
    )


def render_open_report_md(report):
    s = report["summary"]
    lines = [
        "# 开放评测报告",
        "",
        *report["banner"],
        *report["warnings"],
        "",
        f"共 {s['total_tags']} 个标签，命中 {s['hits']} 个，新词 {s['new_words']} 个。"
        f"独立评审通过 {s['passed_tags']} / {s['judged_tags']} 个可判定标签。",
        "",
        "## 评分分布（独立评审，1-5）",
        "",
        table_row("维度", 1, 2, 3, 4, 5, "无法判断", "均分"),
        table_row(*["---"] * 8),
    ]
    if s["metrics"]:
        for key, label in zip(DIMENSIONS, ("相关性", "语义", "价值")):
            m = s["metrics"][key]
            lines.append(
                table_row(label, *m["distribution"], m["undetermined"], format_score(m["average"]))
            )
    funnel = report["judge"]["funnel"]
    if funnel:
        order = "先聚类后评分" if funnel.get("cluster_before_judge") else "先评分后聚类"
        lines.extend(["", f"## 生产数量漏斗（{order}）", ""])
        stages = [("raw", "生成"), ("merged", "合并")]
        if funnel.get("cluster_before_judge"):
            stages.append(("cluster_kept", "聚类后送评"))
        stages.extend([("verdicts", "评分"), ("judge_passed", "通过")])
        if not funnel.get("cluster_before_judge"):
            stages.append(("cluster_kept", "聚类后"))
        stages.extend([("semantic_dedup_kept", "判重后"), ("rank_kept", "配额后"), ("final", "挂载")])
        for k, label in stages:
            lines.append(f"- {label} {funnel[k]}")
        if funnel.get("cluster_before_judge"):
            lines.append(f"- 一阶段聚类保留 {funnel['stage1_kept']} / {funnel['stage1_merged']}")
        if char := report["judge"].get("character"):
            rate = (
                f"{char['judge_pass_rate'] * 100:.1f}%"
                if char.get("judge_pass_rate") is not None
                else "—"
            )
            lines.append(
                f"- 角色统计：合格 {char['eligible_characters']} 人，最终覆盖 {char['covered_characters']} 人，"
                f"角色评分通过 {char['judge_passed']} / {char['judge_input']}（{rate}）"
            )
    for m in report["movies"]:
        lines.extend(
            [
                "",
                f"## {m['title']}（{m['tt']}）",
                "",
                table_row(
                    "组别",
                    "标签名",
                    "生成来源",
                    "挂载目录",
                    "取证层级",
                    "相关性",
                    "语义",
                    "价值",
                    "结论",
                    "理由",
                ),
                table_row(*["---"] * 10),
            ]
        )
        for group, label in (("hits", "命中"), ("new_words", "新词")):
            for row in m[group]:
                v = row.get("review") or {}
                if row.get("review") is None:
                    passed = "评审失败" if m.get("review_error") else "待评审"
                elif v.get("unreviewable"):
                    passed = "无法评审"
                elif not v.get("evaluated"):
                    passed = "漏判"
                else:
                    passed = {True: "通过", False: "未通过", None: "无法判断"}[v.get("pass")]
                t_type = row.get("target_type")
                t_id = row.get("target_id")
                t_name = (row.get("target_name") or "").strip()
                if t_type == "character":
                    target_text = (
                        f"角色级 · {t_name}（{t_id}）"
                        if t_name and t_id
                        else (f"角色级 · {t_id}" if t_id else "角色级")
                    )
                elif t_type == "scene":
                    target_text = f"场景级（{t_id}）" if t_id else "场景级"
                else:
                    target_text = "全片级"
                lines.append(
                    table_row(
                        label,
                        row.get("tag_name") or row.get("name"),
                        "、".join(SOURCES.get(k, k) for k in row["candidate_sources"]),
                        row["dir_path"],
                        target_text,
                        *(format_score(v.get(k, {}).get("score")) for k in DIMENSIONS),
                        passed,
                        v.get("reason"),
                    )
                )
    for error in report["failed_movies"] + report["review_failed_movies"]:
        lines.append(f"- {error['tt']} {error.get('error') or error.get('review_error')}")
    return "\n".join(lines) + "\n"


def write_open_report(run_dir, report):
    _dump_json(run_dir / "report.json", report)
    (run_dir / "report.md").write_text(render_open_report_md(report), encoding="utf8")
    with (run_dir / "metrics.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        writer.writerow(["metric", "value", "n"])
        s = report["summary"]
        for key, n in (
            ("pass_rate", "judged_tags"),
            ("new_pass", "new_judged_tags"),
            ("hit_pass", "hit_judged_tags"),
            ("new_ratio", "total_tags"),
        ):
            writer.writerow([key, s[key], s[n]])
        for k in DIMENSIONS:
            m = (s["metrics"] or {}).get(k, {})
            writer.writerow(
                [
                    k + "_avg",
                    m.get("average"),
                    m.get("evaluated_tags", 0) - m.get("undetermined", 0),
                ]
            )
        funnel = report["judge"]["funnel"] or {}
        for key, x in funnel.items():
            writer.writerow([key, x, funnel[RATES[key][1]] if key in RATES else ""])
