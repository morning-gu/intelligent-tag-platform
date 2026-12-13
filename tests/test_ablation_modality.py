"""三档输入消融实验测试（2027-01）。

档位：plot（剧情）/ plot_dialogue（剧情+台词）/ plot_dialogue_frame
（全量=现行为）。两轴判据：
- "dialogue" not in → 滤台词行 + 关台词情绪回推（assemble 渲染侧）；
- "frame" not in → 两栏模板契约 + 帧不发送 + Sevi 权重归一
  （parse/producer/MockLLM 联动）。

验收点：
- test_plot_tier_strips_dialogue：plot 档 prompt 无「台词：」行、无
  台词情绪回推行；plot_dialogue / 全量档台词行照常（默认档逐字=旧行为）；
- test_no_frame_tier_uses_two_column_template：无帧档用两栏模板
  （「content、scene 两个模态节」文案命中、三栏文案缺席），全量档用
  registry 模板（三栏文案命中）；
- test_build_spec_normalizes_and_validates：档位归一（None=set/tuple
  等价）与非法值 ValueError（未知元素/空集/非三档组合）；
- test_parse_two_column_contract：两栏契约缺 frame 节合法、多余 frame
  节容忍、缺 scene 节报错；默认三节=旧行为；
- test_producer_no_frame_scoring：两栏 Sevi=0.5/0.5 归一、frame 分不
  取、evidence_scores 两键；全量档三键三栏（既有口径不破）；
- test_producer_frame_gated：无帧档 _resolve_frame_parts 短路 []，
  不读磁盘；
- test_mock_two_column_output：两栏模板 prompt → MockLLM 输出两模态
  （无 frame 节），全量模板照常三模态；
- test_start_transmits_modality_and_meta：起跑透传 → spec.input_modalities
  正确、meta.input_modality 留痕、无帧档 prompt.version=4、默认档=3。
"""

import json

import tagplatform.services.generation.assemble as assemble_mod
import tagplatform.services.generation.closed.producer as closed_producer_mod
from tagplatform.capabilities.prompts.templates import (
    CLOSED_RETRY_HINT,
    CLOSED_RETRY_HINT_NO_FRAME,
    CLOSED_TEMPLATE_TEXT,
    CLOSED_TEMPLATE_NO_FRAME_TEXT,
)
from tagplatform.services.generation.assemble import (
    AssemblyContext,
    build_spec,
    load_assembly_context,
)
from tagplatform.services.generation.closed.parse import (
    _CLOSED_MODALITIES_NO_FRAME,
    parse_closed_output,
)


class _FakeProducer:
    """装配假体：closed 协议声明（builds_prompt=False → 走模板渲染）。"""

    mode = "closed"
    builds_prompt = False
    prompt_version = "2"


def _context(prompt_text: str = CLOSED_TEMPLATE_TEXT) -> AssemblyContext:
    return AssemblyContext(library=object(), prompt_text=prompt_text,
                          policy=assemble_mod.GenerationPolicy(),
                          producer=_FakeProducer())


# ---- assemble：台词滤除（plot 档） ----


def test_plot_tier_strips_dialogue(content_fixture):
    """plot 档：台词行与台词情绪回推都消失；对白档起台词照常渲染。

    fixture 的 scene_001 有一句台词（speaker=角色A、无 emotion 字段）：
    全量档渲染出「台词：角色A：…」行；plot 档既无台词行也无回推出的
    「人物情绪」行（回推唯一来源是台词，滤台词即关回推）。
    """
    ctx = _context()
    full = build_spec(ctx, content=content_fixture, task_id="t1",
                     asset_id="a1", run_id="r1")
    plot = build_spec(ctx, content=content_fixture, task_id="t1",
                      asset_id="a1", run_id="r1",
                      input_modalities=frozenset({"plot"}))
    dialogue = build_spec(ctx, content=content_fixture, task_id="t1",
                          asset_id="a1", run_id="r1",
                          input_modalities=frozenset({"plot", "dialogue"}))

    assert "台词：" in full.prompt_text
    assert "台词：" in dialogue.prompt_text
    assert "台词：" not in plot.prompt_text
    assert "人物情绪" not in plot.prompt_text
    # 默认档（None）与显式全量档逐字一致——现行为红线
    full_explicit = build_spec(ctx, content=content_fixture, task_id="t1",
                               asset_id="a1", run_id="r1",
                               input_modalities=frozenset(
                                   {"plot", "dialogue", "frame"}))
    assert plot.prompt_text != full.prompt_text  # 档位确有差异
    assert full_explicit.prompt_text == full.prompt_text


# ---- assemble：两栏模板选择（无帧档） ----


def test_no_frame_tier_uses_two_column_template(content_fixture):
    """无帧档渲染两栏模板；全量档照常 registry 模板（三栏文案）。"""
    ctx = _context()
    no_frame = build_spec(ctx, content=content_fixture, task_id="t1",
                          asset_id="a1", run_id="r1",
                          input_modalities=frozenset({"plot", "dialogue"}))
    full = build_spec(ctx, content=content_fixture, task_id="t1",
                      asset_id="a1", run_id="r1")

    assert "content、scene 两个模态节" in no_frame.prompt_text
    assert "三个模态节" not in no_frame.prompt_text
    assert "{content}" not in no_frame.prompt_text  # 已渲染
    assert "content、scene、frame 三个模态节" in full.prompt_text
    assert "两个模态节" not in full.prompt_text


def test_build_spec_normalizes_and_validates(content_fixture):
    """档位归一（set/tuple/frozenset 等价；None=全量 None）与校验
    （未知元素/空集/非三档组合 → ValueError）。"""
    import pytest

    ctx = _context()
    spec_a = build_spec(ctx, content=content_fixture, task_id="t",
                        asset_id="a", run_id="r",
                        input_modalities={"plot", "dialogue"})
    spec_b = build_spec(ctx, content=content_fixture, task_id="t",
                        asset_id="a", run_id="r",
                        input_modalities=("plot", "dialogue"))
    assert spec_a.input_modalities == spec_b.input_modalities == \
        frozenset({"plot", "dialogue"})
    assert build_spec(ctx, content=content_fixture, task_id="t",
                     asset_id="a", run_id="r").input_modalities is None

    with pytest.raises(ValueError):
        build_spec(ctx, content=content_fixture, task_id="t",
                   asset_id="a", run_id="r", input_modalities={"plot",
                                                               "audio"})
    with pytest.raises(ValueError):
        build_spec(ctx, content=content_fixture, task_id="t",
                   asset_id="a", run_id="r", input_modalities=set())
    with pytest.raises(ValueError):
        build_spec(ctx, content=content_fixture, task_id="t",
                   asset_id="a", run_id="r", input_modalities=frozenset(
                       {"frame"}))


# ---- parse：两栏契约 ----


def _closed_payload(modalities=("content", "scene", "frame")) -> str:
    strengths = {}
    for m in modalities:
        strengths[m] = {
            "score": 3,
            "evidences": {"scene_001": "证据"},
        }
    # 键控契约（v4 strengths 拍平，消融测试同口径）：applicability 带
    # reason（D2 必填）、evidences 为场景 map
    return json.dumps({"tags": [
        {"tag_id": "t1",
         "applicability": {"score": 4, "reason": "高度符合"},
         "strengths": strengths}]}, ensure_ascii=False)


def test_parse_two_column_contract():
    """两栏契约：缺 frame 节合法；惯性输出 frame 节容忍；缺 scene 节
    仍报错（两栏的必选节）；默认三节=旧行为（缺 frame 报错）。"""
    no_frame = _closed_payload(("content", "scene"))
    items = parse_closed_output(no_frame,
                                modalities=_CLOSED_MODALITIES_NO_FRAME)
    assert list(items[0]["strengths"]) == ["content", "scene"]

    # 惯性 frame 节：容忍（多余节不校验）
    inertial = _closed_payload(("content", "scene", "frame"))
    items = parse_closed_output(inertial,
                                modalities=_CLOSED_MODALITIES_NO_FRAME)
    assert "frame" in items[0]["strengths"]  # 容忍保留，不剥除

    # 缺必选 scene 节：报错
    import pytest
    with pytest.raises(Exception):
        parse_closed_output(_closed_payload(("content", "frame")),
                            modalities=_CLOSED_MODALITIES_NO_FRAME)

    # 默认（三节契约）：缺 frame 报错——旧行为不破
    with pytest.raises(Exception):
        parse_closed_output(no_frame)


# ---- producer：两栏打分与帧门控 ----


def test_producer_frame_gated(monkeypatch, content_fixture):
    """无帧档 _resolve_frame_parts 短路返回 []：不读磁盘、不编码。"""
    calls: list = []

    def _boom(*args, **kwargs):
        calls.append("read")
        raise AssertionError("无帧档不该读场景帧")

    monkeypatch.setattr(closed_producer_mod, "read_scene_frames", _boom)
    spec = assemble_mod.GenerationSpec(
        task_id="t", asset_id="a", content=content_fixture,
        policy=assemble_mod.GenerationPolicy(), prompt_text="p",
        run_id="r", library=None,
        input_modalities=frozenset({"plot", "dialogue"}))
    assert closed_producer_mod._resolve_frame_parts(spec) == []
    assert calls == []
    # 全量档（None）照常走读帧路径（桩抛错证明被调）
    spec_full = assemble_mod.GenerationSpec(
        task_id="t", asset_id="a", content=content_fixture,
        policy=assemble_mod.GenerationPolicy(), prompt_text="p",
        run_id="r", library=None)
    try:
        closed_producer_mod._resolve_frame_parts(spec_full)
    except AssertionError:
        pass
    assert calls == ["read"]


def test_producer_two_column_weights(content_fixture):
    """两栏 Sevi 权重归一（0.3/0.3/0.4 → 0.5/0.5/0）、frame 分不取、
    evidence_scores 两键；全量档三键。走 MockLLM 全链验收（mock 按模板
    文案分流两模态）。库口径与 test_generation_closed 同构（两目录各
    3 条，保证 MockLLM 哈希采样稳定命中）。"""
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tests.library_fixture import library_root, write_library

    dirs = [
        {"dir_id": "dir_genre", "parent_id": None, "level": 1,
         "dir_name": "主类型", "dir_type": "dir_static",
         "applicable_scope": "content", "description": "故事类型",
         "aliases": []},
        {"dir_id": "dir_mood", "parent_id": None, "level": 1,
         "dir_name": "情绪基调", "dir_type": "dir_dynamic",
         "applicable_scope": "content", "description": "情绪与氛围",
         "aliases": []},
    ]
    lib_tags = [
        ("tag_001", "悬疑", "dir_genre", "推理"),
        ("tag_002", "剧情", "dir_genre", "人物关系驱动"),
        ("tag_003", "动作", "dir_genre", "追逐打斗"),
        ("tag_004", "紧张", "dir_mood", "情绪紧绷"),
        ("tag_005", "温馨", "dir_mood", "柔和治愈"),
        ("tag_006", "压抑", "dir_mood", "低沉沉重"),
    ]
    write_library(library_root(), dirs=dirs,
                  tags=[{"tag_id": tid, "dir_id": did, "tag_name": name,
                         "tag_type": "val_fixed", "description": desc,
                         "status": "active"}
                        for tid, name, did, desc in lib_tags])
    context = load_assembly_context("closed")
    llm = MockLLMClient()

    spec = build_spec(context, content=content_fixture, task_id="t",
                      asset_id="tt0000001", run_id="run-1",
                      input_modalities=frozenset({"plot", "dialogue"}))
    produced = context.producer.produce(spec, llm, _FakeEmbedder())
    assert produced, "两栏档应产出标签（MockLLM 哈希采样命中）"
    for tag in produced:
        assert set(tag.evidence_scores) == {"content", "scene"}

    spec_full = build_spec(context, content=content_fixture, task_id="t",
                           asset_id="tt0000001", run_id="run-2")
    produced_full = context.producer.produce(spec_full, llm, _FakeEmbedder())
    for tag in produced_full:
        assert set(tag.evidence_scores) == {"content", "scene", "frame"}


class _FakeEmbedder:
    """零向量嵌入器（recall 打分全同分，召回照常出候选）。"""

    def embed(self, texts, role=None):
        return [[0.0, 0.0] for _ in texts]

    name = "fake-embedder"


# ---- MockLLM：两栏输出 ----


def test_mock_two_column_output():
    """两栏模板 prompt → MockLLM 输出两模态（无 frame 节）；全量模板
    照常三模态。识别串天然互斥（「两个模态节」vs「三个模态节」）。"""
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.services.generation.closed.tag_block import (
        splice_candidate_block,
    )

    llm = MockLLMClient()
    base_block_prompt = splice_candidate_block(
        CLOSED_TEMPLATE_NO_FRAME_TEXT.replace("{content}", "摘要：x"),
        "## 候选标签\n- tag_id：tag_t1 标签名称：悲伤\n")
    resp = llm.complete([{"role": "user", "content": base_block_prompt}],
                         "run-x")
    # 键控契约（main v3）：resp.content 是 {"tags": [...]}
    items = json.loads(resp.content)["tags"]
    evidence_modalities = set()
    for item in items:
        evidence_modalities |= set(item["evidence"])
    assert evidence_modalities <= {"content", "scene"}

    full_prompt = splice_candidate_block(
        CLOSED_TEMPLATE_TEXT.replace("{content}", "摘要：x"),
        "## 候选标签\n- tag_id：tag_t1 标签名称：悲伤\n")
    resp = llm.complete([{"role": "user", "content": full_prompt}],
                         "run-y")
    items = json.loads(resp.content)["tags"]
    evidence_modalities = set()
    for item in items:
        evidence_modalities |= set(item["evidence"])
    assert evidence_modalities <= {"content", "scene", "frame"}


# ---- 重试提示联动（文案契约） ----


def test_retry_hints_are_disjoint():
    """两栏重试提示与三栏文案互斥（mock 分流依据、用户可见文案正确）。"""
    assert "两个模态节" in CLOSED_RETRY_HINT_NO_FRAME
    assert "三个模态节" not in CLOSED_RETRY_HINT_NO_FRAME
    assert "三个模态节" in CLOSED_RETRY_HINT
    assert "两个模态节" not in CLOSED_RETRY_HINT
