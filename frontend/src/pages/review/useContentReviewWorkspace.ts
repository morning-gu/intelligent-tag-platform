import { useCallback, useEffect, useState } from 'react'
import { getAsset, type DatasetContent } from '../../api/dataset'
import { fetchReviewItems, type ReviewItem } from '../../api/review'

export interface ContentReviewDataState {
  loading: boolean
  error: string | null
  content: DatasetContent | null
  items: ReviewItem[]
}

export function useContentReviewWorkspace(assetId: string) {
  const [state, setState] = useState<ContentReviewDataState>({
    loading: true,
    error: null,
    content: null,
    items: [],
  })

  const load = useCallback(async () => {
    setState((current) => ({ ...current, loading: true }))
    try {
      const [review, content] = await Promise.all([
        fetchReviewItems({ asset_id: assetId, page_size: 500 }),
        getAsset(assetId),
      ])
      setState({
        loading: false,
        error: null,
        content,
        items: review.items,
      })
    } catch (err) {
      setState({
        loading: false,
        error: err instanceof Error ? err.message : '内容评审数据加载失败',
        content: null,
        items: [],
      })
    }
  }, [assetId])

  useEffect(() => {
    void load()
  }, [load])

  return { ...state, reload: load }
}
