"""闭环、开放与联网搜索评测的 admin 用例。

评测从显式 xlsx 文件加载标签库，结果落盘。闭环与联网搜索读取 GT，
开放评测直接从数据集根目录选片。

- `get_dataset_root`     当前生效数据集根（override ?? .env 默认）
- `set_dataset_root`     设置数据集根（目录存在 + 扫描出数据集才生效）
- `list_datasets`        可评数据集列表（数据集=gt 文件，零库依赖——
                         交集口径已随「gt 非必选」退役）
- `list_dataset_movies`  数据集 usable 影片清单（选片列表）
- `create_eval_run`      起跑（错误映射集中处：三路径输入 422 → 未知
                         dataset 404 → 校验失败 400 → busy 409）
- `list_eval_runs`       历史 run 摘要（磁盘扫描）
- `get_eval_run`         run 进度详情（注册表优先、磁盘兜底）
- `cancel_eval_run`      请求取消（幂等 {ok}）
- `delete_eval_run`      删除终态 run（活跃 409 / 不存在 404）
- `get_run_report`       报告 JSON（缺失/截断 404，不 500）
- `get_run_file`         产物下载（白名单五件套）
- `get_run_movies`       run 逐片摘要（badcase 视图主表，θ 门可拆）
- `get_run_movie_detail` 单片明细（摘要行展开懒加载三表）
- `get_run_movie_raw_file` 单片 LLM 原始输出下载（llm_raw/{tt}.json，
                         三重守卫 404；不进 raw_results、不进 API 载荷）
- `get_run_scenes`       run 场景摘要（badcase 场景视图主表，Phase 3b
                         ——逐场景四指标行 θ 档可拆；仅场景级 run，
                         content run 400「该 run 不是场景级评测」）
- `get_run_scene_detail` 场景明细（场景元信息现读 meta.dataset.root 的
                         content.json + top/misses/out_of_space/场景过滤
                         trace；lost_at 按 (tag_id, "scene", scene_id)
                         复合键归因）
- `get_run_characters`   run 角色摘要（badcase 角色视图主表，character-
                         closed-eval Task 5——逐角色四指标行 θ 档可拆；
                         仅角色级 run，content/scene run 400「该 run 不是
                         角色级评测」）
- `get_run_character_detail` 角色明细（角色元信息现读 meta.dataset.root
                         的 content.json + top/misses/out_of_space/角色
                         过滤 trace；lost_at 按 (tag_id, "character",
                         character_id) 复合键归因）
- `get_closed_config_defaults` 起跑配置缺省值（17 键 flat，与起跑解析
                         同源 resolve_eval_config，closed-run-config
                         Task 5；scorer 组两键——臂选择键 Phase 5 退役）
- `get_run_config`       run 起跑生效配置回读（meta.config 原样；老 run/
                         缺失/截断/非 dict → null 不 500，Task 5）

开放评测（open-eval Task 6，读侧走 settings.open_eval_output_root）：

- `set_open_dataset_root` 设置开放评测的目录覆盖
- `list_open_movies`     扫描生效根或指定根中的影片
- `create_open_run`      开放评测起跑（422 → 400 → busy 409，busy 含
                         全形态合计 cap——detail 带活跃 run_id）
- `list_open_runs`       开放评测历史行（磁盘扫描 + 摘要五键，None 安全）
- `get_open_run`         开放评测 run 进度详情（注册表优先、磁盘兜底）
- `cancel_open_run`      请求取消（幂等 {ok}）
- `delete_open_run`      删除终态 run（活跃 409 / 不存在 404）
- `get_open_run_report`  开放评测报告 JSON（缺失/截断 404，不 500）
- `get_open_run_file`    开放评测产物下载（白名单五件套）
- `get_open_movie_diagnostics` 单片诊断（生产审计 + 评审原始响应）

联网搜索评测（produce 统计型，无评审链路；读侧走
settings.websearch_eval_output_root）：

- `list_websearch_datasets`   联网评测可评数据集列表（只收联网格式真值
                            movieId,dirName,tagName——与闭环列表同形
                            不同源，互不可见）
- `list_websearch_dataset_movies` 联网数据集 usable 影片清单（选片列表）
- `create_websearch_run`    联网搜索评测起跑（404 → 400 → busy 409，
                           busy 含全形态合计 cap——detail 带活跃 run_id）
- `list_websearch_runs`     联网搜索评测历史行（磁盘扫描 + 指标三键
                           precision/recall/f1，None 安全）
- `get_websearch_run`      联网搜索评测 run 进度详情（注册表优先、磁盘
                           兜底）
- `cancel_websearch_run`    请求取消（幂等 {ok}）
- `delete_websearch_run`    删除终态 run（活跃 409 / 不存在 404）
- `get_websearch_run_report` 联网搜索评测报告 JSON（缺失/截断 404，
                           旧 schema 410 停用，不 500）
- `get_websearch_run_file`  联网搜索评测产物下载（白名单五件套）

run_id 守卫（`_run_dir` / `_open_run_dir` / `_websearch_run_dir` 路径
越界防拼接）、读侧容错（非原子写序窗口不 500）随逻辑下沉本层原样
保留。联网搜索的目录管理（dataset-root）复用闭环；数据集列表与影片
清单走联网格式扫描（services.eval.dataset 的 scan_websearch_datasets
口径，只收 movieId,dirName,tagName 真值）。
"""

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Sequence

from fastapi import HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.eval.closed_ranking import (
    DEFAULT_K_P,
    DEFAULT_KS,
    DEFAULT_N,
    DEFAULT_NS,
    DEFAULT_THETA_P,
    DEFAULT_THETA_R,
    DEFAULT_THETAS,
)
from tagplatform.services.eval.character_report import (
    character_detail,
    character_summaries,
)
from tagplatform.services.eval.dataset import (
    _gt_path,
    character_movie_entries,
    gt_scope,
    movie_entries,
    scan_character_datasets,
    scan_datasets,
    scan_scene_datasets,
    scan_websearch_datasets,
    scene_movie_entries,
    websearch_movie_entries,
)
from tagplatform.services.eval.movie_breakdown import breakdown_movie, summarize_movies
from tagplatform.services.eval.open_report import OPEN_REPORT_SCHEMA_VERSION
from tagplatform.services.eval.scene_report import (
    MOUNT_THETAS,
    scene_detail,
    scene_summaries,
)
from tagplatform.services.generation.open import OPEN_PIPELINE_VERSION
from tagplatform.services.eval.open_service import (
    DEFAULT_CONCURRENCY as OPEN_DEFAULT_CONCURRENCY,
    EvalValidationError as OpenEvalValidationError,
    RunActiveError as OpenRunActiveError,
    RunBusyError as OpenRunBusyError,
)
from tagplatform.services.eval.websearch_report import (
    WEBSEARCH_REPORT_SCHEMA_VERSION,
)
from tagplatform.services.eval.websearch_service import (
    DEFAULT_CONCURRENCY as WEBSEARCH_DEFAULT_CONCURRENCY,
    EvalValidationError as WebSearchEvalValidationError,
    RunActiveError as WebSearchRunActiveError,
    RunBusyError as WebSearchRunBusyError,
)
from tagplatform.services.eval.service import (
    _TT_FILENAME_RE,  # 管线追踪 Task 4：llm_raw 文件名白名单（单一常量定义源）
    DEFAULT_CONCURRENCY,
    EvalValidationError,
    RunActiveError,
    RunBusyError,
)
from tagplatform.schemas.generation import OpenGenerationBatch
from tagplatform.services.generation.base import GenerationPolicy
from tagplatform.services.generation.closed.run_config import (
    _weights_str,  # 权重三元组 → 归一化最短十进制串（defaults 端点同款格式）
    resolve_eval_config,
)
from tagplatform.services.tags.library import TagLibrary
from tagplatform.services.tags.library_xlsx import library_from_xlsx
from tagplatform.settings import Settings

# files 端点白名单（plan 钉死五件套）：report.json 有专用 /report 端点、
# 不在白名单——报告结构化读走 JSON 端点，文件端点只供下载原始产物
_FILE_WHITELIST = ("report.md", "metrics.csv", "raw_results.json",
                   "meta.json", "progress.jsonl")


# ---------------------------------------------------------------- 响应模型


class DatasetRootOut(BaseModel):
    """当前生效根与是否 .env 默认（重启后 override 消失 → 回落默认）。"""

    root: str
    is_default: bool


class DatasetInfoOut(BaseModel):
    """数据集视图（usable_movies 输出为**数量**——服务层是清单，列表页只要
    计数，选片清单走 /movies 端点；数据集=gt 文件零库依赖，交集口径已
    退役）。

    scope/n_scenes（scene-closed-eval Phase 3a）：gt 形制——"content" 闭环
    三列（缺省值，老调用方不识新键不受影响）/ "scene" 场景四列；n_scenes
    为 Σ 每片场景数，内容级数据集恒 None。
    n_characters（character-closed-eval Task 5）：角色级数据集的 Σ 每片
    角色数（spec §5.1），其余形制恒 None。"""

    id: str
    gt_path: str
    n_movies: int
    n_tags: int
    usable_movies: int
    scope: str = "content"
    n_scenes: int | None = None
    n_characters: int | None = None


class MovieRefOut(BaseModel):
    """影片引用（前端选片列表条目）。"""

    tt: str
    title: str


class RunCreatedOut(BaseModel):
    """起跑受理：仅 run_id（进度经 GET /runs/{run_id} 轮询）。"""

    run_id: str


class ClosedConfigDefaultsOut(BaseModel):
    """评测起跑配置缺省值（v2 策略化，闭环策略化 T7）：策略清单/retention/
    rrf_k 缺省=质量档（拍板 9，与起跑解析同源 resolve_eval_config）；
    v1 的 recall_mode/generate_recall 两键随策略清单退役；scorer 组两键
    （臂选择键 Phase 5 退役，v5 恒走）；顶层 strategy 缺省 pipeline；
    enabled=False（D1：不回落 settings 开关）；各组权重为归一化最短
    十进制串（"0.2,0.5,0.3" 款式）；inner_concurrency 为片内并发旋钮
    （producer 锚点池 + confidence 标签池共用，ranking 组同源）。"""

    recall_strategies: list[dict]
    multiplier: int
    per_dir_cap: int
    batch_size: int
    frame_budget: int
    ranking_strategies: list[str]
    retention: str
    rrf_k: int
    max_tags: int
    selection_threshold: float
    sf_weights: str
    gate_threshold: float
    enabled: bool
    weights: str
    variance_tolerance: float
    fusion_j: float
    relevance_batch: int
    scorer_evi_weights: str
    strategy: str
    inner_concurrency: int


class RunConfigOut(BaseModel):
    """run 起跑生效配置回读（meta.config 原样）：起跑一次定格的三分组
    生效值全集（覆盖 + 回落）；老 run / meta 缺失 / 截断 / config 非 dict
    → None（读侧容错，不 500）。input_modality 为 meta 顶层消融档位留痕
    透出（起跑摘要补档位），老 run 无键 → None。llm_model（闭环策略化
    T7）为 meta.llm_model 透出（起跑摘要补模型名），无键/非 str → None。"""

    config: dict | None
    input_modality: str | None = None
    llm_model: str | None = None


class LibraryFilesOut(BaseModel):
    """数据集根下顶层标签库 xlsx 枚举（闭环策略化 T7）：files 为基名
    （排序、不递归），root 为解析后的生效根。"""

    root: str
    files: list[str]


class RunStateOut(BaseModel):
    """run 进度快照（服务层 RunState 形；磁盘兜底行的 done/total/failed
    允许缺省——损坏 meta 不该把详情端点打成 500）。finished_at 终态时刻，
    运行中/老 run → None。"""

    run_id: str
    status: str
    done: int | None = None
    total: int | None = None
    failed: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None


class OpenRunStateOut(RunStateOut):
    request_progress: dict | None = None


class RunSummaryOut(BaseModel):
    """历史行（history()）：记录行五指标 = 固定口径（报告重设计
    2026-12-01，schema v2 版本门直取固定格，取格回退整套退役）——
    P@10(θ0.2) / R@10(θ0.8)（带 n_valid）/ P@10(N=3) / R@10(N=3)=交集/10
    （固k）/ nDCG@10 三档(0.2,0.8)；旧 schema 报告或运行中（report 未落
    盘）→ 全 None 宁缺勿假。finished_at 终态时刻（meta 终态写盘带出，
    老 run 无 → None）。

    input_modality（消融档位留痕，2027-01）：plot / plot_dialogue /
    plot_dialogue_frame；老 run 无该键 → None（「暂无」）。

    strategy（打标策略，整库直选对照臂 2026-12-20）：pipeline（多腿打分）/
    direct（整库直选），取 meta.config 的顶层留痕（run_config.meta_config
    写出）；字段引入前的 run——meta 无 config 键、config 不是字典或其中
    没有 strategy——一律 None（「暂无」，不替旧 run 补写缺省值）。

    evaluation_scope/p2/r2/ndcg2/hit2（scene-closed-eval Phase 3a）：场景级
    run（schema 3 报告）行带粒度自描述与场景四指标（θ0.8/K2 主格直取，
    history() 透传——list_eval_runs 无需额外组装），内容五键恒 None（粒度
    二形不混排）。evaluation_scope 取 report 侧键优先、meta 兜底（修复波
    M-1：运行中 run 未落 report.json，粒度自描述改由 meta.evaluation_scope
    带出，历史列表不误显内容级）——新 content run 带 "content"（前端
    scopeTag 同显内容级），老 run 无键 → None；p2/r2/ndcg2/hit2 只随
    schema 3 场景报告出现，内容 run / 老 run 恒 None（pydantic 默认值，
    老调用方/前端零影响）。"""

    run_id: str
    dataset_id: str | None = None
    status: str
    done: int | None = None
    total: int | None = None
    failed: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None
    input_modality: str | None = None
    strategy: str | None = None
    p10: float | None = None
    r10: float | None = None
    r10_n_valid: int | None = None
    p10_n3: float | None = None
    r10_n3: float | None = None
    ndcg10_graded: float | None = None
    evaluation_scope: str | None = None
    p2: float | None = None
    r2: float | None = None
    ndcg2: float | None = None
    hit2: float | None = None


class OpenRunSummaryOut(BaseModel):
    """开放评测历史行（OpenEvalService.history()）：基础行字段与闭环同形；
    摘要五键（pass_rate / new_pass / hit_pass / new_ratio / three_high）
    由 open_report._read_open_summary 读 report.json 出（报告缺失/截断 →
    对应键 None 宁缺勿假，None 安全）。闭环侧的 θ/排序指标不在开放口径
    内，不设字段。"""

    source_run_id: str | None = None
    has_review_snapshot: bool | None = None
    run_id: str
    dataset_id: str | None = None
    status: str
    done: int | None = None
    total: int | None = None
    failed: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None
    pass_rate: float | None = None
    new_pass: float | None = None
    hit_pass: float | None = None
    new_ratio: float | None = None
    three_high: float | None = None


class WebSearchRunSummaryOut(BaseModel):
    """联网搜索评测历史行（WebSearchEvalService.history()）：基础行字段
    与闭环/开放同形；指标三键（precision / recall / f1——列表级宏平均）
    由 websearch_report._read_websearch_summary 读 report.json 出（报告
    缺失/截断/旧 schema → 对应键 None 宁缺勿假，None 安全）。闭环侧的
    θ/排序指标与开放侧的评审指标都不在联网搜索口径内，不设字段。"""

    run_id: str
    dataset_id: str | None = None
    status: str
    done: int | None = None
    total: int | None = None
    failed: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None
    precision: float | None = None
    recall: float | None = None
    f1: float | None = None


class FunnelCountsOut(BaseModel):
    """漏斗十键计数（读侧由 trace 候选/批次行纯派生，与
    movie_breakdown.funnel_counts 同数，全 int）：n_recall 召回在册、
    n_mentioned 给过适用度、n_kept/n_gate/n_unmountable/n_m_cap 为四类
    结局的分流计数（unmentioned 不单设键，= n_recall − 其余四类）、
    n_fabricated 编造条数、n_batches 批次数、parse_retries 重试批次数、
    max_tags 全局输出上限 M。trace 缺失（老 run）→ 整体 None「暂无」
    （None≠0），消费方（badcase 前端）按 null 渲染说明文案。"""

    n_recall: int
    n_mentioned: int
    n_kept: int
    n_gate: int
    n_unmountable: int
    n_m_cap: int
    n_fabricated: int
    n_batches: int
    parse_retries: int
    max_tags: int


class MovieSummaryRowOut(BaseModel):
    """单片摘要行（badcase 视图主表行）：五指标 float | None（None=算不出，
    前端「暂无」——θ-空相关集/无交集/失败片/全零分级增益）；n_produced 为
    原始产出条数含空间外；n_relevant 为 gt∩库 ≥θ2 计数（失败片也照数）；
    funnel 为漏斗十键计数（FunnelCountsOut）或 None——raw 行无 trace
    （老 run）→ None「暂无」（None≠0），键恒在。行序由服务层给出：失败
    置顶 → p_at_k 升序 → null 垫底 → 同分按 tt。scene_scope 为场景池
    口径（gt=GT 场景过滤 / highlight=高光过滤 / all=无高光回退全场景——
    闭环优化 2027-01）：raw 行条件键，老 run/失败片无键 → None
    「暂无」，不参与排序。"""

    tt: str
    title: str | None = None
    ok: bool | None = None
    error: str | None = None
    spearman: float | None = None
    p_at_k: float | None = None
    r_at_k: float | None = None
    p_n_at_k: float | None = None
    r_n_at_k: float | None = None
    ndcg_at_k: float | None = None
    elapsed_ms: int | None = None
    n_produced: int
    n_relevant: int
    funnel: FunnelCountsOut | None = None
    scene_scope: str | None = None


class MovieSummaryOut(BaseModel):
    """单片摘要包层（报告重设计 2026-12-01 门参化）：theta1/theta2/k/n 为
    实际取值（query 参数或常量缺省 0.2/0.8/10/3，与记录行同源）；
    thetas/ks/ns 回传常量档（前端选择器的选项源）。前端表头按这些键拼
    字面量（P@{k}(θ{theta1}) / R@{k}(θ{theta2}) / P@{k}(N{n}) / nDCG@{k}）。"""

    theta1: float
    theta2: float
    k: int
    n: int
    thetas: list[float]
    ks: list[int]
    ns: list[int]
    rows: list[MovieSummaryRowOut]


class EvidenceItemOut(BaseModel):
    """单条证据（EvidenceCard 展示四字段 + 可选 url）：scene_id/时间段/
    描述——锚定到统一内容 JSON 的场景区间（Phase 3 前端 EvidenceCard
    直接消费的形状）。"""

    scene_id: str
    start_ms: int
    end_ms: int
    description: str
    url: str | None = None


class ProducedTagOut(BaseModel):
    """计分清单条目（GT 空间内、按 -sf 序）：双 hit 门——hit_theta1 =
    gt_score 非 None 且 ≥ theta1（P@K(θ1) 命中）、hit_n = ∈名次窗
    top-n·k（P@K(N) 命中）；tag_name 沿用产出原文（misses 才做库回填）。
    Phase 3 实例维度（target_type/target_id/evidence）随代表行透出
    （同标签多实例的最高 sf 代表）；instances 全实例明细见
    MovieDetailOut.instances。"""

    tag_id: str
    tag_name: str | None = None
    sf: float | None = None
    confidence: float | None = None
    evidence_count: int | None = None
    gt_score: float | None = None
    hit_theta1: bool
    hit_n: bool
    target_type: str = "content"
    target_id: str | None = None
    evidence: list[EvidenceItemOut] = Field(default_factory=list)


class InstanceTagOut(BaseModel):
    """全实例明细行（Phase 3 拍板 6：明细层保留全实例不去重）——
    produced 原始行（含空间内/外），带实例维度与证据列表。"""

    tag_id: str | None = None
    tag_name: str | None = None
    sf: float | None = None
    target_type: str = "content"
    target_id: str | None = None
    evidence: list[EvidenceItemOut] = Field(default_factory=list)
    in_gt_space: bool = False


class OutOfSpaceTagOut(BaseModel):
    """空间外产出条目：不在本批 GT 空间（不计分只列名，不占 P@K 的坑）。"""

    tag_id: str
    tag_name: str | None = None
    sf: float | None = None


class TraceCandidateOut(BaseModel):
    """召回候选追踪行（ProduceTrace.snapshot 形原样透传，服务端序=召回
    序）：身份/目录/召回分/批次序入册定死；结局三字段 resolve 回填——
    unmentioned 候选的 applicability/sf 双 None（「未提及」无显式上报
    点）。消费方（前端踪迹表）按 outcome 五值枚举渲染。Phase 3 多实例：
    target_type/target_id 实例维度（老快照行缺两键 → 缺省 content 形态
    ——pydantic 缺省回填，消费方零特判）。"""

    tag_id: str
    tag_name: str | None = None
    dir_id: str
    dir_path: str | None = None
    recall: float | None = None
    batch: int | None = None
    target_type: str = "content"
    target_id: str | None = None
    outcome: str
    applicability: int | None = None
    sf: float | None = None


class TraceBatchOut(BaseModel):
    """批次追踪行（解析成功一批记一次）：parse_retried=首败重试成功；
    原始输出不在此行（只存 llm_raw 文件、走专用下载端点，不进 API
    载荷）。"""

    dir_id: str
    batch: int
    n: int
    parse_retried: bool


class StageUsageOut(BaseModel):
    """单阶段 token 用量：calls 调用次数、prompt/completion tokens 累加。"""

    calls: int
    prompt_tokens: int
    completion_tokens: int


class StageTimingOut(BaseModel):
    """单阶段 LLM 调用耗时：total/min/max 毫秒累加/极值。延迟取
    LLMResponse.latency_ms（含排队与重试退避的客户端端到端口径）；
    latency 缺失的调用（测试替身/旧客户端）不计数。"""

    calls: int
    total_ms: int
    min_ms: int
    max_ms: int


class MovieTraceOut(BaseModel):
    """单片管线追踪包层（raw 行 "trace" 键的 API 透出口）：counts=漏斗
    十键（funnel_counts 同数）；candidates 服务端序=召回序；batches 批次
    序；fabricated 按判定出现次序累积不去重；max_tags 全局输出上限 M
    （counts.max_tags 同值冗余透出——服务层组装形状如此）。stage_usage
    为四阶段 token 用量（recall/relevance/evidence/confidence；旧 run
    trace 无该键 → {}，消费方按缺阶段=零处理）。老 run/失败
    片 → 整体 None「暂无」（None≠0），消费方按 null 渲染说明文案。"""

    counts: FunnelCountsOut
    candidates: list[TraceCandidateOut]
    batches: list[TraceBatchOut]
    fabricated: list[str]
    max_tags: int
    stage_usage: dict[str, StageUsageOut] = {}
    stage_timing: dict[str, StageTimingOut] = {}


class MissTagOut(BaseModel):
    """漏检条目：**相关 ∧ 不在系统 top-K**（报告重设计语义变更，原=相关
    未产出）——一表双标记：miss_theta2（gt∩库 ≥θ2 ∧ ∉top-K）、miss_n
    （∈名次窗 top-n·k ∧ ∉top-K），任一命中即入表；按 gt 分降序；tag_name
    从当前标签库回填（库缺该标签 → None）；lost_at 为丢失环节
    （kept_below_k / unrecalled / gate / unmountable / m_cap /
    unmentioned）或 None——trace 缺失（老 run）「暂无」与 kept-却-未产出
    的不自洽防御同走 None（None≠0，没数据 ≠ 没召回），消费方按 null 显示
    「暂无」。"""

    tag_id: str
    tag_name: str | None = None
    gt_score: float
    miss_theta2: bool
    miss_n: bool
    lost_at: str | None = None


class MovieDetailOut(BaseModel):
    """单片明细（摘要行展开懒加载）：produced/out_of_space/misses 三表；
    失败片三表全空、error 原样；theta1/theta2/k/n 与摘要包层同源（明细侧
    双 hit/misses 分类用全部门参）；trace 为管线追踪包层
    （MovieTraceOut）或 None——成功片且 raw 行带 trace 才组装，老 run/
    失败片 → None（「暂无」，None≠0），键恒在。Phase 3：instances 为
    全实例明细（拍板 6 明细层不去重；老 run 无该表 → 空）。"""

    tt: str
    title: str | None = None
    ok: bool | None = None
    error: str | None = None
    elapsed_ms: int | None = None
    theta1: float
    theta2: float
    k: int
    n: int
    produced: list[ProducedTagOut]
    out_of_space: list[OutOfSpaceTagOut]
    misses: list[MissTagOut]
    instances: list[InstanceTagOut] = Field(default_factory=list)
    trace: MovieTraceOut | None = None


class SceneSummaryRowOut(BaseModel):
    """场景摘要行（badcase 场景视图主表行，spec §5.2/§6.4）：四指标
    float | None——θ-空相关集 / 无交集 / 失败片 → None（None=算不出，
    前端「暂无」，与逐片摘要行同纪律）；hit_at_k bool | None（该 θ 下
    至少命中一个 ≥θ 标签）；n_produced 为该场景挂载产出条数（含空间外）；
    n_relevant 为场景 gt∩库 ≥θ 计数（失败片也照数）。行序由服务层给出：
    失败置顶 → p_at_k 升序 → null 垫底 → tt/scene_id 字典序。"""

    tt: str
    title: str | None = None
    scene_id: str
    ok: bool | None = None
    n_produced: int
    n_relevant: int
    p_at_k: float | None = None
    r_at_k: float | None = None
    ndcg_at_k: float | None = None
    hit_at_k: bool | None = None
    elapsed_ms: int | None = None


class SceneSummaryOut(BaseModel):
    """场景摘要包层（spec §5.2，恰三键）：theta/k 为实际取值（query 或
    缺省主格 MOUNT_PRIMARY_THETA/K = 0.8/2）。"""

    theta: float
    k: int
    rows: list[SceneSummaryRowOut]


class SceneInfoOut(BaseModel):
    """场景元信息（meta.dataset.root 现读 content.json，裁决 1）：时间
    区间与描述——证据锚定的统一内容 JSON 场景区间；root 缺失/读不了/
    场景不在 content → 整体 None（None≠0「暂无」，元信息失败不弄挂端点）。"""

    scene_id: str
    start_ms: int
    end_ms: int
    description: str


class SceneTopTagOut(BaseModel):
    """场景 Top-K 产出行（spec §6.5 产出表）：rank 1 起；gt_score 为场景
    级 GT 原分（本场景 gt 无该标签 → None——gt_space 计分资格不等于本
    场景相关，占坑不命中）；hit = gt_score ≥ θ 门；evidence 随产出实例
    原样透出。"""

    rank: int
    tag_id: str
    tag_name: str | None = None
    sf: float | None = None
    gt_score: float | None = None
    hit: bool
    evidence: list[EvidenceItemOut] = Field(default_factory=list)


class SceneMissTagOut(BaseModel):
    """场景漏检行（spec §6.5 漏检表）：≥θ 相关 ∧ 不在系统 top-K（R@K
    语义的漏检面）；lost_at 为丢失环节——outcome 按 (tag_id, "scene",
    scene_id) 复合键归因（同标签跨场景结局互不串扰：他场景 kept 不掩护
    本场景 unrecalled），语义同 movie_breakdown._lost_at（kept_below_k /
    unrecalled / gate / unmountable / m_cap / unmentioned）或 None——
    trace 缺失（老 run）「暂无」，消费方按 null 显示。"""

    tag_id: str
    tag_name: str | None = None
    gt_score: float
    lost_at: str | None = None


class SceneTraceOut(BaseModel):
    """场景过滤后的候选踪迹（spec §5.3 第 5 项）：candidates 为该场景
    挂载（target_type=="scene" ∧ target_id==scene_id）的候选行（服务端
    序=召回序）；counts 为过滤子集的漏斗十键（funnel_counts 同数——
    n_recall/n_kept/... 为场景级口径；n_batches/parse_retries/max_tags
    沿用影片级上下文，批次与编造不挂场景维度）。trace 缺失（老 run/
    失败片）→ 整体 None「暂无」（None≠0）。"""

    counts: FunnelCountsOut
    candidates: list[TraceCandidateOut]


class SceneDetailOut(BaseModel):
    """场景明细（badcase 场景视图抽屉懒加载，spec §5.3/§6.5）：scene 元
    信息 + top/misses/out_of_space 三表 + 场景过滤 trace；失败片三表全
    空、error 原样、trace=None（scene 元信息照常——数据集元信息与 run
    成败无关）；theta/k 为实际取值（缺省主格 0.8/2）。"""

    tt: str
    title: str | None = None
    ok: bool | None = None
    error: str | None = None
    elapsed_ms: int | None = None
    theta: float
    k: int
    scene: SceneInfoOut | None = None
    top: list[SceneTopTagOut]
    misses: list[SceneMissTagOut]
    out_of_space: list[OutOfSpaceTagOut]
    trace: SceneTraceOut | None = None


class CharacterSummaryRowOut(BaseModel):
    """角色摘要行（badcase 角色视图主表行，spec §5.2）：四指标
    float | None——θ-空相关集 / 无交集 / 失败片 → None（None=算不出，
    前端「暂无」，与场景摘要行同纪律）；hit_at_k bool | None（该 θ 下
    至少命中一个 ≥θ 标签）；n_produced 为该角色挂载产出条数（含空间外）；
    n_relevant 为角色 gt∩库 ≥θ 计数（失败片也照数）。行序由服务层给出：
    失败置顶 → p_at_k 升序 → null 垫底 → tt/character_id 字典序。
    character_name 为角色名通道（spec §5.2 裁决列——编排层自 content.json
    构建，缺 → None；character_id 之后、ok 之前上屏）。"""

    tt: str
    title: str | None = None
    character_id: str
    character_name: str | None = None
    ok: bool | None = None
    n_produced: int
    n_relevant: int
    p_at_k: float | None = None
    r_at_k: float | None = None
    ndcg_at_k: float | None = None
    hit_at_k: bool | None = None
    elapsed_ms: int | None = None


class CharacterSummaryOut(BaseModel):
    """角色摘要包层（spec §5.2，恰三键）：theta/k 为实际取值（query 或
    缺省主格 MOUNT_PRIMARY_THETA/K = 0.8/2）。"""

    theta: float
    k: int
    rows: list[CharacterSummaryRowOut]


class CharacterInfoOut(BaseModel):
    """角色元信息（meta.dataset.root 现读 content.json，spec §5.3）：
    character_id/名称/描述三键——场景四键（区间+描述）换角色三键；root
    缺失/读不了/角色不在 content → 整体 None（None≠0「暂无」，元信息
    失败不弄挂端点）。"""

    character_id: str
    name: str | None = None
    description: str | None = None


class CharacterTopTagOut(BaseModel):
    """角色 Top-K 产出行（spec §5.3 产出表）：rank 1 起；gt_score 为本
    角色 GT 原分（本角色 gt 无该标签 → None——资格域资格 ≠ 本角色相关，
    占坑不命中）；hit = gt_score ≥ θ 门；evidence 随产出实例原样透出。"""

    rank: int
    tag_id: str
    tag_name: str | None = None
    sf: float | None = None
    gt_score: float | None = None
    hit: bool
    evidence: list[EvidenceItemOut] = Field(default_factory=list)


class CharacterMissTagOut(BaseModel):
    """角色漏检行（spec §5.3 漏检表）：≥θ 相关 ∧ 不在系统 top-K（R@K
    语义的漏检面）；lost_at 为丢失环节——outcome 按 (tag_id, "character",
    character_id) 复合键归因（同标签跨角色结局互不串扰：他角色 kept 不
    掩护本角色 unrecalled/m_cap），语义同 movie_breakdown._lost_at
    （kept_below_k / unrecalled / gate / unmountable / m_cap / unmentioned）
    或 None——trace 缺失（老 run）「暂无」，消费方按 null 显示。"""

    tag_id: str
    tag_name: str | None = None
    gt_score: float
    lost_at: str | None = None


class CharacterTraceOut(BaseModel):
    """角色过滤后的候选踪迹（spec §5.3 第 5 项）：candidates 为该角色挂载
    （target_type=="character" ∧ target_id==character_id）的候选行（服务端
    序=召回序）；counts 为过滤子集的漏斗十键（funnel_counts 同数——
    n_recall/n_kept/... 为角色级口径；n_batches/parse_retries/max_tags
    沿用影片级上下文，批次与编造不挂角色维度）。trace 缺失（老 run/
    失败片）→ 整体 None「暂无」（None≠0）。"""

    counts: FunnelCountsOut
    candidates: list[TraceCandidateOut]


class CharacterDetailOut(BaseModel):
    """角色明细（badcase 角色视图抽屉懒加载，spec §5.3）：角色元信息
    （character_id/name/description）+ top/misses/out_of_space 三表 + 角色
    过滤 trace；失败片三表全空、error 原样、trace=None（角色元信息照常
    ——数据集元信息与 run 成败无关）；theta/k 为实际取值（缺省主格
    0.8/2）。"""

    tt: str
    title: str | None = None
    ok: bool | None = None
    error: str | None = None
    elapsed_ms: int | None = None
    theta: float
    k: int
    character: CharacterInfoOut | None = None
    top: list[CharacterTopTagOut]
    misses: list[CharacterMissTagOut]
    out_of_space: list[OutOfSpaceTagOut]
    trace: CharacterTraceOut | None = None


# ---------------------------------------------------------------- 内部装配

logger = logging.getLogger(__name__)

# run 自带库的进程内缓存（评测指标落盘 2026-12-20）：key = (xlsx_path, md5)
# ——读侧按 run meta 记录的库装载，服务重启不丢（下次读 meta 重装）。
_RUN_LIBRARY_CACHE: dict[tuple[str, str], TagLibrary] = {}


def _run_library(settings: Settings, run_id: str) -> TagLibrary | None:
    """run 自带库：meta.library.xlsx_path 装载（(path, md5) 缓存）。

    评测读侧口径源——替代进程内 current_library 快照（重启即丢）与
    DB 库兜底（评测禁读 DB）：每个 run 永远对它起跑时记录的那套库。
    meta 缺字段 / 文件缺失 / 解析失败 → None + warning（读侧容错，
    相关集按空口径，不 500）。"""
    run_dir = _run_dir(settings, run_id)
    if run_dir is None:
        return None
    try:
        meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
        library_info = meta.get("library") or {}
        xlsx_path = library_info.get("xlsx_path")
        if not isinstance(xlsx_path, str) or not xlsx_path:
            return None
        key = (xlsx_path, str(library_info.get("xlsx_md5") or ""))
        cached = _RUN_LIBRARY_CACHE.get(key)
        if cached is not None:
            return cached
        library = _load_eval_library(xlsx_path)
        _RUN_LIBRARY_CACHE[key] = library
        return library
    except (OSError, ValueError) as exc:
        logger.warning("run %s 自带库装载失败，按空库口径：%s", run_id, exc)
        return None


def _read_breakdown(settings: Settings, run_id: str,
                    theta1: float, theta2: float, k: int, n: int) -> dict | None:
    """读侧直读 breakdown.json（评测指标落盘 2026-12-20）：终态 run 的
    逐片摘要在收尾时按 run 自己的库冻结落盘，命中即直读不再现算。
    文件缺失/损坏/门参与请求不符（防御——门参现为全局固定档）→ None
    落回现算路径。"""
    run_dir = _run_dir(settings, run_id)
    if run_dir is None:
        return None
    path = run_dir / "breakdown.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("run %s breakdown.json 读取失败，落回现算：%s",
                       run_id, exc)
        return None
    if not isinstance(payload, dict):
        return None
    if (payload.get("theta1"), payload.get("theta2"), payload.get("k"),
            payload.get("n")) != (theta1, theta2, k, n):
        logger.warning("run %s breakdown.json 门参不符，落回现算", run_id)
        return None
    return payload


def _resolve_dataset_root(service, dataset_root: str | None) -> str:
    if dataset_root:
        if not Path(dataset_root).is_dir():
            raise HTTPException(
                status_code=422,
                detail=f"数据集根目录不存在或不是目录：{dataset_root}")
        root = dataset_root
    else:
        root = service.effective_root
    if not root:
        raise HTTPException(
            status_code=422,
            detail="未配置数据集根目录，请先在评测页选择目录")
    return root


def _load_eval_library(library_xlsx_path: str) -> TagLibrary:
    library_path = Path(library_xlsx_path)
    if not library_path.is_file():
        raise HTTPException(
            status_code=422, detail=f"标签库文件不存在：{library_xlsx_path}")
    try:
        return library_from_xlsx(library_path.read_bytes())
    except ValueError as exc:  # header 级/行级错误，明细随 422 透出
        raise HTTPException(status_code=422, detail=str(exc)) from None


def open_directory_options(library_xlsx_path: str) -> list[dict[str, str]]:
    library = _load_eval_library(library_xlsx_path)
    return [{"value": directory.dir_id, "label": " / ".join(library.path_of(directory.dir_id))}
            for directory in library.dirs()]


def _resolve_start_inputs(service, dataset: str | None, gt_path: str | None,
                          dataset_root: str | None,
                          library_xlsx_path: str) -> tuple[str, str,
                                                            TagLibrary, bool]:
    """闭环与联网搜索评测的三路径输入解析与校验。

    输入契约（违规 → 422，先于 404/400/409 的业务校验）：

    - `library_xlsx_path`（必填）：库文件不存在 → 422 带路径；
      `library_from_xlsx` 解析失败（header 级/行级 ValueError）→ 422 带
      明细——评测链零 DB，库装配唯一来源就是这份 xlsx；
    - gt：显式 `gt_path` 优先（文件不存在 → 422 带路径）；缺省按
      `root/gt/{dataset}.csv` 推导（兼容口径：老调用只传 dataset——
      dataset 与 gt_path 至少其一，都给时以 gt_path 为准，dataset 降级为
      id 标签，缺省取 gt 文件名 stem）；
    - `dataset_root`：请求字段 > 进程 override（service.effective_root）
      > settings（第三个覆盖入口，一次性不持久化；不是目录 → 422）。

    返回 (root, dataset_id, library, gt_explicit)；gt_explicit=True 时
    调用方跳过 dataset 扫描 404 校验（gt 已按显式文件校验，dataset 只是
    标签；推导口径的未知 dataset 404 语义保留在调用方）。
    """
    root = _resolve_dataset_root(service, dataset_root)
    if gt_path:
        gt_file = Path(gt_path)
        if not gt_file.is_file():
            raise HTTPException(
                status_code=422, detail=f"gt 文件不存在：{gt_path}")
        dataset_id = dataset if dataset else gt_file.stem
        gt_explicit = True
    elif dataset:
        dataset_id = dataset
        gt_explicit = False
    else:
        raise HTTPException(
            status_code=422,
            detail="起跑需要 gt_path 或 dataset 之一（gt 文件路径或数据集"
                   " id——老调用只传 dataset 时按 root/gt/{dataset}.csv 推导）")
    return root, dataset_id, _load_eval_library(library_xlsx_path), gt_explicit


def _file_md5(path: str) -> str:
    """库文件 md5（meta 留痕用）：xlsx 库指纹随加载随机、跨 run 不可比对，
    「用的哪份文件」归因靠路径 + 内容哈希这对字段。调用前文件刚经
    _resolve_start_inputs 按存在性与可解析性校验过。"""
    return hashlib.md5(Path(path).read_bytes()).hexdigest()


def _dataset_or_404(root: str, dataset_id: str):
    """dataset_id 先对 scan_datasets 结果校验再透传；未知 → 404。

    scene-closed-eval + character-closed-eval：三列闭环 / 四列场景 / 四列
    角色三种 gt 表头互斥、三扫描互不可见（dataset.py 按形制分派）——
    content 扫描查不到再查场景扫描、再查角色扫描，三形制都查不到才是
    真 404（场景级/角色级数据集按 dataset id 起跑与 UI 同路径）。
    root 为当前生效根（service.effective_root）——页面级 override 后，
    数据集的存在性以新根为准。
    """
    info = next((i for i in scan_datasets(root) if i.id == dataset_id), None)
    if info is None:
        info = next((i for i in scan_scene_datasets(root)
                     if i.id == dataset_id), None)
    if info is None:
        info = next((i for i in scan_character_datasets(root)
                     if i.id == dataset_id), None)
    if info is None:
        raise HTTPException(
            status_code=404,
            detail=f"评测数据集不存在或不可解析：{dataset_id!r}")
    return info


def _websearch_dataset_or_404(root: str, dataset_id: str):
    """联网评测的 dataset_id 存在性校验（`scan_websearch_datasets` 口径，
    只收联网格式真值——闭环格式 gt 不在列表即 404）；未知 → 404。"""
    info = next((i for i in scan_websearch_datasets(root)
                 if i.id == dataset_id), None)
    if info is None:
        raise HTTPException(
            status_code=404,
            detail=f"联网评测数据集不存在或不可解析：{dataset_id!r}")
    return info


def _run_dir(settings: Settings, run_id: str) -> Path | None:
    """run 目录守卫：解析后必须仍在 eval_output_root 内（防 run_id 形态的
    路径拼接越界——`..`、绝对路径、分隔符变体一律 None → 404）。"""
    root = Path(settings.eval_output_root)
    candidate = (root / run_id).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate


def _open_run_dir(settings: Settings, run_id: str) -> Path | None:
    """开放评测 run 目录守卫（open-eval Task 6）：逻辑镜像闭环 `_run_dir`，
    输出根换成 settings.open_eval_output_root。"""
    root = Path(settings.open_eval_output_root)
    candidate = (root / run_id).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate


def _websearch_run_dir(settings: Settings, run_id: str) -> Path | None:
    """联网搜索评测 run 目录守卫：逻辑镜像闭环 `_run_dir`，输出根换成
    settings.websearch_eval_output_root。"""
    root = Path(settings.websearch_eval_output_root)
    candidate = (root / run_id).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate


def _run_state_out(state) -> RunStateOut:
    """服务层 RunState → 响应模型（逐字段搬运，不做加工）。"""
    return RunStateOut(run_id=state.run_id, status=state.status,
                       done=state.done, total=state.total,
                       failed=state.failed, started_at=state.started_at,
                       finished_at=state.finished_at, error=state.error)


def _movies_read(settings: Settings, run_id: str) -> list[dict]:
    """单片明细端点的共同读侧（协议转换，模式同 get_run_report）：

    - run 目录守卫不过 → 404「run 不存在」（与 GET /runs/{run_id} 同口径）；
    - 行集读取回落序 raw_results.json → live.json（运行中增量发布的部分
      行集，与 raw 同形——实时进度明细）：缺失/截断/非 list、或行级不是
      带 tt 键的 dict（残缺行会在指标计算处 KeyError/AttributeError 打
      500）按该源缺失容错，首个合法源胜出；两处都无合法源 → 404「无单片
      明细」（运行中 run 与 meta→raw 写序非原子窗口的既定容错，不 500）。
    - 档位读取退役（报告重设计 2026-12-01）：meta thetas/ks 不再参与
      取值/校验——档位全局固定（closed_ranking 常量），meta 半残照常出数。
    """
    run_dir = _run_dir(settings, run_id)
    if run_dir is None:
        raise HTTPException(status_code=404,
                            detail=f"评测 run 不存在：{run_id!r}")
    rows = None
    # 回落序：raw_results.json（终态正典）→ live.json（运行中增量发布的
    # 部分行集——实时进度明细：与 raw 同形，detail/llm-raw 经本读侧
    # 自动随动）；各源按缺失/截断/形状容错，首个合法源胜出。
    for name in ("raw_results.json", "live.json"):
        try:
            candidate = json.loads((run_dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(candidate, list) and all(
                isinstance(r, dict) and "tt" in r for r in candidate):
            rows = candidate
            break
    if rows is None:
        raise HTTPException(status_code=404,
                            detail=f"该 run 无单片明细（未完成或产物缺失）：{run_id!r}")
    return rows


def _metric_params_or_400(*, k: int | None, theta1: float | None,
                          theta2: float | None, n: int | None) -> dict:
    """门参四参校验（对固定常量，报告重设计 2026-12-01）：

    - theta1/theta2 ∈ DEFAULT_THETAS；有效对（参数或缺省合成）须
      theta1 < theta2（分级门约定）；
    - k ∈ DEFAULT_KS、n ∈ DEFAULT_NS；
    - 违规 → 400 带参数名与合法值清单（语义校验集中本层，模式同
      set_dataset_root 的目录校验段，pydantic 只管形状）；
    - 返回已置参的 kwargs dict（None 值剔除 → 服务端缺省档）。
    """
    if theta1 is not None and not any(theta1 == t for t in DEFAULT_THETAS):
        raise HTTPException(
            status_code=400,
            detail=f"theta1 需为档位之一：{list(DEFAULT_THETAS)}")
    if theta2 is not None and not any(theta2 == t for t in DEFAULT_THETAS):
        raise HTTPException(
            status_code=400,
            detail=f"theta2 需为档位之一：{list(DEFAULT_THETAS)}")
    effective1 = DEFAULT_THETA_P if theta1 is None else theta1
    effective2 = DEFAULT_THETA_R if theta2 is None else theta2
    if effective1 >= effective2:
        raise HTTPException(
            status_code=400,
            detail=(f"theta1 须小于 theta2（分级门）："
                    f"({effective1}, {effective2})"))
    if k is not None and k not in DEFAULT_KS:
        raise HTTPException(
            status_code=400, detail=f"k 需为档位之一：{list(DEFAULT_KS)}")
    if n is not None and n not in DEFAULT_NS:
        raise HTTPException(
            status_code=400, detail=f"n 需为档位之一：{list(DEFAULT_NS)}")
    return {key: value
            for key, value in (("k", k), ("theta1", theta1),
                               ("theta2", theta2), ("n", n))
            if value is not None}


# ---------------------------------------------------------------- 用例


def get_dataset_root(service) -> DatasetRootOut:
    """当前生效的数据集根（override ?? .env 默认）与是否默认。"""
    return DatasetRootOut(root=service.effective_root,
                          is_default=service.dataset_root_override is None)


def set_dataset_root(service, root: str) -> DatasetRootOut:
    """设置数据集根（进程内 override，重启回落 .env 默认）。

    校验序：目录存在（is_dir）→ 扫描出 ≥1 个有效数据集；任一不过 →
    400 带原因且不变更生效值。运行中的 run 不受影响（起跑时已快照根）。
    """
    if not Path(root).is_dir():
        raise HTTPException(
            status_code=400,
            detail=f"数据集根目录不存在或不是目录：{root}")
    if not (scan_datasets(root) or scan_scene_datasets(root)
            or scan_character_datasets(root)):
        raise HTTPException(
            status_code=400,
            detail=f"目录 {root} 下未扫描到有效数据集"
                   f"（需 content 三列 / scene 四列 / character 四列 gt CSV）")
    service.dataset_root_override = root
    return DatasetRootOut(root=service.effective_root, is_default=False)


def list_datasets(service) -> list[DatasetInfoOut]:
    """可评数据集列表（畸形 gt 已在扫描层跳过；数据集=gt 目录下的 csv 文件，
    零库依赖——交集口径已随「gt 非必选」退役，列表不再读任何标签库）。

    content（闭环三列）+ scene（场景四列）+ character（角色四列）三扫描
    合并（scene-closed-eval Phase 3a + character-closed-eval Task 5），按
    id 排序返回；同 id 冲突不可能——三形制按首行互斥，同名文件只会落进
    其中一侧扫描。"""
    infos = [*scan_datasets(service.effective_root),
             *scan_scene_datasets(service.effective_root),
             *scan_character_datasets(service.effective_root)]
    infos.sort(key=lambda info: info.id)
    return [DatasetInfoOut(id=i.id, gt_path=i.gt_path, n_movies=i.n_movies,
                           n_tags=i.n_tags, usable_movies=len(i.usable_movies),
                           scope=i.scope, n_scenes=i.n_scenes,
                           n_characters=i.n_characters)
            for i in infos]


def list_dataset_movies(service, dataset_id: str) -> list[MovieRefOut]:
    """数据集的 usable 影片清单（选片列表用）；未知 dataset → 404。

    gt 形制按 `gt_scope(root/gt/{id}.csv)` 首行分派（修复波 I-1：三列闭环
    与四列场景/角色表头互斥，`_dataset_or_404` 只查三列扫描——scene/character
    数据集此前在此恒 404，而 spec §4.2-4「custom 仍按影片选择」支持 scene/
    character GT + custom 选片）：content → movie_entries（现行为）；
    scene → scene_movie_entries（Task 2 同款读入口）；character →
    character_movie_entries（dataset.py 同款读入口）。三分支 404 语义
    一致（数据集不存在文案不变）；形制未知（文件缺失/畸形/联网形制）→
    回落 `_dataset_or_404` 照旧 404。
    """
    root = service.effective_root
    scope = gt_scope(_gt_path(root, dataset_id))
    if scope == "scene":
        try:
            entries = scene_movie_entries(root, dataset_id)
        except ValueError:  # 扫描后被删/被改坏的窄窗口 → 同 404 口径
            raise HTTPException(
                status_code=404,
                detail=f"评测数据集不存在或不可解析：{dataset_id!r}")
        return [MovieRefOut(**entry) for entry in entries]
    if scope == "character":
        try:
            entries = character_movie_entries(root, dataset_id)
        except ValueError:  # 扫描后被删/被改坏的窄窗口 → 同 404 口径
            raise HTTPException(
                status_code=404,
                detail=f"评测数据集不存在或不可解析：{dataset_id!r}")
        return [MovieRefOut(**entry) for entry in entries]
    _dataset_or_404(root, dataset_id)
    try:
        entries = movie_entries(root, dataset_id)
    except ValueError:  # 扫描后被删/被改坏的窄窗口 → 同 404 口径
        raise HTTPException(
            status_code=404,
            detail=f"评测数据集不存在或不可解析：{dataset_id!r}")
    return [MovieRefOut(**entry) for entry in entries]


def list_websearch_datasets(service) -> list[DatasetInfoOut]:
    """联网评测可评数据集列表（只收联网格式真值 `movieId,dirName,tagName`
    的 gt 文件——闭环格式文件在扫描层判无效自动跳过，与闭环列表互不可见；
    同形不同源，零库依赖）。"""
    infos = scan_websearch_datasets(service.effective_root)
    return [DatasetInfoOut(id=i.id, gt_path=i.gt_path, n_movies=i.n_movies,
                           n_tags=i.n_tags, usable_movies=len(i.usable_movies))
            for i in infos]


def list_websearch_dataset_movies(service, dataset_id: str) -> list[MovieRefOut]:
    """联网评测数据集的 usable 影片清单（选片列表用）；未知 dataset → 404。"""
    try:
        entries = websearch_movie_entries(service.effective_root, dataset_id)
    except ValueError:  # 扫描后被删/被改坏的窄窗口 → 同 404 口径
        raise HTTPException(
            status_code=404,
            detail=f"联网评测数据集不存在或不可解析：{dataset_id!r}")
    return [MovieRefOut(**entry) for entry in entries]


def create_eval_run(
    service,
    dataset: str | None,
    movies: dict,
    concurrency: int | None,
    *,
    library_xlsx_path: str,
    gt_path: str | None = None,
    dataset_root: str | None = None,
    recall: BaseModel | None = None,
    ranking: BaseModel | None = None,
    confidence: BaseModel | None = None,
    scorer: BaseModel | None = None,
    target_scopes: list[str] | None = None,
    strategy: str | None = None,
    input_modality: str = "plot_dialogue_frame",
) -> RunCreatedOut:
    """起跑（错误映射集中处）：输入路径 422（三路径校验 + target_scopes /
    strategy 词表在 API 层）→ 未知 dataset 404（推导口径才扫描——显式
    gt_path 已按文件校验）→ 配置语义 400（per-run 权重串等，
    closed-run-config 2026-12）→ 校验失败 400 → busy 409。
    自定义 θ/K 档位退役（报告重设计 2026-12-01：档位全局固定，用户 spec
    「启动阈值：档位只设置三档」——service.start 落固定档进 meta）。

    per-run 起跑配置（closed-run-config Task 5）：`recall` / `ranking` /
    `confidence` / `scorer`（closed-scorer phase1/2；Phase 5 起 scorer 组
    仅余两键）为请求侧分组模型（router 透传，组内 extra=forbid 已把关
    未知键——含已退役的臂选择 `scorer` 键，旧客户端发该键 422），各自
    `model_dump(exclude_none=True)` 按
    recall→ranking→confidence→scorer 序合并成 flat partial（键集 =
    run_config 的 partial 契约 18 键，含两个分组之外直传的顶层键——
    target_scopes 粒度选择，scope-unification 2026-12；strategy 打标
    策略，整库直选对照臂 2026-12-20；两者 None 同未覆盖）→
    `resolve_eval_config` 一次定格
    resolved 快照传 `service.start(config=...)`；非法权重串 ValueError
    在此 catch → 400（detail 原文带参数名），校验序在路径 422/dataset
    404 之后、service.start 之前（语义校验失败不占 busy 位）。

    `strategy` 取 pipeline / direct（词表由请求模型把关）：direct 时
    service.start 另做直选的起跑校验（无可选标签 / 全局输出上限超过可选
    标签数 / 开启置信度计算 → EvalValidationError → 400）。

    input_modality（消融档位，2027-01）：router 层 Literal 三值校验后
    透传 service.start——非法值在 service 起跑校验（400）。"""
    root, dataset_id, library, gt_explicit = _resolve_start_inputs(
        service, dataset, gt_path, dataset_root, library_xlsx_path)
    if not gt_explicit:
        _dataset_or_404(root, dataset_id)
    partial: dict = {}
    # v2 嵌套组（闭环策略化 2026-12-23）：各组 model_dump(exclude_none=True)
    # 整组传入（exclude_none 不剔 0/false 显式值——载荷语义红线条；
    # 全 None 组不出键=未覆盖）。resolve 的组内未知键忽略语义兜底
    # （pydantic extra=forbid 是第一道）。
    for name, group in (("recall", recall), ("ranking", ranking),
                        ("confidence", confidence), ("scorer", scorer)):
        if group is not None:
            dump = group.model_dump(exclude_none=True)
            if dump:
                partial[name] = dump
    partial["target_scopes"] = target_scopes
    partial["strategy"] = strategy
    try:
        config = resolve_eval_config(service.settings, partial)
    except ValueError as exc:  # 权重串非法等：带参数名的语义校验错
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        run_id = service.start(
            dataset_id, movies,
            concurrency=(concurrency if concurrency is not None
                         else DEFAULT_CONCURRENCY),
            library=library, gt_path=gt_path, dataset_root=root,
            library_xlsx_path=library_xlsx_path,
            library_xlsx_md5=_file_md5(library_xlsx_path),
            config=config, input_modality=input_modality)
    except EvalValidationError as exc:  # 选片越权/库未就绪/零交集/并发非法
        raise HTTPException(status_code=400, detail=str(exc))
    except RunBusyError as exc:  # 全形态合计 cap 达上限（eval_max_active_runs）
        raise HTTPException(status_code=409, detail=str(exc))
    return RunCreatedOut(run_id=run_id)


def list_eval_runs(service) -> list[RunSummaryOut]:
    """历史 run 摘要（磁盘扫描，started_at 降序；摘要档无 → None）。"""
    return [RunSummaryOut(**row) for row in service.history()]


def get_eval_run(service, run_id: str) -> RunStateOut:
    """run 进度详情：注册表优先（活值）；磁盘历史兜底（上一进程的
    run/中断 run）；两处都没有 → 404。"""
    state = service.get(run_id)
    if state is not None:
        return _run_state_out(state)
    row = next((r for r in service.history() if r["run_id"] == run_id), None)
    if row is None:
        raise HTTPException(status_code=404,
                            detail=f"评测 run 不存在：{run_id!r}")
    return RunStateOut(run_id=row["run_id"], status=row["status"],
                       done=row["done"], total=row["total"],
                       failed=row["failed"], started_at=row["started_at"],
                       finished_at=row["finished_at"], error=row["error"])


def cancel_eval_run(service, run_id: str) -> dict:
    """请求取消 → {ok}：受理 true（worker 不再提交新片，在途片跑完）；
    run 不存在或已终态 → false（幂等意图，重复取消不报错）。"""
    return {"ok": service.cancel(run_id)}


def retry_eval_run(service, run_id: str) -> RunStateOut:
    """失败用例原地重试（eval-retry 2026-12）：失败片与未跑余量片重跑、
    成功片结转、原 run 原地续写。

    错误映射（对齐 rereview，:1074-1086 同款）：达上限（cap 合计含
    对端）→ 409；非终态/守卫不符/老 run 无指纹/空集/材料不可读 → 400。
    响应 = 入场后的 RunState（与 GET /runs/{id} 同形，前端同 start 路径
    接入轮询）。"""
    try:
        return _run_state_out(service.retry(run_id))
    except RunBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except EvalValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def delete_eval_run(service, run_id: str) -> dict:
    """删除终态 run（磁盘产物 + 进程内注册表）→ {ok: true}。

    错误映射：活跃 run（含终态落盘窄窗口）→ 409 带原因；不存在/已删 →
    404（与 GET 未知 run 同口径，重复删除即 404）。只动 eval_output_root
    下本 run 目录，DB 零写入红线不变。"""
    try:
        ok = service.delete(run_id)
    except RunActiveError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not ok:
        raise HTTPException(
            status_code=404,
            detail=f"评测 run 不存在：{run_id!r}")
    return {"ok": True}


def get_run_report(settings: Settings, run_id: str) -> dict:
    """报告 JSON（report.json 原样透出）：无报告/截断 → 404（读侧容错，
    不把非原子写序窗口打成 500）。"""
    run_dir = _run_dir(settings, run_id)
    if run_dir is not None:
        try:
            report = json.loads((run_dir / "report.json")
                                .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            report = None
        if isinstance(report, dict):
            return report
    raise HTTPException(status_code=404,
                        detail=f"该 run 无报告：{run_id!r}")


def get_run_file(settings: Settings, run_id: str, name: str) -> FileResponse:
    """产物下载（白名单五件套）：白名单外 404（report.json 走 /report 端点）；
    run 目录越界或文件不存在 → 404。"""
    if name not in _FILE_WHITELIST:
        raise HTTPException(status_code=404,
                            detail=f"评测产物文件不存在：{name!r}")
    run_dir = _run_dir(settings, run_id)
    path = run_dir / name if run_dir is not None else None
    if path is None or not path.is_file():
        raise HTTPException(status_code=404,
                            detail=f"评测产物文件不存在：{name!r}")
    return FileResponse(path, filename=name)


def get_run_movies(
    service,
    settings: Settings,
    run_id: str,
    k: int | None,
    theta1: float | None,
    theta2: float | None,
    n: int | None,
) -> MovieSummaryOut:
    """run 的逐片摘要（badcase 视图主表）：读盘——终态 run 命中
    breakdown.json（评测指标落盘 2026-12-20，收尾时按 run 自己的库冻结）
    直读；未命中（在跑 run / 落盘前老 run）现算，库口径取 run meta 记录
    的 xlsx（_run_library——不依赖进程内库快照，服务重启照常出数）。
    失败置顶、P@K 升序的坏例优先；门参四参（k/theta1/theta2/n，校验对
    固定常量、缺省 10/0.2/0.8/3 与记录行同源；非法值 400 带合法清单），
    档位包层回传、前端表头按其拼字面量。"""
    params = _metric_params_or_400(k=k, theta1=theta1, theta2=theta2, n=n)
    # 门参缺省合成有效档（breakdown 命中比对与现算口径同一套值）
    theta1e = params.get("theta1", DEFAULT_THETA_P)
    theta2e = params.get("theta2", DEFAULT_THETA_R)
    ke = params.get("k", DEFAULT_K_P)
    ne = params.get("n", DEFAULT_N)
    breakdown = _read_breakdown(settings, run_id, theta1e, theta2e, ke, ne)
    if breakdown is not None:
        return MovieSummaryOut(**breakdown)
    rows = _movies_read(settings, run_id)
    library = _run_library(settings, run_id)
    payload = summarize_movies(
        rows,
        {tag.tag_id for tag in library.tags()} if library else set(),
        **params)
    return MovieSummaryOut(**payload)


def _backfill_dir_paths(library: TagLibrary | None,
                        trace: dict | None) -> None:
    """候选行 dir_path 原地回填（读侧装饰，movies 与 scenes 两明细端点
    共用）：库内目录路径「/」拼接；已有值不动、库缺该目录留空、trace
    缺失/形状残缺静默跳过（装饰失败不弄挂明细）。"""
    if library is None or not isinstance(trace, dict):
        return
    candidates = trace.get("candidates")
    if not isinstance(candidates, list):
        return
    for candidate in candidates:
        dir_id = candidate.get("dir_id")
        if isinstance(dir_id, str) and not candidate.get("dir_path"):
            parts = library.path_of(dir_id)
            if parts:
                candidate["dir_path"] = "/".join(parts)


def get_run_movie_detail(
    service,
    settings: Settings,
    run_id: str,
    tt: str,
    k: int | None,
    theta1: float | None,
    theta2: float | None,
    n: int | None,
) -> MovieDetailOut:
    """单片明细（摘要行展开懒加载）：计分清单（双 hit 门）+ 空间外 +
    漏检（双门一表）三表；misses 的 tag_name 从 run 自带库（meta 记录的
    xlsx，_run_library——不依赖进程内库快照，重启照常回填；库缺该标签 →
    None）回填；tt 只做 JSON 行内查找、不参与路径拼接，未知 tt → 404；
    门参同摘要端点（k/theta1/theta2/n，非法值 400）。"""
    params = _metric_params_or_400(k=k, theta1=theta1, theta2=theta2, n=n)
    rows = _movies_read(settings, run_id)
    library = _run_library(settings, run_id)
    tag_map = ({tag.tag_id: tag.tag_name for tag in library.tags()}
               if library else {})
    detail = breakdown_movie(
        rows, tt, set(tag_map), tag_map, **params)
    if detail is None:
        raise HTTPException(status_code=404,
                            detail=f"影片不在该 run 明细中：{tt!r}")
    _backfill_dir_paths(library, detail.get("trace"))
    return MovieDetailOut(**detail)


def get_run_movie_raw_file(settings: Settings, run_id: str,
                           tt: str) -> FileResponse:
    """单片 LLM 原始输出下载（llm_raw/{tt}.json，FileResponse 直下——原始
    输出不进 raw_results、不进 API 载荷）。守卫序镜像 get_run_file /
    get_run_movie_detail：run 目录越界（_run_dir）→ tt 过 `_TT_FILENAME_RE`
    白名单（Task 2 写侧同源常量，单一事实源）→ `_movies_read` 取行（复用
    其 404 口径：raw 缺失/截断即 404）→ tt 须在 raw 行内 → 文件须存在；
    任一不过 404「该 run 无此影片的原始输出」（不 500——写侧本就跳过非法
    tt/失败片的 raw 文件，404 是既定语义不是异常）。"""
    run_dir = _run_dir(settings, run_id)
    if run_dir is None:
        raise HTTPException(status_code=404,
                            detail=f"该 run 无此影片的原始输出：{run_id!r}")
    if not _TT_FILENAME_RE.fullmatch(tt):
        raise HTTPException(status_code=404,
                            detail=f"该 run 无此影片的原始输出：{tt!r}")
    rows = _movies_read(settings, run_id)
    if not any(row.get("tt") == tt for row in rows):
        raise HTTPException(status_code=404,
                            detail=f"该 run 无此影片的原始输出：{tt!r}")
    path = run_dir / "llm_raw" / f"{tt}.json"
    if not path.is_file():
        raise HTTPException(status_code=404,
                            detail=f"该 run 无此影片的原始输出：{tt!r}")
    return FileResponse(path, filename=f"{tt}.json")


# -------------------------------- 场景读侧（scene-closed-eval Phase 3b）


def _scene_run_read(settings: Settings,
                    run_id: str) -> tuple[dict, list[dict]]:
    """场景读侧两端点的共同前置（错误映射集中处）：

    - run 目录守卫（`_run_dir` 越界）或 meta.json 缺失/截断/非 dict →
      404「评测 run 不存在」（run 目录骨架 meta 先行落盘——无 meta 的
      目录不是 run，未知 run_id 即走此口径）；
    - 粒度门：meta.evaluation_scope != "scene" → 400「该 run 不是场景级
      评测」（spec §7.2 文案钉死；老 content run 无该键同拒）；
    - 行集走 `_movies_read` 同款回落序与容错（raw_results.json →
      live.json，缺失/截断/行级形状残缺 → 404「无单片明细」）。
    """
    run_dir = _run_dir(settings, run_id)
    meta = (None if run_dir is None
            else _read_json_object(run_dir / "meta.json"))
    if meta is None:
        raise HTTPException(status_code=404,
                            detail=f"评测 run 不存在：{run_id!r}")
    if meta.get("evaluation_scope") != "scene":
        raise HTTPException(status_code=400, detail="该 run 不是场景级评测")
    return meta, _movies_read(settings, run_id)


def _scene_library_parts(settings: Settings,
                         run_id: str) -> tuple[TagLibrary | None,
                                               set[str], dict[str, str]]:
    """run 自带库的场景侧口径（库装载失败 → (None, 空集, 空映射) 读侧容
    错，指标全 None「暂无」不 500——_run_library 同款）：

    - 库对象（trace 候选 dir_path 回填用）；
    - scene 粒度标签 id 集 = {tag_id | scope_of_tag(tag_id)=="scene"}
      （相关集过滤与名称回填的口径源——内容粒度标签不入册；计分资格域
      改自 meta.tag_universe，修复波 I-2——本集只作旧 run 回落域原料）；
    - 全量 id→名称映射（misses 名称回填，与 movies 明细同款）。"""
    library = _run_library(settings, run_id)
    if library is None:
        return None, set(), {}
    scene_ids = {tag.tag_id for tag in library.tags()
                 if library.scope_of_tag(tag.tag_id) == "scene"}
    return library, scene_ids, {tag.tag_id: tag.tag_name
                                for tag in library.tags()}


def _scene_content(dataset_root, tt: str):
    """meta.dataset.root 现读该片 content.json（场景元信息源，裁决 1）。

    root 缺失 / tt 形态越界（data/<tt> 越出数据集根——路径拼接防，与
    _run_dir 同款 containment 手法）/ 文件缺失 / 解析失败 → None：元信息
    属装饰性载荷，读取失败只降级 scene 字段（None≠0「暂无」），绝不弄挂
    明细端点。"""
    if not isinstance(dataset_root, str) or not dataset_root:
        return None
    try:
        data_root = (Path(dataset_root) / "data").resolve()
        (data_root / tt).resolve().relative_to(data_root)
    except (OSError, ValueError):
        return None
    try:
        return DatasetReader(dataset_root).load(tt)
    except Exception:  # noqa: BLE001 —— 坏 content/上游转换错一并降级 None
        return None


def _scene_universe(meta: dict) -> set[str] | None:
    """meta.tag_universe → 读侧计分资格域（写侧 universe 同源——修复波
    I-2：scene_report._scoring_space 消费，子集 run 不再与写侧漂移）；
    旧 run 无键/空值 → None（scene_report 回落批内 gt_space ∩ 库 scene
    粒度的现行为）。"""
    universe = meta.get("tag_universe")
    return set(universe) if universe else None


def get_run_scenes(service, settings: Settings, run_id: str,
                   theta: float | None) -> SceneSummaryOut:
    """run 的场景摘要（badcase 场景视图主表，spec §5.2）：逐片逐场景四
    指标行（P/R/nDCG/Hit@K），θ 门可拆（挂载档位 0.5/0.8/1.0，档外 400
    带合法清单——语义校验集中本层，movies 端点同款；缺省主格 0.8）；
    计分资格域 = meta.tag_universe（写侧 universe 同源，_scene_universe）；
    库口径取 run 自带库的 scene 粒度标签（_scene_library_parts，相关集与
    名称回填）；失败置顶、P 升序的坏例优先。"""
    params: dict = {}
    if theta is not None:
        if not any(theta == t for t in MOUNT_THETAS):
            raise HTTPException(
                status_code=400,
                detail=f"theta 需为挂载档位之一：{list(MOUNT_THETAS)}")
        params["theta"] = theta
    meta, rows = _scene_run_read(settings, run_id)
    _, scene_library_ids, _ = _scene_library_parts(settings, run_id)
    return SceneSummaryOut(**scene_summaries(
        rows, scene_library_ids, universe=_scene_universe(meta), **params))


def get_run_scene_detail(service, settings: Settings, run_id: str, tt: str,
                         scene_id: str) -> SceneDetailOut:
    """场景明细（badcase 场景视图抽屉懒加载，spec §5.3）：场景元信息
    （meta.dataset.root 的 content.json 现读——root 缺失/读不了只降级
    scene=None）+ top/misses/out_of_space 三表 + 场景过滤 trace（候选
    dir_path 从 run 自带库回填，movies 明细同款）；计分资格域 =
    meta.tag_universe（写侧 universe 同源，_scene_universe——修复波 I-2）；
    misses lost_at 按 (tag_id, "scene", scene_id) 复合键归因；未知
    tt/scene → 404。"""
    meta, rows = _scene_run_read(settings, run_id)
    library, scene_library_ids, library_names = _scene_library_parts(
        settings, run_id)
    detail = scene_detail(
        rows, tt, scene_id, scene_library_ids, library_names,
        universe=_scene_universe(meta),
        content=_scene_content((meta.get("dataset") or {}).get("root"), tt))
    if detail is None:
        raise HTTPException(status_code=404,
                            detail=f"场景不在该 run 明细中：{tt!r}/{scene_id!r}")
    _backfill_dir_paths(library, detail.get("trace"))
    return SceneDetailOut(**detail)


# -------------------------------- 角色读侧（character-closed-eval Task 5）


def _character_run_read(settings: Settings,
                        run_id: str) -> tuple[dict, list[dict]]:
    """角色读侧两端点的共同前置（错误映射集中处，_scene_run_read 同款）：

    - run 目录守卫（`_run_dir` 越界）或 meta.json 缺失/截断/非 dict →
      404「评测 run 不存在」（run 目录骨架 meta 先行落盘——无 meta 的
      目录不是 run，未知 run_id 即走此口径）；
    - 粒度门：meta.evaluation_scope != "character" → 400「该 run 不是角色
      级评测」（spec §7.3-3 文案钉死；content/scene run 与老 content run
      无该键同拒——三形制互斥）；
    - 行集走 `_movies_read` 同款回落序与容错（raw_results.json →
      live.json，缺失/截断/行级形状残缺 → 404「无单片明细」）。
    """
    run_dir = _run_dir(settings, run_id)
    meta = (None if run_dir is None
            else _read_json_object(run_dir / "meta.json"))
    if meta is None:
        raise HTTPException(status_code=404,
                            detail=f"评测 run 不存在：{run_id!r}")
    if meta.get("evaluation_scope") != "character":
        raise HTTPException(status_code=400, detail="该 run 不是角色级评测")
    return meta, _movies_read(settings, run_id)


def _character_library_parts(settings: Settings,
                             run_id: str) -> tuple[TagLibrary | None,
                                                   set[str], dict[str, str]]:
    """run 自带库的角色侧口径（_scene_library_parts 同款容错——库装载
    失败 → (None, 空集, 空映射) 读侧容错，指标全 None「暂无」不 500）：

    - 库对象（trace 候选 dir_path 回填用）；
    - character 粒度标签 id 集 = {tag_id |
      scope_of_tag(tag_id)=="character"}（相关集过滤与名称回填的口径源
      ——content/scene 粒度标签不入册；计分资格域改自 meta.tag_universe，
      修复波 I-2——本集只作旧 run 回落域原料）；
    - 全量 id→名称映射（misses 名称回填，与 movies/scenes 明细同款）。"""
    library = _run_library(settings, run_id)
    if library is None:
        return None, set(), {}
    character_ids = {tag.tag_id for tag in library.tags()
                     if library.scope_of_tag(tag.tag_id) == "character"}
    return library, character_ids, {tag.tag_id: tag.tag_name
                                    for tag in library.tags()}


def _character_content(dataset_root, tt: str):
    """meta.dataset.root 现读该片 content.json（角色元信息源，spec §5.3）。

    root 缺失 / tt 形态越界（data/<tt> 越出数据集根——路径拼接防，与
    _run_dir 同款 containment 手法）/ 文件缺失 / 解析失败 → None：元信息
    属装饰性载荷，读取失败只降级 character 字段（None≠0「暂无」），绝不
    弄挂明细端点。"""
    if not isinstance(dataset_root, str) or not dataset_root:
        return None
    try:
        data_root = (Path(dataset_root) / "data").resolve()
        (data_root / tt).resolve().relative_to(data_root)
    except (OSError, ValueError):
        return None
    try:
        return DatasetReader(dataset_root).load(tt)
    except Exception:  # noqa: BLE001 —— 坏 content/上游转换错一并降级 None
        return None


def _character_universe(meta: dict) -> set[str] | None:
    """meta.tag_universe → 读侧计分资格域（写侧 universe 同源——修复波
    I-2：character_report._scoring_space 消费，子集 run 不再与写侧漂移）；
    旧 run 无键/空值 → None（character_report 回落批内 gt_space ∩ 库
    character 粒度的现行为）。"""
    universe = meta.get("tag_universe")
    return set(universe) if universe else None


def _character_names(meta: dict, rows: list[dict]) -> dict[
        str, dict[str, str]]:
    """角色名通道的编排层构建（spec §5.2 character_name 列，Task 3 通道
    直传形）：逐片现读 meta.dataset.root 的 content.json，取
    content.content.characters[] 的 character_id→name 组成嵌套映射
    （{tt: {character_id: name}}——与 character_summaries 形参同形）。
    root 缺失 / 片读取失败（`_character_content` 已兜 None）→ 该片无名；
    name 为 None 的角色不入映射（同 None 语义）——行内 character_name
    None（None≠0「暂无」，名称缺失不影响指标列）。"""
    root = (meta.get("dataset") or {}).get("root")
    if not isinstance(root, str) or not root:
        return {}
    names: dict[str, dict[str, str]] = {}
    for tt in sorted({row.get("tt") for row in rows
                      if isinstance(row.get("tt"), str)}):
        content = _character_content(root, tt)
        if content is None:
            continue
        mapping = {character.character_id: character.name
                   for character in (content.content.characters or [])
                   if character.character_id and character.name}
        if mapping:
            names[tt] = mapping
    return names


def get_run_characters(service, settings: Settings, run_id: str,
                       theta: float | None) -> CharacterSummaryOut:
    """run 的角色摘要（badcase 角色视图主表，spec §5.2）：逐片逐角色四
    指标行（P/R/nDCG/Hit@K），θ 门可拆（挂载档位 0.5/0.8/1.0，档外 400
    带合法清单——语义校验集中本层，scenes 端点同款；缺省主格 0.8）；
    计分资格域 = meta.tag_universe（写侧 universe 同源，_character_universe）；
    库口径取 run 自带库的 character 粒度标签（_character_library_parts，
    相关集与名称回填）；角色名通道 = 逐片 content.json 现读
    （_character_names——Task 3 character_name 列的编排层构建）；失败
    置顶、P 升序的坏例优先。"""
    params: dict = {}
    if theta is not None:
        if not any(theta == t for t in MOUNT_THETAS):
            raise HTTPException(
                status_code=400,
                detail=f"theta 需为挂载档位之一：{list(MOUNT_THETAS)}")
        params["theta"] = theta
    meta, rows = _character_run_read(settings, run_id)
    _, character_library_ids, _ = _character_library_parts(settings, run_id)
    return CharacterSummaryOut(**character_summaries(
        rows, character_library_ids,
        character_names=_character_names(meta, rows),
        universe=_character_universe(meta), **params))


def get_run_character_detail(service, settings: Settings, run_id: str,
                             tt: str,
                             character_id: str) -> CharacterDetailOut:
    """角色明细（badcase 角色视图抽屉懒加载，spec §5.3）：角色元信息
    （meta.dataset.root 的 content.json 现读——root 缺失/读不了只降级
    character=None）+ top/misses/out_of_space 三表 + 角色过滤 trace（候选
    dir_path 从 run 自带库回填，movies/scenes 明细同款）；计分资格域 =
    meta.tag_universe（写侧 universe 同源，_character_universe——修复波
    I-2）；misses lost_at 按 (tag_id, "character", character_id) 复合键
    归因；未知 tt/character → 404。"""
    meta, rows = _character_run_read(settings, run_id)
    library, character_library_ids, library_names = _character_library_parts(
        settings, run_id)
    detail = character_detail(
        rows, tt, character_id, character_library_ids, library_names,
        universe=_character_universe(meta),
        content=_character_content((meta.get("dataset") or {}).get("root"),
                                   tt))
    if detail is None:
        raise HTTPException(
            status_code=404,
            detail=f"角色不在该 run 明细中：{tt!r}/{character_id!r}")
    _backfill_dir_paths(library, detail.get("trace"))
    return CharacterDetailOut(**detail)


def get_closed_config_defaults(service) -> ClosedConfigDefaultsOut:
    """评测起跑配置缺省值（closed-run-config Task 5）：`resolve_eval_config(
    service.settings, None)` 的评测缺省形态逐字段转 18 键 flat（键名同请求
    字段，enabled 映射自 confidence_enabled；scorer 组两键——臂选择键
    Phase 5 退役，v5 恒走；顶层 strategy 打标策略直取 config.strategy
    ——评测缺省恒 pipeline，多腿打分；inner_concurrency 为片内并发旋钮
    缺省值）；各组权重经 `_weights_str`
    落归一化最短十进制串。起跑表单的缺省值单一来源——与实际起跑解析同
    函数，展示值与生效值不可能漂移。"""
    config = resolve_eval_config(service.settings, None)
    return ClosedConfigDefaultsOut(
        recall_strategies=[{"type": spec.type, "top_k": spec.top_k}
                           for spec in (config.recall_strategies or ())],
        multiplier=config.recall_multiplier,
        per_dir_cap=config.recall_per_dir_cap,
        batch_size=config.batch_size,
        frame_budget=config.frame_budget,
        ranking_strategies=[spec.type
                            for spec in (config.ranking_strategies or ())],
        retention=config.retention,
        rrf_k=config.rrf_k,
        max_tags=config.max_tags,
        selection_threshold=config.selection_threshold,
        sf_weights=_weights_str(config.sf_weights),
        gate_threshold=config.gate_threshold,
        enabled=config.confidence_enabled,
        weights=_weights_str(config.confidence_weights),
        variance_tolerance=config.confidence_variance_tolerance,
        fusion_j=config.confidence_fusion_j,
        # scorer 组（closed-scorer phase1/2 Task 9；Phase 5 臂键退役）：
        # 评测缺省常量直读
        relevance_batch=config.relevance_batch,
        scorer_evi_weights=_weights_str(config.scorer_evi_weights),
        strategy=config.strategy,
        inner_concurrency=config.inner_concurrency,
    )


def get_run_config(settings: Settings, run_id: str) -> RunConfigOut:
    """run 起跑生效配置回读（closed-run-config Task 5）：meta.json 的
    `config` 键原样透出（起跑一次定格的三分组生效值全集），顶层
    `input_modality` 消融档位一并透出（起跑摘要补档位）。

    读侧容错（同 report/movies 口径，不 500）：`_run_dir` 守卫（路径
    越界 → 404）→ `_read_json_object`（meta 缺失/截断/非 dict → None）→
    `config` 键为 dict 才透出，否则 None（老 run 无此键是常态而非异常）；
    `input_modality` 为 str 才透出，老 run 无键 → None。"""
    run_dir = _run_dir(settings, run_id)
    if run_dir is None:
        raise HTTPException(status_code=404,
                            detail=f"评测 run 不存在：{run_id!r}")
    meta = _read_json_object(run_dir / "meta.json")
    config = meta.get("config") if meta is not None else None
    input_modality = meta.get("input_modality") if meta is not None else None
    llm_model = meta.get("llm_model") if meta is not None else None
    return RunConfigOut(
        config=config if isinstance(config, dict) else None,
        input_modality=(input_modality
                        if isinstance(input_modality, str) else None),
        llm_model=(llm_model if isinstance(llm_model, str) and llm_model
                   else None))


def list_library_files(service, dataset_root: str | None) -> LibraryFilesOut:
    """数据集根下顶层标签库 xlsx 枚举（闭环策略化 T7，标签库下拉数据源）：
    root 解析 = 参数 ?? 进程 override ?? settings（get_dataset_root 同源）；
    不存在/非目录 → 400；只列顶层 *.xlsx（不递归）、按文件名排序、仅基名。
    """
    root = (dataset_root if dataset_root
            else get_dataset_root(service).root)
    path = Path(root)
    if not path.is_dir():
        raise HTTPException(
            status_code=400,
            detail=f"数据集根目录不存在或不是目录：{root}")
    files = sorted(p.name for p in path.glob("*.xlsx") if p.is_file())
    return LibraryFilesOut(root=str(path), files=files)


# ---------------------------------------------------------------- 开放评测用例（open-eval Task 6）
#
# 与闭环同名函数逐条镜像：错误映射、`_run_dir` 守卫、读侧容错、白名单
def get_open_dataset_root(service) -> DatasetRootOut:
    if service.dataset_root_override is None and service.dataset_root_owner is not None:
        return get_dataset_root(service.dataset_root_owner)
    return get_dataset_root(service)


def set_open_dataset_root(service, root: str) -> DatasetRootOut:
    if not root or not Path(root).is_dir():
        raise HTTPException(
            status_code=400,
            detail=f"数据集根目录不存在或不是目录：{root}")
    if not (Path(root) / "data").is_dir():
        raise HTTPException(
            status_code=400,
            detail=f"数据集根目录下缺少 data 子目录：{root}")
    service.dataset_root_override = root
    return get_dataset_root(service)


def list_open_movies(service, dataset_root: str | None) -> list[MovieRefOut]:
    root = _resolve_dataset_root(service, dataset_root)
    return [MovieRefOut(tt=asset.asset_id, title=asset.title)
            for asset in DatasetReader(root).list_asset_summaries()]


def create_open_run(
    service,
    movies: dict,
    concurrency: int | None,
    *, policy: GenerationPolicy | None = None,
    modalities: Sequence[str] | None = None,
    generation_batch: OpenGenerationBatch | None = None,
    library_xlsx_path: str,
    dataset_root: str | None = None,
) -> RunCreatedOut:
    """开放评测起跑：从请求根目录或生效根目录扫描影片。"""
    root = _resolve_dataset_root(service, dataset_root)
    library = _load_eval_library(library_xlsx_path)
    try:
        run_id = service.start(
            movies,
            concurrency=(concurrency if concurrency is not None
                         else OPEN_DEFAULT_CONCURRENCY),
            library=library, dataset_root=root, modalities=modalities,
            policy=policy, generation_batch=generation_batch,
            library_xlsx_path=library_xlsx_path,
            library_xlsx_md5=_file_md5(library_xlsx_path))
    except OpenEvalValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except OpenRunBusyError as exc:  # 全形态合计 cap 达上限（含跨服务）
        raise HTTPException(status_code=409, detail=str(exc))
    return RunCreatedOut(run_id=run_id)


def list_open_runs(service) -> list[OpenRunSummaryOut]:
    """开放评测历史 run 摘要（磁盘扫描，started_at 降序；摘要五键无报告
    → None，history() 行已 None 安全——OpenRunSummaryOut 逐键直映射）。"""
    return [OpenRunSummaryOut(**row) for row in service.history()]


def get_open_run(service, run_id: str) -> OpenRunStateOut:
    """开放评测 run 进度详情（镜像 get_eval_run）：注册表优先（活值）；
    磁盘历史兜底（上一进程的 run/中断 run）；两处都没有 → 404。"""
    state = service.get(run_id)
    if state is not None:
        return OpenRunStateOut(**_run_state_out(state).model_dump(),
                               request_progress=getattr(state, "request_progress", None))
    row = next((r for r in service.history() if r["run_id"] == run_id), None)
    if row is None:
        raise HTTPException(status_code=404,
                            detail=f"评测 run 不存在：{run_id!r}")
    return OpenRunStateOut(run_id=row["run_id"], status=row["status"],
                       done=row["done"], total=row["total"],
                       failed=row["failed"], started_at=row["started_at"],
                       finished_at=row["finished_at"], error=row["error"],
                       request_progress=row.get("request_progress"))


def cancel_open_run(service, run_id: str) -> dict:
    """请求取消（镜像 cancel_eval_run）→ {ok}：受理 true（worker 不再提交
    新片，在途片跑完）；run 不存在或已终态 → false（幂等意图）。"""
    return {"ok": service.cancel(run_id)}


def retry_open_run(service, run_id: str) -> RunStateOut:
    """失败用例原地重试（open，eval-retry 2026-12）：D5——只重跑
    ok=False（produce 失败），review_error 片原样结转（rereview 领地）。

    错误映射（对齐 rereview_open_run）：达上限 → 409；非终态/守卫
    不符/老 run 无指纹/空集/材料不可读 → 400。响应 = 入场后的
    RunState（与 GET /open/runs/{id} 同形）。"""
    try:
        return _run_state_out(service.retry(run_id))
    except OpenRunBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except OpenEvalValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def rereview_open_run(service, run_id: str, *, wait=True) -> dict:
    """复用产出与材料快照，另存重评结果。

    错误映射：达上限（D6=A——重评审准入并入 cap 合计口径）→ 409；
    非终态/不存在 → 400。换评审模型或阈值后
    想看新口径效果时用，DB 零写入红线不变。"""
    try:
        return service.rereview(run_id, wait=wait)
    except OpenRunBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except OpenEvalValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def delete_open_run(service, run_id: str) -> dict:
    """删除终态 open run（磁盘产物 + 进程内注册表，镜像 delete_eval_run）。

    错误映射：活跃 run（含终态落盘窄窗口）→ 409 带原因；不存在/已删 →
    404（与 GET 未知 run 同口径，重复删除即 404）。只动
    open_eval_output_root 下本 run 目录，DB 零写入红线不变。"""
    try:
        ok = service.delete(run_id)
    except OpenRunActiveError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not ok:
        raise HTTPException(
            status_code=404,
            detail=f"评测 run 不存在：{run_id!r}")
    return {"ok": True}


def get_open_run_report(settings: Settings, run_id: str) -> dict:
    run_dir = _open_run_dir(settings, run_id)
    if run_dir is not None:
        # 终态 report.json 优先；运行中回落 live.json（按影片发布待评与评审完成两个状态），
        # 前端轮询即可查看评审进度。两者皆无 → 404。
        for name in ("report.json", "live.json"):
            try:
                report = json.loads((run_dir / name)
                                    .read_text(encoding="utf-8"))
            except (OSError, ValueError):
                report = None
            if isinstance(report, dict):
                if report.get("schema_version") != OPEN_REPORT_SCHEMA_VERSION:
                    raise HTTPException(status_code=410, detail="旧版开放评测报告已停用")
                return report
    raise HTTPException(status_code=404,
                        detail=f"该 run 无报告：{run_id!r}")


# 影片号形态守卫：诊断端点按 tt 拼文件名，只认 IMDb 号（防路径拼接越界）
_TT_RE = re.compile(r"tt\d+")


def _read_json_object(path: Path) -> dict | None:
    """读一份 JSON 对象产物；缺失/截断/非对象一律 None（读侧容错，不 500）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def get_open_movie_diagnostics(settings: Settings, run_id: str, tt: str) -> dict:
    """单片诊断：生产审计（audit/<tt>.json）+ 评审原始响应（review/<tt>.json）。

    整片产出为 0 时报告里没有任何标签行，用户看不到"候选为什么全被淘汰"；
    本用例把两份现场原样透出，前端据此渲染候选去向。tt 形态非法、run 越界
    或两份都没有 → 404。
    """
    run_dir = _open_run_dir(settings, run_id)
    if run_dir is None or not _TT_RE.fullmatch(tt):
        raise HTTPException(status_code=404,
                            detail=f"评测影片不存在：{run_id!r}/{tt!r}")
    audit = _read_json_object(run_dir / "audit" / f"{tt}.json")
    review = _read_json_object(run_dir / "review" / f"{tt}.json")
    if audit is not None and audit.get("version") != OPEN_PIPELINE_VERSION:
        raise HTTPException(status_code=410,detail="旧版开放生成审计已停用")
    if audit is None and review is None:
        raise HTTPException(status_code=404,
                            detail=f"该影片无诊断产物：{run_id!r}/{tt!r}")
    return {"tt": tt, "audit": audit, "review": review}


def get_open_run_file(settings: Settings, run_id: str, name: str) -> FileResponse:
    """开放评测产物下载（镜像 get_run_file）：白名单五件套（report.json
    走 /report 端点不在白名单）；白名单外 404；run 目录越界或文件不存在
    → 404。"""
    if name not in _FILE_WHITELIST:
        raise HTTPException(status_code=404,
                            detail=f"评测产物文件不存在：{name!r}")
    run_dir = _open_run_dir(settings, run_id)
    path = run_dir / name if run_dir is not None else None
    if path is None or not path.is_file():
        raise HTTPException(status_code=404,
                            detail=f"评测产物文件不存在：{name!r}")
    return FileResponse(path, filename=name)


# ---------------------------------------------------------------- 联网搜索评测用例
#
# 与开放同名函数逐条镜像（去评审链路）：错误映射、`_run_dir` 守卫、读侧
# 容错、白名单全部同款，差异只有两处——服务层换成 WebSearchEvalService
# （busy 409 含全形态合计 cap：detail 带活跃评测 run_id，probe 语义见
# websearch_service 模块 docstring）、读侧输出根换成
# settings.websearch_eval_output_root。数据集三别名不设新用例：websearch
# 路由与开放路由一样 Depends(get_closed_eval) 直调 dataset 用例。
# 无 rereview/diagnostics 用例——produce 统计型无评审段，无重评无单步
# 诊断产物。


def create_websearch_run(
    service,
    dataset: str | None,
    movies: dict,
    concurrency: int | None,
    *,
    policy: GenerationPolicy | None = None,
    library_xlsx_path: str,
    gt_path: str | None = None,
    dataset_root: str | None = None,
) -> RunCreatedOut:
    """联网搜索评测起跑（错误映射集中处）：输入
    路径 422（三路径校验，Task 10）→ 未知 dataset 404（推导口径）→
    服务层校验失败 400（选片越权/为空/并发非法/库未就绪/策略与工具校验
    失败）→ busy 409（自有活跃或任一对端活跃——detail 含活跃 run_id）。
    库来自 library_xlsx_path 的 xlsx 桥接（评测链零 DB）。
    并发度缺省时使用 WEBSEARCH_DEFAULT_CONCURRENCY。"""
    root, dataset_id, library, gt_explicit = _resolve_start_inputs(
        service, dataset, gt_path, dataset_root, library_xlsx_path)
    if not gt_explicit:
        _websearch_dataset_or_404(root, dataset_id)
    try:
        run_id = service.start(
            dataset_id, movies,
            concurrency=(concurrency if concurrency is not None
                         else WEBSEARCH_DEFAULT_CONCURRENCY),
            library=library, gt_path=gt_path, dataset_root=root,
            policy=policy,
            library_xlsx_path=library_xlsx_path,
            library_xlsx_md5=_file_md5(library_xlsx_path))
    except WebSearchEvalValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except WebSearchRunBusyError as exc:  # 全形态合计 cap：closed/open/websearch 合计达上限
        raise HTTPException(status_code=409, detail=str(exc))
    return RunCreatedOut(run_id=run_id)


def list_websearch_runs(service) -> list[WebSearchRunSummaryOut]:
    """联网搜索评测历史 run 摘要（磁盘扫描，started_at 降序；摘要五键无
    报告 → None，history() 行已 None 安全——WebSearchRunSummaryOut 逐键
    直映射）。"""
    return [WebSearchRunSummaryOut(**row) for row in service.history()]


def get_websearch_run(service, run_id: str) -> RunStateOut:
    """联网搜索评测 run 进度详情（镜像 get_open_run）：注册表优先（活值）；
    磁盘历史兜底（上一进程的 run/中断 run）；两处都没有 → 404。"""
    state = service.get(run_id)
    if state is not None:
        return _run_state_out(state)
    row = next((r for r in service.history() if r["run_id"] == run_id), None)
    if row is None:
        raise HTTPException(status_code=404,
                            detail=f"评测 run 不存在：{run_id!r}")
    return RunStateOut(run_id=row["run_id"], status=row["status"],
                       done=row["done"], total=row["total"],
                       failed=row["failed"], started_at=row["started_at"],
                       finished_at=row["finished_at"], error=row["error"])


def cancel_websearch_run(service, run_id: str) -> dict:
    """请求取消（镜像 cancel_open_run）→ {ok}：受理 true（worker 不再提交
    新片，在途片跑完）；run 不存在或已终态 → false（幂等意图）。"""
    return {"ok": service.cancel(run_id)}


def retry_websearch_run(service, run_id: str) -> RunStateOut:
    """失败用例原地重试（websearch，eval-retry 2026-12）。

    错误映射（对齐 rereview_open_run 同款）：达上限 → 409；非终态/
    守卫不符/老 run 无指纹/空集/材料不可读 → 400。响应 = 入场后的
    RunState（与 GET /websearch/runs/{id} 同形）。"""
    try:
        return _run_state_out(service.retry(run_id))
    except WebSearchRunBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except WebSearchEvalValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def delete_websearch_run(service, run_id: str) -> dict:
    """删除终态 websearch run（磁盘产物 + 进程内注册表，镜像
    delete_open_run）。

    错误映射：活跃 run（含终态落盘窄窗口）→ 409 带原因；不存在/已删 →
    404（与 GET 未知 run 同口径，重复删除即 404）。只动
    websearch_eval_output_root 下本 run 目录，DB 零写入红线不变。"""
    try:
        ok = service.delete(run_id)
    except WebSearchRunActiveError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not ok:
        raise HTTPException(
            status_code=404,
            detail=f"评测 run 不存在：{run_id!r}")
    return {"ok": True}


def get_websearch_run_report(settings: Settings, run_id: str) -> dict:
    """读取联网搜索评测报告 JSON。

    无报告/截断 → 404（读侧容错，不把非原子写序窗口打成 500）。终态
    report.json 优先；运行中回落 live.json（逐片增量发布，前端轮询即可
    看到产出逐片出现）。schema_version 不是当前版（3）→ 410 停用——v3
    起结果行/报告结构已变，旧 raw 不可重算，无惰性升级路径。"""
    run_dir = _websearch_run_dir(settings, run_id)
    if run_dir is not None:
        for name in ("report.json", "live.json"):
            try:
                report = json.loads((run_dir / name)
                                    .read_text(encoding="utf-8"))
            except (OSError, ValueError):
                report = None
            if isinstance(report, dict):
                if report.get("schema_version") != WEBSEARCH_REPORT_SCHEMA_VERSION:
                    raise HTTPException(
                        status_code=410,
                        detail="旧版联网搜索评测报告已停用")
                return report
    raise HTTPException(status_code=404,
                        detail=f"该 run 无报告：{run_id!r}")


def get_websearch_run_file(settings: Settings, run_id: str, name: str) -> FileResponse:
    """联网搜索评测产物下载（镜像 get_open_run_file）：白名单五件套
    （report.json 走 /report 端点不在白名单）；白名单外 404；run 目录
    越界或文件不存在 → 404。"""
    if name not in _FILE_WHITELIST:
        raise HTTPException(status_code=404,
                            detail=f"评测产物文件不存在：{name!r}")
    run_dir = _websearch_run_dir(settings, run_id)
    path = run_dir / name if run_dir is not None else None
    if path is None or not path.is_file():
        raise HTTPException(status_code=404,
                            detail=f"评测产物文件不存在：{name!r}")
    return FileResponse(path, filename=name)
