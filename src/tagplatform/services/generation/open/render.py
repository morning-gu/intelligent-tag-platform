"""动态材料的唯一文本表示。每批目录只读取该批对应的线索。"""

from tagplatform.capabilities.prompts.open_generation import (
    STAGE2_FILM_REFERENCE_SECTION,
)
from tagplatform.services.content.rendering import (
    messages,
    render_film_background,
    render_scene,
)

from .keyframes import scene_parts
from .types import DirectoryItem


def target_directories(library, ids, scopes=None):
    entries = library.open_generation_dirs(ids, scopes=scopes) if library else ()
    return sorted(
        (
            DirectoryItem(
                d.dir_id,
                d.dir_name,
                "/".join(library.path_of(d.dir_id)),
                d.description,
                library.scope_of(d.dir_id),
            )
            for d in entries
        ),
        key=lambda d: (d.dir_path, d.dir_id),
    )


def render_directories(dirs):
    scopes = {"scene": "场景级", "content": "全片级", "character": "角色级"}
    return "## 目标目录\n" + "\n".join(
        f"- {d.dir_path}\n  - 层级：{scopes[d.scope]}"
        + ("\n  - 定义：" + d.description if d.description else "")
        for d in dirs
    )


def stage2_context(dirs, candidates, refs):
    paths = {d.dir_id: d.dir_path for d in dirs}
    by_dir = {key: [] for key in paths}
    for item in candidates:
        if item.dir_id in paths:
            by_dir[item.dir_id].append(item)
    if any(by_dir.values()):
        yield "## 第一阶段逐场候选（仅包含本次目标目录）"
        for key, group in by_dir.items():
            if group:
                yield "- " + paths[key]
            for c in group:
                yield f"  - {c.tag}（来源场景：{'、'.join(c.scenes)}）"
                for label, text in (("释义", c.desc), ("理由", c.reason)):
                    if text:
                        yield f"    - {label}：{text}"
    films = []
    for ref in refs:
        lines = [
            f"    - {path}：{'、'.join(ref.tags_by_dir[k])}"
            for k, path in paths.items()
            if ref.tags_by_dir.get(k)
        ]
        if not lines:
            continue
        films.append(f"- 相似影片：《{ref.title}》")
        if ref.summary:
            films.append(f"  - 剧情梗概：{ref.summary}")
        films.extend(["  - 参考标签：", *lines])
    if films:
        yield STAGE2_FILM_REFERENCE_SECTION.format(references_markdown="\n".join(films))


def prefix(content, scenes, modalities, frames, heading):
    if "script" in modalities and (text := render_film_background(content)):
        yield dict(type="text", text="## 影片背景\n" + text)
    yield dict(type="text", text="## " + heading)
    for s in scenes:
        yield dict(type="text", text=render_scene(s, modalities))
        if "video" in modalities:
            yield from scene_parts(s.scene_id, frames)


def request(system, parts, dirs, context):
    tail = "\n".join([render_directories(dirs), *context])
    body = [*parts, dict(type="text", text=tail)]
    if all(p["type"] == "text" for p in body):
        body = "\n".join(p["text"] for p in body)
    return messages(system, body)
