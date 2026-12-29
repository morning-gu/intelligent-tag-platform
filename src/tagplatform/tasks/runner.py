"""生成任务管理器（横切执行器）：线程池调度与 run 提交。

数据层重构 Task 7 定稿：本模块仍是**纯任务管理器**——线程池封装
（TaskExecutor：submit_run/shutdown，workers=0 同步模式）与生成 run 的
启动孤儿清理（reset_orphan_runs，Task 14）。生成侧的完整执行序列住
`_execute_run`（四步序，见其 docstring）：旧任务链的 DB 任务行读写已随
任务表退役——v4_0001 基线不含任务表，run 的状态机唯一真相是 run 目录的
meta.json（T2 协议），提交即传 run_dir + GenerationRunParams。

TaskExecutor 为线程池封装：workers=0 时不建池、submit_run 即同步执行
（Settings.generation_workers=0 的钉死语义，测试与单步调试用）；DB 只
出现在装配快照（SqlTagLibraryRepository.load_snapshot）与终态入库
（SqlGenerationImportRepository.import_run，实现自持 session_factory 开短
事务）两处——核心循环（逐资产 produce）零 session。llm/embedder 由
应用装配（create_app 构建后注入，沿用既有构造方式）。shutdown 供应用
退出时关池。reset_orphan_runs 供 create_app 启动时复位进程重启留下的
在途孤儿（meta=running 的 run——执行器是进程内线程池，本进程启动时
不可能有存活的执行线程，一律置 interrupted 终态）。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import asyncio
import json
import threading
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

from tagplatform.capabilities.llm.scheduling import (
    CancellationSignal,
    cancellation_scope,
    check_cancelled,
    run_sync,
    scheduler,
)
from tagplatform.capabilities.storage.repositories import (
    SqlGenerationImportRepository,
    SqlTagLibraryRepository,
)
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.generation.assemble import (
    build_spec,
    load_assembly_context,
)
from tagplatform.services.generation.base import GenerationPolicy
from tagplatform.services.generation.closed.confidence import apply_confidence
from tagplatform.services.generation.closed.run_config import from_settings
from tagplatform.services.generation.filtering import (
    FilterContext,
    run_filter_chain,
)
from tagplatform.services.generation.open.prompt_samples import PromptSampleBatch
from tagplatform.services.generation.results import mount_key, produced_tag_to_dict
from tagplatform.services.generation.trace import ProduceTrace, StageUsageLLM
from tagplatform.services.runs.protocol import (
    AUDIT_DIRNAME,
    append_progress,
    read_meta,
    write_meta,
    write_results,
)
from tagplatform.services.generation.open.film_references import (
    FilmReferenceEntry,
    build_reference_pool,
)
from tagplatform.settings import Settings, get_settings

logger = logging.getLogger(__name__)

#: llm_raw 文件名白名单（asset_id 进文件名前的守卫，口径同评测侧
#: `_TT_FILENAME_RE`）：路径穿越/空串/怪字符/超长直接跳过文件（trace
#: 照常落行，宁缺勿险）
_ASSET_FILENAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _now_iso() -> str:
    """UTC ISO 时间戳（含微秒：历史按 started_at 排序需可分辨同秒 run）。"""
    return datetime.now(timezone.utc).isoformat()


@dataclass
class GenerationRunParams:
    """一次生成 run 的执行参数（提交受理后不可变；策略已由编排层定形）。

    - `dataset_root` / `asset_ids`：数据集根与本次打标资产清单（已校验
      存在、去重保序；空列表在编排层被拒）；
    - `mode`：closed / open / websearch（已过注册表校验）；
    - `policy`：编排层合并后的生成策略，包含开放生成的合批、热梗和参考片配置；
    - `concurrency`：开放生成请求并发上限；
    - `inner_concurrency`：closed 片内并发显式请求值（锚点池 +
      confidence 标签池共用旋钮；None=未请求 → 装配链不注入
      closed_config，confidence 回落 settings 现值——生产链零漂移）。
    """

    dataset_root: str
    asset_ids: list[str]
    mode: str
    policy: GenerationPolicy | None = None
    concurrency: int = field(default=4, kw_only=True)
    inner_concurrency: int | None = field(default=None, kw_only=True)


class TaskExecutor:
    """生成 run 线程池执行器：线程内跑 `_execute_run` 四步序。

    workers=0 时不建池、submit_run 即同步执行（Settings.generation_workers=0
    的钉死语义，测试与单步调试用）；shutdown 供应用退出时关池（T9
    lifespan）。DB 两处：装配前库快照与终态后入库，均经仓储自持的
    session_factory 开短事务——核心循环零 session。取消是 run 级信号：
    open 停止排队请求，closed/websearch 停止后续资产；在途 LLM 请求由
    client 适配层硬关闭，已完成结果保留。
    """

    def __init__(self, session_factory, llm, embedder, workers: int = 2, *,
                 prompt_sample_dir: str = "", settings: Settings | None = None):
        self._session_factory = session_factory
        self._llm = llm
        self._embedder = embedder
        self._prompt_sample_dir = prompt_sample_dir
        self._settings = settings
        # 仓储（Task 6）：库快照读 + run 结果入库（实现自持 session_factory，
        # 一事务内提交——执行器线程是唯一调用方）
        self._library_repo = SqlTagLibraryRepository(session_factory)
        self._import_repo = SqlGenerationImportRepository(session_factory)
        self._signals: dict[str, CancellationSignal] = {}
        self._signal_lock = threading.Lock()
        self._pool = (None if workers <= 0 else
                      ThreadPoolExecutor(max_workers=workers,
                                         thread_name_prefix="generation"))

    def submit_run(self, run_dir: Path, params: GenerationRunParams) -> None:
        """提交 run 执行；workers=0 时同步执行（submit 返回即完成）。

        run 目录由编排层创建并写好 running 骨架 meta；本执行器只负责
        跑完四步序并把终态写回同一份 meta。
        """
        # 所有 mode 都注册取消信号：排队中的 run 可在装配前取消；
        # 在途请求由 LLM 适配层注册硬关闭回调。
        with self._signal_lock:
            self._signals[run_dir.name] = CancellationSignal()
        if self._pool is None:
            self._run(run_dir, params)
            return
        self._pool.submit(self._run, run_dir, params)

    def cancel(self, run_id: str) -> bool:
        with self._signal_lock:
            signal = self._signals.get(run_id)
            if signal is None or signal.is_set():
                return False
            signal.set()
            return True

    def shutdown(self) -> None:
        """关闭线程池并等待在途任务结束（同步模式无池，空操作）。"""
        if self._pool is not None:
            self._pool.shutdown(wait=True)

    def _run(self, run_dir: Path, params: GenerationRunParams) -> None:
        """工作线程体：执行四步序；异常吞并记日志。

        run 自身的失败已由 _execute_run 落进 meta（failed + error），能
        外抛的只剩基础设施级意外（会话工厂故障等）——记日志留痕，不向
        线程池外传播；进程重启后滞留 running 的 run 由启动期
        reset_orphan_runs 复位 interrupted（见模块 docstring）。
        """
        signal = self._signals.get(run_dir.name) or CancellationSignal()
        try:
            with cancellation_scope(signal):
                self._execute_run(Path(run_dir), params, signal)
        except Exception:
            logger.exception("生成 run 线程执行异常 run_dir=%s", run_dir)
        finally:
            with self._signal_lock:
                self._signals.pop(run_dir.name, None)

    # ---------------------------------------------------------------- 四步序

    def _execute_run(self, run_dir: Path, params: GenerationRunParams,
                     cancel_signal: CancellationSignal) -> None:
        """执行一个生成 run：装配 → 核心 → 落盘 → 入库（计划钉死四步）。

        1. **装配**（DB 之一）：`SqlTagLibraryRepository.load_snapshot` 取库
           快照 + `DatasetReader` 数据集读器 + `load_assembly_context`
           （`library=快照`，R1）——库读取一次性发生在 run 起点；
        2. **核心**（零 DB）：逐资产检查取消信号后 `build_spec`
           （`GenerationSpec.task_id` 填 run_id——任务 id 概念退役，spec
           身份即 run）→ `produce`（open 的生成审计与 closed 的置信度
           报告都写 `run_dir/audit/`）→ 过滤责任链（占位环节透传）→
           progress.jsonl 追加一行 + llm_raw/<asset_id>.json（closed
           漏斗原始输出，按资产分文件）；
        3. **落盘**：`write_results`（正典一次性原子写）。资产级
           失败逐资产记录（progress 行 + meta 计数）不中断收敛，任一资产
           失败即 run failed（error 透出首个失败原因，产出照常落盘）；
        4. **入库**（DB 之二）：`SqlGenerationImportRepository.import_run`
           把 results.json 写进 pre_asset_tag（删旧插新/审核分流/别名
           回写，一事务内提交）。入库期间 meta 保持 running，入库
           结束后写终态；生成或入库失败都置 failed，保留磁盘结果。
        """
        meta = read_meta(run_dir) or {}
        run_id = str(meta.get("run_id") or run_dir.name)
        run_started = time.perf_counter()
        rows: list[dict] = []
        failed = 0
        cancelled = False
        done = 0
        first_error: str | None = None
        prompt_version: str | None = None
        def finish_if_cancelled():
            if not cancel_signal.is_set() or rows:
                return False
            meta.update(status="cancelled", done=done, failed=failed, produced=0,
                        elapsed_ms=round((time.perf_counter() - run_started) * 1000),
                        error=first_error, finished_at=_now_iso())
            write_meta(run_dir, meta)
            return True

        if finish_if_cancelled():
            return
        try:
            # 步骤 1：装配（库快照 = 本 run 的唯一一次库读取）
            reader = DatasetReader(params.dataset_root)
            library = self._library_repo.load_snapshot()
            policy_json = (json.dumps(asdict(params.policy))
                           if params.policy is not None else "")
            context = load_assembly_context(params.mode, policy_json,
                                            library=library)
            # closed 片内并发显式请求（2027-01 全并行拍板）：per-run
            # 覆写 inner_concurrency——resolved 快照挂 context.closed_config
            # 随 build_spec 进 spec（producer 锚点池 + confidence 标签池
            # 共用读点）。仅显式请求时注入；None → closed_config 保持
            # None → confidence 回落 settings 现值（生产链零漂移）。
            # ClosedRunConfig 为 frozen 快照——dataclasses.replace 重建而非
            # 原地覆写（FrozenInstanceError）
            if (params.mode == "closed"
                    and params.inner_concurrency is not None):
                run_cfg = from_settings(self._settings or get_settings())
                context.closed_config = replace(
                    run_cfg, inner_concurrency=params.inner_concurrency)
            prompt_version = context.producer.prompt_version
            prompt_samples = (
                PromptSampleBatch(self._prompt_sample_dir)
                if self._prompt_sample_dir and params.mode == "open" else None)
            reference_pool = None
            if params.mode == "open":
                if finish_if_cancelled():
                    return
                if context.policy.film_references_enabled:
                    reference_pool = self._load_reference_pool(reader, library)
                self._run_open(run_dir, run_id, params, reader, context,
                               prompt_samples, reference_pool, meta, cancel_signal, rows)
                cancelled = cancel_signal.is_set()
                done, failed, first_error = meta["done"], meta["failed"], meta.get("error")
            else:
                for asset_id in params.asset_ids:
                    if cancel_signal.is_set():
                        cancelled = True
                        break
                    started = time.perf_counter()
                    record: dict = {"asset_id": asset_id, "ok": True, "produced": 0,
                                    "error": None}
                    try:
                        asset_rows = self._produce_asset(
                            run_dir, run_id, asset_id, reader, context)
                        record["produced"] = len(asset_rows)
                        rows.extend(asset_rows)
                        done += 1
                    except asyncio.CancelledError:
                        # 硬取消：当前资产不产出、不计失败，保留已完成资产。
                        cancelled = True
                        record["ok"] = False
                        record["error"] = "CancelledError: run cancelled"
                        record["elapsed_ms"] = round(
                            (time.perf_counter() - started) * 1000)
                        append_progress(run_dir, record)
                        break
                    except Exception as exc:  # noqa: BLE001 —— 资产级失败：记录后继续
                        failed += 1
                        record["ok"] = False
                        record["error"] = f"{type(exc).__name__}: {exc}"
                        if first_error is None:
                            first_error = record["error"]
                        logger.exception("生成 run %s 资产 %s 执行失败",
                                         run_id, asset_id)
                    record["elapsed_ms"] = round(
                        (time.perf_counter() - started) * 1000)
                    append_progress(run_dir, record)
        except Exception as exc:  # noqa: BLE001 —— run 级失败：终态 failed
            failed = len(params.asset_ids)
            first_error = f"{type(exc).__name__}: {exc}"
            logger.exception("生成 run %s 装配失败", run_id)

        # 覆盖最后一个资产完成后、取消请求到达的竞态；部分结果照常落盘。
        cancelled = cancelled or cancel_signal.is_set()
        if finish_if_cancelled():
            return
        # 步骤 3：先落盘正典，供入库仓储读取。
        write_results(run_dir, rows)
        try:
            # 步骤 4：入库事务结束后才能发布任务终态。
            summary = self._import_repo.import_run(run_dir, origin=params.mode)
        except Exception as exc:  # noqa: BLE001 —— 保留磁盘正典及入库失败原因
            meta["import_error"] = f"{type(exc).__name__}: {exc}"
            logger.exception("生成 run %s 入库失败（正典已落盘，可重放）",
                             run_id)
        else:
            logger.info(
                "生成 run %s 入库汇总：产出 %d 行 → 新插 %d 条（自动通过 "
                "%d、挂载 %d）、撞既有行跳过 %d 条",
                run_id, len(rows), summary.inserted,
                summary.auto_approved, summary.mounted,
                summary.skipped_finalized)
        # 入库可能耗时；期间受理的取消同样以 cancelled 收尾，结果照常保留。
        cancelled = cancelled or cancel_signal.is_set()
        meta.update({
            "status": "cancelled" if cancelled else (
                "failed" if first_error or meta.get("import_error") else "succeeded"),
            "done": done,
            "failed": failed,
            "produced": len(rows),
            "elapsed_ms": round((time.perf_counter() - run_started) * 1000),
            "error": first_error,
            "finished_at": _now_iso(),
        })
        if prompt_version is not None:
            meta["model_version"] = getattr(self._llm, "model", None)
            meta["prompt_version"] = prompt_version
        write_meta(run_dir, meta)

    def _load_reference_pool(self, reader: DatasetReader, library):
        """装配步骤从业务库已打标通用全片标签与预存梗概向量构建只读参考池。"""
        tags_by_asset = self._library_repo.load_asset_content_tags()
        if not tags_by_asset:
            return None
        available = set(reader.list_assets())
        entries: list[FilmReferenceEntry] = []
        for aid in sorted(available.intersection(tags_by_asset)):
            filtered = {
                dir_id: tags
                for dir_id, tags in tags_by_asset[aid].items()
                if library is None or library.scope_of(dir_id) == "content"
            }
            if not filtered:
                continue
            try:
                film = reader.load(aid)
            except Exception:
                continue
            summary = film.content.summary.strip()
            if not summary:
                continue
            entries.append(
                FilmReferenceEntry(
                    asset_id=aid,
                    title=film.asset.title.strip() or aid,
                    summary=summary,
                    tags_by_dir=filtered,
                )
            )
        if not entries:
            return None
        cached = self._library_repo.load_summary_embeddings()
        return build_reference_pool(
            entries,
            self._embedder,
            cached_vectors=cached,
            on_computed=self._library_repo.upsert_summary_embeddings,
        )

    def _run_open(self, run_dir, run_id, params, reader, context, samples,
                  references, meta, cancel_signal, rows):
        completed = {}
        meta.update(done=0, failed=0, produced=0, concurrency=params.concurrency)
        scheduled_write = None

        def flush():
            nonlocal scheduled_write
            scheduled_write = None
            write_meta(run_dir, meta)

        def progress(snapshot):
            nonlocal scheduled_write
            meta["request_progress"] = snapshot
            # 同一轮调度的多个槽位变动合并落盘，长请求也能看到最后一次变动。
            if scheduled_write is None:
                scheduled_write = asyncio.get_running_loop().call_later(0.2, flush)

        async def produce(asset_id):
            start = time.perf_counter()
            try:
                content = await asyncio.to_thread(reader.load, asset_id)
                check_cancelled()
                spec = build_spec(context, content=content, task_id=run_id,
                                  asset_id=asset_id, run_id=f"{run_id}:{asset_id}",
                                  asset_dir=reader.asset_dir(asset_id))
                spec.prompt_samples = samples
                spec.reference_pool = references
                mounts = {}
                tags = await context.producer.produce_async(
                    spec, self._llm, self._embedder, settings=self._settings,
                    report_dir=run_dir / AUDIT_DIRNAME, mount_ids=mounts)
                result = self._finish_asset(run_dir, run_id, asset_id, context, content, spec,
                                            tags, ProduceTrace(), {}, mounts)
                return result, None, start
            except Exception as exc:
                logger.exception("开放生成 %s 资产 %s 失败", run_id, asset_id)
                return [], f"{type(exc).__name__}: {exc}", start

        def publish(asset_id, outcome):
            result, error, start = outcome
            completed[asset_id] = result
            meta["failed" if error else "done"] += 1
            meta["produced"] += len(result)
            if error and not meta.get("error"):
                meta["error"] = error
            append_progress(run_dir, dict(asset_id=asset_id, ok=not error, produced=len(result),
                                          error=error, elapsed_ms=round((time.perf_counter()-start)*1000)))
            write_meta(run_dir, meta)

        async def run():
            try:
                await scheduler().map(params.asset_ids, produce, publish)
            finally:
                if scheduled_write is not None:
                    scheduled_write.cancel()
                flush()

        run_sync(run(), params.concurrency, stop=cancel_signal,
                 progress=progress, run_id=run_id)
        for aid in params.asset_ids:
            rows.extend(completed.get(aid, []))

    def _produce_asset(self, run_dir, run_id, asset_id, reader, context):
        content = reader.load(asset_id)
        spec = build_spec(context, content=content, task_id=run_id,
                          asset_id=asset_id, run_id=f"{run_id}:{asset_id}",
                          asset_dir=reader.asset_dir(asset_id))
        trace = ProduceTrace()
        websearch_audit: dict = {}
        mode = context.producer.mode
        mount_ids = {}
        if mode == "websearch":
            tags = context.producer.produce(spec, self._llm, self._embedder,
                                            trace=trace,
                                            audit_out=websearch_audit)
        else:
            tags = context.producer.produce(spec, self._llm, self._embedder,
                                            trace=trace)
        return self._finish_asset(run_dir, run_id, asset_id, context, content, spec,
                                  tags, trace, websearch_audit, mount_ids)

    def _finish_asset(self, run_dir, run_id, asset_id, context, content, spec,
                      tags, trace, websearch_audit, mount_ids):
        mode = context.producer.mode
        # 过滤责任链（合 main 的 filtering 能力）：两环节当前占位透传、
        # 不消费会话——核心循环零 session 的裁定经此传 None；未来环节
        # 需要 DB 时须先改装配步骤把所需数据快照进 FilterContext
        tags, _reports = run_filter_chain(
            tags,
            FilterContext(task_id=run_id, asset_id=asset_id,
                          mode=mode, content=content),
            None)
        # 置信度计算（closed-only）：Craw 覆写 + MD 报告落 run_dir/audit；
        # 环节内部全面降级（任何失败只 warning，不把 run 落 failed）。
        # 开关关闭时跳过计算，confidence 置 None、MD 不产出（区别于降级
        # 失败保留 producer 原值——None = 未计算）
        confidence_results = []
        if mode == "closed" and tags:
            if self._settings.closed_confidence_enabled:
                # 置信度环节的 LLM 调用经用量代理记入 trace 的
                # confidence 阶段（apply_confidence 签名不动——降级
                # 红线零侵入，内部 complete 全走代理）
                confidence_results = apply_confidence(
                    tags, spec, content.asset.title or asset_id,
                    None, StageUsageLLM(self._llm, trace, "confidence"),
                    report_dir=run_dir / AUDIT_DIRNAME)
            else:
                for tag in tags:
                    tag.confidence = None
        raw_rows = trace.raw_rows()
        _write_llm_raw(run_dir, asset_id, raw_rows)
        asset_name = content.asset.title or asset_id
        if mode == "closed":
            _write_closed_audit(
                run_dir, asset_id, asset_name,
                trace=trace,
                library=context.library,
                confidence_results=confidence_results,
                has_llm_raw=bool(raw_rows),
            )
        elif mode == "websearch" and websearch_audit:
            _write_audit_json(run_dir, asset_id, websearch_audit)
        return [produced_tag_to_dict(tag, asset_id=asset_id,
                                     asset_name=asset_name, candidate_id=mount_ids.get(mount_key(tag))) for tag in tags]


def _write_audit_json(run_dir: Path, asset_id: str, payload: dict) -> None:
    """将单资产结构化审计写盘至 `audit/<asset_id>.json`。"""
    if not _ASSET_FILENAME_RE.fullmatch(asset_id):
        return
    target = run_dir / AUDIT_DIRNAME
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{asset_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def _summarize_closed_funnel(snapshot: dict) -> dict:
    """从 ProduceTrace.snapshot() 聚合闭环漏斗计数（与闭环评测口径一致）。"""
    candidates = snapshot.get("candidates") or []
    batches = snapshot.get("batches") or []
    fabricated = snapshot.get("fabricated") or []
    counts = {
        "n_recall": len(candidates),
        "n_mentioned": 0,
        "n_kept": 0,
        "n_gate": 0,
        "n_unmountable": 0,
        "n_m_cap": 0,
        "n_fabricated": len(fabricated),
        "n_batches": len(batches),
        "parse_retries": sum(1 for b in batches if b.get("parse_retried")),
        "max_tags": int(snapshot.get("max_tags") or 0),
    }
    for row in candidates:
        outcome = row.get("outcome")
        if outcome != "unmentioned":
            counts["n_mentioned"] += 1
        if outcome == "kept":
            counts["n_kept"] += 1
        elif outcome == "gate":
            counts["n_gate"] += 1
        elif outcome == "unmountable":
            counts["n_unmountable"] += 1
        elif outcome == "m_cap":
            counts["n_m_cap"] += 1
    return counts


def _write_closed_audit(
    run_dir: Path,
    asset_id: str,
    asset_name: str,
    *,
    trace: ProduceTrace,
    library,
    confidence_results: list,
    has_llm_raw: bool,
) -> None:
    """落盘闭环单资产结构化审计：漏斗、候选踪迹、目录路径与置信度三分量明细。"""
    snapshot = trace.snapshot()
    dir_ids = {c["dir_id"] for c in snapshot.get("candidates") or [] if c.get("dir_id")}
    directory_paths: dict[str, str] = {}
    if library is not None:
        for dir_id in sorted(dir_ids):
            path = library.path_of(dir_id)
            if path:
                directory_paths[dir_id] = "/".join(path)
    confidence_rows = []
    for item in confidence_results:
        verify_map = {}
        for modality, verdict in (item.verify_score or {}).items():
            verify_map[modality] = {
                "r": verdict.r,
                "sufficiency": verdict.sufficiency,
                "t": verdict.t,
                "v": verdict.v,
            }
        confidence_rows.append({
            "tag_id": item.tag_id,
            "tag_name": item.tag_name,
            "sevi_scores": list(item.sevi_scores),
            "variance": item.variance,
            "c_cons": item.c_cons,
            "cons_partial": item.cons_partial,
            "verify_score": verify_map,
            "ver_weights": dict(item.ver_weights),
            "c_ver": item.c_ver,
            "ver_partial": item.ver_partial,
            "modality_scores": dict(item.modality_scores),
            "s_values": dict(item.s_values),
            "pairwise_d": dict(item.pairwise_d),
            "c_s": item.c_s,
            "c_c": item.c_c,
            "c_mod": item.c_mod,
            "mod_partial": item.mod_partial,
            "c_raw": item.c_raw,
        })
    _write_audit_json(run_dir, asset_id, {
        "mode": "closed",
        "asset_id": asset_id,
        "asset_name": asset_name,
        "funnel": _summarize_closed_funnel(snapshot),
        "trace": snapshot,
        "directory_paths": directory_paths,
        "confidence": confidence_rows,
        "has_llm_raw": has_llm_raw,
    })


def _write_llm_raw(run_dir: Path, asset_id: str, rows: list[dict]) -> None:
    """漏斗原始输出落盘：`llm_raw/<asset_id>.json`（closed 批次行）。

    asset_id 过 `_ASSET_FILENAME_RE` 白名单或 rows 为空 → 直接 return
    （非法 id 不落文件，宁缺勿险）；目录按资产懒建（同评测侧口径）。
    """
    if not rows or not _ASSET_FILENAME_RE.fullmatch(asset_id):
        return
    target = run_dir / "llm_raw"
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{asset_id}.json").write_text(
        json.dumps(rows, ensure_ascii=False), encoding="utf-8")


def reset_orphan_runs(output_root: str | Path) -> int:
    """进程重启后的生成 run 孤儿清理：meta=running 的 run 置 interrupted。

    数据层重构 Task 14（T7 停放项的低成本实现）：执行器是进程内线程池，
    本进程启动时不可能有存活的执行线程——generation_output_root 下
    status=="running" 的 run 一律是上一进程崩溃/被杀的残留。meta 置
    `interrupted`（终态；评测域同名词，eval 侧 TERMINAL 集含它）并写
    error 注明"进程重启前未完成"。坏 meta（缺/坏 JSON）跳过（read_meta
    容错），根不存在 → 0；返回复位 run 数。lifespan 启动时调用（在
    executor 构建后、服务就绪前）。
    """
    root = Path(output_root)
    try:
        entries = [entry for entry in root.iterdir() if entry.is_dir()]
    except OSError:
        return 0
    reset = 0
    for entry in entries:
        meta = read_meta(entry)
        if meta is None or meta.get("status") != "running":
            continue
        meta["status"] = "interrupted"
        meta["error"] = "进程重启前未完成（启动时自动置为 interrupted）"
        write_meta(entry, meta)
        logger.warning("生成 run 孤儿复位 interrupted：%s", entry.name)
        reset += 1
    return reset
