"""使用独立标签库快照串行运行 MovieTagsV2 开放评审并发实验。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values

from tagplatform.capabilities.embed import build_embedder
from tagplatform.capabilities.llm.client import make_llm_client
from tagplatform.services.eval.dataset import load_movie_content, usable_movies_from_gt
from tagplatform.services.eval.open_service import OpenEvalService
from tagplatform.services.generation.base import GenerationPolicy
from tagplatform.services.generation.open.mtg.keyframes import plan_scene_frames
from tagplatform.services.tags.library import Directory, TagDef, TagLibrary
from tagplatform.services.tags.library_xlsx import library_from_xlsx
from tagplatform.settings import Settings


MODEL = "Qwen3.8-27B"
EMBEDDING = "bge-m3"
DATASET = "genome-scores"
MOVIES = (
    "tt0120890", "tt1454468", "tt0086879", "tt0109686", "tt1186367", "tt0120660",
    "tt0120902", "tt0117060", "tt0126886", "tt0117500", "tt1907668", "tt0163025",
    "tt0116922", "tt0959337", "tt0113277", "tt0119654",
)
BATCHES = ((1, 1), (1, 2), (1, 3), (1, 4), (1, 5), (2, 1), (4, 1), (6, 1), (8, 1))
CONCURRENCIES = (2, 4, 8)
AUTH_ERROR = re.compile(r"\b(?:401|403)\b|unauthori[sz]ed|authentication failed|invalid api key",
                        re.IGNORECASE)


def write_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for attempt in range(5):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.1)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot_library(workbook, root):
    started = time.monotonic()
    data = workbook.read_bytes()
    library = library_from_xlsx(data)
    # xlsx 桥接会把没有所属目录的标签放进「未分类」，实验仍只选有明确归属的五个目录。
    targets = {row.dir_id: row.dir_name for row in library.open_generation_dirs(None)
               if row.dir_name != "未分类"}
    if len(targets) != 5:
        raise ValueError(f"标签集预期有 5 个开放目录，实际目录为 {targets}")
    tags = library.tags()
    write_json(root / "library.json", {
        "sha256": hashlib.sha256(data).hexdigest(),
        "directories": targets, "tags": len(tags), "elapsed_s": time.monotonic() - started,
        # 无 ID 的工作簿在加载时生成 ID。存下库快照，接续时沿用同一组 ID。
        "snapshot": {
            "version": library.version, "source": library.source,
            "directories": [asdict(row) for row in library.dirs()],
            "tags": [asdict(row) for row in tags],
        },
    })
    return library, list(targets)


def restore_library(archive):
    snapshot = archive["snapshot"]
    library = TagLibrary(
        [Directory(**(row | {"aliases": tuple(row["aliases"])}))
         for row in snapshot["directories"]],
        [TagDef(**(row | {"aliases": tuple(row["aliases"])})) for row in snapshot["tags"]],
        version=snapshot["version"], source=snapshot["source"],
    )
    return library, list(archive["directories"])


def gateway_problem(run_dir, rows):
    def scan(value):
        if isinstance(value, dict):
            routed = value.get("response_model")
            expected = EMBEDDING if value.get("model") == EMBEDDING else MODEL
            if routed and routed.casefold() != expected.casefold():
                return f"网关返回模型 {routed}，预期 {expected}"
            if value.get("status_code") in {401, 403} or any(
                isinstance(value.get(key), str) and AUTH_ERROR.search(value[key])
                for key in ("error", "review_error")
            ):
                return "网关鉴权失败"
            values = value.values()
        elif isinstance(value, list):
            values = value
        else:
            return None
        return next((problem for item in values if (problem := scan(item))), None)

    for row in rows:
        if problem := scan({"error": row["error"], "review_error": row["review_error"]}):
            return problem
        for folder in ("audit", "review"):
            path = run_dir / folder / f"{row['tt']}.json"
            if not path.is_file():
                continue
            detail = read_json(path)
            if problem := scan({
                key: detail[key] for key in ("error", "timing", "generation_attempts", "batches")
                if key in detail
            }):
                return problem
    return None


def execute(service, entry, policy, library, gt_path, update):
    run_id = service.start(DATASET, {"mode": "custom", "ids": list(MOVIES)},
                           library=library, gt_path=str(gt_path),
                           concurrency=entry["concurrency"], policy=policy,
                           generation_batch=(entry["j"], entry["k"]))
    entry["run_id"] = run_id
    last = None
    while True:
        state = asdict(service.get(run_id))
        if state != last:
            entry.update(state)
            update("running")
            print(f"{entry['label']} {run_id} {state['status']} "
                  f"{state['done']}/{state['total']}，生成失败 {state['failed']}", flush=True)
            last = state
        if state["status"] != "running" and service.active_run_id_lockless() is None:
            break
        time.sleep(5)

    run_dir = Path(service.settings.open_eval_output_root) / run_id
    for artifact in ("meta.json", "raw_results.json", "report.json", "report.md", "metrics.csv"):
        if not (run_dir / artifact).is_file():
            raise RuntimeError(f"{run_id} 缺少终态归档 {artifact}")
    rows = read_json(run_dir / "raw_results.json")
    for row in rows:
        if row["ok"] and not (run_dir / "audit" / f"{row['tt']}.json").is_file():
            raise RuntimeError(f"{run_id} 缺少 {row['tt']} 的生产归档")
        if (row["hits"] or row["new_words"]) and not all(
            (run_dir / folder / f"{row['tt']}.json").is_file()
            for folder in ("produced", "review")
        ):
            raise RuntimeError(f"{run_id} 缺少 {row['tt']} 的送审或评审归档")
    entry["review_failed"] = sum(row["review_error"] is not None for row in rows)
    update("running")
    if problem := gateway_problem(run_dir, rows):
        raise RuntimeError(problem)
    if state["status"] != "succeeded":
        raise RuntimeError(f"{run_id} {state['status']}: {state['error']}")


def task_queue(concurrencies, *, largest_first=False):
    batches = sorted(BATCHES, key=lambda batch: -batch[0] * batch[1]) if largest_first else BATCHES
    return [
        {"label": f"{j}x{k}-c{count}", "j": j, "k": k, "concurrency": count,
         "review_concurrency": count, "status": "pending"}
        for count in concurrencies for j, k in batches
    ]


def resume_queue(root, after, concurrencies, *, largest_first):
    previous = read_json(root / "progress.json")
    last = next(entry for entry in previous["tasks"] if entry["label"] == after)
    if last["status"] != "succeeded":
        raise RuntimeError(f"接续点 {after} 尚未成功归档")
    run_dir = root / "eval" / "open" / last["run_id"]
    if any(not (run_dir / name).is_file()
           for name in ("meta.json", "raw_results.json", "report.json", "report.md", "metrics.csv")):
        raise RuntimeError(f"接续点 {after} 缺少终态归档")
    if problem := gateway_problem(run_dir, read_json(run_dir / "raw_results.json")):
        raise RuntimeError(problem)
    if any(entry["status"] == "running" for entry in previous["tasks"]):
        raise RuntimeError("仍有评审任务在运行")
    completed = [entry for entry in previous["tasks"] if entry["status"] == "succeeded"]
    completed_labels = {entry["label"] for entry in completed}
    pending = [entry for entry in task_queue(concurrencies, largest_first=largest_first)
               if entry["label"] not in completed_labels]
    kept_labels = completed_labels | {entry["label"] for entry in pending}
    skipped = [{**entry, "status": "skipped"} for entry in previous["tasks"]
               if entry["label"] not in kept_labels]
    write_json(root / "progress-before-resume.json", previous)
    return completed + pending + skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", required=True, type=Path)
    parser.add_argument("--dataset-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--resume-after", metavar="TASK")
    parser.add_argument("--concurrency", type=int, choices=CONCURRENCIES, action="append")
    parser.add_argument("--largest-first", action="store_true")
    args = parser.parse_args()
    concurrencies = tuple(dict.fromkeys(args.concurrency or CONCURRENCIES))
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    library_archive = read_json(root / "library.json") if args.resume_after else None
    if library_archive is not None and "snapshot" not in library_archive:
        raise RuntimeError("此归档使用旧版数据库标签库，请使用原实验分支接续")
    # 即使误启动两个后台进程，也只有一个能领取该归档目录。
    lock_name = "resume.lock" if args.resume_after else "runner.lock"
    with (root / lock_name).open("x", encoding="utf-8") as lock:
        lock.write(f"{os.getpid()}\n")
    entries = (resume_queue(root, args.resume_after, concurrencies, largest_first=args.largest_first)
               if args.resume_after else task_queue(concurrencies, largest_first=args.largest_first))
    state = {"pid": os.getpid(), "tasks": entries}

    def update(status, **extras):
        state.update(status=status, updated_at=datetime.now().astimezone().isoformat(), **extras)
        write_json(root / "progress.json", state)

    try:
        update("preparing")
        workbook = args.workbook.resolve(strict=True)
        dataset = args.dataset_root.resolve(strict=True)
        gt_path = dataset / "gt" / f"{DATASET}.csv"
        available = usable_movies_from_gt(str(dataset), str(gt_path))
        if set(MOVIES) - set(available):
            raise ValueError("固定片单与数据集的可评影片不一致")

        gateway = dotenv_values(".env")
        os.environ["OPENAI_BASE_URL"] = gateway["OPENAI_BASE_URL"]
        os.environ["OPENAI_API_KEY"] = gateway.get("OPENAI_API_KEY") or "not-required"
        settings = Settings(
            _env_file=None,
            dataset_root=str(dataset), eval_dataset_root=str(dataset),
            movie_asset_root=str(dataset / "data"), movie_asset_extra_roots="",
            output_root=str(root),
            llm_base_url_env="OPENAI_BASE_URL", llm_api_key_env="OPENAI_API_KEY",
            llm_model=MODEL, mtg_judge_model=MODEL, mtg_judge_enabled=True,
            open_eval_review_model=MODEL, open_eval_review_base_url_env="OPENAI_BASE_URL",
            open_eval_review_api_key_env="OPENAI_API_KEY", use_mock_llm=False,
            use_mock_embedder=False, embedding_backend="remote",
            embedding_api_base=gateway["OPENAI_BASE_URL"], embedding_api_model=EMBEDDING,
            mtg_modalities="video,script,dialogue", open_eval_detailed_audit=True,
        )
        movies = []
        for tt in MOVIES:
            content = load_movie_content(str(dataset), tt)
            frames = plan_scene_frames(
                content, settings.dataset_root, per_scene=settings.mtg_frames_per_scene,
                max_frames=settings.mtg_max_frames, movie_asset_root=settings.movie_asset_root,
            )
            if not frames:
                raise ValueError(f"{tt} 缺少可发送的关键帧")
            movies.append({
                "id": tt, "title": content.asset.title, "scenes": len(content.content.scenes),
                "content_sha256": digest(dataset / "data" / tt / "content.json"),
                "frames": {scene_id: [{"path": str(frame.relative_to(dataset)), "sha256": digest(frame)}
                                       for frame in paths]
                           for scene_id, paths in frames.items() if paths},
            })
        manifest = {
            "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            "workbook": str(workbook), "workbook_sha256": digest(workbook),
            "dataset_root": str(dataset), "dataset_selector": DATASET,
            "dataset_selector_sha256": digest(gt_path),
            "movies": movies,
            "web_memes_enabled": False, "tasks": entries,
            "settings": {key: value for key, value in settings.model_dump().items()
                         if key.startswith(("llm_", "mtg_", "open_library_", "open_eval_", "tag_value_",
                                            "embedding_"))
                         and not key.endswith(("_key", "_token"))},
        }
        if library_archive is not None:
            previous = read_json(root / "manifest.json")
            for key in ("workbook_sha256", "dataset_selector_sha256", "movies", "settings"):
                if previous[key] != manifest[key]:
                    raise RuntimeError(f"接续实验时原配置已变化：{key}")
            if library_archive["sha256"] != manifest["workbook_sha256"]:
                raise RuntimeError("接续实验时标签库快照与工作簿不一致")
            library, dir_ids = restore_library(library_archive)
            write_json(root / "manifest-resumed.json", manifest)
        else:
            library, dir_ids = snapshot_library(workbook, root)
            write_json(root / "manifest.json", manifest)
        policy = GenerationPolicy(dir_ids=dir_ids, web_memes_enabled=False)
        llm = make_llm_client(settings)
        embedder = build_embedder(settings)
        for count in concurrencies:
            service = OpenEvalService(
                llm, embedder, settings.model_copy(update={"open_eval_review_concurrency": count}),
            )
            for entry in entries:
                if entry["concurrency"] == count and entry["status"] == "pending":
                    execute(service, entry, policy, library, gt_path, update)
        update("succeeded")
    except Exception as exc:
        update("paused", error=str(exc))
        raise


if __name__ == "__main__":
    main()
