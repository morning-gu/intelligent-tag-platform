// 闭环评测工作台（历史与报告优先 + 滑出抽屉新建评测）：
// - 主画布直达「多张进行中卡（并发多 run）+ 评测历史 + 四标签页报告 / 实时进度明细」；
// - 「新建评测」收进顶部按钮触发的滑出抽屉，不再占满首屏；
// - 基础表单区在并发度后挂「打标粒度」多选（scope-unification 2026-12，
//   默认仅内容级 + min 1 校验，载荷顶层 target_scopes 恒发——与
//   input_modality 同层，不进三折叠面板）；
// - 「打标策略」单选（整库直选对照臂 2026-12-20）已随 2026-12-29 直选
//   退役移除——起跑载荷不再携带 strategy（服务端缺省按多腿打分处理）；
// - 历史表状态列：整库直选 run 的行在状态标签后再挂一个「直选」标签
//   （closed-direct-select 2026-12-20）——历史表没有 run id 列，标签挂在
//   状态列、不新增列；多腿打分 run 与留痕缺 strategy 的旧 run 行保持原样；
// - 进度明细的打标策略（closed-direct-select 2026-12-20）：进入进度明细时把策略
//   传给明细表（ClosedEvalMovieTable 的 direct 参数，直选 run 不渲染漏斗类
//   展示）——进行中的 run 取历史列表对应行的 strategy，刚起跑、历史列表里还
//   没有这一行时取表单提交的值（handleStart 起跑成功后记入 startedStrategiesRef）；
// - 数据集 scope 联动（scene-closed-eval Phase 4b + character-closed-eval
//   Task 7 泛化）：下拉 option 带 内容级/场景级/角色级标识；选中场景级
//   数据集 → 粒度锁定 ['scene']、角色级数据集 → 锁 ['character']（复选组
//   禁用 + 「该数据集包含 N 个参与评测场景/角色」提示），切回内容级恢复
//   默认多选；历史表按评测粒度拆三张表（Segmented 切换 + 徽标计数，默认
//   内容级）——每表只挂自己口径的指标列，混合情况下不再整列「暂无」，粒度列
//   随拆表退役（tab 即粒度；老 run 无 evaluation_scope 键归内容级）；
// - 顶部路径胶囊支持随时切换数据集根；
// - 新建表单的 per-run 起跑配置（closed-run-config 2026-12 + closed-scorer
//   2026-12-16 合并）收进三折叠面板（召回/评分与排序/置信度计算，默认
//   收起，直选下整块不渲染）——评分臂单选已退役（Phase 5：v5 多维评分腿
//   恒走），评分与排序面板自上而下：相关性批大小 → 帧预算 → 评分臂证据
//   权重 → 筛选阈值 → Sf 权重 → 门控阈值（输入档位与全局输出上限已上移
//   基础表单区——两键直选仍生效，须常驻挂载），每项 extra
//   标注服务端缺省值
//   （config-defaults 端点，失败降级占位不阻塞）；布尔开关的显示态对齐
//   该缺省（未触碰显示=有效缺省，纯显示层——载荷语义不变）；提交载荷
//   剔除未填项（0/false 显式值保留），空组不进载荷。
// - 进行中卡片与报告卡片各挂一节 run 起跑生效配置摘要（RunConfigSummary
//   自取数，antd Collapse 默认收起、header 带输入档位 Tag；meta 起跑即写
//   盘；旧 run 未留痕/失败 → 「暂无」静默降级）。
// - 多进行中 run（eval-concurrent-runs 2026-12-14）：并发准入由后端全形态
//   合计 cap 把关（409 detail 经既有错误提示透出，前端起跑不再禁用/互斥
//   提示）；多 run 共用一个轮询定时器（activeRunIdsRef 集合 + 单 tick 逐
//   run getRun，终态逐个退出、集合清空才停表）；进行中卡一 run 一卡
//   （ActiveRunCard）；live/报告面板维持单份共享——D7=A：卡上「查看进度
//   明细」切换共享 live 视图，终态自动开报告只对当前 live 视图的 run 生效
//   （其余 run 的报告不被覆盖）。
import {
  Alert,
  Button,
  Checkbox,
  AutoComplete,
  Collapse,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Popover,
  Progress,
  Radio,
  Segmented,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
  message,
} from 'antd'
import type { TableProps } from 'antd'
import type { CSSProperties } from 'react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ApiError } from '../../api/client'
import {
  cancelRun,
  deleteRun,
  retryRun,
  getDatasetRoot,
  getConfigDefaults,
  getReport,
  getRun,
  listDatasets,
  listLibraryFiles,
  listMovies,
  listRuns,
  setDatasetRoot,
  startRun,
  type ClosedConfigDefaults,
  type ClosedConfidenceConfig,
  type ClosedEvalReport,
  type ClosedRankingConfig,
  type ClosedRankingStrategy,
  type ClosedRecallConfig,
  type ClosedRecallStrategy,
  type ClosedScorerConfig,
  type ClosedStrategy,
  type DatasetInfo,
  type LibraryFiles,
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
import { TAG_TARGET_SCOPE_OPTIONS, type TagTargetScope } from '../../api/generationRuns'
import { inputModalityText } from '../../shared/labels'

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

/** 历史表粒度段位（Segmented 拆表 2026-12-21；character-closed-eval
 * Task 7 扩角色级）：三值——tab 即粒度，老 run 归内容级。 */
type HistoryScope = 'content' | 'scene' | 'character'

/** 拆表空态引导文案（Segmented 拆表 2026-12-21）：场景/角色段位空表各给
 * 起跑引导；内容级段位保持 antd 默认空态（存量 run 恒在此）。 */
const SCOPE_EMPTY_TEXT: Record<Exclude<HistoryScope, 'content'>, string> = {
  scene: '暂无场景级评测——起跑时选择场景级数据集即产生场景级评测',
  character: '暂无角色级评测——起跑时选择角色级数据集即产生角色级评测',
}

interface EvalFormValues {
  dataset: string
  movieMode: MovieSelection['mode']
  ids?: string[]
  concurrency?: number
  library_xlsx_path: string
  // —— per-run 起跑配置（v2 策略化，闭环策略化 T8）：平铺表单名沿
  // movieMode/library_xlsx_path 先例，提交时映射成 v2 分组请求对象 ——
  // 召回组（策略清单复选 + 共享 Top-K + 分目录参数 + 批参数）
  recallStrategies?: ClosedRecallStrategy['type'][]
  recallTopK?: number
  recallMultiplier?: number
  recallPerDirCap?: number
  batchSize?: number
  frameBudget?: number
  // 排序组（策略清单复选 + 保留策略；三组权重各拆三个数值输入，提交拼
  // "a,b,c" 串）
  rankingStrategies?: ClosedRankingStrategy['type'][]
  // llm_rank 腿专属三参数（统一腿 2026-12-26）：判据/输出条数随 llm_rank
  // 勾选显隐；输入域仅组合相关性估计时显示（无门控序时恒 pool，提交映射
  // 显式携带——后端交叉校验三对缺省 gated 同罚）
  rankInputDomain?: ClosedRankingStrategy['input_domain']
  rankCriterion?: ClosedRankingStrategy['criterion']
  rankTopK?: number
  // 融合策略（加权融合 2026-12-26）：rrf=缺省不携带；weighted 全量携带
  // （权重输入选 weighted 时按缺省表自动回填，服务端同表兜底）
  rankFusion?: 'rrf' | 'weighted'
  rankWSf?: number
  rankWLlm?: number
  rankWRerank?: number
  // rerank_model 腿网关模型名（空=服务端回落 Qwen3-Rerank-4B）
  rankRerankModel?: string
  retention?: 'global' | 'per_dir'
  maxTags?: number
  selectionThreshold?: number
  sfA?: number
  sfB?: number
  sfC?: number
  gateThreshold?: number
  // 片内并发（2027-01 全并行拍板）：producer 锚点池 + confidence 标签池
  // 共用的单一并发旋钮，缺省回落服务端配置
  innerConcurrency?: number
  // 置信度组
  confEnabled?: boolean
  confA?: number
  confB?: number
  confC?: number
  varianceTolerance?: number
  fusionJ?: number
  // 评分臂组（closed-scorer Phase 5 起臂选择退役——v5 恒走）：组内余两键，
  // scorerEviA/B/C = desc/dialogue/visual 三腿权重（visual=0 不调用视觉腿）
  relevanceBatch?: number
  scorerEviA?: number
  scorerEviB?: number
  scorerEviC?: number
  // 消融档位（2027-01）：plot（剧情）/ plot_dialogue（剧情+台词）/
  // plot_dialogue_frame（全量=缺省）
  inputModality: 'plot' | 'plot_dialogue' | 'plot_dialogue_frame'
  // 打标粒度（scope-unification 2026-12）：挂载层级三值多选，默认仅
  // 内容级（拍板 3-2）——顶层请求键（与 input_modality 同层，非分组），
  // 选项词表复用生成侧 TAG_TARGET_SCOPE_OPTIONS
  targetScopes: TagTargetScope[]
}

/** 帧预算三态语义（closed-run-config 2026-12）：>0 按时长取前 N 中帧、
 * 0 纯文本臂、负 头/中/尾全量对照臂——三态都要能显式表达（不加 min）。 */
const FRAME_BUDGET_HINT = '>0 按时长取前 N 中帧；0 纯文本；负 头/中/尾全量'

/** 召回策略选项（闭环策略化 T8，spec §9.1）：六策略中文标签 + 词表。
 * 生成式实验判负仅可选（默认不在质量档）；参数（生成数/最小余弦）为
 * 服务端常量（D3）——勾选即以服务端缺省运行，不做数值输入。 */
const RECALL_STRATEGY_OPTIONS: ReadonlyArray<{
  value: ClosedRecallStrategy['type']
  label: string
}> = [
  { value: 'vector_global', label: '全局向量' },
  { value: 'llm_global', label: '全局LLM' },
  { value: 'vector_per_dir', label: '分目录向量' },
  { value: 'llm_per_dir', label: '分目录LLM' },
  { value: 'full', label: '全量' },
  { value: 'generate', label: '生成式' },
]

/** 排序策略选项（闭环策略化 T8；rerank_model=网关交叉编码器重排，
 * 2026-12-24 腿新增；recall_order=召回序直通对照臂 2026-12-28——须
 * 单独使用，勾选即切换直通模式，取消恢复原组合）。 */
const RANK_STRATEGY_OPTIONS: ReadonlyArray<{
  value: ClosedRankingStrategy['type']
  label: string
}> = [
  { value: 'relevance_est', label: '相关性估计' },
  { value: 'llm_rank', label: 'LLM排序' },
  { value: 'rerank_model', label: 'Rerank重排' },
  { value: 'recall_order', label: '召回序直通' },
]

// 策略参数卡样式（加权融合 2026-12-26）：多策略各自选项框进带边框卡，
// 归属一眼可辨（显隐判定规则不变——只归置布局）
const STRATEGY_CARD_STYLE: CSSProperties = {
  border: '1px solid #f0f0f0',
  borderRadius: 6,
  padding: '4px 12px 8px',
  marginBottom: 16,
}
const STRATEGY_CARD_TITLE_STYLE: CSSProperties = {
  fontSize: 12,
  color: 'rgba(0, 0, 0, 0.45)',
  margin: '4px 0',
}

/** 需要配 Top-K 的召回策略（全量/生成式忽略）。 */
const TOP_K_STRATEGIES: ReadonlySet<ClosedRecallStrategy['type']> = new Set([
  'vector_global', 'llm_global', 'vector_per_dir', 'llm_per_dir',
])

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
  key: 'sf_weights' | 'weights' | 'scorer_evi_weights',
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
          <InputNumber
            aria-label={`${ariaPrefix} a`}
            min={0}
            step={0.05}
            style={{ width: '100%' }}
          />
        </Form.Item>
        <Form.Item name={second} noStyle>
          <InputNumber
            aria-label={`${ariaPrefix} b`}
            min={0}
            step={0.05}
            style={{ width: '100%' }}
          />
        </Form.Item>
        <Form.Item name={third} noStyle>
          <InputNumber
            aria-label={`${ariaPrefix} c`}
            min={0}
            step={0.05}
            style={{ width: '100%' }}
          />
        </Form.Item>
      </div>
    </Form.Item>
  )
}

function fmtMetric(v: number): string {
  return String(Number(v.toFixed(4)))
}

function metricText(v: number | null | undefined): string {
  return v == null ? '暂无' : fmtMetric(v)
}

/** 粒度标识 Tag（scene-closed-eval Phase 4b；character-closed-eval Task 7
 * 扩角色级）：scene → 场景级蓝标、character → 角色级紫标、其余
 * （content / 老 run 缺省）→ 内容级素标——None=内容级口径（Segmented
 * 拆表后历史表不再有粒度列，此标识只服务数据集下拉 option）。 */
function scopeTag(scope: DatasetInfo['scope'] | null | undefined) {
  if (scope === 'scene') return <Tag color="blue">场景级</Tag>
  if (scope === 'character') return <Tag color="purple">角色级</Tag>
  return <Tag>内容级</Tag>
}

/** 数据集 gt 形制 → 打标粒度锁定值（scope 联动泛化，character-closed-eval
 * Task 7）：场景级数据集锁 ['scene']、角色级锁 ['character']，内容级恢复
 * 默认多选起点 ['content']。 */
function datasetScopeLock(scope: DatasetInfo['scope']): TagTargetScope[] {
  if (scope === 'scene') return ['scene']
  if (scope === 'character') return ['character']
  return ['content']
}

/** 锁定提示文案（scope 联动泛化）：场景级 → 场景数（n_scenes）、角色级 →
 * 角色数（n_characters）；内容级/未选数据集 → 无提示（自由多选无 extra）。 */
function datasetScopeHint(ds: DatasetInfo | null): string | undefined {
  if (ds === null) return undefined
  if (ds.scope === 'scene') {
    return `该数据集包含 ${ds.n_scenes ?? '—'} 个参与评测场景`
  }
  if (ds.scope === 'character') {
    return `该数据集包含 ${ds.n_characters ?? '—'} 个参与评测角色`
  }
  return undefined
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

/** 历史表共用列（Segmented 粒度拆表 2026-12-21）：两粒度表共享的
 * 时间/数据集/状态等列——「评测粒度」列随拆表退役（tab 即粒度）。 */
/** 历史表基础列（闭环策略化 T9 精简：开始时间/结束时间/数据集/输入数据/
 * 完成数量——状态列与失败列随列裁剪退役（拍板 10）；直选 run 的「直选」
 * 标签移挂数据集列（状态列离场后的落点，不新增列）。 */
const historyBaseColumns: NonNullable<TableProps<RunSummary>['columns']> = [
  {
    title: '开始时间',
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
    render: (v: string | null, r) => (
      v === null ? '暂无' : (
        <Typography.Text strong>
          {v}
          {/* 整库直选 run 标签（弃用期留痕；状态列退役后移挂本列） */}
          {r.strategy === 'direct' && <Tag style={{ marginLeft: 8 }}>直选</Tag>}
        </Typography.Text>
      )
    ),
  },
  {
    title: '输入数据',
    dataIndex: 'input_modality',
    onHeaderCell: () => NOWRAP_CELL,
    onCell: () => NOWRAP_CELL,
    render: inputModalityText,
  },
  {
    title: '完成数量',
    key: 'progress',
    render: (_, r) => (r.done === null || r.total === null ? '暂无' : `${r.done}/${r.total}`),
  },
]

/** 内容级指标列（仅内容级表挂载）——R@10(N=3) 列随 T9 精简退役（载荷
 * 字段保留）；nDCG@10 三档列不显示（显示优化 2026-12-02：载荷字段保留）。 */
const contentMetricColumns: NonNullable<TableProps<RunSummary>['columns']> = [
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
]

/** 挂载点指标列（场景级/角色级两表共用——character-closed-eval Task 7 起
 * 列组提取复用：角色行与场景行同键 p2/r2/ndcg2/hit2，两表数据不同、列同
 * 定义；scene-closed-eval Phase 4b）——缺省/恒 null → 暂无（None≠0 纪律），
 * 挂载表内恒有值口径。 */
const mountMetricColumns: NonNullable<TableProps<RunSummary>['columns']> = [
  { title: 'P@2(θ0.8)', dataIndex: 'p2', render: metricText },
  { title: 'R@2(θ0.8)', dataIndex: 'r2', render: metricText },
  { title: 'nDCG@2', dataIndex: 'ndcg2', render: metricText },
  { title: 'HitRate@2', dataIndex: 'hit2', render: metricText },
]

/** 进行中卡（eval-concurrent-runs 2026-12-14 多 run 化）：一 run 一卡，内容
 * 即原单卡的 ui-live-surface 段——标题/起跑生效配置摘要/进度条/计数文案与
 * 「查看进度明细」「取消」两按钮（每卡各自：前者切共享 live 视图到该 run，
 * 后者取消该 run）。props 最小：run 快照 + 两个回调。 */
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
            查看进度明细
          </Button>
          <Button danger size="small" onClick={() => onCancel(run.run_id)}>
            取消
          </Button>
        </Space>
      </div>
      {/* 起跑生效配置摘要（closed-run-config 2026-12）：meta 起跑即写盘，
          进行中即可展示（无终态门控）；旧 run/拉取失败 → 暂无文案 */}
      <RunConfigSummary runId={run.run_id} />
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

export default function ClosedEval() {
  const [datasets, setDatasets] = useState<DatasetInfo[]>([])
  const [datasetsError, setDatasetsError] = useState<string | null>(null)
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [runsLoading, setRunsLoading] = useState(false)
  // 历史表粒度段位（Segmented 拆表 2026-12-21；character-closed-eval
  // Task 7 扩三段位）：content | scene | character，默认内容级（存量 run
  // 全在这里）
  const [historyScope, setHistoryScope] = useState<HistoryScope>('content')
  // 历史行按评测粒度分组（Segmented 拆表）：evaluation_scope 缺席（老
  // content run）归内容级——M-1 meta 兜底后运行中 scene/character run 也
  // 带 scope
  const { contentRuns, sceneRuns, characterRuns } = useMemo(() => {
    const contentRuns: RunSummary[] = []
    const sceneRuns: RunSummary[] = []
    const characterRuns: RunSummary[] = []
    for (const r of runs) {
      ;(r.evaluation_scope === 'scene'
        ? sceneRuns
        : r.evaluation_scope === 'character'
          ? characterRuns
          : contentRuns).push(r)
    }
    return { contentRuns, sceneRuns, characterRuns }
  }, [runs])
  const visibleRuns =
    historyScope === 'content'
      ? contentRuns
      : historyScope === 'scene'
        ? sceneRuns
        : characterRuns
  const [runsError, setRunsError] = useState<string | null>(null)

  const [createOpen, setCreateOpen] = useState(false)
  const [rootPopoverOpen, setRootPopoverOpen] = useState(false)
  // per-run 配置缺省值（新建表单角标数据源；拉取失败 → null 降级占位）
  const [configDefaults, setConfigDefaults] = useState<ClosedConfigDefaults | null>(null)

  // 多进行中 run（eval-concurrent-runs 2026-12-14）：activeRuns 一 run 一卡；
  // activeRunIdsRef 是轮询集合（单定时器多 run——tick 逐 id getRun，终态逐
  // 个退出、集合清空才停表）；polledRunIds 是「曾被本页接管轮询」的 run 状态
  // （终态不移除——live 明细表 refreshTick 门控沿旧 polledRunId 语义：终态
  // 末拍与 404 写序窗口仍喂 tick，非接管 run 一次性快照）。
  const [activeRuns, setActiveRuns] = useState<RunStatus[]>([])
  const [polledRunIds, setPolledRunIds] = useState<string[]>([])
  const activeRunIdsRef = useRef<Set<string>>(new Set())
  const [submitting, setSubmitting] = useState(false)
  const [startError, setStartError] = useState<string | null>(null)
  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const pollSessionRef = useRef(0)

  const [movies, setMovies] = useState<MovieRef[]>([])
  const [moviesLoading, setMoviesLoading] = useState(false)

  const reportRequest = useRef(0)
  const [report, setReport] = useState<{ runId: string; data: ClosedEvalReport } | null>(null)
  // 进度明细视图指向的 run 及其打标策略（strategyOfRun 解析；缺省按多腿打分处理）
  const [liveRun, setLiveRun] = useState<{
    runId: string
    strategy?: ClosedStrategy
  } | null>(null)
  // liveRunRef 只供轮询回调比对 runId（不参与渲染），不带策略
  const liveRunRef = useRef<{ runId: string } | null>(null)
  // 本页起跑成功的 run 的打标策略（run_id → 表单提交值）：刚起跑的 run 还不在
  // 历史列表里，进度明细的策略从这里取（closed-direct-select 2026-12-20）
  const startedStrategiesRef = useRef<Map<string, ClosedStrategy>>(new Map())
  const [liveTick, setLiveTick] = useState(0)

  const [rootInput, setRootInput] = useState('')
  const [effectiveRoot, setEffectiveRoot] = useState<string | null>(null)
  const [applyingRoot, setApplyingRoot] = useState(false)

  const [createForm] = Form.useForm<EvalFormValues>()
  const movieMode = Form.useWatch('movieMode', createForm)
  const datasetId = Form.useWatch('dataset', createForm)
  // v2 策略化（闭环策略化 T8）：召回/排序策略清单与粒度联动
  const recallStrategies = Form.useWatch('recallStrategies', createForm)
  const rankingStrategies = Form.useWatch('rankingStrategies', createForm)
  const targetScopesWatch = Form.useWatch('targetScopes', createForm)
  const inputModalityWatch = Form.useWatch('inputModality', createForm)
  const retentionWatch = Form.useWatch('retention', createForm)
  // 置信度开关禁用判据（spec §12 定案 3）：排序策略不含相关性估计 →
  // 置信度链结构性算不出（融合 Sevi）→ disabled 且值置 false
  const relevanceChecked =
    (rankingStrategies ?? ['relevance_est', 'llm_rank']).includes(
      'relevance_est')
  // llm_rank 腿参数区显隐（统一腿 2026-12-26）：勾选 LLM排序才显示
  // 输入域/判据/输出条数三控件
  const llmRankSelected =
    (rankingStrategies ?? ['relevance_est', 'llm_rank']).includes(
      'llm_rank')
  const rerankSelected =
    (rankingStrategies ?? ['relevance_est', 'llm_rank']).includes(
      'rerank_model')
  // 直通选中（recall_order 2026-12-28）：互斥联动 + 模式提示行显隐
  const recallOrderSelected =
    (rankingStrategies ?? ['relevance_est', 'llm_rank']).includes(
      'recall_order')
  const rankFusionWatch = Form.useWatch('rankFusion', createForm)
  // 融合卡显隐（加权融合 2026-12-26）：≥2 路排序策略才有融合对象
  const fusionAvailable =
    (rankingStrategies ?? ['relevance_est', 'llm_rank']).length >= 2
  // 挂载池供给联动（spec §5.7/§12 定案 1）：粒度含挂载级 → 全局向量
  // 强制勾选且禁用取消（挂载级候选只由向量召回产出）
  const mountScopeSelected = (targetScopesWatch ?? ['content']).some(
    (s) => s === 'scene' || s === 'character')
  // 评分链参数显隐（2026-12-26）：相关性批大小/证据权重/Sf 权重/门控阈值
  // 由评分链消费——内容级评分链 = relevance_est 腿 + 挂载池打分段；两者
  // 都不在（未勾相关性估计且粒度纯全片）→ 参数整组隐藏
  const scoringChainOn = relevanceChecked || mountScopeSelected
  // 帧预算显隐（2026-12-26）：视觉证据腿专属消费（scorer 帧 parts）——
  // 需帧档位且评分链在；rerank/召回材料（relevance_material）纯文本
  // 不含帧，帧预算对其无实效
  const frameBudgetOn =
    (inputModalityWatch ?? 'plot_dialogue') === 'plot_dialogue_frame'
    && scoringChainOn
  // 筛选阈值显隐（2026-12-26）：仅 per_dir 保留策略消费（global 走
  // top_select 不读阈值；挂载级 select_mount_rows 只吃 cap）
  const selectionThresholdOn = (retentionWatch ?? 'global') === 'per_dir'

  // 标签库下拉数据源（闭环策略化 T8，spec §9.1 拍板 10a）：Modal 打开时
  // 按生效根拉一次；失败静默降级（AutoComplete 自由输入兜底=手填路径）
  const [libraryFiles, setLibraryFiles] = useState<LibraryFiles | null>(null)
  useEffect(() => {
    if (!createOpen) return
    let cancelled = false
    void (async () => {
      try {
        const res = await listLibraryFiles(effectiveRoot ?? undefined)
        if (!cancelled) setLibraryFiles(res)
      } catch {
        if (!cancelled) setLibraryFiles(null)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [createOpen, effectiveRoot])

  // 数据集 scope 联动（scene-closed-eval Phase 4b，spec §6.1；
  // character-closed-eval Task 7 泛化）：当前选中数据集的 gt 形制——场景级
  // → 粒度锁定 ['scene']（复选组禁用 + 场景数提示）、角色级 → 锁
  // ['character']（+ 角色数提示）；内容级 → 恢复默认多选；未选/清单暂缺
  // 该数据集不干预表单
  const selectedDataset = useMemo(
    () => datasets.find((d) => d.id === datasetId) ?? null,
    [datasets, datasetId],
  )
  const scopeLocked =
    selectedDataset?.scope === 'scene' || selectedDataset?.scope === 'character'

  useEffect(() => {
    if (selectedDataset === null) return
    createForm.setFieldValue('targetScopes', datasetScopeLock(selectedDataset.scope))
  }, [selectedDataset, createForm])

  /** 全量停轮询（卸载 / 集合清空）：清表 + 清集合 + 失活在途回调
   * （session bump，旧形态的竞态守卫沿用于多 run——停表后迟到的 getRun
   * 不再产生状态更新）。 */
  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      clearInterval(pollTimerRef.current)
      pollTimerRef.current = null
    }
    activeRunIdsRef.current.clear()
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

  /** 进入进度明细视图（并收起报告）。strategy 是该 run 的打标策略，由调用方经
   * strategyOfRun 解析后传入——明细表据此决定漏斗类展示按直选还是多腿打分渲染。 */
  const openLive = useCallback((runId: string, strategy: ClosedStrategy | undefined) => {
    reportRequest.current += 1
    liveRunRef.current = { runId }
    setLiveRun({ runId, strategy })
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

  /** 单 run 单次拉取：非终态 → upsert 进 activeRuns（当前 live 视图的 run
   * 才 bump liveTick）；终态 → 从集合与 activeRuns 双双移除、刷新历史，仅当
   * 该 run 正在共享 live 视图（D7=A）时自动开报告（末拍 bump + openReport）
   * ——非当前 run 的终态不覆盖报告面板。 */
  const pullRun = useCallback(
    async (runId: string, session: number) => {
      try {
        const st = await getRun(runId)
        if (pollSessionRef.current !== session) return
        if (TERMINAL_STATUSES.has(st.status)) {
          activeRunIdsRef.current.delete(runId)
          setActiveRuns((prev) => prev.filter((r) => r.run_id !== runId))
          if (activeRunIdsRef.current.size === 0) stopPolling()
          if (liveRunRef.current?.runId === runId) {
            setLiveTick((n) => n + 1)
            void openReport(runId)
          }
          void refreshRuns()
        } else {
          setActiveRuns((prev) => {
            const idx = prev.findIndex((r) => r.run_id === runId)
            if (idx === -1) return [...prev, st]
            const next = [...prev]
            next[idx] = st
            return next
          })
          if (liveRunRef.current?.runId === runId) setLiveTick((n) => n + 1)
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
    [openReport, refreshRuns, stopPolling],
  )

  /** 接管一个 run 的轮询（不撵走其他 run）：加进共享集合；定时器不在才起
   * 表（tick 逐集合 id 拉取）；表已在跑则立即单拉一次让新卡尽快出数（沿旧
   * 「起跑/采纳即首拉」节奏）。幂等：集合内已有该 id 则忽略。 */
  const beginPolling = useCallback(
    (runId: string) => {
      if (activeRunIdsRef.current.has(runId)) return
      activeRunIdsRef.current.add(runId)
      setPolledRunIds((prev) => (prev.includes(runId) ? prev : [...prev, runId]))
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

  /** 挂载池供给联动（闭环策略化 T8，spec §5.7/§12 定案 1）：粒度含挂载级
   * 而召回未勾全局向量 → 自动勾上（向量策略由 UI 锁定不可取消；本 effect
   * 保「已勾」态，复选框 disabled 锁「不可取消」）。 */
  useEffect(() => {
    if (!mountScopeSelected) return
    const current = createForm.getFieldValue('recallStrategies')
    if (Array.isArray(current) && !current.includes('vector_global')) {
      createForm.setFieldValue('recallStrategies', [...current, 'vector_global'])
    }
  }, [mountScopeSelected, createForm])

  /** 置信度依赖联动（闭环策略化 T8，spec §12 定案 3）：排序不含相关性估计
   * → 开关置关（disabled 只锁编辑，写值保「将发出的值=显示值」）。 */
  useEffect(() => {
    if (!relevanceChecked) createForm.setFieldValue('confEnabled', false)
  }, [relevanceChecked, createForm])

  /** 加权融合权重缺省表回填（加权融合 2026-12-26）：切到 weighted 时按
   * 在场策略集回填（双腿 0.9/0.1、三腿 0.8/0.1/0.1——字面十进制值，与
   * 服务端 _default_fusion_weights 同表）；策略集变化时重填。 */
  useEffect(() => {
    if (rankFusionWatch !== 'weighted' || !relevanceChecked) return
    const types = rankingStrategies ?? ['relevance_est', 'llm_rank']
    createForm.setFieldsValue({
      rankWSf: types.length > 2 ? 0.8 : 0.9,
      rankWLlm: types.includes('llm_rank') ? 0.1 : undefined,
      rankWRerank: types.includes('rerank_model') ? 0.1 : undefined,
    })
  }, [rankFusionWatch, relevanceChecked, rankingStrategies, createForm])

  /** 加权融合依赖联动（交叉校验四）：取消相关性估计 → 选择回落 rrf
   * （weighted 选项随 relevanceChecked 条件渲染离场，写值保一致性）。 */
  useEffect(() => {
    if (!relevanceChecked && rankFusionWatch === 'weighted') {
      createForm.setFieldValue('rankFusion', 'rrf')
    }
  }, [relevanceChecked, rankFusionWatch, createForm])

  // 直通互斥（recall_order 2026-12-28，服务端校验五的前置联动）：勾直通
  // =切直通模式（清其他 + 保留策略回全局——per_dir 阈值语义依赖排序分数
  // 服务端必拒）；取消直通=恢复上一非直通组合（不设阱）。排序腿不可为
  // 空：清空回落上一清单。ref 存最近非直通清单（初值=质量档 initialValue）。
  const lastComboRef = useRef<ClosedRankingStrategy['type'][]>([
    'relevance_est', 'llm_rank',
  ])
  function handleRankingChange(checked: ClosedRankingStrategy['type'][]) {
    if (checked.includes('recall_order')) {
      if (checked.length > 1) {
        createForm.setFieldValue('rankingStrategies', ['recall_order'])
        createForm.setFieldValue('retention', 'global')
      }
      return
    }
    if (checked.length === 0) {
      createForm.setFieldValue('rankingStrategies', lastComboRef.current)
      return
    }
    lastComboRef.current = checked
  }

  async function handleStart(values: EvalFormValues) {
    const selection: MovieSelection =
      values.movieMode === 'custom'
        ? { mode: 'custom', ids: values.ids ?? [] }
        : { mode: values.movieMode }
    const req: StartRunRequest = {
      dataset: values.dataset,
      movies: selection,
      library_xlsx_path: values.library_xlsx_path.trim(),
      input_modality: values.inputModality,
      // 打标粒度（scope-unification 2026-12）：initialValue + min 1 校验
      // 保证恒有值——顶层键恒发（服务端 None=全三级口径只由缺省不携带的
      // 请求承接，表单层不存在空选）
      target_scopes: values.targetScopes,
    }
    const root = rootInput.trim()
    if (root) req.dataset_root = root
    if (values.concurrency !== undefined && values.concurrency !== null) {
      req.concurrency = values.concurrency
    }
    // v2 策略化分组（闭环策略化 T8）：平铺表单值映射成策略清单组——
    // undefined/null 剔除——**0 与 false 是合法显式值必须保留**（帧预算
    // 0=纯文本臂、enabled=false 显式关，Review Focus 3）；权重三项拼
    // "a,b,c" 串；空组整组不进载荷（服务端全回落=质量档）。Collapse 收起
    // 不影响提交（面板展开过即字段常驻注册，值随提交）。
    // 面板未展开 = 字段未注册 → 兜底质量档清单（拍板 9；与面板内
    // initialValue 同值，展开后用户改动即显式清单）
    const recallTypes = values.recallStrategies ?? ['vector_global', 'llm_global']
    const rankingTypes = values.rankingStrategies ?? ['relevance_est', 'llm_rank']
    const recall = pruneEmpty<ClosedRecallConfig>({
      strategies: recallTypes.map((type) => (
        TOP_K_STRATEGIES.has(type) && values.recallTopK != null
          ? { type, top_k: values.recallTopK }
          : { type }
      )),
      multiplier: values.recallMultiplier,
      per_dir_cap: values.recallPerDirCap,
      batch_size: values.batchSize,
      frame_budget: values.frameBudget,
    })
    if (recall !== undefined) req.recall = recall
    // llm_rank 腿三参数（统一腿 2026-12-26）：缺省值不携带（服务端回落
    // 同值——gated/relevance/20，与既有载荷形状零扰动）；仅在与缺省不同
    // 或校验强制时携带——未选相关性估计必须显式 pool（交叉校验三对缺省
    // gated 同罚）
    const relevanceInList = rankingTypes.includes('relevance_est')
    // 融合策略（加权融合 2026-12-26）：weighted 且组合相关性估计才携带
    // （交叉校验四——回落联动已保显示值一致，此处再兜底）；权重全量携带
    // （选 weighted 时已按缺省表自动回填，残填项剔除交给服务端默认表）
    const fusionWeights: Record<string, number> = {}
    if (values.rankWSf != null) fusionWeights.relevance_est = values.rankWSf
    if (values.rankWLlm != null && rankingTypes.includes('llm_rank')) {
      fusionWeights.llm_rank = values.rankWLlm
    }
    if (values.rankWRerank != null && rankingTypes.includes('rerank_model')) {
      fusionWeights.rerank_model = values.rankWRerank
    }
    const ranking = pruneEmpty<ClosedRankingConfig>({
      strategies: rankingTypes.map((type) => {
        if (type !== 'llm_rank') return { type }
        const entry: ClosedRankingStrategy = { type }
        if (!relevanceInList) {
          entry.input_domain = 'pool'
        } else if (values.rankInputDomain != null
                   && values.rankInputDomain !== 'gated') {
          entry.input_domain = values.rankInputDomain
        }
        if (values.rankCriterion != null && values.rankCriterion !== 'relevance') {
          entry.criterion = values.rankCriterion
        }
        if (values.rankTopK != null) {
          entry.top_k = values.rankTopK
        }
        return entry
      }),
      retention: values.retention ?? 'global',
      rerank_model: values.rankRerankModel,
      fusion: (values.rankFusion === 'weighted' && relevanceInList
        ? { type: 'weighted', weights: fusionWeights }
        : undefined),
      max_tags: values.maxTags,
      selection_threshold: values.selectionThreshold,
      sf_weights: joinWeightTriple(values.sfA, values.sfB, values.sfC),
      gate_threshold: values.gateThreshold,
      inner_concurrency: values.innerConcurrency,
    })
    if (ranking !== undefined) req.ranking = ranking
    const confidence = pruneEmpty<ClosedConfidenceConfig>({
      enabled: values.confEnabled,
      weights: joinWeightTriple(values.confA, values.confB, values.confC),
      variance_tolerance: values.varianceTolerance,
      fusion_j: values.fusionJ,
    })
    if (confidence !== undefined) req.confidence = confidence
    // 评分臂组（closed-scorer Phase 5 起臂选择退役——v5 恒走）：组内仅
    // 相关性批大小与三腿权重两键，载荷不带 scorer 臂值键（带会在 API 层
    // 422）；权重三值为 desc/dialogue/visual，空组整组不携带（服务端
    // 回落常量缺省）
    const scorer = pruneEmpty<ClosedScorerConfig>({
      relevance_batch: values.relevanceBatch,
      scorer_evi_weights: joinWeightTriple(
        values.scorerEviA, values.scorerEviB, values.scorerEviC),
    })
    if (scorer !== undefined) req.scorer = scorer
    setSubmitting(true)
    setStartError(null)
    try {
      const { run_id } = await startRun(req)
      message.success(`已受理评测 run ${run_id}`)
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
      const res = await cancelRun(runId)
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

  /** 失败用例原地重试（eval-retry 2026-12）：入场成功即接管轮询（起跑/
   * 采纳同一条路径——run 自己翻回 running 出卡）；被拒（409 上限/400
   * 守卫明细）经既有 toast 透出，不动轮询。 */
  async function handleRetry(runId: string) {
    try {
      await retryRun(runId)
      beginPolling(runId)
      void refreshRuns()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '重试失败')
    }
  }

  const datasetOptions = datasets.map((d) => ({ value: d.id, label: d.id }))

  const actionColumns: TableProps<RunSummary>['columns'] = [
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

  // 共享 live 面板（D7=A 单份）：横幅数据源——live 视图指向的 run 在 activeRuns
  // 里取轮询实时快照，否则回落历史行（一次性快照，语义同旧单 run 形态）
  const liveActiveRun =
    liveRun === null ? null : (activeRuns.find((r) => r.run_id === liveRun.runId) ?? null)
  const liveBanner =
    liveRun === null
      ? null
      : (liveActiveRun ?? runs.find((r) => r.run_id === liveRun.runId) ?? null)

  const activeOpenedRunId = report?.runId ?? liveRun?.runId ?? null

  /** run 的打标策略（closed-direct-select 2026-12-20）：优先取历史列表对应行的
   * strategy，刚起跑、历史列表里还没有这一行时取表单提交的值；都没有（留痕缺
   * strategy 的旧 run）→ undefined，按多腿打分处理。 */
  function strategyOfRun(runId: string): ClosedStrategy | undefined {
    return runs.find((r) => r.run_id === runId)?.strategy ?? startedStrategiesRef.current.get(runId)
  }

  function toggleRun(runId: string, showLive: boolean) {
    const displayedRunId = showLive ? liveRun?.runId : report?.runId
    if (displayedRunId === runId) {
      reportRequest.current += 1
      closeLive()
      setReport(null)
    } else if (showLive) {
      openLive(runId, strategyOfRun(runId))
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
      {activeRuns.map((run) => (
        <ActiveRunCard
          key={run.run_id}
          run={run}
          onCancel={(runId) => void handleCancel(runId)}
          onDetail={(runId) => toggleRun(runId, true)}
        />
      ))}

      <section className="ui-surface">
        <div className="ui-surface-header">
          <Space size={8} align="center">
            <h2 className="ui-surface-title">评测历史</h2>
            {/* 粒度段位（Segmented 拆表 2026-12-21；Task 7 扩三段位）：标签
                带徽标计数、默认内容级——每表只挂自己口径的指标列，混合情况
                不再整列「暂无」 */}
            <Segmented
              aria-label="评测粒度"
              value={historyScope}
              onChange={(v) => setHistoryScope(v as HistoryScope)}
              options={[
                { label: `内容级 ${contentRuns.length}`, value: 'content' },
                { label: `场景级 ${sceneRuns.length}`, value: 'scene' },
                { label: `角色级 ${characterRuns.length}`, value: 'character' },
              ]}
            />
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
          columns={[
            ...historyBaseColumns,
            ...(historyScope === 'content'
              ? contentMetricColumns
              : mountMetricColumns),
            ...actionColumns,
          ]}
          dataSource={visibleRuns}
          loading={runsLoading}
          scroll={visibleRuns.length > 0 ? { x: 'max-content' } : undefined}
          rowClassName={(r) => (r.run_id === activeOpenedRunId ? 'ui-row-active' : '')}
          pagination={{ pageSize: 8, showTotal: (t) => `共 ${t} 条` }}
          locale={
            historyScope === 'content'
              ? undefined
              : {
                  emptyText: (
                    <Empty
                      description={SCOPE_EMPTY_TEXT[historyScope]}
                      image={Empty.PRESENTED_IMAGE_SIMPLE}
                    />
                  ),
                }
          }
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
                  {liveBannerText(liveBanner, liveActiveRun !== null)}
                </Typography.Text>
              </div>
            )}
            <ClosedEvalMovieTable
              runId={liveRun.runId}
              refreshTick={polledRunIds.includes(liveRun.runId) ? liveTick : undefined}
              direct={liveRun.strategy === 'direct'}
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
                // 粒度标识（scene-closed-eval Phase 4b，spec §6.1）：option
                // 渲染 id + 内容级/场景级/角色级 Tag——label 保持纯 id 串，选中回显
                // 与下拉 title 属性不受影响
                optionRender={(option) => {
                  const ds = datasets.find((d) => d.id === option.value)
                  if (ds === undefined) return null
                  return (
                    <span className="ui-nowrap">
                      {ds.id}
                      <Tag style={{ marginLeft: 8 }}>{scopeTag(ds.scope)}</Tag>
                    </span>
                  )
                }}
                placeholder="选择评测数据集"
                onChange={() => createForm.setFieldValue('ids', undefined)}
              />
            </Form.Item>
            <Form.Item
              name="library_xlsx_path"
              label="标签库"
              rules={[{ required: true, whitespace: true, message: '请选择或填写标签库 xlsx 文件路径' }]}
              extra="下拉为数据集根目录下的 xlsx；也可直接粘贴根目录外的完整路径"
            >
              <AutoComplete
                aria-label="标签库"
                options={(libraryFiles?.files ?? []).map((name) => ({
                  value: libraryFiles?.root ? `${libraryFiles.root}/${name}` : name,
                  label: name,
                }))}
                filterOption={(input, option) =>
                  String(option?.label ?? '').toLowerCase().includes(input.trim().toLowerCase())}
                placeholder="选择数据集根目录下的 xlsx，或粘贴完整路径"
              />
            </Form.Item>
            <Form.Item name="movieMode" label="影片集" initialValue="all">
              <Radio.Group
                options={[
                  { value: 'all', label: '全部' },
                  { value: 'preset10', label: '试点 10' },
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
            <Form.Item name="concurrency" label="并发度" initialValue={4}>
              <InputNumber aria-label="并发度" min={1} style={{ width: '100%' }} />
            </Form.Item>
            {/* 打标粒度（v2 起 pipeline 恒定——直选 radio 已退役，等价表达 =
                召回[full]+排序[llm_rank]+全局保留；历史行「直选」Tag 展示
                保留）。场景级/角色级数据集 → 计数提示与整组禁用
                （scene-closed-eval Phase 4b，spec §6.1；character-closed-eval
                Task 7 泛化）；内容级无 extra、保持自由多选 */}
            <Form.Item
              name="targetScopes"
              label="打标粒度"
              initialValue={['content']}
              extra={datasetScopeHint(selectedDataset)}
              rules={[{ type: 'array', required: true, min: 1, message: '请至少选择一种打标粒度' }]}
            >
              {/* 场景级/角色级数据集 → 整组禁用（值由上方 effect 按数据集
                  gt 形制锁为 ['scene']/['character']，spec 允许「禁用或只
                  保留对应粒度」——禁用不可解锁最稳）；内容级保持自由多选 */}
              <Checkbox.Group disabled={scopeLocked} options={TAG_TARGET_SCOPE_OPTIONS} />
            </Form.Item>
            {/* 输入档位与全局输出上限（输入档位默认档维持剧情+台词——评审
                定案 4）：粒度含挂载级时 recall 面板的全局向量由联动锁定 */}
            <Form.Item
              name="inputModality"
              label="输入档位"
              initialValue="plot_dialogue"
              tooltip="控制评分输入材料：relevance 腿按档位携带台词；选含关键帧档并配合评分臂证据权重（visual>0）时启用视觉腿"
            >
              <Radio.Group
                options={[
                  { value: 'plot', label: '剧情' },
                  { value: 'plot_dialogue', label: '剧情+台词' },
                  { value: 'plot_dialogue_frame', label: '剧情+台词+关键帧' },
                ]}
              />
            </Form.Item>
            <Form.Item
              name="maxTags"
              label="全局输出上限"
              extra={`${defaultBadge(configDefaults, 'max_tags')}（只控内容级；场景/角色每挂载点最多 2）`}
            >
              <InputNumber
                aria-label="全局输出上限"
                min={0}
                precision={0}
                style={{ width: '100%' }}
              />
            </Form.Item>
            {/* 策略化三折叠面板（召回/排序/置信度——v2 策略清单化） */}
            <Collapse
              size="small"
              items={[
                {
                  key: 'recall',
                  label: '召回配置',
                  children: (
                    <>
                      <Form.Item
                        name="recallStrategies"
                        label="召回策略（可多选，组合=并集池+均值分，未召回计 0）"
                        initialValue={['vector_global', 'llm_global']}
                        extra="生成式召回的生成数/最小余弦取服务端缺省（D3 不可配）"
                      >
                        {/* 挂载池供给联动（spec §5.7）：粒度含挂载级 →
                            全局向量禁用取消（effect 保「已勾」态） */}
                        <Checkbox.Group
                          aria-label="召回策略"
                          options={RECALL_STRATEGY_OPTIONS.map((o) => ({
                            ...o,
                            disabled: o.value === 'vector_global'
                              && mountScopeSelected,
                          }))}
                        />
                      </Form.Item>
                      <Form.Item
                        name="recallTopK"
                        label="Top-K"
                        tooltip="全局向量 / 全局 LLM / 分目录各策略的召回数 K（全量/生成式忽略）"
                        extra={`默认 ${configDefaults?.recall_strategies?.[0]?.top_k ?? "50"}（服务端）`}
                      >
                        <InputNumber
                          aria-label="召回 Top-K"
                          min={1}
                          max={200}
                          precision={0}
                          style={{ width: '100%' }}
                        />
                      </Form.Item>
                      {recallStrategies?.some(
                        (t) => t === 'vector_per_dir' || t === 'llm_per_dir',
                      ) && (
                      <>
                        <Form.Item
                          name="recallMultiplier"
                          label="召回倍率"
                          extra={defaultBadge(configDefaults, 'multiplier')}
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
                          extra={defaultBadge(configDefaults, 'per_dir_cap')}
                        >
                          <InputNumber
                            aria-label="单目录召回上限"
                            min={0}
                            precision={0}
                            style={{ width: '100%' }}
                          />
                        </Form.Item>
                      </>
                      )}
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
                    </>
                  ),
                },
                {
                  key: 'ranking',
                  label: '排序配置',
                  children: (
                    <>
                      <Form.Item
                        name="rankingStrategies"
                        label="排序策略（可多选）"
                        initialValue={['relevance_est', 'llm_rank']}
                        extra="LLM排序带 reason 重排；各策略专属参数见下方参数卡，多策略组合可在融合策略卡选择融合方式；召回序直通须单独使用，勾选即切换直通模式"
                      >
                        <Checkbox.Group
                          aria-label="排序策略"
                          options={[...RANK_STRATEGY_OPTIONS]}
                          onChange={handleRankingChange}
                        />
                      </Form.Item>
                      {recallOrderSelected && (
                        <div style={{
                          fontSize: 12,
                          color: 'rgba(0, 0, 0, 0.45)',
                          margin: '-8px 0 12px',
                        }}>
                          直通模式：零排序调用，最终输出 = 召回池原序前
                          M（排序分数=召回池名次分，单调降保池序落盘）；取消勾选恢复原组合
                        </div>
                      )}
                      {/* 融合卡（加权融合 2026-12-26）：≥2 路排序策略才有
                          融合对象；weighted 需组合相关性估计（交叉校验四
                          ——选项随 relevanceChecked 条件渲染）。位置紧随
                          排序策略（组合入口），保留策略再次之 */}
                      {fusionAvailable && (
                        <div style={STRATEGY_CARD_STYLE}>
                          <div style={STRATEGY_CARD_TITLE_STYLE}>融合策略</div>
                          <Form.Item
                            name="rankFusion"
                            label="融合方式"
                            initialValue="rrf"
                            tooltip="RRF=名次倒数融合（缺省，k=60）；加权融合=按权重凸组合各策略分数（score=Σ w·s——未进重排序的标签保持 Sf 原样，单一评分源取该源分数）"
                          >
                            <Radio.Group
                              aria-label="融合策略"
                              options={[
                                { value: 'rrf', label: 'RRF（缺省）' },
                                ...(relevanceChecked
                                  ? [{ value: 'weighted' as const, label: '加权融合' }]
                                  : []),
                              ]}
                            />
                          </Form.Item>
                          {rankFusionWatch === 'weighted' && relevanceChecked && (
                            <>
                              <Form.Item
                                name="rankWSf"
                                label="相关性估计权重"
                                tooltip="Sf 主分槽位权重；各策略权重和须为 1（缺省表：双腿 0.9/0.1、三腿 0.8/0.1/0.1）"
                              >
                                <InputNumber
                                  aria-label="相关性估计权重"
                                  min={0}
                                  max={1}
                                  step={0.05}
                                  style={{ width: '100%' }}
                                />
                              </Form.Item>
                              {llmRankSelected && (
                                <Form.Item name="rankWLlm" label="LLM排序权重">
                                  <InputNumber
                                    aria-label="LLM排序权重"
                                    min={0}
                                    max={1}
                                    step={0.05}
                                    style={{ width: '100%' }}
                                  />
                                </Form.Item>
                              )}
                              {rerankSelected && (
                                <Form.Item name="rankWRerank" label="Rerank排序权重">
                                  <InputNumber
                                    aria-label="Rerank排序权重"
                                    min={0}
                                    max={1}
                                    step={0.05}
                                    style={{ width: '100%' }}
                                  />
                                </Form.Item>
                              )}
                            </>
                          )}
                        </div>
                      )}
                      <Form.Item
                        name="retention"
                        label="保留策略"
                        initialValue="global"
                        tooltip="全局=按最终分降序取前 M（纯 top-M）；分目录=现有效目录保底（组头严格超阈值才具保底资格）"
                      >
                        <Radio.Group
                          aria-label="保留策略"
                          options={[
                            { value: 'global', label: '全局保留' },
                            { value: 'per_dir', label: '分目录保留' },
                          ]}
                        />
                      </Form.Item>
                      {/* 策略参数卡（加权融合 2026-12-26）：勾选即展开带
                          边框卡，各策略专属参数框进各自卡——归属一眼可辨 */}
                      {llmRankSelected && (
                        <div style={STRATEGY_CARD_STYLE}>
                          <div style={STRATEGY_CARD_TITLE_STYLE}>LLM排序参数</div>
                          {/* 输入域仅组合相关性估计时可选（交叉校验三：
                              无门控序时输入恒 pool，控件不展示） */}
                          {relevanceChecked && (
                            <Form.Item
                              name="rankInputDomain"
                              label="LLM排序输入域"
                              initialValue="gated"
                              tooltip="gated=重排过门候选；pool=重排全召回池（独立于相关性估计——不改变可产出集，只重新加权过门标签）"
                            >
                              <Radio.Group
                                aria-label="LLM排序输入域"
                                options={[
                                  { value: 'gated', label: '过门候选（gated）' },
                                  { value: 'pool', label: '全召回池（pool）' },
                                ]}
                              />
                            </Form.Item>
                          )}
                          <Form.Item
                            name="rankCriterion"
                            label="LLM排序判据"
                            initialValue="relevance"
                            tooltip="relevance=与影片内容最相关（REF 口径）；audience=普通观众最可能用来描述影片（观众认可，12-20 比较式 spike 判据）"
                          >
                            <Radio.Group
                              aria-label="LLM排序判据"
                              options={[
                                { value: 'relevance', label: '内容相关' },
                                { value: 'audience', label: '观众认可' },
                              ]}
                            />
                          </Form.Item>
                          <Form.Item
                            name="rankTopK"
                            label="LLM排序输出条数 K"
                            tooltip="重排腿输出的有序条数上限（进融合的名次信息量）；默认 20（服务端）"
                          >
                            <InputNumber
                              aria-label="LLM排序输出条数"
                              min={1}
                              max={50}
                              precision={0}
                              style={{ width: '100%' }}
                            />
                          </Form.Item>
                        </div>
                      )}
                      {rerankSelected && (
                        <div style={STRATEGY_CARD_STYLE}>
                          <div style={STRATEGY_CARD_TITLE_STYLE}>Rerank排序参数</div>
                          <Form.Item
                            name="rankRerankModel"
                            label="Rerank 模型"
                            tooltip="网关交叉编码器重排模型名（连续相关性分）；空=服务端回落 Qwen3-Rerank-4B"
                          >
                            <Input
                              aria-label="Rerank 模型"
                              placeholder="Qwen3-Rerank-4B（服务端缺省）"
                              allowClear
                            />
                          </Form.Item>
                        </div>
                      )}
                      {scoringChainOn && (
                        <div style={STRATEGY_CARD_STYLE}>
                          <div style={STRATEGY_CARD_TITLE_STYLE}>
                            相关性估计参数（评分链，挂载池打分共用）
                          </div>
                          <Form.Item
                            name="relevanceBatch"
                            label="相关性批大小"
                            tooltip="v5 relevance 腿单批打分的候选数（服务端缺省 25；慢端点下建议调小到 10，防单批流式超 300s 时限）"
                            extra={defaultBadge(configDefaults, 'relevance_batch')}
                          >
                            <InputNumber
                              aria-label="相关性批大小"
                              min={1}
                              precision={0}
                              style={{ width: '100%' }}
                            />
                          </Form.Item>
                          <WeightTripleItem
                            label="评分臂证据权重"
                            ariaPrefix="评分臂证据权重"
                            extra={`${weightsBadge(configDefaults, 'scorer_evi_weights')}（desc / dialogue / visual；visual=0 不调用视觉腿）`}
                            names={['scorerEviA', 'scorerEviB', 'scorerEviC']}
                          />
                          <WeightTripleItem
                            label="Sf 权重"
                            ariaPrefix="Sf 权重"
                            extra={weightsBadge(configDefaults, 'sf_weights')}
                            names={['sfA', 'sfB', 'sfC']}
                          />
                          <Form.Item
                            name="gateThreshold"
                            label="门控阈值"
                            tooltip="判定侧的闸门：relevance 归一分（Srel）低于此值的标签整条丢弃（0.75 ≡ relevance≥4 过门；与筛选阈值不同层——本阈值决定进池，筛选阈值决定目录保底资格）"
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
                        </div>
                      )}
                      {frameBudgetOn && (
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
                      )}
                      {selectionThresholdOn && (
                        <Form.Item
                          name="selectionThreshold"
                          label="筛选阈值"
                          tooltip="选择侧的目录保底资格线：目录内最高 Sf 严格超过此值才享有保底名额，否则该目录只走全局补足（与门控阈值不同层——门控决定标签能否进池，本阈值决定目录有无保底）"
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
                      )}
                      {/* 片内并发（2027-01 全并行拍板）：producer 锚点池 +
                          confidence 标签池共用的单一旋钮——一个值控制片内
                          全部并行度；与顶层「并发度」（影片级 worker 数）
                          不同层 */}
                      <Form.Item
                        name="innerConcurrency"
                        label="片内并发"
                        tooltip="单片内打标并行度：打分锚点与置信度标签共用此并发数（线程池大小）；顶层「并发度」是多部影片的并行数，两者独立"
                        extra={defaultBadge(configDefaults, 'inner_concurrency')}
                      >
                        <InputNumber
                          aria-label="片内并发"
                          min={1}
                          precision={0}
                          style={{ width: '100%' }}
                        />
                      </Form.Item>
                    </>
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
                        // 置信度链融合 Sevi，结构性依赖相关性估计腿（spec
                        // §12 定案 3）：排序不含 relevance_est → disabled
                        // 且值被联动 effect 置关
                        getValueProps={(value: boolean | undefined) => ({
                          checked: switchChecked(value, configDefaults?.enabled),
                        })}
                      >
                        <Switch aria-label="启用置信度计算" disabled={!relevanceChecked} />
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
              {/* 并发准入由后端全形态合计 cap 把关（409 经既有错误提示透出
                  detail）——前端不再因活跃 run 禁跑、无互斥提示 */}
              <Button type="primary" htmlType="submit" loading={submitting}>
                起跑
              </Button>
            </Space>
          </Form>
        </div>
      </Modal>
    </div>
  )
}
