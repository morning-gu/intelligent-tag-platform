"""联网搜索模式的目标目录解析：遍历所有 `dir_online` 目录。

用户口径（v2 重构）：**落点完全由标签库的 `dir_type=dir_online` 声明**，
不再按「获奖情况/荣誉」「素材来源」两个名称硬编码找目录。库里每个
`dir_online` 目录都参与联网搜索打标，按目录内标签情况二分：

- **classify（分类）**：目录下有可用标签（未废弃的 `val_fixed`）→ 像
  闭环测评的分类一样从候选清单里选既有标签，输出 `tag_id`，
  `origin="catalog"`；`val_generalized` 占位行不算可用标签——它声明的是
  「该目录收自由文本值」，命中等于没打标；
- **newword（新词）**：目录下没有可用标签 → 凭检索资料生成库外
  新词，`origin="generated"`，搜索依据为**目录的描述**
  （`Directory.description`）。

`dir_id` 随库重建会变化，因此解析总是遍历 `library.dirs()` 现查，
不缓存、不硬编码 id。目录顺序即库内顺序（确定性遍历）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from tagplatform.services.tags.library import (
    DEPRECATED_STATUSES,
    DIR_ONLINE,
    Directory,
    TagDef,
    TagLibrary,
)

logger = logging.getLogger(__name__)

#: 分类任务（目录有可用标签 → 从候选清单选 tag_id）
TASK_CLASSIFY = "classify"
#: 新词任务（目录无可用标签 → 生成库外新词）
TASK_NEWWORD = "newword"

__all__ = [
    "TASK_CLASSIFY",
    "TASK_NEWWORD",
    "WebSearchDirTarget",
    "resolve_targets",
]


@dataclass(frozen=True)
class WebSearchDirTarget:
    """一个 `dir_online` 目录的打标任务参数。

    - `task_type`：`classify`（从 `tags` 里选 tag_id）或 `newword`
      （产出库外新词）；
    - `tags`：classify 时的候选词表（含子目录，未废弃且 `val_fixed`，
      库内顺序）；newword 时恒为空元组；
    - `description`：检索与 prompt 的依据文本（新词任务的主输入，
      classify 任务也随行进 prompt 帮模型理解目录口径）。
    """

    dir_id: str
    dir_name: str
    dir_path: tuple[str, ...]
    description: str
    task_type: str
    tags: tuple[TagDef, ...] = ()

    @property
    def is_classify(self) -> bool:
        return self.task_type == TASK_CLASSIFY


def _active_tags(library: TagLibrary, dir_id: str) -> tuple[TagDef, ...]:
    """目录（含子目录）内可作分类候选的标签：未废弃且 `val_fixed`。

    `val_generalized` 行是"该目录收自由文本值"的声明（如获奖目录随目录
    建的占位标签「获奖情况/荣誉」，名称即目录名），不是可选标签——命中它
    等于没打标。因此目录只剩此类行时视同「没有可用标签」→ 转新词任务
    （用户口径：有 val_fixed 标签才走分类，否则联网搜索生成新词）。
    """
    return tuple(
        tag for tag in library.tags_in_dirs([dir_id])
        if (tag.status or "active") not in DEPRECATED_STATUSES
        and (tag.tag_type or "val_fixed") == "val_fixed"
    )


def resolve_targets(library: TagLibrary) -> tuple[WebSearchDirTarget, ...]:
    """遍历所有 `dir_online` 目录，按有无可用标签二分为分类/新词任务。

    返回元组按库内目录顺序排列；没有任何 `dir_online` 目录时返回空
    元组（调用方据此整轮零产出）。
    """
    targets: list[WebSearchDirTarget] = []
    for directory in library.dirs():
        if directory.dir_type != DIR_ONLINE:
            continue
        tags = _active_tags(library, directory.dir_id)
        task_type = TASK_CLASSIFY if tags else TASK_NEWWORD
        path = library.path_of(directory.dir_id)
        targets.append(WebSearchDirTarget(
            dir_id=directory.dir_id,
            dir_name=directory.dir_name,
            dir_path=tuple(path),
            description=directory.description or "",
            task_type=task_type,
            tags=tags,
        ))
    if not targets:
        logger.warning("联网搜索：标签库里没有任何 dir_online 目录，本轮零产出")
    return tuple(targets)
