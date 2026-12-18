// 数据集资产详情测试（数据层重构 Task 12）：mock apiFetch 按路径分发，
// 覆盖：ContentJSON 渲染（元信息 Descriptions/剧情摘要/角色表/场景时间轴
// 与场景表）、URL query ?scene= 定位选中场景、场景点击切换选中、404
// （无 content.json/坏 JSON）整页错误提示、加载失败提示。
// 夹具是 **HTTP 响应的线上形态**（后端 ContentJSON：Scene 时间区间为嵌套
// time_range）——getAsset 边界拍平后才到组件，夹具与后端序列化形态一致
// 即钉死真实契约（拍平层闪失则渲染断言红）。
import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import AssetDetail from './AssetDetail'
import { ApiError, apiFetch } from '../../api/client'
import type { DatasetCharacter } from '../../api/dataset'

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return { ...actual, apiFetch: vi.fn() }
})

const mockedApiFetch = vi.mocked(apiFetch)

// ---------- 夹具（后端 ContentJSON schema v1.0 的线上序列化形态） ----------

/** ContentJSON 的线上场景行（schemas/content.py 的 Scene：嵌套 time_range）。 */
interface WireScene {
  scene_id: string
  time_range: { start_ms: number; end_ms: number }
  description: string
  location?: string | null
  emotions?: string[]
  character_ids?: string[]
}

interface WireContent {
  schema_version: string
  asset: {
    asset_id: string | null
    asset_type: 'movie' | 'series' | 'scene'
    title: string
    duration_ms: number | null
    video_uri: string | null
    parent_id: string | null
    language?: string | null
  }
  content: { summary: string; scenes: WireScene[]; characters: DatasetCharacter[] }
  metadata: { source: string; model_version: string | null; recognition_status: string }
}

const CONTENT: WireContent = {
  schema_version: '1.0',
  asset: {
    asset_id: 'tt0068646',
    asset_type: 'movie',
    title: '教父',
    duration_ms: 10_800_000,
    video_uri: null,
    parent_id: null,
    language: 'zh-CN',
  },
  content: {
    summary: '柯里昂家族的权力更迭。',
    scenes: [
      {
        scene_id: 's1',
        time_range: { start_ms: 0, end_ms: 60_000 },
        description: '书房会谈：维托接见求助者。',
        location: '书房',
        emotions: ['压迫', '紧张'],
        character_ids: ['c1'],
      },
      {
        scene_id: 's2',
        time_range: { start_ms: 60_000, end_ms: 180_000 },
        description: '婚礼现场，家族成员悉数登场。',
        location: '花园',
      },
    ],
    characters: [
      {
        character_id: 'c1',
        name: '维托·柯里昂',
        aliases: ['教父'],
        description: '家族首领',
        actor: '马龙·白兰度',
      },
      {
        character_id: 'c-null',
        name: null,
        aliases: [],
        description: null,
        actor: null,
      },
    ],
  },
  metadata: {
    source: 'upstream',
    model_version: 'vlm-v2',
    recognition_status: 'done',
  },
}

// ---------- mock 装配 ----------

function mockApis() {
  mockedApiFetch.mockImplementation(async (path: string) => {
    if (path === '/api/v1/dataset/assets/tt0068646') return CONTENT
    throw new Error(`未预期的请求：${path}`)
  })
}

function renderAssetDetail(entry = '/assets/tt0068646') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="/assets/:assetId" element={<AssetDetail />} />
      </Routes>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  mockedApiFetch.mockReset()
})

afterEach(() => {
  vi.clearAllMocks()
})

// ---------- 用例 ----------

describe('AssetDetail 数据集资产详情（ContentJSON 浏览）', () => {
  it('渲染元信息/摘要/角色表/场景时间轴与场景表', async () => {
    mockApis()
    renderAssetDetail()

    // 元信息 Descriptions：标题 + 类型/时长/语种/来源/识别模型/状态
    // （「教父」同时是卡片标题与角色别名，以摘要文本等待渲染完成）
    expect(await screen.findByText('柯里昂家族的权力更迭。')).toBeInTheDocument()
    expect(screen.getByText('电影')).toBeInTheDocument()
    expect(screen.getByText('3 小时 0 分 0 秒')).toBeInTheDocument()
    expect(screen.getByText('zh-CN')).toBeInTheDocument()
    expect(screen.getByText('upstream')).toBeInTheDocument()
    expect(screen.getByText('vlm-v2')).toBeInTheDocument()
    expect(screen.getByText('done')).toBeInTheDocument()
    // 剧情摘要
    expect(screen.getByText('柯里昂家族的权力更迭。')).toBeInTheDocument()
    // 场景时间轴渲染（两段；场景号同时出现在时间轴与场景表，先收窄容器）
    const timeline = screen.getByTestId('scene-timeline')
    expect(within(timeline).getByText('s1')).toBeInTheDocument()
    expect(within(timeline).getByText('s2')).toBeInTheDocument()
    // 场景表：时间段/描述/地点/氛围
    const sceneTable = screen.getByRole('table')
    const sceneRow = within(sceneTable).getByText('婚礼现场，家族成员悉数登场。').closest('tr')!
    expect(within(sceneRow).getByText('01:00 - 03:00')).toBeInTheDocument()
    expect(within(sceneRow).getByText('花园')).toBeInTheDocument()
    const s1Row = within(sceneTable).getByText('书房会谈：维托接见求助者。').closest('tr')!
    expect(within(s1Row).getByText('书房')).toBeInTheDocument()
    expect(within(s1Row).getByText('压迫、紧张')).toBeInTheDocument()
    // 切换到角色清单标签页：名字/别名/演员/描述
    fireEvent.click(screen.getByRole('tab', { name: /角色清单（1）/ }))
    const charRow = (await screen.findByText('维托·柯里昂')).closest('tr')!
    expect(within(charRow).getByText('教父')).toBeInTheDocument()
    expect(within(charRow).getByText('马龙·白兰度')).toBeInTheDocument()
    expect(within(charRow).getByText('家族首领')).toBeInTheDocument()
    expect(screen.queryByText('c-null')).not.toBeInTheDocument()
    // 播放器已随媒体链下线
    expect(document.querySelector('video')).toBeNull()
  })

  it('URL query ?scene=：挂载即选中该场景（时间轴高亮 + 场景表行选中）', async () => {
    mockApis()
    renderAssetDetail('/assets/tt0068646?scene=s2&t=60000')

    const table = await screen.findByRole('table')
    const timeline = screen.getByTestId('scene-timeline')
    expect(within(timeline).getByText('s2')).toHaveClass('scene-timeline-selected')
    expect(within(timeline).getByText('s1')).not.toHaveClass('scene-timeline-selected')
    const sceneRow = within(table).getByText('婚礼现场，家族成员悉数登场。').closest('tr')!
    expect(sceneRow).toHaveClass('dataset-scene-selected')
  })

  it('点击场景分段：选中随点击切换（点击覆盖 query 派生值）', async () => {
    mockApis()
    renderAssetDetail('/assets/tt0068646?scene=s2')
    const table = await screen.findByRole('table')

    fireEvent.click(within(screen.getByTestId('scene-timeline')).getByText('s1'))

    const timeline = screen.getByTestId('scene-timeline')
    expect(within(timeline).getByText('s1')).toHaveClass('scene-timeline-selected')
    expect(within(timeline).getByText('s2')).not.toHaveClass('scene-timeline-selected')
    const s1Row = within(table).getByText('书房会谈：维托接见求助者。').closest('tr')!
    expect(s1Row).toHaveClass('dataset-scene-selected')
  })

  it('404（无 content.json 的资产）：整页错误提示，透出后端 detail', async () => {
    mockedApiFetch.mockImplementation(async () => {
      throw new ApiError(404, '资产不存在或不可读：bad_asset')
    })
    renderAssetDetail('/assets/bad_asset')

    expect(await screen.findByText('资产详情加载失败')).toBeInTheDocument()
    expect(screen.getByText('资产不存在或不可读：bad_asset')).toBeInTheDocument()
  })

  it('非 404 加载失败：整页错误提示（透出错误文案）', async () => {
    mockedApiFetch.mockImplementation(async () => {
      throw new Error('后端不可用')
    })
    renderAssetDetail()

    expect(await screen.findByText('资产详情加载失败')).toBeInTheDocument()
    expect(screen.getByText('后端不可用')).toBeInTheDocument()
  })

  it('duration 缺失：时间轴回落场景最大结束毫秒为宽度基准（不崩）', async () => {
    mockedApiFetch.mockImplementation(async () => ({
      ...CONTENT,
      asset: { ...CONTENT.asset, duration_ms: null },
    }))
    renderAssetDetail()

    await screen.findByText('婚礼现场，家族成员悉数登场。')
    const timeline = screen.getByTestId('scene-timeline')
    const s2 = within(timeline).getByText('s2') as HTMLElement
    // s1 占 60/180、s2 占 120/180（回落基准 = 场景最大结束毫秒）
    expect(s2.style.width).toBe('66.66666666666666%')
    expect((within(timeline).getByText('s1') as HTMLElement).style.width).toBe('33.33333333333333%')
  })
})
