"""联网搜索模式的目标目录解析：获奖情况/荣誉 与 素材来源。

两类标签落点完全由标签库决定（用户口径：目录不存在就不创相关标签、
不进审核）：

- 获奖情况/荣誉 → 属性类标签下的 `获奖情况/荣誉`，产出的全是库外新词
  （每个奖项一条独立标签值），走 `origin="generated"`；
- 素材来源 → 内容类标签下的 `素材来源`，只能**从既有标签里选**
  （`origin="catalog"`），选不中就不产出。

目录按**名称**现查、再锚定父级名称确认取对了分支（`dir_id` 会随库重建
变化，硬编码 id 是上一个迭代留下的坑）；父级对不上且同名目录不唯一时
判为"没有"，宁可少产不产错位置。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from tagplatform.services.tags.library import (
    DEPRECATED_STATUSES,
    Directory,
    TagDef,
    TagLibrary,
)

logger = logging.getLogger(__name__)

#: 奖项/荣誉目录名（属性类标签下）
AWARD_DIR_NAME = "获奖情况/荣誉"
AWARD_PARENT_NAME = "属性类标签"
#: 素材来源目录名（内容类标签下）
SOURCE_DIR_NAME = "素材来源"
SOURCE_PARENT_NAME = "内容类标签"

__all__ = [
    "AWARD_DIR_NAME",
    "AWARD_PARENT_NAME",
    "SOURCE_DIR_NAME",
    "SOURCE_PARENT_NAME",
    "WebSearchTargets",
    "resolve_targets",
]


@dataclass(frozen=True)
class WebSearchTargets:
    """一次联网搜索生成的两类落点（缺失的一侧为 None/空）。

    - `award_tags`：奖项目录内既有标签，用于"同名奖项直接命中库内标签"
      （重复不造词）；实际库内只有一条泛化标签，同名的概率极低，但这层
      判断让重跑不会造出同名的第二条新词；
    - `source_tags`：素材来源目录（含子目录）内的可用标签，是本模式选
      素材来源的**唯一**词表。
    """

    award_dir_id: str | None = None
    award_tags: tuple[TagDef, ...] = ()
    source_dir_id: str | None = None
    source_tags: tuple[TagDef, ...] = ()

    @property
    def empty(self) -> bool:
        """两侧都没有落点：本轮必然零产出。"""
        return self.award_dir_id is None and not self.source_tags


def _find_dir(library: TagLibrary, dir_name: str,
              parent_name: str) -> Directory | None:
    """按名称找目录，父级名称对得上优先；唯一同名野目录降级告警后采用。"""
    candidates = library.dirs_by_name(dir_name)
    if not candidates:
        return None
    for candidate in candidates:
        path = library.path_of(candidate.dir_id)
        if len(path) >= 2 and path[-2] == parent_name:
            return candidate
    if len(candidates) == 1:
        only = candidates[0]
        logger.warning(
            "联网搜索：目录「%s」的父级不是「%s」（实际路径 %s），按唯一同名"
            "目录采用", dir_name, parent_name,
            " / ".join(library.path_of(only.dir_id)))
        return only
    logger.warning(
        "联网搜索：标签库里同名目录「%s」有 %d 个且父级都不是「%s」，"
        "无法判定落点，本轮不产该类标签", dir_name, len(candidates), parent_name)
    return None


def _active_tags(library: TagLibrary, dir_id: str) -> tuple[TagDef, ...]:
    """目录（含子目录）内未废弃的标签，顺序即库内顺序（确定性词表）。"""
    return tuple(
        tag for tag in library.tags_in_dirs([dir_id])
        if (tag.status or "active") not in DEPRECATED_STATUSES
    )


def resolve_targets(library: TagLibrary) -> WebSearchTargets:
    """解析两类落点；缺失的一侧留空（调用方据此跳过该类产出）。"""
    award = _find_dir(library, AWARD_DIR_NAME, AWARD_PARENT_NAME)
    source = _find_dir(library, SOURCE_DIR_NAME, SOURCE_PARENT_NAME)
    return WebSearchTargets(
        award_dir_id=award.dir_id if award is not None else None,
        award_tags=(
            _active_tags(library, award.dir_id) if award is not None else ()
        ),
        source_dir_id=source.dir_id if source is not None else None,
        source_tags=(
            _active_tags(library, source.dir_id) if source is not None else ()
        ),
    )