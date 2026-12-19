import { Button, Descriptions, Drawer, Select, Space, Table, Tag, Tooltip, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useState } from 'react'
import { type CandidateSource } from '../api/candidateProvenance'
import type { OpenMovieAudit } from '../api/evalOpen'
import type { GenerationRunResult } from '../api/generationRuns'
import { formatTimestamp } from '../api/review'
import { TARGET_TYPE_LABELS } from '../shared/labels'
import { computeOpenNovelty } from '../shared/novelty'
import CandidateSourceTags from './CandidateSourceTags'
import './TaskTagResults.css'

const { Text, Paragraph } = Typography

const SCENE_METADATA_PREFIX = /^(?:台词|氛围|人物情绪|地点|音乐)\s*[:：]/

const MOUNT_LEVEL_LABELS: Record<string, string> = {
  content: '全片级',
  scene: '场景级',
  character: '角色级',
}

const MOUNT_LEVEL_ORDER = ['content', 'scene', 'character']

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
  targetName: string | null
}

function resolveOpenAuditExtras(result: GenerationRunResult, audit?: OpenMovieAudit) {
  const candidate = audit?.candidates?.find(item => item.candidate_id === result.candidate_id)
  let targetName: string | null = result.target_name ?? null
  if (!targetName && result.target_type === 'character' && result.target_id && audit) {
    const accepted = audit.accepted?.find(
      (item) =>
        (result.candidate_id && item.candidate_id === result.candidate_id) ||
        (item.target_type === 'character' && item.target_id === result.target_id && item.target_name),
    )
    if (accepted?.target_name) {
      targetName = accepted.target_name
    } else {
      for (const req of audit.character?.requests ?? []) {
        const hit = req.characters?.find((c) => c.character_id === result.target_id)
        if (hit?.name) {
          targetName = hit.name
          break
        }
      }
    }
  }
  return {
    dirPath: result.candidate_sources?.includes('web_derived') ? '热梗' : candidate?.dir_path,
    reason: candidate?.reason,
    targetName,
  }
}

function formatCharacterLabel(targetId?: string | null, targetName?: string | null): string {
  const name = targetName?.trim()
  const id = targetId?.trim()
  if (name && id) return `角色级 · ${name}（${id}）`
  if (id) return `角色级 · ${id}`
  return '角色级'
}

/** 内容打标标签展示：open/websearch 走单表（粒度列等全量列组）；
 * closed（v17）按 内容级/场景级/角色级 三块独立列表展示——
 * 未勾选粒度或无输出的块整块不渲染；场景/角色块以「场景 id / 角色 id」
 * 列替代粒度列（粒度由块标题表达）。 */
export default function TaskTagResults({
  mode,
  results,
  openAudits,
  directoryPaths,
  sceneText,
  levels,
}: {
  mode?: string
  results: GenerationRunResult[]
  openAudits?: Record<string, OpenMovieAudit>
  directoryPaths?: Record<string, string>
  sceneText?: Record<string, Record<string, string>>
  /** closed 粒度开关（meta.policy.levels；缺省视为全三开——旧 run 兼容） */
  levels?: string[]
}) {
  const [selectedKey, setSelectedKey] = useState<string | null>(null)
  const [targetFilter, setTargetFilter] = useState<string>('all')
  const isOpen = mode === 'open'
  const isWebsearch = mode === 'websearch'
  const isClosed = mode === 'closed'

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
    const reasonText = result.generation_reason || result.applicability_reason || extras.reason || null
    return {
      key: `${result.asset_id}-${result.tag_name}-${index}`,
      result,
      directoryLabel,
      reasonText,
      score: isOpen ? computeOpenNovelty(result.relevance_score) : result.relevance_score ?? null,
      sources: result.candidate_sources ?? [],
      targetName: extras.targetName,
    }
  }).sort((a, b) => (b.score ?? -Infinity) - (a.score ?? -Infinity))

  const availableTargetTypes = Array.from(
    new Set(rows.map((row) => row.result.target_type).filter((t): t is string => !!t)),
  ).sort((a, b) => {
    const ai = MOUNT_LEVEL_ORDER.indexOf(a)
    const bi = MOUNT_LEVEL_ORDER.indexOf(b)
    if (ai === -1 && bi === -1) return a.localeCompare(b)
    if (ai === -1) return 1
    if (bi === -1) return -1
    return ai - bi
  })
  const effectiveTargetFilter =
    isOpen && (targetFilter === 'all' || availableTargetTypes.includes(targetFilter))
      ? targetFilter
      : 'all'
  const visibleRows =
    effectiveTargetFilter === 'all'
      ? rows
      : rows.filter((row) => row.result.target_type === effectiveTargetFilter)

  const selected = rows.find((row) => row.key === selectedKey) ?? null
  const selectedEvidence = selected?.result.evidence ?? []
  const selectedSceneMap = selected ? sceneText?.[selected.result.asset_id] : undefined

  // 联网搜索无置信度计算与相似度对齐（相关度），粒度对审核无参考价值 → 这些列不展示
  const relevanceColumn: NonNullable<TableProps<ResultRow>['columns']>[number] = {
    title: isOpen ? '新颖度' : '相关度',
    key: 'relevance_score',
    align: 'right',
    render: (_, { score }) => score === null
      ? <Text type="secondary">—</Text>
      : <span className="ui-num">{score.toFixed(2)}</span>,
  }
  const confidenceColumn: NonNullable<TableProps<ResultRow>['columns']>[number] = {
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
  }
  const websearchHiddenColumns: NonNullable<TableProps<ResultRow>['columns']> = isWebsearch
    ? []
    : [
        {
          title: '粒度',
          key: 'target',
          render: (_, { result, targetName }) =>
            result.target_type === 'character' ? (
              <Tag color="magenta" style={{ marginInlineEnd: 0 }}>
                {formatCharacterLabel(result.target_id, targetName)}
              </Tag>
            ) : (
              <Space size={4} wrap>
                <Tag color={result.target_type === 'content' ? 'default' : 'cyan'} style={{ marginInlineEnd: 0 }}>
                  {TARGET_TYPE_LABELS[result.target_type] ?? result.target_type}
                </Tag>
                {result.target_type === 'scene' && result.target_id && (
                  <Text type="secondary" className="ui-mono" style={{ fontSize: 12 }}>
                    {result.target_id}
                  </Text>
                )}
              </Space>
            ),
        },
        ...(isOpen ? [{
          title: '来源',
          key: 'source',
          render: (_: unknown, row: ResultRow) => row.sources.length > 0
            ? <CandidateSourceTags sources={row.sources} />
            : <Text type="secondary">—</Text>,
        }] : []),
        relevanceColumn,
        confidenceColumn,
      ]

  const tagColumn: NonNullable<TableProps<ResultRow>['columns']>[number] = {
    title: '标签',
    key: 'tag',
    render: (_, { result }) => (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
        <Text strong className="ui-table-text" title={result.tag_name}>{result.tag_name}</Text>
        {/* 开放/联网搜索不在标签列渲染释义：开放有来源列、联网搜索的释义与生成原因同文，避免重复 */}
        {!isOpen && !isWebsearch && result.candidate_description && (
          <Text type="secondary" className="ui-table-text" title={result.candidate_description} style={{ fontSize: 12 }}>
            {result.candidate_description}
          </Text>
        )}
      </div>
    ),
  }
  const directoryColumn: NonNullable<TableProps<ResultRow>['columns']>[number] = {
    title: '目录',
    key: 'directory',
    render: (_, row) =>
      row.directoryLabel === '未归属' ? (
        <Text type="secondary">未归属</Text>
      ) : (
        <span className="ui-table-text" title={row.directoryLabel}>{row.directoryLabel}</span>
      ),
  }
  const reasonColumn: NonNullable<TableProps<ResultRow>['columns']>[number] = {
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
  }
  const evidenceColumn: NonNullable<TableProps<ResultRow>['columns']>[number] = {
    // 联网搜索的证据来自检索资料（web 命中片段）而非场景时间轴 → 标题改「检索资料」
    title: isWebsearch ? '检索资料' : '场景证据',
    key: 'evidence',
    align: 'center',
    render: (_, row) => {
      const count = row.result.evidence.length
      if (count > 0) {
        return (
          <Button
            size="small"
            type="link"
            aria-label={
              isWebsearch
                ? `查看${row.result.tag_name}的 ${count} 条检索资料`
                : `查看${row.result.tag_name}的 ${count} 段场景证据`
            }
            onClick={() => setSelectedKey(row.key)}
          >
            {`${count} 段`}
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
  }

  const columns: NonNullable<TableProps<ResultRow>['columns']> = [
    tagColumn,
    directoryColumn,
    ...websearchHiddenColumns,
    reasonColumn,
    evidenceColumn,
  ]

  // ---- closed 三块列表（v17）：内容级/场景级/角色级分独立列表展示 ----
  // 未勾选（levels 不含）或无该粒度标签输出的块整块不渲染；场景级带
  // 场景 id 列、角色级带角色 id 列、去掉粒度列（粒度由块标题表达）。
  const closedScopeOrder = ['content', 'scene', 'character'] as const
  const closedScopeTitles: Record<string, string> = {
    content: '内容级标签',
    scene: '场景级标签',
    character: '角色级标签',
  }
  const selectedLevels = levels && levels.length > 0 ? levels : ['content', 'scene', 'character']
  const closedBlocks = isClosed
    ? closedScopeOrder
        .filter((scope) => selectedLevels.includes(scope))
        .map((scope) => ({
          scope,
          rows: rows.filter((row) => (row.result.target_type || 'content') === scope),
        }))
        .filter((block) => block.rows.length > 0)
    : []

  function closedScopeColumns(scope: string): NonNullable<TableProps<ResultRow>['columns']> {
    const scopeColumns: NonNullable<TableProps<ResultRow>['columns']> = [
      tagColumn,
      directoryColumn,
    ]
    if (scope !== 'content') {
      scopeColumns.push({
        title: scope === 'scene' ? '场景 id' : '角色 id',
        key: 'target_id',
        render: (_, { result }) => (
          <span className="ui-mono">{result.target_id || '暂无'}</span>
        ),
      })
    }
    scopeColumns.push(relevanceColumn, confidenceColumn, reasonColumn, evidenceColumn)
    return scopeColumns
  }

  return (
    <div className="task-tag-results">
      {isClosed ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          {closedBlocks.map(({ scope, rows: scopeRows }) => (
            <div key={scope} className="task-tag-scope-block" data-testid={`closed-scope-${scope}`}>
              <Typography.Title level={5} className="task-tag-scope-title">
                {`${closedScopeTitles[scope]}（${scopeRows.length}）`}
              </Typography.Title>
              <Table<ResultRow>
                rowKey="key"
                size="small"
                tableLayout="auto"
                columns={closedScopeColumns(scope)}
                dataSource={scopeRows}
                locale={{ emptyText: '暂无标签产出' }}
                pagination={scopeRows.length > 20 ? { pageSize: 20, showSizeChanger: false } : false}
                rowClassName={(row) => (row.key === selected?.key ? 'task-tag-selected' : '')}
              />
            </div>
          ))}
          {closedBlocks.length === 0 && (
            <Table<ResultRow>
              rowKey="key"
              size="small"
              tableLayout="auto"
              columns={closedScopeColumns('content')}
              dataSource={[]}
              locale={{ emptyText: '暂无标签产出' }}
              pagination={false}
            />
          )}
        </div>
      ) : (
        <>
          {isOpen && availableTargetTypes.length > 1 && (
            <Space size={8} align="center" style={{ marginBottom: 12 }}>
              <Text type="secondary" style={{ fontSize: 12.5 }}>
                挂载层级
              </Text>
              <Select
                aria-label="挂载层级筛选"
                size="small"
                style={{ width: 150 }}
                value={effectiveTargetFilter}
                onChange={setTargetFilter}
                options={[
                  { value: 'all', label: `全部层级（${rows.length}）` },
                  ...availableTargetTypes.map((type) => ({
                    value: type,
                    label: MOUNT_LEVEL_LABELS[type] ?? TARGET_TYPE_LABELS[type] ?? type,
                  })),
                ]}
              />
            </Space>
          )}
          <Table<ResultRow>
            rowKey="key"
            size="small"
            tableLayout="auto"
            columns={columns}
            dataSource={visibleRows}
            locale={{ emptyText: '暂无标签产出' }}
            pagination={visibleRows.length > 20 ? { pageSize: 20, showSizeChanger: false } : false}
            rowClassName={(row) => (row.key === selected?.key ? 'task-tag-selected' : '')}
          />
        </>
      )}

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
                          selected.result.target_type === 'character'
                            ? formatCharacterLabel(selected.result.target_id, selected.targetName)
                            : selected.result.target_type === 'scene' && selected.result.target_id
                              ? `${TARGET_TYPE_LABELS[selected.result.target_type] ?? selected.result.target_type}（${selected.result.target_id}）`
                              : (TARGET_TYPE_LABELS[selected.result.target_type] ?? selected.result.target_type),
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
              <section
                className="task-tag-drawer-section"
                aria-label={isWebsearch ? '检索资料' : '场景证据'}
              >
                <Text strong>
                  {`${isWebsearch ? '检索资料' : '场景证据'}（${selectedEvidence.length}）`}
                </Text>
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

          </div>
        )}
      </Drawer>
    </div>
  )
}
