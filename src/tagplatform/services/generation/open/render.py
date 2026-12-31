"""动态材料的唯一文本表示。每批目录只读取该批对应的线索。"""

from tagplatform.capabilities.prompts.open_generation import (
    STAGE2_FILM_REFERENCE_SECTION,
)
from tagplatform.services.content.materials import (
    _full_modalities,
    _header_lines,
    scene_block,
    stage1_chunk_material,
    stage2_material,
)
from tagplatform.services.content.rendering import messages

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


def prefix(content, scenes, modalities, frames, *, audio):
    """开放生成材料 parts（统一格式，spec §12.1 拍板 2/4）。

    无帧（video 门控外或 chunk 内所有场景无帧）→ 单 text part 逐字节取
    Task 3 材料函数（stage1 chunk → stage1_chunk_material，stage2 全片 →
    stage2_material——后者调用方恒传全场景，spec §6.5）。有帧 → 首 part =
    统一头 + `场景列表：` + 首块，随后每场景 text(block_i) 后跟该场景帧
    parts；除最后一个 text part 外以 `\\n` 结尾（R1：request() 对纯文本
    parts 以 "\\n".join 折叠，尾随换行重建块间空行——折叠文本与无帧单
    part 逐字节一致）。外层标题（`## 影片背景`/`## 场景材料`）全部取消。
    """
    mods = _full_modalities(modalities)
    if not ("video" in mods and any(frames.get(s.scene_id) for s in scenes)):
        material = (
            stage1_chunk_material(content, scenes, modalities)
            if audio
            else stage2_material(content, modalities)
        )
        yield dict(type="text", text=material)
        return
    last = len(scenes) - 1
    for i, scene in enumerate(scenes):
        text = scene_block(scene, modalities, audio=audio)
        if i == 0:
            # 人物列表（取全部具名角色）与「空行 + 场景列表：」的拼装口径
            # 须与 materials.py 的 `_header_lines(content, limit=None)`、
            # `_render_material` 默认 section_title 保持一致——有帧分支与
            # 无帧折叠互证，字节锁钉住全文；改任一侧须双侧同步。
            text = ("\n".join(_header_lines(content, limit=None))
                    + "\n\n场景列表：\n" + text)
        if i != last:
            text += "\n"
        yield dict(type="text", text=text)
        yield from scene_parts(scene.scene_id, frames)


def request(system, parts, dirs, context):
    tail = "\n".join([render_directories(dirs), *context])
    body = [*parts, dict(type="text", text=tail)]
    if all(p["type"] == "text" for p in body):
        body = "\n".join(p["text"] for p in body)
    return messages(system, body)
