"""closed materials.py（影片本体材料渲染层）内容级三腿测试。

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

夹具复刻 tests/test_closed_scorer.py:143 的 _content()/_spec()（pydantic
直建，不依赖 fixtures/content_movie.json），按断言需要加 characters/scenes
覆盖参数。
"""

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import (
    AssetInfo, AudioEvent, Character, ContentBody, Dialogue, DialogueEmotion,
    MetaInfo, Scene, TimeRange)
from tagplatform.services.generation import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed.materials import (
    _dialogue_line, _header_lines, content_desc_material,
    content_dialogue_material, content_relevance_material)


def _content(characters=None, scenes=None) -> ContentJSON:
    """复刻 tests/test_closed_scorer.py:143 的 _content()：双场景最小
    ContentJSON——scene_001 带台词（含台词情绪）与背景音乐，scene_002
    带氛围/地点/音频事件（无台词）——各腿材料差异化断言的依据。

    characters/scenes 可传覆盖（人物 cap / 台词 cap 用例用），缺省与
    原夹具逐字段一致。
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
    assert content_dialogue_material(_spec()) == (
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
    # 9 个角色 → 恰 8 条 bullet（assemble._MAX_CAST_LINES 口径）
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
