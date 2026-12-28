import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiFetch } from '../../api/client'
import type { DatasetContent } from '../../api/dataset'
import type { ReviewItem } from '../../api/review'
import ContentReviewWorkspace from './ContentReviewWorkspace'

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return { ...actual, apiFetch: vi.fn() }
})

const mockedApiFetch = vi.mocked(apiFetch)

const ITEMS: ReviewItem[] = [
  {
    id: 1,
    asset_id: 'tt000006',
    asset_title: '年会不能停',
    tag_id: 'tag-work',
    tag_name: '职场',
    origin: 'closed',
    mode: 'closed',
    tag_type: 'val_fixed',
    confidence: 0.82,
    relevance: 0.88,
    review_status: 'pending',
    target_type: 'content',
    target_id: 'tt000006',
    dir_id: 'dir-work',
    dir_name: '题材',
    dir_path: '题材',
    evidence: [],
    reviewer_id: null,
    review_comment: null,
    description: '职场题材',
    content_relevance_reason: '相关',
  },
  {
    id: 2,
    asset_id: 'tt000006',
    asset_title: '年会不能停',
    tag_id: 'tag-meeting',
    tag_name: '会议室交锋',
    origin: 'closed',
    mode: 'closed',
    tag_type: 'val_fixed',
    confidence: 0.75,
    relevance: 0.8,
    review_status: 'pending',
    target_type: 'scene',
    target_id: 'scene_002',
    dir_id: 'dir-scene',
    dir_name: '名场面',
    dir_path: '名场面',
    evidence: [],
    reviewer_id: null,
    review_comment: null,
    description: '会议室交锋',
  },
]

const CHARACTER_ITEM: ReviewItem = {
  ...ITEMS[0],
  id: 3,
  tag_id: 'tag-character',
  tag_name: '耿直打工人',
  description: '人物性格标签',
  target_type: 'character',
  target_id: 'character_0001',
  dir_id: 'dir-character',
  dir_name: '人物',
  dir_path: '人物',
}

const CONTENT: DatasetContent = {
  schema_version: '1.0',
  asset: {
    asset_id: 'tt000006',
    asset_type: 'movie',
    title: '年会不能停',
    duration_ms: 1000,
    video_uri: null,
    parent_id: null,
    language: 'zh-CN',
  },
  content: {
    summary: '职场年会故事',
    scenes: [
      {
        scene_id: 'scene_002',
        start_ms: 0,
        end_ms: 100,
        description: '会议室中发生冲突',
        dialogues: [
          {
            dialogue_id: 'd1',
            speaker: 'character_0001',
            speaker_id: 'character_0001',
            speaker_name: '胡建林',
            text: '这不是我的调令',
            start_ms: 0,
            end_ms: 50,
          },
        ],
      },
    ],
    characters: [
      {
        character_id: 'character_0001',
        name: '胡建林',
        aliases: [],
        description: '标准件厂员工',
      },
    ],
  },
  metadata: {
    source: 'test',
    model_version: null,
    recognition_status: 'ready',
  },
}

const CONTENT_WIRE = {
  ...CONTENT,
  content: {
    ...CONTENT.content,
    scenes: CONTENT.content.scenes.map(({ start_ms, end_ms, ...rest }) => ({
      ...rest,
      time_range: { start_ms, end_ms },
    })),
  },
}

const SECOND_ITEM: ReviewItem = {
  ...ITEMS[0],
  id: 10,
  asset_id: 'tt111111',
  asset_title: '第二资产',
  tag_id: 'tag-second',
  tag_name: '第二资产标签',
  target_id: 'tt111111',
  dir_id: 'dir-second',
  dir_name: '第二目录',
  dir_path: '第二目录',
  description: '第二资产标签描述',
}

const SECOND_CONTENT_WIRE = {
  ...CONTENT_WIRE,
  asset: {
    ...CONTENT_WIRE.asset,
    asset_id: 'tt111111',
    title: '第二资产',
  },
  content: {
    ...CONTENT_WIRE.content,
    summary: '第二资产概要',
    scenes: CONTENT_WIRE.content.scenes.map((scene) => ({
      ...scene,
      scene_id: 'scene_010',
      description: '第二资产场景',
    })),
  },
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

function mockWorkspaceApis(items: ReviewItem[] = ITEMS) {
  mockedApiFetch.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path.startsWith('/api/v1/review/items')) {
      return { items, total: items.length, page: 1 }
    }
    if (path === '/api/v1/dataset/assets/tt000006') return CONTENT_WIRE
    if (
      init?.method === 'POST' &&
      /^\/api\/v1\/asset-tags\/\d+\/review$/.test(path)
    ) {
      return { ok: true }
    }
    throw new Error(`unexpected request: ${path}`)
  })
}

function renderWorkspace() {
  return render(
    <MemoryRouter initialEntries={['/review/assets/tt000006']}>
      <Routes>
        <Route path="/review/assets/:assetId" element={<ContentReviewWorkspace />} />
      </Routes>
    </MemoryRouter>,
  )
}

function reviewItemCalls(): string[] {
  return mockedApiFetch.mock.calls
    .map((call) => call[0])
    .filter((path): path is string =>
      typeof path === 'string' && path.startsWith('/api/v1/review/items'),
    )
}

function postedReviewBody(id: number): string | undefined {
  const calls = mockedApiFetch.mock.calls.filter(
    ([path, init]) =>
      path === `/api/v1/asset-tags/${id}/review` &&
      (init as RequestInit | undefined)?.method === 'POST',
  )
  const call = calls[calls.length - 1]
  return call === undefined ? undefined : String((call[1] as RequestInit).body)
}

async function confirmLatestPopover() {
  const buttons = await screen.findAllByRole('button', { name: /确\s*定/ })
  fireEvent.click(buttons[buttons.length - 1])
}

beforeEach(() => {
  mockedApiFetch.mockReset()
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('ContentReviewWorkspace', () => {
  it('loads review rows and dataset content separately', async () => {
    mockWorkspaceApis()
    renderWorkspace()

    expect(await screen.findByText('年会不能停')).toBeInTheDocument()
    expect(screen.getByText('职场')).toBeInTheDocument()
    expect(screen.getByText('职场年会故事')).toBeInTheDocument()
    expect(apiFetch).toHaveBeenCalledWith('/api/v1/review/items?asset_id=tt000006&page_size=500')
    expect(apiFetch).toHaveBeenCalledWith('/api/v1/dataset/assets/tt000006')
  })

  it('renders keyframes from the dataset API', async () => {
    mockWorkspaceApis()
    renderWorkspace()

    const keyframe = await screen.findByAltText('scene_002 关键帧')
    expect(keyframe).toHaveAttribute(
      'src',
      '/api/v1/dataset/assets/tt000006/scenes/scene_002/keyframe',
    )
  })

  it('scene view filters tags by target scene', async () => {
    mockWorkspaceApis()
    renderWorkspace()

    await screen.findByText('职场')
    fireEvent.click(screen.getByRole('button', { name: /场景视图/ }))
    fireEvent.click(screen.getByText('scene_002'))

    expect(screen.queryByText('职场')).not.toBeInTheDocument()
    expect(screen.getByText('会议室交锋')).toBeInTheDocument()
  })

  it('character view filters tags by target character', async () => {
    mockWorkspaceApis([...ITEMS, CHARACTER_ITEM])
    renderWorkspace()

    await screen.findByText('职场')
    fireEvent.click(screen.getByRole('button', { name: /角色视图/ }))
    fireEvent.click(screen.getByText('胡建林'))

    expect(screen.queryByText('职场')).not.toBeInTheDocument()
    expect(screen.getByText('耿直打工人')).toBeInTheDocument()
  })

  it('shows historical fallback for null detail fields', async () => {
    mockWorkspaceApis()
    renderWorkspace()

    expect(await screen.findByText('历史数据未留痕')).toBeInTheDocument()
  })

  it('ignores a stale asset response after the route changes', async () => {
    const responses = new Map<
      string,
      { promise: Promise<unknown>; resolve: (value: unknown) => void }
    >()
    mockedApiFetch.mockImplementation((path: string) => {
      const existing = responses.get(path)
      if (existing !== undefined) return existing.promise
      const response = deferred<unknown>()
      responses.set(path, response)
      return response.promise
    })
    const firstReviewPath = '/api/v1/review/items?asset_id=tt000006&page_size=500'
    const firstAssetPath = '/api/v1/dataset/assets/tt000006'
    const secondReviewPath = '/api/v1/review/items?asset_id=tt111111&page_size=500'
    const secondAssetPath = '/api/v1/dataset/assets/tt111111'

    render(
      <MemoryRouter initialEntries={['/review/assets/tt000006']}>
        <Routes>
          <Route path="/review/assets/:assetId" element={<ContentReviewWorkspace />} />
        </Routes>
        <Link to="/review/assets/tt111111">切换到第二资产</Link>
      </MemoryRouter>,
    )

    expect(apiFetch).toHaveBeenCalledWith(firstReviewPath)
    expect(apiFetch).toHaveBeenCalledWith(firstAssetPath)
    fireEvent.click(screen.getByText('切换到第二资产'))

    expect(screen.getByTestId('content-review-loading')).toBeInTheDocument()
    expect(screen.queryByText('年会不能停')).not.toBeInTheDocument()
    expect(apiFetch).toHaveBeenCalledWith(secondReviewPath)
    expect(apiFetch).toHaveBeenCalledWith(secondAssetPath)

    responses.get(secondReviewPath)?.resolve({
      items: [SECOND_ITEM],
      total: 1,
      page: 1,
    })
    responses.get(secondAssetPath)?.resolve(SECOND_CONTENT_WIRE)

    expect(await screen.findByText('第二资产')).toBeInTheDocument()
    expect(screen.getByText('第二资产标签')).toBeInTheDocument()

    await act(async () => {
      responses.get(firstReviewPath)?.resolve({ items: ITEMS, total: ITEMS.length, page: 1 })
      responses.get(firstAssetPath)?.resolve(CONTENT_WIRE)
      await Promise.all([
        responses.get(firstReviewPath)?.promise ?? Promise.resolve(),
        responses.get(firstAssetPath)?.promise ?? Promise.resolve(),
      ])
      await Promise.resolve()
    })

    expect(screen.getByText('第二资产')).toBeInTheDocument()
    expect(screen.getByText('第二资产标签')).toBeInTheDocument()
    expect(screen.queryByText('年会不能停')).not.toBeInTheDocument()
    expect(screen.queryByText('职场')).not.toBeInTheDocument()
  })

  it('submits approve and reject actions, then reloads both datasets', async () => {
    mockWorkspaceApis()
    renderWorkspace()

    await screen.findByText('职场')
    fireEvent.click(screen.getByRole('button', { name: /通\s*过/ }))
    await confirmLatestPopover()

    await waitFor(() => expect(postedReviewBody(1)).toBe(JSON.stringify({ action: 'approve' })))
    await waitFor(() => expect(reviewItemCalls()).toHaveLength(2))

    fireEvent.click(screen.getByRole('button', { name: /拒\s*绝/ }))
    await confirmLatestPopover()

    await waitFor(() => expect(postedReviewBody(1)).toBe(JSON.stringify({ action: 'reject' })))
    await waitFor(() => expect(reviewItemCalls()).toHaveLength(3))
    expect(
      mockedApiFetch.mock.calls.filter(([path]) => path === '/api/v1/dataset/assets/tt000006'),
    ).toHaveLength(3)
  })
})
