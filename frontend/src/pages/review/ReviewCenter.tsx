// 审核中心（影片折叠式审核工作台）：
// - 顶部保留状态/模式/影片/目录/置信度筛选与批量操作；
// - 影片行展示片名、已审/总数与内容评审入口，点击影片行展开标签列表；
// - 影片内按内容/场景/角色分段，默认内容级；证据明细在内容评审详情页查看。
import {
  Alert,
  Button,
  Checkbox,
  Collapse,
  Empty,
  InputNumber,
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
import {
  ORIGIN_COLORS,
  ORIGIN_FALLBACK,
  ORIGIN_LABELS,
  REVIEW_STATUS_COLORS,
  REVIEW_STATUS_FALLBACK,
  REVIEW_STATUS_LABELS,
} from '../../shared/labels'
import ReviewActionDialogs from './ReviewActionDialogs'
import './ReviewCenter.css'

const GROUPED_PAGE_SIZE = 500
const ALL_MOVIES_KEY = '__all__'
const ALL_FILTER_KEY = '__all__'

type ReviewDimension = 'content' | 'scene' | 'character'

interface MovieReviewGroup {
  assetId: string
  title: string
  rows: ReviewItem[]
  reviewedCount: number
  originCounts: Record<string, number>
  dimensionRows: Record<ReviewDimension, ReviewItem[]>
}

const REVIEW_DIMENSIONS: ReviewDimension[] = ['content', 'scene', 'character']
const REVIEW_DIMENSION_LABELS: Record<ReviewDimension, string> = {
  content: '内容',
  scene: '场景',
  character: '角色',
}

function isReviewed(item: ReviewItem): boolean {
  return item.review_status === 'approved' || item.review_status === 'rejected'
}

function dimensionOf(targetType: string): ReviewDimension {
  return REVIEW_DIMENSIONS.includes(targetType as ReviewDimension)
    ? (targetType as ReviewDimension)
    : 'content'
}

export default function ReviewCenter() {
  const [items, setItems] = useState<ReviewItem[]>([])
  const [total, setTotal] = useState(0)
  const [selectedAssetKey, setSelectedAssetKey] = useState<string>(ALL_MOVIES_KEY)
  const [expandedAssetIds, setExpandedAssetIds] = useState<string[]>([])
  const [activeDimensions, setActiveDimensions] = useState<Record<string, ReviewDimension>>({})
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)

  const [status, setStatus] = useState<string | undefined>(undefined)
  const [dirId, setDirId] = useState<string | undefined>()
  const [confidenceMin, setConfidenceMin] = useState<number | undefined>()
  const [confidenceMax, setConfidenceMax] = useState<number | undefined>()
  const [origin, setOrigin] = useState<string | undefined>()
  const [filters, setFilters] = useState<ReviewFilters | null>(null)

  const [selectedIds, setSelectedIds] = useState<number[]>([])
  const [editing, setEditing] = useState<ReviewItem | null>(null)
  const [merging, setMerging] = useState<ReviewItem | null>(null)
  const [batchLoading, setBatchLoading] = useState(false)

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

  const groups = useMemo<MovieReviewGroup[]>(() => {
    const map = new Map<string, MovieReviewGroup>()
    for (const item of items) {
      const group = map.get(item.asset_id) ?? {
        assetId: item.asset_id,
        title: item.asset_title ?? item.asset_id,
        rows: [],
        reviewedCount: 0,
        originCounts: {},
        dimensionRows: { content: [], scene: [], character: [] },
      }
      if (isReviewed(item)) group.reviewedCount += 1
      group.originCounts[item.origin] = (group.originCounts[item.origin] ?? 0) + 1
      group.dimensionRows[dimensionOf(item.target_type)].push(item)
      group.rows.push(item)
      map.set(item.asset_id, group)
    }
    return [...map.values()]
  }, [items])

  const effectiveAssetKey =
    selectedAssetKey === ALL_MOVIES_KEY || groups.some((group) => group.assetId === selectedAssetKey)
      ? selectedAssetKey
      : ALL_MOVIES_KEY

  const visibleGroups = useMemo(() => {
    return effectiveAssetKey === ALL_MOVIES_KEY
      ? groups
      : groups.filter((group) => group.assetId === effectiveAssetKey)
  }, [effectiveAssetKey, groups])

  const visibleRows = useMemo(() => {
    const expandedSet = new Set(expandedAssetIds)
    return visibleGroups
      .filter((group) => expandedSet.has(group.assetId))
      .flatMap((group) => group.dimensionRows[activeDimensions[group.assetId] ?? 'content'])
  }, [activeDimensions, expandedAssetIds, visibleGroups])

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
    setEditing(item)
  }

  async function submitModify(payload: ReviewActionPayload): Promise<boolean> {
    if (editing === null) return false
    try {
      await reviewAssetTag(editing.id, 'modify', payload)
      message.success('已修改并通过')
      setEditing(null)
      await loadItems()
      return true
    } catch (err) {
      handleReviewError(err)
      return false
    }
  }

  function openMerge(item: ReviewItem) {
    setMerging(item)
  }

  async function submitMerge(payload: ReviewActionPayload): Promise<boolean> {
    if (merging === null) return false
    try {
      await reviewAssetTag(merging.id, 'merge', payload)
      message.success('已合并到目标标签')
      setMerging(null)
      await loadItems()
      return true
    } catch (err) {
      handleReviewError(err)
      return false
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
    ...(filters?.statuses ?? []).filter(
      (s) => !REVIEW_STATUS_FALLBACK.includes(s as 'pending' | 'approved' | 'rejected'),
    ),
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

  const movieOptions = [
    { value: ALL_MOVIES_KEY, label: `全部影片（${items.length} 条）` },
    ...groups.map((group) => {
      const checkedCount = group.rows.filter((row) => selectedIds.includes(row.id)).length
      return {
        value: group.assetId,
        label:
          checkedCount > 0
            ? `${group.title}（${group.rows.length} 条 · 已选 ${checkedCount}）`
            : `${group.title}（${group.rows.length} 条）`,
      }
    }),
  ]

  const visibleIds = visibleRows.map((row) => row.id)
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

  function handleDimensionChange(assetId: string, dimension: ReviewDimension) {
    setActiveDimensions((prev) => ({ ...prev, [assetId]: dimension }))
  }

  function toggleGroupSelection(
    group: MovieReviewGroup,
    dimension: ReviewDimension,
    checked: boolean,
  ) {
    const ids = group.dimensionRows[dimension].map((row) => row.id)
    if (checked) {
      setSelectedIds((prev) => [...new Set([...prev, ...ids])])
      return
    }
    const remove = new Set(ids)
    setSelectedIds((prev) => prev.filter((id) => !remove.has(id)))
  }

  const collapseItems = visibleGroups.map((group) => {
    const dimension = activeDimensions[group.assetId] ?? 'content'
    const dimensionRows = group.dimensionRows[dimension]
    const dimensionChecked = dimensionRows.every((row) => selectedIds.includes(row.id))
    const dimensionIndeterminate =
      dimensionRows.some((row) => selectedIds.includes(row.id)) && !dimensionChecked
    const pendingCount = group.rows.length - group.reviewedCount
    const reviewProgress =
      group.rows.length === 0 ? 0 : Math.round((group.reviewedCount / group.rows.length) * 100)

    return {
      key: group.assetId,
      label: (
        <div className="review-movie-row">
          <div className="review-movie-main">
            <div className="review-movie-title">
              <Typography.Text strong ellipsis className="review-movie-name" title={group.title}>
                {group.title}
              </Typography.Text>
              <span className="review-movie-id" title={group.assetId}>
                {group.assetId}
              </span>
            </div>
            <div className="review-movie-stats">
              <span className="review-movie-stat review-movie-stat--pending">
                待审 {pendingCount}
              </span>
              {REVIEW_DIMENSIONS.map((key) => (
                <span key={key} className="review-movie-stat">
                  {REVIEW_DIMENSION_LABELS[key]} {group.dimensionRows[key].length}
                </span>
              ))}
              {Object.entries(group.originCounts).map(([origin, count]) => (
                <span key={origin} className="review-movie-stat">
                  {ORIGIN_LABELS[origin] ?? origin} {count}
                </span>
              ))}
            </div>
          </div>
          <div className="review-movie-progress">
            <Progress percent={reviewProgress} showInfo={false} size="small" />
            <span className="review-movie-count" aria-label={`${group.title}标签数量`}>
              已审核{group.reviewedCount}/{group.rows.length}
            </span>
          </div>
        </div>
      ),
      extra: (
        <Link
          className="review-movie-review-link"
          to={`/review/assets/${group.assetId}`}
          onClick={(event) => event.stopPropagation()}
        >
          <span>内容评审</span>
          <span className="review-movie-review-arrow" aria-hidden="true">
            ›
          </span>
        </Link>
      ),
      children: (
        <div className="review-movie-panel">
          <Segmented
            size="small"
            className="review-dimension-switch"
            aria-label={`${group.title}标签维度`}
            value={dimension}
            onChange={(value) => handleDimensionChange(group.assetId, value as ReviewDimension)}
            options={REVIEW_DIMENSIONS.map((key) => ({
              value: key,
              label: `${REVIEW_DIMENSION_LABELS[key]} ${group.dimensionRows[key].length}`,
            }))}
          />
          {dimensionRows.length === 0 ? (
            <Empty
              className="review-dimension-empty"
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={`该影片暂无${REVIEW_DIMENSION_LABELS[dimension]}级标签`}
            />
          ) : (
            <table
              className="ui-review-table"
              aria-label={`${group.title}${REVIEW_DIMENSION_LABELS[dimension]}级标签列表`}
            >
              <thead>
                <tr className="ui-review-header">
                  <th scope="col" className="ui-review-cell ui-review-cell--check">
                    <Checkbox
                      aria-label={`全选${group.title}${REVIEW_DIMENSION_LABELS[dimension]}级标签`}
                      checked={dimensionChecked}
                      indeterminate={dimensionIndeterminate}
                      onChange={(event) =>
                        toggleGroupSelection(group, dimension, event.target.checked)
                      }
                    />
                  </th>
                  <th scope="col" className="ui-review-cell">标签</th>
                  <th scope="col" className="ui-review-cell">目录</th>
                  <th scope="col" className="ui-review-cell">对象</th>
                  <th scope="col" className="ui-review-cell">任务类型</th>
                  <th scope="col" className="ui-review-cell">置信度</th>
                  <th scope="col" className="ui-review-cell">状态</th>
                  <th scope="col" className="ui-review-cell">操作</th>
                </tr>
              </thead>
              {dimensionRows.map((item) => {
                const checked = selectedIds.includes(item.id)
                const isDerived = item.candidate_sources?.includes('web_derived')
                const path = isDerived ? '热梗' : item.dir_path ?? item.dir_name ?? '—'

                return (
                  <tbody
                    key={item.id}
                    className={`ui-review-row${checked ? ' ui-review-row--selected' : ''}`}
                  >
                    <tr>
                      <td
                        className="ui-review-cell ui-review-cell--check"
                        onClick={(event) => event.stopPropagation()}
                      >
                        <Checkbox
                          aria-label={`选择标签 ${item.tag_name}`}
                          checked={checked}
                          onChange={(event) => toggleRowSelection(item.id, event.target.checked)}
                        />
                      </td>
                      <td className="ui-review-cell" title={item.tag_name}>
                        <Typography.Text strong className="ui-review-tag-name ui-table-text">
                          {item.tag_name}
                        </Typography.Text>
                      </td>
                      <td className="ui-review-cell ui-review-meta-dir" title={path}>
                        <span className="ui-table-text">{path}</span>
                        <CandidateSourceTags sources={item.candidate_sources ?? []} />
                      </td>
                      <td className="ui-review-cell ui-review-target">
                        {item.target_type === 'character' ? (
                          item.target_name?.trim() || item.target_id || '—'
                        ) : item.target_type === 'scene' ? (
                          item.target_id || '—'
                        ) : (
                          <Typography.Text type="secondary">全片</Typography.Text>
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
                            <Progress percent={Math.round(item.confidence * 100)} size="small" />
                          </span>
                        )}
                      </td>
                      <td className="ui-review-cell ui-review-classification">
                        <Tag color={REVIEW_STATUS_COLORS[item.review_status] ?? 'default'}>
                          {REVIEW_STATUS_LABELS[item.review_status] ?? item.review_status}
                        </Tag>
                      </td>
                      <td className="ui-review-cell" onClick={(event) => event.stopPropagation()}>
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
                          <Button
                            size="small"
                            disabled={isDerived}
                            onClick={() => openMerge(item)}
                          >
                            合并
                          </Button>
                        </div>
                      </td>
                    </tr>
                  </tbody>
                )
              })}
            </table>
          )}
        </div>
      ),
    }
  })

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
      ) : visibleGroups.length === 0 ? (
        <div className="ui-surface" style={{ padding: '40px 20px' }}>
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前筛选下没有标签" />
        </div>
      ) : (
        <section className="ui-surface ui-review-list ui-compact-list review-movie-list">
          <Collapse
            aria-label="影片标签列表"
            activeKey={expandedAssetIds}
            onChange={(keys) => {
              const nextKeys = Array.isArray(keys) ? keys : keys === '' ? [] : [keys]
              setExpandedAssetIds(nextKeys.map(String))
            }}
            items={collapseItems}
          />
        </section>
      )}

      <ReviewActionDialogs
        modifyItem={editing}
        mergeItem={merging}
        onModifyClose={() => setEditing(null)}
        onMergeClose={() => setMerging(null)}
        onModifySubmit={submitModify}
        onMergeSubmit={submitMerge}
      />
    </div>
  )
}
