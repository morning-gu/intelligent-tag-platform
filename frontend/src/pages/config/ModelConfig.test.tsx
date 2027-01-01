// 模型配置中心页测试（Task 14 只读化后）：mock apiFetch 按路径分发，覆盖：
// Prompt 只读契约渲染（模板正文逐字展示、必需占位符/可用字段动态来自
// GET /prompts——P0 #4 根治，页面零手写文案）、closed 卡组装说明与置信度
// prompt 内层卡（公式序三分区 Ccons → Cver → Cmod + 卡头携带资产总标注，
// 文案本体按常量名动态来自 GET /prompts/registry，指明原始资产插入位置；
// registry 缺条目时静默跳过）、只读语义（无新建版本/激活/版本列/编辑
// 入口）、config 卡十三字段渲染（布尔是/否 Tag）与 Prompt/config 各自
// 加载失败提示。
// 写端点契约锁定（POST → 405 / activate → 404 / 无写函数导出）在
// api/prompts.test.ts，本文件不重复。
import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ModelConfig from './ModelConfig'
import { apiFetch } from '../../api/client'
import type { PromptContractItem, PromptRegistryGroup } from '../../api/prompts'
import type { RuntimeConfig } from '../../api/config'

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return { ...actual, apiFetch: vi.fn() }
})

const mockedApiFetch = vi.mocked(apiFetch)

// ---------- 夹具（与后端 PromptContractOut / ConfigOut 契约同形，无版本字段） ----------

const PROMPTS: PromptContractItem[] = [
  {
    mode: 'closed',
    template_text: '闭卷：{content}\n候选清单：{candidates}\n只输出 JSON。',
    allowed_fields: ['title', 'genres'],
    required_placeholders: ['{content}', '{candidates}'],
  },
]

const CONFIG: RuntimeConfig = {
  llm_model: 'qwen-plus',
  llm_temperature: 0.2,
  mtg_judge_model: 'judge-x',
  mtg_judge_enabled: true,
  embedding_backend: 'local',
  embedding_model: 'BAAI/bge-m3',
  open_eval_review_model: 'review-x',
  recall_top_k_per_type: 20,
  open_library_suspect_cosine: 0.75,
  open_library_name_overlap: 0.4,
  generation_workers: 4,
  use_mock_llm: true,
  use_mock_embedder: false,
  database_path: '/data/tagplatform/tagplatform.db',
}

/** closed 组装说明条目（夹具文本为精简版，保留后端常量的特征文案——
 * system/user 消息结构标题、「# 输入数据」/「# 标签列表」两节与
 * SCORER_RETRY_HINT 重试口径，页面按常量名取条目渲染）。 */
const CLOSED_ASSEMBLY_NOTE_TEXT =
  '组装说明（closed 生成 · system/user 消息结构与原始资产插入位置）：\n\n' +
  '1. 消息结构：closed 生产器 builds_prompt=True，spec.prompt_text 恒空串——各评分腿 prompt = [system, user] 两消息，在 closed/scorer.py 内自拼；system 三段（角色定位段 + 评分标准段 + 输出要求段），候选清单不进 system。\n' +
  '2. user 两节（原始资产插入位置）：先「# 输入数据」+ 影片材料（materials.py 渲染层，固定文本在前），后「# 标签列表」+ 候选块（按 dir_id 聚合，逐行给出 tag_id/名称/描述/别名）。\n' +
  '3. 关键帧（visual 腿）：资产帧目录可用时随请求发送（多模态三段式 parts）；0 = 纯文本请求；无帧退化为纯文本请求，不是错误。\n' +
  '4. 重试：解析失败重调本批（3 轮）——SCORER_RETRY_HINT + 定向违规注记原文拼接在候选块之后，system 不变。'

const CLOSED_CONFIDENCE_CCONS_TEXT =
  '组装说明（置信度 Ccons 评分一致性重评）：\n\n' +
  '1. 材料（v5 证据腿重评）：每轮对启用腿集（desc/dialogue 恒跑、visual 按判据）各调一次 score_evidence（「# 标签列表」候选块单标签）——腿材料/权重/哈希键与生成时同源；visual 腿有帧时带与生成同一组关键帧图片。\n' +
  '2. 调用：同一 run_id 下重复调用 2 次（第 1 次即生成时的原始判定，不重调）；每轮腿分融合为该轮 Sevi（0–1）。\n' +
  '3. 计算：三次 Sevi 的总体方差 As，Ccons = exp(−As/b)，b 为波动容忍参数（默认 0.2）。'

const CLOSED_CONFIDENCE_CVER_TEXT =
  '组装说明（置信度 Cver 证据核验 · 原始资产插入位置）：\n\n' +
  '1. 材料：CLOSED_VERIFICATION_PROMPT（角色定位 + Rn 相关性 / 充分度三档 / T 真实性 / V 可核验性判定表）+「## 影视内容」节——assemble._render_content_text 渲染的原始资产文本（不复用生成契约正文 spec.prompt_text）+ 待核验标签与证据条目。\n' +
  '2. 调用：资产帧可用时带上与生成时同一组关键帧图片，无帧时纯文本；模型按模态输出 JSON（Rn/sufficiency/T/V），本地映射权重菜单后加权求和。'

const CLOSED_CONFIDENCE_CMOD_TEXT =
  '组装说明（置信度 Cmod 跨模态一致性）：\n\n' +
  '1. 纯本地计算，不调用 LLM、不注入资产文本；键集守卫判非 legacy 三元组时恒记 0.5 占位。\n' +
  '2. Cmod = j·Cs + (1−j)·(1−Cc)，j 为融合系数（默认 0.5）。'

/** 置信度卡头携带资产总标注（精简版，保留特征文案：v5 证据腿重评、
 * Cver 自拼原始资产材料、关键帧、Cmod 不调用 LLM）。 */
const CLOSED_CONFIDENCE_ASSETS_TEXT =
  '携带资产：Ccons 重评走 v5 证据腿重评（腿材料与生成同源，visual 腿' +
  '有帧时带与生成同一组关键帧图片）；Cver 核验不复用生成契约正文，自' +
  '拼原始资产材料，有帧时附与生成时同一组关键帧图片；Cmod 为纯本地算' +
  '术，不调用 LLM、不携带资产。'

/** 流水线文案 registry 夹具（与后端 RegistryGroupOut 契约同形）。 */
const REGISTRY: PromptRegistryGroup[] = [
  {
    module: 'closed',
    title: '闭环生成',
    items: [
      {
        name: 'CLOSED_VERIFICATION_PROMPT',
        text: 'CLOSED_VERIFICATION_PROMPT 正文（五级可核验表）',
      },
      {
        name: 'CLOSED_ASSEMBLY_NOTE',
        text: CLOSED_ASSEMBLY_NOTE_TEXT,
      },
      {
        name: 'CLOSED_CONFIDENCE_CCONS_NOTE',
        text: CLOSED_CONFIDENCE_CCONS_TEXT,
      },
      {
        name: 'CLOSED_CONFIDENCE_CVER_NOTE',
        text: CLOSED_CONFIDENCE_CVER_TEXT,
      },
      {
        name: 'CLOSED_CONFIDENCE_CMOD_NOTE',
        text: CLOSED_CONFIDENCE_CMOD_TEXT,
      },
      {
        name: 'CLOSED_CONFIDENCE_ASSETS_NOTE',
        text: CLOSED_CONFIDENCE_ASSETS_TEXT,
      },
    ],
  },
  {
    module: 'open_review',
    title: '开放评审',
    items: [{ name: 'REVIEW_PROMPT_VERSION', text: 'open-review-v8' }],
  },
]

// ---------- mock 装配 ----------

interface MockOptions {
  prompts?: PromptContractItem[]
  promptsError?: Error
  config?: RuntimeConfig
  configError?: Error
  registry?: PromptRegistryGroup[]
  registryError?: Error
}

/** 按路径分发的 apiFetch 桩（页面读端点：GET /prompts、GET /config、
 * GET /prompts/registry 三者）。 */
function mockApis(options: MockOptions = {}) {
  mockedApiFetch.mockImplementation(async (path: string) => {
    if (path === '/api/v1/prompts') {
      if (options.promptsError) throw options.promptsError
      return options.prompts ?? PROMPTS
    }
    if (path === '/api/v1/config') {
      if (options.configError) throw options.configError
      return options.config ?? CONFIG
    }
    if (path === '/api/v1/prompts/registry') {
      if (options.registryError) throw options.registryError
      return options.registry ?? REGISTRY
    }
    throw new Error(`未预期的请求：${path}`)
  })
}

function promptsCallCount(): number {
  return mockedApiFetch.mock.calls.filter(([p]) => p === '/api/v1/prompts').length
}

beforeEach(() => {
  mockedApiFetch.mockReset()
})

afterEach(() => {
  vi.clearAllMocks()
})

// ---------- 用例 ----------

describe('ModelConfig 模型配置中心页（只读）', () => {
  it('Prompt 只读契约渲染：逐 mode 内层卡，模板正文逐字展示（pre 保留换行）', async () => {
    mockApis()
    render(<ModelConfig />)

    fireEvent.click(await screen.findByRole('tab', { name: 'Prompt 模板' }))
    expect(
      await screen.findByText('Prompt 模板 · 封闭生成（closed）'),
    ).toBeInTheDocument()
    const closedPre = screen.getByText(/闭卷：\{content\}/)
    expect(closedPre).toHaveTextContent('闭卷：{content} 候选清单：{candidates} 只输出 JSON。')
    expect(screen.getByText('只读 · 文案随代码版本')).toBeInTheDocument()
  })

  it('必需占位符说明动态来自 GET /prompts 契约（不手写文案）', async () => {
    mockApis()
    render(<ModelConfig />)

    fireEvent.click(await screen.findByRole('tab', { name: 'Prompt 模板' }))
    expect(await screen.findByText('必需占位符：{content}、{candidates}')).toBeInTheDocument()
  })

  it('可用字段 Tag 动态来自契约（closed 两枚）', async () => {
    mockApis()
    render(<ModelConfig />)

    fireEvent.click(await screen.findByRole('tab', { name: 'Prompt 模板' }))
    expect(await screen.findByText('可用字段：')).toBeInTheDocument()
    expect(screen.getByText('genres')).toBeInTheDocument()
    expect(screen.getByText('title')).toBeInTheDocument()
  })

  it('GET /api/v1/prompts 无 mode 过滤一次拉全（不再逐 Tab 拉版本清单）', async () => {
    mockApis()
    render(<ModelConfig />)
    fireEvent.click(await screen.findByRole('tab', { name: 'Prompt 模板' }))
    await screen.findByText(/闭卷：\{content\}/)

    expect(promptsCallCount()).toBe(1)
    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/prompts')
    expect(mockedApiFetch).not.toHaveBeenCalledWith('/api/v1/prompts?mode=closed')
    expect(mockedApiFetch).not.toHaveBeenCalledWith('/api/v1/prompts?mode=open')
  })

  it('只读语义：无新建版本/激活按钮、无版本列与编辑入口', async () => {
    mockApis()
    render(<ModelConfig />)
    fireEvent.click(await screen.findByRole('tab', { name: 'Prompt 模板' }))
    await screen.findByText(/闭卷：\{content\}/)

    expect(screen.queryByRole('button', { name: '新建版本' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /激\s*活/ })).not.toBeInTheDocument()
    expect(screen.queryByText(/激活中|已停用/)).not.toBeInTheDocument()
    expect(screen.queryByText('模板正文')).not.toBeInTheDocument()
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('当前运行配置卡：十四字段渲染，布尔以是/否 Tag 展示', async () => {
    mockApis()
    render(<ModelConfig />)

    expect(await screen.findByText('qwen-plus')).toBeInTheDocument()
    expect(screen.getByText('LLM 模型')).toBeInTheDocument()
    expect(screen.getByText('LLM 温度')).toBeInTheDocument()
    // 模型视图增补字段：judge / 嵌入 / 开放评测评审
    expect(screen.getByText('Judge 模型')).toBeInTheDocument()
    expect(screen.getByText('judge-x')).toBeInTheDocument()
    expect(screen.getByText('Judge 启用')).toBeInTheDocument()
    expect(screen.getByText('嵌入后端')).toBeInTheDocument()
    expect(screen.getByText('local')).toBeInTheDocument()
    expect(screen.getByText('嵌入模型')).toBeInTheDocument()
    expect(screen.getByText('BAAI/bge-m3')).toBeInTheDocument()
    expect(screen.getByText('开放评测评审模型')).toBeInTheDocument()
    expect(screen.getByText('review-x')).toBeInTheDocument()
    expect(screen.getByText('全局召回 Top-K')).toBeInTheDocument()
    expect(screen.getByText('开放疑似余弦阈值')).toBeInTheDocument()
    expect(screen.getByText('0.75')).toBeInTheDocument()
    expect(screen.getByText('开放字面重合阈值')).toBeInTheDocument()
    expect(screen.getByText('0.4')).toBeInTheDocument()
    expect(screen.getByText('生成并发数')).toBeInTheDocument()
    expect(screen.getByText('Mock LLM')).toBeInTheDocument()
    expect(screen.getByText('Mock Embedder')).toBeInTheDocument()
    expect(screen.getByText('数据库路径')).toBeInTheDocument()
    expect(screen.getByText('/data/tagplatform/tagplatform.db')).toBeInTheDocument()
    // 布尔字段：use_mock_llm=true、mtg_judge_enabled=true → 两枚「是」；
    // use_mock_embedder=false → 一枚「否」
    expect(screen.getAllByText('是')).toHaveLength(2)
    expect(screen.getAllByText('否')).toHaveLength(1)
  })

  it('开放评测评审模型为空串：渲染「同生成模型（空值回落）」', async () => {
    mockApis({ config: { ...CONFIG, open_eval_review_model: '' } })
    render(<ModelConfig />)

    expect(await screen.findByText('同生成模型（空值回落）')).toBeInTheDocument()
  })

  it('Prompt 契约加载失败：渲染错误提示（透出错误文案），不影响 config 卡', async () => {
    mockApis({ promptsError: new Error('后端不可用') })
    render(<ModelConfig />)

    // config 卡在默认页签独立加载不受影响
    expect(await screen.findByText('qwen-plus')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: 'Prompt 模板' }))
    expect(await screen.findByText('Prompt 模板契约加载失败')).toBeInTheDocument()
    expect(screen.getByText('后端不可用')).toBeInTheDocument()
  })

  it('空契约清单（后端未返回任何 mode）：渲染暂无文案', async () => {
    mockApis({ prompts: [] })
    render(<ModelConfig />)

    fireEvent.click(await screen.findByRole('tab', { name: 'Prompt 模板' }))
    expect(await screen.findByText('暂无模板契约')).toBeInTheDocument()
  })

  it('运行配置加载失败：渲染错误提示（透出错误文案）', async () => {
    mockedApiFetch.mockImplementation(async (path: string) => {
      if (path === '/api/v1/config') throw new Error('后端不可用')
      if (path === '/api/v1/prompts') return PROMPTS
      if (path === '/api/v1/prompts/registry') return REGISTRY
      throw new Error(`未预期的请求：${path}`)
    })
    render(<ModelConfig />)

    expect(await screen.findByText('运行配置加载失败')).toBeInTheDocument()
    expect(screen.getByText('后端不可用')).toBeInTheDocument()
  })

  it('流水线文案区：左侧目录大纲 + 右侧文档阅读器按点击切换常量文案', async () => {
    mockApis()
    render(<ModelConfig />)

    fireEvent.click(await screen.findByRole('tab', { name: /流水线文案/ }))
    const outline = await screen.findByLabelText('流水线文案目录')
    expect(within(outline).getByText('开放评审')).toBeInTheDocument()
    fireEvent.click(within(outline).getByText('REVIEW_PROMPT_VERSION'))
    expect(await screen.findByText('open-review-v8')).toBeInTheDocument()
  })

  it('registry 加载失败：区内错误提示，Prompt 模板区不受影响', async () => {
    mockApis({ registryError: new Error('后端不可用') })
    render(<ModelConfig />)

    fireEvent.click(await screen.findByRole('tab', { name: /流水线文案/ }))
    expect(await screen.findByText('流水线文案加载失败')).toBeInTheDocument()
    expect(screen.getByText('后端不可用')).toBeInTheDocument()
    // Prompt 模板区独立加载不受影响
    fireEvent.click(screen.getByRole('tab', { name: 'Prompt 模板' }))
    expect(await screen.findByText('Prompt 模板 · 封闭生成（closed）')).toBeInTheDocument()
  })

  it('closed 卡组装说明：按常量名动态渲染 registry 条目（指明原始资产插入位置）', async () => {
    mockApis()
    render(<ModelConfig />)

    fireEvent.click(await screen.findByRole('tab', { name: 'Prompt 模板' }))
    const closedCard = await screen
      .findByText('Prompt 模板 · 封闭生成（closed）')
      .then((el) => el.closest('.ant-card') as HTMLElement)
    expect(
      within(closedCard).getByText(
        /组装说明（closed 生成 · system\/user 消息结构与原始资产插入位置）/, {
        exact: false,
      }),
    ).toBeInTheDocument()
    expect(within(closedCard).getByText('CLOSED_ASSEMBLY_NOTE')).toBeInTheDocument()
    expect(screen.queryByText('Prompt 模板 · 开放生成（open）')).not.toBeInTheDocument()
  })

  it('置信度 prompt 内层卡：公式序三分区，核验 prompt 本体与携带资产标注动态渲染', async () => {
    mockApis()
    render(<ModelConfig />)

    fireEvent.click(await screen.findByRole('tab', { name: 'Prompt 模板' }))
    const confidenceCard = await screen
      .findByText('置信度计算 · 提示词（closed）')
      .then((el) => el.closest('.ant-card') as HTMLElement)
    expect(
      within(confidenceCard).getByText(/携带资产：Ccons 重评/, {
        exact: false,
      }),
    ).toBeInTheDocument()
    expect(
      within(confidenceCard).getByText('① Ccons · 评分一致性重评'),
    ).toBeInTheDocument()
    expect(
      within(confidenceCard).getByText('② Cver · 证据核验（真实性 + 可核验性）'),
    ).toBeInTheDocument()
    expect(
      within(confidenceCard).getByText('③ Cmod · 跨模态一致性（本地计算）'),
    ).toBeInTheDocument()
    expect(within(confidenceCard).getByText('CLOSED_VERIFICATION_PROMPT')).toBeInTheDocument()
    expect(within(confidenceCard).queryByText('REVIEW')).not.toBeInTheDocument()
    expect(within(confidenceCard).getByText('CLOSED_CONFIDENCE_CCONS_NOTE')).toBeInTheDocument()
    expect(within(confidenceCard).getByText('CLOSED_CONFIDENCE_CVER_NOTE')).toBeInTheDocument()
    expect(within(confidenceCard).getByText('CLOSED_CONFIDENCE_CMOD_NOTE')).toBeInTheDocument()
    expect(
      within(confidenceCard).getByText(
        /置信度 Cver 证据核验 · 原始资产插入位置/,
        { exact: false },
      ),
    ).toBeInTheDocument()
  })

  it('registry 无 closed 组装条目：closed 卡与置信度内层卡静默跳过', async () => {
    mockApis({
      registry: [
        {
          module: 'open_review',
          title: '开放评审',
          items: [{ name: 'REVIEW_PROMPT_VERSION', text: 'open-review-v8' }],
        },
      ],
    })
    render(<ModelConfig />)

    fireEvent.click(await screen.findByRole('tab', { name: 'Prompt 模板' }))
    expect(
      await screen.findByText('Prompt 模板 · 封闭生成（closed）'),
    ).toBeInTheDocument()
    expect(screen.queryByText('置信度计算 · 提示词（closed）')).not.toBeInTheDocument()
    expect(screen.queryByText('① Ccons · 评分一致性重评')).not.toBeInTheDocument()
    expect(screen.queryByText(/携带资产：Ccons 重评/, { exact: false })).not.toBeInTheDocument()
    expect(screen.queryByText('CLOSED_ASSEMBLY_NOTE')).not.toBeInTheDocument()
  })
})
