// 场景报告视图测试（scene-closed-eval Phase 4c，spec §6.3）：手造 schema 3
// report 夹具（与后端 assemble_scene_report 同形）驱动——① 四 KPI 直取
// grid (θ0.8, K2) 主格、θ/K 切换跟动、θ1.0 无有效场景格全「暂无」（None≠0）；
// ② 样本核算五数上屏（含成功/失败/失败片场景副行）；③ 基线对照三行
// （系统 ±CI / 随机 nDCG·HitRate 暂无 / 先验）；④ 双宏对照（场景直平均 vs
// 片内均值→跨片均值）；⑤ 诊断表真实现 + listRunScenes mock：行渲染
// （状态四态）、按影片筛选、θ 切换重拉；⑥ 详情抽屉：点击行 →
// getRunSceneDetail 被调 → 时间区间/描述、Top 2 表（排名/标签/Sf/GT 分/
// 命中/证据六列——证据逐条 scene_id 与时间区间，空数组暂无）、漏检表
// （丢失环节列）、场景过滤 trace 透传。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ClosedEvalSceneReport from './ClosedEvalSceneReport'
import {
  getRunSceneDetail,
  listRunScenes,
  type SceneDetailPayload,
  type SceneGridRow,
  type SceneReport,
  type SceneSummaryPayload,
  type SceneSummaryRow,
} from '../api/eval'

vi.mock('../api/eval', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/eval')>()
  return { ...actual, listRunScenes: vi.fn(), getRunSceneDetail: vi.fn() }
})
const mockedListRunScenes = vi.mocked(listRunScenes)
const mockedGetRunSceneDetail = vi.mocked(getRunSceneDetail)

const RUN_ID = 'run-20261220-000000-sc01'

/** 网格行构造器（缺省全 null——None≠0 形态，显式给值的键覆盖）。 */
function G(over: Partial<SceneGridRow> & { theta: number; k: number }): SceneGridRow {
  return {
    n_valid: 0,
    precision: null,
    recall: null,
    ndcg: null,
    hit_rate: null,
    precision_ci: null,
    recall_ci: null,
    ndcg_ci: null,
    hit_rate_ci: null,
    precision_random: null,
    recall_random: null,
    ...over,
  }
}

/** schema 3 夹具：θ×K 全网格 6 行（θ 外 k 内）+ 双宏 + 双基线 + 核算 +
 * 失败清单/口径；数值互异供行级断言与选择器切换区分。主格 (0.8, 2) 带值
 * 与 CI；θ1.0 两行无有效场景 → 四指标全 null（None≠0）。 */
const SCENE_REPORT: SceneReport = {
  schema: 3,
  evaluation_scope: 'scene',
  banner: null,
  warning: '失败率 33%（1/3）超过 10%：成功样本少，指标波动大，勿单独引用；失败影片见 failed_movies',
  sample_accounting: {
    movies: { total: 3, ok: 2, failed: 1 },
    scenes: { total: 7, valid: 5, invalid: 1, no_output: 1, failed_scenes: 1 },
  },
  grid: [
    G({ theta: 0.5, k: 1, n_valid: 4, precision: 0.45, recall: 0.3, ndcg: 0.55, hit_rate: 0.25,
      precision_ci: [0.3, 0.7], precision_random: 0.1, recall_random: 0.08 }),
    G({ theta: 0.5, k: 2, n_valid: 4, precision: 0.375, recall: 0.55, ndcg: 0.62, hit_rate: 0.5,
      precision_random: 0.2, recall_random: 0.15 }),
    G({ theta: 0.8, k: 1, n_valid: 3, precision: 0.6667, recall: 0.3333, ndcg: 0.71, hit_rate: 0.6,
      precision_random: 0.12, recall_random: 0.1 }),
    G({ theta: 0.8, k: 2, n_valid: 3, precision: 0.5833, recall: 0.5, ndcg: 0.75, hit_rate: 0.6667,
      precision_ci: [0.4, 0.75], recall_ci: [0.3, 0.7],
      precision_random: 0.15, recall_random: 0.12 }),
    G({ theta: 1, k: 1 }),
    G({ theta: 1, k: 2 }),
  ],
  macro_movie: { precision: 0.61, recall: 0.47, ndcg: 0.72, hit_rate: 0.65 },
  baselines: {
    // 随机行与 grid 同形：P/R=解析随机值、nDCG/HitRate 与 CI 恒 null
    random: [
      G({ theta: 0.5, k: 1, precision: 0.1, recall: 0.08, precision_random: 0.1, recall_random: 0.08 }),
      G({ theta: 0.5, k: 2, precision: 0.2, recall: 0.15, precision_random: 0.2, recall_random: 0.15 }),
      G({ theta: 0.8, k: 1, precision: 0.12, recall: 0.1, precision_random: 0.12, recall_random: 0.1 }),
      G({ theta: 0.8, k: 2, precision: 0.15, recall: 0.12, precision_random: 0.15, recall_random: 0.12 }),
      G({ theta: 1, k: 1 }),
      G({ theta: 1, k: 2 }),
    ],
    // 先验行与系统同管线计分（randoms 只依赖 relevance → 与系统行同值）
    prior: [
      G({ theta: 0.5, k: 1, n_valid: 4, precision: 0.4, recall: 0.2, ndcg: 0.4, hit_rate: 0.25,
        precision_random: 0.1, recall_random: 0.08 }),
      G({ theta: 0.5, k: 2, n_valid: 4, precision: 0.35, recall: 0.45, ndcg: 0.5, hit_rate: 0.5,
        precision_random: 0.2, recall_random: 0.15 }),
      G({ theta: 0.8, k: 1, n_valid: 3, precision: 0.5, recall: 0.25, ndcg: 0.55, hit_rate: 0.5,
        precision_random: 0.12, recall_random: 0.1 }),
      G({ theta: 0.8, k: 2, n_valid: 3, precision: 0.45, recall: 0.42, ndcg: 0.6, hit_rate: 0.55,
        precision_random: 0.15, recall_random: 0.12 }),
      G({ theta: 1, k: 1 }),
      G({ theta: 1, k: 2 }),
    ],
  },
  failed_movies: [{ tt: 'tt0000003', error: 'LLM 超时' }],
  calibre: {
    llm_model: 'qwen3.8-27b',
    embedding_model: 'bge-m3',
    prompt_version: 'closed-v1',
    input_modality: 'plot_dialogue',
    library_version: 'v3',
    dataset_id: 'movie-scenes-88',
    gt_sha8: 'abcd1234',
  },
  note: 'genome relevance 是模型输出非人工标注（银标准警示）',
}

/** 诊断表夹具行（5 行覆盖状态四态：正常 ×2 / 无产出（测出 0 分）/
 * 无效（θ 下无相关，指标 None）/ 所属影片失败）。 */
const SCENE_ROWS: SceneSummaryRow[] = [
  { tt: 'tt0000001', title: '影片一', scene_id: 'scene_001', ok: true,
    n_produced: 2, n_relevant: 2, p_at_k: 1.0, r_at_k: 1.0, ndcg_at_k: 1.0,
    hit_at_k: true, elapsed_ms: 1000 },
  { tt: 'tt0000001', title: '影片一', scene_id: 'scene_002', ok: true,
    n_produced: 2, n_relevant: 1, p_at_k: 0.5, r_at_k: 1.0, ndcg_at_k: 0.75,
    hit_at_k: true, elapsed_ms: 1100 },
  { tt: 'tt0000002', title: '影片二', scene_id: 'scene_001', ok: true,
    n_produced: 0, n_relevant: 1, p_at_k: 0, r_at_k: 0, ndcg_at_k: 0,
    hit_at_k: false, elapsed_ms: 900 },
  { tt: 'tt0000002', title: '影片二', scene_id: 'scene_003', ok: true,
    n_produced: 2, n_relevant: 0, p_at_k: null, r_at_k: null, ndcg_at_k: null,
    hit_at_k: null, elapsed_ms: 800 },
  { tt: 'tt0000003', title: '影片三', scene_id: 'scene_001', ok: false,
    n_produced: 0, n_relevant: 2, p_at_k: null, r_at_k: null, ndcg_at_k: null,
    hit_at_k: null, elapsed_ms: null },
]

const SCENE_SUMMARY: SceneSummaryPayload = { theta: 0.8, k: 2, rows: SCENE_ROWS }

/** 场景明细夹具（抽屉载荷）：scene 元信息齐全、Top 2 一中一占坑、漏检
 * 两条（未召回 / 排序 K 外两环节）、trace 在册（含漏斗计数与两条候选）。 */
const SCENE_DETAIL: SceneDetailPayload = {
  tt: 'tt0000001',
  title: '影片一',
  ok: true,
  error: null,
  elapsed_ms: 1000,
  theta: 0.8,
  k: 2,
  scene: { scene_id: 'scene_001', start_ms: 60000, end_ms: 120000, description: '主角在雨夜天台对峙' },
  top: [
    { rank: 1, tag_id: 't1', tag_name: '雨夜', sf: 0.92, gt_score: 1.0, hit: true,
      evidence: [{ scene_id: 'scene_001', start_ms: 60000, end_ms: 120000,
                   description: '主角在雨夜天台对峙' }] },
    { rank: 2, tag_id: 't9', tag_name: null, sf: 0.81, gt_score: null, hit: false, evidence: [] },
  ],
  misses: [
    { tag_id: 't2', tag_name: '追车', gt_score: 0.8, lost_at: 'unrecalled' },
    { tag_id: 't3', tag_name: '对峙', gt_score: 0.85, lost_at: 'kept_below_k' },
  ],
  out_of_space: [{ tag_id: 't7', tag_name: '歌舞', sf: 0.6 }],
  trace: {
    counts: {
      n_recall: 6, n_mentioned: 4, n_kept: 2, n_gate: 1, n_unmountable: 1,
      n_m_cap: 0, n_fabricated: 0, n_batches: 2, parse_retries: 0, max_tags: 10,
    },
    candidates: [
      { tag_id: 't1', tag_name: '雨夜', dir_id: 'd1', dir_path: '情节/氛围', recall: 0.9, batch: 1,
        target_type: 'scene', target_id: 'scene_001', outcome: 'kept', applicability: 0.8, sf: 0.92 },
      { tag_id: 't2', tag_name: '追车', dir_id: 'd1', dir_path: null, recall: 0.4, batch: 2,
        target_type: 'scene', target_id: 'scene_001', outcome: 'gate', applicability: null, sf: null },
    ],
  },
}

/** 选择器弹层缓存（jsdom 无过渡动画 → antd 弹层选定后常驻不卸载；同一
 * 渲染树内按 testid 绑定，测试间清空）。θ/K 两弹层都带 option「1」——
 * 全局 getByTitle 会在第二个弹层挂载后撞重复，必须按弹层作用域点选。 */
const POPUPS = new Map<string, HTMLElement>()

function popupFor(testid: string): HTMLElement {
  const cached = POPUPS.get(testid)
  if (cached !== undefined && cached.isConnected) return cached
  const before = new Set(document.querySelectorAll('.ant-select-dropdown'))
  fireEvent.mouseDown(screen.getByTestId(testid))
  const fresh = Array.from(document.querySelectorAll('.ant-select-dropdown')).find(
    (el) => !before.has(el),
  )
  expect(fresh).not.toBeNull()
  POPUPS.set(testid, fresh as HTMLElement)
  return fresh as HTMLElement
}

/** 打开选择器并点选 option（弹层作用域内按 title 定位）。 */
function selectOption(testid: string, option: string) {
  const popup = popupFor(testid)
  const target = [...popup.querySelectorAll('[title]')].find(
    (el) => el.getAttribute('title') === option,
  )
  expect(target).not.toBeUndefined()
  fireEvent.click(target as Element)
}

/** 主表数据行（data-row-key 复合键 tt:scene_id，排除 antd 测量行）。 */
function dataRows(section: HTMLElement): Element[] {
  return Array.from(section.querySelectorAll('tbody tr[data-row-key]'))
}

function rowByKey(section: HTMLElement, key: string): HTMLElement {
  const row = section.querySelector(`tr[data-row-key="${key}"]`)
  expect(row).not.toBeNull()
  return row as HTMLElement
}

describe('ClosedEvalSceneReport 场景报告视图（schema 3）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    POPUPS.clear()
    mockedListRunScenes.mockResolvedValue(SCENE_SUMMARY)
    mockedGetRunSceneDetail.mockResolvedValue(SCENE_DETAIL)
  })

  it('四 KPI 直取 grid 主格 (θ0.8, K2)；样本核算五数上屏；warning banner', () => {
    render(<ClosedEvalSceneReport report={SCENE_REPORT} runId={RUN_ID} />)

    const kpi = screen.getByTestId('scene-kpi')
    expect(within(kpi).getByText('P@2(θ0.8)')).toBeInTheDocument()
    expect(within(kpi).getByText('0.5833')).toBeInTheDocument()
    expect(within(kpi).getByText('R@2(θ0.8)')).toBeInTheDocument()
    expect(within(kpi).getByText('0.5')).toBeInTheDocument()
    expect(within(kpi).getByText('nDCG@2')).toBeInTheDocument()
    expect(within(kpi).getByText('0.75')).toBeInTheDocument()
    expect(within(kpi).getByText('HitRate@2')).toBeInTheDocument()
    expect(within(kpi).getByText('0.6667')).toBeInTheDocument()

    const acc = screen.getByTestId('scene-accounting')
    expect(within(acc).getByTestId('acc-movies')).toHaveTextContent('3')
    expect(within(acc).getByTestId('acc-scenes')).toHaveTextContent('7')
    expect(within(acc).getByTestId('acc-valid')).toHaveTextContent('5')
    expect(within(acc).getByTestId('acc-no-output')).toHaveTextContent('1')
    expect(within(acc).getByTestId('acc-invalid')).toHaveTextContent('1')
    expect(acc).toHaveTextContent('成功 2')
    expect(acc).toHaveTextContent('失败 1')
    expect(acc).toHaveTextContent('失败片场景 1')

    expect(screen.getByText(/失败率 33%/)).toBeInTheDocument()
  })

  it('θ/K 切换：KPI 与基线随 grid 行跟动；θ1.0 无有效场景 → 暂无（None≠0）', () => {
    render(<ClosedEvalSceneReport report={SCENE_REPORT} runId={RUN_ID} />)

    const kpi = screen.getByTestId('scene-kpi')
    // K 切 1：KPI 取 (0.8,1) 行（P=0.6667）
    selectOption('scene-param-k-select', '1')
    expect(within(kpi).getByText('P@1(θ0.8)')).toBeInTheDocument()
    expect(within(kpi).getByText('0.6667')).toBeInTheDocument()
    // 基线系统行随选择器跟动（(0.8,1) p=0.6667）
    const baseSec = screen.getByTestId('scene-baseline-section')
    expect(baseSec.querySelector('tr[data-row-key="系统"]')).toHaveTextContent('0.6667')

    // θ 切 0.5 + K 回 2：取 (0.5,2) 行
    selectOption('scene-param-theta-select', '0.5')
    selectOption('scene-param-k-select', '2')
    expect(within(kpi).getByText('P@2(θ0.5)')).toBeInTheDocument()
    expect(within(kpi).getByText('0.375')).toBeInTheDocument()

    // θ 切 1：该 θ 无有效场景（n_valid=0）→ 四 KPI 全「暂无」
    selectOption('scene-param-theta-select', '1')
    expect(within(kpi).getAllByText('暂无')).toHaveLength(4)
  })

  it('基线对照三行：系统 ±CI / 随机（nDCG·HitRate 无解析式 → 暂无）/ 先验', () => {
    render(<ClosedEvalSceneReport report={SCENE_REPORT} runId={RUN_ID} />)

    const baseSec = screen.getByTestId('scene-baseline-section')
    const sysRow = rowByKey(baseSec, '系统')
    expect(sysRow).toHaveTextContent('0.5833')
    expect(sysRow).toHaveTextContent('0.5 ± [0.3, 0.7]') // R@2 带 CI
    expect(sysRow).toHaveTextContent('0.75')
    expect(sysRow).toHaveTextContent('0.6667')

    const randomRow = rowByKey(baseSec, '随机')
    expect(randomRow).toHaveTextContent('0.15')
    expect(randomRow).toHaveTextContent('0.12')
    expect(within(randomRow).getAllByText('暂无')).toHaveLength(2)

    const priorRow = rowByKey(baseSec, '先验')
    expect(priorRow).toHaveTextContent('0.45')
    expect(priorRow).toHaveTextContent('0.42')
    expect(priorRow).toHaveTextContent('0.6')
    expect(priorRow).toHaveTextContent('0.55')
  })

  it('双宏对照：场景直平均（主格）vs 片内均值→跨片均值', () => {
    render(<ClosedEvalSceneReport report={SCENE_REPORT} runId={RUN_ID} />)

    const macroSec = screen.getByTestId('scene-macro-section')
    const sceneMacro = rowByKey(macroSec, '场景直平均（主口径，每场景权重相同）')
    expect(sceneMacro).toHaveTextContent('0.5833')
    expect(sceneMacro).toHaveTextContent('0.5')
    expect(sceneMacro).toHaveTextContent('0.75')
    const movieMacro = rowByKey(macroSec, '片内均值→跨片均值（观察单片场景数是否主导）')
    expect(movieMacro).toHaveTextContent('0.61')
    expect(movieMacro).toHaveTextContent('0.47')
    expect(movieMacro).toHaveTextContent('0.72')
    expect(movieMacro).toHaveTextContent('0.65')
  })

  it('诊断表：行渲染（状态四态）+ 按影片筛选 + θ 切换重拉', async () => {
    render(<ClosedEvalSceneReport report={SCENE_REPORT} runId={RUN_ID} />)

    // 行渲染（等 listRunScenes 数据到；服务端序不重排）
    expect(await screen.findByText('影片三')).toBeInTheDocument()
    const table = screen.getByTestId('scene-diagnosis-table')
    expect(dataRows(table)).toHaveLength(5)
    // 状态四态：无效 / 无产出 / 所属影片失败唯一；正常两行
    expect(within(table).getByText('无效')).toBeInTheDocument()
    expect(within(table).getByText('无产出')).toBeInTheDocument()
    expect(within(table).getByText('所属影片失败')).toBeInTheDocument()
    expect(within(table).getAllByText('正常')).toHaveLength(2)
    // Hit@2 布尔标记：命中 ● / 未命中 — / null 暂无
    expect(rowByKey(table, 'tt0000001:scene_001')).toHaveTextContent('●')
    expect(rowByKey(table, 'tt0000002:scene_001')).toHaveTextContent('—')
    expect(rowByKey(table, 'tt0000002:scene_003')).toHaveTextContent('暂无')

    // 按影片筛选：只留 tt0000001 两行
    selectOption('scene-movie-filter', '影片一（tt0000001）')
    expect(dataRows(table)).toHaveLength(2)
    expect(within(table).queryByText('影片三')).not.toBeInTheDocument()

    // θ 切换 → 诊断表随 θ 重拉（KPI 同款口径条联动）
    mockedListRunScenes.mockClear()
    selectOption('scene-param-theta-select', '0.5')
    await waitFor(() => expect(mockedListRunScenes).toHaveBeenCalledWith(RUN_ID, 0.5))
  })

  it('诊断表：listRunScenes 失败 → Alert 透出，不崩', async () => {
    mockedListRunScenes.mockRejectedValue(new Error('该 run 不是场景级评测'))
    render(<ClosedEvalSceneReport report={SCENE_REPORT} runId={RUN_ID} />)
    expect(await screen.findByText('该 run 不是场景级评测')).toBeInTheDocument()
  })

  it('详情抽屉：点击行 → getRunSceneDetail 被调 → 时间区间/描述 + Top 2 表 + 漏检表 + trace', async () => {
    render(<ClosedEvalSceneReport report={SCENE_REPORT} runId={RUN_ID} />)
    const table = await screen.findByTestId('scene-diagnosis-table')
    // 等 summary 到位再点行（复合键定位）
    await waitFor(() => expect(dataRows(table)).toHaveLength(5))
    fireEvent.click(rowByKey(table, 'tt0000001:scene_001'))

    await waitFor(() =>
      expect(mockedGetRunSceneDetail).toHaveBeenCalledWith(RUN_ID, 'tt0000001', 'scene_001'))

    // 抽屉保持打开状态断言（antd v6 关闭态冻结坑——不开合抽屉）
    const meta = await screen.findByTestId('scene-detail-meta')
    expect(meta).toHaveTextContent('主角在雨夜天台对峙')
    expect(meta).toHaveTextContent('01:00 - 02:00')

    // Top 2 表：表头六列 + 行值（排名/标签/Sf/GT 分/命中/证据）
    const top = screen.getByTestId('scene-detail-top')
    const topHead = top.querySelector('thead')
    expect(topHead).toHaveTextContent('排名')
    expect(topHead).toHaveTextContent('标签')
    expect(topHead).toHaveTextContent('Sf')
    expect(topHead).toHaveTextContent('GT 分')
    expect(topHead).toHaveTextContent('命中')
    expect(topHead).toHaveTextContent('证据')
    expect(top).toHaveTextContent('雨夜')
    expect(top).toHaveTextContent('0.92')
    expect(top).toHaveTextContent('1') // gt_score 1.0 命中
    const rank1 = rowByKey(top, 't1')
    expect(rank1).toHaveTextContent('●')
    // 证据列（spec §6.5）：scene_id 与时间区间（mm:ss）逐条上屏
    expect(rank1).toHaveTextContent('scene_001')
    expect(rank1).toHaveTextContent('01:00 - 02:00')
    // 占坑不命中：gt 分 null → 暂无、命中 —、tag_name 缺省回退 tag_id；
    // 证据空数组 → 暂无（None≠0：没证据不伪造空引用，GT 分 + 证据两处）
    const rank2 = rowByKey(top, 't9')
    expect(rank2).toHaveTextContent('t9')
    expect(rank2).toHaveTextContent('0.81')
    expect(within(rank2).getAllByText('暂无')).toHaveLength(2)
    expect(rank2).toHaveTextContent('—')

    // 漏检表：丢失环节列 + 中文映射（未召回 / 排序 K 外）
    const misses = screen.getByTestId('scene-detail-misses')
    const missHead = misses.querySelector('thead')
    expect(missHead).toHaveTextContent('丢失环节')
    expect(rowByKey(misses, 't2')).toHaveTextContent('未召回')
    expect(rowByKey(misses, 't3')).toHaveTextContent('排序 K 外')

    // 空间外（不计分只列名）
    expect(screen.getByTestId('scene-detail-out-of-space')).toHaveTextContent('歌舞')

    // trace 透传：漏斗条 + 候选踪迹（结局中文映射）
    const trace = screen.getByTestId('scene-detail-trace')
    expect(trace).toHaveTextContent('召回')
    expect(trace).toHaveTextContent('门控丢弃')
    expect(trace).toHaveTextContent('情节/氛围')
  })

  it('详情抽屉：trace 缺失 → 暂无说明块；明细拉取失败 → Alert', async () => {
    // 两次点击按入队序消费：scene_001 → trace null 明细；scene_002 → 拉取失败
    mockedGetRunSceneDetail
      .mockResolvedValueOnce({ ...SCENE_DETAIL, trace: null })
      .mockRejectedValueOnce(new Error('场景不在该 run 明细中'))
    render(<ClosedEvalSceneReport report={SCENE_REPORT} runId={RUN_ID} />)
    const table = await screen.findByTestId('scene-diagnosis-table')
    await waitFor(() => expect(dataRows(table)).toHaveLength(5))
    fireEvent.click(rowByKey(table, 'tt0000001:scene_001'))
    expect(await screen.findByTestId('scene-detail-trace-absent')).toBeInTheDocument()
    fireEvent.click(rowByKey(table, 'tt0000001:scene_002'))
    expect(await screen.findByText('场景不在该 run 明细中')).toBeInTheDocument()
  })

  it('失败影片 / 产物下载 / 银标准口径保留', () => {
    render(<ClosedEvalSceneReport report={SCENE_REPORT} runId={RUN_ID} />)

    expect(screen.getByTestId('scene-failed-section')).toHaveTextContent('tt0000003')
    expect(screen.getByTestId('scene-failed-section')).toHaveTextContent('LLM 超时')
    expect(screen.getByRole('link', { name: 'metrics.csv' })).toHaveAttribute(
      'href',
      `/api/v1/eval/closed/runs/${RUN_ID}/files/metrics.csv`,
    )
    expect(
      screen.getByText('genome relevance 是模型输出非人工标注（银标准警示）'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('scene-calibre')).toHaveTextContent('qwen3.8-27b')
  })
})
