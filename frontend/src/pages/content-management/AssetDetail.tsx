// 数据集资产详情（影视档案视图）：
// - 顶部档案概览：紧凑元信息带 + 剧情摘要 + 交互式场景时间轴 + 当前定位场景高亮速览卡；
// - 下方标签页切换：分场明细 / 角色清单，避免长列表层叠滚动。
import { Alert, Space, Spin, Table, Tabs, Tag, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useCallback, useEffect, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import {
  getAsset,
  type DatasetCharacter,
  type DatasetContent,
  type DatasetScene,
} from '../../api/dataset'
import { formatTimestamp } from '../../api/review'
import { formatDuration } from '../../api/time'
import SceneTimeline from '../../components/SceneTimeline'
import { ArrowLeftIcon } from '../../components/ui/Icons'

const ASSET_TYPE_LABELS: Record<string, string> = {
  movie: '电影',
  series: '剧集',
  scene: '场景',
}

export default function AssetDetail() {
  const { assetId = '' } = useParams()
  const [searchParams] = useSearchParams()

  const [content, setContent] = useState<DatasetContent | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [selected, setSelected] = useState<{
    assetId: string
    sceneId: string
    params: URLSearchParams
  } | null>(null)
  const querySceneId = searchParams.get('scene')
  const selectedSceneId =
    selected !== null && selected.assetId === assetId && selected.params === searchParams
      ? selected.sceneId
      : querySceneId

  const load = useCallback(async () => {
    setLoading(true)
    try {
      setContent(await getAsset(assetId))
      setLoadError(null)
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : '资产详情加载失败')
    } finally {
      setLoading(false)
    }
  }, [assetId])

  useEffect(() => {
    let cancelled = false
    queueMicrotask(() => {
      if (!cancelled) void load()
    })
    return () => {
      cancelled = true
    }
  }, [load])

  function handleSceneClick(scene: DatasetScene) {
    setSelected({ assetId, sceneId: scene.scene_id, params: searchParams })
  }

  if (loadError !== null) {
    return (
      <div className="ui-page">
        <Link to="/assets" className="ui-page-back" style={{ marginBottom: 0 }}>
          <ArrowLeftIcon />
          <span>返回内容资产</span>
        </Link>
        <Alert type="error" showIcon title="资产详情加载失败" description={loadError} />
      </div>
    )
  }
  if (loading || content === null) {
    return (
      <div
        className="ui-surface"
        style={{ display: 'flex', justifyContent: 'center', padding: '56px 20px' }}
      >
        <Spin data-testid="asset-detail-loading" />
      </div>
    )
  }

  const scenes = content.content.scenes
  const durationMs =
    content.asset.duration_ms ?? scenes.reduce((m, s) => Math.max(m, s.end_ms ?? 0), 0)
  const activeScene = scenes.find((s) => s.scene_id === selectedSceneId) ?? null
  const visibleCharacters = content.content.characters.filter((character) => character.name)

  const characterColumns: TableProps<DatasetCharacter>['columns'] = [
    {
      title: '角色',
      dataIndex: 'name',
      width: 160,
      render: (v: string | null) => <Typography.Text strong>{v}</Typography.Text>,
    },
    {
      title: '别名',
      dataIndex: 'aliases',
      width: 180,
      render: (v: string[]) => (v.length > 0 ? v.join('、') : '—'),
    },
    {
      title: '演员',
      dataIndex: 'actor',
      width: 160,
      render: (v: string | null | undefined) => v ?? '—',
    },
    {
      title: '描述',
      dataIndex: 'description',
      render: (v: string | null) => v ?? '—',
    },
  ]

  const sceneColumns: TableProps<DatasetScene>['columns'] = [
    {
      title: '场景',
      dataIndex: 'scene_id',
      width: 96,
      render: (v: string) => <span className="ui-mono">{v}</span>,
    },
    {
      title: '时间段',
      key: 'time',
      width: 150,
      render: (_, s) => (
        <span className="ui-mono" style={{ color: 'var(--ink-secondary)' }}>
          {`${formatTimestamp(s.start_ms)} - ${formatTimestamp(s.end_ms)}`}
        </span>
      ),
    },
    {
      title: '描述',
      dataIndex: 'description',
      render: (v: string) => v || '—',
    },
    {
      title: '地点',
      dataIndex: 'location',
      width: 140,
      render: (v: string | null | undefined) => v ?? '—',
    },
    {
      title: '氛围',
      dataIndex: 'emotions',
      width: 160,
      render: (v: string[] | undefined) =>
        v?.length ? (
          <Typography.Text style={{ color: 'var(--ink-secondary)' }}>{v.join('、')}</Typography.Text>
        ) : (
          '—'
        ),
    },
  ]

  const metaItems = [
    { label: '资产 ID', value: <span className="ui-mono">{content.asset.asset_id ?? assetId}</span> },
    { label: '类型', value: <Tag style={{ marginInlineEnd: 0 }}>{ASSET_TYPE_LABELS[content.asset.asset_type] ?? content.asset.asset_type}</Tag> },
    {
      label: '时长',
      value: content.asset.duration_ms === null ? '未知' : formatDuration(content.asset.duration_ms),
    },
    { label: '语种', value: content.asset.language ?? '—' },
    { label: '内容来源', value: content.metadata.source },
    { label: '识别模型', value: <span className="ui-mono">{content.metadata.model_version ?? '—'}</span> },
    { label: '识别状态', value: content.metadata.recognition_status },
  ]

  const detailTabs = [
    {
      key: 'scenes',
      label: `分场明细（${scenes.length}）`,
      children: (
        <Table<DatasetScene>
          rowKey="scene_id"
          size="small"
          columns={sceneColumns}
          dataSource={scenes}
          rowClassName={(s) => (s.scene_id === selectedSceneId ? 'dataset-scene-selected' : '')}
          onRow={(s) => ({
            onClick: () => handleSceneClick(s),
            style: { cursor: 'pointer' },
          })}
          pagination={
            scenes.length > 20 ? { pageSize: 20, showTotal: (t) => `共 ${t} 条` } : false
          }
        />
      ),
    },
    ...(visibleCharacters.length > 0
      ? [
          {
            key: 'characters',
            label: `角色清单（${visibleCharacters.length}）`,
            children: (
              <Table<DatasetCharacter>
                rowKey="character_id"
                size="small"
                columns={characterColumns}
                dataSource={visibleCharacters}
                pagination={false}
              />
            ),
          },
        ]
      : []),
  ]

  return (
    <div className="ui-page">
      <section className="ui-surface" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        <div className="ui-surface-header" style={{ marginBottom: 0 }}>
          <Space wrap size={12} align="center">
            <Link to="/assets" className="ui-page-back" style={{ marginBottom: 0 }}>
              <ArrowLeftIcon />
              <span>返回内容资产</span>
            </Link>
            <h2 className="ui-surface-title" style={{ fontSize: 16 }}>
              {content.asset.title}
            </h2>
          </Space>
        </div>

        <div className="ui-meta-strip">
          {metaItems.map((m) => (
            <div key={m.label} className="ui-meta-pair">
              <span className="ui-meta-key">{m.label}</span>
              <span className="ui-meta-val">{m.value}</span>
            </div>
          ))}
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <Typography.Text style={{ fontSize: 12, fontWeight: 600, color: 'var(--ink-muted)' }}>
            剧情摘要
          </Typography.Text>
          <Typography.Paragraph
            style={{ marginBottom: 0, color: 'var(--ink-secondary)', lineHeight: 1.7 }}
          >
            {content.content.summary || '（无剧情描述）'}
          </Typography.Paragraph>
        </div>

        <SceneTimeline
          scenes={scenes}
          durationMs={durationMs}
          selectedSceneId={selectedSceneId}
          onSceneClick={handleSceneClick}
        />

        {activeScene && (
          <div className="ui-subpanel ui-subpanel--accent">
            <Space wrap size={10} style={{ marginBottom: 6 }}>
              <Tag color="geekblue" className="ui-mono" style={{ marginInlineEnd: 0 }}>
                {activeScene.scene_id}
              </Tag>
              <span className="ui-mono" style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
                {`${formatTimestamp(activeScene.start_ms)} - ${formatTimestamp(activeScene.end_ms)}`}
              </span>
              {activeScene.location && <Tag style={{ marginInlineEnd: 0 }}>{activeScene.location}</Tag>}
              {activeScene.emotions?.length ? (
                <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                  {activeScene.emotions.join('、')}
                </Typography.Text>
              ) : null}
            </Space>
            <Typography.Paragraph style={{ marginBottom: 0, fontSize: 13.5 }}>
              {activeScene.description || '—'}
            </Typography.Paragraph>
          </div>
        )}
      </section>

      <section className="ui-surface">
        <Tabs items={detailTabs} />
      </section>
    </div>
  )
}
