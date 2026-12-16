// 预览和清空共用五张业务表的计数，磁盘运行记录单独保存。
import { apiFetch } from './client'

/** 清空/删除操作的行数快照（与后端 ClearCountsOut 同形，五键固定）。 */
export interface ClearCounts {
  pre_asset_tag: number
  asset_tag: number
  asset_meme_tag: number
  tag_define: number
  tag_catalog: number
}

/** DELETE 响应：ok + counts。 */
export interface ClearResult {
  ok: boolean
  counts: ClearCounts
}

/** 预览响应：scope + counts（与 DELETE 的 counts 同源同形）。 */
export interface ClearPreview {
  scope: string
  counts: ClearCounts
}

/** 计数预览（只读）：确认弹窗"将删除 N 行"的数据源（标签库清空走
 * tags 预览端点）。 */
export function fetchClearPreview(): Promise<ClearPreview> {
  return apiFetch<ClearPreview>('/api/v1/tags/clear-preview')
}

/** 清空标签库（级联全部内容标签数据；run 磁盘产物幸存）。 */
export function clearTagLibrary(): Promise<ClearResult> {
  return apiFetch<ClearResult>('/api/v1/tags', { method: 'DELETE' })
}
