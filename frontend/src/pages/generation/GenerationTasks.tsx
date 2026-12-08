// 内容打标页（数据层重构 Task 12）：生成 run 的列表/详情/创建。
import {
  Alert,
  Button,
  Collapse,
  Descriptions,
  Form,
  Input,
  InputNumber,
  Modal,
  Radio,
  Select,
  Table,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd'
import type { TableProps } from 'antd'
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

/** 轮询间隔：与评测页同节奏（2s），run 状态推进跟手即可。 */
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

/** 行展开的 run 详情面板：浅色内嵌托盘与左侧主题强调线，消除多重套框感。 */
function RunDetailPanel({ runId }: { runId: string }) {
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
    return <Typography.Text type="secondary">详情加载中…</Typography.Text>
  }

  const summary = (
    <Descriptions
      size="small"
      column={{ xs: 1, sm: 3 }}
      items={[
        { key: 'model', label: '生成模型', children: detail.model_version ?? '暂无' },
        { key: 'prompt', label: '生成提示词', children: detail.prompt_version ?? '暂无' },
        { key: 'count', label: '当前结果', children: `${results.length} 条` },
        {
          key: 'progress',
          label: '进度',
          children: `完成 ${detail.done ?? 0} / ${detail.total ?? '—'}，失败 ${detail.failed ?? 0}`,
        },
        { key: 'start', label: '开始时间', children: formatTime(detail.started_at ?? null) },
        { key: 'finish', label: '结束时间', children: formatTime(detail.finished_at ?? null) },
        {
          key: 'root',
          label: '数据集根',
          children: <span className="ui-mono">{detail.dataset_root ?? '暂无'}</span>,
        },
        ...(detail.audit
          ? [
              {
                key: 'judge',
                label: 'Judge 模型',
                children: Object.values(detail.audit)[0]?.judge_model ?? '暂无',
              },
            ]
          : []),
      ]}
    />
  )
  const isOpen = detail.mode === 'open'

  return (
    <div
      className="ui-subpanel ui-subpanel--accent"
      style={{ display: 'flex', flexDirection: 'column', gap: 14, minWidth: 0 }}
    >
      {!isOpen && summary}
      {(detail.error || detail.import_error) && (
        <Alert
          type="error"
          showIcon
          title={detail.error ?? undefined}
          description={detail.import_error ? `入库：${detail.import_error}` : undefined}
        />
      )}
      {resultsError !== null && (
        <Alert type="warning" showIcon title="生成结果加载失败" description={resultsError} />
      )}
      {!isOpen && detail.progress.length > 0 && (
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
            { title: '产出', dataIndex: 'produced', width: 92, render: (v: number) => `${v} 条` },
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
      )}
      {isOpen ? (
        <>
          <OpenGenerationTaskReport detail={detail} results={results} />
          <Collapse size="small" items={[{ key: 'summary', label: '汇总', children: summary }]} />
        </>
      ) : (
        <TaskTagResults results={results} />
      )}
    </div>
  )
}

export default function GenerationTasks() {
  const [runs, setRuns] = useState<GenerationRunMeta[]>([])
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

  const columns: TableProps<GenerationRunMeta>['columns'] = [
    {
      title: 'Run ID',
      dataIndex: 'run_id',
      render: (v: string) => <span className="ui-mono">{v}</span>,
    },
    {
      title: '模式',
      dataIndex: 'mode',
      width: 100,
      render: (v: string) => (
        <Tag color={ORIGIN_COLORS[v] ?? 'default'}>{ORIGIN_LABELS[v] ?? v}</Tag>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 96,
      render: (v: string) => (
        <Tag color={RUN_STATUS_COLORS[v] ?? 'default'}>{RUN_STATUS_LABELS[v] ?? v}</Tag>
      ),
    },
    {
      title: '进度',
      key: 'progress',
      width: 165,
      render: (_, run) => (
        <span className="ui-num">
          {`完成 ${run.done ?? 0} / ${run.total ?? '—'}${run.failed ? `，失败 ${run.failed}` : ''}`}
        </span>
      ),
    },
    {
      title: '错误',
      dataIndex: 'error',
      render: (v: string | null | undefined) =>
        v === null || v === undefined || v === '' ? (
          <Typography.Text type="secondary">—</Typography.Text>
        ) : (
          <Tooltip title={v}>
            <span
              style={{
                display: 'inline-block',
                maxWidth: 220,
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
                verticalAlign: 'bottom',
                color: 'var(--danger-text)',
              }}
            >
              {v}
            </span>
          </Tooltip>
        ),
    },
    {
      title: '开始时间',
      dataIndex: 'started_at',
      width: 168,
      render: (v?: string | null) => (
        <span className="ui-num" style={{ color: 'var(--ink-muted)' }}>
          {formatTime(v)}
        </span>
      ),
    },
    {
      title: '结束时间',
      dataIndex: 'finished_at',
      width: 168,
      render: (v?: string | null) => (
        <span className="ui-num" style={{ color: 'var(--ink-muted)' }}>
          {formatTime(v)}
        </span>
      ),
    },
  ]

  return (
    <div className="ui-page">
      <PageHeader
        title="生成任务"
        subtitle="发起并追踪闭环、开放与联网搜索模式的批量标签生成任务"
        badge={<span className="ui-count-pill">{`${filteredRuns.length} 条记录`}</span>}
        extra={
          <Button type="primary" onClick={openCreate}>
            创建任务
          </Button>
        }
      />

      <section className="ui-surface" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        <div className="ui-toolbar">
          <div className="ui-toolbar-group">
            <Select
              aria-label="状态筛选"
              value={status}
              onChange={(v) => setStatus(v)}
              options={Object.entries(RUN_STATUS_LABELS).map(([value, label]) => ({
                value,
                label,
              }))}
              allowClear
              placeholder="状态"
              style={{ width: 140 }}
            />
            <Select
              aria-label="模式筛选"
              value={mode}
              onChange={(v) => setMode(v)}
              options={Object.entries(ORIGIN_LABELS).map(([value, label]) => ({ value, label }))}
              allowClear
              placeholder="模式"
              style={{ width: 130 }}
            />
          </div>
          <span className="ui-surface-meta">点击行首展开图标查看逐片标签与生产审计</span>
        </div>

        {loadError !== null && (
          <Alert type="error" showIcon title="生成 run 列表加载失败" description={loadError} />
        )}

        <Table<GenerationRunMeta>
          rowKey="run_id"
          columns={columns}
          dataSource={filteredRuns}
          loading={loading}
          expandable={{
            expandedRowRender: (run, _index, _indent, expanded) =>
              expanded ? <RunDetailPanel runId={run.run_id} /> : null,
          }}
          pagination={{ showTotal: (t) => `共 ${t} 条` }}
        />
      </section>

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
