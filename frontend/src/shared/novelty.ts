/**
 * 开放标签「新颖度」换算曲线：
 *
 * 开放标签的 `relevance` 字段含义为与标签库已有词的最大余弦相似度，实测集中在 [0.4, 1.0]，
 * 且呈右偏长尾分布（越靠近 0.4 的低相关度标签数量越多，越靠近 1.0 的高相关度标签越少）。
 *
 * 换算目标：
 * 1. 与相关度 r 严格负相关：r 越低（越远离库内已有词）新颖度越高（趋近 1），r 越高（越像库内词）新颖度越低（趋近 0）；
 * 2. 反转分布趋势：将数量占主体的低相关度区间 [0.4, 0.65] 映射至高新颖度区间 [0.75, 1.00] 且保留区分度，
 *    将稀疏的高相关度尾部 [0.80, 1.00] 加速压低至 [0.00, 0.48]。
 *
 * 曲线公式：
 *   u = clamp((r - 0.4) / (1.0 - 0.4), 0, 1)
 *   novelty(r) = 1 - u^1.6
 */

export const NOVELTY_REL_MIN = 0.4
export const NOVELTY_REL_MAX = 1.0
export const NOVELTY_GAMMA = 1.6

export function computeOpenNovelty(relevance: number | null | undefined): number | null {
  if (relevance == null || Number.isNaN(relevance)) return null
  const u = Math.min(
    1,
    Math.max(0, (relevance - NOVELTY_REL_MIN) / (NOVELTY_REL_MAX - NOVELTY_REL_MIN)),
  )
  const score = 1 - Math.pow(u, NOVELTY_GAMMA)
  return Math.min(1, Math.max(0, score))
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
  if (score >= 0.75) {
    return {
      label: '高新颖',
      tone: 'high',
      color: '#6d28d9',
      bg: '#f5f3ff',
      border: '#ddd6fe',
    }
  }
  if (score >= 0.45) {
    return {
      label: '较新颖',
      tone: 'mid',
      color: '#0369a1',
      bg: '#f0f9ff',
      border: '#bae6fd',
    }
  }
  return {
    label: '偏常规',
    tone: 'low',
    color: '#b45309',
    bg: '#fffbeb',
    border: '#fde68a',
  }
}
