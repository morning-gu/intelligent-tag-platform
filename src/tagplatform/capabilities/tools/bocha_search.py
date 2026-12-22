"""博查联网搜索，支持 Web Search 和非流式 AI Search。"""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from tagplatform.capabilities.tools._http import HttpTransport, build_http_transport
from tagplatform.capabilities.tools.base import ToolResult

if TYPE_CHECKING:
    from tagplatform.settings import Settings


BOCHA_SEARCH_URL = "https://api.bocha.cn/v1/web-search"
BOCHA_AI_SEARCH_URL = "https://api.bocha.cn/v1/ai-search"


class BochaSearchTool:
    name = "bocha_search"
    description = "博查联网搜索：输入查询词，返回网页标题、URL、摘要和站点信息"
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
        api_key: str,
        *,
        proxy: str = "",
        verify_ssl: bool = True,
        timeout: float = 15.0,
        default_mode: str = "web",
        transport: HttpTransport | None = None,
    ):
        if default_mode not in ("web", "ai"):
            raise ValueError('default_mode 必须是 "web" 或 "ai"')
        self.api_key = api_key.strip()
        self.proxy = proxy
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self.default_mode = default_mode
        self._transport = transport

    def execute(self, params: dict) -> ToolResult:
        """执行博查搜索。

        query 必填。max_results 默认 10，范围 1–50。freshness 和 include
        可用于两种模式。mode 默认 web，支持 summary（默认开启）及 exclude。
        mode="ai" 时支持 answer（默认关闭），并始终使用非流式响应。
        items 为网页结果，raw 保留图片、模态卡和生成答案等原始响应。

        模式解析优先级：params 显式 mode > default_mode（构造时设定，
        settings.bocha_search_mode 透传）> "web"。params 不带 mode 时
        default_mode 决定走 Web 还是 AI Search——但 params 里显式的
        mode 永远压过默认。
        """
        try:
            url, body = _build_request(params, self.default_mode)
        except ValueError as exc:
            return ToolResult(tool=self.name, ok=False, error=str(exc))
        if not self.api_key:
            return ToolResult(tool=self.name, ok=False, error="未配置 TAGPLT_BOCHA_SEARCH_API_KEY")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        try:
            if self._transport is None:
                self._transport = build_http_transport(
                    proxy=self.proxy, verify_ssl=self.verify_ssl, timeout=self.timeout,
                )
            status, response = self._transport(url, headers, json.dumps(body).encode("utf-8"))
        except Exception as exc:
            return ToolResult(tool=self.name, ok=False, error=f"博查搜索请求失败：{type(exc).__name__}")

        try:
            data = json.loads(response)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            error = f"HTTP {status}" if status != 200 else "博查搜索响应不是有效的 JSON 对象"
            return ToolResult(tool=self.name, ok=False, error=error)

        code = data.get("code")
        if status != 200 or code not in (200, "200"):
            fallback = f"HTTP {status}" if status != 200 else f"博查搜索返回异常状态码：{code}"
            error = data.get("msg") or data.get("message") or fallback
            return ToolResult(tool=self.name, ok=False, error=str(error), raw=data)

        try:
            pages = _ai_pages(data) if url == BOCHA_AI_SEARCH_URL else _web_pages(data)
            items = [_normalize_page(page) for page in pages[:body["count"]]]
        except (ValueError, RecursionError) as exc:
            return ToolResult(tool=self.name, ok=False, error=f"博查搜索网页数据无效：{exc}", raw=data)
        return ToolResult(tool=self.name, ok=True, items=items, raw=data)


def _build_request(params: dict, default_mode: str = "web") -> tuple[str, dict]:
    query = params.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query 必须是非空字符串")
    count = params.get("max_results", 10)
    if type(count) is not int or not 1 <= count <= 50:
        raise ValueError("max_results 必须是 1–50 的整数")
    mode = params.get("mode", default_mode)
    if mode not in ("web", "ai"):
        raise ValueError('mode 必须是 "web" 或 "ai"')

    body = {"query": query.strip(), "count": count}
    filters = ("freshness", "include", "exclude") if mode == "web" else ("freshness", "include")
    for name in filters:
        if name in params:
            if not isinstance(params[name], str):
                raise ValueError(f"{name} 必须是字符串")
            body[name] = params[name]

    option, default = ("summary", True) if mode == "web" else ("answer", False)
    value = params.get(option, default)
    if not isinstance(value, bool):
        raise ValueError(f"{option} 必须是布尔值")
    body[option] = value
    if mode == "ai":
        body["stream"] = False
        return BOCHA_AI_SEARCH_URL, body
    return BOCHA_SEARCH_URL, body


def _web_pages(response: dict) -> list:
    data = response.get("data")
    if not isinstance(data, dict):
        raise ValueError("缺少 data 对象")
    web_pages = data.get("webPages")
    return _page_list(web_pages) if web_pages is not None else []


def _page_list(container: object) -> list:
    if not isinstance(container, dict):
        raise ValueError("网页结果应为对象")
    pages = container.get("value", [])
    if not isinstance(pages, list):
        raise ValueError("网页结果的 value 应为数组")
    return pages


def _ai_pages(response: dict) -> list:
    messages = response.get("messages")
    if not isinstance(messages, list):
        raise ValueError("缺少 messages 数组")
    pages = []
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError("messages 的元素应为对象")
        if message.get("type") != "source" or message.get("content_type") != "webpage":
            continue
        content = message.get("content")
        if not isinstance(content, str):
            raise ValueError("网页消息的 content 应为 JSON 字符串")
        decoded = json.loads(content)
        if isinstance(decoded, dict) and "url" in decoded:
            pages.append(decoded)
        else:
            pages.extend(_page_list(decoded))
    return pages


def _text_field(page: dict, field: str) -> str:
    value = page.get(field)
    return value.strip() if isinstance(value, str) else ""


def _normalize_page(page: object) -> dict:
    if not isinstance(page, dict):
        raise ValueError("网页数组的元素应为对象")
    snippet = _text_field(page, "snippet")
    date = _text_field(page, "datePublished")
    if not date:
        date = _text_field(page, "dateLastCrawled")
        # 博查旧字段以 Z 结尾，但时间实际为北京时间。
        if date.endswith("Z"):
            date = date.removesuffix("Z") + "+08:00"
    return {
        "title": _text_field(page, "name"),
        "url": _text_field(page, "url"),
        "content": _text_field(page, "summary") or snippet,
        "snippet": snippet,
        "source": "bocha",
        "date": date,
        "icon": _text_field(page, "siteIcon"),
        "type": "web",
        "website": _text_field(page, "siteName"),
    }


def make_bocha_search_tool(
    api_key: str,
    *,
    proxy: str = "",
    verify_ssl: bool = True,
    timeout: float = 15.0,
    default_mode: str = "web",
    transport: HttpTransport | None = None,
) -> BochaSearchTool:
    return BochaSearchTool(
        api_key, proxy=proxy, verify_ssl=verify_ssl, timeout=timeout,
        default_mode=default_mode, transport=transport,
    )


def build_bocha_search_tool(settings: Settings) -> BochaSearchTool:
    # "both" 是打标链路的双发策略（AI 腿在 websearch producer 里单独
    # 发起），工具实例级只认 web/ai，翻译成 "web" 保持默认调用不变
    mode = ("web" if settings.bocha_search_mode == "both"
            else settings.bocha_search_mode)
    return make_bocha_search_tool(
        settings.bocha_search_api_key,
        proxy=settings.http_proxy,
        verify_ssl=settings.http_verify_ssl,
        timeout=settings.http_timeout,
        default_mode=mode,
    )
