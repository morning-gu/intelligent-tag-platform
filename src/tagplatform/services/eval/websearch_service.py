"""联网搜索评测干跑运行器（WebSearchEvalService）：守护线程 + run 生命周期。

与闭环（service.py）/ 开放（open_service.py）运行器同构：起跑校验 →
起跑时 `load_assembly_context("websearch", library=...)` 装配一次（快照
语义，库/策略在起跑定格，随 _WebSearchJob 快照携带——数据层重构
Task 10：库经 start 的 library 形参显式传入，编排层 library_from_xlsx 读
磁盘 xlsx 桥接，评测链零 DB）→ daemon worker 持线程池逐片
produce → 终态落盘。每片走与正式生成零漂移的路径：`build_spec`（同一装配
函数对的纯内存第二级）→ `WebSearchProducer.produce`（producer 本就不落
库，第二参传 None），干跑全程对业务表零写入；评测产物只写
`settings.websearch_eval_output_root/<run_id>/`：起跑即写 meta.json
骨架（status=running——进程中断可被历史扫描标 interrupted）、每片完成
锁内追加 progress.jsonl、运行中增量发布 live.json（报告组装的实时版）、
终态由 worker 主线程写 meta + raw + 报告三件套
（assemble_websearch_report → write_websearch_report，report.json /
report.md / metrics.csv）。联网搜索生产器不落审计（无 audit/ 目录，
produce 调用无 report_dir 传参需求）。

**无评审**：联网搜索产出是「检索 + 抽取」的统计型事实（按目录归纳的
固定值/泛化值标签），没有排序真值也没有可争辩的三维质量判定，本服务
没有评审步骤——报告只做按目录指标与过滤漏斗（websearch_report v3），
open 的 review/rereview/diagnostics 全链路不存在。

**真值（Task 7 新格式）**：`gt/*.csv` 三列 `movieId,dirName,tagName`
（一行一个标签，无分值语义）；起跑 `load_websearch_gt` 现读（表头不是
联网三列——含闭环格式——阻断起跑），真值目录名必须都在库的 dir_online
目录名集合里，`websearch_usable_movies` 取可用片清单。meta["gt"] 落
`{"directories": [dirName, …], "tags": {movieId: {dirName: [tagName,
…]}}, "mismatched": […]}` 快照，报告比对与 retry 重建共用。

**单片结果行**：`WebSearchMovieResult.directories` 按目录分组
（produce 审计条目为序 + 标签自带 dir_id 兜底归组），条目带
queries/hit_count/elapsed_ms（多轮调用审计键，固定调用行没有）与
tags/dropped/note——报告按 tool_rounds 键判漏斗
口径（固定调用行 funnel None）。

**producer 注入**：registry 单例 `WebSearchProducer()` 无 run 级 settings；
本服务起跑时按 run 级 settings 副本构造新实例并 `dataclasses.replace`
进装配快照（producer 构造器 `__init__(*, search_transport=None,
settings=None)` 全 keyword-only；produce 无 settings kwarg——settings
经实例持有）。测试经 monkeypatch 本模块的 `WebSearchProducer` 名字注入
替身（工厂返回 fake）。

**熔断**：完成序连续 ABORT_CONSECUTIVE(5) 片 produce 失败 → aborted
（余量片不再提交，在途片跑完，结果照记）——与闭环/open 同款语义，
本地重声明（两个运行器互不依赖，仅语义对齐）。

**跨服务合计（busy_probe，eval-concurrent 2026-12）**：closed / open /
websearch 的活跃 run 计入同一 `eval_max_active_runs` cap（全形态合计，
互斥语义退役）。装配层互挂探针（两对端 active_run_ids_lockless 拼接，
probe 契约 = tuple，Task 6 终接）。probe 必须是
**无锁读**：探测发生在本服务 start 持有自身锁的窗口内，若再取对端锁，两
服务互挂探针时即经典锁序倒置死锁（A 持 A 锁探 B、B 持 B 锁探 A）。读单个
Python 属性是原子的，无锁读安全；代价是良性竞态窗口——对端可能恰在本
服务探测通过与其自身注册之间放行（双方合计偏小、最坏超卖一两个 run），
窗口为各自锁内注册前几条语句的微秒级，且 cap 的目的是友好拒绝而非硬
事务边界，LLM 在途预算（llm_max_inflight）兜底——接受（与 closed/open
模块 docstring 同款说明）。

历史扫描：`history()` 扫 `websearch_eval_output_root/*/meta.json` 出
历史行：meta.status=running 且不在进程内注册表 → interrupted（进程死亡
在磁盘上可辨认）；指标三键（precision / recall / f1，列表级宏平均）由
websearch_report._read_websearch_summary 读该 run 的 report.json（缺失
全 None，宁缺勿假）。

分层红线：本模块不 import fastapi（设计文档 §9.4），不 import/call
persist_tags（评测只读）；评测产物只写
`settings.websearch_eval_output_root`。熔断/重试常量本地重声明。
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import secrets
import shutil
import threading
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timezone
from pathlib import Path

from tagplatform.services.eval.dataset import (
    _gt_path,
    load_movie_content,
    load_websearch_gt,
    select_movies,
    websearch_usable_movies,
)
from tagplatform.services.eval.report import _dump_json
from tagplatform.services.eval.websearch_report import (
    _read_websearch_summary,
    assemble_websearch_report,
    write_websearch_report,
)
from tagplatform.services.generation.assemble import (
    AssemblyContext,
    build_spec,
    load_assembly_context,
)
from tagplatform.services.generation.base import GenerationPolicy, ProducedTag
from tagplatform.services.generation.websearch.producer import (
    WebSearchProducer,
    prompt_version_for,
)
from tagplatform.services.generation.websearch.strategy import (
    STRATEGY_MULTI_TURN,
    effective_search_tools,
    validate_websearch_policy,
)
from tagplatform.services.tags.library import DIR_ONLINE, TagLibrary
from tagplatform.services.tags.library_xlsx import library_from_xlsx
from tagplatform.settings import Settings

__all__ = [
    "ABORT_CONSECUTIVE",
    "DEFAULT_CONCURRENCY",
    "EvalValidationError",
    "RETRY_PER_MOVIE",
    "RunActiveError",
    "RunBusyError",
    "RunState",
    "WebSearchEvalService",
    "WebSearchMovieResult",
]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- 干跑运行器（服务层）

# 单进程默认并发：与闭环/开放运行器同值（语义对齐，本地重声明，勿跨模块 import）
DEFAULT_CONCURRENCY = 4
# 每片重试次数（含首发共 1+2=3 次尝试）：沿用闭环/开放语义，本地重声明
RETRY_PER_MOVIE = 2
# 完成序连续失败达该数 → 中止余量：produce 系统性故障保险丝，本地重声明
ABORT_CONSECUTIVE = 5


class RunBusyError(RuntimeError):
    """并发评测 run 已达上限 `eval_max_active_runs`（closed/open/websearch
    全形态合计）——超限起跑显式拒绝（409 detail 带 cap 与活跃 ids）。"""


class RunActiveError(RuntimeError):
    """run 仍活跃（worker 在跑或在终态落盘收尾），不可删除——先取消/等收尾。"""


class EvalValidationError(ValueError):
    """评测起跑校验失败：数据集、选片、标签库或并发非法。"""


@dataclass
class WebSearchMovieResult:
    """单片干跑结果（联网搜索评测的原子产出，报告组装的输入）。

    - `directories`：按目录分组的产出（`_movie_directories` 组装，以
      produce 审计条目为序）：条目含 `dir_id`/`dir_name`/`note`/`tags`
      /`dropped` 与多轮调用流程的 `tool_rounds`/`tool_round_count`/`queries`
      /`hit_count`/`elapsed_ms`；`tags` 行 `{"tag_id","tag_name",
      "tag_type","origin","reason","evidence":[{"description","url"}]}`，
      `dropped` 行 `{"tag_id","tag_name","reason","cause"}`（归纳审计
      过滤）。固定调用行的条目没有 tool_rounds/elapsed_ms 等键
      （报告按 tool_rounds 键判漏斗口径）；
    - `ok=False` 时 `error` 记最后一次 produce 异常（含异常类型名），
      directories 清空（半截产出不可信）；ok 片没有任何目录条目时
      （producer 提前返回）逐目录合成零产出条目——真值非空目录的召回
      如实记 0，不因缺条目被报告漏掉；
    - `elapsed_ms` 覆盖该片全部尝试（含重试）。
    """

    tt: str
    title: str
    ok: bool
    error: str | None
    elapsed_ms: int
    directories: list[dict] = field(default_factory=list)


@dataclass
class RunState:
    """一次 run 的进度快照（`get` 返回副本，读方无锁安全）。

    形状与闭环/开放 RunState 一致（编排层复用同一响应模型）；
    finished_at：终态时刻（worker 落终态时盖章，运行中 None）。
    """

    run_id: str
    status: str
    done: int
    total: int
    failed: int
    started_at: str
    error: str | None = None
    finished_at: str | None = None


@dataclass(frozen=True)
class _WebSearchJob:
    """一次 run 的不可变上下文（start 时快照，worker 线程消费）。

    - `context` 是起跑时 `load_assembly_context("websearch")` 的装配快照，
      其 producer 已替换为 run 级 settings 副本构造的 WebSearchProducer
      实例（干跑循环经它走 build_spec，纯内存，run 中途改库行不影响本 run
      产出）；
    - `run_settings`：起跑时的 settings 副本（producer 构造时定格）；
    - `live`：实时报告状态 tt → WebSearchMovieResult（_publish_live 增量
      落 live.json）。受 service._lock 保护；仅运行期使用，终态以
      report.json 为准。
    """

    run_id: str
    movies: list[str]
    concurrency: int
    started_at: str
    meta: dict
    # 数据集根起跑快照：worker 懒加载 content.json 一律用 job 根——
    # 运行中页面切 override 不影响在跑 run（spec 隔离红线）
    dataset_root: str
    context: AssemblyContext
    run_settings: Settings
    # GT 快照（Task 9 约定形态：directories/tags/mismatched；起跑快照的
    # 独立引用，报告比对与 retry 重建共用）
    gt: dict | None = None
    live: dict = field(default_factory=dict)
    live_lock: threading.Lock = field(default_factory=threading.Lock)
    # 原地重试上下文（eval-retry 2026-12，spec §4.4）：None=正常起跑
    # （行为不变红线）；retry 入场携带种子/口径——worker 链四处带守卫的
    # 最小挂钩消费（results 预置、total 取源值、live 行序、retries 回填）
    retry_ctx: "_RetryCtx | None" = None


@dataclass(frozen=True)
class _RetryCtx:
    """原地重试的入场上下文（eval-retry 2026-12，spec §4.4；closed/open
    同构，复制主线不跨模块 import）。

    - `seed_results`：ok 行回构的结转结果（worker results 预置）；
    - `total`：源 run 的 meta.total（`_write_artifacts` 口径）；
    - `live_order`：源 meta.movies.ids 序——`_publish_live` 的行序/过滤源
      （结转 ok 行进 live 报告，banner done=结转数时明细一致）；
    - `scope`：本轮重试片集（终态回填 `meta.retries[-1]`）。
    """

    seed_results: tuple
    total: int
    live_order: tuple[str, ...]
    scope: frozenset


def _movie_directories(produced: list[ProducedTag], audit: dict,
                       dir_names: dict[str, str] | None = None) -> list[dict]:
    """产出标签 + 目录审计条目 → 单片结果行的 directories 列表。

    以审计条目为序（produce 按库序追加）；`produced` 标签按自身
    `dir_id` 归入对应条目的 `tags`（行形 `{"tag_id","tag_name",
    "tag_type","origin","reason","evidence":[{"description","url"}]}`）；
    审计里没有条目的目录（测试替身、旧形态——Review Focus）按标签自带
    `dir_id` 补一个只含 `tags` 的条目，否则指标会凭空少算。

    审计条目的多轮调用专属键（tool_rounds/tool_round_count/elapsed_ms）与
    双发审计键（ai_queries/search_error/second_hop）只在条目真的带了该
    键时透传——固定调用审计条目没有它们，结果行因此也没有（报告按
    tool_rounds 键判漏斗口径）。`note` 取审计条目的
    skipped_reason / dir_error（运行器没有 note 直传渠道）。
    `dir_names`（dir_id → 目录名）来自起跑库快照：审计条目缺 dir_name
    或补条目时回填，无映射 → 空串。
    """
    names = dir_names or {}
    grouped: dict[str, list[dict]] = {}
    for tag in produced:
        grouped.setdefault(tag.dir_id or "", []).append({
            "tag_id": tag.tag_id,
            "tag_name": tag.tag_name,
            "tag_type": tag.tag_type,
            "origin": tag.origin,
            "reason": tag.generation_reason,
            # 证据随标签行（producer 全片共享同一 Evidence 列表，逐标签
            # 转行；scene_id/start/end 是库内锚点概念，本模式无场景，
            # 报告面只需要描述 + 链接）
            "evidence": [{"description": ev.description, "url": ev.url}
                         for ev in tag.evidence],
        })
    entries: list[dict] = []
    for entry in audit.get("directories") or []:
        dir_id = entry.get("dir_id") or ""
        note = "；".join(text for text in (entry.get("skipped_reason"),
                                          entry.get("dir_error")) if text)
        item: dict = {
            "dir_id": dir_id,
            "dir_name": entry.get("dir_name") or names.get(dir_id, ""),
            "queries": entry.get("queries"),
            "hit_count": entry.get("hit_count"),
            "note": note,
            "tags": grouped.pop(dir_id, []),
            "dropped": entry.get("dropped") or [],
        }
        # 双发审计的 AI 腿与二跳留痕：只在条目带了该键时透传（固定调用
        # 单发/旧 run 审计没有，结果行不强加；报告层原样拷贝本行进
        # report.json/live.json，无需另改）。多轮调用的工具轮次审计键
        # （tool_rounds/tool_round_count）与交稿剥离留痕
        # （finalize_tools_stripped/post_finalize_tool_calls——2026-12-25
        # 指令遵循修复的量化口径）同一口径：带键即透传。
        for key in ("ai_queries", "search_error", "second_hop",
                    "elapsed_ms",
                    "tool_rounds", "tool_round_count",
                    "finalize_tools_stripped", "post_finalize_tool_calls",
                    "forced_finalize", "parse_retried", "citation_retried"):
            if key in entry:
                item[key] = entry[key]
        entries.append(item)
    for dir_id, tags in grouped.items():  # 没有审计条目的目录：只含 tags
        entries.append({"dir_id": dir_id, "dir_name": names.get(dir_id, ""),
                        "queries": None, "hit_count": None, "note": "",
                        "tags": tags, "dropped": []})
    return entries


def _empty_directories(job: "_WebSearchJob", note: str) -> list[dict]:
    """ok 片没有任何目录条目（producer 提前返回，如片名为空）→ 逐目录合成
    零产出条目。

    producer 提前返回时 audit 没有目录条目，`_movie_directories` 返回空
    列表——报告按（影片 × 目录）比对时该片真值不进分母，目录召回虚高，
    设计口径「真值非空而产出为空 → 精确率记空、召回率 0」落不了地。合成
    条目与正常条目同形（tags/dropped 空、queries/hit_count 无检索为 None、
    note 取资产级 skipped_reason，缺省空串）；多轮调用 run 补 null/空
    的智能体专属键，固定调用 run 不带（漏斗按 tool_rounds 键判口径，
    不得被合成条目误开）。目录清单取 run 真值快照的 directories（dir_id
    经起跑库快照回查，无同名目录 → 空串）。
    """
    gt_dirs = (job.gt or {}).get("directories") or []
    if not gt_dirs:
        return []
    ids_by_name: dict[str, str] = {}
    for directory in job.context.library.dirs():
        ids_by_name.setdefault(directory.dir_name, directory.dir_id)
    is_multi_turn = (job.context.policy.websearch_strategy
                     == STRATEGY_MULTI_TURN)
    entries: list[dict] = []
    for name in gt_dirs:
        entry: dict = {
            "dir_id": ids_by_name.get(name, ""),
            "dir_name": name,
            "queries": None,
            "hit_count": None,
            "note": note,
            "tags": [],
            "dropped": [],
        }
        if is_multi_turn:
            entry.update({"tool_rounds": [], "tool_round_count": 0,
                          "elapsed_ms": None})
        entries.append(entry)
    return entries


def _gt_mismatched(gt: dict[str, dict[str, list[str]]],
                   library: TagLibrary) -> list[dict]:
    """真值里不在固定值目录标签清单内的名称 → mismatched 行。

    口径（与真值转换脚本同款）：目录下的标签**全是固定值**（无任何
    val_generalized）时，真值名称必须在标签清单里——泛化值目录允许
    模型给出清单外的实际值（奖项名），不校验。行形
    `{"dir_name", "tag_name"}`，随 meta["gt"] 快照进报告
    （mismatched_gt_tags 段透出）。
    """
    tags_by_dir: dict[str, list] = {}
    for tag in library.tags():
        tags_by_dir.setdefault(tag.dir_id, []).append(tag)
    dir_ids_by_name: dict[str, list[str]] = {}
    for directory in library.dirs():
        if directory.dir_type == DIR_ONLINE:
            dir_ids_by_name.setdefault(directory.dir_name, []).append(
                directory.dir_id)
    mismatched: list[dict] = []
    for dir_name in sorted({name for names in gt.values() for name in names}):
        tags = [tag for dir_id in dir_ids_by_name.get(dir_name, [])
                for tag in tags_by_dir.get(dir_id, [])]
        if not tags or any(tag.tag_type == "val_generalized" for tag in tags):
            continue
        known = {tag.tag_name for tag in tags}
        for dir_tags in gt.values():
            for name in dir_tags.get(dir_name, []):
                if name not in known and {"dir_name": dir_name,
                                          "tag_name": name} not in mismatched:
                    mismatched.append({"dir_name": dir_name,
                                       "tag_name": name})
    return mismatched


def _now_iso() -> str:
    """UTC ISO 时间戳（含微秒：历史按 started_at 排序需可分辨同秒 run）。"""
    return datetime.now(timezone.utc).isoformat()


class WebSearchEvalService:
    """联网搜索评测干跑运行器：起跑校验 → 线程池逐片 produce → 终态落盘。

    DB 零写入红线（与闭环/开放同款）：起跑时
    `load_assembly_context("websearch", library=...)` 装配一次（Task 10
    起库经 start 的 library 形参显式传入——装配零 DB），`_run_movie` 只调
    `build_spec` 与 `context.producer.produce`（第二参传 None——producer
    本不落库），干跑循环全程零 DB 交互；评测唯一的写盘位置是
    `settings.websearch_eval_output_root/<run_id>/`。

    线程模型（镜像闭环/开放）：`start` 起 daemon worker；worker 主线程持
    ThreadPoolExecutor 按 tt 序滑动提交 `_run_movie`（每片独立线程）并在
    完成序上收敛——每片完成即锁内更新注册表 + 追加 progress.jsonl +
    增量发布 live.json；produce 熔断（完成序连续 5 片失败）→ aborted
    （余量 future.cancel，在途片跑完）；`cancel` 置事件后不再提交（在途
    片照常跑完，已完成结果保留，status=cancelled）。终态
    （succeeded/cancelled/aborted，failed 为 worker 意外兜底）由 worker
    主线程写 meta.json、raw_results.json 与报告三件套（websearch_report
    组装）；`history()` 扫磁盘出历史行（interrupted 推断见其 docstring）。
    注册表更新、cancel、progress 追加都在 `threading.Lock` 内。
    """

    def __init__(self, llm, embedder, settings: Settings, *,
                 dataset_root_owner=None,
                 busy_probe: Callable[[], tuple[str, ...]] | None = None) -> None:
        """`dataset_root_owner`：ClosedEvalService 实例——共享数据集状态
        挂闭环服务（数据集根 override：websearch 的数据集三端点
        Depends(get_closed_eval)，override 只写闭环服务，本服务的
        effective_root 直读 owner；owner 的「当前标签库」回写已随
        datasets 交集口径退役删除，本服务不再写 owner 的库状态）；
        `busy_probe`：对端评测服务的活跃 run 无锁读（active_run_ids_
        lockless，tuple 契约）——全形态合计 cap 准入用，见模块 docstring。
        """
        self.settings = settings
        self._llm = llm
        self._embedder = embedder
        self._lock = threading.Lock()
        self._runs: dict[str, RunState] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        # 活跃 run 集合（eval-concurrent 2026-12）：不可变 tuple，锁内整体
        # 替换（copy-on-write）——无锁读拿到的旧快照迭代安全（不会因并发
        # 变更 RuntimeError）；集合顺序 = 起跑序。单活跃限制已退役为
        # eval_max_active_runs cap 准入（见 start）
        self._active_run_ids: tuple[str, ...] = ()
        self.dataset_root_owner = dataset_root_owner
        # 对端活跃 run 无锁探针（app 装配层互挂；默认 None = 单服务部署零
        # 探测）。契约 = tuple（Task 6 终接），准入直接计数（见 start）
        self.busy_probe = busy_probe

    @property
    def effective_root(self) -> str:
        """当前生效的数据集根：owner（ClosedEvalService）优先——共享闭环
        页的 override 状态；无 owner 时回落 settings.dataset_root。"""
        if self.dataset_root_owner is not None:
            return self.dataset_root_owner.effective_root
        return self.settings.dataset_root

    # ---------------------------------------------------------------- 对外接口

    def start(self, dataset_id: str, movies: dict, *,
              concurrency: int = DEFAULT_CONCURRENCY,
              library: TagLibrary | None = None,
              library_xlsx_path: str | None = None,
              library_xlsx_md5: str | None = None,
              gt_path: str | None = None,
              dataset_root: str | None = None,
              policy: GenerationPolicy | None = None,
              wait: bool = False) -> str:
        """起一次联网搜索评测 run（校验 → 注册 → 骨架 → daemon worker）。

        三路径输入（数据层重构 Task 10，编排层已完成输入校验后调用）：
        `library`（起跑库快照——编排层 library_from_xlsx 桥接，评测链零 DB
        的库唯一来源，缺省 → 「库未就绪」校验失败）、`gt_path`（显式 gt
        文件路径，影片清单按该文件算；缺省按 root/gt/{dataset_id}.csv 推导
        ——兼容口径）、`dataset_root`（请求级数据集根，优先于
        effective_root 的进程 override/settings，起跑快照进 job）。

        校验序：数据集/gt 文件可读（联网格式，表头不符阻断）→ 真值目录
        都在库的 dir_online 集合 → 选片非空 → concurrency ≥ 1 → 策略/
        工具组合（validate_websearch_policy，ValueError 转
        EvalValidationError）→ 库就绪 →
        Busy/上限（仍在校验段最后一位：自有活跃集合 + 对端评测服务 probe
        的活跃计数合计）。校验失败抛 `EvalValidationError`（不占活跃
        集合）；合计达 `eval_max_active_runs` 抛 `RunBusyError`。
        `wait=True` 供测试同步等完（join worker 线程后返回）。
        """
        root = dataset_root if dataset_root else self.effective_root
        if library is None:
            # 评测链零 DB（Task 10）：库必须显式传入（编排层总是传
            # library_from_xlsx 的桥接结果），漏传按库未就绪报错
            raise EvalValidationError("标签库未就绪，无法启动联网搜索评测")
        # gt：显式路径优先；缺省按 dataset id 推导（兼容口径——文件缺失
        # 即数据集不存在，报错文案与既往一致）
        if gt_path is None:
            gt_file = _gt_path(root, dataset_id)
            if not os.path.isfile(gt_file):
                raise EvalValidationError(
                    f"评测数据集不存在或不可解析：{dataset_id!r}（{root}）")
        else:
            gt_file = gt_path
            if not os.path.isfile(gt_file):
                raise EvalValidationError(f"gt 数据不存在或无法解析：{gt_file}")
        # 联网真值（Task 7 新格式）：表头不是 movieId,dirName,tagName
        # （含编码非法）→ None → 阻断起跑——闭环格式 gt 文件在这里显式
        # 拒绝（两个数据集列表互不可见，起跑侧同样互斥）
        gt = load_websearch_gt(gt_file)
        if gt is None:
            raise EvalValidationError(
                "gt 数据不是联网评测真值文件（表头应为 movieId,dirName,tagName）"
                f"：{gt_file}")
        # 真值目录名必须都在库的 dir_online 目录名集合里（联网评测的比对
        # 单元是「影片 × 目录」，目录不在库中则产出与真值无法对上）
        online_dir_names = {d.dir_name for d in library.dirs()
                            if d.dir_type == DIR_ONLINE}
        unknown_dirs = sorted({name for names in gt.values()
                               for name in names} - online_dir_names)
        if unknown_dirs:
            raise EvalValidationError(
                "真值文件里有标签库中不存在的联网目录："
                + ", ".join(unknown_dirs))
        # 可用片清单：真值影片 ∩ data/<tt>/content.json 存在（Task 7 口径）
        usable = websearch_usable_movies(root, gt)
        try:
            selected = select_movies(usable,
                                     (movies or {}).get("mode"),
                                     (movies or {}).get("ids"))
        except ValueError as exc:
            raise EvalValidationError(str(exc)) from None
        if not selected:
            raise EvalValidationError("评测影片集为空：选片结果 0 部")
        if concurrency < 1:
            raise EvalValidationError(f"concurrency 必须 ≥ 1（收到 {concurrency}）")
        # 联网策略校验（并发之后、装配之前——校验失败不占活跃集合）：
        # 策略词表 / 工具词表 / 工具个数组合由 validate_websearch_policy
        # 把关（ValueError 转 EvalValidationError）；policy=None 按缺省
        # 策略（multi_turn + 默认工具集）放行
        if policy is None:
            policy = GenerationPolicy()
        try:
            validate_websearch_policy(policy.websearch_strategy,
                                      policy.search_tools)
        except ValueError as exc:
            raise EvalValidationError(str(exc)) from None
        run_settings = self.settings.model_copy()
        # 装配一次（快照语义）：库/策略在起跑时定格——干跑循环只走
        # build_spec（纯内存），run 中途改库行不影响本 run 产出。
        # producer 替换为 run 级 settings 副本构造的实例（produce 无
        # settings kwarg，settings 经实例持有——见模块 docstring）
        context = load_assembly_context(
            "websearch", json.dumps(asdict(policy)), library=library)
        if context.library is None:
            raise EvalValidationError("标签库未就绪，无法启动联网搜索评测")
        library = context.library
        context = replace(context,
                          producer=WebSearchProducer(settings=run_settings))

        # cap 准入 + 注册（同一锁内原子完成：并发 start 的合计判定不撕裂）。
        # 全形态合计（eval-concurrent 2026-12）：自有活跃数 + 对端 probe 的
        # 活跃计数 ≥ eval_max_active_runs 即拒——单活跃限制与跨服务互斥合并
        # 为这一条。probe 是对端的无锁读（active_run_ids_lockless）——本锁
        # 内若再取对端锁，两服务互挂探针时即经典锁序倒置死锁（A 持 A 锁探
        # B、B 持 B 锁探 A 互相等）；无锁读单个 Python 属性是原子的，死锁
        # 不可能。良性竞态窗口：对端可能恰在本探测通过与对端自身注册之间
        # 放行（合计偏小、最坏超卖一两个 run），窗口为各自锁内注册前几条
        # 语句的微秒级，LLM 在途预算（llm_max_inflight）兜底——接受（与
        # 模块 docstring「跨服务合计」同款说明）。
        with self._lock:
            peer_ids = self.busy_probe() if self.busy_probe else ()
            cap = self.settings.eval_max_active_runs
            if len(self._active_run_ids) + len(peer_ids) >= cap:
                raise RunBusyError(
                    f"并发评测 run 已达上限 {cap}（全形态合计）："
                    + ", ".join(self._active_run_ids + peer_ids))
            run_id = self._new_run_id()
            started_at = _now_iso()
            self._runs[run_id] = RunState(
                run_id=run_id, status="running", done=0, total=len(selected),
                failed=0, started_at=started_at)
            self._cancel_events[run_id] = threading.Event()
            self._active_run_ids = self._active_run_ids + (run_id,)
        # （原「起跑后向 owner 回写当前标签库」已随 datasets 交集口径退役
        # 删除——该共享库的唯一剩余消费者是 closed movies 端点的名称回填，
        # websearch 起跑的库与 closed run 的 badcase 口径无关；库快照只随
        # 本 run 的 job.context 存在）

        meta = {
            "run_id": run_id,
            "dataset": {"id": dataset_id},
            # 守卫包（eval-retry 2026-12，spec §4.1）：dataset_root 与库文件
            # 指纹条件留痕——retry 入场守卫基线
            "dataset_root": root,
            "library": {"version": library.version,
                        "n_dirs": len(library.dirs()),
                        "n_tags": len(library.tags()),
                        **({"xlsx_path": library_xlsx_path}
                           if library_xlsx_path else {}),
                        **({"xlsx_md5": library_xlsx_md5}
                           if library_xlsx_md5 else {})},
            "policy": {key: value for key, value in asdict(context.policy).items()
                       if key != "generation_batch"},
            # prompt 口径版本按策略取（fixed 起跑记 websearch-fixed，不读
            # producer 类属性——那只是缺省策略的版本）；strategy 与实际
            # 使用的有效工具集（None 未指定按策略取默认集）一并留痕
            "prompt": {"mode": "websearch",
                       "version": prompt_version_for(context.policy),
                       "strategy": context.policy.websearch_strategy,
                       "tools": list(effective_search_tools(
                           context.policy.websearch_strategy,
                           context.policy.search_tools))},
            "llm_model": getattr(self._llm, "model", ""),
            "embedding_model": getattr(self._embedder, "name", ""),
            # 在途 LLM 预算留痕（eval-concurrent 2026-12，spec §4.1）：起跑
            # 快照——多 run 并行时排队变慢的归因口径（「当时预算」可辨）
            "llm_max_inflight": self.settings.llm_max_inflight,
            "movies": {"mode": (movies or {}).get("mode"),
                       "ids": list(selected)},
            "concurrency": concurrency,
        }
        # GT 快照（报告比对段的数据源，Task 9 约定形态）：directories 按
        # 库序固化（报告目录表顺序跨 run 稳定）；mismatched = 固定值目录
        # 下不在标签清单里的真值名称（报告 mismatched_gt_tags 段透出）
        gt_dir_names = {name for names in gt.values() for name in names}
        gt_dirs = [d.dir_name for d in library.dirs()
                   if d.dir_type == DIR_ONLINE and d.dir_name in gt_dir_names]
        gt_snapshot = {"directories": gt_dirs, "tags": gt,
                       "mismatched": _gt_mismatched(gt, library)}
        meta["gt"] = gt_snapshot
        run_dir = Path(self.settings.websearch_eval_output_root) / run_id
        # job 级副本：meta dict 起跑后仍会被 skeleton/worker 逐步补键，
        # gt 快照单独引用避免共享可变 dict（报告组装只读）
        job = _WebSearchJob(run_id=run_id, movies=list(selected),
                            concurrency=concurrency, started_at=started_at,
                            meta=meta, dataset_root=root, context=context,
                            run_settings=run_settings,
                            gt=copy.deepcopy(gt_snapshot))

        # run 目录骨架：meta 先行落盘 status=running（进程中断后可被历史
        # 扫描识别为 interrupted，不留无名目录）
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
            _dump_json(run_dir / "meta.json",
                       {**meta, "status": "running", "done": 0,
                        "total": len(selected), "failed": 0,
                        "started_at": started_at, "finished_at": None})
            thread = threading.Thread(target=self._worker, args=(job,),
                                      name=f"websearch-eval-{run_id}",
                                      daemon=True)
            thread.start()
        except Exception as exc:
            with self._lock:
                state = self._runs.get(run_id)
                if state is not None:
                    state.status = "failed"
                    state.error = f"run 启动失败：{exc}"
                self._cancel_events.pop(run_id, None)
                # 集合成员资格删除（锁内整体替换快照）：失败回滚不留虚占位
                self._active_run_ids = tuple(
                    x for x in self._active_run_ids if x != run_id)
            raise
        if wait:
            thread.join()
        return run_id

    def get(self, run_id: str) -> RunState | None:
        """run 进度快照（副本）；未知 run_id → None。"""
        with self._lock:
            state = self._runs.get(run_id)
            return None if state is None else replace(state)

    def cancel(self, run_id: str) -> bool:
        """请求取消：置事件后 worker 不再提交新片（在途片跑完）。

        返回是否受理（run 不存在或已终态 → False）。幂等：重复取消
        已终态的 run 返回 False，不影响已落盘结果。
        """
        with self._lock:
            state = self._runs.get(run_id)
            event = self._cancel_events.get(run_id)
            if state is None or event is None or state.status != "running":
                return False
        event.set()
        return True

    def delete(self, run_id: str) -> bool:
        """删除终态 run：磁盘 run 目录 + 进程内注册表/取消事件一并清除。

        活跃守卫用活跃集合 `_active_run_ids`（不是注册表 status——worker 落终态在
        status 翻转之后、写盘收尾之前，窄窗口内 status 已终态但删除会与
        写盘竞态）；run_id 解析后必须是输出根下的**单段**目录——越界形态
        （`..`/绝对路径）与「解析后等于根」（`.`，防 rmtree 整个输出根）、
        嵌套段（`a/b`）一律按不存在处理（False，与闭环/开放 delete 同口
        径）。磁盘 meta 残留 status=running 但不在注册表 → interrupted 语义
        （进程死亡残留），可删。返回是否实际存在并删除。DB 零写入红线不
        变：只动 websearch_eval_output_root 下本 run 目录。
        """
        root = Path(self.settings.websearch_eval_output_root)
        try:
            rel = (root / run_id).resolve().relative_to(root.resolve())
        except ValueError:
            return False  # 越界：按不存在处理，绝不越根动手
        if len(rel.parts) != 1:
            return False  # "."（→根本身）/嵌套段：同按不存在，防 rmtree 根
        run_dir = (root / run_id).resolve()
        with self._lock:
            if run_id in self._active_run_ids:
                raise RunActiveError(
                    f"运行中的 run 不可删除（先取消或等收尾）：{run_id}")
            state = self._runs.get(run_id)
            existed = state is not None or run_dir.exists()
            self._runs.pop(run_id, None)
            self._cancel_events.pop(run_id, None)
            if run_dir.exists():
                shutil.rmtree(run_dir)
        return existed

    def active_run_ids(self) -> tuple[str, ...]:
        """当前进行中的 run_id 集合（锁内读；顺序 = 起跑序，无 → ()）。

        返回不可变 tuple（锁内整体替换的快照）：调用方迭代安全，取快照后
        锁内的并发替换不影响旧引用。
        """
        with self._lock:
            return self._active_run_ids

    def active_run_ids_lockless(self) -> tuple[str, ...]:
        """当前活跃 run_id 集合的无锁读（不可变快照）——对端评测服务
        busy_probe 的合计计数源（eval-concurrent 2026-12）。

        死锁规避：busy 探测发生在对端 start 持有其自身锁的窗口内，这里
        再取本服务锁即锁序倒置（A 持 A 锁探 B、B 持 B 锁探 A 互相等）；
        集合是锁内整体替换（copy-on-write）的不可变 tuple，读单个
        Python 属性是原子的，且无锁快照的迭代不会因并发替换抛
        RuntimeError。良性竞态窗口（探测通过与注册之间对端可能放行，
        上限语义下最坏超卖一两个 run）见 start 准入注释。
        """
        return self._active_run_ids

    def history(self) -> list[dict]:
        """历史扫描：`websearch_eval_output_root/*/meta.json` → 摘要行
        （started_at 降序）。

        磁盘是持久层、注册表是进程内存：meta.status=running 且在注册表 →
        status/done/total/failed 取注册表活值（meta.json 只在起跑/终态写
        盘，运行中逐片进度不落 meta）；不在注册表 → 进程已死，标
        `interrupted`。读侧容错（宁缺勿崩）：meta 缺失/损坏的 run 跳过。
        指标三键（precision / recall / f1，列表级宏平均）由
        `_read_websearch_summary` 读该 run 的 report.json；报告缺失/截断
        → 各键 None（宁缺勿假；v3 前的旧报告无该三键 → None）。
        """
        root = Path(self.settings.websearch_eval_output_root)
        try:
            names = sorted(os.listdir(root))
        except OSError:
            return []
        rows = []
        for name in names:
            try:
                meta = json.loads((root / name / "meta.json")
                                  .read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict):
                continue
            run_id = meta.get("run_id") or name
            status = meta.get("status")
            done, total, failed = (meta.get("done"), meta.get("total"),
                                   meta.get("failed"))
            if status == "running":
                with self._lock:
                    state = self._runs.get(run_id)
                    # 在注册表 → 活值（meta 运行中恒为起跑值 0，逐片进度
                    # 只进注册表与 progress.jsonl）；不在 → interrupted
                    if state is not None:
                        status = state.status
                        done, total, failed = (state.done, state.total,
                                               state.failed)
                    else:
                        status = "interrupted"
            summary = _read_websearch_summary(root / name)
            rows.append({
                "run_id": run_id,
                "dataset_id": (meta.get("dataset") or {}).get("id"),
                "status": status,
                "done": done,
                "total": total,
                "failed": failed,
                "started_at": meta.get("started_at"),
                "finished_at": meta.get("finished_at"),
                "error": meta.get("error"),
                # 指标三键：_read_websearch_summary 读 report.json，
                # 缺失全 None
                "precision": summary["precision"],
                "recall": summary["recall"],
                "f1": summary["f1"],
            })
        rows.sort(key=lambda row: row.get("started_at") or "", reverse=True)
        return rows

    # ---------------------------------------------------------------- worker

    def _worker(self, job: _WebSearchJob) -> None:
        """daemon worker 线程体：收敛 → 终态落盘 → 从活跃集合移除。

        任何意外（含收敛循环自身异常）都落终态、不滞留 running：
        status=failed + error 留痕，已完成的结果照常写盘。
        """
        # retry 挂钩①（spec §4.4）：种子预置——结转 ok 行随 results 进
        # 终态合并写盘（正常起跑 retry_ctx=None，行为不变红线）
        results: list[WebSearchMovieResult] = (
            list(job.retry_ctx.seed_results)
            if job.retry_ctx is not None else [])
        status, error = "failed", None
        try:
            status, error = self._converge(job, results)
        except Exception as exc:  # noqa: BLE001 —— worker 兜底：不滞留 running
            error = f"{type(exc).__name__}: {exc}"
        state = self._runs.get(job.run_id)
        with self._lock:
            if state is not None:
                state.status = status
                state.finished_at = _now_iso()  # 终态时刻（get() 侧透出）
                if error is not None:
                    state.error = error
        try:
            self._write_artifacts(job, results, status, error)
        except Exception as exc:  # noqa: BLE001 —— 终态已在注册表，落盘失败只记日志
            logger.warning("联网搜索评测 run %s 终态落盘失败：%s",
                           job.run_id, exc)
        finally:
            with self._lock:
                # 终态清理：集合成员资格删除（锁内整体替换）——不清会让
                # cap 永久虚占一位，start 从此 409
                self._active_run_ids = tuple(
                    x for x in self._active_run_ids if x != job.run_id)

    def _converge(self, job: _WebSearchJob,
                  results: list[WebSearchMovieResult]) -> tuple[str, str | None]:
        """主收敛循环：滑动提交 + 完成序收敛，返回（终态 status, error）。

        停止条件（停止后余量片从未进池、在途片跑完、结果照记）：完成序
        连续 ABORT_CONSECUTIVE 片 produce 失败 → aborted；cancel 事件置位
        → cancelled。停止后到达的结果仍记入（增量落盘：停/崩不丢已完成
        片），但不再参与连败计数（终态已定，计数无意义）。
        """
        event = self._cancel_events[job.run_id]
        order = job.movies
        inflight: dict[Future, str] = {}
        next_index = 0
        produce_streak = 0
        aborted = False
        with ThreadPoolExecutor(max_workers=job.concurrency,
                                thread_name_prefix="websearch-eval") as pool:
            while True:
                stopping = aborted or event.is_set()
                if not stopping:
                    # 按 tt 序滑动补位：停止判定先于提交，余量片不进池
                    while (next_index < len(order)
                           and len(inflight) < job.concurrency):
                        future = pool.submit(self._run_movie, job,
                                             order[next_index])
                        inflight[future] = order[next_index]
                        next_index += 1
                elif inflight:
                    self._cancel_pending(inflight)
                if not inflight:
                    break
                done, _not_done = wait(set(inflight),
                                       return_when=FIRST_COMPLETED)
                # 同刻多完成按 tt 序处理：完成序语义对任何合法完成序成立，
                # 固定序只为输出可复现
                for future in sorted(done, key=lambda f: inflight[f]):
                    inflight.pop(future)
                    if future.cancelled():
                        continue  # 余量取消：未启动的片不算完成
                    result = future.result()
                    results.append(result)
                    self._record_result(job.run_id, result)
                    self._publish_live(job)
                    if aborted or event.is_set():
                        continue
                    produce_streak = produce_streak + 1 if not result.ok else 0
                    if produce_streak >= ABORT_CONSECUTIVE:
                        aborted = True
                        self._cancel_pending(inflight)
        if aborted:
            return "aborted", None
        if event.is_set():
            return "cancelled", None
        return "succeeded", None

    @staticmethod
    def _cancel_pending(inflight: dict[Future, str]) -> None:
        """取消未启动的余量 future（已取消/在途的留在 inflight 由循环收敛）。"""
        for future in list(inflight):
            if future.cancel():
                inflight.pop(future)

    def _run_movie(self, job: _WebSearchJob, tt: str) -> WebSearchMovieResult:
        """单片干跑（线程池内执行）：produce 共 1+RETRY_PER_MOVIE 次尝试。

        每次尝试：load（数据集快照根）→ build_spec（起跑装配快照渲染，
        纯内存零 DB）→ produce（不写库；协议无 session 形参——producer
        本不落库）。produce 传空 audit_out 收目录审计条目（漏斗口径），
        产出经 `_movie_directories` 按目录分组；
        ok 片没有任何目录条目时（producer 提前返回，如片名为空）逐目录
        合成零产出条目（`_empty_directories`——真值非空目录的召回如实
        记 0）。produce 失败清空产出（半截产出不可信）。内容从起跑快照
        根加载（job.dataset_root）——运行中切 override 不影响本 run。
        """
        started = time.perf_counter()
        title = ""
        error: str | None = None
        produced: list = []
        audit: dict = {}
        for _attempt in range(1 + RETRY_PER_MOVIE):
            try:
                content = load_movie_content(job.dataset_root, tt)
                title = content.asset.title
                spec = build_spec(job.context, content=content,
                                  task_id=tt, asset_id=tt,
                                  run_id=f"{job.run_id}:{tt}")
                audit = {}  # 每次尝试独立审计（失败重试不残留上一轮条目）
                produced = job.context.producer.produce(
                    spec, self._llm, self._embedder, audit_out=audit)
                error = None
                break
            except Exception as exc:  # noqa: BLE001 —— 单片失败兜底：记 error 继续收敛
                error = f"{type(exc).__name__}: {exc}"
                produced = []
        # 目录分组：审计条目为序 + 标签自带 dir_id 兜底；失败片清空
        directories = ([] if error is not None else
                       _movie_directories(
                           produced, audit,
                           dir_names={d.dir_id: d.dir_name
                                      for d in job.context.library.dirs()}))
        if error is None and not directories:
            # ok 片零产出且无目录条目（producer 提前返回，如片名为空跳过
            # 检索）：逐目录合成零产出条目——否则该片真值不进报告分母，
            # 目录召回虚高（「真值非空而产出为空 → 精确率记空、召回率 0」）
            directories = _empty_directories(
                job, (audit.get("skipped_reason") or "").strip())
        result = WebSearchMovieResult(
            tt=tt, title=title, ok=error is None, error=error,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            directories=directories)
        with self._lock:
            job.live[tt] = result
        return result

    def _publish_live(self, job: _WebSearchJob) -> None:
        """运行中增量发布 live.json（报告组装的实时版，前端轮询可见）。"""
        run_dir = Path(self.settings.websearch_eval_output_root) / job.run_id
        try:
            with job.live_lock:
                with self._lock:
                    # retry 挂钩④（spec §4.4）：行序/过滤源 = 源 movies 序
                    # （结转 ok 行进 live 报告——「重试中 run 呈现普通
                    # running run 形态」不变式）；正常起跑 = job.movies
                    order = (job.retry_ctx.live_order
                             if job.retry_ctx is not None else job.movies)
                    results = [copy.deepcopy(job.live[tt])
                               for tt in order if tt in job.live]
                    state = self._runs[job.run_id]
                    meta = {**job.meta, "status": "running",
                            "done": state.done, "total": state.total,
                            "failed": state.failed}
                report = assemble_websearch_report(results, meta, gt=job.gt)
                temporary = run_dir / "live.json.tmp"
                _dump_json(temporary, report)
                temporary.replace(run_dir / "live.json")
        except Exception:
            logger.exception("实时报告发布失败 %s", job.run_id)

    def retry(self, run_id: str, *, wait: bool = False) -> RunState:
        """失败用例原地重试（eval-retry 2026-12，spec §4.3-§4.6）。

        失败片（ok=False）与未跑余量片重跑、成功片结转、原 run 原地续写
        （D1=B）。校验序两段式：锁外重活（路径守卫 → meta 可读 → 守卫 →
        行集 → 重试集）+ 锁外早判（websearch 起跑不写 live 空集——running
        首跑无行集可读，显然在跑直接拒），锁内终判 + cap + 翻转（原子防
        双开；注册表无而 meta.status=running = 崩溃残留，放行）。入场
        动作：归档旧正典 → meta 覆写（status=running + retries 条目）→
        live 播种（种子进 job.live，报告形）→ worker 带 retry_ctx 种子
        重跑（终态合并写盘）。守卫失败不占活跃集合。
        """
        root = Path(self.settings.websearch_eval_output_root).resolve()
        source = (root / run_id).resolve()
        if source.parent != root or source.name != run_id:
            raise EvalValidationError(f"无效的 run_id：{run_id}")
        try:
            meta = json.loads((source / "meta.json").read_text(
                encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise EvalValidationError(
                f"原评测 meta 不可读：{run_id}") from exc
        if not isinstance(meta, dict):
            raise EvalValidationError(f"原评测 meta 不可读：{run_id}")

        # ---- 锁外早判：显然在跑的 run 直接拒（锁内终判仍在，防竞态）----
        with self._lock:
            state = self._runs.get(run_id)
            if state is not None and state.status == "running":
                raise EvalValidationError(f"run 运行中：{run_id}")

        # ---- 锁外：守卫段（spec §4.2；websearch 守卫包键）----
        lib_meta = meta.get("library") or {}
        xlsx_path = lib_meta.get("xlsx_path")
        xlsx_md5 = lib_meta.get("xlsx_md5")
        missing = [key for key in ("dataset_root", "policy", "concurrency")
                   if not meta.get(key)]
        if not xlsx_path or not xlsx_md5 or missing:
            raise EvalValidationError(
                "该 run 无起跑指纹（早于重试特性），无法安全重试——"
                "请重跑全量评测")

        # ---- 锁外：策略反解（改名前记录入场即拒）----
        # 指纹守卫的 missing 检查之后（controller ruling 2027-01）：没有
        # 指纹的 run 是 retry 特性之前的，先按「无起跑指纹」拒——policy
        # 键缺失（早于策略字段的 run）也落回这里，不以裸 KeyError 逃逸。
        # 改名上线时 retry 特性已在、改名期的 run 必有指纹，此处反解其
        # 旧字段策略：重建抛 TypeError 即在改写任何文件之前转校验错误，
        # 不让错误流到工作线程里变成逐片失败。此处重建的 policy 在后面
        # job 重建处直接复用。
        try:
            policy = GenerationPolicy(**meta["policy"])
        except TypeError as exc:
            raise EvalValidationError(
                "该 run 保存于策略字段改名之前，无法重试——请重新起跑") from exc
        try:
            xlsx_bytes = Path(xlsx_path).read_bytes()
        except OSError:
            raise EvalValidationError(
                f"库文件已变更或缺失（{xlsx_path}，指纹不符）——"
                "恢复原库文件或重跑全量评测") from None
        if hashlib.md5(xlsx_bytes).hexdigest() != xlsx_md5:
            raise EvalValidationError(
                f"库文件已变更或缺失（{xlsx_path}，指纹不符）——"
                "恢复原库文件或重跑全量评测")
        dataset_root = meta["dataset_root"]
        if not os.path.isdir(dataset_root):
            raise EvalValidationError(
                f"数据集根不存在：{dataset_root}——恢复原数据集或重跑全量评测")
        for label, current, recorded in (
                ("llm", getattr(self._llm, "model", ""),
                 meta.get("llm_model", "")),
                ("embedding", getattr(self._embedder, "name", ""),
                 meta.get("embedding_model", ""))):
            if current != recorded:
                raise EvalValidationError(
                    f"模型已变更（{label}: {recorded} → {current}）——"
                    "重跑全量或恢复原端点配置")

        # ---- 锁外：行集读取（raw → live 回落）与重试集 ----
        # raw 是行形 list；live.json 在本形态是报告形 dict（终审 Fix 2）：
        # 崩溃残留（raw 从未写）从 live 的 movies 行按 dataclass 字段回构
        # 行集——spec §4.6 崩溃自愈对 websearch 的承诺由此闭合
        rows = None
        try:
            candidate = json.loads((source / "raw_results.json").read_text(
                encoding="utf-8"))
        except (OSError, ValueError):
            candidate = None
        if isinstance(candidate, list) and all(
                isinstance(r, dict) and "tt" in r for r in candidate):
            rows = candidate
        if rows is None:
            try:
                live = json.loads((source / "live.json").read_text(
                    encoding="utf-8"))
            except (OSError, ValueError):
                live = None
            movies = live.get("movies") if isinstance(live, dict) else None
            if isinstance(movies, list) and all(
                    isinstance(m, dict) and "tt" in m for m in movies):
                allowed = {f.name for f in fields(WebSearchMovieResult)}
                rows = [{k: m[k] for k in m if k in allowed} for m in movies]
        if rows is None:
            raise EvalValidationError(
                f"该 run 无单片明细（未完成或产物缺失）：{run_id!r}")
        try:
            ok_rows = [WebSearchMovieResult(**r) for r in rows if r.get("ok")]
        except TypeError as exc:
            raise EvalValidationError(
                f"原评测结果行不可回构：{run_id}") from exc
        row_tts = {r["tt"] for r in rows}
        failed_tts = {r["tt"] for r in rows if not r.get("ok")}
        movie_ids = list(meta.get("movies", {}).get("ids", []))
        scope = [tt for tt in movie_ids
                 if tt not in row_tts or tt in failed_tts]
        n_pending = sum(1 for tt in movie_ids if tt not in row_tts)
        if not scope:
            raise EvalValidationError("无可重试用例：失败 0、余量 0")

        # ---- 锁内：终判 + cap + 翻转（原子防双开）----
        with self._lock:
            state = self._runs.get(run_id)
            # 终判含活跃集成员资格（终审 Fix 3，镜像 delete 先例）：终态
            # 已翻、worker 仍在终态写盘的窄窗口不放行
            if ((state is not None and state.status == "running")
                    or run_id in self._active_run_ids):
                raise EvalValidationError(f"run 运行中：{run_id}")
            peer_ids = self.busy_probe() if self.busy_probe else ()
            cap = self.settings.eval_max_active_runs
            if len(self._active_run_ids) + len(peer_ids) >= cap:
                raise RunBusyError(
                    f"并发评测 run 已达上限 {cap}（全形态合计）："
                    + ", ".join(self._active_run_ids + peer_ids))
            self._runs[run_id] = RunState(
                run_id=run_id, status="running", done=len(ok_rows),
                failed=0, total=meta["total"],
                started_at=meta["started_at"])
            self._cancel_events[run_id] = threading.Event()
            self._active_run_ids = self._active_run_ids + (run_id,)

        # ---- 入场动作（翻转后、worker 前，顺序钉死）----
        attempt = len(meta.get("retries", [])) + 1
        archive = source / "retries" / f"attempt-{attempt}"
        archive.mkdir(parents=True, exist_ok=True)
        for name in ("raw_results.json", "report.json", "report.md",
                     "metrics.csv"):
            artifact = source / name
            if artifact.is_file():
                artifact.replace(archive / name)
        (archive / "meta.json").write_bytes(
            (source / "meta.json").read_bytes())

        new_meta = dict(meta)
        new_meta.update({
            "status": "running",
            "done": len(ok_rows),
            "failed": len(failed_tts),
            "finished_at": None,
        })
        new_meta.pop("error", None)
        new_meta["retries"] = list(new_meta.get("retries", [])) + [{
            "attempt": attempt,
            "started_at": _now_iso(),
            "scope": scope,
            "n_failed_then": len(failed_tts),
            "n_pending_then": n_pending,
            "llm_max_inflight": self.settings.llm_max_inflight,
        }]
        _dump_json(source / "meta.json", new_meta)

        # job 重建（守卫后的库重载 + policy 反解 + producer 按 run 级
        # settings 副本重建——镜像 start；gt 快照从 meta 重建）。policy
        # 已在入场策略反解处建好（同一 meta["policy"]，未在中途改动），
        # 直接复用不重复重建
        library = library_from_xlsx(xlsx_bytes)
        run_settings = self.settings.model_copy()
        context = load_assembly_context(
            "websearch", json.dumps(asdict(policy)), library=library)
        context = replace(context,
                          producer=WebSearchProducer(settings=run_settings))
        job = _WebSearchJob(
            run_id=run_id, movies=scope,
            concurrency=meta["concurrency"], started_at=meta["started_at"],
            meta=new_meta, dataset_root=dataset_root, context=context,
            run_settings=run_settings,
            gt=copy.deepcopy(new_meta.get("gt")),
            retry_ctx=_RetryCtx(
                seed_results=tuple(ok_rows), total=meta["total"],
                live_order=tuple(movie_ids), scope=frozenset(scope)))
        # live 播种：种子进 job.live 后走增量发布（报告形 live——读侧
        # report.json 已归档，回落源切到 live）
        for seed in ok_rows:
            job.live[seed.tt] = seed
        self._publish_live(job)
        thread = threading.Thread(
            target=self._worker, args=(job,),
            name=f"websearch-eval-retry-{run_id}", daemon=True)
        thread.start()
        if wait:
            thread.join()
        return replace(self._runs[run_id])

    def _record_result(self, run_id: str, result: WebSearchMovieResult) -> None:
        """锁内更新注册表并追加 progress.jsonl 一行（增量落盘）。

        行形：tt / ok / 每目录的产出数与被过滤数 / elapsed_ms / error
        （产出明细在 raw_results，progress 只做进度断点续看的计数）。
        """
        state = self._runs.get(run_id)
        if state is None:
            return
        line = {"tt": result.tt, "ok": result.ok,
                "directories": [{"dir_id": entry.get("dir_id"),
                                 "dir_name": entry.get("dir_name"),
                                 "n_tags": len(entry.get("tags") or []),
                                 "n_dropped": len(entry.get("dropped") or [])}
                                for entry in result.directories],
                "elapsed_ms": result.elapsed_ms}
        if result.error is not None:
            line["error"] = result.error
        payload = json.dumps(line, ensure_ascii=False)
        with self._lock:
            state.done += 1
            if not result.ok:
                state.failed += 1
            with open(self._progress_path(run_id), "a", encoding="utf-8") as f:
                f.write(payload + "\n")

    def _write_artifacts(self, job: _WebSearchJob,
                         results: list[WebSearchMovieResult],
                         status: str, error: str | None) -> None:
        """终态写盘（worker 主线程）：meta.json → raw_results.json → 报告三件套。

        写序非原子（meta 先行、报告最后）：读侧（history）对缺失/截断的
        report.json 按「该 run 无报告」容错。报告口径用终态 meta（banner
        需要 status/done/total）。组装/落盘异常向上抛（worker 兜底记日
        志）——meta/raw 已先行落盘，报告缺失按「无报告」容错，不滞留
        running。
        """
        run_dir = Path(self.settings.websearch_eval_output_root) / job.run_id
        meta = dict(job.meta)
        meta.update({
            "status": status,
            "done": len(results),
            # retry 挂钩②（spec §4.4）：total 取源 run 值（重试集大小
            # 不是口径——否则 done>total 坏 banner）
            "total": (job.retry_ctx.total
                      if job.retry_ctx is not None else len(job.movies)),
            "failed": sum(1 for r in results if not r.ok),
            "started_at": job.started_at,
            "finished_at": _now_iso(),
        })
        if error is not None:
            meta["error"] = error
        # retry 挂钩③（spec §4.5）：终态回填本轮 retries 条目
        if job.retry_ctx is not None:
            retries = meta.setdefault("retries", [])
            if retries:
                retries[-1].update({
                    "finished_at": _now_iso(),
                    "outcome": status,
                    "n_recovered": sum(
                        1 for r in results
                        if r.tt in job.retry_ctx.scope and r.ok),
                })
        _dump_json(run_dir / "meta.json", meta)
        _dump_json(run_dir / "raw_results.json",
                   [asdict(result) for result in results])
        # 报告三件套（report.json / report.md / metrics.csv）：GT 快照
        # 来自 job.gt（与 meta["gt"] 同源的独立引用）
        report = assemble_websearch_report(results, meta, gt=job.gt)
        write_websearch_report(run_dir, report)

    def _progress_path(self, run_id: str) -> str:
        return os.path.join(self.settings.websearch_eval_output_root, run_id,
                            "progress.jsonl")

    def _new_run_id(self) -> str:
        """`run-YYYYMMDD-HHMMSS-xxxx`：时间戳人读 + 2 字节随机防同秒撞名。

        输出根已有同名目录（撞名/残留）时换 token 重试，8 次仍撞 →
        EvalValidationError（多半是输出根异常，显式失败优于静默并入）。
        """
        for _ in range(8):
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            run_id = f"run-{stamp}-{secrets.token_hex(2)}"
            if not os.path.isdir(os.path.join(
                    self.settings.websearch_eval_output_root, run_id)):
                return run_id
        raise EvalValidationError(
            "run_id 生成重试 8 次仍撞名，请检查 websearch_eval_output_root")
