"""closed scorer 拆分（Phase 1+2）测试：平契约解析 + 材料渲染。

覆盖契约（docs/2026-12-14-closed-scorer-refactor-design.md §4，2026-12-15
拍板 §0-1 全量打分）：
- 平契约元素三键 {tag_id, score, reason}：tag_id int 自动转 str、score
  1-5（bool/非整数拒绝、越界钳位）、reason 非空；
- 完整性：输出 tag_id 集恰等于候选清单——缺失/未知/元素级重复均抛
  LLMParseError；空候选 + 空数组合法；
- require_scene_ref：score>=3 的 reason 须匹配 scene_id 正则；
- 围栏剥离与键控顶层（复用 v4 同一把尺子）。

Task 3 追加（材料渲染 + 多目录候选块，spec §3.3/§3.4、拍板 §0-3/§0-4）：
- relevance 材料：台词随 input_modalities 档位（plot 滤除、plot_dialogue
  保留，台词情绪回推同关）；
- desc 材料：仅描述/氛围/地点（无台词/人物情绪/音乐/声音——仅描述
  模态材料，spec §2.4 台词从 scene 模态拆出）；
- dialogue 材料：仅台词缩进行（tone 空则省），场景行照排；
- 多目录候选块：单个 `## 候选标签` 节、目录头/标签行与
  render_candidate_block 完全同款（单目录入参逐字节相等为门）；
- visual_frame_parts：帧预算三档（正=时长降序前 N 中帧 / 0=空 / 负=
  头中尾三帧）+ 平局稳定排序 + 无帧档门控（拍板 3：帧腿默认关）。
"""

import base64

import pytest

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import (
    AssetInfo, AudioEvent, Character, ContentBody, Dialogue, DialogueEmotion,
    MetaInfo, Scene, TimeRange)
from tagplatform.services.generation import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed.parse import (
    LLMParseError, parse_unified_output)
from tagplatform.services.generation.closed.run_config import ClosedRunConfig
from tagplatform.services.generation.closed.scorer import (
    desc_material, dialogue_material, relevance_material, visual_frame_parts)

def _ok(content, ids, **kw):
    return parse_unified_output(content, ids, **kw)

def test_happy_path_full_coverage():
    out = _ok('{"tags": [{"tag_id": "529", "score": 4, "reason": "scene_003 冲突"}]}',
              ["529"])
    assert out == [{"tag_id": "529", "score": 4, "reason": "scene_003 冲突"}]

def test_int_tag_id_coerced():
    out = _ok('{"tags": [{"tag_id": 571, "score": 2, "reason": "弱关联"}]}', ["571"])
    assert out[0]["tag_id"] == "571"

def test_score_clamped():
    out = _ok('{"tags": [{"tag_id": "1", "score": 7, "reason": "x"},'
              '{"tag_id": "2", "score": 0, "reason": "x"}]}', ["1", "2"])
    assert [e["score"] for e in out] == [5, 1]

def test_bool_score_rejected():
    with pytest.raises(LLMParseError):
        _ok('{"tags": [{"tag_id": "1", "score": true, "reason": "x"}]}', ["1"])

def test_missing_tag_id_rejected():  # 完整性（拍板 1）
    with pytest.raises(LLMParseError, match="未覆盖|缺失"):
        _ok('{"tags": [{"tag_id": "1", "score": 3, "reason": "x"}]}', ["1", "2"])

def test_unknown_tag_id_rejected():
    with pytest.raises(LLMParseError):
        _ok('{"tags": [{"tag_id": "9", "score": 3, "reason": "x"}]}', ["1"])

def test_duplicate_tag_id_rejected():  # Review Focus 2
    body = '{"tags": [{"tag_id": "1", "score": 3, "reason": "x"},' \
           '{"tag_id": "1", "score": 4, "reason": "y"}]}'
    with pytest.raises(LLMParseError):
        _ok(body, ["1"])

def test_bare_object_rejected():  # Review Focus 1
    with pytest.raises(LLMParseError):
        _ok("{}", ["1"])

def test_empty_candidates_allows_empty_array():
    assert _ok('{"tags": []}', []) == []

def test_scene_ref_required_when_score_ge_3():
    with pytest.raises(LLMParseError, match="scene"):
        _ok('{"tags": [{"tag_id": "1", "score": 3, "reason": "无引用"}]}',
            ["1"], require_scene_ref=True)

def test_scene_ref_not_required_when_score_lt_3():
    out = _ok('{"tags": [{"tag_id": "1", "score": 2, "reason": "弱"}]}',
              ["1"], require_scene_ref=True)
    assert out[0]["score"] == 2

def test_fence_stripped():
    out = _ok('```json\n{"tags": [{"tag_id": "1", "score": 3, "reason": "scene_001"}]}\n```',
              ["1"], require_scene_ref=True)
    assert out[0]["tag_id"] == "1"


# ---- Task 3: 多目录候选块 + 材料渲染 ----

def _content() -> ContentJSON:
    """双场景最小 ContentJSON：scene_001 带台词（含台词情绪）与音乐，
    scene_002 带氛围/地点/声音（无台词）——各腿材料差异化断言的依据。

    构造方式搬 tests/test_generation_closed.py 的 _budget_spec（pydantic
    模型直建，不依赖 fixtures/content_movie.json 的单场景解析结果）。
    """
    return ContentJSON(
        schema_version="1.0",
        asset=AssetInfo(asset_id="a1", asset_type="movie", title="示例电影"),
        content=ContentBody(
            summary="影片整体剧情摘要",
            characters=[Character(character_id="c1", name="角色A",
                                  description="主角")],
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
            ],
        ),
        metadata=MetaInfo(source="multimodal_understanding",
                          recognition_status="completed"),
    )


def _spec(input_modalities=None, asset_dir=None) -> GenerationSpec:
    """材料函数测试 spec：_content() 双场景 + 可选输入档位/资产目录。"""
    return GenerationSpec(
        task_id="t", asset_id="a1", content=_content(),
        policy=GenerationPolicy(), prompt_text="", run_id="r",
        library=None, asset_dir=asset_dir,
        input_modalities=input_modalities)


def test_multi_dir_block_single_header():
    from tagplatform.services.generation.closed.tag_block import (
        render_multi_dir_candidate_block)
    text = render_multi_dir_candidate_block([
        ("情绪-积极", "desc1", [("101", "happy", "描述", ())]),
        ("情绪-消极", "desc2", [("102", "sad", "描述", ("down",))]),
    ])
    assert text.count("## 候选标签") == 1
    assert "- tag_id：101" in text and "- tag_id：102" in text
    assert "目录：情绪-消极" in text


def test_multi_dir_block_single_entry_matches_legacy():
    """单目录入参与 render_candidate_block 逐字节同款（「完全同款」的门）。"""
    from tagplatform.services.generation.closed.tag_block import (
        render_candidate_block, render_multi_dir_candidate_block)
    one = ("情绪-积极", "desc1", [("101", "happy", "描述", ("别名一",))])
    assert (render_multi_dir_candidate_block([one])
            == render_candidate_block(*one))


def test_desc_material_excludes_dialogue():
    mat = desc_material(_spec())
    assert "台词：" not in mat and "氛围：" in mat


def test_desc_material_only_description_modality():
    """desc 材料 = 仅描述模态：场景行 + 氛围/地点缩进行，其余明细全无。"""
    mat = desc_material(_spec())
    assert "《示例电影》" in mat and "摘要：影片整体剧情摘要" in mat
    assert "人物：角色A（主角）" in mat
    assert "- scene_001 [120000-180000] 两名人物在仓库中发生激烈争执" in mat
    assert "  氛围：压抑、孤独" in mat and "  地点：雨夜街头" in mat
    assert "人物情绪：" not in mat  # 台词情绪回推不进描述腿
    assert "音乐：" not in mat and "声音：" not in mat


def test_dialogue_material_only_dialogue():
    mat = dialogue_material(_spec())
    assert "台词：" in mat and "氛围：" not in mat and "音乐：" not in mat


def test_dialogue_material_line_format():
    """台词行 `{speaker}（{tone}）：{text}`，tone 空则省；场景行照排。"""
    mat = dialogue_material(_spec())
    assert "  台词：角色A（愤怒）：你为什么要背叛我？" in mat
    assert "  台词：角色B：我没有。" in mat  # 无情绪 → 括号整体省略
    assert "- scene_001 [120000-180000] 两名人物在仓库中发生激烈争执" in mat
    assert "- scene_002 [200000-260000] 角色A独自在雨夜街头徘徊" in mat
    assert "声音：" not in mat and "人物情绪：" not in mat


def test_relevance_material_follows_modality():
    full = relevance_material(_spec(input_modalities=None))
    plot = relevance_material(_spec(input_modalities=frozenset({"plot"})))
    assert "台词：" in full and "台词：" not in plot


def test_relevance_material_plot_closes_emotion_backfill():
    """拍板 4 深层：plot 档不只滤台词行，台词情绪回推（人物情绪行）同关。"""
    full = relevance_material(_spec(input_modalities=None))
    plot = relevance_material(_spec(input_modalities=frozenset({"plot"})))
    assert "人物情绪：角色A（愤怒）" in full
    assert "人物情绪：" not in plot
    # 场景感知描述（氛围/地点/音乐/声音）不受档位影响照常保留
    assert "音乐：低沉弦乐" in plot and "氛围：压抑、孤独" in plot


def _frame_spec(tmp_path, durations_ms=(60_000, 50_000, 40_000, 30_000),
                input_modalities=None) -> GenerationSpec:
    """帧预算测试 spec：n 场景（时长各异）+ frames/ 下每场景 5 帧。

    搬 tests/test_generation_closed.py 的 _budget_spec 构造（帧文件名
    scene_XXX_frame_N.png 为 content/frames.read_scene_frames 的契约），
    唯 cfg 显式传入（scorer 材料函数不读 settings）。
    """
    content = ContentJSON(
        schema_version="1.0",
        asset=AssetInfo(asset_id="a1", asset_type="movie", title="示例电影"),
        content=ContentBody(
            summary="摘要",
            scenes=[Scene(scene_id=f"scene_{i:03d}",
                          time_range=TimeRange(start_ms=0, end_ms=duration))
                    for i, duration in enumerate(durations_ms, start=1)]),
        metadata=MetaInfo(source="multimodal_understanding",
                          recognition_status="completed"))
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    for i in range(1, len(durations_ms) + 1):
        for n in range(1, 6):
            (frames_dir / f"scene_{i:03d}_frame_{n}.png").write_bytes(
                f"s{i}f{n}".encode())
    return GenerationSpec(
        task_id="t", asset_id="a1", content=content,
        policy=GenerationPolicy(), prompt_text="", run_id="r",
        library=None, asset_dir=tmp_path,
        input_modalities=input_modalities)


def _frame_bytes(img_part: dict) -> bytes:
    return base64.b64decode(img_part["image_url"]["url"].split(",", 1)[1])


def test_visual_frame_parts_budget(tmp_path):
    """v11 帧预算正档：有帧场景按时长降序取前 N、每场景 1 张中帧。"""
    spec = _frame_spec(tmp_path)
    parts = visual_frame_parts(spec, ClosedRunConfig(frame_budget=2))
    imgs = [p for p in parts if p["type"] == "image_url"]
    labels = [p["text"] for p in parts if p["type"] == "text"]
    assert len(imgs) == 2  # 预算生效
    assert all("第 1/1 张" in t for t in labels)  # 每场景一帧
    # 时长降序前 2 = scene_001(60s)/scene_002(50s)；5 帧取中帧 frame_3
    assert {_frame_bytes(p) for p in imgs} == {b"s1f3", b"s2f3"}


def test_visual_frame_parts_budget_zero_and_negative(tmp_path):
    """帧预算边界：0 = 纯文本空 parts；负 = 旧 v8 头/中/尾三帧全量。"""
    spec = _frame_spec(tmp_path)
    assert visual_frame_parts(spec, ClosedRunConfig(frame_budget=0)) == []
    parts = visual_frame_parts(spec, ClosedRunConfig(frame_budget=-1))
    imgs = [p for p in parts if p["type"] == "image_url"]
    labels = [p["text"] for p in parts if p["type"] == "text"]
    assert len(imgs) == 12  # 4 场景 × 头/中/尾
    assert any("第 1/3 张" in t for t in labels)
    assert {_frame_bytes(p) for p in imgs} == {
        b"s1f1", b"s1f3", b"s1f5", b"s2f1", b"s2f3", b"s2f5",
        b"s3f1", b"s3f3", b"s3f5", b"s4f1", b"s4f3", b"s4f5"}


def test_visual_frame_parts_modality_gate_and_no_frames(tmp_path):
    """无帧档门控（拍板 3）：input_modalities 不含 frame → 空列表（帧
    定位与编码整体缺席）；无帧目录（asset_dir=None）同样空 parts。"""
    spec = _frame_spec(tmp_path, input_modalities=frozenset({"plot", "dialogue"}))
    assert visual_frame_parts(spec, ClosedRunConfig(frame_budget=2)) == []
    assert visual_frame_parts(_spec(), ClosedRunConfig(frame_budget=2)) == []


def test_visual_frame_parts_tie_and_frameless(tmp_path):
    """平局稳定排序（同时长取场景序靠前者）+ 无帧场景跳过。"""
    # scene_001/002 同时长 60s；scene_003 无帧（时长最长 90s 也跳过）
    spec = _frame_spec(tmp_path, durations_ms=(60_000, 60_000, 90_000))
    for n in range(1, 6):
        (tmp_path / "frames" / f"scene_003_frame_{n}.png").unlink()
    parts = visual_frame_parts(spec, ClosedRunConfig(frame_budget=1))
    imgs = [p for p in parts if p["type"] == "image_url"]
    assert len(imgs) == 1
    assert _frame_bytes(imgs[0]) == b"s1f3"  # 平局 → 场景序靠前的 scene_001
