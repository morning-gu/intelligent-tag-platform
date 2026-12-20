"""闭环评测「整库直选」对照臂：一次 LLM 调用从全部可选标签里选出 Top-K。

设计稿 docs/superpowers/specs/2026-12-20-closed-direct-select-design.md
（拍板 2026-12-20）。多腿打分管线（召回 → 相关性打分与门控 → 证据打分
→ 加权排序选择）每片几十到上百次调用；本模块是它的成对对照：不召回、
不打分，把内容文本和标签库里全部可选标签一次交给模型，让它直接选出
K 个（K = 全局输出上限 cfg.max_tags，默认 10），产出走同一套落盘、报告
与指标计算。只用于评测——策略开关与生产器分派归 producer（closed-
direct-select 计划的 Task 3），本模块只读 cfg.max_tags。

流程：
- 可选标签 `eligible_tags`：policy.dir_ids 范围（含子目录）内、目录类型
  为 dir_static / dir_dynamic 的标签，保持库序（资产类 dir_asset、联网类
  dir_online 目录不做内容语义判定，与管线口径一致）。为空抛 ValueError
  （「候选标签为空，请先导入标签库」，与管线的空候选报错一致）；
- 数量：K = max(cfg.max_tags, 0)。K=0 不调用模型、产出空列表；K 大于
  可选标签数抛 ValueError——直选必须恰好选出 K 个，凑不满时不静默少选；
- 提示词五节（节间空一行，节头独占一行）：# 目标 / # 选择标准 /
  # 标签列表 / # 影视内容 / # 输出要求。标签块按目录分组（首次出现的
  顺序，目录名与描述查标签库），内容文本与相关性腿同源
  （scorer.relevance_material，台词随 input_modalities 档位取舍）；
- 调用 + 解析最多 3 次尝试。输出不合格（数量≠K、tag_id 不在库、重复、
  理由为空——parse_direct_output 把违规点一次列全）时，在原提示词后
  追加重试提示：DIRECT_RETRY_HEAD + 上一次的错误消息 +
  DIRECT_RETRY_TAIL。错误消息原样拼接、不过 str.format——模型写进
  tag_id 的花括号否则会被误读成占位符。传输失败不在本层重试（client
  层已有退避），抛 RuntimeError；3 次都不合格抛 LLMParseError，这一片
  明确失败，不静默接受；
- 映射产出（保持模型输出顺序）：origin="catalog"、relevance_score 恒
  1.0（直选不打分）、confidence 与 evidence_scores 为空、evidence 从
  理由里提取场景引用（scorer.extract_evidence，提取不到即空列表）、
  applicability_reason 与 generation_reason 都是模型给的理由、一律挂
  内容级（target_type="content"、target_id=影片 id）。

追踪（trace 非空时）：全部可选标签登记为候选——recall 为 None（直选
没有召回分，不伪造漏斗数据）、batch=0；解析成功后记一个批次（目录
标识 TRACE_DIR、批次号 0、n=K、是否重试、最终成功的原始输出——照常进
llm_raw），选中的标签记 kept（sf=1.0、适用性分数留空），其余保持
unmentioned。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import logging

from tagplatform.capabilities.prompts.templates import (
    DIRECT_CONTENT_HEADER, DIRECT_FORMAT, DIRECT_GOAL, DIRECT_RETRY_HEAD,
    DIRECT_RETRY_TAIL, DIRECT_STAND, DIRECT_STAND_HEADER)
from tagplatform.services.generation.base import GenerationSpec, ProducedTag
from tagplatform.services.generation.closed.parse import (
    LLMParseError, build_name_index, parse_direct_output)
from tagplatform.services.generation.closed.run_config import ClosedRunConfig
from tagplatform.services.generation.closed.scorer import (
    extract_evidence, relevance_material)
from tagplatform.services.generation.closed.tag_block import (
    render_multi_dir_candidate_block)
from tagplatform.services.generation.trace import ProduceTrace, TraceCandidate
from tagplatform.services.tags.library import (
    DIR_DYNAMIC, DIR_STATIC, TagDef, TagLibrary)

logger = logging.getLogger(__name__)

# trace 批次行的目录标识（直选不按目录分批，批次号恒 0；与 v5 腿标签
# "relevance"/"evi_{leg}" 同款——不是真实目录 id）
TRACE_DIR = "direct"

# 首轮 + 至多 2 次解析重试（与评分腿的 3 次尝试同口径）
_MAX_ATTEMPTS = 3

# 五节里没有模板常量的三个节头（另两节的节头是 DIRECT_STAND_HEADER /
# DIRECT_CONTENT_HEADER）。「# 目标」「# 标签列表」同时是 MockLLM 解析
# 直选提示词的锚（mock.py 手抄对齐），改文案不得动节头。
_GOAL_HEADER = "# 目标"
_TAGS_HEADER = "# 标签列表"
_FORMAT_HEADER = "# 输出要求"


def eligible_tags(library: TagLibrary,
                  dir_ids: list[str] | None) -> list[TagDef]:
    """直选的可选标签：目录范围（含子目录）内、所在目录类型为
    dir_static / dir_dynamic 的标签，保持库序。

    dir_ids 为空即全库。范围内没有可选标签时返回空列表，是否按
    「未导入标签库」报错由调用方决定。
    """
    return [tag for tag in library.tags_in_dirs(dir_ids)
            if (directory := library.directory(tag.dir_id)) is not None
            and directory.dir_type in (DIR_STATIC, DIR_DYNAMIC)]


def _group_tag_dirs(library: TagLibrary,
                    tags: list[TagDef]) -> list[tuple[str, str, list]]:
    """可选标签按目录聚合为 render_multi_dir_candidate_block 的 dirs。

    目录顺序 = 在 tags 里首次出现的顺序，组内保持库序；目录名/描述查
    library.directory，缺失时回退「未分类」+ 空描述（scorer.
    _group_batch_dirs 的同款回退——eligible_tags 只放行库内目录的标签，
    实际走不到）。
    """
    grouped: dict[str, list[TagDef]] = {}
    for tag in tags:
        grouped.setdefault(tag.dir_id, []).append(tag)
    dirs: list[tuple[str, str, list]] = []
    for dir_id, members in grouped.items():
        directory = library.directory(dir_id)
        dirs.append((
            directory.dir_name if directory else "未分类",
            directory.description if directory else "",
            [(tag.tag_id, tag.tag_name, tag.description, tag.aliases)
             for tag in members],
        ))
    return dirs


def _build_prompt(spec: GenerationSpec, tags: list[TagDef], k: int) -> str:
    """直选提示词：五节以空行分隔，节头独占一行、紧贴其内容。

    DIRECT_GOAL/STAND/FORMAT 各经一次 format(k=K) 完成占位符注入与 JSON
    示例花括号反转义（与评分腿 format 槽「必须经 format」同一约定）。
    """
    return "\n\n".join([
        _GOAL_HEADER + "\n" + DIRECT_GOAL.format(k=k),
        DIRECT_STAND_HEADER + "\n" + DIRECT_STAND.format(k=k),
        _TAGS_HEADER + "\n" + render_multi_dir_candidate_block(
            _group_tag_dirs(spec.library, tags)),
        DIRECT_CONTENT_HEADER + "\n" + relevance_material(spec),
        _FORMAT_HEADER + "\n" + DIRECT_FORMAT.format(k=k),
    ])


def direct_select(spec: GenerationSpec, cfg: ClosedRunConfig, llm,
                  trace: ProduceTrace | None = None) -> list[ProducedTag]:
    """整库直选：一次调用从全部可选标签里选出 K 个，返回 ProducedTag。

    调用方（producer 的策略分派）保证 spec.library 已就绪。K 取
    max(cfg.max_tags, 0)：K=0 直接返回空列表（不调模型、不写 trace）；
    可选标签为空、K 大于可选标签数都是 ValueError（配置错误，调模型
    之前就失败）。

    调用 + 解析最多 _MAX_ATTEMPTS 次：第 2 次起提示词 = 原提示词 +
    DIRECT_RETRY_HEAD + 上一次的错误消息 + DIRECT_RETRY_TAIL.format(k=K)
    （错误消息原样拼接，见模块 docstring）。传输失败（resp.ok False）
    抛 RuntimeError；_MAX_ATTEMPTS 次都不合格抛 LLMParseError（带末次
    错误与末次原始输出前 400 字）。解析走 parse_direct_output，名称
    索引按可选标签现建——模型把标签名写进 tag_id 时回填。

    trace 非空时按模块 docstring 的口径登记（采集器纯旁观，不影响
    判定）。返回保持模型输出顺序，分数恒 1.0。
    """
    tags = eligible_tags(spec.library, spec.policy.dir_ids)
    if not tags:
        raise ValueError("候选标签为空，请先导入标签库")
    k = max(cfg.max_tags, 0)
    if k == 0:
        return []
    if k > len(tags):
        raise ValueError(
            f"全局输出上限 {cfg.max_tags} 超过可选标签数 {len(tags)}，"
            "请调低全局输出上限或扩大目录范围")
    prompt = _build_prompt(spec, tags, k)
    if trace is not None:
        trace.set_max_tags(k)
        trace.add_candidates([
            TraceCandidate(tag_id=tag.tag_id, tag_name=tag.tag_name,
                           dir_id=tag.dir_id, recall=None, batch=0)
            for tag in tags])
    candidate_ids = [tag.tag_id for tag in tags]
    name_index = build_name_index(
        (tag.tag_id, tag.tag_name, tag.aliases) for tag in tags)
    by_id = {tag.tag_id: tag for tag in tags}
    scenes_by_id = {scene.scene_id: scene
                    for scene in spec.content.content.scenes}
    parsed: list[dict] | None = None
    parse_error: Exception | None = None
    last_raw = ""
    for attempt in range(_MAX_ATTEMPTS):
        text = (prompt if attempt == 0 else
                prompt + DIRECT_RETRY_HEAD + str(parse_error)
                + DIRECT_RETRY_TAIL.format(k=k))
        resp = llm.complete([{"role": "user", "content": text}], spec.run_id)
        if not resp.ok:
            raise RuntimeError(
                f"LLM 调用失败（整库直选）: {resp.raw.get('error')}")
        try:
            parsed = parse_direct_output(
                resp.content, candidate_ids, k, name_index)
            break
        except LLMParseError as exc:
            parse_error = exc
            last_raw = resp.content or ""
            logger.warning(
                "整库直选第 %d 次输出解析失败：%s；原始输出前 400 字：%r",
                attempt + 1, exc, last_raw[:400])
    if parsed is None:
        raise LLMParseError(
            f"整库直选重试后仍解析失败: {parse_error}；"
            f"最后一次原始输出前 400 字：{last_raw[:400]!r}")
    if trace is not None:
        # attempt = 成功那次的下标（紧随解析成功 break）——parse_retried
        # = 非首轮；raw 只存最终成功那份（首败原文仅存于 warning 日志）
        trace.note_batch(dir_id=TRACE_DIR, batch=0, n=k,
                         parse_retried=attempt > 0, raw=resp.content)
        for item in parsed:
            trace.resolve(item["tag_id"], "kept", sf=1.0)
    logger.info("整库直选完成：%d 个可选标签中选出 %d 个（解析重试 %d 次）",
                len(tags), len(parsed), attempt)
    return [
        ProducedTag(
            origin="catalog",
            tag_id=item["tag_id"],
            tag_name=by_id[item["tag_id"]].tag_name,
            candidate_type=None,
            candidate_description=None,
            relevance_score=1.0,
            confidence=None,
            evidence=extract_evidence(item["reason"], scenes_by_id),
            dir_id=by_id[item["tag_id"]].dir_id,
            target_type="content",
            target_id=spec.asset_id,
            applicability_reason=item["reason"],
            generation_reason=item["reason"],
        )
        for item in parsed]
