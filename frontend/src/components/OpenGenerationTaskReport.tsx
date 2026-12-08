// 开放生成任务报告（扁平化工作区）：
// 彻底去除「折叠套表格套折叠」多层嵌套，改为：
// - 顶部影片切换胶囊栏（单点击切影片，直观显示片名/标签数/状态/耗时）
// - 三标签页工作区：产出标签 | 生产审计 | Judge 漏斗与产物
// - 侧滑证据抽屉（展示场景原文与网页热梗证据）
import { Button, Descriptions, Drawer, Empty, Space, Table, Tabs, Tag, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { OpenMovieAudit } from '../api/evalOpen'
import { runFileUrl, type GenerationRunDetail, type GenerationRunResult } from '../api/generationRuns'
import { formatTimestamp } from '../api/review'
import { formatDuration } from '../api/time'
import { TARGET_TYPE_LABELS } from '../shared/labels'
import { OPEN_SCORE_DIMENSIONS } from '../shared/openScoring'
import CandidateSourceTags, { WebMemeEvidence } from './CandidateSourceTags'
import { OpenGenerationAudit, formatJudgeValueReasons } from './OpenEvalMovieAudit'
import { OpenJudgeSection, OpenLabelIdentity, OpenScoreCell } from './OpenReportPresentation'
import { DownloadIcon } from './ui/Icons'
import './OpenGenerationTaskReport.css'

function labelDetails(result: GenerationRunResult, audit?: OpenMovieAudit) {
  const matches = (audit?.accepted ?? []).filter(
    (item) =>
      (item.tag === result.tag_name ||
        (result.alias_name != null && item.candidate === result.alias_name)) &&
      (item.dir_id == null || item.dir_id === result.dir_id) &&
      (item.target_type == null || item.target_type === result.target_type) &&
      (item.target_id == null || item.target_id === result.target_id),
  )
  const accepted = matches.length === 1 ? matches[0] : undefined
  const candidateKey = accepted && (accepted.candidate_id ?? accepted.candidate ?? accepted.tag)
  const verdicts = audit?.verdicts?.filter(
    (item) => (item.candidate_id ?? item.tag) === candidateKey,
  )
  const sources = audit?.merged?.filter(
    (item) => (item.candidate_id ?? item.tag) === candidateKey,
  )
  return {
    result,
    accepted,
    judge: verdicts?.length === 1 ? verdicts[0] : undefined,
    source: sources?.length === 1 ? sources[0] : undefined,
    directory:
      accepted?.dir_path ??
      (result.dir_id && audit?.directory_paths?.[result.dir_id]) ??
      result.dir_id,
  }
}

type LabelRow = ReturnType<typeof labelDetails> & { key: number }

const columns: TableProps<LabelRow>['columns'] = [
  {
    title: '标签',
    key: 'label',
    width: '26%',
    render: (_, { result, accepted }) => {
      const first = result.evidence[0]
      const name = first?.url ? (
        <a href={first.url} target="_blank" rel="noopener noreferrer">
          {result.tag_name}
        </a>
      ) : first ? (
        <Link
          to={`/assets/${result.asset_id}?scene=${encodeURIComponent(first.scene_id)}&t=${first.start_ms}`}
        >
          {result.tag_name}
        </Link>
      ) : (
        result.tag_name
      )
      return (
        <OpenLabelIdentity
          group={result.tag_id ? '命中' : '新词'}
          name={name}
          description={result.candidate_description ?? accepted?.description}
        />
      )
    },
  },
  {
    title: '生成来源',
    key: 'source',
    width: 110,
    render: (_, { result }) =>
      result.candidate_sources?.length ? (
        <CandidateSourceTags sources={result.candidate_sources} />
      ) : (
        '—'
      ),
  },
  {
    title: '挂载目录与层级',
    key: 'directory',
    width: 155,
    render: (_, { result, directory }) => (
      <Space orientation="vertical" size={2}>
        <Typography.Text>{directory ?? '—'}</Typography.Text>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {TARGET_TYPE_LABELS[result.target_type] ?? result.target_type}
        </Typography.Text>
      </Space>
    ),
  },
  ...OPEN_SCORE_DIMENSIONS.map(({ key, title }) => ({
    key,
    title,
    width: key === 'value' ? 148 : 108,
    render: (_: unknown, { judge }: LabelRow) => (
      <OpenScoreCell
        showReview={false}
        judgeScore={judge?.[key]}
        judgeValueScores={key === 'value' ? judge?.value_scores : undefined}
      />
    ),
  })),
]

function LabelDetail({ row, onEvidence }: { row: LabelRow; onEvidence: () => void }) {
  const { result, judge, accepted, source } = row
  const original = accepted?.candidate ?? result.alias_name
  const items = [
    { key: 'candidate', label: '生成原词', children: original === result.tag_name ? null : original },
    { key: 'relevance', label: '内容相关性理由', children: judge?.reason },
    { key: 'semantics', label: '语义准确性理由', children: judge?.semantics_reason },
    { key: 'value', label: '标签价值理由', children: formatJudgeValueReasons(judge?.value_reasons) },
    { key: 'decision', label: '评分判定', children: judge?.score_reason },
    { key: 'quote', label: '原文摘录', children: judge?.quote },
    { key: 'generation', label: '生成理由', children: source?.generation_reason ?? result.generation_reason },
    { key: 'source', label: '生成来源场景', children: source?.scenes?.join('、') },
    { key: 'judge-scenes', label: 'Judge 引用场景', children: judge?.scenes?.join('、') },
    { key: 'mount', label: '挂载理由', children: accepted?.dir_reason },
    { key: 'similarity', label: '库词相似度', children: result.relevance_score?.toFixed(2) },
    { key: 'confidence', label: '生成置信度', children: result.confidence.toFixed(2) },
  ].filter(({ children }) => children)
  return (
    <div className="open-task-label-detail">
      <Descriptions size="small" column={1} items={items} />
      {(result.evidence.length > 0 || !!result.web_memes?.length) && (
        <Button type="link" size="small" onClick={onEvidence}>
          {result.evidence.length ? `查看场景证据（${result.evidence.length} 段）` : '查看网页证据'}
        </Button>
      )}
    </div>
  )
}

export default function OpenGenerationTaskReport({
  detail,
  results,
}: {
  detail: GenerationRunDetail
  results: GenerationRunResult[]
}) {
  const [evidenceRow, setEvidenceRow] = useState<GenerationRunResult | null>(null)
  const [selectedAssetId, setSelectedAssetId] = useState<string | null>(null)

  const audits = detail.audit ?? {}
  const byAsset = new Map<string, GenerationRunResult[]>()
  for (const result of results) {
    const tags = byAsset.get(result.asset_id)
    if (tags) tags.push(result)
    else byAsset.set(result.asset_id, [result])
  }
  const progress = new Map(detail.progress.map((row) => [row.asset_id, row]))
  const assetIds = [...new Set([...byAsset.keys(), ...Object.keys(audits), ...progress.keys()])]
  const activeAssetId =
    selectedAssetId !== null && assetIds.includes(selectedAssetId)
      ? selectedAssetId
      : (assetIds[0] ?? null)

  const activeTags = activeAssetId ? (byAsset.get(activeAssetId) ?? []) : []
  const activeAudit = activeAssetId ? audits[activeAssetId] : undefined
  const activeProgress = activeAssetId ? progress.get(activeAssetId) : undefined

  const firstAudit = Object.values(audits)[0]
  const params = firstAudit?.params
  const selectedScenes = evidenceRow && detail.scene_text?.[evidenceRow.asset_id]

  const movieSwitcher = assetIds.length > 0 && (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
      {assetIds.map((assetId) => {
        const tags = byAsset.get(assetId) ?? []
        const p = progress.get(assetId)
        const active = assetId === activeAssetId
        return (
          <button
            key={assetId}
            type="button"
            onClick={() => setSelectedAssetId(assetId)}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 8,
              padding: '6px 12px',
              borderRadius: 8,
              border: `1px solid ${active ? 'var(--accent-border)' : 'var(--border-subtle)'}`,
              background: active ? 'var(--accent-soft)' : 'var(--bg-surface)',
              color: active ? 'var(--accent)' : 'var(--ink-primary)',
              fontSize: 13,
              fontWeight: active ? 600 : 500,
              cursor: 'pointer',
              fontFamily: 'inherit',
            }}
          >
            <span>{tags[0]?.asset_name || assetId}</span>
            <span className="ui-count-pill">{`${tags.length} 条`}</span>
            {p && (
              <Tag color={p.ok ? 'green' : 'red'} style={{ marginInlineEnd: 0 }}>
                {p.ok ? '成功' : '失败'}
              </Tag>
            )}
            {p?.elapsed_ms != null && (
              <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                {formatDuration(p.elapsed_ms)}
              </span>
            )}
          </button>
        )
      })}
    </div>
  )

  return (
    <div className="open-task-report">
      <Tabs
        items={[
          {
            key: 'labels',
            label: `逐片标签（${results.length}）`,
            children:
              assetIds.length === 0 ? (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无逐片结果" />
              ) : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                  {movieSwitcher}
                  {activeProgress?.error && (
                    <Typography.Text type="danger">{activeProgress.error}</Typography.Text>
                  )}
                  <Table<LabelRow>
                    rowKey="key"
                    size="small"
                    columns={columns}
                    dataSource={activeTags.map((tag, key) => ({
                      ...labelDetails(tag, activeAudit),
                      key,
                    }))}
                    pagination={false}
                    locale={{ emptyText: '暂无标签产出' }}
                    expandable={{
                      expandedRowRender: (row) => (
                        <LabelDetail row={row} onEvidence={() => setEvidenceRow(row.result)} />
                      ),
                    }}
                  />
                </div>
              ),
          },
          ...(Object.keys(audits).length > 0
            ? [
                {
                  key: 'audit',
                  label: '生产审计',
                  children: (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                      {movieSwitcher}
                      {activeAudit ? (
                        <OpenGenerationAudit audit={activeAudit} />
                      ) : (
                        <Typography.Text type="secondary">该影片暂无生产审计数据</Typography.Text>
                      )}
                    </div>
                  ),
                },
              ]
            : []),
          {
            key: 'overview',
            label: 'Judge 漏斗与产物',
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                {detail.judge && <OpenJudgeSection judge={detail.judge} />}
                {params && (
                  <div className="ui-subpanel">
                    <Descriptions
                      size="small"
                      title="生成口径"
                      column={{ xs: 1, sm: 3 }}
                      items={[
                        {
                          key: 'modalities',
                          label: '输入模态',
                          children: params.modalities?.join('、') || '暂无',
                        },
                        {
                          key: 'batch',
                          label: '场景 × 目录合批',
                          children: params.generation_batch
                            ? `${params.generation_batch.scenes} × ${params.generation_batch.directories}`
                            : '暂无',
                        },
                        {
                          key: 'web',
                          label: '网络热梗搜索',
                          children:
                            params.web_memes_enabled == null
                              ? '暂无'
                              : params.web_memes_enabled
                                ? '已启用'
                                : '已关闭',
                        },
                      ]}
                    />
                  </div>
                )}
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <Typography.Text strong style={{ fontSize: 13.5 }}>
                    产物下载
                  </Typography.Text>
                  <div className="ui-download-list">
                    <a
                      className="ui-download-pill"
                      href={runFileUrl(detail.run_id, 'meta.json')}
                      download
                    >
                      <DownloadIcon />
                      <span>任务信息</span>
                    </a>
                    {results.length > 0 && (
                      <a
                        className="ui-download-pill"
                        href={runFileUrl(detail.run_id, 'results.json')}
                        download
                      >
                        <DownloadIcon />
                        <span>生成结果</span>
                      </a>
                    )}
                    {Object.keys(audits).map((assetId) => (
                      <a
                        key={assetId}
                        className="ui-download-pill"
                        href={runFileUrl(
                          detail.run_id,
                          `audit/${encodeURIComponent(assetId)}.json`,
                        )}
                        download
                      >
                        <DownloadIcon />
                        <span>{`${assetId} 审计`}</span>
                      </a>
                    ))}
                  </div>
                </div>
              </div>
            ),
          },
        ]}
      />

      <Drawer
        open={evidenceRow !== null}
        onClose={() => setEvidenceRow(null)}
        mask={false}
        size="min(680px, 100vw)"
        title={evidenceRow ? `${evidenceRow.tag_name} · 证据` : '证据'}
      >
        {evidenceRow && (
          <div className="open-task-evidence">
            {evidenceRow.evidence.map((evidence, index) => (
              <article key={`${evidence.scene_id}-${index}`}>
                {evidence.url ? (
                  <a href={evidence.url} target="_blank" rel="noopener noreferrer">
                    证据来源
                  </a>
                ) : (
                  <Space wrap size={8} style={{ marginBottom: 6 }}>
                    <Tag color="geekblue" className="ui-mono" style={{ marginInlineEnd: 0 }}>
                      {evidence.scene_id}
                    </Tag>
                    <Typography.Text type="secondary" className="ui-mono">
                      {formatTimestamp(evidence.start_ms)} – {formatTimestamp(evidence.end_ms)}
                    </Typography.Text>
                  </Space>
                )}
                <Typography.Paragraph style={{ marginBottom: 4 }}>
                  {evidence.description}
                </Typography.Paragraph>
                {!evidence.url && selectedScenes?.[evidence.scene_id] && (
                  <Typography.Paragraph type="secondary" style={{ fontSize: 13 }}>
                    {selectedScenes[evidence.scene_id]}
                  </Typography.Paragraph>
                )}
              </article>
            ))}
            {!!evidenceRow.web_memes?.length && (
              <div style={{ marginTop: 14 }}>
                <WebMemeEvidence memes={evidenceRow.web_memes} />
              </div>
            )}
          </div>
        )}
      </Drawer>
    </div>
  )
}
