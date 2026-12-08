// 标签导入 API（同步化 Task 12）：multipart 上传 → 请求内解析 + 治理双表
// 直写 → 200 一次性返回 ImportSummary（含行级解析错误明细）。旧任务链
// 端点（/import/tasks* 的列表/详情/撤销/导出）已随任务表退役删除；
// 坏表头/坏文件 → 422（header/坏字节错误明细经 ApiError.message 透出），
// 行级解析错误不拦截（明细随摘要 parse_errors 返回）。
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

/** 同步上传标签 Excel/XML：解析 → 治理双表直写 → 摘要一次性返回。 */
export function importTags(file: File): Promise<ImportSummary> {
  const form = new FormData()
  form.append('file', file)
  return apiFetch<ImportSummary>('/api/v1/imports', { method: 'POST', body: form })
}
