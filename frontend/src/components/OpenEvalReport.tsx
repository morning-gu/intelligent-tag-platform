// 开放评测报告视图（三维评审口径，分支式内容组织）：report.json 的只读
// 渲染——① banner 警示（list[str] 逐条 Alert.warning：部分运行/同模评审/
// 小样本）+ warnings 口径警示 ② 汇总卡（样本核算、通过率及新词占比）
// ③ 评分分布表（0-4 五档及无法判断）
// ④ judge 审计段（生产漏斗图 + 三维分聚合 + 淘汰原因 + 库内分档）
// ⑤ 逐片折叠明细（每标签三维分 + 理由，展开看评审理由/摘录/judge 参考；
//    内层「生产审计」再展开时懒加载候选去向，0 条产出的影片也有现场可看）
// ⑥ 异常表（produce 失败 / 评审失败分开，产出不作废）⑦ 产物下载五链接
// ⑧ calibre 口径小字。null 一律「暂无」（None≠0）。
import type { CandidateProvenance, CandidateSource } from '../api/candidateProvenance'
import CandidateSourceTags, { WebMemeEvidence } from './CandidateSourceTags'
import { Alert, Collapse, Descriptions, Space, Table, Tag, Typography } from 'antd'
import type { TableProps } from 'antd'
import { formatDuration, formatTime } from '../api/time'
import { formatOpenScore, OPEN_SCORE_DIMENSIONS } from '../shared/openScoring'
import FunnelChart from './FunnelChart'
import OpenDropReasons from './OpenDropReasons'
import OpenEvalMovieAudit, { formatJudgeValueReasons } from './OpenEvalMovieAudit'
import {
  openFileUrl,
  type DimensionScore,
  type JudgeReference,
  type OpenEvalReport as OpenEvalReportData,
  type OpenFileName,
  type OpenMovieRow,
  type QualityMetrics,
  type TagReview,
} from '../api/evalOpen'

const NA = '暂无'

/** 产物下载五件套（后端 files 端点白名单全量；report.json 有专用 /report
 * 端点、不在白名单）。 */
const DOWNLOADS: OpenFileName[] = [
  'report.md',
  'metrics.csv',
  'raw_results.json',
  'meta.json',
  'progress.jsonl',
]

function percent(value: number | null | undefined): string {
  return value === null || value === undefined ? NA : `${(value * 100).toFixed(1)}%`
}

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

function reviewDistribution(metrics: QualityMetrics): ScoreDistributionRow[] {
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

function ScoreDistribution({ rows }: { rows: ScoreDistributionRow[] }) {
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
function ScoreCell({ rating, judgeScore, judgeValueScores }: {
  rating?: DimensionScore | null
  judgeScore?: number | null
  judgeValueScores?: Record<string, number>
}) {
  const breakdown = formatValueBreakdown(rating?.dimensions)
  const judgeBreakdown = formatJudgeValueBreakdown(judgeValueScores)
  return (
    <Space direction="vertical" size={2}>
      <Space size={4}>
        <Typography.Text type="secondary">评审</Typography.Text>
        <Typography.Text strong>{formatOpenScore(rating?.score, true)}</Typography.Text>
      </Space>
      {breakdown && <Typography.Text type="secondary">{breakdown}</Typography.Text>}
      {rating?.reason && <Typography.Text type="secondary">{rating.reason}</Typography.Text>}
      <Space size={4}>
        <Typography.Text type="secondary">Judge</Typography.Text>
        <Typography.Text strong>{formatOpenScore(judgeScore, true)}</Typography.Text>
      </Space>
      {judgeBreakdown && <Typography.Text type="secondary">{judgeBreakdown}</Typography.Text>}
    </Space>
  )
}

/** 逐片标签表行：命中/新词统一形状（组别 + 名称 + 评审 + judge 参考）。 */
interface LabelRow extends CandidateProvenance {
  key: string
  group: '命中' | '新词'
  name: string
  sceneIds: string[]
  desc: string | null
  level: string | null
  clusterSize?: number
  directory: string | null
  targetType: string | null
  judge_reference: JudgeReference | null
  review: TagReview | null
  reviewFailed: boolean
}

function movieLabelRows(movie: OpenMovieRow): LabelRow[] {
  return [
    ...movie.hits.map((hit, index) => ({
      key: `${movie.tt}-hit-${index}`,
      group: '命中' as const,
      name: hit.tag_name,
      sceneIds: hit.scene_ids ?? [],
      desc: hit.desc,
      level: hit.level,
      candidate_sources: hit.candidate_sources,
      web_memes: hit.web_memes,
      clusterSize: hit.cluster_size,
      directory: hit.dir_name || hit.dir_id || null,
      targetType: hit.target_type ?? null,
      judge_reference: hit.judge_reference,
      review: hit.review, reviewFailed: !!movie.review_error,
    })),
    ...movie.new_words.map((word, index) => ({
      key: `${movie.tt}-new-${index}`,
      group: '新词' as const,
      name: word.name,
      sceneIds: word.scene_ids ?? [],
      desc: word.desc,
      level: word.level,
      candidate_sources: word.candidate_sources,
      web_memes: word.web_memes,
      clusterSize: word.cluster_size,
      directory: word.dir_name || word.dir_id || null,
      targetType: word.target_type ?? null,
      judge_reference: word.judge_reference,
      review: word.review, reviewFailed: !!movie.review_error,
    })),
  ]
}

function passTag({ review, reviewFailed }: LabelRow) {
  if (review === null) return <Tag>{reviewFailed ? '评审失败' : '待评'}</Tag>
  if (review.pass === null) return <Tag>{review.evaluated ? '无法判断' : '漏判'}</Tag>
  return review.pass ? <Tag color="green">通过</Tag> : <Tag color="red">未通过</Tag>
}

const MOUNT_LEVELS = new Map([
  ['content', '全片级'],
  ['scene', '场景级'],
  ['character', '角色级'],
])

const labelColumns: TableProps<LabelRow>['columns'] = [
  {
    title: '标签',
    dataIndex: 'name',
    render: (name: string, row) => (
      <Space direction="vertical" size={0}>
        <Space size={4}>
          <Tag>{row.group}</Tag>
          <Typography.Text strong>{name}</Typography.Text>
        </Space>
        {row.desc && <Typography.Text type="secondary">{row.desc}</Typography.Text>}
      </Space>
    ),
    width: '24%',
  },
  {
    title: '生成来源',
    render: (_, row) => {
      const legacySources: CandidateSource[] = row.level === 'scene' || row.level === 'film'
        ? [row.level] : row.level === 'highlight' ? ['web'] : []
      const sources = row.candidate_sources?.length ? row.candidate_sources : legacySources
      if (!sources.length) return '—'
      return (
        <Space direction="vertical" size={0}>
          <CandidateSourceTags sources={sources} />
          {row.clusterSize !== undefined && (
            <Typography.Text type="secondary">簇内 {row.clusterSize} 个样本</Typography.Text>
          )}
        </Space>
      )
    },
    width: 112,
  },
  { title: '挂载目录', dataIndex: 'directory', render: (directory) => directory ?? '—', width: 128 },
  {
    title: '挂载层级',
    render: (_, row) => MOUNT_LEVELS.get(row.targetType ?? '') ?? '—',
    width: 90,
  },
  ...OPEN_SCORE_DIMENSIONS.map(({ key, title }) => ({
    key, title,
    render: (_: unknown, row: LabelRow) => (
      <ScoreCell rating={row.review?.[key]} judgeScore={row.judge_reference?.[key]}
        judgeValueScores={key === 'value' ? row.judge_reference?.value_scores : undefined} />
    ),
  })),
  { title: '评审', render: (_, row) => passTag(row) },
]

/** 展开行显示评审结论和对应的生产 Judge 参考。 */
function labelDetail(row: LabelRow, decisionLabel: string) {
  const reference = row.judge_reference
  const valueReasons = formatJudgeValueReasons(reference?.value_reasons)
  return (
    <Descriptions size="small" column={1} items={[
      { key: 'reason', label: decisionLabel, children: row.review?.reason || '—' },
      { key: 'source', label: '生成来源场景', children: row.sceneIds.join('、') || '—' },
      ...(row.web_memes?.length ? [{
        key: 'web', label: '网页证据', children: <WebMemeEvidence memes={row.web_memes} />,
      }] : []),
      { key: 'evidence', label: '评审引用场景', children: row.review?.evidence_scene_ids?.join('、') || '—' },
      ...(reference?.quote ? [{ key: 'quote', label: '生产 judge 摘录', children: reference.quote }] : []),
      {
        key: 'judge',
        label: '生产 Judge 理由',
        children: reference ? (
          <Space direction="vertical" size={0}>
            {reference.reason && (
              <Typography.Text type="secondary">{reference.reason}</Typography.Text>
            )}
            {reference.semantics_reason && (
              <Typography.Text type="secondary">{reference.semantics_reason}</Typography.Text>
            )}
            {valueReasons && <Typography.Text type="secondary">{valueReasons}</Typography.Text>}
          </Space>
        ) : '—（审计无该标签判决）',
      },
    ]} />
  )
}

function movieStatusTag(movie: OpenMovieRow) {
  if (!movie.ok) return <Tag color="volcano">produce 失败</Tag>
  if (movie.review_error) return <Tag color="orange">评审失败（产出保留）</Tag>
  return <Tag color="green">完成</Tag>
}

export default function OpenEvalReport({ report, runId }: { report: OpenEvalReportData; runId: string }) {
  const { summary, sample_accounting: acc, judge, calibre } = report
  const passMode = calibre.review_config?.pass_mode
  const decisionLabel = passMode === 'score' ? '评分判定'
    : passMode === 'model' ? '评审理由' : '评分理由汇总'
  const metrics = summary.metrics
  // 失败/评审失败片置顶，其余原序
  const movies = [...report.movies].sort((a, b) => {
    const rank = (m: OpenMovieRow) => (!m.ok ? 0 : m.review_error ? 1 : 2)
    return rank(a) - rank(b)
  })
  const judgeScoreRows = OPEN_SCORE_DIMENSIONS.map(({ key, title }) => {
    const row = judge.scores[key]
    return {
      key, title, average: row?.average ?? null, distribution: row?.distribution ?? [],
      scored: row?.n ?? 0, undetermined: row?.null ?? 0,
    }
  })
  const elapsed = report.started_at && report.finished_at
    ? Date.parse(report.finished_at) - Date.parse(report.started_at)
    : null
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {report.banner.map((text) => (
        <Alert key={text} type="warning" showIcon message={text} />
      ))}
      {report.warnings.map((text) => (
        <Alert key={text} type="info" showIcon message={text} />
      ))}

      <section aria-label="汇总">
        <Typography.Title level={5}>汇总</Typography.Title>
        <Descriptions size="small" column={3} items={[
          { key: 'movies', label: '影片', children: `${acc.ok} 产出成功（其中 ${acc.review_failed} 部评审失败） / ${acc.failed} 产出失败（共 ${acc.total}）` },
          { key: 'tags', label: '产出标签', children: `${summary.total_tags}（新词 ${summary.new_words} / 命中 ${summary.hits}）` },
          { key: 'reviewed', label: '已评审', children: `${summary.reviewed_tags} / ${summary.total_tags}（漏判或失败 ${summary.review_missing}，待评 ${summary.review_pending}）` },
          { key: 'pass', label: '评审通过率', children: `${percent(summary.pass_rate)}（${summary.passed_tags}/${summary.judged_tags}）` },
          { key: 'new_pass', label: '新词通过率', children: percent(summary.new_pass) },
          { key: 'hit_pass', label: '命中通过率', children: percent(summary.hit_pass) },
          { key: 'new_ratio', label: '新词占比', children: percent(summary.new_ratio) },
          { key: 'started', label: '开始时间', children: formatTime(report.started_at) },
          { key: 'finished', label: '结束时间', children: formatTime(report.finished_at) },
          { key: 'duration', label: '耗时', children: formatDuration(elapsed) },
          { key: 'undetermined', label: '无法判断', children: metrics ? `${metrics.undetermined_tags} 条` : NA },
        ]} />
      </section>

      {metrics && (
        <section aria-label="评分分布">
          <Typography.Title level={5}>评分分布（独立评审，0-4）</Typography.Title>
          <ScoreDistribution rows={reviewDistribution(metrics)} />
        </section>
      )}

      <section aria-label="judge 审计">
        <Typography.Title level={5}>judge 审计与生产漏斗</Typography.Title>
        <Space direction="vertical" style={{ display: 'flex' }}>
          {judge.funnel ? (
            <FunnelChart funnel={judge.funnel} />
          ) : (
            <Typography.Text>数量漏斗 {NA}</Typography.Text>
          )}
          <Typography.Text>
            库内分档：
            {Object.entries(judge.bands).map(([band, count]) => `${band} ${count}`).join(' / ') || NA}
          </Typography.Text>
          <ScoreDistribution rows={judgeScoreRows} />
          <OpenDropReasons reasons={Object.entries(judge.dropped).map(([reason, count]) => ({ reason, count }))} />
        </Space>
      </section>

      {movies.length > 0 && (
        <section aria-label="逐片明细">
          <Typography.Title level={5}>逐片明细</Typography.Title>
          <Collapse items={movies.map((movie) => ({
            key: movie.tt,
            label: (
              <Space wrap>
                <Typography.Text strong>{movie.title || movie.tt}</Typography.Text>
                <Typography.Text type="secondary">{movie.tt}</Typography.Text>
                {movieStatusTag(movie)}
                <Typography.Text type="secondary">
                  {movie.n_hits + movie.n_new_words} 条标签 · 通过率 {percent(movie.pass_rate)}
                  {' '}· 耗时 {formatDuration(movie.elapsed_ms)}
                </Typography.Text>
              </Space>
            ),
            children: (
              <Space direction="vertical" style={{ display: 'flex' }}>
                {movie.error && <Alert type="error" showIcon message={movie.error} />}
                {movie.review_error && (
                  <Alert type="warning" showIcon
                    message={`评审失败（产出保留，不计入通过率）：${movie.review_error}`} />
                )}
                {movie.metrics && <ScoreDistribution rows={reviewDistribution(movie.metrics)} />}
                {movieLabelRows(movie).length > 0 && (
                  <Table<LabelRow>
                    size="small"
                    rowKey="key"
                    columns={labelColumns}
                    dataSource={movieLabelRows(movie)}
                    pagination={false}
                    scroll={{ x: 1040 }}
                    expandable={{ expandedRowRender: (row) => labelDetail(row, decisionLabel) }}
                  />
                )}
                {/* 产出为 0 的影片上面一张表都没有：候选去向只能从这里看 */}
                <Collapse
                  size="small"
                  items={[{
                    key: 'audit',
                    label: '生产审计（候选去向与淘汰原因）',
                    children: <OpenEvalMovieAudit runId={runId} tt={movie.tt} />,
                  }]}
                />
              </Space>
            ),
          }))} />
        </section>
      )}

      {report.failed_movies.length > 0 && (
        <section aria-label="produce 失败影片">
          <Typography.Title level={5}>produce 失败（{report.failed_movies.length} 部）</Typography.Title>
          <Table
            rowKey="tt"
            size="small"
            pagination={false}
            dataSource={report.failed_movies}
            columns={[
              { title: '影片', dataIndex: 'tt' },
              { title: '原因', dataIndex: 'error' },
            ]}
          />
        </section>
      )}
      {report.review_failed_movies.length > 0 && (
        <section aria-label="评审失败影片">
          <Typography.Title level={5}>评审失败（{report.review_failed_movies.length} 部，产出保留）</Typography.Title>
          <Table
            rowKey="tt"
            size="small"
            pagination={false}
            dataSource={report.review_failed_movies}
            columns={[
              { title: '影片', dataIndex: 'tt' },
              { title: '原因', dataIndex: 'review_error' },
            ]}
          />
        </section>
      )}

      <section aria-label="产物下载">
        <Typography.Title level={5}>产物下载</Typography.Title>
        <Space direction="vertical" size={4}>
          {DOWNLOADS.map((name) => (
            <a key={name} href={openFileUrl(runId, name)} download>{name}</a>
          ))}
        </Space>
      </section>

      <Typography.Text type="secondary">
        口径：数据集 {calibre.dataset_id ?? NA} · 生成 {calibre.llm_model || NA}
        （{calibre.prompt_version ?? NA}） · 评审 {calibre.review_model ?? NA}
        （{calibre.review_prompt_version ?? NA}
        {calibre.review_same_model ? '，与生成同模——通过率绝对值需打折解读' : ''}）
        {passMode && <> · 通过口径 {passMode === 'score' ? '程序按分数判定' : '模型保留结论'}</>}
        {calibre.review_config && (
          <> · 推理强度 {calibre.review_config.reasoning_effort ?? '模型默认'}
            {' '}· 输出上限 {calibre.review_config.max_tokens ?? NA}
            {' '}· 同时评审上限 {calibre.review_config.max_concurrent_requests ?? NA}</>
        )}
        {report.source_run_id && <> · 原运行 {report.source_run_id}</>}
        · 嵌入 {calibre.embedding_model || NA} · 库版本 {calibre.library_version ?? NA}
        · 配置模态 {(calibre.modalities ?? []).join(' + ') || NA}
      </Typography.Text>
    </div>
  )
}
