"""所有来源共享生产评分，全片级与场景级由评分调度层分批隔离。"""

from dataclasses import asdict

from tagplatform.capabilities.llm.scheduling import run_sync
from tagplatform.services.tags.open_scoring import ScoringItem
from tagplatform.services.tags.open_scoring.recovery import score


class JudgeError(RuntimeError):
    pass


def judge_candidates(*args, **kwargs):
    return run_sync(judge_async(*args, **kwargs))


async def judge_async(spec, client, candidates, material, weights, audit, *, scene_candidates=()):
    trace = {}
    audit.update(trace=trace, verdicts={})
    items = [
        *(
            ScoringItem(c.candidate_id, c.tag, c.desc, c.level, c.dir_path, c.dir_description)
            for c in candidates
        ),
        *(
            ScoringItem(
                c.candidate_id,
                c.tag,
                c.desc,
                c.level,
                c.dir_path,
                c.dir_description,
                target_scene_id=c.scenes[0],
            )
            for c in scene_candidates
        ),
    ]
    try:
        verdicts = await score(
            client,
            items,
            material,
            weights,
            spec.run_id,
            trace,
            production=True,
            samples=spec.prompt_samples,
        )
    finally:
        audit["usage"] = trace.get("usage", {})
    for item in items:
        if v := verdicts.get(item.candidate_id):
            audit["verdicts"][item.candidate_id] = dict(asdict(v), level=item.level)
    if trace["empty_batches"]:
        raise JudgeError(
            f"生产评分整批未返回有效判决：{trace['empty_batches']}，"
            f"{[r['signal'] for r in trace['batches'] if r['missing']]}"
        )
    return verdicts
