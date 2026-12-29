// 闭环评测 API 契约测试：mock apiFetch 模块，断言数据集列表/影片清单/
// 起跑/取消/历史/详情/报告端点的路径与方法形状、起跑载荷 JSON 序列化
// （library_xlsx_path 必填；gt_path 请求字段保留兼容——UI 不再填，服务端
// 按 dataset 推导；dataset_root 留空不携带），以及 fileUrl 纯路径拼接
// （不走 apiFetch）。类型形状与后端
// tagplatform/api/routers/eval.py 的 Pydantic 模型、closed_eval 的
// report.json 结构对齐（None → null 口径；DatasetInfo 不含交集键——
// 数据集=gt 文件，列表零库依赖）。
// per-run 起跑配置（closed-run-config 2026-12）：config-defaults 16 键
// flat 端点（权重为归一逗号串）与三分组请求载荷序列化（0/false 显式值
// 保留——不得按 falsy 过滤）。
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiFetch } from './client'
import {
  cancelRun,
  fileUrl,
  getConfigDefaults,
  getReport,
  getRun,
  listDatasets,
  listMovies,
  listRuns,
  retryRun,
  startRun,
  type ClosedConfigDefaults,
  type ClosedEvalReport,
  type DatasetInfo,
  type StartRunRequest,
} from './eval'

vi.mock('./client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./client')>()
  return { ...actual, apiFetch: vi.fn() }
})

const mockedApiFetch = vi.mocked(apiFetch)

beforeEach(() => {
  mockedApiFetch.mockReset()
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('取数端点契约', () => {
  it('listDatasets：GET /api/v1/eval/closed/datasets（响应不含交集键）', async () => {
    // 交集口径退役（数据集列表优化 Task 2）：DatasetInfo 不再有
    // library_overlap——夹具按类型直接钉形（重新加回必填字段会让此处
    // 编译失败，契约即文档）。scope/n_scenes（scene-closed-eval Phase 3a）
    // 与 n_characters（character-closed-eval Task 6）为必填键：内容级
    // 数据集 scope='content'、n_scenes=null、n_characters=null
    const row: DatasetInfo = {
      id: 'movie-tags-silver',
      gt_path: 'datasets/movie-tags/gt.csv',
      n_movies: 1100,
      n_tags: 82,
      usable_movies: 297,
      scope: 'content',
      n_scenes: null,
      n_characters: null,
    }
    mockedApiFetch.mockResolvedValue([row] as never)

    const datasets = await listDatasets()

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/closed/datasets')
    expect(datasets).toHaveLength(1)
    expect(datasets[0].usable_movies).toBe(297)
    expect(datasets[0]).not.toHaveProperty('library_overlap')
  })

  it('listMovies：GET /api/v1/eval/closed/datasets/{dataset_id}/movies', async () => {
    mockedApiFetch.mockResolvedValue([
      { tt: 'tt0111161', title: '肖申克的救赎' },
    ] as never)

    const movies = await listMovies('movie-tags-silver')

    expect(mockedApiFetch).toHaveBeenCalledWith(
      '/api/v1/eval/closed/datasets/movie-tags-silver/movies',
    )
    expect(movies).toEqual([{ tt: 'tt0111161', title: '肖申克的救赎' }])
  })

  it('listRuns：GET /api/v1/eval/closed/runs（历史摘要行原样透出）', async () => {
    const row = {
      run_id: 'run-1',
      dataset_id: 'movie-tags-silver',
      status: 'succeeded',
      done: 30,
      total: 30,
      failed: 0,
      started_at: '2026-11-20T10:00:00',
      error: null,
      ndcg10: 0.61,
      p10: 0.51,
      r20: 0.33,
      coverage_median: 0.11,
    }
    mockedApiFetch.mockResolvedValue([row] as never)

    const runs = await listRuns()

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/closed/runs')
    expect(runs).toEqual([row])
  })

  it('getRun：GET /api/v1/eval/closed/runs/{run_id}', async () => {
    mockedApiFetch.mockResolvedValue({
      run_id: 'run-1',
      status: 'running',
      done: 12,
      total: 30,
      failed: 0,
      started_at: '2026-11-20T10:00:00',
      error: null,
    } as never)

    const state = await getRun('run-1')

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/closed/runs/run-1')
    expect(state.status).toBe('running')
  })
})

describe('起跑/取消端点契约', () => {
  it('startRun：POST /api/v1/eval/closed/runs，载荷 JSON 序列化（全参数）', async () => {
    mockedApiFetch.mockResolvedValue({ run_id: 'run-1' } as never)
    // 注解钉死 mode 词表（字面量宽化为 string 会编译报错——契约即文档）。
    // 自定义 θ/K 已退役（报告重设计 2026-12-01）；library_xlsx_path 必填；
    // gt_path 请求字段保留兼容（显式优先——UI 不再填，服务端按 dataset
    // 推导）；dataset_root 一次性最高优先覆盖（后端口径见 routers/
    // eval.py 的 StartRunRequest）
    const req: StartRunRequest = {
      dataset: 'movie-tags-silver',
      movies: { mode: 'custom', ids: ['tt0111161', 'tt1375666'] },
      concurrency: 4,
      library_xlsx_path: '/cache/library.xlsx',
      gt_path: '/cache/MovieTags/gt/movie-tags-silver.csv',
      dataset_root: '/cache/MovieTags',
    }

    const created = await startRun(req)

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/closed/runs', {
      method: 'POST',
      body: JSON.stringify(req),
    })
    expect(created).toEqual({ run_id: 'run-1' })
  })

  it('startRun：可选项缺省时载荷不含该键（服务端回退默认并发与 gt 推导）', async () => {
    mockedApiFetch.mockResolvedValue({ run_id: 'run-1' } as never)

    await startRun({
      dataset: 'movie-tags-silver',
      movies: { mode: 'preset30' },
      library_xlsx_path: '/cache/library.xlsx',
    })

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/closed/runs', {
      method: 'POST',
      body: JSON.stringify({
        dataset: 'movie-tags-silver',
        movies: { mode: 'preset30' },
        library_xlsx_path: '/cache/library.xlsx',
      }),
    })
  })

  it('library_xlsx_path 类型层必填：缺字段的起跑载荷构造不出', () => {
    // @ts-expect-error 缺 library_xlsx_path——StartRunRequest 必填钉死（评测
    // 链零 DB，库装配唯一来源就是这份 xlsx）；字段一旦被改成可选，此注释变
    // 「unused expect-error」令构建失败，缺字段的载荷形状无法再构造出来
    const invalid: StartRunRequest = {
      dataset: 'movie-tags-silver',
      movies: { mode: 'preset30' },
    }
    expect(invalid.dataset).toBe('movie-tags-silver')
  })

  it('cancelRun：POST /api/v1/eval/closed/runs/{run_id}/cancel', async () => {
    mockedApiFetch.mockResolvedValue({ ok: true } as never)

    const result = await cancelRun('run-1')

    expect(mockedApiFetch).toHaveBeenCalledWith(
      '/api/v1/eval/closed/runs/run-1/cancel',
      { method: 'POST' },
    )
    expect(result).toEqual({ ok: true })
  })

  it('retryRun：POST /api/v1/eval/closed/runs/{run_id}/retry（RunStatus 同形）', async () => {
    const status = {
      run_id: 'run-1', status: 'running', done: 1, total: 2, failed: 0,
      started_at: null, finished_at: null, error: null,
    } as never
    mockedApiFetch.mockResolvedValueOnce(status)

    const result = await retryRun('run-1')

    expect(mockedApiFetch).toHaveBeenCalledWith(
      '/api/v1/eval/closed/runs/run-1/retry',
      { method: 'POST' },
    )
    expect(result).toEqual(status)
  })
})

describe('per-run 起跑配置契约（closed-run-config 2026-12）', () => {
  it('getConfigDefaults：GET /api/v1/eval/closed/config-defaults（18 键 flat，权重为归一逗号串，含 closed-scorer 评分臂两键——臂值键 Phase 5 退役 + inner_concurrency 并行键 2027-01）', async () => {
    // 夹具按 ClosedConfigDefaults 类型直接钉形（18 键键名与起跑请求三分组
    // 字段一致；enabled 映射 confidence 缺省 false——D1 裁决；三组权重为
    // 归一最短十进制串 "0.2,0.5,0.3" 款式；closed-scorer 评分臂选择键已
    // 退役——v5 恒走，defaults 无 scorer 键，余 relevance_batch/
    // scorer_evi_weights 两键；顶层 strategy 为打标策略缺省（整库直选
    // 对照臂 2026-12-20）；inner_concurrency 为片内并发（2027-01 置信度
    // 全并行拍板：confidence 标签池与 producer 锚点池共用单旋钮）。
    // 增删键/改名会让此处编译失败
    // ——契约即文档，同 listDatasets 夹具模式）
    const defaults: ClosedConfigDefaults = {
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
    mockedApiFetch.mockResolvedValue(defaults as never)

    const got = await getConfigDefaults()

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/closed/config-defaults')
    expect(got).toEqual(defaults)
  })

  it('startRun：四分组 per-run 配置随载荷 JSON 序列化（0/false 显式值保留；scorer 组不含臂值键）', async () => {
    mockedApiFetch.mockResolvedValue({ run_id: 'run-1' } as never)
    // recall.frame_budget=0（纯文本臂）与 confidence.enabled=false（显式关）
    // 是合法显式值——载荷原样序列化，不得按 falsy 过滤（Review Focus 3）；
    // scorer 组余两键（评分臂选择 Phase 5 退役——v5 恒走，带 scorer 键
    // 会被 API 层 422）
    const req: StartRunRequest = {
      dataset: 'movie-tags-silver',
      movies: { mode: 'preset30' },
      library_xlsx_path: '/cache/library.xlsx',
      recall: { strategies: [{ type: 'vector_global', top_k: 50 }], frame_budget: 0 },
      ranking: { sf_weights: '0.1,0.6,0.3', gate_threshold: 0.5 },
      confidence: { enabled: false },
      scorer: { relevance_batch: 10, scorer_evi_weights: '0.4,0.3,0.3' },
    }

    await startRun(req)

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/closed/runs', {
      method: 'POST',
      body: JSON.stringify(req),
    })
  })
})

describe('getReport 报告契约（report.json 形状，schema v2）', () => {
  it('GET /api/v1/eval/closed/runs/{run_id}/report，响应原样透出', async () => {
    // 全字段夹具：None → null（该 θ 无有效影片/算不出的片/无警示），
    // CI 为自举百分位区间 [lo, hi] 元组——编译期钉死契约形状（schema v2：
    // grid 纯 P/R + n_grid 三指标 + ndcg {continuous, graded} 节 +
    // baselines.prior 三节同形 dict）。
    const report: ClosedEvalReport = {
      schema: 2,
      banner: null,
      sample_accounting: { total: 30, ok: 28, failed: 2, invalid: 1, no_gt: 5 },
      grid: [
        {
          theta: 0.4,
          k: 10,
          n_valid: 27,
          precision: 0.512,
          recall: 0.331,
          precision_ci: [0.42, 0.6],
          recall_ci: [0.25, 0.41],
          precision_random: 0.12,
          recall_random: 0.3,
        },
        {
          theta: 0.4,
          k: 20,
          n_valid: 0,
          precision: null,
          recall: null,
          precision_ci: null,
          recall_ci: null,
          precision_random: null,
          recall_random: null,
        },
      ],
      n_grid: [
        {
          k: 10,
          n: 3,
          n_valid: 28,
          p: 0.711,
          p_ci: [0.63, 0.79],
          r: 0.229,
          r_ci: null,
          hits: 899,
          p_random: 0.36,
          r_random: 0.12,
        },
      ],
      ndcg: {
        continuous: [
          { k: 10, n_valid: 28, ndcg: 0.646, ndcg_ci: [0.55, 0.72],
            ndcg_random: 0.5 },
        ],
        graded: [
          { lo: 0.2, hi: 0.8, k: 10, n_valid: 28, ndcg: 0.66,
            ndcg_ci: null, ndcg_random: 0.55 },
        ],
      },
      baselines: {
        prior: {
          grid: [
            {
              theta: 0.4,
              k: 10,
              n_valid: 27,
              precision: 0.2,
              recall: 0.15,
              precision_ci: [0.15, 0.26],
              recall_ci: [0.1, 0.2],
              precision_random: 0.12,
              recall_random: 0.3,
            },
          ],
          n_grid: [
            { k: 10, n: 3, n_valid: 28, p: 0.61, p_ci: null, r: 0.2,
              r_ci: null, hits: 783, p_random: null, r_random: null },
          ],
          ndcg: {
            continuous: [],
            graded: [
              { lo: 0.2, hi: 0.8, k: 10, n_valid: 28, ndcg: 0.72,
                ndcg_ci: null, ndcg_random: null },
            ],
          },
        },
      },
      coverage: { min: 0.02, median: 0.11, max: 0.4, values: [0.02, 0.11, 0.4] },
      spearman: {
        macro: 0.21,
        per_movie: [
          { tt: 'tt0111161', spearman: 0.4 },
          { tt: 'tt1375666', spearman: null },
        ],
      },
      failed_movies: [{ tt: 'tt0962736', error: 'LLM 调用超时（重试 3 次）' }],
      warning: null,
      calibre: {
        llm_model: 'qwen3.8-27b',
        embedding_model: 'bge-m3',
        prompt_version: 'v3',
        input_modality: 'plot_dialogue_frame',
        library_version: '2026-11-20',
        dataset_id: 'movie-tags-silver',
        gt_sha8: '1a2b3c4d',
      },
      note: '银标准警示：genome relevance 是相关性模型输出，近似而非人工标注',
    }
    mockedApiFetch.mockResolvedValue(report as never)

    const got = await getReport('run-1')

    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/eval/closed/runs/run-1/report')
    expect(got).toEqual(report)
  })
})

describe('fileUrl 纯路径拼接', () => {
  it('五件套白名单名拼出下载路径（不经 apiFetch）', () => {
    expect(fileUrl('run-1', 'report.md')).toBe(
      '/api/v1/eval/closed/runs/run-1/files/report.md',
    )
    expect(fileUrl('run-1', 'metrics.csv')).toBe(
      '/api/v1/eval/closed/runs/run-1/files/metrics.csv',
    )
    expect(fileUrl('run-1', 'raw_results.json')).toBe(
      '/api/v1/eval/closed/runs/run-1/files/raw_results.json',
    )
    expect(fileUrl('run-1', 'meta.json')).toBe(
      '/api/v1/eval/closed/runs/run-1/files/meta.json',
    )
    expect(fileUrl('run-1', 'progress.jsonl')).toBe(
      '/api/v1/eval/closed/runs/run-1/files/progress.jsonl',
    )
    expect(mockedApiFetch).not.toHaveBeenCalled()
  })
})
