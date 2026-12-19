import { render, screen, within } from '@testing-library/react'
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

