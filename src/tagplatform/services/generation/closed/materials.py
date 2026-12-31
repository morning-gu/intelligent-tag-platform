"""影片本体材料纯函数渲染层（closed scorer 各腿材料，spec §3.1/§5/§6）。

只描述影片本身（标题、梗概、人物、场景、场景字段），不含任务指令或
候选信息（spec §3.1 影片材料与任务上下文分离）；闭环 relevance /
evidence 各腿（内容级/场景级/角色级）统一从本层取材料。

渲染语法（钉死，spec §5/§6/§8）：
- 头部：`影片标题：《{title}》` + `剧情梗概：{summary}` +（有具名角色时）
  `人物列表：` + 最多 8 条 `- {name}：{description}`（description 空 →
  `- {name}`）；角色级材料无人物列表，以 `目标角色：` 节单行替代
  （`- {name}：{description}，别名：{、连接 aliases}`，不受 cap8 约束）；
- 节与块之间空行分隔；场景块：`- scene_id：{sid}` 行 + 两空格缩进字段行
  （`场景描述：`/`氛围：`（`、` 连接）/`地点：`/`背景音乐：`/`音频事件：`
  （最多 2 条、`、` 连接）/`人物情绪：` + `  - {name}：{emotion}` bullets/
  `台词：` + `  - {speaker}（{tone}）：{text}` bullets），空字段整行省略、
  空节不输出标题；speaker=`dialogue.speaker`、tone=
  `dialogue.emotion.text_emotion`；
- 时间范围一律不渲染（只作程序内部元数据，spec §4.3）。

分层红线：纯函数渲染层——无 LLM、DB、settings 依赖；不得 import
fastapi/sqlalchemy（分层约束同 scorer/mock）。

内容级三腿（本任务；字段矩阵 spec §4.1——人物情绪仅角色级、背景音乐/
音频事件仅场景级，内容级均不渲染）：
- content_relevance_material：头 + `场景列表：` + 全场景块（场景描述/
  氛围/地点 + 台词（输入档位 ∩ 每场景 3 条））；
- content_desc_material：头 + 全场景块（仅场景描述/氛围/地点）；
- content_dialogue_material：头 + 全场景块（仅 scene_id + 台词 cap3）。

场景级三腿（Task 2；`当前场景：` 节 + 单场景块，spec §7；字段矩阵
§4.1——背景音乐/音频事件仅场景级，人物情绪不进场景级）：
- scene_relevance_material：头 + 单场景块（场景描述/氛围/地点 +
  背景音乐/音频事件 + 台词（输入档位 ∩ 每场景 3 条））；
- scene_desc_material：头 + 单场景块（仅场景描述/氛围/地点/背景音乐/
  音频事件）——无台词；
- scene_dialogue_material：头 + 单场景块（仅 scene_id + 台词 cap3，
  不随档位）。

角色级三腿（Task 3；`目标角色：` 节替代人物列表，spec §8；字段矩阵
§4.1——出场场景全部台词/人物情绪仅目标角色，背景音乐/音频事件不进
角色级）。出场判定 = `scene.character_ids` 含 `character.character_id`
（表序保持，scorer.character_scenes 同口径）：
- character_relevance_material：目标角色头 + `出场场景：` 节 + 出场场景块
  （场景描述/氛围/地点 + 目标角色情绪（`ce.character` ∈ {name, *aliases}
  命中行、无记录省整行、不做台词情绪回推，§8.1 拍板）+ 全部台词（不按
  说话人过滤、不限量、不随档位））；
- character_desc_material：同上但无台词（desc 证据腿只看描述性字段）；
- character_dialogue_material：目标角色头 + `目标角色出场场景台词：` 节 +
  场景块仅 scene_id + 全部台词（台词模态独立性）。
出场场景为空时出场节整体省略（空节不输出标题）；`目标角色：` 节恒输出。
"""

from __future__ import annotations

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import Character, Dialogue, Scene
from tagplatform.services.generation.assemble import (
    _MAX_AUDIO_EVENTS, _MAX_CAST_LINES, _MAX_DIALOGUE_LINES,
    _modalities_or_full)
from tagplatform.services.generation.base import GenerationSpec

__all__ = ["character_desc_material", "character_dialogue_material",
           "character_relevance_material", "content_desc_material",
           "content_dialogue_material", "content_relevance_material",
           "scene_desc_material", "scene_dialogue_material",
           "scene_relevance_material"]


def _title_summary_lines(content: ContentJSON) -> list[str]:
    """头部前两行：影片标题 + 剧情梗概（三级材料公共）。"""
    return [f"影片标题：《{content.asset.title}》",
            f"剧情梗概：{content.content.summary}"]


def _header_lines(content: ContentJSON) -> list[str]:
    """内容级/场景级公共头：影片标题 + 剧情梗概 +（有具名角色时）人物
    列表 bullets。

    人物列表最多 `_MAX_CAST_LINES`（=8，assemble 既有口径）条；角色
    description 空省冒号段；无具名角色不输出 `人物列表：` 标题行（§4.3）。
    角色级材料不走本头（无人物列表，字段矩阵 §4.1），走
    `_character_head_lines`。
    """
    lines = _title_summary_lines(content)
    cast = [ch for ch in content.content.characters if ch.name]
    if cast:
        lines.append("人物列表：")
        lines.extend(
            f"- {ch.name}：{ch.description}" if ch.description
            else f"- {ch.name}"
            for ch in cast[:_MAX_CAST_LINES])
    return lines


def _dialogue_line(dialogue: Dialogue) -> str:
    """单条台词行 `{speaker}（{tone}）：{text}`（tone 空省括号段）。"""
    tone = ""
    if dialogue.emotion and dialogue.emotion.text_emotion:
        tone = f"（{dialogue.emotion.text_emotion}）"
    return f"{dialogue.speaker}{tone}：{dialogue.text}"


def _scene_head(scene: Scene) -> str:
    """场景块首行：scene_id 原样输出（模型 reason 引用锚点，§4.3）。"""
    return f"- scene_id：{scene.scene_id}"


def _scene_desc_lines(scene: Scene) -> list[str]:
    """场景描述性字段行（两空格缩进）：场景描述/氛围/地点。

    空字段整行省略（§4.3）；氛围多值 `、` 连接。内容级/角色级三腿共用
    的描述性字段全集（背景音乐/音频事件仅场景级、人物情绪仅角色级另接
    `_character_emotion_lines`，字段矩阵 §4.1）。
    """
    lines: list[str] = []
    if scene.description:
        lines.append(f"  场景描述：{scene.description}")
    if scene.emotions:
        lines.append("  氛围：" + "、".join(scene.emotions))
    if scene.location:
        lines.append(f"  地点：{scene.location}")
    return lines


def _scene_dialogue_lines(scene: Scene, *,
                          limit: int | None = _MAX_DIALOGUE_LINES) -> list[str]:
    """台词节：`台词：` 标题 + bullets（默认每场景 cap3；limit=None 不限量）。

    无台词返回空列表——空节不输出标题（§4.3）。内容级/场景级三腿用默认
    cap3（档位只决定节的有无，由调用方控制）；角色级 relevance/dialogue
    腿传 limit=None 渲染出场场景全部台词（不按说话人过滤、不限量，§8.1）。
    """
    if not scene.dialogues:
        return []
    dialogues = (scene.dialogues if limit is None
                 else scene.dialogues[:limit])
    return ["  台词："] + [
        f"  - {_dialogue_line(dialogue)}"
        for dialogue in dialogues]


def _scene_audio_lines(scene: Scene) -> list[str]:
    """场景音频字段行（两空格缩进）：背景音乐 + 音频事件单行。

    背景音乐/音频事件仅场景级材料使用（字段矩阵 §4.1，内容级/角色级
    不渲染）；音频事件最多 `_MAX_AUDIO_EVENTS` 条、`、` 连接为单行
    （assemble 同名上限口径）；空字段整行省略。
    """
    lines: list[str] = []
    if scene.background_music:
        lines.append(f"  背景音乐：{scene.background_music}")
    if scene.audio_events:
        descriptions = [event.description
                        for event in scene.audio_events[:_MAX_AUDIO_EVENTS]]
        lines.append("  音频事件：" + "、".join(descriptions))
    return lines


def _target_character_line(character: Character) -> str:
    """目标角色行 `- {name}：{description}，别名：{、连接 aliases}`。

    description/aliases 各自空则省对应段（空值省略 §4.3）；别名 `、`
    连接（scorer.character_line 同连接口径）；角色级材料以该单行替代
    人物列表（字段矩阵 §4.1，不受 `_MAX_CAST_LINES` 约束）。
    """
    line = f"- {character.name}"
    if character.description:
        line += f"：{character.description}"
    if character.aliases:
        line += f"，别名：{'、'.join(character.aliases)}"
    return line


def _character_scenes(spec: GenerationSpec, character: Character) -> list[Scene]:
    """角色出场场景列表：scene.character_ids 含 character.character_id
    （表序保持，scorer.character_scenes 同口径）。"""
    return [scene for scene in spec.content.content.scenes
            if character.character_id in (scene.character_ids or [])]


def _character_emotion_lines(scene: Scene, character: Character) -> list[str]:
    """目标角色情绪节：`人物情绪：` + `  - {ce.character}：{ce.emotion}`。

    仅取 scene.character_emotions 中 `ce.character` ∈ {name, *aliases} 的
    行（§8.1 拍板：人物情绪仅目标角色）；目标角色无记录返回空列表——
    整节省略、不做台词情绪回推；`ce.character` 原样渲染（别名命中行保持
    别名写法，不回写规范名）。
    """
    names = {character.name, *character.aliases}
    rows = [ce for ce in scene.character_emotions if ce.character in names]
    if not rows:
        return []
    return ["  人物情绪："] + [
        f"  - {ce.character}：{ce.emotion}" for ce in rows]


def _character_head_lines(content: ContentJSON,
                          character: Character) -> list[str]:
    """角色级材料头：影片标题 + 剧情梗概 + `目标角色：` 节单行。

    无人物列表（字段矩阵 §4.1：角色级以目标角色行替代）；`目标角色：`
    节恒输出——出场场景为空时材料退化为该头（空节规则只省出场节）。
    """
    return _title_summary_lines(content) + [
        "目标角色：", _target_character_line(character)]


def _render_material(head_lines: list[str],
                     scene_blocks: list[list[str]], *,
                     section_title: str = "场景列表：") -> str:
    """头行 + 空行 + 节标题 + 场景块（块间空行）→ 单字符串。

    无场景块时不输出节标题（空节不输出标题，Review Focus 2 的节级
    口径）；输出无尾随换行。头行由调用方给：内容级/场景级传
    `_header_lines(content)`，角色级传 `_character_head_lines(...)` 并配
    各自节标题（`出场场景：`/`目标角色出场场景台词：`，spec §7/§8）。
    """
    lines = list(head_lines)
    if scene_blocks:
        lines.append("")
        lines.append(section_title)
        for index, block in enumerate(scene_blocks):
            if index:
                lines.append("")
            lines.extend(block)
    return "\n".join(lines)


def content_relevance_material(spec: GenerationSpec) -> str:
    """内容级 relevance 材料：头 + 全场景块（描述字段 + 台词随档位）。

    台词 = 输入档位 ∩ 每场景 cap3（spec §4.4）：档位含 dialogue 才有
    台词节、节内恒最多 3 条；spec.input_modalities=None 为全量档（含
    台词）。人物情绪/背景音乐/音频事件/时间范围不进内容级材料。
    """
    modalities = _modalities_or_full(spec.input_modalities)
    blocks = []
    for scene in spec.content.content.scenes:
        block = [_scene_head(scene)] + _scene_desc_lines(scene)
        if "dialogue" in modalities:
            block += _scene_dialogue_lines(scene)
        blocks.append(block)
    return _render_material(_header_lines(spec.content), blocks)


def content_desc_material(spec: GenerationSpec) -> str:
    """内容级描述证据材料：头 + 全场景块（仅场景描述/氛围/地点）。

    无台词/人物情绪/背景音乐/音频事件/时间范围——desc 证据腿只看描述
    性字段（spec §6.2）。
    """
    blocks = [[_scene_head(scene)] + _scene_desc_lines(scene)
              for scene in spec.content.content.scenes]
    return _render_material(_header_lines(spec.content), blocks)


def content_dialogue_material(spec: GenerationSpec) -> str:
    """内容级台词证据材料：头 + 全场景块（仅 scene_id + 台词 cap3）。

    台词不随输入档位（dialogue 证据腿即台词模态，恒渲染，spec §4.4）；
    场景块不掺场景描述/氛围/地点（台词模态独立性，spec §6.3）。
    """
    blocks = [[_scene_head(scene)] + _scene_dialogue_lines(scene)
              for scene in spec.content.content.scenes]
    return _render_material(_header_lines(spec.content), blocks)


def scene_relevance_material(spec: GenerationSpec, scene: Scene) -> str:
    """场景级 relevance 材料：头 + `当前场景：` 节 + 单场景块。

    保留较完整的当前场景上下文（spec §7.1）：场景描述/氛围/地点 +
    背景音乐/音频事件（cap2 单行）+ 台词随输入档位 ∩ 每场景 3 条
    （spec.input_modalities=None 为全量档含台词）；无人物情绪（字段
    矩阵 §4.1）；时间范围不渲染。
    """
    modalities = _modalities_or_full(spec.input_modalities)
    block = ([_scene_head(scene)] + _scene_desc_lines(scene)
             + _scene_audio_lines(scene))
    if "dialogue" in modalities:
        block += _scene_dialogue_lines(scene)
    return _render_material(_header_lines(spec.content), [block],
                            section_title="当前场景：")


def scene_desc_material(spec: GenerationSpec, scene: Scene) -> str:
    """场景级描述证据材料：头 + `当前场景：` 节 + 单场景块（无台词）。

    场景描述/氛围/地点/背景音乐/音频事件——desc 证据腿只看描述性与
    音频字段，无台词/人物情绪（spec §7.2）；时间范围不渲染。
    """
    block = ([_scene_head(scene)] + _scene_desc_lines(scene)
             + _scene_audio_lines(scene))
    return _render_material(_header_lines(spec.content), [block],
                            section_title="当前场景：")


def scene_dialogue_material(spec: GenerationSpec, scene: Scene) -> str:
    """场景级台词证据材料：头 + `当前场景：` 节 + 单场景块。

    仅 scene_id + 台词 cap3（spec §7.3）：台词不随输入档位（dialogue
    证据腿即台词模态，恒渲染，spec §4.4）；不掺场景描述/氛围/地点/
    背景音乐/音频事件（台词模态独立性）。
    """
    block = [_scene_head(scene)] + _scene_dialogue_lines(scene)
    return _render_material(_header_lines(spec.content), [block],
                            section_title="当前场景：")


def character_relevance_material(spec: GenerationSpec,
                                 character: Character) -> str:
    """角色级 relevance 材料：目标角色头 + `出场场景：` 节 + 出场场景块。

    出场场景块 = 场景描述/氛围/地点 + 目标角色情绪（仅 `ce.character` ∈
    {name, *aliases} 行，无记录的场景省 `人物情绪：` 行、不做台词情绪
    回推，§8.1 拍板）+ 出场场景全部台词（不按说话人过滤、不限量——保留
    人物与其他角色的互动上下文，§4.2）。出场判定 = scene.character_ids
    含 character.character_id（表序保持）；背景音乐/音频事件不进角色级
    （字段矩阵 §4.1）；出场场景为空时 `出场场景：` 节整体省略（空节不
    输出标题）。
    """
    blocks = []
    for scene in _character_scenes(spec, character):
        blocks.append([_scene_head(scene)] + _scene_desc_lines(scene)
                      + _character_emotion_lines(scene, character)
                      + _scene_dialogue_lines(scene, limit=None))
    return _render_material(_character_head_lines(spec.content, character),
                            blocks, section_title="出场场景：")


def character_desc_material(spec: GenerationSpec,
                            character: Character) -> str:
    """角色级描述证据材料：目标角色头 + `出场场景：` 节 + 出场场景块。

    场景描述/氛围/地点/目标角色情绪——无台词（desc 证据腿只看描述性
    字段，spec §8.2）；无背景音乐/音频事件；人物情绪仅目标角色行、
    无记录省行不回推；出场场景为空时 `出场场景：` 节整体省略。
    """
    blocks = [[_scene_head(scene)] + _scene_desc_lines(scene)
              + _character_emotion_lines(scene, character)
              for scene in _character_scenes(spec, character)]
    return _render_material(_character_head_lines(spec.content, character),
                            blocks, section_title="出场场景：")


def character_dialogue_material(spec: GenerationSpec,
                                character: Character) -> str:
    """角色级台词证据材料：目标角色头 + `目标角色出场场景台词：` 节。

    场景块仅 scene_id + 出场场景全部台词（不按说话人过滤、不限量、不随
    输入档位，spec §8.3）；不掺场景描述/氛围/地点/人物情绪（台词模态
    独立性）；出场场景为空时节整体省略（空节不输出标题）。
    """
    blocks = [[_scene_head(scene)] + _scene_dialogue_lines(scene, limit=None)
              for scene in _character_scenes(spec, character)]
    return _render_material(_character_head_lines(spec.content, character),
                            blocks, section_title="目标角色出场场景台词：")
