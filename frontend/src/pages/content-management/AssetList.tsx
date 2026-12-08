// 内容管理页（数据层重构 Task 12）：数据集目录只读浏览。
// - 数据集根：GET /dataset/root 展示当前生效值；admin 可 POST /dataset/root 设定。
// - 资产列表：GET /dataset/assets；标题搜索为本地子串过滤（提交触发）；
//   行点击进入详情页 /assets/{asset_id}（ContentJSON 浏览）。
import {
  Alert,
  Button,
  Empty,
  Input,
  Table,
  Typography,
  message,
} from 'antd'
import type { TableProps } from 'antd'
import { useCallback, useEffect, useState } from 'react'
import { useNavigate, useOutletContext } from 'react-router-dom'
import { getDatasetRoot, listAssets, setDatasetRoot, type DatasetAsset } from '../../api/dataset'
import { FolderIcon } from '../../components/ui/Icons'
import PageHeader from '../../components/ui/PageHeader'
import type { AuthedOutlet } from '../Layout'

/** localStorage 记上次输入的数据集根：仅作输入预填；生效值真相以 GET 返回为准。 */
const ROOT_LS_KEY = 'dataset-browse-root'

export default function AssetList() {
  const navigate = useNavigate()
  const outlet = useOutletContext<AuthedOutlet>() as AuthedOutlet | undefined
  const isAdmin = outlet?.user?.role === 'admin'

  const [assets, setAssets] = useState<DatasetAsset[]>([])
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  // —— 搜索状态：提交（回车/按钮）时才生效，本地子串过滤 ——
  const [searchQ, setSearchQ] = useState('')
  const [inputQ, setInputQ] = useState('')

  // —— 数据集根（页面级切换：输入值 / 服务端生效值 / 应用中） ——
  const [rootInput, setRootInput] = useState('')
  const [effectiveRoot, setEffectiveRoot] = useState<string | null>(null)
  const [applyingRoot, setApplyingRoot] = useState(false)

  const loadAssets = useCallback(async () => {
    setLoading(true)
    try {
      const rows = await listAssets()
      setAssets(rows)
      setLoadError(null)
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : '资产列表加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    queueMicrotask(() => {
      if (!cancelled) void loadAssets()
    })
    void (async () => {
      try {
        const info = await getDatasetRoot()
        if (cancelled) return
        setEffectiveRoot(info.root)
        const stored = localStorage.getItem(ROOT_LS_KEY)
        setRootInput(stored !== null && info.is_default ? stored : info.root)
      } catch {
        if (!cancelled) setEffectiveRoot(null)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [loadAssets])

  const applyRoot = async () => {
    const value = rootInput.trim()
    if (!value || applyingRoot) return
    setApplyingRoot(true)
    try {
      const info = await setDatasetRoot(value)
      message.success('数据集根已应用')
      setEffectiveRoot(info.root)
      localStorage.setItem(ROOT_LS_KEY, value)
      await loadAssets()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '数据集根应用失败')
    } finally {
      setApplyingRoot(false)
    }
  }

  const filtered =
    searchQ === ''
      ? assets
      : assets.filter(
          (a) =>
            a.title.toLowerCase().includes(searchQ.toLowerCase()) ||
            a.asset_id.toLowerCase().includes(searchQ.toLowerCase()),
        )

  const columns: TableProps<DatasetAsset>['columns'] = [
    {
      title: '资产',
      dataIndex: 'asset_id',
      width: 220,
      render: (v: string) => <span className="ui-mono">{v}</span>,
    },
    {
      title: '标题',
      dataIndex: 'title',
      render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
    },
  ]

  return (
    <div className="ui-page">
      <PageHeader
        title="内容资产"
        subtitle="只读浏览数据集目录中的影视内容、角色清单与分场结构"
        badge={<span className="ui-count-pill">{`${filtered.length} 部资产`}</span>}
      />

      <div className="ui-config-bar">
        <div className="ui-toolbar-group" style={{ flex: 1, minWidth: 260 }}>
          <span className="ui-config-bar-label">
            <FolderIcon />
            <span>数据集根</span>
          </span>
          <Input
            aria-label="数据集根路径"
            value={rootInput}
            onChange={(e) => setRootInput(e.target.value)}
            placeholder="服务器上的数据集根目录，如 /cache/MovieTags"
            style={{ maxWidth: 380, flex: 1 }}
          />
          {isAdmin && (
            <Button
              onClick={() => void applyRoot()}
              loading={applyingRoot}
              disabled={rootInput.trim() === ''}
            >
              应用
            </Button>
          )}
        </div>
        <Typography.Text className="ui-config-bar-effective">
          {`当前生效：${effectiveRoot ?? '未知'}`}
        </Typography.Text>
      </div>

      <section className="ui-surface" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        <div className="ui-toolbar">
          <Input.Search
            aria-label="标题搜索"
            placeholder="标题或资产 ID 搜索"
            enterButton="搜索"
            value={inputQ}
            onChange={(e) => setInputQ(e.target.value)}
            onSearch={(v) => setSearchQ(v)}
            style={{ width: 300 }}
          />
          <span className="ui-surface-meta">点击任意行进入资产详情与场景时间轴</span>
        </div>

        {loadError !== null && (
          <Alert type="error" showIcon title="资产列表加载失败" description={loadError} />
        )}

        {assets.length === 0 && !loading ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="暂无资产（目录下未扫描到 data/<资产>/content.json）"
          />
        ) : (
          <Table<DatasetAsset>
            rowKey="asset_id"
            columns={columns}
            dataSource={filtered}
            loading={loading}
            onRow={(record) => ({
              onClick: () => navigate(`/assets/${record.asset_id}`),
              style: { cursor: 'pointer' },
            })}
            pagination={{ pageSize: 20, showTotal: (t) => `共 ${t} 条` }}
            size="small"
          />
        )}
      </section>
    </div>
  )
}
