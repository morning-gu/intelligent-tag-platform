// 内容打标页测试（单影片全宽工作台 + 统一双 Tab 与三模式差异化审计）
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

const RUNS: GenerationRunMeta[] = [
  {
    run_id: 'run-20261208-120000-aa01',
    mode: 'closed',
    status: 'succeeded',
    asset_id: 'tt0068646',
    asset_name: '教父',
    assets: ['tt0068646'],
    produced: 2,
    elapsed_ms: 5000,
    started_at: '2026-12-08T08:30:00',
    finished_at: '2026-12-08T08:30:05',
    error: null,
    model_version: 'mock-vision-v1',
    prompt_version: '2',
  },
  {
    run_id: 'run-20261208-130000-bb02',
    mode: 'open',
    status: 'failed',
    asset_id: 'tt0111161',
    asset_name: '肖申克的救赎',
    assets: ['tt0111161'],
    produced: 0,
    elapsed_ms: 3000,
    started_at: '2026-12-08T09:00:00',
    finished_at: '2026-12-08T09:00:03',
    error: 'ValueError: 数据集读取失败',
  },
  {
    run_id: 'run-20261208-140000-cc03',
    mode: 'open',
    status: 'running',
    asset_id: 'tt0110912',
    asset_name: '低俗小说',
    assets: ['tt0110912'],
    started_at: '2026-12-08T09:10:00',
  },
]

const CLOSED_DETAIL: GenerationRunDetail = {
  ...RUNS[0],
  progress: [{ asset_id: 'tt0068646', ok: true, produced: 2, error: null, elapsed_ms: 5000 }],
  closed_audit: {
    tt0068646: {
      mode: 'closed',
      asset_id: 'tt0068646',
      asset_name: '教父',
      funnel: {
        n_recall: 10,
        n_mentioned: 5,
        n_kept: 2,
        n_gate: 2,
        n_unmountable: 1,
        n_m_cap: 0,
        n_fabricated: 0,
        n_batches: 2,
        parse_retries: 0,
        max_tags: 30,
      },
      trace: {
        max_tags: 30,
        candidates: [
          {
            tag_id: 'tag-crime-1',
            tag_name: '犯罪',
            dir_id: 'dir_genre',
            recall: 0.81,
            batch: 0,
            outcome: 'kept',
            applicability: 5,
            sf: 0.87,
            target_type: 'content',
            target_id: null,
          },
          {
            tag_id: 'tag-comedy-1',
            tag_name: '喜剧',
            dir_id: 'dir_genre',
            recall: 0.42,
            batch: 0,
            outcome: 'gate',
            applicability: 2,
            sf: null,
            target_type: 'content',
            target_id: null,
          },
        ],
        batches: [{ dir_id: 'dir_genre', batch: 0, n: 2, parse_retried: false }],
        fabricated: [],
      },
      directory_paths: { dir_genre: '内容特征标签/主类型' },
      confidence: [
        {
          tag_id: 'tag-crime-1',
          tag_name: '犯罪',
          sevi_scores: [0.9, 0.9, 0.9],
          variance: 0,
          c_cons: 1,
          cons_partial: false,
          verify_score: { content: { r: 1, sufficiency: '充分', t: 5, v: 5 } },
          ver_weights: { content: 1 },
          c_ver: 1,
          ver_partial: false,
          modality_scores: { content: 5, scene: 4, frame: 4 },
          s_values: { content: 1, scene: 0.75, frame: 0.75 },
          pairwise_d: { d12: 0.25, d13: 0.25, d23: 0 },
          c_s: 0.8333,
          c_c: 0.25,
          c_mod: 0.7917,
          mod_partial: false,
          c_raw: 0.92,
        },
      ],
      has_llm_raw: true,
    },
  },
  scene_text: { tt0068646: { s2: '主角推门走进房间，两人因家族事务发生争执。' } },
}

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
    dir_name: '主题',
    dir_path: '内容特征标签/主题',
    target_type: 'content',
    target_id: 'tt0068646',
    alias_name: null,
    generation_reason: '贯穿全片的对抗主线',
    evidence_scores: null,
    candidate_sources: [],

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
    dir_name: '主类型',
    dir_path: '内容特征标签/主类型',
    target_type: 'content',
    target_id: 'tt0068646',
    alias_name: null,
    generation_reason: null,
    evidence_scores: null,
    candidate_sources: [],

  },
]

const ASSETS: DatasetAsset[] = [
  { asset_id: 'tt0068646', title: '教父' },
  { asset_id: 'tt0111161', title: '肖申克的救赎' },
]

const STABLE_RUNS: GenerationRunMeta[] = [RUNS[0], RUNS[1]]
const CREATE_RESULT = { run_id: 'run-new-1', status: 'running' }
const CLOSED_RUNNING_RUN: GenerationRunMeta = {
  ...RUNS[0],
  run_id: 'run-20261208-150000-dd04',
  status: 'running',
  finished_at: undefined,
}
const CLOSED_RUNNING_DETAIL: GenerationRunDetail = {
  ...CLOSED_DETAIL,
  ...CLOSED_RUNNING_RUN,
  total: 2,
  done: 1,
  failed: 0,
}

/** /library/tree 目录树夹具（directoryOptions 的数据源契约）：节点带
 * dir_type 与 applicable_scope（拍板 6 粒度跟随目录联动的数据前提）。 */
interface DirectoryTreeFixture {
  version: string
  dirs: {
    dir_id: string
    dir_name: string
    dir_type: string | null
    applicable_scope: string | null
    children: unknown[]
  }[]
}

/** 一个静态目录 + 一个联网目录（联网模式只应列出后者）。 */
const WS_DIRECTORY_TREE: DirectoryTreeFixture = {
  version: 'test-v1',
  dirs: [
    { dir_id: 'dir_static_1', dir_name: '剧情风格', dir_type: 'dir_static', applicable_scope: null, children: [] },
    { dir_id: 'dir_online_1', dir_name: '获奖情况', dir_type: 'dir_online', applicable_scope: null, children: [] },
  ],
}

/** 粒度联动夹具：单一 applicable_scope=scene 的静态目录。 */
const SCENE_DIRECTORY_TREE: DirectoryTreeFixture = {
  version: 'test-v1',
  dirs: [
    { dir_id: 'dir_scene_1', dir_name: '情节事件', dir_type: 'dir_static', applicable_scope: 'scene', children: [] },
  ],
}

interface MockOptions {
  runs?: GenerationRunMeta[]
  detail?: GenerationRunDetail
  results?: GenerationRunResult[]
  createError?: Error
  createResult?: typeof CREATE_RESULT
  directoryTree?: DirectoryTreeFixture
}

function mockApis(options: MockOptions = {}) {
  mockedApiFetch.mockImplementation(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    if (method === 'POST' && path === '/api/v1/generation/runs') {
      if (options.createError) throw options.createError
      return options.createResult ?? CREATE_RESULT
    }
    if (method === 'POST' && /^\/api\/v1\/generation\/runs\/[^/]+\/cancel$/.test(path)) {
      return { ok: true }
    }
    if (method === 'DELETE' && /^\/api\/v1\/generation\/runs\/[^/]+$/.test(path)) {
      return { ok: true }
    }
    if (method === 'GET' && /^\/api\/v1\/generation\/runs\/[^/]+\/results$/.test(path)) {
      return options.results ?? RESULTS
    }
    if (method === 'GET' && /^\/api\/v1\/generation\/runs\/[^/]+$/.test(path)) {
      return options.detail ?? CLOSED_DETAIL
    }
    if (path === '/api/v1/generation/runs') return options.runs ?? RUNS
    if (path === '/api/v1/dataset/assets') return ASSETS
    if (path === '/api/v1/library/tree') {
      return (
        options.directoryTree ?? {
          version: 'test-v1',
          dirs: [
            { dir_id: 'dir_mood', dir_name: '情绪基调', dir_type: null, applicable_scope: null, children: [] },
          ],
        }
      )
    }
    throw new Error(`未预期的请求：${method} ${path}`)
  })
}

function listCallCount(): number {
  return mockedApiFetch.mock.calls.filter(
    ([p, init]) => p === '/api/v1/generation/runs' && (init?.method ?? 'GET') === 'GET',
  ).length
}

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
          <Route path="/assets/:assetId" element={<div>资产详情占位</div>} />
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

describe('GenerationTasks 内容打标页（单影片任务列表与行内展开详情）', () => {
  it('按指定顺序展示任务列表列且默认折叠，点击行后向下展开任务详情', async () => {
    mockApis()
    renderGenerationTasks()

    const listSection = await screen.findByLabelText('生成任务列表')
    const row1 = (await within(listSection).findByText('教父')).closest('tr')!

    // 表头列顺序：Run ID、影片名称、产出标签数、任务模式、当前状态、开始时间、结束时间、操作
    const headers = within(listSection)
      .getAllByRole('columnheader')
      .map((el) => el.textContent?.trim())
      .filter((text) => Boolean(text))
    expect(headers).toEqual([
      'Run ID',
      '影片名称',
      '产出标签数',
      '任务模式',
      '当前状态',
      '开始时间',
      '结束时间',
      '操作',
    ])

    expect(row1).toHaveTextContent('run-20261208-120000-aa01')
    expect(row1).not.toHaveTextContent('tt0068646')
    expect(row1).toHaveTextContent('闭环')
    expect(row1).toHaveTextContent('已成功')
    expect(row1).toHaveTextContent('2 条')
    expect(row1).toHaveTextContent('2026-12-08 08:30:00')
    expect(row1).toHaveTextContent('2026-12-08 08:30:05')
    expect(row1).not.toHaveTextContent(/完成\s*\d+\s*\//)

    const row2 = within(listSection).getByText('肖申克的救赎').closest('tr')!
    expect(row2).toHaveTextContent('开放')
    expect(row2).toHaveTextContent('已失败')
    expect(row2).not.toHaveTextContent('ValueError: 数据集读取失败')

    // 默认折叠：未点击任务前不渲染任务详情
    expect(screen.queryByLabelText('任务详情')).not.toBeInTheDocument()

    // 点击任务行向下展开详情
    fireEvent.click(row1)
    const detailSection = await screen.findByLabelText('任务详情')
    expect(await within(detailSection).findByText('生成模型')).toBeInTheDocument()
    expect(within(detailSection).queryByText('2026-12-08 08:30:05')).not.toBeInTheDocument()
    expect(within(detailSection).queryByText(/完成\s*\d+\s*\//)).not.toBeInTheDocument()
    expect(listCallCount()).toBe(1)
  })

  it('状态/模式筛选本地过滤，不再发请求', async () => {
    mockApis()
    renderGenerationTasks()
    const listSection = await screen.findByLabelText('生成任务列表')
    await within(listSection).findByText('教父')

    fireEvent.mouseDown(screen.getByRole('combobox', { name: '状态筛选' }))
    fireEvent.click(await screen.findByTitle('已失败'))

    expect(await within(listSection).findByText('肖申克的救赎')).toBeInTheDocument()
    expect(within(listSection).queryByText('教父')).not.toBeInTheDocument()
    expect(listCallCount()).toBe(1)
  })

  it('存在 running 行时 2s 轮询刷新，全部终态后自动停', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const options: MockOptions = {
      runs: [RUNS[2]],
      detail: { ...RUNS[2], progress: [] },
    }
    mockApis(options)
    renderGenerationTasks()
    const listSection = await screen.findByLabelText('生成任务列表')
    await within(listSection).findByText('低俗小说')
    expect(listCallCount()).toBe(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(listCallCount()).toBe(2)

    options.runs = [{ ...RUNS[2], status: 'succeeded', produced: 3 }]
    options.detail = { ...RUNS[2], status: 'succeeded', produced: 3, progress: [] }
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(listCallCount()).toBe(3)
    expect(await within(listSection).findByText('已成功')).toBeInTheDocument()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000)
    })
    expect(listCallCount()).toBe(3)
  })

  it('终态任务行删除：确认后调用 DELETE、刷新列表、展开行收起', async () => {
    mockApis({ runs: STABLE_RUNS })
    renderGenerationTasks()
    const listSection = await screen.findByLabelText('生成任务列表')
    const row1 = (await within(listSection).findByText('教父')).closest('tr')!

    // 先展开该行，删除后展开详情应一并收起
    fireEvent.click(row1)
    const detailSection = await screen.findByLabelText('任务详情')
    expect(await within(detailSection).findByText('生成模型')).toBeInTheDocument()

    fireEvent.click(within(row1).getByRole('button', { name: /删\s*除/ }))
    fireEvent.click(await screen.findByRole('button', { name: /确\s*定/ }))

    expect(await screen.findByText(/已删除任务 run-20261208-120000-aa01/)).toBeInTheDocument()
    expect(
      mockedApiFetch.mock.calls.some(
        ([p, init]) =>
          p === '/api/v1/generation/runs/run-20261208-120000-aa01' && init?.method === 'DELETE',
      ),
    ).toBe(true)
    // 删除触发列表重拉（reloadTick），展开中的详情行收起
    await waitFor(() => expect(listCallCount()).toBe(2))
    // antd 收起展开行时保留 DOM 仅切 display:none，故断言不可见而非不在文档
    expect(screen.queryByLabelText('任务详情')).not.toBeVisible()
  })

  it('running 行删除按钮禁用，Popconfirm 不触发', async () => {
    mockApis()
    renderGenerationTasks()
    const listSection = await screen.findByLabelText('生成任务列表')
    const runningRow = (await within(listSection).findByText('低俗小说')).closest('tr')!
    const deleteBtn = within(runningRow).getByRole('button', { name: /删\s*除/ })
    expect(deleteBtn).toBeDisabled()

    fireEvent.click(deleteBtn)
    expect(screen.queryByRole('button', { name: /确\s*定/ })).not.toBeInTheDocument()
    expect(mockedApiFetch.mock.calls.some(([_p, init]) => init?.method === 'DELETE')).toBe(false)
  })

  it('列表加载失败：渲染错误提示', async () => {
    mockedApiFetch.mockImplementation(async () => {
      throw new Error('后端不可用')
    })
    renderGenerationTasks()

    expect(await screen.findByText('生成任务列表加载失败')).toBeInTheDocument()
    expect(screen.getByText('后端不可用')).toBeInTheDocument()
  })
})

describe('GenerationTasks 创建打标任务（单选影片 + 复用内容管理数据集）', () => {
  it.each(['closed', 'open'])('单选影片必填，%s 模式仅提交相应的生成策略', async (mode) => {
    mockApis({ runs: STABLE_RUNS })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/dataset/assets')).toBe(true)
    })

    // 不再要求输入数据集根
    expect(screen.queryByLabelText('数据集根路径')).not.toBeInTheDocument()
    // 内容级 Top-N / 打标粒度两模式统一显示（默认闭环态即渲染）
    expect(screen.getByPlaceholderText('默认 10')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '全片' })).toBeChecked()

    // 未选影片直接提交被拦截
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))
    expect(await screen.findByText('请选择一部要打标的影片')).toBeInTheDocument()
    expect(postedBody()).toBeUndefined()

    fireEvent.mouseDown(screen.getByRole('combobox', { name: '选择影片' }))
    fireEvent.click(await screen.findByTitle('教父（tt0068646）'))
    fireEvent.click(screen.getByRole('radio', { name: '闭环' }))
    fireEvent.change(await screen.findByPlaceholderText('默认 10'), { target: { value: '20' } })
    if (mode === 'open') {
      // 切开放后 Top-N 值保留（统一字段不再随模式卸载）；waitFor 等分支重渲染落盘
      fireEvent.click(screen.getByRole('radio', { name: '开放' }))
      await waitFor(() => {
        expect(screen.getByRole('switch', { name: '开启网络热梗搜索' })).toBeInTheDocument()
      })
    }
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '标签目录' }))
    fireEvent.click(await screen.findByTitle('情绪基调'))
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    await waitFor(() => expect(postedBody()).toBeDefined())
    expect(JSON.parse(postedBody()!)).toEqual({
      assets: ['tt0068646'],
      mode,
      // open 模式热梗开关恒带（默认关闭），内部执行参数（合批/并发度）不再由前端提交
      ...(mode === 'open' ? { web_memes_enabled: false } : {}),
      // target_scopes 两模式恒发（默认仅内容级）；max_tags 两模式均选填
      policy: { dir_ids: ['dir_mood'], max_tags: 20, target_scopes: ['content'] },
    })
    expect(await screen.findByText(/已创建打标任务 run-new-1/)).toBeInTheDocument()
  })

  it('创建失败（422）：透出错误且保持弹窗打开', async () => {
    mockApis({ runs: STABLE_RUNS, createError: new ApiError(422, '数据集不存在或不可读') })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/dataset/assets')).toBe(true)
    })
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '选择影片' }))
    fireEvent.click(await screen.findByTitle('教父（tt0068646）'))
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    expect(await screen.findByText('数据集不存在或不可读')).toBeInTheDocument()
    expect(screen.getByText('创建打标任务')).toBeInTheDocument()
  })

  it('open 模式不渲染合批/并发/搜索引擎字段，仅保留两个特性开关', async () => {
    mockApis({ runs: STABLE_RUNS })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/dataset/assets')).toBe(true)
    })

    // 默认闭环，切到开放后两个特性开关才渲染
    fireEvent.click(screen.getByRole('radio', { name: '开放' }))
    expect(await screen.findByRole('switch', { name: '开启网络热梗搜索' })).toBeInTheDocument()

    // 内部执行参数（每批场景数 / 每批目录数 / 模型请求并发度 / 搜索引擎单选）全部下线
    expect(screen.queryByRole('spinbutton', { name: '每批场景数' })).not.toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: '每批目录数' })).not.toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: '模型请求并发度' })).not.toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: '千帆' })).not.toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: '博查' })).not.toBeInTheDocument()
    // 对外配置只留两个业务特性开关
    expect(screen.getByRole('switch', { name: '开启网络热梗搜索' })).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: '开启相似影片参考' })).toBeInTheDocument()
  })

  it('open 模式字段顺序：内容级 Top-N 与最低置信度在热梗搜索开关之前（与闭环一致）', async () => {
    mockApis({ runs: STABLE_RUNS })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/dataset/assets')).toBe(true)
    })
    fireEvent.click(screen.getByRole('radio', { name: '开放' }))
    await screen.findByRole('switch', { name: '开启网络热梗搜索' })

    // 两个标量字段都排在特性开关之前（闭合同序：Top-N → 最低置信度 → 开关组）
    const topN = screen.getByText('内容级 Top-N')
    const minConf = screen.getByText('最低置信度')
    const meme = screen.getByRole('switch', { name: '开启网络热梗搜索' })
    expect(topN.compareDocumentPosition(meme) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(minConf.compareDocumentPosition(meme) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('开启热梗提交 provider=bocha，载荷不含内部执行参数键', async () => {
    // 独立 run_id 避免命中前序用例残留的 antd message（motion 关闭后 leave 不卸载）
    mockApis({ runs: STABLE_RUNS, createResult: { run_id: 'run-create-on', status: 'running' } })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/dataset/assets')).toBe(true)
    })
    fireEvent.click(screen.getByRole('radio', { name: '开放' }))
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '选择影片' }))
    fireEvent.click(await screen.findByTitle('教父（tt0068646）'))
    const webSearch = await screen.findByRole('switch', { name: '开启网络热梗搜索' })
    expect(webSearch).not.toBeChecked()
    fireEvent.click(webSearch)
    expect(webSearch).toBeChecked()
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    await waitFor(() => expect(postedBody()).toBeDefined())
    expect(JSON.parse(postedBody()!)).toEqual({
      assets: ['tt0068646'],
      mode: 'open',
      web_memes_enabled: true,
      web_memes_provider: 'bocha',
      policy: { target_scopes: ['content'] },
    })
    expect(await screen.findByText(/已创建打标任务 run-create-on/)).toBeInTheDocument()
  })

  it('关闭热梗（默认态）web_memes_enabled 恒带 false 且不带 provider 键', async () => {
    mockApis({ runs: STABLE_RUNS, createResult: { run_id: 'run-create-off', status: 'running' } })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/dataset/assets')).toBe(true)
    })
    fireEvent.click(screen.getByRole('radio', { name: '开放' }))
    expect(await screen.findByRole('switch', { name: '开启网络热梗搜索' })).not.toBeChecked()
    expect(screen.getByRole('switch', { name: '开启相似影片参考' })).not.toBeChecked()
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '选择影片' }))
    fireEvent.click(await screen.findByTitle('教父（tt0068646）'))
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    await waitFor(() => expect(postedBody()).toBeDefined())
    expect(JSON.parse(postedBody()!)).toEqual({
      assets: ['tt0068646'],
      mode: 'open',
      web_memes_enabled: false,
      policy: { target_scopes: ['content'] },
    })
    expect(await screen.findByText(/已创建打标任务 run-create-off/)).toBeInTheDocument()
  })

  it('开启相似影片参考提交 film_references_enabled=true，载荷不含内部执行参数键', async () => {
    // 独立 run_id 避免命中前序用例残留的 antd message（motion 关闭后 leave 不卸载）
    mockApis({ runs: STABLE_RUNS, createResult: { run_id: 'run-create-filmref', status: 'running' } })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/dataset/assets')).toBe(true)
    })
    fireEvent.click(screen.getByRole('radio', { name: '开放' }))
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '选择影片' }))
    fireEvent.click(await screen.findByTitle('教父（tt0068646）'))
    const filmRef = await screen.findByRole('switch', { name: '开启相似影片参考' })
    expect(filmRef).not.toBeChecked()
    fireEvent.click(filmRef)
    expect(filmRef).toBeChecked()
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    await waitFor(() => expect(postedBody()).toBeDefined())
    expect(JSON.parse(postedBody()!)).toEqual({
      assets: ['tt0068646'],
      mode: 'open',
      web_memes_enabled: false,
      film_references_enabled: true,
      policy: { target_scopes: ['content'] },
    })
    expect(await screen.findByText(/已创建打标任务 run-create-filmref/)).toBeInTheDocument()
  })

  it('联网搜索模式：标签目录只列 dir_online，表单无搜索引擎，载荷带 dir_ids', async () => {
    // 独立 run_id 避免命中前序用例残留的 antd message（motion 关闭后 leave 不卸载）
    mockApis({
      runs: STABLE_RUNS,
      directoryTree: WS_DIRECTORY_TREE,
      createResult: { run_id: 'run-create-wsdir', status: 'running' },
    })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/dataset/assets')).toBe(true)
    })

    // 与既有用例同序：先选影片再切模式（useWatch 的分支渲染随后续渲染生效）
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '选择影片' }))
    fireEvent.click(await screen.findByTitle('教父（tt0068646）'))
    fireEvent.click(screen.getByRole('radio', { name: '联网搜索' }))

    // 等分支切换完成：websearch 分支的标签目录下拉就位
    //（waitFor 逐轮重查，避免 findBy 拿到分支重挂载前的瞬态节点）
    await waitFor(() => {
      expect(screen.queryByRole('combobox', { name: '标签目录' })).toBeInTheDocument()
    })

    // 搜索引擎下拉已删除（后端默认 bocha，前端不再提交）
    expect(screen.queryByLabelText('联网搜索 API')).not.toBeInTheDocument()

    // 标签目录只列 dir_online 选项（dir_static 不出现），不选表示全部
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '标签目录' }))
    expect(await screen.findByTitle('获奖情况')).toBeInTheDocument()
    expect(screen.queryByTitle('剧情风格')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTitle('获奖情况'))

    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))
    await waitFor(() => expect(postedBody()).toBeDefined())
    expect(JSON.parse(postedBody()!)).toEqual({
      assets: ['tt0068646'],
      mode: 'websearch',
      policy: { dir_ids: ['dir_online_1'] },
    })
    expect(await screen.findByText(/已创建打标任务 run-create-wsdir/)).toBeInTheDocument()
  })

  it('联网搜索模式：从开放模式切换后，载荷只含联网目录且不带最低置信度', async () => {
    // 独立 run_id 避免命中前序用例残留的 antd message（motion 关闭后 leave 不卸载）
    mockApis({
      runs: STABLE_RUNS,
      directoryTree: WS_DIRECTORY_TREE,
      createResult: { run_id: 'run-create-wsprune', status: 'running' },
    })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')

    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/dataset/assets')).toBe(true)
    })

    // 开放模式：选影片、选一个静态目录 + 一个联网目录、填最低置信度
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '选择影片' }))
    fireEvent.click(await screen.findByTitle('教父（tt0068646）'))
    // 默认闭环 → 先切开放（目录可选多个、两字段统一显示）
    fireEvent.click(screen.getByRole('radio', { name: '开放' }))
    await waitFor(() => {
      expect(screen.getByRole('switch', { name: '开启网络热梗搜索' })).toBeInTheDocument()
    })
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '标签目录' }))
    fireEvent.click(await screen.findByTitle('剧情风格'))
    fireEvent.click(await screen.findByTitle('获奖情况'))
    fireEvent.change(screen.getByRole('spinbutton', { name: '最低置信度' }), { target: { value: '0.5' } })

    // 切到联网搜索：目录选择被修剪为联网目录（静态目录不带入）
    fireEvent.click(screen.getByRole('radio', { name: '联网搜索' }))
    await waitFor(() => {
      expect(screen.queryByText('剧情风格')).not.toBeInTheDocument()
      expect(screen.getByText('获奖情况')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))
    await waitFor(() => expect(postedBody()).toBeDefined())
    // 整体相等：不含 min_confidence、不含非联网目录 id、不含 search_provider
    expect(JSON.parse(postedBody()!)).toEqual({
      assets: ['tt0068646'],
      mode: 'websearch',
      policy: { dir_ids: ['dir_online_1'] },
    })
    expect(await screen.findByText(/已创建打标任务 run-create-wsprune/)).toBeInTheDocument()
  })
})

describe('GenerationTasks 创建弹窗统一（默认闭环 + 统一 Top-N/打标粒度 + 粒度跟随目录）', () => {
  function openCreateModal() {
    fireEvent.click(screen.getByRole('button', { name: '创建任务' }))
    return waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/dataset/assets')).toBe(true)
    })
  }

  async function selectAsset() {
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '选择影片' }))
    fireEvent.click(await screen.findByTitle('教父（tt0068646）'))
  }

  it('默认模式为闭环', async () => {
    mockApis({ runs: STABLE_RUNS })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')
    await openCreateModal()

    expect(screen.getByRole('radio', { name: '闭环' })).toBeChecked()
    expect(screen.getByRole('radio', { name: '开放' })).not.toBeChecked()
    expect(screen.getByRole('radio', { name: '联网搜索' })).not.toBeChecked()
  })

  it('两模式统一显示内容级 Top-N 与打标粒度，默认仅内容级', async () => {
    mockApis({ runs: STABLE_RUNS })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')
    await openCreateModal()

    // 闭环默认态：两字段均渲染，Top-N 带 scene/char 配额说明，粒度默认仅内容级
    expect(screen.getByRole('spinbutton', { name: '内容级 Top-N' })).toBeInTheDocument()
    expect(screen.getByText('场景/角色每挂载点最多 2')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '全片' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '场景' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: '角色' })).not.toBeChecked()

    // 切开放：两字段仍在且勾选值保持（统一字段不再随模式卸载）
    fireEvent.click(screen.getByRole('radio', { name: '开放' }))
    await waitFor(() => {
      expect(screen.getByRole('spinbutton', { name: '内容级 Top-N' })).toBeInTheDocument()
    })
    expect(screen.getByRole('checkbox', { name: '全片' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '场景' })).not.toBeChecked()
  })

  it('开放载荷带 policy.max_tags 与 policy.target_scopes', async () => {
    mockApis({
      runs: STABLE_RUNS,
      createResult: { run_id: 'run-open-scope', status: 'running' },
    })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')
    await openCreateModal()

    await selectAsset()
    fireEvent.click(screen.getByRole('radio', { name: '开放' }))
    await waitFor(() => {
      expect(screen.getByRole('switch', { name: '开启网络热梗搜索' })).toBeInTheDocument()
    })
    fireEvent.change(screen.getByRole('spinbutton', { name: '内容级 Top-N' }), {
      target: { value: '5' },
    })
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    await waitFor(() => expect(postedBody()).toBeDefined())
    expect(JSON.parse(postedBody()!)).toEqual({
      assets: ['tt0068646'],
      mode: 'open',
      web_memes_enabled: false,
      policy: { max_tags: 5, target_scopes: ['content'] },
    })
    expect(await screen.findByText(/已创建打标任务 run-open-scope/)).toBeInTheDocument()
  })

  it('闭环载荷带 policy.max_tags 与 policy.target_scopes', async () => {
    mockApis({
      runs: STABLE_RUNS,
      createResult: { run_id: 'run-closed-scope', status: 'running' },
    })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')
    await openCreateModal()

    await selectAsset()
    fireEvent.change(screen.getByRole('spinbutton', { name: '内容级 Top-N' }), {
      target: { value: '7' },
    })
    fireEvent.click(screen.getByRole('button', { name: /创\s*建$/ }))

    await waitFor(() => expect(postedBody()).toBeDefined())
    expect(JSON.parse(postedBody()!)).toEqual({
      assets: ['tt0068646'],
      mode: 'closed',
      policy: { max_tags: 7, target_scopes: ['content'] },
    })
    expect(await screen.findByText(/已创建打标任务 run-closed-scope/)).toBeInTheDocument()
  })

  it('闭环选中场景目录后粒度锁定跟随（清空/切模式解锁恢复）', async () => {
    mockApis({
      runs: STABLE_RUNS,
      directoryTree: SCENE_DIRECTORY_TREE,
      createResult: { run_id: 'run-scope-lock', status: 'running' },
    })
    renderGenerationTasks()
    await screen.findByLabelText('生成任务列表')
    await openCreateModal()

    await selectAsset()
    // 锁定前自由勾选：全片 + 场景
    fireEvent.click(screen.getByRole('checkbox', { name: '场景' }))
    expect(screen.getByRole('checkbox', { name: '场景' })).toBeChecked()

    // 恰选 1 个 applicable_scope=scene 的目录 → 粒度锁定为场景级并全部禁用
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '标签目录' }))
    fireEvent.click(await screen.findByTitle('情节事件'))
    expect(await screen.findByText('跟随所选目录')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '全片' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: '场景' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '角色' })).not.toBeChecked()
    for (const name of ['全片', '场景', '角色']) {
      expect(screen.getByRole('checkbox', { name })).toBeDisabled()
    }

    // 清空目录 → 解锁并恢复锁定前的自由勾选（waitFor 等解锁重渲染落盘）
    const removeIcon = document.querySelector('.ant-select-selection-item-remove')
    expect(removeIcon).not.toBeNull()
    fireEvent.click(removeIcon!)
    await waitFor(() => expect(screen.queryByText('跟随所选目录')).not.toBeInTheDocument())
    expect(screen.getByRole('checkbox', { name: '全片' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '场景' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '角色' })).not.toBeChecked()
    for (const name of ['全片', '场景', '角色']) {
      expect(screen.getByRole('checkbox', { name })).not.toBeDisabled()
    }

    // 重新选目录 → 再锁定；切到开放 → 解锁恢复（锁定只对闭环生效）
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '标签目录' }))
    fireEvent.click(await screen.findByTitle('情节事件'))
    expect(await screen.findByText('跟随所选目录')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '场景' })).toBeDisabled()

    fireEvent.click(screen.getByRole('radio', { name: '开放' }))
    await waitFor(() => {
      expect(screen.getByRole('switch', { name: '开启网络热梗搜索' })).toBeInTheDocument()
    })
    expect(screen.queryByText('跟随所选目录')).not.toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '全片' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '场景' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '角色' })).not.toBeChecked()
    for (const name of ['全片', '场景', '角色']) {
      expect(screen.getByRole('checkbox', { name })).not.toBeDisabled()
    }
  })
})

describe('GenerationTasks 任务详情（统一双 Tab、七列表与差异化审计）', () => {
  it.each([
    ['open', ['低相关样例', '高相关样例', '暂无分数']],
    ['closed', ['高相关样例', '低相关样例', '暂无分数']],
    ['websearch', ['高相关样例', '低相关样例', '暂无分数']],
  ])('%s 任务按展示分数降序排列，空值置后', async (mode, expected) => {
    const detail = { ...CLOSED_DETAIL, mode }
    mockApis({
      runs: [{ ...RUNS[0], mode }],
      detail,
      results: [
        { ...RESULTS[0], candidate_description: null, tag_name: '暂无分数', relevance_score: null },
        { ...RESULTS[0], candidate_description: null, tag_name: '低相关样例', relevance_score: 0.2 },
        { ...RESULTS[0], candidate_description: null, tag_name: '高相关样例', relevance_score: 0.8 },
      ],
    })
    renderGenerationTasks()

    fireEvent.click((await screen.findByText('教父')).closest('tr')!)
    const section = await screen.findByLabelText('任务详情')
    await within(section).findByText('暂无分数')
    const names = within(section).getAllByRole('row').slice(1)
      .map((row) => within(row).getAllByRole('cell')[0].textContent)
    expect(names).toEqual(expected)
  })

  it('闭环 running 详情可请求取消，不再限定开放模式', async () => {
    mockApis({ runs: [CLOSED_RUNNING_RUN], detail: CLOSED_RUNNING_DETAIL })
    renderGenerationTasks()

    fireEvent.click((await screen.findByText('教父')).closest('tr')!)
    const detailSection = await screen.findByLabelText('任务详情')
    expect(within(detailSection).getByText(/已完成 1 \/ 2/)).toBeInTheDocument()

    fireEvent.click(within(detailSection).getByRole('button', { name: '取消任务' }))

    expect(
      mockedApiFetch.mock.calls.some(
        ([p, init]) =>
          p === '/api/v1/generation/runs/run-20261208-150000-dd04/cancel'
          && init?.method === 'POST',
      ),
    ).toBe(true)
    expect(await screen.findByText(/正在取消，等待当前资产完成后收尾/)).toBeInTheDocument()
  })

  it('闭环任务详情只展示相关度数值无档位标签，抽屉证据正文换场景描述保留生成原因', async () => {
    mockApis({ runs: STABLE_RUNS })
    renderGenerationTasks()

    fireEvent.click((await screen.findByText('教父')).closest('tr')!)
    const detailSection = await screen.findByLabelText('任务详情')
    expect(within(detailSection).queryByText(/教父|开始时间|结束时间|产出标签数|收起详情/)).not.toBeInTheDocument()
    // 双 Tab：标签展示 + 审计
    expect(await within(detailSection).findByRole('tab', { name: /标签展示/ })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    expect(within(detailSection).getByRole('tab', { name: '审计' })).toBeInTheDocument()
    expect(within(detailSection).queryByText('明细')).not.toBeInTheDocument()

    // 目录显示名称/路径而非裸 id，只展示数值不展示高/中/低相关标签
    const tagRow = (await within(detailSection).findByText('主角争执')).closest('tr')!
    expect(within(tagRow).getByText('内容特征标签/主题')).toBeInTheDocument()
    expect(within(tagRow).queryByText('dir_theme')).not.toBeInTheDocument()
    expect(within(tagRow).getByText('整片')).toBeInTheDocument()
    expect(within(tagRow).getByText('0.87')).toBeInTheDocument()
    expect(within(tagRow).queryByText(/高相关|中相关|低相关/)).not.toBeInTheDocument()
    expect(within(tagRow).getByText('0.92')).toBeInTheDocument()
    expect(within(tagRow).getByText('贯穿全片的对抗主线')).toBeInTheDocument()

    // 点击标签名不再跳转资产详情
    fireEvent.click(within(tagRow).getByText('主角争执'))
    expect(screen.queryByText('资产详情占位')).not.toBeInTheDocument()

    // 点击场景证据打开右侧抽屉：闭环证据正文换场景描述（sceneText 命中），
    // 落盘的判定理由只留在生成原因栏（tag 行与抽屉「生成原因」行）
    fireEvent.click(within(tagRow).getByRole('button', { name: '查看主角争执的 1 段场景证据' }))
    const drawer = await screen.findByRole('dialog')
    expect(within(drawer).getByText('主角推门走进房间，两人因家族事务发生争执。')).toBeInTheDocument()
    expect(within(drawer).getByText('01:05 - 01:11')).toBeInTheDocument()
    expect(within(drawer).queryByText('主角争执推搡')).not.toBeInTheDocument()
    expect(within(drawer).getByText('贯穿全片的对抗主线')).toBeInTheDocument()
    const mask = document.querySelector('.ant-drawer-mask')
    expect(mask).not.toBeNull()
    fireEvent.click(mask!)
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    fireEvent.click(screen.getByText('教父').closest('tr')!)
    expect(detailSection).not.toBeVisible()
  })

  it('闭环任务「审计」Tab 展示召回漏斗、候选踪迹与置信度三分量明细', async () => {
    mockApis({ runs: [RUNS[0]], detail: CLOSED_DETAIL })
    renderGenerationTasks()

    fireEvent.click((await screen.findByText('教父')).closest('tr')!)
    const detailSection = await screen.findByLabelText('任务详情')
    fireEvent.click(await within(detailSection).findByRole('tab', { name: '审计' }))

    expect(await within(detailSection).findByLabelText('闭环召回与筛选漏斗')).toBeInTheDocument()
    expect(within(detailSection).getByLabelText('闭环候选踪迹')).toBeInTheDocument()
    expect(within(detailSection).getByLabelText('置信度计算明细')).toBeInTheDocument()
    expect(within(detailSection).getByText('喜剧')).toBeInTheDocument()
    expect(within(detailSection).getByText('门控丢弃')).toBeInTheDocument()
  })

  it('开放任务表内不展示标签释义、只展示新颖度数值，抽屉展示完整释义/原因与剧情概括（不含台词原文）', async () => {
    const openRun: GenerationRunMeta = {
      ...RUNS[1],
      status: 'succeeded',
      error: null,
    }
    const openResults: GenerationRunResult[] = [
      {
        ...RESULTS[0],
        asset_id: 'tt0111161',
        asset_name: '肖申克的救赎',
        candidate_description: '面向绝境仍坚持希望的精神内核',
        candidate_sources: ['stage1', 'stage2'],
        evidence: [
          {
            scene_id: 's2',
            start_ms: 65_000,
            end_ms: 71_000,
            description: '安迪在狱中播响歌剧，众人抬头凝听。',
          },
        ],
      },
    ]
    mockApis({
      runs: [openRun],
      results: openResults,
      detail: {
        ...openRun,
        progress: [{ asset_id: 'tt0111161', ok: true, produced: 1, error: null, elapsed_ms: 800 }],
        scene_text: {
          tt0111161: {
            s2: '- s2 [65000-71000] 安迪在狱中播响歌剧，众人抬头凝听。\n  氛围：振奋\n  台词：瑞德：我至今不知道那两个意大利女人在唱什么。',
          },
        },
        audit: {
          tt0111161: {
            version:'open-v1-rewrite', asset_id:'tt0111161', timing:{stages_ms:{},model_calls:[]},
            stage1:{},stage2:{},web_search:{},clustering:{},semantic_dedup:{},library:{},directory_paths:{},
            candidates:[{tag:'希望救赎',candidate_id:'c1',source:'stage2',reason:'越狱与信念',level:'content',scenes:[],desc:'',dir_path:'内容/主题'}],
            judge:{}, dropped:[],
            accepted:[{tag:'希望救赎',candidate:'希望救赎',candidate_id:'c1',dir_path:'内容/主题',dir_id:'d1',target_type:'content',target_id:'tt0111161', evidence:[]}],
            params: {
              web_derived_budget:5,web_generic_budget:5,
              modalities: ['剧情', '场景'],
              generation_batch: { scenes: 4, directories: 3 },
              web_memes_enabled: true,
              web_memes_provider: 'bocha',
            },
          },
        },
      },
    })
    renderGenerationTasks()

    fireEvent.click((await screen.findByText('肖申克的救赎')).closest('tr')!)
    const detailSection = await screen.findByLabelText('任务详情')
    expect(await within(detailSection).findByRole('tab', { name: /标签展示/ })).toBeInTheDocument()
    // 开放任务详情页将「相关度」替换为「新颖度」（0.87 -> 1 - 0.87^3 = 0.34），不显示高/中/低档位
    expect(within(detailSection).getByRole('columnheader', { name: '新颖度' })).toBeInTheDocument()
    expect(within(detailSection).queryByRole('columnheader', { name: '相关度' })).not.toBeInTheDocument()
    expect(within(detailSection).getByText('0.34')).toBeInTheDocument()
    expect(within(detailSection).queryByText(/高新颖|中新颖|低新颖/)).not.toBeInTheDocument()
    // 开放任务列表内不展示标签释义，生成原因保持单行省略样式
    expect(within(detailSection).queryByText('面向绝境仍坚持希望的精神内核')).not.toBeInTheDocument()
    expect(within(detailSection).getByText('贯穿全片的对抗主线')).toHaveClass('ui-table-text')

    expect(within(detailSection).getByRole('columnheader', { name: '来源' })).toBeInTheDocument()
    expect(within(detailSection).getByText('一阶段')).toBeInTheDocument()
    expect(within(detailSection).getByText('二阶段')).toBeInTheDocument()

    // 侧边抽屉完整展示释义、生成原因与场景剧情概括，不展示台词原文
    fireEvent.click(within(detailSection).getByRole('button', { name: '查看主角争执的 1 段场景证据' }))
    const drawer = await screen.findByRole('dialog')
    expect(within(drawer).getByText('二阶段')).toBeInTheDocument()
    expect(within(drawer).getByText('面向绝境仍坚持希望的精神内核')).toBeInTheDocument()
    expect(within(drawer).getByText('贯穿全片的对抗主线')).toBeInTheDocument()
    expect(within(drawer).getByText('安迪在狱中播响歌剧，众人抬头凝听。')).toBeInTheDocument()
    expect(within(drawer).queryByText(/台词：|意大利女人/)).not.toBeInTheDocument()

    fireEvent.click(within(detailSection).getByRole('tab', { name: '审计' }))
    expect(await within(detailSection).findByLabelText('生成口径')).toBeInTheDocument()
    expect(within(detailSection).getByText('4 × 3')).toBeInTheDocument()
    expect(within(detailSection).getByText('已启用（博查）')).toBeInTheDocument()
    expect(within(detailSection).getByText('希望救赎')).toBeInTheDocument()
  })

  it('联网搜索任务「审计」Tab 展示搜索引擎、检索词与命中资料列表', async () => {
    const wsRun: GenerationRunMeta = {
      run_id: 'run-20261208-150000-ws01',
      mode: 'websearch',
      status: 'succeeded',
      asset_id: 'tt0068646',
      asset_name: '教父',
      assets: ['tt0068646'],
      produced: 1,
      started_at: '2026-12-08T10:00:00',
    }
    const wsResults: GenerationRunResult[] = [
      {
        ...RESULTS[0],
        origin: 'generated',
        tag_id: null,
        tag_name: '第45届奥斯卡最佳影片奖',
        candidate_description: null,
        relevance_score: null,
        confidence: 1,
        evidence: [],
        dir_id: 'dir_award',
        dir_name: '获奖情况/荣誉',
        dir_path: '属性类标签/获奖情况/荣誉',
        generation_reason: '《教父》获奖情况/荣誉，联网检索核实',
      },
    ]
    mockApis({
      runs: [wsRun],
      results: wsResults,
      detail: {
        ...wsRun,
        progress: [{ asset_id: 'tt0068646', ok: true, produced: 1, error: null, elapsed_ms: 400 }],
        websearch_audit: {
          tt0068646: {
            mode: 'websearch',
            asset_id: 'tt0068646',
            title: '教父',
            provider: 'bocha',
            queries: ['《教父》获奖情况/荣誉', '《教父》获奖情况/荣誉 历届奖项记录'],
            search_error: '',
            skipped_reason: '',
            hits: [{ title: '奥斯卡最佳影片', url: 'https://example.com/oscar', text: '获第45届奥斯卡最佳影片奖' }],
            target_dir_count: 1,
            catalog_count: 0,
            new_tag_count: 1,
            directories: [
              {
                dir_id: 'dir_award',
                dir_name: '获奖情况/荣誉',
                dir_path: '属性类标签/获奖情况/荣誉',
                task_type: 'newword',
                description: '记录影片获得的奖项与荣誉名称',
                queries: ['《教父》获奖情况/荣誉', '《教父》获奖情况/荣誉 历届奖项记录'],
                query_count: 2,
                search_error: '',
                hit_count: 1,
                hits: [{ title: '奥斯卡最佳影片', url: 'https://example.com/oscar', text: '获第45届奥斯卡最佳影片奖' }],
                catalog_count: 0,
                new_tag_count: 1,
                tag_count: 1,
                skipped_reason: '',
                dir_error: '',
                parse_dropped: 0,
              },
            ],
            parse_dropped: 0,
          },
        },
      },
    })
    renderGenerationTasks()

    fireEvent.click((await screen.findByText('教父')).closest('tr')!)
    const detailSection = await screen.findByLabelText('任务详情')
    // 标签展示：联网搜索不展示粒度/相关度/置信度三列（无置信度计算与相似度对齐口径）
    await within(detailSection).findByRole('tab', { name: /标签展示/, selected: true })
    expect(within(detailSection).getByText('第45届奥斯卡最佳影片奖')).toBeInTheDocument()
    expect(within(detailSection).queryByRole('columnheader', { name: '粒度' })).not.toBeInTheDocument()
    expect(within(detailSection).queryByRole('columnheader', { name: '相关度' })).not.toBeInTheDocument()
    expect(within(detailSection).queryByRole('columnheader', { name: '置信度' })).not.toBeInTheDocument()
    expect(within(detailSection).queryByText('1.00')).not.toBeInTheDocument()

    fireEvent.click(await within(detailSection).findByRole('tab', { name: '审计' }))
    expect(await within(detailSection).findByText('博查')).toBeInTheDocument()
    expect(within(detailSection).getByText('《教父》获奖情况/荣誉')).toBeInTheDocument()
    expect(within(detailSection).getByText('获第45届奥斯卡最佳影片奖')).toBeInTheDocument()
    // v5 分类/新词条目维持旧产出文案（newword 条目：分类 0 · 新词 1）
    expect(within(detailSection).getByText(
      '分类 0 条 · 新词 1 条（解析丢弃 0 条）',
    )).toBeInTheDocument()
  })

  it('联网搜索任务「审计」Tab 归纳目录块展示关键字来源、关键字、耗时与被过滤标签', async () => {
    const wsRun: GenerationRunMeta = {
      run_id: 'run-20261217-100000-ws06',
      mode: 'websearch',
      status: 'succeeded',
      asset_id: 'tt0068646',
      asset_name: '教父',
      assets: ['tt0068646'],
      produced: 2,
      started_at: '2026-12-17T10:00:00',
    }
    mockApis({
      runs: [wsRun],
      results: [
        {
          ...RESULTS[0],
          asset_id: 'tt0068646',
          tag_name: '第45届奥斯卡最佳影片奖',
          candidate_description: null,
          relevance_score: null,
          confidence: 1,
          evidence: [],
          dir_id: 'dir_award',
          dir_name: '获奖情况/荣誉',
          dir_path: '属性类标签/获奖情况/荣誉',
          generation_reason: '《教父》获奖情况/荣誉，联网检索核实',
        },
      ],
      detail: {
        ...wsRun,
        progress: [{ asset_id: 'tt0068646', ok: true, produced: 2, error: null, elapsed_ms: 400 }],
        websearch_audit: {
          tt0068646: {
            mode: 'websearch',
            asset_id: 'tt0068646',
            title: '教父',
            provider: 'bocha',
            queries: ['《教父》获奖记录'],
            search_error: '',
            skipped_reason: '',
            hits: [],
            target_dir_count: 1,
            catalog_count: 1,
            new_tag_count: 1,
            directories: [
              {
                dir_id: 'dir_award',
                dir_name: '获奖情况/荣誉',
                dir_path: '属性类标签/获奖情况/荣誉',
                task_type: 'summary',
                description: '记录影片获得的奖项与荣誉名称',
                keyword_source: 'generated',
                keywords: ['获奖记录', '历届奥斯卡'],
                queries: ['《教父》获奖记录', '《教父》历届奥斯卡'],
                ai_queries: ['《教父》获奖情况/荣誉 记录影片获得的奖项与荣誉名称'],
                second_hop: {
                  queries: ['《教父》第45届奥斯卡 获奖名单'],
                  query_count: 1,
                  hit_count: 1,
                  hits: [{ title: '第45届奥斯卡获奖名单', url: 'https://example.com/list', text: '最佳影片：教父' }],
                  search_error: '',
                  refined: true,
                },
                query_count: 2,
                search_error: '',
                hit_count: 1,
                hits: [{ title: '奥斯卡最佳影片', url: 'https://example.com/oscar', text: '获第45届奥斯卡最佳影片奖' }],
                catalog_count: 1,
                new_tag_count: 1,
                tag_count: 2,
                tags_raw_count: 3,
                dropped: [
                  {
                    tag_id: 'tag_gen_1',
                    tag_name: '第21届模拟金鸡奖最佳导演奖',
                    reason: '模拟无引用依据',
                    cause: '未引用有效资料',
                  },
                ],
                elapsed_ms: 1234,
                skipped_reason: '',
                dir_error: '',
                parse_dropped: 1,
              },
            ],
            parse_dropped: 1,
          },
        },
      },
    })
    renderGenerationTasks()

    fireEvent.click((await screen.findByText('教父')).closest('tr')!)
    const detailSection = await screen.findByLabelText('任务详情')
    fireEvent.click(await within(detailSection).findByRole('tab', { name: '审计' }))

    // 任务类型「归纳」+ 关键字来源/关键字/耗时三个描述项
    expect(await within(detailSection).findByText('归纳')).toBeInTheDocument()
    // generated → 生成（exact 文本匹配，不会误命中「生成模型」等长串）
    expect(within(detailSection).getByText('生成')).toBeInTheDocument()
    expect(within(detailSection).getByText('获奖记录')).toBeInTheDocument()
    expect(within(detailSection).getByText('历届奥斯卡')).toBeInTheDocument()
    expect(within(detailSection).getByText('1.2 秒')).toBeInTheDocument()
    // 关键字与检索词分开渲染（生成模式检索词带片名前缀）
    expect(within(detailSection).getByText('《教父》获奖记录')).toBeInTheDocument()

    // 双发审计：AI 检索词与二跳补查摘要
    expect(within(detailSection).getByText('《教父》获奖情况/荣誉 记录影片获得的奖项与荣誉名称')).toBeInTheDocument()
    expect(within(detailSection).getByText(
      '1 条词命中 1 条，已合并追问',
    )).toBeInTheDocument()

    // 抽取产出按归纳语义呈现（非 v5「分类/新词」旧文案）：固定值/泛化值 +
    // 模型原始产出（tags_raw_count）与被过滤（dropped 长度）
    expect(within(detailSection).getByText(
      '固定值 1 条 · 泛化值 1 条（模型原始产出 3 条，被过滤 1 条）',
    )).toBeInTheDocument()
    expect(within(detailSection).queryByText(/^分类 1 条/)).not.toBeInTheDocument()

    // 被过滤标签列表（标签名、理由、原因）
    expect(within(detailSection).getByText('被过滤标签')).toBeInTheDocument()
    expect(within(detailSection).getByText('第21届模拟金鸡奖最佳导演奖')).toBeInTheDocument()
    expect(within(detailSection).getByText('模拟无引用依据')).toBeInTheDocument()
    expect(within(detailSection).getByText('未引用有效资料')).toBeInTheDocument()
  })
})
