"""联网搜索模式的 LLM 输出解析：单目录任务的 `{"tags": [...]}` 契约。

v2 重构：每个 `dir_online` 目录独立一次 LLM 调用，输出统一为单键
`tags` 数组；元素形态由任务类型决定（producer 传不同的校验词表）：

- **分类任务**：`{"tag_id": ..., "reason": ...}`，tag_id 必须命中该
  目录的候选词表；
- **新词任务**：`{"name": ..., "reason": ...}`，名称走宽松校验
  （长度 ≤ 200、非占位词、去重），不再强制含年份/届次数字。

契约宽松的原因与之前一致——输出是"候选清单"而非逐标签评分：

- 结构性问题（非 JSON、顶层不是对象、tags 不是数组）抛
  `LLMParseError`，由 producer 走一次带纠正提示的重试；
- 单条畸形元素（缺键、类型不对、名称过长/占位、tag_id 不在词表、
  重名/重复）**降级丢弃**并告警——一条坏数据不该毁掉整轮。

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

#: 标签全称长度上限：审核端 `_MODIFY_MAX_LEN = 200` 拦长度，源头先按住，
#: 免得产出一条到了审核界面必被拒的候选。
MAX_NAME_CHARS = 200
_MAX_REASON_CHARS = 200

__all__ = [
    "MAX_NAME_CHARS",
    "CatalogItem",
    "NewTagItem",
    "WebSearchDirOutput",
    "normalize_name",
    "parse_websearch_output",
]


@dataclass(frozen=True)
class NewTagItem:
    """一条新词候选（库外，`origin="generated"`）。"""

    name: str
    reason: str = ""


@dataclass(frozen=True)
class CatalogItem:
    """一条分类命中（库内既有标签，`origin="catalog"`）。"""

    tag: TagDef
    reason: str = ""


@dataclass(frozen=True)
class WebSearchDirOutput:
    """单目录一次解析结果（允许为空）。"""

    new_tags: tuple[NewTagItem, ...] = ()
    catalog_tags: tuple[CatalogItem, ...] = ()
    dropped: int = field(default=0)

    @property
    def empty(self) -> bool:
        return not self.new_tags and not self.catalog_tags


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
            "本模式要求 {tags: [...]}")
    return data


def _rows(data: dict) -> list:
    """取候选行；缺键 = 无产出，存在但不是数组则视为结构不符。"""
    if "tags" not in data:
        return []
    value = data["tags"]
    if value is None:
        return []
    if not isinstance(value, list):
        raise LLMParseError(
            f"LLM 输出的 tags 不是 JSON 数组（{type(value).__name__}）")
    return value


def _reason(raw: object) -> str:
    return str(raw or "").strip()[:_MAX_REASON_CHARS]


def _valid_new_name(name: str) -> str | None:
    """校验并返回可落库的新词名；不合格返回 None（调用方丢弃并计数）。"""
    if not name:
        return None
    if len(name) > MAX_NAME_CHARS:
        return None
    if is_placeholder(name):
        return None
    return name


def parse_websearch_output(
    content: str,
    *,
    catalog_by_id: Mapping[str, TagDef] | None = None,
) -> WebSearchDirOutput:
    """解析单目录任务的候选行；单条不合格降级丢弃，结构不符抛 LLMParseError。

    `catalog_by_id` 非空 → 按分类契约（tag_id）校验；为空 → 按新词契约
    （name）校验。两类候选不同时出现，调用方按任务类型传参。
    """
    data = _load_object(content)
    rows = _rows(data)

    if catalog_by_id is not None:
        catalog: list[CatalogItem] = []
        seen_ids: set[str] = set()
        dropped = 0
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                logger.warning("联网搜索：分类第 %d 条不是对象，丢弃", index)
                dropped += 1
                continue
            tag_id = str(row.get("tag_id") or "").strip()
            tag = catalog_by_id.get(tag_id)
            if tag is None:
                logger.warning(
                    "联网搜索：分类第 %d 条的 tag_id 不在候选词表里，丢弃：%r",
                    index, tag_id)
                dropped += 1
                continue
            if tag.tag_id in seen_ids:
                dropped += 1
                continue
            seen_ids.add(tag.tag_id)
            catalog.append(CatalogItem(tag=tag, reason=_reason(row.get("reason"))))
        return WebSearchDirOutput(catalog_tags=tuple(catalog), dropped=dropped)

    new_tags: list[NewTagItem] = []
    seen: set[str] = set()
    dropped = 0
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            logger.warning("联网搜索：新词第 %d 条不是对象，丢弃", index)
            dropped += 1
            continue
        name = _valid_new_name(normalize_name(str(row.get("name") or "")))
        if name is None:
            logger.warning(
                "联网搜索：新词第 %d 条名称不合格（空名/占位/超过 %d 字）：%r",
                index, MAX_NAME_CHARS, row.get("name"))
            dropped += 1
            continue
        key = name.casefold()
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        new_tags.append(NewTagItem(name=name, reason=_reason(row.get("reason"))))
    return WebSearchDirOutput(new_tags=tuple(new_tags), dropped=dropped)
