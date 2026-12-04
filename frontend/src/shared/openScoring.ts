export const OPEN_SCORE_DIMENSIONS = [
  { key: 'relevance', title: '内容相关性' },
  { key: 'semantics', title: '语义准确性' },
  { key: 'value', title: '标签价值' },
] as const

export function formatOpenScore(value: number | null | undefined, withScale = false): string {
  if (value === null) return '无法判断'
  if (value === undefined) return '—'
  const score = Number.isInteger(value) ? String(value) : value.toFixed(2)
  return withScale ? `${score} / 4` : score
}
