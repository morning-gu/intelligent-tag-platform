import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, apiFetch } from '../../api/client'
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
    evidence_sufficiency_score: 0.875,
    evidence_scores: { desc: 5, dialogue: 4 },
    evidence_reasons: { desc: '描述证据', dialogue: '台词证据' },
    semantic_quality_score: 4,
    tag_value_score: 3.8,
    quality_passed: true,
    quality_decision_reason: '达标',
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
  {
    id: 3,
    asset_id: 'tt000006',
    asset_title: '年会不能停',
    tag_id: 'tag-open',
    tag_name: '开放语义',
    origin: 'open',
    mode: 'open',
    tag_type: 'val_fixed',
    confidence: 0.78,
    relevance: 0.82,
    review_status: 'pending',
    target_type: 'scene',
    target_id: 'scene_002',
    dir_id: 'dir-open',
    dir_name: '开放',
    dir_path: '开放',
    evidence: [],
    reviewer_id: null,
    review_comment: null,
    description: '开放语义标签',
    content_relevance_reason: '开放相关',
    semantic_quality_score: 4,
    tag_value_score: 3.8,
    quality_passed: true,
    quality_decision_reason: '开放达标',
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

const ACTION_ITEM: ReviewItem = {
  ...ITEMS[0],
  id: 11,
  tag_id: null,
  tag_name: '年会职场冲突',
  tag_type: null,
  description: null,
  content_relevance_reason: null,
  evidence_sufficiency_score: null,
  evidence_scores: null,
  semantic_quality_score: null,
  tag_value_score: null,
  quality_passed: null,
  quality_decision_reason: null,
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

function mockWorkspaceApis(
  items: ReviewItem[] = ITEMS,
  content: typeof CONTENT_WIRE = CONTENT_WIRE,
) {
  mockedApiFetch.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path.startsWith('/api/v1/review/items')) {
      return { items, total: items.length, page: 1 }
    }
    if (path === '/api/v1/dataset/assets/tt000006') return content
    if (path.startsWith('/api/v1/tags')) {
      return {
        items: [
          {
            id: 'tag-conflict',
            name: '职场冲突',
            kind: 'tag',
            dir_type: null,
            description: '职场冲突题材',
            parent_id: 'dir-work',
            status: 'active',
            has_children: false,
            aliases: [],
          },
        ],
      }
    }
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

function callCount(pathPredicate: (path: string) => boolean): number {
  return mockedApiFetch.mock.calls.filter(([path]) => typeof path === 'string' && pathPredicate(path)).length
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
    expect(screen.getAllByText('职场').length).toBeGreaterThan(0)
    expect(screen.getByText('职场年会故事')).toBeInTheDocument()
    expect(apiFetch).toHaveBeenCalledWith(
      '/api/v1/review/items?asset_id=tt000006&page_size=500&status=pending',
    )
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

  it('shows only the first ten main characters in the content overview', async () => {
    const manyCharacters = Array.from({ length: 12 }, (_, index) => ({
      character_id: `character_${index + 1}`,
      name: `角色${index + 1}`,
      aliases: [],
      description: `第${index + 1}个角色`,
    }))
    const manyCharacterContent = {
      ...CONTENT_WIRE,
      content: {
        ...CONTENT_WIRE.content,
        characters: manyCharacters,
      },
    }
    mockWorkspaceApis(ITEMS, manyCharacterContent)
    renderWorkspace()

    expect(await screen.findByText('角色10')).toBeInTheDocument()
    expect(screen.queryByText('角色11')).not.toBeInTheDocument()
    expect(screen.queryByText('角色12')).not.toBeInTheDocument()
    expect(screen.getByText('角色数').parentElement).toHaveTextContent('12 个')
  })

  it('aggregates scenes from relevance and evidence dimension reasons', async () => {
    const evidenceContent = {
      ...CONTENT_WIRE,
      content: {
        ...CONTENT_WIRE.content,
        scenes: [
          {
            ...CONTENT_WIRE.content.scenes[0],
            scene_id: 'scene_001',
            time_range: { start_ms: 0, end_ms: 100 },
            description: '相关性证据场景',
          },
          {
            ...CONTENT_WIRE.content.scenes[0],
            scene_id: 'scene_002',
            time_range: { start_ms: 100, end_ms: 200 },
            description: '证据充分性场景',
          },
        ],
      },
    }
    const item: ReviewItem = {
      ...ITEMS[0],
      id: 4,
      tag_name: '多场景证据',
      target_type: 'scene',
      target_id: 'scene_002',
      evidence: [
        {
          scene_id: 'scene_001',
          start_ms: 0,
          end_ms: 100,
          description: '相关性引用 scene_001',
        },
      ],
      content_relevance_reason: '相关性引用 scene_001',
      evidence_reasons: {
        desc: '场景描述引用 scene_002',
        dialogue: '场景台词引用 scene_002',
      },
    }
    mockWorkspaceApis([item], evidenceContent)
    renderWorkspace()

    await screen.findByText('scene_001')
    fireEvent.click(screen.getByRole('button', { name: /场景视图/ }))
    await screen.findAllByText('scene_002')
    await screen.findAllByText('多场景证据')

    const evidenceSection = screen.getByText('标签证据').closest('.crw-evidence-section')
    expect(evidenceSection).not.toBeNull()
    expect(within(evidenceSection as HTMLElement).getByText('2 条')).toBeInTheDocument()
    expect(within(evidenceSection as HTMLElement).getAllByText('scene_001')).toHaveLength(1)
    expect(within(evidenceSection as HTMLElement).getAllByText('scene_002')).toHaveLength(1)
  })

  it('scene and character navigation only show targets with tags', async () => {
    const navigationContent = {
      ...CONTENT_WIRE,
      content: {
        ...CONTENT_WIRE.content,
        scenes: [
          {
            ...CONTENT_WIRE.content.scenes[0],
            scene_id: 'scene_001',
            time_range: { start_ms: 0, end_ms: 50 },
            description: '无标签场景',
          },
          {
            ...CONTENT_WIRE.content.scenes[0],
            scene_id: 'scene_002',
            time_range: { start_ms: 50, end_ms: 100 },
            description: '有标签场景',
          },
        ],
        characters: [
          {
            character_id: 'character_0001',
            name: '胡建林',
            aliases: [],
            description: '无标签角色',
          },
          {
            character_id: 'character_0002',
            name: '马杰',
            aliases: [],
            description: '有标签角色',
          },
        ],
      },
    }
    const taggedCharacterItem: ReviewItem = {
      ...ITEMS[0],
      id: 5,
      tag_name: '马杰标签',
      description: '马杰标签描述',
      target_type: 'character',
      target_id: 'character_0002',
    }
    mockWorkspaceApis([ITEMS[1], taggedCharacterItem], navigationContent)
    renderWorkspace()

    fireEvent.click(await screen.findByRole('button', { name: /场景视图/ }))
    expect(await screen.findAllByText('会议室交锋')).not.toHaveLength(0)
    expect(screen.queryByText('scene_001')).not.toBeInTheDocument()
    expect(screen.getAllByText('scene_002')).not.toHaveLength(0)

    fireEvent.click(screen.getByRole('button', { name: /角色视图/ }))
    expect(await screen.findAllByText('马杰标签')).not.toHaveLength(0)
    expect(screen.queryByText('胡建林')).not.toBeInTheDocument()
    expect(screen.getByText('马杰')).toBeInTheDocument()
  })

  it('scene view filters tags by target scene', async () => {
    mockWorkspaceApis()
    renderWorkspace()

    await screen.findByText('职场题材')
    fireEvent.click(screen.getByRole('button', { name: /场景视图/ }))
    fireEvent.click(screen.getByText('scene_002'))

    expect(screen.queryByText('职场')).not.toBeInTheDocument()
    expect(screen.getAllByText('会议室交锋').length).toBeGreaterThan(0)
  })

  it('character view filters tags by target character', async () => {
    mockWorkspaceApis([...ITEMS, CHARACTER_ITEM])
    renderWorkspace()

    await screen.findByText('职场题材')
    fireEvent.click(screen.getByRole('button', { name: /角色视图/ }))
    fireEvent.click(screen.getByText('胡建林'))

    expect(screen.queryByText('职场')).not.toBeInTheDocument()
    expect(screen.getByText('人物性格标签')).toBeInTheDocument()
  })

  it('shows historical fallback for null detail fields', async () => {
    mockWorkspaceApis([{ ...ITEMS[0], description: null }])
    renderWorkspace()

    expect(await screen.findByText('历史数据未留痕')).toBeInTheDocument()
  })

  it('requests only pending rows for the review workspace', async () => {
    mockWorkspaceApis()
    renderWorkspace()

    await screen.findByText('职场题材')
    expect(apiFetch).toHaveBeenCalledWith(
      '/api/v1/review/items?asset_id=tt000006&page_size=500&status=pending',
    )
  })

  it('submits modify and merge through the shared review dialogs', async () => {
    mockWorkspaceApis([ACTION_ITEM])
    renderWorkspace()

    await screen.findAllByText('年会职场冲突')
    fireEvent.click(screen.getByRole('button', { name: /^修\s*改$/ }))
    const nameInput = await screen.findByLabelText('候选名')
    expect(nameInput).toHaveValue('年会职场冲突')
    fireEvent.change(nameInput, { target: { value: '职场年会冲突' } })
    fireEvent.change(screen.getByLabelText('候选描述'), { target: { value: '年会引发的职场冲突' } })
    await confirmLatestPopover()

    await waitFor(() => expect(postedReviewBody(11)).toBe(JSON.stringify({
      action: 'modify',
      payload: {
        candidate_name: '职场年会冲突',
        candidate_description: '年会引发的职场冲突',
      },
    })))
    await waitFor(() => expect(reviewItemCalls()).toHaveLength(2))

    fireEvent.click(screen.getByRole('button', { name: /^合\s*并$/ }))
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith(
      '/api/v1/tags?kind=tag&limit=20',
    ))
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '搜索标准标签' }))
    fireEvent.click(await screen.findByText('职场冲突', { selector: '.ant-select-item-option-content' }))
    await confirmLatestPopover()

    await waitFor(() => expect(postedReviewBody(11)).toBe(JSON.stringify({
      action: 'merge',
      payload: { merge_to_tag_id: 'tag-conflict' },
    })))
    await waitFor(() => expect(reviewItemCalls()).toHaveLength(3))
  })

  it('handles a 409 conflict by reloading both datasets and showing dedicated feedback', async () => {
    mockWorkspaceApis()
    mockedApiFetch.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path.startsWith('/api/v1/review/items')) return { items: ITEMS, total: ITEMS.length, page: 1 }
      if (path === '/api/v1/dataset/assets/tt000006') return CONTENT_WIRE
      if (init?.method === 'POST' && /^\/api\/v1\/asset-tags\/\d+\/review$/.test(path)) {
        throw new ApiError(409, '该标签已被处理')
      }
      throw new Error(`unexpected request: ${path}`)
    })
    renderWorkspace()

    await screen.findByText('职场题材')
    fireEvent.click(screen.getByRole('button', { name: /^通\s*过$/ }))
    await confirmLatestPopover()

    expect(await screen.findByText('该标签已被他人处理，已刷新最新状态')).toBeInTheDocument()
    await waitFor(() => expect(reviewItemCalls()).toHaveLength(2))
    await waitFor(() => expect(callCount((path) => path === '/api/v1/dataset/assets/tt000006')).toBe(2))
  })

  it('shows evidence reasons and hides dimensions outside the tag mode', async () => {
    mockWorkspaceApis()
    renderWorkspace()

    expect(await screen.findByText('职场题材')).toBeInTheDocument()
    expect(screen.queryByText(/当前标签/)).toBeNull()
    const profile = screen.getByText('职场题材').closest('.crw-tag-profile')
    expect(profile).not.toBeNull()
    expect(profile).toHaveTextContent('职场')
    expect(profile).toHaveTextContent('题材')
    expect(screen.queryByText('标签描述')).toBeNull()
    const reasonLabel = screen.getByText('内容相关原因')
    const reason = reasonLabel.closest('.crw-tag-reason')
    expect(reason?.querySelector('p')).toHaveTextContent('相关')
    const scores = screen.getByText('置信度').closest('.crw-tag-scores')
    const position = scores?.compareDocumentPosition(reasonLabel) ?? 0
    expect(position & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    const analysis = reasonLabel.closest('.crw-tag-analysis')
    expect(screen.getByText('证据明细评分').closest('.crw-tag-analysis')).toBe(analysis)
    const selectedCard = profile?.closest('.crw-selected-tag')
    expect(selectedCard).not.toBeNull()
    expect(selectedCard).not.toHaveTextContent('审核留痕')
    expect(selectedCard).not.toHaveTextContent('证据充分性')
    expect(selectedCard).not.toHaveTextContent('闭环')
    expect(selectedCard).not.toHaveTextContent('整片')
    expect(screen.queryByText('证据充分性')).toBeNull()
    expect(screen.getByText('场景描述(5): 描述证据')).toBeInTheDocument()
    expect(screen.getByText('场景台词(4): 台词证据')).toBeInTheDocument()
    expect(screen.queryByText('语义质量')).toBeNull()
    expect(screen.queryByText('标签价值')).toBeNull()
    expect(screen.queryByText('质量决策')).toBeNull()
    expect(screen.queryByText('质量决策理由')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /场景视图/ }))
    const openTagButton = await screen.findByRole('button', { name: /开放语义/ })
    fireEvent.click(openTagButton)
    expect(screen.queryByText('证据充分性')).toBeNull()
    expect(screen.queryByText('证据明细评分')).toBeNull()
    expect(screen.getByText('语义质量').parentElement).toHaveTextContent('4 / 5')
    expect(screen.getByText('标签价值').parentElement).toHaveTextContent('3.8 / 5')
    expect(screen.getByText('质量决策').parentElement).toHaveTextContent('通过')
    expect(screen.getByText('质量决策理由').parentElement).toHaveTextContent('开放达标')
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
    const firstReviewPath = '/api/v1/review/items?asset_id=tt000006&page_size=500&status=pending'
    const firstAssetPath = '/api/v1/dataset/assets/tt000006'
    const secondReviewPath =
      '/api/v1/review/items?asset_id=tt111111&page_size=500&status=pending'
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
    expect(screen.getByText('第二资产标签描述')).toBeInTheDocument()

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
    expect(screen.getByText('第二资产标签描述')).toBeInTheDocument()
    expect(screen.queryByText('年会不能停')).not.toBeInTheDocument()
    expect(screen.queryByText('职场')).not.toBeInTheDocument()
  })

  it('submits approve and reject actions, then reloads both datasets', async () => {
    mockWorkspaceApis()
    renderWorkspace()

    await screen.findByText('职场题材')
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
