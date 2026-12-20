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
strategy（整库直选对照臂 2026-12-20，打标策略，设计稿
docs/superpowers/specs/2026-12-20-closed-direct-select-design.md）无
settings 回落：取值见 `STRATEGIES`（pipeline=多腿打分，缺省；direct=
整库直选），缺键/None 同未覆盖，词表外 ValueError；生产链不起跑评测，
回落形态 `from_settings` 恒 pipeline——多腿打分管线因此零变化（兼容
红线：请求不带该键、留痕没有该键时一律按多腿打分处理）。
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

# 打标策略词表（整库直选对照臂 2026-12-20）：pipeline = 多腿打分（召回 →
# 相关性打分与门控 → 证据打分 → 加权排序选择，缺省）；direct = 整库直选
# （一次调用从全部可选标签里选出 Top-K，见 closed/direct_select 与
# producer 入口的策略分派）。无 settings 字段——只经评测起跑请求开启，
# 生产链回落形态恒 pipeline。词表用 tuple 而非 set：成员判定对不可哈希的
# 非法取值（如 list）同样落到 ValueError，而不是 TypeError。
STRATEGY_PIPELINE: str = "pipeline"
STRATEGY_DIRECT: str = "direct"
STRATEGIES: tuple[str, ...] = (STRATEGY_PIPELINE, STRATEGY_DIRECT)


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
    （content/scene/character），生产链回落形态恒 None。strategy（整库
    直选对照臂 2026-12-20）为打标策略：pipeline（多腿打分，缺省）/ direct
    （整库直选），词表见 `STRATEGIES`；同为评测请求字段，生产链回落形态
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
    # 粒度选择（scope-unification 2026-12）：评测请求字段，None=全三级
    # （content/scene/character）；生产链无此配置（from_settings 不读）
    target_scopes: tuple[str, ...] | None = None
    # 打标策略（整库直选对照臂 2026-12-20）：评测请求字段，pipeline=多腿
    # 打分（缺省）、direct=整库直选；生产链无此配置（from_settings 不设，
    # 取数据类缺省——恒 pipeline）
    strategy: str = STRATEGY_PIPELINE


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


def resolve_eval_config(settings, partial: dict | None) -> ClosedRunConfig:
    """评测起跑解析：partial（18 键请求字段名，契约见模块 docstring）
    覆盖 ?? settings 回落，一次定格成 resolved 快照。

    partial 取 None 视作未覆盖（0/false 是合法显式值）；partial 为
    None/空 → 全回落。例外（confidence_enabled ?? False、sf/gate/
    max_tags ?? 常量、target_scopes ?? None——无 settings 回落，None=
    全三级、strategy ?? pipeline——无 settings 回落）与权重串解析见模块
    docstring；非法权重串与词表外的 strategy 同为 ValueError 外抛
    （编排层 catch → 400 带参数名）。
    """
    overrides = partial or {}

    def pick(key: str, fallback):
        """partial 覆盖取值：None = 未覆盖 → fallback（0/false 有效）。"""
        value = overrides.get(key)
        return fallback if value is None else value

    sf_raw = overrides.get("sf_weights")
    confidence_raw = overrides.get("weights")
    scorer_evi_raw = overrides.get("scorer_evi_weights")
    # 打标策略：无 settings 回落，缺键/None → 多腿打分；词表外显式报错
    # （不静默回落缺省——拼错的策略名若被当成多腿打分，起跑的就不是
    # 用户要的那个对照臂）
    strategy = pick("strategy", STRATEGY_PIPELINE)
    if strategy not in STRATEGIES:
        raise ValueError(
            f"strategy 需为 pipeline 或 direct，当前: {strategy!r}")
    return ClosedRunConfig(
        recall_mode=pick("recall_mode", settings.closed_recall_mode),
        recall_multiplier=pick(
            "recall_multiplier", settings.closed_recall_multiplier),
        recall_per_dir_cap=pick(
            "recall_per_dir_cap", settings.closed_recall_per_dir_cap),
        batch_size=pick("batch_size", settings.closed_batch_size),
        frame_budget=pick("frame_budget", settings.closed_frame_budget),
        generate_recall=pick(
            "generate_recall", settings.closed_generate_recall),
        # 不可配但留痕（D3）：λ、生成腿 count/min_cos、global 臂 top_k
        # 恒取 settings 现值，不进 partial 键集
        generate_recall_count=settings.closed_generate_recall_count,
        generate_recall_min_cos=settings.closed_generate_recall_min_cos,
        recall_lambda=settings.closed_recall_lambda,
        recall_top_k=settings.recall_top_k_per_type,
        max_tags=pick("max_tags", _MAX_TAGS),
        selection_threshold=pick(
            "selection_threshold", settings.closed_selection_threshold),
        sf_weights=(parse_weight_triple(sf_raw, "sf_weights")
                    if sf_raw is not None else _SF_WEIGHTS),
        gate_threshold=pick("gate_threshold", _GATE_THRESHOLD),
        # 例外一（D1）：confidence_enabled 评测缺省 False，不回落 settings
        confidence_enabled=pick("enabled", False),
        confidence_weights=(parse_weight_triple(confidence_raw, "weights")
                            if confidence_raw is not None
                            else parse_weight_triple(
                                settings.closed_confidence_weights,
                                "closed_confidence_weights")),
        confidence_variance_tolerance=pick(
            "variance_tolerance",
            settings.closed_confidence_variance_tolerance),
        confidence_fusion_j=pick(
            "fusion_j", settings.closed_confidence_fusion_j),
        # scorer 组两字段（closed-scorer phase1/2；Phase 5 起臂选择键
        # 退役——v5 恒走，请求带 "scorer" 键在 API 层 422）：无 settings
        # 回落，缺省即常量；relevance_batch 直传、scorer_evi_weights
        # 串归一（组内键缺失则取常量缺省）
        relevance_batch=pick("relevance_batch", _RELEVANCE_BATCH),
        scorer_evi_weights=(
            parse_weight_triple(scorer_evi_raw, "scorer_evi_weights")
            if scorer_evi_raw is not None else _SCORER_EVI_WEIGHTS),
        # 粒度选择（scope-unification 2026-12）：无 settings 回落——
        # 缺键/None/空 list → None（全三级口径），list → tuple 定格
        target_scopes=(
            tuple(v) if (v := overrides.get("target_scopes")) else None),
        strategy=strategy,
    )


def _weights_str(weights: tuple[float, float, float]) -> str:
    """归一化三元组 → 逗号串（最短十进制表示，"0.2,0.5,0.3" 款式）。"""
    return ",".join(str(w) for w in weights)


def meta_config(config: ClosedRunConfig) -> dict:
    """D4 生效值全集：顶层 target_scopes / strategy 两键 + 四分组 dict（含
    不可配项的生效值），落 meta 的 `config` 键（请求覆盖 + 回落值，事后
    归因不翻部署记录）。

    顶层 target_scopes（scope-unification 2026-12，粒度选择）不属分组
    ——粒度作用于全链（producer 池过滤起），list 形留痕（与请求字段同
    名同序，Task 8 前端配置摘要消费），None=全三级。顶层 strategy（整库
    直选对照臂 2026-12-20，打标策略）与之同级、同理不属分组——它决定
    producer 入口走多腿打分还是整库直选；留痕取值即 `STRATEGIES` 词表，
    读侧对缺键的旧留痕回落 pipeline（见 `config_from_meta`）。recall 组
    10 键含不可配但留痕的 λ/生成腿 count/min_cos/global 臂 top_k；键名沿
    设计稿 D 组（mode/multiplier/per_dir_cap 组内省前缀，recall_lambda /
    recall_top_k_per_type 沿 settings 款式）；各组权重以归一化逗号串落
    （如 "0.2,0.5,0.3"，与 settings 款式一致；0.30 落 "0.3" 最短表示）。
    scorer 组三键：臂值恒 `_SCORER_ARM`（"v5"）常量留痕（Phase 5 臂
    选择退役——读侧（前端 summary）与重试守卫按此识别），另两键为生效
    值；组内证据权重键名沿 ranking 组款式（"evi_weights"——组名即命名
    空间，非 "scorer_evi_weights"）。
    """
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

    四分组生效值逐键回填 ClosedRunConfig——重试入场把起跑配置从
    meta 留痕重建（键名以 `meta_config` 的输出契约为准；权重串经
    `parse_weight_triple` 归一，round-trip 与原 config 字段相等）。
    顶层 target_scopes 同键逆映射（scope-unification 2026-12）——
    老记录无键/空值 → None（全三级口径，兼容红线），list → tuple。
    顶层 strategy 同键逆映射（整库直选对照臂 2026-12-20）——老记录无键
    → pipeline（多腿打分，兼容红线：重试旧 run 不会误入直选）。
    评分臂守卫（Phase 5，2026-12-16）：scorer 组缺失（本组落盘前的
    旧三组 meta）或臂值非 "v5"（legacy 臂产物）→ ValueError——臂已
    退役、配置无法重建（主守卫在 eval service.retry 的早期拒绝，此处
    是纵深防御）。其余组仍严格，组内键缺失即 KeyError。
    """
    recall = recorded["recall"]
    ranking = recorded["ranking"]
    confidence = recorded["confidence"]
    scorer = recorded.get("scorer")
    if not isinstance(scorer, dict) or scorer.get("scorer") != _SCORER_ARM:
        raise ValueError(
            "legacy 评分臂已退役（2026-12-16 Phase 5），该 run 配置无法"
            "重建——请以 v5 臂重跑全量评测")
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
        scorer_evi_weights=parse_weight_triple(
            scorer["evi_weights"], "scorer_evi_weights"),
        target_scopes=(tuple(roles) if (roles := recorded.get("target_scopes"))
                       else None),
        strategy=recorded.get("strategy", STRATEGY_PIPELINE),
    )
