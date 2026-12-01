import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import openai
import pytest

from scripts import search_movie_memes as search
from tagplatform.capabilities.tools import ToolResult


def test_both_arms_receive_identical_prompts_results_and_budget(tmp_path, monkeypatch, capsys):
    film = "测试片（2001）"
    query = {"query": "片中称呼的用法"}
    final = {"candidates": [{
        "term": "片中称呼", "category": "film_derived", "film_link": "人物的称呼",
        "usage_claim": "观众在片外沿用这个称呼", "confidence": "weak",
        "evidence": [{"url": "https://example.com/a", "title": "访谈", "quotation": "观众的原话"}],
    }]}
    tool = Mock(name="bocha")
    tool.name = "bocha_search"
    tool.execute.return_value = ToolResult(tool=tool.name, ok=True, items=[{
        "title": "访谈", "url": "https://example.com/a", "content": "观众的原话",
        "snippet": "", "website": "", "date": "",
    }])
    monkeypatch.setattr(search, "build_bocha_search_tool", lambda _: tool)
    completions = Mock()
    actions = iter([query, final])
    prompts_seen = []

    def respond(**kwargs):
        prompts_seen.append(kwargs["messages"].copy())
        assert kwargs["model"] == search.MODEL
        choice = SimpleNamespace(delta=SimpleNamespace(content=json.dumps(next(actions))))
        return nullcontext([SimpleNamespace(model="test-gateway-model", choices=[choice])])

    completions.create.side_effect = respond
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(openai, "OpenAI", lambda **_: nullcontext(client))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    options = ["--film", film, "--budget", "1"]
    manual, auto = (str(tmp_path / arm) for arm in ("codex", "deepseek"))
    search.main([manual, "--start", *options])
    initial = json.loads(capsys.readouterr().out)
    search.main([manual, "--query", query["query"]])
    reply = json.loads(capsys.readouterr().out)
    assert "总额度是 1 次" in initial[0]["content"] and film in initial[1]["content"]
    assert reply["remaining_searches"] == 0
    with pytest.raises(SystemExit):
        search.main([manual, "--query", "再查一次"])
    submission = tmp_path / "submission.json"
    submission.write_text(json.dumps(final), encoding="utf-8")
    search.main([manual, "--final", str(submission)])
    (tmp_path / "codex" / "candidates.json").unlink()
    search.main([manual, "--final", str(submission)])
    search.main([auto, "--run", *options])
    traces = {}
    for arm in ("codex", "deepseek"):
        folder = tmp_path / arm
        assert json.loads((folder / "candidates.json").read_text(encoding="utf-8")) == final
        trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
        assert trace["stop_reason"] == "budget_reached"
        traces[arm] = trace
    assert traces["codex"]["messages"] == traces["deepseek"]["messages"]
    assert prompts_seen == [initial, traces["codex"]["messages"][:-1]]
    assert traces["deepseek"]["reported_models"] == ["test-gateway-model"]
    assert tool.execute.call_count == 2
    assert tool.execute.call_args.args[0] == {**query, "mode": "web", "summary": True, "max_results": 8}


def test_interrupted_search_stays_charged_on_resume(tmp_path, monkeypatch, capsys):
    tool = Mock()
    tool.name = "bocha_search"
    tool.execute.side_effect = KeyboardInterrupt
    monkeypatch.setattr(search, "build_bocha_search_tool", lambda _: tool)
    folder = str(tmp_path / "codex")
    search.main([folder, "--start", "--film", "原影片"])
    assert "总额度是 10 次" in json.loads(capsys.readouterr().out)[0]["content"]
    with pytest.raises(KeyboardInterrupt):
        search.main([folder, "--query", "已发出的查询"])
    with pytest.raises(SystemExit):
        search.main([folder, "--start", "--film", "另一部片"])
    with pytest.raises(SystemExit):
        search.main([folder, "--start", "--budget", "20"])
    with pytest.raises(SystemExit):
        search.main([folder, "--run"])
    search.main([folder, "--start"])
    last = json.loads(capsys.readouterr().out)[-1]
    reply = json.loads(last["content"])
    assert reply["remaining_searches"] == 9
    assert not reply["ok"] and "中断" in reply["error"]
    tool.execute.assert_called_once()
