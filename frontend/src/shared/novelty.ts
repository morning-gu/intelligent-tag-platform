/**
 * 开放标签「新颖度」换算曲线（全定义域 [0, 1]，无经验下限截断）：
 *
 * 开放标签的 `relevance` 表示与标签库已有词的最大余弦相似度 r ∈ [0, 1]：
 * - r 越靠近 0，与库内已有词差异越大，新颖度越接近 1；
 * - r 越靠近 1，与库内已有词越接近，新颖度越接近 0；
 * - 实际分布呈低分密集、高分稀疏，采用平滑凹幂曲线：
 *     N(r) = 1 - clamp(r, 0, 1)^3
 *   在全定义域 [0, 1] 上严格单调递减，不依赖特定数据集的经验最小值（如 0.4）。
 */

export const NOVELTY_EXPONENT = 3

export function computeOpenNovelty(relevance: number | null | undefined): number | null {
  if (relevance == null || Number.isNaN(relevance)) return null
  const r = Math.min(1, Math.max(0, relevance))
  return Math.min(1, Math.max(0, 1 - Math.pow(r, NOVELTY_EXPONENT)))
}
