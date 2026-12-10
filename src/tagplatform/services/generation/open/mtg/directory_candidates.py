"""按目标目录生成候选，保留逐场出处，并在过滤后选出聚类代表。"""
from __future__ import annotations

import logging
import time
from collections import defaultdict
from dataclasses import replace

import numpy as np

from tagplatform.capabilities.llm.timing import detailed_audit_enabled, timed_complete
from tagplatform.capabilities.llm.usage import accumulate_usage
from tagplatform.services.generation.open.mtg.merge import MergedCandidate
from tagplatform.services.generation.open.mtg.parse import parse_generation_items
from tagplatform.services.generation.open.mtg.prompts import (
    add_film_reference_tags, build_generation_messages, build_scene_batch_messages,
    build_scene_generation_messages,
    target_generation_batch, target_generation_directory,
)
from tagplatform.services.tags.library import SCOPE_CONTENT

logger = logging.getLogger(__name__)

SCENE_REQUEST_LIMIT = 3
FILM_REQUEST_LIMIT = 5


def request_generation_items(client, messages, *, run_id, suffix, usage,
                             grouped: bool = False) -> list[dict] | None:
    response = timed_complete(client, messages, f"{run_id}:{suffix}")
    accumulate_usage(usage, response.usage)
    if not response.ok:
        raise RuntimeError(f"LLM 调用失败（{suffix}）: {response.raw.get('error')}")
    try:
        return parse_generation_items(response.content, max_items=None, exact_names=True,
                                      deduplicate=not grouped)
    except ValueError as exc:
        logger.warning("生成输出解析失败（%s）：%s", suffix, exc)
        return None


def _run_audit(scope, stage, requests, items, usage_before, usage) -> dict:
    return {
        "run": stage, "scope": scope, "items": len(items),
        "tags": [item["tag"] for item in items], "requests": requests,
        **{key: value - usage_before[key] for key, value in usage.items()},
    }


def _candidate(item: dict, *, scope: str, index: int) -> MergedCandidate:
    return MergedCandidate(
        tag=item["tag"], dimension=item["dimension"], scenes=tuple(item["scenes"]),
        runs=1, aliases=(item["tag"],), reason=item["reason"], desc=item["desc"],
        scope=scope, dir_raw=item["dir"], candidate_id=f"{scope}-{index:06d}",
    )


def _batches(items, size: int):
    return (items[start:start + size] for start in range(0, len(items), size))


def _scene_batch_items(items, *, scene_ids, dir_ids, grouped):
    slots = defaultdict(dict)
    invalid = 0
    for item in items or []:
        evidence = item["scenes"] if grouped else scene_ids
        dir_id = item["dir"] if grouped else dir_ids[0]
        if len(evidence) != 1 or evidence[0] not in scene_ids or dir_id not in dir_ids:
            invalid += 1
            continue
        scene_id = evidence[0]
        slot = slots[scene_id, dir_id]
        if len(slot) < SCENE_REQUEST_LIMIT:
            slot.setdefault(item["tag"], {**item, "dir": dir_id, "scenes": [scene_id]})
    return slots, invalid


def _generate_scene_candidates(client, contents, frames, modalities, *,
                               directories, run_id, usage, scene_batch_size, directory_batch_size):
    scenes = contents.content.scenes
    per_scene: dict[str, list[dict]] = {scene.scene_id: [] for scene in scenes}
    requests = []
    before = usage.copy()
    started = time.monotonic()
    directory_batches = list(_batches(directories, directory_batch_size))
    for scene_number, scene_batch in enumerate(_batches(scenes, scene_batch_size), 1):
        scene_ids = [scene.scene_id for scene in scene_batch]
        if len(scene_batch) == 1:
            base = build_scene_generation_messages(
                scene_batch[0], frames.get(scene_ids[0], ()), content=contents,
                max_tags=SCENE_REQUEST_LIMIT, modalities=modalities)
        else:
            base = build_scene_batch_messages(
                scene_batch, frames, content=contents,
                max_tags=SCENE_REQUEST_LIMIT, modalities=modalities)
        for index, dir_batch in enumerate(directory_batches, 1):
            dir_ids = [directory["dir_id"] for directory in dir_batch]
            grouped = len(scene_batch) > 1 or len(dir_batch) > 1
            messages = (target_generation_batch(base, dir_batch, scope="scene", max_tags=SCENE_REQUEST_LIMIT)
                        if grouped else target_generation_directory(
                            base, dir_batch[0], scope="scene", max_tags=SCENE_REQUEST_LIMIT))
            items = request_generation_items(
                client, messages, run_id=run_id, suffix=f"scene-{scene_number:03d}-dir-{index:03d}",
                usage=usage, grouped=grouped)
            slots, invalid = _scene_batch_items(items, scene_ids=scene_ids, dir_ids=dir_ids,
                                                grouped=grouped)
            for scene_id in scene_ids:
                for dir_id in dir_ids:
                    per_scene[scene_id].extend(slots.get((scene_id, dir_id), {}).values())
            requests.append({
                "scene_ids": scene_ids, "dir_ids": dir_ids, "parsed": items is not None,
                "items": sum(len(items) for items in slots.values()),
                "covered_slots": len(slots), "invalid_routes": invalid,
                **({"scene_id": scene_ids[0], "dir_id": dir_ids[0]} if not grouped else {}),
            })
            if detailed_audit_enabled():
                requests[-1].update(parsed_tags=items, routed_tags=[
                    item for slot in slots.values() for item in slot.values()
                ])

    scene_items = [item for items in per_scene.values() for item in items]
    audit = _run_audit("scene", 0, requests, scene_items, before, usage)
    audit["elapsed_s"] = round(time.monotonic() - started, 3)
    audit["scenes"] = {scene_id: [item["tag"] for item in items] for scene_id, items in per_scene.items()}
    return per_scene, audit


def _generate_film_candidates(client, contents, frames, modalities, *, per_scene,
                              directories, run_id, usage, directory_batch_size, film_reference_tags):
    before = usage.copy()
    started = time.monotonic()
    requests = []
    film_items = []
    base = build_generation_messages(
        contents, frames, max_tags=FILM_REQUEST_LIMIT, scene_tags=per_scene,
        modalities=modalities)
    for index, dir_batch in enumerate(_batches(directories, directory_batch_size), 1):
        dir_ids = [directory["dir_id"] for directory in dir_batch]
        grouped = len(dir_batch) > 1
        messages = (target_generation_batch(base, dir_batch, scope="film", max_tags=FILM_REQUEST_LIMIT)
                    if grouped else target_generation_directory(
                        base, dir_batch[0], scope="film", max_tags=FILM_REQUEST_LIMIT))
        reference_tags = {dir_id: film_reference_tags[dir_id]
                          for dir_id in dir_ids if film_reference_tags.get(dir_id)}
        messages = add_film_reference_tags(messages, dir_batch, reference_tags)
        items = request_generation_items(
            client, messages, run_id=run_id, suffix=f"film-dir-{index:03d}", usage=usage,
            grouped=grouped)
        by_dir: dict[str, dict] = {dir_id: {} for dir_id in dir_ids}
        invalid = 0
        for item in items or []:
            if item["scope"] not in (None, "film"):
                continue
            dir_id = item["dir"] if grouped else dir_ids[0]
            evidence = list(dict.fromkeys(s for s in item["scenes"] if s in per_scene))
            if dir_id not in by_dir or (grouped and len(evidence) != len(set(item["scenes"]))):
                invalid += 1
                continue
            if len(evidence) >= 2 and len(by_dir[dir_id]) < FILM_REQUEST_LIMIT:
                by_dir[dir_id].setdefault(item["tag"], {**item, "dir": dir_id, "scenes": evidence})
        accepted = [item for slot in by_dir.values() for item in slot.values()]
        requests.append({
            "dir_ids": dir_ids, "parsed": items is not None, "items": len(accepted),
            "covered_slots": sum(bool(slot) for slot in by_dir.values()), "invalid_routes": invalid,
            **({"dir_id": dir_ids[0]} if not grouped else {}),
        })
        if reference_tags:
            requests[-1]["reference_tags"] = reference_tags
        if detailed_audit_enabled():
            requests[-1].update(parsed_tags=items, routed_tags=accepted)
        film_items.extend(accepted)
    audit = _run_audit("film", 1, requests, film_items, before, usage)
    audit["elapsed_s"] = round(time.monotonic() - started, 3)
    return film_items, audit


def generate_directory_candidates(scene_client, film_client, contents, frames, modalities, *,
                                  directories, run_id, usage, scene_batch_size=1,
                                  directory_batch_size=1,
                                  film_reference_tags: dict[str, tuple[str, ...]] | None = None,
                                  ) -> tuple[list[dict], list[MergedCandidate]]:
    """一阶段按目录和原文去重，二阶段保留每次出现时的证据线索。"""
    per_scene, scene_audit = _generate_scene_candidates(
        scene_client, contents, frames, modalities, directories=directories, run_id=run_id,
        usage=usage, scene_batch_size=scene_batch_size, directory_batch_size=directory_batch_size)
    deduplicated: dict[tuple[str, str], MergedCandidate] = {}
    for scene_id, items in per_scene.items():
        for item in items:
            key = (item["dir"], item["tag"])
            previous = deduplicated.get(key)
            if previous is None:
                deduplicated[key] = _candidate(item, scope="scene", index=len(deduplicated) + 1)
                continue
            reason = item["reason"]
            if reason and reason != previous.reason:
                reason = "\n".join(filter(None, (previous.reason, f"{scene_id}：{reason}")))
            else:
                reason = previous.reason
            deduplicated[key] = replace(previous, scenes=(*previous.scenes, scene_id),
                                        reason=reason, desc=previous.desc or item["desc"])
    scene_audit["after_exact_dedup"] = len(deduplicated)
    runs = [scene_audit]

    film_items = []
    film_dirs = [entry for entry in directories if entry["scope"] == SCOPE_CONTENT]
    if len(per_scene) >= 2 and film_dirs:
        film_items, film_audit = _generate_film_candidates(
            film_client, contents, frames, modalities, per_scene=per_scene, directories=film_dirs,
            run_id=run_id, usage=usage, directory_batch_size=directory_batch_size,
            film_reference_tags=film_reference_tags or {})
        runs.append(film_audit)

    if not any(request["parsed"] for run in runs for request in run["requests"]):
        raise RuntimeError("各轮生成均无法解析为 JSON")
    return runs, [*deduplicated.values(), *(
        _candidate(item, scope="film", index=i) for i, item in enumerate(film_items, 1)
    )]


def cluster_scene_candidates(accepted: list, embedder, *, scene_count: int,
                             directory_count: int) -> tuple[list, dict, dict[str, np.ndarray]]:
    """只聚类通过过滤的逐场候选，每簇选择距离中心最近的原始候选。"""
    scene_rows = [row for row in accepted if row[0].scope == "scene"]
    target = min(len(scene_rows), max(1, scene_count * directory_count // 3))
    audit = {"target": target, "input": len(scene_rows), "clusters": []}
    if not scene_rows:
        return accepted, audit, {}

    from sklearn.cluster import KMeans

    names = list(dict.fromkeys(row[0].tag for row in scene_rows))
    by_name = dict(zip(names, embedder.embed(names, role="query"), strict=True))
    vectors = np.asarray([by_name[row[0].tag] for row in scene_rows], dtype=np.float32)
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    vectors /= np.where(norms > 0.0, norms, 1.0)
    n_clusters = min(target, len(np.unique(vectors, axis=0)))
    model = KMeans(n_clusters=n_clusters, random_state=0, n_init=10).fit(vectors)

    representatives = set()
    for cluster in range(n_clusters):
        members = np.flatnonzero(model.labels_ == cluster)
        if not len(members):
            continue
        offsets = vectors[members] - model.cluster_centers_[cluster]
        representative = members[int(np.argmin(np.sum(offsets * offsets, axis=1)))]
        candidate_id = scene_rows[int(representative)][0].candidate_id
        representatives.add(candidate_id)
        audit["clusters"].append({
            "representative": candidate_id,
            "members": [scene_rows[int(i)][0].candidate_id for i in members],
        })
    kept = [row for row in accepted if row[0].scope != "scene"
            or row[0].candidate_id in representatives]
    return kept, audit, by_name
