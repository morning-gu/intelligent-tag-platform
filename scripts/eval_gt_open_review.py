"""按标签库开放目录筛选 GT 高分标签，走完整 v35 独立评审（语义 + 价值 + 相关性）。

用法：
  python scripts/eval_gt_open_review.py --out data/experiments/movietags-content-open-075-v35
同目录重跑会校验配置并复用已完成的单片评审结果（支持断点续跑）。
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

from dotenv import load_dotenv

from tagplatform.capabilities.llm.client import make_llm_client
from tagplatform.capabilities.llm.scheduling import run_sync, scheduler
from tagplatform.services.content.dataset import load_dataset_content
from tagplatform.services.eval.open_review import (
    make_review_client,
    review_async,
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


def load_open_gt_groups(
    dataset_root: Path,
    scores_path: Path,
    library_path: Path,
    threshold: float,
    name_source: str,
):
    lib = library_from_xlsx(library_path.read_bytes())
    open_dirs = target_directories(lib, None, ["content"])
    dir_by_id = {d.dir_id: d for d in open_dirs}
    open_tags = {}
    seen_names: dict[str, str] = {}
    for tag in lib.tags():
        if tag.dir_id not in dir_by_id:
            continue
        tid = int(tag.tag_id)
        display_name = resolve_tag_name(tag, name_source)
        if display_name in seen_names:
            raise ValueError(
                f"开放目录标签名冲突：{display_name!r} ({seen_names[display_name]} vs {tid})"
            )
        seen_names[display_name] = str(tid)
        directory = dir_by_id[tag.dir_id]
        open_tags[tid] = {
            "tag_id": tid,
            "name": display_name,
            "tag_name_en": tag.tag_name.strip(),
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
        if mid in groups and tid in open_tags and gt >= threshold:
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
    return open_dirs, groups


def _is_quality_passed(ans: dict) -> bool:
    if not ans.get("evaluated"):
        return False
    sem = (ans.get("semantics") or {}).get("score")
    val_obj = ans.get("value") or {}
    val = val_obj.get("score")
    dims = val_obj.get("dimensions") or {}
    if sem is None or val is None or not dims:
        return False
    return (
        sem >= OPEN_SCORE_FLOORS["semantics"]
        and val >= OPEN_SCORE_FLOORS["value"]
        and max(d["score"] for d in dims.values()) >= VALUE_DIRECTION_FLOOR
    )


def summarize(records: list[dict]) -> dict:
    def avg(values):
        nums = [v for v in values if v is not None]
        return round(sum(nums) / len(nums), 3) if nums else None

    evaluated = [r for r in records if r["review"].get("evaluated")]
    passed = sum(r["review"].get("pass") is True for r in evaluated)
    failed = sum(r["review"].get("pass") is False for r in evaluated)
    unknown = sum(r["review"].get("pass") is None for r in evaluated)

    sem_scores = [(r["review"].get("semantics") or {}).get("score") for r in evaluated]
    val_scores = [(r["review"].get("value") or {}).get("score") for r in evaluated]
    rel_scores = [(r["review"].get("relevance") or {}).get("score") for r in evaluated]

    sem_pass = sum(s is not None and s >= OPEN_SCORE_FLOORS["semantics"] for s in sem_scores)
    val_pass = sum(
        (r["review"].get("value") or {}).get("score") is not None
        and (r["review"].get("value") or {}).get("score") >= OPEN_SCORE_FLOORS["value"]
        and max(
            (d["score"] for d in ((r["review"].get("value") or {}).get("dimensions") or {}).values()),
            default=0,
        )
        >= VALUE_DIRECTION_FLOOR
        for r in evaluated
    )
    quality_pass = sum(_is_quality_passed(r["review"]) for r in evaluated)
    rel_evaluated = [
        r for r in evaluated if (r["review"].get("relevance") or {}).get("score") is not None
    ]
    rel_pass = sum(
        (r["review"].get("relevance") or {}).get("score", 0) >= OPEN_SCORE_FLOORS["relevance"]
        and len(r["review"].get("evidence_scene_ids") or []) >= 2
        for r in rel_evaluated
    )

    dim_means = {}
    for d in VALUE_DIRECTIONS:
        dim_means[d] = avg(
            ((r["review"].get("value") or {}).get("dimensions") or {})
            .get(d, {})
            .get("score")
            for r in evaluated
        )

    n_eval = len(evaluated)
    n_rel = len(rel_evaluated)
    return {
        "total": len(records),
        "evaluated": n_eval,
        "passed": passed,
        "failed": failed,
        "unknown": unknown,
        "pass_rate": round(passed / n_eval, 4) if n_eval else None,
        "semantics_pass": sem_pass,
        "semantics_pass_rate": round(sem_pass / n_eval, 4) if n_eval else None,
        "value_pass": val_pass,
        "value_pass_rate": round(val_pass / n_eval, 4) if n_eval else None,
        "quality_pass": quality_pass,
        "quality_pass_rate": round(quality_pass / n_eval, 4) if n_eval else None,
        "relevance_evaluated": n_rel,
        "relevance_pass": rel_pass,
        "relevance_pass_rate_of_rel_eval": round(rel_pass / n_rel, 4) if n_rel else None,
        "semantics_mean": avg(sem_scores),
        "value_mean": avg(val_scores),
        "relevance_mean": avg(rel_scores),
        "value_dimension_means": dim_means,
    }


def _gt_bucket(record: dict) -> str:
    if record["tag_id"] >= 10000:
        return "genre(1.0)"
    gt = record["gt"]
    for lo, hi in ((0.75, 0.80), (0.80, 0.85), (0.85, 0.90), (0.90, 0.95), (0.95, 1.01)):
        if lo <= gt < hi:
            end = "1.00]" if hi > 1.0 else f"{hi:.2f})"
            return f"[{lo:.2f}, {end}"
    return f"other({gt:.2f})"


def write_reports(
    out: Path,
    groups: dict[str, dict],
    movie_payloads: dict[str, dict],
    failed_movies: dict[str, str],
) -> dict:
    records = []
    per_movie = {}
    for mid, g in groups.items():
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
            rec = {
                "movie": mid,
                "title": g["title"],
                "dir_path": row["dir_path"],
                "tag_id": row["tag_id"],
                "name": row["name"],
                "tag_name_en": row["tag_name_en"],
                "gt": row["gt"],
                "review": ans,
            }
            records.append(rec)
            movie_records.append(rec)
        per_movie[mid] = {"title": g["title"], **summarize(movie_records)}

    by_dir_rows: dict[str, list[dict]] = defaultdict(list)
    by_bucket_rows: dict[str, list[dict]] = defaultdict(list)
    by_tag_rows: dict[str, list[dict]] = defaultdict(list)
    for rec in records:
        by_dir_rows[rec["dir_path"]].append(rec)
        by_bucket_rows[_gt_bucket(rec)].append(rec)
        by_tag_rows[f"{rec['name']} ({rec['tag_name_en']})"].append(rec)

    summary = {
        "overall": summarize(records),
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
                "综合通过",
                "已评",
                "判定原因",
                "语义",
                "呈现",
                "搜索",
                "推荐",
                "价值",
                "相关性",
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
            writer.writerow(
                [
                    rec["movie"],
                    rec["title"],
                    rec["dir_path"],
                    rec["tag_id"],
                    rec["name"],
                    rec["tag_name_en"],
                    rec["gt"],
                    ans.get("pass"),
                    ans.get("evaluated"),
                    ans.get("reason"),
                    sem.get("score"),
                    *(dims.get(d, {}).get("score") for d in VALUE_DIRECTIONS),
                    val.get("score"),
                    rel.get("score"),
                    ",".join(ans.get("evidence_scene_ids") or []),
                    ans.get("confidence"),
                    sem.get("reason"),
                    *(dims.get(d, {}).get("reason") for d in VALUE_DIRECTIONS),
                    rel.get("reason"),
                ]
            )
    return summary


async def execute_movies(
    dataset_root: Path,
    groups: dict[str, dict],
    pending_ids: list[str],
    client,
    settings: Settings,
    weights: dict,
    movies_dir: Path,
    movie_payloads: dict[str, dict],
    failed_movies: dict[str, str],
) -> None:
    total = len(groups)
    done_count = len(movie_payloads)

    async def run_one(mid: str):
        g = groups[mid]
        folder = dataset_root / "data" / mid
        content = load_dataset_content(folder / "content.json")
        if content.asset.asset_id != mid:
            raise ValueError(f"asset_id 不匹配：{mid} vs {content.asset.asset_id}")
        frames = prepare_frames(
            content, folder, settings.mtg_frames_per_scene, settings.mtg_max_frames
        )
        parts = film_frame_parts(content, frames)
        trace: dict = {}
        try:
            answers = await review_async(
                client,
                content,
                g["rows"],
                run_id=f"gt-open:{mid}:review",
                modalities=settings.mtg_modality_set,
                frame_parts=parts,
                trace=trace,
                value_weights=weights,
            )
            return {
                "ok": True,
                "payload": {
                    "movie": mid,
                    "title": g["title"],
                    "rows": g["rows"],
                    "answers": answers,
                    "trace": trace,
                    "frames": len(parts),
                    "scenes": len(content.content.scenes),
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
            n_q = sum(_is_quality_passed(a) for a in answers)
            print(
                f"[{done_count}/{total}] {mid} {title}: pass={n_pass}/{n_eval} (quality={n_q}, total={len(answers)})",
                flush=True,
            )
        else:
            failed_movies[mid] = outcome["error"]
            print(
                f"[{done_count}/{total}] {mid} {title}: FAILED ({outcome['error']})",
                flush=True,
            )

    await scheduler().map(pending_ids, run_one, on_result)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", type=Path, default=Path(r"D:\w00998271\MovieTagsV2_new"))
    p.add_argument("--scores", type=Path, default=None)
    p.add_argument("--library", type=Path, default=Path("docs/tags/movietags-content.xlsx"))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--threshold", type=float, default=0.75)
    p.add_argument("--name-source", choices=("alias0", "tag_name"), default="alias0")
    p.add_argument("--concurrency", type=int, default=6)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    scores_path = args.scores or (args.dataset / "gt" / "qr1-scores.csv")
    load_dotenv(".env", override=True)
    settings = Settings()

    open_dirs, groups = load_open_gt_groups(
        args.dataset, scores_path, args.library, args.threshold, args.name_source
    )
    nonempty_ids = [mid for mid, g in groups.items() if g["rows"]]
    total_tags = sum(len(g["rows"]) for g in groups.values())
    dir_counts: dict[str, int] = defaultdict(int)
    for g in groups.values():
        for r in g["rows"]:
            dir_counts[r["dir_path"]] += 1

    print(
        f"影片数: {len(groups)} (有标签 {len(nonempty_ids)}), 总标签数: {total_tags}, 阈值: {args.threshold}, 标签名: {args.name_source}",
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
        "library": str(args.library.resolve()),
        "threshold": args.threshold,
        "name_source": args.name_source,
        "open_dirs": [d.dir_path for d in open_dirs],
        "review": calibre,
        "modalities": sorted(settings.mtg_modality_set),
        "frames_per_scene": settings.mtg_frames_per_scene,
        "max_frames": settings.mtg_max_frames,
        "movies_total": len(groups),
        "tags_total": total_tags,
    }
    cfg_path = out / "config.json"
    if cfg_path.exists():
        existing = json.loads(cfg_path.read_text(encoding="utf8"))
        if existing != config:
            raise ValueError("实验配置与输出目录已有 config.json 不一致，请指定新目录")
    else:
        save_json(cfg_path, config)

    movie_payloads: dict[str, dict] = {}
    pending_ids: list[str] = []
    for mid in nonempty_ids:
        cached = movies_dir / f"{mid}.json"
        if cached.exists():
            data = json.loads(cached.read_text(encoding="utf8"))
            if len(data.get("answers", [])) == len(groups[mid]["rows"]):
                movie_payloads[mid] = data
                continue
        pending_ids.append(mid)

    print(
        f"已缓存 {len(movie_payloads)} 部，待评审 {len(pending_ids)} 部，并发={args.concurrency}",
        flush=True,
    )

    failed_movies: dict[str, str] = {}
    weights = scope_weights(settings)
    if pending_ids:
        run_sync(
            execute_movies(
                args.dataset,
                groups,
                pending_ids,
                client,
                settings,
                weights,
                movies_dir,
                movie_payloads,
                failed_movies,
            ),
            concurrency=args.concurrency,
            run_id=out.name,
        )

    summary = write_reports(out, groups, movie_payloads, failed_movies)
    print("\n=== OVERALL ===", flush=True)
    print(json.dumps(summary["overall"], ensure_ascii=False, indent=2), flush=True)
    print("\n=== BY DIR ===", flush=True)
    print(json.dumps(summary["by_dir"], ensure_ascii=False, indent=2), flush=True)
    if failed_movies:
        print(f"\n失败影片数: {len(failed_movies)} -> {list(failed_movies)}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
