// 证据卡：展示标签的场景证据（场景号 + mm:ss 时间段 + 描述）与联网搜索外链。
// - 默认静态展示，不跳转至内容资产详情页；
// - 显式传入 onEvidenceClick 时支持原位点击回调；
// - 显式传入 collapsible 时每条场景默认单行省略，点击后展开/收起完整内容（用于高密度审核列表）。
import { Tag, Typography } from 'antd'
import { useLayoutEffect, useRef, useState } from 'react'
import { formatTimestamp, type ReviewEvidence } from '../api/review'

interface EvidenceCardProps {
  /** 所属资产 id（保留兼容签名）。 */
  assetId: string
  /** 该标签行的证据明细（后端按行内 evidence_json 解析返回）。 */
  evidence: ReviewEvidence[]
  /** 提供时点击场景证据原位回调给宿主页面。 */
  onEvidenceClick?: (ev: ReviewEvidence) => void
  /** 为 true 时超出一行的场景证据可展开和收起。 */
  collapsible?: boolean
}

function CollapsibleSceneEvidence({ evidence }: { evidence: ReviewEvidence }) {
  const [expanded, setExpanded] = useState(false)
  const [overflows, setOverflows] = useState(false)
  const measureRef = useRef<HTMLSpanElement>(null)

  useLayoutEffect(() => {
    const measure = measureRef.current
    if (!measure) return

    function updateOverflow() {
      if (!measure) return
      const hasOverflow = measure.scrollWidth > measure.clientWidth
      setOverflows(hasOverflow)
      if (!hasOverflow) setExpanded(false)
    }

    updateOverflow()
    const observer = new ResizeObserver(updateOverflow)
    observer.observe(measure)
    return () => observer.disconnect()
  }, [evidence.description])

  return (
    <div className={`ui-evidence-row${expanded ? ' ui-evidence-row--expanded' : ''}`}>
      <Tag color="geekblue" className="ui-evidence-scene-id">{evidence.scene_id}</Tag>
      <span className="ui-evidence-time">
        {`${formatTimestamp(evidence.start_ms)} - ${formatTimestamp(evidence.end_ms)}`}
      </span>
      <div className="ui-evidence-scene-text">
        <span
          ref={measureRef}
          aria-hidden="true"
          className="ui-evidence-measure"
          data-description={evidence.description}
        />
        <span className={`ui-evidence-desc ui-evidence-desc--${expanded ? 'expanded' : 'clamped'}`}>
          {evidence.description}
        </span>
        {overflows && (
          <button
            type="button"
            className="ui-evidence-toggle"
            aria-expanded={expanded}
            aria-label={`${expanded ? '收起' : '展开'}场景 ${evidence.scene_id} 证据`}
            onClick={() => setExpanded((current) => !current)}
          >
            {expanded ? '收起' : '展开'}
          </button>
        )}
      </div>
    </div>
  )
}

export default function EvidenceCard({
  evidence,
  onEvidenceClick,
  collapsible = false,
}: EvidenceCardProps) {
  if (evidence.length === 0) {
    return <Typography.Text type="secondary">暂无证据</Typography.Text>
  }

  if (collapsible) {
    return (
      <div className="ui-evidence-rows">
        {evidence.map((ev, index) => {
          const rowKey = `${ev.scene_id}-${ev.start_ms}-${index}`
          if (ev.url != null) {
            return (
              <div key={`${rowKey}-${ev.url}`} className="ui-evidence-row ui-evidence-row--link">
                <a
                  href={ev.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="ui-evidence-desc ui-evidence-desc--clamped"
                >
                  {ev.description}
                </a>
              </div>
            )
          }
          return <CollapsibleSceneEvidence key={rowKey} evidence={ev} />
        })}
      </div>
    )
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
