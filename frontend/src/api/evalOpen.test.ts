// 开放评测 API 契约测试（起跑端点）：mock apiFetch 模块，断言
// startOpenRun 的路径/方法/载荷 JSON 序列化——三路径输入（数据层重构
// Task 13：library_xlsx_path 必填钉进类型、gt_path/dataset_root 留空不
// 携带）。类型形状与后端 tagplatform/api/routers/eval.py 的
// StartOpenRunRequest 对齐（三处 StartRunRequest 口径一致，校验序见
// orchestration/eval 的 _resolve_start_inputs）。
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiFetch } from './client'
import { startOpenRun, type StartOpenRunRequest } from './evalOpen'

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

describe('起跑端点契约（三路径输入）', () => {
  it('startOpenRun：POST /api/v1/eval/open/runs，载荷含三路径字段（全参数）', async () => {
    mockedApiFetch.mockResolvedValue({ run_id: 'run-1' } as never)
    const req: StartOpenRunRequest = {
      dataset: 'movie-tags-silver',
      movies: { mode: 'custom', ids: ['tt0111161'] },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      gt_path: '/cache/MovieTags/gt/movie-tags-silver.csv',
      dataset_root: '/cache/MovieTags',
    }

    const created = await startOpenRun(req)

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/open/runs', {
      method: 'POST',
      body: JSON.stringify(req),
    })
    expect(created).toEqual({ run_id: 'run-1' })
  })

  it('startOpenRun：gt_path/dataset_root 留空不携带（服务端回退推导/override）', async () => {
    mockedApiFetch.mockResolvedValue({ run_id: 'run-1' } as never)

    await startOpenRun({
      dataset: 'movie-tags-silver',
      movies: { mode: 'preset30' },
      library_xlsx_path: '/cache/library.xlsx',
    })

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/open/runs', {
      method: 'POST',
      body: JSON.stringify({
        dataset: 'movie-tags-silver',
        movies: { mode: 'preset30' },
        library_xlsx_path: '/cache/library.xlsx',
      }),
    })
  })

  it('library_xlsx_path 类型层必填：缺字段的起跑载荷构造不出', () => {
    // @ts-expect-error 缺 library_xlsx_path——StartOpenRunRequest 必填钉死
    //（三处评测起跑同口径：评测链零 DB，库装配唯一来源就是这份 xlsx）；
    // 字段一旦被改成可选，此注释变「unused expect-error」令构建失败
    const invalid: StartOpenRunRequest = {
      dataset: 'movie-tags-silver',
      movies: { mode: 'preset30' },
    }
    expect(invalid.dataset).toBe('movie-tags-silver')
  })
})
