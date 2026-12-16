"""从最终挂载快照盲评。按最终挂载粒度拆分请求，每个恢复请求只携带未判项。"""

from tagplatform.capabilities.llm import OpenAIClient
from tagplatform.capabilities.llm.scheduling import join, run_sync
from tagplatform.capabilities.llm.usage import accumulate_usage
from tagplatform.capabilities.prompts.open_review import OPEN_SCORING_PROMPT_VERSION
from tagplatform.services.content.rendering import FilmMaterial
from tagplatform.services.tags.open_scoring import (
    OPEN_SCORING_BATCH_SIZE,
    ScoringItem,
)
from tagplatform.services.tags.open_scoring.recovery import score
from tagplatform.services.tags.value_scoring import VALUE_DIRECTIONS, content_weights


class ReviewRequestError(RuntimeError):
    pass


def make_review_client(settings, llm):
    if settings.use_mock_llm or getattr(llm, "zero_network", False):
        return llm
    body = {} if settings.open_eval_review_model else dict(settings.llm_extra_body or {})
    body.pop("reasoning_effort", None)
    if settings.open_eval_review_reasoning_effort:
        body["reasoning_effort"] = settings.open_eval_review_reasoning_effort
    return OpenAIClient(
        model=settings.open_eval_review_model or settings.llm_model,
        base_url_env=settings.open_eval_review_base_url_env or settings.llm_base_url_env,
        api_key_env=settings.open_eval_review_api_key_env or settings.llm_api_key_env,
        max_tokens=settings.open_eval_review_max_tokens,
        temperature=0,
        extra_body=body,
        connect_timeout=settings.llm_connect_timeout,
        read_timeout=settings.llm_read_timeout,
        call_timeout=settings.llm_call_timeout,
        max_retries=settings.llm_max_retries,
        inflight_sem=getattr(llm, "inflight_sem", None),
        request_interval=settings.llm_request_interval,
    )


def review_calibre(settings, llm, client):
    model = getattr(client, "model", settings.open_eval_review_model or settings.llm_model)
    return dict(
        model=model,
        same_model=model == getattr(llm, "model", settings.llm_model),
        reasoning_effort=(getattr(client, "extra_body", None) or {}).get("reasoning_effort"),
        max_tokens=getattr(client, "max_tokens", None),
        pass_mode="score",
        batch_mode="movie_batches",
        batch_size=OPEN_SCORING_BATCH_SIZE,
        prompt_version=OPEN_SCORING_PROMPT_VERSION,
        weights=list(content_weights(settings)),
    )


def _output(v, weights):
    if v is None:
        return {
            "pass": None,
            "evaluated": False,
            "reason": "未返回有效判决",
            "evidence_scene_ids": [],
        }
    dimensions = {
        k: dict(score=v.value_scores[k], reason=v.value_reasons[k]) for k in VALUE_DIRECTIONS
    }
    return {
        "pass": v.score_pass,
        "evaluated": True,
        "reason": v.score_reason,
        "relevance": dict(score=v.relevance, reason=v.relevance_reason),
        "semantics": dict(score=v.semantics, reason=v.semantics_reason),
        "value": dict(
            score=v.value,
            reason="；".join(v.value_reasons.values()),
            dimensions=dimensions,
            weights=dict(zip(VALUE_DIRECTIONS, weights, strict=True)),
        ),
        "evidence_scene_ids": list(v.evidence_scene_ids),
        "confidence": v.confidence,
    }


def _merge_traces(target, traces):
    if not traces:
        target.update(batches=[], budget=0, usage={}, salvaged=0, unresolved=[], empty_batches=[])
        return
    if len(traces) == 1:
        target.update(traces[0])
        return
    usage = {}
    for t in traces:
        u = t.get("usage", {})
        accumulate_usage(usage, u, calls=u.get("calls", 0))
    target.update(
        batches=[b for t in traces for b in t.get("batches", ())],
        budget=sum(t.get("budget", 0) for t in traces),
        usage=usage,
        salvaged=sum(t.get("salvaged", 0) for t in traces),
        unresolved=[cid for t in traces for cid in t.get("unresolved", ())],
        empty_batches=[b for t in traces for b in t.get("empty_batches", ())],
    )


def review_movie_tags(*args, **kwargs):
    return run_sync(review_async(*args, **kwargs))


async def review_async(
    client,
    content,
    tag_rows,
    *,
    run_id,
    modalities=None,
    frame_parts=None,
    trace=None,
    value_weights=(0.3, 0.4, 0.3),
):
    material = FilmMaterial.build(content, modalities, frame_parts)
    items = [
        ScoringItem(
            str(i),
            r["name"],
            r.get("desc"),
            r["target_type"],
            r.get("dir_path"),
            r.get("dir_description"),
            target_scene_id=r.get("target_id") if r["target_type"] == "scene" else None,
        )
        for i, r in enumerate(tag_rows)
    ]
    content_items = [item for item in items if item.level != "scene"]
    scene_items = [item for item in items if item.level == "scene"]

    def scene_material(batch_items):
        scene_ids = {item.target_scene_id for item in batch_items if item.target_scene_id}
        if not scene_ids:
            return material
        return FilmMaterial.build(content, modalities, frame_parts, scene_ids=scene_ids)

    out_trace = trace if trace is not None else {}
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
                value_weights,
                run_id,
                content_trace,
                stage="review",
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
                value_weights,
                run_id,
                scene_trace,
                stage="review_scene",
                material_for_batch=scene_material,
            )
        )

    found = {}
    try:
        for group in await join(*jobs):
            found.update(group)
    finally:
        _merge_traces(out_trace, traces)
    if items and not found:
        raise ReviewRequestError("独立评审未返回有效判决")
    return [_output(found.get(i.candidate_id), value_weights) for i in items]
