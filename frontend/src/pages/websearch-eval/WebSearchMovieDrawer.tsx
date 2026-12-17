// 联网评测单片详情抽屉（评测页四级之四，报告按目录指标重构 2026-12）：
// 按目录分组，每组四张列表——命中（标签名称、理由、证据链接）、漏检
// （真值里的标签名称）、多检（产出但不在真值里的标签，带理由）、被过滤
// （仅新流程——理由 + 过滤原因）。
// 命中/多检的理由与证据取产出标签行：hits/missed 为**真值原名**、
// false_positives 为产出原名（websearch_report._compare_dir 口径），与
// 产出标签按归一化键匹配（NFKC + 去空白 + 去尾缀「奖」，与后端
// websearch_report._normalize_name 对齐）；理由中的「资料[N]」编号渲染为
// 该标签证据的链接（编号与检索资料 1-based 序号对齐，无对应证据保持
// 纯文本——沿旧报告视图同款）。
import { Alert, Drawer, Space, Tag, Typography } from 'antd'
import { useMemo } from 'react'
import type { JSX, ReactNode } from 'react'
import {
  type WebSearchEvidenceRow,
  type WebSearchMovieDirectoryRow,
  type WebSearchMovieRow,
  type WebSearchTagRow,
} from '../../api/evalWebsearch'

/** 与后端 websearch_report._normalize_name 对齐的名称归一化：NFKC + 去全部
 * 空白 + 去尾缀「奖」（0..n 次），用于把真值名称映射到产出标签行
 * （取理由与证据）。 */
function normalizeGtName(name: string): string {
  return name.normalize('NFKC').replace(/\s+/g, '').replace(/奖+$/, '')
}

/** 理由文本中的「资料[N]」编号渲染为超链接：[N] 跳转 evidence[N-1].url
 *（编号与 LLM 提示的检索资料 1-based 序号对齐）；无对应证据或无 url 时
 * 保持纯文本。 */
function ReasonText({ text, evidence }: { text: string; evidence: WebSearchEvidenceRow[] }) {
  const parts = text.split(/(\[\d+\])/g)
  return (
    <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
      {parts.map((p, i) => {
        const m = /^\[(\d+)\]$/.exec(p)
        if (m === null) return p
        const ev = evidence[Number(m[1]) - 1]
        if (ev === undefined || ev.url === null) return p
        return (
          <a key={i} href={ev.url} target="_blank" rel="noopener noreferrer">
            {p}
          </a>
        )
      })}
    </Typography.Text>
  )
}

/** 证据链接列表（命中组的证据链接列）：url 为 null 的条目只显示描述。 */
function EvidenceLinks({ evidences }: { evidences: WebSearchEvidenceRow[] }) {
  if (evidences.length === 0) return null
  return (
    <div className="ui-subpanel" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      {evidences.map((e, idx) => (
        <div key={`evidence-${idx}`} style={{ wordBreak: 'break-all', fontSize: 13 }}>
          {e.url !== null ? (
            <a href={e.url} target="_blank" rel="noopener noreferrer">
              {e.description}
            </a>
          ) : (
            e.description
          )}
        </div>
      ))}
    </div>
  )
}

/** 组内一张列表（命中/漏检/多检/被过滤共用外框）。 */
function GroupList({ title, children }: { title: string; children: ReactNode }): JSX.Element {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <Typography.Text strong style={{ fontSize: 13 }}>
        {title}
      </Typography.Text>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>{children}</div>
    </div>
  )
}

/** 单个目录分组：四张列表按需出现（空清单不占位——v5 目录条目没有
 * dropped、比对空集时命中/漏检/多检自然为空）。 */
function DirectoryGroup({ entry }: { entry: WebSearchMovieDirectoryRow }): JSX.Element {
  // 产出标签按归一化名索引（同目录内归一键唯一——解析侧已按归一去重）
  const producedByNorm = useMemo(() => {
    const m = new Map<string, WebSearchTagRow>()
    for (const tag of entry.tags) {
      const key = normalizeGtName(tag.tag_name)
      if (!m.has(key)) m.set(key, tag)
    }
    return m
  }, [entry])
  const producedOf = (name: string): WebSearchTagRow | null =>
    producedByNorm.get(normalizeGtName(name)) ?? null
  const reasonOf = (tag: WebSearchTagRow | null): JSX.Element | null =>
    tag?.reason != null && tag.reason !== '' ? (
      <ReasonText text={tag.reason} evidence={tag.evidence} />
    ) : null
  return (
    <section className="ui-subpanel" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <Typography.Text strong style={{ fontSize: 13.5 }}>
        {entry.dir_name}
      </Typography.Text>
      {entry.note !== '' && (
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          {`备注：${entry.note}`}
        </Typography.Text>
      )}
      {entry.hits.length > 0 && (
        <GroupList title={`命中（${entry.hits.length}）`}>
          {entry.hits.map((hit, idx) => {
            const tag = producedOf(hit)
            return (
              <div key={`hit-${idx}`} style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                <Typography.Text strong style={{ fontSize: 13 }}>
                  {tag?.tag_name ?? hit}
                </Typography.Text>
                {reasonOf(tag)}
                {tag !== null && <EvidenceLinks evidences={tag.evidence} />}
              </div>
            )
          })}
        </GroupList>
      )}
      {entry.missed.length > 0 && (
        <GroupList title={`漏检（${entry.missed.length}）`}>
          {entry.missed.map((name, idx) => (
            <Typography.Text key={`missed-${idx}`} style={{ fontSize: 13 }}>
              {name}
            </Typography.Text>
          ))}
        </GroupList>
      )}
      {entry.false_positives.length > 0 && (
        <GroupList title={`多检（${entry.false_positives.length}）`}>
          {entry.false_positives.map((name, idx) => {
            const tag = producedOf(name)
            return (
              <div key={`fp-${idx}`} style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                <Typography.Text strong style={{ fontSize: 13 }}>
                  {name}
                </Typography.Text>
                {reasonOf(tag)}
              </div>
            )
          })}
        </GroupList>
      )}
      {entry.dropped.length > 0 && (
        <GroupList title={`被过滤（${entry.dropped.length}）`}>
          {entry.dropped.map((d, idx) => (
            <div key={`dropped-${idx}`} style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <Typography.Text strong style={{ fontSize: 13 }}>
                  {d.tag_name}
                </Typography.Text>
                <Tag color="volcano">{d.cause}</Tag>
              </div>
              {d.reason !== null && d.reason !== '' && (
                <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                  {d.reason}
                </Typography.Text>
              )}
            </div>
          ))}
        </GroupList>
      )}
    </section>
  )
}

/** 单片详情抽屉：movie 非 null 即开（列表「详情」按钮喂行）；关闭后
 * destroyOnHidden 卸载内容。 */
export default function WebSearchMovieDrawer({
  movie,
  onClose,
}: {
  movie: WebSearchMovieRow | null
  onClose: () => void
}): JSX.Element {
  return (
    <Drawer
      open={movie !== null}
      onClose={onClose}
      size="min(720px, 95vw)"
      destroyOnHidden
      title={
        movie === null ? null : (
          <Space size={8}>
            <span>{movie.title}</span>
            <span className="ui-mono" style={{ fontSize: 12.5, color: 'var(--ink-muted)' }}>
              {movie.tt}
            </span>
          </Space>
        )
      }
    >
      {movie === null ? null : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          {movie.error !== null && movie.error !== '' && (
            <Alert type="error" showIcon title={`该片 produce 失败：${movie.error}`} />
          )}
          {movie.directories.length === 0 && (
            <Typography.Text type="secondary">
              {movie.ok ? '该片没有按目录的产出明细' : '该片 produce 失败，无按目录产出'}
            </Typography.Text>
          )}
          {movie.directories.map((entry) => (
            <DirectoryGroup key={`${entry.dir_id}-${entry.dir_name}`} entry={entry} />
          ))}
        </div>
      )}
    </Drawer>
  )
}
