// 标签导入页测试（数据层重构 Task 12 同步化）：上传 → 同步返回
// ImportSummary → 结果摘要视图（统计卡 + 治理问题/解析失败明细折叠表）。
// 旧任务链用例（任务历史/轮询/详情 Drawer/撤销/导出）已随端点退役删除。
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import TagImports from './TagImports'
import { ApiError, apiFetch } from '../../api/client'
import type { ImportSummary } from '../../api/imports'

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return { ...actual, apiFetch: vi.fn() }
})

const mockedApiFetch = vi.mocked(apiFetch)

// ---------- 夹具 ----------

const SUMMARY: ImportSummary = {
  total: 10,
  inserted: 8,
  skipped: 2,
  issues: [
    { tag_name: '打斗', code: 'duplicate', detail: '与现有标签重复' },
  ],
  parse_errors: [
    { row_number: 33, tag_name: null, code: 'missing_tag_name', detail: '标签名缺失' },
  ],
}

const CLEAN_SUMMARY: ImportSummary = {
  total: 6,
  inserted: 5,
  skipped: 1,
  issues: [],
  parse_errors: [],
}

// ---------- mock 装配与查询辅助 ----------

interface MockOptions {
  upload?: Promise<ImportSummary>
  importError?: Error
}

function mockApis(options: MockOptions = {}) {
  mockedApiFetch.mockImplementation(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    if (method === 'POST' && path === '/api/v1/imports') {
      if (options.importError) throw options.importError
      return options.upload ?? SUMMARY
    }
    throw new Error(`未预期的请求：${method} ${path}`)
  })
}

/** 上传端点的调用（未请求过返回 undefined）。 */
function importCall(): [string, RequestInit] | undefined {
  return mockedApiFetch.mock.calls.find(
    ([p, init]) => p === '/api/v1/imports' && init?.method === 'POST',
  ) as [string, RequestInit] | undefined
}

/** 断言指定标题的 Statistic 显示指定值（Statistic 结构：title + content）。 */
function expectStatistic(title: string, value: string) {
  expect(screen.getByText(title).closest('.ant-statistic')).toHaveTextContent(value)
}

function renderTagImports() {
  return render(<TagImports />)
}

/** 模拟选择 Excel 文件（触发 antd Upload 的 beforeUpload 拦截路径）。 */
function selectExcelFile(name = 'tags.xlsx') {
  const input = document.querySelector('input[type="file"]') as HTMLInputElement
  expect(input).not.toBeNull()
  const file = new File(['fake-xlsx-bytes'], name)
  fireEvent.change(input, { target: { files: [file] } })
  return file
}

beforeEach(() => {
  mockedApiFetch.mockReset()
})

afterEach(() => {
  vi.clearAllMocks()
})

// ---------- 用例 ----------

describe('TagImports 标签导入（同步语义）', () => {
  it('上传载荷为 multipart FormData（字段 file），挂载时不拉任何列表（任务链已退役）', async () => {
    mockApis()
    renderTagImports()

    // 挂载零请求：同步导入无任务历史可拉
    expect(mockedApiFetch).not.toHaveBeenCalled()

    const file = selectExcelFile()
    await waitFor(() => expect(importCall()).toBeDefined())
    const [path, init] = importCall()!
    expect(path).toBe('/api/v1/imports')
    const body = init.body as FormData
    expect(body).toBeInstanceOf(FormData)
    expect(body.get('file')).toBe(file)
  })

  it('上传完成：结果摘要卡（文件名 + 统计 + 治理问题/解析失败明细默认展开）', async () => {
    mockApis()
    renderTagImports()

    selectExcelFile('标签库-v1.xlsx')

    // 摘要统计卡：total/inserted/skipped（口径：total 仅计标签定义行）
    expect(await screen.findByText('导入结果：标签库-v1.xlsx')).toBeInTheDocument()
    expectStatistic('传入标签行数', '10')
    expectStatistic('新增入库', '8')
    expectStatistic('跳过', '2')
    // 有明细的面板默认展开：issues/parse_errors 明细行可见
    expect(screen.getByText('治理问题（1）')).toBeInTheDocument()
    const issueRow = screen.getByText('打斗').closest('tr')!
    expect(issueRow).toHaveTextContent('duplicate')
    expect(issueRow).toHaveTextContent('与现有标签重复')
    expect(screen.getByText('解析失败（1）')).toBeInTheDocument()
    const parseRow = screen.getByText('missing_tag_name').closest('tr')!
    expect(parseRow).toHaveTextContent('33')
    expect(parseRow).toHaveTextContent('—') // tag_name null 兜底
    expect(parseRow).toHaveTextContent('标签名缺失')
    expect(await screen.findByText('导入完成')).toBeInTheDocument()
    // 上传按钮恢复
    expect(document.querySelector('input[type="file"]')).toBeEnabled()
  })

  it('再次上传：结果摘要随最近一次导入替换', async () => {
    const options: MockOptions = { upload: Promise.resolve(CLEAN_SUMMARY) }
    mockApis(options)
    renderTagImports()

    selectExcelFile('first.xlsx')
    expect(await screen.findByText('导入结果：first.xlsx')).toBeInTheDocument()
    expect(screen.getByText('本批无治理问题与解析失败')).toBeInTheDocument()

    options.upload = Promise.resolve(SUMMARY)
    selectExcelFile('second.xlsx')
    expect(await screen.findByText('导入结果：second.xlsx')).toBeInTheDocument()
    expect(screen.queryByText('导入结果：first.xlsx')).not.toBeInTheDocument()
    expect(screen.getByText('治理问题（1）')).toBeInTheDocument()
  })

  it('上传中禁用重复上传；请求失败（422 坏表头）：透出后端 detail 并恢复按钮', async () => {
    let finishUpload!: (summary: ImportSummary) => void
    const options: MockOptions = {
      upload: new Promise<ImportSummary>((resolve) => { finishUpload = resolve }),
    }
    mockApis(options)
    renderTagImports()

    selectExcelFile()
    await waitFor(() => expect(importCall()).toBeDefined())
    // 上传在途：文件输入禁用（同步请求未返回前不可重复提交）
    expect(document.querySelector('input[type="file"]')).toBeDisabled()

    // 切换为失败路径后再次上传（先让在途请求落定——以摘要卡为准，
    // antd message 通知不随 RTL cleanup 卸载，跨用例会叠加）
    finishUpload(SUMMARY)
    await screen.findByText('导入结果：tags.xlsx')
    options.importError = new ApiError(422, 'Excel 表头缺少必要列：tag_name')
    selectExcelFile('bad.xlsx')
    expect(await screen.findByText('Excel 表头缺少必要列：tag_name')).toBeInTheDocument()
    expect(document.querySelector('input[type="file"]')).toBeEnabled()
    // 失败不渲染新的结果摘要卡（首次成功导入的旧摘要保留展示）
    expect(screen.queryByText('导入结果：bad.xlsx')).not.toBeInTheDocument()
    expect(screen.getByText('导入结果：tags.xlsx')).toBeInTheDocument()
  })

  it('任务链 UI 已退役：无任务历史表/详情/撤销入口', async () => {
    mockApis()
    renderTagImports()

    expect(screen.getByText('上传标签文件')).toBeInTheDocument()
    expect(screen.queryByText('任务历史')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /撤\s*销/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '详情' })).not.toBeInTheDocument()
    await waitFor(() => expect(mockedApiFetch).not.toHaveBeenCalled())
  })
})
