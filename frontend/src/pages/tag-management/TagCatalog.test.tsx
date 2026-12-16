// 标签库页测试（v2 混合树）：覆盖根视图混合树渲染（kind 徽标 + 目录状态
// "—"）、子级展开（parent_id 混合子级）、q 搜索提交触发、TreeSelect 目录
// 懒加载（kind=dir 只拉目录）、详情抽屉（kind/path/aliases/status）与
// 生命周期按钮仅对 kind=tag（停用/启用切换、删除后跳转上级目录）。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { Modal } from 'antd'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Outlet, Route, Routes } from 'react-router-dom'
import TagCatalog from './TagCatalog'
import { apiFetch } from '../../api/client'
import type { UserBrief } from '../../api/client'
import { clearTagLibrary, fetchClearPreview } from '../../api/clear'
import type { ClearPreview, ClearResult } from '../../api/clear'
import type { TagNode, TagNodeDetail } from '../../api/catalog'
import type { ImportTask, ImportTaskDetail } from '../../api/imports'

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return { ...actual, apiFetch: vi.fn() }
})

vi.mock('../../api/clear', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/clear')>()
  return {
    ...actual,
    fetchClearPreview: vi.fn(),
    clearAssetTags: vi.fn(),
    clearAllContentTags: vi.fn(),
    clearTagLibrary: vi.fn(),
    deleteAsset: vi.fn(),
    deleteAllAssets: vi.fn(),
  }
})

const mockedApiFetch = vi.mocked(apiFetch)

// ---------- 夹具（与后端 TagNodeOut/TagNodeDetail 契约同形） ----------

const ROOT_DIR: TagNode = {
  id: 'dir-root',
  name: '剧情',
  kind: 'dir',
  dir_type: 'dir_static',
  description: '剧情类目录',
  parent_id: null,
  status: null,
  has_children: true,
  aliases: [],
}

const ROOT_TAG_ACTIVE: TagNode = {
  id: 'tag-1',
  name: '反转',
  kind: 'tag',
  dir_type: null,
  description: '情节反转',
  parent_id: null,
  status: 'active',
  has_children: false,
  aliases: ['plot twist'],
}

const ROOT_TAG_DEPRECATED: TagNode = {
  id: 'tag-2',
  name: '烂尾',
  kind: 'tag',
  dir_type: null,
  description: '结局崩坏',
  parent_id: null,
  status: 'deprecated',
  has_children: false,
  aliases: [],
}

/** 无子级的空目录：点击展开无意义，走详情抽屉（无生命周期按钮）。 */
const EMPTY_DIR: TagNode = {
  id: 'dir-empty',
  name: '空目录',
  kind: 'dir',
  dir_type: 'dir_dynamic',
  description: '',
  parent_id: null,
  status: null,
  has_children: false,
  aliases: [],
}

const SUB_DIR: TagNode = {
  id: 'dir-sub',
  name: '悬疑',
  kind: 'dir',
  dir_type: 'dir_static',
  description: '悬疑子目录',
  parent_id: 'dir-root',
  status: null,
  has_children: false,
  aliases: [],
}

/** 有下级的子目录：TreeSelect 下拉树只挂 has_children 的目录（沿 v1 语义）。 */
const SUB_DIR_WITH_CHILDREN: TagNode = {
  ...SUB_DIR,
  id: 'dir-sub-tree',
  has_children: true,
}

const CHILD_TAG: TagNode = {
  id: 'tag-3',
  name: '打斗',
  kind: 'tag',
  dir_type: null,
  description: '动作打斗',
  parent_id: 'dir-root',
  status: 'active',
  has_children: false,
  aliases: ['搏斗'],
}

/** 标签详情（含从根到本节点的路径）。 */
const TAG_DETAIL: TagNodeDetail = {
  id: 'tag-3',
  name: '打斗',
  kind: 'tag',
  dir_type: null,
  description: '动作打斗',
  parent_id: 'dir-root',
  status: 'active',
  has_children: false,
  aliases: ['别名甲', '别名乙'],
  path: ['剧情', '打斗'],
  path_ids: ['dir-root', 'tag-3'],
}

const RUNNING_IMPORT: ImportTask = {
  run_id: 'run-new',
  file_name: 'tags.xlsx',
  status: 'running',
  step: 'importing',
  created_at: '2026-12-08T03:00:00Z',
  finished_at: null,
  parsed_rows: 3,
  parse_error_count: 1,
}

const COMPLETED_IMPORT: ImportTaskDetail = {
  ...RUNNING_IMPORT,
  status: 'succeeded',
  step: 'finished',
  finished_at: '2026-12-08T03:01:00Z',
  summary: {
    total: 3,
    inserted: 2,
    skipped: 1,
    issues: [{ tag_name: '悬疑', code: 'duplicate_name', detail: '已存在同名标签' }],
    parse_errors: [{ row_number: 5, tag_name: null, code: 'missing_field', detail: '缺少标签名' }],
  },
  error: null,
}

// ---------- mock 装配与查询辅助 ----------

interface MockOptions {
  importTasks?: ImportTask[]
  importSubmit?: ImportTask
  importDetail?: ImportTaskDetail
  root?: TagNode[]
  children?: Record<string, TagNode[]>
  search?: TagNode[]
  detail?: TagNodeDetail
  deleteResult?: { tag_id: string; parent_id: string | null; parent_name: string | null }
}

/** 按路径分发的 apiFetch 桩：根视图（root=true）/子级（parent_id，可带
 * kind=dir）/q 搜索/单条详情/DELETE 生命周期/当次导入各走各的夹具。 */
function mockApis(options: MockOptions = {}) {
  mockedApiFetch.mockImplementation(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    if (path === '/api/v1/imports/tasks') {
      if (method === 'GET') return options.importTasks ?? []
      if (method === 'POST' && options.importSubmit) return options.importSubmit
    }
    if (method === 'GET' && path.startsWith('/api/v1/imports/tasks/')) {
      if (options.importDetail) return options.importDetail
    }
    if (method === 'DELETE' && /^\/api\/v1\/tags\/[^/]+$/.test(path)) {
      return options.deleteResult ?? { tag_id: 'tag-3', parent_id: 'dir-root', parent_name: '剧情' }
    }
    if (path === '/api/v1/tags' || path.startsWith('/api/v1/tags?')) {
      const params = new URLSearchParams(path.split('?')[1] ?? '')
      const parentId = params.get('parent_id')
      let items: TagNode[]
      if (parentId !== null) {
        const all = options.children?.[parentId] ?? []
        // TreeSelect 目录懒加载带 kind=dir：只回子目录
        items = params.get('kind') === 'dir' ? all.filter((n) => n.kind === 'dir') : all
      } else if (params.get('root') === 'true') {
        items = options.root ?? []
      } else {
        items = options.search ?? []
      }
      return { items }
    }
    if (/^\/api\/v1\/tags\/[^/]+\/(activate|deactivate)$/.test(path)) {
      // 生命周期端点回传切换后的节点详情
      return options.detail ?? TAG_DETAIL
    }
    if (/^\/api\/v1\/tags\/[^/]+$/.test(path)) {
      return options.detail ?? TAG_DETAIL
    }
    throw new Error(`未预期的请求：${path}`)
  })
}

/** 目录列表端点的请求路径（按调用顺序，断言筛选参数用）。 */
function catalogCallPaths(): string[] {
  return mockedApiFetch.mock.calls
    .map((call) => call[0])
    .filter((p): p is string => typeof p === 'string' && p.startsWith('/api/v1/tags'))
}

function renderTagCatalog() {
  return render(<TagCatalog />)
}

async function uploadTags() {
  await waitFor(() => expect(screen.getByRole('button', { name: '导入标签' })).toBeEnabled())
  const input = document.querySelector('input[type="file"]') as HTMLInputElement
  const file = new File(['dummy'], RUNNING_IMPORT.file_name, { type: 'application/vnd.ms-excel' })
  fireEvent.change(input, { target: { files: [file] } })
}

/** 以 Drawer 容器（.ant-drawer）收窄查询，避开背后 Table 的同名列头。 */
function drawerOf(titleEl: HTMLElement): HTMLElement {
  return titleEl.closest('.ant-drawer') as HTMLElement
}

beforeEach(() => {
  mockedApiFetch.mockReset()
})

afterEach(() => {
  // 命令式 Modal.confirm 挂在 document.body 的 portal 不随 RTL cleanup 卸载；
  // 且 destroyAll 的离场动画在 jsdom 不结束（transitionend 永不触发），DOM
  // 节点会渗入下一用例——destroyAll 触发正规卸载后再直接移除残留容器。
  Modal.destroyAll()
  Array.from(document.body.children).forEach((el) => {
    if (el instanceof HTMLElement && el.querySelector('.ant-modal')) el.remove()
  })
  vi.clearAllMocks()
})

// ---------- 用例 ----------

describe('TagCatalog 标签库页（v2 混合树）', () => {
  it('导入成功后弹出详情、自动刷新当前目录，关闭弹窗后仍显示摘要', async () => {
    const options: MockOptions = {
      root: [ROOT_DIR],
      children: { 'dir-root': [CHILD_TAG] },
      importSubmit: RUNNING_IMPORT,
      importDetail: COMPLETED_IMPORT,
    }
    mockApis(options)
    render(<TagCatalog />)
    const dirRail = await screen.findByLabelText('目录导航')
    fireEvent.click(await within(dirRail).findByText('剧情'))
    expect(await screen.findByText(CHILD_TAG.name)).toBeInTheDocument()

    await uploadTags()
    options.children!['dir-root'].push({ ...CHILD_TAG, id: 'tag-new', name: '新导入标签' })

    expect(await screen.findByText('导入结果：tags.xlsx', {}, { timeout: 4000 })).toBeInTheDocument()
    expect(screen.getByText('治理问题（1）')).toBeInTheDocument()
    expect(await screen.findByText('新导入标签', {}, { timeout: 4000 })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /知道了/ }))
    expect(screen.getByText('新增入库 2 条')).toBeInTheDocument()
    expect(screen.getByText('跳过 1 条')).toBeInTheDocument()
    expect(screen.getByText('解析失败 1 行')).toBeInTheDocument()
  })

  it('离开标签页后返回时恢复正在进行的导入，并在完成时自动刷新', async () => {
    const options: MockOptions = { importSubmit: RUNNING_IMPORT }
    mockApis(options)
    const first = renderTagCatalog()
    await uploadTags()
    expect(await screen.findByText('已解析 3 行，正在计算向量并入库…')).toBeInTheDocument()
    first.unmount()

    options.importTasks = [RUNNING_IMPORT, { ...COMPLETED_IMPORT, run_id: 'run-older' }]
    renderTagCatalog()
    expect(await screen.findByText('已解析 3 行，正在计算向量并入库…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '导入标签' })).toBeDisabled()
    expect(screen.getByText('当前目录下暂无内容')).toBeInTheDocument()

    options.root = [ROOT_TAG_ACTIVE]
    options.importDetail = COMPLETED_IMPORT
    expect(await screen.findByText('新增入库 2 条', {}, { timeout: 4000 })).toBeInTheDocument()
    expect(await screen.findByText(ROOT_TAG_ACTIVE.name)).toBeInTheDocument()
    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/imports/tasks/run-new')
    expect(mockedApiFetch).not.toHaveBeenCalledWith('/api/v1/imports/tasks/run-older')
  })

  it.each([
    { status: 'succeeded', summaryText: '新增入库 2 条', error: null },
    { status: 'failed', summaryText: '导入失败', error: '无法读取标签文件' },
  ] as const)('离页期间完成（$status），返回时保留结果并可打开详情', async ({ status, summaryText, error }) => {
    const options: MockOptions = { importSubmit: RUNNING_IMPORT }
    mockApis(options)
    const first = renderTagCatalog()
    await uploadTags()
    await screen.findByText('已解析 3 行，正在计算向量并入库…')
    first.unmount()

    const terminal: ImportTask = { ...RUNNING_IMPORT, status, step: 'finished' }
    options.importTasks = [terminal]
    options.importDetail = { ...terminal, summary: error ? null : COMPLETED_IMPORT.summary, error }
    options.root = error ? [] : [ROOT_TAG_ACTIVE]
    mockedApiFetch.mockClear()
    renderTagCatalog()
    expect(await screen.findByText(summaryText)).toBeInTheDocument()
    if (error) {
      expect(screen.getByText(error)).toBeInTheDocument()
    } else {
      expect(await screen.findByText(ROOT_TAG_ACTIVE.name)).toBeInTheDocument()
      expect(catalogCallPaths()).toEqual(['/api/v1/tags?root=true', '/api/v1/tags?root=true'])
    }
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /查看导入详情/ }))
    expect(await screen.findByText('导入结果：tags.xlsx')).toBeInTheDocument()
  })

  it('根视图混合树渲染：kind 徽标（目录/标签）、目录状态为 "—"、deprecated 标签显示停用', async () => {
    mockApis({ root: [ROOT_TAG_ACTIVE, ROOT_DIR, ROOT_TAG_DEPRECATED] })
    renderTagCatalog()

    // 徽标直接取节点 kind：目录行 → 目录徽标 + 状态 "—"（目录无 status 列）
    const table = await screen.findByRole('table')
    const dirRow = within(table).getByText('剧情').closest('tr')!
    expect(dirRow).toHaveTextContent('目录')
    expect(dirRow).toHaveTextContent('—')
    // 标签行 → 标签徽标 + 状态徽标（deprecated → 停用）
    const activeRow = within(table).getByText('反转').closest('tr')!
    expect(activeRow).toHaveTextContent('标签')
    expect(activeRow).toHaveTextContent('启用')
    const deprecatedRow = within(table).getByText('烂尾').closest('tr')!
    expect(deprecatedRow).toHaveTextContent('停用')

    // 首屏参数：root=true 显式发送
    expect(catalogCallPaths()).toEqual(['/api/v1/tags?root=true'])
  })

  it('目录与标签混合时目录排在前面', async () => {
    mockApis({ root: [ROOT_TAG_ACTIVE, ROOT_DIR] })
    renderTagCatalog()

    const table = await screen.findByRole('table')
    const dirRow = within(table).getByText('剧情').closest('tr')!
    const tagRow = within(table).getByText('反转').closest('tr')!
    expect(dirRow.compareDocumentPosition(tagRow) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('q 搜索：提交（按钮）触发带 q 重新拉取，输入本身不触发', async () => {
    mockApis({ root: [ROOT_TAG_ACTIVE], search: [ROOT_TAG_DEPRECATED] })
    renderTagCatalog()
    await screen.findByText('反转')

    fireEvent.change(screen.getByPlaceholderText('名称/别名搜索'), {
      target: { value: '烂尾' },
    })

    expect(catalogCallPaths()).toHaveLength(1) // 输入即触发则此处已两次

    fireEvent.click(screen.getByRole('button', { name: /搜\s*索/ }))

    await waitFor(() => expect(catalogCallPaths()).toHaveLength(2))
    expect(catalogCallPaths()[1]).toBe(`/api/v1/tags?q=${encodeURIComponent('烂尾')}`)
  })

  it('点击目录行进入子目录并展示混合子级（子目录 + 子标签，parent_id 拉取）', async () => {
    mockApis({
      root: [ROOT_DIR],
      children: { 'dir-root': [SUB_DIR, CHILD_TAG] },
    })
    renderTagCatalog()
    const table = await screen.findByRole('table')
    fireEvent.click(within(table).getByText('剧情'))

    await waitFor(() => {
      expect(
        mockedApiFetch.mock.calls.some(([path]) => path === '/api/v1/tags?parent_id=dir-root'),
      ).toBe(true)
    })
    expect(await within(table).findByText('悬疑')).toBeInTheDocument()
    expect(within(table).getByText('打斗')).toBeInTheDocument()
    // 顶部面包屑展示当前目录路径
    const nav = screen.getByLabelText('目录导航')
    expect(within(nav).getByText('剧情')).toBeInTheDocument()
  })

  it('左侧目录导航树：只展示目录；展开节点懒加载只拉目录（kind=dir）', async () => {
    mockApis({
      root: [ROOT_DIR, CHILD_TAG],
      children: { 'dir-root': [SUB_DIR_WITH_CHILDREN, CHILD_TAG] },
    })
    renderTagCatalog()
    const dirRail = await screen.findByLabelText('目录导航')
    await within(dirRail).findByText('剧情')

    // 左侧目录树只有目录"剧情"，不含叶子标签"打斗"
    expect(within(dirRail).queryByText('打斗')).not.toBeInTheDocument()

    // 展开左侧目录树中的"剧情"节点：只拉目录（kind=dir）
    fireEvent.click(within(dirRail).getByRole('button', { name: '展开 剧情' }))

    await waitFor(() => {
      expect(
        catalogCallPaths().some((p) => p === '/api/v1/tags?parent_id=dir-root&kind=dir'),
      ).toBe(true)
    })
    expect(await within(dirRail).findByText('悬疑')).toBeInTheDocument()
  })

  it('标签行点击打开详情抽屉：种类/路径面包屑（父目录可跳 scope）/别名/状态', async () => {
    mockApis({ root: [ROOT_DIR, CHILD_TAG] })
    renderTagCatalog()
    await screen.findByText('打斗')

    fireEvent.click(screen.getByText('打斗'))

    await waitFor(() => {
      expect(mockedApiFetch.mock.calls.some(([p]) => p === '/api/v1/tags/tag-3')).toBe(true)
    })
    const drawer = drawerOf(await screen.findByText('节点详情'))
    const kindItem = within(drawer).getByText('种类').closest('.ant-descriptions-item')!
    expect(kindItem).toHaveTextContent('标签')
    expect(within(drawer).getByText('tag-3')).toBeInTheDocument()
    expect(within(drawer).getByText('启用')).toBeInTheDocument()

    // 面包屑：父目录"剧情"可点击跳 scope，本节点为纯文本
    const nameItem = within(drawer).getByText('名称').closest(
      '.ant-descriptions-item',
    ) as HTMLElement
    expect(nameItem).toHaveTextContent('剧情')
    expect(nameItem).toHaveTextContent('打斗')
    fireEvent.click(within(nameItem).getByRole('button', { name: '剧情' }))
    await waitFor(() => {
      expect(
        catalogCallPaths().some((p) => p === '/api/v1/tags?parent_id=dir-root'),
      ).toBe(true)
    })

    // 别名列沿用
    const aliasItem = within(drawer).getByText('别名').closest('.ant-descriptions-item')!
    expect(aliasItem).toHaveTextContent('别名甲')
    expect(aliasItem).toHaveTextContent('别名乙')
  })

  it('目录详情抽屉：种类为目录、状态 "—"，无启用/停用与删除按钮', async () => {
    mockApis({
      root: [EMPTY_DIR],
      detail: { ...EMPTY_DIR, path: ['空目录'], path_ids: ['dir-empty'] },
    })
    renderTagCatalog()
    const table = await screen.findByRole('table')

    // 空目录无子级可展开 → 行点击走详情抽屉
    fireEvent.click(within(table).getByText('空目录'))

    const drawer = drawerOf(await screen.findByText('节点详情'))
    const kindItem = within(drawer).getByText('种类').closest('.ant-descriptions-item')!
    expect(kindItem).toHaveTextContent('目录')
    const statusItem = within(drawer).getByText('状态').closest('.ant-descriptions-item')!
    expect(statusItem).toHaveTextContent('—')
    // 生命周期按钮仅对 kind=tag 渲染：目录节点无启用/停用/删除入口
    // （antd 两字按钮插入空隙，可访问名以宽容正则匹配；v2 后端对目录生命周期操作一律 404）
    expect(within(drawer).queryByRole('button', { name: /停\s*用/ })).not.toBeInTheDocument()
    expect(within(drawer).queryByRole('button', { name: /启\s*用/ })).not.toBeInTheDocument()
    expect(within(drawer).queryByRole('button', { name: /删\s*除/ })).not.toBeInTheDocument()
  })

  it('生命周期仅标签：deprecated 详情显示"启用"并可切换；删除确认后跳转上级目录', async () => {
    const detail: TagNodeDetail = { ...ROOT_TAG_DEPRECATED, path: ['剧情', '烂尾'], path_ids: ['dir-root', 'tag-2'] }
    mockApis({
      root: [ROOT_DIR, ROOT_TAG_DEPRECATED],
      children: { 'dir-root': [] },
      detail,
    })
    renderTagCatalog()
    await screen.findByText('烂尾')

    fireEvent.click(screen.getByText('烂尾'))
    const drawer = drawerOf(await screen.findByText('节点详情'))

    // deprecated → 显示"启用"按钮；点击后状态徽标翻转为"停用"（回传 active 详情）
    mockedApiFetch.mockImplementation(async (path: string) => {
      if (/\/activate$/.test(path)) return { ...detail, status: 'active' }
      throw new Error(`未预期的请求：${path}`)
    })
    fireEvent.click(within(drawer).getByRole('button', { name: /启\s*用/ }))
    expect(await within(drawer).findByRole('button', { name: /停\s*用/ })).toBeInTheDocument()

    // 删除：确认弹窗 → 确认 → DELETE → 详情关闭并跳转上级目录（返回上级目录行）
    mockedApiFetch.mockImplementation(async (path: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      if (method === 'DELETE' && path === '/api/v1/tags/tag-2') {
        return { tag_id: 'tag-2', parent_id: 'dir-root', parent_name: '剧情' }
      }
      if (path === '/api/v1/tags?parent_id=dir-root') return { items: [] }
      throw new Error(`未预期的请求：${method} ${path}`)
    })
    fireEvent.click(within(drawer).getByRole('button', { name: /删\s*除/ }))
    await screen.findAllByText('删除标签') // 确认弹窗标题（antd confirm 标题渲染两处）
    const modal = screen.getAllByText('删除标签')[0].closest('.ant-modal') as HTMLElement
    fireEvent.click(within(modal).getByRole('button', { name: /删\s*除/ }))

    await waitFor(() => {
      expect(
        mockedApiFetch.mock.calls.some(
          ([p, init]) => p === '/api/v1/tags/tag-2' && init?.method === 'DELETE',
        ),
      ).toBe(true)
    })
    // 删除后跳转 result.parent_id 对应 scope，并重新请求上级目录内容
    await waitFor(() => {
      expect(catalogCallPaths().some((p) => p === '/api/v1/tags?parent_id=dir-root')).toBe(true)
    })
  })

  it('目录加载失败：渲染错误提示（透出错误文案）', async () => {
    mockedApiFetch.mockImplementation(async (path: string) => {
      if (path === '/api/v1/imports/tasks') return []
      throw new Error('后端不可用')
    })
    renderTagCatalog()

    expect(await screen.findByText('标签库加载失败')).toBeInTheDocument()
    expect(screen.getByText('后端不可用')).toBeInTheDocument()
  })
})

// ---------- 清空标签库（clear-reset Task 4：admin 门控 + 共享弹窗 + 导出备份） ----------

const mockedClearTagLibrary = vi.mocked(clearTagLibrary)
const mockedPreview = vi.mocked(fetchClearPreview)

const ADMIN: UserBrief = { user_id: 'u-admin', username: 'admin', role: 'admin' }
const REVIEWER: UserBrief = { user_id: 'u-bob', username: 'bob', role: 'reviewer' }

const LIB_PREVIEW: ClearPreview = {
  scope: 'library',
  counts: {
    pre_asset_tag: 2, asset_tag: 1, asset_meme_tag: 3, tag_define: 7,
    tag_catalog: 5,
  },
}

const CLEAR_RESULT: ClearResult = { ok: true, counts: LIB_PREVIEW.counts }

/** 登录态上下文模板：模拟 Layout 的 Outlet context（user.role 门控源）。 */
function UserOutlet({ user }: { user: UserBrief }) {
  return <Outlet context={{ user }} />
}

/** 按登录角色渲染本页（admin 门控用例的装配入口）。 */
function renderTagCatalogAs(user: UserBrief) {
  return render(
    <MemoryRouter initialEntries={['/tags']}>
      <Routes>
        <Route element={<UserOutlet user={user} />}>
          <Route path="/tags" element={<TagCatalog />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  )
}

describe('TagCatalog 清空标签库', () => {
  beforeEach(() => {
    mockedPreview.mockResolvedValue(LIB_PREVIEW)
    mockedClearTagLibrary.mockResolvedValue(CLEAR_RESULT)
  })

  it('admin 工具栏渲染清空标签库按钮，非 admin 不渲染', async () => {
    mockApis({ root: [ROOT_DIR, ROOT_TAG_ACTIVE] })
    const admin = renderTagCatalogAs(ADMIN)
    expect(await screen.findByText('清空标签库')).toBeInTheDocument()
    admin.unmount()

    mockApis({ root: [ROOT_DIR, ROOT_TAG_ACTIVE] })
    renderTagCatalogAs(REVIEWER)
    await screen.findByText('反转') // 页面就绪后再断言按钮缺席
    expect(screen.queryByText('清空标签库')).toBeNull()
  })

  it('确认流：调 clearTagLibrary，成功后回根目录重载（root=true 二次）', async () => {
    mockApis({ root: [ROOT_DIR, ROOT_TAG_ACTIVE] })
    renderTagCatalogAs(ADMIN)
    await screen.findByText('反转')
    fireEvent.click(screen.getByText('清空标签库'))
    await screen.findByLabelText('清空确认输入')
    fireEvent.change(screen.getByLabelText('清空确认输入'), {
      target: { value: '清空' },
    })
    fireEvent.click(screen.getByRole('button', { name: '确认清空' }))
    await waitFor(() =>
      expect(mockedClearTagLibrary).toHaveBeenCalledTimes(1))
    await waitFor(() => {
      const rootLoads = catalogCallPaths().filter((p) =>
        p.includes('root=true'))
      expect(rootLoads.length).toBeGreaterThanOrEqual(2)
    })
  })

  it('弹窗渲染先导出备份链接，click 触发标签导出请求', async () => {
    mockApis({ root: [ROOT_DIR] })
    // 导出走原生 fetch（blob 下载），不经被 mock 的 apiFetch
    const fetchMock = vi.fn(
      async (_url: string, _init?: RequestInit) => new Response('zip'))
    vi.stubGlobal('fetch', fetchMock)
    try {
      renderTagCatalogAs(ADMIN)
      await screen.findByRole('table')
      fireEvent.click(screen.getByText('清空标签库'))
      fireEvent.click(await screen.findByText('先导出备份'))
      await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
      expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/v1/tags/export')
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
