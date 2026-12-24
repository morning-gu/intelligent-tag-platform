"""豆瓣电影节获奖页直连工具（v7 智能体增益路径，2026-12-24）。

背景（run-20261223-025703-7c09 差异归因）：博查网页搜索对金球奖/欧洲
电影节获奖名单的摘要覆盖不足——GG42 等 8 届页面命中但摘要截断、
GG30/32/35 等 10 届零命中，15 个差异片里 18 条 miss 集中在金球/奥斯卡/
柏林/威尼斯的枚举页。`movie.douban.com/awards/{slug}/{届次}/` 是稳定的
整页获奖枚举（每个奖项一行「类目：获奖者《影片》」），但博查索引不到
它或摘要截断。本工具按**届次**直抓整页并把全部分节解析为一条资料，
绕开摘要截断。

解析层（20 届页面实测，2026-12-24）：页面按 `<h4>` 分节（金球三节、
奥斯卡两节、威尼斯/柏林/戛纳多节），节内条目为 `<li><dt>类目</dt>
<dd>获奖者</dd></li>`；文本清洗 = 去标签 + html.unescape + 空白折叠。

分层红线：本模块不 import fastapi；fetch 失败返回 ok=False 的
ToolResult（错误文案带指正方向，模型可换搜索工具重试），不抛异常。
"""
from __future__ import annotations

import html as _html
import re
import ssl
import urllib.request
from functools import lru_cache
from typing import Callable

from tagplatform.capabilities.tools.base import ToolResult

#: 词条页请求头（缺 UA 会 403）
_HEADERS = {"User-Agent": "Mozilla/5.0"}
_TIMEOUT = 15
#: 单条资料正文上限（字符）：豆瓣整页获奖枚举全部条目拼接后的上限，
#: 高于搜索摘要口径（MAX_TEXT_CHARS=800）——本工具的价值就是完整枚举
_MAX_TEXT_CHARS = 6000

#: 奖项家族 → 豆瓣 awards 区 slug（2026-12-24 实测）
_FAMILY_SLUGS: dict[str, str] = {
    "金球": "golden-globes",
    "奥斯卡": "oscar",
    "威尼斯": "venice",
    "戛纳": "cannes",
    "柏林": "berlinale",
}

_EDITION_RE = re.compile(r"第\s*(\d+)\s*届")
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.S | re.I)
_H4_RE = re.compile(r"<h4[^>]*>(.*?)</h4>", re.S)
_LI_RE = re.compile(r"<li[^>]*>(.*?)</li>", re.S)
_DT_RE = re.compile(r"<dt[^>]*>(.*?)</dt>", re.S)
_DD_RE = re.compile(r"<dd[^>]*>(.*?)</dd>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


def _clean(fragment: str) -> str:
    return _html.unescape(_WS_RE.sub(" ", _TAG_RE.sub(" ", fragment))).strip()


def _default_fetch(slug: str, edition: int) -> str | None:
    """urllib 直抓豆瓣 awards 页（失败 None 不缓存异常）。"""
    url = f"https://movie.douban.com/awards/{slug}/{edition}/"
    req = urllib.request.Request(url, headers=_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT, context=_CTX) as resp:
            return resp.read().decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001 - 直连失败降级为错误回执
        return None


def parse_award_page(page: str) -> list[tuple[str, list[str]]]:
    """豆瓣 awards 页 → [(分节名, [「类目：获奖者」行])]。

    只收 dt/dd 成对的 li；分节名取 h4 文本（清理首尾的「-」分隔符）。
    """
    page = _SCRIPT_STYLE_RE.sub(" ", page)
    heads = list(_H4_RE.finditer(page))
    sections: list[tuple[str, list[str]]] = []
    for i, match in enumerate(heads):
        name = _clean(match.group(1)).strip("-").strip()
        end = heads[i + 1].start() if i + 1 < len(heads) else len(page)
        lines: list[str] = []
        for li in _LI_RE.findall(page[match.end():end]):
            dt, dd = _DT_RE.search(li), _DD_RE.search(li)
            if not (dt and dd):
                continue
            category, winner = _clean(dt.group(1)), _clean(dd.group(1))
            if category and winner:
                lines.append(f"{category}：{winner}")
        if name and lines:
            sections.append((name, lines))
    return sections


def build_sections_text(sections: list[tuple[str, list[str]]]) -> str:
    """分节 → 单条资料正文（节标题 + 全部条目行，上限 6000 字符）。"""
    parts: list[str] = []
    for name, lines in sections:
        parts.append(f"{name}")
        parts.extend(lines)
    return "\n".join(parts)[:_MAX_TEXT_CHARS]


def resolve_slug(award: str) -> tuple[str, int] | None:
    """奖项名 → (slug, 届次)；缺届次或家族未识别返回 None。"""
    edition_match = _EDITION_RE.search(award)
    if not edition_match:
        return None
    edition = int(edition_match.group(1))
    for family, slug in _FAMILY_SLUGS.items():
        if family in award:
            return slug, edition
    return None


class DoubanAwardsTool:
    name = "douban_awards"
    description = "豆瓣电影节获奖页直查：按奖项名（含届次，如「第42届金球奖」）返回该届完整获奖名单"

    def __init__(self, *, fetch: Callable[[str, int], str | None] | None = None):
        # fetch 可注入（测试零网络）；默认走模块级 lru_cache 抓取腿
        self._fetch = fetch if fetch is not None else _cached_fetch

    def _fetch_page(self, slug: str, edition: int) -> str | None:
        return self._fetch(slug, edition)

    def execute(self, params: dict) -> ToolResult:
        """执行豆瓣获奖页直查。

        参数 `award`（中文奖项名，如「第42届金球奖」「第70届威尼斯国际
        电影节」）：正则提届次 + 家族关键词（金球/奥斯卡/威尼斯/戛纳/
        柏林）→ slug → 抓页 → h4 分节解析为「类目：获奖者」行 → 单条
        item（整页枚举）。缺届次/家族未识别/抓取失败 → ok=False 错误
        回执（文案指正方向，模型可换 bocha_search 重试）。
        """
        award = str(params.get("award") or params.get("query") or "").strip()
        if not award:
            return ToolResult(tool=self.name, ok=False,
                             error="award 必须是非空奖项名（如：第42届金球奖）")
        resolved = resolve_slug(award)
        if resolved is None:
            known = "、".join(_FAMILY_SLUGS)
            return ToolResult(tool=self.name, ok=False, error=(
                f"无法识别奖项届次或机构：{award!r}；"
                f"award 需含届次（第N届）且机构为：{known}"))
        slug, edition = resolved
        page = self._fetch_page(slug, edition)
        if not page:
            return ToolResult(tool=self.name, ok=False, error=(
                f"豆瓣获奖页抓取失败（{award}），请改用搜索工具检索该届"
                "获奖名单"))
        sections = parse_award_page(page)
        if not sections:
            return ToolResult(tool=self.name, ok=False, error=(
                f"豆瓣获奖页无获奖条目（{award}），请改用搜索工具核实"))
        text = build_sections_text(sections)
        return ToolResult(
            tool=self.name, ok=True,
            items=[{
                "title": f"豆瓣{award}获奖名单",
                "url": f"https://movie.douban.com/awards/{slug}/{edition}/",
                "content": text,
                "source": "douban_awards",
            }],
            raw={"award": award, "slug": slug, "edition": edition,
                 "section_count": len(sections)})


@lru_cache(maxsize=128)
def _lru_default_fetch(slug: str, edition: int) -> str | None:
    return _default_fetch(slug, edition)


def _cached_fetch(slug: str, edition: int) -> str | None:
    """默认抓取腿（模块级 lru_cache：同届次页面进程内只抓一次）。"""
    return _lru_default_fetch(slug, edition)


def make_douban_awards_tool(
    *, fetch: Callable[[str, int], str | None] | None = None,
) -> DoubanAwardsTool:
    """构造豆瓣获奖页工具（fetch 注入点 = 测试零网络）。"""
    return DoubanAwardsTool(fetch=fetch)


def build_douban_awards_tool(settings=None) -> DoubanAwardsTool:
    """settings 工厂（与 bocha 同形；工具无 key，settings 仅为接线统一）。"""
    return DoubanAwardsTool(fetch=_default_fetch)
