/**
 * 开放标签「新颖度」换算曲线（全定义域 [0, 1]，无经验下限截断）：
 *
 * 开放标签的 `relevance` 表示与标签库已有词的最大余弦相似度 r ∈ [0, 1]：
 * - r 越靠近 0，与库内已有词差异越大，新颖度越接近 1；
 * - r 越靠近 1，与库内已有词越接近，新颖度越接近 0；
 * - 实际分布呈低分密集、高分稀疏，采用平滑凹幂曲线：
 *     N(r) = 1 - clamp(r, 0, 1)^3
 *   在全定义域 [0, 1] 上严格单调递减，不依赖特定数据集的经验最小值（如 0.4），
 *   低相关度区保持高新颖度且仍有区分度，高相关度尾部加速趋近 0。
 *
 * 高/中/低新颖度档位与库词对齐口径对应（经同一曲线 N(r) = 1 - r^3 映射）：
 * - 高新颖：N >= 0.70（对应 r <= 0.67，明显区别于库内已有标签）
 * - 中新颖：0.40 <= N < 0.70（对应 0.67 < r <= 0.84，覆盖 suspect_cosine=0.75 边界区）
 * - 低新颖：N < 0.40（对应 r > 0.84，与库内已有标签高度接近）
 */

export const NOVELTY_EXPONENT = 3

export function computeOpenNovelty(relevance: number | null | undefined): number | null {
  if (relevance == null || Number.isNaN(relevance)) return null
  const r = Math.min(1, Math.max(0, relevance))
  return Math.min(1, Math.max(0, 1 - Math.pow(r, NOVELTY_EXPONENT)))
}

export interface ScoreBadgeMeta {
  label: string
  tone: 'high' | 'mid' | 'low'
  color: string
  bg: string
  border: string
}

export function getRelevanceMeta(score: number): ScoreBadgeMeta {
  if (score >= 0.8) {
    return {
      label: '高相关',
      tone: 'high',
      color: '#15803d',
      bg: '#ecfdf3',
      border: '#bbf7d0',
    }
  }
  if (score >= 0.65) {
    return {
      label: '中相关',
      tone: 'mid',
      color: '#3b5bdb',
      bg: '#eef2ff',
      border: '#c5d0fa',
    }
  }
  return {
    label: '低相关',
    tone: 'low',
    color: '#b45309',
    bg: '#fffbeb',
    border: '#fde68a',
  }
}

export function getNoveltyMeta(score: number): ScoreBadgeMeta {
  if (score >= 0.7) {
    return {
      label: '高新颖',
      tone: 'high',
      color: '#6d28d9',
      bg: '#f5f3ff',
      border: '#ddd6fe',
    }
  }
  if (score >= 0.4) {
    return {
      label: '中新颖',
      tone: 'mid',
      color: '#0369a1',
      bg: '#f0f9ff',
      border: '#bae6fd',
    }
  }
  return {
    label: '低新颖',
    tone: 'low',
    color: '#b45309',
    bg: '#fffbeb',
    border: '#fde68a',
  }
}
