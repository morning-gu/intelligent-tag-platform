import json
from pathlib import Path

from tagplatform.capabilities.embed.embedding import MockEmbedder
from tagplatform.capabilities.llm.mock import MockLLMClient
from tagplatform.services.eval.open_service import OpenEvalService
from tagplatform.services.tags.library import DIR_DYNAMIC, Directory, TagDef, TagLibrary
from tagplatform.settings import Settings


def test_snapshot_and_rereview(tmp_path, content_fixture):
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
    settings = Settings(use_mock_llm=True, output_root=str(tmp_path), mtg_modalities="script")
    service = OpenEvalService(MockLLMClient(), MockEmbedder(), settings)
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
    assert snap["new_words"][0]["judge_reference"]["level"] == "scene"
    path.unlink()
    child = service.rereview(rid)
    for run_dir in [run, root / child["run_id"]]:
        report = load(run_dir / "report.json")
        assert report["summary"]["pass_rate"] == 1
        assert report["summary"]["metrics"]["relevance"]["distribution"] == [0, 0, 0, 0, 2]
        assert report["judge"]["funnel"]["final"] == 2
        assert "1-5" in (run_dir / "report.md").read_text(encoding="utf8")


def test_open_eval_publishes_live_candidates_before_judge_finishes(tmp_path, content_fixture):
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
        def complete(self, messages, run_id):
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
        assert live["judge"]["funnel"]["merged"] > 0
        assert live["judge"]["funnel"]["verdicts"] == 0
        # 生产生成运行中也可直接读到阶段检查点审计
        running_audits = _read_open_run_audit(run_dir, {"mode": "open", "status": "running"})
        assert running_audits is not None and running_audits[name]["stage"] == "judging"
    finally:
        release_judge.set()

    for _ in range(100):
        state = service.get(rid)
        if state and state.status != "running":
            break
        threading.Event().wait(0.05)
    assert service.get(rid).status == "succeeded"
    final_report = json.loads((run_dir / "report.json").read_text(encoding="utf8"))
    assert final_report["sample_accounting"]["ok"] == 1
    assert final_report["movies"][0]["stage"] is None
    assert final_report["judge"]["funnel"]["final"] > 0
