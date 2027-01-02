// 内容打标页（单影片任务列表与行内展开详情一体化）：
// - 围绕「任务即影片」设计，默认折叠仅展示任务列表；
// - 点击任意任务行向下展开任务详情（统一双 Tab：标签展示 | 审计）；
// - 创建任务弹窗：单选影片，自动复用内容管理的数据集根配置，无需手动输入数据集根；
//   open/closed 共用「内容级 Top-N / 打标粒度」两字段（target_scopes 恒发、
//   max_tags 选填），闭环默认且粒度可跟随所选目录锁定；open 仍只留两个业务
//   特性开关，合批/并发度等内部执行参数走服务端默认值；
//   websearch 模式只选联网目录（dir_online，不选 = 全部），检索工具与策略
//   由后端按默认值决定（前端不提交 search_tools）。
import {
  Alert,
  Button,
  Checkbox,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Radio,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
  message,
} from 'antd'
import type { TableProps } from 'antd'
import { useCallback, useEffect, useRef, useState } from 'react'
import { listAssets, type DatasetAsset } from '../../api/dataset'
import { fetchTagDirectoryOptions, type TagDirectoryOption } from '../../api/directoryOptions'
import type { DirType } from '../../api/catalog'
import {
  ALL_TAG_TARGET_SCOPES,
  TAG_TARGET_SCOPE_OPTIONS,
  cancelGenerationRun,
  deleteGenerationRun,
  getRun,
  getRunResults,
  listRuns,
  startGenerationRun,
  type GenerationPolicyPayload,
  type GenerationRunCreatePayload,
  type GenerationRunDetail,
  type GenerationRunMeta,
  type GenerationRunResult,
  type TagTargetScope,
} from '../../api/generationRuns'
import { formatDuration, formatTime } from '../../api/time'
import OpenRequestProgress from '../../components/OpenRequestProgress'
import TaskAuditPanel from '../../components/TaskAuditPanel'
import TaskTagResults from '../../components/TaskTagResults'
import { ORIGIN_COLORS, ORIGIN_LABELS } from '../../shared/labels'

const NOWRAP_CELL = { className: 'ui-nowrap' }

const POLL_INTERVAL_MS = 2000

const RUN_STATUS_LABELS: Record<string, string> = {
  running: '执行中',
  succeeded: '已成功',
  failed: '已失败',
  interrupted: '中断',
  cancelled: '已取消',
}

const RUN_STATUS_COLORS: Record<string, string> = {
  running: 'orange',
  succeeded: 'green',
  failed: 'red',
  interrupted: 'default',
}

/** 创建表单值：max_tags（内容级 Top-N）与 target_scopes（打标粒度）两模式
 * 共用；open 模式另收集两个业务特性开关，合批/并发度等内部执行参数不进
 * 表单，载荷缺省交由服务端默认值；websearch 模式的 dir_ids 只含联网目录
 * （不选 = 全部）。inner_concurrency 为 closed 片内并发（锚点池 +
 * confidence 标签池共用旋钮，2027-01 全并行拍板——每次起跑可配）。 */
interface CreateFormValues {
  asset_id: string
  mode: string
  dir_ids?: string[]
  target_scopes?: TagTargetScope[]
  catalog_hits_consume_quota?: boolean
  max_tags?: number
  min_confidence?: number
  web_memes_enabled?: boolean
  film_references_enabled?: boolean
  inner_concurrency?: number
}

const TITLE_ONLY_MODE = 'websearch'

function assetOptionLabel(a: DatasetAsset): string {
  return `${a.title}（${a.asset_id}）`
}

/** 联网目录取值集合：websearch 模式的目录选择范围（选项、修剪与提交共用）。 */
function onlineDirValueSet(choices: { value: string; dir_type: DirType | null }[]): Set<string> {
  return new Set(choices.filter((opt) => opt.dir_type === 'dir_online').map((opt) => opt.value))
}

function resolveRunAssetId(run: GenerationRunMeta): string | null {
  if (run.asset_id) return run.asset_id
  if (Array.isArray(run.assets) && run.assets.length > 0) return run.assets[0]
  return null
}

function resolveRunMovieTitle(run: GenerationRunMeta): string {
  const assetId = resolveRunAssetId(run)
  if (run.asset_name) return run.asset_name
  if (assetId && run.asset_names?.[assetId]) return run.asset_names[assetId]
  return assetId ?? run.run_id
}

function resolveRunElapsedMs(run: GenerationRunMeta, detail?: GenerationRunDetail | null): number | null {
  if (detail?.elapsed_ms != null) return detail.elapsed_ms
  if (run.elapsed_ms != null) return run.elapsed_ms
  if (run.mode !== 'open' && detail?.progress?.length) {
    const sum = detail.progress.reduce((acc, row) => acc + (row.elapsed_ms ?? 0), 0)
    if (sum > 0) return sum
  }
  const started = detail?.started_at ?? run.started_at
  const finished = detail?.finished_at ?? run.finished_at
  if (started && finished) {
    const diff = Date.parse(finished) - Date.parse(started)
    if (!Number.isNaN(diff) && diff >= 0) return diff
  }
  return null
}

/** 下方全宽任务详情工作区：统一两个 Tab（标签展示 | 审计），运行中 2s 自动轮询。 */
function RunDetailWorkspace({ run }: { run: GenerationRunMeta }) {
  const runId = run.run_id
  const [detail, setDetail] = useState<GenerationRunDetail | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [results, setResults] = useState<GenerationRunResult[]>([])
  const [resultsError, setResultsError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setInterval> | null = null
    const stop = () => {
      if (timer !== null) {
        clearInterval(timer)
        timer = null
      }
    }
    async function load() {
      try {
        const resultsRes = getRunResults(runId).then(
          (value) => ({ ok: true as const, value }),
          (error: unknown) => ({ ok: false as const, error }),
        )
        const [nextDetail, nextResults] = await Promise.all([getRun(runId), resultsRes])
        if (cancelled) return
        setDetail(nextDetail)
        setLoadError(null)
        if (nextResults.ok) {
          setResults(nextResults.value)
          setResultsError(null)
        } else {
          setResults([])
          setResultsError(
            nextResults.error instanceof Error ? nextResults.error.message : '结果加载失败',
          )
        }
        if (nextDetail.status === 'running') {
          if (timer === null) timer = setInterval(() => void load(), POLL_INTERVAL_MS)
        } else {
          stop()
        }
      } catch (err) {
        if (cancelled) return
        stop()
        setLoadError(err instanceof Error ? err.message : '任务详情加载失败')
      }
    }
    void load()
    return () => {
      cancelled = true
      stop()
    }
  }, [runId])

  if (loadError !== null && detail === null) {
    return <Alert type="error" showIcon title="任务详情加载失败" description={loadError} />
  }
  if (detail === null) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', padding: '48px 0' }}>
        <Spin />
      </div>
    )
  }

  const elapsedMs = resolveRunElapsedMs(run, detail)

  const closedDirectoryPaths: Record<string, string> = {}
  if (detail.closed_audit) {
    for (const audit of Object.values(detail.closed_audit)) {
      if (audit.directory_paths) {
        Object.assign(closedDirectoryPaths, audit.directory_paths)
      }
    }
  }

  const metaItems = [
    { label: '生成模型', value: detail.model_version ?? '暂无' },
    { label: '生成提示词', value: detail.prompt_version ?? '暂无' },
    { label: '耗时', value: formatDuration(elapsedMs) },
    ...(detail.mode === 'closed' && detail.closed_inner_concurrency != null
      ? [
          {
            label: '片内并发',
            value: `${detail.closed_inner_concurrency}`,
          },
        ]
      : []),
    ...(detail.audit
      ? [
          {
            label: 'Judge 模型',
            value: Object.values(detail.audit)[0]?.judge_model ?? '暂无',
          },
        ]
      : []),
  ]

  return (
    <>
      <dl className="ui-task-meta">
        {metaItems.map((item) => (
          <div key={item.label} className="ui-meta-pair">
            <dt className="ui-meta-key">{item.label}</dt>
            <dd className="ui-meta-val ui-num">{item.value}</dd>
          </div>
        ))}
      </dl>

      {detail.status === 'running' && (
        <div style={{ marginBottom: 12 }}>
          <Space>
            <span>已完成 {detail.done ?? 0} / {detail.total ?? '—'}，失败 {detail.failed ?? 0}</span>
            <Button danger size="small" onClick={async () => {
              try {
                const { ok } = await cancelGenerationRun(runId)
                message.info(ok ? '正在取消，正在中断当前请求' : '任务已结束或正在取消')
              } catch (err) {
                message.error(err instanceof Error ? err.message : '取消失败')
              }
            }}>取消任务</Button>
          </Space>
          <OpenRequestProgress value={detail.request_progress} />
        </div>
      )}

      {(detail.error || detail.import_error) && (
        <Alert
          type="error"
          showIcon
          title={detail.error ?? '任务执行异常'}
          description={detail.import_error ? `入库：${detail.import_error}` : undefined}
        />
      )}

      {resultsError !== null && (
        <Alert type="warning" showIcon title="生成结果加载失败" description={resultsError} />
      )}

      <Tabs
        items={[
          {
            key: 'tags',
            label: '标签展示',
            children: (
              <TaskTagResults
                mode={detail.mode}
                results={results}
                openAudits={detail.audit}
                directoryPaths={closedDirectoryPaths}
                sceneText={detail.scene_text}
              />
            ),
          },
          {
            key: 'audit',
            label: '审计',
            children: <TaskAuditPanel detail={detail} results={results} />,
          },
        ]}
      />
    </>
  )
}

export default function GenerationTasks() {
  const [runs, setRuns] = useState<GenerationRunMeta[]>([])
  const [expandedRunId, setExpandedRunId] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [status, setStatus] = useState<string | undefined>()
  const [mode, setMode] = useState<string | undefined>()
  const [keyword, setKeyword] = useState('')
  const [reloadTick, setReloadTick] = useState(0)

  const [createOpen, setCreateOpen] = useState(false)
  const [assets, setAssets] = useState<DatasetAsset[]>([])
  const [assetsLoading, setAssetsLoading] = useState(false)
  const [directoryChoices, setDirectoryChoices] = useState<TagDirectoryOption[]>([])
  const [directoriesLoading, setDirectoriesLoading] = useState(false)
  const [creating, setCreating] = useState(false)
  const [createForm] = Form.useForm<CreateFormValues>()
  const createMode = Form.useWatch('mode', createForm) ?? 'closed'
  // 打标粒度是否被「跟随所选目录」锁定（拍板 6，仅闭环）
  const [scopeLocked, setScopeLocked] = useState(false)
  // 锁定前记住的自由勾选值：解锁（清空目录/离开闭环）时恢复原选择
  const freeScopesRef = useRef<TagTargetScope[] | null>(null)

  const loadRuns = useCallback(async () => {
    setLoading(true)
    try {
      const rows = await listRuns()
      setRuns(rows)
      setLoadError(null)
      return rows
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : '生成任务列表加载失败')
      return []
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setInterval> | null = null
    const stop = () => {
      if (timer !== null) {
        clearInterval(timer)
        timer = null
      }
    }
    async function tick() {
      const rows = await loadRuns()
      if (cancelled) return
      if (rows.some((row) => row.status === 'running')) {
        if (timer === null) timer = setInterval(() => void tick(), POLL_INTERVAL_MS)
      } else {
        stop()
      }
    }
    void tick()
    return () => {
      cancelled = true
      stop()
    }
  }, [loadRuns, reloadTick])

  function openCreate() {
    createForm.resetFields()
    // 重置粒度锁定状态：上一次弹窗的锁定残留不得带进新表单
    freeScopesRef.current = null
    setScopeLocked(false)
    setAssetsLoading(true)
    listAssets()
      .then((rows) => setAssets(rows))
      .catch((err) => message.error(err instanceof Error ? err.message : '影片列表加载失败'))
      .finally(() => setAssetsLoading(false))
    setCreateOpen(true)
    void loadDirectories()
  }

  async function loadDirectories() {
    setDirectoryChoices([])
    setDirectoriesLoading(true)
    try {
      setDirectoryChoices(await fetchTagDirectoryOptions())
    } catch (err) {
      message.error(err instanceof Error ? err.message : '标签目录加载失败')
    } finally {
      setDirectoriesLoading(false)
    }
  }

  /** 切到联网模式时修剪目录选择为联网目录：开放/闭环所选的静态目录不带入，
   * 下拉显示与提交载荷保持一致。 */
  function pruneDirIdsToOnline() {
    const current = createForm.getFieldValue('dir_ids')
    if (!Array.isArray(current)) return
    const onlineValues = onlineDirValueSet(directoryChoices)
    const pruned = current.filter((id) => onlineValues.has(id))
    if (pruned.length !== current.length) {
      createForm.setFieldValue('dir_ids', pruned)
    }
  }

  /** 切到闭环（固定值分类）模式时目录只保留第一个：分类任务限定单目录，
   * maxCount 只拦新增、不裁已有选择，这里兜底修剪。 */
  function pruneDirIdsToOne() {
    const current = createForm.getFieldValue('dir_ids')
    if (Array.isArray(current) && current.length > 1) {
      createForm.setFieldValue('dir_ids', current.slice(0, 1))
    }
  }

  /** 解除粒度锁定并恢复锁定前记住的自由勾选值（拍板 6）。 */
  function unlockScope() {
    if (freeScopesRef.current !== null) {
      createForm.setFieldValue('target_scopes', freeScopesRef.current)
      freeScopesRef.current = null
    }
    setScopeLocked(false)
  }

  /** 粒度跟随目录（拍板 6）：仅闭环生效——恰选 1 个已声明 applicable_scope
   * 的目录时，把打标粒度锁定为该目录粒度并禁用勾选（extra 标注「跟随所选
   * 目录」），锁定前的自由勾选值记入 ref；清空/改多目录或离开闭环时解锁
   * 恢复。目录未声明粒度不联动。 */
  function syncScopeLock() {
    const mode = createForm.getFieldValue('mode')
    const dirIds: string[] = createForm.getFieldValue('dir_ids') ?? []
    const selected =
      mode === 'closed' && dirIds.length === 1
        ? directoryChoices.find((opt) => opt.value === dirIds[0])
        : undefined
    const scope = ALL_TAG_TARGET_SCOPES.find((s) => s === selected?.applicable_scope)
    if (scope) {
      // 锁定中换选另一目录不覆盖最初自由值：解锁时仍恢复最初的选择
      if (freeScopesRef.current === null) {
        const current = createForm.getFieldValue('target_scopes') as TagTargetScope[] | undefined
        freeScopesRef.current = current?.length ? current : ['content']
      }
      createForm.setFieldValue('target_scopes', [scope])
      setScopeLocked(true)
    } else {
      unlockScope()
    }
  }

  async function handleCreateSubmit() {
    let values: CreateFormValues
    try {
      values = await createForm.validateFields()
    } catch {
      return
    }
    const policy: GenerationPolicyPayload = {}
    if (values.mode === TITLE_ONLY_MODE) {
      // 联网模式载荷只带 dir_ids（仅联网目录；跨模式残留的选择在此兜底过滤）：
      // 不携带 min_confidence/max_tags，检索工具与策略由后端按默认值决定。
      const onlineValues = onlineDirValueSet(directoryChoices)
      const onlineIds = (values.dir_ids ?? []).filter((id) => onlineValues.has(id))
      if (onlineIds.length > 0) policy.dir_ids = onlineIds
    } else {
      // open/closed 口径统一：max_tags（内容级 Top-N）两模式均收集（defined
      // 时发，开放侧由后端按粒度派生 per_dir）；min_confidence 按表单值收集；
      // target_scopes 两模式恒发（默认 ['content']）；dir_ids 全目录可选
      // （不选 = 全库）；闭环分类任务限定单目录（兜底裁剪）。
      if (values.max_tags !== undefined) policy.max_tags = values.max_tags
      if (values.min_confidence !== undefined) policy.min_confidence = values.min_confidence
      if (values.dir_ids?.length) {
        // 闭环（固定值分类）任务限定只能选择一个标签目录
        policy.dir_ids = values.mode === 'closed' ? values.dir_ids.slice(0, 1) : values.dir_ids
      }
      if (values.target_scopes?.length) {
        policy.target_scopes = values.target_scopes
      }
      if (values.mode === 'open' && values.catalog_hits_consume_quota === false) {
        policy.catalog_hits_consume_quota = false
      }
    }
    const payload: GenerationRunCreatePayload = {
      assets: [values.asset_id],
      mode: values.mode,
      ...(Object.keys(policy).length > 0 ? { policy } : {}),
      // open 模式只透出对外配置：热梗开关恒带（切模式晚挂载时 store 可能缺
      // initialValue，兜底 ?? false 与开关显示态一致），开启时 provider 隐式补
      // bocha（后端 _merge_policy 422 守卫「开启网络热梗搜索时请选择搜索引擎」）；
      // 合批 generation_batch 与并发度缺省走服务端默认值，前端不再提交。
      ...(values.mode === 'open'
        ? {
            web_memes_enabled: values.web_memes_enabled ?? false,
            ...(values.web_memes_enabled ? { web_memes_provider: 'bocha' as const } : {}),
            ...(values.film_references_enabled ? { film_references_enabled: true } : {}),
          }
        : {}),
      // closed 片内并发（2027-01 全并行拍板）：锚点池 + confidence 标签池
      // 共用旋钮，表单显式值才携带（undefined = 服务端回落 settings）
      ...(values.mode === 'closed' && values.inner_concurrency !== undefined
        ? { inner_concurrency: values.inner_concurrency }
        : {}),
    }
    setCreating(true)
    try {
      const res = await startGenerationRun(payload)
      message.success(
        `已创建打标任务 ${res.run_id}（${RUN_STATUS_LABELS[res.status] ?? res.status}）`,
      )
      setExpandedRunId(res.run_id)
      setCreateOpen(false)
      setReloadTick((n) => n + 1)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '创建打标任务失败')
    } finally {
      setCreating(false)
    }
  }

  /** 删除任务（终态可删）：run 目录连同磁盘产物一并移除；展开中的详情行同步收起。 */
  async function handleDelete(runId: string) {
    try {
      await deleteGenerationRun(runId)
      message.success(`已删除任务 ${runId}`)
      if (expandedRunId === runId) setExpandedRunId(null)
      setReloadTick((n) => n + 1)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '删除失败')
    }
  }

  const normalizedKw = keyword.trim().toLowerCase()
  const filteredRuns = runs.filter((row) => {
    if (status !== undefined && row.status !== status) return false
    if (mode !== undefined && row.mode !== mode) return false
    if (normalizedKw) {
      const title = resolveRunMovieTitle(row).toLowerCase()
      const assetId = (resolveRunAssetId(row) ?? '').toLowerCase()
      const runId = row.run_id.toLowerCase()
      return title.includes(normalizedKw) || assetId.includes(normalizedKw) || runId.includes(normalizedKw)
    }
    return true
  })

  const expandedRowKeys =
    expandedRunId !== null && filteredRuns.some((r) => r.run_id === expandedRunId)
      ? [expandedRunId]
      : []

  const columns: TableProps<GenerationRunMeta>['columns'] = [
    {
      title: 'Run ID',
      dataIndex: 'run_id',
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (v: string) => (
        <span className="ui-table-text ui-mono" title={v} style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
          {v}
        </span>
      ),
    },
    {
      title: '影片名称',
      key: 'movie',
      onHeaderCell: () => NOWRAP_CELL,
      render: (_, run) => {
        const title = resolveRunMovieTitle(run)
        return (
          <Typography.Text strong className="ui-table-text" title={title}>
            {title}
          </Typography.Text>
        )
      },
    },
    {
      title: '产出标签数',
      key: 'produced',
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (_, run) => (
        <span className="ui-num">{run.produced != null ? `${run.produced} 条` : '—'}</span>
      ),
    },
    {
      title: '任务模式',
      dataIndex: 'mode',
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (v: string) => (
        <Tag color={ORIGIN_COLORS[v] ?? 'default'} style={{ marginInlineEnd: 0 }}>
          {ORIGIN_LABELS[v] ?? v}
        </Tag>
      ),
    },
    {
      title: '当前状态',
      dataIndex: 'status',
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (v: string) => (
        <Space size={6}>
          {v === 'running' && <span className="ui-live-dot" />}
          <Tag color={RUN_STATUS_COLORS[v] ?? 'default'} style={{ marginInlineEnd: 0 }}>
            {RUN_STATUS_LABELS[v] ?? v}
          </Tag>
        </Space>
      ),
    },
    {
      title: '开始时间',
      dataIndex: 'started_at',
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (v: string | null | undefined) => (
        <span className="ui-num ui-nowrap">{formatTime(v ?? null)}</span>
      ),
    },
    {
      title: '结束时间',
      dataIndex: 'finished_at',
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (v: string | null | undefined) => (
        <span className="ui-num ui-nowrap">{formatTime(v ?? null)}</span>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 76,
      onHeaderCell: () => NOWRAP_CELL,
      // 仅终态可删（running 先取消）；外层 span 拦截冒泡防误触发行展开（同闭环页款式）
      render: (_, run) => {
        const deletable = run.status !== 'running'
        return (
          <span onClick={(e) => e.stopPropagation()}>
            <Popconfirm
              title="删除该任务及其磁盘产物？"
              description="磁盘目录一并移除，不可恢复"
              okText="确定"
              cancelText="取消"
              disabled={!deletable}
              onConfirm={() => void handleDelete(run.run_id)}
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

  return (
    <div className="ui-page">
      {loadError !== null && (
        <Alert type="error" showIcon title="生成任务列表加载失败" description={loadError} />
      )}

      <section className="ui-surface" aria-label="生成任务列表">
        <div className="ui-toolbar" style={{ marginBottom: 14 }}>
          <div className="ui-toolbar-group">
            <Input
              aria-label="影片筛选"
              placeholder="搜索片名 / 资产 ID / Run ID"
              allowClear
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              style={{ width: 220 }}
            />
            <Select
              aria-label="状态筛选"
              value={status}
              onChange={(v) => setStatus(v)}
              options={Object.entries(RUN_STATUS_LABELS).map(([value, label]) => ({
                value,
                label,
              }))}
              allowClear
              placeholder="全部状态"
              style={{ width: 124 }}
            />
            <Select
              aria-label="模式筛选"
              value={mode}
              onChange={(v) => setMode(v)}
              options={Object.entries(ORIGIN_LABELS).map(([value, label]) => ({
                value,
                label,
              }))}
              allowClear
              placeholder="全部模式"
              style={{ width: 124 }}
            />
            <span className="ui-count-pill">{`${filteredRuns.length} 条任务`}</span>
          </div>
          <div className="ui-toolbar-group">
            <Button type="primary" onClick={openCreate}>
              创建任务
            </Button>
          </div>
        </div>

        <Table<GenerationRunMeta>
          className="ui-task-table ui-compact-list"
          rowKey="run_id"
          size="small"
          tableLayout="auto"
          columns={columns}
          dataSource={filteredRuns}
          loading={loading && runs.length === 0}
          rowClassName={(r) => (r.run_id === expandedRunId ? 'ui-row-active' : '')}
          pagination={
            filteredRuns.length > 10
              ? { pageSize: 10, showTotal: (t) => `共 ${t} 条`, showSizeChanger: false }
              : false
          }
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无匹配任务" /> }}
          onRow={() => ({
            style: { cursor: 'pointer' },
          })}
          expandable={{
            showExpandColumn: false,
            expandedRowClassName: 'ui-task-expanded-row',
            expandedRowKeys,
            expandRowByClick: true,
            onExpand: (expanded, record) => {
              setExpandedRunId(expanded ? record.run_id : null)
            },
            expandedRowRender: (record) => (
              <section className="ui-expanded-detail" aria-label="任务详情">
                <RunDetailWorkspace key={record.run_id} run={record} />
              </section>
            ),
          }}
        />
      </section>

      <Modal
        title="创建打标任务"
        open={createOpen}
        width={600}
        okText="创建"
        cancelText="取消"
        confirmLoading={creating}
        onOk={() => void handleCreateSubmit()}
        onCancel={() => setCreateOpen(false)}
      >
        <Form form={createForm} layout="vertical" style={{ marginTop: 8 }}>
          <Form.Item
            name="asset_id"
            label="选择影片"
            rules={[{ required: true, message: '请选择一部要打标的影片' }]}
          >
            <Select
              aria-label="选择影片"
              loading={assetsLoading}
              showSearch
              filterOption={(input, option) =>
                String(option?.label ?? '')
                  .toLowerCase()
                  .includes(input.trim().toLowerCase())
              }
              options={assets.map((a) => ({ value: a.asset_id, label: assetOptionLabel(a) }))}
              placeholder="搜索并选择一部影片"
            />
          </Form.Item>
          <Form.Item name="mode" label="模式" initialValue="closed">
            <Radio.Group
              options={Object.entries(ORIGIN_LABELS).map(([value, label]) => ({
                value,
                label,
              }))}
              onChange={(e) => {
                // 切到联网模式时修剪目录选择（非联网目录不带入，载荷与下拉一致）
                if (e.target.value === TITLE_ONLY_MODE) pruneDirIdsToOnline()
                // 切到闭环模式时目录只留第一个（分类任务限定单目录）
                if (e.target.value === 'closed') pruneDirIdsToOne()
                // 粒度跟随目录只对闭环生效：进入闭环按当前目录重算锁定，离开闭环解锁恢复
                syncScopeLock()
              }}
            />
          </Form.Item>
          {createMode === TITLE_ONLY_MODE ? (
            <Form.Item name="dir_ids" label="标签目录">
              <Select
                mode="multiple"
                allowClear
                loading={directoriesLoading}
                showSearch={{ optionFilterProp: 'label' }}
                options={directoryChoices.filter((opt) => opt.dir_type === 'dir_online')}
                placeholder="默认全部联网目录，选择目录时包含其子目录"
              />
            </Form.Item>
          ) : (
            <>
              <Form.Item name="dir_ids" label="标签目录">
                <Select
                  mode="multiple"
                  allowClear
                  maxCount={createMode === 'closed' ? 1 : undefined}
                  loading={directoriesLoading}
                  showSearch={{ optionFilterProp: 'label' }}
                  options={directoryChoices}
                  placeholder={
                    createMode === 'closed'
                      ? '默认全库；分类任务只能选择一个标签目录'
                      : '默认全库，选择目录时包含其子目录'
                  }
                  onChange={() => {
                    // 拍板 6：目录变化即按当前模式与所选目录重算粒度锁定
                    //（闭环恰选 1 个已声明粒度的目录 → 锁定；清空/改多 → 解锁恢复）
                    syncScopeLock()
                  }}
                />
              </Form.Item>
              <Form.Item
                name="target_scopes"
                label="打标粒度"
                initialValue={['content']}
                rules={[{ type: 'array', required: true, min: 1, message: '请至少选择一种标签粒度' }]}
                extra={scopeLocked ? '跟随所选目录' : undefined}
              >
                <Checkbox.Group options={TAG_TARGET_SCOPE_OPTIONS} disabled={scopeLocked} />
              </Form.Item>
              <div className="ui-form-grid">
                <Form.Item name="max_tags" label="内容级 Top-N" extra="场景/角色每挂载点最多 2">
                  <InputNumber min={1} placeholder="默认 10" style={{ width: '100%' }} />
                </Form.Item>
                <Form.Item name="min_confidence" label="最低置信度">
                  <InputNumber
                    min={0}
                    max={1}
                    step={0.1}
                    placeholder="默认 0.7"
                    style={{ width: '100%' }}
                  />
                </Form.Item>
                {createMode === 'closed' && (
                  <Form.Item
                    name="inner_concurrency"
                    label="片内并发"
                    tooltip="单片打标并行度：打分锚点与置信度标签共用此并发数（线程池大小）；留空用服务端默认 4"
                  >
                    <InputNumber
                      min={1}
                      precision={0}
                      placeholder="默认 4"
                      style={{ width: '100%' }}
                    />
                  </Form.Item>
                )}
                {createMode === 'open' && (
                  <Form.Item
                    name="web_memes_enabled"
                    label="开启网络热梗搜索"
                    initialValue={false}
                    getValueProps={(value: boolean | undefined) => ({ checked: value ?? false })}
                  >
                    <Switch aria-label="开启网络热梗搜索" />
                  </Form.Item>
                )}
                {createMode === 'open' && (
                  <Form.Item
                    name="film_references_enabled"
                    label="开启相似影片参考"
                    getValueProps={(value: boolean | undefined) => ({ checked: value ?? false })}
                  >
                    <Switch aria-label="开启相似影片参考" />
                  </Form.Item>
                )}
                {createMode === 'open' && (
                  <Form.Item
                    name="catalog_hits_consume_quota"
                    label="命中库词占用配额"
                    initialValue={true}
                    getValueProps={(value: boolean | undefined) => ({ checked: value ?? true })}
                    tooltip="关闭后，命中的库内标签仍正常展示，但不占用每目录及总输出配额，避免挤压新词输出"
                  >
                    <Switch aria-label="命中库词占用配额" />
                  </Form.Item>
                )}
              </div>
            </>
          )}
        </Form>
      </Modal>
    </div>
  )
}
