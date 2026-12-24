// 开放评测 API：/eval/open 路由族的类型契约与取数函数（open-eval Task 7）。
// 端点数以后端 eval.py 路由模块 docstring 为准，不在此重复计数——固定数字
// 曾随端点增加而过时。类型形状与后端 tagplatform/api/routers/eval.py 的
// Pydantic 模型、open_service 组装的 run 行、open_report.assemble_open_report
// 组装的 report.json 结构一致：后端 None（无报告/评审失败/算不出）一律以 null 透传，前端按「暂无」口径呈现（None≠0 纪律）；起跑
// 可选项缺省即不携带，由服务端补齐默认并发和策略。产物下载走原生链接。
// openFileUrl 只拼路径不请求——同源导航自带会话 cookie，且文件是二进制/
// 文本流而非 JSON，apiFetch 的 response.json() 不适用。
import type { CandidateProvenance, CandidateSource } from './candidateProvenance'
import { apiFetch } from './client'
import type {
  DatasetRootInfo,
  MovieRef,
  MovieSelection,
  RunStatus as BaseRunStatus,
} from './eval'
import type { OpenGenerationBatch, OpenGenerationModality } from './openGenerationBatch'
import type { GenerationPolicyPayload } from './generationRuns'
import type { WebMemesProvider } from '../shared/labels'

// 共享形状（与闭环后端契约逐一相同）经本模块转出口，页面侧一处 import：
export type { DatasetRootInfo, MovieRef, MovieSelection }

export interface RequestProgress {
  concurrency: number
  inflight: number
  secondary_inflight?: number
  secondary_concurrency?: number
  queued: number
  retries: number
  movies: Record<string, {
    stage: string
    title?: string
    stages: Record<string, { done: number; total: number; retried: number; retries: number }>
  }>
}

export interface RunStatus extends BaseRunStatus {
  request_progress?: RequestProgress | null
}

/** 从数据集根目录选片，未指定模态时沿用生产配置。 */
export interface StartOpenRunRequest {
  movies: MovieSelection
  modalities?: OpenGenerationModality[]
  concurrency?: number
  policy?: Pick<
    GenerationPolicyPayload,
    'dir_ids' | 'target_scopes' | 'catalog_hits_consume_quota' | 'min_confidence'
  >
  generation_batch?: OpenGenerationBatch
  web_memes_enabled?: boolean
  web_memes_provider?: WebMemesProvider
  film_references_enabled?: boolean
  film_references_dataset_root?: string
  library_xlsx_path: string
  dataset_root?: string
}

/** 历史摘要行（与后端 OpenRunSummaryOut 一致）：基础行字段与闭环同形
 * （done/total/failed/started_at/finished_at/error 允许 null——磁盘兜底行
 * 宁缺勿崩）；摘要五键（pass_rate/new_pass/hit_pass/new_ratio/three_high）
 * 由 open_report._read_open_summary 直读 report.json 的 summary 出（报告
 * 缺失/截断 → 对应键 null，宁缺勿假）。three_high = 三维同时满分率。 */
export interface OpenRunSummary {
  has_review_snapshot?: boolean | null
  source_run_id?: string | null
  run_id: string
  dataset_id: string | null
  status: string
  done: number | null
  total: number | null
  failed: number | null
  started_at: string | null
  finished_at: string | null
  error: string | null
  pass_rate: number | null
  new_pass: number | null
  hit_pass: number | null
  new_ratio: number | null
  three_high: number | null
}

/** 标签价值单方向评分（内容呈现 / 内容搜索 / 内容推荐）。 */
export interface ValueDirectionScore {
  score: number | null
  reason: string
}

/** 单维评分（评审层回填）：score 1-5（value 为加权两位小数）或 null（无法判断）；reason 简短理由。 */
export interface DimensionScore {
  score: number | null
  reason: string
  weights?: Record<string, number>
  dimensions?: Record<'presentation' | 'search' | 'recommendation', ValueDirectionScore>
}

/** 标签评审结果。评审口径记录在 calibre.review_config.pass_mode。 */
export interface TagReview {
  pass: boolean | null
  relevance?: DimensionScore
  semantics?: DimensionScore
  value?: DimensionScore
  reason: string
  evaluated: boolean
  unreviewable?: boolean
  evidence_scene_ids: string[]
}

/** 生产 judge 三维参考分（审计缺失时整条 null）：仅供参考，评审独立判断。 */
export interface JudgeReference {
  relevance: number | null
  semantics: number | null
  value: number | null
  value_scores?: Record<string, number>
  value_reasons?: Record<string, string>
  semantics_reason?: string
  relevance_reason: string
  evidence_scene_ids: string[]
}

/** 最终挂载与来源。 */
export interface OpenLabelMount extends CandidateProvenance {
  dir_id?: string | null
  dir_name?: string | null
  dir_path?: string | null
  target_type: 'scene' | 'content' | 'character'
  target_id: string
  target_name?: string | null
  candidate_id: string
}

/** 库内命中行（tag_id 非空的产出）。 */
export interface OpenHitRow extends OpenLabelMount {
  tag_id: string
  tag_name: string
  desc: string | null
  cluster_size?: number
  judge_reference: JudgeReference | null
  review: TagReview | null
}

/** 新词行（tag_id 为空的产出）；desc 为生成侧通用释义。 */
export interface OpenNewWordRow extends OpenLabelMount {
  name: string
  desc: string | null
  cluster_size?: number
  judge_reference: JudgeReference | null
  review: TagReview | null
}

/** 单维汇总（与后端 tag_quality.DimensionMetrics 一致）。 */
export interface DimensionMetrics {
  evaluated_tags: number
  average: number | null
  high_rate?: number | null
  distribution: number[]
  undetermined: number
  undetermined_rate: number | null
}

/** 三维汇总指标（与后端 tag_quality.QualityMetrics 一致，max_score=5）。 */
export interface QualityMetrics {
  total_tags: number
  evaluated_tags: number
  min_score: 1
  max_score: 5
  coverage: number | null
  joint_high_rate?: number | null
  three_dimension_high_rate?: number | null
  undetermined_tags: number
  undetermined_rate: number | null
  relevance: DimensionMetrics
  semantics: DimensionMetrics
  value: DimensionMetrics
}

/** judge 生产数量漏斗（审计跨片求和后整 run 算比率，None≠0）：
 * 新流程在 merged 后聚类，cluster_kept 即 Judge 待评分数。
 * 历史报告缺少顺序标记，在 judge_passed 后聚类。 */
export interface JudgeFunnel {
  cluster_before_judge?: boolean
  stage1_merged?: number
  stage1_kept?: number
  stage1_cluster_keep_rate?: number | null
  judge_input?: number
  semantic_dedup_input?: number
  raw: number
  merged: number
  verdicts: number
  judge_passed: number
  cluster_kept?: number
  semantic_dedup_kept?: number
  rank_kept: number
  final: number
  merge_keep_rate: number | null
  judge_coverage: number | null
  judge_pass_rate: number | null
  judge_pass_rate_scored: number | null
  cluster_keep_rate?: number | null
  semantic_dedup_keep_rate?: number | null
  rank_keep_rate: number | null
  dir_mount_rate: number | null
  final_keep_rate: number | null
}

/** judge 角色统计（有角色目录或角色候选时输出）。 */
export interface JudgeCharacterSummary {
  eligible_characters: number
  sent_characters: number
  covered_characters: number
  coverage_rate: number | null
  judge_input: number
  verdicts: number
  judge_passed: number
  judge_pass_rate: number | null
  judge_pass_rate_scored: number | null
}

/** judge 三维分跨片聚合（审计 verdicts 行）：n 有效分条数、null 无法判断数。 */
export interface JudgeScoreSummary {
  n: number
  average: number | null
  distribution: number[]
  null: number
}

/** 逐片明细行（report.json movies 行）：产出原样携带（含三维评审与 judge
 * 参考）+ 片级统计；评审失败片 pass_rate/metrics 为 null（产出不作废）。 */
export interface OpenMovieRow {
  tt: string
  title: string
  ok: boolean
  error: string | null
  review_error: string | null
  elapsed_ms: number | null
  n_hits: number
  n_new_words: number
  hits: OpenHitRow[]
  new_words: OpenNewWordRow[]
  pass_rate: number | null
  new_pass: number | null
  hit_pass: number | null
  review_missing: number
  review_unreviewable?: number
  review_pending: number
  metrics: QualityMetrics | null
  stage?: string | null
}

/** 开放评测报告（GET /runs/{id}/report，report.json 原样透出，与后端
 * assemble_open_report 结构一致，键名逐一镜像 open_report.py，改动前先读
 * 该模块的组装代码）：banner 为 **list[str]**（部分运行/同模评审/小样本，
 * 全量干净 run → 空数组）；warnings 为口径警示列表。汇总微口径：通过率分母
 * 只计有判定行，评审失败片整体排除（None≠0）。 */
export interface OpenEvalReport {
  elapsed_ms?: number | null
  schema_version: number
  started_at?: string | null
  finished_at?: string | null
  status: string
  source_run_id: string | null
  banner: string[]
  sample_accounting: {
    total: number
    ok: number
    failed: number
    review_failed: number
  }
  summary: {
    total_tags: number
    reviewed_tags: number
    passed_tags: number
    judged_tags: number
    review_pending: number
    hits: number
    new_words: number
    new_ratio: number | null
    pass_rate: number | null
    new_pass: number | null
    hit_pass: number | null
    review_missing: number
    review_unreviewable?: number
    metrics: QualityMetrics | null
  }
  produced_stats: {
    counts: { tt: string; hits: number; new_words: number }[]
    min: number | null
    median: number | null
    max: number | null
  }
  judge: {
    funnel: JudgeFunnel | null
    scores: Record<string, JudgeScoreSummary>
    dropped: Record<string, number>
    bands: Record<string, number>
    character?: JudgeCharacterSummary | null
  }
  calibre: {
    concurrency?: number
    llm_model: string
    embedding_model: string
    prompt_version: string | null
    review_model: string | null
    review_same_model: boolean | null
    review_prompt_version: string | null
    review_config?: {
      reasoning_effort?: string | null
      max_tokens?: number | null
      max_concurrent_requests?: number
      pass_mode?: 'score'
    }
    library_version: string | null
    dataset_id: string | null
    modalities: string[] | null
    web_memes_enabled?: boolean | null
    web_memes_provider?: string | null
  }
  movies: OpenMovieRow[]
  failed_movies: { tt: string; error: string }[]
  review_failed_movies: { tt: string; review_error: string }[]
  warnings: string[]
}

export interface JudgeVerdictRow extends JudgeReference {
  tag: string
  level: 'content' | 'scene' | 'character'
  score_pass: boolean | null
  score_reason: string
  confidence: number
}

export interface OpenAuditTiming {
  stages_ms: Record<string, number>
  model_calls: {
    stage: string | null
    batch?: number
    queue_ms?: number
    parent_id?: string | null
    reason?: string
    transport_attempt?: number
    usage?: { prompt_tokens?: number; completion_tokens?: number }
    finish_reason?: string | null
    run_id: string
    model: string | null
    attempt: number
    recovery: boolean
    ok: boolean
    elapsed_ms: number
    error?: string
    requests: {
      attempt: number
      elapsed_ms: number
      json_mode: boolean
      ok: boolean
      error?: string
      status_code?: number
      http_sends?: { attempt: number; headers_elapsed_ms: number; status_code?: number; error?: string }[]
    }[]
  }[]
}

export interface SearchAudit {
  budget: number
  status: string
  submitted: number
  bound?: number
  unbound?: string[]
  elapsed_ms?: number
  trace: unknown
}

export interface FilmReferenceAudit {
  asset_id: string
  title: string
  summary?: string
  similarity?: number
  tags_by_dir?: Record<string, string[]>
}

export interface CharacterGenerationAudit {
  total_characters?: number
  eligible_characters?: number
  usable_characters?: number
  sent_characters?: number
  sent_character_ids?: string[]
  skip_reasons?: Record<string, number>
  skipped_characters?: { character_id: string; name: string; reason: string; scene_count?: number }[]
  skipped_batches?: {
    characters: { index?: number; character_id: string; name: string }[]
    scenes: string[]
    reason: string
  }[]
  items?: number
  requests?: {
    batch: number
    characters?: { index?: number; character_id: string; name: string }[]
    scenes?: string[]
    directories?: string[]
    items?: number
    elapsed_s?: number
  }[]
  invalid_routes?: unknown[]
  merges?: unknown[]
  truncated?: string[]
  elapsed_s?: number
}

export interface OpenMovieAudit {
  judge_model?: string
  version: string
  asset_id: string
  stage?: string | null
  params: {
    cluster_before_judge?: boolean
    modalities: string[]
    generation_batch: OpenGenerationBatch
    web_memes_enabled: boolean
    web_memes_provider?: string | null
    web_derived_budget: number
    web_generic_budget: number
    film_references_count?: number
  }
  timing: OpenAuditTiming
  stage1: { raw_items?: number; merged_items?: number; requests?: unknown[] }
  stage2: { items?: number; film_references?: FilmReferenceAudit[]; requests?: unknown[] }
  character?: CharacterGenerationAudit
  web_search: { provider?: string; derived?: SearchAudit; generic?: SearchAudit }
  candidates: {
    candidate_id: string
    tag: string
    desc: string
    dir_path: string
    scenes: string[]
    reason: string
    source: CandidateSource
    level: 'scene' | 'content' | 'character'
    target?: { scope: 'content' | 'scene' | 'character'; id: string }
  }[]
  judge: { input_ids?: string[]; verdicts?: Record<string, JudgeVerdictRow>; trace?: unknown }
  accepted: (OpenLabelMount & { tag: string; candidate: string; evidence: string[] })[]
  dropped: {
    candidate_id: string
    tag: string
    stage: string
    why: string
    kept?: string
    kept_tag?: string
    representative?: string
    representative_tag?: string
    cluster_size?: number
    noise_samples?: number
  }[]
  clustering: {
    algorithm?: string
    noise_by_candidate?: Record<string, number>
    clusters?: { members: string[]; size?: number; representative: string; noise: boolean }[]
  }
  semantic_dedup: unknown
  library: unknown
  directory_paths: Record<string, string>
  error?: string
  skipped_reason?: string
}

/** 评审现场（review/<tt>.json）：逐批原始响应与失败原因。 */
export interface OpenMovieReviewTrace {
  error: string | null
  timing?: OpenAuditTiming
  batches?: { queue_ms?: number; attempt: number; raw: string; error?: string; targets?: string[]; missing?: string[] }[]
  budget?: number
}

/** 单片诊断：两份现场都可能缺（produce 失败无审计 / 未评审无 review）。 */
export interface OpenMovieDiagnostics {
  tt: string
  audit: OpenMovieAudit | null
  review: OpenMovieReviewTrace | null
}

/** 产物文件名（后端 files 端点白名单五件套；report.json 有专用 /report
 * 端点、不在白名单——结构化读走 getOpenReport，文件端点只供下载原始产物）。 */
export type OpenFileName =
  | 'report.md'
  | 'metrics.csv'
  | 'raw_results.json'
  | 'meta.json'
  | 'progress.jsonl'

export function listOpenMovies(datasetRoot: string): Promise<MovieRef[]> {
  const query = new URLSearchParams({ dataset_root: datasetRoot })
  return apiFetch<MovieRef[]>(`/api/v1/eval/open/movies?${query}`)
}

/** 当前生效的开放评测数据集根。 */
export function getOpenDatasetRoot(): Promise<DatasetRootInfo> {
  return apiFetch<DatasetRootInfo>('/api/v1/eval/open/dataset-root')
}

export function listOpenDirectories(libraryPath: string): Promise<{ value: string; label: string }[]> {
  const query = new URLSearchParams({ library_xlsx_path: libraryPath })
  return apiFetch(`/api/v1/eval/open/directories?${query}`)
}

/** 设置开放评测使用的根目录。 */
export function setOpenDatasetRoot(root: string): Promise<DatasetRootInfo> {
  return apiFetch<DatasetRootInfo>('/api/v1/eval/open/dataset-root', {
    method: 'POST',
    body: JSON.stringify({ root }),
  })
}

/** 起跑并返回 run_id，进度经 listOpenRuns 轮询。 */
export function startOpenRun(req: StartOpenRunRequest): Promise<{ run_id: string }> {
  return apiFetch<{ run_id: string }>('/api/v1/eval/open/runs', {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** 开放评测历史 run 摘要（磁盘扫描，started_at 降序；摘要五键无报告 → null）。 */
export function listOpenRuns(): Promise<OpenRunSummary[]> {
  return apiFetch<OpenRunSummary[]>('/api/v1/eval/open/runs')
}

/** run 进度详情：注册表优先（活值）、磁盘历史兜底（上一进程的 run/中断
 * run）；两处都没有 → 404。 */
export function getOpenRun(runId: string): Promise<RunStatus> {
  return apiFetch<RunStatus>(`/api/v1/eval/open/runs/${runId}`)
}

/** 请求取消 → ok：受理 true（worker 不再提交新片，在途片跑完）；run
 * 不存在或已终态 → false（幂等意图，重复取消不报错）。 */
export function cancelOpenRun(runId: string): Promise<{ ok: boolean }> {
  return apiFetch<{ ok: boolean }>(`/api/v1/eval/open/runs/${runId}/cancel`, {
    method: 'POST',
  })
}

/** 失败用例原地重试（eval-retry 2026-12）：失败片与未跑余量片重跑、
 * 成功片结转（D5：review_error 片归 rereview，不在重试面）——响应 =
 * 入场后的 run 进度（与 getOpenRun 同形，直接进 activeRuns 轮询）；
 * 达上限 → 409、守卫/老 run/空集 → 400（detail 经 ApiError.message
 * 透出）。 */
export function retryOpenRun(runId: string): Promise<RunStatus> {
  return apiFetch<RunStatus>(`/api/v1/eval/open/runs/${runId}/retry`, {
    method: 'POST',
  })
}

/** 删除终态 run（磁盘产物 + 进程内注册表）→ {ok: true}；运行中（含终态
 * 落盘窄窗口）→ 409 detail 带原因；不存在/已删 → 404（重复删除即 404）。
 * 经 ApiError.message 透出后端 detail。 */
export function deleteOpenRun(runId: string): Promise<{ ok: boolean }> {
  return apiFetch<{ ok: boolean }>(`/api/v1/eval/open/runs/${runId}`, {
    method: 'DELETE',
  })
}

/** 报告 JSON（report.json 原样透出）：无报告/截断 → 404（meta→raw→report
 * 写序的非原子窗口，读侧容错不抛 500）。 */
export function getOpenReport(runId: string): Promise<OpenEvalReport> {
  return apiFetch<OpenEvalReport>(`/api/v1/eval/open/runs/${runId}/report`)
}

/** 单片诊断（逐片明细展开时懒加载）：生产审计 + 评审原始响应。整片产出
 * 为 0 时报告没有任何标签行，候选去向只能从这里看。两份都没有 → 404。 */
export function getOpenMovieDiagnostics(runId: string, tt: string): Promise<OpenMovieDiagnostics> {
  return apiFetch<OpenMovieDiagnostics>(`/api/v1/eval/open/runs/${runId}/movies/${tt}/diagnostics`)
}

/** 产物下载路径（白名单五件套）：纯路径拼接供 <a href>/window.open 使用，
 * 不经 apiFetch（非 JSON 响应）。 */
export function openFileUrl(runId: string, name: OpenFileName): string {
  return `/api/v1/eval/open/runs/${runId}/files/${name}`
}


export function rereviewOpenRun(runId: string) {
  return apiFetch<{ run_id: string; source_run_id: string } & (
    | { status: 'running' }
    | { status?: undefined; reviewed: number; review_failed: number }
  )>(
    `/api/v1/eval/open/runs/${runId}/rereview?wait=false`, { method: 'POST' },
  )
}
