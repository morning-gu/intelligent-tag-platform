import { Alert, Collapse, Descriptions, Empty, Select, Space, Spin, Table, Tag, Typography } from 'antd'
import { useEffect, useRef, useState } from 'react'
import {
  getOpenMovieDiagnostics,
  type OpenMovieAudit,
  type OpenMovieDiagnostics,
  type OpenMovieReviewTrace,
} from '../api/evalOpen'
import { stages } from '../shared/openStages'
import CandidateSourceTags from './CandidateSourceTags'
import { formatOpenScore } from '../shared/openScoring'

const directions = { presentation: '呈现', search: '搜索', recommendation: '推荐' }

export function formatJudgeValueReasons(reasons?: Record<string, string>): string {
  return Object.entries(directions)
    .flatMap(([k, label]) => (reasons?.[k] ? ['内容' + label + '（' + reasons[k] + '）'] : []))
    .join('；')
}

const statuses: Record<string, string> = {
  completed: '已完成',
  cancelled: '已取消',
  failed: '失败',
  timeout: '超时',
  skipped: '已跳过',
  disabled: '已关闭',
  no_directories: '无可用目录',
  no_movie_title: '无影片名',
  unconfigured: '未配置密钥',
}

function raw(data: unknown) {
  return (
    <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 460, overflow: 'auto' }}>
      {JSON.stringify(data, null, 2)}
    </pre>
  )
}

const SOURCE_FILTER_LABELS: Record<string, string> = {
  stage1: '一阶段',
  stage2: '二阶段',
  character: '角色生成',
  web_derived: '衍生梗',
  web_generic: '通用热梗',
}

function formatCharacterTarget(targetId?: string | null, targetName?: string | null): string {
  const name = targetName?.trim()
  const id = targetId?.trim()
  if (name && id) return `角色级 · ${name}（${id}）`
  if (id) return `角色级 · ${id}`
  return '角色级'
}

export function OpenGenerationAudit({
  audit,
  review,
}: {
  audit: OpenMovieAudit | null
  review?: OpenMovieReviewTrace | null
}) {
  const [sourceFilter, setSourceFilter] = useState<string>('all')
  if (!audit?.candidates) return review ? raw(review) : <Empty description="暂无开放生成审计" />
  const webStagesMs: Record<string, number> = {}
  if (audit.web_search.derived?.elapsed_ms != null) {
    webStagesMs.web_derived = audit.web_search.derived.elapsed_ms
  }
  if (audit.web_search.generic?.elapsed_ms != null) {
    webStagesMs.web_generic = audit.web_search.generic.elapsed_ms
  }
  const elapsed = Object.entries({
    ...webStagesMs,
    ...audit.timing?.stages_ms,
    ...review?.timing?.stages_ms,
  })
  const filmReferences = audit.stage2.film_references ?? []
  const charAudit = audit.character && Object.keys(audit.character).length > 0 ? audit.character : undefined
  const charNameById = new Map<string, string>()
  for (const req of charAudit?.requests ?? []) {
    for (const entry of req.characters ?? []) {
      if (entry.character_id && entry.name) charNameById.set(entry.character_id, entry.name)
    }
  }
  for (const mount of audit.accepted ?? []) {
    if (mount.target_type === 'character' && mount.target_id && mount.target_name) {
      charNameById.set(mount.target_id, mount.target_name)
    }
  }
  const requests = [...(audit.timing?.model_calls ?? []), ...(review?.timing?.model_calls ?? [])]
  const formatTime = (ms: number) => (ms < 1000 ? ms + ' ms' : (ms / 1000).toFixed(2) + ' 秒')

  const candidateById = new Map(audit.candidates.map((c) => [c.candidate_id, c]))
  const final = new Map(audit.accepted.map((a) => [a.candidate_id, a]))
  const drops = new Map(audit.dropped.map((d) => [d.candidate_id, d]))
  const before = audit.params.cluster_before_judge
  const clusters = new Map<string, { representative: string; size: number; noise: boolean }>()
  for (const group of audit.clustering.clusters ?? []) {
    const size = group.size ?? group.members.length
    for (const id of group.members) {
      if ((clusters.get(id)?.size ?? 0) < size) clusters.set(id, { ...group, size })
    }
  }
  const rows = audit.candidates.map((c) => ({
    ...c,
    verdict: audit.judge.verdicts?.[c.candidate_id],
    mount: final.get(c.candidate_id),
    drop: drops.get(c.candidate_id),
    cluster: clusters.get(c.candidate_id),
    noiseSamples: audit.clustering.noise_by_candidate?.[c.candidate_id] ?? 0,
  }))
  const availableSources = Array.from(new Set(rows.map((r) => r.source)))
  const visibleRows =
    sourceFilter === 'all' ? rows : rows.filter((r) => r.source === sourceFilter)
  const formatDropFate = (row: (typeof rows)[number]) => {
    const drop = row.drop
    if (!drop) return '未挂载'
    const keptTag = drop.kept_tag ?? (drop.kept ? candidateById.get(drop.kept)?.tag : undefined)
    if (keptTag) return `${drop.why}（并入「${keptTag}」）`
    if (drop.stage === 'clustering') {
      if (drop.noise_samples) return `${drop.why}（${drop.noise_samples} 个噪声样本）`
      const size = drop.cluster_size ?? row.cluster?.size
      const repId = drop.representative ?? row.cluster?.representative
      const repTag = drop.representative_tag ?? (repId ? candidateById.get(repId)?.tag : undefined)
      if ((repId && repId !== row.candidate_id) || drop.why === '非簇代表') {
        const parts = [
          repTag ? `代表「${repTag}」` : null,
          size != null ? `簇内 ${size} 个样本` : null,
        ].filter(Boolean)
        return parts.length > 0 ? `${drop.why}（${parts.join('，')}）` : drop.why
      }
      if (size != null) return `${drop.why}（实际 ${size} 个样本）`
    }
    return drop.why
  }
  const sections = [
    ['逐场请求与合并', audit.stage1],
    ['全片请求与参考', audit.stage2],
    ['角色请求与筛选', charAudit],
    ['搜索记录与目录绑定', audit.web_search],
    ['一阶段聚类', before ? audit.clustering : undefined],
    ['送评候选 ID', audit.judge.input_ids],
    ['生产评分原始响应', audit.judge.trace],
    ['一阶段聚类', before ? undefined : audit.clustering],
    ['语义判重', audit.semantic_dedup],
    ['库词对齐', audit.library],
    ['淘汰明细', audit.dropped],
    ['生成耗时与请求', audit.timing],
    ['独立评审现场', review],
  ] as const
  return (
    <Space orientation="vertical" size={16} style={{ display: 'flex' }}>
      {audit.error && <Alert type="error" title={audit.error} />}
      {audit.skipped_reason && <Alert type="info" title={audit.skipped_reason} />}
      {audit.stage === 'judging' && !audit.error && (
        <Alert
          type="info"
          showIcon
          title={before
            ? `聚类已完成，正在对 ${audit.judge.input_ids?.length} 个候选进行生产评分（Judge）`
            : '生成阶段已完成，正在进行生产评分（Judge），完成后将自动更新最终去向'}
        />
      )}
      <Descriptions
        column={{ xs: 1, sm: 2, xl: 4 }}
        size="small"
        bordered
        items={[
          {
            label: '一阶段',
            key: 'first',
            children:
              (audit.stage1.raw_items ?? 0) + ' 条 · 合并后 ' + (audit.stage1.merged_items ?? 0) + ' 条',
          },
          { label: '二阶段', key: 'second', children: (audit.stage2.items ?? 0) + ' 条' },
          ...(charAudit
            ? [
                {
                  label: '角色生成',
                  key: 'character',
                  children: `合格 ${charAudit.eligible_characters ?? 0} 人 · 送模 ${charAudit.sent_characters ?? 0} 人 · ${charAudit.items ?? 0} 条`,
                },
              ]
            : []),
          ...(['derived', 'generic'] as const).map((key) => {
            const item = audit.web_search[key]
            return {
              key,
              label: key === 'derived' ? '衍生梗' : '通用热梗',
              children: item
                ? [
                    statuses[item.status] ?? item.status,
                    '预算 ' + item.budget + ' 次',
                    '提交 ' + item.submitted + ' 条',
                    item.bound != null ? '绑定 ' + item.bound + ' 条' : null,
                  ]
                    .filter(Boolean)
                    .join(' · ')
                : '—',
            }
          }),
          {
            label: '相似参考',
            key: 'film_references',
            span: { xs: 1, sm: 2, xl: 4 },
            children:
              filmReferences.length > 0
                ? `${filmReferences.length} 部 · ${filmReferences
                    .map((ref) => {
                      const tagCount = Object.values(ref.tags_by_dir ?? {}).reduce(
                        (sum, tags) => sum + tags.length,
                        0,
                      )
                      const details = [
                        ref.similarity != null ? `相似度 ${ref.similarity.toFixed(2)}` : null,
                        tagCount > 0 ? `${tagCount} 个参考标签` : null,
                      ].filter(Boolean)
                      return details.length > 0 ? `《${ref.title}》（${details.join(' · ')}）` : `《${ref.title}》`
                    })
                    .join('、')}`
                : '无（未启用或未命中）',
          },
        ]}
      />
      {review?.error && <Alert type="error" title={review.error} />}
      {elapsed.length > 0 && (
        <Descriptions
          size="small"
          column={{ xs: 1, sm: 2, xl: 4 }}
          title="阶段实际耗时"
          items={elapsed.map(([key, ms]) => ({ key, label: stages[key] ?? key, children: formatTime(ms) }))}
        />
      )}
      {requests.length > 0 && (
        <Collapse
          size="small"
          items={[
            {
              key: 'requests',
              label: `模型调用（${requests.length} 次） · 请求累计 ${formatTime(requests.reduce((n, r) => n + r.elapsed_ms, 0))} · 恢复 ${requests.filter(r => r.recovery).length} 次`,
              children: (
                <Table
                  dataSource={requests}
                  size="small"
                  rowKey="run_id"
                  scroll={{ x: 860 }}
                  expandable={{ expandedRowRender: (row) => raw(row) }}
                  pagination={{ hideOnSinglePage: true, pageSize: 10 }}
                  columns={[
                    { title: '阶段', render: (_, r) => (r.stage ? (stages[r.stage] ?? r.stage) : '—') },
                    { title: '模型', dataIndex: 'model' },
                    { title: '批次', render: (_, r) => r.batch ?? '—' },
                    { title: '排队', render: (_, r) => r.queue_ms == null ? '—' : formatTime(r.queue_ms) },
                    { title: '调用耗时', render: (_, r) => formatTime(r.elapsed_ms) },
                    { title: '输入 / 输出 Token', render: (_, r) => `${r.usage?.prompt_tokens ?? '—'} / ${r.usage?.completion_tokens ?? '—'}` },
                    { title: '尝试', render: (_, r) => r.transport_attempt
                      ? '传输重试' : r.recovery || r.attempt > 0 ? '恢复请求' : '首次' },
                    { title: '结果', render: (_, r) => r.finish_reason === 'length' ? '截断' : r.ok ? '成功' : (r.error ?? '失败') },
                  ]}
                />
              ),
            },
          ]}
        />
      )}
      {availableSources.length > 1 && (
        <Space size={8} align="center">
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            来源筛选
          </Typography.Text>
          <Select
            aria-label="候选来源筛选"
            size="small"
            style={{ width: 150 }}
            value={sourceFilter}
            onChange={setSourceFilter}
            options={[
              { value: 'all', label: `全部来源（${rows.length}）` },
              ...availableSources.map((src) => ({
                value: src,
                label: SOURCE_FILTER_LABELS[src] ?? src,
              })),
            ]}
          />
        </Space>
      )}
      <Table
        rowKey="candidate_id"
        size="small"
        dataSource={visibleRows}
        pagination={{ hideOnSinglePage: true, pageSize: 12 }}
        scroll={{ x: 850 }}
        columns={[
          {
            title: '候选标签',
            dataIndex: 'tag',
            render: (name) => <Typography.Text strong>{name}</Typography.Text>,
          },
          {
            title: '生成来源',
            render: (_, r) => <CandidateSourceTags sources={r.mount?.candidate_sources ?? [r.source]} />,
          },
          {
            title: '取证',
            render: (_, r) => (r.level === 'character' ? '角色' : r.level === 'scene' ? '场景' : '全片'),
          },
          { title: '目标目录', dataIndex: 'dir_path' },
          ...(['relevance', 'semantics', 'value'] as const).map((axis, i) => ({
            title: ['相关性', '语义', '价值'][i],
            render: (_: unknown, r: (typeof rows)[number]) => formatOpenScore(r.verdict?.[axis], true),
          })),
          {
            title: '最终去向',
            render: (_, r) => {
              if (r.mount) {
                const target =
                  r.mount.target_type === 'character'
                    ? formatCharacterTarget(
                        r.mount.target_id,
                        r.mount.target_name ?? charNameById.get(r.mount.target_id),
                      )
                    : r.mount.target_type === 'scene'
                      ? r.mount.target_id
                      : '全片'
                const clusterHint =
                  r.source === 'stage1' && r.mount.target_type === 'content' && r.cluster
                    ? ` · 簇内 ${r.cluster.size} 个样本`
                    : ''
                return (
                  <Tag color="green">
                    {r.mount.tag} · {target}
                    {clusterHint}
                  </Tag>
                )
              }
              if (!r.drop && audit.stage === 'judging') {
                return <Tag color="processing">待评分</Tag>
              }
              if (before && r.drop?.stage === 'clustering') {
                return <>未送评 · {formatDropFate(r)}</>
              }
              return formatDropFate(r)
            },
          },
        ]}
        expandable={{
          expandedRowRender: (r) => (
            <Descriptions
              size="small"
              column={1}
              items={[
                { label: '释义', children: r.desc || '—' },
                {
                  label: '生成线索',
                  children: [r.scenes.join('、'), r.reason].filter(Boolean).join(' · ') || '—',
                },
                { label: '评分结论', children: r.verdict?.score_reason },
                { label: '相关性依据', children: r.verdict?.relevance_reason },
                { label: '语义依据', children: r.verdict?.semantics_reason },
                { label: '价值依据', children: formatJudgeValueReasons(r.verdict?.value_reasons) },
                { label: '评分证据', children: r.verdict?.evidence_scene_ids.join('、') || '—' },
                {
                  label: '聚类',
                  children: r.cluster
                    ? r.cluster.noise
                      ? `噪声（簇内 ${r.cluster.size} 个样本）`
                      : `簇内 ${r.cluster.size} 个样本${
                          candidateById.get(r.cluster.representative)?.tag
                            ? ` · 代表「${candidateById.get(r.cluster.representative)?.tag}」`
                            : ''
                        }`
                    : '—',
                },
                ...(r.noiseSamples ? [{ label: '噪声样本', children: r.noiseSamples }] : []),
                { label: '最终目录', children: r.mount?.dir_path ?? '—' },
              ]}
            />
          ),
        }}
      />
      <Collapse
        size="small"
        items={sections
          .filter(([, value]) => value != null)
          .map(([label, data]) => ({
            key: label,
            label,
            children: raw(data),
          }))}
      />
    </Space>
  )
}

export default function OpenEvalMovieAudit({
  runId,
  tt,
  refreshKey,
}: {
  runId: string
  tt: string
  refreshKey?: string
}) {
  const [data, setData] = useState<OpenMovieDiagnostics | null>(null)
  const [error, setError] = useState<string | null>(null)
  const targetRef = useRef<string>('')

  useEffect(() => {
    let alive = true
    const target = `${runId}:${tt}`
    if (targetRef.current !== target) {
      targetRef.current = target
      setData(null)
      setError(null)
    }
    getOpenMovieDiagnostics(runId, tt)
      .then((body) => {
        if (alive) {
          setData(body)
          setError(null)
        }
      })
      .catch((exc: unknown) => {
        if (alive) setError(exc instanceof Error ? exc.message : String(exc))
      })
    return () => {
      alive = false
    }
  }, [runId, tt, refreshKey])

  if (error && !data) return <Alert type="warning" showIcon title={`无法读取生产审计：${error}`} />
  if (!data) return <Spin size="small" />

  return <OpenGenerationAudit audit={data.audit} review={data.review} />
}
