// 联网评测总体详情（评测页四级之二/三，报告按目录指标重构 2026-12）：
// - 顶部信息条：运行 ID（列表行）/ 策略与工具与标签库版本与模型
//   （report.calibre——工具标识串按词表换中文名）/ 影片集
//   （sample_accounting——报告不带起跑选片口径与库文件路径，展示运行实际
//   样本构成，不编造报告没有的值）；
// - 真值不一致名称提示（mismatched_gt_tags）：固定值目录下真值里有标签库
//   没有的名称 → 顶部 Alert 逐条列出（目录：名称）；
// - 目录指标表（report.directories，起跑库序）：标签目录/总片数/精确率/
//   召回率/F1；
// - 漏斗（多轮调用——funnel 非 null）：模型产出 → 标签校验通过 → 引用校验通过
//   （最终产出）三段计数，可按目录筛选（全部目录 = report.funnel；单目录
//   从单片行目录条目按后端同款公式现算：kept = 产出数、raw = kept + 被过滤
//   数、tag_valid = kept + 非引用过滤数）；点击任一段或「被过滤标签」展开
//   被过滤标签表（影片/目录/标签名称/理由/过滤原因，随目录筛选收窄）；
//   固定调用运行（funnel null）整段不渲染；
// - 单片列表：目录 Tabs（只列本次运行涉及目录，默认第一个），每个目录只
//   列该目录**存在真值数据**的影片（entry.n_gt > 0，无真值片不展示）；
//   列：影片（ID 和标题）/状态/精确率/召回率/F1/产出数/耗时(秒)/操作（详情
//   ——带目录上下文，抽屉只渲染该目录）；失败片状态「失败」；固定调用条目
//   无单目录耗时（条目没有 elapsed_ms 键）→ 空；
// - 下载 report.md / metrics.csv 入口；失败影片清单（报告口径提示 banner
//   一并在顶部透出）。
import { Alert, Button, Collapse, Select, Space, Statistic, Table, Tabs, Tag, Typography } from 'antd'
import type { TableProps } from 'antd'
import { useMemo, useState } from 'react'
import type { JSX } from 'react'
import { DownloadIcon } from '../../components/ui/Icons'
import { WEBSEARCH_STRATEGY_LABELS, WEBSEARCH_TOOL_LABELS } from '../../shared/labels'
import {
  websearchFileUrl,
  type WebSearchDirectoryMetric,
  type WebSearchDroppedRow,
  type WebSearchEvalReport,
  type WebSearchFunnelCounts,
  type WebSearchMovieRow,
} from '../../api/evalWebsearch'
import WebSearchMovieDrawer from './WebSearchMovieDrawer'

// 后端 tagplatform/services/generation/websearch/parse.CAUSE_CITATION 同值：
// 引用过滤（未引用有效资料）是「资料没引到」的正常丢失，与保留标签同侧
// 计入 tag_valid——分目录漏斗现算沿用同一口径
const CAUSE_CITATION = '未引用有效资料'

// 漏斗目录筛选的「全部目录」哨兵值（目录名不可能出现的键）
const FUNNEL_ALL = '__all__'

const NOWRAP_CELL = { className: 'ui-nowrap' }

function metricText(v: number | null): string {
  if (v === null) return '暂无'
  return Number.isInteger(v) ? String(v) : String(Number(v.toFixed(4)))
}

/** calibre.strategy → 起跑表单「策略」同款文案；缺键/未知值 → 暂无
 * （宁缺勿假）。 */
function strategyText(strategy: string | null): string {
  return (strategy !== null && WEBSEARCH_STRATEGY_LABELS[strategy]) || '暂无'
}

/** calibre.tools（「、」连接的工具标识串）→ 中文工具名 join；空/缺键 →
 * 暂无（宁缺勿假）；未知标识原样透出。 */
function toolsText(tools: string | null | undefined): string {
  if (tools == null || tools === '') return '暂无'
  return tools
    .split('、')
    .map((tool) => WEBSEARCH_TOOL_LABELS[tool] ?? tool)
    .join('、')
}

/** 单目录漏斗计数（分目录筛选时从单片行目录条目现算，公式与后端
 * websearch_report.assemble_websearch_report 同款，见 WebSearchFunnelCounts）。 */
function funnelForDir(rows: WebSearchMovieRow[], dirName: string): WebSearchFunnelCounts {
  let kept = 0
  let raw = 0
  let tagValid = 0
  for (const movie of rows) {
    for (const entry of movie.directories) {
      if (entry.dir_name !== dirName) continue
      const tags = entry.tags.length
      kept += tags
      raw += tags + entry.dropped.length
      tagValid += tags + entry.dropped.filter((d) => d.cause !== CAUSE_CITATION).length
    }
  }
  return { raw, tag_valid: tagValid, kept }
}

const directoryColumns: NonNullable<TableProps<WebSearchDirectoryMetric>['columns']> = [
  { title: '标签目录', dataIndex: 'dir_name' },
  { title: '总片数', dataIndex: 'n_movies' },
  { title: '精确率', dataIndex: 'precision', render: metricText },
  { title: '召回率', dataIndex: 'recall', render: metricText },
  { title: 'F1', dataIndex: 'f1', render: metricText },
]

const droppedColumns: NonNullable<TableProps<WebSearchDroppedRow>['columns']> = [
  {
    title: '影片',
    dataIndex: 'tt',
    render: (v: string) => <span className="ui-mono">{v}</span>,
  },
  { title: '目录', dataIndex: 'dir_name', render: (v: string | null) => v ?? '暂无' },
  { title: '标签名称', dataIndex: 'tag_name' },
  { title: '理由', dataIndex: 'reason', render: (v: string | null) => v ?? '暂无' },
  { title: '过滤原因', dataIndex: 'cause' },
]

/** 单片列表（所选目录下的逐片行）：entry = 影片行里该目录的条目（失败片
 * directories=[] → null，指标/产出数「暂无」、耗时空）。 */
interface DirMovieRow {
  movie: WebSearchMovieRow
  entry: WebSearchEvalReport['movies'][number]['directories'][number] | null
}

function MovieDirTable({
  dirName,
  movies,
  onDetail,
}: {
  dirName: string
  movies: WebSearchMovieRow[]
  onDetail: (movie: WebSearchMovieRow) => void
}): JSX.Element {
  // 只列该目录**存在真值数据**的影片（entry.n_gt > 0）——无真值片不进
  // 目录单片列表（指标口径与目录指标表 n_movies 一致：GT 非空的片）。
  const rows = useMemo<DirMovieRow[]>(
    () =>
      movies
        .map((movie) => ({
          movie,
          entry: movie.directories.find((d) => d.dir_name === dirName) ?? null,
        }))
        .filter((r) => (r.entry?.n_gt ?? 0) > 0),
    [movies, dirName],
  )
  const columns: NonNullable<TableProps<DirMovieRow>['columns']> = [
    {
      title: '影片',
      key: 'movie',
      render: (_, r) => (
        <div style={{ display: 'flex', flexDirection: 'column' }}>
          <Typography.Text strong>{r.movie.title}</Typography.Text>
          <Typography.Text type="secondary" className="ui-mono" style={{ fontSize: 12 }}>
            {r.movie.tt}
          </Typography.Text>
        </div>
      ),
    },
    {
      title: '状态',
      key: 'status',
      render: (_, r) => (
        <Tag color={r.movie.ok ? 'green' : 'volcano'}>{r.movie.ok ? '成功' : '失败'}</Tag>
      ),
    },
    { title: '精确率', key: 'precision', render: (_, r) => metricText(r.entry?.precision ?? null) },
    { title: '召回率', key: 'recall', render: (_, r) => metricText(r.entry?.recall ?? null) },
    { title: 'F1', key: 'f1', render: (_, r) => metricText(r.entry?.f1 ?? null) },
    {
      title: '产出数',
      key: 'produced',
      render: (_, r) => (r.entry === null ? '暂无' : String(r.entry.n_produced)),
    },
    {
      // 单目录耗时是多轮调用的审计键（固定调用条目没有该键）→ 空；null =
      // producer 提前返回片的合成零产出条目（无检索无耗时）→ 同空不占位。
      // 秒为展示单位、四舍五入取整，与闭环单片明细表（ClosedEvalMovieTable
      // 「耗时(秒)」）同款换算
      title: '耗时(秒)',
      key: 'elapsed_seconds',
      onHeaderCell: () => NOWRAP_CELL,
      onCell: () => NOWRAP_CELL,
      render: (_, r) =>
        r.entry?.elapsed_ms == null ? '' : String(Math.round(r.entry.elapsed_ms / 1000)),
    },
    {
      title: '操作',
      key: 'actions',
      render: (_, r) => (
        <Button size="small" type="text" onClick={() => onDetail(r.movie)}>
          详情
        </Button>
      ),
    },
  ]
  return (
    <Table<DirMovieRow>
      rowKey={(r) => r.movie.tt}
      size="small"
      pagination={false}
      dataSource={rows}
      columns={columns}
    />
  )
}

/** 总体详情：runId 来自列表行，报告一次返回总体三键、目录指标、漏斗、
 * 单片列表与单片明细（无需二次请求）。 */
export default function WebSearchRunDetail({
  runId,
  data,
}: {
  runId: string
  data: WebSearchEvalReport
}): JSX.Element {
  const calibre = data.calibre
  const [dirFilter, setDirFilter] = useState<string>(FUNNEL_ALL)
  const [droppedOpen, setDroppedOpen] = useState(false)
  // 单片详情抽屉带上目录上下文（目录 Tab 的「详情」）：只渲染所点目录
  const [drawer, setDrawer] = useState<{ movie: WebSearchMovieRow; dirName: string } | null>(
    null,
  )

  // 漏斗计数：全部目录用 report.funnel（后端口径），单目录按目录筛选现算
  const funnel = useMemo<WebSearchFunnelCounts | null>(() => {
    if (data.funnel === null) return null
    return dirFilter === FUNNEL_ALL ? data.funnel : funnelForDir(data.movies, dirFilter)
  }, [data, dirFilter])
  const droppedRows = useMemo<WebSearchDroppedRow[]>(
    () =>
      dirFilter === FUNNEL_ALL
        ? data.dropped
        : data.dropped.filter((d) => d.dir_name === dirFilter),
    [data, dirFilter],
  )

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {data.banner.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title="报告口径提示"
          description={
            <ul style={{ margin: 0, paddingLeft: 20 }}>
              {data.banner.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          }
        />
      )}
      {data.mismatched_gt_tags.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title="真值名称与标签库不一致"
          description={
            <ul style={{ margin: 0, paddingLeft: 20 }}>
              {data.mismatched_gt_tags.map((m, idx) => (
                <li key={`${m.dir_name}-${idx}`}>{`${m.dir_name}：${m.tag_name}`}</li>
              ))}
            </ul>
          }
        />
      )}

      <div
        style={{
          display: 'flex',
          gap: 10,
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
        }}
      >
        <Typography.Text type="secondary" className="ui-num" style={{ fontSize: 12.5 }}>
          {`运行 ID ${runId} · 策略 ${strategyText(calibre.strategy)} · ` +
            `工具 ${toolsText(calibre.tools)} · 标签库 ${calibre.library_version ?? '暂无'} · ` +
            `模型 ${calibre.llm_model || '暂无'} · ` +
            `影片集 共 ${data.sample_accounting.total} 部（成功 ${data.sample_accounting.ok} · 失败 ${data.sample_accounting.failed}）`}
        </Typography.Text>
        <Space size={8}>
          <a className="ui-download-pill" href={websearchFileUrl(runId, 'report.md')}>
            <DownloadIcon />
            <span>下载 report.md</span>
          </a>
          <a className="ui-download-pill" href={websearchFileUrl(runId, 'metrics.csv')}>
            <DownloadIcon />
            <span>下载 metrics.csv</span>
          </a>
        </Space>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <Typography.Title level={5} className="ui-section-heading" style={{ marginBottom: 0 }}>
          目录指标
        </Typography.Title>
        <Table<WebSearchDirectoryMetric>
          rowKey="dir_name"
          size="small"
          pagination={false}
          dataSource={data.directories}
          columns={directoryColumns}
        />
      </div>

      {funnel !== null && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
            <Typography.Title level={5} className="ui-section-heading" style={{ marginBottom: 0 }}>
              漏斗
            </Typography.Title>
            <Select
              aria-label="漏斗目录"
              size="small"
              style={{ width: 180 }}
              value={dirFilter}
              options={[
                { value: FUNNEL_ALL, label: '全部目录' },
                ...data.directories.map((d) => ({ value: d.dir_name, label: d.dir_name })),
              ]}
              onChange={(v) => setDirFilter(v)}
              virtual={false}
            />
          </div>
          <div className="ui-subpanel" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div className="ui-kpi-row">
              {(
                [
                  { testid: 'ws-funnel-raw', title: '模型产出', value: funnel.raw, accent: false },
                  { testid: 'ws-funnel-tag-valid', title: '标签校验通过', value: funnel.tag_valid, accent: false },
                  { testid: 'ws-funnel-kept', title: '引用校验通过（最终产出）', value: funnel.kept, accent: true },
                ] as const
              ).map((seg) => (
                // 点击任一段 → 展开下方被过滤标签表（设计 §9.2）
                <button
                  key={seg.testid}
                  type="button"
                  data-testid={seg.testid}
                  onClick={() => setDroppedOpen(true)}
                  style={{
                    border: 'none',
                    background: 'none',
                    padding: 0,
                    cursor: 'pointer',
                    textAlign: 'left',
                  }}
                >
                  <Statistic
                    title={seg.title}
                    value={seg.value}
                    styles={seg.accent ? { content: { color: 'var(--accent)' } } : undefined}
                  />
                </button>
              ))}
            </div>
            <Collapse
              size="small"
              activeKey={droppedOpen ? ['dropped'] : []}
              onChange={(keys) =>
                setDroppedOpen(
                  Array.isArray(keys) ? keys.includes('dropped') : keys === 'dropped',
                )
              }
              items={[
                {
                  key: 'dropped',
                  label: `被过滤标签（${droppedRows.length}）`,
                  children: (
                    <Table<WebSearchDroppedRow>
                      rowKey={(r) => `${r.tt}-${r.dir_name ?? ''}-${r.tag_name}`}
                      size="small"
                      pagination={false}
                      dataSource={droppedRows}
                      columns={droppedColumns}
                    />
                  ),
                },
              ]}
            />
          </div>
        </div>
      )}

      <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <Typography.Title level={5} className="ui-section-heading" style={{ marginBottom: 0 }}>
          单片列表
        </Typography.Title>
        <Tabs
          items={data.directories.map((d) => ({
            key: d.dir_name,
            label: d.dir_name,
            children: (
              <MovieDirTable
                dirName={d.dir_name}
                movies={data.movies}
                onDetail={(movie) => setDrawer({ movie, dirName: d.dir_name })}
              />
            ),
          }))}
        />
      </div>

      {data.failed_movies.length > 0 && (
        <Alert
          type="error"
          showIcon
          title={`失败影片 ${data.failed_movies.length} 部`}
          description={
            <ul style={{ margin: 0, paddingLeft: 20 }}>
              {data.failed_movies.map((m) => (
                <li key={m.tt}>{`${m.tt}：${m.error}`}</li>
              ))}
            </ul>
          }
        />
      )}

      <WebSearchMovieDrawer drawer={drawer} onClose={() => setDrawer(null)} />
    </div>
  )
}
