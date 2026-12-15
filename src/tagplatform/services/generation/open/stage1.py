"""每个场景与目录独立限额，再按目录内原名汇总。"""

from collections import defaultdict
from dataclasses import replace
from time import perf_counter

from tagplatform.capabilities.prompts.open_generation import STAGE1_GENERATION_PROMPT

from .calls import GenerationPass, batches
from .types import OpenCandidate

SCENE_REQUEST_LIMIT = 3


def run_stage1(spec, client, dirs, batch, modalities, frames, audit):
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
    unique = {}
    members = defaultdict(list)
    slots = defaultdict(set)
    for scenes in batches(spec.content.content.scenes, batch.scenes):
        valid = {s.scene_id for s in scenes}
        for cid, d, row in task.proposals(scenes, "场景材料"):
            if len(row.scenes) != 1 or row.scenes[0] not in valid:
                task.invalid(cid, row, "须引用本批单个场景")
                continue
            (sid,) = row.scenes
            slot = slots[sid, d.dir_id]
            if row.tag in slot or len(slot) >= SCENE_REQUEST_LIMIT:
                audit.setdefault("truncated", []).append(cid)
                continue
            slot.add(row.tag)
            key = (d.dir_id, row.tag)
            reason = f"{sid}：{row.reason}" if row.reason else ""
            members[key].append(cid)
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
                    "scene",
                )
    audit.update(
        raw_items=sum(r["items"] for r in audit.get("requests", [])),
        merged_items=len(unique),
        merges=[dict(kept=ids[0], members=ids) for ids in members.values() if len(ids) > 1],
        elapsed_s=perf_counter() - start,
    )
    return list(unique.values())
