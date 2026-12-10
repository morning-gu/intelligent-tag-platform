// 证据卡测试：库内场景证据默认静态展示（不跳转内容资产详情）；
// 显式传入 onEvidenceClick 时支持原位回调；联网搜索证据（url 非 null）渲染外链。
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import EvidenceCard from './EvidenceCard'
import type { ReviewEvidence } from '../api/review'

const EVIDENCE: ReviewEvidence[] = [
  { scene_id: 's2', start_ms: 65_000, end_ms: 71_000, description: '主角争执推搡' },
  { scene_id: 's5', start_ms: 0, end_ms: 3_000, description: '片头冲突镜头' },
]

const WEB_EVIDENCE: ReviewEvidence[] = [
  {
    scene_id: 'web:1',
    start_ms: 0,
    end_ms: 0,
    description: '《示例电影》— 获奖记录',
    url: 'https://example.test/award',
  },
  {
    scene_id: 'web:2',
    start_ms: 0,
    end_ms: 0,
    description: '《示例电影》— 改编信息',
    url: null,
  },
]

describe('EvidenceCard 证据卡', () => {
  it('默认静态展示场景号、mm:ss 时间段与描述，不渲染跳转按钮', () => {
    render(<EvidenceCard assetId="a1" evidence={EVIDENCE} />)

    expect(screen.getByText('s2')).toBeInTheDocument()
    expect(screen.getByText('01:05 - 01:11')).toBeInTheDocument()
    expect(screen.getByText('主角争执推搡')).toBeInTheDocument()
    expect(screen.getByText('s5')).toBeInTheDocument()
    expect(screen.getByText('00:00 - 00:03')).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('evidence 为空时展示空态提示且不渲染可点击项', () => {
    render(<EvidenceCard assetId="a1" evidence={[]} />)

    expect(screen.getByText('暂无证据')).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('显式提供 onEvidenceClick 时点击原位回调证据对象', () => {
    const onEvidenceClick = vi.fn()

    render(<EvidenceCard assetId="a1" evidence={EVIDENCE} onEvidenceClick={onEvidenceClick} />)
    fireEvent.click(screen.getByRole('button', { name: /s2/ }))

    expect(onEvidenceClick).toHaveBeenCalledTimes(1)
    expect(onEvidenceClick).toHaveBeenCalledWith(EVIDENCE[0])
  })

  it('联网搜索证据（url 非 null）渲染外链，url null 走静态场景展示', () => {
    render(<EvidenceCard assetId="a1" evidence={WEB_EVIDENCE} />)

    const link = screen.getByRole('link', { name: '《示例电影》— 获奖记录' })
    expect(link).toHaveAttribute('href', 'https://example.test/award')
    expect(link).toHaveAttribute('target', '_blank')
    expect(screen.getByText('web:2')).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('仅为超出一行的场景证据显示展开和收起', () => {
    const scrollWidth = vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get')
      .mockImplementation(function (this: HTMLElement) {
        return this.dataset.description === EVIDENCE[0].description ? 200 : 0
      })
    try {
      render(<EvidenceCard assetId="a1" evidence={EVIDENCE} collapsible />)

      const button = screen.getByRole('button', { name: '展开场景 s2 证据' })
      const description = screen.getByText(EVIDENCE[0].description)
      expect(button).toHaveAttribute('aria-expanded', 'false')
      expect(description).toHaveClass('ui-evidence-desc--clamped')
      expect(screen.queryByRole('button', { name: /s5/ })).not.toBeInTheDocument()

      fireEvent.click(button)
      expect(button).toHaveAttribute('aria-expanded', 'true')
      expect(description).toHaveClass('ui-evidence-desc--expanded')

      fireEvent.click(button)
      expect(button).toHaveAttribute('aria-expanded', 'false')
      expect(description).toHaveClass('ui-evidence-desc--clamped')
    } finally {
      scrollWidth.mockRestore()
    }
  })
})
