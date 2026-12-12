// 联网搜索评测工作台（历史与报告优先 + 滑出抽屉新建评测）：
import {
  Alert,
  Button,
  Form,
  Input,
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
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ApiError } from '../../api/client'
import { listRuns } from '../../api/eval'
import type { DatasetInfo, MovieRef, MovieSelection, RunStatus } from '../../api/eval'
import { listOpenRuns } from '../../api/evalOpen'
import { formatTime } from '../../api/time'
import { DownloadIcon, FolderIcon } from '../../components/ui/Icons'
import {
  cancelWebSearchRun,
  deleteWebSearchRun,
  getWebSearchDatasetRoot,
  getWebSearchReport,
  listWebSearchDatasets,
  listWebSearchMovies,
  listWebSearchRuns,
  setWebSearchDatasetRoot,
  startWebSearchRun,
  websearchFileUrl,
  type StartWebSearchRunRequest,
  type WebSearchEvalReport,
  type WebSearchEvidenceRow,
  type WebSearchGtDimension,
  type WebSearchGtMovieRow,
  type WebSearchRunSummary,
} from '../../api/evalWebsearch'

const POLL_INTERVAL_MS = 2000
const ROOT_LS_KEY = 'websearch-eval-dataset-root'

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

interface WebSearchEvalFormValues {
  dataset: string
  movieMode: MovieSelection['mode']
  ids?: string[]
  search_provider?: 'bocha' | 'baidu'
  library_xlsx_path: string
}

function metricText(v: number | null): string {
  if (v === null) return '暂无'
  return Number.isInteger(v) ? String(v) : String(Number(v.toFixed(4)))
}

const NOWRAP_CELL = { className: 'ui-nowrap' }

const columns: NonNullable<TableProps<WebSearchRunSummary>['columns']> = [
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
  { title: '奖项数', dataIndex: 'awards', render: metricText },
  { title: '来源数', dataIndex: 'sources', render: metricText },
  { title: '新词占比', dataIndex: 'new_ratio', render: metricText },
  { title: '有资料占比', dataIndex: 'confidence_with_hits', render: metricText },
  { title: '片均产出', dataIndex: 'avg_per_movie', render: metricText },
  { title: 'GT F1', dataIndex: 'gt_f1', render: metricText },
]

export default function WebSearchEval() {
  const [datasets, setDatasets] = useState<DatasetInfo[]>([])
  const [datasetsError, setDatasetsError] = useState<string | null>(null)
  const [runs, setRuns] = useState<WebSearchRunSummary[]>([])
  const [runsLoading, setRunsLoading] = useState(false)
  const [runsError, setRunsError] = useState<string | null>(null)

  const [createOpen, setCreateOpen] = useState(false)
  const [rootPopoverOpen, setRootPopoverOpen] = useState(false)

  const [activeRun, setActiveRun] = useState<RunStatus | null>(null)
  const [closedBusyRunId, setClosedBusyRunId] = useState<string | null>(null)
  const [openBusyRunId, setOpenBusyRunId] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [startError, setStartError] = useState<string | null>(null)
  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const pollSessionRef = useRef(0)

  const [movies, setMovies] = useState<MovieRef[]>([])
  const [moviesLoading, setMoviesLoading] = useState(false)

  const reportRequest = useRef(0)
  const [report, setReport] = useState<{ runId: string; data: WebSearchEvalReport } | null>(null)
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
        const data = await getWebSearchReport(runId)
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

  const [createForm] = Form.useForm<WebSearchEvalFormValues>()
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
    async (opts: { silent?: boolean } = {}): Promise<WebSearchRunSummary[]> => {
      if (!opts.silent) setRunsLoading(true)
      try {
        const rows = await listWebSearchRuns()
        setRuns(rows)
        setRunsError(null)
        try {
          const closedRows = await listRuns()
          setClosedBusyRunId(closedRows.find((r) => r.status === 'running')?.run_id ?? null)
        } catch {
          setClosedBusyRunId(null)
        }
        try {
          const openRows = await listOpenRuns()
          setOpenBusyRunId(openRows.find((r) => r.status === 'running')?.run_id ?? null)
        } catch {
          setOpenBusyRunId(null)
        }
        return rows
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
        const info = await getWebSearchDatasetRoot()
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
      const info = await setWebSearchDatasetRoot(value)
      message.success('数据集根已应用')
      setEffectiveRoot(info.root)
      localStorage.setItem(ROOT_LS_KEY, value)
      setRootPopoverOpen(false)
      try {
        const rows = await listWebSearchDatasets()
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
        const rows = await listWebSearchDatasets()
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
          const rows = await listWebSearchMovies(datasetId)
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

  async function handleStart(values: WebSearchEvalFormValues) {
    if (activeRun !== null || closedBusyRunId !== null || openBusyRunId !== null) return
    const selection: MovieSelection =
      values.movieMode === 'custom'
        ? { mode: 'custom', ids: values.ids ?? [] }
        : { mode: values.movieMode }
    const req: StartWebSearchRunRequest = {
      dataset: values.dataset,
      movies: selection,
      library_xlsx_path: values.library_xlsx_path.trim(),
    }
    const root = rootInput.trim()
    if (root) req.dataset_root = root
    if (values.search_provider) {
      req.policy = { search_provider: values.search_provider }
    }
    setSubmitting(true)
    setStartError(null)
    try {
      const { run_id } = await startWebSearchRun(req)
      message.success(`已受理联网搜索评测 run ${run_id}`)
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
      const res = await cancelWebSearchRun(activeRun.run_id)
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
      await deleteWebSearchRun(runId)
      message.success(`已删除 run ${runId}`)
      setReport((prev) => (prev?.runId === runId ? null : prev))
      void refreshRuns()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '删除失败')
    }
  }

  async function openReport(runId: string) {
    const request = ++reportRequest.current
    try {
      const data = await getWebSearchReport(runId)
      if (request !== reportRequest.current) return
      setReport({ runId, data })
    } catch (err) {
      if (request !== reportRequest.current) return
      if (err instanceof ApiError && err.status === 404) {
        message.warning('报告生成中，稍后重试')
      } else {
        message.error(err instanceof Error ? err.message : '报告加载失败')
      }
    }
  }

  function toggleReport(runId: string) {
    if (report?.runId === runId) {
      reportRequest.current += 1
      setReport(null)
    } else {
      void openReport(runId)
    }
  }

  const datasetOptions = datasets.map((d) => ({ value: d.id, label: d.id }))

  const busyHint =
    activeRun !== null
      ? `已有进行中的联网搜索评测 run（${activeRun.run_id}），结束后才能再次起跑`
      : closedBusyRunId !== null
        ? `闭环评测 run（${closedBusyRunId}）进行中，与联网搜索评测互斥，结束后才能再次起跑`
        : openBusyRunId !== null
          ? `开放评测 run（${openBusyRunId}）进行中，与联网搜索评测互斥，结束后才能再次起跑`
          : null

  const actionColumns: TableProps<WebSearchRunSummary>['columns'] = [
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
              <Button size="small" onClick={() => toggleReport(activeRun.run_id)}>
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
        <Table<WebSearchRunSummary>
          rowKey="run_id"
          size="small"
          columns={[...columns, ...actionColumns]}
          dataSource={runs}
          loading={runsLoading}
          scroll={runs.length > 0 ? { x: 'max-content' } : undefined}
          rowClassName={(r) => (r.run_id === report?.runId ? 'ui-row-active' : '')}
          pagination={{ pageSize: 8, showTotal: (t) => `共 ${t} 条` }}
          onRow={(row) => ({
            onClick: () => toggleReport(row.run_id),
            style: { cursor: 'pointer' },
          })}
        />
      </section>

      {report !== null && (
        <section className="ui-surface">
          <div className="ui-surface-header">
            <h2 className="ui-surface-title">
              {`评测报告：${report.runId}${reportIsLive ? '（检索进行中…）' : ''}`}
            </h2>
            <Space wrap size={8}>
              <a
                className="ui-download-pill"
                href={websearchFileUrl(report.runId, 'report.md')}
              >
                <DownloadIcon />
                <span>下载 report.md</span>
              </a>
              <a
                className="ui-download-pill"
                href={websearchFileUrl(report.runId, 'metrics.csv')}
              >
                <DownloadIcon />
                <span>下载 metrics.csv</span>
              </a>
            </Space>
          </div>
          <WebSearchReportBody data={report.data} />
        </section>
      )}

      <Modal
        title="新建联网搜索评测"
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
            <Form.Item name="search_provider" label="搜索服务商" initialValue="bocha">
              <Radio.Group
                options={[
                  { value: 'bocha', label: '博查' },
                  { value: 'baidu', label: '百度' },
                ]}
              />
            </Form.Item>
            <Space wrap>
              <Button
                type="primary"
                htmlType="submit"
                loading={submitting}
                disabled={
                  activeRun !== null || closedBusyRunId !== null || openBusyRunId !== null
                }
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

function EvidenceLinks({ evidences }: { evidences: WebSearchEvidenceRow[] }) {
  if (evidences.length === 0) return null
  return (
    <div className="ui-subpanel" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      {evidences.map((e, idx) => (
        <div key={`evidence-${idx}`} style={{ wordBreak: 'break-all', fontSize: 13 }}>
          {e.url !== null ? (
            <a href={e.url} target="_blank" rel="noopener noreferrer">
              {e.description}
            </a>
          ) : (
            e.description
          )}
        </div>
      ))}
    </div>
  )
}

/** 与后端 websearch_report.py `_normalize_name` 对齐的名称归一化：NFKC + 去空白 + 去尾缀「奖」，
 * 用于把产出条目名映射到 gt.per_movie 的 hits / false_positives（均为归一化形态）。 */
function normalizeGtName(name: string): string {
  return name.normalize('NFKC').replace(/\s+/g, '').replace(/奖+$/, '')
}

/** GT 真值标注：命中（绿）/ 假阳性（红）；无真值或不在两集合时不标注。 */
function GtVerdictTag({ name, gtRow }: { name: string; gtRow: WebSearchGtMovieRow | null }) {
  if (gtRow === null) return null
  const key = normalizeGtName(name)
  if (gtRow.false_positives.includes(key)) return <Tag color="red">假阳性</Tag>
  if (gtRow.hits.includes(key)) return <Tag color="green">命中</Tag>
  return null
}

/** 单影片展开明细：逐条展示奖项/素材来源名称与判定理由（含「资料[N]」检索引用），
 * 有 GT 真值时按归一化名标注命中/假阳性，并单列漏检清单（GT 有/产出无），
 * 底部保留检索证据链接。 */
function WebSearchMovieDetail({
  row,
  gtRow,
  gtActive,
}: {
  row: WebSearchEvalReport['movies'][number]
  gtRow: WebSearchGtMovieRow | null
  gtActive: boolean
}) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      {gtActive && gtRow === null && (
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          该片不在 GT 真值集（websearch-scores）中，产出条目不参与对比标注。
        </Typography.Text>
      )}
      {row.awards.length > 0 && (
        <div className="ui-subpanel" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <Typography.Text strong style={{ fontSize: 13 }}>{`奖项（${row.awards.length}）`}</Typography.Text>
          {row.awards.map((a, idx) => (
            <div key={`award-${idx}`} style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <div style={{ display: 'flex', alignItems: 'flex-start', gap: 6, flexWrap: 'wrap' }}>
                <Typography.Text strong style={{ fontSize: 13 }}>
                  {a.name}
                </Typography.Text>
                <GtVerdictTag name={a.name} gtRow={gtRow} />
              </div>
              {a.reason !== '' && (
                <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                  {a.reason}
                </Typography.Text>
              )}
            </div>
          ))}
        </div>
      )}
      {row.sources.length > 0 && (
        <div className="ui-subpanel" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <Typography.Text strong style={{ fontSize: 13 }}>{`素材来源（${row.sources.length}）`}</Typography.Text>
          {row.sources.map((s, idx) => (
            <div key={`source-${idx}`} style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <div style={{ display: 'flex', alignItems: 'flex-start', gap: 6, flexWrap: 'wrap' }}>
                <Typography.Text strong style={{ fontSize: 13 }}>
                  {s.tag_name}
                </Typography.Text>
                <GtVerdictTag name={s.tag_name} gtRow={gtRow} />
              </div>
              {s.reason !== '' && (
                <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                  {s.reason}
                </Typography.Text>
              )}
            </div>
          ))}
        </div>
      )}
      {gtActive && gtRow !== null && gtRow.missed.length > 0 && (
        <div className="ui-subpanel" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <Typography.Text strong style={{ fontSize: 13 }}>{`漏检（${gtRow.missed.length}）`}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            真值集中该片的标签，本次产出未抽出：
          </Typography.Text>
          {gtRow.missed.map((name, idx) => (
            <div key={`missed-${idx}`} style={{ display: 'flex', alignItems: 'flex-start', gap: 6, flexWrap: 'wrap' }}>
              <Typography.Text strong style={{ fontSize: 13 }}>
                {name}
              </Typography.Text>
              <Tag color="orange">漏检</Tag>
            </div>
          ))}
        </div>
      )}
      {row.evidence.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <Typography.Text strong style={{ fontSize: 13 }}>{`检索证据（${row.evidence.length}）`}</Typography.Text>
          <EvidenceLinks evidences={row.evidence} />
        </div>
      )}
    </div>
  )
}

/** GT 对比面板：分维度宏平均 + coverage + 逐片命中/漏检/假阳性明细
 * （名称为归一化形态——NFKC + 去空白 + 去尾缀「奖」后的比对键）。 */
function WebSearchGtPanel({ gt }: { gt: WebSearchEvalReport['gt'] }) {
  if (gt === null) return null
  const dims: Array<[string, WebSearchGtDimension | null]> = [
    ['awards', gt.dimensions.awards],
    ['sources', gt.dimensions.sources],
    ['combined', gt.dimensions.combined],
  ]
  const dimLabels: Record<string, string> = {
    awards: '奖项',
    sources: '来源',
    combined: '合并',
  }
  return (
    <div className="ui-subpanel" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <Typography.Text strong>GT 对比（websearch-scores 真值 · 名称归一化匹配）</Typography.Text>
      <Table
        rowKey="dim"
        size="small"
        pagination={false}
        dataSource={dims.map(([dim, d]) => ({ dim, d }))}
        columns={[
          {
            title: '维度',
            dataIndex: 'dim',
            width: 80,
            render: (v: string) => dimLabels[v] ?? v,
          },
          {
            title: 'precision',
            render: (_, r) => metricText(r.d?.precision ?? null),
          },
          {
            title: 'recall',
            render: (_, r) => metricText(r.d?.recall ?? null),
          },
          {
            title: 'F1',
            render: (_, r) => metricText(r.d?.f1 ?? null),
          },
          {
            title: '参与片数',
            render: (_, r) => (r.d === null ? '暂无' : String(r.d.n)),
          },
        ]}
      />
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        {`GT 覆盖率 ${metricText(gt.coverage)} · 参与对比 ${gt.gt_movies} GT 片 / ${gt.produced_movies} 产出片 · 匹配口径：NFKC + 去空白 + 去尾缀「奖」`}
      </Typography.Text>
      {gt.per_movie.length > 0 && (
        <Table
          rowKey="tt"
          size="small"
          pagination={false}
          dataSource={gt.per_movie}
          columns={[
            {
              title: '影片',
              dataIndex: 'tt',
              render: (v: string) => <span className="ui-mono">{v}</span>,
            },
            {
              title: '命中',
              render: (_, r) =>
                r.hits.length === 0 ? (
                  <Typography.Text type="secondary">—</Typography.Text>
                ) : (
                  r.hits.join('、')
                ),
            },
            {
              title: '漏检（GT 有/产出无）',
              render: (_, r) =>
                r.missed.length === 0 ? (
                  <Typography.Text type="secondary">—</Typography.Text>
                ) : (
                  <Typography.Text type="warning">{r.missed.join('、')}</Typography.Text>
                ),
            },
            {
              title: '假阳性（产出有/GT 无）',
              render: (_, r) =>
                r.false_positives.length === 0 ? (
                  <Typography.Text type="secondary">—</Typography.Text>
                ) : (
                  <Typography.Text type="danger">{r.false_positives.join('、')}</Typography.Text>
                ),
            },
          ]}
        />
      )}
    </div>
  )
}

function WebSearchReportBody({ data }: { data: WebSearchEvalReport }) {
  const { summary, calibre, gt } = data
  const gtByTt = useMemo(() => {
    const m = new Map<string, WebSearchGtMovieRow>()
    for (const r of gt?.per_movie ?? []) m.set(r.tt, r)
    return m
  }, [gt])
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {data.banner.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title="报告口径提示"
          description={
            <ul style={{ margin: 0, paddingLeft: 20 }}>
              {data.banner.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          }
        />
      )}

      {gt !== null && <WebSearchGtPanel gt={gt} />}

      <div className="ui-stat-grid-4">
        <div className="ui-subpanel">
          <div className="ui-stat-label">奖项新词</div>
          <div className="ui-stat-value" style={{ fontSize: 22, color: 'var(--accent)' }}>
            {summary.awards}
          </div>
        </div>
        <div className="ui-subpanel">
          <div className="ui-stat-label">素材来源</div>
          <div className="ui-stat-value" style={{ fontSize: 22 }}>
            {summary.sources}
          </div>
        </div>
        <div className="ui-subpanel">
          <div className="ui-stat-label">新词占比</div>
          <div className="ui-stat-value" style={{ fontSize: 22 }}>
            {metricText(summary.new_ratio)}
          </div>
        </div>
        <div className="ui-subpanel">
          <div className="ui-stat-label">有检索资料占比</div>
          <div className="ui-stat-value" style={{ fontSize: 22, color: 'var(--success-text)' }}>
            {metricText(summary.confidence_with_hits)}
          </div>
        </div>
      </div>

      <div className="ui-meta-strip">
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          {`样本 ${data.sample_accounting.ok}/${data.sample_accounting.total} 成功、${data.sample_accounting.failed} 失败 · LLM ${calibre.llm_model} · 检索 ${calibre.search_provider ?? '—'} · 库 ${calibre.library_version ?? '—'} · 提示词 ${calibre.prompt_version ?? '—'}`}
        </Typography.Text>
      </div>

      <Table<WebSearchEvalReport['movies'][number]>
        rowKey="tt"
        size="small"
        pagination={false}
        dataSource={data.movies}
        expandable={{
          expandedRowRender: (r) => (
            <WebSearchMovieDetail
              row={r}
              gtRow={gtByTt.get(r.tt) ?? null}
              gtActive={gt !== null}
            />
          ),
        }}
        columns={[
          {
            title: '影片',
            dataIndex: 'tt',
            render: (v: string) => <span className="ui-mono">{v}</span>,
          },
          {
            title: '标题',
            dataIndex: 'title',
            render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
          },
          { title: '奖项数', render: (_, r) => String(r.awards.length) },
          { title: '来源数', render: (_, r) => String(r.sources.length) },
          { title: '证据数', render: (_, r) => String(r.evidence.length) },
          {
            title: '耗时(ms)',
            dataIndex: 'elapsed_ms',
            onHeaderCell: () => NOWRAP_CELL,
            onCell: () => NOWRAP_CELL,
          },
        ]}
      />

      {data.failed_movies.length > 0 && (
        <Alert
          type="error"
          showIcon
          title={`失败影片 ${data.failed_movies.length} 部`}
          description={
            <ul style={{ margin: 0, paddingLeft: 20 }}>
              {data.failed_movies.map((m) => (
                <li key={m.tt}>{`${m.tt}：${m.error}`}</li>
              ))}
            </ul>
          }
        />
      )}
    </div>
  )
}
