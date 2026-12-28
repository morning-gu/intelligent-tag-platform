// 审核中心（高密度紧凑列表审核工作台）：
// - 顶部紧凑筛选栏：状态/模式分段 + 影片/目录搜索下拉 + 置信度区间 + 批量操作；
// - 统一扁平列表行（去卡片套卡片），仅展示置信度（不展示相关度/新颖度）；
// - 点击标签行查看场景证据，超出一行时可展开完整文本。
import {
  Alert,
  Button,
  Checkbox,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Progress,
  Segmented,
  Select,
  Space,
  Spin,
  Tag,
  Typography,
  message,
} from 'antd'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { fetchTagCatalog, type TagNode } from '../../api/catalog'
import { ApiError } from '../../api/client'
import {
  batchReviewAssetTags,
  fetchReviewFilters,
  fetchReviewItems,
  reviewAssetTag,
  type ReviewActionPayload,
  type ReviewFilters,
  type ReviewItem,
} from '../../api/review'
import CandidateSourceTags from '../../components/CandidateSourceTags'
import EvidenceCard from '../../components/EvidenceCard'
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
const ALL_MOVIES_KEY = '__all__'
const ALL_FILTER_KEY = '__all__'

interface ModifyFormValues {
  candidate_name?: string
  candidate_description?: string
  comment?: string
}

interface MergeFormValues {
  merge_to_tag_id?: string
  comment?: string
}

/** 泛化值行：命中库内 val_generalized 标签，candidate_name 是实际值（可改）。
 * 固定值库内标签行（tag_id 非空且非泛化）仍不支持审核修改。 */
function isGeneralizedValue(item: ReviewItem | null): boolean {
  return item !== null && item.tag_id !== null && item.tag_type === 'val_generalized'
}

export default function ReviewCenter() {
  const [items, setItems] = useState<ReviewItem[]>([])
  const [total, setTotal] = useState(0)
  const [selectedAssetKey, setSelectedAssetKey] = useState<string>(ALL_MOVIES_KEY)
  const [expandedEvidenceIds, setExpandedEvidenceIds] = useState<number[]>([])
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)

  // 状态默认「全部状态」，顺序为：全部状态 -> 待审核 -> 已通过 -> 已拒绝
  const [status, setStatus] = useState<string | undefined>(undefined)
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

  const effectiveAssetKey =
    selectedAssetKey === ALL_MOVIES_KEY || groups.some((g) => g.assetId === selectedAssetKey)
      ? selectedAssetKey
      : ALL_MOVIES_KEY

  const visibleRows = useMemo(() => {
    return effectiveAssetKey === ALL_MOVIES_KEY
        ? items
        : (groups.find((g) => g.assetId === effectiveAssetKey)?.rows ?? [])
  }, [effectiveAssetKey, groups, items])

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
      setSelectedIds((prev) => prev.filter((id) => id !== item.id))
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
      message.warning(
        isGeneralizedValue(editing) ? '请填写实际值' : '请至少填写一个修改字段（候选名/候选描述）',
      )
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

  const orderedStatuses = [
    ...REVIEW_STATUS_FALLBACK,
    ...(filters?.statuses ?? []).filter((s) => !REVIEW_STATUS_FALLBACK.includes(s as 'pending' | 'approved' | 'rejected')),
  ]
  const statusSegmentOptions = [
    { value: ALL_FILTER_KEY, label: '全部状态' },
    ...orderedStatuses.map((s) => ({
      value: s,
      label: REVIEW_STATUS_LABELS[s] ?? s,
    })),
  ]

  const orderedModes = [
    ...ORIGIN_FALLBACK,
    ...(filters?.modes ?? []).filter(
      (m) => !ORIGIN_FALLBACK.includes(m as 'closed' | 'open' | 'websearch'),
    ),
  ]
  const originSegmentOptions = [
    { value: ALL_FILTER_KEY, label: '全部模式' },
    ...orderedModes.map((m) => ({
      value: m,
      label: ORIGIN_LABELS[m] ?? m,
    })),
  ]

  const dirOptions = (filters?.dirs ?? []).map((d) => ({
    value: d.dir_id,
    label: d.path || d.dir_name,
  }))

  const visibleIds = visibleRows.map((r) => r.id)
  const allVisibleSelected =
    visibleIds.length > 0 && visibleIds.every((id) => selectedIds.includes(id))
  const someVisibleSelected =
    !allVisibleSelected && visibleIds.some((id) => selectedIds.includes(id))

  function toggleSelectAllVisible(checked: boolean) {
    if (checked) {
      setSelectedIds((prev) => [...new Set([...prev, ...visibleIds])])
    } else {
      const visibleSet = new Set(visibleIds)
      setSelectedIds((prev) => prev.filter((id) => !visibleSet.has(id)))
    }
  }

  function toggleRowSelection(id: number, checked: boolean) {
    setSelectedIds((prev) =>
      checked ? (prev.includes(id) ? prev : [...prev, id]) : prev.filter((x) => x !== id),
    )
  }

  function toggleEvidence(id: number) {
    setExpandedEvidenceIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
    )
  }

  const movieOptions = [
    { value: ALL_MOVIES_KEY, label: `全部影片（${items.length} 条）` },
    ...groups.map((g) => {
      const checkedCount = g.rows.filter((r) => selectedIds.includes(r.id)).length
      return {
        value: g.assetId,
        label:
          checkedCount > 0
            ? `${g.title}（${g.rows.length} 条 · 已选 ${checkedCount}）`
            : `${g.title}（${g.rows.length} 条）`,
      }
    }),
  ]

  return (
    <div className="ui-page ui-page--dense">
      <section
        className="ui-surface ui-surface--compact"
        style={{ display: 'flex', flexDirection: 'column', gap: 8, padding: '10px 14px' }}
      >
        <div className="ui-toolbar" style={{ gap: 8 }}>
          <div className="ui-toolbar-group" style={{ gap: 8 }}>
            <Segmented
              size="small"
              aria-label="状态筛选"
              value={status ?? ALL_FILTER_KEY}
              onChange={(v) => setStatus(v === ALL_FILTER_KEY ? undefined : String(v))}
              options={statusSegmentOptions}
            />
            <Segmented
              size="small"
              aria-label="模式筛选"
              value={origin ?? ALL_FILTER_KEY}
              onChange={(v) => setOrigin(v === ALL_FILTER_KEY ? undefined : String(v))}
              options={originSegmentOptions}
            />
          </div>
          <div className="ui-toolbar-group" style={{ gap: 8 }}>
            <Select
              size="small"
              aria-label="影片筛选"
              value={effectiveAssetKey}
              onChange={setSelectedAssetKey}
              showSearch
              optionFilterProp="label"
              options={movieOptions}
              placeholder="按影片筛选"
              style={{ width: 210 }}
            />
            <Select
              size="small"
              aria-label="目录筛选"
              value={dirId}
              onChange={(v) => setDirId(v)}
              options={dirOptions}
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="按目录筛选"
              style={{ width: 180 }}
            />
            <Space size={4}>
              <InputNumber
                size="small"
                placeholder="最低置信度"
                min={0}
                max={1}
                step={0.1}
                value={confidenceMin}
                onChange={(v) => setConfidenceMin(v ?? undefined)}
                style={{ width: 96 }}
              />
              <Typography.Text type="secondary">–</Typography.Text>
              <InputNumber
                size="small"
                placeholder="最高置信度"
                min={0}
                max={1}
                step={0.1}
                value={confidenceMax}
                onChange={(v) => setConfidenceMax(v ?? undefined)}
                style={{ width: 96 }}
              />
            </Space>
          </div>
        </div>

        <div
          className="ui-toolbar"
          style={{ paddingTop: 8, borderTop: '1px solid var(--border-light)', gap: 8 }}
        >
          <div className="ui-toolbar-group" style={{ gap: 8 }}>
            <Checkbox
              checked={allVisibleSelected}
              indeterminate={someVisibleSelected}
              disabled={visibleIds.length === 0}
              onChange={(e) => toggleSelectAllVisible(e.target.checked)}
            >
              全选当前视图
            </Checkbox>
            <Popconfirm
              title={`确认批量通过选中的 ${selectedIds.length} 个标签？`}
              okText="确定"
              cancelText="取消"
              onConfirm={() => void handleBatch('approve')}
            >
              <Button
                type={selectedIds.length > 0 ? 'primary' : 'default'}
                size="small"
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
              <Button
                danger
                size="small"
                disabled={selectedIds.length === 0}
                loading={batchLoading}
              >
                批量拒绝
              </Button>
            </Popconfirm>
            {selectedIds.length > 0 && (
              <span className="ui-count-pill">{`已选 ${selectedIds.length} 项`}</span>
            )}
          </div>
          <span className="ui-count-pill">
            {`共 ${total} 条 · 涉及 ${groups.length} 部影片`}
            {total > GROUPED_PAGE_SIZE
              ? `（仅展示前 ${GROUPED_PAGE_SIZE} 条，请用筛选收窄范围）`
              : ''}
          </span>
        </div>
      </section>

      {loadError !== null && (
        <Alert type="error" showIcon title="审核列表加载失败" description={loadError} />
      )}

      {loading && items.length === 0 ? (
        <div
          className="ui-surface"
          style={{ display: 'flex', justifyContent: 'center', padding: '56px 20px' }}
        >
          <Spin />
        </div>
      ) : visibleRows.length === 0 ? (
        <div className="ui-surface" style={{ padding: '40px 20px' }}>
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前筛选下没有标签" />
        </div>
      ) : (
        <section className="ui-surface ui-review-list ui-compact-list">
          <table className="ui-review-table" aria-label="审核标签列表">
            <thead>
              <tr className="ui-review-header">
                <th scope="col" className="ui-review-cell ui-review-cell--check">
                  <Checkbox
                    aria-label="表头全选当前视图"
                    checked={allVisibleSelected}
                    indeterminate={someVisibleSelected}
                    disabled={visibleIds.length === 0}
                    onChange={(e) => toggleSelectAllVisible(e.target.checked)}
                  />
                </th>
                <th scope="col" className="ui-review-cell">
                  标签
                </th>
                {effectiveAssetKey === ALL_MOVIES_KEY && (
                  <th scope="col" className="ui-review-cell">
                    影片
                  </th>
                )}
                <th scope="col" className="ui-review-cell">
                  目录
                </th>
                <th scope="col" className="ui-review-cell">粒度</th>
                <th scope="col" className="ui-review-cell">任务类型</th>
                <th scope="col" className="ui-review-cell">置信度</th>
                <th scope="col" className="ui-review-cell">状态</th>
                <th scope="col" className="ui-review-cell">
                  操作
                </th>
              </tr>
            </thead>

            {visibleRows.map((item) => {
              const checked = selectedIds.includes(item.id)
              const evidenceOpen = expandedEvidenceIds.includes(item.id)
              const hasDetails = item.evidence.length > 0
              const isDerived = item.candidate_sources?.includes('web_derived')
              const path = isDerived ? '热梗' : item.dir_path ?? item.dir_name ?? '—'
              return (
                <tbody
                  key={item.id}
                  className={`ui-review-row${checked ? ' ui-review-row--selected' : ''}`}
                >
                  <tr
                    className={hasDetails ? 'ui-review-row-main--expandable' : undefined}
                    onClick={() => {
                      if (hasDetails) toggleEvidence(item.id)
                    }}
                  >
                    <td
                      className="ui-review-cell ui-review-cell--check"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <Checkbox
                        aria-label={`选择标签 ${item.tag_name}`}
                        checked={checked}
                        onChange={(e) => toggleRowSelection(item.id, e.target.checked)}
                      />
                    </td>

                    <td className="ui-review-cell" title={item.tag_name}>
                      <Typography.Text strong className="ui-review-tag-name ui-table-text">
                        {item.tag_name}
                      </Typography.Text>
                    </td>

                    {effectiveAssetKey === ALL_MOVIES_KEY && (
                      <td
                        className="ui-review-cell ui-review-meta-movie"
                        title={item.asset_title ?? item.asset_id}
                      >
                        <span className="ui-table-text">{item.asset_title ?? item.asset_id}</span>
                      </td>
                    )}

                    <td
                      className="ui-review-cell ui-review-meta-dir"
                      title={path}
                    >
                      <span className="ui-table-text">{path}</span>
                      <CandidateSourceTags sources={item.candidate_sources ?? []} />
                    </td>

                    <td className="ui-review-cell ui-review-classification">
                      {item.target_type === 'character' ? (
                        <Tag color="magenta">
                          {item.target_name?.trim() && item.target_id
                            ? `角色级 · ${item.target_name.trim()}（${item.target_id}）`
                            : item.target_id
                              ? `角色级 · ${item.target_id}`
                              : '角色级'}
                        </Tag>
                      ) : (
                        <>
                          <Tag color={item.target_type === 'content' ? 'default' : 'cyan'}>
                            {TARGET_TYPE_LABELS[item.target_type] ?? item.target_type}
                          </Tag>
                          {item.target_type === 'scene' && item.target_id && (
                            <Typography.Text type="secondary" className="ui-mono" style={{ fontSize: 12 }}>
                              {item.target_id}
                            </Typography.Text>
                          )}
                        </>
                      )}
                    </td>
                    <td className="ui-review-cell ui-review-classification">
                      <Tag color={ORIGIN_COLORS[item.origin] ?? 'default'}>
                        {ORIGIN_LABELS[item.origin] ?? item.origin}
                      </Tag>
                    </td>

                    <td className="ui-review-cell ui-review-confidence">
                      {item.confidence === null ? (
                        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                          暂无
                        </Typography.Text>
                      ) : (
                        <span className="ui-review-confidence-bar">
                          <Progress
                            percent={Math.round(item.confidence * 100)}
                            size="small"
                          />
                        </span>
                      )}
                    </td>

                    <td className="ui-review-cell ui-review-classification">
                      <Tag color={REVIEW_STATUS_COLORS[item.review_status] ?? 'default'}>
                        {REVIEW_STATUS_LABELS[item.review_status] ?? item.review_status}
                      </Tag>
                    </td>

                    <td
                      className="ui-review-cell"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <div className="ui-review-row-actions">
                        <Popconfirm
                          title="确认通过该标签？"
                          okText="确定"
                          cancelText="取消"
                          onConfirm={() => void handleReview(item, 'approve')}
                        >
                          <Button size="small" type="primary" ghost>
                            通过
                          </Button>
                        </Popconfirm>
                        <Popconfirm
                          title="确认拒绝该标签？"
                          okText="确定"
                          cancelText="取消"
                          onConfirm={() => void handleReview(item, 'reject')}
                        >
                          <Button size="small" danger>
                            拒绝
                          </Button>
                        </Popconfirm>
                        {(item.tag_id === null || item.tag_type === 'val_generalized') && (
                          <Button size="small" onClick={() => openModify(item)}>
                            修改
                          </Button>
                        )}
                        <Button size="small" disabled={isDerived} onClick={() => openMerge(item)}>
                          合并
                        </Button>
                        <Link
                          to={`/review/assets/${item.asset_id}`}
                          aria-label={`内容评审 ${item.tag_name}`}
                        >
                          内容评审
                        </Link>
                      </div>
                    </td>
                  </tr>

                  {evidenceOpen && hasDetails && (
                    <tr>
                      <td colSpan={effectiveAssetKey === ALL_MOVIES_KEY ? 9 : 8} className="ui-review-detail-cell">
                        <div className="ui-review-row-detail">
                          {item.evidence.length > 0 && (
                            <EvidenceCard
                              assetId={item.asset_id}
                              evidence={item.evidence}
                              collapsible
                            />
                          )}
                        </div>
                      </td>
                    </tr>
                  )}
                </tbody>
              )
            })}
          </table>
        </section>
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
          <Form.Item
            name="candidate_name"
            label={isGeneralizedValue(editing) ? '实际值' : '候选名'}
          >
            <Input />
          </Form.Item>
          {!isGeneralizedValue(editing) && (
            <Form.Item name="candidate_description" label="候选描述">
              <Input.TextArea rows={2} />
            </Form.Item>
          )}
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
