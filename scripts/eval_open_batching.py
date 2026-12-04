"""用固定电影和目录依次运行开放生成合批实验，汇总成对指标。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import httpx

from tagplatform.settings import get_settings

DIRECTORIES = ("情感氛围", "共情主题", "情节事件")
MOVIES = ("tt0454876", "tt1659337", "tt0947798")
BATCHES = ((1, 1), (4, 1), (1, 3), (4, 3), (8, 3))
DATASET = "genome-emotion-scores"
EXPERIMENT_ROOT = Path("data/open-batching")
TERMINAL = {"succeeded", "failed", "aborted", "cancelled", "interrupted"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def seed(source: Path, manifest: Path):
    from dotenv import load_dotenv
    from sqlalchemy import func, select

    from tagplatform.capabilities.embed.embedding import build_embedder
    from tagplatform.capabilities.storage import create_engine_for, make_session_factory
    from tagplatform.capabilities.storage.models import MediaAsset, TagCatalog, TagDefine
    from tagplatform.services.tags.governance.excel import parse_tag_excel
    from tagplatform.services.tags.governance.pipeline import run_governance
    from tagplatform.services.tags.library import TagLibrary

    load_dotenv(".env")
    settings = get_settings()
    database = Path(settings.database_path).resolve()
    data_root = (Path.cwd() / "data").resolve()
    if not database.is_relative_to(data_root) or not database.is_file():
        raise SystemExit("请在实验 worktree 中先迁移 data/ 下的独立数据库")
    if list(Path(settings.open_eval_output_root).glob("*/meta.json")):
        raise SystemExit("实验库初始化要求评测历史为空")

    original = source.read_bytes()
    parsed = parse_tag_excel(original)
    if parsed.header_error:
        raise SystemExit(parsed.header_error)
    by_name = {row.tag_name: row for row in parsed.rows if row.is_dir}
    selected = set()
    for name in DIRECTORIES:
        while name and name not in selected:
            selected.add(name)
            name = by_name[name].parent_tag
    rows = [row for row in parsed.rows
            if (row.is_dir and row.tag_name in selected)
            or (not row.is_dir and row.parent_tag in DIRECTORIES and row.tag_type == "val_fixed")]
    expected = Counter(row.parent_tag for row in rows if not row.is_dir)
    if set(expected) != set(DIRECTORIES):
        raise SystemExit(f"工作簿目录缺少具体标签：{expected}")
    engine = create_engine_for(str(database))
    with make_session_factory(engine)() as session:
        counts = [session.scalar(select(func.count()).select_from(model))
                  for model in (TagCatalog, TagDefine, MediaAsset)]
        if any(counts):
            raise SystemExit(f"实验库初始化要求目录、标签和资产为空：{counts}")
        result = run_governance(rows, session, build_embedder(settings), file_name=source.name)
        dirs = session.scalars(select(TagCatalog)).all()
        tags = session.scalars(select(TagDefine)).all()
    library = TagLibrary.from_rows(dirs, tags)
    targets = {row.dir_name: row.dir_id for row in library.open_generation_dirs(None)}
    dir_names = {directory.dir_id: directory.dir_name for directory in dirs}
    actual = Counter(dir_names[row.dir_id] for row in tags)
    if set(targets) != set(DIRECTORIES) or actual != expected:
        raise SystemExit(f"导入结果与实验清单不符：{result}")
    write_json(manifest, {"sha256": hashlib.sha256(original).hexdigest(),
                          "directories": targets, "tags_by_directory": dict(actual)})
    print(f"实验标签库已就绪：{dict(actual)}", flush=True)


def _paired_metrics(folder: Path):
    report = read_json(folder / "report.json")
    raw = read_json(folder / "raw_results.json")
    movies = []
    for result in raw:
        audit_path = folder / "audit" / f"{result['tt']}.json"
        audit = read_json(audit_path) if audit_path.is_file() else {}
        phases = {run["scope"]: run for run in audit.get("runs", [])}
        requests = [request for run in phases.values() for request in run["requests"]]
        tags = result["hits"] + result["new_words"]
        reviews = [tag["review"] for tag in tags if (tag.get("review") or {}).get("evaluated")]
        scores = {}
        for axis in ("relevance", "semantics", "value"):
            values = [review[axis]["score"] for review in reviews if review[axis]["score"] is not None]
            scores[axis] = round(sum(values) / len(values), 3) if values else None
        passed_tags = [tag for tag in tags if (tag.get("review") or {}).get("pass") is True]
        movies.append({
            "tt": result["tt"], "title": result["title"], "ok": result["ok"],
            "review_error": result["review_error"], "tags": len(tags),
            "passed": len(passed_tags),
            "passed_by_level": dict(Counter(tag.get("level") or "unknown" for tag in passed_tags)),
            "passed_tags": [tag.get("name") or tag.get("tag_name") for tag in passed_tags],
            "axes": scores, "movie_seconds": result["elapsed_ms"] / 1000,
            "scene_calls": phases.get("scene", {}).get("calls"),
            "film_calls": phases.get("film", {}).get("calls", 0) if phases else None,
            "candidate_seconds": round(sum(run["elapsed_s"] for run in phases.values()), 3) if phases else None,
            "judge_calls": audit.get("judge_usage", {}).get("calls"),
            "usage": audit.get("usage"), "candidate_items": sum(run["items"] for run in phases.values()),
            "covered_slots": sum(request["covered_slots"] for request in requests),
            "unparsed_calls": sum(not request["parsed"] for request in requests),
            "invalid_routes": sum(request["invalid_routes"] for request in requests),
        })
    return report, movies


def experiment_runs(root, payload):
    expected_movies = set(payload["movies"]["ids"])
    expected_dirs = set(payload["policy"]["dir_ids"])
    for path in root.glob("*/meta.json"):
        try:
            meta = read_json(path)
        except (OSError, ValueError):
            continue
        if (meta.get("generation_batch") and not meta.get("source_run_id")
                and set(meta["movies"]["ids"]) == expected_movies
                and meta["dataset"]["id"] == payload["dataset"]
                and meta["concurrency"] == payload["concurrency"]
                and set(meta["policy"]["dir_ids"] or ()) == expected_dirs):
            yield meta


def save_comparison(root, payload, directory):
    rows = []
    for meta in sorted(experiment_runs(root, payload), key=lambda meta: meta["started_at"]):
        run_id = meta["run_id"]
        folder = root / run_id
        if meta["status"] not in TERMINAL or not (folder / "metrics.csv").is_file():
            continue
        report, movies = _paired_metrics(folder)
        def total(key):
            return sum(movie[key] or 0 for movie in movies if movie["ok"])

        elapsed = datetime.fromisoformat(meta["finished_at"]) - datetime.fromisoformat(meta["started_at"])
        rows.append({
            "run_id": run_id, "batch": meta["generation_batch"], "status": meta["status"],
            "wall_seconds": round(elapsed.total_seconds(), 1),
            "candidate_seconds": round(total("candidate_seconds"), 1),
            "candidate_calls": total("scene_calls") + total("film_calls"),
            "judge_calls": total("judge_calls"),
            "prompt_tokens": sum((movie["usage"] or {}).get("prompt_tokens", 0) for movie in movies),
            "completion_tokens": sum((movie["usage"] or {}).get("completion_tokens", 0) for movie in movies),
            "summary": report["summary"], "sample": report["sample_accounting"],
            "movies": movies,
        })
    write_json(directory / "comparison.json", rows)
    lines = [
        "# 开放生成合批实验", "",
        "调用数与候选耗时汇总成功生成的影片。候选耗时为逐片累加，整轮耗时含 Judge 和开放复评。", "",
        "| j×k | 任务 | 成功/总数 | 复评失败 | 候选调用 | Judge 调用 | 候选耗时（秒） | 整轮耗时（秒） | 合格/产出 | 复评通过率 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        batch, summary, sample = row["batch"], row["summary"], row["sample"]
        rate = summary["pass_rate"]
        rate_text = f"{rate:.1%}" if rate is not None else "—"
        lines.append(f"| {batch['scenes']}×{batch['directories']} | {row['run_id']} | "
                     f"{sample['ok']}/{sample['total']} | {sample['review_failed']} | "
                     f"{row['candidate_calls']} | {row['judge_calls']} | "
                     f"{row['candidate_seconds']} | {row['wall_seconds']} | "
                     f"{summary['passed_tags']}/{summary['total_tags']} | {rate_text} |")
    lines.extend([
        "", "## 同片对照", "",
        "| j×k | 影片 | 候选数 | 合格/产出 | 关联性 / 语义 / 价值 | 有候选的组合数 | 解析失败请求 | 无效归属 |",
        "|---|---|---:|---:|---|---:|---:|---:|",
    ])
    for row in rows:
        batch = row["batch"]
        for movie in row["movies"]:
            score_text = " / ".join(f"{score:.2f}" if score is not None else "—"
                                    for score in movie["axes"].values())
            lines.append(f"| {batch['scenes']}×{batch['directories']} | {movie['title']} | "
                         f"{movie['candidate_items']} | {movie['passed']}/{movie['tags']} | "
                         f"{score_text} | {movie['covered_slots']} | {movie['unparsed_calls']} | "
                         f"{movie['invalid_routes']} |")
    (directory / "comparison.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def execute(url, batches, movies, report_dir):
    settings = get_settings()
    root = Path(settings.open_eval_output_root)
    manifest = read_json(EXPERIMENT_ROOT / "library.json")
    with httpx.Client(base_url=url, timeout=30, trust_env=False) as client:
        def request(method, path, **kwargs):
            response = client.request(method, path, **kwargs)
            if response.status_code == 401 and path != "/api/v1/auth/login":
                login()
                response = client.request(method, path, **kwargs)
            response.raise_for_status()
            return response.json()

        def login():
            request("POST", "/api/v1/auth/login", json={
                "username": "admin", "password": os.getenv("TAGPLT_ADMIN_PASSWORD", "admin123")})

        login()
        payload = {
            "dataset": DATASET, "movies": {"mode": "custom", "ids": list(movies)},
            "concurrency": 2, "policy": {"dir_ids": list(manifest["directories"].values())},
        }
        for j, k in batches:
            batch = {"scenes": j, "directories": k}
            matches = [meta for meta in experiment_runs(root, payload)
                       if meta["generation_batch"] == batch]
            if matches:
                run_id = max(matches, key=lambda meta: meta["started_at"])["run_id"]
                status = request("GET", f"/api/v1/eval/open/runs/{run_id}")
                if status["status"] not in {"running", "succeeded"}:
                    matches = []
            if not matches:
                for attempt in range(6):
                    try:
                        run_id = request("POST", "/api/v1/eval/open/runs", json={
                            **payload, "generation_batch": batch})["run_id"]
                        break
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code != 409 or attempt == 5:
                            raise
                        time.sleep(2)
            print(f"{j}x{k} {run_id}", flush=True)
            last = None
            while True:
                status = request("GET", f"/api/v1/eval/open/runs/{run_id}")
                if (progress := (status["status"], status["done"], status["failed"])) != last:
                    last = progress
                    print(f"  {progress}", flush=True)
                if status["status"] in TERMINAL:
                    break
                time.sleep(10)
            report_path = root / run_id / "metrics.csv"
            deadline = time.monotonic() + 30
            while not report_path.is_file() and time.monotonic() < deadline:
                time.sleep(1)
            if not report_path.is_file():
                raise SystemExit(f"任务已结束，未产生报告：{run_id}")
            save_comparison(root, payload, report_dir)


def parse_batch(value):
    try:
        sizes = tuple(map(int, value.lower().split("x")))
        if len(sizes) == 2 and all(1 <= n <= 16 for n in sizes):
            return sizes
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("批大小用 JxK 表示，J 和 K 各为 1 到 16")


def parse_movie(value):
    if re.fullmatch(r"tt[0-9]+", value):
        return value
    raise argparse.ArgumentTypeError("影片 ID 应为 tt 后接数字")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="首次运行时从此标签工作簿初始化实验库")
    parser.add_argument("--url", default="http://127.0.0.1:8112")
    parser.add_argument("--batch", type=parse_batch, action="append")
    parser.add_argument("--movie", type=parse_movie, action="append",
                        help="指定影片 IMDb ID，可重复传入。显式选片的报告单独保存")
    args = parser.parse_args()
    if args.source:
        EXPERIMENT_ROOT.mkdir(parents=True, exist_ok=True)
        seed(args.source, EXPERIMENT_ROOT / "library.json")
        return

    movies = sorted(set(args.movie or MOVIES))
    report_dir = EXPERIMENT_ROOT
    if args.movie:
        report_dir /= "movies-" + "-".join(movies)
    report_dir.mkdir(parents=True, exist_ok=True)
    execute(args.url, args.batch or BATCHES, movies, report_dir)


if __name__ == "__main__":
    main()
