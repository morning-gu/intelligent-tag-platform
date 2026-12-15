"""模式 A 生成器：封闭式标签提取（Task 5）。

流程（设计文档 §4.2）：按目录范围召回候选 → 剔除 dir_asset/dir_online
目录的候选（元数据导入/联网搜索来源目录，不做内容语义打分）→ 空候选
显式失败（提示先导入标签库）→ 候选**按目录分组**、每组的「## 候选标签」
文本块插入渲染后 prompt 正文的「## 影视内容」节之前（块含目录名称/
描述，标签含 tag_id/名称/描述/别名，非 JSON）→
逐组调用 LLM 判定（组内按 closed_batch_size 分批，防单组标签过多导致
输出截断；解析失败追加格式纠正提示重调本批一次，仍失败抛错落任务失败）
→ 契约校验解析 → 终分 Sf = G·(a·Semb + b·Sapp + c·Sevi)（a/b/c =
0.2/0.5/0.3；Semb=召回余弦、Sapp/Sevi 由 1–5 分线性映射到 0–1，Sevi 为
content/scene/frame 三模态加权融合；G 为 Sapp≥0.75 门控，A≤3 整条
丢弃）→ 挂载解析前置（证据展开 + 目录粒度 → 挂载点，解析不出的判定
在选择前丢弃、不占名额）→ 全局选择（max_tags = 全局输出上限 M：每组
Sf 最高 1 条保底，保底间按 Sf 竞争截断，剩余按 Sf 降序补足 M−N）→
映射 ProducedTag(origin="catalog")。producer 不写库：结果落库是执行器
（Task 8）的职责。

v2 增量（2026-11）：
- 候选来自**标签库 JSON**（`spec.library`），范围由 policy.dir_ids 限定；
- 每条候选带 `dir_id` 与挂载点（目录 applicable_scope → content/scene/
  character），角色级解析不出唯一角色时丢弃该条（宁可丢，不挂错）。

v3 增量（2026-12）：候选不再由 runner 经 `{candidates}` 占位符注入
prompt_text，改由本 producer 按目录分组、以 JSON 格式追加到正文末尾，逐组
调用 LLM 后合并结果（分组规则：目录下有召回标签才建组）。

v4 增量终分 Sf = G·(0.2·Semb + 0.5·Sapp + 0.3·Sevi)，Semb 取召回候选自带的余弦
分，Sf 与标签成对（落 ProducedTag.relevance_score）；confidence 保留为
证据维度的独立读数随行保存（v8 起为三模态融合 Sevi）。

v5 增量（2026-12）：组内候选再按 `closed_batch_size`（默认 1）分批送
LLM（每批一次调用，防单组标签过多导致输出截断）；同批解析失败追加
格式纠正提示重调一次（详见 v7）。门控收紧为 Sapp≥0.75（applicability≥4，
A=3 起整条丢弃）；max_tags 语义从单目录上限改为**全局输出上限 M**——
每组 Sf 最高 1 条保底，组数超 M 时保底间按 Sf 竞争截断，剩余判定按 Sf
降序补足；编造 tag_id 的过滤前置到打分前（不再占走组内保底名额后才被
剔除）；重复判定按 tag_id 去重保留 Sf 最高分（天然涵盖跨批重复）。

v6 增量（2026-12）：dir_asset 目录（元数据导入来源）的标签跳过
内容语义打分——召回后按目录逐个过滤（dir_type 不沿子目录继承，与
allows_new_tags 同口径）；dir_online 目录（联网搜索来源）同口径剔除；
范围内仅剩 dir_asset/dir_online 目录时按空候选显式失败。
挂载解析前置到全局选择**之前**——解析不出挂载点的判定在选择阶段即淘汰、
不占 M 名额（修复"选满 30 只出 28"：角色目录标签在多角色内容上挂载必败，
原先在第 6 步后置丢弃且不回填，缺额不补）；门控丢弃、挂载丢弃、编造 id
丢弃三处补 warning 日志，选择完成打一条 INFO 汇总（组头/补足/各类丢弃
计数）。

v7 增量（2026-12）：组级解析重试加固——真实端点偶发返回缺键元素（合法
JSON 非截断），原先一次坏输出就让整任务作废且零线索。现在每批解析失败
先记 warning（含 dir_id 与原始输出前 400 字），追加格式纠正提示重调本
批一次，仍失败才抛 LLMParseError；传输失败不在此层重试（client 层已有
退避）。严格语义不宽容降级：与 mtg/judge 的解析契约同口径。

v8 增量（2026-12 多模态融合评分）：Sevi 从单一 evidence_strength 改为
三模态加权融合——content（剧情描述）/ scene（场景描述）/ frame（关键
帧）各按 1–5 打分，融合分 Sevi = Σ w_m×(S_m−1)/4（权重
`closed_evi_weights`，默认 0.3/0.3/0.4，本地计算不依赖模型算术）。LLM
输出契约为嵌套 evidence 对象（三模态节各含 evidence_strength + evidences
数组）。影片目录的 frames/ 有帧可用时，每场景取头/
中/尾三帧，消息改多模态 parts（文本 + image_url），帧跨批复用；无帧
（老资产/测试环境）自动退化为纯文本消息。三模态 evidences 条目展平成
统一 Evidence 列表（scene_id 校验保留），confidence 改为融合 Sevi。

v9 增量（prompt v2）：候选清单从「正文末尾追加组 JSON」改为「## 候选标签」
文本块插入正文的「## 影视内容」节之前——字段逐行标注（tag_id/名称/描述/
别名，全角冒号分隔），并补充标签别名（自库定义）。模板升 v2（评估流程 +
输出前自查），prompt_version "1"→"2"。渲染与拼接统一走 closed/tag_block
（与 confidence 的 Ccons 重评同构）。

v10 增量（2026-12 分目录召回预算，spec
docs/superpowers/specs/2026-12-10-closed-per-dir-recall-design.md）：
召回按目录预算分配——`closed_recall_mode=per_dir`（默认）走
recall.py 的 recall_candidates_per_dir：参与目录 P = 范围 ∩
dir_static/dir_dynamic ∩ content 粒度 ∩ N_i>0，每目录召回
C_i=min(G·B_i, T_D, N_i) 条（B_i = B_0 + N_i//(λ·G)，T=K·R 推保底），
治全局 top-k 的大目录垄断/小目录饥饿。`global` 保留旧全局 top-k 路径
（A/B 单变量对照）。开关**只切召回**：分批（G 均衡）、选择（Z 有效
目录保底）、K 对两模式无条件生效。P 滤网在生成腿合并之后执行——
生成腿映射到 P 外的候选（asset / 非 content 目录）剔除，不建组。
预算 K 取 policy.max_tags 钳非负（k=0 不短路召回，选择输出空）。

v11 增量（2026-12 输出契约严格化 + 帧预算，spec
docs/superpowers/specs/2026-12-12-closed-empty-retry-frame-budget-design.md）：
输出契约键控化——模板 v3 与 parse.py v3 同步改恰含 "tags" 键的对象形态
（json_object 强制对象输出的唯一可产出形态；历史 980 批裸数组 0 次、
键名漂移五态），裸 {}（2026-12-11 端点退化实锤，123 次）与键名漂移落
LLMParseError → v7 重试 → 持续失败任务响亮失败；mock/生成腿各自对齐
（生成腿旧形态兜底搬至 generate_recall._parse_legacy_array）。
帧预算 closed_frame_budget（默认 10）：>0 = 有帧场景按时长降序取前 N、
每场景 1 张中帧（每批请求 ≤N 帧防端点退化、砍十倍冗余）；0 = 纯文本；
负 = 旧 v8 头/中/尾三帧全量（A/B 对照臂）。

v12 增量（2026-12 run 级配置收口，spec
docs/superpowers/specs/2026-12-12-closed-run-config-design.md）：全部
settings 直读点（generate_recall 腿/count/min_cos、batch_size、
recall_mode/multiplier/λ/per_dir_cap、global 臂 top_k、frame_budget、
三模态 evi 权重、selection_threshold）收口到一处回落
`_config_for_spec(spec)`：`spec.closed_config`（run_config.ClosedRunConfig
起跑定格快照）?? `from_settings(get_settings())`。Sf 三权重 (a,b,c) 与
门控阈值随之开放 per-run 可配（两者无 settings 字段，生产链恒常量缺省
0.2/0.5/0.3 与 0.75）；门控判定改 Sapp 尺度 `(A−1)/4 < cfg.gate_threshold`
（0.75 时与 `A < 4` 二进制精确等价）。生产链 spec 不带 closed_config →
None → settings 现值回落，行为逐字节不变（既有套件为回归门）。

v13 增量（2026-12 输出契约 v4，spec
docs/superpowers/specs/2026-12-13-closed-v4-contract-design.md）：LLM 输出
元素从嵌套 evidence 对象改为 strengths 拍平——applicability 变对象
{score, reason}（reason 必填，贯通 Cver 核验材料）、三模态节 evidence_
strength → score、evidences 数组 → 场景键控 map（sid → 证据文字，
.items() 展开挂载，未知键沿用 warning+跳过）。读点按 spec §5 映射表
逐行改道；prompt_version "3"→"4"（模板配套属 Task 2）。哈希/mock 分数
口径不变（仅形状换轨）。

v14 增量（2026-12 closed scorer Phase 1+2，spec
docs/2026-12-14-closed-scorer-refactor-design.md）：produce 按 cfg.scorer
双臂分发——v5 臂（`_produce_v5`）走 closed/scorer 多腿平契约路径
（relevance 全量打分 → Srel=(score−1)/4 门控 → desc/dialogue/visual
证据腿 → fuse_sevi 归一融合 → Sf = a·Semb+b·Srel+c·Sevi → reason 正则
提证 → content 直挂 → 全局选择），不建目录组、不预解析帧（视觉腿在
腿内按 visual_frame_parts 按需装配）；5.5 全局选择提取到 closed/
selection（SelectionRow 行对象形状中性化，两臂共用，语义逐字节不变，
5.6 汇总日志仍在本模块发射——logger 归属是既有 caplog 断言的回归锚）。
legacy 臂行为零变化（cfg.scorer 生产链恒 "legacy"，v5 只经评测 partial
键开启）。trace 增 "scored" 中间态（v5 臂 relevance 出分预填，终局
kept/m_cap/gate 覆盖回填）。prompt_version 保持 "4"（v5 的 meta 侧
版本 6 归 eval service 判定）。

导入即注册：`register_producer(ClosedTagProducer())` 在模块顶层执行。
分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import logging
import math

from tagplatform.capabilities.prompts.templates import (
    CLOSED_RETRY_HINT,
    CLOSED_RETRY_HINT_NO_FRAME,
)
from tagplatform.services.generation.base import (
    Evidence,
    GenerationSpec,
    ProducedTag,
    register_producer,
)
from tagplatform.services.generation.trace import ProduceTrace, TraceCandidate
from tagplatform.services.generation.open.mtg.prompts import encode_image, keyframe_parts
from tagplatform.services.generation.closed.recall import (
    embed_content_texts, is_scoring_dir, recall_candidates,
    recall_candidates_per_dir)
from tagplatform.services.generation.closed.run_config import (
    ClosedRunConfig, from_settings)
from tagplatform.services.generation.closed.scorer import (
    _batch_splits, extract_evidence, fuse_sevi, score_evidence,
    score_relevance)
from tagplatform.services.generation.closed.selection import (
    SelectionRow, global_select, selection_counts)
from tagplatform.services.generation.closed.generate_recall import generate_recall_candidates
from tagplatform.services.generation.closed.tag_block import (
    render_candidate_block,
    splice_candidate_block,
)
from tagplatform.services.tags.library import (
    DIR_ASSET,
    DIR_ONLINE,
    SCOPE_CONTENT,
)
from tagplatform.services.generation.closed.parse import (
    LLMParseError,
    _CLOSED_MODALITIES,
    _CLOSED_MODALITIES_NO_FRAME,
    parse_closed_output,
)
from tagplatform.services.tags.mounting import Mount, resolve_mount
from tagplatform.services.content.frames import read_scene_frames
from tagplatform.settings import get_settings

logger = logging.getLogger(__name__)

# 解析重试的格式纠正提示自文案集中起移驻
# tagplatform.capabilities.prompts.templates.CLOSED_RETRY_HINT（本模块 import 消费）。


def _pick_head_mid_tail(frames: tuple) -> list:
    """场景帧序列 → 头/中/尾三帧（不足三张时去重收缩，保持顺序）。"""
    if not frames:
        return []
    picked = [frames[0], frames[len(frames) // 2], frames[-1]]
    seen: list = []
    for frame in picked:
        if frame not in seen:
            seen.append(frame)
    return seen


def _config_for_spec(spec: GenerationSpec) -> ClosedRunConfig:
    """spec 的闭环配置（v12 收口读点）：closed_config 快照 ?? settings 现值。

    与 run_config.config_for_spec 同语义，唯 settings 回落经**本模块**名空间
    的 get_settings——它自 Task 5 起就是既有测试 monkeypatch 的锚点
    （closed_module.get_settings 注入非默认 Settings）；run_config 内的
    延迟 import 直取 tagplatform.settings.get_settings 会绕开该锚点。生产
    链两者同指进程级单例（get_settings lru_cache），行为零漂移。
    """
    closed_config = spec.closed_config
    if closed_config is not None:
        return closed_config
    return from_settings(get_settings())


def _resolve_frame_parts(spec: GenerationSpec) -> list[dict]:
    """按帧预算从影片目录构建关键帧消息 parts（v11）。

    budget > 0：有帧场景按 end−start 时长降序（稳定排序，平局按场景
    序）取前 N，每场景 1 张中帧——单请求帧数 ≤N，治 2026-12-11 实锤的
    「每批全量重发 15-159 帧」退化触发面与十倍冗余；budget == 0：纯
    文本；budget < 0：旧 v8 头/中/尾三帧全量（A/B 对照臂）。

    帧定位失败（根目录不存在/资产不在根下）不是错误：返回空列表，
    消息组装退化为纯文本。每帧 parts 复用 mtg 的 keyframe_parts 格式
    （〔关键帧〕场景 ID 第 N/M 张 + base64 image_url）。预算读
    `_config_for_spec`（v12：closed_config 快照优先，None 回落 settings）。

    消融无帧档（2027-01，spec.input_modalities 不含 "frame"）：直接
    返回空列表——消息恒纯文本，与「帧定位失败」退化路径同形；不读
    磁盘、不编码，帧模态整体缺席是该档位的定义。
    """
    # 消融无帧档门控在前（见 docstring）；其后 v11 帧预算 budget=0
    # 的纯文本档照常生效。
    modalities = spec.input_modalities
    if modalities is not None and "frame" not in modalities:
        return []
    budget = _config_for_spec(spec).frame_budget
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
            "闭环多模态输入就绪：%d 个场景命中关键帧，共 %d 张"
            "（帧预算 %d，%s）", found_scenes, len(parts) // 2, budget,
            "头/中/尾" if budget < 0 else "每场景中帧")
    return parts


def _merge_candidates(vector_leg: list, gen_leg: list) -> list:
    """向量腿候选 + 生成腿候选合并（tag_id 去重，取较高分）。

    向量腿序优先（召回序即降序）；生成腿只追加向量腿没有的 tag_id；
    已有 tag_id 时生成腿分更高则原位替换（保留向量腿的位置语义——
    组内批次切片按位置顺序）。合并结果交给后续 asset 目录过滤统一
    处理（生成腿映射到 asset 目录的候选同被剔除）。
    """
    if not gen_leg:
        return list(vector_leg)
    merged = list(vector_leg)
    positions = {c.tag_id: pos for pos, c in enumerate(merged)}
    for candidate in gen_leg:
        pos = positions.get(candidate.tag_id)
        if pos is None:
            merged.append(candidate)
        elif candidate.score > merged[pos].score:
            merged[pos] = candidate
    return merged


class ClosedTagProducer:
    """封闭式标签提取：从目录候选中挑选，origin 恒为 "catalog"。"""

    mode = "closed"
    # 协议声明（Task 4）：本模式不自拼 prompt——runner 装配统一渲染本地
    # 模板常量（capabilities/prompts/templates.py CLOSED_TEMPLATE_TEXT）
    builds_prompt = False
    # 任务口径留痕（generation_task.prompt_version，TEXT 列字符串）：模板
    # 升 v4（输出契约拍平——strengths 三模态节 + evidences 场景 map +
    # applicability 对象带 reason，spec 2026-12-13-closed-v4-contract）
    # ——git 即版本
    prompt_version = "4"

    def produce(self, spec: GenerationSpec, llm, embedder,
                trace: ProduceTrace | None = None) -> list[ProducedTag]:
        """按 spec 生成候选标签列表。

        trace 非空时在各既有流程点顺路上报漏斗踪迹（纯旁观，不参与任何
        判定）；None 时与无参调用逐字节同行为（生产路径零行为变化红线）。
        """
        library = spec.library
        if library is None:
            raise ValueError("标签库未就绪，无法执行封闭式生成")
        cfg = _config_for_spec(spec)
        # 1. ICXML 生成召回加法腿（阶段 2.6，默认关）：LLM 凭世界知识
        #     自由生成基调词 + 整片基调中文概括 → 语义映射回库内 tag_id，
        #     补向量召回的口语化/情绪化表述盲区。失败降级空列表不抛错
        #     ——加法腿哑火时向量召回照常工作。开关关 = 生成腿缺席，向量
        #     腿查询与旧路径逐字节一致（(f) 用例口径）。
        gen_candidates: list = []
        tone = ""
        if cfg.generate_recall:
            gen_candidates, tone = generate_recall_candidates(
                library,
                embedder,
                spec,
                llm,
                count=cfg.generate_recall_count,
                min_cos=cfg.generate_recall_min_cos,
                trace=trace,
            )
        # 1.5 召回分派（v10）：closed_recall_mode 只切召回策略——分批、
        #     选择、Z、K 对两模式无条件生效（A/B 单变量语义）。per_dir 按
        #     目录预算召回（每目录 top C_i，P 集合在召回内已过滤；预算 K
        #     取 policy.max_tags 钳非负）；global 维持全局 top-k 原路径。
        #     生成腿顺路产出的基调概括（tone）并入查询（阶段 2.7 B 扩展）：
        #     治「英文内容查询 vs 中文标签索引」的跨语言余弦惩罚（实测
        #     中文查询对中文索引 0.73-0.82、英文仅 0.50-0.58）。tone 为空
        #     串时查询列表与旧路径逐字节一致。
        #     G（closed_batch_size）是预算步长与打分批上限两用旋钮，上提
        #     到召回之前（per_dir 预算公式需要）；<=0 钳 1 与旧口径一致。
        batch_size = max(1, cfg.batch_size)
        per_dir_recall = cfg.recall_mode == "per_dir"
        queries = embed_content_texts(spec.content)
        if tone:
            queries = queries + [tone]
        if per_dir_recall:
            candidates = recall_candidates_per_dir(
                library,
                embedder,
                queries,
                dir_ids=spec.policy.dir_ids,
                k=max(spec.policy.max_tags, 0),
                multiplier=cfg.recall_multiplier,
                batch=batch_size,
                lambda_=cfg.recall_lambda,
                per_dir_cap=cfg.recall_per_dir_cap,
            )
        else:
            candidates = recall_candidates(
                library,
                embedder,
                queries,
                dir_ids=spec.policy.dir_ids,
                top_k=cfg.recall_top_k,
            )
        if cfg.generate_recall:
            candidates = _merge_candidates(candidates, gen_candidates)
        # 2. 候选池滤网（合并之后，v10）：per_dir 统一过 P 滤网
        #    （is_scoring_dir：dir_static/dir_dynamic + content 粒度）——
        #    生成腿映射到 P 外的候选（来源目录 / 非 content scope 目录）
        #    在此剔除，天然覆盖 asset/online 语义（PR #70：dir_online
        #    与 dir_asset 同为来源目录，不做内容语义打分）；global 维持
        #    来源目录事后过滤原路径（dir_asset/dir_online 逐目录判定，
        #    不沿子目录继承）
        if per_dir_recall:
            candidates = [c for c in candidates
                          if is_scoring_dir(library, c.dir_id)]
        else:
            asset_dir_ids = {d.dir_id for d in library.dirs()
                             if d.dir_type in (DIR_ASSET, DIR_ONLINE)}
            candidates = [c for c in candidates
                          if c.dir_id not in asset_dir_ids]
        # 3. 空候选属配置错误：目录库未导入，显式失败优于静默空结果
        if not candidates:
            raise ValueError("候选标签为空，请先导入标签库")
        by_id = {c.tag_id: c for c in candidates}
        if trace is not None:
            # 采集点 1：全局输出上限 M（策略原值；选择阶段的钳负是兜底，
            # 追踪按策略原值记录）
            trace.set_max_tags(spec.policy.max_tags)
        # 3.5 scorer 双臂分发（v14，closed-scorer Phase 1+2）：v5 臂走
        #     closed/scorer 多腿平契约路径——不建目录组、不预解析帧（视觉
        #     腿在腿内按 visual_frame_parts 按需装配）；召回/滤网/空候选
        #     失败/by_id/trace.set_max_tags 前段两臂完全共用。legacy 臂维持
        #     现行分批打分路径（生产链恒 legacy，零行为变化红线——v5 只经
        #     评测 partial 键 cfg.scorer 开启）
        if cfg.scorer == "v5":
            return _produce_v5(spec, llm, trace, cfg, candidates, by_id)
        # 4. 候选按目录分组（目录下有召回标签才建组；dict 插入序 = 召回序）
        groups: dict[str, list] = {}
        for c in candidates:
            groups.setdefault(c.dir_id, []).append(c)
        # 4.5 关键帧装配（v8）：produce 开头一次性解析全部场景帧并编码成
        #     消息 parts，跨目录组/批次复用（每批全量重发）。无帧（老资产
        #     或场景缺图）退化为纯文本消息。
        frame_parts = _resolve_frame_parts(spec)
        # 5. 逐组调用 LLM：每组候选渲染成「## 候选标签」文本块插入渲染后
        #    prompt 的「## 影视内容」节之前；单组标签过多易截断模型输出，
        #    组内再按 closed_batch_size 分批，每批送同构块（目录信息相同、
        #    标签为该批子集）。批构成（v10）：per_dir 均衡分配——S=ceil(n/G)、
        #    前 r 批 q+1 条（互差 ≤1 且 ≤G，批次覆盖无空洞）；global 维持
        #    召回序连续切片。batch=1 时两者逐批恒等（S=n、q=1、r=0）。
        #    每批解析失败追加格式纠正提示重调本批一次（v7），仍失败抛错落
        #    任务失败；传输失败不重试（client 层已有退避）。判定按 tag_id
        #    去重保留 Sf 最高分（天然涵盖跨批重复——真实模型可能跨批重复
        #    判定同一标签）；组内不截断，全局选择统一在 5.5 步进行。run_id
        #    沿用任务级 id（Mock 哈希采样键不变）。丢弃计数贯穿全流程：
        #    门控（A≤3）/编造 id/挂载失败三类
        items: list[tuple[float, dict]] = []
        dropped_gate = 0
        dropped_fabricated = 0
        # 消融档位（2027-01）：None = 全量（三模态、三栏权重、三节
        # 契约解析——与旧行为逐字节一致）；无帧档（"frame" not in）切
        # 两栏契约（parse 不要求 frame 节）、Sevi 权重取 content/scene
        # 归一 0.5/0.5（三栏权重删 frame 后归一）、重试提示用两栏版
        # 文案；帧 parts 已在 _resolve_frame_parts 按档位门控。
        modalities = spec.input_modalities
        no_frame = modalities is not None and "frame" not in modalities
        parse_modalities = (_CLOSED_MODALITIES_NO_FRAME if no_frame
                            else _CLOSED_MODALITIES)
        retry_hint = CLOSED_RETRY_HINT_NO_FRAME if no_frame else CLOSED_RETRY_HINT
        # 三模态权重（v8，v12 收口读 cfg）：Sevi = Σ w_m×(S_m−1)/4，本地
        # 计算融合分（与 confidence 环节 Ccons 重评同口径同源）；无帧档
        # 从三栏权重删 frame 后按 content/scene 归一（0.3,0.3 → 0.5/0.5；
        # 0.4,0.4 同理），配置值与档位解耦（读 cfg 快照，与 settings 同源）。
        w_content, w_scene, w_frame = cfg.evi_weights
        if no_frame:
            w_pair = w_content + w_scene
            if w_pair > 0:
                w_content, w_scene = w_content / w_pair, w_scene / w_pair
            w_frame = 0.0
            # 两栏档 frame 分恒缺席：s_frame 取 0，w_frame 已归零，
            # 乘积项不进 Sevi（下方取值用条件式兜住，不硬取键）。
        for dir_id, members in groups.items():
            directory = library.directory(dir_id)
            member_ids = {c.tag_id for c in members}
            scored_by_tag: dict[str, tuple[float, dict]] = {}
            if per_dir_recall:
                n_members = len(members)
                n_batches = math.ceil(n_members / batch_size)
                base, extra = divmod(n_members, n_batches)
                batches = [
                    members[j * base + min(j, extra):
                            j * base + min(j, extra)
                            + base + (1 if j < extra else 0)]
                    for j in range(n_batches)
                ]
            else:
                batches = [
                    members[start:start + batch_size]
                    for start in range(0, len(members), batch_size)
                ]
            for batch_no, batch in enumerate(batches):
                if trace is not None:
                    # 采集点 2：本批候选入册（batch 序 = 组内批序 0..S-1，
                    # 两模式统一；global 的切片起点÷批大小与该值恒等；
                    # recall = 召回余弦 Semb；结局留待各丢弃点 resolve 回填）
                    trace.add_candidates([
                        TraceCandidate(tag_id=c.tag_id, tag_name=c.tag_name,
                                       dir_id=c.dir_id, recall=c.score,
                                       batch=batch_no)
                        for c in batch
                    ])
                block = render_candidate_block(
                    dir_name=directory.dir_name if directory else "未分类",
                    dir_description=directory.description if directory else "",
                    tags=[(c.tag_id, c.tag_name, c.description, c.aliases)
                          for c in batch],
                )
                prompt = splice_candidate_block(spec.prompt_text, block)
                # 5a. 单批调用与解析重试（v7）：真实端点偶发返回缺键元素，
                #     一次坏输出不再让整任务作废——记 warning（含 dir_id
                #     与原始输出前 400 字，此前零线索），追加格式纠正提示
                #     重调本批一次，仍失败才抛错。传输失败不在本层重试
                #     （client 层已做退避重试），此处带组语境直接抛错。
                #     有帧时消息走多模态 parts（v8）：prompt 全文与重试
                #     提示都在同一个 text part 里，帧 parts 跟在后面；
                #     无帧保持纯字符串格式（与既有测试桩兼容）。
                parsed: list[dict] | None = None
                parse_error: Exception | None = None
                last_raw = ""
                for attempt in range(2):
                    text = prompt if attempt == 0 else prompt + retry_hint
                    request = ([{"role": "user", "content": text}]
                               if not frame_parts else
                               [{"role": "user", "content": [
                                   {"type": "text", "text": text},
                                   *frame_parts,
                               ]}])
                    resp = llm.complete(request, spec.run_id)
                    # 传输失败 → 任务失败语义由执行器落库；此处显式抛错
                    # 透出原因（带组语境，便于定位是哪个目录组的调用坏了）
                    if not resp.ok:
                        raise RuntimeError(
                            f"LLM 调用失败（目录组 {dir_id}）: "
                            f"{resp.raw.get('error')}")
                    try:
                        parsed = parse_closed_output(
                            resp.content, modalities=parse_modalities)
                        break
                    except LLMParseError as exc:
                        parse_error = exc
                        last_raw = resp.content or ""
                        logger.warning(
                            "闭环目录 %s 第 %d 次输出解析失败：%s；原始输出"
                            "前 400 字：%r", dir_id, attempt + 1, exc,
                            last_raw[:400])
                if parsed is None:
                    raise LLMParseError(
                        f"目录组 {dir_id} 重试后仍解析失败: {parse_error}；"
                        f"最后一次原始输出前 400 字：{last_raw[:400]!r}")
                if trace is not None:
                    # 采集点 3：批次落册（紧随解析成功 break——attempt 为
                    # 成功那次的下标，parse_retried = 首败重调过；raw 只存
                    # 最终成功那份输出，首败原文仅存留于上方 warning 日志）
                    trace.note_batch(dir_id, batch_no,
                                     len(batch), attempt == 1, resp.content)
                # 6. 终分与门控（v12：a/b/c 与门控阈值读 cfg，per-run 可配）：
                #    Sapp 由 1–5 分线性映射到 0–1（(A−1)/4，A 取
                #    applicability.score——v4 起为对象），Semb 取召回
                #    候选自带的余弦分；Sevi 为三模态融合分（v8，分值读
                #    strengths 各模态节的 score）；门控为 Sapp 尺度比较
                #    `(A−1)/4 < cfg.gate_threshold`（缺省 0.75
                #    与 A<4 二进制精确等价——不过门 → Sf=0 丢弃）。Sf 与
                #    标签成对保留。编造 tag_id 在打分前剔除（否则会先占走
                #    组内保底名额再被丢，导致该组一条都不出）
                logger.debug("闭环目录 %s 本批解析出 %d 条判定", dir_id,
                             len(parsed))
                for it in parsed:
                    applicability = it["applicability"]["score"]
                    if (applicability - 1) / 4 < cfg.gate_threshold:
                        # Sapp=(A−1)/4 < 阈值：门控关闭，G=0 → Sf=0 丢弃
                        dropped_gate += 1
                        if trace is not None:
                            # 采集点 4：门控丢弃（Sapp 尺度阈值比较）
                            trace.resolve(it["tag_id"], "gate",
                                          applicability=applicability)
                        logger.warning(
                            "闭环目录 %s 标签 %s 门控不过"
                            "（applicability=%d，Sapp=%.2f < 阈值 %.2f），"
                            "已丢弃", dir_id, it.get("tag_id"),
                            applicability,
                            (applicability - 1) / 4, cfg.gate_threshold)
                        continue
                    if it["tag_id"] not in member_ids:
                        # 编造或越组引用（本组 prompt 只提供本组标签）：在
                        # 打分前剔除，避免先占走组内保底名额才被丢，或经
                        # 别组重复入选
                        dropped_fabricated += 1
                        if trace is not None:
                            # 采集点 5：编造/越组 id（按判定出现次序累积，
                            # 不去重——同 id 重复编造各记一条）
                            trace.note_fabricated(it["tag_id"])
                        logger.warning(
                            "闭环目录 %s 判定引用本组候选外标签 %s，已丢弃",
                            dir_id, it["tag_id"])
                        continue
                    candidate = by_id[it["tag_id"]]
                    s_app = (applicability - 1) / 4
                    sections = it["strengths"]
                    s_content = (sections["content"]["score"] - 1) / 4
                    s_scene = (sections["scene"]["score"] - 1) / 4
                    # 无帧档模型可能惯性输出 frame 节（parse 容忍多余节）：
                    # 两栏契约下不取该分——档位语义是「没看过帧」，惯性分
                    # 不是证据；全量档照常三栏。
                    s_frame = (sections["frame"]["score"] - 1) / 4 \
                        if not no_frame else 0.0
                    s_evi = (w_content * s_content + w_scene * s_scene
                             + w_frame * s_frame)
                    a, b, c = cfg.sf_weights
                    sf = (a * candidate.score + b * s_app + c * s_evi)
                    prev = scored_by_tag.get(it["tag_id"])
                    if prev is not None:
                        # tag_id 去重：契约不拒绝重复输出，persist 也不
                        # 去重；保留 Sf 最高分（涵盖跨批重复判定）
                        if sf <= prev[0]:
                            continue
                        logger.warning(
                            "闭环目录 %s 重复判定标签 %s，仅保留最高分",
                            dir_id, it["tag_id"])
                    scored_by_tag[it["tag_id"]] = (sf, it)
            scored = sorted(scored_by_tag.values(), key=lambda pair: -pair[0])
            logger.debug("闭环目录 %s 合并去重后 %d 条判定", dir_id,
                         len(scored))
            items.extend(scored)
        # 5.4 挂载解析前置（v6）：证据展开 + 目录粒度 → 挂载点。解析不出
        #     挂载点（典型：角色目录标签在多角色内容上定位不到唯一角色）
        #     的判定在**全局选择之前**淘汰，不占 M 名额——修复原先在第 6
        #     步后置丢弃且不回填导致的"选满 30 只出 28"缺额；宁可丢，不
        #     挂错。v4：strengths 各模态节的 evidences 场景 map（sid →
        #     证据文字）.items() 展平成统一 Evidence 列表（顺序 content →
        #     scene → frame，未知场景键 warning+跳过语义保留，spec D1）。
        #     无帧档（2027-01）只展平 content/scene 两模态——模型惯性
        #     输出的 frame 节证据不进 Evidence 列表（与打分段不取 frame
        #     分同口径：档位语义是「没看过帧」）。
        #     v14：item 结构从 (sf, it) 收口为 SelectionRow 行（sf/tag_id/
        #     dir_id/applicability/evidence/mount——5.5 全局选择经
        #     selection.global_select 的入池形状）；行不带 v4 判定原文，
        #     第 6 步映射所需 strengths/applicability.reason 就近查伴册
        #     judgments_by_tag（tag_id 在打分阶段已去重——组内 scored_
        #     by_tag 保最高分、组间目录唯一归属）
        scenes_by_id = {scene.scene_id: scene
                        for scene in spec.content.content.scenes}
        flatten_modalities = parse_modalities
        mounted: list[SelectionRow] = []
        judgments_by_tag: dict[str, dict] = {}
        dropped_unmountable = 0
        for sf, it in items:
            candidate = by_id[it["tag_id"]]  # 编造 id 已在打分前过滤
            evidence = []
            for modality in flatten_modalities:
                for sid, desc in it["strengths"][modality]["evidences"].items():
                    scene = scenes_by_id.get(sid)
                    if scene is None:
                        logger.warning(
                            "闭环标签 %s 的 %s 模态证据引用未知场景 %s，"
                            "已忽略该证据", it["tag_id"], modality, sid)
                        continue
                    evidence.append(Evidence(
                        scene_id=scene.scene_id,
                        start_ms=scene.time_range.start_ms,
                        end_ms=scene.time_range.end_ms,
                        description=desc,
                    ))
            mount = resolve_mount(candidate.scope, spec.asset_id,
                                  spec.content, evidence)
            if mount is None:
                dropped_unmountable += 1
                if trace is not None:
                    # 采集点 6：挂载解析失败（选择前淘汰不占名额；sf 在
                    # 打分阶段已算出，随结局一并留痕）
                    trace.resolve(it["tag_id"], "unmountable",
                                  applicability=it["applicability"]["score"],
                                  sf=sf)
                logger.warning(
                    "闭环标签 %s（目录 %s，scope=%s）解析不出挂载点，"
                    "已在全局选择前丢弃，不占输出名额",
                    it["tag_id"], candidate.dir_id, candidate.scope)
                continue
            judgments_by_tag[it["tag_id"]] = it
            mounted.append(SelectionRow(
                sf=sf,
                tag_id=it["tag_id"],
                dir_id=candidate.dir_id,
                applicability=it["applicability"]["score"],
                evidence=evidence,
                mount=mount,
            ))
        rows = mounted
        # 5.5 全局选择（max_tags = 全局输出上限 M，v10 有效目录保底）：
        #     v14 提取到 closed/selection.global_select（两臂共用）——每组
        #     Sf 最高 1 条，组内最高 Sf 严格 > Z（closed_selection_
        #     threshold）的目录才有保底资格；有效目录数超 M 时保底间按
        #     Sf 竞争截断（严格不超 M）；剩余判定按 Sf 降序取前
        #     M−len(保底) 补足；输出整体按 Sf 降序（入库行序 = 相关度
        #     降序的既有口径）。选择发生在挂载解析**之后**（v6），不可挂载
        #     的判定已被淘汰，选出的每一条都能落库。M 钳到 ≥0：直接调
        #     API 传负数时避免负切片产生截尾怪相（前端 InputNumber 已
        #     min=1）
        max_tags = max(spec.policy.max_tags, 0)
        threshold = cfg.selection_threshold
        selected = global_select(rows, max_tags=max_tags,
                                 threshold=threshold, trace=trace)
        # 5.6 选择汇总：一条日志回答"为什么只出了 N 条"——进入选择的判定
        #     数、有效目录数、保底数、补足数、最终输出数，以及三类丢弃计数
        #     （有效目录/保底口径数经 selection.selection_counts 与选择
        #     本体同源取数，不会两处漂移；汇总日志留在本模块发射——
        #     logger 归属是既有 caplog 断言的回归锚）
        valid_dirs, tops_n = selection_counts(rows, max_tags=max_tags,
                                              threshold=threshold)
        logger.info(
            "闭环全局选择完成：进入选择 %d 条 → 有效目录 %d 个、有效目录"
            "保底 %d + 补足 %d = 输出 %d 条（上限 M=%d，Z=%.2f）；丢弃："
            "门控不过 %d、挂载失败 %d、编造/越组 id %d",
            len(rows), valid_dirs, tops_n, len(selected) - tops_n,
            len(selected), max_tags, threshold, dropped_gate,
            dropped_unmountable, dropped_fabricated)
        # 6. 映射为审核前中间态：Sf 成对绑定到标签（relevance_score）；
        #    catalog 来源 tag_id 必有，候选目录直接取库。v8：confidence
        #    改为三模态融合 Sevi（与 Sf 里的 Sevi 项同口径）；v4 起分值
        #    读 strengths 各模态节的 score，applicability.reason 一并
        #    带出贯通 Cver（spec D8）。无帧档（2027-01）：Sevi 两栏
        #    （frame 项缺席，与打分段同权重）；evidence_scores 只落
        #    content/scene 两键——行键数是档位可观察差异，测试据此
        #    断言（三键=全量、两键=无帧）。v14：行序数据取自
        #    SelectionRow（sf/evidence/mount 入池即定），v4 判定原文按
        #    tag_id 查 5.4 伴册 judgments_by_tag
        produced: list[ProducedTag] = []
        for row in selected:
            it = judgments_by_tag[row.tag_id]  # 编造 id 已在打分前过滤
            candidate = by_id[row.tag_id]
            sections = it["strengths"]
            s_evi = (w_content * (sections["content"]["score"] - 1) / 4
                     + w_scene * (sections["scene"]["score"] - 1) / 4
                     + (w_frame * (sections["frame"]["score"] - 1) / 4
                        if not no_frame else 0.0))
            evidence_scores = {
                "content": sections["content"]["score"],
                "scene": sections["scene"]["score"],
            }
            if not no_frame:
                evidence_scores["frame"] = sections["frame"]["score"]
            produced.append(ProducedTag(
                origin="catalog",
                tag_id=candidate.tag_id,
                tag_name=candidate.tag_name,
                candidate_type=None,
                candidate_description=None,
                relevance_score=row.sf,
                confidence=s_evi,
                evidence=row.evidence,
                dir_id=candidate.dir_id,
                target_type=row.mount.target_type,
                target_id=row.mount.target_id,
                evidence_scores=evidence_scores,
                # v4（spec D8）：applicability.reason 随行带出，贯通 Cver
                # 核验材料（parse 层已校验非空）
                applicability_reason=it["applicability"]["reason"],
            ))
        return produced


def _visual_leg_on(cfg: ClosedRunConfig, spec: GenerationSpec) -> bool:
    """v5 视觉腿启用判据（拍板 3）：权重 > 0 且帧模态在输入档位内。

    `cfg.scorer_evi_weights[2] <= 0` → 不调用不融合（默认 (0.5,0.5,0.0)
    即视觉腿默认关）；`spec.input_modalities` 非 None 且不含 "frame" →
    档位语义是「没看过帧」，腿整体缺席（与 `_resolve_frame_parts` /
    `scorer.visual_frame_parts` 的档位门控同口径）。帧的实际可用性
    （磁盘有无帧）不在此判——无帧时腿照跑、消息退化为纯文本
    （`visual_frame_parts` 返回空 parts 的既有退化路径）。
    """
    if cfg.scorer_evi_weights[2] <= 0:
        return False
    modalities = spec.input_modalities
    return modalities is None or "frame" in modalities


def _produce_v5(spec: GenerationSpec, llm, trace: ProduceTrace | None,
                cfg: ClosedRunConfig, candidates: list,
                by_id: dict) -> list[ProducedTag]:
    """v5 臂编排（closed-scorer Phase 1+2，`cfg.scorer == "v5"` 时分发）：

    1. trace 候选入册——池不分组，batch = relevance 腿切批序（与
       `score_relevance` 内部 `_batch_splits` 同一切批，序号一致）；
    2. relevance 腿全量打分（拍板 1：批内完整性校验结构性排除编造 id，
       v5 无 dropped_fabricated 口径）→ `Srel = (score−1)/4`；
    3. 门控（设计 §5.1）：`Srel < cfg.gate_threshold` → 丢弃 +
       trace "gate" + dropped_gate 计数——与 legacy 的 Sapp 尺度门控同
       阈值语义（缺省 0.75 等价 score<4）；
    4. 过门集进证据腿：desc/dialogue 恒跑，visual 按 `_visual_leg_on`
       （拍板 3）；证据腿不 resolve（"scored" 是 relevance 腿专属）；
    5. `Sevi = fuse_sevi`（启用腿归一融合）+ `Sf = a·Semb + b·Srel +
       c·Sevi`（门控淘汰前置，存活行恒 G=1）；Evidence 从过门 relevance
       reason 正则提取（拍板 7）；content scope 直挂
       `Mount("content", asset_id)`（§5.4 Phase 1+2 单挂载，非 content
       候选 warning + 丢弃不占名额——当前池 per_dir 召回恒 content，
       global 臂才可达）；
    6. `global_select`（两臂共用的全局选择，语义与 legacy 逐字节一致）；
    7. ProducedTag 映射：Sf→relevance_score、Sevi→confidence、腿原分→
       evidence_scores（visual 启用时加键——行键数是档位可观察差异）、
       relevance reason→applicability_reason（贯通 Cver）。

    trace 终局口径：gate/kept/m_cap（"scored" 中间态被选择阶段覆盖
    回填；全量打分 → "unmentioned" 结构性不出现）。
    """
    # 1. trace 候选入册（采集点 2 的 v5 形态：recall = 召回余弦 Semb，
    #    结局留待 gate/kept/m_cap 各点 resolve 回填）
    if trace is not None:
        for batch_no, batch in enumerate(
                _batch_splits(candidates, cfg.relevance_batch)):
            trace.add_candidates([
                TraceCandidate(tag_id=c.tag_id, tag_name=c.tag_name,
                               dir_id=c.dir_id, recall=c.score,
                               batch=batch_no)
                for c in batch
            ])
    # 2. relevance 腿：全候选分批打分（返回候选序平契约判定）
    verdicts = score_relevance(llm, spec, candidates, cfg, trace)
    # 3. 门控：Srel=(score−1)/4 < 阈值 → 丢弃
    dropped_gate = 0
    passing: list[dict] = []
    for verdict in verdicts:
        s_rel = (verdict["score"] - 1) / 4
        if s_rel < cfg.gate_threshold:
            dropped_gate += 1
            if trace is not None:
                # 采集点 4（v5 形态）：门控丢弃（Srel 尺度阈值比较）
                trace.resolve(verdict["tag_id"], "gate",
                              applicability=verdict["score"])
            # v5 全量打分下 ~70% 候选判分 <4：逐条 WARNING 是 4.6k 条/131 片
            # 的噪音主流（2026-12-16 真跑实锤，淹没真实异常信号）——降
            # DEBUG；计数由片级汇总 INFO 保留，零信息损失。
            logger.debug(
                "v5 标签 %s 门控不过（relevance=%d，Srel=%.2f < 阈值 "
                "%.2f），已丢弃", verdict["tag_id"], verdict["score"],
                s_rel, cfg.gate_threshold)
            continue
        passing.append(verdict)
    # 4. 证据腿：desc/dialogue 恒跑，visual 按启用判据（空过门集 →
    #    score_evidence 空入零调用，Review Focus 4）
    visual_on = _visual_leg_on(cfg, spec)
    desc_by_tag = {v["tag_id"]: v["score"]
                   for v in score_evidence(llm, spec, passing, "desc",
                                           cfg, trace)}
    dialogue_by_tag = {v["tag_id"]: v["score"]
                       for v in score_evidence(llm, spec, passing,
                                               "dialogue", cfg, trace)}
    visual_by_tag = ({v["tag_id"]: v["score"]
                      for v in score_evidence(llm, spec, passing, "visual",
                                              cfg, trace)}
                     if visual_on else {})
    # 5. Sevi/Sf + Evidence 提取 + 挂载（content scope 直挂）
    evi_weights = {"desc": cfg.scorer_evi_weights[0],
                   "dialogue": cfg.scorer_evi_weights[1],
                   "visual": cfg.scorer_evi_weights[2]}
    a, b, c = cfg.sf_weights
    scenes_by_id = {scene.scene_id: scene
                    for scene in spec.content.content.scenes}
    rows: list[SelectionRow] = []
    verdict_by_tag: dict[str, dict] = {}
    leg_scores_by_tag: dict[str, dict[str, int]] = {}
    sevi_by_tag: dict[str, float] = {}
    dropped_unmountable = 0
    for verdict in passing:
        tag_id = verdict["tag_id"]
        candidate = by_id[tag_id]
        s_rel = (verdict["score"] - 1) / 4
        leg_scores = {"desc": desc_by_tag[tag_id],
                      "dialogue": dialogue_by_tag[tag_id]}
        if visual_on:
            leg_scores["visual"] = visual_by_tag[tag_id]
        sevi = fuse_sevi(leg_scores, evi_weights)
        sf = a * candidate.score + b * s_rel + c * sevi
        if candidate.scope != SCOPE_CONTENT:
            # Phase 1+2 只做 content scope（§5.4：场景/角色级多挂载实例
            # 归 Phase 3）；宁可丢，不挂错——与 legacy 挂载失败的丢弃
            # 口径同位（选择前淘汰、不占 M 名额）
            dropped_unmountable += 1
            if trace is not None:
                # 采集点 6（v5 形态）：非 content scope 淘汰（sf 已算出，
                # 随结局一并留痕）
                trace.resolve(tag_id, "unmountable",
                              applicability=verdict["score"], sf=sf)
            logger.warning(
                "v5 标签 %s（目录 %s，scope=%s）非 content scope，"
                "Phase 1+2 不挂载，已在全局选择前丢弃，不占输出名额",
                tag_id, candidate.dir_id, candidate.scope)
            continue
        evidence = extract_evidence(verdict["reason"], scenes_by_id)
        rows.append(SelectionRow(
            sf=sf,
            tag_id=tag_id,
            dir_id=candidate.dir_id,
            applicability=verdict["score"],
            evidence=evidence,
            mount=Mount(SCOPE_CONTENT, spec.asset_id),
        ))
        verdict_by_tag[tag_id] = verdict
        leg_scores_by_tag[tag_id] = leg_scores
        sevi_by_tag[tag_id] = sevi
    # 6. 全局选择（两臂共用本体；M 钳 ≥0 与 legacy 同口径）
    max_tags = max(spec.policy.max_tags, 0)
    threshold = cfg.selection_threshold
    selected = global_select(rows, max_tags=max_tags,
                             threshold=threshold, trace=trace)
    # 5.6 同款选择汇总（v5 变体：丢弃只有门控/挂载两类——编造 id 被完整
    # 性契约结构性排除）
    valid_dirs, tops_n = selection_counts(rows, max_tags=max_tags,
                                          threshold=threshold)
    logger.info(
        "v5 全局选择完成：进入选择 %d 条 → 有效目录 %d 个、保底 %d + 补足 "
        "%d = 输出 %d 条（上限 M=%d，Z=%.2f）；丢弃：门控不过 %d、"
        "挂载失败 %d", len(rows), valid_dirs, tops_n,
        len(selected) - tops_n, len(selected), max_tags, threshold,
        dropped_gate, dropped_unmountable)
    # 7. ProducedTag 映射
    produced: list[ProducedTag] = []
    for row in selected:
        candidate = by_id[row.tag_id]
        verdict = verdict_by_tag[row.tag_id]
        produced.append(ProducedTag(
            origin="catalog",
            tag_id=candidate.tag_id,
            tag_name=candidate.tag_name,
            candidate_type=None,
            candidate_description=None,
            relevance_score=row.sf,
            confidence=sevi_by_tag[row.tag_id],
            evidence=row.evidence,
            dir_id=candidate.dir_id,
            target_type=row.mount.target_type,
            target_id=row.mount.target_id,
            evidence_scores=dict(leg_scores_by_tag[row.tag_id]),
            # relevance 腿 reason 随行带出（贯通 Cver，parse 层已校验非空）
            applicability_reason=verdict["reason"],
        ))
    return produced


register_producer(ClosedTagProducer())
