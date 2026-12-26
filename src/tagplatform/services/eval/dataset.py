"""闭环评测数据集层：发现（scan）、gt/影片内容加载与选片（纯文件系统读）。

为什么需要这个模块
==================

闭环评测以 `/cache/MovieTags` 基准（gt CSV 三列 `movieId,tagId,relevance`
+ 同根 `data/<ttID>/content.json`）为真值。数据集层回答三件事：

1. **有哪些数据集可评**：扫 `gt/*.csv`，每个文件 = 一个数据集；合法性
   = 首行三列 `movieId,tagId,relevance` 且数据行可解析。畸形文件**跳过
   该文件**而不是让整个扫描崩掉（宁缺勿崩）——三份 gt 有一份手滑改坏
   列名，其余两份照常可评，坏的那份从列表里消失即可见；
2. **每部片怎么读**：`load_gt_file` 取 {movieId: {tagId: relevance}}
   真值表（数据层重构 Task 10 的显式 gt 文件路径口径——起跑三路径输入
   的 gt_path 直读，可位于 root/gt 之外）；`usable_movies_from_gt`
   取同口径的 usable 片清单；
   `load_movie_content` 委托 content 域共享读入口
   `content.dataset.load_dataset_content`（数据层重构 Task 5 收编：
   远端 content.json 台词字段是 `speak_id`（历史上游笔误）、平台契约是
   `speaker_id`，读入口统一改名 + 上游形态自动识别转换都在共享函数里，
   eval/generation 只此一份——不改名该字段会被上游模型的 extra=ignore
   静默吞掉、说话人退化成「未知说话人」）；
3. **评哪些片**：`select_movies` 三种模式（preset30 固定 seed 抽样 /
   all / custom 越权显式拒绝）。

联网搜索评测（websearch v6）的真值是同目录下的另一种形制：`gt/*.csv`
三列 `movieId,dirName,tagName`（一行一个标签，无分值语义）。
`load_websearch_gt` / `scan_websearch_datasets` / `websearch_movie_entries`
只收这种表头的文件——闭环与开放评测的扫描按首行判畸形会自动跳过它们，
两个数据集列表互不可见，闭环侧扫描不需要改。

场景级闭环评测（scene-closed-eval）的真值是第三种形制：`gt/*.csv` 四列
`movieId,sceneId,tagId,relevance`（影片 × 场景 × 标签 × 相关度）。
`load_scene_gt_file` / `scan_scene_datasets` / `scene_movie_entries` 只收
这种表头的文件——三种形制按首行互斥，各扫描器互不可见；`gt_scope` 读
首行判形制（"content"/"scene"/None），供 service 层分派 gt 读入口。

角色级闭环评测（character-closed-eval）的真值是第四种形制：`gt/*.csv`
四列 `movieId,characterId,tagId,relevance`（影片 × 角色 × 标签 × 相关
度），与场景四列仅第二列名不同。`load_character_gt_file` /
`scan_character_datasets` / `character_movie_entries` 只收这种表头的
文件——各形制按首行互斥；`gt_scope` 读首行判形制
（"content"/"scene"/"character"/None），供 service 层分派 gt 读入口。

缓存纪律（closed_eval 三分，原 docstring 段落随使用方迁入本层）
==============================================================

- gt 表按 (path, mtime) 进程内缓存：genome-scores 14.7 万行首读秒级，
  复扫/复评不重读；文件被替换（mtime 变化）自动失效；
- 片名（content.json 的 asset.title）按路径进程内缓存：评测期间数据集
  根只读，同名路径不会变。

分层红线：本层是 service / report 之下的底座——纯文件系统读 + 选片，
不 import fastapi（设计文档 §9.4），零 DB 交互；数据集根只读。
"""
from __future__ import annotations

import csv
import json
import os
import random
from dataclasses import dataclass
from pathlib import Path

from tagplatform.schemas import ContentJSON
from tagplatform.services.content.dataset import DatasetReader

__all__ = [
    "CHARACTER_GT_HEADER",
    "PRESET_SEED",
    "PRESET_SIZE",
    "SCENE_GT_HEADER",
    "WEBSEARCH_GT_HEADER",
    "DatasetInfo",
    "character_movie_entries",
    "gt_scope",
    "load_character_gt_file",
    "load_gt_file",
    "load_gt_tag_categories",
    "load_movie_content",
    "load_scene_gt_file",
    "load_websearch_gt",
    "movie_entries",
    "scan_character_datasets",
    "scan_datasets",
    "scan_scene_datasets",
    "scan_websearch_datasets",
    "scene_movie_entries",
    "select_movies",
    "usable_movies",
    "usable_movies_from_gt",
    "websearch_movie_entries",
    "websearch_usable_movies",
]

# 试点 30 部：seed 钉死保证换机器重跑抽到同一批片（spec §6）
PRESET_SIZE = 30
PRESET_SEED = 20261120

# gt CSV 的合法首行（spec §5：统一三列 movieId,tagId,relevance）
_GT_HEADER = ["movieId", "tagId", "relevance"]

# gt 表缓存：path → ((mtime, size), {movieId: {tagId: relevance}})。
# 键含 size：Windows mtime 精度为秒级文件时间戳，同秒内追加写入 mtime
# 不变（实测 delta=0.0），仅按 mtime 判失效会复用旧表；size 与内容长度
# 同步变化，同秒写入也能正确失效（Linux 上更稳健）
_GT_CACHE: dict[str, tuple[tuple[float, int], dict[str, dict[str, float]]]] = {}
# 片名缓存：content.json 路径 → asset.title
_TITLE_CACHE: dict[str, str] = {}
# tag-categories.csv 缓存（gt 标签 id → (名称, 分类)）：与 _GT_CACHE 同款
# (path, mtime+size) 键
_CATEGORIES_CACHE: dict[str, tuple[tuple[float, int],
                                   dict[str, tuple[str, str]]]] = {}


# ---------------------------------------------------------------- 数据集发现

@dataclass
class DatasetInfo:
    """扫描出的一份可评数据集：gt 概况（数据集=gt 文件，零库依赖——
    交集口径已随「gt 非必选与数据集交集退役」删除）。

    - `n_movies/n_tags`：gt 里的影片数与标签数（去重）；
    - `usable_movies`：gt 有分 ∩ `data/<movieId>/content.json` 存在，
      按 movieId 排序（评测只评内容齐备的片）；
    - `scope`：gt 形制——"content" 闭环三列 / "scene" 场景四列 /
      "character" 角色四列
      （既有内容级构造点不传即缺省 "content"，新字段带默认值零改动）；
    - `n_scenes`：场景级数据集的 Σ 每片场景数（内容级数据集为 None）；
    - `n_characters`：角色级数据集的 Σ 每片角色数（其余形制为 None）。
    """

    id: str
    gt_path: str
    n_movies: int
    n_tags: int
    usable_movies: list[str]
    scope: str = "content"
    n_scenes: int | None = None
    n_characters: int | None = None


def _read_gt_table(path: str) -> dict[str, dict[str, float]] | None:
    """读一份 gt CSV → {movieId: {tagId: relevance}}；畸形 → None（宁缺勿崩）。

    首行不是三列 `movieId,tagId,relevance`、或任何数据行列数/浮点解析
    不对 → 整份文件判无效（调用方跳过）。按 (path, mtime+size) 进程内
    缓存（size 防 Windows 同秒写入 mtime 不变的失效盲区）。
    """
    try:
        st = os.stat(path)
        stamp = (st.st_mtime, st.st_size)
    except OSError:
        return None
    cached = _GT_CACHE.get(path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    table: dict[str, dict[str, float]] = {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            if next(reader, None) != _GT_HEADER:  # 空文件/首行不对 → 无效
                return None
            for row in reader:
                if not row:
                    continue  # 空行不算数据行
                if len(row) != 3:
                    return None
                movie_id, tag_id, raw = row
                table.setdefault(movie_id, {})[tag_id] = float(raw)
    except (OSError, ValueError, csv.Error):
        return None
    _GT_CACHE[path] = (stamp, table)
    return table


def scan_datasets(root: str) -> list[DatasetInfo]:
    """扫 `root/gt/*.csv` → 可评数据集列表（按 id 排序）。

    畸形 gt（首行不对/数据行不可解析）跳过该文件，不影响其余（宁缺勿崩）；
    根目录不存在 → 空列表。gt 表读取走 (path, mtime) 进程内缓存。
    数据集发现零库依赖（交集口径退役：gt 目录下的 csv 文件就是数据集，
    是否可评与标签库无关——换库后哪个 gt 还能用不再由列表预判）。
    """
    if not root:
        return []
    gt_dir = os.path.join(root, "gt")
    try:
        names = sorted(os.listdir(gt_dir))
    except OSError:
        return []
    infos: list[DatasetInfo] = []
    for name in names:
        if not name.endswith(".csv"):
            continue
        path = os.path.join(gt_dir, name)
        table = _read_gt_table(path)
        if table is None:
            continue
        tag_ids = {tag for tags in table.values() for tag in tags}
        infos.append(DatasetInfo(
            id=name[:-len(".csv")],
            gt_path=path,
            n_movies=len(table),
            n_tags=len(tag_ids),
            usable_movies=usable_movies(root, table),
        ))
    infos.sort(key=lambda info: info.id)
    return infos


# ---------------------------------------------------------------- gt 与影片加载

def _gt_path(root: str, dataset_id: str) -> str:
    return os.path.join(root, "gt", f"{dataset_id}.csv")


def usable_movies(root: str, table: dict[str, dict[str, float]]) -> list[str]:
    """gt 表 → usable 片清单（gt 有分 ∩ `data/<tt>/content.json` 存在，按
    movieId 排序）——scan_datasets 与三路径起跑（显式 gt 文件）共一口径。"""
    if not root:
        return []
    return [movie_id for movie_id in sorted(table)
            if os.path.isfile(os.path.join(root, "data", movie_id,
                                           "content.json"))]


def load_gt_file(gt_path: str) -> dict[str, dict[str, float]]:
    """显式 gt 文件路径 → {movieId: {tagId: relevance}}（数据层重构 Task 10
    三路径输入：gt_path 显式给出时的读入口）。

    文件不存在/畸形 → ValueError 带路径（缓存走 _read_gt_table 的
    (path, mtime+size) 表）。
    """
    table = _read_gt_table(gt_path)
    if table is None:
        raise ValueError(f"gt 数据不存在或无法解析：{gt_path}")
    return {movie_id: dict(tags) for movie_id, tags in table.items()}


def usable_movies_from_gt(root: str, gt_path: str) -> list[str]:
    """gt 文件 → usable 片清单（联网搜索显式 gt 口径：无 gt
    分值语义，只取影片清单）；文件不存在/畸形 → ValueError 带路径。"""
    table = _read_gt_table(gt_path)
    if table is None:
        raise ValueError(f"gt 数据不存在或无法解析：{gt_path}")
    return usable_movies(root, table)


def load_gt_tag_categories(root: str) -> dict[str, tuple[str, str]] | None:
    """`root/gt/tag-categories.csv` → {tagId: (tag 名称, category)}。

    联网搜索评测 GT 对比的名称映射来源：websearch-scores 的 tagId 段
    （award 1129-1253 / source_material 1254-1261）不在影片标签库 xlsx
    的 id 命名空间里，产出侧只有中文标签名——对比只能按**归一化名称**
    做，该映射是 GT 侧 id→名称的唯一来源（四列 `tagId,tag,category,
    movies_rel_gt_0.4`，BOM 用 utf-8-sig 读）。

    读侧容错（宁缺勿崩）：文件不存在/畸形 → None（调用方按「无名称
    映射」处理，GT 段整体 None，不阻断评测——对比是增强项不是门槛）。
    与 gt 表同款 (path, mtime+size) 进程内缓存。
    """
    path = os.path.join(root, "gt", "tag-categories.csv")
    try:
        st = os.stat(path)
        stamp = (st.st_mtime, st.st_size)
    except OSError:
        return None
    cached = _CATEGORIES_CACHE.get(path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    mapping: dict[str, tuple[str, str]] = {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames is None or not {
                    "tagId", "tag", "category"} <= set(reader.fieldnames):
                return None
            for row in reader:
                tag_id = (row.get("tagId") or "").strip()
                name = (row.get("tag") or "").strip()
                category = (row.get("category") or "").strip()
                if not tag_id or not name:
                    continue  # 空行/缺关键列：跳过该行（宁缺勿崩）
                mapping[tag_id] = (name, category)
    except (OSError, csv.Error):
        return None
    if not mapping:
        return None
    _CATEGORIES_CACHE[path] = (stamp, mapping)
    return mapping


def load_movie_content(root: str, tt: str) -> ContentJSON:
    """读 `data/<tt>/content.json` → 平台内部 ContentJSON。

    读入口收编至 `content.dataset.load_dataset_content`（数据层重构
    Task 5，eval/generation 共用）：`speak_id` → `speaker_id` 改名与
    `content_io.load_content` 上游形态自动识别转换都在共享函数里；文件
    缺失由 open 抛 FileNotFoundError（调用方按"该片不可评"处理）。
    """
    return DatasetReader(root).load(tt)


def _read_title(path: str) -> str:
    """content.json → asset.title（进程内缓存；读不出 → 空串，宁缺勿崩）。"""
    title = _TITLE_CACHE.get(path)
    if title is None:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            title = str((data.get("asset") or {}).get("title") or "")
        except (OSError, ValueError):
            title = ""
        _TITLE_CACHE[path] = title
    return title


def movie_entries(root: str, dataset_id: str) -> list[dict[str, str]]:
    """数据集的 usable 影片 → [{tt, title}]，按 tt 排序（前端选片列表）。

    标题读 content.json 的 asset.title（进程内缓存）；数据集不存在/畸形
    → ValueError（与 load_gt_file 同口径）。
    """
    info = next((i for i in scan_datasets(root) if i.id == dataset_id),
                None)
    if info is None:
        raise ValueError(f"数据集不存在或无法解析：dataset_id={dataset_id!r}"
                         f"（{_gt_path(root, dataset_id)}）")
    return [{"tt": tt,
             "title": _read_title(os.path.join(root, "data", tt, "content.json"))}
            for tt in info.usable_movies]


# ---------------------------------------------------------------- 联网评测真值（websearch v6）

# 联网评测 gt CSV 的合法首行（一行一个标签：影片 × 目录 × 标签名，无分值
# 语义；与闭环三列 movieId,tagId,relevance 不同形，两边按表头互斥）
WEBSEARCH_GT_HEADER = ("movieId", "dirName", "tagName")


def load_websearch_gt(path: str) -> dict[str, dict[str, list[str]]] | None:
    """读联网评测真值 CSV → {movieId: {dirName: [tagName, …]}}；畸形 → None
    （宁缺勿崩）。

    首行不是三列 `movieId,dirName,tagName`、或任何数据行列数不对、或编码
    不是合法 UTF-8（如 Windows Excel 导出的 GBK——解码抛 UnicodeDecodeError，
    ValueError 子类）→ 整份文件判无效（调用方跳过该文件）。手写差异
    （Review Focus）都容忍：BOM（utf-8-sig 剥掉）、CRLF、空行（跳过）、
    重复行——同一（影片、目录、标签）只保留一条。websearch gt 是百行级
    小文件，不进 (path, mtime) 进程内缓存，每次现读。
    """
    table: dict[str, dict[str, list[str]]] = {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            if next(reader, None) != list(WEBSEARCH_GT_HEADER):
                return None  # 空文件/首行不对 → 无效
            for row in reader:
                if not row:
                    continue  # 空行不算数据行
                if len(row) != 3:
                    return None
                movie_id, dir_name, tag_name = row
                tags = table.setdefault(movie_id, {}).setdefault(dir_name, [])
                if tag_name not in tags:
                    tags.append(tag_name)
    except (OSError, ValueError, csv.Error):  # ValueError 覆盖解码失败（同 _read_gt_table 口径）
        return None
    return table


def websearch_usable_movies(root: str,
                            gt: dict[str, dict[str, list[str]]]) -> list[str]:
    """联网真值表 → usable 片清单（真值影片 ∩ `data/<tt>/content.json` 存在，
    按 movieId 排序）——scan_websearch_datasets 与联网评测起跑共一口径
    （无 gt 分值语义，只看真值里出现过的影片）。"""
    if not root:
        return []
    return [movie_id for movie_id in sorted(gt)
            if os.path.isfile(os.path.join(root, "data", movie_id,
                                           "content.json"))]


def scan_websearch_datasets(root: str) -> list[DatasetInfo]:
    """扫 `root/gt/*.csv`（联网格式）→ 可评数据集列表（按 id 排序）。

    只收 `load_websearch_gt` 解析成功的文件——闭环格式/畸形 gt 跳过该
    文件，不影响其余（宁缺勿崩）；根目录不存在 → 空列表。
    `n_movies` 为真值里的影片数，`n_tags` 为不同（目录、标签）组合数
    （跨影片去重），`usable_movies` 为真值影片中存在
    `data/<movieId>/content.json` 的那些。
    """
    if not root:
        return []
    gt_dir = os.path.join(root, "gt")
    try:
        names = sorted(os.listdir(gt_dir))
    except OSError:
        return []
    infos: list[DatasetInfo] = []
    for name in names:
        if not name.endswith(".csv"):
            continue
        path = os.path.join(gt_dir, name)
        gt = load_websearch_gt(path)
        if gt is None:
            continue
        combos = {(dir_name, tag_name)
                  for dir_tags in gt.values()
                  for dir_name, tag_names in dir_tags.items()
                  for tag_name in tag_names}
        infos.append(DatasetInfo(
            id=name[:-len(".csv")],
            gt_path=path,
            n_movies=len(gt),
            n_tags=len(combos),
            usable_movies=websearch_usable_movies(root, gt),
        ))
    infos.sort(key=lambda info: info.id)
    return infos


def websearch_movie_entries(root: str, dataset_id: str) -> list[dict[str, str]]:
    """联网数据集的 usable 影片 → [{tt, title}]，按 tt 排序（前端选片列表）。

    标题读 content.json 的 asset.title（进程内缓存）；数据集不存在/畸形
    → ValueError（与 movie_entries 同口径）。
    """
    info = next((i for i in scan_websearch_datasets(root)
                 if i.id == dataset_id), None)
    if info is None:
        raise ValueError(f"联网评测数据集不存在或无法解析："
                         f"dataset_id={dataset_id!r}"
                         f"（{_gt_path(root, dataset_id)}）")
    return [{"tt": tt,
             "title": _read_title(os.path.join(root, "data", tt, "content.json"))}
            for tt in info.usable_movies]


# ---------------------------------------------------------------- 场景评测真值（scene-closed-eval）

# 场景级 gt CSV 的合法首行（四列：影片 × 场景 × 标签 × 相关度；与闭环
# 三列 movieId,tagId,relevance / 联网三列 movieId,dirName,tagName / 角色
# 四列 movieId,characterId,tagId,relevance 均不同形，各形制按表头互斥，
# 各扫描器互不可见）
SCENE_GT_HEADER = ["movieId", "sceneId", "tagId", "relevance"]

# 场景 gt 表缓存：与 _GT_CACHE 同款 (path, mtime+size) 键，值多一层
# sceneId 嵌套：{movieId: {sceneId: {tagId: relevance}}}
_SCENE_GT_CACHE: dict[str, tuple[tuple[float, int],
                                 dict[str, dict[str, dict[str, float]]]]] = {}


def _read_scene_gt_table(
        path: str) -> dict[str, dict[str, dict[str, float]]] | None:
    """读一份场景级 gt CSV → {movieId: {sceneId: {tagId: relevance}}}；
    畸形 → None（宁缺勿崩）。

    首行不是四列 `movieId,sceneId,tagId,relevance`、或任何数据行列数/
    浮点解析不对 → 整份文件判无效（调用方跳过）。同一
    (movieId, sceneId, tagId) 重复行后写覆盖（人工修订以最后一行为准）。
    按 (path, mtime+size) 进程内缓存（同 _GT_CACHE 手法，size 防 Windows
    同秒写入 mtime 不变的失效盲区）。
    """
    try:
        st = os.stat(path)
        stamp = (st.st_mtime, st.st_size)
    except OSError:
        return None
    cached = _SCENE_GT_CACHE.get(path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    table: dict[str, dict[str, dict[str, float]]] = {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            if next(reader, None) != SCENE_GT_HEADER:
                return None  # 空文件/首行不对 → 无效
            for row in reader:
                if not row:
                    continue  # 空行不算数据行
                if len(row) != 4:
                    return None
                movie_id, scene_id, tag_id, raw = row
                table.setdefault(movie_id, {}).setdefault(
                    scene_id, {})[tag_id] = float(raw)
    except (OSError, ValueError, csv.Error):
        return None
    _SCENE_GT_CACHE[path] = (stamp, table)
    return table


def load_scene_gt_file(
        gt_path: str) -> dict[str, dict[str, dict[str, float]]]:
    """显式场景 gt 文件路径 → {movieId: {sceneId: {tagId: relevance}}}
    （scene-closed-eval：gt_path 显式给出时的读入口，与 load_gt_file
    的三路径输入口径对齐）。

    文件不存在/畸形 → ValueError 带路径（缓存走 _read_scene_gt_table 的
    (path, mtime+size) 表）。
    """
    table = _read_scene_gt_table(gt_path)
    if table is None:
        raise ValueError(f"gt 数据不存在或无法解析：{gt_path}")
    return {movie_id: {scene_id: dict(tags)
                       for scene_id, tags in scenes.items()}
            for movie_id, scenes in table.items()}


def gt_scope(gt_path: str) -> str | None:
    """按 gt CSV 首行判形制："content"（闭环三列）/ "scene"（场景四列）/
    "character"（角色四列）。

    文件不存在、空文件或首行是其他形制（联网三列/畸形列名）→ None；
    service 层按此分派 gt 读入口，不读全表即可识别。scene 分支先判——
    两张四列表头仅第二列名不同，逐表头等值比对互斥、顺序不影响结果，
    但按 scene→character→content 排布使形制扩序与阅读顺序一致。
    """
    try:
        with open(gt_path, encoding="utf-8-sig", newline="") as f:
            header = next(csv.reader(f), None)
    except (OSError, ValueError, csv.Error):
        return None
    if header == SCENE_GT_HEADER:
        return "scene"
    if header == CHARACTER_GT_HEADER:
        return "character"
    if header == _GT_HEADER:
        return "content"
    return None


def scan_scene_datasets(root: str) -> list[DatasetInfo]:
    """扫 `root/gt/*.csv`（场景四列格式）→ 可评数据集列表（按 id 排序）。

    只收 `_read_scene_gt_table` 解析成功的文件——闭环三列/联网三列/畸形
    gt 跳过该文件，不影响其余（宁缺勿崩）；根目录不存在 → 空列表。
    `n_movies` 为真值里的影片数，`n_tags` 为去重标签数，`n_scenes` 为
    Σ 每片场景数，`usable_movies` 为真值影片中存在
    `data/<movieId>/content.json` 的那些（usable_movies 只按 movieId
    顶层键取交集，内层 sceneId 嵌套结构无关）。
    """
    if not root:
        return []
    gt_dir = os.path.join(root, "gt")
    try:
        names = sorted(os.listdir(gt_dir))
    except OSError:
        return []
    infos: list[DatasetInfo] = []
    for name in names:
        if not name.endswith(".csv"):
            continue
        path = os.path.join(gt_dir, name)
        table = _read_scene_gt_table(path)
        if table is None:
            continue
        tag_ids = {tag for scenes in table.values()
                   for tags in scenes.values() for tag in tags}
        infos.append(DatasetInfo(
            id=name[:-len(".csv")],
            gt_path=path,
            n_movies=len(table),
            n_tags=len(tag_ids),
            usable_movies=usable_movies(root, table),
            scope="scene",
            n_scenes=sum(len(scenes) for scenes in table.values()),
        ))
    infos.sort(key=lambda info: info.id)
    return infos


def scene_movie_entries(root: str, dataset_id: str) -> list[dict[str, str]]:
    """场景数据集的 usable 影片 → [{tt, title}]，按 tt 排序（前端选片
    列表）。

    标题读 content.json 的 asset.title（进程内缓存）；数据集不存在/畸形
    → ValueError（与 movie_entries 同口径）。
    """
    info = next((i for i in scan_scene_datasets(root)
                 if i.id == dataset_id), None)
    if info is None:
        raise ValueError(f"场景评测数据集不存在或无法解析："
                         f"dataset_id={dataset_id!r}"
                         f"（{_gt_path(root, dataset_id)}）")
    return [{"tt": tt,
             "title": _read_title(os.path.join(root, "data", tt, "content.json"))}
            for tt in info.usable_movies]


# ---------------------------------------------------------------- 角色评测真值（character-closed-eval）

# 角色级 gt CSV 的合法首行（四列：影片 × 角色 × 标签 × 相关度；与场景
# 四列 movieId,sceneId,tagId,relevance 仅第二列名不同，与闭环/联网三列
# 均不同形——各形制按表头互斥，各扫描器互不可见）
CHARACTER_GT_HEADER = ["movieId", "characterId", "tagId", "relevance"]

# 角色 gt 表缓存：与 _SCENE_GT_CACHE 同款 (path, mtime+size) 键，值多一层
# characterId 嵌套：{movieId: {characterId: {tagId: relevance}}}
_CHARACTER_GT_CACHE: dict[str, tuple[tuple[float, int],
                                     dict[str, dict[str, dict[str, float]]]]] = {}


def _read_character_gt_table(
        path: str) -> dict[str, dict[str, dict[str, float]]] | None:
    """读一份角色级 gt CSV → {movieId: {characterId: {tagId: relevance}}}；
    畸形 → None（宁缺勿崩）。

    首行不是四列 `movieId,characterId,tagId,relevance`、或任何数据行列数/
    浮点解析不对 → 整份文件判无效（调用方跳过）。同一
    (movieId, characterId, tagId) 重复行后写覆盖（人工修订以最后一行为
    准）。按 (path, mtime+size) 进程内缓存（同 _GT_CACHE 手法，size 防
    Windows 同秒写入 mtime 不变的失效盲区）。
    """
    try:
        st = os.stat(path)
        stamp = (st.st_mtime, st.st_size)
    except OSError:
        return None
    cached = _CHARACTER_GT_CACHE.get(path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    table: dict[str, dict[str, dict[str, float]]] = {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            if next(reader, None) != CHARACTER_GT_HEADER:
                return None  # 空文件/首行不对 → 无效
            for row in reader:
                if not row:
                    continue  # 空行不算数据行
                if len(row) != 4:
                    return None
                movie_id, character_id, tag_id, raw = row
                table.setdefault(movie_id, {}).setdefault(
                    character_id, {})[tag_id] = float(raw)
    except (OSError, ValueError, csv.Error):
        return None
    _CHARACTER_GT_CACHE[path] = (stamp, table)
    return table


def load_character_gt_file(
        gt_path: str) -> dict[str, dict[str, dict[str, float]]]:
    """显式角色 gt 文件路径 → {movieId: {characterId: {tagId: relevance}}}
    （character-closed-eval：gt_path 显式给出时的读入口，与
    load_gt_file 的三路径输入口径对齐）。

    文件不存在/畸形 → ValueError 带路径（缓存走 _read_character_gt_table
    的 (path, mtime+size) 表）。
    """
    table = _read_character_gt_table(gt_path)
    if table is None:
        raise ValueError(f"gt 数据不存在或无法解析：{gt_path}")
    return {movie_id: {character_id: dict(tags)
                       for character_id, tags in characters.items()}
            for movie_id, characters in table.items()}


def scan_character_datasets(root: str) -> list[DatasetInfo]:
    """扫 `root/gt/*.csv`（角色四列格式）→ 可评数据集列表（按 id 排序）。

    只收 `_read_character_gt_table` 解析成功的文件——闭环三列/联网三列/
    场景四列/畸形 gt 跳过该文件，不影响其余（宁缺勿崩）；根目录不存在
    → 空列表。`n_movies` 为真值里的影片数，`n_tags` 为去重标签数，
    `n_characters` 为 Σ 每片角色数，`usable_movies` 为真值影片中存在
    `data/<movieId>/content.json` 的那些（usable_movies 只按 movieId
    顶层键取交集，内层 characterId 嵌套结构无关）。
    """
    if not root:
        return []
    gt_dir = os.path.join(root, "gt")
    try:
        names = sorted(os.listdir(gt_dir))
    except OSError:
        return []
    infos: list[DatasetInfo] = []
    for name in names:
        if not name.endswith(".csv"):
            continue
        path = os.path.join(gt_dir, name)
        table = _read_character_gt_table(path)
        if table is None:
            continue
        tag_ids = {tag for characters in table.values()
                   for tags in characters.values() for tag in tags}
        infos.append(DatasetInfo(
            id=name[:-len(".csv")],
            gt_path=path,
            n_movies=len(table),
            n_tags=len(tag_ids),
            usable_movies=usable_movies(root, table),
            scope="character",
            n_characters=sum(len(characters)
                             for characters in table.values()),
        ))
    infos.sort(key=lambda info: info.id)
    return infos


def character_movie_entries(root: str, dataset_id: str) -> list[dict[str, str]]:
    """角色数据集的 usable 影片 → [{tt, title}]，按 tt 排序（前端选片
    列表）。

    标题读 content.json 的 asset.title（进程内缓存）；数据集不存在/畸形
    → ValueError（与 movie_entries 同口径）。
    """
    info = next((i for i in scan_character_datasets(root)
                 if i.id == dataset_id), None)
    if info is None:
        raise ValueError(f"角色评测数据集不存在或无法解析："
                         f"dataset_id={dataset_id!r}"
                         f"（{_gt_path(root, dataset_id)}）")
    return [{"tt": tt,
             "title": _read_title(os.path.join(root, "data", tt, "content.json"))}
            for tt in info.usable_movies]


# ---------------------------------------------------------------- 选片

PRESET10_SIZE = 10


def select_movies(usable: list[str], mode: str,
                  custom: list[str] | None = None, *,
                  size: int = PRESET_SIZE,
                  seed: int = PRESET_SEED) -> list[str]:
    """按模式从 usable 选片，返回排序去重列表。

    - `preset30`：`sorted` 后 `random.Random(seed).sample(..., min(size, len))`
      ——不足 size 全取；固定 seed 保证换机器重跑抽到同一批片。sample 的
      输出顺序随输入顺序漂移，末尾再排序让结果与输入顺序无关；
    - `all`：全部（排序去重）；
    - `custom`：只接受 usable 子集，越权 id → ValueError 列出未知项
      （前端只发可见列表，越权 = 调用方 bug，早失败不静默缩圈）。
    """
    pool = sorted(set(usable))
    if mode == "preset30":
        return sorted(random.Random(seed).sample(pool, min(size, len(pool))))
    if mode == "preset10":
        # 试点 30→10（闭环策略化 2026-12-23 T7，拍板 10b）：preset30 同款
        # 固定 seed 口径，抽样数=PRESET10_SIZE
        return sorted(random.Random(seed).sample(
            pool, min(PRESET10_SIZE, len(pool))))
    if mode == "all":
        return pool
    if mode == "custom":
        chosen = set(custom or [])
        unknown = sorted(chosen - set(pool))
        if unknown:
            raise ValueError(f"custom 选片含 usable 之外的影片 id：{unknown}")
        return sorted(chosen)
    raise ValueError(
        f"未知选片模式：{mode!r}（支持 preset30 / preset10 / all / custom）")
