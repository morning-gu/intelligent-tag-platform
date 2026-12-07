import { Alert, Button, Collapse, Descriptions, Drawer, Space, Table, Tag, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useState } from 'react'
import { formatTimestamp } from '../api/review'
import type { GenerationTaskDetail, GenerationTaskResult } from '../api/tasks'
import { formatDuration, formatTime } from '../api/time'
import { REVIEW_STATUS_COLORS, REVIEW_STATUS_LABELS } from '../shared/labels'
import { OPEN_SCORE_DIMENSIONS } from '../shared/openScoring'
import CandidateSourceTags, { WebMemeEvidence } from './CandidateSourceTags'
import { OpenGenerationAudit, formatJudgeValueReasons } from './OpenEvalMovieAudit'
import { OpenJudgeSection, OpenLabelIdentity, OpenScoreCell } from './OpenReportPresentation'
import OpenTaskArtifacts from './OpenTaskArtifacts'
import './OpenGenerationTaskReport.css'

const MOUNT_LEVELS: Record<string, string> = {
  content: '全片级', scene: '场景级', character: '角色级',
}

const resultColumns: TableProps<GenerationTaskResult>['columns'] = [
  {
    title: '标签', key: 'label', width: '24%',
    render: (_, row) => (
      <OpenLabelIdentity group={row.tag_id ? '命中' : '新词'}
        name={row.tag_name} description={row.description} />
    ),
  },
  {
    title: '生成来源', key: 'source', width: 100,
    render: (_, row) => row.candidate_sources?.length
      ? <CandidateSourceTags sources={row.candidate_sources} /> : '—',
  },
  {
    title: '挂载目录与层级', key: 'directory', width: 145,
    render: (_, row) => (
      <Space orientation="vertical" size={2}>
        <Typography.Text>{row.dir_path ?? row.dir_name ?? '—'}</Typography.Text>
        <Typography.Text type="secondary">{MOUNT_LEVELS[row.target_type] ?? '—'}</Typography.Text>
      </Space>
    ),
  },
  ...OPEN_SCORE_DIMENSIONS.map(({ key, title }) => ({
    key, title, width: key === 'value' ? 144 : 108,
    render: (_: unknown, row: GenerationTaskResult) => (
      <OpenScoreCell showReview={false} judgeScore={row.production_audit?.judge?.[key]}
        judgeValueScores={key === 'value' ? row.production_audit?.judge?.value_scores : undefined} />
    ),
  })),
  {
    title: '审核状态', key: 'status', width: 90,
    render: (_, row) => (
      <Tag color={REVIEW_STATUS_COLORS[row.review_status]}>
        {REVIEW_STATUS_LABELS[row.review_status] ?? row.review_status}
      </Tag>
    ),
  },
]

function OpenTaskLabelDetail({ row, onEvidence }: {
  row: GenerationTaskResult
  onEvidence: () => void
}) {
  const audit = row.production_audit
  const judge = audit?.judge
  const evidenceCount = row.evidence.length
  const valueReasons = formatJudgeValueReasons(judge?.value_reasons)
  const sceneEvidence = row.evidence.filter(({ url }) => !url).map(({ scene_id, start_ms, end_ms }) =>
    `${scene_id}（${formatTimestamp(start_ms)}–${formatTimestamp(end_ms)}）`)
  const items = [
    { key: 'original', label: '生成原词',
      children: audit?.candidate === row.tag_name ? null : audit?.candidate },
    { key: 'relevance', label: '内容相关性理由', children: judge?.reason },
    { key: 'semantics', label: '语义准确性理由', children: judge?.semantics_reason },
    { key: 'value', label: '标签价值理由', children: valueReasons },
    { key: 'decision', label: '评分判定', children: judge?.score_reason },
    { key: 'quote', label: '原文摘录', children: judge?.quote },
    { key: 'generation', label: '生成理由', children: audit?.generation_reason },
    { key: 'source', label: '生成来源场景', children: audit?.generated_scenes.join('、') },
    { key: 'judge-scenes', label: 'Judge 引用场景', children: judge?.scenes?.join('、') },
    { key: 'mount', label: '挂载理由', children: audit?.mount_reason },
    { key: 'similarity', label: '库词相似度', children: row.relevance_score?.toFixed(2) },
    { key: 'confidence', label: '生成置信度', children: row.confidence?.toFixed(2) },
    { key: 'evidence', label: '场景证据', children: sceneEvidence.join(' · ') },
  ].filter(({ children }) => children)

  return (
    <div className="open-task-label-detail">
      {items.length > 0
        ? <Descriptions size="small" column={1} items={items} />
        : <Typography.Text type="secondary">暂无评分理由</Typography.Text>}
      {(evidenceCount > 0 || !!row.web_memes?.length) && (
        <Button type="link" size="small" onClick={onEvidence}>
          {evidenceCount > 0 ? `查看场景证据（${evidenceCount} 段）` : '查看网页证据'}
        </Button>
      )}
    </div>
  )
}

function OpenTaskEvidenceDrawer({ row, onClose }: {
  row: GenerationTaskResult | null
  onClose: () => void
}) {
  return (
    <Drawer open={row !== null} onClose={onClose} mask={false} size="min(680px, 100vw)"
      title={row ? `${row.tag_name} · 证据` : '证据'}>
      {row && (
        <div className="open-task-evidence">
          {row.evidence.map((evidence, index) => (
            <article key={`${evidence.scene_id}-${index}`}>
              <Space wrap size={8}>
                {evidence.url
                  ? <a href={evidence.url} target="_blank" rel="noopener noreferrer">证据来源</a>
                  : <>
                      <Tag>{evidence.scene_id}</Tag>
                      <Typography.Text type="secondary">
                        {`${formatTimestamp(evidence.start_ms)} – ${formatTimestamp(evidence.end_ms)}`}
                      </Typography.Text>
                    </>}
              </Space>
              <Typography.Paragraph>{evidence.description}</Typography.Paragraph>
            </article>
          ))}
          {!!row.web_memes?.length && <WebMemeEvidence memes={row.web_memes} />}
        </div>
      )}
    </Drawer>
  )
}

export default function OpenGenerationTaskReport({ detail, status }: {
  detail: GenerationTaskDetail
  status: { label: string; color: string }
}) {
  const [evidenceRow, setEvidenceRow] = useState<GenerationTaskResult | null>(null)
  const { audit, judge, results } = detail
  const pending = results.filter((row) => row.review_status === 'pending').length
  const hits = results.filter((row) => row.tag_id).length
  const title = detail.asset_title || detail.asset_id || detail.task_id
  return (
    <div className="open-task-report">
      <section aria-label="逐片明细">
        <Typography.Title level={5}>逐片明细</Typography.Title>
        <Collapse defaultActiveKey={['movie']} items={[{
          key: 'movie',
          label: <Space wrap size={8}>
            <Typography.Text strong>{title}</Typography.Text>
            {detail.asset_title && <Typography.Text type="secondary">{detail.asset_id}</Typography.Text>}
            <Tag color={status.color}>{status.label}</Tag>
            <Typography.Text type="secondary">
              {`${results.length} 条标签 · ${pending} 条待审核 · 耗时 ${formatDuration(detail.elapsed_ms)}`}
            </Typography.Text>
          </Space>,
          children: (
            <Space orientation="vertical" style={{ display: 'flex' }}>
              <Table<GenerationTaskResult> rowKey="id" size="small" columns={resultColumns}
                dataSource={results} pagination={false} scroll={{ x: 960 }}
                locale={{ emptyText: '暂无标签产出' }}
                expandable={{
                  expandedRowRender: (row) =>
                    <OpenTaskLabelDetail row={row} onEvidence={() => setEvidenceRow(row)} />,
                }} />
              {audit && (
                <Collapse size="small" items={[{
                  key: 'audit',
                  label: '生产审计（候选去向与淘汰原因）',
                  children: <OpenGenerationAudit audit={audit} />,
                }]} />
              )}
            </Space>
          ),
        }]} />
      </section>
      {detail.error && (
        <section aria-label="生成异常">
          <Typography.Title level={5}>生成异常</Typography.Title>
          <Alert type="error" showIcon title={detail.error} />
        </section>
      )}
      <Collapse size="small" items={[
        {
          key: 'summary',
          label: '汇总',
          children: <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }} items={[
            { key: 'tags', label: '入库标签',
              children: `${results.length} 条（命中 ${hits} / 新词 ${results.length - hits}）` },
            { key: 'pending', label: '待审核', children: `${pending} 条` },
            { key: 'duration', label: '生成耗时', children: formatDuration(detail.elapsed_ms) },
            { key: 'model', label: '生成模型', children: detail.model_version ?? audit?.model ?? '暂无' },
            { key: 'prompt', label: '生成提示词', children: detail.prompt_version ?? '暂无' },
            { key: 'judge', label: 'Judge 模型', children: audit?.judge_model ?? '暂无' },
            { key: 'start', label: '开始时间', children: formatTime(detail.started_at) },
            { key: 'finish', label: '结束时间', children: formatTime(detail.finished_at) },
          ]} />,
        },
        ...(judge ? [{
          key: 'judge',
          label: 'Judge 审计与生产漏斗',
          children: <OpenJudgeSection judge={judge} showTitle={false} />,
        }] : []),
        ...(audit?.params ? [{
          key: 'parameters',
          label: '生成口径',
          children: <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }} items={[
            { key: 'modalities', label: '输入模态', children: audit.params.modalities?.join('、') || '暂无' },
            { key: 'batch', label: '场景 × 目录合批', children: audit.params.generation_batch
              ? `${audit.params.generation_batch.scenes} × ${audit.params.generation_batch.directories}` : '暂无' },
            { key: 'web', label: '网络热梗搜索', children: audit.params.web_memes_enabled == null
              ? '暂无' : audit.params.web_memes_enabled ? '已启用' : '已关闭' },
          ]} />,
        }] : []),
      ]} />
      <section aria-label="产物下载">
        <Typography.Title level={5}>产物下载</Typography.Title>
        <OpenTaskArtifacts detail={detail} />
      </section>
      <OpenTaskEvidenceDrawer row={evidenceRow} onClose={() => setEvidenceRow(null)} />
    </div>
  )
}
