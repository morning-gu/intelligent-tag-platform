"""百度千帆联网搜索工具。

通过百度千帆 v2 API（/v2/ai_search/web_search）执行联网搜索，返回结构化
搜索结果。认证使用 Bearer token（Qianfan API Key 格式 bce-v3/AK/SK），
经 httpx2 发送请求，传输层可注入便于测试零网络。

企业内网部署：proxy 与 verify_ssl 经 settings 配置（华为代理拦截 SSL，
需 verify=False + 显式 proxy）。API Key 经环境变量 BAIDU_SEARCH_API_KEY
提供（与 LLM 的 OPENAI_API_KEY 同款式：settings 只存环境变量名）。
"""
from __future__ import annotations

import json
from typing import Any

from tagplatform.capabilities.tools._http import HttpTransport, build_http_transport
from tagplatform.capabilities.tools.base import ToolResult
from tagplatform.settings import Settings

BAIDU_SEARCH_URL = "https://qianfan.baidubce.com/v2/ai_search/web_search"


class BaiduSearchTool:
    """百度千帆联网搜索工具。

    参数：
    - api_key: Qianfan API Key（格式 bce-v3/AK/SK，作为 Bearer token 使用）
    - proxy: HTTP 代理地址（企业内网需配置，如 http://proxyhk.huawei.com:8080）
    - verify_ssl: SSL 证书验证开关（代理拦截 TLS 时需 False）
    - timeout: 请求超时秒数
    - transport: 可注入的传输函数（测试零网络）
    """

    name = "baidu_search"
    description = "百度千帆联网搜索：输入查询词，返回网页搜索结果（标题、URL、正文摘要、站点信息）"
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
        transport: HttpTransport | None = None,
    ):
        self.api_key = api_key
        self.proxy = proxy
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self._transport = transport

    def _build_transport(self) -> HttpTransport:
        return build_http_transport(
            proxy=self.proxy, verify_ssl=self.verify_ssl, timeout=self.timeout,
        )

    def execute(self, params: dict) -> ToolResult:
        """执行百度联网搜索。

        参数：
        - query: 搜索查询词（必填）
        - max_results: 最大返回条数（默认 10）
        - sites: 可选站点域名列表，最多 100 个；空列表表示全网
        """
        query = (params.get("query") or "").strip()
        if not query:
            return ToolResult(tool=self.name, ok=False, error="缺少必填参数 query")
        if not self.api_key:
            return ToolResult(
                tool=self.name, ok=False,
                error="未配置 BAIDU_SEARCH_API_KEY",
            )

        sites = params.get("sites")
        if sites is not None and (
            not isinstance(sites, list) or len(sites) > 100
            or any(not isinstance(site, str) or not site.strip() for site in sites)
        ):
            return ToolResult(tool=self.name, ok=False, error="sites 须为最多 100 个非空域名组成的列表")
        max_results = int(params.get("max_results") or 10)
        body: dict[str, Any] = {
            "messages": [{"content": query, "role": "user"}],
            "search_source": "baidu_search_v2",
            "edition": "standard",
            "resource_type_filter": [{"type": "web", "top_k": max_results}],
        }
        if sites:
            body["search_filter"] = {"match": {"site": [site.strip() for site in sites]}}
        body_bytes = json.dumps(body).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        if self._transport is None:
            self._transport = self._build_transport()

        try:
            status, text = self._transport(BAIDU_SEARCH_URL, headers, body_bytes)
            data = json.loads(text) if text else {}
        except Exception as e:
            return ToolResult(tool=self.name, ok=False, error=str(e))

        if status != 200 or data.get("code"):
            msg = data.get("message") or f"HTTP {status}"
            return ToolResult(
                tool=self.name, ok=False, error=msg, raw=data,
            )

        refs = data.get("references") or []
        items = [
            {
                "title": (x.get("title") or "").strip(),
                "url": (x.get("url") or "").strip(),
                "content": (x.get("content") or "").strip(),
                "snippet": (x.get("snippet") or "").strip(),
                "source": "baidu",
                "date": x.get("date") or "",
                "icon": x.get("icon") or "",
                "type": x.get("type") or "",
                "website": x.get("website") or "",
                "rerank_score": x.get("rerank_score"),
                "authority_score": x.get("authority_score"),
                "markdown_content": (x.get("markdown_content") or "").strip(),
            }
            for x in refs
        ]
        return ToolResult(
            tool=self.name, ok=True, items=items, raw=data,
        )


def make_baidu_search_tool(
    api_key: str,
    *,
    proxy: str = "",
    verify_ssl: bool = True,
    timeout: float = 15.0,
    transport: HttpTransport | None = None,
) -> BaiduSearchTool:
    """工厂：构造百度搜索工具。

    proxy/verify_ssl 用于企业内网穿透代理（华为代理拦截 TLS 需 verify=False）。
    transport 注入用于测试零网络。
    """
    return BaiduSearchTool(
        api_key=api_key,
        proxy=proxy,
        verify_ssl=verify_ssl,
        timeout=timeout,
        transport=transport,
    )


def build_baidu_search_tool(settings: "Settings") -> BaiduSearchTool:
    """settings 便捷封装：生产调用点统一入口（与 build_embedder 同款式）。

    load_dotenv 放工厂内（而非模块顶层）保持 import 无副作用——与
    make_llm_client 的 load_dotenv 口径一致。
    """
    from dotenv import load_dotenv
    load_dotenv()
    return make_baidu_search_tool(
        api_key=settings.baidu_search_api_key,
        proxy=settings.http_proxy,
        verify_ssl=settings.http_verify_ssl,
        timeout=settings.http_timeout,
    )
