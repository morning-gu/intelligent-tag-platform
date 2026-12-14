"""开放评测干跑运行器（OpenEvalService）：守护线程 + run 生命周期（Task 4）。

与闭环运行器（service.py ClosedEvalService）同构：起跑校验（spec 钉死
顺序）→ 起跑时 `load_assembly_context("open", library=...)` 装配一次
（快照语义，库/策略/生产器起跑时定格，随 _OpenJob 快照携带——数据层
重构 Task 10：库经 start 的 library 形参显式传入，编排层
library_from_xlsx 读磁盘 xlsx 桥接，评测链零 DB）→ daemon worker 持线程池
逐片生成 → 终态落盘。每片走与正式生成零漂移的路径：`build_spec`（同一
装配函数对的纯内存第二级）→ `OpenTagProducer.produce`（producer 本就
不落库），干跑全程对业务表零写入；评测产物只写
`settings.open_eval_output_root/<run_id>/`：起跑即写 meta.json 骨架
（status=running——进程中断可被历史扫描标 interrupted）、每片完成锁内
追加 progress.jsonl、终态由 worker 主线程写 meta + raw + 报告三件套
（assemble_open_report → write_open_report，report.json / report.md /
metrics.csv）。**audit/<tt>.json 由 mtg 管线自己落盘**：produce 调用带
`report_dir=run 的 audit/`（Task 2 参数化，沿用原 per-run 重定向机制，
替代旧的 run 级 settings 副本改字段）、task_id=影片 id，审计随 run
归档（报告组装的 judge 段按 run_dir/audit 读）。

run 语义契约（本模块的三个核心语义，改动前先读）
================================================

**评审失败契约**：produce 成功后对该片全部产出标签（命中 + 新词）做
一次三维独立评审（judge 三维分仅在报告中展示）；评审失败
（ReviewRequestError 或任何异常）时**产出不作废**——hits/new_words 行
原样保留（review=None 占位）、review_error 记录进结果与 raw_results，
该片仍计 ok（failed 只统计 produce 失败）。通过率/三维指标按「该片
评审失败」整体排除出分母（None≠0：不是评审 0 分）——排除逻辑在报告
组装，本层只负责如实落盘。

**双熔断（完成序，互相独立）**：
- produce 熔断：完成序连续 ABORT_CONSECUTIVE(5) 片 produce 失败 →
  aborted，余量片不再提交（系统性故障保险丝，与闭环同款语义）；
- 评审熔断：完成序连续 ABORT_REVIEW_CONSECUTIVE(5) 片「produce 成功但
  评审失败」（ok=True 且 review_error）→ aborted，meta.error 注明
  「评审端点熔断」。两个计数互为反例：produce 失败片重置评审连败、
  评审失败/干净片重置 produce 连败——系统性故障只会以同一种形态到达。

**跨服务合计（busy_probe，eval-concurrent 2026-12）**：closed 与 open 的
活跃 run 计入同一 `eval_max_active_runs` cap（closed/open/websearch 全形态
合计，D6=A 裁决——互斥语义退役；重评审 rereview 的准入也并入同一公式）。
装配在 app 装配层互挂探针（两对端 active_run_ids_lockless 拼接，
probe 契约 = tuple，Task 6 终接）。probe 必须是
**无锁读**：探测发生在本服务 start 持有自身锁的窗口内，若再取对端锁，两
服务互挂探针时即经典锁序倒置死锁（A 持 A 锁探 B、B 持 B 锁探 A）。读单个
Python 属性是原子的，无锁读安全；代价是良性竞态窗口——对端可能恰在本
服务探测通过与其自身注册之间放行（双方合计偏小、最坏超卖一两个 run），
窗口为各自锁内注册前几条语句的微秒级，且 cap 的目的是友好拒绝而非硬
事务边界，LLM 在途预算（llm_max_inflight）兜底——接受（与
ClosedEvalService.start 准入注释同款说明）。

**无 gt / 无 θ**（2026-11-23 三维化）：开放生成没有排序真值任务，
闭环遗留的 gt 加载、θ 网格、集合准确率与标定全部移除；头条指标是
评审通过率（按模型给出的保留结论统计）与新词占比。

历史扫描：`history()` 扫
`open_eval_output_root/*/meta.json` 出历史行：meta.status=running 且
不在进程内注册表 → interrupted（进程死亡在磁盘上可辨认）；五摘要键
（pass_rate / new_pass / hit_pass / new_ratio / three_high）由
open_report._read_open_summary 读该 run 的 report.json（缺失全 None，
宁缺勿假）。

分层红线：本模块不 import fastapi（设计文档 §9.4），不 import/call
persist_tags（评测只读）；评测产物只写 `settings.open_eval_output_root`。
熔断/重试常量本地重声明（不跨模块 import 闭环运行器的名字——两个运行
器互不依赖，仅语义对齐）。
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timezone
from pathlib import Path

from tagplatform.schemas import ContentJSON
from tagplatform.capabilities.llm.timing import elapsed_ms, timed_stage, timing_audit
from tagplatform.capabilities.prompts.open_review import REVIEW_PROMPT_VERSION
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.eval.dataset import select_movies
from tagplatform.services.eval.open_report import (
    OPEN_MOUNT_FIELDS,
    _read_open_summary,
    assemble_open_report,
    write_open_report,
)
from tagplatform.services.eval.open_review import (
    make_review_client,
    review_calibre,
    review_movie_tags,
)
from tagplatform.services.eval.report import _dump_json
from tagplatform.services.generation.assemble import (
    AssemblyContext,
    build_spec,
    load_assembly_context,
)
from tagplatform.services.generation.base import GenerationPolicy
from tagplatform.services.generation.open.mtg.prompts import ALL_MODALITIES, film_frame_parts
from tagplatform.services.tags.library import TagLibrary
from tagplatform.services.tags.library_xlsx import library_from_xlsx
from tagplatform.settings import Settings

__all__ = [
    "ABORT_CONSECUTIVE",
    "ABORT_REVIEW_CONSECUTIVE",
    "DEFAULT_CONCURRENCY",
    "RETRY_PER_MOVIE",
    "EvalValidationError",
    "OpenEvalService",
    "OpenMovieResult",
    "REVIEW_PROMPT_VERSION",
    "RunActiveError",
    "RunBusyError",
    "RunState",
]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- 干跑运行器（服务层）

# 单进程默认并发：与闭环运行器同值——对齐主模型网关的批处理并发（4），
# 全量评测不压垮网关（语义对齐，本地重声明，勿跨模块 import）
DEFAULT_CONCURRENCY = 4
# 每片重试次数（含首发共 1+2=3 次尝试）：单片偶发失败（超时/解析抖动）
# 不断跑——沿用闭环语义，本地重声明
RETRY_PER_MOVIE = 2
# 完成序连续失败达该数 → 中止余量：produce 系统性故障保险丝——沿用闭环
# 语义，本地重声明（勿跨模块 import 私有）
ABORT_CONSECUTIVE = 5
# 评审独立熔断：完成序连续 N 片「produce 成功但评审失败」→ aborted
# （评审端点整体挂掉时别把整批烧完；produce 产出不作废，已完成的照记）
ABORT_REVIEW_CONSECUTIVE = 5



class RunBusyError(RuntimeError):
    """并发评测 run 已达上限 `eval_max_active_runs`（closed/open/websearch
    全形态合计）——超限起跑显式拒绝（409 detail 带 cap 与活跃 ids）。"""


class RunActiveError(RuntimeError):
    """run 仍活跃（worker 在跑或在终态落盘收尾），不可删除——先取消/等收尾。"""


class EvalValidationError(ValueError):
    """评测起跑校验失败：数据集、选片、生产模态配置、标签库或并发非法。"""


@dataclass
class OpenMovieResult:
    """单片干跑结果（评测的原子产出，Task 5 报告组装的输入）。

    - `hits` 行 `{"tag_id","tag_name","judge_reference","review"}`：
      tag_id 非空的产出（库内命中）；review 为
      `{"pass","relevance","semantics","value","reason","quote"}`（三维
      各 {"score","reason"}，pass 由评审模型直接给出）或 None（该片评审失败）；
    - `new_words` 行 `{"name","desc","level","judge_reference","review"}`：
      tag_id 为空的产出（模型新词）；desc 取 candidate_description（生成侧
      通用释义）；judge_reference 为生产 judge 三维分（审计缺失时 None）；
    - `review_error`：该片评审失败原因（produce 失败片为 None——评审
      根本未发起）；评审成功（含零产出）为 None；
    - `ok=False` 时 `error` 记最后一次 produce 异常（含异常类型名），
      hits/new_words 清空（半截产出不可信）；
    - `elapsed_ms` 覆盖该片全部尝试（含重试）。
    """

    tt: str
    title: str
    ok: bool
    error: str | None
    hits: list[dict]
    new_words: list[dict]
    review_error: str | None
    elapsed_ms: int | None


@dataclass
class RunState:
    """一次 run 的进度快照（`get` 返回副本，读方无锁安全）。

    形状与闭环 RunState 一致（Task 6 复用同一响应模型）；finished_at：
    终态时刻（_worker 落终态时盖章，运行中 None）。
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
class _OpenJob:
    """一次 run 的不可变上下文（start 时快照，worker 线程消费）。

    - `run_settings`：起跑时的生产 settings 副本，随片传给 produce。
      模态和素材查找路径随副本定格；
    - `audit_dir`：本 run 的审计目录（`run_dir/audit`），随片作为
      produce 的 report_dir 传参——mtg 管线把 audit/<tt>.json 落进来
      （原 per-run 重定向机制的参数化形态，数据层重构 Task 2）；
    - 库/模板版本在 start 时定格——run 中途换库不影响本 run 的口径记录；
    - `context` 是起跑时 `load_assembly_context("open")` 的装配快照：
      干跑循环经它走 build_spec（纯内存），run 中途改库行不影响本 run
      产出。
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
    # 本 run 的审计目录（run_dir/audit）：produce 的 report_dir 传参目标，
    # mtg 管线落 audit/<tt>.json、重试耗时回写也走这里
    audit_dir: Path
    film_reference_tags: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    # 实时报告状态：tt → OpenMovieResult（整片评审完成后回填，_publish_live 增量
    # 落 live.json）。受 service._lock 保护；仅运行期使用，终态以 report.json 为准。
    live: dict = field(default_factory=dict)
    live_lock: threading.Lock = field(default_factory=threading.Lock)
    # 原地重试上下文（eval-retry 2026-12，spec §4.4）：None=正常起跑
    # （行为不变红线）；retry 入场携带种子/口径——worker 链四处带守卫的
    # 最小挂钩消费（results 预置、total 取源值、live 行序、retries 回填）
    retry_ctx: "_RetryCtx | None" = None


@dataclass(frozen=True)
class _RetryCtx:
    """原地重试的入场上下文（eval-retry 2026-12，spec §4.4；closed 同构，
    复制主线不跨模块 import）。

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


def _read_generation_audit(path: Path) -> dict:
    try:
        audit = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return audit if isinstance(audit, dict) else {}


def _judge_references(audit_dir: Path, tt: str) -> dict[tuple, dict]:
    """按最终标签和挂载点取参考分，旧审计按最终标签名回退。"""
    audit = _read_generation_audit(audit_dir / f"{tt}.json")
    verdicts = {row.get("candidate_id") or row["tag"]: row
                for row in audit.get("verdicts") or []
                if isinstance(row, dict) and row.get("tag")}
    references: dict[tuple, dict] = {}
    for row in audit.get("accepted") or []:
        if not isinstance(row, dict) or not row.get("tag"):
            continue
        verdict = verdicts.get(row.get("candidate_id") or row.get("candidate"))
        if verdict is None:
            continue
        key = (row["tag"], row.get("origin"), row.get("target_type"), row.get("target_id"))
        if not row.get("target_id"):
            key = (row["tag"],)
        references[key] = {
            "relevance": verdict.get("relevance"),
            "semantics": verdict.get("semantics"),
            "value": verdict.get("value"),
            **({"value_scores": verdict["value_scores"]}
               if isinstance(verdict.get("value_scores"), dict) else {}),
            **({"tag_kind": verdict["tag_kind"]} if verdict.get("tag_kind") else {}),
            **{field: verdict[field] for field in ("semantics_reason", "value_reasons", "quote")
               if field in verdict},
            "reason": verdict.get("reason") or "",
        }
    return references


def _now_iso() -> str:
    """UTC ISO 时间戳（含微秒：历史按 started_at 排序需可分辨同秒 run）。"""
    return datetime.now(timezone.utc).isoformat()


class OpenEvalService:
    """开放评测干跑运行器：起跑校验 → 线程池逐片生成+评审 → 终态落盘。

    DB 零写入红线（spec §5/§9，与闭环同款）：起跑时
    `load_assembly_context("open", library=...)` 装配一次（Task 10 起
    库经 start 的 library 形参显式传入——装配零 DB），`_run_movie` 只调
    `build_spec` 与 `context.producer.produce`（第二参传 None——producer
    本不落库），干跑循环全程零 DB 交互；评测唯一的写盘位置是
    `settings.open_eval_output_root/<run_id>/`（audit/ 由管线经 produce
    的 report_dir 传参落进同一目录）。

    线程模型（镜像闭环）：`start` 起 daemon worker；worker 主线程持
    ThreadPoolExecutor 按 tt 序滑动提交 `_run_movie`（每片独立线程）
    并在完成序上收敛——每片完成即锁内更新注册表 + 追加 progress.jsonl；
    双熔断（见模块 docstring）→ status=aborted（余量 future.cancel，
    在途片跑完）；`cancel` 置事件后不再提交（在途片照常跑完，已完成
    结果保留，status=cancelled）。终态（succeeded/cancelled/aborted，
    failed 为 worker 意外兜底）由 worker 主线程写 meta.json、
    raw_results.json 与报告三件套（open_report 组装）；`history()` 扫
    磁盘出历史行（interrupted 推断见其 docstring）。注册表更新、cancel、
    progress 追加都在 `threading.Lock` 内。
    """

    def __init__(self, llm, embedder, settings: Settings, *,
                 dataset_root_owner=None,
                 busy_probe: Callable[[], tuple[str, ...]] | None = None) -> None:
        """`dataset_root_owner`：开放评测未单独切换目录时，沿用闭环的生效根。
        `busy_probe`：对端评测服务的活跃 run 无锁读（active_run_ids_lockless，
        tuple 契约）——全形态合计 cap 准入用，见模块 docstring。评审客户端在
        构造时按 settings 建立一次
        （make_review_client：未配独立评审端点或替身场景回落主客户端，
        同模评审）；测试可整只替换 `_review_client` 属性注入替身。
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
        # 评审客户端（构造时建立一次；测试经属性替换注入替身）
        self._review_client = make_review_client(settings, llm)
        self._review_slots = threading.BoundedSemaphore(settings.open_eval_review_concurrency)
        self._rereview_source: str | None = None
        self.dataset_root_owner = dataset_root_owner
        self.dataset_root_override: str | None = None
        # 对端活跃 run 无锁探针（app 装配层互挂；默认 None = 单服务部署零
        # 探测）。契约 = tuple（Task 6 终接），准入直接计数（见 start）
        self.busy_probe = busy_probe

    @property
    def effective_root(self) -> str:
        """开放评测的生效根，优先使用开放评测页应用的目录。"""
        if self.dataset_root_override is not None:
            return self.dataset_root_override
        if self.dataset_root_owner is not None:
            return self.dataset_root_owner.effective_root
        return self.settings.dataset_root

    # ---------------------------------------------------------------- 对外接口

    def start(self, movies: dict, *,
              concurrency: int = DEFAULT_CONCURRENCY,
              library: TagLibrary | None = None,
              dataset_root: str | None = None,
              library_xlsx_path: str | None = None,
              library_xlsx_md5: str | None = None,
              modalities: Sequence[str] | None = None,
              policy: GenerationPolicy | None = None,
              generation_batch: tuple[int, int] | None = None,
              wait: bool = False,
              film_reference_tags: dict[str, dict[str, tuple[str, ...]]] | None = None) -> str:
        """起一次开放评测 run（校验 → 注册 → 骨架 → daemon worker）→ run_id。

        从生效根的可加载影片中选片。`dataset_root` 可为本次运行覆盖生效根，
        `library` 由编排层从显式提供的 xlsx 文件加载。模态缺省沿用生产配置。
        `library_xlsx_path`/`library_xlsx_md5`（守卫包，eval-retry 2026-12
        spec §4.1）：库文件指纹留痕，编排层总是传（直接调用方不传时键不
        出现）。

        校验序：库就绪 → 选片非空 → concurrency ≥ 1 → 模态配置
        → Busy/上限（自有活跃集合 + 对端评测服务 probe 的活跃计数合计，
        仍在校验段最后一位）。校验失败抛 `EvalValidationError`（不占
        活跃集合）；合计达 `eval_max_active_runs` 抛 `RunBusyError`。
        `wait=True` 供测试同步等完（join worker 线程后返回）。
        """
        root = dataset_root if dataset_root else self.effective_root
        if library is None:
            # 评测链零 DB（Task 10）：库必须显式传入（编排层总是传
            # library_from_xlsx 的桥接结果），漏传按库未就绪报错
            raise EvalValidationError("标签库未就绪，无法启动开放评测")
        usable = DatasetReader(root).list_assets()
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
        overrides = {}
        if generation_batch is not None:
            overrides = dict(zip(("mtg_scene_batch_size", "mtg_directory_batch_size"),
                                 generation_batch, strict=True))
        if modalities is None:
            try:
                active_modalities = sorted(self.settings.mtg_modality_set)
            except ValueError as exc:
                raise EvalValidationError(str(exc)) from exc
        else:
            active_modalities = sorted(self._validate_modalities(modalities))
        overrides["mtg_modalities"] = ",".join(active_modalities)
        run_settings = self.settings.model_copy(update=overrides)
        # 装配一次（快照语义）：库/策略/生产器在起跑时定格——干跑循环
        # 只走 build_spec（纯内存），run 中途改库行不影响本 run 产出
        context = load_assembly_context(
            "open", json.dumps(asdict(policy)) if policy is not None else "",
            library=library)
        if context.library is None:
            raise EvalValidationError("标签库未就绪，无法启动开放评测")
        missing_dirs = [dir_id for dir_id in context.policy.dir_ids
                        if context.library.directory(dir_id) is None]
        if missing_dirs:
            raise EvalValidationError(f"当前工作簿找不到目录 ID：{', '.join(missing_dirs)}。请重新选择目录")
        web_memes_enabled = context.policy.web_memes_enabled is True
        web_memes_provider = context.policy.web_memes_provider
        if web_memes_enabled and web_memes_provider is None:
            raise EvalValidationError("开启网络热梗搜索时请选择搜索引擎")
        if web_memes_provider not in (None, "qianfan", "bocha"):
            raise EvalValidationError(
                f"不支持的网络热梗搜索引擎：{web_memes_provider}（可用: qianfan, bocha）")
        library = context.library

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
            run_id = self._new_run_id(generation_batch)
            started_at = _now_iso()
            self._runs[run_id] = RunState(
                run_id=run_id, status="running", done=0, total=len(selected),
                failed=0, started_at=started_at)
            self._cancel_events[run_id] = threading.Event()
            self._active_run_ids = self._active_run_ids + (run_id,)
        meta = {
            "run_id": run_id,
            "dataset_root": root,
            "library": {"version": library.version,
                        "n_dirs": len(library.dirs()),
                        "n_tags": len(library.tags()),
                        # 守卫包（eval-retry 2026-12，spec §4.1）：库文件
                        # 指纹条件留痕——retry 入场守卫基线
                        **({"xlsx_path": library_xlsx_path}
                           if library_xlsx_path else {}),
                        **({"xlsx_md5": library_xlsx_md5}
                           if library_xlsx_md5 else {})},
            # policy 全量 asdict（除 generation_batch，eval-retry 2026-12
            # spec §4.1）：4 键子集扩为超集——retry 重建 policy_json 的源
            "policy": {key: value for key, value in asdict(context.policy).items()
                       if key != "generation_batch"},
            # film_reference_tags 原样留痕（非空才记；盘上元组 → list）
            **({"film_reference_tags": film_reference_tags}
               if film_reference_tags else {}),
            "prompt": {"mode": "open",
                       "version": context.producer.prompt_version},
            "review": {**review_calibre(self.settings, self._llm, self._review_client),
                       "prompt_version": REVIEW_PROMPT_VERSION},
            "llm_model": getattr(self._llm, "model", ""),
            "embedding_model": getattr(self._embedder, "name", ""),
            # 在途 LLM 预算留痕（eval-concurrent 2026-12，spec §4.1）：起跑
            # 快照——多 run 并行时排队变慢的归因口径（「当时预算」可辨）
            "llm_max_inflight": self.settings.llm_max_inflight,
            "movies": {"mode": (movies or {}).get("mode"),
                       "ids": list(selected)},
            "modalities": active_modalities,
            "concurrency": concurrency,
            "detailed_audit": run_settings.open_eval_detailed_audit,
            "web_memes_enabled": web_memes_enabled,
            "web_memes_provider": web_memes_provider if web_memes_enabled else None,
            "generation_batch": {"scenes": run_settings.mtg_scene_batch_size,
                                 "directories": run_settings.mtg_directory_batch_size},
        }
        run_dir = Path(self.settings.open_eval_output_root) / run_id
        audit_dir = run_dir / "audit"
        job = _OpenJob(run_id=run_id, movies=list(selected),
                       concurrency=concurrency, started_at=started_at,
                       meta=meta, dataset_root=root, context=context,
                       run_settings=run_settings, audit_dir=audit_dir,
                       film_reference_tags={
                           asset_id: {dir_id: tuple(tags) for dir_id, tags in by_dir.items()}
                           for asset_id, by_dir in (film_reference_tags or {}).items()
                           if asset_id in selected
                       })

        # run 目录骨架：meta 先行落盘 status=running（进程中断后可被历史
        # 扫描识别为 interrupted，不留无名目录）
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
            _dump_json(run_dir / "meta.json",
                       {**meta, "status": "running", "done": 0,
                        "total": len(selected), "failed": 0,
                        "started_at": started_at, "finished_at": None})
            thread = threading.Thread(target=self._worker, args=(job,),
                                      name=f"open-eval-{run_id}", daemon=True)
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

    @staticmethod
    def _validate_modalities(modalities: Sequence[str]) -> tuple[str, ...]:
        """校验起跑或重评时使用的模态。"""
        mods = tuple(dict.fromkeys(modalities or ()))
        unknown = [m for m in mods if m not in ALL_MODALITIES]
        if unknown:
            raise EvalValidationError(
                f"modalities 含未知模态：{sorted(unknown)}"
                f"（只支持 {sorted(ALL_MODALITIES)}）")
        if not mods:
            raise EvalValidationError("请至少选择一种影片模态")
        return mods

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

        活跃守卫用活跃集合 `_active_run_ids` 与重评审源 `_rereview_source`
        （不是注册表 status——worker 落终态在
        status 翻转之后、写盘收尾之前，窄窗口内 status 已终态但删除会与
        写盘竞态）；run_id 解析后必须是输出根下的**单段**目录——越界形态
        （`..`/绝对路径）与「解析后等于根」（`.`，防 rmtree 整个输出根）、
        嵌套段（`a/b`）一律按不存在处理（False，与闭环 delete 及 router
        _run_dir 的 404 同口径）。磁盘 meta 残留 status=running 但不在
        注册表 → interrupted 语义（进程死亡残留），可删。返回是否实际
        存在并删除。DB 零写入红线不变：只动 open_eval_output_root 下本
        run 目录。
        """
        root = Path(self.settings.open_eval_output_root)
        try:
            rel = (root / run_id).resolve().relative_to(root.resolve())
        except ValueError:
            return False  # 越界：按不存在处理，绝不越根动手
        if len(rel.parts) != 1:
            return False  # "."（→根本身）/嵌套段：同按不存在，防 rmtree 根
        run_dir = (root / run_id).resolve()
        with self._lock:
            if run_id in self._active_run_ids or run_id == self._rereview_source:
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
        """历史扫描：`open_eval_output_root/*/meta.json` → 摘要行（started_at 降序）。

        磁盘是持久层、注册表是进程内存：meta.status=running 且在注册表 →
        status/done/total/failed 取注册表活值（meta.json 只在起跑/终态写盘，
        运行中逐片进度不落 meta）；不在注册表 → 进程已死，标 `interrupted`
        （与正常终态在磁盘上可区分，spec §6）。
        读侧容错（宁缺勿崩）：meta 缺失/损坏的 run 跳过。五摘要键
        （pass_rate / new_pass / hit_pass / new_ratio / three_high）由
        `_read_open_summary` 读该 run 的 report.json；报告缺失/截断 →
        五键 None（宁缺勿假）。
        """
        root = Path(self.settings.open_eval_output_root)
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
                    # 在注册表 → status 与进度都用注册表活值：meta.json
                    # 只在起跑/终态写盘，运行中 done 恒为起跑值 0，逐片
                    # 进度只进注册表与 progress.jsonl（前端进度条轮询本
                    # 列表，取 meta 会一路 0% 到终态才跳 100%）；
                    # 不在 → 进程死亡残留，标 interrupted（进度保留 meta 值）
                    if state is not None:
                        status = state.status
                        done, total, failed = (state.done, state.total,
                                               state.failed)
                    else:
                        status = "interrupted"
            summary = _read_open_summary(root / name)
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
                # 历史摘要五键（pass_rate/new_pass/hit_pass/new_ratio/
                # three_high）：_read_open_summary 读 report.json，缺失全 None
                "pass_rate": summary["pass_rate"],
                "new_pass": summary["new_pass"],
                "hit_pass": summary["hit_pass"],
                "new_ratio": summary["new_ratio"],
                "three_high": summary["three_high"],
            })
        rows.sort(key=lambda row: row.get("started_at") or "", reverse=True)
        return rows

    # ---------------------------------------------------------------- worker

    def _worker(self, job: _OpenJob) -> None:
        """daemon worker 线程体：收敛 → 终态落盘 → 从活跃集合移除。

        任何意外（含收敛循环自身异常）都落终态、不滞留 running：
        status=failed + error 留痕，已完成的结果照常写盘。
        """
        # retry 挂钩①（spec §4.4）：种子预置——结转 ok 行随 results 进
        # 终态合并写盘（正常起跑 retry_ctx=None，行为不变红线）
        results: list[OpenMovieResult] = (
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
            logger.warning("开放评测 run %s 终态落盘失败：%s", job.run_id, exc)
        finally:
            with self._lock:
                # 终态清理：集合成员资格删除（锁内整体替换）——不清会让
                # cap 永久虚占一位，start 从此 409
                self._active_run_ids = tuple(
                    x for x in self._active_run_ids if x != job.run_id)

    def _converge(self, job: _OpenJob,
                  results: list[OpenMovieResult]) -> tuple[str, str | None]:
        """主收敛循环：滑动提交 + 完成序收敛，返回（终态 status, meta.error）。

        停止条件（停止后余量片从未进池、在途片跑完、结果照记）：
        - 完成序连续 ABORT_CONSECUTIVE 片 produce 失败 → aborted；
        - 完成序连续 ABORT_REVIEW_CONSECUTIVE 片评审失败（ok=True 且
          review_error）→ aborted，error 注明「评审端点熔断」；
        - cancel 事件置位 → cancelled。
        双计数互为反例（produce 失败片重置评审连败、评审失败/干净片重置
        produce 连败）。停止后到达的结果仍记入（增量落盘：停/崩不丢已
        完成片），但不再参与连败计数（终态已定，计数无意义）。
        """
        event = self._cancel_events[job.run_id]
        order = job.movies
        inflight: dict[Future, str] = {}
        next_index = 0
        produce_streak = 0
        review_streak = 0
        aborted = False
        fuse_error: str | None = None
        with ThreadPoolExecutor(max_workers=job.concurrency,
                                thread_name_prefix="open-eval") as pool:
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
                    if not result.ok:
                        produce_streak += 1
                        review_streak = 0
                    elif result.review_error is not None:
                        review_streak += 1
                        produce_streak = 0
                    else:
                        produce_streak = 0
                        review_streak = 0
                    if produce_streak >= ABORT_CONSECUTIVE:
                        aborted = True
                        self._cancel_pending(inflight)
                    elif review_streak >= ABORT_REVIEW_CONSECUTIVE:
                        aborted = True
                        fuse_error = (
                            f"评审端点熔断：完成序连续 "
                            f"{ABORT_REVIEW_CONSECUTIVE} 片评审失败，余量中止"
                            "（produce 产出不作废，已完成的评审失败片照记）")
                        self._cancel_pending(inflight)
        if aborted:
            return "aborted", fuse_error
        if event.is_set():
            return "cancelled", None
        return "succeeded", None

    @staticmethod
    def _cancel_pending(inflight: dict[Future, str]) -> None:
        """取消未启动的余量 future（已取消/在途的留在 inflight 由循环收敛）。"""
        for future in list(inflight):
            if future.cancel():
                inflight.pop(future)

    def _run_movie(self, job: _OpenJob, tt: str) -> OpenMovieResult:
        """单片干跑（线程池内执行）：produce 共 1+RETRY_PER_MOVIE 次尝试，
        成功后评审一次（评审不重试——评审失败按契约保留产出）。

        每次尝试：load（数据集快照根）→ build_spec（起跑装配快照渲染，
        纯内存零 DB）→ produce（不写库；协议无 session 形参——producer
        本不落库，未来 producer 改用会话得先改协议签名，不会静默漂移；
        run 级 settings 副本随片传入，模态在起跑定格；审计目录经
        produce 的 report_dir 参数传本 run 的 audit/）。
        produce 失败清空产出（半截产出不可信）。成功后产出二分：
        tag_id 非空 = 命中行，否则新词
        行；两路行合拼成评审清单（id 按位置合成，open_review 侧再按批次
        位置重编）——评审异常 → review_error 记录、行保留 review=None、
        产出不作废（spec §6 契约）。内容从起跑快照根加载（job.dataset_root）
        ——运行中切 override 不影响本 run。
        """
        started = time.perf_counter()
        title = ""
        error: str | None = None
        hits: list[dict] = []
        new_words: list[dict] = []
        review_error: str | None = None
        produced: list = []
        frame_parts: list[dict] = []
        generation_attempts = []
        audit_path = job.audit_dir / f"{tt}.json"
        reader = DatasetReader(job.dataset_root)
        for attempt in range(1 + RETRY_PER_MOVIE):
            attempt_started = time.perf_counter()
            produce_started = False
            try:
                content = reader.load(tt)
                title = content.asset.title
                spec = build_spec(job.context, content=content,
                                  task_id=tt, asset_id=tt,
                                  run_id=f"{job.run_id}:{tt}", asset_dir=reader.asset_dir(tt))
                spec.film_reference_tags = job.film_reference_tags.get(tt, {})
                produce_started = True
                produced = job.context.producer.produce(
                    spec, self._llm, self._embedder,
                    settings=job.run_settings, report_dir=job.audit_dir)
                frame_parts = film_frame_parts(content, spec.frames_by_scene)
                error = None
                break
            except Exception as exc:  # noqa: BLE001 —— 单片失败兜底：记 error 继续收敛
                error = f"{type(exc).__name__}: {exc}"
                produced = []
                generation_attempts.append({
                    "attempt": attempt, "elapsed_ms": elapsed_ms(attempt_started), "error": error,
                    "timing": _read_generation_audit(audit_path).get("timing") if produce_started else None,
                })
        if generation_attempts:
            audit = _read_generation_audit(audit_path)
            if error is None:
                generation_attempts.append({"attempt": attempt, "elapsed_ms": elapsed_ms(attempt_started)})
            try:
                audit_path.parent.mkdir(parents=True, exist_ok=True)
                _dump_json(audit_path, {**audit, "generation_attempts": generation_attempts})
            except OSError:
                logger.exception("无法保存开放生成重试耗时 %s", tt)
        result = OpenMovieResult(tt=tt, title=title, ok=error is None,
                                 error=error, hits=hits, new_words=new_words,
                                 review_error=review_error, elapsed_ms=None)
        with self._lock:
            job.live[tt] = result
        if error is None:
            # 生产 Judge 的分数和理由供报告展示，快照另外保存供重评。
            references = _judge_references(job.audit_dir, tt)
            library = job.context.library
            snapshot = []
            for tag in produced:
                definition = library.tag(tag.tag_id) if tag.tag_id else None
                effective_dir_id = tag.dir_id or (definition.dir_id if definition else None)
                directory = library.directory(effective_dir_id) if effective_dir_id else None
                snapshot.append({
                    "tag_id": tag.tag_id,
                    "name": definition.tag_name if definition else tag.tag_name,
                    "desc": (definition.description if definition
                             else tag.candidate_description),
                    "level": tag.level,
                    "candidate_sources": tag.candidate_sources,
                    "web_memes": tag.web_memes,
                    "dir_id": effective_dir_id,
                    "dir_name": (directory.dir_name if directory else None),
                    "dir_path": ("/".join(library.path_of(effective_dir_id))
                                 if directory else None),
                    "dir_description": (directory.description if directory else None),
                    "target_type": tag.target_type,
                    "scene_ids": [ev.scene_id for ev in (tag.evidence or [])],
                    "source_reason": tag.generation_reason,
                    "judge_reference": references.get(
                        (tag.tag_name, tag.origin, tag.target_type, tag.target_id),
                        references.get((tag.tag_name,))),
                })
            try:
                self._save_snapshot(job.run_id, tt, snapshot, content, frame_parts)
            except OSError:
                logger.exception("无法保存重评快照 %s/%s", job.run_id, tt)
            # 发布待评产出，整片评审完成后更新报告。
            self._review_produced(tt, snapshot, content, job.run_id,
                                  result=result, publish=lambda: self._publish_live(job),
                                  modalities=job.meta["modalities"], frame_parts=frame_parts)
        with self._lock:
            result.elapsed_ms = int((time.perf_counter() - started) * 1000)
        return result

    def _save_snapshot(self, run_id: str, tt: str, labels: list[dict],
                       content: ContentJSON, frame_parts: list[dict]) -> None:
        """保存标签和原始评审材料，避免重评时数据集漂移。"""
        path = Path(self.settings.open_eval_output_root) / run_id / "produced" / f"{tt}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        _dump_json(path, {"labels": labels, "content": content.model_dump(mode="json"),
                          "frame_parts": frame_parts})

    def _publish_live(self, job: _OpenJob) -> None:
        run_dir = Path(self.settings.open_eval_output_root) / job.run_id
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
                    meta = {**job.meta, "status": "running", "done": state.done,
                            "total": state.total, "failed": state.failed,
                            "started_at": state.started_at, "finished_at": state.finished_at}
                report = assemble_open_report(results, meta, audit_dir=run_dir / "audit")
                temporary = run_dir / "live.json.tmp"
                _dump_json(temporary, report)
                temporary.replace(run_dir / "live.json")
        except Exception:
            logger.exception("实时报告发布失败 %s", job.run_id)

    def _review_produced(self, tt: str, snapshot: list[dict], content: ContentJSON,
                         run_id: str, *, result: OpenMovieResult,
                         modalities: Sequence[str], publish=None,
                         frame_parts: list[dict] | None = None,
                         trace_dir: Path | None = None) -> None:
        """按产出划分命中和新词，整片盲评后原子回填结果。

        trace_dir 给出时原始响应写进该目录（重评审先写暂存目录，避免提前
        建出终态 run 目录让最后的 rename 撞名）。
        """
        hits: list[dict] = []
        new_words: list[dict] = []
        review_rows: list[dict] = []
        owners: list[dict] = []
        for item in snapshot:
            reference = item.get("judge_reference")
            if item.get("tag_id") is not None:
                row = {"tag_id": item["tag_id"], "tag_name": item["name"],
                       "level": item.get("level"), "desc": item.get("desc"),
                       "judge_reference": reference, "review": None}
                hits.append(row)
            else:
                row = {"name": item["name"], "desc": item.get("desc"),
                       "level": item.get("level"),
                       "judge_reference": reference, "review": None}
                new_words.append(row)
            row.update({key: item[key] for key in OPEN_MOUNT_FIELDS if key in item})
            row["scene_ids"] = list(item.get("scene_ids") or [])
            for key in ("candidate_sources", "web_memes"):
                if item.get(key):
                    row[key] = item[key]
            review_rows.append({
                "name": item["name"], "desc": item.get("desc"),
                "level": item.get("level"),
                "target_type": item.get("target_type"),
                "dir_name": item.get("dir_name"),
                "dir_path": item.get("dir_path") or item.get("dir_name"),
                "dir_description": item.get("dir_description"),
                "scene_ids": row["scene_ids"],
                "source_reason": item.get("source_reason"),
                "candidate_sources": item.get("candidate_sources") or [],
                "web_memes": item.get("web_memes") or [],
            })
            owners.append(row)
        with self._lock:
            result.hits, result.new_words = hits, new_words
        if publish is not None:
            publish()

        reviews = []
        review_error = None
        review_trace: dict = {}
        try:
            if review_rows:
                with timing_audit(detailed=self.settings.open_eval_detailed_audit) as review_timing:
                    review_trace["timing"] = review_timing
                    reviewed = timed_stage(
                        "independent_review", review_movie_tags, self._review_client,
                        content, review_rows, modalities=modalities,
                        frame_parts=frame_parts,
                        run_id=f"{run_id}:{tt}", request_slot=self._review_slots,
                        trace=review_trace, value_weights=self.settings.tag_value_weights)
                fields = ("pass", "relevance", "semantics", "value", "reason",
                          "evidence_scene_ids", "evaluated")
                reviews = [{key: row[key] for key in (*fields, "web_usage_supported") if key in row}
                       for row in reviewed]
        except Exception as exc:  # noqa: BLE001 —— 评审失败时保留生成产出
            review_error = f"{type(exc).__name__}: {exc}"
        with self._lock:
            for owner, review in zip(owners, reviews):
                owner["review"] = review
            result.review_error = review_error
        if review_rows:
            directory = trace_dir if trace_dir is not None else (
                Path(self.settings.open_eval_output_root) / run_id)
            self._save_review_trace(directory, tt, review_trace, review_error)
        if publish is not None:
            publish()

    def _save_review_trace(self, directory: Path, tt: str, trace: dict,
                           error: str | None) -> None:
        """评审逐批原始响应与失败原因落盘（review/<tt>.json）。

        评审失败时报告只留一句错误，无法还原是漏字段、id 错误还是顶层结构
        漂移；原始响应留在盘上，诊断端点按片透出。写失败只告警，不影响结果。
        """
        path = directory / "review" / f"{tt}.json"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _dump_json(path, {"error": error, **trace})
        except OSError:
            logger.exception("无法保存评审原始响应 %s/%s", directory.name, tt)

    def rereview(self, run_id: str) -> dict:
        """使用原 run 的材料和产出快照，另存一份重评报告。

        准入（D6=A，eval-concurrent 2026-12）：与 start 相同的 cap 合计
        公式——重评审不再要求全形态空闲，子 run 计入活跃集合（占位与
        清理只动 child 一个元素，见 finally）。同步执行（HTTP 线程；
        不跨线程串行——cap≥2 下并发重评审可能），执行模型不变。
        """
        root = Path(self.settings.open_eval_output_root).resolve()
        source = (root / run_id).resolve()
        if source.parent != root or source.name != run_id:
            raise EvalValidationError(f"无效的 run_id：{run_id}")
        with self._lock:
            # cap 准入（D6=A）：与 start 相同的合计公式（对端 probe 的
            # tuple 契约）——达上限抛 RunBusyError
            peer_ids = self.busy_probe() if self.busy_probe else ()
            cap = self.settings.eval_max_active_runs
            if len(self._active_run_ids) + len(peer_ids) >= cap:
                raise RunBusyError(
                    f"并发评测 run 已达上限 {cap}（全形态合计）："
                    + ", ".join(self._active_run_ids + peer_ids))
            child_id = self._new_run_id()
            # 追加（不清场——其他 run 可能活跃）；_rereview_source 单值
            # 只作留痕：rereview 同步执行但**不跨 HTTP 线程串行**——
            # cap≥2 下并发重评审可能，并发时该值只反映最后写入的源
            # （无守卫语义，已知过渡单值）
            self._active_run_ids = self._active_run_ids + (child_id,)
            self._rereview_source = run_id
        try:
            try:
                meta = json.loads((source / "meta.json").read_text(encoding="utf-8"))
                original = json.loads((source / "raw_results.json").read_text(encoding="utf-8"))
                if meta["status"] == "running":
                    raise EvalValidationError(f"run 非终态，无法重评审：{run_id}")
                modalities = self._validate_modalities(meta["modalities"])
                results = [OpenMovieResult(**row) for row in original]
            except (OSError, ValueError, TypeError, KeyError) as exc:
                raise EvalValidationError(f"原评测缺少完整材料快照或结果不可读：{run_id}") from exc

            started_at = _now_iso()
            reviewable = [result for result in results if result.ok and (result.hits or result.new_words)]
            with tempfile.TemporaryDirectory(prefix=".rereview-", dir=root) as stage:
                staged = Path(stage) / child_id
                staged.mkdir()
                for result in reviewable:
                    try:
                        snapshot = json.loads((source / "produced" / f"{result.tt}.json")
                                              .read_text(encoding="utf-8"))
                        labels = snapshot["labels"]
                        content = ContentJSON.model_validate(snapshot["content"])
                        frame_parts = snapshot["frame_parts"] if "video" in modalities else []
                    except (OSError, ValueError, TypeError, KeyError) as exc:
                        raise EvalValidationError(
                            f"原评测缺少完整材料快照或结果不可读：{run_id}/{result.tt}") from exc
                    started = time.perf_counter()
                    self._review_produced(result.tt, labels, content, child_id,
                                          result=result, modalities=modalities,
                                          frame_parts=frame_parts, trace_dir=staged)
                    result.elapsed_ms = int((time.perf_counter() - started) * 1000)

                meta.update({
                    "run_id": child_id, "source_run_id": run_id,
                    "started_at": started_at, "finished_at": _now_iso(),
                    "review": {**review_calibre(self.settings, self._llm, self._review_client),
                               "prompt_version": REVIEW_PROMPT_VERSION},
                    "review_concurrency": 1,
                    # 在途 LLM 预算留痕（eval-concurrent 2026-12）：重评审
                    # 子 run 同 start 口径——与其他 run 并行时排队变慢的
                    # 归因口径
                    "llm_max_inflight": self.settings.llm_max_inflight,
                })
                for name in ("produced", "audit"):
                    if (source / name).is_dir():
                        shutil.copytree(source / name, staged / name)
                report = assemble_open_report(results, meta, audit_dir=staged / "audit")
                _dump_json(staged / "raw_results.json", [asdict(result) for result in results])
                write_open_report(staged, report)
                _dump_json(staged / "meta.json", meta)
                staged.rename(root / child_id)

            return {"run_id": child_id, "source_run_id": run_id, "reviewed": len(reviewable),
                    "review_failed": sum(r.review_error is not None for r in results)}
        finally:
            with self._lock:
                # 只移除 child_id 一个元素（其他 run 可能仍活跃——不清场）；
                # _rereview_source 单值只作留痕：并发重评审下由最后完成者
                # 清位（无守卫语义，见准入侧注释）
                self._active_run_ids = tuple(
                    x for x in self._active_run_ids if x != child_id)
                self._rereview_source = None

    def retry(self, run_id: str, *, wait: bool = False) -> RunState:
        """失败用例原地重试（eval-retry 2026-12，spec §4.3-§4.6）。

        失败片（ok=False，produce 失败）与未跑余量片重跑、成功片结转
        （含 review_error 的 ok 片——D5：评审失败归 rereview 领地，原样
        结转不重新评审）、原 run 原地续写（D1=B）。校验序两段式：锁外
        重活（路径守卫 → meta 可读 → 守卫 → 行集 → 重试集），锁内终判 +
        cap + 翻转（原子防双开；注册表无而 meta.status=running = 崩溃
        残留，放行）。入场动作：归档旧正典 → meta 覆写（status=running +
        retries 条目）→ live 播种（种子进 job.live，报告形）→ worker 带
        retry_ctx 种子重跑（终态合并写盘）。守卫失败不占活跃集合。
        """
        root = Path(self.settings.open_eval_output_root).resolve()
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

        # ---- 锁外：守卫段（spec §4.2；open 守卫包键 + 评审口径）----
        lib_meta = meta.get("library") or {}
        xlsx_path = lib_meta.get("xlsx_path")
        xlsx_md5 = lib_meta.get("xlsx_md5")
        missing = [key for key in
                   ("dataset_root", "policy", "modalities", "concurrency",
                    "generation_batch", "review")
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
                ("embedding", getattr(self._embedder, "name"),
                 meta.get("embedding_model", ""))):
            if current != recorded:
                raise EvalValidationError(
                    f"模型已变更（{label}: {recorded} → {current}）——"
                    "重跑全量或恢复原端点配置")
        # 评审口径守卫（Q4=a，open 特有）：与 start 落 meta 的合成同式
        current_review = {**review_calibre(self.settings, self._llm,
                                           self._review_client),
                          "prompt_version": REVIEW_PROMPT_VERSION}
        if current_review != meta.get("review"):
            raise EvalValidationError(
                "模型已变更（评审口径不符）——重跑全量或恢复原端点配置")

        # ---- 锁外早判：显然在跑的 run 直接拒（open 起跑不写 live 空集
        # ——running 首跑无行集可读，不能等行集段才报「运行中」；锁内
        # 终判仍在，防竞态翻转）
        with self._lock:
            state = self._runs.get(run_id)
            if state is not None and state.status == "running":
                raise EvalValidationError(f"run 运行中：{run_id}")

        # ---- 锁外：行集读取（raw → live 回落）与重试集 ----
        # raw 是行形 list；live.json 在本形态是报告形 dict（终审 Fix 2）：
        # 崩溃残留（raw 从未写）从 live 的 movies 行按 dataclass 字段回构
        # 行集（派生键剔除）——spec §4.6 崩溃自愈对 open 的承诺由此闭合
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
                allowed = {f.name for f in fields(OpenMovieResult)}
                rows = [{k: m[k] for k in m if k in allowed} for m in movies]
        if rows is None:
            raise EvalValidationError(
                f"该 run 无单片明细（未完成或产物缺失）：{run_id!r}")
        try:
            ok_rows = [OpenMovieResult(**r) for r in rows if r.get("ok")]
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

        # job 重建（守卫后的库重载 + policy/run_settings 反解；
        # audit_dir/produced 旁路产物原地不动）
        library = library_from_xlsx(xlsx_bytes)
        policy = GenerationPolicy(**new_meta["policy"])
        run_settings = self.settings.model_copy(update={
            "mtg_modalities": ",".join(new_meta["modalities"]),
            "mtg_scene_batch_size": new_meta["generation_batch"]["scenes"],
            "mtg_directory_batch_size":
                new_meta["generation_batch"]["directories"]})
        context = load_assembly_context(
            "open", json.dumps(asdict(policy)), library=library)
        job = _OpenJob(
            run_id=run_id, movies=scope,
            concurrency=meta["concurrency"], started_at=meta["started_at"],
            meta=new_meta, dataset_root=dataset_root, context=context,
            run_settings=run_settings,
            audit_dir=Path(self.settings.open_eval_output_root)
            / run_id / "audit",
            film_reference_tags=new_meta.get("film_reference_tags") or {},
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
            name=f"open-eval-retry-{run_id}", daemon=True)
        thread.start()
        if wait:
            thread.join()
        return replace(self._runs[run_id])

    def _record_result(self, run_id: str, result: OpenMovieResult) -> None:
        """锁内更新注册表并追加 progress.jsonl 一行（增量落盘）。
        `review` 三态：ok（评审成功或零产出无需评审）/ failed（评审
        失败）/ skipped（produce 失败未发起评审）。failed 只统计 produce
        失败（评审失败片仍 ok——spec §6 契约）。
        """
        state = self._runs.get(run_id)
        if state is None:
            return
        review_status = ("skipped" if not result.ok
                         else "failed" if result.review_error is not None
                         else "ok")
        line = {"tt": result.tt, "ok": result.ok, "review": review_status,
                "hits": result.hits, "new_words": result.new_words,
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

    def _write_artifacts(self, job: _OpenJob, results: list[OpenMovieResult],
                         status: str, error: str | None) -> None:
        """终态写盘（worker 主线程）：meta.json → raw_results.json → 报告三件套。

        写序非原子（meta 先行、报告最后）：读侧（history）对缺失/截断的
        report.json 按「该 run 无报告」容错。报告口径用终态 meta（banner
        需要 status/done/total）；audit/ 已由 mtg 管线经 run 级 settings
        副本落进本目录，judge 段按 run_dir/audit 读。组装/落盘异常向上抛
        （worker 兜底记日志）——meta/raw 已先行落盘，报告缺失按「无报告」
        容错，不滞留 running。
        """
        run_dir = Path(self.settings.open_eval_output_root) / job.run_id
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
        _dump_json(run_dir / "raw_results.json", [asdict(result) for result in results])
        # 报告三件套（report.json / report.md / metrics.csv）：
        # assemble_open_report → write_open_report（镜像闭环 _write_artifacts
        # 的写序）；judge 段读 run 目录的 audit/<tt>.json
        report = assemble_open_report(results, meta,
                                      audit_dir=run_dir / "audit")
        write_open_report(run_dir, report)

    def _progress_path(self, run_id: str) -> str:
        return os.path.join(self.settings.open_eval_output_root, run_id,
                            "progress.jsonl")

    def _new_run_id(self, generation_batch: tuple[int, int] | None = None) -> str:
        """`run-YYYYMMDD-HHMMSS-xxxx`：时间戳人读 + 2 字节随机防同秒撞名。

        输出根已有同名目录（撞名/残留）时换 token 重试，8 次仍撞 →
        EvalValidationError（多半是输出根异常，显式失败优于静默并入）。
        """
        for _ in range(8):
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            run_id = f"run-{stamp}-{secrets.token_hex(2)}"
            if generation_batch is not None:
                scenes, directories = generation_batch
                run_id += f"-j{scenes}-k{directories}"
            if not os.path.isdir(os.path.join(
                    self.settings.open_eval_output_root, run_id)):
                return run_id
        raise EvalValidationError(
            "run_id 生成重试 8 次仍撞名，请检查 open_eval_output_root")
