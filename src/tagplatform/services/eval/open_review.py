"""从最终挂载快照盲评。按最终挂载粒度分批隔离，每个恢复请求只携带未判项。"""

from tagplatform.capabilities.llm import OpenAIClient
from tagplatform.capabilities.llm.scheduling import run_sync
from tagplatform.capabilities.prompts.open_review import OPEN_SCORING_PROMPT_VERSION
from tagplatform.services.content.rendering import FilmMaterial
from tagplatform.services.tags.open_scoring import (
    OPEN_SCORING_BATCH_SIZE,
    ScoringItem,
    Target,
)
from tagplatform.services.tags.open_scoring.recovery import score
from tagplatform.services.tags.value_scoring import (
    VALUE_DIRECTIONS,
    resolve_weights,
    scope_weights,
)


class ReviewRequestError(RuntimeError):
    pass


def make_review_client(settings, llm):
    if settings.use_mock_llm or getattr(llm, "zero_network", False):
        return llm
    return OpenAIClient(
        model=settings.open_eval_review_model or settings.llm_model,
        base_url_env=settings.open_eval_review_base_url_env or settings.llm_base_url_env,
        api_key_env=settings.open_eval_review_api_key_env or settings.llm_api_key_env,
        max_tokens=None,
        temperature=settings.mtg_judge_temperature,
        extra_body=dict(settings.llm_extra_body) if settings.llm_extra_body else None,
        connect_timeout=settings.llm_connect_timeout,
        read_timeout=settings.llm_read_timeout,
        call_timeout=settings.llm_call_timeout,
        max_retries=settings.llm_max_retries,
        inflight_sem=getattr(llm, "primary_inflight_sem", getattr(llm, "inflight_sem", None)),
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
        weights={k: list(v) for k, v in scope_weights(settings).items()},
    )


def _output(v, weights, scope="content"):
    if v is None:
        return {
            "pass": None,
            "evaluated": False,
            "reason": "未返回有效判决",
            "evidence_scene_ids": [],
        }
    dimensions = {
        k: dict(score=v.value_scores[k], reason=v.value_reasons[k]) for k in v.value_scores
    }
    resolved = resolve_weights(weights, scope)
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
            weights=dict(zip(VALUE_DIRECTIONS, resolved, strict=True)),
        ),
        "evidence_scene_ids": list(v.evidence_scene_ids),
        "confidence": v.confidence,
    }


def review_movie_tags(*args, **kwargs):
    return run_sync(review_async(*args, **kwargs))


def _target_for_row(row, asset_id):
    scope = row.get("target_type")
    if scope not in ("content", "scene", "character"):
        raise ReviewRequestError(f"不支持的挂载目标类型：{scope}")
    target_id = row.get("target_id")
    if scope == "content" and (not isinstance(target_id, str) or not target_id.strip()):
        # 旧快照或测试行可能缺省全片级 target_id，在独立评审边界补全当前影片 ID。
        target_id = asset_id
    if not isinstance(target_id, str) or not target_id.strip():
        labels = {"content": "影片", "scene": "场景", "character": "角色"}
        raise ReviewRequestError(f"{labels[scope]}级挂载缺少目标{labels[scope]} ID")
    return Target(scope, target_id)


def _unreviewable(reason):
    return {
        "pass": None,
        "evaluated": False,
        "unreviewable": True,
        "reason": reason,
        "evidence_scene_ids": [],
    }


def _character_unreviewable_reason(character_id, char_index):
    if char_index is None:
        return f"当前影片材料未建立角色索引，无法评审角色 {character_id}"
    if character_id in char_index.duplicate_ids:
        return f"目标角色 {character_id} 在影片角色表中存在重复冲突 ID，无法评审"
    if character_id not in char_index.raw_by_id:
        return f"目标角色 {character_id} 不存在于当前影片，无法评审"
    profile = char_index.by_id.get(character_id)
    if profile is None:
        return f"目标角色 {character_id} 缺少姓名或描述，无法评审"
    if not profile.visible_scene_ids:
        return f"目标角色 {character_id} 在当前模态下无可用出场材料，无法评审"
    return None


async def review_async(
    client,
    content,
    tag_rows,
    *,
    run_id,
    modalities=None,
    frame_parts=None,
    trace=None,
    value_weights=None,
):
    material = FilmMaterial.build(content, modalities, frame_parts)
    unreviewable_entries = {}
    reviewable = []
    row_keys = []
    for i, r in enumerate(tag_rows):
        cid = str(i)
        row_keys.append(cid)
        if r.get("target_type") == "character":
            raw_target_id = r.get("target_id")
            if not isinstance(raw_target_id, str) or not raw_target_id.strip():
                unreviewable_entries[cid] = dict(
                    candidate_id=cid,
                    tag=r["name"],
                    target_type="character",
                    target_id=raw_target_id,
                    reason="角色级挂载缺少目标角色 ID，无法评审",
                )
                continue
            reason = _character_unreviewable_reason(raw_target_id, material.characters)
            if reason is not None:
                unreviewable_entries[cid] = dict(
                    candidate_id=cid,
                    tag=r["name"],
                    target_type="character",
                    target_id=raw_target_id,
                    reason=reason,
                )
                continue
        target = _target_for_row(r, content.asset.asset_id)
        reviewable.append(
            ScoringItem(
                cid,
                r["name"],
                r.get("desc"),
                r["target_type"],
                r.get("dir_path"),
                r.get("dir_description"),
                target,
            )
        )
    quality_scopes = {item.candidate_id: item.quality_scope for item in reviewable}
    trace_dict = trace if trace is not None else {}
    if reviewable:
        try:
            found = await score(
                client,
                reviewable,
                material,
                value_weights,
                run_id,
                trace_dict,
            )
        except ValueError as exc:
            raise ReviewRequestError(str(exc)) from exc
        if not found:
            raise ReviewRequestError("独立评审未返回有效判决")
    else:
        found = {}
        trace_dict.update(
            batches=[], budget=0, usage={}, salvaged=0, unresolved=[], empty_batches=[]
        )
    if unreviewable_entries:
        trace_dict["unreviewable"] = [
            unreviewable_entries[cid] for cid in row_keys if cid in unreviewable_entries
        ]
    return [
        _unreviewable(unreviewable_entries[cid]["reason"])
        if cid in unreviewable_entries
        else _output(found.get(cid), value_weights, quality_scopes[cid])
        for cid, r in zip(row_keys, tag_rows, strict=True)
    ]
