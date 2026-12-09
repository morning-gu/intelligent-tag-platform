// 开放评测工作台（历史与报告优先 + 滑出抽屉新建评测）：
import {
  Alert,
  Button,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Popover,
  Progress,
  Radio,
  Select,
  Space,
  Table,
  Tag,
  Typography,
  message,
} from 'antd'
import type { TableProps } from 'antd'
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from '../../api/client'
import { fetchTagDirectoryOptions } from '../../api/directoryOptions'
import { listRuns } from '../../api/eval'
import type { DatasetInfo, MovieRef, MovieSelection, RunStatus } from '../../api/eval'
import { formatTime } from '../../api/time'
import OpenEvalReportView from '../../components/OpenEvalReport'
import OpenGenerationBatchFields, {
  openGenerationBatchOverride,
  resolveWebMemesProvider,
  useOpenGenerationBatchDefaults,
  type OpenGenerationBatchDraft,
} from '../../components/OpenGenerationBatchFields'
import { FolderIcon } from '../../components/ui/Icons'
import type { WebMemesProvider } from '../../shared/labels'
import {
  cancelOpenRun,
  deleteOpenRun,
  getOpenDatasetRoot,
  getOpenReport,
  listOpenDatasets,
  listOpenMovies,
  listOpenRuns,
  setOpenDatasetRoot,
  startOpenRun,
  type OpenEvalReport,
  type OpenRunSummary,
  type StartOpenRunRequest,
} from '../../api/evalOpen'

const POLL_INTERVAL_MS = 2000
const ROOT_LS_KEY = 'open-eval-dataset-root'

const TERMINAL_STATUSES = new Set([
  'succeeded',
  'cancelled',
  'aborted',
  'interrupted',
  'failed',
])

const STATUS_LABELS: Record<string, string> = {
  running: '进行中',
  succeeded: '已成功',
  cancelled: '已取消',
  aborted: '已中止',
  interrupted: '已中断',
  failed: '已失败',
}

const STATUS_COLORS: Record<string, string> = {
  running: 'blue',
  succeeded: 'green',
  cancelled: 'orange',
  aborted: 'red',
  interrupted: 'default',
  failed: 'volcano',
}

interface OpenEvalFormValues {
  dataset: string
  movieMode: MovieSelection['mode']
  ids?: string[]
  concurrency?: number
  policy?: StartOpenRunRequest['policy']
  generation_batch?: OpenGenerationBatchDraft
  web_memes_enabled?: boolean
  web_memes_provider?: WebMemesProvider
  library_xlsx_path: string
}

function metricText(v: number | null): string {
  return v === null ? '暂无' : String(v)
}

const NOWRAP_CELL = { className: 'ui-nowrap' }

const columns: NonNullable<TableProps<OpenRunSummary>['columns']> = [
  {
    title: '时间',
    dataIndex: 'started_at',
    onHeaderCell: () => NOWRAP_CELL,
    onCell: () => NOWRAP_CELL,
    render: (v: string | null) => (v === null ? '暂无' : formatTime(v)),
  },
  {
    title: '结束时间',
    dataIndex: 'finished_at',
    onHeaderCell: () => NOWRAP_CELL,
    onCell: () => NOWRAP_CELL,
    render: (v: string | null) => (v === null ? '暂无' : formatTime(v)),
  },
  {
    title: '数据集',
    dataIndex: 'dataset_id',
    render: (v: string | null) =>
      v === null ? '暂无' : <Typography.Text strong>{v}</Typography.Text>,
  },
  {
    title: '影片数',
    key: 'progress',
    render: (_, r) => (r.done === null || r.total === null ? '暂无' : `${r.done}/${r.total}`),
  },
  {
    title: '状态',
    dataIndex: 'status',
    render: (v: string) => (
      <Tag color={STATUS_COLORS[v] ?? 'default'}>{STATUS_LABELS[v] ?? v}</Tag>
    ),
  },
  { title: '评审通过率', dataIndex: 'pass_rate', render: metricText },
  { title: '新词通过率', dataIndex: 'new_pass', render: metricText },
  { title: '命中通过率', dataIndex: 'hit_pass', render: metricText },
  { title: '新词占比', dataIndex: 'new_ratio', render: metricText },
]

export default function OpenEval() {
  const [datasets, setDatasets] = useState<DatasetInfo[]>([])
  const [datasetsError, setDatasetsError] = useState<string | null>(null)
  const [runs, setRuns] = useState<OpenRunSummary[]>([])
  const [runsLoading, setRunsLoading] = useState(false)
  const [runsError, setRunsError] = useState<string | null>(null)

  const [createOpen, setCreateOpen] = useState(false)
  const [rootPopoverOpen, setRootPopoverOpen] = useState(false)

  const [activeRun, setActiveRun] = useState<RunStatus | null>(null)
  const [closedBusyRunId, setClosedBusyRunId] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [startError, setStartError] = useState<string | null>(null)
  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const pollSessionRef = useRef(0)

  const [movies, setMovies] = useState<MovieRef[]>([])
  const [moviesLoading, setMoviesLoading] = useState(false)

  const [report, setReport] = useState<{ runId: string; data: OpenEvalReport } | null>(null)
  const reportRunId = report?.runId
  const reportStatus = report?.data.status
  const reportIsLive = reportStatus === 'running'
  const reportRunIsActive = !!reportRunId && activeRun?.run_id === reportRunId
  useEffect(() => {
    if (!reportRunId || !reportIsLive) return
    let stopped = false
    let attempts = 0
    let timer: ReturnType<typeof setTimeout>
    async function refresh(runId: string) {
      try {
        const data = await getOpenReport(runId)
        if (stopped) return
        setReport((current) =>
          current?.runId === runId && current.data.status === 'running'
            ? { runId, data }
            : current,
        )
        if (data.status !== 'running') return
      } catch {
        if (stopped) return
      }
      if (reportRunIsActive || ++attempts < 15) {
        timer = setTimeout(() => void refresh(runId), 2000)
      }
    }
    timer = setTimeout(() => void refresh(reportRunId), reportRunIsActive ? 2000 : 0)
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [reportRunId, reportIsLive, reportRunIsActive])

  const [rootInput, setRootInput] = useState('')
  const [effectiveRoot, setEffectiveRoot] = useState<string | null>(null)
  const [applyingRoot, setApplyingRoot] = useState(false)

  const [createForm] = Form.useForm<OpenEvalFormValues>()
  const batchConfig = useOpenGenerationBatchDefaults()
  const [directoryOptions, setDirectoryOptions] = useState<{ value: string; label: string }[]>([])
  const [directoriesLoading, setDirectoriesLoading] = useState(false)
  const movieMode = Form.useWatch('movieMode', createForm)
  const datasetId = Form.useWatch('dataset', createForm)

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      clearInterval(pollTimerRef.current)
      pollTimerRef.current = null
    }
    pollSessionRef.current += 1
  }, [])

  const refreshRuns = useCallback(
    async (opts: { silent?: boolean } = {}): Promise<OpenRunSummary[]> => {
      if (!opts.silent) setRunsLoading(true)
      try {
        const openRows = await listOpenRuns()
        setRuns(openRows)
        setRunsError(null)
        try {
          const closedRows = await listRuns()
          setClosedBusyRunId(closedRows.find((r) => r.status === 'running')?.run_id ?? null)
        } catch {
          setClosedBusyRunId(null)
        }
        return openRows
      } catch (err) {
        setRunsError(err instanceof Error ? err.message : '历史列表加载失败')
        return []
      } finally {
        if (!opts.silent) setRunsLoading(false)
      }
    },
    [],
  )

  const beginPolling = useCallback(
    (runId: string) => {
      stopPolling()
      const session = ++pollSessionRef.current
      const tick = async () => {
        try {
          const rows = await refreshRuns({ silent: true })
          if (pollSessionRef.current !== session) return
          const current = rows.find((r) => r.run_id === runId)
          if (current === undefined || TERMINAL_STATUSES.has(current.status)) {
            stopPolling()
            setActiveRun(null)
          } else {
            setActiveRun({
              run_id: current.run_id,
              status: current.status,
              done: current.done,
              total: current.total,
              failed: current.failed,
              started_at: current.started_at,
              finished_at: current.finished_at,
              error: current.error,
            })
          }
        } catch (err) {
          if (pollSessionRef.current !== session) return
          stopPolling()
          setActiveRun(null)
          message.error(err instanceof Error ? err.message : '评测 run 状态查询失败')
          void refreshRuns()
        }
      }
      void tick()
      pollTimerRef.current = setInterval(() => void tick(), POLL_INTERVAL_MS)
    },
    [refreshRuns, stopPolling],
  )

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const info = await getOpenDatasetRoot()
        if (cancelled) return
        setEffectiveRoot(info.root)
        const stored = localStorage.getItem(ROOT_LS_KEY)
        setRootInput(stored !== null && info.is_default ? stored : info.root)
      } catch {
        if (!cancelled) setEffectiveRoot(null)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  const applyRoot = async () => {
    const value = rootInput.trim()
    if (!value || applyingRoot) return
    setApplyingRoot(true)
    try {
      const info = await setOpenDatasetRoot(value)
      message.success('数据集根已应用')
      setEffectiveRoot(info.root)
      localStorage.setItem(ROOT_LS_KEY, value)
      setRootPopoverOpen(false)
      try {
        const rows = await listOpenDatasets()
        setDatasets(rows)
        setDatasetsError(null)
      } catch (err) {
        setDatasetsError(err instanceof Error ? err.message : '数据集列表加载失败')
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '数据集根应用失败')
    } finally {
      setApplyingRoot(false)
    }
  }

  useEffect(() => {
    let cancelled = false
    async function loadDatasets() {
      try {
        const rows = await listOpenDatasets()
        if (!cancelled) {
          setDatasets(rows)
          setDatasetsError(null)
        }
      } catch (err) {
        if (!cancelled) {
          setDatasetsError(err instanceof Error ? err.message : '数据集列表加载失败')
        }
      }
    }
    async function loadRunsAndAdopt() {
      const rows = await refreshRuns()
      if (cancelled) return
      const running = rows.find((r) => r.status === 'running')
      if (running !== undefined) {
        setActiveRun({
          run_id: running.run_id,
          status: running.status,
          done: running.done,
          total: running.total,
          failed: running.failed,
          started_at: running.started_at,
          finished_at: running.finished_at,
          error: running.error,
        })
        beginPolling(running.run_id)
      }
    }
    void loadDatasets()
    void loadRunsAndAdopt()
    return () => {
      cancelled = true
      stopPolling()
    }
  }, [beginPolling, refreshRuns, stopPolling])

  useEffect(() => {
    if (movieMode !== 'custom' || datasetId === undefined) return
    let cancelled = false
    queueMicrotask(() => {
      if (cancelled) return
      void (async () => {
        setMoviesLoading(true)
        try {
          const rows = await listOpenMovies(datasetId)
          if (!cancelled) setMovies(rows)
        } catch (err) {
          if (!cancelled) message.error(err instanceof Error ? err.message : '影片清单加载失败')
        } finally {
          if (!cancelled) setMoviesLoading(false)
        }
      })()
    })
    return () => {
      cancelled = true
    }
  }, [datasetId, movieMode])

  async function loadDirectories() {
    if (directoryOptions.length || directoriesLoading) return
    setDirectoriesLoading(true)
    try {
      setDirectoryOptions(await fetchTagDirectoryOptions())
    } catch (err) {
      message.error(err instanceof Error ? err.message : '标签目录加载失败')
    } finally {
      setDirectoriesLoading(false)
    }
  }

  async function handleStart(values: OpenEvalFormValues) {
    if (activeRun !== null || closedBusyRunId !== null) return
    const selection: MovieSelection =
      values.movieMode === 'custom'
        ? { mode: 'custom', ids: values.ids ?? [] }
        : { mode: values.movieMode }
    const req: StartOpenRunRequest = {
      dataset: values.dataset,
      movies: selection,
      library_xlsx_path: values.library_xlsx_path.trim(),
    }
    const root = rootInput.trim()
    if (root) req.dataset_root = root
    if (values.concurrency !== undefined && values.concurrency !== null) {
      req.concurrency = values.concurrency
    }
    const { max_tags, dir_ids } = values.policy ?? {}
    const policy: NonNullable<StartOpenRunRequest['policy']> = {}
    if (max_tags != null) policy.max_tags = max_tags
    if (dir_ids?.length) policy.dir_ids = dir_ids
    if (Object.keys(policy).length) req.policy = policy
    const batch = openGenerationBatchOverride(values.generation_batch, batchConfig.defaults)
    if (batch) req.generation_batch = batch
    if (values.web_memes_enabled != null) req.web_memes_enabled = values.web_memes_enabled
    if (values.web_memes_enabled) {
      const webMemesProvider = resolveWebMemesProvider(
        values.web_memes_provider,
        batchConfig.defaults,
      )
      if (webMemesProvider) req.web_memes_provider = webMemesProvider
    }
    setSubmitting(true)
    setStartError(null)
    try {
      const { run_id } = await startOpenRun(req)
      message.success(`已受理开放评测 run ${run_id}`)
      setCreateOpen(false)
      setActiveRun({
        run_id,
        status: 'running',
        done: null,
        total: null,
        failed: null,
        started_at: null,
        finished_at: null,
        error: null,
      })
      beginPolling(run_id)
    } catch (err) {
      if (err instanceof ApiError && err.status === 422) {
        setStartError(err.message)
      } else {
        message.error(err instanceof Error ? err.message : '起跑失败')
      }
    } finally {
      setSubmitting(false)
    }
  }

  async function handleCancel() {
    if (activeRun === null) return
    try {
      const res = await cancelOpenRun(activeRun.run_id)
      if (res.ok) {
        message.success('已请求取消（在途影片完成后按部分口径收尾）')
      } else {
        message.info('该 run 已结束，无需取消')
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '取消请求失败')
    }
  }

  async function handleDelete(runId: string) {
    try {
      await deleteOpenRun(runId)
      message.success(`已删除 run ${runId}`)
      setReport((prev) => (prev?.runId === runId ? null : prev))
      void refreshRuns()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '删除失败')
    }
  }

  async function openReport(runId: string) {
    try {
      const data = await getOpenReport(runId)
      setReport({ runId, data })
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        message.warning('报告生成中，稍后重试')
      } else {
        message.error(err instanceof Error ? err.message : '报告加载失败')
      }
    }
  }

  const datasetOptions = datasets.map((d) => ({ value: d.id, label: d.id }))

  const busyHint =
    activeRun !== null
      ? `已有进行中的开放评测 run（${activeRun.run_id}），结束后才能再次起跑`
      : closedBusyRunId !== null
        ? `闭环评测 run（${closedBusyRunId}）进行中，与开放评测互斥，结束后才能再次起跑`
        : null

  const actionColumns: TableProps<OpenRunSummary>['columns'] = [
    {
      title: '操作',
      key: 'actions',
      width: 76,
      render: (_, r) => {
        const deletable = TERMINAL_STATUSES.has(r.status)
        return (
          <span onClick={(e) => e.stopPropagation()}>
            <Popconfirm
              title="删除该 run 及其产物？"
              description="磁盘目录与历史记录一并移除，不可恢复"
              okText="确定"
              cancelText="取消"
              disabled={!deletable}
              onConfirm={() => void handleDelete(r.run_id)}
            >
              <Button danger size="small" type="text" disabled={!deletable}>
                删除
              </Button>
            </Popconfirm>
          </span>
        )
      },
    },
  ]

  const rootEditor = (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10, width: 380 }}>
      <Typography.Text strong style={{ fontSize: 13 }}>
        切换评测数据集根目录
      </Typography.Text>
      <Input
        aria-label="数据集根路径"
        value={rootInput}
        onChange={(e) => setRootInput(e.target.value)}
        placeholder="服务器上的数据集根目录，如 /cache/MovieTags"
      />
      <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
        <Button
          type="primary"
          size="small"
          onClick={() => void applyRoot()}
          loading={applyingRoot}
          disabled={rootInput.trim() === ''}
        >
          应用
        </Button>
      </div>
    </div>
  )

  return (
    <div className="ui-page">
      {activeRun !== null && (
        <section className="ui-live-surface">
          <div className="ui-surface-header" style={{ marginBottom: 10 }}>
            <Space size={8}>
              <span className="ui-live-dot" />
              <h2 className="ui-surface-title">{`进行中：${activeRun.run_id}`}</h2>
            </Space>
            <Space size={8}>
              <Button size="small" onClick={() => void openReport(activeRun.run_id)}>
                实时报告
              </Button>
              <Button danger size="small" onClick={() => void handleCancel()}>
                取消
              </Button>
            </Space>
          </div>
          <Progress
            status="active"
            percent={
              activeRun.total !== null && activeRun.total > 0
                ? Math.round(((activeRun.done ?? 0) / activeRun.total) * 100)
                : 0
            }
          />
          <Typography.Text className="ui-num" style={{ fontSize: 13, color: 'var(--ink-secondary)' }}>
            {`已完成 ${activeRun.done ?? '—'} / ${activeRun.total ?? '—'}，失败 ${activeRun.failed ?? '—'}`}
          </Typography.Text>
        </section>
      )}

      <section className="ui-surface">
        <div className="ui-surface-header">
          <Space size={8} align="center">
            <h2 className="ui-surface-title">评测历史</h2>
            <span className="ui-count-pill">{`${runs.length} 次记录`}</span>
          </Space>
          <Space wrap size={10}>
            <div className="ui-path-pill">
              <FolderIcon />
              <span className="ui-mono" style={{ fontSize: 12 }}>
                {`当前生效：${effectiveRoot ?? '未知'}`}
              </span>
              <Popover
                content={rootEditor}
                trigger="click"
                placement="bottomRight"
                open={rootPopoverOpen}
                onOpenChange={setRootPopoverOpen}
              >
                <Button type="link" size="small" style={{ padding: '0 2px', height: 'auto' }}>
                  切换目录
                </Button>
              </Popover>
            </div>
            <Button type="primary" onClick={() => setCreateOpen(true)}>
              新建评测
            </Button>
          </Space>
        </div>
        {runsError !== null && (
          <Alert
            type="error"
            showIcon
            title="历史列表加载失败"
            description={runsError}
            style={{ marginBottom: 14 }}
          />
        )}
        <Table<OpenRunSummary>
          rowKey="run_id"
          size="small"
          columns={[...columns, ...actionColumns]}
          dataSource={runs}
          loading={runsLoading}
          scroll={runs.length > 0 ? { x: 'max-content' } : undefined}
          rowClassName={(r) => (r.run_id === report?.runId ? 'ui-row-active' : '')}
          pagination={{ pageSize: 8, showTotal: (t) => `共 ${t} 条` }}
          onRow={(row) => ({
            onClick: () => void openReport(row.run_id),
            style: { cursor: 'pointer' },
          })}
        />
      </section>

      {report !== null && (
        <section className="ui-surface">
          <div className="ui-surface-header">
            <h2 className="ui-surface-title">
              {`评测报告：${report.runId}${reportIsLive ? '（评审进行中…）' : ''}`}
            </h2>
            <Button size="small" type="text" onClick={() => setReport(null)}>
              收起报告
            </Button>
          </div>
          <OpenEvalReportView report={report.data} runId={report.runId} />
        </section>
      )}

      <Modal
        title="新建开放评测"
        open={createOpen}
        width={600}
        footer={null}
        onCancel={() => setCreateOpen(false)}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          {datasetsError !== null && (
            <Alert
              type="error"
              showIcon
              title="数据集列表加载失败"
              description={datasetsError}
            />
          )}
          {startError !== null && (
            <Alert
              type="error"
              showIcon
              title="起跑输入校验失败"
              description={startError}
            />
          )}
          <div className="ui-subpanel" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <Typography.Text strong style={{ fontSize: 12.5 }}>
              数据集根目录
            </Typography.Text>
            <div style={{ display: 'flex', gap: 8 }}>
              <Input
                aria-label="数据集根路径"
                value={rootInput}
                onChange={(e) => setRootInput(e.target.value)}
                placeholder="服务器上的数据集根目录，如 /cache/MovieTags"
              />
              <Button
                onClick={() => void applyRoot()}
                loading={applyingRoot}
                disabled={rootInput.trim() === ''}
              >
                应用
              </Button>
            </div>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {`当前生效：${effectiveRoot ?? '未知'}`}
            </Typography.Text>
          </div>

          <Form
            form={createForm}
            layout="vertical"
            onFinish={(values) => void handleStart(values)}
          >
            <Form.Item
              name="dataset"
              label="数据集"
              rules={[{ required: true, message: '请选择评测数据集' }]}
            >
              <Select
                aria-label="数据集"
                options={datasetOptions}
                placeholder="选择评测数据集"
                onChange={() => createForm.setFieldValue('ids', undefined)}
              />
            </Form.Item>
            <Form.Item
              name="library_xlsx_path"
              label="标签库 xlsx 路径"
              rules={[{ required: true, whitespace: true, message: '请填写标签库 xlsx 文件路径' }]}
            >
              <Input
                aria-label="标签库 xlsx 路径"
                placeholder="服务器上的标签库 xlsx 文件路径，如 /cache/library.xlsx"
              />
            </Form.Item>
            <Form.Item name="movieMode" label="影片集" initialValue="preset30">
              <Radio.Group
                options={[
                  { value: 'preset30', label: '试点 30' },
                  { value: 'all', label: '全部' },
                  { value: 'custom', label: '自定义' },
                ]}
              />
            </Form.Item>
            {movieMode === 'custom' && (
              <Form.Item
                name="ids"
                label="影片清单"
                preserve={false}
                rules={[{ required: true, message: '自定义影片集需至少选择一部影片' }]}
              >
                <Select
                  aria-label="影片清单"
                  mode="multiple"
                  showSearch
                  filterOption={(input, option) => {
                    const q = input.trim().toLowerCase()
                    if (q === '') return true
                    const value = String(option?.value ?? '').toLowerCase()
                    const label = String(option?.label ?? '').toLowerCase()
                    return value.includes(q) || label.includes(q)
                  }}
                  loading={moviesLoading}
                  options={movies.map((m) => ({ value: m.tt, label: m.title }))}
                  placeholder="搜索并选择影片（按标题或 tt 编号）"
                />
              </Form.Item>
            )}
            <Form.Item name={['policy', 'dir_ids']} label="标签目录">
              <Select
                aria-label="标签目录"
                mode="multiple"
                allowClear
                loading={directoriesLoading}
                showSearch={{ optionFilterProp: 'label' }}
                options={directoryOptions}
                onOpenChange={(open) => {
                  if (open) void loadDirectories()
                }}
                placeholder="默认全库，选择目录时包含其子目录"
              />
            </Form.Item>
            <div className="ui-form-grid">
              <Form.Item name={['policy', 'max_tags']} label="最大标签数">
                <InputNumber
                  aria-label="最大标签数"
                  min={1}
                  precision={0}
                  placeholder="默认 30"
                  style={{ width: '100%' }}
                />
              </Form.Item>
              <Form.Item name="concurrency" label="并发度" initialValue={4}>
                <InputNumber aria-label="并发度" min={1} style={{ width: '100%' }} />
              </Form.Item>
            </div>
            <OpenGenerationBatchFields {...batchConfig} />
            <Space wrap>
              <Button
                type="primary"
                htmlType="submit"
                loading={submitting}
                disabled={activeRun !== null || closedBusyRunId !== null}
              >
                起跑
              </Button>
              {busyHint !== null && (
                <Typography.Text type="secondary">{busyHint}</Typography.Text>
              )}
            </Space>
          </Form>
        </div>
      </Modal>
    </div>
  )
}
