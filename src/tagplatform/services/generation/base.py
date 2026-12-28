"""TagProducer 协议、生成契约 dataclass 与生产器注册表（Task 3）。

生成引擎的协议层：四个 dataclass（GenerationPolicy/GenerationSpec/
Evidence/ProducedTag）定义调度与审核两侧共享的契约；TagProducer 协议
约定一种生成模式实现的最小接口；注册表为模块级 dict（照抄阶段 1
`tagplatform/adapters/base.py` 模式，单进程足够，不做插件发现）。

反失败承诺一（设计文档 §9.2）：新增第三种生成模式 = 新实现类 +
`register_producer` 注册即可，调度（Task 8 经 `get_producer(task.mode)`
分发）、审核与前端自动兼容。closed/open 两个实现在任务 5/6 的各自
模块导入时自动注册，本模块不含任何实现。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.generation import OpenGenerationBatch

if TYPE_CHECKING:
    from tagplatform.services.generation.provenance import CandidateSource
    from tagplatform.services.generation.open.types import FilmReference
    from tagplatform.services.generation.open.prompt_samples import PromptSampleBatch
    from tagplatform.services.generation.trace import ProduceTrace


@dataclass
class GenerationPolicy:
    """单任务生成策略：产出上限、置信度门槛与目录范围。

    - `dir_ids`：本次生成的范围（目录 id 列表；空 = 全库）。closed 只在这些
      目录（含子目录）里召回，open 只在这些目录里对齐与产新词；
    - `allow_new_tags`：是否允许产出库外新词。False 时只出"命中库内"的行，
      适合只做补全、不想扩库的场景；
    - `max_tags`：closed 的全局输出上限 K（未设 None → closed 按 10；
      v10 起组内最高 Sf 严格大于 closed_selection_threshold 的有效目录才享
      每目录保底，保底间按 Sf 竞争截断，剩余按 Sf 补足）。开放侧自拍板
      1/8 起复用为内容级 Top-N：全局 content 上限 = max_tags、每目录 =
      ceil(max_tags/参与 content 目录数)，未设回落现状 10/2（兼容红线）。
      websearch 的奖项上限已与本字段解耦（v10 钉常量 30）；
    - `max_tags_per_dir`：单目录产出上限（0 = 不限），防止一个目录刷满队列
      （仅 open 的一、二阶段使用）；
    - `search_provider`：联网搜索供应商（`bocha` | `baidu` |
      `wikipedia`，仅 websearch 使用）——由前端在联网搜索模式下选择，
      落 policy_json 留痕，重试同一任务时沿用原供应商；
    - `search_providers`：联网搜索供应商多选（v7 function calling
      智能体把各家工具 schema 并列下发，仅 websearch 评测任务使用；
      可选 `bocha` | `baidu` | `wikipedia` | `douban`）——None 走
      `search_provider` 单供应商旧口径（打标任务/旧评测）；显式列表
      时 v7 逐家注册搜索工具（豆瓣按勾选与全局开关双门控），v5/v6
      取第一家单发。落 policy_json 留痕，重试沿用；
    - `web_memes_provider`：开放模式开启网络热梗搜索时指定的供应商
      （`qianfan` | `bocha`）；
    - `websearch_flow`：联网搜索流程版本（`v7` function calling 智能体 |
      `v6` 新流程 | `v5` 旧流程，仅 websearch 使用）——打标任务缺省 v7，
      v6/v5 只在联网评测任务里可用（对照臂）；
    - `websearch_keyword_source`：联网检索词来源（`custom` 定制关键字 |
      `generated` 模型生成，仅 websearch 的 v6/v5 消费；v7 检索词由模型
      自主决定，不消费该字段）——打标任务固定 custom，generated 只在
      联网评测任务里可用；
    - 合批参数可随开放任务保存，旧任务留空时使用服务配置。
    """

    # 未设 None（dataclass 直通，类型不校验）：closed 按 _MAX_TAGS 回落、
    # open 按现状 10/2 回落——默认值不能钉 10，否则与显式 10 不可区分，
    # 开放侧 Top-N 的"未设逐字节不变"红线无从判别（拍板 1）
    max_tags: int | None = None
    min_confidence: float = 0.7
    dir_ids: list[str] = field(default_factory=list)
    target_scopes: list[str] | None = None
    allow_new_tags: bool = True
    catalog_hits_consume_quota: bool = True
    max_tags_per_dir: int = 0
    search_provider: str = "bocha"
    # 联网搜索供应商多选（v7 并列下发、v5/v6 取第一家）：None = 旧单供应商
    # 口径（打标任务/旧评测 meta 无此键，retry 反解 GenerationPolicy(**meta)
    # 天然回落 None），显式列表才进入多选语义
    search_providers: list[str] | None = None
    generation_batch: OpenGenerationBatch | None = None
    web_memes_enabled: bool | None = None
    web_memes_provider: str | None = None
    film_references_enabled: bool = False
    film_references_dataset_root: str | None = None
    # ---- v6/v7 增量（联网标签流程）：流程版本与检索词来源 ----
    # v6 是 producer 预检索 + 关键字归纳；v7 是 function calling 智能体
    # （搜索工具交给模型自主调用）。缺省 v7（新流程）；旧任务的策略
    # JSON 落库无此二字段时走同样缺省，eval 侧按需覆写。v6 保留作
    # 评测对照臂。websearch_keyword_source 仅 v6 消费（v7 检索词由模型
    # 自主决定）。
    websearch_flow: str = "v7"
    websearch_keyword_source: str = "custom"


@dataclass
class Evidence:
    """单条标签证据：锚定到统一内容 JSON 的场景时间区间。"""

    scene_id: str
    start_ms: int
    end_ms: int
    description: str
    #: 联网检索证据的来源链接（联网搜索模式填充；库内锚点证据为 None）。
    #: 尾部可选字段：既有位置构造/序列化按 asdict 自然带上，additive 无破坏。
    url: str | None = None


@dataclass
class ProducedTag:
    """Producer 产出的一枚候选标签（审核前的中间态，不直接入库）。

    - `origin` 是**库内命中判定**：`"catalog"` 命中库内标签（tag_id 必填、
      candidate_* 为 None）、`"generated"` 模型新造候选（tag_id 为 None、
      candidate_* 描述新标签）。注意它与 `pre_asset_tag.origin` 列（任务的
      closed/open 产出来源）不是同一概念，落库时由任务模式决定。
    - `dir_id`：候选归属目录。catalog 取标签自身所在目录；generated 取
      开放生成时绑定的可扩充目录。
    - `target_type/target_id`：挂载粒度与挂载点，由目录的 applicable_scope
      决定——content → asset_id、scene → scene_id、character → character_id。
    - `alias_name`：命中库内时模型给出的原词（同名时为空）。它将来写进
      `tag_define.aliases`，本期先随行保存，供入库预览用。
    - `level` 在开放模式等于最终挂载范围。
    - `tag_type`：产出标签的值类型（`val_fixed` 固定值 | `val_generalized`
      泛化值）——v6 新流程的产出契约为 None 缺省（v5 产出不带此字段），
      随 results.json 行落盘留痕。
    """

    origin: str  # "catalog" | "generated"
    tag_id: str | None
    tag_name: str
    candidate_type: str | None
    candidate_description: str | None
    relevance_score: float | None
    # None = 未计算置信度（closed_confidence_enabled 关闭；区别于置信度
    # 环节降级失败时保留的 producer 原值）
    confidence: float | None
    evidence: list[Evidence]
    # 取证层级：开放取最终挂载范围，闭环使用原有默认值。
    level: str = "film"
    # ---- v2 增量：目录归属与挂载点 ----
    dir_id: str | None = None
    target_type: str = "content"
    target_id: str | None = None
    target_name: str | None = None
    alias_name: str | None = None
    generation_reason: str | None = None
    # ---- 置信度计算（2026-12）：三模态证据强度的原始读数（1–5）----
    # closed producer 从判定里带出 {"content": 4, "scene": 5, "frame": 4}
    # 形态；Cmod（跨模态一致性）在置信度环节读它取差。open 产出不填
    #（置信度只对 closed 计算）。向后兼容：默认 None。
    evidence_scores: dict[str, int] | None = None
    # ---- v4 增量（D8）：适用性判定理由 ----
    # closed producer 从 v4 契约的 applicability.reason 带出（parse 层已
    # 拒绝空值），Cver 核验材料拼「打分理由：」行（None 时省行）。
    # open 产出不填（置信度只对 closed 计算）。向后兼容：默认 None。
    applicability_reason: str | None = None
    candidate_sources: list[CandidateSource] = field(default_factory=list)
    # ---- v6 增量（联网标签新流程）：产出标签的值类型 ----
    # None = 未标注（v5 产出行与旧任务行缺省；区别于空串）。
    tag_type: str | None = None
    # ---- 审核详情投影（Task 2）：评审读数与判定随标签正典保存 ----
    # None 表示该维度未产出；dict 与 bool 保持 producer 原始读数，
    # build_review_detail 负责投影成 versioned JSON 契约。
    semantic_similarity_score: float | None = None
    content_relevance_score: int | None = None
    content_relevance_reason: str | None = None
    evidence_sufficiency_score: float | None = None
    evidence_reasons: dict[str, str] | None = None
    semantic_quality_score: int | None = None
    semantic_quality_reason: str | None = None
    tag_value_score: float | None = None
    tag_value_scores: dict[str, int] | None = None
    tag_value_reasons: dict[str, str] | None = None
    quality_passed: bool | None = None
    quality_decision_reason: str | None = None


@dataclass
class GenerationSpec:
    """单次生成的完整输入：任务标识 + 内容 + 策略 + 渲染后 prompt。

    `library` 是本轮的标签库（JSON 模拟）；None 表示按无库运行（对齐与
    新词归属都退化为"没有可参照的库"）。
    """

    task_id: str
    asset_id: str
    content: ContentJSON
    policy: GenerationPolicy
    prompt_text: str
    run_id: str
    library: object | None = None
    prompt_samples: PromptSampleBatch | None = None
    frames_by_scene: dict[str, tuple[Path | str, ...]] = field(default_factory=dict)
    # 读取本片 content.json 的目录。纯内存内容没有对应的帧目录。
    asset_dir: Path | None = None
    # 闭环 run 级配置快照（closed.run_config.ClosedRunConfig，2026-12）：
    # 非 None 时 closed producer/confidence 读它而非 settings（评测 per-run
    # 配置注入通道，起跑一次定格、run 内恒定）；None = 生产链回落 settings
    # 现值。类型取 object 与 library 同款——producer/confidence 鸭子类型直读
    # 属性，避免 base → closed 顶层 import（closed 注册时反向 import base）。
    closed_config: object | None = None
    # ---- 消融实验（2027-01）：本片生成携带的输入档位 ----
    # None = 全量档（剧情+台词+关键帧，现行为，三栏打分契约）；frozenset
    # 的元素为 {"plot", "dialogue", "frame"} 的子集，语义：
    #   "dialogue" 缺席 → content 文本滤除台词行、关台词情绪回推；
    #   "frame" 缺席 → 关键帧不随请求发送、打分契约去 frame 栏改两栏。
    # 元素集合与合法档位由 assemble.build_spec 归一与校验（不合法值
    # ValueError），此处仅携带。
    input_modalities: frozenset[str] | None = None
    # 评测过滤（Phase 2c）：None=全量（生产链零变化），非 None 时 closed 场景池只打这些 GT 场景。
    eval_scene_ids: frozenset[str] | None = None
    # 开放生成可按目录提供相似影片标签，只用于全片生成；静态传入或在线检索均可。
    film_references: tuple[FilmReference, ...] = ()
    # 预加载好的参考片向量池（FilmReferencePool），用于在线检索当前新片的相似参考影片。
    reference_pool: object | None = None


class TagProducer(Protocol):
    """标签生成器协议。

    约定：
    - `mode` 唯一标识生成模式（closed/open 在各自模块导入时注册），同一
      mode 不可重复注册；
    - `produce` 返回 ProducedTag 列表，允许返回空列表（生成不出来
      不算失败）；
    - `builds_prompt`：本模式是否自拼 prompt（True = spec.prompt_text
      传空串，装配不渲染模板；False = 装配统一取本地模板常量渲染）——
      producer 声明需求、装配统一响应，调度侧零 if-else/getattr 探测；
    - `prompt_version`：口径版本字符串（任务表 TEXT 列留痕，如 closed
      的 "1"、open 的 "open-v1-rewrite"），换算法时能区分历史结果。

    Task 4 起后两者为协议成员：实现类漏声明在 `register_producer` 注册
    时即抛 TypeError（非调用时）——动态扩展承诺的护栏，漏实现成员不允许
    静默写空口径进 generation_task。

    `produce` 的 `trace` 为可选漏斗追踪收集器（trace.py ProduceTrace）：
    实现方可顺路采集，None 时必须走与旧代码完全相同的路径（生产路径
    零行为变化红线）；不采集的模式（open）接受并忽略。
    """

    mode: str
    builds_prompt: bool
    prompt_version: str

    def produce(
        self,
        spec: GenerationSpec,
        llm,
        embedder,
        trace: ProduceTrace | None = None,
    ) -> list[ProducedTag]:
        """按 spec 生成候选标签列表。"""
        ...


# 模块级注册表：mode -> 生成器实例（同 adapters 模式，单进程足够）
_REGISTRY: dict[str, TagProducer] = {}


def register_producer(producer: TagProducer) -> None:
    """注册生成器；mode 重复抛 ValueError；缺协议声明成员抛 TypeError。

    协议校验在注册时显式进行（hasattr + isinstance）：Python Protocol 的
    runtime_checkable 只查方法存在、不查属性成员，靠它兜不住"漏声明
    builds_prompt/prompt_version"的实现——这里在注册入口拒绝，错误在
    接线时暴露而非首次调用时。
    """
    if producer.mode in _REGISTRY:
        raise ValueError(
            f"生成器 mode 已注册: {producer.mode}（可用: {list_producers()}）"
        )
    missing = [name for name in ("builds_prompt", "prompt_version")
               if not hasattr(producer, name)]
    if missing:
        raise TypeError(
            f"生成器 {type(producer).__name__} 缺少 TagProducer 协议声明成员: "
            f"{missing}（协议要求 builds_prompt: bool 与 prompt_version: str，"
            "注册时校验——漏实现成员禁止静默落库空口径）")
    bad = []
    if not isinstance(producer.builds_prompt, bool):
        bad.append("builds_prompt（须为 bool）")
    if not isinstance(producer.prompt_version, str):
        bad.append("prompt_version（须为 str）")
    if bad:
        raise TypeError(
            f"生成器 {type(producer).__name__} 协议声明成员类型不符: "
            f"{'、'.join(bad)}")
    _REGISTRY[producer.mode] = producer


def get_producer(mode: str) -> TagProducer:
    """按 mode 取生成器；未注册抛 KeyError，信息列出可用 mode。"""
    try:
        return _REGISTRY[mode]
    except KeyError:
        raise KeyError(
            f"未注册的生成器 mode: {mode!r}（可用: {list_producers()}）"
        ) from None


def list_producers() -> list[str]:
    """列出全部已注册 mode（排序返回，保证确定性）。"""
    return sorted(_REGISTRY)
