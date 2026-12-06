// 证据卡（Task 10）：审核行的证据明细列表。库内场景证据（url 为 null）：
// 场景号 + 时间段（毫秒 → mm:ss）+ 描述，点击跳内容资产详情并定位到该
// 场景（scene + 起始毫秒入参）；Task 11 起支持宿主页面传入
// onEvidenceClick 原位消费（内容详情页改走播放器 seek + 场景高亮，不再
// 跳转）。联网搜索证据（url 非 null）：渲染外链（新窗口打开）——web 证据
// 的 scene_id（web:序号）与 0ms 时间段是占位锚点，不是库内场景定位，不
// 展示也不参与跳转。
import { Button, Tag, Typography } from 'antd'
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
      {evidence.map((ev) =>
        ev.url != null ? (
          // 联网搜索证据：纯外链，描述即正文；onEvidenceClick 是库内场景
          // 的原位定位协议，对 web 证据无意义，恒走外链。
          <Typography.Text
            key={`${ev.scene_id}-${ev.start_ms}-${ev.url}`}
            style={{ wordBreak: 'break-word' }}
          >
            <a href={ev.url} target="_blank" rel="noopener noreferrer">
              {ev.description}
            </a>
          </Typography.Text>
        ) : (
          <Button
            key={`${ev.scene_id}-${ev.start_ms}`}
            size="small"
            style={{
              justifyContent: 'flex-start',
              // 多行证据：场景号/时间段顶对齐，长描述换行后不悬在中间
              alignItems: 'flex-start',
              height: 'auto',
              paddingInline: 8,
              textAlign: 'left',
              // antd Button 默认 white-space:nowrap，长描述（开放模式单条
              // 可达 120 字）会把按钮顶到近 2000px，宿主表格 min-content
              // 被撑爆后其余列被压到逐字换行。这里放开工换行是根治点。
              whiteSpace: 'normal',
              wordBreak: 'break-word',
            }}
            onClick={() => {
              if (onEvidenceClick !== undefined) {
                onEvidenceClick(ev)
              } else {
                navigate(`/assets/${assetId}?scene=${ev.scene_id}&t=${ev.start_ms}`)
              }
            }}
          >
            <Tag style={{ marginInlineEnd: 8, flexShrink: 0 }}>{ev.scene_id}</Tag>
            {/* 时间段固定单行：按钮是 flex 布局，可收缩的文本会被压到逐字
                换行（竖排观感），这里禁止收缩与换行，只让长描述换行。 */}
            <Typography.Text
              type="secondary"
              style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
            >
              {`${formatTimestamp(ev.start_ms)} - ${formatTimestamp(ev.end_ms)}`}
            </Typography.Text>
            <Typography.Text
              style={{ marginInlineStart: 8, wordBreak: 'break-word' }}
            >
              {ev.description}
            </Typography.Text>
          </Button>
        ),
      )}
    </div>
  )
}
