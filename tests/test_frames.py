"""content.frames 纯助手单测（数据层重构 Task 8 迁移收编）。

`resolve_scene_frames` / `pick_keyframes` 原住 movie_import / assets.builder，
随媒体/导入链下线迁入 frames.py（行为逐字不变）——本文件钉住迁移后的
行为契约（用例自原宿主测试迁移）：

1. `imdb_of_dir`：目录名 `--ttXXXX` 后缀解析；
2. `scene_frames_in` / `resolve_scene_frames`：场景帧按序号排序、乱序文件
   名同样有序、未知影片 → 空元组（取不到帧不是错误）；
3. `find_movie_dir`：目录名被改过（无 --tt 后缀）时靠 content.json 的
   asset_id 反查；从上一层根也能找到（父目录兜底）；
4. `pick_keyframes`：shot 区间内等距取 k 张；无帧/目录不存在 → 空列表；
5. `plan_scene_frames`（mtg keyframes，消费方）：目录导入帧优先、配置根
   在下一层时父目录兜住、根不存在退化为「没有帧」。
"""

import json
from pathlib import Path

from tagplatform.capabilities.adapters.vision import to_content_json
from tagplatform.services.content import frames
from tagplatform.services.generation.open.mtg import keyframes
from tagplatform.schemas.upstream import parse_upstream

PAYLOAD = {
    "asset": {
        "asset_id": "movie_tt1234567",
        "asset_type": "movie",
        "title": "Rear Window",
        "duration_ms": 6_000_000,
        "video_uri": None,
    },
    "content": {
        "description": "一名摄影记者因腿伤被困家中，靠观察邻居打发时间。",
        "characters": [
            {"character_id": "character_001", "name": "Jeff", "description": "记者"}
        ],
        "scenes": [
            {"scene_id": "scene_001", "start_ms": 0, "end_ms": 120_000,
             "description": "开场，窗帘拉开，院子全景。",
             "character_ids": ["character_001"]},
            {"scene_id": "scene_002", "start_ms": 120_000, "end_ms": 240_000,
             "description": "邻居浇花，主角在窗后观察。",
             "character_ids": ["character_001"]},
        ],
    },
}


def _write_movie(root: Path, dir_name: str, payload: dict | None = None,
                 frames_count: int = 3) -> Path:
    movie = root / dir_name
    movie.mkdir(parents=True)
    if payload is not None:
        (movie / "content.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    if frames_count:
        frame_dir = movie / "frames"
        frame_dir.mkdir()
        for scene in ("scene_001", "scene_002"):
            for index in range(1, frames_count + 1):
                (frame_dir / f"{scene}_frame_{index}.jpg").write_bytes(b"jpeg")
    return movie


def _touch_frames(root: Path, movie_id: str, shots) -> Path:
    """MovieNet 数据集侧帧目录：`shot_N_img_M.jpg` 命名。"""
    frame_dir = root / "frames" / "frames" / movie_id
    frame_dir.mkdir(parents=True)
    for shot in shots:
        (frame_dir / f"shot_{shot:04d}_img_0.jpg").write_bytes(b"jpeg")
    return frame_dir


# ---------------------------------------------------------------- imdb_of_dir


def test_imdb_of_dir():
    assert frames.imdb_of_dir("Rear Window--tt0047396") == "tt0047396"
    assert frames.imdb_of_dir("12 Years a Slave--tt2024544") == "tt2024544"
    assert frames.imdb_of_dir("没有 imdb 的目录") is None


# ---------------------------------------------------------------- 场景帧


def test_resolve_scene_frames_sorted_and_scoped(tmp_path):
    """帧按 frame 序号返回（乱序文件名同样有序）；未知 imdb → 空元组。"""
    movies = tmp_path / "movies"
    movie = _write_movie(movies, "Rear Window--tt0047396", PAYLOAD)
    (movie / "frames" / "scene_001_frame_9.jpg").write_bytes(b"jpeg")

    got = frames.resolve_scene_frames(
        [movies], "scene_001", imdb_id="tt0047396",
        dir_name="Rear Window--tt0047396")
    assert [f.name for f in got] == [
        "scene_001_frame_1.jpg", "scene_001_frame_2.jpg",
        "scene_001_frame_3.jpg", "scene_001_frame_9.jpg"]
    # 未知影片（imdb 对不上）→ 空元组，不是异常
    assert frames.resolve_scene_frames(
        [movies], "scene_001", imdb_id="tt0000000") == ()
    # 根目录不存在 → 空元组
    assert frames.resolve_scene_frames(
        [tmp_path / "nope"], "scene_001", imdb_id="tt0047396") == ()


def test_find_movie_dir_by_asset_id_when_name_changed(tmp_path):
    """目录名被改过（没有 --tt 后缀）：靠 content.json 的 asset_id 反查。"""
    outer = tmp_path / "movie_asset"
    outer.mkdir()
    _write_movie(outer, "随便起的名字", PAYLOAD)

    assert frames.find_movie_dir(
        [tmp_path], asset_id="movie_tt1234567") == outer / "随便起的名字"
    # 从上一层浏览进来的情形：根是 tmp_path，片在 movie_asset/ 里面
    got = frames.resolve_scene_frames(
        [tmp_path], "scene_001", asset_id="movie_tt1234567")
    assert len(got) == 3 and got[0].name == "scene_001_frame_1.jpg"


def test_plan_scene_frames_joins_parent_root(tmp_path):
    """配置根在下一层、片实际在上一层：父目录自动兜住，帧照样找得到。"""
    nested = tmp_path / "movie_asset"
    nested.mkdir()
    _write_movie(tmp_path, "Rear Window--tt0047396", PAYLOAD)  # 片在父层
    content = to_content_json(parse_upstream(PAYLOAD))

    # 配置根 = 空的子目录：_local_roots 会连父目录一起找 → 命中
    hit = keyframes.plan_scene_frames(
        content, str(tmp_path / "no_dataset"),
        movie_asset_root=str(nested), per_scene=1)
    assert [p.name for p in hit["scene_001"]] == ["scene_001_frame_1.jpg"]

    # 根不存在 → 直接丢弃，不会误扫到别处；退化为"没有帧"
    assert keyframes.plan_scene_frames(
        content, str(tmp_path / "no_dataset"),
        movie_asset_root=str(tmp_path / "nope")) == {}


# ---------------------------------------------------------------- 关键帧


def test_pick_keyframes_evenly(tmp_path):
    _touch_frames(tmp_path, "tt1", range(0, 10))
    picked = frames.pick_keyframes(tmp_path / "frames" / "frames" / "tt1",
                                   [2, 5], k=3)
    shots = [int(p.name.split("_")[1]) for p in picked]
    assert len(picked) == 3 and shots == sorted(shots)
    assert all(2 <= s <= 5 for s in shots)
    assert frames.pick_keyframes(tmp_path / "nope", [1, 2], k=3) == []


def test_pick_keyframes_k_one_takes_middle(tmp_path):
    """k=1 取中位帧；区间内帧数 ≤ k 时全量返回。"""
    frame_dir = _touch_frames(tmp_path, "tt1", [3, 4, 5])
    assert len(frames.pick_keyframes(frame_dir, [3, 5], k=1)) == 1
    assert frames.pick_keyframes(frame_dir, [3, 5], k=5) == sorted(
        frame_dir.iterdir())
    # 空 shot 区间 / k<=0 → 空列表
    assert frames.pick_keyframes(frame_dir, [], k=3) == []
    assert frames.pick_keyframes(frame_dir, [3, 5], k=0) == []
