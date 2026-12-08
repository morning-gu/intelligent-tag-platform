// 工作台总览（Task 1 吸收质量评估）：登录落地页。
// - 顶部页头集成快捷入口（创建任务 / 进入审核），消除末尾孤立卡片；
// - 一行三列 Bento KPI 卡片：总览（待审核标签/证据覆盖率）| 审核动作分布（通过/驳回）| 生成质量（新标签通过率）；
// - 一行双列分布图表：置信度分布 + 目录覆盖，一屏可读、层次清晰。
import { Alert, Button, Empty, Spin, Statistic } from 'antd'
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
  type ReviewStats,
} from '../api/metrics'

/** 页面一次装配的全部指标数据（三端点齐活才渲染）。 */
interface OverviewData {
  summary: MetricsSummary
  confidence: ConfidenceBucket[]
  coverage: DirCoverageRow[]
}

/** 审核状态展示键 → 卡片标题与语义色（与后端 review_stats 键一一对应）。 */
const REVIEW_ACTION_CARDS: { key: keyof ReviewStats; title: string; color: string }[] = [
  { key: 'approved', title: '通过', color: 'var(--success-text)' },
  { key: 'rejected', title: '驳回', color: 'var(--danger-text)' },
]

export default function Dashboard() {
  const navigate = useNavigate()
  const [data, setData] = useState<OverviewData | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    // StrictMode 会双调 effect：以 cancelled 丢弃过期请求结果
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

  return (
    <div className="ui-page">
      <PageHeader
        title="工作台"
        subtitle="标签生产、审核进度与质量指标总览"
        extra={
          <>
            <Button onClick={() => navigate('/tasks')}>创建任务</Button>
            <Button type="primary" onClick={() => navigate('/review')}>
              进入审核
            </Button>
          </>
        }
      />

      <div className="ui-bento-3">
        <section className="ui-kpi-card" aria-label="总览">
          <div className="ui-kpi-card-label">总览</div>
          <div className="ui-kpi-row">
            <Statistic
              title="待审核标签"
              value={String(summary.pending_count)}
              styles={{ content: { color: 'var(--accent)' } }}
            />
            <Statistic
              title="证据覆盖率"
              value={formatPercent(summary.evidence_coverage)}
            />
          </div>
        </section>

        <section className="ui-kpi-card" aria-label="审核动作分布">
          <div className="ui-kpi-card-label">审核动作分布</div>
          <div className="ui-kpi-row">
            {REVIEW_ACTION_CARDS.map(({ key, title, color }) => (
              <Statistic
                key={key}
                title={`${title}（${formatPercent(summary.review_stats[key].ratio)}）`}
                value={String(summary.review_stats[key].count)}
                styles={{ content: { color } }}
              />
            ))}
          </div>
        </section>

        <section className="ui-kpi-card" aria-label="生成质量">
          <div className="ui-kpi-card-label">生成质量</div>
          <div className="ui-kpi-row">
            <Statistic
              title="新标签通过率"
              value={formatPercent(summary.generated_pass_rate)}
              styles={{ content: { color: 'var(--ink-primary)' } }}
            />
          </div>
        </section>
      </div>

      <div className="ui-bento-2">
        <section className="ui-surface">
          <div className="ui-surface-header">
            <h2 className="ui-surface-title">置信度分布</h2>
            <span className="ui-surface-meta">全部分桶计数</span>
          </div>
          {/* 分桶恒返回全部桶（含 0 计数），直接作图基线 */}
          <BarChart items={confidence.map((row) => ({ label: row.bucket, value: row.count }))} />
        </section>

        <section className="ui-surface">
          <div className="ui-surface-header">
            <h2 className="ui-surface-title">目录覆盖</h2>
            <span className="ui-surface-meta">
              {coverage.length > 0 ? `共 ${coverage.length} 个目录` : '暂无记录'}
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
      </div>
    </div>
  )
}
