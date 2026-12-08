// 审核中心（全宽单栏审核工作台）：
// - 顶部双 Segmented 筛选栏：状态（全部状态优先，其次待审核/已通过/已拒绝）+ 模式（全部/闭环/开放/联网搜索），
//   配合目录/置信度筛选与紧凑水平影片快选条，取消浪费空间的双栏布局；
// - 闭环标签按相关度降序排列，开放标签将相关度换算为新颖度（非线性负相关曲线），
//   两者均以带色条与档位标签的可视化指标徽章呈现。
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
  Tooltip,
  Typography,
  message,
} from 'antd'
import { useCallback, useEffect, useMemo, useState } from 'react'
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
import CandidateSourceTags, { WebMemeEvidence } from '../../components/CandidateSourceTags'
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
import { computeOpenNovelty, getNoveltyMeta, getRelevanceMeta } from '../../shared/novelty'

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

/** 排序规则：闭环标签按相关度从高到低排列（null 置后）；混合视图中闭环条目保持内部按相关度降序。 */
function sortReviewRows(rows: ReviewItem[], activeOrigin: string | undefined): ReviewItem[] {
  const byRelevanceDesc = (a: ReviewItem, b: ReviewItem) => {
    if (a.relevance === null && b.relevance === null) return a.id - b.id
    if (a.relevance === null) return 1
    if (b.relevance === null) return -1
    if (b.relevance !== a.relevance) return b.relevance - a.relevance
    return a.id - b.id
  }
  if (activeOrigin === 'closed') {
    return [...rows].sort(byRelevanceDesc)
  }
  const closedSorted = rows.filter((r) => r.origin === 'closed').sort(byRelevanceDesc)
  let closedIdx = 0
  return rows.map((row) => (row.origin === 'closed' ? closedSorted[closedIdx++] : row))
}

/** 相关度（闭环等）/ 新颖度（开放）的可视化状态徽章，替代平庸纯文字。 */
function RelevanceOrNoveltyMeter({ item }: { item: ReviewItem }) {
  const isOpen = item.origin === 'open'
  const label = isOpen ? '新颖度' : '相关度'
  const value = isOpen ? computeOpenNovelty(item.relevance) : item.relevance

  if (value === null) {
    return (
      <span className="ui-score-meter" style={{ color: 'var(--ink-muted)' }}>
        <span>{label}</span>
        <span>暂无</span>
      </span>
    )
  }

  const meta = isOpen ? getNoveltyMeta(value) : getRelevanceMeta(value)
  const pct = Math.round(Math.min(1, Math.max(0, value)) * 100)
  const tooltipTitle = isOpen
    ? `新颖度 ${value.toFixed(2)}（由库词相关度 ${item.relevance?.toFixed(2)} 经曲线 1 - ((r - 0.4)/0.6)^1.6 换算）`
    : `相关度 ${value.toFixed(2)}（${meta.label}）`

  return (
    <Tooltip title={tooltipTitle}>
      <span
        className="ui-score-meter"
        style={{
          color: meta.color,
          background: meta.bg,
          borderColor: meta.border,
        }}
      >
        <span style={{ fontWeight: 500 }}>{label}</span>
        <span className="ui-score-meter-track" aria-hidden="true">
          <span
            className="ui-score-meter-fill"
            style={{ width: `${pct}%`, background: meta.color }}
          />
        </span>
        <strong className="ui-num" style={{ fontSize: 12.5 }}>
          {value.toFixed(2)}
        </strong>
        <span
          style={{
            fontSize: 11,
            fontWeight: 600,
            padding: '0 5px',
            borderRadius: 999,
            background: 'rgba(255, 255, 255, 0.72)',
          }}
        >
          {meta.label}
        </span>
      </span>
    </Tooltip>
  )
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
    const base =
      effectiveAssetKey === ALL_MOVIES_KEY
        ? items
        : (groups.find((g) => g.assetId === effectiveAssetKey)?.rows ?? [])
    return sortReviewRows(base, origin)
  }, [effectiveAssetKey, groups, items, origin])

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

  const sortHint =
    origin === 'closed'
      ? '闭环标签按相关度从高到低排列'
      : origin === 'open'
        ? '开放标签以新颖度替代相关度，默认按置信度升序排列'
        : '闭环标签按相关度降序排列，其余按置信度升序排列'

  return (
    <div className="ui-page">
      <PageHeader
        title="审核中心"
        subtitle="按状态、打标模式与影片快速筛选候选标签，全宽逐条核对证据并批量或单条裁决"
        extra={
          <span className="ui-count-pill" style={{ height: 28, padding: '0 12px' }}>
            {`共 ${total} 条 · 涉及 ${groups.length} 部影片`}
            {total > GROUPED_PAGE_SIZE
              ? `（仅展示前 ${GROUPED_PAGE_SIZE} 条，请用筛选收窄范围）`
              : ''}
          </span>
        }
      />

      <section
        className="ui-surface ui-surface--compact"
        style={{ display: 'flex', flexDirection: 'column', gap: 12 }}
      >
        <div className="ui-toolbar">
          <div className="ui-toolbar-group">
            <Segmented
              aria-label="状态筛选"
              value={status ?? ALL_FILTER_KEY}
              onChange={(v) => setStatus(v === ALL_FILTER_KEY ? undefined : String(v))}
              options={statusSegmentOptions}
            />
            <Segmented
              aria-label="模式筛选"
              value={origin ?? ALL_FILTER_KEY}
              onChange={(v) => setOrigin(v === ALL_FILTER_KEY ? undefined : String(v))}
              options={originSegmentOptions}
            />
          </div>
          <div className="ui-toolbar-group">
            <Select
              aria-label="目录筛选"
              value={dirId}
              onChange={(v) => setDirId(v)}
              options={dirOptions}
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="按目录筛选"
              style={{ width: 200 }}
            />
            <Space size={4}>
              <InputNumber
                placeholder="最低置信度"
                min={0}
                max={1}
                step={0.1}
                value={confidenceMin}
                onChange={(v) => setConfidenceMin(v ?? undefined)}
                style={{ width: 112 }}
              />
              <Typography.Text type="secondary">–</Typography.Text>
              <InputNumber
                placeholder="最高置信度"
                min={0}
                max={1}
                step={0.1}
                value={confidenceMax}
                onChange={(v) => setConfidenceMax(v ?? undefined)}
                style={{ width: 112 }}
              />
            </Space>
          </div>
        </div>

        {groups.length > 0 && (
          <div
            style={{
              paddingTop: 10,
              borderTop: '1px solid var(--border-light)',
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
            }}
            aria-label="影片筛选"
          >
            <div className="ui-toolbar" style={{ gap: 8 }}>
              <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink-secondary)' }}>
                {`按影片筛选（${groups.length} 部）`}
              </span>
              {groups.length > 6 && (
                <Select
                  aria-label="影片下拉筛选"
                  size="small"
                  value={effectiveAssetKey}
                  onChange={setSelectedAssetKey}
                  showSearch
                  optionFilterProp="label"
                  style={{ width: 240 }}
                  options={[
                    { value: ALL_MOVIES_KEY, label: `全部影片（${items.length} 条）` },
                    ...groups.map((g) => ({
                      value: g.assetId,
                      label: `${g.title}（${g.rows.length} 条）`,
                    })),
                  ]}
                />
              )}
            </div>
            <div className="ui-movie-strip">
              <button
                type="button"
                className={`ui-movie-chip${effectiveAssetKey === ALL_MOVIES_KEY ? ' ui-movie-chip--active' : ''}`}
                onClick={() => setSelectedAssetKey(ALL_MOVIES_KEY)}
              >
                <span>全部影片</span>
                <span className="ui-count-pill">{`${items.length} 条`}</span>
              </button>
              {groups.map((group) => {
                const active = effectiveAssetKey === group.assetId
                const checkedCount = group.rows.filter((r) => selectedIds.includes(r.id)).length
                return (
                  <button
                    key={group.assetId}
                    type="button"
                    className={`ui-movie-chip${active ? ' ui-movie-chip--active' : ''}`}
                    onClick={() => setSelectedAssetKey(group.assetId)}
                  >
                    <span>{group.title}</span>
                    <span className="ui-count-pill">{`${group.rows.length} 条`}</span>
                    {checkedCount > 0 && (
                      <span style={{ color: 'var(--accent)', fontWeight: 600, fontSize: 11.5 }}>
                        {`已选 ${checkedCount}`}
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
          </div>
        )}

        <div
          className="ui-toolbar"
          style={{ paddingTop: 10, borderTop: '1px solid var(--border-light)' }}
        >
          <div className="ui-toolbar-group">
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
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {sortHint}
          </Typography.Text>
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
        <div className="ui-surface" style={{ padding: '48px 20px' }}>
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前筛选下没有标签" />
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10, minWidth: 0 }}>
          {visibleRows.map((item) => {
            const checked = selectedIds.includes(item.id)
            const evidenceOpen = expandedEvidenceIds.includes(item.id)
            return (
              <article
                key={item.id}
                className={`ui-review-card${checked ? ' ui-review-card--selected' : ''}`}
              >
                <div className="ui-review-card-top">
                  <div className="ui-review-card-identity">
                    <Checkbox
                      aria-label={`选择标签 ${item.tag_name}`}
                      checked={checked}
                      onChange={(e) => toggleRowSelection(item.id, e.target.checked)}
                      style={{ marginTop: 2 }}
                    />
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 8, minWidth: 0 }}>
                      <Space wrap size={6} align="center">
                        <Typography.Text strong style={{ fontSize: 15 }}>
                          {item.tag_name}
                        </Typography.Text>
                        <Tag
                          color={REVIEW_STATUS_COLORS[item.review_status] ?? 'default'}
                          style={{ marginInlineEnd: 0 }}
                        >
                          {REVIEW_STATUS_LABELS[item.review_status] ?? item.review_status}
                        </Tag>
                        <Tag
                          color={item.target_type === 'content' ? 'default' : 'cyan'}
                          style={{ marginInlineEnd: 0 }}
                        >
                          {TARGET_TYPE_LABELS[item.target_type] ?? item.target_type}
                        </Tag>
                        {item.candidate_sources?.length ? (
                          <CandidateSourceTags sources={item.candidate_sources} />
                        ) : (
                          <Tag
                            color={ORIGIN_COLORS[item.origin] ?? 'default'}
                            style={{ marginInlineEnd: 0 }}
                          >
                            {ORIGIN_LABELS[item.origin] ?? item.origin}
                          </Tag>
                        )}
                      </Space>

                      <div className="ui-review-card-metrics">
                        {effectiveAssetKey === ALL_MOVIES_KEY && (
                          <span>
                            影片：<strong>{item.asset_title ?? item.asset_id}</strong>
                          </span>
                        )}
                        <span>
                          目录：
                          <span style={{ color: 'var(--ink-primary)' }}>
                            {item.dir_path ?? item.dir_name ?? '—'}
                          </span>
                        </span>
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                          <span>置信度</span>
                          {item.confidence === null ? (
                            <Typography.Text type="secondary">暂无</Typography.Text>
                          ) : (
                            <span style={{ width: 96, display: 'inline-block' }}>
                              <Progress
                                percent={Math.round(item.confidence * 100)}
                                size="small"
                              />
                            </span>
                          )}
                        </span>
                        <RelevanceOrNoveltyMeter item={item} />
                      </div>
                    </div>
                  </div>

                  <Space size={6} wrap>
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
                    {item.tag_id === null && (
                      <Button size="small" onClick={() => openModify(item)}>
                        修改
                      </Button>
                    )}
                    <Button size="small" onClick={() => openMerge(item)}>
                      合并
                    </Button>
                  </Space>
                </div>

                {(item.evidence.length > 0 || !!item.web_memes?.length) && (
                  <div
                    style={{
                      paddingTop: 8,
                      borderTop: '1px solid var(--border-light)',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 8,
                    }}
                  >
                    <Space wrap size={10}>
                      {item.evidence.length > 0 && (
                        <Button
                          type="link"
                          size="small"
                          style={{ padding: 0, height: 'auto', fontSize: 12.5 }}
                          onClick={() => toggleEvidence(item.id)}
                        >
                          {evidenceOpen
                            ? `收起场景证据（${item.evidence.length} 段）`
                            : `展开场景证据（${item.evidence.length} 段）`}
                        </Button>
                      )}
                      {!!item.web_memes?.length && (
                        <details>
                          <summary>网页证据</summary>
                          <WebMemeEvidence memes={item.web_memes} />
                        </details>
                      )}
                    </Space>
                    {evidenceOpen && item.evidence.length > 0 && (
                      <div className="ui-subpanel" style={{ padding: 10 }}>
                        <EvidenceCard assetId={item.asset_id} evidence={item.evidence} />
                      </div>
                    )}
                  </div>
                )}
              </article>
            )
          })}
        </div>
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
