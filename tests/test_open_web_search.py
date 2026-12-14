import json
from threading import Barrier, Event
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
        page = dict(url="u", snippet="正文")
        calls.append(1)
        return SimpleNamespace(ok=True, items=[page, page], error=None)

    monkeypatch.setattr(session, "search", search)

    class Client:
        def complete(self, messages, run_id):
            system = messages[0]["content"]
            if "绑定任务" in system:
                assert "secret" not in str(messages)
                return response(
                    tags=[dict(tag="A", dir="目录", desc="新释义", scenes=[], reason="理由")]
                )
            n = len(messages) // 2 - 1
            if not n:
                barrier.wait(timeout=2)
            else:
                reply = json.loads(messages[-1]["content"])
                assert reply["remaining"] == 5 - n
                assert reply["results"][1] == {"url": "u", "duplicate": True}
            if n < 5:
                return response(source="community", why="验证", query="词")
            if "衍生梗" in system:
                return response(
                    tags=[
                        dict(tag=t, dir="热梗", level=l)
                        for t, l in [("A", "scene"), ("a", "content"), ("A!", "scene")]
                    ]
                )
            return response(tags=[dict(tag="A", desc="词", reason="理由")])

    monkeypatch.setattr(runner, "_client", lambda *args: Client())
    job = start(content_fixture)
    dropped = []
    rows = job.collect(dropped)
    assert len(calls) == 10
    assert [(c.tag, c.level) for c in rows] == [("A", "content"), ("a", "content"), ("A!", "scene")]
    assert dropped[0]["kept"] == rows[0].candidate_id


def response(**kwargs):
    return LLMResponse(json.dumps(kwargs), {}, {}, True)


def start(film, timeout=5):
    policy = GenerationPolicy(web_memes_enabled=True, web_memes_provider="bocha")
    spec = GenerationSpec("t", "a", film, policy, "", "r")
    settings = Settings(
        use_mock_llm=False, bocha_search_api_key="test", mtg_web_memes_timeout=timeout
    )
    return runner.WebSearch(spec, settings, object(), [DirectoryItem("secret", "目录", "目录", "")])


def test_early_submission_and_timeout(monkeypatch, content_fixture):
    gate = Event()
    monkeypatch.setattr(
        session,
        "search",
        lambda *args: SimpleNamespace(ok=True, items=[dict(url="u", snippet="正文")], error=None),
    )

    class Client:
        def complete(self, messages, run_id):
            if "衍生梗" in messages[0]["content"]:
                if len(messages) == 2:
                    return response(source="community", why="验证", query="词")
                return response(tags=[dict(tag="片梗", dir="热梗")])
            gate.wait(timeout=1)
            return response(tags=[])

    monkeypatch.setattr(runner, "_client", lambda *args: Client())
    job = start(content_fixture, 0.15)
    try:
        assert job.collect([])[0].tag == "片梗"
        assert job.audit["derived"]["used"] == 1
        assert job.audit["generic"]["status"] == "timeout"
    finally:
        gate.set()


def test_zero_web_results_blocks_submission(monkeypatch, content_fixture):
    monkeypatch.setattr(
        session,
        "search",
        lambda *args: SimpleNamespace(ok=False, items=[], error="handshake timed out"),
    )
    calls = []

    class Client:
        def complete(self, messages, run_id):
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
    monkeypatch.setattr(client, "_build_transport", lambda: transport)
    result = client.complete([{"role": "user", "content": "搜索"}], "web")
    assert result.ok and calls == ["gateway-model"]
