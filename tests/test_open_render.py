from tagplatform.services.content.rendering import FilmMaterial, render_scene
from tagplatform.services.generation.open.keyframes import (
    film_frame_parts,
    plan_scene_frames,
)


def test_sparse_modalities(content_fixture, tmp_path):
    scene = content_fixture.content.scenes[0]
    scene.description = "  "
    scene.dialogues = []
    assert "剧情描述" not in render_scene(scene)
    assert "台词" not in render_scene(scene)
    assert "影片" not in FilmMaterial.build(content_fixture, {"video"}).text
    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / f"{scene.scene_id}_frame_1.jpg").write_bytes(b"frame")
    parts = film_frame_parts(content_fixture, plan_scene_frames(content_fixture, tmp_path))
    assert parts[1]["type"] == "image_url"
    assert FilmMaterial.build(content_fixture, {"video"}, parts).known_ids == {scene.scene_id}


def test_film_material_scene_subset_filters_scenes_and_frames(content_fixture, tmp_path):
    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}", "description": f"剧情{i}"})
        for i in (1, 2, 3)
    ]
    frames = tmp_path / "frames"
    frames.mkdir()
    for sid in ("s1", "s2", "s3"):
        (frames / f"{sid}_frame_1.jpg").write_bytes(b"frame")
    parts = film_frame_parts(film, plan_scene_frames(film, tmp_path))
    subset = FilmMaterial.build(film, {"script", "video"}, parts, scene_ids={"s1", "s3"})
    assert "## 影片背景" in subset.text
    assert "## 场景材料" in subset.text and "## 全片场景材料" not in subset.text
    assert "剧情1" in subset.text and "剧情3" in subset.text and "剧情2" not in subset.text
    assert subset.known_ids == {"s1", "s3"}
    frame_headers = [p["text"] for p in subset.parts if p.get("type") == "text"]
    assert frame_headers == ["〔关键帧〕s1 第 1/1 张", "〔关键帧〕s3 第 1/1 张"]
