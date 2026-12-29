import { useCallback, useEffect, useRef, useState } from 'react'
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
  const requestGenerationRef = useRef(0)

  const load = useCallback(async () => {
    const requestGeneration = ++requestGenerationRef.current
    setState({ loading: true, error: null, content: null, items: [] })
    try {
      const [review, content] = await Promise.all([
        fetchReviewItems({ asset_id: assetId, page_size: 500, status: 'pending' }),
        getAsset(assetId),
      ])
      if (requestGenerationRef.current !== requestGeneration) return
      setState({
        loading: false,
        error: null,
        content,
        items: review.items,
      })
    } catch (err) {
      if (requestGenerationRef.current !== requestGeneration) return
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
    return () => {
      requestGenerationRef.current += 1
    }
  }, [load])

  return { ...state, reload: load }
}
