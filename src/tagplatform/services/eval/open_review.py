"""从最终挂载快照盲评。每个恢复请求只携带未判项。"""

from collections import deque
from contextlib import nullcontext
from time import perf_counter

from tagplatform.capabilities.llm import OpenAIClient
from tagplatform.capabilities.llm.timing import elapsed_ms, timed_complete
from tagplatform.capabilities.prompts.open_review import OPEN_SCORING_PROMPT_VERSION
from tagplatform.services.content.rendering import FilmMaterial
from tagplatform.services.tags.open_scoring import (
    OPEN_SCORING_BATCH_SIZE,
    ScoringItem,
    batch_by_unique_tag,
    build_open_scoring_messages,
    parse_reviews,
)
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
        max_concurrent_requests=settings.open_eval_review_concurrency,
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


def review_movie_tags(
    client,
    content,
    tag_rows,
    *,
    run_id,
    modalities=None,
    frame_parts=None,
    request_slot=None,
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
        )
        for i, r in enumerate(tag_rows)
    ]
    batches = batch_by_unique_tag(items, lambda x: x.tag)
    queue = deque((batch, 0) for batch in batches)
    singles = deque()
    budget = 2 * (len(items) + len(batches))
    records = []
    if trace is not None:
        trace.update(batches=records, budget=budget)
    found = {}
    while (queue or singles) and len(records) < budget:
        batch, depth = (queue or singles).popleft()
        request = build_open_scoring_messages(
            material.text, batch, frame_parts=material.parts, retry=depth > 0
        )
        record = dict(targets=[i.candidate_id for i in batch], attempt=depth, raw="")
        records.append(record)
        queued = perf_counter()
        try:
            with request_slot if request_slot is not None else nullcontext():
                record["queue_ms"] = elapsed_ms(queued)
                response = timed_complete(
                    client,
                    request,
                    f"{run_id}:review:{len(records)}",
                    attempt=depth,
                    recovery=depth > 0,
                )
            record["raw"] = response.content
            choices = (response.raw or {}).get("choices") or []
            if choices and choices[0].get("finish_reason") == "length":
                record["error"] = "评分响应被截断"
            elif response.ok:
                found.update(
                    parse_reviews(response.content or "", batch, material.known_ids, value_weights)
                )
            else:
                record["error"] = str(response.raw)
        except Exception as exc:
            record["error"] = str(exc)
        missing = [i for i in batch if i.candidate_id not in found]
        if not missing:
            continue
        record["missing"] = [i.candidate_id for i in missing]
        if len(missing) > 1:
            mid = len(missing) // 2
            queue.extend([(missing[:mid], depth + 1), (missing[mid:], depth + 1)])
        elif len(batch) > 1 or depth == 0:
            singles.append((missing, depth + 1))
        elif sum(r["targets"] == record["targets"] for r in records) < 2:
            singles.append((missing, depth + 1))
    if items and not found:
        raise ReviewRequestError("独立评审未返回有效判决")
    return [_output(found.get(i.candidate_id), value_weights) for i in items]
