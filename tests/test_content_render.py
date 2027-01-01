"""prompt 内容渲染测试（上游扩展字段 → content 文本）。

契约：
- 老数据（无角色/情绪/音频/台词）渲染结果与扩展前逐字一致；
- 新字段以“非 '-' 开头的缩进行”注入，不破坏场景行契约
  （llm/mock.py _SCENE_LINE_RE 依赖 `- {scene_id} [start-end] desc`）；
- 角色行、氛围、地点、声音、台词按上限截断。
"""

import json
from pathlib import Path

from tagplatform.schemas import parse_content
from tagplatform.services.content.materials import (
    MAX_CAST_LINES as _MAX_CAST_LINES)
from tagplatform.services.generation.assemble import _render_content_text

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "content_movie.json").read_text(
        encoding="utf-8"))


def test_legacy_content_renders_unchanged():
    """无角色/情绪/音频/台词的老数据：保留片名、摘要与场景行。"""
    content = parse_content({
        "schema_version": "1.0",
        "asset": {"asset_id": "m1", "asset_type": "movie", "title": "旧片"},
        "content": {"summary": "整体剧情", "scenes": [
            {"scene_id": "s1", "time_range": {"start_ms": 0, "end_ms": 1000},
             "description": "第一场"},
            {"scene_id": "s2", "time_range": {"start_ms": 1000, "end_ms": 2000},
             "description": "第二场"},
        ]},
        "metadata": {"source": "legacy", "recognition_status": "completed"},
    })
    text = _render_content_text(content)
    assert "旧片" in text and "整体剧情" in text
    assert "- s1 [0-1000] 第一场" in text
    assert "- s2 [1000-2000] 第二场" in text


def test_rich_content_injects_cast_and_scene_details():
    data = json.loads(json.dumps(FIXTURE))
    data["content"]["characters"] = [
        {"character_id": "c1", "name": "张三", "description": "主角"},
        {"character_id": "c2", "name": "李四"},
        {"character_id": "c3", "name": "王五"},
    ]
    scene = data["content"]["scenes"][0]
    scene["emotions"] = ["紧张", "压迫"]
    scene["character_emotions"] = [
        {"character": "张三", "emotion": "愤怒"},
        {"character": "李四", "emotion": "恐惧"},
    ]
    scene["background_music"] = "低沉弦乐铺底"
    scene["location"] = "仓库"
    scene["audio_events"] = [
        {"event_type": "background_music", "description": "低沉弦乐",
         "start_ms": 0, "end_ms": 1000},
        {"event_type": "sound_effect", "description": "玻璃碎裂",
         "start_ms": 0, "end_ms": 1000},
        {"event_type": "sound_effect", "description": "应被截断",
         "start_ms": 0, "end_ms": 1000},
    ]
    scene["dialogues"] = [{
        "speaker": "张三", "speaker_name": "张三", "text": "你到底想怎样？",
        "start_ms": 0, "end_ms": 1,
        "emotion": {"text_emotion": "愤怒", "voice_emotion": "激动"},
    }]

    text = _render_content_text(parse_content(data))
    for token in ("张三", "主角", "李四", "王五", "紧张", "压迫", "低沉弦乐铺底",
                  "仓库", "低沉弦乐", "玻璃碎裂", "你到底想怎样？"):
        assert token in text
    assert "应被截断" not in text  # audio_events 上限 2


def test_character_emotions_fall_back_to_dialogue_tone():
    """严格贴模板的内容没有场景级人物情绪：从台词情绪回推（沉默角色除外）。"""
    data = json.loads(json.dumps(FIXTURE))
    scene = data["content"]["scenes"][0]
    scene.pop("character_emotions", None)
    scene["dialogues"] = [
        {"speaker": "张三", "speaker_name": "张三", "text": "你到底想怎样？",
         "start_ms": 0, "end_ms": 1,
         "emotion": {"text_emotion": "愤怒", "voice_emotion": None}},
        {"speaker": "李四", "speaker_name": "李四", "text": "我……我不知道。",
         "start_ms": 2, "end_ms": 3},
    ]

    text = _render_content_text(parse_content(data))
    assert "  人物情绪：张三（愤怒）" in text
    assert "李四" not in text.split("人物情绪：")[1].splitlines()[0]


def test_new_contract_content_renders_character_emotions():
    """new_json.txt 口径的资产（情绪挂在事件参与人上）也能渲染出人物情绪。"""
    from tagplatform.services.content.content_io import load_content

    payload = {
        "schema_version": "1.0",
        "asset": {"asset_id": "movie_x", "asset_type": "movie", "title": "片名",
                  "duration_ms": 1000, "video_uri": None, "language": None},
        "content": {
            "description": "整片剧情",
            "characters": [{"character_id": "character_001", "name": "张三",
                            "aliases": [], "description": "由 某演员 饰演"}],
            "scenes": [{
                "scene_id": "scene_001", "start_ms": 0, "end_ms": 1000,
                "description": "场景描述", "virtual_time": None, "location": "仓库",
                "character_ids": ["character_001"],
                "events": [{"event_id": "event_001", "description": "争执",
                            "participant_ids": [{
                                "character_id": "character_001",
                                "emotion": [{"name": "愤怒", "code": "ANGER"}]}]}],
                "emotion": [{"name": "紧张压迫", "code": "TENSE_OPPRESSIVE"}],
                "dialogues": [],
                "audio_events": [],
            }],
        },
    }
    text = _render_content_text(load_content(json.dumps(payload, ensure_ascii=False)))
    assert "  氛围：紧张压迫" in text
    assert "  人物情绪：张三（愤怒）" in text
    assert "  地点：仓库" in text


def test_cast_line_truncates():
    data = json.loads(json.dumps(FIXTURE))
    data["content"]["characters"] = [
        {"character_id": f"c{i}", "name": f"角色{i}"} for i in range(_MAX_CAST_LINES + 3)
    ]
    text = _render_content_text(parse_content(data))
    assert f"角色{_MAX_CAST_LINES - 1}" in text
    assert f"角色{_MAX_CAST_LINES}" not in text


# ---- FilmMaterial 即时渲染结构（开放二期 Task 6，spec §12.1 拍板 1/8） ----


def test_film_material_text_by_scope(content_fixture):
    """.text 按 scope 即时渲染：content 逐字节 = stage2_material；for_scenes
    子集逐字节 = stage1_chunk_material（统一格式，无旧外层标题）。"""
    from tagplatform.services.content.materials import (
        stage1_chunk_material,
        stage2_material,
    )
    from tagplatform.services.content.rendering import FilmMaterial

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": sid, "description": f"剧情{sid}"})
        for sid in ("s1", "s2")
    ]
    material = FilmMaterial.build(film, {"script"}, None)
    assert material.scope == "content"
    assert material.text == stage2_material(film, {"script"})

    subset = material.for_scenes({"s2"})
    assert subset.scope == "scene"
    assert subset.text == stage1_chunk_material(film, [film.content.scenes[1]], {"script"})
    assert subset.known_ids == {"s2"}
    assert subset.parts == ()


def test_film_material_scene_texts_shape(content_fixture):
    """scene_texts 保持 (sid, 块文本) 元组序（recovery 解包兼容），块含音频行
    （audio=True 语义）——与 stage2 同款全片材料（audio=False）区分。"""
    from tagplatform.services.content.materials import scene_block
    from tagplatform.services.content.rendering import FilmMaterial

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        scene.model_copy(update={"scene_id": sid, "background_music": "低沉弦乐"})
        for sid, scene in zip(("s1", "s2"), film.content.scenes)
    ]
    material = FilmMaterial.build(film, None, ())
    assert [sid for sid, _ in material.scene_texts] == ["s1", "s2"]
    scenes_by_id = {scene.scene_id: scene for scene in film.content.scenes}
    for sid, block in material.scene_texts:
        assert block == scene_block(scenes_by_id[sid], None, audio=True)
        assert block.startswith("- scene_id：")
        assert "背景音乐：低沉弦乐" in block
    assert "背景音乐" not in material.text  # .text 走 stage2（无音频行）
    assert [sid for sid, _ in material.for_scenes({"s2"}).scene_texts] == ["s2"]


def test_for_character_single_target(content_fixture):
    """for_character 恒单角色：material.text 逐字节 = character_material；
    「目标角色：」单行、出场块人物情绪仅目标角色；未知角色 raise ValueError。"""
    import pytest

    from tagplatform.schemas.content import Character, CharacterEmotion
    from tagplatform.services.content.materials import character_material
    from tagplatform.services.content.rendering import FilmMaterial

    film = content_fixture.model_copy(deep=True)
    film.asset.title = "渡口"
    film.content.characters = [
        Character(character_id="c_a", name="甲", description="船长", aliases=["老大"]),
        Character(character_id="c_b", name="乙", description="新船员"),
        Character(character_id="c_c", name="丙", description="医生"),
    ]
    base = film.content.scenes[0]
    film.content.scenes = [
        base.model_copy(update={
            "scene_id": "S01", "description": "甲乙丙同场",
            "character_ids": ["c_a", "c_b", "c_c"],
            "character_emotions": [
                CharacterEmotion(character="甲", emotion="沉稳"),
                CharacterEmotion(character="乙", emotion="紧张"),
                CharacterEmotion(character="丙", emotion="镇定"),
            ],
        }),
        base.model_copy(update={"scene_id": "S02", "description": "甲乙同场", "character_ids": ["c_a", "c_b"]}),
    ]
    material = FilmMaterial.build(film, {"script"}, None)
    mat = material.for_character("c_a")
    assert [c.character_id for c in mat.characters] == ["c_a"]  # characters 恒 1 元组
    assert mat.name_by_id == {"c_a": "甲"} and mat.id_by_name == {"甲": "c_a"}
    assert mat.scene_ids == ("S01", "S02")
    assert mat.material.known_ids == {"S01", "S02"}
    text = mat.material.text
    assert text == character_material(film, film.content.characters[0], {"script"})
    assert "目标角色：\n- 甲：船长，别名：老大" in text
    assert "人物列表：" not in text
    assert "  人物情绪：\n  - 甲：沉稳" in text
    assert "- 乙：紧张" not in text and "- 丙：镇定" not in text  # 第三角色情绪行不出现
    with pytest.raises(ValueError, match="无效或不合格的目标角色"):
        material.for_character("missing")
