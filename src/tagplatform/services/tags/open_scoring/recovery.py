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
    build_open_character_scoring_messages,
    build_open_scene_scoring_messages,
    build_open_scoring_messages,
)
from .parse import parse_batch
from .types import TagLevel, Target

_SIZE_ERRORS = {"length", "context", "total_timeout"}


@dataclass(frozen=True)
class Batch:
    number: int
    items: list
    rid: str
    scope: TagLevel = "content"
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
    # 全片目录的一阶段代表也按 scene 取证，评分协议仅按 item.target.scope 分流。
    content_items, scene_items, character_items = [], [], []
    scene_order = {
        sid: idx for idx, (sid, _) in enumerate(getattr(material, "scene_texts", ()))
    }
    char_index = None
    for item in items:
        if not isinstance(item.target, Target):
            raise ValueError(f"评分项 {item.candidate_id} 缺少合法 Target")
        if item.target.scope == "content":
            content_items.append(item)
        elif item.target.scope == "scene":
            if scene_order and item.target.id not in scene_order:
                raise ValueError(f"目标场景 {item.target.id} 不存在于当前影片")
            scene_items.append(item)
        elif item.target.scope == "character":
            if char_index is None:
                char_index = getattr(material, "characters", None)
            if char_index is None or item.target.id not in char_index.by_id:
                raise ValueError(f"目标角色 {item.target.id} 不存在或资料不全")
            character_items.append(item)
        else:
            raise ValueError(f"不支持的评分协议范围：{item.target.scope}")
    content_batches = batch_by_unique_tag(content_items, lambda x: x.tag)
    ordered_scene_items = sorted(
        scene_items,
        key=lambda item: scene_order.get(item.target.id, len(scene_order)),
    )
    scene_batches = [
        ordered_scene_items[i : i + OPEN_SCORING_BATCH_SIZE]
        for i in range(0, len(ordered_scene_items), OPEN_SCORING_BATCH_SIZE)
    ]
    ordered_character_items = sorted(
        character_items,
        key=lambda item: char_index.by_id[item.target.id].order,
    )
    character_batches = [
        ordered_character_items[i : i + OPEN_SCORING_BATCH_SIZE]
        for i in range(0, len(ordered_character_items), OPEN_SCORING_BATCH_SIZE)
    ]
    grouped = (
        ("content", content_batches),
        ("scene", scene_batches),
        ("character", character_batches),
    )
    initial = [(scope, rows) for scope, groups in grouped for rows in groups]
    stage = "judge" if production else "review"
    pending = [
        Batch(i, rows, f"{run_id}:{stage}:{i}", scope=scope)
        for i, (scope, rows) in enumerate(initial, 1)
    ]
    if production:
        limits = {b.number: 3 * len(b.items) for b in pending}
    else:
        limits = {
            scope: 2 * (sum(len(rows) for rows in groups) + len(groups))
            for scope, groups in grouped
            if groups
        }
    records = []
    trace.update(batches=records, budget=sum(limits.values()), usage={}, salvaged=0)
    singles = Counter()
    found = {}

    async def evaluate(batch, record):
        retry = batch.reason in {"protocol", "missing", "repeated_missing"}
        if batch.scope == "scene":
            batch_material = material.for_scenes({item.target.id for item in batch.items})
            record["visible_scenes"] = [sid for sid, _ in batch_material.scene_texts if sid in batch_material.known_ids]
            request = build_open_scene_scoring_messages(
                batch_material.text,
                batch.items,
                frame_parts=batch_material.parts,
                retry=retry,
            )
        elif batch.scope == "character":
            char_mat = material.for_characters([item.target.id for item in batch.items])
            batch_material = char_mat.material
            record["characters"] = [
                dict(index=idx, character_id=c.character_id, name=c.name)
                for idx, c in enumerate(char_mat.characters, 1)
            ]
            record["visible_scenes"] = [sid for sid in char_mat.scene_ids if sid in batch_material.known_ids]
            request = build_open_character_scoring_messages(
                batch_material.text,
                batch.items,
                char_mat.index_by_id,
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
                by_id=batch.scope != "content",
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
            key = batch.number if production else batch.scope
            ids = [item.candidate_id for item in batch.items]
            if not limits[key] or (len(ids) == 1 and singles[ids[0]] >= 2):
                continue
            limits[key] -= 1
            if len(ids) == 1:
                singles[ids[0]] += 1
            record = dict(scope=batch.scope, targets=ids, batch=batch.number, request_id=batch.rid,
                          parent_id=batch.parent, attempt=batch.depth, reason=batch.reason,
                          remaining_budget=limits[key])
            records.append(record)
            planned.append(evaluate(batch, record))
        pending = [b for children in await join(*planned) for b in children]
    trace["unresolved"] = [i.candidate_id for i in items if i.candidate_id not in found]
    trace["empty_batches"] = [
        n for n, (_, rows) in enumerate(initial, 1) if not any(i.candidate_id in found for i in rows)
    ]
    return {i.candidate_id: found[i.candidate_id] for i in items if i.candidate_id in found}
