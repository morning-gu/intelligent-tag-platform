// 闭环评测报告视图（分发壳 + 四标签页工作区）：
// - 分发壳（scene-closed-eval Phase 4c，spec §6.3；character-closed-eval
//   Task 8 扩三形）：schema 3 报告（evaluation_scope==='scene'|'character'）
//   → ClosedEvalUnitReport（mount 视图，scope 透传）；内容级/老 run（无键）
//   → 内容级视图。壳零 hooks——分发在内容级组件挂载前完成，同实例切换 run
//   粒度不炸 hooks 序；mount 分支整体按 SceneReport 消费（schema 3 与内容级
//   形状异形，边界处一次转型；场景/角色两粒度同构复用同类型）。
// - 内容级（schema v2）：顶部口径选择器条（K / θ 对 / N）+ 4 栏核心指标
//   KPI 卡片；四标签页分治：总览与漏斗 | 指标网格（θ×K / N×K / nDCG）|
//   单片诊断 | 异常与产物，彻底告别 8 节长表纵向无限堆叠。
// - 整库直选报告（report.strategy === 'direct'）：banner / warning 之后显示与 report.md
//   同文的报告说明（排序类指标不反映模型排序），整体漏斗区块换成一句说明，单片
//   明细表按直选渲染；没有 strategy 键的报告（多腿打分 run 与旧报告）渲染不变。
import { Alert, Collapse, Empty, Select, Spin, Table, Tabs, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useEffect, useState } from 'react'
import type { JSX } from 'react'
import {
  fileUrl,
  getRunMovies,
  type ClosedEvalReport as ClosedEvalReportData,
  type EvalFileName,
  type GradedNdcgRow,
  type GridRow,
  type MovieSummaryRow,
  type NGridRow,
  type NdcgRow,
  type SceneReport,
} from '../api/eval'
import BarChart from './BarChart'
import type { BarItem } from './BarChart'
import ClosedEvalMovieTable, { DirectRunFunnelNote, RunFunnelSummary } from './ClosedEvalMovieTable'
import ClosedEvalUnitReport from './ClosedEvalSceneReport'
import { DownloadIcon } from './ui/Icons'
import { DIRECT_RUN_REPORT_NOTE } from '../shared/labels'

const NA = '暂无'

const K_OPTIONS = [10, 15, 20]
const N_OPTIONS = [1, 2, 3]
const THETA_PAIRS: [number, number][] = [
  [0.2, 0.5],
  [0.2, 0.8],
  [0.5, 0.8],
]

interface ReportParams {
  k: number
  theta1: number
  theta2: number
  n: number
}

const DOWNLOADS: EvalFileName[] = ['report.md', 'metrics.csv', 'raw_results.json']

// 消融档位（2027-01）的中文展示名；null / 未知值 → 原样或暂无
const MODALITY_LABELS: Record<string, string> = {
  plot: '剧情',
  plot_dialogue: '剧情+台词',
  plot_dialogue_frame: '剧情+台词+关键帧',
}

const COVERAGE_BUCKETS = [
  { label: '[0,0.2)', lo: 0, hi: 0.2 },
  { label: '[0.2,0.4)', lo: 0.2, hi: 0.4 },
  { label: '[0.4,0.6)', lo: 0.4, hi: 0.6 },
  { label: '[0.6,0.8)', lo: 0.6, hi: 0.8 },
  { label: '[0.8,1.0]', lo: 0.8, hi: 1 },
]

function fmtMetric(v: number): string {
  return String(Number(v.toFixed(4)))
}

function na(v: number | null | undefined): string {
  return v == null ? NA : fmtMetric(v)
}

function naText(v: string | null): string {
  return v ?? NA
}

function ciText(
  v: number | null | undefined,
  ci: [number, number] | null | undefined,
): string {
  if (v == null) return NA
  return ci == null
    ? fmtMetric(v)
    : `${fmtMetric(v)} ± [${fmtMetric(ci[0])}, ${fmtMetric(ci[1])}]`
}

function coverageBars(values: number[]): BarItem[] {
  return COVERAGE_BUCKETS.map((bucket, i) => {
    const last = i === COVERAGE_BUCKETS.length - 1
    return {
      label: bucket.label,
      value: values.filter((v) => v >= bucket.lo && (last ? v <= bucket.hi : v < bucket.hi)).length,
    }
  })
}

function gridCell(rows: GridRow[] | undefined, theta: number, k: number): GridRow | null {
  return rows?.find((r) => r.theta === theta && r.k === k) ?? null
}

function nCell(rows: NGridRow[] | undefined, k: number, n: number): NGridRow | null {
  return rows?.find((r) => r.k === k && r.n === n) ?? null
}

function gradedCell(
  rows: GradedNdcgRow[] | undefined,
  lo: number,
  hi: number,
  k: number,
): GradedNdcgRow | null {
  return rows?.find((r) => r.lo === lo && r.hi === hi && r.k === k) ?? null
}

function num(v: number | null | undefined): number | null {
  return typeof v === 'number' ? v : null
}

function priorSection(report: ClosedEvalReportData): {
  grid: GridRow[] | undefined
  n_grid: NGridRow[] | undefined
  graded: GradedNdcgRow[] | undefined
} {
  const prior = report.baselines?.prior as
    | { grid?: GridRow[]; n_grid?: NGridRow[]; ndcg?: { graded?: GradedNdcgRow[] } }
    | GridRow[]
    | undefined
  if (!prior || Array.isArray(prior)) {
    return { grid: undefined, n_grid: undefined, graded: undefined }
  }
  return { grid: prior.grid, n_grid: prior.n_grid, graded: prior.ndcg?.graded }
}

function OverallFunnel({ runId }: { runId: string }): JSX.Element {
  const [rows, setRows] = useState<MovieSummaryRow[] | null>(null)
  const [loaded, setLoaded] = useState(false)
  useEffect(() => {
    let cancelled = false
    getRunMovies(runId)
      .then((payload) => {
        if (!cancelled) setRows(payload.rows)
      })
      .catch(() => {})
      .finally(() => {
        if (!cancelled) setLoaded(true)
      })
    return () => {
      cancelled = true
    }
  }, [runId])
  if (!loaded) return <Spin size="small" />
  return <RunFunnelSummary rows={rows ?? []} />
}

const gridColumns: TableProps<GridRow>['columns'] = [
  { title: 'θ', dataIndex: 'theta' },
  { title: 'K', dataIndex: 'k' },
  { title: 'n', dataIndex: 'n_valid' },
  { title: 'P（±CI）', key: 'precision', render: (_, r) => ciText(r.precision, r.precision_ci) },
  { title: 'R（±CI）', key: 'recall', render: (_, r) => ciText(r.recall, r.recall_ci) },
  { title: '随机 P', key: 'precision_random', render: (_, r) => na(r.precision_random) },
  { title: '随机 R', key: 'recall_random', render: (_, r) => na(r.recall_random) },
]

const nGridColumns: TableProps<NGridRow>['columns'] = [
  { title: 'K', dataIndex: 'k' },
  { title: 'N', dataIndex: 'n' },
  { title: 'n', dataIndex: 'n_valid' },
  { title: 'P（±CI）', key: 'p', render: (_, r) => ciText(r.p, r.p_ci) },
  { title: 'R（±CI）', key: 'r', render: (_, r) => ciText(r.r, r.r_ci) },
  { title: '随机 P', key: 'p_random', render: (_, r) => na(r.p_random) },
  { title: '随机 R', key: 'r_random', render: (_, r) => na(r.r_random) },
]

const ndcgContColumns: TableProps<NdcgRow>['columns'] = [
  { title: 'K', dataIndex: 'k' },
  { title: 'n', dataIndex: 'n_valid' },
  { title: 'nDCG（±CI）', key: 'ndcg', render: (_, r) => ciText(r.ndcg, r.ndcg_ci) },
  { title: '随机', key: 'ndcg_random', render: (_, r) => na(r.ndcg_random) },
]

const ndcgGradedColumns: TableProps<GradedNdcgRow>['columns'] = [
  { title: 'θ1', dataIndex: 'lo' },
  { title: 'θ2', dataIndex: 'hi' },
  { title: 'K', dataIndex: 'k' },
  { title: 'n', dataIndex: 'n_valid' },
  { title: 'nDCG（±CI）', key: 'ndcg', render: (_, r) => ciText(r.ndcg, r.ndcg_ci) },
  { title: '随机', key: 'ndcg_random', render: (_, r) => na(r.ndcg_random) },
]

const perMovieColumns: TableProps<{ tt: string; spearman: number | null }>['columns'] = [
  { title: 'tt', dataIndex: 'tt', render: (v: string) => <span className="ui-mono">{v}</span> },
  { title: 'Spearman', dataIndex: 'spearman', render: na },
]

const failedColumns: TableProps<{ tt: string; error: string }>['columns'] = [
  { title: 'tt', dataIndex: 'tt', render: (v: string) => <span className="ui-mono">{v}</span> },
  { title: '错误', dataIndex: 'error' },
]

interface BaselineRow {
  name: string
  p: number | null
  r: number | null
  pN: number | null
  rN: number | null
  ndcg: number | null
}

/** 分发壳（spec §6.3）：挂载级 run（scene/character）的 schema 3 报告 →
 * ClosedEvalUnitReport（scope 透传）；内容级/老 run（报告无 evaluation_scope
 * 键）→ 内容级视图原样。 */
export default function ClosedEvalReport({
  report,
  runId,
}: {
  report: ClosedEvalReportData
  runId: string
}): JSX.Element {
  if (report.evaluation_scope === 'scene') {
    return <ClosedEvalUnitReport report={report as unknown as SceneReport} runId={runId} scope="scene" />
  }
  if (report.evaluation_scope === 'character') {
    return (
      <ClosedEvalUnitReport report={report as unknown as SceneReport} runId={runId} scope="character" />
    )
  }
  return <ClosedEvalContentReport report={report} runId={runId} />
}

/** 内容级报告视图（schema v2 八节四标签页）——scene 分发后仅内容级分支
 * 挂载，hooks 不跨分支漂移。 */
function ClosedEvalContentReport({
  report,
  runId,
}: {
  report: ClosedEvalReportData
  runId: string
}) {
  const [params, setParams] = useState<ReportParams>({
    k: 10,
    theta1: 0.2,
    theta2: 0.8,
    n: 3,
  })
  const { k, theta1, theta2, n } = params
  const grid = report.grid
  const nGrid = report.n_grid
  const graded = report.ndcg?.graded
  const continuous = report.ndcg?.continuous
  const prior = priorSection(report)

  const sysRow: BaselineRow = {
    name: '系统',
    p: num(gridCell(grid, theta1, k)?.precision),
    r: num(gridCell(grid, theta2, k)?.recall),
    pN: num(nCell(nGrid, k, n)?.p),
    rN: num(nCell(nGrid, k, n)?.r),
    ndcg: num(gradedCell(graded, theta1, theta2, k)?.ndcg),
  }

  const baselineRows: BaselineRow[] = [
    sysRow,
    {
      name: '先验',
      p: num(gridCell(prior.grid, theta1, k)?.precision),
      r: num(gridCell(prior.grid, theta2, k)?.recall),
      pN: num(nCell(prior.n_grid, k, n)?.p),
      rN: num(nCell(prior.n_grid, k, n)?.r),
      ndcg: num(gradedCell(prior.graded, theta1, theta2, k)?.ndcg),
    },
    {
      name: '随机',
      p: num(gridCell(grid, theta1, k)?.precision_random),
      r: num(gridCell(grid, theta2, k)?.recall_random),
      pN: num(nCell(nGrid, k, n)?.p_random),
      rN: num(nCell(nGrid, k, n)?.r_random),
      ndcg: num(gradedCell(graded, theta1, theta2, k)?.ndcg_random),
    },
  ]
  const baselineColumns: TableProps<BaselineRow>['columns'] = [
    {
      title: '口径',
      dataIndex: 'name',
      render: (v: string) => <Typography.Text strong={v === '系统'}>{v}</Typography.Text>,
    },
    { title: `P@${k}(θ${theta1})`, dataIndex: 'p', render: na },
    { title: `R@${k}(θ${theta2})`, dataIndex: 'r', render: na },
    { title: `P@${k}(N=${n})`, dataIndex: 'pN', render: na },
    { title: `R@${k}(N=${n})`, dataIndex: 'rN', render: na },
    { title: `nDCG@${k}三档(${theta1},${theta2})`, dataIndex: 'ndcg', render: na },
  ]

  const gradedRows = (graded ?? []).filter((r) => r.lo === theta1 && r.hi === theta2)
  const coverageStats = `min ${na(report.coverage.min)} · 中位 ${na(report.coverage.median)} · max ${na(report.coverage.max)}`
  const calibre = report.calibre
  // 整库直选报告（closed-direct-select 2026-12-20）：只有直选 run 的报告带 strategy
  // 键（值恒为 "direct"）——以键判定，多腿打分 run 与旧报告一律按原样渲染
  const direct = report.strategy === 'direct'

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {report.banner !== null && <Alert type="warning" showIcon title={report.banner} />}
      {report.warning !== null && <Alert type="warning" showIcon title={report.warning} />}
      {/* 整库直选报告说明：与 report.md 的说明行同文（shared/labels 的
          DIRECT_RUN_REPORT_NOTE）——分数全为 1 且按标签 ID 顺序落盘，nDCG 与
          Spearman 不反映模型给出的排序 */}
      {direct && <Alert type="info" showIcon title={DIRECT_RUN_REPORT_NOTE} />}

      {/* 顶部指标口径选择器 + 4 栏关键结果速览 */}
      <div
        data-testid="report-params"
        className="ui-subpanel"
        style={{
          display: 'flex',
          gap: 10,
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          padding: '10px 14px',
        }}
      >
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <Typography.Text style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-secondary)' }}>
            指标口径：
          </Typography.Text>
          <Select
            data-testid="param-k-select"
            aria-label="K 档"
            size="small"
            style={{ width: 84 }}
            value={k}
            options={K_OPTIONS.map((v) => ({ value: v, label: String(v) }))}
            virtual={false}
            onChange={(v) => setParams((p) => ({ ...p, k: v }))}
          />
          <Select
            data-testid="param-theta-pair-select"
            aria-label="θ 对"
            size="small"
            style={{ width: 124 }}
            value={`${theta1},${theta2}`}
            options={THETA_PAIRS.map(([lo, hi]) => ({
              value: `${lo},${hi}`,
              label: `(${lo},${hi})`,
            }))}
            virtual={false}
            onChange={(v) => {
              const [lo, hi] = v.split(',').map(Number)
              setParams((p) => ({ ...p, theta1: lo, theta2: hi }))
            }}
          />
          <Select
            data-testid="param-n-select"
            aria-label="N 档"
            size="small"
            style={{ width: 84 }}
            value={n}
            options={N_OPTIONS.map((v) => ({ value: v, label: String(v) }))}
            virtual={false}
            onChange={(v) => setParams((p) => ({ ...p, n: v }))}
          />
        </div>
        <Typography.Text type="secondary" className="ui-num" style={{ fontSize: 12.5 }}>
          {`样本 ${report.sample_accounting.ok} / ${report.sample_accounting.total} 成功 · 失败 ${report.sample_accounting.failed}`}
        </Typography.Text>
      </div>

      <div className="ui-stat-grid-4">
        <div className="ui-subpanel">
          <div className="ui-stat-label">{`P@${k}(θ${theta1})`}</div>
          <div className="ui-stat-value" style={{ fontSize: 22, color: 'var(--accent)' }}>
            {na(sysRow.p)}
          </div>
        </div>
        <div className="ui-subpanel">
          <div className="ui-stat-label">{`R@${k}(θ${theta2})`}</div>
          <div className="ui-stat-value" style={{ fontSize: 22 }}>
            {na(sysRow.r)}
          </div>
        </div>
        <div className="ui-subpanel">
          <div className="ui-stat-label">{`P@${k}(N=${n})`}</div>
          <div className="ui-stat-value" style={{ fontSize: 22 }}>
            {na(sysRow.pN)}
          </div>
        </div>
        <div className="ui-subpanel">
          <div className="ui-stat-label">{`nDCG@${k}三档(${theta1},${theta2})`}</div>
          <div className="ui-stat-value" style={{ fontSize: 22 }}>
            {na(sysRow.ndcg)}
          </div>
        </div>
      </div>

      <Tabs
        items={[
          {
            key: 'overview',
            label: '总览与漏斗',
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
                <div data-testid="baseline-section" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <Typography.Title level={5} className="ui-section-heading">
                    基线对照
                  </Typography.Title>
                  <Table<BaselineRow>
                    rowKey="name"
                    columns={baselineColumns}
                    dataSource={baselineRows}
                    pagination={false}
                    size="small"
                  />
                </div>

                {/* 整体漏斗区块：整库直选 run 没有召回、门控、挂载环节，换成一句说明
                    （存活率与覆盖率说明一并不出），不再为漏斗拉取逐片摘要 */}
                <div data-testid="funnel-section">
                  {direct ? (
                    <DirectRunFunnelNote testId="report-funnel-direct" />
                  ) : (
                    <OverallFunnel runId={runId} />
                  )}
                </div>

                <div className="ui-bento-2">
                  <div
                    data-testid="coverage-section"
                    style={{ display: 'flex', flexDirection: 'column', gap: 8, minWidth: 0 }}
                  >
                    <Typography.Title level={5} className="ui-section-heading">
                      覆盖分布
                    </Typography.Title>
                    <BarChart items={coverageBars(report.coverage.values)} />
                    <Typography.Text type="secondary" className="ui-num" style={{ fontSize: 12.5 }}>
                      {coverageStats}
                    </Typography.Text>
                  </div>

                  <div
                    data-testid="spearman-section"
                    style={{ display: 'flex', flexDirection: 'column', gap: 8, minWidth: 0 }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                      <Typography.Title level={5} className="ui-section-heading">
                        Spearman 相关性
                      </Typography.Title>
                      <Typography.Text className="ui-count-pill">
                        {`宏 ${na(report.spearman.macro)}`}
                      </Typography.Text>
                    </div>
                    <Collapse
                      size="small"
                      items={[
                        {
                          key: 'per-movie',
                          label: '每片 Spearman',
                          children: (
                            <Table
                              rowKey="tt"
                              columns={perMovieColumns}
                              dataSource={report.spearman.per_movie}
                              pagination={false}
                              size="small"
                            />
                          ),
                        },
                      ]}
                    />
                  </div>
                </div>
              </div>
            ),
          },
          {
            key: 'grids',
            label: '指标网格（θ×K / N×K / nDCG）',
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
                <div data-testid="grid-section" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <Typography.Title level={5} className="ui-section-heading">
                    θ×K 网格
                  </Typography.Title>
                  <Table<GridRow>
                    rowKey={(r) => `${r.theta}-${r.k}`}
                    columns={gridColumns}
                    dataSource={grid}
                    pagination={false}
                    size="small"
                  />
                </div>

                <div data-testid="n-grid-section" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <Typography.Title level={5} className="ui-section-heading">
                    N×K 网格
                  </Typography.Title>
                  <Table<NGridRow>
                    rowKey={(r) => `${r.k}-${r.n}`}
                    columns={nGridColumns}
                    dataSource={nGrid ?? []}
                    pagination={false}
                    size="small"
                  />
                  <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                    R = 交集/实际窗大小（真值数量，稠密 gt 下 = 交集/(N·K)）。 (K=20, N=3) 真值窗 =
                    top-60/83（宇宙 72%），解释力弱；论文引用 口径建议 N≤2。
                  </Typography.Text>
                </div>

                <div data-testid="ndcg-section" className="ui-bento-2">
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8, minWidth: 0 }}>
                    <Typography.Title level={5} className="ui-section-heading">
                      nDCG（连续增益）
                    </Typography.Title>
                    <Table<NdcgRow>
                      rowKey={(r) => `cont-${r.k}`}
                      columns={ndcgContColumns}
                      dataSource={continuous ?? []}
                      pagination={false}
                      size="small"
                    />
                  </div>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8, minWidth: 0 }}>
                    <Typography.Title level={5} className="ui-section-heading">
                      nDCG（三档分级）
                    </Typography.Title>
                    <Table<GradedNdcgRow>
                      rowKey={(r) => `graded-${r.lo}-${r.hi}-${r.k}`}
                      columns={ndcgGradedColumns}
                      dataSource={gradedRows}
                      pagination={false}
                      size="small"
                    />
                  </div>
                </div>
              </div>
            ),
          },
          {
            key: 'movies',
            label: '单片诊断',
            children: (
              <div data-testid="movie-section">
                <ClosedEvalMovieTable
                  runId={runId}
                  params={params}
                  showOverallFunnel={false}
                  direct={direct}
                />
              </div>
            ),
          },
          {
            key: 'artifacts',
            label: `异常与产物${report.failed_movies.length > 0 ? `（${report.failed_movies.length} 失败）` : ''}`,
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
                {report.failed_movies.length > 0 ? (
                  <div data-testid="failed-section" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <Typography.Title level={5} className="ui-section-heading">
                      {`失败影片（${report.failed_movies.length}）`}
                    </Typography.Title>
                    <Table
                      rowKey="tt"
                      columns={failedColumns}
                      dataSource={report.failed_movies}
                      pagination={false}
                      size="small"
                    />
                  </div>
                ) : (
                  <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="本批无失败影片" />
                )}

                <div data-testid="downloads-section" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <Typography.Title level={5} className="ui-section-heading">
                    产物下载
                  </Typography.Title>
                  <div className="ui-download-list">
                    {DOWNLOADS.map((name) => (
                      <a key={name} className="ui-download-pill" href={fileUrl(runId, name)} download>
                        <DownloadIcon />
                        <span>{name}</span>
                      </a>
                    ))}
                  </div>
                </div>

                <Alert
                  type="info"
                  showIcon
                  title="银标准口径"
                  description={
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                      <span>{report.note}</span>
                      <Typography.Text type="secondary" style={{ fontSize: 12 }} data-testid="calibre">
                        {`模型 ${calibre.llm_model} · 向量 ${calibre.embedding_model} · prompt ${naText(calibre.prompt_version)} · 输入档位 ${calibre.input_modality == null ? '暂无' : MODALITY_LABELS[calibre.input_modality] ?? calibre.input_modality} · 词库 ${naText(calibre.library_version)} · 数据集 ${naText(calibre.dataset_id)} · GT ${naText(calibre.gt_sha8)}`}
                      </Typography.Text>
                    </div>
                  }
                />
              </div>
            ),
          },
        ]}
      />
    </div>
  )
}
