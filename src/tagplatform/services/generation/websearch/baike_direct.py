"""百科词条直连检索（实验开关，2026-12-18）。

背景：博查网页搜索探针结论——《英文片名》+目录名与中文片名查询都稳定
拿不到影片自己的百科页（英文→无关颁奖新闻；中文→同名音乐/游戏内容），
获奖目录 47 部 GT 片 29 部零产出。而 `wapbaike.baidu.com/item/<中文词条名>`
可直连，正文含获奖记录/幕后制作等章节。本模块按 tt→中文词条名映射直抓
词条页，抽取相关章节合成单条 SearchHit 供归纳 prompt 使用；抓取失败由
producer 回落博查检索。

启用条件（全部满足）：
- env `TAGPLT_WEBSEARCH_SOURCE_MODE=baike_direct`；
- env `TAGPLT_WEBSEARCH_BAIKE_TITLES` 指向映射 CSV（movieId,cn_title）；
- 仅 v6 + 定制关键字模式（生成模式不受影响）；v5 流程不受影响。

分层红线：本模块不 import fastapi；fetch 失败一律返回 None（调用方回落），
不抛异常——直连是增益路径，不是正确性依赖。
"""

from __future__ import annotations

import csv
import html as _html
import os
import re
import ssl
import urllib.parse
import urllib.request
from functools import lru_cache

from tagplatform.capabilities.tools.search import SearchHit

#: 词条页请求头（缺 UA 会 403）
_HEADERS = {"User-Agent": "Mozilla/5.0"}
_TIMEOUT = 15
#: 合成资料正文上限（字符）：prompt 里单条资料长度，超过截断
_MAX_TEXT_CHARS = 6000
#: 获奖记录节上限
_AWARD_SECTION_CHARS = 5000

_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")

#: 获奖记录节的下界（下一个章节标题）
_AWARD_STOPS = ("幕后制作", "制作发行", "影片评价", "角色介绍", "音乐原声",
                "剧情简介", "分集剧情")
#: 素材来源节的组成（剧情简介 + 幕后制作，各自下界）
_PLOT_STOPS = ("角色介绍", "演职员表", "幕后制作", "音乐原声", "获奖记录")
_MAKING_STOPS = ("制作发行", "影片评价", "获奖记录", "播出信息")

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


def enabled() -> bool:
    """实验开关是否打开（env 双条件）。"""
    return (os.environ.get("TAGPLT_WEBSEARCH_SOURCE_MODE") == "baike_direct"
            and bool(os.environ.get("TAGPLT_WEBSEARCH_BAIKE_TITLES")))


@lru_cache(maxsize=1)
def _title_map() -> dict[str, str]:
    path = os.environ.get("TAGPLT_WEBSEARCH_BAIKE_TITLES") or ""
    mapping: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                tt = (row.get("movieId") or "").strip()
                cn = (row.get("cn_title") or "").strip()
                if tt and cn:
                    mapping[tt] = cn
    except OSError:
        pass
    return mapping


@lru_cache(maxsize=512)
def _fetch_page_text(cn_title: str) -> tuple[str, str] | None:
    """词条页 → (词条全名, 纯文本)（L1 缓存按词条名；失败 None 不缓存异常）。"""
    url = "https://wapbaike.baidu.com/item/" + urllib.parse.quote(cn_title)
    req = urllib.request.Request(url, headers=_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT, context=_CTX) as resp:
            raw = resp.read().decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001 - 直连失败静默回落（增益路径）
        return None
    lemma_match = re.search(r'<meta name="description" content="《(.+?)》', raw)
    if not lemma_match:
        lemma_match = re.search(r"<title>(.*?)_百度百科", raw)
    lemma = _html.unescape(lemma_match.group(1)).strip() if lemma_match else ""
    raw = _SCRIPT_STYLE_RE.sub(" ", raw)
    text = _html.unescape(_TAG_RE.sub("\n", raw))
    lines = [line.strip() for line in text.split("\n")]
    return lemma, "\n".join(line for line in lines if line)


def _page_heading(text: str, heading: str) -> int:
    """正文节标题所在行号（标题独占一行才算；导航/锚文本不算）。"""
    for i, line in enumerate(text.split("\n")):
        if line == heading or (len(line) <= len(heading) + 4
                               and line.endswith(heading)):
            return i
    return -1


def _slice_section(text: str, heading: str, stops: tuple[str, ...],
                   cap: int) -> str:
    lines = text.split("\n")
    start = _page_heading(text, heading)
    if start < 0:
        return ""
    end = len(lines)
    for stop in stops:
        j = _page_heading(text, stop)
        if start < j < end:
            end = j
    body = "\n".join(lines[start:end])
    return body[:cap]


def _summary_award_line(text: str) -> str:
    """基本信息卡「主要奖项」行（届次+奖项概要，常含正文节没有的合计口径）。"""
    match = re.search(r"主要奖项[：:]?\s*([^\n]{0,200})", text)
    return match.group(1).strip() if match else ""


def build_hit(asset_id: str, title: str, dir_name: str) -> SearchHit | None:
    """按 asset_id 解析中文词条名并抓取相关章节 → 单条 SearchHit。

    任一环节失败（无映射/抓取失败/正文过短）返回 None，由调用方回落
    博查检索。
    """
    cn = _title_map().get(asset_id)
    if not cn:
        return None
    fetched = _fetch_page_text(cn)
    if not fetched:
        return None
    lemma, text = fetched
    if len(text) < 500:
        return None

    if "获奖" in dir_name:
        parts = []
        award_line = _summary_award_line(text)
        if award_line:
            parts.append(f"主要奖项：{award_line}")
        section = _slice_section(text, "获奖记录", _AWARD_STOPS,
                                 _AWARD_SECTION_CHARS)
        if section:
            parts.append(section)
        body = "\n".join(parts)
    else:
        plot = _slice_section(text, "剧情简介", _PLOT_STOPS, 2500)
        making = _slice_section(text, "幕后制作", _MAKING_STOPS, 3500)
        body = "\n".join(part for part in (plot, making) if part)
    if not body:
        return None
    return SearchHit(
        title=f"百度百科词条：{lemma or cn}",
        url=f"https://wapbaike.baidu.com/item/{urllib.parse.quote(cn)}",
        text=body[:_MAX_TEXT_CHARS],
        source="baike_direct",
    )
