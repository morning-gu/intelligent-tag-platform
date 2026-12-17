import { Space, Table, Tag, Typography, type TableProps } from 'antd'
import type { ReactNode } from 'react'
import type { DimensionScore, OpenEvalReport, QualityMetrics } from '../api/evalOpen'
import { formatOpenScore, OPEN_SCORE_DIMENSIONS } from '../shared/openScoring'
import FunnelChart from './FunnelChart'
import OpenDropReasons from './OpenDropReasons'

const NA = '暂无'

function average(value: number | null | undefined): string {
  return value === null || value === undefined ? NA : `${value.toFixed(2)} / 5`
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
      key,
      title,
      average: row.average,
      distribution: row.distribution,
      scored: row.evaluated_tags - row.undetermined,
      undetermined: row.undetermined,
    }
  })
}

const scoreDistributionColumns: TableProps<ScoreDistributionRow>['columns'] = [
  {
    title: '评分维度',
    dataIndex: 'title',
    width: 160,
    render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
  },
  { title: '评分条数', dataIndex: 'scored', width: 92, align: 'right' },
  {
    title: '均分',
    render: (_, row) => <Typography.Text strong>{average(row.average)}</Typography.Text>,
    width: 96,
    align: 'right',
  },
  ...Array.from({ length: 5 }, (_, score) => ({
    key: `score-${score}`,
    title: `${score + 1} 分`,
    render: (_: unknown, row: ScoreDistributionRow) => row.distribution[score] ?? '—',
    width: 64,
    align: 'right' as const,
  })),
  { title: '无法判断', dataIndex: 'undetermined', width: 96, align: 'right' },
]

export function OpenScoreDistribution({ rows }: { rows: ScoreDistributionRow[] }) {
  return (
    <Table<ScoreDistributionRow>
      rowKey="key"
      columns={scoreDistributionColumns}
      dataSource={rows}
      size="small"
      pagination={false}
      scroll={{ x: 764 }}
    />
  )
}

export function formatValueBreakdown(dimensions: DimensionScore['dimensions']): string | null {
  if (!dimensions) return null
  const p = dimensions.presentation?.score
  const s = dimensions.search?.score
  const r = dimensions.recommendation?.score
  return `呈现 ${formatOpenScore(p)} · 搜索 ${formatOpenScore(s)} · 推荐 ${formatOpenScore(r)}`
}

export function formatJudgeValueBreakdown(scores: Record<string, number> | undefined): string {
  if (!scores) return ''
  const p = scores.presentation
  const s = scores.search
  const r = scores.recommendation
  if (p === undefined && s === undefined && r === undefined) return ''
  return `呈现 ${formatOpenScore(p)} · 搜索 ${formatOpenScore(s)} · 推荐 ${formatOpenScore(r)}`
}

/** 折叠态单元格仅展示简洁数值分（独立评审分 + 可选 Judge 参考分），详细理由与分项移入展开详情。 */
export function OpenScoreCell({
  rating,
  judgeScore,
}: {
  rating?: DimensionScore | null
  judgeScore?: number | null
}) {
  return (
    <div className="ui-num" style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Typography.Text strong style={{ fontSize: 12.5 }}>
        {`独立评审 ${formatOpenScore(rating?.score, true)}`}
      </Typography.Text>
      {judgeScore !== undefined && judgeScore !== null && (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {`生成时评分 ${formatOpenScore(judgeScore, true)}`}
        </Typography.Text>
      )}
    </div>
  )
}

export function OpenLabelIdentity({
  group,
  name,
  description,
}: {
  group: string
  name: ReactNode
  description?: string | null
}) {
  const tagColor = group === '命中' ? 'geekblue' : group === '新词' ? 'purple' : 'default'
  return (
    <Space orientation="vertical" size={2}>
      <Space size={6} align="center">
        <Tag color={tagColor} style={{ marginInlineEnd: 0 }}>
          {group}
        </Tag>
        <Typography.Text strong>{name}</Typography.Text>
      </Space>
      {description && (
        <Typography.Text type="secondary" style={{ fontSize: 12.5, lineHeight: 1.45 }}>
          {description}
        </Typography.Text>
      )}
    </Space>
  )
}

export function OpenJudgeSection({
  judge,
  showTitle = true,
}: {
  judge: OpenEvalReport['judge']
  showTitle?: boolean
}) {
  const judgeScoreRows = OPEN_SCORE_DIMENSIONS.map(({ key, title }) => {
    const row = judge.scores[key]
    return {
      key,
      title,
      average: row?.average ?? null,
      distribution: row?.distribution ?? [],
      scored: row?.n ?? 0,
      undetermined: row?.null ?? 0,
    }
  })
  return (
    <section className="ui-report-section" aria-label="judge 审计">
      {showTitle && (
        <Typography.Title level={5} className="ui-section-heading">
          judge 审计与生产漏斗
        </Typography.Title>
      )}
      <Space orientation="vertical" size={14} style={{ display: 'flex' }}>
        {judge.funnel ? (
          <FunnelChart funnel={judge.funnel} />
        ) : (
          <Typography.Text type="secondary">数量漏斗 {NA}</Typography.Text>
        )}
        <div className="ui-subpanel" style={{ padding: '10px 14px' }}>
          <Typography.Text style={{ fontSize: 13 }}>
            库内分档：
            {Object.entries(judge.bands)
              .map(([band, count]) => `${band} ${count}`)
              .join(' / ') || NA}
          </Typography.Text>
        </div>
        {judge.character && (
          <div className="ui-subpanel" style={{ padding: '10px 14px' }}>
            <Typography.Text style={{ fontSize: 13 }} className="ui-num">
              {`角色统计：合格 ${judge.character.eligible_characters} 人 · 最终覆盖 ${judge.character.covered_characters} 人 · 角色评分通过 ${judge.character.judge_passed}/${judge.character.judge_input}（${
                judge.character.judge_pass_rate == null
                  ? NA
                  : `${(judge.character.judge_pass_rate * 100).toFixed(1)}%`
              }）`}
            </Typography.Text>
          </div>
        )}
        <OpenScoreDistribution rows={judgeScoreRows} />
        <OpenDropReasons
          reasons={Object.entries(judge.dropped).map(([reason, count]) => ({ reason, count }))}
        />
      </Space>
    </section>
  )
}
