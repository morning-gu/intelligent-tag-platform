"""通用库匹配。按候选所属目录匹配已有标签，不区分全片级与场景级。"""

import asyncio
from collections import Counter, defaultdict
from dataclasses import asdict, replace

import numpy as np

from tagplatform.capabilities.llm.response_json import payload
from tagplatform.capabilities.llm.scheduling import join, run_sync
from tagplatform.capabilities.prompts.open_generation import (
    LIBRARY_VERIFY_PROMPT,
    LIBRARY_VERIFY_RETRY_HINT,
)
from tagplatform.services.content.rendering import messages
from tagplatform.services.tags.library import library_index, tag_embedding_text
from tagplatform.services.tags.open_scoring import batch_by_unique_tag, normalize_key

from .calls import request_text
from .clustering import embed_missing
from .types import AlignmentResult


async def _verify(spec, client, batch, matches, audit, number):
    pending = {normalize_key(c.tag): c for c in batch}
    answers = {}
    for attempt in range(2):
        lines = ["## 待复核标签对"]
        for c in pending.values():
            match = matches[c.candidate_id]
            existing = spec.library.tag(match.tag_id)
            lines.extend(
                [
                    f"- 候选标签：{c.tag}",
                    f"  - 已有标签：{match.name}",
                    f"  - 候选释义：{c.desc or '未提供'}",
                    f"  - 已有释义：{existing.description if existing and existing.description else '未提供'}",
                    f"  - 目录路径：{c.dir_path}",
                    f"  - 目录定义：{c.dir_description or '未提供'}",
                ]
            )
        if attempt:
            lines.append(LIBRARY_VERIFY_RETRY_HINT)
        request = messages(LIBRARY_VERIFY_PROMPT, "\n".join(lines))
        record = {"batch": number, "attempt": attempt, "ids": [c.candidate_id for c in pending.values()]}
        audit.setdefault("calls", []).append(record)
        try:
            raw = await request_text(spec, client, "verify", request, audit, batch=number, attempt=attempt)
            record["raw"] = raw
            rows = payload(raw)["results"]
            if not isinstance(rows, list):
                raise ValueError("缺少复核列表")
        except (ValueError, KeyError, TypeError, RuntimeError) as exc:
            record["error"] = str(exc)
            continue
        for row in rows:
            if (
                not isinstance(row, dict)
                or type(row.get("same")) is not bool
                or not isinstance(row.get("candidate"), str)
            ):
                continue
            c = pending.pop(normalize_key(row["candidate"]), None)
            if c:
                answers[c.candidate_id] = row["same"]
        if not pending:
            break
    return answers


def align(*args, **kwargs):
    return run_sync(align_async(*args, **kwargs))


def _match(spec, settings, rows, embedder, cache, audit):
    index = []
    if rows and spec.library and settings.open_library_enabled:
        index = list(library_index(spec.library, embedder, spec.policy.dir_ids))
    audit.update(
        enabled=settings.open_library_enabled,
        size=len(index),
        align=[],
        replacements=[],
        verify_trace={},
        verify_usage={},
        truncated=[],
        bands={},
    )
    if not index:
        return {c.candidate_id: AlignmentResult("new", 0) for c in rows}, []
    by_dir_tags = defaultdict(list)
    for t in index:
        by_dir_tags[t.dir_id].append(t)
    by_dir = {}
    for dir_id, tags in by_dir_tags.items():
        matrix = np.stack([t.vector for t in tags])
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        matrix = matrix / np.where(norms > 0, norms, 1)
        by_dir[dir_id] = (tags, matrix, [normalize_key(t.name) for t in tags])
    # 保留短词检索，同时用与库向量相同的名称和释义格式补召回同义表达。
    queries = {
        c.candidate_id: (c.tag, tag_embedding_text(c.tag, c.desc)) if c.desc else (c.tag,)
        for c in rows if c.dir_id in by_dir
    }
    embed_missing((q for pair in queries.values() for q in pair), cache, embedder)
    matches = {}
    suspects = []
    for c in rows:
        bucket = by_dir.get(c.dir_id)
        if not bucket:
            matches[c.candidate_id] = AlignmentResult("new", 0)
            continue
        dir_tags, matrix, keys = bucket
        key = normalize_key(c.tag)
        scores = np.maximum.reduce([matrix @ cache[q] for q in queries[c.candidate_id]])

        def priority(i):
            k = keys[i]
            overlap = len(set(k) & set(key)) / max(1, len(set(k) | set(key)))
            suspect = (
                (len(k) >= 2 and k in key)
                or (len(key) >= 2 and key in k)
                or overlap >= settings.open_library_name_overlap
                or scores[i] >= settings.open_library_suspect_cosine
            )
            return (2 if k == key else int(suspect), float(scores[i]))

        idx = max(range(len(dir_tags)), key=priority)
        band, similarity = priority(idx)
        t = dir_tags[idx]
        matches[c.candidate_id] = AlignmentResult(
            ("new", "suspect", "duplicate")[band], similarity, t.tag_id, t.name, t.dir_id,
            band == 2 and settings.open_library_replace_enabled,
        )
        if band == 1:
            suspects.append(c)
    return matches, suspects


async def align_async(spec, settings, client, rows, embedder, cache, audit):
    matches, suspects = await asyncio.to_thread(_match, spec, settings, rows, embedder, cache, audit)
    if not audit["size"]:
        return matches
    initial = {cid: match.band for cid, match in matches.items()}
    audit["initial_bands"] = dict(Counter(initial.values()))
    verified = {}
    if settings.open_library_verify_enabled and suspects:
        pair_groups = defaultdict(list)
        for c in suspects:
            # 释义不同的同名候选可能只有一条与库词等价，不能共享复核结论。
            pair_groups[(normalize_key(c.tag), c.desc, matches[c.candidate_id].tag_id)].append(c)
        reps = [group[0] for group in pair_groups.values()]
        by_rep = {group[0].candidate_id: group for group in pair_groups.values()}
        batches = batch_by_unique_tag(reps, lambda c: c.tag)
        answers = await join(*(
            _verify(spec, client, batch, matches, audit["verify_trace"], number)
            for number, batch in enumerate(batches, 1)
        ))
        for group in answers:
            for rep_cid, same in group.items():
                for member in by_rep[rep_cid]:
                    cid = member.candidate_id
                    verified[cid] = same
                    matches[cid] = replace(
                        matches[cid],
                        band="suspect" if same else "new",
                        replace=same and settings.open_library_replace_enabled,
                    )
    audit["verify_usage"] = audit["verify_trace"].get("usage", {})
    audit["bands"] = dict(Counter(m.band for m in matches.values()))
    for c in rows:
        m = matches[c.candidate_id]
        record = dict(
            candidate_id=c.candidate_id, candidate=c.tag, **asdict(m),
            initial_band=initial[c.candidate_id], verified_same=verified.get(c.candidate_id),
        )
        audit["align"].append(record)
        if m.replace:
            audit["replacements"].append(record)
    return matches
