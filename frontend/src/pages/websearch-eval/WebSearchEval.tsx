// 联网搜索评测工作台（历史与报告优先 + 滑出抽屉新建评测）：
// - 多进行中 run（eval-concurrent-runs 2026-12-14）：多 run 共用一个轮询
//   定时器（activeRunIdsRef 集合 + 单 tick 逐 run getWebSearchRun，终态逐
//   个退出、集合清空才停表）；进行中卡一 run 一卡（ActiveRunCard，本页
//   自建同型子组件，不跨页 import）；报告面板维持单份共享——D7=A：卡上
//   「实时报告」切共享报告视图，该视图对 run 的 running 态自刷新
//   （reportRunIsActive 门控按 activeRuns 成员推广），run 终态离开活跃集合
//   即触发末次刷新翻终态快照——只对当前报告视图的 run 生效（其余 run 的
//   终态不触碰报告面板）。
// - 并发准入由后端全形态合计 cap 把关：起跑按钮禁用退役 + handleStart 本地
//   busy 静默守卫退役（同形态并行起跑可达——closed/open 页同款，409 detail
//   经既有 message.error 透出）；busyHint 改「当前并发 N 个评测 run（全形
//   态合计）」计数口径（本页进行中 + closed/open 峰值探测各计 1，不再声称
//   互斥）。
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
  retryWebSearchRun,
  getWebSearchDatasetRoot,
  getWebSearchReport,
  getWebSearchRun,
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

/** 进行中卡（eval-concurrent-runs 2026-12-14 多 run 化）：一 run 一卡，内容
 * 即原单卡的 ui-live-surface 段——标题/进度条/计数文案与「实时报告」「取消」
 * 两按钮（每卡各自：前者切共享报告视图到该 run，后者取消该 run）。props
 * 最小：run 快照 + 两个回调。不跨页复用对端页的卡（三形态机械复制）。 */
function ActiveRunCard({
  run,
  onCancel,
  onDetail,
}: {
  run: RunStatus
  onCancel: (runId: string) => void
  onDetail: (runId: string) => void
}) {
  return (
    <section className="ui-live-surface">
      <div className="ui-surface-header" style={{ marginBottom: 10 }}>
        <Space size={8}>
          <span className="ui-live-dot" />
          <h2 className="ui-surface-title">{`进行中：${run.run_id}`}</h2>
        </Space>
        <Space size={8}>
          <Button size="small" onClick={() => onDetail(run.run_id)}>
            实时报告
          </Button>
          <Button danger size="small" onClick={() => onCancel(run.run_id)}>
            取消
          </Button>
        </Space>
      </div>
      <Progress
        status="active"
        percent={
          run.total !== null && run.total > 0
            ? Math.round(((run.done ?? 0) / run.total) * 100)
            : 0
        }
      />
      <Typography.Text className="ui-num" style={{ fontSize: 13, color: 'var(--ink-secondary)' }}>
        {`已完成 ${run.done ?? '—'} / ${run.total ?? '—'}，失败 ${run.failed ?? '—'}`}
      </Typography.Text>
    </section>
  )
}

export default function WebSearchEval() {
  const [datasets, setDatasets] = useState<DatasetInfo[]>([])
  const [datasetsError, setDatasetsError] = useState<string | null>(null)
  const [runs, setRuns] = useState<WebSearchRunSummary[]>([])
  const [runsLoading, setRunsLoading] = useState(false)
  const [runsError, setRunsError] = useState<string | null>(null)

  const [createOpen, setCreateOpen] = useState(false)
  const [rootPopoverOpen, setRootPopoverOpen] = useState(false)

  // 多进行中 run（eval-concurrent-runs 2026-12-14）：activeRuns 一 run 一卡；
  // activeRunIdsRef 是轮询集合（单定时器多 run——tick 逐 id getWebSearchRun，
  // 终态逐个退出、集合清空才停表）。closedBusyRunId/openBusyRunId 是对端
  // 峰值探测（find-first 单值口径沿原语义——喂 busyHint 全形态合计计数；
  // 权威闸门是后端全形态合计 cap 的 409）。
  const [activeRuns, setActiveRuns] = useState<RunStatus[]>([])
  const activeRunIdsRef = useRef<Set<string>>(new Set())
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
  // 报告视图 run 是否在本页轮询的活跃集合内（单 run 语义的多 run 推广）：
  // true → 报告自刷新无限续期；run 终态离开集合即翻 false → 触发末次刷新
  // 取终态快照（D7=A：只对当前报告视图的 run 生效，其余 run 终态不动面板）
  const reportRunIsActive = !!reportRunId && activeRuns.some((r) => r.run_id === reportRunId)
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

  /** 全量停轮询（卸载 / 集合清空）：清表 + 清集合 + 失活在途回调
   * （session bump，旧形态的竞态守卫沿用于多 run——停表后迟到的
   * getWebSearchRun 不再产生状态更新）。 */
  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      clearInterval(pollTimerRef.current)
      pollTimerRef.current = null
    }
    activeRunIdsRef.current.clear()
    pollSessionRef.current += 1
  }, [])

  const refreshRuns = useCallback(async (): Promise<WebSearchRunSummary[]> => {
    setRunsLoading(true)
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
      setRunsLoading(false)
    }
  }, [])

  /** 单 run 单次拉取：非终态 → upsert 进 activeRuns；终态 → 从集合与
   * activeRuns 双双移除、刷新历史（报告视图的终态翻面由其自刷新 effect 的
   * reportRunIsActive 翻转驱动——pullRun 不直接触碰报告面板，非当前视图
   * run 的终态不会覆盖报告）。单 run getWebSearchRun 失败仅该 run 退卡
   * （其余 run 轮询不受牵连）。 */
  const pullRun = useCallback(
    async (runId: string, session: number) => {
      try {
        const st = await getWebSearchRun(runId)
        if (pollSessionRef.current !== session) return
        if (TERMINAL_STATUSES.has(st.status)) {
          activeRunIdsRef.current.delete(runId)
          setActiveRuns((prev) => prev.filter((r) => r.run_id !== runId))
          if (activeRunIdsRef.current.size === 0) stopPolling()
          void refreshRuns()
        } else {
          setActiveRuns((prev) => {
            const idx = prev.findIndex((r) => r.run_id === runId)
            if (idx === -1) return [...prev, st]
            const next = [...prev]
            next[idx] = st
            return next
          })
        }
      } catch (err) {
        if (pollSessionRef.current !== session) return
        activeRunIdsRef.current.delete(runId)
        setActiveRuns((prev) => prev.filter((r) => r.run_id !== runId))
        if (activeRunIdsRef.current.size === 0) stopPolling()
        message.error(err instanceof Error ? err.message : '评测 run 状态查询失败')
        void refreshRuns()
      }
    },
    [refreshRuns, stopPolling],
  )

  /** 接管一个 run 的轮询（不撵走其他 run）：加进共享集合；定时器不在才起
   * 表（tick 逐集合 id 拉取）；表已在跑则立即单拉一次让新卡尽快出数（沿旧
   * 「起跑/采纳即首拉」节奏）。幂等：集合内已有该 id 则忽略。 */
  const beginPolling = useCallback(
    (runId: string) => {
      if (activeRunIdsRef.current.has(runId)) return
      activeRunIdsRef.current.add(runId)
      if (pollTimerRef.current !== null) {
        void pullRun(runId, pollSessionRef.current)
        return
      }
      const session = ++pollSessionRef.current
      void pullRun(runId, session)
      const tick = async () => {
        for (const id of [...activeRunIdsRef.current]) {
          if (pollSessionRef.current !== session) return
          await pullRun(id, session)
        }
      }
      pollTimerRef.current = setInterval(() => void tick(), POLL_INTERVAL_MS)
    },
    [pullRun],
  )

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const info = await getWebSearchDatasetRoot()
        if (cancelled) return
        setEffectiveRoot(info.root)
        setRootInput(info.root)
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
      // 采纳全部 running 行（eval-concurrent-runs 2026-12-14：多 run 并发，
      // filter 而非 find——页面刷新不丢其余活跃卡）
      const runningRows = rows.filter((r) => r.status === 'running')
      if (runningRows.length > 0) {
        setActiveRuns(
          runningRows.map((r) => ({
            run_id: r.run_id,
            status: r.status,
            done: r.done,
            total: r.total,
            failed: r.failed,
            started_at: r.started_at,
            finished_at: r.finished_at,
            error: r.error,
          })),
        )
        for (const running of runningRows) beginPolling(running.run_id)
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
    // 并发准入由后端全形态合计 cap 把关（409 detail 经既有 message.error
    // 透出）——本地 busy 静默守卫已退役（closed/open 页同款）：同形态并行
    // 起跑可达；重复提交由 submitting 状态（按钮 loading）把关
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
      // 追加一张乐观卡（done/total 未知 → null），立即首拉会以真快照覆写
      setActiveRuns((prev) => [
        ...prev,
        {
          run_id,
          status: 'running',
          done: null,
          total: null,
          failed: null,
          started_at: null,
          finished_at: null,
          error: null,
        },
      ])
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

  async function handleCancel(runId: string) {
    try {
      const res = await cancelWebSearchRun(runId)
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

  /** 失败用例原地重试（eval-retry 2026-12）：入场成功即接管轮询（起跑/
   * 采纳同一条路径——run 自己翻回 running 出卡）；被拒（409 上限/400
   * 守卫明细）经既有 toast 透出，不动轮询。 */
  async function handleRetry(runId: string) {
    try {
      await retryWebSearchRun(runId)
      beginPolling(runId)
      void refreshRuns()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '重试失败')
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

  // busyHint 全形态合计计数（eval-concurrent-runs 2026-12-14）：三分支合并为
  // 单一计数口径——N = 本页进行中 + closed/open 峰值探测各计 1（find-first
  // 单值口径沿原语义，页面局部近似——权威闸门是后端 409 detail）；不再声称互斥
  const concurrentRunCount =
    activeRuns.length + (closedBusyRunId !== null ? 1 : 0) + (openBusyRunId !== null ? 1 : 0)
  const busyHint =
    concurrentRunCount > 0 ? `当前并发 ${concurrentRunCount} 个评测 run（全形态合计）` : null

  const actionColumns: TableProps<WebSearchRunSummary>['columns'] = [
    {
      title: '操作',
      key: 'actions',
      width: 168,
      render: (_, r) => {
        const deletable = TERMINAL_STATUSES.has(r.status)
        // 重试显隐（eval-retry 2026-12）：非 running 且（失败>0 或
        // done<total——aborted/cancelled/failed 的余量与失败片）；
        // null 进度不可辨 → 不显（宁缺勿假，与指标列同纪律）
        const retryable = r.status !== 'running'
          && ((r.failed ?? 0) > 0 || (r.done ?? 0) < (r.total ?? 0))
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
            {retryable && (
              <Button
                size="small"
                type="text"
                onClick={() => void handleRetry(r.run_id)}
              >
                重试失败用例
              </Button>
            )}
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
        placeholder="输入服务器上的数据集根目录"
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
      {activeRuns.map((run) => (
        <ActiveRunCard
          key={run.run_id}
          run={run}
          onCancel={(runId) => void handleCancel(runId)}
          onDetail={(runId) => toggleReport(runId)}
        />
      ))}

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
                {`当前生效：${effectiveRoot === '' ? '未设置' : effectiveRoot ?? '未知'}`}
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
                placeholder="输入服务器上的数据集根目录"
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
              {`当前生效：${effectiveRoot === '' ? '未设置' : effectiveRoot ?? '未知'}`}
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
              {/* 起跑禁用退役（eval-concurrent-runs 2026-12-14）：并发准入由
                  后端全形态合计 cap 把关，409 detail 经既有 message.error
                  透出——按钮不再因活跃 run 预判禁用；提示改全形态合计计数 */}
              <Button type="primary" htmlType="submit" loading={submitting}>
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

/** 与后端 websearch_report.py `_normalize_name` 对齐的名称归一化：NFKC + 去空白 +
 * 措辞变体归一（序敏感，镜像后端 `_VARIANT_RULES`）+ 去尾缀「奖」，
 * 用于把产出条目名映射到 gt.per_movie 的 hits / false_positives（均为归一化形态）。 */
const VARIANT_RULES: Array<[RegExp, string]> = [
  [/美国电影金球奖|美国金球奖/g, '金球奖'],
  [/威尼斯(?!国际)电影节/g, '威尼斯国际电影节'],
  [/柏林(?!国际)电影节/g, '柏林国际电影节'],
  [/戏剧类/g, '剧情类'],
  [/音乐\/喜剧类/g, '音乐/喜剧片'],
  [/剧情类最佳影片|最佳剧情类影片|最佳剧情类电影|最佳剧情电影/g, '最佳剧情片'],
  [/剧情类最佳(?!影片)/g, '剧情片最佳'],
  [/金球奖最佳剧情片/g, '金球奖电影类最佳剧情片'],
  [/金球奖最佳音乐\/喜剧片/g, '金球奖电影类最佳音乐/喜剧片'],
  [/金球奖音乐\/喜剧片最佳/g, '金球奖电影类音乐/喜剧片最佳'],
  [/金球奖剧情片最佳/g, '金球奖电影类剧情片最佳'],
  [/化装/g, '化妆'],
  [/电影剪辑/g, '剪辑'],
  [/音响剪辑/g, '音效剪辑'],
  [/混音/g, '音响'],
  [/音效(?!剪辑)/g, '音响'],
]

function normalizeGtName(name: string): string {
  let folded = name.normalize('NFKC').replace(/\s+/g, '')
  for (const [pattern, replacement] of VARIANT_RULES) {
    folded = folded.replace(pattern, replacement)
  }
  return folded.replace(/奖+$/, '')
}

/** 理由文本中的「资料[N]」编号渲染为超链接：[N] 跳转 evidence[N-1].url
 *（编号与 LLM 提示的检索资料 1-based 序号对齐）；无对应证据或无 url 时
 * 保持纯文本。 */
function ReasonText({ text, evidence }: { text: string; evidence: WebSearchEvidenceRow[] }) {
  const parts = text.split(/(\[\d+\])/g)
  return (
    <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
      {parts.map((p, i) => {
        const m = /^\[(\d+)\]$/.exec(p)
        if (m === null) return p
        const ev = evidence[Number(m[1]) - 1]
        if (ev === undefined || ev.url === null) return p
        return (
          <a key={i} href={ev.url} target="_blank" rel="noopener noreferrer">
            {p}
          </a>
        )
      })}
    </Typography.Text>
  )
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
              {a.reason !== null && a.reason !== '' && (
                <ReasonText text={a.reason} evidence={row.evidence} />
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
              {s.reason !== null && s.reason !== '' && (
                <ReasonText text={s.reason} evidence={row.evidence} />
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

/** GT 对比面板：分维度宏平均 P/R/F1 + coverage 汇总。逐片命中/漏检/假阳性
 * 明细在下方 movies 表的单影片展开行中（名称为归一化形态——NFKC + 去空白 +
 * 去尾缀「奖」后的比对键），此处不再重复整体逐片表。 */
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
  /** 行内 GT 判定计数（匹配/多检/漏检）；无 GT 数据或该片不在真值集 →「—」。 */
  const gtCount = (
    r: WebSearchEvalReport['movies'][number],
    field: 'hits' | 'false_positives' | 'missed',
  ) => {
    const g = gt === null ? null : (gtByTt.get(r.tt) ?? null)
    if (g === null) return <Typography.Text type="secondary">—</Typography.Text>
    return String(g[field].length)
  }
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
          { title: '匹配数', render: (_, r) => gtCount(r, 'hits') },
          { title: '多检数', render: (_, r) => gtCount(r, 'false_positives') },
          { title: '漏检数', render: (_, r) => gtCount(r, 'missed') },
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
