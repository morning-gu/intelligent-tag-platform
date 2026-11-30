"""judge 审核：按统一三维评分标准逐候选评分（复判 Task 3/4 接统一条目表请求）。

候选经 `mtg.prompts.judge_entry_rows` 投影成统一条目表后交
`mtg.verdicts.run_verdicts` 统一批编排：固定 20 条一批、漏判（含整批格式
失败）带共享重试提示补试一轮、预算 2n+2。解析（parse_verdicts）与 value
聚合终判（finalize_verdict）全部由引擎承载，本模块不再保留私有解析/映射/
复核逻辑——judge 与开放评测评审共用同一请求模板（VERDICT_TEMPLATE）、
同一解析器、同一终判与同一批循环，两侧分歧只剩策略参数（judge：分批 20、
漏判重试一轮、名称兜底开）。条目表 level/tag_kind 解析与 VerdictTarget
同源（都出自 judge_entry_rows 投影），提示词口径 = 聚合权重口径。

返回 {key: 终判}：key = candidate_id 或归一化标签名，值为 finalize_verdict
v2 输出（relevance/semantics {"score","reason"}、value 聚合块、reason——
quote/scenes/confidence/verify_fail 已随证据核验层退役）。漏判候选不在返回
值也不抛错——上层 `_filter_candidates` 按未返回淘汰；零判决时抛 JudgeError
（任务置 failed）。

trace 由引擎写统一键族（batches/errors/salvaged，见 run_verdicts docstring），
与 legacy 的 raw 列表不同——审计读侧按新键族消费（逐批原始响应与漏判可还原）。

judge 客户端与生成客户端分离：生成用 qwen3.7-plus，judge 用
`settings.mtg_judge_model`（deepseek-v4.1-flash），temperature=0。
"""
from __future__ import annotations

import logging
from collections.abc import Mapping

from tagplatform.capabilities.prompts.mtg import JUDGE_RETRY_HINT
from tagplatform.services.generation.open.mtg.normalization import normalize_key
from tagplatform.services.generation.open.mtg.prompts import (
    judge_entry_rows, render_verdict_request, render_content,
)
from tagplatform.services.generation.open.mtg.verdicts import (
    VerdictPolicy, VerdictTarget, run_verdicts,
)
from tagplatform.schemas import ContentJSON


logger = logging.getLogger(__name__)

_MAX_BATCH_SIZE = 20


def build_judge_template() -> dict:
    """judge 阶段提示样本模板（PromptSampleBatch 采集用）——统一条目表请求形状。"""
    entries = [{
        "id": "{{候选 ID}}",
        "name": "{{候选标签}}",
        "desc": "{{生成侧通用释义}}",
        "level": "scene",
        "target_type": "content",
        "dir_path": "{{目录全路径}}",
        "dir_description": "{{目录定义}}",
        "scene_ids": ["{{来源场景 ID}}"],
    }]
    return {
        "messages": render_verdict_request(
            "{{影片资料与按场景组织的内容文本}}", entries),
        "retry_suffix": JUDGE_RETRY_HINT,
    }


class JudgeError(RuntimeError):
    """judge 调用或解析失败（任务应置 failed，不得静默放行）。"""


def judge_candidates(
    client, content: ContentJSON, candidates: list[dict],
    *, run_id: str, retries: int = 1,
    include_dialogue: bool = True,
    usage: dict | None = None,
    trace: dict | None = None,
    dirs: list[dict] | None = None,
    value_weights: Mapping[str, tuple[float, float, float]] | None = None,
) -> dict[str, dict]:
    """候选 → {候选 ID 或归一化标签名: 终判 dict}（finalize_verdict 形状）。

    批编排/解析/价值聚合终判由 `mtg.verdicts.run_verdicts` 承载：20 条一批、
    漏判带重试提示补试一轮后落 errors（不整批盲重试——与 legacy 的有意分歧）、
    预算 2n+2。`retries` 参数保留兼容旧签名：整批重试语义由引擎策略承载，
    取值不影响行为。usage/trace 原样透传引擎。候选先经 `judge_entry_rows`
    投影成统一条目表（VerdictTarget 的 level/tag_kind 取同一投影——提示词
    口径与聚合权重口径同源），build_messages 按批重投影送审条目。`candidates`
    为空直接返回空表；全部未判时抛 JudgeError，部分漏判不抛错。
    """
    if not candidates:
        return {}
    scene_ids = frozenset(scene.scene_id for scene in content.content.scenes)
    entries = judge_entry_rows(candidates, dirs or [])
    candidates_by_key: dict[str, dict] = {}
    targets: list[VerdictTarget] = []
    for candidate, entry in zip(candidates, entries, strict=True):
        key = candidate.get("candidate_id") or normalize_key(candidate["tag"])
        allowed = (frozenset(s for s in candidate.get("scenes") or []
                             if s in scene_ids)
                   if entry["level"] == "scene" else scene_ids)
        targets.append(VerdictTarget(
            key=key, tag=candidate["tag"], level=entry["level"],
            allowed_scenes=allowed, tag_kind=entry["target_type"],
            has_desc=bool(candidate.get("desc"))))
        candidates_by_key[key] = candidate

    def build_messages(batch: list[VerdictTarget], attempt: int) -> list[dict]:
        batch_candidates = [candidates_by_key[target.key] for target in batch]
        request = render_verdict_request(
            render_content(
                content,
                {"script", "dialogue"} if include_dialogue else {"script"}),
            judge_entry_rows(batch_candidates, dirs or []))
        if attempt:
            request[0]["content"] += JUDGE_RETRY_HINT
        return request

    verdicts, errors = run_verdicts(
        client, targets, build_messages=build_messages, run_id=run_id,
        policy=VerdictPolicy(max_batch_size=_MAX_BATCH_SIZE),
        value_weights=value_weights,
        match_by_name=True, trace=trace, usage=usage)
    if errors:
        logger.warning("judge %d 条候选未取得判决：%s", len(errors),
                       "；".join(errors.values()))
    if not verdicts:
        raise JudgeError("；".join(dict.fromkeys(errors.values()))
                         or "judge 未返回任何有效判决")
    return verdicts
