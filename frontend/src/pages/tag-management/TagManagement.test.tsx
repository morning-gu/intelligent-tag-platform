// 标签管理容器测试：仅展示标签库页（无双 tab，导入直接集成在标签库工具栏）。
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import TagManagement from './TagManagement'
import { apiFetch } from '../../api/client'

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return { ...actual, apiFetch: vi.fn() }
})

const mockedApiFetch = vi.mocked(apiFetch)

function renderAt(entry: string) {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="/tags" element={<TagManagement />} />
        <Route path="*" element={<div>未匹配路由</div>} />
      </Routes>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  mockedApiFetch.mockReset()
  mockedApiFetch.mockImplementation(() => new Promise(() => {}))
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('TagManagement 标签管理容器', () => {
  it('直接展示标签库页，不渲染双 tab 与重复大标题，且包含导入标签按钮', async () => {
    renderAt('/tags')

    expect(await screen.findByLabelText('目录导航')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { level: 1, name: '标签管理' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '导入标签' })).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: '导入批次' })).not.toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: '标签库' })).not.toBeInTheDocument()
  })
})
