"""按轮次选择关键帧，再按影片场景顺序输出多模态材料。"""

from itertools import islice

from tagplatform.services.content.frames import (
    encode_image,
    keyframe_parts,
    read_scene_frames,
)


def plan_scene_frames(content, asset_dir, per_scene=2, max_frames=24):
    files = read_scene_frames(asset_dir, allow_short_name=True)
    ordered = [
        (s.scene_id, files[s.scene_id][: max(0, per_scene)])
        for s in content.content.scenes
        if s.scene_id in files
    ]
    rounds = ((sid, paths[i]) for i in range(per_scene) for sid, paths in ordered if i < len(paths))
    picked = {}
    for sid, path in islice(rounds, max(0, max_frames)):
        picked.setdefault(sid, []).append(path)
    return {sid: tuple(paths) for sid, paths in picked.items()}


def prepare_frames(content, asset_dir, per_scene, max_frames):
    """每片只编码一次，逐场、全片、评分及快照复用相同图片数据。"""
    plan = plan_scene_frames(content, asset_dir, per_scene, max_frames)
    return {sid: tuple(map(encode_image, files)) for sid, files in plan.items()}


def scene_parts(sid, frames_by_scene):
    paths = frames_by_scene.get(sid, ())
    for i, image in enumerate(paths, start=1):
        url = image if isinstance(image, str) else encode_image(image)
        yield from keyframe_parts(sid, i, len(paths), url)


def film_frame_parts(content, frames_by_scene):
    return [
        part for s in content.content.scenes for part in scene_parts(s.scene_id, frames_by_scene)
    ]
