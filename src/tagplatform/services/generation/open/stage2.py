"""跨场景候选必须有至少两个有效场景。"""

from collections import defaultdict
from dataclasses import asdict
from time import perf_counter

from tagplatform.capabilities.prompts.open_generation import STAGE2_GENERATION_PROMPT

from .calls import GenerationPass
from .render import stage2_context
from .types import OpenCandidate

FILM_REQUEST_LIMIT = 5


def run_stage2(spec, client, dirs, batch, modalities, frames, first, audit):
    start = perf_counter()
    scenes = spec.content.content.scenes
    audit.update(items=0, film_references=[asdict(r) for r in spec.film_references])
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

    def context(targets):
        return stage2_context(targets, first, spec.film_references)

    for cid, d, row in task.proposals(scenes, "全片场景材料", context):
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
    result = [c for group in slots.values() for c in group.values()]
    audit.update(items=len(result), elapsed_s=perf_counter() - start)
    return result
