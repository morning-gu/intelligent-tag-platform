"""ProduceTrace：closed 生成管线漏斗追踪的被动采集器（管线追踪 Task 1）。

closed producer 在既有流程点上顺路上报（可选参数 `trace`，None 时走与
旧代码逐字节相同的路径——采集器纯旁观，不参与任何判定、不影响任何
丢弃/选择结果），本模块只负责收集与快照，是 generation 包的叶子：

- 候选：recall 后按批入册（身份/目录/召回分/批次序），结局由 `resolve`
  在各丢弃点回填。outcome 六值枚举 `kept | unmentioned | gate |
  unmountable | m_cap | scored`（dir_asset/dir_online 来源目录剔除属召回口径——
  候选根本入不了册，不入 trace）；`scored` 是 v5 臂（closed-scorer
  Phase 1+2）relevance 腿出分后的中间态——applicability 预填、终局
  kept/m_cap/gate 由选择阶段覆盖回填，legacy 臂不产出该值（纯 additive）；
  `unmentioned` 无显式上报点，快照时对结局为 None 的候选归一补齐；
- 整库直选对照臂（2026-12-20，closed/direct_select.py）：没有召回环节
  ——全部可选标签一次入册，`recall` 为 None（不伪造召回分，快照原样
  透出 null）、batch=0；选中者结局 `kept`（sf=1.0、applicability 留空），
  其余保持 `unmentioned`；批次行 dir_id 是臂标签 `"direct"`（与 v5 腿
  标签同样不是真实目录 id）；
- 批次：每批解析成功后记一次（目录/批序/候选数/是否重试），原始输出
  只存最终成功那份（首败原文仅存留于 producer 的 warning 日志）。v5 臂
  （closed-scorer Phase 1+2）的批次行 dir_id 是腿标签（"relevance"/
  "evi_{leg}"）而非真实目录 id——legacy 臂才是目录 id，跨臂消费 trace
  （snapshot/llm_raw）时勿混读；
- 编造 id：按判定出现次序累积，不去重；
- max_tags：全局输出上限 M（策略原值）；
- 阶段 token 用量（closed 片内并发 + 用量统计 2026-12）：`note_usage`
  按管线四阶段 recall / relevance / evidence / confidence 累加每次
  LLM 调用的 usage（calls/prompt_tokens/completion_tokens 三键口径，
  复用 capabilities.llm.usage.accumulate_usage——该模块零 tagplatform
  依赖，import 不违分层红线）。埋点在调用方 resp 返回后；stage 名由
  调用方给定，本模块不校验枚举（未来新增阶段零改动）。重试是真调用
  ——每次 attempt 各记一次；失败调用 resp.ok=False 时调用方直接 raise
  不 note（usage 本就为空）。snapshot 新键 "stage_usage"：
  {stage: {calls, prompt_tokens, completion_tokens}}，无任何上报 → {}
  （消费方按缺阶段=零处理，老快照无该键同理）。
- 阶段耗时（耗时分析后埋点 2026-12）：`note_timing` 按同四阶段累加每次
  LLM 调用的端到端延迟（LLMResponse.latency_ms——含信号量排队与重试
  退避的客户端总延迟，瓶颈归因口径）。与 note_usage 同点埋设、同锁
  计数，保持 calls 口径一致。snapshot 新键 "stage_timing"：
  {stage: {calls, total_ms, min_ms, max_ms}}，延迟缺失（None，测试
  替身/旧客户端）不计入统计；无任何上报 → {}（消费方按缺阶段=零处理，
  老快照无该键同理）。

片内并发（closed producer _score_mount_pools 多锚点并行打分）使
resolve/note_batch/note_usage 可能多线程并发上报：所有写方法与
snapshot/raw_rows 读方法统一持 `threading.Lock`——锁粒度为整方法，
单次 produce 内上报频次（每锚点每标签常数次）远低于锁竞争阈值，
不加读写锁。

消费侧（后续任务）：`snapshot()` 供评测 run 目录落盘与 API/前端透出，
`raw_rows()` 专供 llm_raw 文件落盘——原始输出不进 snapshot（即不进
raw_results 正典行、不进 API 载荷）。

分层红线：本模块不得 import generation 包内任何模块（避免与
base/closed/open 成环），也不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from tagplatform.capabilities.llm.usage import accumulate_usage

# 快照对"没有结局上报"的候选的归一值（召回在册但模型未提及）
OUTCOME_UNMENTIONED = "unmentioned"


@dataclass
class TraceCandidate:
    """单条召回候选的追踪行。

    身份四字段（tag_id/tag_name/dir_id/recall）与批次序在入册时定死；
    结局三字段（outcome/applicability/sf）由 `resolve` 回填，末次为准。
    `recall` 可为 None——整库直选臂没有召回分（接口载荷与前端类型
    已允许为空），多腿打分管线入册时恒带余弦分。

    Phase 3（场景/角色级多挂载实例）：同 tag_id 在 scene/character 池
    逐锚点产出多实例——身份键从 tag_id 扩为 (tag_id, target_type,
    target_id) 复合键：`target_type/target_id` 缺省 ("content", "") 即
    content 池单实例形态（向后兼容——content 路径调用不传 target 两参，
    行为不变）。snapshot 候选行随带 target_type/target_id（旧快照行缺
    该两键的消费方按缺省回退 content 粒度）。
    """

    tag_id: str
    tag_name: str
    dir_id: str
    recall: float | None
    batch: int
    target_type: str = "content"
    target_id: str = ""
    outcome: str | None = None
    applicability: int | None = None
    sf: float | None = None


class ProduceTrace:
    """closed produce 全流程漏斗的被动收集器。

    采集纪律（与 producer 的接口约定）：
    - `add_candidates` 按批入册，dict 按 add 序保序（快照候选行序 =
      召回批次序；Phase 3 场景/角色池按锚点序续接）；recall 按 tag_id
      去重，正常一次 produce 内同一 content 键不重复（scene/character
      池的复合键天然不撞）；
    - `resolve` 同复合键 (tag_id, target_type, target_id) 重复调用末次
      为准（先中间态后终局的覆盖合法，三个结局字段整行覆盖）；未注册
      键为 no-op（编造 id 不经 resolve，走 `note_fabricated`）；
    - `snapshot()` 返回深拷贝 dict（消费方改不动内部状态），批次行不带
      原始输出；
    - 全方法线程安全（片内并发多锚点并行上报，锁见模块 docstring）。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._candidates: dict[tuple[str, str, str], TraceCandidate] = {}
        self._batches: list[dict] = []
        self._fabricated: list[str] = []
        # 未上报时为 0；producer 流程恒在候选入册前 set_max_tags
        self._max_tags: int = 0
        self._stage_usage: dict[str, dict] = {}
        # 阶段耗时 {stage: {calls, total_ms, min_ms, max_ms}}（note_timing）
        self._stage_timing: dict[str, dict] = {}

    def set_max_tags(self, m: int) -> None:
        """记录全局输出上限 M（策略原值；选择阶段的钳负兜底不改追踪值）。"""
        with self._lock:
            self._max_tags = m

    def add_candidates(self, rows: list[TraceCandidate]) -> None:
        """按批入册候选行（复合键 (tag_id, target_type, target_id)）。"""
        with self._lock:
            for row in rows:
                key = (row.tag_id, row.target_type, row.target_id)
                self._candidates[key] = row

    def note_batch(self, dir_id: str, batch: int, n: int,
                   parse_retried: bool, raw: str) -> None:
        """记录一个解析成功的批次；raw = 最终成功那次输出的全文。"""
        with self._lock:
            self._batches.append({
                "dir_id": dir_id,
                "batch": batch,
                "n": n,
                "parse_retried": parse_retried,
                "content": raw,
            })

    def note_fabricated(self, tag_id: str) -> None:
        """记录一个编造/越组 id（按判定出现次序累积，不去重）。"""
        with self._lock:
            self._fabricated.append(tag_id)

    def note_usage(self, stage: str, usage: dict | None) -> None:
        """按管线阶段累加一次 LLM 调用的 token 用量。

        stage 为管线阶段名（recall/relevance/evidence/confidence，
        不校验枚举——未来新增阶段零改动）；usage 为响应侧用量 dict，
        None/空按零调用仍计 calls（调用确已发生，只是没拿到用量）。
        """
        with self._lock:
            accumulate_usage(self._stage_usage.setdefault(stage, {}), usage)

    def note_timing(self, stage: str, latency_ms: int | None) -> None:
        """按管线阶段累加一次 LLM 调用的端到端延迟（毫秒）。

        latency_ms 为 LLMResponse.latency_ms（含排队与重试退避的客户端
        总延迟）；None（测试替身/旧客户端未测）不计入——calls 与
        stage_usage 的口径因此可能差 None 那几次，属预期。
        """
        if latency_ms is None:
            return
        with self._lock:
            total = self._stage_timing.setdefault(
                stage, {"calls": 0, "total_ms": 0,
                         "min_ms": latency_ms, "max_ms": latency_ms})
            total["calls"] += 1
            total["total_ms"] += latency_ms
            total["min_ms"] = min(total["min_ms"], latency_ms)
            total["max_ms"] = max(total["max_ms"], latency_ms)

    def resolve(self, tag_id: str, outcome: str, *,
                applicability: int | None = None,
                sf: float | None = None,
                target_type: str = "content",
                target_id: str = "") -> None:
        """回填候选结局；复合键末次为准，未注册键静默 no-op。

        target 两参缺省即 content 池单实例形态——content 路径的既有调用
        不带该两参，行为不变（Phase 3 additive 红线）。scene/character
        池按实例键调用（同 tag_id 多实例互不覆盖）。
        """
        with self._lock:
            row = self._candidates.get((tag_id, target_type, target_id))
            if row is None:
                return
            row.outcome = outcome
            row.applicability = applicability
            row.sf = sf

    def snapshot(self) -> dict:
        """深拷贝快照；outcome None 归一 "unmentioned"，批次行不带 content。

        候选行带 target_type/target_id（Phase 3 实例维度——旧 run 快照
        无此两键，消费方缺键回退 content 粒度）；stage_usage 为四阶段
        token 用量 {stage: {calls, prompt_tokens, completion_tokens}}
        深拷贝（旧 run 快照无该键——消费方按缺键=零处理）。
        """
        with self._lock:
            return {
                "max_tags": self._max_tags,
                "candidates": [
                    {
                        "tag_id": row.tag_id,
                        "tag_name": row.tag_name,
                        "dir_id": row.dir_id,
                        "recall": row.recall,
                        "batch": row.batch,
                        "target_type": row.target_type,
                        "target_id": row.target_id,
                        "outcome": (row.outcome if row.outcome is not None
                                    else OUTCOME_UNMENTIONED),
                        "applicability": row.applicability,
                        "sf": row.sf,
                    }
                    for row in self._candidates.values()
                ],
                "batches": [
                    {key: b[key]
                     for key in ("dir_id", "batch", "n", "parse_retried")}
                    for b in self._batches
                ],
                "fabricated": list(self._fabricated),
                "stage_usage": {stage: dict(total)
                                for stage, total in
                                self._stage_usage.items()},
                "stage_timing": {stage: dict(total)
                                 for stage, total in
                                 self._stage_timing.items()},
            }

    def raw_rows(self) -> list[dict]:
        """LLM 原始输出行（含 content=成功份全文），专供 llm_raw 落盘。"""
        with self._lock:
            return [dict(b) for b in self._batches]


class StageUsageLLM:
    """LLM 用量记录代理：转发 complete，按固定阶段记一次调用用量。

    供不改签名就能埋点的调用方使用（置信度环节 apply_confidence 无
    trace 形参——永不抛错的降级红线不动它的签名，调用方把 llm 包成本
    代理传入，内部所有 llm.complete 调用即被记入 stage_usage）。resp
    返回后记录：调用确实发生，usage 缺失按零 tokens 计 calls；延迟
    （resp.latency_ms，None 不计）同步记入 stage_timing。其余
    属性经 __getattr__ 原样透传（代理只拦截 complete）。
    """

    def __init__(self, inner, trace: ProduceTrace, stage: str) -> None:
        self._inner = inner
        self._trace = trace
        self._stage = stage

    def complete(self, *args, **kwargs):
        resp = self._inner.complete(*args, **kwargs)
        self._trace.note_usage(self._stage, resp.usage)
        self._trace.note_timing(self._stage, getattr(resp, "latency_ms", None))
        return resp

    def __getattr__(self, name: str):
        return getattr(self._inner, name)
