"""closed scorer v5 臂：材料渲染层（Phase 1+2，纯函数读 spec）。

v5 臂定位（docs/2026-12-14-closed-scorer-refactor-design.md §2/§5，2026-12-15
拍板 §0，Phase 1+2 先行拍板 5）：把 v4 单调用（applicability + 三模态
strengths 一次产出，锚定/光环效应）拆为**多腿独立评分**——relevance
（内容相关性，全局门控，拍板 4 台词随 input_modalities 档位）+ 证据充分
性腿（场景描述/场景台词/场景视觉，§2.4 模态分解：台词从 scene 模态拆出、
视觉腿默认权重 0 不调用拍板 3），各腿平契约输出 {{tags: [{tag_id, score,
reason}]}}（拍板 1 全量打分，解析归 parse_unified_output）。

本模块在拆分链路上先落**材料函数**（Task 3）：按 spec §3.4 的
scope×评分类型×模态裁剪表渲染各腿 prompt 的 input 槽——

- `relevance_material`：内容级相关性输入 = 完整 content 文本（assemble
  同源渲染），台词按 spec.input_modalities 档位滤除（plot 滤、
  plot_dialogue 留，与 assemble 消融档位同轨）；
- `desc_material`：场景描述腿材料——标题+摘要+人物行+逐场景行+氛围/
  地点缩进行（无台词/人物情绪/音乐/声音，仅描述模态材料）；
- `dialogue_material`：场景台词腿材料——标题+摘要+人物行+逐场景行+
  台词缩进行（tone 空则省括号）；
- `visual_frame_parts`：场景视觉腿的帧消息 parts——帧预算同 producer
  v11 语义（>0 时长降序前 N 中帧 / 0 空 / 负头中尾三帧），实现独立于
  producer._resolve_frame_parts（producer 的 v5 臂 Task 8 反向 import
  本模块，复用其私有函数会成环）；cfg 由调用方显式传入（scorer 侧不
  读 settings，评测快照/生产回落的选择归 producer）。

材料函数为纯函数：只读 GenerationSpec 与磁盘帧目录（visual），无 LLM
调用、无 DB 交互、无配置读取。prompt 组装（五段式模板 + 多目录候选块）
与调用/重试编排属 Task 6/7（score_relevance / score_evidence），本文件
不含。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import logging

from tagplatform.schemas import ContentJSON
from tagplatform.services.content.frames import read_scene_frames
from tagplatform.services.generation.assemble import (
    _modalities_or_full, _render_cast_line, _render_content_text)
from tagplatform.services.generation.base import GenerationSpec
from tagplatform.services.generation.closed.run_config import ClosedRunConfig
from tagplatform.services.generation.open.mtg.prompts import (
    encode_image, keyframe_parts)

logger = logging.getLogger(__name__)


def relevance_material(spec: GenerationSpec) -> str:
    """relevance 腿（内容级）input 材料：完整 content 文本，台词按档位。

    实现 = assemble._render_content_text（标题+摘要+人物行+逐场景行+
    明细行——与 legacy 腿同一渲染源，relevance 分数与旧 applicability
    口径可比的前提），include_dialogue 由 spec.input_modalities 决定
    （拍板 4："dialogue" 不在档位 → 滤台词行、关台词情绪回推；None =
    全量档含台词）。档位集合的合法性由 assemble.build_spec 归一校验，
    此处只消费。
    """
    include_dialogue = "dialogue" in _modalities_or_full(spec.input_modalities)
    return _render_content_text(spec.content,
                                include_dialogue=include_dialogue)


def _material_header(content: ContentJSON) -> list[str]:
    """证据腿材料公共头：《标题》+ 摘要 + 人物行。

    与 relevance_material 的头三行同形（_render_cast_line 单源渲染，
    含 8 行人物上限——同一次 run 里各腿材料的人物行口径不漂移）。
    """
    lines = [f"《{content.asset.title}》",
             f"摘要：{content.content.summary}"]
    cast = _render_cast_line(content)
    if cast:
        lines.append(cast)
    return lines


def _scene_row(scene) -> str:
    """场景行 `- {scene_id} [start-end] description`（assemble 同款）。

    场景行格式是 MockLLM 证据解析的契约（缩进行的解析互斥性同理），
    证据腿材料不得另起炉灶。
    """
    return (f"- {scene.scene_id}"
            f" [{scene.time_range.start_ms}-{scene.time_range.end_ms}]"
            f" {scene.description}")


def desc_material(spec: GenerationSpec) -> str:
    """场景描述腿材料：标题+摘要+人物行 + 逐场景行 + 氛围/地点缩进行。

    仅描述模态材料（spec §2.4/§3.4）：无台词行、无人物情绪（含台词
    情绪回推——那是 relevance 材料的语义）、无音乐/声音——台词拆给
    dialogue_material，音频属氛围补充证据不进本腿。
    """
    lines = _material_header(spec.content)
    for scene in spec.content.content.scenes:
        lines.append(_scene_row(scene))
        if scene.emotions:
            lines.append("  氛围：" + "、".join(scene.emotions))
        if scene.location:
            lines.append(f"  地点：{scene.location}")
    return "\n".join(lines)


def dialogue_material(spec: GenerationSpec) -> str:
    """场景台词腿材料：标题+摘要+人物行 + 逐场景行 + 台词缩进行。

    台词行 `{speaker}（{tone}）：{text}`（tone 空则省括号，assemble
    同款格式），逐场景排布保留场景行作归属锚（reason 引用 scene_id 的
    前提）；场景行/氛围/音乐均不混入（台词模态的独立性，spec §1 评分
    互相影响的拆解）。
    """
    lines = _material_header(spec.content)
    for scene in spec.content.content.scenes:
        lines.append(_scene_row(scene))
        for dialogue in scene.dialogues:
            tone = ""
            if dialogue.emotion and dialogue.emotion.text_emotion:
                tone = f"（{dialogue.emotion.text_emotion}）"
            lines.append(f"  台词：{dialogue.speaker}{tone}：{dialogue.text}")
    return "\n".join(lines)


def _pick_head_mid_tail(frames: tuple) -> list:
    """场景帧序列 → 头/中/尾三帧（不足三张时去重收缩，保持顺序）。

    producer._pick_head_mid_tail 的私有副本（v11 语义逐字一致）——
    producer 的 v5 臂（Task 8）import 本模块，反向复用其私有函数会成环。
    """
    if not frames:
        return []
    picked = [frames[0], frames[len(frames) // 2], frames[-1]]
    seen: list = []
    for frame in picked:
        if frame not in seen:
            seen.append(frame)
    return seen


def visual_frame_parts(spec: GenerationSpec,
                       cfg: ClosedRunConfig) -> list[dict]:
    """场景视觉腿的帧消息 parts（帧预算语义同 producer v11）。

    - 消融无帧档门控在前（拍板 3）：spec.input_modalities 非 None 且
      不含 "frame" → 直接空列表，不读磁盘不编码——帧模态整体缺席是
      该档位的定义（与「帧定位失败」退化路径同形）；
    - cfg.frame_budget > 0：有帧场景按 end−start 时长降序（稳定排序，
      平局按场景序）取前 N，每场景 1 张中帧——单请求帧数 ≤N；
    - == 0：纯文本（空 parts）；< 0：旧 v8 头/中/尾三帧全量（A/B
      对照臂）；
    - 帧定位失败（asset_dir 为 None / 目录不存在 / 资产无帧）不是错误：
      返回空列表，消息组装退化为纯文本；每帧编码失败 warning + 跳过。

    每帧 parts 复用 mtg 的 keyframe_parts 格式（〔关键帧〕场景 ID 第
    N/M 张 + base64 image_url）。帧预算读 cfg（调用方传 resolved 快照
    ——Task 7 消费，本函数不回落 settings）。
    """
    modalities = spec.input_modalities
    if modalities is not None and "frame" not in modalities:
        return []
    budget = cfg.frame_budget
    if budget == 0:
        return []
    by_scene = read_scene_frames(spec.asset_dir)
    framed = [(scene, frames) for scene in spec.content.content.scenes
              if (frames := by_scene.get(scene.scene_id))]
    if budget > 0:
        framed.sort(key=lambda pair: -(pair[0].time_range.end_ms
                                       - pair[0].time_range.start_ms))
        framed = framed[:budget]
    parts: list[dict] = []
    found_scenes = 0
    for scene, frames in framed:
        found_scenes += 1
        picked = (_pick_head_mid_tail(frames) if budget < 0
                  else [frames[len(frames) // 2]])  # 中帧
        for order, frame in enumerate(picked, start=1):
            try:
                encoded = encode_image(frame)
            except (OSError, ValueError) as exc:
                logger.warning("场景 %s 帧 %s 编码失败，跳过：%s",
                               scene.scene_id, frame.name, exc)
                continue
            parts.extend(keyframe_parts(
                scene.scene_id, order, len(picked), encoded))
    if parts:
        logger.info(
            "scorer 视觉腿帧装配：%d 个场景命中关键帧，共 %d 张"
            "（帧预算 %d，%s）", found_scenes, len(parts) // 2, budget,
            "头/中/尾" if budget < 0 else "每场景中帧")
    return parts
