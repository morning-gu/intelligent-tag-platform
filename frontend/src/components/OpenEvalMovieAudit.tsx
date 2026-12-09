// 单片生产审计与逐次模型响应，展开报告面板时取数。
import type { CandidateSource, WebMeme } from '../api/candidateProvenance'
import CandidateSourceTags, { WebMemeEvidence } from './CandidateSourceTags'
import { SEARCH_PROVIDER_LABELS } from '../shared/labels'
import OpenDropReasons from './OpenDropReasons'
import { TARGET_TYPE_LABELS } from '../shared/labels'
import { formatOpenScore, OPEN_SCORE_DIMENSIONS } from '../shared/openScoring'
import { Alert, Descriptions, Space, Spin, Table, Tag, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useEffect, useState } from 'react'
import {
  getOpenMovieDiagnostics,
  type OpenAuditTiming,
  type OpenMovieAudit,
  type OpenMovieDiagnostics,
  type OpenMovieReviewTrace,
} from '../api/evalOpen'

const NA = '暂无'

interface AuditRow {
  key: string
  tag: string
  scope: string | null
  stage?: number
  sources: CandidateSource[]
  webMemes: WebMeme[]
  description: string | null
  generationReason: string | null
  generatedDirectory: string | null
  mountDirectory: string | null
  mountLevel: string | null
  mountTarget: string | null
  mountReason: string | null
  generatedScenes: string[]
  judgeScenes: string[]
  evidence: string[]
  relevance?: number | null
  semantics?: number | null
  value?: number | null
  valueBreakdown: string
  directory: string
  checks: string
  reason: string
  semanticsReason: string
  valueReasons: string
  scoreReason: string
  quote: string
  outcome: string
  kept: boolean
}

const KIND_LABELS: Record<string, string> = {
  content: '内容级',
  scene: '场景级',
  character: '人物级',
}

const VALUE_DIRECTIONS = [
  ['presentation', '内容呈现'],
  ['search', '内容搜索'],
  ['recommendation', '内容推荐'],
] as const

function formatValueScores(
  scores: Record<string, number> | undefined,
  tagKind: string | undefined,
): string {
  if (!scores) return ''
  const parts = VALUE_DIRECTIONS.map(
    ([direction, label]) => `${label} ${formatOpenScore(scores[direction])}`,
  ).join(' · ')
  const kind = tagKind ? (KIND_LABELS[tagKind] ?? tagKind) : ''
  return kind ? `${kind}：${parts}` : parts
}

export function formatJudgeValueReasons(reasons?: Record<string, string>): string {
  return VALUE_DIRECTIONS.filter(([direction]) => reasons?.[direction])
    .map(([direction, label]) => `${label}（${reasons?.[direction]}）`)
    .join(' · ')
}

function auditRows(audit: OpenMovieAudit): AuditRow[] {
  const verdicts = new Map((audit.verdicts ?? []).map((row) => [row.candidate_id ?? row.tag, row]))
  const dropped = new Map((audit.dropped ?? []).map((row) => [row.candidate_id ?? row.tag, row]))
  const kept = new Map(
    (audit.accepted ?? []).map((row) => [row.candidate_id ?? row.candidate ?? row.tag, row]),
  )
  const mergedInto = new Map(
    (audit.accepted ?? []).flatMap((row) =>
      (row.merged_candidate_ids ?? []).map((id) => [id, row.tag] as const),
    ),
  )
  const truncated = new Set(
    (audit.library?.truncated ?? []).map((row) => row.candidate_id ?? row.tag),
  )
  const merged: NonNullable<typeof audit.merged> =
    audit.merged ?? (audit.candidates ?? []).map((tag) => ({ tag, scope: null }))
  const candidateNames = new Map(merged.map((row) => [row.candidate_id ?? row.tag, row.tag]))
  const clusterOutcomes = new Map(
    audit.clustering?.clusters.flatMap(({ representative, members }) => {
      const name = candidateNames.get(representative)
      const outcome = name ? `聚类未选为代表（代表标签：${name}）` : '聚类未选为代表'
      return members
        .filter((id) => id !== representative)
        .map((id) => [id, outcome] as const)
    }),
  )
  return merged.map((candidate, index) => {
    const id = candidate.candidate_id ?? candidate.tag
    const verdict = verdicts.get(id)
    const final = kept.get(id)
    const drop = dropped.get(id)
    const dedupWinner = drop?.kept_candidate_id
      ? candidateNames.get(drop.kept_candidate_id)
      : undefined
    const why = drop && (dedupWinner ? `${drop.why}（组内保留：${dedupWinner}）` : drop.why)
    const parentTag = mergedInto.get(id)
    const unassigned = audit.error ? '生产中断' : '未进入产出'
    const outcome = final
      ? final.tag === candidate.tag
        ? '保留'
        : `保留（库内标准名：${final.tag}）`
      : ((parentTag ? `合并至「${parentTag}」` : why) ??
        (truncated.has(id) ? '超出队列配额' : (clusterOutcomes.get(id) ?? unassigned)))
    const fits = verdict?.dir_fits ?? {}
    const targets = audit.directory_targets?.[id] ?? Object.keys(fits)
    const directoryName = (dirId?: string | null) =>
      dirId ? (audit.directory_paths?.[dirId] ?? dirId) : null
    const checks = targets
      .map((dirId) => `${directoryName(dirId)} ${directoryFit(fits[dirId])}`)
      .join(' · ')
    const displayedFit = final?.dir_id ? (fits[final.dir_id] ?? verdict?.in_dir) : verdict?.in_dir
    const directory =
      final?.origin === 'catalog'
        ? '库内复用'
        : displayedFit == null && Object.keys(fits).length
          ? '见目录判决'
          : directoryFit(displayedFit)
    const stageSource: CandidateSource | undefined =
      candidate.stage === 1
        ? 'scene'
        : candidate.stage === 2
          ? 'film'
          : candidate.stage === 3
            ? 'web'
            : undefined
    const source = candidate.candidate_source ?? stageSource
    return {
      key: candidate.candidate_id ?? `${candidate.tag}-${index}`,
      tag: candidate.tag,
      scope: candidate.scope ?? null,
      stage: candidate.stage,
      sources: final?.candidate_sources?.length
        ? final.candidate_sources
        : source
          ? [source]
          : [],
      webMemes: final?.web_memes?.length
        ? final.web_memes
        : candidate.web_meme
          ? [candidate.web_meme]
          : [],
      description: final?.description || candidate.description || null,
      generationReason: candidate.generation_reason || null,
      generatedDirectory: directoryName(candidate.generated_dir_id),
      mountDirectory: final?.dir_path || directoryName(final?.dir_id),
      mountLevel: final?.target_type
        ? (TARGET_TYPE_LABELS[final.target_type] ?? final.target_type)
        : null,
      mountTarget: final?.target_id ?? null,
      mountReason: final?.dir_reason ?? null,
      generatedScenes: candidate.scenes ?? [],
      judgeScenes: verdict?.scenes ?? [],
      evidence: final?.evidence ?? [],
      relevance: verdict?.relevance,
      semantics: verdict?.semantics,
      value: verdict?.value,
      valueBreakdown: formatValueScores(verdict?.value_scores, verdict?.tag_kind),
      directory,
      checks,
      hasVerdict: verdict !== undefined,
      reason: verdict?.reason ?? '',
      semanticsReason: verdict?.semantics_reason ?? '',
      valueReasons: formatJudgeValueReasons(verdict?.value_reasons),
      scoreReason: verdict?.score_reason ?? '',
      quote: verdict?.quote ?? '',
      outcome,
      kept: final !== undefined,
    }
  })
}

function directoryFit(value: boolean | null | undefined): string {
  if (value === true) return '属于'
  if (value === false) return '不属于'
  return '未判'
}

interface ResponseRow {
  label: string
  raw?: string
  error?: string
}

function ResponseDetails({ title, responses }: { title: string; responses: ResponseRow[] }) {
  if (!responses.length) return null
  return (
    <details>
      <summary>
        {title}（{responses.length} 次）
      </summary>
      <Space orientation="vertical" size={8} style={{ display: 'flex' }}>
        {responses.map(({ label, raw, error }, index) => (
          <details key={`${label}-${index}`}>
            <summary>
              {label}
              {error ? ` · ${error}` : ''}
            </summary>
            <pre className="ui-code-block">{raw || '无响应文本'}</pre>
          </details>
        ))}
      </Space>
    </details>
  )
}

function buildColumns(showLegacyDirFit: boolean): TableProps<AuditRow>['columns'] {
  return [
    {
      title: '候选标签',
      dataIndex: 'tag',
      render: (tag, row) => (
        <Space orientation="vertical" size={1}>
          <Typography.Text strong>{tag}</Typography.Text>
          {row.description && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {row.description}
            </Typography.Text>
          )}
        </Space>
      ),
    },
    {
      title: '生成来源',
      render: (_, row) =>
        row.sources.length > 0 ? (
          <CandidateSourceTags sources={row.sources} />
        ) : row.scope === 'scene' ? (
          '场景级'
        ) : row.scope === 'film' ? (
          '全片级'
        ) : (
          NA
        ),
    },
    { title: '挂载目录', render: (_, row) => row.mountDirectory ?? '—' },
    { title: '挂载层级', render: (_, row) => row.mountLevel ?? '—' },
    ...OPEN_SCORE_DIMENSIONS.map(({ key, title }) => ({
      key,
      title,
      render: (_: unknown, row: AuditRow) => formatOpenScore(row[key], true),
    })),
    ...(showLegacyDirFit
      ? [{ title: '目录契合', render: (_: unknown, row: AuditRow) => row.directory }]
      : []),
    {
      title: '去向',
      render: (_, row) =>
        row.kept ? (
          <Tag color="green">{row.outcome}</Tag>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            {row.outcome}
          </Typography.Text>
        ),
    },
  ]
}

export default function OpenEvalMovieAudit({ runId, tt }: { runId: string; tt: string }) {
  const [data, setData] = useState<OpenMovieDiagnostics | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let alive = true
    getOpenMovieDiagnostics(runId, tt)
      .then((body) => {
        if (alive) setData(body)
      })
      .catch((exc: unknown) => {
        if (alive) setError(exc instanceof Error ? exc.message : String(exc))
      })
    return () => {
      alive = false
    }
  }, [runId, tt])

  if (error) return <Alert type="warning" showIcon title={`无法读取生产审计：${error}`} />
  if (!data) return <Spin size="small" />

  return <OpenGenerationAudit audit={data.audit} review={data.review} />
}

const STAGE_LABELS: Record<string, string> = {
  frames: '关键帧准备',
  library_context: '库词素材准备',
  generation: '候选生成',
  web_wait: '等待网络热梗',
  judge: 'Judge',
  filter: '候选过滤',
  clustering: '聚类',
  semantic_dedup: '语义判重',
  library_alignment: '库词对齐',
  mount: '配额与挂载',
  description: '释义补写',
  independent_review: '独立复评',
}

function duration(ms: number): string {
  if (ms < 1000) return `${ms} 毫秒`
  if (ms < 60000) return `${(ms / 1000).toFixed(2)} 秒`
  return `${Math.floor(ms / 60000)} 分 ${Math.floor(ms / 1000) % 60} 秒`
}

function AuditTiming({ timing, label }: { timing: OpenAuditTiming; label: string }) {
  return (
    <details>
      <summary>{label}</summary>
      <ul style={{ margin: '6px 0 8px', paddingLeft: 20, fontSize: 12.5, color: 'var(--ink-secondary)' }}>
        {Object.entries(timing.stages_ms).map(([stage, ms]) => (
          <li key={stage}>
            {STAGE_LABELS[stage] ?? stage} · {duration(ms)}
          </li>
        ))}
      </ul>
      {timing.model_calls.length > 0 && (
        <details>
          <summary>模型调用（{timing.model_calls.length} 次）</summary>
          <ol style={{ margin: '6px 0 0', paddingLeft: 20, fontSize: 12.5, color: 'var(--ink-secondary)' }}>
            {timing.model_calls.map((call, index) => (
              <li key={index} style={{ marginBottom: 4 }}>
                {call.stage ? (STAGE_LABELS[call.stage] ?? call.stage) : '模型'} ·{' '}
                {duration(call.elapsed_ms)}
                {call.attempt > 0 && ` · 业务重试 ${call.attempt}`}
                {call.recovery && ' · 恢复请求'}
                {!call.ok && ` · 失败${call.error ? `（${call.error}）` : ''}`}
                {' · '}
                {call.run_id}
                {call.model && ` · ${call.model}`}
                {call.requests.length > 0 && (
                  <ul style={{ marginTop: 4, paddingLeft: 18 }}>
                    {call.requests.map((request) => (
                      <li key={request.attempt}>
                        {request.attempt === 0 ? '底层请求' : `传输重试 ${request.attempt}`}
                        {' · '}
                        {duration(request.elapsed_ms)} ·{' '}
                        {request.json_mode ? 'JSON 模式' : '普通模式'}
                        {!request.ok && ` · ${request.error ?? '失败'}`}
                        {!!request.http_sends?.length && (
                          <ul style={{ marginTop: 2, paddingLeft: 18 }}>
                            {request.http_sends.map((send) => (
                              <li key={send.attempt}>
                                {send.attempt === 0 ? 'HTTP 发送' : `SDK 重试 ${send.attempt}`}
                                {' · 到响应头 '}
                                {duration(send.headers_elapsed_ms)}
                                {' · '}
                                {send.status_code ?? send.error ?? '未返回状态'}
                              </li>
                            ))}
                          </ul>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ol>
        </details>
      )}
    </details>
  )
}

export function OpenGenerationAudit({
  audit,
  review,
}: {
  audit: OpenMovieAudit | null
  review?: OpenMovieReviewTrace | null
}) {
  const [rawOpen, setRawOpen] = useState(false)
  const web = audit?.web_search
  const webProviderLabel = web?.provider
    ? (SEARCH_PROVIDER_LABELS[web.provider] ?? web.provider)
    : null
  const rows = audit ? auditRows(audit) : []
  const showLegacyDirFit = (audit?.verdicts ?? []).some(
    (row) => (row.dir_fits && Object.keys(row.dir_fits).length > 0) || row.in_dir !== undefined,
  )
  const columns = buildColumns(showLegacyDirFit)
  const candidateLabel = rows.some((row) => row.stage) ? '送审候选' : '合并候选'
  const dropCounts = new Map<string, number>()
  for (const drop of audit?.dropped ?? []) {
    dropCounts.set(drop.why, (dropCounts.get(drop.why) ?? 0) + 1)
  }
  const judgeErrors = new Map(
    audit?.judge_trace?.errors?.map(({ attempt, error }) => [attempt, error]),
  )
  const judgeRaw = new Map(
    audit?.judge_trace?.raw?.map(({ attempt, content }) => [attempt, content]),
  )
  const judgeResponses = [...new Set([...judgeRaw.keys(), ...judgeErrors.keys()])]
    .sort((a, b) => a - b)
    .map((attempt) => ({
      label: `judge 第 ${attempt + 1} 次`,
      raw: judgeRaw.get(attempt),
      error: judgeErrors.get(attempt),
    }))
  const reviewResponses = (review?.batches ?? []).map((batch) => ({
    label: `${batch.batch}#${batch.attempt}${batch.targets?.length ? ` · ${batch.targets.join('、')}` : ''}`,
    raw: batch.raw,
    error: batch.missing?.length ? `${batch.error}（缺少 ${batch.missing.join('、')}）` : batch.error,
  }))
  const reviewErrors = Object.entries(review?.errors ?? {})

  return (
    <Space orientation="vertical" size={10} style={{ display: 'flex' }}>
      {audit?.generation_attempts?.map(
        (attempt) =>
          attempt.timing && (
            <AuditTiming
              key={attempt.attempt}
              timing={attempt.timing}
              label={`第 ${attempt.attempt + 1} 次生成耗时（${duration(attempt.elapsed_ms)}）`}
            />
          ),
      )}
      {audit?.timing && <AuditTiming timing={audit.timing} label="生成阶段耗时" />}
      {review?.timing && <AuditTiming timing={review.timing} label="独立复评耗时" />}
      {audit?.skipped_reason && (
        <Typography.Text type="secondary">{audit.skipped_reason}</Typography.Text>
      )}
      {audit?.error && <Alert type="error" showIcon title={`生产中断：${audit.error}`} />}
      {audit ? (
        <>
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            {candidateLabel} {rows.length} 条 · judge 判决 {audit.verdicts?.length ?? 0} 条 · 最终保留{' '}
            {audit.accepted?.length ?? 0} 条
          </Typography.Text>
          {web?.status === 'disabled' && (
            <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
              本次已关闭网络热梗搜索
            </Typography.Text>
          )}
          {web?.status === 'unconfigured' && (
            <Alert
              type="warning"
              showIcon
              title={
                webProviderLabel
                  ? `网络热梗搜索服务未配置（${webProviderLabel}）`
                  : '网络热梗搜索服务未配置'
              }
            />
          )}
          {web?.status === 'completed' && (
            <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
              网络候选 {web.submitted ?? 0} 条 · 完成归类 {web.bound ?? 0} 条
              {webProviderLabel ? ` · 搜索引擎 ${webProviderLabel}` : ''}
            </Typography.Text>
          )}
          {(web?.status === 'timeout' || web?.status === 'failed') && (
            <Alert
              type="warning"
              showIcon
              title={`${web.status === 'timeout' ? '网络搜索超时' : '网络搜索失败'}${webProviderLabel ? `（${webProviderLabel}）` : ''}`}
            />
          )}
          <OpenDropReasons
            reasons={[...dropCounts].map(([reason, count]) => ({ reason, count }))}
          />
          {judgeErrors.size > 0 && (
            <Alert type="warning" showIcon title={`judge 有 ${judgeErrors.size} 次调用出现异常`} />
          )}
          {rows.length > 0 ? (
            <Table<AuditRow>
              size="small"
              rowKey="key"
              columns={columns}
              dataSource={rows}
              pagination={rows.length > 50 ? { pageSize: 50, showSizeChanger: false } : false}
              scroll={{ x: 1080 }}
              expandable={{
                expandedRowRender: (row) => (
                  <div className="ui-subpanel">
                    <Descriptions
                      size="small"
                      column={1}
                      items={[
                        ...(row.generationReason
                          ? [{ key: 'generation-reason', label: '生成理由', children: row.generationReason }]
                          : []),
                        ...(row.generatedDirectory
                          ? [{ key: 'generated-dir', label: '生成目录', children: row.generatedDirectory }]
                          : []),
                        ...(row.mountTarget
                          ? [{ key: 'mount-target', label: '挂载对象', children: row.mountTarget }]
                          : []),
                        ...(row.mountReason
                          ? [{ key: 'mount-reason', label: '挂载理由', children: row.mountReason }]
                          : []),
                        ...(row.generatedScenes.length
                          ? [
                              {
                                key: 'generated-scenes',
                                label: '生成来源场景',
                                children: row.generatedScenes.join('、'),
                              },
                            ]
                          : []),
                        ...(row.judgeScenes.length
                          ? [
                              {
                                key: 'judge-scenes',
                                label: 'Judge 引用场景',
                                children: row.judgeScenes.join('、'),
                              },
                            ]
                          : []),
                        ...(row.evidence.length
                          ? [
                              {
                                key: 'evidence',
                                label: '挂载依据',
                                children: row.evidence.join('、'),
                              },
                            ]
                          : []),
                        ...(!row.kept
                          ? [{ key: 'outcome', label: '去向', children: row.outcome }]
                          : []),
                        {
                          key: 'reason',
                          label: row.scoreReason ? '相关性理由' : 'judge 理由',
                          children: row.reason || NA,
                        },
                        ...(row.semanticsReason
                          ? [{ key: 'semantics-reason', label: '语义理由', children: row.semanticsReason }]
                          : []),
                        ...(row.webMemes.length
                          ? [
                              {
                                key: 'web',
                                label: '网页证据',
                                children: <WebMemeEvidence memes={row.webMemes} />,
                              },
                            ]
                          : []),
                        ...(row.quote ? [{ key: 'quote', label: '原文摘录', children: row.quote }] : []),
                        ...(row.valueBreakdown
                          ? [{ key: 'value', label: '价值明细', children: row.valueBreakdown }]
                          : []),
                        ...(row.valueReasons
                          ? [{ key: 'value-reasons', label: '价值理由', children: row.valueReasons }]
                          : []),
                        ...(row.scoreReason
                          ? [{ key: 'score-reason', label: '评分判定', children: row.scoreReason }]
                          : []),
                        ...(showLegacyDirFit && row.checks
                          ? [{ key: 'dirs', label: '目录判决', children: row.checks }]
                          : []),
                      ]}
                    />
                  </div>
                ),
              }}
            />
          ) : (
            <Typography.Text type="secondary">该片没有候选记录</Typography.Text>
          )}
        </>
      ) : (
        <Typography.Text type="secondary">
          该片没有生产审计（produce 失败或未落盘）
        </Typography.Text>
      )}
      {review?.error && <Alert type="warning" showIcon title={`评审失败：${review.error}`} />}
      {reviewErrors.length > 0 && (
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          评审未完成：{reviewErrors.map(([id, reason]) => `${id} ${reason}`).join('；')}
        </Typography.Text>
      )}
      <ResponseDetails title="judge 原始响应" responses={judgeResponses} />
      <ResponseDetails title="独立评审原始响应" responses={reviewResponses} />
      {audit && (
        <details onToggle={(event) => setRawOpen(event.currentTarget.open)}>
          <summary>完整生产审计</summary>
          {rawOpen && (
            <pre className="ui-code-block" style={{ maxHeight: 400 }}>
              {JSON.stringify(audit, null, 2)}
            </pre>
          )}
        </details>
      )}
    </Space>
  )
}
