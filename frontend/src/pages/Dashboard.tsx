// 工作台总览：四栏独立 KPI 指标卡（含通过/驳回可视化比例条与一键跳转审核）
// + 非对称双栏分析视图（目录覆盖主图 + 置信度分布图）。
import { Alert, Button, Empty, Progress, Spin, Typography } from 'antd'
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import BarChart from '../components/BarChart'
import PageHeader from '../components/ui/PageHeader'
import {
  fetchConfidenceDistribution,
  fetchMetricsSummary,
  fetchTagDirCoverage,
  formatPercent,
  type ConfidenceBucket,
  type DirCoverageRow,
  type MetricsSummary,
} from '../api/metrics'

interface OverviewData {
  summary: MetricsSummary
  confidence: ConfidenceBucket[]
  coverage: DirCoverageRow[]
}

export default function Dashboard() {
  const navigate = useNavigate()
  const [data, setData] = useState<OverviewData | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    Promise.all([fetchMetricsSummary(), fetchConfidenceDistribution(), fetchTagDirCoverage()]).then(
      ([summary, confidence, coverage]) => {
        if (!cancelled) setData({ summary, confidence, coverage })
      },
      (err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : '加载失败')
      },
    )
    return () => {
      cancelled = true
    }
  }, [])

  if (error !== null) {
    return (
      <div className="ui-page">
        <PageHeader title="工作台" subtitle="标签生产、审核进度与质量指标总览" />
        <Alert type="error" showIcon title="指标加载失败" description={error} />
      </div>
    )
  }
  if (data === null) {
    return (
      <div className="ui-page">
        <PageHeader title="工作台" subtitle="标签生产、审核进度与质量指标总览" />
        <div
          className="ui-surface"
          style={{ display: 'flex', justifyContent: 'center', padding: '56px 20px' }}
        >
          <Spin />
        </div>
      </div>
    )
  }

  const { summary, confidence, coverage } = data
  const approved = summary.review_stats.approved
  const rejected = summary.review_stats.rejected
  const reviewedTotal = approved.count + rejected.count
  const approvedBarPct = reviewedTotal > 0 ? Math.round((approved.count / reviewedTotal) * 100) : 0
  const rejectedBarPct = reviewedTotal > 0 ? 100 - approvedBarPct : 0
  const evidencePct =
    summary.evidence_coverage !== null ? Math.round(summary.evidence_coverage * 100) : 0
  const passPct =
    summary.generated_pass_rate !== null ? Math.round(summary.generated_pass_rate * 100) : 0

  return (
    <div className="ui-page">
      <PageHeader
        title="工作台"
        subtitle="标签生产、人工审核与质量分布实时总览"
        extra={
          <>
            <Button onClick={() => navigate('/tasks')}>创建任务</Button>
            <Button type="primary" onClick={() => navigate('/review')}>
              进入审核
            </Button>
          </>
        }
      />

      <div className="ui-stat-grid-4">
        <section className="ui-stat-card" aria-label="待审核标签">
          <div className="ui-stat-card-top">
            <span className="ui-stat-label">待审核标签</span>
            <Button
              type="link"
              size="small"
              style={{ padding: 0, height: 'auto', fontSize: 12 }}
              onClick={() => navigate('/review')}
            >
              去处理 →
            </Button>
          </div>
          <div className="ui-stat-value" style={{ color: 'var(--accent)' }}>
            {String(summary.pending_count)}
          </div>
          <div className="ui-stat-foot">
            <span>当前待人工复核队列</span>
          </div>
        </section>

        <section className="ui-stat-card" aria-label="证据覆盖率">
          <div className="ui-stat-card-top">
            <span className="ui-stat-label">证据覆盖率</span>
          </div>
          <div className="ui-stat-value">{formatPercent(summary.evidence_coverage)}</div>
          <Progress
            percent={evidencePct}
            showInfo={false}
            size={{ height: 6 }}
            strokeColor="var(--accent)"
          />
          <div className="ui-stat-foot">
            <span>含场景或来源佐证占比</span>
          </div>
        </section>

        <section className="ui-stat-card" aria-label="生成质量">
          <div className="ui-stat-card-top">
            <span className="ui-stat-label">新标签通过率</span>
          </div>
          <div className="ui-stat-value" style={{ color: 'var(--success-text)' }}>
            {formatPercent(summary.generated_pass_rate)}
          </div>
          <Progress
            percent={passPct}
            showInfo={false}
            size={{ height: 6 }}
            strokeColor="#16a34a"
          />
          <div className="ui-stat-foot">
            <span>开放新词人工复核通过率</span>
          </div>
        </section>

        <section className="ui-stat-card" aria-label="审核动作分布">
          <div className="ui-stat-card-top">
            <span className="ui-stat-label">审核动作分布</span>
            <span className="ui-num" style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
              {reviewedTotal > 0 ? `已审 ${reviewedTotal}` : '0 次审核'}
            </span>
          </div>
          <div style={{ display: 'flex', gap: 18, alignItems: 'baseline' }}>
            <div>
              <span
                className="ui-num"
                style={{ fontSize: 22, fontWeight: 700, color: 'var(--success-text)' }}
              >
                {String(approved.count)}
              </span>
              <span style={{ marginLeft: 5, fontSize: 12, color: 'var(--ink-muted)' }}>
                {`通过（${formatPercent(approved.ratio)}）`}
              </span>
            </div>
            <div>
              <span
                className="ui-num"
                style={{ fontSize: 22, fontWeight: 700, color: 'var(--danger-text)' }}
              >
                {String(rejected.count)}
              </span>
              <span style={{ marginLeft: 5, fontSize: 12, color: 'var(--ink-muted)' }}>
                {`驳回（${formatPercent(rejected.ratio)}）`}
              </span>
            </div>
          </div>
          <div className="ui-ratio-bar" aria-hidden="true">
            {approvedBarPct > 0 && (
              <div style={{ width: `${approvedBarPct}%`, background: '#16a34a' }} />
            )}
            {rejectedBarPct > 0 && (
              <div style={{ width: `${rejectedBarPct}%`, background: '#ef4444' }} />
            )}
          </div>
        </section>
      </div>

      <div className="ui-bento-2">
        <section className="ui-surface">
          <div className="ui-surface-header">
            <div>
              <h2 className="ui-surface-title">目录覆盖</h2>
              <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                各标签目录的候选总量与通过数量对比
              </Typography.Text>
            </div>
            <span className="ui-count-pill">
              {coverage.length > 0 ? `${coverage.length} 个目录` : '0 个目录'}
            </span>
          </div>
          {coverage.length === 0 ? (
            <Empty description="暂无数据" image={Empty.PRESENTED_IMAGE_SIMPLE} />
          ) : (
            <BarChart
              items={coverage.map((row) => ({
                label: row.dir_name,
                value: row.total,
                extra: `通过 ${row.approved}`,
              }))}
            />
          )}
        </section>

        <section className="ui-surface">
          <div className="ui-surface-header">
            <div>
              <h2 className="ui-surface-title">置信度分布</h2>
              <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                全量候选标签按 0.1 区间分桶统计
              </Typography.Text>
            </div>
            <span className="ui-count-pill">10 分桶</span>
          </div>
          <BarChart items={confidence.map((row) => ({ label: row.bucket, value: row.count }))} />
        </section>
      </div>
    </div>
  )
}
