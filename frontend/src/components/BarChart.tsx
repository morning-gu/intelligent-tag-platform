// 纯 CSS 条形图（Task 9）：不引第三方图表库，每行以「标签 + 轨道 + 填充条 +
// 数值」四段渲染；填充条宽度 = value/max 的百分比（行内 style，便于测试断言）。
// max 可按行显式指定；缺省取全部条目 value 的最大值（全 0 时兜底为 1，避免除零）。
// onRowClick（报告重设计 2026-12-01）：可选行点击——漏斗条点击下钻用；
// 未传时行不可点。

import type { JSX } from 'react'

/** 单条数据：label 左侧文本、value 数值、max 显式上限（可选）、extra 附加说明（可选）。 */
export interface BarItem {
  label: string
  value: number
  max?: number
  extra?: string
}

/** 宽度百分比换算：value/max，clamp 到 [0, 100]，保留两位小数；max ≤ 0 恒 0。 */
function barWidthPercent(value: number, max: number): number {
  if (max <= 0) {
    return 0
  }
  const ratio = Math.min(Math.max(value / max, 0), 1)
  return Math.round(ratio * 10000) / 100
}

export default function BarChart({
  items,
  onRowClick,
}: {
  items: BarItem[]
  /** 行点击（可选——漏斗条点击下钻用）；未传时行不可点。 */
  onRowClick?: (label: string) => void
}): JSX.Element {
  // 缺省上限：全部条目 value 的最大值（空列表/全 0 → 0，逐行再兜底为 1）
  const defaultMax = Math.max(0, ...items.map((item) => item.value))

  const hasExtra = items.some((item) => item.extra !== undefined)

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      {items.map((item) => {
        // 行上限：显式 max（须为正）优先，否则全局缺省；全 0 时取 1 防除零
        const max =
          item.max !== undefined && item.max > 0 ? item.max : defaultMax > 0 ? defaultMax : 1
        const widthPct = barWidthPercent(item.value, max)
        const clickable = onRowClick !== undefined
        return (
          <div
            key={item.label}
            data-testid={`bar-row-${item.label}`}
            className={clickable ? 'ui-bar-row ui-bar-row--clickable' : 'ui-bar-row'}
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 12,
              padding: '4px 6px',
              borderRadius: 6,
              cursor: clickable ? 'pointer' : 'default',
              transition: 'background 0.15s ease',
            }}
            onClick={clickable ? () => onRowClick(item.label) : undefined}
          >
            <span
              title={item.label}
              style={{
                width: 96,
                flexShrink: 0,
                textAlign: 'right',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
                fontSize: 12.5,
                color: 'var(--ink-secondary, #4b5563)',
              }}
            >
              {item.label}
            </span>
            <div
              style={{
                flex: 1,
                height: 10,
                background: '#eaedf3',
                borderRadius: 999,
                overflow: 'hidden',
              }}
            >
              <div
                data-testid="bar-fill"
                style={{
                  width: `${widthPct}%`,
                  height: '100%',
                  background: 'linear-gradient(90deg, #4c6ef5 0%, #3b5bdb 100%)',
                  borderRadius: 999,
                  transition: 'width 0.25s ease',
                }}
              />
            </div>
            <span
              className="ui-num"
              style={{
                width: hasExtra ? 116 : 48,
                flexShrink: 0,
                textAlign: hasExtra ? 'left' : 'right',
                fontSize: 12.5,
                fontWeight: 500,
                color: 'var(--ink-primary, #111827)',
                whiteSpace: 'nowrap',
              }}
            >
              {item.value}
              {item.extra !== undefined && (
                <span
                  style={{
                    marginLeft: 8,
                    fontSize: 12,
                    fontWeight: 400,
                    color: 'var(--ink-muted, #6b7280)',
                  }}
                >
                  {item.extra}
                </span>
              )}
            </span>
          </div>
        )
      })}
    </div>
  )
}
