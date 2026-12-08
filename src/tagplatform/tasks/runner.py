"""生成任务管理器（横切执行器）：线程池调度与 run 提交。

数据层重构 Task 7 定稿：本模块仍是**纯任务管理器**——线程池封装
（TaskExecutor：submit_run/shutdown，workers=0 同步模式）与非生成类
孤儿清理（reset_orphan_tasks）。生成侧的完整执行序列住
`_execute_run`（四步序，见其 docstring）：任务表（tag_generation_task）
读写随旧任务链一并退役——run 的状态机唯一真相是 run 目录的 meta.json
（T2 协议），提交即传 run_dir + GenerationRunParams。

TaskExecutor 为线程池封装：workers=0 时不建池、submit_run 即同步执行
（Settings.generation_workers=0 的钉死语义，测试与单步调试用）；DB 只
出现在装配快照（TagLibraryRepository.load_snapshot）与终态入库
（GenerationImportRepository.import_run，实现自持 session_factory 开短
事务）两处——核心循环（逐资产 produce）零 session。llm/embedder 由
应用装配（create_app 构建后注入，沿用既有构造方式）。shutdown 供应用
退出时关池。reset_orphan_tasks 供 create_app 启动时清理进程重启留下的
在途孤儿（资产构建 running 与标签导入 processing）；生成任务侧的孤儿
清理随任务表退役（run 无 DB 状态，崩溃残留的 meta=running 目录由列表
扫描原样展示）。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from tagplatform.capabilities.storage.models import (
    AssetBuildTask,
    TagImportTask,
)
from tagplatform.capabilities.storage.repositories import (
    SqlGenerationImportRepository,
    SqlTagLibraryRepository,
)
from tagplatform.schemas.generation import OpenGenerationBatch
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.generation.assemble import (
    build_spec,
    load_assembly_context,
)
from tagplatform.services.generation.base import GenerationPolicy
from tagplatform.services.generation.closed.confidence import apply_confidence
from tagplatform.services.generation.filtering import (
    FilterContext,
    run_filter_chain,
)
from tagplatform.services.generation.open.mtg.prompt_samples import PromptSampleBatch
from tagplatform.services.generation.results import produced_tag_to_dict
from tagplatform.services.generation.trace import ProduceTrace
from tagplatform.services.runs.protocol import (
    AUDIT_DIRNAME,
    append_progress,
    read_meta,
    write_meta,
    write_results,
)
from tagplatform.settings import Settings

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
    - `policy`：定形后的生成策略（open 的合批/热梗开关已在编排层并进
      策略；None = 全默认）；
    - `generation_batch` / `web_memes_enabled`：请求原值留痕（随 meta
      溯源；执行只读 policy）。
    """

    dataset_root: str
    asset_ids: list[str]
    mode: str
    policy: GenerationPolicy | None = None
    generation_batch: OpenGenerationBatch | None = None
    web_memes_enabled: bool | None = None


class TaskExecutor:
    """生成 run 线程池执行器：线程内跑 `_execute_run` 四步序。

    workers=0 时不建池、submit_run 即同步执行（Settings.generation_workers=0
    的钉死语义，测试与单步调试用）；shutdown 供应用退出时关池（T9
    lifespan）。DB 两处：装配前库快照与终态后入库，均经仓储自持的
    session_factory 开短事务——核心循环零 session。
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
        self._pool = (None if workers <= 0 else
                      ThreadPoolExecutor(max_workers=workers,
                                         thread_name_prefix="generation"))

    def submit_run(self, run_dir: Path, params: GenerationRunParams) -> None:
        """提交 run 执行；workers=0 时同步执行（submit 返回即完成）。

        run 目录由编排层创建并写好 running 骨架 meta；本执行器只负责
        跑完四步序并把终态写回同一份 meta。
        """
        if self._pool is None:
            self._run(run_dir, params)
            return
        self._pool.submit(self._run, run_dir, params)

    def shutdown(self) -> None:
        """关闭线程池并等待在途任务结束（同步模式无池，空操作）。"""
        if self._pool is not None:
            self._pool.shutdown(wait=True)

    def _run(self, run_dir: Path, params: GenerationRunParams) -> None:
        """工作线程体：执行四步序；异常吞并记日志。

        run 自身的失败已由 _execute_run 落进 meta（failed + error），能
        外抛的只剩基础设施级意外（会话工厂故障等）——记日志留痕，不向
        线程池外传播；滞留 running 的极端情况由 meta 原样展示（无 DB
        孤儿位，重启不再复位）。
        """
        try:
            self._execute_run(Path(run_dir), params)
        except Exception:
            logger.exception("生成 run 线程执行异常 run_dir=%s", run_dir)

    # ---------------------------------------------------------------- 四步序

    def _execute_run(self, run_dir: Path, params: GenerationRunParams) -> None:
        """执行一个生成 run：装配 → 核心 → 落盘 → 入库（计划钉死四步）。

        1. **装配**（DB 之一）：`TagLibraryRepository.load_snapshot` 取库
           快照 + `DatasetReader` 数据集读器 + `load_assembly_context`
           （`library=快照`，R1）——库读取一次性发生在 run 起点；
        2. **核心**（零 DB）：逐资产 `build_spec`（`GenerationSpec.task_id`
           填 run_id——任务 id 概念退役，spec 身份即 run）→ `produce`
           （open 的 mtg 审计与 closed 的置信度报告都写 `run_dir/audit/`）
           → 过滤责任链（占位环节透传）→ progress.jsonl 追加一行 +
           llm_raw/<asset_id>.json（closed 漏斗原始输出，按资产分文件）；
        3. **落盘**：`write_results`（正典一次性原子写）+ meta 终态
           （succeeded/failed + 计数 + model/prompt 版本留痕）。资产级
           失败逐资产记录（progress 行 + meta 计数）不中断收敛，任一资产
           失败即 run failed（error 透出首个失败原因，产出照常落盘）；
        4. **入库**（DB 之二）：`GenerationImportRepository.import_run`
           把 results.json 写进 pre_asset_tag（删旧插新/审核分流/别名
           回写，一事务内提交）；失败只记 `meta.import_error`，**不改
           run 终态**（磁盘正典已落，入库可重放）。
        """
        meta = read_meta(run_dir) or {}
        run_id = str(meta.get("run_id") or run_dir.name)
        rows: list[dict] = []
        failed = 0
        first_error: str | None = None
        prompt_version: str | None = None
        try:
            # 步骤 1：装配（库快照 = 本 run 的唯一一次库读取）
            reader = DatasetReader(params.dataset_root)
            library = self._library_repo.load_snapshot()
            policy_json = (json.dumps(asdict(params.policy))
                           if params.policy is not None else "")
            context = load_assembly_context(params.mode, policy_json,
                                            library=library)
            prompt_version = context.producer.prompt_version
            prompt_samples = (
                PromptSampleBatch(self._prompt_sample_dir)
                if self._prompt_sample_dir and params.mode == "open" else None)

            # 步骤 2：核心循环（逐资产，零 DB）
            for asset_id in params.asset_ids:
                started = time.perf_counter()
                record: dict = {"asset_id": asset_id, "ok": True, "produced": 0,
                                "error": None}
                try:
                    asset_rows = self._produce_asset(
                        run_dir, run_id, asset_id, reader, context,
                        prompt_samples)
                    record["produced"] = len(asset_rows)
                    rows.extend(asset_rows)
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

        # 步骤 3：落盘（results 正典 + meta 终态）
        write_results(run_dir, rows)
        meta.update({
            "status": "failed" if first_error is not None else "succeeded",
            "done": len(params.asset_ids) - failed,
            "failed": failed,
            "error": first_error,
            "finished_at": _now_iso(),
        })
        if prompt_version is not None:
            meta["model_version"] = getattr(self._llm, "model", None)
            meta["prompt_version"] = prompt_version
        write_meta(run_dir, meta)
        try:
            # 步骤 4：入库（失败记 import_error，不改终态）
            summary = self._import_repo.import_run(run_dir, origin=params.mode)
        except Exception as exc:  # noqa: BLE001 —— 入库失败不推翻 run 终态
            meta = read_meta(run_dir) or meta
            meta["import_error"] = f"{type(exc).__name__}: {exc}"
            write_meta(run_dir, meta)
            logger.exception("生成 run %s 入库失败（正典已落盘，可重放）",
                             run_id)
        else:
            logger.info(
                "生成 run %s 入库汇总：产出 %d 行 → 新插 %d 条（自动通过 "
                "%d、挂载 %d）、撞既有行跳过 %d 条",
                run_id, len(rows), summary.inserted,
                summary.auto_approved, summary.mounted,
                summary.skipped_finalized)

    def _produce_asset(self, run_dir: Path, run_id: str, asset_id: str,
                       reader: DatasetReader, context,
                       prompt_samples) -> list[dict]:
        """单资产核心段：load → build_spec → produce → 过滤/置信度。

        返回该资产的 results.json 行（asset_id/asset_name 随行自描述）。
        侧产物落盘：progress 行由调用方追加；llm_raw/<asset_id>.json 与
        audit/ 报告在本段内落（closed 的置信度 MD、open 的 mtg 审计都进
        `run_dir/audit/`——T2 停靠项：不再落 output_root/generation/audit
        兜底目录）。trace 仅 closed 采集（open/websearch 忽略）。
        """
        content = reader.load(asset_id)
        spec = build_spec(context, content=content, task_id=run_id,
                          asset_id=asset_id, run_id=f"{run_id}:{asset_id}")
        spec.prompt_samples = prompt_samples
        trace = ProduceTrace()
        mode = context.producer.mode
        if mode == "open":
            tags = context.producer.produce(
                spec, self._llm, self._embedder,
                settings=self._settings, report_dir=run_dir / AUDIT_DIRNAME)
        else:
            tags = context.producer.produce(spec, self._llm, self._embedder,
                                            trace=trace)
        # 过滤责任链（合 main 的 filtering 能力）：两环节当前占位透传、
        # 不消费会话——核心循环零 session 的裁定经此传 None；未来环节
        # 需要 DB 时须先改装配步骤把所需数据快照进 FilterContext
        tags, _reports = run_filter_chain(
            tags,
            FilterContext(task_id=run_id, asset_id=asset_id,
                          mode=mode, content=content),
            None)
        # 置信度计算（closed-only）：Craw 覆写 + MD 报告落 run_dir/audit；
        # 环节内部全面降级（任何失败只 warning，不把 run 落 failed）
        if mode == "closed" and tags:
            apply_confidence(tags, spec, content.asset.title or asset_id,
                             None, self._llm,
                             report_dir=run_dir / AUDIT_DIRNAME)
        _write_llm_raw(run_dir, asset_id, trace.raw_rows())
        asset_name = content.asset.title or asset_id
        return [produced_tag_to_dict(tag, asset_id=asset_id,
                                     asset_name=asset_name) for tag in tags]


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


def reset_orphan_tasks(engine: Engine) -> int:
    """进程重启后的非生成类孤儿清理：资产构建与标签导入任务复位 failed。

    AssetBuildTask 的 running 行复位为 failed（error="进程重启中断"）；
    TagImportTask 的在途行（processing，其 "running" 等位状态）复位为
    failed——该表无 error 列，说明写 result_summary JSON，文案保留导入
    侧含用户恢复指引的既有文案（前端展示用，controller 裁定；与导入
    失败收尾同构）。收引擎、内部自建独立 session 一次事务提交（lifespan
    启动时调用），返回复位总数。生成任务侧孤儿清理随任务表退役（Task 7：
    run 状态在磁盘 meta，无 DB 在途行可复位）。
    """
    with Session(engine) as session:
        now = datetime.now(timezone.utc)
        builds = (
            session.query(AssetBuildTask)
            .filter(AssetBuildTask.status == "running")
            .all()
        )
        for task in builds:
            task.status = "failed"
            task.error = "进程重启中断"
            task.finished_at = now
        imports = (
            session.query(TagImportTask)
            .filter(TagImportTask.status == "processing")
            .all()
        )
        for task in imports:
            task.status = "failed"
            task.result_summary = json.dumps(
                {"error": "服务重启中断了导入，请重新上传文件"},
                ensure_ascii=False)
        session.commit()
        return len(builds) + len(imports)
