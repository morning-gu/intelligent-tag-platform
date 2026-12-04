"""联网搜索模式的 LLM 输出解析：奖项 + 素材来源的 JSON 对象契约。

契约比 closed 宽松得多——本模式的输出是"两类候选的清单"而非逐标签评分，
所以：

- 结构性问题（非 JSON、顶层不是对象、两类键都不是数组）抛
  `LLMParseError`，由 producer 走一次带纠正提示的重试；
- 单条畸形元素（缺键、类型不对、名称过长、名称没有年份/届次、素材来源的
  tag_id 不在候选词表里）**降级丢弃**并告警——一条坏数据不该毁掉整轮，
  这与 closed/parse 对畸形证据条目的处理口径一致。

名称必须带年份或届次是用户口径（"获奖要写清年份或者第多少届的什么类型
的奖项"）的结构化落地：没有数字的名称一律判为不合格，宁可少产也不错产。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field

from tagplatform.services.generation.closed.parse import (
    LLMParseError,
    _strip_code_fence,
)
from tagplatform.services.tags.library import TagDef, is_placeholder

logger = logging.getLogger(__name__)

#: 奖项全称长度上限：审核端 `_MODIFY_MAX_LEN = 200` 拦长度，源头先按住，
#: 免得产出一条到了审核界面必被拒的候选。
MAX_NAME_CHARS = 200
_MAX_REASON_CHARS = 200

__all__ = [
    "MAX_NAME_CHARS",
    "SourceItem",
    "WebSearchOutput",
    "normalize_name",
    "parse_websearch_output",
]


@dataclass(frozen=True)
class AwardItem:
    """一条奖项/荣誉候选（库外新词）。"""

    name: str
    reason: str = ""


@dataclass(frozen=True)
class SourceItem:
    """一条素材来源命中（只能命中库内既有标签）。"""

    tag: TagDef
    reason: str = ""


@dataclass(frozen=True)
class WebSearchOutput:
    """一轮解析结果（两类都允许为空）。"""

    awards: tuple[AwardItem, ...] = ()
    sources: tuple[SourceItem, ...] = ()
    dropped: int = field(default=0)

    @property
    def empty(self) -> bool:
        return not self.awards and not self.sources


def normalize_name(name: str) -> str:
    """名称归一（去首尾空白、压缩内部空白）——用于去重，不用于落库。"""
    return " ".join(name.split())


def _load_object(content: str) -> dict:
    """剥围栏 → json.loads → 顶层对象；模型把对象塞进单元素数组时拆包。"""
    try:
        data = json.loads(_strip_code_fence(content))
    except json.JSONDecodeError as exc:
        raise LLMParseError(f"LLM 输出不是合法 JSON: {exc}") from None
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
        data = data[0]
    if not isinstance(data, dict):
        raise LLMParseError(
            f"LLM 输出不是 JSON 对象（{type(data).__name__}），"
            "本模式要求 {awards: [...], sources: [...]}")
    return data


def _rows(data: dict, key: str) -> list:
    """取一类候选行；缺键 = 该类无产出，存在但不是数组则视为结构不符。"""
    if key not in data:
        return []
    value = data[key]
    if value is None:
        return []
    if not isinstance(value, list):
        raise LLMParseError(f"LLM 输出的 {key} 不是 JSON 数组（{type(value).__name__}）")
    return value


def _reason(raw: object) -> str:
    return str(raw or "").strip()[:_MAX_REASON_CHARS]


def _has_year_or_edition(name: str) -> bool:
    """名称必须写清年份或届次（含任一阿拉伯数字即视为满足）。"""
    return any(ch.isdigit() for ch in name)


def _valid_award_name(name: str) -> str | None:
    """校验并返回可落库的奖项名；不合格返回 None（调用方丢弃并计数）。"""
    if not name:
        return None
    if len(name) > MAX_NAME_CHARS:
        return None
    if is_placeholder(name):
        return None
    if not _has_year_or_edition(name):
        return None
    return name


def parse_websearch_output(
    content: str,
    *,
    source_by_id: Mapping[str, TagDef],
) -> WebSearchOutput:
    """解析并校验两类候选；单条不合格降级丢弃，结构不符抛 LLMParseError。"""
    data = _load_object(content)
    award_rows = _rows(data, "awards")
    source_rows = _rows(data, "sources")

    awards: list[AwardItem] = []
    seen: set[str] = set()
    dropped = 0
    for index, row in enumerate(award_rows):
        if not isinstance(row, dict):
            logger.warning("联网搜索：奖项第 %d 条不是对象，丢弃", index)
            dropped += 1
            continue
        name = _valid_award_name(normalize_name(str(row.get("name") or "")))
        if name is None:
            logger.warning(
                "联网搜索：奖项第 %d 条名称不合格（须含年份或届次且不超过 "
                "%d 字）：%r", index, MAX_NAME_CHARS, row.get("name"))
            dropped += 1
            continue
        key = name.casefold()
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        awards.append(AwardItem(name=name, reason=_reason(row.get("reason"))))

    sources: list[SourceItem] = []
    seen_ids: set[str] = set()
    for index, row in enumerate(source_rows):
        if not isinstance(row, dict):
            logger.warning("联网搜索：素材来源第 %d 条不是对象，丢弃", index)
            dropped += 1
            continue
        tag_id = str(row.get("tag_id") or "").strip()
        tag = source_by_id.get(tag_id)
        if tag is None:
            logger.warning(
                "联网搜索：素材来源第 %d 条的 tag_id 不在候选词表里，丢弃：%r",
                index, tag_id)
            dropped += 1
            continue
        if tag.tag_id in seen_ids:
            dropped += 1
            continue
        seen_ids.add(tag.tag_id)
        sources.append(SourceItem(tag=tag, reason=_reason(row.get("reason"))))

    return WebSearchOutput(awards=tuple(awards), sources=tuple(sources),
                           dropped=dropped)