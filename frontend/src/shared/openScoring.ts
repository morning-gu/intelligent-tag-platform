export const OPEN_SCORE_DIMENSIONS = [
  { key: 'relevance', title: '内容相关性' },
  { key: 'semantics', title: '语义准确性' },
  { key: 'value', title: '标签价值' },
] as const

export function formatOpenScore(value: number | null | undefined): string {
  if (value === null) return '无法判断'
  if (value === undefined) return '—'
  return Number.isInteger(value) ? String(value) : value.toFixed(2)
}
