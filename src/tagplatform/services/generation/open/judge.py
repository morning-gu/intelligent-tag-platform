"""全片级与场景级分别发起独立评分请求，共享生产评分与恢复预算。"""

from dataclasses import asdict

from tagplatform.capabilities.llm.scheduling import join, run_sync
from tagplatform.capabilities.llm.usage import accumulate_usage
from tagplatform.services.content.rendering import FilmMaterial
from tagplatform.services.tags.open_scoring import ScoringItem
from tagplatform.services.tags.open_scoring.recovery import score


class JudgeError(RuntimeError):
    pass


def judge_candidates(*args, **kwargs):
    return run_sync(judge_async(*args, **kwargs))


def _merge_traces(traces):
    if len(traces) == 1:
        return traces[0]
    usage = {}
    for t in traces:
        u = t.get("usage", {})
        accumulate_usage(usage, u, calls=u.get("calls", 0))
    return dict(
        batches=[b for t in traces for b in t.get("batches", ())],
        budget=sum(t.get("budget", 0) for t in traces),
        usage=usage,
        salvaged=sum(t.get("salvaged", 0) for t in traces),
        unresolved=[cid for t in traces for cid in t.get("unresolved", ())],
        empty_batches=[b for t in traces for b in t.get("empty_batches", ())],
    )


async def judge_async(spec, client, candidates, material, weights, audit, *, modalities=None):
    audit.update(trace={}, verdicts={})
    items = [
        ScoringItem(
            c.candidate_id,
            c.tag,
            c.desc,
            c.level,
            c.dir_path,
            c.dir_description,
            target_scene_id=c.target_scene_id,
        )
        for c in candidates
    ]
    content_items = [item for item in items if item.target_scene_id is None]
    scene_items = [item for item in items if item.target_scene_id is not None]

    def scene_material(batch_items):
        return FilmMaterial.build(
            spec.content,
            modalities,
            material.parts,
            scene_ids={item.target_scene_id for item in batch_items if item.target_scene_id},
        )

    jobs = []
    traces = []
    if content_items:
        content_trace = {}
        traces.append(content_trace)
        jobs.append(
            score(
                client,
                content_items,
                material,
                weights,
                spec.run_id,
                content_trace,
                production=True,
                samples=spec.prompt_samples,
                stage="judge",
            )
        )
    if scene_items:
        scene_trace = {}
        traces.append(scene_trace)
        jobs.append(
            score(
                client,
                scene_items,
                material,
                weights,
                spec.run_id,
                scene_trace,
                production=True,
                samples=spec.prompt_samples,
                stage="judge_scene",
                material_for_batch=scene_material,
            )
        )

    verdicts = {}
    try:
        for group in await join(*jobs):
            verdicts.update(group)
    finally:
        trace = _merge_traces(traces) if traces else dict(
            batches=[], budget=0, usage={}, salvaged=0, unresolved=[], empty_batches=[]
        )
        audit["trace"] = trace
        audit["usage"] = trace.get("usage", {})
    for item in items:
        if v := verdicts.get(item.candidate_id):
            row = dict(asdict(v), level=item.level)
            if item.target_scene_id:
                row["target_scene_id"] = item.target_scene_id
            audit["verdicts"][item.candidate_id] = row
    if trace["empty_batches"]:
        raise JudgeError(
            f"生产评分整批未返回有效判决：{trace['empty_batches']}，"
            f"{[r['signal'] for r in trace['batches'] if r['missing']]}"
        )
    return verdicts
