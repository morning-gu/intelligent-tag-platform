"""按场景轮转分配关键帧预算。"""
from pathlib import Path

from tagplatform.schemas import ContentJSON
from tagplatform.services.content.frames import encode_image, keyframe_parts, read_scene_frames


def plan_scene_frames(content: ContentJSON, asset_dir: Path | None,
                      per_scene: int = 2, max_frames: int = 24) -> dict[str, tuple[Path, ...]]:
    files = read_scene_frames(asset_dir)
    plans = {}
    for i in range(per_scene):
        for scene in content.content.scenes:
            if max_frames <= 0:
                return plans
            sid = scene.scene_id
            frames = files.get(sid, ())
            if i < len(frames):
                plans[sid] = frames[:i + 1]
                max_frames -= 1
    return plans


def film_frame_parts(content: ContentJSON, frames_by_scene: dict[str, tuple[Path, ...]]) -> list[dict]:
    parts = []
    for scene in content.content.scenes:
        frames = frames_by_scene.get(scene.scene_id, ())
        for i, path in enumerate(frames, 1):
            parts.extend(keyframe_parts(scene.scene_id, i, len(frames), encode_image(path)))
    return parts
