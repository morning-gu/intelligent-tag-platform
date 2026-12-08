import CandidateSourceTags, { WebMemeEvidence } from './CandidateSourceTags'
import { Button, Descriptions, Drawer, Table, Tag, Tooltip, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { GenerationRunResult } from '../api/generationRuns'
import { TARGET_TYPE_LABELS } from '../shared/labels'
import EvidenceCard from './EvidenceCard'
import './TaskTagResults.css'

const { Text } = Typography
const targetLabels = TARGET_TYPE_LABELS

/** 产出类型（results.json 行的 origin——库内命中判定，不是生成模式）：
 * catalog=命中库内标签（tag_id 必填）、generated=模型新造候选。 */
const RESULT_ORIGIN_LABELS: Record<string, string> = {
  catalog: '库内命中',
  generated: '模型生成',
}

interface ResultRow {
  key: string
  name: string
  result: GenerationRunResult
}

function Directory({ dirId }: { dirId?: string | null }) {
  return dirId ? (
    <Tooltip title={dirId} placement="topLeft">
      <span className="task-tag-ellipsis">{dirId}</span>
    </Tooltip>
  ) : <Text type="secondary">未归属</Text>
}

export default function TaskTagResults({ results }: {
  results: GenerationRunResult[]
}) {
  const [selection, setSelection] = useState<string | null>(null)
  const rows: ResultRow[] = results.map((result, index) => ({
    key: `${result.asset_id}-${result.tag_name}-${index}`,
    name: result.tag_name,
    result,
  }))
  const selected = rows.find((row) => row.key === selection)
  const evidence = selected?.result.evidence ?? []

  const columns: NonNullable<TableProps<ResultRow>['columns']> = [
    {
      title: '标签', key: 'name', width: 155, fixed: 'left',
      render: (_, row) => {
        const first = row.result.evidence[0]
        if (first?.url != null) {
          // 联网搜索标签：首条证据是 web 链接，标签名点击直达来源页；
          // scene_id/0ms 是占位锚点，不做库内场景跳转。
          return (
            <a className="task-tag-ellipsis" title={row.name}
              href={first.url} target="_blank" rel="noopener noreferrer">{row.name}</a>
          )
        }
        return first ? (
          <Link className="task-tag-ellipsis" title={row.name}
            to={`/assets/${row.result.asset_id}?scene=${encodeURIComponent(first.scene_id)}&t=${first.start_ms}`}>{row.name}</Link>
        ) : <Text className="task-tag-ellipsis" title={row.name}>{row.name}</Text>
      },
    },
    {
      title: '明细', key: 'detail', width: 68,
      render: (_, row) => (
        <Button size="small" type="link" aria-label={`查看${row.name}详情`}
          onClick={() => setSelection(row.key)}>查看</Button>
      ),
    },
    {
      title: '目录', key: 'directory',
      render: (_, { result }) => <Directory dirId={result.dir_id} />,
    },
    {
      title: '粒度', key: 'target', width: 74,
      render: (_, { result }) => (
        <Tag color={result.target_type === 'content' ? 'default' : 'cyan'}>
          {targetLabels[result.target_type] ?? result.target_type}
        </Tag>
      ),
    },
    ...(results.some((result) => result.candidate_sources?.length) ? [{
      title: '来源', key: 'source', width: 115,
      render: (_: unknown, { result }: ResultRow) => result.candidate_sources?.length
        ? <CandidateSourceTags sources={result.candidate_sources} /> : '—',
    }] : []),
    {
      title: <Tooltip title="开放生成时表示与库词的相似度">相关度</Tooltip>, key: 'relevance_score', width: 65, align: 'right',
      render: (_, { result }) => result.relevance_score?.toFixed(2) ?? '暂无',
    },
    {
      title: '置信度', key: 'confidence', width: 65, align: 'right',
      render: (_, { result }) => result.confidence.toFixed(2),
    },
    {
      title: '场景证据', key: 'evidence', width: 84,
      render: (_, row) => {
        const count = row.result.evidence.length
        return count > 0 ? (
          <Button size="small" type="link" aria-label={`查看${row.name}的 ${count} 段场景证据`}
            onClick={() => setSelection(row.key)}>{count} 段</Button>
        ) : <Text type="secondary">—</Text>
      },
    },
  ]

  return (
    <div className="task-tag-results">
      <Table<ResultRow> rowKey="key" size="small" tableLayout="fixed" columns={columns}
        dataSource={rows} scroll={{ x: 770 }}
        locale={{ emptyText: '暂无标签产出' }}
        pagination={rows.length > 15 ? { pageSize: 15, showSizeChanger: false } : false}
        rowClassName={(row) => row.key === selected?.key ? 'task-tag-selected' : ''} />
      <Drawer
        title={selected?.name}
        open={selected !== undefined}
        mask={false}
        size="min(500px, 100vw)"
        onClose={() => setSelection(null)}
      >
        {selected && (
          <>
            <Descriptions size="small" column={1} items={[
              ...(selected.result.candidate_description ? [{
                key: 'description', label: '释义', children: selected.result.candidate_description,
              }] : []),
              ...(selected.result.generation_reason ? [{
                key: 'reason', label: '生成理由', children: selected.result.generation_reason,
              }] : []),
              { key: 'directory', label: '目录', children: selected.result.dir_id ?? '未归属' },
              { key: 'origin', label: '来源', children: selected.result.candidate_sources?.length
                ? <CandidateSourceTags sources={selected.result.candidate_sources} />
                : RESULT_ORIGIN_LABELS[selected.result.origin] ?? selected.result.origin },
              ...(selected.result.web_memes?.length ? [{
                key: 'web', label: '网页证据', children: <WebMemeEvidence memes={selected.result.web_memes} />,
              }] : []),
            ]} />
            {evidence.length > 0 && (
              <section className="task-tag-drawer-section" aria-label="场景证据">
                <Text strong>{`场景证据（${evidence.length}）`}</Text>
                <EvidenceCard assetId={selected.result.asset_id} evidence={evidence} />
              </section>
            )}
          </>
        )}
      </Drawer>
    </div>
  )
}
