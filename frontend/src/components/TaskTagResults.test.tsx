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
  web_memes: [],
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
})
