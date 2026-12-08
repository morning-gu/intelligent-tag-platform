// 标签导入 API：上传后返回已受理的后台任务，结果通过任务详情读取。
import { apiFetch } from './client'

/** 单条治理问题明细（与后端 IssueOut / governance.Issue 字段一一对应）。 */
export interface ImportIssue {
  tag_name: string
  code: string
  detail: string
}

/** 单行解析失败明细（与后端 ParseErrorOut / governance.excel.RowError 一致）。 */
export interface ImportParseError {
  row_number: number
  tag_name: string | null
  code: string
  detail: string
}

/** 导入结果摘要（与后端 ImportSummary 一致）：total 为传入治理的标签
 * 定义行数（目录行落 tag_catalog 不计入；行级解析错误的行不计入），
 * skipped = total - inserted；parse_errors 为行级解析错误明细。 */
export interface ImportSummary {
  total: number
  inserted: number
  skipped: number
  issues: ImportIssue[]
  parse_errors: ImportParseError[]
}

export interface ImportTask {
  run_id: string
  file_name: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'interrupted'
  step: 'queued' | 'parsing' | 'importing' | 'finished'
  created_at: string
  finished_at: string | null
  parsed_rows: number | null
  parse_error_count: number | null
}

export interface ImportTaskDetail extends ImportTask {
  summary: ImportSummary | null
  error: string | null
}

export function importTags(file: File): Promise<ImportTask> {
  const form = new FormData()
  form.append('file', file)
  return apiFetch<ImportTask>('/api/v1/imports/tasks', { method: 'POST', body: form })
}

export function listImportTasks(): Promise<ImportTask[]> {
  return apiFetch<ImportTask[]>('/api/v1/imports/tasks')
}

export function getImportTask(runId: string): Promise<ImportTaskDetail> {
  return apiFetch<ImportTaskDetail>(`/api/v1/imports/tasks/${encodeURIComponent(runId)}`)
}
