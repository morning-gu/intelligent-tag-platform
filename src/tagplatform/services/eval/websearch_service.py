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

**无评审**：联网搜索产出是「检索 + 抽取」的统计型事实（奖项新词 + 库内
素材来源命中），没有排序真值也没有可争辩的三维质量判定，本服务没有
评审步骤——报告只做 produce 统计（奖项数/来源命中数/新词占比/置信度
两档分布），open 的 review/rereview/diagnostics 全链路不存在。

**置信度两档**（与 websearch producer 同口径）：片级 `confidence` =
1.0（检索到资料）或 0.0（无检索资料）；produce 失败片为 None（未知）。
报告的 `confidence_with_hits` = 置信度 1.0 的成功片占比。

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
在磁盘上可辨认）；摘要键（awards / sources / new_ratio /
confidence_with_hits / avg_per_movie + GT 三键 gt_precision / gt_recall /
gt_f1）由 websearch_report._read_websearch_summary 读该 run 的
report.json（缺失全 None，宁缺勿假；v1 旧报告经 orchestration 读侧
upgrade_websearch_report 惰性升级补全）。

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
    load_gt_file,
    load_gt_tag_categories,
    load_movie_content,
    scan_datasets,
    select_movies,
    usable_movies_from_gt,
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
from tagplatform.services.generation.base import GenerationPolicy
from tagplatform.services.generation.websearch.producer import WebSearchProducer
from tagplatform.services.tags.library import TagLibrary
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

    - `awards` 行 `{"name","desc","reason"}`：奖项新词（origin=generated，
      tag_id=None——挂「获奖情况/荣誉」目录的候选新词）；
    - `sources` 行 `{"tag_id","tag_name","reason"}`：素材来源库内命中
      （origin=catalog，tag_id 必填库内词）；
    - `evidence` 行 `{"description","url"}`：本片检索证据（producer 全片
      共享同一 Evidence 列表——逐条去重后转行；url 为 None 时仍展示描述）；
    - `confidence`：片级置信度两档（producer 同口径）——1.0=检索到资料 /
      0.0=无检索资料；produce 失败片为 None（未知）；
    - `ok=False` 时 `error` 记最后一次 produce 异常（含异常类型名），
      awards/sources 清空（半截产出不可信）；
    - `elapsed_ms` 覆盖该片全部尝试（含重试）。
    """

    tt: str
    title: str
    ok: bool
    error: str | None
    awards: list[dict]
    sources: list[dict]
    evidence: list[dict]
    confidence: float | None
    elapsed_ms: int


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
    # GT 对比快照（起跑 _snapshot_gt 的独立引用；None = 无 GT 对比段）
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


def _snapshot_gt(gt_rows: dict[str, dict[str, float]],
                 root: str, gt_file: str) -> dict | None:
    """GT 行集 + 名称映射 → meta["gt"] 快照（JSON 可序列化，惰性升级源）。

    - `movies`：{movieId: {tagId: relevance}}——行集原样（集合真值，
      relevance 全 1.0 但保留字段：比对按 tagId 集合，升级重建无需假设）；
    - `names`：{tagId: {name, category}}——只留行集引用到的 id（对比
      只需要被引用的子集，names 全表 1261 行只取引用部分）。

    名称映射目录优先从 gt 文件自身目录推导（显式 gt_path 可能不在
    root/gt/ 下），回退 root/gt/。tag-categories 缺失/畸形（→ None）时
    整体返回 None（gt 段缺席，评测照常跑）。
    """
    gt_dir = os.path.dirname(gt_file)
    names = (load_gt_tag_categories(gt_dir)
             if gt_dir and os.path.isdir(gt_dir) else None)
    if names is None:
        names = load_gt_tag_categories(root)
    if not names:
        return None
    referenced = {tag_id for tags in gt_rows.values() for tag_id in tags}
    snapshot_names = {tag_id: {"name": name, "category": category}
                      for tag_id, (name, category) in names.items()
                      if tag_id in referenced}
    if not snapshot_names:
        return None
    return {"movies": gt_rows, "names": snapshot_names}


def _gt_movies(gt: dict | None) -> dict[str, dict[str, float]] | None:
    """meta["gt"] 快照 → 行集（assemble 的 gt 形参形态）。"""
    return gt.get("movies") if isinstance(gt, dict) else None


def _gt_names(gt: dict | None) -> dict[str, tuple[str, str]] | None:
    """meta["gt"] 快照 → 名称映射（assemble 的 gt_names 形参形态）。"""
    if not isinstance(gt, dict):
        return None
    names = gt.get("names")
    if not isinstance(names, dict):
        return None
    return {str(tag_id): (item.get("name"), item.get("category"))
            for tag_id, item in names.items()
            if isinstance(item, dict) and item.get("name")}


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

        校验序：数据集/gt 可读 → 选片非空 → concurrency ≥ 1 → 库就绪 →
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
        # gt：显式路径优先；缺省按 dataset id 走扫描校验（兼容口径——
        # 未知/畸形 dataset 的报错文案与既往一致）
        if gt_path is None:
            info = next((i for i in scan_datasets(root)
                         if i.id == dataset_id), None)
            if info is None:
                raise EvalValidationError(
                    f"评测数据集不存在或不可解析：{dataset_id!r}（{root}）")
            gt_file = _gt_path(root, dataset_id)
        else:
            gt_file = gt_path
        # GT 对比快照（v2）：行集（集合真值）+ 名称映射。gt 表本身不可读
        # 照旧阻断起跑（select 片清单依赖它）；tag-categories 缺失/畸形
        # （load_gt_tag_categories → None）才走容错——gt 段整段缺席
        # （对比是增强项，不阻断评测）。注意 root 与 gt_file 的目录可能
        # 不同（显式 gt_path 优先），名称映射优先从 gt 文件自身目录取，
        # 回退 root/gt/。
        try:
            gt_rows = load_gt_file(gt_file)
        except ValueError as exc:
            raise EvalValidationError(str(exc)) from None
        gt_snapshot = _snapshot_gt(gt_rows, root, gt_file)
        try:
            usable = usable_movies_from_gt(root, gt_file)
        except ValueError as exc:
            raise EvalValidationError(str(exc)) from None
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
        run_settings = self.settings.model_copy()
        # 装配一次（快照语义）：库/策略在起跑时定格——干跑循环只走
        # build_spec（纯内存），run 中途改库行不影响本 run 产出。
        # producer 替换为 run 级 settings 副本构造的实例（produce 无
        # settings kwarg，settings 经实例持有——见模块 docstring）
        context = load_assembly_context(
            "websearch",
            json.dumps(asdict(policy)) if policy is not None else "",
            library=library)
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
            "prompt": {"mode": "websearch",
                       "version": context.producer.prompt_version},
            "llm_model": getattr(self._llm, "model", ""),
            "embedding_model": getattr(self._embedder, "name", ""),
            # 在途 LLM 预算留痕（eval-concurrent 2026-12，spec §4.1）：起跑
            # 快照——多 run 并行时排队变慢的归因口径（「当时预算」可辨）
            "llm_max_inflight": self.settings.llm_max_inflight,
            "movies": {"mode": (movies or {}).get("mode"),
                       "ids": list(selected)},
            "concurrency": concurrency,
        }
        if gt_snapshot is not None:
            # GT 对比快照进 meta：报告组装与惰性升级共用（见 _snapshot_gt）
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
        摘要键（awards / sources / new_ratio / confidence_with_hits /
        avg_per_movie + GT 三键 gt_precision / gt_recall / gt_f1）由
        `_read_websearch_summary` 读该 run 的 report.json；报告缺失/截断
        → 各键 None（宁缺勿假；v1 旧报告无 GT 键 → None）。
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
                # 历史摘要键：_read_websearch_summary 读 report.json，
                # 缺失全 None；GT 三键 v1 旧报告无 → None
                "awards": summary["awards"],
                "sources": summary["sources"],
                "new_ratio": summary["new_ratio"],
                "confidence_with_hits": summary["confidence_with_hits"],
                "avg_per_movie": summary["avg_per_movie"],
                "gt_precision": summary["gt_precision"],
                "gt_recall": summary["gt_recall"],
                "gt_f1": summary["gt_f1"],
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
        本不落库）。produce 失败清空产出（半截产出不可信）。成功后产出二分：
        origin=generated → 奖项新词行，origin=catalog → 素材来源命中行；
        片级置信度取产出行首条的 confidence（同一片的行同值：1.0=有检索
        资料 / 0.0=无；零产出按 0.0——检索到资料但抽取为空无从判定，与
        producer 无资料档同口径归 0）。内容从起跑快照根加载
        （job.dataset_root）——运行中切 override 不影响本 run。
        """
        started = time.perf_counter()
        title = ""
        error: str | None = None
        produced: list = []
        for _attempt in range(1 + RETRY_PER_MOVIE):
            try:
                content = load_movie_content(job.dataset_root, tt)
                title = content.asset.title
                spec = build_spec(job.context, content=content,
                                  task_id=tt, asset_id=tt,
                                  run_id=f"{job.run_id}:{tt}")
                produced = job.context.producer.produce(
                    spec, self._llm, self._embedder)
                error = None
                break
            except Exception as exc:  # noqa: BLE001 —— 单片失败兜底：记 error 继续收敛
                error = f"{type(exc).__name__}: {exc}"
                produced = []
        awards: list[dict] = []
        sources: list[dict] = []
        evidence: list[dict] = []
        confidence: float | None = None
        if error is None:
            confidence = produced[0].confidence if produced else 0.0
            for tag in produced:
                if tag.origin == "generated":  # 奖项新词（挂获奖情况目录）
                    awards.append({"name": tag.tag_name,
                                   "desc": tag.candidate_description,
                                   "reason": tag.generation_reason})
                else:  # 素材来源命中（库内既有标签）
                    sources.append({"tag_id": tag.tag_id,
                                    "tag_name": tag.tag_name,
                                    "reason": tag.generation_reason})
            # 证据随行：全片标签共享同一 Evidence 列表（producer 同一
            # list 的浅拷贝），逐标签遍历后按 url/描述去重转行。零产出片
            # 无 produced → 无证据（producer 证据只附着在产出行上）。
            # scene_id/start/end 是库内锚点概念，本模式无场景——报告面
            # 只需要描述 + 链接。
            seen: set[str] = set()
            for tag in produced:
                for ev in tag.evidence:
                    key = ev.url or ev.description
                    if key in seen:
                        continue
                    seen.add(key)
                    evidence.append({"description": ev.description,
                                     "url": ev.url})
        result = WebSearchMovieResult(
            tt=tt, title=title, ok=error is None, error=error,
            awards=awards, sources=sources, evidence=evidence,
            confidence=confidence,
            elapsed_ms=int((time.perf_counter() - started) * 1000))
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
                report = assemble_websearch_report(
                    results, meta, gt=_gt_movies(job.gt),
                    gt_names=_gt_names(job.gt))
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
        # settings 副本重建——镜像 start；gt 快照从 meta 重建）
        library = library_from_xlsx(xlsx_bytes)
        policy = GenerationPolicy(**new_meta["policy"])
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
        """锁内更新注册表并追加 progress.jsonl 一行（增量落盘）。"""
        state = self._runs.get(run_id)
        if state is None:
            return
        line = {"tt": result.tt, "ok": result.ok,
                "awards": result.awards, "sources": result.sources,
                "evidence": result.evidence,
                "confidence": result.confidence,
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
        report = assemble_websearch_report(
            results, meta, gt=_gt_movies(job.gt), gt_names=_gt_names(job.gt))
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
