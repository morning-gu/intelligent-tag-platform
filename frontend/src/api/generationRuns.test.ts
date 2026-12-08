// 生成 run API 契约测试（数据层重构 Task 12）：mock apiFetch 断言 runs
// 端点族的路径/方法/载荷与响应映射（类型形状与后端
// tagplatform/orchestration/generation_runs.py 的请求/响应模型一致）；
// results 行类型编译期钉死「无任何审核字段」（审核口径在 /review 与
// /asset-tags/*，本端点只透出生成产出正典）。
import { afterEach, beforeEach, describe, expect, expectTypeOf, it, vi } from 'vitest'
import { apiFetch } from './client'
import {
  getRun,
  getRunResults,
  listRuns,
  runFileUrl,
  startGenerationRun,
  type GenerationRunResult,
} from './generationRuns'

vi.mock('./client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./client')>()
  return { ...actual, apiFetch: vi.fn() }
})

const mockedApiFetch = vi.mocked(apiFetch)

beforeEach(() => {
  mockedApiFetch.mockReset()
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('runs 端点族契约', () => {
  it('listRuns：GET /api/v1/generation/runs（磁盘 meta 扫描，最新在前）', async () => {
    mockedApiFetch.mockResolvedValue([] as never)

    await listRuns()

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/generation/runs')
  })

  it('getRun：GET /api/v1/generation/runs/{run_id}（meta + progress 尾部 + open 审计）', async () => {
    const detail = {
      run_id: 'run-20261208-120000-ab12',
      status: 'succeeded',
      mode: 'open',
      progress: [],
    }
    mockedApiFetch.mockResolvedValue(detail as never)

    const result = await getRun('run-20261208-120000-ab12')

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/generation/runs/run-20261208-120000-ab12')
    expect(result).toBe(detail)
  })

  it('getRunResults：GET /api/v1/generation/runs/{run_id}/results（响应无任何审核字段）', async () => {
    const rows = [
      {
        asset_id: 'tt0068646',
        asset_name: '教父',
        origin: 'generated',
        tag_name: '家族权力更迭',
        confidence: 0.9,
        evidence: [{ scene_id: 's1', start_ms: 0, end_ms: 1000, description: '书房对话' }],
      },
    ]
    mockedApiFetch.mockResolvedValue(rows as never)

    const result = await getRunResults('run-20261208-120000-ab12')

    expect(mockedApiFetch).toHaveBeenCalledWith(
      '/api/v1/generation/runs/run-20261208-120000-ab12/results',
    )
    expect(result).toBe(rows)
  })

  it('startGenerationRun：POST /api/v1/generation/runs，载荷 JSON 序列化（assets=null 表全部资产）', async () => {
    mockedApiFetch.mockResolvedValue({ run_id: 'run-x', status: 'running' } as never)
    const payload = {
      dataset_root: '/data/MovieTags',
      assets: null,
      mode: 'open',
      policy: { max_tags: 20, min_confidence: 0.5, dir_ids: ['dir_mood'] },
      generation_batch: { scenes: 6, directories: 3 },
      web_memes_enabled: true,
    }

    await startGenerationRun(payload)

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/generation/runs', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  })

  it('startGenerationRun：显式资产子集按原样序列化（null 与列表两态都由后端校验）', async () => {
    mockedApiFetch.mockResolvedValue({ run_id: 'run-y', status: 'succeeded' } as never)

    await startGenerationRun({
      dataset_root: '/data/MovieTags',
      assets: ['tt0068646', 'tt0111161'],
      mode: 'closed',
    })

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/generation/runs', {
      method: 'POST',
      body: JSON.stringify({
        dataset_root: '/data/MovieTags',
        assets: ['tt0068646', 'tt0111161'],
        mode: 'closed',
      }),
    })
  })

  it('runFileUrl：纯路径拼接（产物下载为文件流，不经 apiFetch）', () => {
    const url = runFileUrl('run-20261208-120000-ab12', 'results.json')

    expect(url).toBe('/api/v1/generation/runs/run-20261208-120000-ab12/files/results.json')
    expect(mockedApiFetch).not.toHaveBeenCalled()
  })
})

describe('results 行类型钉死：无任何审核字段', () => {
  // 编译期断言：响应模型的显式列字段（结构保证而非约定）——审核状态
  // （review_status/reviewer_id/review_comment）无容身之处。
  expectTypeOf<GenerationRunResult>().not.toHaveProperty('review_status')
  expectTypeOf<GenerationRunResult>().not.toHaveProperty('reviewer_id')
  expectTypeOf<GenerationRunResult>().not.toHaveProperty('review_comment')

  it('占位用例（类型断言在编译期生效，运行时恒真）', () => {
    expect(true).toBe(true)
  })
})
