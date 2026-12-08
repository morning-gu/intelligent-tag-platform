// 闭环评测页（Task 8，admin）：以 genome 真值干跑闭环管线并出量化报告的页签。
// 三块视图：① 创建表单——数据集下拉（选项带交集数提示）、标签库 xlsx 路径
// 与 gt 文件路径（三路径输入——数据层重构 Task 13：库 xlsx 必填（评测链
// 零 DB，库装配唯一来源就是这份 xlsx）、gt 留空按 根/gt/{数据集}.csv
// 推导；数据集根复用页顶既有根输入——请求字段是优先级最高的一次性覆盖，
// 所见即所跑）、影片集三态（试点 30 / 全部 / 自定义多选，清单来自
// datasets/{id}/movies）、并发度（默认 4；θ/K 档位输入退役——报告重设计
// 2026-12-01，档位全局固定）；起跑 422（三路径校验：库文件不存在/解析
// 失败、gt 缺失、根非目录）的明细在表单区 Alert 透出，其余错误走 toast；
// ② 进行中卡片——进度条 done/total + 取消（取消是受理语义，status 转
// cancelled 终态由轮询推进发现，受理后不清轮询）；③ 历史表——记录行
// 五指标趋势一眼可见（P@10(θ0.2)/R@10(θ0.8)·n/P@10(N=3)/R@10(N=3)/
// nDCG@10三档(0.2,0.8)），null 一律「暂无」（None≠0 纪律，时间列也走
// 本口径而非 formatTime 的 '—'）。
//
// 单活跃 run 是后端硬约束（POST 二发 → 409）：前端在三个入口同步挡——
// 挂载从历史发现 running 行、提交受理新 run、轮询推进到终态释放——
// activeRun 非空期间起跑禁用并提示；409 竞态兜底透出后端 detail。
// 轮询：受理/接管后立即首拉 + setInterval 2s，到终态（或查询失败）清定时器
// 并刷新历史；卸载清定时器。清定时器时 bump 会话号——在途响应回来对不上号
// 即丢弃，防卸载后/换 run 后把旧响应写进新状态。
// 行点击取报告：GET report 在终态落盘（meta→raw→report）非原子的毫秒级窗口
// 可能 404（后端 Task 6 披露）——优雅提示重试，不崩页面。报告视图渲染委托给
// Task 9 的 ClosedEvalReport 组件，本页只负责取数与 runId 透传。
// 进度明细视图（增补 2026-11-27）：running/interrupted 历史行点击与活跃卡
// 「查看进度明细」按钮进入——运行横幅 + 整块单片明细表（ClosedEvalMovieTable
// 的 refreshTick 由 2s 轮询每 tick 自增驱动静默重拉），与报告视图互斥（互开
// 即替换）；run 推进终态末次 bump 把 raw 全量送入仍开着的明细，报告就绪才
// 收明细切报告（404 写序窗口期明细保留）；interrupted 行打开不轮询。
import {
  Alert,
  Button,
  Card,
  Form,
  Input,
  InputNumber,
  Popconfirm,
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
import {
  cancelRun,
  deleteRun,
  getDatasetRoot,
  getReport,
  getRun,
  listDatasets,
  listMovies,
  listRuns,
  setDatasetRoot,
  startRun,
  type ClosedEvalReport,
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

/** 轮询间隔：单片 1–3 分钟量级的进度节奏，2s 足够跟手（spec §6）。 */
const POLL_INTERVAL_MS = 2000

/** localStorage 记上次输入的数据集根：仅作输入预填（服务端重启后 override
 * 消失、is_default=true 时提示上次选择）；生效值真相以 GET 返回为准。 */
const ROOT_LS_KEY = 'closed-eval-dataset-root'

/** run 终态集合（后端状态机：running → succeeded | cancelled | aborted |
 * interrupted | failed——interrupted 是磁盘推断的进程死亡态，failed 是
 * worker 收敛异常/起跑失败的兜底终态，closed_eval.py:692/:571）。 */
const TERMINAL_STATUSES = new Set([
  'succeeded',
  'cancelled',
  'aborted',
  'interrupted',
  'failed',
])

/** run 状态中文文案（键集与后端状态机一致）。 */
const STATUS_LABELS: Record<string, string> = {
  running: '进行中',
  succeeded: '已成功',
  cancelled: '已取消',
  aborted: '已中止',
  interrupted: '已中断',
  failed: '已失败',
}

/** run 状态 Tag 颜色（running 蓝/succeeded 绿/cancelled 橙/aborted 红/
 * interrupted 灰/failed 橙红——与 aborted 同族红系）。 */
const STATUS_COLORS: Record<string, string> = {
  running: 'blue',
  succeeded: 'green',
  cancelled: 'orange',
  aborted: 'red',
  interrupted: 'default',
  failed: 'volcano',
}

/** 表单值：dataset 必选；movieMode 三态；ids 仅 custom 需要；concurrency
 * 初始 4（θ/K 档位输入已退役——报告重设计 2026-12-01，档位全局固定）；
 * 三路径输入（Task 13）：library_xlsx_path 必填、gt_path 留空走推导
 * （dataset_root 不在表单——复用页顶根输入的当前值）。 */
interface EvalFormValues {
  dataset: string
  movieMode: MovieSelection['mode']
  ids?: string[]
  concurrency?: number
  library_xlsx_path: string
  gt_path?: string
}

/** 指标数值 4 位小数截尾（显示优化 2026-12-02：长浮点不再全精度上屏；
 * 尾零保留原短形——0.52 不变 0.5200）。 */
function fmtMetric(v: number): string {
  return String(Number(v.toFixed(4)))
}

/** 数值列的 null/undefined 口径：None≠0，一律「暂无」（undefined 容错
 * ——口径演进窗口下旧 run 缺新键降级不崩树）。 */
function metricText(v: number | null | undefined): string {
  return v == null ? '暂无' : fmtMetric(v)
}

/** 进度明细横幅文案（spec 口径：状态/已完成/失败数，轮询中追加自动刷新）。
 * interrupted 行的 done/failed 取磁盘 meta 起跑骨架（done 恒 0、failed 0
 * ——meta 只在起跑/终态写盘，真实进度只在 progress.jsonl），照抄会与下方
 * 明细表的真实行数自相矛盾 → 渲染「—」不照抄失真值（根修：history 按
 * progress.jsonl 行数回填，留后续）。total 是选片起跑定格值，骨架即真值，
 * 照常显示。autoRefresh 仅在真实轮询中为真（横幅据此宣称自动刷新）。 */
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
    `${STATUS_LABELS[banner.status] ?? banner.status} · `
    + `已完成 ${doneText} / ${banner.total ?? '—'}，失败 ${failedText}`
    + (autoRefresh ? ' · 每 2 秒自动刷新' : '')
  )
}

const columns: NonNullable<TableProps<RunSummary>['columns']> = [
  // 时间 null 也走「暂无」——本表 null 口径统一（不用 formatTime 的 '—'）
  {
    title: '时间',
    dataIndex: 'started_at',
    render: (v: string | null) => (v === null ? '暂无' : formatTime(v)),
  },
  {
    title: '结束时间',
    dataIndex: 'finished_at',
    render: (v: string | null) => (v === null ? '暂无' : formatTime(v)),
  },
  { title: '数据集', dataIndex: 'dataset_id', render: (v: string | null) => v ?? '暂无' },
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
  // 记录行指标列（固定口径，报告重设计 2026-12-01：后端 _read_summary
  // schema v2 版本门直取固定格；显示优化 2026-12-02：nDCG@10三档列不显示
  // ——ndcg10_graded 载荷字段保留；R@10 带 n_valid——θ0.8 集空片剔出宏
  // 平均，title 浮参与片数防跨 run 误比）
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
  // —— 数据集与历史（挂载双拉，两路独立容错——一路挂了不拖累另一路） ——
  const [datasets, setDatasets] = useState<DatasetInfo[]>([])
  const [datasetsError, setDatasetsError] = useState<string | null>(null)
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [runsLoading, setRunsLoading] = useState(false)
  const [runsError, setRunsError] = useState<string | null>(null)

  // —— 活跃 run（提交受理 / 挂载从历史发现）与轮询生命周期 ——
  const [activeRun, setActiveRun] = useState<RunStatus | null>(null)
  const [submitting, setSubmitting] = useState(false)
  // 起跑 422（三路径校验）的表单区错误位：路径/解析明细原样透出，重提交
  // 时清空（沿用 datasetsError 的 Alert 展示模式）
  const [startError, setStartError] = useState<string | null>(null)
  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  // 轮询会话号：清定时器/换 run 时 bump，在途响应对不上号即丢弃
  const pollSessionRef = useRef(0)

  // —— custom 选片清单（按数据集拉取） ——
  const [movies, setMovies] = useState<MovieRef[]>([])
  const [moviesLoading, setMoviesLoading] = useState(false)

  // —— 报告取数位（Task 9 的视图组件消费 report.data） ——
  const [report, setReport] = useState<{ runId: string; data: ClosedEvalReport } | null>(null)
  // —— 进度明细视图（增补 2026-11-27）：running/interrupted 历史行点击与
  // 活跃卡「查看进度明细」进入，与报告视图互斥。liveRun 的 ref 供轮询闭包
  // 读最新值（回调闭包可能持有陈旧 state）；liveTick 由轮询每 tick 自增，
  // 经 refreshTick prop 驱动明细表静默重拉 ——
  const [liveRun, setLiveRun] = useState<{ runId: string } | null>(null)
  const liveRunRef = useRef<{ runId: string } | null>(null)
  const [liveTick, setLiveTick] = useState(0)
  // tick 喂送的 run（beginPolling 置位，不清——runId 比对天然隔离跨 run
  // 串写）：终态后仍保持喂送，末次 bump（raw 全量入表）要到表，报告就绪
  // 视图才收；interrupted 行直开不在此列，refreshTick 恒 undefined
  const [polledRunId, setPolledRunId] = useState<string | null>(null)
  // —— 数据集根（页面级切换：输入值 / 服务端生效值 / 应用中） ——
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

  /** 历史 run 刷新（两个触发点：挂载、run 终态——plan 钉死，不在提交后
   * 额外刷：进行中卡片已承担活跃期展示）。返回本次行供挂载方做活跃发现。 */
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

  /** 进度明细视图开关（增补 2026-11-27）：打开置 ref+state 并清报告（视图
   * 互斥——同一时刻只展示报告或明细之一）；关闭清两者。零依赖只碰 setter/
   * ref——引用稳定，可安全进 beginPolling 闭包与 deps。 */
  const openLive = useCallback((runId: string) => {
    liveRunRef.current = { runId }
    setLiveRun({ runId })
    setReport(null)
  }, [])

  const closeLive = useCallback(() => {
    liveRunRef.current = null
    setLiveRun(null)
  }, [])

  /** 行点击取报告：GET report 在终态落盘（meta→raw→report→live 清理）非
   * 原子的毫秒级窗口可能 404（后端 Task 6 披露）——优雅提示重试，不崩
   * 页面，且不动 live 视图（轮询终态路径依赖此语义：404 窗口期明细保留）。
   * 成功路径先 closeLive 再 setReport：明细开着点终态行 → 报告替换明细
   * （互斥）。useCallback 供 beginPolling 终态分支复用（deps 稳定不重挂
   * 轮询）。 */
  const openReport = useCallback(
    async (runId: string) => {
      try {
        const data = await getReport(runId)
        closeLive()
        setReport({ runId, data })
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) {
          // 终态落盘非原子的毫秒级窗口（后端 Task 6 披露）：提示重试，不崩页面
          message.warning('报告生成中，稍后重试')
        } else {
          message.error(err instanceof Error ? err.message : '报告加载失败')
        }
      }
    },
    [closeLive],
  )

  /** 轮询一个 run 到终态：立即首拉 + 2s 间隔；终态清定时器、收起卡片并刷新
   * 历史。查询失败（run 消失/网络断）同样收束——宁缺勿崩，不打死循环。
   * 进度明细视图开着且轮询的是同一 run：running tick 同步自增 liveTick
   * （refreshTick 驱动明细表静默重拉）；终态末次 bump 让 raw 全量入表，
   * 报告就绪才收 live 切报告（getReport 404 写序窗口期 live 保留——沿用
   * openReport 的既有提示口径）。 */
  const beginPolling = useCallback((runId: string) => {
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
            // 末次 bump：明细表带参重拉，读侧回落序 raw_results 优先——
            // raw 已落盘即全量入表（极窄写序窗内仍回落 live 部分行集，读侧
            // 既定容错）。这里不 closeLive：报告就绪才收 live（openReport
            // 成功路径自带），404 写序窗口期 live 视图保留——与行点击路径
            // 行为一致，消除「live 已关、报告未出、活跃卡已收」三无空窗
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
  }, [closeLive, openReport, refreshRuns, stopPolling])

  // 挂载取数据集根：展示服务端生效值；is_default 时（重启后 override 已
  // 消失）以 localStorage 存值预填输入（仅提示，非真相）。失败不阻塞表单。
  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const info = await getDatasetRoot()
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

  // 应用数据集根：POST 校验通过 → 更新生效展示 + 重拉数据集列表（新根的
  // 数据集）+ 存 localStorage；失败经 message 透出后端 detail，不变更状态。
  const applyRoot = async () => {
    const value = rootInput.trim()
    if (!value || applyingRoot) return
    setApplyingRoot(true)
    try {
      const info = await setDatasetRoot(value)
      message.success('数据集根已应用')
      setEffectiveRoot(info.root)
      localStorage.setItem(ROOT_LS_KEY, value)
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

  // 挂载双拉（数据集与历史两路独立容错，一路挂了不拖累另一路）；历史里
  // 发现 running 行 → 接管轮询（进程重启后页面重开也能恢复进行中视图）。
  // RunSummary 与 RunStatus 的进度七字段同形，摘出即用。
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

  // custom 模式（或 custom 下换数据集）拉影片清单；失败仅提示不阻塞表单。
  // 微任务后启动加载（loading 置位在异步边界内，不在 effect 同步置 state
  // ——与 GenerationTasks 资产预载同款处理）；cancelled 丢弃换数据集后的
  // 过期响应，防旧清单覆盖新清单。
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

  async function handleStart(values: EvalFormValues) {
    // 双保险（按钮已禁用）：单活跃 run 的最终裁决在后端，这里不重复校验
    if (activeRun !== null) return
    const selection: MovieSelection =
      values.movieMode === 'custom'
        ? { mode: 'custom', ids: values.ids ?? [] }
        : { mode: values.movieMode }
    // 三路径输入（Task 13）：库 xlsx 必填（表单校验拦空）；gt 留空走
    // 根/gt/{dataset}.csv 推导（dataset 必选兜底兼容口径）；dataset_root
    // 取根输入当前值——请求字段优先级高于进程 override，所见即所跑
    const req: StartRunRequest = {
      dataset: values.dataset,
      movies: selection,
      library_xlsx_path: values.library_xlsx_path.trim(),
    }
    const gtPath = values.gt_path?.trim()
    if (gtPath) req.gt_path = gtPath
    const root = rootInput.trim()
    if (root) req.dataset_root = root
    // concurrency 仅在用户填写时携带（空 → 服务端默认并发）；θ/K 档位退役
    // ——档位全局固定，载荷恒不含 thetas/ks（报告重设计 2026-12-01）
    if (values.concurrency !== undefined && values.concurrency !== null) {
      req.concurrency = values.concurrency
    }
    setSubmitting(true)
    setStartError(null)
    try {
      const { run_id } = await startRun(req)
      message.success(`已受理评测 run ${run_id}`)
      // 乐观占位（进度未知）：立即首拉马上补上真实进度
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
      // 422（三路径校验：库文件不存在/解析失败、gt 缺失或不存在、根非
      // 目录）的明细在表单区 Alert 透出；409（双发竞态）/400/404 走 toast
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
        // 受理语义：worker 不再提交新片、在途片跑完按部分口径收尾——
        // 不清轮询，status 推进到 cancelled 终态由轮询发现
        message.success('已请求取消（在途影片完成后按部分口径收尾）')
      } else {
        // 后端幂等意图：run 不存在或已终态
        message.info('该 run 已结束，无需取消')
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '取消请求失败')
    }
  }

  /** 删除终态 run：磁盘产物 + 注册表一并清除；报告视图正展示该 run 时
   * 收起（悬空展示已删 run 会误导）；进度明细开着同一 run 时一并收起。
   * 409（运行中/收尾窗口）/404（已删）detail 经 message 透出，失败不刷新
   * 历史。报告收起走函数式 set——表格单元格 memo 下回调闭包可能持有陈旧
   * report，函数式读最新值。 */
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

  const datasetOptions = datasets.map((d) => ({
    value: d.id,
    label: `${d.id}（交集 ${d.library_overlap}）`,
  }))

  /** 操作列（组件内构造：需要 handleDelete 闭包）：仅终态行可删，运行行
   * 禁用（后端 409 是最终裁决，前端先挡更省一轮）。外层 span 拦截点击
   * 冒泡——antd v6 的 Trigger 会替换子元素 onClick（按钮自身的
   * stopPropagation 不再生效），不拦的话删除点击会连带触发行点击开报告。 */
  const actionColumns: TableProps<RunSummary>['columns'] = [
    {
      title: '操作',
      key: 'actions',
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
              <Button danger size="small" disabled={!deletable}>
                删除
              </Button>
            </Popconfirm>
          </span>
        )
      },
    },
  ]

  /** 进度明细横幅数据源：活跃 run 优先取实时快照（轮询保活，进度跟手），
   * 否则从历史行找（interrupted 行/历史终态快照）；两处都无（历史尚未刷新）
   * → null 只渲染表格不出横幅。RunStatus 与 RunSummary 的横幅四字段同形。 */
  const liveBanner =
    liveRun === null
      ? null
      : liveRun.runId === activeRun?.run_id
        ? activeRun
        : runs.find((r) => r.run_id === liveRun.runId) ?? null

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card title="新建评测">
        {datasetsError !== null && (
          <Alert
            type="error"
            showIcon
            message="数据集列表加载失败"
            description={datasetsError}
            style={{ marginBottom: 16 }}
          />
        )}
        {startError !== null && (
          <Alert
            type="error"
            showIcon
            message="起跑输入校验失败"
            description={startError}
            style={{ marginBottom: 16 }}
          />
        )}
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 16 }}>
          <Input
            aria-label="数据集根路径"
            value={rootInput}
            onChange={(e) => setRootInput(e.target.value)}
            placeholder="服务器上的数据集根目录，如 /cache/MovieTags"
            style={{ flex: 1 }}
          />
          <Button
            onClick={() => void applyRoot()}
            loading={applyingRoot}
            disabled={rootInput.trim() === ''}
          >
            应用
          </Button>
          <Typography.Text type="secondary">
            当前生效：{effectiveRoot ?? '未知'}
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
              // 换数据集后旧选中影片不再属于新清单：清掉 custom 选择
              // （越权/为空由服务端校验，但 UI 先挡住更省一轮 400）
              onChange={() => createForm.setFieldValue('ids', undefined)}
            />
          </Form.Item>
          <Form.Item
            name="library_xlsx_path"
            label="标签库 xlsx 路径"
            rules={[{ required: true, whitespace: true, message: '请填写标签库 xlsx 文件路径' }]}
            extra="评测链零 DB：标签库从这份 xlsx 装配，文件不存在或解析失败将被 422 拒绝"
          >
            <Input
              aria-label="标签库 xlsx 路径"
              placeholder="服务器上的标签库 xlsx 文件路径，如 /cache/library.xlsx"
            />
          </Form.Item>
          <Form.Item
            name="gt_path"
            label="gt 文件路径"
            extra="留空按 根目录/gt/{数据集}.csv 推导；填写则以该文件为准"
          >
            <Input
              aria-label="gt 文件路径"
              placeholder="如 /cache/MovieTags/gt/movie-tags-silver.csv"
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
                // 搜索同时匹配 tt 编号与标题（小写化）——只按标题时搜
                // tt0068646 无结果；空输入恒放行（antd 语义，恒真兜底）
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
            <InputNumber aria-label="并发度" min={1} style={{ width: 160 }} />
          </Form.Item>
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
      </Card>

      {activeRun !== null && (
        <Card
          title={`进行中：${activeRun.run_id}`}
          extra={
            <Space>
              <Button size="small" onClick={() => openLive(activeRun.run_id)}>
                查看进度明细
              </Button>
              <Button danger size="small" onClick={() => void handleCancel()}>
                取消
              </Button>
            </Space>
          }
        >
          <Progress
            status="active"
            percent={
              activeRun.total !== null && activeRun.total > 0
                ? Math.round(((activeRun.done ?? 0) / activeRun.total) * 100)
                : 0
            }
          />
          <Typography.Text>
            {`已完成 ${activeRun.done ?? '—'} / ${activeRun.total ?? '—'}，失败 ${activeRun.failed ?? '—'}`}
          </Typography.Text>
        </Card>
      )}

      <Card title="评测历史">
        {runsError !== null && (
          <Alert
            type="error"
            showIcon
            message="历史列表加载失败"
            description={runsError}
            style={{ marginBottom: 16 }}
          />
        )}
        <Table<RunSummary>
          rowKey="run_id"
          columns={[...columns, ...actionColumns]}
          dataSource={runs}
          loading={runsLoading}
          pagination={{ showTotal: (t) => `共 ${t} 条` }}
          onRow={(row) => ({
            onClick: () => {
              // 路由（增补 2026-11-27）：running/interrupted → 进度明细视图
              //（运行中/中断 run 无报告可开，live.json 回落让 movies 端点
              // 照常出数）；其余终态 → 报告视图（原样）
              if (row.status === 'running' || row.status === 'interrupted') {
                openLive(row.run_id)
              } else {
                void openReport(row.run_id)
              }
            },
            style: { cursor: 'pointer' },
          })}
        />
      </Card>

      {report !== null && (
        <Card title={`评测报告：${report.runId}`}>
          <ClosedEvalReportView report={report.data} runId={report.runId} />
        </Card>
      )}

      {liveRun !== null && (
        <Card title={`进度明细：${liveRun.runId}`} data-testid="live-detail">
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {liveBanner !== null && (
              <Typography.Text>
                {/* 「每 2 秒自动刷新」宣称条件与真实轮询同源（activeRun 非空
                    即轮询在跑），与下方 refreshTick 的喂送口径（polledRunId，
                    终态后仍喂末次 bump）刻意不同——tick 恒定不触发重拉，
                    不可作为「在刷新」的依据 */}
                {liveBannerText(liveBanner, liveRun.runId === activeRun?.run_id)}
              </Typography.Text>
            )}
            <ClosedEvalMovieTable
              runId={liveRun.runId}
              refreshTick={liveRun.runId === polledRunId ? liveTick : undefined}
            />
          </div>
        </Card>
      )}
    </div>
  )
}
