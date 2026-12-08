// 内容打标页（主从分栏工作台）：
// - 左侧任务流列表：状态/模式即时筛选，展示每条 run 的 ID、模式、状态、进度与时间；
// - 右侧专属任务工作区：完整呈现选中 run 的元信息条、错误信息、逐片标签结果、执行进度与生产审计，
//   彻底告别表内行展开套娃；
// - 顶部「创建任务」弹窗：参数分区清晰、支持闭环/开放/联网搜索三模式。
import {
  Alert,
  Button,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Progress,
  Radio,
  Select,
  Space,
  Spin,
  Table,
  Tabs,
  Tag,
  message,
} from 'antd'
import { useCallback, useEffect, useState } from 'react'
import { fetchTagDirectoryOptions } from '../../api/directoryOptions'
import {
  getRun,
  getRunResults,
  listRuns,
  startGenerationRun,
  type GenerationRunCreatePayload,
  type GenerationRunDetail,
  type GenerationRunMeta,
  type GenerationRunResult,
  type GenerationPolicyPayload,
} from '../../api/generationRuns'
import { getDatasetRoot, listAssets, type DatasetAsset } from '../../api/dataset'
import { formatDuration, formatTime } from '../../api/time'
import OpenGenerationBatchFields, {
  openGenerationBatchOverride,
  useOpenGenerationBatchDefaults,
  type OpenGenerationBatchDraft,
} from '../../components/OpenGenerationBatchFields'
import OpenGenerationTaskReport from '../../components/OpenGenerationTaskReport'
import TaskTagResults from '../../components/TaskTagResults'
import PageHeader from '../../components/ui/PageHeader'
import {
  ORIGIN_COLORS,
  ORIGIN_LABELS,
  SEARCH_PROVIDER_FALLBACK,
  SEARCH_PROVIDER_LABELS,
} from '../../shared/labels'

const POLL_INTERVAL_MS = 2000

const RUN_STATUS_LABELS: Record<string, string> = {
  running: '执行中',
  succeeded: '已成功',
  failed: '已失败',
  interrupted: '中断',
}

const RUN_STATUS_COLORS: Record<string, string> = {
  running: 'orange',
  succeeded: 'green',
  failed: 'red',
  interrupted: 'default',
}

const ROOT_LS_KEY = 'generation-dataset-root'

interface CreateFormValues {
  dataset_root: string
  asset_ids?: string[]
  mode: string
  dir_ids?: string[]
  max_tags?: number
  min_confidence?: number
  search_provider?: string
  generation_batch?: OpenGenerationBatchDraft
  web_memes_enabled?: boolean
}

const TITLE_ONLY_MODE = 'websearch'

function assetOptionLabel(a: DatasetAsset): string {
  return `${a.title}（${a.asset_id}）`
}

/** 右侧专属任务详情工作区：按选中 runId 拉取详情与正典结果，运行中 2s 自动轮询。 */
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
        setLoadError(err instanceof Error ? err.message : 'run 详情加载失败')
      }
    }
    void load()
    return () => {
      cancelled = true
      stop()
    }
  }, [runId])

  if (loadError !== null && detail === null) {
    return <Alert type="error" showIcon title="run 详情加载失败" description={loadError} />
  }
  if (detail === null) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', padding: '48px 0' }}>
        <Spin />
      </div>
    )
  }

  const isOpen = detail.mode === 'open'
  const progressPct =
    detail.total != null && detail.total > 0
      ? Math.round(((detail.done ?? 0) / detail.total) * 100)
      : 0

  const metaItems = [
    { label: '生成模型', value: detail.model_version ?? '暂无' },
    { label: '生成提示词', value: detail.prompt_version ?? '暂无' },
    { label: '当前结果', value: `${results.length} 条` },
    {
      label: '进度',
      value: `完成 ${detail.done ?? 0} / ${detail.total ?? '—'}，失败 ${detail.failed ?? 0}`,
    },
    { label: '开始时间', value: formatTime(detail.started_at ?? null) },
    { label: '结束时间', value: formatTime(detail.finished_at ?? null) },
    { label: '数据集根', value: <span className="ui-mono">{detail.dataset_root ?? '暂无'}</span> },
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16, minWidth: 0 }}>
      <div className="ui-surface-header" style={{ marginBottom: 0 }}>
        <Space wrap size={8}>
          {detail.status === 'running' && <span className="ui-live-dot" />}
          <h2 className="ui-surface-title ui-mono" style={{ fontSize: 14.5 }}>
            {detail.run_id}
          </h2>
          <Tag color={ORIGIN_COLORS[detail.mode] ?? 'default'}>
            {ORIGIN_LABELS[detail.mode] ?? detail.mode}
          </Tag>
          <Tag color={RUN_STATUS_COLORS[detail.status] ?? 'default'}>
            {RUN_STATUS_LABELS[detail.status] ?? detail.status}
          </Tag>
        </Space>
        {detail.status === 'running' && (
          <div style={{ width: 160 }}>
            <Progress percent={progressPct} size="small" status="active" />
          </div>
        )}
      </div>

      <div className="ui-meta-strip">
        {metaItems.map((item) => (
          <div key={item.label} className="ui-meta-pair">
            <span className="ui-meta-key">{item.label}</span>
            <span className="ui-meta-val ui-num">{item.value}</span>
          </div>
        ))}
      </div>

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

      {isOpen ? (
        <OpenGenerationTaskReport detail={detail} results={results} />
      ) : (
        <Tabs
          items={[
            {
              key: 'results',
              label: `产出标签（${results.length}）`,
              children: <TaskTagResults results={results} />,
            },
            ...(detail.progress.length > 0
              ? [
                  {
                    key: 'progress',
                    label: `资产进度（${detail.progress.length}）`,
                    children: (
                      <Table<GenerationRunDetail['progress'][number]>
                        rowKey="asset_id"
                        size="small"
                        columns={[
                          {
                            title: '资产',
                            dataIndex: 'asset_id',
                            render: (v: string) => <span className="ui-mono">{v}</span>,
                          },
                          {
                            title: '状态',
                            dataIndex: 'ok',
                            width: 84,
                            render: (ok: boolean) =>
                              ok ? <Tag color="green">成功</Tag> : <Tag color="red">失败</Tag>,
                          },
                          {
                            title: '产出',
                            dataIndex: 'produced',
                            width: 92,
                            render: (v: number) => `${v} 条`,
                          },
                          {
                            title: '耗时',
                            dataIndex: 'elapsed_ms',
                            width: 110,
                            render: (v: number | undefined) => formatDuration(v ?? null),
                          },
                          {
                            title: '错误',
                            dataIndex: 'error',
                            render: (v: string | null) => v ?? '—',
                          },
                        ]}
                        dataSource={detail.progress}
                        pagination={false}
                      />
                    ),
                  },
                ]
              : []),
          ]}
        />
      )}
    </div>
  )
}

export default function GenerationTasks() {
  const [runs, setRuns] = useState<GenerationRunMeta[]>([])
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [status, setStatus] = useState<string | undefined>()
  const [mode, setMode] = useState<string | undefined>()
  const [reloadTick, setReloadTick] = useState(0)

  const [createOpen, setCreateOpen] = useState(false)
  const [rootInput, setRootInput] = useState('')
  const [assets, setAssets] = useState<DatasetAsset[]>([])
  const [assetsLoading, setAssetsLoading] = useState(false)
  const [directoryChoices, setDirectoryChoices] = useState<{ value: string; label: string }[]>([])
  const [directoriesLoading, setDirectoriesLoading] = useState(false)
  const [creating, setCreating] = useState(false)
  const [assetOpen, setAssetOpen] = useState(false)
  const [createForm] = Form.useForm<CreateFormValues>()
  const createMode = Form.useWatch('mode', createForm) ?? 'open'
  const batchConfig = useOpenGenerationBatchDefaults(createOpen && createMode === 'open')

  useEffect(() => {
    let cancelled = false
    void (async () => {
      let root = ''
      try {
        const info = await getDatasetRoot()
        if (cancelled) return
        const stored = localStorage.getItem(ROOT_LS_KEY)
        root = stored !== null && info.is_default ? stored : info.root
      } catch {
        root = localStorage.getItem(ROOT_LS_KEY) ?? ''
      }
      if (!cancelled) setRootInput(root)
    })()
    return () => {
      cancelled = true
    }
  }, [])

  const loadRuns = useCallback(async () => {
    setLoading(true)
    try {
      const rows = await listRuns()
      setRuns(rows)
      setLoadError(null)
      return rows
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : '生成 run 列表加载失败')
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
    createForm.setFieldValue('dataset_root', rootInput)
    setAssetsLoading(true)
    listAssets()
      .then((rows) => setAssets(rows))
      .catch((err) => message.error(err instanceof Error ? err.message : '资产列表加载失败'))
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

  async function handleCreateSubmit() {
    let values: CreateFormValues
    try {
      values = await createForm.validateFields()
    } catch {
      return
    }
    const policy: GenerationPolicyPayload = {}
    if (values.mode === TITLE_ONLY_MODE) {
      policy.search_provider = values.search_provider ?? 'bocha'
    } else {
      if (values.max_tags !== undefined) policy.max_tags = values.max_tags
      if (values.min_confidence !== undefined) policy.min_confidence = values.min_confidence
      if (values.dir_ids?.length) policy.dir_ids = values.dir_ids
    }
    const batch =
      values.mode === 'open'
        ? openGenerationBatchOverride(values.generation_batch, batchConfig.defaults)
        : undefined
    const payload: GenerationRunCreatePayload = {
      dataset_root: values.dataset_root.trim(),
      assets: values.asset_ids?.length ? values.asset_ids : null,
      mode: values.mode,
      ...(Object.keys(policy).length > 0 ? { policy } : {}),
      ...(batch ? { generation_batch: batch } : {}),
      ...(values.mode === 'open' ? { web_memes_enabled: values.web_memes_enabled } : {}),
    }
    setCreating(true)
    try {
      const res = await startGenerationRun(payload)
      localStorage.setItem(ROOT_LS_KEY, payload.dataset_root)
      message.success(
        `已受理生成 run ${res.run_id}（${RUN_STATUS_LABELS[res.status] ?? res.status}）`,
      )
      setSelectedRunId(res.run_id)
      setCreateOpen(false)
      setReloadTick((n) => n + 1)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '创建生成 run 失败')
    } finally {
      setCreating(false)
    }
  }

  const filteredRuns = runs.filter(
    (row) =>
      (status === undefined || row.status === status) &&
      (mode === undefined || row.mode === mode),
  )

  const activeRun =
    filteredRuns.find((r) => r.run_id === selectedRunId) ?? filteredRuns[0] ?? null

  return (
    <div className="ui-page">
      <PageHeader
        title="生成任务"
        subtitle="选择左侧任务流查看逐片产出、Judge 评分漏斗与生产审计"
        badge={<span className="ui-count-pill">{`${filteredRuns.length} 条记录`}</span>}
        extra={
          <Button type="primary" onClick={openCreate}>
            创建任务
          </Button>
        }
      />

      {loadError !== null && (
        <Alert type="error" showIcon title="生成 run 列表加载失败" description={loadError} />
      )}

      <div className="ui-split ui-split--wide-rail">
        <aside className="ui-rail" aria-label="生成任务列表">
          <div className="ui-rail-header" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 8 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h2 className="ui-rail-title">任务记录</h2>
              <span className="ui-count-pill">{filteredRuns.length}</span>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
              <Select
                aria-label="状态筛选"
                size="small"
                value={status}
                onChange={(v) => setStatus(v)}
                options={Object.entries(RUN_STATUS_LABELS).map(([value, label]) => ({
                  value,
                  label,
                }))}
                allowClear
                placeholder="状态"
              />
              <Select
                aria-label="模式筛选"
                size="small"
                value={mode}
                onChange={(v) => setMode(v)}
                options={Object.entries(ORIGIN_LABELS).map(([value, label]) => ({
                  value,
                  label,
                }))}
                allowClear
                placeholder="模式"
              />
            </div>
          </div>

          <div className="ui-rail-body">
            {loading && runs.length === 0 ? (
              <div style={{ display: 'flex', justifyContent: 'center', padding: 28 }}>
                <Spin size="small" />
              </div>
            ) : filteredRuns.length === 0 ? (
              <div style={{ padding: '28px 12px' }}>
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无匹配任务" />
              </div>
            ) : (
              filteredRuns.map((run) => {
                const selected = run.run_id === activeRun?.run_id
                return (
                  <button
                    key={run.run_id}
                    type="button"
                    className={`ui-rail-item${selected ? ' ui-rail-item--active' : ''}`}
                    onClick={() => setSelectedRunId(run.run_id)}
                  >
                    <div className="ui-rail-item-top">
                      <span className="ui-rail-item-title ui-mono" style={{ fontSize: 12.5 }}>
                        {run.run_id}
                      </span>
                      <Tag
                        color={RUN_STATUS_COLORS[run.status] ?? 'default'}
                        style={{ marginInlineEnd: 0 }}
                      >
                        {RUN_STATUS_LABELS[run.status] ?? run.status}
                      </Tag>
                    </div>
                    <div className="ui-rail-item-meta">
                      <Tag
                        color={ORIGIN_COLORS[run.mode] ?? 'default'}
                        style={{ marginInlineEnd: 0, fontSize: 11.5 }}
                      >
                        {ORIGIN_LABELS[run.mode] ?? run.mode}
                      </Tag>
                      <span className="ui-num">
                        {`完成 ${run.done ?? 0} / ${run.total ?? '—'}${run.failed ? `，失败 ${run.failed}` : ''}`}
                      </span>
                    </div>
                    <div className="ui-rail-item-meta ui-num">
                      <span>{formatTime(run.started_at)}</span>
                    </div>
                    {run.error && (
                      <div
                        style={{
                          fontSize: 12,
                          color: 'var(--danger-text)',
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                        }}
                        title={run.error}
                      >
                        {run.error}
                      </div>
                    )}
                  </button>
                )
              })
            )}
          </div>
        </aside>

        <section className="ui-surface" style={{ minHeight: 420 }}>
          {activeRun === null ? (
            <div style={{ padding: '64px 20px' }}>
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="从左侧选择一条生成任务，或点击右上角「创建任务」发起新批次"
              />
            </div>
          ) : (
            <RunDetailWorkspace key={activeRun.run_id} run={activeRun} />
          )}
        </section>
      </div>

      <Modal
        title="创建生成任务"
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
            name="dataset_root"
            label="数据集根"
            rules={[{ required: true, message: '请输入数据集根目录' }]}
            extra="服务器上的数据集根目录（data/<资产>/content.json 布局），起跑即固定。"
          >
            <Input aria-label="数据集根路径" placeholder="如 /cache/MovieTags" />
          </Form.Item>
          <Form.Item
            name="asset_ids"
            label="资产"
            extra="留空 = 数据集内全部资产；所选资产需在该数据集内。"
          >
            <Select
              aria-label="资产多选"
              mode="multiple"
              open={assetOpen}
              onOpenChange={setAssetOpen}
              onChange={() => setAssetOpen(false)}
              loading={assetsLoading}
              showSearch
              filterOption={(input, option) =>
                String(option?.label ?? '')
                  .toLowerCase()
                  .includes(input.trim().toLowerCase())
              }
              options={assets.map((a) => ({ value: a.asset_id, label: assetOptionLabel(a) }))}
              placeholder="选择要生成标签的资产（留空为全部）"
            />
          </Form.Item>
          <Form.Item
            name="mode"
            label="模式"
            initialValue="open"
            extra={
              createMode === TITLE_ONLY_MODE
                ? '联网搜索只凭影片名称检索奖项/荣誉与素材来源：奖项落在「属性类标签/获奖情况/荣誉」，素材来源只从「内容类标签/素材来源」既有标签里选。'
                : undefined
            }
          >
            <Radio.Group
              options={Object.entries(ORIGIN_LABELS).map(([value, label]) => ({
                value,
                label,
              }))}
            />
          </Form.Item>
          {createMode === TITLE_ONLY_MODE ? (
            <Form.Item
              name="search_provider"
              label="联网搜索 API"
              initialValue="bocha"
              extra="百度/博查两条检索通道；检索资料仅用于抽取，不写入标签。"
            >
              <Select
                aria-label="联网搜索 API"
                options={SEARCH_PROVIDER_FALLBACK.map((value) => ({
                  value,
                  label: SEARCH_PROVIDER_LABELS[value] ?? value,
                }))}
              />
            </Form.Item>
          ) : (
            <>
              <Form.Item name="dir_ids" label="标签目录">
                <Select
                  mode="multiple"
                  allowClear
                  loading={directoriesLoading}
                  showSearch={{ optionFilterProp: 'label' }}
                  options={directoryChoices}
                  placeholder="默认全库，选择目录时包含其子目录"
                />
              </Form.Item>
              {createMode === 'open' && <OpenGenerationBatchFields {...batchConfig} />}
              <div className="ui-form-grid">
                <Form.Item
                  name="max_tags"
                  label={createMode === 'open' ? '一、二阶段标签上限' : '最大标签数'}
                  extra={
                    createMode === 'open' ? '通过 Judge 且可挂载的网络标签另计。' : undefined
                  }
                >
                  <InputNumber min={1} placeholder="默认 30" style={{ width: '100%' }} />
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
              </div>
            </>
          )}
        </Form>
      </Modal>
    </div>
  )
}
