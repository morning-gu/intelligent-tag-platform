// 场景诊断表 + 场景详情抽屉（scene-closed-eval Phase 4c，spec §6.4/§6.5）：
// - 逐场景摘要主表（badcase 场景视图主表）：影片（title + tt）/场景（可复制）/
//   相关标签/产出/P@K/R@K/nDCG@K/Hit@K/状态 九列——列名 K 取服务端包层
//   （产品口径每场景 Top 2），θ 由报告口径条联动重拉；行序沿用服务端
//   （失败置顶 → P 升序 → null 垫底 → tt/scene_id 字典序），排序只是视图层
//   重排（null 垫底）；支持影片筛选与指标排序；点击行/「诊断」打开右侧
//   场景详情抽屉（消表内套子表的深层嵌套，单片明细同款手法）；
// - 场景详情抽屉（spec §6.5）：场景时间区间与描述（meta.dataset.root 现读
//   content.json，缺失 → 暂无）+ Top-K 产出表（排名/标签/Sf/GT 分/命中/
//   证据六列——证据逐条 scene_id 与时间区间，占坑不命中 GT 分 null「暂无」）+
//   漏检表（标签/GT 分/丢失环节——lost_at
//   按 (tag_id, "scene", scene_id) 复合键归因，中文映射同单片明细语义）+
//   空间外（不在场景 GT 标签宇宙，不计分只列名）+ 场景过滤管线追踪
//   （漏斗条 + 候选踪迹，批次/输出上限为影片级上下文）+ LLM 原始输出下载；
// - 明细懒加载 getRunSceneDetail：失败片端点照常可读（三表全空、error 原样、
//   scene 元信息照常——数据集元信息与 run 成败无关）；不在册 (tt, scene) →
//   404 经 Alert 透出。
// None≠0 纪律：指标/丢失环节/trace/场景元信息一律「暂无」，不与 0/空表混淆。
import { useEffect, useMemo, useRef, useState } from 'react'
import type { JSX } from 'react'
import {
  Alert,
  Button,
  Drawer,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Typography,
  message,
} from 'antd'
import type { TableProps } from 'antd'
import { FunnelBars } from './ClosedEvalMovieTable'
import { DownloadIcon } from './ui/Icons'
import { formatTimestamp } from '../api/review'
import {
  getRunSceneDetail,
  listRunScenes,
  movieRawUrl,
  type OutOfSpaceTag,
  type SceneDetailPayload,
  type SceneMissTag,
  type SceneSummaryPayload,
  type SceneSummaryRow,
  type SceneTopTag,
  type SceneTrace,
  type TraceCandidate,
} from '../api/eval'

const NA = '暂无'

// 丢失环节/结局中文映射（语义源 = 单片明细侧 ClosedEvalMovieTable 的
// OUTCOME_LABELS——场景侧 lost_at 复用 movie_breakdown._lost_at，七值同款；
// 本地副本避免为一张映射表改动单片表导出面）。
const OUTCOME_LABELS: Record<string, string> = {
  kept: '保留',
  unmentioned: '未提及',
  gate: '门控丢弃',
  unmountable: '挂载失败',
  m_cap: '上限截断',
  unrecalled: '未召回',
  kept_below_k: '排序 K 外',
}

function outcomeLabel(outcome: string): string {
  return OUTCOME_LABELS[outcome] ?? outcome
}

const mark = (hit: boolean): string => (hit ? '●' : '—')

function fmtMetric(v: number): string {
  return String(Number(v.toFixed(4)))
}

function na(v: number | null | undefined): string {
  return v == null ? NA : fmtMetric(v)
}

/** 状态列（spec §6.4 四态），判定序即口径序：所属影片失败 → 无效（θ 下
 * 相关集全空/无交集——指标 None 不进该格平均）→ 无产出（GT 非空、产出空
 * ——测出的 0 分，指标自然 0.0）→ 正常。ok 缺失的老快照行按指标 None 落
 * 「无效」（宁缺勿假，不猜成功）。 */
function sceneStatus(r: SceneSummaryRow): { label: string; color: string } {
  if (r.ok === false) return { label: '所属影片失败', color: 'red' }
  if (r.p_at_k === null) return { label: '无效', color: 'default' }
  if (r.n_produced === 0) return { label: '无产出', color: 'orange' }
  return { label: '正常', color: 'green' }
}

function byText(field: 'tt' | 'scene_id'): (a: SceneSummaryRow, b: SceneSummaryRow) => number {
  return (a, b) => a[field].localeCompare(b[field])
}

function byCount(field: 'n_relevant' | 'n_produced'): (a: SceneSummaryRow, b: SceneSummaryRow) => number {
  return (a, b) => a[field] - b[field]
}

/** 指标排序（null 垫底，None≠0——「暂无」行不挤占有序段）。 */
function metricSorter(field: 'p_at_k' | 'r_at_k' | 'ndcg_at_k'): (a: SceneSummaryRow, b: SceneSummaryRow) => number {
  return (a, b) => {
    if (a[field] === null && b[field] === null) return 0
    if (a[field] === null) return 1
    if (b[field] === null) return -1
    return (a[field] as number) - (b[field] as number)
  }
}

function hitSorter(a: SceneSummaryRow, b: SceneSummaryRow): number {
  if (a.hit_at_k === null && b.hit_at_k === null) return 0
  if (a.hit_at_k === null) return 1
  if (b.hit_at_k === null) return -1
  return (a.hit_at_k ? 1 : 0) - (b.hit_at_k ? 1 : 0)
}

/** 场景过滤后的管线追踪节（trace 透传）：漏斗条 + 候选踪迹表。counts 为
 * 场景过滤子集的漏斗十键——n_recall/n_kept/… 场景级口径，n_batches/
 * parse_retries/max_tags 沿用影片级上下文（批次与编造不挂场景维度）。 */
function SceneTraceSection({ trace }: { trace: SceneTrace }): JSX.Element {
  const columns: TableProps<TraceCandidate>['columns'] = [
    { title: '标签', key: 'tag', render: (_, c) => c.tag_name ?? c.tag_id },
    { title: '召回分', dataIndex: 'recall', render: na },
    {
      title: '目录',
      key: 'dir',
      render: (_, c) =>
        c.dir_path ? <span>{c.dir_path}</span> : <span className="ui-mono">{c.dir_id}</span>,
    },
    { title: '批次', dataIndex: 'batch', render: na },
    { title: 'A', dataIndex: 'applicability', render: na },
    { title: 'Sf', dataIndex: 'sf', render: na },
    { title: '结局', key: 'outcome', render: (_, c) => outcomeLabel(c.outcome) },
  ]
  return (
    <div data-testid="scene-detail-trace" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <Typography.Title level={5} className="ui-section-heading">
        管线追踪（场景过滤子集）
      </Typography.Title>
      <FunnelBars counts={trace.counts} />
      <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
        {`门控丢弃 ${trace.counts.n_gate} · 挂载失败 ${trace.counts.n_unmountable} · ` +
          `上限截断 ${trace.counts.n_m_cap} · 编造 ${trace.counts.n_fabricated} · ` +
          `批次 ${trace.counts.n_batches}（解析重试 ${trace.counts.parse_retries}） · ` +
          `内容级输出上限 ${trace.counts.max_tags}（批次与输出上限为影片级上下文）`}
      </Typography.Text>
      <Table<TraceCandidate>
        rowKey="tag_id"
        columns={columns}
        dataSource={trace.candidates}
        pagination={false}
        size="small"
        scroll={{ y: 240 }}
        locale={{ emptyText: '暂无' }}
      />
    </div>
  )
}

/** 抽屉正文（明细三表 + 元信息 + trace + 下载）：失败片 error 原样置顶，
 * 三表空态「暂无」照常渲染。 */
function SceneDetailGroups({ detail, runId }: { detail: SceneDetailPayload; runId: string }): JSX.Element {
  const scene = detail.scene

  const topColumns: TableProps<SceneTopTag>['columns'] = [
    { title: '排名', dataIndex: 'rank' },
    { title: '标签', key: 'tag', render: (_, t) => t.tag_name ?? t.tag_id },
    { title: 'Sf', dataIndex: 'sf', render: na },
    // GT 原分：本场景 gt 无该标签 → null「暂无」（gt_space 计分资格 ≠ 本场景相关）
    { title: 'GT 分', dataIndex: 'gt_score', render: na },
    { title: '命中', key: 'hit', render: (_, t) => mark(t.hit) },
    // 证据列（spec §6.5 六列收尾——场景级引用取证链的最后一环）：逐条
    // scene_id 与时间区间（mm:ss）；空数组 → 「暂无」（None≠0：没证据
    // 不伪造空引用）
    {
      title: '证据',
      key: 'evidence',
      render: (_, t) =>
        t.evidence.length === 0 ? (
          NA
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
            {t.evidence.map((ev, index) => (
              <Typography.Text
                key={`${ev.scene_id}-${ev.start_ms}-${index}`}
                className="ui-num"
                style={{ fontSize: 12 }}
              >
                {`${ev.scene_id} ${formatTimestamp(ev.start_ms)} - ${formatTimestamp(ev.end_ms)}`}
              </Typography.Text>
            ))}
          </div>
        ),
    },
  ]

  const missColumns: TableProps<SceneMissTag>['columns'] = [
    { title: '标签', key: 'tag', render: (_, m) => m.tag_name ?? m.tag_id },
    { title: 'GT 分', dataIndex: 'gt_score', render: na },
    // 丢失环节：trace 缺失（老 run）与不自洽防御同走 null「暂无」（没数据≠没召回）
    {
      title: '丢失环节',
      dataIndex: 'lost_at',
      render: (lost: string | null) => (lost === null ? NA : outcomeLabel(lost)),
    },
  ]

  const oosColumns: TableProps<OutOfSpaceTag>['columns'] = [
    { title: '标签', key: 'tag', render: (_, t) => t.tag_name ?? t.tag_id },
    { title: 'sf', dataIndex: 'sf', render: na },
  ]

  async function downloadRaw(): Promise<void> {
    try {
      const resp = await fetch(movieRawUrl(runId, detail.tt))
      if (!resp.ok) {
        let reason = `HTTP ${resp.status}`
        try {
          const body = (await resp.json()) as { detail?: unknown }
          if (typeof body?.detail === 'string') reason = body.detail
        } catch {
          // 非 JSON 体
        }
        message.error(`原始输出下载失败：${reason}`)
        return
      }
      const blob = await resp.blob()
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `${detail.tt}.json`
      anchor.click()
      URL.revokeObjectURL(url)
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      {detail.ok === false && (
        <Alert type="error" showIcon title="所属影片执行失败" description={detail.error ?? NA} />
      )}

      {/* 场景元信息（spec §6.5）：时间区间（mm:ss）与描述；content 缺失/
          场景不在册 → null「暂无」，元信息失败不弄挂抽屉 */}
      <div
        data-testid="scene-detail-meta"
        className="ui-subpanel"
        style={{ display: 'flex', flexDirection: 'column', gap: 6, padding: '10px 14px' }}
      >
        {scene === null ? (
          <Typography.Text type="secondary">
            {`场景时间区间与描述：${NA}（数据集元信息缺失）`}
          </Typography.Text>
        ) : (
          <>
            <Typography.Text strong>{scene.description}</Typography.Text>
            <Typography.Text type="secondary" className="ui-num" style={{ fontSize: 12.5 }}>
              {`场景 ${scene.scene_id} · 时间区间 ${formatTimestamp(scene.start_ms)} - ` +
                formatTimestamp(scene.end_ms)}
            </Typography.Text>
          </>
        )}
      </div>

      <div data-testid="scene-detail-top" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <Typography.Title level={5} className="ui-section-heading">
          {`Top ${detail.k} 产出`}
        </Typography.Title>
        <Table<SceneTopTag>
          rowKey="tag_id"
          columns={topColumns}
          dataSource={detail.top}
          pagination={false}
          size="small"
          locale={{ emptyText: '暂无' }}
        />
      </div>

      <div data-testid="scene-detail-misses" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <Typography.Title level={5} className="ui-section-heading">
          {`漏检（≥θ 相关 ∧ 不在 Top ${detail.k}）`}
        </Typography.Title>
        <Table<SceneMissTag>
          rowKey="tag_id"
          columns={missColumns}
          dataSource={detail.misses}
          pagination={false}
          size="small"
          locale={{ emptyText: '暂无' }}
        />
      </div>

      <div
        data-testid="scene-detail-out-of-space"
        style={{ display: 'flex', flexDirection: 'column', gap: 8 }}
      >
        <Typography.Title level={5} className="ui-section-heading">
          空间外（不在场景 GT 标签宇宙，不计分只列名）
        </Typography.Title>
        <Table<OutOfSpaceTag>
          rowKey="tag_id"
          columns={oosColumns}
          dataSource={detail.out_of_space}
          pagination={false}
          size="small"
          locale={{ emptyText: '暂无' }}
        />
      </div>

      {detail.trace === null ? (
        <div data-testid="scene-detail-trace-absent">
          <Typography.Text type="secondary">本场景无管线追踪数据（老 run 或 trace 缺失）</Typography.Text>
        </div>
      ) : (
        <SceneTraceSection trace={detail.trace} />
      )}

      <div>
        <Button
          size="small"
          icon={<DownloadIcon />}
          data-testid="scene-llm-raw-download"
          onClick={() => {
            void downloadRaw()
          }}
        >
          下载 LLM 原始输出
        </Button>
      </div>
    </div>
  )
}

export default function ClosedEvalSceneTable({
  runId,
  theta,
}: {
  runId: string
  /** θ 门（场景档位 0.5/0.8/1.0）：报告口径条联动，变更即重拉摘要。 */
  theta?: number
}): JSX.Element {
  const [payload, setPayload] = useState<SceneSummaryPayload | null>(null)
  const [summaryError, setSummaryError] = useState<string | null>(null)
  const [movieFilter, setMovieFilter] = useState<string>('all')
  const [selectedRow, setSelectedRow] = useState<SceneSummaryRow | null>(null)
  const [detail, setDetail] = useState<'pending' | SceneDetailPayload | Error | null>(null)
  const genRef = useRef(0)

  // 摘要拉取（runId / θ 变化即重拉）：内容 run → 400「该 run 不是场景级
  // 评测」经 Alert 透出；genRef 守卫竞态（旧请求迟到不覆盖新口径）。
  useEffect(() => {
    genRef.current += 1
    const gen = genRef.current
    let cancelled = false
    setPayload(null)
    setSummaryError(null)
    setSelectedRow(null)
    setDetail(null)
    listRunScenes(runId, theta)
      .then((p) => {
        if (!cancelled && gen === genRef.current) setPayload(p)
      })
      .catch((e: unknown) => {
        if (!cancelled && gen === genRef.current) {
          setSummaryError(e instanceof Error ? e.message : String(e))
        }
      })
    return () => {
      cancelled = true
    }
  }, [runId, theta])

  /** 影片筛选选项（全部 + 去重 tt，label 带 title 便于辨认）。 */
  const movieOptions = useMemo(() => {
    const seen = new Map<string, string>()
    for (const r of payload?.rows ?? []) {
      if (!seen.has(r.tt)) seen.set(r.tt, r.title ?? r.tt)
    }
    return [
      { value: 'all', label: '全部影片' },
      ...[...seen.entries()].map(([tt, title]) => ({ value: tt, label: `${title}（${tt}）` })),
    ]
  }, [payload])

  const rows = useMemo(() => {
    const all = payload?.rows ?? []
    return movieFilter === 'all' ? all : all.filter((r) => r.tt === movieFilter)
  }, [payload, movieFilter])

  function openSceneInspector(record: SceneSummaryRow): void {
    setSelectedRow(record)
    const gen = genRef.current
    setDetail('pending')
    getRunSceneDetail(runId, record.tt, record.scene_id)
      .then((d) => {
        if (gen === genRef.current) setDetail(d)
      })
      .catch((e: unknown) => {
        if (gen === genRef.current) {
          setDetail(e instanceof Error ? e : new Error(String(e)))
        }
      })
  }

  const columns = useMemo<TableProps<SceneSummaryRow>['columns']>(() => {
    const k = payload?.k ?? 2
    return [
      {
        title: '影片',
        key: 'movie',
        render: (_, r) => (
          <Space size={6}>
            <Typography.Text strong>{r.title ?? NA}</Typography.Text>
            <span className="ui-mono" style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
              {r.tt}
            </span>
          </Space>
        ),
        sorter: byText('tt'),
      },
      {
        // 场景 id 可复制（spec §6.4）
        title: '场景',
        dataIndex: 'scene_id',
        render: (v: string) => (
          <Typography.Text className="ui-mono" copyable={{ text: v }} style={{ fontSize: 12.5 }}>
            {v}
          </Typography.Text>
        ),
        sorter: byText('scene_id'),
      },
      { title: '相关标签', dataIndex: 'n_relevant', sorter: byCount('n_relevant') },
      { title: '产出', dataIndex: 'n_produced', sorter: byCount('n_produced') },
      { title: `P@${k}`, dataIndex: 'p_at_k', render: na, sorter: metricSorter('p_at_k') },
      { title: `R@${k}`, dataIndex: 'r_at_k', render: na, sorter: metricSorter('r_at_k') },
      { title: `nDCG@${k}`, dataIndex: 'ndcg_at_k', render: na, sorter: metricSorter('ndcg_at_k') },
      {
        title: `Hit@${k}`,
        key: 'hit',
        render: (_, r) => (r.hit_at_k === null ? NA : mark(r.hit_at_k)),
        sorter: hitSorter,
      },
      {
        title: '状态',
        key: 'status',
        render: (_, r) => {
          const st = sceneStatus(r)
          return <Tag color={st.color}>{st.label}</Tag>
        },
      },
      {
        title: '操作',
        key: 'inspect',
        width: 82,
        render: (_, r) => (
          <Button
            type="link"
            size="small"
            style={{ paddingInline: 0 }}
            onClick={(e) => {
              e.stopPropagation()
              openSceneInspector(r)
            }}
          >
            诊断 →
          </Button>
        ),
      },
    ]
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [payload, runId])

  if (summaryError !== null) {
    return <Alert type="error" showIcon title={summaryError} />
  }
  if (payload === null) {
    return <Spin />
  }

  return (
    <div data-testid="scene-diagnosis-table" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div className="ui-toolbar">
        <Select
          data-testid="scene-movie-filter"
          aria-label="按影片筛选"
          size="small"
          style={{ width: 220 }}
          value={movieFilter}
          options={movieOptions}
          virtual={false}
          onChange={setMovieFilter}
        />
      </div>
      <Table<SceneSummaryRow>
        rowKey={(r) => `${r.tt}:${r.scene_id}`}
        columns={columns}
        dataSource={rows}
        pagination={false}
        size="small"
        rowClassName={(r) =>
          selectedRow !== null && r.tt === selectedRow.tt && r.scene_id === selectedRow.scene_id
            ? 'ui-row-active'
            : ''
        }
        onRow={(record) => ({
          onClick: () => openSceneInspector(record),
          style: { cursor: 'pointer' },
        })}
      />
      <Drawer
        open={selectedRow !== null}
        onClose={() => setSelectedRow(null)}
        size="min(780px, 95vw)"
        destroyOnHidden
        title={
          selectedRow ? (
            <Space size={8}>
              <span>{`场景 ${selectedRow.scene_id}`}</span>
              <span className="ui-mono" style={{ fontSize: 12.5, color: 'var(--ink-muted)' }}>
                {selectedRow.tt}
              </span>
              <Tag color={sceneStatus(selectedRow).color}>{sceneStatus(selectedRow).label}</Tag>
            </Space>
          ) : (
            '场景诊断'
          )
        }
      >
        {selectedRow !== null &&
          (detail === null || detail === 'pending' ? (
            <Spin size="small" />
          ) : detail instanceof Error ? (
            <Alert type="error" showIcon title={detail.message} />
          ) : (
            <SceneDetailGroups detail={detail} runId={runId} />
          ))}
      </Drawer>
    </div>
  )
}
