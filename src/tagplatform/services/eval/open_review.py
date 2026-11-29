"""开放评测的复判评审：统一判决引擎（mtg.verdicts）的评审侧薄封装（复判 Task 6）。

复判模式下 B 与生产 judge 同构调用（`mtg.judge.judge_candidates` 为模板）：
同一请求模板（render_verdict_request 单 user 消息）、同一解析器
（parse_verdicts）、同一 value 聚合终判（finalize_verdict）与同一批循环
（run_verdicts），策略参数与 judge 全同（固定 20 条一批、漏判带共享重试
提示补试一轮、名称兜底开）——分歧只剩输入与消费：B 直接收 A 放行的统一
条目表 8 键行（不再自建 labels/行回填），返回 (verdicts, errors) 双 dict
由 open_service 行回填（Task 7 接线）。

条目契约（Ruling 5）：entries = 统一条目表 8 键行
（id/name/desc/level/target_type/dir_path/dir_description/scene_ids），
即 audit judge_payload 的 A 放行子集；请求视图按 8 键重投影
（_entry_view——多余键如 judge_reference 不进请求，与 judge_entry_rows
的输出同构），VerdictTarget 的 level/tag_kind 取同一投影——提示词口径 =
value 聚合权重口径。

返回：({entry id: 终判}, {entry id: 错误串})——终判为 finalize_verdict v2
输出（顶层恰 4 键 relevance/semantics/value/reason）；漏判/失败条目进
errors（引擎 errors dict 语义），零判决不再抛 ReviewRequestError（类保留，
服务层错误契约由 open_service 决定）。
"""
from __future__ import annotations

from collections.abc import Mapping

from tagplatform.capabilities.prompts.open_review import (
    REVIEW_PROMPT_VERSION, REVIEW_RETRY_HINT,
)
from tagplatform.schemas import ContentJSON
from tagplatform.services.generation.open.mtg.prompts import (
    render_content, render_verdict_request,
)
from tagplatform.services.generation.open.mtg.verdicts import (
    VerdictPolicy, VerdictTarget, run_verdicts,
)
from tagplatform.services.tags.value_scoring import normalize_tag_kind
from tagplatform.settings import Settings

# REVIEW_PROMPT_VERSION 从 capabilities/prompts.open_review 同驻 re-export：
# canonical 在 prompt 常量模块（文案与版本同驻），这里转出口给运行器记账
# （meta.review.prompt_version），import 路径与 make_review_client 对齐。
__all__ = [
    "REVIEW_PROMPT_VERSION",
    "ReviewRequestError",
    "make_review_client",
    "review_calibre",
    "review_movie_tags",
]


_MAX_BATCH_SIZE = 20


class ReviewRequestError(RuntimeError):
    """评审调用失败（请求失败 / 格式两连败 / 全部漏判）。

    复判 Task 6 起 `review_movie_tags` 不再抛本错误——失败走引擎 errors
    dict 语义（漏判/失败条目键 → 错误串）；类保留，服务层按返回值决定
    「该片评审失败」契约（open_service，Task 7 接线）。
    """


def make_review_client(settings: Settings, llm):
    """真实评审使用独立客户端，默认沿用主端点和模型。"""
    if settings.use_mock_llm or getattr(llm, "zero_network", False):
        return llm
    from tagplatform.capabilities.llm import OpenAIClient

    extra_body = dict(settings.llm_extra_body or {}) if not settings.open_eval_review_model else {}
    extra_body.pop("reasoning_effort", None)
    if settings.open_eval_review_reasoning_effort:
        extra_body["reasoning_effort"] = settings.open_eval_review_reasoning_effort
    return OpenAIClient(
        model=settings.open_eval_review_model or settings.llm_model,
        base_url_env=settings.open_eval_review_base_url_env or settings.llm_base_url_env,
        api_key_env=settings.open_eval_review_api_key_env or settings.llm_api_key_env,
        temperature=0.0,
        request_interval=settings.llm_request_interval,
        max_tokens=settings.open_eval_review_max_tokens,
        extra_body=extra_body,
    )


def review_calibre(settings: Settings, llm, client=None) -> dict:
    client = client if client is not None else make_review_client(settings, llm)
    model = getattr(client, "model", settings.open_eval_review_model or settings.llm_model)
    return {
        "model": model,
        # 复判同模基准：A 生效模型（settings.mtg_judge_model）——评审客户端
        # 模型（未配独立端点时回落主模型）与它比较，不再与主生成 LLM 的
        # model 属性比较。
        "same_model": model == settings.mtg_judge_model,
        "reasoning_effort": (getattr(client, "extra_body", None) or {}).get("reasoning_effort"),
        "max_tokens": getattr(client, "max_tokens", None),
        "max_concurrent_requests": settings.open_eval_review_concurrency,
        # 复判模式：分数原样通过（无核验/无 pass 复算——报告侧与 judge_reference
        # 同基准对照），pass_mode 从 threshold 改 agreement。
        "pass_mode": "agreement",
        # 批策略与 judge 同款：固定 20 条一批，不再整片单批。
        "batch_mode": "batch",
    }


def review_movie_tags(
    client, content: ContentJSON, entries: list[dict], *,
    run_id: str, modalities=("script", "dialogue"),
    value_weights: Mapping[str, tuple[float, float, float]] | None = None,
    trace: dict | None = None, request_slot=None,
) -> tuple[dict[str, dict], dict[str, str]]:
    """复判评审（与生产 judge 同构调用，接 `mtg.verdicts.run_verdicts`）。

    entries 为统一条目表 8 键行（id/name/desc/level/target_type/
    dir_path/dir_description/scene_ids，A 放行子集）：逐条构造 VerdictTarget
    （key=entry id、level/target_type 取条目投影值、allowed_scenes 照
    judge.py 口径——film=全部场景、scene=来源场景 ∩ 全部），材料按
    modalities 渲染后经统一 builder `render_verdict_request` 发送。批编排/
    解析/value 聚合终判全部由引擎承载，返回 (verdicts, errors) 双 dict，
    键 = entry id；空 entries 直接返回空对，漏判/失败条目只进 errors 不抛。
    """
    if not entries:
        return {}, {}
    material = render_content(content, set(modalities))
    if not material.strip():
        raise ReviewRequestError("评审材料为空（modalities 未含 script）")
    scene_ids = frozenset(scene.scene_id for scene in content.content.scenes)

    entries_by_key: dict[str, dict] = {}
    targets: list[VerdictTarget] = []
    for entry in entries:
        key = str(entry["id"])
        level = "scene" if entry.get("level") == "scene" else "film"
        targets.append(VerdictTarget(
            key=key, tag=entry.get("name"), level=level,
            allowed_scenes=(scene_ids if level == "film"
                            else frozenset(scene_ids.intersection(
                                entry.get("scene_ids") or []))),
            tag_kind=normalize_tag_kind(entry.get("target_type")),
            has_desc=bool(entry.get("desc"))))
        entries_by_key[key] = entry

    def build_messages(batch: list[VerdictTarget], attempt: int) -> list[dict]:
        request = render_verdict_request(
            material,
            [_entry_view(entries_by_key[target.key]) for target in batch])
        if attempt:
            request[0]["content"] += REVIEW_RETRY_HINT
        return request

    return run_verdicts(
        client, targets, build_messages=build_messages, run_id=run_id,
        policy=VerdictPolicy(max_batch_size=_MAX_BATCH_SIZE),
        value_weights=value_weights, match_by_name=True,
        trace=trace, request_slot=request_slot)


def _entry_view(entry: dict) -> dict:
    """条目行 → 请求视图：8 键重投影（与 judge_entry_rows 输出键族逐字一致）。

    多余键（如 judge_reference）不进请求；desc 空值归一 ""、scene_ids 恒
    列表、target_type 归一（提示词口径 = value 聚合权重口径）。
    """
    return {
        "id": entry.get("id"),
        "name": entry.get("name"),
        "desc": entry.get("desc") or "",
        "level": entry.get("level"),
        "target_type": normalize_tag_kind(entry.get("target_type")),
        "dir_path": entry.get("dir_path"),
        "dir_description": entry.get("dir_description"),
        "scene_ids": list(entry.get("scene_ids") or []),
    }
