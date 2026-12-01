import { fetchTagCatalog, type TagNode } from './catalog'

export async function fetchTagDirectoryOptions(): Promise<{ value: string; label: string }[]> {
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
    return { value: directory.id, label: path.join(' / ') }
  })
}
