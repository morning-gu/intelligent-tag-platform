"""MediaWiki（维基百科）搜索工具契约测试（零网络：全程注入 transport）。

覆盖：
- 请求形状：form-encoded POST body 含 generator=search / gsrsearch（查询词
  percent-encode）/ gsrlimit / gsrprop / prop=info&inprop=url，UA 带默认值；
- site: 前缀清洗：生产检索词带 site:baike.baidu.com 前缀时剥掉再发
  （实测 srsearch 带 site: 零命中）；纯 site: 前缀直接报错不发请求；
- 响应归一：pages 按 index 排序（generator 输出不保证数组序）、snippet
  去 <span class="searchmatch"> 高亮标签、fullurl→url、source="wikipedia"；
- 错误路径：参数校验、非 JSON、HTTP 错误、API error.info、畸形 pages；
- 工厂：make/build 两级与 transport 懒 httpx2（同 bocha 红线）。
"""
import json
import sys
from types import SimpleNamespace

import pytest

from tagplatform.capabilities.tools import (
    MEDIAWIKI_SEARCH_URL,
    MediaWikiSearchTool,
    make_mediawiki_search_tool,
)
from tagplatform.settings import Settings


def _page(index, title="教父", snippet="《教父》是1972年电影"):
    return {
        "index": index,
        "title": title,
        "snippet": f'<span class="searchmatch">{snippet}</span>部分',
        "fullurl": f"https://zh.wikipedia.org/wiki/{title}",
        "canonicalurl": f"https://zh.wikipedia.org/wiki/{title}",
        "timestamp": "2026-05-01T00:00:00Z",
        "wordcount": 1234,
        "pageid": index + 100,
    }


def _payload(pages):
    return {"query": {"pages": pages}}


def _transport(payload, status=200):
    calls = []

    def transport(url, headers, body):
        calls.append({"url": url, "headers": headers, "body": body.decode("utf-8")})
        return status, json.dumps(payload)

    transport.calls = calls
    return transport


# ---------- 请求形状与归一 ----------

def test_mediawiki_request_shape_and_normalized_items():
    transport = _transport(_payload([_page(1)]))
    tool = make_mediawiki_search_tool(transport=transport)
    result = tool.execute({"query": "《教父》获奖记录", "max_results": 5})
    assert result.ok, result.error
    assert transport.calls[0]["url"] == MEDIAWIKI_SEARCH_URL
    body = transport.calls[0]["body"]
    assert "action=query" in body
    assert "format=json" in body
    assert "formatversion=2" in body
    assert "generator=search" in body
    assert "gsrsearch=%E3%80%8A%E6%95%99%E7%88%B6%E3%80%8B%E8%8E%B7%E5%A5%96%E8%AE%B0%E5%BD%95" in body
    assert "gsrlimit=5" in body
    assert "gsrprop=snippet%7Ctimestamp%7Cwordcount" in body
    assert "prop=info" in body
    assert "inprop=url" in body
    # UA 是维基媒体服务条款要求，默认值带可识别的应用名
    assert transport.calls[0]["headers"]["User-Agent"].startswith("intelligent-tag-platform/")
    assert transport.calls[0]["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    assert result.items == [{
        "title": "教父",
        "url": "https://zh.wikipedia.org/wiki/教父",
        "content": "《教父》是1972年电影部分",
        "snippet": "《教父》是1972年电影部分",
        "source": "wikipedia",
        "date": "2026-05-01T00:00:00Z",
        "wordcount": 1234,
        "pageid": 101,
        "type": "web",
        "website": "维基百科",
    }]


def test_mediawiki_user_agent_override():
    transport = _transport(_payload([]))
    tool = make_mediawiki_search_tool(user_agent="my-app/1.0 (contact)", transport=transport)
    tool.execute({"query": "q"})
    assert transport.calls[0]["headers"]["User-Agent"] == "my-app/1.0 (contact)"


def test_mediawiki_api_url_override():
    transport = _transport(_payload([]))
    tool = make_mediawiki_search_tool(
        api_url="https://en.wikipedia.org/w/api.php", transport=transport)
    tool.execute({"query": "q"})
    assert transport.calls[0]["url"] == "https://en.wikipedia.org/w/api.php"


def test_mediawiki_sorts_pages_by_index():
    """generator=search 的 pages 不保证数组序：按 index 恢复相关性排序。"""
    pages = [_page(2, title="教父2"), _page(1, title="教父1"), _page(3, title="教父3")]
    tool = make_mediawiki_search_tool(transport=_transport(_payload(pages)))
    result = tool.execute({"query": "教父"})
    assert result.ok
    assert [item["title"] for item in result.items] == ["教父1", "教父2", "教父3"]


def test_mediawiki_strips_highlight_tags_and_collapses_whitespace():
    page = _page(1, snippet="加粗")
    page["snippet"] = '  <span class="searchmatch">加粗</span>\n  <b>其余</b>  '
    tool = make_mediawiki_search_tool(transport=_transport(_payload([page])))
    result = tool.execute({"query": "q"})
    assert result.items[0]["snippet"] == "加粗 其余"


def test_mediawiki_falls_back_to_canonicalurl():
    page = _page(1)
    page.pop("fullurl")
    tool = make_mediawiki_search_tool(transport=_transport(_payload([page])))
    result = tool.execute({"query": "q"})
    assert result.items[0]["url"] == "https://zh.wikipedia.org/wiki/教父"


def test_mediawiki_empty_results_is_ok():
    tool = make_mediawiki_search_tool(transport=_transport({"query": {}}))
    result = tool.execute({"query": "无命中的词"})
    assert result.ok
    assert result.items == []


# ---------- site: 前缀清洗 ----------

@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("site:baike.baidu.com《教父》获奖记录", "%E3%80%8A%E6%95%99%E7%88%B6%E3%80%8B%E8%8E%B7%E5%A5%96%E8%AE%B0%E5%BD%95"),
        ("《教父》获奖记录 site:zh.wikipedia.org", "%E3%80%8A%E6%95%99%E7%88%B6%E3%80%8B%E8%8E%B7%E5%A5%96%E8%AE%B0%E5%BD%95"),
        ("《教父》获奖记录", "%E3%80%8A%E6%95%99%E7%88%B6%E3%80%8B%E8%8E%B7%E5%A5%96%E8%AE%B0%E5%BD%95"),
    ],
)
def test_mediawiki_strips_site_prefix(query, expected):
    transport = _transport(_payload([]))
    tool = make_mediawiki_search_tool(transport=transport)
    tool.execute({"query": query})
    assert f"gsrsearch={expected}" in transport.calls[0]["body"]


def test_mediawiki_site_only_query_fails_before_request():
    def unexpected(*_):
        pytest.fail("纯 site: 前缀不应发出请求")

    tool = make_mediawiki_search_tool(transport=unexpected)
    result = tool.execute({"query": "site:baike.baidu.com"})
    assert not result.ok
    assert "site" in result.error


# ---------- 参数校验 ----------

@pytest.mark.parametrize(
    ("params", "error"),
    [
        ({"query": "  "}, "query"),
        ({}, "query"),
        ({"query": "q", "max_results": 51}, "max_results"),
        ({"query": "q", "max_results": 0}, "max_results"),
        ({"query": "q", "max_results": True}, "max_results"),
    ],
)
def test_mediawiki_validation_before_request(params, error):
    def unexpected(*_):
        pytest.fail("参数无效时不应发出请求")

    result = MediaWikiSearchTool(transport=unexpected).execute(params)
    assert not result.ok
    assert error in result.error


def test_mediawiki_sites_param_is_ignored():
    """统一入口会把 include/sites 塞给各家：站内搜索无站点语义，忽略。"""
    transport = _transport(_payload([]))
    tool = make_mediawiki_search_tool(transport=transport)
    result = tool.execute({"query": "教父", "sites": ["zh.wikipedia.org"]})
    assert result.ok
    assert "sites" not in transport.calls[0]["body"]


# ---------- 错误路径 ----------

@pytest.mark.parametrize(
    ("status", "response", "error"),
    [
        (200, '{"error":{"code":"badformat","info":"非法的格式参数"}}', "非法的格式参数"),
        (502, "<html>Bad Gateway</html>", "HTTP 502"),
        (200, "[]", "JSON 对象"),
        (200, '{"query":{"pages":{}}}', "query.pages 数组"),
        (200, '{"query":{"pages":[{"title":"无索引"}]}}', "index"),
    ],
)
def test_mediawiki_api_and_protocol_errors(status, response, error):
    tool = MediaWikiSearchTool(transport=lambda *_: (status, response))
    result = tool.execute({"query": "test"})
    assert not result.ok
    assert error in result.error


def test_mediawiki_transport_failure_becomes_tool_error():
    def transport(*_):
        raise TimeoutError

    result = MediaWikiSearchTool(transport=transport).execute({"query": "test"})
    assert not result.ok
    assert "TimeoutError" in result.error


# ---------- 工厂与懒 httpx2 红线 ----------

def test_mediawiki_build_uses_settings(monkeypatch):
    settings = Settings(http_proxy="http://proxy:8080", http_verify_ssl=False, http_timeout=21.0)
    tool = make_mediawiki_search_tool(
        proxy=settings.http_proxy, verify_ssl=settings.http_verify_ssl,
        timeout=settings.http_timeout,
        transport=_transport(_payload([])))
    assert tool.proxy == "http://proxy:8080"
    assert tool.verify_ssl is False
    assert tool.timeout == 21.0
    assert tool.execute({"query": "q"}).ok


def test_mediawiki_httpx2_lazy_import_red_line(monkeypatch):
    monkeypatch.delitem(sys.modules, "httpx2", raising=False)
    tool = make_mediawiki_search_tool(
        transport=_transport(_payload([_page(1)])))
    result = tool.execute({"query": "q"})
    assert result.ok and len(result.items) == 1
    assert "httpx2" not in sys.modules
