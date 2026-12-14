import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import { OpenGenerationAudit } from './OpenEvalMovieAudit'

it('按内部身份区分同名候选和双路结果', () => {
  const fields = { tag: '台词梗', desc: '释义', dir_path: '热梗', scenes: [], reason: '依据' }
  render(
    <OpenGenerationAudit
      audit={{
        version: 'open-v1-rewrite',
        asset_id: 'a',
        timing: { stages_ms: {}, model_calls: [] },
        params: {
          modalities: ['script'],
          generation_batch: { scenes: 1, directories: 1 },
          web_memes_enabled: true,
          web_derived_budget: 5,
          web_generic_budget: 5,
        },
        stage1: {},
        stage2: {},
        web_search: {
          derived: { status: 'completed', budget: 5, submitted: 1, trace: {} },
          generic: { status: 'timeout', budget: 5, submitted: 0, trace: {} },
        },
        candidates: [
          { ...fields, candidate_id: '1', source: 'stage1', level: 'scene' },
          { ...fields, candidate_id: '2', source: 'web_derived', level: 'scene' },
        ],
        dropped: [{ candidate_id: '1', tag: '台词梗', stage: 'clustering', why: '样本不足' }],
        accepted: [
          {
            candidate_id: '2',
            candidate: '台词梗',
            tag: '台词梗',
            target_id: 's1',
            target_type: 'scene',
            evidence: ['s1'],
          },
        ],
        judge: {},
        clustering: {},
        semantic_dedup: {},
        library: {},
        directory_paths: {},
      }}
    />,
  )
  expect(screen.getByText('样本不足')).toBeInTheDocument()
  expect(screen.getByText(/台词梗 · s1/)).toBeInTheDocument()
  expect(screen.getByText(/超时 · 预算 5 次/)).toBeInTheDocument()
})
