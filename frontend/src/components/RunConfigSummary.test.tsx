// run 起跑配置摘要组件测试（closed-run-config 2026-12 Task 7 + ui-batch
// 2026-12-16 折叠改造）：mock ../api/eval 的 getRunConfig（mock 到模块边界
// 即隔离网络，模式同 ClosedEvalMovieTable.test.tsx）。覆盖：默认收起（antd
// Collapse 未激活面板内容不渲染——分组 Descriptions 不在文档）+ header 档位
// Tag（input_modality 有留痕才渲染，中文映射与历史表格列同源 shared/
// labels）；展开后档位行置顶 + 原四组逐键行（label 中文、值原样不翻译——
// per_dir/global 等枚举照抄、布尔启用/停用、0 是合法显式值照抄、三组权重
// 为最短十进制逗号串）；config null（旧 run 未留痕）与请求失败 → 同一
// 「暂无（旧 run 未留痕）」文案不崩（辅助节静默降级，不出错误横幅——
// None≠0 纪律），档位有留痕无 config 时收起态 header 照常显示 Tag（档位
// 独立于 config 分组）；未知键回退原键名（键集演进不破前端的泛型渲染兜
// 底）；部分 config 组键缺失（合法 meta JSON 只带一组）→ 在场组照常渲染、
// 缺组空组兜底不崩（终审 Fix 3 的 ?? {} 防御——无 error boundary，抛错即
// 整页卸载）；runId 变化重拉（旧档位 Tag 不残留）+ 在途旧响应作废（stale
// 守卫）。
// 顶层打标粒度行（scope-unification 2026-12）：config.target_scopes 是
// 顶层键不属四分组——list → SCOPE_LABELS 中文映射行；老 run 缺键 / null
// （全三级口径）→ 整行不渲染（非「暂无」占位）。
// 顶层打标策略行（整库直选对照臂 2026-12-20）：config.strategy 同为顶层键
// 不属四分组——紧随档位行；留痕 direct →「整库直选」，留痕 pipeline 与缺键
// 的旧 run →「多腿打分」（兼容红线：缺键即多腿打分，该行恒渲染）。
// 直选 run 隐藏多腿配置（2026-12-21）：strategy=direct 时不渲染四分组与
// 打标粒度行（直选臂不消费这些键，meta 留痕只为完整快照），顶层只剩
// 输入档位 + 打标策略两行。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import RunConfigSummary from './RunConfigSummary'
import { getRunConfig, type RunConfigGroups } from '../api/eval'

vi.mock('../api/eval', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/eval')>()
  return { ...actual, getRunConfig: vi.fn() }
})

const mockedGetRunConfig = vi.mocked(getRunConfig)

const RUN_ID = 'run-20261212-000000-cfg1'
const OTHER_RUN_ID = 'run-20261212-000000-cfg2'

// ---------- 夹具（与后端 meta_config 键名契约同形） ----------

/** 非空 config 夹具：recall 10 键 / ranking 5 键 / confidence 4 键
 * （键名 = 后端 meta_config 留痕键——mode/multiplier/per_dir_cap 等组内
 * 省前缀拼写）；三组权重为归一最短十进制逗号串（"0.45,0.3,0.25" 款式，
 * 无尾随零）；frame_budget=0 与 generate_recall=false 是合法显式值。 */
const CONFIG: RunConfigGroups = {
  recall: {
    mode: 'global',
    multiplier: 8,
    per_dir_cap: 40,
    batch_size: 6,
    frame_budget: 0,
    generate_recall: false,
    generate_recall_count: 20,
    generate_recall_min_cos: 0.45,
    recall_lambda: 6,
    recall_top_k_per_type: 60,
  },
  ranking: {
    max_tags: 12,
    selection_threshold: 0.5,
    sf_weights: '0.1,0.6,0.3',
    gate_threshold: 0.75,
    evi_weights: '0.3,0.3,0.4',
    inner_concurrency: 4,
  },
  confidence: {
    enabled: true,
    weights: '0.45,0.3,0.25',
    variance_tolerance: 0.2,
    fusion_j: 0.5,
  },
}

/** v2 留痕夹具（闭环策略化 T9：version=2 + 策略清单 + v1 留痕键并存）。 */
const V2_CONFIG: RunConfigGroups = {
  version: 2,
  target_scopes: ['content'],
  strategy: 'pipeline',
  recall: {
    strategies: [
      { type: 'vector_global', top_k: 50 },
      { type: 'llm_global', top_k: 50 },
    ],
    mode: 'global',
    multiplier: 5,
    per_dir_cap: 50,
    batch_size: 5,
    frame_budget: 10,
    recall_lambda: 6,
    recall_top_k_per_type: 50,
  },
  ranking: {
    strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }],
    retention: 'global',
    rrf_k: 60,
    max_tags: 10,
    selection_threshold: 0.5,
    sf_weights: '0.2,0.5,0.3',
    gate_threshold: 0.75,
    inner_concurrency: 4,
  },
  confidence: {
    enabled: false,
    weights: '0.45,0.3,0.25',
    variance_tolerance: 0.2,
    fusion_j: 0.5,
  },
  scorer: { scorer: 'v5', relevance_batch: 10, evi_weights: '0.5,0.5,0.0' },
}

// ---------- 查询辅助 ----------

/** label 所在的 Descriptions 行（th label + td 值同 tr）。 */
function rowOf(label: string): HTMLElement {
  return screen.getByText(label).closest('tr')!
}

/** 展开折叠面板（默认收起：Collapse 未激活面板内容不渲染——先点 header
 * 文本「起跑配置」触发展开，再断言面板体内容）。 */
function expandSummary() {
  fireEvent.click(screen.getByText('起跑配置'))
}

beforeEach(() => {
  mockedGetRunConfig.mockReset()
})

describe('RunConfigSummary run 配置摘要', () => {
  it('默认收起 + header 档位 Tag；展开后档位行置顶 + 逐键行（中文 label、值原样不翻译、布尔启用/停用、权重逗号串）', async () => {
    mockedGetRunConfig.mockResolvedValue({ config: CONFIG, input_modality: 'plot_dialogue', llm_model: null })
    render(<RunConfigSummary runId={RUN_ID} />)

    expect(mockedGetRunConfig).toHaveBeenCalledWith(RUN_ID)
    // 默认收起：分组 Descriptions 不在文档；header 档位 Tag 可见
    // （Tag 落地即取数完成——档位与 config 同一响应）
    expect(await screen.findByText('剧情+台词')).toBeInTheDocument()
    expect(screen.queryByText('召回配置')).not.toBeInTheDocument()
    expect(screen.queryByText('召回模式')).not.toBeInTheDocument()

    // 展开后：档位行置顶 + 原四组可见
    expandSummary()
    expect(screen.getByText('输入档位')).toBeInTheDocument()
    expect(screen.getByText('召回模式')).toBeInTheDocument()
    // 档位行置顶：先于首个分组小标题（compareDocumentPosition 2 位 = 后随）
    const modalityRow = rowOf('输入档位')
    expect(
      modalityRow.compareDocumentPosition(screen.getByText('召回配置')) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    expect(within(modalityRow).getByText('剧情+台词')).toBeInTheDocument()

    // 三分组小标题
    expect(screen.getByText('召回配置')).toBeInTheDocument()
    expect(screen.getByText('排序配置')).toBeInTheDocument()
    expect(screen.getByText('置信度计算配置')).toBeInTheDocument()

    // 逐键行：label 中文 + 值原样（枚举值 global 不翻译）
    expect(within(rowOf('召回模式')).getByText('global')).toBeInTheDocument()
    expect(within(rowOf('召回倍数 R')).getByText('8')).toBeInTheDocument()
    expect(within(rowOf('单目录上限 T_D')).getByText('40')).toBeInTheDocument()
    expect(within(rowOf('分批大小 G')).getByText('6')).toBeInTheDocument()
    // 0 是合法显式值（纯文本帧臂）——照抄渲染，不得按 falsy 吞掉
    expect(within(rowOf('帧预算')).getByText('0')).toBeInTheDocument()
    // 布尔 → 启用/停用
    expect(within(rowOf('生成腿开关')).getByText('停用')).toBeInTheDocument()
    expect(within(rowOf('生成词数')).getByText('20')).toBeInTheDocument()
    expect(within(rowOf('映射余弦下限')).getByText('0.45')).toBeInTheDocument()
    expect(within(rowOf('召回批次系数 λ')).getByText('6')).toBeInTheDocument()
    expect(within(rowOf('全局 top-k')).getByText('60')).toBeInTheDocument()

    expect(within(rowOf('M 上限')).getByText('12')).toBeInTheDocument()
    expect(within(rowOf('选择门槛 Z')).getByText('0.5')).toBeInTheDocument()
    expect(within(rowOf('Sf 权重')).getByText('0.1,0.6,0.3')).toBeInTheDocument()
    expect(within(rowOf('门控阈值')).getByText('0.75')).toBeInTheDocument()
    expect(within(rowOf('证据权重')).getByText('0.3,0.3,0.4')).toBeInTheDocument()
    // 片内并发（闭环片内并发 2026-12）：中文 label + 数值原样
    expect(within(rowOf('片内并发')).getByText('4')).toBeInTheDocument()

    expect(within(rowOf('置信度计算')).getByText('启用')).toBeInTheDocument()
    expect(within(rowOf('置信度权重')).getByText('0.45,0.3,0.25')).toBeInTheDocument()
    expect(within(rowOf('波动容忍 b')).getByText('0.2')).toBeInTheDocument()
    expect(within(rowOf('融合系数 j')).getByText('0.5')).toBeInTheDocument()
  })

  it('scorer 组（closed-scorer 2026-12）：新 run 四分组渲染；旧 run 无 scorer 键 → 该组整节不渲染', async () => {
    // 新 run：meta_config 第四组（scorer/relevance_batch/evi_weights）
    mockedGetRunConfig.mockResolvedValue({
      config: { ...CONFIG, scorer: { scorer: 'v5', relevance_batch: 10, evi_weights: '0.4,0.3,0.3' } },
      input_modality: null,
      llm_model: null,
    })
    const { unmount } = render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()
    expect(await screen.findByText('评分臂配置')).toBeInTheDocument()
    expect(within(rowOf('评分臂')).getByText('v5')).toBeInTheDocument()
    expect(within(rowOf('相关性批大小')).getByText('10')).toBeInTheDocument()
    expect(within(rowOf('评分臂证据权重')).getByText('0.4,0.3,0.3')).toBeInTheDocument()
    unmount()

    // 旧 run（Phase 1+2 合入前的 meta 只有三组）：scorer 键缺失 → 不渲染
    // 该组小标题（filter undefined 组），其余三组照常
    mockedGetRunConfig.mockResolvedValue({ config: CONFIG, input_modality: null, llm_model: null })
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()
    expect(await screen.findByText('召回配置')).toBeInTheDocument()
    expect(screen.queryByText('评分臂配置')).not.toBeInTheDocument()
  })

  it('config null（旧 run 未留痕）：无档位 Tag，展开整节「暂无（旧 run 未留痕）」，不渲染分组行', async () => {
    mockedGetRunConfig.mockResolvedValue({ config: null, input_modality: null, llm_model: null })
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()

    expect(await screen.findByText('暂无（旧 run 未留痕）')).toBeInTheDocument()
    // modality null：header 不渲染档位 Tag
    expect(document.querySelector('.ant-tag')).toBeNull()
    expect(screen.queryByText('召回配置')).not.toBeInTheDocument()
    expect(screen.queryByText('排序配置')).not.toBeInTheDocument()
    expect(screen.queryByText('置信度计算配置')).not.toBeInTheDocument()
    expect(screen.queryByText('召回模式')).not.toBeInTheDocument()
  })

  it('config null 但档位有留痕：收起态 header 照常显示档位 Tag（档位独立于 config 分组）', async () => {
    mockedGetRunConfig.mockResolvedValue({ config: null, input_modality: 'plot', llm_model: null })
    render(<RunConfigSummary runId={RUN_ID} />)

    // 收起态 header 档位 Tag 照常（档位来自同一端点的新字段，独立降级）
    expect(await screen.findByText('剧情')).toBeInTheDocument()
    // 展开仍走未留痕降级文案（三分支语义不变：档位行只随 config 对象出现）
    expandSummary()
    expect(screen.getByText('暂无（旧 run 未留痕）')).toBeInTheDocument()
    expect(screen.queryByText('输入档位')).not.toBeInTheDocument()
  })

  it('config 有留痕但档位 null：展开后档位行值「暂无」+ 分组照常渲染；收起态无档位 Tag（null 只降级档位）', async () => {
    mockedGetRunConfig.mockResolvedValue({ config: CONFIG, input_modality: null, llm_model: null })
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()

    // 展开体：档位行置顶且 null 回退「暂无」（三分支语义不变——config 是
    // 对象，不走「暂无（旧 run 未留痕）」整节降级）
    expect(await screen.findByText('暂无')).toBeInTheDocument()
    expect(within(rowOf('输入档位')).getByText('暂无')).toBeInTheDocument()
    expect(screen.getByText('召回配置')).toBeInTheDocument()
    expect(within(rowOf('召回模式')).getByText('global')).toBeInTheDocument()

    // 收起态：档位 null → header 无档位 Tag（数据已落地仍不渲染 Tag；
    // Collapse 收起后内容保持挂载，Tag 只随 header 的 null 判定缺席）
    fireEvent.click(screen.getByText('起跑配置'))
    expect(document.querySelector('.ant-tag')).toBeNull()
  })

  it('请求失败：同一暂无文案、不崩（静默降级，不出错误横幅）', async () => {
    mockedGetRunConfig.mockRejectedValue(new Error('后端不可用'))
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()

    expect(await screen.findByText('暂无（旧 run 未留痕）')).toBeInTheDocument()
    expect(screen.queryByText('召回模式')).not.toBeInTheDocument()
    // 辅助节失败不升格为错误横幅（同 null 口径静默）+ 失败后无档位 Tag
    expect(document.querySelector('.ant-alert-error')).toBeNull()
    expect(document.querySelector('.ant-tag')).toBeNull()
  })

  it('未知键回退原键名（键集演进兜底：后端新增留痕键不破前端渲染）', async () => {
    mockedGetRunConfig.mockResolvedValue({
      config: {
        ...CONFIG,
        ranking: { ...CONFIG.ranking, new_knob: 7 },
      },
      input_modality: null,
      llm_model: null,
    })
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()

    expect(await screen.findByText('召回配置')).toBeInTheDocument()
    // 未知键不丢行：回退渲染原键名，值照常透出
    expect(within(rowOf('new_knob')).getByText('7')).toBeInTheDocument()
  })

  it('部分 config（组键缺失）：已有组照常渲染，缺组不崩（无 error boundary 的防御兜底）', async () => {
    // 合法 meta JSON 但 config 只带一个组键（如 {"recall": {...}}）：
    // 缺组时 groupItems(undefined) 会抛 TypeError，页面无 error boundary
    // 整节连带宿主页卸载——?? {} 空组兜底
    mockedGetRunConfig.mockResolvedValue({
      config: { recall: CONFIG.recall } as unknown as RunConfigGroups,
      input_modality: null,
      llm_model: null,
    })
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()

    // 在场组逐键行照常渲染
    expect(await screen.findByText('召回配置')).toBeInTheDocument()
    expect(within(rowOf('召回模式')).getByText('global')).toBeInTheDocument()
    expect(within(rowOf('帧预算')).getByText('0')).toBeInTheDocument()
    // 缺组不崩：组件存活仍在文档中
    expect(screen.getByTestId('run-config-summary')).toBeInTheDocument()
  })

  it('runId 变化重拉：新 run 取数渲染 + 旧档位 Tag 不残留（useEffect keyed on runId）', async () => {
    mockedGetRunConfig.mockResolvedValue({ config: CONFIG, input_modality: 'plot_dialogue', llm_model: null })
    const { rerender } = render(<RunConfigSummary runId={RUN_ID} />)
    expect(await screen.findByText('剧情+台词')).toBeInTheDocument()
    expandSummary()
    expect(await screen.findByText('召回配置')).toBeInTheDocument()

    mockedGetRunConfig.mockResolvedValueOnce({
      config: {
        ...CONFIG,
        ranking: { ...CONFIG.ranking, max_tags: 20 },
      },
      input_modality: null,
      llm_model: null,
    })
    rerender(<RunConfigSummary runId={OTHER_RUN_ID} />)
    await waitFor(() => expect(mockedGetRunConfig).toHaveBeenCalledWith(OTHER_RUN_ID))
    // 换 run 重拉：旧档位 Tag 不残留（effect 重置输入档位）
    await waitFor(() =>
      expect(screen.queryByText('剧情+台词')).not.toBeInTheDocument())
    // 新 run 数据落地：M 上限翻到 20（waitFor 兜在途窗口——重置态先 Spin）
    await waitFor(() =>
      expect(within(rowOf('M 上限')).getByText('20')).toBeInTheDocument())
  })

  it('runId 切换在途守卫：旧 run 的迟到响应不写入（stale 响应作废）', async () => {
    const staleConfig: RunConfigGroups = {
      ...CONFIG,
      recall: { ...CONFIG.recall, mode: 'per_dir' },
    }
    let resolveOld!: (value: {
      config: RunConfigGroups | null
      input_modality: string | null
      llm_model: string | null
    }) => void
    mockedGetRunConfig.mockImplementationOnce(
      () => new Promise((res) => { resolveOld = res }))
    mockedGetRunConfig.mockResolvedValueOnce({
      config: { ...CONFIG, ranking: { ...CONFIG.ranking, max_tags: 20 } },
      input_modality: null,
      llm_model: null,
    })
    const { rerender } = render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()

    rerender(<RunConfigSummary runId={OTHER_RUN_ID} />)
    // 新 run 数据落地（旧请求仍在途；max_tags=20 是新 run 专属标记）
    await waitFor(() =>
      expect(within(rowOf('M 上限')).getByText('20')).toBeInTheDocument())

    // 旧 run 的迟到响应到达：被 stale 守卫拦下，不覆盖新 run 的视图
    await act(async () => {
      resolveOld({ config: staleConfig, input_modality: null, llm_model: null })
    })
    expect(within(rowOf('M 上限')).getByText('20')).toBeInTheDocument()
    expect(screen.queryByText('per_dir')).not.toBeInTheDocument()
  })

  it('meta 带 target_scopes 时渲染打标粒度行：["scene"] → 「场景级」（SCOPE_LABELS 中文映射）', async () => {
    mockedGetRunConfig.mockResolvedValue({
      config: { ...CONFIG, target_scopes: ['scene'] },
      input_modality: null,
      llm_model: null,
    })
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()

    // 顶层键行（不属四分组）：打标粒度 label + SCOPE_LABELS 映射值
    expect(await screen.findByText('打标粒度')).toBeInTheDocument()
    expect(within(rowOf('打标粒度')).getByText('场景级')).toBeInTheDocument()
    expect(within(rowOf('打标粒度')).queryByText('scene')).not.toBeInTheDocument()
  })

  it('老 run meta 无该键 / 显式 null：不渲染打标粒度行（缺席≠「暂无」占位）', async () => {
    // 老 run：config 对象但无 target_scopes 键（CONFIG 夹具即此形态）——
    // 缺键整行不渲染，不落「暂无」占位
    mockedGetRunConfig.mockResolvedValue({ config: CONFIG, input_modality: null, llm_model: null })
    const { unmount } = render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()
    expect(await screen.findByText('召回配置')).toBeInTheDocument()
    expect(screen.queryByText('打标粒度')).not.toBeInTheDocument()
    unmount()

    // 新 meta 显式 null（None=全三级口径的留痕形态）：同样不渲染该行
    mockedGetRunConfig.mockResolvedValue({
      config: { ...CONFIG, target_scopes: null },
      input_modality: null,
      llm_model: null,
    })
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()
    expect(await screen.findByText('召回配置')).toBeInTheDocument()
    expect(screen.queryByText('打标粒度')).not.toBeInTheDocument()
  })

  it('打标策略行：留痕 direct 显示「整库直选」，留痕 pipeline 与缺键的旧 run 都显示「多腿打分」', async () => {
    const cases: [RunConfigGroups, string][] = [
      [{ ...CONFIG, strategy: 'direct' }, '整库直选'],
      [{ ...CONFIG, strategy: 'pipeline' }, '多腿打分'],
      [{ ...CONFIG }, '多腿打分'],
    ]
    for (const [config, expected] of cases) {
      mockedGetRunConfig.mockResolvedValue({ config, input_modality: null, llm_model: null })
      const { unmount } = render(<RunConfigSummary runId={RUN_ID} />)
      expandSummary()
      // 策略行的值上屏后面板体才渲染出行——rowOf 是同步查询，必须等行
      // 存在后再调用；findByText 的在途轮询就是这里的等待点（原先「等
      // 调用计数」的 waitFor 对累计计数恒为真，真正承重的是这个等待）
      expect(await screen.findByText(expected)).toBeInTheDocument()
      expect(within(rowOf('打标策略')).getByText(expected)).toBeInTheDocument()
      unmount()
    }
  })

  it('打标策略行紧跟输入档位行（先于打标粒度行）；词表外的留痕值原样显示（照抄不吞行，不落「暂无」）', async () => {
    // 手改 meta 的脏值：类型上到不了（ClosedStrategy 是封闭词表），读侧按
    // 未知值兜底——同 target_scopes / 分组键的回退纪律。夹具全为非空值
    // （档位给 plot）：面板里若出现「暂无」只可能来自策略值
    mockedGetRunConfig.mockResolvedValue({
      config: {
        ...CONFIG,
        strategy: 'hybrid',
        target_scopes: ['scene'],
      } as unknown as RunConfigGroups,
      input_modality: 'plot',
      llm_model: null,
    })
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()
    expect(await screen.findByText('打标策略')).toBeInTheDocument()
    expect(screen.getByText('hybrid')).toBeInTheDocument()
    expect(screen.queryByText('暂无')).not.toBeInTheDocument()
    // 位置：顶层三行的先后为 输入档位 → 打标策略 → 打标粒度。按条目的文档序
    // 断言（Descriptions 一行可放多个条目，不能按 tr 比较）
    expect(
      within(screen.getByTestId('run-config-summary'))
        .getAllByText(/^(输入档位|打标策略|打标粒度)$/)
        .map((el) => el.textContent),
    ).toEqual(['输入档位', '打标策略', '打标粒度'])
  })

  it('直选 run（strategy=direct）：多腿四分组与打标粒度行不渲染，顶层只剩输入档位+打标策略', async () => {
    mockedGetRunConfig.mockResolvedValue({
      config: { ...CONFIG, strategy: 'direct', target_scopes: ['scene'] },
      input_modality: 'plot_dialogue',
      llm_model: null,
    })
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()

    // 顶层行在：打标策略 + 输入档位（header Tag 与档位行同文案，行内定位）
    expect(await screen.findByText('整库直选')).toBeInTheDocument()
    expect(within(rowOf('输入档位')).getByText('剧情+台词')).toBeInTheDocument()
    // 多腿打分四分组整节不渲染（直选不消费——meta 留痕只为完整快照）
    expect(screen.queryByText('召回配置')).not.toBeInTheDocument()
    expect(screen.queryByText('排序配置')).not.toBeInTheDocument()
    expect(screen.queryByText('置信度计算配置')).not.toBeInTheDocument()
    expect(screen.queryByText('评分臂配置')).not.toBeInTheDocument()
    // 粒度行也不渲染（直选候选池恒内容级，target_scopes 不生效——起跑
    // 表单同口径置灰）
    expect(screen.queryByText('打标粒度')).not.toBeInTheDocument()
  })
})


// ---------- 闭环策略化 T9：v2 四组布局 / v1 布局不变 ----------

describe('RunConfigSummary v2 策略化', () => {
  it('v2 config：基础配置组（模型名称/档位/策略/粒度）+ 召回策略中文 join + 排序策略/保留策略', async () => {
    mockedGetRunConfig.mockResolvedValue({
      config: V2_CONFIG, input_modality: 'plot_dialogue', llm_model: 'qwen3.8-27b',
    })
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()

    // 四组小标题（v2 布局；scorer 组并入排序配置）
    expect(await screen.findByText('基础配置')).toBeInTheDocument()
    expect(screen.getByText('召回配置')).toBeInTheDocument()
    expect(screen.getByText('排序配置')).toBeInTheDocument()
    expect(screen.getByText('置信度配置')).toBeInTheDocument()
    expect(screen.queryByText('评分臂配置')).not.toBeInTheDocument()

    // 基础配置组：模型名称（llm_model）/ 档位 / 策略 / 粒度 / M 上限
    expect(within(rowOf('模型名称')).getByText('qwen3.8-27b')).toBeInTheDocument()
    expect(within(rowOf('打标策略')).getByText('多腿打分')).toBeInTheDocument()
    expect(within(rowOf('打标粒度')).getByText('内容级')).toBeInTheDocument()
    expect(within(rowOf('M 上限')).getByText('10')).toBeInTheDocument()

    // 召回配置组：strategies 中文 join（top_k 标注）
    expect(within(rowOf('召回策略')).getByText(
      '向量全局(top50)、LLM全局(top50)')).toBeInTheDocument()
    // v2 不消费的 v1 语义键不渲染（终评 I4：mode/generate_recall 是
    // settings 留痕，与实际策略自相矛盾——摘要须忽略）
    expect(screen.queryByText('召回模式')).not.toBeInTheDocument()
    expect(screen.queryByText('生成腿开关')).not.toBeInTheDocument()
    // 排序配置组：策略 join + 保留策略中文 + RRF k + 片内并发
    expect(within(rowOf('排序策略')).getByText('相关性估计、LLM排序')).toBeInTheDocument()
    expect(within(rowOf('保留策略')).getByText('全局保留')).toBeInTheDocument()
    expect(within(rowOf('RRF k')).getByText('60')).toBeInTheDocument()
    expect(within(rowOf('片内并发')).getByText('4')).toBeInTheDocument()
  })

  it('v1 旧 run（无 version 键）：既有四组布局不变（回归红线）', async () => {
    mockedGetRunConfig.mockResolvedValue({
      config: CONFIG, input_modality: 'plot_dialogue', llm_model: null,
    })
    render(<RunConfigSummary runId={RUN_ID} />)
    expandSummary()

    // 旧布局：档位/策略置顶 + 四组（夹具无 scorer 组 → 该节不渲染）；
    // 无模型名称行、无「基础配置」组
    expect(await screen.findByText('召回配置')).toBeInTheDocument()
    expect(screen.getByText('排序配置')).toBeInTheDocument()
    expect(screen.getByText('置信度计算配置')).toBeInTheDocument()
    expect(screen.queryByText('评分臂配置')).not.toBeInTheDocument()
    expect(screen.queryByText('基础配置')).not.toBeInTheDocument()
    expect(screen.queryByText('模型名称')).not.toBeInTheDocument()
    expect(within(rowOf('召回模式')).getByText('global')).toBeInTheDocument()
  })
})
