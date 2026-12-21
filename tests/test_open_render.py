from tagplatform.services.content.rendering import FilmMaterial, render_scene
from tagplatform.services.generation.open.keyframes import (
    film_frame_parts,
    plan_scene_frames,
)


def test_sparse_modalities(content_fixture, tmp_path):
    scene = content_fixture.content.scenes[0]
    rendered_before = render_scene(scene)
    assert rendered_before.splitlines()[0] == f"- 场景：{scene.scene_id}"
    assert "ms）" not in rendered_before
    scene.description = "  "
    scene.dialogues = []
    assert "剧情描述" not in render_scene(scene)
    assert "台词" not in render_scene(scene)
    assert "影片" not in FilmMaterial.build(content_fixture, {"video"}).text
    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / f"{scene.scene_id}_frame_1.jpg").write_bytes(b"frame")
    parts = film_frame_parts(content_fixture, plan_scene_frames(content_fixture, tmp_path))
    assert parts[1]["type"] == "image_url"
    assert FilmMaterial.build(content_fixture, {"video"}, parts).known_ids == {scene.scene_id}


def test_film_material_for_scenes_filters_text_and_keyframes(content_fixture, tmp_path):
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
    assert "## 影片背景" in subset.text and "## 场景材料" in subset.text
    assert subset.text.index("场景：s1") < subset.text.index("场景：s3")
    assert "场景：s2" not in subset.text and "剧情2" not in subset.text
    assert subset.known_ids == {"s1", "s3"}
    frame_texts = [p["text"] for p in subset.parts if p.get("type") == "text"]
    assert len(subset.parts) == 4
    assert all("s2" not in t for t in frame_texts)
    assert any("s1" in t for t in frame_texts) and any("s3" in t for t in frame_texts)


def test_character_filtering_and_for_characters_material(content_fixture, tmp_path):
    from tagplatform.schemas.content import Character, Dialogue
    from tagplatform.services.content.characters import build_character_index, eligible_character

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

    batch_mat = material.for_characters(["c2", "c1"])
    assert material._characters is not None
    assert material.characters is material._characters
    # 按影片角色表原序排列，标明各自可见场景，不含临时角色编号或路人
    assert batch_mat.name_by_id == {"c1": "林舟", "c2": "沈川"}
    assert batch_mat.id_by_name == {"林舟": "c1", "沈川": "c2"}
    assert batch_mat.scene_ids == ("S01", "S02", "S03")
    assert batch_mat.material.known_ids == {"S01", "S02", "S03"}
    text = batch_mat.material.text
    assert "## 影片背景" in text and "《渡口》" in text
    assert "- 人物：" not in text
    target_section = text.split("## 目标角色", 1)[1].split("## 角色出场场景材料", 1)[0]
    assert "丙路人" not in target_section and "c1" not in target_section
    assert "描述：即将退休的船长\n  - 出场场景：S01、S03" in target_section
    assert "角色编号" not in target_section
    assert "- 姓名：林舟\n  - 描述：即将退休的船长" in target_section
    assert "- 姓名：沈川\n  - 描述：负责核对运单的新船员" in target_section
    # S01 保留原文与路人对白，S04 未进入本批
    assert "丙路人在旁提醒" in text and "风浪太大" in text
    assert "场景：S04" not in text
    frame_texts = [p["text"] for p in batch_mat.material.parts if p.get("type") == "text"]
    assert len(frame_texts) == 3 and all("S04" not in t for t in frame_texts)

    # 关闭 script 模态时仍按原始姓名与描述筛选，但隐藏梗概与角色描述，保留姓名与可见场景
    no_script = FilmMaterial.build(film, {"dialogue"}, ()).for_characters(["c1"])
    assert "剧情梗概" not in no_script.material.text
    assert "即将退休的船长" not in no_script.material.text
    assert "- 姓名：林舟\n  - 出场场景：S01\n" in no_script.material.text
    assert "角色编号" not in no_script.material.text
    assert no_script.material.parts == ()
    # 关闭 script 且仅 dialogue 模态时，S03 无台词无帧，因此仅 S01 可见
    assert no_script.scene_ids == ("S01",)
    assert no_script.material.known_ids == {"S01"}
