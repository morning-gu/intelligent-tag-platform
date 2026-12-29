// 生成 run API（数据层重构 Task 12）：/generation/runs 端点族的类型契约
// 与取数函数。类型形状与后端 tagplatform/orchestration/generation_runs.py
// 的请求/响应模型一致：正典状态在 run 磁盘目录（meta.json 状态机 + progress
// 增量 + results 正典），旧任务链端点（/generation/tasks*）已随任务表退役。
// - listRuns：磁盘扫描 meta（目录名降序 = 最新在前，坏 run 目录跳过）；
// - getRun：meta + progress 尾部（20 行）+ open 审计内联（audit/{asset}.json
//   聚合为 {asset_id: 审计} 字典）；
// - getRunResults：results.json 正典行——**无任何审核字段**（审核口径在
//   /review 与 /asset-tags/*，类型层面钉死，见 GenerationRunResult）；
// - startGenerationRun：创建 run（同步模式响应即真实终态，异步回 running
//   受理态，终态经 getRun/listRuns 轮询）；
// - runFileUrl：产物下载纯路径拼接（白名单三件套 + 报告 + llm_raw/<资产>.json
//   + audit/ 报告），文件流不经 apiFetch（同 eval.ts fileUrl 模式）。
import type { CandidateSource } from './candidateProvenance'
import { apiFetch } from './client'
import type { FunnelCounts, TraceCandidate } from './eval'
import type { OpenEvalReport, OpenMovieAudit, RequestProgress } from './evalOpen'
import type { OpenGenerationBatch } from './openGenerationBatch'
import type { ReviewEvidence } from './review'
import type { WebMemesProvider } from '../shared/labels'

/** progress.jsonl 单行（每资产一行的增量进度：ok/产出数/错误/耗时）。 */
export interface GenerationProgressRow {
  asset_id: string
  ok: boolean
  produced: number
  error: string | null
  elapsed_ms?: number
}

/** run meta（meta.json 透传：起跑骨架 + 终态收尾键）。列表行与详情基座
 * 同形；policy 等其余键以索引签名宽进（后端 meta 是自由 dict，前端只消费
 * 列出的字段）。 */
export interface GenerationRunMeta {
  concurrency?: number
  request_progress?: RequestProgress | null
  run_id: string
  /** 状态机：running | succeeded | failed | interrupted（列表/详情同源 meta.status）。 */
  status: string
  /** 生成模式（closed | open | websearch）。 */
  mode: string
  dataset_root?: string
  assets?: string[]
  asset_id?: string | null
  asset_name?: string | null
  asset_names?: Record<string, string>
  produced?: number | null
  elapsed_ms?: number | null
  total?: number
  done?: number
  failed?: number
  started_at?: string | null
  finished_at?: string | null
  error?: string | null
  model_version?: string | null
  prompt_version?: string | null
  import_error?: string | null
  /** closed 片内并发（锚点级并发，settings.closed_inner_concurrency 起跑
   * 快照；open 的资产间并发走上方 concurrency）。 */
  closed_inner_concurrency?: number | null
  /** 创建时的策略载荷（target_scopes 粒度等前端消费项；
   * 其余键仍走下方索引签名宽进）。 */
  policy?: GenerationPolicyPayload
  [key: string]: unknown
}

export interface ClosedModalityVerdict {
  r: number
  sufficiency: string
  t: number | null
  v: number | null
}

export interface ClosedTagConfidenceAudit {
  tag_id: string | null
  tag_name: string
  sevi_scores: number[]
  variance: number | null
  c_cons: number | null
  cons_partial: boolean
  verify_score: Record<string, ClosedModalityVerdict>
  ver_weights: Record<string, number>
  c_ver: number | null
  ver_partial: boolean
  modality_scores: Record<string, number>
  s_values: Record<string, number>
  pairwise_d: Record<string, number>
  c_s: number | null
  c_c: number | null
  c_mod: number | null
  mod_partial: boolean
  c_raw: number | null
}

export interface StageUsage {
  calls: number
  prompt_tokens: number
  completion_tokens: number
}

/** 单阶段 LLM 调用耗时（与后端 StageTimingOut 一致）：total/min/max 毫秒。 */
export interface StageTiming {
  calls: number
  total_ms: number
  min_ms: number
  max_ms: number
}

export interface ClosedMovieAudit {
  mode: 'closed'
  asset_id: string
  asset_name: string
  funnel: FunnelCounts
  trace: {
    max_tags: number
    candidates: TraceCandidate[]
    batches: Array<{ dir_id: string; batch: number; n: number; parse_retried: boolean }>
    fabricated: string[]
    /** 四阶段 token 用量（旧 run 无此键，按缺阶段=零处理） */
    stage_usage?: Record<string, StageUsage>
    /** 四阶段调用耗时（旧 run 无此键，按缺阶段=零处理） */
    stage_timing?: Record<string, StageTiming>
  }
  directory_paths?: Record<string, string>
  confidence: ClosedTagConfidenceAudit[]
  has_llm_raw?: boolean
}

export interface WebSearchAuditHit {
  title: string
  url: string | null
  text: string
}

/** 一条被过滤的归纳标签（v6 目录审计 dropped 项；cause 为后端过滤原因词）。 */
export interface WebSearchDroppedTag {
  tag_id: string
  tag_name: string
  reason: string
  cause: string
}

/** 单个 dir_online 目录的联网搜索打标审计（v2 起逐目录一次检索 + 一次 LLM）。
 * task_type='summary' 为 v6 归纳条目（关键字检索 + 一次归纳，固定值/泛化值
 * 一起产出），带 keyword_source/keywords/tags_raw_count/dropped/elapsed_ms；
 * v5 老条目只有 classify|newword，无这些键。
 * 双发（bocha both 模式）条目再带 ai_queries（博查 AI Search 腿的提示词
 * 留痕，失败降级时仍保留）；second_hop 为奖项目录二跳补查摘要。 */
export interface WebSearchDirAudit {
  dir_id: string
  dir_name: string
  dir_path: string
  /** classify = 从候选清单选 tag_id；newword = 生成库外新词；summary = v6 归纳 */
  task_type: 'classify' | 'newword' | 'summary'
  description: string
  queries: string[]
  query_count: number
  search_error: string
  hit_count: number
  hits: WebSearchAuditHit[]
  catalog_count: number
  new_tag_count: number
  tag_count: number
  skipped_reason: string
  dir_error: string
  llm_raw?: string
  parse_dropped: number
  parse_retried?: boolean
  /** 以下为 v6 归纳条目新增（可选：v5 老条目无这些键） */
  keyword_source?: 'custom' | 'generated'
  keywords?: string[]
  tags_raw_count?: number
  dropped?: WebSearchDroppedTag[]
  elapsed_ms?: number
  /** 双发（bocha both）AI Search 腿提示词（可选：单发/旧 run 审计无此键） */
  ai_queries?: string[]
  second_hop?: {
    queries: string[]
    query_count: number
    hit_count: number
    hits: WebSearchAuditHit[]
    search_error: string
    refined: boolean
  }
}

export interface WebSearchMovieAudit {
  mode: 'websearch'
  asset_id: string
  title: string
  provider: string
  prompt_version?: string
  queries: string[]
  search_error: string
  skipped_reason: string
  hits: WebSearchAuditHit[]
  target_dir_count: number
  catalog_count: number
  new_tag_count: number
  directories: WebSearchDirAudit[]
  directory_paths?: Record<string, string>
  parse_dropped: number
  parse_retried?: boolean
  llm_raw?: string
}

/** run 详情：meta 之上附 progress 尾部与三模式各自的结构化审计数据。 */
export interface GenerationRunDetail extends GenerationRunMeta {
  progress: GenerationProgressRow[]
  audit?: Record<string, OpenMovieAudit>
  judge?: OpenEvalReport['judge']
  scene_text?: Record<string, Record<string, string>>
  closed_audit?: Record<string, ClosedMovieAudit>
  closed_report_files?: string[]
  llm_raw_files?: string[]
  websearch_audit?: Record<string, WebSearchMovieAudit>
}

/** run 正典结果单行（与后端 GenerationRunResultOut 一致，produced_tag_to_dict
 * 行形态）。**无任何审核字段**——origin 是库内命中判定（catalog=命中库内
 * 标签、generated=模型新造），不是生成模式（模式在 meta.mode）；evidence
 * 与审核列表证据同形；confidence：null = 未计算（closed_confidence_enabled
 * 关闭），审核中心与结果表显示"暂无"。 */
export interface GenerationRunResult {
  asset_id: string
  asset_name: string
  origin: string
  tag_id: string | null
  tag_name: string
  candidate_type: string | null
  candidate_description: string | null
  relevance_score: number | null
  confidence: number | null
  evidence: ReviewEvidence[]
  level: string
  dir_id: string | null
  dir_name?: string | null
  dir_path?: string | null
  target_type: string
  target_id: string | null
  target_name?: string | null
  alias_name: string | null
  generation_reason: string | null
  applicability_reason?: string | null
  evidence_scores: Record<string, number> | null
  candidate_sources: CandidateSource[]
  candidate_id?: string | null
  /** 标签类型（联网 v6 归纳产出：val_fixed=固定值 / val_generalized=泛化值；
   * 其他模式与老 run 无此键）。泛化值行的 tag_name 即实际取值。 */
  tag_type?: string | null
}

export type TagTargetScope = 'content' | 'scene' | 'character'

export const ALL_TAG_TARGET_SCOPES: TagTargetScope[] = ['content', 'scene', 'character']

export const TAG_TARGET_SCOPE_OPTIONS: { label: string; value: TagTargetScope }[] = [
  { label: '全片', value: 'content' },
  { label: '场景', value: 'scene' },
  { label: '角色', value: 'character' },
]

/** 创建请求的生成策略：未填字段交由后端默认值（max_tags=10 /
 * min_confidence=0.7）；search_provider 仅评测载荷使用（打标任务由后端
 * 默认 bocha，前端不再提交）；target_scopes 为打标粒度（缺省后端全三级）。 */
export interface GenerationPolicyPayload {
  max_tags?: number | null
  min_confidence?: number
  dir_ids?: string[]
  target_scopes?: TagTargetScope[]
  allow_new_tags?: boolean
  catalog_hits_consume_quota?: boolean
  max_tags_per_dir?: number
  search_provider?: string
}

/** 创建 run 请求体：dataset_root 可省略（默认复用内容管理数据集配置）；
 * assets 为影片 ID 列表；mode + 可选策略。inner_concurrency 为 closed
 * 片内并发显式请求（锚点池 + confidence 标签池共用旋钮，2027-01 全并行
 * 拍板；缺省 = 服务端 settings.closed_inner_concurrency 回落）。 */
export interface GenerationRunCreatePayload {
  concurrency?: number
  dataset_root?: string
  assets: string[] | null
  mode: string
  policy?: GenerationPolicyPayload
  generation_batch?: OpenGenerationBatch
  web_memes_enabled?: boolean
  web_memes_provider?: WebMemesProvider
  film_references_enabled?: boolean
  inner_concurrency?: number
}

/** 创建受理响应：run_id + 提交后状态（同步模式即真实终态）。 */
export interface GenerationRunCreated {
  run_id: string
  status: string
}

/** run 列表（磁盘扫描 meta，最新在前；坏 run 目录跳过）。 */
export function listRuns(): Promise<GenerationRunMeta[]> {
  return apiFetch<GenerationRunMeta[]>('/api/v1/generation/runs')
}

/** run 详情（meta + progress 尾部 + open 审计内联）；未知/坏 run 目录 → 404。 */
export function getRun(runId: string): Promise<GenerationRunDetail> {
  return apiFetch<GenerationRunDetail>(`/api/v1/generation/runs/${runId}`)
}

/** run 正典结果（results.json 透传，缺/坏文件 → 空列表）。 */
export function getRunResults(runId: string): Promise<GenerationRunResult[]> {
  return apiFetch<GenerationRunResult[]>(`/api/v1/generation/runs/${runId}/results`)
}

/** 创建生成 run：mode 未知/数据集不存在/空资产清单 → 422、资产不在数据集
 * → 404（均经 ApiError.message 透出后端 detail）。 */
export function startGenerationRun(
  payload: GenerationRunCreatePayload,
): Promise<GenerationRunCreated> {
  return apiFetch<GenerationRunCreated>('/api/v1/generation/runs', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

/** run 产物下载路径（白名单守卫在后端）：纯路径拼接供 <a href> 使用，
 * 不经 apiFetch（非 JSON 响应）。 */
export function runFileUrl(runId: string, name: string): string {
  return `/api/v1/generation/runs/${runId}/files/${name}`
}

/** 请求取消（所有生成模式）：硬中断当前请求，保留已完成资产结果。 */
export function cancelGenerationRun(runId: string): Promise<{ ok: boolean }> {
  return apiFetch(`/api/v1/generation/runs/${runId}/cancel`, { method: 'POST' })
}

/** 删除 run（终态可删）：run 目录及其磁盘产物一并移除；运行中 → 409、未知 → 404。 */
export function deleteGenerationRun(runId: string): Promise<{ ok: boolean }> {
  return apiFetch(`/api/v1/generation/runs/${runId}`, { method: 'DELETE' })
}
