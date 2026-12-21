// 挂载级闭环评测报告视图（scene-closed-eval Phase 4c，spec §6.3；
// character-closed-eval Task 8 泛化为 scope 参数化的 mount 视图——公开导出
// ClosedEvalUnitReport，文件名沿用历史锚不变）：由 ClosedEvalReport 按
// evaluation_scope 分发进入（schema 3 报告——场景/角色两粒度同构，与内容级
// schema 2 异形），scope='scene'（场景级）/'character'（角色级）只差核算键
// （scenes/characters）、fetcher 与措辞，网格/基线/双宏/诊断表完全共用。
// 自上而下：
// - 顶部口径条：θ（0.5/0.8/1.0，默认 0.8 主格）与 K（1/2，默认 2 产品口径）
//   两选择器——KPI/基线两节取 grid (θ,K) 格；诊断表随 θ 重拉（表列恒服务端
//   k=2，K 切换只作用于网格口径——摘要端点无 K 门参）；
// - 四 KPI 卡（P/R/nDCG/HitRate@K——格值 None「暂无」，None≠0）；
// - 样本核算卡（影片 total/ok/failed + 挂载单元 total/valid/no_output/
//   invalid/failed_{scenes|characters}，恒等式 valid+invalid+failed_*=total）；
// - 基线对照（系统/随机/先验 × 四指标跟选择器；随机行 nDCG/HitRate 无解析
//   式恒「暂无」；系统/先验 P/R 带自举 ±CI 有则显）；
// - 双宏对照（单元直平均 vs 片内均值→跨片均值——固定主格 θ0.8/K2，服务端
//   只在该格算 macro_movie，格缺全「暂无」宁缺勿假）；
// - 单元诊断表（ClosedEvalUnitTable，θ 联动重拉）；
// - 失败影片/产物下载/银标准口径（note 恒显 + calibre 三件套随报告落盘）。
// 样式沿用 ClosedEvalReport 的 antd 卡片/表格既有风格（默认蓝，零新依赖）。
// 注：data-testid 保持 scene-* 历史锚点（两 scope 共用断言面，不做前缀切换）。
import { useState } from 'react'
import type { JSX } from 'react'
import { Alert, Select, Table, Typography } from 'antd'
import type { TableProps } from 'antd'
import {
  fileUrl,
  type EvalFileName,
  type MountUnitAccounting,
  type SceneGridRow,
  type SceneReport,
  type SceneSampleAccounting,
  type UnitScope,
} from '../api/eval'
import ClosedEvalUnitTable from './ClosedEvalSceneTable'
import { DownloadIcon } from './ui/Icons'

const NA = '暂无'

const THETA_OPTIONS = [0.5, 0.8, 1]
const K_OPTIONS = [1, 2]
// 双宏对照固定主格（服务端 scene_report.SCENE_PRIMARY_THETA/K）
const PRIMARY_THETA = 0.8
const PRIMARY_K = 2

const DOWNLOADS: EvalFileName[] = ['report.md', 'metrics.csv', 'raw_results.json']

// 消融档位中文展示名（与内容级 ClosedEvalReport 同款；null/未知 → 原样或暂无）
const MODALITY_LABELS: Record<string, string> = {
  plot: '剧情',
  plot_dialogue: '剧情+台词',
  plot_dialogue_frame: '剧情+台词+关键帧',
}

function fmtMetric(v: number): string {
  return String(Number(v.toFixed(4)))
}

function na(v: number | null | undefined): string {
  return v == null ? NA : fmtMetric(v)
}

function naText(v: string | null): string {
  return v ?? NA
}

function num(v: number | null | undefined): number | null {
  return typeof v === 'number' ? v : null
}

function ciText(
  v: number | null | undefined,
  ci: [number, number] | null | undefined,
): string {
  if (v == null) return NA
  return ci == null
    ? fmtMetric(v)
    : `${fmtMetric(v)} ± [${fmtMetric(ci[0])}, ${fmtMetric(ci[1])}]`
}

function gridCell(rows: SceneGridRow[], theta: number, k: number): SceneGridRow | null {
  return rows.find((r) => r.theta === theta && r.k === k) ?? null
}

/** 粒度核算归一（Task 8）：核算键随 scope 与服务端 evaluation_scope 同源
 * 派生恰一者在（scene → scenes/failed_scenes、character → characters/
 * failed_characters——类型面可选仅为两粒度共用 SceneReport）；键缺失属
 * 畸形报告，宁崩勿假不兜底。 */
function unitAccounting(
  acc: SceneSampleAccounting,
  scope: UnitScope,
): { total: number; valid: number; invalid: number; no_output: number; failed: number } {
  const units: MountUnitAccounting | undefined =
    scope === 'scene' ? acc.scenes : acc.characters
  const failed = units == null ? undefined : scope === 'scene' ? units.failed_scenes : units.failed_characters
  if (units == null || failed === undefined) {
    throw new Error(
      `畸形 schema 3 报告：sample_accounting.${scope === 'scene' ? 'scenes' : 'characters'} 缺失`,
    )
  }
  return { total: units.total, valid: units.valid, invalid: units.invalid, no_output: units.no_output, failed }
}

/** 样本核算单片（影片/参与单元/有效/无产出/无效五枚，testid 供断言）。 */
function AccountingTile({ label, value, testid }: { label: string; value: number; testid: string }): JSX.Element {
  return (
    <div data-testid={testid}>
      <div className="ui-stat-label">{label}</div>
      <div className="ui-stat-value" style={{ fontSize: 20 }}>
        {value}
      </div>
    </div>
  )
}

/** 基线/双宏共用的四指标行形（口径列 + P/R/nDCG/HitRate）。 */
interface MetricRow {
  name: string
  p: number | null
  r: number | null
  ndcg: number | null
  hit: number | null
  /** P/R 的自举 CI（随机行恒 null——解析随机值无区间）。 */
  pCi: [number, number] | null
  rCi: [number, number] | null
}

const metricColumns = (k: number, theta: number): TableProps<MetricRow>['columns'] => [
  {
    title: '口径',
    dataIndex: 'name',
    render: (v: string) => <Typography.Text strong={v === '系统'}>{v}</Typography.Text>,
  },
  { title: `P@${k}(θ${theta})`, key: 'p', render: (_, r) => ciText(r.p, r.pCi) },
  { title: `R@${k}(θ${theta})`, key: 'r', render: (_, r) => ciText(r.r, r.rCi) },
  { title: `nDCG@${k}`, key: 'ndcg', dataIndex: 'ndcg', render: na },
  { title: `HitRate@${k}`, key: 'hit', dataIndex: 'hit', render: na },
]

export default function ClosedEvalUnitReport({
  report,
  runId,
  scope,
}: {
  report: SceneReport
  runId: string
  /** 挂载粒度（scene/character）：切核算键、诊断表 fetcher 与措辞（schema 3
   * 报告两粒度同构，网格/基线/双宏/诊断表完全共用）。 */
  scope: UnitScope
}): JSX.Element {
  const unitLabel = scope === 'scene' ? '场景' : '角色'
  const [theta, setTheta] = useState(0.8)
  const [k, setK] = useState(2)

  const cell = gridCell(report.grid, theta, k)
  const randomCell = gridCell(report.baselines.random, theta, k)
  const priorCell = gridCell(report.baselines.prior, theta, k)

  const baselineRows: MetricRow[] = [
    {
      name: '系统',
      p: num(cell?.precision),
      r: num(cell?.recall),
      ndcg: num(cell?.ndcg),
      hit: num(cell?.hit_rate),
      pCi: cell?.precision_ci ?? null,
      rCi: cell?.recall_ci ?? null,
    },
    {
      name: '随机',
      p: num(randomCell?.precision),
      r: num(randomCell?.recall),
      ndcg: num(randomCell?.ndcg),
      hit: num(randomCell?.hit_rate),
      pCi: null,
      rCi: null,
    },
    {
      name: '先验',
      p: num(priorCell?.precision),
      r: num(priorCell?.recall),
      ndcg: num(priorCell?.ndcg),
      hit: num(priorCell?.hit_rate),
      pCi: priorCell?.precision_ci ?? null,
      rCi: priorCell?.recall_ci ?? null,
    },
  ]

  // 双宏对照固定主格：单元直平均 = grid 主格行（主口径）；影片宏 =
  // macro_movie 辅助口径（片内均值→跨片均值，观察单片单元数是否主导）
  const primary = gridCell(report.grid, PRIMARY_THETA, PRIMARY_K)
  const mm = report.macro_movie
  const macroRows: MetricRow[] = [
    {
      name: `${unitLabel}直平均（主口径，每${unitLabel}权重相同）`,
      p: num(primary?.precision),
      r: num(primary?.recall),
      ndcg: num(primary?.ndcg),
      hit: num(primary?.hit_rate),
      pCi: null,
      rCi: null,
    },
    {
      name: `片内均值→跨片均值（观察单片${unitLabel}数是否主导）`,
      p: num(mm.precision),
      r: num(mm.recall),
      ndcg: num(mm.ndcg),
      hit: num(mm.hit_rate),
      pCi: null,
      rCi: null,
    },
  ]

  const movies = report.sample_accounting.movies
  const units = unitAccounting(report.sample_accounting, scope)
  const calibre = report.calibre

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {report.banner !== null && <Alert type="warning" showIcon title={report.banner} />}
      {report.warning !== null && <Alert type="warning" showIcon title={report.warning} />}

      {/* 顶部口径条：θ + K（挂载档位，KPI/基线取 grid 格，诊断表随 θ 重拉） */}
      <div
        data-testid="scene-params"
        className="ui-subpanel"
        style={{
          display: 'flex',
          gap: 10,
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          padding: '10px 14px',
        }}
      >
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <Typography.Text style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-secondary)' }}>
            指标口径：
          </Typography.Text>
          <Select
            data-testid="scene-param-theta-select"
            aria-label="θ 档"
            size="small"
            style={{ width: 84 }}
            value={theta}
            options={THETA_OPTIONS.map((v) => ({ value: v, label: String(v) }))}
            virtual={false}
            onChange={setTheta}
          />
          <Select
            data-testid="scene-param-k-select"
            aria-label="K 档"
            size="small"
            style={{ width: 84 }}
            value={k}
            options={K_OPTIONS.map((v) => ({ value: v, label: String(v) }))}
            virtual={false}
            onChange={setK}
          />
        </div>
        <Typography.Text type="secondary" className="ui-num" style={{ fontSize: 12.5 }}>
          {`影片 ${movies.total} 部（成功 ${movies.ok} / 失败 ${movies.failed}） · ${unitLabel} ${units.total} 个（有效 ${units.valid}）`}
        </Typography.Text>
      </div>

      {/* 四 KPI 卡：直取 grid (θ, K) 格（None「暂无」） */}
      <div className="ui-stat-grid-4" data-testid="scene-kpi">
        <div className="ui-subpanel">
          <div className="ui-stat-label">{`P@${k}(θ${theta})`}</div>
          <div className="ui-stat-value" style={{ fontSize: 22, color: 'var(--accent)' }}>
            {na(cell?.precision)}
          </div>
        </div>
        <div className="ui-subpanel">
          <div className="ui-stat-label">{`R@${k}(θ${theta})`}</div>
          <div className="ui-stat-value" style={{ fontSize: 22 }}>
            {na(cell?.recall)}
          </div>
        </div>
        <div className="ui-subpanel">
          <div className="ui-stat-label">{`nDCG@${k}`}</div>
          <div className="ui-stat-value" style={{ fontSize: 22 }}>
            {na(cell?.ndcg)}
          </div>
        </div>
        <div className="ui-subpanel">
          <div className="ui-stat-label">{`HitRate@${k}`}</div>
          <div className="ui-stat-value" style={{ fontSize: 22 }}>
            {na(cell?.hit_rate)}
          </div>
        </div>
      </div>

      {/* 样本核算（spec §6.3-3）：五枚主数 + 成功/失败/失败片单元副行 */}
      <div
        data-testid="scene-accounting"
        className="ui-subpanel"
        style={{ display: 'flex', flexDirection: 'column', gap: 10, padding: '10px 14px' }}
      >
        <Typography.Text style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-secondary)' }}>
          样本核算
        </Typography.Text>
        <div style={{ display: 'flex', gap: 32, flexWrap: 'wrap' }}>
          <AccountingTile testid="acc-movies" label="影片" value={movies.total} />
          <AccountingTile testid="acc-scenes" label={`参与${unitLabel}`} value={units.total} />
          <AccountingTile testid="acc-valid" label={`有效${unitLabel}`} value={units.valid} />
          <AccountingTile testid="acc-no-output" label="无产出" value={units.no_output} />
          <AccountingTile testid="acc-invalid" label="无效（无交集不可评）" value={units.invalid} />
        </div>
        <Typography.Text type="secondary" className="ui-num" style={{ fontSize: 12.5 }}>
          {`成功 ${movies.ok} · 失败 ${movies.failed} · 失败片${unitLabel} ${units.failed}（失败片${unitLabel}不进 valid/invalid；无产出是测出的 0 分，计入有效）`}
        </Typography.Text>
      </div>

      {/* 基线对照（系统/随机/先验）：随机行 nDCG/HitRate 无解析式恒「暂无」 */}
      <div data-testid="scene-baseline-section" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <Typography.Title level={5} className="ui-section-heading">
          基线对照
        </Typography.Title>
        <Table<MetricRow>
          rowKey="name"
          columns={metricColumns(k, theta)}
          dataSource={baselineRows}
          pagination={false}
          size="small"
        />
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          {`随机基线 = 不放回均匀抽 k 个的解析期望（不采样可复现）；先验基线 = ${unitLabel} GT 全表标签均值降序取全局 Top 2，与系统同管线计分。`}
        </Typography.Text>
      </div>

      {/* 双宏对照（固定主格 θ0.8/K2）：单元直平均 vs 片内均值→跨片均值 */}
      <div data-testid="scene-macro-section" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <Typography.Title level={5} className="ui-section-heading">
          {`双宏平均对照（主格 θ=${PRIMARY_THETA}、K=${PRIMARY_K}）`}
        </Typography.Title>
        <Table<MetricRow>
          rowKey="name"
          columns={metricColumns(PRIMARY_K, PRIMARY_THETA)}
          dataSource={macroRows}
          pagination={false}
          size="small"
        />
      </div>

      {/* 单元诊断表（θ 联动重拉；表列恒服务端 k=2 产品口径） */}
      <div data-testid="scene-movie-section" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <Typography.Title level={5} className="ui-section-heading">
          {`${unitLabel}诊断`}
        </Typography.Title>
        <ClosedEvalUnitTable runId={runId} theta={theta} scope={scope} />
      </div>

      {/* 失败影片 / 产物下载 / 银标准口径（note 恒显 + calibre 三件套） */}
      <div data-testid="scene-artifacts-section" style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
        <div data-testid="scene-failed-section" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <Typography.Title level={5} className="ui-section-heading">
            {`失败影片（${report.failed_movies.length}）`}
          </Typography.Title>
          <Table
            rowKey="tt"
            columns={[
              { title: 'tt', dataIndex: 'tt', render: (v: string) => <span className="ui-mono">{v}</span> },
              { title: '错误', dataIndex: 'error' },
            ]}
            dataSource={report.failed_movies}
            pagination={false}
            size="small"
            locale={{ emptyText: '本批无失败影片' }}
          />
        </div>

        <div data-testid="scene-downloads-section" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <Typography.Title level={5} className="ui-section-heading">
            产物下载
          </Typography.Title>
          <div className="ui-download-list">
            {DOWNLOADS.map((name) => (
              <a key={name} className="ui-download-pill" href={fileUrl(runId, name)} download>
                <DownloadIcon />
                <span>{name}</span>
              </a>
            ))}
          </div>
        </div>

        <Alert
          type="info"
          showIcon
          title="银标准口径"
          description={
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <span>{report.note}</span>
              <Typography.Text type="secondary" style={{ fontSize: 12 }} data-testid="scene-calibre">
                {`模型 ${calibre.llm_model} · 向量 ${calibre.embedding_model} · prompt ${naText(calibre.prompt_version)} · 输入档位 ${calibre.input_modality == null ? NA : MODALITY_LABELS[calibre.input_modality] ?? calibre.input_modality} · 词库 ${naText(calibre.library_version)} · 数据集 ${naText(calibre.dataset_id)} · GT ${naText(calibre.gt_sha8)}`}
              </Typography.Text>
            </div>
          }
        />
      </div>
    </div>
  )
}
