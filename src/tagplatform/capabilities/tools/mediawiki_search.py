"""MediaWiki（维基百科）站内搜索工具。

经 MediaWiki Action API（`api.php`，form-encoded POST——与博查/百度共用
`HttpTransport` 的 POST-only 语义）执行 `generator=search` 全文检索，返回
结构化结果。维基百科匿名 API 免密钥（服务条款要求带可识别的 User-Agent，
无 UA 的请求可能被限流/拒绝；匿名请求有速率上限，打标场景的少量检索够用）。

企业内网部署：proxy / verify_ssl / timeout 与其他两家供应商同口径，经
settings 透传。`transport` 注入供测试零网络。
"""
from __future__ import annotations

import json
import re
import urllib.parse
from typing import TYPE_CHECKING

from tagplatform.capabilities.tools._http import HttpTransport, build_http_transport
from tagplatform.capabilities.tools.base import ToolResult

if TYPE_CHECKING:
    from tagplatform.settings import Settings


MEDIAWIKI_SEARCH_URL = "https://zh.wikipedia.org/w/api.php"

#: 站内搜索不认 site: 语法（实测 srsearch 带该前缀零命中）：清掉生产
#: 检索词里的 site: 前缀（后跟 ASCII 域名段；生产词域名与中文书名号
#: 之间无空格，故不能按 \S+ 整段吃）再发给 MediaWiki，其余原样透传
_SITE_PREFIX_RE = re.compile(r"site:[A-Za-z0-9.\-]+", re.IGNORECASE)

#: snippet 高亮标签去除：检索片段进 prompt / 证据卡前转纯文本
_TAG_RE = re.compile(r"<[^>]+>")

#: API 允许 1–500，与另外两家工具的 1–50 对齐（超出取 50）
_MAX_RESULTS_CEILING = 50


def _strip_highlight(snippet: str) -> str:
    """去 snippet 里的高亮 HTML 标签并折叠多余空白。"""
    text = _TAG_RE.sub("", snippet)
    return " ".join(text.split())


class MediaWikiSearchTool:
    """MediaWiki 站内搜索工具。

    参数：
    - api_url: MediaWiki api.php 地址（默认中文维基百科）
    - user_agent: 请求方标识（维基媒体服务条款要求；空串时用默认值）
    - proxy / verify_ssl / timeout: 网络配置，与其他搜索工具同口径
    - transport: 可注入的传输函数（测试零网络）
    """

    name = "mediawiki_search"
    description = "维基百科站内搜索：输入查询词，返回条目标题、URL与摘要片段"
    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "检索查询词",
            },
            "max_results": {
                "type": "integer",
                "minimum": 1,
                "maximum": 50,
                "description": "返回条数（默认 10）",
            },
        },
        "required": ["query"],
    }

    def __init__(
        self,
        *,
        api_url: str = MEDIAWIKI_SEARCH_URL,
        user_agent: str = "",
        proxy: str = "",
        verify_ssl: bool = True,
        timeout: float = 15.0,
        transport: HttpTransport | None = None,
    ) -> None:
        self.api_url = api_url
        self.user_agent = user_agent or _default_user_agent()
        self.proxy = proxy
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self._transport = transport

    def execute(self, params: dict) -> ToolResult:
        """执行搜索。

        参数：query 必填；max_results 默认 10（1–50）；sites 列表被忽略
        （站内搜索无站点限定语义——统一入口 `include` 会塞给各家，此处
        不认即不传）。items 为归一后的条目，raw 保留原始响应。
        """
        query = (params.get("query") or "").strip()
        if not query:
            return ToolResult(tool=self.name, ok=False, error="缺少必填参数 query")
        max_results = params.get("max_results", 10)
        if type(max_results) is not int or not 1 <= max_results <= _MAX_RESULTS_CEILING:
            return ToolResult(
                tool=self.name, ok=False,
                error=f"max_results 必须是 1-{_MAX_RESULTS_CEILING} 的整数",
            )
        cleaned = _SITE_PREFIX_RE.sub(" ", query).strip()
        if not cleaned:
            return ToolResult(
                tool=self.name, ok=False,
                error="查询词仅含 site: 前缀，无有效搜索词",
            )

        body = (
            "action=query&format=json&formatversion=2"
            "&generator=search"
            f"&gsrsearch={quote(cleaned)}"
            f"&gsrlimit={max_results}"
            "&gsrprop=snippet%7Ctimestamp%7Cwordcount"
            "&prop=info&inprop=url"
        ).encode("utf-8")
        headers = {
            "User-Agent": self.user_agent,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        try:
            if self._transport is None:
                self._transport = build_http_transport(
                    proxy=self.proxy, verify_ssl=self.verify_ssl, timeout=self.timeout,
                )
            status, response = self._transport(self.api_url, headers, body)
        except Exception as exc:
            return ToolResult(
                tool=self.name, ok=False,
                error=f"维基百科搜索请求失败：{type(exc).__name__}",
            )

        try:
            data = json.loads(response)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            error = f"HTTP {status}" if status != 200 else "维基百科搜索响应不是有效的 JSON 对象"
            return ToolResult(tool=self.name, ok=False, error=error)
        if status != 200 or data.get("error"):
            info = (data.get("error") or {}).get("info")
            return ToolResult(
                tool=self.name, ok=False,
                error=str(info) if info else f"HTTP {status}",
                raw=data,
            )

        try:
            items = [_normalize_page(page) for page in _search_pages(data)]
        except (ValueError, RecursionError) as exc:
            return ToolResult(tool=self.name, ok=False, error=f"维基百科搜索数据无效：{exc}", raw=data)
        return ToolResult(tool=self.name, ok=True, items=items, raw=data)


def quote(value: str) -> str:
    """form-encoded 参数值转义（percent-encode，空格 → +）。"""
    return urllib.parse.quote_plus(value)


def _search_pages(data: dict) -> list:
    pages = (data.get("query") or {}).get("pages")
    if pages is None:
        # 零命中时 API 只回 {"batchcomplete": true}（无 query 键）
        return []
    if not isinstance(pages, list):
        raise ValueError("缺少 query.pages 数组")
    # MediaWiki 按 index 字段回传相关性排序（generator 输出不保证数组序）
    indexed = []
    for page in pages:
        if not isinstance(page, dict):
            raise ValueError("query.pages 的元素应为对象")
        index = page.get("index")
        if not isinstance(index, int):
            raise ValueError("条目缺少 index 字段")
        indexed.append((index, page))
    indexed.sort(key=lambda pair: pair[0])
    return [page for _, page in indexed]


def _normalize_page(page: dict) -> dict:
    snippet = _strip_highlight(page.get("snippet") if isinstance(page.get("snippet"), str) else "")
    timestamp = page.get("timestamp") if isinstance(page.get("timestamp"), str) else ""
    url = page.get("fullurl") or page.get("canonicalurl") or ""
    return {
        "title": page.get("title") if isinstance(page.get("title"), str) else "",
        "url": url.strip() if isinstance(url, str) else "",
        "content": snippet,
        "snippet": snippet,
        "source": "wikipedia",
        "date": timestamp,
        "wordcount": page.get("wordcount", 0),
        "pageid": page.get("pageid"),
        "type": "web",
        "website": "维基百科",
    }


def _default_user_agent() -> str:
    """默认 UA：带可识别的应用名与联系方式占位。"""
    return "intelligent-tag-platform/0.1 (https://github.com/morning-gu/intelligent-tag-platform)"


def make_mediawiki_search_tool(
    *,
    api_url: str = MEDIAWIKI_SEARCH_URL,
    user_agent: str = "",
    proxy: str = "",
    verify_ssl: bool = True,
    timeout: float = 15.0,
    transport: HttpTransport | None = None,
) -> MediaWikiSearchTool:
    """工厂：构造 MediaWiki 搜索工具（api_url 可覆盖默认的中文维基百科）。"""
    return MediaWikiSearchTool(
        api_url=api_url, user_agent=user_agent, proxy=proxy,
        verify_ssl=verify_ssl, timeout=timeout, transport=transport,
    )


def build_mediawiki_search_tool(settings: "Settings") -> MediaWikiSearchTool:
    """settings 便捷封装：生产调用点统一入口（与 build_bocha_search_tool 同款式）。"""
    return make_mediawiki_search_tool(
        proxy=settings.http_proxy,
        verify_ssl=settings.http_verify_ssl,
        timeout=settings.http_timeout,
    )
