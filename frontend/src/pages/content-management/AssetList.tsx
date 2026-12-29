// 内容管理页：卡片网格 / 紧凑列表双视图浏览影视资产 + 顶部轻量数据集根配置条。
import {
  Alert,
  Button,
  Empty,
  Input,
  Modal,
  Popover,
  Segmented,
  Space,
  Table,
  Typography,
  Upload,
  message,
} from 'antd'
import type { TableProps, UploadProps } from 'antd'
import { useCallback, useEffect, useState } from 'react'
import { useNavigate, useOutletContext } from 'react-router-dom'
import {
  getDatasetRoot,
  listAssets,
  setDatasetRoot,
  uploadDatasetArchive,
  type DatasetAsset,
} from '../../api/dataset'
import { formatDuration } from '../../api/time'
import { FolderIcon } from '../../components/ui/Icons'
import type { AuthedOutlet } from '../Layout'

const NOWRAP_CELL = { className: 'ui-nowrap' }

export default function AssetList() {
  const navigate = useNavigate()
  const outlet = useOutletContext<AuthedOutlet>() as AuthedOutlet | undefined
  const isAdmin = outlet?.user?.role === 'admin'

  const [assets, setAssets] = useState<DatasetAsset[]>([])
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [searchQ, setSearchQ] = useState('')
  const [inputQ, setInputQ] = useState('')
  const [viewMode, setViewMode] = useState<'table' | 'cards'>('table')

  const [rootInput, setRootInput] = useState('')
  const [effectiveRoot, setEffectiveRoot] = useState<string | null>(null)
  const [applyingRoot, setApplyingRoot] = useState(false)
  const [rootPopoverOpen, setRootPopoverOpen] = useState(false)

  const [uploading, setUploading] = useState(false)

  const handleUpload: UploadProps['customRequest'] = async (options) => {
    const { file, onSuccess, onError } = options
    setUploading(true)
    try {
      const result = await uploadDatasetArchive(file as File)
      onSuccess?.(result)
      setEffectiveRoot(result.dataset_root)
      setRootInput(result.dataset_root)
      Modal.success({
        title: '上传成功',
        content: `已解压 ${result.asset_ids.length} 部资产，数据集根已切换到：${result.root}`,
      })
      await loadAssets()
    } catch (err) {
      onError?.(err as Error)
      // 422 带原因（格式不支持/超限/解压失败/布局不合规）→ Modal 弹窗
      // 展示完整原因（送测人员需要知道差在哪一环）
      Modal.error({
        title: '上传失败',
        content: err instanceof Error ? err.message : '压缩包上传或解压失败',
      })
    } finally {
      setUploading(false)
    }
  }

  const uploadProps: UploadProps = {
    accept: '.zip,.rar',
    customRequest: (opts, info) => void handleUpload(opts, info),
    showUploadList: false,
    disabled: uploading,
    maxCount: 1,
  }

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
        setRootInput(info.root)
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
      setRootPopoverOpen(false)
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
      title: '资产 ID',
      dataIndex: 'asset_id',
      width: '20%',
      ellipsis: true,
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (v: string) => <span className="ui-mono">{v}</span>,
    },
    {
      title: '标题',
      dataIndex: 'title',
      width: '28%',
      ellipsis: true,
      render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
    },
    {
      title: '时长',
      dataIndex: 'duration_ms',
      width: '16%',
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (v: number | null | undefined) => (
        <span className="ui-num">{v == null ? '未知' : formatDuration(v)}</span>
      ),
    },
    {
      title: '角色个数',
      dataIndex: 'character_count',
      width: '12%',
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (v: number | undefined) => <span className="ui-num">{v ?? 0}</span>,
    },
    {
      title: '场景个数',
      dataIndex: 'scene_count',
      width: '12%',
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (v: number | undefined) => <span className="ui-num">{v ?? 0}</span>,
    },
    {
      title: '操作',
      key: 'go',
      width: '12%',
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (_, record) => (
        <Button
          type="link"
          size="small"
          style={{ paddingInline: 0 }}
          onClick={(e) => {
            e.stopPropagation()
            navigate(`/assets/${record.asset_id}`)
          }}
        >
          查看档案 →
        </Button>
      ),
    },
  ]

  const rootEditor = (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10, width: 380 }}>
      <Typography.Text strong style={{ fontSize: 13 }}>
        切换数据集根目录
      </Typography.Text>
      <Input
        aria-label="数据集根路径"
        value={rootInput}
        onChange={(e) => setRootInput(e.target.value)}
        placeholder="输入服务器上的数据集根目录"
      />
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          扫描 data/&lt;资产&gt;/content.json
        </Typography.Text>
        <Button
          type="primary"
          size="small"
          onClick={() => void applyRoot()}
          loading={applyingRoot}
          disabled={rootInput.trim() === ''}
        >
          应用
        </Button>
      </div>
    </div>
  )

  return (
    <div className="ui-page">
      <div className="ui-toolbar">
        <div className="ui-toolbar-group">
          <Input.Search
            aria-label="标题搜索"
            placeholder="搜索片名或资产 ID"
            enterButton="搜索"
            allowClear
            value={inputQ}
            onChange={(e) => setInputQ(e.target.value)}
            onSearch={(v) => setSearchQ(v)}
            style={{ width: 300 }}
          />
          <span className="ui-count-pill">{`${filtered.length} 部资产`}</span>
        </div>
        <Space size={10} wrap>
          {isAdmin && (
            <span className="ui-mono" style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
              支持 .zip / .rar，解压后需含 data/&lt;影片&gt;/content.json
            </span>
          )}
          {isAdmin && (
            <Upload {...uploadProps}>
              <Button loading={uploading} disabled={uploading}>
                上传压缩包
              </Button>
            </Upload>
          )}
          <div className="ui-path-pill">
            <FolderIcon />
            <span className="ui-mono" style={{ fontSize: 12 }}>
              {`当前生效：${effectiveRoot === '' ? '未设置' : effectiveRoot ?? '未知'}`}
            </span>
            {isAdmin && (
              <Popover
                content={rootEditor}
                trigger="click"
                placement="bottomRight"
                open={rootPopoverOpen}
                onOpenChange={setRootPopoverOpen}
              >
                <Button type="link" size="small" style={{ padding: '0 2px', height: 'auto' }}>
                  切换目录
                </Button>
              </Popover>
            )}
          </div>
          <Segmented
            value={viewMode}
            onChange={(v) => setViewMode(v as 'table' | 'cards')}
            options={[
              { value: 'table', label: '列表视图' },
              { value: 'cards', label: '卡片视图' },
            ]}
          />
        </Space>
      </div>

      {loadError !== null && (
        <Alert type="error" showIcon title="资产列表加载失败" description={loadError} />
      )}

      {assets.length === 0 && !loading ? (
        <div className="ui-surface" style={{ padding: '48px 20px' }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="暂无资产（目录下未扫描到 data/<资产>/content.json）"
          />
        </div>
      ) : viewMode === 'cards' ? (
        filtered.length === 0 ? (
          <div className="ui-surface" style={{ padding: '40px 20px' }}>
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未找到匹配的影视资产" />
          </div>
        ) : (
          <div className="ui-asset-grid">
            {filtered.map((asset) => {
              const glyph = asset.title.trim().slice(0, 1) || '影'
              return (
                <button
                  key={asset.asset_id}
                  type="button"
                  className="ui-asset-card"
                  onClick={() => navigate(`/assets/${asset.asset_id}`)}
                >
                  <div className="ui-asset-card-head">
                    <span className="ui-asset-poster" aria-hidden="true">
                      {glyph}
                    </span>
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div
                        style={{
                          fontSize: 15,
                          fontWeight: 600,
                          color: 'var(--ink-primary)',
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {asset.title}
                      </div>
                      <div
                        className="ui-mono"
                        style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 2 }}
                      >
                        {asset.asset_id}
                      </div>
                    </div>
                  </div>
                  <div
                    style={{
                      display: 'flex',
                      flexWrap: 'wrap',
                      gap: '6px 12px',
                      fontSize: 12,
                      color: 'var(--ink-secondary)',
                    }}
                    className="ui-num"
                  >
                    <span>{`时长 ${asset.duration_ms == null ? '未知' : formatDuration(asset.duration_ms)}`}</span>
                    <span>{`角色 ${asset.character_count ?? 0}`}</span>
                    <span>{`场景 ${asset.scene_count ?? 0}`}</span>
                  </div>
                  <div
                    style={{
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      paddingTop: 10,
                      borderTop: '1px solid var(--border-light)',
                      fontSize: 12.5,
                      color: 'var(--accent)',
                      fontWeight: 500,
                    }}
                  >
                    <span style={{ color: 'var(--ink-muted)', fontWeight: 400 }}>影视档案</span>
                    <span>查看档案 →</span>
                  </div>
                </button>
              )
            })}
          </div>
        )
      ) : (
        <section className="ui-surface">
          <Table<DatasetAsset>
            className="ui-compact-list"
            rowKey="asset_id"
            tableLayout="fixed"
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
        </section>
      )}
    </div>
  )
}
