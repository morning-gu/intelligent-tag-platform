// 联网搜索评测 API：/eval/websearch 路由族的类型契约与取数函数。
// 镜像 evalOpen.ts 但去评审链路（统计型报告无 judge/review/诊断端点）。
// 类型形状与后端 tagplatform/api/routers/eval.py 的 Pydantic 模型、
// websearch_report.assemble_websearch_report 组装的 report.json 结构一致：
// 后端 None（无报告/算不出）一律以 null 透传，前端按「暂无」口径呈现
// （None≠0 纪律）。dataset 三端点与闭环共享 override 状态（写的是同一个
// override），本模块仍提供独立封装——路径语义清晰、两页互不 import。
// 产物文件下载走 <a href> 原生下载，websearchFileUrl 只拼路径不请求。
import { apiFetch } from './client'
import type {
  DatasetInfo,
  DatasetRootInfo,
  MovieRef,
  MovieSelection,
  RunStatus,
} from './eval'

// 共享形状（与闭环后端契约逐一相同）经本模块转出口，页面侧一处 import：
export type { DatasetInfo, DatasetRootInfo, MovieRef, MovieSelection, RunStatus }

/** 起跑请求体（与后端 StartWebSearchRunRequest 一致）。policy 仅
* search_provider 可选（bocha/baidu/wikipedia），其余策略（含并发度）
* 走服务端默认——表单不再暴露并发度字段。三路径输入（数据层重构
* Task 10/13）同闭环：library_xlsx_path 必填（类型层钉死——评测链零
* DB，库装配唯一来源就是这份 xlsx）、gt_path 兼容可选（UI 不再填——
* 选数据集即选真值，服务端按 root/gt/{dataset}.csv 推导；显式给出时
* 以该文件为准）、dataset_root 留空回落进程 override/settings（一次性
* 最高优先覆盖）。 */
export interface StartWebSearchRunRequest {
  dataset: string
  movies: MovieSelection
 policy?: { search_provider?: 'bocha' | 'baidu' | 'wikipedia' }
  library_xlsx_path: string
  gt_path?: string
  dataset_root?: string
}

/** 历史摘要行（与后端 WebSearchRunSummaryOut 一致）：基础行字段与闭环
 * 同形（done/total/failed 等允许 null——磁盘兜底行宁缺勿崩）；摘要键
 * 由 _read_websearch_summary 直读 report.json 的 summary 出（报告缺失/
 * 截断/旧 v1 无 GT 段 → 对应键 null，宁缺勿假）；GT 三键为 combined
 * 口径宏平均（无 GT 对比的 run → null「暂无」）。 */
export interface WebSearchRunSummary {
  run_id: string
  dataset_id: string | null
  status: string
  done: number | null
  total: number | null
  failed: number | null
  started_at: string | null
  finished_at: string | null
  error: string | null
  awards: number | null
  sources: number | null
  new_ratio: number | null
  confidence_with_hits: number | null
  avg_per_movie: number | null
  gt_precision: number | null
  gt_recall: number | null
  gt_f1: number | null
}

/** 奖项新词行（report.json movies[].awards 行）：origin=generated、
 * tag_id=None 的产出——挂「获奖情况/荣誉」目录的候选新词。 */
export interface WebSearchAwardRow {
  name: string
  desc: string | null
  reason: string | null
}

/** 素材来源命中行（report.json movies[].sources 行）：origin=catalog、
 * tag_id 必填库内词。 */
export interface WebSearchSourceRow {
  tag_id: string
  tag_name: string
  reason: string | null
}

/** 检索证据行（report.json movies[].evidence 行）：producer 全片共享的
 * Evidence 去重转行——url 为 null 表示该条无来源链接（仍有描述）。 */
export interface WebSearchEvidenceRow {
  description: string
  url: string | null
}

/** 逐片明细行（report.json movies 行）。 */
export interface WebSearchMovieRow {
  tt: string
  title: string
  ok: boolean
  error: string | null
  elapsed_ms: number
  awards: WebSearchAwardRow[]
  sources: WebSearchSourceRow[]
  evidence: WebSearchEvidenceRow[]
  confidence: number | null
}

/** GT 对比单维度宏平均（report.json gt.dimensions.* 行）：n = 参与
 * 该维度评分的影片数（该维度 GT 为空的片不进分母，None≠0）。 */
export interface WebSearchGtDimension {
  precision: number | null
  recall: number | null
  f1: number | null
  n: number
}

/** GT 对比逐片行（report.json gt.per_movie 行）：hits/missed/
 * false_positives 为归一化名称（combined 口径——awards+sources 合并）。 */
export interface WebSearchGtMovieRow {
  tt: string
  hits: string[]
  missed: string[]
  false_positives: string[]
}

/** GT 对比段（report.json gt 键）：与闭环评测同款「对照真值」——
 * websearch-scores 集合真值按片分维度 P/R/F1 宏平均 + coverage。
 * 无 GT 快照的 run（旧 v1/tag-categories 缺失）→ null「暂无」。 */
export interface WebSearchGtSection {
  dimensions: {
    awards: WebSearchGtDimension | null
    sources: WebSearchGtDimension | null
    combined: WebSearchGtDimension | null
  }
  coverage: number | null
  gt_movies: number
  produced_movies: number
  per_movie: WebSearchGtMovieRow[]
}

/** 联网搜索评测报告（GET /runs/{id}/report，report.json 原样透出，与
 * assemble_websearch_report 结构一致，键名逐一镜像 websearch_report.py，
 * 改动前先读该模块的组装代码）：banner 为 **list[str]**（部分运行/小样本，
 * 全量干净 run → 空数组）；summary 摘要键见 WebSearchRunSummary；gt
 * 为 GT 对比段（null = 该 run 无 GT 对比）。 */
export interface WebSearchEvalReport {
  schema_version: number
  status: string
  banner: string[]
  sample_accounting: {
    total: number
    ok: number
    failed: number
  }
  summary: {
    awards: number
    sources: number
    produced_total: number
    new_ratio: number | null
    confidence_with_hits: number | null
    avg_per_movie: number | null
    gt_precision: number | null
    gt_recall: number | null
    gt_f1: number | null
  }
  produced_stats: {
    min: number | null
    median: number | null
    max: number | null
  }
  gt: WebSearchGtSection | null
  calibre: {
    llm_model: string
    embedding_model: string
    prompt_version: string | null
    library_version: string | null
    dataset_id: string | null
    search_provider: string | null
  }
  movies: WebSearchMovieRow[]
  failed_movies: { tt: string; error: string }[]
  warnings: string[]
}

/** 产物文件名（后端 files 端点白名单五件套；report.json 有专用 /report
 * 端点、不在白名单——结构化读走 getWebSearchReport，文件端点只供下载
 * 原始产物）。 */
export type WebSearchFileName =
  | 'report.md'
  | 'metrics.csv'
  | 'raw_results.json'
  | 'meta.json'
  | 'progress.jsonl'

/** 可评数据集列表（与闭环同状态：读路径走共享 effective_root）。 */
export function listWebSearchDatasets(): Promise<DatasetInfo[]> {
  return apiFetch<DatasetInfo[]>('/api/v1/eval/websearch/datasets')
}

/** 数据集的 usable 影片清单（选片列表用）；未知 dataset → 404。 */
export function listWebSearchMovies(datasetId: string): Promise<MovieRef[]> {
  return apiFetch<MovieRef[]>(`/api/v1/eval/websearch/datasets/${datasetId}/movies`)
}

/** 当前生效的数据集根（与闭环共享同一 override 状态：页面「当前生效」
 * 展示的服务端真相）。 */
export function getWebSearchDatasetRoot(): Promise<DatasetRootInfo> {
  return apiFetch<DatasetRootInfo>('/api/v1/eval/websearch/dataset-root')
}

/** 设置数据集根（写的是闭环服务的同一 override，重启回落 .env 默认）。 */
export function setWebSearchDatasetRoot(root: string): Promise<DatasetRootInfo> {
  return apiFetch<DatasetRootInfo>('/api/v1/eval/websearch/dataset-root', {
    method: 'POST',
    body: JSON.stringify({ root }),
  })
}

/** 起跑：返回受理 run_id（进度经 listWebSearchRuns 轮询）。错误映射：
 * 三路径输入 422（库文件不存在/解析失败、gt 缺失或文件不存在、数据集根
 * 非目录——detail 带路径/明细，表单区透出）、未知 dataset → 404、校验
 * 失败（选片空/并发非法/库未就绪）→ 400、已有活跃 run → 409（含三方
 * 互斥——closed/open 任一活跃时 detail 带对端 run_id，均经
 * ApiError.message 透出后端 detail）。 */
export function startWebSearchRun(req: StartWebSearchRunRequest): Promise<{ run_id: string }> {
  return apiFetch<{ run_id: string }>('/api/v1/eval/websearch/runs', {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** 联网搜索评测历史 run 摘要（磁盘扫描，started_at 降序；摘要五键无
 * 报告 → null）。 */
export function listWebSearchRuns(): Promise<WebSearchRunSummary[]> {
  return apiFetch<WebSearchRunSummary[]>('/api/v1/eval/websearch/runs')
}

/** run 进度详情：注册表优先（活值）、磁盘历史兜底；两处都没有 → 404。 */
export function getWebSearchRun(runId: string): Promise<RunStatus> {
  return apiFetch<RunStatus>(`/api/v1/eval/websearch/runs/${runId}`)
}

/** 请求取消 → ok：受理 true（worker 不再提交新片，在途片跑完）；run
 * 不存在或已终态 → false（幂等意图，重复取消不报错）。 */
export function cancelWebSearchRun(runId: string): Promise<{ ok: boolean }> {
  return apiFetch<{ ok: boolean }>(`/api/v1/eval/websearch/runs/${runId}/cancel`, {
    method: 'POST',
  })
}

/** 失败用例原地重试（eval-retry 2026-12）：失败片与未跑余量片重跑、
 * 成功片结转——响应 = 入场后的 run 进度（与 getWebSearchRun 同形，
 * 直接进 activeRuns 轮询）；达上限 → 409、守卫/老 run/空集 → 400
 * （detail 经 ApiError.message 透出）。 */
export function retryWebSearchRun(runId: string): Promise<RunStatus> {
  return apiFetch<RunStatus>(`/api/v1/eval/websearch/runs/${runId}/retry`, {
    method: 'POST',
  })
}

/** 删除终态 run（磁盘产物 + 进程内注册表）→ {ok: true}；运行中 → 409
 * detail 带原因；不存在/已删 → 404。经 ApiError.message 透出后端 detail。 */
export function deleteWebSearchRun(runId: string): Promise<{ ok: boolean }> {
  return apiFetch<{ ok: boolean }>(`/api/v1/eval/websearch/runs/${runId}`, {
    method: 'DELETE',
  })
}

/** 报告 JSON（report.json 原样透出；运行中回落 live.json）：无报告/截断
 * → 404（读侧容错不抛 500）。 */
export function getWebSearchReport(runId: string): Promise<WebSearchEvalReport> {
  return apiFetch<WebSearchEvalReport>(`/api/v1/eval/websearch/runs/${runId}/report`)
}

/** 产物下载路径（白名单五件套）：纯路径拼接供 <a href>/window.open 使用，
 * 不经 apiFetch（非 JSON 响应）。 */
export function websearchFileUrl(runId: string, name: WebSearchFileName): string {
  return `/api/v1/eval/websearch/runs/${runId}/files/${name}`
}
