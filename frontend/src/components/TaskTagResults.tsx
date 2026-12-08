import { Button, Descriptions, Drawer, Space, Table, Tag, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useState } from 'react'
import type { OpenMovieAudit } from '../api/evalOpen'
import type { GenerationRunResult } from '../api/generationRuns'
import { formatTimestamp } from '../api/review'
import { TARGET_TYPE_LABELS } from '../shared/labels'
import { computeOpenNovelty, getNoveltyMeta, getRelevanceMeta } from '../shared/novelty'
import { WebMemeEvidence } from './CandidateSourceTags'
import './TaskTagResults.css'

const { Text, Paragraph } = Typography

interface ResultRow {
  key: string
  result: GenerationRunResult
  directoryLabel: string
  reasonText: string | null
}

function resolveOpenAuditExtras(
  result: GenerationRunResult,
  openAudit?: OpenMovieAudit,
): { dirPath?: string | null; reason?: string | null } {
  if (!openAudit) return {}
  const matches = (openAudit.accepted ?? []).filter(
    (item) =>
      (item.tag === result.tag_name ||
        (result.alias_name != null && item.candidate === result.alias_name)) &&
      (item.dir_id == null || item.dir_id === result.dir_id) &&
      (item.target_type == null || item.target_type === result.target_type) &&
      (item.target_id == null || item.target_id === result.target_id),
  )
  const accepted = matches.length === 1 ? matches[0] : undefined
  const candidateKey = accepted && (accepted.candidate_id ?? accepted.candidate ?? accepted.tag)
  const sources = candidateKey
    ? openAudit.merged?.filter((item) => (item.candidate_id ?? item.tag) === candidateKey)
    : undefined
  const verdicts = candidateKey
    ? openAudit.verdicts?.filter((item) => (item.candidate_id ?? item.tag) === candidateKey)
    : undefined
  const source = sources?.length === 1 ? sources[0] : undefined
  const judge = verdicts?.length === 1 ? verdicts[0] : undefined
  return {
    dirPath:
      accepted?.dir_path ??
      (result.dir_id ? openAudit.directory_paths?.[result.dir_id] : undefined) ??
      null,
    reason: source?.generation_reason ?? judge?.reason ?? null,
  }
}

export default function TaskTagResults({
  mode,
  results,
  openAudits,
  directoryPaths,
  sceneText,
}: {
  mode?: string
  results: GenerationRunResult[]
  openAudits?: Record<string, OpenMovieAudit>
  directoryPaths?: Record<string, string>
  sceneText?: Record<string, Record<string, string>>
}) {
  const [selectedKey, setSelectedKey] = useState<string | null>(null)
  const isOpen = mode === 'open'

  const rows: ResultRow[] = results.map((result, index) => {
    const openAudit = openAudits?.[result.asset_id]
    const extras = resolveOpenAuditExtras(result, openAudit)
    const directoryLabel =
      result.dir_path ||
      extras.dirPath ||
      (result.dir_id ? directoryPaths?.[result.dir_id] : undefined) ||
      result.dir_name ||
      result.dir_id ||
      '未归属'
    const reasonText = result.generation_reason || extras.reason || null
    return {
      key: `${result.asset_id}-${result.tag_name}-${index}`,
      result,
      directoryLabel,
      reasonText,
    }
  })

  const selected = rows.find((row) => row.key === selectedKey) ?? null
  const selectedEvidence = selected?.result.evidence ?? []
  const selectedSceneMap = selected ? sceneText?.[selected.result.asset_id] : undefined

  const columns: NonNullable<TableProps<ResultRow>['columns']> = [
    {
      title: '标签',
      key: 'tag',
      width: 170,
      render: (_, { result }) => (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
          <Text strong>{result.tag_name}</Text>
          {result.candidate_description && (
            <Text type="secondary" style={{ fontSize: 12 }}>
              {result.candidate_description}
            </Text>
          )}
        </div>
      ),
    },
    {
      title: '目录',
      key: 'directory',
      width: 210,
      render: (_, row) =>
        row.directoryLabel === '未归属' ? (
          <Text type="secondary">未归属</Text>
        ) : (
          <span>{row.directoryLabel}</span>
        ),
    },
    {
      title: '粒度',
      key: 'target',
      width: 82,
      render: (_, { result }) => (
        <Tag color={result.target_type === 'content' ? 'default' : 'cyan'} style={{ marginInlineEnd: 0 }}>
          {TARGET_TYPE_LABELS[result.target_type] ?? result.target_type}
        </Tag>
      ),
    },
    {
      title: isOpen ? '新颖度' : '相关度',
      key: 'relevance_score',
      width: 126,
      render: (_, { result }) => {
        const score = isOpen
          ? computeOpenNovelty(result.relevance_score)
          : result.relevance_score
        if (score == null) {
          return <Text type="secondary">—</Text>
        }
        const meta = isOpen ? getNoveltyMeta(score) : getRelevanceMeta(score)
        return (
          <span
            className="ui-score-meter"
            style={{
              color: meta.color,
              background: meta.bg,
              borderColor: meta.border,
            }}
          >
            <strong className="ui-num" style={{ fontSize: 12.5 }}>
              {score.toFixed(2)}
            </strong>
            <span style={{ fontSize: 11, fontWeight: 600 }}>{meta.label}</span>
          </span>
        )
      },
    },
    {
      title: '置信度',
      key: 'confidence',
      width: 82,
      align: 'right',
      render: (_, { result }) => (
        <span className="ui-num">
          {result.confidence != null ? result.confidence.toFixed(2) : '—'}
        </span>
      ),
    },
    {
      title: '生成原因',
      key: 'generation_reason',
      render: (_, row) =>
        row.reasonText ? (
          <span>{row.reasonText}</span>
        ) : (
          <Text type="secondary">—</Text>
        ),
    },
    {
      title: '场景证据',
      key: 'evidence',
      width: 96,
      align: 'center',
      render: (_, row) => {
        const count = row.result.evidence.length
        const hasWebMemes = (row.result.web_memes?.length ?? 0) > 0
        if (count > 0) {
          return (
            <Button
              size="small"
              type="link"
              aria-label={`查看${row.result.tag_name}的 ${count} 段场景证据`}
              onClick={() => setSelectedKey(row.key)}
            >
              {`${count} 段`}
            </Button>
          )
        }
        if (hasWebMemes) {
          return (
            <Button
              size="small"
              type="link"
              aria-label={`查看${row.result.tag_name}的网页证据`}
              onClick={() => setSelectedKey(row.key)}
            >
              网页证据
            </Button>
          )
        }
        return <Text type="secondary">—</Text>
      },
    },
  ]

  return (
    <div className="task-tag-results">
      <Table<ResultRow>
        rowKey="key"
        size="small"
        tableLayout="fixed"
        columns={columns}
        dataSource={rows}
        scroll={{ x: 860 }}
        locale={{ emptyText: '暂无标签产出' }}
        pagination={rows.length > 20 ? { pageSize: 20, showSizeChanger: false } : false}
        rowClassName={(row) => (row.key === selected?.key ? 'task-tag-selected' : '')}
      />

      <Drawer
        title={selected ? `${selected.result.tag_name} · 场景证据` : '场景证据'}
        open={selected !== null}
        mask={false}
        size="min(560px, 100vw)"
        onClose={() => setSelectedKey(null)}
        destroyOnHidden
      >
        {selected && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            <Descriptions
              size="small"
              column={1}
              items={[
                { key: 'directory', label: '目录', children: selected.directoryLabel },
                {
                  key: 'target',
                  label: '粒度',
                  children: TARGET_TYPE_LABELS[selected.result.target_type] ?? selected.result.target_type,
                },
                ...(selected.result.candidate_description
                  ? [{ key: 'desc', label: '释义', children: selected.result.candidate_description }]
                  : []),
                ...(selected.reasonText
                  ? [{ key: 'reason', label: '生成原因', children: selected.reasonText }]
                  : []),
              ]}
            />

            {selectedEvidence.length > 0 && (
              <section className="task-tag-drawer-section" aria-label="场景证据">
                <Text strong>{`场景证据（${selectedEvidence.length}）`}</Text>
                <div className="ui-evidence-list" style={{ marginTop: 8 }}>
                  {selectedEvidence.map((ev, index) => (
                    <article
                      key={`${ev.scene_id}-${ev.start_ms}-${index}`}
                      className="ui-subpanel"
                      style={{ padding: '10px 12px', display: 'flex', flexDirection: 'column', gap: 6 }}
                    >
                      {ev.url ? (
                        <a
                          href={ev.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          style={{ fontSize: 12.5, wordBreak: 'break-all' }}
                        >
                          {ev.url}
                        </a>
                      ) : (
                        <Space wrap size={8}>
                          <Tag color="geekblue" className="ui-mono" style={{ marginInlineEnd: 0 }}>
                            {ev.scene_id}
                          </Tag>
                          <Text type="secondary" className="ui-mono" style={{ fontSize: 12 }}>
                            {`${formatTimestamp(ev.start_ms)} - ${formatTimestamp(ev.end_ms)}`}
                          </Text>
                        </Space>
                      )}
                      <Paragraph style={{ marginBottom: 0, fontSize: 13 }}>
                        {ev.description}
                      </Paragraph>
                      {!ev.url && selectedSceneMap?.[ev.scene_id] && (
                        <Paragraph
                          type="secondary"
                          style={{
                            marginBottom: 0,
                            fontSize: 12.5,
                            paddingTop: 6,
                            borderTop: '1px solid var(--border-light)',
                            whiteSpace: 'pre-wrap',
                          }}
                        >
                          {selectedSceneMap[ev.scene_id]}
                        </Paragraph>
                      )}
                    </article>
                  ))}
                </div>
              </section>
            )}

            {!!selected.result.web_memes?.length && (
              <section className="task-tag-drawer-section" aria-label="网页证据">
                <Text strong>网页热梗证据</Text>
                <div style={{ marginTop: 8 }}>
                  <WebMemeEvidence memes={selected.result.web_memes} />
                </div>
              </section>
            )}
          </div>
        )}
      </Drawer>
    </div>
  )
}
