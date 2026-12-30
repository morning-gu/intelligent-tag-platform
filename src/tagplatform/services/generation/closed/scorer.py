"""closed scorer v5 臂：材料渲染层（Phase 1+2，纯函数读 spec）。

v5 臂定位（2026-12-15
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
  台词缩进行（tone 空则省括号；每场景台词行上限
  `_MAX_DIALOGUE_LINES`，与 plot_dialogue 消融臂材料口径一致）；
- `visual_frame_parts`：场景视觉腿的帧消息 parts——帧预算同 producer
  v11 语义（>0 时长降序前 N 中帧 / 0 空 / 负头中尾三帧），实现独立于
  producer._resolve_frame_parts（producer 的 v5 臂 Task 8 反向 import
  本模块，复用其私有函数会成环）；cfg 由调用方显式传入（scorer 侧不
  读 settings，评测快照/生产回落的选择归 producer）。

材料函数为纯函数：只读 GenerationSpec 与磁盘帧目录（visual），无 LLM
调用、无 DB 交互、无配置读取。prompt 组装（五段式模板 + 多目录候选块）
与调用/重试编排：relevance 腿（Task 6，`score_relevance`——全候选按
cfg.relevance_batch 切批、解析重试 3 轮 + 定向违规注记（2026-12-17
加固）、trace 上报）与证据腿（Task 7，
`score_evidence`——过门判定按腿独立打分）落在本文件；`extract_evidence`
（reason 正则提证，拍板 §0-7）与 `fuse_sevi`（启用腿归一融合，拍板 3）
是 Task 8 选择阶段消费的纯后处理。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import contextvars
import logging
from concurrent.futures import ThreadPoolExecutor

from tagplatform.capabilities.prompts.templates import (
    SCORER_FORMAT_SCENE_NO_REF,
    SCORER_FORMAT_SCENE_REF,
    SCORER_GOAL_EVIDENCE_CHARACTER,
    SCORER_GOAL_EVIDENCE_CONTENT,
    SCORER_GOAL_EVIDENCE_SCENE,
    SCORER_GOAL_RELEVANCE_CONTENT,
    SCORER_GOAL_RELEVANCE_CHARACTER,
    SCORER_GOAL_RELEVANCE_SCENE,
    SCORER_RETRY_HINT,
    SCORER_STAND_EVIDENCE,
    SCORER_STAND_GENRE_REFINE,
    SCORER_STAND_RELEVANCE,
    SCORER_TEMPLATE_TEXT,
)
from tagplatform.schemas import ContentJSON
from tagplatform.services.content.frames import read_scene_frames
from tagplatform.services.generation.assemble import (
    _MAX_DIALOGUE_LINES, _modalities_or_full, _render_cast_line,
    _render_content_text, _render_scene_details)
from tagplatform.services.generation.base import Evidence, GenerationSpec
from tagplatform.services.generation.closed.parse import (
    LLMParseError, _SCENE_REF_RE, parse_unified_output)
from tagplatform.services.content.frames import encode_image, keyframe_parts
from tagplatform.services.generation.closed.run_config import (
    SCORER_REL_PROMPT_GENRE, ClosedRunConfig)
from tagplatform.services.generation.closed.tag_block import (
    render_multi_dir_candidate_block)
from tagplatform.services.generation.trace import ProduceTrace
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
    互相影响的拆解）。每场景台词行上限 `_MAX_DIALOGUE_LINES`（=3，
    镜像 assemble._render_scene_details 的同款切片——与 plot_dialogue
    消融臂的材料口径对齐 + token 纪律，长对白戏不刷爆证据腿 prompt）。
    """
    lines = _material_header(spec.content)
    for scene in spec.content.content.scenes:
        lines.append(_scene_row(scene))
        for dialogue in scene.dialogues[:_MAX_DIALOGUE_LINES]:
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


# ---- Task 6: relevance 腿（内容级相关性，拍板 §0-3 单次调用跨目录） ----

def _batch_splits(items: list, batch: int) -> list[list]:
    """按 batch 连续切片：候选序保持、尾批不足照常、不产空批。

    batch 钳 ≥1（与 producer 对 closed_batch_size 的 max(1, …) 同款——
    relevance_batch 经评测 partial 直传，无 settings 校验兜底，钳制收口
    在切批点）；items 为空 → []（空候选不建批、不调 LLM）。
    """
    size = max(1, batch)
    return [items[start:start + size]
            for start in range(0, len(items), size)]


def _group_batch_dirs(spec: GenerationSpec,
                      batch: list) -> list[tuple[str, str, list]]:
    """本批候选按 dir_id 聚合成 render_multi_dir_candidate_block 的 dirs。

    目录名/描述查 spec.library（候选来源库，Task 8 的 v5 臂传召回候选、
    库恒在）；库缺席或目录缺失回退「未分类」+ 空描述——producer 渲染
    单目录块的同款回退。dict 插入序 = 本批候选序（聚合保持相对序）。
    """
    library = spec.library
    grouped: dict[str, list] = {}
    for candidate in batch:
        grouped.setdefault(candidate.dir_id, []).append(candidate)
    dirs: list[tuple[str, str, list]] = []
    for dir_id, members in grouped.items():
        directory = (library.directory(dir_id)
                     if library is not None else None)
        dirs.append((
            directory.dir_name if directory else "未分类",
            directory.description if directory else "",
            [(c.tag_id, c.tag_name, c.description, c.aliases)
             for c in members],
        ))
    return dirs


def _targeted_retry_note(violation: str, batch_ids: list[str]) -> str:
    """定向违规注记（2026-12-17 重试加固）：拼在 SCORER_RETRY_HINT 之后的
    本批专属段——携带上次解析违规原文与本批候选 id 序（「第 k 个元素 ↔
    第 k 个候选」映射）。近形 id（676/666 实锤：Changeling 两轮全败、
    多轮重试波连败烧片）混淆时模型按序定点纠错，而非拿通用契约重掷
    骰子。要求输出序与候选序一致对解析是收紧而非破坏——parse 保持集合
    语义，scorer 汇总本就按候选序重排（重排无缺漏）。
    """
    listed = "、".join(f"{i}.{tid}" for i, tid in enumerate(batch_ids, 1))
    return (
        "\n\n上一次输出的违规点：" + violation + "。修正要求：元素顺序与"
        "候选清单一致——第 k 个元素的 tag_id 必须等于清单第 k 个 tag_id"
        "（" + listed + "），恰好覆盖全部候选，不得重复或遗漏。")


def score_relevance(llm, spec: GenerationSpec, candidates: list,
                    cfg: ClosedRunConfig,
                    trace: ProduceTrace | None) -> list[dict]:
    """relevance 腿（内容级相关性）：全候选分批打分，返回平契约判定。

    流程（
    2026-12-15 拍板 §0-3）：候选按 cfg.relevance_batch 连续切批（尾批
    不足照常；空候选不调用 LLM，直接返回 []）；每批 prompt =
    SCORER_TEMPLATE_TEXT 五槽注入——goal/stand 直取模板常量（自身无
    花括号）、tags 槽走 render_multi_dir_candidate_block（本批按 dir_id
    聚合，目录名查 spec.library）、input 槽 relevance_material(spec)
    （台词随 input_modalities 档位，拍板 4）、format 槽 **必须**
    SCORER_FORMAT_SCENE_REF.format() 空参反转义（T2 实测：str.format 的
    替换值不再重扫，直接代入会把 {{}} 双写花括号漏进最终 prompt）。
    消息纯文本 [{"role": "user", "content": text}]——relevance 腿无帧
    （拍板 2/3 语义）。

    调用+解析 3 次尝试（2026-12-17 加固，原 v7 双次）：解析失败记
    warning 后以 prompt + SCORER_RETRY_HINT + 定向违规注记
    （`_targeted_retry_note`——上次违规原文 + 本批候选 id 序）重调本批
    （hint 以 \\n\\n 起头），三轮仍失败抛 LLMParseError（带批语境与
    末次原始输出前 400 字）；传输失败（resp.ok False）不在本层重试
    （client 层已有退避），RuntimeError 带腿语境透出。解析走
    parse_unified_output(best-effort 提取（2026-12-15 拍板方案 3：缺
    引用不拒）。

    批级并行（2027-01 拍板）：多批且 cfg.inner_concurrency > 1 时各批进
    线程池并行——调用+解析+用量上报（note_usage/note_timing）在 worker
    （trace 纯累加自带锁，无序落地无害）；note_batch/resolve 留主线程
    按切批序合并，快照批序与串行同款。单批恒走串行（顺序桩的 requests
    序断言保持确定）。

    trace 非空时：每批解析成功后 note_batch(dir_id="relevance", batch=
    批序, n=len(batch), parse_retried, raw=resp.content)（批序 = 切批序
    0..S-1；raw 只存最终成功那份）；每候选 resolve(tag_id, "scored",
    applicability=score) 预填中间态——终局 outcome（kept/m_cap/gate）
    由 Task 8 选择阶段覆盖回填（resolve 末次为准）。

    返回全批汇总 [{tag_id, score, reason}]——**候选序**（批内按本批
    候选序重排，与模型输出序无关；完整性校验保证批内 tag_id 恰好覆盖，
    重排无缺漏）。
    """
    if not candidates:
        return []
    material = relevance_material(spec)
    # stand 槽：基准评分标准；relevance_prompt="genre" 时拼接题材类型
    # 目录附加判定细则（弱模型提升实验 2026-12-29——题材不互斥、明确
    # 成立即 4，治「次要题材被 3 分拦截」型 gate 误杀）。
    stand = SCORER_STAND_RELEVANCE
    if cfg.relevance_prompt == SCORER_REL_PROMPT_GENRE:
        stand = stand + "\n\n" + SCORER_STAND_GENRE_REFINE
    batches = _batch_splits(candidates, cfg.relevance_batch)

    def _batch_worker(batch_no: int, batch: list):
        # 单批调用与解析重试（2026-12-17 加固，3 轮，原批循环体抽出）。
        # 批级并行（2027-01 拍板）下本函数在 worker 线程执行：调用+解析+
        # 用量上报（note_usage/note_timing 纯累加自带锁）在内完成；
        # note_batch/resolve 留主线程按切批序合并（快照批序与串行同款）。
        prompt = SCORER_TEMPLATE_TEXT.format(
            goal=SCORER_GOAL_RELEVANCE_CONTENT,
            stand=stand,
            tags=render_multi_dir_candidate_block(
                _group_batch_dirs(spec, batch)),
            input=material,
            format=SCORER_FORMAT_SCENE_REF.format())
        parsed: list[dict] | None = None
        parse_error: Exception | None = None
        last_raw = ""
        batch_ids = [c.tag_id for c in batch]
        for attempt in range(3):
            text = (prompt if attempt == 0 else prompt + SCORER_RETRY_HINT
                    + _targeted_retry_note(str(parse_error), batch_ids))
            request = [{"role": "user", "content": text}]
            resp = llm.complete(request, spec.run_id)
            if trace is not None:
                # 重试是真调用各计一次（usage 缺失按零 tokens 计 calls）
                trace.note_usage("relevance", resp.usage)
                trace.note_timing("relevance",
                                  getattr(resp, "latency_ms", None))
            if not resp.ok:
                raise RuntimeError(
                    f"LLM 调用失败（relevance 腿第 {batch_no} 批）: "
                    f"{resp.raw.get('error')}")
            try:
                parsed = parse_unified_output(
                    resp.content, [c.tag_id for c in batch])
                break
            except LLMParseError as exc:
                parse_error = exc
                last_raw = resp.content or ""
                logger.warning(
                    "relevance 腿第 %d 批第 %d 次输出解析失败：%s；原始输出"
                    "前 400 字：%r", batch_no, attempt + 1, exc,
                    last_raw[:400])
        if parsed is None:
            raise LLMParseError(
                f"relevance 腿第 {batch_no} 批重试后仍解析失败: "
                f"{parse_error}；最后一次原始输出前 400 字："
                f"{last_raw[:400]!r}")
        return parsed, attempt, resp.content

    if len(batches) > 1 and cfg.inner_concurrency > 1:
        # 批级并行：与 confidence._compute_confidence 同款池模板（取消
        # 未启动 job 后重抛首异常；ContextVar 经 copy_context() 逐 job
        # 传播）；结果按提交序收集，批序与串行同款。
        with ThreadPoolExecutor(max_workers=cfg.inner_concurrency) as pool:
            futures = [
                pool.submit(contextvars.copy_context().run,
                            _batch_worker, batch_no, batch)
                for batch_no, batch in enumerate(batches)]
            try:
                results = [future.result() for future in futures]
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
    else:
        # 单批或未开并发 → 串行推导（顺序桩的 requests 序断言确定性）
        results = [_batch_worker(batch_no, batch)
                   for batch_no, batch in enumerate(batches)]

    verdicts: list[dict] = []
    for batch_no, ((parsed, attempt, raw), batch) in enumerate(
            zip(results, batches)):
        if trace is not None:
            # attempt = 成功那次的下标（紧随解析成功 break）——parse_retried
            # = 非首轮（首败重调过）；raw 只存最终成功那份（首败原文仅存于
            # warning 日志）
            trace.note_batch(dir_id="relevance", batch=batch_no,
                             n=len(batch), parse_retried=attempt > 0,
                             raw=raw)
        by_id = {item["tag_id"]: item for item in parsed}
        for candidate in batch:
            item = by_id[candidate.tag_id]
            verdicts.append({"tag_id": item["tag_id"],
                             "score": item["score"],
                             "reason": item["reason"]})
            if trace is not None:
                trace.resolve(candidate.tag_id, "scored",
                              applicability=item["score"])
    logger.info("scorer relevance 腿完成：%d 个候选分 %d 批"
                "（relevance_batch=%d）", len(candidates), len(batches),
                cfg.relevance_batch)
    return verdicts


# ---- Task 7: 证据腿（场景描述/台词/视觉）+ Evidence 提取 + Sevi 融合 ----

# 腿名 → goal 槽 modality_name 词表（SCORER_GOAL_EVIDENCE_CONTENT 的
# 合法占位符注入；也是 MockLLM 证据腿判别的词表——mock.py
# _SCORER_MODALITY_LEGS 同源逐字对齐，改一处须同步另一处）。
_EVIDENCE_LEGS: dict[str, str] = {"desc": "场景描述", "dialogue": "场景台词",
                                  "visual": "场景视觉"}


def _verdict_tag_dirs(spec: GenerationSpec,
                      batch: list[dict]) -> list[tuple[str, str, list]]:
    """本批过门判定按目录聚合为 render_multi_dir_candidate_block 的 dirs。

    过门判定 dict 只携带 tag_id（relevance 腿的平契约 verdict，score/
    reason 本腿不消费）——tag_name/描述/别名与目录头全部查 spec.library
    （`tag(tag_id)` → TagDef → `directory(dir_id)`，与 _group_batch_dirs
    同一库机制；召回候选本就由 TagDef 逐字段构造，库是两条腿共同的
    事实源，Task 8 调用点因此零额外拼装）。回退：库缺席或标签不在库
    → 目录「未分类」+ 空描述、标签名回退 tag_id（候选行不塌——
    tag_id 行格式是模型/MockLLM 的解析契约）；已知标签但目录不在库
    → 同款「未分类」回退（_group_batch_dirs 对未知 dir_id 的行为）。
    dict 插入序 = 本批判定序（聚合保持相对序）。
    """
    library = spec.library
    grouped: dict[str | None, list] = {}
    for verdict in batch:
        tag_id = verdict["tag_id"]
        tagdef = library.tag(tag_id) if library is not None else None
        grouped.setdefault(tagdef.dir_id if tagdef else None,
                           []).append((tag_id, tagdef))
    dirs: list[tuple[str, str, list]] = []
    for dir_id, members in grouped.items():
        directory = (library.directory(dir_id)
                     if library is not None and dir_id is not None else None)
        dirs.append((
            directory.dir_name if directory else "未分类",
            directory.description if directory else "",
            [(tag_id, tagdef.tag_name if tagdef else tag_id,
              tagdef.description if tagdef else "",
              tagdef.aliases if tagdef else ())
             for tag_id, tagdef in members],
        ))
    return dirs


def _evidence_batch_worker(llm, spec: GenerationSpec, leg: str, text: str,
                           frame_parts: list, goal: str, batch_no: int,
                           batch: list[dict],
                           trace: ProduceTrace | None):
    """证据腿单批核心：调用+3 轮解析重试+用量上报，返回成功三元组。

    score_evidence（单腿编排）与 score_evidence_legs（多腿扁平化编排）
    共用本核心——单批逻辑只此一份，两编排层只差调度形状。返回
    (parsed, attempt, resp.content)：attempt = 成功那次下标、content =
    最终成功原始输出（note_batch 的 raw 槽），编排层主线程合并。

    单批调用与解析重试（2026-12-17 加固，3 轮，score_relevance 同款）：
    attempt ≥2 的 prompt = 原 prompt + SCORER_RETRY_HINT + 定向违规注记
    （多模态时提示与全文同在一个 text part，帧 parts 跟后）；传输失败
    带腿语境直接抛错（client 层已退避，此处不重试）。批级/腿间并行
    （2027-01 拍板）下本函数在 worker 线程执行：note_usage/note_timing
    纯累加自带锁，无序落地无害；note_batch 留编排层按切批序合并。
    """
    prompt = SCORER_TEMPLATE_TEXT.format(
        goal=goal,
        stand=SCORER_STAND_EVIDENCE,
        tags=render_multi_dir_candidate_block(
            _verdict_tag_dirs(spec, batch)),
        input=text,
        format=SCORER_FORMAT_SCENE_REF.format())
    parsed: list[dict] | None = None
    parse_error: Exception | None = None
    last_raw = ""
    batch_ids = [item["tag_id"] for item in batch]
    for attempt in range(3):
        full_text = (prompt if attempt == 0 else
                     prompt + SCORER_RETRY_HINT
                     + _targeted_retry_note(str(parse_error), batch_ids))
        request = ([{"role": "user", "content": full_text}]
                   if not frame_parts else
                   [{"role": "user", "content": [
                       {"type": "text", "text": full_text},
                       *frame_parts,
                   ]}])
        resp = llm.complete(request, spec.run_id)
        if trace is not None:
            # 重试是真调用各计一次（usage 缺失按零 tokens 计 calls）
            trace.note_usage("evidence", resp.usage)
            trace.note_timing("evidence",
                              getattr(resp, "latency_ms", None))
        if not resp.ok:
            raise RuntimeError(
                f"LLM 调用失败（证据 {leg} 腿第 {batch_no} 批）: "
                f"{resp.raw.get('error')}")
        try:
            parsed = parse_unified_output(
                resp.content, [item["tag_id"] for item in batch])
            break
        except LLMParseError as exc:
            parse_error = exc
            last_raw = resp.content or ""
            logger.warning(
                "证据 %s 腿第 %d 批第 %d 次输出解析失败：%s；原始输出"
                "前 400 字：%r", leg, batch_no, attempt + 1, exc,
                last_raw[:400])
    if parsed is None:
        raise LLMParseError(
            f"证据 {leg} 腿第 {batch_no} 批重试后仍解析失败: "
            f"{parse_error}；最后一次原始输出前 400 字："
            f"{last_raw[:400]!r}")
    return parsed, attempt, resp.content


def score_evidence(llm, spec: GenerationSpec, tags: list[dict], leg: str,
                    cfg: ClosedRunConfig,
                    trace: ProduceTrace | None) -> list[dict]:
    """证据腿（证据充分性）：过门判定的 tag_id 集按腿独立打分。

    流程（
    2026-12-15 拍板 §0-2/§0-3）：`tags` 为 relevance 过门判定
    `[{tag_id, score(未用), reason(未用)}, ...]`——本腿只评其 tag_id 集；
    按 cfg.relevance_batch 连续切批（与 relevance 腿同参数同口径）；每批
    prompt = SCORER_TEMPLATE_TEXT 五槽——goal =
    `SCORER_GOAL_EVIDENCE_CONTENT.format(modality_name=腿名)`（该 format
    调用同时完成占位符注入）、stand = SCORER_STAND_EVIDENCE、tags 槽
    `render_multi_dir_candidate_block`（目录/标签信息查 spec.library，
    见 _verdict_tag_dirs）、input 槽按腿取材料（desc/dialogue 腿纯文本；
    visual 腿 text part = desc_material——场景行给模型 scene_id 供 reason
    引用（best-effort：拍板方案 3 后解析端不再硬拒）也给 mock 出分锚点，
    T5 handoff 落点）、format 槽 `SCORER_FORMAT_SCENE_REF.format()` 空参反转义
    （T2 承重约定）。

    消息形状：desc/dialogue 腿 `[{"role": "user", "content": text}]`；
    visual 腿有帧时多模态 parts（text part 在前、`visual_frame_parts`
    帧跟后，重试提示拼在同一 text part——镜像 producer v8 形状），无帧
    退化纯文本。调用+解析 3 次尝试（2026-12-17 加固）、传输失败
    RuntimeError 带腿语境、三败 LLMParseError——均同 score_relevance。

    trace 非空时仅 `note_batch(dir_id=f"evi_{leg}", ...)`：证据腿**不**
    resolve（"scored" 中间态是 relevance 腿专属；evidence 分数走
    llm_raw/produced evidence_scores，不经 trace 候选行——resolve 末次
    为准语义下越权回填会覆盖 relevance 的 applicability 预填）。

    返回全批汇总 [{tag_id, score, reason}]——**判定序**（批内按本批
    输入序重排，与模型输出序无关；完整性校验保证批内 tag_id 恰好覆盖）。

    批级并行（2027-01 拍板）：多批且 cfg.inner_concurrency > 1 时各批进
    线程池并行——单批核心（调用+解析+用量上报）在 worker 线程（trace
    纯累加自带锁，无序落地无害）；note_batch 留主线程按切批序合并，
    快照批序与串行同款。单批或未开并发恒走串行（顺序桩的 requests 序
    断言保持确定）。
    """
    if leg not in _EVIDENCE_LEGS:
        raise ValueError(
            f"未知证据腿名: {leg!r}（合法腿: {sorted(_EVIDENCE_LEGS)}——"
            "腿名是 wiring 常量，笔误在此响亮暴露而非静默落错材料）")
    if not tags:
        return []
    # 腿级材料与帧一次定格（批间不变——帧选片只看内容时长，与标签批无关）
    text = (dialogue_material(spec) if leg == "dialogue"
            else desc_material(spec))  # desc/visual 共用描述材料
    frame_parts = visual_frame_parts(spec, cfg) if leg == "visual" else []
    goal = SCORER_GOAL_EVIDENCE_CONTENT.format(
        modality_name=_EVIDENCE_LEGS[leg])
    batches = _batch_splits(tags, cfg.relevance_batch)

    def _batch_worker(batch_no: int, batch: list):
        # 单批核心委托模块级 _evidence_batch_worker（与多腿扁平化编排
        # 共用同一实现）；本层只管调度形状（单腿的批级并行/串行）。
        return _evidence_batch_worker(llm, spec, leg, text, frame_parts,
                                      goal, batch_no, batch, trace)

    if len(batches) > 1 and cfg.inner_concurrency > 1:
        # 批级并行：与 score_relevance 同款池模板（取消未启动 job 后重抛
        # 首异常）；结果按提交序收集，批序与串行同款。
        with ThreadPoolExecutor(max_workers=cfg.inner_concurrency) as pool:
            futures = [
                pool.submit(contextvars.copy_context().run,
                            _batch_worker, batch_no, batch)
                for batch_no, batch in enumerate(batches)]
            try:
                results = [future.result() for future in futures]
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
    else:
        # 单批或未开并发 → 串行推导（顺序桩的 requests 序断言确定性）
        results = [_batch_worker(batch_no, batch)
                   for batch_no, batch in enumerate(batches)]

    verdicts: list[dict] = []
    for batch_no, ((parsed, attempt, raw), batch) in enumerate(
            zip(results, batches)):
        if trace is not None:
            # 证据腿只记批次（raw=最终成功那份）；不 resolve——见 docstring
            trace.note_batch(dir_id=f"evi_{leg}", batch=batch_no,
                             n=len(batch), parse_retried=attempt > 0,
                             raw=raw)
        by_id = {item["tag_id"]: item for item in parsed}
        for verdict in batch:
            item = by_id[verdict["tag_id"]]
            verdicts.append({"tag_id": item["tag_id"],
                             "score": item["score"],
                             "reason": item["reason"]})
    logger.info("scorer 证据 %s 腿完成：%d 个过门标签分 %d 批"
                "（relevance_batch=%d）", leg, len(tags), len(batches),
                cfg.relevance_batch)
    return verdicts


def score_evidence_legs(llm, spec: GenerationSpec, tags: list[dict],
                        legs: list[str], cfg: ClosedRunConfig,
                        trace: ProduceTrace | None) -> dict[str, list[dict]]:
    """多腿证据编排：腿间+批级扁平化并行，返回 {leg: verdicts}。

    调用点（producer.py / rank_strategies.py）旧形态是每腿串行调
    score_evidence——腿间全串行。本编排（2027-01 拍板）把 (腿 × 批)
    作业扁平化进**同一个** inner_concurrency 大小的池：腿间+批级都
    并行且总在飞数 ≤ 用户并发上限（否决嵌套池——外层腿池套内层批池
    会双层超并发）。单批核心复用 _evidence_batch_worker，单份实现。

    腿级材料/帧/goal 循环前定格（与 score_evidence 同款）；每腿批序
    在结果汇总时保持（批内重排与串行同款）。主线程按腿×批序合并
    note_batch——快照的 evi_{leg} 批行序与单腿串行同款。

    tags 空 → 每腿零调用不建池（dict 全空腿）。腿名非法 → ValueError
    （score_evidence 同款响亮暴露）。返回腿序按 legs 入参序（缺失腿
    缺省 []）。
    """
    for leg in legs:
        if leg not in _EVIDENCE_LEGS:
            raise ValueError(
                f"未知证据腿名: {leg!r}（合法腿: {sorted(_EVIDENCE_LEGS)}"
                "——腿名是 wiring 常量，笔误在此响亮暴露而非静默落错材料）")
    by_leg: dict[str, list[dict]] = {leg: [] for leg in legs}
    if not tags:
        return by_leg
    # 每腿 (text, frame_parts, goal) 与批切分一次定格；作业 = 腿 × 批
    leg_plans: list[tuple[str, str, list, str, list]] = []
    n_batches = 0
    for leg in legs:
        text = (dialogue_material(spec) if leg == "dialogue"
                else desc_material(spec))  # desc/visual 共用描述材料
        frame_parts = (visual_frame_parts(spec, cfg)
                       if leg == "visual" else [])
        goal = SCORER_GOAL_EVIDENCE_CONTENT.format(
            modality_name=_EVIDENCE_LEGS[leg])
        batches = _batch_splits(tags, cfg.relevance_batch)
        n_batches = len(batches)
        for batch_no, batch in enumerate(batches):
            leg_plans.append((leg, text, frame_parts, goal,
                              (batch_no, batch)))
    if len(leg_plans) > 1 and cfg.inner_concurrency > 1:
        with ThreadPoolExecutor(max_workers=cfg.inner_concurrency) as pool:
            futures = [
                pool.submit(
                    contextvars.copy_context().run,
                    _evidence_batch_worker, llm, spec, leg, text,
                    frame_parts, goal, batch_no, batch, trace)
                for leg, text, frame_parts, goal,
                (batch_no, batch) in leg_plans]
            try:
                results = [future.result() for future in futures]
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
    else:
        results = [
            _evidence_batch_worker(llm, spec, leg, text, frame_parts,
                                   goal, batch_no, batch, trace)
            for leg, text, frame_parts, goal,
            (batch_no, batch) in leg_plans]
    for (leg, _text, _frame_parts, _goal, (batch_no, batch)), (
            parsed, attempt, raw) in zip(leg_plans, results):
        if trace is not None:
            trace.note_batch(dir_id=f"evi_{leg}", batch=batch_no,
                             n=len(batch), parse_retried=attempt > 0,
                             raw=raw)
        by_id = {item["tag_id"]: item for item in parsed}
        for verdict in batch:
            item = by_id[verdict["tag_id"]]
            by_leg[leg].append({"tag_id": item["tag_id"],
                                "score": item["score"],
                                "reason": item["reason"]})
    total = sum(len(v) for v in by_leg.values())
    logger.info("scorer 证据多腿编排完成：%d 个过门标签 × %d 腿 %d 批/腿"
                "（relevance_batch=%d, inner_concurrency=%d）", total,
                len(legs), n_batches, cfg.relevance_batch,
                cfg.inner_concurrency)
    return by_leg


def extract_evidence(reason: str,
                     scenes_by_id: dict[str, object]) -> list[Evidence]:
    """reason → Evidence 列表（拍板 §0-7：证据从 reason 正则提取）。

    `_SCENE_REF_RE.findall(reason)`（与解析端同源正则；拍板方案 3 后
    best-effort——无引用的 reason 提取端产出空列表，不再有校验端兜底）
    去重保序（首次出现序）；已知 scene_id → `Evidence(scene_id,
    start_ms, end_ms, description=reason)`（description 存整句理由，
    与 producer 从 v4 evidences map 展平的口径同为「证据文字」槽位）；
    未知 scene_id → 尝试零填充归一（2026-12-16 真跑实锤：模型常写
    `scene_10` 而库内是 `scene_010`——查表 miss 时 zfill(3) 兜底命中即
    用，本数据集 id 恒为三位零填充）后仍 miss → warning + 跳过（spec D1
    的未知场景键语义保留）；无引用 → []（弱分判定的常态，空证据列表
    合法）。
    """
    evidences: list[Evidence] = []
    seen: set[str] = set()
    for scene_id in _SCENE_REF_RE.findall(reason):
        if scene_id in seen:
            continue
        seen.add(scene_id)
        scene = scenes_by_id.get(scene_id)
        if scene is None and len(scene_id.removeprefix("scene_")) < 3:
            padded = "scene_" + scene_id.removeprefix("scene_").zfill(3)
            scene = scenes_by_id.get(padded)
            if scene is not None:
                scene_id = padded
        if scene is None:
            logger.warning("标签证据引用未知场景 %s，跳过该条（reason：%r）",
                           scene_id, reason)
            continue
        evidences.append(Evidence(
            scene_id=scene_id,
            start_ms=scene.time_range.start_ms,
            end_ms=scene.time_range.end_ms,
            description=reason))
    return evidences


def fuse_sevi(scores: dict[str, int],
              weights: dict[str, float]) -> float:
    """证据充分性融合分：启用腿归一后 Σ w·(score−1)/4（设计 §5.3）。

    启用腿 = scores 中且 weights > 0 的腿——w=0 腿**不进融合也不进归一
    分母**（拍板 3：w=0 → 不进调用也不进融合）；w>0 但 scores 缺席的腿
    （未调用/无分）同样按剩余模态归一（设计 §5.3「权重按实际启用模态
    归一」，场景级跳过无台词模态的同款语义）。归一分母恒为启用腿权和
    （>0），无启用腿 → 0.0（Sevi 缺席不拖垮 Sf 的退化兜底）。分值映射
    (score−1)/4 与 Srel 同款（1–5 → 0–1，legacy Sevi 的 s_x 同口径）。
    """
    enabled = {leg: weights[leg] for leg in scores
               if weights.get(leg, 0.0) > 0.0}
    if not enabled:
        return 0.0
    total = sum(enabled.values())
    return sum(weight / total * (scores[leg] - 1) / 4.0
               for leg, weight in enabled.items())


# ---- Phase 3（场景级/角色级）材料函数：细则 §1.b/§1.c + §2.b/§2.c ----

# 角色级遍历上限（用户拍板 5：角色表顺序取前 10）。
_MAX_SCORING_CHARACTERS = 10


def scene_relevance_material(spec: GenerationSpec, scene) -> str:
    """场景级 relevance 材料（细则 1.b「完整数据-其他场景」的反向裁剪）。

    _material_header（标题/摘要/人物行——全局上下文）+「当前场景：」头行
    + 当前场景行 + 明细行。明细行复用 `_render_scene_details`（氛围/人物
    情绪（含台词情绪回推）/地点/音乐/声音/台词 cap 3——与内容级 relevance
    材料同源同档位口径，input_modalities 档位裁剪台词），分析报告 §8.1
    示例逐字含「当前场景：」头行。当前场景行走 `_scene_row`（MockLLM
    场景行契约——材料必含场景行是 mock 出高分的前提）。
    """
    include_dialogue = "dialogue" in _modalities_or_full(spec.input_modalities)
    lines = _material_header(spec.content)
    lines.append("当前场景：")
    lines.append(_scene_row(scene))
    lines.extend(_render_scene_details(scene,
                                       include_dialogue=include_dialogue))
    return "\n".join(lines)


def character_line(character) -> str:
    """角色级行「角色：{name}（{description}，别名：…）」（§8.2 逐字款式）。

    描述缺省省空括号；无别名省别名段。不含 cast 行（角色级材料只有单
    角色行——「完整数据-无该角色的场景」的裁剪语义）。
    """
    inner = character.description or ""
    if character.aliases:
        alias = "、".join(character.aliases)
        inner = f"{inner}，别名：{alias}" if inner else f"别名：{alias}"
    return (f"角色：{character.name}（{inner}）" if inner
            else f"角色：{character.name}")


def character_scenes(content: ContentJSON, character_id: str) -> list:
    """角色出场场景列表（character_ids 含该角色 id 的场景，表序保持）。"""
    return [scene for scene in content.content.scenes
            if character_id in (scene.character_ids or [])]


def character_relevance_material(spec: GenerationSpec,
                                 character) -> str:
    """角色级 relevance 材料（细则 1.c「完整数据-无该角色的场景」）。

    《标题》/摘要 + 角色行（§8.2 逐字：`角色：张三（性格急躁的仓库管理员，
    别名：老张）`）+ 该角色出场场景列表（场景行 + 氛围 + 人物情绪缩进行，
    无台词——明细行是 `_render_scene_details` 的相关性材料子集）。出场
    判定 = scene.character_ids 含 character_id（与 mounting._scene_ids 同源
    口径）。场景行走 `_scene_row`（mock 契约）。
    """
    lines = [f"《{spec.content.asset.title}》",
             f"摘要：{spec.content.content.summary}"]
    lines.append(character_line(character))
    for scene in character_scenes(spec.content, character.character_id):
        lines.append(_scene_row(scene))
        if scene.emotions:
            lines.append("  氛围：" + "、".join(scene.emotions))
        if scene.character_emotions:
            emotions = "、".join(
                f"{ce.character}（{ce.emotion}）"
                for ce in scene.character_emotions)
            lines.append(f"  人物情绪：{emotions}")
    return "\n".join(lines)


def scene_desc_material(spec: GenerationSpec, scene) -> str:
    """场景级证据·场景描述腿材料（细则 2.b-1）。

    _material_header +「当前场景：」+ 场景行 + 氛围（+地点）——desc_material
    的单场景子集（人物行保留：全局上下文；台词/人物情绪/音乐/声音不进
    描述腿）。场景行走 `_scene_row`（mock 契约）。
    """
    lines = _material_header(spec.content)
    lines.append("当前场景：")
    lines.append(_scene_row(scene))
    if scene.emotions:
        lines.append("  氛围：" + "、".join(scene.emotions))
    if scene.location:
        lines.append(f"  地点：{scene.location}")
    return "\n".join(lines)


def scene_dialogue_material(spec: GenerationSpec, scene) -> str:
    """场景级证据·场景台词腿材料（细则 2.b-2）。

    _material_header +「当前场景：」+ 场景行 + 台词行（cap
    `_MAX_DIALOGUE_LINES`，与 dialogue_material 的单场景子集同款格式）。
    """
    lines = _material_header(spec.content)
    lines.append("当前场景：")
    lines.append(_scene_row(scene))
    for dialogue in scene.dialogues[:_MAX_DIALOGUE_LINES]:
        tone = ""
        if dialogue.emotion and dialogue.emotion.text_emotion:
            tone = f"（{dialogue.emotion.text_emotion}）"
        lines.append(f"  台词：{dialogue.speaker}{tone}：{dialogue.text}")
    return "\n".join(lines)


def scene_visual_frame_parts(spec: GenerationSpec, scene,
                            cfg: ClosedRunConfig) -> list[dict]:
    """场景级证据·场景视觉腿帧 parts（细则 2.b-3：当前场景关键帧）。

    档位门控与 budget 语义同 visual_frame_parts（>0 中帧 1 张 / <0 头中尾 /
    ==0 空），但帧源只取该 scene_id 的帧（read_scene_frames 一次读盘后
    按场景取）。
    """
    modalities = spec.input_modalities
    if modalities is not None and "frame" not in modalities:
        return []
    budget = cfg.frame_budget
    if budget == 0:
        return []
    frames = read_scene_frames(spec.asset_dir).get(scene.scene_id)
    if not frames:
        return []
    picked = (_pick_head_mid_tail(frames) if budget < 0
              else [frames[len(frames) // 2]])
    parts: list[dict] = []
    for order, frame in enumerate(picked, start=1):
        try:
            encoded = encode_image(frame)
        except (OSError, ValueError) as exc:
            logger.warning("场景 %s 帧 %s 编码失败，跳过：%s",
                           scene.scene_id, frame.name, exc)
            continue
        parts.extend(keyframe_parts(scene.scene_id, order, len(picked),
                                    encoded))
    return parts


def character_desc_material(spec: GenerationSpec, character) -> str:
    """角色级证据·场景描述腿材料（细则 2.c-1：要求引用 scene_id）。

    《标题》/摘要 + 角色行 + 出场场景行 + 氛围（character_relevance_material
    的证据腿子集——证据腿材料更短，无人物情绪行）。场景行走 `_scene_row`
    （mock 契约 + reason 引 scene_id 的锚点）。
    """
    lines = [f"《{spec.content.asset.title}》",
             f"摘要：{spec.content.content.summary}"]
    lines.append(character_line(character))
    for scene in character_scenes(spec.content, character.character_id):
        lines.append(_scene_row(scene))
        if scene.emotions:
            lines.append("  氛围：" + "、".join(scene.emotions))
    return "\n".join(lines)


def character_dialogue_material(spec: GenerationSpec, character) -> str:
    """角色级证据·场景台词腿材料（细则 2.c-2：只该角色的台词）。

    《标题》/摘要 + 角色行 +「该角色台词：」头 + 台词行
    `- {scene_id} [{start}-{end}] {speaker}：{text}`（§8.2 逐字款式——
    场景行带时间段的台词行变体，非缩进格式：台词行带 scene_id 供 reason
    引用）。匹配口径 speaker_id 优先、speaker_name/name 兜底（Dialogue.
    speaker 可能是 character_id 也可能是姓名，两条兼容路径都认）。
    无台词角色 → 只有头两段（台词行零条，腿照跑材料合法——fuse_sevi 按
    启用腿归一天然支持腿缺席场景）。
    """
    lines = [f"《{spec.content.asset.title}》",
             f"摘要：{spec.content.content.summary}"]
    lines.append(character_line(character))
    lines.append("该角色台词：")
    target_id = character.character_id
    target_names = {character.name, *character.aliases}
    for scene in character_scenes(spec.content, target_id):
        for dialogue in scene.dialogues:
            if dialogue.speaker_id:
                if dialogue.speaker_id != target_id:
                    continue
            elif dialogue.speaker_name:
                if dialogue.speaker_name not in target_names:
                    continue
            elif dialogue.speaker not in target_names | {target_id}:
                continue
            lines.append(f"- {scene.scene_id}"
                        f" [{dialogue.start_ms}-{dialogue.end_ms}]"
                        f" {dialogue.speaker}：{dialogue.text}")
    return "\n".join(lines)


# ---- Phase 3 编排层：共用引擎 + 四个包装（场景/角色 × relevance/证据） ----

def _score_scoped_batch(llm, spec: GenerationSpec, batch: list,
                        material: str, goal: str, stand: str,
                        format_text: str, trace_label: str,
                        trace: ProduceTrace | None,
                        frame_parts: list[dict] | None = None,
                        trace_resolve: bool = True) -> list[dict]:
    """单批共用车（场景/角色级包装共用）：调用+3 轮解析重试+汇总。

    与 score_relevance/score_evidence 的批内流程逐字同款（2026-12-17
    加固口径）：attempt ≥2 拼 SCORER_RETRY_HINT + 定向违规注记；传输
    失败 RuntimeError 带 trace_label 语境；三败 LLMParseError 带末次
    原文前 400 字；解析走 parse_unified_output（候选集恰等校验）；批内
    按候选序重排（by_id 字典）。trace 非空时 note_batch(dir_id=
    trace_label)——`trace_resolve=True` 时（relevance 语义）每候选
    resolve 预填中间态，False（证据腿语义）只记批次。

    多模态（frame_parts 非空）时 text part 在前、帧 parts 跟后（镜像
    score_evidence 的 visual 形状）。
    """
    prompt = SCORER_TEMPLATE_TEXT.format(
        goal=goal, stand=stand,
        tags=render_multi_dir_candidate_block(
            _verdict_tag_dirs(spec, batch)),
        input=material, format=format_text)
    parsed: list[dict] | None = None
    parse_error: Exception | None = None
    last_raw = ""
    batch_ids = [item["tag_id"] for item in batch]
    for attempt in range(3):
        full_text = (prompt if attempt == 0 else
                     prompt + SCORER_RETRY_HINT
                     + _targeted_retry_note(str(parse_error), batch_ids))
        request = ([{"role": "user", "content": full_text}]
                   if not frame_parts else
                   [{"role": "user", "content": [
                       {"type": "text", "text": full_text},
                       *frame_parts,
                   ]}])
        resp = llm.complete(request, spec.run_id)
        if trace is not None:
            # 阶段由 trace_resolve 映射：True=relevance 语义、False=证据腿
            # 语义；重试是真调用各计一次（usage 缺失按零 tokens 计 calls）
            stage = "relevance" if trace_resolve else "evidence"
            trace.note_usage(stage, resp.usage)
            trace.note_timing(stage, getattr(resp, "latency_ms", None))
        if not resp.ok:
            raise RuntimeError(
                f"LLM 调用失败（{trace_label}）: {resp.raw.get('error')}")
        try:
            parsed = parse_unified_output(
                resp.content, [item["tag_id"] for item in batch])
            break
        except LLMParseError as exc:
            parse_error = exc
            last_raw = resp.content or ""
            logger.warning("%s 第 %d 次输出解析失败：%s；原始输出前 400 字：%r",
                           trace_label, attempt + 1, exc, last_raw[:400])
    if parsed is None:
        raise LLMParseError(
            f"{trace_label} 重试后仍解析失败: {parse_error}；"
            f"最后一次原始输出前 400 字：{last_raw[:400]!r}")
    if trace is not None:
        trace.note_batch(dir_id=trace_label, batch=0,
                         n=len(batch), parse_retried=attempt > 0,
                         raw=resp.content)
    verdicts: list[dict] = []
    by_id = {item["tag_id"]: item for item in parsed}
    for item in batch:
        verdict = by_id[item["tag_id"]]
        verdicts.append({"tag_id": verdict["tag_id"],
                         "score": verdict["score"],
                         "reason": verdict["reason"]})
        if trace is not None and trace_resolve:
            trace.resolve(item["tag_id"], "scored",
                          applicability=verdict["score"])
    return verdicts


def score_scene_relevance(llm, spec: GenerationSpec, scene,
                          candidates: list, cfg: ClosedRunConfig,
                          trace: ProduceTrace | None) -> list[dict]:
    """场景级 relevance 腿（细则 1.b）：当前场景的候选全量打分。

    goal/stand 直取常量（SCORER_GOAL_RELEVANCE_SCENE/SCORER_STAND_
    RELEVANCE——stand 三级共用）；format 用 SCORER_FORMAT_SCENE_NO_REF
    （场景级不要求引用 scene_id，§7）；input 用 scene_relevance_material；
    trace 批次标签 `relevance_scene:{scene_id}`。分池遍历序由 producer
    保证每调用只含当前 scope 候选（§5 约束）。空候选直接 []（不调 LLM）。
    """
    if not candidates:
        return []
    verdicts = _score_scoped_batch(
        llm, spec, candidates,
        material=scene_relevance_material(spec, scene),
        goal=SCORER_GOAL_RELEVANCE_SCENE,
        stand=SCORER_STAND_RELEVANCE,
        format_text=SCORER_FORMAT_SCENE_NO_REF.format(),
        trace_label=f"relevance_scene:{scene.scene_id}",
        trace=trace)
    logger.info("scorer 场景级 relevance 腿完成：场景 %s 共 %d 个候选",
                scene.scene_id, len(candidates))
    return verdicts


def score_scene_evidence(llm, spec: GenerationSpec, scene,
                         tags: list[dict], leg: str, cfg: ClosedRunConfig,
                         trace: ProduceTrace | None) -> list[dict]:
    """场景级证据腿（细则 2.b）：当前场景 × 单模态材料打分。

    legs 词表 = _EVIDENCE_LEGS 三腿（desc/dialogue/visual）；goal =
    SCORER_GOAL_EVIDENCE_SCENE.format(modality_name=腿名)；format 用
    SCORER_FORMAT_SCENE_NO_REF；input 按腿取单场景材料（visual 腿的
    text part = scene_desc_material，帧 = scene_visual_frame_parts——
    只取当前场景关键帧，§9「视觉腿」行）；trace 批次标签
    `evi_scene_{leg}:{scene_id}`；只记批次不 resolve（证据腿语义）。
    """
    if leg not in _EVIDENCE_LEGS:
        raise ValueError(
            f"未知证据腿名: {leg!r}（合法腿: {sorted(_EVIDENCE_LEGS)}——"
            "腿名是 wiring 常量，笔误在此响亮暴露而非静默落错材料）")
    if not tags:
        return []
    text = (scene_dialogue_material(spec, scene) if leg == "dialogue"
            else scene_desc_material(spec, scene))
    frame_parts = (scene_visual_frame_parts(spec, scene, cfg)
                   if leg == "visual" else [])
    goal = SCORER_GOAL_EVIDENCE_SCENE.format(
        modality_name=_EVIDENCE_LEGS[leg])
    verdicts = _score_scoped_batch(
        llm, spec, tags, material=text, goal=goal,
        stand=SCORER_STAND_EVIDENCE,
        format_text=SCORER_FORMAT_SCENE_NO_REF.format(),
        trace_label=f"evi_scene_{leg}:{scene.scene_id}",
        trace=trace, frame_parts=frame_parts, trace_resolve=False)
    logger.info("scorer 场景级证据 %s 腿完成：场景 %s 共 %d 个过门标签",
                leg, scene.scene_id, len(tags))
    return verdicts


def score_character_relevance(llm, spec: GenerationSpec, character,
                              candidates: list, cfg: ClosedRunConfig,
                              trace: ProduceTrace | None) -> list[dict]:
    """角色级 relevance 腿（细则 1.c）：当前角色的候选全量打分。

    goal = SCORER_GOAL_RELEVANCE_CHARACTER；input =
    character_relevance_material；format 用 SCORER_FORMAT_SCENE_REF
    （角色级出场场景有多个，§7 保留 scene_id 引用要求）；trace 批次标签
    `relevance_character:{character_id}`。空候选直接 []。
    """
    if not candidates:
        return []
    verdicts = _score_scoped_batch(
        llm, spec, candidates,
        material=character_relevance_material(spec, character),
        goal=SCORER_GOAL_RELEVANCE_CHARACTER,
        stand=SCORER_STAND_RELEVANCE,
        format_text=SCORER_FORMAT_SCENE_REF.format(),
        trace_label=f"relevance_character:{character.character_id}",
        trace=trace)
    logger.info("scorer 角色级 relevance 腿完成：角色 %s 共 %d 个候选",
                character.character_id, len(candidates))
    return verdicts


def score_character_evidence(llm, spec: GenerationSpec, character,
                             tags: list[dict], leg: str,
                             cfg: ClosedRunConfig,
                             trace: ProduceTrace | None) -> list[dict]:
    """角色级证据腿（细则 2.c）：当前角色 × 单模态材料打分（两模态）。

    legs 词表只有 desc/dialogue（无视觉腿——§6.2 角色级行「—」）；goal =
    SCORER_GOAL_EVIDENCE_CHARACTER.format(modality_name=腿名)；format 用
    SCORER_FORMAT_SCENE_REF（引用 scene_id 要求保留——§7 理由）；input 按
    腿取单角色材料；trace 批次标签 `evi_character_{leg}:{character_id}`；
    只记批次不 resolve。
    """
    if leg not in ("desc", "dialogue"):
        raise ValueError(
            f"角色级无证据腿 {leg!r}（合法腿: ['desc', 'dialogue']——"
            "§6.2 角色级无视觉腿，笔误在此响亮暴露）")
    if not tags:
        return []
    text = (character_dialogue_material(spec, character)
            if leg == "dialogue" else character_desc_material(spec, character))
    goal = SCORER_GOAL_EVIDENCE_CHARACTER.format(
        modality_name=_EVIDENCE_LEGS[leg])
    verdicts = _score_scoped_batch(
        llm, spec, tags, material=text, goal=goal,
        stand=SCORER_STAND_EVIDENCE,
        format_text=SCORER_FORMAT_SCENE_REF.format(),
        trace_label=f"evi_character_{leg}:{character.character_id}",
        trace=trace, trace_resolve=False)
    logger.info("scorer 角色级证据 %s 腿完成：角色 %s 共 %d 个过门标签",
                leg, character.character_id, len(tags))
    return verdicts
