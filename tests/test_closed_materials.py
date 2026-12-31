"""closed materials.py（影片本体材料渲染层）内容级/场景级三腿测试。

Task 1（spec material-rendering-prompt §5/§6/§4.3）：渲染语法逐字节锁定——
- 头部：影片标题/剧情梗概/人物列表（cap8、description 空省冒号段、
  无具名角色不输出 `人物列表：` 标题行）；
- 内容级 relevance：全场景块（场景描述/氛围/地点 + 台词随输入档位 ∩
  每场景 3 条，spec=None 全量档含台词）；
- 内容级 desc：全场景块仅场景描述/氛围/地点（无台词/背景音乐/音频事件
  /人物情绪/时间范围——字段矩阵，内容级不用这三类）；
- 内容级 dialogue：全场景块仅 scene_id + 台词（cap3、tone 空省括号段；
  不随输入档位）；scene 无台词 → 块只剩 scene_id 一行；
- 空字段整行省略、空节不输出标题、无尾随换行。
Task 2（spec §7/§4.1/§4.4）：场景级三腿——`当前场景：` 节 + 单场景块：
- 场景级 relevance：场景描述/氛围/地点 + 背景音乐/音频事件（cap2 单行、
  `、` 连接）+ 台词随输入档位 ∩ 每场景 3 条；无人物情绪；
- 场景级 desc：描述字段 + 音频字段、无台词；
- 场景级 dialogue：仅 scene_id + 台词 cap3，不随输入档位。
Task 3（spec §8/§4.1/§8.1 拍板 15）：角色级三腿——`目标角色：` 节替代
人物列表（单行，不受 cap8 约束）：
- 角色级 relevance：出场场景块（场景描述/氛围/地点 + 人物情绪——仅
  ce.character ∈ {name, *aliases} 行、无记录省整行、不做台词情绪回推 +
  出场场景全部台词——不按说话人过滤、不限量、不随档位）；
- 角色级 desc：同上但无台词；
- 角色级 dialogue：`目标角色出场场景台词：` 节 + 场景块仅 scene_id +
  全部台词；
- 出场判定 = scene.character_ids 含 character_id（表序保持）；出场场景
  为空省出场节（空节不输出标题）、`目标角色：` 节恒输出。

夹具复刻 tests/test_closed_scorer.py:143 的 _content()/_spec()（pydantic
直建，不依赖 fixtures/content_movie.json），按断言需要加 characters/scenes
覆盖参数。
"""

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import (
    AssetInfo, AudioEvent, Character, CharacterEmotion, ContentBody, Dialogue,
    DialogueEmotion, MetaInfo, Scene, TimeRange)
from tagplatform.services.content.materials import (
    _dialogue_line, _header_lines, _target_character_line)
from tagplatform.services.generation import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed.materials import (
    character_desc_material, character_dialogue_material,
    character_relevance_material, content_desc_material,
    content_dialogue_material, content_relevance_material,
    scene_desc_material, scene_dialogue_material, scene_relevance_material)


def _content(characters=None, scenes=None) -> ContentJSON:
    """复刻 tests/test_closed_scorer.py:143 的 _content()：双场景最小
    ContentJSON——scene_001 带台词（含台词情绪）、背景音乐与出场角色/
    角色情绪（角色A 愤怒、角色B 平静），scene_002 带氛围/地点/音频事件
    与出场角色（仅角色B，无台词）——各腿材料差异化断言的依据。

    characters/scenes 可传覆盖（人物 cap / 台词 cap / 角色级出场用例用），
    缺省与原夹具逐字段一致；character_ids/character_emotions 仅角色级
    材料渲染（字段矩阵 §4.1），内容级/场景级既有逐字节断言不受影响。
    """
    if characters is None:
        characters = [Character(character_id="c1", name="角色A",
                                description="主角")]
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


def _spec(input_modalities=None, content=None) -> GenerationSpec:
    """材料函数测试 spec：_content() 双场景 + 可选输入档位/内容覆盖。"""
    return GenerationSpec(
        task_id="t", asset_id="a1",
        content=content if content is not None else _content(),
        policy=GenerationPolicy(), prompt_text="", run_id="r",
        input_modalities=input_modalities)


def _scene_001() -> Scene:
    """场景级材料目标场景一：_content() 缺省 scene_001（描述 + 背景音乐
    + 双台词，无氛围/地点/音频事件）。"""
    return _content().content.scenes[0]


def _scene_002() -> Scene:
    """场景级材料目标场景二：_content() 缺省 scene_002（氛围/地点/音频
    事件、无台词/背景音乐；出场角色仅 c2——目标角色A 不在出场）。"""
    return _content().content.scenes[1]


def _char_a() -> Character:
    """角色级材料目标角色：c1/角色A/主角，带别名阿A（brief 夹具）。"""
    return Character(character_id="c1", name="角色A", description="主角",
                     aliases=["阿A"])


def test_content_relevance_material_full_tier():
    # spec=None 档位（全量）：台词保留；无人物情绪/背景音乐/音频事件/时间范围
    assert content_relevance_material(_spec()) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "场景列表：\n"
        "- scene_id：scene_001\n"
        "  场景描述：两名人物在仓库中发生激烈争执\n"
        "  台词：\n"
        "  - 角色A（愤怒）：你为什么要背叛我？\n"
        "  - 角色B：我没有。\n"
        "\n"
        "- scene_id：scene_002\n"
        "  场景描述：角色A独自在雨夜街头徘徊\n"
        "  氛围：压抑、孤独\n"
        "  地点：雨夜街头"
    )


def test_content_relevance_plot_tier_drops_dialogue():
    # 剧情档 {"plot"}：台词节整体消失（档位 ∩ cap3 的滤除侧）
    assert content_relevance_material(_spec(input_modalities={"plot"})) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "场景列表：\n"
        "- scene_id：scene_001\n"
        "  场景描述：两名人物在仓库中发生激烈争执\n"
        "\n"
        "- scene_id：scene_002\n"
        "  场景描述：角色A独自在雨夜街头徘徊\n"
        "  氛围：压抑、孤独\n"
        "  地点：雨夜街头"
    )


def test_content_desc_material():
    # 全量档下也无台词/背景音乐/音频事件行：scene_001 的背景音乐、
    # scene_002 的音频事件均不渲染（字段矩阵：内容级不用这三类）
    assert content_desc_material(_spec()) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "场景列表：\n"
        "- scene_id：scene_001\n"
        "  场景描述：两名人物在仓库中发生激烈争执\n"
        "\n"
        "- scene_id：scene_002\n"
        "  场景描述：角色A独自在雨夜街头徘徊\n"
        "  氛围：压抑、孤独\n"
        "  地点：雨夜街头"
    )


def test_content_dialogue_material():
    # 场景块只有 scene_id 与台词（无 场景描述/氛围/地点）；
    # scene_002 无台词 → 块只有 `- scene_id：scene_002` 一行
    expected = (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "场景列表：\n"
        "- scene_id：scene_001\n"
        "  台词：\n"
        "  - 角色A（愤怒）：你为什么要背叛我？\n"
        "  - 角色B：我没有。\n"
        "\n"
        "- scene_id：scene_002"
    )
    assert content_dialogue_material(_spec()) == expected
    # dialogue 证据腿恒渲染台词——剧情档同样原样输出（档位无关契约，
    # spec §4.4；Task 1 审查挂起 Minor 补钉）
    assert content_dialogue_material(
        _spec(input_modalities={"plot"})) == expected


def test_content_relevance_no_scenes_omits_list_section():
    # Review Focus 2：空节标题（含 `场景列表：`）不输出——零场景时材料
    # 退化为纯头部，无空节标题、无悬挂空行
    assert content_relevance_material(_spec(content=_content(scenes=[]))) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角"
    )


def test_header_cast_cap_and_omission():
    # 9 个角色 → 恰 8 条 bullet（content.materials.MAX_CAST_LINES 口径）
    content = _content(characters=[
        Character(character_id=f"c{i}", name=f"角色{i}", description=f"描述{i}")
        for i in range(1, 10)])
    header = _header_lines(content)
    assert len(header) == 11  # 标题 + 梗概 + 人物列表： + 8 条 bullet
    assert header[:3] == ["影片标题：《示例电影》", "剧情梗概：影片整体剧情摘要",
                          "人物列表："]
    assert header[3:] == [f"- 角色{i}：描述{i}" for i in range(1, 9)]
    # 三腿公共头同一渲染源：公开材料以同一 cap8 头部开头
    assert content_relevance_material(
        _spec(content=content)).startswith("\n".join(header))

    # 无角色 → 无 `人物列表：` 行
    assert _header_lines(_content(characters=[])) == [
        "影片标题：《示例电影》", "剧情梗概：影片整体剧情摘要"]

    # description 空的角色 → `- 名字`（无冒号段）
    assert _header_lines(_content(
        characters=[Character(character_id="c1", name="哑角")])) == [
        "影片标题：《示例电影》", "剧情梗概：影片整体剧情摘要",
        "人物列表：", "- 哑角"]


def test_dialogue_cap3_and_tone_omission():
    # 单场景 4 条台词 → 恰 3 行（第 4 条被 cap 截掉）；
    # 无 emotion 的台词行无括号段
    dialogues = [
        Dialogue(speaker="角色A", text="第一句", start_ms=0, end_ms=1000,
                 emotion=DialogueEmotion(text_emotion="愤怒")),
        Dialogue(speaker="角色B", text="第二句", start_ms=1000, end_ms=2000),
        Dialogue(speaker="角色A", text="第三句", start_ms=2000, end_ms=3000,
                 emotion=DialogueEmotion(text_emotion="平静")),
        Dialogue(speaker="角色B", text="第四句被上限截掉", start_ms=3000,
                 end_ms=4000, emotion=DialogueEmotion(text_emotion="喜悦")),
    ]
    scene = Scene(scene_id="scene_001",
                  time_range=TimeRange(start_ms=0, end_ms=4000),
                  description="四句对白戏", dialogues=dialogues)
    content = _content(scenes=[scene])
    assert content_dialogue_material(_spec(content=content)) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "场景列表：\n"
        "- scene_id：scene_001\n"
        "  台词：\n"
        "  - 角色A（愤怒）：第一句\n"
        "  - 角色B：第二句\n"
        "  - 角色A（平静）：第三句"
    )
    # 台词行原语契约（Task 2/3 复用）：tone 空省括号段
    assert _dialogue_line(dialogues[0]) == "角色A（愤怒）：第一句"
    assert _dialogue_line(dialogues[1]) == "角色B：第二句"


def test_scene_relevance_material():
    # 场景级 relevance：背景音乐/音频事件入材料，人物情绪不进，台词随档位 cap3
    assert scene_relevance_material(_spec(), _scene_001()) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "当前场景：\n"
        "- scene_id：scene_001\n"
        "  场景描述：两名人物在仓库中发生激烈争执\n"
        "  背景音乐：低沉弦乐\n"
        "  台词：\n"
        "  - 角色A（愤怒）：你为什么要背叛我？\n"
        "  - 角色B：我没有。"
    )
    # 音频事件随 relevance 入材料（字段矩阵 §4.1：背景音乐/音频事件仅场景级）；
    # scene_002 无台词 → 无 `台词：` 节（空节不输出标题）
    assert scene_relevance_material(_spec(), _scene_002()) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "当前场景：\n"
        "- scene_id：scene_002\n"
        "  场景描述：角色A独自在雨夜街头徘徊\n"
        "  氛围：压抑、孤独\n"
        "  地点：雨夜街头\n"
        "  音频事件：雨声淅沥"
    )


def test_scene_relevance_material_plot_tier():
    # 剧情档 {"plot"}：台词节整体消失（档位 ∩ cap3 的滤除侧），
    # 场景描述/背景音乐照常保留（档位只滤台词行）
    assert scene_relevance_material(
        _spec(input_modalities={"plot"}), _scene_001()) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "当前场景：\n"
        "- scene_id：scene_001\n"
        "  场景描述：两名人物在仓库中发生激烈争执\n"
        "  背景音乐：低沉弦乐"
    )


def test_scene_desc_material():
    # 场景级 desc：全量档也无台词——场景描述/氛围/地点/音频事件
    # （scene_002 无背景音乐 → 整行省略）
    assert scene_desc_material(_spec(), _scene_002()) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "当前场景：\n"
        "- scene_id：scene_002\n"
        "  场景描述：角色A独自在雨夜街头徘徊\n"
        "  氛围：压抑、孤独\n"
        "  地点：雨夜街头\n"
        "  音频事件：雨声淅沥"
    )
    # 3 条音频事件 → 恰 2 条 `、` 连接单行（content.materials.MAX_AUDIO_EVENTS
    # 口径）；背景音乐行渲染在音频事件之前（§7 字段顺序）
    scene = Scene(
        scene_id="scene_002",
        time_range=TimeRange(start_ms=200000, end_ms=260000),
        description="角色A独自在雨夜街头徘徊",
        emotions=["压抑", "孤独"],
        location="雨夜街头",
        background_music="低沉弦乐",
        audio_events=[
            AudioEvent(event_type="ambient", description="雨声淅沥",
                       start_ms=200000, end_ms=260000),
            AudioEvent(event_type="thunder", description="闷雷滚动",
                       start_ms=210000, end_ms=220000),
            AudioEvent(event_type="footstep", description="第三条被上限截掉",
                       start_ms=220000, end_ms=230000),
        ],
    )
    assert scene_desc_material(_spec(), scene) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "当前场景：\n"
        "- scene_id：scene_002\n"
        "  场景描述：角色A独自在雨夜街头徘徊\n"
        "  氛围：压抑、孤独\n"
        "  地点：雨夜街头\n"
        "  背景音乐：低沉弦乐\n"
        "  音频事件：雨声淅沥、闷雷滚动"
    )


def test_scene_dialogue_material():
    # 场景级 dialogue 证据腿：块仅 scene_id + 台词（场景描述/氛围/地点/
    # 背景音乐/音频事件一律不进台词证据材料）
    expected = (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "当前场景：\n"
        "- scene_id：scene_001\n"
        "  台词：\n"
        "  - 角色A（愤怒）：你为什么要背叛我？\n"
        "  - 角色B：我没有。"
    )
    assert scene_dialogue_material(_spec(), _scene_001()) == expected
    # 台词不随输入档位——dialogue 证据腿即台词模态，恒渲染（spec §4.4）
    assert scene_dialogue_material(
        _spec(input_modalities={"plot"}), _scene_001()) == expected
    # scene_002 无台词 → 块只剩 `- scene_id：scene_002` 一行（空节不输出标题）
    assert scene_dialogue_material(_spec(), _scene_002()) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "当前场景：\n"
        "- scene_id：scene_002"
    )
    # 台词恒为 cap3（与内容级同一 `_scene_dialogue_lines` 原语）
    dialogues = [
        Dialogue(speaker="角色A", text="第一句", start_ms=0, end_ms=1000,
                 emotion=DialogueEmotion(text_emotion="愤怒")),
        Dialogue(speaker="角色B", text="第二句", start_ms=1000, end_ms=2000),
        Dialogue(speaker="角色A", text="第三句", start_ms=2000, end_ms=3000,
                 emotion=DialogueEmotion(text_emotion="平静")),
        Dialogue(speaker="角色B", text="第四句被上限截掉", start_ms=3000,
                 end_ms=4000, emotion=DialogueEmotion(text_emotion="喜悦")),
    ]
    scene = Scene(scene_id="scene_001",
                  time_range=TimeRange(start_ms=0, end_ms=4000),
                  description="四句对白戏", dialogues=dialogues)
    assert scene_dialogue_material(_spec(content=_content(scenes=[scene])),
                                   scene) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "人物列表：\n"
        "- 角色A：主角\n"
        "\n"
        "当前场景：\n"
        "- scene_id：scene_001\n"
        "  台词：\n"
        "  - 角色A（愤怒）：第一句\n"
        "  - 角色B：第二句\n"
        "  - 角色A（平静）：第三句"
    )


def test_character_relevance_material():
    # 角色级 relevance（brief 期望串逐字节）：目标角色行 + 出场场景块——
    # scene_001 出场（c1 ∈ character_ids）、人物情绪仅目标角色（角色B 的
    # 平静行滤除）、台词全部渲染不按说话人过滤；scene_002 仅 c2 出场 →
    # 不在出场场景
    assert character_relevance_material(_spec(), _char_a()) == (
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
        "  - 角色B：我没有。"
    )


def test_character_desc_material():
    # 角色级 desc：出场场景块 = 场景描述/氛围/地点/人物情绪（仅目标），
    # 无台词——scene_001 虽有台词也不渲染（desc 证据腿只看描述性字段）；
    # 双出场场景按表序、块间空行
    scene_002 = Scene(
        scene_id="scene_002",
        time_range=TimeRange(start_ms=200000, end_ms=260000),
        description="角色A独自在雨夜街头徘徊",
        emotions=["压抑", "孤独"],
        location="雨夜街头",
        character_ids=["c1", "c2"],
        character_emotions=[CharacterEmotion(character="角色A", emotion="平静"),
                            CharacterEmotion(character="角色B", emotion="紧张")],
    )
    content = _content(scenes=[_scene_001(), scene_002])
    assert character_desc_material(_spec(content=content), _char_a()) == (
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
        "\n"
        "- scene_id：scene_002\n"
        "  场景描述：角色A独自在雨夜街头徘徊\n"
        "  氛围：压抑、孤独\n"
        "  地点：雨夜街头\n"
        "  人物情绪：\n"
        "  - 角色A：平静"
    )


def test_character_dialogue_material_unfiltered():
    # 角色级 dialogue：`目标角色出场场景台词：` 节 + 场景块仅 scene_id +
    # 台词；4 条台词全保留（无 cap3——第 4 条不被截掉）、不按说话人过滤
    # （角色B 的行在内）、不随输入档位（spec §8.3）
    dialogues = [
        Dialogue(speaker="角色A", text="第一句", start_ms=0, end_ms=1000,
                 emotion=DialogueEmotion(text_emotion="愤怒")),
        Dialogue(speaker="角色B", text="第二句", start_ms=1000, end_ms=2000),
        Dialogue(speaker="角色A", text="第三句", start_ms=2000, end_ms=3000,
                 emotion=DialogueEmotion(text_emotion="平静")),
        Dialogue(speaker="角色B", text="第四句不被上限截掉", start_ms=3000,
                 end_ms=4000, emotion=DialogueEmotion(text_emotion="喜悦")),
    ]
    scene = Scene(scene_id="scene_001",
                  time_range=TimeRange(start_ms=0, end_ms=4000),
                  description="四句对白戏", character_ids=["c1", "c2"],
                  dialogues=dialogues)
    content = _content(scenes=[scene])
    expected = (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "目标角色：\n"
        "- 角色A：主角，别名：阿A\n"
        "\n"
        "目标角色出场场景台词：\n"
        "- scene_id：scene_001\n"
        "  台词：\n"
        "  - 角色A（愤怒）：第一句\n"
        "  - 角色B：第二句\n"
        "  - 角色A（平静）：第三句\n"
        "  - 角色B（喜悦）：第四句不被上限截掉"
    )
    assert character_dialogue_material(_spec(content=content), _char_a()) == (
        expected)
    assert character_dialogue_material(
        _spec(input_modalities={"plot"}, content=content), _char_a()) == (
        expected)


def test_character_emotions_no_backfill():
    # 目标角色无 character_emotions 记录 → 该场景无 `人物情绪：` 行；
    # 台词带情绪也不回推（spec §8.1 拍板 15）；非目标情绪行不渲染
    scene = Scene(
        scene_id="scene_001",
        time_range=TimeRange(start_ms=0, end_ms=4000),
        description="目标角色缺席情绪记录的对白戏",
        character_ids=["c1", "c2"],
        character_emotions=[CharacterEmotion(character="角色B", emotion="平静")],
        dialogues=[Dialogue(speaker="角色A", text="我很难过。",
                            start_ms=0, end_ms=1000,
                            emotion=DialogueEmotion(text_emotion="悲伤"))],
    )
    assert character_relevance_material(
        _spec(content=_content(scenes=[scene])), _char_a()) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "目标角色：\n"
        "- 角色A：主角，别名：阿A\n"
        "\n"
        "出场场景：\n"
        "- scene_id：scene_001\n"
        "  场景描述：目标角色缺席情绪记录的对白戏\n"
        "  台词：\n"
        "  - 角色A（悲伤）：我很难过。"
    )


def test_character_emotion_alias_match():
    # 人物情绪按名匹配 {name, *aliases}：别名行命中、按 ce.character 原样
    # 渲染（不回写规范名）；非目标行（无关人）滤除
    scene = Scene(
        scene_id="scene_001",
        time_range=TimeRange(start_ms=0, end_ms=1000),
        description="别名命中情绪记录",
        character_ids=["c1"],
        character_emotions=[CharacterEmotion(character="阿A", emotion="兴奋"),
                            CharacterEmotion(character="无关人", emotion="平静")],
    )
    assert character_desc_material(
        _spec(content=_content(scenes=[scene])), _char_a()) == (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "目标角色：\n"
        "- 角色A：主角，别名：阿A\n"
        "\n"
        "出场场景：\n"
        "- scene_id：scene_001\n"
        "  场景描述：别名命中情绪记录\n"
        "  人物情绪：\n"
        "  - 阿A：兴奋"
    )


def test_character_no_scenes_omits_section():
    # 出场场景为空 → `出场场景：`/`目标角色出场场景台词：` 节整体省略
    # （空节不输出标题、无悬挂空行）；`目标角色：` 节恒输出
    spec = _spec(content=_content(characters=[_char_a()], scenes=[]))
    expected = (
        "影片标题：《示例电影》\n"
        "剧情梗概：影片整体剧情摘要\n"
        "目标角色：\n"
        "- 角色A：主角，别名：阿A"
    )
    assert character_relevance_material(spec, _char_a()) == expected
    assert character_desc_material(spec, _char_a()) == expected
    assert character_dialogue_material(spec, _char_a()) == expected


def test_target_character_line_omission():
    # 目标角色行原语：description/aliases 各自空则省对应段（空值省略 §4.3）；
    # 多别名 `、` 连接（scorer.character_line 同连接口径）
    assert _target_character_line(_char_a()) == "- 角色A：主角，别名：阿A"
    assert _target_character_line(Character(character_id="c1", name="角色A",
                                           description="主角")) == "- 角色A：主角"
    assert _target_character_line(Character(character_id="c1", name="角色A",
                                           aliases=["阿A", "阿甲"])) == (
        "- 角色A，别名：阿A、阿甲")
    assert _target_character_line(Character(character_id="c1", name="哑角")) == (
        "- 哑角")
