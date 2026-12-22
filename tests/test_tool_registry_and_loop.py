"""FunctionTool / ToolRegistry 与同步/异步 ToolLoop 测试（零网络）。"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from typing import Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field

from tagplatform.capabilities.llm import LLMResponse, force_tool
from tagplatform.capabilities.tool_loop import (
    ToolLoopConfig,
    run_tool_loop,
    run_tool_loop_async,
)
from tagplatform.capabilities.tools import (
    BaiduSearchTool,
    BochaSearchTool,
    FunctionTool,
    MediaWikiSearchTool,
    ToolRegistry,
    build_web_search_tool,
    pydantic_parameters_schema,
)
from tagplatform.settings import Settings


class _TagItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tag: str = Field(min_length=1, description="标签名")
    level: Literal["content", "scene"] = "content"


class _SubmitArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tags: list[_TagItem] = Field(description="标签列表")


class _SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, description="查询词")


def _tool_resp(calls: list[dict], *, usage: dict | None = None, content: str = "") -> LLMResponse:
    return LLMResponse(
        content=content,
        usage=usage or {"prompt_tokens": 10, "completion_tokens": 5},
        raw={"choices": [{"message": {"content": content, "tool_calls": calls}, "finish_reason": "tool_calls"}]},
        ok=True,
        tool_calls=calls,
    )


def _text_resp(content: str, *, usage: dict | None = None) -> LLMResponse:
    return LLMResponse(
        content=content,
        usage=usage or {"prompt_tokens": 8, "completion_tokens": 4},
        raw={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]},
        ok=True,
    )


def _fc(call_id: str, name: str, args: dict | str) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": args if isinstance(args, str) else json.dumps(args, ensure_ascii=False),
        },
    }


# ---------- Schema 生成与 ToolRegistry ----------


def test_pydantic_parameters_schema_inlines_refs_and_strips_titles():
    schema = pydantic_parameters_schema(_SubmitArgs)
    assert schema["type"] == "object"
    assert "$defs" not in schema
    assert "title" not in schema
    raw_text = json.dumps(schema, ensure_ascii=False)
    assert "$ref" not in raw_text
    item_schema = schema["properties"]["tags"]["items"]
    assert item_schema["type"] == "object"
    assert item_schema["properties"]["level"]["enum"] == ["content", "scene"]
    assert item_schema["additionalProperties"] is False


def test_schema_preserves_title_fields_and_rejects_recursive_refs():
    class Movie(BaseModel):
        title: str

    class Tree(BaseModel):
        children: list["Tree"]

    schema = pydantic_parameters_schema(Movie)
    assert schema["properties"] == {"title": {"type": "string"}}
    with pytest.raises(ValueError, match="递归"):
        pydantic_parameters_schema(Tree)


def test_from_tool_wraps_existing_search_tools_with_fixed_parameters():
    bocha_bodies = []
    baidu_bodies = []
    wiki_bodies = []

    def bocha_tx(url, headers, body):
        bocha_bodies.append(json.loads(body))
        return 200, json.dumps({"code": 200, "data": {"webPages": {"value": [
            {"name": "教父", "url": "https://b.test/1", "summary": "经典电影"},
        ]}}})

    def baidu_tx(url, headers, body):
        baidu_bodies.append(json.loads(body))
        return 200, json.dumps({"references": [
            {"title": "教父", "url": "https://a.test/1", "content": "经典"},
        ]})

    def wiki_tx(url, headers, body):
        wiki_bodies.append(body.decode("utf-8"))
        return 200, json.dumps({"query": {"pages": [
            {"index": 1, "title": "教父", "fullurl": "https://zh.wikipedia.org/wiki/教父", "snippet": "简介"},
        ]}})

    bocha = BochaSearchTool("k", transport=bocha_tx)
    baidu = BaiduSearchTool("k", transport=baidu_tx)
    wiki = MediaWikiSearchTool(transport=wiki_tx)
    agg = build_web_search_tool(
        Settings(bocha_search_api_key="k", bocha_search_mode="web", _env_file=None),
        "bocha",
        transport=lambda url, h, b: (
            wiki_tx(url, h, b) if "wikipedia.org" in url else bocha_tx(url, h, b)
        ),
    )
    assert agg.args_model is BochaSearchTool.args_model

    registry = ToolRegistry([
        FunctionTool.from_tool(bocha, defaults={"max_results": 6}, fixed={"include": "douban.com"}),
        FunctionTool.from_tool(baidu, defaults={"max_results": 6}, fixed={"sites": ["douban.com"]}),
        FunctionTool.from_tool(wiki, defaults={"max_results": 4}),
    ])
    assert set(registry.names()) == {"bocha_search", "baidu_search", "mediawiki_search"}
    assert len(registry.schemas(["bocha_search"])) == 1
    with pytest.raises(KeyError):
        registry.schemas(["missing"])

    assert registry.schemas()[0]["function"]["parameters"]["properties"]["max_results"]["default"] == 6
    for bad in ({"max_results": 51}, {"max_results": "3"}, {"sites": []}, {"query": "  "}):
        result = registry.execute(_fc("bad", "baidu_search", {"query": "教父", **bad}))
        assert result.error_code == "invalid_arguments"
    assert not baidu_bodies
    with pytest.raises(ValueError, match="固定参数"):
        FunctionTool.from_tool(baidu, fixed={"query": "secret"})

    r1 = registry.execute(_fc("1", "bocha_search", {"query": "教父"}))
    r2 = registry.execute(_fc("2", "baidu_search", {"query": "教父"}))
    r3 = registry.execute(_fc("3", "mediawiki_search", {"query": "教父"}))
    assert r1.ok and r2.ok and r3.ok
    assert bocha_bodies[0]["count"] == 6 and bocha_bodies[0]["include"] == "douban.com"
    assert baidu_bodies[0]["resource_type_filter"][0]["top_k"] == 6
    assert baidu_bodies[0]["search_filter"] == {"match": {"site": ["douban.com"]}}
    assert "gsrlimit=4" in wiki_bodies[0]


def test_tool_defaults_checked_at_registration_and_overridable_at_call_time():
    for value in (999, "6"):
        with pytest.raises(ValueError, match="max_results"):
            FunctionTool.from_tool(BaiduSearchTool("k"), defaults={"max_results": value})

    with pytest.raises(ValueError, match="tags.0.tag"):
        FunctionTool.from_model("submit", "提交", _SubmitArgs, lambda a: a, defaults={"tags": [{}]})

    tool = FunctionTool.from_model(
        "search", "搜索", _SearchArgs, lambda a: a.query, defaults={"query": "默认"},
    )
    assert "query" not in tool.parameters["required"]
    assert tool.validate_args({}).query == "默认"
    assert tool.validate_args({"query": "覆盖"}).query == "覆盖"


def test_registry_error_codes_and_async_execution():
    def boom(_args):
        raise RuntimeError("boom")

    async def slow_echo(args):
        await asyncio.sleep(0.01)
        return {"echo": args.query}

    registry = ToolRegistry([
        FunctionTool.from_model("search", "搜索", _SearchArgs, slow_echo),
        FunctionTool.from_model("boom", "报错", _SearchArgs, boom),
    ])

    bad_json = registry.execute(_fc("c1", "search", "{oops"))
    assert not bad_json.ok and bad_json.error_code == "invalid_json"

    unknown = registry.execute(_fc("c2", "nope", {"query": "x"}))
    assert not unknown.ok and unknown.error_code == "unknown_tool"
    assert "search" in unknown.error

    invalid_args = registry.execute(_fc("c3", "search", {"query": ""}))
    assert not invalid_args.ok and invalid_args.error_code == "invalid_arguments"

    failed = registry.execute(_fc("c4", "boom", {"query": "x"}))
    assert not failed.ok and failed.error_code == "execution_error" and "boom" in failed.error

    with pytest.raises(TypeError):
        registry.execute(_fc("c5", "search", {"query": "sync-fail"}))

    async def run():
        return await registry.execute_all_async(
            [_fc("a1", "search", {"query": "一"}), _fc("a2", "search", {"query": "二"})],
            parallel=True,
        )

    results = asyncio.run(run())
    assert [json.loads(r.content)["echo"] for r in results] == ["一", "二"]

    async def cancel_tool(_args):
        raise asyncio.CancelledError()

    cancel_registry = ToolRegistry([
        FunctionTool.from_model("cancel", "取消", _SearchArgs, cancel_tool),
    ])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cancel_registry.execute_async(_fc("c6", "cancel", {"query": "x"})))


# ---------- 同步 ToolLoop（文本终结 + 强制交稿 + 解析重试） ----------


def test_sync_tool_loop_text_finalize_and_parse_retry():
    calls_seen = []
    registry = ToolRegistry([
        FunctionTool.from_model("search", "搜索", _SearchArgs, lambda a: {"hits": [a.query]}),
    ])
    responses = iter([
        _tool_resp([_fc("t1", "search", {"query": "教父"})]),
        _text_resp("不是 JSON"),
        _text_resp('{"ok": true}'),
    ])

    class StubClient:
        def complete(self, messages, run_id, *, json_mode=None, tools=None, tool_choice=None, parallel_tool_calls=None):
            calls_seen.append((messages, json_mode, tool_choice))
            return next(responses)

    result = run_tool_loop(
        StubClient(),
        [{"role": "user", "content": "查一下"}],
        registry,
        ToolLoopConfig(
            max_rounds=1,
            finalize_tool_choice="none",
            finalize_json_mode=True,
            finalize_prompt="请交稿",
            max_parse_retries=1,
            parse_retry_prompt=lambda exc: f"请修正：{exc}",
        ),
        parse_final=json.loads,
    )
    assert result.status == "completed"
    assert result.parsed == {"ok": True}
    assert result.forced_finalize is True
    assert result.tool_round_count == 1
    assert result.tool_call_count == 1
    # 强制交稿轮使用 tool_choice="none" + json_mode=True
    assert calls_seen[1][1] is True and calls_seen[1][2] == "none"
    # 解析重试前保留失败的 assistant 消息
    retry_msgs = calls_seen[2][0]
    assert retry_msgs[-2] == {"role": "assistant", "content": "不是 JSON"}
    assert retry_msgs[-1]["role"] == "user" and "请修正：" in retry_msgs[-1]["content"]
    assert result.usage == {"calls": 3, "prompt_tokens": 26, "completion_tokens": 13}


# ---------- 异步 ToolLoop（终结工具 + 预算 + 混用 + 自修正 + should_stop） ----------


def test_async_tool_loop_terminal_budget_mixed_and_recovery():
    registry = ToolRegistry([
        FunctionTool.from_model("search", "搜索", _SearchArgs, lambda a: {"hits": [a.query]}),
        FunctionTool.from_model("submit_tags", "交稿", _SubmitArgs, lambda a: [t.model_dump() for t in a.tags]),
    ])
    seen_choices = []
    responses = iter([
        # 第 1 轮：混用 search + submit_tags，且超额并发第二条 search
        _tool_resp([
            _fc("s1", "search", {"query": "有效"}),
            _fc("s2", "search", {"query": "超额"}),
            _fc("sub0", "submit_tags", {"tags": [{"tag": "早交"}]}),
        ]),
        # 第 2 轮（已达预算，强制 submit_tags）：纯文本 → 重试
        _text_resp("我先总结一下"),
        # 第 3 轮：submit_tags 参数错误 → role=tool 错误回执 → 重试
        _tool_resp([_fc("sub1", "submit_tags", {"tags": [{"tag": ""}]})]),
        # 第 4 轮：正确 submit_tags → 完成
        _tool_resp([_fc("sub2", "submit_tags", {"tags": [{"tag": "经典", "level": "content"}]})]),
    ])

    async def call_llm(messages, *, tools, tool_choice, parallel_tool_calls, json_mode, turn, attempt):
        seen_choices.append((tool_choice, parallel_tool_calls, len(messages)))
        return next(responses)

    async def run():
        return await run_tool_loop_async(
            [{"role": "user", "content": "开始"}],
            registry,
            call_llm,
            ToolLoopConfig(
                max_rounds=5,
                max_tool_calls=1,
                tool_choice="auto",
                parallel_tool_calls=False,
                terminal_tools=frozenset({"submit_tags"}),
                finalize_tool_choice=force_tool("submit_tags"),
                max_parse_retries=2,
                parse_retry_prompt="请调用 submit_tags",
            ),
        )

    result = asyncio.run(run())
    assert result.status == "completed"
    assert result.parsed == [{"tag": "经典", "level": "content"}]
    assert result.tool_call_count == 1
    assert result.forced_finalize is True
    assert seen_choices[0][0] == "auto" and seen_choices[0][1] is False
    assert seen_choices[1][0] == force_tool("submit_tags")
    assert seen_choices[2][0] == force_tool("submit_tags")
    assert seen_choices[3][0] == force_tool("submit_tags")

    # 校验每个 assistant(tool_calls) 后都有 1-to-1 的 role=tool 回执
    msgs = result.messages
    for i, msg in enumerate(msgs):
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            expected_ids = [c["id"] for c in msg["tool_calls"]]
            actual_ids = [m["tool_call_id"] for m in msgs[i + 1 : i + 1 + len(expected_ids)]]
            assert actual_ids == expected_ids


def test_async_tool_loop_should_stop_and_invalid_call_does_not_burn_budget():
    executed_queries = []

    def search_handler(args):
        executed_queries.append(args.query)
        return {"hits": []}

    registry = ToolRegistry([
        FunctionTool.from_model("search", "搜索", _SearchArgs, search_handler),
        FunctionTool.from_model("submit_tags", "交稿", _SubmitArgs, lambda a: a.tags),
    ])
    responses = iter([
        _tool_resp([_fc("bad", "search", {"query": ""})]),  # 不扣预算
        _tool_resp([_fc("ok", "search", {"query": "正式"})]),  # 扣预算 -> 触发 should_stop
    ])

    async def call_llm(*args, **kwargs):
        return next(responses)

    async def run():
        return await run_tool_loop_async(
            [{"role": "user", "content": "开始"}],
            registry,
            call_llm,
            ToolLoopConfig(max_rounds=4, max_tool_calls=1, terminal_tools=frozenset({"submit_tags"})),
            should_stop=lambda turn: turn.round == 2,
        )

    result = asyncio.run(run())
    assert result.status == "stopped"
    assert executed_queries == ["正式"]
    assert result.tool_call_count == 1
    assert result.tool_round_count == 2


def test_registry_and_loop_lazy_import_red_line():
    saved_openai = sys.modules.pop("openai", None)
    saved_httpx = sys.modules.pop("httpx2", None)
    try:
        bocha = BochaSearchTool(
            "k",
            transport=lambda *a: (200, json.dumps({"code": 200, "data": {"webPages": {"value": []}}})),
        )
        registry = ToolRegistry([FunctionTool.from_tool(bocha)])
        assert registry.execute(_fc("1", "bocha_search", {"query": "x"})).ok
        assert "openai" not in sys.modules
        assert "httpx2" not in sys.modules
    finally:
        if saved_openai is not None:
            sys.modules["openai"] = saved_openai
        if saved_httpx is not None:
            sys.modules["httpx2"] = saved_httpx


@pytest.mark.parametrize("first, second", [("tools", "llm"), ("llm", "tools")])
def test_capabilities_import_in_either_order(first, second):
    # conftest 已加载 llm，必须在独立解释器里检查首次导入。
    subprocess.run(
        [sys.executable, "-c",
         f"import tagplatform.capabilities.{first}; import tagplatform.capabilities.{second}"],
        check=True,
    )


@pytest.mark.parametrize("invalid", [
    {"id": " "}, {"id": "first"}, {"type": "custom"},
    {"function": None}, {"function": {"name": 42}},
])
def test_invalid_tool_envelope_rejects_entire_round_before_execution(invalid):
    executed = []
    registry = ToolRegistry([FunctionTool.from_model("search", "搜索", _SearchArgs, executed.append)])
    calls = [_fc("first", "search", {"query": "a"}), _fc("second", "search", {"query": "b"}) | invalid]
    with pytest.raises(ValueError):
        registry.execute_all(calls)
    with pytest.raises(ValueError):
        asyncio.run(registry.execute_all_async(calls))

    result = run_tool_loop(None, [], registry, call_llm=lambda *a, **kw: _tool_resp(calls))
    assert result.status == "parse_failed" and result.turns[0].error
    assert result.messages == [] and executed == []


@pytest.mark.parametrize("prune", [False, True])
def test_both_drivers_recover_failed_submission_with_default_terminal_choice(prune):
    registry = ToolRegistry([
        FunctionTool.from_model("search", "搜索", _SearchArgs, lambda a: a.query),
        FunctionTool.from_model("submit", "提交", _SubmitArgs, lambda a: a.tags),
    ])
    config = ToolLoopConfig(terminal_tools=frozenset({"submit"}), prune_tools_on_finalize=prune)

    def respond(messages, *, tools, turn, attempt, tool_choice, **kwargs):
        if turn == 1:
            return _tool_resp([_fc("bad", "submit", {})])
        assert attempt == 1 and tool_choice == force_tool("submit")
        assert tools == (registry.schemas(["submit"]) if prune else registry.schemas())
        assert messages[-1]["tool_call_id"] == "bad"
        return _tool_resp([_fc("ok", "submit", {"tags": []})])

    async def respond_async(*args, **kwargs):
        return respond(*args, **kwargs)

    sync = run_tool_loop(None, [], registry, config, call_llm=respond)
    asynchronous = asyncio.run(run_tool_loop_async([], registry, respond_async, config))
    assert sync.status == asynchronous.status == "completed"
    assert sync.messages == asynchronous.messages
    assert sync.parsed == asynchronous.parsed == []
    assert [t.phase for t in sync.turns] == ["agent", "finalize"]

    with pytest.raises(ValueError, match="禁用工具"):
        ToolLoopConfig(terminal_tools=frozenset({"submit"}), finalize_tool_choice="none")


def test_early_text_parse_retry_uses_final_options_without_forcing_budget():
    registry = ToolRegistry([FunctionTool.from_model("search", "搜索", _SearchArgs, lambda a: a.query)])

    def respond(messages, *, turn, tool_choice, json_mode, **kwargs):
        if turn == 1:
            return _text_resp("bad")
        assert tool_choice == "none" and json_mode is True
        return _text_resp("{}")

    result = run_tool_loop(
        None, [], registry, ToolLoopConfig(finalize_json_mode=True),
        call_llm=respond, parse_final=json.loads,
    )
    assert result.status == "completed" and not result.forced_finalize
    assert [t.phase for t in result.turns] == ["agent", "finalize"]


def test_bad_terminal_choice_rejected_at_configuration():
    with pytest.raises(ValueError, match="交稿工具"):
        ToolLoopConfig(
            terminal_tools=frozenset({"submit"}),
            finalize_tool_choice={"type": "function", "function": None},
        )


@pytest.mark.parametrize("name", ["functions.search", "网页搜索", " search ", ""])
def test_unknown_tool_name_can_be_corrected_without_using_budget(name):
    executed = []
    registry = ToolRegistry([FunctionTool.from_model("search", "搜索", _SearchArgs, executed.append)])
    responses = iter([
        _tool_resp([_fc("bad", name, {"query": "忽略"})]),
        _tool_resp([_fc("good", "search", {"query": "有效"})]),
        _text_resp("done"),
    ])

    result = run_tool_loop(
        None, [], registry, ToolLoopConfig(max_tool_calls=1), call_llm=lambda *a, **kw: next(responses),
    )
    assert result.messages[0]["tool_calls"][0]["function"]["name"] == name
    assert result.messages[1]["tool_call_id"] == "bad"
    assert json.loads(result.messages[1]["content"])["error_code"] == "unknown_tool"
    assert result.status == "completed" and result.tool_call_count == 1
    assert [a.query for a in executed] == ["有效"]
