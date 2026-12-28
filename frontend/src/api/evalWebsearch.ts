// 联网搜索评测 API：/eval/websearch 路由族的类型契约与取数函数。
// 镜像 evalOpen.ts 但去评审链路（按目录指标报告无 judge/review/诊断端点）。
// 类型形状与后端 tagplatform/api/routers/eval.py 的 Pydantic 模型、
// websearch_report.assemble_websearch_report 组装的 report.json（schema v3）
// 结构一致：后端 None（无报告/算不出）一律以 null 透传，前端按「暂无」
// 口径呈现（None≠0 纪律）。dataset 三端点与闭环共享 override 状态（写的是
// 同一个 override），本模块仍提供独立封装——路径语义清晰、两页互不 import。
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

/** 联网搜索流程（表单「流程」映射的 policy 两字段）：v7 function calling
 * 智能体（搜索工具交给模型自主调用，缺省）、v6 新流程（按目录取检索关键
 * 字 → 检索 → 归纳 + 引用过滤）、v5 现有流程（对照基线，无关键字来源）。 */
export type WebSearchFlow = 'v5' | 'v6' | 'v7'

/** v6 关键字来源：custom 定制关键字 | generated 生成关键字（仅 v6 生效；
 * v7 检索词由模型自主决定，不消费该字段）。 */
export type WebSearchKeywordSource = 'custom' | 'generated'

/** 联网搜索供应商多选（v7 function calling 把各家工具 schema 并列下发；
 * douban 是豆瓣获奖页直查增益腿——勾选且全局开关开才注册）。 */
export type WebSearchProviderId = 'bocha' | 'baidu' | 'wikipedia' | 'douban'

/** 起跑请求体（与后端 StartWebSearchRunRequest 一致）。policy 放开
 * search_provider / search_providers（多选，v7 并列下发；v5/v6 取第一家）
 * 与 websearch_flow / websearch_keyword_source（表单「流程」三选一映射
 * 成后两字段），其余策略（含并发度）走服务端默认——表单不再暴露并发度
 * 字段。三路径输入（数据层重构 Task 10/13）同闭环：
 * library_xlsx_path 必填（类型层钉死——评测链零 DB，库装配唯一来源就是
 * 这份 xlsx）、gt_path 兼容可选（UI 不再填——选数据集即选真值，服务端按
 * root/gt/{dataset}.csv 推导；显式给出时以该文件为准）、dataset_root 留空
 * 回落进程 override/settings（一次性最高优先覆盖）。 */
export interface StartWebSearchRunRequest {
  dataset: string
  movies: MovieSelection
  policy?: {
    search_provider?: 'bocha' | 'baidu' | 'wikipedia'
    search_providers?: WebSearchProviderId[]
    websearch_flow?: WebSearchFlow
    websearch_keyword_source?: WebSearchKeywordSource
  }
  library_xlsx_path: string
  gt_path?: string
  dataset_root?: string
}

/** 历史摘要行（与后端 WebSearchRunSummaryOut 一致）：基础行字段与闭环
 * 同形（done/total/failed 等允许 null——磁盘兜底行宁缺勿崩）；指标三键
 * （precision / recall / f1——列表级宏平均）由 websearch_report
 * ._read_websearch_summary 直读 report.json 的 summary 出（报告缺失/截断
 * → 对应键 null，宁缺勿假）；运行中的行 report.json 未落盘 → 三键 null，
 * 前端取实时报告（live.json）喂行内指标列。 */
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
  precision: number | null
  recall: number | null
  f1: number | null
}

/** 产出标签行（report.json movies[].directories[].tags 行）：v6 起产出
 * 契约为固定值/泛化值都带 tag_id（泛化值带生成的 tag_id，固定值为库内词）。
 * tag_type 旧流程行与更早的旧 run 行为 null（无该口径）——按「暂无」呈现。 */
export interface WebSearchTagRow {
  tag_id: string | null
  tag_name: string
  tag_type: string | null
  origin: string
  reason: string | null
  evidence: WebSearchEvidenceRow[]
}

/** 被过滤标签行（目录审计 dropped 行 / 顶层跨片汇总 dropped）：cause 取
 * 后端 CAUSE_* 常量（格式错误/tag_id 不在目录标签清单/名称不合法/重复/
 * 未引用有效资料）。 */
export interface WebSearchDroppedTagRow {
  tag_id: string | null
  tag_name: string
  reason: string | null
  cause: string
}

/** 检索证据行（report.json 标签行 evidence）：按标签自己的引用还原——
 * url 为 null 表示该条无来源链接（仍有描述）。 */
export interface WebSearchEvidenceRow {
  description: string
  url: string | null
}

/** 单片 × 单目录行（report.json movies[].directories 行）：v6 条目带
 * keyword_source/keywords/elapsed_ms 审计键，v7 条目带
 * tool_rounds/tool_round_count/elapsed_ms（检索词与轮次由模型自主决定，
 * 关键字字段不落），双发（bocha both 模式）条目再带 ai_queries/
 * search_error（二跳还带 second_hop），v5 单发条目没有这些键（以
 * keyword_source/tool_rounds 键判漏斗口径、以 elapsed_ms 有无
 * 误判耗时列）；比对八键由报告补齐。
 * keyword_source/elapsed_ms/tool_rounds 允许 null：producer 提前返回片
 * （片名为空等）的合成零产出条目没有检索痕迹。
 * second_hop 为二跳重检摘要（queries=补查词、hits=标题级命中）。 */
export interface WebSearchMovieDirectoryRow {
  dir_id: string
  dir_name: string
  keyword_source?: WebSearchKeywordSource | null
  keywords?: string[] | null
  queries?: string[] | null
  ai_queries?: string[] | null
  search_error?: string | null
  second_hop?: WebSearchSecondHopSummary | null
  tool_rounds?: WebSearchToolRoundRow[] | null
  tool_round_count?: number | null
  hit_count?: number | null
  elapsed_ms?: number | null
  note: string
  tags: WebSearchTagRow[]
  dropped: WebSearchDroppedTagRow[]
  n_gt: number
  n_produced: number
  hits: string[]
  missed: string[]
  false_positives: string[]
  precision: number | null
  recall: number | null
  f1: number | null
}

/** 二跳重检摘要（audit entry second_hop）：queries=奖项名枚举补查词、
 * hits=标题级命中（text 为正文摘要，可截断展示）。 */
export interface WebSearchSecondHopSummary {
  queries: string[]
  query_count: number
  hit_count: number
  hits: WebSearchSecondHopHit[]
  search_error: string | null
  refined: boolean
}

export interface WebSearchSecondHopHit {
  title: string
  url: string
  text: string
}

/** v7 工具轮审计行（audit entry tool_rounds）：模型每轮 function call 的
 * 工具名/检索词/命中净增；error 非空 = 该轮失败回执（query 为空/工具
 * 未注册/检索失败）。 */
export interface WebSearchToolRoundRow {
  tool: string
  query: string
  hit_count: number
  new_hit_count?: number
  error?: string
}

/** 逐片明细行（report.json movies 行）：产出按目录分组（失败片
 * directories=[]——半截产出不可信）。 */
export interface WebSearchMovieRow {
  tt: string
  title: string
  ok: boolean
  error: string | null
  elapsed_ms: number
  directories: WebSearchMovieDirectoryRow[]
}

/** 目录指标行（report.json directories）：n_movies = 该目录下 GT 非空且
 * produce 成功的片数；P/R/F1 为该目录有效组合的宏平均（None≠0）。 */
export interface WebSearchDirectoryMetric {
  dir_name: string
  n_movies: number
  precision: number | null
  recall: number | null
  f1: number | null
}

/** 漏斗三段计数（report.json funnel）：kept = 全部产出标签数；raw = kept
 * + 被过滤条数；tag_valid = kept + 过滤原因≠引用过滤的条数（引用过滤是
 * 「资料没引到」的正常丢失，格式/重名/越清单才是管线缺陷，与保留标签
 * 同侧计入）。无 keyword_source 与 tool_rounds 键（v5 行）→ 整体
 * null「暂无」。 */
export interface WebSearchFunnelCounts {
  raw: number
  tag_valid: number
  kept: number
}

/** 顶层被过滤标签行（report.json dropped，跨片汇总）：带 tt/dir_name
 * 供漏斗下钻表逐行定位。 */
export interface WebSearchDroppedRow extends WebSearchDroppedTagRow {
  tt: string
  dir_name: string | null
}

/** 联网搜索评测报告（GET /runs/{id}/report，report.json 原样透出，与
 * assemble_websearch_report（schema v3）结构一致，键名逐一镜像
 * websearch_report.py，改动前先读该模块的组装代码）：banner 为
 * **list[str]**（部分运行/小样本，全量干净 run → 空数组）；summary 三键
 * 为列表级宏平均；funnel 为漏斗三段（v6/v7，v5 行缺口径键 → null）；mismatched_gt_tags 为真值
 * 里不在固定值目录标签清单内的名称。schema 非 3 的旧报告读侧 410 停用。 */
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
    precision: number | null
    recall: number | null
    f1: number | null
  }
  directories: WebSearchDirectoryMetric[]
  funnel: WebSearchFunnelCounts | null
  dropped: WebSearchDroppedRow[]
  mismatched_gt_tags: { dir_name: string; tag_name: string }[]
  calibre: {
    llm_model: string
    embedding_model: string
    prompt_version: string | null
    library_version: string | null
    dataset_id: string | null
    search_provider: string | null
    flow: string | null
    keyword_source: string | null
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

/** 可评数据集列表（读路径走共享 effective_root；数据集=新格式联网真值
 * 文件，闭环/开放列表不出现）。 */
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

/** 联网搜索评测历史 run 摘要（磁盘扫描，started_at 降序；指标三键无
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

/** 报告 JSON（report.json 原样透出；运行中回落 live.json——逐片增量发布，
 * 前端轮询即可看到产出逐片出现）：无报告/截断 → 404（读侧容错不抛
 * 500）；schema 非 3（旧报告）→ 410 停用。 */
export function getWebSearchReport(runId: string): Promise<WebSearchEvalReport> {
  return apiFetch<WebSearchEvalReport>(`/api/v1/eval/websearch/runs/${runId}/report`)
}

/** 产物下载路径（白名单五件套）：纯路径拼接供 <a href>/window.open 使用，
 * 不经 apiFetch（非 JSON 响应）。 */
export function websearchFileUrl(runId: string, name: WebSearchFileName): string {
  return `/api/v1/eval/websearch/runs/${runId}/files/${name}`
}
