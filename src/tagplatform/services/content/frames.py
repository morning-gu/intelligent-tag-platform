"""帧文件纯助手（生成链的帧定位与关键帧挑选，零 DB 纯文件系统读）。

数据层重构 Task 8 收编：媒体/导入链下线（movie_import 导入流程与
assets 构建包删除），生成链仍依赖的两枚纯函数连同其查找链从原宿主
**逐字迁来**（行为不变，仅换住址）：

- `resolve_scene_frames`（原 `movie_import.resolve_scene_frames`）：多处
  根目录里自动找这部片的目录 → 取该场景的帧；闭环 producer（头/中/尾
  关键帧）与开放 mtg keyframes（目录导入优先的帧来源 ①）共用；
- `pick_keyframes`（原 `assets.builder.pick_keyframes`）：story 段的
  shot 区间内等距取 k 张关键帧（MovieNet 数据集侧的帧来源 ②）。

查找链（均为 resolve_scene_frames 的私有依赖，一并迁移）：`imdb_of_dir`
（目录名 `--ttXXXX` 后缀）、`scene_frames_in`（`scene_N_frame_M` 命名排序）、
`find_movie_dir`（dir_name 同名 → imdb 后缀 → content.json 的
asset.asset_id 反查，深度 2 层带进程内缓存）。

分层红线：纯文件系统读，零 DB、不 import fastapi（设计文档 §9.4）；
被引用的目录只读不写。取不到帧不是错误（返回空），上层退化为纯文本
prompt（宁缺勿崩）。
"""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

__all__ = [
    "FRAME_NAME_RE",
    "find_movie_dir",
    "imdb_of_dir",
    "pick_keyframes",
    "resolve_scene_frames",
    "scene_frames_in",
]

#: 目录名里的 imdb 后缀：`<片名>--tt0075314`
_IMDB_SUFFIX_RE = re.compile(r"--(tt\d+)$")
#: 场景帧命名：`scene_001_frame_1.jpg`（影片资产目录的 frames/ 布局）
_FRAME_RE = re.compile(r"^(?P<scene>scene_\d+)_frame_(?P<idx>\d+)\.(?P<ext>jpe?g|png)$",
                       re.IGNORECASE)
#: MovieNet 数据集帧命名：`shot_N_img_M.jpg`
FRAME_NAME_RE = re.compile(r"shot_(\d+)_img_(\d+)\.jpg$")


def imdb_of_dir(dir_name: str) -> str | None:
    """目录名 → imdb id（`Rear Window--tt0047396` → `tt0047396`）。"""
    match = _IMDB_SUFFIX_RE.search(dir_name)
    return match.group(1) if match else None


def scene_frames_in(directory: Path, scene_id: str) -> tuple[Path, ...]:
    """帧目录 → 某场景的帧文件（按 frame 序号排序）；没有返回空元组。"""
    found: list[tuple[int, Path]] = []
    try:
        entries = list(directory.iterdir())
    except OSError:
        return ()
    for file in entries:
        if not file.is_file():
            continue
        match = _FRAME_RE.match(file.name)
        if match and match.group("scene") == scene_id:
            found.append((int(match.group("idx")), file))
    found.sort(key=lambda item: item[0])
    return tuple(path for _, path in found)


def _read_asset_id(content_path: Path) -> str | None:
    """只取 content.json 里的 asset.asset_id（反查目录用，坏文件当没有）。"""
    try:
        data = json.loads(content_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    asset = data.get("asset")
    if not isinstance(asset, dict):
        return None
    value = asset.get("asset_id")
    return value if isinstance(value, str) else None


def _find_by_asset_id(directory: Path, asset_id: str, depth: int) -> Path | None:
    """在 directory 下（depth 层以内）找 content.json 声明该 asset_id 的目录。"""
    try:
        children = sorted(p for p in directory.iterdir() if p.is_dir())
    except OSError:
        return None
    for child in children:
        content = child / "content.json"
        if content.exists():
            if _read_asset_id(content) == asset_id:
                return child
            continue
        if depth > 1:
            found = _find_by_asset_id(child, asset_id, depth - 1)
            if found is not None:
                return found
    return None


@lru_cache(maxsize=256)
def _cached_asset_dir(root_str: str, asset_id: str) -> str | None:
    """按 asset_id 反查目录（带缓存）：只读每个子目录的 content.json 取 id。"""
    found = _find_by_asset_id(Path(root_str), asset_id, 2)
    return str(found) if found is not None else None


def find_movie_dir(roots: Sequence[Path | str], *, asset_id: str | None = None,
                   imdb_id: str | None = None,
                   dir_name: str | None = None) -> Path | None:
    """在多处根目录里找这部片的目录（自动拼接路径的主入口）。

    查找顺序（越具体越快，命中即返回）：

    1. `dir_name` 同名目录（导入时就知道名字，最准）；
    2. 目录名以 `--<imdb_id>` 结尾（本目录布局的约定）；
    3. 逐层扫 content.json 里的 `asset.asset_id`（用户可能从上一层目录导入，
       或者目录名被改过；深度 2 层，带进程内缓存）。

    每一处根都试一遍，`settings.movie_asset_root` 与它的父目录都会传进来，
    所以"浏览到 /cache/…/movie_asset 再进 movie_asset 选片"两条路都能找到帧。
    """
    for root in roots:
        base = Path(root) if not isinstance(root, Path) else root
        if not base.is_dir():
            continue
        if dir_name:
            direct = base / dir_name
            if (direct / "content.json").exists():
                return direct
        if imdb_id:
            try:
                for child in base.iterdir():
                    if (child.is_dir() and imdb_of_dir(child.name) == imdb_id
                            and (child / "content.json").exists()):
                        return child
            except OSError:
                pass
        if asset_id:
            cached = _cached_asset_dir(str(base), asset_id)
            if cached:
                return Path(cached)
    return None


def resolve_scene_frames(roots: Sequence[Path | str], scene_id: str, *,
                         asset_id: str | None = None, imdb_id: str | None = None,
                         dir_name: str | None = None) -> tuple[Path, ...]:
    """自动找到这部片的目录 → 取该场景的帧；找不到返回空元组。"""
    movie_dir = find_movie_dir(roots, asset_id=asset_id, imdb_id=imdb_id,
                               dir_name=dir_name)
    if movie_dir is None:
        return ()
    return scene_frames_in(movie_dir / "frames", scene_id)


# ---------------------------------------------------------------- 关键帧


def pick_keyframes(frames_dir: Path, shot_range: list[int], k: int = 3) -> list[Path]:
    """在 story 的 shot 区间内等距取 k 张关键帧（无帧返回空列表）。"""
    if not shot_range or k <= 0 or not frames_dir.is_dir():
        return []
    lo, hi = min(shot_range), max(shot_range)
    files: list[Path] = []
    for path in sorted(frames_dir.iterdir()):
        m = FRAME_NAME_RE.search(path.name)
        if m and lo <= int(m.group(1)) <= hi:
            files.append(path)
    if len(files) <= k:
        return files
    if k == 1:
        return [files[len(files) // 2]]
    idx = sorted({round(i * (len(files) - 1) / (k - 1)) for i in range(k)})
    return [files[i] for i in idx]
