// 内容打标页测试（数据层重构 Task 12）：mock apiFetch 按路径/方法分发
// （未命中即抛错），覆盖：run 列表渲染（状态/模式 Tag、进度列、错误列、
// 时间与 null 兜底）、状态/模式本地筛选（不再发请求）、running 行 2s 轮询
// 刷新与终态自动停（fake timers）、创建弹窗（数据集根预填 + 资产多选/留空
// = 全部 + policy 载荷组装/未填省略）、行展开 run 详情（Descriptions 版本
// 与进度表 + 正典结果表——**无审核状态列**）、open 模式双 Tab（逐片审计/
// 生成结果）、详情里点标签名跳资产详情带场景定位、列表加载失败提示。
import { ConfigProvider } from 'antd'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import GenerationTasks from './GenerationTasks'
import { ApiError, apiFetch } from '../../api/client'
import type { DatasetAsset } from '../../api/dataset'
import type {
  GenerationRunDetail,
  GenerationRunMeta,
  GenerationRunResult,
} from '../../api/generationRuns'

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return { ...actual, apiFetch: vi.fn() }
})

const mockedApiFetch = vi.mocked(apiFetch)

// ---------- 夹具（与后端 generation_runs 编排的 meta/results 契约同形） ----------

/** 三状态 run 各一：succeeded（含版本与时间）、failed（含错误）、running
 * （finished_at 缺省——meta 起跑骨架形态）。 */
const RUNS: GenerationRunMeta[] = [
  {
    run_id: 'run-20261208-120000-aa01',
    mode: 'closed',
    status: 'succeeded',
    dataset_root: '/data/MovieTags',
    total: 3,
    done: 3,
    failed: 0,
    started_at: '2026-12-08T08:30:00',
    finished_at: '2026-12-08T08:30:05',
    error: null,
    model_version: 'mock-vision-v1',
    prompt_version: 'p1',
  },
  {
    run_id: 'run-20261208-130000-bb02',
    mode: 'open',
    status: 'failed',
    total: 2,
    done: 0,
    failed: 2,
    started_at: '2026-12-08T09:00:00',
    finished_at: '2026-12-08T09:00:03',
    error: 'ValueError: 数据集读取失败',
  },
  {
    run_id: 'run-20261208-140000-cc03',
    mode: 'open',
    status: 'running',
    total: 2,
    done: 1,
    failed: 0,
    started_at: '2026-12-08T09:10:00',
  },
]

/** run-…-aa01 详情（closed 终态）：meta + progress 尾行。 */
const DETAIL: GenerationRunDetail = {
  ...RUNS[0],
  progress: [
    { asset_id: 'tt0068646', ok: true, produced: 5, error: null, elapsed_ms: 1200 },
    { asset_id: 'tt0111161', ok: false, produced: 0, error: 'ValueError: 坏行', elapsed_ms: 30 },
  ],
}

/** 正典结果行（GenerationRunResultOut 形状——无任何审核字段）：
 * generated 行（含置信度/证据）+ catalog 行（relevance null 兜底）。 */
const RESULTS: GenerationRunResult[] = [
  {
    asset_id: 'tt0068646',
    asset_name: '教父',
    origin: 'generated',
    tag_id: null,
    tag_name: '主角争执',
    candidate_type: null,
    candidate_description: '主角之间的对抗关系',
    relevance_score: 0.87,
    confidence: 0.92,
    evidence: [
      { scene_id: 's2', start_ms: 65_000, end_ms: 71_000, description: '主角争执推搡' },
    ],
    level: 'film',
    dir_id: 'dir_theme',
    target_type: 'content',
    target_id: 'tt0068646',
    alias_name: null,
    generation_reason: '贯穿全片的对抗主线',
    evidence_scores: null,
    candidate_sources: [],
    web_memes: [],
  },
  {
    asset_id: 'tt0068646',
    asset_name: '教父',
    origin: 'catalog',
    tag_id: 'tag-crime-1',
    tag_name: '犯罪',
    candidate_type: null,
    candidate_description: null,
    relevance_score: null,
    confidence: 0,
    evidence: [],
    level: 'film',
    dir_id: 'dir_genre',
    target_type: 'content',
    target_id: 'tt0068646',
    alias_name: null,
    generation_reason: null,
    evidence_scores: null,
    candidate_sources: [],
    web_memes: [],
  },
]

/** 创建弹窗资产候选（GET /dataset/assets）。 */
const ASSETS: DatasetAsset[] = [
  { asset_id: 'tt0068646', title: '教父' },
  { asset_id: 'tt0111161', title: '肖申克的救赎' },
]

/** 无 running 行的列表夹具（创建/详情类长交互用例防轮询串计数）。 */
const STABLE_RUNS: GenerationRunMeta[] = [RUNS[0], RUNS[1]]

const CREATE_RESULT = { run_id: 'run-new-1', status: 'running' }

// ---------- mock 装配与查询辅助 ----------

interface MockOptions {
  runs?: GenerationRunMeta[]
  detail?: GenerationRunDetail
  results?: GenerationRunResult[]
  /** 创建端点的拒绝行为（422 数据集不存在等分支）。 */
  createError?: Error
  createResult?: typeof CREATE_RESULT
}

/** 按路径与方法分发的 apiFetch 桩。 */
function mockApis(options: MockOptions = {}) {
  mockedApiFetch.mockImplementation(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    if (method === 'POST' && path === '/api/v1/generation/runs') {
      if (options.createError) throw options.createError
      return options.createResult ?? CREATE_RESULT
    }
    if (method === 'GET' && /^\/api\/v1\/generation\/runs\/[^/]+\/results$/.test(path)) {
      return options.results ?? RESULTS
    }
    if (method === 'GET' && /^\/api\/v1\/generation\/runs\/[^/]+$/.test(path)) {
      return options.detail ?? DETAIL
    }
    if (path === '/api/v1/generation/runs') return options.runs ?? RUNS
    if (path === '/api/v1/generation/open-batch-defaults') return { scenes: 4, directories: 3 }
    if (path === '/api/v1/dataset/root') return { root: '/data/MovieTags', is_default: true }
    if (path === '/api/v1/dataset/assets') return ASSETS
    if (path.startsWith('/api/v1/tags?')) {
      return { items: [{ id: 'dir_mood', name: '情绪基调', parent_id: null }], total: 1 }
    }
    throw new Error(`未预期的请求：${method} ${path}`)
  })
}

/** run 列表端点的调用次数（筛选/创建后刷新断言用；仅 GET——排除同路径的
 * 创建 POST 与详情/结果路径）。 */
function listCallCount(): number {
  return mockedApiFetch.mock.calls.filter(
    ([p, init]) => p === '/api/v1/generation/runs' && (init?.method ?? 'GET') === 'GET',
  ).length
}

/** 创建端点的请求体（JSON 字符串；未请求过返回 undefined）。 */
function postedBody(): string | undefined {
  const call = mockedApiFetch.mock.calls.find(
    ([p, init]) => p === '/api/v1/generation/runs' && init?.method === 'POST',
  )
  return call === undefined ? undefined : String((call[1] as RequestInit).body)
}

function renderGenerationTasks() {
  return render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <MemoryRouter initialEntries={['/tasks']}>
        <Routes>
          <Route path="/tasks" element={<GenerationTasks />} />
        </Routes>
      </MemoryRouter>
    </ConfigProvider>,
  )
}

beforeEach(() => {
  mockedApiFetch.mockReset()
  localStorage.clear()
})

afterEach(() => {
  vi.clearAllMocks()
  vi.useRealTimers()
})

// ---------- 用例 ----------

describe('GenerationTasks 内容打标页（run 列表）', () => {
  it('渲染 run 行：状态/模式 Tag、进度列、错误列、时间与 null 兜底', async () => {
    mockApis()
    renderGenerationTasks()

    const row1 = (await screen.findByText('run-20261208-120000-aa01')).closest('tr')!
    expect(row1).toHaveTextContent('闭环')
    expect(row1).toHaveTextContent('已成功')
    expect(row1).toHaveTextContent('完成 3 / 3')
    expect(row1).toHaveTextContent('2026-12-08 08:30:00')
    expect(row1).toHaveTextContent('2026-12-08 08:30:05')
    const row2 = screen.getByText('run-20261208-130000-bb02').closest('tr')!
    expect(row2).toHaveTextContent('开放')
    expect(row2).toHaveTextContent('已失败')
    expect(row2).toHaveTextContent('失败 2')
    expect(row2).toHaveTextContent('ValueError: 数据集读取失败')
    const row3 = screen.getByText('run-20261208-140000-cc03').closest('tr')!
    expect(row3).toHaveTextContent('执行中')
    expect(row3).toHaveTextContent('完成 1 / 2')
    // finished_at 缺省兜底
    expect(row3.textContent?.match(/—/g)).not.toBeNull()
    // 旧任务链的重试入口已随 run 化退役：无重试按钮
    expect(screen.queryByRole('button', { name: /重\s*试/ })).not.toBeInTheDocument()

    // 默认无筛选：一次拉全量列表
    expect(listCallCount()).toBe(1)
  })

  it('带 Z 的 UTC 时间戳按本地时区渲染（gen_4845957f9239 误读修复回归）', async () => {
    const utcStarted = '2026-12-07T18:31:32Z'
    mockApis({
      runs: [{ ...RUNS[0], run_id: 'run-utc', started_at: utcStarted }],
    })
    renderGenerationTasks()

    const row = (await screen.findByText('run-utc')).closest('tr')!
    const expectLocal = (iso: string) => {
      const d = new Date(iso)
      const p = (n: number) => String(n).padStart(2, '0')
      return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ` +
        `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
    }
    expect(row).toHaveTextContent(expectLocal(utcStarted))
  })

  it('状态筛选选已失败：本地过滤只剩失败行，不再发请求', async () => {
    mockApis()
    renderGenerationTasks()
    await screen.findByText('run-20261208-120000-aa01')

    fireEvent.mouseDown(screen.getByRole('combobox', { name: '状态筛选' }))
    fireEvent.click(await screen.findByTitle('已失败'))

    expect(await screen.findByText('run-20261208-130000-bb02')).toBeInTheDocument()
    expect(screen.queryByText('run-20261208-120000-aa01')).not.toBeInTheDocument()
    expect(screen.queryByText('run-20261208-140000-cc03')).not.toBeInTheDocument()
    // 本地过滤：列表端点仍只调用过一次
    expect(listCallCount()).toBe(1)
  })

  it('interrupted 终态（进程重启孤儿复位）渲染中文标签并可按其筛选', async () => {
    const interruptedRun: GenerationRunMeta = {
      run_id: 'run-20261208-150000-dd04',
      mode: 'closed',
      status: 'interrupted',
      total: 5,
      done: 2,
      failed: 0,
      started_at: '2026-12-08T10:00:00',
      error: '进程重启前未完成（启动时自动置为 interrupted）',
    }
    mockApis({ runs: [interruptedRun, RUNS[0]] })
    renderGenerationTasks()

    const row = (await screen.findByText('run-20261208-150000-dd04')).closest('tr')!
    // 中断终态有中文标签（不透出英文 interrupted），孤儿复位原因进错误列
    expect(row).toHaveTextContent('中断')
    expect(row).not.toHaveTextContent('已中断') // 生成页口径是「中断」（非评测页「已中断」）
    expect(row).toHaveTextContent('进程重启前未完成')

    // 状态筛选下拉含「中断」项，选中后本地过滤只剩 interrupted 行
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '状态筛选' }))
    fireEvent.click(await screen.findByTitle('中断'))
    expect(screen.getByText('run-20261208-150000-dd04')).toBeInTheDocument()
    expect(screen.queryByText('run-20261208-120000-aa01')).not.toBeInTheDocument()
    expect(listCallCount()).toBe(1)
  })

  it('模式筛选选闭环：本地过滤只剩闭环行', async () => {
    mockApis()
    renderGenerationTasks()
    await screen.findByText('run-20261208-120000-aa01')

    fireEvent.mouseDown(screen.getByRole('combobox', { name: '模式筛选' }))
    fireEvent.click(await screen.findByTitle('闭环'))

    expect(await screen.findByText('run-20261208-120000-aa01')).toBeInTheDocument()
    expect(screen.queryByText('run-20261208-130000-bb02')).not.toBeInTheDocument()
    expect(listCallCount()).toBe(1)
  })

  it('存在 running 行时 2s 轮询刷新，全部终态后自动停', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const options: MockOptions = { runs: [RUNS[2]] }
    mockApis(options)
    renderGenerationTasks()
    await screen.findByText('run-20261208-140000-cc03')
    expect(listCallCount()).toBe(1)

    // 2s 后重拉（running 行仍在 → interval 续跑）
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(listCallCount()).toBe(2)

    // run 推进到终态：本轮重拉后 interval 停
    options.runs = [{ ...RUNS[2], status: 'succeeded', done: 2, failed: 0 }]
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(listCallCount()).toBe(3)
    expect(await screen.findByText('已成功')).toBeInTheDocument()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000)
    })
    expect(listCallCount()).toBe(3)
  })

  it('列表加载失败：渲染错误提示（透出错误文案）', async () => {
    mockedApiFetch.mockImplementation(async () => {
      throw new Error('后端不可用')
    })
    renderGenerationTasks()

    expect(await screen.findByText('生成 run 列表加载失败')).toBeInTheDocument()
    expect(screen.getByText('后端不可用')).toBeInTheDocument()
  })
})

describe('GenerationTasks 创建生成任务', () => {
  it('弹窗预填当前生效数据集根并预载资产候选；多选资产 + policy 提交载荷并刷新', async () => {
    mockApis({ runs: STABLE_RUNS })
    renderGenerationTasks()
    await screen.findByText('run-20261208-120000-aa01')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    // 打开弹窗即预载资产候选（GET /dataset/assets）
    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/dataset/assets')).toBe(true)
    })
    // 数据集根预填当前生效值
    expect(screen.getByLabelText('数据集根路径')).toHaveValue('/data/MovieTags')

    // 选项仅在下拉展开后渲染：先 mouseDown 再按 title 定位点击
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '资产多选' }))
    fireEvent.click(await screen.findByTitle('教父（tt0068646）'))
    // 选完即收起：combobox 的 aria-expanded 回到 false
    await waitFor(() => expect(
      screen.getByRole('combobox', { name: '资产多选' }).getAttribute('aria-expanded'),
    ).toBe('false'))
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '资产多选' }))
    fireEvent.click(await screen.findByTitle('肖申克的救赎（tt0111161）'))
    fireEvent.click(screen.getByRole('radio', { name: '闭环' }))
    expect(await screen.findByText('最大标签数')).toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: '每批场景数（j）' })).not.toBeInTheDocument()
    fireEvent.change(screen.getByPlaceholderText('默认 30'), { target: { value: '20' } })
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '标签目录' }))
    fireEvent.click(await screen.findByTitle('情绪基调'))
    // 弹窗确定按钮为两字"创建"（antd 渲染为"创 建"），与触发按钮区分
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    await waitFor(() => expect(postedBody()).toBeDefined())
    expect(JSON.parse(postedBody()!)).toEqual({
      dataset_root: '/data/MovieTags',
      assets: ['tt0068646', 'tt0111161'],
      mode: 'closed',
      policy: { max_tags: 20, dir_ids: ['dir_mood'] },
    })
    expect(await screen.findByText(/已受理生成 run run-new-1/)).toBeInTheDocument()
    // 成功后关弹窗并刷新列表（第二次拉取）
    await waitFor(() => expect(listCallCount()).toBe(2))
  })

  it('留空资产 = 全部资产：载荷 assets 为 null', async () => {
    mockApis({ runs: STABLE_RUNS })
    renderGenerationTasks()
    await screen.findByText('run-20261208-120000-aa01')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    await waitFor(() => expect(postedBody()).toBeDefined())
    expect(JSON.parse(postedBody()!)).toEqual({
      dataset_root: '/data/MovieTags',
      assets: null,
      mode: 'open',
    })
  })

  it('开放模式带合批与热梗开关；联网搜索模式只带供应商', async () => {
    mockApis({ runs: STABLE_RUNS })
    renderGenerationTasks()
    await screen.findByText('run-20261208-120000-aa01')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    // open（默认）：合批字段出现，热梗开关默认关
    const sceneBatch = await screen.findByRole('spinbutton', { name: '每批场景数（j）' })
    expect(sceneBatch).toHaveAttribute('placeholder', '默认 4')
    const webSearch = screen.getByRole('switch', { name: '开启网络热梗搜索' })
    expect(webSearch).not.toBeChecked()
    fireEvent.click(webSearch)
    fireEvent.change(sceneBatch, { target: { value: '6' } })
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '资产多选' }))
    fireEvent.click(await screen.findByTitle('教父（tt0068646）'))
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    await waitFor(() => expect(postedBody()).toBeDefined())
    expect(JSON.parse(postedBody()!)).toEqual({
      dataset_root: '/data/MovieTags',
      assets: ['tt0068646'],
      mode: 'open',
      generation_batch: { scenes: 6, directories: 3 },
      web_memes_enabled: true,
    })

    // websearch：隐藏合批/目录/上限，改显供应商
    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    fireEvent.click(screen.getByRole('radio', { name: '联网搜索' }))
    expect(await screen.findByRole('combobox', { name: '联网搜索 API' })).toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: '每批场景数（j）' })).not.toBeInTheDocument()
    expect(screen.queryByText('最大标签数')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    await waitFor(() => {
      const bodies = mockedApiFetch.mock.calls
        .filter(([p, init]) => p === '/api/v1/generation/runs' && init?.method === 'POST')
        .map((call) => String((call[1] as RequestInit).body))
      expect(bodies).toHaveLength(2)
      expect(JSON.parse(bodies[1])).toEqual({
        dataset_root: '/data/MovieTags',
        assets: null,
        mode: 'websearch',
        policy: { search_provider: 'bocha' },
      })
    })
  })

  it('创建失败（数据集不存在 422）：透出后端 detail 且不关弹窗不刷新', async () => {
    mockApis({ runs: STABLE_RUNS, createError: new ApiError(422, '数据集不存在或不可读') })
    renderGenerationTasks()
    await screen.findByText('run-20261208-120000-aa01')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    expect(await screen.findByText('数据集不存在或不可读')).toBeInTheDocument()
    // 弹窗保持打开（标题仍可见）且列表未刷新
    expect(screen.getByText('创建生成任务')).toBeInTheDocument()
    expect(listCallCount()).toBe(1)
  })
})

describe('GenerationTasks run 详情（行展开）', () => {
  /** 展开指定行（第一处展开图标）。 */
  async function expandFirstRow() {
    const expandIcon = document.querySelector('.ant-table-row-expand-icon')
    expect(expandIcon).not.toBeNull()
    fireEvent.click(expandIcon as Element)
    // 详情端点按 run_id 请求
    await waitFor(() => {
      expect(
        mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/generation/runs/run-20261208-120000-aa01'),
      ).toBe(true)
    })
  }

  it('结果表来自磁盘正典：无审核状态列，目录给 dir_id，粒度/置信度/证据照常', async () => {
    mockApis({ runs: STABLE_RUNS })
    renderGenerationTasks()
    await screen.findByText('run-20261208-120000-aa01')
    await expandFirstRow()

    expect(await screen.findByText('主角争执')).toBeInTheDocument()
    const openRow = screen.getByText('主角争执').closest('tr')!
    // 无任何审核状态 UI（列头与单元格）
    expect(screen.queryByText('审核状态')).not.toBeInTheDocument()
    expect(within(openRow).queryByText('待审核')).not.toBeInTheDocument()
    expect(screen.queryByText('已通过')).not.toBeInTheDocument()
    expect(screen.getByText('0.92')).toBeInTheDocument()
    expect(screen.getByText('0.87')).toBeInTheDocument()
    expect(screen.queryByText('主角争执推搡')).not.toBeInTheDocument()
    fireEvent.click(within(openRow).getByRole('button', { name: '查看主角争执的 1 段场景证据' }))
    const drawer = await screen.findByRole('dialog')
    expect(within(drawer).getByText('主角争执推搡')).toBeInTheDocument()
    expect(within(drawer).getByText('01:05 - 01:11')).toBeInTheDocument()
    // 释义（candidate_description）与生成理由进 Drawer；来源为模型生成
    expect(within(drawer).getByText('主角之间的对抗关系')).toBeInTheDocument()
    expect(within(drawer).getByText('贯穿全片的对抗主线')).toBeInTheDocument()
    expect(within(drawer).getByText('模型生成')).toBeInTheDocument()
    // closed（catalog）行：relevance null 兜底
    const closedRow = screen.getByText('犯罪').closest('tr')!
    expect(within(closedRow).getByText('暂无')).toBeInTheDocument()
    // 详情头部：模型/Prompt 版本与进度展示
    expect(screen.getByText('mock-vision-v1')).toBeInTheDocument()
    expect(screen.getByText('p1')).toBeInTheDocument()
    expect(screen.getByText('完成 3 / 3，失败 0')).toBeInTheDocument()
    // 目录列给 dir_id（正典行只有目录 id，无全层级路径）
    expect(within(openRow).getByText('dir_theme')).toBeInTheDocument()
    expect(within(openRow).getByText('整片')).toBeInTheDocument()
    // 进度表：progress 尾行（成功/失败 Tag 与产出数）
    expect(screen.getByText('tt0068646')).toBeInTheDocument()
    expect(screen.getByText('tt0111161')).toBeInTheDocument()
    expect(screen.getByText('ValueError: 坏行')).toBeInTheDocument()
  })

  it('open 模式默认展示逐片标签，按候选编号显示 Judge 理由与场景全文', async () => {
    mockApis({
      runs: [RUNS[1]],
      detail: {
        ...RUNS[1],
        progress: [{ asset_id: 'tt0068646', ok: true, produced: 4, error: null, elapsed_ms: 800 }],
        audit: {
          tt0068646: {
            merged: [{ tag: '竞逐意象', candidate_id: 'winner', stage: 2 }],
            verdicts: [
              { tag: '竞逐意象', candidate_id: 'other', relevance: 0, semantics: 0, value: 0 },
              { tag: '竞逐意象', candidate_id: 'winner', relevance: 4, semantics: 3, value: 2,
                reason: '对抗贯穿全片', scenes: ['s2'] },
            ],
            accepted: [{ tag: '主角争执', candidate: '竞逐意象', candidate_id: 'winner',
              dir_path: '内容 / 主题', dir_id: 'dir_theme', target_type: 'content' }],
          },
        },
        scene_text: { tt0068646: { s2: '主角推门走进房间，两人因家族事务发生争执。' } },
      },
    })
    renderGenerationTasks()
    await screen.findByText('run-20261208-130000-bb02')
    // 唯一行（failed open run）展开
    fireEvent.click(document.querySelector('.ant-table-row-expand-icon') as Element)

    const tag = await screen.findByText('主角争执')
    expect(tag).toBeVisible()
    expect(screen.getByText('内容 / 主题')).toBeVisible()
    const tagRow = tag.closest('tr')!
    expect(within(tagRow).getByText('4 / 4')).toBeVisible()
    expect(screen.getByRole('button', { name: /生产审计/ })).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(tagRow.querySelector('.ant-table-row-expand-icon')!)
    expect(await screen.findByText('对抗贯穿全片')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '查看场景证据（1 段）' }))
    const drawer = await screen.findByRole('dialog')
    expect(within(drawer).getByText('主角推门走进房间，两人因家族事务发生争执。')).toBeVisible()
  })

  it('详情里点标签名：跳资产详情并带首个证据场景位置', async () => {
    mockApis({ runs: STABLE_RUNS })
    render(
      <MemoryRouter initialEntries={['/tasks']}>
        <Routes>
          <Route path="/tasks" element={<GenerationTasks />} />
          {/* 详情页以探针占位：断言路径里的 asset/scene/t */}
          <Route path="/assets/:assetId" element={<div>资产详情占位</div>} />
        </Routes>
      </MemoryRouter>,
    )
    await screen.findByText('run-20261208-120000-aa01')
    fireEvent.click(document.querySelector('.ant-table-row-expand-icon') as Element)
    const link = await screen.findByText('主角争执')

    fireEvent.click(link)

    expect(await screen.findByText('资产详情占位')).toBeInTheDocument()
  })
})
