// 内容管理页（数据层重构 Task 12）：数据集目录只读浏览。
// - 数据集根：GET /dataset/root 展示当前生效值（override ?? settings 默认，
//   is_default 提示重启回落）；admin 可 POST /dataset/root 设定（进程内
//   override，坏根 422 透出 detail 且不变更生效值——同评测页根切换交互）。
// - 资产列表：GET /dataset/assets（data/<asset_id>/content.json 扫描，空/坏
//   JSON 目录跳过）；标题搜索为本地子串过滤（提交触发）；行点击进入详情
//   页 /assets/{asset_id}（ContentJSON 浏览）。
// 上传视频/目录导入/媒体预览等 DB 资产登记 UI 已随媒体链下线删除。
import {
  Alert,
  Button,
  Card,
  Empty,
  Input,
  Space,
  Table,
  Typography,
  message,
} from 'antd'
import type { TableProps } from 'antd'
import { useCallback, useEffect, useState } from 'react'
import { useNavigate, useOutletContext } from 'react-router-dom'
import { getDatasetRoot, listAssets, setDatasetRoot, type DatasetAsset } from '../../api/dataset'
import type { AuthedOutlet } from '../Layout'

/** localStorage 记上次输入的数据集根：仅作输入预填（服务端重启后 override
 * 消失、is_default=true 时提示上次选择）；生效值真相以 GET 返回为准。 */
const ROOT_LS_KEY = 'dataset-browse-root'

export default function AssetList() {
  const navigate = useNavigate()
  // 登录态经 Layout 的 Outlet context 下发；裸渲染（无 Router context）
  // 时 undefined → 非 admin 不渲染设定按钮（既有测试兼容）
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

  // 挂载双拉：根（展示生效值 + is_default 时预填 localStorage 存值）与
  // 资产清单两路独立容错，一路挂了不拖累另一路。
  useEffect(() => {
    // 微任务后启动加载（loading 置位在异步边界内，不在 effect 同步置
    // state）；cancelled 丢弃卸载/依赖变更后的过期触发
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

  /** 应用数据集根（admin）：POST 校验通过 → 更新生效展示 + 重拉资产清单
   * （新根的资产）+ 存 localStorage；失败经 message 透出后端 detail，
   * 不变更状态（失败零副作用由后端保证）。 */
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

  // —— 本地标题子串过滤（清单来自磁盘扫描，无后端查询参数）——
  const filtered = searchQ === ''
    ? assets
    : assets.filter(
        (a) =>
          a.title.toLowerCase().includes(searchQ.toLowerCase()) ||
          a.asset_id.toLowerCase().includes(searchQ.toLowerCase()),
      )

  const columns: TableProps<DatasetAsset>['columns'] = [
    { title: '资产', dataIndex: 'asset_id' },
    { title: '标题', dataIndex: 'title' },
  ]

  return (
    <Card title="内容资产">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        <Space wrap>
          <Input
            aria-label="数据集根路径"
            value={rootInput}
            onChange={(e) => setRootInput(e.target.value)}
            placeholder="服务器上的数据集根目录，如 /cache/MovieTags"
            style={{ width: 360 }}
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
          <Typography.Text type="secondary">
            当前生效：{effectiveRoot ?? '未知'}
          </Typography.Text>
        </Space>
        <Input.Search
          aria-label="标题搜索"
          placeholder="标题或资产 ID 搜索"
          enterButton="搜索"
          value={inputQ}
          onChange={(e) => setInputQ(e.target.value)}
          onSearch={(v) => setSearchQ(v)}
          style={{ width: 280 }}
        />
        {loadError !== null && (
          <Alert type="error" showIcon message="资产列表加载失败" description={loadError} />
        )}
        {assets.length === 0 && !loading ? (
          <Empty description="暂无资产（目录下未扫描到 data/<资产>/content.json）" />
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
      </div>
    </Card>
  )
}
