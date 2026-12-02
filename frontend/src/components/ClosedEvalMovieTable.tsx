// 闭环评测单片明细表（badcase 视图）：run 的逐片摘要主表 + 行展开懒加载单片
// 明细。摘要由服务端排好序（失败置顶 → P@K 升序 → null 垫底 → 同分按 tt），
// 前端按数组序渲染不重排，数值列仅提供 sorter 供用户点选（不预激活）；表头
// 五指标由服务端回传的档位键拼字面量、带门（P@{k}(θ{theta1}) / R@{k}(θ{theta2})
// / P@{k}(N{n}) / R@{k}(N{n}) / nDCG@{k}——报告重设计 2026-12-01 门参化）。
// null 一律「暂无」（None≠0 纪律：失败片/无交集/θ-空相关集/全零分级增益）。
// 明细按 `runId:tt` 键懒加载并缓存（Map<key, 'pending' | MovieDetail | Error>）：
// pending 挡住同键重复请求（在途窗口内收起再展开不重发）；键带 runId 命名
// 空间——换 run 后旧 run 的在途/缓存条目不可达，防跨 run 串写；失败片不发
// 请求、展开只渲染 error 原文（后端对其三表全空）；明细请求失败在展开区透出
// error.message。
// 门参 props（报告重设计 2026-12-01）：params（MetricParams：k/theta1/theta2/n）
// 由报告页选择器透传——θ 选择器退役；params 变化 → 重拉摘要（带参）+ 清空
// 明细缓存 + 收起展开行（代际守卫沿用：旧代际响应一律作废不写回）；undefined
// → 不带参走服务端常量缺省（进度明细 live 视图零改动）。重拉失败不毁视图：
// 旧表保留 + 内联警示（params-refetch-error），成功即清除。
// 代际守卫：genRef 在换 run / params 变化 / 轮询重拉时自增——旧代际的摘要/
// 明细响应一律作废不写回（防：params 切换后在途旧明细落入已清缓存、连续切
// params 的慢响应覆盖快响应、跨 run 慢响应覆盖新 run）。
// 管线追踪（增补 2026-11-26）：主表加「漏斗」列（召回→提及→产出，title
// 浮全链十键计数，null「暂无」）；明细区 trace 非 null 渲染漏斗条（五阶段
// 主链 mini BarChart 复用 FunnelBars + 分流/次要计数）、候选踪迹表（结局
// 筛选为受控状态——由漏斗条点击下钻与 Select 共享：漏斗条↔结局映射
// 召回=全部/门控丢弃/挂载失败/上限截断/产出对应 outcome，服务端召回序
// 不重排）、LLM 原始输出下载（fetch+blob，404/失败 message.error 透出不
// 崩视图）；trace null（老 run/失败片）渲染说明文案。misses 表双标记列
// （miss_theta2/miss_n）+ 丢失环节列（kept_below_k=排序 K 外）。
// produced 双 hit 列（hit_theta1/hit_n，●/—）+ 行展开完整字段（trace 候选
// 联查 A/召回分/批次/结局；不在候选 → 如实「无管线踪迹」）。
// 整体漏斗块（增补 2026-11-26）：主表上方全 run 聚合——payload.rows 纯派生
// （十键逐键加总 funnel 非 null 行，无任何非 null 行 → 「暂无」说明文案）：
// 五 Statistic 主链 + BarChart 五行条形 + 次要计数行 + 每片存活率 + 覆盖
// 标注；不新增请求、门参/缓存逻辑零改动（报告页另有独立整体漏斗节消费本
// 导出的 RunFunnelSummary）。
// 轮询驱动重拉（增补 2026-11-27）：refreshTick prop 变化即带当前 params 静默
// 重拉摘要——页面 2s 轮询每 tick 自增该 prop，运行中 run 的 live.json 行只增
// 不改，故不清缓存（params 未变缓存仍有效）、旧表保留不闪 Spin；失败静默
// （旧表保留，下一 tick 重试）。refreshTick === undefined（终态行/interrupted
// 直开，不轮询）时本效果 no-op。
import { useEffect, useMemo, useRef, useState } from 'react'
import type { JSX, Key } from 'react'
import { Alert, Button, Select, Spin, Statistic, Table, Typography, message } from 'antd'
import type { TableProps } from 'antd'
import BarChart from './BarChart'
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

/** 结局/丢失环节中文映射（outcome/lost_at 后端原样透传，前端统一映射；
 * kept 同时用于踪迹结局；unrecalled 仅出现在 misses.lost_at；
 * kept_below_k=产出但排序在 K 外（报告重设计新档）。 */
const OUTCOME_LABELS: Record<string, string> = {
  kept: '保留',
  unmentioned: '未提及',
  gate: '门控丢弃',
  unmountable: '挂载失败',
  m_cap: '上限截断',
  unrecalled: '未召回',
  kept_below_k: '排序 K 外',
}

/** 踪迹结局五值（筛选选项序=展示序；unrecalled/kept_below_k 是丢失环节
 * 不是结局，不进）。 */
const OUTCOME_VALUES = ['kept', 'unmentioned', 'gate', 'unmountable', 'm_cap'] as const

/** 结局筛选选项（全部 + 五结局）。 */
const OUTCOME_FILTER_OPTIONS = [
  { value: 'all', label: '全部' },
  ...OUTCOME_VALUES.map((v) => ({ value: v, label: OUTCOME_LABELS[v] })),
]

/** 结局/丢失环节中文标签（未知值防御回退原文）。 */
function outcomeLabel(outcome: string): string {
  return OUTCOME_LABELS[outcome] ?? outcome
}

/** 布尔命中标记渲染（● 命中 / — 未命中，与双 hit/双 miss 列共用）。 */
const mark = (hit: boolean): string => (hit ? '●' : '—')

/** 漏斗全链计数浮窗文案（主表漏斗列 title；十键全量）。 */
function funnelTitle(f: FunnelCounts): string {
  return (
    `召回 ${f.n_recall} · 提及 ${f.n_mentioned} · 产出 ${f.n_kept} · `
    + `门控丢弃 ${f.n_gate} · 挂载失败 ${f.n_unmountable} · 上限截断 ${f.n_m_cap} · `
    + `编造 ${f.n_fabricated} · 批次 ${f.n_batches}（重试 ${f.parse_retries}） · `
    + `输出上限 ${f.max_tags}`
  )
}

/** 指标数值 4 位小数截尾（显示优化 2026-12-02：长浮点不再全精度上屏；
 * 尾零保留原短形——0.9 不变 0.9000）。 */
function fmtMetric(v: number): string {
  return String(Number(v.toFixed(4)))
}

/** null → 「暂无」（None≠0，与 ClosedEvalReport 同口径）；数值 4 位截尾。 */
function na(v: number | null): string {
  return v === null ? NA : fmtMetric(v)
}

/** 可空指标列比较器：null 一律垫底（与服务端排序同口径）。 */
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

/** 非空数值列比较器（产出数/相关数/耗时）。 */
function byNumber(
  field: 'n_produced' | 'n_relevant' | 'elapsed_ms',
): (a: MovieSummaryRow, b: MovieSummaryRow) => number {
  return (a, b) => a[field] - b[field]
}

// ---------- 整体漏斗块（主表上方全 run 聚合，增补 2026-11-26） ----------

/** 全 run 漏斗聚合（纯函数）：十键逐键加总 funnel 非 null 行（失败片/老 run
 * 行 null 不计入），n_movies 为非 null 行数；无任何非 null 行 → null——
 * 老 run 是「算不出」不是全 0（None≠0），渲染层走「暂无」说明文案。 */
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

/** 每片存活率统计（纯函数）：逐片 n_kept/n_recall（funnel null 或召回 0 的
 * 片跳过——0/0 不可算，None≠0 不造 0）；升序取 min/中位/max，偶数个取中间
 * 两数均值；无 eligible 片 → null（「暂无」）。 */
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
  const median = sorted.length % 2 === 1
    ? sorted[mid]
    : (sorted[mid - 1] + sorted[mid]) / 2
  return { min: sorted[0], median, max: sorted[sorted.length - 1] }
}

/** 漏斗条形图行 → 踪迹结局映射（点击下钻；提及/门控过/挂载成是差式派生
 * 阶段无对应结局，不可点）。 */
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

/** 整体漏斗条形图（RunFunnelSummary 内）：主链五阶段同 FunnelBars 差式口径
 * （门控过 = 提及−门控丢弃、挂载成 = 门控过−挂载失败），显式 max=召回——
 * 各阶段分母同为召回池，行间可比；复用既有 BarChart 纯 CSS 条形图。
 * onSelect：漏斗条点击下钻（outcome-mapped 行可点，差式派生行不可点）。 */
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
      onRowClick={onSelect === undefined
        ? undefined
        : (label) => {
          const outcome = BAR_OUTCOME[label]
          if (outcome !== undefined) onSelect(outcome)
        }}
    />
  )
}

/** 整体漏斗块（主 return 与主表之间）：payload.rows 纯派生渲染，不
 * 新增请求。aggregateFunnel null（老 run）→ 说明文案；否则五 Statistic 主链
 * （聚合值与差式派生精确相等）+ FunnelBars + 次要计数行（门控丢弃/挂载失败/
 * 上限截断/编造/批次（解析重试）——不含输出上限：聚合的 max_tags 无意义）+
 * 每片存活率行（null → 「暂无」）+ 覆盖标注（N 部有解剖数据 / 共 M 部）。 */
export function RunFunnelSummary({ rows }: { rows: MovieSummaryRow[] }): JSX.Element {
  const agg = aggregateFunnel(rows)
  if (agg === null) {
    return (
      <div data-testid="run-funnel-absent">
        <Typography.Text type="secondary">
          本 run 早于管线追踪功能，无解剖数据
        </Typography.Text>
      </div>
    )
  }
  const passedGate = agg.counts.n_mentioned - agg.counts.n_gate
  const mountedOk = passedGate - agg.counts.n_unmountable
  const survival = survivalStats(rows)
  return (
    <div data-testid="run-funnel">
      <Typography.Title level={5}>整体漏斗</Typography.Title>
      <div style={{ display: 'flex', gap: 48, flexWrap: 'wrap' }}>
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
          <Statistic title="产出" value={agg.counts.n_kept} />
        </div>
      </div>
      <FunnelBars counts={agg.counts} />
      <div>
        <Typography.Text type="secondary" data-testid="run-funnel-secondary">
          {`门控丢弃 ${agg.counts.n_gate} · 挂载失败 ${agg.counts.n_unmountable} · `
            + `上限截断 ${agg.counts.n_m_cap} · 编造 ${agg.counts.n_fabricated} · `
            + `批次 ${agg.counts.n_batches}（解析重试 ${agg.counts.parse_retries}）`}
        </Typography.Text>
      </div>
      <div>
        <Typography.Text type="secondary" data-testid="run-funnel-survival">
          {survival === null
            ? `每片存活率 ${NA}`
            : `每片存活率 min ${survival.min} · 中位 ${survival.median} · max ${survival.max}`}
        </Typography.Text>
      </div>
      <div>
        <Typography.Text type="secondary" data-testid="run-funnel-coverage">
          {`合计覆盖 ${agg.n_movies} 部 / 共 ${rows.length} 部`}
        </Typography.Text>
      </div>
    </div>
  )
}

/** 漏斗条（trace 非 null 的明细区首块）：主链五阶段 复用 FunnelBars 迷你
 * BarChart（差式派生随组件内聚——门控过/挂载成由分流键差出；显式 max=召回
 * 行间可比）；次要计数列分流四键/编造/批次（含解析重试）/输出上限——单片
 * M 有意义，与整体块不含输出上限的区分是刻意口径。onSelect 透传漏斗条
 * 点击下钻（DetailGroups 的踪迹筛选受控）。 */
function FunnelBar({
  counts,
  onSelect,
}: {
  counts: FunnelCounts
  onSelect?: (outcome: string) => void
}): JSX.Element {
  return (
    <div data-testid="detail-funnel">
      <Typography.Title level={5}>管线漏斗</Typography.Title>
      <FunnelBars counts={counts} onSelect={onSelect} />
      <Typography.Text type="secondary" style={{ marginLeft: 12 }}>
        {`门控丢弃 ${counts.n_gate} · 挂载失败 ${counts.n_unmountable} · `
          + `上限截断 ${counts.n_m_cap} · 编造 ${counts.n_fabricated} · `
          + `批次 ${counts.n_batches}（解析重试 ${counts.parse_retries}） · `
          + `输出上限 ${counts.max_tags}`}
      </Typography.Text>
    </div>
  )
}

/** 候选踪迹表（trace 非 null 的明细区第二块）：列 标签/召回分/目录/批次/
 * A/Sf/结局；结局 Select 筛选为受控状态（由漏斗条点击下钻与 Select 共享，
 * 展开收起不触碰）；服务端序=召回序不重排不排序；结局列中文映射，null 数值
 * 「暂无」。 */
function TraceSection({
  trace,
  outcome,
  onOutcomeChange,
}: {
  trace: MovieTrace
  outcome: string
  onOutcomeChange: (value: string) => void
}): JSX.Element {
  const rows = outcome === 'all'
    ? trace.candidates
    : trace.candidates.filter((c) => c.outcome === outcome)
  const columns: TableProps<TraceCandidate>['columns'] = [
    { title: '标签', key: 'tag', render: (_, c) => c.tag_name ?? c.tag_id },
    { title: '召回分', dataIndex: 'recall', render: na },
    { title: '目录', dataIndex: 'dir_id' },
    { title: '批次', dataIndex: 'batch', render: na },
    { title: 'A', dataIndex: 'applicability', render: na },
    { title: 'Sf', dataIndex: 'sf', render: na },
    { title: '结局', key: 'outcome', render: (_, c) => outcomeLabel(c.outcome) },
  ]
  return (
    <div data-testid="detail-trace">
      <Typography.Title level={5}>候选踪迹</Typography.Title>
      <div style={{ marginBottom: 8 }}>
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
        scroll={{ y: 240 }}
      />
    </div>
  )
}

/** 明细三组对照（成功片）：计分清单（GT 空间内，服务端 -sf 序，全量滚动）/
 * 空间外 / 漏检（服务端 gt 分降序，双标记 + 丢失环节列）。标签名缺失回退
 * tag_id；GT 分缺失「暂无」；双命中 ● / 未命中 —。produced 行可展开完整
 * 字段（trace 候选联查）。trace 非 null 追加漏斗条/候选踪迹/原始输出下载；
 * null（老 run/失败片）渲染说明文案（显式优于神秘消失），且下载不渲染
 * （后端三重守卫 404，直链会开浏览器错误页）。踪迹结局筛选状态提升至本层
 * ——漏斗条点击下钻与 Select 共享。 */
function DetailGroups({ detail, runId }: { detail: MovieDetail; runId: string }): JSX.Element {
  // 踪迹结局筛选（受控状态）：漏斗条点击下钻 + Select 手选共用
  const [traceOutcome, setTraceOutcome] = useState<string>('all')

  const producedColumns: TableProps<ProducedTag>['columns'] = [
    { title: '标签', key: 'tag', render: (_, t) => t.tag_name ?? t.tag_id },
    { title: 'sf', dataIndex: 'sf', render: na },
    { title: 'conf', dataIndex: 'confidence', render: na },
    { title: 'GT 分', dataIndex: 'gt_score', render: na },
    { title: '命中(θ1)', key: 'hit_theta1', render: (_, t) => mark(t.hit_theta1) },
    { title: '命中(N)', key: 'hit_n', render: (_, t) => mark(t.hit_n) },
  ]
  const outOfSpaceColumns: TableProps<OutOfSpaceTag>['columns'] = [
    { title: '标签', key: 'tag', render: (_, t) => t.tag_name ?? t.tag_id },
    { title: 'sf', dataIndex: 'sf', render: na },
  ]
  const missColumns: TableProps<MissTag>['columns'] = [
    { title: '标签', key: 'tag', render: (_, t) => t.tag_name ?? t.tag_id },
    { title: 'GT 分', dataIndex: 'gt_score', render: na },
    {
      title: 'θ2 漏检',
      key: 'miss_theta2',
      render: (_, t) => mark(t.miss_theta2),
    },
    // N 漏检列不显示（显示优化 2026-12-02——miss_n 字段与判定保留）
    {
      title: '丢失环节',
      dataIndex: 'lost_at',
      render: (lost: string | null) => (lost === null ? NA : outcomeLabel(lost)),
    },
  ]

  /** trace 候选联查（produced 行展开的完整字段）：按 tag_id 命中 → A/召回分/
   * 批次/结局 一行；不在候选 → 如实「无管线踪迹」（老 run/候选外产出）。 */
  function traceLineOf(tagId: string): JSX.Element {
    const candidate = detail.trace?.candidates.find((c) => c.tag_id === tagId)
    if (candidate === undefined) {
      return <Typography.Text type="secondary">无管线踪迹（不在 trace 候选）</Typography.Text>
    }
    return (
      <Typography.Text>
        {`A ${na(candidate.applicability)} · 召回分 ${na(candidate.recall)} · `
          + `批次 ${na(candidate.batch)} · 结局 ${outcomeLabel(candidate.outcome)}`}
      </Typography.Text>
    )
  }

  /** LLM 原始输出下载：fetch+blob（同源请求自带会话 cookie）触发浏览器
   * 下载；不用 <a> 直链——404 会开浏览器错误页。失败 message.error 透出
   * （优先后端 detail 文案，非 JSON 体回退 HTTP 状态码；网络异常透出
   * message），视图不崩。 */
  async function downloadRaw(): Promise<void> {
    try {
      const resp = await fetch(movieRawUrl(runId, detail.tt))
      if (!resp.ok) {
        let reason = `HTTP ${resp.status}`
        try {
          const body = (await resp.json()) as { detail?: unknown }
          if (typeof body?.detail === 'string') reason = body.detail
        } catch {
          // 非 JSON 体（代理错误页等）→ 保留 HTTP 状态码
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

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div data-testid="detail-produced">
        <Typography.Title level={5}>计分清单</Typography.Title>
        <Table<ProducedTag>
          rowKey="tag_id"
          columns={producedColumns}
          dataSource={detail.produced}
          pagination={false}
          size="small"
          scroll={{ y: 240 }}
          expandable={{
            expandedRowRender: (t) => traceLineOf(t.tag_id),
            rowExpandable: (t) => t.hit_theta1 !== undefined,
          }}
        />
      </div>
      <div data-testid="detail-out-of-space">
        <Typography.Title level={5}>空间外</Typography.Title>
        <Table<OutOfSpaceTag>
          rowKey="tag_id"
          columns={outOfSpaceColumns}
          dataSource={detail.out_of_space}
          pagination={false}
          size="small"
        />
      </div>
      <div data-testid="detail-misses">
        <Typography.Title level={5}>漏检</Typography.Title>
        <Table<MissTag>
          rowKey="tag_id"
          columns={missColumns}
          dataSource={detail.misses}
          pagination={false}
          size="small"
        />
      </div>
      {detail.trace === null ? (
        <div data-testid="detail-trace-absent">
          <Typography.Text type="secondary">
            本 run 早于管线追踪功能，无解剖数据
          </Typography.Text>
        </div>
      ) : (
        <>
          <FunnelBar counts={detail.trace.counts} onSelect={setTraceOutcome} />
          <TraceSection
            trace={detail.trace}
            outcome={traceOutcome}
            onOutcomeChange={setTraceOutcome}
          />
          <div>
            <Button
              size="small"
              data-testid="llm-raw-download"
              onClick={() => {
                void downloadRaw()
              }}
            >
              下载 LLM 原始输出
            </Button>
          </div>
        </>
      )}
    </div>
  )
}

/** 明细缓存键：runId 命名空间（换 run 后旧 run 条目不可达，防跨 run 串写）。 */
function detailKey(runId: string, tt: string): string {
  return `${runId}:${tt}`
}

export default function ClosedEvalMovieTable({
  runId,
  refreshTick,
  params,
  showOverallFunnel = true,
}: {
  runId: string
  refreshTick?: number
  params?: MetricParams
  /** 主表上方整体漏斗块开关（报告重设计终审：报告页自带独立漏斗节——
   * 传 false 防同页双「整体漏斗」/双份 movies 载荷；live 进度视图缺省
   * true 行为不变）。 */
  showOverallFunnel?: boolean
}): JSX.Element {
  const [payload, setPayload] = useState<MovieSummaryPayload | null>(null)
  const [summaryError, setSummaryError] = useState<string | null>(null)
  const [expandedKeys, setExpandedKeys] = useState<Key[]>([])
  const [details, setDetails] = useState<Map<string, 'pending' | MovieDetail | Error>>(
    new Map(),
  )
  // params 重拉失败的内联警示（不毁视图，成功即清除）
  const [refetchError, setRefetchError] = useState<string | null>(null)
  // 请求代际：换 run / params 变化 / 轮询重拉自增——旧代际响应一律作废不写回
  const genRef = useRef(0)
  // 轮询重拉的上次触发快照（tick+runId+params）：挂载当拍、换 run 当拍、同
  // tick 当拍（params 切换引发的重跑）不重拉——各取数归其主，重拉只会重复
  // 请求且换 run 当拍可能携切换前的陈旧 params
  const lastTickRef = useRef<
    { tick: number | undefined; runId: string; paramsKey: string } | null
  >(null)

  /** params 的稳定比较键（对象字面量逐渲染新引用——JSON 序列化防误判变化）。 */
  const paramsKey = useMemo(
    () => JSON.stringify(params ?? null),
    [params],
  )

  const effective = useMemo<MetricParams | undefined>(
    () => (paramsKey === 'null' ? undefined : (JSON.parse(paramsKey) as MetricParams)),
    [paramsKey],
  )

  /** 取数门参纪律：params 缺省（undefined）不占参数位——getRunMovies(runId)
   * 单参调用（服务端常量缺省），带参才三/四参（与旧 θ 门口径同——mock 断言
   * 按实参严格比较）。 */
  const fetchMovies = (rid: string, p?: MetricParams): Promise<MovieSummaryPayload> =>
    p === undefined ? getRunMovies(rid) : getRunMovies(rid, p)
  const fetchDetail = (rid: string, tt: string, p?: MetricParams): Promise<MovieDetail> =>
    p === undefined ? getRunMovieDetail(rid, tt) : getRunMovieDetail(rid, tt, p)

  /** 当前生效门（表头字面量用）：已选取已选，否则取 payload 回传。 */
  const effectiveTheta1 = effective?.theta1 ?? payload?.theta1
  const effectiveTheta2 = effective?.theta2 ?? payload?.theta2

  // 摘要随 runId/params 拉取。换 run：全重置（摘要 null、警示清空）+ 清明细
  // 缓存 + 收起展开行 + 旧代际作废。params 变化：旧表保留（不 null payload
  // ——重拉失败不毁视图）、明细缓存清 + 展开收起（params 变了缓存里的
  // hit/漏检过期）、失败走内联警示（params-refetch-error）非整页 Alert。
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
    setExpandedKeys([])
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
    // eslint-disable-next-line react-hooks/exhaustive-deps -- paramsKey 是 params 的稳定序列化
  }, [runId, paramsKey])

  // 轮询驱动重拉（增补 2026-11-27）：refreshTick 变化即带当前 params 静默重拉
  // 摘要。不清 params/展开/明细缓存：live.json 行只增不改（服务端增量发布、
  // params 未变缓存仍有效），刷新不闪 Spin、展开与明细原样保留。挂载当拍/
  // 换 run 当拍/同 tick 当拍（params 切换引发的重跑——其重拉由上效果自管）
  // 一律不重拉（lastTickRef 守卫）。失败静默：轮询失败旧表保留，下一 tick
  // 重试；初次失败由挂载效果出 summaryError——两效果职责分离。代际与挂载
  // 效果共用 genRef，慢响应不覆盖新代际。
  useEffect(() => {
    const prev = lastTickRef.current
    lastTickRef.current = { tick: refreshTick, runId, paramsKey }
    if (refreshTick === undefined) return
    if (prev === null || prev.runId !== runId || prev.paramsKey !== paramsKey
        || prev.tick === refreshTick) {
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
      .catch(() => {
        // 静默：轮询失败旧表保留，下一 tick 重试（初次失败由挂载效果出
        // summaryError——两效果职责分离）
      })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- effective 由 paramsKey 派生
  }, [refreshTick, runId, paramsKey])

  /** 展开懒加载：成功片且无缓存条目（pending/detail/error 均算）才发请求；
   * 失败片不发（展开区只渲染 error 原文）。写回闭包持点击时的 runId 键与
   * 请求代际——换 run/切 params 后旧代际落写作废，不污染新视图。 */
  function handleExpand(expanded: boolean, record: MovieSummaryRow): void {
    setExpandedKeys((keys) =>
      expanded ? [...keys, record.tt] : keys.filter((k) => k !== record.tt),
    )
    if (!expanded || !record.ok) return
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

  function renderDetail(record: MovieSummaryRow): JSX.Element {
    if (!record.ok) {
      // 失败片：不发请求，只渲染 error 原文
      return <Typography.Text type="danger">{record.error}</Typography.Text>
    }
    const cached = details.get(detailKey(runId, record.tt))
    if (cached === undefined || cached === 'pending') return <Spin size="small" />
    if (cached instanceof Error) {
      return <Alert type="error" showIcon message={cached.message} />
    }
    return <DetailGroups detail={cached} runId={runId} />
  }

  const columns = useMemo<TableProps<MovieSummaryRow>['columns']>(() => {
    if (payload === null) return []
    return [
      { title: 'tt', dataIndex: 'tt' },
      { title: '标题', dataIndex: 'title' },
      { title: '状态', dataIndex: 'ok', render: (ok: boolean) => (ok ? '成功' : '失败') },
      { title: 'Spearman', dataIndex: 'spearman', render: na, sorter: nullsLast('spearman') },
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
        title: `R@${payload.k}(N${payload.n})`,
        dataIndex: 'r_n_at_k',
        render: na,
        sorter: nullsLast('r_n_at_k'),
      },
      // nDCG@{k} 列不显示（显示优化 2026-12-02——ndcg_at_k 字段与判定
      // 保留，报告页 nDCG 节看分级值）
      {
        title: '耗时(秒)',
        key: 'elapsed_seconds',
        render: (_, r) => String(Math.round(r.elapsed_ms / 1000)),
        sorter: byNumber('elapsed_ms'),
      },
      { title: '产出数', dataIndex: 'n_produced', sorter: byNumber('n_produced') },
      { title: '相关数', dataIndex: 'n_relevant', sorter: byNumber('n_relevant') },
      {
        title: '漏斗',
        key: 'funnel',
        render: (_, r) =>
          r.funnel === null ? (
            NA
          ) : (
            <span title={funnelTitle(r.funnel)}>
              {`召回 ${r.funnel.n_recall} → 提及 ${r.funnel.n_mentioned}`
                + ` → 产出 ${r.funnel.n_kept}`}
            </span>
          ),
      },
    ]
  }, [payload, effectiveTheta1, effectiveTheta2])

  if (summaryError !== null) {
    return <Alert type="error" showIcon message={summaryError} />
  }
  if (payload === null) {
    return <Spin />
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      {showOverallFunnel && <RunFunnelSummary rows={payload.rows} />}
      <Table<MovieSummaryRow>
        rowKey="tt"
        columns={columns}
        dataSource={payload.rows}
        pagination={false}
        size="small"
        expandable={{
          expandedRowKeys: expandedKeys,
          onExpand: handleExpand,
          expandedRowRender: renderDetail,
        }}
      />
      {refetchError !== null && (
        <Alert
          type="warning"
          showIcon
          data-testid="params-refetch-error"
          message={`门参重拉失败，当前显示旧口径数据：${refetchError}`}
        />
      )}
    </div>
  )
}
