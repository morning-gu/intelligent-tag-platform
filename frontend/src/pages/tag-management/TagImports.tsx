// 标签导入页（数据层重构 Task 12 同步化）：上传 → 请求内解析 + 治理入库
// → 200 一次性返回 ImportSummary（total/inserted/skipped 统计 + 治理问题/
// 解析失败明细折叠表）。旧任务链 UI（任务历史列表/轮询/详情 Drawer/撤销/
// 导出）已随 /import/tasks* 端点退役删除；坏表头/坏文件 422 经 message
// 透出后端 detail，上传按钮恢复后可修正重传。
import {
  Button,
  Card,
  Collapse,
  Space,
  Statistic,
  Table,
  Typography,
  Upload,
  message,
} from 'antd'
import { useState, type ReactElement } from 'react'
import { importTags, type ImportSummary } from '../../api/imports'

/** 结果摘要视图：total/inserted/skipped 统计 + 治理问题/解析失败折叠明细表。
 * 口径注记（v2）：total 仅计标签定义行（目录行落 tag_catalog 不进计数），
 * inserted 为其中新入库数，skipped = total - inserted。
 * 空明细的折叠面板不渲染。 */
function SummaryView({ summary }: { summary: ImportSummary }) {
  // 折叠面板按需构建（空明细不渲染面板，children 惰性渲染进表格）
  const panels: { key: string; label: string; children: ReactElement }[] = []
  if (summary.issues.length > 0) {
    panels.push({
      key: 'issues',
      label: `治理问题（${summary.issues.length}）`,
      children: (
        <Table<ImportSummary['issues'][number]>
          rowKey={(r) => `${r.tag_name}-${r.code}-${r.detail}`}
          size="small"
          columns={[
            { title: '标签名', dataIndex: 'tag_name' },
            { title: '问题码', dataIndex: 'code' },
            { title: '明细', dataIndex: 'detail' },
          ]}
          dataSource={summary.issues}
          pagination={false}
        />
      ),
    })
  }
  if (summary.parse_errors.length > 0) {
    panels.push({
      key: 'parse_errors',
      label: `解析失败（${summary.parse_errors.length}）`,
      children: (
        <Table<ImportSummary['parse_errors'][number]>
          rowKey={(r) => `${r.row_number}-${r.code}-${r.detail}`}
          size="small"
          columns={[
            { title: '行号', dataIndex: 'row_number', width: 80 },
            {
              title: '标签名',
              dataIndex: 'tag_name',
              render: (v: string | null) => v ?? '—',
            },
            { title: '问题码', dataIndex: 'code' },
            { title: '明细', dataIndex: 'detail' },
          ]}
          dataSource={summary.parse_errors}
          pagination={false}
        />
      ),
    })
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card size="small">
        <Space size="large">
          <Statistic title="传入标签行数" value={summary.total} />
          <Statistic title="新增入库" value={summary.inserted} />
          <Statistic title="跳过" value={summary.skipped} />
        </Space>
      </Card>
      {panels.length === 0 ? (
        <Typography.Text type="success">本批无治理问题与解析失败</Typography.Text>
      ) : (
        // 有明细的面板默认展开（导入后即可见问题），仍可手工折叠
        <Collapse defaultActiveKey={panels.map((p) => p.key)} items={panels} />
      )}
    </div>
  )
}

export default function TagImports() {
  // —— 上传中（同步请求在途）与最近一次导入的结果摘要 ——
  const [uploading, setUploading] = useState(false)
  const [summary, setSummary] = useState<{ fileName: string; data: ImportSummary } | null>(null)

  /** 手动上传：beforeUpload 返回 false 阻断 antd 自带 xhr，改经 apiFetch
   * （统一会话 cookie 与 401 拦截）。同步语义：响应即结果摘要。 */
  async function handleUpload(file: File) {
    if (uploading) return
    setUploading(true)
    try {
      const result = await importTags(file)
      setSummary({ fileName: file.name, data: result })
      message.success('导入完成')
    } catch (err) {
      // 422（坏表头/坏文件）等经 ApiError.message 透出后端 detail
      message.error(err instanceof Error ? err.message : '导入失败')
    } finally {
      setUploading(false)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card title="上传标签文件">
        <Upload
          accept=".xlsx,.xml"
          maxCount={1}
          showUploadList={false}
          disabled={uploading}
          beforeUpload={(file) => {
            void handleUpload(file)
            return false // 阻断 antd 自带上传，改由 handleUpload 走 apiFetch
          }}
        >
          <Button type="primary" loading={uploading}>
            选择 Excel/XML 文件上传
          </Button>
        </Upload>
      </Card>
      {summary !== null && (
        <Card title={`导入结果：${summary.fileName}`}>
          <SummaryView summary={summary.data} />
        </Card>
      )}
    </div>
  )
}
