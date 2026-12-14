"""限定本批目录的全片综合。"""
from collections import Counter
from dataclasses import asdict
from time import perf_counter

from tagplatform.capabilities.prompts.open_generation import STAGE2_GENERATION_PROMPT
from .calls import batched, generate
from .parse import resolve_dir_path
from .render import (prefix, generation_messages, render_directories, render_stage1_candidates_for_batch,
                     render_film_references_for_batch)
from .types import OpenCandidate

FILM_REQUEST_LIMIT = 5


def run_stage2(spec, client, dirs, batch, modalities, frames, first, audit):
    start = perf_counter()
    scenes = spec.content.content.scenes
    audit.update(items=0, requests=[], invalid_routes=[], film_references=[asdict(r) for r in spec.film_references])
    if len(scenes) < 2 or not dirs:
        return []
    parts = prefix(spec.content, scenes, modalities, frames, "全片场景材料")
    allowed = {s.scene_id for s in scenes}
    system = STAGE2_GENERATION_PROMPT.replace("{max_tags}", str(FILM_REQUEST_LIMIT))
    result = {}
    counts = Counter()
    seq = 0
    for targets in batched(dirs, batch.directories):
        messages = generation_messages(system, parts, render_directories(targets),
                                       render_stage1_candidates_for_batch(first, targets),
                                       render_film_references_for_batch(spec.film_references, targets))
        for row in generate(spec, client, "stage2", messages, audit, targets, scenes):
            seq += 1
            cid = f"s2-{seq}"
            d = resolve_dir_path(row["dir"], targets)
            ids = tuple(s for s in row["scenes"] if s in allowed)
            if not d or len(ids) < 2:
                audit["invalid_routes"].append(dict(row, candidate_id=cid))
                continue
            key = (d.dir_id, row["tag"])
            if key in result:
                audit.setdefault("merges", []).append(dict(kept=result[key].candidate_id,
                                                            members=[result[key].candidate_id, cid]))
                continue
            if counts[d.dir_id] >= FILM_REQUEST_LIMIT:
                audit.setdefault("truncated", []).append(cid)
                continue
            counts[d.dir_id] += 1
            result[key] = OpenCandidate(cid, row["tag"], row["desc"], d.dir_id, d.dir_path,
                                        d.description, ids, row["reason"], "stage2")
    audit.update(items=len(result), elapsed_s=perf_counter()-start)
    return list(result.values())
