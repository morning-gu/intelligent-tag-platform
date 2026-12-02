// 闭环评测报告视图（报告重设计 2026-12-01，schema v2 八节）：report.json 的
// 只读渲染——顶部三选择器（K ∈ 10/15/20、θ 对 ∈ (0.2,0.5)/(0.2,0.8)/
// (0.5,0.8)、N ∈ 1/2/3，缺省 10/(0.2,0.8)/3——全组合已预计算，切换零请求）
// 驱动 ① 基线对照（系统/先验/随机 × 五指标，全跟选择器；随机行五列全出，
// nDCG 取节内 ndcg_random）② 整体漏斗（RunFunnelSummary 真实实现；挂载
// getRunMovies(runId) 无参自拉一次——漏斗计数与 θ/K/N 无关，选择器切换不
// 重拉；404/失败 → 「暂无」）③ θ×K 网格（纯 P/R，nDCG 迁独立节）④ N×K
// 网格（P/R固k/R真值窗双 R 列 + 角格解释力脚注）⑤ nDCG 节（连续恒显 +
// 三档跟 θ 对）⑥ 覆盖分布 ⑦ Spearman ⑧ 单片明细（ClosedEvalMovieTable，
// params 选择器透传）。失败影片/下载/银标准口径保留；旧 schema（n_grid/
// ndcg 键缺失、prior 旧数组形态）→ 新节一律「暂无」不崩（None≠0）。
// 取格约定（pick_theta/pick_k「最近有值格」回退）整套退役：选择器直取
// 固定格，格缺 → 暂无，宁缺勿假。
import { Alert, Collapse, Select, Spin, Table, Typography } from 'antd'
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
} from '../api/eval'
import BarChart from './BarChart'
import type { BarItem } from './BarChart'
import ClosedEvalMovieTable, { RunFunnelSummary } from './ClosedEvalMovieTable'

const NA = '暂无'

/** 选择器档位（后端 closed_ranking 常量镜像，值变更须两侧同步）。 */
const K_OPTIONS = [10, 15, 20]
const N_OPTIONS = [1, 2, 3]
const THETA_PAIRS: [number, number][] = [
  [0.2, 0.5],
  [0.2, 0.8],
  [0.5, 0.8],
]

/** 报告页选择器状态（缺省 = 记录行口径：K=10、(θ1,θ2)=(0.2,0.8)、N=3）。 */
interface ReportParams {
  k: number
  theta1: number
  theta2: number
  n: number
}

/** 产物下载三条（后端 files 端点白名单的子集）。 */
const DOWNLOADS: EvalFileName[] = ['report.md', 'metrics.csv', 'raw_results.json']

/** 覆盖率分桶（末桶右闭、其余右开）：label 即桶名，直接做 BarChart 行标签。 */
const COVERAGE_BUCKETS = [
  { label: '[0,0.2)', lo: 0, hi: 0.2 },
  { label: '[0.2,0.4)', lo: 0.2, hi: 0.4 },
  { label: '[0.4,0.6)', lo: 0.4, hi: 0.6 },
  { label: '[0.6,0.8)', lo: 0.6, hi: 0.8 },
  { label: '[0.8,1.0]', lo: 0.8, hi: 1 },
]

/** 指标数值 4 位小数截尾（显示优化 2026-12-02：长浮点不再全精度上屏；
 * 尾零保留原短形——0.52 不变 0.5200）。 */
function fmtMetric(v: number): string {
  return String(Number(v.toFixed(4)))
}

/** null/undefined → 「暂无」（None≠0；**undefined 容错**——口径演进窗口
 * 下旧形状报告缺新键（如口径统一前的 n_grid 无 r），降级为「暂无」不崩树：
 * 147.3 白屏根因 2026-12-02，undefined 进 fmtMetric 的 toFixed 抛 TypeError
 * 会卸载整棵 React 树）。 */
function na(v: number | null | undefined): string {
  return v == null ? NA : fmtMetric(v)
}

/** 字符串版的 null 口径（calibre 可空字段用）。 */
function naText(v: string | null): string {
  return v ?? NA
}

/** 指标 ±CI 渲染：值 null/undefined → 暂无；CI 缺失（null/undefined）只出
 * 值；统一 `0.42 ± [0.31, 0.53]`（数值 4 位截尾）。 */
function ciText(v: number | null | undefined,
                ci: [number, number] | null | undefined): string {
  if (v == null) return NA
  return ci == null
    ? fmtMetric(v)
    : `${fmtMetric(v)} ± [${fmtMetric(ci[0])}, ${fmtMetric(ci[1])}]`
}

/** 覆盖率值 → 5 桶计数（末桶右闭）。 */
function coverageBars(values: number[]): BarItem[] {
  return COVERAGE_BUCKETS.map((bucket, i) => {
    const last = i === COVERAGE_BUCKETS.length - 1
    return {
      label: bucket.label,
      value: values.filter((v) => v >= bucket.lo && (last ? v <= bucket.hi : v < bucket.hi))
        .length,
    }
  })
}

// ---------- 固定格查找（选择器直取；格缺 → null → 暂无，无回退） ----------

function gridCell(rows: GridRow[] | undefined, theta: number, k: number): GridRow | null {
  return rows?.find((r) => r.theta === theta && r.k === k) ?? null
}

function nCell(rows: NGridRow[] | undefined, k: number, n: number): NGridRow | null {
  return rows?.find((r) => r.k === k && r.n === n) ?? null
}

function gradedCell(rows: GradedNdcgRow[] | undefined, lo: number, hi: number,
                    k: number): GradedNdcgRow | null {
  return rows?.find((r) => r.lo === lo && r.hi === hi && r.k === k) ?? null
}

/** 旧 schema 容错取值：行存在但键缺失/旧形态 → null（None≠0）。 */
function num(v: number | null | undefined): number | null {
  return typeof v === 'number' ? v : null
}

/** 先验节（旧 schema 的 prior 是裸数组 → 视为无节，先验行五列「暂无」）。 */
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

/** 整体漏斗块：θ/K/N 无关——挂载无参自拉一次（选择器切换不重拉）；404/
 * 失败 → 「暂无」（RunFunnelSummary 的 absent 口径）；在途 Spin。 */
function OverallFunnel({ runId }: { runId: string }): JSX.Element {
  const [rows, setRows] = useState<MovieSummaryRow[] | null>(null)
  const [loaded, setLoaded] = useState(false)
  useEffect(() => {
    let cancelled = false
    getRunMovies(runId)
      .then((payload) => {
        if (!cancelled) setRows(payload.rows)
      })
      .catch(() => {
        // 404（运行中/产物缺失）与其他失败同口径：漏斗「暂无」不崩
      })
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

/** θ×K 网格列（纯集合指标——nDCG 迁独立节；null 一律「暂无」）。 */
const gridColumns: TableProps<GridRow>['columns'] = [
  { title: 'θ', dataIndex: 'theta' },
  { title: 'K', dataIndex: 'k' },
  { title: 'n', dataIndex: 'n_valid' },
  { title: 'P（±CI）', key: 'precision', render: (_, r) => ciText(r.precision, r.precision_ci) },
  { title: 'R（±CI）', key: 'recall', render: (_, r) => ciText(r.recall, r.recall_ci) },
  { title: '随机 P', key: 'precision_random', render: (_, r) => na(r.precision_random) },
  { title: '随机 R', key: 'recall_random', render: (_, r) => na(r.recall_random) },
]

/** N×K 网格列（口径统一 2026-12-02：与 θ×K 网格同形——P/R 双列，
 * relevant set = 名次窗；R固k/R真值窗双列已统一为单 R）。 */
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
  { title: 'tt', dataIndex: 'tt' },
  { title: 'Spearman', dataIndex: 'spearman', render: na },
]

const failedColumns: TableProps<{ tt: string; error: string }>['columns'] = [
  { title: 'tt', dataIndex: 'tt' },
  { title: '错误', dataIndex: 'error' },
]

/** 基线对照行（三行同列形：系统/先验/随机 × 五指标）。 */
interface BaselineRow {
  name: string
  p: number | null
  r: number | null
  pN: number | null
  rN: number | null
  ndcg: number | null
}

export default function ClosedEvalReport({
  report,
  runId,
}: {
  report: ClosedEvalReportData
  runId: string
}) {
  // 选择器状态（缺省 = 记录行口径；切换零请求——全组合已预计算进 report）
  const [params, setParams] = useState<ReportParams>({
    k: 10, theta1: 0.2, theta2: 0.8, n: 3,
  })
  const { k, theta1, theta2, n } = params
  const grid = report.grid
  const nGrid = report.n_grid
  const graded = report.ndcg?.graded
  const continuous = report.ndcg?.continuous
  const prior = priorSection(report)

  // ① 基线对照三行：系统（grid/n_grid/ndcg 各节）/ 先验（baselines.prior
  // 三节）/ 随机（节内 *_random 键——旧契约「随机只出 P/R」退役）
  const baselineRows: BaselineRow[] = [
    {
      name: '系统',
      p: num(gridCell(grid, theta1, k)?.precision),
      r: num(gridCell(grid, theta2, k)?.recall),
      pN: num(nCell(nGrid, k, n)?.p),
      rN: num(nCell(nGrid, k, n)?.r),
      ndcg: num(gradedCell(graded, theta1, theta2, k)?.ndcg),
    },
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
    { title: '口径', dataIndex: 'name' },
    { title: `P@${k}(θ${theta1})`, dataIndex: 'p', render: na },
    { title: `R@${k}(θ${theta2})`, dataIndex: 'r', render: na },
    { title: `P@${k}(N=${n})`, dataIndex: 'pN', render: na },
    { title: `R@${k}(N=${n})`, dataIndex: 'rN', render: na },
    { title: `nDCG@${k}三档(${theta1},${theta2})`, dataIndex: 'ndcg', render: na },
  ]

  // nDCG 三档表跟 θ 对选择器（连续表恒显全部 K 行）
  const gradedRows = (graded ?? []).filter(
    (r) => r.lo === theta1 && r.hi === theta2)

  const coverageStats = `min ${na(report.coverage.min)} · 中位 ${na(report.coverage.median)} · max ${na(report.coverage.max)}`
  const calibre = report.calibre

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {report.banner !== null && <Alert type="warning" showIcon message={report.banner} />}
      {report.warning !== null && <Alert type="warning" showIcon message={report.warning} />}

      {/* 选择器：K / θ 对 / N（全组合预计算，切换零请求） */}
      <div
        data-testid="report-params"
        style={{ display: 'flex', gap: 8, alignItems: 'center' }}
      >
        <Typography.Text type="secondary">指标口径：</Typography.Text>
        <Select
          data-testid="param-k-select"
          aria-label="K 档"
          style={{ width: 80 }}
          value={k}
          options={K_OPTIONS.map((v) => ({ value: v, label: String(v) }))}
          virtual={false}
          onChange={(v) => setParams((p) => ({ ...p, k: v }))}
        />
        <Select
          data-testid="param-theta-pair-select"
          aria-label="θ 对"
          style={{ width: 130 }}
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
          style={{ width: 80 }}
          value={n}
          options={N_OPTIONS.map((v) => ({ value: v, label: String(v) }))}
          virtual={false}
          onChange={(v) => setParams((p) => ({ ...p, n: v }))}
        />
      </div>

      <div data-testid="baseline-section">
        <Typography.Title level={5}>基线对照</Typography.Title>
        <Table<BaselineRow>
          rowKey="name"
          columns={baselineColumns}
          dataSource={baselineRows}
          pagination={false}
          size="small"
        />
      </div>

      <div data-testid="funnel-section">
        <OverallFunnel runId={runId} />
      </div>

      <div data-testid="grid-section">
        <Typography.Title level={5}>θ×K 网格</Typography.Title>
        <Table<GridRow>
          rowKey={(r) => `${r.theta}-${r.k}`}
          columns={gridColumns}
          dataSource={grid}
          pagination={false}
          size="small"
        />
      </div>

      <div data-testid="n-grid-section">
        <Typography.Title level={5}>N×K 网格</Typography.Title>
        <Table<NGridRow>
          rowKey={(r) => `${r.k}-${r.n}`}
          columns={nGridColumns}
          dataSource={nGrid ?? []}
          pagination={false}
          size="small"
        />
        <Typography.Text type="secondary">
          R = 交集/实际窗大小（真值数量，稠密 gt 下 = 交集/(N·K)）。
          (K=20, N=3) 真值窗 = top-60/83（宇宙 72%），解释力弱；论文引用
          口径建议 N≤2。
        </Typography.Text>
      </div>

      <div data-testid="ndcg-section">
        <Typography.Title level={5}>nDCG（连续增益）</Typography.Title>
        <Table<NdcgRow>
          rowKey={(r) => `cont-${r.k}`}
          columns={ndcgContColumns}
          dataSource={continuous ?? []}
          pagination={false}
          size="small"
        />
        <Typography.Title level={5}>nDCG（三档分级）</Typography.Title>
        <Table<GradedNdcgRow>
          rowKey={(r) => `graded-${r.lo}-${r.hi}-${r.k}`}
          columns={ndcgGradedColumns}
          dataSource={gradedRows}
          pagination={false}
          size="small"
        />
      </div>

      <div data-testid="coverage-section">
        <Typography.Title level={5}>覆盖分布</Typography.Title>
        <BarChart items={coverageBars(report.coverage.values)} />
        <Typography.Text type="secondary">{coverageStats}</Typography.Text>
      </div>

      <div data-testid="spearman-section">
        <Typography.Title level={5}>Spearman 相关性</Typography.Title>
        <Typography.Text>{`宏 ${na(report.spearman.macro)}`}</Typography.Text>
        <Collapse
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

      <div data-testid="movie-section">
        <Typography.Title level={5}>单片明细</Typography.Title>
        {/* showOverallFunnel=false：本页节②已有独立整体漏斗（OverallFunnel
            自拉）——关闭 movie table 内置块防同页双渲染/双份 movies 载荷 */}
        <ClosedEvalMovieTable
          runId={runId}
          params={params}
          showOverallFunnel={false}
        />
      </div>

      {report.failed_movies.length > 0 && (
        <div data-testid="failed-section">
          <Typography.Title level={5}>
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
      )}

      <div data-testid="downloads-section">
        <Typography.Title level={5}>产物下载</Typography.Title>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 4, alignItems: 'flex-start' }}>
          {DOWNLOADS.map((name) => (
            <a key={name} href={fileUrl(runId, name)} download>
              {name}
            </a>
          ))}
        </div>
      </div>

      <Alert
        type="info"
        showIcon
        message="银标准口径"
        description={
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span>{report.note}</span>
            <Typography.Text type="secondary" style={{ fontSize: 12 }} data-testid="calibre">
              {`模型 ${calibre.llm_model} · 向量 ${calibre.embedding_model} · prompt ${naText(calibre.prompt_version)} · 词库 ${naText(calibre.library_version)} · 数据集 ${naText(calibre.dataset_id)} · GT ${naText(calibre.gt_sha8)}`}
            </Typography.Text>
          </div>
        }
      />
    </div>
  )
}
