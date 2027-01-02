import json
from pathlib import Path

import pytest

from tagplatform.capabilities.embed.embedding import MockEmbedder
from tagplatform.capabilities.llm.mock import MockLLMClient
from tagplatform.services.eval.open_service import (
    EvalValidationError,
    OpenEvalService,
)
from tagplatform.services.tags.library import DIR_DYNAMIC, Directory, TagDef, TagLibrary
from tagplatform.settings import Settings


def test_snapshot_and_rereview(tmp_path, content_fixture, monkeypatch):
    film = content_fixture
    film.content.scenes.append(film.content.scenes[0].model_copy(update={"scene_id": "scene_002"}))
    name = "tt0000001"
    path = tmp_path / "data" / name / "content.json"
    path.parent.mkdir(parents=True)
    path.write_text(film.model_dump_json(), encoding="utf8")
    library = TagLibrary(
        [Directory("dir", "主题", DIR_DYNAMIC)],
        [TagDef("tag", "dir", "多线叙事", description="叙事风格")],
    )
    class _ClusterEmbedder(MockEmbedder):
        def embed(self, texts, role="query"):
            vectors = {
                "情感张力": [1.0, 0.0],
                "人物冲突": [1.0, 0.01],
                "情绪对峙": [1.0, -0.01],
            }
            return [vectors.get(text, [0.0, 1.0]) for text in texts]

    settings = Settings(use_mock_llm=True, output_root=str(tmp_path), mtg_modalities="script")
    service = OpenEvalService(MockLLMClient(), _ClusterEmbedder(), settings)
    rid = service.start(dict(mode="all"), library=library, dataset_root=str(tmp_path), wait=True)
    root = Path(settings.open_eval_output_root)
    run = root / rid

    def load(p):
        return json.loads(p.read_text(encoding="utf8"))

    assert service.get(rid).status == "succeeded", service.get(rid)
    snap = load(run / "produced" / f"{name}.json")
    assert snap["hits"] and snap["new_words"]
    assert all(
        "level" not in r and r["target_type"] == "content" for r in snap["hits"] + snap["new_words"]
    )
    assert snap["new_words"][0]["judge_reference"]["level"] == "content"
    assert snap["new_words"][0]["cluster_size"] == 6
    path.unlink()

    def fail_copy(*args):
        raise OSError("copy failed")

    with monkeypatch.context() as patch:
        patch.setattr("shutil.copytree", fail_copy)
        with pytest.raises(OSError, match="copy failed"):
            service.rereview(rid)
        assert list(root.glob("run-*")) == [run]
        assert not service.active_run_ids()

    child = service.rereview(rid)
    for run_dir in [run, root / child["run_id"]]:
        report = load(run_dir / "report.json")
        assert report["summary"]["pass_rate"] == 1
        assert report["summary"]["metrics"]["relevance"]["distribution"] == [0, 0, 0, 0, 2]
        funnel = report["judge"]["funnel"]
        assert funnel["cluster_before_judge"] and funnel["final"] == 2
        assert funnel["stage1_cluster_keep_rate"] == 1 / 3
        assert funnel["cluster_keep_rate"] == 0.5
        assert funnel["judge_coverage"] == funnel["judge_pass_rate"] == 1
        md = (run_dir / "report.md").read_text(encoding="utf8")
        assert "1-5" in md and md.index("聚类后送评") < md.index("- 评分")


    # 异步重评在提交后即可查询，合法空数组只触发一次原批补评。
    import threading
    import time
    from tagplatform.capabilities.llm.client import LLMResponse

    entered = threading.Event()
    release = threading.Event()

    class Gate(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            if not entered.is_set():
                entered.set()
                assert release.wait(5)
                return LLMResponse('{"reviews":[]}', {}, {}, True)
            return super().complete(messages, run_id)

    service._review_client = Gate()
    replay = service.rereview(rid, wait=False)
    child_id = replay["run_id"]
    try:
        assert entered.wait(5)
        state = service.get(child_id)
        assert state.status == "running" and state.done == 0
        assert state.request_progress["inflight"] == 1
        assert load(root / child_id / "live.json")["movies"][0]["stage"] == "reviewing"
    finally:
        release.set()
    for _ in range(100):
        if service.get(child_id).status != "running":
            break
        time.sleep(0.05)
    assert service.get(child_id).status == "succeeded"
    trace = load(root / child_id / "review" / f"{name}.json")
    sem_batches = [r for r in trace["batches"] if r["step"] == "semantics"]
    r_batches = [r for r in trace["batches"] if r["step"] == "relevance"]
    assert [r["reason"] for r in sem_batches] == ["initial", "missing"]
    assert sem_batches[0]["targets"] == sem_batches[1]["targets"]
    assert [r["reason"] for r in trace["batches"] if r["step"] == "value"] == ["initial"]
    assert [r["reason"] for r in r_batches] == ["initial"]

    entered.clear()
    release.clear()
    cancelled = service.rereview(rid, wait=False)["run_id"]
    try:
        assert entered.wait(5)
        assert service.cancel(cancelled)
    finally:
        release.set()
    for _ in range(100):
        if service.get(cancelled).status != "running":
            break
        time.sleep(0.05)
    state = service.get(cancelled)
    assert state.status == "cancelled" and state.done == 0
    trace = load(root / cancelled / "review" / f"{name}.json")
    assert trace["error"] and trace["batches"][0]["signal"] == "cancelled"
    assert "待评审" in (root / cancelled / "report.md").read_text(encoding="utf8")
    assert next(r for r in service.history() if r["run_id"] == cancelled)["has_review_snapshot"]
    assert service.rereview(cancelled)["reviewed"] == 1


@pytest.mark.parametrize("cancel", [False, True])
def test_open_eval_publishes_live_candidates_before_judge_finishes(tmp_path, content_fixture, cancel):
    import threading

    from tagplatform.orchestration.generation_runs import _read_open_run_audit

    film = content_fixture.model_copy(deep=True)
    film.content.scenes.append(film.content.scenes[0].model_copy(update={"scene_id": "scene_002"}))
    name = "tt0000001"
    path = tmp_path / "data" / name / "content.json"
    path.parent.mkdir(parents=True)
    path.write_text(film.model_dump_json(), encoding="utf8")
    library = TagLibrary(
        [Directory("dir", "主题", DIR_DYNAMIC)],
        [TagDef("tag", "dir", "多线叙事", description="叙事风格")],
    )
    settings = Settings(use_mock_llm=True, output_root=str(tmp_path), mtg_modalities="script")

    entered_judge = threading.Event()
    release_judge = threading.Event()

    class GatedLLM(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            if ":judge" in run_id:
                entered_judge.set()
                assert release_judge.wait(timeout=10), "judge gate timed out"
            return super().complete(messages, run_id)

    service = OpenEvalService(GatedLLM(), MockEmbedder(), settings)
    rid = service.start(dict(mode="all"), library=library, dataset_root=str(tmp_path), wait=False)
    run_dir = Path(settings.open_eval_output_root) / rid
    try:
        assert entered_judge.wait(timeout=10), "generation did not reach judge"
        live = json.loads((run_dir / "live.json").read_text(encoding="utf8"))
        assert live["status"] == "running"
        assert len(live["movies"]) == 1
        assert live["movies"][0]["stage"] == "judging"
        assert live["sample_accounting"]["ok"] == 0
        funnel = live["judge"]["funnel"]
        assert funnel["merged"] == 4 and funnel["cluster_kept"] == 1
        assert funnel["verdicts"] == funnel["semantic_dedup_kept"] == 0
        # 生产生成运行中也可直接读到阶段检查点审计
        running_audits = _read_open_run_audit(run_dir, {"mode": "open", "status": "running"})
        assert running_audits is not None and running_audits[name]["stage"] == "judging"
        if cancel:
            assert service.cancel(rid)
    finally:
        release_judge.set()

    for _ in range(100):
        state = service.get(rid)
        if state and state.status != "running":
            break
        threading.Event().wait(0.05)
    final_report = json.loads((run_dir / "report.json").read_text(encoding="utf8"))
    if cancel:
        assert final_report["status"] == "cancelled"
        assert final_report["judge"]["funnel"] is None
        assert final_report["sample_accounting"]["ok"] == 0
        assert not service.history()[0]["has_review_snapshot"]
        return
    assert service.get(rid).status == "succeeded"
    assert final_report["sample_accounting"]["ok"] == 1
    assert final_report["movies"][0]["stage"] is None
    assert final_report["judge"]["funnel"]["final"] > 0


def test_old_audit_keeps_post_judge_cluster_rates():
    from tagplatform.services.eval.open_report import summarize_open_judge
    from tagplatform.services.generation.open import OPEN_PIPELINE_VERSION

    score = dict(score_pass=True, relevance=5, semantics=5, value=5)
    audit = dict(
        version=OPEN_PIPELINE_VERSION, stage1=dict(raw_items=5), stage2={}, web_search={},
        candidates=[{}] * 5, judge=dict(verdicts={str(i): score for i in range(4)}),
        dropped=[dict(stage="clustering", why="非簇代表")], accepted=[{}] * 3, library={},
    )
    funnel = summarize_open_judge([audit])["funnel"]
    assert not funnel["cluster_before_judge"]
    assert funnel["judge_coverage"] == funnel["judge_pass_rate"] == 4 / 5
    assert funnel["cluster_kept"] == 3 and funnel["cluster_keep_rate"] == 3 / 4
    assert funnel["semantic_dedup_keep_rate"] == 1
    retry = dict(audit, params=dict(cluster_before_judge=True),
                 candidates=[dict(candidate_id=str(i), source="stage1") for i in range(5)],
                 judge=dict(audit["judge"], input_ids=["0", "1", "2", "3"]))
    combined = summarize_open_judge([audit, retry])["funnel"]
    assert combined["merged"] == 10 and combined["final"] == 6
    assert combined["cluster_kept"] == 9 and combined["judge_coverage"] == 8 / 9
    assert combined["semantic_dedup_input"] == 7 and combined["semantic_dedup_keep_rate"] == 1


def test_combined_run_shares_request_slots_and_publishes_each_review(tmp_path, content_fixture):
    import threading
    import time

    film = content_fixture.model_copy(deep=True)
    film.content.scenes.append(film.content.scenes[0].model_copy(update={"scene_id": "scene_002"}))
    ids = ["tt0000001", "tt0000002", "tt0000003"]
    for tt in ids:
        path = tmp_path / "data" / tt / "content.json"
        path.parent.mkdir(parents=True)
        path.write_text(film.model_dump_json(), encoding="utf8")

    library = TagLibrary([Directory("dir", "主题", DIR_DYNAMIC)],
                         [TagDef("tag", "dir", "多线叙事", description="叙事风格")])
    settings = Settings(use_mock_llm=True, output_root=str(tmp_path), mtg_modalities="script")
    release, reviewing = threading.Event(), threading.Event()
    barrier, lock = threading.Barrier(2), threading.Lock()
    active = peak = 0

    class Client(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(active, peak)
            try:
                if ":stage1:" in run_id and ids[-1] not in run_id:
                    barrier.wait(timeout=5)
                if ":review:" in run_id and ids[0] in run_id:
                    reviewing.set()
                    assert release.wait(10)
                return super().complete(messages, run_id)
            finally:
                with lock:
                    active -= 1

    service = OpenEvalService(Client(), MockEmbedder(), settings)
    rid = service.start(dict(mode="all"), library=library, concurrency=2, dataset_root=str(tmp_path))
    folder = Path(settings.open_eval_output_root) / rid
    try:
        assert reviewing.wait(8)
        for _ in range(100):
            if service.get(rid).done == 2:
                break
            time.sleep(0.05)
        state = service.get(rid)
        assert state.done == 2 and state.request_progress["inflight"] == 1
        assert state.request_progress["movies"][ids[0]]["stage"] == "review"
        live = json.loads((folder / "live.json").read_text(encoding="utf8"))
        assert live["movies"][0]["stage"] == "reviewing"
        assert live["sample_accounting"]["ok"] == 2
        assert [row["tt"] for row in live["movies"]] == ids
    finally:
        release.set()
    for _ in range(100):
        if service.get(rid).status != "running":
            break
        time.sleep(0.05)
    assert peak == 2 and service.get(rid).done == 3
    for tt in ids:
        for stage in ("audit", "review"):
            trace = json.loads((folder / stage / f"{tt}.json").read_text(encoding="utf8"))
            calls = trace["timing"]["model_calls"]
            assert calls and all(c["asset_id"] == tt and c["task_id"] == rid for c in calls)


def test_generation_failure_is_not_replayed_as_a_whole_movie(tmp_path, content_fixture):
    from tagplatform.capabilities.llm.client import LLMResponse

    path = tmp_path / "data/tt0000001/content.json"
    path.parent.mkdir(parents=True)
    path.write_text(content_fixture.model_dump_json(), encoding="utf8")
    library = TagLibrary([Directory("dir", "主题", DIR_DYNAMIC)],
                         [TagDef("tag", "dir", "多线叙事", description="叙事风格")])
    settings = Settings(use_mock_llm=True, output_root=str(tmp_path), mtg_modalities="script")
    calls = []

    class Client(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            calls.append(run_id)
            return LLMResponse("{}", {}, {}, True)

    service = OpenEvalService(Client(), MockEmbedder(), settings)
    rid = service.start(dict(mode="all"), library=library, concurrency=1,
                        dataset_root=str(tmp_path), wait=True)
    assert service.get(rid).failed == 1
    # 夹具双场景 → 2 个场景批;每批 "{}" 解析失败后再重试两次 → 6 次调用
    assert len(calls) == 6 and all(":attempt0:stage1:" in rid for rid in calls)


def test_open_eval_scene_and_mixed_review_isolation_and_multi_scene_mounts(tmp_path, content_fixture):
    import re

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}", "description": f"剧情{i}"})
        for i in (1, 2, 3)
    ]
    name = "tt0000002"
    path = tmp_path / "data" / name / "content.json"
    path.parent.mkdir(parents=True)
    path.write_text(film.model_dump_json(), encoding="utf8")

    library = TagLibrary(
        [
            Directory("dc", "全片主题", DIR_DYNAMIC, "content"),
            Directory("ds", "名场面", DIR_DYNAMIC, "scene"),
        ],
        [
            TagDef("tc", "dc", "多线叙事", description="全片词"),
            TagDef("ts", "ds", "情感张力", description="场景词"),
        ],
    )
    settings = Settings(
        use_mock_llm=True,
        output_root=str(tmp_path),
        mtg_modalities="script",
        mtg_scene_batch_size=3,
        mtg_directory_batch_size=1,
    )
    review_calls = []

    class SpyReviewClient(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            system = messages[0]["content"]
            body = messages[-1]["content"]
            if ":review:" in run_id:
                scenes = re.findall(r"^- scene_id：(\S+)$", body, re.M)
                if system.startswith("## 开放标签纯文本质量评分"):
                    assert not scenes
                    review_calls.append(("quality", run_id, [], scenes))
                elif system.startswith("## 开放标签场景级评分"):
                    entries = re.findall(
                        r"^- 候选编号：(\d+)\n  - 标签：(.+)\n  - 对应场景：(\S+)", body, re.M
                    )
                    review_calls.append(("scene", run_id, entries, scenes))
                else:
                    tags = re.findall(r"^- 标签：(.+)$", body, re.M)
                    review_calls.append(("content", run_id, tags, scenes))
            return super().complete(messages, run_id)

    service = OpenEvalService(MockLLMClient(), MockEmbedder(), settings)
    service._review_client = SpyReviewClient()
    rid = service.start(dict(mode="all"), library=library, dataset_root=str(tmp_path), wait=True)
    assert service.get(rid).status == "succeeded"

    run = Path(settings.open_eval_output_root) / rid
    snap = json.loads((run / "produced" / f"{name}.json").read_text(encoding="utf8"))
    all_rows = snap["hits"] + snap["new_words"]
    assert any(r["target_type"] == "content" and r["target_id"] == name for r in all_rows)
    scene_hit_targets = sorted(r["target_id"] for r in snap["hits"] if r["tag_id"] == "ts")
    assert scene_hit_targets == ["s1", "s2", "s3"]

    content_review_calls = [c for c in review_calls if c[0] == "content"]
    scene_review_calls = [c for c in review_calls if c[0] == "scene"]
    # 物理隔离：全片级走全片协议；场景级按 Target 分组（拍板 8）——
    # 每场景一请求、材料只含本场景
    assert len(content_review_calls) == 1 and len(scene_review_calls) == 3
    assert content_review_calls[0][3] == ["s1", "s2", "s3"]
    assert sorted(scenes for *_, scenes in scene_review_calls) == [["s1"], ["s2"], ["s3"]]
    for _, request_rid, entries, scenes in scene_review_calls:
        assert [bid for bid, _, _ in entries] == [str(i) for i in range(1, len(entries) + 1)]
        assert {sid for _, _, sid in entries} == set(scenes)

    report = json.loads((run / "report.json").read_text(encoding="utf8"))
    assert report["summary"]["pass_rate"] == 1
    md = (run / "report.md").read_text(encoding="utf8")
    assert "场景级（s1）" in md and "场景级（s2）" in md and "场景级（s3）" in md

    # 重评快照独立复用（删除原始数据集后仍可重评），且独立评审同样校验目标场景证据
    path.unlink()
    review_calls.clear()
    child = service.rereview(rid)
    assert child["reviewed"] == 1 and child["review_failed"] == 0
    assert any(c[0] == "content" for c in review_calls)
    assert any(c[0] == "scene" for c in review_calls)

    # 独立评审对场景级挂载同样仅接受目标场景证据，错引其他场景直接判不通过
    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.services.eval.open_review import review_movie_tags

    class WrongSceneReviewClient:
        def complete(self, messages, run_id, json_mode=True):
            system = messages[0]["content"]
            body = messages[-1]["content"]
            if system.startswith("## 开放标签纯文本质量评分"):
                nums = re.findall(r"^- 候选编号：(\d+)$", body, re.M)
                rows = [
                    dict(
                        id=int(bid),
                        semantics=dict(score=5, reason="匹配"),
                        presentation=dict(score=4, reason="有效"),
                        search=dict(score=4, reason="有效"),
                        recommendation=dict(score=4, reason="有效"),
                    )
                    for bid in nums
                ]
                return LLMResponse(json.dumps({"reviews": rows}), {}, {}, True)
            entries = re.findall(r"^- 候选编号：(\d+)\n  - 标签：(.+)\n  - 对应场景：(\S+)", body, re.M)
            rows = [
                dict(
                    id=int(bid),
                    relevance=dict(score=5, reason="仅在s2中出现"),
                )
                for bid, _, _ in entries
            ]
            return LLMResponse(json.dumps({"reviews": rows}), {}, {}, True)

    mounted_scene_rows = [
        dict(name="情感张力", desc="场景词", target_type="scene", target_id="s1"),
        dict(name="情感张力", desc="场景词", target_type="scene", target_id="s2"),
    ]
    checked = review_movie_tags(
        WrongSceneReviewClient(), film, mounted_scene_rows, run_id="chk", modalities={"script"}
    )
    assert [r["pass"] for r in checked] == [False, True]
    assert [r["evidence_scene_ids"] for r in checked] == [[], ["s2"]]


def test_character_independent_review_unreviewable_and_two_scene_floor(content_fixture):
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.schemas.content import Character
    from tagplatform.services.eval.open_report import assemble_open_report, render_open_report_md
    from tagplatform.services.eval.open_review import review_movie_tags
    from tagplatform.services.eval.open_service import OpenMovieResult

    film = content_fixture.model_copy(deep=True)
    film.content.characters = [
        Character(character_id="c_one", name="单场角色", description="仅出场一次"),
        Character(character_id="c_two", name="双场角色", description="出场两次"),
        Character(character_id="c_no_desc", name="缺描述角色", description=""),
        Character(character_id="c_no_mat", name="无场次角色", description="有描述但没出场"),
        Character(character_id="c_dup", name="冲突一", description="描述一"),
        Character(character_id="c_dup", name="冲突二", description="描述二"),
    ]
    base = film.content.scenes[0]
    film.content.scenes = [
        base.model_copy(update={"scene_id": "S01", "description": "单场角色出场", "character_ids": ["c_one"]}),
        base.model_copy(update={"scene_id": "S02", "description": "双场角色出场1", "character_ids": ["c_two"]}),
        base.model_copy(update={"scene_id": "S03", "description": "双场角色出场2", "character_ids": ["c_two"]}),
    ]

    # 仅单场角色（1 个有效场景）仍走评分且执行两场门槛，不降级为一场
    only_one = review_movie_tags(
        MockLLMClient(),
        film,
        [dict(name="孤证特质", desc="义", target_type="character", target_id="c_one")],
        run_id="one-scene",
        modalities={"script"},
    )
    assert only_one[0]["evaluated"] is True
    assert only_one[0]["pass"] is False
    assert only_one[0]["evidence_scene_ids"] == ["S01"]

    # 混合：空白/缺失角色 ID、未匹配的原值 ID、不存在角色、重复冲突 ID、缺少描述、无可用材料 -> 单条标无法评审，不影响同片正常标签
    trace = {}
    rows = [
        dict(name="空ID词", desc="义", target_type="character", target_id="  "),
        dict(name="无ID词", desc="义", target_type="character", target_id=None),
        dict(name="空格ID词", desc="义", target_type="character", target_id=" c_two "),
        dict(name="缺失词", desc="义", target_type="character", target_id="c_missing"),
        dict(name="冲突词", desc="义", target_type="character", target_id="c_dup"),
        dict(name="缺描述词", desc="义", target_type="character", target_id="c_no_desc"),
        dict(name="无材料词", desc="义", target_type="character", target_id="c_no_mat"),
        dict(name="合法词", desc="义", target_type="character", target_id="c_two"),
    ]
    reviewed = review_movie_tags(
        MockLLMClient(), film, rows, run_id="mix-char", modalities={"script"}, trace=trace
    )
    assert [r["evaluated"] for r in reviewed] == [False, False, False, False, False, False, False, True]
    assert [r.get("unreviewable") for r in reviewed] == [True, True, True, True, True, True, True, None]
    assert [r["pass"] for r in reviewed] == [None, None, None, None, None, None, None, True]
    assert "缺少目标角色 ID" in reviewed[0]["reason"]
    assert "缺少目标角色 ID" in reviewed[1]["reason"]
    assert "不存在" in reviewed[2]["reason"]
    assert "不存在" in reviewed[3]["reason"]
    assert "重复冲突" in reviewed[4]["reason"]
    assert "缺少姓名或描述" in reviewed[5]["reason"]
    assert "无可用出场材料" in reviewed[6]["reason"]
    assert reviewed[7]["evidence_scene_ids"] == ["S02", "S03"]
    assert len(trace["unreviewable"]) == 7

    # 汇总统计将无法评审与模型漏判分开计数，且 Markdown 渲染按 unreviewable 字段而非中文文案判断
    movie_result = OpenMovieResult(
        tt="m_mix",
        title="混合片",
        ok=True,
        error=None,
        hits=[
            dict(
                tag_id="t1",
                tag_name="合法词",
                desc="义",
                candidate_sources=["character"],
                dir_path="人物性格",
                target_type="character",
                target_id="c_two",
                target_name="双场角色",
                review=reviewed[7],
            ),
            dict(
                tag_id="t2",
                tag_name="漏判词",
                desc="义",
                candidate_sources=["character"],
                dir_path="人物性格",
                target_type="character",
                target_id="c_two",
                target_name="双场角色",
                review={"pass": None, "evaluated": False, "reason": "独立评审模型未返回结果", "evidence_scene_ids": []},
            ),
        ],
        new_words=[
            dict(
                name="无法评审自定义文案",
                desc="义",
                candidate_sources=["character"],
                dir_path="人物性格",
                target_type="character",
                target_id="c_missing",
                review={**reviewed[3], "reason": "custom reason without chinese keyword"},
            ),
        ],
    )
    report = assemble_open_report([movie_result], {"status": "succeeded", "total": 1})
    assert report["summary"]["review_unreviewable"] == 1
    assert report["summary"]["review_missing"] == 1
    assert report["movies"][0]["review_unreviewable"] == 1
    assert report["movies"][0]["review_missing"] == 1
    md = render_open_report_md(report)
    assert "| 新词 | 无法评审自定义文案 | 角色生成 | 人物性格 | 角色级 · c_missing | null | null | null | 无法评审 | custom reason without chinese keyword |" in md
    assert "| 命中 | 漏判词 | 角色生成 | 人物性格 | 角色级 · 双场角色（c_two） | null | null | null | 漏判 | 独立评审模型未返回结果 |" in md

    # 全部为无法评审项时不报错，逐条返回无法评审
    all_bad = review_movie_tags(
        MockLLMClient(), film, rows[:3], run_id="all-unreviewable", modalities={"script"}
    )
    assert all(r["evaluated"] is False and r["unreviewable"] is True and r["pass"] is None for r in all_bad)


def test_open_eval_character_report_and_rereview(tmp_path, content_fixture):
    from tagplatform.capabilities.embed.embedding import MockEmbedder
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.schemas.content import Character
    from tagplatform.services.eval.open_service import OpenEvalService
    from tagplatform.services.generation.base import GenerationPolicy
    from tagplatform.services.tags.library import DIR_DYNAMIC, Directory, TagDef, TagLibrary
    from tagplatform.settings import Settings

    film = content_fixture.model_copy(deep=True)
    film.asset.asset_id = "m_char"
    film.asset.title = "渡口"
    film.content.characters = [
        Character(character_id="C01", name="林舟", description="老船长"),
        Character(character_id="C02", name="许宁", description="新船员"),
        Character(character_id="C03", name="路人丙", description=""),
    ]
    base = film.content.scenes[0]
    film.content.scenes = [
        base.model_copy(update={"scene_id": "S01", "description": "林舟出场", "character_ids": ["C01", "C03"]}),
        base.model_copy(update={"scene_id": "S02", "description": "林舟与许宁", "character_ids": ["C01", "C02", "C03"]}),
        base.model_copy(update={"scene_id": "S03", "description": "许宁出场", "character_ids": ["C02", "C03"]}),
    ]
    ds = tmp_path / "ds"
    path = ds / "data" / "m_char" / "content.json"
    path.parent.mkdir(parents=True)
    path.write_text(film.model_dump_json(), encoding="utf-8")

    lib = TagLibrary(
        [
            Directory("dc", "全片主题", DIR_DYNAMIC, "content"),
            Directory("dch", "人物性格", DIR_DYNAMIC, "character"),
        ],
        [
            TagDef("tc", "dc", "多线叙事", description="全片词"),
            TagDef("tch", "dch", "重信守诺", description="角色词"),
        ],
    )
    cfg = Settings(
        output_root=str(tmp_path / "out"),
        use_mock_llm=True,
        open_library_enabled=True,
        mtg_modalities="script",
    )
    service = OpenEvalService(MockLLMClient(), MockEmbedder(), cfg)
    rid = service.start(
        {"mode": "custom", "ids": ["m_char"]},
        dataset_root=str(ds),
        library=lib,
        policy=GenerationPolicy(dir_ids=["dc", "dch"]),
        wait=True,
    )
    assert service.get(rid).status == "succeeded"
    run_dir = Path(cfg.open_eval_output_root) / rid
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    md = (run_dir / "report.md").read_text(encoding="utf-8")

    char_stats = report["judge"]["character"]
    assert char_stats["eligible_characters"] == 2
    assert char_stats["covered_characters"] == 2
    assert char_stats["judge_input"] == 2
    assert char_stats["judge_passed"] == 2
    assert char_stats["judge_pass_rate"] == 1.0
    assert "角色生成" in md
    assert "角色级 · 林舟（C01）" in md
    assert "角色级 · 许宁（C02）" in md
    assert "合格 2 人，最终覆盖 2 人" in md

    # 重评快照正常工作
    child = service.rereview(rid)
    assert child["reviewed"] == 1 and child["review_failed"] == 0

    # 旧快照缺 scenes/directories 字段时，从配置补默认值；不再接受旧元组/列表形式且执行 1-16 校验
    from tagplatform.schemas.generation import OpenGenerationBatch

    assert OpenGenerationBatch.from_value({"scenes": 2, "directories": 3}, cfg) == OpenGenerationBatch(2, 3)
    for invalid_value in ((2, 3), [2, 3], {"scenes": 0}):
        with pytest.raises(ValueError):
            OpenGenerationBatch.from_value(invalid_value, cfg)
    for bad_args in ((0, 1), (1, 17), (True, 1)):
        with pytest.raises(ValueError):
            OpenGenerationBatch(*bad_args)


def test_retry_rejects_policy_saved_before_rename(tmp_path):
    """开放评测重试同理：旧字段的策略在准备阶段即拒。"""
    settings = Settings(use_mock_llm=True, output_root=str(tmp_path))
    service = OpenEvalService(MockLLMClient(), MockEmbedder(), settings)
    path = service._path("run-old")
    path.mkdir(parents=True)
    (path / "meta.json").write_text(json.dumps(
        {"run_id": "run-old", "policy": {"websearch_flow": "v7"}}),
        encoding="utf-8")
    with pytest.raises(EvalValidationError, match="策略字段改名之前"):
        service._prepare_retry(path)
