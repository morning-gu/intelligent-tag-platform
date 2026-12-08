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
- `DatasetReader`：数据集根的资产发现与逐片加载。`list_assets` 扫
  `data/*/content.json`，**缺 content.json 的目录与坏 JSON 目录都跳过**
  （宁缺勿崩：列表 = 可加载集合的硬不变量）；`load` 缺失 →
  FileNotFoundError；`asset_name` 取 content 标题，读不出回退目录名。

分层红线：纯文件系统读，零 DB、不 import fastapi（设计文档 §9.4）；
数据集根只读。不做进程内缓存（评测/生成侧各自按需包缓存，见
`eval/dataset` 的 _GT_CACHE/_TITLE_CACHE）。
"""
from __future__ import annotations

import json
from pathlib import Path

from tagplatform.schemas.content import ContentJSON
from tagplatform.services.content.content_io import load_content

__all__ = ["DatasetReader", "load_dataset_content"]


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
    _rename_speak_id(data)
    return load_content(json.dumps(data, ensure_ascii=False))


class DatasetReader:
    """数据集根（`data/<asset_id>/content.json` 布局）的资产读器。

    eval / generation 共用的纯文件系统读入口：发现（list_assets）、加载
    （load）、显示名（asset_name）。零 DB、根只读、无缓存。
    """

    def __init__(self, root: str | Path):
        self._root = Path(root)

    def list_assets(self) -> list[str]:
        """扫 `root/data/*/content.json` → 可加载 asset_id 列表（排序）。

        缺 content.json 的目录与坏 JSON（解析/校验失败）目录都跳过——
        列表里出现的 asset_id 保证 `load` 得到（宁缺勿崩，与 eval 扫描
        gt 的口径一致）；`data/` 不存在 → 空列表。
        """
        assets: list[str] = []
        for path in sorted((self._root / "data").glob("*/content.json")):
            try:
                load_dataset_content(path)
            except (OSError, ValueError):
                continue  # 坏 JSON / 读不了：跳过该目录（宁缺勿崩）
            assets.append(path.parent.name)
        return assets

    def load(self, asset_id: str) -> ContentJSON:
        """`data/<asset_id>/content.json` → 平台内部 ContentJSON。

        缺失 → FileNotFoundError（调用方按"该资产不可用"处理）。
        """
        return load_dataset_content(self._root / "data" / asset_id
                                    / "content.json")

    def asset_name(self, asset_id: str) -> str:
        """显示名：content 标题字段；读不出（缺失/坏 JSON）回退目录名。"""
        try:
            return self.load(asset_id).asset.title or asset_id
        except (OSError, ValueError):
            return asset_id
