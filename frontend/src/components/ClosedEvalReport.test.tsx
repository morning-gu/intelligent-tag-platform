// 闭环评测报告视图测试（报告重设计 2026-12-01，schema v2 八节）：以与后端
// report.json 组装结构同形的夹具驱动——① 基线对照（系统/先验/随机 × 五指标，
// 全跟选择器；随机行五列全出含 nDCG_random）② 整体漏斗（RunFunnelSummary
// 真实实现 + getRunMovies mock 自拉；θ 无关不随选择器重拉；失败 → 「暂无」）
// ③ θ×K 网格（P/R±CI、全 null 行「暂无」）④ N×K 网格（P/R固k/R真值窗±CI
// + 角格解释力脚注）⑤ nDCG 节（连续恒显 + 三档跟 θ 对选择器）⑥ 覆盖分布
// ⑦ Spearman ⑧ 单片明细（movie-table stub，params props 透传）+ 失败影片/
// 下载/银标准口径保留。选择器（K/θ对/N）驱动 1/4/5/8 节取值。旧 schema
// 夹具（无 schema/n_grid/ndcg 键、baselines.prior 为旧数组形态）→ 新节一律
// 「暂无」不崩（None≠0 + 键缺失容错）。
// 整库直选报告（closed-direct-select 2026-12-20）：report.strategy === 'direct'
// 时报告顶部（banner / warning 之后）显示与 report.md 同文的报告说明，整体漏斗
// 区块换成一句说明、不再为漏斗拉取逐片摘要，单片明细表收到 direct；没有
// strategy 键的报告（多腿打分 run 与旧报告）不显示说明、漏斗照常、direct 为 false。
// scene-closed-eval Phase 4c 追加：evaluation_scope 分发——scene 报告 → mount
// 视图组件（stub）；character-closed-eval Task 8 扩三形：character 报告 →
// 同一视图组件（scope='character'）；缺省/老 run → 内容级渲染不变。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ClosedEvalReport from './ClosedEvalReport'
import {
  fileUrl,
  getRunMovies,
  type ClosedEvalReport as ClosedEvalReportData,
  type MovieSummaryRow,
} from '../api/eval'
import { DIRECT_RUN_REPORT_NOTE } from '../shared/labels'

vi.mock('../api/eval', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/eval')>()
  return { ...actual, getRunMovies: vi.fn() }
})
const mockedGetRunMovies = vi.mocked(getRunMovies)

// 场景/角色报告组件桩：分发用例只验证「进没进 mount 视图分支」（scope 透传），
// 视图细节在 ClosedEvalSceneReport.test.tsx 全量覆盖
vi.mock('./ClosedEvalSceneReport', () => ({
  default: vi.fn(() => <div data-testid="scene-report" />),
}))
// eslint-disable-next-line import/first -- vi.mock 提升后取 mock 引用
import ClosedEvalUnitReport from './ClosedEvalSceneReport'
const mockedUnitReport = vi.mocked(ClosedEvalUnitReport)

// movie-table 桩：default 顶替（真实组件经 api mock 拉数），RunFunnelSummary
// 用真实实现（纯派生组件，零请求——整体漏斗节直接消费）
vi.mock('./ClosedEvalMovieTable', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./ClosedEvalMovieTable')>()
  return { ...actual, default: vi.fn(() => <div data-testid="movie-table" />) }
})
// eslint-disable-next-line import/first -- vi.mock 提升后取 mock 引用
import ClosedEvalMovieTable from './ClosedEvalMovieTable'
const mockedMovieTable = vi.mocked(ClosedEvalMovieTable)

/** 夹具一（schema v2 齐全）：θ×K 9 格 + n_grid 9 格 + nDCG 连续 3 行 +
 * 分级 3 组合 × 3K + 先验三节；数值互异供行级断言与选择器切换区分。 */
const REPORT: ClosedEvalReportData = {
  schema: 2,
  banner: '部分运行口径：取消收尾，仅含已完成影片',
  warning: '样本量偏小，指标波动较大',
  sample_accounting: { total: 131, ok: 129, failed: 2, invalid: 0, no_gt: 0 },
  grid: [
    { theta: 0.2, k: 10, n_valid: 129, precision: 0.41, recall: 0.29,
      precision_ci: [0.33, 0.49], recall_ci: null,
      precision_random: 0.02, recall_random: 0.05 },
    { theta: 0.2, k: 15, n_valid: 129, precision: 0.48, recall: 0.29,
      precision_ci: null, recall_ci: null,
      precision_random: 0.02, recall_random: 0.04 },
    { theta: 0.2, k: 20, n_valid: 129, precision: 0.54, recall: 0.29,
      precision_ci: null, recall_ci: null,
      precision_random: 0.02, recall_random: 0.03 },
    { theta: 0.5, k: 10, n_valid: 129, precision: 0.6, recall: 0.57,
      precision_ci: null, recall_ci: null,
      precision_random: 0.03, recall_random: 0.07 },
    { theta: 0.5, k: 15, n_valid: 129, precision: 0.68, recall: 0.59,
      precision_ci: null, recall_ci: null,
      precision_random: 0.03, recall_random: 0.06 },
    { theta: 0.5, k: 20, n_valid: 129, precision: 0.77, recall: 0.58,
      precision_ci: null, recall_ci: null,
      precision_random: 0.03, recall_random: 0.05 },
    { theta: 0.8, k: 10, n_valid: 86, precision: 0.74, recall: 0.66,
      precision_ci: null, recall_ci: [0.55, 0.77],
      precision_random: 0.01, recall_random: 0.12 },
    { theta: 0.8, k: 15, n_valid: 86, precision: 0.83, recall: 0.66,
      precision_ci: null, recall_ci: null,
      precision_random: 0.01, recall_random: 0.08 },
    { theta: 0.8, k: 20, n_valid: 86, precision: 0.92, recall: 0.69,
      precision_ci: null, recall_ci: null,
      precision_random: 0.01, recall_random: 0.06 },
  ],
  n_grid: [
    { k: 10, n: 1, n_valid: 129, p: 0.41, p_ci: null, r: 0.39, r_ci: null,
      hits: 517, p_random: 0.12, r_random: 0.12 },
    { k: 10, n: 2, n_valid: 129, p: 0.6, p_ci: null, r: 0.29, r_ci: null,
      hits: 758, p_random: 0.24, r_random: 0.12 },
    { k: 10, n: 3, n_valid: 129, p: 0.71, p_ci: [0.63, 0.79], r: 0.23,
      r_ci: null, hits: 899, p_random: 0.36, r_random: 0.12 },
    { k: 15, n: 3, n_valid: 129, p: 0.81, p_ci: null, r: 0.24, r_ci: null,
      hits: 1400, p_random: 0.54, r_random: 0.18 },
    { k: 20, n: 3, n_valid: 129, p: 0.9, p_ci: null, r: 0.23, r_ci: null,
      hits: 1801, p_random: 0.72, r_random: 0.24 },
  ],
  ndcg: {
    continuous: [
      { k: 10, n_valid: 131, ndcg: 0.646, ndcg_ci: [0.55, 0.72],
        ndcg_random: 0.5 },
      { k: 15, n_valid: 129, ndcg: 0.642, ndcg_ci: null, ndcg_random: 0.5 },
      { k: 20, n_valid: 129, ndcg: 0.61, ndcg_ci: null, ndcg_random: 0.5 },
    ],
    graded: [
      { lo: 0.2, hi: 0.5, k: 10, n_valid: 129, ndcg: 0.66, ndcg_ci: null,
        ndcg_random: 0.52 },
      { lo: 0.2, hi: 0.5, k: 15, n_valid: 129, ndcg: 0.67, ndcg_ci: null,
        ndcg_random: 0.52 },
      { lo: 0.2, hi: 0.5, k: 20, n_valid: 129, ndcg: 0.65, ndcg_ci: null,
        ndcg_random: 0.52 },
      { lo: 0.2, hi: 0.8, k: 10, n_valid: 129, ndcg: 0.6596,
        ndcg_ci: [0.58, 0.74], ndcg_random: 0.55 },
      { lo: 0.2, hi: 0.8, k: 15, n_valid: 129, ndcg: 0.6601, ndcg_ci: null,
        ndcg_random: 0.55 },
      { lo: 0.2, hi: 0.8, k: 20, n_valid: 129, ndcg: 0.5949, ndcg_ci: null,
        ndcg_random: 0.55 },
      { lo: 0.5, hi: 0.8, k: 10, n_valid: 129, ndcg: 0.4857, ndcg_ci: null,
        ndcg_random: 0.4 },
      { lo: 0.5, hi: 0.8, k: 15, n_valid: 129, ndcg: 0.503, ndcg_ci: null,
        ndcg_random: 0.4 },
      { lo: 0.5, hi: 0.8, k: 20, n_valid: 129, ndcg: 0.5031, ndcg_ci: null,
        ndcg_random: 0.4 },
    ],
  },
  baselines: {
    prior: {
      grid: [
        { theta: 0.2, k: 10, n_valid: 129, precision: 0.81, recall: 0.26,
          precision_ci: null, recall_ci: null,
          precision_random: null, recall_random: null },
        { theta: 0.8, k: 10, n_valid: 86, precision: 0.85, recall: 0.72,
          precision_ci: null, recall_ci: null,
          precision_random: null, recall_random: null },
      ],
      n_grid: [
        { k: 10, n: 3, n_valid: 129, p: 0.61, p_ci: null, r: 0.2,
          r_ci: null, hits: 783, p_random: null, r_random: null },
      ],
      ndcg: {
        continuous: [],
        graded: [
          { lo: 0.2, hi: 0.8, k: 10, n_valid: 129, ndcg: 0.72, ndcg_ci: null,
            ndcg_random: null },
        ],
      },
    },
  },
  coverage: {
    min: 0.05,
    median: 0.5,
    max: 1.0,
    values: [0, 0.19, 0.2, 0.39, 0.4, 0.5, 0.79, 0.8, 1],
  },
  spearman: {
    macro: 0.42,
    per_movie: [
      { tt: 'tt0000001', spearman: 0.5 },
      { tt: 'tt0000002', spearman: null },
    ],
  },
  failed_movies: [{ tt: 'tt0000009', error: 'LLM 超时' }],
  calibre: {
    llm_model: 'qwen3.8-27b',
    embedding_model: 'bge-m3',
    prompt_version: 'closed-v1',
    input_modality: 'plot',
    library_version: 'v3',
    dataset_id: 'genome-scores',
    gt_sha8: 'abcd1234',
  },
  note: 'genome relevance 是模型输出非人工标注（银标准警示）',
}

/** 夹具二（旧 schema）：无 schema/n_grid/ndcg 键、grid 带旧 ndcg 键、
 * baselines.prior 为旧数组形态——读侧容错：新节一律「暂无」不崩。 */
const OLD_REPORT = {
  banner: null,
  sample_accounting: { total: 10, ok: 10, failed: 0, invalid: 0, no_gt: 0 },
  grid: [
    { theta: 0.2, k: 10, n_valid: 10, precision: 0.3, recall: 0.35,
      ndcg: 0.4, precision_ci: null, recall_ci: null, ndcg_ci: null,
      precision_random: 0.01, recall_random: 0.09 },
  ],
  baselines: { prior: [] },
  coverage: { min: null, median: null, max: null, values: [] },
  spearman: { macro: null, per_movie: [] },
  failed_movies: [],
  warning: null,
  calibre: {
    llm_model: 'llm-x',
    embedding_model: 'emb-x',
    prompt_version: null,
    library_version: null,
    dataset_id: null,
    gt_sha8: null,
  },
  note: 'note 原文占位',
} as unknown as ClosedEvalReportData

const RUN_ID = 'run-20261120-000000-aa00'

/** 表格数据行数（排除 antd 可能插入的 aria-hidden 测量行）。 */
function dataRows(section: HTMLElement): number {
  return Array.from(section.querySelectorAll('tbody tr')).filter(
    (tr) => tr.getAttribute('aria-hidden') !== 'true',
  ).length
}

/** 打开选择器并点选 option（antd Select 交互两步；title=option 字面量）。 */
function selectOption(testid: string, option: string) {
  fireEvent.mouseDown(screen.getByTestId(testid))
  fireEvent.click(screen.getByTitle(option))
}

/** 整体漏斗夹具行（funnel 十键非 null → 聚合出数）。 */
function funnelRows(): MovieSummaryRow[] {
  const funnel = {
    n_recall: 9, n_mentioned: 7, n_kept: 3, n_gate: 2, n_unmountable: 1,
    n_m_cap: 1, n_fabricated: 0, n_batches: 4, parse_retries: 1, max_tags: 10,
  }
  return [
    { tt: 'tt1', title: 'A', ok: true, error: null, spearman: 0.1,
      p_at_k: 0.2, r_at_k: 0.3, p_n_at_k: 0.4, r_n_at_k: 0.5,
      ndcg_at_k: 0.6, elapsed_ms: 1, n_produced: 3, n_relevant: 2,
      funnel, scene_scope: 'gt' },
  ]
}

/** 直选 / 旧报告两条用例共用的逐片摘要桩：整体漏斗聚合出数（funnel 十键非 null）。 */
const MOVIES = { theta1: 0.2, theta2: 0.8, k: 10, n: 3,
  thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3], rows: funnelRows() }

/** 基线表行定位（rowKey=name → data-row-key；避开重复文本与测量行）。 */
function baselineRow(name: string): HTMLElement {
  const row = screen.getByTestId('baseline-section')
    .querySelector(`tr[data-row-key="${name}"]`)
  expect(row).not.toBeNull()
  return row as HTMLElement
}

describe('ClosedEvalReport 报告视图（schema v2 八节）', () => {
  it('基线对照三行×五列：系统/先验/随机全指标（随机行含 nDCG_random 非暂无）', () => {
    mockedGetRunMovies.mockResolvedValue({ theta1: 0.2, theta2: 0.8, k: 10,
      n: 3, thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3],
      rows: [] })
    render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)

    // 缺省选择器（K=10、(0.2,0.8)、N=3）下的五列
    const sysRow = baselineRow('系统')
    expect(sysRow).toHaveTextContent('0.41')    // P@10(θ0.2) ← grid
    expect(sysRow).toHaveTextContent('0.66')    // R@10(θ0.8) ← grid
    expect(sysRow).toHaveTextContent('0.71')    // P@10(N=3) ← n_grid.p
    expect(sysRow).toHaveTextContent('0.23')    // R@10(N=3) ← n_grid.r（口径统一）
    expect(sysRow).toHaveTextContent('0.6596')  // nDCG 三档(0.2,0.8)@10

    const priorRow = baselineRow('先验')
    expect(priorRow).toHaveTextContent('0.81')  // 先验 grid (0.2,10)
    expect(priorRow).toHaveTextContent('0.72')  // 先验 nDCG (0.2,0.8)@10
    expect(priorRow).toHaveTextContent('0.61')  // 先验 P@10(N=3)

    const randomRow = baselineRow('随机')
    expect(randomRow).toHaveTextContent('0.02')  // grid (0.2,10) precision_random
    expect(randomRow).toHaveTextContent('0.12')  // θ2 侧 recall_random
    expect(randomRow).toHaveTextContent('0.36')  // n_grid p_random
    expect(randomRow).toHaveTextContent('0.12')  // n_grid r_random（口径统一）
    expect(randomRow).toHaveTextContent('0.55')  // 分级 ndcg_random（五列全出）

    // 列头带缺省选择器字面量（基线表作用域，避开顶部 KPI 卡同名标签）
    const baseSec = screen.getByTestId('baseline-section')
    expect(within(baseSec).getByText('P@10(θ0.2)')).toBeInTheDocument()
    expect(within(baseSec).getByText('R@10(θ0.8)')).toBeInTheDocument()
    expect(within(baseSec).getByText('P@10(N=3)')).toBeInTheDocument()
    expect(within(baseSec).getByText('R@10(N=3)')).toBeInTheDocument()
    expect(within(baseSec).getByText('nDCG@10三档(0.2,0.8)')).toBeInTheDocument()
  })

  it('选择器切换 K=15 / θ对(0.5,0.8) / N=2：基线表与 nDCG 三档随动取值', () => {
    mockedGetRunMovies.mockResolvedValue({ theta1: 0.2, theta2: 0.8, k: 10,
      n: 3, thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3],
      rows: [] })
    render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)

    selectOption('param-k-select', '15')
    selectOption('param-theta-pair-select', '(0.5,0.8)')
    selectOption('param-n-select', '2')

    const sysRow = baselineRow('系统')
    expect(sysRow).toHaveTextContent('0.68')
    expect(sysRow).toHaveTextContent('0.66')
    expect(sysRow).toHaveTextContent('0.503')
    expect(within(sysRow).getAllByText('暂无')).toHaveLength(2)

    // 切到「指标网格」页签验证 nDCG 三档表跟 θ 对
    fireEvent.click(screen.getByRole('tab', { name: /指标网格/ }))
    expect(screen.getByText('0.4857')).toBeInTheDocument()
    expect(screen.queryByText('0.6596 ± [0.58, 0.74]')).not.toBeInTheDocument()
  })

  it('整体漏斗：挂载 getRunMovies 自拉一次（无参），RunFunnelSummary 聚合出数', async () => {
    mockedGetRunMovies.mockResolvedValue({ theta1: 0.2, theta2: 0.8, k: 10,
      n: 3, thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3],
      rows: funnelRows() })
    render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)

    expect(await screen.findByTestId('run-funnel-recall')).toHaveTextContent('召回9')
    expect(mockedGetRunMovies).toHaveBeenCalledWith(RUN_ID)
    // 选择器切换不重拉（漏斗与 θ/K/N 无关）
    mockedGetRunMovies.mockClear()
    selectOption('param-k-select', '15')
    expect(mockedGetRunMovies).not.toHaveBeenCalled()
  })

  it('整体漏斗：getRunMovies 失败/404 → 「暂无」说明块，不崩', async () => {
    mockedGetRunMovies.mockRejectedValue(new Error('无单片明细'))
    render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)
    expect(await screen.findByTestId('run-funnel-absent')).toBeInTheDocument()
  })

  it('θ×K 网格：9 格 P/R±CI、CI 缺失只出值、nDCG 列退役', () => {
    mockedGetRunMovies.mockResolvedValue({ theta1: 0.2, theta2: 0.8, k: 10,
      n: 3, thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3],
      rows: [] })
    render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)
    fireEvent.click(screen.getByRole('tab', { name: /指标网格/ }))

    const grid = screen.getByTestId('grid-section')
    expect(dataRows(grid)).toBe(9)
    expect(screen.getByText('0.41 ± [0.33, 0.49]')).toBeInTheDocument()
    expect(screen.getByText('0.66 ± [0.55, 0.77]')).toBeInTheDocument()
    expect(screen.getByText('0.48')).toBeInTheDocument()
    expect(within(grid).queryByText(/nDCG/)).not.toBeInTheDocument()
  })

  it('N×K 网格：P/R固k/R真值窗 三指标列 + 角格解释力脚注', () => {
    mockedGetRunMovies.mockResolvedValue({ theta1: 0.2, theta2: 0.8, k: 10,
      n: 3, thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3],
      rows: [] })
    render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)
    fireEvent.click(screen.getByRole('tab', { name: /指标网格/ }))

    const nGrid = screen.getByTestId('n-grid-section')
    expect(dataRows(nGrid)).toBe(5)
    expect(within(nGrid).getAllByText('P（±CI）')).toHaveLength(1)
    expect(within(nGrid).getAllByText('R（±CI）')).toHaveLength(1)
    expect(within(nGrid).queryByText('R固k（±CI）')).not.toBeInTheDocument()
    expect(within(nGrid).queryByText('R真值窗（±CI）')).not.toBeInTheDocument()
    expect(screen.getByText('0.71 ± [0.63, 0.79]')).toBeInTheDocument()
    expect(screen.getByText(/top-60\/83/)).toBeInTheDocument()
  })

  it('nDCG 节：连续三行恒显 + 三档跟 θ 对选择器（缺省 (0.2,0.8) 行）', () => {
    mockedGetRunMovies.mockResolvedValue({ theta1: 0.2, theta2: 0.8, k: 10,
      n: 3, thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3],
      rows: [] })
    render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)
    fireEvent.click(screen.getByRole('tab', { name: /指标网格/ }))

    const ndcgSection = screen.getByTestId('ndcg-section')
    expect(screen.getByText('0.646 ± [0.55, 0.72]')).toBeInTheDocument()
    expect(screen.getByText('0.6596 ± [0.58, 0.74]')).toBeInTheDocument()
    selectOption('param-theta-pair-select', '(0.5,0.8)')
    expect(within(ndcgSection).getByText('0.4857')).toBeInTheDocument()
    expect(screen.queryByText('0.6596 ± [0.58, 0.74]')).not.toBeInTheDocument()
  })

  it('旧 schema 报告：新节一律「暂无」不崩（键缺失容错 + prior 旧数组形态）', () => {
    mockedGetRunMovies.mockRejectedValue(new Error('无单片明细'))
    render(<ClosedEvalReport report={OLD_REPORT} runId={RUN_ID} />)

    const sysRow = baselineRow('系统')
    expect(sysRow).toHaveTextContent('0.3')
    expect(within(sysRow).getAllByText('暂无')).toHaveLength(4)
    const priorRow = baselineRow('先验')
    expect(within(priorRow).getAllByText('暂无')).toHaveLength(5)

    fireEvent.click(screen.getByRole('tab', { name: /指标网格/ }))
    expect(dataRows(screen.getByTestId('grid-section'))).toBe(1)
    expect(screen.getByTestId('n-grid-section')
      .querySelectorAll('.ant-table-placeholder')).toHaveLength(1)
    expect(screen.getByTestId('ndcg-section')
      .querySelectorAll('.ant-table-placeholder')).toHaveLength(2)
  })

  it('指标显示 4 位小数截尾：长浮点 0.4127 上屏，全精度串不出现', () => {
    mockedGetRunMovies.mockResolvedValue({ theta1: 0.2, theta2: 0.8, k: 10,
      n: 3, thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3],
      rows: [] })
    const report: ClosedEvalReportData = {
      ...REPORT,
      n_grid: REPORT.n_grid!.map((row) =>
        row.k === 10 && row.n === 3
          ? { ...row, p: 0.41270967741935484, p_ci: [0.33, 0.49] as [number, number] }
          : row),
    }
    render(<ClosedEvalReport report={report} runId={RUN_ID} />)

    const sysRow = baselineRow('系统')
    expect(within(sysRow).getByText('0.4127')).toBeInTheDocument()
    expect(screen.queryByText(/0\.412709/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: /指标网格/ }))
    expect(screen.getByText('0.4127 ± [0.33, 0.49]')).toBeInTheDocument()
  })

  it('旧形状 n_grid（r_fixk/r_gtwin、无 r——口径统一前报告）：不崩、R 列「暂无」', () => {
    mockedGetRunMovies.mockRejectedValue(new Error('无单片明细'))
    const oldShape = {
      ...REPORT,
      n_grid: REPORT.n_grid!.map((row) => ({
        k: row.k, n: row.n, n_valid: row.n_valid,
        p: row.p, p_ci: row.p_ci, hits: row.hits, p_random: row.p_random,
        r_fixk: 0.69, r_fixk_ci: null, r_gtwin: 0.23, r_gtwin_ci: null,
        r_fixk_random: 0.36, r_gtwin_random: 0.12,
      })),
    } as unknown as ClosedEvalReportData
    render(<ClosedEvalReport report={oldShape} runId={RUN_ID} />)

    const sysRow = baselineRow('系统')
    expect(within(sysRow).getAllByText('暂无')).toHaveLength(1)
    fireEvent.click(screen.getByRole('tab', { name: /指标网格/ }))
    const nGrid = screen.getByTestId('n-grid-section')
    expect(dataRows(nGrid)).toBe(5)
    expect(screen.getByText('0.71 ± [0.63, 0.79]')).toBeInTheDocument()
    expect(within(nGrid).getAllByText('暂无')).toHaveLength(10)
  })

  it('覆盖分布 / Spearman / 失败影片 / 下载 / 银标准：口径保留', () => {
    mockedGetRunMovies.mockResolvedValue({ theta1: 0.2, theta2: 0.8, k: 10,
      n: 3, thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3],
      rows: [] })
    render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)

    expect(screen.getByText(/min 0\.05 · 中位 0\.5 · max 1/)).toBeInTheDocument()
    expect(screen.getByText('宏 0.42')).toBeInTheDocument()
    // 失败影片、产物下载与银标准口径在「异常与产物」页签
    fireEvent.click(screen.getByRole('tab', { name: /异常与产物/ }))
    expect(screen.getByText('tt0000009')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'metrics.csv' })).toHaveAttribute(
      'href', fileUrl(RUN_ID, 'metrics.csv'))
    expect(
      screen.getByText('genome relevance 是模型输出非人工标注（银标准警示）'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('calibre')).toHaveTextContent('qwen3.8-27b')
  })

  it('单片明细：movie-table 挂载并接收选择器 params props', async () => {
    mockedGetRunMovies.mockResolvedValue({ theta1: 0.2, theta2: 0.8, k: 10,
      n: 3, thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3],
      rows: [] })
    render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)
    fireEvent.click(screen.getByRole('tab', { name: '单片诊断' }))
    expect(screen.getByTestId('movie-table')).toBeInTheDocument()
    const props = mockedMovieTable.mock.calls.at(-1)![0] as Record<string, unknown>
    expect(props.runId).toBe(RUN_ID)
    expect(props.params).toEqual({ k: 10, theta1: 0.2, theta2: 0.8, n: 3 })
    expect(props.showOverallFunnel).toBe(false)
    selectOption('param-k-select', '15')
    const props2 = mockedMovieTable.mock.calls.at(-1)![0] as Record<string, unknown>
    expect((props2.params as Record<string, number>).k).toBe(15)
  })

  // ---------- 整库直选报告（closed-direct-select 2026-12-20） ----------

  it('直选报告：顶部显示说明，整体漏斗区块换成说明文字，影片明细表收到 direct', async () => {
    // 本文件的 mock 不在用例间自动清历史：直选报告不为漏斗拉逐片摘要，先清掉
    // 前序用例的调用记录再断言「未调用」
    mockedGetRunMovies.mockClear()
    mockedGetRunMovies.mockResolvedValue(MOVIES)
    render(<ClosedEvalReport report={{ ...REPORT, strategy: 'direct' }} runId={RUN_ID} />)
    expect(await screen.findByText(/nDCG 与 Spearman 两栏不反映模型给出的排序/)).toBeInTheDocument()
    expect(screen.getByTestId('report-funnel-direct')).toHaveTextContent('整库直选 run')
    // 说明整句上屏（与 report.md 同文），位置在 banner / warning 两条警示之后、
    // 指标口径条之前（报告顶部）
    const note = screen.getByText(DIRECT_RUN_REPORT_NOTE)
    const alerts = screen.getAllByRole('alert')
    expect(alerts).toHaveLength(3)
    expect(alerts[2]).toBe(note.closest('[role="alert"]'))
    expect(
      note.compareDocumentPosition(screen.getByTestId('report-params')) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    // 漏斗计数不渲染（连同「整体漏斗」标题）
    expect(screen.queryByTestId('run-funnel')).not.toBeInTheDocument()
    expect(screen.queryByText('整体漏斗')).not.toBeInTheDocument()
    // 单片明细表在「单片诊断」页签内——antd Tabs 未访问过的页签不挂载，先切过去
    fireEvent.click(screen.getByRole('tab', { name: '单片诊断' }))
    expect(mockedMovieTable.mock.calls.at(-1)![0].direct).toBe(true)
    expect(mockedGetRunMovies).not.toHaveBeenCalled()
  })

  it('旧报告没有 strategy 键：不显示说明，整体漏斗照常', async () => {
    mockedGetRunMovies.mockResolvedValue(MOVIES)
    render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)
    await waitFor(() => expect(mockedGetRunMovies).toHaveBeenCalled())
    expect(screen.queryByText(/nDCG 与 Spearman 两栏/)).not.toBeInTheDocument()
    // 整体漏斗照常：为漏斗拉取逐片摘要并聚合出数，直选说明块不出现
    expect(await screen.findByTestId('run-funnel-recall')).toHaveTextContent('召回9')
    expect(screen.queryByTestId('report-funnel-direct')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: '单片诊断' }))
    expect(mockedMovieTable.mock.calls.at(-1)![0].direct).toBe(false)
  })

  // ---------- 评测粒度分发（scene-closed-eval Phase 4c） ----------

  it('evaluation_scope 分发：scene 报告 → mount 视图（scope=scene）；老 run（缺省无键）→ 内容级渲染不变', () => {
    // 场景级 run：schema 3 报告带 evaluation_scope='scene' → 视图组件挂载、
    // 内容级基线节不出现（分发先于任何内容级字段取用）
    const { unmount } = render(
      <ClosedEvalReport report={{ ...REPORT, evaluation_scope: 'scene' }} runId={RUN_ID} />,
    )
    expect(screen.getByTestId('scene-report')).toBeInTheDocument()
    expect(screen.queryByTestId('baseline-section')).not.toBeInTheDocument()
    const props = mockedUnitReport.mock.calls.at(-1)![0] as Record<string, unknown>
    expect(props.runId).toBe(RUN_ID)
    expect(props.scope).toBe('scene')
    unmount()

    // 老 run（无 evaluation_scope 键）→ 内容级视图原样（基线系统行照常出值）
    mockedGetRunMovies.mockResolvedValue({ theta1: 0.2, theta2: 0.8, k: 10,
      n: 3, thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3], rows: [] })
    render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)
    expect(screen.queryByTestId('scene-report')).not.toBeInTheDocument()
    expect(baselineRow('系统')).toHaveTextContent('0.41')
    expect(baselineRow('系统')).toHaveTextContent('0.66')
  })

  it('evaluation_scope 分发：character 报告 → mount 视图（scope=character），内容级基线节不出现', () => {
    // 角色级 run：schema 3 同构报告带 evaluation_scope='character' → 同一视图
    // 组件挂载（scope 透传 'character'），内容级视图不渲染
    render(<ClosedEvalReport report={{ ...REPORT, evaluation_scope: 'character' }} runId={RUN_ID} />)
    expect(screen.getByTestId('scene-report')).toBeInTheDocument()
    expect(screen.queryByTestId('baseline-section')).not.toBeInTheDocument()
    const props = mockedUnitReport.mock.calls.at(-1)![0] as Record<string, unknown>
    expect(props.runId).toBe(RUN_ID)
    expect(props.scope).toBe('character')
  })
})
