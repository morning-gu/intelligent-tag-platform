// run 起跑生效配置摘要（closed-run-config 2026-12 Task 7）：
// - 自取数组件：useEffect keyed on runId（stale 响应守卫 + 卸载清理，模式同
//   页面 datasets/movies 取数），挂载即拉取——meta 起跑即写盘，进行中卡片
//   不等终态即可展示；
// - 三分组小标题（召回/排序/置信度计算）+ antd Descriptions 逐键行：label
//   中文（键 → label 映射，未知键回退原键名——后端键集演进不破前端）、值
//   原样透出不翻译（per_dir/global 等枚举照抄；布尔 → 启用/停用；0 是合法
//   显式值照抄——None≠0 纪律只在 null 侧，0 该显示就显示）；
// - config null（旧 run 未留痕）与请求失败同走「暂无（旧 run 未留痕）」：
//   辅助节静默降级不出错误横幅（摘要缺席不阻塞主视图）。
import { useEffect, useState } from 'react'
import type { JSX } from 'react'
import { Descriptions, Spin, Typography } from 'antd'
import type { DescriptionsProps } from 'antd'
import { getRunConfig, type RunConfigGroups } from '../api/eval'

/** 缺省文案：旧 run 未留痕与拉取失败共用（辅助节不区分归因，宁缺勿假）。 */
const ABSENT_TEXT = '暂无（旧 run 未留痕）'

/** 召回组键 → 中文 label（键名 = 后端 meta_config 留痕键，含不可配但留痕
 * 的 λ/生成腿/global 臂三键）。 */
const RECALL_LABELS: Record<string, string> = {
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

/** 排序组键 → 中文 label。 */
const RANKING_LABELS: Record<string, string> = {
  max_tags: 'M 上限',
  selection_threshold: '选择门槛 Z',
  sf_weights: 'Sf 权重',
  gate_threshold: '门控阈值',
  evi_weights: '证据权重',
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

/** 三分组装配：组键（RunConfigGroups 字段）+ 小标题 + 组内键 label 映射。 */
const GROUPS: ReadonlyArray<{
  key: keyof RunConfigGroups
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

export default function RunConfigSummary({ runId }: { runId: string }): JSX.Element {
  // undefined = 在途（Spin）；null = 旧 run 未留痕/拉取失败（同文案）；对象 = 有留痕
  const [config, setConfig] = useState<RunConfigGroups | null | undefined>(undefined)

  useEffect(() => {
    let cancelled = false
    setConfig(undefined)
    getRunConfig(runId)
      .then((res) => {
        if (!cancelled) setConfig(res.config)
      })
      .catch(() => {
        // 静默降级：失败与 null 同文案（辅助节，不升格为错误横幅）
        if (!cancelled) setConfig(null)
      })
    return () => {
      cancelled = true
    }
  }, [runId])

  return (
    <div
      data-testid="run-config-summary"
      style={{ display: 'flex', flexDirection: 'column', gap: 10, marginBottom: 12 }}
    >
      <Typography.Title level={5} className="ui-section-heading">
        起跑配置
      </Typography.Title>
      {config === undefined ? (
        <Spin size="small" />
      ) : config === null ? (
        <Typography.Text type="secondary">{ABSENT_TEXT}</Typography.Text>
      ) : (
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
        ))
      )}
    </div>
  )
}
