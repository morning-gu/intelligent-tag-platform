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
})

describe('TaskTagResults 联网搜索模式', () => {
  it('联网搜索模式：标签列只有标签名，证据列标题为检索资料', () => {
    render(<TaskTagResults mode="websearch"
                           results={[{
                             ...baseResult,
                             candidate_description: '理由甲',
                             generation_reason: '理由甲',
                           }]} />)
    expect(screen.getByRole('columnheader', { name: '检索资料' })).toBeInTheDocument()
    expect(screen.queryByRole('columnheader', { name: '场景证据' })).not.toBeInTheDocument()
    // 标签列不渲染释义第二行：「理由甲」全文只出现一次（生成原因列）
    expect(screen.getAllByText('理由甲')).toHaveLength(1)
  })
})
