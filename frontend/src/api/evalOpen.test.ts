import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiFetch } from './client'
import { listOpenMovies, startOpenRun, type StartOpenRunRequest } from './evalOpen'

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

describe('起跑端点契约', () => {
  it('startOpenRun：POST /api/v1/eval/open/runs，提交目录、标签库和自定义片单', async () => {
    mockedApiFetch.mockResolvedValue({ run_id: 'run-1' } as never)
    const req: StartOpenRunRequest = {
      movies: { mode: 'custom', ids: ['tt0111161'] },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
    }

    const created = await startOpenRun(req)

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/open/runs', {
      method: 'POST',
      body: JSON.stringify(req),
    })
    expect(created).toEqual({ run_id: 'run-1' })
  })

  it('startOpenRun：省略目录时使用服务端生效目录', async () => {
    mockedApiFetch.mockResolvedValue({ run_id: 'run-1' } as never)

    await startOpenRun({
      movies: { mode: 'preset30' },
      library_xlsx_path: '/cache/library.xlsx',
    })

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/open/runs', {
      method: 'POST',
      body: JSON.stringify({
        movies: { mode: 'preset30' },
        library_xlsx_path: '/cache/library.xlsx',
      }),
    })
  })

  it('library_xlsx_path 类型层必填：缺字段的起跑载荷构造不出', () => {
    // @ts-expect-error 缺少必填的 library_xlsx_path
    const invalid: StartOpenRunRequest = {
      movies: { mode: 'preset30' },
    }
    expect(invalid.movies).toEqual({ mode: 'preset30' })
  })
})

it('自定义片单请求携带 URL 编码后的根目录', async () => {
  const rows = [{ tt: 'tt0111161', title: 'The Shawshank Redemption' }]
  mockedApiFetch.mockResolvedValue(rows)

  expect(await listOpenMovies('D:/movie data')).toEqual(rows)
  expect(mockedApiFetch).toHaveBeenCalledWith(
    '/api/v1/eval/open/movies?dataset_root=D%3A%2Fmovie+data',
  )
})
