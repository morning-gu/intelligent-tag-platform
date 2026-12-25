"""对 MovieTags Genome 高分标签独立做全片相关性与标签价值评审。

用法：python scripts/eval_genome_review.py 数据集根目录 genome_tags.csv 输出目录
同目录重跑会复用原始响应，影片材料或提示词有变化时请使用新目录。
"""

import argparse
import csv
import json
import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tagplatform.capabilities.llm.client import make_llm_client
from tagplatform.capabilities.llm.response_json import payload
from tagplatform.capabilities.prompts.open_review import (
    _content_value_rubric,
    _recommendation_rubric,
)
from tagplatform.services.content.dataset import load_dataset_content
from tagplatform.services.content.rendering import FilmMaterial, messages
from tagplatform.services.eval.open_review import make_review_client, review_calibre
from tagplatform.services.generation.open.keyframes import (
    film_frame_parts,
    prepare_frames,
)
from tagplatform.services.tags.open_scoring import ScoringItem, Target
from tagplatform.services.tags.open_scoring.decision import (
    OPEN_SCORE_FLOORS,
    VALUE_DIRECTION_FLOOR,
)
from tagplatform.services.tags.open_scoring.evidence import select_open_scene_evidence
from tagplatform.services.tags.open_scoring.messages import (
    batch_by_unique_tag,
    build_open_scoring_messages,
)
from tagplatform.services.tags.open_scoring.parse import Axis, Direction
from tagplatform.services.tags.value_scoring import (
    VALUE_DIRECTIONS,
    aggregate_value_score,
)
from tagplatform.settings import Settings

VALUE_PROMPT = "\n\n".join(
    (
        "你是影视标签质量评估员。站在未看过影片、只看到标签名称的用户角度，脱离具体影片，分别评估呈现、搜索与推荐。逐项说明理由，各方向互不推分。",
        _content_value_rubric,
        _recommendation_rubric,
        "仅输出 JSON 对象，reviews 数组中每项原样返回 tag 和 presentation、search、recommendation 三个对象，各包含 reason（简短中文理由）和 score（1–5 整数）。每个标签恰好一次。",
    )
)


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def sample(root, names_file, threshold, count, seed):
    names = {int(r["tag_id"]): r["tag"] for r in read_csv(names_file)}
    films = {r["imdb_id"]: r["title_cn"] for r in read_csv(root / "movie_list.csv")}
    chosen = random.Random(seed).sample(sorted(films), count)
    groups = {i: {} for i in chosen}
    for r in read_csv(root / "gt/genome-scores.csv"):
        i, gt = r["movieId"], float(r["relevance"])
        if i in groups and gt >= threshold:
            tid = int(r["tagId"])
            name = names[tid]
            if name in groups[i]:
                raise ValueError((i, name))
            groups[i][name] = {
                "movie": i,
                "title": films[i],
                "tag_id": tid,
                "tag": name,
                "gt": gt,
            }
    return groups


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")


def evaluate(client, path, tags, material, movie_id):
    axes = ("relevance",) if material else VALUE_DIRECTIONS
    model = Axis if material else Direction
    found = {}
    for attempt in range(3):
        pending = [t for t in tags if t not in found]
        if not pending:
            break
        if material:
            items = [
                ScoringItem(
                    str(n),
                    t,
                    None,
                    "content",
                    None,
                    None,
                    Target("content", movie_id),
                )
                for n, t in enumerate(pending)
            ]
            request = build_open_scoring_messages(
                material.text,
                items,
                frame_parts=material.parts,
                retry=bool(attempt),
                review=True,
            )
        else:
            request = messages(VALUE_PROMPT, json.dumps(pending, ensure_ascii=False))
        raw_path = path.with_suffix(f".{attempt}.txt")
        if not raw_path.exists():
            resp = client.complete(request, path.stem)
            if not resp.content:
                continue
            raw_path.write_text(resp.content, encoding="utf8")
        try:
            reviews = payload(raw_path.read_text(encoding="utf8"))["reviews"]
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(reviews, list):
            continue
        for t in pending:
            matches = [r for r in reviews if isinstance(r, dict) and r.get("tag") == t]
            if len(matches) != 1:
                continue
            try:
                found[t] = {
                    k: model.model_validate(matches[0][k]).model_dump() for k in axes
                }
            except (KeyError, ValueError):
                continue
            if material:
                found[t]["evidence"] = select_open_scene_evidence(
                    material.known_ids, found[t]["relevance"]["reason"]
                )
    save(path, found)
    print(path.stem, len(found), "/", len(tags), flush=True)
    return found


def summarize(results):
    def avg(values):
        values = [v for v in values if v is not None]
        return round(sum(values) / len(values), 3) if values else None

    judged = [r for r in results if "pass" in r]
    passed = sum(r["pass"] for r in judged)
    return {
        "total": len(results),
        "judged": len(judged),
        "passed": passed,
        "pass_rate": passed / len(judged) if judged else None,
        "film_pass": sum(bool(r.get("film_pass")) for r in results),
        "value_pass": sum(bool(r.get("value_pass")) for r in results),
        "relevance_mean": avg(r.get("relevance", {}).get("score") for r in results),
        "value_mean": avg(r.get("value") for r in results),
    }


def report(out, results, groups):
    save(out / "results.json", results)
    summary = summarize(results)
    print(summary)
    save(
        out / "summary.json",
        {
            "overall": summary,
            "movies": {i: summarize(list(rows.values())) for i, rows in groups.items()},
        },
    )
    axes = ("relevance", *VALUE_DIRECTIONS)
    with (out / "details.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "影片ID",
                "片名",
                "标签ID",
                "标签",
                "GT",
                "相关性",
                "呈现",
                "搜索",
                "推荐",
                "价值",
                "相关性通过",
                "价值通过",
                "综合通过",
                "证据场景",
                "相关性理由",
                "呈现理由",
                "搜索理由",
                "推荐理由",
            ]
        )
        for r in results:
            writer.writerow(
                [
                    r["movie"],
                    r["title"],
                    r["tag_id"],
                    r["tag"],
                    r["gt"],
                    *(r.get(k, {}).get("score") for k in axes),
                    r.get("value"),
                    r.get("film_pass"),
                    r.get("value_pass"),
                    r.get("pass"),
                    ",".join(r.get("evidence", [])),
                    *(r.get(k, {}).get("reason") for k in axes),
                ]
            )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("names", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--threshold", type=float, default=0.75)
    p.add_argument("--count", type=int, default=10)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--workers", type=int, default=6)
    args = p.parse_args()
    s = Settings()
    if s.use_mock_llm:
        raise RuntimeError("需要真实评审模型")
    llm = make_llm_client(s)
    client = make_review_client(s, llm)
    meta = review_calibre(s, llm, client)
    meta["batch_size"] = 10
    groups = sample(args.root, args.names, args.threshold, args.count, args.seed)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    config = {
        "dataset": str(args.root.resolve()),
        "names": str(args.names.resolve()),
        "review": meta,
        "threshold": args.threshold,
        "seed": args.seed,
        "films": groups,
        "modalities": sorted(s.mtg_modality_set),
        "value_prompt": VALUE_PROMPT,
        "frames_per_scene": s.mtg_frames_per_scene,
        "max_frames": s.mtg_max_frames,
    }
    cfg = out / "config.json"
    if cfg.exists() and json.loads(cfg.read_text(encoding="utf8")) != config:
        raise ValueError("实验配置变化，请指定新目录")
    save(cfg, config)
    jobs = []
    with ThreadPoolExecutor(args.workers) as pool:
        for i, rows in groups.items():
            folder = args.root / "data" / i
            content = load_dataset_content(folder / "content.json")
            if content.asset.asset_id != i:
                raise ValueError(i)
            frames = prepare_frames(
                content, folder, s.mtg_frames_per_scene, s.mtg_max_frames
            )
            material = FilmMaterial.build(
                content, s.mtg_modality_set, film_frame_parts(content, frames)
            )
            for n, tags in enumerate(
                batch_by_unique_tag(rows, str, batch_size=meta["batch_size"])
            ):
                for kind, mat in (("film", material), ("value", None)):
                    job = pool.submit(
                        evaluate, client, out / f"{i}_{n}_{kind}.json", tags, mat, i
                    )
                    jobs.append((rows, job))
        for rows, job in jobs:
            for t, scores in job.result().items():
                rows[t].update(scores)
    results = [r for rows in groups.values() for r in rows.values()]
    for r in results:
        if all(k in r for k in VALUE_DIRECTIONS):
            scores = {k: r[k]["score"] for k in VALUE_DIRECTIONS}
            r["value"] = aggregate_value_score(scores, meta["weights"]["content"])
            r["value_pass"] = (
                r["value"] >= OPEN_SCORE_FLOORS["value"]
                and max(scores.values()) >= VALUE_DIRECTION_FLOOR
            )
        score = r.get("relevance", {}).get("score")
        if score is not None:
            r["film_pass"] = score >= OPEN_SCORE_FLOORS["relevance"] and bool(
                r["evidence"]
            )
            if "value_pass" in r:
                r["pass"] = r["film_pass"] and r["value_pass"]
    report(out, results, groups)


if __name__ == "__main__":
    main()
