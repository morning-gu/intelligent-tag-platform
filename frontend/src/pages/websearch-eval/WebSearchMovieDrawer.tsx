// 联网评测单片详情抽屉（评测页四级之四，报告按目录指标重构 2026-12）：
// 只渲染发起点击的目录（单片列表目录 Tab 的「详情」），每组三张列表——
// 命中（标签名称、理由，不展示网页链接）、漏检（真值里的标签名称）、
// 多检（产出但不在真值里的标签，带理由）；被过滤清单只在评测详情页的
// 漏斗区展示，抽屉不再重复。
// 命中/多检的理由取产出标签行：hits/missed 为**真值原名**、
// false_positives 为产出原名（websearch_report._compare_dir 口径），与
// 产出标签按归一化键匹配（NFKC + 去空白 + 去尾缀「奖」，与后端
// websearch_report._normalize_name 对齐）；多检理由中的「资料[N]」编号
// 渲染为该标签证据的链接（无对应证据保持纯文本），命中理由保持纯文本。
// 双发（bocha both）条目再展示 AI 检索词（ai_queries Tags 行）、检索
// 异常（search_error warning Alert）与二跳补查摘要（second_hop 一行）。
// v7（function calling 智能体）条目展示检索轮次：逐轮 Tag（工具名 +
// 检索词 + 净增命中，失败轮红色带 error 文本）；合成零产出条目
// （tool_rounds 空列表）不占位。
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

/** 理由文本渲染：linkify=true 时「资料[N]」编号渲染为超链接（[N] 跳转
 * evidence[N-1].url，无对应证据或无 url 保持纯文本）；命中组传 false
 * （不展示网页链接）。 */
function ReasonText({
  text,
  evidence,
  linkify = true,
}: {
  text: string
  evidence: WebSearchEvidenceRow[]
  linkify?: boolean
}) {
  const parts = text.split(/(\[\d+\])/g)
  return (
    <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
      {parts.map((p, i) => {
        const m = /^\[(\d+)\]$/.exec(p)
        if (m === null || !linkify) return p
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
      {entry.search_error != null && entry.search_error !== '' && (
        <Alert type="warning" showIcon title={`检索异常：${entry.search_error}`} />
      )}
      {entry.ai_queries != null && entry.ai_queries.length > 0 && (
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'flex-start' }}>
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            AI 检索词：
          </Typography.Text>
          {entry.ai_queries.map((q, idx) => (
            <Tag key={`aiq-${idx}`} className="ui-mono">
              {q}
            </Tag>
          ))}
        </div>
      )}
      {entry.tool_rounds != null && entry.tool_rounds.length > 0 && (
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'flex-start' }}>
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            {`检索轮次（${entry.tool_round_count ?? entry.tool_rounds.length}）：`}
          </Typography.Text>
          {entry.tool_rounds.map((round, idx) => (
            <Tag
              key={`round-${idx}`}
              className="ui-mono"
              color={round.error != null && round.error !== '' ? 'red' : undefined}
            >
              {round.error != null && round.error !== ''
                ? `${round.tool}：${round.error}`
                : `${round.tool}：${round.query}${
                    round.new_hit_count != null ? `（+${round.new_hit_count}）` : ''
                  }`}
            </Tag>
          ))}
        </div>
      )}
      {entry.second_hop != null && (
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          {`二跳补查：${entry.second_hop.query_count} 条词命中 ${entry.second_hop.hit_count} 条${entry.second_hop.refined ? '，已合并追问' : ''}${entry.second_hop.search_error != null && entry.second_hop.search_error !== '' ? `；补查异常：${entry.second_hop.search_error}` : ''}`}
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
                {tag?.reason != null && tag.reason !== '' && (
                  <ReasonText text={tag.reason} evidence={tag.evidence} linkify={false} />
                )}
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
    </section>
  )
}

/** 单片详情抽屉：drawer 为 null 即关（列表目录 Tab 的「详情」按钮喂
 * {movie, dirName}）；只渲染所点目录的命中/漏检/多检，关闭后
 * destroyOnHidden 卸载内容。 */
export default function WebSearchMovieDrawer({
  drawer,
  onClose,
}: {
  drawer: { movie: WebSearchMovieRow; dirName: string } | null
  onClose: () => void
}): JSX.Element {
  const movie = drawer?.movie ?? null
  const entry =
    movie !== null && drawer !== null
      ? (movie.directories.find((d) => d.dir_name === drawer.dirName) ?? null)
      : null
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
          {entry === null ? (
            <Typography.Text type="secondary">
              {movie.ok
                ? `该片在「${drawer?.dirName ?? ''}」目录没有按目录的产出明细`
                : '该片 produce 失败，无按目录产出'}
            </Typography.Text>
          ) : (
            <DirectoryGroup entry={entry} />
          )}
        </div>
      )}
    </Drawer>
  )
}
