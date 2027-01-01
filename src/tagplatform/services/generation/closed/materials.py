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
fastapi/sqlalchemy（分层约束同 scorer/mock）。渲染原语（限额常量
MAX_CAST_LINES/MAX_DIALOGUE_LINES/MAX_AUDIO_EVENTS 与头部/场景块/台词/
角色行原语）已下沉 services/content/materials.py（开放二期 closed/open
共享，spec §12.1 拍板 1），本模块 import 复用并在其上组装九个公开材料
函数——签名与渲染输出零变化。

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
（表序保持，producer 场景池挂载同口径）：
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

from tagplatform.schemas.content import Character, Scene
from tagplatform.services.content.materials import (
    _character_emotion_lines, _character_head_lines, _character_scenes,
    _header_lines, _render_material, _scene_audio_lines, _scene_desc_lines,
    _scene_dialogue_lines, _scene_head)
from tagplatform.services.generation.assemble import _modalities_or_full
from tagplatform.services.generation.base import GenerationSpec

__all__ = ["character_desc_material", "character_dialogue_material",
           "character_relevance_material", "content_desc_material",
           "content_dialogue_material", "content_relevance_material",
           "scene_desc_material", "scene_dialogue_material",
           "scene_relevance_material"]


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
    for scene in _character_scenes(spec.content, character):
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
              for scene in _character_scenes(spec.content, character)]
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
              for scene in _character_scenes(spec.content, character)]
    return _render_material(_character_head_lines(spec.content, character),
                            blocks, section_title="目标角色出场场景台词：")
