"""逐场路由，以目录和名称合并，保留所有生成线索。"""
from collections import Counter, defaultdict
from dataclasses import replace
from time import perf_counter

from tagplatform.capabilities.prompts.open_generation import STAGE1_GENERATION_PROMPT
from .calls import batched, generate
from .parse import resolve_dir_path
from .render import prefix, generation_messages, render_directories
from .types import OpenCandidate

SCENE_REQUEST_LIMIT = 3


def run_stage1(spec, client, dirs, batch, modalities, frames, audit):
    start = perf_counter()
    groups = defaultdict(list)
    system = STAGE1_GENERATION_PROMPT.replace("{max_tags}", str(SCENE_REQUEST_LIMIT))
    audit.update(raw_items=0, requests=[], invalid_routes=[], merges=[])
    for scenes in batched(spec.content.content.scenes, batch.scenes):
        parts = prefix(spec.content, scenes, modalities, frames, "场景材料")
        allowed = {s.scene_id for s in scenes}
        for targets in batched(dirs, batch.directories):
            messages = generation_messages(system, parts, render_directories(targets))
            counts = Counter()
            for row in generate(spec, client, "stage1", messages, audit, targets, scenes):
                audit["raw_items"] += 1
                cid = f"s1-{audit['raw_items']}"
                d = resolve_dir_path(row["dir"], targets)
                ids = row["scenes"]
                if not d or len(ids) != 1 or ids[0] not in allowed:
                    audit["invalid_routes"].append(dict(row, candidate_id=cid))
                    continue
                slot = (ids[0], d.dir_id)
                counts[slot] += 1
                if counts[slot] > SCENE_REQUEST_LIMIT:
                    audit.setdefault("truncated", []).append(cid)
                    continue
                groups[d.dir_id, row["tag"]].append(OpenCandidate(
                    cid, row["tag"], row["desc"], d.dir_id, d.dir_path, d.description,
                    ids, row["reason"], "stage1", "scene"))
    merged = []
    for members in groups.values():
        first = members[0]
        if len(members) > 1:
            audit["merges"].append(dict(kept=first.candidate_id, members=[c.candidate_id for c in members]))
        merged.append(replace(first, scenes=tuple(dict.fromkeys(c.scenes[0] for c in members)),
                              desc=next((c.desc for c in members if c.desc), ""),
                              reason="；".join(f"{c.scenes[0]}：{c.reason}" for c in members if c.reason)))
    audit.update(merged_items=len(merged), elapsed_s=perf_counter()-start)
    return merged
