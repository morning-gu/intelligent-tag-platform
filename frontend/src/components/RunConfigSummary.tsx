// run 起跑生效配置摘要（closed-run-config 2026-12 Task 7 + ui-batch
// 2026-12-16 折叠改造）：
// - 自取数组件：useEffect keyed on runId（stale 响应守卫 + 卸载清理，模式同
//   页面 datasets/movies 取数），挂载即拉取——meta 起跑即写盘，进行中卡片
//   不等终态即可展示；档位与 config 同一响应，effect 同步存 input_modality
//   （换 run 重拉前重置，旧档位 Tag 不残留；失败回落 null 不渲染 Tag）；
// - antd Collapse 单面板默认收起（不传 activeKey）：header = 「起跑配置」
//   文本 + 档位 Tag（input_modality 有留痕才渲染，中文映射与历史表格列同源
//   shared/labels）；展开体 = 档位行置顶 + 既有分组渲染——三分支语义不变
//   （undefined → Spin；null → 「暂无（旧 run 未留痕）」；对象 → 档位行 +
//   分组），Collapse 未激活面板内容不渲染（懒挂载，收纳常驻展开占屏）；
// - 分组小标题（召回/排序/置信度计算/评分臂）+ antd Descriptions 逐键行：
//   label 中文（键 → label 映射，未知键回退原键名——后端键集演进不破前端）、
//   值原样透出不翻译（per_dir/global 等枚举照抄；布尔 → 启用/停用；0 是合法
//   显式值照抄——None≠0 纪律只在 null 侧，0 该显示就显示）；
// - 顶层打标粒度行（scope-unification 2026-12）：config.target_scopes 是
//   顶层键不属四分组——与输入档位行同区置顶，list → SCOPE_LABELS 中文
//   映射 join「、」（未知值回退原值）；老 run 缺键 / null（None=全三级
//   口径）→ 整行不渲染，不落「暂无」占位；
// - 顶层打标策略行（整库直选对照臂 2026-12-20）：config.strategy 同为顶层键
//   不属四分组——紧随档位行；留痕缺键 / null 的旧 run 回退 pipeline（当时
//   只有「多腿打分」一种策略，兼容红线：缺键即多腿打分），再查
//   STRATEGY_LABELS 中文映射（与起跑表单单选同源复用；历史列表的直选
//   标签是固定短文案，不经此映射；词表外值回退原值）。与粒度行不同，
//   该行恒渲染——策略没有「缺席」态；
// - 整库直选 run（strategy=direct）不渲染多腿打分四分组与打标粒度行
//   （2026-12-21）：直选候选池恒为内容级，produce 在策略分派处即返回，
//   recall/ranking/confidence/scorer 与 target_scopes 均不消费（起跑表单
//   同口径置灰）——meta 留痕这些键只为配置完整快照，照排会误导；顶层
//   只剩输入档位 + 打标策略两行（档位仍生效：直选内容文本按档位渲染）；
// - config null（旧 run 未留痕）与请求失败同走「暂无（旧 run 未留痕）」：
//   辅助节静默降级不出错误横幅（摘要缺席不阻塞主视图）。
import { useEffect, useState } from 'react'
import type { JSX } from 'react'
import { Collapse, Descriptions, Space, Spin, Tag, Typography } from 'antd'
import type { DescriptionsProps } from 'antd'
import { getRunConfig, type ClosedStrategy, type RunConfigGroups } from '../api/eval'
import {
  RETENTION_LABELS,
  SCOPE_LABELS,
  STRATEGY_LABELS,
  inputModalityText,
  rankStrategiesText,
  rankingFusionText,
  recallStrategiesText,
} from '../shared/labels'

/** 缺省文案：旧 run 未留痕与拉取失败共用（辅助节不区分归因，宁缺勿假）。 */
const ABSENT_TEXT = '暂无（旧 run 未留痕）'

/** 召回组键 → 中文 label（键名 = 后端 meta_config 留痕键；v2 策略化
 * （闭环策略化 T8/T9）新增 strategies/retention/rrf_k——v1 留痕键保留，
 * 旧 run 照常渲染）。 */
const RECALL_LABELS: Record<string, string> = {
  strategies: '召回策略',
  mode: '召回模式',
  multiplier: '召回倍数 R',
  per_dir_cap: '单目录上限 T_D',
  batch_size: '分批大小 G',
  frame_budget: '帧预算',
  generate_recall: '生成腿开关',
  generate_recall_count: '生成词数',
  generate_recall_min_cos: '映射余弦下限',
  recall_lambda: '召回批次系数 λ',
  recall_top_k_per_type: '全局 top-k',
}

/** 排序组键 → 中文 label（v2 新增 strategies/retention/rrf_k/fusion；
 * 片内并发 2026-12：inner_concurrency 为单影片锚点级并发的最大工作数）。 */
const RANKING_LABELS: Record<string, string> = {
  strategies: '排序策略',
  retention: '保留策略',
  rrf_k: 'RRF k',
  rerank_model: 'Rerank 模型',
  fusion: '融合策略',
  max_tags: 'M 上限',
  selection_threshold: '选择门槛 Z',
  sf_weights: 'Sf 权重',
  gate_threshold: '门控阈值',
  evi_weights: '证据权重',
  inner_concurrency: '片内并发',
}

/** 置信度组键 → 中文 label。 */
const CONFIDENCE_LABELS: Record<string, string> = {
  enabled: '置信度计算',
  weights: '置信度权重',
  variance_tolerance: '波动容忍 b',
  fusion_j: '融合系数 j',
}

/** 评分臂组键 → 中文 label（closed-scorer 2026-12：scorer/relevance_
 * batch/evi_weights——键名 = 后端 meta_config scorer 组留痕键，组内
 * evi_weights 为 desc/dialogue/visual 三腿权重）。Phase 5（2026-12-16）
 * 起臂选择退役、v5 恒走，但 scorer 键保留：新 run 恒留痕 "v5"、旧 run
 * 为 "legacy"——读侧两种值照常渲染（旧 run 兼容），`GROUPS` 过滤不动
 * （旧 run 无 scorer 组则整节不渲染）。 */
const SCORER_LABELS: Record<string, string> = {
  scorer: '评分臂',
  relevance_batch: '相关性批大小',
  evi_weights: '评分臂证据权重',
}

/** 三分组装配：组键（RunConfigGroups 的分组字段——顶层 target_scopes
 * 粒度键与 strategy 打标策略键（整库直选对照臂 2026-12-20）不属分组，
 * Exclude 排除，避免其 string[] / 字符串值混入组键索引联合）+
 * 小标题 + 组内键 label 映射。 */
const GROUPS: ReadonlyArray<{
  key: Exclude<keyof RunConfigGroups, 'target_scopes' | 'strategy' | 'version'>
  title: string
  labels: Record<string, string>
}> = [
  { key: 'recall', title: '召回配置', labels: RECALL_LABELS },
  { key: 'ranking', title: '排序配置', labels: RANKING_LABELS },
  { key: 'confidence', title: '置信度计算配置', labels: CONFIDENCE_LABELS },
  { key: 'scorer', title: '评分臂配置', labels: SCORER_LABELS },
]

/** 值 → 展示串：布尔 启用/停用；null/undefined → 暂无（留痕键全量落盘，
 * 此为防御兜底——None≠0）；其余原样 String（数值/逗号串不翻译不复权）。 */
function valueText(value: unknown): string {
  if (typeof value === 'boolean') return value ? '启用' : '停用'
  if (value === null || value === undefined) return '暂无'
  return String(value)
}

/** 打标策略 → 展示串：留痕缺键 / null（旧 run）回退 pipeline——该字段出现
 * 前只有「多腿打分」一种策略，缺键即多腿打分（兼容红线）；再查
 * STRATEGY_LABELS，词表外的值回退原值（照抄不吞行，同未知键回退纪律）。 */
function strategyText(strategy: ClosedStrategy | null | undefined): string {
  const key = strategy ?? 'pipeline'
  return STRATEGY_LABELS[key] ?? key
}

/** 组对象 → Descriptions items（Object.entries 保序逐键，未知键回退原键名）。 */
function groupItems(
  group: Record<string, unknown>,
  labels: Record<string, string>,
): DescriptionsProps['items'] {
  return Object.entries(group).map(([key, value]) => ({
    key,
    label: labels[key] ?? key,
    children: valueText(value),
  }))
}

/** v2 各组的键 → 中文 label（闭环策略化 T9）：复用四组既有映射（T8 起
 * 组内已带 strategies/retention/rrf_k 的 v2 键），scorer 组并入排序配置。 */
const V2_GROUP_LABELS: Record<'recall' | 'ranking' | 'confidence' | 'scorer', Record<string, string>> = {
  recall: RECALL_LABELS,
  ranking: RANKING_LABELS,
  confidence: CONFIDENCE_LABELS,
  scorer: SCORER_LABELS,
}

/** v2 各组不渲染的 v1 遗留键（终评 I4）：meta_config 在 v2 形态下仍把
 * mode/generate_recall 按 settings 现值落盘（round-trip 全集），但 v2
 * 策略链不消费——渲染它们与策略清单自相矛盾，摘要侧忽略。 */
const V2_IGNORED_KEYS: Record<'recall' | 'ranking' | 'confidence' | 'scorer', ReadonlySet<string>> = {
  recall: new Set(['mode', 'generate_recall']),
  ranking: new Set(),
  confidence: new Set(),
  scorer: new Set(),
}

/** v2 各组 Descriptions items（组内键缺失 → 行缺省不渲染）。 */
function v2GroupItemsOf(
  group: Record<string, unknown> | undefined,
  key: 'recall' | 'ranking' | 'confidence' | 'scorer',
): DescriptionsProps['items'] {
  if (group == null || typeof group !== 'object') return []
  return Object.entries(group)
    .filter(([k]) => !V2_IGNORED_KEYS[key].has(k))
    .map(([k, value]) => ({
    key: k,
    label: V2_GROUP_LABELS[key][k] ?? k,
    children: k === 'strategies' && key === 'recall'
      ? recallStrategiesText(value)
      : k === 'strategies' && key === 'ranking'
        ? rankStrategiesText(value)
        : k === 'fusion' && key === 'ranking'
          ? rankingFusionText(value)
          : k === 'retention'
            ? (RETENTION_LABELS[String(value)] ?? String(value))
            : valueText(value),
  }))
}

export default function RunConfigSummary({ runId }: { runId: string }): JSX.Element {
  // undefined = 在途（Spin）；null = 旧 run 未留痕/拉取失败（同文案）；对象 = 有留痕
  const [config, setConfig] = useState<RunConfigGroups | null | undefined>(undefined)
  // 输入档位（同一响应透出，独立于 config 分组——null 只影响 header Tag 与
  // 档位行回退「暂无」，不改变 config 三分支）
  const [inputModality, setInputModality] = useState<string | null>(null)
  // 模型名称（闭环策略化 T9：getRunConfig 顶层 llm_model 透出——v2 布局的
  // 基础配置组行；null/老 run → 「暂无」）
  const [llmModel, setLlmModel] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setConfig(undefined)
    setInputModality(null)
    setLlmModel(null)
    getRunConfig(runId)
      .then((res) => {
        if (!cancelled) {
          setConfig(res.config)
          setInputModality(res.input_modality)
          setLlmModel(res.llm_model)
        }
      })
      .catch(() => {
        // 静默降级：失败与 null 同文案（辅助节，不升格为错误横幅）
        if (!cancelled) setConfig(null)
      })
    return () => {
      cancelled = true
    }
  }, [runId])

  // 整库直选 run：多腿打分四分组与打标粒度行不渲染（口径见文件头说明；
  // config 未落地时 false——分支只在对象态参与渲染）
  const isDirect = config?.strategy === 'direct'
  // v2 策略化（闭环策略化 T9）：version=2 → 四组布局（基础配置/召回配置/
  // 排序配置/置信度配置，scorer 组并入排序配置）；缺省（v1 旧 run）→
  // 既有布局逐字节不变
  const isV2 = config?.version === 2

  return (
    <div
      data-testid="run-config-summary"
      style={{ display: 'flex', flexDirection: 'column', gap: 10, marginBottom: 12 }}
    >
      <Collapse
        size="small"
        items={[
          {
            key: 'config',
            label: (
              <Space size={8}>
                <span>起跑配置</span>
                {inputModality !== null && <Tag>{inputModalityText(inputModality)}</Tag>}
              </Space>
            ),
            children: config === undefined ? (
              <Spin size="small" />
            ) : config === null ? (
              <Typography.Text type="secondary">{ABSENT_TEXT}</Typography.Text>
            ) : isV2 && !isDirect ? (
              // v2 四组布局（闭环策略化 T9）：基础配置（模型名称/档位/策略/
              // 粒度/M 上限）+ 召回配置 + 排序配置（scorer 组并入）+ 置信度配置
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                {([
                  {
                    title: '基础配置',
                    items: [
                      { key: 'llm_model', label: '模型名称', children: llmModel ?? '暂无' },
                      { key: 'input_modality', label: '输入档位', children: inputModalityText(inputModality) },
                      { key: 'strategy', label: '打标策略', children: strategyText(config.strategy) },
                      ...(Array.isArray(config.target_scopes) && config.target_scopes.length > 0
                        ? [{
                            key: 'target_scopes',
                            label: '打标粒度',
                            children: config.target_scopes
                              .map((scope) => SCOPE_LABELS[scope] ?? scope)
                              .join('、'),
                          }]
                        : []),
                      { key: 'max_tags', label: 'M 上限', children: valueText((config.ranking as Record<string, unknown> | undefined)?.max_tags) },
                    ],
                  },
                  {
                    title: '召回配置',
                    items: v2GroupItemsOf(config.recall as Record<string, unknown> | undefined, 'recall'),
                  },
                  {
                    title: '排序配置',
                    items: [
                      // M 上限已上移基础配置组（避免重复行）
                      ...((v2GroupItemsOf(config.ranking as Record<string, unknown> | undefined, 'ranking') ?? [])
                        .filter((item) => item?.key !== 'max_tags')),
                      ...(v2GroupItemsOf(config.scorer as Record<string, unknown> | undefined, 'scorer') ?? []),
                    ],
                  },
                  {
                    title: '置信度配置',
                    items: v2GroupItemsOf(config.confidence as Record<string, unknown> | undefined, 'confidence'),
                  },
                ] as ReadonlyArray<{ title: string; items: DescriptionsProps['items'] }>).map(
                  (group) => (
                    <div key={group.title} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                      <Typography.Text strong style={{ fontSize: 12.5 }}>
                        {group.title}
                      </Typography.Text>
                      <Descriptions
                        size="small"
                        column={{ xs: 1, md: 2, xl: 3 }}
                        items={group.items}
                      />
                    </div>
                  ),
                )}
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                {/* 档位行置顶（ui-batch 2026-12-16）：label 输入档位，null
                 * 回退「暂无」；随后既有分组渲染原样 */}
                <Descriptions
                  size="small"
                  column={{ xs: 1, md: 2, xl: 3 }}
                  items={[
                    {
                      key: 'input_modality',
                      label: '输入档位',
                      children: inputModalityText(inputModality),
                    },
                    // 顶层 strategy（整库直选对照臂 2026-12-20）不属四分组：
                    // 紧随档位行，恒渲染——留痕缺键 / null 的旧 run 回退
                    // 「多腿打分」（缺键即多腿打分），词表外值回退原值
                    {
                      key: 'strategy',
                      label: '打标策略',
                      children: strategyText(config.strategy),
                    },
                    // 顶层 target_scopes（scope-unification 2026-12）不属四
                    // 分组：与档位行同区置顶；list → SCOPE_LABELS 中文 join
                    // （未知值回退原值——词表演进不破渲染）；老 run 缺键 /
                    // null（None=全三级）→ 整行不渲染，不落「暂无」占位；
                    // 直选 run 不渲染（候选池恒内容级，produce 策略分派处
                    // 即返回，粒度不生效——起跑表单同口径置灰）
                    ...(!isDirect &&
                    Array.isArray(config.target_scopes) &&
                    config.target_scopes.length > 0
                      ? [
                          {
                            key: 'target_scopes',
                            label: '打标粒度',
                            children: config.target_scopes
                              .map((scope) => SCOPE_LABELS[scope] ?? scope)
                              .join('、'),
                          },
                        ]
                      : []),
                  ]}
                />
                {/* 多腿打分四分组：直选 run 整节不渲染（meta 留痕只为配置
                 * 完整快照，直选不消费——照排误导）；词表外 strategy 值按
                 * 非 direct 处理，照常渲染 */}
                {!isDirect &&
                  GROUPS.filter((group) => config[group.key] !== undefined).map((group) => (
                  <div key={group.key} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <Typography.Text strong style={{ fontSize: 12.5 }}>
                      {group.title}
                    </Typography.Text>
                    <Descriptions
                      size="small"
                      column={{ xs: 1, md: 2, xl: 3 }}
                      // 组键缺失（合法 meta JSON 但 config 只带部分组）→ 空组兜底
                      // 不抛（Object.entries(undefined) TypeError 会连带无 error
                      // boundary 的宿主页整页卸载）
                      items={groupItems(config[group.key] ?? {}, group.labels)}
                    />
                  </div>
                ))}
              </div>
            ),
          },
        ]}
      />
    </div>
  )
}
