"""先按规范名称归并，再对模型返回的交叉组取传递闭包；按 Target 分桶独立判重。"""

from collections import defaultdict
from dataclasses import asdict

from tagplatform.capabilities.llm.response_json import payload
from tagplatform.capabilities.llm.scheduling import join, run_sync
from tagplatform.capabilities.llm.usage import accumulate_usage
from tagplatform.capabilities.prompts.open_generation import SEMANTIC_DEDUP_PROMPT
from tagplatform.services.content.rendering import messages
from tagplatform.services.tags.open_scoring import normalize_key

from .calls import request_text


def deduplicate(*args, **kwargs):
    return run_sync(deduplicate_async(*args, **kwargs))


async def _deduplicate_group(spec, client, rows, verdicts, audit, dropped, *, batch=1):
    audit.update(input=len(rows), kept=len(rows), groups=[], status="skipped")

    def rank(row):
        v = verdicts[row.candidate_id]
        return 0.3 * v.relevance + 0.3 * v.semantics + 0.4 * v.value

    def reduce_groups(groups, reason):
        kept = []
        for group in groups:
            best = max(group, key=rank)
            kept.append(best)
            if len(group) == 1:
                continue
            audit["groups"].append(
                dict(kept=best.candidate_id, members=[r.candidate_id for r in group], why=reason)
            )
            for c in group:
                if c is best:
                    continue
                dropped.append(
                    dict(
                        candidate_id=c.candidate_id,
                        tag=c.tag,
                        source=c.source,
                        why=reason,
                        stage="semantic_dedup",
                        kept=best.candidate_id,
                        kept_tag=best.tag,
                    )
                )
        audit["kept"] = len(kept)
        return kept

    groups = defaultdict(list)
    for c in rows:
        groups[normalize_key(c.tag)].append(c)
    unique = reduce_groups(groups.values(), "同名预合并")
    if len(unique) < 2:
        return unique
    lines = ["## 待判重候选标签"]
    for c in unique:
        lines.append("- " + c.tag)
        if c.desc:
            lines.append("  - 释义：" + c.desc)
    try:
        raw = await request_text(
            spec,
            client,
            "semantic_dedup",
            messages(SEMANTIC_DEDUP_PROMPT, "\n".join(lines)),
            audit,
            batch=batch,
        )
        audit["raw"] = raw
        data = payload(raw)["groups"]
        if not isinstance(data, list):
            raise ValueError("缺少判重组")
    except (ValueError, KeyError, TypeError, RuntimeError) as exc:
        audit.update(status="failed", error=str(exc))
        return unique
    lookup = {normalize_key(c.tag): c.candidate_id for c in unique}
    parent = {cid: cid for cid in lookup.values()}

    def root(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for group in data:
        if not isinstance(group, list):
            continue
        ids = [
            lookup[normalize_key(t)]
            for t in group
            if isinstance(t, str) and normalize_key(t) in lookup
        ]
        for other in ids[1:]:
            parent[root(other)] = root(ids[0])
    merged = defaultdict(list)
    for c in unique:
        merged[root(c.candidate_id)].append(c)
    audit["status"] = "completed"
    return reduce_groups(merged.values(), "语义判重淘汰")


async def deduplicate_async(spec, client, rows, verdicts, audit, dropped):
    if not rows:
        return await _deduplicate_group(spec, client, [], verdicts, audit, dropped)

    by_target = defaultdict(list)
    for c in rows:
        by_target[c.target].append(c)
    buckets = list(by_target.items())

    if len(buckets) == 1:
        return await _deduplicate_group(spec, client, buckets[0][1], verdicts, audit, dropped)

    sub_audits = [{} for _ in buckets]
    sub_dropped = [[] for _ in buckets]
    results = await join(*(
        _deduplicate_group(spec, client, group, verdicts, sub_audit, sub_drop, batch=number)
        for number, ((_, group), sub_audit, sub_drop) in enumerate(
            zip(buckets, sub_audits, sub_dropped, strict=True), 1
        )
    ))
    for group_dropped in sub_dropped:
        dropped.extend(group_dropped)
    usage = {}
    for sub in sub_audits:
        u = sub.get("usage", {})
        accumulate_usage(usage, u, calls=u.get("calls", 0))
    statuses = {sub["status"] for sub in sub_audits}
    status = "failed" if "failed" in statuses else ("completed" if "completed" in statuses else "skipped")
    audit.update(
        input=sum(sub["input"] for sub in sub_audits),
        kept=sum(sub["kept"] for sub in sub_audits),
        groups=[g for sub in sub_audits for g in sub["groups"]],
        status=status,
        usage=usage,
    )
    failures = [
        dict(
            batch=number,
            target=asdict(target),
            **({"scene": target.id} if target.scope == "scene" else {}),
            **({"character": target.id} if target.scope == "character" else {}),
            error=sub["error"],
            **({"raw": sub["raw"]} if "raw" in sub else {}),
        )
        for number, ((target, _), sub) in enumerate(zip(buckets, sub_audits, strict=True), 1)
        if sub["status"] == "failed"
    ]
    if failures:
        audit.update(error=failures[0]["error"], failures=failures)
    return [c for group in results for c in group]
