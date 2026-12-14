"""仅在模型边界使用目录全路径。"""
from tagplatform.capabilities.prompts.open_generation import STAGE2_FILM_REFERENCE_SECTION
from tagplatform.services.content.frames import encode_image, keyframe_parts
from tagplatform.services.content.rendering import render_film_background, render_scene
from .types import DirectoryItem


def target_directories(library, ids):
    if not library:
        return []
    rows = [DirectoryItem(d.dir_id, d.dir_name, "/".join(library.path_of(d.dir_id)), d.description)
            for d in library.open_generation_dirs(ids)]
    return sorted(rows, key=lambda d: (d.dir_path, d.dir_id))


def render_directories(dirs):
    lines = ["## 目标目录"]
    for d in dirs:
        lines.append(f"- {d.dir_path}")
        if d.description:
            lines.append(f"  - 定义：{d.description}")
    return "\n".join(lines)


def render_stage1_candidates_for_batch(candidates, dirs):
    lines = []
    for d in dirs:
        rows = [c for c in candidates if c.dir_id == d.dir_id]
        if not rows:
            continue
        lines.append(f"- {d.dir_path}")
        for c in rows:
            lines.append(f"  - {c.tag}（来源场景：{'、'.join(c.scenes)}）")
            if c.desc:
                lines.append(f"    - 释义：{c.desc}")
            if c.reason:
                lines.append(f"    - 理由：{c.reason}")
    return "\n".join(["## 第一阶段逐场候选（仅包含本次目标目录）", *lines]) if lines else ""


def render_film_references_for_batch(refs, dirs):
    lines = []
    for ref in refs:
        tags = [f"    - {d.dir_path}：{'、'.join(ref.tags_by_dir[d.dir_id])}"
                for d in dirs if ref.tags_by_dir.get(d.dir_id)]
        if not tags:
            continue
        lines.append(f"- 相似影片：《{ref.title}》")
        if ref.summary:
            lines.append(f"  - 剧情梗概：{ref.summary}")
        lines.extend(["  - 参考标签：", *tags])
    return STAGE2_FILM_REFERENCE_SECTION.format(references_markdown="\n".join(lines)) if lines else ""


def prefix(content, scenes, modalities, frames, heading):
    parts = []
    if "script" in modalities and (bg := render_film_background(content)):
        parts.append({"type": "text", "text": "## 影片背景\n" + bg})
    parts.append({"type": "text", "text": "## " + heading})
    for scene in scenes:
        parts.append({"type": "text", "text": render_scene(scene, modalities)})
        paths = frames.get(scene.scene_id, ()) if "video" in modalities else ()
        for i, path in enumerate(paths, 1):
            parts.extend(keyframe_parts(scene.scene_id, i, len(paths), encode_image(path)))
    return parts


def generation_messages(system, parts, *blocks):
    tail = "\n\n".join(filter(None, blocks))
    if any(p["type"] == "image_url" for p in parts):
        user = [*parts, {"type": "text", "text": tail}]
    else:
        user = "\n".join([*(p["text"] for p in parts), "", tail])
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
