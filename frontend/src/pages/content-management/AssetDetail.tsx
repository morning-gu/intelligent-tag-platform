// 数据集资产详情（数据层重构 Task 12）：GET /dataset/assets/{asset_id} 读
// 单资产 ContentJSON 的只读浏览页。
// - 404（资产无 content.json/坏 JSON/形态外 asset_id）→ 整页错误提示；加载中 Spin。
// - 资产元信息 Descriptions + 剧情摘要 + 场景时间轴 + 角色表 + 场景表。
// - URL query ?scene={scene_id} 定位选中场景。
import { Alert, Descriptions, Spin, Table, Tag, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useCallback, useEffect, useState } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import {
  getAsset,
  type DatasetCharacter,
  type DatasetContent,
  type DatasetScene,
} from '../../api/dataset'
import { formatTimestamp } from '../../api/review'
import { formatDuration } from '../../api/time'
import SceneTimeline from '../../components/SceneTimeline'
import PageHeader from '../../components/ui/PageHeader'

/** 资产类型中文展示（取值域与 ContentJSON 契约的 Literal 一致）。 */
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
        <PageHeader title="资产详情" backTo="/assets" backLabel="返回内容资产" />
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

  const characterColumns: TableProps<DatasetCharacter>['columns'] = [
    {
      title: '角色',
      dataIndex: 'name',
      width: 160,
      render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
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

  return (
    <div className="ui-page">
      <PageHeader
        title={content.asset.title}
        backTo="/assets"
        backLabel="返回内容资产"
      />

      <section className="ui-surface" style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
        <Descriptions
          size="small"
          column={{ xs: 1, sm: 2, lg: 4 }}
          items={[
            {
              key: 'id',
              label: '资产 ID',
              children: <span className="ui-mono">{content.asset.asset_id ?? assetId}</span>,
            },
            {
              key: 'type',
              label: '类型',
              children: (
                <Tag>{ASSET_TYPE_LABELS[content.asset.asset_type] ?? content.asset.asset_type}</Tag>
              ),
            },
            {
              key: 'duration',
              label: '时长',
              children:
                content.asset.duration_ms === null
                  ? '未知'
                  : formatDuration(content.asset.duration_ms),
            },
            { key: 'language', label: '语种', children: content.asset.language ?? '—' },
            { key: 'source', label: '内容来源', children: content.metadata.source },
            {
              key: 'model',
              label: '识别模型',
              children: content.metadata.model_version ?? '—',
            },
            {
              key: 'status',
              label: '识别状态',
              children: content.metadata.recognition_status,
            },
          ]}
        />

        <div className="ui-subpanel">
          <Typography.Text
            style={{
              display: 'block',
              fontSize: 12,
              fontWeight: 600,
              color: 'var(--ink-muted)',
              marginBottom: 6,
            }}
          >
            剧情摘要
          </Typography.Text>
          <Typography.Paragraph
            style={{ marginBottom: 0, color: 'var(--ink-secondary)', lineHeight: 1.65 }}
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
      </section>

      {content.content.characters.length > 0 && (
        <section className="ui-surface">
          <div className="ui-surface-header">
            <h2 className="ui-surface-title">{`角色（${content.content.characters.length}）`}</h2>
          </div>
          <Table<DatasetCharacter>
            rowKey="character_id"
            size="small"
            columns={characterColumns}
            dataSource={content.content.characters}
            pagination={false}
          />
        </section>
      )}

      <section className="ui-surface">
        <div className="ui-surface-header">
          <h2 className="ui-surface-title">{`场景（${scenes.length}）`}</h2>
          {selectedSceneId && (
            <span className="ui-count-pill">{`当前定位：${selectedSceneId}`}</span>
          )}
        </div>
        <Table<DatasetScene>
          rowKey="scene_id"
          size="small"
          columns={sceneColumns}
          dataSource={scenes}
          rowClassName={(s) => (s.scene_id === selectedSceneId ? 'dataset-scene-selected' : '')}
          pagination={
            scenes.length > 20 ? { pageSize: 20, showTotal: (t) => `共 ${t} 条` } : false
          }
        />
      </section>
    </div>
  )
}
