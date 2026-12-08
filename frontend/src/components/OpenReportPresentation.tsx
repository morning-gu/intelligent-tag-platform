import { Space, Table, Tag, Typography, type TableProps } from 'antd'
import type { ReactNode } from 'react'
import type { DimensionScore, OpenEvalReport, QualityMetrics } from '../api/evalOpen'
import { formatOpenScore, OPEN_SCORE_DIMENSIONS } from '../shared/openScoring'
import FunnelChart from './FunnelChart'
import OpenDropReasons from './OpenDropReasons'

const NA = '暂无'

function average(value: number | null | undefined): string {
  return value === null || value === undefined ? NA : `${value.toFixed(2)} / 4`
}

interface ScoreDistributionRow {
  key: string
  title: string
  scored: number
  average: number | null
  distribution: number[]
  undetermined: number
}

export function reviewDistribution(metrics: QualityMetrics): ScoreDistributionRow[] {
  return OPEN_SCORE_DIMENSIONS.map(({ key, title }) => {
    const row = metrics[key]
    return {
      key, title, average: row.average, distribution: row.distribution,
      scored: row.evaluated_tags - row.undetermined, undetermined: row.undetermined,
    }
  })
}

const scoreDistributionColumns: TableProps<ScoreDistributionRow>['columns'] = [
  { title: '评分维度', dataIndex: 'title', width: 160 },
  { title: '评分条数', dataIndex: 'scored', width: 92, align: 'right' },
  { title: '均分', render: (_, row) => average(row.average), width: 96, align: 'right' },
  ...Array.from({ length: 5 }, (_, score) => ({
    key: `score-${score}`,
    title: `${score} 分`,
    render: (_: unknown, row: ScoreDistributionRow) => row.distribution[score] ?? '—',
    width: 64, align: 'right' as const,
  })),
  { title: '无法判断', dataIndex: 'undetermined', width: 96, align: 'right' },
]

export function OpenScoreDistribution({ rows }: { rows: ScoreDistributionRow[] }) {
  return <Table<ScoreDistributionRow> rowKey="key" columns={scoreDistributionColumns}
    dataSource={rows} size="small" pagination={false} scroll={{ x: 764 }} />
}

function formatValueBreakdown(
  dimensions: DimensionScore['dimensions'],
): string | null {
  if (!dimensions) return null
  const p = dimensions.presentation?.score
  const s = dimensions.search?.score
  const r = dimensions.recommendation?.score
  return `呈现 ${formatOpenScore(p)} · 搜索 ${formatOpenScore(s)} · 推荐 ${formatOpenScore(r)}`
}

function formatJudgeValueBreakdown(scores: Record<string, number> | undefined): string {
  if (!scores) return ''
  const p = scores.presentation
  const s = scores.search
  const r = scores.recommendation
  if (p === undefined && s === undefined && r === undefined) return ''
  return `呈现 ${formatOpenScore(p)} · 搜索 ${formatOpenScore(s)} · 推荐 ${formatOpenScore(r)}`
}

/** 同一维的独立评审与生产 Judge 放在同一列。 */
export function OpenScoreCell({ rating, judgeScore, judgeValueScores, showReview = true }: {
  rating?: DimensionScore | null
  judgeScore?: number | null
  judgeValueScores?: Record<string, number>
  showReview?: boolean
}) {
  const breakdown = formatValueBreakdown(rating?.dimensions)
  const judgeBreakdown = formatJudgeValueBreakdown(judgeValueScores)
  return (
    <Space orientation="vertical" size={2}>
      {showReview && (
        <>
          <Space size={4}>
            <Typography.Text type="secondary">评审</Typography.Text>
            <Typography.Text strong>{formatOpenScore(rating?.score, true)}</Typography.Text>
          </Space>
          {breakdown && <Typography.Text type="secondary">{breakdown}</Typography.Text>}
          {rating?.reason && <Typography.Text type="secondary">{rating.reason}</Typography.Text>}
        </>
      )}
      <Space size={4}>
        <Typography.Text type="secondary">Judge</Typography.Text>
        <Typography.Text strong>{formatOpenScore(judgeScore, true)}</Typography.Text>
      </Space>
      {judgeBreakdown && <Typography.Text type="secondary">{judgeBreakdown}</Typography.Text>}
    </Space>
  )
}

export function OpenLabelIdentity({ group, name, description }: {
  group: string
  name: ReactNode
  description?: string | null
}) {
  return (
    <Space orientation="vertical" size={0}>
      <Space size={4}>
        <Tag>{group}</Tag>
        <Typography.Text strong>{name}</Typography.Text>
      </Space>
      {description && <Typography.Text type="secondary">{description}</Typography.Text>}
    </Space>
  )
}

export function OpenJudgeSection({ judge, showTitle = true }: {
  judge: OpenEvalReport['judge']
  showTitle?: boolean
}) {
  const judgeScoreRows = OPEN_SCORE_DIMENSIONS.map(({ key, title }) => {
    const row = judge.scores[key]
    return {
      key, title, average: row?.average ?? null, distribution: row?.distribution ?? [],
      scored: row?.n ?? 0, undetermined: row?.null ?? 0,
    }
  })
  return (
    <section aria-label="judge 审计">
      {showTitle && <Typography.Title level={5}>judge 审计与生产漏斗</Typography.Title>}
      <Space orientation="vertical" style={{ display: 'flex' }}>
        {judge.funnel ? (
          <FunnelChart funnel={judge.funnel} />
        ) : (
          <Typography.Text>数量漏斗 {NA}</Typography.Text>
        )}
        <Typography.Text>
          库内分档：
          {Object.entries(judge.bands).map(([band, count]) => `${band} ${count}`).join(' / ') || NA}
        </Typography.Text>
        <OpenScoreDistribution rows={judgeScoreRows} />
        <OpenDropReasons reasons={Object.entries(judge.dropped).map(([reason, count]) => ({ reason, count }))} />
      </Space>
    </section>
  )
}
