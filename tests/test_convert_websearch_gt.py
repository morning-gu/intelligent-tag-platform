"""旧联网真值转换脚本的单测：改名对应、固定值目录过滤与幂等落盘。

`scripts/convert_websearch_gt.py` 把 v2 机器生成的旧真值（`websearch-scores.csv`
的 `movieId,tagId,relevance` + `tag-categories.csv` 的 `tagId,tag,category`）
转成联网评测（v6）的 `movieId,dirName,tagName` 形制。容易写错的三件事钉在
这里：

1. **改名对应**——旧名「民间传说/神话改编」在新库改叫「民间传说改编」，
   改名必须发生在按库过滤**之前**，否则会被当成"库里没有"整行去掉；
2. **过滤只对固定值目录生效**——素材来源目录下全是 val_fixed，名称不在库
   清单里的行直接去掉；获奖情况/荣誉是 val_generalized 目录，真值名称（具
   体奖项）全部保留，不按库清单过滤；
3. **幂等**——同一输出路径重复运行，文件内容不变；旧真值文件不改动。

库用仓库内 `docs/movietags-online.xlsx` 的字节（联网流程的正式标签库），
产出用 Task 7 的 `load_websearch_gt` 读回来验证——转换结果必须能直接当
联网评测的真值用。
"""

from __future__ import annotations

import csv
import importlib.util
from pathlib import Path

import pytest

from tagplatform.services.eval.dataset import load_websearch_gt
from tagplatform.services.tags.library_xlsx import library_from_xlsx

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "convert_websearch_gt.py"
LIBRARY_XLSX = REPO_ROOT / "docs" / "movietags-online.xlsx"


def _load_script():
    """按路径导入脚本（它在 scripts/ 下，不是包）。"""
    spec = importlib.util.spec_from_file_location("convert_websearch_gt", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


@pytest.fixture(scope="module")
def library():
    return library_from_xlsx(LIBRARY_XLSX.read_bytes())


def _write_csv(path: Path, header: list[str], rows) -> None:
    """带 BOM 写 CSV（旧真值文件按 Excel 口味的 utf-8-sig 落盘）。"""
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


@pytest.fixture
def gt_files(tmp_path):
    """合成旧真值：四行打分 + 分类表（含一行与联网转换无关的闭环行）。"""
    gt_dir = tmp_path / "gt"
    gt_dir.mkdir()
    scores = gt_dir / "websearch-scores.csv"
    categories = gt_dir / "tag-categories.csv"
    _write_csv(scores, ["movieId", "tagId", "relevance"], [
        ["tt1", "9001", "1.0"],  # 民间传说/神话改编 → 改名后保留
        ["tt1", "9002", "1.0"],  # 影视作品改编 → 新库没有，去掉
        ["tt1", "9003", "1.0"],  # 真实人物传记改编 → 新库没有，去掉
        ["tt1", "9004", "1.0"],  # 具体奖项 → 泛化值目录，名称保留
    ])
    _write_csv(categories,
               ["tagId", "tag", "category", "movies_rel_gt_0.4"], [
        ["101", "动作片", "genre", 0],  # 闭环真值的行：category 不在映射里
        ["9001", "民间传说/神话改编", "source_material", 0],
        ["9002", "影视作品改编", "source_material", 0],
        ["9003", "真实人物传记改编", "source_material", 0],
        ["9004", "第44届奥斯卡金像奖最佳影片", "award", 0],
    ])
    return scores, categories


def test_convert_renames_and_drops_names_missing_from_library(
        script, library, gt_files):
    scores, categories = gt_files
    rows, dropped = script.convert(scores, categories, library)
    assert ("tt1", "素材来源", "民间传说改编") in rows          # 改名对应
    assert dropped == {"影视作品改编": 1, "真实人物传记改编": 1}
    assert ("tt1", "获奖情况/荣誉", "第44届奥斯卡金像奖最佳影片") in rows
    # 库外名称的行去掉后只剩两行，且按影片、目录、名称排序
    #（素材 U+7D20 < 获 U+83B7，按码点素材在前）
    assert rows == [
        ("tt1", "素材来源", "民间传说改编"),
        ("tt1", "获奖情况/荣誉", "第44届奥斯卡金像奖最佳影片"),
    ]


def test_convert_is_idempotent(script, gt_files, tmp_path, capsys):
    scores, categories = gt_files
    # 第一遍走默认输出路径（root/gt/websearch.csv）
    assert script.main([str(tmp_path), "--library", str(LIBRARY_XLSX)]) == 0
    printed = capsys.readouterr().out
    assert "获奖情况/荣誉: 1 行" in printed
    assert "素材来源: 1 行" in printed
    assert "影视作品改编: 1 条" in printed
    output = tmp_path / "gt" / "websearch.csv"
    first = output.read_bytes()

    # 第二遍显式给相对输出路径（按数据集根解析）——覆盖写，内容不变
    scores_before = scores.read_bytes()
    categories_before = categories.read_bytes()
    assert script.main([str(tmp_path), "--library", str(LIBRARY_XLSX),
                        "--output", "gt/websearch.csv"]) == 0
    assert output.read_bytes() == first
    # 旧真值文件不改动
    assert scores.read_bytes() == scores_before
    assert categories.read_bytes() == categories_before


def test_output_is_readable_by_websearch_eval(script, gt_files, tmp_path):
    scores, _categories = gt_files
    assert script.main([str(tmp_path), "--library", str(LIBRARY_XLSX)]) == 0
    table = load_websearch_gt(str(tmp_path / "gt" / "websearch.csv"))
    assert table == {
        "tt1": {"素材来源": ["民间传说改编"],
                "获奖情况/荣誉": ["第44届奥斯卡金像奖最佳影片"]},
    }
