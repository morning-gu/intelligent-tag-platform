"""三档输入消融实验测试（2027-01）。

档位：plot（剧情）/ plot_dialogue（剧情+台词）/ plot_dialogue_frame
（全量=现行为）。两轴判据：
- "dialogue" not in → 滤台词行 + 关台词情绪回推（assemble 渲染侧）；
- "frame" not in → 帧不发送（producer v5 腿自带档位裁剪：relevance 材料
  滤台词、visual 按权重与档位缺席；closed Phase 5 起 builds_prompt=True
  ——spec.prompt_text 恒空串，两栏模板/mock 模式 A/legacy Sevi 归一已随
  v4 臂退役）。

验收点：
- test_plot_tier_strips_dialogue：plot 档 prompt 无「台词：」行、无
  台词情绪回推行；plot_dialogue / 全量档台词行照常（默认档逐字=旧行为；
  模板型生产器假体钉通用渲染分支）；
- test_closed_spec_prompt_text_empty：closed（builds_prompt=True）全量
  档与无帧档 spec.prompt_text 恒空串——v5 腿 prompt 在 scorer.py 内自拼；
- test_build_spec_normalizes_and_validates：档位归一（None=set/tuple
  等价）与非法值 ValueError（未知元素/空集/非三档组合）；
- test_parse_two_column_contract：两栏契约缺 frame 节合法、多余 frame
  节容忍、缺 scene 节报错（v4 parse 契约，Task 3 随常量退役）；
- test_producer_frame_gated：无帧档 _resolve_frame_parts 短路 []，
  不读磁盘；
- test_start_transmits_modality_and_meta（test_closed_eval.py）：起跑
  透传 → spec.input_modalities 正确、meta.input_modality 留痕、
  版本恒 7（producer 单臂，档位不再改版本号）。
"""

import json

import tagplatform.services.generation.assemble as assemble_mod
import tagplatform.services.generation.closed.producer as closed_producer_mod
from tagplatform.capabilities.prompts.templates import CLOSED_TEMPLATE_TEXT
from tagplatform.services.generation.assemble import (
    AssemblyContext,
    build_spec,
)
from tagplatform.services.generation.closed.parse import (
    _CLOSED_MODALITIES_NO_FRAME,
    parse_closed_output,
)


class _FakeProducer:
    """装配假体：模板型生产器协议声明（builds_prompt=False → 走通用模板
    渲染分支；closed 真体已翻 builds_prompt=True，此处钉通用分支行为）。"""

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


# ---- assemble：closed 自拼声明（builds_prompt=True） ----


def test_closed_spec_prompt_text_empty(content_fixture):
    """closed 真生产器（Phase 5 起 builds_prompt=True）：全量档与无帧档的
    spec.prompt_text 恒空串——v5 腿在 scorer.py 内经 SCORER_TEMPLATE_TEXT
    五槽自拼 prompt，本生产器不再消费外部模板（档位裁剪在腿内材料层，
    不再有两栏模板切换）。"""
    from tagplatform.services.generation.closed.producer import (
        ClosedTagProducer,
    )

    assert ClosedTagProducer.builds_prompt is True
    ctx = AssemblyContext(library=object(), prompt_text="",
                          policy=assemble_mod.GenerationPolicy(),
                          producer=ClosedTagProducer())
    for modalities in (None, frozenset({"plot", "dialogue"}),
                       frozenset({"plot", "dialogue", "frame"})):
        spec = build_spec(ctx, content=content_fixture, task_id="t1",
                          asset_id="a1", run_id="r1",
                          input_modalities=modalities)
        assert spec.prompt_text == ""
        assert spec.input_modalities == modalities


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


# ---- producer：帧门控 ----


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
