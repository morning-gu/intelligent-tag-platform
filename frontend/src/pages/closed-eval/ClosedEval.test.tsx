// 闭环评测页测试：mock ../api/eval 的取数函数（页面只依赖该模块，mock 到
// 模块边界即隔离网络），覆盖：挂载双拉与历史行渲染（状态 Tag 文案、指标列、
// null 一律「暂无」——None≠0 纪律）、起跑载荷组装（library_xlsx_path 必填
// 留空被表单拦下、gt 输入已退役——数据集即真值，载荷不含 gt_path、
// dataset_root 取根输入挂载预填值；422 三路径校验明细在表单区 Alert 透出；
// 并发默认 4、custom 选片 ids）、running 行挂载发现 → getRun 接管轮询
// （Review Focus 6 的前端半边）、取消按钮调 cancelRun、2s 轮询推进 running→succeeded
// 与 running→failed（终态清定时器+刷新历史+起跑恢复；failed 是后端第五终态
// worker 兜底）、卸载清定时器、行点击取报告（404 毫秒
// 级窗口优雅提示不崩页面/成功渲染 Task 9 报告视图）、数据集加载失败提示。
// 轮询用例以 vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
// 只伪造 interval（setTimeout/Date/rAF 保持真实——antd 渲染与 RTL waitFor
// 不受影响），用 advanceTimersByTimeAsync 推进 tick 并以 act 包裹刷新。
// 进度明细视图（增补 2026-11-27）：running/interrupted 历史行点击与活跃卡
// 按钮进入——横幅/轮询 refreshTick/终态末次拍入表后报告就绪切报告/404 写序
// 窗口明细保留/双向互斥；明细表 stub 顶替。
// per-run 起跑配置（closed-run-config 2026-12）：三折叠面板默认收起（内容
// 懒渲染——未展开即未注册）；defaults 端点 Modal 打开时拉取作角标数据源、
// 失败降级「默认值以服务端为准」不阻塞；帧预算 0 随载荷显式发出（0 与
// false 是合法显式值，不得按 falsy 过滤——Review Focus 3）；未填分组不进
// 载荷；Sf 权重三项拼串 "0.1,0.6,0.3"；权重残填被「全填或全空」校验拦下。
// 布尔开关显示态（终审 Fix 1）：未触碰显示=服务端有效缺省（默认 true →
// 显示开）但载荷仍不携带（untouched = 不发送，显示层修复不改语义）；
// 默认 true 触碰关掉 → 显式 recall.generate_recall=false 进载荷（页面层
// 显式 false）。
// run 配置摘要（closed-run-config 2026-12 Task 7）：报告卡片（行点击展开）
// 与进行中卡片（activeRun 挂载即拉取——起跑即写盘，无终态门控）各挂一节
// RunConfigSummary；getRunConfig 缺省桩 null（旧 run 未留痕），显式用例覆盖。
// 多进行中 run（eval-concurrent-runs 2026-12-14）：全形态合计 cap 由后端
// 409 把关——running 行存在时起跑按钮不再禁用、前端互斥提示退役（既有
// 「起跑禁用」用例改写为 409 detail 透出）；挂载采纳 filter 全部 running 行
// → 多卡渲染（run-a/run-b 各自成卡，进度/按钮/配置摘要按 run 喂数，每卡
// 独立取消）；单定时器多 run 轮询；D7=A 共享面板：终态自动开报告仅对当前
// live 视图的 run 生效（非 live 的 run 终态不开报告——报告不被覆盖）。
// 打标策略（closed-direct-select 2026-12 Task 6）：表单单选「多腿打分」（默认）
// /「整库直选」，载荷顶层 strategy 恒发（既有严格载荷用例的期望对象补
// strategy: 'pipeline'）；选直选时多腿专属配置整块隐藏（2026-12-21 改隐藏、
// 原逐控件置灰）：打标粒度与三个折叠面板直接离场，不在 DOM 上留下置灰控件；
// 输入档位与全局输出上限对直选仍生效——上移基础表单区常驻挂载，不随策略
// 隐藏。隐藏字段的值不进载荷（onFinish 只收挂载字段），服务端按缺省回落并
// 留痕；切回多腿打分后面板恢复，先前值随 antd preserve 回显。
// 例外处理：「启用置信度计算」在切到直选时仍写表单值关闭（直选不支持置信
// 度计算——载荷层已不会携带卸载字段，保的是切回后开关显示「关」）；
// 「整库直选」的提示文案只在选中它时显示。
// 历史表直选标签（closed-direct-select 2026-12 Task 7）：strategy === 'direct'
// 的行在状态标签后再挂一个「直选」标签（历史表没有 run id 列，不新增列）；
// 多腿打分 run 的行不变。run id 不显示，行按 data-row-key 定位。
// 进度明细的打标策略（closed-direct-select 2026-12-20）：进入进度明细时把策略
// 传给明细表（direct）——进行中的 run 取历史列表对应行的 strategy，刚起跑、历史
// 列表里还没有这一行时取表单提交的值（handleStart 起跑成功后记下）；直选 run 的
// 明细表收到 direct=true，多腿打分 run 与留痕缺 strategy 的旧 run 为 false。
// 数据集 scope 联动与历史粒度拆表（scene-closed-eval Phase 4b + Segmented
// 拆表 2026-12-21 + character-closed-eval Task 7）：下拉 option 带
// 「内容级/场景级/角色级」标识；选中场景级/角色级数据集锁定粒度
// ['scene']/['character']（复选组禁用 + 场景数/角色数提示）、切回内容级
// 恢复默认多选；历史表按评测粒度拆三张表（Segmented 切换 + 徽标计数，
// 默认内容级）——每表只挂自己口径的指标列（内容 P@10 系 / 场景与角色
// P@2 系同列组），零跨列暂无。
// 注意：antd 对两个汉字的按钮自动插入空隙（"起跑"渲染为"起 跑"），按钮
// 可访问名查询一律用宽容正则（与 ModelConfig 测试同理）。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ClosedEval from './ClosedEval'
import ClosedEvalMovieTable from '../../components/ClosedEvalMovieTable'
import { ApiError } from '../../api/client'
import {
  cancelRun,
  listLibraryFiles,
  deleteRun,
  getDatasetRoot,
  getConfigDefaults,
  getReport,
  getRun,
  getRunConfig,
  listDatasets,
  listMovies,
  listRuns,
  retryRun,
  setDatasetRoot,
  startRun,
  type ClosedConfigDefaults,
  type ClosedEvalReport,
  type DatasetInfo,
  type MovieRef,
  type RunConfigGroups,
  type RunStatus,
  type RunSummary,
} from '../../api/eval'

vi.mock('../../api/eval', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/eval')>()
  return {
    ...actual,
    listDatasets: vi.fn(),
    listMovies: vi.fn(),
    startRun: vi.fn(),
    listRuns: vi.fn(),
    getRun: vi.fn(),
    cancelRun: vi.fn(),
    deleteRun: vi.fn(),
    getReport: vi.fn(),
    getDatasetRoot: vi.fn(),
    setDatasetRoot: vi.fn(),
    getConfigDefaults: vi.fn(),
    getRunConfig: vi.fn(),
    listLibraryFiles: vi.fn(),
    retryRun: vi.fn(),
  }
})

// 明细表以模块级 stub 顶替（真实组件经 api mock 拉数——页面层只需断言挂载
// 与 props 透传，模式同 ClosedEvalReport.test.tsx 的 movie-table mock；
// vi.mocked(...).mock.calls.at(-1)[0] 即末次渲染 props）。RunFunnelSummary
// 用真实实现（报告视图整体漏斗节消费——纯派生组件零请求）。
vi.mock('../../components/ClosedEvalMovieTable', async (importOriginal) => {
  const actual = await importOriginal<
    typeof import('../../components/ClosedEvalMovieTable')
  >()
  return {
    ...actual,
    default: vi.fn(() => <div data-testid="movie-table-stub" />),
  }
})

const mockedListDatasets = vi.mocked(listDatasets)
const mockedListMovies = vi.mocked(listMovies)
const mockedStartRun = vi.mocked(startRun)
const mockedListRuns = vi.mocked(listRuns)
const mockedGetRun = vi.mocked(getRun)
const mockedCancelRun = vi.mocked(cancelRun)
const mockedDeleteRun = vi.mocked(deleteRun)
const mockedGetReport = vi.mocked(getReport)
const mockedGetDatasetRoot = vi.mocked(getDatasetRoot)
const mockedSetDatasetRoot = vi.mocked(setDatasetRoot)
const mockedGetConfigDefaults = vi.mocked(getConfigDefaults)
const mockedListLibraryFiles = vi.mocked(listLibraryFiles)
const mockedGetRunConfig = vi.mocked(getRunConfig)
const mockedRetryRun = vi.mocked(retryRun)
const mockedMovieTable = vi.mocked(ClosedEvalMovieTable)

// ---------- 夹具（与后端 DatasetInfoOut / MovieRefOut / RunSummaryOut / RunStateOut 契约同形） ----------

/** 场景级数据集夹具（scene-closed-eval Phase 4b）：scope=scene + n_scenes
 * 场景总数——下拉粒度标识与起跑表单 scope 联动锁定用。 */
const SCENE_DATASET: DatasetInfo = {
  id: 'movie-scenes-88',
  gt_path: '/cache/MovieTags/gt/movie-scenes-88.csv',
  n_movies: 30,
  n_tags: 88,
  usable_movies: 30,
  scope: 'scene',
  n_scenes: 412,
  n_characters: null,
}

/** 角色级数据集夹具（character-closed-eval Task 7）：scope=character +
 * n_characters 角色总数——下拉粒度标识与起跑表单 scope 联动锁定用
 * （n_scenes 与其余形制互斥恒 null）。 */
const CHARACTER_DATASET: DatasetInfo = {
  id: 'movie-characters-96',
  gt_path: '/cache/MovieTags/gt/movie-characters-96.csv',
  n_movies: 30,
  n_tags: 96,
  usable_movies: 30,
  scope: 'character',
  n_scenes: null,
  n_characters: 96,
}

const DATASETS: DatasetInfo[] = [
  {
    id: 'genome-scores',
    gt_path: '/cache/MovieTags/gt/genome-scores.csv',
    n_movies: 131,
    n_tags: 147,
    usable_movies: 131,
    scope: 'content',
    n_scenes: null,
    n_characters: null,
  },
  {
    id: 'genome-tags-83',
    gt_path: '/cache/MovieTags/gt/genome-tags-83.csv',
    n_movies: 131,
    n_tags: 83,
    usable_movies: 129,
    scope: 'content',
    n_scenes: null,
    n_characters: null,
  },
  SCENE_DATASET,
  CHARACTER_DATASET,
]

/** custom 选片清单候选。 */
const MOVIES: MovieRef[] = [
  { tt: 'tt0000001', title: '铁道游击队' },
  { tt: 'tt0000002', title: '高山下的花环' },
  { tt: 'tt0000003', title: '芙蓉镇' },
]

/** 历史三行：succeeded（五指标齐全）/ cancelled（五指标 null→暂无）/
 * interrupted（进度与指标全 null→暂无）。finished_at：succeeded/cancelled
 * 有终态时刻，interrupted（老 run）无 → 暂无。 */
const RUNS_HISTORY: RunSummary[] = [
  {
    run_id: 'run-20261119-100000-ab12',
    dataset_id: 'genome-scores',
    status: 'succeeded',
    done: 30,
    total: 30,
    failed: 2,
    started_at: '2026-11-19T10:00:00',
    finished_at: '2026-11-19T11:30:00',
    error: null,
    input_modality: 'plot_dialogue_frame',
    p10: 0.52,
    r10: 0.31270967,  // 长浮点：4 位小数截尾显示 0.3127（显示优化 2026-12-02）
    r10_n_valid: 86,
    p10_n3: 0.71,
    r10_n3: 0.69,
    ndcg10_graded: 0.48,
  },
  {
    run_id: 'run-20261118-090000-cd34',
    dataset_id: 'genome-scores',
    status: 'cancelled',
    done: 12,
    total: 30,
    failed: 0,
    started_at: '2026-11-18T09:00:00',
    finished_at: '2026-11-18T10:05:00',
    error: null,
    input_modality: 'plot',
    p10: null,
    r10: null,
    r10_n_valid: null,
    p10_n3: null,
    r10_n3: null,
    ndcg10_graded: null,
  },
  {
    run_id: 'run-20261117-080000-ef56',
    dataset_id: null,
    status: 'interrupted',
    done: null,
    total: null,
    failed: null,
    started_at: null,
    finished_at: null,
    error: null,
    input_modality: null,  // 老 run → 暂无
    p10: null,
    r10: null,
    r10_n_valid: null,
    p10_n3: null,
    r10_n3: null,
    ndcg10_graded: null,
  },
]

/** 挂载历史里发现的活跃 run 行（运行中无报告，五指标 null；终态时刻未到）。 */
const RUNNING_SUMMARY: RunSummary = {
  run_id: 'run-20261120-120000-xy90',
  dataset_id: 'genome-scores',
  status: 'running',
  done: 8,
  total: 30,
  failed: 1,
  started_at: '2026-11-20T12:00:00',
  finished_at: null,
  error: null,
  input_modality: 'plot_dialogue',
  p10: null,
  r10: null,
  r10_n_valid: null,
  p10_n3: null,
  r10_n3: null,
  ndcg10_graded: null,
}

/** getRun 轮询中的进度快照（与 RUNNING_SUMMARY 同 run）。 */
const RUNNING_STATUS: RunStatus = {
  run_id: 'run-20261120-120000-xy90',
  status: 'running',
  done: 8,
  total: 30,
  failed: 1,
  started_at: '2026-11-20T12:00:00',
  finished_at: null,
  error: null,
}

/** getRun 的终态快照（轮询推进的落点）。 */
const SUCCEEDED_STATUS: RunStatus = {
  ...RUNNING_STATUS,
  status: 'succeeded',
  done: 30,
  failed: 2,
}

/** getRun 的 failed 终态快照（worker 收敛异常兜底态，closed_eval.py:692——
 * 后端第五终态，轮询必须同样收束）。 */
const FAILED_STATUS: RunStatus = {
  ...RUNNING_STATUS,
  status: 'failed',
  done: 12,
  error: 'RuntimeError: 收敛循环异常',
}

/** failed 终态的历史摘要行（终态刷新后进入历史表，done=14 与 cancelled 行
 * 的 12/30 区分定位）。 */
const FAILED_SUMMARY: RunSummary = {
  ...RUNNING_SUMMARY,
  status: 'failed',
  done: 14,
  error: 'RuntimeError: 收敛循环异常',
}

/** 终态刷新后的 succeeded 摘要行（404 写序窗口用例：行点击路由需要终态行）。 */
const SUCCEEDED_SUMMARY: RunSummary = {
  ...RUNNING_SUMMARY,
  status: 'succeeded',
  done: 30,
  failed: 2,
  finished_at: '2026-11-20T12:30:00',
}

/** 场景级 run 的历史摘要行（scene-closed-eval Phase 4b）：粒度自描述
 * evaluation_scope=scene + 场景四指标（θ0.8/K2 主格直取）；内容五指标恒
 * null（粒度二形不混排）。指标值取互异小数，供行内 toHaveTextContent 断言。 */
const SCENE_RUN_SUMMARY: RunSummary = {
  run_id: 'run-20261219-140000-sc01',
  dataset_id: 'movie-scenes-88',
  status: 'succeeded',
  done: 20,
  total: 20,
  failed: 0,
  started_at: '2026-12-19T14:00:00',
  finished_at: '2026-12-19T15:00:00',
  error: null,
  input_modality: 'plot_dialogue',
  p10: null,
  r10: null,
  r10_n_valid: null,
  p10_n3: null,
  r10_n3: null,
  ndcg10_graded: null,
  evaluation_scope: 'scene',
  p2: 0.35,
  r2: 0.28,
  ndcg2: 0.41,
  hit2: 0.55,
}

/** 角色级 run 的历史摘要行（character-closed-eval Task 7）：粒度自描述
 * evaluation_scope=character + 挂载四指标（θ0.8/K2 主格直取——与场景级
 * 同键，列组同定义复用）；内容五指标恒 null（粒度互斥不混排）。指标值与
 * 场景夹具互异，供行内 toHaveTextContent 断言区分两表。 */
const CHARACTER_RUN_SUMMARY: RunSummary = {
  run_id: 'run-20261220-093000-ch01',
  dataset_id: 'movie-characters-96',
  status: 'succeeded',
  done: 18,
  total: 18,
  failed: 0,
  started_at: '2026-12-20T09:30:00',
  finished_at: '2026-12-20T10:30:00',
  error: null,
  input_modality: 'plot_dialogue',
  p10: null,
  r10: null,
  r10_n_valid: null,
  p10_n3: null,
  r10_n3: null,
  ndcg10_graded: null,
  evaluation_scope: 'character',
  p2: 0.63,
  r2: 0.57,
  ndcg2: 0.66,
  hit2: 0.71,
}

/** 多活跃 run 夹具（eval-concurrent-runs 2026-12-14）：两行 running 挂载
 * 采纳——run-a/run-b 各自成卡；done/failed 取互异值以断言进度按卡喂数。 */
const RUNNING_SUMMARY_A: RunSummary = {
  ...RUNNING_SUMMARY,
  run_id: 'run-a',
  done: 3,
  failed: 0,
}
const RUNNING_SUMMARY_B: RunSummary = {
  ...RUNNING_SUMMARY,
  run_id: 'run-b',
  done: 5,
  failed: 1,
}
const RUNNING_STATUS_A: RunStatus = { ...RUNNING_STATUS, run_id: 'run-a', done: 3, failed: 0 }
const RUNNING_STATUS_B: RunStatus = { ...RUNNING_STATUS, run_id: 'run-b', done: 5, failed: 1 }
/** 双 run 终态快照（D7=A 用例：两 run 同拍到终态，报告只开 live 视图那个）。 */
const SUCCEEDED_STATUS_A: RunStatus = { ...RUNNING_STATUS_A, status: 'succeeded', done: 30 }
const SUCCEEDED_STATUS_B: RunStatus = { ...RUNNING_STATUS_B, status: 'succeeded', done: 30 }

/** interrupted 行的磁盘 meta 起跑骨架（后端 history 现状：meta 只在起跑/
 * 终态写盘——中断 run 的 done 恒 0、failed 恒 0、total 定格，真实进度只在
 * progress.jsonl）。横幅对 done/failed 渲染「—」不照抄失真值（I2 修复），
 * total 骨架即真值照常。 */
const INTERRUPTED_SKELETON_SUMMARY: RunSummary = {
  ...RUNS_HISTORY[2],
  done: 0,
  total: 30,
  failed: 0,
}

/** getReport 成功夹具（与后端 report.json 组装结构同形，banner/warning 无）。 */
/** 旧 schema 形状的报告夹具（grid 带退役的 ndcg 键、baselines.prior 为旧
 * 裸数组、无 schema/n_grid/ndcg 键——运行时容错全路径；类型断言豁免同
 * ClosedEvalReport.test 的 OLD_REPORT 模式：旧形状本就不满足 v2 类型）。 */
const REPORT = {
  banner: null,
  sample_accounting: { total: 30, ok: 28, failed: 2, invalid: 0, no_gt: 0 },
  grid: [
    {
      theta: 0.4,
      k: 10,
      n_valid: 28,
      precision: 0.52,
      recall: 0.2,
      ndcg: 0.48,
      precision_ci: [0.4, 0.6],
      recall_ci: [0.1, 0.3],
      ndcg_ci: [0.35, 0.55],
      precision_random: 0.02,
      recall_random: 0.08,
    },
  ],
  baselines: { prior: [] },
  coverage: { min: 0.2, median: 0.55, max: 0.9, values: [0.2, 0.55, 0.9] },
  spearman: { macro: 0.42, per_movie: [] },
  failed_movies: [],
  warning: null,
  calibre: {
    llm_model: 'qwen3.8-27b',
    embedding_model: 'bge-m3',
    prompt_version: 'closed-v1',
    library_version: null,
    dataset_id: 'genome-scores',
    gt_sha8: 'abcd1234',
  },
  note: 'genome relevance 是模型输出非人工标注',
} as unknown as ClosedEvalReport

/** per-run 起跑配置缺省值夹具（v2 策略化，闭环策略化 T8：与后端
 * resolve_eval_config 的评测缺省形态一致=质量档——recall 两策略
 * {type, top_k}、ranking 两策略名、global 保留、rrf_k=60；enabled=false
 * 是 D1 裁决、sf/gate/max_tags 取常量；权重为归一最短十进制逗号串；
 * inner_concurrency 为片内并发缺省 4——2027-01 置信度全并行单旋钮）。 */
const CONFIG_DEFAULTS: ClosedConfigDefaults = {
  strategy: 'pipeline',
  recall_strategies: [
    { type: 'vector_global', top_k: 50 },
    { type: 'llm_global', top_k: 50 },
  ],
  multiplier: 5,
  per_dir_cap: 50,
  batch_size: 5,
  frame_budget: 10,
  ranking_strategies: ['relevance_est', 'llm_rank'],
  retention: 'global',
  rrf_k: 60,
  max_tags: 10,
  selection_threshold: 0.5,
  sf_weights: '0.2,0.5,0.3',
  gate_threshold: 0.75,
  enabled: false,
  weights: '0.45,0.3,0.25',
  variance_tolerance: 0.2,
  fusion_j: 0.5,
  relevance_batch: 10,
  scorer_evi_weights: '0.5,0.5,0',
  inner_concurrency: 4,
}

/** run 起跑生效配置夹具（v2 留痕：version=2 + 策略清单 + v1 留痕键并存；
 * frame_budget=0 是合法显式值）。 */
const RUN_CONFIG: RunConfigGroups = {
  version: 2,
  recall: {
    strategies: [
      { type: 'vector_global', top_k: 50 },
      { type: 'llm_global', top_k: 50 },
    ],
    mode: 'global',
    multiplier: 8,
    per_dir_cap: 40,
    batch_size: 6,
    frame_budget: 0,
    generate_recall: false,
    generate_recall_count: 20,
    generate_recall_min_cos: 0.45,
    recall_lambda: 6,
    recall_top_k_per_type: 60,
  },
  ranking: {
    strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }],
    retention: 'global',
    rrf_k: 60,
    max_tags: 12,
    selection_threshold: 0.5,
    sf_weights: '0.1,0.6,0.3',
    gate_threshold: 0.75,
  },
  confidence: {
    enabled: true,
    weights: '0.45,0.3,0.25',
    variance_tolerance: 0.2,
    fusion_j: 0.5,
  },
}

// ---------- mock 装配与查询辅助 ----------

/** 无活跃 run 的常规桩：数据集与历史齐备。 */
function mockIdleApis() {
  mockedListDatasets.mockResolvedValue(DATASETS)
  mockedListRuns.mockResolvedValue(RUNS_HISTORY)
  mockedGetDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
}

/** 挂载历史含活跃 run 的桩（配合 getRun 返回 running 进度）。 */
function mockActiveRunApis() {
  mockedListDatasets.mockResolvedValue(DATASETS)
  mockedListRuns.mockResolvedValue([RUNNING_SUMMARY])
  mockedGetRun.mockResolvedValue(RUNNING_STATUS)
}

/** 双活跃 run 桩（eval-concurrent-runs 2026-12-14）：挂载历史两行 running
 * （filter 全采纳），getRun 按 id 回对应 running 快照。 */
function mockTwoActiveRunApis() {
  mockedListDatasets.mockResolvedValue(DATASETS)
  mockedListRuns.mockResolvedValue([RUNNING_SUMMARY_A, RUNNING_SUMMARY_B])
  mockedGetDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
  mockedGetRun.mockImplementation((id: string) =>
    Promise.resolve(id === 'run-a' ? RUNNING_STATUS_A : RUNNING_STATUS_B))
}

/** 明细表 stub 的末次渲染 props（断言 runId/refreshTick/direct 透传）。 */
function lastTableProps(): { runId: string; refreshTick?: number; direct?: boolean } {
  const call = mockedMovieTable.mock.calls.at(-1)
  expect(call).toBeDefined()
  return call![0]
}

/** 打开「新建评测」右侧抽屉。 */
function openNewEvalDrawer() {
  fireEvent.click(screen.getByRole('button', { name: '新建评测' }))
}

/** 打开顶部「切换目录」气泡。 */
function openRootPopover() {
  fireEvent.click(screen.getByRole('button', { name: '切换目录' }))
}

/** 展开 per-run 配置折叠面板（Collapse 头部为 role=button 的折叠头）。 */
function expandConfigPanel(title: string) {
  fireEvent.click(screen.getByRole('button', { name: title }))
}

/** 选中数据集下拉第一项（打开下拉 → 按 title 定位点击，与 GenerationTasks
 * 测试的 antd v6 下拉交互方式一致）。 */
async function selectDataset(title: string) {
  if (!screen.queryByRole('combobox', { name: '数据集' })) {
    openNewEvalDrawer()
  }
  fireEvent.mouseDown(await screen.findByRole('combobox', { name: '数据集' }))
  fireEvent.click(await screen.findByTitle(title))
}

/** 起跑前置：等数据集根挂载预填（dataset_root 进载荷的前提）+ 填标签库
 * xlsx 路径（表单必填项——留空被校验拦下不发请求）。 */
async function fillStartPaths(library = '/cache/library.xlsx') {
  await screen.findAllByText(/当前生效：\/cache\/MovieTags/)
  fireEvent.change(screen.getByRole('combobox', { name: '标签库' }), {
    target: { value: library },
  })
}

beforeEach(() => {
  mockedListDatasets.mockReset()
  mockedListMovies.mockReset()
  mockedStartRun.mockReset()
  mockedListRuns.mockReset()
  mockedGetRun.mockReset()
  mockedCancelRun.mockReset()
  mockedDeleteRun.mockReset()
  mockedGetReport.mockReset()
  mockedGetDatasetRoot.mockReset()
  mockedSetDatasetRoot.mockReset()
  mockedGetConfigDefaults.mockReset()
  mockedGetRunConfig.mockReset()
  mockedListLibraryFiles.mockReset()
  mockedRetryRun.mockReset()
  // run 配置摘要缺省桩（辅助节）：null = 旧 run 未留痕——多数用例不关心
  // 该节，显式断言的用例自行 mockResolvedValue 覆盖
  mockedGetRunConfig.mockResolvedValue({ config: null, input_modality: null, llm_model: null })
  // 标签库枚举缺省桩（闭环策略化 T8）：空集——显式用例自行覆盖
  mockedListLibraryFiles.mockResolvedValue({ root: '/cache/MovieTags', files: [] })
  localStorage.clear()
})

afterEach(() => {
  vi.clearAllMocks()
})

// ---------- 用例 ----------

describe('ClosedEval 闭环评测页', () => {
  it('挂载拉取数据集与历史：行渲染完成数量/三指标列（T9 九列口径），null 一律「暂无」，长浮点 4 位截尾', async () => {
    mockIdleApis()
    render(<ClosedEval />)

    // 记录行列（显示优化 2026-12-02：nDCG@10三档列不显示——载荷字段保留）
    expect(screen.getByText('P@10(θ0.2)')).toBeInTheDocument()
    expect(screen.getByText('R@10(θ0.8)')).toBeInTheDocument()
    expect(screen.getByText('P@10(N=3)')).toBeInTheDocument()
    expect(screen.queryByText('R@10(N=3)')).not.toBeInTheDocument()  // T9 精简退役
    expect(screen.queryByText('nDCG@10三档(0.2,0.8)')).not.toBeInTheDocument()
    // Segmented 粒度拆表（2026-12-21）：默认内容级段位；内容级表不挂场景
    // 指标列（混合情况不再整列「暂无」）——徽标计数在历史加载完成后断言
    expect(screen.queryByText('P@2(θ0.8)')).not.toBeInTheDocument()

    // succeeded 行出现即证明挂载历史拉取完成（数据集拉取由下拉选片用例证明）
    await screen.findByText('2026-11-19 10:00:00')  // 历史行就绪
    const okRow = document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261119-100000-ab12"]')!
    expect(okRow).not.toBeNull()
    expect(mockedListRuns).toHaveBeenCalledTimes(1)
    expect(okRow).toHaveTextContent('genome-scores')
    expect(okRow).toHaveTextContent('30/30')
    expect(okRow).toHaveTextContent('0.52')
    expect(okRow).toHaveTextContent('0.3127')  // 4 位小数截尾（夹具 0.31270967）
    expect(okRow).not.toHaveTextContent('0.312709')
    expect(okRow).toHaveTextContent('0.71')
    // 历史加载完成后的徽标计数（夹具三行全内容级）
    expect(screen.getByText('内容级 3')).toBeInTheDocument()
    expect(screen.getByText('场景级 0')).toBeInTheDocument()

    // cancelled 行：12/30、失败 0，内容四指标 null → 暂无（场景列已随
    // 拆表离场，不再计入）
    const cancelledRow = document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261118-090000-cd34"]')!
    expect(cancelledRow).toBeTruthy()
    expect(cancelledRow).toHaveTextContent('12/30')
    // 暂无 = 内容三指标（R@10(N=3) 列已退役）
    expect(within(cancelledRow).getAllByText('暂无')).toHaveLength(3)

    // interrupted 行（T9：状态列退役，行按 data-row-key 定位）：进度/开始/
    // 结束时间/数据集/输入数据/内容三指标全 null → 8 个「暂无」
    const interruptedRow = document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261117-080000-ef56"]')!
    expect(interruptedRow).toBeTruthy()
    expect(within(interruptedRow).getAllByText('暂无')).toHaveLength(8)
  })

  it('历史表渲染结束时间列：有值显示格式化时间，null → 暂无', async () => {
    mockIdleApis()
    render(<ClosedEval />)
    // succeeded 行的 finished_at → 格式化时间
    const okRow = (await screen.findByText('2026-11-19 11:30:00')).closest('tr')!
    expect(okRow).toHaveTextContent('2026-11-19 11:30:00')
    // cancelled 行的 finished_at 也渲染
    expect(screen.getByText('2026-11-18 10:05:00')).toBeInTheDocument()
    // interrupted 行 finished_at null → 第 9 个「暂无」（首个用例已计数，
    // 这里只确认该行不出现任何格式化时间）
    const interruptedRow = document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261117-080000-ef56"]')!
    expect(interruptedRow.textContent).not.toMatch(/2026-/)
  })

  it('再次点击同一评测行收起报告，无需重新请求', async () => {
    mockIdleApis()
    mockedGetReport.mockResolvedValue(REPORT)
    render(<ClosedEval />)

    const row = (await screen.findByText('2026-11-19 10:00:00')).closest('tr')!
    fireEvent.click(row)
    const report = await screen.findByText(/评测报告：run-20261119-100000-ab12/)
    expect(screen.queryByRole('button', { name: /收起报告/ })).not.toBeInTheDocument()

    fireEvent.click(row)
    expect(report).not.toBeInTheDocument()
    expect(mockedGetReport).toHaveBeenCalledTimes(1)
  })

  it('删除终态 run：Popconfirm 确认 → deleteRun + 刷新历史 + 报告卡片收起', async () => {
    mockIdleApis()
    mockedGetReport.mockResolvedValue(REPORT)
    mockedDeleteRun.mockResolvedValue({ ok: true })
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    // 先打开该 run 的报告（行点击），再删它——报告卡片应一并收起
    fireEvent.click(
      screen.getByText('2026-11-19 10:00:00'))
    expect(
      await screen.findByText(/评测报告：run-20261119-100000-ab12/)).toBeInTheDocument()
    fireEvent.click(
      within(screen.getByText('2026-11-19 10:00:00').closest('tr')!)
        .getByRole('button', { name: /删\s*除/ }))
    fireEvent.click(await screen.findByRole('button', { name: /确\s*定/ }))
    await waitFor(() =>
      expect(mockedDeleteRun).toHaveBeenCalledWith('run-20261119-100000-ab12'))
    // 等 UI 生效而非只看 mock 调用数：报告收起是异步续体里的状态更新
    await waitFor(() => {
      expect(mockedListRuns).toHaveBeenCalledTimes(2)
      expect(
        screen.queryByText(/评测报告：run-20261119-100000-ab12/)).not.toBeInTheDocument()
    })
    // 删除点击不得连带触发行点击重开报告（外层 span 拦截冒泡）
    expect(mockedGetReport).toHaveBeenCalledTimes(1)
  })

  it('删除失败（409 运行中）：透出后端 detail，不崩页面', async () => {
    mockIdleApis()
    mockedDeleteRun.mockRejectedValue(
      new ApiError(409, '运行中的 run 不可删除（先取消或等收尾）：run-x'))
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    fireEvent.click(
      within(screen.getByText('2026-11-19 10:00:00').closest('tr')!)
        .getByRole('button', { name: /删\s*除/ }))
    fireEvent.click(await screen.findByRole('button', { name: /确\s*定/ }))
    expect(await screen.findByText(/不可删除（先取消或等收尾）/)).toBeInTheDocument()
    // 失败不刷新历史（挂载一次之外无第二次拉取）
    expect(mockedListRuns).toHaveBeenCalledTimes(1)
  })

  it('运行中行的删除按钮禁用', async () => {
    mockActiveRunApis()
    render(<ClosedEval />)
    expect(await screen.findByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()
    // 行按 data-row-key 定位（T9：状态列退役）
    const row = document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261120-120000-xy90"]')!
    expect(within(row).getByRole('button', { name: /删\s*除/ })).toBeDisabled()
  })

  it('起跑：表单无 θ/K 档位输入（退役），载荷含三路径输入，并发度默认 4', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    // 本用例只断言载荷：受理后的立即首拉给终态，轮询即止（不留活定时器跨卸载）
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    // 三路径输入（Task 13）：库 xlsx 必填；gt 留空不携带（服务端按
    // 根/gt/{dataset}.csv 推导）；dataset_root 取根输入的挂载预填值
    await fillStartPaths()
    // θ/K 档位输入退役（报告重设计 2026-12-01：档位全局固定）
    expect(screen.queryByText('θ 档位')).not.toBeInTheDocument()
    expect(screen.queryByText('K 档位')).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText(/默认档/)).not.toBeInTheDocument()
    // 并发度保持初始值 4（input value 为字符串）
    expect(screen.getByRole('spinbutton', { name: '并发度' })).toHaveValue('4')

    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    // 严格深比较：载荷不含 thetas/ks 键（起跑档位退役）；三路径字段就位
    expect(mockedStartRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'all' },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
      input_modality: 'plot_dialogue',
      target_scopes: ['content'],
      // v2 策略化：策略清单恒发（质量档缺省显式化，拍板 9）；retention
      // initialValue 恒发；Top-K 未填不携带
      recall: { strategies: [{ type: 'vector_global' }, { type: 'llm_global' }] },
      ranking: { strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }], retention: 'global' },
    })
  })

  it('起跑：影片集默认全部（拍板 10b），载荷含 v2 策略组', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    // 严格深比较：gt_path 留空不携带
    expect(mockedStartRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'all' },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
      input_modality: 'plot_dialogue',
      target_scopes: ['content'],
      // v2 策略化：策略清单恒发（质量档缺省显式化，拍板 9）；retention
      // initialValue 恒发；Top-K 未填不携带
      recall: { strategies: [{ type: 'vector_global' }, { type: 'llm_global' }] },
      ranking: { strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }], retention: 'global' },
    })
  })

  it('起跑表单无 gt 文件输入（数据集即真值），载荷不含 gt_path 键', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    // gt 文件输入已随「gt 非必选」退役：选数据集即选真值（服务端按
    // root/gt/{dataset}.csv 推导），表单不再出现 gt 文件路径输入
    expect(screen.queryByRole('textbox', { name: 'gt 文件路径' })).not.toBeInTheDocument()
    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    // 严格深比较：载荷不含 gt_path 键（gt 由服务端按 dataset 推导）
    expect(mockedStartRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'all' },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
      input_modality: 'plot_dialogue',
      target_scopes: ['content'],
      // v2 策略化：策略清单恒发（质量档缺省显式化，拍板 9）；retention
      // initialValue 恒发；Top-K 未填不携带
      recall: { strategies: [{ type: 'vector_global' }, { type: 'llm_global' }] },
      ranking: { strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }], retention: 'global' },
    })
  })

  it('起跑三路径：标签库留空被表单必填校验拦下（不发请求）', async () => {
    mockIdleApis()
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    expect(await screen.findByText('请选择或填写标签库 xlsx 文件路径')).toBeInTheDocument()
    expect(mockedStartRun).not.toHaveBeenCalled()
  })

  it('起跑 422（三路径校验）：表单区 Alert 透出后端明细，不进进行中卡片', async () => {
    mockIdleApis()
    mockedStartRun.mockRejectedValue(
      new ApiError(422, '标签库文件不存在：/cache/library.xlsx'))
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    // 422 明细（库文件不存在/解析失败/gt 缺失/根非目录）在表单区透出
    expect(await screen.findByText('起跑输入校验失败')).toBeInTheDocument()
    expect(screen.getByText('标签库文件不存在：/cache/library.xlsx')).toBeInTheDocument()
    expect(screen.queryByText(/已完成\s*\d+\s*\/\s*\d+/)).not.toBeInTheDocument()
    // 起跑按钮仍可用（修正输入后可重试）
    expect(screen.getByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()
  })

  it('自定义影片集：listMovies 拉清单，选中 tt 进载荷 ids', async () => {
    mockIdleApis()
    mockedListMovies.mockResolvedValue(MOVIES)
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    fireEvent.click(screen.getByRole('radio', { name: '自定义' }))

    // custom 选中后按数据集拉影片清单
    await waitFor(() => expect(mockedListMovies).toHaveBeenCalledWith('genome-scores'))
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '影片清单' }))
    fireEvent.click(await screen.findByTitle('铁道游击队'))
    fireEvent.click(await screen.findByTitle('高山下的花环'))

    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    expect(mockedStartRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'custom', ids: ['tt0000001', 'tt0000002'] },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
      input_modality: 'plot_dialogue',
      target_scopes: ['content'],
      recall: { strategies: [{ type: 'vector_global' }, { type: 'llm_global' }] },
      ranking: { strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }], retention: 'global' },
    })
  })

  it('自定义影片集：搜索框输入关键字按标题过滤下拉选项', async () => {
    mockIdleApis()
    mockedListMovies.mockResolvedValue(MOVIES)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    fireEvent.click(screen.getByRole('radio', { name: '自定义' }))
    await waitFor(() => expect(mockedListMovies).toHaveBeenCalledWith('genome-scores'))

    // 打开下拉并输入搜索词：列表应过滤到标题含「花环」的一部
    const search = screen.getByRole('combobox', { name: '影片清单' })
    fireEvent.mouseDown(search)
    fireEvent.change(search, { target: { value: '花环' } })

    await waitFor(() => {
      expect(screen.getByTitle('高山下的花环')).toBeInTheDocument()
    })
    expect(screen.queryByTitle('铁道游击队')).not.toBeInTheDocument()
    expect(screen.queryByTitle('芙蓉镇')).not.toBeInTheDocument()
  })

  it('搜索按 tt 编号命中（大小写不敏感）', async () => {
    mockIdleApis()
    mockedListMovies.mockResolvedValue(MOVIES)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    fireEvent.click(screen.getByRole('radio', { name: '自定义' }))
    await waitFor(() => expect(mockedListMovies).toHaveBeenCalledWith('genome-scores'))

    // 大写 tt 编号也能命中（filterOption 小写化）
    const search = screen.getByRole('combobox', { name: '影片清单' })
    fireEvent.mouseDown(search)
    fireEvent.change(search, { target: { value: 'TT0000002' } })
    await waitFor(() => {
      expect(screen.getByTitle('高山下的花环')).toBeInTheDocument()
    })
    expect(screen.queryByTitle('铁道游击队')).not.toBeInTheDocument()
    expect(screen.queryByTitle('芙蓉镇')).not.toBeInTheDocument()
  })

  // ---------- per-run 起跑配置（closed-run-config 2026-12） ----------

  it('创建表单：三折叠面板默认收起，展开召回面板见策略复选与默认值角标', async () => {
    mockIdleApis()
    mockedGetConfigDefaults.mockResolvedValue(CONFIG_DEFAULTS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    openNewEvalDrawer()

    const recallHeader = await screen.findByRole('button', { name: '召回配置' })
    const rankingHeader = screen.getByRole('button', { name: '排序配置' })
    const confidenceHeader = screen.getByRole('button', { name: '置信度计算配置' })
    expect(recallHeader).toHaveAttribute('aria-expanded', 'false')
    expect(rankingHeader).toHaveAttribute('aria-expanded', 'false')
    expect(confidenceHeader).toHaveAttribute('aria-expanded', 'false')
    // Modal 打开时拉取缺省值端点（角标数据源）
    await waitFor(() => expect(mockedGetConfigDefaults).toHaveBeenCalledTimes(1))

    // 展开召回面板：策略复选（6 项，质量档两勾=拍板 9）+ Top-K + 批大小；
    // 分目录参数默认隐藏（未勾分目录策略）
    fireEvent.click(recallHeader)
    expect(await screen.findByRole('checkbox', { name: '全局向量' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '全局LLM' })).toBeChecked()
    for (const name of ['分目录向量', '分目录LLM', '全量', '生成式']) {
      expect(screen.getByRole('checkbox', { name })).not.toBeChecked()
    }
    expect(screen.getByRole('spinbutton', { name: '召回 Top-K' })).toBeInTheDocument()
    expect(screen.getByRole('spinbutton', { name: '批次大小' })).toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: '召回倍率' })).not.toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: '帧预算' })).not.toBeInTheDocument()

    // 默认值角标（Top-K 取质量档首策略 top_k；批大小=5）
    expect(await screen.findByText('默认 50（服务端）')).toBeInTheDocument()
    expect(screen.getByText('默认 5（服务端）')).toBeInTheDocument()

    // 展开排序配置面板：策略复选两勾 + 保留策略默认全局 + 帧预算
    console.log('CK6 before-ranking-click')
    fireEvent.click(screen.getByRole('button', { name: '排序配置' }))
    console.log('CK7 after-ranking-click')
    expect(await screen.findByRole('checkbox', { name: '相关性估计' })).toBeChecked()
    console.log('CK8 ranking-checkbox-ok')
    expect(screen.getByRole('checkbox', { name: 'LLM排序' })).toBeChecked()
    console.log('CK9 llm-ok')
    // rerank_model 选项存在（网关交叉编码器重排；缺省不勾——质量档不变）
    expect(screen.getByRole('checkbox', { name: 'Rerank重排' })).not.toBeChecked()
    console.log('CK9b rerank-option-ok')
    expect(screen.getByRole('radio', { name: '全局保留' })).toBeChecked()
    console.log('CK10 retention-ok')
    expect(screen.getByRole('checkbox', { name: 'LLM排序' })).toBeChecked()
    expect(screen.getByRole('radio', { name: '全局保留' })).toBeChecked()
    expect(screen.getByRole('radio', { name: '分目录保留' })).not.toBeChecked()
    // 帧预算随帧档位显隐（视觉证据腿专属——剧情+台词档下结构性缺席）
    expect(screen.queryByRole('spinbutton', { name: '帧预算' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('radio', { name: '剧情+台词+关键帧' }))
    expect(await screen.findByRole('spinbutton', { name: '帧预算' })).toBeInTheDocument()
    expect(screen.getAllByText(/默认 10（服务端）/, { selector: '.ant-form *' }).length).toBeGreaterThan(0)
    // 帧预算三态语义提示（>0 前N中帧 / 0 纯文本 / 负 头中尾全量）
    expect(screen.getByText(/按时长取前 N 中帧/)).toBeInTheDocument()
  })

  it('输入档位默认剧情+台词；帧预算随评分与排序面板；无 legacy 证据权重', async () => {
    mockIdleApis()
    mockedGetConfigDefaults.mockResolvedValue(CONFIG_DEFAULTS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    openNewEvalDrawer()

    // 展开评分与排序面板（帧预算所在；输入档位已上移基础表单区，无需展开
    // 即可查——面板懒渲染，收起不挂载）
    fireEvent.click(await screen.findByRole('button', { name: '排序配置' }))
    // ② 输入档位缺省剧情+台词（帧模态双重实锤无正贡献——5047 去帧消融
    // NDCG +2.4*、2845 帧臂首跑无正贡献；表单默认 = 已验证最优档）
    const dialogue = await screen.findByRole('radio', { name: '剧情+台词' })
    expect(dialogue).toBeChecked()
    expect(screen.getByRole('radio', { name: '剧情+台词+关键帧' })).not.toBeChecked()

    // ① 帧预算随帧档位显隐（剧情+台词档 → 视觉腿结构性缺席 → 隐藏）
    expect(screen.queryByRole('spinbutton', { name: '帧预算' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('radio', { name: '剧情+台词+关键帧' }))
    expect(await screen.findByRole('spinbutton', { name: '帧预算' })).toBeInTheDocument()

    // ④ legacy 证据权重字段退役（evi_weights 全链退役的前端面）
    expect(screen.queryByLabelText('证据权重 A', { selector: 'input' })).not.toBeInTheDocument()
    expect(screen.queryByText('证据权重（legacy）')).not.toBeInTheDocument()
  })

  it('评分与排序面板：门控/筛选阈值 tooltip 消歧（判定闸门 vs 目录保底资格）', async () => {
    mockIdleApis()
    mockedGetConfigDefaults.mockResolvedValue(CONFIG_DEFAULTS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    openNewEvalDrawer()
    fireEvent.click(await screen.findByRole('button', { name: '排序配置' }))

    // antd Form.Item tooltip 图标挂在 label 内 .ant-form-item-tooltip
    const tooltipIcon = (label: string) => {
      const icon = screen.getByText(label).closest('label')
        ?.querySelector('.ant-form-item-tooltip')
      expect(icon).not.toBeNull()
      return icon as HTMLElement
    }
    // 门控阈值 = 判定侧闸门（Srel 低于阈值整条丢弃）
    fireEvent.mouseEnter(tooltipIcon('门控阈值'))
    expect(await screen.findByRole('tooltip')).toHaveTextContent('判定侧的闸门')
    // 筛选阈值 = 选择侧目录保底资格线（最高 Sf 严格超阈才有保底名额）——
    // 仅 per_dir 保留消费，切分目录保留后显形
    fireEvent.click(screen.getByRole('radio', { name: '分目录保留' }))
    await waitFor(() => expect(screen.getByText('筛选阈值')).toBeInTheDocument())
    fireEvent.mouseEnter(tooltipIcon('筛选阈值'))
    expect(await screen.findByRole('tooltip')).toHaveTextContent('保底资格')
  })

  it('起跑：帧预算填 0 随载荷发出（0 是合法显式值，不得按 falsy 过滤）', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    // 本用例只断言载荷：受理后的立即首拉给终态，轮询即止
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    // 帧预算随帧档位显隐：切关键帧档后显形，显式填 0（纯文本臂）——Review Focus 3
    fireEvent.click(screen.getByRole('radio', { name: '剧情+台词+关键帧' }))
    fireEvent.click(await screen.findByRole('button', { name: '排序配置' }))
    expandConfigPanel('召回配置')
    fireEvent.change(await screen.findByRole('spinbutton', { name: '帧预算' }), {
      target: { value: '0' },
    })
    // 再收起面板——Collapse 折叠态不影响提交（展开过即字段常驻注册，值随提交）
    expandConfigPanel('召回配置')
    await waitFor(() =>
      expect(screen.getByRole('button', { name: '召回配置' })).toHaveAttribute(
        'aria-expanded',
        'false',
      ))
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    // 严格深比较：recall 组 = 恒发策略清单 + 显式 frame_budget: 0；
    // confidence 未填不进载荷
    expect(mockedStartRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'all' },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      input_modality: 'plot_dialogue_frame',
      target_scopes: ['content'],
      dataset_root: '/cache/MovieTags',
      recall: { strategies: [{ type: 'vector_global' }, { type: 'llm_global' }], frame_budget: 0 },
      ranking: { strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }], retention: 'global' },
    })
  })

  it('起跑：LLM排序腿参数（观众认可 + K10）随载荷发出，缺省不携带', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261226-100000-lr01' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    // 参数区随 llm_rank 勾选显形；判据/条数改动携带，缺省（gated/relevance）
    // 不携带（服务端回落同值——载荷形状与既有零扰动）
    fireEvent.click(await screen.findByRole('radio', { name: '观众认可' }))
    fireEvent.change(await screen.findByRole('spinbutton', { name: 'LLM排序输出条数' }), {
      target: { value: '10' },
    })
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    expect(mockedStartRun.mock.calls[0]![0].ranking?.strategies).toEqual([
      { type: 'relevance_est' },
      { type: 'llm_rank', criterion: 'audience', top_k: 10 },
    ])
  })

  it('起跑：取消相关性估计 → LLM排序输入域控件隐藏、载荷显式 pool（交叉校验三）', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261226-100000-lr02' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    // 勾选相关性估计时输入域可选；判据/输出条数与相关性估计无关恒显示
    expect(await screen.findByRole('radio', { name: '过门候选（gated）' })).toBeEnabled()
    // 取消相关性估计 → 输入域控件隐藏（无门控序、输入恒 pool，无选择可言）
    fireEvent.click(screen.getByRole('checkbox', { name: '相关性估计' }))
    await waitFor(() =>
      expect(screen.queryByRole('radio', { name: '过门候选（gated）' })).not.toBeInTheDocument())
    expect(screen.getByRole('radio', { name: '观众认可' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    expect(mockedStartRun.mock.calls[0]![0].ranking?.strategies).toEqual([
      { type: 'llm_rank', input_domain: 'pool' },
    ])
  })

  it('起跑：加权融合缺省表自动填充（双腿 sf0.9/llm0.1）并随载荷发出', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261226-110000-wf01' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    // 融合卡随 ≥2 策略显形；切加权融合 → 权重输入按缺省表自动回填
    expect(await screen.findByText('融合策略')).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('radio', { name: '加权融合' }))
    expect(await screen.findByRole('spinbutton', { name: '相关性估计权重' })).toBeInTheDocument()
    expect(screen.getByRole('spinbutton', { name: 'LLM排序权重' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    const payload = mockedStartRun.mock.calls[0]![0]
    expect(payload.ranking?.fusion).toEqual({
      type: 'weighted',
      weights: { relevance_est: 0.9, llm_rank: 0.1 },
    })
  })

  it('起跑：三腿加权缺省表 sf0.8/0.1/0.1（勾选 Rerank重排 后重填）', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261226-110000-wf02' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    fireEvent.click(await screen.findByRole('radio', { name: '加权融合' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'Rerank重排' }))
    // 策略集变化 → 缺省表重填为三腿口径（Rerank 权重输入随 rerank 勾选显形）
    await waitFor(() =>
      expect(screen.getByRole('spinbutton', { name: 'Rerank排序权重' })).toBeInTheDocument())
    expect(screen.getByRole('spinbutton', { name: '相关性估计权重' })).toBeInTheDocument()
    expect(screen.getByRole('spinbutton', { name: 'LLM排序权重' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    const payload = mockedStartRun.mock.calls[0]![0]
    expect(payload.ranking?.fusion).toEqual({
      type: 'weighted',
      weights: { relevance_est: 0.8, llm_rank: 0.1, rerank_model: 0.1 },
    })
    expect(payload.ranking?.strategies).toEqual([
      { type: 'relevance_est' },
      { type: 'llm_rank' },
      { type: 'rerank_model' },
    ])
  })

  it('融合策略缺省 RRF 不进载荷；单策略时融合卡隐藏', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261226-110000-wf03' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    expect(await screen.findByText('融合策略')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'RRF（缺省）' })).toBeEnabled()
    // 单策略 → 融合卡离场（无可融合对象）
    fireEvent.click(screen.getByRole('checkbox', { name: 'LLM排序' }))
    await waitFor(() => expect(screen.queryByText('融合策略')).not.toBeInTheDocument())
    fireEvent.click(screen.getByRole('checkbox', { name: 'LLM排序' }))
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    expect(mockedStartRun.mock.calls[0]![0].ranking?.fusion).toBeUndefined()
  })

  it('起跑：取消相关性估计 → 加权融合选项离场、选择回落 RRF（交叉校验四）', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261226-110000-wf04' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    fireEvent.click(await screen.findByRole('radio', { name: '加权融合' }))
    // 取消相关性估计 → weighted 选项不再渲染，选择被联动回落 rrf
    fireEvent.click(screen.getByRole('checkbox', { name: '相关性估计' }))
    await waitFor(() =>
      expect(screen.queryByRole('radio', { name: '加权融合' })).not.toBeInTheDocument())
    fireEvent.click(screen.getByRole('checkbox', { name: '相关性估计' }))
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    expect(mockedStartRun.mock.calls[0]![0].ranking?.fusion).toBeUndefined()
  })

  it('起跑：策略参数按策略分卡展示（LLM排序参数 / 相关性估计参数标题）', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261226-110000-wf05' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    expect(await screen.findByText('LLM排序参数')).toBeInTheDocument()
    expect(screen.getByText(/相关性估计参数/)).toBeInTheDocument()
    // 取消 llm_rank → 其参数卡离场；评分链参数随挂载/评分消费仍在
    fireEvent.click(screen.getByRole('checkbox', { name: 'LLM排序' }))
    await waitFor(() => expect(screen.queryByText('LLM排序参数')).not.toBeInTheDocument())
    expect(screen.getByText(/相关性估计参数/)).toBeInTheDocument()
  })

  it('排序面板自上而下：排序策略 → 融合策略 → 保留策略（其余参数卡随后）', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261226-110000-wf06' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    const fusion = await screen.findByText('融合策略')
    const retention = screen.getByText('保留策略')
    const llmCard = screen.getByText('LLM排序参数')
    // DOM 序：融合卡紧随排序策略复选、保留策略次之、策略参数卡随后
    expect(fusion.compareDocumentPosition(retention) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(retention.compareDocumentPosition(llmCard) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('排序策略：勾选召回序直通 → 切直通模式（清空其他、参数卡离场、提示行在场）；取消恢复原组合', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261228-120000-ro01' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    expect(await screen.findByText('LLM排序参数')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox', { name: '召回序直通' }))
    // 直通模式：其余策略随互斥联动取消勾选，LLM 参数卡离场，提示行在场
    await waitFor(() => expect(screen.queryByText('LLM排序参数')).not.toBeInTheDocument())
    expect((screen.getByRole('checkbox', { name: '相关性估计' }) as HTMLInputElement).checked).toBe(false)
    expect((screen.getByRole('checkbox', { name: 'LLM排序' }) as HTMLInputElement).checked).toBe(false)
    expect((screen.getByRole('checkbox', { name: '召回序直通' }) as HTMLInputElement).checked).toBe(true)
    expect(screen.getByText(/直通模式：零排序调用/)).toBeInTheDocument()
    // 取消直通 → 恢复上一非直通组合（质量档缺省），提示行离场
    fireEvent.click(screen.getByRole('checkbox', { name: '召回序直通' }))
    await waitFor(() => expect(screen.queryByText(/直通模式：零排序调用/)).not.toBeInTheDocument())
    expect((screen.getByRole('checkbox', { name: '相关性估计' }) as HTMLInputElement).checked).toBe(true)
    expect((screen.getByRole('checkbox', { name: 'LLM排序' }) as HTMLInputElement).checked).toBe(true)
  })

  it('起跑：直通模式载荷 → ranking.strategies 恰为 recall_order 单腿、retention 回全局', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261228-120000-ro02' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    fireEvent.click(await screen.findByRole('checkbox', { name: '召回序直通' }))
    await waitFor(() => expect(screen.getByText(/直通模式：零排序调用/)).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    expect(mockedStartRun).toHaveBeenCalledWith(expect.objectContaining({
      ranking: expect.objectContaining({
        strategies: [{ type: 'recall_order' }],
        retention: 'global',
      }),
    }))
  })

  it('起跑：评分臂组填批大小与三腿权重 → 载荷 scorer 组余两键、不含 scorer 臂值键（v5 恒走）', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261216-090000-sc01' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    // 展开评分与排序面板：批大小 10、三腿权重 0.4/0.3/0.3。评分臂单选已
    // 退役（Phase 5 v5 恒走）——「评分臂」Radio 不再渲染
    expandConfigPanel('排序配置')
    expect(screen.queryByRole('radio', { name: 'v5 多维评分腿' })).not.toBeInTheDocument()
    fireEvent.change(await screen.findByRole('spinbutton', { name: '相关性批大小' }), {
      target: { value: '10' },
    })
    fireEvent.change(screen.getByRole('spinbutton', { name: '评分臂证据权重 a' }), {
      target: { value: '0.4' },
    })
    fireEvent.change(screen.getByRole('spinbutton', { name: '评分臂证据权重 b' }), {
      target: { value: '0.3' },
    })
    fireEvent.change(screen.getByRole('spinbutton', { name: '评分臂证据权重 c' }), {
      target: { value: '0.3' },
    })
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    // 严格深比较：scorer 组仅批大小 + 三腿权重拼串（未填分组不携带由
    // 「三面板展开不填」用例覆盖）
    expect(mockedStartRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'all' },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      input_modality: 'plot_dialogue',
      target_scopes: ['content'],
      dataset_root: '/cache/MovieTags',
      recall: { strategies: [{ type: 'vector_global' }, { type: 'llm_global' }] },
      ranking: { strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }], retention: 'global' },
      scorer: {
        relevance_batch: 10,
        scorer_evi_weights: '0.4,0.3,0.3',
      },
    })
    // 显式钉死：scorer 组不含 scorer 臂值键（Phase 5 退役——请求带该键
    // 在 API 层 422）
    expect(mockedStartRun.mock.calls[0]![0].scorer).not.toHaveProperty('scorer')
  })

  it('起跑：策略清单恒发（面板收起亦可），confidence 未填不进载荷', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    // v2 策略清单/retention 由 forceRender 常驻注册——面板收起仍随载荷；
    // confidence 未触碰（undefined）不进载荷，服务端回落 D1 缺省 false
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    expect(mockedStartRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'all' },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      input_modality: 'plot_dialogue',
      target_scopes: ['content'],
      dataset_root: '/cache/MovieTags',
      recall: { strategies: [{ type: 'vector_global' }, { type: 'llm_global' }] },
      ranking: { strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }], retention: 'global' },
    })
  })

  it('起跑：置信度开关打开 → 载荷 confidence.enabled 为 true', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('置信度计算配置')
    fireEvent.click(await screen.findByRole('switch', { name: '启用置信度计算' }))
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    expect(mockedStartRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'all' },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      input_modality: 'plot_dialogue',
      target_scopes: ['content'],
      dataset_root: '/cache/MovieTags',
      recall: { strategies: [{ type: 'vector_global' }, { type: 'llm_global' }] },
      ranking: { strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }], retention: 'global' },
      confidence: { enabled: true },
    })
  })

      it('起跑：Sf 权重三项拼串进载荷（0.1 / 0.6 / 0.3 → "0.1,0.6,0.3"）', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    fireEvent.change(await screen.findByRole('spinbutton', { name: 'Sf 权重 a' }), {
      target: { value: '0.1' },
    })
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Sf 权重 b' }), {
      target: { value: '0.6' },
    })
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Sf 权重 c' }), {
      target: { value: '0.3' },
    })
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    expect(mockedStartRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'all' },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      input_modality: 'plot_dialogue',
      target_scopes: ['content'],
      dataset_root: '/cache/MovieTags',
      ranking: {
        strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }],
        retention: 'global',
        sf_weights: '0.1,0.6,0.3',
      },
      recall: { strategies: [{ type: 'vector_global' }, { type: 'llm_global' }] },
    })
  })

  it('权重残填被拦：只填 a 不填 b/c → 表单校验错误、不发请求', async () => {
    mockIdleApis()
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    expandConfigPanel('排序配置')
    fireEvent.change(await screen.findByRole('spinbutton', { name: 'Sf 权重 a' }), {
      target: { value: '0.1' },
    })
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    // 「全填或全空」校验拦下：错误文案在权重行显示，startRun 未被调用
    expect(await screen.findByText('权重需三项全填或全空')).toBeInTheDocument()
    expect(mockedStartRun).not.toHaveBeenCalled()
  })

  it('defaults 拉取失败：角标降级「默认值以服务端为准」，表单不阻塞可起跑', async () => {
    mockIdleApis()
    mockedGetConfigDefaults.mockRejectedValue(new ApiError(500, '后端不可用'))
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    openNewEvalDrawer()

    expandConfigPanel('召回配置')
    // 角标降级为占位文案（不抛错、不阻塞表单）
    expect((await screen.findAllByText('默认值以服务端为准')).length).toBeGreaterThan(0)

    // 表单照常可用：选片 + 起跑成功
    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))
    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
  })

  // ---------- 打标粒度（scope-unification 2026-12 Task 8） ----------

  it('新建评测表单显示打标粒度且默认仅内容级（全片勾选，场景/角色未选）', async () => {
    mockIdleApis()
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    openNewEvalDrawer()

    // 三选项就位（复用 TAG_TARGET_SCOPE_OPTIONS 词表：全片/场景/角色），
    // 默认仅内容级勾选（拍板 3-2）
    expect(await screen.findByRole('checkbox', { name: '全片' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '场景' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: '角色' })).not.toBeChecked()
  })

  it('起跑载荷携带 target_scopes：默认仅内容级恒发；勾选场景随载荷（表单值直通顶层键）', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    // 本用例只断言载荷：受理后的立即首拉给终态，轮询即止
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    // 严格深比较（沿既有整载荷 toEqual 先例）：表单默认 ['content'] 恒发
    // （拍板 3-2），与 input_modality 同为顶层键
    expect(mockedStartRun).toHaveBeenCalledWith({
      dataset: 'genome-scores',
      movies: { mode: 'all' },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      dataset_root: '/cache/MovieTags',
      input_modality: 'plot_dialogue',
      target_scopes: ['content'],
      // v2 策略化：策略清单恒发（质量档缺省显式化，拍板 9）；retention
      // initialValue 恒发；Top-K 未填不携带
      recall: { strategies: [{ type: 'vector_global' }, { type: 'llm_global' }] },
      ranking: { strategies: [{ type: 'relevance_est' }, { type: 'llm_rank' }], retention: 'global' },
    })

    // 第二跑：勾选「场景」→ 多选值随载荷（防顶层键被硬编码；Modal 不销毁
    // 内容，表单既有值跨开关保留，数据集/路径无需重填）。锚定全名取抽屉
    // 提交钮（防活跃卡「起跑配置」折叠头宽匹配误中）
    openNewEvalDrawer()
    fireEvent.click(await screen.findByRole('checkbox', { name: '场景' }))
    fireEvent.click(screen.getByRole('button', { name: /^起\s*跑$/ }))
    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(2))
    expect(mockedStartRun.mock.calls[1]![0].target_scopes).toEqual(['content', 'scene'])
  })

  // ---------- 打标策略（closed-direct-select 2026-12 Task 6） ----------

          it('数据集下拉 option 带粒度标识：场景级数据集标「场景级」、内容级标「内容级」、角色级标「角色级」', async () => {
    mockIdleApis()
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    openNewEvalDrawer()
    fireEvent.mouseDown(await screen.findByRole('combobox', { name: '数据集' }))

    // content option：id + 内容级标识（不含场景级/角色级）
    const contentOption = await screen.findByTitle('genome-scores')
    expect(contentOption).toHaveTextContent('内容级')
    expect(contentOption).not.toHaveTextContent('场景级')
    expect(contentOption).not.toHaveTextContent('角色级')
    // scene option：id + 场景级标识（不含内容级）
    const sceneOption = await screen.findByTitle('movie-scenes-88')
    expect(sceneOption).toHaveTextContent('场景级')
    expect(sceneOption).not.toHaveTextContent('内容级')
    // character option（character-closed-eval Task 7）：id + 角色级标识
    const characterOption = await screen.findByTitle('movie-characters-96')
    expect(characterOption).toHaveTextContent('角色级')
    expect(characterOption).not.toHaveTextContent('内容级')
    expect(characterOption).not.toHaveTextContent('场景级')
  })

  it('选中场景级数据集 → 粒度锁定为场景级（选项禁用+场景数提示），切回内容级恢复默认多选', async () => {
    mockIdleApis()
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    // 选场景级数据集 → 粒度自动锁定 ['scene']：仅场景勾选、三选项全禁用
    await selectDataset('movie-scenes-88')
    const sceneBox = screen.getByRole('checkbox', { name: '场景' })
    await waitFor(() => expect(sceneBox).toBeChecked())
    expect(sceneBox).toBeDisabled()
    const contentBox = screen.getByRole('checkbox', { name: '全片' })
    expect(contentBox).not.toBeChecked()
    expect(contentBox).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: '角色' })).toBeDisabled()
    // 提示：场景总数（n_scenes）上屏
    expect(await screen.findByText('该数据集包含 412 个参与评测场景')).toBeInTheDocument()

    // 切回内容级数据集 → 恢复默认多选：全片勾选、选项可用、提示消失
    // （抽屉全程不关——Modal 关闭态冻结表单内容更新，与被测行为无关）
    await selectDataset('genome-scores')
    const restoredContent = screen.getByRole('checkbox', { name: '全片' })
    await waitFor(() => expect(restoredContent).toBeChecked())
    expect(restoredContent).toBeEnabled()
    await waitFor(() =>
      expect(screen.getByRole('checkbox', { name: '场景' })).toBeEnabled())
    expect(screen.getByRole('checkbox', { name: '场景' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: '角色' })).toBeEnabled()
    await waitFor(() =>
      expect(screen.queryByText(/该数据集包含/)).not.toBeInTheDocument())
  })

  it('选中角色级数据集 → 粒度锁定为角色级（选项禁用+角色数提示），切回内容级恢复默认多选', async () => {
    mockIdleApis()
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    // 选角色级数据集 → 粒度自动锁定 ['character']：仅角色勾选、三选项全禁用
    await selectDataset('movie-characters-96')
    const characterBox = screen.getByRole('checkbox', { name: '角色' })
    await waitFor(() => expect(characterBox).toBeChecked())
    expect(characterBox).toBeDisabled()
    const contentBox = screen.getByRole('checkbox', { name: '全片' })
    expect(contentBox).not.toBeChecked()
    expect(contentBox).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: '场景' })).toBeDisabled()
    // 提示：角色总数（n_characters）上屏
    expect(await screen.findByText('该数据集包含 96 个参与评测角色')).toBeInTheDocument()

    // 切回内容级数据集 → 恢复默认多选：全片勾选、选项可用、提示消失
    // （抽屉全程不关——Modal 关闭态冻结表单内容更新，与被测行为无关）
    await selectDataset('genome-scores')
    const restoredContent = screen.getByRole('checkbox', { name: '全片' })
    await waitFor(() => expect(restoredContent).toBeChecked())
    expect(restoredContent).toBeEnabled()
    await waitFor(() =>
      expect(screen.getByRole('checkbox', { name: '场景' })).toBeEnabled())
    expect(screen.getByRole('checkbox', { name: '场景' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: '角色' })).toBeEnabled()
    expect(screen.getByRole('checkbox', { name: '角色' })).not.toBeChecked()
    await waitFor(() =>
      expect(screen.queryByText(/该数据集包含/)).not.toBeInTheDocument())
  })

  it('选中场景级数据集直接起跑：锁定值随载荷 target_scopes=["scene"]（非仅显示态）', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261219-140000-sc01' })
    // 本用例只断言载荷：受理后的立即首拉给终态，轮询即止
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    // 选场景级数据集，不动粒度直接起跑——锁定的是表单值（非仅显示态）
    await selectDataset('movie-scenes-88')
    await screen.findByText('该数据集包含 412 个参与评测场景')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /^起\s*跑$/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    expect(mockedStartRun.mock.calls[0]![0].target_scopes).toEqual(['scene'])
  })

  it('历史表 Segmented 粒度拆表：默认内容级表挂内容指标列，切场景级表挂场景指标列（零跨列暂无）', async () => {
    mockIdleApis()
    mockedListRuns.mockResolvedValue([SCENE_RUN_SUMMARY, ...RUNS_HISTORY])
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    // 默认内容级段位：内容指标列就位、场景列不在场、场景行不出现
    // （断言锚定表头 thead——rc-table 的隐藏测量行会复制列标题，宽匹配双命中）
    const head = within(
      screen.getByText('2026-11-19 10:00:00').closest('table')!.querySelector('thead')!,
    )
    expect(head.getByText('P@10(θ0.2)')).toBeInTheDocument()
    expect(head.queryByText('P@2(θ0.8)')).not.toBeInTheDocument()
    expect(head.queryByText('评测粒度')).not.toBeInTheDocument() // 拆表后粒度列退役
    expect(screen.queryByText('2026-12-19 14:00:00')).not.toBeInTheDocument()
    expect(screen.getByText('2026-11-19 10:00:00').closest('tr')!).toHaveTextContent('0.52')

    // 切场景级段位：场景指标列就位、内容列离场、内容行不出现；
    // 场景行四指标上屏（粒度二形不混排 → 每表零跨列暂无）
    fireEvent.click(screen.getByText('场景级 1'))
    const sceneHead = within(
      screen.getByText('2026-12-19 14:00:00').closest('table')!.querySelector('thead')!,
    )
    expect(sceneHead.getByText('P@2(θ0.8)')).toBeInTheDocument()
    expect(sceneHead.getByText('R@2(θ0.8)')).toBeInTheDocument()
    expect(sceneHead.getByText('nDCG@2')).toBeInTheDocument()
    expect(sceneHead.getByText('HitRate@2')).toBeInTheDocument()
    expect(sceneHead.queryByText('P@10(θ0.2)')).not.toBeInTheDocument()
    expect(screen.queryByText('2026-11-19 10:00:00')).not.toBeInTheDocument()
    const sceneRow = screen.getByText('2026-12-19 14:00:00').closest('tr')!
    expect(sceneRow).toHaveTextContent('0.35')  // P@2
    expect(sceneRow).toHaveTextContent('0.28')  // R@2
    expect(sceneRow).toHaveTextContent('0.41')  // nDCG@2
    expect(sceneRow).toHaveTextContent('0.55')  // HitRate@2
  })

  it('历史表 Segmented 三段位：角色行只进角色 tab（内容/场景行不同表），徽标计数三段', async () => {
    mockIdleApis()
    mockedListRuns.mockResolvedValue([
      CHARACTER_RUN_SUMMARY,
      SCENE_RUN_SUMMARY,
      ...RUNS_HISTORY,
    ])
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    // 默认内容级段位：徽标三段计数（老 run 无 evaluation_scope 归内容级）；
    // 内容指标列就位、挂载指标列（场景/角色同款）不在场，场景行与角色行
    // 都不出现（断言锚定表头 thead——rc-table 隐藏测量行会复制列标题）
    expect(screen.getByText('内容级 3')).toBeInTheDocument()
    expect(screen.getByText('场景级 1')).toBeInTheDocument()
    expect(screen.getByText('角色级 1')).toBeInTheDocument()
    const head = within(
      screen.getByText('2026-11-19 10:00:00').closest('table')!.querySelector('thead')!,
    )
    expect(head.getByText('P@10(θ0.2)')).toBeInTheDocument()
    expect(head.queryByText('P@2(θ0.8)')).not.toBeInTheDocument()
    expect(screen.queryByText('2026-12-19 14:00:00')).not.toBeInTheDocument()
    expect(screen.queryByText('2026-12-20 09:30:00')).not.toBeInTheDocument()

    // 切角色级段位：挂载四指标列就位（列组与场景表同定义）、内容列离场、
    // 内容行与场景行不同表；角色行四指标上屏
    fireEvent.click(screen.getByText('角色级 1'))
    const characterHead = within(
      screen.getByText('2026-12-20 09:30:00').closest('table')!.querySelector('thead')!,
    )
    expect(characterHead.getByText('P@2(θ0.8)')).toBeInTheDocument()
    expect(characterHead.getByText('R@2(θ0.8)')).toBeInTheDocument()
    expect(characterHead.getByText('nDCG@2')).toBeInTheDocument()
    expect(characterHead.getByText('HitRate@2')).toBeInTheDocument()
    expect(characterHead.queryByText('P@10(θ0.2)')).not.toBeInTheDocument()
    expect(screen.queryByText('2026-11-19 10:00:00')).not.toBeInTheDocument()
    expect(screen.queryByText('2026-12-19 14:00:00')).not.toBeInTheDocument()
    const characterRow = screen.getByText('2026-12-20 09:30:00').closest('tr')!
    expect(characterRow).toHaveTextContent('0.63')  // P@2
    expect(characterRow).toHaveTextContent('0.57')  // R@2
    expect(characterRow).toHaveTextContent('0.66')  // nDCG@2
    expect(characterRow).toHaveTextContent('0.71')  // HitRate@2
  })

  it('场景级段位空状态：Empty 占位与引导文案', async () => {
    mockIdleApis()  // 夹具历史三行全内容级 → 场景段位空
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    fireEvent.click(screen.getByText('场景级 0'))
    expect(await screen.findByText('暂无场景级评测——起跑时选择场景级数据集即产生场景级评测')).toBeInTheDocument()
  })

  it('角色级段位空状态：Empty 占位与引导文案', async () => {
    mockIdleApis()  // 夹具历史三行全内容级 → 角色段位空
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    fireEvent.click(screen.getByText('角色级 0'))
    expect(await screen.findByText('暂无角色级评测——起跑时选择角色级数据集即产生角色级评测')).toBeInTheDocument()
  })

  it('直选标签仍在内容 tab 状态列：三段位拆表不挪直选行、不打乱三向分组', async () => {
    mockIdleApis()
    mockedListRuns.mockResolvedValue([
      { ...RUNS_HISTORY[0], run_id: 'run-direct', strategy: 'direct' },
      CHARACTER_RUN_SUMMARY,
    ])
    render(<ClosedEval />)
    await screen.findAllByText('2026-11-19 10:00:00')
    // 直选 run 无 evaluation_scope → 归内容级 tab（默认段位）：状态列挂
    // 「直选」标签——拆表不改状态列渲染，标签不随直选行落进其他段位
    const directRow = document.querySelector<HTMLElement>('tr[data-row-key="run-direct"]')!
    expect(within(directRow).getByText('直选')).toBeInTheDocument()
    // 三向分组计数：直选行计入内容级、角色行计入角色级
    expect(screen.getByText('内容级 1')).toBeInTheDocument()
    expect(screen.getByText('场景级 0')).toBeInTheDocument()
    expect(screen.getByText('角色级 1')).toBeInTheDocument()
  })

  it('running 行存在时起跑不再禁用（并发多 run 由后端 cap 把关）：409 detail 经既有错误提示透出', async () => {
    mockActiveRunApis()
    mockedGetDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
    render(<ClosedEval />)

    // 挂载从历史发现 running 行 → getRun 接管轮询（既有语义保留）
    await waitFor(() => expect(mockedGetRun).toHaveBeenCalledWith('run-20261120-120000-xy90'))
    // 进行中卡片：进度文本与取消按钮
    expect(await screen.findByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /取\s*消/ })).toBeInTheDocument()
    // 打开新建评测抽屉：起跑不再禁用（全形态合计 cap 由后端 409 把关），
    // 前端互斥提示文案退役
    openNewEvalDrawer()
    // 锚定全名：进行中卡摘要折叠头（ui-batch 2026-12-16）也是含「起跑」的
    // button，宽匹配会一起命中——只取抽屉提交钮「起跑」
    const startButton = await screen.findByRole('button', { name: /^起\s*跑$/ })
    expect(startButton).not.toBeDisabled()
    expect(screen.queryByText(/已有进行中的评测 run/)).not.toBeInTheDocument()
    // 服务端 cap 拒绝（409）→ 后端 detail（上限 N + 活跃 ids）经既有错误
    // 提示透出，不新增进行中卡；按钮保持可重试
    mockedStartRun.mockRejectedValue(
      new ApiError(409, '并发评测 run 已达上限 4（全形态合计）：run-20261120-120000-xy90'))
    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(startButton)
    expect(
      await screen.findByText(/并发评测 run 已达上限 4（全形态合计）/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^起\s*跑$/ })).not.toBeDisabled()
  })

  it('取消：点击后调用 cancelRun(run_id) 并提示受理', async () => {
    mockActiveRunApis()
    mockedCancelRun.mockResolvedValue({ ok: true })
    render(<ClosedEval />)
    expect(await screen.findByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /取\s*消/ }))

    await waitFor(() =>
      expect(mockedCancelRun).toHaveBeenCalledWith('run-20261120-120000-xy90'),
    )
    expect(await screen.findByText(/已请求取消/)).toBeInTheDocument()
  })

  // ---------- 多进行中 run（eval-concurrent-runs 2026-12-14） ----------

  it('多进行中卡：历史两行 running → 两张卡各自渲染（标题/进度/两按钮按 run 喂数，配置摘要各卡拉取）', async () => {
    mockTwoActiveRunApis()
    render(<ClosedEval />)

    // 两张卡各自出现（旧单 activeRun 形态下第二行 running 会被丢弃）
    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
    expect(screen.getByText('进行中：run-b')).toBeInTheDocument()
    // 进度文案按卡喂数（夹具 done/failed 互异）
    expect(screen.getByText('已完成 3 / 30，失败 0')).toBeInTheDocument()
    expect(screen.getByText('已完成 5 / 30，失败 1')).toBeInTheDocument()
    // 每卡各自的「查看进度明细」与「取消」按钮
    expect(screen.getAllByRole('button', { name: /查看进度明细/ })).toHaveLength(2)
    expect(screen.getAllByRole('button', { name: /取\s*消/ })).toHaveLength(2)
    // 各卡配置摘要按各自 run_id 取数
    await waitFor(() => {
      expect(mockedGetRunConfig).toHaveBeenCalledWith('run-a')
      expect(mockedGetRunConfig).toHaveBeenCalledWith('run-b')
    })
  })

  it('挂载采纳多个 running 行（filter）：两卡出现且双双进入轮询', async () => {
    mockTwoActiveRunApis()
    render(<ClosedEval />)

    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
    expect(screen.getByText('进行中：run-b')).toBeInTheDocument()
    // 采纳 = 两个 run 都接管轮询（Review Focus 4：页面刷新不丢其余活跃卡）
    await waitFor(() => {
      expect(mockedGetRun).toHaveBeenCalledWith('run-a')
      expect(mockedGetRun).toHaveBeenCalledWith('run-b')
    })
  })

  it('每卡独立取消：点第二张卡的「取消」→ cancelRun 以该卡 run_id 调用', async () => {
    mockTwoActiveRunApis()
    mockedCancelRun.mockResolvedValue({ ok: true })
    render(<ClosedEval />)
    expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()

    const cardB = screen.getByText('进行中：run-b').closest('section')!
    fireEvent.click(within(cardB).getByRole('button', { name: /取\s*消/ }))

    // 只调了 run-b（不是首卡 run-a）；toast 断言用 findAllByText 容前序残留
    await waitFor(() => expect(mockedCancelRun).toHaveBeenCalledTimes(1))
    expect(mockedCancelRun).toHaveBeenCalledWith('run-b')
    expect((await screen.findAllByText(/已请求取消/)).length).toBeGreaterThan(0)
  })

  it('终态自动开报告仅限当前 live 视图 run（D7=A）：非 live 的 run-b 终态不开报告', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockTwoActiveRunApis()
      mockedGetReport.mockResolvedValue(REPORT)
      render(<ClosedEval />)
      expect(await screen.findByText('进行中：run-a')).toBeInTheDocument()
      expect(screen.getByText('进行中：run-b')).toBeInTheDocument()

      // 点 run-a 卡的「查看进度明细」→ 共享 live 视图切到 run-a（run-b 不在）
      const cardA = screen.getByText('进行中：run-a').closest('section')!
      fireEvent.click(within(cardA).getByRole('button', { name: /查看进度明细/ }))
      expect(screen.getByTestId('live-detail')).toBeInTheDocument()
      expect(lastTableProps().runId).toBe('run-a')

      // 两 run 同拍到终态：单定时器 tick 逐 run 拉取、双双收束
      mockedGetRun.mockImplementation((id: string) =>
        Promise.resolve(id === 'run-a' ? SUCCEEDED_STATUS_A : SUCCEEDED_STATUS_B))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })

      // 报告区只出现 run-a 的报告；run-b 的终态不开报告（报告不被覆盖）
      expect(await screen.findByText(/评测报告：run-a/)).toBeInTheDocument()
      expect(screen.queryByText(/评测报告：run-b/)).not.toBeInTheDocument()
      expect(mockedGetReport).toHaveBeenCalledTimes(1)
      expect(mockedGetReport).toHaveBeenCalledWith('run-a')
      // 两张进行中卡均收（终态双双移除），live 视图被报告替换
      expect(screen.queryByText(/进行中：run-a/)).not.toBeInTheDocument()
      expect(screen.queryByText(/进行中：run-b/)).not.toBeInTheDocument()
      expect(screen.queryByTestId('live-detail')).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('轮询推进 running→succeeded：终态清定时器、刷新历史、起跑恢复可用', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockIdleApis()
      mockedStartRun.mockResolvedValue({ run_id: RUNNING_STATUS.run_id })
      mockedGetRun.mockResolvedValueOnce(RUNNING_STATUS).mockResolvedValue(SUCCEEDED_STATUS)
      render(<ClosedEval />)
      await screen.findByText('2026-11-19 10:00:00')

      await selectDataset('genome-scores')
      await fillStartPaths()
      fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

      // 受理后立即首拉（running）→ 进行中卡片
      await waitFor(() => expect(mockedGetRun).toHaveBeenCalledTimes(1))
      expect(await screen.findByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()

      // 2s tick → succeeded 终态：卡片收起、历史刷新（挂载+终态两次）、起跑恢复
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      expect(mockedGetRun).toHaveBeenCalledTimes(2)
      expect(screen.queryByText(/已完成\s*8\s*\/\s*30/)).not.toBeInTheDocument()
      expect(mockedListRuns).toHaveBeenCalledTimes(2)
      openNewEvalDrawer()
      expect(await screen.findByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()

      // 终态后定时器已清：继续推进不产生新轮询
      await act(async () => {
        await vi.advanceTimersByTimeAsync(4000)
      })
      expect(mockedGetRun).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('轮询收到 failed 终态（worker 兜底第五终态）：停止轮询、渲染「已失败」、起跑恢复', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockIdleApis()
      mockedStartRun.mockResolvedValue({ run_id: RUNNING_STATUS.run_id })
      mockedGetRun.mockResolvedValueOnce(RUNNING_STATUS).mockResolvedValue(FAILED_STATUS)
      render(<ClosedEval />)
      await screen.findByText('2026-11-19 10:00:00')

      await selectDataset('genome-scores')
      await fillStartPaths()
      fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

      // 受理后立即首拉（running）→ 进行中卡片
      await waitFor(() => expect(mockedGetRun).toHaveBeenCalledTimes(1))
      expect(await screen.findByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()

      // 终态刷新的历史补一行 failed 摘要（挂载那次已消费默认桩，Once 供终态刷新）
      mockedListRuns.mockResolvedValueOnce([...RUNS_HISTORY, FAILED_SUMMARY])

      // 2s tick → failed 终态：卡片收起、起跑恢复
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      expect(mockedGetRun).toHaveBeenCalledTimes(2)
      expect(screen.queryByText(/已完成\s*8\s*\/\s*30/)).not.toBeInTheDocument()
      openNewEvalDrawer()
      expect(await screen.findByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()

      // 历史表渲染终态行（T9：状态列退役，按 data-row-key 定位失败行）
      const failedRow = document.querySelector<HTMLElement>(
        'tr[data-row-key="run-20261120-120000-xy90"]')!
      expect(failedRow).toBeTruthy()
      expect(failedRow).toHaveTextContent('14/30')

      // 终态后定时器已清：继续推进不产生新轮询
      await act(async () => {
        await vi.advanceTimersByTimeAsync(4000)
      })
      expect(mockedGetRun).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('卸载清除轮询定时器：不再产生 getRun 请求', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockActiveRunApis()
      const { unmount } = render(<ClosedEval />)
      await waitFor(() => expect(mockedGetRun).toHaveBeenCalledTimes(1)) // 立即首拉
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      expect(mockedGetRun).toHaveBeenCalledTimes(2) // 轮询在跑

      unmount()
      await act(async () => {
        await vi.advanceTimersByTimeAsync(6000)
      })
      expect(mockedGetRun).toHaveBeenCalledTimes(2) // 卸载后不再轮询
    } finally {
      vi.useRealTimers()
    }
  })

  it('行点击取报告：终态落盘非原子的 404 窗口优雅提示，不崩页面', async () => {
    mockIdleApis()
    mockedGetReport.mockRejectedValue(new ApiError(404, '报告不存在或尚未生成'))
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    fireEvent.click(screen.getByText('2026-11-19 10:00:00'))

    expect(await screen.findByText('报告生成中，稍后重试')).toBeInTheDocument()
    // 页面未被卸载：其余历史行仍在
    expect(screen.getByText('2026-11-18 09:00:00')).toBeInTheDocument()
    expect(mockedGetReport).toHaveBeenCalledWith('run-20261119-100000-ab12')
  })

  it('行点击取报告成功：渲染报告视图（Task 9 组件）——note 与下载链接就位', async () => {
    mockIdleApis()
    mockedGetReport.mockResolvedValue(REPORT)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    fireEvent.click(screen.getByText('2026-11-19 10:00:00'))

    expect(await screen.findByText(/评测报告：run-20261119-100000-ab12/)).toBeInTheDocument()
    // 银标准 note 原文与产物下载链接在「异常与产物」页签
    fireEvent.click(screen.getByRole('tab', { name: /异常与产物/ }))
    expect(
      await screen.findByText('genome relevance 是模型输出非人工标注'),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'metrics.csv' })).toHaveAttribute(
      'href',
      '/api/v1/eval/closed/runs/run-20261119-100000-ab12/files/metrics.csv',
    )
    expect(mockedGetReport).toHaveBeenCalledWith('run-20261119-100000-ab12')
  })

  it('起跑失败（409 双发竞态）：透出后端 detail，不进入进行中卡片', async () => {
    mockIdleApis()
    mockedStartRun.mockRejectedValue(new ApiError(409, '已有活跃 run：run-other'))
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    expect(await screen.findByText('已有活跃 run：run-other')).toBeInTheDocument()
    expect(screen.queryByText(/已完成\s*\d+\s*\/\s*\d+/)).not.toBeInTheDocument()
    // 起跑按钮仍可用（可重试）
    expect(screen.getByRole('button', { name: /起\s*跑/ })).not.toBeDisabled()
  })

  it('数据集加载失败：渲染错误提示（透出错误文案）', async () => {
    mockedListDatasets.mockRejectedValue(new Error('后端不可用'))
    mockedListRuns.mockResolvedValue([])
    render(<ClosedEval />)
    openNewEvalDrawer()

    expect(await screen.findByText('数据集列表加载失败')).toBeInTheDocument()
    expect(screen.getByText('后端不可用')).toBeInTheDocument()
  })

  it('服务重启后使用服务端返回的默认数据集目录', async () => {
    localStorage.setItem('closed-eval-dataset-root', '/cache/MovieTagsV2')
    mockIdleApis()
    mockedGetDatasetRoot.mockResolvedValue({ root: '/srv/current', is_default: true })
    render(<ClosedEval />)

    expect(await screen.findByText('当前生效：/srv/current')).toBeInTheDocument()
    openRootPopover()
    expect(await screen.findByRole('textbox', { name: '数据集根路径' })).toHaveValue('/srv/current')
  })

  it('应用新目录后刷新数据集列表与生效根', async () => {
    mockIdleApis()
    mockedSetDatasetRoot.mockResolvedValue({ root: '/cache/MovieTagsV2', is_default: false })
    render(<ClosedEval />)
    await screen.findByText(/当前生效：\/cache\/MovieTags/)

    openRootPopover()
    fireEvent.change(await screen.findByRole('textbox', { name: '数据集根路径' }), {
      target: { value: '/cache/MovieTagsV2' },
    })
    fireEvent.click(screen.getByRole('button', { name: /应\s*用/ }))

    await waitFor(() => expect(mockedSetDatasetRoot).toHaveBeenCalledWith('/cache/MovieTagsV2'))
    await waitFor(() => expect(mockedListDatasets).toHaveBeenCalledTimes(2))
    expect(await screen.findByText(/当前生效：\/cache\/MovieTagsV2/)).toBeInTheDocument()
  })

  it('应用数据集根失败：400 detail 经错误提示透出，不崩页面', async () => {
    mockIdleApis()
    mockedSetDatasetRoot.mockRejectedValue(
      new ApiError(400, '数据集根目录不存在或不是目录：/nope'))
    render(<ClosedEval />)
    await screen.findByText(/当前生效：\/cache\/MovieTags/)

    openRootPopover()
    fireEvent.change(await screen.findByRole('textbox', { name: '数据集根路径' }), {
      target: { value: '/nope' },
    })
    fireEvent.click(screen.getByRole('button', { name: /应\s*用/ }))

    expect(await screen.findByText(/不存在或不是目录：\/nope/)).toBeInTheDocument()
    expect(screen.getByText('当前生效：/cache/MovieTags')).toBeInTheDocument()
  })

  // ---------- 进度明细视图（增补 2026-11-27） ----------

  it('running 行点击 → 进度明细视图：横幅（进行中·已完成 X/Y·每 2 秒自动刷新）+ 明细表挂载', async () => {
    // 404 桩只为 RED 阶段兜底（现实现 running 行点击走 openReport）——绿态
    // running 行路由到 openLive，本桩不被消费
    mockedGetReport.mockRejectedValue(new ApiError(404, '报告不存在或尚未生成'))
    mockActiveRunApis()
    render(<ClosedEval />)
    // 挂载从历史发现活跃 run → getRun 接管轮询 → 进行中卡片出数
    await screen.findByText(/已完成\s*8\s*\/\s*30/)

    // 点历史表里的 running 行 → 进入进度明细视图
    fireEvent.click(document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261120-120000-xy90"]')!)
    const liveCard = screen.getByTestId('live-detail')
    expect(within(liveCard).getByTestId('movie-table-stub')).toBeInTheDocument()
    // 横幅：状态/进度取实时快照（activeRun）+ 自动刷新提示
    expect(within(liveCard).getByText(/已完成\s*8\s*\/\s*30/)).toBeInTheDocument()
    expect(within(liveCard).getByText(/每 2 秒自动刷新/)).toBeInTheDocument()
    // 明细表挂载在该 run 上
    expect(lastTableProps().runId).toBe('run-20261120-120000-xy90')
  })

  it('轮询驱动 refreshTick：advance 2s → getRun 再调、明细表末次 props.refreshTick 自增', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockedGetReport.mockRejectedValue(new ApiError(404, '报告不存在或尚未生成'))
      mockActiveRunApis()
      render(<ClosedEval />)
      await screen.findByText(/已完成\s*8\s*\/\s*30/)
      fireEvent.click(document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261120-120000-xy90"]')!)
      expect(screen.getByTestId('live-detail')).toBeInTheDocument()
      // 挂载当拍 refreshTick=0（liveTick 初值），轮询每 tick 自增透传
      expect(lastTableProps().refreshTick).toBe(0)
      const pullsAfterOpen = mockedGetRun.mock.calls.length

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      expect(mockedGetRun.mock.calls.length).toBe(pullsAfterOpen + 1)
      expect(lastTableProps().refreshTick).toBe(1)

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      expect(mockedGetRun.mock.calls.length).toBe(pullsAfterOpen + 2)
      expect(lastTableProps().refreshTick).toBe(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('轮询推进终态 → 末次 bump 入表后报告就绪切报告（live 收起、getReport 调用、报告渲染）', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockActiveRunApis()
      // 首拉 running（挂载接管）→ 下一 tick succeeded（终态）；getReport 用
      // 手动放行的 deferred——真实网络下终态渲染先于报告到达，deferred 复刻
      // 该时序（立即 resolve 会与 closeLive 合并成一拍，观察不到末次拍）
      mockedGetRun.mockResolvedValueOnce(RUNNING_STATUS).mockResolvedValue(SUCCEEDED_STATUS)
      let resolveReport: ((data: ClosedEvalReport) => void) | null = null
      mockedGetReport.mockImplementation(
        () => new Promise<ClosedEvalReport>((resolve) => { resolveReport = resolve }))
      render(<ClosedEval />)
      await screen.findByText(/已完成\s*8\s*\/\s*30/)
      fireEvent.click(document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261120-120000-xy90"]')!)
      expect(screen.getByTestId('live-detail')).toBeInTheDocument()
      expect(lastTableProps().refreshTick).toBe(0)

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      // 终态拍表：末次 bump 送到仍挂载的明细表（终态 raw 全量入表的末次
      // 刷新），报告就绪才卸载
      expect(lastTableProps().refreshTick).toBe(1)
      expect(screen.getByTestId('live-detail')).toBeInTheDocument()
      expect(mockedGetReport).toHaveBeenCalledWith('run-20261120-120000-xy90')

      // 报告就绪 → live 收起、报告视图顶上（closeLive 随 openReport 成功路径）
      await act(async () => { resolveReport!(REPORT) })
      expect(screen.queryByTestId('live-detail')).not.toBeInTheDocument()
      expect(screen.getByText(/评测报告：run-20261120-120000-xy90/)).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('终态切换 404 写序窗口：报告未就绪 → toast + 进度明细保留；报告就绪后行点击切报告', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      mockedListDatasets.mockResolvedValue(DATASETS)
      mockedGetDatasetRoot.mockResolvedValue({ root: '/cache/MovieTags', is_default: true })
      // 挂载历史含活跃 run；终态刷新后该行翻 succeeded（重试的行点击路由需要终态行）
      mockedListRuns.mockResolvedValueOnce([RUNNING_SUMMARY])
        .mockResolvedValue([SUCCEEDED_SUMMARY])
      mockedGetRun.mockResolvedValueOnce(RUNNING_STATUS).mockResolvedValue(SUCCEEDED_STATUS)
      // 第一次取报告落在写序窗口（404）→ 报告落盘后重试（行点击）成功。
      // toast 断言用 getAllByText：antd message 是页面外全局 holder，前序
      // 用例的同文案 toast 3s 真实时长内可能未散场
      mockedGetReport.mockRejectedValueOnce(new ApiError(404, '报告不存在或尚未生成'))
        .mockResolvedValue(REPORT)
      render(<ClosedEval />)
      await screen.findByText(/已完成\s*8\s*\/\s*30/)
      fireEvent.click(document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261120-120000-xy90"]')!)
      expect(screen.getByTestId('live-detail')).toBeInTheDocument()

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      // 404 写序窗口：toast 提示重试，进度明细保留（末次 bump 照常入表）——
      // 不再「live 已关、报告未出、活跃卡已收」三无空窗
      expect((await screen.findAllByText('报告生成中，稍后重试')).length).toBeGreaterThanOrEqual(1)
      expect(screen.getByTestId('live-detail')).toBeInTheDocument()
      expect(lastTableProps().refreshTick).toBe(1)
      expect(screen.queryByText(/评测报告：run-20261120-120000-xy90/)).not.toBeInTheDocument()

      // 报告落盘后（历史已翻终态行）点行重试 → 报告替换明细
      fireEvent.click(document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261120-120000-xy90"]')!)
      await waitFor(() => expect(screen.queryByTestId('live-detail')).not.toBeInTheDocument())
      expect(screen.getByText(/评测报告：run-20261120-120000-xy90/)).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('interrupted 行点击 → 进度明细（横幅「已中断」done/failed 渲染「—」、不轮询：advance 2s 无新 getRun、refreshTick 恒 undefined）', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      // 404 桩只为 RED 阶段兜底——绿态 interrupted 行路由到 openLive，不消费
      mockedGetReport.mockRejectedValue(new ApiError(404, '报告不存在或尚未生成'))
      mockIdleApis()
      // 磁盘 meta 起跑骨架（done 恒 0/failed 恒 0/total 定格——后端 history
      // 现状）：照抄会与明细表真实行数自相矛盾，横幅渲染「—」（I2）
      mockedListRuns.mockResolvedValue([INTERRUPTED_SKELETON_SUMMARY])
      render(<ClosedEval />)
      // T9：状态列退役——等行挂载（data-row-key）而非状态文案
      await waitFor(() =>
        expect(document.querySelector<HTMLElement>(
          'tr[data-row-key="run-20261117-080000-ef56"]')).not.toBeNull())

      fireEvent.click(document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261117-080000-ef56"]')!)
      const liveCard = screen.getByTestId('live-detail')
      // 横幅：已中断 + done/failed「—」（骨架失真值不照抄）、total 照常
      // （无自动刷新提示）
      expect(within(liveCard).getByText(/已中断 · 已完成 — \/ 30，失败 —/)).toBeInTheDocument()
      expect(lastTableProps().runId).toBe('run-20261117-080000-ef56')
      // 无活跃 run → 不轮询：refreshTick 恒 undefined（快照一次性）
      expect(lastTableProps().refreshTick).toBeUndefined()

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      expect(mockedGetRun).not.toHaveBeenCalled()
      expect(lastTableProps().refreshTick).toBeUndefined()
      expect(screen.getByTestId('live-detail')).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('活跃卡「查看进度明细」按钮 → 进度明细视图；报告与明细互斥（明细开着点终态行 → 报告替换）', async () => {
    mockIdleApis()
    // 活跃 run 与终态历史行并存：按钮入口与互斥切换都要用
    mockedListRuns.mockResolvedValue([RUNNING_SUMMARY, ...RUNS_HISTORY])
    mockedGetRun.mockResolvedValue(RUNNING_STATUS)
    mockedGetReport.mockResolvedValue(REPORT)
    render(<ClosedEval />)
    await screen.findByText(/已完成\s*8\s*\/\s*30/)

    // 活跃卡 extra 的「查看进度明细」按钮 → 进度明细视图
    fireEvent.click(screen.getByRole('button', { name: /查看进度明细/ }))
    expect(screen.getByTestId('live-detail')).toBeInTheDocument()
    expect(lastTableProps().runId).toBe('run-20261120-120000-xy90')

    // 明细开着点终态行 → 报告替换明细（互斥）
    fireEvent.click(
      screen.getByText('2026-11-19 10:00:00'))
    await waitFor(() => expect(screen.queryByTestId('live-detail')).not.toBeInTheDocument())
    expect(screen.getByText(/评测报告：run-20261119-100000-ab12/)).toBeInTheDocument()
    expect(mockedGetReport).toHaveBeenCalledWith('run-20261119-100000-ab12')
  })

  // ---------- run 配置摘要（closed-run-config 2026-12 Task 7） ----------

  it('行点击展开报告：getRunConfig 被调用，报告卡片内出现「召回策略」行（v2 策略清单原样、权重串原样）', async () => {
    mockIdleApis()
    mockedGetReport.mockResolvedValue(REPORT)
    mockedGetRunConfig.mockResolvedValue({ config: RUN_CONFIG, input_modality: null, llm_model: 'mock-1' })
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    fireEvent.click(
      screen.getByText('2026-11-19 10:00:00'))
    expect(
      await screen.findByText(/评测报告：run-20261119-100000-ab12/)).toBeInTheDocument()

    // 报告卡片内挂配置摘要：按报告 run_id 取数
    await waitFor(() =>
      expect(mockedGetRunConfig).toHaveBeenCalledWith('run-20261119-100000-ab12'))
    // 摘要折叠默认收起（ui-batch 2026-12-16）：展开后再断言逐键行
    fireEvent.click(screen.getByText('起跑配置'))
    // v2 策略清单键原样透出（T9 起改中文 join 渲染；T8 先钉键存在）
    expect(await screen.findByText('召回策略')).toBeInTheDocument()
    expect(screen.getByText('0.45,0.3,0.25')).toBeInTheDocument()
    // v2 四组小标题就位（scorer 组并入排序配置）
    expect(screen.getByText('基础配置')).toBeInTheDocument()
    expect(screen.getByText('召回配置')).toBeInTheDocument()
    expect(screen.getByText('排序配置')).toBeInTheDocument()
    expect(screen.getByText('置信度配置')).toBeInTheDocument()
  })

  it('进行中卡片渲染 run 配置摘要：activeRun 挂载即拉取（起跑即写盘，无终态门控）', async () => {
    mockActiveRunApis()
    mockedGetRunConfig.mockResolvedValue({ config: RUN_CONFIG, input_modality: null, llm_model: 'mock-1' })
    render(<ClosedEval />)
    await screen.findByText(/已完成\s*8\s*\/\s*30/)

    // 进行中卡片标题下方即挂摘要（不等终态——meta 起跑即写盘）；折叠默认
    // 收起（ui-batch 2026-12-16）：展开后再断言逐键行
    await waitFor(() =>
      expect(mockedGetRunConfig).toHaveBeenCalledWith('run-20261120-120000-xy90'))
    fireEvent.click(screen.getByText('起跑配置'))
    expect(await screen.findByText('召回配置')).toBeInTheDocument()
    // v2 布局：召回策略行 + 布尔值（置信度 enabled=true）；v1 遗留键
    // （召回模式/生成腿开关）不渲染（终评 I4）
    expect(screen.getByText('召回策略')).toBeInTheDocument()
    expect(screen.getByText('启用')).toBeInTheDocument()
    expect(screen.queryByText('召回模式')).not.toBeInTheDocument()
    expect(screen.queryByText('生成腿开关')).not.toBeInTheDocument()
  })

  it('报告 → 进度明细反向互斥：报告开着点「查看进度明细」→ 报告收起、明细顶上', async () => {
    mockIdleApis()
    // 活跃 run 与终态历史行并存：报告入口与活跃卡按钮入口都要用
    mockedListRuns.mockResolvedValue([RUNNING_SUMMARY, ...RUNS_HISTORY])
    mockedGetRun.mockResolvedValue(RUNNING_STATUS)
    mockedGetReport.mockResolvedValue(REPORT)
    render(<ClosedEval />)
    await screen.findByText(/已完成\s*8\s*\/\s*30/)

    // 先点 succeeded 行开报告视图
    fireEvent.click(
      screen.getByText('2026-11-19 10:00:00'))
    expect(
      await screen.findByText(/评测报告：run-20261119-100000-ab12/)).toBeInTheDocument()

    // 再点活跃卡「查看进度明细」→ openLive 清报告：明细顶上、报告收起
    // （与「明细开着点终态行 → 报告替换」互为反向）
    fireEvent.click(screen.getByRole('button', { name: /查看进度明细/ }))
    await waitFor(() =>
      expect(screen.queryByText(/评测报告：run-20261119-100000-ab12/)).not.toBeInTheDocument())
    expect(screen.getByTestId('live-detail')).toBeInTheDocument()
    expect(lastTableProps().runId).toBe('run-20261120-120000-xy90')
    // 进度明细路径不取报告（报告取数只在 openReport）
    expect(mockedGetReport).toHaveBeenCalledTimes(1)
  })

  // ---------- 失败用例原地重试（eval-retry 2026-12-14：历史行内按钮） ----------

  it('重试按钮显隐：非 running 且（失败>0 或 done<total）显；running/进度不可辨隐', async () => {
    mockIdleApis()
    // 混入一行 running（挂载采纳进卡，历史表照有行）
    mockedListRuns.mockResolvedValue([...RUNS_HISTORY, RUNNING_SUMMARY])
    mockedGetRun.mockResolvedValue(RUNNING_STATUS)
    render(<ClosedEval />)
    // succeeded 行 failed=2 → 显
    const okRow = (await screen.findByText('2026-11-19 10:00:00')).closest('tr')!
    expect(
      within(okRow).getByRole('button', { name: /重试失败用例/ })).toBeEnabled()
    // cancelled 行 done 12/30（余量）→ 显
    const cancelledRow = screen.getByText('2026-11-18 09:00:00').closest('tr')!
    expect(
      within(cancelledRow).getByRole('button', { name: /重试失败用例/ })).toBeEnabled()
    // interrupted 行（进度/失败全 null 不可辨）→ 隐（宁缺勿假）
    const interruptedRow = document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261117-080000-ef56"]')!
    expect(
      within(interruptedRow).queryByRole('button', { name: /重试失败用例/ }),
    ).not.toBeInTheDocument()
    // running 行 → 隐（显隐条件天然排除）
    const runningRow = document.querySelector<HTMLElement>(
      'tr[data-row-key="run-20261120-120000-xy90"]')!
    expect(
      within(runningRow).queryByRole('button', { name: /重试失败用例/ }),
    ).not.toBeInTheDocument()
  })

  it('重试点击：调 retryRun(run_id) 并接管轮询（首拉 getRun）+ 刷新历史', async () => {
    mockIdleApis()
    mockedRetryRun.mockResolvedValue(
      { ...RUNNING_STATUS, run_id: 'run-20261119-100000-ab12' })
    render(<ClosedEval />)
    const okRow = (await screen.findByText('2026-11-19 10:00:00')).closest('tr')!
    fireEvent.click(
      within(okRow).getByRole('button', { name: /重试失败用例/ }))
    await waitFor(() =>
      expect(mockedRetryRun).toHaveBeenCalledWith('run-20261119-100000-ab12'))
    // beginPolling 接管（起跑/采纳同一条路径）：立即首拉 getRun
    await waitFor(() =>
      expect(mockedGetRun).toHaveBeenCalledWith('run-20261119-100000-ab12'))
    // 历史同步刷新（挂载拉取之外至少一次;自动刷新 tick 可能追加,语义
    // 是「刷新了」而非精确次数）
    await waitFor(() =>
      expect(mockedListRuns.mock.calls.length).toBeGreaterThanOrEqual(2))
  })

  it('重试被拒（409 上限）：透出后端 detail，不接管轮询不崩页面', async () => {
    mockIdleApis()
    mockedRetryRun.mockRejectedValue(
      new ApiError(409, '并发评测 run 已达上限 4（全形态合计）：run-x'))
    render(<ClosedEval />)
    const okRow = (await screen.findByText('2026-11-19 10:00:00')).closest('tr')!
    fireEvent.click(
      within(okRow).getByRole('button', { name: /重试失败用例/ }))
    expect(
      await screen.findByText(/并发评测 run 已达上限 4（全形态合计）/)).toBeInTheDocument()
    expect(mockedGetRun).not.toHaveBeenCalled()
  })

  it('历史表：直选 run 的数据集列显示「直选」标签，多腿打分 run 没有（T9：状态列退役移挂）', async () => {
    mockIdleApis()
    mockedListRuns.mockResolvedValue([
      { ...RUNS_HISTORY[0], run_id: 'run-direct', strategy: 'direct',
        started_at: '2026-11-15T10:00:00' },
      { ...RUNS_HISTORY[0], run_id: 'run-pipeline', strategy: 'pipeline' },
    ])
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    // 历史表没有 run id 列，run id 只出现在行的 data-row-key 上（带属性的选择器
    // 只能落到返回 Element 的重载，显式给出 HTMLElement 才能交给 within）
    const directRow = document.querySelector<HTMLElement>('tr[data-row-key="run-direct"]')!
    const pipelineRow = document.querySelector<HTMLElement>('tr[data-row-key="run-pipeline"]')!
    // 不新增 run id 列：run id 仍不作为文本显示
    expect(screen.queryByText('run-direct')).not.toBeInTheDocument()
    expect(within(directRow).getByText('直选')).toBeInTheDocument()
    expect(within(pipelineRow).queryByText('直选')).not.toBeInTheDocument()
    // 标签落在数据集单元格（状态列 T9 退役后的落点，不新增列）
    const datasetCell = within(directRow).getByText('genome-scores').closest('td')!
    expect(within(datasetCell).getByText('直选')).toBeInTheDocument()
  })

  // ---------- 进度明细的打标策略（closed-direct-select 2026-12-20） ----------

  it('进度明细：直选 run 传给明细表 direct=true（策略取历史列表对应行）', async () => {
    mockIdleApis()
    mockedListRuns.mockResolvedValue([{ ...RUNNING_SUMMARY, strategy: 'direct' }])
    mockedGetRun.mockResolvedValue(RUNNING_STATUS)
    render(<ClosedEval />)
    const card = (await screen.findByText('进行中：run-20261120-120000-xy90')).closest('section')!
    fireEvent.click(within(card).getByRole('button', { name: /查看进度明细/ }))
    await waitFor(() => expect(lastTableProps().direct).toBe(true))
  })

  it('进度明细：多腿打分 run 的明细表 direct 为假', async () => {
    mockActiveRunApis()
    render(<ClosedEval />)
    const pipelineCard = (await screen.findByText('进行中：run-20261120-120000-xy90')).closest('section')!
    fireEvent.click(within(pipelineCard).getByRole('button', { name: /查看进度明细/ }))
    await waitFor(() => expect(lastTableProps().direct).toBeFalsy())
  })

  // ---------- 闭环策略化 T9：记录列表列精简 ----------

  it('记录列表列精简：九列口径（开始/结束/数据集/输入数据/完成数量/三指标/操作），无 状态/失败/R@10(N=3)', async () => {
    mockIdleApis()
    // 直选历史行（弃用期留痕）：验证「直选」标签移挂数据集列
    mockedListRuns.mockResolvedValue([
      ...RUNS_HISTORY,
      { ...RUNS_HISTORY[0], run_id: 'run-direct-x', strategy: 'direct',
        started_at: '2026-11-16T10:00:00', finished_at: '2026-11-16T11:00:00' },
    ])
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    const table = document.querySelector('.ant-table')
    expect(table).not.toBeNull()
    const headers = Array.from(table!.querySelectorAll('thead th'))
      .map((th) => th.textContent?.trim())
    // 九列口径（内容级表；操作列在尾部）
    expect(headers).toEqual([
      '开始时间', '结束时间', '数据集', '输入数据', '完成数量',
      'P@10(θ0.2)', 'R@10(θ0.8)', 'P@10(N=3)', '操作',
    ])
    // 移除的列：状态 / 失败 / R@10(N=3)
    expect(headers).not.toContain('状态')
    expect(headers).not.toContain('失败')
    expect(headers).not.toContain('R@10(N=3)')
    // 直选 run 的「直选」标签移挂数据集列
    const directRow = document.querySelector<HTMLElement>('tr[data-row-key="run-direct-x"]')!
    expect(directRow).not.toBeNull()
    expect(directRow).toHaveTextContent('直选')
  })

  // ---------- 闭环策略化 T8：策略化表单联动 ----------

  it('召回联动：勾场景粒度 → 全局向量强制勾选且禁用取消（挂载池供给）', async () => {
    mockIdleApis()
    mockedGetConfigDefaults.mockResolvedValue(CONFIG_DEFAULTS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    openNewEvalDrawer()

    // 先取消全局向量（自由态可取消），再勾场景 → 联动 effect 自动补勾
    expandConfigPanel('召回配置')
    fireEvent.click(await screen.findByRole('checkbox', { name: '全局向量' }))
    expect(screen.getByRole('checkbox', { name: '全局向量' })).not.toBeChecked()
    fireEvent.click(screen.getByRole('checkbox', { name: '场景' }))

    await waitFor(() =>
      expect(screen.getByRole('checkbox', { name: '全局向量' })).toBeChecked())
    expect(screen.getByRole('checkbox', { name: '全局向量' })).toBeDisabled()
    // 取消场景粒度 → 解锁恢复自由态
    fireEvent.click(screen.getByRole('checkbox', { name: '场景' }))
    await waitFor(() =>
      expect(screen.getByRole('checkbox', { name: '全局向量' })).toBeEnabled())
  })

  it('置信度联动：取消相关性估计 → 置信度开关 disabled 且置关', async () => {
    mockIdleApis()
    mockedGetConfigDefaults.mockResolvedValue(CONFIG_DEFAULTS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    openNewEvalDrawer()

    expandConfigPanel('排序配置')
    expandConfigPanel('置信度计算配置')
    // 先开置信度（默认关，点击置 true）
    fireEvent.click(await screen.findByRole('switch', { name: '启用置信度计算' }))
    expect(screen.getByRole('switch', { name: '启用置信度计算' })).toBeEnabled()
    // 取消相关性估计 → 开关 disabled 且值置关（spec §12 定案 3）
    fireEvent.click(screen.getByRole('checkbox', { name: '相关性估计' }))
    const confSwitch = screen.getByRole('switch', { name: '启用置信度计算' })
    await waitFor(() => expect(confSwitch).toBeDisabled())
    expect(confSwitch).toHaveAttribute('aria-checked', 'false')
  })

  it('评分链参数联动：各参数随真实消费方显隐（评分链/帧档/保留策略）', async () => {
    mockIdleApis()
    mockedGetConfigDefaults.mockResolvedValue(CONFIG_DEFAULTS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    openNewEvalDrawer()

    expandConfigPanel('排序配置')
    // 默认（relevance 勾选、global 保留、剧情+台词档）：评分链参数可见；
    // 帧预算（无帧档 → 视觉腿结构性缺席）与筛选阈值（global 保留不消费）隐藏
    expect(screen.getByRole('spinbutton', { name: '相关性批大小' })).toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: '帧预算' })).not.toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: '筛选阈值' })).not.toBeInTheDocument()
    // 取消相关性估计（粒度=全片，评分链内容级消费点消失）→ 四参数隐藏
    fireEvent.click(screen.getByRole('checkbox', { name: '相关性估计' }))
    await waitFor(() =>
      expect(screen.queryByRole('spinbutton', { name: '相关性批大小' })).not.toBeInTheDocument())
    expect(screen.queryByRole('spinbutton', { name: '评分臂证据权重 a' })).not.toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: 'Sf 权重 a' })).not.toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: '门控阈值' })).not.toBeInTheDocument()
    // 切分目录保留 → 筛选阈值恢复（global_select 消费，与相关性估计无关）
    fireEvent.click(screen.getByRole('radio', { name: '分目录保留' }))
    expect(await screen.findByRole('spinbutton', { name: '筛选阈值' })).toBeInTheDocument()
    // 切帧档但评分链仍关（relevance 未勾、粒度全片）→ 帧预算仍隐藏
    fireEvent.click(screen.getByRole('radio', { name: '剧情+台词+关键帧' }))
    expect(screen.queryByRole('spinbutton', { name: '帧预算' })).not.toBeInTheDocument()
    // 勾场景级 → 挂载池打分段恢复评分链 → 评分链参数恢复；帧档齐备 → 帧预算恢复
    fireEvent.click(screen.getByRole('checkbox', { name: '场景' }))
    await waitFor(() =>
      expect(screen.getByRole('spinbutton', { name: '相关性批大小' })).toBeInTheDocument())
    expect(screen.getByRole('spinbutton', { name: '评分臂证据权重 a' })).toBeInTheDocument()
    expect(await screen.findByRole('spinbutton', { name: '帧预算' })).toBeInTheDocument()
  })

  it('影片集试点 10：选中后载荷 movies.mode 为 preset10（拍板 10b）', async () => {
    mockIdleApis()
    mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
    mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')

    await selectDataset('genome-scores')
    await fillStartPaths()
    fireEvent.click(screen.getByRole('radio', { name: '试点 10' }))
    fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))

    await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
    expect(mockedStartRun.mock.calls[0]![0].movies).toEqual({ mode: 'preset10' })
  })

  it('标签库下拉：枚举数据集根下 xlsx（选根目录文件进值，手填路径兜底）', async () => {
    mockIdleApis()
    mockedListLibraryFiles.mockResolvedValue({
      root: '/cache/MovieTags',
      files: ['b-tags.xlsx', 'a-tags.xlsx'],
    })
    render(<ClosedEval />)
    await screen.findByText('2026-11-19 10:00:00')
    openNewEvalDrawer()

    // 枚举端点在 Modal 打开时按生效根拉取
    await waitFor(() =>
      expect(mockedListLibraryFiles).toHaveBeenCalledWith('/cache/MovieTags'))
    // 弹层选项按文件名展示（排序后 a 在前）
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '标签库' }))
    expect(await screen.findByText('a-tags.xlsx')).toBeInTheDocument()
    expect(screen.getByText('b-tags.xlsx')).toBeInTheDocument()
    // 选中枚举项 → 值 = 根 + 基名
    fireEvent.click(screen.getByText('a-tags.xlsx'))
    expect(screen.getByRole('combobox', { name: '标签库' })).toHaveValue(
      '/cache/MovieTags/a-tags.xlsx')
    // 手填根目录外路径兜底（自由输入不拦）
    fireEvent.change(screen.getByRole('combobox', { name: '标签库' }), {
      target: { value: '/elsewhere/lib.xlsx' },
    })
    expect(screen.getByRole('combobox', { name: '标签库' })).toHaveValue(
      '/elsewhere/lib.xlsx')
  })
  })
