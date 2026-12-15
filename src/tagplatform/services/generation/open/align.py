"""通用库匹配。目录范围由任务决定，只允许替换为全片标签。"""

import asyncio
from threading import Lock
from collections import Counter
from dataclasses import asdict, replace

import numpy as np

from tagplatform.capabilities.prompts.open_generation import (
    LIBRARY_VERIFY_PROMPT,
    LIBRARY_VERIFY_RETRY_HINT,
)
from tagplatform.services.content.rendering import messages
from tagplatform.services.tags.library import library_index
from tagplatform.services.tags.open_scoring import batch_by_unique_tag, normalize_key

from tagplatform.capabilities.llm.response_json import payload
from tagplatform.capabilities.llm.scheduling import join, run_sync

from .calls import request_text
from .clustering import embed_missing
from .types import AlignmentResult


_index_lock = Lock()


async def _verify(spec, client, batch, matches, audit, number):
    pending = {normalize_key(c.tag): c for c in batch}
    answers = {}
    for attempt in range(2):
        lines = ["## 待复核标签对"]
        for c in pending.values():
            match = matches[c.candidate_id]
            lines.extend(
                [
                    f"- 候选标签：{c.tag}",
                    f"  - 已有标签：{match.name}",
                    f"  - 相似度：{match.similarity:.4f}",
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
        with _index_lock:
            library = library_index(spec.library, embedder, spec.policy.dir_ids)
        index = [t for t in library if t.scope == "content"]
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
    embed_missing((c.tag for c in rows), cache, embedder)
    matrix = np.stack([t.vector for t in index])
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    matrix = matrix / np.where(norms > 0, norms, 1)
    keys = [normalize_key(t.name) for t in index]
    matches = {}
    suspects = []
    for c in rows:
        key = normalize_key(c.tag)
        scores = matrix @ cache[c.tag]

        def priority(i):
            k = keys[i]
            overlap = len(set(k) & set(key)) / max(1, len(set(k) | set(key)))
            suspect = (
                (len(k) >= 2 and k in key)
                or overlap >= settings.open_library_name_overlap
                or scores[i] >= settings.open_library_suspect_cosine
            )
            return (2 if k == key else int(suspect), float(scores[i]))

        idx = max(range(len(index)), key=priority)
        band, similarity = priority(idx)
        t = index[idx]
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
    if settings.open_library_verify_enabled:
        batches = batch_by_unique_tag(suspects, lambda c: c.tag)
        answers = await join(*(
            _verify(spec, client, batch, matches, audit["verify_trace"], number)
            for number, batch in enumerate(batches, 1)
        ))
        for group in answers:
            for cid, same in group.items():
                matches[cid] = replace(
                    matches[cid],
                    band="suspect" if same else "new",
                    replace=same and settings.open_library_replace_enabled,
                )
    audit["verify_usage"] = audit["verify_trace"].get("usage", {})
    audit["bands"] = dict(Counter(m.band for m in matches.values()))
    for c in rows:
        m = matches[c.candidate_id]
        record = dict(candidate_id=c.candidate_id, candidate=c.tag, **asdict(m))
        audit["align"].append(record)
        if m.replace:
            audit["replacements"].append(record)
    return matches
