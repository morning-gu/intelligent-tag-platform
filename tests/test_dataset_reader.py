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
4. **根不存在**：list 回空列表不抛异常（与 eval scan_datasets 同口径）；
5. **list_asset_summaries（列表性能优化）**：单遍解析（monkeypatch
   `load_dataset_content` 计数——解析次数 == content.json 文件数，
   旧路径 list_assets + 逐个 asset_name 会翻倍）；模块级 mtime 指纹
   缓存（命中零解析；改 content.json / 新增目录 → 指纹失效重解析，
   新 title/新资产生效；`list_assets` 为其 id 投影共享同一缓存；
   编排层一次拿全）。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tagplatform.schemas import ContentJSON
from tagplatform.services.content import dataset as dataset_module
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


@pytest.fixture(autouse=True)
def _isolate_listing_cache():
    """清模块级列表缓存（`_LISTING_CACHE`）：纯内存 dict，clear 即清。

    每测试前后各清一次，缓存命中/失效断言互不串扰；实现落地前该属性
    尚不存在（getattr 容错），落地后走 clear 路径。
    """
    cache = getattr(dataset_module, "_LISTING_CACHE", None)
    if cache is not None:
        cache.clear()
    yield
    if cache is not None:
        cache.clear()


def _count_parses(monkeypatch) -> list[Path]:
    """monkeypatch `dataset.load_dataset_content` 计数（委托原函数）。

    单遍断言的探针：解析调用（含会抛错的坏 JSON）每笔记一路径——
    单遍 = 解析次数等于 content.json 文件数；旧路径（list_assets 全量
    解析 + asset_name 逐资产再解析）会多出资产数那一份。
    """
    calls: list[Path] = []
    real = dataset_module.load_dataset_content

    def counting(path: Path):
        calls.append(path)
        return real(path)

    monkeypatch.setattr(dataset_module, "load_dataset_content", counting)
    return calls


def _n_content_files(root: Path) -> int:
    """迷你数据集里 content.json 的份数（单遍解析次数的期望值）。"""
    return len(list((root / "data").glob("*/content.json")))


# ---------------------------------------------------------------- list_assets

def test_list_assets_skips_empty_and_bad_dirs(root):
    # 空目录与坏 JSON 目录都不进列表（宁缺勿崩）；结果按目录名排序
    assert DatasetReader(root).list_assets() == ["tt0000001", "tt0000002"]


def test_list_assets_missing_root(tmp_path):
    # 根不存在 → 空列表不抛异常（与 eval scan_datasets 同口径）
    assert DatasetReader(tmp_path / "nope").list_assets() == []


def test_list_assets_accepts_null_character_name(root):
    """上游角色名可为 null：资产仍进入清单，后续展示层自行过滤。"""
    payload = _UPSTREAM_TEMPLATE.format(
        tt="tt_null_name", title="Null Name Movie"
    ).replace('"name": "主角"', '"name": null')
    movie_dir = root / "data" / "tt_null_name"
    movie_dir.mkdir()
    (movie_dir / "content.json").write_text(payload, encoding="utf-8")

    summaries = DatasetReader(root).list_asset_summaries()
    assert ("tt_null_name", "Null Name Movie", 0) in [
        (s.asset_id, s.title, s.character_count) for s in summaries]
    assert load_dataset_content(
        movie_dir / "content.json").content.characters[0].name is None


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


# ------------------------------------------- list_asset_summaries（列表优化）

def test_list_asset_summaries_single_pass(root, monkeypatch):
    # ①存在且单遍：解析次数 == content.json 文件数（两好一坏 = 3，坏 JSON
    # 的失败解析也记一笔）；旧路径 list_assets + asset_name 会是 3 + 2 = 5
    parses = _count_parses(monkeypatch)
    summaries = DatasetReader(root).list_asset_summaries()
    assert _n_content_files(root) == 3
    assert len(parses) == 3
    assert all(isinstance(s, dataset_module.AssetSummary) for s in summaries)
    # 坏 JSON/空目录跳过（宁缺勿崩）+ 标题提取同遍完成
    assert [(s.asset_id, s.title) for s in summaries] == [
        ("tt0000001", "A Movie"), ("tt0000002", "B Movie")]


def test_listing_cache_hit_zero_reparse(root, monkeypatch):
    # ②缓存命中：新 reader 实例（编排层每请求新建）二次调用零解析
    parses = _count_parses(monkeypatch)
    first = DatasetReader(root).list_asset_summaries()
    assert len(parses) == 3
    # str 根（resolve 后同键）+ 新实例 → 指纹命中，直接回缓存清单
    again = DatasetReader(str(root)).list_asset_summaries()
    assert again == first
    assert len(parses) == 3  # 没有再解析


def test_listing_cache_invalidation_on_content_change(root, monkeypatch):
    # ②缓存失效：改 content.json 内容（mtime_ns 显式推进）→ 整目录
    # 重解析，且新 title 生效
    parses = _count_parses(monkeypatch)
    assert DatasetReader(root).list_asset_summaries()
    assert len(parses) == 3

    content_path = root / "data" / "tt0000001" / "content.json"
    content_path.write_text(
        _UPSTREAM_TEMPLATE.format(tt="tt0000001", title="New Title"),
        encoding="utf-8")
    st = content_path.stat()
    # 显式推进 mtime_ns（+1s）：防同 ns 窗口内改写、mtime 恰不变的失效盲区
    os.utime(content_path, ns=(st.st_mtime_ns + 1_000_000_000,) * 2)
    refreshed = DatasetReader(root).list_asset_summaries()
    assert len(parses) == 6  # 失效：3 份再单遍解析一遍
    assert ("tt0000001", "New Title") in [
        (s.asset_id, s.title) for s in refreshed]


def test_listing_cache_invalidation_on_new_asset(root, monkeypatch):
    # ②指纹含目录名集合：新增资产目录 → 失效重扫，新资产进清单
    parses = _count_parses(monkeypatch)
    DatasetReader(root).list_asset_summaries()
    assert len(parses) == 3

    new_dir = root / "data" / "tt0000003"
    new_dir.mkdir()
    (new_dir / "content.json").write_text(
        _UPSTREAM_TEMPLATE.format(tt="tt0000003", title="C Movie"),
        encoding="utf-8")
    summaries = DatasetReader(root).list_asset_summaries()
    assert len(parses) == 7  # 失效：4 份（含坏 JSON）再单遍解析一遍
    assert ("tt0000003", "C Movie") in [
        (s.asset_id, s.title) for s in summaries]


def test_listing_cache_missing_root_no_parse(tmp_path, monkeypatch):
    # 缺根：指纹为空 → 首调零解析写空缓存，再调命中仍零解析回 []
    parses = _count_parses(monkeypatch)
    reader = DatasetReader(tmp_path / "nope")
    assert reader.list_asset_summaries() == []
    assert DatasetReader(tmp_path / "nope").list_asset_summaries() == []
    assert parses == []


def test_list_asset_summaries_bad_dirs_and_title_fallback(root, monkeypatch):
    # ③坏 JSON/空目录跳过、title 回退目录名——单遍改造后语义零漂移：
    # 空标题的可加载资产 title 回退目录名（与 asset_name 同口径）
    blank = root / "data" / "tt_blank"
    blank.mkdir()
    (blank / "content.json").write_text(
        _UPSTREAM_TEMPLATE.format(tt="tt_blank", title=""), encoding="utf-8")
    parses = _count_parses(monkeypatch)
    summaries = DatasetReader(root).list_asset_summaries()
    assert [(s.asset_id, s.title) for s in summaries] == [
        ("tt0000001", "A Movie"),
        ("tt0000002", "B Movie"),
        ("tt_blank", "tt_blank"),  # 空标题 → 回退目录名
    ]
    # 解析发生在全部 4 份 content.json 上（tt_bad 失败被跳过；tt_empty
    # 没有 content.json，根本不进 glob）
    assert len(parses) == 4


def test_list_assets_projects_summaries(root, monkeypatch):
    # ④list_assets() = summaries 的 asset_id 投影，共享同一缓存（合计
    # 仍只解析一遍）
    parses = _count_parses(monkeypatch)
    reader = DatasetReader(root)
    assert reader.list_assets() == ["tt0000001", "tt0000002"]
    assert reader.list_assets() == [
        s.asset_id for s in reader.list_asset_summaries()]
    assert len(parses) == 3


def test_orchestration_listing_single_parse(root, monkeypatch):
    # 编排层一次拿全：list_assets(state) 整份清单只解析一遍（旧路径
    # list_assets + 逐资产 asset_name 双解析 = 3 + 2 = 5）
    from tagplatform.orchestration.content import (
        DatasetRootState,
        list_assets as list_assets_usecase,
    )
    parses = _count_parses(monkeypatch)
    out = list_assets_usecase(DatasetRootState(str(root)))
    assert [(o.asset_id, o.title) for o in out] == [
        ("tt0000001", "A Movie"), ("tt0000002", "B Movie")]
    assert len(parses) == 3
