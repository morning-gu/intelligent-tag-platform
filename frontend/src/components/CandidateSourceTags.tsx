import { Space, Tag, Typography } from 'antd'
import type { CandidateSource, WebMeme } from '../api/candidateProvenance'

const SOURCE_LABELS = { scene: '一阶段', film: '二阶段', web: '网络' }
const SOURCE_COLORS = { scene: 'cyan', film: 'default', web: 'purple' }

export default function CandidateSourceTags({ sources }: { sources: CandidateSource[] }) {
  return (
    <Space wrap size={[0, 4]}>
      {sources.map((source) => (
        <Tag key={source} color={SOURCE_COLORS[source]}>{SOURCE_LABELS[source]}</Tag>
      ))}
    </Space>
  )
}

export function WebMemeEvidence({ memes }: { memes: WebMeme[] }) {
  return (
    <Space direction="vertical" size={12}>
      {memes.map((meme, index) => (
        <Space key={meme.term + index} direction="vertical" size={4}>
          <Typography.Text strong>
            {meme.term} · {meme.category === 'film_derived' ? '影片衍生梗' : '通用热词'}
          </Typography.Text>
          {meme.evidence.map(({ url, title, quotation }, idx) => (
            <div key={url + idx}>
              {/^https?:\/\//i.test(url)
                ? <a href={url} target="_blank" rel="noopener noreferrer">{title}</a>
                : <Typography.Text>{title}</Typography.Text>}
              <div><Typography.Text type="secondary">{quotation}</Typography.Text></div>
            </div>
          ))}
        </Space>
      ))}
    </Space>
  )
}
