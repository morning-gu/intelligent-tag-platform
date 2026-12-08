// 导入批次页（主从分栏工作台）：
// - 顶部轻上传条：选择 .xlsx / .xml 提交后台导入；
// - 左栏：历史导入批次卡片列表（文件名、状态、实时进度与提交时间）；
// - 右栏：选中批次的专属摘要工作区（三栏 KPI 计数卡 + 治理问题/解析失败双标签页）。
import {
  Alert,
  Button,
  Empty,
  Space,
  Statistic,
  Table,
  Tabs,
  Tag,
  Typography,
  Upload,
  message,
} from 'antd'
import { useEffect, useState } from 'react'
import {
  getImportTask,
  importTags,
  listImportTasks,
  type ImportSummary,
  type ImportTask,
  type ImportTaskDetail,
} from '../../api/imports'

const STATUS_LABELS = {
  queued: '排队中',
  running: '导入中',
  succeeded: '导入成功',
  failed: '导入失败',
  interrupted: '已中断',
}

const STATUS_COLORS: Record<ImportTask['status'], string> = {
  queued: 'default',
  running: 'blue',
  succeeded: 'green',
  failed: 'red',
  interrupted: 'orange',
}

function isActive(task: ImportTask) {
  return task.status === 'queued' || task.status === 'running'
}

function importProgress(task: ImportTask) {
  if (task.step === 'parsing') return '正在解析文件'
  if (task.step === 'importing') return `已解析 ${task.parsed_rows ?? 0} 行，正在计算向量并入库`
  return STATUS_LABELS[task.status]
}

function SummaryView({ summary }: { summary: ImportSummary }) {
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
                    width: 150,
                    render: (v: string) => <span className="ui-mono">{v}</span>,
                  },
                  { title: '明细', dataIndex: 'detail' },
                ]}
                dataSource={summary.issues}
                pagination={false}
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
                  { title: '行号', dataIndex: 'row_number', width: 80 },
                  {
                    title: '标签名',
                    dataIndex: 'tag_name',
                    render: (v: string | null) => v ?? '—',
                  },
                  {
                    title: '问题码',
                    dataIndex: 'code',
                    width: 160,
                    render: (v: string) => <span className="ui-mono">{v}</span>,
                  },
                  { title: '明细', dataIndex: 'detail' },
                ]}
                dataSource={summary.parse_errors}
                pagination={false}
              />
            ),
          },
        ]
      : []),
  ]

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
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
          本批无治理问题与解析失败
        </div>
      ) : (
        <Tabs items={tabItems} />
      )}
    </div>
  )
}

function TaskDetail({
  task,
  details,
  error,
}: {
  task: ImportTask
  details: ImportTaskDetail | null
  error?: string
}) {
  if (isActive(task)) {
    return (
      <div className="ui-subpanel ui-subpanel--accent">
        <Space size={8}>
          <span className="ui-live-dot" />
          <Typography.Text>{importProgress(task)}</Typography.Text>
        </Space>
      </div>
    )
  }
  if (details?.summary) return <SummaryView summary={details.summary} />
  const problem = details?.error ?? error
  if (problem) return <Alert type="error" showIcon title={problem} />
  return <Typography.Text type="secondary">正在加载导入详情</Typography.Text>
}

export default function TagImports() {
  const [uploading, setUploading] = useState(false)
  const [tasks, setTasks] = useState<ImportTask[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [details, setDetails] = useState<ImportTaskDetail | null>(null)
  const [detailError, setDetailError] = useState<{ runId: string; message: string } | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [reload, setReload] = useState(0)
  const selected = tasks.find((task) => task.run_id === selectedId) ?? tasks[0]
  const finishedId = selected && !isActive(selected) ? selected.run_id : null

  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | undefined
    async function refresh() {
      let retry = false
      try {
        const next = await listImportTasks()
        if (stopped) return
        setTasks(next)
        setLoadError(null)
        retry = next.some(isActive)
      } catch (err) {
        if (stopped) return
        setLoadError(err instanceof Error ? err.message : '导入记录加载失败')
        retry = true
      }
      if (retry) timer = setTimeout(() => void refresh(), 2000)
    }
    void refresh()
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [reload])

  useEffect(() => {
    if (finishedId === null) return
    let stopped = false
    getImportTask(finishedId).then(
      (task) => {
        if (!stopped) {
          setDetails(task)
          setDetailError(null)
        }
      },
      (err) => {
        if (!stopped) {
          setDetailError({
            runId: finishedId,
            message: err instanceof Error ? err.message : '导入详情加载失败',
          })
        }
      },
    )
    return () => {
      stopped = true
    }
  }, [finishedId])

  async function handleUpload(file: File) {
    if (uploading) return
    setUploading(true)
    try {
      const task = await importTags(file)
      setTasks((previous) => [task, ...previous.filter((item) => item.run_id !== task.run_id)])
      setSelectedId(task.run_id)
      setReload((value) => value + 1)
      message.success('文件已上传，正在后台导入')
    } catch (err) {
      message.error(err instanceof Error ? err.message : '上传失败')
    } finally {
      setUploading(false)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <section className="ui-surface ui-surface--compact">
        <div className="ui-toolbar">
          <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
            <h2 className="ui-surface-title">上传标签文件</h2>
            <span className="ui-surface-meta">
              支持 .xlsx 与 .xml 格式，提交后后台解析、计算向量并自动同步标签库
            </span>
          </div>
          <Upload
            accept=".xlsx,.xml"
            maxCount={1}
            showUploadList={false}
            disabled={uploading}
            beforeUpload={(file) => {
              void handleUpload(file)
              return false
            }}
          >
            <Button
              type="primary"
              aria-label="选择 Excel/XML 文件上传"
              loading={uploading}
              disabled={uploading}
            >
              选择 Excel/XML 文件上传
            </Button>
          </Upload>
        </div>
      </section>

      {loadError && <Alert type="error" showIcon title={loadError} />}

      {tasks.length === 0 ? (
        <div className="ui-surface" style={{ padding: '44px 20px' }}>
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无导入记录，上传文件后在此追踪进度与治理摘要" />
        </div>
      ) : (
        <div className="ui-split ui-split--wide-rail">
          <aside className="ui-rail" aria-label="导入记录">
            <div className="ui-rail-header">
              <h2 className="ui-rail-title">导入记录</h2>
              <span className="ui-count-pill">{`${tasks.length} 批`}</span>
            </div>
            <div className="ui-rail-body">
              {tasks.map((task) => {
                const active = task.run_id === selected?.run_id
                return (
                  <button
                    key={task.run_id}
                    type="button"
                    className={`ui-rail-item${active ? ' ui-rail-item--active' : ''}`}
                    onClick={() => setSelectedId(task.run_id)}
                  >
                    <div className="ui-rail-item-top">
                      <span className="ui-rail-item-title">{task.file_name}</span>
                      <Tag color={STATUS_COLORS[task.status]} style={{ marginInlineEnd: 0 }}>
                        {STATUS_LABELS[task.status]}
                      </Tag>
                    </div>
                    <div className="ui-rail-item-meta">
                      <span className="ui-num">{new Date(task.created_at).toLocaleString()}</span>
                    </div>
                    {isActive(task) && (
                      <div style={{ fontSize: 12, color: 'var(--accent)' }}>
                        {importProgress(task)}
                      </div>
                    )}
                  </button>
                )
              })}
            </div>
          </aside>

          <section className="ui-surface">
            {selected && (
              <>
                <div className="ui-surface-header">
                  <div>
                    <h2 className="ui-surface-title">{`导入详情：${selected.file_name}`}</h2>
                    <span className="ui-surface-meta ui-mono">{selected.run_id}</span>
                  </div>
                  <Tag color={STATUS_COLORS[selected.status]}>
                    {STATUS_LABELS[selected.status]}
                  </Tag>
                </div>
                <TaskDetail
                  task={selected}
                  details={details?.run_id === selected.run_id ? details : null}
                  error={detailError?.runId === selected.run_id ? detailError.message : undefined}
                />
              </>
            )}
          </section>
        </div>
      )}
    </div>
  )
}
