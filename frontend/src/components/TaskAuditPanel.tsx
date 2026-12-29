// 内容打标任务详情「审计」Tab：根据不同生成模式（open / closed / websearch）
// 各自中间过程与数据结构展示对应的审计内容与产物下载。
import {
  Alert,
  Descriptions,
  Empty,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
  Typography,
} from 'antd'
import type { TableProps } from 'antd'
import { useState } from 'react'
import type { TraceCandidate } from '../api/eval'
import {
  runFileUrl,
  type ClosedMovieAudit,
  type ClosedTagConfidenceAudit,
  type GenerationRunDetail,
  type GenerationRunResult,
  type WebSearchAuditHit,
  type WebSearchDirAudit,
  type WebSearchDroppedTag,
  type WebSearchMovieAudit,
} from '../api/generationRuns'
import { SEARCH_PROVIDER_LABELS } from '../shared/labels'
import { formatDuration } from '../api/time'
import { FunnelBars } from './ClosedEvalMovieTable'
import { OpenGenerationAudit } from './OpenEvalMovieAudit'
import { OpenJudgeSection } from './OpenReportPresentation'
import { DownloadIcon } from './ui/Icons'
import type { StageTiming, StageUsage } from '../api/generationRuns'

const NA = '—'

const CLOSED_OUTCOME_LABELS: Record<string, string> = {
  kept: '保留',
  unmentioned: '未提及',
  gate: '门控丢弃',
  unmountable: '挂载失败',
  m_cap: '上限截断',
}

const CLOSED_OUTCOME_COLORS: Record<string, string> = {
  kept: 'green',
  unmentioned: 'default',
  gate: 'orange',
  unmountable: 'volcano',
  m_cap: 'blue',
}

const CLOSED_OUTCOME_OPTIONS = [
  { value: 'all', label: '全部结局' },
  ...Object.entries(CLOSED_OUTCOME_LABELS).map(([value, label]) => ({ value, label })),
]

const MODALITY_LABELS: Record<string, string> = {
  content: '剧情描述 (content)',
  scene: '场景描述 (scene)',
  frame: '关键帧 (frame)',
}

/** 联网目录任务类型词表（v6 归纳 + v5 分类/新词）。 */
const DIR_TASK_TYPE_LABELS: Record<string, string> = {
  classify: '分类',
  newword: '新词',
  summary: '归纳',
}

/** v6 归纳关键字来源词表（custom=定制检索词 / generated=模型生成关键字）。 */
const KEYWORD_SOURCE_LABELS: Record<string, string> = {
  custom: '定制',
  generated: '生成',
}

function fmtNum(v: number | null | undefined, digits = 4): string {
  if (v == null) return NA
  return Number(v.toFixed(digits)).toString()
}

function ArtifactDownloads({
  runId,
  hasResults,
  extraFiles,
}: {
  runId: string
  hasResults: boolean
  extraFiles: Array<{ path: string; label: string }>
}) {
  return (
    <section className="ui-report-section" aria-label="产物下载">
      <Typography.Title level={5} className="ui-section-heading">
        产物下载
      </Typography.Title>
      <div className="ui-download-list">
        <a className="ui-download-pill" href={runFileUrl(runId, 'meta.json')} download>
          <DownloadIcon />
          <span>任务信息 (meta.json)</span>
        </a>
        {hasResults && (
          <a className="ui-download-pill" href={runFileUrl(runId, 'results.json')} download>
            <DownloadIcon />
            <span>生成结果 (results.json)</span>
          </a>
        )}
        {extraFiles.map((file) => (
          <a
            key={file.path}
            className="ui-download-pill"
            href={runFileUrl(runId, file.path)}
            download
          >
            <DownloadIcon />
            <span>{file.label}</span>
          </a>
        ))}
      </div>
    </section>
  )
}

/** 开放模式审计：Judge 漏斗、评分分布、生成口径与候选生产审计明细。 */
function OpenTaskAudit({
  detail,
  results,
}: {
  detail: GenerationRunDetail
  results: GenerationRunResult[]
}) {
  const audits = detail.audit ?? {}
  const entries = Object.entries(audits)
  const firstAudit = entries[0]?.[1]
  const params = firstAudit?.params
  const webProvider = params?.web_memes_provider ?? firstAudit?.web_search?.provider
  const webProviderLabel = webProvider
    ? (SEARCH_PROVIDER_LABELS[webProvider] ?? webProvider)
    : null

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {detail.judge && <OpenJudgeSection judge={detail.judge} />}

      {params && (
        <section className="ui-report-section" aria-label="生成口径">
          <Typography.Title level={5} className="ui-section-heading">
            生成口径
          </Typography.Title>
          <div className="ui-subpanel">
            <Descriptions
              size="small"
              column={{ xs: 1, sm: 3 }}
              items={[
                {
                  key: 'modalities',
                  label: '输入模态',
                  children: params.modalities?.join('、') || NA,
                },
                {
                  key: 'batch',
                  label: '场景 × 目录合批',
                  children: params.generation_batch
                    ? `${params.generation_batch.scenes} × ${params.generation_batch.directories}`
                    : NA,
                },
                ...(params.generation_batch?.characters != null
                  ? [
                      {
                        key: 'character_batch',
                        label: '每批角色数',
                        children: `${params.generation_batch.characters} 人（仅角色生成）`,
                      },
                    ]
                  : []),
                {
                  key: 'budget',
                  label: '搜索预算',
                  children: params.web_memes_enabled ? '衍生梗 '+params.web_derived_budget+' 次 · 通用热梗 '+params.web_generic_budget+' 次' : NA,
                },
                {
                  key: 'web',
                  label: '网络热梗搜索',
                  children:
                    params.web_memes_enabled == null
                      ? NA
                      : params.web_memes_enabled
                        ? webProviderLabel
                          ? `已启用（${webProviderLabel}）`
                          : '已启用'
                        : '已关闭',
                },
              ]}
            />
          </div>
        </section>
      )}

      <section className="ui-report-section" aria-label="生产审计">
        <Typography.Title level={5} className="ui-section-heading">
          候选流向与阶段耗时
        </Typography.Title>
        {entries.length === 0 ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无开放生产审计数据" />
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            {entries.map(([assetId, audit]) => (
              <div key={assetId} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {entries.length > 1 && (
                  <Typography.Text strong className="ui-mono">
                    {assetId}
                  </Typography.Text>
                )}
                <OpenGenerationAudit audit={audit} />
              </div>
            ))}
          </div>
        )}
      </section>

      <ArtifactDownloads
        runId={detail.run_id}
        hasResults={results.length > 0}
        extraFiles={entries.map(([assetId]) => ({
          path: `audit/${encodeURIComponent(assetId)}.json`,
          label: `${assetId} 审计 JSON`,
        }))}
      />
    </div>
  )
}

function ClosedConfidenceDetail({ row }: { row: ClosedTagConfidenceAudit }) {
  const modalities = ['content', 'scene', 'frame']
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div className="ui-bento-3">
        <div className="ui-subpanel">
          <Typography.Text strong style={{ fontSize: 12.5 }}>
            Ccons 评分一致性
          </Typography.Text>
          {row.cons_partial && (
            <Tag color="orange" style={{ marginLeft: 8 }}>
              降级补位
            </Tag>
          )}
          <div style={{ marginTop: 6, fontSize: 12.5, color: 'var(--ink-secondary)' }} className="ui-num">
            <div>{`三次 Sevi：${row.sevi_scores.map((s) => fmtNum(s)).join(' / ') || NA}`}</div>
            <div>{`方差 As：${fmtNum(row.variance)}`}</div>
            <div>{`Ccons：${fmtNum(row.c_cons)}`}</div>
          </div>
        </div>

        <div className="ui-subpanel">
          <Typography.Text strong style={{ fontSize: 12.5 }}>
            Cver 证据核验
          </Typography.Text>
          {row.ver_partial && (
            <Tag color="orange" style={{ marginLeft: 8 }}>
              占位 0.5
            </Tag>
          )}
          <div style={{ marginTop: 6, fontSize: 12.5, color: 'var(--ink-secondary)' }} className="ui-num">
            {modalities.map((m) => {
              const verdict = row.verify_score?.[m]
              if (!verdict) return null
              return (
                <div key={m}>
                  {`${MODALITY_LABELS[m] ?? m}: Rn=${verdict.r} ${verdict.sufficiency || NA} T=${verdict.t ?? NA} V=${verdict.v ?? NA} Qn=${fmtNum(row.ver_weights?.[m], 2)}`}
                </div>
              )
            })}
            <div>{`Cver：${fmtNum(row.c_ver)}`}</div>
          </div>
        </div>

        <div className="ui-subpanel">
          <Typography.Text strong style={{ fontSize: 12.5 }}>
            Cmod 跨模态一致性
          </Typography.Text>
          {row.mod_partial && (
            <Tag color="orange" style={{ marginLeft: 8 }}>
              占位 0.5
            </Tag>
          )}
          <div style={{ marginTop: 6, fontSize: 12.5, color: 'var(--ink-secondary)' }} className="ui-num">
            <div>
              {`强度：${modalities.map((m) => `${m}=${row.modality_scores?.[m] ?? NA}`).join(' · ')}`}
            </div>
            <div>
              {`差值：d12=${fmtNum(row.pairwise_d?.d12, 2)} d13=${fmtNum(row.pairwise_d?.d13, 2)} d23=${fmtNum(row.pairwise_d?.d23, 2)}`}
            </div>
            <div>{`Cs=${fmtNum(row.c_s)} · Cc=${fmtNum(row.c_c)} · Cmod=${fmtNum(row.c_mod)}`}</div>
          </div>
        </div>
      </div>
    </div>
  )
}

const STAGE_LABELS: Record<string, string> = {
  recall: '召回（recall）',
  relevance: '相关性打分（relevance）',
  evidence: '证据打分（evidence）',
  confidence: '置信度（confidence）',
}

function fmtTokens(v: number): string {
  return v.toLocaleString('en-US')
}

/** 四阶段 token 用量行（v19）：usage 为该阶段累计；total 恒非空对象
 * （调用方负责判空跳过整节）。缺阶段由后端口径=未上报=零，不渲染行。
 * timing（v20 埋点）缺省不渲染——旧 run 快照无该键。 */
function StageUsageRow({
  label,
  usage,
  timing,
}: {
  label: string
  usage: StageUsage
  timing?: StageTiming
}) {
  const total = usage.prompt_tokens + usage.completion_tokens
  const avgMs = timing && timing.calls > 0 ? Math.round(timing.total_ms / timing.calls) : null
  return (
    <div className="ui-subpanel" style={{ display: 'flex', gap: 12, alignItems: 'center' }}>
      <Typography.Text strong style={{ minWidth: 190, fontSize: 12.5 }}>
        {label}
      </Typography.Text>
      <span className="ui-num" style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
        {`调用 ${fmtTokens(usage.calls)} 次 · 输入 ${fmtTokens(usage.prompt_tokens)} · 输出 ${fmtTokens(usage.completion_tokens)}`}
      </span>
      {timing && (
        <span className="ui-num" style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
          {`平均 ${fmtTokens(avgMs ?? 0)} ms · 最小 ${fmtTokens(timing.min_ms)} · 最大 ${fmtTokens(timing.max_ms)}`}
        </span>
      )}
      <Typography.Text strong className="ui-num" style={{ marginLeft: 'auto' }}>
        {`${fmtTokens(total)} tokens`}
      </Typography.Text>
    </div>
  )
}

function ClosedStageUsageSection({
  stageUsage,
  stageTiming,
}: {
  stageUsage?: Record<string, StageUsage>
  stageTiming?: Record<string, StageTiming>
}) {
  const stages = Object.entries(stageUsage ?? {})
  const totalCalls = stages.reduce((sum, [, u]) => sum + u.calls, 0)
  const totalTokens = stages.reduce(
    (sum, [, u]) => sum + u.prompt_tokens + u.completion_tokens,
    0,
  )
  const totalMs = Object.values(stageTiming ?? {}).reduce((sum, t) => sum + t.total_ms, 0)
  return (
    <section className="ui-report-section" aria-label="闭环各阶段 token 消耗">
      <Typography.Title level={5} className="ui-section-heading">
        各阶段 Token 消耗
      </Typography.Title>
      {stages.length === 0 ? (
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          暂无（旧任务数据未统计阶段用量）
        </Typography.Text>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {stages.map(([stage, usage]) => (
            <StageUsageRow
              key={stage}
              label={STAGE_LABELS[stage] ?? stage}
              usage={usage}
              timing={stageTiming?.[stage]}
            />
          ))}
          <div className="ui-kpi-row" style={{ marginTop: 4 }}>
            <Statistic title="总调用次数" value={totalCalls} />
            <Statistic title="总 Token 消耗" value={totalTokens} />
            {totalMs > 0 && <Statistic title="LLM 调用总耗时" value={formatDuration(totalMs)} />}
          </div>
        </div>
      )}
    </section>
  )
}

function ClosedAssetAuditBlock({ audit }: { audit: ClosedMovieAudit }) {
  const [outcomeFilter, setOutcomeFilter] = useState<string>('all')
  const counts = audit.funnel
  const passedGate = counts.n_mentioned - counts.n_gate
  const mountedOk = passedGate - counts.n_unmountable
  const filteredCandidates =
    outcomeFilter === 'all'
      ? audit.trace.candidates
      : audit.trace.candidates.filter((c) => c.outcome === outcomeFilter)

  const traceColumns: TableProps<TraceCandidate>['columns'] = [
    {
      title: '标签',
      key: 'tag',
      render: (_, c) => <Typography.Text strong>{c.tag_name ?? c.tag_id}</Typography.Text>,
    },
    {
      title: '目录',
      dataIndex: 'dir_id',
      onHeaderCell: () => ({ className: 'ui-nowrap' }),
      onCell: () => ({ className: 'ui-nowrap' }),
      render: (dirId: string, c) => c.dir_path ?? audit.directory_paths?.[dirId] ?? dirId,
    },
    {
      title: '召回分 (Semb)',
      dataIndex: 'recall',
      width: 112,
      align: 'right',
      render: (v: number) => <span className="ui-num">{fmtNum(v)}</span>,
    },
    {
      title: '批次',
      dataIndex: 'batch',
      width: 68,
      align: 'right',
      render: (v: number) => <span className="ui-num">{v}</span>,
    },
    {
      title: '适用度 (A)',
      dataIndex: 'applicability',
      width: 90,
      align: 'right',
      render: (v: number | null) => <span className="ui-num">{v ?? NA}</span>,
    },
    {
      title: '综合分 (Sf)',
      dataIndex: 'sf',
      width: 96,
      align: 'right',
      render: (v: number | null) => <span className="ui-num">{fmtNum(v)}</span>,
    },
    {
      title: '结局',
      dataIndex: 'outcome',
      width: 100,
      render: (outcome: string) => (
        <Tag color={CLOSED_OUTCOME_COLORS[outcome] ?? 'default'} style={{ marginInlineEnd: 0 }}>
          {CLOSED_OUTCOME_LABELS[outcome] ?? outcome}
        </Tag>
      ),
    },
  ]

  const confidenceColumns: TableProps<ClosedTagConfidenceAudit>['columns'] = [
    {
      title: '标签',
      dataIndex: 'tag_name',
      render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
    },
    {
      title: 'Ccons（评分一致）',
      dataIndex: 'c_cons',
      width: 140,
      align: 'right',
      render: (v: number | null, r) => (
        <Space size={4}>
          <span className="ui-num">{fmtNum(v)}</span>
          {r.cons_partial && <Tag color="orange">降级</Tag>}
        </Space>
      ),
    },
    {
      title: 'Cver（证据核验）',
      dataIndex: 'c_ver',
      width: 140,
      align: 'right',
      render: (v: number | null, r) => (
        <Space size={4}>
          <span className="ui-num">{fmtNum(v)}</span>
          {r.ver_partial && <Tag color="orange">降级</Tag>}
        </Space>
      ),
    },
    {
      title: 'Cmod（跨模态一致）',
      dataIndex: 'c_mod',
      width: 150,
      align: 'right',
      render: (v: number | null, r) => (
        <Space size={4}>
          <span className="ui-num">{fmtNum(v)}</span>
          {r.mod_partial && <Tag color="orange">降级</Tag>}
        </Space>
      ),
    },
    {
      title: 'Craw（综合置信度）',
      dataIndex: 'c_raw',
      width: 150,
      align: 'right',
      render: (v: number | null) => (
        <Typography.Text strong className="ui-num">
          {fmtNum(v)}
        </Typography.Text>
      ),
    },
  ]

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      <section className="ui-report-section" aria-label="闭环召回与筛选漏斗">
        <Typography.Title level={5} className="ui-section-heading">
          召回与筛选漏斗
        </Typography.Title>
        <div className="ui-subpanel" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div className="ui-kpi-row">
            <Statistic title="召回候选" value={counts.n_recall} />
            <Statistic title="模型提及" value={counts.n_mentioned} />
            <Statistic title="门控通过" value={passedGate} />
            <Statistic title="挂载成功" value={mountedOk} />
            <Statistic
              title="最终产出"
              value={counts.n_kept}
              styles={{ content: { color: 'var(--accent)' } }}
            />
          </div>
          <FunnelBars counts={counts} onSelect={setOutcomeFilter} />
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            {`门控/过线丢弃 ${counts.n_gate} · 挂载失败 ${counts.n_unmountable} · ` +
              `上限截断 ${counts.n_m_cap} · 编造 ID ${counts.n_fabricated} · ` +
              `调用批次 ${counts.n_batches}（解析重试 ${counts.parse_retries}） · 内容级输出上限 M=${counts.max_tags}`}
          </Typography.Text>
        </div>
      </section>

      <ClosedStageUsageSection
        stageUsage={audit.trace.stage_usage}
        stageTiming={audit.trace.stage_timing}
      />

      <section className="ui-report-section" aria-label="闭环候选踪迹">
        <div className="ui-toolbar">
          <Typography.Title level={5} className="ui-section-heading">
            {`候选踪迹（${filteredCandidates.length} / ${audit.trace.candidates.length}）`}
          </Typography.Title>
          <Select
            aria-label="候选结局筛选"
            size="small"
            style={{ width: 140 }}
            value={outcomeFilter}
            options={CLOSED_OUTCOME_OPTIONS}
            onChange={setOutcomeFilter}
          />
        </div>
        <Table<TraceCandidate>
          rowKey={(r) => `${r.dir_id}-${r.tag_id}-${r.batch}`}
          size="small"
          columns={traceColumns}
          dataSource={filteredCandidates}
          pagination={
            filteredCandidates.length > 20 ? { pageSize: 20, showSizeChanger: false } : false
          }
        />
      </section>

      <section className="ui-report-section" aria-label="置信度计算明细">
        <Typography.Title level={5} className="ui-section-heading">
          {`置信度计算明细（${audit.confidence.length} 条）`}
        </Typography.Title>
        {audit.confidence.length === 0 ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无置信度明细记录" />
        ) : (
          <Table<ClosedTagConfidenceAudit>
            rowKey={(r) => r.tag_id ?? r.tag_name}
            size="small"
            columns={confidenceColumns}
            dataSource={audit.confidence}
            pagination={false}
            expandable={{
              expandedRowRender: (row) => <ClosedConfidenceDetail row={row} />,
            }}
          />
        )}
      </section>
    </div>
  )
}

/** 闭环模式审计：有结构化审计数据时展示漏斗、候选踪迹与置信度三分量；无数据时留空态。 */
function ClosedTaskAudit({
  detail,
  results,
}: {
  detail: GenerationRunDetail
  results: GenerationRunResult[]
}) {
  const closedAudits = detail.closed_audit ? Object.entries(detail.closed_audit) : []
  const extraFiles: Array<{ path: string; label: string }> = [
    ...closedAudits.map(([assetId]) => ({
      path: `audit/${encodeURIComponent(assetId)}.json`,
      label: `${assetId} 闭环审计 JSON`,
    })),
    ...(detail.closed_report_files ?? []).map((path) => ({
      path,
      label: `置信度报告 (${path.split('/').pop()})`,
    })),
    ...(detail.llm_raw_files ?? []).map((path) => ({
      path,
      label: `LLM 原始输出 (${path.split('/').pop()})`,
    })),
  ]

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {closedAudits.length > 0 ? (
        closedAudits.map(([assetId, audit]) => (
          <div key={assetId} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {closedAudits.length > 1 && (
              <Typography.Text strong className="ui-mono">
                {`${audit.asset_name}（${assetId}）`}
              </Typography.Text>
            )}
            <ClosedAssetAuditBlock audit={audit} />
          </div>
        ))
      ) : (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无闭环审计数据" />
      )}

      <ArtifactDownloads
        runId={detail.run_id}
        hasResults={results.length > 0}
        extraFiles={extraFiles}
      />
    </div>
  )
}

function WebSearchAssetAuditBlock({ audit }: { audit: WebSearchMovieAudit }) {
  const providerLabel = SEARCH_PROVIDER_LABELS[audit.provider] ?? audit.provider
  // v1 老 run 无逐目录审计：降级为资产级检索词/命中展示；v2 目录块已含全部明细
  const hasDirs = (audit.directories ?? []).length > 0
  const queries = audit.queries ?? []
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      {audit.skipped_reason && (
        <Alert type="warning" showIcon title={audit.skipped_reason} />
      )}
      {audit.search_error && !audit.skipped_reason && (
        <Alert type="warning" showIcon title={`检索过程部分异常：${audit.search_error}`} />
      )}

      <div className="ui-subpanel">
        <Descriptions
          size="small"
          column={{ xs: 1, sm: 3 }}
          items={[
            { key: 'provider', label: '搜索引擎', children: providerLabel },
            { key: 'hits', label: '命中资料数', children: `${(audit.hits ?? []).length} 条` },
            {
              key: 'counts',
              label: '抽取产出',
              children: `分类命中 ${audit.catalog_count} 条 · 新词 ${audit.new_tag_count} 条`,
            },
            { key: 'dir_count', label: '参与目录数', children: `${audit.target_dir_count} 个` },
            ...(hasDirs
              ? []
              : [
                  {
                    key: 'queries',
                    label: '构造检索词',
                    children:
                      queries.length > 0 ? (
                        <Space wrap size={6}>
                          {queries.map((q) => (
                            <Tag key={q} style={{ marginInlineEnd: 0 }}>
                              {q}
                            </Tag>
                          ))}
                        </Space>
                      ) : (
                        NA
                      ),
                  },
                ]),
          ]}
        />
      </div>

      {!hasDirs && (audit.hits ?? []).length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {(audit.hits ?? []).map((hit, idx) => (
            <WebSearchHitArticle key={`${hit.url ?? hit.title}-${idx}`} hit={hit} idx={idx} />
          ))}
        </div>
      )}

      {(audit.directories ?? []).map((dir, idx) => (
        <WebSearchDirAuditBlock key={dir.dir_id || idx} dir={dir} />
      ))}
      {audit.llm_raw && (
        <details>
          <summary>
            {`LLM 抽取原始响应${audit.parse_retried ? '（经格式重试）' : ''}`}
          </summary>
          <pre className="ui-code-block">{audit.llm_raw}</pre>
        </details>
      )}
    </div>
  )
}

/** 命中资料卡片：编号 + 标题 + 来源链接 + 摘要片段。 */
function WebSearchHitArticle({ hit, idx }: { hit: WebSearchAuditHit; idx: number }) {
  return (
    <article
      className="ui-subpanel"
      style={{ padding: '10px 12px', display: 'flex', flexDirection: 'column', gap: 4 }}
    >
      <Space wrap size={8}>
        <Tag style={{ marginInlineEnd: 0 }}>{`#${idx + 1}`}</Tag>
        <Typography.Text strong>{hit.title || '无标题资料'}</Typography.Text>
        {hit.url && (
          <a
            href={hit.url}
            target="_blank"
            rel="noopener noreferrer"
            style={{ fontSize: 12, wordBreak: 'break-all' }}
          >
            查看来源
          </a>
        )}
      </Space>
      <Typography.Paragraph
        type="secondary"
        style={{ marginBottom: 0, fontSize: 12.5, lineHeight: 1.6 }}
      >
        {hit.text || NA}
      </Typography.Paragraph>
    </article>
  )
}

/** 被过滤标签表列：标签名 + 理由（模型产出理由）+ 原因（过滤原因词）。 */
const DROPPED_TAG_COLUMNS: TableProps<WebSearchDroppedTag>['columns'] = [
  {
    title: '标签名',
    dataIndex: 'tag_name',
    render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
  },
  { title: '理由', dataIndex: 'reason' },
  { title: '原因', dataIndex: 'cause' },
]

/** 单个 dir_online 目录的联网搜索审计块：任务类型、检索、命中与抽取。
 * v6 归纳条目（task_type='summary'）任务类型显示「归纳」，描述项增加
 * 关键字来源、关键字、耗时，dropped 非空时列出被过滤标签；双发
 * （bocha both）条目再显示 AI 检索词与二跳补查摘要。 */
function WebSearchDirAuditBlock({ dir }: { dir: WebSearchDirAudit }) {
  const taskLabel = DIR_TASK_TYPE_LABELS[dir.task_type] ?? dir.task_type
  const isSummary = dir.task_type === 'summary'
  const keywords = dir.keywords ?? []
  const dropped = dir.dropped ?? []
  const aiQueries = dir.ai_queries ?? []
  return (
    <section className="ui-report-section" aria-label={`目录 ${dir.dir_name} 打标审计`}>
      <Typography.Title level={5} className="ui-section-heading">
        {`目录：${dir.dir_path || dir.dir_name}（${taskLabel}${dir.tag_count > 0 ? ` · ${dir.tag_count} 条` : ''}）`}
      </Typography.Title>
      {dir.skipped_reason && (
        <Alert type="warning" showIcon title={dir.skipped_reason} style={{ marginBottom: 8 }} />
      )}
      {dir.dir_error && (
        <Alert
          type="error"
          showIcon
          title={`目录处理失败：${dir.dir_error}`}
          style={{ marginBottom: 8 }}
        />
      )}
      <div className="ui-subpanel">
        <Descriptions
          size="small"
          column={{ xs: 1, sm: 3 }}
          items={[
            {
              key: 'task_type',
              label: '任务类型',
              children:
                dir.task_type === 'classify'
                  ? '分类（候选清单选 tag_id）'
                  : dir.task_type === 'summary'
                    ? '归纳'
                    : '新词（联网生成）',
            },
            ...(isSummary
              ? [
                  {
                    key: 'keyword_source',
                    label: '关键字来源',
                    children: dir.keyword_source
                      ? (KEYWORD_SOURCE_LABELS[dir.keyword_source] ?? dir.keyword_source)
                      : NA,
                  },
                  {
                    key: 'keywords',
                    label: '关键字',
                    children:
                      keywords.length > 0 ? (
                        <Space wrap size={6}>
                          {keywords.map((k) => (
                            <Tag key={k} style={{ marginInlineEnd: 0 }}>
                              {k}
                            </Tag>
                          ))}
                        </Space>
                      ) : (
                        NA
                      ),
                  },
                ]
              : []),
            { key: 'hit_count', label: '命中资料数', children: `${dir.hit_count} 条` },
            {
              key: 'counts',
              label: '抽取产出',
              // v6 归纳条目（summary）的计数语义不同：catalog_count 记固定
              // 值标签数、new_tag_count 记泛化值标签数，tags_raw_count 是
              // 模型原始产出数（保留+被过滤）；v5 分类/新词条目维持旧文案
              children: isSummary
                ? `固定值 ${dir.catalog_count} 条 · 泛化值 ${dir.new_tag_count} 条` +
                  `（模型原始产出 ${dir.tags_raw_count ?? 0} 条，被过滤 ${dropped.length} 条）`
                : `分类 ${dir.catalog_count} 条 · 新词 ${dir.new_tag_count} 条（解析丢弃 ${dir.parse_dropped} 条）`,
            },
            { key: 'description', label: '目录描述', children: dir.description || NA },
            {
              key: 'queries',
              label: '检索词',
              children:
                dir.queries.length > 0 ? (
                  <Space wrap size={6}>
                    {dir.queries.map((q) => (
                      <Tag key={q} style={{ marginInlineEnd: 0 }}>
                        {q}
                      </Tag>
                    ))}
                  </Space>
                ) : (
                  NA
                ),
            },
            ...(aiQueries.length > 0
              ? [
                  {
                    key: 'ai_queries',
                    label: 'AI 检索词',
                    children: (
                      <Space wrap size={6}>
                        {aiQueries.map((q) => (
                          <Tag key={q} style={{ marginInlineEnd: 0 }} className="ui-mono">
                            {q}
                          </Tag>
                        ))}
                      </Space>
                    ),
                  },
                ]
              : []),
            ...(dir.second_hop != null
              ? [
                  {
                    key: 'second_hop',
                    label: '二跳补查',
                    children: `${dir.second_hop.query_count} 条词命中 ${dir.second_hop.hit_count} 条${dir.second_hop.refined ? '，已合并追问' : ''}${dir.second_hop.search_error !== '' ? `；补查异常：${dir.second_hop.search_error}` : ''}`,
                  },
                ]
              : []),
            ...(isSummary
              ? [
                  {
                    key: 'elapsed_ms',
                    label: '耗时',
                    children: formatDuration(dir.elapsed_ms),
                  },
                ]
              : []),
          ]}
        />
      </div>
      {dropped.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 10 }}>
          <Typography.Text strong>被过滤标签</Typography.Text>
          <Table<WebSearchDroppedTag>
            // 同名标签可能因重复/格式问题被过滤多条，行键用序号避免冲突
            rowKey={(_, index) => String(index)}
            size="small"
            columns={DROPPED_TAG_COLUMNS}
            dataSource={dropped}
            pagination={false}
          />
        </div>
      )}
      {dir.hits.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 10 }}>
          {dir.hits.map((hit, idx) => (
            <WebSearchHitArticle key={`${hit.url ?? hit.title}-${idx}`} hit={hit} idx={idx} />
          ))}
        </div>
      )}
      {dir.llm_raw && (
        <details style={{ marginTop: 8 }}>
          <summary>
            {`LLM 原始响应${dir.parse_retried ? '（经格式重试）' : ''}`}
          </summary>
          <pre className="ui-code-block">{dir.llm_raw}</pre>
        </details>
      )}
    </section>
  )
}

/** 联网搜索模式审计：检索配置、检索词、命中资料、抽取统计与 LLM 原始输出。 */
function WebSearchTaskAudit({
  detail,
  results,
}: {
  detail: GenerationRunDetail
  results: GenerationRunResult[]
}) {
  const wsAudits = detail.websearch_audit ? Object.entries(detail.websearch_audit) : []
  const policyProvider =
    typeof detail.policy === 'object' && detail.policy !== null
      ? (detail.policy as { search_provider?: string }).search_provider
      : undefined

  // 老 run 兜底：从 results 中去重汇总 web 证据
  const fallbackEvidences = Array.from(
    new Map(
      results
        .flatMap((r) => r.evidence)
        .filter((ev) => ev.url || ev.description)
        .map((ev) => [ev.url ?? ev.description, ev]),
    ).values(),
  )

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {wsAudits.length > 0 ? (
        wsAudits.map(([assetId, audit]) => (
          <div key={assetId} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {wsAudits.length > 1 && (
              <Typography.Text strong className="ui-mono">
                {`${audit.title || assetId}（${assetId}）`}
              </Typography.Text>
            )}
            <WebSearchAssetAuditBlock audit={audit} />
          </div>
        ))
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div className="ui-subpanel">
            <Descriptions
              size="small"
              column={1}
              items={[
                {
                  key: 'provider',
                  label: '搜索引擎',
                  children: policyProvider
                    ? (SEARCH_PROVIDER_LABELS[policyProvider] ?? policyProvider)
                    : NA,
                },
              ]}
            />
          </div>
          {fallbackEvidences.length > 0 ? (
            <section className="ui-report-section" aria-label="检索证据汇总">
              <Typography.Title level={5} className="ui-section-heading">
                {`检索资料摘要（${fallbackEvidences.length} 条）`}
              </Typography.Title>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {fallbackEvidences.map((ev, idx) => (
                  <div key={idx} className="ui-evidence-web">
                    {ev.url ? (
                      <a href={ev.url} target="_blank" rel="noopener noreferrer">
                        {ev.description}
                      </a>
                    ) : (
                      ev.description
                    )}
                  </div>
                ))}
              </div>
            </section>
          ) : (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无联网搜索审计数据" />
          )}
        </div>
      )}

      <ArtifactDownloads
        runId={detail.run_id}
        hasResults={results.length > 0}
        extraFiles={wsAudits.map(([assetId]) => ({
          path: `audit/${encodeURIComponent(assetId)}.json`,
          label: `${assetId} 检索审计 JSON`,
        }))}
      />
    </div>
  )
}

export default function TaskAuditPanel({
  detail,
  results,
}: {
  detail: GenerationRunDetail
  results: GenerationRunResult[]
}) {
  if (detail.mode === 'open') {
    return <OpenTaskAudit detail={detail} results={results} />
  }
  if (detail.mode === 'closed') {
    return <ClosedTaskAudit detail={detail} results={results} />
  }
  if (detail.mode === 'websearch') {
    return <WebSearchTaskAudit detail={detail} results={results} />
  }
  return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前任务类型暂无专属审计视图" />
}
