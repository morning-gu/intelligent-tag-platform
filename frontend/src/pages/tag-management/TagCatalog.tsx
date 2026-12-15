// 标签库页（类文件浏览器双栏结构 + 工具栏内联导入）：
// - 左侧目录导航树（懒加载 kind=dir）：始终清晰呈现分类体系，点击目录即切换右侧范围；
// - 右侧内容工作区：顶部路径面包屑 + 搜索/导入/导出/清空工具栏 + 扁平子项列表；
// - 导入标签文件：恢复最近一次后台导入的进度或结果，入库后刷新标签库；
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
  Statistic,
  Table,
  Tabs,
  Tag,
  Typography,
  Upload,
  message,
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
import { ApiError } from '../../api/client'
import {
  getImportTask,
  importTags,
  listImportTasks,
  type ImportSummary,
  type ImportTask,
  type ImportTaskDetail,
} from '../../api/imports'
import ClearConfirmModal from '../../components/ClearConfirmModal'
import type { ClearOpConfig } from '../../components/ClearConfirmModal'
import { ChevronRightIcon, DownloadIcon, FolderIcon, UploadIcon } from '../../components/ui/Icons'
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

function isImportActive(task: ImportTask) {
  return task.status === 'queued' || task.status === 'running'
}

function importProgressText(task: ImportTask) {
  if (task.step === 'parsing') return '正在解析文件…'
  if (task.step === 'importing') return `已解析 ${task.parsed_rows ?? 0} 行，正在计算向量并入库…`
  return '排队等待导入…'
}

function ImportResultContent({ result }: { result: ImportTaskDetail }) {
  if (result.status !== 'succeeded' || !result.summary) {
    return (
      <Alert
        type="error"
        showIcon
        title="标签导入失败"
        description={result.error ?? '导入未完成，请核对文件格式后重试'}
      />
    )
  }
  const summary: ImportSummary = result.summary
  const tabItems = [
    ...(summary.issues.length > 0
      ? [
          {
            key: 'issues',
            label: `治理问题（${summary.issues.length}）`,
            children: (
              <Table<ImportSummary['issues'][number]>
                rowKey={(r) => `${r.tag_name}-${r.code}-${r.detail}`}
                size="small"
                columns={[
                  {
                    title: '标签名',
                    dataIndex: 'tag_name',
                    render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
                  },
                  {
                    title: '问题码',
                    dataIndex: 'code',
                    width: 140,
                    render: (v: string) => <span className="ui-mono">{v}</span>,
                  },
                  { title: '明细', dataIndex: 'detail' },
                ]}
                dataSource={summary.issues}
                pagination={summary.issues.length > 10 ? { pageSize: 10, showSizeChanger: false } : false}
              />
            ),
          },
        ]
      : []),
    ...(summary.parse_errors.length > 0
      ? [
          {
            key: 'parse_errors',
            label: `解析失败（${summary.parse_errors.length}）`,
            children: (
              <Table<ImportSummary['parse_errors'][number]>
                rowKey={(r) => `${r.row_number}-${r.code}-${r.detail}`}
                size="small"
                columns={[
                  { title: '行号', dataIndex: 'row_number', width: 76 },
                  {
                    title: '标签名',
                    dataIndex: 'tag_name',
                    render: (v: string | null) => v ?? '—',
                  },
                  {
                    title: '问题码',
                    dataIndex: 'code',
                    width: 150,
                    render: (v: string) => <span className="ui-mono">{v}</span>,
                  },
                  { title: '明细', dataIndex: 'detail' },
                ]}
                dataSource={summary.parse_errors}
                pagination={
                  summary.parse_errors.length > 10 ? { pageSize: 10, showSizeChanger: false } : false
                }
              />
            ),
          },
        ]
      : []),
  ]

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div className="ui-bento-3">
        <div className="ui-subpanel">
          <Statistic title="传入标签行数" value={summary.total} />
        </div>
        <div className="ui-subpanel">
          <Statistic
            title="新增入库"
            value={summary.inserted}
            styles={{ content: { color: 'var(--success-text)' } }}
          />
        </div>
        <div className="ui-subpanel">
          <Statistic
            title="跳过"
            value={summary.skipped}
            styles={{ content: { color: 'var(--ink-secondary)' } }}
          />
        </div>
      </div>

      {tabItems.length === 0 ? (
        <div
          className="ui-subpanel"
          style={{
            background: 'var(--success-bg)',
            borderColor: 'var(--success-border)',
            color: 'var(--success-text)',
            fontWeight: 500,
          }}
        >
          本次导入无治理问题与解析失败
        </div>
      ) : (
        <Tabs items={tabItems} />
      )}
    </div>
  )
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

  // —— 最近一次导入的进度和结果 ——
  const [uploading, setUploading] = useState(false)
  const [restoringImport, setRestoringImport] = useState(true)
  const [pendingImport, setPendingImport] = useState<ImportTask | null>(null)
  const [importResult, setImportResult] = useState<ImportTaskDetail | null>(null)
  const [importDetailsOpen, setImportDetailsOpen] = useState(false)
  const [importStatusError, setImportStatusError] = useState<string | null>(null)

  // —— 当前目录范围与搜索 ——
  const [searchQ, setSearchQ] = useState('')
  const [inputQ, setInputQ] = useState('')
  const [scopeId, setScopeId] = useState<string | undefined>()
  const [scopeLabel, setScopeLabel] = useState<string | undefined>()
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
        '将删除全部标签目录、标签定义、待审记录、正式挂载和影片独立热梗。磁盘上的生成与评测记录保留。标签库导出不含独立热梗。此操作不可撤销。',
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
    void listImportTasks().then(
      (tasks) => {
        if (stopped) return
        setPendingImport(tasks[0] ?? null)
        setRestoringImport(false)
      },
      (err: unknown) => {
        if (stopped) return
        setImportStatusError(err instanceof Error ? err.message : '最近一次导入查询失败')
        setRestoringImport(false)
      },
    )
    return () => {
      stopped = true
    }
  }, [])

  const pendingImportRunId = pendingImport?.run_id
  const watchingImport = pendingImport !== null && isImportActive(pendingImport)
  const importBusy = restoringImport || uploading || pendingImport !== null

  useEffect(() => {
    if (pendingImportRunId === undefined) return
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | undefined
    async function pollCurrentImport(runId: string) {
      try {
        const detail = await getImportTask(runId)
        if (stopped) return
        setImportStatusError(null)
        if (!isImportActive(detail)) {
          setPendingImport(null)
          setImportResult(detail)
          setImportDetailsOpen(watchingImport)
          if (detail.status === 'succeeded') {
            void loadCatalog()
          }
          return
        }
        setPendingImport(detail)
      } catch (err) {
        if (stopped) return
        setImportStatusError(err instanceof Error ? err.message : '导入状态查询失败')
        if (err instanceof ApiError && err.status === 404) {
          setPendingImport(null)
          return
        }
      }
      timer = setTimeout(() => void pollCurrentImport(runId), 1500)
    }
    timer = setTimeout(() => void pollCurrentImport(pendingImportRunId), watchingImport ? 1000 : 0)
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [pendingImportRunId, watchingImport, loadCatalog])

  async function handleImportUpload(file: File) {
    if (importBusy) return
    setUploading(true)
    try {
      const task = await importTags(file)
      setImportStatusError(null)
      setImportResult(null)
      setImportDetailsOpen(false)
      setPendingImport(task)
      if (isImportActive(task)) {
        message.info(`文件「${task.file_name}」已上传，正在导入…`)
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '标签文件上传失败')
    } finally {
      setUploading(false)
    }
  }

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
            <Upload
              accept=".xlsx,.xml"
              maxCount={1}
              showUploadList={false}
              disabled={importBusy}
              beforeUpload={(file) => {
                void handleImportUpload(file)
                return false
              }}
            >
              <Button
                type="primary"
                icon={<UploadIcon />}
                aria-label="导入标签"
                loading={uploading || watchingImport}
                disabled={importBusy}
              >
                导入标签
              </Button>
            </Upload>
            <Button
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

        {pendingImport !== null && (
          <div className="ui-subpanel ui-subpanel--accent" role="status">
            <Space size={8} wrap>
              {watchingImport && <span className="ui-live-dot" />}
              <Typography.Text strong>{pendingImport.file_name}</Typography.Text>
              <Typography.Text type="secondary">
                {watchingImport ? importProgressText(pendingImport) : '正在读取导入结果…'}
              </Typography.Text>
              {importStatusError && (
                <Typography.Text type="warning">查询状态失败，正在重试（{importStatusError}）</Typography.Text>
              )}
            </Space>
          </div>
        )}

        {importResult !== null && (
          <div className="ui-subpanel ui-subpanel--accent">
            <Space size={8} wrap>
              <Space size={8} wrap role="status">
                <Typography.Text strong>{importResult.file_name}</Typography.Text>
                {importResult.status === 'succeeded' && importResult.summary ? (
                  <>
                    <Tag color="success">导入完成</Tag>
                    <Typography.Text>新增入库 {importResult.summary.inserted} 条</Typography.Text>
                    <Typography.Text>跳过 {importResult.summary.skipped} 条</Typography.Text>
                    <Typography.Text>解析失败 {importResult.summary.parse_errors.length} 行</Typography.Text>
                  </>
                ) : (
                  <>
                    <Tag color="error">{importResult.status === 'interrupted' ? '导入中断' : '导入失败'}</Tag>
                    <Typography.Text>{importResult.error ?? '导入未完成'}</Typography.Text>
                  </>
                )}
              </Space>
              <Button type="link" size="small" onClick={() => setImportDetailsOpen(true)}>
                查看导入详情
              </Button>
            </Space>
          </div>
        )}

        {pendingImport === null && importStatusError !== null && (
          <Alert type="warning" showIcon title="导入状态查询失败" description={importStatusError} />
        )}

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

      <Modal
        title={importResult ? `导入结果：${importResult.file_name}` : '导入结果'}
        open={importDetailsOpen}
        width={680}
        footer={
          <Button type="primary" onClick={() => setImportDetailsOpen(false)}>
            知道了
          </Button>
        }
        onCancel={() => setImportDetailsOpen(false)}
        destroyOnHidden
      >
        {importResult !== null && <ImportResultContent result={importResult} />}
      </Modal>

      <ClearConfirmModal
        open={clearOp !== null}
        onClose={() => setClearOp(null)}
        config={clearOp}
      />
    </div>
  )
}
