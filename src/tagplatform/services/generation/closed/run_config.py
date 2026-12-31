"""闭环 run 级配置：ClosedRunConfig 快照与权重串解析收口（2026-12）。

「闭环评测 per-run 起跑配置」的地基（设计稿
docs/superpowers/specs/2026-12-12-closed-run-config-design.md）：请求级
partial 在起跑时一次解析成 resolved `ClosedRunConfig` 快照，经
`GenerationSpec.closed_config` 注入管线（producer/confidence 统一经
`config_for_spec(spec)` 取值）；生产链不传 → None → settings 现值回落，
行为不变。

partial 键名契约（`resolve_eval_config` 的第二参，键集固定 18 个请求
JSON 字段名；未知键忽略，键集合法性由 API 层 pydantic extra="forbid"
把关）：recall_mode / recall_multiplier / recall_per_dir_cap / batch_size
/ frame_budget / generate_recall / max_tags / selection_threshold /
sf_weights / gate_threshold / enabled / weights /
variance_tolerance / fusion_j / relevance_batch / scorer_evi_weights
/ target_scopes / strategy（臂选择键 `scorer` 已于 2026-12-16 Phase 5
退役——v5 恒走，旧客户端发该键在 API 层 422）。映射：enabled →
confidence_enabled、weights → confidence_weights、max_tags 直取；
各键覆盖 ?? settings 回落，唯三例外：
- confidence_enabled 评测缺省 False（不回落 settings.closed_confidence_
  enabled——评测置信度默认关，D1 裁决）；
- sf_weights / gate_threshold / max_tags 缺省取常量（无 settings 字段，
  生产链硬编码不动，D2 裁决）；
- relevance_batch / scorer_evi_weights 缺省取常量（无 settings 字段；
  scorer_evi_weights 是 v5 证据权重 desc/dialogue/visual（visual=0 缺省
  ——默认不启用视觉腿），与 legacy 臂遗留的 evi_weights（content/scene/
  frame，settings 回落）两键并存互不回落）。
target_scopes（scope-unification 2026-12，粒度选择）无 settings 回落、
缺省 None=全三级（content/scene/character）；list → tuple 定格，
空值（缺键/None/空 list）同 None——生产链不起跑评测，回落形态
`from_settings` 恒 None。
strategy（打标策略）无 settings 回落：取值见 `STRATEGIES`（pipeline=
多腿打分，缺省；direct 整库直选已于 2026-12-29 退役移出词表），缺键/
None 同未覆盖，词表外 ValueError；生产链不起跑评测，回落形态
`from_settings` 恒 pipeline——多腿打分管线因此零变化（兼容红线：请求
不带该键、留痕没有该键时一律按多腿打分处理；旧 direct run 的 meta
重建按 plain str 字段直通，读侧照常展示）。
四个权重串键（sf_weights / evi_weights / weights / scorer_evi_weights）
经 `parse_weight_triple` 解析；非法输入 ValueError 外抛（消息带参数名），
编排层 catch → 400。

零 tagplatform import（`config_for_spec` 内 settings 延迟 import 除外，
镜像 settings.py `tag_value_weights` 先例——settings 反向引用本模块的
权重解析，顶层 import 会成环）。
"""

import math
from dataclasses import dataclass

# 常量缺省（无 settings 字段）：Sf 三权重 (a,b,c)、门控阈值、全局输出
# 上限 M。生产链硬编码同款值（D2：排序硬编码开放为评测 per-run 可配，
# 生产链不动）。
_SF_WEIGHTS: tuple[float, float, float] = (0.2, 0.5, 0.3)
_GATE_THRESHOLD: float = 0.75
_MAX_TAGS: int = 10

# scorer 组两常量（closed-scorer phase1/2 引入；2026-12-16 Phase 5 臂
# 选择退役）：无 settings 字段，评测缺省即常量。relevance_batch 缺省 10
# ——批 25 在真端点（Qwen3.8-27B）× 6 并发下触发 300s 流式守卫超时→
# 解析重试风暴烧片（run b13e 实锤）；10 为四个生产 run（c8f7/31ce/
# 2845/ab15，重试率 0.43%→0%）验证的安全值，2026-12-16 缺省翻转。
# scorer_evi_weights 是 v5 证据权重（desc/dialogue/visual，visual=0
# 缺省——默认不启用视觉腿）。（legacy 臂的 evi_weights 已于
# 2026-12-16 全链退役——生产链零读点，partial 未知键忽略。）
_RELEVANCE_BATCH: int = 10
_SCORER_EVI_WEIGHTS: tuple[float, float, float] = (0.5, 0.5, 0.0)
# 评分臂留痕常量（Phase 5）：臂选择已退役、v5 恒走——meta_config 的
# scorer 组恒落 "v5"（读侧（前端 summary）与重试守卫按此识别），非配置。
_SCORER_ARM: str = "v5"

# 打标策略词表：pipeline = 多腿打分（召回 → 相关性打分与门控 → 证据打分
# → 加权排序选择，缺省）。direct = 整库直选已于 2026-12-29 退役移出词表
# （单调用对照职能由 recall_order 直通承担，依据见归档 §3.1 直通锚与
# qwen4-max 对照）；旧 direct run 的 meta 重建走 plain str 字段不受影响。
# 无 settings 字段——只经评测起跑请求开启，生产链回落形态恒 pipeline。
# 词表用 tuple 而非 set：成员判定对不可哈希的非法取值（如 list）同样落
# 到 ValueError，而不是 TypeError。
STRATEGY_PIPELINE: str = "pipeline"
STRATEGIES: tuple[str, ...] = (STRATEGY_PIPELINE,)

# ---- v2 策略化词表（闭环策略化 2026-12-23，spec
# docs/superpowers/specs/2026-12-23-closed-strategy-refactor-design.md）----
# 召回六策略：full 全量（退化模式）/ vector_global 向量全局 /
# vector_per_dir 向量分目录 / llm_global LLM 全局（无 reason 契约）/
# llm_per_dir LLM 分目录（共享配额）/ generate 生成式（实验判负，仅可选）。
RECALL_FULL: str = "full"
RECALL_VECTOR_GLOBAL: str = "vector_global"
RECALL_VECTOR_PER_DIR: str = "vector_per_dir"
RECALL_LLM_GLOBAL: str = "llm_global"
RECALL_LLM_PER_DIR: str = "llm_per_dir"
RECALL_GENERATE: str = "generate"
RECALL_STRATEGIES: tuple[str, ...] = (
    RECALL_FULL, RECALL_VECTOR_GLOBAL, RECALL_VECTOR_PER_DIR,
    RECALL_LLM_GLOBAL, RECALL_LLM_PER_DIR, RECALL_GENERATE)
# 挂载池供给规则（spec §5.7/§12 定案 1）：挂载级候选只由向量召回产出。
VECTOR_RECALL_TYPES: tuple[str, ...] = (RECALL_VECTOR_GLOBAL,
                                        RECALL_VECTOR_PER_DIR)
# 排序两策略：relevance_est 相关性估计（现 Srel→门控→Sevi→Sf 链）/
# llm_rank LLM 重排（带 reason——去 reason 拒答 27.5% 且 P 显著降）。
RANK_RELEVANCE_EST: str = "relevance_est"
RANK_LLM_RANK: str = "llm_rank"
# rerank_model：网关交叉编码器重排腿（2026-12-24，POST /rerank 连续分）
RANK_RERANK_MODEL: str = "rerank_model"
RERANK_MODEL_DEFAULT: str = "Qwen3-Rerank-4B"
# recall_order：召回序直通（2026-12-28 对照臂）——零排序调用，最终输出
# = 召回池原序前 max_tags；须单独使用（不参与 RRF/weighted 融合）。
RANK_RECALL_ORDER: str = "recall_order"
RANK_STRATEGIES: tuple[str, ...] = (RANK_RELEVANCE_EST, RANK_LLM_RANK,
                                    RANK_RERANK_MODEL, RANK_RECALL_ORDER)
# llm_rank 腿参数（统一比较式重排腿 2026-12-25）：input_domain 输入域
# （gated=组合 relevance_est 时吃过门序、单独使用无门控前提=全池——
# legacy 语义；pool=恒全召回池，独立于相关性估计）；criterion 判据
# （relevance=内容相关，REF 口径；audience=观众认可，12-20 比较式 spike
# 判据）；top_k 输出条数上限（REF 口径 20 进 RRF；统一腿实验格 10）。
# 仅 llm_rank 腿消费全部三参（rerank_model 只消费 input_domain；
# relevance_est 无参）。缺省三值 = REF 逐字节复现红线。
RANK_INPUT_GATED: str = "gated"
RANK_INPUT_POOL: str = "pool"
RANK_INPUT_DOMAINS: tuple[str, ...] = (RANK_INPUT_GATED, RANK_INPUT_POOL)
RANK_CRITERION_RELEVANCE: str = "relevance"
RANK_CRITERION_AUDIENCE: str = "audience"
RANK_CRITERIA: tuple[str, ...] = (RANK_CRITERION_RELEVANCE,
                                  RANK_CRITERION_AUDIENCE)
RANK_LLM_RANK_TOP_K: int = 20
# 融合策略词表（加权融合 2026-12-26）：rrf=RRF 名次融合（缺省，参数走
# ranking 组既有 rrf_k 键——不落 Spec）；weighted=加权分数融合
# （score=Σ w_i·s_i，Sf 为主分槽位；缺省权重表 双腿 sf0.9/其余0.1、
# 三腿 sf0.8/其余各0.1——拍板 2026-12-26）。
FUSION_RRF: str = "rrf"
FUSION_WEIGHTED: str = "weighted"
FUSION_TYPES: tuple[str, ...] = (FUSION_RRF, FUSION_WEIGHTED)
# 保留策略：global 全局保留（纯 top-M，实验"去保底"口径）/
# per_dir 分目录保留（现 global_select 有效目录保底原样）。
RETENTION_GLOBAL: str = "global"
RETENTION_PER_DIR: str = "per_dir"
RETENTIONS: tuple[str, ...] = (RETENTION_GLOBAL, RETENTION_PER_DIR)

# ---- prompt 变体参数（弱模型提升实验 2026-12-29）----
# 召回腿 prompt：仅 llm_global 腿消费（其余策略条目可携带不消费——
# llm_rank 三参数同款纪律）。emotion_synonym = 情感氛围近义消歧：选择
# 标准段换 DIRECT_STAND_EMO_SYNONYM（情绪多维并存，情感氛围目录豁免
# 「含义重复只保留一个」——2df6 badcase：情感 rel8 的 58 个 miss 全部
# 为纯池漏，单情绪选择所致）。
RECALL_PROMPT_DEFAULT: str = "default"
RECALL_PROMPT_EMO_SYNONYM: str = "emotion_synonym"
RECALL_PROMPTS: tuple[str, ...] = (RECALL_PROMPT_DEFAULT,
                                   RECALL_PROMPT_EMO_SYNONYM)
# relevance 腿 prompt（scorer 组）：genre = 题材类型目录附加判定细则
# 拼入评分标准（题材不互斥、明确成立即 4——2df6 gate 误杀题材 rel8
# 47 个、app=3 占 33 个，reason 同型「明确存在但非主导题材被拦」）。
SCORER_REL_PROMPT_DEFAULT: str = "default"
SCORER_REL_PROMPT_GENRE: str = "genre"
SCORER_REL_PROMPTS: tuple[str, ...] = (SCORER_REL_PROMPT_DEFAULT,
                                       SCORER_REL_PROMPT_GENRE)

# 质量档（拍板 9：评测缺省与生产链回落均为质量档）——由 resolve_eval_config
# 与 from_settings 两个入口注入；裸数据类缺省恒 legacy（recall_strategies
# =None）——直构 config 的存量调用方零漂移（T1 裁决）。
RRF_K_DEFAULT: int = 60


@dataclass(frozen=True)
class RecallStrategySpec:
    """召回策略条目：type 词表见 RECALL_STRATEGIES；top_k 供
    vector_global/llm_global/llm_per_dir（K）使用，full/generate 忽略。
    prompt 供 llm_global 腿选择提示词变体（词表见 RECALL_PROMPTS，
    缺省 default=REF 口径；其余策略条目可携带不消费）。"""

    type: str
    top_k: int = 50
    prompt: str = RECALL_PROMPT_DEFAULT


@dataclass(frozen=True)
class RankStrategySpec:
    """排序策略条目：type 词表见 RANK_STRATEGIES（relevance_est 参数走
    ranking 组既有键）。llm_rank 腿三参数（统一比较式重排腿 2026-12-25）：
    input_domain/criterion/top_k，词表见 RANK_INPUT_DOMAINS /
    RANK_CRITERIA、缺省 gated/relevance/20；其余腿忽略（rerank_model
    只消费 input_domain）。"""

    type: str
    input_domain: str = RANK_INPUT_GATED
    criterion: str = RANK_CRITERION_RELEVANCE
    top_k: int = RANK_LLM_RANK_TOP_K


@dataclass(frozen=True)
class FusionSpec:
    """融合策略条目（加权融合 2026-12-26）：仅 weighted 落 Spec——
    weights 为参与排序策略 → 权重映射（None=按在场策略集落缺省表；
    落定后键集恰为在场策略、和=1，由 `_finalize_fusion` 收口）。
    RRF 缺省恒 `config.ranking_fusion=None`（参数走既有 rrf_k 键）。"""

    type: str
    weights: dict[str, float] | None = None


def parse_weight_triple(raw: str, name: str) -> tuple[float, float, float]:
    """逗号串 → 归一化三权重（三非负数、和>0、按和归一化）。

    settings（closed_confidence_weights）与评测
    起跑 partial 的权重串共用此口径（单一解析源，"3,3,4" 与
    "0.3,0.3,0.4" 等价）。非法输入（非三数/负数/和零/非数字/NaN-Inf
    分量）抛 ValueError，消息含 `name`（字段名）与原文，调用方据此报
    带字段名的配置错误。NaN 的比较恒 False 会绕过负数/和零检查、Inf
    归一化产出 0/NaN 权重——isfinite 守卫是该入口对非受信请求的加固
    （closed-run-config Task 5）。
    """
    try:
        values = [float(part) for part in raw.split(",") if part.strip()]
    except ValueError as exc:
        raise ValueError(f"{name} 无法解析为数字: {raw!r}") from exc
    if (len(values) != 3 or any(v < 0 for v in values)
            or sum(values) <= 0
            or any(not math.isfinite(v) for v in values)):
        raise ValueError(
            f"{name} 需为三个非负数（逗号分隔、和>0），当前: {raw!r}")
    total = sum(values)
    return (values[0] / total, values[1] / total, values[2] / total)


@dataclass(frozen=True)
class ClosedRunConfig:
    """闭环 run 级配置快照（起跑一次解析，run 内恒定）。

    字段缺省 = 评测链缺省形态（confidence_enabled=False 是 D1 裁决的
    评测缺省，非 settings 开关现值；relevance_batch / scorer_evi_weights
    同属评测缺省常量，无 settings 字段）；生产链回落形态见 `from_settings`。
    权重字段为归一化三元组（和=1，`parse_weight_triple` 产出）。scorer
    臂选择字段已退役（Phase 5，2026-12-16）——v5 恒走，臂值只在 meta
    留痕（`meta_config` 恒写 "v5" 常量）。target_scopes（scope-
    unification 2026-12，粒度选择）为评测请求字段：None=全三级
    （content/scene/character），生产链回落形态恒 None。strategy（打标
    策略）为评测请求字段：pipeline（多腿打分，缺省；direct 已于
    2026-12-29 退役移出词表），词表见 `STRATEGIES`；生产链回落形态
    恒 pipeline。
    """

    recall_mode: str = "per_dir"
    recall_multiplier: int = 5
    recall_per_dir_cap: int = 50
    batch_size: int = 5
    frame_budget: int = 10
    generate_recall: bool = False
    generate_recall_count: int = 20
    generate_recall_min_cos: float = 0.45
    recall_lambda: int = 6
    recall_top_k: int = 50
    max_tags: int = _MAX_TAGS
    selection_threshold: float = 0.5
    sf_weights: tuple[float, float, float] = _SF_WEIGHTS
    gate_threshold: float = _GATE_THRESHOLD
    confidence_enabled: bool = False
    confidence_weights: tuple[float, float, float] = (0.45, 0.30, 0.25)
    confidence_variance_tolerance: float = 0.2
    confidence_fusion_j: float = 0.5
    relevance_batch: int = _RELEVANCE_BATCH
    scorer_evi_weights: tuple[float, float, float] = _SCORER_EVI_WEIGHTS
    # relevance 腿 prompt 变体（弱模型提升实验 2026-12-29）：词表见
    # SCORER_REL_PROMPTS，缺省 default=REF 口径；无 settings 字段
    relevance_prompt: str = SCORER_REL_PROMPT_DEFAULT
    # 粒度选择（scope-unification 2026-12）：评测请求字段，None=全三级
    # （content/scene/character）；生产链无此配置（from_settings 不读）
    target_scopes: tuple[str, ...] | None = None
    # 打标策略：评测请求字段，pipeline=多腿打分（缺省）；direct 已退役
    # （2026-12-29），旧 meta 重建按 plain str 字段直通；生产链无此配置
    # （from_settings 不设，取数据类缺省——恒 pipeline）
    strategy: str = STRATEGY_PIPELINE
    # ---- v2 策略化字段（闭环策略化 2026-12-23）----
    # 裸缺省 = legacy（None）：v1 逐字节红线（旧 run 重试、直构 config 的
    # 存量测试零漂移）。质量档由 resolve_eval_config / from_settings 注入
    # （T1 裁决——spec §7 只约束两个入口的缺省）。
    config_version: int = 1
    recall_strategies: tuple[RecallStrategySpec, ...] | None = None
    ranking_strategies: tuple[RankStrategySpec, ...] | None = None
    retention: str = RETENTION_GLOBAL
    rrf_k: int = RRF_K_DEFAULT
    # rerank_model 腿模型名（rerank 排序策略 2026-12-24；仅该腿消费）
    rank_rerank_model: str = RERANK_MODEL_DEFAULT
    # 融合策略（加权融合 2026-12-26）：None=RRF 缺省（REF 逐字节红线——
    # 裸缺省数据类与质量档均不落 weighted）；评测请求字段
    ranking_fusion: FusionSpec | None = None
    # 片内锚点级并发（闭环片内并发 2026-12）：场景/角色锚点并行打分的
    # 最大工作数；1 = 串行零漂移。生产链 from_settings 读 settings 现值，
    # 评测链 resolve_eval_config 组内可覆盖（ranking 组 inner_concurrency
    # 键），v1 旧 meta 缺该键读侧 .get 兜底缺省 4。>1 时挂载池两段式
    # 并发（producer v20）：先全锚点 relevance，再 (锚点×证据腿) 批作业。
    inner_concurrency: int = 4


def from_settings(settings) -> ClosedRunConfig:
    """生产链回落形态：按 settings 现值构造 resolved 快照。

    - settings 回落字段直取现值；两个权重串经 `parse_weight_triple`
      归一（与 settings 的 closed_*_weight_values property 同源同错）；
    - sf_weights / gate_threshold / max_tags 恒常量（生产链硬编码
      不动，无 settings 字段）；
    - relevance_batch / scorer_evi_weights 恒常量（无 settings 字段）；
    - confidence_enabled 跟 settings.closed_confidence_enabled（区别
      于评测缺省 False）；
    - strategy 不设（数据类缺省 pipeline——生产链恒多腿打分，无
      settings 字段）。
    """
    return ClosedRunConfig(
        recall_mode=settings.closed_recall_mode,
        recall_multiplier=settings.closed_recall_multiplier,
        recall_per_dir_cap=settings.closed_recall_per_dir_cap,
        batch_size=settings.closed_batch_size,
        frame_budget=settings.closed_frame_budget,
        generate_recall=settings.closed_generate_recall,
        generate_recall_count=settings.closed_generate_recall_count,
        generate_recall_min_cos=settings.closed_generate_recall_min_cos,
        recall_lambda=settings.closed_recall_lambda,
        recall_top_k=settings.recall_top_k_per_type,
        max_tags=_MAX_TAGS,
        selection_threshold=settings.closed_selection_threshold,
        sf_weights=_SF_WEIGHTS,
        gate_threshold=_GATE_THRESHOLD,
        confidence_enabled=settings.closed_confidence_enabled,
        confidence_weights=parse_weight_triple(
            settings.closed_confidence_weights, "closed_confidence_weights"),
        confidence_variance_tolerance=(
            settings.closed_confidence_variance_tolerance),
        confidence_fusion_j=settings.closed_confidence_fusion_j,
        # ---- v2 策略化（拍板 9：生产链回落形态=质量档；v1 留痕字段不读
        # v2 语义）----
        config_version=2,
        recall_strategies=_QUALITY_RECALL,
        ranking_strategies=_QUALITY_RANKING,
        retention=RETENTION_GLOBAL,
        rrf_k=RRF_K_DEFAULT,
        rank_rerank_model=settings.closed_rank_rerank_model,
        inner_concurrency=settings.closed_inner_concurrency,
    )


def config_for_spec(spec) -> ClosedRunConfig:
    """spec 的闭环配置：`spec.closed_config` 非 None 原样返回（起跑定格
    快照语义），否则 `from_settings(get_settings())`（生产链回落）。

    settings 延迟 import（函数内）——settings 的权重 property 反向引用
    本模块的 `parse_weight_triple`，顶层 import 会成环（同 settings.py
    `tag_value_weights` 先例）。
    """
    closed_config = getattr(spec, "closed_config", None)
    if closed_config is not None:
        return closed_config
    from tagplatform.settings import get_settings

    return from_settings(get_settings())


# 质量档清单（拍板 9）：召回 [向量全局+LLM全局]、排序 [相关性估计+LLM排序]。
_QUALITY_RECALL: tuple[RecallStrategySpec, ...] = (
    RecallStrategySpec(RECALL_VECTOR_GLOBAL),
    RecallStrategySpec(RECALL_LLM_GLOBAL))
_QUALITY_RANKING: tuple[RankStrategySpec, ...] = (
    RankStrategySpec(RANK_RELEVANCE_EST), RankStrategySpec(RANK_LLM_RANK))


def _parse_recall_specs(raw) -> tuple[RecallStrategySpec, ...] | None:
    """recall 组 strategies → Spec 元组；None=未覆盖（入口注入质量档），
    空清单/词表外 ValueError（拼错的策略名不得静默当缺省）。"""
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) == 0:
        raise ValueError("recall.strategies 需为非空策略清单")
    out: list[RecallStrategySpec] = []
    for item in raw:
        entry = item if isinstance(item, dict) else {}
        kind = entry.get("type")
        if kind not in RECALL_STRATEGIES:
            raise ValueError(
                f"召回策略 type 需为 {'/'.join(RECALL_STRATEGIES)}，"
                f"当前: {kind!r}")
        top_k = entry.get("top_k")
        if top_k is not None:
            top_k = int(top_k)
            if top_k < 1:
                raise ValueError(f"召回策略 top_k 需 ≥1，当前: {top_k!r}")
        prompt = entry.get("prompt")
        if prompt is not None and prompt not in RECALL_PROMPTS:
            raise ValueError(
                f"召回策略 prompt 需为 {'/'.join(RECALL_PROMPTS)}，"
                f"当前: {prompt!r}")
        out.append(RecallStrategySpec(
            kind, 50 if top_k is None else top_k,
            RECALL_PROMPT_DEFAULT if prompt is None else prompt))
    return tuple(out)


def _parse_rank_specs(raw) -> tuple[RankStrategySpec, ...] | None:
    """ranking 组 strategies → Spec 元组；语义同 _parse_recall_specs。
    llm_rank 条目可带 input_domain/criterion/top_k（词表外/值非法
    ValueError——拼错的参数名不得静默当缺省）。"""
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) == 0:
        raise ValueError("ranking.strategies 需为非空策略清单")
    out: list[RankStrategySpec] = []
    for item in raw:
        entry = item if isinstance(item, dict) else {}
        kind = entry.get("type")
        if kind not in RANK_STRATEGIES:
            raise ValueError(
                f"排序策略 type 需为 {'/'.join(RANK_STRATEGIES)}，"
                f"当前: {kind!r}")
        # 直通仅 type 有效（2026-12-28 收尾裁定）：参数不消费也不静默
        # 忽略——带参数多为拼错意图，词表纪律要求显式报错
        if (kind == RANK_RECALL_ORDER and any(
                entry.get(k) is not None
                for k in ("input_domain", "criterion", "top_k"))):
            raise ValueError(
                f"排序策略 {kind} 仅 type 有效：不消费"
                " input_domain/criterion/top_k")
        input_domain = entry.get("input_domain")
        if (input_domain is not None
                and input_domain not in RANK_INPUT_DOMAINS):
            raise ValueError(
                f"排序策略 input_domain 需为 "
                f"{'/'.join(RANK_INPUT_DOMAINS)}，当前: {input_domain!r}")
        criterion = entry.get("criterion")
        if criterion is not None and criterion not in RANK_CRITERIA:
            raise ValueError(
                f"排序策略 criterion 需为 {'/'.join(RANK_CRITERIA)}，"
                f"当前: {criterion!r}")
        top_k = entry.get("top_k")
        if top_k is not None:
            top_k = int(top_k)
            if top_k < 1:
                raise ValueError(f"排序策略 top_k 需 ≥1，当前: {top_k!r}")
        out.append(RankStrategySpec(
            kind,
            RANK_INPUT_GATED if input_domain is None else input_domain,
            RANK_CRITERION_RELEVANCE if criterion is None else criterion,
            RANK_LLM_RANK_TOP_K if top_k is None else top_k))
    return tuple(out)


def _default_fusion_weights(present: tuple[str, ...]) -> dict[str, float]:
    """加权融合缺省权重表（拍板 2026-12-26）：双腿 sf0.9/其余0.1、三腿
    sf0.8/其余各0.1——sf 为主分槽位恒最高。权重取字面十进制值（不做
    「1−sf」减法派生，避免浮点尾差破坏 meta 留痕字节稳定）。"""
    sf_w = 0.8 if len(present) > 2 else 0.9
    return {s: (sf_w if s == RANK_RELEVANCE_EST else 0.1)
            for s in present}


def _parse_fusion_spec(raw) -> FusionSpec | None:
    """ranking.fusion → FusionSpec；None/缺键 = RRF 缺省（不落 Spec）。
    type=rrf 同缺省归一 None（rrf 参数走既有 rrf_k 键）；type=weighted
    解析 weights（None=按在场策略落缺省表；dict 值域 (0,1] 词表键校验）
    ——和=1 与在场集一致性需 ranking_specs，在 resolve_eval_config /
    _config_from_meta_v2 共用的 `_finalize_fusion` 收口。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("ranking.fusion 需为对象")
    kind = raw.get("type")
    if kind == FUSION_RRF:
        return None
    if kind != FUSION_WEIGHTED:
        raise ValueError(
            f"融合策略 type 需为 {'/'.join(FUSION_TYPES)}，"
            f"当前: {kind!r}")
    weights_raw = raw.get("weights")
    if weights_raw is None:
        return FusionSpec(FUSION_WEIGHTED)
    if not isinstance(weights_raw, dict):
        raise ValueError("融合策略 weights 需为对象")
    weights: dict[str, float] = {}
    for key, value in weights_raw.items():
        if key not in RANK_STRATEGIES:
            raise ValueError(
                f"融合策略 weights 键需为 {'/'.join(RANK_STRATEGIES)}，"
                f"当前: {key!r}")
        value = float(value)
        if not (math.isfinite(value) and 0 < value <= 1):
            raise ValueError(
                f"融合策略权重需 ∈ (0,1]，当前: {key}={value!r}")
        weights[key] = value
    return FusionSpec(FUSION_WEIGHTED, weights)


def _finalize_fusion(fusion: FusionSpec | None,
                     present: tuple[str, ...]) -> FusionSpec | None:
    """加权融合落定（resolve 与 meta 重建共用）：需 ≥2 路排序策略且
    relevance_est 在场（sf 为主分槽位）；None 权重 → 缺省表；显式权重
    键集须恰为在场策略、和=1（浮点容差——"0.8+0.1+0.1" 款式）。"""
    if fusion is None:
        return None
    if len(present) < 2 or RANK_RELEVANCE_EST not in present:
        raise ValueError(
            "加权融合需组合相关性估计与至少两路排序策略（sf 为主分槽位）")
    weights = fusion.weights
    if weights is None:
        weights = _default_fusion_weights(present)
    else:
        if set(weights) != set(present):
            raise ValueError(
                "加权融合 weights 键集须与在场排序策略一致（"
                f"{'/'.join(present)}），当前: {'/'.join(sorted(weights))}")
        total = sum(weights.values())
        if not math.isclose(total, 1.0, abs_tol=1e-9):
            raise ValueError(f"加权融合权重和须为 1，当前: {total!r}")
    return FusionSpec(FUSION_WEIGHTED, weights)


def resolve_eval_config(settings, partial: dict | None) -> ClosedRunConfig:
    """评测起跑解析（v2 策略化，2026-12-23）：partial 为嵌套组形状——

    - `recall`：{strategies: [{type, top_k?}], multiplier?, per_dir_cap?,
      batch_size?, frame_budget?}；
    - `ranking`：{strategies: [{type, input_domain?, criterion?, top_k?}]
      （input_domain/criterion/top_k 为 llm_rank 腿参数，2026-12-25）,
      retention?, rrf_k?, max_tags?, selection_threshold?, sf_weights?,
      gate_threshold?}；
    - `confidence` / `scorer` / `target_scopes` / `strategy` 沿用原键形
      （组内 None/缺键=未覆盖；0/false 显式值生效）。

    策略清单缺省=质量档（拍板 9）；词表外/空清单 ValueError。交叉校验
    （ValueError → 编排层 400）：粒度含挂载级须有向量召回策略（挂载池
    供给规则，spec §12 定案 1）；置信度开启须排序含 relevance_est
    （spec §12 定案 3）。v1 扁平键（recall_mode 等）已随 v2 退役——
    请求层 extra=forbid 对旧客户端 422（预期破坏，spec §6 裁决）；
    resolve 层组内未知键仍忽略（纵深）。
    """
    overrides = partial or {}

    def group(key: str) -> dict:
        value = overrides.get(key)
        return value if isinstance(value, dict) else {}

    recall_g = group("recall")
    ranking_g = group("ranking")
    confidence_g = group("confidence")
    scorer_g = group("scorer")

    # 打标策略（顶层键沿用）：词表外显式报错（不静默回落缺省——拼错的
    # 策略名若被当成缺省，起跑的就不是用户要的那个对照臂）
    strategy = overrides.get("strategy")
    if strategy is not None and strategy not in STRATEGIES:
        raise ValueError(
            f"strategy 需为 pipeline，当前: {strategy!r}")

    recall_specs = _parse_recall_specs(recall_g.get("strategies"))
    ranking_specs = _parse_rank_specs(ranking_g.get("strategies"))
    retention = ranking_g.get("retention")
    if retention is not None and retention not in RETENTIONS:
        raise ValueError(
            f"retention 需为 {'/'.join(RETENTIONS)}，当前: {retention!r}")
    rrf_k = ranking_g.get("rrf_k")
    if rrf_k is not None:
        rrf_k = int(rrf_k)
        if rrf_k < 1:
            raise ValueError(f"rrf_k 需 ≥1，当前: {rrf_k!r}")

    # 交叉校验一（挂载池供给，spec §12 定案 1）：粒度含挂载级且召回无
    # 向量策略 → 拒绝（挂载级候选只由向量召回产出——LLM/全量召回候选域
    # 仅内容级标签，纯 LLM 召回会让挂载池静默空产出）
    scopes = overrides.get("target_scopes")
    if (recall_specs is not None and scopes
            and any(s in ("scene", "character") for s in scopes)
            and not any(s.type in VECTOR_RECALL_TYPES
                        for s in recall_specs)):
        raise ValueError(
            "粒度含挂载级时召回策略须包含向量策略（挂载级标签由向量召回供给）")
    # 交叉校验二（置信度依赖，spec §12 定案 3）：置信度开启且排序无
    # relevance_est → 拒绝（置信度链融合 Sevi，结构性依赖相关性估计腿）
    enabled = confidence_g.get("enabled")
    if (enabled and ranking_specs is not None
            and all(s.type != RANK_RELEVANCE_EST for s in ranking_specs)):
        raise ValueError(
            "排序策略不含相关性估计时不支持置信度计算，请关闭后重试")
    # 交叉校验三（统一腿 2026-12-26）：llm_rank input_domain=gated 需
    # 组合 relevance_est——无门控时 "gated" 只是 legacy 提示词口径
    # （#7 语义），新请求一律显式 pool；解析后判定（缺省回填同罚）。
    # rerank_model 不约束（同吃 input_domain 但无提示词语义）；旧 run
    # retry 走 config_from_meta 不经本校验（#7 原地续跑保真）。
    if ranking_specs is not None and all(
            s.type != RANK_RELEVANCE_EST for s in ranking_specs):
        if any(s.type == RANK_LLM_RANK and s.input_domain == RANK_INPUT_GATED
               for s in ranking_specs):
            raise ValueError(
                "llm_rank input_domain=gated 需组合相关性估计"
                "（无门控时请用 pool）")

    # 交叉校验五（召回序直通 2026-12-28）：recall_order 须单独使用
    # （直通无分数语义，进 RRF/weighted 融合无意义）；per_dir 保留不
    # 适用（阈值语义依赖排序分数）；挂载级粒度拒绝（挂载打分段是独立
    # LLM 调用，破坏单调用对照语义）。置信度（校验二）与 weighted
    # （校验四）对直通的拒绝是既有逻辑的自然结果，不新增。
    if ranking_specs is not None and any(
            s.type == RANK_RECALL_ORDER for s in ranking_specs):
        if len(ranking_specs) > 1:
            raise ValueError(
                "召回序直通须单独使用，不与其他排序策略组合")
        if retention == RETENTION_PER_DIR:
            raise ValueError(
                "召回序直通须单独使用：per_dir 分目录保留不适用"
                "（阈值语义依赖排序分数）")
        if scopes and any(s in ("scene", "character") for s in scopes):
            raise ValueError(
                "召回序直通不适用挂载级粒度（挂载池打分段是独立 LLM"
                " 调用，破坏单调用对照语义）")

    # 交叉校验四（加权融合 2026-12-26）：weighted 需 ≥2 路排序策略且
    # relevance_est 在场；权重和=1、键集=在场策略（缺省表按在场集落）。
    fusion_spec = _finalize_fusion(
        _parse_fusion_spec(ranking_g.get("fusion")),
        tuple(s.type for s in (ranking_specs if ranking_specs is not None
                               else _QUALITY_RANKING)))

    sf_raw = ranking_g.get("sf_weights")
    confidence_raw = confidence_g.get("weights")
    scorer_evi_raw = scorer_g.get("scorer_evi_weights")
    rel_prompt = scorer_g.get("relevance_prompt")
    if rel_prompt is not None and rel_prompt not in SCORER_REL_PROMPTS:
        raise ValueError(
            f"relevance_prompt 需为 {'/'.join(SCORER_REL_PROMPTS)}，"
            f"当前: {rel_prompt!r}")

    def pick(source: dict, key: str, fallback):
        """组内覆盖取值：None = 未覆盖 → fallback（0/false 显式生效）。"""
        value = source.get(key)
        return fallback if value is None else value

    return ClosedRunConfig(
        # v1 留痕字段：mode/生成腿/λ/top_k 恒取 settings 现值（v2 meta
        # 组内照记——D4 生效值全集；v1 重建亦由 meta 回填）。generate
        # 开关在 v2 由策略清单表达，此处仅留痕。
        recall_mode=settings.closed_recall_mode,
        recall_multiplier=pick(recall_g, "multiplier",
                               settings.closed_recall_multiplier),
        recall_per_dir_cap=pick(recall_g, "per_dir_cap",
                                settings.closed_recall_per_dir_cap),
        batch_size=pick(recall_g, "batch_size", settings.closed_batch_size),
        frame_budget=pick(recall_g, "frame_budget",
                          settings.closed_frame_budget),
        generate_recall=settings.closed_generate_recall,
        generate_recall_count=settings.closed_generate_recall_count,
        generate_recall_min_cos=settings.closed_generate_recall_min_cos,
        recall_lambda=settings.closed_recall_lambda,
        recall_top_k=settings.recall_top_k_per_type,
        max_tags=pick(ranking_g, "max_tags", _MAX_TAGS),
        selection_threshold=pick(ranking_g, "selection_threshold",
                                 settings.closed_selection_threshold),
        sf_weights=(parse_weight_triple(sf_raw, "sf_weights")
                    if sf_raw is not None else _SF_WEIGHTS),
        gate_threshold=pick(ranking_g, "gate_threshold", _GATE_THRESHOLD),
        # 例外一（D1）：confidence_enabled 评测缺省 False，不回落 settings
        confidence_enabled=(enabled if enabled is not None else False),
        confidence_weights=(parse_weight_triple(confidence_raw, "weights")
                            if confidence_raw is not None
                            else parse_weight_triple(
                                settings.closed_confidence_weights,
                                "closed_confidence_weights")),
        confidence_variance_tolerance=pick(
            confidence_g, "variance_tolerance",
            settings.closed_confidence_variance_tolerance),
        confidence_fusion_j=pick(confidence_g, "fusion_j",
                                 settings.closed_confidence_fusion_j),
        # scorer 组两字段（closed-scorer phase1/2）：无 settings 回落，
        # 缺省即常量；relevance_batch 直传、scorer_evi_weights 串归一；
        # relevance_prompt 变体（弱模型提升实验 2026-12-29）同口径
        relevance_batch=pick(scorer_g, "relevance_batch", _RELEVANCE_BATCH),
        relevance_prompt=(rel_prompt if rel_prompt is not None
                          else SCORER_REL_PROMPT_DEFAULT),
        scorer_evi_weights=(
            parse_weight_triple(scorer_evi_raw, "scorer_evi_weights")
            if scorer_evi_raw is not None else _SCORER_EVI_WEIGHTS),
        # 粒度选择（scope-unification 2026-12）：无 settings 回落——
        # 缺键/None/空 list → None（全三级口径），list → tuple 定格
        target_scopes=(
            tuple(v) if (v := overrides.get("target_scopes")) else None),
        strategy=strategy if strategy is not None else STRATEGY_PIPELINE,
        # ---- v2 策略化（缺省=质量档，拍板 9）----
        config_version=2,
        recall_strategies=(recall_specs if recall_specs is not None
                           else _QUALITY_RECALL),
        ranking_strategies=(ranking_specs if ranking_specs is not None
                            else _QUALITY_RANKING),
        retention=retention if retention is not None else RETENTION_GLOBAL,
        rrf_k=rrf_k if rrf_k is not None else RRF_K_DEFAULT,
        rank_rerank_model=pick(ranking_g, "rerank_model",
                               settings.closed_rank_rerank_model),
        ranking_fusion=fusion_spec,
        # 片内并发（闭环片内并发 2026-12）：ranking 组可覆盖，缺省
        # settings 现值
        inner_concurrency=pick(ranking_g, "inner_concurrency",
                               settings.closed_inner_concurrency),
    )


def _weights_str(weights: tuple[float, float, float]) -> str:
    """归一化三元组 → 逗号串（最短十进制表示，"0.2,0.5,0.3" 款式）。"""
    return ",".join(str(w) for w in weights)


def meta_config(config: ClosedRunConfig) -> dict:
    """D4 生效值全集：v2（`recall_strategies` 非 None）落 `version: 2` +
    recall/ranking 组带 strategies（v1 留痕键全量保留，事后归因不翻部署
    记录）；legacy（v1 重建）落现 v1 形状、无 version 键（读侧以 version
    缺省识别 legacy——`config_from_meta` 同口径）。各组权重以归一化逗号串
    落（如 "0.2,0.5,0.3"，与 settings 款式一致）。scorer 组三键：臂值恒
    `_SCORER_ARM`（"v5"）常量留痕，另两键为生效值。
    """
    if config.recall_strategies is not None:
        ranking_meta: dict = {
            "strategies": [{"type": spec.type,
                            "input_domain": spec.input_domain,
                            "criterion": spec.criterion,
                            "top_k": spec.top_k}
                           for spec in (config.ranking_strategies or ())],
            "retention": config.retention,
            "rrf_k": config.rrf_k,
            "rank_rerank_model": config.rank_rerank_model,
            "max_tags": config.max_tags,
            "selection_threshold": config.selection_threshold,
            "sf_weights": _weights_str(config.sf_weights),
            "gate_threshold": config.gate_threshold,
            "inner_concurrency": config.inner_concurrency,
        }
        # 融合策略（加权融合 2026-12-26）：weighted 才落 fusion 键
        # （缺省 RRF 不落——旧 meta 形状零扰动）；权重键排序落（稳定字节）
        if config.ranking_fusion is not None:
            ranking_meta["fusion"] = {
                "type": config.ranking_fusion.type,
                "weights": dict(sorted(
                    config.ranking_fusion.weights.items())),
            }
        return {
            "version": 2,
            "target_scopes": (list(config.target_scopes)
                              if config.target_scopes else None),
            "strategy": config.strategy,
            "recall": {
                "strategies": [{"type": spec.type, "top_k": spec.top_k,
                                "prompt": spec.prompt}
                               for spec in config.recall_strategies],
                "mode": config.recall_mode,
                "multiplier": config.recall_multiplier,
                "per_dir_cap": config.recall_per_dir_cap,
                "batch_size": config.batch_size,
                "frame_budget": config.frame_budget,
                "generate_recall": config.generate_recall,
                "generate_recall_count": config.generate_recall_count,
                "generate_recall_min_cos": config.generate_recall_min_cos,
                "recall_lambda": config.recall_lambda,
                "recall_top_k_per_type": config.recall_top_k,
            },
            "ranking": ranking_meta,
            "confidence": {
                "enabled": config.confidence_enabled,
                "weights": _weights_str(config.confidence_weights),
                "variance_tolerance": config.confidence_variance_tolerance,
                "fusion_j": config.confidence_fusion_j,
            },
            "scorer": {
                "scorer": _SCORER_ARM,
                "relevance_batch": config.relevance_batch,
                "relevance_prompt": config.relevance_prompt,
                "evi_weights": _weights_str(config.scorer_evi_weights),
            },
        }
    return {
        "target_scopes": (list(config.target_scopes)
                          if config.target_scopes else None),
        "strategy": config.strategy,
        "recall": {
            "mode": config.recall_mode,
            "multiplier": config.recall_multiplier,
            "per_dir_cap": config.recall_per_dir_cap,
            "batch_size": config.batch_size,
            "frame_budget": config.frame_budget,
            "generate_recall": config.generate_recall,
            "generate_recall_count": config.generate_recall_count,
            "generate_recall_min_cos": config.generate_recall_min_cos,
            "recall_lambda": config.recall_lambda,
            "recall_top_k_per_type": config.recall_top_k,
        },
        "ranking": {
            "max_tags": config.max_tags,
            "selection_threshold": config.selection_threshold,
            "sf_weights": _weights_str(config.sf_weights),
            "gate_threshold": config.gate_threshold,
            "inner_concurrency": config.inner_concurrency,
        },
        "confidence": {
            "enabled": config.confidence_enabled,
            "weights": _weights_str(config.confidence_weights),
            "variance_tolerance": config.confidence_variance_tolerance,
            "fusion_j": config.confidence_fusion_j,
        },
        # 臂已退役（Phase 5）、恒 "v5" 留痕：键名与三键形状不变——
        # 前端 summary 读侧兼容（含旧 run 的 "legacy" 值照常渲染）、
        # 重试守卫按此识别（非 v5 → 拒）
        "scorer": {
            "scorer": _SCORER_ARM,
            "relevance_batch": config.relevance_batch,
            "evi_weights": _weights_str(config.scorer_evi_weights),
        },
    }


def config_from_meta(recorded: dict) -> ClosedRunConfig:
    """`meta_config` 的逆映射（eval-retry 2026-12，spec §4.2）。

    v2（`version: 2`，闭环策略化 2026-12-23）：strategies/retention/rrf_k
    回填 + v1 留痕键回填——round-trip 与原 config 字段相等。legacy（无
    version 键，本字段引入前落盘的 run）：v1 键集回填 + 策略字段恒 None、
    `config_version=1`——旧 run 重试恒走 v1 兼容路径（Review Focus 2，
    不误入 v2）。两版本共用评分臂守卫（Phase 5，2026-12-16）：scorer 组
    缺失或臂值非 "v5" → ValueError（主守卫在 eval service.retry 的早期
    拒绝，此处是纵深防御）。其余组仍严格，组内键缺失即 KeyError。
    """
    scorer = recorded.get("scorer")
    if not isinstance(scorer, dict) or scorer.get("scorer") != _SCORER_ARM:
        raise ValueError(
            "legacy 评分臂已退役（2026-12-16 Phase 5），该 run 配置无法"
            "重建——请以 v5 臂重跑全量评测")
    if recorded.get("version") == 2:
        return _config_from_meta_v2(recorded)
    recall = recorded["recall"]
    ranking = recorded["ranking"]
    confidence = recorded["confidence"]
    return ClosedRunConfig(
        recall_mode=recall["mode"],
        recall_multiplier=recall["multiplier"],
        recall_per_dir_cap=recall["per_dir_cap"],
        batch_size=recall["batch_size"],
        frame_budget=recall["frame_budget"],
        generate_recall=recall["generate_recall"],
        generate_recall_count=recall["generate_recall_count"],
        generate_recall_min_cos=recall["generate_recall_min_cos"],
        recall_lambda=recall["recall_lambda"],
        recall_top_k=recall["recall_top_k_per_type"],
        max_tags=ranking["max_tags"],
        selection_threshold=ranking["selection_threshold"],
        sf_weights=parse_weight_triple(ranking["sf_weights"], "sf_weights"),
        gate_threshold=ranking["gate_threshold"],
        confidence_enabled=confidence["enabled"],
        confidence_weights=parse_weight_triple(
            confidence["weights"], "confidence_weights"),
        confidence_variance_tolerance=confidence["variance_tolerance"],
        confidence_fusion_j=confidence["fusion_j"],
        relevance_batch=scorer["relevance_batch"],
        relevance_prompt=scorer.get("relevance_prompt",
                                    SCORER_REL_PROMPT_DEFAULT),
        scorer_evi_weights=parse_weight_triple(
            scorer["evi_weights"], "scorer_evi_weights"),
        target_scopes=(tuple(roles) if (roles := recorded.get("target_scopes"))
                       else None),
        strategy=recorded.get("strategy", STRATEGY_PIPELINE),
        # v1 meta 无该键（字段随片内并发引入）——.get 兜底缺省，
        # 与其余键的严格取键不同
        inner_concurrency=ranking.get("inner_concurrency", 4),
        config_version=1,
    )


def _config_from_meta_v2(recorded: dict) -> ClosedRunConfig:
    """v2 meta → ClosedRunConfig（`meta_config` v2 分支的逆映射）。"""
    recall = recorded["recall"]
    ranking = recorded["ranking"]
    confidence = recorded["confidence"]
    scorer = recorded["scorer"]
    ranking_specs = tuple(
        RankStrategySpec(
            entry["type"],
            entry.get("input_domain", RANK_INPUT_GATED),
            entry.get("criterion", RANK_CRITERION_RELEVANCE),
            entry.get("top_k", RANK_LLM_RANK_TOP_K))
        for entry in ranking["strategies"])
    return ClosedRunConfig(
        recall_mode=recall["mode"],
        recall_multiplier=recall["multiplier"],
        recall_per_dir_cap=recall["per_dir_cap"],
        batch_size=recall["batch_size"],
        frame_budget=recall["frame_budget"],
        generate_recall=recall["generate_recall"],
        generate_recall_count=recall["generate_recall_count"],
        generate_recall_min_cos=recall["generate_recall_min_cos"],
        recall_lambda=recall["recall_lambda"],
        recall_top_k=recall["recall_top_k_per_type"],
        max_tags=ranking["max_tags"],
        selection_threshold=ranking["selection_threshold"],
        sf_weights=parse_weight_triple(ranking["sf_weights"], "sf_weights"),
        gate_threshold=ranking["gate_threshold"],
        confidence_enabled=confidence["enabled"],
        confidence_weights=parse_weight_triple(
            confidence["weights"], "confidence_weights"),
        confidence_variance_tolerance=confidence["variance_tolerance"],
        confidence_fusion_j=confidence["fusion_j"],
        relevance_batch=scorer["relevance_batch"],
        relevance_prompt=scorer.get("relevance_prompt",
                                    SCORER_REL_PROMPT_DEFAULT),
        scorer_evi_weights=parse_weight_triple(
            scorer["evi_weights"], "scorer_evi_weights"),
        target_scopes=(tuple(roles) if (roles := recorded.get("target_scopes"))
                       else None),
        strategy=recorded.get("strategy", STRATEGY_PIPELINE),
        config_version=2,
        recall_strategies=tuple(
            RecallStrategySpec(
                entry["type"],
                entry["top_k"] if entry.get("top_k") is not None else 50,
                entry.get("prompt", RECALL_PROMPT_DEFAULT))
            for entry in recall["strategies"]),
        ranking_strategies=ranking_specs,
        retention=ranking.get("retention", RETENTION_GLOBAL),
        rrf_k=ranking.get("rrf_k", RRF_K_DEFAULT),
        rank_rerank_model=ranking.get("rank_rerank_model",
                                      RERANK_MODEL_DEFAULT),
        ranking_fusion=_finalize_fusion(
            _parse_fusion_spec(ranking.get("fusion")),
            tuple(s.type for s in ranking_specs)),
        inner_concurrency=ranking.get("inner_concurrency", 4),
    )
