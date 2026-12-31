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

v13 增量（2026-12 输出契约 v4）：LLM 输出
元素从嵌套 evidence 对象改为 strengths 拍平——applicability 变对象
{score, reason}（reason 必填，贯通 Cver 核验材料）、三模态节 evidence_
strength → score、evidences 数组 → 场景键控 map（sid → 证据文字，
.items() 展开挂载，未知键沿用 warning+跳过）。读点按 spec §5 映射表
逐行改道；prompt_version "3"→"4"（模板配套属 Task 2）。哈希/mock 分数
口径不变（仅形状换轨）。

v14 增量（2026-12 closed scorer Phase 1+2）：produce 按 cfg.scorer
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

v15 增量（2026-12-16 Phase 5，legacy 臂退役）：produce 恒走 v5 多腿
路径——`cfg.scorer` 双臂分发删除（字段随后在 Task 4 删除，
`ClosedRunConfig` 不再有 scorer 键），
legacy v4 单调用打分臂（目录分组/组内分批/v4 嵌套契约解析重试/
strengths 三模态融合/挂载解析前置）整段删除；prompt_version 升 "7"
（v7 文案：防重复 tag / scene_id 零填充 / 氛围类标签引场景——SCORER_*
模板三句药方）。v5 真跑已验证指标全面不劣于 legacy（R@0.8 +5.9pp
显著，ab15 复跑验收）。Task 2 同批翻转 builds_prompt=True——v5 腿在
scorer.py 内自拼 prompt，本生产器不再消费外部模板；v4 契约残留
（parse/templates/mock 模式 A）由 Task 3 逐一退役，Ccons 重评已随
Task 2 切 v5 证据腿。

v16 增量（2026-12-20 scope-unification B1a）：produce 按 target_scopes
过滤候选池——粒度解析 `effective_scopes(spec, cfg)`：cfg.target_scopes
（评测通道快照）?? spec.policy.target_scopes（生产通道）?? 全三级；
未设 = 过滤恒真（候选池逐元素不变，现状行为）。过滤点在判空之后、
拆池之前——未选中粒度的池结构性空缺（不评分、trace 不入册、漏斗
计数自然收敛），不在 trace 层二次过滤。

v17 增量（2026-12-20 scope-unification B1b，拍板 2）：全局选择收窄为
内容级——max_tags(M) 只控 content 行（global_select 输入改 content
池，保底/补足/M 截断语义不变），场景/角色行改走 selection.
select_mount_rows 逐挂载点 (target_type, target_id) 分组 sf 降序取前
`_MAX_TAGS_PER_MOUNT`（2）直接进产出（不参与全局 K 竞争，超限实例
trace 记 m_cap）；合并后整体 sf 降序（入库行序既有口径）。5.6 汇总
日志与 selection_counts 改内容级口径（文案补每挂载点上限）。无条件
生效（无 target_scopes 前置条件）——无 mount 行时 select_mount_rows
空入空出，content-only 路径行为不变（既有用例为回归门）。

v18 曾有整库直选对照臂（2026-12-20，cfg.strategy="direct" 分派
closed/direct_select）——2026-12-29 退役删除：单调用对照职能由
recall_order 直通承担（依据见归档 §3.1 直通锚与 qwen4-max 对照），
旧 direct run 的历史展示与报告说明保留（读侧）。

v19 增量（2026-12 片内并发）：`_score_mount_pools` 场景/角色**锚点级
并行**——`cfg.inner_concurrency`（settings.closed_inner_concurrency，
env TAGPLT_CLOSED_INNER_CONCURRENCY，默认 4）>1 时锚点列表经
ThreadPoolExecutor 并发打分：锚点彼此独立（键 (tag_id, target_type,
target_id) 天然不冲突），锚内 relevance→门控→证据腿次序不变；取消
ContextVar 经 contextvars.copy_context().run 传播进 worker（scheduling
同款先例），LLM client（传输锁 + 全局 inflight 信号量）与 ProduceTrace
（v19 起方法持锁）均线程安全。=1 走原串行路径零漂移；合并按锚点序
（场景全部 → 角色全部），行序/dict 内容与串行版一致。影片间并发不受
影响（generation_workers/eval_max_active_runs 原口径）。

v20 增量（2026-12-31 材料渲染方案）：各评分腿 prompt 切 system/user
消息结构（closed/scorer.py 组装，spec §9.2）——system 三段 =
SCORER_ROLE_* 角色定位段 + SCORER_STAND_* 评分标准段 + SCORER_FORMAT_*
输出要求段；user 两节 = 「# 输入数据」统一材料（closed/materials.py
渲染层，固定影片材料在前）+「# 标签列表」候选块在后；visual 腿多模态
user content 三段式 parts（材料 text、帧、候选 text）；重试后缀拼候选
块之后、system 不变。五槽模板（SCORER_TEMPLATE_TEXT）与 6 个
SCORER_GOAL_* 常量退役删除——goal 差异并入角色定位段；v7 三句药方句
随输出要求常量保留。prompt_version 升 "8"。

v21 增量（2026-12 腿间+批级并行，动机 b9f2 耗时审计：锚点内证据
腿串行是挂载池的排队浪费源）：`_score_mount_pools` 并发路径由 v19
锚点级单段式升级两段式——第一段全锚点 relevance+门控（部件A）进池，
主线程汇总过门集合；第二段 (锚点×证据腿) 批作业（部件B，
`_score_scoped_batch` 单调用链）扁平进同池；行组装（部件C，纯本地）
按锚点序在主线程完成。空过门锚点不产生 B 作业（全门控用例证据腿
零调用的红线不变）。同值保证：leg_scores 键序与 fuse_sevi 求和序
（desc→dialogue→visual）由 C 主线程按腿元组固定序组装，与串行版
逐字节一致；串行路径（inner_concurrency≤1 或单锚点）A→B×腿→C
调用序与 v19 相同。

导入即注册：`register_producer(ClosedTagProducer())` 在模块顶层执行。
分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import contextvars
import logging

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from tagplatform.services.generation.base import (
    Evidence,
    GenerationSpec,
    ProducedTag,
    register_producer,
)
from tagplatform.services.generation.trace import ProduceTrace, TraceCandidate
from tagplatform.services.generation.closed.rank_strategies import (
    RERANK_MAX_K, llm_rank_result, rank_relevance_est, rerank_model_result,
    rrf_combine, weighted_fuse)
from tagplatform.services.generation.closed.recall import (
    embed_content_texts, is_scoring_dir, recall_candidates,
    recall_candidates_per_dir)
from tagplatform.services.generation.closed.recall_strategies import (
    RecallContext, run_recall_strategies)
from tagplatform.services.generation.closed.run_config import (
    _MAX_TAGS, FUSION_WEIGHTED, RANK_INPUT_GATED, RANK_LLM_RANK,
    RANK_RECALL_ORDER, RANK_RERANK_MODEL, RANK_RELEVANCE_EST,
    RETENTION_PER_DIR, VECTOR_RECALL_TYPES,
    ClosedRunConfig, from_settings)
from tagplatform.services.generation.closed.scorer import (
    _MAX_SCORING_CHARACTERS, _batch_splits, extract_evidence, fuse_sevi,
    score_character_evidence, score_character_relevance, score_evidence,
    score_evidence_legs, score_relevance, score_scene_evidence,
    score_scene_relevance)
from tagplatform.services.generation.closed.selection import (
    SelectionRow, global_select, select_mount_rows, selection_counts,
    top_select)
from tagplatform.services.generation.closed.generate_recall import generate_recall_candidates
from tagplatform.services.tags.library import (
    DIR_ASSET,
    DIR_ONLINE,
    SCOPE_CHARACTER,
    SCOPE_CONTENT,
    SCOPE_SCENE,
    SCOPES,
)
from tagplatform.services.tags.mounting import Mount
from tagplatform.services.content.frames import encode_image, keyframe_parts, read_scene_frames
from tagplatform.settings import get_settings

logger = logging.getLogger(__name__)

# 每挂载点产出上限（scope-unification B1b，拍板 2）：场景/角色行不进
# 全局 K 竞争、不吃 M 名额，逐挂载点 (target_type, target_id) 分组
# sf 降序取前 2（超限实例 trace 记 m_cap）。
_MAX_TAGS_PER_MOUNT = 2


def _policy_max_tags(policy) -> int:
    """closed 的全局输出上限 K：未设（None，dataclass 默认）回落 _MAX_TAGS。

    GenerationPolicy.max_tags 自拍板 1 起默认 None（开放侧以 None 判别
    "未设 Top-N"），closed 侧的消费点统一经此取值——显式 0 仍合法
    （k=0 不短路召回、选择输出空），不用 `or` 以免吞掉 0。
    """
    return _MAX_TAGS if policy.max_tags is None else policy.max_tags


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


def effective_scopes(spec: GenerationSpec, cfg: ClosedRunConfig) -> frozenset[str]:
    """粒度过滤解析（scope-unification B1a）：本次生成实际参与的粒度集。

    优先级 or 链：cfg.target_scopes（评测通道——closed_config 快照非
    None 时整个 cfg 来自评测请求，粒度随快照走）?? spec.policy.
    target_scopes（生产通道）?? 全三级 SCOPES。两侧都未设 → 全三级 =
    现状行为（过滤恒真，候选池逐元素不变）。评测起跑的 meta 留痕
    （Task 4）复用本判定，粒度口径单源不漂移。
    """
    scopes = cfg.target_scopes or spec.policy.target_scopes
    return frozenset(scopes) if scopes else frozenset(SCOPES)


def _scoring_character_pool(spec: GenerationSpec) -> list:
    """角色锚点池（闭环优化 2027-01）：有名称和描述的角色取前 10。

    先滤掉缺名称或缺描述的角色再取 `_MAX_SCORING_CHARACTERS` 个，
    不足不补（池小于 10 照跑）。评测链的 GT 前 10 约束与 producer 池
    同源（eval/service.py 起跑校验与 character_report 均复用本口径）
    ——任何一侧单独改都会静默漂移（校验放行的角色 producer 不打分，
    no_output 假跌指标）。返回列表保持表序。
    """
    return [c for c in (spec.content.content.characters or [])
            if (c.name or "").strip() and (c.description or "").strip()][
        :_MAX_SCORING_CHARACTERS]


def _highlight_scene_ids(spec: GenerationSpec) -> frozenset[str] | None:
    """高光场景 id 集（闭环优化 2027-01）：None = 影片无 highlights。

    场景与高光按时间区间重叠判定（拍板：start < h.end 且 end > h.start）。
    无 highlights 数据的影片返回 None（调用方回退全场景旧口径——老
    数据兼容红线）；有 highlights 但没有任何场景与之重叠是数据异常，
    同样返回 None 回退全场景（宁多打不漏打）。
    """
    highlights = spec.content.content.highlights or []
    if not highlights:
        return None
    ids = {
        s.scene_id
        for s in spec.content.content.scenes
        if any(s.time_range.start_ms < h.time_range.end_ms
               and s.time_range.end_ms > h.time_range.start_ms
               for h in highlights)}
    return frozenset(ids) if ids else None


def _scoring_scenes(spec: GenerationSpec) -> tuple[list, str]:
    """场景锚点池与口径标签（闭环优化 2027-01）。

    优先级：eval_scene_ids（评测场景级 run 的 GT 过滤，拍板
    gt_wins——答案表优先于高光）> 高光场景（时间区间重叠）> 全场景
    （无 highlights 的影片回退旧口径）。返回 (场景列表, 口径标签)——
    口径标签供 eval meta 留痕与日志（"gt" / "highlight" / "all"）。
    """
    scenes = spec.content.content.scenes
    if spec.eval_scene_ids is not None:
        scored = [s for s in scenes
                  if s.scene_id in spec.eval_scene_ids]
        return scored, "gt"
    highlight_ids = _highlight_scene_ids(spec)
    if highlight_ids is not None:
        scored = [s for s in scenes
                  if s.scene_id in highlight_ids]
        return scored, "highlight"
    return scenes, "all"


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
    # 协议声明（Phase 5 Task 2 翻转，2026-12-16）：本生产器不自拼也不消费
    # 外部模板——各评分腿 prompt 在 scorer.py 内按 system/user 消息结构
    # 自拼（材料渲染方案 2026-12-31），spec.prompt_text 恒空串（runner
    # 装配层不再渲染 closed 模板）。
    builds_prompt = True
    # 任务口径留痕（generation_task.prompt_version，TEXT 列字符串）：
    # v8（2026-12-31 材料渲染方案）：各评分腿 prompt 切 system/user 消息
    # 结构（system = SCORER_ROLE_* 角色段 + SCORER_STAND_* 评分标准 +
    # SCORER_FORMAT_* 输出要求；user = 「# 输入数据」统一材料在前、「# 标签
    # 列表」候选块在后——closed/materials.py 渲染层），五槽模板退役删除，
    # v7 三句药方句随输出要求常量保留——git 即版本
    prompt_version = "8"

    def produce(self, spec: GenerationSpec, llm, embedder,
                trace: ProduceTrace | None = None) -> list[ProducedTag]:
        """按 spec 生成候选标签列表。

        多腿打分路径（缺省）；direct 直选分派已随 2026-12-29 退役删除。

        trace 非空时在各既有流程点顺路上报漏斗踪迹（纯旁观，不参与任何
        判定）；None 时与无参调用逐字节同行为（生产路径零行为变化红线）。
        """
        library = spec.library
        if library is None:
            raise ValueError("标签库未就绪，无法执行封闭式生成")
        cfg = _config_for_spec(spec)
        # v2 策略链分派（闭环策略化 2026-12-23）：`cfg.recall_strategies`
        # 非 None 走策略化管线；None（旧 run 重试重建 / 直构 legacy
        # config）走下方 v1 旧段——逐字节不变路径（兼容红线）。
        if cfg.recall_strategies is not None:
            return _produce_v2_entry(spec, llm, embedder, trace, cfg,
                                     library)
        # 粒度解析（scope-unification B1a）：cfg.target_scopes（评测）
        #     ?? policy.target_scopes（生产）?? 全三级；过滤施加点见 3.1。
        scopes = effective_scopes(spec, cfg)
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
                k=max(_policy_max_tags(spec.policy), 0),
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
        # 3.1 粒度过滤（scope-unification B1a）：判空**之后**过滤——
        #     粒度选择清空候选池（如 scene-only 无场景目录库）是正常
        #     空产出，不是"未导库"配置错误；未设粒度时全三级过滤恒真，
        #     池逐元素不变（现状行为红线）。by_id 取过滤后池——映射
        #     范围与下游打分池严格一致。
        candidates = [c for c in candidates if c.scope in scopes]
        by_id = {c.tag_id: c for c in candidates}
        if trace is not None:
            # 采集点 1：全局输出上限 M（策略原值；选择阶段的钳负是兜底，
            # 追踪按策略原值记录）
            trace.set_max_tags(_policy_max_tags(spec.policy))
        # 3.5 多腿打分（v15，Phase 5）：无条件走 closed/scorer v5 多腿平
        #     契约路径——relevance 全量打分 → Srel 门控 → desc/dialogue/
        #     visual 证据腿 → fuse_sevi → Sf → 全局选择（编排详见
        #     _produce_v5）。v14 起该路径经 cfg.scorer == "v5" 分发开启；
        #     Phase 5（2026-12-16）legacy v4 单调用臂整段退役，双臂分发
        #     删除（scorer 字段亦已随 Task 4 删除）。
        return _produce_v5(spec, llm, trace, cfg, candidates, by_id)


def _produce_v2_entry(spec, llm, embedder, trace: ProduceTrace | None,
                      cfg: ClosedRunConfig, library):
    """v2 召回链入口（闭环策略化 T6）：挂载供给防御 → 策略运行+组合 →
    池过滤（asset/online 来源目录剔除 + 粒度过滤，同 global 分支口径）
    → `_produce_v2` 编排。"""
    scopes = effective_scopes(spec, cfg)
    strategies = cfg.recall_strategies or ()
    # 挂载池供给防御（纵深；API 层 resolve 校验为第一道——spec §5.7）：
    # 挂载级候选只由向量召回产出，纯 LLM/全量召回会让挂载池静默空产出
    if (any(s in ("scene", "character") for s in scopes)
            and not any(s.type in VECTOR_RECALL_TYPES for s in strategies)):
        raise ValueError(
            "挂载级标签由向量召回供给：粒度含挂载级时召回策略须包含"
            "向量策略")
    ctx = RecallContext(library=library, embedder=embedder, spec=spec,
                        llm=llm, dir_ids=spec.policy.dir_ids, trace=trace)
    candidates, _tone = run_recall_strategies(
        strategies, ctx, multiplier=cfg.recall_multiplier,
        per_dir_cap=cfg.recall_per_dir_cap, batch=max(1, cfg.batch_size),
        lambda_=cfg.recall_lambda, generate_count=cfg.generate_recall_count,
        generate_min_cos=cfg.generate_recall_min_cos,
        recall_top_k=cfg.recall_top_k)
    asset_dir_ids = {d.dir_id for d in library.dirs()
                     if d.dir_type in (DIR_ASSET, DIR_ONLINE)}
    candidates = [c for c in candidates if c.dir_id not in asset_dir_ids]
    # 空候选判空在粒度过滤**之前**（同 v1 口径：粒度清空候选池是正常
    # 空产出，不是"未导库"配置错误）
    if not candidates:
        raise ValueError("候选标签为空，请先导入标签库")
    candidates = [c for c in candidates if c.scope in scopes]
    by_id = {c.tag_id: c for c in candidates}
    if trace is not None:
        trace.set_max_tags(_policy_max_tags(spec.policy))
    return _produce_v2(spec, llm, trace, cfg, candidates, by_id)


def _rerank_input_ids(rank_spec, ranking, content_pool: list) -> list[str]:
    """重排类腿输入域（统一比较式重排腿 2026-12-25）：input_domain 缺省
    gated——组合 relevance_est 时吃过门序、单独使用无门控前提=全池
    （legacy 语义逐字节）；"pool" 恒全召回池（独立于相关性估计）。"""
    if rank_spec.input_domain == RANK_INPUT_GATED and ranking is not None:
        return ranking.passed_ids
    return [c.tag_id for c in content_pool]


def _produce_v2(spec, llm, trace: ProduceTrace | None, cfg: ClosedRunConfig,
                candidates: list, by_id: dict) -> list[ProducedTag]:
    """v2 编排（闭环策略化 T6）：内容池走 ranking 策略链（relevance_est /
    llm_rank / rerank_model 网关重排——重排类腿序进 RRF 组合，2026-12-24
    起 rerank_model 三腿可组合），挂载池走 `_score_mount_pools`（v1/v2 共用
    打分段），保留策略（global=纯 top-M / per_dir=有效目录保底）作用于
    归一化分数。

    - 组合（spec §5.6）：RRF(Sf 序前 50 × 重排前 20，k=cfg.rrf_k) 归一分
      改写行分——行覆盖 RRF 全键（rerank 输入 ⊆ 过门序），过门序 50 名外
      的行被淘汰；
    - 仅 llm_rank（spec §5.5 拍板 5）：无门控前提，rank 分建行
      （applicability=0、evidence 取重排 reason、Sevi=0）；
    - trace 终局口径：gate/kept/m_cap（与 v1 同款；内容池候选单批入册
      batch=0——组合池不保向量切批序）。
    """
    content_pool = [c for c in candidates if c.scope == SCOPE_CONTENT]
    scene_pool = [c for c in candidates if c.scope == SCOPE_SCENE]
    character_pool = [c for c in candidates if c.scope == SCOPE_CHARACTER]
    scenes_by_id = {scene.scene_id: scene
                    for scene in spec.content.content.scenes}
    evi_weights = {"desc": cfg.scorer_evi_weights[0],
                   "dialogue": cfg.scorer_evi_weights[1],
                   "visual": cfg.scorer_evi_weights[2]}
    visual_on = _visual_leg_on(cfg, spec)
    if trace is not None:
        trace.add_candidates([
            TraceCandidate(tag_id=c.tag_id, tag_name=c.tag_name,
                           dir_id=c.dir_id, recall=c.score, batch=0)
            for c in content_pool])
    rank_specs = {s.type: s for s in (cfg.ranking_strategies or ())}
    rank_types = set(rank_specs)
    verdict_by_key: dict[tuple[str, str, str], dict] = {}
    leg_scores_by_key: dict[tuple[str, str, str], dict[str, int]] = {}
    leg_reasons_by_key: dict[tuple[str, str, str], dict[str, str]] = {}
    sevi_by_key: dict[tuple[str, str, str], float] = {}
    content_rows: list[SelectionRow] = []
    ranking = None
    if RANK_RELEVANCE_EST in rank_types:
        ranking = rank_relevance_est(spec, llm, cfg, content_pool, by_id,
                                     trace)
    rerank_ids: list[str] | None = None
    rerank_reasons: dict[str, str] = {}
    rerank_model_ids: list[str] | None = None
    rerank_model_scores: dict[str, float] = {}
    if RANK_LLM_RANK in rank_types:
        lr = rank_specs[RANK_LLM_RANK]
        input_ids = _rerank_input_ids(lr, ranking, content_pool)
        rerank_ids, rerank_reasons = llm_rank_result(
            spec, llm, input_ids, by_id, k_cap=lr.top_k,
            criterion=lr.criterion, input_domain=lr.input_domain, trace=trace)
    if RANK_RERANK_MODEL in rank_types:
        # rerank_model 腿：输入域与 llm_rank 同语义（input_domain 缺省
        # gated=过门者、单独使用=全池）；全量分进 trace（rerank_model
        # 目录），序截前 20 进 RRF（与 llm_rank 同口径）
        input_ids = _rerank_input_ids(rank_specs[RANK_RERANK_MODEL],
                                      ranking, content_pool)
        rerank_model_ids, rerank_model_scores = rerank_model_result(
            spec, input_ids, by_id, model=cfg.rank_rerank_model, trace=trace)
    extra_orders: list[list[str]] = []
    if rerank_ids is not None:
        extra_orders.append(rerank_ids[:RERANK_MAX_K])
    if rerank_model_ids is not None:
        extra_orders.append(rerank_model_ids[:RERANK_MAX_K])
    if RANK_RECALL_ORDER in rank_types:
        # 召回序直通（2026-12-28 对照臂；2026-12-29 名次分口径）：池序建
        # 行、sf=召回池名次分 (k−rank)/k（1 基名次、末名 0 分，k=池大小
        # ——与 llm_recall 名次分同式）：单调降保池序落盘（nDCG/Spearman
        # 读池序=响应序），k50 池 top-10 名次分 ≥0.8 全过 θ（θ 列=无阈直
        # 取口径）；零排序腿调用（单调用对照）。建行配套（verdict/legs/
        # sevi）模式同下方无 relevance_est 路径。
        k = len(content_pool)
        for idx, cand in enumerate(content_pool):
            key = (cand.tag_id, SCOPE_CONTENT, "")
            content_rows.append(SelectionRow(
                sf=(k - idx - 1) / k, tag_id=cand.tag_id, dir_id=cand.dir_id,
                applicability=0, evidence=[],
                mount=Mount(SCOPE_CONTENT, spec.asset_id)))
            verdict_by_key[key] = {"tag_id": cand.tag_id, "score": 0,
                                   "reason": ""}
            leg_scores_by_key[key] = {}
            sevi_by_key[key] = 0.0
    elif ranking is not None and not extra_orders:
        # 仅相关性估计：Sf 原样（>0.5 保底语义属 per_dir 保留策略）
        content_rows = list(ranking.rows)
        verdict_by_key = ranking.verdict_by_key
        sevi_by_key = ranking.sevi_by_key
        leg_scores_by_key = ranking.leg_scores_by_key
        leg_reasons_by_key = ranking.leg_reasons_by_key
    elif ranking is not None:
        if (cfg.ranking_fusion is not None
                and cfg.ranking_fusion.type == FUSION_WEIGHTED):
            # 加权融合（weighted fusion 2026-12-26）：行集不变（无 RRF
            # 淘汰口径——规则 b：未进重排序的行保持 Sf 原样），行分 =
            # Σ w_i·s_i（Sf 主分槽位 + llm_rank 名次分 + rerank_model
            # 网关连续分；权重表 config 层已收口）
            fused = weighted_fuse(
                cfg.ranking_fusion.weights or {},
                {row.tag_id: row.sf for row in ranking.rows},
                llm_order=rerank_ids,
                rerank_scores=rerank_model_scores or None)
            content_rows = [replace(row, sf=fused[row.tag_id])
                            for row in ranking.rows]
            content_rows.sort(key=lambda row: -row.sf)
        else:
            # 组合：RRF([过门序前50] + 重排类腿序前20...) 归一分改写行分
            rrf = rrf_combine([ranking.passed_ids[:50]] + extra_orders,
                              k=cfg.rrf_k)
            # 被 RRF 淘汰的过门行（Sf 序 50 名外且未被重排救回）显式收敛为
            # m_cap 终态——否则停留 relevance 腿预填的 "scored" 中间态，破
            # 漏斗不变量（终评 I2：snapshot 须收敛到 kept/m_cap/gate）
            for row in ranking.rows:
                if row.tag_id not in rrf and trace is not None:
                    trace.resolve(row.tag_id, "m_cap",
                                  applicability=row.applicability, sf=row.sf,
                                  target_type=row.target_type,
                                  target_id=row.target_id)
            content_rows = [replace(row, sf=rrf[row.tag_id])
                            for row in ranking.rows if row.tag_id in rrf]
            content_rows.sort(key=lambda row: -row.sf)
        verdict_by_key = ranking.verdict_by_key
        sevi_by_key = ranking.sevi_by_key
        leg_scores_by_key = ranking.leg_scores_by_key
        leg_reasons_by_key = ranking.leg_reasons_by_key
    else:
        # 无 relevance_est：重排类腿序融合建行（单腿退化原序；多腿 RRF）——
        # rank 分建行（applicability=0、evidence 取重排 reason（llm_rank
        # 有）/空（rerank_model）、Sevi=0）
        if len(extra_orders) == 1:
            combined = extra_orders[0]
        else:
            rrf_extra = rrf_combine(extra_orders, k=cfg.rrf_k)
            combined = sorted(rrf_extra, key=lambda tid: -rrf_extra[tid])
        k = max(len(combined), 1)
        for i, tid in enumerate(combined, start=1):
            cand = by_id[tid]
            reason = rerank_reasons.get(tid, "")
            key = (tid, SCOPE_CONTENT, "")
            content_rows.append(SelectionRow(
                sf=(k - i) / k,
                tag_id=tid,
                dir_id=cand.dir_id,
                applicability=0,
                evidence=extract_evidence(reason, scenes_by_id),
                mount=Mount(SCOPE_CONTENT, spec.asset_id),
            ))
            verdict_by_key[key] = {"tag_id": tid, "score": 0,
                                   "reason": reason}
            leg_scores_by_key[key] = {}
            sevi_by_key[key] = 0.0
    # 挂载池（v1/v2 共用打分段）
    (mount_rows, mount_verdicts, mount_sevi, mount_legs,
     mount_reasons, _dropped) = _score_mount_pools(
         spec, llm, trace, cfg, scene_pool, character_pool, by_id,
         scenes_by_id, evi_weights, visual_on)
    verdict_by_key.update(mount_verdicts)
    sevi_by_key.update(mount_sevi)
    leg_scores_by_key.update(mount_legs)
    leg_reasons_by_key.update(mount_reasons)
    # 保留策略（分数域统一 [0,1]）
    max_tags = max(_policy_max_tags(spec.policy), 0)
    if cfg.retention == RETENTION_PER_DIR:
        content_selected = global_select(content_rows, max_tags=max_tags,
                                         threshold=cfg.selection_threshold,
                                         trace=trace)
    else:
        content_selected = top_select(content_rows, max_tags=max_tags,
                                      trace=trace)
    mount_selected = select_mount_rows(mount_rows, cap=_MAX_TAGS_PER_MOUNT,
                                       trace=trace)
    selected = sorted(content_selected + mount_selected,
                      key=lambda row: -row.sf)
    logger.info(
        "v2 选择完成：内容行 %d 条 → 内容输出 %d 条（保留=%s，M=%d），"
        "挂载行 %d 条（每挂载点 ≤%d）",
        len(content_rows), len(content_selected), cfg.retention, max_tags,
        len(mount_selected), _MAX_TAGS_PER_MOUNT)
    return _rows_to_produced(selected, by_id, verdict_by_key, sevi_by_key,
                             leg_scores_by_key, leg_reasons_by_key,
                             scenes_by_id)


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
    """v5 编排（closed-scorer Phase 1+2 落地，Phase 5 起唯一路径——
    v14 经 `cfg.scorer == "v5"` 分发开启，v15 分发删除后恒走）：

    1. trace 候选入册——Phase 3 起按池×锚点复合键入册（content 池
       batch = relevance 腿切批序，与 `score_relevance` 内部
       `_batch_splits` 同一切批；scene/character 池按锚点序 batch=0
       ——池内候选对单锚点整体一批）；
    2. 候选按 candidate.scope 分三池（Phase 3）：content 池冻结原路径
       逐字节不变（回归底线）；scene 池逐场景遍历、character 池按
       角色表序前 10 遍历（拍板 5），各池内 relevance 腿打分 →
       Srel=(score−1)/4；
    3. 门控（设计 §5.1，拍板 1 三级一致）：`Srel < cfg.gate_threshold`
       → 丢弃 + trace "gate" + dropped_gate 计数；
    4. 过门集进证据腿：content/scene 两池 desc/dialogue 恒跑、visual
       按 `_visual_leg_on`（拍板 3）；character 池只 desc/dialogue
       （§6.2 角色级无视觉腿）；证据腿不 resolve（"scored" 是
       relevance 腿专属）；
    5. `Sevi = fuse_sevi`（启用腿归一融合）+ `Sf = a·Semb + b·Srel +
       c·Sevi`（三级同式；门控淘汰前置，存活行恒 G=1）；挂载点按池
       定：content → `Mount("content", asset_id)`；scene →
       `Mount("scene", scene_id)`（证据空时兜底挂载场景时间段 +
       reason，拍板 7）；character → `Mount("character",
       character_id)`（Evidence 从过门 relevance reason 正则提取——
       角色级出场场景材料天然携带场景行）；
    6. 全局选择（B1b 起内容级 + 挂载点级两段，拍板 2）：content 行走
       `global_select`（两臂共用的全局选择，保底/补足/M 截断语义与
       legacy 逐字节一致；实例键 (tag_id, target_type, target_id)——
       同标签多实例各占名额独立竞争，拍板 3）；场景/角色行走
       `select_mount_rows` 逐挂载点收窄（每挂载点 ≤2，不参与全局 K
       竞争、不吃 M 名额）；合并后整体 sf 降序；
    7. ProducedTag 映射：Sf→relevance_score、Sevi→confidence、腿原分→
       evidence_scores（visual 启用时加键——行键数是档位可观察差异）、
       relevance reason→applicability_reason（贯通 Cver）。

    trace 终局口径：gate/kept/m_cap（"scored" 中间态被选择阶段覆盖
    回填；全量打分 → "unmentioned" 结构性不出现；Phase 3 多实例按
    复合键互不覆盖）。
    """
    # ---- Phase 3 分池：按 candidate.scope 拆三池（表序保持） ----
    content_pool = [c for c in candidates if c.scope == SCOPE_CONTENT]
    scene_pool = [c for c in candidates if c.scope == SCOPE_SCENE]
    character_pool = [c for c in candidates if c.scope == SCOPE_CHARACTER]
    scenes = spec.content.content.scenes
    characters = _scoring_character_pool(spec)
    # 场景锚点池（闭环优化 2027-01）：评测 GT 过滤 > 高光场景 > 全场景
    # （无 highlights 回退——老数据兼容红线）；口径标签随打分日志留痕
    scored_scenes, scene_scope_note = _scoring_scenes(spec)
    scenes_by_id = {scene.scene_id: scene for scene in scenes}
    if trace is not None:
        # 1. content 池候选入册（原路径冻结：batch = 切批序）
        for batch_no, batch in enumerate(
                _batch_splits(content_pool, cfg.relevance_batch)):
            trace.add_candidates([
                TraceCandidate(tag_id=c.tag_id, tag_name=c.tag_name,
                               dir_id=c.dir_id, recall=c.score,
                               batch=batch_no)
                for c in batch
            ])
        # scene/character 池按锚点 × 候选入册（复合键 (tag_id, 目标)——
        # 同标签多实例多行；锚点序 = 遍历序；锚点 = scored_scenes——
        # eval_scene_ids 过滤后非 GT 场景不入册）
        for scene in scored_scenes:
            if scene_pool:
                for c in scene_pool:
                    trace.add_candidates([TraceCandidate(
                        tag_id=c.tag_id, tag_name=c.tag_name,
                        dir_id=c.dir_id, recall=c.score, batch=0,
                        target_type=SCOPE_SCENE,
                        target_id=scene.scene_id)])
        for character in characters:
            if character_pool:
                for c in character_pool:
                    trace.add_candidates([TraceCandidate(
                        tag_id=c.tag_id, tag_name=c.tag_name,
                        dir_id=c.dir_id, recall=c.score, batch=0,
                        target_type=SCOPE_CHARACTER,
                        target_id=character.character_id)])
    # 2. content 池 relevance 腿（原路径冻结）
    verdicts = score_relevance(llm, spec, content_pool, cfg, trace)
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
    #    score_evidence_legs 空入零调用，Review Focus 4）；三腿经
    #    score_evidence_legs 腿间+批级扁平化并行（2027-01 拍板），总
    #    在飞数 ≤ cfg.inner_concurrency
    visual_on = _visual_leg_on(cfg, spec)
    legs = ["desc", "dialogue"] + (["visual"] if visual_on else [])
    evi_by_leg = score_evidence_legs(llm, spec, passing, legs, cfg, trace)
    desc_verdicts = evi_by_leg.get("desc", [])
    dialogue_verdicts = evi_by_leg.get("dialogue", [])
    visual_verdicts = evi_by_leg.get("visual", [])
    desc_by_tag = {v["tag_id"]: v["score"] for v in desc_verdicts}
    dialogue_by_tag = {v["tag_id"]: v["score"] for v in dialogue_verdicts}
    visual_by_tag = {v["tag_id"]: v["score"] for v in visual_verdicts}
    reasons = {
        "desc": {v["tag_id"]: v["reason"] for v in desc_verdicts},
        "dialogue": {v["tag_id"]: v["reason"] for v in dialogue_verdicts},
        "visual": {v["tag_id"]: v["reason"] for v in visual_verdicts},
    }
    # 5. Sevi/Sf + Evidence 提取 + 挂载（content scope 直挂）
    evi_weights = {"desc": cfg.scorer_evi_weights[0],
                   "dialogue": cfg.scorer_evi_weights[1],
                   "visual": cfg.scorer_evi_weights[2]}
    a, b, c = cfg.sf_weights
    rows: list[SelectionRow] = []
    verdict_by_key: dict[tuple[str, str, str], dict] = {}
    leg_scores_by_key: dict[tuple[str, str, str], dict[str, int]] = {}
    leg_reasons_by_key: dict[tuple[str, str, str], dict[str, str]] = {}
    sevi_by_key: dict[tuple[str, str, str], float] = {}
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
        evidence = extract_evidence(verdict["reason"], scenes_by_id)
        key = (tag_id, SCOPE_CONTENT, "")
        rows.append(SelectionRow(
            sf=sf,
            tag_id=tag_id,
            dir_id=candidate.dir_id,
            applicability=verdict["score"],
            evidence=evidence,
            mount=Mount(SCOPE_CONTENT, spec.asset_id),
        ))
        verdict_by_key[key] = verdict
        leg_scores_by_key[key] = leg_scores
        leg_reasons_by_key[key] = {
            leg: reason_by_tag[tag_id]
            for leg, reason_by_tag in reasons.items()
            if leg in leg_scores
        }
        sevi_by_key[key] = sevi
    # ---- Phase 3：场景/角色池打分（闭环策略化 T6 纯搬出至
    #      _score_mount_pools——v1/v2 编排共用；语义零变化，存量用例
    #      为回归锚） ----
    (mount_rows, mount_verdicts, mount_sevi, mount_legs,
     mount_reasons, mount_dropped) = _score_mount_pools(
         spec, llm, trace, cfg, scene_pool, character_pool, by_id,
         scenes_by_id, evi_weights, visual_on)
    rows.extend(mount_rows)
    verdict_by_key.update(mount_verdicts)
    sevi_by_key.update(mount_sevi)
    leg_scores_by_key.update(mount_legs)
    leg_reasons_by_key.update(mount_reasons)
    dropped_gate += mount_dropped
    # 6. 全局选择（两臂共用本体；M 钳 ≥0 与 legacy 同口径）——B1b 起
    #    M 收窄为内容级（拍板 2）：content 行走 global_select（保底/
    #    补足/M 截断语义不变），场景/角色行走 select_mount_rows 逐挂载
    #    点收窄（每挂载点 ≤ _MAX_TAGS_PER_MOUNT），不参与全局 K 竞争
    max_tags = max(_policy_max_tags(spec.policy), 0)
    threshold = cfg.selection_threshold
    content_rows = [r for r in rows if r.target_type == SCOPE_CONTENT]
    mount_rows = [r for r in rows if r.target_type != SCOPE_CONTENT]
    content_selected = global_select(content_rows, max_tags=max_tags,
                                     threshold=threshold, trace=trace)
    mount_selected = select_mount_rows(mount_rows, cap=_MAX_TAGS_PER_MOUNT,
                                       trace=trace)
    # 产出合并后整体按 Sf 降序（入库行序 = 相关度降序的既有口径，v5 起
    # 如此；global_select/select_mount_rows 各自的输出序已按 sf 降序，
    # 合并后重排保持同款口径）
    selected = sorted(content_selected + mount_selected,
                      key=lambda row: -row.sf)
    # 5.6 同款选择汇总（v5 变体：丢弃只有门控一类——编造 id 被完整性
    # 契约结构性排除；Phase 3 三池合流后 unmountable 语义消失）。
    # B1b 口径：保底/补足/进入选择只算内容行（保底计划只算内容目录，
    # mount 行不吃 M 名额），日志文案补每挂载点上限
    valid_dirs, tops_n = selection_counts(content_rows, max_tags=max_tags,
                                          threshold=threshold)
    logger.info(
        "v5 全局选择完成：内容级进入选择 %d 条 → 有效目录 %d 个、保底 %d "
        "+ 补足 %d = 内容输出 %d 条（上限 M=%d 只控内容级，Z=%.2f），场景"
        "/角色挂载行 %d 条（每挂载点 ≤%d）；丢弃：门控不过 %d",
        len(content_rows), valid_dirs, tops_n,
        len(content_selected) - tops_n, len(content_selected), max_tags,
        threshold, len(mount_selected), _MAX_TAGS_PER_MOUNT, dropped_gate)
    # 7. ProducedTag 映射（闭环策略化 T6 纯搬出至 _rows_to_produced）
    return _rows_to_produced(selected, by_id, verdict_by_key, sevi_by_key,
                             leg_scores_by_key, leg_reasons_by_key,
                             scenes_by_id)


def _score_mount_pools(spec, llm, trace: ProduceTrace | None,
                       cfg: ClosedRunConfig, scene_pool: list,
                       character_pool: list, by_id: dict,
                       scenes_by_id: dict, evi_weights: dict,
                       visual_on: bool,
                       ) -> tuple[list, dict, dict, dict, dict, int]:
    """场景/角色池打分（v1 `_produce_v5` 场景/角色段逐字节搬出——
    闭环策略化 T6：v1/v2 编排共用；v19 起锚点级并行、v20 起锚点内
    证据腿腿间+批级并行，见模块头）。

    返回 (mount_rows, verdict_by_key, sevi_by_key, leg_scores_by_key,
    leg_reasons_by_key, dropped_gate)：rows 为场景/角色 SelectionRow
    （sf 降序**不保证**——
    调用方合并后统一重排）；dict 键 = (tag_id, target_type, target_id)；
    dropped_gate 为门控丢弃增量（调用方累加）。v19/v20：锚点（场景/
    角色）彼此独立，并发时经 ThreadPoolExecutor 两段式调度，产出按
    锚点序合并——与串行版同序同值。
    """
    scenes = spec.content.content.scenes
    characters = _scoring_character_pool(spec)
    scored_scenes, scene_scope_note = _scoring_scenes(spec)
    a, b, c = cfg.sf_weights
    # ---- 两池批参数（v19 外提为 worker 闭包共享的只读量；批参数是
    # 含 tag_id 的 dict 列表——_verdict_tag_dirs 契约） ----
    scene_on = bool(scene_pool and scenes)
    character_on = bool(character_pool and characters)
    scene_batch_dicts = ([{"tag_id": c.tag_id} for c in scene_pool]
                         if scene_on else [])
    character_batch_dicts = ([{"tag_id": c.tag_id} for c in character_pool]
                             if character_on else [])
    if scene_on:
        logger.info(
            "v5 场景级打分启动：场景 %d 个（口径=%s）× 候选 %d 个",
            len(scored_scenes), scene_scope_note, len(scene_pool))
    if character_on:
        logger.info(
            "v5 角色级打分启动：角色 %d 个（名称+描述齐全取前 %d）× 候选 %d 个",
            len(characters), _MAX_SCORING_CHARACTERS, len(character_pool))

    # ---- 单锚点三部件（v21 腿间+批级并行）：A = relevance 批调用 +
    # 门控过滤（trace.resolve 留在作业现场，同键末次为准——与 v19
    # worker 内上报同语义）；B = 单证据腿一次批调用链；C = 纯本地
    # 行组装。A/B 进线程池，C 主线程 ----

    def _gate_passing(relevance_fn, anchor, batch_dicts, scope, target_id,
                      label):
        """部件A：单锚点 relevance 批调用 + 门控过滤（v19 锚点 worker
        首段原样拆出）。返回 (过门 verdict 列表, 门控丢弃数)。"""
        verdicts = relevance_fn(llm, spec, anchor, batch_dicts, cfg, trace)
        passing: list[dict] = []
        dropped = 0
        for verdict in verdicts:
            s_rel = (verdict["score"] - 1) / 4
            if s_rel < cfg.gate_threshold:
                dropped += 1
                if trace is not None:
                    trace.resolve(
                        verdict["tag_id"], "gate",
                        applicability=verdict["score"],
                        target_type=scope,
                        target_id=target_id)
                logger.debug(
                    "v5 标签 %s %s %s 门控不过（relevance=%d）",
                    verdict["tag_id"], label, target_id,
                    verdict["score"])
                continue
            passing.append(verdict)
        return passing, dropped

    def _score_leg(evidence_fn, anchor, passing, leg):
        """部件B：单锚点单证据腿（`_score_scoped_batch` 单调用链）。
        返回 ({tag_id: 腿分}, {tag_id: 腿 reason})——腿分供 fuse_sevi
        求和、reason 供部件C 腿级留痕（主干腿级 reason 贯通）。"""
        verdicts = evidence_fn(llm, spec, anchor, passing, leg,
                               cfg, trace)
        return ({v["tag_id"]: v["score"] for v in verdicts},
                {v["tag_id"]: v["reason"] for v in verdicts})

    def _assemble_anchor(passing, legs, dropped, scope, target_id,
                         fallback_scene):
        """部件C：纯本地组装（无 LLM 调用）。legs 为 [(腿名, (腿分
        dict, 腿 reason dict))]，键序 = leg_scores 插入序 = fuse_sevi
        求和序（desc→dialogue→visual，与串行版一致）；fallback_scene
        仅场景锚点传 scene 对象（拍板 7 空证据兜底），角色锚点传
        None（无兜底）。返回锚点六元组（行/判定/sevi/腿分/腿 reason/
        丢弃数——sevi 在腿分前，与调用点解包同序）。"""
        anchor_rows: list[SelectionRow] = []
        anchor_verdicts: dict[tuple[str, str, str], dict] = {}
        anchor_leg_scores: dict[tuple[str, str, str], dict[str, int]] = {}
        anchor_leg_reasons: dict[tuple[str, str, str], dict[str, str]] = {}
        anchor_sevis: dict[tuple[str, str, str], float] = {}
        for verdict in passing:
            tag_id = verdict["tag_id"]
            candidate = by_id[tag_id]
            s_rel = (verdict["score"] - 1) / 4
            leg_scores = {leg: scores[tag_id] for leg, (scores, _r) in legs}
            sevi = fuse_sevi(leg_scores, evi_weights)
            sf = a * candidate.score + b * s_rel + c * sevi
            evidence = extract_evidence(verdict["reason"], scenes_by_id)
            if not evidence and fallback_scene is not None:
                # 拍板 7：场景级空证据兜底为挂载场景（时间段 = 该
                # 场景 start_ms/end_ms，description = reason）
                evidence = [Evidence(
                    scene_id=fallback_scene.scene_id,
                    start_ms=fallback_scene.time_range.start_ms,
                    end_ms=fallback_scene.time_range.end_ms,
                    description=verdict["reason"])]
            key = (tag_id, scope, target_id)
            anchor_rows.append(SelectionRow(
                sf=sf,
                tag_id=tag_id,
                dir_id=candidate.dir_id,
                applicability=verdict["score"],
                evidence=evidence,
                mount=Mount(scope, target_id),
                target_type=scope,
                target_id=target_id,
            ))
            anchor_verdicts[key] = verdict
            anchor_leg_scores[key] = leg_scores
            anchor_leg_reasons[key] = {
                leg: reasons[tag_id]
                for leg, (_s, reasons) in legs
            }
            anchor_sevis[key] = sevi
        return (anchor_rows, anchor_verdicts, anchor_sevis,
                anchor_leg_scores, anchor_leg_reasons, dropped)

    def _score_anchor(anchor):
        """串行/单锚点路径：单锚点 A→B×腿→C 一体执行——调用序与
        v19 锚点 worker 逐字节一致（relevance→门控→desc→dialogue→
        (visual)→组装）。"""
        (relevance_fn, evidence_fn, obj, batch_dicts, scope, target_id,
         label, legs_spec, fallback) = anchor
        passing, dropped = _gate_passing(relevance_fn, obj, batch_dicts,
                                         scope, target_id, label)
        if not passing:
            return _assemble_anchor([], [], dropped, scope, target_id,
                                    fallback)
        legs = [(leg, _score_leg(evidence_fn, obj, passing, leg))
                for leg in legs_spec]
        return _assemble_anchor(passing, legs, dropped, scope, target_id,
                                fallback)

    # ---- 锚点清单（v19 场景全部在前、角色在后；v21 起描述统一为九
    # 元组：(relevance_fn, evidence_fn, 锚点对象, 批参数, scope,
    # target_id, 日志标签, 腿元组, 兜底场景)） ----
    scene_legs = (("desc", "dialogue", "visual") if visual_on
                  else ("desc", "dialogue"))
    anchors: list[tuple] = []
    if scene_on:
        anchors.extend(
            (score_scene_relevance, score_scene_evidence, scene,
             scene_batch_dicts, SCOPE_SCENE, scene.scene_id, "场景",
             scene_legs, scene)
            for scene in scored_scenes)
    if character_on:
        anchors.extend(
            (score_character_relevance, score_character_evidence,
             character, character_batch_dicts, SCOPE_CHARACTER,
             character.character_id, "角色", ("desc", "dialogue"), None)
            for character in characters)
    rows: list[SelectionRow] = []
    verdict_by_key: dict[tuple[str, str, str], dict] = {}
    leg_scores_by_key: dict[tuple[str, str, str], dict[str, int]] = {}
    leg_reasons_by_key: dict[tuple[str, str, str], dict[str, str]] = {}
    sevi_by_key: dict[tuple[str, str, str], float] = {}
    dropped_gate = 0
    if not anchors:
        return (rows, verdict_by_key, sevi_by_key, leg_scores_by_key,
                leg_reasons_by_key, dropped_gate)
    # ---- 执行（v19/v21）：inner_concurrency ≤1 或单锚点走串行路径
    # （调用序与 v19 锚点 worker 逐字节同口径）；否则线程池两段式。
    # 取消 ContextVar 经逐 job copy_context() 传播（Context.run 禁止
    # 同一 context 对象跨线程复用——每 job 独立拷贝，scheduling.py
    # 同款先例） ----
    if cfg.inner_concurrency <= 1 or len(anchors) == 1:
        results = [_score_anchor(anchor) for anchor in anchors]
    else:
        # 第一段：全锚点 A（relevance+门控）进池（空过门锚点照跑
        # A，B/C 才跳过）；主线程汇总过门集合
        with ThreadPoolExecutor(
                max_workers=cfg.inner_concurrency) as pool:
            a_futures = [
                pool.submit(contextvars.copy_context().run,
                            _gate_passing, relevance_fn, obj,
                            batch_dicts, scope, target_id, label)
                for (relevance_fn, _ef, obj, batch_dicts, scope,
                     target_id, label, _legs, _fb) in anchors]
            try:
                a_results = [future.result() for future in a_futures]
            except BaseException:
                # 首异常按锚点序重抛（串行同款口径）；未启动作业取消，
                # 在途作业随取消信号尽快退出
                for future in a_futures:
                    future.cancel()
                raise
            # 第二段：(锚点×腿) B 扁平进同池——空过门锚点无 B 作业
            # （全门控用例证据腿零调用的红线不变）
            b_specs: list[tuple] = []
            for ai, (anchor, gated) in enumerate(
                    zip(anchors, a_results)):
                passing, _dropped = gated
                if not passing:
                    continue
                (_rf, evidence_fn, obj, _bd, _sc, _tid, _lb,
                 legs_spec, _fb) = anchor
                for leg in legs_spec:
                    b_specs.append((ai, leg, evidence_fn, obj, passing))
            leg_out: dict[tuple[int, str], dict] = {}
            if b_specs:
                b_futures = [
                    pool.submit(contextvars.copy_context().run,
                                _score_leg, evidence_fn, obj, passing,
                                leg)
                    for (ai, leg, evidence_fn, obj, passing) in b_specs]
                try:
                    b_out = [future.result() for future in b_futures]
                except BaseException:
                    for future in b_futures:
                        future.cancel()
                    raise
                leg_out = {(spec[0], spec[1]): out
                           for spec, out in zip(b_specs, b_out)}
        # 第三段：C 主线程按锚点序组装（纯本地；legs 按腿元组固定
        # 序取值——键序/求和序与串行版一致）
        results = []
        for ai, (anchor, gated) in enumerate(zip(anchors, a_results)):
            passing, dropped = gated
            (_rf, _ef, _obj, _bd, scope, target_id, _lb, legs_spec,
             fallback) = anchor
            if not passing:
                results.append(_assemble_anchor(
                    [], [], dropped, scope, target_id, fallback))
                continue
            legs = [(leg, leg_out[(ai, leg)]) for leg in legs_spec]
            results.append(_assemble_anchor(
                passing, legs, dropped, scope, target_id, fallback))
    for (anchor_rows, anchor_verdicts, anchor_sevis, anchor_leg_scores,
         anchor_leg_reasons, anchor_dropped) in results:
        rows.extend(anchor_rows)
        verdict_by_key.update(anchor_verdicts)
        sevi_by_key.update(anchor_sevis)
        leg_scores_by_key.update(anchor_leg_scores)
        leg_reasons_by_key.update(anchor_leg_reasons)
        dropped_gate += anchor_dropped
    return (rows, verdict_by_key, sevi_by_key, leg_scores_by_key,
            leg_reasons_by_key, dropped_gate)


def _aggregate_evidence(
    row: SelectionRow,
    verdict: dict,
    leg_reasons: dict[str, str] | None,
    scenes_by_id: dict[str, object],
) -> list[Evidence]:
    """Merge scene references from relevance and evidence dimensions.

    SelectionRow keeps evidence extracted from the relevance reason (or the
    scene-mount fallback). Evidence-leg reasons can reference additional
    scenes, so aggregate them before ProducedTag reaches review-detail
    persistence. Existing evidence wins for a repeated scene to preserve the
    original order and description.
    """
    evidence_by_scene = {evidence.scene_id: evidence for evidence in row.evidence}
    reasons = [verdict.get("reason", ""), *(leg_reasons or {}).values()]
    for reason in reasons:
        for evidence in extract_evidence(reason, scenes_by_id):
            evidence_by_scene.setdefault(evidence.scene_id, evidence)
    return list(evidence_by_scene.values())


def _rows_to_produced(selected: list[SelectionRow], by_id: dict,
                      verdict_by_key: dict, sevi_by_key: dict,
                      leg_scores_by_key: dict,
                      leg_reasons_by_key: dict,
                      scenes_by_id: dict[str, object]) -> list[ProducedTag]:
    """ProducedTag 映射（v1 `_produce_v5` 第 7 段搬出——闭环策略化
    T6：v1/v2 编排共用）。Sf→relevance_score、Sevi→confidence、
    腿原分→evidence_scores、relevance reason→applicability_reason
    （贯通 Cver）；evidence 汇总相关性 reason 与证据腿 reason 的场景。"""
    produced: list[ProducedTag] = []
    for row in selected:
        candidate = by_id[row.tag_id]
        key = (row.tag_id, row.target_type, row.target_id)
        verdict = verdict_by_key[key]
        evidence = _aggregate_evidence(
            row, verdict, leg_reasons_by_key.get(key), scenes_by_id)
        produced.append(ProducedTag(
            origin="catalog",
            tag_id=row.tag_id,
            tag_name=getattr(candidate, "tag_name", ""),
            candidate_type=None,
            candidate_description=None,
            relevance_score=row.sf,
            confidence=sevi_by_key[key],
            evidence=evidence,
            dir_id=row.dir_id,
            target_type=row.mount.target_type,
            target_id=row.mount.target_id,
            evidence_scores=dict(leg_scores_by_key[key]),
            semantic_similarity_score=candidate.score,
            content_relevance_score=verdict["score"],
            content_relevance_reason=verdict["reason"],
            evidence_sufficiency_score=sevi_by_key[key],
            evidence_reasons=leg_reasons_by_key.get(key),
            # relevance 腿 reason 随行带出（贯通 Cver，parse 层已校验非空）
            applicability_reason=verdict["reason"],
            generation_reason=verdict["reason"],
        ))
    return produced


register_producer(ClosedTagProducer())
