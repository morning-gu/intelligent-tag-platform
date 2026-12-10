"""先测梗概相似度，再用确定的阈值运行开放评测。

probe 仅使用本地文本嵌入。run 读取 probe 结果并调用现有开放评测流程。
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from tagplatform.api.routers.eval import StartOpenRunRequest
from tagplatform.capabilities.embed.embedding import LocalEmbedder, build_embedder
from tagplatform.capabilities.llm.client import make_llm_client
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.eval.film_references import (
    collect_film_reference_tags, rank_reference_movies, select_reference_neighbors,
    split_reference_movies,
)
from tagplatform.services.eval.open_service import OpenEvalService
from tagplatform.services.tags.library import SCOPE_CONTENT
from tagplatform.services.tags.library_xlsx import library_from_xlsx
from tagplatform.settings import get_settings

_REQUIRED_MOVIES = ("tt1099212", "tt1375666")  # 暮光之城、盗梦空间


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def probe(args: argparse.Namespace) -> None:
    if args.output.exists():
        raise ValueError(f"相似度文件已存在：{args.output}")
    reader = DatasetReader(args.dataset_root)
    holdout, reference = split_reference_movies(
        reader.list_assets(), list(_REQUIRED_MOVIES), holdout_count=16, seed=args.seed)
    model = args.embedding_model.resolve(strict=True)
    rankings = rank_reference_movies(reader, holdout, reference, LocalEmbedder(str(model)))
    _write_json(args.output, {
        "dataset_root": str(args.dataset_root.resolve()),
        "embedding_model": str(model),
        "seed": args.seed,
        "holdout_ids": holdout,
        "reference_ids": reference,
        "rankings": rankings,
    })
    print(f"{len(holdout)} 部留出片 × {len(reference)} 部参考片：{args.output.resolve()}")


def run(args: argparse.Namespace) -> int:
    data = json.loads(args.similarities.read_text(encoding="utf-8"))
    root = Path(data["dataset_root"])
    holdout = data["holdout_ids"]
    reference = set(data["reference_ids"])
    rankings = data["rankings"]
    if (reference.intersection(holdout) or set(rankings) != set(holdout)
            or any(len(rows) != len(reference) or {ref for ref, _ in rows} != reference
                   for rows in rankings.values())):
        raise ValueError("相似度文件的影片划分与排行不一致")
    if any(not math.isfinite(score) for rows in rankings.values() for _, score in rows):
        raise ValueError("相似度文件含有无效分数")
    neighbors = select_reference_neighbors(
        rankings, min_similarity=args.min_similarity, top_k=args.top_k)
    xlsx = root / "movietags-qr1.xlsx"
    gt_path = root / "gt" / "qr1-scores.csv"
    config = json.loads(args.run_config.read_text(encoding="utf-8-sig")) if args.run_config else {}
    config.update(movies={"mode": "custom", "ids": holdout}, dataset_root=str(root),
                  library_xlsx_path=str(xlsx))
    if args.concurrency is not None:
        config["concurrency"] = args.concurrency
    request = StartOpenRunRequest.model_validate(config)
    options = request.start_options()
    library = library_from_xlsx(xlsx.read_bytes())
    directories = [directory for directory in library.open_generation_dirs(options["policy"].dir_ids)
                   if library.scope_of(directory.dir_id) == SCOPE_CONTENT]
    if args.directory is not None:
        requested = set(args.directory)
        directories = [directory for directory in directories if directory.dir_name in requested]
        missing = requested - {directory.dir_name for directory in directories}
        if missing:
            raise ValueError(f"找不到可用于二阶段的目录：{', '.join(sorted(missing))}")
    dir_ids = {directory.dir_id for directory in directories}
    references = {
        asset_id: {key: tags for key, tags in by_dir.items() if key in dir_ids}
        for asset_id, by_dir in collect_film_reference_tags(neighbors, gt_path, library).items()
    }
    settings = get_settings()
    service = OpenEvalService(make_llm_client(settings), build_embedder(settings), settings)
    run_id = service.start(
        request.movies.model_dump(), dataset_root=str(root), library=library, **options,
        film_reference_tags=references, wait=True,
    )
    run_dir = Path(settings.open_eval_output_root) / run_id
    _write_json(run_dir / "film_references.json", {
        "similarities": str(args.similarities.resolve()), "dataset_root": str(root),
        "gt": str(gt_path), "library": str(xlsx),
        "min_similarity": args.min_similarity, "top_k": args.top_k, "min_relevance": 0.8,
        "holdout_ids": holdout, "reference_ids": data["reference_ids"], "matches": neighbors,
        "directories": {directory.dir_id: library.path_of(directory.dir_id) for directory in directories},
        "reference_tags": references,
    })
    status = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))["status"]
    print(f"开放评测 {status}，产物目录 {run_dir.resolve()}")
    return 0 if status == "succeeded" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    probe_parser = commands.add_parser("probe", help="计算留出片与参考库的梗概相似度")
    probe_parser.add_argument("--dataset-root", type=Path, required=True)
    probe_parser.add_argument("--embedding-model", type=Path, required=True, help="本地 BGE-M3 模型目录")
    probe_parser.add_argument("--output", type=Path, required=True)
    probe_parser.add_argument("--seed", type=int, default=42)
    run_parser = commands.add_parser("run", help="按指定的相似度阈值运行开放评测")
    run_parser.add_argument("--similarities", type=Path, required=True)
    run_parser.add_argument("--min-similarity", type=float, required=True)
    run_parser.add_argument("--top-k", type=int, default=5)
    run_parser.add_argument("--run-config", type=Path, help="开放评测启动请求 JSON，沿用其中的任务配置")
    run_parser.add_argument("--directory", action="append", help="仅向指定二阶段目录提供参考，可重复")
    run_parser.add_argument("--concurrency", type=int, help="覆盖本次评测的并发数")
    args = parser.parse_args()
    if args.command == "probe":
        probe(args)
        return 0
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
