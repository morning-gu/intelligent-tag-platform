// 清空标签库 API（clear-reset，数据层重构 Task 12 收缩）：标签库清空
// DELETE 端点 + 计数预览。类型形状与后端 orchestration/_shared.py 的
// ClearCountsOut/ClearResultOut/ClearPreviewOut 一致（九键全量，缺省 0
// 不省略）；权限 admin（非 admin → 403，未登录 → 401，经 ApiError 抛出）。
// 内容侧重置端点（/assets/*、/content/* 的清空/删除）已随媒体链下线，
// 相应函数删除（消费方内容管理页已改数据集只读浏览）。
import { apiFetch } from './client'

/** 清空/删除操作的行数快照（与后端 ClearCountsOut 同形，九键固定）。 */
export interface ClearCounts {
  pre_asset_tag: number
  asset_tag: number
  generation_tasks: number
  quality_evaluations: number
  asset_build_task: number
  media_assets: number
  scenes: number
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

/** 清空标签库（级联全部内容标签数据与任务历史）。 */
export function clearTagLibrary(): Promise<ClearResult> {
  return apiFetch<ClearResult>('/api/v1/tags', { method: 'DELETE' })
}
