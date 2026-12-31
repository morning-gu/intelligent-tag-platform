"""closed 产出标签的置信度计算测试（阶段 2.5，2026-12）。

覆盖契约（用户口径）：
- Cmod 本地算术：s_m=(强度−1)/4、dij=|si−sj|、Cs=1−(d12+d13+d23)/3、
  Cc=max(dij)、Cmod=j·Cs+(1−j)(1−Cc)；全同分 → 1.0，极端分歧 → 低位；
- Ccons（v5 口径，Phase 5）：三次 Sevi（原判定 + 2 次重评——单标签
  证据腿 desc/dialogue(/visual) 各一轮，fuse_sevi 融合）总体方差 →
  exp(−As/b)；visual 腿启用时重评消息带多模态 parts（三次判定同条件）；
  重评失败降级为原分补位（As=0 → Ccons=1.0，partial 标注）；
- Cver（v2 模态两维）：LLM 输出三模态判定 JSON（Rn/充分度/T/V）；解析
  宽容（围栏/键名漂移/分值钳 1–5/缺模态补 Rn=0）；权重由充分度组合查
  固定菜单（本地），Cver = Σ Rn·Qn·(0.6T′+0.4V′)；全 Rn=0 / 失败降级
  0.5 占位；
- Craw 加权（默认 0.45/0.30/0.25，Settings 层归一化）并覆写
  tags[*].confidence；MD 报告含总览表、三张分量表与 partial 标注；
- apply_confidence 永不抛错（内部降级红线）：LLM 炸 / 材料缺全兜住，
  任务不落 failed；
- Mock 端到端（execute 路径）：同 run_id 哈希 → 三次分数相同 →
  Ccons=1.0；核验分支给确定性三模态判定（content 充分 / scene 支持 /
  frame 辅助，分值哈希采样）；落库 confidence=Craw ∈ [0.5, 1.0]。
- run_config 注入（2026-12-12 closed-run-config）：权重/参数读
  spec.closed_config 快照（起跑定格语义，settings 同拍钉非默认可分辨；
  Ccons 腿权重读 cfg.scorer_evi_weights——无 settings 字段，回落形态即
  常量）；closed_config=None 回落 settings 现值（回归锚：两形态输出
  一致）；producer/confidence 模块本地与 run_config 延迟 import 三处
  回落实现一致性（漂移哨兵）。

Mock 技巧：_ScriptedConfLLM 按调用序分流（重评腿 / 核验），重评桩契约
与 mock 模式 D 平契约同口径；_MockScorerVerifyLLM 把证据腿请求委托真
MockLLM（哈希分与生成同键同分）+ 固定核验判定，期望值按
`scorer_evi|{leg}|{run_id}|{tag_id}` 哈希分现算。
"""

import json
import math
import re
import threading

import pytest
from conftest import MOCK_EMBEDDER, MOCK_LLM
from sqlalchemy.orm import Session

from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.capabilities.llm.mock import (
    _extract_text, _scorer_leg_of_role, _score_five_point)
from tagplatform.services.generation import Evidence, GenerationSpec, ProducedTag
from tagplatform.services.generation.assemble import _render_content_text
from tagplatform.services.generation.closed.confidence import (
    ModalityVerdict,
    TagConfidence,
    _assign_modality_weights,
    _compute_c_mod,
    _compute_c_ver,
    _parse_verify_score,
    _reconsistency_sevi,
    _render_report,
    _sanitize_name,
    apply_confidence,
)
from tagplatform.services.generation.closed.parse import LLMParseError
from tagplatform.services.generation.closed.scorer import fuse_sevi
from tagplatform.services.generation.closed.run_config import (
    ClosedRunConfig,
    from_settings,
)
from tagplatform.settings import Settings, get_settings
from tests.library_fixture import write_library

from tests.test_task_runner import _CONTENT_DATA, _seed_catalog


# ---- 纯数学层：Cmod ----

def test_c_mod_extreme_split():
    """(1,5,1)：s=(0,1,0) → Cs=1/3、Cc=1 → Cmod=1/6。"""
    r = _compute_c_mod({"content": 1, "scene": 5, "frame": 1}, j=0.5)
    assert r.c_mod == pytest.approx(1.0 / 6.0)


# ---- Cver 解析层（v2 模态契约）----

def _v(r=1, suf="充分", t=None, v=None):
    return ModalityVerdict(r=r, sufficiency=suf, t=t, v=v)


def test_parse_verify_score_full_contract():
    raw = json.dumps({"modalities": {
        "content": {"r": 1, "sufficiency": "充分", "t": 4, "v": 5},
        "scene": {"r": 1, "sufficiency": "支持", "t": 3, "v": 4},
        "frame": {"r": 0, "sufficiency": "辅助"},
    }}, ensure_ascii=False)
    verdicts = _parse_verify_score(raw)
    assert verdicts["content"] == _v(1, "充分", 4, 5)
    assert verdicts["scene"] == _v(1, "支持", 3, 4)
    assert verdicts["frame"] == _v(0, "辅助")  # Rn=0 → t/v 置 None


def test_parse_verify_score_fenced_and_clamped():
    fenced = "```json\n" + json.dumps({"modalities": {
        "content": {"r": 1, "sufficiency": "充分", "t": 9, "v": 0},
    }}) + "\n```"
    verdicts = _parse_verify_score(fenced)
    assert verdicts["content"].t == 5   # 钳 1–5
    assert verdicts["content"].v == 1
    # 缺失模态补 Rn=0；键名漂移容忍（"模态"）
    drift = json.dumps({"模态": {"content": {"r": 1, "sufficiency": "充分",
                                             "t": 2, "v": 2}}})
    verdicts = _parse_verify_score(drift)
    assert verdicts["content"] == _v(1, "充分", 2, 2)
    assert verdicts["scene"] == _v(0, "") and verdicts["frame"] == _v(0, "")


def test_parse_verify_score_rejects_garbage():
    with pytest.raises(LLMParseError):
        _parse_verify_score("完全不是 JSON")
    with pytest.raises(LLMParseError):
        _parse_verify_score('{"other": 3}')
    # 旧契约 {"score": N} 已退役：缺 modalities 键 → 解析失败
    with pytest.raises(LLMParseError):
        _parse_verify_score('{"score": 4}')


def test_parse_verify_score_bad_sufficiency_falls_back():
    """异常充分度文案归「辅助」（最保守档），不抛错。"""
    raw = json.dumps({"modalities": {
        "content": {"r": 1, "sufficiency": "特别充分", "t": 4, "v": 4},
    }})
    verdicts = _parse_verify_score(raw)
    assert verdicts["content"].sufficiency == "充分"
    raw_bad = json.dumps({"modalities": {
        "content": {"r": 1, "sufficiency": "???", "t": 4, "v": 4},
    }})
    assert _parse_verify_score(raw_bad)["content"].sufficiency == "辅助"


# ---- Cver 权重菜单（本地映射）----

def test_weights_two_relevant_modalities():
    """二模态菜单 6 组合 + 大权重归充分模态。"""
    def weights(suf_a, suf_b):
        verdicts = {"content": _v(1, suf_a, 4, 4),
                    "scene": _v(1, suf_b, 4, 4), "frame": _v(0)}
        return _assign_modality_weights(verdicts)
    assert weights("充分", "充分") == {"content": 0.5, "scene": 0.5, "frame": 0.0}
    assert weights("充分", "支持") == {"content": 0.7, "scene": 0.3, "frame": 0.0}
    assert weights("充分", "辅助") == {"content": 0.9, "scene": 0.1, "frame": 0.0}
    assert weights("支持", "支持") == {"content": 0.5, "scene": 0.5, "frame": 0.0}
    assert weights("支持", "辅助") == {"content": 0.7, "scene": 0.3, "frame": 0.0}
    assert weights("辅助", "辅助") == {"content": 0.5, "scene": 0.5, "frame": 0.0}


def test_weights_two_modalities_ranking():
    """同级并列：大权重给 V 高者；V 平比 T；再平按 content→scene→frame。"""
    verdicts = {"content": _v(1, "充分", 4, 5), "scene": _v(1, "充分", 5, 4),
                "frame": _v(0)}
    w = _assign_modality_weights(verdicts)
    assert w["content"] == 0.5 and w["scene"] == 0.5  # 同级 0.5:0.5 无排序问题
    # 不同级（充分 vs 辅助）→ 0.9:0.1，充分方拿大权重
    verdicts = {"content": _v(1, "辅助", 5, 5), "scene": _v(1, "充分", 2, 2),
                "frame": _v(0)}
    w = _assign_modality_weights(verdicts)
    assert w["scene"] == 0.9 and w["content"] == 0.1


def test_weights_three_relevant_modalities():
    """三模态菜单归并四类：全有效 / 两有效+辅助 / 一有效+两辅助 / 全辅助。"""
    def weights(sufs, t_v=(4, 4)):
        verdicts = {m: _v(1, s, t_v[0], t_v[1]) for m, s in
                   zip(("content", "scene", "frame"), sufs)}
        return _assign_modality_weights(verdicts)
    # 三个都有效（充分/支持任一组合）→ {0.4, 0.3, 0.3}
    for sufs in (("充分", "充分", "充分"), ("充分", "支持", "支持"),
                 ("支持", "支持", "支持"), ("充分", "充分", "支持")):
        w = weights(sufs)
        assert sorted(w.values()) == [0.3, 0.3, 0.4]
        assert sum(w.values()) == pytest.approx(1.0)
    # 两个有效 + 一个辅助 → {0.5, 0.4, 0.1}
    for sufs in (("充分", "充分", "辅助"), ("充分", "支持", "辅助"),
                 ("支持", "支持", "辅助")):
        w = weights(sufs)
        assert sorted(w.values()) == [0.1, 0.4, 0.5]
    # 一个有效 + 两个辅助 → {0.7, 0.2, 0.1}
    for sufs in (("充分", "辅助", "辅助"), ("支持", "辅助", "辅助")):
        w = weights(sufs)
        assert sorted(w.values()) == [0.1, 0.2, 0.7]
    # 全辅助 → {0.4, 0.3, 0.3}
    w = weights(("辅助", "辅助", "辅助"))
    assert sorted(w.values()) == [0.3, 0.3, 0.4]


def test_weights_three_modalities_ranking():
    """三模态同级并列：大权重给更充分/V 更高模态。"""
    # 充分×2+支持 → 0.4 给充分（V 高者），0.3/0.3 分给其余
    verdicts = {"content": _v(1, "充分", 4, 4), "scene": _v(1, "充分", 4, 5),
                "frame": _v(1, "支持", 5, 5)}
    w = _assign_modality_weights(verdicts)
    assert w["scene"] == 0.4       # 充分 + V 高
    assert w["content"] == 0.3    # 充分但 V 低
    assert w["frame"] == 0.3
    # 充分+辅助×2 → 0.7:0.2:0.1：充分拿 0.7，辅助按 V 分 0.2/0.1
    verdicts = {"content": _v(1, "辅助", 4, 5), "scene": _v(1, "辅助", 4, 4),
                "frame": _v(1, "充分", 2, 2)}
    w = _assign_modality_weights(verdicts)
    assert w["frame"] == 0.7 and w["content"] == 0.2 and w["scene"] == 0.1


def test_weights_single_relevant_modality():
    """两模态 Rn=0 → 剩余模态权重 1。"""
    verdicts = {"content": _v(0), "scene": _v(0), "frame": _v(1, "充分", 3, 3)}
    assert _assign_modality_weights(verdicts) == {
        "content": 0.0, "scene": 0.0, "frame": 1.0}


def test_c_ver_computation_and_all_zero_degrades():
    """Cver = Σ Rn·Qn·(0.6T′+0.4V′)；全 Rn=0 抛错（上层降级）。"""
    verdicts = {"content": _v(1, "充分", 5, 5), "scene": _v(1, "充分", 5, 5),
                "frame": _v(1, "充分", 5, 5)}
    c_ver, w = _compute_c_ver(verdicts)
    assert c_ver == pytest.approx(1.0)          # 全满分
    assert sorted(w.values()) == [0.3, 0.3, 0.4]
    # 单模态：Qn=1，Cver,n = 0.6·0.75+0.4·0.75 = 0.75
    verdicts = {"content": _v(1, "充分", 4, 4), "scene": _v(0), "frame": _v(0)}
    c_ver, w = _compute_c_ver(verdicts)
    assert c_ver == pytest.approx(0.75)
    assert w["content"] == 1.0
    # 全 Rn=0 → ValueError（调用方降级 0.5 + partial）
    with pytest.raises(ValueError):
        _compute_c_ver({"content": _v(0), "scene": _v(0), "frame": _v(0)})


# ---- 文件名清洗 ----

def test_sanitize_name():
    assert _sanitize_name("流浪地球 2 / EP:01") == "流浪地球_2_EP_01"
    assert _sanitize_name("") == "asset"
    assert _sanitize_name('a/b\\c:d*e?f"g<h>i|j') == "a_b_c_d_e_f_g_h_i_j"


# ---- 桩 LLM：按调用分流（重评证据腿 / 核验） ----

def _scorer_tag_id(text: str) -> str:
    """评分腿 user 的「# 标签列表」节内首个 tag_id（与 mock 同口径——
    候选块在 user 末尾，无结束节头）。"""
    section = text.partition("# 标签列表")[2]
    match = re.search(r"^- tag_id：(\S+) 标签名称：", section, re.MULTILINE)
    return match.group(1)


def _scorer_leg(text: str) -> str:
    """重评 prompt 的腿名（system 角色段「仅根据」子句——mock 同口径）。"""
    leg = _scorer_leg_of_role(text.partition("评分标准（1-5）：")[0])
    assert leg != "rel"  # 重评请求都是证据腿
    return leg


class _ScriptedConfLLM:
    """置信度环节专用桩：按 prompt 特征分流，计数调用次数。

    - 评分腿请求（system 评分标准段「评分标准（1-5）：」+ user「# 标签
      列表」候选块——mock 模式 D 双锚同口径）：Ccons 重评请求 → 按轮序
      取 rounds[i] 的该腿分值，输出平契约
      {"tags": [{tag_id, score, reason}]}（单标签批，tag_id 从「# 标签
      列表」节解析、腿名从 system 角色段「仅根据」子句判别）；
    - 含 "## 证据核验"：Cver 核验请求 → 返回三模态判定 JSON
      （verify_output，默认单模态 content：Rn=1 充分 T=V=4 → Cver=0.75）；
    - 其余：抛 AssertionError（置信度环节不应发其他请求）。

    rounds 每项为一轮的腿分 dict（如 {"desc": 4, "dialogue": 5}），轮序
    按调用计（re_calls // len(legs)——legs 与启用腿集一致，轮内按 legs
    序调用）；轮数超出 rounds 长度时**索引回绕**（% len(rounds)——单元素
    rounds = 两轮同分，老桩 % 语义的轮粒度版；不回绕会让第 2 轮越界
    IndexError 被上层降级吞掉、测试静默变红转绿）。消息取文本走
    _extract_text 口径（纯文本与多模态 parts 两种形态兼容——Ccons/Cver
    有帧时消息带关键帧 parts）。

    线程安全（2027-01 confidence 并行）：计数器 += 经锁原子化；轮序
    口径「按调用计」依赖串行序——本桩现仅用于单标签用例（串行路径
    零漂移），多标签并行用例须用按 prompt 解析的桩（如
    _MockScorerVerifyLLM 委托 MOCK_LLM 按哈希键分）。
    """

    def __init__(self, rounds: list[dict[str, int]] | None = None,
                 verify_output: dict | None = None,
                 legs: tuple[str, ...] = ("desc", "dialogue")):
        self._rounds = rounds or [{"desc": 5, "dialogue": 5}]
        self._legs = legs
        self._verify = (verify_output if verify_output is not None
                        else {"modalities": {
                            "content": {"r": 1, "sufficiency": "充分",
                                        "t": 4, "v": 4}}})
        self._lock = threading.Lock()
        self.re_calls = 0
        self.verify_calls = 0

    model = "stub-conf"

    def complete(self, messages, run_id, json_mode=True):
        text = _extract_text(messages)
        if "## 证据核验" in text:
            with self._lock:
                self.verify_calls += 1
            return LLMResponse(
                content=json.dumps(self._verify, ensure_ascii=False),
                usage={}, raw={}, ok=True)
        if "# 标签列表" in text and "评分标准（1-5）：" in text:
            with self._lock:
                round_scores = self._rounds[
                    (self.re_calls // len(self._legs)) % len(self._rounds)]
                self.re_calls += 1
            item = {
                "tag_id": _scorer_tag_id(text),
                "score": round_scores[_scorer_leg(text)],
                "reason": "重评判定理由",
            }
            return LLMResponse(content=json.dumps({"tags": [item]},
                                                  ensure_ascii=False),
                               usage={}, raw={}, ok=True)
        raise AssertionError(f"置信度环节收到意外请求：{text[:200]!r}")


def _mock_leg_scores(run_id: str, tag_id: str,
                     legs: tuple[str, ...] = ("desc", "dialogue",
                                              "visual")) -> dict[str, int]:
    """mock 模式 D 证据腿哈希分（接口契约锚：scorer_evi|{leg}|{run}|{tag}）。"""
    return {leg: _score_five_point(f"scorer_evi|{leg}|{run_id}|{tag_id}")
            for leg in legs}


class _MockScorerVerifyLLM:
    """Ccons 走真 MockLLM 模式 D + Cver 固定判定的混合桩。

    证据腿 prompt 委托 MOCK_LLM（哈希分与生成时同键同分——全流程/配置
    注入用例的 Ccons 期望值按 _mock_leg_scores 现算）；核验请求返回固定
    单模态判定（content 充分 T=V=4 → Cver=0.75）。evi_calls/verify_calls
    供调用计数断言。
    """

    model = "mock-scorer-verify"

    def __init__(self, verify_output: dict | None = None):
        self._verify = (verify_output if verify_output is not None
                        else {"modalities": {
                            "content": {"r": 1, "sufficiency": "充分",
                                        "t": 4, "v": 4}}})
        self._lock = threading.Lock()
        self.evi_calls = 0
        self.verify_calls = 0

    def complete(self, messages, run_id, json_mode=True):
        text = _extract_text(messages)
        if "## 证据核验" in text:
            with self._lock:
                self.verify_calls += 1
            return LLMResponse(
                content=json.dumps(self._verify, ensure_ascii=False),
                usage={}, raw={}, ok=True)
        with self._lock:
            self.evi_calls += 1
        return MOCK_LLM.complete(messages, run_id)


class _CaptureVerifyLLM:
    """核验 prompt 捕获壳：记录收到的核验消息文本，返回固定判定。"""

    def __init__(self):
        self.verify_prompts: list[str] = []

    model = "stub-capture"

    def complete(self, messages, run_id, json_mode=True):
        text = _extract_text(messages)
        if "## 证据核验" in text:
            self.verify_prompts.append(text)
            return LLMResponse(content=json.dumps({"modalities": {
                "content": {"r": 1, "sufficiency": "充分", "t": 4, "v": 4}},
            }, ensure_ascii=False), usage={}, raw={}, ok=True)
        raise AssertionError(f"非核验请求：{text[:200]!r}")


def test_verify_evidence_prompt_structure(session):
    """Cver 核验 prompt 结构（v3 自拼材料重做）：

    常量（角色定位 + 判定表）→「## 影视内容」节（_render_content_text
    自拼，不复用 spec.prompt_text）→ 待核验标签（含描述/别名行，缺则省）
    → 证据条目带时间区间 → 输出行置尾（单花括号）。
    """
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import (
        build_spec,
        load_assembly_context,
    )

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    spec = build_spec(context, content=content, task_id="conf_vp",
                      asset_id="asset_x", run_id="conf_vp:run1")
    tag = ProducedTag(
        origin="catalog", tag_id="tag_g_00", tag_name="类型标签0",
        candidate_type=None, candidate_description=None,
        relevance_score=0.9, confidence=0.75,
        evidence=[Evidence(scene_id="scene_001", start_ms=120000,
                           end_ms=180000, description="证据A")],
        dir_id="dir_genre", evidence_scores={"content": 4, "scene": 5,
                                             "frame": 4},
    )
    llm = _CaptureVerifyLLM()
    from tagplatform.services.generation.closed.confidence import (
        _verify_evidence,
    )
    verdicts = _verify_evidence(spec, tag, llm, frame_parts=[])
    assert verdicts["content"] == _v(1, "充分", 4, 4)
    assert len(llm.verify_prompts) == 1
    text = llm.verify_prompts[0]
    # 结构骨架：常量起头（角色定位紧随节头）→ 资产节 → 标签 → 证据 → 输出行
    assert text.startswith("## 证据核验\n\n你是影视内容标签证据核验员。")
    assert "\n## 影视内容\n" in text
    assert "《" in text  # _render_content_text 首行《标题》
    assert "摘要：" in text
    assert "- scene_001 [120000-180000] 两名人物在仓库中发生激烈争执" in text
    # 待核验标签：名称 + 描述（库反查「类型描述文本0」）+ 别名（无 → 省行）
    assert "### 待核验标签：类型标签0" in text
    assert "标签描述：类型描述文本0" in text
    assert "标签别名" not in text
    # 证据条目带时间区间
    assert "- 场景 scene_001 [120000-180000]：证据A" in text
    # 输出行置尾、单花括号合法
    assert text.rstrip().endswith(
        '不要输出其他文字。')
    assert '{"modalities": {"content"' in text
    # 生成契约残留不出现（自拼材料红线）：v4 模板指令 + 评分腿契约节头
    assert "只输出 JSON 数组" not in text
    assert "## 候选标签" not in text
    assert "## 评估流程" not in text
    assert "{{" not in text
    # 不复用生成 prompt（closed builds_prompt=True 后 spec.prompt_text 恒
    # 空串——评分腿契约锚（# 标签列表 节头、评分标准（1-5）： 标准段锚）
    # 也不得出现）
    assert "# 标签列表" not in text and "评分标准（1-5）：" not in text


def test_verify_evidence_prompt_no_evidence_placeholder(session):
    """无证据标签：渲染「（该标签无证据条目）」占位，标签描述走
    candidate_description 回退（无库标签定义时）。"""
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import (
        build_spec,
        load_assembly_context,
    )
    from tagplatform.services.generation.closed.confidence import (
        _verify_evidence,
    )

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    spec = build_spec(context, content=content, task_id="conf_vp2",
                      asset_id="asset_x", run_id="conf_vp2:run1")
    tag = ProducedTag(
        origin="new", tag_id=None, tag_name="自创标签",
        candidate_type=None, candidate_description="候选描述X",
        relevance_score=0.9, confidence=0.75,
        evidence=[],
        dir_id=None, evidence_scores={},
    )
    llm = _CaptureVerifyLLM()
    _verify_evidence(spec, tag, llm, frame_parts=[])
    text = llm.verify_prompts[0]
    assert "### 待核验标签：自创标签" in text
    assert "标签描述：候选描述X" in text  # 库反查无果 → 候选描述回退
    assert "（该标签无证据条目）" in text
    assert "标签别名" not in text


def test_apply_confidence_threads_applicability_reason(session, tmp_path):
    """v4 D8 贯通：applicability.reason → ProducedTag.applicability_reason →
    Cver 核验材料「打分理由：」行。

    产出构造走真实 producer + mock（Phase 5 起恒走 v5：relevance 腿
    reason 字面量「mock 判定理由：{tag_id}（{scene_id}）」经映射落进
    ProducedTag，parse 层已拒空值）；核验 prompt 捕获沿用文件内既有
    spy 模式（双分流桩 + verify_prompts 记录）。兼容臂：直接构造的
    标签不传 reason（默认 None，旧构造路径/兼容形态）→ 核验 prompt
    省行。
    """
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import (
        build_spec,
        load_assembly_context,
    )
    from tagplatform.services.generation.closed.producer import ClosedTagProducer

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    spec = build_spec(context, content=content, task_id="conf_reason",
                      asset_id="asset_x", run_id="conf_reason:run1")
    produced = ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)
    assert produced, "mock 召回 + 30 候选应产出非空标签集"
    # v5 映射把 relevance 腿 reason 带进行（mock 模式 D 字面量
    # 「mock 判定理由：{tag_id}（{scene_id}）」——场景引用由哈希选，
    # 断言按前缀锚定 tag_id）
    for tag in produced:
        assert tag.applicability_reason.startswith(
            f"mock 判定理由：{tag.tag_id}")

    # 兼容臂：不传新字段的构造路径 → 默认 None（向后兼容）
    tag_without = ProducedTag(
        origin="catalog", tag_id="tag_g_00", tag_name="类型标签0",
        candidate_type=None, candidate_description=None,
        relevance_score=0.9, confidence=0.75,
        evidence=[Evidence(scene_id="scene_001", start_ms=120000,
                           end_ms=180000, description="证据A")],
        dir_id="dir_genre", evidence_scores={"content": 4, "scene": 5,
                                             "frame": 4},
    )

    class _ReasonCaptureLLM:
        """_ScriptedConfLLM 的捕获变体：重评证据腿/核验双分流应答（重评走
        v5 平契约——每腿恒 5 分 → Sevi=1.0，核验材料零干扰），另记录核验
        消息文本（消息取文本走 _extract_text 口径）。"""

        model = "stub-reason"

        def __init__(self):
            self.verify_prompts: list[str] = []

        def complete(self, messages, run_id, json_mode=True):
            text = _extract_text(messages)
            if "# 标签列表" in text and "评分标准（1-5）：" in text:
                item = {"tag_id": _scorer_tag_id(text), "score": 5,
                        "reason": "重评判定理由"}
                return LLMResponse(content=json.dumps({"tags": [item]},
                                                      ensure_ascii=False),
                                   usage={}, raw={}, ok=True)
            if "## 证据核验" in text:
                self.verify_prompts.append(text)
                return LLMResponse(content=json.dumps({"modalities": {
                    "content": {"r": 1, "sufficiency": "充分", "t": 4, "v": 4},
                }}, ensure_ascii=False), usage={}, raw={}, ok=True)
            raise AssertionError(f"置信度环节收到意外请求：{text[:200]!r}")

    llm = _ReasonCaptureLLM()
    apply_confidence([*produced, tag_without], spec, "理由贯通", session, llm,
                     report_dir=tmp_path / "reason-out")
    # 逐标签一次核验调用。标签并行（2027-01 全并行）下完成序不确定，
    # 配对按内容不按序：各 prompt 含各自 reason 行（reason 按 tag_id
    # 唯一），None 臂按「无打分理由行」识别。
    assert len(llm.verify_prompts) == len(produced) + 1
    for tag in produced:
        matched = [text for text in llm.verify_prompts
                   if f"打分理由：{tag.applicability_reason}" in text]
        assert len(matched) == 1
        text = matched[0]
        # 行位置：标签描述/别名行之后、证据条目之前
        assert text.index("标签描述：") < text.index("打分理由：")
        if tag.evidence:
            assert text.index("打分理由：") < text.index("证据条目：")
    # None 臂：核验材料无「打分理由：」行（核验常量 prose 亦提及打分
    # 理由，行存在性按行首全角冒号锚定）——恰好一条无理由行的 prompt
    none_arm = [text for text in llm.verify_prompts
                if "打分理由：" not in text]
    assert len(none_arm) == 1


def test_apply_confidence_full_flow(session, tmp_path, monkeypatch):
    """全流程：重评两轮（模式 D 哈希分）→ Ccons/Cver/Cmod → Craw 覆写 +
    报告落盘。

    Ccons 走 mock 模式 D 单标签哈希分（哈希键 scorer_evi|{leg}|{run_id}|
    {tag_id}，两轮同键同分）；Cver 核验给固定单模态判定（0.75）；Cmod 读
    evidence_scores（legacy 三键）。手工构造标签的原判分 confidence 与
    哈希分不同 → As>0，方差的「原判 vs 重评」轴保留。
    """
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import build_spec, load_assembly_context

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    spec = build_spec(context, content=content, task_id="conf_t1",
                      asset_id="asset_x", run_id="conf_t1:run1")
    llm = _MockScorerVerifyLLM()
    tag_a = ProducedTag(
        origin="catalog", tag_id="tag_g_00", tag_name="类型标签0",
        candidate_type=None, candidate_description=None,
        relevance_score=0.9, confidence=0.75,
        evidence=[Evidence(scene_id="scene_001", start_ms=1, end_ms=2,
                           description="证据A")],
        dir_id="dir_genre", evidence_scores={"content": 4, "scene": 5, "frame": 4},
    )
    tag_b = ProducedTag(
        origin="catalog", tag_id="tag_g_01", tag_name="类型标签1",
        candidate_type=None, candidate_description=None,
        relevance_score=0.8, confidence=0.6,
        evidence=[Evidence(scene_id="scene_001", start_ms=1, end_ms=2,
                           description="证据B")],
        dir_id="dir_genre", evidence_scores={"content": 5, "scene": 5, "frame": 5},
    )
    report_dir = tmp_path / "conf-out"
    results = apply_confidence([tag_a, tag_b], spec, "测试资产", session, llm,
                               report_dir=report_dir)

    assert len(results) == 2
    ra, rb = results
    # --- 标签 A：Ccons 三次 [0.75, Sevi, Sevi]（两轮同键同分） ---
    # 腿权重 = ClosedRunConfig 回落形态的 scorer_evi_weights 常量
    # （0.5,0.5,0.0——无 settings 字段，visual 腿缺席）
    sevi_weights = {"desc": 0.5, "dialogue": 0.5, "visual": 0.0}
    sevi_a = fuse_sevi(_mock_leg_scores("conf_t1:run1", "tag_g_00"),
                       sevi_weights)
    assert ra.sevi_scores == pytest.approx([0.75, sevi_a, sevi_a])
    mean = (0.75 + sevi_a + sevi_a) / 3
    var = ((0.75 - mean) ** 2 + 2 * (sevi_a - mean) ** 2) / 3
    assert ra.variance == pytest.approx(var)
    assert ra.c_cons == pytest.approx(math.exp(-var / 0.2))
    assert not ra.cons_partial
    # Cver：单模态判定 content(充分 T4 V4) → Qn=1，
    # Cver = 0.6·(3/4) + 0.4·(3/4) = 0.75
    assert ra.verify_score["content"] == _v(1, "充分", 4, 4)
    assert ra.ver_weights == {"content": 1.0, "scene": 0.0, "frame": 0.0}
    assert ra.c_ver == pytest.approx(0.75)
    assert not ra.ver_partial
    # Cmod (4,5,4)
    assert ra.c_mod == pytest.approx(0.5 * (1 - 0.5 / 3) + 0.5 * 0.75)
    assert not ra.mod_partial
    # Craw 加权覆写
    w = get_settings().closed_confidence_weight_values
    expected_a = (w[0] * ra.c_cons + w[1] * 0.75 + w[2] * ra.c_mod)
    assert ra.c_raw == pytest.approx(expected_a)
    assert tag_a.confidence == pytest.approx(expected_a)

    # --- 标签 B：三次 [0.6, Sevi_b, Sevi_b]（哈希分 5/5 → Sevi=1.0，
    # 原判 0.6 与重评的差驱动方差） ---
    sevi_b = fuse_sevi(_mock_leg_scores("conf_t1:run1", "tag_g_01"),
                       sevi_weights)
    assert rb.sevi_scores == pytest.approx([0.6, sevi_b, sevi_b])
    mean_b = (0.6 + 2 * sevi_b) / 3
    var_b = ((0.6 - mean_b) ** 2 + 2 * (sevi_b - mean_b) ** 2) / 3
    assert rb.variance == pytest.approx(var_b)
    assert rb.c_cons == pytest.approx(math.exp(-var_b / 0.2))
    assert rb.c_mod == 1.0  # (5,5,5) 全同
    expected_b = (w[0] * rb.c_cons + w[1] * 0.75 + w[2] * 1.0)
    assert tag_b.confidence == pytest.approx(expected_b)

    # 调用计数：重评 2 轮 × 2 腿 × 2 标签 = 8 次；核验 2 次
    assert llm.evi_calls == 8
    assert llm.verify_calls == 2

    # 报告落盘
    reports = list(report_dir.glob("*.md"))
    assert len(reports) == 1
    text = reports[0].read_text(encoding="utf-8")
    assert "测试资产" in text
    assert "类型标签0" in text and "类型标签1" in text
    assert "partial" not in text  # 全分量成功，无降级标注


def test_apply_confidence_degrades_when_llm_fails(session, tmp_path,
                                                   monkeypatch):
    """降级红线：LLM 炸 + 核验炸 → 占位分量 + partial，绝不抛错。"""
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import build_spec, load_assembly_context

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    spec = build_spec(context, content=content, task_id="conf_t2",
                      asset_id="asset_x", run_id="conf_t2:run1")

    class BrokenLLM:
        model = "broken"
        def complete(self, messages, run_id, json_mode=True):
            return LLMResponse(content="", usage={}, raw={"error": "boom"},
                               ok=False)

    tag = ProducedTag(
        origin="catalog", tag_id="tag_g_00", tag_name="类型标签0",
        candidate_type=None, candidate_description=None,
        relevance_score=0.9, confidence=0.75,
        evidence=[], dir_id="dir_genre",
        evidence_scores={"content": 4, "scene": 5, "frame": 4},
    )
    results = apply_confidence([tag], spec, "炸了也稳", session, BrokenLLM(),
                               report_dir=tmp_path / "broken-out")

    assert len(results) == 1
    r = results[0]
    # Ccons：重评失败 → 原分补位（三同分 → As=0 → 1.0）+ partial
    assert r.cons_partial
    assert r.sevi_scores == [0.75, 0.75, 0.75]
    assert r.c_cons == pytest.approx(1.0)
    # Cver：失败 → 0.5 占位 + partial
    assert r.ver_partial
    assert r.c_ver == pytest.approx(0.5)
    # Cmod：evidence_scores 在 → 正常算
    assert not r.mod_partial
    w = get_settings().closed_confidence_weight_values
    expected = (w[0] * 1.0 + w[1] * 0.5
                + w[2] * (0.5 * (1 - 0.5 / 3) + 0.5 * 0.75))
    assert r.c_raw == pytest.approx(expected)
    assert tag.confidence == pytest.approx(expected)
    # 报告写盘正常（partial 标注可见）
    reports = list((tmp_path / "broken-out").glob("*.md"))
    assert len(reports) == 1
    text = reports[0].read_text(encoding="utf-8")
    assert "partial" in text


def test_apply_confidence_missing_evidence_scores_degrades(session,
                                                            tmp_path,
                                                            monkeypatch):
    """缺 evidence_scores（旧数据/直构造）→ Cmod 占位 0.5 + partial。"""
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import build_spec, load_assembly_context

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    spec = build_spec(context, content=content, task_id="conf_t3",
                      asset_id="asset_x", run_id="conf_t3:run1")
    llm = _ScriptedConfLLM(
        rounds=[{"desc": 5, "dialogue": 5}],
        verify_output={"modalities": {
            "content": {"r": 1, "sufficiency": "充分", "t": 5, "v": 5}}},
    )
    tag = ProducedTag(
        origin="catalog", tag_id="tag_g_00", tag_name="类型标签0",
        candidate_type=None, candidate_description=None,
        relevance_score=0.9, confidence=1.0,
        evidence=[], dir_id="dir_genre",
        # evidence_scores 缺省（None）
    )
    results = apply_confidence([tag], spec, "缺读数", session, llm,
                               report_dir=tmp_path / "noscore-out")
    r = results[0]
    assert r.mod_partial
    assert r.c_mod == pytest.approx(0.5)
    # Ccons 重评成功（单元素 rounds 索引回绕 → 两轮同 5 分 → Sevi=1.0；
    # 原分 1.0 → 三次全 1.0）。cons_partial 断言钉「没走降级」——桩轮序
    # 越界会被上层原分补位吞掉、c_cons 照样 1.0（评审 Important 实锤）
    assert not r.cons_partial
    assert r.c_cons == pytest.approx(1.0)
    # Cver：单模态满分 → Cver=1.0
    assert r.c_ver == pytest.approx(1.0)
    w = get_settings().closed_confidence_weight_values
    assert r.c_raw == pytest.approx(w[0] * 1.0 + w[1] * 1.0 + w[2] * 0.5)
    assert tag.confidence == pytest.approx(r.c_raw)


def test_apply_confidence_v5_vocab_evidence_scores_partial(session, tmp_path):
    """v5 词表 evidence_scores（终审 Important 1 回归锚，2026-12-15）：

    v5 scorer 臂带视觉腿时 evidence_scores = {"desc","dialogue","visual"}
    （恰 3 键，producer _produce_v5）——旧 len>=3 守卫放行 →
    _compute_c_mod 硬编码 content/scene/frame 三键 KeyError →
    apply_confidence 兜底整体降级返回 []（run 照常 succeeded，整臂置信度
    被静默清空）。键集感知守卫后走既有占位分支：Cmod 0.5 + partial，
    其余分量照算、Craw 照写。legacy 三键路径正常算由
    test_apply_confidence_full_flow 等既有用例守门。
    """
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import build_spec, load_assembly_context

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    spec = build_spec(context, content=content, task_id="conf_t6",
                      asset_id="asset_x", run_id="conf_t6:run1")
    llm = _ScriptedConfLLM(
        rounds=[{"desc": 5, "dialogue": 5}],
        verify_output={"modalities": {
            "content": {"r": 1, "sufficiency": "充分", "t": 5, "v": 5}}},
    )
    tag = ProducedTag(
        origin="catalog", tag_id="tag_g_00", tag_name="类型标签0",
        candidate_type=None, candidate_description=None,
        relevance_score=0.9, confidence=1.0,
        evidence=[], dir_id="dir_genre",
        # v5 词表：3 键但非 legacy 三元组（旧守卫下此处触发整臂静默降级）
        evidence_scores={"desc": 4, "dialogue": 3, "visual": 5},
    )
    results = apply_confidence([tag], spec, "v5 词表", session, llm,
                               report_dir=tmp_path / "v5vocab-out")
    # 不炸不清臂：结果非空（旧守卫下这里是 []）
    assert len(results) == 1
    r = results[0]
    assert r.mod_partial
    assert r.c_mod == pytest.approx(0.5)
    # 占位分支不产 Cmod 中间量
    assert r.pairwise_d == {} and r.c_s is None and r.c_c is None
    # 其余分量照算（镜像 missing_evidence_scores 用例：Ccons=1.0、
    # Cver=1.0）——cons_partial 钉「没走降级」（评审 Important 实锤：桩
    # 轮序越界会被原分补位吞掉、c_cons 照样 1.0）
    assert not r.cons_partial
    assert r.c_cons == pytest.approx(1.0)
    assert r.c_ver == pytest.approx(1.0)
    w = get_settings().closed_confidence_weight_values
    assert r.c_raw == pytest.approx(w[0] * 1.0 + w[1] * 1.0 + w[2] * 0.5)
    assert tag.confidence == pytest.approx(r.c_raw)


def test_apply_confidence_never_raises(session, tmp_path, monkeypatch):
    """内部整体异常（如 settings 解析炸）也绝不抛错、confidence 不动。"""
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import build_spec, load_assembly_context

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    spec = build_spec(context, content=content, task_id="conf_t4",
                      asset_id="asset_x", run_id="conf_t4:run1")
    tag = ProducedTag(
        origin="catalog", tag_id="tag_g_00", tag_name="类型标签0",
        candidate_type=None, candidate_description=None,
        relevance_score=0.9, confidence=0.42, evidence=[], dir_id="dir_genre",
    )

    def explode(*args, **kwargs):
        raise RuntimeError("settings 层炸了")

    monkeypatch.setattr(
        "tagplatform.services.generation.closed.confidence.get_settings",
        explode)
    results = apply_confidence([tag], spec, "整体炸", session, _ScriptedConfLLM())
    assert results == []
    assert tag.confidence == 0.42  # 原值保持


def test_apply_confidence_empty_tags(session, tmp_path):
    """空标签列表直接返回 []，零 LLM 调用。"""
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import build_spec, load_assembly_context

    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    spec = build_spec(context, content=content, task_id="conf_t5",
                      asset_id="asset_x", run_id="conf_t5:run1")
    llm = _ScriptedConfLLM()
    assert apply_confidence([], spec, "空", session, llm) == []
    assert llm.re_calls == 0 and llm.verify_calls == 0


def test_reconsistency_sevi_via_evidence_legs(session, tmp_path):
    """v5 口径重评：单标签 2 轮 × 启用腿集各一次 score_evidence 调用，
    Sevi = fuse_sevi 期望值；visual 腿启用时消息带多模态 parts（帧 parts
    跟在 text part 后——三次判定同条件的 v5 形态）。

    腿集判据与生成时同源（Review Focus 2）：scorer_evi_weights[2]>0 且
    档位含帧 → desc/dialogue/visual 三腿；材料按腿（desc 无台词行、
    dialogue 有）；帧来自 spec.asset_dir（visual_frame_parts 帧预算语义）。
    """
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import build_spec, load_assembly_context

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    # 帧目录：scene_001 一帧 → visual 腿消息带 1 张关键帧 parts
    frames_root = tmp_path / "movie_frames"
    (frames_root / "frames").mkdir(parents=True)
    (frames_root / "frames" / "scene_001_frame_1.png").write_bytes(
        b"\x89PNG-fake-frame")
    spec = build_spec(context, content=content, task_id="conf_t7",
                      asset_id="asset_x", run_id="conf_t7:run1",
                      asset_dir=frames_root)
    captured = []

    class CaptureLLM:
        model = "cap"
        def complete(self, messages, run_id, json_mode=True):
            captured.append(messages)
            return LLMResponse(content=json.dumps({"tags": [{
                "tag_id": "tag_g_00", "score": 4,
                "reason": "重评判定理由"}]}, ensure_ascii=False),
                usage={}, raw={}, ok=True)

    tag = ProducedTag(
        origin="catalog", tag_id="tag_g_00", tag_name="类型标签0",
        candidate_type=None, candidate_description=None,
        relevance_score=0.9, confidence=0.75, evidence=[], dir_id="dir_genre",
    )
    cfg = ClosedRunConfig(scorer_evi_weights=(0.4, 0.3, 0.3))
    scores = _reconsistency_sevi(spec, tag, CaptureLLM(), cfg)
    # 三腿全 4 分 → Sevi = (0.4+0.3+0.3)·(4−1)/4 = 0.75；两轮同分
    assert scores == pytest.approx([0.75, 0.75])
    assert len(captured) == 6  # 2 轮 × 3 腿
    for round_start in (0, 3):
        desc_msgs = captured[round_start]
        dialogue_msgs = captured[round_start + 1]
        visual_msgs = captured[round_start + 2]
        for msgs in (desc_msgs, dialogue_msgs, visual_msgs):
            assert [m["role"] for m in msgs] == ["system", "user"]
        # desc/dialogue 腿：user 纯文本（材料 + 「# 标签列表」候选块）
        assert isinstance(desc_msgs[1]["content"], str)
        assert isinstance(dialogue_msgs[1]["content"], str)
        for system, user in ((desc_msgs[0]["content"], desc_msgs[1]["content"]),
                             (dialogue_msgs[0]["content"],
                              dialogue_msgs[1]["content"])):
            assert "你是影视内容证据评审员" in system  # 角色定位段
            assert "评分标准（1-5）：" in system  # 证据腿评分标准段
            assert user.startswith("# 输入数据\n")
            assert "# 标签列表" in user
            assert "- tag_id：tag_g_00 标签名称：类型标签0" in user
        # 角色段按腿限定模态（mock 判别同口径）
        assert "仅根据全部场景的场景描述" in desc_msgs[0]["content"]
        assert "仅根据全部场景的台词" in dialogue_msgs[0]["content"]
        # 材料按腿裁剪：desc 材料无台词节、dialogue 材料有
        assert "台词：" not in desc_msgs[1]["content"]
        assert "台词：" in dialogue_msgs[1]["content"]
        # visual 腿：三段式 parts（材料 text、帧 parts、候选 text）
        assert isinstance(visual_msgs[1]["content"], list)
        parts = visual_msgs[1]["content"]
        assert parts[0]["type"] == "text"
        assert parts[0]["text"].startswith("# 输入数据\n")
        assert "仅根据关键帧" in visual_msgs[0]["content"]  # 视觉角色段
        assert "- tag_id：tag_g_00 标签名称：类型标签0" in parts[-1]["text"]
        assert parts[-1]["text"].startswith("\n\n# 标签列表\n")
        rest = parts[1:-1]
        assert rest[0]["type"] == "text"
        assert "〔关键帧〕scene_001" in rest[0]["text"]
        assert rest[1]["type"] == "image_url"
        assert rest[1]["image_url"]["url"].startswith("data:image/png;base64,")


# ---- run_config 注入（2026-12-12 closed-run-config）：权重/参数读 spec.closed_config ----


def _conf_tag(confidence: float = 0.75) -> ProducedTag:
    """配置注入用例的标准标签（(4,5,4) 强度 + 原分 confidence）。"""
    return ProducedTag(
        origin="catalog", tag_id="tag_g_00", tag_name="类型标签0",
        candidate_type=None, candidate_description=None,
        relevance_score=0.9, confidence=confidence,
        evidence=[], dir_id="dir_genre",
        evidence_scores={"content": 4, "scene": 5, "frame": 4},
    )


def test_confidence_uses_spec_config(session, tmp_path, monkeypatch):
    """spec.closed_config 快照优先（起跑定格语义）：非默认
    ClosedRunConfig（weights=(1,0,0)、b、j、scorer_evi_weights 各异）驱动
    全部置信度参数；settings 同拍钉非默认（若仍读 settings 会全线漂移
    可分辨——Ccons 腿权重读 cfg.scorer_evi_weights，误读数据类缺省
    均可分辨；settings.closed_evi_weights 已随 legacy 臂退役）。

    断言：Craw = 1.0·Ccons + 0·Cver + 0·Cmod；b/j/scorer_evi_weights 按配
    置现算镜像（Ccons 期望按 mock 模式 D 哈希分 + 配置权重现算——
    scorer_evi_weights=(0.6,0.3,0.1) 启用 visual 腿，三腿哈希分进融合）；
    报告头部公式行展示配置权重（1.00, 0.00, 0.00）。
    """
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import build_spec, load_assembly_context

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    spec = build_spec(context, content=content, task_id="conf_cfg1",
                      asset_id="asset_x", run_id="conf_cfg1:run1")
    spec.closed_config = ClosedRunConfig(
        confidence_weights=(1.0, 0.0, 0.0),
        confidence_variance_tolerance=0.5,
        confidence_fusion_j=0.8,
        scorer_evi_weights=(0.6, 0.3, 0.1),
    )
    # settings 同拍钉非默认（全偏数据类缺省）：误读 settings 即红
    monkeypatch.setattr(
        "tagplatform.services.generation.closed.confidence.get_settings",
        lambda: Settings(closed_confidence_weights="0.1,0.2,0.7",
                         closed_confidence_variance_tolerance=0.9,
                         closed_confidence_fusion_j=0.25))
    llm = _MockScorerVerifyLLM()
    tag = _conf_tag()
    report_dir = tmp_path / "cfg-out"
    results = apply_confidence([tag], spec, "配置臂", session, llm,
                               report_dir=report_dir)
    assert len(results) == 1
    r = results[0]
    # Ccons：三次 [0.75, sevi, sevi]，sevi = 哈希分 × 配置权重（三臂取值
    # 互异：配置 (0.6,0.3,0.1) vs 数据类缺省 (0.5,0.5,0.0) vs legacy
    # settings (0.25,0.25,0.5)——配置权重真进了融合）
    sevi = fuse_sevi(_mock_leg_scores("conf_cfg1:run1", "tag_g_00"),
                     {"desc": 0.6, "dialogue": 0.3, "visual": 0.1})
    assert sevi not in (
        fuse_sevi(_mock_leg_scores("conf_cfg1:run1", "tag_g_00"),
                  {"desc": 0.5, "dialogue": 0.5, "visual": 0.0}),
        fuse_sevi(_mock_leg_scores("conf_cfg1:run1", "tag_g_00"),
                  {"desc": 0.25, "dialogue": 0.25, "visual": 0.5}))
    assert r.sevi_scores == pytest.approx([0.75, sevi, sevi])
    mean = (0.75 + 2 * sevi) / 3
    var = ((0.75 - mean) ** 2 + 2 * (sevi - mean) ** 2) / 3
    assert r.variance == pytest.approx(var)
    assert r.c_cons == pytest.approx(math.exp(-var / 0.5))
    # Cver（与配置无关的本地权重菜单）：单模态 content(充分 T4 V4) → 0.75
    assert r.c_ver == pytest.approx(0.75)
    # Cmod：(4,5,4) → Cs=1−0.5/3、Cc=0.25，j=0.8 现算镜像
    assert r.c_mod == pytest.approx(0.8 * (1 - 0.5 / 3) + 0.2 * 0.75)
    # Craw = 1.0·Ccons + 0·Cver + 0·Cmod
    assert r.c_raw == pytest.approx(r.c_cons)
    assert tag.confidence == pytest.approx(r.c_cons)
    # 报告头部公式行展示配置权重与 b/j（非 settings 臂值）
    text = next(report_dir.glob("*.md")).read_text(encoding="utf-8")
    formula = next(line for line in text.splitlines()
                   if line.startswith("- 公式："))
    assert "Craw = 1.00·Ccons + 0.00·Cver + 0.00·Cmod" in formula
    assert "exp(−As/0.5)" in formula
    assert "0.80·Cs + 0.20·(1−Cc)" in formula


def test_confidence_none_config_matches_settings(session, tmp_path,
                                                  monkeypatch):
    """回归锚（生产链红线）：closed_config=None 回落 settings 现值——与显式
    from_settings(settings) 注入的输出一致（results 整行 + confidence 覆写）。

    settings 刻意取非默认（权重/b/j 偏数据类缺省）：分辨「回落源是
    settings」而非「误用 ClosedRunConfig 数据类缺省」。Ccons 腿权重
    scorer_evi_weights 无 settings 字段（from_settings 恒常量
    (0.5,0.5,0.0)）——两臂同值的腿权重轴 + settings 驱动的 w/b/j 轴。
    """
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import build_spec, load_assembly_context
    from tagplatform.services.generation.closed import producer as producer_module

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")
    settings = Settings(closed_confidence_weights="0.7,0.2,0.1",
                        closed_confidence_variance_tolerance=0.35,
                        closed_confidence_fusion_j=0.65)
    monkeypatch.setattr(
        "tagplatform.services.generation.closed.confidence.get_settings",
        lambda: settings)
    # producer._resolve_frame_parts 的 settings 回落同拍（帧目录缺 → 空
    # parts，两臂同值；钉同源避免读点噪声）
    monkeypatch.setattr(producer_module, "get_settings", lambda: settings)
    llm = _MockScorerVerifyLLM()

    def run(closed_config) -> tuple[list, float]:
        spec = build_spec(context, content=content, task_id="conf_cfg2",
                          asset_id="asset_x", run_id="conf_cfg2:run1")
        spec.closed_config = closed_config
        tag = _conf_tag()
        out_dir = tmp_path / f"arm-{closed_config is not None}"
        results = apply_confidence([tag], spec, "回落锚", session, llm,
                                   report_dir=out_dir)
        return results, tag.confidence

    results_none, conf_none = run(None)
    results_explicit, conf_explicit = run(from_settings(settings))
    # 整行一致（TagConfidence dataclass eq）+ confidence 覆写一致
    assert results_none and results_none == results_explicit
    assert conf_none == pytest.approx(conf_explicit)
    # 镜像现算：settings 现值真进了公式（非数据类缺省）——Ccons 的 Cver
    # /Cmod/Craw 轴按 settings，Sevi 轴按 scorer_evi_weights 常量 + 哈希分
    r = results_none[0]
    w = settings.closed_confidence_weight_values
    b = settings.closed_confidence_variance_tolerance
    j = settings.closed_confidence_fusion_j
    sevi = fuse_sevi(_mock_leg_scores("conf_cfg2:run1", "tag_g_00",
                                      legs=("desc", "dialogue")),
                     {"desc": 0.5, "dialogue": 0.5, "visual": 0.0})
    mean = (0.75 + 2 * sevi) / 3
    var = ((0.75 - mean) ** 2 + 2 * (sevi - mean) ** 2) / 3
    c_cons = math.exp(-var / b)
    c_mod = j * (1 - 0.5 / 3) + (1 - j) * 0.75
    assert r.c_cons == pytest.approx(c_cons)
    assert r.c_mod == pytest.approx(c_mod)
    assert r.c_raw == pytest.approx(
        w[0] * c_cons + w[1] * 0.75 + w[2] * c_mod)
    assert conf_none == pytest.approx(
        w[0] * c_cons + w[1] * 0.75 + w[2] * c_mod)


def test_confidence_parallel_matches_serial(session, tmp_path):
    """置信度全并行（2027-01）：同一输入 inner_concurrency=1（串行）与
    4（标签级线程池）输出全等——结果按提交序合并（报告渲染顺序不变），
    confidence 覆写一致。多标签（2 条）确保并行路径真实触发；桩走
    _MockScorerVerifyLLM（哈希分按键无序，线程安全计数）。"""
    from tagplatform.services.content.content_io import load_content
    from tagplatform.services.generation.assemble import build_spec, load_assembly_context

    _seed_catalog(session)
    content = load_content(json.dumps(_CONTENT_DATA, ensure_ascii=False))
    context = load_assembly_context("closed", "{}")

    def fresh_tags() -> list[ProducedTag]:
        tag_a = _conf_tag(0.75)
        tag_b = _conf_tag(0.6)
        tag_b.tag_id = "tag_g_01"
        tag_b.tag_name = "类型标签1"
        return [tag_a, tag_b]

    def run(inner_concurrency: int):
        spec = build_spec(context, content=content, task_id="conf_par",
                          asset_id="asset_x", run_id="conf_par:run1")
        spec.closed_config = ClosedRunConfig(
            inner_concurrency=inner_concurrency)
        llm = _MockScorerVerifyLLM()
        tags = fresh_tags()
        out_dir = tmp_path / f"par-{inner_concurrency}"
        results = apply_confidence(tags, spec, "并行等价", session, llm,
                                   report_dir=out_dir)
        return results, [t.confidence for t in tags], llm

    results_s, conf_s, llm_s = run(1)
    results_c, conf_c, llm_c = run(4)
    assert len(results_s) == len(results_c) == 2
    # 整行按序相等（提交序合并）+ confidence 覆写一致
    assert results_s == results_c
    assert conf_s == pytest.approx(conf_c)
    # 并行路径真实触发：串行臂/并行臂各自调用计数完整（2 标签 ×
    # 重评 2 轮 × 2 腿 = 8；核验每标签 1 次 = 2）
    assert llm_s.evi_calls == llm_c.evi_calls == 8
    assert llm_s.verify_calls == llm_c.verify_calls == 2


def test_config_for_spec_helpers_consistent(monkeypatch):
    """三处回落实现一致性锚（Task 2 评审遗留）：producer/confidence 的模块
    本地 `_config_for_spec` 与 run_config.config_for_spec（延迟 import 取
    tagplatform.settings.get_settings）在 closed_config None / 非 None 两形
    态下返回同值——三实现各自演化时的漂移哨兵。

    三锚同拍钉同一 settings（producer/confidence 的模块级 get_settings 名
    字 + tagplatform.settings.get_settings 供延迟 import）；settings 取非
    默认使回落相等有实义（缺省形态下与数据类缺省不可分辨）。
    """
    from types import SimpleNamespace

    from tagplatform.services.generation.closed import confidence as confidence_module
    from tagplatform.services.generation.closed import producer as producer_module
    from tagplatform.services.generation.closed.run_config import config_for_spec

    settings = Settings(closed_recall_mode="global",
                        closed_confidence_weights="0.6,0.3,0.1",
                        closed_confidence_variance_tolerance=0.4,
                        closed_confidence_fusion_j=0.7)
    monkeypatch.setattr(producer_module, "get_settings", lambda: settings)
    monkeypatch.setattr(confidence_module, "get_settings",
                        lambda: settings)
    monkeypatch.setattr("tagplatform.settings.get_settings",
                        lambda: settings)

    # None 形态：三实现回落同值（== from_settings(settings)）
    spec_none = SimpleNamespace(closed_config=None)
    fallback = from_settings(settings)
    assert producer_module._config_for_spec(spec_none) == fallback
    assert confidence_module._config_for_spec(spec_none) == fallback
    assert config_for_spec(spec_none) == fallback

    # 非 None 形态：三实现原样透传同一快照（起跑定格语义）
    cfg = ClosedRunConfig(frame_budget=0, gate_threshold=0.3)
    spec_cfg = SimpleNamespace(closed_config=cfg)
    assert producer_module._config_for_spec(spec_cfg) is cfg
    assert confidence_module._config_for_spec(spec_cfg) is cfg
    assert config_for_spec(spec_cfg) is cfg
