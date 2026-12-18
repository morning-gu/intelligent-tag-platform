"""按博查 Web Search 和 AI Search 的响应结构验证工具契约。"""
import json
import sys
from types import SimpleNamespace

import pytest

from tagplatform.capabilities.tools import (
    BOCHA_AI_SEARCH_URL,
    BOCHA_SEARCH_URL,
    BochaSearchTool,
    build_bocha_search_tool,
    make_bocha_search_tool,
)
from tagplatform.settings import Settings


def test_bocha_web_search_request_and_normalized_pages():
    page = {
        "name": " 电影访谈 ",
        "url": " https://example.com/interview ",
        "summary": " 影人谈创作过程 ",
        "snippet": " 创作访谈 ",
        "datePublished": "2026-05-11T12:00:00+08:00",
        "dateLastCrawled": "2026-05-12T12:00:00Z",
        "siteIcon": "https://example.com/favicon.ico",
        "siteName": "电影周刊",
    }
    payload = {"code": 200, "data": {"webPages": {"value": [page, page]}}}

    def transport(url, headers, body):
        assert url == BOCHA_SEARCH_URL
        assert headers == {"Authorization": "Bearer test-key", "Content-Type": "application/json"}
        assert json.loads(body) == {
            "query": "电影访谈",
            "count": 1,
            "freshness": "oneMonth",
            "include": "example.com",
            "exclude": "news.example.com",
            "summary": True,
        }
        return 200, json.dumps(payload)

    tool = make_bocha_search_tool("test-key", transport=transport)
    result = tool.execute({
        "query": " 电影访谈 ",
        "max_results": 1,
        "freshness": "oneMonth",
        "include": "example.com",
        "exclude": "news.example.com",
    })
    assert result.ok, result.error
    assert result.tool == "bocha_search"
    assert result.raw == payload
    assert result.items == [{
        "title": "电影访谈",
        "url": "https://example.com/interview",
        "content": "影人谈创作过程",
        "snippet": "创作访谈",
        "source": "bocha",
        "date": "2026-05-11T12:00:00+08:00",
        "icon": "https://example.com/favicon.ico",
        "type": "web",
        "website": "电影周刊",
    }]


@pytest.mark.parametrize("options, expected_answer", [({}, False), ({"answer": True}, True)])
def test_bocha_ai_search_normalizes_web_sources_and_preserves_messages(options, expected_answer):
    page = {"name": "百科条目", "url": "https://example.com/film", "snippet": "影片简介"}
    old_date = {"dateLastCrawled": "2026-04-10T08:00:00Z"}
    messages = [
        {"type": "source", "content_type": "webpage", "content": json.dumps({"value": [page]})},
        {"type": "source", "content_type": "webpage", "content": json.dumps(page | old_date)},
        {"type": "source", "content_type": "webpage", "content": "{}"},
        {"type": "source", "content_type": "baike_common_v2", "content": "[]"},
    ]
    if expected_answer:
        messages.extend([
            {"type": "answer", "content_type": "text", "content": "影片介绍"},
            {"type": "follow_up", "content_type": "text", "content": "影片导演是谁？"},
        ])
    payload = {"code": 200, "messages": messages}

    def transport(url, headers, body):
        assert url == BOCHA_AI_SEARCH_URL
        assert json.loads(body) == {
            "query": "影片百科",
            "count": 10,
            "answer": expected_answer,
            "stream": False,
        }
        return 200, json.dumps(payload)

    result = BochaSearchTool("test-key", transport=transport).execute(
        {"query": "影片百科", "mode": "ai", **options},
    )
    assert result.ok, result.error
    assert [item["title"] for item in result.items] == ["百科条目", "百科条目"]
    assert result.items[0]["content"] == "影片简介"
    assert result.items[1]["date"] == "2026-04-10T08:00:00+08:00"
    assert result.raw == payload


@pytest.mark.parametrize(
    ("params", "payload"),
    [
        ({}, {"code": 200, "data": {"webPages": None}}),
        ({"mode": "ai"}, {"code": 200, "messages": []}),
    ],
)
def test_bocha_search_empty_web_results(params, payload):
    tool = BochaSearchTool("test-key", transport=lambda *_: (200, json.dumps(payload)))
    result = tool.execute({"query": "test", **params})
    assert result.ok, result.error
    assert result.items == []


@pytest.mark.parametrize(
    ("status", "response", "error"),
    [
        (200, '{"code":429,"msg":"请求过于频繁"}', "请求过于频繁"),
        (401, '{"code":"401","message":"Invalid API Key"}', "Invalid API Key"),
        (502, "<html>Bad Gateway</html>", "HTTP 502"),
        (200, "[]", "JSON 对象"),
        (200, '{"code":200,"data":{"webPages":{"value":{}}}}', "value 应为数组"),
    ],
)
def test_bocha_search_api_and_protocol_errors(status, response, error):
    tool = BochaSearchTool("test-key", transport=lambda *_: (status, response))
    result = tool.execute({"query": "test"})
    assert not result.ok
    assert error in result.error


@pytest.mark.parametrize(
    ("params", "key", "error"),
    [
        ({"query": "  "}, "test-key", "query"),
        ({"query": "test", "max_results": 51}, "test-key", "max_results"),
        ({"query": "test", "max_results": True}, "test-key", "max_results"),
        ({"query": "test", "mode": "other"}, "test-key", "mode"),
        ({"query": "test", "mode": "ai", "answer": "false"}, "test-key", "answer"),
        ({"query": "test"}, " ", "TAGPLT_BOCHA_SEARCH_API_KEY"),
    ],
)
def test_bocha_search_validation_before_request(params, key, error):
    def unexpected_transport(*_):
        pytest.fail("参数无效时不应发出请求")

    result = BochaSearchTool(key, transport=unexpected_transport).execute(params)
    assert not result.ok
    assert error in result.error


def test_bocha_factory_uses_environment_and_shared_http_transport(monkeypatch):
    monkeypatch.setenv("TAGPLT_BOCHA_SEARCH_API_KEY", "test-key")
    settings = Settings(http_proxy="http://proxy:8080", http_verify_ssl=False, http_timeout=20.0)
    tool = build_bocha_search_tool(settings)
    calls = []

    class FakeClient:
        def __init__(self, **options):
            calls.append(options)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def post(self, url, *, headers, content):
            calls.append((url, headers, json.loads(content)))
            return SimpleNamespace(status_code=200, text='{"code":200,"data":{}}')

    monkeypatch.setitem(sys.modules, "httpx2", SimpleNamespace(Client=FakeClient))
    assert tool.execute({"query": "test"}).ok
    assert calls == [
        {"proxy": "http://proxy:8080", "verify": False, "timeout": 20.0},
        (
            BOCHA_SEARCH_URL,
            {"Authorization": "Bearer test-key", "Content-Type": "application/json"},
            {"query": "test", "count": 10, "summary": True},
        ),
    ]


def test_bocha_search_turns_transport_failure_into_tool_error():
    def transport(*_):
        raise TimeoutError

    result = BochaSearchTool("test-key", transport=transport).execute({"query": "test"})
    assert not result.ok
    assert "TimeoutError" in result.error


# ---------- default_mode（settings.bocha_search_mode 的工具级开关） ----------

def test_default_mode_web_keeps_web_search_without_mode_param():
    """default_mode 缺省 web：不带 mode 的请求走 Web Search，行为不变。"""
    def transport(url, headers, body):
        assert url == BOCHA_SEARCH_URL
        assert json.loads(body)["summary"] is True
        return 200, json.dumps({"code": 200, "data": {"webPages": {"value": []}}})

    result = BochaSearchTool("test-key", transport=transport).execute({"query": "test"})
    assert result.ok, result.error
    assert result.items == []


def test_default_mode_ai_routes_ai_search_without_mode_param():
    """default_mode=ai：不带 mode 的请求走 AI Search（answer 仍默认 false）。"""
    page = {"name": "百科条目", "url": "https://example.com/film", "snippet": "影片简介"}
    payload = {"code": 200, "messages": [
        {"type": "source", "content_type": "webpage", "content": json.dumps({"value": [page]})},
    ]}

    def transport(url, headers, body):
        assert url == BOCHA_AI_SEARCH_URL
        assert json.loads(body) == {
            "query": "影片百科", "count": 10, "answer": False, "stream": False,
        }
        return 200, json.dumps(payload)

    result = BochaSearchTool("test-key", default_mode="ai", transport=transport).execute(
        {"query": "影片百科"},
    )
    assert result.ok, result.error
    assert [item["title"] for item in result.items] == ["百科条目"]
    assert result.raw == payload


def test_explicit_mode_param_overrides_default_mode():
    """params 显式 mode 压过 default_mode：ai 默认下仍可显式走 web。"""
    def transport(url, headers, body):
        assert url == BOCHA_SEARCH_URL
        return 200, json.dumps({"code": 200, "data": {"webPages": {"value": []}}})

    result = BochaSearchTool("test-key", default_mode="ai", transport=transport).execute(
        {"query": "test", "mode": "web"},
    )
    assert result.ok, result.error


def test_invalid_default_mode_raises_on_construction():
    """非法 default_mode 在构造时抛 ValueError（配置错误在接线处暴露）。"""
    with pytest.raises(ValueError) as excinfo:
        BochaSearchTool("test-key", default_mode="chat")
    assert "default_mode" in str(excinfo.value)


def test_build_bocha_search_tool_reads_mode_from_settings(monkeypatch):
    """工厂从 settings.bocha_search_mode 取默认模式；显式 mode 仍可覆盖。"""
    monkeypatch.setenv("TAGPLT_BOCHA_SEARCH_API_KEY", "test-key")
    monkeypatch.setenv("TAGPLT_BOCHA_SEARCH_MODE", "ai")
    settings = Settings()
    calls = []

    class FakeClient:
        def __init__(self, **options):
            calls.append(options)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def post(self, url, *, headers, content):
            calls.append((url, json.loads(content)))
            if "ai-search" in url:
                text = '{"code":200,"messages":[]}'
            else:
                text = '{"code":200,"data":{}}'
            return SimpleNamespace(status_code=200, text=text)

    monkeypatch.setitem(sys.modules, "httpx2", SimpleNamespace(Client=FakeClient))
    tool = build_bocha_search_tool(settings)
    assert tool.default_mode == "ai"
    assert tool.execute({"query": "test"}).ok
    assert calls[-1] == (
        BOCHA_AI_SEARCH_URL,
        {"query": "test", "count": 10, "answer": False, "stream": False},
    )
    # 显式 mode 优先于 settings 默认
    assert tool.execute({"query": "test", "mode": "web"}).ok
    assert calls[-1][0] == BOCHA_SEARCH_URL


def test_build_bocha_search_tool_translates_both_to_web(monkeypatch):
    """settings.bocha_search_mode="both"（双发缺省）：工具实例按 web 构造——
    AI 腿由 websearch producer 直建工具单独发起，热梗链路不受影响。"""
    monkeypatch.setenv("TAGPLT_BOCHA_SEARCH_API_KEY", "test-key")
    monkeypatch.setenv("TAGPLT_BOCHA_SEARCH_MODE", "both")
    tool = build_bocha_search_tool(Settings())
    assert tool.default_mode == "web"
