"""生产和独立评审均依次评分语义、价值与相关性。各轮独立恢复。"""

import asyncio
from collections import Counter
from dataclasses import dataclass, replace
from itertools import groupby

from tagplatform.capabilities.llm.outcomes import classify
from tagplatform.capabilities.llm.scheduling import check_cancelled, join, scheduler
from tagplatform.capabilities.llm.usage import accumulate_usage

from .messages import (
    OPEN_SCORING_BATCH_SIZE,
    batch_by_unique_tag,
    build_open_character_scoring_messages,
    build_open_quality_scoring_messages,
    build_open_scene_scoring_messages,
    build_open_scoring_messages,
)
from .parse import parse_quality_batch, parse_relevance_batch
from .types import TagLevel, Target

_SIZE_ERRORS = {"length", "context", "total_timeout"}


@dataclass(frozen=True)
class Batch:
    number: int
    items: list
    rid: str
    scope: TagLevel | str = "content"
    step: str = "relevance"
    parent: str | None = None
    depth: int = 0
    reason: str = "initial"
    supplemented: bool = False

    def child(self, items, reason, suffix):
        return replace(
            self,
            items=items,
            rid=f"{self.rid}.{suffix}",
            parent=self.rid,
            depth=self.depth + 1,
            reason=reason,
            supplemented=self.supplemented or reason == "missing",
        )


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
    return [
        batch.child(missing[:mid], signal, "left"),
        batch.child(missing[mid:], signal, "right"),
    ]


async def _execute_phase(
    *,
    client,
    pending,
    limits,
    production,
    stage,
    records,
    trace,
    samples,
    build_and_parse,
):
    singles = Counter()
    resolved = {}

    async def evaluate(batch, record):
        retry = batch.reason in {"protocol", "missing", "repeated_missing"}
        request, parse_fn = build_and_parse(batch, record, retry)
        try:
            response = await scheduler().complete(
                client,
                request,
                batch.rid,
                stage,
                attempt=batch.depth,
                batch=batch.number,
                parent_id=batch.parent,
                reason=batch.reason,
            )
        except asyncio.CancelledError:
            record.update(signal="cancelled", error="任务取消")
            raise
        accumulate_usage(trace["usage"], response.usage)
        if samples is not None:
            samples.capture(f"{stage}_{batch.step}", client, request, batch.rid, response)
        signal = classify(response)
        record.update(raw=response.content, signal=signal)
        valid = {}
        if signal in ("ok", "length"):
            valid, diagnostics = parse_fn(response.content or "")
            record.update(diagnostics)
            if signal == "ok" and "protocol_error" in diagnostics:
                signal = record["signal"] = "protocol"
        else:
            record["error"] = response.raw
        if batch.depth:
            trace["salvaged"] += len(valid)
        resolved.update(valid)
        missing = [i for i in batch.items if i.candidate_id not in valid]
        record["missing"] = [i.candidate_id for i in missing]
        return _recover(batch, missing, signal)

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
            record = dict(
                step=batch.step,
                scope=batch.scope,
                targets=ids,
                batch=batch.number,
                request_id=batch.rid,
                parent_id=batch.parent,
                attempt=batch.depth,
                reason=batch.reason,
                remaining_budget=limits[key],
            )
            records.append(record)
            planned.append(evaluate(batch, record))
        pending = [b for children in await join(*planned) for b in children]
    return resolved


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
    # 前置校验全部评分项的 Target，避免发完质量评分后才因目标非法失败。
    scene_order = {
        sid: idx for idx, (sid, _) in enumerate(getattr(material, "scene_texts", ()))
    }
    char_index = None
    for item in items:
        if not isinstance(item.target, Target):
            raise ValueError(f"评分项 {item.candidate_id} 缺少合法 Target")
        if item.target.scope == "content":
            continue
        elif item.target.scope == "scene":
            if scene_order and item.target.id not in scene_order:
                raise ValueError(f"目标场景 {item.target.id} 不存在于当前影片")
        elif item.target.scope == "character":
            if char_index is None:
                char_index = getattr(material, "characters", None)
            if char_index is None or item.target.id not in char_index.by_id:
                raise ValueError(f"目标角色 {item.target.id} 不存在或资料不全")
        else:
            raise ValueError(f"不支持的评分协议范围：{item.target.scope}")

    stage = "judge" if production else "review"
    records = []
    trace.update(batches=records, budget=0, usage={}, salvaged=0, quality_eliminated=[])
    found = {}

    # 质量口径独立于下一步取证范围，场景梗在定位场景前仍需全片取证。
    empty_quality = []

    async def text_phase(candidates, step, prefix, semantics=None):
        quality_by_scope = []
        for scope in ("content", "scene", "character", "meme"):
            group = [item for item in candidates if item.quality_scope == scope]
            groups = [
                group[i : i + OPEN_SCORING_BATCH_SIZE]
                for i in range(0, len(group), OPEN_SCORING_BATCH_SIZE)
            ]
            quality_by_scope.append((scope, groups))
        quality_groups = [
            (scope, rows) for scope, groups in quality_by_scope for rows in groups
        ]
        quality_pending = [
            Batch(i, rows, f"{run_id}:{stage}:{prefix}:{i}", scope=scope, step=step)
            for i, (scope, rows) in enumerate(quality_groups, 1)
        ]
        if production:
            q_limits = {b.number: 3 * len(b.items) for b in quality_pending}
        else:
            q_limits = {
                scope: 2 * (sum(len(rows) for rows in groups) + len(groups))
                for scope, groups in quality_by_scope
                if groups
            }
        trace["budget"] += sum(q_limits.values())

        def _build_quality(batch, _record, retry):
            request = build_open_quality_scoring_messages(
                batch.items, scope=batch.scope, step=step, retry=retry
            )
            return request, lambda raw: parse_quality_batch(
                raw, batch.items, weights, step=step, semantics=semantics
            )

        results = await _execute_phase(
            client=client,
            pending=quality_pending,
            limits=q_limits,
            production=production,
            stage=stage,
            records=records,
            trace=trace,
            samples=samples,
            build_and_parse=_build_quality,
        )

        empty_quality.extend(
            f"{prefix}:{n}"
            for n, (_, rows) in enumerate(quality_groups, 1)
            if not any(i.candidate_id in results for i in rows)
        )
        return results

    semantics = await text_phase(items, "semantics", "sem")
    passed = [i for i in items if (q := semantics.get(i.candidate_id)) and q.quality_pass]
    quality_by_id = {cid: q for cid, q in semantics.items() if not q.quality_pass}
    trace["semantics_eliminated"] = list(quality_by_id)
    values = await text_phase(passed, "value", "val", semantics)
    trace["value_eliminated"] = [cid for cid, q in values.items() if not q.quality_pass]
    quality_by_id.update(values)

    relevance_items = []
    eliminated = []
    for item in items:
        q = quality_by_id.get(item.candidate_id)
        if q is None:
            continue
        if q.quality_pass is True:
            relevance_items.append(item)
        else:
            found[item.candidate_id] = q.to_eliminated_verdict(item)
            eliminated.append(item.candidate_id)
    trace["quality_eliminated"] = eliminated

    # 带片源与关键帧的相关性取证，仅对质量达标的词执行，按 Target.scope 分流。
    content_items = [i for i in relevance_items if i.target.scope == "content"]
    scene_items = [i for i in relevance_items if i.target.scope == "scene"]
    character_items = [i for i in relevance_items if i.target.scope == "character"]

    content_batches = batch_by_unique_tag(content_items, lambda x: x.tag)

    def _target_batches(items, order):
        # 单材料多标签（spec §12.1 拍板 8）：按 target.id 分组——组序按
        # order 确定性排序（scene=影片表序、character=角色表序），组内
        # 标签数仍受 OPEN_SCORING_BATCH_SIZE 截断；不做跨 Target 合批。
        ordered = sorted(items, key=lambda item: order.get(item.target.id, len(order)))
        batches = []
        for _, group in groupby(ordered, key=lambda item: item.target.id):
            rows = list(group)
            batches.extend(
                rows[i : i + OPEN_SCORING_BATCH_SIZE]
                for i in range(0, len(rows), OPEN_SCORING_BATCH_SIZE)
            )
        return batches

    scene_batches = _target_batches(scene_items, scene_order)
    character_batches = _target_batches(
        character_items,
        {cid: profile.order for cid, profile in char_index.by_id.items()} if char_index else {},
    )
    grouped = (
        ("content", content_batches),
        ("scene", scene_batches),
        ("character", character_batches),
    )
    initial = [(scope, rows) for scope, groups in grouped for rows in groups]
    rel_pending = [
        Batch(i, rows, f"{run_id}:{stage}:{i}", scope=scope, step="relevance")
        for i, (scope, rows) in enumerate(initial, 1)
    ]
    if production:
        r_limits = {b.number: 3 * len(b.items) for b in rel_pending}
    else:
        r_limits = {
            scope: 2 * (sum(len(rows) for rows in groups) + len(groups))
            for scope, groups in grouped
            if groups
        }
    trace["budget"] += sum(r_limits.values())

    def _build_relevance(batch, record, retry):
        if batch.scope == "scene":
            # 分组纪律（拍板 8）：每请求恰一个目标场景 → 单场景材料多标签。
            batch_material = material.for_scenes({batch.items[0].target.id})
            record["visible_scenes"] = [
                sid for sid, _ in batch_material.scene_texts if sid in batch_material.known_ids
            ]
            request = build_open_scene_scoring_messages(
                batch_material.text,
                batch.items,
                frame_parts=batch_material.parts,
                retry=retry,
            )
        elif batch.scope == "character":
            # 每请求恰一个目标角色 → 单角色材料多标签（for_character 恒单角色）。
            char_mat = material.for_character(batch.items[0].target.id)
            batch_material = char_mat.material
            record["characters"] = [
                dict(character_id=c.character_id, name=c.name)
                for c in char_mat.characters
            ]
            record["visible_scenes"] = [
                sid for sid in char_mat.scene_ids if sid in batch_material.known_ids
            ]
            request = build_open_character_scoring_messages(
                batch_material.text,
                batch.items,
                char_mat.name_by_id,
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
        return request, lambda raw: parse_relevance_batch(
            raw,
            batch.items,
            batch_material.known_ids,
            quality_by_id,
            by_id=batch.scope != "content",
        )

    if rel_pending:
        rel_found = await _execute_phase(
            client=client,
            pending=rel_pending,
            limits=r_limits,
            production=production,
            stage=stage,
            records=records,
            trace=trace,
            samples=samples,
            build_and_parse=_build_relevance,
        )
        found.update(rel_found)

    trace["unresolved"] = [i.candidate_id for i in items if i.candidate_id not in found]
    empty_relevance = [
        n
        for n, (_, rows) in enumerate(initial, 1)
        if not any(i.candidate_id in found for i in rows)
    ]
    trace["empty_batches"] = [*empty_quality, *empty_relevance]
    return {i.candidate_id: found[i.candidate_id] for i in items if i.candidate_id in found}
