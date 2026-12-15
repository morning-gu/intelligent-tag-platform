"""先按规范名称归并，再对模型返回的交叉组取传递闭包。"""

from collections import defaultdict

from tagplatform.capabilities.prompts.open_generation import SEMANTIC_DEDUP_PROMPT
from tagplatform.services.content.rendering import messages
from tagplatform.services.tags.open_scoring import normalize_key

from tagplatform.capabilities.llm.response_json import payload
from tagplatform.capabilities.llm.scheduling import run_sync

from .calls import request_text


def deduplicate(*args, **kwargs):
    return run_sync(deduplicate_async(*args, **kwargs))


async def deduplicate_async(spec, client, rows, verdicts, audit, dropped):
    audit.update(input=len(rows), groups=[], status="skipped")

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
            spec, client, "semantic_dedup", messages(SEMANTIC_DEDUP_PROMPT, "\n".join(lines)), audit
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
