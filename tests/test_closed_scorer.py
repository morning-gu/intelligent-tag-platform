"""closed scorer 测试：平契约解析 + 消息结构（system/user）+ mock 腿判别。

覆盖契约（2026-12-15
拍板 §0-1 全量打分）：
- 平契约元素三键 {tag_id, score, reason}：tag_id int 自动转 str、score
  1-5（bool/非整数拒绝、越界钳位）、reason 非空；
- 完整性：输出 tag_id 集恰等于候选清单——缺失/未知/元素级重复均抛
  LLMParseError；空候选 + 空数组合法；
- scene 引用 best-effort（2026-12-15 真跑拍板方案 3）：score>=3 缺场景
  引用不再硬拒——提取端对无引用 reason 产出空 evidence；
- 围栏剥离与键控顶层（复用 v4 同一把尺子）。

材料渲染方案 Task 5 追加（system/user 消息结构 + mock 判别重写，spec
§9.2-§9.4）：11 腿全切 [system, user] 两消息——system = 角色定位段 +
评分标准段 (+ 题材细则，genre 仅 content:relevance) + 输出要求段
（_system_prompt 11 键映射）；user = materials.py 材料 + 「# 标签列表」
候选块（候选块收尾），重试后缀拼候选块之后、system 不变；多模态
（visual）user content 三段式 parts（材料 text、帧 parts、候选 text）。
材料断言归 tests/test_closed_materials.py（九函数全量逐字锁），本文件
只保留 legacy relevance_material 档位用例。

- mock 模式 D 判别重写：stand 锚「评分标准（1-5）：」（system 段）+
  「# 标签列表」（user 末尾）双锚分流；证据腿由 system 角色段「仅根据
  …」子句模态词判别（场景描述→desc、关键帧→visual、台词→dialogue、
  兜底 desc）；分数哈希键 scorer_rel|… / scorer_evi|{leg}|… 钉住、
  无场景行钳 2、mock 输出过 parse_unified_output 尺子。
- _parse_scenes 双格式：旧 `- sid [start-end] desc` 行（legacy 材料/Cver）
  与新 `- scene_id：sid` 行（materials.py 场景块首行）混排两类都出。

历史段落（Task 3/6/7/批级并行 2027-01）的行为契约延续：多目录候选块、
切批/重试/传输失败/trace 语义、extract_evidence/fuse_sevi、帧预算三档、
并行等价锚——断言随消息结构同步更新，编排语义零改动。

终审 Minor 3 漂移哨兵（2026-12-15 起，Task 5 换锁）：跨模块手抄逐字
对齐的两处各设一把锁——_pick_head_mid_tail（scorer 副本 ↔ producer
原件，同帧序列同选）与 11 条 SCORER_ROLE_* 常量 ↔ mock「仅根据」子句
判别（relevance 段无「仅根据」，证据段含模态词）。锁只防漂移，不新增
行为。
"""

import base64
import json

import pytest

from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.capabilities.llm.mock import (
    MockLLMClient, _parse_scenes, _scorer_leg_of_role, _score_five_point)
from tagplatform.capabilities.prompts.templates import (
    SCORER_FORMAT_SCENE_NO_REF, SCORER_FORMAT_SCENE_REF,
    SCORER_RETRY_HINT, SCORER_ROLE_CHARACTER_EVIDENCE_DESC,
    SCORER_ROLE_CHARACTER_EVIDENCE_DIALOGUE,
    SCORER_ROLE_CHARACTER_RELEVANCE, SCORER_ROLE_CONTENT_EVIDENCE_DESC,
    SCORER_ROLE_CONTENT_EVIDENCE_DIALOGUE,
    SCORER_ROLE_CONTENT_EVIDENCE_VISUAL, SCORER_ROLE_CONTENT_RELEVANCE,
    SCORER_ROLE_SCENE_EVIDENCE_DESC, SCORER_ROLE_SCENE_EVIDENCE_DIALOGUE,
    SCORER_ROLE_SCENE_EVIDENCE_VISUAL, SCORER_ROLE_SCENE_RELEVANCE,
    SCORER_STAND_EVIDENCE, SCORER_STAND_GENRE_REFINE,
    SCORER_STAND_RELEVANCE, SCORER_STAND_RELEVANCE_CHARACTER,
    SCORER_STAND_RELEVANCE_SCENE)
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
    _batch_splits, _pick_head_mid_tail, extract_evidence, fuse_sevi,
    relevance_material, score_evidence, score_relevance, visual_frame_parts)
from tagplatform.services.generation.trace import ProduceTrace, TraceCandidate
from tagplatform.schemas import ContentJSON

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


# （材料渲染层九函数的内容断言归 tests/test_closed_materials.py——本文件
# 只保留 legacy relevance_material 的档位用例：llm_recall 仍消费该函数，
# 档位语义不随 Task 5 漂移。）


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


# ---- Task 5（材料渲染方案）：mock 评分腿判别（system/user 消息结构） ----

_NEW_MATERIAL = "\n".join([
    "影片标题：《示例电影》",
    "剧情梗概：影片整体剧情摘要",
    "人物列表：",
    "- 角色A：主角",
    "",
    "场景列表：",
    "- scene_id：scene_001",
    "  场景描述：两名人物在仓库中争执",
    "",
    "- scene_id：scene_002",
    "  场景描述：角色A独自在雨夜街头徘徊",
])

_NO_SCENE_MATERIAL = ("影片标题：《示例电影》\n"
                      "剧情梗概：title-only 资产，无场景行")


def _test_candidate_block(tags) -> str:
    from tagplatform.services.generation.closed.tag_block import (
        render_multi_dir_candidate_block)
    return render_multi_dir_candidate_block(
        [("情绪-测试", "测试目录",
          [(tag_id, name, "标签描述", ()) for tag_id, name in tags])])


def _scorer_messages(role, stand, tags, material=_NEW_MATERIAL,
                     fmt=SCORER_FORMAT_SCENE_REF):
    """手拼 system/user 两消息评分腿请求（score_* 组装器的同形替代品）。"""
    return [
        {"role": "system", "content": "\n\n".join(
            [role, stand, fmt.format()])},
        {"role": "user", "content": "# 输入数据\n" + material
            + "\n\n# 标签列表\n" + _test_candidate_block(tags)},
    ]


def _relevance_messages(tags, material=_NEW_MATERIAL,
                        fmt=SCORER_FORMAT_SCENE_REF):
    return _scorer_messages(SCORER_ROLE_CONTENT_RELEVANCE,
                            SCORER_STAND_RELEVANCE, tags, material, fmt)


_EVIDENCE_ROLES = {"desc": SCORER_ROLE_CONTENT_EVIDENCE_DESC,
                   "dialogue": SCORER_ROLE_CONTENT_EVIDENCE_DIALOGUE,
                   "visual": SCORER_ROLE_CONTENT_EVIDENCE_VISUAL}


def _evidence_messages(tags, leg, material=_NEW_MATERIAL,
                       fmt=SCORER_FORMAT_SCENE_REF):
    return _scorer_messages(_EVIDENCE_ROLES[leg], SCORER_STAND_EVIDENCE,
                            tags, material, fmt)


def test_mock_scorer_output_full_coverage():
    """must-score-all：候选全 tag_id 皆元素（无按 tag_id 抽签跳过——模式 A
    的 ~40% 选中抽签已随 v4 臂退役）。"""
    tags = [("101", "happy"), ("102", "sad"), ("103", "calm"),
            ("104", "tense"), ("105", "mellow"), ("106", "wild")]
    resp = MockLLMClient().complete(_relevance_messages(tags), "run-x")
    items = json.loads(resp.content)["tags"]
    ids = [e["tag_id"] for e in items]
    assert set(ids) == {tag_id for tag_id, _ in tags}
    assert len(ids) == len(tags)  # 无重复元素
    for e in items:
        assert set(e) == {"tag_id", "score", "reason"}  # 平契约三键
        assert 1 <= e["score"] <= 5 and e["reason"]
        # 有场景行 → 分数 4/5（>=3）→ reason 引真实 scene_id（契约镜像）
        assert e["reason"] in {
            f"mock 判定理由：{e['tag_id']}（scene_001）",
            f"mock 判定理由：{e['tag_id']}（scene_002）"}


def test_mock_scorer_output_deterministic():
    messages = _relevance_messages([("101", "happy"), ("102", "sad")])
    assert (json.loads(MockLLMClient().complete(messages, "run-x").content)
            == json.loads(MockLLMClient().complete(messages, "run-x").content))


def test_mock_scorer_output_hash_keys_pinned():
    """分数哈希键钉住（接口契约）：relevance `scorer_rel|{run}|{tag}`、
    证据腿 `scorer_evi|{leg}|{run}|{tag}`——腿判别经 system 角色段
    「仅根据…」子句的模态词（场景描述/关键帧/台词）。"""
    tags = [("101", "happy"), ("102", "sad")]
    rel = json.loads(MockLLMClient().complete(
        _relevance_messages(tags), "run-x").content)
    assert {e["tag_id"]: e["score"] for e in rel["tags"]} == {
        tag_id: _score_five_point(f"scorer_rel|run-x|{tag_id}")
        for tag_id, _ in tags}
    for leg in ("desc", "dialogue", "visual"):
        evi = json.loads(MockLLMClient().complete(
            _evidence_messages(tags, leg), "run-x").content)
        assert {e["tag_id"]: e["score"] for e in evi["tags"]} == {
            tag_id: _score_five_point(f"scorer_evi|{leg}|run-x|{tag_id}")
            for tag_id, _ in tags}, leg


def test_mock_scorer_output_no_scene_clamped_low():
    """无场景行（title-only 材料）：score 钳低 <=2（score>=3 须引
    scene_id 的契约镜像——Task 6 以 require_scene_ref=True 解析，mock
    不合规会被自己的输出反噬），reason 省略场景引用括号。"""
    messages = _relevance_messages([("101", "happy"), ("102", "sad")],
                                   material=_NO_SCENE_MATERIAL)
    out = json.loads(MockLLMClient().complete(messages, "run-y").content)
    assert {e["tag_id"] for e in out["tags"]} == {"101", "102"}  # 全量照打
    for e in out["tags"]:
        assert e["score"] <= 2
        assert e["reason"] == f"mock 判定理由：{e['tag_id']}"


def test_mock_scorer_output_empty_candidates():
    messages = _relevance_messages([], material=_NO_SCENE_MATERIAL)
    assert json.loads(MockLLMClient().complete(messages, "run-x").content) \
        == {"tags": []}


def test_mock_scorer_output_passes_unified_parse():
    """mock 输出过 parse_unified_output 尺子——组装+解析闭环的
    前置保证；无场景档 score<=2 同样合法。"""
    tags = [("101", "happy"), ("102", "sad")]
    messages_list = (_relevance_messages(tags),
                     _evidence_messages(tags, "desc"),
                     _relevance_messages(tags, material=_NO_SCENE_MATERIAL))
    for messages in messages_list:
        out = json.loads(MockLLMClient().complete(messages, "run-x").content)
        parsed = parse_unified_output(json.dumps(out, ensure_ascii=False),
                                      [tag_id for tag_id, _ in tags])
        assert {e["tag_id"] for e in parsed} == {"101", "102"}


def test_mock_dispatch_routes_scorer_messages():
    """complete 分发：system/user 两消息评分腿请求走平契约——stand 锚取
    system 评分标准段节头「评分标准（1-5）：」（_extract_text 已拼
    system+user），候选块含 `## 候选标签` 节头（v4 模式 A 的旧标志串）
    不干扰双锚判别。"""
    resp = MockLLMClient().complete(
        _relevance_messages([("101", "happy")]), "run-x")
    items = json.loads(resp.content)["tags"]
    assert items and set(items[0]) == {"tag_id", "score", "reason"}


def test_mock_v4_prompt_no_longer_served():
    """v4 形态 prompt（无评分腿双锚节头）不再被分流：模式 A 已随
    Phase 5 legacy 臂退役（2026-12-16）——v4 模板常量已删（Task 3），
    此处以同构假体（导语 + 「## 影视内容」节 + 拼接的「## 候选标签」
    块、无评分腿双锚）钉 v4 形态落默认空输出 {"tags": []}（真实
    链路不再产生该形态的生成 prompt，此为退役锚）。"""
    from tagplatform.services.generation.closed.tag_block import (
        splice_candidate_block)
    prompt = splice_candidate_block(
        "你是影视内容标签专家。\n\n## 影视内容\n摘要：正文",
        "## 候选标签\n- tag_id：t1 标签名称：悲伤\n")
    resp = MockLLMClient().complete(
        [{"role": "user", "content": prompt}], "run-v4")
    assert json.loads(resp.content) == {"tags": []}


def test_mock_parses_both_scene_formats():
    """场景行双格式解析（材料渲染方案 Task 5）：旧 `- sid [start-end] desc`
    行（legacy relevance_material/Cver 材料）与新 `- scene_id：sid` 行
    （materials.py 场景块首行）混排——两类都出，互斥不重复计数。"""
    text = "\n".join([
        "影片标题：《示例电影》",
        "剧情梗概：摘要",
        "- scene_001 [1000-2000] 旧格式场景行",
        "- scene_id：scene_002",
        "- scene_id：scene_003",
    ])
    by_id = {s["scene_id"]: s for s in _parse_scenes(text)}
    assert set(by_id) == {"scene_001", "scene_002", "scene_003"}
    assert by_id["scene_001"] == {"scene_id": "scene_001",
                                  "start_ms": 1000, "end_ms": 2000,
                                  "description": "旧格式场景行"}
    # 新格式行不渲染时间区间 → 记 0（时间由 producer 从内容补齐）
    assert by_id["scene_002"] == {"scene_id": "scene_002", "start_ms": 0,
                                  "end_ms": 0, "description": ""}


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


def test_score_relevance_system_user_shape():
    """消息结构契约（材料渲染方案 Task 5，spec §9.2/§9.4）：[system, user]
    两消息——system = 角色定位段 + 评分标准段 + 输出要求段（含「输出前
    自查」v7 药方句哨兵，双写花括号不得漏进 system）；user 以
    `# 输入数据\\n` 起头、「# 标签列表」在材料之后、候选块收尾。"""
    from tagplatform.services.tags.library import Directory, TagLibrary
    stub = _FlakyLLM([_full_body()])
    spec = _spec(library=TagLibrary(
        [Directory("d1", "情绪-积极", description="正面情绪标签"),
         Directory("d2", "情绪-消极")], []))
    score_relevance(stub, spec, _candidates(2), _cfg(), None)
    assert len(stub.requests) == 1
    messages = stub.requests[0]
    assert [m["role"] for m in messages] == ["system", "user"]
    system = messages[0]["content"]
    assert isinstance(system, str)
    assert "你是影视内容标签评审员" in system  # 角色定位段（内容级 relevance）
    assert "评分标准（1-5）：" in system  # 评分标准段节头（Task 4 统一口径）
    assert "输出前自查" in system  # v7 药方句哨兵（输出要求段随常量保留）
    assert SCORER_FORMAT_SCENE_REF.format() in system  # 空参反转义后全文
    assert "{{" not in system  # 双写花括号不得漏进最终 system
    user = messages[1]["content"]
    assert isinstance(user, str)  # 纯文本（无帧 parts）
    assert user.startswith("# 输入数据\n")
    # 材料在前（影片标题/梗概）、候选块在后且收尾
    assert user.index("# 标签列表") > user.index("剧情梗概：")
    assert "目录：情绪-积极" in user and "目录：情绪-消极" in user
    assert "- tag_id：101 标签名称：标签0" in user
    assert "- tag_id：102 标签名称：标签1" in user
    assert user.rstrip().endswith("标签别名：别名1")  # 候选块收尾（末候选末行）


def test_retry_appends_to_candidate_block():
    """重试后缀落点（spec §9.2：retry 拼在 user 末尾候选块之后，system
    不变）：attempt ≥2（1 基）的 user = 首 user + SCORER_RETRY_HINT +
    定向违规注记——注记含上次违规原文与本批候选 id 序；候选行数不因
    注记膨胀（「1.101、2.102」序号文本不构成候选行）。"""
    stub = _FlakyLLM([_drop_one_body(), _full_body()])
    score_relevance(stub, _spec(), _candidates(2), _cfg(), None)
    assert len(stub.requests) == 2
    first_system, first_user = (stub.requests[0][0]["content"],
                                stub.requests[0][1]["content"])
    second_system, second_user = (stub.requests[1][0]["content"],
                                  stub.requests[1][1]["content"])
    assert second_system == first_system  # system 不变
    assert second_user.startswith(first_user + SCORER_RETRY_HINT)
    assert "缺失 tag_id: ['102']" in second_user  # 上次违规原文进注记
    assert "1.101、2.102" in second_user  # 本批候选 id 序
    assert second_user.count("- tag_id：") == 2  # 候选行数 = 候选数


def test_score_relevance_retry_hint_on_dup_tag():
    """重复违规（近形 id 混淆形态）同样定向：注记携带「tag_id 重复」
    违规原文——模型获知出错元素位置与正确候选序后定点纠错。"""
    stub = _FlakyLLM([_dup_body(), _full_body()])
    tr = ProduceTrace()
    verdicts = score_relevance(stub, _spec(), _candidates(2), _cfg(), tr)
    assert [v["tag_id"] for v in verdicts] == ["101", "102"]
    assert tr.snapshot()["batches"][0]["parse_retried"]
    assert "tag_id 重复: '101'" in stub.requests[1][1]["content"]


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


def test_score_evidence_leg_materials_and_shape():
    """证据腿材料与消息形状（材料渲染方案 Task 5）：[system, user] 两消息
    ——dialogue 腿 user 含台词行、无场景描述行；desc 腿反之；system 角色
    段按腿换（「仅根据」子句限定本腿模态）、评分标准恒证据版、输出要求
    恒 REF 全文。"""
    from tagplatform.services.tags.library import Directory, TagDef, TagLibrary
    stub = _FlakyLLM([_single_body(), _single_body()])
    library = TagLibrary(
        [Directory("d1", "情绪-积极", description="正面情绪标签")],
        [TagDef("101", "d1", "标签0", description="标签 0 的描述",
                aliases=("别名0",))])
    spec = _spec(library=library)
    score_evidence(stub, spec, [{"tag_id": "101"}], "dialogue", _cfg(), None)
    score_evidence(stub, spec, [{"tag_id": "101"}], "desc", _cfg(), None)
    assert len(stub.requests) == 2
    dlg_system, dlg_user = (stub.requests[0][0]["content"],
                            stub.requests[0][1]["content"])
    desc_system, desc_user = (stub.requests[1][0]["content"],
                              stub.requests[1][1]["content"])
    for system, user in ((dlg_system, dlg_user), (desc_system, desc_user)):
        assert "你是影视内容证据评审员" in system
        assert "评分标准（1-5）：" in system
        assert SCORER_STAND_EVIDENCE in system  # 证据腿评分标准恒共用
        assert SCORER_FORMAT_SCENE_REF.format() in system  # 输出要求段
        assert "{{" not in system  # 双写花括号不得漏进最终 system
        assert user.startswith("# 输入数据\n")
        assert "# 标签列表" in user and user.index("# 标签列表") \
            > user.index("剧情梗概：")  # 材料在前、候选块在后
        assert "- tag_id：101 标签名称：标签0" in user
        assert "  标签别名：别名0" in user
    # 台词腿：材料含台词节、无场景描述行；角色段限定台词模态
    assert "仅根据全部场景的台词" in dlg_system
    assert "  台词：" in dlg_user
    assert "  - 角色A（愤怒）：你为什么要背叛我？" in dlg_user
    assert "场景描述：" not in dlg_user
    # desc 腿：材料含场景描述行、无台词行；角色段限定描述模态
    assert "仅根据全部场景的场景描述" in desc_system
    assert "场景描述：两名人物在仓库中发生激烈争执" in desc_user
    assert "台词：" not in desc_user
    assert dlg_system != desc_system  # 角色段按腿差异化


def test_score_evidence_visual_parts_three_segment(tmp_path):
    """视觉腿三段式 parts（spec §9.2）：user content = [材料 text,
    *帧 parts, 候选 text]——材料 text part = content_desc_material
    （场景块承载 scene_id 引用与 mock 出分），候选块置尾（帧尽量进公共
    前缀）。"""
    llm = _RecordingLLM()
    out = score_evidence(llm, _visual_spec(tmp_path), [{"tag_id": "101"}],
                         "visual", _cfg(), None)
    messages = llm.requests[0]
    assert [m["role"] for m in messages] == ["system", "user"]
    parts = messages[1]["content"]
    assert isinstance(parts, list)  # 有帧 → 多模态 parts 形状
    # 段 1：材料 text（新格式材料——场景块含场景描述、无台词）
    assert parts[0]["type"] == "text" and set(parts[0]) == {"type", "text"}
    material_text = parts[0]["text"]
    assert material_text.startswith("# 输入数据\n")
    assert "场景描述：两名人物在仓库中发生激烈争执" in material_text
    assert "台词：" not in material_text  # desc 材料（不是 dialogue/relevance）
    # 段 2：帧 parts（标签文本 + 图片，双场景各 1 张中帧）
    assert parts[1]["type"] == "text" and "〔关键帧〕scene_001" in parts[1]["text"]
    imgs = [p for p in parts if p.get("type") == "image_url"]
    assert len(imgs) == 2
    # 段 3（末段）：候选 text——「# 标签列表」候选块收尾
    assert parts[-1]["type"] == "text"
    assert parts[-1]["text"].startswith("\n\n# 标签列表\n")
    assert "- tag_id：101 标签名称：101" in parts[-1]["text"]
    # mock 出分（新格式场景行驱动）：score>=3 且 reason 引真实 scene_id
    assert out[0]["score"] >= 3 and "scene_0" in out[0]["reason"]


def test_score_evidence_prompt_contract_dir_from_library():
    """目录信息解析路径钉住（T7 判决 A 案）：过门判定 dict 只有 tag_id
    ——tag_name/描述/别名与目录头全查 spec.library
    （tag(tag_id)→TagDef→directory(dir_id)，_group_batch_dirs 的库机制
    同源），Task 8 调用点零额外拼装。"""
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
    assert [m["role"] for m in messages] == ["system", "user"]
    user = messages[1]["content"]
    assert isinstance(user, str)  # 台词腿纯文本（无帧 parts）
    assert "目录：情绪-积极" in user and "目录描述：正面情绪标签" in user
    assert "- tag_id：101 标签名称：标签0" in user
    assert "  标签别名：别名0" in user
    # 材料段 = content_dialogue_material（新格式场景块 + 台词 bullets）
    assert "  台词：" in user
    assert "  - 角色A（愤怒）：你为什么要背叛我？" in user


def test_score_evidence_unclassified_fallback():
    """库缺席（library=None，真实链路外）：目录头回退「未分类」+ 空描述；
    标签名回退 tag_id（候选行不塌——tag_id 行格式是 mock/模型的解析契约）。"""
    stub = _FlakyLLM([_single_body()])
    score_evidence(stub, _spec(), [{"tag_id": "101"}], "desc", _cfg(), None)
    user = stub.requests[0][1]["content"]
    assert "目录：未分类" in user
    assert "目录描述：" not in user
    assert "- tag_id：101 标签名称：101" in user


def test_score_evidence_retry_and_loud_failure():
    """解析重试 3 轮（2026-12-17 加固，score_relevance 同款）+ 传输失败
    RuntimeError 带腿语境（证据腿语境 = 腿名 + 批序）；重试后缀拼候选块
    之后（system 不变）——attempt ≥2（1 基）= 原 user + SCORER_RETRY_HINT
    + 定向违规注记（含候选 id 序）。"""
    stub = _FlakyLLM([_drop_one_body(), _full_body()])
    tr = ProduceTrace()
    verdicts = score_evidence(stub, _spec(),
                              [{"tag_id": "101"}, {"tag_id": "102"}],
                              "desc", _cfg(), tr)
    assert [v["tag_id"] for v in verdicts] == ["101", "102"]
    assert tr.snapshot()["batches"][0]["dir_id"] == "evi_desc"
    assert tr.snapshot()["batches"][0]["parse_retried"]
    assert len(stub.requests) == 2
    assert (stub.requests[1][0]["content"]
            == stub.requests[0][0]["content"])  # system 不变
    first_user = stub.requests[0][1]["content"]
    second_user = stub.requests[1][1]["content"]
    assert second_user.startswith(first_user + SCORER_RETRY_HINT)
    assert "缺失 tag_id: ['102']" in second_user and "1.101、2.102" in second_user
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
    """无帧视觉腿（asset_dir=None → 空 parts）：user content 退化为纯文本
    字符串（spec §9.2 条件形状——空帧不进多模态 list）。"""
    stub = _FlakyLLM([_single_body()])
    score_evidence(stub, _spec(), [{"tag_id": "101"}], "visual", _cfg(), None)
    messages = stub.requests[0]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert isinstance(messages[1]["content"], str)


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


def test_scorer_role_constants_match_mock_leg_discrimination():
    """漂移哨兵（材料渲染方案 Task 5 换锁）：mock 证据腿判别只认 system
    角色段的「仅根据…」子句——11 条 SCORER_ROLE_* 常量逐条过 mock 判别器
    `_scorer_leg_of_role`：relevance 三段无「仅根据」→ rel；证据八段
    「仅根据」子句含对应模态词（场景描述/关键帧/台词）→ 腿名。常量改
    文案（丢「仅根据」/换模态词）或 mock 判别词表漂移先过本门。"""
    expected = {
        SCORER_ROLE_CONTENT_RELEVANCE: "rel",
        SCORER_ROLE_CONTENT_EVIDENCE_DESC: "desc",
        SCORER_ROLE_CONTENT_EVIDENCE_DIALOGUE: "dialogue",
        SCORER_ROLE_CONTENT_EVIDENCE_VISUAL: "visual",
        SCORER_ROLE_SCENE_RELEVANCE: "rel",
        SCORER_ROLE_SCENE_EVIDENCE_DESC: "desc",
        SCORER_ROLE_SCENE_EVIDENCE_DIALOGUE: "dialogue",
        SCORER_ROLE_SCENE_EVIDENCE_VISUAL: "visual",
        SCORER_ROLE_CHARACTER_RELEVANCE: "rel",
        SCORER_ROLE_CHARACTER_EVIDENCE_DESC: "desc",
        SCORER_ROLE_CHARACTER_EVIDENCE_DIALOGUE: "dialogue",
    }
    assert len(expected) == 11  # 11 腿常量全查（防漏）
    for role, leg in expected.items():
        assert _scorer_leg_of_role(role) == leg, leg
        if leg == "rel":
            assert "仅根据" not in role
        else:
            assert "仅根据" in role


def test_mock_scorer_legs_end_to_end():
    """mock 端到端（MockLLMClient 走 score_* 全链路）：relevance 腿哈希键
    `scorer_rel|{run}|{tag}`、三证据腿哈希键 `scorer_evi|{leg}|{run}|{tag}`
    各自生效（腿判别正确——mock 按 system 角色段子句分流）；reason 引用
    materials.py 新格式场景行（`- scene_id：` 块）解析出的真实 scene_id。"""
    tags = ["101", "102"]
    verdicts = score_relevance(_mock_llm(), _spec(), _candidates(2),
                               _cfg(), None)
    assert {v["tag_id"]: v["score"] for v in verdicts} == {
        tag_id: _score_five_point(f"scorer_rel|r|{tag_id}")
        for tag_id in tags}
    assert all("（scene_00" in v["reason"] for v in verdicts)
    for leg in ("desc", "dialogue", "visual"):
        out = score_evidence(_mock_llm(), _spec(),
                             [{"tag_id": t} for t in tags], leg, _cfg(), None)
        assert {e["tag_id"]: e["score"] for e in out} == {
            tag_id: _score_five_point(f"scorer_evi|{leg}|r|{tag_id}")
            for tag_id in tags}, leg
        assert all("（scene_00" in e["reason"] for e in out), leg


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


# ---- relevance 腿 system 变体（题材类型判据细化，弱模型提升实验 2026-12-29）----

def test_genre_refine_in_system():
    """relevance_prompt=genre：system 评分标准段后追加题材类型附加细则
    （题材不互斥、明确成立即 4——细则进 system、位于评分标准与输出要求
    之间）；缺省 → 无细则。"""
    stub = _FlakyLLM([_full_body()])
    score_relevance(stub, _spec(), _candidates(2),
                    ClosedRunConfig(relevance_prompt="genre"), None)
    system = stub.requests[0][0]["content"]
    assert SCORER_STAND_RELEVANCE in system
    assert SCORER_STAND_GENRE_REFINE in system
    # 段序：评分标准 < 题材细则 < 输出要求（"\n\n" 连接的三/四段）
    assert (system.index(SCORER_STAND_RELEVANCE)
            < system.index(SCORER_STAND_GENRE_REFINE)
            < system.index(SCORER_FORMAT_SCENE_REF.format()))
    stub2 = _FlakyLLM([_full_body()])
    score_relevance(stub2, _spec(), _candidates(2), _cfg(), None)
    assert "题材标签不互斥" not in stub2.requests[0][0]["content"]


def test_system_prompt_genre_rejects_other_keys():
    """genre=True 仅接 "content:relevance" 键（终审 2.g 响亮校验）：其余
    键传 genre 是装配笔误——ValueError 响亮暴露而非静默把题材细则塞错腿
    （题材细则锚定内容级 relevance 评分标准，塞错腿会换掉错误腿的契约且
    无告警）；合法键不抛、其余键缺省 genre=False 照常组装。"""
    from tagplatform.services.generation.closed.scorer import _system_prompt
    with pytest.raises(ValueError, match="genre=True 只对"):
        _system_prompt("content:desc", genre=True)
    with pytest.raises(ValueError, match="genre=True 只对"):
        _system_prompt("scene:relevance", genre=True)
    with pytest.raises(ValueError, match="genre=True 只对"):
        _system_prompt("character:relevance", genre=True)
    _system_prompt("content:relevance", genre=True)  # 合法组合不抛
    _system_prompt("scene:relevance")  # 缺省 genre=False 各键照常
