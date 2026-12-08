import { describe, expect, it } from 'vitest'
import { computeOpenNovelty, getNoveltyMeta, getRelevanceMeta } from './novelty'

describe('computeOpenNovelty 开放标签新颖度换算曲线', () => {
  it('空值返回 null', () => {
    expect(computeOpenNovelty(null)).toBeNull()
    expect(computeOpenNovelty(undefined)).toBeNull()
  })

  it('边界值正确：<=0.4 映射 1.0，>=1.0 映射 0.0', () => {
    expect(computeOpenNovelty(0.2)).toBe(1)
    expect(computeOpenNovelty(0.4)).toBe(1)
    expect(computeOpenNovelty(1.0)).toBe(0)
    expect(computeOpenNovelty(1.2)).toBe(0)
  })

  it('在 [0.4, 1.0] 内与相关度严格负相关，且低相关度区保持高新颖度与区分度', () => {
    const points = [0.4, 0.5, 0.6, 0.7, 0.75, 0.85, 0.95, 1.0]
    const novelties = points.map((r) => computeOpenNovelty(r)!)
    for (let i = 1; i < novelties.length; i++) {
      expect(novelties[i]).toBeLessThan(novelties[i - 1])
    }
    // 0.5 -> ~0.94，0.6 -> ~0.83，0.75 -> ~0.58，0.9 -> ~0.25
    expect(novelties[1]).toBeGreaterThan(0.9)
    expect(novelties[2]).toBeGreaterThan(0.8)
    expect(novelties[4]).toBeGreaterThan(0.5)
    expect(novelties[4]).toBeLessThan(0.65)
    expect(computeOpenNovelty(0.9)!).toBeLessThan(0.3)
  })

  it('分级标签按阈值划分', () => {
    expect(getNoveltyMeta(0.85).label).toBe('高新颖')
    expect(getNoveltyMeta(0.6).label).toBe('较新颖')
    expect(getNoveltyMeta(0.25).label).toBe('偏常规')
    expect(getRelevanceMeta(0.85).label).toBe('高相关')
    expect(getRelevanceMeta(0.7).label).toBe('中相关')
    expect(getRelevanceMeta(0.5).label).toBe('低相关')
  })
})
