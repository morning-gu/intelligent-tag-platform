import {
  Alert,
  Button,
  Card,
  Collapse,
  Space,
  Statistic,
  Table,
  Typography,
  Upload,
  message,
} from 'antd'
import { useEffect, useState, type ReactElement } from 'react'
import { getImportTask, importTags, listImportTasks, type ImportSummary,
  type ImportTask, type ImportTaskDetail } from '../../api/imports'

const STATUS_LABELS = {
  queued: '排队中', running: '导入中', succeeded: '导入成功', failed: '导入失败', interrupted: '已中断',
}

function isActive(task: ImportTask) {
  return task.status === 'queued' || task.status === 'running'
}

function importProgress(task: ImportTask) {
  if (task.step === 'parsing') return '正在解析文件'
  if (task.step === 'importing') return `已解析 ${task.parsed_rows ?? 0} 行，正在计算向量并入库`
  return STATUS_LABELS[task.status]
}

/** 结果摘要视图：total/inserted/skipped 统计 + 治理问题/解析失败折叠明细表。
 * 口径注记（v2）：total 仅计标签定义行（目录行落 tag_catalog 不进计数），
 * inserted 为其中新入库数，skipped = total - inserted。
 * 空明细的折叠面板不渲染。 */
function SummaryView({ summary }: { summary: ImportSummary }) {
  // 折叠面板按需构建（空明细不渲染面板，children 惰性渲染进表格）
  const panels: { key: string; label: string; children: ReactElement }[] = []
  if (summary.issues.length > 0) {
    panels.push({
      key: 'issues',
      label: `治理问题（${summary.issues.length}）`,
      children: (
        <Table<ImportSummary['issues'][number]>
          rowKey={(r) => `${r.tag_name}-${r.code}-${r.detail}`}
          size="small"
          columns={[
            { title: '标签名', dataIndex: 'tag_name' },
            { title: '问题码', dataIndex: 'code' },
            { title: '明细', dataIndex: 'detail' },
          ]}
          dataSource={summary.issues}
          pagination={false}
        />
      ),
    })
  }
  if (summary.parse_errors.length > 0) {
    panels.push({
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
            { title: '问题码', dataIndex: 'code' },
            { title: '明细', dataIndex: 'detail' },
          ]}
          dataSource={summary.parse_errors}
          pagination={false}
        />
      ),
    })
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card size="small">
        <Space size="large">
          <Statistic title="传入标签行数" value={summary.total} />
          <Statistic title="新增入库" value={summary.inserted} />
          <Statistic title="跳过" value={summary.skipped} />
        </Space>
      </Card>
      {panels.length === 0 ? (
        <Typography.Text type="success">本批无治理问题与解析失败</Typography.Text>
      ) : (
        // 有明细的面板默认展开（导入后即可见问题），仍可手工折叠
        <Collapse defaultActiveKey={panels.map((p) => p.key)} items={panels} />
      )}
    </div>
  )
}

function TaskDetail({ task, details, error }: {
  task: ImportTask
  details: ImportTaskDetail | null
  error?: string
}) {
  if (isActive(task)) return <Typography.Text>{importProgress(task)}</Typography.Text>
  if (details?.summary) return <SummaryView summary={details.summary} />
  const problem = details?.error ?? error
  if (problem) return <Alert type="error" showIcon message={problem} />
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
        if (!stopped) setDetailError({
          runId: finishedId,
          message: err instanceof Error ? err.message : '导入详情加载失败',
        })
      },
    )
    return () => { stopped = true }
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
      <Card title="上传标签文件">
        <Upload
          accept=".xlsx,.xml"
          maxCount={1}
          showUploadList={false}
          disabled={uploading}
          beforeUpload={(file) => {
            void handleUpload(file)
            return false // 阻断 antd 自带上传，改由 handleUpload 走 apiFetch
          }}
        >
          <Button type="primary" aria-label="选择 Excel/XML 文件上传"
            loading={uploading} disabled={uploading}>
            选择 Excel/XML 文件上传
          </Button>
        </Upload>
      </Card>
      <Card title="导入记录">
        {loadError && <Alert type="error" showIcon message={loadError} />}
        <Table<ImportTask>
          rowKey="run_id"
          size="small"
          dataSource={tasks}
          columns={[
            { title: '文件', dataIndex: 'file_name' },
            { title: '进度', render: (_, task) => importProgress(task) },
            { title: '提交时间', dataIndex: 'created_at',
              render: (date: string) => new Date(date).toLocaleString() },
            { title: '操作', render: (_, task) => (
              <Button type="link" onClick={() => setSelectedId(task.run_id)}>查看详情</Button>
            ) },
          ]}
        />
      </Card>
      {selected && (
        <Card title={`导入详情：${selected.file_name}`}>
          <TaskDetail
            task={selected}
            details={details?.run_id === selected.run_id ? details : null}
            error={detailError?.runId === selected.run_id ? detailError.message : undefined}
          />
        </Card>
      )}
    </div>
  )
}
