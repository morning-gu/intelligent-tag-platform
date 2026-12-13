// 闭环评测工作台（历史与报告优先 + 滑出抽屉新建评测）：
// - 主画布直达「进行中状态条（活跃时）+ 评测历史 + 四标签页报告 / 实时进度明细」；
// - 「新建评测」收进顶部按钮触发的滑出抽屉，不再占满首屏；
// - 顶部路径胶囊支持随时切换数据集根；
// - 新建表单的 per-run 起跑配置（closed-run-config 2026-12）收进三折叠
//   面板（召回/排序/置信度计算，默认收起），每项 extra 标注服务端缺省值
//   （config-defaults 端点，失败降级占位不阻塞）；布尔开关的显示态对齐
//   该缺省（未触碰显示=有效缺省，纯显示层——载荷语义不变）；提交载荷
//   剔除未填项（0/false 显式值保留），空组不进载荷。
// - 进行中卡片与报告卡片各挂一节 run 起跑生效配置摘要（RunConfigSummary
//   自取数，meta 起跑即写盘；旧 run 未留痕/失败 → 「暂无」静默降级）。
import {
  Alert,
  Button,
  Collapse,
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
import {
  cancelRun,
  deleteRun,
  getDatasetRoot,
  getConfigDefaults,
  getReport,
  getRun,
  listDatasets,
  listMovies,
  listRuns,
  setDatasetRoot,
  startRun,
  type ClosedConfigDefaults,
  type ClosedConfidenceConfig,
  type ClosedEvalReport,
  type ClosedRankingConfig,
  type ClosedRecallConfig,
  type DatasetInfo,
  type MovieRef,
  type MovieSelection,
  type RunStatus,
  type RunSummary,
  type StartRunRequest,
} from '../../api/eval'
import { formatTime } from '../../api/time'
import ClosedEvalReportView from '../../components/ClosedEvalReport'
import ClosedEvalMovieTable from '../../components/ClosedEvalMovieTable'
import RunConfigSummary from '../../components/RunConfigSummary'
import { FolderIcon } from '../../components/ui/Icons'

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

interface EvalFormValues {
  dataset: string
  movieMode: MovieSelection['mode']
  ids?: string[]
  concurrency?: number
  library_xlsx_path: string
  // —— per-run 起跑配置（closed-run-config 2026-12）：平铺表单名沿
  // movieMode/library_xlsx_path 先例，提交时映射成三分组请求对象 ——
  // 召回组
  recallMode?: 'per_dir' | 'global'
  recallMultiplier?: number
  recallPerDirCap?: number
  batchSize?: number
  frameBudget?: number
  generateRecall?: boolean
  // 排序组（三组权重各拆三个数值输入，提交拼 "a,b,c" 串）
  maxTags?: number
  selectionThreshold?: number
  sfA?: number
  sfB?: number
  sfC?: number
  gateThreshold?: number
  eviA?: number
  eviB?: number
  eviC?: number
  // 置信度组
  confEnabled?: boolean
  confA?: number
  confB?: number
  confC?: number
  varianceTolerance?: number
  fusionJ?: number
  // 消融档位（2027-01）：plot（剧情）/ plot_dialogue（剧情+台词）/
  // plot_dialogue_frame（全量=缺省）
  inputModality: 'plot' | 'plot_dialogue' | 'plot_dialogue_frame'
}

/** 帧预算三态语义（closed-run-config 2026-12）：>0 按时长取前 N 中帧、
 * 0 纯文本臂、负 头/中/尾全量对照臂——三态都要能显式表达（不加 min）。 */
const FRAME_BUDGET_HINT = '>0 按时长取前 N 中帧；0 纯文本；负 头/中/尾全量'

/** 缺省角标降级文案：config-defaults 拉取失败时占位（不阻塞表单）。 */
const DEFAULTS_FALLBACK_TEXT = '默认值以服务端为准'

/** 递归剔除 undefined / null（per-run 配置载荷组装，Review Focus 3）：
 * **0 与 false 是合法显式值必须保留**（frame_budget=0 纯文本臂、
 * enabled=false 显式关——不得按 falsy 过滤）；空对象视作整组未填 →
 * undefined（空组不进载荷，服务端全回落）。 */
function pruneEmpty<T>(value: T): T | undefined {
  if (value === undefined || value === null) return undefined
  if (typeof value === 'object' && !Array.isArray(value)) {
    const out: Record<string, unknown> = {}
    for (const [key, child] of Object.entries(value as Record<string, unknown>)) {
      const kept = pruneEmpty(child)
      if (kept !== undefined) out[key] = kept
    }
    return Object.keys(out).length > 0 ? (out as T) : undefined
  }
  return value
}

/** 权重三元组 → 逗号串（"0.1,0.6,0.3" 款式，服务端 parse_weight_triple
 * 按和归一）：任一缺失即整体视为未填（残填已被表单「全填或全空」校验
 * 拦下，此处防御兜底——宁可不发也不发残串）。 */
function joinWeightTriple(
  a: number | null | undefined,
  b: number | null | undefined,
  c: number | null | undefined,
): string | undefined {
  if (a == null || b == null || c == null) return undefined
  return `${a},${b},${c}`
}

/** 单键缺省角标：`默认 {值}（服务端）`；defaults 未就绪/加载失败 →
 * 降级占位（表单照常可用）。 */
function defaultBadge(
  defaults: ClosedConfigDefaults | null,
  key: keyof ClosedConfigDefaults,
): string {
  if (defaults === null) return DEFAULTS_FALLBACK_TEXT
  return `默认 ${String(defaults[key])}（服务端）`
}

/** 权重三键缺省角标：`默认 {a} / {b} / {c}（服务端）`（端点逗号串拆开展示）。 */
function weightsBadge(
  defaults: ClosedConfigDefaults | null,
  key: 'sf_weights' | 'evi_weights' | 'weights',
): string {
  if (defaults === null) return DEFAULTS_FALLBACK_TEXT
  return `默认 ${defaults[key].split(',').map((s) => s.trim()).join(' / ')}（服务端）`
}

/** 布尔开关显示态（终审 Fix 1）：表单值优先（用户触碰后的显式值——含
 * 显式 false 原样显示），未填回落服务端有效缺省（未就绪/拉取失败 → off
 * 与旧行为一致）。此前未触碰开关恒显示 off，而服务端缺省可能为 true
 * （.env TAGPLT_CLOSED_GENERATE_RECALL=true）——显示与「默认 true（服务
 * 端）」角标相反，用户「关掉」反而发出显式 false 得到反转 run。**纯显示
 * 层修复，载荷语义不变**：未触碰的表单值仍是 undefined，提交照旧被
 * pruneEmpty 剔除（untouched = 不携带，服务端回落同值）；触碰后值即
 * 用户显式值（含 false）随载荷发出。不用 form.setFieldsValue 预填：rc
 * 表单会把预填字段标 touched 且预填值随 onFinish 流进载荷，需要另加
 * 提交侧补偿过滤才能保住「未填不携带」——getValueProps 显示回落天然
 * 满足。 */
function switchChecked(
  value: boolean | undefined,
  fallback: boolean | undefined,
): boolean {
  return value ?? fallback ?? false
}

/** 权重三元组行（closed-run-config 2026-12）：三个 InputNumber 平铺表单名
 * （sfA/sfB/sfC 等），提交拼 "a,b,c" 串；「全填或全空」校验挂首字段
 * （dependencies 挂 peers 联动重校），残填错误经 noStyle 冒泡到外层
 * Form.Item 单条显示并拦下提交（不发请求）。 */
function WeightTripleItem({
  label,
  ariaPrefix,
  extra,
  names,
}: {
  label: string
  ariaPrefix: string
  extra: string
  names: readonly [
    keyof EvalFormValues,
    keyof EvalFormValues,
    keyof EvalFormValues,
  ]
}) {
  const [first, second, third] = names
  const form = Form.useFormInstance<EvalFormValues>()
  return (
    <Form.Item label={`${label}（a / b / c）`} extra={extra}>
      <div style={{ display: 'flex', gap: 8 }}>
        <Form.Item
          name={first}
          noStyle
          dependencies={[second, third]}
          rules={[
            {
              validator: (_: unknown, value: number | null | undefined) => {
                const filled = [
                  value,
                  form.getFieldValue(second),
                  form.getFieldValue(third),
                ].filter((v) => v !== undefined && v !== null).length
                if (filled > 0 && filled < 3) {
                  return Promise.reject(new Error('权重需三项全填或全空'))
                }
                return Promise.resolve()
              },
            },
          ]}
        >
          <InputNumber aria-label={`${ariaPrefix} a`} min={0} step={0.05} style={{ width: '100%' }} />
        </Form.Item>
        <Form.Item name={second} noStyle>
          <InputNumber aria-label={`${ariaPrefix} b`} min={0} step={0.05} style={{ width: '100%' }} />
        </Form.Item>
        <Form.Item name={third} noStyle>
          <InputNumber aria-label={`${ariaPrefix} c`} min={0} step={0.05} style={{ width: '100%' }} />
        </Form.Item>
      </div>
    </Form.Item>
  )
}

const MODALITY_LABELS: Record<string, string> = {
  plot: '剧情',
  plot_dialogue: '剧情+台词',
  plot_dialogue_frame: '剧情+台词+关键帧',
}

function modalityText(v: string | null | undefined): string {
  return v == null || !(v in MODALITY_LABELS) ? '暂无' : MODALITY_LABELS[v]
}

function fmtMetric(v: number): string {
  return String(Number(v.toFixed(4)))
}

function metricText(v: number | null | undefined): string {
  return v == null ? '暂无' : fmtMetric(v)
}

function liveBannerText(
  banner: {
    status: string
    done: number | null
    total: number | null
    failed: number | null
  },
  autoRefresh: boolean,
): string {
  const interrupted = banner.status === 'interrupted'
  const doneText = interrupted ? '—' : (banner.done ?? '—')
  const failedText = interrupted ? '—' : (banner.failed ?? '—')
  return (
    `${STATUS_LABELS[banner.status] ?? banner.status} · ` +
    `已完成 ${doneText} / ${banner.total ?? '—'}，失败 ${failedText}` +
    (autoRefresh ? ' · 每 2 秒自动刷新' : '')
  )
}

const NOWRAP_CELL = { className: 'ui-nowrap' }

const columns: NonNullable<TableProps<RunSummary>['columns']> = [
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
    title: '输入档位',
    dataIndex: 'input_modality',
    onHeaderCell: () => NOWRAP_CELL,
    onCell: () => NOWRAP_CELL,
    render: modalityText,
  },
  {
    title: '状态',
    dataIndex: 'status',
    render: (v: string) => (
      <Tag color={STATUS_COLORS[v] ?? 'default'}>{STATUS_LABELS[v] ?? v}</Tag>
    ),
  },
  {
    title: '完成',
    key: 'progress',
    render: (_, r) => (r.done === null || r.total === null ? '暂无' : `${r.done}/${r.total}`),
  },
  { title: '失败', dataIndex: 'failed', render: metricText },
  { title: 'P@10(θ0.2)', dataIndex: 'p10', render: metricText },
  {
    title: 'R@10(θ0.8)',
    key: 'r10',
    render: (_, r) =>
      r.r10 == null
        ? '暂无'
        : `${fmtMetric(r.r10)}${r.r10_n_valid == null ? '' : `（n=${r.r10_n_valid}）`}`,
  },
  { title: 'P@10(N=3)', dataIndex: 'p10_n3', render: metricText },
  { title: 'R@10(N=3)', dataIndex: 'r10_n3', render: metricText },
]

export default function ClosedEval() {
  const [datasets, setDatasets] = useState<DatasetInfo[]>([])
  const [datasetsError, setDatasetsError] = useState<string | null>(null)
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [runsLoading, setRunsLoading] = useState(false)
  const [runsError, setRunsError] = useState<string | null>(null)

  const [createOpen, setCreateOpen] = useState(false)
  const [rootPopoverOpen, setRootPopoverOpen] = useState(false)
  // per-run 配置缺省值（新建表单角标数据源；拉取失败 → null 降级占位）
  const [configDefaults, setConfigDefaults] = useState<ClosedConfigDefaults | null>(null)

  const [activeRun, setActiveRun] = useState<RunStatus | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [startError, setStartError] = useState<string | null>(null)
  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const pollSessionRef = useRef(0)

  const [movies, setMovies] = useState<MovieRef[]>([])
  const [moviesLoading, setMoviesLoading] = useState(false)

  const reportRequest = useRef(0)
  const [report, setReport] = useState<{ runId: string; data: ClosedEvalReport } | null>(null)
  const [liveRun, setLiveRun] = useState<{ runId: string } | null>(null)
  const liveRunRef = useRef<{ runId: string } | null>(null)
  const [liveTick, setLiveTick] = useState(0)
  const [polledRunId, setPolledRunId] = useState<string | null>(null)

  const [rootInput, setRootInput] = useState('')
  const [effectiveRoot, setEffectiveRoot] = useState<string | null>(null)
  const [applyingRoot, setApplyingRoot] = useState(false)

  const [createForm] = Form.useForm<EvalFormValues>()
  const movieMode = Form.useWatch('movieMode', createForm)
  const datasetId = Form.useWatch('dataset', createForm)

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      clearInterval(pollTimerRef.current)
      pollTimerRef.current = null
    }
    pollSessionRef.current += 1
  }, [])

  const refreshRuns = useCallback(async (): Promise<RunSummary[]> => {
    setRunsLoading(true)
    try {
      const rows = await listRuns()
      setRuns(rows)
      setRunsError(null)
      return rows
    } catch (err) {
      setRunsError(err instanceof Error ? err.message : '历史列表加载失败')
      return []
    } finally {
      setRunsLoading(false)
    }
  }, [])

  const openLive = useCallback((runId: string) => {
    reportRequest.current += 1
    liveRunRef.current = { runId }
    setLiveRun({ runId })
    setReport(null)
  }, [])

  const closeLive = useCallback(() => {
    liveRunRef.current = null
    setLiveRun(null)
  }, [])

  const openReport = useCallback(
    async (runId: string) => {
      const request = ++reportRequest.current
      try {
        const data = await getReport(runId)
        if (request !== reportRequest.current) return
        closeLive()
        setReport({ runId, data })
      } catch (err) {
        if (request !== reportRequest.current) return
        if (err instanceof ApiError && err.status === 404) {
          message.warning('报告生成中，稍后重试')
        } else {
          message.error(err instanceof Error ? err.message : '报告加载失败')
        }
      }
    },
    [closeLive],
  )

  const beginPolling = useCallback(
    (runId: string) => {
      stopPolling()
      setPolledRunId(runId)
      const session = ++pollSessionRef.current
      const tick = async () => {
        try {
          const st = await getRun(runId)
          if (pollSessionRef.current !== session) return
          if (TERMINAL_STATUSES.has(st.status)) {
            stopPolling()
            setActiveRun(null)
            if (liveRunRef.current?.runId === runId) {
              setLiveTick((n) => n + 1)
              void openReport(runId)
            }
            void refreshRuns()
          } else {
            setActiveRun(st)
            if (liveRunRef.current?.runId === runId) setLiveTick((n) => n + 1)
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
    [openReport, refreshRuns, stopPolling],
  )

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const info = await getDatasetRoot()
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
      const info = await setDatasetRoot(value)
      message.success('数据集根已应用')
      setEffectiveRoot(info.root)
      setRootPopoverOpen(false)
      try {
        const rows = await listDatasets()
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
        const rows = await listDatasets()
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
          const rows = await listMovies(datasetId)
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

  // 新建 Modal 打开时拉取配置缺省值（角标数据源；失败静默降级占位文案，
  // 不阻塞表单——缺省值以服务端为准）
  useEffect(() => {
    if (!createOpen) return
    let cancelled = false
    void (async () => {
      try {
        const defaults = await getConfigDefaults()
        if (!cancelled) setConfigDefaults(defaults ?? null)
      } catch {
        if (!cancelled) setConfigDefaults(null)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [createOpen])

  async function handleStart(values: EvalFormValues) {
    if (activeRun !== null) return
    const selection: MovieSelection =
      values.movieMode === 'custom'
        ? { mode: 'custom', ids: values.ids ?? [] }
        : { mode: values.movieMode }
    const req: StartRunRequest = {
      dataset: values.dataset,
      movies: selection,
      library_xlsx_path: values.library_xlsx_path.trim(),
      input_modality: values.inputModality,
    }
    const root = rootInput.trim()
    if (root) req.dataset_root = root
    if (values.concurrency !== undefined && values.concurrency !== null) {
      req.concurrency = values.concurrency
    }
    // per-run 三分组（closed-run-config 2026-12）：平铺表单值映射成分组
    // 对象，undefined/null 剔除——**0 与 false 是合法显式值必须保留**
    // （帧预算 0=纯文本臂、enabled=false 显式关，Review Focus 3）；权重
    // 三项拼 "a,b,c" 串；空组整组不进载荷（服务端全回落）。Collapse 收起
    // 不影响提交（面板展开过即字段常驻注册，值随提交）。
    const recall = pruneEmpty<ClosedRecallConfig>({
      recall_mode: values.recallMode,
      recall_multiplier: values.recallMultiplier,
      recall_per_dir_cap: values.recallPerDirCap,
      batch_size: values.batchSize,
      frame_budget: values.frameBudget,
      generate_recall: values.generateRecall,
    })
    if (recall !== undefined) req.recall = recall
    const ranking = pruneEmpty<ClosedRankingConfig>({
      max_tags: values.maxTags,
      selection_threshold: values.selectionThreshold,
      sf_weights: joinWeightTriple(values.sfA, values.sfB, values.sfC),
      gate_threshold: values.gateThreshold,
      evi_weights: joinWeightTriple(values.eviA, values.eviB, values.eviC),
    })
    if (ranking !== undefined) req.ranking = ranking
    const confidence = pruneEmpty<ClosedConfidenceConfig>({
      enabled: values.confEnabled,
      weights: joinWeightTriple(values.confA, values.confB, values.confC),
      variance_tolerance: values.varianceTolerance,
      fusion_j: values.fusionJ,
    })
    if (confidence !== undefined) req.confidence = confidence
    setSubmitting(true)
    setStartError(null)
    try {
      const { run_id } = await startRun(req)
      message.success(`已受理评测 run ${run_id}`)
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
      const res = await cancelRun(activeRun.run_id)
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
      await deleteRun(runId)
      message.success(`已删除 run ${runId}`)
      setReport((prev) => (prev?.runId === runId ? null : prev))
      if (liveRunRef.current?.runId === runId) closeLive()
      void refreshRuns()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '删除失败')
    }
  }

  const datasetOptions = datasets.map((d) => ({ value: d.id, label: d.id }))

  const actionColumns: TableProps<RunSummary>['columns'] = [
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

  const liveBanner =
    liveRun === null
      ? null
      : liveRun.runId === activeRun?.run_id
        ? activeRun
        : (runs.find((r) => r.run_id === liveRun.runId) ?? null)

  const activeOpenedRunId = report?.runId ?? liveRun?.runId ?? null

  function toggleRun(runId: string, showLive: boolean) {
    const displayedRunId = showLive ? liveRun?.runId : report?.runId
    if (displayedRunId === runId) {
      reportRequest.current += 1
      closeLive()
      setReport(null)
    } else if (showLive) {
      openLive(runId)
    } else {
      void openReport(runId)
    }
  }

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
      {activeRun !== null && (
        <section className="ui-live-surface">
          <div className="ui-surface-header" style={{ marginBottom: 10 }}>
            <Space size={8}>
              <span className="ui-live-dot" />
              <h2 className="ui-surface-title">{`进行中：${activeRun.run_id}`}</h2>
            </Space>
            <Space size={8}>
              <Button size="small" onClick={() => toggleRun(activeRun.run_id, true)}>
                查看进度明细
              </Button>
              <Button danger size="small" onClick={() => void handleCancel()}>
                取消
              </Button>
            </Space>
          </div>
          {/* 起跑生效配置摘要（closed-run-config 2026-12）：meta 起跑即写盘，
              进行中即可展示（无终态门控）；旧 run/拉取失败 → 暂无文案 */}
          <RunConfigSummary runId={activeRun.run_id} />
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
        <Table<RunSummary>
          rowKey="run_id"
          size="small"
          columns={[...columns, ...actionColumns]}
          dataSource={runs}
          loading={runsLoading}
          scroll={runs.length > 0 ? { x: 'max-content' } : undefined}
          rowClassName={(r) => (r.run_id === activeOpenedRunId ? 'ui-row-active' : '')}
          pagination={{ pageSize: 8, showTotal: (t) => `共 ${t} 条` }}
          onRow={(row) => ({
            onClick: () => toggleRun(row.run_id, row.status === 'running' || row.status === 'interrupted'),
            style: { cursor: 'pointer' },
          })}
        />
      </section>

      {report !== null && (
        <section className="ui-surface">
          <div className="ui-surface-header">
            <h2 className="ui-surface-title">{`评测报告：${report.runId}`}</h2>
          </div>
          {/* 起跑生效配置摘要（closed-run-config 2026-12）：报告视图前的
              run 留痕回读；旧 run → 暂无文案不阻塞报告 */}
          <RunConfigSummary runId={report.runId} />
          <ClosedEvalReportView report={report.data} runId={report.runId} />
        </section>
      )}

      {liveRun !== null && (
        <section className="ui-surface" data-testid="live-detail">
          <div className="ui-surface-header">
            <h2 className="ui-surface-title">{`进度明细：${liveRun.runId}`}</h2>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {liveBanner !== null && (
              <div className="ui-subpanel" style={{ padding: '8px 12px' }}>
                <Typography.Text className="ui-num" style={{ fontSize: 13 }}>
                  {liveBannerText(liveBanner, liveRun.runId === activeRun?.run_id)}
                </Typography.Text>
              </div>
            )}
            <ClosedEvalMovieTable
              runId={liveRun.runId}
              refreshTick={liveRun.runId === polledRunId ? liveTick : undefined}
            />
          </div>
        </section>
      )}

      <Modal
        title="新建闭环评测"
        open={createOpen}
        width={720}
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
            <Form.Item
              name="inputModality"
              label="输入档位"
              initialValue="plot_dialogue_frame"
              tooltip="消融实验：选择喂给模型的输入材料范围，其余流程不变"
            >
              <Radio.Group
                options={[
                  { value: 'plot', label: '剧情' },
                  { value: 'plot_dialogue', label: '剧情+台词' },
                  { value: 'plot_dialogue_frame', label: '剧情+台词+关键帧' },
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
            <Form.Item name="concurrency" label="并发度" initialValue={4}>
              <InputNumber aria-label="并发度" min={1} style={{ width: '100%' }} />
            </Form.Item>
            <Collapse
              size="small"
              items={[
                {
                  key: 'recall',
                  label: '召回配置',
                  children: (
                    <>
                      <Form.Item
                        name="recallMode"
                        label="召回模式"
                        extra={defaultBadge(configDefaults, 'recall_mode')}
                      >
                        <Radio.Group
                          aria-label="召回模式"
                          options={[
                            { value: 'per_dir', label: '分目录' },
                            { value: 'global', label: '全局' },
                          ]}
                        />
                      </Form.Item>
                      <Form.Item
                        name="recallMultiplier"
                        label="召回倍率"
                        extra={defaultBadge(configDefaults, 'recall_multiplier')}
                      >
                        <InputNumber
                          aria-label="召回倍率"
                          min={1}
                          precision={0}
                          style={{ width: '100%' }}
                        />
                      </Form.Item>
                      <Form.Item
                        name="recallPerDirCap"
                        label="单目录召回上限"
                        extra={defaultBadge(configDefaults, 'recall_per_dir_cap')}
                      >
                        <InputNumber
                          aria-label="单目录召回上限"
                          min={0}
                          precision={0}
                          style={{ width: '100%' }}
                        />
                      </Form.Item>
                      <Form.Item
                        name="batchSize"
                        label="批次大小"
                        extra={defaultBadge(configDefaults, 'batch_size')}
                      >
                        <InputNumber
                          aria-label="批次大小"
                          min={1}
                          precision={0}
                          style={{ width: '100%' }}
                        />
                      </Form.Item>
                      <Form.Item
                        name="frameBudget"
                        label="帧预算"
                        extra={`${FRAME_BUDGET_HINT} · ${defaultBadge(configDefaults, 'frame_budget')}`}
                      >
                        <InputNumber
                          aria-label="帧预算"
                          precision={0}
                          style={{ width: '100%' }}
                        />
                      </Form.Item>
                      <Form.Item
                        name="generateRecall"
                        label="生成式召回"
                        extra={defaultBadge(configDefaults, 'generate_recall')}
                        getValueProps={(value: boolean | undefined) => ({
                          checked: switchChecked(value, configDefaults?.generate_recall),
                        })}
                      >
                        <Switch aria-label="生成式召回" />
                      </Form.Item>
                    </>
                  ),
                },
                {
                  key: 'ranking',
                  label: '排序配置',
                  children: (
                    <>
                      <Form.Item
                        name="maxTags"
                        label="全局输出上限"
                        extra={defaultBadge(configDefaults, 'max_tags')}
                      >
                        <InputNumber
                          aria-label="全局输出上限"
                          min={0}
                          precision={0}
                          style={{ width: '100%' }}
                        />
                      </Form.Item>
                      <Form.Item
                        name="selectionThreshold"
                        label="筛选阈值"
                        extra={defaultBadge(configDefaults, 'selection_threshold')}
                      >
                        <InputNumber
                          aria-label="筛选阈值"
                          min={0}
                          max={1}
                          step={0.05}
                          style={{ width: '100%' }}
                        />
                      </Form.Item>
                      <WeightTripleItem
                        label="Sf 权重"
                        ariaPrefix="Sf 权重"
                        extra={weightsBadge(configDefaults, 'sf_weights')}
                        names={['sfA', 'sfB', 'sfC']}
                      />
                      <Form.Item
                        name="gateThreshold"
                        label="门控阈值"
                        extra={defaultBadge(configDefaults, 'gate_threshold')}
                      >
                        <InputNumber
                          aria-label="门控阈值"
                          min={0}
                          max={1}
                          step={0.05}
                          style={{ width: '100%' }}
                        />
                      </Form.Item>
                      <WeightTripleItem
                        label="证据权重"
                        ariaPrefix="证据权重"
                        extra={weightsBadge(configDefaults, 'evi_weights')}
                        names={['eviA', 'eviB', 'eviC']}
                      />
                    </>
                  ),
                },
                {
                  key: 'confidence',
                  label: '置信度计算配置',
                  children: (
                    <>
                      <Form.Item
                        name="confEnabled"
                        label="启用置信度计算"
                        extra={defaultBadge(configDefaults, 'enabled')}
                        getValueProps={(value: boolean | undefined) => ({
                          // 同生成腿开关的显示回落（评测缺省 enabled 结构性
                          // false——D1，显示与载荷语义与旧行为一致）
                          checked: switchChecked(value, configDefaults?.enabled),
                        })}
                      >
                        <Switch aria-label="启用置信度计算" />
                      </Form.Item>
                      <WeightTripleItem
                        label="置信度权重"
                        ariaPrefix="置信度权重"
                        extra={weightsBadge(configDefaults, 'weights')}
                        names={['confA', 'confB', 'confC']}
                      />
                      <Form.Item
                        name="varianceTolerance"
                        label="方差容忍度"
                        extra={defaultBadge(configDefaults, 'variance_tolerance')}
                      >
                        <InputNumber
                          aria-label="方差容忍度"
                          min={0.01}
                          step={0.05}
                          style={{ width: '100%' }}
                        />
                      </Form.Item>
                      <Form.Item
                        name="fusionJ"
                        label="融合系数（J）"
                        extra={defaultBadge(configDefaults, 'fusion_j')}
                      >
                        <InputNumber
                          aria-label="融合系数（J）"
                          min={0}
                          max={1}
                          step={0.05}
                          style={{ width: '100%' }}
                        />
                      </Form.Item>
                    </>
                  ),
                },
              ]}
            />
            <Space wrap>
              <Button
                type="primary"
                htmlType="submit"
                loading={submitting}
                disabled={activeRun !== null}
              >
                起跑
              </Button>
              {activeRun !== null && (
                <Typography.Text type="secondary">
                  {`已有进行中的评测 run（${activeRun.run_id}），结束后才能再次起跑`}
                </Typography.Text>
              )}
            </Space>
          </Form>
        </div>
      </Modal>
    </div>
  )
}
