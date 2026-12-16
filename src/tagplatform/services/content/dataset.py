"""数据集目录的 content 纯读助手（零 DB，跨域共享）。

收编来源：闭环评测 `services/eval/dataset.py` 的影片内容读路径（文件 →
`content_io.load_content` + `speak_id→speaker_id` 改名）——eval 与
generation 都要读数据集 content，读入口只能有一份（改名逻辑散两处必漏改）。
Task 5 起 eval 的 `load_movie_content` 委托本模块，行为逐字不变。

布局契约（与 /cache/MovieTags 一致）：数据集根下 `data/<asset_id>/content.json`。

- `load_dataset_content(path)`：读一份 content.json 文件 → 平台内部
  ContentJSON。台词 `speak_id`（远端数据集笔误）统一改名 `speaker_id`
  ——不改名会被上游模型的 extra=ignore 静默吞掉、说话人退化成
  「未知说话人」；
- `DatasetReader`：数据集根的资产发现与逐片加载。资产发现（`list_asset_summaries`
  / 其 id 投影 `list_assets`）扫 `data/*/content.json`，**缺 content.json
  的目录与坏 JSON 目录都跳过**（宁缺勿崩：列表 = 可加载集合的硬不变量），
  **单遍**解析同时完成可加载性过滤与标题提取；`load` 缺失 →
  FileNotFoundError；`asset_name` 取 content 标题，读不出回退目录名。

分层红线：纯文件系统读，零 DB、不 import fastapi（设计文档 §9.4）；
数据集根只读。缓存分两层：**清单级**（`list_asset_summaries`）带
mtime_ns+size 指纹的进程内缓存（`_LISTING_CACHE`）——列表页/生成弹窗
每请求全量解析 content.json 太慢，指纹 stat 毫秒级、命中零解析；
**内容级**（load/asset_name）不缓存，评测/生成侧各自按需包缓存（见
`eval/dataset` 的 _GT_CACHE/_TITLE_CACHE）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from tagplatform.schemas.content import ContentJSON
from tagplatform.services.content.content_io import load_content

__all__ = ["AssetSummary", "DatasetReader", "load_dataset_content"]


@dataclass(frozen=True)
class AssetSummary:
    """资产摘要行：目录名（asset_id）、显示标题及基本统计（时长/角色数/场景数）。

    `list_asset_summaries` 的产物与缓存载荷——列表页/生成弹窗的资产
    清单只需要这些摘要字段，无需整份 ContentJSON。角色数按可展示的
    非空角色名统计（上游 name=null 的角色不进入前端角色表）。
    """

    asset_id: str
    title: str
    duration_ms: int | None = None
    character_count: int = 0
    scene_count: int = 0


def _rename_speak_id(data: dict) -> None:
    """把台词的 `speak_id` 键改名为平台契约的 `speaker_id`（就地改）。

    远端数据集的 content.json 台词字段是 `speak_id`（spec §4 记录的已知
    差异），平台上游 schema 是 `speaker_id`；不改名会被上游模型的
    extra="ignore" 静默吞掉，说话人退化成「未知说话人」。浅遍历
    content.scenes[*].dialogues[*]，键存在才改。
    """
    content = data.get("content")
    if not isinstance(content, dict):
        return
    for scene in content.get("scenes") or []:
        if not isinstance(scene, dict):
            continue
        for dialogue in scene.get("dialogues") or []:
            if isinstance(dialogue, dict) and "speak_id" in dialogue:
                dialogue["speaker_id"] = dialogue.pop("speak_id")


def load_dataset_content(path: Path) -> ContentJSON:
    """读一份 content.json 文件 → 平台内部 ContentJSON。

    读 JSON 后先改 `speak_id` → `speaker_id`，再交 `content_io.load_content`
    （上游形态自动识别转换；平台内部形态的旧数据同样可读）。文件缺失由
    open 抛 FileNotFoundError（调用方按"该资产不可用"处理）。
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"影片内容必须是 JSON 对象：{path}")
    _rename_speak_id(data)
    return load_content(json.dumps(data, ensure_ascii=False))


#: 资产清单指纹：`data/*/content.json` 的 (目录名, mtime_ns, size) 元组。
#: 排序保证稳定（glob 顺序不保证跨平台/跨调用一致）；mtime_ns+size 双
#: 因子同 eval gt 表口径（见 `services/eval/dataset.py` 的 _GT_CACHE
#: 注释——size 防同 ns 窗口内改写 mtime 恰不变的失效盲区）。
_ListingFingerprint = tuple[tuple[str, int, int], ...]

#: 清单缓存：resolve 后的根路径 → (指纹, AssetSummary 清单)。
#: 指纹（stat 而非解析，毫秒级）变化即整目录重解析；命中直接回缓存
#: 清单（零 content.json 解析）。纯内存 dict、零 DB：线程安全靠单键
#: 赋值的原子性——并发读到旧值最多多解析一遍（结果一致），无害；
#: 测试间隔离直接 clear（见 tests/test_dataset_reader.py 的 autouse 夹具）。
_LISTING_CACHE: dict[str, tuple[_ListingFingerprint, list[AssetSummary]]] = {}


class DatasetReader:
    """数据集根（`data/<asset_id>/content.json` 布局）的资产读器。

    eval / generation / API 浏览共用的纯文件系统读入口：发现
    （list_asset_summaries / list_assets，共享 mtime 指纹缓存）、加载
    （load）、显示名（asset_name）。零 DB、根只读；load/asset_name 不
    走缓存（评测/生成侧各自按需包缓存）。
    """

    def __init__(self, root: str | Path):
        self._root = Path(root) if root else None

    def list_asset_summaries(self) -> list[AssetSummary]:
        """扫 `root/data/*/content.json` → 资产摘要清单（按 asset_id 排序）。

        **单遍解析**：一次 `load_dataset_content` 同时完成可加载性过滤
        与标题提取（旧路径 list_assets 全量解析 + asset_name 逐资产再
        解析）。缺 content.json 的目录与坏 JSON（解析/校验失败）目录都
        跳过——清单里出现的 asset_id 保证 `load` 得到（宁缺勿崩）；
        标题读不出/为空回退目录名（与 asset_name 同口径）；
        `data/` 不存在 → 空清单。

        结果按 (mtime_ns, size) 指纹缓存在模块级 `_LISTING_CACHE`（键 =
        `Path(root).resolve()`）：命中零解析直接回缓存清单，未命中单遍
        解析后写入（新 reader 实例共享同键缓存）。返回值为缓存共享
        清单，调用方只读、不得就地修改。
        """
        if self._root is None:
            return []
        cache_key = str(self._root.resolve())
        data_dir = self._root / "data"
        fingerprint = self._listing_fingerprint(data_dir)
        cached = _LISTING_CACHE.get(cache_key)
        if cached is not None and cached[0] == fingerprint:
            return cached[1]
        summaries = self._scan_summaries(data_dir)
        # 单键赋值原子：并发写后到者胜，两份结果一致（同指纹同目录树）
        _LISTING_CACHE[cache_key] = (fingerprint, summaries)
        return summaries

    def list_assets(self) -> list[str]:
        """扫 `root/data/*/content.json` → 可加载 asset_id 列表（排序）。

        缺 content.json 的目录与坏 JSON（解析/校验失败）目录都跳过——
        列表里出现的 asset_id 保证 `load` 得到（宁缺勿崩，与 eval 扫描
        gt 的口径一致）；`data/` 不存在 → 空列表。内部为
        `list_asset_summaries` 的 asset_id 投影（共享同一份指纹缓存，
        签名不变）。
        """
        return [summary.asset_id for summary in self.list_asset_summaries()]

    def _listing_fingerprint(self, data_dir: Path) -> _ListingFingerprint:
        """清单指纹：每份 content.json 的 (目录名, mtime_ns, size) 排序元组。

        只 stat 不解析（毫秒级）；stat 失败（并发删除等）的文件不进
        指纹——真删了下一轮指纹即变，缓存自愈。
        """
        entries: list[tuple[str, int, int]] = []
        for path in data_dir.glob("*/content.json"):
            try:
                st = path.stat()
            except OSError:
                continue
            entries.append((path.parent.name, st.st_mtime_ns, st.st_size))
        return tuple(sorted(entries))

    def _scan_summaries(self, data_dir: Path) -> list[AssetSummary]:
        """单遍解析（不碰缓存）：扫 → 逐份解析 → 过滤与摘要一次拿全。"""
        summaries: list[AssetSummary] = []
        for path in sorted(data_dir.glob("*/content.json")):
            try:
                content = load_dataset_content(path)
            except (OSError, ValueError):
                continue  # 坏 JSON / 读不了：跳过该目录（宁缺勿崩）
            title = content.asset.title or path.parent.name
            scenes = content.content.scenes
            duration_ms = content.asset.duration_ms
            if duration_ms is None and scenes:
                max_end = max((s.time_range.end_ms for s in scenes), default=0)
                duration_ms = max_end if max_end > 0 else None
            named_characters = sum(1 for ch in content.content.characters if ch.name)
            summaries.append(AssetSummary(
                asset_id=path.parent.name,
                title=title,
                duration_ms=duration_ms,
                character_count=named_characters,
                scene_count=len(scenes),
            ))
        return summaries

    def asset_dir(self, asset_id: str) -> Path:
        """本数据集中存放该影片 content.json 和 frames/ 的目录。"""
        if self._root is None:
            raise FileNotFoundError("未配置数据集根目录")
        return self._root / "data" / asset_id

    def load(self, asset_id: str) -> ContentJSON:
        """`data/<asset_id>/content.json` → 平台内部 ContentJSON。

        缺失 → FileNotFoundError（调用方按"该资产不可用"处理）。
        """
        return load_dataset_content(self.asset_dir(asset_id) / "content.json")

    def asset_name(self, asset_id: str) -> str:
        """显示名：content 标题字段；读不出（缺失/坏 JSON）回退目录名。"""
        try:
            return self.load(asset_id).asset.title or asset_id
        except (OSError, ValueError):
            return asset_id
