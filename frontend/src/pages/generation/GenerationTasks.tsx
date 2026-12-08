// 内容打标页（数据层重构 Task 12）：生成 run 的列表/详情/创建。
// - run 表：GET /generation/runs（磁盘 meta 扫描，最新在前）；状态列来自
//   meta.status（running/succeeded/failed/interrupted——interrupted 为
//   进程重启孤儿复位终态），列表存在 running 行时 2s 轮询
//   刷新（终态自动停）；status/mode 筛选为本地过滤（端点无查询参数）。
// - 行展开 run 详情：GET /generation/runs/{run_id}（meta + progress 尾部 +
//   open 审计内联）与 GET /results 正典结果双路并取（结果失败非致命降级），
//   run 运行中同样 2s 轮询推进。
// - open 模式双 Tab：逐片审计（audit 按资产分文件聚合内联在详情里）/
//   生成结果（TaskTagResults，数据源为磁盘 results.json——无审核字段，
//   审核口径走审核中心）。
// - 创建弹窗：数据集根（预填当前生效根，起跑即固定为该 run 的数据源）+
//   资产多选（GET /dataset/assets，留空=全部资产走 assets=null）+ mode
//   单选（默认开放）+ 可选策略两个数字输入 → POST /generation/runs；
//   策略仅在填写时携带，未填字段交由后端默认值（30 / 0.7）。
// - 联网搜索模式（websearch）：只凭片名出标签（奖项/荣誉 + 素材来源），
//   因此不选目录、不设最大标签数/最低置信度，改为选检索供应商（百度/
//   博查）；该模式下也不做场景归并——片名就是全部输入。
import {
  Alert,
  Button,
  Card,
  Collapse,
  Descriptions,
  Form,
  Input,
  InputNumber,
  Modal,
  Radio,
  Select,
  Space,
  Table,
  Tabs,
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
import { OpenGenerationAudit } from '../../components/OpenEvalMovieAudit'
import TaskTagResults from '../../components/TaskTagResults'
import {
  ORIGIN_COLORS,
  ORIGIN_LABELS,
  SEARCH_PROVIDER_FALLBACK,
  SEARCH_PROVIDER_LABELS,
} from '../../shared/labels'

/** 轮询间隔：与评测页同节奏（2s），run 状态推进跟手即可。 */
const POLL_INTERVAL_MS = 2000

/** run 状态中文展示（键集与后端 meta 状态机一致：running → succeeded|
 * failed|interrupted——interrupted 为进程重启孤儿复位终态，runner 的
 * reset_orphan_runs）。 */
const RUN_STATUS_LABELS: Record<string, string> = {
  running: '执行中',
  succeeded: '已成功',
  failed: '已失败',
  interrupted: '中断',
}

/** run 状态 Tag 颜色（running 橙/succeeded 绿/failed 红/interrupted 灰）。 */
const RUN_STATUS_COLORS: Record<string, string> = {
  running: 'orange',
  succeeded: 'green',
  failed: 'red',
  interrupted: 'default',
}

/** localStorage 记上次提交的数据集根：仅作输入预填（服务端真相以
 * GET /dataset/root 返回为准）。 */
const ROOT_LS_KEY = 'generation-dataset-root'

/** 创建弹窗表单值：数据集根 + 资产多选（留空=全部）+ mode（默认开放）+
 * 可选策略。websearch 模式只带 search_provider（供应商），不带目录/上限/置信度。 */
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

/** 只凭片名执行的模式：不选目录、不设上限门槛，改选联网搜索供应商。 */
const TITLE_ONLY_MODE = 'websearch'

/** 资产下拉单项文案。 */
function assetOptionLabel(a: DatasetAsset): string {
  return `${a.title}（${a.asset_id}）`
}

/** 行展开的 run 详情面板：按 run_id 拉详情（meta + progress 尾部 + open
 * 审计）与正典结果；详情加载失败透出错误文案（不影响外层列表）；run
 * 运行中 2s 轮询推进，终态自动停。 */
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
        // 双路并取：结果（results.json）失败就地转降级标记，不让整面板炸掉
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
        // run 运行中才续轮询（interval 按需启停，终态自动停）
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
    return <Alert type="error" showIcon message="run 详情加载失败" description={loadError} />
  }
  if (detail === null) {
    return <Typography.Text type="secondary">详情加载中…</Typography.Text>
  }

  /** 审计折叠标题的资产展示名：正典行带 asset_name，读不到回退 asset_id。 */
  const assetNames = new Map(results.map((row) => [row.asset_id, row.asset_name]))
  const audits = detail.audit ?? {}
  const resultsView = (
    <>
      {resultsError !== null && (
        <Alert
          type="warning"
          showIcon
          message="生成结果加载失败"
          description={resultsError}
        />
      )}
      <TaskTagResults results={results} />
    </>
  )

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8, minWidth: 0 }}>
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
          { key: 'root', label: '数据集根', children: detail.dataset_root ?? '暂无' },
        ]}
      />
      {(detail.error || detail.import_error) && (
        <Alert
          type="error"
          showIcon
          message={detail.error ?? undefined}
          description={detail.import_error ? `入库：${detail.import_error}` : undefined}
        />
      )}
      {detail.progress.length > 0 && (
        <Table<GenerationRunDetail['progress'][number]>
          rowKey="asset_id"
          size="small"
          columns={[
            { title: '资产', dataIndex: 'asset_id' },
            {
              title: '状态',
              dataIndex: 'ok',
              render: (ok: boolean) => (ok ? <Tag color="green">成功</Tag> : <Tag color="red">失败</Tag>),
            },
            { title: '产出', dataIndex: 'produced', render: (v: number) => `${v} 条` },
            {
              title: '耗时',
              dataIndex: 'elapsed_ms',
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
      {detail.mode === 'open' ? (
        <Tabs
          items={[
            {
              key: 'audit',
              label: '逐片审计',
              children:
                Object.keys(audits).length > 0 ? (
                  <Collapse
                    size="small"
                    defaultActiveKey={Object.keys(audits)}
                    items={Object.entries(audits).map(([assetId, audit]) => ({
                      key: assetId,
                      label: assetNames.get(assetId) || assetId,
                      children: <OpenGenerationAudit audit={audit} />,
                    }))}
                  />
                ) : (
                  <Typography.Text type="secondary">无生产审计（未落盘或非终态）</Typography.Text>
                ),
            },
            {
              key: 'results',
              label: `生成结果（${results.length} 条）`,
              children: resultsView,
            },
          ]}
        />
      ) : (
        resultsView
      )}
    </div>
  )
}

export default function GenerationTasks() {
  // —— run 列表数据与筛选状态（status/mode 本地过滤；最新在前由后端保证）——
  const [runs, setRuns] = useState<GenerationRunMeta[]>([])
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [status, setStatus] = useState<string | undefined>()
  const [mode, setMode] = useState<string | undefined>()
  // 创建成功后 bump 触发列表立即重载（轮询循环的依赖）
  const [reloadTick, setReloadTick] = useState(0)

  // —— 创建弹窗状态 ——
  const [createOpen, setCreateOpen] = useState(false)
  const [rootInput, setRootInput] = useState('')
  const [assets, setAssets] = useState<DatasetAsset[]>([])
  const [assetsLoading, setAssetsLoading] = useState(false)
  const [directoryChoices, setDirectoryChoices] = useState<{ value: string; label: string }[]>([])
  const [directoriesLoading, setDirectoriesLoading] = useState(false)
  const [creating, setCreating] = useState(false)
  // 资产多选下拉的开合由我们接管：antd 多选默认选中后不收起，弹层会一直挂在
  // 弹窗上挡住下面的字段，这里每选一次就收起（再点输入框可继续加选）。
  const [assetOpen, setAssetOpen] = useState(false)
  const [createForm] = Form.useForm<CreateFormValues>()
  // 表单内当前 mode：只看不填（websearch 时隐藏目录/上限/置信度，改显供应商）
  const createMode = Form.useWatch('mode', createForm) ?? 'open'
  const batchConfig = useOpenGenerationBatchDefaults(createOpen && createMode === 'open')

  // 挂载取数据集根：预填创建弹窗的根输入（上次提交值 ?? 当前生效根）。
  // is_default 时（重启后 override 已消失）以 localStorage 存值预填（仅提示，
  // 非真相）；失败不阻塞页面（用户可在弹窗内手填）。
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

  // —— 列表加载 + running 行 2s 轮询（终态自动停；卸载/重载清定时器）——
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
      // 有 running 行才续轮询（interval 按需启停）；列表加载失败不续
      // （rows 为空 → 停，宁缺勿崩，不打死循环）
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

  /** 打开创建弹窗并预载资产候选（GET /dataset/assets 全量）；加载失败仅
   * 提示不阻塞（根/资产/策略可正常填）。 */
  function openCreate() {
    createForm.resetFields()
    createForm.setFieldValue('dataset_root', rootInput)
    setAssetsLoading(true)
    listAssets()
      .then((rows) => setAssets(rows))
      .catch((err) => message.error(err instanceof Error ? err.message : '资产列表加载失败'))
      .finally(() => setAssetsLoading(false))
    setCreateOpen(true)
    // 目录候选仅非 websearch 模式用得上，弹窗打开即预载（切模式就位）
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
      return // 必填校验失败（数据集根/mode）：字段已原位提示
    }
    // 策略仅在用户填写时逐字段携带（未填字段交由后端默认值 30 / 0.7）；
    // websearch 模式只带供应商——目录/上限/置信度对该模式无意义，
    // 后端也不读（前端同时隐藏这些字段，避免用户以为生效）
    const policy: GenerationPolicyPayload = {}
    if (values.mode === TITLE_ONLY_MODE) {
      policy.search_provider = values.search_provider ?? 'bocha'
    } else {
      if (values.max_tags !== undefined) policy.max_tags = values.max_tags
      if (values.min_confidence !== undefined) policy.min_confidence = values.min_confidence
      if (values.dir_ids?.length) policy.dir_ids = values.dir_ids
    }
    const batch = values.mode === 'open'
      ? openGenerationBatchOverride(values.generation_batch, batchConfig.defaults)
      : undefined
    const payload: GenerationRunCreatePayload = {
      // 数据集根起跑即固定为该 run 的数据源（不随浏览根 override 变更）
      dataset_root: values.dataset_root.trim(),
      // 留空 = 全部资产（显式子集为空列表会被后端 422 拒）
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
      // 422（mode 未知/数据集不存在/空资产清单）/404（资产不在数据集）透出后端 detail
      message.error(err instanceof Error ? err.message : '创建生成 run 失败')
    } finally {
      setCreating(false)
    }
  }

  // —— 本地筛选（端点无查询参数，过滤在渲染期完成）——
  const filteredRuns = runs.filter(
    (row) =>
      (status === undefined || row.status === status) &&
      (mode === undefined || row.mode === mode),
  )

  const columns: TableProps<GenerationRunMeta>['columns'] = [
    { title: 'Run ID', dataIndex: 'run_id' },
    {
      title: '模式',
      dataIndex: 'mode',
      render: (v: string) => (
        <Tag color={ORIGIN_COLORS[v] ?? 'default'}>{ORIGIN_LABELS[v] ?? v}</Tag>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      render: (v: string) => (
        <Tag color={RUN_STATUS_COLORS[v] ?? 'default'}>{RUN_STATUS_LABELS[v] ?? v}</Tag>
      ),
    },
    {
      title: '进度',
      key: 'progress',
      render: (_, run) =>
        `完成 ${run.done ?? 0} / ${run.total ?? '—'}${run.failed ? `，失败 ${run.failed}` : ''}`,
    },
    {
      title: '错误',
      dataIndex: 'error',
      render: (v: string | null | undefined) =>
        v === null || v === undefined || v === '' ? (
          '—'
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
              }}
            >
              {v}
            </span>
          </Tooltip>
        ),
    },
    { title: '开始时间', dataIndex: 'started_at', render: (v?: string | null) => formatTime(v) },
    { title: '结束时间', dataIndex: 'finished_at', render: (v?: string | null) => formatTime(v) },
  ]

  return (
    <Card
      title="生成任务"
      extra={<Button type="primary" onClick={openCreate}>创建任务</Button>}
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        <Space wrap>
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
            style={{ width: 120 }}
          />
        </Space>
        {loadError !== null && (
          <Alert type="error" showIcon message="生成 run 列表加载失败" description={loadError} />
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
      </div>
      <Modal
        title="创建生成任务"
        open={createOpen}
        okText="创建"
        cancelText="取消"
        confirmLoading={creating}
        onOk={() => void handleCreateSubmit()}
        onCancel={() => setCreateOpen(false)}
      >
        <Form form={createForm} layout="vertical">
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
              onDropdownVisibleChange={setAssetOpen}
              onChange={() => setAssetOpen(false)}
              loading={assetsLoading}
              showSearch
              filterOption={(input, option) =>
                String(option?.label ?? '').toLowerCase().includes(input.trim().toLowerCase())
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
                <Select mode="multiple" allowClear loading={directoriesLoading}
                  showSearch={{ optionFilterProp: 'label' }}
                  options={directoryChoices}
                  placeholder="默认全库，选择目录时包含其子目录" />
              </Form.Item>
              {createMode === 'open' && <OpenGenerationBatchFields {...batchConfig} />}
              <Form.Item name="max_tags"
                label={createMode === 'open' ? '一、二阶段标签上限' : '最大标签数'}
                extra={createMode === 'open' ? '通过 Judge 且可挂载的网络标签另计。' : undefined}>
                <InputNumber min={1} placeholder="默认 30" style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item name="min_confidence" label="最低置信度">
                <InputNumber min={0} max={1} step={0.1} placeholder="默认 0.7" style={{ width: '100%' }} />
              </Form.Item>
            </>
          )}
        </Form>
      </Modal>
    </Card>
  )
}
