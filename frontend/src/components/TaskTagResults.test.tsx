import { render, screen } from '@testing-library/react'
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

describe('TaskTagResults 置信度列', () => {
  it('confidence 为 null 时显示"暂无"', () => {
    render(<TaskTagResults mode="closed"
                           results={[{ ...baseResult, confidence: null }]} />)
    expect(screen.getByText('暂无')).toBeInTheDocument()
  })

  it('confidence 有值时显示两位小数', () => {
    render(<TaskTagResults mode="closed"
                           results={[{ ...baseResult, confidence: 0.8 }]} />)
    expect(screen.getByText('0.80')).toBeInTheDocument()
  })

  it('场景级标签展示实际挂载场景 ID', () => {
    render(
      <TaskTagResults
        mode="open"
        results={[
          { ...baseResult, tag_name: '剧情反转', target_type: 'scene', target_id: 'scene_001' },
          { ...baseResult, tag_name: '剧情反转', target_type: 'scene', target_id: 'scene_002' },
        ]}
      />,
    )
    expect(screen.getAllByText('单场景')).toHaveLength(2)
    expect(screen.getByText('scene_001')).toBeInTheDocument()
    expect(screen.getByText('scene_002')).toBeInTheDocument()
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
