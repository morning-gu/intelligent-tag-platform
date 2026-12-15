"""按轮次选择关键帧，再按影片场景顺序输出多模态材料。"""

from itertools import islice

from tagplatform.services.content.frames import (
    encode_image,
    keyframe_parts,
    read_scene_frames,
)


def plan_scene_frames(content, asset_dir, per_scene=2, max_frames=24):
    files = read_scene_frames(asset_dir)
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


def scene_parts(sid, frames_by_scene):
    paths = frames_by_scene.get(sid, ())
    for i, image in enumerate(paths, start=1):
        yield from keyframe_parts(sid, i, len(paths), encode_image(image))


def film_frame_parts(content, frames_by_scene):
    return [
        part for s in content.content.scenes for part in scene_parts(s.scene_id, frames_by_scene)
    ]
