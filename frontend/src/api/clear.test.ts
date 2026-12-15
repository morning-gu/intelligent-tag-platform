// 清库预览与执行的响应须包含独立热梗计数。
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  clearTagLibrary,
  fetchClearPreview,
  type ClearResult,
} from './clear'

function stubFetch(handler: (url: string, init?: RequestInit) => Promise<Response>) {
  const fetchMock = vi.fn(handler)
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

/** 与后端 ClearResultOut 同形的夹具（五键全量）。 */
const RESULT: ClearResult = {
  ok: true,
  counts: {
    pre_asset_tag: 2,
    asset_tag: 1, asset_meme_tag: 3,
    tag_define: 0,
    tag_catalog: 0,
  },
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('clear API：标签库清空端点', () => {
  it('clearTagLibrary：DELETE /api/v1/tags（集合根路径）', async () => {
    const fetchMock = stubFetch(async () => jsonResponse(200, RESULT))
    const result = await clearTagLibrary()
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/v1/tags')
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBe('DELETE')
    expect(result).toEqual(RESULT)
  })
})

describe('clear API：预览端点', () => {
  it('library scope：GET /api/v1/tags/clear-preview（免参）', async () => {
    const fetchMock = stubFetch(async () =>
      jsonResponse(200, { scope: 'library', counts: RESULT.counts }))
    const preview = await fetchClearPreview()
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/v1/tags/clear-preview')
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBeUndefined()
    expect(preview.scope).toBe('library')
  })
})
