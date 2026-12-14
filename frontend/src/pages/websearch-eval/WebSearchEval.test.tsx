// 联网搜索评测页测试：mock ../api/evalWebsearch 与对端 ../api/eval、
// ../api/evalOpen（对端 busy 探测走对端清单——喂 busyHint 全形态合计计数，
// mock 到模块边界即隔离网络），覆盖起跑表单的输入：library_xlsx_path 必填
// （留空被表单校验拦下不发请求）、gt 文件输入已退役（数据集即真值——载荷不含
// gt_path，服务端按 dataset 推导）、
// dataset_root 取根输入的挂载预填值（后端口径：请求字段是优先级最高的
// 一次性覆盖，见 routers/eval.py 的 StartWebSearchRunRequest 与
// orchestration/eval 的 _resolve_start_inputs）；422 输入校验明细（库
// 文件不存在/解析失败/根非目录）在表单区 Alert 透出；409（全形态合计 cap
// 达上限）经既有 message.error toast 透出后端 detail。
// 多进行中 run（eval-concurrent-runs 2026-12-14）：全形态合计 cap 由后端
// 409 把关——起跑按钮禁用退役；busyHint 改「当前并发 N 个评测 run（全形态
// 合计）」计数口径（本页进行中 + closed/open 峰值探测各计 1，不再声称
// 「互斥」）；挂载采纳 filter 全部 running 行 → 多卡渲染（run-a/run-b 各自
// 成卡，进度/按钮按 run 喂数，每卡独立取消）；单定时器多 run 轮询（tick
// 逐 id getWebSearchRun）；D7=A 共享报告面板：终态翻终态快照只对当前报告
// 视图的 run 生效（非视图 run 的终态不动报告面板）。
// 注意：antd 对两个汉字的按钮自动插入空隙（"起跑"渲染为"起 跑"），按钮
// 可访问名查询一律用宽容正则（与 ClosedEval/OpenEval 测试同理）。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import WebSearchEval from './WebSearchEval'
import { ApiError } from '../../api/client'
import { listRuns, type DatasetInfo, type RunStatus, type RunSummary } from '../../api/eval'
import { listOpenRuns } from '../../api/evalOpen'
import {
  cancelWebSearchRun,
  getWebSearchDatasetRoot,
  getWebSearchReport,
  getWebSearchRun,
  listWebSearchDatasets,
  listWebSearchRuns,
  retryWebSearchRun,
  startWebSearchRun,
  type WebSearchEvalReport,
  type WebSearchRunSummary,
} from '../../api/evalWebsearch'

vi.mock('../../api/evalWebsearch', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/evalWebsearch')>()
  return {
    ...actual,
    listWebSearchDatasets: vi.fn(),
    listWebSearchMovies: vi.fn(),
    getWebSearchDatasetRoot: vi.fn(),
    setWebSearchDatasetRoot: vi.fn(),
    startWebSearchRun: vi.fn(),
    listWebSearchRuns: vi.fn(),
    getWebSearchRun: vi.fn(),
    cancelWebSearchRun: vi.fn(),
    deleteWebSearchRun: vi.fn(),
    retryWebSearchRun: vi.fn(),
    getWebSearchReport: vi.fn(),
  }
})

// 对端 busy 探测消费对端清单（closed listRuns / open listOpenRuns——峰值
// 探测喂 busyHint 全形态合计计数；全形态合计 cap 语义下权威闸门是后端
// 409，不再是「互斥」契约）
vi.mock('../../api/eval', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/eval')>()
  return { ...actual, listRuns: vi.fn() }
})
vi.mock('../../api/evalOpen', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/evalOpen')>()
  return { ...actual, listOpenRuns: vi.fn() }
})

const mockedListWebSearchDatasets = vi.mocked(listWebSearchDatasets)
const mockedGetWebSearchDatasetRoot = vi.mocked(getWebSearchDatasetRoot)
const mockedStartWebSearchRun = vi.mocked(startWebSearchRun)
const mockedListWebSearchRuns = vi.mocked(listWebSearchRuns)
const mockedGetWebSearchRun = vi.mocked(getWebSearchRun)
const mockedCancelWebSearchRun = vi.mocked(cancelWebSearchRun)
const mockedGetWebSearchReport = vi.mocked(getWebSearchReport)
const mockedRetryWebSearchRun = vi.mocked(retryWebSearchRun)
const mockedListRuns = vi.mocked(listRuns)
const mockedListOpenRuns = vi.mocked(listOpenRuns)

// ---------- 夹具（与后端 DatasetInfoOut / WebSearchRunSummaryOut 契约同形） ----------

const DATASETS: DatasetInfo[] = [
  {
    id: 'genome-scores',
    gt_path: '/cache/MovieTags/gt/genome-scores.csv',
    n_movies: 131,
    n_tags: 147,
    usable_movies: 131,
  },
]

/** 历史一行 succeeded（摘要键齐全，含 GT 三键），挂载渲染即证明清单拉取完成。 */
const RUNS_HISTORY: WebSearchRunSummary[] = [
  {
    run_id: 'run-20261120-100000-ab12',
    dataset_id: 'genome-scores',
    status: 'succeeded',
    done: 30,
    total: 30,
    failed: 0,
    started_at: '2026-11-20T10:00:00',
    finished_at: '2026-11-20T11:30:00',
    error: null,
    awards: 12,
    sources: 45,
    new_ratio: 0.21,
    confidence_with_hits: 0.8,
    avg_per_movie: 1.9,
    gt_precision: 0.71,
    gt_recall: 0.77,
    gt_f1: 0.74,
  },
]

/** 报告夹具（与 WebSearchEvalReport 契约同形，键名镜像
 * websearch_report.py 的 assemble）：单部影片，2 奖项（1 命中 + 1 假阳性）+
 * 1 来源（命中），验证单影片展开明细的 GT 标注；gt.per_movie 的名称均为
 * 归一化形态（NFKC + 去空白 + 措辞变体归一 + 去尾缀「奖」）。status=succeeded 避免
 * live 报告轮询。 */
const REPORT: WebSearchEvalReport = {
  schema_version: 3,
  status: 'succeeded',
  banner: [],
  sample_accounting: { total: 1, ok: 1, failed: 0 },
  summary: {
    awards: 2,
    sources: 1,
    produced_total: 3,
    new_ratio: 0.67,
    confidence_with_hits: 1,
    avg_per_movie: 3,
    gt_precision: 0.67,
    gt_recall: 0.67,
    gt_f1: 0.67,
  },
  produced_stats: { min: 3, median: 3, max: 3 },
  gt: {
    dimensions: {
      awards: { precision: 0.5, recall: 0.5, f1: 0.5, n: 1 },
      sources: { precision: 1, recall: 1, f1: 1, n: 1 },
      combined: { precision: 0.67, recall: 0.67, f1: 0.67, n: 1 },
    },
    coverage: 1,
    gt_movies: 1,
    produced_movies: 1,
    per_movie: [
      {
        tt: 'tt0068646',
        hits: ['第45届奥斯卡金像奖最佳影片', '小说改编'],
        missed: ['第45届奥斯卡金像奖最佳导演'],
        false_positives: ['第30届金球奖电影类最佳剧情片'],
      },
    ],
  },
  calibre: {
    llm_model: 'deepseek-chat',
    embedding_model: 'text-embedding',
    prompt_version: 'v2',
    library_version: 'v1',
    dataset_id: 'websearch-scores',
    search_provider: 'bocha',
  },
  movies: [
    {
      tt: 'tt0068646',
      title: '教父',
      ok: true,
      error: null,
      elapsed_ms: 12345,
      awards: [
        {
          name: '第45届奥斯卡金像奖最佳影片奖',
          desc: null,
          reason: '资料[1]明确指出该片获得第45届奥斯卡最佳影片奖。',
        },
        {
          name: '第30届金球奖剧情类最佳影片',
          desc: null,
          reason: '资料[2]提到金球奖剧情类提名。',
        },
      ],
      sources: [
        {
          tag_id: 'tag-001',
          tag_name: '小说改编',
          reason: '资料[1]指出影片改编自马里奥·普佐的同名小说。',
        },
      ],
      evidence: [
        { description: '维基百科：教父获奖列表', url: 'https://example.com/godfather' },
      ],
      confidence: 0.9,
    },
  ],
  failed_movies: [],
  warnings: [],
}

// ---------- 多进行中 run 夹具（eval-concurrent-runs 2026-12-14） ----------

/** 挂载历史里的活跃 run 行（运行中无报告，摘要五键 null→暂无）。 */
const RUNNING_SUMMARY: WebSearchRunSummary = {
  run_id: 'run-20261121-120000-xy90',
  dataset_id: 'genome-scores',
  status: 'running',
  done: 8,
  total: 30,
  failed: 1,
  started_at: '2026-11-21T12:00:00',
  finished_at: null,
  error: null,
  awards: null,
  sources: null,
  new_ratio: null,
  confidence_with_hits: null,
  avg_per_movie: null,
  gt_precision: null,
  gt_recall: null,
  gt_f1: null,
}

/** 多活跃 run 夹具：两行 running 挂载采纳（filter）——run-a/run-b 各自成
 * 卡；done/failed 取互异值以断言进度按卡喂数。 */
const RUNNING_SUMMARY_A: WebSearchRunSummary = {
  ...RUNNING_SUMMARY,
  run_id: 'run-a',
  done: 3,
  failed: 0,
}
const RUNNING_SUMMARY_B: WebSearchRunSummary = {
  ...RUNNING_SUMMARY,
  run_id: 'run-b',
  done: 5,
  failed: 1,
}

/** getWebSearchRun 轮询中的进度快照（与 RUNNING_SUMMARY 同 run）。 */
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
const RUNNING_STATUS_A: RunStatus = { ...RUNNING_STATUS, run_id: 'run-a', done: 3, failed: 0 }
const RUNNING_STATUS_B: RunStatus = { ...RUNNING_STATUS, run_id: 'run-b', done: 5, failed: 1 }

/** 双 run 终态快照（D7=A 用例：两 run 同拍到终态，报告只刷新视图内那个）。 */
const SUCCEEDED_STATUS_A: RunStatus = { ...RUNNING_STATUS_A, status: 'succeeded', done: 30 }
const SUCCEEDED_STATUS_B: RunStatus = { ...RUNNING_STATUS_B, status: 'succeeded', done: 30 }

/** 起跑受理后的立即首拉终态快照（受理 run 与既有起跑用例的 run_id 同值，
 * 给终态让轮询即止——不留活定时器跨卸载）。 */
const STARTED_SUCCEEDED_STATUS: RunStatus = {
  run_id: 'run-20261120-120000-xy90',
  status: 'succeeded',
  done: 30,
  total: 30,
  failed: 0,
  started_at: '2026-11-20T12:00:00',
  finished_at: '2026-11-20T13:30:00',
  error: null,
}

/** 闭环侧活跃 run 行（closedBusyRunId 峰值探测的发现源——喂 busyHint
 * 全形态合计计数的闭环计数）。 */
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

// ---------- mock 装配与查询辅助 ----------

/** 无活跃 run 的常规桩：websearch 数据集/历史、根展示与对端 busy 探测齐备。 */
function mockIdleApis() {
  mockedListWebSearchDatasets.mockResolvedValue(DATASETS)
  mockedListWebSearchRuns.mockResolvedValue(RUNS_HISTORY)
  mockedGetWebSearchDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
  mockedListRuns.mockResolvedValue([] as RunSummary[])
  mockedListOpenRuns.mockResolvedValue([])
}

/** 双活跃 run 桩（eval-concurrent-runs 2026-12-14）：挂载历史两行 running
 * （filter 全采纳），getWebSearchRun 按 id 回对应 running 快照。 */
function mockTwoActiveRunApis() {
  mockedListWebSearchDatasets.mockResolvedValue(DATASETS)
  mockedListWebSearchRuns.mockResolvedValue([RUNNING_SUMMARY_A, RUNNING_SUMMARY_B])
  mockedGetWebSearchDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
  mockedListRuns.mockResolvedValue([] as RunSummary[])
  mockedListOpenRuns.mockResolvedValue([])
  mockedGetWebSearchRun.mockImplementation((id: string) =>
    Promise.resolve(id === 'run-a' ? RUNNING_STATUS_A : RUNNING_STATUS_B))
}

/** 自有 1 活跃 + closed busy 1 桩（busyHint 全形态合计计数用例的喂数：
 * N = 本页 1 + closed 1 + open 0 = 2）。 */
function mockOneActiveAndClosedBusyApis() {
  mockedListWebSearchDatasets.mockResolvedValue(DATASETS)
  mockedListWebSearchRuns.mockResolvedValue([RUNNING_SUMMARY_A])
  mockedGetWebSearchDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
  mockedListRuns.mockResolvedValue([CLOSED_RUNNING_SUMMARY])
  mockedListOpenRuns.mockResolvedValue([])
  mockedGetWebSearchRun.mockResolvedValue(RUNNING_STATUS_A)
}

/** 选中数据集下拉第一项（先打开新建评测抽屉，再打开下拉按 title 点击）。 */
async function selectDataset(title: string) {
  if (!screen.queryByRole('combobox', { name: '数据集' })) {
    fireEvent.click(screen.getByRole('button', { name: '新建评测' }))
  }
  fireEvent.mouseDown(await screen.findByRole('combobox', { name: '数据集' }))
  fireEvent.click(await screen.findByTitle(title))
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
  mockedListWebSearchDatasets.mockReset()
  mockedListWebSearchRuns.mockReset()
  mockedGetWebSearchDatasetRoot.mockReset()
  mockedStartWebSearchRun.mockReset()
  mockedGetWebSearchRun.mockReset()
  mockedCancelWebSearchRun.mockReset()
  mockedRetryWebSearchRun.mockReset()
  mockedGetWebSearchReport.mockReset()
  mockedListRuns.mockReset()
  mockedListOpenRuns.mockReset()
  localStorage.clear()
})

afterEach(() => {
  vi.clearAllMocks()
})

// ---------- 用例 ----------

describe('WebSearchEval 联网搜索评测页', () => {
  it('起跑载荷含三路径：library_xlsx_path 必填输入、dataset_root 取根输入预填值、gt 留空不携带', async () => {
    localStorage.setItem('websearch-eval-dataset-root', '/old/dataset')
    mockIdleApis()
    mockedStartWebSearchRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    // 本用例只断言载荷：受理后的立即首拉给终态，轮询即止（不留活定时器跨卸载）
    mockedGetWebSearchRun.mockResolvedValue(STARTED_SUCCEEDED_STATUS)
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartWebSearchRun).toHaveBeenCalledTimes(1))
    // 严格深比较：三路径就位（gt_path 留空不携带）；search_provider 默认
    // bocha 随 policy 携带（并发度不暴露——服务端默认补齐）
    expect(mockedStartWebSearchRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'preset30' },
      policy: { search_provider: 'bocha' },
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
    })
  })

  it('起跑表单无 gt 文件输入（数据集即真值），载荷不含 gt_path 键', async () => {
    mockIdleApis()
    mockedStartWebSearchRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    // 本用例只断言载荷：受理后的立即首拉给终态，轮询即止（不留活定时器跨卸载）
    mockedGetWebSearchRun.mockResolvedValue(STARTED_SUCCEEDED_STATUS)
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    // gt 文件输入已随「gt 非必选」退役：选数据集即选真值（服务端按
    // root/gt/{dataset}.csv 推导），表单不再出现 gt 文件路径输入
    expect(screen.queryByRole('textbox', { name: 'gt 文件路径' })).not.toBeInTheDocument()
    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartWebSearchRun).toHaveBeenCalledTimes(1))
    // 严格深比较：载荷不含 gt_path 键（gt 由服务端按 dataset 推导）；
    // search_provider 默认 bocha 随 policy 携带
    expect(mockedStartWebSearchRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'preset30' },
      policy: { search_provider: 'bocha' },
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
    })
  })

  it('起跑三路径：标签库 xlsx 路径留空被表单必填校验拦下（不发请求）', async () => {
    mockIdleApis()
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    await selectDataset('genome-scores')
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    expect(await screen.findByText('请填写标签库 xlsx 文件路径')).toBeInTheDocument()
    expect(mockedStartWebSearchRun).not.toHaveBeenCalled()
  })

  it('起跑 422（三路径校验）：表单区 Alert 透出后端明细，不进进行中卡片', async () => {
    mockIdleApis()
    mockedStartWebSearchRun.mockRejectedValue(
      new ApiError(422, '标签库文件不存在：/cache/library.xlsx'))
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    // 422 明细（库文件不存在/解析失败/gt 缺失/根非目录）在表单区透出
    expect(await screen.findByText('起跑输入校验失败')).toBeInTheDocument()
    expect(screen.getByText('标签库文件不存在：/cache/library.xlsx')).toBeInTheDocument()
    expect(screen.queryByText(/已完成\s*\d+\s*\/\s*\d+/)).not.toBeInTheDocument()
    // 起跑按钮仍可用（修正输入后可重试）
    expect(screen.getByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()
  })

  it('单影片展开明细：奖项/来源逐条展示 + 理由证据 + GT 命中/假阳性标注', async () => {
    mockIdleApis()
    mockedGetWebSearchReport.mockResolvedValue(REPORT)
    render(<WebSearchEval />)
    // 点历史行打开报告（started_at 渲染即证明清单挂载）
    fireEvent.click(await screen.findByText('2026-11-20 10:00:00'))

    // 报告主体挂载（影片表行出现）
    await screen.findByText('教父')

    // 未展开行内 GT 判定计数列：匹配 2 / 多检 1 / 漏检 1
    // （2 奖项命中 1 + 1 来源命中；假阳性 1；漏检 1）
    const movieRow = Array.from(document.querySelectorAll('.ant-table-tbody tr.ant-table-row')).find(
      (tr) => tr.textContent?.includes('tt0068646'),
    )
    expect(movieRow).toBeDefined()
    const cellTexts = Array.from(movieRow!.querySelectorAll('td')).map((td) => td.textContent)
    expect(cellTexts).toEqual(expect.arrayContaining(['2', '1', '1', '2', '1', '1', '12345']))

    // 展开 movies 表首行（报告内唯一可展开表）
    fireEvent.click(document.querySelectorAll('.ant-table-row-expand-icon')[0])

    // 奖项区：名称 + 理由 + GT 标注（归一化后命中→绿「命中」；
    // 「第30届金球奖剧情类最佳影片」经变体归一（金球奖补「电影类」、
    // 「剧情类最佳影片」→「最佳剧情片」）落在 false_positives → 红「假阳性」）
    expect(await screen.findByText('第45届奥斯卡金像奖最佳影片奖')).toBeInTheDocument()
    // 理由中「资料[1]」渲染为超链接（指向 evidence[0].url，奖项+来源两处）；
    // 「资料[2]」无对应证据（夹具仅 1 条）→ 保持纯文本
    const reasonLinks = screen.getAllByRole('link', { name: '[1]' })
    expect(reasonLinks).toHaveLength(2)
    for (const ln of reasonLinks) {
      expect(ln).toHaveAttribute('href', 'https://example.com/godfather')
    }
    expect(screen.getByText(/明确指出该片获得第45届奥斯卡最佳影片奖。/)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '[2]' })).not.toBeInTheDocument()
    expect(screen.getByText(/提到金球奖剧情类提名。/)).toBeInTheDocument()
    // 「第30届金球奖剧情类最佳影片」只出现在展开明细（整体 GT 逐片表已移除）
    expect(screen.getAllByText('第30届金球奖剧情类最佳影片')).toHaveLength(1)
    expect(screen.getByText('资料[2]提到金球奖剧情类提名。')).toBeInTheDocument()
    // GT 标注 Tag：奖项 1 命中 + 1 假阳性 + 来源 1 命中
    const tagTexts = Array.from(document.querySelectorAll('.ant-tag')).map((el) => el.textContent)
    expect(tagTexts.filter((t) => t === '命中')).toHaveLength(2)
    expect(tagTexts.filter((t) => t === '假阳性')).toHaveLength(1)

    // 来源区：tag_name + 理由 + 命中标注（「资料[1]」链接已在上文合计断言）
    expect(screen.getByText(/指出影片改编自马里奥·普佐的同名小说。/)).toBeInTheDocument()

    // 漏检区（GT 有/产出无）：名称逐条 + 橙「漏检」Tag
    expect(screen.getByText('第45届奥斯卡金像奖最佳导演')).toBeInTheDocument()
    const tagTexts2 = Array.from(document.querySelectorAll('.ant-tag')).map((el) => el.textContent)
    expect(tagTexts2.filter((t) => t === '漏检')).toHaveLength(1)

    // 检索证据区保留（链接形式）
    expect(screen.getByText('维基百科：教父获奖列表')).toBeInTheDocument()
  })

  it('起跑 409（全形态合计 cap 达上限）：后端 detail 经既有错误提示透出，按钮可重试', async () => {
    mockIdleApis()
    // 本地快照空闲（busy 探测无发现）→ 起跑请求直达后端，由 cap 拒绝
    mockedStartWebSearchRun.mockRejectedValue(
      new ApiError(409, '并发评测 run 已达上限 4（全形态合计）：run-x、run-y'))
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    // 409 detail（上限 N + 活跃 ids）经既有 message.error toast 透出；
    // 起跑按钮不再因活跃 run 预判禁用（并发准入由后端 cap 把关），可重试
    expect(
      await screen.findByText(/并发评测 run 已达上限 4（全形态合计）/),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()
    expect(mockedStartWebSearchRun).toHaveBeenCalledTimes(1)
  })

  // ---------- 多进行中 run（eval-concurrent-runs 2026-12-14） ----------

  it('多进行中卡：历史两行 running → 两张卡各自渲染（标题/进度/两按钮按 run 喂数）', async () => {
    mockTwoActiveRunApis()
    render(<WebSearchEval />)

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
    render(<WebSearchEval />)

    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
    expect(screen.getByText('进行中：run-b')).toBeInTheDocument()
    // 采纳 = 两个 run 都接管轮询（页面刷新不丢其余活跃卡）
    await waitFor(() => {
      expect(mockedGetWebSearchRun).toHaveBeenCalledWith('run-a')
      expect(mockedGetWebSearchRun).toHaveBeenCalledWith('run-b')
    })
  })

  it('每卡独立取消：点第二张卡的「取消」→ cancelWebSearchRun 以该卡 run_id 调用', async () => {
    mockTwoActiveRunApis()
    mockedCancelWebSearchRun.mockResolvedValue({ ok: true })
    render(<WebSearchEval />)
    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()

    const cardB = screen.getByText('进行中：run-b').closest('section')!
    fireEvent.click(within(cardB).getByRole('button', { name: /取\s*消/ }))

    // 只调了 run-b（不是首卡 run-a）；toast 断言用 findAllByText 容前序残留
    await waitFor(() => expect(mockedCancelWebSearchRun).toHaveBeenCalledTimes(1))
    expect(mockedCancelWebSearchRun).toHaveBeenCalledWith('run-b')
    expect((await screen.findAllByText(/已请求取消/)).length).toBeGreaterThan(0)
  })

  it('终态报告刷新仅对当前报告视图 run 生效（D7=A）：非视图的 run-b 终态不动报告面板', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockTwoActiveRunApis()
      // 首开实时报告（running）→ 视图 run 离开活跃集合后的自刷新翻终态快照
      mockedGetWebSearchReport.mockResolvedValueOnce({ ...REPORT, status: 'running' })
        .mockResolvedValue(REPORT)
      render(<WebSearchEval />)
      expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
      expect(screen.getByText('进行中：run-b')).toBeInTheDocument()

      // 点 run-a 卡的「实时报告」→ 共享报告面板切到 run-a（run-b 不在）
      const cardA = screen.getByText('进行中：run-a').closest('section')!
      fireEvent.click(within(cardA).getByRole('button', { name: /实时报告/ }))
      expect(
        await screen.findByText(/评测报告：run-a（检索进行中…）/),
      ).toBeInTheDocument()

      // 两 run 同拍到终态：单定时器 tick 逐 run 拉取、双双收束
      mockedGetWebSearchRun.mockImplementation((id: string) =>
        Promise.resolve(id === 'run-a' ? SUCCEEDED_STATUS_A : SUCCEEDED_STATUS_B))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })

      // 报告面板仍指向 run-a 且翻到终态快照（「检索进行中」标注消失）；
      // run-b 的终态不开/不动报告（报告不被覆盖）
      await waitFor(() => {
        expect(screen.queryByText(/检索进行中…/)).not.toBeInTheDocument()
      })
      expect(screen.getByText(/评测报告：run-a/)).toBeInTheDocument()
      expect(screen.queryByText(/评测报告：run-b/)).not.toBeInTheDocument()
      expect(mockedGetWebSearchReport).not.toHaveBeenCalledWith('run-b')
      expect(mockedGetWebSearchReport).toHaveBeenCalledTimes(2)
      // 两张进行中卡均收（终态双双移除）
      expect(screen.queryByText(/进行中：run-a/)).not.toBeInTheDocument()
      expect(screen.queryByText(/进行中：run-b/)).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('busyHint 合并计数（全形态合计）：自有 1 + closed busy 1 → 「当前并发 2 个」', async () => {
    mockOneActiveAndClosedBusyApis()
    render(<WebSearchEval />)

    // 自有活跃 run 挂载采纳成卡
    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '新建评测' }))
    // 起跑禁用退役：不再因活跃 run 预判禁用按钮（并发准入由后端 cap 把关）
    expect(await screen.findByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()
    // busyHint 全形态合计计数口径（三分支合并：N = 本页 1 + closed 1 + open 0）
    expect(screen.getByText(/当前并发 2 个评测 run（全形态合计）/)).toBeInTheDocument()
    // 文案不再声称互斥，旧「结束后才能再次起跑」口径退役
    expect(screen.queryByText(/互斥/)).not.toBeInTheDocument()
    expect(screen.queryByText(/结束后才能再次起跑/)).not.toBeInTheDocument()
  })

  it('已有进行中 run（自有 1 + closed busy 1）时起跑照发：请求直达后端（同形态并行可达）', async () => {
    mockOneActiveAndClosedBusyApis()
    mockedStartWebSearchRun.mockResolvedValue({ run_id: 'run-20261121-130000-second' })
    render(<WebSearchEval />)
    // 自有活跃 run 挂载采纳成卡（挂载首拉走 running 快照）
    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
    // 受理后的立即首拉给终态，轮询即止（不留活定时器跨卸载）
    mockedGetWebSearchRun.mockResolvedValue(STARTED_SUCCEEDED_STATUS)

    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    // 本地 busy 静默守卫已退役（终审裁决：spec D1=B 同形态并行可达——
    // closed/open 页同款）：busy 状态下请求照发，达上限由后端 409 把关
    await waitFor(() => expect(mockedStartWebSearchRun).toHaveBeenCalledTimes(1))
    expect(mockedStartWebSearchRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'preset30' },
      policy: { search_provider: 'bocha' },
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
    })
    // 受理后第二个 run 也接管轮询（乐观卡 + 立即首拉）
    await waitFor(() =>
      expect(mockedGetWebSearchRun).toHaveBeenCalledWith('run-20261121-130000-second'))
  })

  // ---------- 失败用例原地重试（eval-retry 2026-12-14：历史行内按钮） ----------

  /** 重试用例的历史桩：succeeded failed=2 / cancelled 余量 12/30 /
   * running（局部构造——RUNS_HISTORY 的成功行 failed=0 不可重试）。 */
  const RETRYABLE_HISTORY: WebSearchRunSummary[] = [
    { ...RUNS_HISTORY[0], failed: 2 },
    { ...RUNS_HISTORY[0], run_id: 'run-20261119-090000-cd34',
      status: 'cancelled', done: 12, failed: 0,
      started_at: '2026-11-19T09:00:00', finished_at: '2026-11-19T10:05:00' },
    RUNNING_SUMMARY,
  ]

  it('重试按钮显隐：非 running 且（失败>0 或 done<total）显；running 隐', async () => {
    mockIdleApis()
    mockedListWebSearchRuns.mockResolvedValue(RETRYABLE_HISTORY)
    mockedGetWebSearchRun.mockResolvedValue(RUNNING_STATUS)
    render(<WebSearchEval />)
    // succeeded 行 failed=2 → 显
    const okRow = (await screen.findByText('2026-11-20 10:00:00')).closest('tr')!
    expect(
      within(okRow).getByRole('button', { name: /重试失败用例/ })).toBeEnabled()
    // cancelled 行 done 12/30（余量）→ 显
    const cancelledRow = screen.getByText('2026-11-19 09:00:00').closest('tr')!
    expect(
      within(cancelledRow).getByRole('button', { name: /重试失败用例/ })).toBeEnabled()
    // running 行 → 隐（显隐条件天然排除）
    const runningRow = screen.getByText('进行中').closest('tr')!
    expect(
      within(runningRow).queryByRole('button', { name: /重试失败用例/ }),
    ).not.toBeInTheDocument()
  })

  it('重试点击：调 retryWebSearchRun(run_id) 并接管轮询（首拉 getWebSearchRun）+ 刷新历史', async () => {
    mockIdleApis()
    mockedListWebSearchRuns.mockResolvedValue(RETRYABLE_HISTORY)
    mockedRetryWebSearchRun.mockResolvedValue(
      { ...RUNNING_STATUS, run_id: 'run-20261120-100000-ab12' })
    render(<WebSearchEval />)
    const okRow = (await screen.findByText('2026-11-20 10:00:00')).closest('tr')!
    fireEvent.click(
      within(okRow).getByRole('button', { name: /重试失败用例/ }))
    await waitFor(() =>
      expect(mockedRetryWebSearchRun).toHaveBeenCalledWith('run-20261120-100000-ab12'))
    // beginPolling 接管（起跑/采纳同一条路径）：立即首拉 getWebSearchRun
    await waitFor(() =>
      expect(mockedGetWebSearchRun).toHaveBeenCalledWith('run-20261120-100000-ab12'))
    // 历史同步刷新（挂载拉取之外至少一次）
    await waitFor(() =>
      expect(mockedListWebSearchRuns.mock.calls.length).toBeGreaterThanOrEqual(2))
  })

  it('重试被拒（409 上限）：透出后端 detail，不接管轮询不崩页面', async () => {
    mockIdleApis()
    // 只给可重试行（无 running 行——挂载采纳会首拉 getWebSearchRun）
    mockedListWebSearchRuns.mockResolvedValue(RETRYABLE_HISTORY.slice(0, 2))
    mockedRetryWebSearchRun.mockRejectedValue(
      new ApiError(409, '并发评测 run 已达上限 4（全形态合计）：run-x'))
    render(<WebSearchEval />)
    const okRow = (await screen.findByText('2026-11-20 10:00:00')).closest('tr')!
    fireEvent.click(
      within(okRow).getByRole('button', { name: /重试失败用例/ }))
    expect(
      await screen.findByText(/并发评测 run 已达上限 4（全形态合计）/)).toBeInTheDocument()
    expect(mockedGetWebSearchRun).not.toHaveBeenCalled()
  })
})
