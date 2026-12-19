import { fetchTagCatalog, type DirType, type TagNode } from './catalog'

/** 目录下拉选项（value=id、label=从根到本目录的路径串），并带目录类型供
 * 调用方按场景过滤（联网打标任务只列 dir_online）。 */
export async function fetchTagDirectoryOptions(): Promise<
  { value: string; label: string; dir_type: DirType | null }[]
> {
  const items: TagNode[] = []
  const limit = 100
  for (let offset = 0; ; offset += limit) {
    const page = await fetchTagCatalog({ kind: 'dir', limit, offset })
    items.push(...page.items)
    if (!page.items.length || items.length >= page.total) break
  }

  const byId = new Map(items.map((node) => [node.id, node]))
  return items.map((directory) => {
    const path: string[] = []
    const seen = new Set<string>()
    let node: TagNode | undefined = directory
    while (node && !seen.has(node.id)) {
      path.unshift(node.name)
      seen.add(node.id)
      node = node.parent_id ? byId.get(node.parent_id) : undefined
    }
    return { value: directory.id, label: path.join(' / '), dir_type: directory.dir_type }
  })
}
