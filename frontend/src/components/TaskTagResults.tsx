import { Button, Descriptions, Drawer, Space, Table, Tag, Tooltip, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useState } from 'react'
import { sourceFromStage, type CandidateSource } from '../api/candidateProvenance'
import type { OpenMovieAudit } from '../api/evalOpen'
import type { GenerationRunResult } from '../api/generationRuns'
import { formatTimestamp } from '../api/review'
import { TARGET_TYPE_LABELS } from '../shared/labels'
import { computeOpenNovelty } from '../shared/novelty'
import CandidateSourceTags, { WebMemeEvidence } from './CandidateSourceTags'
import './TaskTagResults.css'

const { Text, Paragraph } = Typography

const SCENE_METADATA_PREFIX = /^(?:台词|氛围|人物情绪|地点|音乐)\s*[:：]/

/**
 * 开放任务场景剧情概括提取：
 * - 优先使用证据自带的 description（后端由 scene.description 写入），并过滤可能混入的台词/元数据行；
 * - 若 description 为空且存在 scene_text，仅提取首行剧情概括并去掉 `- s1 [0-1000]` 头部，绝不展示台词原文。
 */
function extractOpenSceneSummary(description?: string | null, rawSceneText?: string): string {
  const cleanedDescription = (description ?? '')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line !== '' && !SCENE_METADATA_PREFIX.test(line))
    .join(' ')
    .trim()
  if (cleanedDescription) return cleanedDescription
  if (!rawSceneText) return ''
  const firstLine = rawSceneText
    .split(/\r?\n/)
    .map((line) => line.trim())
    .find((line) => line !== '' && !SCENE_METADATA_PREFIX.test(line))
  if (!firstLine) return ''
  return firstLine.replace(/^-\s*\S+\s*\[\d+-\d+\]\s*/, '').trim()
}

interface ResultRow {
  key: string
  result: GenerationRunResult
  directoryLabel: string
  reasonText: string | null
  score: number | null
  sources: CandidateSource[]
}

function resolveOpenAuditExtras(
  result: GenerationRunResult,
  openAudit?: OpenMovieAudit,
): { dirPath?: string | null; reason?: string | null; source?: CandidateSource } {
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
    source: source?.candidate_source ?? sourceFromStage(source?.stage),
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
  const isWebsearch = mode === 'websearch'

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
      score: isOpen ? computeOpenNovelty(result.relevance_score) : result.relevance_score ?? null,
      sources: result.candidate_sources?.length ? result.candidate_sources : extras.source ? [extras.source] : [],
    }
  }).sort((a, b) => (b.score ?? -Infinity) - (a.score ?? -Infinity))

  const selected = rows.find((row) => row.key === selectedKey) ?? null
  const selectedEvidence = selected?.result.evidence ?? []
  const selectedSceneMap = selected ? sceneText?.[selected.result.asset_id] : undefined

  // 联网搜索无置信度计算与相似度对齐（相关度），粒度对审核无参考价值 → 这些列不展示
  const websearchHiddenColumns: NonNullable<TableProps<ResultRow>['columns']> = isWebsearch
    ? []
    : [
        {
          title: '粒度',
          key: 'target',
          render: (_, { result }) => (
            <Tag color={result.target_type === 'content' ? 'default' : 'cyan'} style={{ marginInlineEnd: 0 }}>
              {TARGET_TYPE_LABELS[result.target_type] ?? result.target_type}
            </Tag>
          ),
        },
        ...(isOpen ? [{
          title: '来源',
          key: 'source',
          render: (_: unknown, row: ResultRow) => row.sources.length > 0
            ? <CandidateSourceTags sources={row.sources} />
            : <Text type="secondary">—</Text>,
        }] : []),
        {
          title: isOpen ? '新颖度' : '相关度',
          key: 'relevance_score',
          align: 'right',
          render: (_, { score }) => score === null
            ? <Text type="secondary">—</Text>
            : <span className="ui-num">{score.toFixed(2)}</span>,
        },
        {
          title: '置信度',
          key: 'confidence',
          align: 'right',
          render: (_, { result }) => (
            <span className="ui-num">
              {result.confidence != null
                ? result.confidence.toFixed(2)
                : <Text type="secondary">暂无</Text>}
            </span>
          ),
        },
      ]

  const columns: NonNullable<TableProps<ResultRow>['columns']> = [
    {
      title: '标签',
      key: 'tag',
      render: (_, { result }) => (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
          <Text strong className="ui-table-text" title={result.tag_name}>{result.tag_name}</Text>
          {!isOpen && result.candidate_description && (
            <Text type="secondary" className="ui-table-text" title={result.candidate_description} style={{ fontSize: 12 }}>
              {result.candidate_description}
            </Text>
          )}
        </div>
      ),
    },
    {
      title: '目录',
      key: 'directory',
      render: (_, row) =>
        row.directoryLabel === '未归属' ? (
          <Text type="secondary">未归属</Text>
        ) : (
          <span className="ui-table-text" title={row.directoryLabel}>{row.directoryLabel}</span>
        ),
    },
    ...websearchHiddenColumns,
    {
      title: '生成原因',
      key: 'generation_reason',
      render: (_, row) =>
        row.reasonText ? (
          <Tooltip title={row.reasonText} placement="topLeft">
            <span className="ui-table-text">{row.reasonText}</span>
          </Tooltip>
        ) : (
          <Text type="secondary">—</Text>
        ),
    },
    {
      title: '场景证据',
      key: 'evidence',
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
        if (isOpen && (row.result.candidate_description || row.reasonText || row.sources.length > 0)) {
          return (
            <Button
              size="small"
              type="link"
              aria-label={`查看${row.result.tag_name}的详情`}
              onClick={() => setSelectedKey(row.key)}
            >
              详情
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
        tableLayout="auto"
        columns={columns}
        dataSource={rows}
        locale={{ emptyText: '暂无标签产出' }}
        pagination={rows.length > 20 ? { pageSize: 20, showSizeChanger: false } : false}
        rowClassName={(row) => (row.key === selected?.key ? 'task-tag-selected' : '')}
      />

      <Drawer
        title={selected ? `${selected.result.tag_name} · 详情` : '详情'}
        open={selected !== null}
        size="min(560px, 100vw)"
        onClose={() => setSelectedKey(null)}
        destroyOnHidden
      >
        {selected && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <Descriptions
              size="small"
              column={1}
              items={[
                { key: 'directory', label: '目录', children: selected.directoryLabel },
                ...(isWebsearch
                  ? []
                  : [
                      {
                        key: 'target',
                        label: '粒度',
                        children:
                          TARGET_TYPE_LABELS[selected.result.target_type] ?? selected.result.target_type,
                      },
                      ...(isOpen && selected.sources.length > 0
                        ? [
                            {
                              key: 'source',
                              label: '来源',
                              children: <CandidateSourceTags sources={selected.sources} />,
                            },
                          ]
                        : []),
                    ]),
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
                <div className="ui-evidence-list">
                  {selectedEvidence.map((ev, index) => {
                    const bodyText = ev.url
                      ? ev.description
                      : isOpen
                        ? extractOpenSceneSummary(ev.description, selectedSceneMap?.[ev.scene_id])
                        : ev.description
                    return (
                      <article
                        key={`${ev.scene_id}-${ev.start_ms}-${index}`}
                        className="ui-subpanel"
                        style={{ padding: '6px 8px', display: 'flex', flexDirection: 'column', gap: 4 }}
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
                        {bodyText && (
                          <Paragraph style={{ marginBottom: 0, fontSize: 13 }}>
                            {bodyText}
                          </Paragraph>
                        )}
                      </article>
                    )
                  })}
                </div>
              </section>
            )}

            {!!selected.result.web_memes?.length && (
              <section className="task-tag-drawer-section" aria-label="网页证据">
                <Text strong>网页热梗证据</Text>
                <WebMemeEvidence memes={selected.result.web_memes} />
              </section>
            )}
          </div>
        )}
      </Drawer>
    </div>
  )
}
