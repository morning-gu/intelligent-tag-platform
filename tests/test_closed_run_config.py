"""闭环 run 级配置（run_config）单测（2026-12，per-run 配置 Task 1）。

覆盖契约（per-run 配置 Task 1）：
- parse_weight_triple：合法串原样（已归一）／比例归一化（"3,3,4" →
  0.3/0.3/0.4，容差 1e-9）；非三数／负数／和零／非数字／NaN-Inf 分量
  各抛 ValueError，消息含参数名与原文；
- resolve_eval_config：空 partial（None 与 {} 同义）全缺省（settings
  回落 + 例外：confidence_enabled=False 不回落 settings、sf/gate/
  max_tags 取常量）；单键覆盖（frame_budget=0 生效——0 是合法显式值，
  None 才是未覆盖）；enabled=True 覆盖；三个权重串键解析覆盖；非法
  权重串 ValueError 外抛（编排层 catch → 400 带参数名）；
- from_settings：settings 现值 + sf/gate 恒常量 + confidence_enabled
  跟 settings.closed_confidence_enabled（与评测缺省 False 成对照）；
- meta_config：顶层 scope 键 + 四分组键集（recall 10 键／ranking 4 键／
  confidence 4 键／scorer 3 键）与权重归一化逗号串格式（"0.2,0.5,0.3"
  款式）；
- scorer 组（closed-scorer phase1/2 引入；Phase 5 2026-12-16 臂选择
  退役）：`ClosedRunConfig` 无 scorer 字段；评测缺省 10 /
  (0.5,0.5,0.0)（无 settings 回落）；partial 两键覆盖
  （scorer_evi_weights 权重串经 parse_weight_triple，scorer 键传入被
  忽略——未知键忽略语义）；meta 第四组臂值恒 "v5" 常量留痕；
  config_from_meta 对 legacy meta / 旧三组 meta 抛 ValueError；
- config_for_spec：spec.closed_config 非 None 原样透传，None 回落
  get_settings()（函数内延迟 import 路径）；
- settings 两个权重 property 委托 parse_weight_triple（收口后同源
  同错：合法解析 + 非法带字段名报错）；
- strategy（打标策略）：缺省与显式 None → pipeline、词表外 ValueError
  （direct 已随 2026-12-29 退役移出词表——旧 direct meta 的重建仍按
  plain str 字段直通）；from_settings 不设该字段（生产链恒 pipeline）；
  meta 顶层留痕可逆映射，老留痕无键 → pipeline。

夹具口径：_nondefault_settings 显式传参构造非缺省 Settings（压掉
env/.env，且所有被测字段偏离缺省——回落读错字段／漏回落即红）。
"""

from dataclasses import fields
from types import SimpleNamespace

import pytest

from tagplatform.services.generation.closed.run_config import (
    ClosedRunConfig,
    FusionSpec,
    RankStrategySpec,
    RecallStrategySpec,
    config_for_spec,
    config_from_meta,
    from_settings,
    meta_config,
    parse_weight_triple,
    resolve_eval_config,
)
from tagplatform.settings import Settings


def _nondefault_settings() -> Settings:
    """闭环字段全偏离缺省的 Settings（显式传参钉死可断言值）。

    值须过 settings 的 field_validator（recall_mode 词表 / λ≥1 /
    per_dir_cap≥0），这里取 global/2/33 等合法非缺省值。
    """
    return Settings(
        closed_recall_mode="global",
        closed_recall_multiplier=7,
        closed_recall_per_dir_cap=33,
        closed_batch_size=3,
        closed_frame_budget=4,
        closed_generate_recall=True,
        closed_generate_recall_count=9,
        closed_generate_recall_min_cos=0.31,
        closed_recall_lambda=2,
        recall_top_k_per_type=17,
        closed_selection_threshold=0.42,
        closed_confidence_enabled=True,
        closed_confidence_weights="1,2,2",
        closed_confidence_variance_tolerance=0.13,
        closed_confidence_fusion_j=0.21,
    )


# ---- parse_weight_triple ----

@pytest.mark.parametrize("raw,expected", [
    ("0.2,0.5,0.3", (0.2, 0.5, 0.3)),
    ("0.3,0.3,0.4", (0.3, 0.3, 0.4)),
    ("0.45,0.30,0.25", (0.45, 0.30, 0.25)),
    ("3,3,4", (0.3, 0.3, 0.4)),
    ("45,30,25", (0.45, 0.30, 0.25)),
    ("1,1,2", (0.25, 0.25, 0.5)),
])
def test_parse_weight_triple_valid(raw, expected):
    """合法串：已归一串原样返回，比例串按和归一化（"3,3,4" → 0.3/0.3/0.4）。"""
    assert parse_weight_triple(raw, "w") == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize("raw", [
    "0.2,0.5",       # 两数
    "1,2,3,4",       # 四数
    "0.2,-0.5,0.3",  # 负数
    "0,0,0",         # 和零（无从归一化）
    "a,b,c",         # 非数字
    "",              # 空串（过滤空段后非三数）
    "1,,2",          # 空段（过滤后两数）
])
def test_parse_weight_triple_invalid_raises_with_name_and_raw(raw):
    """非法串抛 ValueError，消息含参数名（字段名）与原文。"""
    with pytest.raises(ValueError) as excinfo:
        parse_weight_triple(raw, "my_weights")
    message = str(excinfo.value)
    assert "my_weights" in message
    assert raw in message


@pytest.mark.parametrize("raw", ["nan,nan,nan", "1,2,inf"])
def test_parse_weight_triple_rejects_nonfinite_components(raw):
    """NaN/Inf 分量拒绝（控制器加验，closed-run-config Task 5）：NaN 的
    比较恒 False 会绕过负数/和零检查、Inf 归一化产出 0/NaN 权重——本
    任务把该解析口开给非受信起跑请求，入口加固。"""
    with pytest.raises(ValueError) as excinfo:
        parse_weight_triple(raw, "my_weights")
    message = str(excinfo.value)
    assert "my_weights" in message
    assert raw in message


# ---- resolve_eval_config ----

def test_resolve_eval_config_empty_partial_all_fallbacks():
    """空 partial（None）→ 全回落：settings 现值 + 两例外。

    非缺省 settings 下逐字段断言——证明回落读的是 settings 而非
    dataclass 缺省；confidence_enabled 例外取 False（settings 现值
    True 也不回落）；sf/gate/max_tags 例外取常量（无 settings 字段）。
    """
    settings = _nondefault_settings()
    cfg = resolve_eval_config(settings, None)
    assert cfg.recall_mode == "global"
    assert cfg.recall_multiplier == 7
    assert cfg.recall_per_dir_cap == 33
    assert cfg.batch_size == 3
    assert cfg.frame_budget == 4
    assert cfg.generate_recall is True
    # 不可配但留痕的字段仍取 settings 现值
    assert cfg.generate_recall_count == 9
    assert cfg.generate_recall_min_cos == 0.31
    assert cfg.recall_lambda == 2
    assert cfg.recall_top_k == 17
    assert cfg.selection_threshold == 0.42
    # 例外：常量缺省（sf/gate/max_tags）
    assert cfg.max_tags == 10
    assert cfg.sf_weights == (0.2, 0.5, 0.3)
    assert cfg.gate_threshold == 0.75
    # 权重经 settings 串解析归一
    assert cfg.confidence_weights == pytest.approx((0.2, 0.4, 0.4), abs=1e-9)
    # 例外：confidence_enabled 评测缺省 False（settings 现值 True 不回落）
    assert cfg.confidence_enabled is False
    assert cfg.confidence_variance_tolerance == 0.13
    assert cfg.confidence_fusion_j == 0.21
    # 空 dict 与 None 同义（全回落）
    assert resolve_eval_config(settings, {}) == cfg


def test_resolve_eval_config_single_key_override():
    """单键覆盖：recall 组 frame_budget=0 生效（0 是合法显式值），其余
    仍回落（v2 起 recall/ranking 组改嵌套形状）。"""
    cfg = resolve_eval_config(
        _nondefault_settings(), {"recall": {"frame_budget": 0}})
    assert cfg.frame_budget == 0
    assert cfg.recall_mode == "global"
    assert cfg.confidence_enabled is False


def test_resolve_eval_config_explicit_false_is_valid_value():
    """显式 false 是合法值（None 才是未覆盖——载荷语义红线条）：
    confidence 组 enabled=False 与缺省解析逐字段相等。"""
    explicit = resolve_eval_config(
        _nondefault_settings(), {"confidence": {"enabled": False}})
    assert explicit.confidence_enabled is False
    assert explicit == resolve_eval_config(_nondefault_settings(), None)


def test_resolve_eval_config_enabled_override():
    """confidence 组 enabled=True 覆盖评测缺省 False。"""
    settings = _nondefault_settings()
    assert resolve_eval_config(
        settings, {"confidence": {"enabled": True}}).confidence_enabled is True
    # 显式 False 与缺省同值（合法显式值，非未覆盖）
    assert resolve_eval_config(
        settings, {"confidence": {"enabled": False}}).confidence_enabled is False


def test_resolve_eval_config_weight_string_overrides():
    """组内权重串键（ranking.sf_weights / confidence.weights）覆盖并经
    parse_weight_triple 归一（evi_weights 已随 legacy 臂退役）。"""
    cfg = resolve_eval_config(_nondefault_settings(), {
        "ranking": {"sf_weights": "0.1,0.6,0.3"},
        "confidence": {"weights": "3,3,4"},
    })
    assert cfg.sf_weights == pytest.approx((0.1, 0.6, 0.3), abs=1e-9)
    assert cfg.confidence_weights == pytest.approx((0.3, 0.3, 0.4), abs=1e-9)


@pytest.mark.parametrize("group,key,bad", [
    ("ranking", "sf_weights", "a,b,c"),      # 非数字
    ("confidence", "weights", "0,0,0"),      # 和零
    ("ranking", "sf_weights", "-1,0.5,0.5"),  # 负数
    ("scorer", "scorer_evi_weights", "0.4,0.4"),  # 非三数（新键同口径）
])
def test_resolve_eval_config_invalid_weight_string_raises(group, key, bad):
    """非法权重串 ValueError 外抛（消息带请求键名，编排层 catch → 400）。"""
    with pytest.raises(ValueError) as excinfo:
        resolve_eval_config(_nondefault_settings(), {group: {key: bad}})
    assert key in str(excinfo.value)


# ---- from_settings ----

def test_from_settings_reads_settings_and_constants():
    """生产链回落形态：settings 现值 + sf/gate/max_tags 恒常量 +
    confidence_enabled 跟 settings（与评测缺省 False 成对照）。"""
    cfg = from_settings(_nondefault_settings())
    assert cfg.recall_mode == "global"
    assert cfg.frame_budget == 4
    assert cfg.selection_threshold == 0.42
    assert cfg.recall_top_k == 17
    assert cfg.confidence_weights == pytest.approx((0.2, 0.4, 0.4), abs=1e-9)
    # 恒常量（生产链硬编码不动，无 settings 字段）
    assert cfg.sf_weights == (0.2, 0.5, 0.3)
    assert cfg.gate_threshold == 0.75
    assert cfg.max_tags == 10
    # confidence_enabled 跟 settings.closed_confidence_enabled
    assert cfg.confidence_enabled is True
    assert cfg.confidence_variance_tolerance == 0.13
    assert cfg.confidence_fusion_j == 0.21


# ---- meta_config ----

def test_meta_config_group_keys():
    """顶层 scope 键 + 四分组键集：顶层 target_scopes（粒度选择，scope-
    unification 2026-12）与 strategy（打标策略，整库直选对照臂
    2026-12-20——与 target_scopes 同级，不属分组）+ recall 10 键／
    ranking 5 键（v19 增 inner_concurrency——片内锚点并发，2026-12）／
    confidence 4 键／scorer 3 键（scorer 组内 evi_weights 键名沿
    ranking 组款式——组名即命名空间，非 scorer_evi_weights）。"""
    meta = meta_config(ClosedRunConfig())
    assert set(meta) == {
        "recall", "ranking", "confidence", "scorer", "target_scopes",
        "strategy"}
    assert set(meta["recall"]) == {
        "mode", "multiplier", "per_dir_cap", "batch_size", "frame_budget",
        "generate_recall", "generate_recall_count",
        "generate_recall_min_cos", "recall_lambda", "recall_top_k_per_type",
    }
    assert set(meta["ranking"]) == {
        "max_tags", "selection_threshold", "sf_weights", "gate_threshold",
        "inner_concurrency",
    }
    assert set(meta["confidence"]) == {
        "enabled", "weights", "variance_tolerance", "fusion_j",
    }
    assert set(meta["scorer"]) == {"scorer", "relevance_batch", "evi_weights"}


def test_meta_config_values_and_weight_strings():
    """生效值直落 + 各组权重以归一化逗号串落（settings 款式）。"""
    cfg = ClosedRunConfig(
        recall_mode="global",
        frame_budget=0,
        sf_weights=parse_weight_triple("0.1,0.6,0.3", "sf_weights"),
        confidence_weights=parse_weight_triple("3,3,4", "weights"),
        confidence_enabled=True,
        relevance_batch=50,
        scorer_evi_weights=parse_weight_triple(
            "0.4,0.4,0", "scorer_evi_weights"),
    )
    meta = meta_config(cfg)
    assert meta["recall"]["mode"] == "global"
    assert meta["recall"]["frame_budget"] == 0
    assert meta["ranking"]["sf_weights"] == "0.1,0.6,0.3"
    assert meta["confidence"]["weights"] == "0.3,0.3,0.4"
    assert meta["confidence"]["enabled"] is True
    # 臂值恒常量 "v5"（Phase 5 留痕口径），与 config 无关
    assert meta["scorer"]["scorer"] == "v5"
    assert meta["scorer"]["relevance_batch"] == 50
    # (0.5, 0.5, 0.0) → "0.5,0.5,0.0"（最短十进制表示）
    assert meta["scorer"]["evi_weights"] == "0.5,0.5,0.0"
    # 缺省快照：各组权重串与基础生效值
    defaults = meta_config(ClosedRunConfig())
    assert defaults["recall"]["mode"] == "per_dir"
    assert defaults["recall"]["frame_budget"] == 10
    assert defaults["ranking"]["sf_weights"] == "0.2,0.5,0.3"
    assert defaults["ranking"]["gate_threshold"] == 0.75
    assert defaults["ranking"]["max_tags"] == 10
    # (0.45, 0.30, 0.25) → "0.45,0.3,0.25"（最短十进制表示）
    assert defaults["confidence"]["weights"] == "0.45,0.3,0.25"
    assert defaults["confidence"]["enabled"] is False
    # 缺省快照的臂值同样是常量 "v5"（不随 config 形态漂移）
    assert defaults["scorer"]["scorer"] == "v5"
    assert defaults["scorer"]["relevance_batch"] == 10
    assert defaults["scorer"]["evi_weights"] == "0.5,0.5,0.0"


# ---- config_for_spec ----

def test_config_for_spec_passthrough():
    """spec.closed_config 非 None 原样返回（起跑定格快照语义）。"""
    cfg = ClosedRunConfig(frame_budget=0)
    spec = SimpleNamespace(closed_config=cfg)
    assert config_for_spec(spec) is cfg


def test_config_for_spec_none_falls_back_to_settings(monkeypatch):
    """closed_config=None → from_settings(get_settings())（生产链回落，
    延迟 import 取 monkeypatch 后的 get_settings）。"""
    settings = _nondefault_settings()
    monkeypatch.setattr("tagplatform.settings.get_settings",
                        lambda: settings)
    cfg = config_for_spec(SimpleNamespace(closed_config=None))
    assert cfg == from_settings(settings)
    assert cfg.recall_mode == "global"
    assert cfg.confidence_enabled is True


# ---- settings 两个权重 property 委托（Step 4 收口锚点） ----

def test_settings_weight_properties_delegate_valid_parse():
    """收口后合法解析同旧口径：比例串归一、两 property 同源。"""
    settings = Settings(closed_confidence_weights="45,30,25")
    assert settings.closed_confidence_weight_values == (0.45, 0.30, 0.25)


@pytest.mark.parametrize("field,prop,raw", [
    ("closed_confidence_weights", "closed_confidence_weight_values",
     "0.2,0.5"),
])
def test_settings_weight_properties_invalid_raise_with_field_name(
        field, prop, raw):
    """非法串抛 ValueError，消息含字段名（收口后错误口径不丢字段名）。"""
    with pytest.raises(ValueError, match=field):
        getattr(Settings(**{field: raw}), prop)


# ---- scorer 组（closed-scorer phase1/2；Phase 5 2026-12-16 臂选择退役） ----

def test_defaults_no_scorer_field():
    """字段退役：`ClosedRunConfig` 无 scorer 字段（dataclasses.fields
    不含）；另两键评测缺省 10 / (0.5,0.5,0.0)。

    非缺省 settings 下断言——两键无 settings 回落（settings 不加字段）；
    臂值不再可配，只在 meta 留痕（meta_config 恒写常量 "v5"）。
    """
    assert "scorer" not in {f.name for f in fields(ClosedRunConfig)}
    cfg = resolve_eval_config(_nondefault_settings(), None)
    assert cfg.relevance_batch == 10
    assert cfg.scorer_evi_weights == (0.5, 0.5, 0.0)


def test_evi_weights_retired():
    """evi_weights 全链退役（2026-12-16，legacy 臂遗物——生产链零读点）：
    数据类无字段、meta ranking 组五键（v19 增 inner_concurrency）、
    config_from_meta 对新旧 meta 双容（旧 meta 的 ranking.evi_weights 多余
    键忽略，新 meta 天然无键）。"""
    assert "evi_weights" not in {f.name for f in fields(ClosedRunConfig)}
    assert set(meta_config(ClosedRunConfig())["ranking"]) == {
        "max_tags", "selection_threshold", "sf_weights", "gate_threshold",
        "inner_concurrency"}
    # 旧 run meta（Phase 5 前落盘）ranking 组含 evi_weights 键 → round-trip
    # 忽略多余键不抛 KeyError（eval-retry 重建通道的向后兼容）
    old_meta = meta_config(ClosedRunConfig())
    old_meta["ranking"]["evi_weights"] = "0.3,0.3,0.4"
    rt = config_from_meta(old_meta)
    assert rt.sf_weights == ClosedRunConfig().sf_weights


def test_partial_scorer_keys():
    """scorer 组二键覆盖：relevance_batch 直传、scorer_evi_weights 权重串
    经 parse_weight_triple 归一（非法串同口径 ValueError，见上方参数化）；
    组内未知键（含已退役的 "scorer" 臂键）忽略——与不带该键的解析结果
    逐字段相等（partial 未知键忽略语义；v2 起 partial 组改嵌套形状）。"""
    with_extra = resolve_eval_config(_nondefault_settings(), {
        "scorer": {"scorer": "v5", "relevance_batch": 50,
                   "scorer_evi_weights": "0.4,0.4,0"}})
    cfg = resolve_eval_config(_nondefault_settings(), {
        "scorer": {"relevance_batch": 50, "scorer_evi_weights": "0.4,0.4,0"}})
    assert with_extra == cfg  # 组内未知键被忽略（未知键语义）
    assert cfg.relevance_batch == 50
    assert cfg.scorer_evi_weights == pytest.approx((0.5, 0.5, 0.0), abs=1e-9)


def test_meta_roundtrip_scorer():
    """meta 第四组 round-trip（eval-retry 重建通道）：scorer 组两键回填
    后与原 config 字段相等；并断言数据类整体相等（全字段 round-trip，
    eval-retry 依赖此不变量）。resolve 缺省=质量档（v2 cfg）——经 v2
    meta 形状 round-trip。臂值不在 round-trip 集内——meta 恒写常量
    "v5"（非配置回读项）。"""
    cfg = resolve_eval_config(_nondefault_settings(),
                              {"scorer": {"relevance_batch": 7}})
    assert meta_config(cfg)["scorer"]["scorer"] == "v5"
    rt = config_from_meta(meta_config(cfg))
    assert rt.relevance_batch == cfg.relevance_batch
    assert rt.scorer_evi_weights == cfg.scorer_evi_weights
    assert rt == cfg


@pytest.mark.parametrize("mutate", [
    lambda meta: {**meta, "scorer": {**meta["scorer"], "scorer": "legacy"}},
    lambda meta: {k: v for k, v in meta.items() if k != "scorer"},
])
def test_config_from_meta_rejects_legacy_arm(mutate):
    """Phase 5 守卫（替代旧三组 meta 回退 legacy 的容错）：显式
    `scorer: "legacy"`（legacy 臂产物）与 scorer 组缺失（旧三组 meta，
    本组引入前落盘）都抛 ValueError——臂已退役、配置无法重建（主守卫
    在 eval service.retry 早期拒绝，config_from_meta 是纵深防御）。"""
    cfg = resolve_eval_config(_nondefault_settings(), None)
    legacy_meta = mutate(meta_config(cfg))
    with pytest.raises(ValueError, match="legacy 评分臂已退役"):
        config_from_meta(legacy_meta)


def test_from_settings_scorer_constants():
    """from_settings 不读 scorer 组两键（settings 无此字段——恒常量
    缺省；臂选择键已退役，生产链与评测同走 v5）。"""
    cfg = from_settings(_nondefault_settings())
    assert cfg.relevance_batch == 10
    assert cfg.scorer_evi_weights == (0.5, 0.5, 0.0)


# ---- target_scopes（scope-unification 2026-12，粒度选择） ----

def test_target_scopes_resolve_and_meta_roundtrip():
    """target_scopes 贯通：partial 覆盖（list → tuple）→ meta 顶层留痕
    （list）→ config_from_meta 逆映射（tuple）。未设/显式 None/空 →
    None（全三级口径——兼容红线）。"""
    cfg = resolve_eval_config(Settings(), {"target_scopes": ["content"]})
    assert cfg.target_scopes == ("content",)
    assert resolve_eval_config(Settings(), {}).target_scopes is None  # 未设 → None（全三级）
    # 生产链常态：编排层未带该键也写 partial["target_scopes"] = None →
    # 显式 None 同未覆盖（0/false 式语义键不在此列——scope 无 falsy 生效值）
    assert resolve_eval_config(
        Settings(), {"target_scopes": None}).target_scopes is None

    record = meta_config(ClosedRunConfig(target_scopes=("scene", "character")))
    assert record["target_scopes"] == ["scene", "character"]
    assert config_from_meta(record).target_scopes == ("scene", "character")
    # 老 meta 无键 → None
    assert config_from_meta(meta_config(ClosedRunConfig())).target_scopes is None
    # 真·无键（本字段引入前落盘的 meta）：逆映射同回落 None
    keyless = meta_config(ClosedRunConfig(target_scopes=("scene",)))
    keyless.pop("target_scopes")
    assert config_from_meta(keyless).target_scopes is None


# ---- strategy（打标策略；direct 2026-12-29 退役移出词表） ----

def test_strategy_resolve_validate_and_meta_roundtrip():
    """strategy 贯通：缺省与显式 None → pipeline；direct 词表外 ValueError
    （已退役）；生产链回落形态恒 pipeline；meta 顶层留痕可逆映射——旧
    direct run 的 meta 重建按 plain str 字段直通（读侧兼容红线）；老留痕
    无键 → pipeline。"""
    assert resolve_eval_config(Settings(), {}).strategy == "pipeline"
    assert resolve_eval_config(
        Settings(), {"strategy": None}).strategy == "pipeline"
    with pytest.raises(ValueError, match="strategy 需为 pipeline"):
        resolve_eval_config(Settings(), {"strategy": "direct"})
    with pytest.raises(ValueError, match="strategy"):
        resolve_eval_config(Settings(), {"strategy": "nope"})
    assert from_settings(Settings()).strategy == "pipeline"
    record = meta_config(ClosedRunConfig(strategy="direct"))
    assert record["strategy"] == "direct"
    assert config_from_meta(record).strategy == "direct"
    keyless = meta_config(ClosedRunConfig(strategy="direct"))
    keyless.pop("strategy")
    assert config_from_meta(keyless).strategy == "pipeline"


# ---- 补充用例：策略词表精确匹配、词表常量与字段缺省 ----

@pytest.mark.parametrize("bad", ["nope", "DIRECT", "Pipeline", "", 1,
                                 ["direct"], "direct"])
def test_strategy_vocabulary_is_exact(bad):
    """词表精确匹配：大小写变体、空串、非字符串、已退役的 direct 一律
    ValueError（不静默归一、不回落缺省），消息带字段名与收到的值。"""
    with pytest.raises(ValueError, match="strategy 需为 pipeline"):
        resolve_eval_config(Settings(), {"strategy": bad})


def test_strategy_constants_and_default_field():
    """词表常量与字段缺省：STRATEGIES 恰为 pipeline 单值（direct 已
    退役），缺省即多腿打分；显式 pipeline 与缺省解析结果逐字段相等
    （兼容红线的配置侧）。"""
    from tagplatform.services.generation.closed.run_config import (
        STRATEGIES, STRATEGY_PIPELINE)

    assert STRATEGIES == (STRATEGY_PIPELINE,)
    assert ClosedRunConfig().strategy == STRATEGY_PIPELINE
    assert (resolve_eval_config(Settings(), {"strategy": "pipeline"})
            == resolve_eval_config(Settings(), {}))
    # 生产链回落形态不读 settings：非缺省 settings 下仍是多腿打分
    assert from_settings(_nondefault_settings()).strategy == "pipeline"


# ---- v2 策略化（2026-12-23 闭环策略化 T1） ----

def test_bare_defaults_are_legacy():
    """裸数据类缺省 = legacy（recall_strategies/ranking_strategies=None、
    config_version=1）：直构 config 的存量调用方（producer 旧路径测试、
    v1 run 重试重建）零漂移——质量档只由 resolve_eval_config 与
    from_settings 两个入口注入（T1 裁决，spec §7 只约束入口缺省）。"""
    cfg = ClosedRunConfig()
    assert cfg.recall_strategies is None
    assert cfg.ranking_strategies is None
    assert cfg.config_version == 1


def test_resolve_defaults_quality_tier():
    """resolve 缺省 = 质量档（拍板 9）：召回 [向量全局+LLM全局]、排序
    [相关性估计+LLM排序]、全局保留、RRF k=60、version=2。"""
    cfg = resolve_eval_config(_nondefault_settings(), None)
    assert cfg.recall_strategies == (
        RecallStrategySpec("vector_global", 50),
        RecallStrategySpec("llm_global", 50))
    assert cfg.ranking_strategies == (
        RankStrategySpec("relevance_est"), RankStrategySpec("llm_rank"))
    assert cfg.retention == "global"
    assert cfg.rrf_k == 60
    assert cfg.config_version == 2


def test_from_settings_quality_tier():
    """生产链回落形态 = 质量档（拍板 9：闭环生成 run 缺省）；v1 留痕
    字段仍读 settings 现值（meta 归因用）。"""
    cfg = from_settings(_nondefault_settings())
    assert cfg.recall_strategies == (
        RecallStrategySpec("vector_global", 50),
        RecallStrategySpec("llm_global", 50))
    assert cfg.ranking_strategies == (
        RankStrategySpec("relevance_est"), RankStrategySpec("llm_rank"))
    assert cfg.retention == "global"
    assert cfg.rrf_k == 60
    assert cfg.recall_mode == "global"
    assert cfg.frame_budget == 4


def test_resolve_v2_group_overrides():
    """v2 嵌套组覆盖：recall/ranking 组内各键生效（策略清单、共享参数、
    relevance_est 参数）。"""
    cfg = resolve_eval_config(_nondefault_settings(), {
        "recall": {
            "strategies": [{"type": "llm_per_dir"}, {"type": "generate"}],
            "multiplier": 3, "per_dir_cap": 20, "batch_size": 7,
            "frame_budget": 2,
        },
        "ranking": {
            "strategies": [{"type": "relevance_est"}],
            "retention": "per_dir", "rrf_k": 40, "max_tags": 8,
            "selection_threshold": 0.6, "sf_weights": "0.1,0.6,0.3",
            "gate_threshold": 0.8,
        },
    })
    assert cfg.recall_strategies == (
        RecallStrategySpec("llm_per_dir", 50),
        RecallStrategySpec("generate", 50))
    assert cfg.recall_multiplier == 3
    assert cfg.recall_per_dir_cap == 20
    assert cfg.batch_size == 7
    assert cfg.frame_budget == 2
    assert cfg.ranking_strategies == (RankStrategySpec("relevance_est"),)
    assert cfg.retention == "per_dir"
    assert cfg.rrf_k == 40
    assert cfg.max_tags == 8
    assert cfg.selection_threshold == 0.6
    assert cfg.sf_weights == pytest.approx((0.1, 0.6, 0.3), abs=1e-9)
    assert cfg.gate_threshold == 0.8


def test_resolve_v2_strategy_top_k_override():
    """策略条目 top_k 覆盖（缺省 50）。"""
    cfg = resolve_eval_config(Settings(), {
        "recall": {"strategies": [{"type": "llm_global", "top_k": 30}]}})
    assert cfg.recall_strategies == (RecallStrategySpec("llm_global", 30),)


@pytest.mark.parametrize("partial,needle", [
    ({"recall": {"strategies": [{"type": "nope"}]}}, "召回策略 type"),
    ({"ranking": {"strategies": [{"type": "nope"}]}}, "排序策略 type"),
    ({"ranking": {"retention": "nope"}}, "retention"),
    ({"recall": {"strategies": []}}, "recall.strategies"),
    ({"ranking": {"strategies": []}}, "ranking.strategies"),
])
def test_resolve_v2_vocabulary_errors(partial, needle):
    """词表外/空清单 ValueError（消息带词表与现值——拼错的策略名不得被
    静默当成缺省）。"""
    with pytest.raises(ValueError, match=needle):
        resolve_eval_config(_nondefault_settings(), partial)


def test_resolve_v2_mount_requires_vector():
    """交叉校验一（spec §12 定案 1）：粒度含挂载级且召回无向量策略 →
    ValueError；向量在列或默认质量档 → 通过。"""
    with pytest.raises(ValueError, match="挂载级"):
        resolve_eval_config(Settings(), {
            "target_scopes": ["scene"],
            "recall": {"strategies": [{"type": "llm_global"}]}})
    cfg = resolve_eval_config(Settings(), {
        "target_scopes": ["scene"],
        "recall": {"strategies": [{"type": "llm_global"},
                                  {"type": "vector_per_dir"}]}})
    assert cfg.recall_strategies[1].type == "vector_per_dir"
    # 默认质量档（含向量全局）+ 挂载粒度 → 通过
    ok = resolve_eval_config(Settings(), {"target_scopes": ["scene"]})
    assert ok.recall_strategies[0].type == "vector_global"


def test_resolve_v2_confidence_requires_relevance_est():
    """交叉校验二（spec §12 定案 3）：置信度开启且排序不含相关性估计 →
    ValueError；默认质量档含 relevance_est → 通过。"""
    with pytest.raises(ValueError, match="不支持置信度计算"):
        resolve_eval_config(Settings(), {
            "confidence": {"enabled": True},
            "ranking": {"strategies": [{"type": "llm_rank"}]}})
    cfg = resolve_eval_config(Settings(), {"confidence": {"enabled": True}})
    assert cfg.confidence_enabled is True


def test_meta_v2_shape_and_roundtrip():
    """v2 meta 形状：version=2 + recall/ranking 组带 strategies（v1 留痕
    键全量保留——D4 生效值全集）；config_from_meta round-trip 与原
    config 逐字段相等。"""
    cfg = resolve_eval_config(_nondefault_settings(), None)
    meta = meta_config(cfg)
    assert meta["version"] == 2
    assert meta["recall"]["strategies"] == [
        {"type": "vector_global", "top_k": 50, "prompt": "default"},
        {"type": "llm_global", "top_k": 50, "prompt": "default"}]
    assert meta["ranking"]["strategies"] == [
        {"type": "relevance_est", "input_domain": "gated",
         "criterion": "relevance", "top_k": 20},
        {"type": "llm_rank", "input_domain": "gated",
         "criterion": "relevance", "top_k": 20}]
    assert meta["ranking"]["retention"] == "global"
    assert meta["ranking"]["rrf_k"] == 60
    # v1 留痕键保留在 v2 组内（mode/生成腿/λ/top_k 等）
    assert meta["recall"]["mode"] == "global"
    assert meta["recall"]["recall_lambda"] == 2
    assert config_from_meta(meta) == cfg


def test_from_meta_v1_is_legacy():
    """无 version 键的 v1 meta → legacy 重建：策略字段 None、
    config_version=1（Review Focus 2：旧 run 重试不误入 v2）。"""
    legacy = meta_config(ClosedRunConfig())  # 裸缺省=v1 形状、无 version 键
    assert "version" not in legacy
    rt = config_from_meta(legacy)
    assert rt.recall_strategies is None
    assert rt.ranking_strategies is None
    assert rt.config_version == 1
    assert rt == ClosedRunConfig()


# ---- rerank_model 排序策略（闭环 rerank 腿 2026-12-24）----

def test_rank_strategies_vocabulary_includes_rerank_model():
    """rerank_model 入排序词表：常量值与 RANK_STRATEGIES 成员。"""
    from tagplatform.services.generation.closed.run_config import (
        RANK_RERANK_MODEL, RANK_STRATEGIES)
    assert RANK_RERANK_MODEL == "rerank_model"
    assert RANK_RERANK_MODEL in RANK_STRATEGIES


def test_settings_rerank_model_default():
    """settings 缺省模型名 = 网关 Qwen3-Rerank-4B；TAGPLT_ 前缀可覆盖。"""
    assert Settings().closed_rank_rerank_model == "Qwen3-Rerank-4B"
    assert Settings(
        closed_rank_rerank_model="Other-Rerank"
    ).closed_rank_rerank_model == "Other-Rerank"


def test_resolve_eval_config_rerank_model_strategy():
    """ranking.strategies 含 rerank_model 解析通过；cfg.rank_rerank_model
    回落 settings 现值。"""
    settings = _nondefault_settings()
    cfg = resolve_eval_config(settings, {
        "ranking": {"strategies": [{"type": "relevance_est"},
                                   {"type": "rerank_model"}]}})
    assert [s.type for s in cfg.ranking_strategies] == [
        "relevance_est", "rerank_model"]
    assert cfg.rank_rerank_model == settings.closed_rank_rerank_model


def test_resolve_eval_config_rerank_model_override():
    """ranking.rerank_model per-run 覆盖生效（组内 pick 语义）。"""
    settings = Settings(closed_rank_rerank_model="DefaultRerank")
    cfg = resolve_eval_config(settings, {
        "ranking": {"strategies": [{"type": "rerank_model"}],
                    "rerank_model": "OtherRerank"}})
    assert cfg.rank_rerank_model == "OtherRerank"


def test_meta_config_roundtrip_rerank_model():
    """meta v2 ranking 组留痕 rank_rerank_model；config_from_meta 回填相等
    （round-trip 与原 config 字段相等——D4）。"""
    settings = Settings(closed_rank_rerank_model="MyRerank")
    cfg = resolve_eval_config(settings, {
        "ranking": {"strategies": [{"type": "relevance_est"},
                                   {"type": "rerank_model"}]}})
    recorded = meta_config(cfg)
    assert recorded["ranking"]["rank_rerank_model"] == "MyRerank"
    rebuilt = config_from_meta(recorded)
    assert rebuilt.rank_rerank_model == "MyRerank"
    assert rebuilt.ranking_strategies == cfg.ranking_strategies


def test_config_from_meta_v2_missing_rerank_model_falls_back():
    """旧 v2 meta（无 rank_rerank_model 键）回填常量缺省——旧 run 重试
    兼容（.get 口径，与 retention/rrf_k 同款）。"""
    settings = Settings(closed_rank_rerank_model="MyRerank")
    cfg = resolve_eval_config(settings, {
        "ranking": {"strategies": [{"type": "relevance_est"}]}})
    recorded = meta_config(cfg)
    del recorded["ranking"]["rank_rerank_model"]
    rebuilt = config_from_meta(recorded)
    assert rebuilt.rank_rerank_model == "Qwen3-Rerank-4B"


# ---- llm_rank 腿参数（统一比较式重排腿 2026-12-25）----

def test_resolve_llm_rank_leg_params():
    """ranking.strategies llm_rank 条目可带 input_domain/criterion/top_k；
    缺省 gated/relevance/20（REF 复现红线：缺省提示词与输入域不变）。"""
    cfg = resolve_eval_config(_nondefault_settings(), {
        "ranking": {"strategies": [
            {"type": "relevance_est"},
            {"type": "llm_rank", "input_domain": "pool",
             "criterion": "audience", "top_k": 10}]}})
    lr = cfg.ranking_strategies[1]
    assert (lr.input_domain, lr.criterion, lr.top_k) == (
        "pool", "audience", 10)
    assert cfg.ranking_strategies[0] == RankStrategySpec("relevance_est")
    dfl = resolve_eval_config(Settings(), {"ranking": {"strategies": [
        {"type": "relevance_est"}, {"type": "llm_rank"}]}})
    assert (dfl.ranking_strategies[1].input_domain,
            dfl.ranking_strategies[1].criterion,
            dfl.ranking_strategies[1].top_k) == ("gated", "relevance", 20)


def test_resolve_llm_rank_leg_params_vocabulary():
    """词表外 input_domain/criterion、top_k<1 → ValueError（拼错不静默
    当缺省）。"""
    for bad in ({"type": "llm_rank", "input_domain": "foo"},
                {"type": "llm_rank", "criterion": "bar"},
                {"type": "llm_rank", "top_k": 0}):
        with pytest.raises(ValueError):
            resolve_eval_config(Settings(), {
                "ranking": {"strategies": [bad]}})


def test_meta_llm_rank_leg_params_roundtrip():
    """meta v2 ranking.strategies 条目全量留痕三参数键；round-trip 与原
    config 相等；旧 v2 meta（无新键）回落缺省（旧 run 重试兼容）。"""
    cfg = resolve_eval_config(Settings(), {
        "ranking": {"strategies": [{"type": "llm_rank",
                                    "input_domain": "pool",
                                    "criterion": "audience",
                                    "top_k": 10}]}})
    recorded = meta_config(cfg)
    assert recorded["ranking"]["strategies"] == [
        {"type": "llm_rank", "input_domain": "pool",
         "criterion": "audience", "top_k": 10}]
    assert config_from_meta(recorded) == cfg
    old = meta_config(resolve_eval_config(Settings(), None))
    for entry in old["ranking"]["strategies"]:
        del entry["input_domain"]
        del entry["criterion"]
        del entry["top_k"]
    legacy = config_from_meta(old)
    assert legacy.ranking_strategies == (
        RankStrategySpec("relevance_est"), RankStrategySpec("llm_rank"))


def test_resolve_llm_rank_gated_requires_relevance_est():
    """交叉校验三（统一腿 2026-12-26）：解析后 input_domain=gated 且排序
    无 relevance_est → ValueError——显式与缺省回填同罚（单独 llm_rank
    形状必须显式 pool）；rerank_model 不受约束（网关腿无提示词语义）。"""
    with pytest.raises(ValueError, match="需组合相关性估计"):
        resolve_eval_config(Settings(), {"ranking": {"strategies": [
            {"type": "llm_rank", "input_domain": "gated"}]}})
    with pytest.raises(ValueError, match="需组合相关性估计"):
        resolve_eval_config(Settings(), {"ranking": {"strategies": [
            {"type": "llm_rank"}]}})
    # pool 无约束（单独 llm_rank 的合法形状）
    cfg = resolve_eval_config(Settings(), {"ranking": {"strategies": [
        {"type": "llm_rank", "input_domain": "pool"}]}})
    assert cfg.ranking_strategies[0].input_domain == "pool"
    # REF 形状（含 relevance_est）通过
    ok = resolve_eval_config(Settings(), {"ranking": {"strategies": [
        {"type": "relevance_est"}, {"type": "llm_rank"}]}})
    assert ok.ranking_strategies[1].input_domain == "gated"
    # rerank_model 单独不触发（同吃 input_domain 但无提示词诚实性问题）
    ok2 = resolve_eval_config(Settings(), {"ranking": {"strategies": [
        {"type": "rerank_model"}]}})
    assert ok2.ranking_strategies[0].type == "rerank_model"


# ---- 加权融合策略（weighted fusion 2026-12-26）----

def test_resolve_fusion_weighted_default_weights():
    """fusion.type=weighted 缺省权重表：双腿 sf0.9/llm0.1（拍板
    2026-12-26）；type=rrf 与无 fusion 键均归一 None（缺省恒 RRF——
    REF 逐字节复现红线）。"""
    cfg = resolve_eval_config(Settings(), {
        "ranking": {"fusion": {"type": "weighted"}}})
    assert cfg.ranking_fusion == FusionSpec(
        "weighted", {"relevance_est": 0.9, "llm_rank": 0.1})
    assert resolve_eval_config(Settings(), {
        "ranking": {"fusion": {"type": "rrf"}}}).ranking_fusion is None
    assert resolve_eval_config(Settings(), None).ranking_fusion is None


def test_resolve_fusion_weighted_three_leg_defaults():
    """三腿在场缺省权重 sf0.8/llm0.1/rerank0.1（拍板 2026-12-26）。"""
    cfg = resolve_eval_config(Settings(), {
        "ranking": {"strategies": [
            {"type": "relevance_est"}, {"type": "llm_rank"},
            {"type": "rerank_model"}],
            "fusion": {"type": "weighted"}}})
    assert cfg.ranking_fusion.weights == {
        "relevance_est": 0.8, "llm_rank": 0.1, "rerank_model": 0.1}


def test_resolve_fusion_weighted_explicit_weights():
    """显式 weights 原样落定（键集=在场策略、和=1 浮点容差内）。"""
    cfg = resolve_eval_config(Settings(), {
        "ranking": {"strategies": [{"type": "relevance_est"},
                                   {"type": "llm_rank"}],
                    "fusion": {"type": "weighted",
                               "weights": {"relevance_est": 0.7,
                                           "llm_rank": 0.3}}}})
    assert cfg.ranking_fusion.weights == {"relevance_est": 0.7,
                                          "llm_rank": 0.3}


def test_resolve_fusion_weighted_requires_relevance_est_and_two_legs():
    """交叉校验四：weighted 需组合 relevance_est（sf 为主分槽位）且至少
    两路排序策略（单策略无可融合对象）。"""
    with pytest.raises(ValueError, match="加权融合需组合相关性估计"):
        resolve_eval_config(Settings(), {
            "ranking": {"strategies": [{"type": "llm_rank",
                                        "input_domain": "pool"},
                                       {"type": "rerank_model"}],
                        "fusion": {"type": "weighted"}}})
    with pytest.raises(ValueError, match="加权融合需组合相关性估计"):
        resolve_eval_config(Settings(), {
            "ranking": {"strategies": [{"type": "relevance_est"}],
                        "fusion": {"type": "weighted"}}})


def test_resolve_fusion_weighted_validations():
    """weights 校验：和≠1 / 键集≠在场策略 / 值 ∉(0,1]（0 与 >1、
    NaN）/ 键词表外 / type 词表外 → ValueError（拼错不静默当缺省）。"""
    base = [{"type": "relevance_est"}, {"type": "llm_rank"}]
    bad_weights = [
        {"relevance_est": 0.5, "llm_rank": 0.4},              # 和≠1
        {"relevance_est": 1.0},                               # 缺 llm_rank
        {"relevance_est": 0.9, "llm_rank": 0.1,
         "rerank_model": 0.1},                                # 多 rerank 键
        {"relevance_est": 0.0, "llm_rank": 1.0},              # 0 ∉ (0,1]
        {"relevance_est": 1.1, "llm_rank": -0.1},             # 越界
        {"relevance_est": 0.9, "llm_rank": 0.1, "foo": 0.0},  # 词表外键
    ]
    for weights in bad_weights:
        with pytest.raises(ValueError):
            resolve_eval_config(Settings(), {
                "ranking": {"strategies": base,
                            "fusion": {"type": "weighted",
                                       "weights": weights}}})
    with pytest.raises(ValueError, match="融合策略 type"):
        resolve_eval_config(Settings(), {
            "ranking": {"fusion": {"type": "borda"}}})


def test_meta_fusion_roundtrip():
    """meta v2 ranking.fusion 全量留痕（weighted 才携带——缺省不落键）；
    round-trip 与原 config 相等；旧 v2 meta 无 fusion 键 → None（旧 run
    重试兼容，.get 口径）。"""
    cfg = resolve_eval_config(Settings(), {
        "ranking": {"fusion": {"type": "weighted"}}})
    recorded = meta_config(cfg)
    assert recorded["ranking"]["fusion"] == {
        "type": "weighted",
        "weights": {"relevance_est": 0.9, "llm_rank": 0.1}}
    assert config_from_meta(recorded) == cfg
    legacy = meta_config(resolve_eval_config(Settings(), None))
    assert "fusion" not in legacy["ranking"]
    assert config_from_meta(legacy).ranking_fusion is None


# ---- recall_order 召回序直通（2026-12-28 对照臂） ----

def test_recall_order_parse_single_leg():
    """直通词表项解析：单腿 recall_order → RankStrategySpec("recall_order")
    （参数字段缺省无语义——泛化解析零改动）。"""
    cfg = resolve_eval_config(Settings(), {
        "ranking": {"strategies": [{"type": "recall_order"}]}})
    assert cfg.ranking_strategies == (RankStrategySpec("recall_order"),)


def test_recall_order_combination_rejected():
    """直通与其他排序腿混交 → 拒绝（不静默忽略多余腿）。"""
    with pytest.raises(ValueError, match="单独使用"):
        resolve_eval_config(Settings(), {
            "ranking": {"strategies": [{"type": "recall_order"},
                                       {"type": "relevance_est"}]}})


def test_recall_order_per_dir_retention_rejected():
    """直通 × per_dir 保留 → 拒绝（设计非目标：阈值语义依赖排序分数）。"""
    with pytest.raises(ValueError, match="单独"):
        resolve_eval_config(Settings(), {
            "ranking": {"strategies": [{"type": "recall_order"}],
                        "retention": "per_dir"}})


def test_recall_order_mount_scopes_rejected():
    """直通 × 挂载级粒度 → 拒绝（挂载打分段是独立 LLM 调用，破坏单调用
    对照语义）。"""
    with pytest.raises(ValueError, match="挂载"):
        resolve_eval_config(Settings(), {
            "ranking": {"strategies": [{"type": "recall_order"}]},
            "target_scopes": ["scene"]})


def test_recall_order_confidence_rejected():
    """直通 × 置信度 → 拒绝（既有校验二覆盖：无 relevance_est——pin 防回归）。"""
    with pytest.raises(ValueError, match="置信度"):
        resolve_eval_config(Settings(), {
            "ranking": {"strategies": [{"type": "recall_order"}]},
            "confidence": {"enabled": True}})


def test_recall_order_weighted_fusion_rejected():
    """直通 × weighted 融合 → 拒绝（既有校验四覆盖：需 ≥2 路且
    relevance_est 在场——pin）。"""
    with pytest.raises(ValueError, match="加权融合"):
        resolve_eval_config(Settings(), {
            "ranking": {"strategies": [{"type": "recall_order"}],
                        "fusion": {"type": "weighted"}}})


def test_recall_order_meta_roundtrip():
    """meta 往返保真（retry 场景 config_from_meta）：整 config 相等、
    ranking_strategies 恰为单腿 recall_order。"""
    cfg = resolve_eval_config(Settings(), {
        "ranking": {"strategies": [{"type": "recall_order"}]}})
    assert config_from_meta(meta_config(cfg)) == cfg
    assert config_from_meta(meta_config(cfg)).ranking_strategies == (
        RankStrategySpec("recall_order"),)


def test_recall_order_rejects_extra_params():
    """直通条目仅 type 有效（spec §3.1；词表纪律：参数不得静默忽略——
    deferred minor 3 的严格修复）：带任意排序腿参数 → ValueError。"""
    for entry in ({"type": "recall_order", "top_k": 5},
                  {"type": "recall_order", "criterion": "audience"},
                  {"type": "recall_order", "input_domain": "pool"}):
        with pytest.raises(ValueError, match="仅 type 有效"):
            resolve_eval_config(Settings(),
                                {"ranking": {"strategies": [entry]}})


# ---- prompt 变体参数（弱模型提升实验 2026-12-29）----

def test_recall_prompt_param_resolve_and_vocab():
    """召回策略条目 prompt 参数：缺省 default；显式 emotion_synonym 生效；
    词表外 ValueError（拼错的变体名不得静默当缺省——对照臂纪律）。"""
    cfg = resolve_eval_config(Settings(), {})
    assert all(s.prompt == "default" for s in cfg.recall_strategies)
    cfg = resolve_eval_config(Settings(), {
        "recall": {"strategies": [
            {"type": "vector_global"},
            {"type": "llm_global", "top_k": 50,
             "prompt": "emotion_synonym"}]}})
    assert cfg.recall_strategies[0].prompt == "default"
    assert cfg.recall_strategies[1].prompt == "emotion_synonym"
    with pytest.raises(ValueError, match="prompt"):
        resolve_eval_config(Settings(), {
            "recall": {"strategies": [
                {"type": "llm_global", "prompt": "nope"}]}})


def test_recall_prompt_meta_roundtrip():
    """prompt 参数 meta 留痕可逆映射；老 meta 无 prompt 键 → default
    （本参数引入前落盘的 run 重试不误入变体口径）。"""
    cfg = resolve_eval_config(Settings(), {
        "recall": {"strategies": [
            {"type": "vector_global"},
            {"type": "llm_global", "prompt": "emotion_synonym"}]}})
    meta = meta_config(cfg)
    assert meta["recall"]["strategies"][1]["prompt"] == "emotion_synonym"
    assert config_from_meta(meta).recall_strategies[
        1].prompt == "emotion_synonym"
    keyless = meta_config(cfg)
    for entry in keyless["recall"]["strategies"]:
        entry.pop("prompt")
    assert config_from_meta(keyless).recall_strategies[1].prompt == "default"


def test_relevance_prompt_resolve_vocab_and_meta_roundtrip():
    """scorer.relevance_prompt：缺省 default；显式 genre 生效；词表外
    ValueError；meta round-trip + 老 meta 无键 → default。"""
    assert resolve_eval_config(Settings(), {}).relevance_prompt == "default"
    cfg = resolve_eval_config(Settings(), {
        "scorer": {"relevance_prompt": "genre"}})
    assert cfg.relevance_prompt == "genre"
    with pytest.raises(ValueError, match="relevance_prompt"):
        resolve_eval_config(Settings(), {
            "scorer": {"relevance_prompt": "nope"}})
    meta = meta_config(cfg)
    assert meta["scorer"]["relevance_prompt"] == "genre"
    assert config_from_meta(meta).relevance_prompt == "genre"
    keyless = meta_config(cfg)
    keyless["scorer"].pop("relevance_prompt")
    assert config_from_meta(keyless).relevance_prompt == "default"
