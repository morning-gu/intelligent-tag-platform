import { Space, Tag, Typography } from 'antd'
import type { CandidateSource, WebMeme } from '../api/candidateProvenance'

const SOURCE_LABELS = { scene: '一阶段', film: '二阶段', web: '网络' }
const SOURCE_COLORS = { scene: 'cyan', film: 'default', web: 'purple' }

export default function CandidateSourceTags({ sources }: { sources: CandidateSource[] }) {
  return (
    <Space wrap size={[4, 4]}>
      {sources.map((source) => (
        <Tag key={source} color={SOURCE_COLORS[source]} style={{ marginInlineEnd: 0 }}>
          {SOURCE_LABELS[source]}
        </Tag>
      ))}
    </Space>
  )
}

export function WebMemeEvidence({ memes }: { memes: WebMeme[] }) {
  return (
    <Space orientation="vertical" size={12} style={{ display: 'flex' }}>
      {memes.map((meme, index) => (
        <div key={meme.term + index} style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <Typography.Text strong style={{ fontSize: 13 }}>
            {meme.term} · {meme.category === 'film_derived' ? '影片衍生梗' : '通用热词'}
          </Typography.Text>
          {(meme.evidence ?? []).map(({ url, title, quotation }, idx) => (
            <div key={(url ?? title ?? '') + idx} style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              {url && /^https?:\/\//i.test(url) ? (
                <a href={url} target="_blank" rel="noopener noreferrer" style={{ fontSize: 13 }}>
                  {title}
                </a>
              ) : (
                <Typography.Text style={{ fontSize: 13 }}>{title}</Typography.Text>
              )}
              {quotation && <div className="ui-meme-quote">{quotation}</div>}
            </div>
          ))}
        </div>
      ))}
    </Space>
  )
}
