"""services/content/materials.py（影片本体材料渲染原语）下沉测试。

开放侧二期 Task 2（spec §12.1 拍板 1：原语下沉，content 为下层）：闭环
九腿行为本体由 tests/test_closed_materials.py 逐字节锁定（本任务零行为
变化）；本文件锁定下沉面——
- import 面：12 个渲染原语 + 3 个限额常量可从 content.materials 导入
  （Task 3-6 开放材料函数的消费契约）；
- 常量值逐字不变（closed/assemble 原口径上移：2/8/3）；
- `_character_scenes` 首参为 content（GenerationSpec → ContentJSON 的
  唯一签名改动，出场判定与表序不变）；
- 分层红线（AST 结构断言）：materials.py 只依赖 schemas——零
  services.generation import、无 LLM/DB/settings/fastapi/sqlalchemy。
"""

import ast
from pathlib import Path

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import (
    AssetInfo, AudioEvent, Character, CharacterEmotion, ContentBody, Dialogue,
    DialogueEmotion, MetaInfo, Scene, TimeRange)
from tagplatform.services.content import materials
from tagplatform.services.content.materials import (
    MAX_AUDIO_EVENTS, MAX_CAST_LINES, MAX_DIALOGUE_LINES,
    _character_emotion_lines, _character_head_lines, _character_scenes,
    _dialogue_line, _header_lines, _render_material, _scene_audio_lines,
    _scene_desc_lines, _scene_dialogue_lines, _scene_head,
    _target_character_line, _title_summary_lines)


def _content() -> ContentJSON:
    """最小双场景 ContentJSON（复刻 tests/test_closed_materials.py 夹具
    口径）：scene_001 台词×2 + 出场 c1/c2 + 双角色情绪，scene_002 氛围/
    地点/音频事件 + 出场 c2；角色A 带别名阿A。"""
    return ContentJSON(
        schema_version="1.0",
        asset=AssetInfo(asset_id="a1", asset_type="movie", title="示例电影"),
        content=ContentBody(
            summary="影片整体剧情摘要",
            characters=[
                Character(character_id="c1", name="角色A", description="主角",
                          aliases=["阿A"]),
                Character(character_id="c2", name="角色B"),
            ],
            scenes=[
                Scene(
                    scene_id="scene_001",
                    time_range=TimeRange(start_ms=120000, end_ms=180000),
                    description="两名人物在仓库中发生激烈争执",
                    background_music="低沉弦乐",
                    dialogues=[
                        Dialogue(speaker="角色A", text="你为什么要背叛我？",
                                 start_ms=125000, end_ms=128000,
                                 emotion=DialogueEmotion(text_emotion="愤怒")),
                        Dialogue(speaker="角色B", text="我没有。",
                                 start_ms=130000, end_ms=131000),
                    ],
                    character_ids=["c1", "c2"],
                    character_emotions=[
                        CharacterEmotion(character="角色A", emotion="愤怒"),
                        CharacterEmotion(character="角色B", emotion="平静"),
                    ],
                ),
                Scene(
                    scene_id="scene_002",
                    time_range=TimeRange(start_ms=200000, end_ms=260000),
                    description="角色A独自在雨夜街头徘徊",
                    emotions=["压抑", "孤独"],
                    location="雨夜街头",
                    audio_events=[AudioEvent(event_type="ambient",
                                             description="雨声淅沥",
                                             start_ms=200000,
                                             end_ms=260000)],
                    character_ids=["c2"],
                    character_emotions=[
                        CharacterEmotion(character="角色B", emotion="平静")],
                ),
            ]),
        metadata=MetaInfo(source="multimodal_understanding",
                          recognition_status="completed"),
    )


def test_shared_surface_importable():
    """12 原语 + 3 限额常量在 content.materials 可导入且值逐字不变
    （closed/assemble 原口径上移，spec §5 cap 2/8/3）。"""
    for name in ("_title_summary_lines", "_header_lines", "_dialogue_line",
                 "_scene_head", "_scene_desc_lines", "_scene_dialogue_lines",
                 "_scene_audio_lines", "_target_character_line",
                 "_character_scenes", "_character_emotion_lines",
                 "_character_head_lines", "_render_material"):
        assert callable(getattr(materials, name)), name
    assert (MAX_AUDIO_EVENTS, MAX_CAST_LINES, MAX_DIALOGUE_LINES) == (2, 8, 3)


def test_layering_only_schema_imports():
    """分层红线（AST）：materials.py 直接 import 只允许 __future__ 与
    tagplatform.schemas——零 services.generation（content 不得反向依赖
    closed/generation）、无 LLM/DB/settings/fastapi/sqlalchemy。"""
    tree = ast.parse(
        Path(materials.__file__).read_text(encoding="utf-8-sig"),
        filename=materials.__file__)
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None \
                and node.level == 0:
            modules.append(node.module)
    offenders = [module for module in modules
                 if module != "__future__"
                 and not module.startswith("tagplatform.schemas")]
    assert offenders == [], f"materials.py 越层 import：{offenders}"


def test_character_scenes_takes_content():
    """`_character_scenes` 首参 = content（spec → ContentJSON 下沉签名
    改动）：scene.character_ids 含 character_id（表序保持）；无出场返回
    空列表。"""
    content = _content()
    char_a = Character(character_id="c1", name="角色A", aliases=["阿A"])
    assert [scene.scene_id
            for scene in _character_scenes(content, char_a)] == ["scene_001"]
    char_b = Character(character_id="c2", name="角色B")
    assert [scene.scene_id for scene in _character_scenes(
        content, char_b)] == ["scene_001", "scene_002"]
    assert _character_scenes(
        content, Character(character_id="c9", name="路人")) == []


def test_character_head_and_emotion_lines():
    """角色头 = 标题/梗概 + `目标角色：` 节恒输出；情绪行过滤
    ce.character ∈ {name, *aliases}（别名写法原样、无记录空列表）。"""
    content = _content()
    char_a = Character(character_id="c1", name="角色A", description="主角",
                       aliases=["阿A"])
    assert _character_head_lines(content, char_a) == [
        "影片标题：《示例电影》",
        "剧情梗概：影片整体剧情摘要",
        "目标角色：",
        "- 角色A：主角，别名：阿A",
    ]
    scene_001 = content.content.scenes[0]
    assert _character_emotion_lines(scene_001, char_a) == [
        "  人物情绪：", "  - 角色A：愤怒"]
    assert _character_emotion_lines(
        scene_001, Character(character_id="c3", name="沉默角色")) == []


def test_scene_block_primitives():
    """场景块原语：头部行逐字、空字段整行省略、音频事件单行、台词默认
    cap3（=MAX_DIALOGUE_LINES）而 limit=None 不限量。"""
    content = _content()
    scene_001, scene_002 = content.content.scenes
    assert _scene_head(scene_001) == "- scene_id：scene_001"
    assert _scene_desc_lines(scene_001) == [
        "  场景描述：两名人物在仓库中发生激烈争执"]
    assert _scene_desc_lines(scene_002) == [
        "  场景描述：角色A独自在雨夜街头徘徊",
        "  氛围：压抑、孤独",
        "  地点：雨夜街头",
    ]
    assert _scene_audio_lines(scene_001) == ["  背景音乐：低沉弦乐"]
    assert _scene_audio_lines(scene_002) == ["  音频事件：雨声淅沥"]
    assert _scene_dialogue_lines(scene_001) == [
        "  台词：",
        "  - 角色A（愤怒）：你为什么要背叛我？",
        "  - 角色B：我没有。",
    ]
    assert _scene_dialogue_lines(scene_002) == []
    five = Scene(
        scene_id="scene_003",
        time_range=TimeRange(start_ms=0, end_ms=1000),
        description="五条台词",
        dialogues=[Dialogue(speaker=f"角色{i}", text=f"第{i}句",
                            start_ms=0, end_ms=1) for i in range(5)])
    assert len(_scene_dialogue_lines(five)) == 1 + MAX_DIALOGUE_LINES
    assert _scene_dialogue_lines(five, limit=None) == [
        "  台词："] + [f"  - 角色{i}：第{i}句" for i in range(5)]
    assert _title_summary_lines(content) == [
        "影片标题：《示例电影》", "剧情梗概：影片整体剧情摘要"]


def test_render_material_defaults():
    """`_render_material`：默认节标题 `场景列表：`；无场景块不输出节标题
    （空节不输出标题）；块间空行；输出无尾随换行。"""
    assert _render_material(["头一行"], []) == "头一行"
    text = _render_material(["头"], [["- s1"], ["- s2"]])
    assert text == "头\n\n场景列表：\n- s1\n\n- s2"
    assert not text.endswith("\n")
