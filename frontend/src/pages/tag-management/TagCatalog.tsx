// 标签库页（类文件浏览器双栏结构）：
// - 左侧目录导航树（懒加载 kind=dir）：始终清晰呈现分类体系，点击目录即切换右侧范围；
// - 右侧内容工作区：顶部路径面包屑 + 搜索/导出/清空工具栏 + 扁平子项列表（点击目录钻入，
//   点击标签或「详情」打开右侧抽屉，彻底告别杂糅展开行与伪返回行）；
// - 右侧详情抽屉：完整路径跳转、别名徽章、启用/停用与删除（仅 kind=tag）。
import {
  Alert,
  Breadcrumb,
  Button,
  Descriptions,
  Drawer,
  Empty,
  Input,
  Modal,
  Space,
  Table,
  Tag,
  Typography,
} from 'antd'
import type { TableProps } from 'antd'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import {
  downloadTagCatalog,
  fetchTagCatalog,
  fetchTagDetail,
  activateTag,
  deactivateTag,
  deleteTag,
  type TagNode,
  type TagNodeDetail,
} from '../../api/catalog'
import { clearTagLibrary } from '../../api/clear'
import { listImportTasks } from '../../api/imports'
import ClearConfirmModal from '../../components/ClearConfirmModal'
import type { ClearOpConfig } from '../../components/ClearConfirmModal'
import { ChevronRightIcon, DownloadIcon, FolderIcon } from '../../components/ui/Icons'
import type { AuthedOutlet } from '../Layout'

const TAG_STATUS_LABELS: Record<string, string> = {
  active: '启用',
  deprecated: '停用',
}
const TAG_STATUS_COLORS: Record<string, string> = {
  active: 'green',
  deprecated: 'orange',
}

function sortDirectoriesFirst<T extends TagNode>(items: T[]): T[] {
  return [...items].sort(
    (left, right) => Number(right.kind === 'dir') - Number(left.kind === 'dir'),
  )
}

type DirTreeNode = TagNode & { children?: DirTreeNode[] }

function updateDirChildren(
  nodes: DirTreeNode[],
  parentId: string,
  children: TagNode[],
): DirTreeNode[] {
  return nodes.map((node) => {
    if (node.id === parentId) {
      return {
        ...node,
        children: sortDirectoriesFirst(children.filter((c) => c.kind === 'dir')),
      }
    }
    if (node.children) {
      return { ...node, children: updateDirChildren(node.children, parentId, children) }
    }
    return node
  })
}

function findBreadcrumbPath(
  nodes: DirTreeNode[],
  targetId: string,
): Array<{ id: string; name: string }> | null {
  for (const node of nodes) {
    if (node.id === targetId) return [{ id: node.id, name: node.name }]
    if (node.children) {
      const sub = findBreadcrumbPath(node.children, targetId)
      if (sub) return [{ id: node.id, name: node.name }, ...sub]
    }
  }
  return null
}

export default function TagCatalog() {
  // —— 左侧目录树（独立维护已加载的目录层级） ——
  const [dirTree, setDirTree] = useState<DirTreeNode[]>([])
  const [expandedDirIds, setExpandedDirIds] = useState<string[]>([])

  // —— 右侧当前范围内容列表 ——
  const [items, setItems] = useState<TagNode[]>([])
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [exporting, setExporting] = useState(false)

  // —— 当前目录范围与搜索 ——
  const [searchQ, setSearchQ] = useState('')
  const [inputQ, setInputQ] = useState('')
  const [scopeId, setScopeId] = useState<string | undefined>()
  const [scopeLabel, setScopeLabel] = useState<string | undefined>()
  const latestImport = useRef<string | null>(null)
  const catalogRequest = useRef(0)

  // —— 详情 Drawer ——
  const [selectedTagId, setSelectedTagId] = useState<string | null>(null)
  const [detail, setDetail] = useState<TagNodeDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [statusUpdating, setStatusUpdating] = useState(false)
  const [deleting, setDeleting] = useState(false)

  // —— 清空标签库（admin 门控） ——
  const outlet = useOutletContext<AuthedOutlet>() as AuthedOutlet | undefined
  const isAdmin = outlet?.user?.role === 'admin'
  const [clearOp, setClearOp] = useState<ClearOpConfig | null>(null)

  function openClearLibrary() {
    setClearOp({
      title: '清空标签库',
      description:
        '将删除全部标签目录与标签定义，连同全部内容的标签数据与生成任务历史。导入批次与审计日志保留。此操作不可撤销。',
      execute: clearTagLibrary,
      onDone: () => {
        setDirTree([])
        setExpandedDirIds([])
        if (scopeId === undefined && searchQ === '') {
          void loadCatalog()
        } else {
          selectDirectory(undefined)
        }
      },
      onExport: () => void exportCatalog(),
    })
  }

  async function exportCatalog() {
    setExporting(true)
    try {
      const blob = await downloadTagCatalog({ q: searchQ, scope_id: scopeId })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = 'tags-export.zip'
      link.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : '标签导出失败')
    } finally {
      setExporting(false)
    }
  }

  const loadCatalog = useCallback(async () => {
    const request = ++catalogRequest.current
    setLoading(true)
    try {
      const res = await fetchTagCatalog({
        q: searchQ,
        parent_id: scopeId,
        root: scopeId === undefined && searchQ === '' ? true : undefined,
      })
      if (request !== catalogRequest.current) return false
      const sorted = sortDirectoriesFirst(res.items)
      setItems(sorted)
      if (scopeId === undefined && searchQ === '') {
        setDirTree((prev) => {
          const prevMap = new Map(prev.map((n) => [n.id, n]))
          return sorted
            .filter((n) => n.kind === 'dir')
            .map((n) => ({ ...n, children: prevMap.get(n.id)?.children }))
        })
      } else if (scopeId !== undefined && searchQ === '') {
        setDirTree((prev) => updateDirChildren(prev, scopeId, sorted))
      }
      setLoadError(null)
      return true
    } catch (err) {
      if (request === catalogRequest.current) {
        setLoadError(err instanceof Error ? err.message : '标签库加载失败')
      }
      return false
    } finally {
      if (request === catalogRequest.current) setLoading(false)
    }
  }, [scopeId, searchQ])

  useEffect(() => {
    let cancelled = false
    queueMicrotask(() => {
      if (!cancelled) void loadCatalog()
    })
    return () => {
      cancelled = true
    }
  }, [loadCatalog])

  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout>
    async function checkImports() {
      try {
        if (!document.hidden) {
          const tasks = await listImportTasks()
          if (stopped) return
          const revision = tasks
            .filter((task) => task.status === 'succeeded' && task.finished_at)
            .map((task) => `${task.finished_at}:${task.run_id}`)
            .sort()
            .at(-1)
          if (revision && revision !== latestImport.current) {
            if (await loadCatalog()) latestImport.current = revision
          }
        }
      } catch {
        // 刷新提示不可用不影响标签库常规操作
      }
      if (!stopped) timer = setTimeout(() => void checkImports(), 2000)
    }
    void checkImports()
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [loadCatalog])

  function openTag(tagId: string) {
    setDetail(null)
    setDetailError(null)
    setDetailLoading(true)
    setSelectedTagId(tagId)
  }

  useEffect(() => {
    if (selectedTagId === null) return
    let cancelled = false
    fetchTagDetail(selectedTagId).then(
      (d) => {
        if (!cancelled) {
          setDetail(d)
          setDetailLoading(false)
        }
      },
      (err) => {
        if (!cancelled) {
          setDetailError(err instanceof Error ? err.message : '标签详情加载失败')
          setDetailLoading(false)
        }
      },
    )
    return () => {
      cancelled = true
    }
  }, [selectedTagId])

  function selectDirectory(directoryId: string | undefined, directoryName?: string) {
    setSelectedTagId(null)
    setSearchQ('')
    setInputQ('')
    setScopeId(directoryId)
    setScopeLabel(directoryName)
    if (directoryId) {
      setExpandedDirIds((prev) => (prev.includes(directoryId) ? prev : [...prev, directoryId]))
    }
  }

  async function toggleTreeDir(node: DirTreeNode) {
    const isOpen = expandedDirIds.includes(node.id)
    setExpandedDirIds((prev) =>
      isOpen ? prev.filter((id) => id !== node.id) : [...prev, node.id],
    )
    if (!isOpen && node.children === undefined && node.has_children) {
      try {
        const res = await fetchTagCatalog({ parent_id: node.id, kind: 'dir' })
        setDirTree((current) => updateDirChildren(current, node.id, res.items))
      } catch (err) {
        setLoadError(err instanceof Error ? err.message : '下级目录加载失败')
      }
    }
  }

  function confirmDeleteTag(tag: TagNodeDetail) {
    Modal.confirm({
      title: '删除标签',
      content: `确定删除标签“${tag.name}”吗？如果目录为空，空目录也会被删除。`,
      okText: '删除',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: async () => {
        setDeleting(true)
        try {
          const result = await deleteTag(tag.id)
          const nextParent = result.parent_id ?? undefined
          setSelectedTagId(null)
          if (nextParent === scopeId && searchQ === '') {
            await loadCatalog()
          } else {
            selectDirectory(nextParent, result.parent_name ?? undefined)
          }
        } catch (err) {
          setDetailError(err instanceof Error ? err.message : '删除标签失败')
        } finally {
          setDeleting(false)
        }
      },
    })
  }

  function renderDirNodes(nodes: DirTreeNode[], depth = 0) {
    return nodes.map((node) => {
      const expanded = expandedDirIds.includes(node.id)
      const active = scopeId === node.id && searchQ === ''
      return (
        <div key={node.id}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              paddingLeft: depth * 14,
            }}
          >
            {node.has_children ? (
              <button
                type="button"
                className="ui-tree-expand-btn"
                aria-label={expanded ? `收起 ${node.name}` : `展开 ${node.name}`}
                onClick={(e) => {
                  e.stopPropagation()
                  void toggleTreeDir(node)
                }}
              >
                <ChevronRightIcon
                  style={{
                    transform: expanded ? 'rotate(90deg)' : 'rotate(0deg)',
                    transition: 'transform 0.15s ease',
                  }}
                />
              </button>
            ) : (
              <span style={{ width: 20, flexShrink: 0 }} />
            )}
            <button
              type="button"
              className={`ui-tree-item${active ? ' ui-tree-item--active' : ''}`}
              onClick={() => selectDirectory(node.id, node.name)}
            >
              <FolderIcon style={{ flexShrink: 0 }} />
              <span
                style={{
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                  whiteSpace: 'nowrap',
                }}
              >
                {node.name}
              </span>
            </button>
          </div>
          {expanded && node.children && node.children.length > 0 && (
            <div>{renderDirNodes(node.children, depth + 1)}</div>
          )}
        </div>
      )
    })
  }

  const trail =
    scopeId !== undefined
      ? (findBreadcrumbPath(dirTree, scopeId) ?? [{ id: scopeId, name: scopeLabel ?? scopeId }])
      : []

  const dirCount = items.filter((i) => i.kind === 'dir').length
  const tagCount = items.length - dirCount

  const columns: TableProps<TagNode>['columns'] = [
    {
      title: '名称',
      dataIndex: 'name',
      width: '28%',
      render: (name: string, record: TagNode) => (
        <Space size={8}>
          <span
            className={`ui-kind-badge ${
              record.kind === 'dir' ? 'ui-kind-badge--dir' : 'ui-kind-badge--tag'
            }`}
          >
            {record.kind === 'dir' ? '目录' : '标签'}
          </span>
          <Typography.Text strong={record.kind === 'dir'}>{name}</Typography.Text>
        </Space>
      ),
    },
    {
      title: '描述',
      dataIndex: 'description',
      render: (v: string, record: TagNode) => (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <Typography.Text style={{ color: 'var(--ink-secondary)' }}>
            {v || '—'}
          </Typography.Text>
          {record.aliases.length > 0 && (
            <Space wrap size={[4, 4]}>
              {record.aliases.slice(0, 4).map((alias) => (
                <Tag key={alias} style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
                  {alias}
                </Tag>
              ))}
              {record.aliases.length > 4 && (
                <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
                  {`+${record.aliases.length - 4}`}
                </Typography.Text>
              )}
            </Space>
          )}
        </div>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 88,
      render: (v: string | null) =>
        v === null ? (
          <Typography.Text type="secondary">—</Typography.Text>
        ) : (
          <Tag color={TAG_STATUS_COLORS[v] ?? 'default'}>{TAG_STATUS_LABELS[v] ?? v}</Tag>
        ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 116,
      render: (_, record) => (
        <Space size={4} onClick={(e) => e.stopPropagation()}>
          {record.kind === 'dir' && record.has_children && (
            <Button
              type="link"
              size="small"
              style={{ paddingInline: 4 }}
              onClick={() => selectDirectory(record.id, record.name)}
            >
              进入
            </Button>
          )}
          <Button
            type="link"
            size="small"
            style={{ paddingInline: 4 }}
            onClick={() => openTag(record.id)}
          >
            详情
          </Button>
        </Space>
      ),
    },
  ]

  return (
    <div className="ui-split ui-split--narrow-rail">
      <aside className="ui-rail" aria-label="目录导航">
        <div className="ui-rail-header">
          <h2 className="ui-rail-title">目录结构</h2>
          <span className="ui-count-pill">{`${dirTree.length} 根`}</span>
        </div>
        <div className="ui-rail-body">
          <button
            type="button"
            className={`ui-tree-item${scopeId === undefined && searchQ === '' ? ' ui-tree-item--active' : ''}`}
            onClick={() => selectDirectory(undefined)}
          >
            <FolderIcon style={{ flexShrink: 0 }} />
            <span>全部目录</span>
          </button>
          {dirTree.length === 0 && !loading ? (
            <Typography.Text
              type="secondary"
              style={{ padding: '12px 10px', fontSize: 12.5 }}
            >
              暂无目录节点
            </Typography.Text>
          ) : (
            renderDirNodes(dirTree)
          )}
        </div>
      </aside>

      <section
        className="ui-surface"
        style={{ display: 'flex', flexDirection: 'column', gap: 14 }}
      >
        <div className="ui-toolbar">
          <div className="ui-toolbar-group">
            <Breadcrumb
              items={[
                {
                  title: (
                    <Button
                      type="link"
                      size="small"
                      style={{ padding: 0, height: 'auto' }}
                      onClick={() => selectDirectory(undefined)}
                    >
                      全部目录
                    </Button>
                  ),
                },
                ...trail.map((node, idx) => ({
                  title:
                    idx === trail.length - 1 ? (
                      <Typography.Text strong>{node.name}</Typography.Text>
                    ) : (
                      <Button
                        type="link"
                        size="small"
                        style={{ padding: 0, height: 'auto' }}
                        onClick={() => selectDirectory(node.id, node.name)}
                      >
                        {node.name}
                      </Button>
                    ),
                })),
                ...(searchQ
                  ? [{ title: <Typography.Text type="secondary">{`搜索：${searchQ}`}</Typography.Text> }]
                  : []),
              ]}
            />
            <span className="ui-count-pill">{`${dirCount} 目录 · ${tagCount} 标签`}</span>
          </div>

          <div className="ui-toolbar-group">
            <Input.Search
              aria-label="名称搜索"
              placeholder="名称/别名搜索"
              enterButton="搜索"
              allowClear
              value={inputQ}
              onChange={(e) => setInputQ(e.target.value)}
              onSearch={(v) => setSearchQ(v)}
              style={{ width: 250 }}
            />
            <Button
              type="primary"
              icon={<DownloadIcon />}
              onClick={() => void exportCatalog()}
              loading={exporting}
            >
              标签导出
            </Button>
            {isAdmin && (
              <Button danger onClick={openClearLibrary}>
                清空标签库
              </Button>
            )}
          </div>
        </div>

        {loadError !== null && (
          <Alert type="error" showIcon title="标签库加载失败" description={loadError} />
        )}

        {items.length === 0 && !loading ? (
          <div style={{ padding: '36px 0' }}>
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={searchQ ? '未找到匹配的标签或目录' : '当前目录下暂无内容'}
            />
          </div>
        ) : (
          <Table<TagNode>
            rowKey="id"
            size="small"
            columns={columns}
            dataSource={items}
            loading={loading}
            onRow={(record) => ({
              onClick: () => {
                if (record.kind === 'dir' && record.has_children) {
                  selectDirectory(record.id, record.name)
                } else {
                  openTag(record.id)
                }
              },
              style: { cursor: 'pointer' },
            })}
            pagination={false}
          />
        )}
      </section>

      <Drawer
        title="节点详情"
        open={selectedTagId !== null}
        size={520}
        destroyOnHidden
        onClose={() => setSelectedTagId(null)}
      >
        {detailError !== null && (
          <Alert
            type="error"
            showIcon
            title="标签详情加载失败"
            description={detailError}
            style={{ marginBottom: 16 }}
          />
        )}
        {detailLoading && <Typography.Text type="secondary">详情加载中…</Typography.Text>}
        {detail !== null && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
            <Descriptions
              column={1}
              size="small"
              styles={{ label: { width: 76 } }}
              items={[
                {
                  key: 'kind',
                  label: '种类',
                  children: (
                    <Tag color={detail.kind === 'dir' ? 'blue' : 'green'}>
                      {detail.kind === 'dir' ? '目录' : '标签'}
                    </Tag>
                  ),
                },
                {
                  key: 'id',
                  label: 'ID',
                  children: <span className="ui-mono">{detail.id}</span>,
                },
                {
                  key: 'name',
                  label: '名称',
                  children: (
                    <Space size={4} wrap>
                      {(detail.path ?? [detail.name]).map((name, index) => {
                        const isSelf = index === (detail.path?.length ?? 1) - 1
                        const directoryId = detail.path_ids?.[index]
                        return isSelf || directoryId === undefined ? (
                          <span key={`${name}-${index}`}>
                            {index > 0 ? ' / ' : ''}
                            <strong>{name}</strong>
                          </span>
                        ) : (
                          <span key={`${name}-${index}`}>
                            {index > 0 ? ' / ' : ''}
                            <Button
                              type="link"
                              size="small"
                              onClick={() => selectDirectory(directoryId, name)}
                              style={{ padding: 0 }}
                            >
                              {name}
                            </Button>
                          </span>
                        )
                      })}
                    </Space>
                  ),
                },
                { key: 'desc', label: '描述', children: detail.description || '—' },
                {
                  key: 'status',
                  label: '状态',
                  children:
                    detail.status === null ? (
                      '—'
                    ) : (
                      <Tag color={TAG_STATUS_COLORS[detail.status] ?? 'default'}>
                        {TAG_STATUS_LABELS[detail.status] ?? detail.status}
                      </Tag>
                    ),
                },
                {
                  key: 'aliases',
                  label: '别名',
                  children:
                    detail.aliases.length === 0 ? (
                      '—'
                    ) : (
                      <Space wrap size={[4, 4]}>
                        {detail.aliases.map((a) => (
                          <Tag key={a} style={{ marginInlineEnd: 0 }}>
                            {a}
                          </Tag>
                        ))}
                      </Space>
                    ),
                },
              ]}
            />
            {detail.kind === 'tag' && (
              <div
                style={{
                  display: 'flex',
                  gap: 10,
                  paddingTop: 14,
                  borderTop: '1px solid var(--border-light)',
                }}
              >
                <Button
                  danger={detail.status === 'active'}
                  loading={statusUpdating}
                  onClick={async () => {
                    setStatusUpdating(true)
                    try {
                      const next =
                        detail.status === 'deprecated'
                          ? await activateTag(detail.id)
                          : await deactivateTag(detail.id)
                      setDetail(next)
                    } catch (err) {
                      setDetailError(err instanceof Error ? err.message : '状态更新失败')
                    } finally {
                      setStatusUpdating(false)
                    }
                  }}
                >
                  {detail.status === 'deprecated' ? '启用' : '停用'}
                </Button>
                <Button danger loading={deleting} onClick={() => confirmDeleteTag(detail)}>
                  删除
                </Button>
              </div>
            )}
          </div>
        )}
      </Drawer>

      <ClearConfirmModal
        open={clearOp !== null}
        onClose={() => setClearOp(null)}
        config={clearOp}
      />
    </div>
  )
}
