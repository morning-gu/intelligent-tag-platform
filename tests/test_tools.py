"""工具调用能力层测试：百度搜索工具（transport 注入）与工厂。

零网络红线：全程不触发真实请求，httpx2 包不得进入 sys.modules（懒导入）。
"""
import json
import sys

from tagplatform.capabilities.tools import (
    BaiduSearchTool,
    build_baidu_search_tool,
    make_baidu_search_tool,
)
from tagplatform.settings import Settings


# ---------- web_search 统一入口：include 站点限定透传（零网络） ----------

def test_web_search_include_splits_for_baidu_and_bocha():
    """v5 include 透传：博查收 include 字符串（| 归一），百度收 sites 列表。

    web_search 把同一份站点限定按两家各自认的键同时传入——工具只取自己
    的键，本层无须感知 provider。
    """
    bocha_bodies = []
    baidu_bodies = []

    def bocha_transport(url, headers, body):
        bocha_bodies.append(json.loads(body))
        return 200, json.dumps({"code": 200, "data": {"webPages": {
            "value": [{"name": "t", "url": "https://e.test/a", "summary": "s"}]}}})

    def baidu_transport(url, headers, body):
        baidu_bodies.append(json.loads(body))
        return 200, json.dumps({"references": []})

    from tagplatform.capabilities.tools.search import web_search
    from tagplatform.capabilities.tools.baidu_search import BaiduSearchTool
    from tagplatform.capabilities.tools.bocha_search import BochaSearchTool

    hits, error = web_search(
        BochaSearchTool("fake-key", transport=bocha_transport), "教父",
        max_results=6, include="1905.com, doc88.com")
    assert error == ""
    assert len(hits) == 1
    assert bocha_bodies[0]["include"] == "1905.com|doc88.com"
    assert "sites" not in bocha_bodies[0]

    web_search(
        BaiduSearchTool("fake-key", transport=baidu_transport), "教父",
        max_results=6, include="1905.com|doc88.com")
    assert baidu_bodies[0]["search_filter"] == {
        "match": {"site": ["1905.com", "doc88.com"]}}

    # 空串 = 两家都不带限定键
    bocha_bodies.clear()
    baidu_bodies.clear()
    web_search(BochaSearchTool("fake-key", transport=bocha_transport), "教父",
               max_results=6, include="")
    web_search(BaiduSearchTool("fake-key", transport=baidu_transport), "教父",
               max_results=6, include=" , ")
    assert "include" not in bocha_bodies[0]
    assert "search_filter" not in baidu_bodies[0]


# ---------- BaiduSearchTool：transport 注入路径（零网络） ----------

def _fake_transport_success(url, headers, body):
    """模拟百度 API 成功响应（字段对齐真实 API 结构）。"""
    data = {
        "references": [
            {
                "id": 1,
                "title": "Python 教程",
                "url": "https://python.org",
                "content": "Python 是一门编程语言，支持异步编程、面向对象等范式...",
                "snippet": "Python 是一门编程语言，支持异步编程、面向对象等范式...",
                "date": "2024-01-01",
                "icon": "https://python.org/favicon.ico",
                "type": "web",
                "website": "Python 官网",
                "rerank_score": 1,
                "authority_score": 0.9,
                "markdown_content": "",
                "web_extensions": {"images": None, "author_info": None},
            },
            {
                "id": 2,
                "title": "asyncio 文档",
                "url": "https://docs.python.org/3/library/asyncio.html",
                "content": "asyncio 是 Python 异步编程的基础设施...",
                "snippet": "asyncio 是 Python 异步编程的基础设施...",
                "date": "",
                "icon": "https://docs.python.org/favicon.ico",
                "type": "web",
                "website": "Python 文档",
                "rerank_score": 1,
                "authority_score": 1,
                "markdown_content": "",
                "web_extensions": {"images": None, "author_info": None},
            },
        ]
    }
    return 200, json.dumps(data)


def _fake_transport_error(url, headers, body):
    """模拟百度 API 错误响应。"""
    return 401, json.dumps({"code": 216003, "message": "Invalid token"})


def test_baidu_search_success():
    tool = BaiduSearchTool("fake-key", transport=_fake_transport_success)
    result = tool.execute({"query": "Python asyncio", "max_results": 5})
    assert result.ok
    assert result.tool == "baidu_search"
    assert len(result.items) == 2
    item = result.items[0]
    assert item["title"] == "Python 教程"
    assert item["url"] == "https://python.org"
    assert item["source"] == "baidu"
    assert item["type"] == "web"
    assert item["website"] == "Python 官网"
    assert item["rerank_score"] == 1
    assert item["authority_score"] == 0.9
    assert item["icon"] == "https://python.org/favicon.ico"
    assert "Python" in item["content"]
    assert result.items[1]["date"] == ""


def test_baidu_search_api_error():
    tool = BaiduSearchTool("fake-key", transport=_fake_transport_error)
    result = tool.execute({"query": "test"})
    assert not result.ok
    assert "Invalid token" in result.error
    assert result.raw is not None


def test_baidu_search_missing_query():
    tool = BaiduSearchTool("fake-key", transport=_fake_transport_success)
    result = tool.execute({})
    assert not result.ok
    assert "query" in result.error


def test_baidu_search_missing_api_key():
    tool = BaiduSearchTool("", transport=_fake_transport_success)
    result = tool.execute({"query": "test"})
    assert not result.ok
    assert "BAIDU_SEARCH_API_KEY" in result.error


def test_baidu_search_transport_exception():
    def broken_transport(url, headers, body):
        raise ConnectionError("network down")

    tool = BaiduSearchTool("fake-key", transport=broken_transport)
    result = tool.execute({"query": "test"})
    assert not result.ok
    assert "network down" in result.error


def test_baidu_search_empty_references():
    def empty_transport(url, headers, body):
        return 200, json.dumps({"references": []})

    tool = BaiduSearchTool("fake-key", transport=empty_transport)
    result = tool.execute({"query": "test"})
    assert result.ok
    assert result.items == []


def test_baidu_search_default_max_results():
    """未传 max_results 时默认 10；验证 body 中的 top_k。"""
    captured = {}

    def capturing_transport(url, headers, body):
        captured["body"] = json.loads(body)
        return 200, json.dumps({"references": []})

    tool = BaiduSearchTool("fake-key", transport=capturing_transport)
    tool.execute({"query": "test"})
    assert captured["body"]["resource_type_filter"][0]["top_k"] == 10


def test_baidu_search_site_whitelist():
    bodies = []

    def capturing_transport(url, headers, body):
        bodies.append(json.loads(body))
        return 200, json.dumps({"references": []})

    tool = BaiduSearchTool("fake-key", transport=capturing_transport)
    assert tool.execute({"query": "test", "sites": [" bilibili.com ", "douban.com"]}).ok
    assert bodies[0]["search_filter"] == {"match": {"site": ["bilibili.com", "douban.com"]}}
    assert tool.execute({"query": "test", "sites": []}).ok
    assert "search_filter" not in bodies[1]

    for sites in ("bilibili.com", [""], ["bilibili.com"] * 101):
        assert not tool.execute({"query": "test", "sites": sites}).ok
    assert len(bodies) == 2


def test_baidu_search_authorization_header():
    """验证 Authorization 头使用 Bearer token 格式。"""
    captured = {}

    def capturing_transport(url, headers, body):
        captured["headers"] = headers
        return 200, json.dumps({"references": []})

    tool = BaiduSearchTool("bce-v3/AK/SK", transport=capturing_transport)
    tool.execute({"query": "test"})
    assert captured["headers"]["Authorization"] == "Bearer bce-v3/AK/SK"


# ---------- 工厂 ----------

def test_make_baidu_search_tool():
    tool = make_baidu_search_tool("key123", proxy="http://proxy:8080",
                                  verify_ssl=False, timeout=30.0)
    assert isinstance(tool, BaiduSearchTool)
    assert tool.api_key == "key123"
    assert tool.proxy == "http://proxy:8080"
    assert tool.verify_ssl is False
    assert tool.timeout == 30.0


def test_build_baidu_search_tool_from_settings():
    settings = Settings(
        baidu_search_api_key="test-key",
        http_proxy="http://proxy:8080",
        http_verify_ssl=False,
        http_timeout=20.0,
    )
    tool = build_baidu_search_tool(settings)
    assert isinstance(tool, BaiduSearchTool)
    assert tool.api_key == "test-key"
    assert tool.proxy == "http://proxy:8080"
    assert tool.verify_ssl is False
    assert tool.timeout == 20.0


# ---------- 懒导入红线 ----------

def test_httpx2_lazy_import_red_line(monkeypatch):
    """懒导入红线：transport 注入路径全程不 import httpx2。"""
    monkeypatch.delitem(sys.modules, "httpx2", raising=False)
    tool = BaiduSearchTool("fake-key", transport=_fake_transport_success)
    tool.execute({"query": "test"})
    assert "httpx2" not in sys.modules
