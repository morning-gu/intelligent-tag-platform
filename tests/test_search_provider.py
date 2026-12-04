"""联网搜索统一入口（capabilities/tools/search.py）测试。

覆盖契约：
- `build_web_search_tool(settings, provider)`：bocha / baidu 分发到对应工具，
  未知 provider 抛 ValueError（列可用供应商，不静默降级）；密钥/代理/超时
  从 Settings 透传；不再有 load_dotenv 副作用；
- `web_search(tool, query)`：两家的 items 归一为 `SearchHit`（博查 name/summary、
  百度 title/content + markdown_content 兜底），空正文丢弃、按 url 去重、
  正文 600 字截断、source 缺省 "web"；工具失败返回 ([], error) 而不抛。

零网络红线：全程注入 transport（或假工具），httpx 不得进入 sys.modules。
"""
import json
import sys

import pytest

from tagplatform.capabilities.tools import (
    DEFAULT_MAX_RESULTS,
    SEARCH_PROVIDERS,
    SearchHit,
    ToolResult,
    build_web_search_tool,
    web_search,
)
from tagplatform.settings import Settings

_ENV = Settings(baidu_search_api_key="baidu-key", bocha_search_api_key="bocha-key",
                http_proxy="http://proxy:8080", http_verify_ssl=False,
                http_timeout=21.0)


def _bocha_transport(pages):
    """博查响应：{"code": 200, "data": {"webPages": {"value": [...]}}}。

    博查原始条目字段是 name / url / summary / snippet（见 _normalize_page）。
    """
    calls = []

    def transport(url, headers, body):
        calls.append({"url": url, "headers": headers, "body": json.loads(body)})
        return 200, json.dumps({"code": 200, "data": {"webPages": {"value": pages}}})

    transport.calls = calls
    return transport


def _baidu_transport(references):
    """百度响应：{"references": [...]}。"""
    calls = []

    def transport(url, headers, body):
        calls.append({"url": url, "headers": headers, "body": json.loads(body)})
        return 200, json.dumps({"references": references})

    transport.calls = calls
    return transport


def _failing_transport(status=500, payload=None):
    def transport(url, headers, body):
        return status, json.dumps(payload or {"code": 216003, "message": "Invalid token"})

    return transport


class _FakeTool:
    """最小 Tool 实现：直接吐出指定 items，用于测归一逻辑的边角。

    真实工具的归一化入口会先把畸形条目判成"网页数据无效"整体失败，
    所以"跳过非对象条目"这类防御只能在工具一层之外验证。
    """

    name = "fake_search"

    def __init__(self, items):
        self._items = items

    def execute(self, params):
        return ToolResult(tool=self.name, ok=True, items=self._items)


# ---------- 供应商分发 ----------

def test_search_providers_contract():
    """供应商词表即前端下拉顺序，bocha 在前。"""
    assert SEARCH_PROVIDERS == ("bocha", "baidu")
    assert DEFAULT_MAX_RESULTS == 10


def test_build_unknown_provider_raises_with_available_names():
    with pytest.raises(ValueError) as excinfo:
        build_web_search_tool(_ENV, "bing")
    message = str(excinfo.value)
    assert "bing" in message
    assert "bocha" in message and "baidu" in message


def test_build_bocha_tool_dispatches_with_settings():
    tool = build_web_search_tool(_ENV, "bocha", transport=_bocha_transport([]))
    assert tool.name == "bocha_search"
    assert tool.api_key == "bocha-key"
    assert tool.proxy == "http://proxy:8080"
    assert tool.verify_ssl is False
    assert tool.timeout == 21.0


def test_build_baidu_tool_dispatches_with_settings():
    tool = build_web_search_tool(_ENV, "baidu", transport=_baidu_transport([]))
    assert tool.name == "baidu_search"
    assert tool.api_key == "baidu-key"
    assert tool.proxy == "http://proxy:8080"
    assert tool.verify_ssl is False
    assert tool.timeout == 21.0


def test_build_tool_does_not_load_dotenv(monkeypatch):
    """新入口不复制工厂里的 load_dotenv 副作用（密钥只来自 Settings）。"""
    import dotenv

    def boom(*args, **kwargs):
        raise AssertionError("build_web_search_tool 不应调用 load_dotenv")

    monkeypatch.setattr(dotenv, "load_dotenv", boom)
    build_web_search_tool(_ENV, "baidu", transport=_baidu_transport([]))
    build_web_search_tool(_ENV, "bocha", transport=_bocha_transport([]))


# ---------- 结果归一（真实响应形状） ----------

def test_web_search_normalizes_baidu_items():
    references = [
        {"title": "《夺冠》获金鸡奖", "url": "https://a.example/1",
         "content": "第33届中国电影金鸡奖最佳故事片奖", "source": "baidu"},
        {"title": "《寄生虫》", "url": "https://a.example/2",
         "snippet": "", "markdown_content": "第92届奥斯卡金像奖最佳影片"},
    ]
    tool = build_web_search_tool(_ENV, "baidu", transport=_baidu_transport(references))
    hits, error = web_search(tool, "《夺冠》获奖")
    assert error == ""
    assert [h.url for h in hits] == ["https://a.example/1", "https://a.example/2"]
    # content 优先；content 与 snippet 都空时回落 markdown_content
    assert hits[0].text == "第33届中国电影金鸡奖最佳故事片奖"
    assert hits[1].text == "第92届奥斯卡金像奖最佳影片"
    assert all(isinstance(h, SearchHit) for h in hits)


def test_web_search_baidu_tool_source_is_baidu():
    """百度工具自己写死 source="baidu"（统一入口不改写）。"""
    tool = build_web_search_tool(
        _ENV, "baidu",
        transport=_baidu_transport([{"title": "t", "url": "https://d/1", "content": "正文"}]))
    hits, _ = web_search(tool, "q")
    assert hits[0].source == "baidu"


def test_web_search_normalizes_bocha_items():
    """博查条目字段是 name / summary；空正文（summary 与 snippet 皆空）丢弃。"""
    pages = [
        {"name": "《寄生虫》获奖记录", "url": "https://b.example/1",
         "summary": "第72届戛纳电影节金棕榈奖"},
        {"name": "无正文条目", "url": "https://b.example/2", "snippet": "   "},
    ]
    tool = build_web_search_tool(_ENV, "bocha", transport=_bocha_transport(pages))
    hits, error = web_search(tool, "《寄生虫》获奖")
    assert error == ""
    assert len(hits) == 1
    assert hits[0].title == "《寄生虫》获奖记录"
    assert hits[0].text == "第72届戛纳电影节金棕榈奖"
    assert hits[0].source == "bocha"


def test_web_search_bocha_falls_back_to_snippet():
    tool = build_web_search_tool(
        _ENV, "bocha",
        transport=_bocha_transport([{"name": "t", "url": "https://b/1",
                                     "snippet": "只有摘要字段"}]))
    hits, _ = web_search(tool, "q")
    assert hits[0].text == "只有摘要字段"


# ---------- 结果归一（归一层的边角，用假工具） ----------

def test_web_search_defaults_source_to_web():
    tool = _FakeTool([{"title": "t", "url": "https://c/1", "content": "正文"}])
    hits, _ = web_search(tool, "q")
    assert hits[0].source == "web"


def test_web_search_dedupes_by_url_and_skips_non_dict():
    tool = _FakeTool([
        {"title": "A", "url": "https://dup/1", "content": "第一次"},
        {"title": "A 副本", "url": "https://dup/1", "content": "第二次"},
        "不是对象",
        None,
        {"title": "B", "url": "https://dup/2", "content": "另一条"},
    ])
    hits, _ = web_search(tool, "q")
    assert [h.url for h in hits] == ["https://dup/1", "https://dup/2"]
    assert hits[0].text == "第一次"  # 先到者胜


def test_web_search_dedupes_by_title_and_text_when_url_missing():
    tool = _FakeTool([
        {"title": "同名", "content": "同一段正文"},
        {"title": "同名", "content": "同一段正文"},
    ])
    hits, _ = web_search(tool, "q")
    assert len(hits) == 1 and hits[0].url == ""


def test_web_search_skips_blank_and_non_string_text():
    tool = _FakeTool([
        {"title": "空", "url": "https://e/1", "content": "   "},
        {"title": "非字符串", "url": "https://e/2", "content": {"x": 1}},
        {"title": "好", "url": "https://e/3", "content": "正文"},
    ])
    hits, _ = web_search(tool, "q")
    assert [h.url for h in hits] == ["https://e/3"]


def test_web_search_truncates_text_to_600_chars():
    tool = _FakeTool([{"title": "t", "url": "https://long/1", "content": "奖" * 1000}])
    hits, _ = web_search(tool, "q")
    assert len(hits[0].text) == 600


def test_web_search_handles_none_items():
    tool = _FakeTool(None)
    hits, error = web_search(tool, "q")
    assert hits == [] and error == ""


# ---------- 参数与失败语义 ----------

def test_web_search_passes_query_and_max_results_to_tool():
    transport = _bocha_transport([])
    tool = build_web_search_tool(_ENV, "bocha", transport=transport)
    web_search(tool, "《夺冠》获奖", max_results=6)
    body = transport.calls[0]["body"]
    assert body["query"] == "《夺冠》获奖"
    assert body["count"] == 6


def test_web_search_default_max_results():
    transport = _bocha_transport([])
    tool = build_web_search_tool(_ENV, "bocha", transport=transport)
    web_search(tool, "q")
    assert transport.calls[0]["body"]["count"] == DEFAULT_MAX_RESULTS


def test_web_search_baidu_default_max_results():
    transport = _baidu_transport([])
    tool = build_web_search_tool(_ENV, "baidu", transport=transport)
    web_search(tool, "q")
    assert transport.calls[0]["body"]["resource_type_filter"][0]["top_k"] == \
        DEFAULT_MAX_RESULTS


def test_web_search_returns_error_instead_of_raising():
    tool = build_web_search_tool(_ENV, "baidu", transport=_failing_transport())
    hits, error = web_search(tool, "q")
    assert hits == []
    assert "Invalid token" in error


def test_web_search_missing_api_key_returns_error():
    """密钥缺失属配置问题：工具返回 ok=False，入口转成 error 字符串。"""
    bare = Settings(baidu_search_api_key="", bocha_search_api_key="")
    tool = build_web_search_tool(bare, "bocha", transport=_bocha_transport([]))
    hits, error = web_search(tool, "q")
    assert hits == []
    assert "未配置" in error


def test_web_search_bad_payload_returns_error():
    tool = build_web_search_tool(
        _ENV, "bocha", transport=_failing_transport(200, {"code": 500, "msg": "限额"}))
    hits, error = web_search(tool, "q")
    assert hits == []
    assert "限额" in error


def test_web_search_empty_results_is_not_an_error():
    tool = build_web_search_tool(_ENV, "bocha", transport=_bocha_transport([]))
    hits, error = web_search(tool, "q")
    assert hits == [] and error == ""


def test_web_search_error_has_fallback_when_tool_gives_none():
    """工具失败却没说原因时，用 "<工具名> 搜索失败" 兜底，error 永不为空串。"""

    class _SilentFailure:
        name = "silent_search"

        def execute(self, params):
            return ToolResult(tool=self.name, ok=False)

    hits, error = web_search(_SilentFailure(), "q")
    assert hits == []
    assert error == "silent_search 搜索失败"


def test_search_provider_httpx_lazy_import_red_line():
    """注入 transport 全程不 import httpx（懒导入红线，同 test_tools）。"""
    bocha = build_web_search_tool(
        _ENV, "bocha", transport=_bocha_transport(
            [{"name": "t", "url": "https://x/1", "summary": "正文"}]))
    baidu = build_web_search_tool(
        _ENV, "baidu", transport=_baidu_transport(
            [{"title": "t", "url": "https://x/1", "content": "正文"}]))
    for tool in (bocha, baidu):
        hits, error = web_search(tool, "q")
        assert error == "" and len(hits) == 1
    assert "httpx" not in sys.modules