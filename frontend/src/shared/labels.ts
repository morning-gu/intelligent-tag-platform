// 跨页面共享展示常量（Task 14 单一来源）：来源（origin=mode）词表、
// 挂载粒度词表、审核状态三态词表、闭环评测输入档位词表与打标策略词表。
// 此前 ReviewCenter /
// AssetDetail /
// GenerationTasks 各持本地副本（其中 GenerationTasks 的 MODE_* 与
// ORIGIN_* 是同值双份），现统一收口于此——权威取值以 ReviewCenter
// 历史版本为准（三处原本取值一致，无差异对齐）。
// 页面专属的状态映射（任务状态、导入批次状态、标签生命周期、闭环评测
// run 状态等）不在共享范围，仍留在各自页面。

/** 来源中文展示（origin 即生成模式：closed 闭环 / open 开放 / websearch 联网搜索）。 */
export const ORIGIN_LABELS: Record<string, string> = {
  closed: '闭环',
  open: '开放',
  websearch: '联网搜索',
}

/** 来源 Tag 颜色（沿 v1 模式列配色：闭环蓝 / 开放紫 / 联网搜索青）。 */
export const ORIGIN_COLORS: Record<string, string> = {
  closed: 'blue',
  open: 'purple',
  websearch: 'cyan',
}

/** 挂载粒度中文展示（目录 applicable_scope 的落库结果）。 */
export const TARGET_TYPE_LABELS: Record<string, string> = {
  content: '整片',
  scene: '单场景',
  character: '人物',
}

/** 挂载层级中文展示（任务详情层级选择框 / 评测配置摘要共用，「级」口径）。
 * 与 TARGET_TYPE_LABELS 的「整片/单场景/人物」目录适用粒度口径并存：
 * 前者描述产出行的挂载层级，后者描述目录的适用粒度。 */
export const SCOPE_LABELS: Record<string, string> = {
  content: '内容级',
  scene: '场景级',
  character: '角色级',
}

/** 审核状态中文展示（键集与后端契约固定枚举一致；merged 已退役）。 */
export const REVIEW_STATUS_LABELS: Record<string, string> = {
  pending: '待审核',
  approved: '已通过',
  rejected: '已拒绝',
}

/** 审核状态 Tag 颜色（pending 金 / approved 绿 / rejected 红）。 */
export const REVIEW_STATUS_COLORS: Record<string, string> = {
  pending: 'gold',
  approved: 'green',
  rejected: 'red',
}

/** 审核状态下拉兜底（filters 接口不可用时保持页面可用）。 */
export const REVIEW_STATUS_FALLBACK = ['pending', 'approved', 'rejected']

/** 输入档位中文展示（closed 评测消融档位三枚举；历史表格列与起跑配置
 * 摘要同源复用——未知值/缺留痕回退「暂无」）。 */
export const INPUT_MODALITY_LABELS: Record<string, string> = {
  plot: '剧情',
  plot_dialogue: '剧情+台词',
  plot_dialogue_frame: '剧情+台词+关键帧',
}
export function inputModalityText(v: string | null | undefined): string {
  return v == null || !(v in INPUT_MODALITY_LABELS) ? '暂无' : INPUT_MODALITY_LABELS[v]
}

/** 闭环评测打标策略中文展示（起跑配置摘要行读侧口径；直选 2026-12-29
 * 退役——词表保留 direct 仅为旧 run 历史留痕的展示兼容）。历史列表的
 * 直选标签是固定短文案「直选」，不经此映射；留痕缺键的旧 run 由读侧
 * 回退 pipeline 后再查（兼容红线：缺键 = 多腿打分）。 */
export const STRATEGY_LABELS: Record<string, string> = {
  pipeline: '多腿打分',
  direct: '整库直选',
}

/** 整库直选 run 的漏斗说明：直选没有召回、门控、挂载环节，漏斗计数不反映
 * 其过程——整体漏斗区块与逐片漏斗条形图整块换成这一句，不展示自相矛盾
 * 的数字。 */
export const DIRECT_RUN_FUNNEL_NOTE = '整库直选 run：每片一次调用，没有召回、门控、挂载环节'

/** 整库直选 run 的报告说明：产出分数均为 1 且按标签 ID 顺序落盘，排序类
 * 指标（nDCG、Spearman）不反映模型给出的排序，报告页顶部展示。与后端
 * report.md 的说明行（services/eval/report.py 的 NOTE_DIRECT）同文——设计
 * 约定报告页展示与 report.md 相同的一行，两处改动须同步。 */
export const DIRECT_RUN_REPORT_NOTE =
  '整库直选 run：产出标签分数相同（均为 1），落盘顺序为标签 ID 顺序；nDCG 与 Spearman 两栏不反映模型给出的排序，P、R 各表不受影响。'

/** 来源下拉兜底（origins 为契约固定枚举，filters 失败时仍可筛）。 */
export const ORIGIN_FALLBACK = ['closed', 'open', 'websearch']

/** 联网搜索 API 供应商展示（含开放热梗搜索的 qianfan 别名）。 */
export const SEARCH_PROVIDER_LABELS: Record<string, string> = {
  baidu: '百度',
  qianfan: '百度',
  bocha: '博查',
  wikipedia: '维基百科',
}

/** 联网搜索供应商下拉兜底（后端策略字段默认 bocha）。 */
export const SEARCH_PROVIDER_FALLBACK = ['baidu', 'bocha', 'wikipedia']

/** 联网搜索评测工具标识中文展示（评测页起跑表单「工具」与报告头共用；
 * 键集与 api/evalWebsearch 的 WebSearchToolId 词表一致——douban 豆瓣获奖
 * 页直查增益腿仅多轮调用可勾）。 */
export const WEBSEARCH_TOOL_LABELS: Record<string, string> = {
  bocha: '博查',
  baidu: '百度',
  wikipedia: '维基百科',
  douban: '豆瓣',
}

/** 联网搜索评测策略中文展示（评测页起跑表单「策略」与报告头共用；键集与
 * api/evalWebsearch 的 WebSearchStrategy 词表一致）。 */
export const WEBSEARCH_STRATEGY_LABELS: Record<string, string> = {
  fixed: '固定调用',
  multi_turn: '多轮调用',
}

/** 开放模式网络热梗搜索引擎。 */
export type WebMemesProvider = 'qianfan' | 'bocha'

// ---- 闭环策略化 T9：召回/排序策略与保留策略中文词表（起跑配置摘要） ----

/** 召回策略类型 → 中文（与 api/eval.ts ClosedRecallStrategy['type'] 词表同源）。 */
export const RECALL_TYPE_LABELS: Record<string, string> = {
  full: '全量',
  vector_global: '向量全局',
  vector_per_dir: '向量分目录',
  llm_global: 'LLM全局',
  llm_per_dir: 'LLM分目录',
  generate: '生成式',
}

/** 排序策略类型 → 中文（与 ClosedRankingStrategy['type'] 词表同源）。 */
export const RANK_TYPE_LABELS: Record<string, string> = {
  relevance_est: '相关性估计',
  llm_rank: 'LLM排序',
  rerank_model: 'Rerank重排',
  recall_order: '召回序直通',
}

/** 保留策略 → 中文（v2 ranking.retention）。 */
export const RETENTION_LABELS: Record<string, string> = {
  global: '全局保留',
  per_dir: '分目录保留',
}

/** v2 召回策略清单 → 中文 join（"向量全局(top50)、LLM全局(top50)" 款式；
 * top_k 缺省不标注；非法形态回退「暂无」）。 */
export function recallStrategiesText(strategies: unknown): string {
  if (!Array.isArray(strategies) || strategies.length === 0) return '暂无'
  return strategies.map((item) => {
    const s = item as { type?: string; top_k?: number }
    const label = (s?.type != null && RECALL_TYPE_LABELS[s.type]) || s?.type
      || String(item)
    return s?.top_k != null ? `${label}(top${s.top_k})` : label
  }).join('、')
}

/** v2 排序策略清单 → 中文 join（"相关性估计、LLM排序(全池·观众认可·K10)"
 * 款式——llm_rank 三参数注记（统一腿 2026-12-26），缺省值也标注（meta
 * 全量留痕口径与展示一致）；旧 run meta 无参数键 → 纯类型 label）。 */
export function rankStrategiesText(strategies: unknown): string {
  if (!Array.isArray(strategies) || strategies.length === 0) return '暂无'
  return strategies.map((item) => {
    const s = item as { type?: string; input_domain?: string; criterion?: string; top_k?: number }
    const label = (s?.type != null && RANK_TYPE_LABELS[s.type]) || s?.type || String(item)
    if (s?.type !== 'llm_rank') return label
    const parts: string[] = []
    if (s.input_domain != null) parts.push(s.input_domain === 'pool' ? '全池' : '过门')
    if (s.criterion != null) parts.push(s.criterion === 'audience' ? '观众认可' : '内容相关')
    if (s.top_k != null) parts.push(`K${s.top_k}`)
    return parts.length > 0 ? `${label}(${parts.join('·')})` : label
  }).join('、')
}

/** ranking.fusion（加权融合 2026-12-26）→ 中文（"加权融合(相关性估计0.9·
 * LLM排序0.1)" 款式——权重按策略词表序展示；rrf/缺省/非法形态 → RRF）。 */
export function rankingFusionText(fusion: unknown): string {
  if (fusion == null || typeof fusion !== 'object') return 'RRF'
  const f = fusion as { type?: string; weights?: Record<string, unknown> }
  if (f.type !== 'weighted') return 'RRF'
  const weights = (f.weights ?? {}) as Record<string, number>
  const parts = (['relevance_est', 'llm_rank', 'rerank_model'] as const)
    .filter((key) => weights[key] != null)
    .map((key) => `${RANK_TYPE_LABELS[key]}${weights[key]}`)
  return `加权融合(${parts.join('·')})`
}
