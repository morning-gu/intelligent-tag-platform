"""影片本体材料纯函数渲染层（closed scorer 各腿材料，spec §3.1/§5/§6）。

只描述影片本身（标题、梗概、人物、场景、场景字段），不含任务指令或
候选信息（spec §3.1 影片材料与任务上下文分离）；由 Task 5 起闭环
relevance / evidence 各腿统一从本层取材料（场景级/角色级形态按 spec
§7/§8 在后续任务扩展）。

渲染语法（钉死，spec §5/§6）：
- 头部：`影片标题：《{title}》` + `剧情梗概：{summary}` +（有具名角色时）
  `人物列表：` + 最多 8 条 `- {name}：{description}`（description 空 →
  `- {name}`）；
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
"""

from __future__ import annotations

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import Dialogue, Scene
from tagplatform.services.generation.assemble import (
    _MAX_CAST_LINES, _MAX_DIALOGUE_LINES, _modalities_or_full)
from tagplatform.services.generation.base import GenerationSpec

__all__ = ["content_desc_material", "content_dialogue_material",
           "content_relevance_material"]


def _header_lines(content: ContentJSON) -> list[str]:
    """公共头：影片标题 + 剧情梗概 +（有具名角色时）人物列表 bullets。

    人物列表最多 `_MAX_CAST_LINES`（=8，assemble 既有口径）条；角色
    description 空省冒号段；无具名角色不输出 `人物列表：` 标题行（§4.3）。
    """
    lines = [f"影片标题：《{content.asset.title}》",
             f"剧情梗概：{content.content.summary}"]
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

    空字段整行省略（§4.3）；氛围多值 `、` 连接。内容级三腿的描述性
    字段全集（背景音乐/音频事件/人物情绪不进内容级，字段矩阵 §4.1）。
    """
    lines: list[str] = []
    if scene.description:
        lines.append(f"  场景描述：{scene.description}")
    if scene.emotions:
        lines.append("  氛围：" + "、".join(scene.emotions))
    if scene.location:
        lines.append(f"  地点：{scene.location}")
    return lines


def _scene_dialogue_lines(scene: Scene) -> list[str]:
    """台词节：`台词：` 标题 + 最多 `_MAX_DIALOGUE_LINES` 条 bullet。

    无台词返回空列表——空节不输出标题（§4.3）。节内恒为 cap3，与档位
    无关（档位只决定节的有无，由调用方控制）。
    """
    if not scene.dialogues:
        return []
    return ["  台词："] + [
        f"  - {_dialogue_line(dialogue)}"
        for dialogue in scene.dialogues[:_MAX_DIALOGUE_LINES]]


def _render_material(content: ContentJSON,
                     scene_blocks: list[list[str]]) -> str:
    """头 + 空行 + `场景列表：` 节 + 场景块（块间空行）→ 单字符串。

    无场景块时不输出 `场景列表：` 节（空节不输出标题，Review Focus 2
    的节级口径）；输出无尾随换行。
    """
    lines = list(_header_lines(content))
    if scene_blocks:
        lines.append("")
        lines.append("场景列表：")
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
    return _render_material(spec.content, blocks)


def content_desc_material(spec: GenerationSpec) -> str:
    """内容级描述证据材料：头 + 全场景块（仅场景描述/氛围/地点）。

    无台词/人物情绪/背景音乐/音频事件/时间范围——desc 证据腿只看描述
    性字段（spec §6.2）。
    """
    blocks = [[_scene_head(scene)] + _scene_desc_lines(scene)
              for scene in spec.content.content.scenes]
    return _render_material(spec.content, blocks)


def content_dialogue_material(spec: GenerationSpec) -> str:
    """内容级台词证据材料：头 + 全场景块（仅 scene_id + 台词 cap3）。

    台词不随输入档位（dialogue 证据腿即台词模态，恒渲染，spec §4.4）；
    场景块不掺场景描述/氛围/地点（台词模态独立性，spec §6.3）。
    """
    blocks = [[_scene_head(scene)] + _scene_dialogue_lines(scene)
              for scene in spec.content.content.scenes]
    return _render_material(spec.content, blocks)
