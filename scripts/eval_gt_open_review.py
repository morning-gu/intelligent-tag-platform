"""按标签库开放目录筛选 GT 高分标签，走完整 v35 独立评审（语义 + 价值 + 相关性）。

执行模式（支持质量/相关性拆算、保留全部评审理由、剔除指定标签、全量相关性补跑）：
1. 第一步纯文本质量评分脱离影片，按不重复标签统一评估一次并落盘到 quality.json；
2. 第二步带片源全片相关性取证默认对全部参与评审的标签执行（含纯文本质量未过线标签），
   按片落盘支持断点续跑；
3. 支持通过 --reuse-from 复用历史实验目录中未受影响的纯文本质量批次和相关性结果，
   仅对受剔除标签影响的质量批次及缺失相关性的条目补跑；
4. 默认使用纯文本模态（script,dialogue）与高并发（默认 20），也可按需指定含 video 的模态。

用法：
  python scripts/eval_gt_open_review.py --out data/experiments/movietags-content-open-gt075-no-imax-fullrel-v35-text
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

from dotenv import load_dotenv

from tagplatform.capabilities.llm.client import make_llm_client
from tagplatform.capabilities.llm.scheduling import run_sync, scheduler
from tagplatform.services.content.dataset import load_dataset_content
from tagplatform.services.content.rendering import FilmMaterial
from tagplatform.services.eval.open_review import (
    _output,
    make_review_client,
    review_calibre,
)
from tagplatform.services.generation.open.keyframes import (
    film_frame_parts,
    prepare_frames,
)
from tagplatform.services.generation.open.render import target_directories
from tagplatform.services.tags.library_xlsx import library_from_xlsx
from tagplatform.services.tags.open_scoring.decision import (
    OPEN_SCORE_FLOORS,
    VALUE_DIRECTION_FLOOR,
    decide_quality,
    decide_with_evidence,
)
from tagplatform.services.tags.open_scoring.messages import (
    batch_by_unique_tag,
    build_open_quality_scoring_messages,
    build_open_scoring_messages,
)
from tagplatform.services.tags.open_scoring.parse import (
    QualityResult,
    parse_quality_batch,
    parse_relevance_batch,
)
from tagplatform.services.tags.open_scoring.recovery import Batch, _execute_phase
from tagplatform.services.tags.open_scoring.types import (
    JudgeVerdict,
    ScoringItem,
    Target,
)
from tagplatform.services.tags.value_scoring import VALUE_DIRECTIONS, scope_weights
from tagplatform.settings import Settings


def read_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)


def resolve_tag_name(tag, name_source: str) -> str:
    if name_source == "alias0":
        if not tag.aliases or not tag.aliases[0].strip():
            raise ValueError(f"标签 {tag.tag_id} ({tag.tag_name}) 缺少中文别名")
        return tag.aliases[0].strip()
    return tag.tag_name.strip()


def _matches_threshold(gt: float, threshold: float, op: str) -> bool:
    if op == "gt":
        return gt > threshold
    if op == "ge":
        return gt >= threshold
    raise ValueError(f"不支持的阈值比较符：{op}")


def load_open_gt_groups(
    dataset_root: Path,
    scores_path: Path,
    library_path: Path,
    threshold: float,
    name_source: str,
    *,
    threshold_op: str = "gt",
    exclude_tags: set[str] | None = None,
):
    excluded_norm = {s.strip().casefold() for s in (exclude_tags or set()) if s.strip()}
    lib = library_from_xlsx(library_path.read_bytes())
    open_dirs = target_directories(lib, None, ["content"])
    dir_by_id = {d.dir_id: d for d in open_dirs}
    open_tags = {}
    excluded_tids: list[dict] = []
    seen_names: dict[str, str] = {}
    for tag in lib.tags():
        if tag.dir_id not in dir_by_id:
            continue
        tid = int(tag.tag_id)
        display_name = resolve_tag_name(tag, name_source)
        en_name = tag.tag_name.strip()
        if (
            en_name.casefold() in excluded_norm
            or display_name.casefold() in excluded_norm
            or str(tid) in excluded_norm
        ):
            excluded_tids.append(
                {
                    "tag_id": tid,
                    "name": display_name,
                    "tag_name_en": en_name,
                    "dir_path": dir_by_id[tag.dir_id].dir_path,
                }
            )
            continue
        if display_name in seen_names:
            raise ValueError(
                f"开放目录标签名冲突：{display_name!r} ({seen_names[display_name]} vs {tid})"
            )
        seen_names[display_name] = str(tid)
        directory = dir_by_id[tag.dir_id]
        open_tags[tid] = {
            "tag_id": tid,
            "name": display_name,
            "tag_name_en": en_name,
            "desc": (tag.description or "").strip(),
            "dir_path": directory.dir_path,
            "dir_description": directory.description,
        }

    films = {
        r["imdb_id"]: r.get("title_cn", "")
        for r in read_csv(dataset_root / "movie_list.csv")
    }
    groups: dict[str, dict] = {
        mid: {"movie": mid, "title": title, "rows": []}
        for mid, title in sorted(films.items())
    }
    for r in read_csv(scores_path):
        mid = r["movieId"]
        tid = int(r["tagId"])
        gt = float(r["relevance"])
        if mid in groups and tid in open_tags and _matches_threshold(gt, threshold, threshold_op):
            meta = open_tags[tid]
            groups[mid]["rows"].append(
                {
                    **meta,
                    "gt": gt,
                    "target_type": "content",
                    "target_id": mid,
                }
            )
    for g in groups.values():
        g["rows"].sort(key=lambda x: (-x["gt"], x["tag_id"]))
    return open_dirs, open_tags, groups, excluded_tids


def _semantics_passed(ans: dict) -> bool | None:
    if not ans.get("evaluated"):
        return None
    sem = (ans.get("semantics") or {}).get("score")
    if sem is None:
        return None
    return sem >= OPEN_SCORE_FLOORS["semantics"]


def _value_passed(ans: dict) -> bool | None:
    if not ans.get("evaluated"):
        return None
    val_obj = ans.get("value") or {}
    val = val_obj.get("score")
    dims = val_obj.get("dimensions") or {}
    if val is None or not dims:
        return None
    return (
        val >= OPEN_SCORE_FLOORS["value"]
        and max(d["score"] for d in dims.values()) >= VALUE_DIRECTION_FLOOR
    )


def _is_quality_passed(ans: dict) -> bool:
    return _semantics_passed(ans) is True and _value_passed(ans) is True


def _relevance_verdict(ans: dict) -> tuple[bool | None, str]:
    if not ans.get("evaluated"):
        return None, "未返回有效判决"
    rel = (ans.get("relevance") or {}).get("score")
    if rel is None:
        return None, (ans.get("relevance") or {}).get("reason") or "未做相关性取证"
    evidence = ans.get("evidence_scene_ids") or []
    if rel < OPEN_SCORE_FLOORS["relevance"]:
        return False, f"相关性 {rel} < {OPEN_SCORE_FLOORS['relevance']}"
    if len(evidence) < 2:
        return False, "全片级标签有效场景证据不足 2 个"
    return True, "相关性达标"


def enrich_answer(ans: dict) -> dict:
    """补充拆开的语义/价值/质量/相关性判定字段与理由，保留原始完整理由。"""
    out = dict(ans)
    if not out.get("evaluated"):
        out.setdefault("semantics_pass", None)
        out.setdefault("value_pass", None)
        out.setdefault("quality_pass", None)
        out.setdefault("quality_reason", "未返回有效判决")
        out.setdefault("relevance_pass", None)
        out.setdefault("relevance_pass_reason", "未返回有效判决")
        return out
    sem = (out.get("semantics") or {}).get("score")
    val_obj = out.get("value") or {}
    val = val_obj.get("score")
    dims = val_obj.get("dimensions") or {}
    dim_scores = {k: v["score"] for k, v in dims.items() if "score" in v}
    q_pass, q_reason = (
        decide_quality(sem, val, dim_scores)
        if dim_scores
        else (None, "缺少价值三维评分")
    )
    rel_pass, rel_pass_reason = _relevance_verdict(out)
    out["semantics_pass"] = _semantics_passed(out)
    out["value_pass"] = _value_passed(out)
    out["quality_pass"] = q_pass
    out["quality_reason"] = q_reason
    out["relevance_pass"] = rel_pass
    out["relevance_pass_reason"] = rel_pass_reason
    return out


def summarize(records: list[dict]) -> dict:
    def avg(values):
        nums = [v for v in values if v is not None]
        return round(sum(nums) / len(nums), 3) if nums else None

    def rate(num: int, den: int):
        return round(num / den, 4) if den else None

    evaluated = [r for r in records if r["review"].get("evaluated")]
    passed = sum(r["review"].get("pass") is True for r in evaluated)
    failed = sum(r["review"].get("pass") is False for r in evaluated)
    unknown = sum(r["review"].get("pass") is None for r in evaluated)

    sem_scores = [(r["review"].get("semantics") or {}).get("score") for r in evaluated]
    val_scores = [(r["review"].get("value") or {}).get("score") for r in evaluated]
    rel_scores = [(r["review"].get("relevance") or {}).get("score") for r in evaluated]

    sem_pass = sum(_semantics_passed(r["review"]) is True for r in evaluated)
    val_pass = sum(_value_passed(r["review"]) is True for r in evaluated)
    quality_pass = sum(_is_quality_passed(r["review"]) for r in evaluated)

    rel_evaluated = [
        r for r in evaluated if (r["review"].get("relevance") or {}).get("score") is not None
    ]
    rel_pass = sum(_relevance_verdict(r["review"])[0] is True for r in rel_evaluated)

    qpass_rel = [r for r in rel_evaluated if _is_quality_passed(r["review"])]
    qfail_rel = [r for r in rel_evaluated if not _is_quality_passed(r["review"])]
    qpass_rel_pass = sum(_relevance_verdict(r["review"])[0] is True for r in qpass_rel)
    qfail_rel_pass = sum(_relevance_verdict(r["review"])[0] is True for r in qfail_rel)

    dim_means = {}
    dim_details = {}
    for d in VALUE_DIRECTIONS:
        scores = [
            ((r["review"].get("value") or {}).get("dimensions") or {})
            .get(d, {})
            .get("score")
            for r in evaluated
        ]
        valid = [s for s in scores if s is not None]
        ge4 = sum(s >= VALUE_DIRECTION_FLOOR for s in valid)
        dist = Counter(valid)
        dim_means[d] = avg(valid)
        dim_details[d] = {
            "mean": avg(valid),
            "ge4_count": ge4,
            "ge4_rate": rate(ge4, len(valid)),
            "score_dist": {str(k): dist.get(k, 0) for k in range(1, 6)},
        }

    n_eval = len(evaluated)
    n_rel = len(rel_evaluated)
    return {
        "total": len(records),
        "evaluated": n_eval,
        "passed": passed,
        "failed": failed,
        "unknown": unknown,
        "pass_rate": rate(passed, n_eval),
        "semantics_pass": sem_pass,
        "semantics_pass_rate": rate(sem_pass, n_eval),
        "value_pass": val_pass,
        "value_pass_rate": rate(val_pass, n_eval),
        "quality_pass": quality_pass,
        "quality_pass_rate": rate(quality_pass, n_eval),
        "relevance_evaluated": n_rel,
        "relevance_pass": rel_pass,
        "relevance_pass_rate": rate(rel_pass, n_eval),
        "relevance_pass_rate_of_rel_eval": rate(rel_pass, n_rel),
        "relevance_of_quality_pass": {
            "count": len(qpass_rel),
            "pass": qpass_rel_pass,
            "pass_rate": rate(qpass_rel_pass, len(qpass_rel)),
            "mean": avg((r["review"].get("relevance") or {}).get("score") for r in qpass_rel),
        },
        "relevance_of_quality_fail": {
            "count": len(qfail_rel),
            "pass": qfail_rel_pass,
            "pass_rate": rate(qfail_rel_pass, len(qfail_rel)),
            "mean": avg((r["review"].get("relevance") or {}).get("score") for r in qfail_rel),
        },
        "semantics_mean": avg(sem_scores),
        "value_mean": avg(val_scores),
        "relevance_mean": avg(rel_scores),
        "value_dimension_means": dim_means,
        "value_dimensions": dim_details,
    }


def _gt_bucket(record: dict, threshold_op: str = "gt") -> str:
    if record["tag_id"] >= 10000:
        return "genre(1.0)"
    gt = record["gt"]
    first_left = "(" if threshold_op == "gt" else "["
    for idx, (lo, hi) in enumerate(
        ((0.75, 0.80), (0.80, 0.85), (0.85, 0.90), (0.90, 0.95), (0.95, 1.01))
    ):
        left_ok = gt > lo if (idx == 0 and threshold_op == "gt") else gt >= lo
        if left_ok and gt < hi:
            left = first_left if idx == 0 else "["
            end = "1.00]" if hi > 1.0 else f"{hi:.2f})"
            return f"{left}{lo:.2f}, {end}"
    return f"other({gt:.2f})"


def write_reports(
    out: Path,
    groups: dict[str, dict],
    movie_payloads: dict[str, dict],
    failed_movies: dict[str, str],
    quality_by_tid: dict[int, QualityResult],
    *,
    threshold_op: str = "gt",
) -> dict:
    records = []
    per_movie = {}
    for mid, g in groups.items():
        if not g["rows"]:
            continue
        payload = movie_payloads.get(mid)
        if not payload:
            per_movie[mid] = {
                "title": g["title"],
                "total": len(g["rows"]),
                "error": failed_movies.get(mid, "未执行"),
            }
            continue
        movie_records = []
        for row, ans in zip(payload["rows"], payload["answers"], strict=True):
            enriched = enrich_answer(ans)
            rec = {
                "movie": mid,
                "title": g["title"],
                "dir_path": row["dir_path"],
                "tag_id": row["tag_id"],
                "name": row["name"],
                "tag_name_en": row["tag_name_en"],
                "gt": row["gt"],
                "review": enriched,
            }
            records.append(rec)
            movie_records.append(rec)
        per_movie[mid] = {"title": g["title"], **summarize(movie_records)}

    by_dir_rows: dict[str, list[dict]] = defaultdict(list)
    by_bucket_rows: dict[str, list[dict]] = defaultdict(list)
    by_tid_rows: dict[int, list[dict]] = defaultdict(list)
    non_genre_records = []
    for rec in records:
        by_dir_rows[rec["dir_path"]].append(rec)
        by_bucket_rows[_gt_bucket(rec, threshold_op)].append(rec)
        by_tid_rows[rec["tag_id"]].append(rec)
        if rec["tag_id"] < 10000:
            non_genre_records.append(rec)

    summary = {
        "overall": summarize(records),
        "overall_without_genre": summarize(non_genre_records),
        "by_dir": {k: summarize(v) for k, v in sorted(by_dir_rows.items())},
        "by_gt_bucket": {k: summarize(v) for k, v in sorted(by_bucket_rows.items())},
        "failed_movies": failed_movies,
        "movies": per_movie,
    }
    save_json(out / "results.json", records)
    save_json(out / "summary.json", summary)

    with (out / "details.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "影片ID",
                "片名",
                "目录",
                "标签ID",
                "中文标签",
                "英文标签",
                "GT",
                "语义通过",
                "价值通过",
                "质量通过",
                "相关性通过",
                "综合通过",
                "已评",
                "判定原因",
                "质量判定原因",
                "相关性判定原因",
                "语义",
                "呈现",
                "搜索",
                "推荐",
                "价值",
                "相关性",
                "证据场景数",
                "证据场景",
                "置信度",
                "语义理由",
                "呈现理由",
                "搜索理由",
                "推荐理由",
                "相关性理由",
            ]
        )
        for rec in records:
            ans = rec["review"]
            sem = ans.get("semantics") or {}
            rel = ans.get("relevance") or {}
            val = ans.get("value") or {}
            dims = val.get("dimensions") or {}
            ev = ans.get("evidence_scene_ids") or []
            writer.writerow(
                [
                    rec["movie"],
                    rec["title"],
                    rec["dir_path"],
                    rec["tag_id"],
                    rec["name"],
                    rec["tag_name_en"],
                    rec["gt"],
                    ans.get("semantics_pass"),
                    ans.get("value_pass"),
                    ans.get("quality_pass"),
                    ans.get("relevance_pass"),
                    ans.get("pass"),
                    ans.get("evaluated"),
                    ans.get("reason"),
                    ans.get("quality_reason"),
                    ans.get("relevance_pass_reason"),
                    sem.get("score"),
                    *(dims.get(d, {}).get("score") for d in VALUE_DIRECTIONS),
                    val.get("score"),
                    rel.get("score"),
                    len(ev),
                    ",".join(ev),
                    ans.get("confidence"),
                    sem.get("reason"),
                    *(dims.get(d, {}).get("reason") for d in VALUE_DIRECTIONS),
                    rel.get("reason"),
                ]
            )

    with (out / "unique_tags_quality.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "目录",
                "标签ID",
                "中文标签",
                "英文标签",
                "实例数",
                "语义",
                "语义通过",
                "呈现",
                "搜索",
                "推荐",
                "价值",
                "价值通过",
                "质量通过",
                "相关性通过数",
                "相关性通过率",
                "相关性均分",
                "综合通过数",
                "质量判定原因",
                "语义理由",
                "呈现理由",
                "搜索理由",
                "推荐理由",
            ]
        )
        for tid, tid_rows in sorted(
            by_tid_rows.items(), key=lambda kv: (kv[1][0]["dir_path"], -len(kv[1]), kv[0])
        ):
            sample_row = tid_rows[0]
            q = quality_by_tid.get(tid)
            sub = summarize(tid_rows)
            sem_pass = (
                q.semantics is not None and q.semantics >= OPEN_SCORE_FLOORS["semantics"]
                if q
                else None
            )
            val_pass = (
                q.value is not None
                and q.value >= OPEN_SCORE_FLOORS["value"]
                and max(q.value_scores.values(), default=0) >= VALUE_DIRECTION_FLOOR
                if q
                else None
            )
            writer.writerow(
                [
                    sample_row["dir_path"],
                    tid,
                    sample_row["name"],
                    sample_row["tag_name_en"],
                    len(tid_rows),
                    q.semantics if q else None,
                    sem_pass,
                    *(q.value_scores.get(d) if q else None for d in VALUE_DIRECTIONS),
                    q.value if q else None,
                    val_pass,
                    q.quality_pass if q else None,
                    sub["relevance_pass"],
                    sub["relevance_pass_rate"],
                    sub["relevance_mean"],
                    sub["passed"],
                    q.quality_reason if q else "",
                    q.semantics_reason if q else "",
                    *(q.value_reasons.get(d, "") if q else "" for d in VALUE_DIRECTIONS),
                ]
            )
    return summary


async def evaluate_unique_quality(
    unique_metas: list[dict],
    client,
    weights: dict,
    run_id: str,
    batch_size: int = 5,
    *,
    reused_batches: dict[tuple[str, ...], tuple[dict[int, QualityResult], list[dict]]] | None = None,
) -> tuple[dict[int, QualityResult], dict]:
    items = [
        ScoringItem(
            str(m["tag_id"]),
            m["name"],
            m["desc"],
            "content",
            m["dir_path"],
            m["dir_description"],
            Target("content", "global"),
        )
        for m in unique_metas
    ]
    batches_items = [
        items[i : i + batch_size]
        for i in range(0, len(items), batch_size)
    ]

    quality_by_tid: dict[int, QualityResult] = {}
    records: list[dict] = []
    pending: list[Batch] = []
    reused_count = 0
    for idx, rows in enumerate(batches_items, 1):
        key = tuple(it.candidate_id for it in rows)
        if reused_batches and key in reused_batches:
            batch_q, batch_trace_recs = reused_batches[key]
            quality_by_tid.update(batch_q)
            records.extend(batch_trace_recs)
            reused_count += len(rows)
        else:
            pending.append(
                Batch(idx, rows, f"{run_id}:review:q:{idx}", scope="content", step="quality")
            )

    limits = {"content": 2 * (sum(len(b.items) for b in pending) + len(pending))}
    trace: dict = {
        "batches": records,
        "budget": limits["content"],
        "usage": {},
        "salvaged": 0,
        "reused_tags": reused_count,
        "evaluated_batches": len(pending),
    }

    if pending:
        total_batches = len(pending)
        done_batches = 0

        def _build_quality(batch, _record, retry):
            request = build_open_quality_scoring_messages(
                batch.items, scope="content", retry=retry
            )

            def _parse(raw):
                nonlocal done_batches
                valid, diag = parse_quality_batch(raw, batch.items, weights)
                if batch.depth == 0:
                    done_batches += 1
                print(
                    f"  [quality {done_batches}/{total_batches}] batch={batch.number} attempt={batch.depth} valid={len(valid)}/{len(batch.items)}",
                    flush=True,
                )
                return valid, diag

            return request, _parse

        resolved = await _execute_phase(
            client=client,
            pending=pending,
            limits=limits,
            production=False,
            stage="review",
            records=records,
            trace=trace,
            samples=None,
            build_and_parse=_build_quality,
        )
        for cid, q in resolved.items():
            quality_by_tid[int(cid)] = q

    trace["unresolved"] = [m["tag_id"] for m in unique_metas if m["tag_id"] not in quality_by_tid]
    return quality_by_tid, trace


def _rebuild_verdict_from_cached_relevance(
    item: ScoringItem,
    cached_ans: dict,
    quality: QualityResult,
) -> JudgeVerdict:
    rel_obj = cached_ans["relevance"]
    evidence = tuple(cached_ans.get("evidence_scene_ids") or ())
    axes = dict(
        relevance=rel_obj["score"],
        semantics=quality.semantics,
        value_scores=quality.value_scores,
        value=quality.value,
    )
    passed, why = decide_with_evidence(item, evidence, **axes)
    cached_conf = cached_ans.get("confidence")
    conf = (
        min(quality.confidence, float(cached_conf))
        if cached_conf is not None
        else quality.confidence
    )
    return JudgeVerdict(
        candidate_id=item.candidate_id,
        tag=item.tag,
        **axes,
        relevance_reason=rel_obj["reason"],
        semantics_reason=quality.semantics_reason,
        value_reasons=quality.value_reasons,
        evidence_scene_ids=evidence,
        confidence=conf,
        score_pass=passed,
        score_reason=why,
    )


async def execute_movies_with_quality(
    dataset_root: Path,
    groups: dict[str, dict],
    pending_ids: list[str],
    quality_by_tid: dict[int, QualityResult],
    client,
    settings: Settings,
    modalities: set[str],
    weights: dict,
    movies_dir: Path,
    movie_payloads: dict[str, dict],
    failed_movies: dict[str, str],
    *,
    evaluate_all_relevance: bool = True,
    reused_rel_by_movie: dict[str, dict[int, dict]] | None = None,
) -> None:
    total = sum(1 for g in groups.values() if g["rows"])
    done_count = len(movie_payloads)
    use_video = "video" in modalities

    async def run_one(mid: str):
        g = groups[mid]
        rows = g["rows"]
        items = [
            ScoringItem(
                str(i),
                r["name"],
                r["desc"],
                "content",
                r["dir_path"],
                r["dir_description"],
                Target("content", mid),
            )
            for i, r in enumerate(rows)
        ]
        found: dict[str, JudgeVerdict] = {}
        relevance_items: list[ScoringItem] = []
        quality_by_cid: dict[str, QualityResult] = {}
        eliminated: list[str] = []
        reused_rel_cids: list[str] = []
        cached_movie_rel = (reused_rel_by_movie or {}).get(mid, {})

        for item, r in zip(items, rows, strict=True):
            q = quality_by_tid.get(r["tag_id"])
            if q is None:
                continue
            quality_by_cid[item.candidate_id] = q
            if not evaluate_all_relevance and q.quality_pass is not True:
                found[item.candidate_id] = q.to_eliminated_verdict(item)
                eliminated.append(item.candidate_id)
                continue
            prev_ans = cached_movie_rel.get(r["tag_id"])
            if prev_ans is not None and (prev_ans.get("relevance") or {}).get("score") is not None:
                found[item.candidate_id] = _rebuild_verdict_from_cached_relevance(
                    item, prev_ans, q
                )
                reused_rel_cids.append(item.candidate_id)
            else:
                relevance_items.append(item)

        trace: dict = {
            "batches": [],
            "budget": 0,
            "usage": {},
            "salvaged": 0,
            "quality_eliminated": eliminated,
            "reused_relevance": reused_rel_cids,
            "backfilled_relevance": [i.candidate_id for i in relevance_items],
            "unresolved": [],
            "empty_batches": [],
        }
        frames_count = 0
        scenes_count = 0
        try:
            if relevance_items:
                folder = dataset_root / "data" / mid
                content = load_dataset_content(folder / "content.json")
                if content.asset.asset_id != mid:
                    raise ValueError(f"asset_id 不匹配：{mid} vs {content.asset.asset_id}")
                scenes_count = len(content.content.scenes)
                parts = []
                if use_video:
                    frames = prepare_frames(
                        content, folder, settings.mtg_frames_per_scene, settings.mtg_max_frames
                    )
                    parts = film_frame_parts(content, frames)
                    frames_count = len(parts)
                material = FilmMaterial.build(content, modalities, parts or None)
                rel_batches = batch_by_unique_tag(relevance_items, lambda x: x.tag)
                rel_pending = [
                    Batch(
                        i,
                        b_items,
                        f"gt-open:{mid}:review:r:{i}",
                        scope="content",
                        step="relevance",
                    )
                    for i, b_items in enumerate(rel_batches, 1)
                ]
                r_limits = {"content": 2 * (len(relevance_items) + len(rel_batches))}
                trace["budget"] = r_limits["content"]

                def _build_rel(batch, _record, retry):
                    request = build_open_scoring_messages(
                        material.text,
                        batch.items,
                        frame_parts=material.parts,
                        review=True,
                        retry=retry,
                    )
                    return request, lambda raw: parse_relevance_batch(
                        raw,
                        batch.items,
                        material.known_ids,
                        quality_by_cid,
                        by_id=False,
                    )

                rel_found = await _execute_phase(
                    client=client,
                    pending=rel_pending,
                    limits=r_limits,
                    production=False,
                    stage="review",
                    records=trace["batches"],
                    trace=trace,
                    samples=None,
                    build_and_parse=_build_rel,
                )
                found.update(rel_found)
                trace["empty_batches"] = [
                    n
                    for n, b_items in enumerate(rel_batches, 1)
                    if not any(i.candidate_id in found for i in b_items)
                ]

            trace["unresolved"] = [i.candidate_id for i in items if i.candidate_id not in found]
            answers = [
                enrich_answer(_output(found.get(i.candidate_id), weights, "content"))
                for i in items
            ]
            return {
                "ok": True,
                "payload": {
                    "movie": mid,
                    "title": g["title"],
                    "rows": rows,
                    "answers": answers,
                    "trace": trace,
                    "frames": frames_count,
                    "scenes": scenes_count,
                },
            }
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def on_result(mid: str, outcome: dict):
        nonlocal done_count
        done_count += 1
        title = groups[mid]["title"]
        if outcome["ok"]:
            payload = outcome["payload"]
            movie_payloads[mid] = payload
            save_json(movies_dir / f"{mid}.json", payload)
            answers = payload["answers"]
            n_eval = sum(bool(a.get("evaluated")) for a in answers)
            n_pass = sum(a.get("pass") is True for a in answers)
            n_rel = sum(_relevance_verdict(a)[0] is True for a in answers)
            n_reused = len(payload["trace"].get("reused_relevance") or [])
            calls = payload["trace"]["usage"].get("calls", 0)
            print(
                f"[{done_count}/{total}] {mid} {title}: pass={n_pass}/{n_eval} rel_pass={n_rel}/{n_eval} "
                f"(reused={n_reused}, calls={calls})",
                flush=True,
            )
        else:
            failed_movies[mid] = outcome["error"]
            print(
                f"[{done_count}/{total}] {mid} {title}: FAILED ({outcome['error']})",
                flush=True,
            )

    await scheduler().map(pending_ids, run_one, on_result)


def _load_quality_cache(path: Path) -> tuple[dict[int, QualityResult], dict]:
    raw = json.loads(path.read_text(encoding="utf8"))
    out: dict[int, QualityResult] = {}
    for tid_str, item in raw["results"].items():
        out[int(tid_str)] = QualityResult(**item)
    return out, raw.get("trace") or {}


def _save_quality_cache(
    path: Path, quality_by_tid: dict[int, QualityResult], trace: dict
) -> None:
    save_json(
        path,
        {
            "results": {str(tid): asdict(q) for tid, q in sorted(quality_by_tid.items())},
            "trace": trace,
        },
    )


def _extract_reusable_quality_batches(
    prev_dir: Path,
) -> tuple[dict[tuple[str, ...], tuple[dict[int, QualityResult], list[dict]]], dict[int, QualityResult]]:
    q_path = prev_dir / "quality.json"
    if not q_path.exists():
        return {}, {}
    prev_q, prev_trace = _load_quality_cache(q_path)
    batches_by_num: dict[int, list[dict]] = defaultdict(list)
    for rec in prev_trace.get("batches") or []:
        batches_by_num[int(rec["batch"])].append(rec)
    reusable: dict[tuple[str, ...], tuple[dict[int, QualityResult], list[dict]]] = {}
    for b_recs in batches_by_num.values():
        initial = [r for r in b_recs if r.get("attempt") == 0]
        if not initial:
            continue
        targets = tuple(str(t) for t in initial[0].get("targets") or [])
        if targets and all(int(t) in prev_q for t in targets):
            reusable[targets] = ({int(t): prev_q[int(t)] for t in targets}, b_recs)
    return reusable, prev_q


def _extract_reusable_relevance(
    prev_dir: Path,
    groups: dict[str, dict],
) -> dict[str, dict[int, dict]]:
    """复用历史目录中未受标签删减影响的相关性结果。"""
    prev_movies_dir = prev_dir / "movies"
    if not prev_movies_dir.exists():
        return {}
    reused: dict[str, dict[int, dict]] = {}
    for mid, g in groups.items():
        cur_tids = {r["tag_id"] for r in g["rows"]}
        if not cur_tids:
            continue
        p = prev_movies_dir / f"{mid}.json"
        if not p.exists():
            continue
        data = json.loads(p.read_text(encoding="utf8"))
        prev_rel_tids = {
            row["tag_id"]
            for row, ans in zip(data.get("rows") or [], data.get("answers") or [], strict=True)
            if (ans.get("relevance") or {}).get("score") is not None
        }
        # 若历史 Step 2 批次包含本次已移除的标签（如边界 ==0.75 或被剔除的标签），整片重评相关性以防批次污染
        if prev_rel_tids - cur_tids:
            continue
        movie_cache: dict[int, dict] = {}
        for row, ans in zip(data.get("rows") or [], data.get("answers") or [], strict=True):
            tid = row["tag_id"]
            if tid in cur_tids and (ans.get("relevance") or {}).get("score") is not None:
                movie_cache[tid] = ans
        if movie_cache:
            reused[mid] = movie_cache
    return reused


def _is_movie_cache_complete(
    data: dict,
    expected_rows: list[dict],
    *,
    evaluate_all_relevance: bool,
) -> bool:
    rows = data.get("rows") or []
    answers = data.get("answers") or []
    if len(rows) != len(expected_rows) or len(answers) != len(expected_rows):
        return False
    if [r["tag_id"] for r in rows] != [r["tag_id"] for r in expected_rows]:
        return False
    for ans in answers:
        if not ans.get("evaluated"):
            return False
        if evaluate_all_relevance and (ans.get("relevance") or {}).get("score") is None:
            return False
    return True


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", type=Path, default=Path(r"D:\w00998271\MovieTagsV2_newest"))
    p.add_argument("--scores", type=Path, default=None)
    p.add_argument("--library", type=Path, default=None)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--threshold", type=float, default=0.75)
    p.add_argument("--threshold-op", choices=("gt", "ge"), default="gt")
    p.add_argument("--exclude-tags", type=str, default="IMAX")
    p.add_argument("--name-source", choices=("alias0", "tag_name"), default="alias0")
    p.add_argument("--modalities", type=str, default="script,dialogue")
    p.add_argument("--quality-batch-size", type=int, default=5)
    p.add_argument("--concurrency", type=int, default=20)
    p.add_argument("--skip-quality-failed-relevance", action="store_true")
    p.add_argument("--reuse-from", type=Path, default=None)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    scores_path = args.scores or (args.dataset / "gt" / "content-scores.csv")
    library_path = args.library or (args.dataset / "movietags-content.xlsx")
    modalities = {m.strip() for m in args.modalities.split(",") if m.strip()}
    exclude_tags = {t.strip() for t in args.exclude_tags.split(",") if t.strip()}
    evaluate_all_relevance = not args.skip_quality_failed_relevance
    load_dotenv(".env", override=True)
    settings = Settings()

    open_dirs, open_tags, groups, excluded_tids = load_open_gt_groups(
        args.dataset,
        scores_path,
        library_path,
        args.threshold,
        args.name_source,
        threshold_op=args.threshold_op,
        exclude_tags=exclude_tags,
    )
    nonempty_ids = [mid for mid, g in groups.items() if g["rows"]]
    total_tags = sum(len(g["rows"]) for g in groups.values())
    used_tids = sorted({r["tag_id"] for g in groups.values() for r in g["rows"]})
    unique_metas = [open_tags[tid] for tid in used_tids]
    dir_counts: dict[str, int] = defaultdict(int)
    for g in groups.values():
        for r in g["rows"]:
            dir_counts[r["dir_path"]] += 1

    op_sym = ">" if args.threshold_op == "gt" else ">="
    print(
        f"影片数: {len(groups)} (有标签 {len(nonempty_ids)}), 总标签数: {total_tags} (去重 {len(unique_metas)} 词), "
        f"阈值: {op_sym} {args.threshold}, 剔除标签: {sorted(exclude_tags)}, "
        f"全量相关性评审: {evaluate_all_relevance}, 标签名: {args.name_source}, 模态: {sorted(modalities)}",
        flush=True,
    )
    if excluded_tids:
        print(
            "已剔除词条: "
            + ", ".join(f"{e['tag_id']} {e['name']}({e['tag_name_en']})" for e in excluded_tids),
            flush=True,
        )
    for d in open_dirs:
        print(f"  - {d.dir_path}: {dir_counts[d.dir_path]} 条", flush=True)

    llm = make_llm_client(settings)
    client = make_review_client(settings, llm)
    calibre = review_calibre(settings, llm, client)
    print(f"评审模型: {calibre['model']} | 提示词版本: {calibre['prompt_version']}", flush=True)

    if args.dry_run:
        return 0

    if settings.use_mock_llm:
        raise RuntimeError("请关闭 TAGPLT_USE_MOCK_LLM 后运行真实评审实验")

    out = args.out
    movies_dir = out / "movies"
    movies_dir.mkdir(parents=True, exist_ok=True)
    config = {
        "dataset": str(args.dataset.resolve()),
        "scores": str(scores_path.resolve()),
        "library": str(library_path.resolve()),
        "threshold": args.threshold,
        "threshold_op": args.threshold_op,
        "exclude_tags": sorted(exclude_tags),
        "excluded_entries": excluded_tids,
        "name_source": args.name_source,
        "shared_unique_quality": True,
        "evaluate_all_relevance": evaluate_all_relevance,
        "open_dirs": [d.dir_path for d in open_dirs],
        "review": calibre,
        "modalities": sorted(modalities),
        "frames_per_scene": settings.mtg_frames_per_scene if "video" in modalities else 0,
        "max_frames": settings.mtg_max_frames if "video" in modalities else 0,
        "movies_total": len(groups),
        "movies_with_tags": len(nonempty_ids),
        "tags_total": total_tags,
        "unique_tags_total": len(unique_metas),
    }
    cfg_path = out / "config.json"
    if cfg_path.exists():
        existing = json.loads(cfg_path.read_text(encoding="utf8"))
        if existing != config:
            raise ValueError("实验配置与输出目录已有 config.json 不一致，请指定新目录")
    else:
        save_json(cfg_path, config)

    reusable_q_batches: dict[tuple[str, ...], tuple[dict[int, QualityResult], list[dict]]] = {}
    prev_q_all: dict[int, QualityResult] = {}
    reused_rel_by_movie: dict[str, dict[int, dict]] = {}
    if args.reuse_from:
        reusable_q_batches, prev_q_all = _extract_reusable_quality_batches(args.reuse_from)
        reused_rel_by_movie = _extract_reusable_relevance(args.reuse_from, groups)
        print(
            f"历史缓存复用源: {args.reuse_from} -> 可复用质量批次 {len(reusable_q_batches)} 批, "
            f"可复用相关性 {sum(len(v) for v in reused_rel_by_movie.values())} 条 ({len(reused_rel_by_movie)} 部影片)",
            flush=True,
        )

    weights = scope_weights(settings)
    quality_path = out / "quality.json"
    if quality_path.exists():
        quality_by_tid, _ = _load_quality_cache(quality_path)
        print(f"复用已缓存纯文本质量评分: {len(quality_by_tid)}/{len(unique_metas)} 词", flush=True)
    else:
        print(
            f"Step 1/2: 评估 {len(unique_metas)} 个不重复标签的纯文本质量 (batch={args.quality_batch_size}, 并发={args.concurrency})...",
            flush=True,
        )
        quality_by_tid, q_trace = run_sync(
            evaluate_unique_quality(
                unique_metas,
                client,
                weights,
                out.name,
                batch_size=args.quality_batch_size,
                reused_batches=reusable_q_batches,
            ),
            concurrency=args.concurrency,
            run_id=f"{out.name}:quality",
        )
        _save_quality_cache(quality_path, quality_by_tid, q_trace)
        if prev_q_all:
            changed = []
            for m in unique_metas:
                tid = m["tag_id"]
                old_q = prev_q_all.get(tid)
                new_q = quality_by_tid.get(tid)
                if old_q and new_q and (
                    old_q.semantics != new_q.semantics
                    or old_q.value_scores != new_q.value_scores
                    or old_q.quality_pass != new_q.quality_pass
                ):
                    changed.append((tid, m["name"], old_q, new_q))
            print(
                f"Step 1 对比历史质量评分（剔除 {sorted(exclude_tags)} 后重跑受影响批次）: 变动词数 = {len(changed)}",
                flush=True,
            )
            for tid, name, old_q, new_q in changed:
                print(
                    f"  * {tid} {name}: sem {old_q.semantics}->{new_q.semantics}, "
                    f"val {old_q.value_scores}->{new_q.value_scores}, "
                    f"pass {old_q.quality_pass}->{new_q.quality_pass}",
                    flush=True,
                )

    q_passed_tids = {tid for tid, q in quality_by_tid.items() if q.quality_pass is True}
    rel_target_instances = (
        total_tags
        if evaluate_all_relevance
        else sum(1 for g in groups.values() for r in g["rows"] if r["tag_id"] in q_passed_tids)
    )
    print(
        f"Step 1 完成: 唯一标签质量过线 {len(q_passed_tids)}/{len(unique_metas)} 词 -> "
        f"需覆盖全片相关性取证 {rel_target_instances}/{total_tags} 条",
        flush=True,
    )

    movie_payloads: dict[str, dict] = {}
    pending_ids: list[str] = []
    for mid in nonempty_ids:
        cached = movies_dir / f"{mid}.json"
        if cached.exists():
            data = json.loads(cached.read_text(encoding="utf8"))
            if _is_movie_cache_complete(
                data, groups[mid]["rows"], evaluate_all_relevance=evaluate_all_relevance
            ):
                movie_payloads[mid] = data
                continue
            # 同一输出目录断点续跑时，复用本目录已有有效相关性条目
            local_rel = {
                row["tag_id"]: ans
                for row, ans in zip(data.get("rows") or [], data.get("answers") or [], strict=True)
                if (ans.get("relevance") or {}).get("score") is not None
            }
            if local_rel:
                reused_rel_by_movie.setdefault(mid, {}).update(local_rel)
        pending_ids.append(mid)

    print(
        f"Step 2/2: 已完成 {len(movie_payloads)} 部，待处理 {len(pending_ids)} 部，并发={args.concurrency}",
        flush=True,
    )

    failed_movies: dict[str, str] = {}
    if pending_ids:
        run_sync(
            execute_movies_with_quality(
                args.dataset,
                groups,
                pending_ids,
                quality_by_tid,
                client,
                settings,
                modalities,
                weights,
                movies_dir,
                movie_payloads,
                failed_movies,
                evaluate_all_relevance=evaluate_all_relevance,
                reused_rel_by_movie=reused_rel_by_movie,
            ),
            concurrency=args.concurrency,
            run_id=f"{out.name}:relevance",
        )

    summary = write_reports(
        out,
        groups,
        movie_payloads,
        failed_movies,
        quality_by_tid,
        threshold_op=args.threshold_op,
    )
    print("\n=== OVERALL (含 Genre, 无 IMAX) ===", flush=True)
    print(json.dumps(summary["overall"], ensure_ascii=False, indent=2), flush=True)
    print("\n=== OVERALL WITHOUT GENRE ===", flush=True)
    print(json.dumps(summary["overall_without_genre"], ensure_ascii=False, indent=2), flush=True)
    print("\n=== BY DIR ===", flush=True)
    print(json.dumps(summary["by_dir"], ensure_ascii=False, indent=2), flush=True)
    if failed_movies:
        print(f"\n失败影片数: {len(failed_movies)} -> {list(failed_movies)}", flush=True)
        return 1
    unresolved_total = sum(
        1
        for p in movie_payloads.values()
        for a in p.get("answers", [])
        if not a.get("evaluated")
        or (evaluate_all_relevance and (a.get("relevance") or {}).get("score") is None)
    )
    if unresolved_total:
        print(f"\n仍有未完成评审条目: {unresolved_total} 条，可重新执行本命令续跑补齐", flush=True)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
