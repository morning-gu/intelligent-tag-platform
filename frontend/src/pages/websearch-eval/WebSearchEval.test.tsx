// 联网搜索评测页测试（数据层重构 Task 13 聚焦套件）：mock ../api/
// evalWebsearch 与对端 ../api/eval、../api/evalOpen（三方互斥 busy 探测走
// 对端清单——镜像 OpenEval.test.tsx 的 mock 结构，mock 到模块边界即隔离
// 网络），只覆盖起跑表单的输入：library_xlsx_path 必填（留空被表单
// 校验拦下不发请求）、gt 文件输入已退役（数据集即真值——载荷不含
// gt_path，服务端按 dataset 推导）、
// dataset_root 取根输入的挂载预填值（后端口径：请求字段是优先级最高的
// 一次性覆盖，见 routers/eval.py 的 StartWebSearchRunRequest 与
// orchestration/eval 的 _resolve_start_inputs）；422 输入校验明细（库
// 文件不存在/解析失败/根非目录）在表单区 Alert 透出。
// 注意：antd 对两个汉字的按钮自动插入空隙（"起跑"渲染为"起 跑"），按钮
// 可访问名查询一律用宽容正则（与 ClosedEval/OpenEval 测试同理）。
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import WebSearchEval from './WebSearchEval'
import { ApiError } from '../../api/client'
import { listRuns, type DatasetInfo, type RunSummary } from '../../api/eval'
import { listOpenRuns } from '../../api/evalOpen'
import {
  getWebSearchDatasetRoot,
  getWebSearchReport,
  listWebSearchDatasets,
  listWebSearchRuns,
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
    cancelWebSearchRun: vi.fn(),
    deleteWebSearchRun: vi.fn(),
    getWebSearchReport: vi.fn(),
  }
})

// 三方互斥探测消费对端清单（closed listRuns / open listOpenRuns）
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
const mockedGetWebSearchReport = vi.mocked(getWebSearchReport)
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
 * 归一化形态（NFKC + 去空白 + 去尾缀「奖」）。status=succeeded 避免
 * live 报告轮询。 */
const REPORT: WebSearchEvalReport = {
  schema_version: 2,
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
        false_positives: ['第30届金球奖剧情类最佳影片'],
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

// ---------- mock 装配与查询辅助 ----------

/** 无活跃 run 的常规桩：websearch 数据集/历史、根展示与对端 busy 探测齐备。 */
function mockIdleApis() {
  mockedListWebSearchDatasets.mockResolvedValue(DATASETS)
  mockedListWebSearchRuns.mockResolvedValue(RUNS_HISTORY)
  mockedGetWebSearchDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
  mockedListRuns.mockResolvedValue([] as RunSummary[])
  mockedListOpenRuns.mockResolvedValue([])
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
  mockedGetWebSearchReport.mockReset()
  mockedListRuns.mockReset()
  mockedListOpenRuns.mockReset()
  localStorage.clear()
})

afterEach(() => {
  vi.clearAllMocks()
})

// ---------- 用例 ----------

describe('WebSearchEval 联网搜索评测页（起跑三路径输入，Task 13 聚焦）', () => {
  it('起跑载荷含三路径：library_xlsx_path 必填输入、dataset_root 取根输入预填值、gt 留空不携带', async () => {
    localStorage.setItem('websearch-eval-dataset-root', '/old/dataset')
    mockIdleApis()
    mockedStartWebSearchRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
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
    // 「第30届金球奖剧情类最佳影片」无尾缀「奖」、在 false_positives → 红「假阳性」）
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
})
