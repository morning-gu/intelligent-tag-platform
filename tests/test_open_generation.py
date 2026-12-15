import json
import re

import pytest

from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.services.generation.base import (
    GenerationPolicy,
    GenerationSpec,
    OpenGenerationBatch,
)
from tagplatform.services.generation.open.render import target_directories
from tagplatform.services.generation.open.stage1 import run_stage1
from tagplatform.services.generation.open.stage2 import run_stage2
from tagplatform.services.generation.open.types import FilmReference
from tagplatform.services.tags.library import DIR_DYNAMIC, Directory, TagDef, TagLibrary


class Client:
    def complete(self, messages, run_id):
        system, text = [m["content"] for m in messages]
        assert "secret" not in str(messages)
        paths = re.findall(r"^- (目录[甲乙])$", text, re.M)
        ids = re.findall(r"^- 场景：(\w+)", text, re.M)
        if system.startswith("## 一阶段"):
            rows = [dict(tag=d + "场", dir=d, scenes=[sid]) for d in paths for sid in ids]
        else:
            for d in ["目录甲", "目录乙"]:
                assert (d + "场" in text) == (d in paths)
                assert (d + "参考" in text) == (d in paths)
            assert "片名" in text and "梗概文本" in text
            rows = [dict(tag=d + "片", dir=d, scenes=ids) for d in paths]
        rows.append(dict(tag="错误目录", dir="非法", scenes=ids))
        return LLMResponse(json.dumps({"tags": rows}), {}, {}, True)


@pytest.mark.parametrize("scenes,dirs", [(1, 1), (1, 2), (2, 1), (2, 2)])
def test_batches(scenes, dirs, content_fixture):
    film = content_fixture
    film.content.scenes.append(film.content.scenes[0].model_copy(update={"scene_id": "other"}))
    catalog = [
        Directory("secret" + i, "目录" + i, DIR_DYNAMIC, "scene" if i == "丙" else "content")
        for i in "甲乙丙"
    ]
    library = TagLibrary(catalog, [TagDef(d.dir_name, d.dir_id, "词") for d in catalog])
    targets = target_directories(library, [])
    assert len(targets) == 2
    ref = FilmReference(
        "secret", "片名", "梗概文本", 0.9, {d.dir_id: (d.dir_name + "参考",) for d in targets}
    )
    spec = GenerationSpec(
        "task", "asset", film, GenerationPolicy(), "", "run", film_references=(ref,)
    )
    args = (spec, Client(), targets, OpenGenerationBatch(scenes, dirs), {"script"}, {})
    audit = {}
    first = run_stage1(*args, audit)
    assert len(audit["invalid_routes"]) == 4 // scenes // dirs
    assert len(first) == 2 and all(len(c.scenes) == 2 and c.level == "scene" for c in first)
    second = run_stage2(*args, first, {})
    assert len(second) == 2 and all(c.level == "content" for c in second)
    assert len({c.candidate_id for c in first + second}) == 4
    assert first == run_stage1(*args, {})


def test_bad_shape_retries_only_current_batch(content_fixture):
    from unittest.mock import Mock
    from tagplatform.capabilities.prompts.open_generation import GENERATION_RETRY_HINT
    from tagplatform.services.generation.open.types import DirectoryItem

    replies = iter(['{"tags":[]}', "{}", '根据场景[1]输出：{"tags":[{"tag":"片名","dir":"乙","scenes":["s"]}]}'])
    calls = []

    class Gateway:
        def complete(self, messages, run_id):
            calls.append(messages[-1]["content"])
            return LLMResponse(next(replies), {}, {}, True)

    content_fixture.content.scenes[0].scene_id = "s"
    spec = GenerationSpec("t", "a", content_fixture, GenerationPolicy(), "", "r")
    spec.prompt_samples = Mock()
    dirs = [DirectoryItem(x, x, x, "") for x in "甲乙"]
    audit = {}
    first = run_stage1(spec, Gateway(), dirs, OpenGenerationBatch(1, 1), {"script"}, {}, audit)
    assert len(calls) == 3 and len(audit["requests"]) == 2
    assert calls[2].startswith(calls[1]) and GENERATION_RETRY_HINT in calls[2]
    assert audit["requests"][1]["retry"]["original"] == "{}"
    assert first[0].candidate_id == "stage1-2-0"
    assert [c.args[3] for c in spec.prompt_samples.capture.call_args_list] == ["r:stage1:1:0", "r:stage1:2:1"]


def test_62_requests_fill_eight_slots_and_advance_ready_directory(content_fixture):
    from threading import Barrier, Event, Lock

    from tagplatform.capabilities.llm.scheduling import run_sync
    from tagplatform.services.generation.open.pipeline import _sources
    from tagplatform.services.generation.open.types import DirectoryItem, PipelineAudit
    from tagplatform.services.generation.open.web_search.runner import WebSearch
    from tagplatform.settings import Settings

    film = content_fixture
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}"}) for i in range(31)
    ]
    spec = GenerationSpec("t", "a", film, GenerationPolicy(), "", "r")
    dirs = [DirectoryItem(x, x, x, "") for x in ("目录甲", "目录乙")]
    settings = Settings(use_mock_llm=True)
    barrier, ready, lock = Barrier(8), Event(), Lock()
    active = peak = 0

    class Gateway:
        def complete(self, messages, run_id):
            nonlocal active, peak
            _, stage, number, _ = run_id.split(":")
            with lock:
                active += 1
                peak = max(active, peak)
            if stage == "stage1":
                if int(number) <= 8:
                    barrier.wait(timeout=5)
                if number == "62":
                    assert ready.wait(5)
            elif number == "1":
                assert "s30" in messages[1]["content"]
                ready.set()
            with lock:
                active -= 1
            return LLMResponse('{"tags":[]}', {}, {}, True)

    client = Gateway()
    args = (spec, client, dirs, OpenGenerationBatch(1, 1), {"script"}, {})
    audit = PipelineAudit("a", "t", "", "", scenes=31)
    web = WebSearch(spec, settings, client, dirs)
    run_sync(_sources(args, settings, None, audit, web), 8)
    assert peak == 8 and ready.is_set()
    assert len(audit.stage1["requests"]) == 62
    assert len(audit.stage2["requests"]) == 2


def test_parallel_generation_keeps_serial_order_and_encodes_each_frame_once(
    content_fixture, tmp_path, monkeypatch
):
    from threading import Event
    from tagplatform.capabilities.embed.embedding import MockEmbedder
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.services.generation.open import keyframes, run_open_generation
    from tagplatform.settings import Settings

    film = content_fixture
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"scene_{i:03}"}) for i in (1, 2, 3)
    ]
    catalog = [Directory(x, x, DIR_DYNAMIC) for x in ("甲", "乙")]
    library = TagLibrary(catalog, [TagDef(x.dir_id, x.dir_id, "词") for x in catalog])
    settings = Settings(use_mock_llm=True, open_library_enabled=False,
                        mtg_modalities="script,video", mtg_scene_batch_size=1, mtg_directory_batch_size=1)
    encoded = []
    monkeypatch.setattr(keyframes, "read_scene_frames", lambda _: {"scene_001": [tmp_path / "a"]})

    def encode(path):
        encoded.append(path)
        return "data:image/png;base64,eA=="

    monkeypatch.setattr(keyframes, "encode_image", encode)

    def generate(concurrency):
        last = Event()

        class Model(MockLLMClient):
            def complete(self, messages, run_id):
                if concurrency > 1 and run_id.endswith(":stage1:1:0"):
                    assert last.wait(5)
                if run_id.endswith(":stage1:6:0"):
                    last.set()
                return super().complete(messages, run_id)

        spec = GenerationSpec("t", "a", film, GenerationPolicy(), "", "r", library=library)
        run_open_generation(spec, Model(), MockEmbedder(), settings=settings,
                            report_dir=tmp_path, concurrency=concurrency)
        audit = json.loads((tmp_path / "a.json").read_text(encoding="utf8"))
        assert audit["candidates"] and audit["accepted"]
        return [audit[k] for k in ("candidates", "accepted", "dropped", "usage")]

    assert generate(1) == generate(4)
    assert len(encoded) == 2


def test_stage2_failure_does_not_mask_generation_request_error(content_fixture):
    from threading import Event
    from tagplatform.capabilities.llm.scheduling import run_sync
    from tagplatform.services.generation.open.calls import GenerationRequestError
    from tagplatform.services.generation.open.pipeline import _sources
    from tagplatform.services.generation.open.types import DirectoryItem, PipelineAudit
    from tagplatform.services.generation.open.web_search.runner import WebSearch
    from tagplatform.settings import Settings

    started = Event()

    class Gateway:
        def complete(self, messages, run_id):
            if ":stage2:" in run_id:
                started.set()
                raise ValueError("二阶段错误")
            if ":stage1:2:" in run_id:
                assert started.wait(5)
                return LLMResponse("", {}, {"status_code": 401}, False)
            return LLMResponse('{"tags":[]}', {}, {}, True)

    film = content_fixture
    film.content.scenes.append(film.content.scenes[0].model_copy(update={"scene_id": "s2"}))
    spec = GenerationSpec("t", "a", film, GenerationPolicy(), "", "r")
    dirs = [DirectoryItem(x, x, x, "") for x in ("甲", "乙")]
    settings = Settings(use_mock_llm=True)
    args = (spec, Gateway(), dirs, OpenGenerationBatch(2, 1), {"script"}, {})
    audit = PipelineAudit("a", "t", "", "", scenes=2)
    with pytest.raises(GenerationRequestError, match="401"):
        run_sync(_sources(args, settings, None, audit, WebSearch(spec, settings, args[1], dirs)))
    assert audit.stage2["elapsed_s"] >= 0
