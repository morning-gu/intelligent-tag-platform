import json
from threading import Barrier
from types import SimpleNamespace

from tagplatform.capabilities.llm import LLMResponse, OpenAIClient, force_tool
from tagplatform.capabilities.llm.timing import timing_audit
from tagplatform.services.generation.base import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.open.types import DirectoryItem
from tagplatform.services.generation.open.web_search import runner, session
from tagplatform.settings import Settings


def _tool_response(name: str, call_id: str, args: dict | str) -> LLMResponse:
    call = {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": args if isinstance(args, str) else json.dumps(args, ensure_ascii=False),
        },
    }
    return LLMResponse(
        content="",
        usage={"prompt_tokens": 10, "completion_tokens": 5},
        raw={"choices": [{"message": {"content": "", "tool_calls": [call]}, "finish_reason": "tool_calls"}]},
        ok=True,
        tool_calls=[call],
    )


def _text_response(content: str) -> LLMResponse:
    return LLMResponse(
        content=content,
        usage={"prompt_tokens": 10, "completion_tokens": 5},
        raw={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]},
        ok=True,
    )


def start(film, timeout=5):
    policy = GenerationPolicy(web_memes_enabled=True, web_memes_provider="bocha")
    spec = GenerationSpec("t", "a", film, policy, "", "r")
    settings = Settings(
        use_mock_llm=False, bocha_search_api_key="test", mtg_web_memes_timeout=timeout
    )
    return runner.WebSearch(spec, settings, object(), [DirectoryItem("secret", "目录", "目录", "")])


def test_parallel_search_and_conflicts(monkeypatch, content_fixture):
    barrier = Barrier(2)
    calls = []

    def search(*args):
        page = dict(url="u", source="bocha", content="摘要" * 500, snippet="正文")
        calls.append(1)
        return SimpleNamespace(ok=True, items=[page, page], error=None)

    monkeypatch.setattr(session, "search", search)

    class Client:
        def complete(self, messages, run_id, *, json_mode=None, tools=None, tool_choice=None, parallel_tool_calls=None):
            system = messages[0]["content"]
            if "绑定任务" in system:
                assert tools is None and tool_choice is None
                assert "secret" not in str(messages)
                return _text_response(
                    json.dumps({"tags": [dict(tag="A", dir="目录", desc="", scenes=[], reason="")]})
                )

            assert [t["function"]["name"] for t in tools] == ["web_search", "submit_tags"]
            assert parallel_tool_calls is False or tool_choice == force_tool("submit_tags")
            n = sum(1 for m in messages if m.get("role") == "tool")
            if not n:
                assert tool_choice == "auto"
                barrier.wait(timeout=2)
            else:
                assert messages[-2]["role"] == "assistant" and messages[-2]["tool_calls"]
                assert messages[-1]["role"] == "tool"
                reply = json.loads(messages[-1]["content"])
                assert reply["remaining"] == 5 - n
                if n == 1:
                    assert reply["results"][0]["snippet"] == "摘要" * 300
                assert reply["results"][1] == {"url": "u", "duplicate": True}
            if n < 5:
                assert tool_choice == "auto"
                return _tool_response(
                    "web_search",
                    f"ws-{n}",
                    dict(source="community", why="验证", query="词"),
                )
            assert tool_choice == force_tool("submit_tags")
            if "衍生梗" in system:
                return _tool_response(
                    "submit_tags",
                    "sub-derived",
                    dict(
                        tags=[
                            dict(tag=t, dir="热梗", level=l)
                            for t, l in [("A", "scene"), ("a", "content"), ("A!", "scene")]
                        ]
                    ),
                )
            return _tool_response(
                "submit_tags",
                "sub-generic",
                dict(tags=[dict(tag="A", desc="词", reason="理由")]),
            )

    monkeypatch.setattr(runner, "_client", lambda *args: Client())
    with timing_audit() as timing:
        job = start(content_fixture)
        dropped = []
        rows = job.collect(dropped)

    assert len(calls) == 10
    assert [(c.tag, c.level) for c in rows] == [("A", "content"), ("a", "content"), ("A!", "scene")]
    assert (rows[0].desc, rows[0].reason) == ("词", "理由")
    assert dropped[0]["kept"] == rows[0].candidate_id
    assert job.audit["derived"]["trace"]["protocol"] == "native_tool_calling"
    assert job.audit["generic"]["trace"]["protocol"] == "native_tool_calling"
    assert "web_derived" in timing["stages_ms"] and "web_generic" in timing["stages_ms"]
    assert any(c["stage"] == "web_derived" for c in timing["model_calls"])
    assert any(c["stage"] == "web_generic" for c in timing["model_calls"])
    assert job.audit["derived"]["elapsed_ms"] >= 0
    assert job.audit["generic"]["elapsed_ms"] >= 0


def test_early_submission_and_failure_isolation(monkeypatch, content_fixture):
    monkeypatch.setattr(
        session,
        "search",
        lambda *args: SimpleNamespace(ok=True, items=[dict(url="u", snippet="正文")], error=None),
    )

    class Client:
        def complete(self, messages, run_id, *, tools=None, tool_choice=None, **kwargs):
            if "衍生梗" in messages[0]["content"]:
                if not any(m.get("role") == "tool" for m in messages):
                    return _tool_response("web_search", "ws-1", dict(source="community", why="验证", query="词"))
                return _tool_response("submit_tags", "sub-1", dict(tags=[dict(tag="片梗", dir="热梗")]))
            return LLMResponse("", {}, {"error": "单次调用超过 180s"}, False)

    monkeypatch.setattr(runner, "_client", lambda *args: Client())
    job = start(content_fixture)
    assert job.collect([])[0].tag == "片梗"
    assert job.audit["derived"]["status"] == "completed"
    assert job.audit["derived"]["used"] == 1
    assert job.audit["generic"]["status"] == "failed"
    assert job.audit["generic"]["error"] == "RuntimeError"


def test_zero_web_results_blocks_submission(monkeypatch, content_fixture):
    monkeypatch.setattr(
        session,
        "search",
        lambda *args: SimpleNamespace(ok=False, items=[], error="handshake timed out"),
    )
    calls = []

    class Client:
        def complete(self, messages, run_id, *, tools=None, tool_choice=None, **kwargs):
            system = messages[0]["content"]
            calls.append(system)
            if "衍生梗" in system:
                return _tool_response("submit_tags", "sub-0", dict(tags=[dict(tag="无证直交", dir="热梗")]))
            if "通用热梗" in system:
                return _tool_response("web_search", f"ws-{len(calls)}", dict(source="all", why="重试", query="热梗"))
            raise AssertionError("零网页结果不应触发通用热梗绑定")

    monkeypatch.setattr(runner, "_client", lambda *args: Client())
    job = start(content_fixture)
    rows = job.collect([])
    assert rows == []
    assert job.audit["derived"]["no_web_results"] is True
    assert job.audit["derived"]["rejected_without_web_results"] == 1
    assert job.audit["derived"]["submitted"] == 0
    assert job.audit["generic"]["no_web_results"] is True
    assert job.audit["generic"]["used"] == 5
    failure = job.audit["generic"]["trace"]["turns"][0]["tool_results"][0]
    assert not failure["ok"] and failure["error_code"] == "execution_error"
    assert failure["error"] == "handshake timed out"
    assert json.loads(failure["content"])["status"] == "failed"
    assert job.audit["generic"]["submitted"] == 0
    # 预算耗尽且 0 条网页结果时直接停止，不再发起额外强制交稿调用
    assert sum("通用热梗" in s for s in calls) == 5


def test_invalid_tool_args_and_plain_text_recovery(monkeypatch, content_fixture):
    search_calls = []

    def search(*args):
        search_calls.append(args)
        return SimpleNamespace(ok=True, items=[dict(url="u", snippet="正文")], error=None)

    monkeypatch.setattr(session, "search", search)

    class Client:
        def __init__(self):
            self.derived_step = 0

        def complete(self, messages, run_id, *, tools=None, tool_choice=None, **kwargs):
            if "衍生梗" not in messages[0]["content"]:
                return _tool_response("submit_tags", "g0", dict(tags=[]))
            self.derived_step += 1
            if self.derived_step == 1:
                # 非法参数不消耗搜索额度
                return _tool_response("web_search", "bad-1", dict(source="bad", why="x", query="q"))
            if self.derived_step == 2:
                assert "参数校验失败" in messages[-1]["content"]
                return _tool_response("web_search", "ok-1", dict(source="community", why="验证", query="词"))
            if self.derived_step == 3:
                # 纯文本回复触发重试，引导模型调用 submit_tags
                return _text_response("我觉得这个梗很火")
            assert "submit_tags" in messages[-1]["content"]
            assert messages[-2] == {"role": "assistant", "content": "我觉得这个梗很火"}
            return _tool_response("submit_tags", "sub-final", dict(tags=[dict(tag="名场面", dir="热梗", level="scene")]))

    monkeypatch.setattr(runner, "_client", lambda *args: Client())
    job = start(content_fixture)
    with timing_audit() as timing:
        rows = job.collect([])
    calls = [c for c in timing["model_calls"] if c["stage"] == "web_derived"]
    assert calls[-1]["parent_id"] == calls[-2]["request_id"]
    assert calls[-1]["attempt"] == 1 and calls[-1]["batch"] == calls[-2]["batch"]
    assert len(search_calls) == 1
    assert [(r.tag, r.level) for r in rows] == [("名场面", "scene")]
    assert job.audit["derived"]["used"] == 1
    assert job.audit["derived"]["submitted"] == 1


def test_search_client_dispatches_to_gateway(monkeypatch):
    calls = []

    def transport(model, messages, temperature, response_format, extra_body, max_tokens=None):
        calls.append((model, response_format, extra_body))
        return {"choices": [{"message": {"content": '{"tags":[]}'}}]}

    settings = Settings(mtg_web_memes_model="gateway-model")
    client = runner._client(settings, object())
    assert client.call_timeout == 180.0
    monkeypatch.setattr(client, "_build_transport", lambda: transport)
    sample_tools = [{"type": "function", "function": {"name": "web_search", "parameters": {"type": "object"}}}]
    result = client.complete(
        [{"role": "user", "content": "搜索"}],
        "web",
        tools=sample_tools,
        tool_choice="auto",
        parallel_tool_calls=False,
    )
    assert result.ok
    assert calls[0][0] == "gateway-model"
    assert calls[0][1] is None
    assert calls[0][2]["tools"] == sample_tools
    assert calls[0][2]["tool_choice"] == "auto"
    assert calls[0][2]["parallel_tool_calls"] is False


def test_cancel_records_both_search_branches(monkeypatch, content_fixture):
    import asyncio
    import pytest

    class Cancelled:
        def complete(self, messages, run_id, **kwargs):
            raise asyncio.CancelledError()

    monkeypatch.setattr(runner, "_client", lambda *args: Cancelled())
    job = start(content_fixture)
    with pytest.raises(asyncio.CancelledError):
        job.collect([])
    assert job.audit["derived"]["status"] == job.audit["generic"]["status"] == "cancelled"


def test_cancel_before_search_does_not_charge_either_budget(monkeypatch, content_fixture):
    import asyncio
    import pytest

    class Client:
        def complete(self, messages, run_id, **kwargs):
            return _tool_response("web_search", "q", dict(source="all", why="验证", query="词"))

    def cancel():
        raise asyncio.CancelledError()

    monkeypatch.setattr(runner, "_client", lambda *args: Client())
    monkeypatch.setattr(session, "check_cancelled", cancel)
    job = start(content_fixture)
    with pytest.raises(asyncio.CancelledError):
        job.collect([])
    for stage in ("derived", "generic"):
        assert job.audit[stage]["status"] == "cancelled"
        assert job.audit[stage].get("used", 0) == 0


def test_failed_terminal_call_retries_under_same_request(monkeypatch, content_fixture):
    monkeypatch.setattr(
        session, "search",
        lambda *args: SimpleNamespace(ok=True, items=[dict(url="u", snippet="正文")], error=None),
    )

    class Client:
        def complete(self, messages, run_id, *, tools=None, tool_choice=None, **kwargs):
            if "衍生梗" not in messages[0]["content"]:
                return _tool_response("submit_tags", "generic", {"tags": []})
            if messages[-1]["role"] != "tool":
                return _tool_response("web_search", "q", dict(source="all", why="验证", query="词"))
            if messages[-1]["tool_call_id"] == "q":
                return _tool_response("submit_tags", "bad", {})
            assert tool_choice == force_tool("submit_tags")
            assert [t["function"]["name"] for t in tools] == ["web_search", "submit_tags"]
            return _tool_response("submit_tags", "fixed", {"tags": [{"tag": "片梗"}]})

    monkeypatch.setattr(runner, "_client", lambda *args: Client())
    job = start(content_fixture)
    with timing_audit() as timing:
        assert [row.tag for row in job.collect([])] == ["片梗"]
    calls = [c for c in timing["model_calls"] if c["stage"] == "web_derived"]
    assert [(c["batch"], c["attempt"]) for c in calls] == [(1, 0), (2, 0), (2, 1)]
    assert calls[2]["parent_id"] == calls[1]["request_id"]
    assert job.audit["derived"]["used"] == 1


def test_auto_only_gateway_cannot_execute_search_after_budget(monkeypatch, content_fixture):
    searches = []
    schemas = []

    def search(*args):
        searches.append(args)
        return SimpleNamespace(ok=True, items=[dict(url="u", snippet="正文")], error=None)

    def transport(model, messages, temperature, response_format, extra_body, max_tokens):
        schemas.append(extra_body["tools"])
        if extra_body["tool_choice"] != "auto":
            raise RuntimeError("tool_choice only supports auto")
        if messages[-1]["role"] == "tool" and messages[-1]["tool_call_id"] == "extra":
            assert json.loads(messages[-1]["content"])["error_code"] == "budget_exceeded"
            return _tool_response("submit_tags", "ok", {"tags": [{"tag": "片梗"}]}).raw
        call_id = "extra" if messages[-1]["role"] == "tool" else "first"
        return _tool_response("web_search", call_id, dict(source="all", why="验证", query="词")).raw

    monkeypatch.setattr(session, "search", search)
    client = OpenAIClient("m", transport=transport, request_interval=0, max_retries=1)
    monkeypatch.setattr(runner, "_client", lambda *args: client)
    job = start(content_fixture)
    job.jobs.pop("generic")
    job.audit["derived"]["budget"] = 1
    assert [row.tag for row in job.collect([])] == ["片梗"]
    assert len(searches) == 1
    assert len(schemas) == 5 and all(s == schemas[0] for s in schemas)
