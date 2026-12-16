"""跨场景候选必须有至少两个有效场景。"""

from collections import defaultdict
from dataclasses import asdict
from time import perf_counter

from tagplatform.capabilities.prompts.open_generation import STAGE2_GENERATION_PROMPT

from tagplatform.capabilities.llm.scheduling import join, run_sync

from .calls import GenerationPass, batches
from .render import stage2_context
from .types import OpenCandidate

FILM_REQUEST_LIMIT = 5


def run_stage2(spec, client, dirs, batch, modalities, frames, first, audit):
    content_dirs = [d for d in dirs if d.scope == "content"]
    content_first = [c for c in first if c.target_scene_id is None]

    async def generate():
        start = perf_counter()
        groups = await join(*(
            generate_group(spec, client, targets, batch, modalities, frames, content_first, audit, j)
            for j, targets in enumerate(batches(content_dirs, batch.directories))
        ))
        return combine(groups, audit, spec, start)

    return run_sync(generate())


async def generate_group(spec, client, dirs, batch, modalities, frames, first, audit, j):
    scenes = spec.content.content.scenes
    dirs = [d for d in dirs if d.scope == "content"]
    first = [c for c in first if c.target_scene_id is None]
    if len(scenes) < 2 or not dirs:
        return []
    task = GenerationPass(
        "stage2",
        STAGE2_GENERATION_PROMPT.replace("{max_tags}", str(FILM_REQUEST_LIMIT)),
        spec,
        client,
        dirs,
        batch,
        modalities,
        frames,
        audit,
    )
    valid = {s.scene_id for s in scenes}
    slots = defaultdict(dict)

    context = stage2_context(dirs, first, spec.film_references)
    for cid, d, row in await task.proposals(j + 1, scenes, dirs, "全片场景材料", context):
        ids = tuple(filter(valid.__contains__, row.scenes))
        if len(ids) < 2:
            task.invalid(cid, row, "全片候选缺少两个不同场景")
            continue
        group = slots[d.dir_id]
        if row.tag in group:
            kept = group[row.tag].candidate_id
            audit.setdefault("merges", []).append(dict(kept=kept, members=[kept, cid]))
        elif len(group) >= FILM_REQUEST_LIMIT:
            audit.setdefault("truncated", []).append(cid)
        else:
            group[row.tag] = OpenCandidate(
                cid,
                row.tag,
                row.desc,
                d.dir_id,
                d.dir_path,
                d.description,
                ids,
                row.reason,
                "stage2",
                "content",
            )
    return [c for group in slots.values() for c in group.values()]


def combine(groups, audit, spec, start):
    result = [c for group in groups for c in group]
    audit.update(film_references=[asdict(r) for r in spec.film_references])
    if "requests" in audit:
        audit["requests"].sort(key=lambda r: r["batch"])
    audit.update(items=len(result), elapsed_s=perf_counter() - start)
    return result
