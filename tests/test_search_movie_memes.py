import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pydantic
import pytest

from scripts.search_movie_memes import main
from tagplatform.services.generation import movie_memes as search
from tagplatform.capabilities.tools import ToolResult

QUERY = {
    "category": "film_derived", "source": "community",
    "lead": "片中称呼", "why": "确认片外有人沿用", "query": "片中称呼的用法",
}


def query_args(action: dict) -> list[str]:
    return ["--query", action["query"], "--category", action["category"], "--source", action["source"],
            "--lead", action["lead"], "--why", action["why"]]


def test_both_arms_receive_identical_prompts_results_and_budget(tmp_path, monkeypatch, capsys):
    film = "测试片（2001）"
    final = {"candidates": [{
        "term": "片中称呼", "hint": "人物的外号", "category": "film_derived", "scope": "this_film",
        "film_link": "人物的称呼", "usage_claim": "观众在片外沿用这个称呼", "confidence": "weak",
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
    draft = {"candidates": [{**final["candidates"][0], "evidence": [{"url": "https://example.com/a"}]}]}
    actions = iter([QUERY, draft])
    prompts_seen = []

    def respond(**kwargs):
        prompts_seen.append(kwargs["messages"].copy())
        assert kwargs["model"] == search.MODEL
        assert kwargs["response_format"] == {"type": "json_object"}
        choice = SimpleNamespace(delta=SimpleNamespace(content=json.dumps(next(actions))))
        return nullcontext([SimpleNamespace(model="test-gateway-model", choices=[choice])])

    completions.create.side_effect = respond
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda **_: nullcontext(client))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    options = ["--film", film, "--budget", "1"]
    manual, auto = (str(tmp_path / arm) for arm in ("codex", "deepseek"))
    main([manual, "--start", *options])
    initial = json.loads(capsys.readouterr().out)
    main([manual, *query_args(QUERY)])
    reply = json.loads(capsys.readouterr().out)
    assert "搜索额度：1 次" in initial[1]["content"] and film in initial[1]["content"]
    assert reply["remaining_searches"] == 0
    assert reply["searches_by_category"] == {"film_derived": 1, "generic": 0}
    with pytest.raises(SystemExit):
        main([manual, *query_args({**QUERY, "query": "再查一次"})])
    submission = tmp_path / "submission.json"
    submission.write_text(json.dumps(draft), encoding="utf-8")
    main([manual, "--final", str(submission)])
    (tmp_path / "codex" / "candidates.json").unlink()
    main([manual, "--final", str(submission)])
    main([auto, "--run", *options])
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
    assert tool.execute.call_args.args[0] == {
        "query": QUERY["query"], "mode": "web", "summary": True, "max_results": 8,
        "include": "bilibili.com|douban.com",
    }


def test_qianfan_cli_preserves_provider_and_applies_source_filter(tmp_path, monkeypatch, capsys):
    tool = Mock()
    tool.name = "baidu_search"
    tool.execute.return_value = ToolResult(tool=tool.name, ok=True)
    monkeypatch.setattr(search, "build_baidu_search_tool", lambda _: tool)
    folder = str(tmp_path)
    main([folder, "--start", "--film", "测试片", "--provider", "qianfan"])
    capsys.readouterr()
    for source, sites in (
        ("community", ["bilibili.com", "douban.com"]), ("weibo", ["weibo.com"]), ("all", None),
    ):
        main([folder, *query_args({**QUERY, "source": source})])
        assert json.loads(capsys.readouterr().out)["tool"] == "baidu_search"
        assert tool.execute.call_args.args[0] == {
            "query": QUERY["query"], "max_results": 8, **({"sites": sites} if sites else {}),
        }
    trace = json.loads((tmp_path / "trace.json").read_text(encoding="utf-8"))
    assert trace["provider"] == "qianfan"
    with pytest.raises(SystemExit):
        main([folder, "--start", "--provider", "bocha"])
    assert "provider" in capsys.readouterr().err


def test_production_search_waits_for_all_queries_before_submission(monkeypatch):
    tool = Mock()
    tool.name = "baidu_search"
    tool.execute.return_value = ToolResult(tool=tool.name, ok=True)
    monkeypatch.setattr(search, "build_baidu_search_tool", lambda _: tool)
    production = search.SearchSession(None, "deepseek", "测试片", 2, "qianfan", require_full_budget=True)
    manual = search.SearchSession(None, "codex", "测试片", 2, "qianfan")
    submit = search.SubmitAction(candidates=[])

    assert manual.advance(submit) == {"candidates": []}
    assert manual.trace["stop_reason"] == "model_stopped"
    assert "须用完搜索额度" in production.messages[1]["content"]

    actions = [submit.model_dump(), QUERY, {**QUERY, "query": "另一个名场面"}, submit.model_dump()]
    completion = Mock(side_effect=[json.dumps(action) for action in actions])
    monkeypatch.setattr(search, "complete_json", completion)
    assert search.run_search(object(), production) == {"candidates": []}
    assert tool.execute.call_count == 2
    assert production.trace["remaining_searches"] == 0
    assert production.trace["stop_reason"] == "budget_reached"


def test_interrupted_search_stays_charged_on_resume(tmp_path, monkeypatch, capsys):
    tool = Mock()
    tool.name = "bocha_search"
    tool.execute.side_effect = KeyboardInterrupt
    monkeypatch.setattr(search, "build_bocha_search_tool", lambda _: tool)
    folder = str(tmp_path / "codex")
    main([folder, "--start", "--film", "原影片"])
    assert "搜索额度：10 次" in json.loads(capsys.readouterr().out)[1]["content"]
    trace_path = tmp_path / "codex" / "trace.json"
    legacy_trace = json.loads(trace_path.read_text(encoding="utf-8"))
    del legacy_trace["provider"]
    trace_path.write_text(json.dumps(legacy_trace), encoding="utf-8")
    with pytest.raises(KeyboardInterrupt):
        main([folder, *query_args(QUERY)])
    with pytest.raises(SystemExit):
        main([folder, "--start", "--film", "另一部片"])
    with pytest.raises(SystemExit):
        main([folder, "--start", "--budget", "20"])
    with pytest.raises(SystemExit):
        main([folder, "--run"])
    main([folder, "--start"])
    last = json.loads(capsys.readouterr().out)[-1]
    reply = json.loads(last["content"])
    assert reply["remaining_searches"] == 9
    assert reply["searches_by_category"] == {"film_derived": 1, "generic": 0}
    assert not reply["ok"] and "中断" in reply["error"]
    tool.execute.assert_called_once()


def test_search_replies_drop_redundant_page_fields(tmp_path, monkeypatch, capsys):
    pages = [
        {"title": "影评", "url": "https://example.com/a", "content": "完整摘要，含片段原文",
         "snippet": "片段原文", "website": "", "date": ""},
        {"title": "论坛", "url": "https://example.com/b", "content": "论坛摘要",
         "snippet": "摘要外的片段", "website": "某论坛", "date": "2024-01-01"},
    ]
    tool = Mock()
    tool.name = "bocha_search"
    tool.execute.return_value = ToolResult(tool=tool.name, ok=True, items=pages)
    monkeypatch.setattr(search, "build_bocha_search_tool", lambda _: tool)
    folder = str(tmp_path / "codex")
    main([folder, "--start", "--film", "测试片", "--budget", "2"])
    capsys.readouterr()
    main([folder, *query_args(QUERY)])
    first = json.loads(capsys.readouterr().out)["items"]
    main([folder, *query_args({**QUERY, "category": "generic", "source": "all", "query": "第二次"})])
    second = json.loads(capsys.readouterr().out)
    assert "include" not in tool.execute.call_args.args[0]
    assert first == [
        {"title": "影评", "url": "https://example.com/a", "summary": "完整摘要，含片段原文"},
        {"title": "论坛", "url": "https://example.com/b", "summary": "论坛摘要",
         "snippet": "摘要外的片段", "website": "某论坛", "date": "2024-01-01"},
    ]
    assert second["items"] == [{"title": page["title"], "url": page["url"], "repeat": True} for page in pages]
    assert second["searches_by_category"] == {"film_derived": 1, "generic": 1}


def test_prompt_examples_follow_schema_and_system_prompt_is_film_independent():
    system = search.initial_messages("甲片", 3)[0]["content"]
    assert system == search.initial_messages("乙片", 8)[0]["content"]
    examples = [line for line in system.splitlines() if line.startswith("{")]
    actions = [search.ACTION.validate_json(line) for line in examples]
    assert [type(action) for action in actions] == [search.Query, search.SubmitAction]
    bracketed = json.loads(examples[1])
    bracketed["candidates"][0]["term"] = "让子弹飞一会儿（先别急）"
    with pytest.raises(pydantic.ValidationError, match="hint"):
        search.SubmitAction.model_validate(bracketed)


@pytest.mark.parametrize(("url", "content", "snippet", "error"), [
    ("https://example.com/a", "正文中的上下文", "观众的原话", None),
    ("https://example.com/a", "长摘要" * 500 + "末尾的用法", "长片段" * 250 + "末尾的语境", None),
    ("https://example.com/fabricated", "原文", "", "未见网址"),
    ("https://example.com/a", " ", "", "缺少网页摘要或片段"),
])
def test_submission_uses_material_from_tool_record(tmp_path, monkeypatch, url, content, snippet, error):
    tool = Mock()
    tool.name = "bocha_search"
    tool.execute.return_value = ToolResult(tool=tool.name, ok=True, items=[{
        "title": "访谈", "url": "https://example.com/a", "content": content,
        "snippet": snippet, "website": "", "date": "",
    }])
    monkeypatch.setattr(search, "build_bocha_search_tool", lambda _: tool)
    session = search.SearchSession(tmp_path, "codex", "测试片", 2)
    session.advance(search.Query.model_validate(QUERY))
    draft = search.SubmitAction.model_validate({
        "candidates": [{
            "term": "片中称呼", "hint": "人物的外号", "category": "film_derived", "scope": "this_film",
            "film_link": "人物的称呼", "usage_claim": "观众在其他情境引用这个说法", "confidence": "corroborated",
            "evidence": [{"url": url, "title": "模型概括的标题", "quotation": "模型转述"}],
        }],
    })
    if error:
        with pytest.raises(ValueError, match=error):
            session.advance(draft)
        return
    candidate, = session.advance(draft)["candidates"]
    assert candidate["usage_claim"] == "观众在其他情境引用这个说法"
    assert candidate["evidence"] == [{
        "url": "https://example.com/a", "title": "访谈", "quotation": f"{content}\n{snippet}",
    }]
    assert json.loads(session.messages[-1]["content"])["candidates"][0]["evidence"] == [{"url": url}]


def test_invalid_evidence_does_not_discard_other_valid_candidates(tmp_path, monkeypatch):
    url = "https://example.com/a"
    invalid = "https://example.com/missing"
    tool = Mock()
    tool.name = "baidu_search"
    tool.execute.return_value = ToolResult(tool="baidu_search", ok=True, items=[{
        "title": "访谈", "url": url, "content": "观众的用法", "snippet": "", "website": "", "date": "",
    }])
    monkeypatch.setattr(search, "build_baidu_search_tool", lambda _: tool)
    session = search.SearchSession(tmp_path, "codex", "测试片", 1, "qianfan")
    session.advance(search.Query.model_validate(QUERY))
    supported = {"term": "有证据", "hint": "人物的外号", "category": "film_derived", "scope": "this_film",
                 "film_link": "片中人物", "usage_claim": "观众提到此人时用这个外号", "confidence": "corroborated",
                 "evidence": [{"url": invalid}, {"url": url}]}
    unsupported = {**supported, "term": "无证据", "evidence": [{"url": invalid}]}
    action = search.SubmitAction.model_validate({"candidates": [unsupported, supported]})

    result = session.advance(action)
    candidate, = result["candidates"]
    assert candidate["term"] == "有证据"
    assert candidate["evidence"] == [{"url": url, "title": "访谈", "quotation": "观众的用法"}]
    assert session.trace["rejected_evidence"] == [
        {"term": term, "url": invalid, "reason": "未见网址"} for term in ("无证据", "有证据")
    ]
    resumed = search.SearchSession(tmp_path, "codex", None, None)
    assert resumed.candidates() == result


def test_reexports_completed_v3_results(tmp_path):
    saved = {"candidates": [{
        "term": "旧热梗", "hint": "常用称呼", "category": "film_derived", "scope": "this_film",
        "film_link": "原片桥段", "usage_claim": "影迷在片外使用", "confidence": "corroborated",
        "evidence": [{"url": "https://example.com/a", "title": "旧标题", "quotation": "旧摘录"}],
    }]}
    trace_path = tmp_path / "trace.json"
    trace_path.write_text(json.dumps({
        "protocol": 3, "arm": "codex", "stop_reason": "model_stopped",
        "messages": [search.message("assistant", saved)],
    }), encoding="utf-8")
    session = search.SearchSession(tmp_path, "codex", None, None)
    assert session.candidates() == saved
    assert session.advance(search.SubmitAction.model_validate(saved)) == saved
