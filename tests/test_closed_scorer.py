"""closed scorer 拆分（Phase 1+2）测试：平契约解析 + 材料渲染。

覆盖契约（2026-12-15
拍板 §0-1 全量打分）：
- 平契约元素三键 {tag_id, score, reason}：tag_id int 自动转 str、score
  1-5（bool/非整数拒绝、越界钳位）、reason 非空；
- 完整性：输出 tag_id 集恰等于候选清单——缺失/未知/元素级重复均抛
  LLMParseError；空候选 + 空数组合法；
- scene 引用 best-effort（2026-12-15 真跑拍板方案 3）：score>=3 缺场景
  引用不再硬拒——提取端对无引用 reason 产出空 evidence；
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

Task 5 追加（MockLLM v5 腿输出，spec §3.5）：五段式 prompt 识别（
「# 评分标准」+「# 标签列表」双互斥锚，先于 v4 `## 候选标签` 判）→
平契约 mock 全量打分；分数哈希键 scorer_rel|… / scorer_evi|{leg}|…
钉住（腿判别经 goal 节 modality_name 词表）、无场景行钳 2、mock 输出
过 parse_unified_output 尺子与 v4 路径零改动。

Task 6 追加（relevance 腿 score_relevance，spec §4.2/§4.3）：全候选
按 relevance_batch 切批（尾批不足照常、空候选不调用）；五段式 prompt
五槽组装（format 槽空参 .format() 反转义的承重约定 + 纯文本消息）；
v7 双次尝试（attempt 2 = prompt + SCORER_RETRY_HINT、传输失败
RuntimeError、两败 LLMParseError）；trace note_batch(dir_id="relevance")
+ resolve(tag_id, "scored") 中间态；返回候选序汇总（与模型输出序无关）。

Task 7 追加（证据腿 + Evidence 提取 + Sevi 融合，spec §4.2/§5.3/拍板
§0-3/§0-7）：三腿 score_evidence（desc/dialogue/visual，modality_name
词表注入 goal；visual 腿 text part = desc_material——T7 ruling ②，场景
行承载 scene_id 引用与 mock 出分；帧消息形状镜像 producer 的条件形状）；
过门判定 dict 只有 tag_id——目录/标签信息全查 spec.library（T7 判决
A 案：tag(tag_id)→TagDef→directory(dir_id)，库缺席回退「未分类」+名称
=tag_id）；证据腿 trace 只 note_batch(dir_id=f"evi_{leg}")、不 resolve；
dialogue_material 台词行上限 3/场景（T7 ruling ①，镜像 assemble
_MAX_DIALOGUE_LINES）；extract_evidence 正则提证去重保序+未知场景跳过；
fuse_sevi 按启用腿（scores 中且 w>0）归一后 Σ w·(score−1)/4（计划原文
期望 0.5 系笔误，修正为 0.75——处置沿 T4 计划笔误先例）。

终审 Minor 3 追加（2026-12-15，漂移哨兵）：跨模块手抄逐字对齐的两处
双胞胎各设一把锁——_pick_head_mid_tail（scorer 副本 ↔ producer 原件，
同帧序列同选）与证据腿词表（scorer._EVIDENCE_LEGS ↔ mock.
_SCORER_MODALITY_LEGS，互转相等）。锁只防漂移，不新增行为。
"""

import base64
import json

import pytest

from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.capabilities.llm.mock import _SCORER_MODALITY_LEGS
from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import (
    AssetInfo, AudioEvent, Character, ContentBody, Dialogue, DialogueEmotion,
    MetaInfo, Scene, TimeRange)
from tagplatform.services.generation import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed.parse import (
    LLMParseError, parse_unified_output)
from tagplatform.services.generation.closed.producer import (
    _pick_head_mid_tail as _producer_pick_head_mid_tail)
from tagplatform.services.generation.closed.recall import RecallCandidate
from tagplatform.services.generation.closed.run_config import ClosedRunConfig
from tagplatform.services.generation.closed.scorer import (
    _EVIDENCE_LEGS, _batch_splits, _pick_head_mid_tail, desc_material,
    dialogue_material, extract_evidence, fuse_sevi, relevance_material,
    score_evidence, score_relevance, visual_frame_parts)
from tagplatform.services.generation.trace import ProduceTrace, TraceCandidate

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

def test_scene_ref_missing_no_longer_rejects():
    # 2026-12-15 真跑拍板（方案 3）：score>=3 缺场景引用不再硬拒——
    # Qwen3.8-27B 对氛围/风格类标签稳定写全片论述不引场景（重试也不补），
    # 硬校验成批杀片；软化为 best-effort（提取端对无引用 reason 产出空
    # evidence，审计降级、指标路径零影响）。
    out = _ok('{"tags": [{"tag_id": "1", "score": 3, "reason": "无引用"}]}',
              ["1"])
    assert out[0]["score"] == 3

def test_score_lt_3_with_ref_also_fine():
    out = _ok('{"tags": [{"tag_id": "1", "score": 2, "reason": "弱"}]}',
              ["1"])
    assert out[0]["score"] == 2

def test_fence_stripped():
    out = _ok('```json\n{"tags": [{"tag_id": "1", "score": 3, "reason": "scene_001"}]}\n```',
              ["1"])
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


def _spec(input_modalities=None, asset_dir=None, library=None) -> GenerationSpec:
    """材料函数测试 spec：_content() 双场景 + 可选输入档位/资产目录/标签库。"""
    return GenerationSpec(
        task_id="t", asset_id="a1", content=_content(),
        policy=GenerationPolicy(), prompt_text="", run_id="r",
        library=library, asset_dir=asset_dir,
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


def test_group_tags_by_dir_first_seen_order_and_directory_headers():
    """标签按目录聚合（direct_select 标签块的入口）：目录顺序 = 标签里
    首次出现的顺序（夹具的目录表序 d_b 在前、标签表序 a1 在前，输出以
    a1 所在目录打头），组内保持输入序；目录头取库内的目录名与描述，
    标签行为 (tag_id, 标签名, 描述, 别名)。"""
    from tagplatform.services.generation.closed.tag_block import (
        group_tags_by_dir)
    from tagplatform.services.tags.library import Directory, TagDef, TagLibrary
    library = TagLibrary(
        dirs=[Directory(dir_id="d_b", dir_name="情绪-消极", description="desc2"),
              Directory(dir_id="d_a", dir_name="情绪-积极", description="desc1")],
        tags=[TagDef(tag_id="101", dir_id="d_a", tag_name="happy",
                     description="快乐"),
              TagDef(tag_id="102", dir_id="d_b", tag_name="sad",
                     description="悲伤", aliases=("down",)),
              TagDef(tag_id="103", dir_id="d_b", tag_name="tense",
                     description="紧张")])
    assert group_tags_by_dir(library, library.tags()) == [
        ("情绪-积极", "desc1", [("101", "happy", "快乐", ())]),
        ("情绪-消极", "desc2", [("102", "sad", "悲伤", ("down",)),
                               ("103", "tense", "紧张", ())]),
    ]


def test_group_tags_by_dir_falls_back_for_missing_directory():
    """目录不在库里（或调用方没有库）→ 目录头回退「未分类」+ 空描述，
    标签行照常给出（目录缺失不丢标签）。"""
    from tagplatform.services.generation.closed.tag_block import (
        group_tags_by_dir)
    from tagplatform.services.tags.library import Directory, TagDef, TagLibrary
    orphan = TagDef(tag_id="x", dir_id="ghost", tag_name="游离",
                    description="d", aliases=("a",))
    library = TagLibrary(dirs=[Directory(dir_id="d", dir_name="目录")], tags=[])
    expected = [("未分类", "", [("x", "游离", "d", ("a",))])]
    assert group_tags_by_dir(library, [orphan]) == expected
    assert group_tags_by_dir(None, [orphan]) == expected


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


# ---- Task 5: MockLLM v5 腿输出 ----

_V5_MATERIAL = "\n".join([
    "《示例电影》",
    "摘要：影片整体剧情摘要",
    "人物：角色A（主角）",
    "- scene_001 [0-1000] 两名人物在仓库中争执",
    "- scene_002 [1000-2000] 角色A独自在雨夜街头徘徊",
])


def _build_v5_prompt(goal, stand, tags, material):
    """手拼五段式 v5 腿 prompt（Task 6 组装器未成——同形替代品）。

    五槽经 SCORER_TEMPLATE_TEXT 原生 format：goal/stand 直取模板常量
    （自身无花括号）；tags 槽走 render_multi_dir_candidate_block（Task 3
    渲染器，Task 6 的同款注入路径——`## 候选标签` 块落在「# 标签列表」
    节内，v4 标志与 v5 锚同场的现实形态）；format 槽先
    SCORER_FORMAT_SCENE_REF.format() 空参反转义（T2 实测：format 值不经
    二次 str.format，双写花括号须先还原成模型实际看到的单花括号）。
    """
    from tagplatform.capabilities.prompts.templates import (
        SCORER_FORMAT_SCENE_REF, SCORER_TEMPLATE_TEXT)
    from tagplatform.services.generation.closed.tag_block import (
        render_multi_dir_candidate_block)
    return SCORER_TEMPLATE_TEXT.format(
        goal=goal, stand=stand,
        tags=render_multi_dir_candidate_block(
            [("情绪-测试", "测试目录",
              [(tag_id, name, "标签描述", ()) for tag_id, name in tags])]),
        input=material, format=SCORER_FORMAT_SCENE_REF.format())


def _build_relevance_prompt_for_test(tags):
    from tagplatform.capabilities.prompts.templates import (
        SCORER_GOAL_RELEVANCE_CONTENT, SCORER_STAND_RELEVANCE)
    return _build_v5_prompt(SCORER_GOAL_RELEVANCE_CONTENT,
                            SCORER_STAND_RELEVANCE, tags, _V5_MATERIAL)


def _build_evidence_prompt_for_test(tags, modality_name):
    from tagplatform.capabilities.prompts.templates import (
        SCORER_GOAL_EVIDENCE_CONTENT, SCORER_STAND_EVIDENCE)
    return _build_v5_prompt(
        SCORER_GOAL_EVIDENCE_CONTENT.format(modality_name=modality_name),
        SCORER_STAND_EVIDENCE, tags, _V5_MATERIAL)


def test_mock_scorer_output_full_coverage():
    """must-score-all：候选全 tag_id 皆元素（无按 tag_id 抽签跳过——模式 A
    的 ~40% 选中抽签已随 v4 臂退役）。"""
    from tagplatform.capabilities.llm.mock import _scorer_output
    tags = [("101", "happy"), ("102", "sad"), ("103", "calm"),
            ("104", "tense"), ("105", "mellow"), ("106", "wild")]
    out = _scorer_output(_build_relevance_prompt_for_test(tags), "run-x")
    ids = [e["tag_id"] for e in out["tags"]]
    assert set(ids) == {tag_id for tag_id, _ in tags}
    assert len(ids) == len(tags)  # 无重复元素
    for e in out["tags"]:
        assert set(e) == {"tag_id", "score", "reason"}  # 平契约三键
        assert 1 <= e["score"] <= 5 and e["reason"]
        # 有场景行 → 分数 4/5（>=3）→ reason 引真实 scene_id（契约镜像）
        assert e["reason"] in {
            f"mock 判定理由：{e['tag_id']}（scene_001）",
            f"mock 判定理由：{e['tag_id']}（scene_002）"}


def test_mock_scorer_output_deterministic():
    from tagplatform.capabilities.llm.mock import _scorer_output
    prompt = _build_relevance_prompt_for_test([("101", "happy"), ("102", "sad")])
    assert _scorer_output(prompt, "run-x") == _scorer_output(prompt, "run-x")


def test_mock_scorer_output_hash_keys_pinned():
    """分数哈希键钉住（接口契约）：relevance `scorer_rel|{run}|{tag}`、
    证据腿 `scorer_evi|{leg}|{run}|{tag}`——腿判别经 goal 文案的
    modality_name（场景描述/台词/视觉三词表）。"""
    from tagplatform.capabilities.llm.mock import _score_five_point, _scorer_output
    tags = [("101", "happy"), ("102", "sad")]
    rel = _scorer_output(_build_relevance_prompt_for_test(tags), "run-x")
    assert {e["tag_id"]: e["score"] for e in rel["tags"]} == {
        tag_id: _score_five_point(f"scorer_rel|run-x|{tag_id}")
        for tag_id, _ in tags}
    for modality_name, leg in (("场景描述", "desc"), ("场景台词", "dialogue"),
                               ("场景视觉", "visual")):
        evi = _scorer_output(
            _build_evidence_prompt_for_test(tags, modality_name), "run-x")
        assert {e["tag_id"]: e["score"] for e in evi["tags"]} == {
            tag_id: _score_five_point(f"scorer_evi|{leg}|run-x|{tag_id}")
            for tag_id, _ in tags}, leg


def test_mock_scorer_output_no_scene_clamped_low():
    """无场景行（title-only 材料）：score 钳低 <=2（score>=3 须引
    scene_id 的契约镜像——Task 6 以 require_scene_ref=True 解析，mock
    不合规会被自己的输出反噬），reason 省略场景引用括号。"""
    from tagplatform.capabilities.llm.mock import _scorer_output
    from tagplatform.capabilities.prompts.templates import (
        SCORER_GOAL_RELEVANCE_CONTENT, SCORER_STAND_RELEVANCE)
    prompt = _build_v5_prompt(
        SCORER_GOAL_RELEVANCE_CONTENT, SCORER_STAND_RELEVANCE,
        [("101", "happy"), ("102", "sad")],
        "《示例电影》\n摘要：title-only 资产，无场景行")
    out = _scorer_output(prompt, "run-y")
    assert {e["tag_id"] for e in out["tags"]} == {"101", "102"}  # 全量照打
    for e in out["tags"]:
        assert e["score"] <= 2
        assert e["reason"] == f"mock 判定理由：{e['tag_id']}"


def test_mock_scorer_output_empty_candidates():
    from tagplatform.capabilities.llm.mock import _scorer_output
    from tagplatform.capabilities.prompts.templates import (
        SCORER_GOAL_RELEVANCE_CONTENT, SCORER_STAND_RELEVANCE)
    prompt = _build_v5_prompt(SCORER_GOAL_RELEVANCE_CONTENT,
                              SCORER_STAND_RELEVANCE, [], _V5_MATERIAL)
    assert _scorer_output(prompt, "run-x") == {"tags": []}


def test_mock_scorer_output_passes_unified_parse():
    """mock 输出过 parse_unified_output 尺子——Task 6 组装+解析闭环的
    前置保证；无场景档 score<=2 同样合法。"""
    import json

    from tagplatform.capabilities.llm.mock import _scorer_output
    from tagplatform.capabilities.prompts.templates import (
        SCORER_GOAL_RELEVANCE_CONTENT, SCORER_STAND_RELEVANCE)
    tags = [("101", "happy"), ("102", "sad")]
    prompts = (_build_relevance_prompt_for_test(tags),
               _build_evidence_prompt_for_test(tags, "场景描述"),
               _build_v5_prompt(
                   SCORER_GOAL_RELEVANCE_CONTENT, SCORER_STAND_RELEVANCE,
                   tags, "《示例电影》\n摘要：title-only 资产，无场景行"))
    for prompt in prompts:
        out = _scorer_output(prompt, "run-x")
        parsed = parse_unified_output(json.dumps(out, ensure_ascii=False),
                                      [tag_id for tag_id, _ in tags])
        assert {e["tag_id"] for e in parsed} == {"101", "102"}


def test_mock_dispatch_routes_v5_before_closed():
    """complete 分发：五段式 prompt 走 v5 平契约——「# 标签列表」节内的
    多目录候选块含 `## 候选标签` 节头（v4 模式 A 的旧标志串），双锚判别
    不受其干扰（模式 A 已退役，此处钉 v5 双锚对该形态照常路由）。"""
    import json

    from tagplatform.capabilities.llm.mock import MockLLMClient
    prompt = _build_relevance_prompt_for_test([("101", "happy")])
    resp = MockLLMClient().complete(
        [{"role": "user", "content": prompt}], "run-x")
    items = json.loads(resp.content)["tags"]
    assert items and set(items[0]) == {"tag_id", "score", "reason"}


def test_mock_v4_prompt_no_longer_served():
    """v4 形态 prompt（无「# 评分标准」节头）不再被分流：模式 A 已随
    Phase 5 legacy 臂退役（2026-12-16）——v4 模板常量已删（Task 3），
    此处以同构假体（导语 + 「## 影视内容」节 + 拼接的「## 候选标签」
    块、无 v5 五段式节头）钉 v4 形态落默认空输出 {"tags": []}（真实
    链路不再产生该形态的生成 prompt，此为退役锚）。"""
    import json

    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.services.generation.closed.tag_block import (
        splice_candidate_block)
    prompt = splice_candidate_block(
        "你是影视内容标签专家。\n\n## 影视内容\n摘要：正文",
        "## 候选标签\n- tag_id：t1 标签名称：悲伤\n")
    resp = MockLLMClient().complete(
        [{"role": "user", "content": prompt}], "run-v4")
    assert json.loads(resp.content) == {"tags": []}


# ---- Task 6: relevance 腿 score_relevance ----

def _mock_llm():
    from tagplatform.capabilities.llm.mock import MockLLMClient
    return MockLLMClient()


def _candidates(n):
    """n 条召回候选（RecallCandidate 真实形状——producer 同款对象）。

    tag_id 自 101 起；dir_id 在 d1/d2 间交替，钉住「本批按 dir 聚合」的
    多目录块路径（_group 批次内跨目录）。
    """
    return [RecallCandidate(
        tag_id=str(101 + i), tag_name=f"标签{i}", tag_type="情绪",
        description=f"标签 {i} 的描述", dir_id="d1" if i % 2 == 0 else "d2",
        scope="content", score=0.42, aliases=(f"别名{i}",))
        for i in range(n)]


def _cfg():
    """v5 缺省配置（relevance_batch=10，2026-12-16 缺省翻转；scorer 臂
    选择字段 Phase 5 已删，ClosedRunConfig 缺省即 v5 路径）。"""
    return ClosedRunConfig()


def _full_body():
    """全量合规输出（tag 序故意倒排——钉住返回候选序与模型输出序无关）。"""
    return json.dumps({"tags": [
        {"tag_id": "102", "score": 2, "reason": "弱关联"},
        {"tag_id": "101", "score": 4, "reason": "scene_001 争执展现冲突"}]},
        ensure_ascii=False)


def _drop_one_body():
    """缺 102 的输出（完整性违规 → 首败重试的触发器）。"""
    return json.dumps({"tags": [
        {"tag_id": "101", "score": 4, "reason": "scene_001 争执展现冲突"}]},
        ensure_ascii=False)


def _dup_body():
    """第 2 个元素写成 101（重复违规——676/666 近形 id 混淆的触发器形态）。"""
    return json.dumps({"tags": [
        {"tag_id": "101", "score": 4, "reason": "scene_001 争执展现冲突"},
        {"tag_id": "101", "score": 2, "reason": "弱关联"}]},
        ensure_ascii=False)


def _bad_body():
    return "不是 JSON 的坏输出"


def _single_body():
    """单标签（101）合规输出（单标签证据腿桩用——101/102 双标签体对
    单候选批是「候选清单外 tag_id」解析失败）。"""
    return json.dumps({"tags": [
        {"tag_id": "101", "score": 4, "reason": "scene_001 争执展现冲突"}]},
        ensure_ascii=False)


class _FlakyLLM:
    """脚本化 LLM 桩：按序吐出预定响应，记录每次收到的请求。

    bodies 每项为 str（成功响应的 content）或 None（传输失败——
    LLMResponse(ok=False)，模拟端点断连/退避耗尽后的 client 层返回）。
    """

    def __init__(self, bodies):
        self._bodies = list(bodies)
        self.requests = []

    def complete(self, messages, run_id, json_mode=True):
        self.requests.append(messages)
        body = self._bodies.pop(0)
        if body is None:
            return LLMResponse(content="", usage={},
                               raw={"error": "mock 传输失败"}, ok=False)
        return LLMResponse(content=body, usage={}, raw={}, ok=True)


def test_score_relevance_covers_all_candidates():
    verdicts = score_relevance(_mock_llm(), _spec(), _candidates(3), _cfg(), None)
    assert {v["tag_id"] for v in verdicts} == {"101", "102", "103"}


def test_score_relevance_retry_on_missing_tag():
    # stub llm：第一次返回缺 102，第二次全量 → 成功且 parse_retried 记录
    stub = _FlakyLLM([_drop_one_body(), _full_body()])
    tr = ProduceTrace()
    verdicts = score_relevance(stub, _spec(), _candidates(2), _cfg(), tr)
    assert len(verdicts) == 2 and tr.snapshot()["batches"][0]["parse_retried"]
    # 候选序（_full_body 故意倒排 102 在前——汇总序仍随候选序）
    assert [v["tag_id"] for v in verdicts] == ["101", "102"]


def test_score_relevance_loud_failure():
    # 3 轮全败仍响亮失败（2026-12-17 2→3 轮加固；三份坏输出恰好耗尽
    # 三轮，requests==3 钉住不超额重调）
    stub = _FlakyLLM([_bad_body(), _bad_body(), _bad_body()])
    with pytest.raises(LLMParseError):
        score_relevance(stub, _spec(), _candidates(2), _cfg(), None)
    assert len(stub.requests) == 3


def test_small_pool_single_batch():  # Review Focus 5
    assert len(_batch_splits(_candidates(3), batch=25)) == 1


def test_score_relevance_prompt_contract():
    """prompt 组装契约（T2 承重约定）：五段式模板五槽注入——goal/stand
    直取常量；tags 槽 = 本批按 dir 聚合的多目录块（目录名查 spec.library）；
    input 槽 = relevance_material；format 槽先空参 .format() 反转义（
    直接代入会把 {{}} 双写花括号漏进最终 prompt）。消息纯文本单条
    user（relevance 腿无帧，拍板 2/3）。"""
    from tagplatform.capabilities.prompts.templates import (
        SCORER_FORMAT_SCENE_REF, SCORER_GOAL_RELEVANCE_CONTENT,
        SCORER_STAND_RELEVANCE)
    from tagplatform.services.tags.library import Directory, TagLibrary
    stub = _FlakyLLM([_full_body()])
    spec = _spec(library=TagLibrary(
        [Directory("d1", "情绪-积极", description="正面情绪标签"),
         Directory("d2", "情绪-消极")], []))
    score_relevance(stub, spec, _candidates(2), _cfg(), None)
    assert len(stub.requests) == 1
    messages = stub.requests[0]
    assert [m["role"] for m in messages] == ["user"]
    text = messages[0]["content"]
    assert isinstance(text, str)  # 纯文本（无帧 parts）
    assert text.startswith(f"# 目标\n{SCORER_GOAL_RELEVANCE_CONTENT}")
    assert f"# 评分标准\n{SCORER_STAND_RELEVANCE}" in text
    assert SCORER_FORMAT_SCENE_REF.format() in text  # format 槽已反转义
    assert "{{" not in text  # 双写花括号不得漏进最终 prompt
    assert "目录：情绪-积极" in text and "目录：情绪-消极" in text
    assert "- tag_id：101 标签名称：标签0" in text
    assert "- tag_id：102 标签名称：标签1" in text


def test_score_relevance_retry_hint_targeted():
    """重试 hint 定向化（2026-12-17 加固，676/666 近形 id 混淆两轮全败
    烧片实锤）：attempt ≥2 的 prompt = 原 prompt + SCORER_RETRY_HINT +
    定向违规注记——注记含上次违规原文与本批候选 id 序（第 k 元素 ↔
    第 k 候选映射，hint 仍以 \\n\\n 起头）。"""
    from tagplatform.capabilities.prompts.templates import SCORER_RETRY_HINT
    stub = _FlakyLLM([_drop_one_body(), _full_body()])
    score_relevance(stub, _spec(), _candidates(2), _cfg(), None)
    assert len(stub.requests) == 2
    text = stub.requests[1][0]["content"]
    assert text.startswith(
        stub.requests[0][0]["content"] + SCORER_RETRY_HINT)
    assert "缺失 tag_id: ['102']" in text  # 上次违规原文进注记
    assert "1.101、2.102" in text  # 本批候选 id 序


def test_score_relevance_retry_hint_on_dup_tag():
    """重复违规（近形 id 混淆形态）同样定向：注记携带「tag_id 重复」
    违规原文——模型获知出错元素位置与正确候选序后定点纠错。"""
    stub = _FlakyLLM([_dup_body(), _full_body()])
    tr = ProduceTrace()
    verdicts = score_relevance(stub, _spec(), _candidates(2), _cfg(), tr)
    assert [v["tag_id"] for v in verdicts] == ["101", "102"]
    assert tr.snapshot()["batches"][0]["parse_retried"]
    assert "tag_id 重复: '101'" in stub.requests[1][0]["content"]


def test_score_relevance_third_attempt_rescues():
    """解析重试 2→3 轮（2026-12-17）：前两次解析失败、第三次成功 →
    整批救回（旧实现两轮即整片失败，是 Changeling 连续重试波全败的
    放大器）。"""
    stub = _FlakyLLM([_bad_body(), _bad_body(), _full_body()])
    verdicts = score_relevance(stub, _spec(), _candidates(2), _cfg(), None)
    assert [v["tag_id"] for v in verdicts] == ["101", "102"]
    assert len(stub.requests) == 3


def test_score_relevance_splits_by_relevance_batch():
    """批切与 trace 批次上报：relevance_batch 连续切片（尾批不足照常）、
    note_batch 记 dir_id="relevance" + 批序 0..S-1 + n；汇总按候选序。"""
    cfg = ClosedRunConfig(relevance_batch=2)
    tr = ProduceTrace()
    verdicts = score_relevance(_mock_llm(), _spec(), _candidates(3), cfg, tr)
    assert [v["tag_id"] for v in verdicts] == ["101", "102", "103"]
    batches = tr.snapshot()["batches"]
    assert [(b["batch"], b["n"], b["dir_id"]) for b in batches] == [
        (0, 2, "relevance"), (1, 1, "relevance")]


def test_score_relevance_empty_candidates_no_call():
    """空候选不调用（无空批、无 LLM 请求、无 trace 批次行）。"""
    stub = _FlakyLLM([])
    tr = ProduceTrace()
    assert score_relevance(stub, _spec(), [], _cfg(), tr) == []
    assert stub.requests == []
    assert tr.snapshot()["batches"] == []


def test_score_relevance_transmission_failure_loud():
    """传输失败不在本层重试（client 层已退避）：RuntimeError 带腿语境。"""
    stub = _FlakyLLM([None])
    with pytest.raises(RuntimeError, match="relevance"):
        score_relevance(stub, _spec(), _candidates(2), _cfg(), None)
    assert len(stub.requests) == 1  # 传输失败不消耗解析重试次数


def test_score_relevance_trace_scored_intermediate():
    """trace 契约：rel 分数经 resolve(tag_id, "scored", applicability=score)
    预填中间态（终局 kept/m_cap/gate 由 Task 8 选择阶段覆盖回填）。"""
    tr = ProduceTrace()
    tr.add_candidates([
        TraceCandidate(tag_id="101", tag_name="标签0", dir_id="d1",
                       recall=0.42, batch=0),
        TraceCandidate(tag_id="102", tag_name="标签1", dir_id="d2",
                       recall=0.42, batch=0)])
    verdicts = score_relevance(_mock_llm(), _spec(), _candidates(2), _cfg(), tr)
    rows = {c["tag_id"]: c for c in tr.snapshot()["candidates"]}
    assert {r["outcome"] for r in rows.values()} == {"scored"}
    scores = {v["tag_id"]: v["score"] for v in verdicts}
    assert rows["101"]["applicability"] == scores["101"]
    assert rows["102"]["applicability"] == scores["102"]


# ---- Task 7: 证据腿 score_evidence + extract_evidence + fuse_sevi ----

def _scene(scene_id: str) -> Scene:
    """按 scene_id 取 _content() 场景（extract_evidence 断言用）。"""
    return next(s for s in _content().content.scenes
                if s.scene_id == scene_id)


def _scenes_by_id() -> dict:
    """scene_id → Scene 映射（producer.py ~576 同款构造）。"""
    return {s.scene_id: s for s in _content().content.scenes}


class _RecordingLLM:
    """MockLLMClient 外包一层请求记录（mock 自身不留请求——消息形状
    断言用；判定仍走 mock，出分/理由与 MockLLMClient 完全一致）。"""

    def __init__(self):
        from tagplatform.capabilities.llm.mock import MockLLMClient
        self._inner = MockLLMClient()
        self.requests = []

    def complete(self, messages, run_id, json_mode=True):
        self.requests.append(messages)
        return self._inner.complete(messages, run_id)


def _visual_spec(tmp_path) -> GenerationSpec:
    """视觉腿 mock 链路 spec：_content() 双场景（描述非空——场景行是 mock
    出分的前提）+ frames/ 下每场景 5 帧。"""
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    for i in (1, 2):
        for n in range(1, 6):
            (frames_dir / f"scene_{i:03d}_frame_{n}.png").write_bytes(
                f"s{i}f{n}".encode())
    return GenerationSpec(
        task_id="t", asset_id="a1", content=_content(),
        policy=GenerationPolicy(), prompt_text="", run_id="r",
        library=None, asset_dir=tmp_path)


def test_extract_evidence_dedup_and_unknown():
    ev = extract_evidence("scene_001 冲突；scene_001 重复；scene_999 未知",
                          _scenes_by_id())
    assert len(ev) == 1 and ev[0].scene_id == "scene_001"
    assert ev[0].description == "scene_001 冲突；scene_001 重复；scene_999 未知"
    assert ev[0].start_ms == _scene("scene_001").time_range.start_ms
    assert ev[0].end_ms == _scene("scene_001").time_range.end_ms


def test_extract_evidence_empty_without_refs():
    """无 scene_id 引用 → []（弱分 reason 常态，空证据列表合法）。"""
    assert extract_evidence("仅间接关联，不足以支撑判定", _scenes_by_id()) == []


def test_score_evidence_covers_passing_tags():
    out = score_evidence(_mock_llm(), _spec(), [{"tag_id": "101"}],
                         "desc", _cfg(), None)
    assert [e["tag_id"] for e in out] == ["101"]
    assert 1 <= out[0]["score"] <= 5 and out[0]["reason"]


def test_fuse_sevi_normalizes_enabled_legs():
    """启用腿（scores 中且 w>0）权重按和归一后 Σ w·(score−1)/4。

    计划原文期望 0.5 系笔误：0.5·(3−1)/4 + 0.5·(5−1)/4 = 0.25+0.50
    = 0.75——与接口钉死的公式、设计 §5.3、legacy Sevi（(score−1)/4 的
    加权和）三方一致；处置沿 T4 计划笔误先例（测试侧修正 + 计划文本
    同步修正）。"""
    assert fuse_sevi({"desc": 3, "dialogue": 5},
                     {"desc": 0.5, "dialogue": 0.5, "visual": 0.0}) == 0.75


def test_fuse_sevi_renormalizes_over_present_legs():
    """归一真值：w>0 腿缺席（未调用，如视觉关）时按剩余模态归一——
    设计 §5.3「权重按实际启用模态归一」（0.4/0.4 → 0.5/0.5）。"""
    assert fuse_sevi({"desc": 3, "dialogue": 3},
                     {"desc": 0.4, "dialogue": 0.4, "visual": 0.2}) == 0.5


def test_fuse_sevi_excludes_zero_weight_leg():
    """拍板 3：w=0 腿有分也不进融合、不进归一分母；全空 → 0.0。"""
    assert fuse_sevi({"desc": 3, "dialogue": 5, "visual": 4},
                     {"desc": 0.5, "dialogue": 0.5, "visual": 0.0}) == 0.75
    assert fuse_sevi({}, {"desc": 0.5, "dialogue": 0.5}) == 0.0


def test_dialogue_material_caps_lines_at_three():
    """T7 ruling ①：台词行数上限 3/场景（镜像 assemble
    _MAX_DIALOGUE_LINES——与 plot_dialogue 消融臂材料口径一致 + token
    纪律）；保序取前 3 条。"""
    content = _content()
    scene = content.content.scenes[0]
    scene.dialogues = [*scene.dialogues, *[
        Dialogue(speaker=f"角色{c}", text=f"追加台词{c}",
                 start_ms=140000, end_ms=141000) for c in "CDEF"]]
    spec = GenerationSpec(task_id="t", asset_id="a1", content=content,
                          policy=GenerationPolicy(), prompt_text="",
                          run_id="r", library=None, asset_dir=None)
    mat = dialogue_material(spec)
    assert mat.count("  台词：") == 3  # 6 条 → 恰 3 行
    assert "台词：角色A（愤怒）：你为什么要背叛我？" in mat  # 保序取前 3
    assert "台词：角色B：我没有。" in mat
    assert "追加台词C" in mat and "追加台词D" not in mat


def test_score_evidence_visual_mock_spreads_with_scene_rows(tmp_path):
    """T7 ruling ②（T5 handoff 落点）：视觉腿 text part = desc_material
    ——场景行承载 scene_id 引用与 mock 出分；帧消息形状镜像 producer
    （text part 在前、帧 parts 跟后、同一 user 消息）。"""
    llm = _RecordingLLM()
    out = score_evidence(llm, _visual_spec(tmp_path), [{"tag_id": "101"}],
                         "visual", _cfg(), None)
    messages = llm.requests[0]
    assert [m["role"] for m in messages] == ["user"]
    parts = messages[0]["content"]
    assert isinstance(parts, list)  # 有帧 → 多模态 parts 形状
    assert parts[0]["type"] == "text" and set(parts[0]) == {"type", "text"}
    text = parts[0]["text"]
    assert text.startswith("# 目标\n") and "场景视觉" in text
    # text part = desc_material：场景行在场（mock 出分/模型引用的前提）
    assert "- scene_001 [120000-180000] 两名人物在仓库中发生激烈争执" in text
    assert "台词：" not in text  # 不是 dialogue/relevance 材料
    imgs = [p for p in parts if p.get("type") == "image_url"]
    assert len(imgs) == 2  # 双场景各 1 张中帧
    # mock 出分（场景行驱动）：score>=3 且 reason 引真实 scene_id
    assert out[0]["score"] >= 3 and "scene_0" in out[0]["reason"]


def test_score_evidence_prompt_contract_dir_from_library():
    """prompt 组装契约 + 目录信息解析路径钉住（T7 判决 A 案）：过门判定
    dict 只有 tag_id——tag_name/描述/别名与目录头全查 spec.library
    （tag(tag_id)→TagDef→directory(dir_id)，_group_batch_dirs 的库机制
    同源），Task 8 调用点零额外拼装。"""
    from tagplatform.capabilities.prompts.templates import (
        SCORER_FORMAT_SCENE_REF, SCORER_GOAL_EVIDENCE_CONTENT,
        SCORER_STAND_EVIDENCE)
    from tagplatform.services.tags.library import Directory, TagDef, TagLibrary
    stub = _FlakyLLM([_single_body()])
    library = TagLibrary(
        [Directory("d1", "情绪-积极", description="正面情绪标签"),
         Directory("d2", "情绪-消极")],
        [TagDef("101", "d1", "标签0", description="标签 0 的描述",
                aliases=("别名0",))])
    spec = _spec(library=library)
    score_evidence(stub, spec, [{"tag_id": "101", "score": 4, "reason": "x"}],
                   "dialogue", _cfg(), None)
    messages = stub.requests[0]
    assert [m["role"] for m in messages] == ["user"]
    text = messages[0]["content"]
    assert isinstance(text, str)  # 台词腿纯文本（无帧 parts）
    goal = SCORER_GOAL_EVIDENCE_CONTENT.format(modality_name="场景台词")
    assert text.startswith(f"# 目标\n{goal}")
    assert f"# 评分标准\n{SCORER_STAND_EVIDENCE}" in text
    assert SCORER_FORMAT_SCENE_REF.format() in text  # format 槽已反转义
    assert "{{" not in text  # 双写花括号不得漏进最终 prompt
    assert "目录：情绪-积极" in text and "目录描述：正面情绪标签" in text
    assert "- tag_id：101 标签名称：标签0" in text
    assert "  标签别名：别名0" in text
    # input 槽 = dialogue_material（场景行 + 台词缩进行）
    assert "  台词：角色A（愤怒）：你为什么要背叛我？" in text


def test_score_evidence_unclassified_fallback():
    """库缺席（library=None，真实链路外）：目录头回退「未分类」+ 空描述；
    标签名回退 tag_id（候选行不塌——tag_id 行格式是 mock/模型的解析契约）。"""
    stub = _FlakyLLM([_single_body()])
    score_evidence(stub, _spec(), [{"tag_id": "101"}], "desc", _cfg(), None)
    text = stub.requests[0][0]["content"]
    assert "目录：未分类" in text
    assert "目录描述：" not in text
    assert "- tag_id：101 标签名称：101" in text


def test_score_evidence_retry_and_loud_failure():
    """解析重试 3 轮（2026-12-17 加固，score_relevance 同款）+ 传输失败
    RuntimeError 带腿语境（证据腿语境 = 腿名 + 批序）；attempt ≥2 =
    原 prompt + SCORER_RETRY_HINT + 定向违规注记（含候选 id 序）。"""
    from tagplatform.capabilities.prompts.templates import SCORER_RETRY_HINT
    stub = _FlakyLLM([_drop_one_body(), _full_body()])
    tr = ProduceTrace()
    verdicts = score_evidence(stub, _spec(),
                              [{"tag_id": "101"}, {"tag_id": "102"}],
                              "desc", _cfg(), tr)
    assert [v["tag_id"] for v in verdicts] == ["101", "102"]
    assert tr.snapshot()["batches"][0]["dir_id"] == "evi_desc"
    assert tr.snapshot()["batches"][0]["parse_retried"]
    assert len(stub.requests) == 2
    text = stub.requests[1][0]["content"]
    assert text.startswith(
        stub.requests[0][0]["content"] + SCORER_RETRY_HINT)
    assert "缺失 tag_id: ['102']" in text and "1.101、2.102" in text
    with pytest.raises(LLMParseError):
        score_evidence(_FlakyLLM([_bad_body(), _bad_body(), _bad_body()]),
                       _spec(), [{"tag_id": "101"}], "desc", _cfg(), None)
    with pytest.raises(RuntimeError, match="desc"):
        score_evidence(_FlakyLLM([None]), _spec(), [{"tag_id": "101"}],
                       "desc", _cfg(), None)


def test_score_evidence_splits_and_trace_without_resolve():
    """批切（relevance_batch 复用）+ trace 批次 dir_id=f"evi_{leg}"；证据
    腿不 resolve——"scored" 中间态只在 relevance 腿（evidence 分数走
    llm_raw/produced evidence_scores，不经 trace 候选行回填）。"""
    cfg = ClosedRunConfig(relevance_batch=2)
    tr = ProduceTrace()
    tr.add_candidates([
        TraceCandidate(tag_id="101", tag_name="标签0", dir_id="d1",
                       recall=0.42, batch=0)])
    verdicts = score_evidence(_mock_llm(), _spec(),
                              [{"tag_id": "101"}, {"tag_id": "102"},
                               {"tag_id": "103"}],
                              "dialogue", cfg, tr)
    assert [v["tag_id"] for v in verdicts] == ["101", "102", "103"]
    batches = tr.snapshot()["batches"]
    assert [(b["batch"], b["n"], b["dir_id"]) for b in batches] == [
        (0, 2, "evi_dialogue"), (1, 1, "evi_dialogue")]
    rows = tr.snapshot()["candidates"]
    assert rows[0]["outcome"] == "unmentioned"  # 无 resolve → 归一值
    assert rows[0]["applicability"] is None


def test_score_evidence_empty_tags_no_call():
    """空过门集不调用（无空批、无 LLM 请求、无 trace 批次行）。"""
    stub = _FlakyLLM([])
    tr = ProduceTrace()
    assert score_evidence(stub, _spec(), [], "desc", _cfg(), tr) == []
    assert stub.requests == []
    assert tr.snapshot()["batches"] == []


def test_score_evidence_visual_no_frames_pure_text():
    """无帧视觉腿（asset_dir=None → 空 parts）：消息退化为纯文本字符串
    （producer 同款条件形状——空帧不进多模态 list）。"""
    stub = _FlakyLLM([_single_body()])
    score_evidence(stub, _spec(), [{"tag_id": "101"}], "visual", _cfg(), None)
    assert isinstance(stub.requests[0][0]["content"], str)


def test_score_evidence_rejects_unknown_leg():
    """未知腿名响亮拒绝（wiring 笔误在调用点暴露，不静默落错材料）。"""
    with pytest.raises(ValueError, match="audio"):
        score_evidence(_mock_llm(), _spec(), [{"tag_id": "101"}],
                       "audio", _cfg(), None)


# ---- 漂移哨兵（终审 Minor 3，2026-12-15）：跨模块手抄逐字对齐 ----

def test_pick_head_mid_tail_matches_producer_copy():
    """漂移哨兵：scorer._pick_head_mid_tail 是 producer 的私有副本
    （v11 语义逐字一致——producer v5 臂 import scorer，反向复用会成环
    才复制，注释见 scorer.py 同名函数）——同帧序列两份实现必须同选。
    锚值：5 帧 → 头/中/尾 [f0, f2, f4]；2 帧 → 头中尾去重收缩
    [f0, f1]；单帧 → [f0]；空 → []。改任一份先过本门。
    """
    for frames in (
        ("f0", "f1", "f2", "f3", "f4"),
        ("f0", "f1"),
        ("f0",),
        (),
    ):
        assert _pick_head_mid_tail(frames) == _producer_pick_head_mid_tail(
            frames)
    assert _pick_head_mid_tail(("f0", "f1", "f2", "f3", "f4")) == [
        "f0", "f2", "f4"]
    assert _pick_head_mid_tail(("f0", "f1")) == ["f0", "f1"]


def test_evidence_legs_match_mock_modality_vocab():
    """漂移哨兵：scorer._EVIDENCE_LEGS（腿名 → goal 槽 modality_name
    词表）与 mock._SCORER_MODALITY_LEGS（token → 腿名，MockLLM 证据腿
    判别词表）是同源逐字对齐的两份手抄（scorer.py 注释明示「改一处须
    同步另一处」）——互转后的两 dict 相等为门，改任一份先过本门。
    """
    assert dict(_SCORER_MODALITY_LEGS) == {
        name: leg for leg, name in _EVIDENCE_LEGS.items()}


# ---- CJK 贴邻 scene 引用（2026-12-15 真跑实锤：Qwen 输出 scene_010中…，
# \b 词边界在 CJK 上下文失效——汉字属 \w，「0→中」无边界。回归锁。）----

def test_scene_ref_cjk_glued_passes_requirement():
    from tagplatform.services.generation.closed.parse import parse_unified_output
    body = ('{"tags": [{"tag_id": "475", "score": 4, '
            '"reason": "scene_010中Lisa被Thorwald抓住并遭受攻击，'
            '以及scene_013中Jeff被推下楼的场景直接制造恐惧感。"}]}')
    out = parse_unified_output(body, ["475"])
    assert out[0]["score"] == 4

def test_scene_ref_cjk_glued_extraction():
    from tagplatform.services.generation.closed.scorer import extract_evidence
    reason = "在scene_001的氛围里持续紧张，scene_002中冲突爆发。"
    ev = extract_evidence(reason, _scenes_by_id())
    assert [e.scene_id for e in ev] == ["scene_001", "scene_002"]


# ---- 短 scene id 零填充归一（2026-12-16 真跑实锤：模型写 scene_10，
# 库内是 scene_010——63 条证据白丢。zfill(3) 兜底命中即用）----

def test_extract_evidence_pads_short_scene_id():
    from tagplatform.services.generation.closed.scorer import extract_evidence
    # 库内只有 scene_001（三位零填充）；模型写 scene_1 → 兜底命中
    ev = extract_evidence("scene_1中的关键对峙推动了剧情。", _scenes_by_id())
    assert [e.scene_id for e in ev] == ["scene_001"]

def test_extract_evidence_short_id_still_skips_when_no_match():
    from tagplatform.services.generation.closed.scorer import extract_evidence
    ev = extract_evidence("scene_99里的情节无关。", _scenes_by_id())
    assert ev == []  # zfill 后仍查无 → 跳过


# ---- 批级并行等价锚（2027-01：relevance/evidence 批级 + 腿间扁平化） ----

def test_score_relevance_batch_parallel_matches_serial():
    """批级并行（2027-01 拍板）：同一输入 inner_concurrency=1（串行）
    与 4（批级线程池）输出全等——verdicts 按批序合并（候选序不变），
    trace 批行 (dir_id, batch, n) 序与串行同款。多批（relevance_batch=2
    × 5 候选 = 3 批）确保并行路径真实触发。MockLLMClient 按 prompt
    内容出分（哈希无共享可变状态，线程安全）。"""
    cfg_par = ClosedRunConfig(relevance_batch=2, inner_concurrency=4)
    cfg_ser = ClosedRunConfig(relevance_batch=2, inner_concurrency=1)
    tr_s, tr_c = ProduceTrace(), ProduceTrace()
    v_ser = score_relevance(_mock_llm(), _spec(), _candidates(5), cfg_ser, tr_s)
    v_con = score_relevance(_mock_llm(), _spec(), _candidates(5), cfg_par, tr_c)
    assert v_ser == v_con
    b_s = tr_s.snapshot()["batches"]
    b_c = tr_c.snapshot()["batches"]
    assert [(b["dir_id"], b["batch"], b["n"]) for b in b_s] == [
        (b["dir_id"], b["batch"], b["n"]) for b in b_c]


def test_score_evidence_legs_flat_parallel_matches_serial():
    """多腿扁平化（2027-01 拍板）：同一输入 inner_concurrency=1 与 4，
    score_evidence_legs 返回 {leg: verdicts} 全等（批序与串行同款）；
    单腿调 score_evidence 与 score_evidence_legs 单腿臂同结果（单份
    核心 _evidence_batch_worker——两编排层不漂移锚）。"""
    from tagplatform.services.generation.closed.scorer import (
        score_evidence_legs)
    tags = [{"tag_id": str(101 + i)} for i in range(5)]
    by_leg_ser = score_evidence_legs(
        _mock_llm(), _spec(), tags, ["desc", "dialogue"],
        ClosedRunConfig(relevance_batch=2, inner_concurrency=1), None)
    by_leg_par = score_evidence_legs(
        _mock_llm(), _spec(), tags, ["desc", "dialogue"],
        ClosedRunConfig(relevance_batch=2, inner_concurrency=4), None)
    assert by_leg_ser == by_leg_par
    single = score_evidence(_mock_llm(), _spec(), tags, "desc",
                            ClosedRunConfig(relevance_batch=2,
                                            inner_concurrency=1), None)
    assert by_leg_ser["desc"] == single


def test_score_evidence_legs_invalid_leg_and_empty_tags():
    """非法腿名响亮 ValueError；空 tags 零调用不建池（dict 全空腿）。"""
    from tagplatform.services.generation.closed.scorer import (
        score_evidence_legs)
    with pytest.raises(ValueError, match="未知证据腿名"):
        score_evidence_legs(_mock_llm(), _spec(), [{"tag_id": "101"}],
                            ["desc", "bogus"], _cfg(), None)
    stub = _FlakyLLM([])
    out = score_evidence_legs(stub, _spec(), [], ["desc", "dialogue"],
                              _cfg(), None)
    assert out == {"desc": [], "dialogue": []}
    assert stub.requests == []


# ---- relevance 腿 prompt 变体（题材类型判据细化，弱模型提升实验 2026-12-29）----

def test_score_relevance_genre_refine_prompt():
    """relevance_prompt=genre：stand 槽 = 基准评分标准 + 题材类型附加细则
    （题材不互斥、明确成立即 4）；缺省 → 基准原文、无细则。"""
    from tagplatform.capabilities.prompts.templates import (
        SCORER_STAND_GENRE_REFINE, SCORER_STAND_RELEVANCE)
    stub = _FlakyLLM([_full_body()])
    score_relevance(stub, _spec(), _candidates(2),
                    ClosedRunConfig(relevance_prompt="genre"), None)
    text = stub.requests[0][0]["content"]
    assert f"# 评分标准\n{SCORER_STAND_RELEVANCE}" in text
    assert SCORER_STAND_GENRE_REFINE in text
    stub2 = _FlakyLLM([_full_body()])
    score_relevance(stub2, _spec(), _candidates(2), _cfg(), None)
    assert "题材标签不互斥" not in stub2.requests[0][0]["content"]
