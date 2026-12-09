import { describe, expect, it } from 'vitest'
import { computeOpenNovelty, getNoveltyMeta, getRelevanceMeta } from './novelty'

describe('computeOpenNovelty 开放标签新颖度换算曲线', () => {
  it('空值返回 null', () => {
    expect(computeOpenNovelty(null)).toBeNull()
    expect(computeOpenNovelty(undefined)).toBeNull()
  })

  it('全定义域 [0, 1] 边界与超界钳位正确，不依赖硬编码下限', () => {
    expect(computeOpenNovelty(-0.1)).toBe(1)
    expect(computeOpenNovelty(0)).toBe(1)
    expect(computeOpenNovelty(0.2)).toBeCloseTo(0.992, 3)
    expect(computeOpenNovelty(0.4)).toBeCloseTo(0.936, 3)
    expect(computeOpenNovelty(1.0)).toBe(0)
    expect(computeOpenNovelty(1.2)).toBe(0)
    // 0.2 与 0.4 之间仍保留区分度，不再被截断为相同值
    expect(computeOpenNovelty(0.2)!).toBeGreaterThan(computeOpenNovelty(0.4)!)
  })

  it('在 [0, 1] 内与相关度严格负相关，低相关度保持高新颖度，高相关度加速趋近 0', () => {
    const points = [0.0, 0.2, 0.4, 0.5, 0.6, 0.7, 0.75, 0.85, 0.95, 1.0]
    const novelties = points.map((r) => computeOpenNovelty(r)!)
    for (let i = 1; i < novelties.length; i++) {
      expect(novelties[i]).toBeLessThan(novelties[i - 1])
    }
    expect(computeOpenNovelty(0.5)!).toBeCloseTo(0.875, 3)
    expect(computeOpenNovelty(0.75)!).toBeCloseTo(0.578, 3)
    expect(computeOpenNovelty(0.85)!).toBeCloseTo(0.386, 3)
  })

  it('分级标签按阈值划分', () => {
    expect(getNoveltyMeta(0.85).label).toBe('高新颖')
    expect(getNoveltyMeta(0.55).label).toBe('中新颖')
    expect(getNoveltyMeta(0.25).label).toBe('低新颖')
    expect(getRelevanceMeta(0.85).label).toBe('高相关')
    expect(getRelevanceMeta(0.7).label).toBe('中相关')
    expect(getRelevanceMeta(0.5).label).toBe('低相关')
  })
})
