import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import TagImports from './TagImports'
import { ApiError, apiFetch } from '../../api/client'
import type { ImportSummary, ImportTask } from '../../api/imports'

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return { ...actual, apiFetch: vi.fn() }
})

const mockedApiFetch = vi.mocked(apiFetch)
const TASK: ImportTask = {
  run_id: 'run-new', file_name: '标签库.xlsx', status: 'queued', step: 'queued',
  created_at: '2026-12-08T03:00:00Z', finished_at: null, parsed_rows: null, parse_error_count: null,
}
const RUNNING: ImportTask = {
  ...TASK, status: 'running', step: 'importing', parsed_rows: 10, parse_error_count: 1,
}
const SUCCESS: ImportTask = {
  ...RUNNING, status: 'succeeded', step: 'finished', finished_at: '2026-12-08T03:01:00Z',
}
const SUMMARY: ImportSummary = {
  total: 10, inserted: 8, skipped: 2,
  issues: [{ tag_name: '打斗', code: 'duplicate', detail: '与现有标签重复' }],
  parse_errors: [{ row_number: 33, tag_name: null, code: 'missing_tag_name', detail: '标签名缺失' }],
}

function selectFile() {
  const input = document.querySelector('input[type="file"]') as HTMLInputElement
  fireEvent.change(input, { target: { files: [new File(['xlsx'], TASK.file_name)] } })
}

beforeEach(() => {
  mockedApiFetch.mockReset()
})

describe('TagImports 后台导入', () => {
  it('等待上传受理后解锁按钮，轮询导入状态并显示完整摘要', async () => {
    let rows: ImportTask[] = []
    let accept!: () => void
    mockedApiFetch.mockImplementation(async (path, init) => {
      if (path === '/api/v1/imports/tasks' && init?.method === 'POST') {
        return new Promise<ImportTask>((resolve) => {
          accept = () => {
            rows = [RUNNING]
            resolve(TASK)
          }
        })
      }
      if (path === '/api/v1/imports/tasks') return rows
      if (path === '/api/v1/imports/tasks/run-new') return { ...SUCCESS, summary: SUMMARY, error: null }
      throw new Error(path)
    })
    render(<TagImports />)
    selectFile()
    const button = screen.getByRole('button', { name: '选择 Excel/XML 文件上传' })
    await waitFor(() => expect(accept).toBeTypeOf('function'))
    expect(button).toBeDisabled()
    await act(async () => { accept() })
    expect(await screen.findByText('导入详情：标签库.xlsx')).toBeInTheDocument()
    expect(await screen.findAllByText('已解析 10 行，正在计算向量并入库')).not.toHaveLength(0)
    expect(button).toBeEnabled()
    rows = [SUCCESS]
    expect(await screen.findByText('治理问题（1）', {}, { timeout: 4000 })).toBeInTheDocument()
    expect(screen.getByText('解析失败（1）')).toBeInTheDocument()
    expect(screen.getByText('新增入库').closest('.ant-statistic')).toHaveTextContent('8')
  })

  it('离开页面再回来可查看历史任务和失败原因', async () => {
    let rows = [RUNNING]
    mockedApiFetch.mockImplementation(async (path) => {
      if (path === '/api/v1/imports/tasks') return rows
      return { ...rows[0], summary: null, error: 'Excel 表头缺少必要列' }
    })
    const { unmount } = render(<TagImports />)
    expect(await screen.findByText('导入详情：标签库.xlsx')).toBeInTheDocument()
    unmount()
    rows = [{ ...SUCCESS, status: 'failed' }]
    render(<TagImports />)
    expect(await screen.findByText('Excel 表头缺少必要列')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '查看详情' })).toBeInTheDocument()
  })

  it('网络上传失败后恢复选择按钮', async () => {
    mockedApiFetch.mockImplementation(async (_, init) => {
      if (init?.method === 'POST') throw new ApiError(500, '上传失败，请重试')
      return []
    })
    render(<TagImports />)
    selectFile()
    expect(await screen.findByText('上传失败，请重试')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', {
      name: '选择 Excel/XML 文件上传',
    })).toBeEnabled())
  })
})
