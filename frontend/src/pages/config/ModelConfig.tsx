// 模型配置中心页（admin 只读；路由层守卫保证仅 admin 可达）。
// 三页签工作台架构：
// ① 运行参数（GET /config 十四字段按「模型配置 / 检索与阈值 / 运行环境」分组展示）
// ② Prompt 模板（只读契约 + closed 组装说明 + 置信度 Ccons → Cver → Cmod 三栏步骤卡）
// ③ 流水线文案（GET /prompts/registry 左目录大纲 + 右侧大屏文档阅读器）
import { Alert, Card, Empty, Space, Spin, Tabs, Tag, Typography } from 'antd'
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { fetchRuntimeConfig, type RuntimeConfig } from '../../api/config'
import {
  fetchPromptRegistry,
  fetchPrompts,
  type PromptContractItem,
  type PromptRegistryGroup,
  type PromptRegistryItem,
} from '../../api/prompts'
import PageHeader from '../../components/ui/PageHeader'

const MODE_TITLES: Record<string, string> = { closed: '封闭生成', open: '开放生成' }

const CONFIDENCE_SECTIONS = [
  {
    step: 'STEP 01',
    title: '① Ccons · 评分一致性重评',
    entryNames: ['CLOSED_CONFIDENCE_CCONS_NOTE'],
  },
  {
    step: 'STEP 02',
    title: '② Cver · 证据核验（真实性 + 可核验性）',
    entryNames: ['CLOSED_VERIFICATION_PROMPT', 'CLOSED_CONFIDENCE_CVER_NOTE'],
  },
  {
    step: 'STEP 03',
    title: '③ Cmod · 跨模态一致性（本地计算）',
    entryNames: ['CLOSED_CONFIDENCE_CMOD_NOTE'],
  },
] as const

const CONFIDENCE_ASSETS_NAME = 'CLOSED_CONFIDENCE_ASSETS_NOTE'

function closedRegistryItemsOf(
  registry: PromptRegistryGroup[] | null,
): PromptRegistryItem[] {
  return registry?.find((group) => group.module === 'closed')?.items ?? []
}

function renderBool(v: boolean) {
  return v ? <Tag color="green">是</Tag> : <Tag>否</Tag>
}

interface ConfigFieldItem {
  key: string
  label: string
  value: ReactNode
  fullWidth?: boolean
}

function ConfigGroupCard({
  title,
  subtitle,
  items,
}: {
  title: string
  subtitle: string
  items: ConfigFieldItem[]
}) {
  return (
    <section className="ui-surface" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="ui-surface-header" style={{ marginBottom: 0 }}>
        <h3 className="ui-surface-title">{title}</h3>
        <span className="ui-surface-meta">{subtitle}</span>
      </div>
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))',
          gap: 10,
        }}
      >
        {items.map((item) => (
          <div
            key={item.key}
            style={{
              gridColumn: item.fullWidth ? '1 / -1' : undefined,
              display: 'flex',
              flexDirection: 'column',
              gap: 4,
              padding: '10px 14px',
              background: 'var(--bg-subtle)',
              border: '1px solid var(--border-light)',
              borderRadius: 'var(--radius-sm)',
            }}
          >
            <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>{item.label}</span>
            <div
              style={{
                fontSize: 13.5,
                fontWeight: 500,
                color: 'var(--ink-primary)',
                wordBreak: 'break-all',
              }}
            >
              {item.value}
            </div>
          </div>
        ))}
      </div>
    </section>
  )
}

function PromptContractCard({
  item,
  assemblyNotes,
}: {
  item: PromptContractItem
  assemblyNotes?: PromptRegistryItem[]
}) {
  return (
    <Card
      size="small"
      title={`Prompt 模板 · ${MODE_TITLES[item.mode] ?? item.mode}（${item.mode}）`}
      extra={<Tag color="geekblue">只读 · 文案随代码版本</Tag>}
      styles={{ body: { display: 'flex', flexDirection: 'column', gap: 14 } }}
    >
      <pre className="ui-code-block">{item.template_text}</pre>

      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 12,
          padding: '10px 14px',
          background: 'var(--bg-subtle)',
          border: '1px solid var(--border-light)',
          borderRadius: 'var(--radius-sm)',
        }}
      >
        <Typography.Text type="secondary" style={{ fontSize: 13 }}>
          {`必需占位符：${
            item.required_placeholders.length > 0
              ? item.required_placeholders.join('、')
              : '（无）'
          }`}
        </Typography.Text>
        <Space wrap size={[6, 6]} align="center">
          <Typography.Text type="secondary" style={{ fontSize: 13 }}>
            可用字段：
          </Typography.Text>
          {item.allowed_fields.map((field) => (
            <Tag key={field} className="ui-mono" style={{ marginInlineEnd: 0 }}>
              {field}
            </Tag>
          ))}
        </Space>
      </div>

      {item.mode === 'closed' && assemblyNotes && assemblyNotes.length > 0 && (
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            gap: 10,
            paddingTop: 12,
            borderTop: '1px solid var(--border-light)',
          }}
        >
          {assemblyNotes.map((note) => (
            <div key={note.name} style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              <Typography.Text strong className="ui-mono" style={{ fontSize: 12.5 }}>
                {note.name}
              </Typography.Text>
              <pre className="ui-code-block">{note.text}</pre>
            </div>
          ))}
        </div>
      )}
    </Card>
  )
}

export default function ModelConfig() {
  const [activeTab, setActiveTab] = useState<'runtime' | 'prompts' | 'registry'>('runtime')
  const [prompts, setPrompts] = useState<PromptContractItem[] | null>(null)
  const [promptsError, setPromptsError] = useState<string | null>(null)
  const [registry, setRegistry] = useState<PromptRegistryGroup[] | null>(null)
  const [registryError, setRegistryError] = useState<string | null>(null)
  const [config, setConfig] = useState<RuntimeConfig | null>(null)
  const [configError, setConfigError] = useState<string | null>(null)
  const [selectedEntryKey, setSelectedEntryKey] = useState<string | null>(null)

  const loadPrompts = useCallback(async () => {
    try {
      const rows = await fetchPrompts()
      setPrompts(rows)
      setPromptsError(null)
    } catch (err) {
      setPromptsError(err instanceof Error ? err.message : 'Prompt 模板契约加载失败')
    }
  }, [])

  const loadRegistry = useCallback(async () => {
    try {
      const groups = await fetchPromptRegistry()
      setRegistry(groups)
      setRegistryError(null)
    } catch (err) {
      setRegistryError(err instanceof Error ? err.message : '流水线文案加载失败')
    }
  }, [])

  const loadConfig = useCallback(async () => {
    try {
      const cfg = await fetchRuntimeConfig()
      setConfig(cfg)
      setConfigError(null)
    } catch (err) {
      setConfigError(err instanceof Error ? err.message : '运行配置加载失败')
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    queueMicrotask(() => {
      if (cancelled) return
      void loadPrompts()
      void loadRegistry()
      void loadConfig()
    })
    return () => {
      cancelled = true
    }
  }, [loadPrompts, loadRegistry, loadConfig])

  const closedItems = closedRegistryItemsOf(registry)
  const closedAssemblyNotes = closedItems.filter(
    (entry) => entry.name === 'CLOSED_ASSEMBLY_NOTE',
  )
  const confidenceSections = CONFIDENCE_SECTIONS.map((section) => {
    const entries = section.entryNames
      .map((name) => closedItems.find((entry) => entry.name === name))
      .filter((entry): entry is PromptRegistryItem => entry !== undefined)
    return { step: section.step, title: section.title, entries }
  }).filter((section) => section.entries.length > 0)
  const confidenceAssetsNote = closedItems.find(
    (entry) => entry.name === CONFIDENCE_ASSETS_NAME,
  )

  const flatRegistryEntries = useMemo(() => {
    if (!registry) return []
    return registry.flatMap((group) =>
      group.items.map((item) => ({
        key: `${group.module}::${item.name}`,
        module: group.module,
        groupTitle: group.title,
        item,
      })),
    )
  }, [registry])

  const activeRegistryEntry = useMemo(() => {
    if (flatRegistryEntries.length === 0) return null
    return (
      flatRegistryEntries.find((entry) => entry.key === selectedEntryKey) ??
      flatRegistryEntries[0]
    )
  }, [flatRegistryEntries, selectedEntryKey])

  const runtimeContent = (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {configError !== null && (
        <Alert
          type="error"
          showIcon
          title="运行配置加载失败"
          description={configError}
        />
      )}

      {config === null && configError === null ? (
        <div className="ui-surface" style={{ textAlign: 'center', padding: 48 }}>
          <Spin />
        </div>
      ) : (
        config !== null && (
          <>
            <ConfigGroupCard
              title="模型与向量配置"
              subtitle="生成、评审与向量检索模型"
              items={[
                {
                  key: 'llm_model',
                  label: 'LLM 模型',
                  value: <span className="ui-mono">{config.llm_model}</span>,
                },
                {
                  key: 'llm_temperature',
                  label: 'LLM 温度',
                  value: <span className="ui-num">{config.llm_temperature}</span>,
                },
                {
                  key: 'mtg_judge_model',
                  label: 'Judge 模型',
                  value: <span className="ui-mono">{config.mtg_judge_model}</span>,
                },
                {
                  key: 'mtg_judge_enabled',
                  label: 'Judge 启用',
                  value: renderBool(config.mtg_judge_enabled),
                },
                {
                  key: 'open_eval_review_model',
                  label: '开放评测评审模型',
                  value:
                    config.open_eval_review_model === '' ? (
                      '同生成模型（空值回落）'
                    ) : (
                      <span className="ui-mono">{config.open_eval_review_model}</span>
                    ),
                },
                {
                  key: 'embedding_backend',
                  label: '嵌入后端',
                  value: config.embedding_backend,
                },
                {
                  key: 'embedding_model',
                  label: '嵌入模型',
                  value: <span className="ui-mono">{config.embedding_model}</span>,
                },
              ]}
            />

            <ConfigGroupCard
              title="检索、阈值与并发"
              subtitle="召回范围与开放发现去重参数"
              items={[
                {
                  key: 'recall_top_k_per_type',
                  label: '全局召回 Top-K',
                  value: <span className="ui-num">{config.recall_top_k_per_type}</span>,
                },
                {
                  key: 'open_library_suspect_cosine',
                  label: '开放疑似余弦阈值',
                  value: <span className="ui-num">{config.open_library_suspect_cosine}</span>,
                },
                {
                  key: 'open_library_name_overlap',
                  label: '开放字面重合阈值',
                  value: <span className="ui-num">{config.open_library_name_overlap}</span>,
                },
                {
                  key: 'generation_workers',
                  label: '生成并发数',
                  value: <span className="ui-num">{config.generation_workers}</span>,
                },
              ]}
            />

            <ConfigGroupCard
              title="运行环境与存储"
              subtitle="调试开关与本地持久化路径"
              items={[
                {
                  key: 'use_mock_llm',
                  label: 'Mock LLM',
                  value: renderBool(config.use_mock_llm),
                },
                {
                  key: 'use_mock_embedder',
                  label: 'Mock Embedder',
                  value: renderBool(config.use_mock_embedder),
                },
                {
                  key: 'database_path',
                  label: '数据库路径',
                  value: <span className="ui-mono">{config.database_path}</span>,
                  fullWidth: true,
                },
              ]}
            />

            <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
              修改运行配置：编辑环境变量后重启服务（详见 deploy/deploy.md）。
            </Typography.Text>
          </>
        )
      )}
    </div>
  )

  const promptsContent = (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {promptsError !== null && (
        <Alert
          type="error"
          showIcon
          title="Prompt 模板契约加载失败"
          description={promptsError}
        />
      )}

      {prompts === null && promptsError === null ? (
        <div className="ui-surface" style={{ textAlign: 'center', padding: 48 }}>
          <Spin />
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          {prompts?.map((item) => (
            <PromptContractCard
              key={item.mode}
              item={item}
              assemblyNotes={item.mode === 'closed' ? closedAssemblyNotes : undefined}
            />
          ))}
        </div>
      )}

      {prompts !== null && prompts.length === 0 && (
        <div className="ui-surface">
          <Typography.Text type="secondary">暂无模板契约</Typography.Text>
        </div>
      )}

      {confidenceSections.length > 0 && (
        <Card
          size="small"
          title="置信度计算 · 提示词（closed）"
          extra={<span className="ui-surface-meta">公式序三阶段</span>}
          styles={{ body: { display: 'flex', flexDirection: 'column', gap: 16 } }}
        >
          {confidenceAssetsNote !== undefined && (
            <div
              style={{
                padding: '10px 14px',
                background: 'var(--accent-soft)',
                border: '1px solid var(--accent-border)',
                borderRadius: 'var(--radius-sm)',
                fontSize: 13,
                lineHeight: 1.6,
                color: 'var(--ink-primary)',
              }}
            >
              {confidenceAssetsNote.text}
            </div>
          )}

          <div className="ui-step-grid-3">
            {confidenceSections.map((section) => (
              <div key={section.title} className="ui-step-card">
                <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                  <span
                    className="ui-mono"
                    style={{
                      fontSize: 11,
                      fontWeight: 600,
                      color: 'var(--accent)',
                      letterSpacing: '0.04em',
                    }}
                  >
                    {section.step}
                  </span>
                  <Typography.Title level={5} className="ui-section-heading">
                    {section.title}
                  </Typography.Title>
                </div>
                {section.entries.map((entry) => (
                  <div
                    key={entry.name}
                    style={{ display: 'flex', flexDirection: 'column', gap: 4 }}
                  >
                    <Typography.Text
                      type="secondary"
                      className="ui-mono"
                      style={{ fontSize: 11.5 }}
                    >
                      {entry.name}
                    </Typography.Text>
                    <pre
                      className="ui-code-block"
                      style={{ background: 'var(--bg-surface)', maxHeight: 240 }}
                    >
                      {entry.text}
                    </pre>
                  </div>
                ))}
              </div>
            ))}
          </div>
        </Card>
      )}
    </div>
  )

  const registryContent = (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {registryError !== null && (
        <Alert
          type="error"
          showIcon
          title="流水线文案加载失败"
          description={registryError}
        />
      )}

      {registry === null && registryError === null ? (
        <div className="ui-surface" style={{ textAlign: 'center', padding: 48 }}>
          <Spin />
        </div>
      ) : registry !== null && registry.length === 0 ? (
        <div className="ui-surface">
          <Typography.Text type="secondary">暂无流水线文案</Typography.Text>
        </div>
      ) : (
        registry !== null && (
          <div className="ui-split ui-split--wide-rail">
            <aside className="ui-rail" aria-label="流水线文案目录">
              <div className="ui-rail-header">
                <span className="ui-rail-title">指令模块大纲</span>
                <span className="ui-count-pill">{`${flatRegistryEntries.length} 项`}</span>
              </div>
              <div className="ui-rail-body" style={{ maxHeight: '62vh' }}>
                {registry.map((group) => (
                  <div key={group.module} style={{ marginBottom: 10 }}>
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        padding: '6px 10px 4px',
                        fontSize: 11.5,
                        fontWeight: 600,
                        color: 'var(--ink-muted)',
                      }}
                    >
                      <span>{group.title}</span>
                      <span className="ui-num">{group.items.length}</span>
                    </div>
                    {group.items.map((item) => {
                      const entryKey = `${group.module}::${item.name}`
                      const isActive = activeRegistryEntry?.key === entryKey
                      return (
                        <button
                          key={entryKey}
                          type="button"
                          className={`ui-rail-item ${isActive ? 'is-active' : ''}`}
                          onClick={() => setSelectedEntryKey(entryKey)}
                        >
                          <span
                            className="ui-mono"
                            style={{
                              fontSize: 12,
                              fontWeight: isActive ? 600 : 500,
                              wordBreak: 'break-all',
                            }}
                          >
                            {item.name}
                          </span>
                        </button>
                      )
                    })}
                  </div>
                ))}
              </div>
            </aside>

            <section
              className="ui-surface"
              style={{
                display: 'flex',
                flexDirection: 'column',
                gap: 14,
                minWidth: 0,
              }}
            >
              {activeRegistryEntry ? (
                <>
                  <div className="ui-surface-header" style={{ marginBottom: 0 }}>
                    <Space size={8} wrap>
                      <Typography.Text strong className="ui-mono" style={{ fontSize: 14 }}>
                        {activeRegistryEntry.item.name}
                      </Typography.Text>
                      <Tag>{activeRegistryEntry.groupTitle}</Tag>
                    </Space>
                    <Tag color="geekblue">只读 · 文案随代码版本</Tag>
                  </div>
                  <pre className="ui-code-block" style={{ maxHeight: 540 }}>
                    {activeRegistryEntry.item.text}
                  </pre>
                </>
              ) : (
                <Empty description="请在左侧选择一条文案" />
              )}
            </section>
          </div>
        )
      )}

      <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
        全部指令性文案（生成 / judge / 释义 / 复核 / 资产构建 / 开放评审）集中于
        tagplatform/capabilities/prompts，与各解析端互为协议；修改随代码评审走 git。
      </Typography.Text>
    </div>
  )

  return (
    <div className="ui-page">
      <PageHeader
        title="配置管理"
        subtitle="只读查看当前服务运行参数、Prompt 模板契约及各流水线指令文案"
        extra={<Tag color="geekblue">只读快照</Tag>}
      />

      <Tabs
        activeKey={activeTab}
        onChange={(k) => setActiveTab(k as 'runtime' | 'prompts' | 'registry')}
        items={[
          {
            key: 'runtime',
            label: '当前运行配置',
            children: runtimeContent,
          },
          {
            key: 'prompts',
            label: 'Prompt 模板',
            children: promptsContent,
          },
          {
            key: 'registry',
            label: (
              <Space size={6}>
                <span>流水线文案</span>
                {flatRegistryEntries.length > 0 && (
                  <span className="ui-count-pill">{flatRegistryEntries.length}</span>
                )}
              </Space>
            ),
            children: registryContent,
          },
        ]}
      />
    </div>
  )
}
