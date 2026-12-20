import { fireEvent, render, screen, within } from '@testing-library/react'
import TaskTagResults from './TaskTagResults'
import type { GenerationRunResult } from '../api/generationRuns'

const baseResult: GenerationRunResult = {
  asset_id: 'movie_001', asset_name: '示例电影', origin: 'catalog',
  tag_id: 'tag_g_00', tag_name: '类型标签0', candidate_type: null,
  candidate_description: null, relevance_score: null, confidence: 0.8,
  evidence: [], level: 'film', dir_id: 'dir_genre',
  target_type: 'content', target_id: 'movie_001', alias_name: null,
  generation_reason: null, evidence_scores: null, candidate_sources: [],

}

describe('TaskTagResults 置信度列', () => {
  it('confidence 为 null 时显示"暂无"', () => {
    render(<TaskTagResults mode="closed"
                           results={[{ ...baseResult, confidence: null }]} />)
    expect(screen.getByText('暂无')).toBeInTheDocument()
  })

  it('confidence 有值时显示两位小数', () => {
    render(<TaskTagResults mode="closed"
                           results={[{ ...baseResult, confidence: 0.8 }]} />)
    expect(screen.getByText('0.80')).toBeInTheDocument()
  })

  it('场景级标签展示实际挂载场景 ID', () => {
    render(
      <TaskTagResults
        mode="open"
        results={[
          { ...baseResult, tag_name: '剧情反转', target_type: 'scene', target_id: 'scene_001' },
          { ...baseResult, tag_name: '剧情反转', target_type: 'scene', target_id: 'scene_002' },
        ]}
      />,
    )
    expect(screen.getAllByText('单场景')).toHaveLength(2)
    expect(screen.getByText('scene_001')).toBeInTheDocument()
    expect(screen.getByText('scene_002')).toBeInTheDocument()
  })

  it('角色级标签展示角色姓名与 ID（缺失姓名回退 ID），不作为场景链接', () => {
    render(
      <TaskTagResults
        mode="open"
        results={[
          {
            ...baseResult,
            tag_name: '重信守诺',
            target_type: 'character',
            target_id: 'C01',
            target_name: '林舟',
            candidate_sources: ['character'],
          },
          {
            ...baseResult,
            tag_name: '细致严谨',
            target_type: 'character',
            target_id: 'C02',
            candidate_sources: ['character'],
          },
        ]}
      />,
    )
    expect(screen.getByText('角色级 · 林舟（C01）')).toBeInTheDocument()
    expect(screen.getByText('角色级 · C02')).toBeInTheDocument()
    expect(screen.getAllByText('角色生成')).toHaveLength(2)
  })
})

describe('TaskTagResults 开放模式挂载层级筛选', () => {
  const multiLevelResults: GenerationRunResult[] = [
    { ...baseResult, tag_name: '全片标签', target_type: 'content', target_id: 'movie_001' },
    { ...baseResult, tag_name: '场景标签', target_type: 'scene', target_id: 'scene_001' },
    {
      ...baseResult,
      tag_name: '角色标签',
      target_type: 'character',
      target_id: 'C01',
      target_name: '林舟',
      candidate_sources: ['character'],
    },
  ]

  it('包含多种层级时展示筛选下拉，默认内容级，可按内容级/场景级/角色级/全部层级过滤', async () => {
    render(<TaskTagResults mode="open" results={multiLevelResults} />)
    const filter = screen.getByRole('combobox', { name: '挂载层级筛选' })
    expect(filter).toBeInTheDocument()

    // 默认内容级：只显示内容级行（内容级是主工作面）
    expect(screen.getByText('全片标签')).toBeInTheDocument()
    expect(screen.queryByText('场景标签')).not.toBeInTheDocument()
    expect(screen.queryByText('角色标签')).not.toBeInTheDocument()

    // 切到场景级
    fireEvent.mouseDown(filter)
    fireEvent.click(await screen.findByTitle('场景级（1）'))
    expect(screen.queryByText('全片标签')).not.toBeInTheDocument()
    expect(screen.getByText('场景标签')).toBeInTheDocument()
    expect(screen.queryByText('角色标签')).not.toBeInTheDocument()

    // 切到角色级
    fireEvent.mouseDown(filter)
    fireEvent.click(await screen.findByTitle('角色级（1）'))
    expect(screen.queryByText('全片标签')).not.toBeInTheDocument()
    expect(screen.queryByText('场景标签')).not.toBeInTheDocument()
    expect(screen.getByText('角色标签')).toBeInTheDocument()

    // 切到内容级
    fireEvent.mouseDown(filter)
    fireEvent.click(await screen.findByTitle('内容级（1）'))
    expect(screen.getByText('全片标签')).toBeInTheDocument()
    expect(screen.queryByText('场景标签')).not.toBeInTheDocument()
    expect(screen.queryByText('角色标签')).not.toBeInTheDocument()

    // 切回全部层级
    fireEvent.mouseDown(filter)
    fireEvent.click(await screen.findByTitle('全部层级（3）'))
    expect(screen.getByText('全片标签')).toBeInTheDocument()
    expect(screen.getByText('场景标签')).toBeInTheDocument()
    expect(screen.getByText('角色标签')).toBeInTheDocument()
  })

  it('开放/闭环单层级恒显示选择框，联网搜索不显示', () => {
    const single = [{ ...baseResult, tag_name: '仅全片', target_type: 'content' }]
    const { rerender } = render(<TaskTagResults mode="open" results={single} />)
    expect(screen.getByRole('combobox', { name: '挂载层级筛选' })).toBeInTheDocument()

    rerender(<TaskTagResults mode="closed" results={single} />)
    expect(screen.getByRole('combobox', { name: '挂载层级筛选' })).toBeInTheDocument()

    rerender(<TaskTagResults mode="websearch" results={multiLevelResults} />)
    expect(screen.queryByRole('combobox', { name: '挂载层级筛选' })).not.toBeInTheDocument()
  })
})

describe('TaskTagResults 闭环挂载层级选择框', () => {
  it('closed 恒显示挂载层级选择框，全三级带计数，默认内容级', async () => {
    render(
      <TaskTagResults
        mode="closed"
        results={[
          { ...baseResult, tag_name: '内容标签', target_type: 'content' },
          { ...baseResult, tag_name: '场景标签', target_type: 'scene', target_id: 'scene_001' },
        ]}
      />,
    )
    const filter = screen.getByRole('combobox', { name: '挂载层级筛选' })
    // 默认内容级：表格只显示 content 行
    expect(screen.getByText('内容标签')).toBeInTheDocument()
    expect(screen.queryByText('场景标签')).not.toBeInTheDocument()

    // 全三级固定全列带计数（含 0）：下拉项以 title 呈现（antd 可见选项无 role）；
    // 选中值的选择框展示与下拉项同 title，故默认选中的内容级（1）会双命中
    fireEvent.mouseDown(filter)
    expect(await screen.findByTitle('全部层级（2）')).toBeInTheDocument()
    expect(screen.getByTitle('场景级（1）')).toBeInTheDocument()
    expect(screen.getByTitle('角色级（0）')).toBeInTheDocument()
    expect(screen.getAllByTitle('内容级（1）')).toHaveLength(2)
  })

  it('内容级 0 条时默认首个非空层级', () => {
    render(
      <TaskTagResults
        mode="closed"
        results={[
          { ...baseResult, tag_name: '场景标签', target_type: 'scene', target_id: 'scene_001' },
          { ...baseResult, tag_name: '角色标签', target_type: 'character', target_id: 'C01' },
        ]}
      />,
    )
    // 内容级 0 条 → 回落首个非空层级（场景级），任务详情不空屏
    expect(screen.getByText('场景标签')).toBeInTheDocument()
    expect(screen.queryByText('角色标签')).not.toBeInTheDocument()
    expect(screen.getByTitle('场景级（1）')).toBeInTheDocument()
  })

  it('无 target_type 行（老数据）选择框隐藏', () => {
    render(
      <TaskTagResults
        mode="closed"
        results={[{ ...baseResult, tag_name: '老标签', target_type: '' }]}
      />,
    )
    expect(screen.queryByRole('combobox', { name: '挂载层级筛选' })).not.toBeInTheDocument()
    expect(screen.getByText('老标签')).toBeInTheDocument()
  })
})

describe('TaskTagResults 闭环证据正文', () => {
  it('closed 证据正文展示场景描述（sceneText 命中）', async () => {
    render(
      <TaskTagResults
        mode="closed"
        results={[
          {
            ...baseResult,
            tag_name: '主角争执',
            target_type: 'content',
            generation_reason: '贯穿全片的对抗主线',
            evidence: [
              { scene_id: 's2', start_ms: 65_000, end_ms: 71_000, description: '判定理由甲' },
            ],
          },
        ]}
        sceneText={{
          movie_001: {
            s2: '- s2 [65000-71000] 主角推门走进房间，两人因家族事务发生争执。\n  台词：甲：你滚出去。',
          },
        }}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: '查看主角争执的 1 段场景证据' }))
    const drawer = await screen.findByRole('dialog')
    // 证据正文 = 场景文本首行剧情概括（去掉 - s2 [区间] 头部、过滤台词行）
    expect(within(drawer).getByText('主角推门走进房间，两人因家族事务发生争执。')).toBeInTheDocument()
    expect(within(drawer).queryByText('判定理由甲')).not.toBeInTheDocument()
    expect(within(drawer).queryByText(/你滚出去/)).not.toBeInTheDocument()
    // 生成原因栏（抽屉行）保留判定理由
    expect(within(drawer).getByText('贯穿全片的对抗主线')).toBeInTheDocument()
  })

  it('closed 证据正文 sceneText 缺失回落判定理由', async () => {
    render(
      <TaskTagResults
        mode="closed"
        results={[
          {
            ...baseResult,
            tag_name: '主角争执',
            target_type: 'content',
            evidence: [
              { scene_id: 's9', start_ms: 0, end_ms: 6_000, description: '判定理由乙' },
            ],
          },
        ]}
        sceneText={{ movie_001: { s2: '无关场景文本' } }}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: '查看主角争执的 1 段场景证据' }))
    const drawer = await screen.findByRole('dialog')
    // sceneText 查不到该场景（老 run / 数据集根漂移）→ 回落落盘的判定理由，不空白
    expect(within(drawer).getByText('判定理由乙')).toBeInTheDocument()
    expect(within(drawer).queryByText('无关场景文本')).not.toBeInTheDocument()
  })
})

describe('TaskTagResults 联网搜索模式', () => {
  it('联网搜索模式：标签列只有标签名，证据列标题为检索资料', async () => {
    render(<TaskTagResults mode="websearch"
                           results={[{
                             ...baseResult,
                             candidate_description: '理由甲',
                             generation_reason: '理由甲',
                             evidence: [
                               {
                                 scene_id: 'web1',
                                 start_ms: 0,
                                 end_ms: 0,
                                 url: 'https://example.com/oscar',
                                 description: '获第45届奥斯卡最佳影片奖',
                               },
                             ],
                           }]} />)
    expect(screen.getByRole('columnheader', { name: '检索资料' })).toBeInTheDocument()
    expect(screen.queryByRole('columnheader', { name: '场景证据' })).not.toBeInTheDocument()
    // 标签列不渲染释义第二行：「理由甲」全文只出现一次（生成原因列）
    expect(screen.getAllByText('理由甲')).toHaveLength(1)

    // 证据入口按钮与抽屉内标题统一「检索资料」口径（其他模式仍是「场景证据」）
    fireEvent.click(screen.getByRole('button', { name: '查看类型标签0的 1 条检索资料' }))
    const drawer = await screen.findByRole('dialog')
    expect(within(drawer).getByText('检索资料（1）')).toBeInTheDocument()
    expect(within(drawer).getByRole('region', { name: '检索资料' })).toBeInTheDocument()
    expect(within(drawer).queryByText(/场景证据/)).not.toBeInTheDocument()
  })
})
