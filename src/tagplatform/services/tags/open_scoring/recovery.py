"""生产评分和独立评审共用的未判集合与恢复预算。"""

import asyncio
from collections import Counter
from dataclasses import dataclass, replace

from tagplatform.capabilities.llm.outcomes import classify
from tagplatform.capabilities.llm.scheduling import check_cancelled, join, scheduler
from tagplatform.capabilities.llm.usage import accumulate_usage

from .messages import (
    OPEN_SCORING_BATCH_SIZE,
    batch_by_unique_tag,
    build_open_scene_scoring_messages,
    build_open_scoring_messages,
)
from .parse import parse_batch

_SIZE_ERRORS = {"length", "context", "total_timeout"}


@dataclass(frozen=True)
class Batch:
    number: int
    items: list
    rid: str
    parent: str | None = None
    depth: int = 0
    reason: str = "initial"
    supplemented: bool = False

    def child(self, items, reason, suffix):
        return replace(self, items=items, rid=f"{self.rid}.{suffix}", parent=self.rid,
                       depth=self.depth + 1, reason=reason,
                       supplemented=self.supplemented or reason == "missing")


def _recover(batch, missing, signal):
    if not missing:
        return []
    if signal == "protocol":
        if batch.reason == "protocol":
            return []
        return [batch.child(missing, signal, "correct")]
    if signal == "ok":
        if not batch.supplemented or len(missing) == 1:
            return [batch.child(missing, "missing", "retry")]
        signal = "repeated_missing"
    elif signal not in _SIZE_ERRORS:
        return []
    if len(missing) == 1:
        if len(batch.items) == 1:
            return []
        return [batch.child(missing, signal, "single")]
    mid = len(missing) // 2
    return [batch.child(missing[:mid], signal, "left"),
            batch.child(missing[mid:], signal, "right")]


async def score(
    client,
    items,
    material,
    weights,
    run_id,
    trace,
    *,
    production=False,
    samples=None,
):
    # 全片目录的一阶段代表也按 scene 取证，只有绑定目标场景的评分项走场景协议。
    content_items, scene_items = [], []
    for item in items:
        (scene_items if item.target_scene_id is not None else content_items).append(item)
    content_batches = batch_by_unique_tag(content_items, lambda x: x.tag)
    scene_order = {
        sid: idx for idx, (sid, _) in enumerate(getattr(material, "scene_texts", ()))
    }
    ordered_scene_items = sorted(
        scene_items,
        key=lambda item: scene_order.get(item.target_scene_id, len(scene_order)),
    )
    scene_batches = [
        ordered_scene_items[i : i + OPEN_SCORING_BATCH_SIZE]
        for i in range(0, len(ordered_scene_items), OPEN_SCORING_BATCH_SIZE)
    ]
    initial = [*content_batches, *scene_batches]
    stage = "judge" if production else "review"
    pending = [Batch(i, rows, f"{run_id}:{stage}:{i}") for i, rows in enumerate(initial, 1)]
    if production:
        limits = {b.number: 3 * len(b.items) for b in pending}
    else:
        limits = {
            is_scene: 2 * (sum(len(rows) for rows in groups) + len(groups))
            for is_scene, groups in ((False, content_batches), (True, scene_batches))
            if groups
        }
    records = []
    trace.update(batches=records, budget=sum(limits.values()), usage={}, salvaged=0)
    singles = Counter()
    found = {}

    async def evaluate(batch, record, is_scene):
        retry = batch.reason in {"protocol", "missing", "repeated_missing"}
        if is_scene:
            batch_material = material.for_scenes(
                {item.target_scene_id for item in batch.items if item.target_scene_id}
            )
            request = build_open_scene_scoring_messages(
                batch_material.text,
                batch.items,
                frame_parts=batch_material.parts,
                retry=retry,
            )
        else:
            batch_material = material
            request = build_open_scoring_messages(
                batch_material.text,
                batch.items,
                frame_parts=batch_material.parts,
                retry=retry,
            )
        try:
            response = await scheduler().complete(
                client, request, batch.rid, stage, attempt=batch.depth, batch=batch.number,
                parent_id=batch.parent, reason=batch.reason,
            )
        except asyncio.CancelledError:
            record.update(signal="cancelled", error="任务取消")
            raise
        accumulate_usage(trace["usage"], response.usage)
        if samples is not None:
            samples.capture(stage, client, request, batch.rid, response)
        signal = classify(response)
        record.update(raw=response.content, signal=signal)
        valid = {}
        if signal in ("ok", "length"):
            valid, diagnostics = parse_batch(
                response.content or "",
                batch.items,
                batch_material.known_ids,
                weights,
                by_id=is_scene,
            )
            record.update(diagnostics)
            if signal == "ok" and "protocol_error" in diagnostics:
                signal = record["signal"] = "protocol"
        else:
            record["error"] = response.raw
        if batch.depth:
            trace["salvaged"] += len(valid)
        found.update(valid)
        missing = [i for i in batch.items if i.candidate_id not in valid]
        record["missing"] = [i.candidate_id for i in missing]
        return _recover(batch, missing, signal)

    # 每轮先按原始批次及拆分路径扣减预算，再并发发送。末轮额度不足时也有确定顺序。
    while pending:
        check_cancelled()
        planned = []
        for batch in pending:
            is_scene = batch.items[0].target_scene_id is not None
            key = batch.number if production else is_scene
            ids = [item.candidate_id for item in batch.items]
            if not limits[key] or (len(ids) == 1 and singles[ids[0]] >= 2):
                continue
            limits[key] -= 1
            if len(ids) == 1:
                singles[ids[0]] += 1
            record = dict(targets=ids, batch=batch.number, request_id=batch.rid,
                          parent_id=batch.parent, attempt=batch.depth, reason=batch.reason,
                          remaining_budget=limits[key])
            records.append(record)
            planned.append(evaluate(batch, record, is_scene))
        pending = [b for children in await join(*planned) for b in children]
    trace["unresolved"] = [i.candidate_id for i in items if i.candidate_id not in found]
    trace["empty_batches"] = [
        n for n, rows in enumerate(initial, 1) if not any(i.candidate_id in found for i in rows)
    ]
    return {i.candidate_id: found[i.candidate_id] for i in items if i.candidate_id in found}
