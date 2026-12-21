import json
from threading import Barrier
from types import SimpleNamespace

from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.services.generation.base import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.open.types import DirectoryItem
from tagplatform.services.generation.open.web_search import runner, session
from tagplatform.settings import Settings


def test_parallel_search_and_conflicts(monkeypatch, content_fixture):
    barrier = Barrier(2)
    calls = []

    def search(*args):
        page = dict(url="u", source="bocha", content="摘要" * 500, snippet="正文")
        calls.append(1)
        return SimpleNamespace(ok=True, items=[page, page], error=None)

    monkeypatch.setattr(session, "search", search)

    class Client:
        def complete(self, messages, run_id, json_mode=True):
            system = messages[0]["content"]
            if "绑定任务" in system:
                assert "secret" not in str(messages)
                return response(
                    tags=[dict(tag="A", dir="目录", desc="", scenes=[], reason="")]
                )
            n = len(messages) // 2 - 1
            if not n:
                barrier.wait(timeout=2)
            else:
                reply = json.loads(messages[-1]["content"])
                assert reply["remaining"] == 5 - n
                if n == 1:
                    assert reply["results"][0]["snippet"] == "摘要" * 400
                assert reply["results"][1] == {"url": "u", "duplicate": True}
            if n < 5:
                return response(source="community", why="验证", query="词")
            if "衍生梗" in system:
                return response(
                    tags=[
                        dict(tag=t, desc="热梗的通用释义", reason="片中出处与观众用法", level=l)
                        for t, l in [("A", "scene"), ("a", "content"), ("A!", "scene")]
                    ]
                )
            return response(tags=[dict(tag="A", desc="词", reason="理由")])

    from tagplatform.capabilities.llm.timing import timing_audit

    monkeypatch.setattr(runner, "_client", lambda *args: Client())
    with timing_audit() as timing:
        job = start(content_fixture)
        dropped = []
        rows = job.collect(dropped)
    assert len(calls) == 10
    assert [(c.tag, c.level) for c in rows] == [("A", "content"), ("a", "content"), ("A!", "scene")]
    assert (rows[0].desc, rows[0].reason) == ("词", "理由")
    assert all(c.dir_path == "热梗" and c.scenes == () for c in rows[1:])
    assert dropped[0]["kept"] == rows[0].candidate_id
    assert "web_derived" in timing["stages_ms"] and "web_generic" in timing["stages_ms"]
    assert any(c["stage"] == "web_derived" for c in timing["model_calls"])
    assert any(c["stage"] == "web_generic" for c in timing["model_calls"])
    assert job.audit["derived"]["elapsed_ms"] >= 0
    assert job.audit["generic"]["elapsed_ms"] >= 0


def response(**kwargs):
    return LLMResponse(f"```json\n{json.dumps(kwargs)}\n```", {}, {}, True)


def start(film, timeout=5):
    policy = GenerationPolicy(web_memes_enabled=True, web_memes_provider="bocha")
    spec = GenerationSpec("t", "a", film, policy, "", "r")
    settings = Settings(
        use_mock_llm=False, bocha_search_api_key="test", mtg_web_memes_timeout=timeout
    )
    return runner.WebSearch(spec, settings, object(), [DirectoryItem("secret", "目录", "目录", "")])


def test_early_submission_and_failure_isolation(monkeypatch, content_fixture):
    monkeypatch.setattr(
        session,
        "search",
        lambda *args: SimpleNamespace(ok=True, items=[dict(url="u", snippet="正文")], error=None),
    )

    class Client:
        def complete(self, messages, run_id, json_mode=True):
            if "衍生梗" in messages[0]["content"]:
                if len(messages) == 2:
                    return response(source="community", why="验证", query="词")
                return response(tags=[dict(tag="旧错路由", dir="其他"), dict(tag="片梗", dir="热梗")])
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
        def complete(self, messages, run_id, json_mode=True):
            system = messages[0]["content"]
            calls.append(system)
            if "衍生梗" in system:
                return response(tags=[dict(tag="无证直交", dir="热梗")])
            if "通用热梗" in system:
                return response(source="all", why="重试", query="热梗")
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
    assert job.audit["generic"]["submitted"] == 0
    assert sum("通用热梗" in s for s in calls) == 5


def test_search_client_dispatches_to_gateway(monkeypatch):
    calls = []

    def transport(model, *args):
        calls.append(model)
        return {"choices": [{"message": {"content": '{"tags":[]}'}}]}

    settings = Settings(mtg_web_memes_model="gateway-model")
    client = runner._client(settings, object())
    assert client.call_timeout == 180.0
    monkeypatch.setattr(client, "_build_transport", lambda: transport)
    result = client.complete([{"role": "user", "content": "搜索"}], "web")
    assert result.ok and calls == ["gateway-model"]


def test_cancel_records_both_search_branches(monkeypatch, content_fixture):
    import asyncio
    import pytest

    class Cancelled:
        def complete(self, messages, run_id, json_mode=True):
            raise asyncio.CancelledError()

    monkeypatch.setattr(runner, "_client", lambda *args: Cancelled())
    job = start(content_fixture)
    with pytest.raises(asyncio.CancelledError):
        job.collect([])
    assert job.audit["derived"]["status"] == job.audit["generic"]["status"] == "cancelled"
