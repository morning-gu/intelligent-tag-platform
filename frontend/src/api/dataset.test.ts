// 数据集浏览 API 契约测试（数据层重构 Task 12）：mock apiFetch 断言
// /dataset 端点族的路径/方法/载荷与响应映射（类型形状与后端
// tagplatform/api/routers/dataset.py + schemas/content.py 的 ContentJSON 一致）。
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiFetch } from './client'
import { getAsset, getDatasetRoot, listAssets, setDatasetRoot } from './dataset'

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

describe('dataset 浏览端点契约', () => {
  it('getDatasetRoot：GET /api/v1/dataset/root（当前生效根与是否默认）', async () => {
    const info = { root: '/data/MovieTags', is_default: true }
    mockedApiFetch.mockResolvedValue(info as never)

    const result = await getDatasetRoot()

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/dataset/root')
    expect(result).toBe(info)
  })

  it('setDatasetRoot：POST /api/v1/dataset/root，body 为 {root}（admin 门槛由后端把守）', async () => {
    mockedApiFetch.mockResolvedValue({ root: '/cache/MovieTags', is_default: false } as never)

    await setDatasetRoot('/cache/MovieTags')

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/dataset/root', {
      method: 'POST',
      body: JSON.stringify({ root: '/cache/MovieTags' }),
    })
  })

  it('listAssets：GET /api/v1/dataset/assets（list[{asset_id, title}]）', async () => {
    const assets = [
      { asset_id: 'tt0068646', title: '教父' },
      { asset_id: 'tt0111161', title: '肖申克的救赎' },
    ]
    mockedApiFetch.mockResolvedValue(assets as never)

    const result = await listAssets()

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/dataset/assets')
    expect(result).toBe(assets)
  })

  it('getAsset：GET /api/v1/dataset/assets/{asset_id}（ContentJSON；无 content.json → 404）', async () => {
    const content = {
      schema_version: '1.0',
      asset: {
        asset_id: 'tt0068646',
        asset_type: 'movie',
        title: '教父',
        duration_ms: 10_800_000,
        video_uri: null,
        parent_id: null,
      },
      content: { summary: '柯里昂家族的权力更迭。', scenes: [], characters: [] },
      metadata: { source: 'upstream', model_version: null, recognition_status: 'done' },
    }
    mockedApiFetch.mockResolvedValue(content as never)

    const result = await getAsset('tt0068646')

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/dataset/assets/tt0068646')
    expect(result).toBe(content)
  })
})
