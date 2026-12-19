import { apiFetch } from './client'
import type { DirType } from './catalog'

/** /library/tree 目录树节点（orchestration.tags.library_tree 装配）：目录
 * 选项需要的 applicable_scope（挂载粒度）仅该端点透出——/tags 的
 * TagNodeOut 未携带，故目录下拉数据源用库树（拍板 6 粒度跟随目录联动的
 * 数据前提），替代旧的 /tags?kind=dir 分页拉取。 */
interface LibraryTreeDir {
  dir_id: string
  dir_name: string
  dir_type: string | null
  applicable_scope: string | null
  children: LibraryTreeDir[]
}

/** 目录下拉选项（value=id、label=从根到本目录的路径串），带目录类型与
 * 适用粒度：调用方按场景过滤（联网打标任务只列 dir_online）、闭环任务按
 * applicable_scope 做粒度跟随联动。 */
export interface TagDirectoryOption {
  value: string
  label: string
  dir_type: DirType | null
  applicable_scope: string | null
}

/** 全量目录下拉选项：/library/tree 一次取回后 DFS 平铺（label 为路径串），
 * 按路径排序保持下拉顺序稳定（树序为父前子后，与旧 /tags 名字序平铺一致）。 */
export async function fetchTagDirectoryOptions(): Promise<TagDirectoryOption[]> {
  const tree = await apiFetch<{ dirs: LibraryTreeDir[] }>('/api/v1/library/tree')
  const options: TagDirectoryOption[] = []
  const walk = (dirs: LibraryTreeDir[], path: string[]) => {
    for (const dir of dirs) {
      const nextPath = [...path, dir.dir_name]
      options.push({
        value: dir.dir_id,
        label: nextPath.join(' / '),
        dir_type: (dir.dir_type as DirType | null) ?? null,
        applicable_scope: dir.applicable_scope,
      })
      walk(dir.children ?? [], nextPath)
    }
  }
  walk(tree.dirs ?? [], [])
  return options.sort((a, b) => (a.label < b.label ? -1 : a.label > b.label ? 1 : 0))
}
