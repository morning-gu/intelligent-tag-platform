"""开放生成流水线：逐场逐目录 → 全片逐目录 → Judge 过滤 → 聚类、判重、对齐与取额。

生成阶段来源和目录适用范围分别控制候选配额与最终挂载。每任务写一份审计 JSON，
记录请求、候选、Judge 判决、聚类、语义判重、库内对齐和淘汰原因。生产执行器负责实际入库。
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, replace
from functools import partial
from itertools import zip_longest
from pathlib import Path

from tagplatform.capabilities.llm.timing import (
    audit_stage, current_timing, detailed_audit_enabled, timed_stage, timing_audit,
)
from tagplatform.services.generation.base import Evidence, GenerationSpec, ProducedTag
from tagplatform.services.generation.open.mtg import keyframes as keyframes_mod
from tagplatform.services.generation.open.mtg.catalog_align import (
    BAND_DUPLICATE,
    BAND_NEW,
    BAND_SUSPECT,
    Alignment,
    align_candidates,
    recall_library_hints,
    summarize_bands,
)
from tagplatform.services.generation.open.mtg.descriptions import (
    build_description_template,
    content_names,
    fill_descriptions,
    is_general,
)
from tagplatform.services.generation.open.mtg.directory_candidates import (
    FILM_REQUEST_LIMIT,
    SCENE_REQUEST_LIMIT,
    cluster_scene_candidates,
    generate_directory_candidates,
)
from tagplatform.services.generation.open.mtg.judge import build_judge_template, judge_candidates
from tagplatform.services.generation.open.mtg.merge import MergedCandidate
from tagplatform.services.generation.open.mtg.mount_review import review_film_mounts
from tagplatform.services.generation.open.mtg.normalization import normalize_key
from tagplatform.services.generation.open.mtg.prompt_samples import SampledPromptClient
from tagplatform.services.generation.open.mtg.prompts import (
    build_generation_template, film_frame_parts, render_content, scoring_scene_ids,
)
from tagplatform.services.generation.open.mtg.semantic_dedup import (
    build_semantic_dedup_template, select_duplicate_winners,
)
from tagplatform.services.generation.open.mtg.verify import build_verify_template, verify_pairs
from tagplatform.services.generation.open.mtg.web_candidates import start_web_search
from tagplatform.services.runs.protocol import generation_audit_root
from tagplatform.services.tags.library import (
    SCOPE_CONTENT,
    library_index,
)
from tagplatform.services.tags.mounting import resolve_mount
from tagplatform.services.tags.open_scoring import (
    FILM_SINGLE_SCENE, NO_SCENE_EVIDENCE, OPEN_SCORE_FLOORS, VALUE_DIRECTION_FLOOR,
    WEB_USAGE_UNSUPPORTED,
    open_scene_evidence_issue, select_open_scene_evidence,
)
from tagplatform.services.tags.value_scoring import normalize_tag_kind
from tagplatform.settings import Settings, get_settings

logger = logging.getLogger(__name__)

# 口径版本号：写入 generation_task.prompt_version，重跑/换方案时可区分。
# v2 = 引入标签库（提示注入 + 候选分档 + 分档参与排序），与 v1（纯生成）分开记。
# v3 = 生成阶段就注入"可扩展目录"清单，由模型给出 dir（校验不过才回退向量归类）。
# v4 = 逐场提炼、全片综合，给场景级候选单独的产出配额。
# v6 = judge 改三维结果导向评分（relevance/semantics/value 0-4/null），
#      按分数阈值筛选标签，value 分取代 importance 参与排序。
# v8 = judge 评分协议收紧：value 必须给 0-4 整数（不再接受 null），漏字段与
#      非法值按协议错误重试；judge 原始响应进审计（judge_trace）。
# v9 = 目录契合硬闸：judge 逐条判 in_dir（词的核心含义属不属于目标目录），
#      不属于的候选直接淘汰；生成侧目标文案改为服从目录定义。
# v10 = 按候选对齐重试漏判，并统一三维定义和重试格式。
# v11 = 目录判决绑定可实际采用的目录 ID，库内复用走既有目录。
# v12 = 按目录分别生成，先评判再聚类，按生成阶段分配配额。
# v13 = Judge 与开放评测对齐统一三维评分标准：目录匹配融合进 semantics，
#       标签价值改为内容呈现/内容搜索/内容推荐三方向打分并按标签种类加权聚合。
# v14 = 明确场景证据归属和各维评分边界。
MTG_VERSION = "mtg-v32-film-mount-review"

# 单条证据保留的场景数（审核卡展示用，多了没意义）
_MAX_EVIDENCE = 3
_MIN_CONTENT_CLUSTER_SIZE = 3
_MAX_CONTENT_TAGS = 10
_MAX_CONTENT_TAGS_PER_DIR = 2
_MOUNT_REVIEW_BATCH_SIZE = 16

# 小节 4 过滤段（judge 判决 + 证据把关）的淘汰原因常量：审计读侧
# （open_report 的数量漏斗）据 is_filter_stage_drop 把"过滤段淘汰"与
# "目录归属段淘汰"分开——改文案必须同步分类函数，否则漏斗推导失真。
_DROP_NO_VERDICT = "judge 未返回判决"
# 历史审计兼容（旧版目录契合独立硬闸与置信度硬过滤已移除，仅保留供漏斗统计读取历史审计）
_DROP_DIR_MISMATCH = "标签含义不属于目标目录"
_DROP_DIR_UNJUDGED = "judge 缺少有效目录判决"
_DROP_SCORE_BELOW = "judge 评分未过线"
_DROP_SCORE_UNDETERMINED = "judge 无法判断"
_DROP_CONFIDENCE_BELOW = "judge 判定把握"


def is_filter_stage_drop(why: str) -> bool:
    """审计 dropped.why 是否属于小节 4 过滤段（judge + 证据把关）。

    评分/把握度两类原因带动态后缀（具体分值），按前缀匹配；其余定值原因
    （未判 / 目录契合未通过 / 无证据 / 单场支撑）是定值文案，精确匹配。目录归属段的
    淘汰原因（无可归属目录等）不在此列——它们发生在排序配额之后，不影响
    judge 通过数。
    """
    return (why in (_DROP_NO_VERDICT, _DROP_DIR_MISMATCH, _DROP_DIR_UNJUDGED, WEB_USAGE_UNSUPPORTED, NO_SCENE_EVIDENCE,
                    FILM_SINGLE_SCENE)
            or why.startswith((_DROP_SCORE_BELOW, _DROP_SCORE_UNDETERMINED,
                               _DROP_CONFIDENCE_BELOW)))


def _make_stage_client(settings: Settings, llm, *, temperature: float,
                       max_tokens: int | None = None):
    """Judge、候选判重、库词复核的客户端工厂。

    可复用判定按**能力探测**而非客户端类型：配置开关 settings.use_mock_llm，
    或客户端声明 `zero_network` 能力位（零网络替身，如 MockLLMClient）——
    管线因此不 import 测试替身的类型（测试关注点不泄漏进生产代码），任何
    声明该能力位的客户端都适配。可复用 = 直接把传入客户端当阶段客户端；
    否则按 mtg_judge_model + 阶段参数另建真实客户端：
    - judge：温度取 settings.mtg_judge_temperature，不限输出（一次 20 条判决，
      输出量本来就大）；
    - verify：温度 0 且卡 max_tokens（推理模型在模棱两可的对子上会把思考
      写爆，实测一次 27k completion tokens 把 4 分钟的任务拖到 7 分钟；
      超限解析失败 → 不替换，代价可控）。
    """
    if settings.use_mock_llm or getattr(llm, "zero_network", False):
        return llm
    from tagplatform.capabilities.llm import OpenAIClient
    return OpenAIClient(
        model=settings.mtg_judge_model,
        base_url_env=settings.llm_base_url_env,
        api_key_env=settings.llm_api_key_env,
        temperature=temperature,
        max_tokens=max_tokens,
        request_interval=settings.llm_request_interval,
    )


def _make_judge_client(settings: Settings, llm):
    """judge 阶段客户端（_make_stage_client 的 judge 特化）。"""
    return _make_stage_client(settings, llm,
                              temperature=settings.mtg_judge_temperature)


def _make_verify_client(settings: Settings, llm):
    """相似度复核阶段客户端（_make_stage_client 的 verify 特化）。"""
    return _make_stage_client(settings, llm, temperature=0.0,
                              max_tokens=settings.open_library_verify_max_tokens)


def _directory_entries(tag_library, directories) -> list[dict]:
    return [{"dir_id": directory.dir_id,
             "path": "/".join(tag_library.path_of(directory.dir_id)) or directory.dir_name,
             "scope": tag_library.scope_of(directory.dir_id),
             "description": directory.description}
            for directory in directories]


def _evidence_for(candidate: MergedCandidate, verdict: dict | None,
                  scene_index: dict) -> list[Evidence]:
    """优先取 Judge 的有效引用，缺少有效引用时使用生成侧场景。"""
    verdict = verdict or {}
    _, source = select_open_scene_evidence(
        candidate.scope, scene_index.keys(), candidate.scenes,
        verdict.get("scenes") or [], verdict.get("reason", ""))
    evidence: list[Evidence] = []
    for scene_id in source[:_MAX_EVIDENCE]:
        scene = scene_index[scene_id]
        evidence.append(Evidence(
            scene_id=scene_id,
            start_ms=scene.time_range.start_ms,
            end_ms=scene.time_range.end_ms,
            description=scene.description or "",
        ))
    return evidence


def _sample_client(spec: GenerationSpec, client, stage, template):
    """按 stage 包装采样客户端（prompt_samples 开启时记录提示样本）。"""
    if spec.prompt_samples is None:
        return client
    return SampledPromptClient(client, spec.prompt_samples, stage, template)


def _load_library_context(settings: Settings, spec: GenerationSpec, embedder,
                          contents) -> tuple[list, list[str]]:
    """读取任务范围内的已有标签索引和生成提示。"""
    tag_library = spec.library
    if not settings.open_library_enabled or tag_library is None:
        return [], []
    library = library_index(tag_library, embedder, spec.policy.dir_ids)
    hints = (recall_library_hints(library, embedder, contents, settings.open_library_hint_count)
             if library and settings.open_library_hint_enabled else [])
    return library, hints


@dataclass
class _GenerationLimits:
    """逐场、全片生成阶段及单次请求配额。"""
    scene_limit: int
    film_limit: int
    scene_request_limit: int
    film_request_limit: int


def _plan_generation_limits(contents) -> _GenerationLimits | None:
    """按场景数计算逐场和全片阶段的配额。"""
    scenes = contents.content.scenes
    if not scenes:
        return None
    scene_limit = min(10, len(scenes) * 2)
    film_limit = FILM_REQUEST_LIMIT if len(scenes) >= 2 else 0
    return _GenerationLimits(scene_limit=scene_limit,
                             film_limit=film_limit, scene_request_limit=SCENE_REQUEST_LIMIT,
                             film_request_limit=film_limit)


def _candidate_metadata(candidate: MergedCandidate) -> dict:
    if candidate.candidate_id is None:
        return {}
    return {"candidate_id": candidate.candidate_id,
            "stage": {"scene": 1, "film": 2, "web": 3}[candidate.source],
            "candidate_source": candidate.source,
            "generated_dir_id": candidate.dir_raw}


def _merged_audit_rows(merged) -> list[dict]:
    return [{"tag": item.tag, "aliases": list(item.aliases), "runs": item.runs,
             "dimension": item.dimension, "scope": item.scope,
             "description": item.desc, "generation_reason": item.reason,
             "scenes": list(item.scenes),
             **_candidate_metadata(item),
             **({"web_meme": item.web_meme.model_dump()} if item.web_meme is not None else {})}
            for item in merged]


def _audit_accepted(name, accepted):
    if detailed_audit_enabled():
        rows = _merged_audit_rows(candidate for candidate, _, _ in accepted)
        for row, (_, verdict, evidence) in zip(rows, accepted, strict=True):
            row.update(verdict=verdict, evidence=[asdict(item) for item in evidence],
                       evidence_count=len(evidence))
        audit_stage(name, count=len(rows), tags=rows)


def _judge_merged_candidates(settings: Settings, spec: GenerationSpec, llm,
                             judge_client, contents, merged, modalities,
                             usage: dict, frame_count: int, started: float,
                             frame_parts: list[dict],
                             *, trace: dict | None = None,
                             directory_entries: list[dict], directory_targets: dict,
                             runs: list[dict], web_search: dict,
                             report_dir: Path,
                             ) -> tuple[dict[str, dict], dict]:
    """小节 3：judge 逐条判内容支持度；失败也留审计现场后原样抛出。

    trace 收 judge 逐次原始响应与解析错误，成功/失败两条路径都落进审计。
    """
    verdicts: dict[str, dict] = {}
    judge_usage: dict = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    if settings.mtg_judge_enabled and merged:
        client = _sample_client(
            spec, judge_client or _make_judge_client(settings, llm), "judge",
            build_judge_template)
        dir_scopes = {entry["dir_id"]: entry.get("scope") for entry in directory_entries}
        payload = [
            {"tag": m.tag, "desc": m.desc, "scope": m.scope,
             "tag_kind": normalize_tag_kind(dir_scopes.get(m.dir_raw)),
             "reason": m.reason, "scenes": list(m.scenes),
             "dir_ids": directory_targets.get(m.candidate_id or m.tag, []),
             **({"candidate_id": m.candidate_id} if m.candidate_id else {}),
             **({"web_meme": m.web_meme.model_dump()} if m.web_meme is not None else {})}
            for m in merged
        ]
        try:
            verdicts = timed_stage("judge", judge_candidates, client, contents, payload,
                                        run_id=spec.run_id, usage=judge_usage,
                                        modalities=modalities,
                                        frame_parts=frame_parts,
                                        trace=trace, dirs=directory_entries,
                                        value_weights=settings.tag_value_weights)
        except Exception as exc:  # noqa: BLE001 —— 失败也要留审计现场
            _write_report(report_dir, spec.asset_id, {
                "version": MTG_VERSION,
                "task_id": spec.task_id,
                "asset_id": spec.asset_id,
                "error": f"{type(exc).__name__}: {exc}",
                "scenes": len(contents.content.scenes),
                "frames": frame_count,
                "runs": runs,
                "web_search": web_search,
                "usage": usage,
                "judge_usage": judge_usage,
                "judge_trace": trace or {},
                "merged": _merged_audit_rows(merged),
                "directory_targets": directory_targets,
                "directory_paths": {row["dir_id"]: row["path"] for row in directory_entries},
                "elapsed_s": round(time.monotonic() - started, 1),
            })
            raise
    return verdicts, judge_usage


def _filter_candidates(settings: Settings, contents, verdicts: dict[str, dict],
                       merged, available_scene_ids: set[str]) -> tuple[list, list[dict]]:
    """小节 4：逐条检查共享评分结论与生产场景门槛。"""
    scene_index = {scene.scene_id: scene for scene in contents.content.scenes
                   if scene.scene_id in available_scene_ids}
    accepted: list[tuple[MergedCandidate, dict | None, list[Evidence]]] = []
    dropped: list[dict] = []
    for candidate in merged:
        verdict = verdicts.get(candidate.candidate_id or normalize_key(candidate.tag))
        audit = {"tag": candidate.tag, **_candidate_metadata(candidate)}
        if settings.mtg_judge_enabled:
            if verdict is None:
                dropped.append({**audit, "why": _DROP_NO_VERDICT})
                continue
            score_pass = verdict["score_pass"]
            if score_pass is not True:
                why = verdict["score_reason"]
                if score_pass is not None:
                    why = f"评分未过线（{why}）"
                dropped.append({**audit, "why": f"judge {why}"})
                continue
        if candidate.web_meme is not None and not (verdict or {}).get("web_usage_supported"):
            dropped.append({**audit, "why": WEB_USAGE_UNSUPPORTED})
            continue
        evidence = _evidence_for(candidate, verdict, scene_index)
        issue = open_scene_evidence_issue(candidate.scope, len(evidence))
        if issue:
            dropped.append({**audit, "why": issue})
            continue
        accepted.append((candidate, verdict, evidence))
    return accepted, dropped


def _deduplicate_candidates(settings: Settings, spec: GenerationSpec, llm,
                            accepted: list, dropped: list[dict]) -> tuple[list, dict]:
    if not settings.mtg_judge_enabled or len(accepted) < 2:
        reason = "judge_disabled" if not settings.mtg_judge_enabled else "too_few_candidates"
        return accepted, {"status": "skipped", "reason": reason,
                          "input": len(accepted), "kept": len(accepted)}
    client = _sample_client(spec, _make_stage_client(settings, llm, temperature=0.0),
                            "semantic_dedup", build_semantic_dedup_template)
    losers, audit = select_duplicate_winners(client, accepted, run_id=spec.run_id)
    kept = []
    for index, row in enumerate(accepted, 1):
        if index in losers:
            candidate = row[0]
            winner = accepted[losers[index] - 1][0]
            dropped.append({"tag": candidate.tag, **_candidate_metadata(candidate),
                            "why": "语义判重淘汰", "kept_candidate_id": winner.candidate_id})
        else:
            kept.append(row)
    return kept, audit


def _align_and_verify_candidates(settings: Settings, spec: GenerationSpec, llm,
                                 embedder, library: list, accepted: list, *,
                                 candidate_vectors=None) -> tuple[dict[str, Alignment], dict, dict]:
    """小节 5 前段：库内对齐分档 + 疑似对子 LLM 复核（结论只进排序与审计）。"""
    alignment: dict[str, Alignment] = {}
    verify_usage: dict = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    verify_trace: dict = {}
    if library and accepted:
        alignment = align_candidates(
            library, embedder, list(dict.fromkeys(candidate.tag for candidate, _, _ in accepted)),
            suspect_cosine=settings.open_library_suspect_cosine,
            name_overlap=settings.open_library_name_overlap,
            candidate_vectors=candidate_vectors,
        )
        # 疑似对子交给模型复核：分档只能看"像不像"，替换要看"是不是"。
        # 复核失败/开关关掉都按"未复核"处理（不替换），并把结论写进审计。
        if settings.open_library_verify_enabled:
            pairs = [(name, item.matched_name, item.cosine or 0.0)
                     for name, item in alignment.items()
                     if item.band == BAND_SUSPECT and item.matched_name]
            if pairs:
                client = _sample_client(spec, _make_verify_client(settings, llm),
                                        "verify", build_verify_template)
                verdict_map = verify_pairs(client, pairs, run_id=spec.run_id,
                                           usage=verify_usage, trace=verify_trace)
                for name, same in verdict_map.items():
                    if name not in alignment:
                        continue
                    item = alignment[name]
                    if same is False and item.band == BAND_SUSPECT:
                        # 复核否定的就是"新标签"：分档要跟着改，否则它会被
                        # 一直当疑似压在排序后面，把名额让给别的疑似。
                        alignment[name] = replace(
                            item, same_concept=False, band=BAND_NEW,
                            reason=f"{item.reason}；复核判非同一概念")
                    else:
                        alignment[name] = replace(item, same_concept=same)
    return alignment, verify_usage, verify_trace


def _rank_by_value_and_similarity(alignment: dict[str, Alignment], row, *,
                                  exact_as_one: bool = True) -> tuple[float, float]:
    candidate, verdict, _ = row
    value = (verdict or {}).get("value")
    aligned = alignment.get(candidate.tag)
    if aligned is None:
        similarity = 0.0
    elif exact_as_one and aligned.band == BAND_DUPLICATE:
        # 精确同名即已存在库内：无论库侧带描述向量的余弦多高，同价值下均排在库外新词之后
        similarity = 1.0
    else:
        similarity = aligned.cosine if aligned.cosine is not None else 0.0
    return (-(value or 0.0), similarity)


def _plan(alignment: dict[str, Alignment], settings: Settings,
          candidate) -> tuple[Alignment | None, bool]:
    """(对齐结论, 是否替换成库内标签)。

    同名 → 一律算库内标签（替换开关不影响这条：名字本来一样）；
    疑似 → 复核通过 + 替换开关打开才换成库内标准名。
    """
    item = alignment.get(candidate.tag)
    same_name = bool(item is not None and item.band == BAND_DUPLICATE
                     and item.matched_tag_id)
    replace_suspect = bool(item is not None
                           and settings.open_library_replace_enabled
                           and item.band == BAND_SUSPECT
                           and item.same_concept is True
                           and item.matched_tag_id)
    return item, same_name or replace_suspect


def _mount_queue(accepted: list, plans: dict, alignment: dict[str, Alignment],
                 library: list, tag_library):
    """按最终挂载范围选取相似度口径，并按标签价值和相似度排序。"""
    by_tag_id = {tag.tag_id: tag for tag in library}
    entries = []
    for row in accepted:
        candidate = row[0]
        item, is_replace = plans.get(candidate.tag, (None, False))
        matched = by_tag_id.get(item.matched_tag_id) if is_replace and item else None
        if matched is not None:
            scope = matched.scope
        elif is_replace or tag_library is None:
            scope = SCOPE_CONTENT
        else:
            scope = tag_library.scope_of(candidate.dir_raw)
        entries.append((row, scope, matched))
    return sorted(entries, key=lambda entry: _rank_by_value_and_similarity(
        alignment, entry[0], exact_as_one=entry[1] != SCOPE_CONTENT,
    ))


def _assign_tag_dirs(spec: GenerationSpec, contents, library: list,
                     tag_library, accepted: list, plans: dict, alignment: dict[str, Alignment],
                     dropped: list[dict],
                     *, stage_limits: _GenerationLimits, cluster_sizes: dict[str, int],
                     mount_reviewer=None, mount_review_audit: dict | None = None,
                     ) -> tuple[list[ProducedTag], list[dict], list[dict], list]:
    """解析挂载。逐目录生成仅对成功挂载且唯一的结果消耗阶段配额。"""
    tags: list[ProducedTag] = []
    tag_rows: list[dict] = []
    per_dir_count: dict[str, int] = {}
    content_per_dir: dict[str, int] = {}
    content_count = 0
    replacements: list[dict] = []
    truncated = []
    occupied: dict[tuple, tuple[ProducedTag, dict]] = {}
    names_at_mount: dict[tuple, tuple[ProducedTag, dict]] = {}
    stage_caps = {"scene": stage_limits.scene_limit, "film": stage_limits.film_limit}
    per_stage_count = dict.fromkeys(stage_caps, 0)
    has_web = any(candidate.source == "web" for candidate, _, _ in accepted)
    pending = []

    def at_capacity(candidate: MergedCandidate, scope: str) -> bool:
        if scope == SCOPE_CONTENT:
            return content_count >= _MAX_CONTENT_TAGS
        return (
            candidate.source in stage_caps
            and per_stage_count[candidate.source] >= stage_caps[candidate.source]
        )

    def add_output(candidate: MergedCandidate, tag: ProducedTag, row: dict,
                   verdict: dict | None, mount_review: dict | None) -> None:
        nonlocal content_count
        metadata = _candidate_metadata(candidate)
        cluster_size = cluster_sizes.get(candidate.candidate_id or "")
        if (candidate.source == "scene" and tag.target_type == SCOPE_CONTENT
                and cluster_size is not None and cluster_size < _MIN_CONTENT_CLUSTER_SIZE):
            dropped.append({
                "tag": candidate.tag, **metadata, "target_type": tag.target_type,
                "cluster_size": cluster_size,
                "why": f"一阶段全片级挂载要求簇内至少 {_MIN_CONTENT_CLUSTER_SIZE} 个样本",
            })
            return
        mount = (tag.target_type, tag.target_id)
        key = (*mount, tag.origin, tag.tag_id or tag.tag_name)
        names = {normalize_key(candidate.tag), normalize_key(tag.tag_name)} - {""}
        existing = occupied.get(key)
        if existing is None and has_web:
            for name in sorted(names):
                previous = names_at_mount.get((*mount, name))
                if previous and (candidate.source == "web" or "web" in previous[0].candidate_sources):
                    existing = previous
                    break
        if existing is not None:
            previous_tag, previous_row = existing
            if candidate.source not in previous_tag.candidate_sources:
                previous_tag.candidate_sources.append(candidate.source)
            if "web" in previous_tag.candidate_sources:
                for meme in tag.web_memes:
                    if meme not in previous_tag.web_memes:
                        previous_tag.web_memes.append(meme)
                previous_row.setdefault("merged_candidate_ids", []).append(candidate.candidate_id)
                for name in names:
                    names_at_mount[(*mount, name)] = existing
            dropped.append({"tag": candidate.tag, **metadata,
                            "why": "同一挂载点已有本次产出的相同标签"})
            return
        if at_capacity(candidate, tag.target_type):
            truncated.append((candidate, verdict, tag.evidence))
            return
        if (tag.target_type == SCOPE_CONTENT and tag.dir_id
                and content_per_dir.get(tag.dir_id, 0) >= _MAX_CONTENT_TAGS_PER_DIR):
            directory = tag_library.directory(tag.dir_id) if tag_library else None
            dropped.append({"tag": candidate.tag, **metadata,
                            "dir_id": tag.dir_id, "target_type": tag.target_type,
                            "why": f"全片级目录「{directory.dir_name if directory else tag.dir_id}」"
                                   f"已达 {_MAX_CONTENT_TAGS_PER_DIR} 条产出上限"})
            return
        if (candidate.source != "web" and tag.origin == "generated" and spec.policy.max_tags_per_dir
                and per_dir_count.get(tag.dir_id, 0) >= spec.policy.max_tags_per_dir):
            dropped.append({"tag": candidate.tag, **metadata,
                            "why": f"目录「{row['dir_name']}」已达产出上限"})
            return
        if mount_reviewer is not None and tag.target_type == SCOPE_CONTENT:
            if mount_review is None or not mount_review["keep"]:
                dropped.append({"tag": candidate.tag, **metadata,
                                "dir_id": tag.dir_id, "target_type": tag.target_type,
                                "why": ("全片级挂载复核未通过" if mount_review is not None
                                        else "全片级挂载复核未取得判定"),
                                "mount_review_reason": (mount_review or {}).get("reason")})
                return
        result = {**row, **metadata, "name": tag.tag_name, "target_id": tag.target_id,
                  "candidate_sources": tag.candidate_sources, "web_memes": tag.web_memes}
        occupied[key] = (tag, result)
        if has_web:
            for name in names:
                names_at_mount.setdefault((*mount, name), (tag, result))
        if tag.target_type == SCOPE_CONTENT:
            content_count += 1
            if tag.dir_id:
                content_per_dir[tag.dir_id] = content_per_dir.get(tag.dir_id, 0) + 1
        elif candidate.source in stage_caps:
            per_stage_count[candidate.source] += 1
        tags.append(tag)
        tag_rows.append(result)
        if tag.origin == "generated" and candidate.source != "web":
            per_dir_count[tag.dir_id] = per_dir_count.get(tag.dir_id, 0) + 1
        if tag.origin == "catalog" and row["band"] == BAND_SUSPECT:
            item, _ = plans[candidate.tag]
            replacements.append({
                "tag": candidate.tag, **metadata, "generated": candidate.tag,
                "library": item.matched_name, "tag_id": item.matched_tag_id,
                "cosine": None if item.cosine is None else round(item.cosine, 3),
                "reason": item.reason,
            })

    def flush_pending():
        labels = []
        if mount_reviewer is not None:
            for index, (candidate, tag, _, _) in enumerate(pending):
                if tag.target_type != SCOPE_CONTENT or at_capacity(candidate, tag.target_type):
                    continue
                definition = tag_library.tag(tag.tag_id) if tag.tag_id else None
                directory = tag_library.directory(tag.dir_id)
                labels.append({
                    "id": index, "candidate_id": candidate.candidate_id,
                    "name": tag.tag_name, "description": (definition.description if definition
                                                          else tag.candidate_description),
                    "target_type": tag.target_type, "dir_id": tag.dir_id,
                    "dir_path": "/".join(tag_library.path_of(tag.dir_id)),
                    "dir_description": directory.description if directory else None,
                    "scene_ids": [item.scene_id for item in tag.evidence],
                    "source_reason": candidate.reason,
                })
        decisions = {}
        if labels:
            run_id = f"{spec.run_id}:mount-review-{len(mount_review_audit['calls']) + 1:03d}"
            decisions = mount_reviewer(labels=labels, run_id=run_id, audit=mount_review_audit)
            mount_review_audit["decisions"].extend(
                {**label, **decisions.get(label["id"], {"keep": None, "reason": None}),
                 "run_id": run_id}
                for label in labels)
        for index, (candidate, tag, row, verdict) in enumerate(pending):
            add_output(candidate, tag, row, verdict, decisions.get(index))
        pending.clear()

    def queue_output(candidate, tag, row, verdict):
        pending.append((candidate, tag, row, verdict))
        if mount_reviewer is None or len(pending) >= _MOUNT_REVIEW_BATCH_SIZE:
            flush_pending()

    for (candidate, verdict, evidence), scope, matched in _mount_queue(
            accepted, plans, alignment, library, tag_library):
        audit = {"tag": candidate.tag, **_candidate_metadata(candidate)}
        if not has_web and at_capacity(candidate, scope):
            truncated.append((candidate, verdict, evidence))
            continue
        confidence = verdict["confidence"] if verdict else 0.8
        # 层级随合并结果落库：film 需≥2 场景支撑（上游已校验），scene 为
        # 个别场景特征；scope 缺失（旧数据/解析失败）按 film 兜底
        level = candidate.scope or "film"
        provenance = {"candidate_sources": [candidate.source],
                      "web_memes": [candidate.web_meme.model_dump()] if candidate.web_meme else []}
        item, is_replace = plans.get(candidate.tag, (None, False))
        if is_replace and item is not None:
            mount = resolve_mount(scope, spec.asset_id, contents, evidence)
            if mount is None:
                dropped.append({**audit,
                                "why": f"目录适用范围 {matched.scope if matched else '?'} "
                                       "解析不出唯一挂载点"})
                continue
            tag = ProducedTag(
                origin="catalog", tag_id=item.matched_tag_id,
                tag_name=item.matched_name or candidate.tag,
                candidate_type=None, candidate_description=None,
                relevance_score=item.cosine, confidence=confidence,
                evidence=evidence, level=level, generation_reason=candidate.reason,
                dir_id=matched.dir_id if matched else None,
                target_type=mount.target_type, target_id=mount.target_id,
                **provenance,
                alias_name=(candidate.tag
                            if item.band == BAND_SUSPECT
                            and candidate.tag != (item.matched_name or "") else None),
            )
            queue_output(candidate, tag, {
                "tag": candidate.tag, "origin": "catalog", "band": item.band,
                "dimension": None, "dir_id": tag.dir_id, "dir_source": "library",
                "target_type": mount.target_type, "confidence": confidence,
                "evidence": [e.scene_id for e in evidence],
            }, verdict)
            continue

        if tag_library is None:
            dropped.append({**audit, "why": "标签库不可用，新词无处归属"})
            continue
        directory = tag_library.directory(candidate.dir_raw) if candidate.candidate_id else None
        if directory is None:
            dropped.append({**audit, "why": "无可归属目录"})
            continue
        dir_id = directory.dir_id
        mount = resolve_mount(scope, spec.asset_id, contents, evidence)
        if mount is None:
            dropped.append({**audit, "why": f"目录适用范围 {scope} 解析不出唯一挂载点"})
            continue
        tag = ProducedTag(
            origin="generated", tag_id=None, tag_name=candidate.tag,
            candidate_type=candidate.dimension,
            # 描述是"这个词本身"的通用释义；模型给的 desc 先落在这里，
            # 不合规的在本段之后统一补写/清空（见描述通用化那一步）。
            candidate_description=(candidate.desc or None),
            # 相关度 = 与库内最相近标签的余弦（对齐阶段的 top-1，判成新词也有
            # 值——"有多不像库里的东西"本身就是审核时要看的信号）。库里没标签
            # 或本条没参与对齐时才是 None。
            relevance_score=(item.cosine if item is not None else None),
            confidence=confidence,
            evidence=evidence, level=level, generation_reason=candidate.reason,
            dir_id=dir_id,
            target_type=mount.target_type, target_id=mount.target_id,
            **provenance,
        )
        queue_output(candidate, tag, {
            "tag": candidate.tag, "origin": "generated",
            "band": item.band if item is not None else None,
            "dimension": candidate.dimension,
            "dir_id": dir_id, "dir_name": directory.dir_name,
            "dir_source": "web" if candidate.web_meme else "request",
            "dir_reason": "联网候选归类" if candidate.web_meme else "请求绑定目录",
            "target_type": mount.target_type,
            "confidence": confidence,
            "evidence": [e.scene_id for e in evidence],
        }, verdict)
    flush_pending()
    return tags, tag_rows, replacements, truncated


def _generalize_descriptions(spec: GenerationSpec, llm, contents, tags,
                             tag_library) -> dict:
    """小节 5.5：描述通用化——剧情味描述批量补写成通用释义，补不出就留空。"""
    names = content_names(contents)
    needs_desc = [tag for tag in tags
                  if tag.origin == "generated"
                  and not is_general(tag.candidate_description, names)]
    desc_usage: dict = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    by_name: dict[str, dict[tuple[str, str | None], list[ProducedTag]]] = {}
    for tag in needs_desc:
        key = normalize_key(tag.tag_name)
        by_name.setdefault(key, {}).setdefault((tag.tag_name, tag.dir_id), []).append(tag)
    filled = 0
    if by_name:
        client = _sample_client(spec, llm, "description", build_description_template)
        # 补写按名字回收，同名的不同目录分批发送，使释义各自使用所属目录。
        groups = (list(same_name.values()) for same_name in by_name.values())
        for index, batch in enumerate(zip_longest(*groups), 1):
            targets = [group for group in batch if group is not None]
            request = [
                {"tag": group[0].tag_name,
                 "dir": (" / ".join(tag_library.path_of(group[0].dir_id))
                         if tag_library is not None and group[0].dir_id else None)}
                for group in targets
            ]
            run_id = spec.run_id if index == 1 else f"{spec.run_id}:batch-{index:03d}"
            descriptions = fill_descriptions(client, request, names=names, run_id=run_id, usage=desc_usage)
            for group in targets:
                desc = descriptions.get(normalize_key(group[0].tag_name))
                for tag in group:
                    tag.candidate_description = desc
                if desc:
                    filled += len(group)
    descriptions_summary = {
        "needs": len(needs_desc),
        "filled": filled,
        "empty": len(needs_desc) - filled,
        "usage": desc_usage,
    }
    return descriptions_summary


def _build_report(settings: Settings, spec: GenerationSpec, llm, contents,
                  elapsed: float, modalities, frame_count: int,
                  runs: list[dict], limits: _GenerationLimits, library: list,
                  hints: list[str], dir_hint: list[dict], usage: dict,
                  judge_usage: dict, merged, verdicts: dict[str, dict],
                  tag_rows: list[dict], alignment: dict[str, Alignment],
                  replacements: list[dict], verify_trace: dict,
                  verify_usage: dict, truncated: list,
                  descriptions_summary: dict, dropped: list[dict],
                  semantic_dedup: dict,
                  judge_trace: dict | None = None,
                  directory_targets: dict | None = None,
                  clustering: dict | None = None, web_search: dict | None = None,
                  mount_review: dict | None = None) -> dict:
    """小节 6：组装审计报告（落盘由 _write_report 负责）。"""
    verdict_rows = list(verdicts.values())
    scene_limit = limits.scene_limit
    scene_request_limit = limits.scene_request_limit
    film_request_limit = limits.film_request_limit
    return {
        "version": MTG_VERSION,
        "task_id": spec.task_id,
        "asset_id": spec.asset_id,
        "model": getattr(llm, "model", None),
        "judge_model": (settings.mtg_judge_model
                        if settings.mtg_judge_enabled and not settings.use_mock_llm
                        else "mock"),
        "params": {
            "runs": len(runs),
            "max_scene_tags": scene_limit,
            "max_candidates_per_scene": scene_request_limit,
            "max_film_candidates": film_request_limit,
            "generation_batch": {"scenes": settings.mtg_scene_batch_size,
                                 "directories": settings.mtg_directory_batch_size},
            "modalities": sorted(modalities),
            "frames_per_scene": settings.mtg_frames_per_scene,
            "max_frames": settings.mtg_max_frames,
            "cluster_target": clustering["target"],
            "min_content_cluster_size": _MIN_CONTENT_CLUSTER_SIZE,
            "max_film_tags": limits.film_limit,
            "web_memes_enabled": spec.policy.web_memes_enabled is True,
            "web_memes_provider": (
                spec.policy.web_memes_provider
                if spec.policy.web_memes_enabled is True else None
            ),
            "web_exempt_from_non_content_output_caps": True,
            "max_content_tags": _MAX_CONTENT_TAGS,
            "max_content_tags_per_dir": _MAX_CONTENT_TAGS_PER_DIR,
            "judge_score_floors": {**OPEN_SCORE_FLOORS, "any_value_direction": VALUE_DIRECTION_FLOOR},
            "value_weights": {kind: [round(w, 4) for w in triple]
                              for kind, triple in settings.tag_value_weights.items()},
            "library_enabled": bool(settings.open_library_enabled),
            "library_hint_count": len(hints),
            "suspect_cosine": settings.open_library_suspect_cosine,
            "name_overlap": settings.open_library_name_overlap,
            "verify_enabled": bool(settings.open_library_verify_enabled),
            "replace_enabled": bool(settings.open_library_replace_enabled),
            "dir_hint_count": len(dir_hint),
        },
        "scenes": len(contents.content.scenes),
        "frames": frame_count,
        "runs": runs,
        "web_search": web_search or {},
        "usage": usage,
        "judge_usage": judge_usage,
        "judge_trace": judge_trace or {},
        "merged": _merged_audit_rows(merged),
        **({"clustering": clustering} if clustering is not None else {}),
        "semantic_dedup": semantic_dedup,
        "mount_review": mount_review or {},
        "verdicts": verdict_rows,
        "directory_targets": directory_targets or {},
        "directory_paths": {row["dir_id"]: row["path"] for row in dir_hint},
        "accepted": [{"tag": row["name"], "candidate": row["tag"],
                      "origin": row["origin"],
                      "dir_id": row.get("dir_id"),
                      "dir_path": row.get("dir_path"),
                      "description": row.get("description"),
                      "dir_source": row.get("dir_source"),
                      "dir_model_raw": row.get("dir_model_raw"),
                      "dir_reason": row.get("dir_reason"),
                      "confidence": row["confidence"], "band": row["band"],
                      "evidence": row["evidence"],
                      **{key: row[key] for key in ("candidate_id", "stage", "generated_dir_id",
                                                   "target_type", "target_id", "candidate_sources",
                                                   "web_memes", "merged_candidate_ids")
                         if key in row}}
                     for row in tag_rows],
        "dir_hint": [entry["dir_id"] for entry in dir_hint],
        "library": {
            "enabled": bool(library),
            "size": len(library),
            "hints": hints,
            "bands": summarize_bands(alignment),
            "align": [
                {"tag": name, "band": item.band, "reason": item.reason,
                 "matched": item.matched_name,
                 "cosine": None if item.cosine is None else round(item.cosine, 3),
                 "same_concept": item.same_concept}
                for name, item in alignment.items()
            ],
            "replacements": replacements,
            "verify_raw": verify_trace.get("raw"),
            "verify_batches": verify_trace.get("batches", []),
            "truncated": [
                {"tag": candidate.tag,
                 "band": (alignment[candidate.tag].band
                          if candidate.tag in alignment else None),
                 **_candidate_metadata(candidate)}
                for candidate, _, _ in truncated
            ],
        },
        "verify_usage": verify_usage,
        "descriptions": descriptions_summary,
        "dropped": dropped,
        "elapsed_s": round(elapsed, 1),
    }


def run_open_generation(spec: GenerationSpec, llm, embedder,
                        judge_client=None,
                        settings: Settings | None = None,
                        report_dir: Path | None = None) -> list[ProducedTag]:
    """跑一次开放生成，返回落库前的标签，并记录阶段和模型耗时。

    `report_dir`：审计报告目录（调用方传参，Task 2 参数化）——None 时
    兜底 `settings.output_root/generation/audit`（DB 任务执行路径暂无
    run 目录）；run 内调用方（评测 open / Task 6 生成 run）传
    `run_dir/audit`。
    """
    settings = settings or get_settings()
    audit_dir = (report_dir if report_dir is not None
                 else generation_audit_root(settings.output_root))
    with timing_audit(detailed=settings.open_eval_detailed_audit) as timing:
        try:
            return _run_open_generation(spec, llm, embedder, judge_client,
                                        settings, audit_dir)
        except Exception as exc:
            if not timing.get("report_written"):
                _write_report(audit_dir, spec.asset_id, {
                    "task_id": spec.task_id, "asset_id": spec.asset_id, "version": MTG_VERSION,
                    "error": f"{type(exc).__name__}: {exc}",
                })
            raise


def _run_open_generation(spec: GenerationSpec, llm, embedder, judge_client,
                         settings: Settings,
                         report_dir: Path) -> list[ProducedTag]:
    batch = spec.policy.generation_batch
    if batch is not None:
        settings = settings.model_copy(update={
            "mtg_scene_batch_size": batch.scenes,
            "mtg_directory_batch_size": batch.directories,
        })
    started = time.monotonic()
    contents = spec.content

    # 输入模态（默认三种全开）。消融实验只改这一项，其余参数一律不动——
    # 见 `eval/ablation.py` 的纪律说明。
    modalities = settings.mtg_modality_set
    frames = (timed_stage(
        "frames", keyframes_mod.plan_scene_frames, contents, spec.asset_dir,
        per_scene=settings.mtg_frames_per_scene,
        max_frames=settings.mtg_max_frames,
    ) if "video" in modalities else {})
    spec.frames_by_scene = frames
    if modalities == {"video"} and not frames:
        raise ValueError("仅选择关键帧模态，但影片没有可用关键帧")
    frame_count = sum(len(v) for v in frames.values())
    usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    tag_library = spec.library
    expandable_dirs = tag_library.open_generation_dirs(spec.policy.dir_ids) if tag_library else []
    limits = _plan_generation_limits(contents)
    skipped_reason = None
    if not expandable_dirs:
        skipped_reason = "所选范围内没有开放生成目录"
    elif limits is None:
        skipped_reason = "没有可供生成的场景"
    if skipped_reason is not None:
        _write_report(report_dir, spec.asset_id, {
            "task_id": spec.task_id,
            "asset_id": spec.asset_id,
            "version": MTG_VERSION,
            "skipped_reason": skipped_reason,
            "elapsed_s": round(time.monotonic() - started, 1),
        })
        return []

    # ---- 0. 标签库：给模型看的"已有标签"清单（只读，绝不写库）----
    library, hints = timed_stage("library_context", _load_library_context,
                                 settings, spec, embedder, contents)
    directories = _directory_entries(tag_library, expandable_dirs)
    dir_hint = sorted(directories, key=lambda item: (item["path"], item["dir_id"]))
    scene_client = _sample_client(
        spec, llm, "generation_scene", partial(build_generation_template, "scene"))
    film_client = _sample_client(
        spec, llm, "generation_film", partial(build_generation_template, "film"))
    web = start_web_search(settings, contents, dir_hint, llm,
                           enabled=spec.policy.web_memes_enabled is True,
                           provider=spec.policy.web_memes_provider)
    try:
        runs, merged = timed_stage(
            "generation", generate_directory_candidates, scene_client, film_client, contents, frames, modalities, directories=dir_hint,
            hints=hints, run_id=spec.run_id, usage=usage,
            scene_batch_size=settings.mtg_scene_batch_size,
            directory_batch_size=settings.mtg_directory_batch_size)
    except BaseException:
        if web.future is not None:
            web.future.cancel()
        raise
    merged.extend(timed_stage("web_wait", web.collect))
    if detailed_audit_enabled():
        audit_stage("generation", count=len(merged))
    directory_targets = {candidate.candidate_id: [candidate.dir_raw] for candidate in merged}

    # ---- 3. judge ----
    judge_trace: dict = {}
    frame_parts = film_frame_parts(contents, frames)
    verdicts, judge_usage = _judge_merged_candidates(
        settings, spec, llm, judge_client, contents, merged, modalities,
        usage, frame_count, started, frame_parts, trace=judge_trace,
        directory_entries=directories, directory_targets=directory_targets, runs=runs,
        web_search=web.audit, report_dir=report_dir)
    if detailed_audit_enabled():
        audit_stage("judge", verdicts=verdicts, count=len(verdicts))

    # ---- 4. 过滤 + 证据 + 目录匹配 ----
    accepted, dropped = timed_stage(
        "filter", _filter_candidates, settings, contents, verdicts, merged, scoring_scene_ids(contents, modalities, frame_parts))
    _audit_accepted("filter", accepted)

    accepted, clustering, candidate_vectors = timed_stage(
        "clustering", cluster_scene_candidates, accepted, embedder, scene_count=len(contents.content.scenes),
        directory_count=len(directories))
    _audit_accepted("clustering", accepted)
    cluster_sizes = {cluster["representative"]: len(cluster["members"])
                     for cluster in clustering["clusters"]}
    accepted, semantic_dedup = timed_stage(
        "semantic_dedup", _deduplicate_candidates, settings, spec, llm, accepted, dropped)
    _audit_accepted("semantic_dedup", accepted)
    alignment, verify_usage, verify_trace = timed_stage(
        "library_alignment", _align_and_verify_candidates, settings, spec, llm, embedder, library, accepted, candidate_vectors=candidate_vectors)
    plans = {candidate.tag: _plan(alignment, settings, candidate)
             for candidate, _, _ in accepted}
    mount_review_audit = {"calls": [], "decisions": [],
                          "usage": {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}}
    if settings.use_mock_llm:
        from tagplatform.capabilities.llm import make_llm_client
        # 测试可以单独替换生成或 Judge 客户端，挂载复核仍使用自己的 Mock 协议。
        mount_client = make_llm_client(settings)
    else:
        mount_client = _make_stage_client(settings, llm, temperature=0.0)
    mount_reviewer = partial(review_film_mounts, mount_client,
                             render_content(contents, modalities=modalities), frame_parts)
    tags, tag_rows, replacements, truncated = timed_stage(
        "mount", _assign_tag_dirs, spec, contents, library, tag_library, accepted, plans,
        alignment, dropped,
        stage_limits=limits, cluster_sizes=cluster_sizes, mount_reviewer=mount_reviewer,
        mount_review_audit=mount_review_audit,
    )
    if detailed_audit_enabled():
        audit_stage("mount", count=len(tag_rows), tags=[dict(row) for row in tag_rows])

    # ---- 5.5 描述通用化 ----
    # 生成侧只天然知道"本片哪里有依据"（reason），而库里要的是"这个词是什么"
    # 的通用释义。模型照提示给了 desc 就直接用；没给或写得像剧情（含片名/
    # 人名/场景/“本片”）的，这里批量补写一次；补不出来就留空——宁可没有描述，
    # 也不把某一部片的剧情当标签释义落库。
    descriptions_summary = timed_stage(
        "description", _generalize_descriptions, spec, llm, contents, tags, tag_library)

    for tag, row in zip(tags, tag_rows, strict=True):
        definition = tag_library.tag(tag.tag_id) if tag.tag_id else None
        row["description"] = definition.description if definition else tag.candidate_description
        row["dir_path"] = "/".join(tag_library.path_of(tag.dir_id)) if tag.dir_id else None

    # ---- 6. 审计落盘 ----
    elapsed = time.monotonic() - started
    report = _build_report(settings, spec, llm, contents, elapsed, modalities,
                           frame_count, runs, limits, library, hints, dir_hint,
                           usage, judge_usage, merged, verdicts, tag_rows,
                           alignment, replacements, verify_trace, verify_usage,
                           truncated, descriptions_summary, dropped, semantic_dedup,
                           judge_trace=judge_trace, directory_targets=directory_targets,
                           clustering=clustering, web_search=web.audit,
                           mount_review=mount_review_audit)
    _write_report(report_dir, spec.asset_id, report)
    logger.info("mtg 完成：%d 轮 / %d 帧 / 合并 %d / 接受 %d / %.1fs",
                len(runs), frame_count, len(merged), len(tags), elapsed)
    return tags


def _write_report(report_dir: Path, stem: str, report: dict) -> None:
    """审计报告落盘（`report_dir/<stem>.json`）；写失败只告警，不影响生成结果。

    stem 取 spec 的**资产维度**值（Task 7 控制者裁决：mtg 审计按 tt 分
    文件——生成 run 里 spec.task_id 是 run_id，多资产共用一个 run 目录
    时按 task_id 命名会逐资产互相覆盖；评测侧 task_id == asset_id == tt，
    命名不变）。report_dir 经调用方传参（数据层重构 Task 2）：run 内 =
    `run_dir/audit`（评测 open 的 per-run 重定向、生成 run 的逐资产审计）；
    无 run 目录时由 run_open_generation 兜底 `output_root/generation/audit`。
    """
    timing = current_timing()
    if timing is not None:
        timing["report_written"] = True
        report["timing"] = {key: value for key, value in timing.items()
                            if key != "report_written"}
    try:
        target = Path(report_dir)
        target.mkdir(parents=True, exist_ok=True)
        (target / f"{stem}.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:  # 磁盘问题不该让任务失败
        logger.warning("审计报告写入失败 %s：%s", stem, exc)
