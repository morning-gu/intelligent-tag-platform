// 开放评测报告视图（三维评审口径，分支式内容组织）：report.json 的只读渲染。
import type { CandidateProvenance, CandidateSource } from '../api/candidateProvenance'
import CandidateSourceTags, { WebMemeEvidence } from './CandidateSourceTags'
import { Alert, Collapse, Descriptions, Space, Table, Tag, Typography } from 'antd'
import type { TableProps } from 'antd'
import { formatDuration, formatTime } from '../api/time'
import { OPEN_SCORE_DIMENSIONS } from '../shared/openScoring'
import {
  OpenJudgeSection,
  OpenLabelIdentity,
  OpenScoreCell,
  OpenScoreDistribution,
  reviewDistribution,
} from './OpenReportPresentation'
import OpenEvalMovieAudit, { formatJudgeValueReasons } from './OpenEvalMovieAudit'
import { DownloadIcon } from './ui/Icons'
import {
  openFileUrl,
  type JudgeReference,
  type OpenEvalReport as OpenEvalReportData,
  type OpenFileName,
  type OpenMovieRow,
  type TagReview,
} from '../api/evalOpen'

const NA = '暂无'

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
      review: hit.review,
      reviewFailed: !!movie.review_error,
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
      review: word.review,
      reviewFailed: !!movie.review_error,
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
      <OpenLabelIdentity group={row.group} name={name} description={row.desc} />
    ),
    width: '24%',
  },
  {
    title: '生成来源',
    render: (_, row) => {
      const legacySources: CandidateSource[] =
        row.level === 'scene' || row.level === 'film'
          ? [row.level]
          : row.level === 'highlight'
            ? ['web']
            : []
      const sources = row.candidate_sources?.length ? row.candidate_sources : legacySources
      if (!sources.length) return '—'
      return (
        <Space orientation="vertical" size={2}>
          <CandidateSourceTags sources={sources} />
          {row.clusterSize !== undefined && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              簇内 {row.clusterSize} 个样本
            </Typography.Text>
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
    key,
    title,
    render: (_: unknown, row: LabelRow) => (
      <OpenScoreCell
        rating={row.review?.[key]}
        judgeScore={row.judge_reference?.[key]}
        judgeValueScores={key === 'value' ? row.judge_reference?.value_scores : undefined}
      />
    ),
  })),
  { title: '评审', render: (_, row) => passTag(row) },
]

function labelDetail(row: LabelRow, decisionLabel: string) {
  const reference = row.judge_reference
  const valueReasons = formatJudgeValueReasons(reference?.value_reasons)
  return (
    <div className="ui-subpanel">
      <Descriptions
        size="small"
        column={1}
        items={[
          { key: 'reason', label: decisionLabel, children: row.review?.reason || '—' },
          { key: 'source', label: '生成来源场景', children: row.sceneIds.join('、') || '—' },
          ...(row.web_memes?.length
            ? [{ key: 'web', label: '网页证据', children: <WebMemeEvidence memes={row.web_memes} /> }]
            : []),
          {
            key: 'evidence',
            label: '评审引用场景',
            children: row.review?.evidence_scene_ids?.join('、') || '—',
          },
          ...(reference?.quote
            ? [{ key: 'quote', label: '生产 judge 摘录', children: reference.quote }]
            : []),
          {
            key: 'judge',
            label: '生产 Judge 理由',
            children: reference ? (
              <Space orientation="vertical" size={2}>
                {reference.reason && (
                  <Typography.Text type="secondary">{reference.reason}</Typography.Text>
                )}
                {reference.semantics_reason && (
                  <Typography.Text type="secondary">{reference.semantics_reason}</Typography.Text>
                )}
                {valueReasons && <Typography.Text type="secondary">{valueReasons}</Typography.Text>}
              </Space>
            ) : (
              '—（审计无该标签判决）'
            ),
          },
        ]}
      />
    </div>
  )
}

function movieStatusTag(movie: OpenMovieRow) {
  if (!movie.ok) return <Tag color="volcano">produce 失败</Tag>
  if (movie.review_error) return <Tag color="orange">评审失败（产出保留）</Tag>
  return <Tag color="green">完成</Tag>
}

export default function OpenEvalReport({
  report,
  runId,
}: {
  report: OpenEvalReportData
  runId: string
}) {
  const { summary, sample_accounting: acc, judge, calibre } = report
  const passMode = calibre.review_config?.pass_mode
  const decisionLabel =
    passMode === 'score' ? '评分判定' : passMode === 'model' ? '评审理由' : '评分理由汇总'
  const metrics = summary.metrics
  const movies = [...report.movies].sort((a, b) => {
    const rank = (m: OpenMovieRow) => (!m.ok ? 0 : m.review_error ? 1 : 2)
    return rank(a) - rank(b)
  })
  const elapsed =
    report.started_at && report.finished_at
      ? Date.parse(report.finished_at) - Date.parse(report.started_at)
      : null

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      {report.banner.map((text) => (
        <Alert key={text} type="warning" showIcon title={text} />
      ))}
      {report.warnings.map((text) => (
        <Alert key={text} type="info" showIcon title={text} />
      ))}

      <section className="ui-report-section" aria-label="汇总">
        <Typography.Title level={5} className="ui-section-heading">
          汇总
        </Typography.Title>
        <div className="ui-subpanel">
          <Descriptions
            size="small"
            column={{ xs: 1, sm: 2, lg: 3 }}
            items={[
              {
                key: 'movies',
                label: '影片',
                children: `${acc.ok} 产出成功（其中 ${acc.review_failed} 部评审失败） / ${acc.failed} 产出失败（共 ${acc.total}）`,
              },
              {
                key: 'tags',
                label: '产出标签',
                children: `${summary.total_tags}（新词 ${summary.new_words} / 命中 ${summary.hits}）`,
              },
              {
                key: 'reviewed',
                label: '已评审',
                children: `${summary.reviewed_tags} / ${summary.total_tags}（漏判或失败 ${summary.review_missing}，待评 ${summary.review_pending}）`,
              },
              {
                key: 'pass',
                label: '评审通过率',
                children: (
                  <Typography.Text strong style={{ color: 'var(--accent)' }}>
                    {`${percent(summary.pass_rate)}（${summary.passed_tags}/${summary.judged_tags}）`}
                  </Typography.Text>
                ),
              },
              { key: 'new_pass', label: '新词通过率', children: percent(summary.new_pass) },
              { key: 'hit_pass', label: '命中通过率', children: percent(summary.hit_pass) },
              { key: 'new_ratio', label: '新词占比', children: percent(summary.new_ratio) },
              { key: 'started', label: '开始时间', children: formatTime(report.started_at) },
              { key: 'finished', label: '结束时间', children: formatTime(report.finished_at) },
              { key: 'duration', label: '耗时', children: formatDuration(elapsed) },
              {
                key: 'undetermined',
                label: '无法判断',
                children: metrics ? `${metrics.undetermined_tags} 条` : NA,
              },
            ]}
          />
        </div>
      </section>

      {metrics && (
        <section className="ui-report-section" aria-label="评分分布">
          <Typography.Title level={5} className="ui-section-heading">
            评分分布（独立评审，0-4）
          </Typography.Title>
          <OpenScoreDistribution rows={reviewDistribution(metrics)} />
        </section>
      )}

      <OpenJudgeSection judge={judge} />

      {movies.length > 0 && (
        <section className="ui-report-section" aria-label="逐片明细">
          <Typography.Title level={5} className="ui-section-heading">
            逐片明细
          </Typography.Title>
          <Collapse
            items={movies.map((movie) => ({
              key: movie.tt,
              label: (
                <Space wrap size={8}>
                  <Typography.Text strong>{movie.title || movie.tt}</Typography.Text>
                  <Typography.Text type="secondary" className="ui-mono">
                    {movie.tt}
                  </Typography.Text>
                  {movieStatusTag(movie)}
                  <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                    {movie.n_hits + movie.n_new_words} 条标签 · 通过率 {percent(movie.pass_rate)}{' '}
                    · 耗时 {formatDuration(movie.elapsed_ms)}
                  </Typography.Text>
                </Space>
              ),
              children: (
                <Space orientation="vertical" size={12} style={{ display: 'flex' }}>
                  {movie.error && <Alert type="error" showIcon title={movie.error} />}
                  {movie.review_error && (
                    <Alert
                      type="warning"
                      showIcon
                      title={`评审失败（产出保留，不计入通过率）：${movie.review_error}`}
                    />
                  )}
                  {movie.metrics && (
                    <OpenScoreDistribution rows={reviewDistribution(movie.metrics)} />
                  )}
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
                  <Collapse
                    size="small"
                    items={[
                      {
                        key: 'audit',
                        label: '生产审计（候选去向与淘汰原因）',
                        children: <OpenEvalMovieAudit runId={runId} tt={movie.tt} />,
                      },
                    ]}
                  />
                </Space>
              ),
            }))}
          />
        </section>
      )}

      {report.failed_movies.length > 0 && (
        <section className="ui-report-section" aria-label="produce 失败影片">
          <Typography.Title level={5} className="ui-section-heading">
            produce 失败（{report.failed_movies.length} 部）
          </Typography.Title>
          <Table
            rowKey="tt"
            size="small"
            pagination={false}
            dataSource={report.failed_movies}
            columns={[
              {
                title: '影片',
                dataIndex: 'tt',
                render: (v: string) => <span className="ui-mono">{v}</span>,
              },
              { title: '原因', dataIndex: 'error' },
            ]}
          />
        </section>
      )}

      {report.review_failed_movies.length > 0 && (
        <section className="ui-report-section" aria-label="评审失败影片">
          <Typography.Title level={5} className="ui-section-heading">
            评审失败（{report.review_failed_movies.length} 部，产出保留）
          </Typography.Title>
          <Table
            rowKey="tt"
            size="small"
            pagination={false}
            dataSource={report.review_failed_movies}
            columns={[
              {
                title: '影片',
                dataIndex: 'tt',
                render: (v: string) => <span className="ui-mono">{v}</span>,
              },
              { title: '原因', dataIndex: 'review_error' },
            ]}
          />
        </section>
      )}

      <section className="ui-report-section" aria-label="产物下载">
        <Typography.Title level={5} className="ui-section-heading">
          产物下载
        </Typography.Title>
        <div className="ui-download-list">
          {DOWNLOADS.map((name) => (
            <a key={name} className="ui-download-pill" href={openFileUrl(runId, name)} download>
              <DownloadIcon />
              <span>{name}</span>
            </a>
          ))}
        </div>
      </section>

      <div className="ui-subpanel" style={{ padding: '10px 14px' }}>
        <Typography.Text type="secondary" style={{ fontSize: 12.5, lineHeight: 1.65 }}>
          口径：数据集 {calibre.dataset_id ?? NA} · 生成 {calibre.llm_model || NA}（
          {calibre.prompt_version ?? NA}） · 评审 {calibre.review_model ?? NA}（
          {calibre.review_prompt_version ?? NA}
          {calibre.review_same_model ? '，与生成同模——通过率绝对值需打折解读' : ''}）
          {passMode && (
            <> · 通过口径 {passMode === 'score' ? '程序按分数判定' : '模型保留结论'}</>
          )}
          {calibre.review_config && (
            <>
              {' '}
              · 推理强度 {calibre.review_config.reasoning_effort ?? '模型默认'} · 输出上限{' '}
              {calibre.review_config.max_tokens ?? NA} · 同时评审上限{' '}
              {calibre.review_config.max_concurrent_requests ?? NA}
            </>
          )}
          {report.source_run_id && <> · 原运行 {report.source_run_id}</>} · 嵌入{' '}
          {calibre.embedding_model || NA} · 库版本 {calibre.library_version ?? NA} · 配置模态{' '}
          {(calibre.modalities ?? []).join(' + ') || NA}
        </Typography.Text>
      </div>
    </div>
  )
}
