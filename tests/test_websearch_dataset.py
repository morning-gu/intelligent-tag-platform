"""联网评测数据集层（v6 Task 7）：新格式真值读取与数据集发现的单测。

联网评测真值是 `gt/*.csv` 三列 `movieId,dirName,tagName`（一行一个标签），
与闭环格式 `movieId,tagId,relevance` 不同形——两边扫描都按首行表头判合法
性，同一份文件只会出现在其中一个列表里（互不可见，闭环扫描不用改）。
"""

from __future__ import annotations

import pytest

from tagplatform.services.eval.dataset import (
    load_websearch_gt,
    scan_websearch_datasets,
    websearch_movie_entries,
)


def test_load_websearch_gt_tolerates_bom_crlf_and_duplicates(tmp_path):
    # ﻿ 即 BOM：utf-8-sig 读取剥掉；CRLF、空行、重复行都不影响归一
    path = tmp_path / "websearch.csv"
    path.write_bytes("﻿movieId,dirName,tagName\r\ntt1,素材来源,小说改编\r\n\r\n"
                    "tt1,素材来源,小说改编\r\n"
                    "tt1,获奖情况/荣誉,第33届金鸡奖最佳影片\r\n".encode("utf-8"))
    assert load_websearch_gt(str(path)) == {
        "tt1": {"素材来源": ["小说改编"], "获奖情况/荣誉": ["第33届金鸡奖最佳影片"]}}


def test_load_websearch_gt_rejects_closed_format(tmp_path):
    closed = tmp_path / "emotion.csv"  # 闭环格式：表头 movieId,tagId,relevance
    closed.write_text("movieId,tagId,relevance\ntt1,t1,0.9\n", encoding="utf-8")
    assert load_websearch_gt(str(closed)) is None


def test_load_websearch_gt_returns_none_for_non_utf8_file(tmp_path):
    # 非 UTF-8 编码（Windows Excel 导出的 GBK 款）→ None：宁缺勿崩，不炸列表
    gbk_bytes = "movieId,dirName,tagName\ntt1,素材来源,小说改编\n".encode("gbk")
    gbk = tmp_path / "gbk.csv"
    gbk.write_bytes(gbk_bytes)
    assert load_websearch_gt(str(gbk)) is None
    # 同一份坏文件混在 gt/ 里：联网扫描只收合法那份，其余不受影响
    gt = tmp_path / "gt"
    gt.mkdir()
    (gt / "gbk.csv").write_bytes(gbk_bytes)
    (gt / "websearch.csv").write_text(
        "movieId,dirName,tagName\ntt1,素材来源,小说改编\n", encoding="utf-8")
    assert [i.id for i in scan_websearch_datasets(str(tmp_path))] == ["websearch"]


def test_scan_websearch_datasets_skips_closed_files(tmp_path):
    # gt/ 下同时放闭环格式与新格式各一份，另有一个 data/tt1/content.json
    gt = tmp_path / "gt"
    gt.mkdir()
    (gt / "emotion.csv").write_text(
        "movieId,tagId,relevance\ntt1,t1,0.9\n", encoding="utf-8")
    (gt / "websearch.csv").write_text(
        "movieId,dirName,tagName\ntt1,素材来源,小说改编\n", encoding="utf-8")
    movie_dir = tmp_path / "data" / "tt1"
    movie_dir.mkdir(parents=True)
    (movie_dir / "content.json").write_text(
        '{"asset": {"asset_id": "tt1", "title": "测试影片"}}', encoding="utf-8")
    infos = scan_websearch_datasets(str(tmp_path))
    assert [i.id for i in infos] == ["websearch"]
    assert infos[0].usable_movies == ["tt1"]


def test_scan_websearch_datasets_counts_movies_and_dir_tag_combos(tmp_path):
    # n_movies = 真值影片数；n_tags = 不同（目录, 标签）组合数（跨影片去重）
    gt = tmp_path / "gt"
    gt.mkdir()
    (gt / "websearch.csv").write_text(
        "movieId,dirName,tagName\n"
        "tt1,素材来源,小说改编\n"
        "tt1,获奖情况/荣誉,第33届金鸡奖最佳影片\n"
        "tt2,素材来源,小说改编\n",  # 同（目录, 标签）跨影片复用 → 只算一条
        encoding="utf-8")
    infos = scan_websearch_datasets(str(tmp_path))
    assert [(i.n_movies, i.n_tags) for i in infos] == [(2, 2)]
    assert infos[0].usable_movies == []  # 无 content.json → 全不可评


def test_websearch_movie_entries_titles(tmp_path):
    # 选片列表条目：片名读 data/<movieId>/content.json 的 asset.title
    gt = tmp_path / "gt"
    gt.mkdir()
    (gt / "websearch.csv").write_text(
        "movieId,dirName,tagName\ntt1,素材来源,小说改编\n", encoding="utf-8")
    movie_dir = tmp_path / "data" / "tt1"
    movie_dir.mkdir(parents=True)
    (movie_dir / "content.json").write_text(
        '{"asset": {"asset_id": "tt1", "title": "测试影片"}}', encoding="utf-8")
    assert websearch_movie_entries(str(tmp_path), "websearch") == [
        {"tt": "tt1", "title": "测试影片"}]


def test_websearch_movie_entries_unknown_dataset_raises(tmp_path):
    (tmp_path / "gt").mkdir()
    with pytest.raises(ValueError):
        websearch_movie_entries(str(tmp_path), "nope")
