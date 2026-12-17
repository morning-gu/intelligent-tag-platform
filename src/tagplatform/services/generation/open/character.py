"""角色级独立生成：按角色批与目录批笛卡尔切分，校验角色名与至少两个本批有效场景。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from time import perf_counter

from tagplatform.capabilities.llm.scheduling import join, run_sync
from tagplatform.capabilities.prompts.open_generation import CHARACTER_GENERATION_PROMPT
from tagplatform.services.content.rendering import FilmMaterial
from tagplatform.services.tags.open_scoring import (
    MIN_CHARACTER_EVIDENCE_SCENES,
    Target,
    extract_scene_ids,
)

from .calls import GenerationPass, batches
from .keyframes import film_frame_parts
from .types import OpenCandidate

CHARACTER_REQUEST_LIMIT = 5


def _order(cid: str) -> tuple[int, ...]:
    return tuple(map(int, cid.split("-")[1:]))


def run_character_generation(spec, client, dirs, batch, modalities, frames, audit, material=None):
    return run_sync(
        generate_characters(spec, client, dirs, batch, modalities, frames, audit, material=material)
    )


async def generate_characters(
    spec, client, dirs, batch, modalities, frames, audit, material=None
):
    start = perf_counter()
    if material is None:
        frame_parts = film_frame_parts(spec.content, frames) if "video" in modalities else ()
        material = FilmMaterial.build(spec.content, modalities, frame_parts)
    index = material.characters
    assert index is not None
    audit.update(
        total_characters=index.total_count,
        eligible_characters=len(index.eligible),
        usable_characters=len(index.usable),
        sent_characters=0,
        sent_character_ids=[],
        skip_reasons=dict(index.skip_reasons),
        skipped_characters=[asdict(s) for s in index.skipped],
        skipped_batches=[],
    )
    if not dirs or not index.usable:
        audit.update(items=0, elapsed_s=perf_counter() - start)
        return []

    task = GenerationPass(
        "character",
        CHARACTER_GENERATION_PROMPT.replace("{max_tags}", str(CHARACTER_REQUEST_LIMIT)),
        spec,
        client,
        dirs,
        batch,
        modalities,
        frames,
        audit,
    )
    char_batches = list(batches(index.usable, batch.characters))
    dir_groups = list(batches(dirs, batch.directories))

    scheduled = []
    sent_ids: set[str] = set()
    batch_no = 0
    for char_chunk in char_batches:
        char_mat = material.for_characters([c.character_id for c in char_chunk])
        char_mapping = [
            dict(character_id=c.character_id, name=c.name)
            for c in char_mat.characters
        ]
        if len(char_mat.material.known_ids) < MIN_CHARACTER_EVIDENCE_SCENES:
            audit["skipped_batches"].append(
                dict(
                    characters=char_mapping,
                    scenes=list(char_mat.scene_ids),
                    reason=f"本批有效场景不足 {MIN_CHARACTER_EVIDENCE_SCENES} 个",
                )
            )
            continue
        sent_ids.update(c.character_id for c in char_mat.characters)
        parts = (
            *(
                (dict(type="text", text=char_mat.material.text),)
                if char_mat.material.text
                else ()
            ),
            *char_mat.material.parts,
        )
        for target_dirs in dir_groups:
            batch_no += 1
            scheduled.append(
                (
                    batch_no,
                    char_mat,
                    task.proposals(
                        batch_no,
                        (),
                        target_dirs,
                        "",
                        material_parts=parts,
                        scene_ids=char_mat.scene_ids,
                        extra_record={"characters": char_mapping},
                    ),
                )
            )

    responses = await join(*(coro for _, _, coro in scheduled)) if scheduled else []
    slots: dict[tuple[str, str], dict[str, OpenCandidate]] = defaultdict(dict)
    for (_, char_mat, _), proposals in zip(scheduled, responses, strict=True):
        valid_batch_scenes = char_mat.material.known_ids
        for cid, d, row in proposals:
            if row.character:
                character_id = char_mat.id_by_name.get(row.character)
            elif len(char_mat.characters) == 1:
                character_id = char_mat.characters[0].character_id
            else:
                character_id = None
            if character_id is None:
                task.invalid(cid, row, "角色名缺失或不在本批")
                continue
            valid_scenes = extract_scene_ids(valid_batch_scenes, row.reason)
            if len(valid_scenes) < MIN_CHARACTER_EVIDENCE_SCENES:
                task.invalid(
                    cid, row, f"角色候选缺少至少 {MIN_CHARACTER_EVIDENCE_SCENES} 个本批有效场景"
                )
                continue
            group = slots[(character_id, d.dir_id)]
            if row.tag in group:
                kept = group[row.tag].candidate_id
                audit.setdefault("merges", []).append(
                    dict(kept=kept, members=[kept, cid], character_id=character_id)
                )
            elif len(group) >= CHARACTER_REQUEST_LIMIT:
                audit.setdefault("truncated", []).append(cid)
            else:
                group[row.tag] = OpenCandidate(
                    cid,
                    row.tag,
                    row.desc,
                    d.dir_id,
                    d.dir_path,
                    d.description,
                    valid_scenes,
                    row.reason,
                    "character",
                    "character",
                    Target("character", character_id),
                )

    result = sorted(
        (c for group in slots.values() for c in group.values()),
        key=lambda c: _order(c.candidate_id),
    )
    if "requests" in audit:
        audit["requests"].sort(key=lambda r: r["batch"])
    ordered_sent = [c.character_id for c in index.usable if c.character_id in sent_ids]
    audit.update(
        sent_characters=len(ordered_sent),
        sent_character_ids=ordered_sent,
        items=len(result),
        elapsed_s=perf_counter() - start,
    )
    return result
