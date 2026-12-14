from tagplatform.services.content.rendering import render_content, render_scene, scoring_scene_ids
from tagplatform.services.generation.open.keyframes import plan_scene_frames, film_frame_parts


def test_sparse_modalities(content_fixture, tmp_path):
    scene = content_fixture.content.scenes[0]
    scene.description = "  "
    scene.dialogues = []
    assert "剧情描述" not in render_scene(scene)
    assert "台词" not in render_scene(scene)
    assert "影片" not in render_content(content_fixture, {"video"})
    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / f"{scene.scene_id}_frame_1.jpg").write_bytes(b"frame")
    parts = film_frame_parts(content_fixture, plan_scene_frames(content_fixture, tmp_path))
    assert parts[1]["type"] == "image_url"
    assert scoring_scene_ids(content_fixture, {"video"}, parts) == {scene.scene_id}
