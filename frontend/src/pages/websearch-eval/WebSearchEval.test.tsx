// 联网搜索评测页测试（评测页四级：总体列表 / 总体详情 / 单片列表 / 单片抽屉，
// 报告按目录指标重构 2026-12）：mock ../api/evalWebsearch 与对端
// ../api/eval、../api/evalOpen（对端 busy 探测走对端清单——喂 busyHint 全
// 形态合计计数，mock 到模块边界即隔离网络）。覆盖：
// - 总体列表九列顺序（开始时间/结束时间/数据集/状态/完成数量/精确率/召回率/
//   F1/操作）；运行中的行指标取实时报告（report 端点运行中回落 live.json——
//   取不到显示空「暂无」）；
// - 起跑表单：策略两项（多轮调用（默认）/ 固定调用）原样映射
//   policy.websearch_strategy；工具控件随策略切换（多轮=复选四项、
//   固定=单选三项无豆瓣），policy.search_tools 恒为数组；切策略重算工具
//   取值（固定只留第一个可用工具，没有回博查）；
//   library_xlsx_path 必填留空被拦、dataset_root 取根输入预填值（根切换后
//   载荷跟新）、422 输入校验明细在表单区 Alert 透出、409 全形态合计 cap 经
//   既有 toast 透出；
// - 总体详情（展开行）：顶部信息（运行 ID/策略/工具/标签库/模型/影片集）、
//   真值不一致名称提示、目录指标表、漏斗（多轮调用——三段计数可按目录筛选，
//   点击「被过滤」列出被过滤标签名与原因；固定调用不渲染）、单片列表（目录
//   Tabs 默认第一个，切换目录数值随之变化；失败片状态「失败」；固定调用无
//   单目录耗时 → 空）、下载 report.md / metrics.csv 入口；报告缺策略/工具
//   键 → 「暂无」不崩页；
// - 单片抽屉：按目录分组显示命中（名称/理由/证据链接）、漏检、多检（带理由）；
// - 保留既有意图的用例：并发计数（busyHint 全形态合计）、多进行中卡与单定时
//   器多 run 轮询、每卡独立取消、D7=A 共享报告面板（非视图 run 终态不动面板）、
//   删除（Popconfirm）、失败用例重试（显隐/点击/被拒）。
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
  deleteWebSearchRun,
  getWebSearchDatasetRoot,
  getWebSearchReport,
  getWebSearchRun,
  listWebSearchDatasets,
  listWebSearchMovies,
  listWebSearchRuns,
  retryWebSearchRun,
  setWebSearchDatasetRoot,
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
const mockedListWebSearchMovies = vi.mocked(listWebSearchMovies)
const mockedGetWebSearchDatasetRoot = vi.mocked(getWebSearchDatasetRoot)
const mockedSetWebSearchDatasetRoot = vi.mocked(setWebSearchDatasetRoot)
const mockedStartWebSearchRun = vi.mocked(startWebSearchRun)
const mockedListWebSearchRuns = vi.mocked(listWebSearchRuns)
const mockedGetWebSearchRun = vi.mocked(getWebSearchRun)
const mockedCancelWebSearchRun = vi.mocked(cancelWebSearchRun)
const mockedDeleteWebSearchRun = vi.mocked(deleteWebSearchRun)
const mockedGetWebSearchReport = vi.mocked(getWebSearchReport)
const mockedRetryWebSearchRun = vi.mocked(retryWebSearchRun)
const mockedListRuns = vi.mocked(listRuns)
const mockedListOpenRuns = vi.mocked(listOpenRuns)

// ---------- 夹具（与后端 DatasetInfoOut / WebSearchRunSummaryOut / report v3 契约同形） ----------

const DATASETS: DatasetInfo[] = [
  {
    id: 'websearch',
    gt_path: '/cache/MovieTags/gt/websearch.csv',
    n_movies: 30,
    n_tags: 120,
    usable_movies: 30,
    scope: 'content',
    n_scenes: null,
    n_characters: null,
  },
]

/** 历史一行 succeeded（摘要三键 = 列表级宏平均），挂载渲染即证明清单拉取完成。 */
const RUNS_HISTORY: WebSearchRunSummary[] = [
  {
    run_id: 'run-20261120-100000-ab12',
    dataset_id: 'websearch',
    status: 'succeeded',
    done: 30,
    total: 30,
    failed: 0,
    started_at: '2026-11-20T10:00:00',
    finished_at: '2026-11-20T11:30:00',
    error: null,
    precision: 0.75,
    recall: 0.75,
    f1: 0.75,
  },
]

/** 报告基础夹具（schema v3：按目录指标 + 过滤漏斗；多轮调用 calibre——
 * 多轮夹具直用，固定夹具改造）。两个目录齐全的运行：目录指标三行、漏斗
 * 三段（raw 8 = kept 6 + 被过滤 2；tag_valid 7 = kept + 非引用过滤 1）、
 * 顶层被过滤两行（引用过滤/格式错误各一）、真值不一致一条；单片行目录条
 * 目带双发审计键（queries/ai_queries/second_hop/search_error/elapsed_ms）
 * 与比对八键。status=succeeded 避免 live 报告轮询。 */
const REPORT: WebSearchEvalReport = {
  schema_version: 3,
  status: 'succeeded',
  banner: [],
  sample_accounting: { total: 2, ok: 2, failed: 0 },
  summary: { precision: 0.75, recall: 0.75, f1: 0.75 },
  directories: [
    { dir_name: '获奖情况', n_movies: 2, precision: 0.75, recall: 0.75, f1: 0.75 },
    { dir_name: '素材来源', n_movies: 1, precision: 1, recall: 1, f1: 1 },
    { dir_name: '题材类型', n_movies: 1, precision: 0.5, recall: 0.5, f1: 0.5 },
  ],
  funnel: { raw: 8, tag_valid: 7, kept: 6 },
  dropped: [
    {
      tt: 'tt0068646',
      dir_name: '获奖情况',
      tag_id: null,
      tag_name: '第46届奥斯卡最佳摄影',
      reason: '引用编号超出检索资料数量。',
      cause: '未引用有效资料',
    },
    {
      tt: 'tt0110912',
      dir_name: '题材类型',
      tag_id: null,
      tag_name: '越狱片',
      reason: '产出条目不是合法标签名。',
      cause: '格式错误',
    },
  ],
  mismatched_gt_tags: [{ dir_name: '获奖情况', tag_name: '第21届金鸡奖最佳故事片' }],
  calibre: {
    llm_model: 'deepseek-chat',
    embedding_model: 'text-embedding',
    prompt_version: 'websearch-multi-turn',
    strategy: 'multi_turn',
    tools: 'bocha、baidu',
    library_version: 'v1',
    dataset_id: 'websearch',
  },
  movies: [
    {
      tt: 'tt0068646',
      title: '教父',
      ok: true,
      error: null,
      elapsed_ms: 20000,
      directories: [
        {
          dir_id: 'dir-award',
          dir_name: '获奖情况',
          queries: ['教父 奥斯卡'],
          ai_queries: ['《教父》获奖情况 该片获得的奖项与荣誉'],
          search_error: null,
          second_hop: {
            queries: ['第45届奥斯卡 获奖名单'],
            query_count: 1,
            hit_count: 1,
            hits: [{ title: '第45届奥斯卡获奖名单', url: 'https://example.com/list', text: '最佳影片：教父' }],
            search_error: null,
            refined: true,
          },
          hit_count: 5,
          elapsed_ms: 12000,
          note: '',
          tags: [
            {
              tag_id: 'tag-001',
              tag_name: '第45届奥斯卡金像奖最佳影片奖',
              tag_type: 'val_fixed',
              origin: 'catalog',
              reason: '资料[1]明确指出该片获得第45届奥斯卡最佳影片奖。',
              evidence: [
                { description: '维基百科：教父获奖列表', url: 'https://example.com/godfather' },
              ],
            },
            {
              tag_id: 'tag-002',
              tag_name: '第30届金球奖剧情类最佳影片',
              tag_type: 'val_generalized',
              origin: 'catalog',
              reason: '资料[2]提到金球奖剧情类提名。',
              evidence: [],
            },
          ],
          dropped: [
            {
              tag_id: null,
              tag_name: '第46届奥斯卡最佳摄影',
              reason: '引用编号超出检索资料数量。',
              cause: '未引用有效资料',
            },
          ],
          n_gt: 2,
          n_produced: 2,
          hits: ['第45届奥斯卡金像奖最佳影片'],
          missed: ['第45届奥斯卡金像奖最佳导演'],
          false_positives: ['第30届金球奖剧情类最佳影片'],
          precision: 0.5,
          recall: 0.5,
          f1: 0.5,
        },
        {
          dir_id: 'dir-source',
          dir_name: '素材来源',
          queries: ['教父 小说'],
          ai_queries: ['《教父》素材来源 该片的原始素材与改编来源'],
          search_error: 'AI Search 失败: 额度不足',
          hit_count: 3,
          elapsed_ms: 8000,
          note: '',
          tags: [
            {
              tag_id: 'tag-010',
              tag_name: '小说改编',
              tag_type: 'val_generalized',
              origin: 'catalog',
              reason: '资料[1]指出影片改编自马里奥·普佐的同名小说。',
              evidence: [
                { description: '维基百科：教父 (小说)', url: 'https://example.com/novel' },
              ],
            },
          ],
          dropped: [],
          n_gt: 1,
          n_produced: 1,
          hits: ['小说改编'],
          missed: [],
          false_positives: [],
          precision: 1,
          recall: 1,
          f1: 1,
        },
      ],
    },
    {
      tt: 'tt0110912',
      title: '肖申克的救赎',
      ok: true,
      error: null,
      elapsed_ms: 24000,
      directories: [
        {
          dir_id: 'dir-award',
          dir_name: '获奖情况',
          queries: ['肖申克 提名'],
          hit_count: 4,
          elapsed_ms: 15000,
          note: '',
          tags: [
            {
              tag_id: 'tag-003',
              tag_name: '奥斯卡最佳改编剧本提名',
              tag_type: 'val_generalized',
              origin: 'catalog',
              reason: '资料[1]列出该片获得最佳改编剧本提名。',
              evidence: [],
            },
          ],
          dropped: [],
          n_gt: 1,
          n_produced: 1,
          hits: ['奥斯卡最佳改编剧本提名'],
          missed: [],
          false_positives: [],
          precision: 1,
          recall: 1,
          f1: 1,
        },
        {
          dir_id: 'dir-genre',
          dir_name: '题材类型',
          queries: ['肖申克 题材'],
          hit_count: 2,
          elapsed_ms: 9000,
          note: '',
          tags: [
            {
              tag_id: 'tag-011',
              tag_name: '犯罪剧情',
              tag_type: 'val_fixed',
              origin: 'catalog',
              reason: '资料[1]描述该片犯罪剧情类型。',
              evidence: [],
            },
            {
              tag_id: 'tag-012',
              tag_name: '监狱题材',
              tag_type: 'val_generalized',
              origin: 'catalog',
              reason: '资料[2]提到监狱题材。',
              evidence: [],
            },
          ],
          dropped: [
            {
              tag_id: null,
              tag_name: '越狱片',
              reason: '产出条目不是合法标签名。',
              cause: '格式错误',
            },
          ],
          n_gt: 2,
          n_produced: 2,
          hits: ['犯罪剧情'],
          missed: [],
          false_positives: ['监狱题材'],
          precision: 0.5,
          recall: 0.5,
          f1: 0.5,
        },
      ],
    },
  ],
  failed_movies: [],
  warnings: [],
}

/** 固定调用报告夹具（同 schema v3，固定调用口径）：漏斗 None、顶层被过滤
 * 空（漏斗是多轮调用口径）；目录条目没有 keyword_source/keywords/
 * elapsed_ms（固定调用不落关键字与单目录耗时审计键——耗时列显示空、被过滤
 * 分组不出现），保留 queries/ai_queries/second_hop。 */
const REPORT_FIXED: WebSearchEvalReport = {
  ...REPORT,
  funnel: null,
  dropped: [],
  calibre: {
    ...REPORT.calibre,
    strategy: 'fixed',
    tools: 'bocha',
    prompt_version: 'websearch-fixed',
  },
  movies: REPORT.movies.map((m) => ({
    ...m,
    directories: m.directories.map(({ elapsed_ms: _elapsed_ms, ...rest }) => rest),
  })),
}

/** 多轮调用报告夹具（同 schema v3，多轮调用口径）：目录条目带
 * tool_rounds/tool_round_count（检索轮次审计，query 由模型自主决定）而不带
 * ai_queries/second_hop（多轮行不带双发留痕）；漏斗照常三段（多轮行带
 * tool_rounds 键 → 有口径）；顶部策略文案显示多轮调用。 */
const REPORT_MULTI_TURN: WebSearchEvalReport = {
  ...REPORT,
  movies: REPORT.movies.map((m, mIdx) => ({
    ...m,
    directories: m.directories.map((d) => {
      const {
        ai_queries: _aq,
        search_error: _se,
        second_hop: _sh,
        ...rest
      } = d
      return {
        ...rest,
        tool_rounds: mIdx === 0 && d.dir_name === '获奖情况'
          ? [
              { tool: 'bocha_web_search', query: '教父 获奖 奥斯卡', hit_count: 5, new_hit_count: 5 },
              { tool: 'baidu_web_search', query: '教父 金球奖', hit_count: 3, new_hit_count: 2 },
              { tool: 'bocha_web_search', query: '', hit_count: 0, error: 'query 为空' },
            ]
          : [{ tool: 'bocha_web_search', query: `${d.dir_name} 检索`, hit_count: 2, new_hit_count: 2 }],
        tool_round_count: mIdx === 0 && d.dir_name === '获奖情况' ? 3 : 1,
      }
    }),
  })),
}

/** 另一个多轮调用运行的报告夹具（目录集与 REPORT_MULTI_TURN 不同——无
 * 「题材类型」，被过滤仅引用过滤一条）：run 间切换重置详情本地状态用例用。 */
const REPORT_B: WebSearchEvalReport = {
  ...REPORT_MULTI_TURN,
  directories: REPORT_MULTI_TURN.directories.filter((d) => d.dir_name !== '题材类型'),
  funnel: { raw: 6, tag_valid: 6, kept: 4 },
  dropped: [REPORT_MULTI_TURN.dropped[0]!],
  movies: REPORT_MULTI_TURN.movies.map((m) => ({
    ...m,
    directories: m.directories.filter((d) => d.dir_name !== '题材类型'),
  })),
}

// ---------- 多进行中 run 夹具 ----------

/** 挂载历史里的活跃 run 行（运行中无 report.json 落盘，摘要三键 null→暂无）。 */
const RUNNING_SUMMARY: WebSearchRunSummary = {
  run_id: 'run-20261121-120000-xy90',
  dataset_id: 'websearch',
  status: 'running',
  done: 8,
  total: 30,
  failed: 1,
  started_at: '2026-11-21T12:00:00',
  finished_at: null,
  error: null,
  precision: null,
  recall: null,
  f1: null,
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
  dataset_id: 'websearch',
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

/** 双活跃 run 桩：挂载历史两行 running（filter 全采纳），getWebSearchRun
 * 按 id 回对应 running 快照；live 报告未就绪（404——运行中的行指标显示空）。 */
function mockTwoActiveRunApis() {
  mockedListWebSearchDatasets.mockResolvedValue(DATASETS)
  mockedListWebSearchRuns.mockResolvedValue([RUNNING_SUMMARY_A, RUNNING_SUMMARY_B])
  mockedGetWebSearchDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
  mockedListRuns.mockResolvedValue([] as RunSummary[])
  mockedListOpenRuns.mockResolvedValue([])
  mockedGetWebSearchRun.mockImplementation((id: string) =>
    Promise.resolve(id === 'run-a' ? RUNNING_STATUS_A : RUNNING_STATUS_B))
  mockedGetWebSearchReport.mockRejectedValue(new ApiError(404, '该 run 无报告'))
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
  mockedGetWebSearchReport.mockRejectedValue(new ApiError(404, '该 run 无报告'))
}

/** 选中数据集下拉第一项（先打开新建评测抽屉，再打开下拉按 title 点击）。
 * 查询收窄到**已打开**的下拉容器：连续起跑重开 Modal 后选中值自带 title 的
 * selection item 会与下拉 option 撞 title 查询（数据集下拉唯一开放实例用
 * ant-select-dropdown-hidden 反选）；下拉已开态残留时不再 mouseDown
 * （避免反被关上）。 */
async function selectDataset(title: string) {
  if (!screen.queryByRole('dialog')) {
    fireEvent.click(screen.getByRole('button', { name: '新建评测' }))
  }
  await screen.findByRole('dialog')
  let dropdown = document.querySelector(
    '.ant-select-dropdown:not(.ant-select-dropdown-hidden)',
  )
  if (dropdown === null) {
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '数据集' }))
    dropdown = await waitFor(() => {
      const el = document.querySelector(
        '.ant-select-dropdown:not(.ant-select-dropdown-hidden)',
      )
      if (el === null) throw new Error('数据集下拉未打开')
      return el
    })
  }
  fireEvent.click(within(dropdown as HTMLElement).getByTitle(title))
}

/** 起跑前置：等数据集根挂载预填（dataset_root 进载荷的前提）+ 填标签库
 * xlsx 路径（表单必填项——留空被校验拦下不发请求）。 */
async function fillStartPaths(
  library = '/cache/library.xlsx',
  effectiveRoot = /当前生效：\/cache\/MovieTags/,
) {
  await screen.findAllByText(effectiveRoot)
  fireEvent.change(screen.getByRole('textbox', { name: '标签库 xlsx 路径' }), {
    target: { value: library },
  })
}

/** 历史表某一行（按开始时间文本定位）的全部单元格文本。 */
function rowCells(row: HTMLElement): string[] {
  return Array.from(row.querySelectorAll('td')).map((td) => td.textContent)
}

beforeEach(() => {
  mockedListWebSearchDatasets.mockReset()
  mockedListWebSearchMovies.mockReset()
  mockedListWebSearchRuns.mockReset()
  mockedGetWebSearchDatasetRoot.mockReset()
  mockedSetWebSearchDatasetRoot.mockReset()
  mockedStartWebSearchRun.mockReset()
  mockedGetWebSearchRun.mockReset()
  mockedCancelWebSearchRun.mockReset()
  mockedDeleteWebSearchRun.mockReset()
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

describe('WebSearchEval 联网搜索评测页（四级）', () => {
  // ---------- 总体列表 ----------

  it('总体列表按顺序展示九列：开始时间、结束时间、数据集、状态、完成数量、精确率、召回率、F1、操作', async () => {
    mockIdleApis()
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    expect(screen.getAllByRole('columnheader').map((th) => th.textContent)).toEqual([
      '开始时间',
      '结束时间',
      '数据集',
      '状态',
      '完成数量',
      '精确率',
      '召回率',
      'F1',
      '操作',
    ])
    // 行内数值：完成数量 done/total、摘要三键（列表级宏平均）
    const row = screen.getByText('2026-11-20 10:00:00').closest('tr')!
    expect(rowCells(row).slice(0, 8)).toEqual([
      '2026-11-20 10:00:00',
      '2026-11-20 11:30:00',
      'websearch',
      '已成功',
      '30/30',
      '0.75',
      '0.75',
      '0.75',
    ])
  })

  it('运行中的行指标取实时报告，取不到显示为空', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockIdleApis()
      mockedListWebSearchRuns.mockResolvedValue([RUNNING_SUMMARY])
      mockedGetWebSearchRun.mockResolvedValue(RUNNING_STATUS)
      // live 报告未落盘（404）→ 指标显示空
      mockedGetWebSearchReport.mockRejectedValue(new ApiError(404, '该 run 无报告'))
      render(<WebSearchEval />)
      const row = (await screen.findByText('2026-11-21 12:00:00')).closest('tr')!
      expect(rowCells(row).slice(5, 8)).toEqual(['暂无', '暂无', '暂无'])

      // live 报告就绪（运行中回落 live.json）→ 行内指标取实时报告
      mockedGetWebSearchReport.mockResolvedValue({ ...REPORT_MULTI_TURN, status: 'running' })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      await waitFor(() => {
        expect(rowCells(row).slice(5, 8)).toEqual(['0.75', '0.75', '0.75'])
      })
    } finally {
      vi.useRealTimers()
    }
  })

  // ---------- 起跑表单 ----------

  it('策略默认选中「多轮调用」，工具为复选框组', async () => {
    mockIdleApis()
    mockedStartWebSearchRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    // 本用例只断言载荷：受理后的立即首拉给终态，轮询即止（不留活定时器跨卸载）
    mockedGetWebSearchRun.mockResolvedValue(STARTED_SUCCEEDED_STATUS)
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    fireEvent.click(screen.getByRole('button', { name: '新建评测' }))
    const dialog = await screen.findByRole('dialog')
    await selectDataset('websearch')
    await fillStartPaths()

    // 默认选中「多轮调用」；四个工具都是复选框，默认只勾博查（豆瓣按需勾选）
    expect(screen.getByRole('radio', { name: '多轮调用' })).toBeChecked()
    expect(screen.getByRole('radio', { name: '固定调用' })).not.toBeChecked()
    expect(within(dialog).getAllByRole('checkbox')).toHaveLength(4)
    expect(screen.getByRole('checkbox', { name: '博查' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '百度' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: '维基百科' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: '豆瓣' })).not.toBeChecked()

    // 勾百度、豆瓣后起跑：policy 只带策略与工具两键（search_tools 恒为数组）
    fireEvent.click(screen.getByRole('checkbox', { name: '百度' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '豆瓣' }))
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))
    await waitFor(() => expect(mockedStartWebSearchRun).toHaveBeenCalledTimes(1))
    expect(mockedStartWebSearchRun).toHaveBeenCalledWith({
      dataset: 'websearch',
      movies: { mode: 'all' },
      policy: { websearch_strategy: 'multi_turn', search_tools: ['bocha', 'baidu', 'douban'] },
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
    })
  }, 15000)

  it('固定调用下工具为单选按钮组，只能选一个', async () => {
    mockIdleApis()
    mockedStartWebSearchRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    mockedGetWebSearchRun.mockResolvedValue(STARTED_SUCCEEDED_STATUS)
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    fireEvent.click(screen.getByRole('button', { name: '新建评测' }))
    const dialog = await screen.findByRole('dialog')
    await selectDataset('websearch')
    await fillStartPaths()

    // 选「固定调用」→ 工具换单选按钮组：只有三个固定可用工具（豆瓣不开放），
    // 没有复选框
    fireEvent.click(screen.getByRole('radio', { name: '固定调用' }))
    await waitFor(() => {
      expect(within(dialog).queryAllByRole('checkbox')).toHaveLength(0)
    })
    expect(within(dialog).getByRole('radio', { name: '博查' })).toBeChecked()
    expect(within(dialog).getByRole('radio', { name: '百度' })).not.toBeChecked()
    expect(within(dialog).getByRole('radio', { name: '维基百科' })).not.toBeChecked()
    expect(within(dialog).queryByRole('radio', { name: '豆瓣' })).not.toBeInTheDocument()

    // 再选「百度」后起跑：search_tools 单选归一成数组只有一个
    fireEvent.click(within(dialog).getByRole('radio', { name: '百度' }))
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))
    await waitFor(() => expect(mockedStartWebSearchRun).toHaveBeenCalledTimes(1))
    expect(mockedStartWebSearchRun).toHaveBeenCalledWith({
      dataset: 'websearch',
      movies: { mode: 'all' },
      policy: { websearch_strategy: 'fixed', search_tools: ['baidu'] },
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
    })
  }, 15000)

  it('多轮调用切到固定调用：保留第一个可用工具', async () => {
    mockIdleApis()
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    fireEvent.click(screen.getByRole('button', { name: '新建评测' }))
    const dialog = await screen.findByRole('dialog')
    await selectDataset('websearch')
    await fillStartPaths()

    // 多轮下勾豆瓣、百度并取消博查 → 工具为 [豆瓣, 百度]
    fireEvent.click(screen.getByRole('checkbox', { name: '博查' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '豆瓣' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '百度' }))
    // 切到固定调用：豆瓣不参与固定调用 → 只保留第一个可用工具（百度）
    fireEvent.click(screen.getByRole('radio', { name: '固定调用' }))
    await waitFor(() => {
      expect(within(dialog).queryAllByRole('checkbox')).toHaveLength(0)
    })
    expect(within(dialog).getByRole('radio', { name: '百度' })).toBeChecked()
    expect(within(dialog).getByRole('radio', { name: '博查' })).not.toBeChecked()
  }, 15000)

  it('多轮调用只勾豆瓣时切到固定调用：工具回到博查', async () => {
    mockIdleApis()
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    fireEvent.click(screen.getByRole('button', { name: '新建评测' }))
    const dialog = await screen.findByRole('dialog')
    await selectDataset('websearch')
    await fillStartPaths()

    // 取消博查、只勾豆瓣 → 工具为 [豆瓣]（固定调用没有可用工具）
    fireEvent.click(screen.getByRole('checkbox', { name: '博查' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '豆瓣' }))
    // 切到固定调用：没有可用工具 → 回到缺省博查
    fireEvent.click(screen.getByRole('radio', { name: '固定调用' }))
    await waitFor(() => {
      expect(within(dialog).queryAllByRole('checkbox')).toHaveLength(0)
    })
    expect(within(dialog).getByRole('radio', { name: '博查' })).toBeChecked()
    expect(within(dialog).queryByRole('radio', { name: '豆瓣' })).not.toBeInTheDocument()
  }, 15000)

  it('多轮调用工具全部取消勾选被必选校验拦下（不发请求）', async () => {
    mockIdleApis()
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    fireEvent.click(screen.getByRole('button', { name: '新建评测' }))
    await screen.findByRole('dialog')
    await selectDataset('websearch')
    await fillStartPaths()

    // 取消默认勾选的博查 → 全空，起跑被表单必选校验拦下
    fireEvent.click(screen.getByRole('checkbox', { name: '博查' }))
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))
    await screen.findByText('请至少选择一个工具')
    expect(mockedStartWebSearchRun).not.toHaveBeenCalled()
  }, 15000)

  it('起跑三路径：标签库 xlsx 路径留空被表单必填校验拦下（不发请求）', async () => {
    mockIdleApis()
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    await selectDataset('websearch')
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

    await selectDataset('websearch')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    // 422 明细（库文件不存在/解析失败/根非目录）在表单区透出
    expect(await screen.findByText('起跑输入校验失败')).toBeInTheDocument()
    expect(screen.getByText('标签库文件不存在：/cache/library.xlsx')).toBeInTheDocument()
    expect(screen.queryByText(/已完成\s*\d+\s*\/\s*\d+/)).not.toBeInTheDocument()
    // 起跑按钮仍可用（修正输入后可重试）
    expect(screen.getByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()
  })

  it('起跑 409（全形态合计 cap 达上限）：后端 detail 经既有错误提示透出，按钮可重试', async () => {
    mockIdleApis()
    // 本地快照空闲（busy 探测无发现）→ 起跑请求直达后端，由 cap 拒绝
    mockedStartWebSearchRun.mockRejectedValue(
      new ApiError(409, '并发评测 run 已达上限 4（全形态合计）：run-x、run-y'))
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    await selectDataset('websearch')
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

  it('数据集根切换：Popover 应用新根后生效，起跑载荷携带新根', async () => {
    mockIdleApis()
    mockedSetWebSearchDatasetRoot.mockResolvedValue({ root: '/data/MovieTags-new', is_default: false })
    mockedStartWebSearchRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    mockedGetWebSearchRun.mockResolvedValue(STARTED_SUCCEEDED_STATUS)
    render(<WebSearchEval />)
    await screen.findByText('2026-11-20 10:00:00')

    fireEvent.click(screen.getByRole('button', { name: '切换目录' }))
    fireEvent.change(screen.getByRole('textbox', { name: '数据集根路径' }), {
      target: { value: '/data/MovieTags-new' },
    })
    fireEvent.click(screen.getByRole('button', { name: /应\s*用/ }))
    await waitFor(() => expect(mockedSetWebSearchDatasetRoot).toHaveBeenCalledWith('/data/MovieTags-new'))

    // 新根生效后起跑：dataset_root 跟新（一次性最高优先覆盖）
    await selectDataset('websearch')
    await fillStartPaths('/cache/library.xlsx', /当前生效：\/data\/MovieTags-new/)
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))
    await waitFor(() => expect(mockedStartWebSearchRun).toHaveBeenCalledTimes(1))
    expect(mockedStartWebSearchRun).toHaveBeenCalledWith(
      expect.objectContaining({ dataset_root: '/data/MovieTags-new' }))
  })

  // ---------- 总体详情（展开行） ----------

  it('展开运行后显示目录指标表与单片列表，切换目录数值随之变化', async () => {
    mockIdleApis()
    mockedGetWebSearchReport.mockResolvedValue(REPORT_MULTI_TURN)
    render(<WebSearchEval />)
    fireEvent.click(await screen.findByText('2026-11-20 10:00:00'))

    expect(await screen.findByText(/评测报告：run-20261120-100000-ab12/)).toBeInTheDocument()

    // 顶部信息（运行 ID 来自行；策略/工具/标签库/模型来自 calibre，工具
    // 标识按词表换中文名；影片集来自 sample_accounting——不编造报告没有的值）
    expect(screen.getByText(/运行 ID run-20261120-100000-ab12/)).toBeInTheDocument()
    expect(screen.getByText(/策略 多轮调用/)).toBeInTheDocument()
    expect(screen.getByText(/工具 博查、百度/)).toBeInTheDocument()
    expect(screen.getByText(/标签库 v1/)).toBeInTheDocument()
    expect(screen.getByText(/模型 deepseek-chat/)).toBeInTheDocument()
    expect(screen.getByText(/影片集 共 2 部（成功 2 · 失败 0）/)).toBeInTheDocument()
    // 真值里有标签库没有的名称 → 顶部提示并列出
    expect(screen.getByText('真值名称与标签库不一致')).toBeInTheDocument()
    expect(screen.getByText('获奖情况：第21届金鸡奖最佳故事片')).toBeInTheDocument()
    // 下载入口
    expect(screen.getByText('下载 report.md')).toBeInTheDocument()
    expect(screen.getByText('下载 metrics.csv')).toBeInTheDocument()

    // 目录指标表三行（标签目录/总片数/精确率/召回率/F1）
    const dirRows = screen
      .getAllByRole('row')
      .map((r) => Array.from(r.querySelectorAll('td')).map((td) => td.textContent))
    expect(dirRows).toContainEqual(['获奖情况', '2', '0.75', '0.75', '0.75'])
    expect(dirRows).toContainEqual(['素材来源', '1', '1', '1', '1'])
    expect(dirRows).toContainEqual(['题材类型', '1', '0.5', '0.5', '0.5'])

    // 单片列表：默认第一个目录（获奖情况），列含 精确率/召回率/F1/产出数/耗时(秒)
    const tabpanel = screen.getByRole('tabpanel')
    expect(
      within(tabpanel)
        .getAllByRole('columnheader')
        .map((th) => th.textContent),
    ).toEqual(['影片', '状态', '精确率', '召回率', 'F1', '产出数', '耗时(秒)', '操作'])
    const godfatherRow = within(tabpanel)
      .getAllByRole('row')
      .find((r) => r.textContent?.includes('tt0068646'))!
    expect(rowCells(godfatherRow).slice(0, 7)).toEqual([
      '教父tt0068646',
      '成功',
      '0.5',
      '0.5',
      '0.5',
      '2',
      '12',
    ])

    // 切换目录：各项都是所选目录下的值
    fireEvent.click(screen.getByRole('tab', { name: '题材类型' }))
    const panel2 = screen.getByRole('tabpanel')
    const shawshankRow = within(panel2)
      .getAllByRole('row')
      .find((r) => r.textContent?.includes('tt0110912'))!
    expect(rowCells(shawshankRow).slice(0, 7)).toEqual([
      '肖申克的救赎tt0110912',
      '成功',
      '0.5',
      '0.5',
      '0.5',
      '2',
      '9',
    ])
  })

  it('报告缺少策略与工具字段时显示暂无', async () => {
    mockIdleApis()
    // 旧报告缺 calibre.strategy/tools 键（类型断言绕过）→ 顶部按「暂无」
    // 呈现，不崩页面（None≠0/宁缺勿假口径）
    const { strategy: _strategy, tools: _tools, ...calibre } = REPORT_MULTI_TURN.calibre
    mockedGetWebSearchReport.mockResolvedValue({
      ...REPORT_MULTI_TURN,
      calibre,
    } as WebSearchEvalReport)
    render(<WebSearchEval />)
    fireEvent.click(await screen.findByText('2026-11-20 10:00:00'))
    await screen.findByText(/评测报告：run-20261120-100000-ab12/)

    expect(screen.getByText(/策略 暂无/)).toBeInTheDocument()
    expect(screen.getByText(/工具 暂无/)).toBeInTheDocument()
  })

  it('多轮调用运行的漏斗可展开被过滤标签：三段计数、目录筛选与被过滤明细', async () => {
    mockIdleApis()
    mockedGetWebSearchReport.mockResolvedValue(REPORT_MULTI_TURN)
    render(<WebSearchEval />)
    fireEvent.click(await screen.findByText('2026-11-20 10:00:00'))
    await screen.findByText(/评测报告：run-20261120-100000-ab12/)

    // 三段计数（全部目录口径 = report.funnel）
    expect(screen.getByTestId('ws-funnel-raw')).toHaveTextContent('模型产出')
    expect(screen.getByTestId('ws-funnel-raw')).toHaveTextContent('8')
    expect(screen.getByTestId('ws-funnel-tag-valid')).toHaveTextContent('标签校验通过')
    expect(screen.getByTestId('ws-funnel-tag-valid')).toHaveTextContent('7')
    expect(screen.getByTestId('ws-funnel-kept')).toHaveTextContent('引用校验通过（最终产出）')
    expect(screen.getByTestId('ws-funnel-kept')).toHaveTextContent('6')

    // 点击「被过滤」→ 下方列出被过滤的标签（名称/理由/过滤原因/影片/目录）
    expect(screen.queryByText('第46届奥斯卡最佳摄影')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText(/被过滤标签/))
    expect(await screen.findByText('第46届奥斯卡最佳摄影')).toBeInTheDocument()
    expect(screen.getByText('越狱片')).toBeInTheDocument()
    expect(screen.getByText('引用编号超出检索资料数量。')).toBeInTheDocument()
    expect(screen.getByText('未引用有效资料')).toBeInTheDocument()
    expect(screen.getByText('格式错误')).toBeInTheDocument()

    // 可按目录筛选：题材类型 → 计数现算（kept 2 + 非引用过滤 1）与明细收窄
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '漏斗目录' }))
    fireEvent.click(await screen.findByTitle('题材类型'))
    expect(screen.getByTestId('ws-funnel-raw')).toHaveTextContent('3')
    expect(screen.getByTestId('ws-funnel-tag-valid')).toHaveTextContent('3')
    expect(screen.getByTestId('ws-funnel-kept')).toHaveTextContent('2')
    expect(screen.queryByText('第46届奥斯卡最佳摄影')).not.toBeInTheDocument()
    expect(screen.getByText('越狱片')).toBeInTheDocument()
  })

  it('固定调用运行不显示漏斗，单片列表耗时为空', async () => {
    mockIdleApis()
    mockedGetWebSearchReport.mockResolvedValue(REPORT_FIXED)
    render(<WebSearchEval />)
    fireEvent.click(await screen.findByText('2026-11-20 10:00:00'))
    await screen.findByText(/评测报告：run-20261120-100000-ab12/)

    // 顶部策略文案（固定调用）；漏斗与被过滤段不渲染（漏斗是多轮调用口径）
    expect(screen.getByText(/策略 固定调用/)).toBeInTheDocument()
    expect(screen.getByText(/工具 博查/)).toBeInTheDocument()
    expect(screen.queryByText('模型产出')).not.toBeInTheDocument()
    expect(screen.queryByText(/被过滤标签/)).not.toBeInTheDocument()
    // 目录指标表照常显示
    const dirRows = screen
      .getAllByRole('row')
      .map((r) => Array.from(r.querySelectorAll('td')).map((td) => td.textContent))
    expect(dirRows).toContainEqual(['获奖情况', '2', '0.75', '0.75', '0.75'])

    // 单片列表：固定调用条目没有单目录耗时审计键 → 空（耗时(秒) 列与闭环
    // 单片明细表同款）
    const tabpanel = screen.getByRole('tabpanel')
    const headers = within(tabpanel)
      .getAllByRole('columnheader')
      .map((th) => th.textContent)
    const elapsedIdx = headers.indexOf('耗时(秒)')
    const row = within(tabpanel)
      .getAllByRole('row')
      .find((r) => r.textContent?.includes('tt0068646'))!
    expect(rowCells(row)[elapsedIdx]).toBe('')
  })

  it('多轮调用运行显示漏斗与策略文案，抽屉展示检索轮次', async () => {
    mockIdleApis()
    mockedGetWebSearchReport.mockResolvedValue(REPORT_MULTI_TURN)
    render(<WebSearchEval />)
    fireEvent.click(await screen.findByText('2026-11-20 10:00:00'))
    await screen.findByText(/评测报告：run-20261120-100000-ab12/)

    // 顶部策略文案：多轮调用（检索轮次由模型自主决定）
    expect(screen.getByText(/策略 多轮调用/)).toBeInTheDocument()
    // 多轮行带 tool_rounds 键 → 漏斗口径照常三段
    expect(screen.getByTestId('ws-funnel-raw')).toHaveTextContent('8')
    expect(screen.getByTestId('ws-funnel-kept')).toHaveTextContent('6')

    // 单片抽屉：多轮调用目录条目渲染检索轮次（工具名 + 检索词 + 净增命中；
    // 失败轮红色带 error 文本；不带 ai_queries/second_hop 双发留痕）
    const tabpanel = screen.getByRole('tabpanel')
    const row = within(tabpanel)
      .getAllByRole('row')
      .find((r) => r.textContent?.includes('tt0068646'))!
    fireEvent.click(within(row).getByRole('button', { name: /详\s*情/ }))
    const drawer = await screen.findByRole('dialog')
    expect(within(drawer).getByText(/检索轮次（3）：/)).toBeInTheDocument()
    expect(within(drawer).getByText('bocha_web_search：教父 获奖 奥斯卡（+5）')).toBeInTheDocument()
    expect(within(drawer).getByText('baidu_web_search：教父 金球奖（+2）')).toBeInTheDocument()
    expect(within(drawer).getByText('bocha_web_search：query 为空')).toBeInTheDocument()
    expect(within(drawer).queryByText(/AI 检索词/)).not.toBeInTheDocument()
    expect(within(drawer).queryByText(/二跳补查/)).not.toBeInTheDocument()

    // 关闭抽屉
    fireEvent.click(document.querySelector('.ant-drawer-close')!)
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('切换到另一个运行后，目录筛选与被过滤列表状态重置', async () => {
    mockIdleApis()
    // 两个 run：run A 目录集含「题材类型」；run B 目录集不同（无题材类型）
    mockedListWebSearchRuns.mockResolvedValue([
      RUNS_HISTORY[0]!,
      {
        ...RUNS_HISTORY[0]!,
        run_id: 'run-20261121-090000-ef56',
        started_at: '2026-11-21T09:00:00',
        finished_at: '2026-11-21T10:00:00',
      },
    ])
    mockedGetWebSearchReport.mockImplementation((runId: string) =>
      Promise.resolve(runId === 'run-20261120-100000-ab12' ? REPORT_MULTI_TURN : REPORT_B))
    render(<WebSearchEval />)

    // 打开 run A：展开被过滤列表（全部目录口径）→ 再把目录筛选切到「题材类型」
    //（两处本地状态都要带到下一个 run 的断言里）
    fireEvent.click(await screen.findByText('2026-11-20 10:00:00'))
    await screen.findByText(/评测报告：run-20261120-100000-ab12/)
    fireEvent.click(screen.getByText(/被过滤标签/))
    expect(await screen.findByText('第46届奥斯卡最佳摄影')).toBeInTheDocument()
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '漏斗目录' }))
    fireEvent.click(await screen.findByTitle('题材类型'))
    expect(screen.getByText('越狱片')).toBeInTheDocument()

    // 切到 run B：详情本地状态重置——筛选回默认「全部目录」（run A 的
    // 选择不残留），被过滤列表回到初始收起态（点击表头后才出现 run B 的行）
    fireEvent.click(screen.getByText('2026-11-21 09:00:00'))
    await screen.findByText(/评测报告：run-20261121-090000-ef56/)
    const funnelSelect = screen
      .getByRole('combobox', { name: '漏斗目录' })
      .closest('.ant-select')!
    expect(within(funnelSelect as HTMLElement).getByText('全部目录')).toBeInTheDocument()
    expect(screen.queryByText('第46届奥斯卡最佳摄影')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText(/被过滤标签/))
    expect(await screen.findByText('第46届奥斯卡最佳摄影')).toBeInTheDocument()
  })

  it('报告 410（旧 schema 停用）：错误提示透出后端 detail，不崩页面', async () => {
    mockIdleApis()
    mockedGetWebSearchReport.mockRejectedValue(new ApiError(410, '旧版联网搜索评测报告已停用'))
    render(<WebSearchEval />)
    fireEvent.click(await screen.findByText('2026-11-20 10:00:00'))
    expect(await screen.findByText(/旧版联网搜索评测报告已停用/)).toBeInTheDocument()
    expect(screen.queryByText(/评测报告：run-20261120-100000-ab12/)).not.toBeInTheDocument()
  })

  // ---------- 单片抽屉 ----------

  it('点击单片打开抽屉：只显示所点目录的命中、漏检、多检（无被过滤、无证据链接）', async () => {
    mockIdleApis()
    mockedGetWebSearchReport.mockResolvedValue(REPORT_FIXED)
    render(<WebSearchEval />)
    fireEvent.click(await screen.findByText('2026-11-20 10:00:00'))
    const tabpanel = await screen.findByRole('tabpanel')
    const row = within(tabpanel)
      .getAllByRole('row')
      .find((r) => r.textContent?.includes('tt0068646'))!
    fireEvent.click(within(row).getByRole('button', { name: /详\s*情/ }))

    const drawer = await screen.findByRole('dialog')
    // 抽屉标题：影片标题 + tt
    expect(within(drawer).getByText('教父')).toBeInTheDocument()
    expect(within(drawer).getByText('tt0068646')).toBeInTheDocument()

    // 只显示所点目录（默认 Tab = 获奖情况）的三张列表
    expect(within(drawer).getAllByText('命中（1）')).toHaveLength(1)
    expect(within(drawer).getByText('漏检（1）')).toBeInTheDocument()
    expect(within(drawer).getByText('多检（1）')).toBeInTheDocument()
    // 被过滤清单只在评测详情页的漏斗区展示，抽屉不出现
    expect(within(drawer).queryByText('被过滤（1）')).not.toBeInTheDocument()
    expect(within(drawer).queryByText('第46届奥斯卡最佳摄影')).not.toBeInTheDocument()

    // 命中：标签名称 + 纯文本理由（不渲染网页链接）
    expect(within(drawer).getByText('第45届奥斯卡金像奖最佳影片奖')).toBeInTheDocument()
    expect(within(drawer).getByText(/明确指出该片获得第45届奥斯卡最佳影片奖。/)).toBeInTheDocument()
    expect(
      within(drawer).queryByRole('link', { name: '维基百科：教父获奖列表' }),
    ).not.toBeInTheDocument()

    // 漏检：真值里的标签名称
    expect(within(drawer).getByText('第45届奥斯卡金像奖最佳导演')).toBeInTheDocument()

    // 多检：产出但不在真值里的标签，带理由
    expect(within(drawer).getByText('第30届金球奖剧情类最佳影片')).toBeInTheDocument()
    expect(within(drawer).getByText(/提到金球奖剧情类提名。/)).toBeInTheDocument()

    // 双发审计：AI 检索词 + 二跳补查摘要（检索异常为 null 不渲染）
    expect(within(drawer).getByText('《教父》获奖情况 该片获得的奖项与荣誉')).toBeInTheDocument()
    expect(within(drawer).getByText(/二跳补查：1 条词命中 1 条，已合并追问/)).toBeInTheDocument()
    expect(within(drawer).queryByText(/检索异常/)).not.toBeInTheDocument()

    // 关闭抽屉
    fireEvent.click(document.querySelector('.ant-drawer-close')!)
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('素材来源 Tab 打开的详情抽屉只显示素材来源的命中漏检多检', async () => {
    mockIdleApis()
    mockedGetWebSearchReport.mockResolvedValue(REPORT_FIXED)
    render(<WebSearchEval />)
    fireEvent.click(await screen.findByText('2026-11-20 10:00:00'))
    // 切到素材来源 Tab
    fireEvent.click(await screen.findByRole('tab', { name: '素材来源' }))
    const tabpanel = await screen.findByRole('tabpanel')
    const row = within(tabpanel)
      .getAllByRole('row')
      .find((r) => r.textContent?.includes('tt0068646'))!
    fireEvent.click(within(row).getByRole('button', { name: /详\s*情/ }))

    const drawer = await screen.findByRole('dialog')
    // 只显示素材来源组：命中（小说改编）带理由，但命中不渲染网页链接
    expect(within(drawer).getAllByText('命中（1）')).toHaveLength(1)
    expect(within(drawer).getByText('小说改编')).toBeInTheDocument()
    expect(within(drawer).getByText(/指出影片改编自马里奥·普佐的同名小说。/)).toBeInTheDocument()
    expect(
      within(drawer).queryByRole('link', { name: '维基百科：教父 (小说)' }),
    ).not.toBeInTheDocument()
    expect(within(drawer).queryByText('漏检')).not.toBeInTheDocument()
    expect(within(drawer).queryByText('多检')).not.toBeInTheDocument()
    // 获奖情况组不出现
    expect(within(drawer).queryByText('第45届奥斯卡金像奖最佳影片奖')).not.toBeInTheDocument()
    // 双发审计：AI 检索词 + 检索异常（warning 文案）
    expect(within(drawer).getByText('《教父》素材来源 该片的原始素材与改编来源')).toBeInTheDocument()
    expect(within(drawer).getByText(/检索异常：AI Search 失败: 额度不足/)).toBeInTheDocument()
    // 二跳只出现在获奖情况条目（本目录无 second_hop 不渲染）
    expect(within(drawer).queryByText(/二跳补查/)).not.toBeInTheDocument()
  })

  // ---------- 多进行中 run（保留意图：并发多卡 / 轮询 / 取消） ----------

  it('多进行中卡：历史两行 running → 两张卡各自渲染（标题/进度/两按钮按 run 喂数）', async () => {
    mockTwoActiveRunApis()
    render(<WebSearchEval />)

    // 两张卡各自出现（旧单 activeRun 形态下第二行 running 会被丢弃）
    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
    expect(screen.getByText('进行中：run-b')).toBeInTheDocument()
    // 进度文案按卡喂数（夹具 done/failed 互异）
    expect(screen.getByText('已完成 3 / 30，失败 0')).toBeInTheDocument()
    expect(screen.getByText('已完成 5 / 30，失败 1')).toBeInTheDocument()
    // 每卡各自的「实时报告」与「取消」按钮（运行中行在操作列也有取消——
    // 按卡收窄断言）
    for (const id of ['run-a', 'run-b']) {
      const card = screen.getByText(`进行中：${id}`).closest('section')!
      expect(within(card).getByRole('button', { name: /实时报告/ })).toBeInTheDocument()
      expect(within(card).getByRole('button', { name: /取\s*消/ })).toBeInTheDocument()
    }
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
      // 报告按 run 区分：run-a 随测试手动翻终态（模拟 report.json 落盘），
      // run-b 恒 running live（喂行内实时指标，面板不指向它）
      let runATerminal = false
      mockedGetWebSearchReport.mockImplementation((runId: string) =>
        Promise.resolve(
          runId === 'run-a' && runATerminal
            ? REPORT_MULTI_TURN
            : { ...REPORT_MULTI_TURN, status: 'running' },
        ))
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
      runATerminal = true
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

    await selectDataset('websearch')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    // 本地 busy 静默守卫已退役（spec D1=B 同形态并行可达——closed/open 页
    // 同款）：busy 状态下请求照发，达上限由后端 409 把关；策略缺省
    // 「多轮调用」随 policy 携带（工具缺省只有博查）
    await waitFor(() => expect(mockedStartWebSearchRun).toHaveBeenCalledTimes(1))
    expect(mockedStartWebSearchRun).toHaveBeenCalledWith({
      dataset: 'websearch',
      movies: { mode: 'all' },
      policy: { websearch_strategy: 'multi_turn', search_tools: ['bocha'] },
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
    })
    // 受理后第二个 run 也接管轮询（乐观卡 + 立即首拉）
    await waitFor(() =>
      expect(mockedGetWebSearchRun).toHaveBeenCalledWith('run-20261121-130000-second'))
  })

  // ---------- 删除（保留意图：Popconfirm 确认 → 删除 + 刷新 + 详情收起） ----------

  it('删除终态 run：Popconfirm 确认 → deleteWebSearchRun + 刷新历史 + 已展开详情收起', async () => {
    mockIdleApis()
    mockedGetWebSearchReport.mockResolvedValue(REPORT_MULTI_TURN)
    mockedDeleteWebSearchRun.mockResolvedValue({ ok: true })
    render(<WebSearchEval />)
    const rowText = await screen.findByText('2026-11-20 10:00:00')
    const row = rowText.closest('tr')!
    // 先展开详情，再删——详情一并收起
    fireEvent.click(row)
    expect(
      await screen.findByText(/评测报告：run-20261120-100000-ab12/),
    ).toBeInTheDocument()
    fireEvent.click(within(row).getByRole('button', { name: /删\s*除/ }))
    fireEvent.click(await screen.findByRole('button', { name: /确\s*定/ }))
    await waitFor(() =>
      expect(mockedDeleteWebSearchRun).toHaveBeenCalledWith('run-20261120-100000-ab12'))
    await waitFor(() => {
      expect(mockedListWebSearchRuns.mock.calls.length).toBeGreaterThanOrEqual(2)
      expect(
        screen.queryByText(/评测报告：run-20261120-100000-ab12/),
      ).not.toBeInTheDocument()
    })
  })

  it('运行中行的删除按钮禁用、取消按钮可用', async () => {
    mockTwoActiveRunApis()
    render(<WebSearchEval />)
    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
    // 历史表按状态 Tag 定位运行行
    const row = screen.getAllByText('进行中')[0]!.closest('tr')!
    expect(within(row).getByRole('button', { name: /删\s*除/ })).toBeDisabled()
    expect(within(row).getByRole('button', { name: /取\s*消/ })).toBeEnabled()
    expect(within(row).getByRole('button', { name: /详\s*情/ })).toBeEnabled()
  })

  // ---------- 失败用例原地重试（保留意图：显隐 / 点击 / 被拒） ----------

  /** 重试用例的历史桩：succeeded failed=2 / cancelled 余量 12/30 /
   * running（局部构造——RUNS_HISTORY 的成功行 failed=0 不可重试）。 */
  const RETRYABLE_HISTORY: WebSearchRunSummary[] = [
    { ...RUNS_HISTORY[0]!, failed: 2 },
    {
      ...RUNS_HISTORY[0]!,
      run_id: 'run-20261119-090000-cd34',
      status: 'cancelled',
      done: 12,
      failed: 0,
      started_at: '2026-11-19T09:00:00',
      finished_at: '2026-11-19T10:05:00',
    },
    RUNNING_SUMMARY,
  ]

  it('重试按钮显隐：非 running 且（失败>0 或 done<total）显；running 隐', async () => {
    mockIdleApis()
    mockedListWebSearchRuns.mockResolvedValue(RETRYABLE_HISTORY)
    mockedGetWebSearchRun.mockResolvedValue(RUNNING_STATUS)
    mockedGetWebSearchReport.mockRejectedValue(new ApiError(404, '该 run 无报告'))
    render(<WebSearchEval />)
    // succeeded 行 failed=2 → 显
    const okRow = (await screen.findByText('2026-11-20 10:00:00')).closest('tr')!
    expect(within(okRow).getByRole('button', { name: /重试失败用例/ })).toBeEnabled()
    // cancelled 行 done 12/30（余量）→ 显
    const cancelledRow = screen.getByText('2026-11-19 09:00:00').closest('tr')!
    expect(within(cancelledRow).getByRole('button', { name: /重试失败用例/ })).toBeEnabled()
    // running 行 → 隐（显隐条件天然排除）
    const runningRow = screen.getByText('进行中').closest('tr')!
    expect(
      within(runningRow).queryByRole('button', { name: /重试失败用例/ }),
    ).not.toBeInTheDocument()
  })

  it('重试点击：调 retryWebSearchRun(run_id) 并接管轮询（首拉 getWebSearchRun）+ 刷新历史', async () => {
    mockIdleApis()
    mockedListWebSearchRuns.mockResolvedValue(RETRYABLE_HISTORY)
    mockedGetWebSearchRun.mockResolvedValue(RUNNING_STATUS)
    mockedGetWebSearchReport.mockRejectedValue(new ApiError(404, '该 run 无报告'))
    mockedRetryWebSearchRun.mockResolvedValue({
      ...RUNNING_STATUS,
      run_id: 'run-20261120-100000-ab12',
    })
    render(<WebSearchEval />)
    const okRow = (await screen.findByText('2026-11-20 10:00:00')).closest('tr')!
    fireEvent.click(within(okRow).getByRole('button', { name: /重试失败用例/ }))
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
    fireEvent.click(within(okRow).getByRole('button', { name: /重试失败用例/ }))
    expect(
      await screen.findByText(/并发评测 run 已达上限 4（全形态合计）/),
    ).toBeInTheDocument()
    expect(mockedGetWebSearchRun).not.toHaveBeenCalled()
  })
})
