"""每次运行拥有独立的材料、候选、判决和审计。"""

import asyncio
import math
from dataclasses import asdict, dataclass, replace
from time import perf_counter

from tagplatform.capabilities.llm import OpenAIClient
from tagplatform.capabilities.llm.scheduling import DEFAULT_CONCURRENCY, check_cancelled, join, run_sync, scheduler
from tagplatform.capabilities.llm.timing import async_stage, current_timing, timed_stage, timing_audit
from tagplatform.schemas.generation import OpenGenerationBatch
from tagplatform.services.content.rendering import FilmMaterial
from tagplatform.services.generation.results import mount_key
from tagplatform.services.runs.protocol import generation_audit_root
from tagplatform.services.tags.open_scoring import (
    OPEN_SCORE_FLOORS,
    Target,
    VALUE_DIRECTION_FLOOR,
)
from tagplatform.services.tags.value_scoring import scope_weights
from tagplatform.settings import get_settings

from .align import align_async
from .audit import publish
from .character import generate_characters
from .clustering import _MIN_CONTENT_CLUSTER_SIZE, hdbscan_cosine, select_representatives
from .dedup import deduplicate_async
from .film_references import retrieve_film_references
from .judge import judge_async
from .keyframes import film_frame_parts, prepare_frames
from .mount import _MAX_CONTENT_TAGS, _MAX_CONTENT_TAGS_PER_DIR, mount
from .render import target_directories
from .stage1 import generate_first
from .stage2 import combine, generate_group
from .types import PipelineAudit
from .web_search.runner import WebSearch

OPEN_PIPELINE_VERSION = PipelineAudit.version


def stage_client(settings, llm, *, verify=False):
    if settings.use_mock_llm or getattr(llm, "zero_network", False):
        return llm
    return OpenAIClient(
        model=settings.mtg_judge_model,
        base_url_env=settings.llm_base_url_env,
        api_key_env=settings.llm_api_key_env,
        request_interval=settings.llm_request_interval,
        temperature=0 if verify else settings.mtg_judge_temperature,
        max_tokens=settings.open_library_verify_max_tokens if verify else None,
        connect_timeout=settings.llm_connect_timeout,
        read_timeout=settings.llm_read_timeout,
        call_timeout=settings.llm_call_timeout,
        max_retries=settings.llm_max_retries,
        extra_body=dict(settings.llm_extra_body) if settings.llm_extra_body else None,
        inflight_sem=getattr(llm, "inflight_sem", None),
    )


def run_open_generation(spec, *args, concurrency=DEFAULT_CONCURRENCY, **kwargs):
    return run_sync(generate_async(spec, *args, **kwargs), concurrency, run_id=spec.run_id)


def derive_open_caps(max_tags: int | None, max_tags_per_dir: int | None,
                     dir_count: int, *, default_cap: int = _MAX_CONTENT_TAGS,
                     default_per_dir: int = _MAX_CONTENT_TAGS_PER_DIR) -> tuple[int, int]:
    """开放侧内容级 Top-N 配额派生（拍板 1/8）：返回 (content_cap, per_dir)。

    - `policy.max_tags` 有效时，content 全局上限 = max_tags，每目录上限 =
      ceil(max_tags / 参与 content 目录数)——Top-N 的 cap 与 ceil 派生
      per_dir 都只绑 content 级挂载，scene/character 维持现状常量
      （拍板 8，见 mount 的分键判定）；
    - 显式 `max_tags_per_dir` 优先于 ceil 派生值；
    - 未设 Top-N 或没有参与目录时使用部署配置中的对应缺省值。
    """
    content_cap = default_cap if max_tags is None else max_tags
    derived = math.ceil(max_tags / dir_count) if max_tags is not None and dir_count > 0 else 0
    per_dir = max_tags_per_dir or derived or default_per_dir
    return content_cap, per_dir


async def generate_async(
    spec,
    llm,
    embedder,
    judge_client=None,
    settings=None,
    report_dir=None,
    *,
    clusterer=hdbscan_cosine,
    mount_ids=None,
    on_candidates_ready=None,
):
    settings = settings or get_settings()
    scheduler().describe(title=spec.content.asset.title, stage="preparing")
    started = perf_counter()
    judge = judge_client or stage_client(settings, llm)
    audit = PipelineAudit(
        spec.asset_id,
        spec.task_id,
        getattr(llm, "model", settings.llm_model),
        getattr(judge, "model", settings.mtg_judge_model),
    )
    audit_dir = report_dir or generation_audit_root(settings.output_root)
    with timing_audit(detailed=settings.open_eval_detailed_audit) as timing:
        def _checkpoint():
            audit.stage = "judging"
            publish(audit_dir, audit, timing, started)
            if on_candidates_ready is not None:
                on_candidates_ready(audit)

        try:
            result = await _generate(
                spec, settings, llm, judge, embedder, clusterer, audit, on_candidates_ready=_checkpoint
            )
            if mount_ids is not None:
                for tag, record in zip(result, audit.accepted, strict=True):
                    mount_ids[mount_key(tag)] = record["candidate_id"]
            return result
        except asyncio.CancelledError:
            audit.error = "任务取消"
            raise
        except Exception as exc:
            audit.error = str(exc)
            raise
        finally:
            audit.stage = "cancelled" if scheduler().stop.is_set() else None
            publish(audit_dir, audit, timing, started)


async def _generate(spec, settings, llm, judge, embedder, clusterer, audit, *, on_candidates_ready=None):
    batch = spec.policy.generation_batch or OpenGenerationBatch.from_settings(settings)
    dirs = target_directories(spec.library, spec.policy.dir_ids, spec.policy.target_scopes)
    # Top-N 配额派生（拍板 1/8）：参与目录数按 content 目录计——Top-N 只绑
    # content 级挂载，scene/character 目录不应稀释 content 的每目录配额。
    content_dirs = [d for d in dirs if d.scope == "content"]
    content_cap, per_dir = derive_open_caps(
        spec.policy.max_tags, spec.policy.max_tags_per_dir, len(content_dirs),
        default_cap=settings.open_default_content_cap,
        default_per_dir=settings.open_default_content_per_dir,
    )
    active = settings.mtg_modality_set
    weights = scope_weights(settings)
    audit.params.update(
        cluster_before_judge=True,
        concurrency=scheduler().limit,
        modalities=sorted(active),
        frames_per_scene=settings.mtg_frames_per_scene,
        max_frames=settings.mtg_max_frames,
        generation_batch=asdict(batch),
        max_content_tags=content_cap,
        max_content_tags_per_dir=per_dir,
        catalog_hits_consume_quota=spec.policy.catalog_hits_consume_quota,
        target_scopes=list(spec.policy.target_scopes) if spec.policy.target_scopes is not None else ["content", "scene", "character"],
        min_content_cluster_size=_MIN_CONTENT_CLUSTER_SIZE,
        web_memes_enabled=spec.policy.web_memes_enabled is True,
        web_memes_provider=spec.policy.web_memes_provider,
        web_derived_budget=settings.mtg_web_derived_search_budget,
        web_generic_budget=settings.mtg_web_generic_search_budget,
        film_references_enabled=bool(spec.policy.film_references_enabled or spec.film_references),
        film_references_count=len(spec.film_references),
        judge_score_floors=dict(OPEN_SCORE_FLOORS, any_value_direction=VALUE_DIRECTION_FLOOR),
        value_weights_content=weights["content"],
        value_weights=weights,
        library_enabled=settings.open_library_enabled,
        suspect_cosine=settings.open_library_suspect_cosine,
        name_overlap=settings.open_library_name_overlap,
        verify_enabled=settings.open_library_verify_enabled,
        replace_enabled=settings.open_library_replace_enabled,
    )
    audit.directory_paths = (
        {d.dir_id: "/".join(spec.library.path_of(d.dir_id)) for d in spec.library.dirs()}
        if spec.library
        else {}
    )
    audit.scenes = len(spec.content.content.scenes)
    if not audit.scenes or (not dirs and not spec.policy.web_memes_enabled):
        audit.skipped_reason = "无场景" if not audit.scenes else "无可用目标目录"
        return []
    frames = {}
    if "video" in active:
        frames = await asyncio.to_thread(
            prepare_frames,
            spec.content, spec.asset_dir, settings.mtg_frames_per_scene, settings.mtg_max_frames
        )
    audit.frames = sum(map(len, frames.values()))
    spec.frames_by_scene = frames
    material = FilmMaterial.build(spec.content, active, film_frame_parts(spec.content, frames))
    web = WebSearch(spec, settings, llm, [d for d in dirs if d.scope in {"content", "scene"}])
    audit.web_search = web.audit
    args = (spec, getattr(llm, "open_generator", llm), dirs, batch, active, frames)
    sources = await _sources(args, settings, embedder, audit, web, material=material)
    check_cancelled()
    audit.candidates = [
        asdict(c)
        for c in (
            sources.content_first
            + sources.scene_first
            + sources.second
            + sources.character
            + sources.memes
        )
    ]
    representatives, cache = [], {}
    if content_dirs and sources.content_first:
        scheduler().describe(stage="clustering")
        representatives, cache = await asyncio.to_thread(
            timed_stage,
            "clustering",
            select_representatives,
            sources.content_first,
            sources.samples,
            embedder,
            audit.scenes,
            len(content_dirs),
            audit.clustering,
            audit.dropped,
            clusterer,
        )
    check_cancelled()
    judge_rows = (
        representatives
        + sources.second
        + sources.character
        + sources.memes
        + sources.scene_first
    )
    audit.judge["input_ids"] = [c.candidate_id for c in judge_rows]
    verdicts = {}
    if judge_rows:
        if on_candidates_ready is not None:
            on_candidates_ready()
        verdicts = await async_stage(
            "judge",
            judge_async,
            spec,
            judge,
            judge_rows,
            material,
            weights,
            audit.judge,
        )
    common, private = [], []
    for c in judge_rows:
        v = verdicts.get(c.candidate_id)
        if not v or not v.score_pass:
            audit.dropped.append(
                dict(
                    candidate_id=c.candidate_id,
                    tag=c.tag,
                    source=c.source,
                    why=v.score_reason if v else "评分漏判",
                    stage="judge",
                )
            )
        else:
            if c.source == "web_generic" and c.level == "scene":
                # 搜索阶段没有场景材料。全片取证成功后，按实际挂载点参与判重、对齐和配额。
                c = replace(c, target=Target("scene", v.evidence_scene_ids[0]))
            (private if c.is_derived_meme else common).append(c)
    unique = await async_stage(
        "semantic_dedup",
        deduplicate_async,
        spec,
        judge,
        common,
        verdicts,
        audit.semantic_dedup,
        audit.dropped,
    )
    scheduler().describe(stage="library")
    matches = await async_stage(
        "library",
        align_async,
        spec,
        settings,
        stage_client(settings, llm, verify=True),
        unique,
        embedder,
        cache,
        audit.library,
    )
    check_cancelled()
    return mount(spec, unique, private, verdicts, matches, audit,
                 content_cap=content_cap, per_dir=per_dir)


@dataclass(frozen=True)
class _SourceResults:
    content_first: list
    scene_first: list
    samples: list
    second: list
    character: list
    memes: list


async def _sources(args, settings, embedder, audit, web, *, material=None):
    spec, client, dirs, batch, modalities, frames = args
    stage1_dirs = [d for d in dirs if d.scope in ("content", "scene")]
    content_dirs = [d for d in dirs if d.scope == "content"]
    character_dirs = [d for d in dirs if d.scope == "character"]
    second = {}
    started = None
    finished = None

    async def references():
        if (not spec.film_references and spec.policy.film_references_enabled
                and spec.reference_pool is not None and content_dirs and audit.scenes >= 2):
            retrieved = await asyncio.to_thread(
                timed_stage, "film_references", retrieve_film_references,
                spec, spec.reference_pool, embedder, content_dirs,
                top_k=settings.open_film_references_top_k,
                min_similarity=settings.open_film_references_min_similarity,
            )
            audit.params["film_references_count"] = len(retrieved)
            return replace(spec, film_references=retrieved)
        return spec

    refs = asyncio.create_task(references())

    async def next_group(j, targets, first):
        nonlocal started, finished
        group_spec = await refs
        if started is None:
            started = perf_counter()
        try:
            return await generate_group(
                group_spec, client, targets, batch, modalities, frames, first, audit.stage2, j
            )
        finally:
            finished = perf_counter()

    def ready(j, targets, first):
        if audit.scenes >= 2:
            second[j] = asyncio.create_task(next_group(j, targets, first))

    async def generate():
        if not stage1_dirs:
            return [], [], [], []
        stage1_args = (spec, client, stage1_dirs, batch, modalities, frames)
        try:
            try:
                content_first, scene_first, samples = await async_stage(
                    "stage1", generate_first, *stage1_args, audit.stage1, ready
                )
            except BaseException:
                # 已启动的二阶段必须收尾，但不能掩盖一阶段失败并触发整片重放。
                await asyncio.gather(*second.values(), return_exceptions=True)
                raise
            groups = await join(*(second[j] for j in sorted(second)))
            stage2_spec = await refs
            if not content_dirs:
                stage2_spec = replace(stage2_spec, film_references=())
            return (
                content_first,
                scene_first,
                samples,
                combine(groups, audit.stage2, stage2_spec, started or perf_counter()),
            )
        finally:
            if started is not None and finished is not None:
                audit.stage2["elapsed_s"] = finished - started
                if (timing := current_timing()) is not None:
                    timing["stages_ms"]["stage2"] = round((finished - started) * 1000)

    async def generate_character():
        if not character_dirs:
            return []
        return await async_stage(
            "character",
            generate_characters,
            spec,
            client,
            character_dirs,
            batch,
            modalities,
            frames,
            audit.character,
            material=material,
        )

    memes, (content_first, scene_first, samples, full), character_cands, _ = await join(
        web.collect_async(audit.dropped), generate(), generate_character(), refs
    )
    return _SourceResults(content_first, scene_first, samples, full, character_cands, memes)
