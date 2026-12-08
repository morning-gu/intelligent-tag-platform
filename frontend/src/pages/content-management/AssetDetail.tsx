// 数据集资产详情（数据层重构 Task 12）：GET /dataset/assets/{asset_id} 读
// 单资产 ContentJSON 的只读浏览页。
// - 404（资产无 content.json/坏 JSON/形态外 asset_id）→ 整页错误提示（透出
//   后端 detail）；加载中 Spin。
// - 资产元信息 Descriptions（类型/时长/语种/来源/识别状态）+ 剧情摘要 +
//   角色表 + 场景时间轴与场景表（ContentJSON 关键字段）。
// - URL query ?scene={scene_id} 定位选中场景（审核中心证据卡 / 任务结果
//   标签链接跳入；无播放器，只高亮与展开定位——t 毫秒参数不消费）。
// 旧视频播放器/正式挂载标签表已随媒体链与 DB 资产登记下线删除。
import { Alert, Card, Descriptions, Spin, Table, Tag, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useCallback, useEffect, useState } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { getAsset, type DatasetCharacter, type DatasetContent, type DatasetScene } from '../../api/dataset'
import { formatTimestamp } from '../../api/review'
import SceneTimeline from '../../components/SceneTimeline'
import { formatDuration } from '../../api/time'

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
  // —— 交互态：当前选中场景（场景点击/URL 定位写入）。记录写入时的
  //    assetId 与 searchParams 引用，渲染期派生有效选中：资产切换或 URL
  //    参数变更（证据卡再次跳入）后旧点击态自动失效，回退到 query 场景
  //    ——免重置 effect（set-state-in-effect 级联渲染反模式）。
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
      // 404 = 资产不可用（无 content.json/坏 JSON/未知资产）；其余为加载失败
      setLoadError(err instanceof Error ? err.message : '资产详情加载失败')
    } finally {
      setLoading(false)
    }
  }, [assetId])

  useEffect(() => {
    // 微任务后启动加载（loading 置位在异步边界内，不在 effect 同步置
    // state）；cancelled 丢弃卸载/依赖变更后的过期触发
    let cancelled = false
    queueMicrotask(() => {
      if (!cancelled) void load()
    })
    return () => {
      cancelled = true
    }
  }, [load])

  /** 场景分段点击：选中高亮（无播放器，不做 seek）。 */
  function handleSceneClick(scene: DatasetScene) {
    setSelected({ assetId, sceneId: scene.scene_id, params: searchParams })
  }

  if (loadError !== null) {
    return (
      <Alert type="error" showIcon message="资产详情加载失败" description={loadError} />
    )
  }
  if (loading || content === null) {
    return <Spin data-testid="asset-detail-loading" />
  }

  const scenes = content.content.scenes
  // 时间轴宽度基准：优先资产 duration_ms；缺失时回落到场景最大结束毫秒
  const durationMs =
    content.asset.duration_ms ??
    scenes.reduce((m, s) => Math.max(m, s.end_ms ?? 0), 0)

  const characterColumns: TableProps<DatasetCharacter>['columns'] = [
    { title: '角色', dataIndex: 'name' },
    {
      title: '别名',
      dataIndex: 'aliases',
      render: (v: string[]) => (v.length > 0 ? v.join('、') : '—'),
    },
    {
      title: '演员',
      dataIndex: 'actor',
      render: (v: string | null | undefined) => v ?? '—',
    },
    {
      title: '描述',
      dataIndex: 'description',
      render: (v: string | null) => v ?? '—',
    },
  ]

  const sceneColumns: TableProps<DatasetScene>['columns'] = [
    { title: '场景', dataIndex: 'scene_id', width: 90 },
    {
      title: '时间段',
      key: 'time',
      width: 150,
      render: (_, s) => `${formatTimestamp(s.start_ms)} - ${formatTimestamp(s.end_ms)}`,
    },
    {
      title: '描述',
      dataIndex: 'description',
      render: (v: string) => v || '—',
    },
    {
      title: '地点',
      dataIndex: 'location',
      render: (v: string | null | undefined) => v ?? '—',
    },
    {
      title: '氛围',
      dataIndex: 'emotions',
      render: (v: string[] | undefined) => (v?.length ? v.join('、') : '—'),
    },
  ]

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card title={content.asset.title}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <Descriptions
            size="small"
            column={{ xs: 1, sm: 3 }}
            items={[
              { key: 'id', label: '资产 ID', children: content.asset.asset_id ?? assetId },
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
          <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
            {content.content.summary || '（无剧情描述）'}
          </Typography.Paragraph>
          <SceneTimeline
            scenes={scenes}
            durationMs={durationMs}
            selectedSceneId={selectedSceneId}
            onSceneClick={handleSceneClick}
          />
        </div>
      </Card>
      {content.content.characters.length > 0 && (
        <Card title={`角色（${content.content.characters.length}）`}>
          <Table<DatasetCharacter>
            rowKey="character_id"
            size="small"
            columns={characterColumns}
            dataSource={content.content.characters}
            pagination={false}
          />
        </Card>
      )}
      <Card title={`场景（${scenes.length}）`}>
        <Table<DatasetScene>
          rowKey="scene_id"
          size="small"
          columns={sceneColumns}
          dataSource={scenes}
          rowClassName={(s) => (s.scene_id === selectedSceneId ? 'dataset-scene-selected' : '')}
          pagination={scenes.length > 20 ? { pageSize: 20, showTotal: (t) => `共 ${t} 条` } : false}
        />
      </Card>
    </div>
  )
}
