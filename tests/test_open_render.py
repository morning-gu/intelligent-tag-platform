from tagplatform.services.content.rendering import FilmMaterial
from tagplatform.services.generation.open.keyframes import (
    film_frame_parts,
    plan_scene_frames,
)


def test_sparse_modalities(content_fixture, tmp_path):
    from tagplatform.services.content.materials import scene_block

    scene = content_fixture.content.scenes[0]
    block = scene_block(scene, {"script", "dialogue"})
    assert block.splitlines()[0] == f"- scene_id：{scene.scene_id}"
    assert "ms）" not in block
    scene.description = ""
    scene.dialogues = []
    sparse = scene_block(scene, {"script", "dialogue"})
    assert "场景描述" not in sparse and "台词" not in sparse
    text = FilmMaterial.build(content_fixture, {"video"}).text
    assert "影片标题：" in text  # 统一头恒输出（spec §12.1 拍板 4）
    assert "场景描述" not in text and "台词" not in text
    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / f"{scene.scene_id}_frame_1.jpg").write_bytes(b"frame")
    parts = film_frame_parts(content_fixture, plan_scene_frames(content_fixture, tmp_path))
    assert parts[1]["type"] == "image_url"
    assert FilmMaterial.build(content_fixture, {"video"}, parts).known_ids == {scene.scene_id}


def test_film_material_for_scenes_filters_text_and_keyframes(content_fixture, tmp_path):
    from tagplatform.services.content.materials import stage1_chunk_material

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}", "description": f"剧情{i}"})
        for i in (1, 2, 3)
    ]
    frames = tmp_path / "frames"
    frames.mkdir()
    for sid in ("s1", "s2", "s3"):
        (frames / f"{sid}_frame_1.jpg").write_bytes(f"img-{sid}".encode())
    parts = film_frame_parts(film, plan_scene_frames(film, tmp_path))
    material = FilmMaterial.build(film, {"script", "video"}, parts)

    subset = material.for_scenes({"s3", "s1"})
    assert subset.scope == "scene"
    assert subset.text == stage1_chunk_material(
        film, [film.content.scenes[0], film.content.scenes[2]], {"script", "video"}
    )
    assert "剧情2" not in subset.text
    assert [sid for sid, _ in subset.scene_texts] == ["s1", "s3"]
    assert subset.known_ids == {"s1", "s3"}
    frame_texts = [p["text"] for p in subset.parts if p.get("type") == "text"]
    assert len(subset.parts) == 4
    assert all("s2" not in t for t in frame_texts)
    assert any("s1" in t for t in frame_texts) and any("s3" in t for t in frame_texts)


def test_character_filtering_and_for_character_material(content_fixture, tmp_path):
    from tagplatform.schemas.content import Character, Dialogue
    from tagplatform.services.content.characters import build_character_index, eligible_character
    from tagplatform.services.content.materials import character_material

    film = content_fixture.model_copy(deep=True)
    film.asset.title = "渡口"
    film.content.summary = "渡船停航前最后一次送药。"
    film.content.characters = [
        Character(character_id="c1", name="林舟", description="即将退休的船长"),
        Character(character_id="c2", name=" 沈川 ", description=" 负责核对运单的新船员 "),
        Character(character_id="c_no_desc", name="丙路人", aliases=["别名丙"], actor="演员丙", description="   "),
        Character(character_id="c_no_name", name=None, aliases=["别名丁"], description="有描述但无姓名"),
        Character(character_id="c_none", name="", description=None),
        Character(character_id=" ", name="空ID", description="无效"),
        Character(character_id="c_dup", name="冲突一", description="描述一"),
        Character(character_id="c_dup", name="冲突二", description="描述二"),
        Character(character_id="c_no_scene", name="未出场", description="有完整资料但未出场"),
    ]
    base_scene = film.content.scenes[0]
    film.content.scenes = [
        base_scene.model_copy(
            update={
                "scene_id": "S01",
                "description": "林舟决定履约，丙路人在旁提醒。",
                "character_ids": ["c1", "c1", "c_no_desc"],
                "dialogues": [
                    Dialogue(speaker="c_no_desc", speaker_name="丙路人", text="风浪太大", start_ms=0, end_ms=1000)
                ],
            }
        ),
        base_scene.model_copy(
            update={
                "scene_id": "S02",
                "description": "新船员核对运单。",
                "character_ids": ["c2"],
                "dialogues": [],
            }
        ),
        base_scene.model_copy(
            update={
                "scene_id": "S03",
                "description": "两人一起送药上岛。",
                "character_ids": ["c1", "c2", "c_no_desc"],
                "dialogues": [],
            }
        ),
        base_scene.model_copy(
            update={
                "scene_id": "S04",
                "description": "丙路人独自离开。",
                "character_ids": ["c_no_desc"],
                "dialogues": [],
            }
        ),
    ]

    assert eligible_character(film.content.characters[0]) is True
    assert eligible_character(film.content.characters[2]) is False
    assert eligible_character(film.content.characters[3]) is False

    frames = tmp_path / "frames"
    frames.mkdir()
    for sid in ("S01", "S02", "S03", "S04"):
        (frames / f"{sid}_frame_1.jpg").write_bytes(f"img-{sid}".encode())
    parts = film_frame_parts(film, plan_scene_frames(film, tmp_path))
    material = FilmMaterial.build(film, {"script", "dialogue", "video"}, parts)
    # 角色索引按需构建：未访问角色材料时不提前解析角色列表
    assert material._characters is None

    idx = build_character_index(film, material.known_ids)
    assert not hasattr(idx, "no_material")
    assert [c.character_id for c in idx.eligible] == ["c1", "c2", "c_no_scene"]
    assert [c.character_id for c in idx.usable] == ["c1", "c2"]
    assert idx.by_id["c1"].scene_ids == ("S01", "S03")
    assert idx.skip_reasons == {
        "missing_description": 1,
        "missing_name": 1,
        "missing_name_and_description": 1,
        "invalid_id": 1,
        "duplicate_id": 2,
        "no_usable_material": 1,
    }

    single_mat = material.for_character("c1")
    assert material._characters is not None
    assert material.characters is material._characters
    # 单角色材料（spec §12.1 拍板 8）：characters 恒 1 元组，文本与统一角色材料逐字节一致
    assert [c.character_id for c in single_mat.characters] == ["c1"]
    assert single_mat.name_by_id == {"c1": "林舟"} and single_mat.id_by_name == {"林舟": "c1"}
    assert single_mat.scene_ids == ("S01", "S03")
    assert single_mat.material.known_ids == {"S01", "S03"}
    text = single_mat.material.text
    assert text == character_material(film, film.content.characters[0], {"script", "dialogue", "video"})
    assert "目标角色：\n- 林舟：即将退休的船长" in text
    assert "人物列表：" not in text and "角色编号" not in text
    # S01 保留原文与路人对白，S04 未进入本材料
    assert "丙路人在旁提醒" in text and "风浪太大" in text
    assert "S04" not in text
    frame_texts = [p["text"] for p in single_mat.material.parts if p.get("type") == "text"]
    assert len(frame_texts) == 2 and all("S04" not in t for t in frame_texts)

    # 仅 dialogue 模态时按原始姓名与描述筛选，S03 无台词无帧不可见
    no_script = FilmMaterial.build(film, {"dialogue"}, ()).for_character("c1")
    assert "目标角色：\n- 林舟：即将退休的船长" in no_script.material.text
    assert "人物列表：" not in no_script.material.text
    assert no_script.material.parts == ()
    # 关闭 script 且仅 dialogue 模态时，S03 无台词无帧，因此仅 S01 可见
    assert no_script.scene_ids == ("S01",)
    assert no_script.material.known_ids == {"S01"}


def test_prefix_unified_no_headings(content_fixture):
    """开放 prefix 无帧形态：单 text part = 统一材料，无外层标题（spec §12.1 拍板 4）。"""
    from tagplatform.schemas.content import AudioEvent
    from tagplatform.services.content.materials import stage1_chunk_material
    from tagplatform.services.generation.open.render import prefix

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        scene.model_copy(
            update={
                "background_music": "低沉弦乐",
                "audio_events": [
                    AudioEvent(event_type="ambient", description="雨声淅沥", start_ms=0, end_ms=1000)
                ],
            }
        )
        for scene in film.content.scenes
    ]
    scenes = film.content.scenes
    parts = list(prefix(film, scenes, None, {}, audio=True))
    assert all(not p["text"].startswith("## 影片背景") for p in parts if p["type"] == "text")
    joined = "\n".join(p["text"] for p in parts if p["type"] == "text")
    assert joined.startswith("影片标题：《") and "场景列表：" in joined
    assert "背景音乐：" in joined and "音频事件：" in joined  # audio=True
    assert "## " not in joined
    # 无帧 → 单 part 逐字节取 stage1_chunk_material（R1：不手拼）
    assert len(parts) == 1
    assert parts[0]["text"] == stage1_chunk_material(film, scenes, None)


def test_prefix_frame_interleave_order(content_fixture):
    """帧穿插序 = [text(统一头+block1), 帧(s1), text(block2), 帧(s2)]；尾随 \\n 重建空行。"""
    from tagplatform.services.content.materials import scene_block, stage1_chunk_material
    from tagplatform.services.generation.open.render import prefix

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": sid, "description": f"剧情{sid}"})
        for sid in ("s1", "s2")
    ]
    scenes = film.content.scenes
    frames = {sid: (f"data:image/jpeg;base64,{sid}",) for sid in ("s1", "s2")}
    parts = list(prefix(film, scenes, None, frames, audio=True))
    assert [p["type"] for p in parts] == ["text", "text", "image_url", "text", "text", "image_url"]
    first, second = parts[0]["text"], parts[3]["text"]
    # 首 part 携带统一头 + 场景列表节头 + 首块；块序与帧归属不串位
    assert first.startswith("影片标题：《") and "场景列表：" in first and "scene_id：s1" in first
    assert first.endswith("\n") and not second.endswith("\n")
    assert second == scene_block(scenes[1], None)
    assert parts[1]["text"] == "〔关键帧〕s1 第 1/1 张"
    assert parts[2]["image_url"]["url"] == "data:image/jpeg;base64,s1"
    assert parts[4]["text"] == "〔关键帧〕s2 第 1/1 张"
    assert parts[5]["image_url"]["url"] == "data:image/jpeg;base64,s2"
    # 无帧单 part 与有帧折叠文本（尾随 \n 经 request() join 重建空行）逐字节一致
    unified = stage1_chunk_material(film, scenes, None)
    assert list(prefix(film, scenes, None, {}, audio=True))[0]["text"] == unified
    assert first + "\n" + second == unified


def test_prefix_frame_interleave_order_no_audio(content_fixture):
    """audio=False（stage2 调用点）帧穿插序与 audio=True 版对称：块间空行由
    尾随 \\n 重建，块携带 text parts 折叠 == stage2_material 全文（逐字节）。"""
    from tagplatform.schemas.content import AudioEvent
    from tagplatform.services.content.materials import scene_block, stage2_material
    from tagplatform.services.generation.open.render import prefix

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(
            update={
                "scene_id": sid,
                "description": f"剧情{sid}",
                "background_music": "低沉弦乐",
                "audio_events": [
                    AudioEvent(event_type="ambient", description="雨声淅沥", start_ms=0, end_ms=1000)
                ],
            }
        )
        for sid in ("s1", "s2")
    ]
    scenes = film.content.scenes
    frames = {sid: (f"data:image/jpeg;base64,{sid}",) for sid in ("s1", "s2")}
    parts = list(prefix(film, scenes, None, frames, audio=False))
    assert [p["type"] for p in parts] == ["text", "text", "image_url", "text", "text", "image_url"]
    first, second = parts[0]["text"], parts[3]["text"]
    # 首 part 携带统一头 + 场景列表节头 + 首块；audio=False 块无音频行
    assert first.startswith("影片标题：《") and "场景列表：" in first and "scene_id：s1" in first
    assert "背景音乐：" not in first and "背景音乐：" not in second
    assert first.endswith("\n") and not second.endswith("\n")
    assert second == scene_block(scenes[1], None, audio=False)
    assert parts[1]["text"] == "〔关键帧〕s1 第 1/1 张"
    assert parts[2]["image_url"]["url"] == "data:image/jpeg;base64,s1"
    assert parts[4]["text"] == "〔关键帧〕s2 第 1/1 张"
    assert parts[5]["image_url"]["url"] == "data:image/jpeg;base64,s2"
    # 无帧单 part 与有帧折叠文本（尾随 \n 经 request() join 重建空行）逐字节一致
    unified = stage2_material(film, None)
    assert "背景音乐：" not in unified
    assert list(prefix(film, scenes, None, {}, audio=False))[0]["text"] == unified
    assert first + "\n" + second == unified


def test_prefix_frame_mixed_subset_interleave(content_fixture):
    """chunk 内仅部分场景有帧：无帧场景的 text part 直接跟上一场景帧 parts
    之后；块携带 text parts 折叠（尾随 \\n 重建恰好一个空行，R1）仍 ==
    stage1_chunk_material 全文（逐字节）。"""
    from tagplatform.services.content.materials import scene_block, stage1_chunk_material
    from tagplatform.services.generation.open.render import prefix

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": sid, "description": f"剧情{sid}"})
        for sid in ("s1", "s2")
    ]
    scenes = film.content.scenes
    parts = list(prefix(film, scenes, None, {"s1": ("data:image/jpeg;base64,s1",)}, audio=True))
    # part 序 = [text(头+block1), (帧1), text(block2)]——s2 无帧标/图片，
    # 其 text part 直接跟 s1 帧 parts 之后
    assert [p["type"] for p in parts] == ["text", "text", "image_url", "text"]
    first, last = parts[0]["text"], parts[3]["text"]
    assert first.startswith("影片标题：《") and "场景列表：" in first and "scene_id：s1" in first
    assert first.endswith("\n") and not last.endswith("\n")
    assert parts[1]["text"] == "〔关键帧〕s1 第 1/1 张"
    assert parts[2]["image_url"]["url"] == "data:image/jpeg;base64,s1"
    assert last == scene_block(scenes[1], None)
    # 尾随 \n 经 request() join 重建块间恰好一个空行，折叠 == 无帧单 part 全文
    unified = stage1_chunk_material(film, scenes, None)
    assert list(prefix(film, scenes, None, {}, audio=True))[0]["text"] == unified
    assert first + "\n" + last == unified


def test_stage2_material_parts_no_audio(content_fixture):
    """proposals(audio=False)（stage2 调用点）组装的 prompt 无背景音乐/音频事件行。"""
    import json
    import re

    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.schemas.content import AudioEvent
    from tagplatform.services.generation.base import (
        GenerationPolicy,
        GenerationSpec,
        OpenGenerationBatch,
    )
    from tagplatform.services.generation.open.render import target_directories
    from tagplatform.services.generation.open.stage1 import run_stage1
    from tagplatform.services.generation.open.stage2 import run_stage2
    from tagplatform.services.tags.library import DIR_DYNAMIC, Directory, TagDef, TagLibrary

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        scene.model_copy(
            update={
                "background_music": "低沉弦乐",
                "audio_events": [
                    AudioEvent(event_type="ambient", description="雨声淅沥", start_ms=0, end_ms=1000)
                ],
            }
        )
        for scene in film.content.scenes
    ]
    catalog = [Directory("d1", "目录甲", DIR_DYNAMIC, "content")]
    targets = target_directories(TagLibrary(catalog, [TagDef("t1", "d1", "词")]), [])
    texts = []

    class Client:
        def complete(self, messages, run_id, json_mode=True):
            system, text = [m["content"] for m in messages]
            texts.append((system, text))
            ids = re.findall(r"^- scene_id：(\S+)$", text, re.M)
            if system.startswith("## 一阶段"):
                rows = [dict(tag="场词", dir="目录甲", scenes=[sid]) for sid in ids]
            else:
                rows = [dict(tag="片词", dir="目录甲", reason="见" + "、".join(ids))]
            return LLMResponse(json.dumps({"tags": rows}), {}, {}, True)

    spec = GenerationSpec("task", "asset", film, GenerationPolicy(), "", "run")
    args = (spec, Client(), targets, OpenGenerationBatch(2, 1), {"script"}, {})
    run_stage2(*args, run_stage1(*args, {}), {})
    stage1_bodies = [t for system, t in texts if system.startswith("## 一阶段")]
    stage2_bodies = [t for system, t in texts if system.startswith("## 二阶段")]
    assert stage1_bodies and stage2_bodies
    assert all("背景音乐：" in t and "音频事件：" in t for t in stage1_bodies)
    assert all("背景音乐：" not in t and "音频事件：" not in t for t in stage2_bodies)
