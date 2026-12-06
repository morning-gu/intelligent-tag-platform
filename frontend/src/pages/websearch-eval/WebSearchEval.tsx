// 联网搜索评测页（admin）：零漂移干跑联网搜索管线（获奖新词 + 库内来源
// 命中两路产出，无评审步骤——纯统计型报告）的页签。四块视图镜像
// OpenEval.tsx：① 创建表单——数据集下拉、影片集三态（试点 30 / 全部 /
// 自定义多选，清单来自 datasets/{id}/movies）、search_provider（bocha/
// baidu）和并发度（默认 4）；② 进行中卡片——进度条 done/total + 取消
// （受理语义，status 转 cancelled 终态由轮询发现，受理后不清轮询）；
// ③ 历史表——五摘要列（奖项数/来源数/新词占比/有资料占比/片均产出）
// 多轮趋势一眼可见，null 一律「暂无」（None≠0 纪律）；④ 报告卡片——
// 行点击取 report.json（运行中 live.json 回落，实时报告可见逐片产出）。
//
// 单活跃 run 是后端硬约束且**三方互斥**（closed/open/websearch 任意一边
// 活跃，POST 二发 → 409）：前端在三个入口同步挡——挂载从 websearch 历史
// 发现 running 行、提交受理新 run、轮询推进到终态释放；closed/open 侧活跃
// 由**同一轮询周期里闭环 listRuns() + 开放 listOpenRuns() 的 running 行**
// 发现（任一活跃即起跑禁用，禁用提示注明是哪个 run 占用；对端清单失败只
// 降级不拖垮本页展示，409 兜底透出后端 detail）。轮询：受理/接管后立即
// 首拉 + setInterval 2s；行点击取报告在终态落盘非原子窗口可能 404——
// 优雅提示重试，不崩页面。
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
import { listRuns } from '../../api/eval'
import type { DatasetInfo, MovieRef, MovieSelection, RunStatus } from '../../api/eval'
import { listOpenRuns } from '../../api/evalOpen'
import { formatTime } from '../../api/time'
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
  type WebSearchRunSummary,
} from '../../api/evalWebsearch'

/** 轮询间隔：单片秒级量级的进度节奏，2s 足够跟手（镜像闭环/开放页）。 */
const POLL_INTERVAL_MS = 2000

/** localStorage 记上次输入的数据集根：仅作输入预填（服务端重启后 override
 * 消失、is_default=true 时提示上次选择）；生效值真相以 GET 返回为准。 */
const ROOT_LS_KEY = 'websearch-eval-dataset-root'

/** run 终态集合（后端状态机与闭环/开放同构：running → succeeded |
 * cancelled | aborted | interrupted | failed）。failed 必含（闭环第 11
 * 轮教训：worker 收敛异常兜底终态）。 */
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

/** run 状态 Tag 颜色（与闭环/开放页同配色）。 */
const STATUS_COLORS: Record<string, string> = {
  running: 'blue',
  succeeded: 'green',
  cancelled: 'orange',
  aborted: 'red',
  interrupted: 'default',
  failed: 'volcano',
}

/** 表单值：dataset 必选；movieMode 三态；search_provider 默认 bocha。 */
interface WebSearchEvalFormValues {
  dataset: string
  movieMode: MovieSelection['mode']
  ids?: string[]
  concurrency?: number
  search_provider?: 'bocha' | 'baidu'
}

/** 数值列的 null 口径：None≠0，一律「暂无」。 */
function metricText(v: number | null): string {
  return v === null ? '暂无' : String(v)
}

const columns: NonNullable<TableProps<WebSearchRunSummary>['columns']> = [
  // 时间 null 也走「暂无」——本表 null 口径统一（不用 formatTime 的 '—'）
  {
    title: '时间',
    dataIndex: 'started_at',
    render: (v: string | null) => (v === null ? '暂无' : formatTime(v)),
  },
  { title: '数据集', dataIndex: 'dataset_id', render: (v: string | null) => v ?? '暂无' },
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
  // 摘要五键直读 report.json summary（后端 _read_websearch_summary）
  { title: '奖项数', dataIndex: 'awards', render: metricText },
  { title: '来源数', dataIndex: 'sources', render: metricText },
  { title: '新词占比', dataIndex: 'new_ratio', render: metricText },
  { title: '有资料占比', dataIndex: 'confidence_with_hits', render: metricText },
  { title: '片均产出', dataIndex: 'avg_per_movie', render: metricText },
]

export default function WebSearchEval() {
  // —— 数据集与历史（挂载双拉，两路独立容错——一路挂了不拖累另一路） ——
  const [datasets, setDatasets] = useState<DatasetInfo[]>([])
  const [datasetsError, setDatasetsError] = useState<string | null>(null)
  const [runs, setRuns] = useState<WebSearchRunSummary[]>([])
  const [runsLoading, setRunsLoading] = useState(false)
  const [runsError, setRunsError] = useState<string | null>(null)

  // —— 活跃 run（提交受理 / 挂载从历史发现）与轮询生命周期 ——
  const [activeRun, setActiveRun] = useState<RunStatus | null>(null)
  // —— 对端活跃 run（三方互斥探测：closed/open 任一活跃同样禁起跑） ——
  const [closedBusyRunId, setClosedBusyRunId] = useState<string | null>(null)
  const [openBusyRunId, setOpenBusyRunId] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  // 轮询会话号：清定时器/换 run 时 bump，在途响应对不上号即丢弃
  const pollSessionRef = useRef(0)

  // —— custom 选片清单（按数据集拉取） ——
  const [movies, setMovies] = useState<MovieRef[]>([])
  const [moviesLoading, setMoviesLoading] = useState(false)

  // —— 报告取数位：report.data 原样渲染（统计型报告，卡片内联呈现） ——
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
        setReport((current) => current?.runId === runId && current.data.status === 'running'
          ? { runId, data } : current)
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

  // —— 数据集根（页面级切换：输入值 / 服务端生效值 / 应用中） ——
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

  /** 历史 run 刷新 = 轮询周期：listWebSearchRuns()（历史行自带进度七字段
   * + 摘要五键）+ closed listRuns() + open listOpenRuns()（三方互斥探测）
   * **同一周期各查一次**。三路独立容错——对端清单失败只降级为「不据此
   * 禁用」（后端 409 兜底），不拖垮 websearch 历史展示。silent：轮询 tick
   * 里每 2s 一次，不闪 loading。返回本次行供挂载方做活跃发现。 */
  const refreshRuns = useCallback(
    async (opts: { silent?: boolean } = {}): Promise<WebSearchRunSummary[]> => {
      if (!opts.silent) setRunsLoading(true)
      try {
        const rows = await listWebSearchRuns()
        setRuns(rows)
        setRunsError(null)
        try {
          const closedRows = await listRuns()
          setClosedBusyRunId(
            closedRows.find((r) => r.status === 'running')?.run_id ?? null,
          )
        } catch {
          setClosedBusyRunId(null)
        }
        try {
          const openRows = await listOpenRuns()
          setOpenBusyRunId(
            openRows.find((r) => r.status === 'running')?.run_id ?? null,
          )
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

  /** 轮询一个 run 到终态：立即首拉 + 2s 间隔；每周期拉 websearch 全量清单
   * 找本 run 行——行推进到终态（TERMINAL_STATUSES 含 failed）或行消失
   * （被删除/磁盘异常）即停表收卡片；查询失败同样收束——宁缺勿崩。 */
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
            // WebSearchRunSummary 与 RunStatus 的进度七字段同形，摘出即用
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

  // 挂载取数据集根：展示服务端生效值；is_default 时以 localStorage 存值
  // 预填输入（仅提示，非真相）。失败不阻塞表单。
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

  // 应用数据集根：POST 校验通过 → 更新生效展示 + 重拉数据集列表 + 存
  // localStorage；失败经 message 透出后端 detail，不变更状态。写的是闭环
  // 服务的同一 override，闭环/开放页同刻可见。
  const applyRoot = async () => {
    const value = rootInput.trim()
    if (!value || applyingRoot) return
    setApplyingRoot(true)
    try {
      const info = await setWebSearchDatasetRoot(value)
      message.success('数据集根已应用')
      setEffectiveRoot(info.root)
      localStorage.setItem(ROOT_LS_KEY, value)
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

  // 挂载双拉（数据集与历史两路独立容错）；历史里发现 running 行 →
  // 接管轮询（进程重启后页面重开也能恢复进行中视图）。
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

  // custom 模式（或 custom 下换数据集）拉影片清单；失败仅提示不阻塞表单。
  // cancelled 丢弃换数据集后的过期响应，防旧清单覆盖新清单。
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
    // 双保险（按钮已禁用）：单活跃 run + 三方互斥的最终裁决在后端，
    // 这里不重复校验
    if (activeRun !== null || closedBusyRunId !== null || openBusyRunId !== null) return
    const selection: MovieSelection =
      values.movieMode === 'custom'
        ? { mode: 'custom', ids: values.ids ?? [] }
        : { mode: values.movieMode }
    const req: StartWebSearchRunRequest = {
      dataset: values.dataset,
      movies: selection,
    }
    if (values.concurrency !== undefined && values.concurrency !== null) {
      req.concurrency = values.concurrency
    }
    if (values.search_provider) {
      req.policy = { search_provider: values.search_provider }
    }
    setSubmitting(true)
    try {
      const { run_id } = await startWebSearchRun(req)
      message.success(`已受理联网搜索评测 run ${run_id}`)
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
      // 409（三方互斥竞态——任一服务占用，detail 带占用 run_id）/400/404
      // 透出后端 detail
      message.error(err instanceof Error ? err.message : '起跑失败')
    } finally {
      setSubmitting(false)
    }
  }

  async function handleCancel() {
    if (activeRun === null) return
    try {
      const res = await cancelWebSearchRun(activeRun.run_id)
      if (res.ok) {
        // 受理语义：worker 不再提交新片、在途片跑完按部分口径收尾——
        // 不清轮询，status 推进到 cancelled 终态由轮询发现
        message.success('已请求取消（在途影片完成后按部分口径收尾）')
      } else {
        message.info('该 run 已结束，无需取消')
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '取消请求失败')
    }
  }

  /** 删除终态 run：磁盘产物 + 注册表一并清除；报告视图正展示该 run 时
   * 收起（悬空展示已删 run 会误导）；409/404 detail 经 message 透出，
   * 失败不刷新历史。报告收起走函数式 set——表格单元格 memo 下回调闭包
   * 可能持有陈旧 report，函数式读最新值。 */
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
    try {
      const data = await getWebSearchReport(runId)
      setReport({ runId, data })
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        // 终态落盘非原子的毫秒级窗口：提示重试，不崩页面
        message.warning('报告生成中，稍后重试')
      } else {
        message.error(err instanceof Error ? err.message : '报告加载失败')
      }
    }
  }

  const datasetOptions = datasets.map((d) => ({
    value: d.id,
    label: `${d.id}（交集 ${d.library_overlap}）`,
  }))

  /** 起跑禁用口径：closed/open/websearch 任一活跃（三方互斥的前端半边）。
   * 提示注明是哪个 run 占用——本页 run 优先，对端注明评测类型。 */
  const busyHint =
    activeRun !== null
      ? `已有进行中的联网搜索评测 run（${activeRun.run_id}），结束后才能再次起跑`
      : closedBusyRunId !== null
        ? `闭环评测 run（${closedBusyRunId}）进行中，与联网搜索评测互斥，结束后才能再次起跑`
        : openBusyRunId !== null
          ? `开放评测 run（${openBusyRunId}）进行中，与联网搜索评测互斥，结束后才能再次起跑`
          : null

  /** 操作列（组件内构造：需要 handleDelete 闭包）：仅终态行可删，运行行
   * 禁用（后端 409 是最终裁决，前端先挡更省一轮）。外层 span 拦截点击
   * 冒泡（antd v6 Trigger 替换子元素 onClick，不拦的话删除点击会连带
   * 触发行点击查看报告）。 */
  const actionColumns: TableProps<WebSearchRunSummary>['columns'] = [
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
            rules={[{ required: true, message: '请选择评测数据集' }]}>
            <Select
              aria-label="数据集"
              options={datasetOptions}
              placeholder="选择评测数据集"
              // 换数据集后旧选中影片不再属于新清单：清掉 custom 选择
              onChange={() => createForm.setFieldValue('ids', undefined)}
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
              rules={[{ required: true, message: '自定义影片集需至少选择一部影片' }]}>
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
          <Form.Item name="concurrency" label="并发度" initialValue={4}>
            <InputNumber aria-label="并发度" min={1} style={{ width: 160 }} />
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
      </Card>

      {activeRun !== null && (
        <Card
          title={`进行中：${activeRun.run_id}`}
          extra={
            <Space>
              <Button size="small" onClick={() => void openReport(activeRun.run_id)}>
                实时报告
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
        <Table<WebSearchRunSummary>
          rowKey="run_id"
          columns={[...columns, ...actionColumns]}
          dataSource={runs}
          loading={runsLoading}
          pagination={{ showTotal: (t) => `共 ${t} 条` }}
          onRow={(row) => ({
            onClick: () => void openReport(row.run_id),
            style: { cursor: 'pointer' },
          })}
        />
      </Card>

      {report !== null && (
        <Card
          title={`评测报告：${report.runId}${reportIsLive ? '（检索进行中…）' : ''}`}
          extra={
            <Space>
              <a href={websearchFileUrl(report.runId, 'report.md')}>下载 report.md</a>
              <a href={websearchFileUrl(report.runId, 'metrics.csv')}>下载 metrics.csv</a>
            </Space>
          }
        >
          <WebSearchReportBody data={report.data} />
        </Card>
      )}
    </div>
  )
}

/* ---------- 证据内容归属匹配 ----------
 * 报告层证据是全片共享池（producer 把全部检索命中做成一张 Evidence 表
 * 挂到每个产出，报告/原始层均无逐奖项证据字段），逐奖项归属只能在前端
 * 按归一文本探针完成：奖项名与证据描述两侧同归一（去空白+中文数字→阿
 * 拉伯），再做包含/同现判定。 */

/** 中文数字串 → 数值：十八→18、二十六→26、四十五→45、一百零五→105
 *（纯数字串直转；非法字符返回 null 保持原文）。 */
function zhNumToArabic(s: string): number | null {
  if (/^\d+$/.test(s)) return Number(s)
  const digits: Record<string, number> = {
    零: 0, 〇: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9,
  }
  const units: Record<string, number> = { 十: 10, 百: 100, 千: 1000 }
  let total = 0
  let current = 0
  let seen = false
  for (const ch of s) {
    if (ch in digits) {
      current = digits[ch]
      seen = true
    } else if (ch in units) {
      total += (current === 0 ? 1 : current) * units[ch]
      current = 0
      seen = true
    } else {
      return null
    }
  }
  return seen ? total + current : null
}

/** 匹配用归一：去全部空白 + 「第X届」的中文数字转阿拉伯（证据文本常写
 * 「第十八届」而奖项名是「第18届」）。 */
function normalizeForMatch(s: string): string {
  return s
    .replace(/\s+/g, '')
    .replace(/第([零〇一二两三四五六七八九十百千]+|\d+)届/g, (_m, g1: string) => {
      const v = zhNumToArabic(g1)
      return v === null ? `第${g1}届` : `第${v}届`
    })
}

/** 奖项 → 命中证据索引列表（内容归属）：T1 全名包含；T2 「第N届」与主
 * 办词干同现——「奥斯卡金像奖/奥斯卡奖」「英国电影学院奖/英国电影和电
 * 视艺术学院奖」等表述差异靠词干前缀（全长、去尾奖、4字、3字）兜住；
 * 无届次奖项退化为「主办词干+门类词」同现。有届次奖项必须带届次匹配
 * （跨届误配比漏配更糟：第63届提名行不该挂到第45届获奖上）。 */
function matchAwardEvidence(awardName: string, evidences: WebSearchEvidenceRow[]): number[] {
  const name = normalizeForMatch(awardName)
  const ordinalMatch = name.match(/^第(\d+)届(.*)$/)
  const ordinal = ordinalMatch !== null ? `第${ordinalMatch[1]}届` : null
  const rest = ordinalMatch !== null ? ordinalMatch[2] : name
  const orgMatch = rest.match(/^(.{1,14}?奖)/)
  const org = orgMatch !== null ? orgMatch[1] : null
  const category = org !== null ? rest.slice(org.length) : rest
  const base = org !== null ? org.replace(/奖$/, '') : null
  const stems = new Set<string>()
  if (base !== null && base.length >= 2) {
    stems.add(base)
    if (org !== null) stems.add(org)
    for (let len = base.length - 1; len >= 2; len--) stems.add(base.slice(0, len))
  }
  const hits: number[] = []
  evidences.forEach((e, idx) => {
    const text = normalizeForMatch(e.description)
    if (name.length >= 4 && text.includes(name)) {
      hits.push(idx)
      return
    }
    if (ordinal === null) {
      if (base !== null && category.length >= 3 && text.includes(base) && text.includes(category)) {
        hits.push(idx)
      }
      return
    }
    if (text.includes(ordinal)) {
      for (const stem of stems) {
        if (text.includes(stem)) {
          hits.push(idx)
          return
        }
      }
    }
  })
  return hits
}

/** 素材来源（库内词命中）→ 证据索引：词面直接包含，或 ≥2 个相邻二字窗
 * 同时命中（「小说改编」→「小说」「改编」都在；交叉窗「说改」天然不出
 * 现，不设额外门槛）。 */
function matchSourceEvidence(tagName: string, evidences: WebSearchEvidenceRow[]): number[] {
  const name = normalizeForMatch(tagName)
  if (name.length < 2) return []
  const bigrams = new Set<string>()
  for (let i = 0; i + 2 <= name.length; i++) bigrams.add(name.slice(i, i + 2))
  const hits: number[] = []
  evidences.forEach((e, idx) => {
    const text = normalizeForMatch(e.description)
    if (name.length >= 4 && text.includes(name)) {
      hits.push(idx)
      return
    }
    let overlapped = 0
    bigrams.forEach((g) => {
      if (text.includes(g)) overlapped += 1
    })
    if (overlapped >= 2) hits.push(idx)
  })
  return hits
}

/** 归属证据链接组：命中索引渲染为逐条链接（url 为 null 的证据纯文本）；
 * 空命中不再只给口径说明——直接展开该片全部共享证据（producer 本就把
 * 整张证据表挂到每个产出，全池即该产出可见的证据，内容匹配只是精选），
 * 杜绝「有奖项无证据」的观感。 */
function EvidenceLinks({ evidences, hits }: { evidences: WebSearchEvidenceRow[]; hits: number[] }) {
  if (evidences.length === 0) {
    return (
      <div style={{ paddingLeft: 12 }}>
        <Typography.Text type="secondary">该片无检索证据</Typography.Text>
      </div>
    )
  }
  const indices = hits.length > 0 ? hits : evidences.map((_, idx) => idx)
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 4, paddingLeft: 12 }}>
      {hits.length === 0 && (
        <Typography.Text type="secondary">
          未在该片检索证据文本中直接提及，以下为该片共享检索证据：
        </Typography.Text>
      )}
      {indices.map((idx) => {
        const e = evidences[idx]
        return (
          <div key={`evidence-${idx}`} style={{ wordBreak: 'break-all' }}>
            {e.url !== null ? (
              <a href={e.url} target="_blank" rel="noopener noreferrer">
                {e.description}
              </a>
            ) : (
              e.description
            )}
          </div>
        )
      })}
    </div>
  )
}

/** 报告表行展开：逐产出项内容归属列举——奖项N + 该奖项命中的检索证据
 *（可多条链接；未命中项展开该片全部共享证据）→ 素材来源N + 命中证据
 * → 其余未归属共享证据兜底展示（与生成任务的词条-证据同款结构；报告
 * 层不显示产出/置信度汇总口径）。 */
function WebSearchMovieDetail({ row }: { row: WebSearchEvalReport['movies'][number] }) {
  const awardHits = row.awards.map((a) => matchAwardEvidence(a.name, row.evidence))
  const sourceHits = row.sources.map((s) => matchSourceEvidence(s.tag_name, row.evidence))
  const attributed = new Set<number>()
  awardHits.forEach((hits) => hits.forEach((idx) => attributed.add(idx)))
  sourceHits.forEach((hits) => hits.forEach((idx) => attributed.add(idx)))
  const hasUnmatched =
    awardHits.some((hits) => hits.length === 0) || sourceHits.some((hits) => hits.length === 0)
  // 有未命中项时其块内已展开全池证据，剩余共享证据不再重复列举
  const remainder = hasUnmatched
    ? []
    : row.evidence.map((_, idx) => idx).filter((idx) => !attributed.has(idx))
  if (row.awards.length === 0 && row.sources.length === 0 && row.evidence.length === 0) {
    return <Typography.Text type="secondary">—</Typography.Text>
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      {row.awards.map((a, i) => (
        <div key={`${row.tt}-award-${i}`} data-testid={`websearch-movie-unit-${i + 1}`}>
          <Typography.Text strong>{a.name}</Typography.Text>
          <EvidenceLinks evidences={row.evidence} hits={awardHits[i]} />
        </div>
      ))}
      {row.sources.map((s, i) => (
        <div key={`${row.tt}-source-${i}`} data-testid={`websearch-movie-source-${i + 1}`}>
          <Typography.Text strong>{s.tag_name}</Typography.Text>
          <Typography.Text type="secondary">（素材来源）</Typography.Text>
          <EvidenceLinks evidences={row.evidence} hits={sourceHits[i]} />
        </div>
      ))}
      {remainder.length > 0 && (
        <div key={`${row.tt}-evidence-rest`}>
          <Typography.Text type="secondary">其他检索证据（全片共享）</Typography.Text>
          <EvidenceLinks evidences={row.evidence} hits={remainder} />
        </div>
      )}
    </div>
  )
}

/** 报告卡内联视图：统计型报告（无评审链路），汇总 + 口径 + 逐片明细 +
 * 失败片 + banner 警示，全在一张卡片内。 */
function WebSearchReportBody({ data }: { data: WebSearchEvalReport }) {
  const { summary, calibre } = data
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {data.banner.length > 0 && (
        <Alert
          type="warning"
          showIcon
          message="报告口径提示"
          description={
            <ul style={{ margin: 0, paddingLeft: 20 }}>
              {data.banner.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          }
        />
      )}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 24 }}>
        <Typography.Text>
          奖项新词 <b>{summary.awards}</b> · 素材来源 <b>{summary.sources}</b>
        </Typography.Text>
        <Typography.Text>
          新词占比 <b>{metricText(summary.new_ratio)}</b> · 有检索资料占比{' '}
          <b>{metricText(summary.confidence_with_hits)}</b>
        </Typography.Text>
        <Typography.Text type="secondary">
          {`样本 ${data.sample_accounting.ok}/${data.sample_accounting.total} 成功、${data.sample_accounting.failed} 失败 · LLM ${calibre.llm_model} · 检索 ${calibre.search_provider ?? '—'} · 库 ${calibre.library_version ?? '—'} · 提示词 ${calibre.prompt_version ?? '—'}`}
        </Typography.Text>
      </div>
      <Table<WebSearchEvalReport['movies'][number]>
        rowKey="tt"
        size="small"
        pagination={false}
        dataSource={data.movies}
        expandable={{
          expandedRowRender: (r) => <WebSearchMovieDetail row={r} />,
        }}
        columns={[
          { title: '影片', dataIndex: 'tt' },
          { title: '标题', dataIndex: 'title' },
          { title: '奖项数', render: (_, r) => String(r.awards.length) },
          { title: '来源数', render: (_, r) => String(r.sources.length) },
          { title: '证据数', render: (_, r) => String(r.evidence.length) },
          { title: '耗时(ms)', dataIndex: 'elapsed_ms' },
        ]}
      />
      {data.failed_movies.length > 0 && (
        <Alert
          type="error"
          showIcon
          message={`失败影片 ${data.failed_movies.length} 部`}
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
