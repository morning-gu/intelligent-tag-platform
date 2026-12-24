"""百科直连检索实验（baike_direct）的单测与 producer 分支测试。

直连是 env 门控的增益路径：开关不开、映射缺 tt、抓取失败都回落博查；
producer 测试用「博查传输一被调用就抛错」的桩保证直连生效时检索桩
绝不被触碰。
"""

from __future__ import annotations

import csv

import pytest

from tagplatform.services.generation.websearch import baike_direct
from tagplatform.services.generation.websearch.producer import WebSearchProducer
from tagplatform.settings import Settings

from conftest import MOCK_EMBEDDER, MOCK_LLM
from tests.test_websearch_v6 import _produce_v6, _seed_library_v6

#: 让假页面正文超过 500 字最小长度门槛的填充行
_PAD = "\n".join(f"填充内容第{i}行，用于让页面正文超过最小长度门槛。"
                 for i in range(40))


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("TAGPLT_WEBSEARCH_SOURCE_MODE", raising=False)
    monkeypatch.delenv("TAGPLT_WEBSEARCH_BAIKE_TITLES", raising=False)
    baike_direct._title_map.cache_clear()
    yield
    baike_direct._title_map.cache_clear()


def _write_map(tmp_path, rows: dict[str, str]) -> str:
    path = tmp_path / "baike-titles.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["movieId", "cn_title"])
        for tt, cn in rows.items():
            writer.writerow([tt, cn])
    return str(path)


def _fake_page(lemma: str, text: str):
    return lambda cn: (lemma, text)


def test_enabled_requires_both_env_vars(monkeypatch, tmp_path):
    assert baike_direct.enabled() is False
    monkeypatch.setenv("TAGPLT_WEBSEARCH_SOURCE_MODE", "baike_direct")
    assert baike_direct.enabled() is False
    monkeypatch.setenv("TAGPLT_WEBSEARCH_BAIKE_TITLES",
                       _write_map(tmp_path, {}))
    assert baike_direct.enabled() is True


def test_build_hit_none_without_mapping(monkeypatch, tmp_path):
    monkeypatch.setenv("TAGPLT_WEBSEARCH_SOURCE_MODE", "baike_direct")
    monkeypatch.setenv("TAGPLT_WEBSEARCH_BAIKE_TITLES",
                       _write_map(tmp_path, {"tt_other": "其他"}))
    assert baike_direct.build_hit("tt_missing", "X", "获奖情况/荣誉") is None


def test_build_hit_awards_slice(monkeypatch, tmp_path):
    monkeypatch.setenv("TAGPLT_WEBSEARCH_SOURCE_MODE", "baike_direct")
    monkeypatch.setenv("TAGPLT_WEBSEARCH_BAIKE_TITLES",
                       _write_map(tmp_path, {"tt0001": "某片"}))
    page = ("片头导航\n获奖情况/荣誉页面其他内容\n主要奖项：第X届某奖 最佳影片\n"
            "剧情简介\n情节文字\n获奖记录\n奖项表行一\n奖项表行二\n幕后制作\n"
            "拍摄花絮\n影片评价\n正文结尾\n" + _PAD)
    monkeypatch.setattr(baike_direct, "_fetch_page_text",
                        _fake_page("某片（1984年电影）", page))
    hit = baike_direct.build_hit("tt0001", "Some Film", "获奖情况/荣誉")
    assert hit is not None
    assert hit.source == "baike_direct"
    assert "某片（1984年电影）" in hit.title
    assert "主要奖项：第X届某奖 最佳影片" in hit.text
    assert "奖项表行一" in hit.text
    assert "幕后制作" not in hit.text.split("获奖记录")[1]
    assert hit.url.endswith("/item/%E6%9F%90%E7%89%87")


def test_build_hit_material_uses_plot_and_making(monkeypatch, tmp_path):
    monkeypatch.setenv("TAGPLT_WEBSEARCH_SOURCE_MODE", "baike_direct")
    monkeypatch.setenv("TAGPLT_WEBSEARCH_BAIKE_TITLES",
                       _write_map(tmp_path, {"tt0002": "某片二"}))
    page = ("导航\n剧情简介\n改编自同名小说的故事\n幕后制作\n创作背景文字\n"
            "影片评价\n结尾\n" + _PAD)
    monkeypatch.setattr(baike_direct, "_fetch_page_text",
                        _fake_page("某片二（1990年电影）", page))
    hit = baike_direct.build_hit("tt0002", "Some Film 2", "素材来源")
    assert hit is not None
    assert "改编自同名小说的故事" in hit.text
    assert "创作背景文字" in hit.text
    assert "影片评价" not in hit.text


def test_build_hit_fetch_failure_returns_none(monkeypatch, tmp_path):
    monkeypatch.setenv("TAGPLT_WEBSEARCH_SOURCE_MODE", "baike_direct")
    monkeypatch.setenv("TAGPLT_WEBSEARCH_BAIKE_TITLES",
                       _write_map(tmp_path, {"tt0003": "某片三"}))
    monkeypatch.setattr(baike_direct, "_fetch_page_text", lambda cn: None)
    assert baike_direct.build_hit("tt0003", "X", "获奖情况/荣誉") is None


class _RecordingLLM:
    """MockLLM 去零网络能力位并记录 prompt（与 v6 测试同形）。"""

    model = "mock-1"
    zero_network = False

    def __init__(self):
        self.prompts = []

    def complete(self, messages, run_id, json_mode=True):
        self.prompts.append(messages[0]["content"])
        return MOCK_LLM.complete(messages, run_id)


def test_v6_custom_uses_direct_hit_and_never_touches_bocha(
        monkeypatch, tmp_path, content_fixture):
    """直连生效：首跳资料来自词条页，博查传输一被调用即抛错（绝不触碰）。"""
    _seed_library_v6()
    monkeypatch.setenv("TAGPLT_WEBSEARCH_SOURCE_MODE", "baike_direct")
    monkeypatch.setenv("TAGPLT_WEBSEARCH_BAIKE_TITLES",
                       _write_map(tmp_path, {"movie_001": "种子影片"}))
    page = ("导航\n主要奖项：第N届测试奖 最佳影片\n获奖记录\n第N届测试奖 最佳影片 获奖\n"
            "幕后制作\n花絮\n" + _PAD)
    monkeypatch.setattr(baike_direct, "_fetch_page_text",
                        _fake_page("种子影片（1984年电影）", page))

    def _boom(url, headers, body):
        raise AssertionError("直连生效时不应调用博查检索")

    audit = {}
    produced = _produce_v6(content_fixture, _boom, _RecordingLLM(), audit=audit)
    assert audit["directories"], "应有目录审计条目"
    award_entry = next(e for e in audit["directories"]
                       if e["dir_name"] == "获奖情况/荣誉")
    assert any("baike直连" in q for q in award_entry["queries"])
    assert award_entry["hits"], "直连资料应进审计命中"
    assert all("种子影片" in h["title"] for h in award_entry["hits"])
    assert produced, "mock 归纳基于直连资料应正常产出"
