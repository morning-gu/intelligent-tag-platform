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
