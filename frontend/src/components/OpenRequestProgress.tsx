import { Space, Tag, Typography } from 'antd'
import type { RequestProgress } from '../api/evalOpen'
import { stages } from '../shared/openStages'

export default function OpenRequestProgress({ value }: { value?: RequestProgress | null }) {
  if (!value) return null
  return (
    <section aria-label="模型请求进度" className="ui-subpanel ui-num" style={{ padding: 12, marginTop: 10 }}>
      <Space wrap size={18}>
        <strong>{value.secondary_concurrency == null ? '在途请求' : '主网关在途'} {value.inflight} / {value.concurrency}</strong>
        {value.secondary_concurrency != null && (
          <strong>第二网关在途 {value.secondary_inflight ?? 0} / {value.secondary_concurrency}</strong>
        )}
        <span>等待调度 {value.queued}</span>
        <span>累计恢复 {value.retries}</span>
      </Space>
      {Object.entries(value.movies).map(([id, movie]) => (
        <div key={id} style={{ marginTop: 10 }}>
          <Space wrap>
            <Typography.Text strong>{movie.title || id}</Typography.Text>
            <Tag color="processing">{stages[movie.stage] ?? movie.stage}</Tag>
            {Object.entries(movie.stages).map(([stage, count]) => (
              <span key={stage}>
                {stages[stage] ?? stage} {count.done} / {count.total}
                {count.retries > 0 && <Typography.Text type="secondary">（恢复 {count.retried} / {count.retries}）</Typography.Text>}
              </span>
            ))}
          </Space>
        </div>
      ))}
    </section>
  )
}
