import { Button, Space } from 'antd'
import type { GenerationTaskDetail } from '../api/tasks'
import { formatDuration } from '../api/time'
import { OPEN_SCORE_DIMENSIONS, formatOpenScore } from '../shared/openScoring'

function json(data: unknown) {
  return JSON.stringify(data, null, 2)
}

function download(name: string, content: string, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type: `${type};charset=utf-8` }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function markdownCell(text: string) {
  return text.replaceAll('|', '\\|').replace(/\r?\n/g, ' ')
}

export default function OpenTaskArtifacts({ detail }: { detail: GenerationTaskDetail }) {
  const { results, judge, audit, ...metadata } = detail
  const artifactList = [
    {
      name: 'report.md', title: '任务报告（Markdown）', type: 'text/markdown',
      content: () => [
        `# ${detail.asset_title || detail.task_id}`,
        '',
        `任务 ${detail.task_id} · 入库 ${results.length} 条 · 耗时 ${formatDuration(detail.elapsed_ms)}`,
        '',
        '| 标签 | 内容相关性 | 语义准确性 | 标签价值 |',
        '| --- | --- | --- | --- |',
        ...results.map((row) => {
          const scores = OPEN_SCORE_DIMENSIONS.map(({ key }) => formatOpenScore(row.production_audit?.judge?.[key], true))
          return `| ${markdownCell(row.tag_name)} | ${scores.join(' | ')} |`
        }),
      ].join('\n'),
    },
    {
      name: 'raw_results.json', title: '原始结果（JSON）', type: 'application/json',
      content: () => json({ results, judge, audit }),
    },
    {
      name: 'meta.json', title: '任务配置（JSON）', type: 'application/json',
      content: () => json({ ...metadata, generation_parameters: audit?.params, judge_model: audit?.judge_model }),
    },
    {
      name: 'progress.jsonl', title: '任务进度（JSONL）', type: 'application/x-ndjson',
      content: () => [
        { event: 'created', at: detail.created_at },
        { event: 'started', at: detail.started_at },
        { event: detail.status, at: detail.finished_at },
      ].filter(({ at }) => at).map((event) => JSON.stringify(event)).join('\n'),
    },
    ...(judge ? [{
      name: 'metrics.csv', title: '评分指标（CSV）', type: 'text/csv',
      content: () => '\uFEFF' + [
        ['评分来源', '维度', '已评分', '均分', '0 分', '1 分', '2 分', '3 分', '4 分', '无法判断'],
        ...OPEN_SCORE_DIMENSIONS.map(({ key, title }) => {
          const axis = judge.scores[key]
          return ['Judge', title, axis.n, axis.average, ...axis.distribution, axis.null]
        }),
      ].map((row) => row.join(',')).join('\r\n'),
    }] : []),
  ]
  return (
    <Space wrap size={[14, 4]}>
      {artifactList.map((artifact) => (
        <Button key={artifact.name} type="link" size="small"
          onClick={() => download(`${detail.task_id}-${artifact.name}`, artifact.content(), artifact.type)}>
          {artifact.title}
        </Button>
      ))}
    </Space>
  )
}
