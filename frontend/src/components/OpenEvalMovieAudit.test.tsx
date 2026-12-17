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

it('最终去向展示判重目标、聚类样本数、簇代表及一阶段全片挂载样本数', () => {
  const base = { desc: '释义', dir_path: '情感氛围', scenes: ['s1'], reason: '依据' }
  render(
    <OpenGenerationAudit
      audit={{
        version: 'open-v1-rewrite',
        asset_id: 'a',
        timing: {
          stages_ms: { film_references: 180, web_derived: 1230, web_generic: 2450 },
          model_calls: [],
        },
        params: {
          modalities: ['script'],
          generation_batch: { scenes: 1, directories: 1 },
          web_memes_enabled: false,
          web_derived_budget: 5,
          web_generic_budget: 5,
          film_references_count: 2,
        },
        stage1: {},
        stage2: {
          film_references: [
            { asset_id: 'tt1', title: '星际穿越', similarity: 0.86, tags_by_dir: { d1: ['硬科幻', '太空'] } },
            { asset_id: 'tt2', title: '火星救援', similarity: 0.79, tags_by_dir: { d1: ['绝境求生'] } },
          ],
        },
        web_search: {},
        candidates: [
          { ...base, candidate_id: 'c1', tag: '绝境求生', source: 'stage1', level: 'scene' },
          { ...base, candidate_id: 'c2', tag: '绝处逢生', source: 'stage1', level: 'scene' },
          { ...base, candidate_id: 'c3', tag: '太空求生', source: 'stage1', level: 'scene' },
          { ...base, candidate_id: 'c4', tag: '孤独感', source: 'stage1', level: 'scene' },
          { ...base, candidate_id: 'c7', tag: '失重', source: 'stage1', level: 'scene' },
          { ...base, candidate_id: 'c5', tag: '紧张', source: 'stage2', level: 'content' },
          { ...base, candidate_id: 'c6', tag: '窒息感', source: 'web_generic', level: 'content' },
        ],
        dropped: [
          {
            candidate_id: 'c2',
            tag: '绝处逢生',
            stage: 'clustering',
            representative: 'c1',
            why: '非簇代表',
          },
          {
            candidate_id: 'c3',
            tag: '太空求生',
            stage: 'clustering',
            representative: 'c1',
            why: '非簇代表',
          },
          {
            candidate_id: 'c4',
            tag: '孤独感',
            stage: 'clustering',
            representative: 'c4',
            why: '一阶段全片级挂载要求簇内至少 3 个样本',
          },
          {
            candidate_id: 'c7',
            tag: '失重',
            stage: 'clustering',
            why: '未归入有效簇',
            noise_samples: 2,
          },
          {
            candidate_id: 'c5',
            tag: '紧张',
            stage: 'semantic_dedup',
            kept: 'c6',
            kept_tag: '窒息感',
            why: '语义判重淘汰',
          },
        ],
        accepted: [
          {
            candidate_id: 'c1',
            candidate: '绝境求生',
            tag: '绝境求生',
            target_id: 'a',
            target_type: 'content',
            evidence: ['s1', 's2'],
          },
          {
            candidate_id: 'c6',
            candidate: '窒息感',
            tag: '窒息感',
            target_id: 'a',
            target_type: 'content',
            evidence: ['s1', 's2'],
          },
        ],
        judge: {},
        clustering: {
          noise_by_candidate: { c7: 2 },
          clusters: [
            { representative: 'c1', members: ['c1', 'c2', 'c3'], noise: false },
            { representative: 'c4', members: ['c4'], noise: false },
          ],
        },
        semantic_dedup: {},
        library: {},
        directory_paths: {},
      }}
    />,
  )
  expect(screen.getByText('绝境求生 · 全片 · 簇内 3 个样本')).toBeInTheDocument()
  expect(screen.getAllByText('非簇代表（代表「绝境求生」，簇内 3 个样本）')).toHaveLength(2)
  expect(
    screen.getByText('一阶段全片级挂载要求簇内至少 3 个样本（实际 1 个样本）'),
  ).toBeInTheDocument()
  expect(screen.getByText('未归入有效簇（2 个噪声样本）')).toBeInTheDocument()
  expect(screen.getByText('语义判重淘汰（并入「窒息感」）')).toBeInTheDocument()
  expect(screen.getByText('窒息感 · 全片')).toBeInTheDocument()
  expect(screen.getByText('相似参考检索')).toBeInTheDocument()
  expect(screen.getByText('180 ms')).toBeInTheDocument()
  expect(screen.getByText('衍生梗搜索')).toBeInTheDocument()
  expect(screen.getByText('1.23 秒')).toBeInTheDocument()
  expect(screen.getByText('通用热梗搜索')).toBeInTheDocument()
  expect(screen.getByText('2.45 秒')).toBeInTheDocument()
  expect(
    screen.getByText('2 部 · 《星际穿越》（相似度 0.86 · 2 个参考标签）、《火星救援》（相似度 0.79 · 1 个参考标签）'),
  ).toBeInTheDocument()
})

it('聚类后区分待评分代表和未送评成员，样本数可以大于去重后的成员数', () => {
  render(
    <OpenGenerationAudit
      audit={{
        version: 'open-v1-rewrite',
        asset_id: 'tt1',
        stage: 'judging',
        params: {
          cluster_before_judge: true,
          modalities: ['script'],
          generation_batch: { scenes: 1, directories: 4 },
          web_memes_enabled: false,
          web_derived_budget: 5,
          web_generic_budget: 5,
        },
        timing: { stages_ms: { stage1: 1200, stage2: 800 }, model_calls: [] },
        stage1: { raw_items: 5, merged_items: 2 },
        stage2: {},
        web_search: {},
        candidates: [
          {
            candidate_id: 'c1',
            tag: '太空失重',
            desc: '微重力漂浮',
            dir_path: '内容类标签/题材类型',
            scenes: ['scene_001'],
            reason: '太空港失重场景',
            source: 'stage1',
            level: 'scene',
          },
          { candidate_id: 'c2', tag: '失重漂浮', desc: '', dir_path: '题材类型', scenes: ['s1'],
            reason: '', source: 'stage1', level: 'scene' },
        ],
        judge: { input_ids: ['c1'] },
        accepted: [],
        dropped: [{ candidate_id: 'c2', tag: '失重漂浮', stage: 'clustering', why: '非簇代表' }],
        clustering: { clusters: [{ representative: 'c1', members: ['c1', 'c2'], size: 5, noise: false }] },
        semantic_dedup: {},
        library: {},
        directory_paths: {},
      }}
    />,
  )
  expect(screen.getByText(/聚类已完成，正在对 1 个候选进行生产评分/)).toBeInTheDocument()
  expect(screen.getByText('未送评 · 非簇代表（代表「太空失重」，簇内 5 个样本）')).toBeInTheDocument()
  expect(screen.getByText('太空失重')).toBeInTheDocument()
  expect(screen.getByText('待评分')).toBeInTheDocument()
})

it('展示角色生成审计、角色来源和角色目标名称（缺失姓名回退 ID）', () => {
  render(
    <OpenGenerationAudit
      audit={{
        version: 'open-v1-rewrite',
        asset_id: 'tt_char',
        timing: { stages_ms: { character: 640 }, model_calls: [] },
        params: {
          cluster_before_judge: true,
          modalities: ['script'],
          generation_batch: { scenes: 1, directories: 3, characters: 2 },
          web_memes_enabled: false,
          web_derived_budget: 5,
          web_generic_budget: 5,
        },
        stage1: {},
        stage2: {},
        character: {
          eligible_characters: 2,
          sent_characters: 2,
          items: 2,
          requests: [
            {
              batch: 1,
              characters: [{ index: 1, character_id: 'C01', name: '林舟' }],
              scenes: ['S01', 'S02'],
              directories: ['人物/性格特征'],
              items: 2,
            },
          ],
        },
        web_search: {},
        candidates: [
          {
            candidate_id: 'character-1-0',
            tag: '重信守诺',
            desc: '兑现承诺',
            dir_path: '人物/性格特征',
            scenes: ['S01', 'S02'],
            reason: '两场履约',
            source: 'character',
            level: 'character',
          },
          {
            candidate_id: 'character-1-1',
            tag: '细致严谨',
            desc: '反复核实',
            dir_path: '人物/性格特征',
            scenes: ['S01', 'S02'],
            reason: '两次核单',
            source: 'character',
            level: 'character',
          },
        ],
        judge: {},
        accepted: [
          {
            candidate_id: 'character-1-0',
            candidate: '重信守诺',
            tag: '重信守诺',
            target_type: 'character',
            target_id: 'C01',
            target_name: '林舟',
            evidence: ['S01', 'S02'],
            candidate_sources: ['character'],
          },
          {
            candidate_id: 'character-1-1',
            candidate: '细致严谨',
            tag: '细致严谨',
            target_type: 'character',
            target_id: 'C02',
            evidence: ['S01', 'S02'],
            candidate_sources: ['character'],
          },
        ],
        dropped: [],
        clustering: {},
        semantic_dedup: {},
        library: {},
        directory_paths: {},
      }}
    />,
  )
  expect(screen.getByText('合格 2 人 · 送模 2 人 · 2 条')).toBeInTheDocument()
  expect(screen.getByText(/重信守诺 · 角色级 · 林舟（C01）/)).toBeInTheDocument()
  expect(screen.getByText(/细致严谨 · 角色级 · C02/)).toBeInTheDocument()
  expect(screen.getAllByText('角色生成').length).toBeGreaterThanOrEqual(2)
})
