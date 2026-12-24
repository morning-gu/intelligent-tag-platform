// 开放评测工作台（历史与报告优先 + 滑出抽屉新建评测）：
// - 多进行中 run（eval-concurrent-runs 2026-12-14）：并发准入由后端全形态
//   合计 cap 把关（409 detail 经既有错误提示透出，前端起跑不再禁用/互斥
//   提示——busyHint 改达上限口径的并列计数）；多 run 共用一个轮询定时器
//   （activeRunIdsRef 集合 + 单 tick 逐 run getOpenRun，终态逐个退出、集合
//   清空才停表）；进行中卡一 run 一卡（ActiveRunCard）；报告面板维持单份
//   共享——D7=A：卡上「实时报告」切共享报告视图，该视图对 run 的 running
//   态自刷新（reportRunIsActive 门控按 activeRuns 成员推广），run 终态离
//   开活跃集合即触发末次刷新翻终态快照——只对当前报告视图的 run 生效
//   （其余 run 的终态不触碰报告面板）。
import {
  Alert,
  Button,
  Checkbox,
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
  Switch,
  Table,
  Tag,
  Typography,
  message,
} from 'antd'
import type { TableProps } from 'antd'
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from '../../api/client'
import type { MovieRef, MovieSelection } from '../../api/eval'
import {
  ALL_TAG_TARGET_SCOPES,
  TAG_TARGET_SCOPE_OPTIONS,
} from '../../api/generationRuns'
import type { OpenGenerationModality } from '../../api/openGenerationBatch'
import { formatTime } from '../../api/time'
import OpenEvalReportView from '../../components/OpenEvalReport'
import OpenGenerationBatchFields, {
  openGenerationBatchOverride,
  useOpenGenerationBatchDefaults,
  type OpenGenerationBatchDraft,
} from '../../components/OpenGenerationBatchFields'
import OpenRequestProgress from '../../components/OpenRequestProgress'
import { FolderIcon } from '../../components/ui/Icons'
import type { WebMemesProvider } from '../../shared/labels'
import {
  cancelOpenRun,
  deleteOpenRun,
  retryOpenRun,
  rereviewOpenRun,
  getOpenDatasetRoot,
  getOpenReport,
  getOpenRun,
  listOpenDirectories,
  listOpenMovies,
  listOpenRuns,
  setOpenDatasetRoot,
  startOpenRun,
  type RunStatus,
  type OpenEvalReport,
  type OpenRunSummary,
  type StartOpenRunRequest,
} from '../../api/evalOpen'

const POLL_INTERVAL_MS = 2000
const MODALITY_OPTIONS: { label: string; value: OpenGenerationModality }[] = [
  { label: '关键帧', value: 'video' },
  { label: '剧本', value: 'script' },
  { label: '台词', value: 'dialogue' },
]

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
  movieMode: MovieSelection['mode']
  modalities: OpenGenerationModality[]
  ids?: string[]
  concurrency?: number
  policy?: StartOpenRunRequest['policy']
  generation_batch?: OpenGenerationBatchDraft
  web_memes_enabled?: boolean
  web_memes_provider: WebMemesProvider
  film_references_enabled?: boolean
  film_references_dataset_root?: string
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

/** 进行中卡（eval-concurrent-runs 2026-12-14 多 run 化）：一 run 一卡，内容
 * 即原单卡的 ui-live-surface 段——标题/进度条/计数文案与「实时报告」「取消」
 * 两按钮（每卡各自：前者切共享报告视图到该 run，后者取消该 run）。props
 * 最小：run 快照 + 两个回调。不跨页复用 ClosedEval 的卡（三形态机械复制）。 */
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
      <OpenRequestProgress value={run.request_progress} />
    </section>
  )
}

export default function OpenEval() {
  const [runs, setRuns] = useState<OpenRunSummary[]>([])
  const [runsLoading, setRunsLoading] = useState(false)
  const [runsError, setRunsError] = useState<string | null>(null)

  const [createOpen, setCreateOpen] = useState(false)
  const [rootPopoverOpen, setRootPopoverOpen] = useState(false)

  // 多进行中 run（eval-concurrent-runs 2026-12-14）：activeRuns 一 run 一卡；
  // activeRunIdsRef 是轮询集合（单定时器多 run——tick 逐 id getOpenRun，终态
  // 逐个退出、集合清空才停表）。
  const [activeRuns, setActiveRuns] = useState<RunStatus[]>([])
  const activeRunIdsRef = useRef<Set<string>>(new Set())
  const [submitting, setSubmitting] = useState(false)
  const [startError, setStartError] = useState<string | null>(null)
  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const pollSessionRef = useRef(0)

  const [movies, setMovies] = useState<MovieRef[]>([])
  const [moviesLoading, setMoviesLoading] = useState(false)

  const reportRequest = useRef(0)
  const [reviewing, setReviewing] = useState<string | null>(null)
  const [report, setReport] = useState<{ runId: string; data: OpenEvalReport } | null>(null)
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
  const [directoryPickerOpen, setDirectoryPickerOpen] = useState(false)
  const libraryPath = Form.useWatch('library_xlsx_path', createForm)?.trim()
  const movieMode = Form.useWatch('movieMode', createForm)

  const defaultModalities = batchConfig.defaults?.modalities
  useEffect(() => {
    if (createOpen && defaultModalities && createForm.getFieldValue('modalities') === undefined) {
      createForm.setFieldValue('modalities', defaultModalities)
    }
  }, [createForm, createOpen, defaultModalities])

  /** 全量停轮询（卸载 / 集合清空）：清表 + 清集合 + 失活在途回调
   * （session bump，旧形态的竞态守卫沿用于多 run——停表后迟到的 getOpenRun
   * 不再产生状态更新）。 */
  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      clearInterval(pollTimerRef.current)
      pollTimerRef.current = null
    }
    activeRunIdsRef.current.clear()
    pollSessionRef.current += 1
  }, [])

  const refreshRuns = useCallback(async (): Promise<OpenRunSummary[]> => {
    setRunsLoading(true)
    try {
      const openRows = await listOpenRuns()
      setRuns(openRows)
      setRunsError(null)
      return openRows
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
   * run 的终态不会覆盖报告）。单 run getOpenRun 失败仅该 run 退卡（其余
   * run 轮询不受牵连）。 */
  const pullRun = useCallback(
    async (runId: string, session: number) => {
      try {
        const st = await getOpenRun(runId)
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
        const info = await getOpenDatasetRoot()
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
      const info = await setOpenDatasetRoot(value)
      message.success('数据集根已应用')
      setEffectiveRoot(info.root)
      setRootPopoverOpen(false)
      setRootInput(info.root)
      if (info.root !== effectiveRoot) {
        setMovies([])
        createForm.setFieldValue('ids', undefined)
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '数据集根应用失败')
    } finally {
      setApplyingRoot(false)
    }
  }

  useEffect(() => {
    let cancelled = false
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
    void loadRunsAndAdopt()
    return () => {
      cancelled = true
      stopPolling()
    }
  }, [beginPolling, refreshRuns, stopPolling])

  useEffect(() => {
    if (!createOpen || movieMode !== 'custom' || !effectiveRoot) return
    let cancelled = false
    queueMicrotask(() => {
      if (cancelled) return
      void (async () => {
        setMoviesLoading(true)
        try {
          const rows = await listOpenMovies(effectiveRoot)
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
  }, [createOpen, effectiveRoot, movieMode])

  useEffect(() => {
    if (!createOpen || !directoryPickerOpen || !libraryPath) {
      setDirectoriesLoading(false)
      return
    }
    let active = true
    setDirectoriesLoading(true)
    listOpenDirectories(libraryPath).then(options => {
      if (active) setDirectoryOptions(options)
    }).catch(err => {
      if (active) message.error(err instanceof Error ? err.message : '标签目录加载失败')
    }).finally(() => {
      if (active) setDirectoriesLoading(false)
    })
    return () => { active = false }
  }, [createOpen, directoryPickerOpen, libraryPath])

  // 并发准入由后端全形态合计 cap 把关（409 detail 经既有错误提示透出）——
  // 前端起跑只守根目录一致性（dataset_root 进载荷的前提），不再预判活跃 run
  const canStart = !!effectiveRoot && rootInput.trim() === effectiveRoot

  async function handleStart(values: OpenEvalFormValues) {
    if (!effectiveRoot) return
    const selection: MovieSelection =
      values.movieMode === 'custom'
        ? { mode: 'custom', ids: values.ids ?? [] }
        : { mode: values.movieMode }
    const req: StartOpenRunRequest = {
      movies: selection,
      modalities: values.modalities,
      library_xlsx_path: values.library_xlsx_path.trim(),
      dataset_root: effectiveRoot,
    }
    if (values.concurrency !== undefined && values.concurrency !== null) {
      req.concurrency = values.concurrency
    }
    const dirIds = values.policy?.dir_ids
    const targetScopes = values.policy?.target_scopes
    const policy: NonNullable<StartOpenRunRequest['policy']> = {}
    if (dirIds?.length) policy.dir_ids = dirIds
    if (targetScopes?.length && targetScopes.length < ALL_TAG_TARGET_SCOPES.length) {
      policy.target_scopes = targetScopes
    }
    if (values.policy?.catalog_hits_consume_quota === false) {
      policy.catalog_hits_consume_quota = false
    }
    if (Object.keys(policy).length > 0) req.policy = policy
    const batch = openGenerationBatchOverride(values.generation_batch, batchConfig.defaults)
    if (batch) req.generation_batch = batch
    if (values.web_memes_enabled != null) req.web_memes_enabled = values.web_memes_enabled
    if (values.web_memes_enabled) req.web_memes_provider = values.web_memes_provider
    if (values.film_references_enabled) {
      req.film_references_enabled = true
      const refRoot = values.film_references_dataset_root?.trim()
      if (refRoot) req.film_references_dataset_root = refRoot
    }
    setSubmitting(true)
    setStartError(null)
    try {
      const { run_id } = await startOpenRun(req)
      message.success(`已受理开放评测 run ${run_id}`)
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
        // 409（全形态合计 cap 达上限）等非校验拒绝经既有错误提示透出后端
        // detail——前端不再预判互斥（起跑按钮不因活跃 run 禁用）
        message.error(err instanceof Error ? err.message : '起跑失败')
      }
    } finally {
      setSubmitting(false)
    }
  }

  async function handleCancel(runId: string) {
    try {
      const res = await cancelOpenRun(runId)
      if (res.ok) {
        message.success('已请求取消，等待在途请求结束后保留已有结果')
      } else {
        message.info('该 run 已结束，无需取消')
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '取消请求失败')
    }
  }

  async function handleRereview(runId: string) {
    setReviewing(runId)
    const current = reportRequest.current
    try {
      const result = await rereviewOpenRun(runId)
      if (result.status === 'running') {
        beginPolling(result.run_id)
        message.success('快照重评已启动，原报告已保留')
      } else if (result.review_failed) {
        message.warning(`重评完成，${result.review_failed} 部影片评审失败`)
      } else {
        message.success(`已重评 ${result.reviewed} 部影片，原报告已保留`)
      }
      void refreshRuns()
      if (reportRequest.current === current) void openReport(result.run_id)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '重评失败')
    } finally {
      setReviewing(null)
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

  /** 失败用例原地重试（eval-retry 2026-12）：入场成功即接管轮询（起跑/
   * 采纳同一条路径——run 自己翻回 running 出卡）；被拒（409 上限/400
   * 守卫明细）经既有 toast 透出，不动轮询。 */
  async function handleRetry(runId: string) {
    try {
      await retryOpenRun(runId)
      beginPolling(runId)
      void refreshRuns()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '重试失败')
    }
  }

  async function openReport(runId: string) {
    const request = ++reportRequest.current
    try {
      const data = await getOpenReport(runId)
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

  const actionColumns: TableProps<OpenRunSummary>['columns'] = [
    {
      title: '操作',
      key: 'actions',
      width: 240,
      render: (_, r) => {
        const deletable = TERMINAL_STATUSES.has(r.status)
        // 重试显隐（eval-retry 2026-12）：非 running 且（失败>0 或
        // done<total——aborted/cancelled/failed 的余量与失败片）；
        // null 进度不可辨 → 不显（宁缺勿假，与指标列同纪律）
        const retryable = !r.source_run_id && r.status !== 'running'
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
            {deletable && (r.has_review_snapshot ?? ((r.done ?? 0) > (r.failed ?? 0))) && (
              <Button
                size="small"
                type="text"
                disabled={reviewing !== null}
                loading={reviewing === r.run_id}
                title="使用已保存的影片材料和挂载标签重新评审，另存一份报告"
                onClick={() => void handleRereview(r.run_id)}
              >
                快照重评
              </Button>
            )}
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
            onClick: () => toggleReport(row.run_id),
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
            onValuesChange={(changed) => {
              if ('library_xlsx_path' in changed) {
                createForm.setFieldValue(['policy', 'dir_ids'], [])
                setDirectoryOptions([])
                setDirectoriesLoading(false)
              }
            }}
            onFinish={(values) => void handleStart(values)}
          >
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
            <Form.Item
              name="modalities"
              label="影片模态"
              rules={[{ type: 'array', required: true, min: 1, message: '请至少选择一种影片模态' }]}
            >
              <Checkbox.Group options={MODALITY_OPTIONS} />
            </Form.Item>
            <Form.Item name={['policy', 'dir_ids']} label="标签目录">
              <Select
                aria-label="标签目录"
                mode="multiple"
                disabled={!libraryPath}
                allowClear
                loading={directoriesLoading}
                showSearch={{ optionFilterProp: 'label' }}
                options={directoryOptions}
                onOpenChange={setDirectoryPickerOpen}
                placeholder="默认全库，选择目录时包含其子目录"
              />
            </Form.Item>
            <Form.Item
              name={['policy', 'target_scopes']}
              label="标签级别"
              initialValue={ALL_TAG_TARGET_SCOPES}
              rules={[{ type: 'array', required: true, min: 1, message: '请至少选择一种标签级别' }]}
            >
              <Checkbox.Group options={TAG_TARGET_SCOPE_OPTIONS} />
            </Form.Item>
            <div className="ui-form-grid">
              <Form.Item name="concurrency" label="主网关并发度" initialValue={8}
                tooltip="仅调整 OPENAI_BASE_URL。启用 OPENAI_BASE_URL2 时，该网关并发固定为 2。">
                <InputNumber aria-label="主网关并发度" precision={0} min={1} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item
                name={['policy', 'catalog_hits_consume_quota']}
                label="命中库词占用配额"
                initialValue={true}
                getValueProps={(value: boolean | undefined) => ({ checked: value ?? true })}
                tooltip="关闭后，命中的库内标签仍正常展示，但不占用每目录及总输出配额，避免挤压新词输出"
              >
                <Switch aria-label="命中库词占用配额" />
              </Form.Item>
            </div>
            <OpenGenerationBatchFields
              {...batchConfig}
              showFilmReferencePool
              defaultReferenceRoot={effectiveRoot}
            />
            <Button
              type="primary"
              htmlType="submit"
              loading={submitting}
              disabled={!canStart}
            >
              起跑
            </Button>
          </Form>
        </div>
      </Modal>
    </div>
  )
}
