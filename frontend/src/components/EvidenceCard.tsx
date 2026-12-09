// 证据卡：展示标签的场景证据（场景号 + mm:ss 时间段 + 描述）与联网搜索外链。
// 库内场景证据默认纯展示，不跳转至内容资产详情页；仅当调用方显式传入
// onEvidenceClick 时支持原位点击回调。
import { Tag, Typography } from 'antd'
import { formatTimestamp, type ReviewEvidence } from '../api/review'

interface EvidenceCardProps {
  /** 所属资产 id（保留兼容签名）。 */
  assetId: string
  /** 该标签行的证据明细（后端按行内 evidence_json 解析返回）。 */
  evidence: ReviewEvidence[]
  /** 提供时点击场景证据原位回调给宿主页面。 */
  onEvidenceClick?: (ev: ReviewEvidence) => void
}

export default function EvidenceCard({ evidence, onEvidenceClick }: EvidenceCardProps) {
  if (evidence.length === 0) {
    return <Typography.Text type="secondary">暂无证据</Typography.Text>
  }

  return (
    <div className="ui-evidence-list">
      {evidence.map((ev) =>
        ev.url != null ? (
          <div key={`${ev.scene_id}-${ev.start_ms}-${ev.url}`} className="ui-evidence-web">
            <a href={ev.url} target="_blank" rel="noopener noreferrer">
              {ev.description}
            </a>
          </div>
        ) : onEvidenceClick !== undefined ? (
          <button
            type="button"
            key={`${ev.scene_id}-${ev.start_ms}`}
            className="ui-evidence-item"
            onClick={() => onEvidenceClick(ev)}
          >
            <Tag
              color="geekblue"
              style={{ marginInlineEnd: 0, flexShrink: 0, fontFamily: 'var(--font-mono)', fontSize: 11.5 }}
            >
              {ev.scene_id}
            </Tag>
            <span className="ui-evidence-time">
              {`${formatTimestamp(ev.start_ms)} - ${formatTimestamp(ev.end_ms)}`}
            </span>
            <span style={{ wordBreak: 'break-word', color: 'var(--ink-primary)' }}>
              {ev.description}
            </span>
          </button>
        ) : (
          <div
            key={`${ev.scene_id}-${ev.start_ms}`}
            className="ui-evidence-item ui-evidence-item--static"
          >
            <Tag
              color="geekblue"
              style={{ marginInlineEnd: 0, flexShrink: 0, fontFamily: 'var(--font-mono)', fontSize: 11.5 }}
            >
              {ev.scene_id}
            </Tag>
            <span className="ui-evidence-time">
              {`${formatTimestamp(ev.start_ms)} - ${formatTimestamp(ev.end_ms)}`}
            </span>
            <span style={{ wordBreak: 'break-word', color: 'var(--ink-primary)' }}>
              {ev.description}
            </span>
          </div>
        ),
      )}
    </div>
  )
}
