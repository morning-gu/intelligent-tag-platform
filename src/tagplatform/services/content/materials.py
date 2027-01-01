"""影片本体材料渲染原语（closed/open 共享，spec §5/§12）。

开放侧二期拍板 1（spec §12.1）：渲染原语从 closed/materials.py 下沉本
模块——content 为下层，闭环九腿（closed/materials.py 组装公开材料函数）
与开放侧二期材料（统一格式，spec §12.2）共用同一原语，渲染语法逐字
一致（spec §5：字段顺序、空值整行省略、空节不输出标题、块间空行）。

分层红线：本模块不得 import services/generation/**（含 closed/**，content
不反向依赖上层）；纯函数渲染层——无 LLM、DB、settings 依赖，不得
import fastapi/sqlalchemy（分层约束同 closed/materials）。

限额常量（closed/assemble 原口径上移，值逐字不变）：
- `MAX_CAST_LINES = 8`：人物列表 bullets 上限（`_header_lines`）；
- `MAX_DIALOGUE_LINES = 3`：`_scene_dialogue_lines` 默认台词 cap；
- `MAX_AUDIO_EVENTS = 2`：音频事件 `、` 连接单行上限（`_scene_audio_lines`）。

原语一览：
- `_title_summary_lines(content)` / `_header_lines(content)` /
  `_character_head_lines(content, character)`：三级材料公共头；
- `_scene_head(scene)` / `_scene_desc_lines(scene)` /
  `_scene_audio_lines(scene)` / `_scene_dialogue_lines(scene, *, limit)` /
  `_dialogue_line(dialogue)`：场景块行原语；
- `_target_character_line(character)` / `_character_scenes(content,
  character)` / `_character_emotion_lines(scene, character)`：角色级原语
  （出场判定 = scene.character_ids 含 character_id，表序保持）；
- `_render_material(head_lines, scene_blocks, *, section_title)`：头行 +
  空行 + 节标题 + 场景块拼装（输出无尾随换行）。

开放侧统一材料函数（Task 3，spec §12.2 字段矩阵——Task 4/5/6 消费面）：
- `scene_block(scene, modalities, *, audio=True)`：单场景块文本（无头
  无节标题）；
- `stage2_material(content, modalities)`：stage2 全片材料（audio=False）；
- `stage1_chunk_material(content, scenes, modalities)`：stage1 chunk
  材料（audio=True）；
- `character_material(content, character, modalities)`：角色级材料
  （恒单角色——spec §12.1 拍板 8，多角色 union 形态不存在）。

模态门控（Global Constraints）：`modalities=None` = 全量；
`script` → 描述性/音频字段与人物情绪、`dialogue` → 台词、`video` → 帧
（帧由调用方组装 parts，本模块不渲染）；开放台词一律不限量（无 cap3）。
None → 全模态集合的语义同 closed `assemble._modalities_or_full`，但
content 层不得 import services/generation/**——就地实现。
"""

from __future__ import annotations

from collections.abc import Sequence

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import Character, Dialogue, Scene

# 限额常量（closed/assemble 原口径上移，值逐字不变；assemble 与
# closed/materials 改为从本模块 import）
MAX_AUDIO_EVENTS = 2
MAX_CAST_LINES = 8
MAX_DIALOGUE_LINES = 3


def _title_summary_lines(content: ContentJSON) -> list[str]:
    """头部前两行：影片标题 + 剧情梗概（三级材料公共）。"""
    return [f"影片标题：《{content.asset.title}》",
            f"剧情梗概：{content.content.summary}"]


def _header_lines(content: ContentJSON, *,
                  limit: int | None = MAX_CAST_LINES) -> list[str]:
    """内容级/场景级公共头：影片标题 + 剧情梗概 +（有具名角色时）人物
    列表 bullets。

    人物列表最多 `limit` 条（缺省 `MAX_CAST_LINES`=8，闭环材料口径）；
    开放材料传 `limit=None` 取全部具名角色（与开放改造前一致——带图
    请求的材料文本量偏少时模型容易直接输出空对象）；角色 description
    空省冒号段；无具名角色不输出 `人物列表：` 标题行（§4.3）。角色级
    材料不走本头（无人物列表，字段矩阵 §4.1），走 `_character_head_lines`。
    """
    lines = _title_summary_lines(content)
    cast = [ch for ch in content.content.characters if ch.name]
    if cast:
        lines.append("人物列表：")
        lines.extend(
            f"- {ch.name}：{ch.description}" if ch.description
            else f"- {ch.name}"
            for ch in (cast if limit is None else cast[:limit]))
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

    空值判定用字段原值真值（不做 strip）：纯空白（如 description="  "）
    视为非空 → 该行仍渲染、值原样——closed 共用原语的原口径，行为不改
    （T6 评审留观，test_content_materials 钉断言防漂移）。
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
                          limit: int | None = MAX_DIALOGUE_LINES) -> list[str]:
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
    不渲染）；音频事件最多 `MAX_AUDIO_EVENTS` 条、`、` 连接为单行；
    空字段整行省略。
    """
    lines: list[str] = []
    if scene.background_music:
        lines.append(f"  背景音乐：{scene.background_music}")
    if scene.audio_events:
        descriptions = [event.description
                        for event in scene.audio_events[:MAX_AUDIO_EVENTS]]
        lines.append("  音频事件：" + "、".join(descriptions))
    return lines


def _target_character_line(character: Character) -> str:
    """目标角色行 `- {name}：{description}，别名：{、连接 aliases}`。

    description/aliases 各自空则省对应段（空值省略 §4.3）；别名 `、`
    连接（spec §8.2 逐字款式）；角色级材料以该单行替代
    人物列表（字段矩阵 §4.1，不受 `MAX_CAST_LINES` 约束）。
    """
    line = f"- {character.name}"
    if character.description:
        line += f"：{character.description}"
    if character.aliases:
        line += f"，别名：{'、'.join(character.aliases)}"
    return line


def _character_scenes(content: ContentJSON, character: Character) -> list[Scene]:
    """角色出场场景列表：scene.character_ids 含 character.character_id
    （表序保持，producer 场景池挂载同口径）。"""
    return [scene for scene in content.content.scenes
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

    无场景块时不输出节标题（空节不输出标题——closed/open 共用原语的
    节级口径，两端测试分别锁定）；输出无尾随换行。头行由调用方给：
    内容级/场景级传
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


# ---- 开放侧统一材料函数（spec §12.2 字段矩阵，Task 4/5/6 消费面） ----

# 开放全量模态集合（None = 全量；开放模态名，spec §12.2）
_OPEN_FULL_MODALITIES = frozenset(("script", "dialogue", "video"))


def _full_modalities(modalities: frozenset[str] | None) -> frozenset[str]:
    """开放模态档位 None = 全量（script/dialogue/video）。

    None → 全模态集合的语义同 closed `assemble._modalities_or_full`，但
    content 层不得 import services/generation/**（分层红线）——就地实现；
    集合用开放模态名（spec §12.2：script → 描述性/音频字段与人物情绪、
    dialogue → 台词、video → 帧——帧由调用方组装 parts，本模块不渲染）。
    """
    return modalities if modalities is not None else _OPEN_FULL_MODALITIES


def _scene_block_lines(scene: Scene, modalities: frozenset[str] | None, *,
                       audio: bool = True) -> list[str]:
    """开放场景块行（字段矩阵 §4.1/§12.2）：`- scene_id：` + script 门控
    描述性字段与音频行（audio=False 略音频行——背景音乐/音频事件不进
    stage2 全片材料）+ dialogue 门控台词节（开放台词一律不限量）；
    无人物情绪（人物情绪仅角色级材料渲染）。"""
    mods = _full_modalities(modalities)
    lines = [_scene_head(scene)]
    if "script" in mods:
        lines += _scene_desc_lines(scene)
        if audio:
            lines += _scene_audio_lines(scene)
    if "dialogue" in mods:
        lines += _scene_dialogue_lines(scene, limit=None)
    return lines


def scene_block(scene: Scene, modalities: frozenset[str] | None, *,
                audio: bool = True) -> str:
    """单场景块文本（无头无节标题）：开放 stage1 chunk 块与 orchestration
    场景展示、评审 scene 侧 scene_texts 的块源（Task 4/6 消费）。"""
    return "\n".join(_scene_block_lines(scene, modalities, audio=audio))


def stage2_material(content: ContentJSON,
                    modalities: frozenset[str] | None) -> str:
    """开放 stage2 全片材料（spec §6.5/§12.2）：统一头（人物列表取全部
    具名角色）+ `场景列表：` + 全场景块（audio=False——背景音乐/音频
    事件不进内容级材料）；台词不限量；零场景无节标题（空节不输出标题）。"""
    blocks = [_scene_block_lines(scene, modalities, audio=False)
              for scene in content.content.scenes]
    return _render_material(_header_lines(content, limit=None), blocks)


def stage1_chunk_material(content: ContentJSON, scenes: Sequence[Scene],
                          modalities: frozenset[str] | None) -> str:
    """开放 stage1 chunk 材料（spec §7.5/§12.1 拍板 2）：统一头（人物
    列表取全部具名角色）+ `场景列表：` + chunk 场景块（audio=True——
    场景级含背景音乐/音频事件）；台词不限量；scenes 为空则无节标题
    （空节不输出标题）。"""
    blocks = [_scene_block_lines(scene, modalities, audio=True)
              for scene in scenes]
    return _render_material(_header_lines(content, limit=None), blocks)


def character_material(content: ContentJSON, character: Character,
                       modalities: frozenset[str] | None) -> str:
    """开放角色级材料（恒单角色——spec §12.1 拍板 8，评审/生成两路均以
    单角色调用，多角色 union 形态不存在）：角色级头（标题+梗概+
    `目标角色：` 单行，无人物列表）+ `出场场景：` 节 + 出场场景块
    （script 门控描述字段与目标角色情绪、dialogue 门控台词不限量、不按
    说话人过滤）；出场场景为空时节整体省略（空节不输出标题），
    `目标角色：` 节恒输出。"""
    mods = _full_modalities(modalities)
    blocks = []
    for scene in _character_scenes(content, character):
        block = [_scene_head(scene)]
        if "script" in mods:
            block += (_scene_desc_lines(scene)
                      + _character_emotion_lines(scene, character))
        if "dialogue" in mods:
            block += _scene_dialogue_lines(scene, limit=None)
        blocks.append(block)
    return _render_material(_character_head_lines(content, character),
                            blocks, section_title="出场场景：")
