// 模型配置中心页（admin 只读；路由层守卫保证仅 admin 可达）。
// ① Prompt 模板（只读契约清单 + 闭环组装说明 + 置信度三分区提示词）
// ② 流水线文案（GET /prompts/registry 分组折叠清单）
// ③ 当前运行配置（GET /config 十四字段，双列紧凑布局，布尔以是/否 Tag 展示）
import { Alert, Card, Collapse, Descriptions, Space, Spin, Tag, Typography } from 'antd'
import { useCallback, useEffect, useState } from 'react'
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
    title: '① Ccons · 评分一致性重评',
    entryNames: ['CLOSED_CONFIDENCE_CCONS_NOTE'],
  },
  {
    title: '② Cver · 证据核验（真实性 + 可核验性）',
    entryNames: ['CLOSED_VERIFICATION_PROMPT', 'CLOSED_CONFIDENCE_CVER_NOTE'],
  },
  {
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
      style={{
        background: 'var(--bg-subtle)',
        borderColor: 'var(--border-light)',
        boxShadow: 'none',
      }}
      styles={{ body: { display: 'flex', flexDirection: 'column', gap: 12 } }}
    >
      <pre className="ui-code-block" style={{ background: 'var(--bg-surface)' }}>
        {item.template_text}
      </pre>
      <div
        style={{
          display: 'flex',
          flexDirection: 'column',
          gap: 8,
          paddingTop: 4,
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
            paddingTop: 10,
            borderTop: '1px solid var(--border-light)',
          }}
        >
          {assemblyNotes.map((note) => (
            <div key={note.name} style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              <Typography.Text strong className="ui-mono" style={{ fontSize: 12.5 }}>
                {note.name}
              </Typography.Text>
              <pre className="ui-code-block" style={{ background: 'var(--bg-surface)' }}>
                {note.text}
              </pre>
            </div>
          ))}
        </div>
      )}
    </Card>
  )
}

export default function ModelConfig() {
  const [prompts, setPrompts] = useState<PromptContractItem[] | null>(null)
  const [promptsError, setPromptsError] = useState<string | null>(null)
  const [registry, setRegistry] = useState<PromptRegistryGroup[] | null>(null)
  const [registryError, setRegistryError] = useState<string | null>(null)
  const [config, setConfig] = useState<RuntimeConfig | null>(null)
  const [configError, setConfigError] = useState<string | null>(null)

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
    return { title: section.title, entries }
  }).filter((section) => section.entries.length > 0)
  const confidenceAssetsNote = closedItems.find(
    (entry) => entry.name === CONFIDENCE_ASSETS_NAME,
  )

  return (
    <div className="ui-page">
      <PageHeader
        title="配置管理"
        subtitle="只读查看当前服务运行参数、Prompt 模板契约及各流水线指令文案"
      />

      <section className="ui-surface" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        <div className="ui-surface-header" style={{ marginBottom: 0 }}>
          <h2 className="ui-surface-title">Prompt 模板</h2>
          <Tag color="geekblue">只读 · 文案随代码版本</Tag>
        </div>

        {promptsError !== null && (
          <Alert
            type="error"
            showIcon
            title="Prompt 模板契约加载失败"
            description={promptsError}
          />
        )}

        {prompts === null && promptsError === null ? (
          <Spin />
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
          <Typography.Text type="secondary">暂无模板契约</Typography.Text>
        )}

        {confidenceSections.length > 0 && (
          <Card
            size="small"
            title="置信度计算 · 提示词（closed）"
            style={{
              background: 'var(--bg-subtle)',
              borderColor: 'var(--border-light)',
              boxShadow: 'none',
            }}
            styles={{ body: { display: 'flex', flexDirection: 'column', gap: 14 } }}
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
            {confidenceSections.map((section) => (
              <div
                key={section.title}
                style={{ display: 'flex', flexDirection: 'column', gap: 8 }}
              >
                <Typography.Title level={5} className="ui-section-heading">
                  {section.title}
                </Typography.Title>
                {section.entries.map((entry) => (
                  <div
                    key={entry.name}
                    style={{ display: 'flex', flexDirection: 'column', gap: 4 }}
                  >
                    <Typography.Text type="secondary" className="ui-mono" style={{ fontSize: 12 }}>
                      {entry.name}
                    </Typography.Text>
                    <pre className="ui-code-block" style={{ background: 'var(--bg-surface)' }}>
                      {entry.text}
                    </pre>
                  </div>
                ))}
              </div>
            ))}
          </Card>
        )}
      </section>

      <section className="ui-surface" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div className="ui-surface-header" style={{ marginBottom: 0 }}>
          <h2 className="ui-surface-title">流水线文案</h2>
          <Tag color="geekblue">只读 · 文案随代码版本</Tag>
        </div>

        {registryError !== null && (
          <Alert
            type="error"
            showIcon
            title="流水线文案加载失败"
            description={registryError}
          />
        )}

        {registry === null && registryError === null ? (
          <Spin />
        ) : (
          registry !== null &&
          registry.length > 0 && (
            <Collapse
              defaultActiveKey={registry.map((group) => group.module)}
              items={registry.map((group) => ({
                key: group.module,
                label: (
                  <Space size={8}>
                    <Typography.Text strong>{group.title}</Typography.Text>
                    <span className="ui-count-pill">{`${group.items.length} 项`}</span>
                  </Space>
                ),
                children: (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                    {group.items.map((item) => (
                      <div
                        key={item.name}
                        style={{ display: 'flex', flexDirection: 'column', gap: 4 }}
                      >
                        <Typography.Text strong className="ui-mono" style={{ fontSize: 12.5 }}>
                          {item.name}
                        </Typography.Text>
                        <pre className="ui-code-block" style={{ maxHeight: 260 }}>
                          {item.text}
                        </pre>
                      </div>
                    ))}
                  </div>
                ),
              }))}
            />
          )
        )}

        {registry !== null && registry.length === 0 && (
          <Typography.Text type="secondary">暂无流水线文案</Typography.Text>
        )}

        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          全部指令性文案（生成 / judge / 释义 / 复核 / 资产构建 / 开放评审）集中于
          tagplatform/capabilities/prompts，与各解析端互为协议；修改随代码评审走 git。
        </Typography.Text>
      </section>

      <section className="ui-surface" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div className="ui-surface-header" style={{ marginBottom: 0 }}>
          <h2 className="ui-surface-title">当前运行配置</h2>
          <span className="ui-surface-meta">环境变量生效快照</span>
        </div>

        {configError !== null && (
          <Alert
            type="error"
            showIcon
            title="运行配置加载失败"
            description={configError}
          />
        )}

        {config !== null && (
          <Descriptions
            bordered
            column={{ xs: 1, lg: 2 }}
            size="small"
            styles={{ label: { width: 170 } }}
            items={[
              {
                key: 'llm_model',
                label: 'LLM 模型',
                children: <span className="ui-mono">{config.llm_model}</span>,
              },
              { key: 'llm_temperature', label: 'LLM 温度', children: config.llm_temperature },
              {
                key: 'mtg_judge_model',
                label: 'Judge 模型',
                children: <span className="ui-mono">{config.mtg_judge_model}</span>,
              },
              {
                key: 'mtg_judge_enabled',
                label: 'Judge 启用',
                children: renderBool(config.mtg_judge_enabled),
              },
              { key: 'embedding_backend', label: '嵌入后端', children: config.embedding_backend },
              {
                key: 'embedding_model',
                label: '嵌入模型',
                children: <span className="ui-mono">{config.embedding_model}</span>,
              },
              {
                key: 'open_eval_review_model',
                label: '开放评测评审模型',
                children:
                  config.open_eval_review_model === '' ? (
                    '同生成模型（空值回落）'
                  ) : (
                    <span className="ui-mono">{config.open_eval_review_model}</span>
                  ),
              },
              {
                key: 'recall_top_k_per_type',
                label: '全局召回 Top-K',
                children: config.recall_top_k_per_type,
              },
              {
                key: 'open_library_suspect_cosine',
                label: '开放疑似余弦阈值',
                children: config.open_library_suspect_cosine,
              },
              {
                key: 'open_library_name_overlap',
                label: '开放字面重合阈值',
                children: config.open_library_name_overlap,
              },
              {
                key: 'generation_workers',
                label: '生成并发数',
                children: config.generation_workers,
              },
              {
                key: 'use_mock_llm',
                label: 'Mock LLM',
                children: renderBool(config.use_mock_llm),
              },
              {
                key: 'use_mock_embedder',
                label: 'Mock Embedder',
                children: renderBool(config.use_mock_embedder),
              },
              {
                key: 'database_path',
                label: '数据库路径',
                children: <span className="ui-mono">{config.database_path}</span>,
              },
            ]}
          />
        )}

        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          修改运行配置：编辑环境变量后重启服务（详见 deploy/deploy.md）。
        </Typography.Text>
      </section>
    </div>
  )
}
