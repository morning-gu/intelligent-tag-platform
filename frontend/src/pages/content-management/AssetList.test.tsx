// 内容管理页测试（数据层重构 Task 12 数据集浏览）：mock apiFetch 按路径
// 分发，覆盖：资产行渲染（asset_id/标题）与当前生效根展示、行点击进入
// 详情路由、标题/资产 ID 本地子串过滤（提交触发）、admin 设定数据集根
// （POST /dataset/root 成功重拉资产清单 / 422 失败透出且不刷新）、非
// admin 无设定按钮、列表加载失败提示与空态。
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Outlet, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import AssetList from './AssetList'
import { ApiError, apiFetch, type UserBrief } from '../../api/client'
import type { DatasetAsset } from '../../api/dataset'

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return { ...actual, apiFetch: vi.fn() }
})

const mockedApiFetch = vi.mocked(apiFetch)

// ---------- 夹具（与后端 DatasetAssetOut 契约同形） ----------

const ASSETS: DatasetAsset[] = [
  { asset_id: 'tt0068646', title: '教父', duration_ms: 10_500_000, character_count: 12, scene_count: 45 },
  { asset_id: 'tt0111161', title: '肖申克的救赎', duration_ms: 8_520_000, character_count: 8, scene_count: 30 },
  { asset_id: 'movie_tt0110912', title: '低俗小说', duration_ms: null, character_count: 0, scene_count: 0 },
]

const ROOT_INFO = { root: '/data/MovieTags', is_default: true }

// ---------- mock 装配与查询辅助 ----------

interface MockOptions {
  assets?: DatasetAsset[]
  root?: string
  /** 设定根端点的拒绝行为（坏根 422 等分支）。 */
  rootError?: Error
}

function mockApis(options: MockOptions = {}) {
  mockedApiFetch.mockImplementation(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    if (method === 'POST' && path === '/api/v1/dataset/root') {
      if (options.rootError) throw options.rootError
      return { root: '/cache/MovieTags', is_default: false }
    }
    if (path === '/api/v1/dataset/root') return { ...ROOT_INFO, root: options.root ?? ROOT_INFO.root }
    if (path === '/api/v1/dataset/assets') return options.assets ?? ASSETS
    throw new Error(`未预期的请求：${method} ${path}`)
  })
}

/** 资产清单端点的调用次数（设根成功后重拉断言用）。 */
function assetsCallCount(): number {
  return mockedApiFetch.mock.calls.filter(([p]) => p === '/api/v1/dataset/assets').length
}

/** 经 Outlet context 下发登录态（admin 门控用例的装配入口）。 */
function renderAssetListAs(user: UserBrief = { user_id: 'u1', username: 'admin', role: 'admin' }) {
  return render(
    <MemoryRouter initialEntries={['/assets']}>
      <Routes>
        <Route element={<UserOutlet user={user} />}>
          <Route path="/assets" element={<AssetList />} />
          {/* 详情路由以探针占位：行点击导航后可断言落地路径 */}
          <Route path="/assets/:assetId" element={<div>详情页占位</div>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  )
}

function UserOutlet({ user }: { user: UserBrief }) {
  return <Outlet context={{ user }} />
}

beforeEach(() => {
  mockedApiFetch.mockReset()
  localStorage.clear()
})

afterEach(() => {
  vi.clearAllMocks()
})

// ---------- 用例 ----------

describe('AssetList 数据集浏览', () => {
  it('启动目录为空时显示未设置，目录输入框留空', async () => {
    mockApis({ root: '', assets: [] })
    renderAssetListAs()

    expect(await screen.findByText('当前生效：未设置')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '切换目录' }))
    expect(await screen.findByLabelText('数据集根路径')).toHaveValue('')
  })

  it('默认列表视图展示资产表（asset_id/标题/时长/角色/场景）与当前生效根，可切换卡片视图', async () => {
    localStorage.setItem('dataset-browse-root', '/old/dataset')
    mockApis()
    renderAssetListAs()

    expect(await screen.findByText('tt0068646')).toBeInTheDocument()
    expect(screen.getByText('教父')).toBeInTheDocument()
    expect(screen.getByText('角色个数')).toBeInTheDocument()
    expect(screen.getByText('场景个数')).toBeInTheDocument()
    expect(screen.getByText('时长')).toBeInTheDocument()
    expect(screen.getByText('45')).toBeInTheDocument()
    expect(screen.getByText('tt0111161')).toBeInTheDocument()
    expect(screen.getByText('低俗小说')).toBeInTheDocument()
    // 切换卡片视图同样展示角色和场景数
    fireEvent.click(screen.getByText('卡片视图'))
    expect(await screen.findByText('角色 12')).toBeInTheDocument()
    expect(screen.getByText('场景 45')).toBeInTheDocument()
    // 切回列表视图
    fireEvent.click(screen.getByText('列表视图'))
    // 当前生效根展示服务端真相
    expect(screen.getByText(/当前生效：\/data\/MovieTags/)).toBeInTheDocument()
    // 点击切换目录气泡，根输入预填当前生效值
    fireEvent.click(screen.getByRole('button', { name: '切换目录' }))
    expect(await screen.findByLabelText('数据集根路径')).toHaveValue('/data/MovieTags')
    // 上传/目录导入入口已随媒体链下线
    expect(screen.queryByRole('button', { name: '上传视频' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '从目录导入' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /清空/ })).not.toBeInTheDocument()
  })

  it('列表行点击进入详情路由 /assets/{asset_id}', async () => {
    mockApis()
    renderAssetListAs()

    fireEvent.click((await screen.findByText('tt0111161')).closest('tr')!)

    expect(await screen.findByText('详情页占位')).toBeInTheDocument()
  })

  it('标题搜索：提交（按钮）触发本地过滤，输入本身不触发', async () => {
    mockApis()
    renderAssetListAs()
    await screen.findByText('tt0068646')

    // 输入即过滤不触发（仍是三行）
    fireEvent.change(screen.getByLabelText('标题搜索'), { target: { value: '肖申克' } })
    expect(screen.getByText('tt0068646')).toBeInTheDocument()
    // 点搜索按钮提交：只剩标题匹配行；清单端点仍只调用过一次（本地过滤）
    fireEvent.click(screen.getByRole('button', { name: /搜\s*索/ }))
    expect(await screen.findByText('tt0111161')).toBeInTheDocument()
    expect(screen.queryByText('tt0068646')).not.toBeInTheDocument()
    expect(screen.queryByText('低俗小说')).not.toBeInTheDocument()
    expect(assetsCallCount()).toBe(1)

    // 资产 ID 也可作为过滤词
    fireEvent.change(screen.getByLabelText('标题搜索'), { target: { value: 'TT0068646' } })
    fireEvent.click(screen.getByRole('button', { name: /搜\s*索/ }))
    expect(await screen.findByText('教父')).toBeInTheDocument()
    expect(screen.queryByText('tt0111161')).not.toBeInTheDocument()
  })

  it('admin 应用数据集根：POST /dataset/root 成功后更新生效值并重拉资产清单', async () => {
    mockApis()
    renderAssetListAs()
    await screen.findByText('tt0068646')
    expect(assetsCallCount()).toBe(1)

    fireEvent.click(screen.getByRole('button', { name: '切换目录' }))
    const input = await screen.findByLabelText('数据集根路径')
    fireEvent.change(input, { target: { value: '/cache/MovieTags' } })
    fireEvent.click(screen.getByRole('button', { name: /应\s*用/ }))

    await waitFor(() => {
      const call = mockedApiFetch.mock.calls.find(
        ([p, init]) => p === '/api/v1/dataset/root' && init?.method === 'POST',
      )
      expect(call?.[1]?.body).toBe(JSON.stringify({ root: '/cache/MovieTags' }))
    })
    expect(await screen.findByText(/当前生效：\/cache\/MovieTags/)).toBeInTheDocument()
    // 成功后重拉资产清单（新根的资产）
    await waitFor(() => expect(assetsCallCount()).toBe(2))
  })

  it('应用失败（坏根 422）：透出后端 detail，生效值与资产清单不变', async () => {
    mockApis({ rootError: new ApiError(422, '目录 /nope 下未扫描到可加载资产') })
    renderAssetListAs()
    await screen.findByText('tt0068646')

    fireEvent.click(screen.getByRole('button', { name: '切换目录' }))
    fireEvent.change(await screen.findByLabelText('数据集根路径'), { target: { value: '/nope' } })
    fireEvent.click(screen.getByRole('button', { name: /应\s*用/ }))

    expect(await screen.findByText('目录 /nope 下未扫描到可加载资产')).toBeInTheDocument()
    // 生效值与清单未变（失败零副作用）
    expect(screen.getByText(/当前生效：\/data\/MovieTags/)).toBeInTheDocument()
    expect(assetsCallCount()).toBe(1)
  })

  it('非 admin：无切换目录与应用按钮（设定根是运维动作，后端 403 最终裁决）', async () => {
    mockApis()
    renderAssetListAs({ user_id: 'u2', username: 'alice', role: 'reviewer' })
    await screen.findByText('tt0068646')

    expect(screen.queryByRole('button', { name: '切换目录' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /应\s*用/ })).not.toBeInTheDocument()
    // 当前生效根展示仍可见
    expect(screen.getByText(/当前生效：\/data\/MovieTags/)).toBeInTheDocument()
  })

  it('列表加载失败：渲染错误提示（透出错误文案）', async () => {
    mockedApiFetch.mockImplementation(async (path: string) => {
      if (path === '/api/v1/dataset/root') return ROOT_INFO
      throw new Error('后端不可用')
    })
    renderAssetListAs()

    expect(await screen.findByText('资产列表加载失败')).toBeInTheDocument()
    expect(screen.getByText('后端不可用')).toBeInTheDocument()
  })

  it('空数据集：空态提示（说明目录扫描口径）', async () => {
    mockApis({ assets: [] })
    renderAssetListAs()

    expect(await screen.findByText(/暂无资产/)).toBeInTheDocument()
  })
})
