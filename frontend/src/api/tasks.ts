// 生产任务 API（v2）：/generation/tasks 列表/详情/创建/重试的类型契约
// 与取数函数。类型形状与后端 tagplatform/api/routers/generation.py 的
// Pydantic 模型一致（v2 任务外键直连 media_asset，asset_id 恒非空；详情
// results 取 pre_asset_tag 行——review_status 三态、origin 词表
// closed|open）；列表按 created_at 降序、limit/offset 分页（后端默认
// 100/0，前端一次拉默认页即可）；重试仅 failed 可用（422/404 经 client
// 的 ApiError.message 透出后端 detail）。
import type { CandidateProvenance } from './candidateProvenance'
import type { JudgeVerdictRow, OpenEvalReport, OpenMovieAudit } from './evalOpen'
import { apiFetch, buildSearchParams } from './client'
import type { OpenGenerationBatch } from './openGenerationBatch'
import type { ReviewEvidence, ReviewStatus, TagOrigin } from './review'

/** 任务列表行（与后端 GenerationTaskOut 一致；v2 任务外键直连
 * media_asset，asset_id 恒非空）。 */
export interface GenerationTaskSummary {
  task_id: string
  asset_id: string
  mode: string
  status: string
  model_version: string | null
  prompt_version: string | null
  error: string | null
  created_at: string | null
  finished_at: string | null
}

/** 任务结果行（与后端 PreTagOut 一致）：id 为 pre_asset_tag 行主键（审核
 * 中心行操作的定位键）；tag_name 解析 = candidate_name（open 候选/审核
 * modify 落在行内的展示字段）优先，否则回退目录定义名；evidence 与审核
 * 列表证据同形，直接复用。 */
export interface GenerationTaskResult extends CandidateProvenance {
  id: number
  tag_name: string
  tag_id: string | null
  candidate_name: string | null
  description?: string | null
  origin: TagOrigin
  relevance_score: number | null
  confidence: number | null
  review_status: ReviewStatus
  /** 挂载粒度（目录 applicable_scope 的落库结果） */
  target_type: string
  /** 所属目录：dir_path 给全层级，dir_name 只有末级（历史行兜底） */
  dir_id: string | null
  dir_name: string | null
  dir_path: string | null
  evidence: ReviewEvidence[]
  production_audit?: {
    candidate: string | null
    generation_reason: string | null
    generated_scenes: string[]
    mount_reason: string | null
    judge: JudgeVerdictRow | null
  } | null
}

/** 任务详情：列表字段之上附该任务全部结果摘要行（按入库行序）。 */
export interface GenerationTaskDetail extends GenerationTaskSummary {
  asset_title?: string | null
  started_at?: string | null
  elapsed_ms?: number | null
  audit?: OpenMovieAudit | null
  judge?: OpenEvalReport['judge'] | null
  results: GenerationTaskResult[]
}

/** 创建请求的生成策略：未填字段交由后端默认值（max_tags=30 /
 * min_confidence=0.7）；前端仅在用户填写时逐字段携带。
 * search_provider 仅 websearch 模式使用（baidu | bocha，缺省 bocha）；
 * 该模式下后端不读 max_tags/min_confidence/dir_ids。 */
export interface GenerationPolicyPayload {
  max_tags?: number
  min_confidence?: number
  dir_ids?: string[]
  allow_new_tags?: boolean
  max_tags_per_dir?: number
  search_provider?: string
}

/** 批量创建请求体：资产 id 非空列表 + mode + 可选策略。 */
export interface GenerationTaskCreatePayload {
  asset_ids: string[]
  mode: string
  policy?: GenerationPolicyPayload
  generation_batch?: OpenGenerationBatch
  web_memes_enabled?: boolean
}

/** 创建响应单条：任务标识 + 资产 + 提交后状态（同步模式即终态）。 */
export interface GenerationTaskCreateItem {
  task_id: string
  asset_id: string
  status: string
}

/** 任务列表查询参数：undefined 字段不拼入查询串。 */
export interface GenerationTaskQuery {
  status?: string
  mode?: string
  asset_id?: string
}

/** 任务列表：status/mode/asset_id 过滤，created_at 降序（默认 limit=100）。 */
export function fetchGenerationTasks(
  query: GenerationTaskQuery = {},
): Promise<GenerationTaskSummary[]> {
  const search = buildSearchParams(query).toString()
  return apiFetch<GenerationTaskSummary[]>(
    `/api/v1/generation/tasks${search ? `?${search}` : ''}`,
  )
}

/** 任务详情 + 全部结果摘要行；未知 task_id → 404。 */
export function fetchGenerationTask(taskId: string): Promise<GenerationTaskDetail> {
  return apiFetch<GenerationTaskDetail>(`/api/v1/generation/tasks/${taskId}`)
}

/** 批量创建任务：mode 未知/资产无识别内容 → 422、资产不存在 → 404
 * （均经 ApiError.message 透出后端 detail）。 */
export function createGenerationTasks(
  payload: GenerationTaskCreatePayload,
): Promise<{ tasks: GenerationTaskCreateItem[] }> {
  return apiFetch<{ tasks: GenerationTaskCreateItem[] }>('/api/v1/generation/tasks', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

/** 重试失败任务：仅 failed 可重试（否则 422）；响应为提交受理态 queued，
 * 实际终态经 GET 查询（前端重试成功后直接刷新列表）。 */
export function retryGenerationTask(
  taskId: string,
): Promise<{ task_id: string; status: string }> {
  return apiFetch<{ task_id: string; status: string }>(
    `/api/v1/generation/tasks/${taskId}/retry`,
    { method: 'POST' },
  )
}
