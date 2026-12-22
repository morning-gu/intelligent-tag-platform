"""标准 OpenAI function calling 协议、客户端参数提升与调度降级测试。

零网络红线：全程注入 transport 或假 SDK，`openai` 包不得在无 SDK 路径进入 sys.modules。
"""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from tagplatform.capabilities.llm import (
    LLMResponse,
    OpenAIClient,
    ToolCall,
    assistant_tool_call_message,
    force_tool,
    function_tool_schema,
    parse_tool_call,
    parse_tool_calls,
    tool_result_message,
)
from tagplatform.capabilities.llm.client import _drain_stream, _merge_tool_call_delta
from tagplatform.capabilities.llm.scheduling import run_sync, scheduler
from tagplatform.capabilities.llm.timing import timed_complete, timing_audit
from tagplatform.capabilities.llm.tool_calling import is_active_function_calling

_SEARCH_SCHEMA = function_tool_schema(
    "web_search",
    "联网搜索",
    {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    },
)


def _chunk(data):
    return SimpleNamespace(model_dump=lambda: data)


# ---------- 协议工具函数 ----------


def test_schema_and_force_tool_validation():
    assert _SEARCH_SCHEMA == {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "联网搜索",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    }
    strict_schema = function_tool_schema(
        "submit_tags", "交稿", {"type": "object", "properties": {}}, strict=True
    )
    assert strict_schema["function"]["strict"] is True
    assert force_tool("submit_tags") == {
        "type": "function",
        "function": {"name": "submit_tags"},
    }
    with pytest.raises(ValueError):
        function_tool_schema("bad name!", "desc", {"type": "object"})
    with pytest.raises(ValueError):
        function_tool_schema("ok_name", "desc", {"type": "string"})
    with pytest.raises(ValueError):
        force_tool("")


def test_is_active_function_calling_matrix():
    assert is_active_function_calling(None, None) is False
    assert is_active_function_calling([], "auto") is False
    assert is_active_function_calling([{"type": "web_search"}], None) is False
    assert is_active_function_calling([_SEARCH_SCHEMA], None) is True
    assert is_active_function_calling([_SEARCH_SCHEMA], "auto") is True
    assert is_active_function_calling([_SEARCH_SCHEMA], "required") is True
    assert is_active_function_calling([_SEARCH_SCHEMA], force_tool("web_search")) is True
    assert is_active_function_calling([_SEARCH_SCHEMA], "none") is False


def test_parse_tool_call_variants_and_message_builders():
    ok_call = parse_tool_call({
        "id": "call_1",
        "type": "function",
        "function": {"name": "web_search", "arguments": '{"query": "教父"}'},
    })
    assert isinstance(ok_call, ToolCall) and ok_call.ok
    assert ok_call.arguments == {"query": "教父"}

    empty_call = parse_tool_call({
        "id": "call_2",
        "function": {"name": "noop", "arguments": ""},
    })
    assert empty_call.ok and empty_call.arguments == {}

    dict_call = parse_tool_call({
        "id": "call_3",
        "function": {"name": "web_search", "arguments": {"query": "霸王别姬"}},
    })
    assert dict_call.ok and json.loads(dict_call.raw_arguments) == {"query": "霸王别姬"}

    bad_json = parse_tool_call({
        "id": "call_4",
        "function": {"name": "web_search", "arguments": "{bad"},
    })
    assert not bad_json.ok and "JSON 解析失败" in bad_json.parse_error

    non_obj = parse_tool_call({
        "id": "call_5",
        "function": {"name": "web_search", "arguments": '["a"]'},
    })
    assert not non_obj.ok and "JSON 对象" in non_obj.parse_error

    assert parse_tool_calls(None) == []
    assert assistant_tool_call_message(None, [ok_call]) == {
        "role": "assistant",
        "content": "",
        "tool_calls": [ok_call.to_openai_dict()],
    }
    assert tool_result_message("call_1", '{"ok":true}') == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": '{"ok":true}',
    }
    assert tool_result_message("call_1", "ok", name="web_search")["name"] == "web_search"


# ---------- OpenAIClient 请求级参数覆盖与原生 SDK 提升 ----------


def test_openai_client_per_call_overrides_and_json_mode():
    seen = []

    def transport(model, messages, temperature, response_format, extra_body, max_tokens=None):
        seen.append((response_format, extra_body))
        return {"choices": [{"message": {"content": '{"tags":[]}'}}], "usage": {}}

    eb = {"chat_template_kwargs": {"enable_thinking": False}}
    client = OpenAIClient(
        "m",
        transport=transport,
        request_interval=0,
        extra_body=eb,
        tools=[_SEARCH_SCHEMA],
        tool_choice="auto",
        parallel_tool_calls=True,
    )

    # 默认走实例配置：活跃 FC → 禁用 json_object
    client.complete([{"role": "user", "content": "1"}], "r1")
    # 请求级 tool_choice="none" + json_mode=True → 允许 json_object
    client.complete(
        [{"role": "user", "content": "2"}],
        "r2",
        tool_choice="none",
        json_mode=True,
    )
    # 请求级 tools=[] → 完全禁用实例 tools/tool_choice/parallel_tool_calls，恢复 json_object
    client.complete([{"role": "user", "content": "3"}], "r3", tools=[])
    # 内置工具 [{"type": "web_search"}] 不触发 FC，保留 json_object
    client.complete(
        [{"role": "user", "content": "4"}],
        "r4",
        tools=[{"type": "web_search"}],
        tool_choice=None,
    )
    # 强制工具调用覆盖
    client.complete(
        [{"role": "user", "content": "5"}],
        "r5",
        tool_choice=force_tool("web_search"),
        parallel_tool_calls=False,
    )

    assert seen[0] == (
        None,
        {**eb, "tools": [_SEARCH_SCHEMA], "tool_choice": "auto", "parallel_tool_calls": True},
    )
    assert seen[1] == (
        {"type": "json_object"},
        {**eb, "tools": [_SEARCH_SCHEMA], "tool_choice": "none"},
    )
    assert seen[2] == ({"type": "json_object"}, eb)
    assert seen[3] == ({"type": "json_object"}, {**eb, "tools": [{"type": "web_search"}]})
    assert seen[4] == (
        None,
        {
            **eb,
            "tools": [_SEARCH_SCHEMA],
            "tool_choice": force_tool("web_search"),
            "parallel_tool_calls": False,
        },
    )
    assert client.extra_body == eb


def test_build_transport_lifts_function_tools_to_native_sdk_kwargs(monkeypatch):
    captured = []

    def create(**kwargs):
        captured.append(kwargs)
        return iter([
            _chunk({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}),
        ])

    class FakeHttpClient:
        def __init__(self, **kwargs):
            pass

        def send(self, request, **kwargs):
            return SimpleNamespace(status_code=200)

    def fake_openai(**kwargs):
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key")
    monkeypatch.setitem(
        sys.modules,
        "openai",
        SimpleNamespace(OpenAI=fake_openai, DefaultHttpxClient=FakeHttpClient),
    )
    eb = {"chat_template_kwargs": {"enable_thinking": False}}
    client = OpenAIClient("m", request_interval=0, extra_body=eb)

    # 标准 function tool → 提升到 SDK 顶层参数；extra_body 只保留非 tool 键
    client.complete(
        [{"role": "user", "content": "x"}],
        "r1",
        tools=[_SEARCH_SCHEMA],
        tool_choice=force_tool("web_search"),
        parallel_tool_calls=False,
    )
    assert captured[0]["tools"] == [_SEARCH_SCHEMA]
    assert captured[0]["tool_choice"] == force_tool("web_search")
    assert captured[0]["parallel_tool_calls"] is False
    assert captured[0]["extra_body"] == eb
    assert "response_format" not in captured[0]

    # 内置工具 → 留在 extra_body，不提升到顶层 tools
    client.complete([{"role": "user", "content": "y"}], "r2", tools=[{"type": "web_search"}])
    assert "tools" not in captured[1]
    assert captured[1]["extra_body"] == {**eb, "tools": [{"type": "web_search"}]}


# ---------- 流式 tool_calls 合并 ----------


def test_drain_stream_merges_parallel_and_missing_index_tool_calls():
    pending = {}
    _merge_tool_call_delta(pending, [
        {"id": "c1", "function": {"name": "web_search", "arguments": '{"q":'}},
        {"index": None, "function": {"arguments": '"a"}'}},
        {"id": "c2", "function": {"name": "submit_tags", "arguments": '{"tags":[]}'}},
        {"id": "c1", "function": {"arguments": " "}},
    ])
    assert pending[0]["id"] == "c1"
    assert pending[0]["function"]["arguments"] == '{"q":"a"} '
    assert pending[1]["id"] == "c2"

    stream = iter([
        _chunk({"choices": [{"delta": {"tool_calls": [
            {"index": 1, "id": "call_b", "function": {"name": "submit_tags", "arguments": '{"tags":'}},
            {"index": 0, "id": "call_a", "function": {"name": "web_search", "arguments": '{"query":'}},
        ]}}]}),
        _chunk({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": '"教父"}'}},
            {"index": 1, "function": {"arguments": '[]}'}},
        ]}, "finish_reason": "tool_calls"}]}),
        _chunk({"usage": {"prompt_tokens": 20, "completion_tokens": 10}}),
    ])
    raw = _drain_stream(stream, call_timeout=10.0, model="m")
    resp = LLMResponse("", raw["usage"], raw, True, raw["choices"][0]["message"]["tool_calls"])
    assert resp.finish_reason == "tool_calls"
    assert resp.has_tool_calls
    parsed = resp.parsed_tool_calls()
    assert [(c.id, c.name, c.arguments) for c in parsed] == [
        ("call_a", "web_search", {"query": "教父"}),
        ("call_b", "submit_tags", {"tags": []}),
    ]


# ---------- 协议降级（同步 OpenAIClient 与异步 RequestScheduler） ----------


def test_openai_client_protocol_downgrades_without_burning_retry_quota():
    seen = []

    def transport(model, messages, temperature, response_format, extra_body, max_tokens=None):
        seen.append(dict(extra_body or {}))
        if len(seen) == 1:
            raise RuntimeError("Invalid parameter: parallel_tool_calls is not supported")
        if len(seen) == 2:
            raise RuntimeError("tool_choice must be 'auto' for this model")
        return {"choices": [{"message": {"content": "done"}, "finish_reason": "stop"}], "usage": {}}

    client = OpenAIClient("m", transport=transport, request_interval=0, max_retries=1)
    resp = client.complete(
        [{"role": "user", "content": "x"}],
        "r",
        tools=[_SEARCH_SCHEMA],
        tool_choice=force_tool("web_search"),
        parallel_tool_calls=False,
    )
    assert resp.ok and resp.content == "done"
    assert len(seen) == 3
    assert "parallel_tool_calls" in seen[0]
    assert "parallel_tool_calls" not in seen[1]
    assert seen[1]["tool_choice"] == force_tool("web_search")
    assert seen[2]["tool_choice"] == "auto"


def test_sync_downgrade_preserves_transport_failure_and_stops():
    attempts = []

    def transport(*args):
        attempts.append(args[4])
        if len(attempts) == 1:
            raise RuntimeError("parallel_tool_calls unsupported")
        raise OSError("gateway offline")

    client = OpenAIClient("m", transport=transport, request_interval=0, max_retries=1)
    response = client.complete([], "r", tools=[_SEARCH_SCHEMA], parallel_tool_calls=False)
    assert len(attempts) == 2
    assert not response.ok and response.raw["error"] == "gateway offline"


def test_scheduler_protocol_downgrades_and_detailed_audit():
    seen = []

    def transport(model, messages, temperature, response_format, extra_body, max_tokens=None):
        seen.append(dict(extra_body or {}))
        if len(seen) == 1:
            raise RuntimeError("parallel_tool_calls unsupported")
        if len(seen) == 2:
            raise RuntimeError("tool_choice only supports auto")
        return {
            "choices": [{
                "message": {
                    "content": "",
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "web_search", "arguments": '{"query":"q"}'},
                    }],
                },
                "finish_reason": "tool_calls",
            }],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3},
        }

    client = OpenAIClient("m", transport=transport, request_interval=0, max_retries=1)

    async def run():
        return await scheduler().complete(
            client,
            [{"role": "user", "content": "x"}],
            "req-1",
            "web_derived",
            tools=[_SEARCH_SCHEMA],
            tool_choice=force_tool("web_search"),
            parallel_tool_calls=False,
        )

    with timing_audit(detailed=True) as audit:
        resp = run_sync(run(), 1)
    assert resp.ok and resp.has_tool_calls
    assert len(seen) == 3
    assert seen[2]["tool_choice"] == "auto" and "parallel_tool_calls" not in seen[2]
    last_call = audit["model_calls"][-1]
    assert last_call["tools"] == [_SEARCH_SCHEMA]
    assert last_call["tool_choice"] == "auto"
    assert last_call["response"]["tool_calls"] == resp.tool_calls


def test_minimal_two_arg_client_stub_remains_compatible():
    class MinimalClient:
        model = "stub"

        def complete(self, messages, run_id):
            return LLMResponse("ok", {}, {}, True)

    with timing_audit() as audit:
        resp = timed_complete(
            MinimalClient(),
            [{"role": "user", "content": "x"}],
            "r1",
            tools=[_SEARCH_SCHEMA],
            tool_choice="auto",
            parallel_tool_calls=False,
        )
    assert resp.ok and resp.content == "ok"
    assert len(audit["model_calls"]) == 1

    async def run():
        return await scheduler().complete(
            MinimalClient(),
            [{"role": "user", "content": "x"}],
            "r2",
            "web_derived",
            tools=[_SEARCH_SCHEMA],
            tool_choice="auto",
            parallel_tool_calls=False,
        )

    assert run_sync(run(), 1).ok


def test_tool_calling_lazy_import_red_line():
    saved = sys.modules.pop("openai", None)
    try:
        client = OpenAIClient(
            "m",
            transport=lambda *a: {"choices": [{"message": {"content": "ok"}}], "usage": {}},
            request_interval=0,
        )
        assert client.complete(
            [{"role": "user", "content": "x"}],
            "r",
            tools=[_SEARCH_SCHEMA],
            tool_choice="auto",
        ).ok
        assert "openai" not in sys.modules
    finally:
        if saved is not None:
            sys.modules["openai"] = saved


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize("status, message, signal", [
    (400, "response_format is incompatible with tool_choice", "tool_choice_unsupported"),
    (400, "parallel_tool_calls and tool_choice only support auto", "tool_choice_unsupported"),
    (500, "json_object not supported", "json_unsupported"),
])
def test_protocol_downgrade_uses_active_options(scheduled, status, message, signal):
    attempts = []

    def send(model, messages, temperature, response_format, extra, max_tokens):
        attempts.append((response_format, (extra or {}).get("tool_choice")))
        if len(attempts) == 1:
            error = RuntimeError("gateway error")
            error.body = {"error": {"message": message, "status": status}}
            raise error
        return {"choices": [{"message": {"content": "ok"}}]}

    client = OpenAIClient("m", transport=send, request_interval=0, max_retries=1)
    force = force_tool("web_search")
    kwargs = {} if signal == "json_unsupported" else {"tools": [_SEARCH_SCHEMA], "tool_choice": force}
    if scheduled:
        with timing_audit() as audit:
            response = run_sync(scheduler_call(client, kwargs))
        assert audit["model_calls"][0]["signal"] == audit["model_calls"][1]["reason"] == signal
    else:
        response = client.complete([], "r", **kwargs)
    assert response.ok
    if signal == "json_unsupported":
        assert attempts == [({"type": "json_object"}, None), (None, None)]
    else:
        assert attempts == [(None, force), (None, "auto")]


async def scheduler_call(client, kwargs):
    return await scheduler().complete(client, [], "r", "web_derived", **kwargs)


@pytest.mark.parametrize("status, message, expected", [
    (500, "gateway crashed while reading response_format", "transport"),
    (429, "tool_choice only supports auto", "rate_limit"),
    (403, "json_object not supported", "auth"),
])
def test_transport_and_priority_errors_do_not_trigger_protocol_fallback(status, message, expected):
    from tagplatform.capabilities.llm.outcomes import classify, from_exception

    exc = RuntimeError(message)
    exc.status_code = status
    assert classify(from_exception(exc)) == expected
