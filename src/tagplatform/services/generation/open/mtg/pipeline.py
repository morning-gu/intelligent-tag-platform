"""开放生成流水线：逐场逐目录 → 全片逐目录 → Judge 过滤 → 聚类、对齐与取额。

生成阶段来源和目录适用范围分别控制候选配额与最终挂载。每任务写一份审计 JSON，
记录请求、候选、Judge 判决、聚类、库内对齐和淘汰原因。生产执行器负责实际入库。
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, replace
from functools import partial
from itertools import zip_longest
from pathlib import Path

from sqlalchemy.orm import Session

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
from tagplatform.services.generation.open.mtg.normalization import normalize_key
from tagplatform.services.generation.open.mtg.prompt_samples import SampledPromptClient
from tagplatform.services.generation.open.mtg.prompts import (
    build_generation_template, judge_entry_rows,
)
from tagplatform.services.generation.open.mtg.verdicts import (
    VERDICT_FLOORS,
    verdict_pass,
)
from tagplatform.services.generation.open.mtg.verify import build_verify_template, verify_pairs
from tagplatform.services.tags.library import (
    library_index,
)
from tagplatform.services.tags.mounting import resolve_mount
from tagplatform.services.tags.value_scoring import (
    VALUE_DIRECTIONS, format_score, normalize_tag_kind,
)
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
# v15 = judge 接统一判决引擎（评审归一）：提示/解析/证据核验与开放评测同源，
#       过滤段改 verdict_pass 复算，压分淘汰给专属原因（verify_fail 映射）。
MTG_VERSION = "mtg-v15-unified-verdict"

# 单条证据保留的场景数（审核卡展示用，多了没意义）
_MAX_EVIDENCE = 3

# judge 三维分数的保留阈值收敛到 mtg.verdicts.VERDICT_FLOORS（评审归一 Task 1，
# 与开放评测报告同源）：relevance ≥3、semantics ≥3（已融合目录匹配度与释义
# 一致性）、value ≥2.0（三方向按标签种类权重加权聚合分）。null 分按未过线
# 处理，绝不猜分放行。

# 小节 4 过滤段（judge 判决 + 证据把关）的淘汰原因常量：审计读侧
# （open_report 的数量漏斗）据 is_filter_stage_drop 把"过滤段淘汰"与
# "目录归属段淘汰"分开——改文案必须同步分类函数，否则漏斗推导失真。
_DROP_NO_VERDICT = "judge 未返回判决"
# 历史审计兼容（旧版目录契合独立硬闸与置信度硬过滤已移除，仅保留供漏斗统计读取历史审计）
_DROP_DIR_MISMATCH = "标签含义不属于目标目录"
_DROP_DIR_UNJUDGED = "judge 缺少有效目录判决"
_DROP_SCORE_BELOW = "judge 评分未过线"
_DROP_CONFIDENCE_BELOW = "judge 判定把握"
_DROP_NO_EVIDENCE = "无有效场景证据"
_DROP_SINGLE_SCENE = "全片级但只有单场支撑"
# 引擎证据核验压分（verify_fail=="quote"）的专属原因：高 relevance 分给不出
# 逐字摘录，等同没依据——单独成档让审计能区分"没引原文"与"分确实低"。
_DROP_QUOTE_FAIL = "高相关分无逐字摘录支撑"


def is_filter_stage_drop(why: str) -> bool:
    """审计 dropped.why 是否属于小节 4 过滤段（judge + 证据把关）。

    评分/把握度两类原因带动态后缀（具体分值），按前缀匹配；其余定值原因
    （未判 / 目录契合未通过 / 无证据 / 单场支撑 / 无逐字摘录）是定值文案，
    精确匹配。目录归属段的淘汰原因（无可归属目录等）不在此列——它们发生
    在排序配额之后，不影响 judge 通过数。
    """
    return (why in (_DROP_NO_VERDICT, _DROP_DIR_MISMATCH, _DROP_DIR_UNJUDGED,
                    _DROP_NO_EVIDENCE, _DROP_SINGLE_SCENE, _DROP_QUOTE_FAIL)
            or why.startswith((_DROP_SCORE_BELOW, _DROP_CONFIDENCE_BELOW)))


# 证据核验（quote 逐字 + 场景计数压分）已内建到 mtg.verdicts.finalize_verdict，
# 由 judge 经统一引擎执行——过滤段只消费 verify_fail 标注与 verdict_pass 复算
# 结果，不再保留引用核对的工具副本。


def _make_stage_client(settings: Settings, llm, *, temperature: float,
                       max_tokens: int | None = None):
    """judge / verify 阶段客户端工厂（原两函数 85% 相同，参数化合并）。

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
    """候选 → 证据列表：judge 引用优先，回退生成侧场景，只保留真实场景。

    judge 给了场景就只用它（那是"它凭什么判支持"的依据）；judge 没给场景
    时才回退生成侧的场景并集——不把两边混在一起，避免证据卡里出现
    与判定无关的场景。
    """
    verdict_scenes = [s for s in (verdict or {}).get("scenes") or []
                      if s in scene_index
                      and (candidate.scope != "scene" or s in candidate.scenes)]
    source = verdict_scenes or [s for s in candidate.scenes if s in scene_index]
    evidence: list[Evidence] = []
    seen: set[str] = set()
    for scene_id in source:
        if scene_id in seen:
            continue
        seen.add(scene_id)
        scene = scene_index[scene_id]
        evidence.append(Evidence(
            scene_id=scene_id,
            start_ms=scene.time_range.start_ms,
            end_ms=scene.time_range.end_ms,
            description=(scene.description or "")[:120],
        ))
        if len(evidence) >= _MAX_EVIDENCE:
            break
    return evidence


def _sample_client(spec: GenerationSpec, client, stage, template):
    """按 stage 包装采样客户端（prompt_samples 开启时记录提示样本）。"""
    if spec.prompt_samples is None:
        return client
    return SampledPromptClient(client, spec.prompt_samples, stage, template)


def _load_library_context(settings: Settings, spec: GenerationSpec, embedder,
                          contents) -> tuple[object | None, list, list[str]]:
    """读取任务范围内的标签目录、已有标签索引和生成提示。"""
    tag_library = spec.library
    if not settings.open_library_enabled or tag_library is None:
        return tag_library, [], []
    library = library_index(tag_library, embedder, spec.policy.dir_ids)
    hints = (recall_library_hints(library, embedder, contents, settings.open_library_hint_count)
             if library and settings.open_library_hint_enabled else [])
    return tag_library, library, hints


@dataclass
class _GenerationLimits:
    """任务、阶段和单次请求的配额。"""
    total_limit: int
    scene_limit: int
    film_limit: int
    scene_request_limit: int
    film_request_limit: int


def _plan_generation_limits(spec: GenerationSpec, contents) -> _GenerationLimits | None:
    """按策略上限计算逐场/全片两级配额；无可产出时返回 None。"""
    scenes = contents.content.scenes
    if not scenes or spec.policy.max_tags <= 0:
        return None
    scene_limit = min(10, len(scenes) * 2)
    film_limit = FILM_REQUEST_LIMIT if len(scenes) >= 2 else 0
    total_limit = min(spec.policy.max_tags, scene_limit + film_limit)
    return _GenerationLimits(total_limit=total_limit, scene_limit=scene_limit,
                             film_limit=film_limit, scene_request_limit=SCENE_REQUEST_LIMIT,
                             film_request_limit=film_limit)


def _candidate_metadata(candidate: MergedCandidate) -> dict:
    if candidate.candidate_id is None:
        return {}
    return {"candidate_id": candidate.candidate_id,
            "stage": 1 if candidate.scope == "scene" else 2,
            "generated_dir_id": candidate.dir_raw}


def _merged_audit_rows(merged) -> list[dict]:
    return [{"tag": item.tag, "aliases": list(item.aliases), "runs": item.runs,
             "dimension": item.dimension, "scope": item.scope,
             **({"scenes": list(item.scenes)} if item.candidate_id else {}),
             **_candidate_metadata(item)}
            for item in merged]


def _audit_verdict_rows(verdicts: dict[str, dict], merged) -> list[dict]:
    """verdicts 终判 → 审计扁平行（键族与前端 JudgeVerdictRow / open_report 对齐）。

    终判嵌套形状（finalize_verdict v2 输出）投影成扁平行：数值键
    relevance/semantics/value/value_scores 保留（`open_report._judge_score_summary`
    与前端按裸数消费，不破）；relevance_reason/semantics_reason/value_reasons/
    reason/tag_kind 直通。复判 Task 2 起 quote/scenes/confidence/verify_fail
    随证据核验层退役——审计行仍投影这些键但恒空值（历史读侧兼容；Task 5
    过滤段收窄）。tag 与 candidate_id 按送审候选回填（终判本身不含标识字段）。
    """
    meta = {candidate.candidate_id or normalize_key(candidate.tag): candidate
            for candidate in merged}
    rows = []
    for key, verdict in verdicts.items():
        candidate = meta.get(key)
        value = verdict["value"]
        rows.append({
            "tag": candidate.tag if candidate else key,
            **({"candidate_id": candidate.candidate_id}
               if candidate is not None and candidate.candidate_id else {}),
            "relevance": verdict["relevance"]["score"],
            "semantics": verdict["semantics"]["score"],
            "value": value["score"],
            "value_scores": {direction: value["dimensions"][direction]["score"]
                             for direction in VALUE_DIRECTIONS},
            "tag_kind": value["tag_kind"],
            "relevance_reason": verdict["relevance"]["reason"],
            "semantics_reason": verdict["semantics"]["reason"],
            "value_reasons": value["reason"],
            "confidence": verdict.get("confidence"),
            "quote": verdict.get("quote", ""),
            "reason": verdict["reason"],
            "verify_fail": verdict.get("verify_fail"),
            "scenes": verdict.get("scenes", []),
        })
    return rows


def _judge_merged_candidates(settings: Settings, spec: GenerationSpec, llm,
                             judge_client, contents, merged, modalities,
                             usage: dict, frame_count: int, started: float,
                             *, trace: dict | None = None,
                             directory_entries: list[dict], directory_targets: dict,
                             runs: list[dict],
                             ) -> tuple[dict[str, dict], dict, list[dict]]:
    """小节 3：judge 逐条判内容支持度；失败也留审计现场后原样抛出。

    trace 收 judge 逐次原始响应与解析错误，成功/失败两条路径都落进审计。
    另返回 judge_payload = 送审候选的统一条目表全集（judge_entry_rows 投影，
    复判 Task 4：审计落盘，复判侧 Task 7/8 据它重建与 judge 同构的输入）。
    """
    verdicts: dict[str, dict] = {}
    judge_usage: dict = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    judge_payload: list[dict] = []
    if settings.mtg_judge_enabled and merged:
        client = _sample_client(
            spec, judge_client or _make_judge_client(settings, llm), "judge",
            build_judge_template)
        dir_scopes = {entry["dir_id"]: entry.get("scope") for entry in directory_entries}
        payload = [
            {"tag": m.tag, "desc": m.desc, "dimension": m.dimension,
             "scope": "excerpt" if m.candidate_id and m.scope == "scene" else m.scope,
             "tag_kind": normalize_tag_kind(dir_scopes.get(m.dir_raw)),
             "reason": m.reason, "scenes": list(m.scenes),
             "dir_ids": directory_targets.get(m.candidate_id or m.tag, []),
             **({"candidate_id": m.candidate_id} if m.candidate_id else {})}
            for m in merged
        ]
        try:
            verdicts = judge_candidates(client, contents, payload,
                                        run_id=spec.run_id, usage=judge_usage,
                                        include_dialogue="dialogue" in modalities and "script" in modalities,
                                        trace=trace, dirs=directory_entries,
                                        value_weights=settings.tag_value_weights)
            judge_payload = judge_entry_rows(payload, directory_entries)
        except Exception as exc:  # noqa: BLE001 —— 失败也要留审计现场
            _write_report(settings, spec.task_id, {
                "version": MTG_VERSION,
                "task_id": spec.task_id,
                "asset_id": spec.asset_id,
                "error": f"{type(exc).__name__}: {exc}",
                "scenes": len(contents.content.scenes),
                "frames": frame_count,
                "runs": runs,
                "usage": usage,
                "judge_usage": judge_usage,
                "judge_trace": trace or {},
                "merged": _merged_audit_rows(merged),
                "directory_targets": directory_targets,
                "elapsed_s": round(time.monotonic() - started, 1),
            })
            raise
    return verdicts, judge_usage, judge_payload


def _is_numeric_score(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _below_floor_notes(verdict: dict) -> list[str]:
    """未过线轴的审计标注：None 轴标「无法判断」，数值轴给分值与楼层。"""
    notes = []
    for axis in ("relevance", "semantics"):
        score = verdict[axis]["score"]
        if score is None:
            notes.append(f"{axis}=无法判断")
        elif not _is_numeric_score(score) or score < VERDICT_FLOORS[axis]:
            notes.append(f"{axis}={format_score(score)} < {VERDICT_FLOORS[axis]}")
    value = verdict["value"]["score"]
    if value is None:
        notes.append("value=无法判断")
    elif not _is_numeric_score(value) or value < VERDICT_FLOORS["value"]:
        notes.append(f"value={format_score(value)} < {VERDICT_FLOORS['value']}")
    return notes


def _filter_candidates(settings: Settings, contents, verdicts: dict[str, dict],
                       merged) -> tuple[list, list[dict]]:
    """小节 4：过滤 + 证据（judge 三维分与场景证据逐条把关，目录匹配已融合进 semantics）。

    verdicts 为引擎终判（finalize_verdict 输出）：证据核验（quote 逐字 +
    场景计数）已在引擎内建并把不过核验的 relevance 压 1 + verify_fail 标注，
    这里把 verify_fail 映射成专属淘汰原因（压分优先专属原因，不吞成"未过
    线"），未压分的低分经 verdict_pass 复算（None=无法判断 同淘汰）。
    """
    scene_index = {scene.scene_id: scene for scene in contents.content.scenes}
    accepted: list[tuple[MergedCandidate, dict | None, list[Evidence]]] = []
    dropped: list[dict] = []
    for candidate in merged:
        verdict = verdicts.get(candidate.candidate_id or normalize_key(candidate.tag))
        audit = {"tag": candidate.tag, **_candidate_metadata(candidate)}
        if settings.mtg_judge_enabled:
            if verdict is None:
                dropped.append({**audit, "why": _DROP_NO_VERDICT})
                continue
            verify_fail = verdict.get("verify_fail")
            if verify_fail == "quote":
                dropped.append({**audit, "why": _DROP_QUOTE_FAIL})
                continue
            if verify_fail == "scenes":
                # 引擎核验只在引用场景不达下限（film<2 / scene<1）时压分：
                # scenes 空 = 全无有效证据；film 非空 = 只剩单场。
                if verdict.get("scenes") and candidate.scope == "film":
                    dropped.append({**audit, "why": _DROP_SINGLE_SCENE})
                else:
                    dropped.append({**audit, "why": _DROP_NO_EVIDENCE})
                continue
            if not verdict_pass(verdict["relevance"]["score"],
                                verdict["semantics"]["score"],
                                verdict["value"]["score"]):
                dropped.append({**audit, "why": _DROP_SCORE_BELOW
                                + "（" + "；".join(_below_floor_notes(verdict)) + "）"})
                continue
        evidence = _evidence_for(candidate, verdict, scene_index)
        if not evidence:
            dropped.append({**audit, "why": _DROP_NO_EVIDENCE})
            continue
        # 层级约束（只用于把关，不落库）：全片级必须有两个以上场景支撑，
        # 单场支撑的"全片级"标签一律不进队列——它本质是场景级措辞被写大了
        if candidate.scope == "film" and len(evidence) < 2:
            dropped.append({**audit, "why": _DROP_SINGLE_SCENE})
            continue
        accepted.append((candidate, verdict, evidence))
    return accepted, dropped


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


def _rank_by_value_and_similarity(alignment: dict[str, Alignment], row) -> tuple[float, float]:
    candidate, verdict, _ = row
    value_block = (verdict or {}).get("value")
    value = value_block.get("score") if isinstance(value_block, dict) else None
    aligned = alignment.get(candidate.tag)
    if aligned is None:
        similarity = 0.0
    elif aligned.band == BAND_DUPLICATE:
        # 精确同名即已存在库内：无论库侧带描述向量的余弦多高，同价值下均排在库外新词之后
        similarity = 1.0
    else:
        similarity = aligned.cosine if aligned.cosine is not None else 0.0
    return (-(float(value) if _is_numeric_score(value) else 0.0), similarity)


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


def _assign_tag_dirs(spec: GenerationSpec, contents, library: list,
                     tag_library, accepted: list, plans: dict, dropped: list[dict],
                     *, stage_limits: _GenerationLimits,
                     ) -> tuple[list[ProducedTag], list[dict], list[dict], list]:
    """解析挂载。逐目录生成仅对成功挂载且唯一的结果消耗阶段配额。"""
    tags: list[ProducedTag] = []
    tag_rows: list[dict] = []
    per_dir_count: dict[str, int] = {}
    replacements: list[dict] = []
    truncated = []
    occupied = set()
    per_stage_count = {"scene": 0, "film": 0}

    def add_output(candidate: MergedCandidate, tag: ProducedTag, row: dict) -> bool:
        metadata = _candidate_metadata(candidate)
        # 对应 pre_asset_tag 的库内标签和待审新词唯一索引。
        key = (tag.target_type, tag.target_id, tag.origin, tag.tag_id or tag.tag_name)
        if key in occupied:
            dropped.append({"tag": candidate.tag, **metadata,
                            "why": "同一挂载点已有本次产出的相同标签"})
            return False
        occupied.add(key)
        per_stage_count[tag.level] += 1
        tags.append(tag)
        tag_rows.append({**row, **metadata, "name": tag.tag_name, "target_id": tag.target_id})
        return True

    for candidate, verdict, evidence in accepted:
        audit = {"tag": candidate.tag, **_candidate_metadata(candidate)}
        stage_limit = stage_limits.scene_limit if candidate.scope == "scene" else stage_limits.film_limit
        if len(tags) >= stage_limits.total_limit or per_stage_count[candidate.scope] >= stage_limit:
            truncated.append((candidate, verdict, evidence))
            continue
        # 复判 v2：终判不再携带 confidence（键退役）→ 产出恒 None；
        # judge 未评（judge 关闭）仍走 0.8 缺省。
        confidence = verdict.get("confidence") if verdict else 0.8
        # 层级随合并结果落库：film 需≥2 场景支撑（上游已校验），scene 为
        # 个别场景特征；scope 缺失（旧数据/解析失败）按 film 兜底
        level = candidate.scope if candidate.scope in ("film", "scene") else "film"
        item, is_replace = plans.get(candidate.tag, (None, False))
        if is_replace and item is not None:
            matched = next((tag for tag in library
                            if tag.tag_id == item.matched_tag_id), None)
            mount = resolve_mount(matched.scope if matched else "content",
                                  spec.asset_id, contents, evidence)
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
                alias_name=(candidate.tag
                            if item.band == BAND_SUSPECT
                            and candidate.tag != (item.matched_name or "") else None),
            )
            added = add_output(candidate, tag, {
                "tag": candidate.tag, "origin": "catalog", "band": item.band,
                "dimension": None, "dir_id": tag.dir_id, "dir_source": "library",
                "target_type": mount.target_type, "confidence": confidence,
                "evidence": [e.scene_id for e in evidence],
            })
            if added and item.band == BAND_SUSPECT:
                replacements.append({
                    **audit, "generated": candidate.tag, "library": item.matched_name,
                    "tag_id": item.matched_tag_id,
                    "cosine": None if item.cosine is None else round(item.cosine, 3),
                    "reason": item.reason,
                })
            continue

        if not spec.policy.allow_new_tags:
            dropped.append({**audit, "why": "策略禁止产出新词"})
            continue
        if tag_library is None:
            dropped.append({**audit, "why": "标签库不可用，新词无处归属"})
            continue
        directory = tag_library.directory(candidate.dir_raw) if candidate.candidate_id else None
        if directory is None:
            dropped.append({**audit, "why": "无可归属目录"})
            continue
        dir_id = directory.dir_id
        if (spec.policy.max_tags_per_dir
                and per_dir_count.get(dir_id, 0) >= spec.policy.max_tags_per_dir):
            dropped.append({**audit, "why": f"目录「{directory.dir_name}」已达产出上限"})
            continue
        scope = tag_library.scope_of(dir_id)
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
        )
        added = add_output(candidate, tag, {
            "tag": candidate.tag, "origin": "generated",
            "band": item.band if item is not None else None,
            "dimension": candidate.dimension,
            "dir_id": dir_id, "dir_name": directory.dir_name,
            "dir_source": "request", "dir_reason": "请求绑定目录",
            "target_type": mount.target_type,
            "confidence": confidence,
            "evidence": [e.scene_id for e in evidence],
        })
        if added:
            per_dir_count[dir_id] = per_dir_count.get(dir_id, 0) + 1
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
                  judge_trace: dict | None = None,
                  directory_targets: dict | None = None,
                  clustering: dict | None = None,
                  judge_payload: list[dict] | None = None) -> dict:
    """小节 6：组装审计报告（落盘由 _write_report 负责）。"""
    verdict_rows = _audit_verdict_rows(verdicts, merged)
    total_limit = limits.total_limit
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
            "max_total_tags": total_limit,
            "max_scene_tags": scene_limit,
            "max_candidates_per_scene": scene_request_limit,
            "max_film_candidates": film_request_limit,
            "modalities": sorted(modalities),
            "frames_per_scene": settings.mtg_frames_per_scene,
            "max_frames": settings.mtg_max_frames,
            "cluster_target": clustering["target"],
            "max_film_tags": limits.film_limit,
            "judge_score_floors": dict(VERDICT_FLOORS),
            "value_weights": {kind: [round(w, 4) for w in triple]
                              for kind, triple in settings.tag_value_weights.items()},
            "max_final_tags": total_limit,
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
        "usage": usage,
        "judge_usage": judge_usage,
        "judge_trace": judge_trace or {},
        "merged": _merged_audit_rows(merged),
        **({"clustering": clustering} if clustering is not None else {}),
        "verdicts": verdict_rows,
        # 复判 Task 4：送审条目表全集原样落盘（9 字段条目，无 reason）——
        # 复判侧（open_service/open_report）据它重建与 judge 同构的 B 输入。
        "judge_payload": judge_payload or [],
        "directory_targets": directory_targets or {},
        "accepted": [{"tag": row["name"], "candidate": row["tag"],
                      "origin": row["origin"],
                      "dir_id": row.get("dir_id"),
                      "dir_source": row.get("dir_source"),
                      "dir_model_raw": row.get("dir_model_raw"),
                      "dir_reason": row.get("dir_reason"),
                      "confidence": row["confidence"], "band": row["band"],
                      "evidence": row["evidence"],
                      **{key: row[key] for key in ("candidate_id", "stage", "generated_dir_id",
                                                   "target_type", "target_id")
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


def run_open_generation(spec: GenerationSpec, session: Session, llm, embedder,
                        judge_client=None,
                        settings: Settings | None = None) -> list[ProducedTag]:
    """跑一次开放式生成，返回落库前的 ProducedTag 列表（不写库）。

    `settings` 传 run 级副本（开放评测用：文本模态 + 重定向审计目录）；
    None 时回落进程级 `get_settings()`，生产执行器不传参，行为不变。
    """
    settings = settings or get_settings()
    started = time.monotonic()
    contents = spec.content

    # 输入模态（默认三种全开）。消融实验只改这一项，其余参数一律不动——
    # 见 `eval/ablation.py` 的纪律说明。
    modalities = settings.mtg_modality_set
    frames = (keyframes_mod.plan_scene_frames(
        contents, settings.dataset_root,
        per_scene=settings.mtg_frames_per_scene,
        max_frames=settings.mtg_max_frames,
        movie_asset_root=settings.movie_asset_root,
        extra_roots=settings.movie_asset_extra_roots,
    ) if "video" in modalities else {})
    spec.frames_by_scene = frames
    frame_count = sum(len(v) for v in frames.values())
    usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    # ---- 0. 标签库：给模型看的"已有标签"清单（只读，绝不写库）----
    tag_library, library, hints = _load_library_context(settings, spec, embedder, contents)

    expandable_dirs = tag_library.new_tag_dirs(spec.policy.dir_ids) if tag_library else []
    if not spec.policy.allow_new_tags or not expandable_dirs:
        return []
    limits = _plan_generation_limits(spec, contents)
    if limits is None:
        return []
    directories = _directory_entries(tag_library, expandable_dirs)
    dir_hint = sorted(directories, key=lambda item: (item["path"], item["dir_id"]))
    scene_client = _sample_client(
        spec, llm, "generation_scene", partial(build_generation_template, "scene"))
    film_client = _sample_client(
        spec, llm, "generation_film", partial(build_generation_template, "film"))
    runs, merged = generate_directory_candidates(
        scene_client, film_client, contents, frames, modalities, directories=dir_hint,
        hints=hints, run_id=spec.run_id, usage=usage)
    directory_targets = {candidate.candidate_id: [candidate.dir_raw] for candidate in merged}

    # ---- 3. judge ----
    judge_trace: dict = {}
    verdicts, judge_usage, judge_payload = _judge_merged_candidates(
        settings, spec, llm, judge_client, contents, merged, modalities,
        usage, frame_count, started, trace=judge_trace,
        directory_entries=directories, directory_targets=directory_targets, runs=runs)

    # ---- 4. 过滤 + 证据 + 目录匹配 ----
    accepted, dropped = _filter_candidates(settings, contents, verdicts, merged)

    accepted, clustering, candidate_vectors = cluster_scene_candidates(
        accepted, embedder, scene_count=len(contents.content.scenes),
        directory_count=len(directories))
    alignment, verify_usage, verify_trace = _align_and_verify_candidates(
        settings, spec, llm, embedder, library, accepted, candidate_vectors=candidate_vectors)
    rank = partial(_rank_by_value_and_similarity, alignment)
    accepted = (sorted((row for row in accepted if row[0].scope == "film"), key=rank)
                + sorted((row for row in accepted if row[0].scope == "scene"), key=rank))
    plans = {candidate.tag: _plan(alignment, settings, candidate)
             for candidate, _, _ in accepted}
    tags, tag_rows, replacements, truncated = _assign_tag_dirs(
        spec, contents, library, tag_library, accepted, plans, dropped,
        stage_limits=limits,
    )

    # ---- 5.5 描述通用化 ----
    # 生成侧只天然知道"本片哪里有依据"（reason），而库里要的是"这个词是什么"
    # 的通用释义。模型照提示给了 desc 就直接用；没给或写得像剧情（含片名/
    # 人名/场景/“本片”）的，这里批量补写一次；补不出来就留空——宁可没有描述，
    # 也不把某一部片的剧情当标签释义落库。
    descriptions_summary = _generalize_descriptions(spec, llm, contents, tags,
                                                    tag_library)

    # ---- 6. 审计落盘 ----
    elapsed = time.monotonic() - started
    report = _build_report(settings, spec, llm, contents, elapsed, modalities,
                           frame_count, runs, limits, library, hints, dir_hint,
                           usage, judge_usage, merged, verdicts, tag_rows,
                           alignment, replacements, verify_trace, verify_usage,
                           truncated, descriptions_summary, dropped,
                           judge_trace=judge_trace, directory_targets=directory_targets,
                           clustering=clustering, judge_payload=judge_payload)
    _write_report(settings, spec.task_id, report)
    logger.info("mtg 完成：%d 轮 / %d 帧 / 合并 %d / 接受 %d / %.1fs",
                len(runs), frame_count, len(merged), len(tags), elapsed)
    return tags


def _write_report(settings: Settings, task_id: str, report: dict) -> None:
    """审计报告落盘；写失败只告警，不影响生成结果。"""
    try:
        target = Path(settings.mtg_report_dir)
        target.mkdir(parents=True, exist_ok=True)
        (target / f"{task_id}.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:  # 磁盘问题不该让任务失败
        logger.warning("审计报告写入失败 %s：%s", task_id, exc)
