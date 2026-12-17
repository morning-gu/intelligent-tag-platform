// 覆盖开放评测的选片与起跑、历史、达上限口径提示、轮询和报告交互。
// 多进行中 run（eval-concurrent-runs 2026-12-14）：全形态合计 cap 由后端
// 409 把关——running 行存在（自有或闭环侧峰值探测）时起跑按钮不再禁用、
// busyHint 改达上限口径的并列计数提示（不再声称「互斥」）；挂载采纳
// filter 全部 running 行 → 多卡渲染（run-a/run-b 各自成卡，进度/按钮按
// run 喂数，每卡独立取消）；单定时器多 run 轮询（tick 逐 id getOpenRun）；
// D7=A 共享报告面板：终态翻终态快照只对当前报告视图的 run 生效（非视图
// run 的终态不动报告面板）。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import OpenEval from './OpenEval'
import { ApiError } from '../../api/client'
import { fetchOpenGenerationBatchDefaults } from '../../api/openGenerationBatch'
import { listRuns, type MovieRef, type RunStatus, type RunSummary } from '../../api/eval'
import {
  cancelOpenRun,
  deleteOpenRun,
  retryOpenRun,
  rereviewOpenRun,
  getOpenDatasetRoot,
  getOpenReport,
  getOpenRun,
  listOpenDirectories,
  listOpenMovies,
  listOpenRuns,
  setOpenDatasetRoot,
  startOpenRun,
  type OpenEvalReport,
  type OpenRunSummary,
} from '../../api/evalOpen'

vi.mock('../../api/evalOpen', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/evalOpen')>()
  return {
    ...actual,
    listOpenDirectories: vi.fn(),
    listOpenMovies: vi.fn(),
    getOpenDatasetRoot: vi.fn(),
    setOpenDatasetRoot: vi.fn(),
    startOpenRun: vi.fn(),
    listOpenRuns: vi.fn(),
    getOpenRun: vi.fn(),
    cancelOpenRun: vi.fn(),
    deleteOpenRun: vi.fn(),
    retryOpenRun: vi.fn(),
    rereviewOpenRun: vi.fn(),
    getOpenReport: vi.fn(),
  }
})

// 闭环 listRuns 探测消费（closedBusyRunId 峰值探测喂达上限口径的并列计数
// 提示——全形态合计 cap 语义下不再是「互斥」契约）
vi.mock('../../api/eval', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/eval')>()
  return {
    ...actual,
    listRuns: vi.fn(),
  }
})

vi.mock('../../api/openGenerationBatch', () => ({ fetchOpenGenerationBatchDefaults: vi.fn() }))

const mockedListOpenMovies = vi.mocked(listOpenMovies)
const mockedGetOpenDatasetRoot = vi.mocked(getOpenDatasetRoot)
const mockedSetOpenDatasetRoot = vi.mocked(setOpenDatasetRoot)
const mockedStartOpenRun = vi.mocked(startOpenRun)
const mockedListOpenRuns = vi.mocked(listOpenRuns)
const mockedGetOpenRun = vi.mocked(getOpenRun)
const mockedCancelOpenRun = vi.mocked(cancelOpenRun)
const mockedDeleteOpenRun = vi.mocked(deleteOpenRun)
const mockedRetryOpenRun = vi.mocked(retryOpenRun)
const mockedGetOpenReport = vi.mocked(getOpenReport)
const mockedListRuns = vi.mocked(listRuns)

// ---------- 夹具（与后端 DatasetInfoOut / MovieRefOut / OpenRunSummaryOut 契约同形） ----------

const MOVIES: MovieRef[] = [
  { tt: 'tt0000001', title: '铁道游击队' },
  { tt: 'tt0000002', title: '高山下的花环' },
  { tt: 'tt0000003', title: '芙蓉镇' },
]

/** 历史三行：succeeded（五指标齐全）/ cancelled（五指标 null→暂无）/
 * interrupted（进度与指标全 null→暂无）。 */
const RUNS_HISTORY: OpenRunSummary[] = [
  {
    run_id: 'run-20261120-100000-ab12',
    dataset_id: 'genome-scores',
    status: 'succeeded',
    done: 30,
    total: 30,
    failed: 2,
    started_at: '2026-11-20T10:00:00',
    finished_at: '2026-11-20T11:30:00',
    error: null,
    pass_rate: 0.66,
    new_pass: 0.8,
    hit_pass: 0.72,
    three_high: 0.25,
    new_ratio: 0.21,
  },
  {
    run_id: 'run-20261119-090000-cd34',
    dataset_id: 'genome-scores',
    status: 'cancelled',
    done: 12,
    total: 30,
    failed: 0,
    started_at: '2026-11-19T09:00:00',
    finished_at: '2026-11-19T10:05:00',
    error: null,
    pass_rate: null,
    new_pass: null,
    hit_pass: null,
    three_high: null,
    new_ratio: null,
  },
  {
    run_id: 'run-20261118-080000-ef56',
    dataset_id: null,
    status: 'interrupted',
    done: null,
    total: null,
    failed: null,
    started_at: null,
    finished_at: null,
    error: null,
    pass_rate: null,
    new_pass: null,
    hit_pass: null,
    three_high: null,
    new_ratio: null,
  },
]

/** 挂载历史里发现的活跃 run 行（运行中无报告，五指标 null；终态时刻未到）。 */
const RUNNING_SUMMARY: OpenRunSummary = {
  run_id: 'run-20261121-120000-xy90',
  dataset_id: 'genome-scores',
  status: 'running',
  done: 8,
  total: 30,
  failed: 1,
  started_at: '2026-11-21T12:00:00',
  finished_at: null,
  error: null,
  pass_rate: null,
  new_pass: null,
  hit_pass: null,
  three_high: null,
  new_ratio: null,
}

/** 轮询推进的 succeeded 终态行（done=30 与 cancelled 行的 12/30 区分定位）。 */
const SUCCEEDED_SUMMARY: OpenRunSummary = {
  ...RUNNING_SUMMARY,
  status: 'succeeded',
  done: 30,
  failed: 2,
  finished_at: '2026-11-21T13:30:00',
  pass_rate: 0.66,
  new_pass: 0.8,
  hit_pass: 0.72,
  three_high: 0.25,
  new_ratio: 0.21,
}

/** 轮询推进的 failed 终态行（worker 收敛异常兜底终态——TERMINAL_STATUSES
 * 必含，closed 第 11 轮教训）。 */
const FAILED_SUMMARY: OpenRunSummary = {
  ...RUNNING_SUMMARY,
  status: 'failed',
  done: 14,
  error: 'RuntimeError: 收敛循环异常',
}

/** getOpenRun 轮询中的进度快照（与 RUNNING_SUMMARY 同 run）。 */
const RUNNING_STATUS: RunStatus = {
  run_id: 'run-20261121-120000-xy90',
  status: 'running',
  done: 8,
  total: 30,
  failed: 1,
  started_at: '2026-11-21T12:00:00',
  finished_at: null,
  error: null,
}

/** getOpenRun 的 succeeded 终态快照（轮询推进的落点）。 */
const SUCCEEDED_STATUS: RunStatus = {
  ...RUNNING_STATUS,
  status: 'succeeded',
  done: 30,
  failed: 2,
}

/** getOpenRun 的 failed 终态快照（worker 收敛异常兜底态，轮询必须收束）。 */
const FAILED_STATUS: RunStatus = {
  ...RUNNING_STATUS,
  status: 'failed',
  done: 14,
  error: 'RuntimeError: 收敛循环异常',
}

/** 多活跃 run 夹具（eval-concurrent-runs 2026-12-14）：两行 running 挂载
 * 采纳——run-a/run-b 各自成卡；done/failed 取互异值以断言进度按卡喂数。 */
const RUNNING_SUMMARY_A: OpenRunSummary = {
  ...RUNNING_SUMMARY,
  run_id: 'run-a',
  done: 3,
  failed: 0,
}
const RUNNING_SUMMARY_B: OpenRunSummary = {
  ...RUNNING_SUMMARY,
  run_id: 'run-b',
  done: 5,
  failed: 1,
}
const RUNNING_STATUS_A: RunStatus = { ...RUNNING_STATUS, run_id: 'run-a', done: 3, failed: 0 }
const RUNNING_STATUS_B: RunStatus = { ...RUNNING_STATUS, run_id: 'run-b', done: 5, failed: 1 }
/** 双 run 终态快照（D7=A 用例：两 run 同拍到终态，报告只刷新视图内那个）。 */
const SUCCEEDED_STATUS_A: RunStatus = { ...RUNNING_STATUS_A, status: 'succeeded', done: 30 }
const SUCCEEDED_STATUS_B: RunStatus = { ...RUNNING_STATUS_B, status: 'succeeded', done: 30 }

/** 闭环侧活跃 run 行（closedBusyRunId 峰值探测的发现源——达上限口径
 * busyHint 的闭环分支喂数）。 */
const CLOSED_RUNNING_SUMMARY: RunSummary = {
  run_id: 'run-closed-20261121-090000-zz77',
  dataset_id: 'genome-scores',
  status: 'running',
  done: 5,
  total: 30,
  failed: 0,
  started_at: '2026-11-21T09:00:00',
  finished_at: null,
  error: null,
  input_modality: 'plot_dialogue_frame',
  // 记录行五指标（schema v2）：运行中无报告 → 全 null（None≠0「暂无」）
  p10: null,
  r10: null,
  r10_n_valid: null,
  p10_n3: null,
  r10_n3: null,
  ndcg10_graded: null,
}

/** getOpenReport 成功夹具（与后端 assemble_open_report 键逐一镜像）。 */
const REPORT: OpenEvalReport = {
  schema_version: 4, status: 'succeeded', source_run_id: null,
  banner: ['部分运行：cancelled/aborted/failed 或 done<total 的 run 不可与全量横比'],
  sample_accounting: { total: 30, ok: 28, failed: 2, review_failed: 1 },
  summary: {
    total_tags: 120,
    reviewed_tags: 110, passed_tags: 96, judged_tags: 110, review_pending: 0,
    hits: 80,
    new_words: 40,
    new_ratio: 0.33,
    pass_rate: 0.75,
    new_pass: 0.8,
    hit_pass: 0.72,
    review_missing: 3,
    metrics: {
      total_tags: 110,
      evaluated_tags: 110,
      min_score: 1, max_score: 5,
      coverage: 1,
      joint_high_rate: 0.4,
      three_dimension_high_rate: 0.25,
      undetermined_tags: 4,
      undetermined_rate: 0.036,
      relevance: { evaluated_tags: 110, average: 3.2, high_rate: 0.5,
        distribution: [2, 5, 18, 40, 45], undetermined: 4, undetermined_rate: 0.036 },
      semantics: { evaluated_tags: 110, average: 3.0, high_rate: 0.4,
        distribution: [1, 4, 25, 45, 35], undetermined: 2, undetermined_rate: 0.018 },
      value: { evaluated_tags: 110, average: 2.6, high_rate: 0.3,
        distribution: [3, 10, 35, 37, 25], undetermined: 1, undetermined_rate: 0.009 },
    },
  },
  produced_stats: {
    counts: [{ tt: 'tt0000001', hits: 14, new_words: 5 }],
    min: 8,
    median: 15.5,
    max: 30,
  },
  judge: {
    funnel: {
      raw: 120, merged: 47, verdicts: 45, judge_passed: 40, rank_kept: 19, final: 7,
      merge_keep_rate: 47 / 120, judge_coverage: 45 / 47, judge_pass_rate: 40 / 47,
      judge_pass_rate_scored: 40 / 45, rank_keep_rate: 19 / 40, dir_mount_rate: 7 / 19,
      final_keep_rate: 7 / 47,
    },
    scores: {
      relevance: { n: 47, average: 3.4, distribution: [1, 3, 8, 15, 20], null: 2 },
      semantics: { n: 49, average: 3.1, distribution: [0, 2, 10, 20, 17], null: 0 },
      value: { n: 49, average: 2.8, distribution: [2, 6, 15, 16, 10], null: 0 },
    },
    dropped: { 'judge 评分未过线（value=1 < 2）': 3 },
    bands: { duplicate: 30, suspect: 5, new: 4 },
  },
  calibre: {
    llm_model: 'qwen3.8-27b',
    embedding_model: 'bge-m3',
    prompt_version: 'open-v1-rewrite',
    review_model: 'qwen3.8-27b',
    review_same_model: true,
    review_prompt_version: 'open-review-v2',
    library_version: 'lib-v3',
    dataset_id: 'genome-scores',
    modalities: ['script', 'dialogue'],
  },
  movies: [
    {
      tt: 'tt0000001',
      title: '铁道游击队',
      ok: true,
      error: null,
      review_error: null,
      elapsed_ms: 4210,
      n_hits: 1,
      n_new_words: 1,
      hits: [
        {
          tag_id: 't1',
          tag_name: '悬疑',
          desc: '悬念驱动的叙事',
          candidate_id:'id',target_type:'content',target_id:'tt1',
          judge_reference: { relevance: 4, semantics: 3, value: 3, relevance_reason: 'judge 依据',evidence_scene_ids:['s'] },
          review: {
            pass: true,
            relevance: { score: 4, reason: '场景有据' },
            semantics: { score: 3, reason: '名称清晰' },
            value: { score: 3, reason: '有区分度' },
            reason: '场景有据；名称清晰；有区分度',
            evaluated: true, evidence_scene_ids: ['scene_1'],
          },
        },
      ],
      new_words: [
        {
          name: '新词甲',
          desc: '通用释义',
          candidate_id:'id',target_type:'content',target_id:'tt1',
          judge_reference: null,
          review: {
            pass: false,
            relevance: { score: 2, reason: '限定缺失' },
            semantics: { score: 3, reason: '名称清晰' },
            value: { score: 2, reason: '普通类目' },
            reason: '限定缺失；名称清晰；普通类目',
            evaluated: true, evidence_scene_ids: [],
          },
        },
      ],
      pass_rate: 0.5,
      new_pass: 0,
      hit_pass: 1,
      review_missing: 0, review_pending: 0,
      metrics: null,
    },
  ],
  failed_movies: [{ tt: 'tt0000003', error: 'RuntimeError: produce 失败' }],
  review_failed_movies: [{ tt: 'tt0000002', review_error: 'ReviewRequestError: 评审端点超时' }],
  warnings: ['评审失败 1 部，已整体排除出通过率'],
}

// ---------- mock 装配与查询辅助 ----------

/** 无活跃 run 的常规桩：open 目录/历史与 closed 活跃探测（空闲）齐备。 */
function mockIdleApis() {
  mockedListOpenRuns.mockResolvedValue(RUNS_HISTORY)
  mockedGetOpenDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
  mockedListRuns.mockResolvedValue([])
}

/** 挂载历史含 open 活跃 run 的桩（轮询由页面自行接管——立即首拉）。 */
function mockActiveRunApis() {
  mockedListOpenRuns.mockResolvedValue([RUNNING_SUMMARY])
  mockedGetOpenDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
  mockedListRuns.mockResolvedValue([])
  mockedGetOpenRun.mockResolvedValue(RUNNING_STATUS)
}

/** 双活跃 run 桩（eval-concurrent-runs 2026-12-14）：挂载历史两行 running
 * （filter 全采纳），getOpenRun 按 id 回对应 running 快照。 */
function mockTwoActiveRunApis() {
  mockedListOpenRuns.mockResolvedValue([RUNNING_SUMMARY_A, RUNNING_SUMMARY_B])
  mockedGetOpenDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
  mockedListRuns.mockResolvedValue([])
  mockedGetOpenRun.mockImplementation((id: string) =>
    Promise.resolve(id === 'run-a' ? RUNNING_STATUS_A : RUNNING_STATUS_B))
}

/** 打开「新建评测」右侧抽屉。 */
function openNewEvalDrawer() {
  fireEvent.click(screen.getByRole('button', { name: '新建评测' }))
}

/** 打开顶部「切换目录」气泡。 */
function openRootPopover() {
  fireEvent.click(screen.getByRole('button', { name: '切换目录' }))
}

/** 起跑前置：等数据集根挂载预填（dataset_root 进载荷的前提）+ 填标签库
 * xlsx 路径（表单必填项——留空被校验拦下不发请求）。 */
async function fillStartPaths(library = '/cache/library.xlsx') {
  await screen.findAllByText(/当前生效：\/cache\/MovieTags/)
  fireEvent.change(screen.getByRole('textbox', { name: '标签库 xlsx 路径' }), {
    target: { value: library },
  })
}

beforeEach(() => {
  vi.mocked(fetchOpenGenerationBatchDefaults).mockReset().mockResolvedValue({
    scenes: 4, directories: 3, characters: 1, web_memes_enabled: false, modalities: ['dialogue', 'script'],
  })
  mockedListOpenMovies.mockReset()
  mockedGetOpenDatasetRoot.mockReset()
  mockedSetOpenDatasetRoot.mockReset()
  mockedStartOpenRun.mockReset()
  mockedListOpenRuns.mockReset()
  mockedGetOpenRun.mockReset()
  mockedCancelOpenRun.mockReset()
  mockedDeleteOpenRun.mockReset()
  mockedRetryOpenRun.mockReset()
  mockedGetOpenReport.mockReset()
  mockedListRuns.mockReset()
  localStorage.clear()
})

afterEach(() => {
  vi.clearAllMocks()
})

// ---------- 用例 ----------

describe('OpenEval 开放评测页', () => {
  it('挂载拉取生效目录与历史：表单骨架 + 四项历史指标，null 一律「暂无」', async () => {
    mockIdleApis()
    render(<OpenEval />)

    // 摘要列头（历史满分率可读，但页面不再展示）
    expect(screen.getByText('评审通过率')).toBeInTheDocument()
    expect(screen.getByText('新词通过率')).toBeInTheDocument()
    expect(screen.getByText('命中通过率')).toBeInTheDocument()
    expect(screen.getByText('新词占比')).toBeInTheDocument()
    expect(screen.queryByText('三维满分率')).not.toBeInTheDocument()

    // succeeded 行出现即证明挂载历史拉取完成
    const okRow = (await screen.findByText('2026-11-20 10:00:00')).closest('tr')!
    expect(mockedListOpenRuns).toHaveBeenCalledTimes(1)
    expect(mockedListRuns).toHaveBeenCalledTimes(1) // 同周期 closed 活跃探测
    expect(okRow).toHaveTextContent('genome-scores')
    expect(okRow).toHaveTextContent('已成功')
    expect(okRow).toHaveTextContent('30/30')
    expect(okRow).toHaveTextContent('0.66')
    expect(okRow).toHaveTextContent('0.8')
    expect(okRow).toHaveTextContent('0.72')
    expect(okRow).toHaveTextContent('0.21')
    expect(okRow).not.toHaveTextContent('0.25')

    // cancelled 行：12/30、失败 0，四项指标 null → 暂无
    const cancelledRow = screen.getByText('2026-11-19 09:00:00').closest('tr')!
    expect(cancelledRow).toHaveTextContent('已取消')
    expect(cancelledRow).toHaveTextContent('12/30')
    expect(within(cancelledRow).getAllByText('暂无')).toHaveLength(4)

    // interrupted 行（全 null 行以状态 Tag 文案定位）：
    // 时间/结束时间/数据集/影片数 + 四项指标 → 8 个「暂无」
    const interruptedRow = screen.getByText('已中断').closest('tr')!
    expect(interruptedRow).toHaveTextContent('已中断')
    expect(within(interruptedRow).getAllByText('暂无')).toHaveLength(8)
    expect(okRow).toHaveTextContent('2026-11-20 11:30:00')

    // 页面顶栏入口与数据集根展示
    expect(screen.getByRole('button', { name: '新建评测' })).toBeInTheDocument()
    expect(screen.getByText('评测历史')).toBeInTheDocument()
    expect(screen.getByText(/当前生效：\/cache\/MovieTags/)).toBeInTheDocument()
    // 打开切换目录气泡与新建评测抽屉验证表单骨架
    openRootPopover()
    expect(await screen.findByRole('textbox', { name: '数据集根路径' })).toBeInTheDocument()
    openNewEvalDrawer()
    expect(await screen.findByRole('spinbutton', { name: '模型请求并发度' })).toHaveValue('4')
    expect(screen.queryByRole('textbox', { name: 'θ 网格' })).not.toBeInTheDocument()
  })

  it('按生产配置默认勾选影片模态，提交本次选择', async () => {
    mockIdleApis()
    mockedStartOpenRun.mockResolvedValue({ run_id: 'run-20261121-120000-xy90' })
    // 本用例只断言载荷：受理后的立即首拉给终态，轮询即止（不留活定时器跨卸载）
    mockedGetOpenRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<OpenEval />)
    await screen.findByText('2026-11-20 10:00:00')
    openNewEvalDrawer()
    expect(screen.queryByRole('combobox', { name: '数据集' })).not.toBeInTheDocument()
    const script = screen.getByRole('checkbox', { name: '剧本' })
    const dialogue = screen.getByRole('checkbox', { name: '台词' })
    const video = screen.getByRole('checkbox', { name: '关键帧' })
    await waitFor(() => expect(script).toBeChecked())
    expect(dialogue).toBeChecked()
    expect(video).not.toBeChecked()

    fireEvent.click(script)
    fireEvent.click(dialogue)
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))
    expect(await screen.findByText('请至少选择一种影片模态')).toBeInTheDocument()
    expect(mockedStartOpenRun).not.toHaveBeenCalled()

    fireEvent.click(video)

    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartOpenRun).toHaveBeenCalledTimes(1))
    expect(mockedStartOpenRun).toHaveBeenCalledWith({
      movies: { mode: 'preset30' },
      modalities: ['video'],
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
    })
  })

  it('起跑：标签库 xlsx 路径留空被表单必填校验拦下（不发请求）', async () => {
    mockIdleApis()
    render(<OpenEval />)
    await screen.findByText('2026-11-20 10:00:00')

    openNewEvalDrawer()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    expect(await screen.findByText('请填写标签库 xlsx 文件路径')).toBeInTheDocument()
    expect(mockedStartOpenRun).not.toHaveBeenCalled()
  })

  it('起跑 422：表单区 Alert 透出后端明细，不进进行中卡片', async () => {
    mockIdleApis()
    mockedStartOpenRun.mockRejectedValue(
      new ApiError(422, '标签库文件不存在：/cache/library.xlsx'))
    render(<OpenEval />)
    await screen.findByText('2026-11-20 10:00:00')

    openNewEvalDrawer()
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    // 422 明细（库文件不存在/解析失败/根非目录）在表单区透出
    expect(await screen.findByText('起跑输入校验失败')).toBeInTheDocument()
    expect(screen.getByText('标签库文件不存在：/cache/library.xlsx')).toBeInTheDocument()
    expect(screen.queryByText(/已完成\s*\d+\s*\/\s*\d+/)).not.toBeInTheDocument()
    // 起跑按钮仍可用（修正输入后可重试）
    expect(screen.getByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()
  })

  it('起跑只显示并提交适用于开放生成的生产策略选项', async () => {
    mockIdleApis()
    vi.mocked(listOpenDirectories).mockImplementation(async path =>
      path === '/cache/first.xlsx' ? [{ value: 'old', label: '旧目录' }]
        : [{ value: 'dir_theme', label: '内容 / 主题' }])
    mockedStartOpenRun.mockResolvedValue({ run_id: 'run-20261121-120000-xy90' })
    // 本用例只断言载荷：受理后的立即首拉给终态，轮询即止
    mockedGetOpenRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<OpenEval />)
    expect(screen.queryByRole('checkbox', { name: '允许生成新词' })).not.toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: '每目录最大新词数' })).not.toBeInTheDocument()
    openNewEvalDrawer()
    expect(screen.getByRole('combobox', { name: '标签目录' })).toBeDisabled()
    await fillStartPaths('/cache/first.xlsx')
    await waitFor(() => expect(screen.getByRole('combobox', { name: '标签目录' })).toBeEnabled())
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '标签目录' }))
    fireEvent.click(await screen.findByTitle('旧目录'))
    fireEvent.keyDown(screen.getByRole('combobox', { name: '标签目录' }), { key: 'Escape', keyCode: 27 })
    await fillStartPaths()
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '标签目录' }))
    await waitFor(() => expect(listOpenDirectories).toHaveBeenCalledWith('/cache/library.xlsx'))
    fireEvent.click(await screen.findByTitle('内容 / 主题'))
    expect(screen.queryByRole('spinbutton', { name: '最大标签数' })).not.toBeInTheDocument()
    const sceneBatch = await screen.findByRole('spinbutton', { name: '每批场景数（j）' })
    const directoryBatch = screen.getByRole('spinbutton', { name: '每批目录数（k）' })
    const characterBatch = screen.getByRole('spinbutton', { name: '每批角色数' })
    expect(sceneBatch).toHaveAttribute('placeholder', '默认 4')
    expect(directoryBatch).toHaveAttribute('placeholder', '默认 3')
    expect(characterBatch).toHaveAttribute('placeholder', '默认 1')
    const webSearch = screen.getByRole('switch', { name: '开启网络热梗搜索' })
    const qianfan = screen.getByRole('radio', { name: '千帆' })
    const bocha = screen.getByRole('radio', { name: '博查' })
    expect(webSearch).not.toBeChecked()
    expect(bocha).toBeChecked()
    expect(qianfan).toBeDisabled()
    expect(bocha).toBeDisabled()
    fireEvent.click(webSearch)
    expect(qianfan).toBeEnabled()
    expect(bocha).toBeEnabled()
    expect(bocha).toBeChecked()
    expect(qianfan).not.toBeChecked()
    fireEvent.change(sceneBatch, { target: { value: '2' } })
    fireEvent.change(directoryBatch, { target: { value: '5' } })
    fireEvent.change(characterBatch, { target: { value: '3' } })
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))
    await waitFor(() => expect(mockedStartOpenRun).toHaveBeenCalledWith(expect.objectContaining({
      policy: { dir_ids: ['dir_theme'] },
      generation_batch: { scenes: 2, directories: 5, characters: 3 },
      web_memes_enabled: true,
      web_memes_provider: 'bocha',
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
    })))
  })

  it('自定义影片集：listOpenMovies 拉清单，选中 tt 进载荷 ids', async () => {
    mockIdleApis()
    mockedListOpenMovies.mockResolvedValue(MOVIES)
    mockedStartOpenRun.mockResolvedValue({ run_id: 'run-20261121-120000-xy90' })
    // 本用例只断言载荷：受理后的立即首拉给终态，轮询即止
    mockedGetOpenRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<OpenEval />)
    await screen.findByText('2026-11-20 10:00:00')

    openNewEvalDrawer()
    fireEvent.click(screen.getByRole('radio', { name: '自定义' }))

    await waitFor(() => expect(mockedListOpenMovies).toHaveBeenCalledWith('/cache/MovieTags'))
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '影片清单' }))
    fireEvent.click(await screen.findByTitle('铁道游击队'))
    fireEvent.click(await screen.findByTitle('高山下的花环'))

    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartOpenRun).toHaveBeenCalledTimes(1))
    expect(mockedStartOpenRun).toHaveBeenCalledWith({
      movies: { mode: 'custom', ids: ['tt0000001', 'tt0000002'] },
      modalities: ['dialogue', 'script'],
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
    })
  })

  it('closed 活跃（峰值探测）→ 起跑不再预判禁用（cap 由后端 409 把关）+ 达上限口径并列计数提示', async () => {
    mockIdleApis()
    mockedListRuns.mockResolvedValue([CLOSED_RUNNING_SUMMARY])
    render(<OpenEval />)
    await screen.findByText('2026-11-20 10:00:00')

    openNewEvalDrawer()
    const startButton = await screen.findByRole('button', { name: /起\s*跑/ })
    // 并发准入由后端全形态合计 cap 把关：前端不再因 closed 活跃禁跑
    expect(startButton).not.toBeDisabled()
    // busyHint 达上限口径（并列计数——closed run 也计入全形态合计，不再互斥）
    expect(screen.getByText(/并发评测 run 达上限后起跑将被拒绝/)).toBeInTheDocument()
    expect(screen.getByText(/当前进行中 1 个：闭环评测 run-closed-20261121-090000-zz77/)).toBeInTheDocument()
    expect(screen.queryByText(/互斥/)).not.toBeInTheDocument()
    // 服务端 cap 拒绝（409）→ 后端 detail（上限 N + 活跃 ids）经既有错误
    // 提示透出；按钮保持可重试
    mockedStartOpenRun.mockRejectedValue(
      new ApiError(409, '并发评测 run 已达上限 4（全形态合计）：run-closed-20261121-090000-zz77'))
    await fillStartPaths()
    fireEvent.click(startButton)
    expect(
      await screen.findByText(/并发评测 run 已达上限 4（全形态合计）/),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()
  })

  it('open 活跃（挂载从历史发现）→ 进行中卡片 + 起跑不再禁用 + 达上限口径提示 + 取消按钮', async () => {
    mockActiveRunApis()
    mockedGetOpenRun.mockResolvedValue({
      ...RUNNING_STATUS,
      request_progress: {
        concurrency: 8, inflight: 5, queued: 2, retries: 1,
        movies: { tt1: { stage: 'judge', stages: { judge: { done: 3, total: 5, retries: 1, retried: 0 } } } },
      },
    })
    render(<OpenEval />)
    expect(await screen.findByText('在途请求 5 / 8')).toBeInTheDocument()
    expect(screen.getByText(/生产评分 3 \/ 5/)).toBeInTheDocument()
    expect(screen.getByText(/恢复 0 \/ 1/)).toBeInTheDocument()

    expect(await screen.findByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /取\s*消/ })).toBeInTheDocument()
    openNewEvalDrawer()
    const startButton = await screen.findByRole('button', { name: /起\s*跑/ })
    // 并发准入由后端全形态合计 cap 把关：前端不再因自有活跃 run 禁跑
    expect(startButton).not.toBeDisabled()
    // busyHint 达上限口径（并列计数，列出本页进行中 run）
    expect(screen.getByText(/并发评测 run 达上限后起跑将被拒绝/)).toBeInTheDocument()
    expect(screen.getByText(/当前进行中 1 个：run-20261121-120000-xy90/)).toBeInTheDocument()
    expect(screen.queryByText(/结束后才能再次起跑/)).not.toBeInTheDocument()
    expect(screen.queryByText(/互斥/)).not.toBeInTheDocument()
  })

  it('open 活跃：实时报告按钮取 live 报告并标注评审进行中', async () => {
    mockActiveRunApis()
    mockedGetOpenReport.mockResolvedValue({ ...REPORT, status: 'running' })
    render(<OpenEval />)
    expect(await screen.findByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '实时报告' }))
    expect(
      await screen.findByText(/评测报告：run-20261121-120000-xy90（评审进行中…）/),
    ).toBeInTheDocument()
    expect(mockedGetOpenReport).toHaveBeenCalledWith('run-20261121-120000-xy90')
  })

  it('取消：点击后调用 cancelOpenRun(run_id) 并提示受理', async () => {
    mockActiveRunApis()
    mockedCancelOpenRun.mockResolvedValue({ ok: true })
    render(<OpenEval />)
    expect(await screen.findByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /取\s*消/ }))

    await waitFor(() =>
      expect(mockedCancelOpenRun).toHaveBeenCalledWith('run-20261121-120000-xy90'),
    )
    expect(await screen.findByText(/已请求取消/)).toBeInTheDocument()
  })

  // ---------- 多进行中 run（eval-concurrent-runs 2026-12-14） ----------

  it('多进行中卡：历史两行 running → 两张卡各自渲染（标题/进度/两按钮按 run 喂数）', async () => {
    mockTwoActiveRunApis()
    render(<OpenEval />)

    // 两张卡各自出现（旧单 activeRun 形态下第二行 running 会被丢弃）
    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
    expect(screen.getByText('进行中：run-b')).toBeInTheDocument()
    // 进度文案按卡喂数（夹具 done/failed 互异）
    expect(screen.getByText('已完成 3 / 30，失败 0')).toBeInTheDocument()
    expect(screen.getByText('已完成 5 / 30，失败 1')).toBeInTheDocument()
    // 每卡各自的「实时报告」与「取消」按钮
    expect(screen.getAllByRole('button', { name: /实时报告/ })).toHaveLength(2)
    expect(screen.getAllByRole('button', { name: /取\s*消/ })).toHaveLength(2)
  })

  it('挂载采纳多个 running 行（filter）：两卡出现且双双进入轮询', async () => {
    mockTwoActiveRunApis()
    render(<OpenEval />)

    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
    expect(screen.getByText('进行中：run-b')).toBeInTheDocument()
    // 采纳 = 两个 run 都接管轮询（页面刷新不丢其余活跃卡）
    await waitFor(() => {
      expect(mockedGetOpenRun).toHaveBeenCalledWith('run-a')
      expect(mockedGetOpenRun).toHaveBeenCalledWith('run-b')
    })
  })

  it('每卡独立取消：点第二张卡的「取消」→ cancelOpenRun 以该卡 run_id 调用', async () => {
    mockTwoActiveRunApis()
    mockedCancelOpenRun.mockResolvedValue({ ok: true })
    render(<OpenEval />)
    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()

    const cardB = screen.getByText('进行中：run-b').closest('section')!
    fireEvent.click(within(cardB).getByRole('button', { name: /取\s*消/ }))

    // 只调了 run-b（不是首卡 run-a）；toast 断言用 findAllByText 容前序残留
    await waitFor(() => expect(mockedCancelOpenRun).toHaveBeenCalledTimes(1))
    expect(mockedCancelOpenRun).toHaveBeenCalledWith('run-b')
    expect((await screen.findAllByText(/已请求取消/)).length).toBeGreaterThan(0)
  })

  it('终态报告刷新仅对当前报告视图 run 生效（D7=A）：非视图的 run-b 终态不动报告面板', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockTwoActiveRunApis()
      // 首开实时报告（running）→ 视图 run 离开活跃集合后的自刷新翻终态快照
      mockedGetOpenReport.mockResolvedValueOnce({ ...REPORT, status: 'running' })
        .mockResolvedValue(REPORT)
      render(<OpenEval />)
      expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
      expect(screen.getByText('进行中：run-b')).toBeInTheDocument()

      // 点 run-a 卡的「实时报告」→ 共享报告面板切到 run-a（run-b 不在）
      const cardA = screen.getByText('进行中：run-a').closest('section')!
      fireEvent.click(within(cardA).getByRole('button', { name: /实时报告/ }))
      expect(
        await screen.findByText(/评测报告：run-a（评审进行中…）/),
      ).toBeInTheDocument()

      // 两 run 同拍到终态：单定时器 tick 逐 run 拉取、双双收束
      mockedGetOpenRun.mockImplementation((id: string) =>
        Promise.resolve(id === 'run-a' ? SUCCEEDED_STATUS_A : SUCCEEDED_STATUS_B))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })

      // 报告面板仍指向 run-a 且翻到终态快照（「评审进行中」标注消失）；
      // run-b 的终态不开/不动报告（报告不被覆盖）
      await waitFor(() => {
        expect(screen.queryByText(/评审进行中…/)).not.toBeInTheDocument()
      })
      expect(screen.getByText(/评测报告：run-a/)).toBeInTheDocument()
      expect(screen.queryByText(/评测报告：run-b/)).not.toBeInTheDocument()
      expect(mockedGetOpenReport).not.toHaveBeenCalledWith('run-b')
      expect(mockedGetOpenReport).toHaveBeenCalledTimes(2)
      // 两张进行中卡均收（终态双双移除）
      expect(screen.queryByText(/进行中：run-a/)).not.toBeInTheDocument()
      expect(screen.queryByText(/进行中：run-b/)).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('轮询推进 running→succeeded：终态停表收卡片、历史刷新', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockIdleApis()
      // 挂载清单含 running 行（Once 供挂载拉取）；终态刷新翻 succeeded 行
      mockedListOpenRuns.mockResolvedValueOnce([RUNNING_SUMMARY])
        .mockResolvedValue([SUCCEEDED_SUMMARY])
      // 立即首拉 running → 下一 tick succeeded（终态）
      mockedGetOpenRun.mockResolvedValueOnce(RUNNING_STATUS)
        .mockResolvedValue(SUCCEEDED_STATUS)
      render(<OpenEval />)

      // 挂载发现 running 行 + 接管轮询（立即首拉 getOpenRun）
      await waitFor(() => expect(mockedGetOpenRun).toHaveBeenCalledTimes(1))
      expect(await screen.findByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()

      // 下一周期 getOpenRun 已 succeeded：终态 → 停表、卡片收起
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      expect(mockedGetOpenRun).toHaveBeenCalledTimes(2)
      expect(screen.queryByText(/已完成\s*8\s*\/\s*30/)).not.toBeInTheDocument()
      // 终态行经终态刷新进历史表（挂载 + 终态两次清单拉取）
      await waitFor(() => expect(mockedListOpenRuns).toHaveBeenCalledTimes(2))
      expect(screen.getByText('已成功')).toBeInTheDocument()
      openNewEvalDrawer()
      expect(await screen.findByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()

      // 终态后定时器已清：继续推进不产生新轮询
      await act(async () => {
        await vi.advanceTimersByTimeAsync(6000)
      })
      expect(mockedGetOpenRun).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('轮询收到 failed 终态（worker 兜底终态）：停止轮询、渲染「已失败」', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockIdleApis()
      mockedListOpenRuns.mockResolvedValueOnce([RUNNING_SUMMARY])
        .mockResolvedValue([FAILED_SUMMARY])
      mockedGetOpenRun.mockResolvedValueOnce(RUNNING_STATUS)
        .mockResolvedValue(FAILED_STATUS)
      render(<OpenEval />)

      await waitFor(() => expect(mockedGetOpenRun).toHaveBeenCalledTimes(1))
      expect(await screen.findByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      expect(mockedGetOpenRun).toHaveBeenCalledTimes(2)
      expect(screen.queryByText(/已完成\s*8\s*\/\s*30/)).not.toBeInTheDocument()
      openNewEvalDrawer()
      expect(await screen.findByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()
      // failed 行渲染「已失败」Tag（中文文案而非英文原文）
      const failedRow = screen.getByText('已失败').closest('tr')!
      expect(failedRow).toHaveTextContent('14/30')

      // 终态后定时器已清：继续推进不产生新轮询
      await act(async () => {
        await vi.advanceTimersByTimeAsync(6000)
      })
      expect(mockedGetOpenRun).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('运行中行的删除按钮禁用', async () => {
    mockActiveRunApis()
    render(<OpenEval />)
    expect(await screen.findByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()
    const row = screen.getByText('进行中').closest('tr')!
    expect(within(row).getByRole('button', { name: /删\s*除/ })).toBeDisabled()
  })

  it('删除终态 run：Popconfirm 确认 → deleteOpenRun + 刷新历史 + 报告卡片收起', async () => {
    mockIdleApis()
    mockedGetOpenReport.mockResolvedValue(REPORT)
    mockedDeleteOpenRun.mockResolvedValue({ ok: true })
    render(<OpenEval />)
    await screen.findByText('2026-11-20 10:00:00')
    // 先打开该 run 的报告（行点击），再删它——报告卡片应一并收起
    fireEvent.click(
      within(screen.getByText('2026-11-20 10:00:00').closest('tr')!).getByText('已成功'),
    )
    expect(
      await screen.findByText(/评测报告：run-20261120-100000-ab12/),
    ).toBeInTheDocument()
    fireEvent.click(
      within(screen.getByText('2026-11-20 10:00:00').closest('tr')!)
        .getByRole('button', { name: /删\s*除/ }),
    )
    fireEvent.click(await screen.findByRole('button', { name: /确\s*定/ }))
    await waitFor(() =>
      expect(mockedDeleteOpenRun).toHaveBeenCalledWith('run-20261120-100000-ab12'),
    )
    // 等 UI 生效而非只看 mock 调用数：报告收起是异步续体里的状态更新
    await waitFor(() => {
      expect(mockedListOpenRuns).toHaveBeenCalledTimes(2)
      expect(
        screen.queryByText(/评测报告：run-20261120-100000-ab12/),
      ).not.toBeInTheDocument()
    })
    // 删除点击不得连带触发行点击重开报告（外层 span 拦截冒泡）
    expect(mockedGetOpenReport).toHaveBeenCalledTimes(1)
  })

  it('删除失败（409 运行中）：透出后端 detail，不崩页面', async () => {
    mockIdleApis()
    mockedDeleteOpenRun.mockRejectedValue(
      new ApiError(409, '运行中的 run 不可删除（先取消或等收尾）：run-x'),
    )
    render(<OpenEval />)
    await screen.findByText('2026-11-20 10:00:00')
    fireEvent.click(
      within(screen.getByText('2026-11-20 10:00:00').closest('tr')!)
        .getByRole('button', { name: /删\s*除/ }),
    )
    fireEvent.click(await screen.findByRole('button', { name: /确\s*定/ }))
    expect(await screen.findByText(/不可删除（先取消或等收尾）/)).toBeInTheDocument()
    // 失败不刷新历史（挂载一次之外无第二次拉取）
    expect(mockedListOpenRuns).toHaveBeenCalledTimes(1)
  })

  it('行点击取报告：Task 8 报告视图渲染（note 原文 + banner 警示 + 下载五链接）', async () => {
    mockIdleApis()
    mockedGetOpenReport.mockResolvedValue(REPORT)
    render(<OpenEval />)
    await screen.findByText('2026-11-20 10:00:00')

    fireEvent.click(
      within(screen.getByText('2026-11-20 10:00:00').closest('tr')!).getByText('已成功'),
    )

    expect(await screen.findByText(/评测报告：run-20261120-100000-ab12/)).toBeInTheDocument()
    // 报告视图由 OpenEvalReport 组件接管：banner 与 warnings 警示渲染
    expect(
      await screen.findByText('评审失败 1 部，已整体排除出通过率'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('部分运行：cancelled/aborted/failed 或 done<total 的 run 不可与全量横比'),
    ).toBeInTheDocument()
    // 下载链接在「产物与口径」页签
    fireEvent.click(screen.getByRole('tab', { name: '产物与口径' }))
    expect(screen.getByRole('link', { name: 'metrics.csv' })).toHaveAttribute(
      'href',
      '/api/v1/eval/open/runs/run-20261120-100000-ab12/files/metrics.csv',
    )
    expect(mockedGetOpenReport).toHaveBeenCalledWith('run-20261120-100000-ab12')
  })

  it('行点击取报告：终态落盘非原子的 404 窗口优雅提示，不崩页面', async () => {
    mockIdleApis()
    mockedGetOpenReport.mockRejectedValue(new ApiError(404, '报告不存在或尚未生成'))
    render(<OpenEval />)
    await screen.findByText('2026-11-20 10:00:00')

    fireEvent.click(
      within(screen.getByText('2026-11-20 10:00:00').closest('tr')!).getByText('已成功'),
    )

    expect(await screen.findByText('报告生成中，稍后重试')).toBeInTheDocument()
    // 页面未被卸载：其余历史行仍在
    expect(screen.getByText('2026-11-19 09:00:00')).toBeInTheDocument()
    expect(mockedGetOpenReport).toHaveBeenCalledWith('run-20261120-100000-ab12')
  })

  it('服务重启后使用服务端返回的默认数据集目录', async () => {
    localStorage.setItem('open-eval-dataset-root', '/cache/MovieTagsV2')
    mockIdleApis()
    mockedGetOpenDatasetRoot.mockResolvedValue({ root: '/srv/current', is_default: true })
    render(<OpenEval />)

    expect(await screen.findByText('当前生效：/srv/current')).toBeInTheDocument()
    openRootPopover()
    expect(await screen.findByRole('textbox', { name: '数据集根路径' })).toHaveValue('/srv/current')
  })

  it('自定义模式改用新目录并清空原来的影片选择', async () => {
    mockIdleApis()
    mockedListOpenMovies.mockResolvedValueOnce(MOVIES).mockResolvedValueOnce([
      { tt: 'tt0000003', title: '新目录影片' },
    ])
    mockedSetOpenDatasetRoot.mockResolvedValue({ root: '/cache/Other', is_default: false })
    render(<OpenEval />)
    await screen.findByText('当前生效：/cache/MovieTags')
    openNewEvalDrawer()
    fireEvent.click(screen.getByRole('radio', { name: '自定义' }))
    fireEvent.mouseDown(await screen.findByRole('combobox', { name: '影片清单' }))
    fireEvent.click(await screen.findByTitle('铁道游击队'))

    fireEvent.change(screen.getByRole('textbox', { name: '数据集根路径' }), {
      target: { value: '/cache/Other' },
    })
    expect(screen.getByRole('button', { name: /起\s*跑/ })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: /应\s*用/ }))

    await waitFor(() => expect(mockedSetOpenDatasetRoot).toHaveBeenCalledWith('/cache/Other'))
    await waitFor(() => expect(mockedListOpenMovies).toHaveBeenCalledWith('/cache/Other'))
    expect(await screen.findAllByText('当前生效：/cache/Other')).not.toHaveLength(0)
    expect(screen.queryByText('铁道游击队')).not.toBeInTheDocument()
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '影片清单' }))
    expect(await screen.findByTitle('新目录影片')).toBeInTheDocument()
  })

  it('应用数据集根失败：400 detail 经错误提示透出，不崩页面', async () => {
    mockIdleApis()
    mockedSetOpenDatasetRoot.mockRejectedValue(
      new ApiError(400, '数据集根目录不存在或不是目录：/nope'),
    )
    render(<OpenEval />)
    await screen.findByText(/当前生效：\/cache\/MovieTags/)

    openRootPopover()
    fireEvent.change(await screen.findByRole('textbox', { name: '数据集根路径' }), {
      target: { value: '/nope' },
    })
    fireEvent.click(screen.getByRole('button', { name: /应\s*用/ }))

    expect(await screen.findByText(/不存在或不是目录：\/nope/)).toBeInTheDocument()
    expect(screen.getByText('当前生效：/cache/MovieTags')).toBeInTheDocument()
  })

  it('自定义影片清单加载失败时展示接口错误', async () => {
    mockIdleApis()
    mockedListOpenMovies.mockRejectedValue(new Error('后端不可用'))
    render(<OpenEval />)
    await screen.findByText('当前生效：/cache/MovieTags')
    openNewEvalDrawer()
    fireEvent.click(screen.getByRole('radio', { name: '自定义' }))

    expect(await screen.findByText('后端不可用')).toBeInTheDocument()
  })

  // ---------- 失败用例原地重试（eval-retry 2026-12-14：历史行内按钮） ----------

  it('重试按钮显隐：非 running 且（失败>0 或 done<total）显；running/进度不可辨隐', async () => {
    mockIdleApis()
    mockedListOpenRuns.mockResolvedValue([...RUNS_HISTORY, RUNNING_SUMMARY])
    mockedGetOpenRun.mockResolvedValue(RUNNING_STATUS)
    render(<OpenEval />)
    // succeeded 行 failed=2 → 显
    const okRow = (await screen.findByText('2026-11-20 10:00:00')).closest('tr')!
    expect(
      within(okRow).getByRole('button', { name: /重试失败用例/ })).toBeEnabled()
    // cancelled 行 done 12/30（余量）→ 显
    const cancelledRow = screen.getByText('2026-11-19 09:00:00').closest('tr')!
    expect(
      within(cancelledRow).getByRole('button', { name: /重试失败用例/ })).toBeEnabled()
    // interrupted 行（进度/失败全 null 不可辨）→ 隐（宁缺勿假）
    const interruptedRow = screen.getByText('已中断').closest('tr')!
    expect(
      within(interruptedRow).queryByRole('button', { name: /重试失败用例/ }),
    ).not.toBeInTheDocument()
    // running 行 → 隐（显隐条件天然排除）
    const runningRow = screen.getByText('进行中').closest('tr')!
    expect(
      within(runningRow).queryByRole('button', { name: /重试失败用例/ }),
    ).not.toBeInTheDocument()
  })

  it('快照重评独立保存并打开新报告', async () => {
    mockIdleApis()
    const source = 'run-20261120-100000-ab12'
    mockedListOpenRuns.mockResolvedValue([{
      ...RUNS_HISTORY[0], status: 'cancelled', done: 0, failed: 0, has_review_snapshot: true,
    }])
    vi.mocked(rereviewOpenRun).mockResolvedValue({
      source_run_id: source, run_id: 'run-review', status: 'running',
    })
    mockedGetOpenRun.mockResolvedValue({ ...RUNNING_STATUS, run_id: 'run-review' })
    mockedGetOpenReport.mockResolvedValue({ ...REPORT, source_run_id: source })
    render(<OpenEval />)
    const row = (await screen.findByText('2026-11-20 10:00:00')).closest('tr')!
    fireEvent.click(within(row).getByRole('button', { name: '快照重评' }))
    expect(rereviewOpenRun).toHaveBeenCalledWith(source)
    await waitFor(() => expect(mockedGetOpenRun).toHaveBeenCalledWith('run-review'))
    await waitFor(() => expect(mockedGetOpenReport).toHaveBeenCalledWith('run-review'))
    expect(mockedRetryOpenRun).not.toHaveBeenCalled()
  })

  it('重试点击：调 retryOpenRun(run_id) 并接管轮询（首拉 getOpenRun）+ 刷新历史', async () => {
    mockIdleApis()
    mockedRetryOpenRun.mockResolvedValue(
      { ...RUNNING_STATUS, run_id: 'run-20261120-100000-ab12' })
    render(<OpenEval />)
    const okRow = (await screen.findByText('2026-11-20 10:00:00')).closest('tr')!
    fireEvent.click(
      within(okRow).getByRole('button', { name: /重试失败用例/ }))
    await waitFor(() =>
      expect(mockedRetryOpenRun).toHaveBeenCalledWith('run-20261120-100000-ab12'))
    // beginPolling 接管（起跑/采纳同一条路径）：立即首拉 getOpenRun
    await waitFor(() =>
      expect(mockedGetOpenRun).toHaveBeenCalledWith('run-20261120-100000-ab12'))
    // 历史同步刷新（挂载拉取之外至少一次）
    await waitFor(() =>
      expect(mockedListOpenRuns.mock.calls.length).toBeGreaterThanOrEqual(2))
  })

  it('重试被拒（409 上限）：透出后端 detail，不接管轮询不崩页面', async () => {
    mockIdleApis()
    mockedRetryOpenRun.mockRejectedValue(
      new ApiError(409, '并发评测 run 已达上限 4（全形态合计）：run-x'))
    render(<OpenEval />)
    const okRow = (await screen.findByText('2026-11-20 10:00:00')).closest('tr')!
    fireEvent.click(
      within(okRow).getByRole('button', { name: /重试失败用例/ }))
    expect(
      await screen.findByText(/并发评测 run 已达上限 4（全形态合计）/)).toBeInTheDocument()
    expect(mockedGetOpenRun).not.toHaveBeenCalled()
  })

  it('新建评测弹窗：相似参考开关默认隐藏参考池路径，打开后显示并可修改为其他数据集提交', async () => {
    mockIdleApis()
    mockedStartOpenRun.mockResolvedValue({ run_id: 'run-ref-1' })
    mockedGetOpenRun.mockResolvedValue({ ...RUNNING_STATUS, run_id: 'run-ref-1' })
    render(<OpenEval />)
    await screen.findByText('2026-11-20 10:00:00')
    fireEvent.click(screen.getByRole('button', { name: '新建评测' }))

    const modal = await screen.findByRole('dialog', { name: '新建开放评测' })
    // 默认关闭开关时不显示参考池数据集路径输入框
    expect(within(modal).queryByLabelText('参考池数据集路径')).not.toBeInTheDocument()

    // 默认路径仅作提示，切换评测集时不会提交旧路径
    fireEvent.click(within(modal).getByRole('switch', { name: '开启相似影片参考' }))
    const refInput = (await within(modal).findByLabelText('参考池数据集路径')) as HTMLInputElement
    expect(refInput.value).toBe('')
    expect(refInput.placeholder).toContain('/cache/MovieTags')

    // 修改参考池路径为其他数据集并提交
    fireEvent.change(refInput, { target: { value: '/cache/OtherPool' } })
    fireEvent.change(within(modal).getByLabelText('标签库 xlsx 路径'), {
      target: { value: '/cache/library.xlsx' },
    })
    fireEvent.click(within(modal).getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartOpenRun).toHaveBeenCalledTimes(1))
    expect(mockedStartOpenRun).toHaveBeenCalledWith(
      expect.objectContaining({
        dataset_root: '/cache/MovieTags',
        film_references_enabled: true,
        film_references_dataset_root: '/cache/OtherPool',
      }),
    )
  })
})
