"""每个场景与目录独立限额；全片级目录按目录内原名汇总，场景级目录保留原始场景。"""

import asyncio
from collections import defaultdict
from dataclasses import replace
from time import perf_counter

from tagplatform.capabilities.llm.scheduling import join, run_sync
from tagplatform.capabilities.prompts.open_generation import STAGE1_GENERATION_PROMPT
from tagplatform.services.tags.open_scoring import Target

from .calls import GenerationPass, batches
from .types import OpenCandidate

SCENE_REQUEST_LIMIT = 3


def run_stage1(spec, client, dirs, batch, modalities, frames, audit):
    content_first, scene_first, _ = run_sync(
        generate_first(spec, client, dirs, batch, modalities, frames, audit)
    )
    return sorted(content_first + scene_first, key=lambda c: _order(c.candidate_id))


def _order(cid):
    return tuple(map(int, cid.split("-")[1:]))


async def generate_first(spec, client, dirs, batch, modalities, frames, audit, on_group=None):
    start = perf_counter()
    task = GenerationPass(
        "stage1",
        STAGE1_GENERATION_PROMPT.replace("{max_tags}", str(SCENE_REQUEST_LIMIT)),
        spec,
        client,
        dirs,
        batch,
        modalities,
        frames,
        audit,
    )
    groups = list(batches(dirs, batch.directories))
    scenes = list(batches(spec.content.content.scenes, batch.scenes))
    # 按场景优先编号，目录组只等待同一列的场景批次。
    columns = [[] for _ in groups]
    for i, chunk in enumerate(scenes):
        for j, targets in enumerate(groups):
            number = i * len(groups) + j + 1
            columns[j].append(asyncio.create_task(
                task.proposals(number, chunk, targets, audio=True)
            ))

    failed = False

    async def merge_column(j, column):
        nonlocal failed
        try:
            proposals = await join(*column)
        except BaseException:
            failed = True
            raise
        content_first, scene_first, merges, samples = _merge(task, zip(scenes, proposals, strict=True))
        if on_group and not failed:
            content_targets = [d for d in groups[j] if d.scope == "content"]
            if content_targets:
                on_group(j, content_targets, content_first)
        return content_first, scene_first, merges, samples

    columns = await join(*(merge_column(j, col) for j, col in enumerate(columns)))

    content_result = sorted(
        (c for rows, _, _, _ in columns for c in rows), key=lambda c: _order(c.candidate_id)
    )
    scene_result = sorted(
        (c for _, rows, _, _ in columns for c in rows), key=lambda c: _order(c.candidate_id)
    )
    audit.update(
        raw_items=sum(r["items"] for r in audit.get("requests", [])),
        merged_items=len(content_result) + len(scene_result),
        merges=sorted((m for _, _, ms, _ in columns for m in ms), key=lambda m: _order(m["kept"])),
        elapsed_s=perf_counter() - start,
    )
    return content_result, scene_result, [cid for _, _, _, samples in columns for cid in samples]


def _merge(task, chunks):
    audit = task.audit
    unique = {}
    scene_candidates = []
    members = defaultdict(list)
    samples = []
    slots = defaultdict(set)
    for scenes, proposals in chunks:
        valid = {s.scene_id for s in scenes}
        for cid, d, row in proposals:
            if len(row.scenes) != 1 or row.scenes[0] not in valid:
                task.invalid(cid, row, "须引用本批单个场景")
                continue
            (sid,) = row.scenes
            slot = slots[sid, d.dir_id]
            if row.tag in slot or len(slot) >= SCENE_REQUEST_LIMIT:
                audit.setdefault("truncated", []).append(cid)
                continue
            slot.add(row.tag)
            reason = f"{sid}：{row.reason}" if row.reason else ""
            if d.scope == "scene":
                scene_candidates.append(
                    OpenCandidate(
                        cid,
                        row.tag,
                        row.desc,
                        d.dir_id,
                        d.dir_path,
                        d.description,
                        (sid,),
                        reason,
                        "stage1",
                        "scene",
                        Target("scene", sid),
                    )
                )
                continue
            key = (d.dir_id, row.tag)
            members[key].append(cid)
            # 每条有效逐场记录直接贡献一个样本，只引用同目录同名候选的首个 ID。
            samples.append(members[key][0])
            if prev := unique.get(key):
                unique[key] = replace(
                    prev,
                    desc=prev.desc or row.desc,
                    scenes=(*prev.scenes, sid),
                    reason="；".join(filter(None, [prev.reason, reason])),
                )
            else:
                unique[key] = OpenCandidate(
                    cid,
                    row.tag,
                    row.desc,
                    d.dir_id,
                    d.dir_path,
                    d.description,
                    (sid,),
                    reason,
                    "stage1",
                    "content",
                    Target("content", task.spec.asset_id),
                )
    merges = [dict(kept=ids[0], members=ids) for ids in members.values() if len(ids) > 1]
    return list(unique.values()), scene_candidates, merges, samples
