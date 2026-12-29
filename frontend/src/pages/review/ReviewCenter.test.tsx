// 审核中心测试（v2 行即日志，按影片分组）：mock apiFetch 按路径/方法分发
// （未命中即抛错），覆盖：按影片分组（组头片名+条数、默认折叠、展开见行）、
// 一次取回 page_size=500、目录（dir_id）/来源（origin）/置信度/状态筛选传参、
// 四动作行内按钮、单条通过载荷、409 冲突提示与自动刷新、非冲突错误透出、
// 修改弹窗载荷（提交即通过）、泛化值行修改按钮与只带实际值的载荷、合并
// 弹窗载荷（merge_to_tag_id 单支）、批量
// 操作载荷与失败汇总、行展开证据卡、相关度列（库内最高相似度）、加载失败。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ReviewCenter from './ReviewCenter'
import { ApiError, apiFetch } from '../../api/client'
import type { TagNode } from '../../api/catalog'
import type {
  BatchReviewItemResult,
  ReviewFilters,
  ReviewItem,
  ReviewItemsResponse,
} from '../../api/review'

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return { ...actual, apiFetch: vi.fn() }
})

const mockedApiFetch = vi.mocked(apiFetch)

// ---------- 夹具（与后端 ReviewItemOut / ReviewFiltersOut 契约同形） ----------

const FILTERS: ReviewFilters = {
  tag_types: ['val_fixed'],
  statuses: ['pending', 'approved', 'rejected'],
  modes: ['closed', 'open', 'websearch'],
  dirs: [
    {
      dir_id: 'dir-emotion', dir_name: '情感', path: '情感',
      dir_type: 'dir_dynamic', applicable_scope: 'content',
    },
    {
      dir_id: 'dir-action', dir_name: '动作', path: '内容特征标签/动作',
      dir_type: 'dir_static', applicable_scope: 'content',
    },
  ],
}

/** /tags?kind=tag 返回的标准标签节点（混合树 TagNode 形状）。 */
const TAG_NODES: TagNode[] = [
  {
    id: 'tag-crime', name: '犯罪', kind: 'tag', dir_type: null, description: '犯罪题材',
    parent_id: 'dir-crime', status: 'active', has_children: false, aliases: [],
  },
  {
    id: 'tag-romance', name: '爱情', kind: 'tag', dir_type: null, description: '爱情题材',
    parent_id: 'dir-crime', status: 'active', has_children: false, aliases: [],
  },
]

/** 库内命中行：有置信度有证据（可展开），相关度即对齐余弦。 */
const ROW_A: ReviewItem = {
  id: 1,
  asset_id: 'a1',
  asset_title: '星际穿越',
  tag_id: 'tag-crime',
  tag_name: '犯罪',
  origin: 'closed',
  mode: 'closed',
  tag_type: 'val_fixed',
  confidence: 0.42,
  relevance: 0.77,
  review_status: 'pending',
  target_type: 'content',
  dir_id: 'dir-emotion',
  dir_name: '情感',
  dir_path: '内容特征标签/情感/父子关系',
  evidence: [{ scene_id: 's2', start_ms: 65_000, end_ms: 71_000, description: '主角争执推搡' }],
  reviewer_id: null,
  review_comment: null,
}

/** 新词候选行：目录/置信度/相关度均 null（兜底"—"/"暂无"），无可展开证据。 */
const ROW_CANDIDATE: ReviewItem = {
  id: 2,
  asset_id: 'a2',
  asset_title: '盗梦空间',
  tag_id: null,
  tag_name: '主角争执',
  origin: 'open',
  mode: 'open',
  candidate_sources: ['stage1', 'stage2'],
  tag_type: null,
  confidence: null,
  relevance: null,
  review_status: 'pending',
  target_type: 'content',
  dir_id: null,
  dir_name: null,
  dir_path: null,
  evidence: [],
  reviewer_id: null,
  review_comment: null,
}

/** total=60 > 2 部影片：组头条数按行数算，总数走页脚文案。 */
const PAGE_ONE: ReviewItemsResponse = { items: [ROW_A, ROW_CANDIDATE], total: 60, page: 1 }

// ---------- mock 装配与查询辅助 ----------

interface MockOptions {
  items?: ReviewItemsResponse
  /** 单条审核端点的拒绝行为（409/422 等分支）。 */
  reviewError?: Error
  batchResults?: BatchReviewItemResult[]
}

/** 按路径与方法分发的 apiFetch 桩。 */
function mockApis(options: MockOptions = {}) {
  mockedApiFetch.mockImplementation(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    if (path === '/api/v1/review/filters') return FILTERS
    if (path.startsWith('/api/v1/review/items')) return options.items ?? PAGE_ONE
    if (method === 'POST' && /^\/api\/v1\/asset-tags\/\d+\/review$/.test(path)) {
      if (options.reviewError) throw options.reviewError
      return { id: 1, tag_name: '犯罪' }
    }
    if (method === 'POST' && path === '/api/v1/asset-tags/batch-review') {
      return { results: options.batchResults ?? [] }
    }
    // 混合树列表端点：kind=tag 只取标签（合并弹窗数据源）
    if (path.startsWith('/api/v1/tags')) return { items: TAG_NODES }
    throw new Error(`未预期的请求：${method} ${path}`)
  })
}

/** 审核列表端点的请求路径（按调用顺序，断言筛选/分页参数用）。 */
function itemsCallPaths(): string[] {
  return mockedApiFetch.mock.calls
    .map((call) => call[0])
    .filter((p): p is string => typeof p === 'string' && p.startsWith('/api/v1/review/items'))
}

/** 指定路径的 POST 请求体（JSON 字符串；未请求过返回 undefined）。 */
function postedBody(path: string): string | undefined {
  const call = mockedApiFetch.mock.calls.find(
    ([p, init]) => p === path && (init as RequestInit | undefined)?.method === 'POST',
  )
  return call === undefined ? undefined : String((call[1] as RequestInit).body)
}

function renderReviewCenter() {
  return render(
    <MemoryRouter initialEntries={['/review']}>
      <Routes>
        <Route path="/review" element={<ReviewCenter />} />
      </Routes>
    </MemoryRouter>,
  )
}

/** 获取指定标签对应的审核卡片容器。 */
function cardOf(tagName: string): HTMLElement {
  return screen.getByText(tagName).closest('tbody') as HTMLElement
}

async function expandMovie(title: string) {
  const header = (await screen.findByText(title)).closest<HTMLElement>('.ant-collapse-header')
  if (header === null) throw new Error(`影片行不存在：${title}`)
  fireEvent.click(header)
}

beforeEach(() => {
  mockedApiFetch.mockReset()
})

afterEach(() => {
  vi.clearAllMocks()
})

// ---------- 用例 ----------

describe('ReviewCenter 审核中心', () => {
  it('默认全部状态优先、顶部下拉筛选影片、不展示相关度/新颖度仅展示置信度', async () => {
    const openWithRel: ReviewItem = { ...ROW_CANDIDATE, relevance: 0.5 }
    mockApis({ items: { items: [ROW_A, openWithRel], total: 60, page: 1 } })
    renderReviewCenter()

    const movieSelect = await screen.findByRole('combobox', { name: '影片筛选' })
    expect(await screen.findByText('共 60 条 · 涉及 2 部影片')).toBeInTheDocument()
    expect(screen.queryByLabelText('影片审核队列')).not.toBeInTheDocument()
    expect(screen.queryByText('犯罪')).not.toBeInTheDocument()
    expect(screen.getByLabelText('星际穿越标签数量')).toHaveTextContent('已审核0/1')

    await expandMovie('星际穿越')
    expect(await screen.findByText('犯罪')).toBeInTheDocument()

    // 状态分段顺序：全部状态（默认）-> 待审核 -> 已通过 -> 已拒绝
    const statusSeg = screen.getByLabelText('状态筛选')
    const statusLabels = Array.from(statusSeg.querySelectorAll('.ant-segmented-item-label')).map(
      (el) => el.textContent,
    )
    expect(statusLabels).toEqual(['全部状态', '待审核', '已通过', '已拒绝'])
    // 默认请求不带 status=（即全部状态）
    expect(itemsCallPaths()[0]).not.toContain('status=')
    expect(itemsCallPaths()[0]).toContain('page_size=500')

    // 顶部模式分段：全部模式 / 闭环 / 开放 / 联网搜索
    const modeSeg = screen.getByLabelText('模式筛选')
    const modeLabels = Array.from(modeSeg.querySelectorAll('.ant-segmented-item-label')).map(
      (el) => el.textContent,
    )
    expect(modeLabels).toEqual(['全部模式', '闭环', '开放', '联网搜索'])

    // 审核中心渲染表头（标签/影片/目录/置信度/操作），不展示相关度/新颖度及其高/中/低档位
    const reviewList = screen.getByLabelText('星际穿越内容级标签列表')
    expect(within(reviewList).getAllByRole('columnheader').map((column) => column.textContent?.trim())).toEqual(
      ['', '标签', '目录', '对象', '任务类型', '置信度', '状态', '操作'],
    )

    const cardA = cardOf('犯罪')
    expect(cardA).toHaveTextContent('42%')
    expect(cardA).not.toHaveTextContent(/相关度|新颖度|高相关|中相关|低相关|高新颖|中新颖|低新颖/)

    await expandMovie('盗梦空间')
    const cardC = cardOf('主角争执')
    expect(cardC).toHaveTextContent('暂无')
    expect(cardC).not.toHaveTextContent(/相关度|新颖度|高相关|中相关|低相关|高新颖|中新颖|低新颖/)

    // 通过影片下拉框筛选第二部影片后，直接展开该影片行
    fireEvent.mouseDown(movieSelect)
    fireEvent.click(await screen.findByTitle('盗梦空间（1 条）'))
    await expandMovie('盗梦空间')
    expect(cardOf('主角争执')).toHaveTextContent('开放')
    expect(cardOf('主角争执')).toHaveTextContent(/一阶段|二阶段/)
  })

  it('目录筛选：选择目录后携带 dir_id= 重新拉取', async () => {
    mockApis()
    renderReviewCenter()
    await screen.findByLabelText('影片筛选')

    fireEvent.mouseDown(screen.getByRole('combobox', { name: '目录筛选' }))
    fireEvent.click(await screen.findByTitle('情感'))

    await waitFor(() => expect(itemsCallPaths()).toHaveLength(2))
    expect(itemsCallPaths()[1]).toContain('dir_id=dir-emotion')
  })

  it('模式筛选：点击开放分段携带 origin=open 重新拉取', async () => {
    mockApis()
    renderReviewCenter()
    await screen.findByLabelText('影片筛选')

    const modeSeg = screen.getByLabelText('模式筛选')
    fireEvent.click(within(modeSeg).getByText('开放'))

    await waitFor(() => expect(itemsCallPaths()).toHaveLength(2))
    expect(itemsCallPaths()[1]).toContain('origin=open')
  })

  it('修改置信度下限筛选：携带 confidence_min 重新拉取', async () => {
    mockApis()
    renderReviewCenter()
    await screen.findByLabelText('影片筛选')

    fireEvent.change(screen.getByPlaceholderText('最低置信度'), { target: { value: '0.2' } })

    await waitFor(() => expect(itemsCallPaths()).toHaveLength(2))
    expect(itemsCallPaths()[1]).toContain('confidence_min=0.2')
  })

  it('切换状态分段为已通过：携带 status=approved 重新拉取', async () => {
    mockApis()
    renderReviewCenter()
    await screen.findByLabelText('影片筛选')

    const statusSeg = screen.getByLabelText('状态筛选')
    fireEvent.click(within(statusSeg).getByText('已通过'))

    await waitFor(() => expect(itemsCallPaths()).toHaveLength(2))
    expect(itemsCallPaths()[1]).toContain('status=approved')
  })

  it('影片独立热梗可修改名称和释义，禁止合并', async () => {
    mockApis({items:{...PAGE_ONE, items:[{...ROW_CANDIDATE, candidate_sources:['web_derived']}]}})
    renderReviewCenter()
    await expandMovie('盗梦空间')
    await screen.findByText('主角争执')
    const card = within(cardOf('主角争执'))
    expect(card.getByText('热梗')).toBeInTheDocument()
    expect(card.getByRole('button',{name:/^合\s*并$/})).toBeDisabled()
    expect(card.getByRole('button',{name:/^修\s*改$/})).toBeEnabled()
  })

  it('卡片动作：库内已有标签不显示修改按钮，新词候选四动作齐全', async () => {
    mockApis()
    renderReviewCenter()
    await expandMovie('星际穿越')
    await screen.findByText('犯罪')
    await expandMovie('盗梦空间')

    const cardA = cardOf('犯罪')
    const cardC = cardOf('主角争执')

    expect(within(cardA).getByRole('button', { name: /^通\s*过$/ })).toBeInTheDocument()
    expect(within(cardA).getByRole('button', { name: /^拒\s*绝$/ })).toBeInTheDocument()
    expect(within(cardA).queryByRole('button', { name: /^修\s*改$/ })).not.toBeInTheDocument()
    expect(within(cardA).getByRole('button', { name: /^合\s*并$/ })).toBeInTheDocument()

    expect(within(cardC).getByRole('button', { name: /^通\s*过$/ })).toBeInTheDocument()
    expect(within(cardC).getByRole('button', { name: /^拒\s*绝$/ })).toBeInTheDocument()
    expect(within(cardC).getByRole('button', { name: /^修\s*改$/ })).toBeInTheDocument()
    expect(within(cardC).getByRole('button', { name: /^合\s*并$/ })).toBeInTheDocument()
  })

  it('标签行操作不重复展示内容评审入口', async () => {
    mockApis()
    render(
      <MemoryRouter initialEntries={['/review']}>
        <Routes>
          <Route path="/review" element={<ReviewCenter />} />
          <Route
            path="/review/assets/:assetId"
            element={<div>workspace-a1</div>}
          />
        </Routes>
      </MemoryRouter>,
    )
    await expandMovie('星际穿越')
    const card = cardOf('犯罪')
    expect(within(card).queryByRole('link', { name: /内容评审/ })).not.toBeInTheDocument()
  })

  it('影片行入口直达内容评审，不触发标签列表展开', async () => {
    mockApis()
    render(
      <MemoryRouter initialEntries={['/review']}>
        <Routes>
          <Route path="/review" element={<ReviewCenter />} />
          <Route path="/review/assets/:assetId" element={<div>workspace-from-movie</div>} />
        </Routes>
      </MemoryRouter>,
    )
    const header = (await screen.findByText('星际穿越')).closest<HTMLElement>('.ant-collapse-header')
    expect(header).not.toBeNull()
    fireEvent.click(within(header as HTMLElement).getByRole('link', { name: /内容评审/ }))
    expect(await screen.findByText('workspace-from-movie')).toBeInTheDocument()
  })

  it('影片行统计已审核与全部数量', async () => {
    const approved = {
      ...ROW_A,
      id: 11,
      tag_id: null,
      tag_name: '已审标签',
      review_status: 'approved',
    }
    mockApis({ items: { items: [ROW_A, approved], total: 2, page: 1 } })
    renderReviewCenter()

    expect(await screen.findByLabelText('星际穿越标签数量')).toHaveTextContent('已审核1/2')
    expect(screen.getByText('待审 1')).toBeInTheDocument()
    expect(screen.getByText('内容 2')).toBeInTheDocument()
    expect(screen.getByText('闭环 2')).toBeInTheDocument()
    expect(screen.queryByText(/均置信/)).not.toBeInTheDocument()
  })

  it('单条通过：Popconfirm 确认后 POST approve 载荷并自动刷新', async () => {
    mockApis()
    renderReviewCenter()
    await expandMovie('星际穿越')
    await screen.findByText('犯罪')

    fireEvent.click(within(cardOf('犯罪')).getByRole('button', { name: /^通\s*过$/ }))
    fireEvent.click(await screen.findByRole('button', { name: /确\s*定/ }))

    await waitFor(() => {
      expect(postedBody('/api/v1/asset-tags/1/review')).toBe(JSON.stringify({ action: 'approve' }))
    })
    // 成功后自动刷新列表（第二次拉取）
    await waitFor(() => expect(itemsCallPaths()).toHaveLength(2))
  })

  it('409 冲突：提示"该标签已被他人处理"并自动刷新列表', async () => {
    mockApis({ reviewError: new ApiError(409, '该标签已被处理') })
    renderReviewCenter()
    await expandMovie('星际穿越')
    await screen.findByText('犯罪')

    fireEvent.click(within(cardOf('犯罪')).getByRole('button', { name: /^通\s*过$/ }))
    fireEvent.click(await screen.findByRole('button', { name: /确\s*定/ }))

    expect(await screen.findByText('该标签已被他人处理')).toBeInTheDocument()
    await waitFor(() => expect(itemsCallPaths()).toHaveLength(2))
  })

  it('非冲突错误：透出后端 detail 文案且不刷新列表', async () => {
    mockApis({ reviewError: new ApiError(422, '目录「主类型」是静态目录（dir_static），不允许扩充新标签') })
    renderReviewCenter()
    await expandMovie('星际穿越')
    await screen.findByText('犯罪')

    fireEvent.click(within(cardOf('犯罪')).getByRole('button', { name: /^通\s*过$/ }))
    fireEvent.click(await screen.findByRole('button', { name: /确\s*定/ }))

    expect(await screen.findByText('目录「主类型」是静态目录（dir_static），不允许扩充新标签'))
      .toBeInTheDocument()
    expect(itemsCallPaths()).toHaveLength(1)
  })

  it('修改弹窗：新词候选行预填展示名，提交 modify 载荷（提交即通过）并刷新', async () => {
    mockApis()
    renderReviewCenter()
    await expandMovie('盗梦空间')
    await screen.findByText('主角争执')

    fireEvent.click(within(cardOf('主角争执')).getByRole('button', { name: /^修\s*改$/ }))
    const nameInput = await screen.findByLabelText('候选名')
    expect(nameInput).toHaveValue('主角争执')
    fireEvent.change(nameInput, { target: { value: '角色冲突' } })
    fireEvent.change(screen.getByLabelText('候选描述'), { target: { value: '人物之间爆发激烈争执' } })
    fireEvent.change(screen.getByLabelText('备注'), { target: { value: '修正措辞' } })
    fireEvent.click(screen.getByRole('button', { name: /确\s*定/ }))

    await waitFor(() => expect(postedBody('/api/v1/asset-tags/2/review')).toBeDefined())
    expect(JSON.parse(postedBody('/api/v1/asset-tags/2/review')!)).toEqual({
      action: 'modify',
      payload: {
        candidate_name: '角色冲突',
        candidate_description: '人物之间爆发激烈争执',
        comment: '修正措辞',
      },
    })
    expect(await screen.findByText('已修改并通过')).toBeInTheDocument()
    await waitFor(() => expect(itemsCallPaths()).toHaveLength(2))
  })

  it('泛化值标签行显示修改按钮，提交只带实际值', async () => {
    const generalizedRow: ReviewItem = {
      id: 3,
      asset_id: 'a3',
      asset_title: '夺冠',
      tag_id: 'tag-award',
      tag_name: '第33届中国电影金鸡奖最佳故事片奖',
      origin: 'websearch',
      mode: 'websearch',
      tag_type: 'val_generalized',
      confidence: 1,
      relevance: null,
      review_status: 'pending',
      target_type: 'content',
      dir_id: 'dir-emotion',
      dir_name: '情感',
      dir_path: '情感',
      evidence: [],
      reviewer_id: null,
      review_comment: null,
    }
    mockApis({ items: { items: [generalizedRow], total: 1, page: 1 } })
    renderReviewCenter()
    await expandMovie('夺冠')
    await screen.findByText('第33届中国电影金鸡奖最佳故事片奖')

    // tag_type=val_generalized 且 tag_id 非空：显示修改按钮
    const card = cardOf('第33届中国电影金鸡奖最佳故事片奖')
    expect(within(card).getByRole('button', { name: /^修\s*改$/ })).toBeEnabled()

    fireEvent.click(within(card).getByRole('button', { name: /^修\s*改$/ }))
    // 弹窗只有「实际值」和「备注」两项，预填实际值
    const valueInput = await screen.findByLabelText('实际值')
    expect(valueInput).toHaveValue('第33届中国电影金鸡奖最佳故事片奖')
    expect(screen.queryByLabelText('候选名')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('候选描述')).not.toBeInTheDocument()

    fireEvent.change(valueInput, { target: { value: '第33届中国电影金鸡奖最佳导演奖' } })
    fireEvent.change(screen.getByLabelText('备注'), { target: { value: '修正奖项全称' } })
    fireEvent.click(screen.getByRole('button', { name: /确\s*定/ }))

    await waitFor(() => expect(postedBody('/api/v1/asset-tags/3/review')).toBeDefined())
    expect(JSON.parse(postedBody('/api/v1/asset-tags/3/review')!)).toEqual({
      action: 'modify',
      payload: {
        candidate_name: '第33届中国电影金鸡奖最佳导演奖',
        comment: '修正奖项全称',
      },
    })
  })

  it('合并弹窗：搜索库内标签，提交 merge_to_tag_id+comment 载荷（单支别名）', async () => {
    mockApis()
    renderReviewCenter()
    await expandMovie('星际穿越')
    await screen.findByText('犯罪')

    fireEvent.click(within(cardOf('犯罪')).getByRole('button', { name: /^合\s*并$/ }))
    // 打开弹窗即预载候选标签（kind=tag 只搜标签，不混入目录）
    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(
        ([p]) => typeof p === 'string' && p.startsWith('/api/v1/tags')
          && p.includes('kind=tag'),
      )).toBe(true)
    })
    // 只有一支：没有"合入新建"单选，也没有新建标签字段
    expect(screen.queryByRole('radio', { name: /合入新建/ })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('新标签名')).not.toBeInTheDocument()

    fireEvent.mouseDown(screen.getByRole('combobox', { name: '搜索标准标签' }))
    fireEvent.click(await screen.findByText('犯罪', { selector: '.ant-select-item-option-content' }))

    fireEvent.change(screen.getByLabelText('备注'), { target: { value: '并入既有目标' } })
    fireEvent.click(screen.getByRole('button', { name: /确\s*定/ }))
    await waitFor(() => expect(postedBody('/api/v1/asset-tags/1/review')).toBeDefined())
    expect(JSON.parse(postedBody('/api/v1/asset-tags/1/review')!)).toEqual({
      action: 'merge',
      payload: { merge_to_tag_id: 'tag-crime', comment: '并入既有目标' },
    })
  })

  it('批量通过：跨影片勾选后 POST 批量载荷，失败项汇总提示并刷新', async () => {
    mockApis({
      batchResults: [{ id: 1, ok: true }, { id: 2, ok: false, detail: '该标签已被处理' }],
    })
    renderReviewCenter()
    await expandMovie('星际穿越')
    await expandMovie('盗梦空间')
    await screen.findByText('犯罪')

    fireEvent.click(screen.getByRole('checkbox', { name: '选择标签 犯罪' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '选择标签 主角争执' }))
    fireEvent.click(screen.getByRole('button', { name: /^批量通过$/ }))
    fireEvent.click(await screen.findByRole('button', { name: /确\s*定/ }))

    await waitFor(() => expect(postedBody('/api/v1/asset-tags/batch-review')).toBeDefined())
    expect(JSON.parse(postedBody('/api/v1/asset-tags/batch-review')!)).toEqual({
      ids: [1, 2],
      action: 'approve',
    })
    expect(await screen.findByText(/成功 1 条，失败 1 条/)).toBeInTheDocument()
    await waitFor(() => expect(itemsCallPaths()).toHaveLength(2))
  })

  it('批量拒绝：勾选后批量操作，全部成功时提示成功计数', async () => {
    mockApis({ batchResults: [{ id: 1, ok: true }, { id: 2, ok: true }] })
    renderReviewCenter()
    await expandMovie('星际穿越')
    await expandMovie('盗梦空间')
    await screen.findByText('犯罪')

    fireEvent.click(screen.getByRole('checkbox', { name: '选择标签 犯罪' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '选择标签 主角争执' }))
    fireEvent.click(screen.getByRole('button', { name: /^批量拒绝$/ }))
    fireEvent.click(await screen.findByRole('button', { name: /确\s*定/ }))

    await waitFor(() => expect(postedBody('/api/v1/asset-tags/batch-review')).toBeDefined())
    expect(JSON.parse(postedBody('/api/v1/asset-tags/batch-review')!)).toEqual({
      ids: [1, 2],
      action: 'reject',
    })
    expect(await screen.findByText('批量拒绝成功（2 条）')).toBeInTheDocument()
  })

  it('点击标签行不展开场景证据', async () => {
    mockApis()
    renderReviewCenter()
    await expandMovie('星际穿越')
    await screen.findByText('犯罪')

    fireEvent.click(screen.getByText('犯罪'))
    expect(screen.queryByText('主角争执推搡')).not.toBeInTheDocument()
    expect(screen.queryByText('s2')).not.toBeInTheDocument()
    expect(screen.queryByText('01:05 - 01:11')).not.toBeInTheDocument()
  })

  it('列表加载失败：渲染错误提示（透出错误文案）', async () => {
    mockedApiFetch.mockImplementation(async (path: string) => {
      if (path === '/api/v1/review/filters') return FILTERS
      throw new Error('后端不可用')
    })
    renderReviewCenter()

    expect(await screen.findByText('审核列表加载失败')).toBeInTheDocument()
    expect(screen.getByText('后端不可用')).toBeInTheDocument()
  })

  it('场景级待审行展示场景粒度与目标场景 ID', async () => {
    const sceneRow: ReviewItem = {
      ...ROW_CANDIDATE,
      id: 9,
      tag_name: '极限反杀',
      target_type: 'scene',
      target_id: 'scene_003',
      dir_id: 'dir-scene',
      dir_name: '名场面',
      dir_path: '名场面',
    }
    mockApis({ items: { items: [sceneRow], total: 1, page: 1 } })
    renderReviewCenter()
    await expandMovie('盗梦空间')
    const dimensionSwitch = screen.getByLabelText('盗梦空间标签维度')
    fireEvent.click(within(dimensionSwitch).getByText('场景 1'))
    await screen.findByText('极限反杀')
    const card = cardOf('极限反杀')
    expect(within(card).getByText('scene_003')).toBeInTheDocument()
    expect(within(card).getByText('scene_003')).toBeInTheDocument()
  })
})
