import { fireEvent, render, screen, within } from '@testing-library/react'
import TaskTagResults from './TaskTagResults'
import type { GenerationRunResult } from '../api/generationRuns'

const baseResult: GenerationRunResult = {
  asset_id: 'movie_001', asset_name: '示例电影', origin: 'catalog',
  tag_id: 'tag_g_00', tag_name: '类型标签0', candidate_type: null,
  candidate_description: null, relevance_score: null, confidence: 0.8,
  evidence: [], level: 'film', dir_id: 'dir_genre',
  target_type: 'content', target_id: 'movie_001', alias_name: null,
  generation_reason: null, evidence_scores: null, candidate_sources: [],

}

const sceneResult: GenerationRunResult = {
  ...baseResult,
  tag_id: 'tag_s_00', tag_name: '高速追车戏', target_type: 'scene', target_id: 'scene_001',
}

const characterResult: GenerationRunResult = {
  ...baseResult,
  tag_id: 'tag_c_00', tag_name: '重信守诺', target_type: 'character', target_id: 'C01',
}

describe('TaskTagResults closed 三块列表（v17）', () => {
  it('closed 模式分内容级/场景级/角色级三块独立列表，块标题计数', () => {
    render(
      <TaskTagResults
        mode="closed"
        levels={['content', 'scene', 'character']}
        results={[baseResult, sceneResult, characterResult]}
      />,
    )
    const contentBlock = screen.getByTestId('closed-scope-content')
    const sceneBlock = screen.getByTestId('closed-scope-scene')
    const characterBlock = screen.getByTestId('closed-scope-character')
    expect(within(contentBlock).getByText('内容级标签（1）')).toBeInTheDocument()
    expect(within(sceneBlock).getByText('场景级标签（1）')).toBeInTheDocument()
    expect(within(characterBlock).getByText('角色级标签（1）')).toBeInTheDocument()
  })

  it('closed 三块均无粒度列；场景块带场景 id 列、角色块带角色 id 列', () => {
    render(
      <TaskTagResults
        mode="closed"
        levels={['content', 'scene', 'character']}
        results={[baseResult, sceneResult, characterResult]}
      />,
    )
    expect(screen.queryByText('粒度')).not.toBeInTheDocument()
    expect(screen.getByText('场景 id')).toBeInTheDocument()
    expect(screen.getByText('角色 id')).toBeInTheDocument()
    expect(screen.getByText('scene_001')).toBeInTheDocument()
    expect(screen.getByText('C01')).toBeInTheDocument()
  })

  it('未勾选的粒度整块不渲染', () => {
    render(
      <TaskTagResults
        mode="closed"
        levels={['content']}
        results={[baseResult, sceneResult, characterResult]}
      />,
    )
    expect(screen.getByTestId('closed-scope-content')).toBeInTheDocument()
    expect(screen.queryByTestId('closed-scope-scene')).not.toBeInTheDocument()
    expect(screen.queryByTestId('closed-scope-character')).not.toBeInTheDocument()
  })

  it('勾选但无该粒度标签输出的块不渲染', () => {
    render(
      <TaskTagResults
        mode="closed"
        levels={['content', 'scene', 'character']}
        results={[baseResult]}
      />,
    )
    expect(screen.getByTestId('closed-scope-content')).toBeInTheDocument()
    expect(screen.queryByTestId('closed-scope-scene')).not.toBeInTheDocument()
    expect(screen.queryByTestId('closed-scope-character')).not.toBeInTheDocument()
  })

  it('levels 缺省（旧 run）视为全三开', () => {
    render(<TaskTagResults mode="closed" results={[baseResult, sceneResult]} />)
    expect(screen.getByTestId('closed-scope-content')).toBeInTheDocument()
    expect(screen.getByTestId('closed-scope-scene')).toBeInTheDocument()
    expect(screen.queryByTestId('closed-scope-character')).not.toBeInTheDocument()
  })

  it('closed 保留生成原因列与场景证据列', () => {
    render(
      <TaskTagResults
        mode="closed"
        levels={['content']}
        results={[{ ...baseResult, generation_reason: '叙事节奏与人物弧光' }]}
      />,
    )
    expect(screen.getByText('生成原因')).toBeInTheDocument()
    expect(screen.getByText('场景证据')).toBeInTheDocument()
    expect(screen.getByText('叙事节奏与人物弧光')).toBeInTheDocument()
  })

  it('置信度 null 显示"暂无"、有值显示两位小数', () => {
    const { rerender } = render(
      <TaskTagResults mode="closed" results={[{ ...baseResult, confidence: null }]} />,
    )
    expect(screen.getByText('暂无')).toBeInTheDocument()
    rerender(
      <TaskTagResults mode="closed" results={[{ ...baseResult, confidence: 0.8 }]} />,
    )
    expect(screen.getByText('0.80')).toBeInTheDocument()
  })

  it('open 模式仍为单表（粒度列等行为不变）', () => {
    render(
      <TaskTagResults
        mode="open"
        results={[
          { ...baseResult, tag_name: '剧情反转', target_type: 'scene', target_id: 'scene_001' },
        ]}
      />,
    )
    expect(screen.getByText('粒度')).toBeInTheDocument()
    expect(screen.queryByTestId('closed-scope-content')).not.toBeInTheDocument()
    expect(screen.getByText('单场景')).toBeInTheDocument()
    expect(screen.getByText('scene_001')).toBeInTheDocument()
  })

  it('角色级标签展示角色姓名与 ID（缺失姓名回退 ID），不作为场景链接', () => {
    render(
      <TaskTagResults
        mode="open"
        results={[
          {
            ...baseResult,
            tag_name: '重信守诺',
            target_type: 'character',
            target_id: 'C01',
            target_name: '林舟',
            candidate_sources: ['character'],
          },
          {
            ...baseResult,
            tag_name: '细致严谨',
            target_type: 'character',
            target_id: 'C02',
            candidate_sources: ['character'],
          },
        ]}
      />,
    )
    expect(screen.getByText('角色级 · 林舟（C01）')).toBeInTheDocument()
    expect(screen.getByText('角色级 · C02')).toBeInTheDocument()
    expect(screen.getAllByText('角色生成')).toHaveLength(2)
  })
})

describe('TaskTagResults 开放模式挂载层级筛选', () => {
  const multiLevelResults: GenerationRunResult[] = [
    { ...baseResult, tag_name: '全片标签', target_type: 'content', target_id: 'movie_001' },
    { ...baseResult, tag_name: '场景标签', target_type: 'scene', target_id: 'scene_001' },
    {
      ...baseResult,
      tag_name: '角色标签',
      target_type: 'character',
      target_id: 'C01',
      target_name: '林舟',
      candidate_sources: ['character'],
    },
  ]

  it('包含多种层级时展示筛选下拉并可按全片级/场景级/角色级过滤', async () => {
    render(<TaskTagResults mode="open" results={multiLevelResults} />)
    const filter = screen.getByRole('combobox', { name: '挂载层级筛选' })
    expect(filter).toBeInTheDocument()
    expect(screen.getByText('全片标签')).toBeInTheDocument()
    expect(screen.getByText('场景标签')).toBeInTheDocument()
    expect(screen.getByText('角色标签')).toBeInTheDocument()

    // 切到场景级
    fireEvent.mouseDown(filter)
    fireEvent.click(await screen.findByTitle('场景级'))
    expect(screen.queryByText('全片标签')).not.toBeInTheDocument()
    expect(screen.getByText('场景标签')).toBeInTheDocument()
    expect(screen.queryByText('角色标签')).not.toBeInTheDocument()

    // 切到角色级
    fireEvent.mouseDown(filter)
    fireEvent.click(await screen.findByTitle('角色级'))
    expect(screen.queryByText('全片标签')).not.toBeInTheDocument()
    expect(screen.queryByText('场景标签')).not.toBeInTheDocument()
    expect(screen.getByText('角色标签')).toBeInTheDocument()

    // 切到全片级
    fireEvent.mouseDown(filter)
    fireEvent.click(await screen.findByTitle('全片级'))
    expect(screen.getByText('全片标签')).toBeInTheDocument()
    expect(screen.queryByText('场景标签')).not.toBeInTheDocument()
    expect(screen.queryByText('角色标签')).not.toBeInTheDocument()

    // 切回全部层级
    fireEvent.mouseDown(filter)
    fireEvent.click(await screen.findByTitle('全部层级（3）'))
    expect(screen.getByText('全片标签')).toBeInTheDocument()
    expect(screen.getByText('场景标签')).toBeInTheDocument()
    expect(screen.getByText('角色标签')).toBeInTheDocument()
  })

  it('单一层级或非开放模式时不展示挂载层级筛选', () => {
    const { rerender } = render(
      <TaskTagResults
        mode="open"
        results={[{ ...baseResult, tag_name: '仅全片', target_type: 'content' }]}
      />,
    )
    expect(screen.queryByRole('combobox', { name: '挂载层级筛选' })).not.toBeInTheDocument()

    rerender(<TaskTagResults mode="closed" results={multiLevelResults} />)
    expect(screen.queryByRole('combobox', { name: '挂载层级筛选' })).not.toBeInTheDocument()
  })
})

describe('TaskTagResults 联网搜索模式', () => {
  it('联网搜索模式：标签列只有标签名，证据列标题为检索资料', async () => {
    render(<TaskTagResults mode="websearch"
                           results={[{
                             ...baseResult,
                             candidate_description: '理由甲',
                             generation_reason: '理由甲',
                             evidence: [
                               {
                                 scene_id: 'web1',
                                 start_ms: 0,
                                 end_ms: 0,
                                 url: 'https://example.com/oscar',
                                 description: '获第45届奥斯卡最佳影片奖',
                               },
                             ],
                           }]} />)
    expect(screen.getByRole('columnheader', { name: '检索资料' })).toBeInTheDocument()
    expect(screen.queryByRole('columnheader', { name: '场景证据' })).not.toBeInTheDocument()
    // 标签列不渲染释义第二行：「理由甲」全文只出现一次（生成原因列）
    expect(screen.getAllByText('理由甲')).toHaveLength(1)

    // 证据入口按钮与抽屉内标题统一「检索资料」口径（其他模式仍是「场景证据」）
    fireEvent.click(screen.getByRole('button', { name: '查看类型标签0的 1 条检索资料' }))
    const drawer = await screen.findByRole('dialog')
    expect(within(drawer).getByText('检索资料（1）')).toBeInTheDocument()
    expect(within(drawer).getByRole('region', { name: '检索资料' })).toBeInTheDocument()
    expect(within(drawer).queryByText(/场景证据/)).not.toBeInTheDocument()
  })
})

