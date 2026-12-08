// 标签导入 API 契约测试（同步化 Task 12）：断言 multipart 上传载荷与
// ImportSummary 响应映射。旧任务链端点（/import/tasks* 列表/详情/撤销/
// 导出）已随任务表退役，仅剩同步上传一处。
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiFetch } from './client'
import { importTags, type ImportSummary } from './imports'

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

describe('importTags 同步上传', () => {
  it('POST /api/v1/imports：body 为含 file 字段的 FormData，响应回 ImportSummary', async () => {
    const summary: ImportSummary = {
      total: 10,
      inserted: 8,
      skipped: 2,
      issues: [{ tag_name: '打斗', code: 'duplicate', detail: '与现有标签重复' }],
      parse_errors: [
        { row_number: 33, tag_name: null, code: 'missing_tag_name', detail: '标签名缺失' },
      ],
    }
    mockedApiFetch.mockResolvedValue(summary as never)

    const file = new File(['fake-xlsx'], 'tags.xlsx')
    const response = await importTags(file)

    expect(mockedApiFetch).toHaveBeenCalledTimes(1)
    const [path, init] = mockedApiFetch.mock.calls[0] as [string, RequestInit]
    expect(path).toBe('/api/v1/imports')
    expect(init.method).toBe('POST')
    expect(init.body).toBeInstanceOf(FormData)
    const form = init.body as FormData
    expect(form.get('file')).toBe(file)
    expect(response).toBe(summary)
  })
})
