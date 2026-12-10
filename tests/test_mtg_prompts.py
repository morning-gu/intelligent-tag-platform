"""开放式生成与 Judge 的材料渲染、模态门控和输出契约。"""
import json
from pathlib import Path

import pytest

from tagplatform.services.generation.open.mtg.prompts import (
    build_generation_messages,
    build_open_scoring_messages,
    build_scene_generation_messages,
    render_content,
    target_generation_batch,
    target_generation_directory,
)
from tagplatform.schemas import parse_content
from tagplatform.schemas.content import Character, CharacterEmotion, DialogueEmotion

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "content_movie.json").read_text(
        encoding="utf-8"))


def _content_with_dialogues(count: int):
    data = json.loads(json.dumps(FIXTURE))
    scene = data["content"]["scenes"][0]
    scene["dialogues"] = [
        {"speaker": f"人物{i}", "speaker_name": f"人物{i}",
         "text": f"第{i}句台词", "start_ms": i, "end_ms": i + 1}
        for i in range(1, count + 1)
    ]
    return parse_content(data)


def _prompt_text(content) -> str:
    messages = build_generation_messages(content, {})
    return "".join(part["text"] for part in messages[0]["content"]
                   if part["type"] == "text")


def test_scene_prompt_uses_target_directory_and_excerpt_goal():
    content = _content_with_dialogues(2)
    scene = content.content.scenes[0]
    base = build_scene_generation_messages(scene, (), content=content, max_tags=1)
    messages = target_generation_directory(
        base, {"dir_id": "dir_event", "path": "情节事件", "scope": "scene"},
        scope="scene", max_tags=1,
    )
    body, tail = [part["text"] for part in messages[0]["content"]]
    assert "第1句台词" in body
    assert "## 目标目录\n路径：情节事件" in tail


def test_film_generation_requires_representativeness_in_both_directory_prompts():
    base = build_generation_messages(_content_with_dialogues(2), {})
    directories = [
        {"dir_id": "dir_mood", "path": "情感氛围", "scope": "content"},
        {"dir_id": "dir_theme", "path": "社会议题", "scope": "content"},
    ]
    single = target_generation_directory(base, directories[0], scope="film", max_tags=5)
    batch = target_generation_batch(base, directories, scope="film", max_tags=5)

    for messages in (single, batch):
        tail = messages[0]["content"][-1]["text"]
        assert "两个不同场景只是最低取证要求" in tail
        assert "不足以代表这部影片的重要特征" in tail


def test_generation_adds_relevant_cast_only_to_the_current_scene():
    content = _content_with_dialogues(1)
    content.content.characters.extend(
        Character(character_id=f"added_{index}", name=f"额外人物{index}")
        for index in range(10)
    )
    content.content.characters[-1].aliases = ["人物1"]
    scene = content.content.scenes[0]
    scene.character_ids = ["added_8"]
    other_scene = scene.model_copy(
        update={"scene_id": "other_scene", "description": "另一场特有描述", "dialogues": []})
    content.content.scenes.append(other_scene)

    local = build_scene_generation_messages(scene, (), content=content, max_tags=1)
    local_body = local[0]["content"][0]["text"]
    background, _, scene_body = local_body.partition("### 当前场景")
    assert content.asset.title in background
    assert "额外人物8" in background and "额外人物9" in background
    assert "额外人物0" not in background
    assert "第1句台词" not in background
    assert "第1句台词" in scene_body
    assert "另一场特有描述" not in local_body
    assert all(name in _prompt_text(content) for name in ("额外人物0", "额外人物9", "另一场特有描述"))

    visual_only = build_scene_generation_messages(
        scene, (), content=content, max_tags=1, modalities={"video"})
    assert content.asset.title not in visual_only[0]["content"][0]["text"]


def test_all_dialogues_reach_the_prompt():
    """6 条台词全部进 prompt（旧行为只渲染前 3 条）。"""
    text = _prompt_text(_content_with_dialogues(6))

    for index in range(1, 7):
        assert f"第{index}句台词" in text


@pytest.mark.parametrize("explicit_emotions", [True, False])
def test_long_film_material_reaches_both_generation_stages_and_judge(explicit_emotions):
    content = _content_with_dialogues(9)
    scene = content.content.scenes[0]
    content.content.summary = "摘要内容" * 350 + "摘要末尾的关键线索"
    scene.description = "场景内容" * 80 + "场景末尾的关键线索"
    if explicit_emotions:
        scene.character_emotions = [CharacterEmotion(character=f"人物{i}", emotion="焦虑")
                                    for i in range(1, 10)]
    else:
        for dialogue in scene.dialogues:
            dialogue.emotion = DialogueEmotion(text_emotion="焦虑")

    scene_body = build_scene_generation_messages(
        scene, (), content=content, max_tags=1)[0]["content"][0]["text"]
    judge_body = build_open_scoring_messages(render_content(content), [])[1]["content"]
    for body in (scene_body, _prompt_text(content), judge_body):
        assert content.content.summary in body
        assert scene.description in body
        assert "人物9（焦虑）" in body
        assert "第9句台词" in body


def test_event_descriptions_stay_out_of_the_prompt():
    """事件描述不进 prompt——与场景描述语义重叠 0.84，只加长度不加信息。"""
    data = json.loads(json.dumps(FIXTURE))
    data["content"]["scenes"][0]["events"] = [
        {"event_id": "event_001", "event_type": "event",
         "description": "这件事只出现在事件里", "participant_ids": []},
    ]

    text = _prompt_text(parse_content(data))

    assert "这件事只出现在事件里" not in text


def test_open_scoring_uses_dialogues_only_when_enabled():
    content = _content_with_dialogues(6)
    messages = build_open_scoring_messages(render_content(content, ("script", "dialogue")), [])
    without_dialogue = build_open_scoring_messages(render_content(content, ("script",)), [])

    assert "scene 只在该标签的 scene_ids 内取证" in messages[0]["content"]
    assert '"quote"' not in messages[0]["content"]
    assert "第1句台词" in messages[1]["content"]
    assert "第1句台词" not in without_dialogue[1]["content"]


def test_judge_prompt_keeps_scene_shape():
    """去台词后场景行、氛围、人物情绪仍在：judge 靠这些判「有没有依据」。"""
    data = json.loads(json.dumps(FIXTURE))
    scene = data["content"]["scenes"][0]
    scene["emotions"] = ["紧张"]
    scene["character_emotions"] = [{"character": "张三", "emotion": "愤怒"}]
    scene["dialogues"] = [{"speaker": "张三", "text": "只在台词里的一句话",
                           "start_ms": 0, "end_ms": 1}]

    text = build_open_scoring_messages(render_content(parse_content(data), ("script",)), [])[1]["content"]

    assert "  氛围：紧张" in text
    assert "  人物情绪：张三（愤怒）" in text
    assert "只在台词里的一句话" not in text
    assert scene["scene_id"] in text


# ---------------------------------------------------------------- 模态门控
#
# `modalities` 是消融实验**唯一**允许变的旋钮（`eval/ablation.py`）。每条
# 断言都要能回答「关掉之后模型到底少看了什么」，否则消融结论无从解释。

def _text_with(content, modalities) -> str:
    messages = build_generation_messages(content, {}, modalities=modalities)
    return "".join(part["text"] for part in messages[0]["content"]
                   if part["type"] == "text")


def test_default_modalities_render_everything():
    """`modalities=None` 必须与全模态集合渲染结果逐字节一致。"""
    content = _content_with_dialogues(3)

    default_text = _text_with(content, None)
    full_text = _text_with(content, frozenset({"video", "script", "dialogue"}))
    assert default_text == full_text
    assert "第1句台词" in default_text


def test_script_off_drops_all_content_text():
    """关掉场景文本 → 文本区整个为空；台词离了场景上下文无处归属，一并去掉。"""
    content = _content_with_dialogues(2)
    messages = build_generation_messages(
        content, {}, modalities=frozenset({"video"}))
    body = "".join(part["text"] for part in messages[0]["content"]
                    if part["type"] == "text")

    assert "第1句台词" not in body
    assert "台词：" not in body
    # 指令区仍在（模型仍要知道"输出什么"），只是没有了内容可读
    assert "## 要求" in body


def test_dialogue_off_keeps_scene_text_but_drops_lines():
    """关掉台词 → 场景描述、氛围都留着，只少 `台词：` 行。"""
    data = json.loads(json.dumps(FIXTURE))
    scene = data["content"]["scenes"][0]
    scene["emotions"] = ["紧张"]
    scene["dialogues"] = [{"speaker": "张三", "text": "不该出现的台词",
                           "start_ms": 0, "end_ms": 1}]
    content = parse_content(data)

    body = _text_with(content, frozenset({"video", "script"}))

    assert "  氛围：紧张" in body
    assert scene["scene_id"] in body
    assert "不该出现的台词" not in body
    assert "台词：" not in body


def test_dialogue_only_sends_lines_with_scene_ids():
    content = _content_with_dialogues(2)
    body = render_content(content, ("dialogue",))
    assert "第1句台词" in body
    assert content.content.scenes[0].scene_id in body
    assert "摘要：" not in body
    assert content.content.scenes[0].description not in body


def test_video_off_drops_image_parts(tmp_path):
    """关掉关键帧 → 帧表被清空，prompt 里不再有任何 `image_url` 块。"""
    frame = tmp_path / "f_001.jpg"
    frame.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
    content = _content_with_dialogues(1)
    frames = {content.content.scenes[0].scene_id: [frame]}

    with_frames = build_generation_messages(content, frames)
    without = build_generation_messages(
        content, frames, modalities=frozenset({"script", "dialogue"}))

    def _image_count(messages) -> int:
        return sum(1 for part in messages[0]["content"]
                   if part["type"] == "image_url")

    # 调用方即使照样传了帧表，关掉 video 也必须清空——不能指望调用方记得
    assert _image_count(with_frames) == 1
    assert _image_count(without) == 0


def test_unknown_modality_raises_instead_of_being_ignored():
    """拼错的模态名必须当场报错：静默当成 full 会让消融结论全错。"""
    content = _content_with_dialogues(1)

    with pytest.raises(ValueError, match="未知模态"):
        build_generation_messages(content, {}, modalities=frozenset({"viedo"}))
    with pytest.raises(ValueError, match="至少要开启一种模态"):
        build_generation_messages(content, {}, modalities=frozenset())
