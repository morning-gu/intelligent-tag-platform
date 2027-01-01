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
    def complete(self, messages, run_id, json_mode=True):
        system, text = [m["content"] for m in messages]
        assert "secret" not in str(messages)
        paths = re.findall(r"^- (目录[甲乙])$", text, re.M)
        ids = re.findall(r"^- scene_id：(\S+)$", text, re.M)
        if system.startswith("## 一阶段"):
            rows = [dict(tag=d + "场", dir=d, scenes=[sid]) for d in paths for sid in ids]
        else:
            for d in ["目录甲", "目录乙"]:
                assert (d + "场" in text) == (d in paths)
                assert (d + "参考" in text) == (d in paths)
            assert "片名" in text and "梗概文本" in text
            rows = [dict(tag=d + "片", dir=d, reason=f"见{'、'.join(ids)}") for d in paths]
        rows.append(dict(tag="错误目录", dir="非法", scenes=ids))
        return LLMResponse(json.dumps({"tags": rows}), {}, {}, True)


@pytest.mark.parametrize("scenes,dirs", [(1, 1), (1, 2), (2, 1), (2, 2)])
def test_batches(scenes, dirs, content_fixture):
    film = content_fixture
    film.content.scenes.append(film.content.scenes[0].model_copy(update={"scene_id": "other"}))
    catalog = [
        Directory("secret" + i, "目录" + i, DIR_DYNAMIC, "character" if i == "丙" else "content")
        for i in "甲乙丙"
    ]
    library = TagLibrary(catalog, [TagDef(d.dir_name, d.dir_id, "词") for d in catalog])
    all_targets = target_directories(library, [])
    assert len(all_targets) == 3
    assert [d.dir_id for d in target_directories(library, [], ["character"])] == ["secret丙"]
    assert [d.dir_id for d in target_directories(library, ["secret甲", "secret丙"], ["content"])] == ["secret甲"]
    targets = [d for d in all_targets if d.scope == "content"]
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
    # 夹具双场景 + 测试再克隆 1 场景:无效路由行 = 每请求追加一条,
    # 请求数 = ceil(场景数/每批场景) × ceil(内容目录数/每批目录)
    expected_requests = (
        -(-len(film.content.scenes) // scenes) * -(-2 // dirs))
    assert len(audit["invalid_routes"]) == expected_requests
    assert len(first) == 2 and all(
        len(c.scenes) == len(film.content.scenes)
        and c.level == "content" and c.target.scope == "content" for c in first
    )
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
        def complete(self, messages, run_id, json_mode=True):
            calls.append(messages[-1]["content"])
            return LLMResponse(next(replies), {}, {}, True)

    # 本测试按单场景校准(批次数/应答序列逐一批次钉死)——裁掉夹具第二场景
    content_fixture.content.scenes = [content_fixture.content.scenes[0]]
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


def _single_scene_spec(content_fixture):
    from tagplatform.services.generation.open.types import DirectoryItem

    content_fixture.content.scenes = [content_fixture.content.scenes[0]]
    content_fixture.content.scenes[0].scene_id = "s"
    spec = GenerationSpec("t", "a", content_fixture, GenerationPolicy(), "", "r")
    return spec, [DirectoryItem("甲", "甲", "甲", "")]


def test_empty_object_recovered_on_second_retry(content_fixture):
    from tagplatform.capabilities.prompts.open_generation import GENERATION_RETRY_HINT

    replies = iter(["{}", "{}", '{"tags":[{"tag":"片名","dir":"甲","scenes":["s"]}]}'])
    calls = []

    class Gateway:
        def complete(self, messages, run_id, json_mode=True):
            calls.append(messages[-1]["content"])
            return LLMResponse(next(replies), {}, {}, True)

    spec, dirs = _single_scene_spec(content_fixture)
    audit = {}
    first = run_stage1(spec, Gateway(), dirs, OpenGenerationBatch(1, 1), {"script"}, {}, audit)
    assert [c.tag for c in first] == ["片名"]
    assert len(calls) == 3
    assert GENERATION_RETRY_HINT in calls[1] and calls[2] == calls[1]
    assert audit["requests"][0]["retry"]["original"] == "{}"


def test_empty_object_three_times_raises(content_fixture):
    from tagplatform.services.generation.open.calls import GenerationRequestError

    replies = iter(["{}", "{}", "{}"])
    calls = []

    class Gateway:
        def complete(self, messages, run_id, json_mode=True):
            calls.append(messages[-1]["content"])
            return LLMResponse(next(replies), {}, {}, True)

    spec, dirs = _single_scene_spec(content_fixture)
    with pytest.raises(GenerationRequestError, match="tags 列表"):
        run_stage1(spec, Gateway(), dirs, OpenGenerationBatch(1, 1), {"script"}, {}, {})
    assert len(calls) == 3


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
        def complete(self, messages, run_id, json_mode=True):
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
    monkeypatch.setattr(keyframes, "read_scene_frames", lambda _, **kwargs: {"scene_001": [tmp_path / "a"]})

    def encode(path):
        encoded.append(path)
        return "data:image/png;base64,eA=="

    monkeypatch.setattr(keyframes, "encode_image", encode)

    def generate(concurrency):
        last = Event()

        class Model(MockLLMClient):
            def complete(self, messages, run_id, json_mode=True):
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
        def complete(self, messages, run_id, json_mode=True):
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


def test_target_directories_allows_content_scene_and_character_dynamic_leaf_only():
    from tagplatform.services.tags.library import DIR_STATIC

    dirs = [
        Directory("p_scene", "场景父", DIR_DYNAMIC, "scene"),
        Directory("p_char", "角色父", DIR_DYNAMIC, "character"),
        Directory("d_content", "全片目录", DIR_DYNAMIC, "content"),
        Directory("d_scene", "场景目录", DIR_DYNAMIC, "scene"),
        Directory("d_scene_child", "继承场景", DIR_DYNAMIC, "", parent_id="p_scene"),
        Directory("d_char", "角色目录", DIR_DYNAMIC, "character"),
        Directory("d_char_child", "继承角色", DIR_DYNAMIC, "", parent_id="p_char"),
        Directory("d_static_scene", "静态场景", DIR_STATIC, "scene"),
        Directory("d_static_char", "静态角色", DIR_STATIC, "character"),
        Directory("d_empty_scene", "无定义场景", DIR_DYNAMIC, "scene"),
        Directory("d_empty_char", "无定义角色", DIR_DYNAMIC, "character"),
    ]
    tags = [
        TagDef("t1", "d_content", "词1"),
        TagDef("t2", "d_scene", "词2"),
        TagDef("t3", "d_scene_child", "词3"),
        TagDef("t4", "d_char", "词4"),
        TagDef("t4c", "d_char_child", "词4c"),
        TagDef("t5", "d_static_scene", "词5"),
        TagDef("t6", "d_static_char", "词6"),
    ]
    lib = TagLibrary(dirs, tags)

    all_targets = target_directories(lib, [])
    assert [(d.dir_id, d.dir_path, d.scope) for d in all_targets] == [
        ("d_content", "全片目录", "content"),
        ("d_scene_child", "场景父/继承场景", "scene"),
        ("d_scene", "场景目录", "scene"),
        ("d_char_child", "角色父/继承角色", "character"),
        ("d_char", "角色目录", "character"),
    ]
    assert [d.dir_id for d in target_directories(lib, ["d_content"])] == ["d_content"]
    assert [d.dir_id for d in target_directories(lib, ["d_scene"])] == ["d_scene"]
    assert [d.dir_id for d in target_directories(lib, ["p_scene"])] == ["d_scene_child"]
    assert [d.dir_id for d in target_directories(lib, ["p_char"])] == ["d_char_child"]


def test_mixed_and_pure_scene_split_and_content_stage_isolation(content_fixture, tmp_path):
    from tagplatform.capabilities.embed.embedding import MockEmbedder
    from tagplatform.services.generation.open import pipeline
    from tagplatform.services.generation.open.film_references import (
        FilmReferenceEntry,
        build_reference_pool,
    )
    from tagplatform.services.generation.open.web_search.runner import WebSearch
    from tagplatform.settings import Settings

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}"}) for i in (1, 2, 3)
    ]
    catalog = [
        Directory("d_c", "全片主题", DIR_DYNAMIC, "content"),
        Directory("d_s", "高能桥段", DIR_DYNAMIC, "scene"),
    ]
    lib = TagLibrary(catalog, [TagDef("tc", "d_c", "复仇"), TagDef("ts", "d_s", "反转")])
    pool = build_reference_pool(
        [FilmReferenceEntry("ref1", "参考片", film.content.summary, {"d_c": ("宿命",), "d_s": ("反转",)})],
        MockEmbedder(),
    )

    stage1_batches = []
    stage2_bodies = []

    class MixedClient:
        zero_network = True

        def complete(self, messages, run_id, json_mode=True):
            system, text = messages[0]["content"], messages[-1]["content"]
            paths = re.findall(r"^- (全片主题|高能桥段)$", text, re.M)
            ids = re.findall(r"^- scene_id：(\S+)$", text, re.M)
            if system.startswith("## 一阶段"):
                stage1_batches.append((tuple(paths), tuple(ids)))
                rows = []
                for d in paths:
                    for sid in ids:
                        if d == "高能桥段":
                            # 同一场内超 3 条应截断，跨场同名不合并
                            for idx in range(4):
                                rows.append(
                                    dict(tag=f"反转{idx}" if idx else "同名桥段", desc="释义", dir=d, scenes=[sid], reason="依据")
                                )
                        else:
                            rows.append(dict(tag="全片词", desc="释义", dir=d, scenes=[sid], reason="依据"))
                return LLMResponse(json.dumps({"tags": rows}), {}, {}, True)
            if system.startswith("## 二阶段"):
                stage2_bodies.append(text)
                rows = [dict(tag="二阶段词", desc="释义", dir=d, reason=f"跨场{'、'.join(ids[:2])}") for d in paths]
                return LLMResponse(json.dumps({"tags": rows}), {}, {}, True)
            if system.startswith("## 开放标签纯文本质量评分"):
                nums = re.findall(r"^- 候选编号：(\d+)$", text, re.M)
                reviews = [
                    dict(
                        id=int(bid),
                        semantics=dict(score=4, reason="匹配"),
                        presentation=dict(score=4, reason="有效"),
                        search=dict(score=4, reason="有效"),
                        recommendation=dict(score=4, reason="有效"),
                    )
                    for bid in nums
                ]
                return LLMResponse(json.dumps({"reviews": reviews}), {}, {}, True)
            if system.startswith("## 开放标签场景级评分"):
                entries = re.findall(
                    r"^- 候选编号：(\d+)\n  - 标签：(.+)\n  - 对应场景：(\S+)", text, re.M
                )
                reviews = [
                    dict(
                        id=int(bid),
                        relevance=dict(score=5, reason=sid),
                    )
                    for bid, _, sid in entries
                ]
                return LLMResponse(json.dumps({"reviews": reviews}), {}, {}, True)
            if system.startswith("## 开放标签评分"):
                tags = re.findall(r"^- 标签：(.+)$", text, re.M)
                reviews = [
                    dict(
                        tag=t,
                        relevance=dict(score=5, reason="s1 s2"),
                    )
                    for t in tags
                ]
                return LLMResponse(json.dumps({"reviews": reviews}), {}, {}, True)
            return LLMResponse('{"groups":[]}', {}, {}, True)

    cfg = Settings(
        use_mock_llm=True,
        open_library_enabled=False,
        mtg_modalities="script",
        mtg_scene_batch_size=3,
        mtg_directory_batch_size=2,
        open_film_references_min_similarity=0.0,
    )

    # 1) 混合目录输入：一阶段同批生成，全片级合并+聚类+二阶段+参考片，场景级保留原场景 ID 不进二阶段/聚类
    spec_mixed = GenerationSpec(
        "t",
        "mixed",
        film,
        GenerationPolicy(dir_ids=["d_c", "d_s"], film_references_enabled=True),
        "",
        "run-mixed",
        library=lib,
        reference_pool=pool,
    )
    pipeline.run_open_generation(
        spec_mixed, MixedClient(), MockEmbedder(), settings=cfg, report_dir=tmp_path
    )
    assert stage1_batches == [(("全片主题", "高能桥段"), ("s1", "s2", "s3"))]
    assert len(stage2_bodies) == 1
    assert "全片主题" in stage2_bodies[0] and "高能桥段" not in stage2_bodies[0]
    assert "同名桥段" not in stage2_bodies[0] and "全片词" in stage2_bodies[0]
    audit_mixed = json.loads((tmp_path / "mixed.json").read_text(encoding="utf8"))
    scene_cands = [c for c in audit_mixed["candidates"] if c["dir_id"] == "d_s"]
    content_s1 = [
        c for c in audit_mixed["candidates"] if c["source"] == "stage1" and c["dir_id"] == "d_c"
    ]
    assert len(content_s1) == 1 and content_s1[0]["scenes"] == ["s1", "s2", "s3"]
    # 每场最多 3 条 × 3 场 = 9 条场景候选，同名跨场不合并
    assert len(scene_cands) == 9
    assert [c["scenes"] for c in scene_cands if c["tag"] == "同名桥段"] == [["s1"], ["s2"], ["s3"]]
    # 聚类仅包含全片级一阶段 3 条样本（s1/s2/s3 的全片词），不含场景级候选
    assert audit_mixed["clustering"]["input"] == 3
    assert audit_mixed["clustering"]["candidate_count"] == 1

    # 2) 纯场景级目录输入：不触发二阶段、参考片、聚类，通用热梗目录绑定置为 no_directories
    stage1_batches.clear()
    stage2_bodies.clear()
    spec_scene = GenerationSpec(
        "t",
        "scene_only",
        film,
        GenerationPolicy(dir_ids=["d_s"], film_references_enabled=True),
        "",
        "run-scene",
        library=lib,
        reference_pool=pool,
    )
    pipeline.run_open_generation(
        spec_scene, MixedClient(), MockEmbedder(), settings=cfg, report_dir=tmp_path
    )
    assert stage1_batches == [(("高能桥段",), ("s1", "s2", "s3"))]
    assert stage2_bodies == []
    audit_scene = json.loads((tmp_path / "scene_only.json").read_text(encoding="utf8"))
    assert audit_scene["skipped_reason"] is None
    assert audit_scene["stage2"]["items"] == 0
    assert audit_scene["stage2"]["film_references"] == []
    assert audit_scene["clustering"] == {}

    # 通用热梗仅绑定全片级目录，纯场景级输入下 generic 置为 no_directories，derived 仍保持 running
    real_cfg = Settings(use_mock_llm=False, bocha_search_api_key="test-key")
    web_spec = GenerationSpec(
        "t",
        "scene_web",
        film,
        GenerationPolicy(dir_ids=["d_s"], web_memes_enabled=True, web_memes_provider="bocha"),
        "",
        "run-web",
        library=lib,
    )
    web = WebSearch(web_spec, real_cfg, object(), [])
    assert web.audit["generic"]["status"] == "no_directories"
    assert web.audit["derived"]["status"] == "running"


def test_open_batch_ignores_characters_key():
    """合批旋钮仅剩 scenes/directories：characters 键静默忽略（向后兼容旧请求）。"""
    from tagplatform.settings import Settings

    batch = OpenGenerationBatch.from_value({"scenes": 2, "characters": 4}, Settings())
    assert batch.scenes == 2
    assert batch.directories == 3
    assert not hasattr(batch, "characters")


def test_character_generation_batching_validation_and_mock(content_fixture):
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.schemas.content import Character
    from tagplatform.services.generation.open.character import run_character_generation
    from tagplatform.services.generation.open.types import DirectoryItem
    from tagplatform.services.tags.open_scoring import MIN_CHARACTER_EVIDENCE_SCENES

    film = content_fixture.model_copy(deep=True)
    film.asset.title = "渡口"
    film.content.characters = [
        Character(character_id="c_a", name="甲", description="船长"),
        Character(character_id="c_b", name="乙", description="新船员"),
        Character(character_id="c_c", name="丙", description="   "),  # 缺描述，出场最多也排除
    ]
    base = film.content.scenes[0]
    film.content.scenes = [
        base.model_copy(update={"scene_id": "S01", "description": "甲在S01出场", "character_ids": ["c_a", "c_c"]}),
        base.model_copy(update={"scene_id": "S02", "description": "乙在S02出场", "character_ids": ["c_b", "c_c"]}),
        base.model_copy(update={"scene_id": "S03", "description": "乙在S03出场", "character_ids": ["c_b", "c_c"]}),
        base.model_copy(update={"scene_id": "S04", "description": "仅丙出场", "character_ids": ["c_c"]}),
    ]
    dirs = [
        DirectoryItem("d1", "性格", "人物/性格", "稳定倾向", "character"),
        DirectoryItem("d2", "成长", "人物/成长", "变化轨迹", "character"),
        DirectoryItem("d3", "关系", "人物/关系", "人际互动", "character"),
    ]
    spec = GenerationSpec("t", "asset", film, GenerationPolicy(), "", "run-char")

    # 1) 单角色执行：甲仅有 1 个有效场景 S01 -> 发送前跳过该角色；乙有 S02/S03 -> 正常按目录分批
    calls_1 = []

    class RecordingMock(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            calls_1.append((run_id, messages[-1]["content"]))
            return super().complete(messages, run_id)

    audit_1 = {}
    cands_1 = run_character_generation(
        spec, RecordingMock(), dirs, OpenGenerationBatch(1, 2), {"script"}, {}, audit_1
    )
    assert audit_1["eligible_characters"] == 2
    assert audit_1["sent_character_ids"] == ["c_b"]
    assert len(audit_1["skipped_batches"]) == 1
    assert audit_1["skipped_batches"][0]["characters"][0]["character_id"] == "c_a"
    assert len(calls_1) == 2
    assert all("S01" not in body and "S04" not in body for _, body in calls_1)
    assert len(cands_1) == 3
    assert all(
        c.source == "character" and c.level == "character" and c.target.scope == "character" and c.target.id == "c_b"
        for c in cands_1
    )

    # 2) 单角色执行下的校验逻辑：非法角色名（布尔、数字编号、不在本批）与场景引用不足拒绝；
    #    同名合并与单目录限额仍生效——乙的材料只含 S02/S03，不含 S01/S04
    calls_2 = []

    class CustomCharClient:
        def complete(self, messages, run_id, json_mode=True):
            body = messages[-1]["content"]
            calls_2.append((run_id, body))
            assert "S01" not in body and "S04" not in body and "丙" not in body
            if run_id.endswith(":1:0"):
                rows = [
                    # 非命中角色名（不在本批）拒绝——单角色批内 name 之外皆批外
                    dict(character="甲", tag="批外拒", desc="释义", dir="人物/性格", reason="S02与S03"),
                    # 引用不足两场（重复或批外）-> 丢弃，且不占同名合并与限额
                    dict(character="乙", tag="重信守诺", desc="废", dir="人物/性格", reason="见S02、S02"),
                    # 后续合法同名词仍可入选并仅保留本批有效场景
                    dict(character="乙", tag="重信守诺", desc="兑现承诺", dir="人物/性格", reason="跨场S01、S04与S02和S03"),
                    # 同一角色同目录同名保留首条，超 5 条截断
                    dict(character="乙", tag="重信守诺", desc="重复", dir="人物/性格", reason="S02与S03重复"),
                    *[
                        dict(character="乙", tag=f"特质{i}", desc="释义", dir="人物/性格", reason="S02与S03")
                        for i in range(5)
                    ],
                ]
            else:
                rows = []
            return LLMResponse(json.dumps({"tags": rows}), {"prompt_tokens": 10, "completion_tokens": 5}, {}, True)

    audit_2 = {}
    cands_2 = run_character_generation(
        spec, CustomCharClient(), dirs, OpenGenerationBatch(1, 2), {"script"}, {}, audit_2
    )
    assert len(calls_2) == 2
    assert audit_2["sent_character_ids"] == ["c_b"]
    assert audit_2["skipped_batches"] == [
        dict(characters=[dict(character_id="c_a", name="甲")], scenes=["S01"],
             reason=f"本批有效场景不足 {MIN_CHARACTER_EVIDENCE_SCENES} 个")
    ]
    assert [len(r["characters"]) for r in audit_2["requests"]] == [1, 1]
    c_b_cands = [c for c in cands_2 if c.target.id == "c_b"]
    assert len(c_b_cands) == 5
    assert c_b_cands[0].tag == "重信守诺" and c_b_cands[0].scenes == ("S02", "S03")
    assert len(audit_2["merges"]) == 1
    assert len(audit_2["truncated"]) == 1
    assert len(audit_2["invalid_routes"]) == 2
    assert audit_2["usage"]["calls"] == 2

    # 3) 单角色执行下若模型省略 character 字段，程序可直接绑定到该请求的唯一角色
    class SingleCharOmitClient:
        def complete(self, messages, run_id, json_mode=True):
            rows = [
                dict(tag="沉稳担当", desc="关键时刻稳住局面", dir="人物/性格", scenes=["S02", "S03"], reason="S02和S03均有体现"),
                dict(character="甲", tag="错名仍拒", desc="释义", dir="人物/性格", scenes=["S02", "S03"], reason="S02和S03"),
            ]
            return LLMResponse(json.dumps({"tags": rows}), {"prompt_tokens": 5, "completion_tokens": 5}, {}, True)

    audit_3 = {}
    cands_3 = run_character_generation(
        spec, SingleCharOmitClient(), dirs[:1], OpenGenerationBatch(1, 1), {"script"}, {}, audit_3
    )
    assert len(cands_3) == 1
    assert cands_3[0].tag == "沉稳担当" and cands_3[0].target.id == "c_b"
    assert len(audit_3["invalid_routes"]) == 1


def test_character_generation_single_character_material(content_fixture):
    """角色材料恒单角色：材料文本 == character_material(content, 该角色, modalities)，
    含「目标角色：」单行、出场场景块、无其他角色情绪行；每请求 record 恰 1 个角色。"""
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.schemas.content import Character, CharacterEmotion
    from tagplatform.services.content.materials import character_material
    from tagplatform.services.generation.open.character import run_character_generation
    from tagplatform.services.generation.open.types import DirectoryItem

    film = content_fixture.model_copy(deep=True)
    film.asset.title = "渡口"
    film.content.characters = [
        Character(character_id="c_a", name="甲", description="船长", aliases=["老大"]),
        Character(character_id="c_b", name="乙", description="新船员"),
    ]
    base = film.content.scenes[0]
    film.content.scenes = [
        base.model_copy(update={
            "scene_id": "S01", "description": "甲乙同场", "character_ids": ["c_a", "c_b"],
            "character_emotions": [
                CharacterEmotion(character="甲", emotion="沉稳"),
                CharacterEmotion(character="乙", emotion="紧张"),
            ],
        }),
        base.model_copy(update={"scene_id": "S02", "description": "甲乙同场", "character_ids": ["c_a", "c_b"]}),
        base.model_copy(update={"scene_id": "S03", "description": "乙独自出场", "character_ids": ["c_b"]}),
    ]
    dirs = [DirectoryItem("d1", "性格", "人物/性格", "稳定倾向", "character")]
    spec = GenerationSpec("t", "asset", film, GenerationPolicy(), "", "run-mat")
    bodies = []

    class RecordingMock(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            bodies.append(messages[-1]["content"])
            return super().complete(messages, run_id)

    audit = {}
    cands = run_character_generation(
        spec, RecordingMock(), dirs, OpenGenerationBatch(1, 1), {"script"}, {}, audit
    )
    # 甲（S01/S02）与乙（S01/S02/S03）各一次请求，record 恰 1 个角色、scenes 为其出场场景
    assert [r["characters"] for r in audit["requests"]] == [
        [{"character_id": "c_a", "name": "甲"}],
        [{"character_id": "c_b", "name": "乙"}],
    ]
    assert [r["scenes"] for r in audit["requests"]] == [["S01", "S02"], ["S01", "S02", "S03"]]
    # mock 请求体首段材料与 character_material 逐字节一致（mock 锚与渲染层互锁）
    materials = [body.split("## 目标目录", 1)[0].rstrip("\n") for body in bodies]
    raw_by_name = {c.name: c for c in film.content.characters}
    assert materials[0] == character_material(film, raw_by_name["甲"], {"script"})
    assert materials[1] == character_material(film, raw_by_name["乙"], {"script"})
    mat_a, mat_b = materials
    # 目标角色单行（含别名段）恒输出；无人物列表
    assert "目标角色：\n- 甲：船长，别名：老大" in mat_a
    assert "目标角色：\n- 乙：新船员" in mat_b
    assert "人物列表：" not in mat_a and "人物列表：" not in mat_b
    # 出场块情绪仅目标角色（S01 源数据甲乙都有情绪行）
    assert "  人物情绪：\n  - 甲：沉稳" in mat_a and "  - 乙：紧张" not in mat_a
    assert "  人物情绪：\n  - 乙：紧张" in mat_b and "  - 甲：沉稳" not in mat_b
    # 出场场景块只含本人场景
    assert "- scene_id：S01" in mat_a and "- scene_id：S02" in mat_a and "S03" not in mat_a
    assert "- scene_id：S03" in mat_b
    # mock 按目标角色节解析姓名 → 每角色一条挂载
    assert [(c.target.id, c.tag) for c in cands] == [("c_a", "重信守诺"), ("c_b", "重信守诺")]


def test_character_skip_below_min_evidence(content_fixture):
    """有效场景数不足 MIN_CHARACTER_EVIDENCE_SCENES 的角色进 skipped_batches，不发请求。"""
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.schemas.content import Character
    from tagplatform.services.generation.open.character import run_character_generation
    from tagplatform.services.generation.open.types import DirectoryItem
    from tagplatform.services.tags.open_scoring import MIN_CHARACTER_EVIDENCE_SCENES

    film = content_fixture.model_copy(deep=True)
    film.content.characters = [Character(character_id="c_a", name="甲", description="船长")]
    base = film.content.scenes[0]
    film.content.scenes = [
        base.model_copy(update={"scene_id": "S01", "description": "甲在S01出场", "character_ids": ["c_a"]}),
    ]
    dirs = [DirectoryItem("d1", "性格", "人物/性格", "稳定倾向", "character")]
    spec = GenerationSpec("t", "asset", film, GenerationPolicy(), "", "run-skip")
    audit = {}
    cands = run_character_generation(
        spec, MockLLMClient(), dirs, OpenGenerationBatch(1, 1), {"script"}, {}, audit
    )
    assert cands == []
    assert audit["items"] == 0
    assert audit["skipped_batches"] == [
        dict(characters=[dict(character_id="c_a", name="甲")], scenes=["S01"],
             reason=f"本批有效场景不足 {MIN_CHARACTER_EVIDENCE_SCENES} 个")
    ]
    assert audit["sent_character_ids"] == []
    assert "requests" not in audit  # 未发出任何 LLM 请求
