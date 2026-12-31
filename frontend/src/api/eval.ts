// 闭环评测 API：/eval/closed 路由族的类型契约与取数函数（端点数以后端
// eval.py 路由模块 docstring 为准，不在此重复计数——固定数字曾随端点
// 增加而过时）。类型形状与后端 tagplatform/api/routers/eval.py 的
// Pydantic 模型、closed_eval 组装的
// report.json 结构一致：后端 None（无报告/该档无有效影片/算不出）一律以
// null 透传，前端按「暂无」口径呈现（None≠0 纪律）；起跑可选项缺省即不
// 携带，由服务端回退默认网格/并发——per-run 三分组配置（closed-run-config
// 2026-12）同口径（未填字段/空组不携带，**0 与 false 显式值保留**），表单
// 缺省值角标数据源走 getConfigDefaults，run 起跑生效配置留痕回读走
// getRunConfig（进行中卡片/报告卡片的配置摘要）。产物文件下载走 <a href> 原生下载，
// fileUrl 只拼路径不请求——同源导航自带会话 cookie，且文件是二进制/文本
// 流而非 JSON，apiFetch 的 response.json() 不适用。
import { apiFetch } from './client'

/** 可评数据集视图（与后端 DatasetInfoOut 一致）：usable_movies 输出为
 * 数量（服务层是清单——列表页只要计数，选片清单走 listMovies）。
 * 交集口径已退役（数据集=gt 文件，列表零库依赖）。scope/n_scenes
 * （scene-closed-eval Phase 3a）：gt 形制与场景总数——scope 为 gt 列形
 * （content 闭环三列 / scene 场景四列 / character 角色四列，
 * character-closed-eval Task 7 前端类型跟进），n_scenes 为 Σ 每片场景数
 * （其余形制恒 null）。n_characters（character-closed-eval Task 6）：
 * 角色级数据集的角色总数（Σ 每片角色数），其余形制恒 null。 */
export interface DatasetInfo {
  id: string
  gt_path: string
  n_movies: number
  n_tags: number
  usable_movies: number
  /** gt 形制：content（内容级闭环三列）/ scene（场景级四列）/
   * character（角色级四列）。 */
  scope: 'content' | 'scene' | 'character'
  /** 场景级数据集的场景总数（Σ 每片场景数）；内容级数据集 → null。 */
  n_scenes: number | null
  /** 角色级数据集的角色总数（Σ 每片角色数）；其余形制 → null。 */
  n_characters: number | null
}

/** 影片引用（选片列表条目，与后端 MovieRefOut 一致）。 */
export interface MovieRef {
  tt: string
  title: string
}

/** 选片请求：mode（preset30 旧试点 30 固定 seed 抽样——旧载荷兼容 /
 * preset10 试点 10（闭环策略化 T7，拍板 10b）/ all / custom 显式清单），
 * ids 仅 custom 需要（越权/为空由服务层校验 → 400）。 */
export interface MovieSelection {
  mode: 'preset30' | 'preset10' | 'all' | 'custom'
  ids?: string[]
}

/** 召回策略条目（闭环策略化 2026-12-23，与后端 RecallStrategyIn 一致）：
 * type 六值词表；top_k 供向量/LLM 策略的 K（缺省 50——full/generate
 * 忽略）。 */
export interface ClosedRecallStrategy {
  type: 'full' | 'vector_global' | 'vector_per_dir' | 'llm_global'
    | 'llm_per_dir' | 'generate'
  top_k?: number
}

/** 召回段 per-run 覆盖（v2 策略化，键名与后端 ClosedRecallConfigRequest
 * 一致）：strategies 缺省=质量档 [向量全局+LLM全局]（拍板 9）；未填字段
 * （undefined/null）即不携带由服务端回落；**0 与 false 是合法显式值**
 * （frame_budget=0 纯文本臂）必须随载荷原样发出，前端不得按 falsy 过滤
 * （Review Focus 3）。v1 的 recall_mode/generate_recall 两键已随策略清单
 * 退役。 */
export interface ClosedRecallConfig {
  strategies?: ClosedRecallStrategy[]
  multiplier?: number
  per_dir_cap?: number
  batch_size?: number
  frame_budget?: number
}

/** 排序策略条目（闭环策略化，与后端 RankStrategyIn 一致）。llm_rank 腿
 * 专属三参数（统一比较式重排腿 2026-12-26）：input_domain/criterion/
 * top_k——仅 llm_rank 消费；input_domain=gated 需组合相关性估计（后端
 * 交叉校验三，未选相关性估计时仅 pool）。recall_order 召回序直通
 * （2026-12-28 对照臂）：仅 type 有效（多余参数服务层 400），须单独
 * 使用（组合/per_dir/挂载级在服务层校验五 400）。 */
export interface ClosedRankingStrategy {
  type: 'relevance_est' | 'llm_rank' | 'rerank_model' | 'recall_order'
  input_domain?: 'gated' | 'pool'
  criterion?: 'relevance' | 'audience'
  top_k?: number
}

/** 融合策略（加权融合 2026-12-26，与后端 FusionIn 一致）：rrf=缺省名次
 * 融合（与省略同义，服务端 rrf_k 生效）；weighted=加权分数融合
 * （score=Σ w_i·s_i，Sf 为主分槽位），weights 键=参与排序策略、缺省
 * 不携带=服务端默认表（双腿 sf0.9/llm0.1、三腿 sf0.8/0.1/0.1）、
 * 和=1 校验在服务端（400）。weighted 需组合相关性估计（交叉校验四）。 */
export interface ClosedRankingFusion {
  type: 'rrf' | 'weighted'
  weights?: Record<string, number>
}

/** 排序段 per-run 覆盖（v2 策略化）：strategies 缺省=质量档
 * [相关性估计+LLM排序]、retention 缺省 global（纯 top-M）、组内缺省
 * RRF k=60；rerank_model 为 rerank 策略的网关模型名（缺省服务端回落）；
 * 权重为逗号串 "a,b,c"（服务端 parse_weight_triple 按和归一）；
 * 未填即不携带，服务端回落。fusion（加权融合 2026-12-26）缺省不携带
 * =RRF。inner_concurrency 为片内并发旋钮（producer 锚点池 + confidence
 * 标签池共用一值）。 */
export interface ClosedRankingConfig {
  strategies?: ClosedRankingStrategy[]
  retention?: 'global' | 'per_dir'
  rrf_k?: number
  rerank_model?: string
  fusion?: ClosedRankingFusion
  max_tags?: number
  selection_threshold?: number
  sf_weights?: string
  gate_threshold?: number
  inner_concurrency?: number
}

/** 置信度段 per-run 覆盖（与后端 ClosedConfidenceConfigRequest 键名一致）：
 * enabled 映射 confidence_enabled——评测缺省 false（不回落 settings 开关，
 * D1 裁决），显式 false 是合法值必须保留；weights 串同 sf/evi 口径。 */
export interface ClosedConfidenceConfig {
  enabled?: boolean
  weights?: string
  variance_tolerance?: number
  fusion_j?: number
}

/** 评分臂 per-run 覆盖（closed-scorer Phase 1+2，键名与后端
 * ClosedScorerConfigRequest 一致）：臂选择键 `scorer` 已退役（2026-12-16
 * Phase 5）——v5 多维评分腿恒走（平契约 relevance + desc/dialogue/visual
 * 证据腿，全量打分），请求带 `scorer` 键在 API 层 422。scorer 组余两键：
 * relevance_batch（relevance 腿单批打分候选数）、scorer_evi_weights 为
 * 逗号串 "desc,dialogue,visual"（服务端按和归一——visual 位 0 时该模态
 * 不调用模型）。 */
export interface ClosedScorerConfig {
  relevance_batch?: number
  scorer_evi_weights?: string
}

/** 闭环评测打标策略词表：pipeline 多腿打分（召回 → 打分与门控 → 排序
 * 选择的既有管线，缺省）；direct 整库直选已于 2026-12-29 退役——类型仍
 * 含它仅为旧 run 的历史留痕/报告键读侧兼容（服务端不再接受起跑）。请求
 * 省略 strategy、历史留痕没有 strategy 键，一律按 pipeline 处理（兼容
 * 红线，服务端保证）。 */
export type ClosedStrategy = 'pipeline' | 'direct'

/** 起跑请求体（三路径输入，数据层重构 Task 10/13）：concurrency 缺省 →
 * 服务端默认并发。自定义 θ/K 档位已退役（报告重设计 2026-12-01：档位
 * 全局固定——用户 spec「启动阈值：档位只设置三档」；携带 thetas/ks 的旧
 * 客户端负载被后端忽略不报错）。
 * - `library_xlsx_path`（**必填**，类型层钉死）：标签库 xlsx 文件路径——
 *   评测链零 DB，库装配唯一来源就是这份 xlsx（不存在/解析失败 → 422 带明细）；
 * - `gt_path`：gt 文件路径（兼容可选——UI 不再填，选数据集即选真值，
 *   服务端按 `root/gt/{dataset}.csv` 推导；显式给出时以该文件为准）；
 * - `dataset_root`：数据集根（留空回落进程 override / settings；请求字段
 *   是优先级最高的第三个覆盖入口，一次性不持久化）；
 * - `recall`/`ranking`/`confidence`：per-run 配置三分组（closed-run-config
 *   2026-12），组内未填字段不携带 → 服务端回落；空组整组不携带。
 * gt_path/dataset_root 留空即不携带（服务端 None 语义同效）。 */
export interface StartRunRequest {
  dataset: string
  movies: MovieSelection
  concurrency?: number
  library_xlsx_path: string
  gt_path?: string
  dataset_root?: string
  recall?: ClosedRecallConfig
  ranking?: ClosedRankingConfig
  confidence?: ClosedConfidenceConfig
  scorer?: ClosedScorerConfig
  /** 打标粒度（scope-unification 2026-12）：挂载层级三值 list（词表与
   * 后端 Literal / 开放侧 OpenRunPolicyRequest 同源）——content（内容级）
   * / scene（场景级）/ character（角色级）；词表外值/空 list → 422。
   * 表单默认仅 ['content']（拍板 3-2）恒发，缺省不携带 → 服务端全三级。 */
  target_scopes?: ('content' | 'scene' | 'character')[]
  /** 打标策略（顶层键）：省略即多腿打分（兼容红线——旧客户端不带该键
   * 不受影响）。直选已于 2026-12-29 退役：词表仅 pipeline，其他值 → 422。 */
  strategy?: 'pipeline'
  /** 消融档位（2027-01）：plot（剧情）/ plot_dialogue（剧情+台词）/
   * plot_dialogue_frame（全量=缺省，现行为）。 */
  input_modality?: 'plot' | 'plot_dialogue' | 'plot_dialogue_frame'
}

/** run 进度快照（与后端 RunStateOut 一致）：done/total/failed/started_at
 * /finished_at 允许 null——磁盘兜底行（上一进程残留/损坏 meta）宁缺勿崩，
 * 不打成 500；finished_at 终态时刻，运行中/老 run → null。 */
export interface RunStatus {
  run_id: string
  status: string
  done: number | null
  total: number | null
  failed: number | null
  started_at: string | null
  finished_at: string | null
  error: string | null
}

/** 历史摘要行（与后端 RunSummaryOut 一致）：记录行五指标 = 固定口径
 * （报告重设计 2026-12-01，schema v2 版本门直取——旧 schema 报告/运行中
 * → 全 null 宁缺勿假，等迁移重算）：P@10(θ0.2) / R@10(θ0.8)（r10_n_valid
 * 为该格参与片数）/ P@10(N=3) / R@10(N=3)=交集/10（固k）/ nDCG@10
 * 三档(0.2,0.8)；error 为失败留痕（终态 failed 才有）；finished_at 终态
 * 时刻（老 run 无 → null）。evaluation_scope/p2/r2/ndcg2/hit2
 * （scene-closed-eval Phase 3a；character-closed-eval Task 7 扩角色级）：
 * 场景/角色级 run（schema 3 报告）行带粒度自描述与挂载四指标（θ0.8/K2
 * 主格直取——场景/角色同键），内容五键恒 null（粒度互斥不混排）；内容
 * run/老 run 不带这些键 → 缺省不渲染（pydantic 默认值，前端零影响）。 */
export interface RunSummary {
  run_id: string
  dataset_id: string | null
  status: string
  done: number | null
  total: number | null
  failed: number | null
  started_at: string | null
  finished_at: string | null
  error: string | null
  /** 消融档位留痕（2027-01）：老 run → null（「暂无」）。 */
  input_modality: 'plot' | 'plot_dialogue' | 'plot_dialogue_frame' | null
  /** 打标策略留痕（整库直选对照臂 2026-12-20，取自配置留痕）：该字段出现
   * 前的老 run → null——读侧按多腿打分处理（兼容红线），不是「暂无」。 */
  strategy?: ClosedStrategy | null
  p10: number | null
  r10: number | null
  r10_n_valid: number | null
  p10_n3: number | null
  r10_n3: number | null
  ndcg10_graded: number | null
  /** 粒度自描述（scene-closed-eval Phase 3a；character-closed-eval Task 7
   * 扩 'character'）：场景/角色级 run 带；内容 run /老 run → null/缺省
   * （None=内容级口径，展示层不占位）。 */
  evaluation_scope?: 'content' | 'scene' | 'character' | null
  /** 挂载点四指标（θ0.8/K2 主格直取）：仅场景/角色级 run（character 级
   * Task 7 起同键复用）；null=算不出（None≠0，前端「暂无」）。 */
  p2?: number | null
  r2?: number | null
  ndcg2?: number | null
  hit2?: number | null
}

/** θ×K 网格单格（report.json grid 行，schema v2）：纯集合指标 P/R——
 * nDCG 已迁独立节（格内 ndcg/ndcg_ci 退役）；指标 null 表示该 θ 下无有效
 * 影片（None≠0）；CI 为逐样本自举百分位区间 [lo, hi]。 */
export interface GridRow {
  theta: number
  k: number
  n_valid: number
  precision: number | null
  recall: number | null
  precision_ci: [number, number] | null
  recall_ci: [number, number] | null
  precision_random: number | null
  recall_random: number | null
}

/** N×K 网格单格（report.json n_grid 行，口径统一 2026-12-02）：与 θ×K
 * 网格同形（relevant set = 名次窗）——p = 交集/K（固定分母）、r = 交集/
 * 实际窗大小（真值数量，稠密 gt 下 = 交集/(N·K)）；hits = 全 run 命中总数
 * （对账锚）。 */
export interface NGridRow {
  k: number
  n: number
  n_valid: number
  p: number | null
  p_ci: [number, number] | null
  r: number | null
  r_ci: [number, number] | null
  hits: number
  p_random: number | null
  r_random: number | null
}

/** nDCG 节单行（连续）：IDCG≤0 的片剔出（n_valid 随降）；ndcg_random 为
 * 解析随机期望（均值增益×折扣和/IDCG）。 */
export interface NdcgRow {
  k: number
  n_valid: number
  ndcg: number | null
  ndcg_ci: [number, number] | null
  ndcg_random: number | null
}

/** nDCG 节分级行（三档 0/1/2 增益，lo/hi 为分级门）。 */
export interface GradedNdcgRow extends NdcgRow {
  lo: number
  hi: number
}

/** nDCG 节（schema v2）：continuous + graded 两表。 */
export interface NdcgSection {
  continuous: NdcgRow[]
  graded: GradedNdcgRow[]
}

/** 闭环评测报告（GET /runs/{id}/report，report.json 原样透出，schema v2
 * 与后端 assemble_report 结构一致）：banner/warning 为部分口径提示（全量
 * → null）；baselines.prior 与系统同机制三节（格值可比）；note 为银标准
 * 警示，展示恒不可省。**旧 schema 容错**：n_grid/ndcg 键可选缺失
 * （旧报告 → 前端各节「暂无」）；baselines.prior 旧形态为裸数组——运行
 * 时以「非 dict → 先验行暂无」容错。**粒度自描述**（scene-closed-eval
 * Phase 4c；character-closed-eval Task 8 扩角色级）：挂载级 run 的报告是
 * schema 3 异形（SceneReport，场景/角色两粒度同构复用）——本类型只在
 * evaluation_scope 为 'scene'/'character' 之外时消费，挂载分支由
 * ClosedEvalReport 组件按 SceneReport 整体消费（边界一次转型）；内容级/
 * 老 run 报告无此键（缺省=content 口径）。 */
export interface ClosedEvalReport {
  schema: number
  /** 评测粒度（schema 3 才有）：'scene'/'character' → 整体按 SceneReport
   * 分发渲染（scope 透传 mount 视图）。 */
  evaluation_scope?: 'content' | 'scene' | 'character' | null
  banner: string | null
  sample_accounting: {
    total: number
    ok: number
    failed: number
    invalid: number
    no_gt: number
  }
  grid: GridRow[]
  n_grid?: NGridRow[]
  ndcg?: NdcgSection
  baselines: {
    prior: {
      grid: GridRow[]
      n_grid?: NGridRow[]
      ndcg?: NdcgSection
    }
  }
  coverage: {
    min: number | null
    median: number | null
    max: number | null
    values: number[]
  }
  spearman: {
    macro: number | null
    per_movie: { tt: string; spearman: number | null }[]
  }
  failed_movies: { tt: string; error: string }[]
  warning: string | null
  calibre: {
    llm_model: string
    embedding_model: string
    prompt_version: string | null
    input_modality: string | null
    library_version: string | null
    dataset_id: string | null
    gt_sha8: string | null
  }
  /** 打标策略（整库直选对照臂 2026-12-20）：只有直选 run 的报告带该键
   * （值恒为 "direct"）；多腿打分 run 与没有留痕的旧 run 没有这个键——读侧
   * 以「键存在」判定直选报告，据此展示排序指标口径说明。 */
  strategy?: 'direct'
  note: string
}

/** 产物文件名（后端 files 端点白名单五件套；report.json 有专用 /report
 * 端点、不在白名单——结构化读走 getReport，文件端点只供下载原始产物）。 */
export type EvalFileName =
  | 'report.md'
  | 'metrics.csv'
  | 'raw_results.json'
  | 'meta.json'
  | 'progress.jsonl'

/** 可评数据集列表（畸形 gt 已在扫描层跳过；数据集=gt 文件，零库依赖）。 */
export function listDatasets(): Promise<DatasetInfo[]> {
  return apiFetch<DatasetInfo[]>('/api/v1/eval/closed/datasets')
}

/** 数据集的 usable 影片清单（选片列表用）；未知 dataset → 404。 */
export function listMovies(datasetId: string): Promise<MovieRef[]> {
  return apiFetch<MovieRef[]>(`/api/v1/eval/closed/datasets/${datasetId}/movies`)
}

/** 当前生效的数据集根（override ?? .env 默认）与是否默认（重启后
 * override 消失 → 回落默认、is_default=true）。 */
export interface DatasetRootInfo {
  root: string
  is_default: boolean
}

/** 设置数据集根（进程内 override，重启回落 .env 默认）。校验失败 → 400
 * （目录不存在/非目录/扫描零有效数据集，detail 经 ApiError.message 透出）；
 * 返回应用后的生效值与 is_default。 */
export function setDatasetRoot(root: string): Promise<DatasetRootInfo> {
  return apiFetch<DatasetRootInfo>('/api/v1/eval/closed/dataset-root', {
    method: 'POST',
    body: JSON.stringify({ root }),
  })
}

/** 当前生效的数据集根（页面「当前生效」展示的服务端真相）。 */
export function getDatasetRoot(): Promise<DatasetRootInfo> {
  return apiFetch<DatasetRootInfo>('/api/v1/eval/closed/dataset-root')
}

/** 起跑配置缺省值（GET /config-defaults，closed-run-config 2026-12）：18 键
 * flat，键名与起跑请求三分组字段一致（enabled 映射 confidence 的开关；
 * closed-scorer 评分臂键 2026-12-16 Phase 5 退役——v5 恒走，defaults 不
 * 再含 scorer 臂值键，余 relevance_batch/scorer_evi_weights 两键；顶层
 * strategy 为打标策略缺省，整库直选对照臂 2026-12-20；inner_concurrency
 * 为片内并发旋钮缺省值——producer 锚点池与 confidence 标签池共用）；
 * 值为服务端 `resolve_eval_config(settings, None)` 的评测缺省形态——
 * enabled=false（D1：不回落 settings 开关）、sf_weights/gate_threshold/
 * max_tags 取常量（D2）；三组权重为归一最短十进制逗号串（"0.2,0.5,0.3"
 * 款式）。起跑表单「默认值」角标的单一数据源——与实际起跑解析同函数，
 * 展示值与生效值不漂移。 */
export interface ClosedConfigDefaults {
  /** 打标策略缺省值：评测缺省形态恒为 pipeline（多腿打分）。 */
  strategy: ClosedStrategy
  /** v2 策略化缺省（闭环策略化 T7）：质量档（拍板 9）——召回两策略
   * {type, top_k}、排序两策略名、全局保留、RRF k=60。 */
  recall_strategies: ClosedRecallStrategy[]
  multiplier: number
  per_dir_cap: number
  batch_size: number
  frame_budget: number
  ranking_strategies: ClosedRankingStrategy['type'][]
  retention: 'global' | 'per_dir'
  rrf_k: number
  max_tags: number
  selection_threshold: number
  sf_weights: string
  gate_threshold: number
  enabled: boolean
  weights: string
  variance_tolerance: number
  fusion_j: number
  relevance_batch: number
  scorer_evi_weights: string
  /** 片内并发缺省（settings.closed_inner_concurrency，评测缺省 4）：
   * 「片内并发」表单项默认值角标数据源。 */
  inner_concurrency: number
}

/** 起跑配置缺省值端点（新建表单角标数据源）；拉取失败由调用方降级占位
 * 文案，不阻塞表单。 */
export function getConfigDefaults(): Promise<ClosedConfigDefaults> {
  return apiFetch<ClosedConfigDefaults>('/api/v1/eval/closed/config-defaults')
}

/** run 起跑生效配置分组（GET /runs/{id}/config 的 config 键形状，
 * closed-run-config 2026-12）：与后端 meta_config 留痕键名一致——顶层
 * target_scopes（scope-unification 2026-12，打标粒度）不属分组（粒度
 * 作用于全链），list 形留痕与请求字段同名同序，老 run 无键 / None（全
 * 三级口径）→ undefined/null；recall
 * 10 键（mode/multiplier/per_dir_cap/batch_size/frame_budget/generate_recall
 * /generate_recall_count/generate_recall_min_cos/recall_lambda/
 * recall_top_k_per_type，含不可配但留痕的 λ/生成腿/global 臂）、ranking 5 键
 * （max_tags/selection_threshold/sf_weights/gate_threshold）、
 * confidence 4 键（enabled/weights/variance_tolerance/fusion_j）、scorer
 * 2 键（relevance_batch/scorer_evi_weights，closed-scorer 2026-12——
 * **可选**：Phase 1+2 合入前的旧 run meta 无此组；Phase 5 起臂选择退役，
 * scorer 键恒留痕 "v5"，旧 run 为 "legacy"——读侧两种值照常渲染）；三组权重为
 * 归一最短十进制逗号串（"0.45,0.3,0.25" 款式，无尾随零）。组内以
 * Record<string, unknown> 泛型消费（摘要组件逐键泛渲染，键集演进不破
 * 前端——未知键回退原键名）。 */
export interface RunConfigGroups {
  /** 配置块版本（闭环策略化）：2 = v2 策略清单（recall.strategies/
   * ranking.strategies/retention/rrf_k），缺省（旧 run）= v1 形状——
   * 摘要读侧按版本分流渲染。 */
  version?: number
  /** 打标粒度留痕（scope-unification 2026-12）：摘要读侧缺键/null →
   * 不渲染该行（None=全三级，展示层不占位）。 */
  target_scopes?: string[] | null
  /** 打标策略留痕（整库直选对照臂 2026-12-20）：顶层键，与 target_scopes
   * 同级、不属分组；该字段出现前的老 run 无键 / None → undefined/null，
   * 读侧按 pipeline（多腿打分）展示（兼容红线）。 */
  strategy?: ClosedStrategy | null
  recall: Record<string, unknown>
  ranking: Record<string, unknown>
  confidence: Record<string, unknown>
  scorer?: Record<string, unknown>
}

/** run 起跑生效配置回读（meta.json 的 config 键原样透出，起跑一次定格的
 * 生效值全集；顶层 input_modality 消融档位与 llm_model（闭环策略化 T7）
 * 一并透出——起跑摘要补档位/模型名）：
 * 老 run / meta 缺失 / 截断 / config 非 dict → {config: null, input_modality:
 * null, llm_model: null}（读侧容错不 500）；未知 run → 404。前端 null 整节
 * 「暂无（旧 run 未留痕）」。 */
export function getRunConfig(
  runId: string,
): Promise<{ config: RunConfigGroups | null; input_modality: string | null; llm_model: string | null }> {
  return apiFetch<{ config: RunConfigGroups | null; input_modality: string | null; llm_model: string | null }>(
    `/api/v1/eval/closed/runs/${runId}/config`)
}

/** 数据集根下顶层标签库 xlsx 枚举（闭环策略化 T7，标签库下拉数据源）：
 * root 缺省回落生效根；root 不存在 → 400。 */
export interface LibraryFiles {
  root: string
  files: string[]
}

export function listLibraryFiles(datasetRoot?: string): Promise<LibraryFiles> {
  const query = datasetRoot !== undefined && datasetRoot !== ''
    ? `?dataset_root=${encodeURIComponent(datasetRoot)}`
    : ''
  return apiFetch<LibraryFiles>(`/api/v1/eval/closed/library-files${query}`)
}

/** 起跑：返回受理 run_id（进度经 getRun 轮询）。错误映射：三路径输入 422
 * （库文件不存在/解析失败、gt 缺失或文件不存在、数据集根非目录——detail
 * 带路径/明细，表单区透出）、未知 dataset（推导口径）→ 404、校验失败
 * （选片越权/库未就绪/零交集/并发非法，含 per-run 配置——权重串等在
 * 编排层经 resolve_eval_config 把关）→ 400、已有活跃 run → 409
 * （detail 含占用的 run_id，均经 ApiError.message 透出后端 detail）。 */
export function startRun(req: StartRunRequest): Promise<{ run_id: string }> {
  return apiFetch<{ run_id: string }>('/api/v1/eval/closed/runs', {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** 历史 run 摘要（磁盘扫描，started_at 降序；摘要档无 → null）。 */
export function listRuns(): Promise<RunSummary[]> {
  return apiFetch<RunSummary[]>('/api/v1/eval/closed/runs')
}

/** run 进度详情：注册表优先（活值）、磁盘历史兜底（上一进程的 run/
 * 中断 run）；两处都没有 → 404。 */
export function getRun(runId: string): Promise<RunStatus> {
  return apiFetch<RunStatus>(`/api/v1/eval/closed/runs/${runId}`)
}

/** 请求取消 → ok：受理 true（worker 不再提交新片，在途片跑完）；run
 * 不存在或已终态 → false（幂等意图，重复取消不报错）。 */
export function cancelRun(runId: string): Promise<{ ok: boolean }> {
  return apiFetch<{ ok: boolean }>(`/api/v1/eval/closed/runs/${runId}/cancel`, {
    method: 'POST',
  })
}

/** 失败用例原地重试（eval-retry 2026-12）：失败片与未跑余量片重跑、
 * 成功片结转——响应 = 入场后的 run 进度（与 getRun 同形，直接进
 * activeRuns 轮询）；达上限 → 409、守卫/老 run/空集 → 400（detail 经
 * ApiError.message 透出）。 */
export function retryRun(runId: string): Promise<RunStatus> {
  return apiFetch<RunStatus>(`/api/v1/eval/closed/runs/${runId}/retry`, {
    method: 'POST',
  })
}

/** 删除终态 run（磁盘产物 + 进程内注册表）→ {ok: true}；运行中（含终态
 * 落盘窄窗口）→ 409 detail 带原因；不存在/已删 → 404（重复删除即 404，
 * 与 getRun 未知 run 同口径）。经 ApiError.message 透出后端 detail。 */
export function deleteRun(runId: string): Promise<{ ok: boolean }> {
  return apiFetch<{ ok: boolean }>(`/api/v1/eval/closed/runs/${runId}`, {
    method: 'DELETE',
  })
}

/** 报告 JSON（report.json 原样透出）：无报告/截断 → 404（meta→raw→report
 * 写序的非原子窗口，读侧容错不抛 500）。 */
export function getReport(runId: string): Promise<ClosedEvalReport> {
  return apiFetch<ClosedEvalReport>(`/api/v1/eval/closed/runs/${runId}/report`)
}

/** 产物下载路径（白名单五件套）：纯路径拼接供 <a href>/window.open 使用，
 * 不经 apiFetch（非 JSON 响应）。 */
export function fileUrl(runId: string, name: EvalFileName): string {
  return `/api/v1/eval/closed/runs/${runId}/files/${name}`
}

// ---------------------------------------------------------------- 单片明细（badcase 视图）

/** 漏斗十键计数（与后端 FunnelCountsOut 一致，全 number）：n_recall 召回
 * 在册、n_mentioned 给过适用度、n_kept/n_gate/n_unmountable/n_m_cap 为四类
 * 结局分流计数（unmentioned 不单设键，= n_recall − 其余四类）；n_fabricated
 * 编造条数、n_batches 批次数、parse_retries 重试批次数、max_tags 全局输出
 * 上限 M。trace 缺失（老 run）→ 整体 null「暂无」（None≠0）。 */
export interface FunnelCounts {
  n_recall: number
  n_mentioned: number
  n_kept: number
  n_gate: number
  n_unmountable: number
  n_m_cap: number
  n_fabricated: number
  n_batches: number
  parse_retries: number
  max_tags: number
}

/** 单片摘要行（与后端 MovieSummaryRowOut 一致）：五指标 float | null
 * （None=算不出——失败片/无交集/θ-空相关集/全零分级增益，前端「暂无」，
 * None≠0）；行序由服务层给出（失败置顶 → p_at_k 升序 → null 垫底 → 同分
 * 按 tt），前端不重排；funnel 为漏斗十键计数（新 run 且 raw 行带 trace
 * 才有；老 run/失败片 → null「暂无」）；scene_scope 为场景池口径
 * （gt=GT 场景 / highlight=高光场景 / all=全场景·无高光回退——闭环优化
 * 2027-01）：老 run/失败片 → null「暂无」，不参与排序。 */
export interface MovieSummaryRow {
  tt: string
  title: string
  ok: boolean
  error: string | null
  spearman: number | null
  p_at_k: number | null
  r_at_k: number | null
  p_n_at_k: number | null
  r_n_at_k: number | null
  ndcg_at_k: number | null
  elapsed_ms: number
  n_produced: number
  n_relevant: number
  funnel: FunnelCounts | null
  scene_scope: string | null
}

/** 单片摘要包层（与后端 MovieSummaryOut 一致，报告重设计 2026-12-01
 * 门参化）：theta1/theta2/k/n 为实际取值（query 参数或常量缺省
 * 0.2/0.8/10/3，与记录行同源）；thetas/ks/ns 回传常量档（选择器选项
 * 源）。前端表头按这些键拼字面量（P@{k}(θ{theta1}) / R@{k}(θ{theta2})
 * / P@{k}(N{n}) / nDCG@{k}）。 */
export interface MovieSummaryPayload {
  theta1: number
  theta2: number
  k: number
  n: number
  thetas: number[]
  ks: number[]
  ns: number[]
  rows: MovieSummaryRow[]
}

/** 门参四参（getRunMovies/getRunMovieDetail 的可选 query，报告重设计
 * 2026-12-01）：k/theta1/theta2/n 各自独立，未传字段不携带（服务端按
 * 常量缺省 10/0.2/0.8/3；非法值 400 带合法值清单）。 */
export interface MetricParams {
  k?: number
  theta1?: number
  theta2?: number
  n?: number
}

/** 单条证据明细（与后端 EvidenceItemOut 一致；形状对齐审核侧
 * ReviewEvidence——EvidenceCard 可直接消费）。 */
export interface EvidenceItem {
  scene_id: string
  start_ms: number
  end_ms: number
  description: string
  /** 联网搜索证据的来源链接（场景证据无 url → 缺省 null）。 */
  url?: string | null
}

/** 计分清单条目（与后端 ProducedTagOut 一致，GT 空间内按 -sf 序）：双
 * hit 门——hit_theta1 = gt_score 非 null 且 ≥ theta1（P@K(θ1) 命中）、
 * hit_n = ∈名次窗 top-n·k（P@K(N) 命中）；tag_name 沿用产出原文
 * （null → 前端回退 tag_id）；confidence 允许 null（置信度计算关闭的 run
 * 不产出该值——closed-run-config 2026-12 前端核对，null → 「暂无」，None≠0）。
 * Phase 3 实例维度：target_type（content/scene/character 挂载粒度）+
 * target_id（场景 id / 角色 id，content 级为 null）+ evidence（代表实例
 * 的证据列表，EvidenceCard 消费）；多实例明细见 MovieDetail.instances。 */
export interface ProducedTag {
  tag_id: string
  tag_name: string | null
  sf: number
  confidence: number | null
  evidence_count: number
  gt_score: number | null
  hit_theta1: boolean
  hit_n: boolean
  target_type: string
  target_id: string | null
  evidence: EvidenceItem[]
}

/** 空间外产出条目（与后端 OutOfSpaceTagOut 一致）：不在本批 GT 空间，
 * 不计分只列名。 */
export interface OutOfSpaceTag {
  tag_id: string
  tag_name: string | null
  sf: number
}

/** 漏检条目（与后端 MissTagOut 一致，报告重设计语义：**相关 ∧ 不在系统
 * top-K**，含产出但排序在 K 外）：一表双标记——miss_theta2（gt≥θ2 ∧
 * ∉top-K）、miss_n（∈名次窗 ∧ ∉top-K），任一命中即入表；服务端按 gt 分
 * 降序；tag_name 从当前标签库回填（库缺该标签 → null → 前端回退
 * tag_id）；lost_at 为丢失环节（kept_below_k/unrecalled/unmentioned/gate/
 * unmountable/m_cap）或 null——trace 缺失（老 run）与不自洽防御同走
 * null（None≠0，没数据≠没召回），前端做中文映射。 */
export interface MissTag {
  tag_id: string
  tag_name: string | null
  gt_score: number
  miss_theta2: boolean
  miss_n: boolean
  lost_at: string | null
}

/** 召回候选踪迹行（与后端 TraceCandidateOut 一致，服务端序=召回序）：
 * 身份/目录/召回分/批次序入册定死；结局三字段 resolve 回填——unmentioned
 * 候选的 applicability/sf 双 null（「未提及」无显式上报点）、gate 候选 sf
 * null（门控丢弃点不算终分）。outcome 五值枚举 kept|unmentioned|gate|
 * unmountable|m_cap，前端做中文映射。Phase 3 多实例：target_type/
 * target_id 实例维度（content 级 target_id 为 null；同标签多实例在
 * 踪迹表逐实例成行）。 */
export interface TraceCandidate {
  tag_id: string
  tag_name: string | null
  dir_id: string
  dir_path?: string | null
  recall: number | null
  batch: number | null
  target_type: string
  target_id: string | null
  outcome: string
  applicability: number | null
  sf: number | null
}

/** 批次追踪行（与后端 TraceBatchOut 一致）：parse_retried=首败重试成功；
 * 原始输出不在此行（只存 llm_raw 文件、走 movieRawUrl 下载，不进 API 载荷）。 */
export interface TraceBatchEvent {
  dir_id: string
  batch: number
  n: number
  parse_retried: boolean
}

/** 单片管线追踪包层（与后端 MovieTraceOut 一致）：counts=漏斗十键（与摘要
 * 行 funnel 同数）；candidates 服务端序=召回序；batches 批次序；fabricated
 * 按判定出现次序累积不去重；max_tags 与 counts.max_tags 同值冗余透出（服务
 * 层组装形状如此）。stage_usage 为四阶段 token 用量（旧 run 无此键 → 空
 * 对象，按缺阶段=零处理）。老 run/失败片 → 整体 null「暂无」（None≠0）。 */
export interface StageUsage {
  calls: number
  prompt_tokens: number
  completion_tokens: number
}

/** 单阶段 LLM 调用耗时（与后端 StageTimingOut 一致）：total/min/max
 * 毫秒。延迟为客户端端到端口径（含排队与重试退避）。 */
export interface StageTiming {
  calls: number
  total_ms: number
  min_ms: number
  max_ms: number
}

export interface MovieTrace {
  counts: FunnelCounts
  candidates: TraceCandidate[]
  batches: TraceBatchEvent[]
  fabricated: string[]
  max_tags: number
  stage_usage: Record<string, StageUsage>
  stage_timing: Record<string, StageTiming>
}

/** 全实例明细行（与后端 InstanceTagOut 一致，Phase 3 拍板 6：明细层
 * 保留同标签全部实例不去重；计分清单走代表制）。in_gt_space 标志该实例
 * 的标签是否在 GT 空间（空间外实例不参与计分，仅明细展示）。 */
export interface InstanceTag {
  tag_id: string | null
  tag_name: string | null
  sf: number | null
  target_type: string
  target_id: string | null
  evidence: EvidenceItem[]
  in_gt_space: boolean
}

/** 单片明细（与后端 MovieDetailOut 一致）：produced/out_of_space/misses 三
 * 表；失败片三表全空、error 原样（前端不为其发明细请求）；theta1/theta2/
 * k/n 与摘要包层同源（明细侧双 hit/misses 分类用全部门参）；trace 为管线
 * 追踪包层（成功片且 raw 行带 trace 才组装）或 null——null 一律「暂无」。
 * Phase 3：instances 为全实例明细（同标签多实例各占一行；老 run 无该
 * 表 → 空数组）。 */
export interface MovieDetail {
  tt: string
  title: string
  ok: boolean
  error: string | null
  elapsed_ms: number
  theta1: number
  theta2: number
  k: number
  n: number
  produced: ProducedTag[]
  out_of_space: OutOfSpaceTag[]
  misses: MissTag[]
  instances: InstanceTag[]
  trace: MovieTrace | null
}

/** 门参 query 拼接（报告重设计 2026-12-01）：未传/空对象 → 无 query
 * （服务端常量缺省 10/0.2/0.8/3）。 */
function metricQuery(params?: MetricParams): string {
  if (!params) return ''
  const search = new URLSearchParams()
  if (params.k !== undefined) search.set('k', String(params.k))
  if (params.theta1 !== undefined) search.set('theta1', String(params.theta1))
  if (params.theta2 !== undefined) search.set('theta2', String(params.theta2))
  if (params.n !== undefined) search.set('n', String(params.n))
  const qs = search.toString()
  return qs ? `?${qs}` : ''
}

/** run 的逐片摘要（badcase 视图主表，读盘现算）：无单片明细（运行中/产物
 * 缺失）→ 404，detail 经 ApiError.message 透出；门参四参可选（非法值
 * 400 带合法值清单）。 */
export function getRunMovies(
  runId: string,
  params?: MetricParams,
): Promise<MovieSummaryPayload> {
  return apiFetch<MovieSummaryPayload>(
    `/api/v1/eval/closed/runs/${runId}/movies${metricQuery(params)}`)
}

/** 单片明细（摘要行展开懒加载）：未知 tt → 404（detail 经 ApiError.message
 * 透出）；门参同摘要端点（produced 双 hit / misses 双门分类）。 */
export function getRunMovieDetail(
  runId: string,
  tt: string,
  params?: MetricParams,
): Promise<MovieDetail> {
  return apiFetch<MovieDetail>(
    `/api/v1/eval/closed/runs/${runId}/movies/${tt}${metricQuery(params)}`)
}

/** 单片 LLM 原始输出下载路径（llm_raw/{tt}.json，FileResponse 直下）：纯路径
 * 拼接同 fileUrl 模式，不经 apiFetch（非 JSON 响应）。但 404 会开浏览器错误
 * 页——调用方走 fetch+blob（同源请求自带会话 cookie）而非 <a> 直链。 */
export function movieRawUrl(runId: string, tt: string): string {
  return `/api/v1/eval/closed/runs/${runId}/movies/${tt}/llm-raw`
}

// ---------------------------------------------------------------- 场景读侧（badcase 场景视图，scene-closed-eval Phase 3b）

/** 场景摘要行（与后端 SceneSummaryRowOut 一致，badcase 场景视图主表行）：
 * 四指标 float | null——θ-空相关集/无交集/失败片 → null（None=算不出，
 * 前端「暂无」，与逐片摘要行同纪律）；hit_at_k 为 boolean（该 θ 下至少
 * 命中一个 ≥θ 标签，null 同四指标口径）；n_produced 为该场景挂载产出
 * 条数（含空间外）；n_relevant 为场景 gt∩库 ≥θ 计数（失败片也照数）。
 * 行序由服务层给出（失败置顶 → p_at_k 升序 → null 垫底 → tt/scene_id
 * 字典序），前端不重排。 */
export interface SceneSummaryRow {
  tt: string
  title: string | null
  scene_id: string
  ok: boolean | null
  n_produced: number
  n_relevant: number
  p_at_k: number | null
  r_at_k: number | null
  ndcg_at_k: number | null
  hit_at_k: boolean | null
  elapsed_ms: number | null
}

/** 场景摘要包层（与后端 SceneSummaryOut 一致，恰三键）：theta/k 为实际
 * 取值（query 参数或缺省主格 SCENE_PRIMARY 0.8/2）。 */
export interface SceneSummaryPayload {
  theta: number
  k: number
  rows: SceneSummaryRow[]
}

/** 场景元信息（与后端 SceneInfoOut 一致）：meta.dataset.root 现读
 * content.json 的场景时间区间与描述（证据锚定的统一内容 JSON 场景区间）；
 * root 缺失/读不了/场景不在 content → 整体 null（None≠0「暂无」，元信息
 * 失败不弄挂端点）。 */
export interface SceneInfo {
  scene_id: string
  start_ms: number
  end_ms: number
  description: string
}

/** 场景 Top-K 产出行（与后端 SceneTopTagOut 一致）：rank 1 起；gt_score
 * 为场景级 GT 原分（本场景 gt 无该标签 → null——gt_space 计分资格不等于
 * 本场景相关，占坑不命中）；hit = gt_score ≥ θ 门；evidence 随产出实例
 * 原样透出（复用单片明细侧 EvidenceItem 形状，EvidenceCard 直接消费）。 */
export interface SceneTopTag {
  rank: number
  tag_id: string
  tag_name: string | null
  sf: number | null
  gt_score: number | null
  hit: boolean
  evidence: EvidenceItem[]
}

/** 场景漏检行（与后端 SceneMissTagOut 一致）：≥θ 相关 ∧ 不在系统 top-K
 * （R@K 语义的漏检面）；lost_at 为丢失环节——outcome 按
 * (tag_id, "scene", scene_id) 复合键归因（同标签跨场景结局互不串扰：他
 * 场景 kept 不掩护本场景 unrecalled），语义同单片 MissTag.lost_at——
 * trace 缺失（老 run）→ null（None≠0，没数据≠没召回），前端做中文映射。 */
export interface SceneMissTag {
  tag_id: string
  tag_name: string | null
  gt_score: number
  lost_at: string | null
}

/** 场景过滤后的候选踪迹（与后端 SceneTraceOut 一致）：candidates 为该场景
 * 挂载（target_type=="scene" ∧ target_id==scene_id）的候选行（复用
 * TraceCandidate，服务端序=召回序）；counts 为过滤子集的漏斗十键（复用
 * FunnelCounts——n_recall/n_kept/... 为场景级口径，n_batches/parse_retries
 * /max_tags 沿用影片级上下文，批次与编造不挂场景维度）。trace 缺失
 * （老 run/失败片）→ 整体 null「暂无」（None≠0）。 */
export interface SceneTrace {
  counts: FunnelCounts
  candidates: TraceCandidate[]
}

/** 场景明细（与后端 SceneDetailOut 一致，badcase 场景视图抽屉懒加载）：
 * scene 元信息 + top/misses/out_of_space/trace（out_of_space 复用单片
 * OutOfSpaceTag）五区；失败片三表全空、error 原样、trace=null（scene 元
 * 信息照常——数据集元信息与 run 成败无关）；theta/k 为实际取值（缺省
 * 主格 0.8/2）。 */
export interface SceneDetailPayload {
  tt: string
  title: string | null
  ok: boolean | null
  error: string | null
  elapsed_ms: number | null
  theta: number
  k: number
  scene: SceneInfo | null
  top: SceneTopTag[]
  misses: SceneMissTag[]
  out_of_space: OutOfSpaceTag[]
  trace: SceneTrace | null
}

/** run 的场景摘要（badcase 场景视图主表，逐片逐场景四指标行 P/R/nDCG/
 * Hit@K）：theta 档可拆（场景档位 0.5/0.8/1.0，未传 → 服务端缺省 0.8
 * 主格）；仅场景级 run（content run → 400「该 run 不是场景级评测」）。
 * 错误均经 ApiError.message 透出后端 detail。 */
export function listRunScenes(
  runId: string,
  theta?: number,
): Promise<SceneSummaryPayload> {
  const qs = theta === undefined ? '' : `?theta=${theta}`
  return apiFetch<SceneSummaryPayload>(
    `/api/v1/eval/closed/runs/${runId}/scenes${qs}`)
}

/** 场景明细（场景摘要行展开懒加载）：未知 tt/scene → 404（detail 经
 * ApiError.message 透出）。 */
export function getRunSceneDetail(
  runId: string,
  tt: string,
  sceneId: string,
): Promise<SceneDetailPayload> {
  return apiFetch<SceneDetailPayload>(
    `/api/v1/eval/closed/runs/${runId}/movies/${tt}/scenes/${sceneId}`)
}

// ---------------------------------------------------------------- 角色读侧（badcase 角色视图，character-closed-eval Task 6）

/** 角色摘要行（与后端 CharacterSummaryRowOut 一致，badcase 角色视图主表
 * 行）：四指标 float | null——θ-空相关集/无交集/失败片 → null（None=算
 * 不出，前端「暂无」，与场景摘要行同纪律）；hit_at_k 为 boolean（该 θ 下
 * 至少命中一个 ≥θ 标签，null 同四指标口径）；n_produced 为该角色挂载产出
 * 条数（含空间外）；n_relevant 为角色 gt∩库 ≥θ 计数（失败片也照数）。
 * character_name 为角色名通道（编排层自 content.json 构建，缺 → null）。
 * 行序由服务层给出（失败置顶 → p_at_k 升序 → null 垫底 → tt/character_id
 * 字典序），前端不重排。 */
export interface CharacterSummaryRow {
  tt: string
  title: string | null
  character_id: string
  character_name: string | null
  ok: boolean | null
  n_produced: number
  n_relevant: number
  p_at_k: number | null
  r_at_k: number | null
  ndcg_at_k: number | null
  hit_at_k: boolean | null
  elapsed_ms: number | null
}

/** 角色摘要包层（与后端 CharacterSummaryOut 一致，恰三键）：theta/k 为
 * 实际取值（query 参数或缺省主格 0.8/2，与场景主格同源）。 */
export interface CharacterSummaryPayload {
  theta: number
  k: number
  rows: CharacterSummaryRow[]
}

/** 角色元信息（与后端 CharacterInfoOut 一致）：meta.dataset.root 现读
 * content.json 的角色 id/名称/描述三键——场景四键（区间+描述）换角色
 * 三键；root 缺失/读不了/角色不在 content → 整体 null（None≠0「暂无」，
 * 元信息失败不弄挂端点）。 */
export interface CharacterInfo {
  character_id: string
  name: string | null
  description: string | null
}

/** 角色 Top-K 产出行（与后端 CharacterTopTagOut 一致）：rank 1 起；
 * gt_score 为角色级 GT 原分（本角色 gt 无该标签 → null——gt_space 计分
 * 资格不等于本角色相关，占坑不命中）；hit = gt_score ≥ θ 门；evidence
 * 随产出实例原样透出（复用单片明细侧 EvidenceItem 形状，EvidenceCard
 * 直接消费）。 */
export interface CharacterTopTag {
  rank: number
  tag_id: string
  tag_name: string | null
  sf: number | null
  gt_score: number | null
  hit: boolean
  evidence: EvidenceItem[]
}

/** 角色漏检行（与后端 CharacterMissTagOut 一致）：≥θ 相关 ∧ 不在系统
 * top-K（R@K 语义的漏检面）；lost_at 为丢失环节——outcome 按
 * (tag_id, "character", character_id) 复合键归因（同标签跨角色结局互不
 * 串扰：他角色 kept 不掩护本角色 unrecalled/m_cap），语义同单片
 * MissTag.lost_at——trace 缺失（老 run）→ null（None≠0，没数据≠没召回），
 * 前端做中文映射。 */
export interface CharacterMissTag {
  tag_id: string
  tag_name: string | null
  gt_score: number
  lost_at: string | null
}

/** 角色过滤后的候选踪迹（与后端 CharacterTraceOut 一致）：candidates 为
 * 该角色挂载（target_type=="character" ∧ target_id==character_id）的候选
 * 行（复用 TraceCandidate，服务端序=召回序）；counts 为过滤子集的漏斗
 * 十键（复用 FunnelCounts——n_recall/n_kept/... 为角色级口径，
 * n_batches/parse_retries/max_tags 沿用影片级上下文，批次与编造不挂角色
 * 维度）。trace 缺失（老 run/失败片）→ 整体 null「暂无」（None≠0）。 */
export interface CharacterTrace {
  counts: FunnelCounts
  candidates: TraceCandidate[]
}

/** 角色明细（与后端 CharacterDetailOut 一致，badcase 角色视图抽屉懒加载）：
 * character 元信息 + top/misses/out_of_space/trace（out_of_space 复用单片
 * OutOfSpaceTag）四区；失败片三表全空、error 原样、trace=null（character
 * 元信息照常——数据集元信息与 run 成败无关）；theta/k 为实际取值（缺省
 * 主格 0.8/2）。 */
export interface CharacterDetailPayload {
  tt: string
  title: string | null
  ok: boolean | null
  error: string | null
  elapsed_ms: number | null
  theta: number
  k: number
  character: CharacterInfo | null
  top: CharacterTopTag[]
  misses: CharacterMissTag[]
  out_of_space: OutOfSpaceTag[]
  trace: CharacterTrace | null
}

/** run 的角色摘要（badcase 角色视图主表，逐片逐角色四指标行 P/R/nDCG/
 * Hit@K）：theta 档可拆（挂载档位 0.5/0.8/1.0，未传 → 服务端缺省 0.8
 * 主格）；仅角色级 run（content/scene run → 400「该 run 不是角色级评测」）。
 * 错误均经 ApiError.message 透出后端 detail。 */
export function listRunCharacters(
  runId: string,
  theta?: number,
): Promise<CharacterSummaryPayload> {
  const qs = theta === undefined ? '' : `?theta=${theta}`
  return apiFetch<CharacterSummaryPayload>(
    `/api/v1/eval/closed/runs/${runId}/characters${qs}`)
}

/** 角色明细（角色摘要行展开懒加载）：未知 tt/character → 404（detail 经
 * ApiError.message 透出）。 */
export function getRunCharacterDetail(
  runId: string,
  tt: string,
  characterId: string,
): Promise<CharacterDetailPayload> {
  return apiFetch<CharacterDetailPayload>(
    `/api/v1/eval/closed/runs/${runId}/movies/${tt}/characters/${characterId}`)
}

// ---------------------------------------------------------------- 挂载级报告（schema 3：场景/角色同构——scene-closed-eval Phase 4c + character-closed-eval Task 8）

/** 挂载粒度二档（mount 视图 scope 参数，character-closed-eval Task 8）：
 * schema 3 报告与摘要/明细端点在 scene/character 两粒度同构复用——
 * scene=场景级（scene_id/区间+描述）、character=角色级（character_id/
 * 名称+描述）。 */
export type UnitScope = 'scene' | 'character'

/** 场景 θ×K 网格单格（report.json grid 行，schema 3，与内容级 GridRow
 * 异形——四指标齐发、无 N×K 名次窗）：指标 null = 该 θ 下无有效场景
 * （None≠0，不进平均不占位）；CI 为逐场景值的自举百分位区间；*_random
 * 为逐场景解析随机基线（random_precision_recall）的宏平均。 */
export interface SceneGridRow {
  theta: number
  k: number
  n_valid: number
  precision: number | null
  recall: number | null
  ndcg: number | null
  hit_rate: number | null
  precision_ci: [number, number] | null
  recall_ci: [number, number] | null
  ndcg_ci: [number, number] | null
  hit_rate_ci: [number, number] | null
  precision_random: number | null
  recall_random: number | null
}

/** 场景四指标组（macro_movie 辅助口径用；全 null = 主格算不出，宁缺勿假）。 */
export interface SceneMetricQuartet {
  precision: number | null
  recall: number | null
  ndcg: number | null
  hit_rate: number | null
}

/** 挂载单元核算五键（scene/character 两粒度同构，character-closed-eval
 * Task 8）：total/valid/invalid/no_output 四键逐粒度一致；失败键随粒度
 * 派生恰一者在——scene run → failed_scenes、character run →
 * failed_characters（spec §4.6）。 */
export interface MountUnitAccounting {
  total: number
  valid: number
  invalid: number
  no_output: number
  /** scene run 的失败键；character run 无此键换 failed_characters。 */
  failed_scenes?: number
  /** character run 的失败键；scene run 无此键换 failed_scenes。 */
  failed_characters?: number
}

/** 挂载样本核算（schema 3）：影片三键恒在 + 粒度核算键随 evaluation_scope
 * 走（scene → scenes、character → characters，恰一者在）——恒等式
 * valid + invalid + failed_{scenes|characters} = total；no_output（GT 非空、
 * 产出空）是测出的 0 分，进 valid 不进 invalid；失败片挂载单元不进
 * valid/invalid。 */
export interface SceneSampleAccounting {
  movies: { total: number; ok: number; failed: number }
  /** scene run 的粒度核算键；character run 无此键换 characters。 */
  scenes?: MountUnitAccounting
  /** character run 的粒度核算键（schema 3 同构复用本类型）；scene run 无此键。 */
  characters?: MountUnitAccounting
}

/** 挂载级闭环评测报告（report.json schema 3 形态；scene-closed-eval
 * Phase 4c 场景版 + character-closed-eval 角色薄壳同构复用本类型——
 * 网格/双宏/基线/核算/口径逐字段一致，只差 evaluation_scope 字面值、
 * 核算键（scenes/characters）与措辞）：与内容级 ClosedEvalReport 同端点
 * 异形——按 evaluation_scope==='scene'|'character' 分发后整体按本类型
 * 消费。banner/warning 为部分口径提示（全量 → null）；baselines.random 行
 * 与 grid 同形（P/R=解析随机值、nDCG/HitRate 与全部 CI 无解析式恒 null
 * →「暂无」）；macro_movie 只在主格（θ0.8/K2）有值；note 为银标准警示
 * 恒显；None 一律「暂无」（None≠0 纪律的报表侧）。 */
export interface SceneReport {
  schema: number
  /** 粒度自描述：'scene'（场景级）/ 'character'（角色级，Task 8）。 */
  evaluation_scope: 'scene' | 'character'
  banner: string | null
  warning: string | null
  sample_accounting: SceneSampleAccounting
  grid: SceneGridRow[]
  macro_movie: SceneMetricQuartet
  baselines: { random: SceneGridRow[]; prior: SceneGridRow[] }
  failed_movies: { tt: string; error: string }[]
  calibre: {
    llm_model: string
    embedding_model: string
    prompt_version: string | null
    input_modality: string | null
    library_version: string | null
    dataset_id: string | null
    gt_sha8: string | null
  }
  note: string
}
