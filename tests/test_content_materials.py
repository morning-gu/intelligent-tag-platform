"""services/content/materials.py（影片本体材料渲染原语）下沉测试。

开放侧二期 Task 2（spec §12.1 拍板 1：原语下沉，content 为下层）：闭环
九腿行为本体由 tests/test_closed_materials.py 逐字节锁定（本任务零行为
变化）；本文件锁定下沉面——
- import 面：12 个渲染原语 + 3 个限额常量可从 content.materials 导入
  （Task 3-6 开放材料函数的消费契约）；
- 常量值逐字不变（closed/assemble 原口径上移：2/8/3）；
- `_character_scenes` 首参为 content（GenerationSpec → ContentJSON 的
  唯一签名改动，出场判定与表序不变）；
- 分层红线（AST 结构断言）：materials.py 只依赖 schemas 与标准库纯
  类型注解（collections.abc/typing）——零 services.generation import、
  无 LLM/DB/settings/fastapi/sqlalchemy。

Task 3（spec §12.2 开放材料字段矩阵）：四个开放统一材料函数——
- `scene_block`：单场景块文本（无头无节标题；script 门控描述/音频
  字段、dialogue 门控台词、audio=False 略音频行）；
- `stage2_material`：统一头 + `场景列表：` 全场景块 audio=False；
- `stage1_chunk_material`：统一头 + chunk 场景块 audio=True，scenes 空
  则无节标题；
- `character_material`：恒单角色（spec §12.1 拍板 8——目标角色行 +
  出场场景块，人物情绪仅目标角色、无回推）；
- drift 锁：每场景 ≤3 条台词时与 closed relevance 材料逐字节相等
  （统一格式基底，spec §5）。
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
    _target_character_line, _title_summary_lines, character_material,
    scene_block, stage1_chunk_material, stage2_material)
from tagplatform.services.generation import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed.materials import (
    character_relevance_material, content_relevance_material)


def _content(characters=None, scenes=None) -> ContentJSON:
    """最小双场景 ContentJSON（复刻 tests/test_closed_materials.py 夹具
    口径）：scene_001 台词×2 + 出场 c1/c2 + 双角色情绪，scene_002 氛围/
    地点/音频事件 + 出场 c2；角色A 带别名阿A。

    characters/scenes 可传覆盖（人物 cap / 空值空节 / 角色级出场用例用），
    缺省与原夹具逐字段一致（Task 3 起对齐 test_closed_materials.py 的
    覆盖式夹具写法）。
    """
    if characters is None:
        characters = [
            Character(character_id="c1", name="角色A", description="主角",
                      aliases=["阿A"]),
            Character(character_id="c2", name="角色B"),
        ]
    if scenes is None:
        scenes = [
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
        ]
    return ContentJSON(
        schema_version="1.0",
        asset=AssetInfo(asset_id="a1", asset_type="movie", title="示例电影"),
        content=ContentBody(summary="影片整体剧情摘要",
                            characters=characters, scenes=scenes),
        metadata=MetaInfo(source="multimodal_understanding",
                          recognition_status="completed"),
    )


def _char_a() -> Character:
    """角色材料目标角色（复刻 tests/test_closed_materials.py:_char_a）。"""
    return Character(character_id="c1", name="角色A", description="主角",
                     aliases=["阿A"])


def _spec(content=None, input_modalities=None) -> GenerationSpec:
    """drift 锁用 spec（复刻 tests/test_closed_materials.py:_spec 口径）。"""
    return GenerationSpec(
        task_id="t", asset_id="a1",
        content=content if content is not None else _content(),
        policy=GenerationPolicy(), prompt_text="", run_id="r",
        input_modalities=input_modalities)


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
    标准库纯类型注解（collections.abc/typing——Sequence 注解所需，纯
    类型、无运行时依赖）以及 tagplatform.schemas——零 services.generation
    （content 不得反向依赖 closed/generation）、无 LLM/DB/settings/
    fastapi/sqlalchemy。"""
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
    allowed = {"__future__", "collections.abc", "typing"}
    offenders = [module for module in modules
                 if module not in allowed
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


# ---- Task 3：开放统一材料函数（spec §12.2 字段矩阵 + §12.1 拍板 8） ----


def _nine_cast_content() -> ContentJSON:
    """9 角色（林舟 + 配角1-8）+ 单场景 4 条台词：开放材料人物列表取
    全部具名角色（与改造前一致，不受闭环 cap8 约束）与台词不限量的
    矩阵断言依据；台词全由配角说出——`- 林舟：` 仅命中人物列表行
    （台词行为 `  - 配角N：`，不与该计数串扰）。"""
    characters = [Character(character_id="c0", name="林舟",
                            description="列车乘警")]
    characters += [Character(character_id=f"c{i}", name=f"配角{i}",
                             description=f"描述{i}") for i in range(1, 9)]
    return _content(
        characters=characters,
        scenes=[Scene(
            scene_id="scene_001",
            time_range=TimeRange(start_ms=120000, end_ms=180000),
            description="车厢对峙戏",
            background_music="低沉弦乐",
            audio_events=[AudioEvent(event_type="ambient",
                                     description="雨声淅沥",
                                     start_ms=120000, end_ms=180000)],
            dialogues=[Dialogue(speaker=f"配角{i}", text=f"第{i}句",
                                start_ms=125000, end_ms=126000)
                       for i in range(1, 5)],
        )])


def test_stage2_material_field_matrix():
    """stage2 字段矩阵（spec §12.2）：9 角色 → 人物列表 9 条全部输出
    （开放材料不截断，与改造前一致；闭环仍 cap8）；4 条台词全部出现
    （开放台词不限量）；人物情绪/背景音乐/音频事件不进内容级材料
    （audio=False）；script 档无 `台词：` 节、None 全量有。"""
    content = _nine_cast_content()
    text = stage2_material(content, None)
    assert text == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 林舟：列车乘警\n"
        "- 配角1：描述1\n"
        "- 配角2：描述2\n"
        "- 配角3：描述3\n"
        "- 配角4：描述4\n"
        "- 配角5：描述5\n"
        "- 配角6：描述6\n"
        "- 配角7：描述7\n"
        "- 配角8：描述8\n"
        "\n"
        "场景列表：\n"
        "- scene_id：scene_001\n"
        "  场景描述：车厢对峙戏\n"
        "  台词：\n"
        "  - 配角1：第1句\n"
        "  - 配角2：第2句\n"
        "  - 配角3：第3句\n"
        "  - 配角4：第4句")
    assert text.count("- 林舟：") == 1
    assert "- 配角8：描述8" in text  # 第 9 个角色不再被截掉
    assert "人物情绪：" not in text and "背景音乐：" not in text \
        and "音频事件：" not in text
    # script 档：台词节整体消失（模态门控），描述字段保留；None 全量有台词
    script_only = stage2_material(content, frozenset({"script"}))
    assert "台词：" not in script_only
    assert script_only.endswith("  场景描述：车厢对峙戏")
    assert "台词：" in text


def test_stage1_chunk_material_audio_fields():
    """stage1 chunk 字段矩阵：背景音乐/音频事件随 audio=True 入块（场景级
    专有字段，spec §12.2）；两场景 → `场景列表：` 后两个 `- scene_id：`
    块、块间空行；chunk 子集只渲染传入场景；模态子集门控。"""
    content = _content()
    text = stage1_chunk_material(content, content.content.scenes, None)
    assert text == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "- 角色B\n"
        "\n"
        "场景列表：\n"
        "- scene_id：scene_001\n"
        "  场景描述：两名人物在仓库中发生激烈争执\n"
        "  背景音乐：低沉弦乐\n"
        "  台词：\n"
        "  - 角色A（愤怒）：你为什么要背叛我？\n"
        "  - 角色B：我没有。\n"
        "\n"
        "- scene_id：scene_002\n"
        "  场景描述：角色A独自在雨夜街头徘徊\n"
        "  氛围：压抑、孤独\n"
        "  地点：雨夜街头\n"
        "  音频事件：雨声淅沥")
    # chunk 子集：只传 scene_002 → 单块材料（场景列表 = 传入块，非全场景）
    assert stage1_chunk_material(
        content, [content.content.scenes[1]], None) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "- 角色B\n"
        "\n"
        "场景列表：\n"
        "- scene_id：scene_002\n"
        "  场景描述：角色A独自在雨夜街头徘徊\n"
        "  氛围：压抑、孤独\n"
        "  地点：雨夜街头\n"
        "  音频事件：雨声淅沥")
    # 模态子集（Review Focus 2）：{"dialogue"} → 只剩 scene_id+台词节
    assert stage1_chunk_material(
        content, [content.content.scenes[0]], frozenset({"dialogue"})) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "- 角色B\n"
        "\n"
        "场景列表：\n"
        "- scene_id：scene_001\n"
        "  台词：\n"
        "  - 角色A（愤怒）：你为什么要背叛我？\n"
        "  - 角色B：我没有。")
    # {"script"} → 无台词节，描述/音频字段保留
    script_only = stage1_chunk_material(
        content, [content.content.scenes[0]], frozenset({"script"}))
    assert "台词：" not in script_only
    assert "背景音乐：低沉弦乐" in script_only


def test_character_material_target_scope():
    """角色材料恒单角色（spec §12.1 拍板 8）：目标角色行含「，别名：」
    段；人物情绪仅目标角色（其他角色 ce 行滤除）；台词带 tone 但无 ce
    记录 → 无 `人物情绪：` 行（无回推）；无出场场景 → `出场场景：` 节
    整体省略而 `目标角色：` 恒输出。"""
    content = _content()
    char_a = _char_a()
    text = character_material(content, char_a, None)
    assert text == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "目标角色：\n"
        "- 角色A：主角，别名：阿A\n"
        "\n"
        "出场场景：\n"
        "- scene_id：scene_001\n"
        "  场景描述：两名人物在仓库中发生激烈争执\n"
        "  人物情绪：\n"
        "  - 角色A：愤怒\n"
        "  台词：\n"
        "  - 角色A（愤怒）：你为什么要背叛我？\n"
        "  - 角色B：我没有。")
    assert "- 角色A：主角，别名：阿A" in text  # 目标角色行含别名段
    assert "  - 角色B：平静" not in text  # 其他角色情绪行滤除
    # dialogue 档：描述字段与人物情绪整体消失（script 门控），只剩台词
    assert character_material(content, char_a, frozenset({"dialogue"})) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "目标角色：\n"
        "- 角色A：主角，别名：阿A\n"
        "\n"
        "出场场景：\n"
        "- scene_id：scene_001\n"
        "  台词：\n"
        "  - 角色A（愤怒）：你为什么要背叛我？\n"
        "  - 角色B：我没有。")
    # 台词带 tone 但目标角色无 ce 记录 → 无 `人物情绪：` 行（无回推）；
    # 场景内其他角色情绪行不渲染
    scene = Scene(
        scene_id="scene_003",
        time_range=TimeRange(start_ms=0, end_ms=4000),
        description="目标角色缺席情绪记录的对白戏",
        character_ids=["c1"],
        character_emotions=[CharacterEmotion(character="角色B",
                                             emotion="平静")],
        dialogues=[Dialogue(speaker="角色A", text="我很难过。",
                            start_ms=0, end_ms=1000,
                            emotion=DialogueEmotion(text_emotion="悲伤"))],
    )
    assert character_material(_content(scenes=[scene]), char_a, None) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "目标角色：\n"
        "- 角色A：主角，别名：阿A\n"
        "\n"
        "出场场景：\n"
        "- scene_id：scene_003\n"
        "  场景描述：目标角色缺席情绪记录的对白戏\n"
        "  台词：\n"
        "  - 角色A（悲伤）：我很难过。")
    # 无出场场景 → `出场场景：` 节整体省略、`目标角色：` 节恒输出
    stranger = Character(character_id="c9", name="路人",
                         description="未出场")
    assert character_material(content, stranger, None) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "目标角色：\n"
        "- 路人：未出场")


def test_scene_block_text_contract():
    """`scene_block` 契约（Task 4/6 消费面）：返回无头无节标题的块文本；
    audio=False 略音频行；video 档/空模态集只剩 `- scene_id：` 行（帧由
    调用方组装 parts，文本侧无支持行）。"""
    scene = _content().content.scenes[0]
    assert scene_block(scene, None) == (
        "- scene_id：scene_001\n"
        "  场景描述：两名人物在仓库中发生激烈争执\n"
        "  背景音乐：低沉弦乐\n"
        "  台词：\n"
        "  - 角色A（愤怒）：你为什么要背叛我？\n"
        "  - 角色B：我没有。")
    assert scene_block(scene, None, audio=False) == (
        "- scene_id：scene_001\n"
        "  场景描述：两名人物在仓库中发生激烈争执\n"
        "  台词：\n"
        "  - 角色A（愤怒）：你为什么要背叛我？\n"
        "  - 角色B：我没有。")
    # video 单独成档：描述/音频/台词全不渲染 → 块退化为 scene_id 单行
    assert scene_block(scene, frozenset({"video"})) == "- scene_id：scene_001"
    assert scene_block(scene, frozenset()) == "- scene_id：scene_001"
    # 纯空白 description 仍渲染该行、值原样（closed 共用原语原口径，
    # 不做 strip——T6 评审留观，钉断言防漂移）
    whitespace = Scene(
        scene_id="scene_ws",
        time_range=TimeRange(start_ms=0, end_ms=1000),
        description="  ",
    )
    assert scene_block(whitespace, None) == "- scene_id：scene_ws\n  场景描述：  "


def test_open_material_empty_sections():
    """空值/空节一致性（Review Focus 1）：无具名角色 → 无 `人物列表：`
    标题行；零场景/空 chunk → 无 `场景列表：` 节（无悬挂空行）。"""
    assert stage2_material(_content(characters=[], scenes=[]), None) == (
        "影片标题：《示例电影》\n剧情梗概：影片整体剧情摘要")
    no_scenes = _content(scenes=[])
    header = ("影片标题：《示例电影》\n"
              "剧情梗概：影片整体剧情摘要\n"
              "人物列表：\n"
              "- 角色A：主角\n"
              "- 角色B")
    assert stage2_material(no_scenes, None) == header
    assert stage1_chunk_material(no_scenes, [], None) == header


def test_drift_vs_closed_materials():
    """drift 锁（spec §5 统一格式基底）：每场景 ≤3 条台词时，开放材料与
    closed relevance 材料逐字节相等——stage2 ↔ content_relevance、
    character ↔ character_relevance（同 ContentJSON 的 GenerationSpec，
    双侧 None 全量档：closed 台词 = 档位 ∩ cap3、开放台词不限量，≤3 时
    两口径重合）。"""
    content = _content()
    spec = _spec(content=content)
    char_a = _char_a()
    assert stage2_material(content, None) == content_relevance_material(spec)
    assert character_material(content, char_a, None) == (
        character_relevance_material(spec, char_a))
