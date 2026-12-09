// 开放评测报告视图（四标签页 + 逐片全宽工作区）：
// - 顶部 4 栏核心通过率/新词占比 KPI 卡片 + 样本核算/耗时元信息带；
// - 四标签页分治：评分与生产漏斗 | 逐片明细（顶部紧凑影片快选条 + 全宽产出/审计工作区）| 异常清单 | 产物与口径。
import type { CandidateProvenance, CandidateSource } from '../api/candidateProvenance'
import CandidateSourceTags, { WebMemeEvidence } from './CandidateSourceTags'
import { Alert, Button, Descriptions, Empty, Select, Space, Table, Tabs, Tag, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useState } from 'react'
import { formatDuration, formatTime } from '../api/time'
import { SEARCH_PROVIDER_LABELS } from '../shared/labels'
import { formatOpenScore, OPEN_SCORE_DIMENSIONS } from '../shared/openScoring'
import {
  formatJudgeValueBreakdown,
  formatValueBreakdown,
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
      directory: hit.dir_path || hit.dir_name || hit.dir_id || null,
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
      directory: word.dir_path || word.dir_name || word.dir_id || null,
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

const NOWRAP_CELL = { className: 'ui-nowrap' }

const labelColumns: TableProps<LabelRow>['columns'] = [
  {
    title: '标签',
    dataIndex: 'name',
    width: '20%',
    render: (name: string, row) => <OpenLabelIdentity group={row.group} name={name} />,
  },
  {
    title: '生成来源',
    width: '12%',
    onHeaderCell: () => NOWRAP_CELL,
    onCell: () => NOWRAP_CELL,
    render: (_, row) => {
      const legacySources: CandidateSource[] =
        row.level === 'scene' || row.level === 'film'
          ? [row.level]
          : row.level === 'highlight'
            ? ['web']
            : []
      const sources = row.candidate_sources?.length ? row.candidate_sources : legacySources
      if (!sources.length) return '—'
      return <CandidateSourceTags sources={sources} />
    },
  },
  {
    title: '挂载目录',
    dataIndex: 'directory',
    width: '16%',
    ellipsis: true,
    onHeaderCell: () => NOWRAP_CELL,
    render: (directory) => directory ?? '—',
  },
  {
    title: '挂载层级',
    width: '9%',
    onHeaderCell: () => NOWRAP_CELL,
    onCell: () => NOWRAP_CELL,
    render: (_, row) => MOUNT_LEVELS.get(row.targetType ?? '') ?? '—',
  },
  ...OPEN_SCORE_DIMENSIONS.map(({ key, title }) => ({
    key,
    title,
    width: '12%',
    onHeaderCell: () => NOWRAP_CELL,
    onCell: () => NOWRAP_CELL,
    render: (_: unknown, row: LabelRow) => (
      <OpenScoreCell
        rating={row.review?.[key]}
        judgeScore={row.judge_reference?.[key]}
      />
    ),
  })),
  {
    title: '评审',
    width: '7%',
    onHeaderCell: () => NOWRAP_CELL,
    onCell: () => NOWRAP_CELL,
    render: (_, row) => passTag(row),
  },
]

function labelDetail(row: LabelRow, decisionLabel: string) {
  const reference = row.judge_reference
  const valueReasons = formatJudgeValueReasons(reference?.value_reasons)
  const judgeValueBreakdown = formatJudgeValueBreakdown(reference?.value_scores)
  const reviewDimensions = OPEN_SCORE_DIMENSIONS.map(({ key, title }) => {
    const dim = row.review?.[key]
    if (!dim) return null
    const breakdown = key === 'value' ? formatValueBreakdown(dim.dimensions) : null
    return {
      key,
      title,
      score: formatOpenScore(dim.score, true),
      breakdown,
      reason: dim.reason,
    }
  }).filter((item): item is NonNullable<typeof item> => item !== null)

  return (
    <div className="ui-subpanel">
      <Descriptions
        size="small"
        column={1}
        items={[
          ...(row.desc ? [{ key: 'desc', label: '标签释义', children: row.desc }] : []),
          ...(row.clusterSize !== undefined
            ? [{ key: 'cluster', label: '聚类样本', children: `簇内 ${row.clusterSize} 个样本` }]
            : []),
          ...(reviewDimensions.length > 0
            ? [
                {
                  key: 'review-dims',
                  label: '独立评审明细',
                  children: (
                    <Space orientation="vertical" size={4} style={{ display: 'flex' }}>
                      {reviewDimensions.map((dim) => (
                        <div key={dim.key} style={{ fontSize: 12.5, lineHeight: 1.55 }}>
                          <Typography.Text strong>{`${dim.title}：`}</Typography.Text>
                          <Typography.Text strong className="ui-num">
                            {dim.score}
                          </Typography.Text>
                          {dim.breakdown && (
                            <Typography.Text type="secondary" style={{ marginLeft: 8 }}>
                              {dim.breakdown}
                            </Typography.Text>
                          )}
                          {dim.reason && (
                            <Typography.Text type="secondary" style={{ marginLeft: 8 }}>
                              {dim.reason}
                            </Typography.Text>
                          )}
                        </div>
                      ))}
                    </Space>
                  ),
                },
              ]
            : []),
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
                <Typography.Text className="ui-num" style={{ fontSize: 12.5 }}>
                  {`相关性 ${formatOpenScore(reference.relevance, true)} · 语义 ${formatOpenScore(reference.semantics, true)} · 价值 ${formatOpenScore(reference.value, true)}`}
                  {judgeValueBreakdown ? `（${judgeValueBreakdown}）` : ''}
                </Typography.Text>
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

function movieStatusLabel(movie: OpenMovieRow): string {
  if (!movie.ok) return 'produce 失败'
  if (movie.review_error) return '评审失败'
  return '完成'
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
  const [selectedTt, setSelectedTt] = useState<string | null>(null)
  const { summary, sample_accounting: acc, judge, calibre } = report
  const passMode = calibre.review_config?.pass_mode
  const decisionLabel =
    passMode === 'score' ? '评分判定' : passMode === 'model' ? '评审理由' : '评分理由汇总'
  const metrics = summary.metrics
  const movies = [...report.movies].sort((a, b) => {
    const rank = (m: OpenMovieRow) => (!m.ok ? 0 : m.review_error ? 1 : 2)
    return rank(a) - rank(b)
  })
  const activeMovie =
    movies.find((m) => m.tt === selectedTt) ?? movies[0] ?? null
  const activeMovieIndex = activeMovie
    ? movies.findIndex((m) => m.tt === activeMovie.tt)
    : -1
  const activeMovieRows = activeMovie ? movieLabelRows(activeMovie) : []
  const elapsed =
    report.started_at && report.finished_at
      ? Date.parse(report.finished_at) - Date.parse(report.started_at)
      : null
  const issueCount = report.failed_movies.length + report.review_failed_movies.length

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {report.banner.map((text) => (
        <Alert key={text} type="warning" showIcon title={text} />
      ))}
      {report.warnings.map((text) => (
        <Alert key={text} type="info" showIcon title={text} />
      ))}

      <section aria-label="汇总" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="ui-stat-grid-4">
          <div className="ui-subpanel">
            <div className="ui-stat-label">评审通过率</div>
            <div className="ui-stat-value" style={{ fontSize: 22, color: 'var(--accent)' }}>
              {`${percent(summary.pass_rate)}`}
            </div>
            <div className="ui-stat-foot ui-num">
              <span>{`${percent(summary.pass_rate)}（${summary.passed_tags}/${summary.judged_tags}）`}</span>
            </div>
          </div>
          <div className="ui-subpanel">
            <div className="ui-stat-label">新词通过率</div>
            <div className="ui-stat-value" style={{ fontSize: 22, color: 'var(--success-text)' }}>
              {percent(summary.new_pass)}
            </div>
            <div className="ui-stat-foot ui-num">
              <span>{`新词 ${summary.new_words} 条`}</span>
            </div>
          </div>
          <div className="ui-subpanel">
            <div className="ui-stat-label">命中通过率</div>
            <div className="ui-stat-value" style={{ fontSize: 22 }}>
              {percent(summary.hit_pass)}
            </div>
            <div className="ui-stat-foot ui-num">
              <span>{`命中 ${summary.hits} 条`}</span>
            </div>
          </div>
          <div className="ui-subpanel">
            <div className="ui-stat-label">新词占比</div>
            <div className="ui-stat-value" style={{ fontSize: 22 }}>
              {percent(summary.new_ratio)}
            </div>
            <div className="ui-stat-foot ui-num">
              <span>{`总产出 ${summary.total_tags} 条`}</span>
            </div>
          </div>
        </div>

        <div className="ui-meta-strip">
          <div className="ui-meta-pair">
            <span className="ui-meta-key">影片</span>
            <span className="ui-meta-val ui-num">
              {`${acc.ok} 产出成功（其中 ${acc.review_failed} 部评审失败） / ${acc.failed} 产出失败（共 ${acc.total}）`}
            </span>
          </div>
          <div className="ui-meta-pair">
            <span className="ui-meta-key">产出标签</span>
            <span className="ui-meta-val ui-num">
              {`${summary.total_tags}（新词 ${summary.new_words} / 命中 ${summary.hits}）`}
            </span>
          </div>
          <div className="ui-meta-pair">
            <span className="ui-meta-key">已评审</span>
            <span className="ui-meta-val ui-num">
              {`${summary.reviewed_tags} / ${summary.total_tags}（漏判或失败 ${summary.review_missing}，待评 ${summary.review_pending}）`}
            </span>
          </div>
          <div className="ui-meta-pair">
            <span className="ui-meta-key">无法判断</span>
            <span className="ui-meta-val ui-num">
              {metrics ? `${metrics.undetermined_tags} 条` : NA}
            </span>
          </div>
          <div className="ui-meta-pair">
            <span className="ui-meta-key">开始时间</span>
            <span className="ui-meta-val ui-num">{formatTime(report.started_at)}</span>
          </div>
          <div className="ui-meta-pair">
            <span className="ui-meta-key">结束时间</span>
            <span className="ui-meta-val ui-num">{formatTime(report.finished_at)}</span>
          </div>
          <div className="ui-meta-pair">
            <span className="ui-meta-key">耗时</span>
            <span className="ui-meta-val ui-num">{formatDuration(elapsed)}</span>
          </div>
        </div>
      </section>

      <Tabs
        items={[
          {
            key: 'scores',
            label: '评分与生产漏斗',
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
                {metrics && (
                  <section aria-label="评分分布" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <Typography.Title level={5} className="ui-section-heading">
                      评分分布（独立评审，0-4）
                    </Typography.Title>
                    <OpenScoreDistribution rows={reviewDistribution(metrics)} />
                  </section>
                )}
                <OpenJudgeSection judge={judge} />
              </div>
            ),
          },
          {
            key: 'movies',
            label: `逐片明细（${movies.length}）`,
            children:
              movies.length === 0 ? (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无逐片数据" />
              ) : (
                <section
                  aria-label="逐片明细"
                  style={{ display: 'flex', flexDirection: 'column', gap: 16, minWidth: 0 }}
                >
                  <div
                    className="ui-subpanel"
                    aria-label="评测影片列表"
                    style={{ padding: '10px 14px' }}
                  >
                    <div className="ui-toolbar" style={{ gap: 10 }}>
                      <Space size={8} wrap align="center">
                        <Typography.Text strong style={{ fontSize: 13 }}>
                          切换影片
                        </Typography.Text>
                        <span className="ui-count-pill">{`${movies.length} 部`}</span>
                        <Select
                          aria-label="搜索切换影片"
                          size="small"
                          showSearch
                          optionFilterProp="label"
                          value={activeMovie?.tt}
                          onChange={setSelectedTt}
                          style={{ width: 360, maxWidth: '100%' }}
                          options={movies.map((m) => ({
                            value: m.tt,
                            label: `${m.title || m.tt}（${m.tt} · ${movieStatusLabel(m)} · ${m.n_hits + m.n_new_words} 条 · ${percent(m.pass_rate)}）`,
                          }))}
                        />
                        {movies.length > 1 && (
                          <Space size={4}>
                            <Button
                              size="small"
                              disabled={activeMovieIndex <= 0}
                              onClick={() => setSelectedTt(movies[activeMovieIndex - 1].tt)}
                            >
                              上一部
                            </Button>
                            <Button
                              size="small"
                              disabled={activeMovieIndex < 0 || activeMovieIndex >= movies.length - 1}
                              onClick={() => setSelectedTt(movies[activeMovieIndex + 1].tt)}
                            >
                              下一部
                            </Button>
                          </Space>
                        )}
                      </Space>
                      {activeMovie && (
                        <Space wrap size={8} align="center">
                          {movieStatusTag(activeMovie)}
                          <Typography.Text type="secondary" className="ui-num" style={{ fontSize: 12.5 }}>
                            {`${activeMovie.n_hits + activeMovie.n_new_words} 条标签 · 通过率 ${percent(activeMovie.pass_rate)} · 耗时 ${formatDuration(activeMovie.elapsed_ms)}`}
                          </Typography.Text>
                        </Space>
                      )}
                    </div>
                  </div>

                  <div style={{ display: 'flex', flexDirection: 'column', gap: 14, minWidth: 0 }}>
                    {activeMovie && (
                      <>
                        {activeMovie.error && (
                          <Alert type="error" showIcon title={activeMovie.error} />
                        )}
                        {activeMovie.review_error && (
                          <Alert
                            type="warning"
                            showIcon
                            title={`评审失败（产出保留，不计入通过率）：${activeMovie.review_error}`}
                          />
                        )}

                        <Tabs
                          size="small"
                          items={[
                            {
                              key: 'tags',
                              label: `标签评审（${activeMovieRows.length}）`,
                              children: (
                                <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                                  {activeMovie.metrics && (
                                    <OpenScoreDistribution
                                      rows={reviewDistribution(activeMovie.metrics)}
                                    />
                                  )}
                                  {activeMovieRows.length > 0 ? (
                                    <Table<LabelRow>
                                      size="small"
                                      tableLayout="fixed"
                                      rowKey="key"
                                      columns={labelColumns}
                                      dataSource={activeMovieRows}
                                      pagination={false}
                                      onRow={() => ({ style: { cursor: 'pointer' } })}
                                      expandable={{
                                        showExpandColumn: false,
                                        expandRowByClick: true,
                                        expandedRowRender: (row) =>
                                          labelDetail(row, decisionLabel),
                                      }}
                                    />
                                  ) : (
                                    <Empty
                                      image={Empty.PRESENTED_IMAGE_SIMPLE}
                                      description="该片暂无产出标签，请切换至「生产审计」查看候选淘汰原因"
                                    />
                                  )}
                                </div>
                              ),
                            },
                            {
                              key: 'audit',
                              label: '生产审计（候选去向与淘汰原因）',
                              children: !activeMovie.ok ? (
                                <Empty
                                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                                  description="该影片在 produce 阶段失败，未生成生产审计数据"
                                />
                              ) : (
                                <OpenEvalMovieAudit
                                  key={`${runId}-${activeMovie.tt}`}
                                  runId={runId}
                                  tt={activeMovie.tt}
                                />
                              ),
                            },
                          ]}
                        />
                      </>
                    )}
                  </div>
                </section>
              ),
          },
          {
            key: 'issues',
            label: `异常清单${issueCount > 0 ? `（${issueCount}）` : ''}`,
            children:
              issueCount === 0 ? (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="本批无 produce 或评审异常影片" />
              ) : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
                  {report.failed_movies.length > 0 && (
                    <section aria-label="produce 失败影片" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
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
                    <section aria-label="评审失败影片" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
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
                </div>
              ),
          },
          {
            key: 'artifacts',
            label: '产物与口径',
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
                <section aria-label="产物下载" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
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

                <div className="ui-subpanel" style={{ padding: '12px 14px' }}>
                  <Typography.Text type="secondary" style={{ fontSize: 12.5, lineHeight: 1.7 }}>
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
                    {calibre.web_memes_enabled && (
                      <>
                        {' '}
                        · 网络热梗搜索{' '}
                        {calibre.web_memes_provider
                          ? (SEARCH_PROVIDER_LABELS[calibre.web_memes_provider] ??
                              calibre.web_memes_provider)
                          : '已启用'}
                      </>
                    )}
                  </Typography.Text>
                </div>
              </div>
            ),
          },
        ]}
      />
    </div>
  )
}
