import json
from types import SimpleNamespace

from scripts.eval_open_direct import evaluate
from tagplatform.capabilities.llm.client import OpenAIClient
from tagplatform.capabilities.llm.mock import MockLLMClient
from tagplatform.capabilities.llm.scheduling import run_sync, scheduled
from tagplatform.services.generation.open.types import DirectoryItem


def test_direct_once_keeps_all_tags_and_isolates_invalid_reply(content_fixture, tmp_path):
    calls = []
    tag = dict(name="动作", desc="以追逐和格斗为主要看点", dir_path="题材类型")
    raw = json.dumps({"tags": [tag, tag]})

    def transport(model, messages, *args):
        calls.append((scheduled(), messages[1]["content"]))
        text = raw if len(calls) == 1 else "invalid"
        return {"choices": [{"message": {"content": text}}]}

    reader = SimpleNamespace(load=lambda tt: content_fixture)
    generator = OpenAIClient("test", transport=transport, request_interval=0)
    dirs = [DirectoryItem("d", "题材类型", "内容/题材类型", "影片题材")]
    status = run_sync(
        evaluate(reader, ["a", "b"], ["script", "dialogue"], dirs, 1,
                 generator, MockLLMClient(), None, tmp_path),
        concurrency=1,
    )
    assert status == 1
    assert len(calls) == 2 and all(active and "内容/题材类型" in text for active, text in calls)
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["movies"]["b"]["error_stage"] == "parse"
    assert summary["tags"] == summary["evaluated"] == 2
    assert summary["repeated_names"] == 1
    assert summary["pass_rate"] == 1
    result = json.loads((tmp_path / "a.json").read_text(encoding="utf-8"))
    assert result["raw"] == raw
    assert all(row["review"]["evaluated"] for row in result["tags"])
