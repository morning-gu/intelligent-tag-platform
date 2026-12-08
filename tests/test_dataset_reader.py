"""content.dataset 纯读助手单测（数据层重构 Task 5）。

`load_dataset_content` / `DatasetReader` 是 eval 与 generation 共用的数据集
content 读入口（零 DB、纯文件系统读；speak_id→speaker_id 改名收编于此，
eval 侧 `load_movie_content` 改为委托本模块——行为逐字不变）。夹具在
tmp_path 搭迷你数据集（绝不扫 /cache/*）：

1. **list = 可加载集合**：扫 `data/*/content.json`，空目录（没有
   content.json）与坏 JSON 目录都跳过（宁缺勿崩——列表里出现的
   asset_id 保证 load 得到）；
2. **load**：上游模板形态 → 平台内部 ContentJSON，台词 `speak_id`
   统一改名；缺失 → FileNotFoundError；
3. **asset_name**：content 标题字段，读不出（缺失/坏 JSON）回退目录名；
4. **根不存在**：list 回空列表不抛异常（与 eval scan_datasets 同口径）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tagplatform.schemas import ContentJSON
from tagplatform.services.content.dataset import (
    DatasetReader,
    load_dataset_content,
)

# 与 test_closed_eval 同款上游模板：台词字段用 speak_id（远端数据集笔误，
# 读入口统一改名——收编前后行为钉死用同一份输入）
_UPSTREAM_TEMPLATE = """{{
  "schema_version": "1.0",
  "asset": {{"asset_id": "{tt}", "asset_type": "movie", "title": "{title}"}},
  "content": {{
    "description": "一部测试影片的整体剧情描述。",
    "characters": [{{"character_id": "character_001", "name": "主角"}}],
    "scenes": [
      {{
        "scene_id": "scene_001", "start_ms": 0, "end_ms": 60000,
        "description": "开场对话。",
        "dialogues": [
          {{"dialogue_id": "d1", "speak_id": "character_001", "text": "你好。",
             "start_ms": 1000, "end_ms": 2000}}
        ]
      }}
    ]
  }}
}}
"""


def _write_mini_dataset(root: Path) -> None:
    """迷你数据集：两个正常 tt 目录 + 一个空目录 + 一个坏 JSON 目录。"""
    data = root / "data"
    for tt, title in (("tt0000001", "A Movie"), ("tt0000002", "B Movie")):
        movie_dir = data / tt
        movie_dir.mkdir(parents=True, exist_ok=True)
        (movie_dir / "content.json").write_text(
            _UPSTREAM_TEMPLATE.format(tt=tt, title=title), encoding="utf-8")
    (data / "tt_empty").mkdir()  # 空目录：没有 content.json
    bad = data / "tt_bad"
    bad.mkdir()
    (bad / "content.json").write_text('{"schema_version": 截断的坏 JSON',
                                       encoding="utf-8")


@pytest.fixture
def root(tmp_path) -> Path:
    """临时数据集根（Path）：每测试独立一套迷你数据集。"""
    _write_mini_dataset(tmp_path)
    return tmp_path


# ---------------------------------------------------------------- list_assets

def test_list_assets_skips_empty_and_bad_dirs(root):
    # 空目录与坏 JSON 目录都不进列表（宁缺勿崩）；结果按目录名排序
    assert DatasetReader(root).list_assets() == ["tt0000001", "tt0000002"]


def test_list_assets_missing_root(tmp_path):
    # 根不存在 → 空列表不抛异常（与 eval scan_datasets 同口径）
    assert DatasetReader(tmp_path / "nope").list_assets() == []


# ---------------------------------------------------------------- load

def test_load_returns_content_json_with_rename(root):
    # str 根同样收（__init__ 契约 str | Path）
    reader = DatasetReader(str(root))
    content = reader.load("tt0000001")
    assert isinstance(content, ContentJSON)
    d = content.content.scenes[0].dialogues[0]
    # speak_id 改名后按角色表反查真名：说话人不得退化成「未知」或裸 id
    assert d.speaker == "主角"
    assert d.speaker_name == "主角"
    assert d.speaker_id == "character_001"


def test_load_missing_raises_file_not_found(root):
    with pytest.raises(FileNotFoundError):
        DatasetReader(root).load("tt9999")


def test_load_dataset_content_shared_function(root):
    # 共享纯函数直调（eval load_movie_content 的收编本体）：文件路径进、
    # ContentJSON 出，改名逻辑照旧
    content = load_dataset_content(root / "data" / "tt0000002" / "content.json")
    assert content.asset.title == "B Movie"
    assert content.content.scenes[0].dialogues[0].speaker_id == "character_001"


def test_load_dataset_content_missing_raises_file_not_found(root):
    with pytest.raises(FileNotFoundError):
        load_dataset_content(root / "data" / "tt9999" / "content.json")


# ---------------------------------------------------------------- asset_name

def test_asset_name_title_and_dir_fallback(root):
    reader = DatasetReader(root)
    assert reader.asset_name("tt0000001") == "A Movie"
    # 读不出标题（缺失/坏 JSON/空目录）→ 回退目录名
    assert reader.asset_name("tt9999") == "tt9999"
    assert reader.asset_name("tt_bad") == "tt_bad"
    assert reader.asset_name("tt_empty") == "tt_empty"
