// 纯 SVG 生产漏斗图。每个环节的
// band 宽度 ∝ 数量/原始生成（零数量给 4px 占位短条，左侧仍标真实数字，
// 形状不撒谎）；右侧标上一环节→本环节的保留率，图下补两个非相邻分母
// 口径（Judge 按送评数计算通过率、最终生产保留率）。null 比率「暂无」。
import type { JudgeFunnel } from '../api/evalOpen'

const COLORS = [
  '#3b5bdb',
  '#4c6ef5',
  '#5c7cfa',
  '#748ffc',
  '#91a7ff',
  '#adc0ff',
  '#c5d4ff',
  '#dde6ff',
]
const ZERO_COLOR = '#e2e6ed'

function percent(value: number | null): string {
  return value === null ? '暂无' : `${(value * 100).toFixed(1)}%`
}

interface Stage {
  label: string
  value: number
  /** 左侧数量行：保留/上游；首环节只有绝对数 */
  fraction: string
  /** 上一环节→本环节保留率（首环节无） */
  rate: number | null
  rateLabel: string
}

function stages(f: JudgeFunnel): Stage[] {
  const before = f.cluster_before_judge
  const legacyCluster = !before && f.cluster_kept !== undefined
  const judgeInput = f.judge_input ?? (before ? f.cluster_kept : undefined) ?? f.merged
  const dedupInput = f.semantic_dedup_input ?? (before ? f.judge_passed : f.cluster_kept) ?? f.judge_passed
  const rankInput = f.semantic_dedup_kept ?? dedupInput
  const cluster = f.cluster_kept === undefined ? [] : [{
    label: before ? '聚类后送评' : '聚类后保留',
    value: f.cluster_kept,
    fraction: `${f.cluster_kept} / ${before ? f.merged : f.judge_passed}`,
    rate: f.cluster_keep_rate ?? null,
    rateLabel: '聚类保留率',
  }]
  return [
    { label: '原始生成', value: f.raw, fraction: `${f.raw}`, rate: null, rateLabel: '' },
    {
      label: legacyCluster ? '送审候选' : '合并保留',
      value: f.merged,
      fraction: `${f.merged} / ${f.raw}`,
      rate: f.merge_keep_rate,
      rateLabel: legacyCluster ? '送审保留率' : '合并保留率',
    },
    ...(before ? cluster : []),
    {
      label: 'Judge 返回',
      value: f.verdicts,
      fraction: `${f.verdicts} / ${judgeInput}`,
      rate: f.judge_coverage,
      rateLabel: '返回覆盖率',
    },
    {
      label: 'Judge 通过',
      value: f.judge_passed,
      fraction: `${f.judge_passed} / ${f.verdicts}`,
      rate: f.judge_pass_rate_scored,
      rateLabel: '按已评分候选',
    },
    ...(before ? [] : cluster),
    ...(f.semantic_dedup_kept === undefined
      ? []
      : [
          {
            label: '语义判重后保留',
            value: f.semantic_dedup_kept,
            fraction: `${f.semantic_dedup_kept} / ${dedupInput}`,
            rate: f.semantic_dedup_keep_rate ?? null,
            rateLabel: '判重保留率',
          },
        ]),
    {
      label: '排序配额保留',
      value: f.rank_kept,
      fraction: `${f.rank_kept} / ${rankInput}`,
      rate: f.rank_keep_rate,
      rateLabel: '配额保留率',
    },
    {
      label: '最终生产保留',
      value: f.final,
      fraction: `${f.final} / ${f.rank_kept}`,
      rate: f.dir_mount_rate,
      rateLabel: '挂载成功率',
    },
  ]
}

// 几何：左标签列 0–150，漏斗中心 340、最大半宽 150，右侧比率列 510 起。
const ROW_H = 44
const BAND_H = 34
const PAD_TOP = 8
const CX = 340
const MAX_HALF = 148
const MIN_HALF = 4
const RIGHT_X = 508
const WIDTH = 760

export default function FunnelChart({ funnel }: { funnel: JudgeFunnel }) {
  const rows = stages(funnel)
  const height = PAD_TOP + rows.length * ROW_H + 4
  const base = Math.max(1, ...rows.map((s) => s.value))
  const half = (value: number) => Math.max(MIN_HALF, Math.min(MAX_HALF, (MAX_HALF * value) / base))
  const summary = `生产数量漏斗：` + rows.map((s) => `${s.label} ${s.value}`).join(' → ')
  return (
    <div className="ui-subpanel" style={{ display: 'grid', gap: 8 }}>
      <svg
        viewBox={`0 0 ${WIDTH} ${height}`}
        role="img"
        aria-label={summary}
        style={{
          width: '100%',
          maxWidth: WIDTH,
          height: 'auto',
          fontFamily: 'inherit',
          fontVariantNumeric: 'tabular-nums',
        }}
      >
        <title>{summary}</title>
        {rows.map((stage, i) => {
          const y0 = PAD_TOP + i * ROW_H
          const y1 = y0 + BAND_H
          const topHw = half(rows[i - 1]?.value ?? stage.value)
          const botHw = half(stage.value)
          const color = stage.value === 0 ? ZERO_COLOR : COLORS[i] ?? COLORS[COLORS.length - 1]
          const points = `${CX - topHw},${y0} ${CX + topHw},${y0} ${CX + botHw},${y1} ${CX - botHw},${y1}`
          return (
            <g key={stage.label}>
              <polygon points={points} fill={color} />
              <text
                x={144}
                y={y0 + 14}
                textAnchor="end"
                fontSize={12}
                fontWeight={600}
                fill="#111827"
              >
                {stage.label}
              </text>
              <text
                x={144}
                y={y0 + 29}
                textAnchor="end"
                fontSize={11}
                fill="#6b7280"
              >
                {stage.fraction}
              </text>
              {i > 0 && (
                <text
                  x={RIGHT_X}
                  y={y0 + 21}
                  fontSize={12}
                  fontWeight={stage.rate === 0 ? 600 : 500}
                  fill={stage.rate === 0 ? '#dc2626' : '#4b5563'}
                >
                  {`${percent(stage.rate)} · ${stage.rateLabel}`}
                </text>
              )}
            </g>
          )
        })}
      </svg>
      <small className="ui-num" style={{ color: 'var(--ink-muted)', fontSize: 12 }}>
        {funnel.stage1_merged !== undefined &&
          `一阶段聚类保留率 ${percent(funnel.stage1_cluster_keep_rate ?? null)}（${funnel.stage1_kept}/${funnel.stage1_merged}） · `}
        {`Judge 通过率（按${funnel.cluster_before_judge ? '送评候选' : '合并候选'}）${percent(funnel.judge_pass_rate)} · 最终生产保留率 ${percent(funnel.final_keep_rate)}（${funnel.final}/${funnel.raw}）`}
      </small>
    </div>
  )
}
