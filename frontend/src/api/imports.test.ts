import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiFetch } from './client'
import { getImportTask, importTags, listImportTasks, type ImportTask } from './imports'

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

describe('后台标签导入 API', () => {
  it('通过 multipart 上传文件并返回已受理的任务', async () => {
    const task: ImportTask = {
      run_id: 'run-x', file_name: 'tags.xlsx', status: 'queued', step: 'queued',
      created_at: '2026-12-08T03:00:00Z', finished_at: null, parsed_rows: null, parse_error_count: null,
    }
    mockedApiFetch.mockResolvedValue(task as never)

    const file = new File(['fake-xlsx'], 'tags.xlsx')
    const response = await importTags(file)

    expect(mockedApiFetch).toHaveBeenCalledTimes(1)
    const [path, init] = mockedApiFetch.mock.calls[0] as [string, RequestInit]
    expect(path).toBe('/api/v1/imports/tasks')
    expect(init.method).toBe('POST')
    expect(init.body).toBeInstanceOf(FormData)
    const form = init.body as FormData
    expect(form.get('file')).toBe(file)
    expect(response).toBe(task)
  })

  it('从任务端点读取历史和详情', async () => {
    mockedApiFetch.mockResolvedValue([] as never)
    await listImportTasks()
    await getImportTask('run-x')
    expect(mockedApiFetch.mock.calls.map(([path]) => path)).toEqual([
      '/api/v1/imports/tasks', '/api/v1/imports/tasks/run-x',
    ])
  })
})
