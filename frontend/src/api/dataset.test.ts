// 数据集浏览 API 契约测试（数据层重构 Task 12）：mock apiFetch 断言
// /dataset 端点族的路径/方法/载荷与响应映射（类型形状与后端
// tagplatform/api/routers/dataset.py + schemas/content.py 的 ContentJSON 一致）。
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiFetch } from './client'
import { getAsset, getDatasetRoot, listAssets, sceneKeyframeUrl, setDatasetRoot } from './dataset'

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
  it('sceneKeyframeUrl builds the dataset endpoint', () => {
    expect(sceneKeyframeUrl('tt000006', 'scene_001')).toBe(
      '/api/v1/dataset/assets/tt000006/scenes/scene_001/keyframe',
    )
  })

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

  it('getAsset：GET /api/v1/dataset/assets/{asset_id}（ContentJSON 线上形态带嵌套 time_range，边界拍平为扁平 start_ms/end_ms）', async () => {
    // 线上形态与后端 ContentJSON（schemas/content.py）一致：Scene 的
    // 时间区间是嵌套 time_range——夹具按真实序列化形态给，映射层若有
    // 闪失（漏拍平/字段错位）测试即红。
    const wireContent = {
      schema_version: '1.0',
      asset: {
        asset_id: 'tt0068646',
        asset_type: 'movie',
        title: '教父',
        duration_ms: 10_800_000,
        video_uri: null,
        parent_id: null,
      },
      content: {
        summary: '柯里昂家族的权力更迭。',
        scenes: [
          {
            scene_id: 's1',
            time_range: { start_ms: 0, end_ms: 60_000 },
            description: '书房会谈。',
            location: '书房',
            emotions: ['压迫'],
            character_ids: ['c1'],
          },
          {
            scene_id: 's2',
            time_range: { start_ms: 60_000, end_ms: 180_000 },
            description: '婚礼现场。',
          },
        ],
        characters: [
          { character_id: 'c1', name: '维托·柯里昂', aliases: ['教父'], description: '家族首领' },
        ],
      },
      metadata: { source: 'upstream', model_version: null, recognition_status: 'done' },
    }
    mockedApiFetch.mockResolvedValue(wireContent as never)

    const result = await getAsset('tt0068646')

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/dataset/assets/tt0068646')
    // 消费形态：场景时间已拍平（start_ms/end_ms 平键，无 time_range 键）
    expect(result.content.scenes).toEqual([
      {
        scene_id: 's1',
        start_ms: 0,
        end_ms: 60_000,
        description: '书房会谈。',
        location: '书房',
        emotions: ['压迫'],
        character_ids: ['c1'],
      },
      {
        scene_id: 's2',
        start_ms: 60_000,
        end_ms: 180_000,
        description: '婚礼现场。',
      },
    ])
    // 其余字段透传（asset/metadata/characters 不动）
    expect(result.asset.title).toBe('教父')
    expect(result.metadata.recognition_status).toBe('done')
    expect(result.content.characters[0].name).toBe('维托·柯里昂')
  })
})
