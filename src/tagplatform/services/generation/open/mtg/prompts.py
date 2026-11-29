"""开放式生成的提示词：内容渲染、场景与影片生成、judge 统一条目表评测请求。

移植自 MovieTagGen 的 04 生成 / 06 审核两段思路，但输入换成了任务一产出的
资产 JSON（中文场景描述 + 氛围 + 人物情绪 + 台词）加按场景对齐的关键帧。

与 `llm/mock.py` 咬合的契约（测试与 mock 路径靠它识别分支）：
- 生成 prompt 含标志串 `## 标签生成任务`；
- 评测请求（judge 与开放评审共用统一 builder）为单条 user 消息，header
  起始串「## 标签质量评估」（mock 分流按首消息 startswith 识别），
  条目表节分隔串 `\n\n## 待评估条目\n` 后跟条目表 JSON 数组；
- 场景行统一为 `- {scene_id} [{start_ms}-{end_ms}] {description}`（与
  `services/generation/assemble._render_content_text` 同形，Mock 的
  `_SCENE_LINE_RE` 直接可解析）。

图片按场景内联：场景文字块之后紧跟该场景的关键帧（每张前有一行图注），
让模型知道每张图属于哪个场景——这是"场景级视觉证据"能被模型引用的前提。
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import Character, Scene
from tagplatform.capabilities.prompts._evaluation import VERDICT_TEMPLATE
from tagplatform.capabilities.prompts.mtg import (
    FILM_GENERATION_TEMPLATE,
    SCENE_GENERATION_TEMPLATE,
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

# 生成模板与统一评测请求模板驻留于 capabilities/prompts（本模块 import 消费）。

# prompt 内明细上限（控制 token；资产本身已按场景裁剪过台词）
_MAX_CAST = 8
_MAX_SCENE_DESC = 240
_MAX_SUMMARY = 600
# 台词不设上限：资产侧已按 asset_dialogue_limit 控量（8 条/场景），这里全用——
# 台词是情绪与主题最直接的证据，按条数筛掉的往往正是关键那句。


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


def render_content(content: ContentJSON, modalities=None, *, full_cast: bool = False) -> str:
    """资产 → 内容文本；`modalities` 控制 script / dialogue 两段是否出现。

    - 关掉 `script`：整段资产文本都不给（摘要/人物/场景行/氛围/情绪/地点/
      音乐全部属于“文字剧本”通道；只留“台词”没有场景上下文，模型分不清
      哪句属于哪场）；
    - 关掉 `dialogue`：逐行滤掉 `台词：` 开头的行（与 judge 侧
      `_render_judge_content` 的滤法同形）；
    - `video` 不在这里处理——关键帧在 `build_generation_messages` 里内联。

    默认（`modalities=None`）等价全模态，行为与旧版逐字一致。
    """
    active = _active(modalities)
    if "script" not in active:
        return ""
    characters = content.content.characters
    if not full_cast:
        characters = characters[:_MAX_CAST]
    return "\n".join([
        _render_film_context(content, characters),
        *(render_scene(scene, active) for scene in content.content.scenes),
    ])


def _render_film_context(content: ContentJSON, characters: list[Character]) -> str:
    """渲染片名、摘要和选定人物。场景内容由调用方按粒度附加。"""
    lines = [f"电影：《{content.asset.title}》",
             f"摘要：{content.content.summary[:_MAX_SUMMARY]}"]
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
    if "script" in active:
        desc = scene.description[:_MAX_SCENE_DESC]
        lines = [f"- {scene.scene_id}"
                 f" [{scene.time_range.start_ms}-{scene.time_range.end_ms}] {desc}"]
        if scene.emotions:
            lines.append("  氛围：" + "、".join(scene.emotions))
        emotions = [f"{ce.character}（{ce.emotion}）"
                    for ce in scene.character_emotions[:6]]
        if not emotions:
            seen: set[str] = set()
            for dialogue in scene.dialogues:
                tone = dialogue.emotion.text_emotion if dialogue.emotion else None
                speaker = dialogue.speaker_name or dialogue.speaker
                if tone and speaker and speaker not in seen:
                    seen.add(speaker)
                    emotions.append(f"{speaker}（{tone}）")
                if len(emotions) >= 6:
                    break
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
    return f"场景 ID：{scene.scene_id}"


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


def build_generation_messages(content: ContentJSON,
                              frames_by_scene: dict[str, tuple[Path, ...]], *,
                              max_tags: int = 15,
                              scene_tags: dict[str, list[dict]] | None = None,
                              library_hint: list[str] | None = None,
                              modalities=None) -> list[dict]:
    """影片级生成请求，给出按片序排列的每场候选（包括无候选的场景）。"""
    active = _active(modalities)
    scene_tags = scene_tags or {}
    frame_parts: list[dict] = []
    per_scene = []
    for scene in content.content.scenes:
        per_scene.append({
            "scene_id": scene.scene_id,
            "tags": [
                {key: item[key] for key in ("tag", "dir", "reason", "desc") if key in item}
                for item in scene_tags.get(scene.scene_id, [])
            ],
        })
        if "video" in active:
            frame_parts.extend(_scene_frame_parts(scene, frames_by_scene.get(scene.scene_id, ())))
    body = render_content(content, active, full_cast=True)
    body += "\n\n## 第一轮逐场候选\n" + json.dumps(per_scene, ensure_ascii=False, indent=2)
    return _generation_messages(body, frame_parts, library_hint,
                                scope="film", max_tags=max_tags)


def _scene_frame_parts(scene: Scene, frames: tuple[Path, ...]) -> list[dict]:
    return [
        part
        for order, frame in enumerate(frames, 1)
        for part in keyframe_parts(scene.scene_id, order, len(frames), encode_image(frame))
    ]


def keyframe_parts(scene_id: str, order: int | str, total: int | str,
                   image_url: str) -> list[dict]:
    return [
        {"type": "text", "text": f"〔关键帧〕{scene_id} 第 {order}/{total} 张"},
        {"type": "image_url", "image_url": {"url": image_url}},
    ]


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


# ---------------------------------------------------------------------------
# 统一条目表评测请求（复判 Task 3）：judge 与开放评审两侧同构的唯一 builder。
# 旧候选行渲染（build_judge_messages/candidate_line/judge_dir_block/
# _judge_output_example/render_judge_messages）随统一模板退役——生成侧依据
# （reason）不再进评测请求，目录信息改由条目字段内嵌。
# ---------------------------------------------------------------------------


def judge_entry_rows(candidates: list[dict], dirs: list[dict]) -> list[dict]:
    """judge 候选 payload → 统一条目表（与开放评审同构的条目视图）。

    每条候选投影为 8 字段条目（键族逐字，无 reason——生成侧依据不进评测
    请求）：
    - id：candidate_id，缺省回标签名（判决按 id 回配）；
    - name/desc：标签名与释义照传（desc 允许空字符串）；
    - level：取证层级，scope 映射 excerpt/scene→scene、其余→film；
    - target_type：标签种类，payload tag_kind 归一，缺失回落首个目录 scope
      （与 VerdictTarget 同一解析——提示词口径 = value 聚合权重口径）；
    - dir_path/dir_description：候选首个 dir_id 从 dirs 解析的目录路径与
      定义（多目录候选取首挂载；解析不到为 null）；
    - scene_ids：payload scenes（依据场景 id 列表）。
    """
    dir_index = {entry["dir_id"]: entry for entry in (dirs or [])}
    rows = []
    for candidate in candidates:
        dir_ids = candidate.get("dir_ids") or []
        first_dir = dir_index.get(dir_ids[0]) if dir_ids else None
        raw_kind = candidate.get("tag_kind") or (first_dir or {}).get("scope")
        rows.append({
            "id": candidate.get("candidate_id") or candidate["tag"],
            "name": candidate["tag"],
            "desc": candidate.get("desc") or "",
            "level": ("scene" if candidate.get("scope") in ("scene", "excerpt")
                      else "film"),
            "target_type": normalize_tag_kind(raw_kind),
            "dir_path": (first_dir or {}).get("path"),
            "dir_description": (first_dir or {}).get("description"),
            "scene_ids": list(candidate.get("scenes") or []),
        })
    return rows


def render_verdict_request(content_text: str, entries: list[dict]) -> list[dict]:
    """统一评测请求（judge 与开放评审共用）：单条 user 消息 = VERDICT_TEMPLATE
    填入影片内容与条目表 JSON（ensure_ascii=False）。

    占位符用 replace 填充——共享 criteria/输出规范含字面 JSON 花括号，
    str.format 会炸；header 起始串「## 标签质量评估」即 mock 分流标志。
    """
    return [{"role": "user", "content": VERDICT_TEMPLATE
             .replace("{content}", content_text)
             .replace("{entries}", json.dumps(entries, ensure_ascii=False))}]
