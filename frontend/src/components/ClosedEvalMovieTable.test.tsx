// 闭环评测单片明细表测试（badcase 视图）：mock ../api/eval 的 getRunMovies/
// getRunMovieDetail（mock 到模块边界即隔离网络，模式同 ClosedEval.test.tsx）。
// 覆盖：服务端序渲染不重排（失败置顶 → P@K 升序 → null 垫底由服务层保证，
// 前端按数组序出）与动态表头（P@{k_p}/R@{k_r} 由 payload 档位拼字面量）、
// 耗时列 Math.round(elapsed_ms/1000) 秒、展开懒加载明细并按 tt 缓存（收起
// 再展开不重复请求）、计分清单三组对照（● 命中 / — 未命中、tag_name null
// 回退 tag_id、misses 服务端 gt 分降序）、失败片展开只渲染 error 原文不发
// 请求、null 指标一律「暂无」（None≠0 纪律）、明细 fetch 失败透出
// error.message（ApiError.message 即后端 detail 文案）；回归两条：runId 切换
// 后 A run 的在途明细不得串写成 B run 可命中的缓存（B run 展开必须重新请求）、
// 首次明细在途窗口内收起再展开不得重复请求（pending 去重）。
// 管线追踪（增补 2026-11-26）：主表漏斗列（召回→提及→产出，null 暂无，title
// 全链计数）、明细漏斗条五阶段 mini BarChart（复用 FunnelBars，门控过/挂载成
// 由分流键差出；召回 0 全 0 行兜底无 NaN）、候选踪迹表
// （结局 Select 筛选为本地受控状态、服务端召回序不重排、结局中文映射、
// null 数值暂无）、漏检表丢失环节列（中文映射、null 暂无）、trace null 的
// 老 run 说明文案（无踪迹表/漏斗条/下载）、llm-raw 下载 404 → message.error
// 透出不崩视图（fetch mock，不用原生 <a> 直链——404 会开浏览器错误页）。
// 整体漏斗块（增补 2026-11-26）：主表上方全 run 聚合（payload.rows 纯派生，
// 十键逐键加总 funnel 非 null 行 + 差式派生门控过/挂载成 + 存活率 + 覆盖
// 标注；老 run 全 null → 说明文案；失败片混入只计非 null 行；召回 0 片不进
// 存活率；切 θ 重拉聚合值不漂移）。
// 轮询驱动 refreshTick（增补 2026-11-27）：tick 变化即带当前 θ 静默重拉——
// 不清 θ/展开/明细缓存（行只增不改）、在途窗口旧表不闪、失败静默下一 tick
// 重试；undefined（终态/不轮询直开）时不重拉，行为与旧版相同。
// conf 列 null（增补 closed-run-config 2026-12）：置信度计算关闭的 run 明细
// 行 confidence 全 null → 「暂无」而非 0（设计 B 前端列渲染核对，None≠0）。
// 整库直选 run（closed-direct-select 2026-12-20）：direct 参数为真时整体漏斗块
// 与诊断抽屉「管线追踪」页签的管线漏斗条形图整块换成一句说明（抽屉里说明下
// 只留一行批次信息），不渲染漏斗计数，踪迹表照常；缺省（多腿打分 run）渲染
// 不变——由上面各条用例覆盖。
// 注意：antd Table 展开图标按钮无可访问名，查询一律走
// .ant-table-row-expand-icon（与 GenerationTasks 测试同口径）。
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ClosedEvalMovieTable from './ClosedEvalMovieTable'
import {
  getRunMovieDetail,
  getRunMovies,
  movieRawUrl,
  type FunnelCounts,
  type MetricParams,
  type MovieDetail,
  type MovieSummaryPayload,
  type MovieTrace,
} from '../api/eval'

vi.mock('../api/eval', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/eval')>()
  return {
    ...actual,
    getRunMovies: vi.fn(),
    getRunMovieDetail: vi.fn(),
  }
})

const mockedGetRunMovies = vi.mocked(getRunMovies)
const mockedGetRunMovieDetail = vi.mocked(getRunMovieDetail)

const RUN_ID = 'run-20261120-000000-aa00'

// ---------- 夹具（与后端 MovieSummaryOut / MovieDetailOut 契约同形） ----------

/** 漏斗十键夹具（与 DETAIL.trace.counts 同一对象——摘要行 funnel 与明细
 * trace 的 counts 在真实后端同源派生，测试保持同数）：5 候选五结局各一、
 * 编造 1、批次 2（重试 1）、上限 6。 */
const FUNNEL: FunnelCounts = {
  n_recall: 5,
  n_mentioned: 4,
  n_kept: 1,
  n_gate: 1,
  n_unmountable: 1,
  n_m_cap: 1,
  n_fabricated: 1,
  n_batches: 2,
  parse_retries: 1,
  max_tags: 6,
}

/** 摘要夹具：k=8 / n=2 档位（表头字面量 P@8 / R@8 / P@8(N2) / nDCG@8）。
 * 三行即服务端序：失败片置顶 → p=0.2 坏例片 → p=null 无交集片垫底。
 * funnel：失败片无 trace（trace 不落）→ null；两成功片有 trace → 计数对象
 * （无交集片单独一份，防行间串数）。 */
const SUMMARY: MovieSummaryPayload = {
  theta1: 0.2,
  theta2: 0.8,
  k: 8,
  n: 2,
  thetas: [0.2, 0.5, 0.8],
  ks: [10, 15, 20],
  ns: [1, 2, 3],
  rows: [
    {
      tt: 'tt0000003',
      title: '落榜片',
      ok: false,
      error: 'LLM 超时',
      spearman: null,
      p_at_k: null,
      r_at_k: null,
      p_n_at_k: null,
      r_n_at_k: null,
      ndcg_at_k: null,
      elapsed_ms: 1200,
      n_produced: 0,
      n_relevant: 5,
      funnel: null,
      scene_scope: null,
    },
    {
      tt: 'tt0000001',
      title: '坏例片',
      ok: true,
      error: null,
      spearman: 0.3,
      p_at_k: 0.2,
      r_at_k: 0.1,
      p_n_at_k: 0.7,
      r_n_at_k: 0.5,
      ndcg_at_k: 0.6,
      elapsed_ms: 8000,
      n_produced: 10,
      n_relevant: 10,
      funnel: FUNNEL,
      scene_scope: 'gt',
    },
    {
      tt: 'tt0000002',
      title: '无交集片',
      ok: true,
      error: null,
      spearman: null,
      p_at_k: null,
      r_at_k: null,
      p_n_at_k: null,
      r_n_at_k: null,
      ndcg_at_k: null,
      elapsed_ms: 3000,
      n_produced: 4,
      n_relevant: 0,
      scene_scope: 'all',
      scene_scope: 'all',
      funnel: {
        n_recall: 4,
        n_mentioned: 4,
        n_kept: 4,
        n_gate: 0,
        n_unmountable: 0,
        n_m_cap: 0,
        n_fabricated: 0,
        n_batches: 1,
        parse_retries: 0,
        max_tags: 6,
      },
    },
  ],
}

/** 管线追踪夹具（与后端 MovieTraceOut 同形）：candidates 五结局各一（服务端
 * 序=召回序）、unmentioned 候选 applicability/sf 双 null 且 tag_name null
 * （回退 tag_id）、gate 候选 sf null（门控丢弃点不上报 sf）；counts 与
 * FUNNEL 同数（mentioned = kept+gate+unmountable+m_cap，候选逐一可对账）。 */
const TRACE: MovieTrace = {
  counts: FUNNEL,
  candidates: [
    { tag_id: 'c-1', tag_name: '保留候选', dir_id: 'd-1', recall: 0.9, batch: 0, outcome: 'kept', applicability: 5, sf: 0.88, target_type: 'content', target_id: null },
    { tag_id: 'c-2', tag_name: null, dir_id: 'd-1', recall: 0.8, batch: 0, outcome: 'unmentioned', applicability: null, sf: null, target_type: 'content', target_id: null },
    { tag_id: 'c-3', tag_name: '门控候选', dir_id: 'd-2', recall: 0.7, batch: 1, outcome: 'gate', applicability: 3, sf: null, target_type: 'content', target_id: null },
    { tag_id: 'c-4', tag_name: '挂载候选', dir_id: 'd-2', recall: 0.6, batch: 1, outcome: 'unmountable', applicability: 4, sf: 0.55, target_type: 'content', target_id: null },
    { tag_id: 'c-5', tag_name: '截断候选', dir_id: 'd-3', recall: 0.5, batch: 2, outcome: 'm_cap', applicability: 5, sf: 0.44, target_type: 'content', target_id: null },
  ],
  batches: [
    { dir_id: 'd-1', batch: 0, n: 2, parse_retried: false },
    { dir_id: 'd-2', batch: 1, n: 2, parse_retried: true },
  ],
  fabricated: ['fab-9'],
  max_tags: 6,
  stage_usage: {},
  stage_timing: {},
}

/** 明细夹具（坏例片）：produced 双 hit 门四类——t-101 双命中（●●）、
 * t-102 仅 θ1 门命中（gt 0.3 ≥0.2，N 门未命中 → ●—）、t-103 gt 缺失
 * （——）+ tag_name 缺失回退；out_of_space 与 misses（服务端按 gt 分降序）
 * 各含条目；misses 双标记 + lost_at 覆盖未召回/门控丢弃/kept_below_k/
 * null 四态；trace 挂管线追踪夹具。 */
const DETAIL: MovieDetail = {
  tt: 'tt0000001',
  title: '坏例片',
  ok: true,
  error: null,
  elapsed_ms: 8000,
  theta1: 0.2,
  theta2: 0.8,
  k: 8,
  n: 2,
  produced: [
    {
      tag_id: 't-101',
      tag_name: '动作',
      sf: 0.9,
      confidence: 0.8,
      evidence_count: 3,
      gt_score: 0.85,
      hit_theta1: true,
      hit_n: true,
      target_type: 'content',
      target_id: null,
      evidence: [
        { scene_id: 'scene_001', start_ms: 120000, end_ms: 180000, description: '高速追车戏' },
      ],
    },
    {
      tag_id: 't-102',
      tag_name: null,
      sf: 0.7,
      confidence: 0.6,
      evidence_count: 2,
      gt_score: 0.3,
      hit_theta1: true,
      hit_n: false,
      target_type: 'content',
      target_id: null,
      evidence: [],
    },
    {
      tag_id: 't-103',
      tag_name: '爱情',
      sf: 0.5,
      confidence: 0.5,
      evidence_count: 1,
      gt_score: null,
      hit_theta1: false,
      hit_n: false,
      target_type: 'content',
      target_id: null,
      evidence: [],
    },
  ],
  out_of_space: [{ tag_id: 't-201', tag_name: '外空间甲', sf: 0.55 }],
  misses: [
    { tag_id: 't-301', tag_name: '悲剧', gt_score: 0.9,
      miss_theta2: true, miss_n: true, lost_at: 'unrecalled' },
    { tag_id: 't-302', tag_name: '悬疑', gt_score: 0.6,
      miss_theta2: false, miss_n: true, lost_at: 'gate' },
    { tag_id: 't-303', tag_name: '喜剧', gt_score: 0.5,
      miss_theta2: false, miss_n: true, lost_at: 'kept_below_k' },
    { tag_id: 't-304', tag_name: '动画', gt_score: 0.4,
      miss_theta2: false, miss_n: true, lost_at: null },
  ],
  instances: [],
  trace: TRACE,
}

/** 老 run 明细夹具：raw 行无 trace 键 → trace/lost_at 全 null（键恒在），
 * funnel 同理（摘要侧已覆盖）。 */
const DETAIL_OLD_RUN: MovieDetail = {
  ...DETAIL,
  trace: null,
  misses: DETAIL.misses.map((m) => ({ ...m, lost_at: null })),
}

// ---------- 查询辅助 ----------

/** 主表里 tt 单元格所在行。 */
function rowOf(tt: string): HTMLElement {
  return screen.getByText(tt).closest('tr')!
}

/** 点击影片行打开右侧诊断抽屉。 */
function openDrawerFor(tt: string) {
  fireEvent.click(rowOf(tt))
}

/** 关闭右侧诊断抽屉。 */
function closeDrawer() {
  const closeBtn = document.querySelector('.ant-drawer-close')
  expect(closeBtn).not.toBeNull()
  fireEvent.click(closeBtn as Element)
}

/** 在诊断抽屉内切换到「管线追踪」页签。 */
async function openTraceTab() {
  fireEvent.click(await screen.findByRole('tab', { name: '管线追踪' }))
}

beforeEach(() => {
  mockedGetRunMovies.mockReset()
  mockedGetRunMovieDetail.mockReset()
  mockedGetRunMovies.mockResolvedValue(SUMMARY)
})

afterEach(() => {
  // 下载用例 stub 的全局 fetch / URL.* 不渗入其他用例
  vi.unstubAllGlobals()
})

describe('ClosedEvalMovieTable 单片明细表', () => {
  it('服务端序渲染不重排，表头由档位拼出三指标列（nDCG/R(N)/Spearman/相关数/漏斗列不显示），状态与耗时列取整', async () => {
    render(<ClosedEvalMovieTable runId={RUN_ID} />)

    // 三行按 mock 数组序出现（服务端已排序，前端不重排）：失败 → p=0.2 → null
    expect(await screen.findByText('tt0000003')).toBeInTheDocument()
    const failedRow = rowOf('tt0000003')
    const badRow = rowOf('tt0000001')
    const noneRow = rowOf('tt0000002')
    expect(
      failedRow.compareDocumentPosition(badRow) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    expect(
      badRow.compareDocumentPosition(noneRow) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()

    // 动态表头：k=8 / n=2 档位拼三指标字面量（P/R 跟 θ 门、P(N) 跟窗）；
    // nDCG@8/R@(N2) 列不显示（显示优化 2026-12-02/第三批——ndcg_at_k 与
    // r_n_at_k 字段保留）；Spearman/相关数/漏斗列不显示（第二批）
    expect(screen.getByText('P@8(θ0.2)')).toBeInTheDocument()
    expect(screen.getByText('R@8(θ0.8)')).toBeInTheDocument()
    expect(screen.getByText('P@8(N2)')).toBeInTheDocument()
    expect(screen.queryByText('nDCG@8')).not.toBeInTheDocument()
    expect(screen.queryByText('R@8(N2)')).not.toBeInTheDocument()
    expect(screen.queryByText('Spearman')).not.toBeInTheDocument()
    expect(screen.queryByText('相关数')).not.toBeInTheDocument()
    expect(screen.queryByText('漏斗')).not.toBeInTheDocument()

    // 状态列成功/失败；耗时列 Math.round(elapsed_ms/1000)：8000→8 秒、3000→3 秒
    expect(within(failedRow).getByText('失败')).toBeInTheDocument()
    expect(within(badRow).getByText('成功')).toBeInTheDocument()
    expect(within(badRow).getByText('8')).toBeInTheDocument()
    expect(within(noneRow).getByText('3')).toBeInTheDocument()
  })

  it('指标显示 4 位小数截尾：长浮点 0.4127 上屏，全精度串不出现', async () => {
    mockedGetRunMovies.mockResolvedValueOnce({
      ...SUMMARY,
      rows: [
        { ...SUMMARY.rows[1], p_at_k: 0.41270967741935484 },
      ],
    })
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    expect(await screen.findByText('tt0000001')).toBeInTheDocument()
    expect(screen.getByText('0.4127')).toBeInTheDocument()
    expect(screen.queryByText(/0\.412709/)).not.toBeInTheDocument()
  })

  it('点击行打开抽屉懒加载明细并按 tt 缓存：双 hit 列渲染，关闭再打开不重复请求', async () => {
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    openDrawerFor('tt0000001')

    const hitRow = (await screen.findByText('动作')).closest('tr')!
    expect(within(hitRow).getAllByText('●')).toHaveLength(2)
    const fallbackRow = screen.getByText('t-102').closest('tr')!
    expect(within(fallbackRow).getByText('●')).toBeInTheDocument()
    expect(within(fallbackRow).getByText('—')).toBeInTheDocument()
    expect(screen.getByText('0.85')).toBeInTheDocument()
    const noGtRow = screen.getByText('爱情').closest('tr')!
    expect(within(noGtRow).getAllByText('—')).toHaveLength(2)
    expect(within(noGtRow).getByText('暂无')).toBeInTheDocument()
    expect(screen.getByText('外空间甲')).toBeInTheDocument()
    const missNames = within(screen.getByTestId('detail-misses')).getAllByText(
      /^悲剧$/,
    )
    expect(missNames.map((el) => el.textContent)).toEqual(['悲剧'])
    expect(within(screen.getByTestId('detail-misses')).getByText('0.9')).toBeInTheDocument()

    expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(1)
    expect(mockedGetRunMovieDetail).toHaveBeenCalledWith(RUN_ID, 'tt0000001')

    // 关闭再打开抽屉：缓存命中，仍只 1 次请求
    closeDrawer()
    await waitFor(() => expect(screen.queryByText('动作')).not.toBeInTheDocument())
    openDrawerFor('tt0000001')
    expect(await screen.findByText('动作')).toBeVisible()
    expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(1)
  })

  it('场景口径列：gt/highlight/all 三标签与老 run「暂无」（闭环优化 2027-01）', async () => {
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000003')

    // SUMMARY 三行：失败片 null（暂无，多个指标列同为暂无 → getAllByText）、
    // 坏例片 gt、无交集片 all
    expect(within(rowOf('tt0000003')).getAllByText('暂无').length).toBeGreaterThan(0)
    expect(within(rowOf('tt0000001')).getByText('GT 场景')).toBeInTheDocument()
    expect(within(rowOf('tt0000002')).getByText('全场景（无高光）')).toBeInTheDocument()
  })

  it('失败片打开抽屉只渲染 error 原文，不发明细请求', async () => {
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000003')

    openDrawerFor('tt0000003')

    expect(await screen.findByText('LLM 超时')).toBeInTheDocument()
    expect(mockedGetRunMovieDetail).not.toHaveBeenCalled()
    expect(screen.queryByText('计分清单')).not.toBeInTheDocument()
    expect(screen.queryByTestId('detail-misses')).not.toBeInTheDocument()
  })

  it('null 指标一律「暂无」（None≠0）', async () => {
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000003')

    // 失败片：三指标 null + 场景口径 null → 4 个暂无（Spearman/漏斗列已隐藏）；
    // 无交集片三指标 + 场景口径 null → 4 个；有值行不出暂无
    expect(within(rowOf('tt0000003')).getAllByText('暂无')).toHaveLength(4)
    expect(within(rowOf('tt0000002')).getAllByText('暂无')).toHaveLength(3)
    expect(within(rowOf('tt0000001')).queryByText('暂无')).not.toBeInTheDocument()
  })

  it('明细 fetch 失败：抽屉显示 error.message', async () => {
    mockedGetRunMovieDetail.mockRejectedValueOnce(new Error('boom'))
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    openDrawerFor('tt0000001')

    expect(await screen.findByText('boom')).toBeInTheDocument()
  })

  // ---------- 管线追踪（增补 2026-11-26） ----------

  it('明细漏斗条渲染五计数与次要计数（门控/挂载/截断/编造/批次/上限）', async () => {
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    openDrawerFor('tt0000001')
    await openTraceTab()

    const bar = await screen.findByTestId('detail-funnel')
    const barValues = [
      ['召回', '5'],
      ['提及', '4'],
      ['门控过', '3'],
      ['挂载成', '2'],
      ['产出', '1'],
    ] as const
    for (const [label, value] of barValues) {
      const barRow = within(bar).getByTestId(`bar-row-${label}`)
      expect(within(barRow).getByText(value)).toBeInTheDocument()
    }
    expect(bar).toHaveTextContent('门控丢弃 1')
    expect(bar).toHaveTextContent('挂载失败 1')
    expect(bar).toHaveTextContent('上限截断 1')
    expect(bar).toHaveTextContent('编造 1')
    expect(bar).toHaveTextContent('批次 2（解析重试 1）')
    expect(bar).toHaveTextContent('内容级输出上限 6')
  })

  it('召回 0 的单片明细：五行 bar-row 渲染无 NaN（BarChart 全 0 兜底为 1）', async () => {
    mockedGetRunMovieDetail.mockResolvedValue({
      ...DETAIL,
      trace: {
        counts: FUNNEL_ZERO_RECALL,
        candidates: [],
        batches: [],
        fabricated: [],
        max_tags: 6,
        stage_usage: {},
        stage_timing: {},
      },
    })
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    openDrawerFor('tt0000001')
    await openTraceTab()

    const bar = await screen.findByTestId('detail-funnel')
    for (const label of ['召回', '提及', '门控过', '挂载成', '产出'] as const) {
      const barRow = within(bar).getByTestId(`bar-row-${label}`)
      expect(within(barRow).getByText('0')).toBeInTheDocument()
      expect(within(barRow).queryByText('NaN')).not.toBeInTheDocument()
    }
  })

  it('踪迹表按结局筛选：Select 选 gate → 只剩门控行；null 数值「暂无」', async () => {
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    openDrawerFor('tt0000001')
    await openTraceTab()

    const traceArea = await screen.findByTestId('detail-trace')
    const names = within(traceArea)
      .getAllByText(/^(保留候选|c-2|门控候选|挂载候选|截断候选)$/)
      .map((el) => el.textContent)
    expect(names).toEqual(['保留候选', 'c-2', '门控候选', '挂载候选', '截断候选'])
    const unmentionedRow = within(traceArea).getByText('c-2').closest('tr')!
    expect(within(unmentionedRow).getAllByText('暂无')).toHaveLength(2)
    const gateRow = within(traceArea).getByText('门控候选').closest('tr')!
    expect(within(gateRow).getByText('暂无')).toBeInTheDocument()
    expect(within(gateRow).getByText('门控丢弃')).toBeInTheDocument()

    fireEvent.mouseDown(screen.getByTestId('trace-outcome-select'))
    fireEvent.click(await screen.findByTitle('门控丢弃'))
    await waitFor(() => {
      expect(within(traceArea).getByText('门控候选')).toBeInTheDocument()
      expect(traceArea.querySelectorAll('.ant-table-tbody tr.ant-table-row')).toHaveLength(1)
    })
    expect(within(traceArea).queryByText('保留候选')).not.toBeInTheDocument()
    expect(within(traceArea).queryByText('c-2')).not.toBeInTheDocument()
    expect(within(traceArea).queryByText('挂载候选')).not.toBeInTheDocument()
    expect(within(traceArea).queryByText('截断候选')).not.toBeInTheDocument()
  })

  it('漏检表只显示 θ2 门命中的标签（GT≥θ2）：N 门独有行不出现，θ2 标记列恒 ●', async () => {
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    openDrawerFor('tt0000001')

    const misses = await screen.findByTestId('detail-misses')
    const missRow = within(misses).getByText('悲剧').closest('tr')!
    expect(within(missRow).getByText('●')).toBeInTheDocument()
    expect(within(missRow).getByText('未召回')).toBeInTheDocument()
    expect(within(misses).queryByText('悬疑')).not.toBeInTheDocument()
    expect(within(misses).queryByText('喜剧')).not.toBeInTheDocument()
    expect(within(misses).queryByText('动画')).not.toBeInTheDocument()
  })

  it('trace 为 null 的老 run 明细：渲染说明文案、无踪迹表/下载链接', async () => {
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL_OLD_RUN)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    openDrawerFor('tt0000001')
    expect(within(await screen.findByTestId('detail-misses')).getAllByText('暂无')).toHaveLength(1)

    await openTraceTab()
    expect(await screen.findByTestId('detail-trace-absent')).toHaveTextContent(
      '本 run 早于管线追踪功能，无解剖数据',
    )
    expect(screen.queryByTestId('detail-funnel')).not.toBeInTheDocument()
    expect(screen.queryByTestId('detail-trace')).not.toBeInTheDocument()
    expect(screen.queryByTestId('llm-raw-download')).not.toBeInTheDocument()
  })

  it('下载 404：fetch mock 404 → message.error 透出，不崩视图', async () => {
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL)
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 404,
        json: async () => ({ detail: '该 run 无此影片的原始输出' }),
      }),
    )
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    openDrawerFor('tt0000001')
    await openTraceTab()
    fireEvent.click(await screen.findByTestId('llm-raw-download'))

    await waitFor(() =>
      expect(vi.mocked(fetch)).toHaveBeenCalledWith(movieRawUrl(RUN_ID, 'tt0000001')))
    expect(await screen.findByText(/原始输出下载失败/)).toBeInTheDocument()
    expect(screen.getByText(/该 run 无此影片的原始输出/)).toBeInTheDocument()
    expect(screen.getByTestId('detail-trace')).toBeInTheDocument()
  })

  it('runId 切换后：A run 在途明细不落入 B run 缓存，B run 打开抽屉重新请求', async () => {
    let resolveA!: (d: MovieDetail) => void
    mockedGetRunMovieDetail.mockImplementation((rid: string) => {
      if (rid === 'run-A') {
        return new Promise<MovieDetail>((res) => {
          resolveA = res
        })
      }
      return Promise.resolve({
        ...DETAIL,
        produced: [{ ...DETAIL.produced[0], tag_name: '运行乙专属' }],
        misses: [],
      })
    })
    const { rerender } = render(<ClosedEvalMovieTable runId="run-A" />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')
    await waitFor(() => expect(mockedGetRunMovieDetail).toHaveBeenCalledWith('run-A', 'tt0000001'))

    rerender(<ClosedEvalMovieTable runId="run-B" />)
    await screen.findByText('tt0000001')

    await act(async () => {
      resolveA(DETAIL)
    })
    openDrawerFor('tt0000001')
    expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(2)
    expect(mockedGetRunMovieDetail).toHaveBeenNthCalledWith(2, 'run-B', 'tt0000001')
    expect(await screen.findByText('运行乙专属')).toBeInTheDocument()
    expect(screen.queryByText('动作')).not.toBeInTheDocument()
  })

  it('首次明细在途时关闭再打开不重复请求（pending 去重）', async () => {
    let resolve!: (d: MovieDetail) => void
    mockedGetRunMovieDetail.mockReturnValueOnce(
      new Promise<MovieDetail>((res) => {
        resolve = res
      }),
    )
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')
    await waitFor(() => expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(1))

    closeDrawer()
    openDrawerFor('tt0000001')
    expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(1)

    await act(async () => {
      resolve(DETAIL)
    })
    expect(await screen.findByText('动作')).toBeVisible()
  })

  it('params props 切换：摘要带参重拉、明细缓存清空关闭抽屉、再打开带参取数', async () => {
    mockedGetRunMovies
      .mockResolvedValueOnce(SUMMARY)
      .mockResolvedValueOnce({ ...SUMMARY, k: 15, theta1: 0.5 })
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL)
    const { rerender } = render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')
    await screen.findByText('动作')
    expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(1)

    rerender(<ClosedEvalMovieTable runId={RUN_ID}
      params={{ k: 15, theta1: 0.5, theta2: 0.8, n: 2 }} />)
    await waitFor(() => expect(mockedGetRunMovies).toHaveBeenCalledTimes(2))
    expect(mockedGetRunMovies).toHaveBeenNthCalledWith(2, RUN_ID,
      { k: 15, theta1: 0.5, theta2: 0.8, n: 2 })
    expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(screen.queryByText('动作')).not.toBeInTheDocument())

    openDrawerFor('tt0000001')
    await waitFor(() => expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(2))
    expect(mockedGetRunMovieDetail).toHaveBeenNthCalledWith(2, RUN_ID, 'tt0000001',
      { k: 15, theta1: 0.5, theta2: 0.8, n: 2 })
  })

  it('params 切换时在途明细写回作废：不落缓存、重开带参重新取数', async () => {
    let resolveOld!: (d: MovieDetail) => void
    mockedGetRunMovies.mockResolvedValue(SUMMARY)
    mockedGetRunMovieDetail.mockImplementation(
      (_rid: string, _tt: string, params?: MetricParams) => {
        if (params?.k === 15) {
          return Promise.resolve({
            ...DETAIL,
            produced: [{ ...DETAIL.produced[0], tag_name: '新参明细' }],
          })
        }
        return new Promise<MovieDetail>((res) => { resolveOld = res })
      })
    const { rerender } = render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')
    await waitFor(() => expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(1))

    rerender(<ClosedEvalMovieTable runId={RUN_ID}
      params={{ k: 15, theta1: 0.2, theta2: 0.8, n: 2 }} />)
    await waitFor(() => expect(mockedGetRunMovies).toHaveBeenCalledTimes(2))

    await act(async () => { resolveOld(DETAIL) })

    openDrawerFor('tt0000001')
    await waitFor(() => expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(2))
    expect(mockedGetRunMovieDetail).toHaveBeenLastCalledWith(RUN_ID, 'tt0000001',
      { k: 15, theta1: 0.2, theta2: 0.8, n: 2 })
    expect(await screen.findByText('新参明细')).toBeVisible()
    expect(screen.queryByText('动作')).not.toBeInTheDocument()
  })

  it('params 重拉失败不毁视图：旧表保留、内联警示、成功即清除', async () => {
    mockedGetRunMovies
      .mockResolvedValueOnce(SUMMARY)
      .mockRejectedValueOnce(new Error('门参重拉失败'))
      .mockResolvedValueOnce({ ...SUMMARY })
    const { rerender } = render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    rerender(<ClosedEvalMovieTable runId={RUN_ID}
      params={{ k: 10, theta1: 0.5, theta2: 0.8, n: 3 }} />)
    // 失败：旧表（行仍在）+ 内联警示出现（不是整页 Alert 替换）
    expect(await screen.findByTestId('params-refetch-error')).toBeInTheDocument()
    expect(screen.getByText('tt0000001')).toBeInTheDocument()

    // 再切一次（成功）：警示清除、表照常
    rerender(<ClosedEvalMovieTable runId={RUN_ID}
      params={{ k: 10, theta1: 0.2, theta2: 0.8, n: 3 }} />)
    await waitFor(() =>
      expect(screen.queryByTestId('params-refetch-error')).not.toBeInTheDocument())
    expect(screen.getByText('tt0000001')).toBeInTheDocument()
  })

  it('conf 列 null → 「暂无」而非 0（置信度计算关闭的 run，明细行 confidence 全 null）', async () => {
    // closed-run-config 2026-12 设计 B 的前端列渲染核对：老 run（置信度计算
    // 未开启）的 produced 行 confidence 为 null——conf 单元格必须走「暂无」
    // 而不是把 null 当 0 渲染（None≠0 纪律）
    mockedGetRunMovieDetail.mockResolvedValue({
      ...DETAIL,
      produced: [{ ...DETAIL.produced[0], confidence: null }],
    })
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    openDrawerFor('tt0000001')
    const hitRow = (await screen.findByText('动作')).closest('tr')!
    expect(within(hitRow).getByText('暂无')).toBeInTheDocument()
    expect(within(hitRow).queryByText('0')).not.toBeInTheDocument()
  })

  it('漏斗条点击下钻：点「产出」条 → 踪迹表筛到 kept 行', async () => {
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')
    await openTraceTab()
    const funnel = await screen.findByTestId('detail-funnel')
    fireEvent.click(within(funnel).getByTestId('bar-row-产出'))
    const traceArea = await screen.findByTestId('detail-trace')
    await waitFor(() => {
      expect(traceArea.querySelectorAll('.ant-table-tbody tr.ant-table-row')).toHaveLength(1)
    })
    expect(within(traceArea).getByText('保留候选')).toBeInTheDocument()
    expect(within(traceArea).queryByText('门控候选')).not.toBeInTheDocument()
  })

  it('produced 行展开完整字段：trace 候选联查（A/召回分/批次/结局），无匹配如实缺省', async () => {
    const joined: MovieDetail = {
      ...DETAIL,
      produced: [
        { ...DETAIL.produced[0], tag_id: 'c-1', tag_name: '保留候选' },
        DETAIL.produced[2],  // t-103：不在 trace 候选里
      ],
    }
    mockedGetRunMovieDetail.mockResolvedValue(joined)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')
    const producedTable = await screen.findByTestId('detail-produced-content')

    // c-1 行：跑 trace 联查出完整字段（A 5/召回分 0.9/批次 0/结局 保留）
    const cRow = within(producedTable).getByText('保留候选').closest('tr')!
    fireEvent.click(cRow.querySelector('.ant-table-row-expand-icon')!)
    expect(await screen.findByText(/A 5 · 召回分 0\.9 · 批次 0 · 结局 保留/))
      .toBeInTheDocument()
    // t-103 行：不在 trace 候选 → 如实标注无踪迹
    const tRow = within(producedTable).getByText('爱情').closest('tr')!
    fireEvent.click(tRow.querySelector('.ant-table-row-expand-icon')!)
    expect(await screen.findByText(/无管线踪迹/)).toBeInTheDocument()
  })

  // ---------- 三粒度分块（Phase 3 增补） ----------

  /** 三粒度混合夹具：content 一行（带证据）、scene 两行（同标签两实例——
   * 复合键各自成行）、character 一行；证据字段保留（v17 删证据列后
   * 仅作不渲染的反证材料）。 */
  const DETAIL_THREE_SCOPES: MovieDetail = {
    ...DETAIL,
    produced: [
      { ...DETAIL.produced[0],
        evidence: [{ scene_id: 'scene_001', start_ms: 120000, end_ms: 180000, description: '高速追车戏' }] },
      { ...DETAIL.produced[2] },  // t-103：content 级空证据行
      { ...DETAIL.produced[1], tag_id: 't-401', tag_name: '夜戏', sf: 0.8, confidence: null, evidence_count: 1,
        gt_score: 0.75, hit_theta1: true, hit_n: true,
        target_type: 'scene', target_id: 'scene_001',
        evidence: [{ scene_id: 'scene_001', start_ms: 120000, end_ms: 180000, description: '夜色中的追击段落' }] },
      { ...DETAIL.produced[1], tag_id: 't-401', tag_name: '夜戏', sf: 0.6, confidence: null, evidence_count: 1,
        gt_score: 0.75, hit_theta1: true, hit_n: false,
        target_type: 'scene', target_id: 'scene_002',
        evidence: [{ scene_id: 'scene_002', start_ms: 200000, end_ms: 260000, description: '仓库对峙', url: 'https://example.com/evidence' }] },
      { ...DETAIL.produced[2], tag_id: 't-501', tag_name: '冷峻主角', sf: 0.55, confidence: null, evidence_count: 1,
        gt_score: null, hit_theta1: false, hit_n: false,
        target_type: 'character', target_id: 'char_001',
        evidence: [{ scene_id: 'scene_001', start_ms: 120000, end_ms: 180000, description: '主角全程冷酷寡言' }] },
    ],
  }

  it('三粒度分三块独立列表：块标题与行数、场景/角色 id 列、无粒度列、同标签多实例各自成行', async () => {
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL_THREE_SCOPES)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')

    // 三块独立列表各有标题与行数
    const contentBlock = await screen.findByTestId('detail-produced-content')
    const sceneBlock = screen.getByTestId('detail-produced-scene')
    const characterBlock = screen.getByTestId('detail-produced-character')
    expect(within(contentBlock).getByText('内容级标签（2）')).toBeInTheDocument()
    expect(within(sceneBlock).getByText('场景级标签（2）')).toBeInTheDocument()
    expect(within(characterBlock).getByText('角色级标签（1）')).toBeInTheDocument()

    // 场场景级两行（同标签 t-401 两实例：scene_001 / scene_002 各自成行）
    const sceneRows = sceneBlock.querySelectorAll('.ant-table-tbody tr.ant-table-row')
    expect(sceneRows).toHaveLength(2)
    expect(within(sceneBlock).getAllByText('夜戏')).toHaveLength(2)
    const sceneIdCells = sceneBlock.querySelectorAll('.ui-mono')
    expect(Array.from(sceneIdCells).map((el) => el.textContent)).toEqual(
      expect.arrayContaining(['scene_001', 'scene_002']),
    )

    // 角色级一行：角色 id 列渲染 char_001
    const charRows = characterBlock.querySelectorAll('.ant-table-tbody tr.ant-table-row')
    expect(charRows).toHaveLength(1)
    expect(within(characterBlock).getByText('char_001')).toBeInTheDocument()

    // 去掉粒度列：三块表头均无「粒度」
    for (const block of [contentBlock, sceneBlock, characterBlock]) {
      expect(within(block).queryByText('粒度')).not.toBeInTheDocument()
    }
    // 内容级无 id 列（target_id 为 null 不渲染 id 单元）
    expect(within(contentBlock).queryByText('场景 id')).not.toBeInTheDocument()
    expect(within(contentBlock).queryByText('角色 id')).not.toBeInTheDocument()
  })

  it('证据列已删（v17 拍板）：三块表头均无「证据」列，证据内容不渲染', async () => {
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL_THREE_SCOPES)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')

    const contentBlock = await screen.findByTestId('detail-produced-content')
    const sceneBlock = screen.getByTestId('detail-produced-scene')
    const characterBlock = screen.getByTestId('detail-produced-character')
    // 三块表头均无「证据」列
    for (const block of [contentBlock, sceneBlock, characterBlock]) {
      expect(within(block).queryByText('证据')).not.toBeInTheDocument()
    }
    // 证据内容不渲染（夹具行带证据也只出标签行，无证据文字）
    expect(screen.queryByText('高速追车戏')).not.toBeInTheDocument()
    expect(screen.queryByText('夜色中的追击段落')).not.toBeInTheDocument()
    expect(screen.queryByText('暂无证据')).not.toBeInTheDocument()
  })

  it('行键复合键：同标签多实例行可分别定位（rowKey=tag_id:target_type:target_id）', async () => {
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL_THREE_SCOPES)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')

    const sceneBlock = await screen.findByTestId('detail-produced-scene')
    const rows = sceneBlock.querySelectorAll('.ant-table-tbody tr.ant-table-row')
    const keys = Array.from(rows).map((r) => (r as HTMLElement).dataset.rowKey)
    expect(keys).toContain('t-401:scene:scene_001')
    expect(keys).toContain('t-401:scene:scene_002')
  })

  it('场景级/角色级 0 条时不渲染对应块，内容级恒渲染（拍板 3-1 / F5）', async () => {
    // DETAIL.produced 全 content → scene/character 池 0 条：两块不渲染占位，
    // content 块照常（title 计数即池长）
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')

    const contentBlock = await screen.findByTestId('detail-produced-content')
    expect(within(contentBlock).getByText('内容级标签（3）')).toBeInTheDocument()
    expect(screen.queryByTestId('detail-produced-scene')).not.toBeInTheDocument()
    expect(screen.queryByTestId('detail-produced-character')).not.toBeInTheDocument()
  })

  it('场景级非空时照常渲染；content 0 条仍恒渲染兜底「内容级标签（0）」空态', async () => {
    // produced 只有 scene 行：scene 块照常渲染；content 池 0 条 → 仍渲染
    // 空态块（避免计分 Tab 无标题锚点，拍板 3-1 兜底语义）
    mockedGetRunMovieDetail.mockResolvedValue({
      ...DETAIL,
      produced: [
        { ...DETAIL.produced[1], tag_id: 't-401', tag_name: '夜戏', sf: 0.8, confidence: null,
          evidence_count: 1, gt_score: 0.75, hit_theta1: true, hit_n: true,
          target_type: 'scene', target_id: 'scene_001' },
      ],
    })
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')

    const sceneBlock = await screen.findByTestId('detail-produced-scene')
    expect(within(sceneBlock).getByText('场景级标签（1）')).toBeInTheDocument()
    expect(within(sceneBlock).getByText('scene_001')).toBeInTheDocument()
    const contentBlock = screen.getByTestId('detail-produced-content')
    expect(within(contentBlock).getByText('内容级标签（0）')).toBeInTheDocument()
    expect(within(contentBlock).getByText('暂无')).toBeInTheDocument()
    expect(screen.queryByTestId('detail-produced-character')).not.toBeInTheDocument()
  })

  // ---------- 整体漏斗块（增补 2026-11-26） ----------

  /** 老 run 摘要夹具：rows 全 funnel null（raw 行无 trace → 摘要行同 null）。 */
  const SUMMARY_OLD_RUN: MovieSummaryPayload = {
    ...SUMMARY,
    rows: SUMMARY.rows.map((r) => ({ ...r, funnel: null })),
  }

  /** 召回 0 夹具（候选全灭）：funnel 非 null 仍计入聚合，但 n_kept/n_recall
   * 分母为 0 不可算——存活率跳过该行（None≠0 不造 0）。 */
  const FUNNEL_ZERO_RECALL: FunnelCounts = {
    n_recall: 0,
    n_mentioned: 0,
    n_kept: 0,
    n_gate: 0,
    n_unmountable: 0,
    n_m_cap: 0,
    n_fabricated: 0,
    n_batches: 1,
    parse_retries: 0,
    max_tags: 6,
  }

  it('showOverallFunnel=false：整体漏斗块不渲染（报告页复用自带漏斗节——防双渲染/双载荷），主表照常', async () => {
    render(<ClosedEvalMovieTable runId={RUN_ID} showOverallFunnel={false} />)
    await screen.findByText('tt0000001')
    expect(screen.queryByTestId('run-funnel')).not.toBeInTheDocument()
    expect(screen.queryByTestId('run-funnel-absent')).not.toBeInTheDocument()
    // 主表五列照常渲染
    expect(screen.getByText('P@8(θ0.2)')).toBeInTheDocument()
    // 缺省（不传）：块照常在（live 进度视图行为不变）——由上一用例覆盖
  })

  it('整体漏斗块：Statistic 五值 + BarChart 五行 + 次要计数 + 存活率 + 覆盖标注', async () => {
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    const block = await screen.findByTestId('run-funnel')
    expect(block).toBeInTheDocument()

    // 五 Statistic（聚合值与差式派生精确相等）：召回 5+4=9、提及 4+4=8、
    // 门控过 8−1=7、挂载成 7−1=6、产出 1+4=5
    expect(screen.getByTestId('run-funnel-recall')).toHaveTextContent('召回9')
    expect(screen.getByTestId('run-funnel-mentioned')).toHaveTextContent('提及8')
    expect(screen.getByTestId('run-funnel-passed')).toHaveTextContent('门控过7')
    expect(screen.getByTestId('run-funnel-mounted')).toHaveTextContent('挂载成6')
    expect(screen.getByTestId('run-funnel-kept')).toHaveTextContent('产出5')

    // BarChart 五行存在且数值对（同上五数）
    const barValues = [
      ['召回', '9'],
      ['提及', '8'],
      ['门控过', '7'],
      ['挂载成', '6'],
      ['产出', '5'],
    ] as const
    for (const [label, value] of barValues) {
      const barRow = within(block).getByTestId(`bar-row-${label}`)
      expect(within(barRow).getByText(value)).toBeInTheDocument()
    }

    // 次要计数行：门控丢弃/挂载失败/上限截断/编造/批次（解析重试）——
    // 不含输出上限（聚合的 max_tags 无意义）
    const secondary = screen.getByTestId('run-funnel-secondary')
    expect(secondary).toHaveTextContent('门控丢弃 1')
    expect(secondary).toHaveTextContent('挂载失败 1')
    expect(secondary).toHaveTextContent('上限截断 1')
    expect(secondary).toHaveTextContent('编造 1')
    expect(secondary).toHaveTextContent('批次 3（解析重试 1）')
    expect(secondary).not.toHaveTextContent('输出上限')

    // 每片存活率（n_kept/n_recall：1/5=0.2、4/4=1；两片偶数 → 中位取均值 0.6）
    expect(screen.getByTestId('run-funnel-survival')).toHaveTextContent(
      '每片存活率 min 0.2 · 中位 0.6 · max 1',
    )

    // 覆盖标注：N=有解剖数据的片数（失败片不计），M=rows 总数
    expect(screen.getByTestId('run-funnel-coverage')).toHaveTextContent('合计覆盖 2 部 / 共 3 部')
  })

  it('老 run：整体块渲染说明文案（rows 全 funnel null）', async () => {
    mockedGetRunMovies.mockResolvedValue(SUMMARY_OLD_RUN)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000003')

    expect(await screen.findByTestId('run-funnel-absent')).toHaveTextContent(
      '本 run 早于管线追踪功能，无解剖数据',
    )
    // 不渲染统计内容（同 detail-trace-absent 口径：None≠0 不是全 0）
    expect(screen.queryByTestId('run-funnel')).not.toBeInTheDocument()
    expect(screen.queryByTestId('run-funnel-recall')).not.toBeInTheDocument()
    expect(screen.queryByTestId('bar-row-召回')).not.toBeInTheDocument()
    expect(screen.queryByTestId('run-funnel-coverage')).not.toBeInTheDocument()
  })

  it('失败片混入：聚合只计非 null 行，覆盖 N/M 真实', async () => {
    // 失败片 funnel null 混两片非 null（数值各异）：逐键加总只计两片
    const MIXED: MovieSummaryPayload = {
      ...SUMMARY,
      rows: [
        { ...SUMMARY.rows[0], funnel: null },
        {
          tt: 'tt0000010',
          title: '甲片',
          ok: true,
          error: null,
          spearman: 0.5,
          p_at_k: 0.5,
          r_at_k: 0.5,
          p_n_at_k: 0.6,
          r_n_at_k: 0.4,
          ndcg_at_k: 0.55,
          elapsed_ms: 1000,
          n_produced: 3,
          n_relevant: 8,
          scene_scope: 'highlight',
          funnel: {
            n_recall: 8,
            n_mentioned: 7,
            n_kept: 4,
            n_gate: 1,
            n_unmountable: 1,
            n_m_cap: 1,
            n_fabricated: 2,
            n_batches: 2,
            parse_retries: 1,
            max_tags: 6,
          },
        },
        {
          tt: 'tt0000011',
          title: '乙片',
          ok: true,
          error: null,
          spearman: null,
          p_at_k: null,
          r_at_k: null,
          p_n_at_k: null,
          r_n_at_k: null,
          ndcg_at_k: null,
          elapsed_ms: 2000,
          n_produced: 5,
          n_relevant: 5,
          scene_scope: 'gt',
          funnel: {
            n_recall: 5,
            n_mentioned: 5,
            n_kept: 5,
            n_gate: 0,
            n_unmountable: 0,
            n_m_cap: 0,
            n_fabricated: 0,
            n_batches: 3,
            parse_retries: 2,
            max_tags: 8,
          },
        },
      ],
    }
    mockedGetRunMovies.mockResolvedValue(MIXED)
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByTestId('run-funnel')

    // 召回 8+5=13、提及 7+5=12、门控过 12−1=11、挂载成 11−1=10、产出 4+5=9
    expect(screen.getByTestId('run-funnel-recall')).toHaveTextContent('召回13')
    expect(screen.getByTestId('run-funnel-mentioned')).toHaveTextContent('提及12')
    expect(screen.getByTestId('run-funnel-passed')).toHaveTextContent('门控过11')
    expect(screen.getByTestId('run-funnel-mounted')).toHaveTextContent('挂载成10')
    expect(screen.getByTestId('run-funnel-kept')).toHaveTextContent('产出9')
    // 次要计数逐键加总：编造 2+0=2、批次 2+3=5（解析重试 1+2=3）
    const secondary = screen.getByTestId('run-funnel-secondary')
    expect(secondary).toHaveTextContent('编造 2')
    expect(secondary).toHaveTextContent('批次 5（解析重试 3）')
    // 存活率：甲片 4/8=0.5、乙片 5/5=1 → min 0.5 · 中位 0.75 · max 1
    expect(screen.getByTestId('run-funnel-survival')).toHaveTextContent(
      '每片存活率 min 0.5 · 中位 0.75 · max 1',
    )
    // 覆盖 N/M：2 部非 null / 共 3 行（失败片计入 M 不计入 N）
    expect(screen.getByTestId('run-funnel-coverage')).toHaveTextContent('合计覆盖 2 部 / 共 3 部')
  })

  it('召回 0 的片不进存活率；全部召回 0 → 存活率「暂无」', async () => {
    // 一片召回 0（候选全灭）+ 一片正常（2/4=0.5）：存活率只算正常片
    mockedGetRunMovies.mockResolvedValue({
      ...SUMMARY,
      rows: [
        { ...SUMMARY.rows[1], tt: 'tt0000020', title: '全灭片', funnel: FUNNEL_ZERO_RECALL },
        {
          ...SUMMARY.rows[1],
          tt: 'tt0000021',
          title: '正常片',
          funnel: { ...FUNNEL, n_recall: 4, n_mentioned: 4, n_kept: 2, n_gate: 1, n_unmountable: 1, n_m_cap: 0, n_fabricated: 0, n_batches: 1, parse_retries: 0, max_tags: 6 },
        },
      ],
    })
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByTestId('run-funnel')
    expect(screen.getByTestId('run-funnel-survival')).toHaveTextContent(
      '每片存活率 min 0.5 · 中位 0.5 · max 0.5',
    )

    // 第二场景换夹具重挂载（同测试内双 render 需手动 cleanup 防重复节点）
    cleanup()
    mockedGetRunMovies.mockResolvedValue({
      ...SUMMARY,
      rows: [
        { ...SUMMARY.rows[1], tt: 'tt0000030', funnel: FUNNEL_ZERO_RECALL },
        { ...SUMMARY.rows[1], tt: 'tt0000031', funnel: FUNNEL_ZERO_RECALL },
      ],
    })
    render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByTestId('run-funnel')
    // 聚合仍在（召回 0 是真实求和 0，可渲染），存活率无 eligible → 「暂无」
    expect(screen.getByTestId('run-funnel-recall')).toHaveTextContent('召回0')
    expect(screen.getByTestId('run-funnel-survival')).toHaveTextContent('每片存活率 暂无')
  })

  /** params 切换夹具：k=10 档（表头 P@10(θ…)）。 */
  const SUMMARY_THETA: MovieSummaryPayload = {
    ...SUMMARY,
    k: 10,
  }

  it('params 重拉后整体块数值不变（payload.rows 纯派生，门参不触碰聚合）', async () => {
    // 第二份 payload：同 funnel、指标行不同（spearman/p_at_k/r_at_k 变）
    mockedGetRunMovies
      .mockResolvedValueOnce(SUMMARY_THETA)
      .mockResolvedValueOnce({
        ...SUMMARY_THETA,
        theta1: 0.4,
        rows: SUMMARY_THETA.rows.map((r) =>
          r.tt === 'tt0000001' ? { ...r, spearman: 0.9, p_at_k: 0.9, r_at_k: 0.9 } : r),
      })
    const { rerender } = render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')
    expect(screen.getByTestId('run-funnel-recall')).toHaveTextContent('召回9')

    rerender(<ClosedEvalMovieTable runId={RUN_ID}
      params={{ k: 10, theta1: 0.4, theta2: 0.8, n: 2 }} />)
    await waitFor(() => expect(screen.getByText('P@10(θ0.4)')).toBeInTheDocument())

    // 重拉落地：聚合值不漂移（九键/派生/覆盖全同）
    expect(screen.getByTestId('run-funnel-recall')).toHaveTextContent('召回9')
    expect(screen.getByTestId('run-funnel-mentioned')).toHaveTextContent('提及8')
    expect(screen.getByTestId('run-funnel-passed')).toHaveTextContent('门控过7')
    expect(screen.getByTestId('run-funnel-mounted')).toHaveTextContent('挂载成6')
    expect(screen.getByTestId('run-funnel-kept')).toHaveTextContent('产出5')
    expect(screen.getByTestId('run-funnel-coverage')).toHaveTextContent('合计覆盖 2 部 / 共 3 部')
  })

  // ---------- 轮询驱动 refreshTick（增补 2026-11-27） ----------

  it('refreshTick 变化即重拉：带当前 params 参数、展开保留、旧表不闪', async () => {
    // 初载 → params 重拉 → refreshTick 重拉（未决 promise 卡住——在途窗口
    // 断言旧表不闪）。重拉落地行不变 → 展开仍开、明细缓存命中不重发。
    mockedGetRunMovies
      .mockResolvedValueOnce(SUMMARY_THETA)
      .mockResolvedValueOnce({ ...SUMMARY_THETA, theta1: 0.4 })
    let resolveRefresh!: (p: MovieSummaryPayload) => void
    mockedGetRunMovies.mockReturnValueOnce(
      new Promise<MovieSummaryPayload>((res) => {
        resolveRefresh = res
      }),
    )
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL)
    const { rerender } = render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    // 先打开抽屉：明细取数并入缓存
    openDrawerFor('tt0000001')
    await waitFor(() => expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(1))
    await screen.findByText('动作')

    // params 切 θ1=0.4（报告页选择器）：重拉带参、缓存清空、抽屉关闭
    rerender(<ClosedEvalMovieTable runId={RUN_ID}
      params={{ k: 10, theta1: 0.4, theta2: 0.8, n: 2 }} />)
    await waitFor(() => expect(mockedGetRunMovies).toHaveBeenCalledTimes(2))
    expect(mockedGetRunMovies).toHaveBeenNthCalledWith(2, RUN_ID,
      { k: 10, theta1: 0.4, theta2: 0.8, n: 2 })

    // 重新打开抽屉：缓存已清 → 明细带参取数并回填缓存
    openDrawerFor('tt0000001')
    await waitFor(() => expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(2))
    await screen.findByText('动作')

    // refreshTick 变化即重拉：带当前 params；在途窗口旧表不闪（行与展开
    // 明细仍在——重拉不清 payload/展开态）
    rerender(<ClosedEvalMovieTable runId={RUN_ID}
      refreshTick={1} params={{ k: 10, theta1: 0.4, theta2: 0.8, n: 2 }} />)
    await waitFor(() => expect(mockedGetRunMovies).toHaveBeenCalledTimes(3))
    expect(mockedGetRunMovies).toHaveBeenNthCalledWith(3, RUN_ID,
      { k: 10, theta1: 0.4, theta2: 0.8, n: 2 })
    expect(screen.getAllByText('tt0000001').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText('动作')).toBeVisible()

    // 重拉落地（行不变）→ 视图依旧：展开不收起、明细缓存命中不重发
    await act(async () => {
      resolveRefresh(SUMMARY_THETA)
    })
    expect(screen.getByText('动作')).toBeVisible()
    expect(mockedGetRunMovieDetail).toHaveBeenCalledTimes(2)
  })

  it('refreshTick 重拉失败静默：旧表保留、无 error Alert、无 params-refetch-error', async () => {
    // 初载 SUMMARY → refreshTick 重拉 reject → 静默
    mockedGetRunMovies
      .mockResolvedValueOnce(SUMMARY)
      .mockRejectedValueOnce(new Error('轮询重拉失败'))
    const { rerender } = render(<ClosedEvalMovieTable runId={RUN_ID} />)
    await screen.findByText('tt0000001')

    rerender(<ClosedEvalMovieTable runId={RUN_ID} refreshTick={1} />)
    await waitFor(() => expect(mockedGetRunMovies).toHaveBeenCalledTimes(2))

    // 静默：payload 仍是首次值（行与表头照旧）、无整页错误 Alert、无重拉警示
    expect(screen.getByText('tt0000001')).toBeInTheDocument()
    expect(screen.getByText('P@8(θ0.2)')).toBeInTheDocument()
    expect(document.querySelector('.ant-alert-error')).toBeNull()
    expect(screen.queryByTestId('params-refetch-error')).not.toBeInTheDocument()

    // 下一 tick 重试成功 → 照常恢复
    mockedGetRunMovies.mockResolvedValueOnce(SUMMARY)
    rerender(<ClosedEvalMovieTable runId={RUN_ID} refreshTick={2} />)
    await waitFor(() => expect(mockedGetRunMovies).toHaveBeenCalledTimes(3))
    expect(screen.getByText('tt0000001')).toBeInTheDocument()
    expect(screen.getByText('P@8(θ0.2)')).toBeInTheDocument()
  })

  // ---------- 整库直选 run（closed-direct-select 2026-12-20） ----------

  it('direct：整体漏斗块换成说明文字，不渲染漏斗计数', async () => {
    render(<ClosedEvalMovieTable runId={RUN_ID} direct />)
    expect(await screen.findByTestId('run-funnel-direct')).toHaveTextContent('整库直选 run')
    expect(screen.queryByTestId('run-funnel')).not.toBeInTheDocument()
    // SUMMARY 两片带 funnel 计数（不是缺数据）：五计数、条形图、存活率与覆盖率
    // 说明都不出，也不走「无解剖数据」的旧 run 说明
    expect(screen.queryByTestId('run-funnel-absent')).not.toBeInTheDocument()
    expect(screen.queryByTestId('run-funnel-recall')).not.toBeInTheDocument()
    expect(screen.queryByTestId('bar-row-召回')).not.toBeInTheDocument()
    expect(screen.queryByTestId('run-funnel-survival')).not.toBeInTheDocument()
    expect(screen.queryByTestId('run-funnel-coverage')).not.toBeInTheDocument()
    // 主表照常
    expect(screen.getByText('tt0000001')).toBeInTheDocument()
  })

  it('direct：诊断抽屉的管线漏斗条形图换成说明文字，只保留批次信息，踪迹表照常显示', async () => {
    mockedGetRunMovieDetail.mockResolvedValue(DETAIL)
    render(<ClosedEvalMovieTable runId={RUN_ID} showOverallFunnel={false} direct />)
    await screen.findByText('tt0000001')
    openDrawerFor('tt0000001')
    await openTraceTab()
    const note = await screen.findByTestId('detail-funnel-direct')
    expect(note).toHaveTextContent(/批次/)
    expect(screen.queryByTestId('detail-funnel')).not.toBeInTheDocument()
    expect(screen.getByTestId('detail-trace')).toBeInTheDocument()
    // 批次信息取该片 trace 的计数（FUNNEL：批次 2、解析重试 1）；门控丢弃 / 挂载
    // 失败 / 上限截断 / 编造 / 输出上限各计数不出
    expect(note).toHaveTextContent('批次 2（解析重试 1）')
    expect(note).not.toHaveTextContent(/门控丢弃|挂载失败|上限截断|编造|输出上限/)
    // 踪迹表照常：五个候选按服务端序出齐
    const trace = screen.getByTestId('detail-trace')
    expect(trace.querySelectorAll('.ant-table-tbody tr.ant-table-row')).toHaveLength(5)
    expect(within(trace).getByText('保留候选')).toBeInTheDocument()
    // 报告页复用（showOverallFunnel=false）时表内不出整体说明——报告页自带一处
    expect(screen.queryByTestId('run-funnel-direct')).not.toBeInTheDocument()
  })
})
