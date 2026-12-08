// 审核中心（v2 行即日志）：按影片分组的标签行审核。
import CandidateSourceTags, { WebMemeEvidence } from '../../components/CandidateSourceTags'
import {
  Alert,
  Button,
  Collapse,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Progress,
  Select,
  Space,
  Table,
  Tag,
  Typography,
  message,
} from 'antd'
import type { TableProps } from 'antd'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { ApiError } from '../../api/client'
import { fetchTagCatalog, type TagNode } from '../../api/catalog'
import {
  batchReviewAssetTags,
  fetchReviewFilters,
  fetchReviewItems,
  reviewAssetTag,
  type ReviewActionPayload,
  type ReviewFilters,
  type ReviewItem,
} from '../../api/review'
import EvidenceCard from '../../components/EvidenceCard'
import PageHeader from '../../components/ui/PageHeader'
import {
  ORIGIN_COLORS,
  ORIGIN_FALLBACK,
  ORIGIN_LABELS,
  REVIEW_STATUS_COLORS,
  REVIEW_STATUS_FALLBACK,
  REVIEW_STATUS_LABELS,
  TARGET_TYPE_LABELS,
} from '../../shared/labels'

const GROUPED_PAGE_SIZE = 500

interface ModifyFormValues {
  candidate_name?: string
  candidate_description?: string
  comment?: string
}

interface MergeFormValues {
  merge_to_tag_id?: string
  comment?: string
}

export default function ReviewCenter() {
  const [items, setItems] = useState<ReviewItem[]>([])
  const [total, setTotal] = useState(0)
  const [openKeys, setOpenKeys] = useState<string[]>([])
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)

  const [status, setStatus] = useState<string | undefined>('pending')
  const [dirId, setDirId] = useState<string | undefined>()
  const [confidenceMin, setConfidenceMin] = useState<number | undefined>()
  const [confidenceMax, setConfidenceMax] = useState<number | undefined>()
  const [origin, setOrigin] = useState<string | undefined>()
  const [filters, setFilters] = useState<ReviewFilters | null>(null)

  const [selectedIds, setSelectedIds] = useState<number[]>([])
  const [editing, setEditing] = useState<ReviewItem | null>(null)
  const [merging, setMerging] = useState<ReviewItem | null>(null)
  const [tagOptions, setTagOptions] = useState<TagNode[]>([])
  const [tagSearching, setTagSearching] = useState(false)
  const [batchLoading, setBatchLoading] = useState(false)
  const [modifyForm] = Form.useForm<ModifyFormValues>()
  const [mergeForm] = Form.useForm<MergeFormValues>()

  const loadItems = useCallback(async () => {
    setLoading(true)
    try {
      const res = await fetchReviewItems({
        status,
        confidence_min: confidenceMin,
        confidence_max: confidenceMax,
        dir_id: dirId,
        origin,
        page: 1,
        page_size: GROUPED_PAGE_SIZE,
      })
      setItems(res.items)
      setTotal(res.total)
      setLoadError(null)
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : '审核列表加载失败')
    } finally {
      setLoading(false)
    }
  }, [status, dirId, confidenceMin, confidenceMax, origin])

  const groups = useMemo(() => {
    const map = new Map<string, { assetId: string; title: string; rows: ReviewItem[] }>()
    for (const item of items) {
      const group = map.get(item.asset_id) ?? {
        assetId: item.asset_id,
        title: item.asset_title ?? item.asset_id,
        rows: [],
      }
      group.rows.push(item)
      map.set(item.asset_id, group)
    }
    return [...map.values()]
  }, [items])

  useEffect(() => {
    let cancelled = false
    queueMicrotask(() => {
      if (!cancelled) void loadItems()
    })
    return () => {
      cancelled = true
    }
  }, [loadItems])

  useEffect(() => {
    let cancelled = false
    fetchReviewFilters().then(
      (f) => {
        if (!cancelled) setFilters(f)
      },
      () => {},
    )
    return () => {
      cancelled = true
    }
  }, [])

  function handleReviewError(err: unknown) {
    if (err instanceof ApiError && err.status === 409) {
      message.error('该标签已被他人处理')
      void loadItems()
    } else {
      message.error(err instanceof Error ? err.message : '操作失败')
    }
  }

  async function handleReview(item: ReviewItem, action: 'approve' | 'reject') {
    try {
      await reviewAssetTag(item.id, action)
      message.success(action === 'approve' ? '已通过' : '已拒绝')
      await loadItems()
    } catch (err) {
      handleReviewError(err)
    }
  }

  function openModify(item: ReviewItem) {
    modifyForm.resetFields()
    modifyForm.setFieldsValue({ candidate_name: item.tag_name })
    setEditing(item)
  }

  async function handleModifySubmit() {
    if (editing === null) return
    let values: ModifyFormValues
    try {
      values = await modifyForm.validateFields()
    } catch {
      return
    }
    const candidateName = values.candidate_name?.trim()
    const candidateDescription = values.candidate_description?.trim()
    if (!candidateName && !candidateDescription) {
      message.warning('请至少填写一个修改字段（候选名/候选描述）')
      return
    }
    const comment = values.comment?.trim() || undefined
    const updates: { candidate_name?: string; candidate_description?: string } = {}
    if (candidateName) updates.candidate_name = candidateName
    if (candidateDescription) updates.candidate_description = candidateDescription
    const payload: ReviewActionPayload =
      comment !== undefined ? { ...updates, comment } : updates
    try {
      await reviewAssetTag(editing.id, 'modify', payload)
      message.success('已修改并通过')
      setEditing(null)
      await loadItems()
    } catch (err) {
      handleReviewError(err)
    }
  }

  async function searchTags(q: string) {
    setTagSearching(true)
    try {
      const res = await fetchTagCatalog({ kind: 'tag', q: q || undefined, limit: 20 })
      setTagOptions(res.items)
    } catch {
      setTagOptions([])
    } finally {
      setTagSearching(false)
    }
  }

  function openMerge(item: ReviewItem) {
    mergeForm.resetFields()
    setMerging(item)
    void searchTags('')
  }

  async function handleMergeSubmit() {
    if (merging === null) return
    let values: MergeFormValues
    try {
      values = await mergeForm.validateFields()
    } catch {
      return
    }
    const comment = values.comment?.trim() || undefined
    const mergeTo = values.merge_to_tag_id as string
    const payload: ReviewActionPayload =
      comment !== undefined
        ? { merge_to_tag_id: mergeTo, comment }
        : { merge_to_tag_id: mergeTo }
    try {
      await reviewAssetTag(merging.id, 'merge', payload)
      message.success('已合并到目标标签')
      setMerging(null)
      await loadItems()
    } catch (err) {
      handleReviewError(err)
    }
  }

  async function handleBatch(action: 'approve' | 'reject') {
    setBatchLoading(true)
    try {
      const res = await batchReviewAssetTags(selectedIds, action)
      const failed = res.results.filter((r) => !r.ok)
      const actionLabel = action === 'approve' ? '通过' : '拒绝'
      if (failed.length === 0) {
        message.success(`批量${actionLabel}成功（${res.results.length} 条）`)
      } else {
        const details = [...new Set(failed.map((f) => f.detail ?? '未知原因'))].join('；')
        message.warning(
          `批量操作：成功 ${res.results.length - failed.length} 条，失败 ${failed.length} 条（${details}）`,
        )
      }
      setSelectedIds([])
      await loadItems()
    } catch (err) {
      handleReviewError(err)
    } finally {
      setBatchLoading(false)
    }
  }

  const statusOptions = (filters?.statuses ?? REVIEW_STATUS_FALLBACK).map((s) => ({
    value: s,
    label: REVIEW_STATUS_LABELS[s] ?? s,
  }))
  const originOptions = (filters?.modes ?? ORIGIN_FALLBACK).map((o) => ({
    value: o,
    label: ORIGIN_LABELS[o] ?? o,
  }))
  const dirOptions = (filters?.dirs ?? []).map((d) => ({
    value: d.dir_id,
    label: d.path || d.dir_name,
  }))

  const columns: TableProps<ReviewItem>['columns'] = [
    {
      title: '标签名',
      dataIndex: 'tag_name',
      render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
    },
    {
      title: '目录',
      dataIndex: 'dir_path',
      render: (_: string | null, item) => (
        <Typography.Text style={{ color: 'var(--ink-secondary)' }}>
          {item.dir_path ?? item.dir_name ?? '—'}
        </Typography.Text>
      ),
    },
    {
      title: '粒度',
      dataIndex: 'target_type',
      width: 82,
      render: (v: string) => (
        <Tag color={v === 'content' ? 'default' : 'cyan'}>{TARGET_TYPE_LABELS[v] ?? v}</Tag>
      ),
    },
    {
      title: '来源',
      dataIndex: 'origin',
      render: (v: string, row: ReviewItem) =>
        row.candidate_sources?.length ? (
          <Space orientation="vertical" size={4}>
            <CandidateSourceTags sources={row.candidate_sources} />
            {!!row.web_memes?.length && (
              <details>
                <summary>网页证据</summary>
                <WebMemeEvidence memes={row.web_memes} />
              </details>
            )}
          </Space>
        ) : (
          <Tag color={ORIGIN_COLORS[v] ?? 'default'}>{ORIGIN_LABELS[v] ?? v}</Tag>
        ),
    },
    {
      title: '置信度',
      dataIndex: 'confidence',
      width: 130,
      render: (v: number | null) =>
        v === null ? (
          <Typography.Text type="secondary">暂无</Typography.Text>
        ) : (
          <Progress percent={Math.round(v * 100)} size="small" />
        ),
    },
    {
      title: '相关度',
      dataIndex: 'relevance',
      width: 78,
      align: 'right',
      render: (v: number | null) =>
        v === null ? <Typography.Text type="secondary">暂无</Typography.Text> : v.toFixed(2),
    },
    {
      title: '状态',
      dataIndex: 'review_status',
      width: 88,
      render: (v: string) => (
        <Tag color={REVIEW_STATUS_COLORS[v] ?? 'default'}>{REVIEW_STATUS_LABELS[v] ?? v}</Tag>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 196,
      render: (_, item) => (
        <Space size={2}>
          <Popconfirm
            title="确认通过该标签？"
            okText="确定"
            cancelText="取消"
            onConfirm={() => void handleReview(item, 'approve')}
          >
            <Button type="link" size="small" style={{ paddingInline: 6 }}>
              通过
            </Button>
          </Popconfirm>
          <Popconfirm
            title="确认拒绝该标签？"
            okText="确定"
            cancelText="取消"
            onConfirm={() => void handleReview(item, 'reject')}
          >
            <Button type="link" size="small" danger style={{ paddingInline: 6 }}>
              拒绝
            </Button>
          </Popconfirm>
          {item.tag_id === null && (
            <Button
              type="link"
              size="small"
              style={{ paddingInline: 6 }}
              onClick={() => openModify(item)}
            >
              修改
            </Button>
          )}
          <Button
            type="link"
            size="small"
            style={{ paddingInline: 6 }}
            onClick={() => openMerge(item)}
          >
            合并
          </Button>
        </Space>
      ),
    },
  ]

  const allExpanded = groups.length > 0 && openKeys.length === groups.length

  return (
    <div className="ui-page">
      <PageHeader
        title="审核中心"
        subtitle="按影片分组逐条审核候选标签与场景证据，默认优先呈现低置信度条目"
        extra={
          <Typography.Text type="secondary" className="ui-count-pill" style={{ height: 28, padding: '0 12px' }}>
            {`共 ${total} 条 · 涉及 ${groups.length} 部影片`}
            {total > GROUPED_PAGE_SIZE
              ? `（仅展示前 ${GROUPED_PAGE_SIZE} 条，请用筛选收窄范围）`
              : ''}
          </Typography.Text>
        }
      />

      <section
        className="ui-surface ui-surface--compact"
        style={{ display: 'flex', flexDirection: 'column', gap: 14 }}
      >
        <div className="ui-toolbar-group">
          <Select
            aria-label="状态筛选"
            value={status}
            onChange={(v) => {
              setStatus(v)
            }}
            options={statusOptions}
            allowClear
            placeholder="状态"
            style={{ width: 136 }}
          />
          <Select
            aria-label="目录筛选"
            value={dirId}
            onChange={(v) => {
              setDirId(v)
            }}
            options={dirOptions}
            allowClear
            showSearch
            optionFilterProp="label"
            placeholder="目录"
            style={{ width: 220 }}
          />
          <Space size={6}>
            <InputNumber
              placeholder="最低置信度"
              min={0}
              max={1}
              step={0.1}
              value={confidenceMin}
              onChange={(v) => {
                setConfidenceMin(v ?? undefined)
              }}
              style={{ width: 122 }}
            />
            <Typography.Text type="secondary">–</Typography.Text>
            <InputNumber
              placeholder="最高置信度"
              min={0}
              max={1}
              step={0.1}
              value={confidenceMax}
              onChange={(v) => {
                setConfidenceMax(v ?? undefined)
              }}
              style={{ width: 122 }}
            />
          </Space>
          <Select
            aria-label="来源筛选"
            value={origin}
            onChange={(v) => {
              setOrigin(v)
            }}
            options={originOptions}
            allowClear
            placeholder="来源"
            style={{ width: 124 }}
          />
        </div>

        <div
          className="ui-toolbar"
          style={{ paddingTop: 12, borderTop: '1px solid var(--border-light)' }}
        >
          <div className="ui-toolbar-group">
            <Popconfirm
              title={`确认批量通过选中的 ${selectedIds.length} 个标签？`}
              okText="确定"
              cancelText="取消"
              onConfirm={() => void handleBatch('approve')}
            >
              <Button
                type={selectedIds.length > 0 ? 'primary' : 'default'}
                disabled={selectedIds.length === 0}
                loading={batchLoading}
              >
                批量通过
              </Button>
            </Popconfirm>
            <Popconfirm
              title={`确认批量拒绝选中的 ${selectedIds.length} 个标签？`}
              okText="确定"
              cancelText="取消"
              onConfirm={() => void handleBatch('reject')}
            >
              <Button danger disabled={selectedIds.length === 0} loading={batchLoading}>
                批量拒绝
              </Button>
            </Popconfirm>
            {selectedIds.length > 0 && (
              <span className="ui-count-pill">{`已选 ${selectedIds.length} 项`}</span>
            )}
          </div>
          {groups.length > 0 && (
            <Button
              type="text"
              size="small"
              onClick={() =>
                setOpenKeys(allExpanded ? [] : groups.map((group) => group.assetId))
              }
            >
              {allExpanded ? '全部收起' : '展开全部'}
            </Button>
          )}
        </div>
      </section>

      {loadError !== null && (
        <Alert type="error" showIcon title="审核列表加载失败" description={loadError} />
      )}

      {groups.length === 0 ? (
        loading ? null : (
          <div className="ui-surface" style={{ padding: '44px 20px' }}>
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前筛选下没有标签" />
          </div>
        )
      ) : (
        <Collapse
          activeKey={openKeys}
          onChange={(keys) => setOpenKeys(keys as string[])}
          items={groups.map((group) => ({
            key: group.assetId,
            label: (
              <Space size={10}>
                <Typography.Text strong>{group.title}</Typography.Text>
                <Tag style={{ marginInlineEnd: 0 }}>{`${group.rows.length} 条`}</Tag>
              </Space>
            ),
            children: (
              <Table<ReviewItem>
                rowKey="id"
                columns={columns}
                dataSource={group.rows}
                loading={loading}
                rowSelection={{
                  selectedRowKeys: selectedIds,
                  onChange: (keys) => {
                    const groupIds = new Set(group.rows.map((row) => row.id))
                    const kept = selectedIds.filter((id) => !groupIds.has(id))
                    setSelectedIds([...kept, ...keys.map(Number)])
                  },
                }}
                expandable={{
                  expandedRowRender: (item) => (
                    <div className="ui-subpanel">
                      <EvidenceCard assetId={item.asset_id} evidence={item.evidence} />
                    </div>
                  ),
                  rowExpandable: (item) => item.evidence.length > 0,
                }}
                pagination={false}
                size="small"
              />
            ),
          }))}
        />
      )}

      <Modal
        title={`修改标签：${editing?.tag_name ?? ''}`}
        open={editing !== null}
        okText="确定"
        cancelText="取消"
        onOk={() => void handleModifySubmit()}
        onCancel={() => setEditing(null)}
      >
        <Form form={modifyForm} layout="vertical" style={{ marginTop: 8 }}>
          <Form.Item name="candidate_name" label="候选名">
            <Input />
          </Form.Item>
          <Form.Item name="candidate_description" label="候选描述">
            <Input.TextArea rows={2} />
          </Form.Item>
          <Form.Item name="comment" label="备注">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={`合并标签：${merging?.tag_name ?? ''}`}
        open={merging !== null}
        okText="确定"
        cancelText="取消"
        onOk={() => void handleMergeSubmit()}
        onCancel={() => setMerging(null)}
      >
        <Form form={mergeForm} layout="vertical" style={{ marginTop: 8 }}>
          <Form.Item
            name="merge_to_tag_id"
            label="合并目标（库内标签）"
            extra="合并后库内标签保留为标准名，本行候选名记为它的别名；要新建标签请直接「通过」（按目录入库）"
            rules={[{ required: true, message: '请选择合并目标标签' }]}
          >
            <Select
              aria-label="搜索标准标签"
              showSearch
              filterOption={false}
              loading={tagSearching}
              onSearch={(q) => void searchTags(q)}
              options={tagOptions.map((t) => ({ value: t.id, label: t.name }))}
              placeholder="搜索并选择标准标签"
              style={{ width: '100%' }}
            />
          </Form.Item>
          <Form.Item name="comment" label="备注">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
