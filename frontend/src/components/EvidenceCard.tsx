// 证据卡（Task 10）：审核行的证据明细列表。库内场景证据（url 为 null）：
// 场景号 + 时间段（毫秒 → mm:ss）+ 描述，点击跳内容资产详情并定位到该
// 场景（scene + 起始毫秒入参）；支持宿主页面传入 onEvidenceClick 原位消费。
// 联网搜索证据（url 非 null）：渲染外链（新窗口打开）。
import { Tag, Typography } from 'antd'
import { useNavigate } from 'react-router-dom'
import { formatTimestamp, type ReviewEvidence } from '../api/review'

interface EvidenceCardProps {
  /** 所属资产 id（导航目标 /assets/{asset_id} 的路径参数，场景证据跳转用）。 */
  assetId: string
  /** 该标签行的证据明细（后端按行内 evidence_json 解析返回）。 */
  evidence: ReviewEvidence[]
  /** 提供时点击场景证据不跳转，改回调给宿主页面原位定位（seek + 高亮）。 */
  onEvidenceClick?: (ev: ReviewEvidence) => void
}

export default function EvidenceCard({ assetId, evidence, onEvidenceClick }: EvidenceCardProps) {
  const navigate = useNavigate()

  if (evidence.length === 0) {
    return <Typography.Text type="secondary">暂无证据</Typography.Text>
  }

  return (
    <div className="ui-evidence-list">
      {evidence.map((ev) =>
        ev.url != null ? (
          // 联网搜索证据：纯外链，描述即正文；onEvidenceClick 是库内场景
          // 的原位定位协议，对 web 证据无意义，恒走外链。
          <div key={`${ev.scene_id}-${ev.start_ms}-${ev.url}`} className="ui-evidence-web">
            <a href={ev.url} target="_blank" rel="noopener noreferrer">
              {ev.description}
            </a>
          </div>
        ) : (
          <button
            type="button"
            key={`${ev.scene_id}-${ev.start_ms}`}
            className="ui-evidence-item"
            onClick={() => {
              if (onEvidenceClick !== undefined) {
                onEvidenceClick(ev)
              } else {
                navigate(`/assets/${assetId}?scene=${ev.scene_id}&t=${ev.start_ms}`)
              }
            }}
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
        ),
      )}
    </div>
  )
}
