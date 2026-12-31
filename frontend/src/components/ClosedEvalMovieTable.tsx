// 闭环评测单片明细表（badcase 视图）：
// - 逐片摘要主表（点击行或「诊断」打开右侧滑出式 Badcase 诊断抽屉，彻底消除表内套 5 张子表的深层嵌套）；
// - 诊断抽屉分两标签页：「计分与漏检（计分清单 / 空间外 / θ2 漏检）」与「管线追踪（漏斗下钻 / 候选踪迹 / 原始输出下载）」；
// - 整库直选 run（direct 参数）：没有召回、门控、挂载环节，整体漏斗块与抽屉里的管线漏斗
//   条形图不渲染自相矛盾的计数，整块换成一句说明（DirectRunFunnelNote），踪迹表照常。
import { useEffect, useMemo, useRef, useState } from 'react'
import type { JSX } from 'react'
import { Alert, Button, Drawer, Select, Space, Spin, Statistic, Table, Tabs, Tag, Typography, message } from 'antd'
import type { TableProps } from 'antd'
import BarChart from './BarChart'
import { DownloadIcon } from './ui/Icons'
import { DIRECT_RUN_FUNNEL_NOTE } from '../shared/labels'
import {
  getRunMovieDetail,
  getRunMovies,
  movieRawUrl,
  type FunnelCounts,
  type MetricParams,
  type MovieDetail,
  type MovieSummaryPayload,
  type MovieSummaryRow,
  type MissTag,
  type MovieTrace,
  type OutOfSpaceTag,
  type ProducedTag,
  type TraceCandidate,
} from '../api/eval'

const NA = '暂无'

/** 三粒度分块键序（Phase 3 前端拍板：三个粒度的标签分独立三块列表展示；
 * 渲染裁剪见计分 Tab 内注释——空池 scene/character 不出块）。 */
const SCOPE_ORDER = ['content', 'scene', 'character'] as const

const SCOPE_TITLES: Record<string, string> = {
  content: '内容级标签',
  scene: '场景级标签',
  character: '角色级标签',
}

/** 同标签多实例的行键：复合键保证场景/角色级同一标签多实例各自成行。 */
function producedRowKey(t: ProducedTag): string {
  return `${t.tag_id}:${t.target_type}:${t.target_id ?? ''}`
}

const OUTCOME_LABELS: Record<string, string> = {
  kept: '保留',
  unmentioned: '未提及',
  gate: '门控丢弃',
  unmountable: '挂载失败',
  m_cap: '上限截断',
  unrecalled: '未召回',
  kept_below_k: '排序 K 外',
}

const OUTCOME_VALUES = ['kept', 'unmentioned', 'gate', 'unmountable', 'm_cap'] as const

/** 场景池口径标签（闭环优化 2027-01）：gt=GT 场景过滤（scene 级 run）、
 * highlight=高光过滤（生产链/content 级 run）、all=无 highlights 回退
 * 全场景（老数据兼容）；老 run/失败片 → null「暂无」。 */
const SCENE_SCOPE_LABELS: Record<string, string> = {
  gt: 'GT 场景',
  highlight: '高光场景',
  all: '全场景（无高光）',
}

const OUTCOME_FILTER_OPTIONS = [
  { value: 'all', label: '全部' },
  ...OUTCOME_VALUES.map((v) => ({ value: v, label: OUTCOME_LABELS[v] })),
]

const STAGE_USAGE_LABELS: Record<string, string> = {
  recall: '召回',
  relevance: '相关性打分',
  evidence: '证据打分',
  confidence: '置信度',
}

function fmtTokens(v: number): string {
  return v.toLocaleString('en-US')
}

function outcomeLabel(outcome: string): string {
  return OUTCOME_LABELS[outcome] ?? outcome
}

const mark = (hit: boolean): string => (hit ? '●' : '—')

function fmtMetric(v: number): string {
  return String(Number(v.toFixed(4)))
}

function na(v: number | null | undefined): string {
  return v == null ? NA : fmtMetric(v)
}

function nullsLast(
  field: 'spearman' | 'p_at_k' | 'r_at_k' | 'p_n_at_k' | 'r_n_at_k' | 'ndcg_at_k',
): (a: MovieSummaryRow, b: MovieSummaryRow) => number {
  return (a, b) => {
    if (a[field] === null && b[field] === null) return 0
    if (a[field] === null) return 1
    if (b[field] === null) return -1
    return (a[field] as number) - (b[field] as number)
  }
}

function byNumber(
  field: 'n_produced' | 'n_relevant' | 'elapsed_ms',
): (a: MovieSummaryRow, b: MovieSummaryRow) => number {
  return (a, b) => a[field] - b[field]
}

function aggregateFunnel(
  rows: MovieSummaryRow[],
): { counts: FunnelCounts; n_movies: number } | null {
  const counts: FunnelCounts = {
    n_recall: 0,
    n_mentioned: 0,
    n_kept: 0,
    n_gate: 0,
    n_unmountable: 0,
    n_m_cap: 0,
    n_fabricated: 0,
    n_batches: 0,
    parse_retries: 0,
    max_tags: 0,
  }
  let nMovies = 0
  for (const row of rows) {
    const f = row.funnel
    if (f === null) continue
    nMovies += 1
    counts.n_recall += f.n_recall
    counts.n_mentioned += f.n_mentioned
    counts.n_kept += f.n_kept
    counts.n_gate += f.n_gate
    counts.n_unmountable += f.n_unmountable
    counts.n_m_cap += f.n_m_cap
    counts.n_fabricated += f.n_fabricated
    counts.n_batches += f.n_batches
    counts.parse_retries += f.parse_retries
    counts.max_tags += f.max_tags
  }
  return nMovies === 0 ? null : { counts, n_movies: nMovies }
}

function survivalStats(
  rows: MovieSummaryRow[],
): { min: number; median: number; max: number } | null {
  const rates: number[] = []
  for (const row of rows) {
    if (row.funnel === null || row.funnel.n_recall === 0) continue
    rates.push(row.funnel.n_kept / row.funnel.n_recall)
  }
  if (rates.length === 0) return null
  const sorted = [...rates].sort((a, b) => a - b)
  const mid = Math.floor(sorted.length / 2)
  const median =
    sorted.length % 2 === 1 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2
  return { min: sorted[0], median, max: sorted[sorted.length - 1] }
}

const BAR_OUTCOME: Record<string, string | undefined> = {
  召回: 'all',
  提及: undefined,
  门控过: undefined,
  挂载成: undefined,
  产出: 'kept',
  门控丢弃: 'gate',
  挂载失败: 'unmountable',
  上限截断: 'm_cap',
}

export function FunnelBars({
  counts,
  onSelect,
}: {
  counts: FunnelCounts
  onSelect?: (outcome: string) => void
}): JSX.Element {
  const passedGate = counts.n_mentioned - counts.n_gate
  const mountedOk = passedGate - counts.n_unmountable
  const items = [
    { label: '召回', value: counts.n_recall, max: counts.n_recall },
    { label: '提及', value: counts.n_mentioned, max: counts.n_recall },
    { label: '门控过', value: passedGate, max: counts.n_recall },
    { label: '挂载成', value: mountedOk, max: counts.n_recall },
    { label: '产出', value: counts.n_kept, max: counts.n_recall },
  ]
  return (
    <BarChart
      items={items}
      onRowClick={
        onSelect === undefined
          ? undefined
          : (label) => {
              const outcome = BAR_OUTCOME[label]
              if (outcome !== undefined) onSelect(outcome)
            }
      }
    />
  )
}

export function RunFunnelSummary({ rows }: { rows: MovieSummaryRow[] }): JSX.Element {
  const agg = aggregateFunnel(rows)
  if (agg === null) {
    return (
      <div data-testid="run-funnel-absent">
        <Typography.Text type="secondary">本 run 早于管线追踪功能，无解剖数据</Typography.Text>
      </div>
    )
  }
  const passedGate = agg.counts.n_mentioned - agg.counts.n_gate
  const mountedOk = passedGate - agg.counts.n_unmountable
  const survival = survivalStats(rows)
  return (
    <div data-testid="run-funnel" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <Typography.Title level={5} className="ui-section-heading">
        整体漏斗
      </Typography.Title>
      <div className="ui-subpanel" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div className="ui-kpi-row">
          <div data-testid="run-funnel-recall">
            <Statistic title="召回" value={agg.counts.n_recall} />
          </div>
          <div data-testid="run-funnel-mentioned">
            <Statistic title="提及" value={agg.counts.n_mentioned} />
          </div>
          <div data-testid="run-funnel-passed">
            <Statistic title="门控过" value={passedGate} />
          </div>
          <div data-testid="run-funnel-mounted">
            <Statistic title="挂载成" value={mountedOk} />
          </div>
          <div data-testid="run-funnel-kept">
            <Statistic
              title="产出"
              value={agg.counts.n_kept}
              styles={{ content: { color: 'var(--accent)' } }}
            />
          </div>
        </div>
        <FunnelBars counts={agg.counts} />
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            gap: 4,
            paddingTop: 10,
            borderTop: '1px solid var(--border-light)',
            fontSize: 12.5,
          }}
        >
          <Typography.Text type="secondary" data-testid="run-funnel-secondary">
            {`门控丢弃 ${agg.counts.n_gate} · 挂载失败 ${agg.counts.n_unmountable} · ` +
              `上限截断 ${agg.counts.n_m_cap} · 编造 ${agg.counts.n_fabricated} · ` +
              `批次 ${agg.counts.n_batches}（解析重试 ${agg.counts.parse_retries}）`}
          </Typography.Text>
          <Typography.Text type="secondary" data-testid="run-funnel-survival">
            {survival === null
              ? `每片存活率 ${NA}`
              : `每片存活率 min ${na(survival.min)} · 中位 ${na(survival.median)} · max ${na(survival.max)}`}
          </Typography.Text>
          <Typography.Text type="secondary" data-testid="run-funnel-coverage">
            {`合计覆盖 ${agg.n_movies} 部 / 共 ${rows.length} 部`}
          </Typography.Text>
        </div>
      </div>
    </div>
  )
}

/** 整库直选 run 的漏斗说明（closed-direct-select 2026-12-20）：直选每片一次调用，没有
 * 召回、门控、挂载环节——漏斗类展示不渲染自相矛盾的计数，整块换成这一句说明。
 * 三处共用，调用方以 testId 标识出处：报告页的整体漏斗区块（ClosedEvalReport，
 * report-funnel-direct）、本表的整体漏斗块（run-funnel-direct）、诊断抽屉
 * 「管线追踪」页签的管线漏斗条形图（detail-funnel-direct）。给出 counts 时在说明
 * 下补一行批次信息——批次与解析重试是直选仍有的过程量。 */
export function DirectRunFunnelNote({
  testId,
  counts,
}: {
  testId: string
  counts?: FunnelCounts
}): JSX.Element {
  return (
    <div data-testid={testId} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
      <Typography.Text type="secondary">{DIRECT_RUN_FUNNEL_NOTE}</Typography.Text>
      {counts !== undefined && (
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          {`批次 ${counts.n_batches}（解析重试 ${counts.parse_retries}）`}
        </Typography.Text>
      )}
    </div>
  )
}

function FunnelBar({
  counts,
  onSelect,
}: {
  counts: FunnelCounts
  onSelect?: (outcome: string) => void
}): JSX.Element {
  return (
    <div data-testid="detail-funnel" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <Typography.Title level={5} className="ui-section-heading">
        管线漏斗
      </Typography.Title>
      <FunnelBars counts={counts} onSelect={onSelect} />
      <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
        {`门控丢弃 ${counts.n_gate} · 挂载失败 ${counts.n_unmountable} · ` +
          `上限截断 ${counts.n_m_cap} · 编造 ${counts.n_fabricated} · ` +
          `批次 ${counts.n_batches}（解析重试 ${counts.parse_retries}） · ` +
          `内容级输出上限 ${counts.max_tags}`}
      </Typography.Text>
    </div>
  )
}

function TraceSection({
  trace,
  outcome,
  onOutcomeChange,
}: {
  trace: MovieTrace
  outcome: string
  onOutcomeChange: (value: string) => void
}): JSX.Element {
  const rows =
    outcome === 'all'
      ? trace.candidates
      : trace.candidates.filter((c) => c.outcome === outcome)
  const columns: TableProps<TraceCandidate>['columns'] = [
    { title: '标签', key: 'tag', render: (_, c) => c.tag_name ?? c.tag_id },
    { title: '召回分', dataIndex: 'recall', render: na },
    {
      title: '目录',
      key: 'dir',
      render: (_, c) =>
        c.dir_path ? <span>{c.dir_path}</span> : <span className="ui-mono">{c.dir_id}</span>,
    },
    { title: '批次', dataIndex: 'batch', render: na },
    { title: 'A', dataIndex: 'applicability', render: na },
    { title: 'Sf', dataIndex: 'sf', render: na },
    { title: '结局', key: 'outcome', render: (_, c) => outcomeLabel(c.outcome) },
  ]
  return (
    <div data-testid="detail-trace" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div className="ui-toolbar">
        <Typography.Title level={5} className="ui-section-heading">
          候选踪迹
        </Typography.Title>
        <Select
          data-testid="trace-outcome-select"
          size="small"
          style={{ width: 140 }}
          value={outcome}
          options={OUTCOME_FILTER_OPTIONS}
          virtual={false}
          onChange={(v) => onOutcomeChange(v)}
        />
      </div>
      <Table<TraceCandidate>
        rowKey="tag_id"
        columns={columns}
        dataSource={rows}
        pagination={false}
        size="small"
        scroll={{ y: 320 }}
      />
    </div>
  )
}

/** 四阶段 token 用量（v19）：trace.stage_usage 为空对象 → 整节不渲染
 * （旧 run「暂无」；None≠0 语义由整节缺位表达）。行序取后端 dict 序
 * （recall → relevance → evidence → confidence）。stage_timing（v20
 * 埋点）缺省 → 每行不渲染耗时段、合计不含 LLM 调用总耗时。 */
function StageUsageSection({ trace }: { trace: MovieTrace }): JSX.Element | null {
  const stages = Object.entries(trace.stage_usage ?? {})
  if (stages.length === 0) return null
  const totalCalls = stages.reduce((sum, [, u]) => sum + u.calls, 0)
  const totalTokens = stages.reduce(
    (sum, [, u]) => sum + u.prompt_tokens + u.completion_tokens,
    0,
  )
  const totalMs = Object.values(trace.stage_timing ?? {}).reduce(
    (sum, t) => sum + t.total_ms,
    0,
  )
  return (
    <div data-testid="detail-stage-usage" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <Typography.Title level={5} className="ui-section-heading">
        各阶段 Token 消耗
      </Typography.Title>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        {stages.map(([stage, u]) => {
          const timing = trace.stage_timing?.[stage]
          const avgMs = timing && timing.calls > 0
            ? Math.round(timing.total_ms / timing.calls)
            : null
          return (
            <div
              key={stage}
              className="ui-subpanel"
              style={{ display: 'flex', gap: 16, alignItems: 'center', fontSize: 12.5 }}
            >
              <Typography.Text strong style={{ minWidth: 110 }}>
                {STAGE_USAGE_LABELS[stage] ?? stage}
              </Typography.Text>
              <span className="ui-num" style={{ color: 'var(--ink-secondary)' }}>
                {`调用 ${fmtTokens(u.calls)} 次`}
              </span>
              <span className="ui-num" style={{ color: 'var(--ink-secondary)' }}>
                {`输入 ${fmtTokens(u.prompt_tokens)}`}
              </span>
              <span className="ui-num" style={{ color: 'var(--ink-secondary)' }}>
                {`输出 ${fmtTokens(u.completion_tokens)}`}
              </span>
              {timing && (
                <span className="ui-num" style={{ color: 'var(--ink-secondary)' }}>
                  {`平均 ${fmtTokens(avgMs ?? 0)} ms · 最小 ${fmtTokens(timing.min_ms)} · 最大 ${fmtTokens(timing.max_ms)}`}
                </span>
              )}
              <Typography.Text strong className="ui-num" style={{ marginLeft: 'auto' }}>
                {`${fmtTokens(u.prompt_tokens + u.completion_tokens)} tokens`}
              </Typography.Text>
            </div>
          )
        })}
      </div>
      <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
        {`合计：调用 ${fmtTokens(totalCalls)} 次 · ${fmtTokens(totalTokens)} tokens`
          + (totalMs > 0
            ? ` · LLM 调用总耗时 ${fmtTokens(totalMs)} ms`
            : '')}
      </Typography.Text>
    </div>
  )
}

function DetailGroups({
  detail,
  runId,
  direct,
}: {
  detail: MovieDetail
  runId: string
  /** 整库直选 run：「管线追踪」页签的管线漏斗条形图换成说明文字 */
  direct: boolean
}): JSX.Element {
  const [traceOutcome, setTraceOutcome] = useState<string>('all')

  /** 计分清单按粒度分三池（Phase 3：三粒度独立三块列表；代表制后同
   * 标签在计分清单只出现一次——其粒度即代表实例的粒度。拍板 3-1 修订：
   * 空池块不渲染，仅 content 恒渲染兜底）。 */
  const producedByScope = useMemo(() => {
    const pools: Record<string, ProducedTag[]> = { content: [], scene: [], character: [] }
    for (const t of detail.produced) {
      const scope = t.target_type in pools ? t.target_type : 'content'
      pools[scope].push(t)
    }
    return pools
  }, [detail.produced])

  function tagColumn(): NonNullable<TableProps<ProducedTag>['columns']>[number] {
    return { title: '标签', key: 'tag', render: (_, t) => t.tag_name ?? t.tag_id }
  }

  /** 三块列表共用的明细列（去掉粒度列；场景级加场景 id 列、角色级加
   * 角色 id 列由各块自行追加；v17 证据列整体删除——用户拍板）。 */
  function scopeColumns(scope: string): TableProps<ProducedTag>['columns'] {
    const columns: TableProps<ProducedTag>['columns'] = [tagColumn()]
    if (scope === 'scene') {
      columns.push({
        title: '场景 id',
        key: 'target_id',
        render: (_, t) => <span className="ui-mono">{t.target_id ?? NA}</span>,
      })
    } else if (scope === 'character') {
      columns.push({
        title: '角色 id',
        key: 'target_id',
        render: (_, t) => <span className="ui-mono">{t.target_id ?? NA}</span>,
      })
    }
    columns.push(
      { title: 'sf', dataIndex: 'sf', render: na },
      { title: 'conf', dataIndex: 'confidence', render: na },
      { title: 'GT 分', dataIndex: 'gt_score', render: na },
      { title: '命中(θ1)', key: 'hit_theta1', render: (_, t) => mark(t.hit_theta1) },
      { title: '命中(N)', key: 'hit_n', render: (_, t) => mark(t.hit_n) },
    )
    return columns
  }

  function producedScopeBlock(scope: string): JSX.Element {
    const rows = producedByScope[scope]
    return (
      <div
        data-testid={`detail-produced-${scope}`}
        style={{ display: 'flex', flexDirection: 'column', gap: 8 }}
      >
        <Typography.Title level={5} className="ui-section-heading">
          {`${SCOPE_TITLES[scope]}（${rows.length}）`}
        </Typography.Title>
        <Table<ProducedTag>
          rowKey={producedRowKey}
          columns={scopeColumns(scope)}
          dataSource={rows}
          pagination={false}
          size="small"
          scroll={{ y: 260 }}
          locale={{ emptyText: '暂无' }}
          expandable={{
            expandedRowRender: (t) => traceLineOf(t.tag_id),
            rowExpandable: (t) => t.hit_theta1 !== undefined,
          }}
        />
      </div>
    )
  }

  const outOfSpaceColumns: TableProps<OutOfSpaceTag>['columns'] = [
    { title: '标签', key: 'tag', render: (_, t) => t.tag_name ?? t.tag_id },
    { title: 'sf', dataIndex: 'sf', render: na },
  ]
  const missColumns: TableProps<MissTag>['columns'] = [
    { title: '标签', key: 'tag', render: (_, t) => t.tag_name ?? t.tag_id },
    { title: 'GT 分', dataIndex: 'gt_score', render: na },
    { title: 'θ2 漏检', key: 'miss_theta2', render: (_, t) => mark(t.miss_theta2) },
    {
      title: '丢失环节',
      dataIndex: 'lost_at',
      render: (lost: string | null) => (lost === null ? NA : outcomeLabel(lost)),
    },
  ]

  function traceLineOf(tagId: string): JSX.Element {
    const candidate = detail.trace?.candidates.find((c) => c.tag_id === tagId)
    if (candidate === undefined) {
      return <Typography.Text type="secondary">无管线踪迹（不在 trace 候选）</Typography.Text>
    }
    return (
      <Typography.Text className="ui-num" style={{ fontSize: 12.5 }}>
        {`A ${na(candidate.applicability)} · 召回分 ${na(candidate.recall)} · ` +
          `批次 ${na(candidate.batch)} · 结局 ${outcomeLabel(candidate.outcome)}`}
      </Typography.Text>
    )
  }

  async function downloadRaw(): Promise<void> {
    try {
      const resp = await fetch(movieRawUrl(runId, detail.tt))
      if (!resp.ok) {
        let reason = `HTTP ${resp.status}`
        try {
          const body = (await resp.json()) as { detail?: unknown }
          if (typeof body?.detail === 'string') reason = body.detail
        } catch {
          // 非 JSON 体
        }
        message.error(`原始输出下载失败：${reason}`)
        return
      }
      const blob = await resp.blob()
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `${detail.tt}.json`
      anchor.click()
      URL.revokeObjectURL(url)
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e))
    }
  }

  const missesTheta2 = detail.misses.filter((m) => m.miss_theta2)

  return (
    <Tabs
      items={[
        {
          key: 'scoring',
          label: `计分与漏检（${detail.produced.length} / ${missesTheta2.length}）`,
          children: (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              {/* 拍板 3-1（F5）修订 Phase 3「三块独立恒渲染」：scene/character
                  空池不渲染占位块（0 条还挂「场景级标签（0）+ 暂无」徒增噪音）；
                  content 恒渲染兜底——即便 0 条也保留「内容级标签（0）」空态，
                  避免计分 Tab 失去标题锚点。 */}
              {SCOPE_ORDER.map((scope) =>
                scope === 'content' || producedByScope[scope].length > 0 ? (
                  producedScopeBlock(scope)
                ) : null,
              )}
              <div data-testid="detail-misses" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                <Typography.Title level={5} className="ui-section-heading">
                  漏检（θ2 门）
                </Typography.Title>
                <Table<MissTag>
                  rowKey="tag_id"
                  columns={missColumns}
                  dataSource={missesTheta2}
                  pagination={false}
                  size="small"
                />
              </div>
              <div data-testid="detail-out-of-space" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                <Typography.Title level={5} className="ui-section-heading">
                  空间外
                </Typography.Title>
                <Table<OutOfSpaceTag>
                  rowKey="tag_id"
                  columns={outOfSpaceColumns}
                  dataSource={detail.out_of_space}
                  pagination={false}
                  size="small"
                />
              </div>
            </div>
          ),
        },
        {
          key: 'trace',
          label: '管线追踪',
          children:
            detail.trace === null ? (
              <div data-testid="detail-trace-absent">
                <Typography.Text type="secondary">
                  本 run 早于管线追踪功能，无解剖数据
                </Typography.Text>
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                {/* 整库直选 run：条形图换成说明文字（下方只留批次信息），踪迹表与
                    原始输出下载照常 */}
                {direct ? (
                  <DirectRunFunnelNote testId="detail-funnel-direct" counts={detail.trace.counts} />
                ) : (
                  <FunnelBar counts={detail.trace.counts} onSelect={setTraceOutcome} />
                )}
                <TraceSection
                  trace={detail.trace}
                  outcome={traceOutcome}
                  onOutcomeChange={setTraceOutcome}
                />
                <StageUsageSection trace={detail.trace} />
                <div>
                  <Button
                    size="small"
                    icon={<DownloadIcon />}
                    data-testid="llm-raw-download"
                    onClick={() => {
                      void downloadRaw()
                    }}
                  >
                    下载 LLM 原始输出
                  </Button>
                </div>
              </div>
            ),
        },
      ]}
    />
  )
}

function detailKey(runId: string, tt: string): string {
  return `${runId}:${tt}`
}

export default function ClosedEvalMovieTable({
  runId,
  refreshTick,
  params,
  showOverallFunnel = true,
  direct = false,
}: {
  runId: string
  refreshTick?: number
  params?: MetricParams
  showOverallFunnel?: boolean
  /** 整库直选 run（closed-direct-select 2026-12-20）：直选没有召回、门控、挂载环节，
   * 整体漏斗块与诊断抽屉的管线漏斗条形图整块换成一句说明，不渲染漏斗计数；
   * 主表与踪迹表照常。缺省 false——多腿打分 run 与留痕缺 strategy 的旧 run 渲染
   * 不变。策略由调用方传入（已结束的 run 取报告的 strategy，进行中的 run 取历史
   * 行，刚起跑取表单提交值）：逐片摘要与单片明细两个接口不带策略字段。 */
  direct?: boolean
}): JSX.Element {
  const [payload, setPayload] = useState<MovieSummaryPayload | null>(null)
  const [summaryError, setSummaryError] = useState<string | null>(null)
  const [selectedRow, setSelectedRow] = useState<MovieSummaryRow | null>(null)
  const [details, setDetails] = useState<Map<string, 'pending' | MovieDetail | Error>>(new Map())
  const [refetchError, setRefetchError] = useState<string | null>(null)
  const genRef = useRef(0)
  const lastTickRef = useRef<{
    tick: number | undefined
    runId: string
    paramsKey: string
  } | null>(null)

  const paramsKey = useMemo(() => JSON.stringify(params ?? null), [params])
  const effective = useMemo<MetricParams | undefined>(
    () => (paramsKey === 'null' ? undefined : (JSON.parse(paramsKey) as MetricParams)),
    [paramsKey],
  )

  const fetchMovies = (rid: string, p?: MetricParams): Promise<MovieSummaryPayload> =>
    p === undefined ? getRunMovies(rid) : getRunMovies(rid, p)
  const fetchDetail = (rid: string, tt: string, p?: MetricParams): Promise<MovieDetail> =>
    p === undefined ? getRunMovieDetail(rid, tt) : getRunMovieDetail(rid, tt, p)

  const effectiveTheta1 = effective?.theta1 ?? payload?.theta1
  const effectiveTheta2 = effective?.theta2 ?? payload?.theta2

  const prevRunIdRef = useRef<string | null>(null)
  useEffect(() => {
    const runChanged = prevRunIdRef.current !== runId
    prevRunIdRef.current = runId
    genRef.current += 1
    const gen = genRef.current
    let cancelled = false
    if (runChanged) {
      setPayload(null)
      setSummaryError(null)
    }
    setSelectedRow(null)
    setDetails(new Map())
    setRefetchError(null)
    fetchMovies(runId, effective)
      .then((p) => {
        if (!cancelled && gen === genRef.current) setPayload(p)
      })
      .catch((e: unknown) => {
        if (!cancelled && gen === genRef.current) {
          if (runChanged) {
            setSummaryError(e instanceof Error ? e.message : String(e))
          } else {
            setRefetchError(e instanceof Error ? e.message : String(e))
          }
        }
      })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, paramsKey])

  useEffect(() => {
    const prev = lastTickRef.current
    lastTickRef.current = { tick: refreshTick, runId, paramsKey }
    if (refreshTick === undefined) return
    if (
      prev === null ||
      prev.runId !== runId ||
      prev.paramsKey !== paramsKey ||
      prev.tick === refreshTick
    ) {
      return
    }
    genRef.current += 1
    const gen = genRef.current
    let cancelled = false
    fetchMovies(runId, effective)
      .then((p) => {
        if (!cancelled && gen === genRef.current) setPayload(p)
        setRefetchError(null)
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshTick, runId, paramsKey])

  function openMovieInspector(record: MovieSummaryRow): void {
    setSelectedRow(record)
    if (!record.ok) return
    const key = detailKey(runId, record.tt)
    if (details.has(key)) return
    setDetails((prev) => new Map(prev).set(key, 'pending'))
    const gen = genRef.current
    fetchDetail(runId, record.tt, effective)
      .then((d) => {
        if (gen !== genRef.current) return
        setDetails((prev) => new Map(prev).set(key, d))
      })
      .catch((e: unknown) => {
        if (gen !== genRef.current) return
        setDetails((prev) =>
          new Map(prev).set(key, e instanceof Error ? e : new Error(String(e))),
        )
      })
  }

  function renderInspectorBody(record: MovieSummaryRow): JSX.Element {
    if (!record.ok) {
      return <Alert type="error" showIcon title="该片执行失败" description={record.error} />
    }
    const cached = details.get(detailKey(runId, record.tt))
    if (cached === undefined || cached === 'pending') return <Spin size="small" />
    if (cached instanceof Error) {
      return <Alert type="error" showIcon title={cached.message} />
    }
    return <DetailGroups detail={cached} runId={runId} direct={direct} />
  }

  const columns = useMemo<TableProps<MovieSummaryRow>['columns']>(() => {
    if (payload === null) return []
    return [
      { title: 'tt', dataIndex: 'tt', render: (v: string) => <span className="ui-mono">{v}</span> },
      {
        title: '标题',
        dataIndex: 'title',
        render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
      },
      {
        title: '状态',
        dataIndex: 'ok',
        width: 78,
        render: (ok: boolean) => (ok ? <Tag color="green">成功</Tag> : <Tag color="red">失败</Tag>),
      },
      {
        title: '场景口径',
        dataIndex: 'scene_scope',
        width: 96,
        onHeaderCell: () => ({ className: 'ui-nowrap' }),
        render: (v: string | null) => {
          const label = v === null ? NA : SCENE_SCOPE_LABELS[v] ?? v
          const color = v === 'gt' ? 'geekblue' : v === 'highlight' ? 'gold' : 'default'
          return <Tag color={color}>{label}</Tag>
        },
      },
      {
        title: `P@${payload.k}(θ${effectiveTheta1})`,
        dataIndex: 'p_at_k',
        render: na,
        sorter: nullsLast('p_at_k'),
      },
      {
        title: `R@${payload.k}(θ${effectiveTheta2})`,
        dataIndex: 'r_at_k',
        render: na,
        sorter: nullsLast('r_at_k'),
      },
      {
        title: `P@${payload.k}(N${payload.n})`,
        dataIndex: 'p_n_at_k',
        render: na,
        sorter: nullsLast('p_n_at_k'),
      },
      {
        title: '耗时(秒)',
        key: 'elapsed_seconds',
        onHeaderCell: () => ({ className: 'ui-nowrap' }),
        onCell: () => ({ className: 'ui-nowrap' }),
        render: (_, r) => String(Math.round(r.elapsed_ms / 1000)),
        sorter: byNumber('elapsed_ms'),
      },
      { title: '产出数', dataIndex: 'n_produced', sorter: byNumber('n_produced') },
      {
        title: '操作',
        key: 'inspect',
        width: 82,
        render: (_, r) => (
          <Button
            type="link"
            size="small"
            style={{ paddingInline: 0 }}
            onClick={(e) => {
              e.stopPropagation()
              openMovieInspector(r)
            }}
          >
            诊断 →
          </Button>
        ),
      },
    ]
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [payload, effectiveTheta1, effectiveTheta2, runId, details])

  if (summaryError !== null) {
    return <Alert type="error" showIcon title={summaryError} />
  }
  if (payload === null) {
    return <Spin />
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* 整体漏斗块：整库直选 run 换成说明文字（存活率与覆盖率说明一并不出） */}
      {showOverallFunnel &&
        (direct ? (
          <DirectRunFunnelNote testId="run-funnel-direct" />
        ) : (
          <RunFunnelSummary rows={payload.rows} />
        ))}
      <Table<MovieSummaryRow>
        rowKey="tt"
        columns={columns}
        dataSource={payload.rows}
        pagination={false}
        size="small"
        rowClassName={(r) => (r.tt === selectedRow?.tt ? 'ui-row-active' : '')}
        onRow={(record) => ({
          onClick: () => openMovieInspector(record),
          style: { cursor: 'pointer' },
        })}
      />
      {refetchError !== null && (
        <Alert
          type="warning"
          showIcon
          data-testid="params-refetch-error"
          title={`门参重拉失败，当前显示旧口径数据：${refetchError}`}
        />
      )}
      <Drawer
        open={selectedRow !== null}
        onClose={() => setSelectedRow(null)}
        size="min(780px, 95vw)"
        destroyOnHidden
        title={
          selectedRow ? (
            <Space size={8}>
              <span>{selectedRow.title}</span>
              <span className="ui-mono" style={{ fontSize: 12.5, color: 'var(--ink-muted)' }}>
                {selectedRow.tt}
              </span>
              <Tag color={selectedRow.ok ? 'green' : 'red'}>
                {selectedRow.ok ? '成功' : '失败'}
              </Tag>
            </Space>
          ) : (
            '单片诊断'
          )
        }
      >
        {selectedRow !== null && renderInspectorBody(selectedRow)}
      </Drawer>
    </div>
  )
}
