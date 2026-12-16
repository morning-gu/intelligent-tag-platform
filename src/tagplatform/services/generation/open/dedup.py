"""先按挂载对象与规范名称归并，再对模型返回的交叉组取传递闭包；全片级与场景级分别调用模型。"""

from collections import defaultdict

from tagplatform.capabilities.llm.response_json import payload
from tagplatform.capabilities.llm.scheduling import join, run_sync
from tagplatform.capabilities.llm.usage import accumulate_usage
from tagplatform.capabilities.prompts.open_generation import SEMANTIC_DEDUP_PROMPT
from tagplatform.services.content.rendering import messages
from tagplatform.services.tags.open_scoring import normalize_key

from .calls import request_text


def deduplicate(*args, **kwargs):
    return run_sync(deduplicate_async(*args, **kwargs))


async def _deduplicate_group(spec, client, rows, verdicts, audit, dropped, *, stage):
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
        groups[(c.target_scene_id, normalize_key(c.tag))].append(c)
    unique = reduce_groups(groups.values(), "同名预合并")
    concepts = {}
    for c in unique:
        key = normalize_key(c.tag)
        if key not in concepts or rank(c) > rank(concepts[key]):
            concepts[key] = c
    if len(concepts) < 2:
        return unique
    lines = ["## 待判重候选标签"]
    for c in concepts.values():
        lines.append("- " + c.tag)
        if c.desc:
            lines.append("  - 释义：" + c.desc)
    try:
        raw = await request_text(
            spec, client, stage, messages(SEMANTIC_DEDUP_PROMPT, "\n".join(lines)), audit
        )
        audit["raw"] = raw
        data = payload(raw)["groups"]
        if not isinstance(data, list):
            raise ValueError("缺少判重组")
    except (ValueError, KeyError, TypeError, RuntimeError) as exc:
        audit.update(status="failed", error=str(exc))
        return unique
    parent = {key: key for key in concepts}

    def root(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for group in data:
        if not isinstance(group, list):
            continue
        keys = [
            normalize_key(t)
            for t in group
            if isinstance(t, str) and normalize_key(t) in parent
        ]
        for other in keys[1:]:
            parent[root(other)] = root(keys[0])
    merged = defaultdict(list)
    for c in unique:
        merged[(c.target_scene_id, root(normalize_key(c.tag)))].append(c)
    audit["status"] = "completed"
    return reduce_groups(merged.values(), "语义判重淘汰")


async def deduplicate_async(spec, client, rows, verdicts, audit, dropped):
    content_rows = [c for c in rows if c.target_scene_id is None]
    scene_rows = [c for c in rows if c.target_scene_id is not None]
    if not scene_rows:
        return await _deduplicate_group(
            spec, client, content_rows, verdicts, audit, dropped, stage="semantic_dedup"
        )
    if not content_rows:
        return await _deduplicate_group(
            spec, client, scene_rows, verdicts, audit, dropped, stage="semantic_dedup_scene"
        )
    content_audit, scene_audit = {}, {}
    content_dropped, scene_dropped = [], []
    content_unique, scene_unique = await join(
        _deduplicate_group(
            spec, client, content_rows, verdicts, content_audit, content_dropped,
            stage="semantic_dedup",
        ),
        _deduplicate_group(
            spec, client, scene_rows, verdicts, scene_audit, scene_dropped,
            stage="semantic_dedup_scene",
        ),
    )
    dropped.extend(content_dropped)
    dropped.extend(scene_dropped)
    usage = {}
    for sub in (content_audit, scene_audit):
        u = sub.get("usage", {})
        accumulate_usage(usage, u, calls=u.get("calls", 0))
    statuses = {content_audit["status"], scene_audit["status"]}
    status = "failed" if "failed" in statuses else ("completed" if "completed" in statuses else "skipped")
    audit.update(
        input=content_audit["input"] + scene_audit["input"],
        kept=content_audit["kept"] + scene_audit["kept"],
        groups=content_audit["groups"] + scene_audit["groups"],
        status=status,
        usage=usage,
        content=content_audit,
        scene=scene_audit,
    )
    return content_unique + scene_unique
