"""影片目录中的场景帧按场景 ID 和数值序号读取。"""
from tagplatform.services.content.frames import read_scene_frames
from tagplatform.services.generation.open.keyframes import plan_scene_frames


def test_read_scene_frames_groups_and_sorts_image_files(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    for name in ("scene_001_frame_10.JPG", "scene_001_frame_2.png",
                 "tt123_story_001_frame_1.jpeg", "shot_0001_img_0.jpg",
                 "scene_001_frame_x.jpg"):
        (frames / name).touch()
    (frames / "scene_001_frame_3.png").mkdir()

    assert read_scene_frames(tmp_path) == {
        "scene_001": (frames / "scene_001_frame_2.png", frames / "scene_001_frame_10.JPG"),
        "tt123_story_001": (frames / "tt123_story_001_frame_1.jpeg",),
    }


def test_open_short_frame_names_do_not_duplicate_standard_frames(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    for name in ("scene_001_1.jpg", "scene_001_frame_1.jpg", "scene_001_2.jpg", "shot_1_2.jpg"):
        (frames / name).touch()
    assert read_scene_frames(tmp_path, allow_short_name=True) == {
        "scene_001": (frames / "scene_001_frame_1.jpg", frames / "scene_001_2.jpg"),
    }


def test_missing_asset_frames_skip_parent_and_movienet(tmp_path, content_fixture):
    # 父目录有现成场景帧，数据集也有同影片的 MovieNet 标注与镜头帧。
    root = tmp_path / "dataset"
    asset_dir = root / "data" / "tt0000001"
    asset_dir.mkdir(parents=True)
    parent_frames = asset_dir.parent / "frames"
    parent_frames.mkdir()
    (parent_frames / "scene_001_frame_1.jpg").touch()
    shots = root / "frames" / "frames" / asset_dir.name
    shots.mkdir(parents=True)
    (shots / "shot_0001_img_0.jpg").touch()
    annotation = root / "annotation_data" / "annotation"
    annotation.mkdir(parents=True)
    (annotation / "tt0000001.json").write_text(
        '{"story":[{"duration":[0,60],"shot":[1,1]}]}', encoding="utf-8")

    content_fixture.asset.asset_id = asset_dir.name
    assert plan_scene_frames(content_fixture, asset_dir) == {}
