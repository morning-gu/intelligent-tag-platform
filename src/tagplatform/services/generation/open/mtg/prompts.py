"""开放式生成的提示词：内容渲染、场景与影片生成、judge 审核请求。

移植自 MovieTagGen 的 04 生成 / 06 审核两段思路，但输入换成了任务一产出的
资产 JSON（中文场景描述 + 氛围 + 人物情绪 + 台词）加按场景对齐的关键帧。

生成 prompt 的任务标题与场景行格式供 `llm/mock.py` 识别。Judge 与开放评测
共用正文渲染和单标签评分请求。

图片按场景内联：场景文字块之后紧跟该场景的关键帧（每张前有一行图注），
让模型知道每张图属于哪个场景——这是"场景级视觉证据"能被模型引用的前提。
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import Character, Scene
from tagplatform.capabilities.prompts.mtg import (
    BATCH_FILM_GENERATION_RULES,
    BATCH_GENERATION_OUTPUT,
    BATCH_SCENE_GENERATION_RULES,
    FILM_GENERATION_TEMPLATE,
    SCENE_GENERATION_TEMPLATE,
)
from tagplatform.capabilities.prompts.open_review import (
    REVIEW_PROMPT, REVIEW_RETRY_HINT, WEB_MEME_REVIEW_PROMPT,
)
from tagplatform.services.tags.value_scoring import normalize_tag_kind

# 五个生成维度（键与 MovieTagGen 的 dimensions 对齐，值为中文展示名）
DIMENSIONS: dict[str, str] = {
    "style": "风格",
    "mood": "情绪",
    "theme": "主题",
    "narrative": "叙事",
    "character": "角色",
}

# 目录挂载粒度 → 提示词里的中文说明（只影响措辞，不参与校验）
_SCOPE_LABELS = {"content": "整片", "scene": "单场景", "character": "人物"}


def _scope_label(scope: str | None) -> str:
    """目录 scope 文本 → 提示词粒度标签。"""
    cleaned = (scope or "").strip()
    return _SCOPE_LABELS.get(cleaned, cleaned)

GENERATION_MARKER = "## 标签生成任务"


def encode_image(path: Path) -> str:
    """图片 → data URL（沿用资产生成链路的编码方式）。"""
    suffix = path.suffix.lower().lstrip(".") or "jpeg"
    return f"data:image/{suffix};base64,{base64.b64encode(path.read_bytes()).decode()}"


# 全部模态（默认口径）；`eval/ablation.py` 的 `MODALITIES` 用同一套名字
ALL_MODALITIES: frozenset[str] = frozenset({"video", "script", "dialogue"})


def _active(modalities) -> frozenset[str]:
    """None → 全开；否则只校验、不修正（拼错的名字必须当场报错）。"""
    if modalities is None:
        return ALL_MODALITIES
    names = frozenset(modalities)
    unknown = names - ALL_MODALITIES
    if unknown:
        raise ValueError(
            f"未知模态 {sorted(unknown)}，只支持 {sorted(ALL_MODALITIES)}")
    if not names:
        raise ValueError("至少要开启一种模态")
    return names


def render_content(content: ContentJSON, modalities=None) -> str:
    """按选中的剧本和台词渲染影片正文。场景 ID 为台词提供归属。"""
    active = _active(modalities)
    if not active.intersection(("script", "dialogue")):
        return ""
    film = ([_render_film_context(content, content.content.characters)]
            if "script" in active else [])
    return "\n".join([*film, *(render_scene(scene, active) for scene in content.content.scenes)])


def _render_film_context(content: ContentJSON, characters: list[Character]) -> str:
    """渲染片名、摘要和选定人物。场景内容由调用方按粒度附加。"""
    lines = [f"电影：《{content.asset.title}》",
             f"摘要：{content.content.summary}"]
    cast = [f"{ch.name}（{ch.description}）" if ch.description else ch.name
            for ch in characters]
    if cast:
        lines.append("人物：" + "、".join(cast))
    return "\n".join(lines)


def _scene_cast(content: ContentJSON, scene: Scene) -> list[Character]:
    """用出场关系、说话人及人物情绪定位本场相关人物，兼容名称和别名。"""
    references = set(scene.character_ids)
    for dialogue in scene.dialogues:
        references.update((dialogue.speaker_id, dialogue.speaker_name, dialogue.speaker))
    for emotion in scene.character_emotions:
        references.update((emotion.character_id, emotion.character))
    names = {name.strip().casefold() for name in references if name and name.strip()}
    return [
        character for character in content.content.characters
        if any(name.strip().casefold() in names
               for name in (character.character_id, character.name, *character.aliases))
    ]


def render_scene(scene: Scene, active: frozenset[str]) -> str:
    """只渲染该场材料。无剧本文本时保留场景标识供证据引用。"""
    if not active.intersection(("script", "dialogue")):
        return f"场景 ID：{scene.scene_id}"
    header = f"- {scene.scene_id} [{scene.time_range.start_ms}-{scene.time_range.end_ms}]"
    lines = [header]
    if "script" in active:
        lines[0] = f"{header} {scene.description}"
        if scene.emotions:
            lines.append("  氛围：" + "、".join(scene.emotions))
        emotions = [f"{ce.character}（{ce.emotion}）"
                    for ce in scene.character_emotions]
        if not emotions:
            seen: set[str] = set()
            for dialogue in scene.dialogues:
                tone = dialogue.emotion.text_emotion if dialogue.emotion else None
                speaker = dialogue.speaker_name or dialogue.speaker
                if tone and speaker and speaker not in seen:
                    seen.add(speaker)
                    emotions.append(f"{speaker}（{tone}）")
        if emotions:
            lines.append("  人物情绪：" + "、".join(emotions))
        if scene.location:
            lines.append(f"  地点：{scene.location}")
        if scene.background_music:
            lines.append(f"  音乐：{scene.background_music}")
    if "dialogue" in active:
        for dialogue in scene.dialogues:
            tone = (f"（{dialogue.emotion.text_emotion}）"
                    if dialogue.emotion and dialogue.emotion.text_emotion else "")
            lines.append(f"  台词：{dialogue.speaker}{tone}：{dialogue.text}")
    return "\n".join(lines)


def _split_generation_template(scope: str) -> tuple[str, str]:
    """按 `{keyframes}` 切分整块生成模板 → (内容头模板, 尾部指令模板)。"""
    template = SCENE_GENERATION_TEMPLATE if scope == "scene" else FILM_GENERATION_TEMPLATE
    head, tail = template.split("\n{keyframes}\n", 1)
    return head, tail


def _strip_section(text: str, start_marker: str, end_marker: str) -> str:
    """移除整块模板中某段可选章节（从 start_marker 到 end_marker 之前）。"""
    start = text.index(start_marker)
    end = text.index(end_marker, start)
    return text[:start] + text[end:]


def _library_hint_section(names: list[str]) -> str:
    """从 FILM_GENERATION_TEMPLATE 提取并填充库内已有标签提示块。"""
    _, tail = _split_generation_template("film")
    end = tail.index("\n\n## 目标目录\n")
    section = tail[:end]
    listing = "\n".join(f"- {name}" for name in names)
    return section.replace("{library_hint}", listing)


def _generation_tail(scope: str, max_tags: int | str,
                     target_directory: str | None = None) -> str:
    """从完整生成模板渲染目标目录与要求段（不含库内提示，库内提示独立前置）。"""
    _, tail = _split_generation_template(scope)
    if scope != "scene":
        tail = _strip_section(tail, "## 库里已有的标签\n", "## 目标目录\n")
    if target_directory is None:
        tail = _strip_section(tail, "## 目标目录\n", "## 要求\n")
    else:
        tail = tail.replace("{target_directory}", target_directory)
    return tail.replace("{max_tags}", str(max_tags))


def build_scene_generation_messages(scene: Scene, frames: tuple[Path, ...], *,
                                    content: ContentJSON, max_tags: int,
                                    modalities=None) -> list[dict]:
    active = _active(modalities)
    body = render_scene(scene, active)
    if "script" in active:
        context = _render_film_context(content, _scene_cast(content, scene))
        body = ("### 影片背景（用于理解人物和剧情）\n" + context
                + "\n\n### 当前场景（标签证据）\n" + body)
    return _generation_messages(
        body,
        _scene_frame_parts(scene, frames) if "video" in active else [],
        None, scope="scene", max_tags=max_tags,
    )


def build_scene_batch_messages(scenes, frames_by_scene, *, content: ContentJSON,
                               max_tags: int, modalities=None) -> list[dict]:
    active = _active(modalities)
    body = ""
    if "script" in active:
        cast = {id(character) for scene in scenes for character in _scene_cast(content, scene)}
        characters = [character for character in content.content.characters if id(character) in cast]
        body = "### 影片背景（用于理解人物和剧情）\n" + _render_film_context(content, characters)
    parts = []
    for scene in scenes:
        parts.append({"type": "text", "text": "### 场景材料\n" + render_scene(scene, active)})
        if "video" in active:
            parts.extend(_scene_frame_parts(scene, frames_by_scene.get(scene.scene_id, ())))
    return _generation_messages(body, parts, None, scope="scene", max_tags=max_tags)


def build_generation_messages(content: ContentJSON,
                              frames_by_scene: dict[str, tuple[Path, ...]], *,
                              max_tags: int = 15,
                              scene_tags: dict[str, list[dict]] | None = None,
                              library_hint: list[str] | None = None,
                              modalities=None) -> list[dict]:
    """影片级生成请求，给出按片序排列的每场候选（包括无候选的场景）。"""
    active = _active(modalities)
    scene_tags = scene_tags or {}
    per_scene = []
    for scene in content.content.scenes:
        per_scene.append({
            "scene_id": scene.scene_id,
            "tags": [
                {key: item[key] for key in ("tag", "dir", "reason", "desc") if key in item}
                for item in scene_tags.get(scene.scene_id, [])
            ],
        })
    frame_parts = film_frame_parts(content, frames_by_scene) if "video" in active else []
    body = render_content(content, active)
    body += "\n\n## 第一轮逐场候选\n" + json.dumps(per_scene, ensure_ascii=False, indent=2)
    return _generation_messages(body, frame_parts, library_hint,
                                scope="film", max_tags=max_tags)


def _scene_frame_parts(scene: Scene, frames: tuple[Path, ...]) -> list[dict]:
    return [
        part
        for order, frame in enumerate(frames, 1)
        for part in keyframe_parts(scene.scene_id, order, len(frames), encode_image(frame))
    ]


def film_frame_parts(content: ContentJSON, frames_by_scene: dict[str, tuple[Path, ...]]) -> list[dict]:
    """按影片中的场景顺序装入已选关键帧。"""
    return [part for scene in content.content.scenes
            for part in _scene_frame_parts(scene, frames_by_scene.get(scene.scene_id, ()))]


def keyframe_parts(scene_id: str, order: int | str, total: int | str,
                   image_url: str) -> list[dict]:
    return [
        {"type": "text", "text": f"〔关键帧〕{scene_id} 第 {order}/{total} 张"},
        {"type": "image_url", "image_url": {"url": image_url}},
    ]


def scoring_scene_ids(content: ContentJSON, modalities, frame_parts: list[dict] | None) -> set[str]:
    """返回实际有选中模态材料的场景 ID。"""
    active = _active(modalities)
    if "script" in active:
        return {scene.scene_id for scene in content.content.scenes}
    framed = {
        part["text"].removeprefix("〔关键帧〕").rsplit(" 第 ", 1)[0]
        for part in frame_parts or []
        if part.get("type") == "text" and part["text"].startswith("〔关键帧〕")
    } if "video" in active else set()
    return {
        scene.scene_id for scene in content.content.scenes
        if scene.scene_id in framed or ("dialogue" in active and scene.dialogues)
    }


def _generation_messages(body: str, frame_parts: list[dict],
                         library_hint: list[str] | None, *, scope: str,
                         max_tags: int | str) -> list[dict]:
    head_tpl, _ = _split_generation_template(scope)
    parts: list[dict] = [{
        "type": "text",
        "text": head_tpl.replace("{content}", body),
    }, *frame_parts]
    if library_hint:
        parts.append({"type": "text", "text": _library_hint_section(library_hint)})
    parts.append({"type": "text", "text": _generation_tail(scope, max_tags)})
    return [{"role": "user", "content": parts}]


def target_generation_directory(messages: list[dict], directory: dict, *,
                                scope: str, max_tags: int | str) -> list[dict]:
    """绑定单目录，复用已经渲染好的影片材料、关键帧和库内提示。"""
    lines = [f"路径：{directory['path']}"]
    if scope == "film" and directory.get("scope"):
        lines.append(f"适用范围：{_scope_label(directory['scope'])}")
    definition = " ".join((directory.get("description") or "").split())
    if definition:
        lines.append(f"定义：{definition}")
    tail = _generation_tail(scope, max_tags, target_directory="\n".join(lines))
    message = messages[0]
    return [{**message, "content": [
        *message["content"][:-1],
        {"type": "text", "text": tail},
    ]}]


def target_generation_batch(messages: list[dict], directories, *,
                            scope: str, max_tags: int) -> list[dict]:
    """用目录 ID 和证据场景 ID 为每条合批候选标记归属。"""
    lines = []
    for directory in directories:
        lines.append(f"- ID：{directory['dir_id']}｜路径：{directory['path']}｜"
                     f"适用范围：{_scope_label(directory.get('scope'))}｜"
                     f"定义：{' '.join((directory.get('description') or '').split())}")
    is_scene = scope == "scene"
    rules = BATCH_SCENE_GENERATION_RULES if is_scene else BATCH_FILM_GENERATION_RULES
    output = BATCH_GENERATION_OUTPUT.format(
        unit="个场景与目录的组合" if is_scene else "个目录", max_tags=max_tags,
        scene_rule="逐场标签只填一个场景 ID" if is_scene else "全片标签至少填两个不同场景 ID",
        scene_example='["场景 ID"]' if is_scene else '["场景 ID 1","场景 ID 2"]',
    )
    message = messages[0]
    tail = "## 目标目录\n" + "\n".join(lines) + "\n\n## 要求\n" + rules + "\n" + output
    return [{**message, "content": [*message["content"][:-1], {"type": "text", "text": tail}]}]


def build_generation_template(scope: str) -> dict:
    if scope == "scene":
        body = ("### 影片背景（用于理解人物和剧情）\n"
                "{{影片标题、摘要及当前场景相关人物介绍}}\n\n"
                "### 当前场景（标签证据）\n"
                "{{当前场景 ID、时间、描述、氛围、人物情绪、地点、音乐及台词}}")
        hints = None
    else:
        body = ("{{影片标题、摘要、完整人物表和按片序排列的场景文本及台词}}\n\n"
                "## 第一轮逐场候选\n"
                "{{每场的 scene_id 和 tags，候选含 tag、dir、reason、desc}}")
        hints = ["{{召回的库内标签名，每个词一行}}"]
    frames = keyframe_parts("{{场景 ID}}", "{{帧序号}}", "{{该场景帧数}}",
                          "{{关键帧的完整 data URL}}")
    directory = {"dir_id": "{{目录 ID}}", "path": "{{目录全路径}}",
                 "scope": "{{目录适用粒度}}", "description": "{{目录定义}}"}
    budget = "{{本次请求候选上限}}"
    messages = _generation_messages(body, frames, hints, scope=scope, max_tags=budget)
    return {"messages": target_generation_directory(
        messages, directory, scope=scope, max_tags=budget)}


def open_scoring_label(label_id: str, *, name: str | None, desc: str | None,
                       level: str | None, target_type: str | None,
                       dir_path: str | None, dir_description: str | None,
                       scene_ids: list[str] | None, source_reason: str | None = None,
                       web_meme: dict | None = None) -> dict:
    """构造 Judge 与开放评测的统一标签输入。"""
    return {
        "id": label_id,
        "name": name,
        "desc": desc,
        "level": level,
        "target_type": normalize_tag_kind(target_type or ("scene" if level == "scene" else "content")),
        "dir_path": dir_path,
        "dir_description": dir_description,
        "scene_ids": scene_ids or [],
        "source_reason": source_reason,
        **({"web_meme": web_meme} if web_meme is not None else {}),
    }


def build_open_scoring_messages(film_text: str, labels: list[dict], *,
                                frame_parts: list[dict] | None = None,
                                retry: bool = False,
                                web_meme_film_title: str | None = None) -> list[dict]:
    label_text = ("\n\n## 待评估标签\n" + json.dumps(labels, ensure_ascii=False)
                  + (REVIEW_RETRY_HINT if retry else ""))
    system = REVIEW_PROMPT
    if web_meme_film_title is not None:
        system = WEB_MEME_REVIEW_PROMPT
        title = json.dumps(web_meme_film_title, ensure_ascii=False)
        film_text = f"## 片卡上可见的片名\n{title}\n\n## 仅供第二步核验的影片材料\n{film_text}"
    user: str | list[dict] = film_text + label_text
    if frame_parts:
        user = [
            *([{"type": "text", "text": film_text}] if film_text else []),
            *frame_parts,
            {"type": "text", "text": label_text},
        ]
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
