"""联网搜索统一入口：按 provider 分发到博查 / 百度实现。

历史欠账（2026-11 只接博查时不成问题）：两张搜索工具各持独立工厂
（`build_bocha_search_tool` / `build_baidu_search_tool`）、各自不同的
items 形状，调用方要按供应商切换就得在业务代码里写 if-else + 两套取
字段逻辑。本模块把这两件事收拢为一处：

- `build_web_search_tool(settings, provider)`：provider 取 `bocha` |
  `baidu`（与 `GenerationPolicy.search_provider` 同一词表），未知
  provider 抛 ValueError——配置错误在接线处暴露，不静默降级到某个
  默认供应商（"搜了但是另一家"是最难排查的线上故障）；
- `web_search(tool, query, include="")`：执行一次搜索并把两家不同形状
  的 items 归一为 `SearchHit`（博查有 `content`/`snippet`，百度额外有
  `markdown_content` 与若干评分数）；`include` 为站点限定，同时按两家
  各自认的键传入（博查 `include` 字符串、百度 `sites` 列表）。

分层红线（同 base.py）：流程编排、领域规则禁止入层。本模块只做"供应商
选择 + 形状归一"，不判断搜索结果够不够、要不要重搜——那是编排层的事。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from tagplatform.capabilities.tools._http import HttpTransport
from tagplatform.capabilities.tools.baidu_search import make_baidu_search_tool
from tagplatform.capabilities.tools.base import Tool, ToolResult
from tagplatform.capabilities.tools.bocha_search import make_bocha_search_tool

if TYPE_CHECKING:
    from tagplatform.settings import Settings


#: 支持的供应商（顺序即前端下拉顺序；取值进 policy_json 留痕）
SEARCH_PROVIDERS = ("bocha", "baidu")

#: 单次搜索的默认返回条数（两家都按 1–50 校验，10 是两家缺省值）
DEFAULT_MAX_RESULTS = 10

#: 单条结果的正文上限：搜索片段进 prompt 前截断，避免十几条长正文撑爆上下文
MAX_TEXT_CHARS = 600


@dataclass(frozen=True)
class SearchHit:
    """归一后的单条搜索结果（供应商无关的展示面）。"""

    title: str
    url: str
    text: str
    source: str


def build_web_search_tool(
    settings: Settings,
    provider: str,
    *,
    transport: HttpTransport | None = None,
) -> Tool:
    """按 provider 构造搜索工具；未知 provider 抛 ValueError。

    `transport` 注入直通两家工厂（测试零网络）。这里不 load_dotenv：
    密钥来自 `Settings`（pydantic env_file 已生效），工厂里再 load 一次
    只是历史遗留，新入口不复制该副作用。
    """
    if provider not in SEARCH_PROVIDERS:
        raise ValueError(
            f"未知的联网搜索供应商: {provider!r}"
            f"（可用: {', '.join(SEARCH_PROVIDERS)}）"
        )
    if provider == "baidu":
        return make_baidu_search_tool(
            settings.baidu_search_api_key,
            proxy=settings.http_proxy,
            verify_ssl=settings.http_verify_ssl,
            timeout=settings.http_timeout,
            transport=transport,
        )
    return make_bocha_search_tool(
        settings.bocha_search_api_key,
        proxy=settings.http_proxy,
        verify_ssl=settings.http_verify_ssl,
        timeout=settings.http_timeout,
        transport=transport,
    )


def web_search(
    tool: Tool,
    query: str,
    *,
    max_results: int = DEFAULT_MAX_RESULTS,
    include: str = "",
) -> tuple[list[SearchHit], str]:
    """执行一次搜索，返回 (hits, error)。

    失败时 hits 为空、error 为工具给出的原因——调用方据此区分"搜索无
    结果"（正常，产出空标签列表）与"搜索不可用"（记录线索后按空处理），
    不在此层抛异常。`max_results` 恒为 int：百度实现里 `int(params...)`
    无保护，脏值会在工具内抛 TypeError。

    `include` 是站点限定（多域以 `|`/`,` 分隔的字符串）：同时以两家工具
    各自认的键传入——博查认 `include` 字符串，百度认 `sites` 列表——
    工具只取自己的键，本层无须感知 provider。空串 = 不限定。
    """
    params: dict = {"query": query, "max_results": max_results}
    sites = _split_include(include)
    if sites:
        params["include"] = "|".join(sites)
        params["sites"] = sites
    result: ToolResult = tool.execute(params)
    if not result.ok:
        return [], result.error or f"{tool.name} 搜索失败"
    return _normalize_items(result.items), ""


def _split_include(include: str) -> list[str]:
    """站点限定串 → 去空去重的域列表（`|`/`,` 均可作分隔符）。"""
    return [
        part.strip()
        for part in (include or "").replace(",", "|").split("|")
        if part.strip()
    ]


def _normalize_items(items: list) -> list[SearchHit]:
    """items → SearchHit 列表（丢空正文、按 url 去重，保持原顺序）。"""
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        text = _first_text(item, ("content", "snippet", "markdown_content"))
        title = _text(item.get("title"))
        url = _text(item.get("url"))
        key = url or f"{title}\n{text}"
        if not text or key in seen:
            continue
        seen.add(key)
        hits.append(
            SearchHit(
                title=title,
                url=url,
                text=text[:MAX_TEXT_CHARS],
                source=_text(item.get("source")) or "web",
            )
        )
    return hits


def _first_text(item: dict, fields: tuple[str, ...]) -> str:
    for field in fields:
        value = _text(item.get(field))
        if value:
            return value
    return ""


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


__all__ = [
    "DEFAULT_MAX_RESULTS",
    "MAX_TEXT_CHARS",
    "SEARCH_PROVIDERS",
    "SearchHit",
    "build_web_search_tool",
    "web_search",
]