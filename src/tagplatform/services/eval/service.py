"""闭环评测干跑运行器（ClosedEvalService）：守护线程 + run 生命周期。

干跑运行器（Task 4）
====================

起跑校验（spec 钉死顺序）→ 起跑时 `load_assembly_context("closed",
library=...)` 装配**一次**（快照语义，四层重构 Task 5：库/策略/生产器/模板
常量在起跑时定格，随 _EvalJob 快照携带）→ daemon worker 持线程池逐片生成
→ 终态落盘。库快照来自起调用方显式传入的 `library` 形参（数据层重构
Task 10：编排层 library_from_xlsx 读磁盘 xlsx 桥接成 TagLibrary——评测链
零 DB，本服务不再回落 tag_catalog/tag_define；不传 → 「标签库未就绪」
校验失败）。每片走与正式生成**零漂移**的路径：`build_spec`（同一装配函数
对的纯内存第二级，起跑快照渲染 content 文本）→
`ClosedTagProducer.produce`（producer 本就不落库——落库是正式执行器的
职责），所以干跑全程对业务表只读（DB 零写入红线，且干跑循环零 DB 交互
——装配只在起跑发生一次），评测
产物只写 `settings.eval_output_root/<run_id>/`（七个固定文件外，管线
追踪起另有 llm_raw/{tt}.json 每片原始输出，管线追踪 Task 2）：起跑即写
meta.json 骨架（status=running——进程中断可被历史扫描标 interrupted）
与 live.json 空集、
每片完成锁内追加 progress.jsonl（增量落盘，中止/取消/崩溃不丢已完成片
；成功片行带 trace）并增量发布 live.json 部分行集（与 raw 同形——实时
进度明细；发布失败只记日志，见 _publish_live）、每片成功在池线程落
llm_raw/{tt}.json（LLM 原始输出，不持锁）、终态由 worker 主线程写
meta + raw_results（gt 向量并入；成功片行带 trace）+ 报告三件套
（report.json / report.md / metrics.csv，Task 5；组装/渲染/写在
report.py）并删除 live.json（raw 正典盖过 live，读侧回落 raw→live→404）。
场景级 run（scene-closed-eval）：gt 走四列嵌套表
（load_scene_gt_file），起跑校验「gt↔粒度搭配」与每片 GT 场景真实存在，
worker 逐片只对 GT 场景打标（build_spec 的 eval_scene_ids），终态落
schema 3 场景报告（scene_report.py，跳过影片级 breakdown）。角色级 run
（character-closed-eval）：gt 走角色四列嵌套表（load_character_gt_file）
，起跑校验「gt↔粒度搭配」与每片 GT 角色落在 producer 角色池
（characters[] 表序前 10 = _MAX_SCORING_CHARACTERS，越权拒绝），worker
不加 eval_character_ids 过滤（角色池恒名称+描述齐全前 10，GT 前 10 约束使成本
天然对齐），终态落 schema 3 角色报告（character_report.py，跳过影片级
breakdown）。

容错语义：每片共 1+RETRY_PER_MOVIE 次尝试（异常兜底记 error，单片失败
不断跑）；**完成序**连续 ABORT_CONSECUTIVE 次失败 → 中止余量（系统性
故障保险丝：网关整体挂掉时别把 131 部全烧完）；`cancel` 置事件后不再
提交新片（在途片跑完，已完成结果保留）。提交按 tt 序滑动补位（在途数
< concurrency 才提交下一部），停止判定发生在提交之前：停止后绝不再提
交，尚未提交的余量片从未进池；在途片照常跑完、结果照记；done<total
只在停止时仍存在未提交余量的场景下确定成立（测试以并发 1 钉死该场景；
并发高、片少时停止前可能已全部提交——如 C=4、N=6 全失败，第 5 连败落
地前 m5/m6 已填满腾出的窗口位，此时 done 可达 total）。一次性全量提交
连「停止后不再有片进池」都保不住：主线取消余量与池线程取任务存在竞态，
停止后仍会有片被取走执行。

历史扫描（Task 5）：`history()` 扫 `eval_output_root/*/meta.json` 出历史
行：meta.status=running 且不在进程内注册表 → interrupted（进程死亡在磁盘
上可辨认）；读侧对缺失/截断的 report.json 一律按「该 run 无报告」处理
，不抛异常（meta→raw→report 写序的非原子窗口）。

共享类型归属（四层重构 Task 10，Ruling 1）：MovieResult / RunState /
_EvalJob 与三个异常都定义在本模块（运行器是生产方）；`report.assemble_report`
以类型标注消费 MovieResult（report 侧 TYPE_CHECKING 引用，运行时零反向
依赖——依赖单向 service → report）。数据集读与选片在 dataset.py，报告
组装/渲染/落盘在 report.py。

分层红线：本模块不 import fastapi（设计文档 §9.4），不 import/call
persist_tags（落库走正式执行器，评测只读）；评测产物只写
`settings.eval_output_root`（报告层只读写文件，DB 零写入不变）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
from collections.abc import Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, fields, replace
from datetime import datetime, timezone
from pathlib import Path

from tagplatform.services.eval.closed_ranking import (
    DEFAULT_K_P,
    DEFAULT_KS,
    DEFAULT_N,
    DEFAULT_THETA_P,
    DEFAULT_THETA_R,
    DEFAULT_THETAS,
)
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.eval.character_report import (
    assemble_character_report,
    write_character_report,
)
from tagplatform.services.eval.dataset import (
    _gt_path,
    gt_scope,
    load_character_gt_file,
    load_gt_file,
    load_scene_gt_file,
    scan_character_datasets,
    scan_datasets,
    scan_scene_datasets,
    select_movies,
    usable_movies,
)
from tagplatform.services.eval.movie_breakdown import summarize_movies
from tagplatform.services.eval.report import (
    _dump_json,
    assemble_report,
    write_report,
)
from tagplatform.services.eval.scene_report import (
    MOUNT_KS,
    MOUNT_PRIMARY_K,
    MOUNT_PRIMARY_THETA,
    MOUNT_SCHEMA_VERSION,
    MOUNT_THETAS,
    assemble_scene_report,
    write_scene_report,
)
from tagplatform.services.generation.assemble import (
    AssemblyContext,
    build_spec,
    load_assembly_context,
)
from tagplatform.services.generation.closed.confidence import apply_confidence
from tagplatform.services.generation.closed.producer import (
    ClosedTagProducer,
    _scoring_scenes,
)
from tagplatform.services.generation.closed.run_config import (
    ClosedRunConfig,
    config_from_meta,
    meta_config,
    resolve_eval_config,
)
# 起跑越权校验的池宽单一事实源：producer 角色锚点池 = characters[] 表序
# 前该常量个（generation/closed/scorer.py）——GT 前 10 约束与 producer 池
# 不同源即静默漂移（校验放行的角色 producer 不打分，no_output 假跌指标）
from tagplatform.services.generation.closed.scorer import (
    _MAX_SCORING_CHARACTERS,
)
from tagplatform.services.generation.trace import ProduceTrace, StageUsageLLM
from tagplatform.services.tags.library import TagLibrary
from tagplatform.services.tags.library_xlsx import library_from_xlsx
from tagplatform.settings import Settings

__all__ = [
    "ABORT_CONSECUTIVE",
    "DEFAULT_CONCURRENCY",
    "RETRY_PER_MOVIE",
    "ClosedEvalService",
    "EvalValidationError",
    "MovieResult",
    "RunActiveError",
    "RunBusyError",
    "RunState",
]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- 干跑运行器（服务层）

# 单进程默认并发：与主模型网关的批处理并发（4）对齐，131 部全量评测不压垮网关
DEFAULT_CONCURRENCY = 4
# 每片重试次数（含首发共 1+2=3 次尝试）：单片偶发失败（超时/解析抖动）不断跑
RETRY_PER_MOVIE = 2
# 完成序连续失败达该数 → 中止余量：系统性故障保险丝（网关整体不可用时
# 别把整批烧完），单片失败远达不到该阈值
ABORT_CONSECUTIVE = 5
# llm_raw 文件名白名单（管线追踪 Task 2）：{tt}.json 以片 id 命名，tt 进
# 文件名前过正则——路径穿越/空串/怪字符/超长直接跳过 raw 文件（trace 照
# 常落行，宁缺勿险），绝不让数据集侧的片 id 把写盘带出 run 目录
_TT_FILENAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class RunBusyError(RuntimeError):
    """并发评测 run 已达上限 `eval_max_active_runs`（closed/open/websearch
    全形态合计）——超限起跑显式拒绝（409 detail 带 cap 与活跃 ids）。"""


class RunActiveError(RuntimeError):
    """run 仍活跃（worker 在跑或在终态落盘收尾），不可删除——先取消/等收尾。"""


class EvalValidationError(ValueError):
    """评测起跑校验失败：数据集不存在 / 选片越权或为空 / 库未就绪 / 库∩gt
    零交集 / 整库直选配置不可用（无可选标签、全局输出上限超过可选标签
    数、开启了置信度计算）。"""


@dataclass
class MovieResult:
    """单片干跑结果（评测的原子产出，报告组装的输入）。

    - `produced` 行按 (-sf, tag_id) 排序：`{tag_id, tag_name, sf,
      confidence, evidence_count}`——sf 是终分（relevance_score），
      confidence 是置信度环节的 Craw（起跑 confidence_enabled 时），
      未开启/算不出 → None（二值语义：要么 Craw 要么没有，不回落
      producer 的 Sevi 证据维读数——closed-run-config 2026-12）；
    - `ok=False` 时 `error` 记最后一次异常（含异常类型名），`produced`
      清空（半截产出不可信）；
    - `elapsed_ms` 覆盖该片的全部尝试（含重试）；
    - `trace`：produce 成功时末次成功 attempt 的 ProduceTrace 快照（漏斗
      踪迹，管线追踪 Task 2）；失败片 None——失败尝试的 sink 整体丢弃，
      半截追踪不落（None≠0「暂无」纪律）。带默认值：报告组装等既有
      构造点零改动。
    """

    tt: str
    title: str
    ok: bool
    error: str | None
    produced: list[dict]
    elapsed_ms: int
    trace: dict | None = None
    # 场景池口径留痕（闭环优化 2027-01）：producer `_scoring_scenes` 的
    # 口径标签——"gt"（场景级 run 的 GT 过滤）/"highlight"（高光场景）/
    # "all"（无 highlights 回退全场景）。读侧 meta.movies.scene_scope 按
    # 片留痕；失败片 None（无产出无可言口径）。带默认值：既有构造点零改动
    scene_scope: str | None = None


@dataclass
class RunState:
    """一次 run 的进度快照（`get` 返回副本，读方无锁安全）。

    finished_at：终态时刻（_worker 落终态时盖章，运行中 None）；磁盘侧
    meta.json 同名键由 _write_artifacts 终态写盘（老 run 无此键 → None）。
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
class _EvalJob:
    """一次 run 的不可变上下文（start 时快照，worker 线程消费）。

    `gt` 与 `tag_universe`（库∩gt，排序）随 job 持有：终态写
    raw_results 时并入 gt 向量；报告组装按 universe 限口径（后续任务）。
    库/模板版本在 start 时定格——run 中途换库/换模板不影响本 run 的
    口径记录（meta 记的是起跑时快照）。`context` 是起跑时
    `load_assembly_context` 的装配快照（Task 5）：干跑循环经它走
    build_spec（纯内存），run 中途改库行不影响本 run 产出。
    """

    run_id: str
    movies: list[str]
    # gt 表（评测粒度二形，scene-closed-eval）：content = {tt: {tag_id:
    # rel}}；scene = {tt: {scene_id: {tag_id: rel}}} 嵌套。scene 传**全
    # 数据集表**（裁决 2）：先验基线按全表标签均值排序（与内容级
    # report._prior_ranking 同款），选片过滤只影响 worker 逐片取数
    gt: dict[str, dict]
    tag_universe: list[str]
    concurrency: int
    started_at: str
    meta: dict
    # 数据集根起跑快照：worker 懒加载 content.json 一律用 job 根——
    # 运行中页面切 override 不影响在跑 run（spec 隔离红线）
    dataset_root: str
    # 装配快照（Task 5）：库/模板/策略/生产器起跑时定格，干跑循环
    # 只经它 build_spec，全程零 DB 装配
    context: AssemblyContext
    # per-run 起跑配置快照（closed-run-config 2026-12）：起跑一次解析的
    # resolved ClosedRunConfig——worker 的置信度二值分支读
    # config.confidence_enabled；meta.config 留痕同源（run 内恒定）
    config: ClosedRunConfig
    # 消融档位（2027-01）：None=全量（现行为）；frozenset 传 build_spec
    # 的 input_modalities（build_spec 内归一校验）；job 持有是快照语义
    # 的一部分——起跑后改档位不影响在跑 run
    modalities: frozenset[str] | None = None
    # 原地重试上下文（eval-retry 2026-12，spec §4.4）：None=正常起跑
    # （行为不变红线）；retry 入场携带种子/口径——worker 链四处带守卫的
    # 最小挂钩消费它（results 预置、total 取源值、live 行序、retries 回填）
    retry_ctx: "_RetryCtx | None" = None
    # 评测粒度（scene/character-closed-eval）："content"=影片级（现行为）
    # ；"scene"=场景级——worker 逐片按嵌套 gt 派生 eval_scene_ids（只对
    # GT 场景打标，评测过滤 Phase 2c），终态走 schema 3 场景报告；
    # "character"=角色级——worker 不过滤（producer 角色池恒表序前 10），
    # 终态走 schema 3 角色报告。尾部带默认新字段：既有构造点
    # （start/retry）零改动
    eval_scope: str = "content"


@dataclass(frozen=True)
class _RetryCtx:
    """原地重试的入场上下文（eval-retry 2026-12，spec §4.4）。

    - `seed_results`：ok 行回构的结转结果（worker results 预置——
      终态合并写盘由此天然正确）；
    - `total`：源 run 的 meta.total（`_write_artifacts` 的 total 口径，
      绝非重试集大小——否则 done>total 坏 banner）；
    - `live_order`：源 meta.movies.ids 序（closed 的 `_publish_live`
      直写 results 列表，本字段仅留口径一致性，closed 不消费）；
    - `scope`：本轮重试片集（终态回填 `meta.retries[-1]` 的
      n_recovered 归因）。
    """

    seed_results: tuple
    total: int
    live_order: tuple[str, ...]
    scope: frozenset


def _now_iso() -> str:
    """UTC ISO 时间戳（含微秒：历史按 started_at 排序需可分辨同秒 run）。"""
    return datetime.now(timezone.utc).isoformat()


def _produced_rows(tags: list) -> list[dict]:
    """ProducedTag 列表 → produced 行（Phase 3 八键，按 (-sf, tag_id) 排）。

    confidence 键 None 透传（置信度二值语义，closed-run-config 2026-12）：
    起跑 confidence_enabled=False（或算不出 Craw）时 worker 已把
    tag.confidence 置 None——评测行的置信度要么是 Craw 要么没有，绝不
    拿 producer 的 Sevi 证据维读数（float(...) or 0.0 的旧填法）凑数。
    sf 键保持 float(...) or 0.0：终分 None 视作 0 是排序口径，语义不同。

    Phase 3（场景/角色级多挂载实例）：行带 target_type/target_id
    （实例维度——同 tag_id 多实例各占一行）与 evidence（EvidenceCard
    展示所需四字段展开列表，url 可选）。同标签多实例不在此去重
    （拍板 6：明细层保留全实例，计分去重在 movie_breakdown._scoring
    按代表制进行）。旧行消费方按缺键回退 content 粒度。
    """
    rows = [
        {"tag_id": tag.tag_id or "", "tag_name": tag.tag_name,
         "sf": float(tag.relevance_score or 0.0),
         "confidence": tag.confidence,
         "evidence_count": len(tag.evidence or []),
         "target_type": tag.target_type or "content",
         "target_id": tag.target_id or "",
         "evidence": [
             {"scene_id": ev.scene_id, "start_ms": ev.start_ms,
              "end_ms": ev.end_ms, "description": ev.description,
              **({"url": ev.url} if ev.url else {})}
             for ev in (tag.evidence or [])
         ]}
        for tag in tags
    ]
    rows.sort(key=lambda row: (-row["sf"], row["tag_id"]))
    return rows


class ClosedEvalService:
    """闭环评测干跑运行器：起跑校验 → 线程池逐片生成 → 终态落盘。

    DB 零写入红线（spec §5/§9）：起跑时 `load_assembly_context("closed",
    library=...)` 装配一次（Task 5 快照语义；Task 10 起库经 start 的
    library 形参显式传入——编排层 library_from_xlsx 桥接，装配零 DB），
    `_run_movie` 只调 `build_spec`（起跑快照纯内存渲染）与
    `context.producer.produce`（producer 不落库——落库是正式
    执行器的事），干跑循环全程零 DB 交互；评测唯一的写盘位置是
    `settings.eval_output_root/<run_id>/`。与正式生成复用同一装配函数对
    与 producer，评测结果因此可直接对照生产口径。

    线程模型：`start` 起 daemon worker；worker 主线程持
    ThreadPoolExecutor 按 tt 序滑动提交 `_run_movie`（每片独立线程，
    经 job.context 走零 DB 干跑）并
    在完成序上收敛——每片完成即锁内更新注册表 + 追加 progress.jsonl；
    完成即锁内更新注册表 + 追加 progress.jsonl；完成序连续
    `ABORT_CONSECUTIVE` 次失败 → status=aborted（余量 future.cancel，
    在途片跑完）；`cancel` 置事件后不再提交（在途片照常跑完，已完成
    结果保留，status=cancelled）。终态（succeeded/cancelled/aborted，
    failed 为 worker 意外兜底）由 worker 主线程写 meta.json、
    raw_results.json 与报告三件套（assemble_report + write_report）；
    `history()` 扫磁盘出历史行（interrupted 推断见其 docstring）。
    注册表更新、cancel、progress 追加都在 `threading.Lock` 内。
    """

    def __init__(self, llm, embedder, settings: Settings) -> None:
        """旧 DB 会话工厂形参已随四层重构 Task 11 裁定删除（自池饿死改造
        时代起零消费者，仅赋值从不读取，删除为零行为变化）；Task 5 装配
        两级化后干跑循环零 DB，Task 10 起装配输入也零 DB——库经 start 的
        library 形参显式传入（见 remember_library 注释）。"""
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
        # 跨形态活跃计数探针（open-eval Task 4 起；eval-concurrent
        # 2026-12 互斥改合计口径）：对端评测服务（open/websearch）的活跃
        # run 无锁读（active_run_ids_lockless，tuple 契约）——app 装配层
        # 互挂（Task 6 终接）。默认 None = 零行为变化（单服务部署/测试
        # 零装配零探测）
        self.busy_probe = None
        # 数据集根页面级 override（POST /eval/closed/dataset-root 写入）：
        # 进程内生效，重启回落 settings 默认；起跑时经 effective_root 快照
        # （Task 10 起 start 的 dataset_root 形参是优先级更高的第三入口）
        self.dataset_root_override: str | None = None
        # 当前标签库（Task 10）：closed 起跑随 library 形参更新的库快照——
        # 评测链零 DB 后库只随起跑进入进程，movies 端点（badcase 视图）的
        # gt∩库相关集与 misses 名称回填按它算（datasets 列表的交集口径
        # 已随「gt 非必选与数据集交集退役」删除，本状态不再喂列表）
        self.current_library: TagLibrary | None = None

    @property
    def effective_root(self) -> str:
        """当前生效的数据集根：override 优先，回落 settings.dataset_root。"""
        return (self.dataset_root_override
                if self.dataset_root_override is not None
                else self.settings.dataset_root)

    def remember_library(self, library: TagLibrary) -> None:
        """记录「当前标签库」（进程内）：起跑传入的库快照。

        数据层重构 Task 10 口径：评测链零 DB，库只随起跑进入进程——
        movies 端点（badcase 视图）的 gt∩库相关集与 misses 名称回填不再
        读 tag_catalog/tag_define，改读本属性（未起跑 → None，按空库如实
        反映）。datasets 列表的交集口径已退役（不再读本属性）。
        """
        self.current_library = library

    # ---------------------------------------------------------------- 对外接口

    def start(self, dataset_id: str, movies: dict,
              concurrency: int = DEFAULT_CONCURRENCY, *,
              library: TagLibrary | None = None,
              gt_path: str | None = None,
              dataset_root: str | None = None,
              library_xlsx_path: str | None = None,
              library_xlsx_md5: str | None = None,
              config: ClosedRunConfig | None = None,
              input_modality: str = "plot_dialogue_frame",
              wait: bool = False) -> str:
        """起一次评测 run（校验 → 注册 → 骨架 → daemon worker）→ run_id。

        三路径输入（数据层重构 Task 10，编排层已完成输入校验后调用）：

        - `library`：起跑库快照（编排层 library_from_xlsx 读磁盘 xlsx 的
          桥接结果）——评测链零 DB 的库唯一来源，缺省 None → 「库未就绪」
          校验失败（不再回落 tag_catalog/tag_define）；
        - `library_xlsx_path` / `library_xlsx_md5`：库文件来源留痕（编排
          层起跑时顺带算好传入）——xlsx 库指纹随加载随机、跨 run 不可
          比对，事后归因「用的哪份库文件」只能靠这对字段；直接调用方
          缺省 None = meta.library 键不出现（保持旧形态）；
        - `gt_path`：显式 gt 文件路径（优先）；缺省按 root/gt/{dataset_id}
          .csv 推导（兼容口径：老调用只传 dataset id）；
        - `dataset_root`：起跑数据集根（请求级，优先于
          effective_root 的进程 override/settings——起跑快照进 job）。
        - `input_modality`（消融档位，2027-01）：三个合法值
          "plot"（剧情——滤台词行+关台词情绪回推）/ "plot_dialogue"
          （剧情+台词——两栏契约）/ "plot_dialogue_frame"（全量=现
          行为，缺省）。非法值 EvalValidationError（不占活跃集合）；
          档位随 job 进 build_spec 的 input_modalities，meta 留痕
          `input_modality` 键，无帧档 meta.prompt.version 落 3（模板
          v3——版本号按档位算，producer 类属性不动）。

        自定义 θ/K 档位退役（报告重设计 2026-12-01）：档位全局固定
        （closed_ranking 常量三档），meta 落固定值供展示、worker 装配
        报告走常量——用户 spec「启动阈值：档位只设置三档」。

        per-run 起跑配置（closed-run-config 2026-12）：`config` 为起跑
        一次解析的 resolved `ClosedRunConfig` 快照（编排层经
        `resolve_eval_config` 从请求 partial 解析；键集契约见
        run_config 模块 docstring）。缺省 None → `resolve_eval_config(
        self.settings, None)`（全回落 + confidence_enabled=False——D1
        评测置信度默认关）。config.max_tags 经 policy_json 注入装配
        （policy.max_tags 是 producer 的消费点），resolved 快照经
        `context.closed_config` 随 build_spec 进 spec（producer/confidence
        统一收口读点），meta.config 全量留痕生效值。打标策略恒多腿打分
        （direct 整库直选已于 2026-12-29 退役移除起跑入口）。

        校验序（spec 钉死）：数据集/gt 可读（gt 形制按首行判别
        `gt_scope` 分派：scene/character 四列先校验「gt↔粒度搭配」再读
        嵌套表；scene run 专属——库∩gt 只认 scene 粒度标签、每部选中影片
        至少一个 GT 场景存在于该片 content.json，越权 scene_id 全集一并
        拒绝；character run 专属——库∩gt 只认 character 粒度标签、每部
        选中影片至少一个 GT 角色落在该片 producer 角色池（characters[]
        名称+描述齐全的前 10），越权 character_id 全集一并拒绝）→
        影片集（select_movies，custom 越权/未知模式在此报错）→ 并发 ≥1 →
        库就绪 → 库∩gt 非空 →
        Busy/上限（仍在校验段最后一位：自有活跃集合 + 对端评测服务 probe
        的活跃计数合计）。校验失败抛 `EvalValidationError`（不占活跃
        集合）；合计达 `eval_max_active_runs` 抛 `RunBusyError`。
        `wait=True` 供测试同步等完（join worker 线程后返回）。
        """
        root = dataset_root if dataset_root else self.effective_root
        if library is None:
            # 评测链零 DB（Task 10）：库必须显式传入——编排层总是传
            # library_from_xlsx 的桥接结果，直接调用方漏传按库未就绪报错
            raise EvalValidationError("标签库未就绪，无法启动闭环评测")
        # gt：显式路径优先；缺省按 dataset id 走扫描校验（兼容口径——
        # 未知/畸形 dataset 的报错文案与既往一致），再统一按文件读表。
        # 数据集 id 存在性按形制分派扫描（scene/character-closed-eval：
        # 三列闭环与四列场景/角色 gt 表头互斥，scan_datasets /
        # scan_scene_datasets / scan_character_datasets 互不可见——三扫描
        # 都查不到才报「数据集不存在」，报错文案不变）
        if gt_path is None:
            if (next((i for i in scan_datasets(root)
                      if i.id == dataset_id), None) is None
                    and next((i for i in scan_scene_datasets(root)
                              if i.id == dataset_id), None) is None
                    and next((i for i in scan_character_datasets(root)
                              if i.id == dataset_id), None) is None):
                raise EvalValidationError(
                    f"评测数据集不存在或不可解析：{dataset_id!r}（{root}）")
            gt_file = _gt_path(root, dataset_id)
        else:
            gt_file = gt_path
        # per-run 配置先解析（scene-closed-eval）：gt 形制与粒度的搭配
        # 校验读 config.target_scopes，须在形制分派前定格；解析是纯读
        # settings 的快照（不可能失败），前移不改变既有校验序的判定结果
        if config is None:
            config = resolve_eval_config(self.settings, None)
        # 片间/片内并发互斥（闭环优化 2027-01）：片间并发 >1 时片内并发
        # 强制 1——两维并发叠加会把在途 LLM 需求放大 concurrency ×
        # inner_concurrency 倍，预算（llm_max_inflight）与实测耗时双双
        # 失真；互斥后总在途仍由片间并发控制。片间 =1 时片内并发照常
        # 生效（单片慢、锚点级并行正是片内并发的用武之地）。在 job
        # 构造前覆写 config：meta_config 自动留痕生效值（免另写 meta 键），
        # producer 串行门（inner_concurrency ≤1）与 scorer/confidence
        # 批级并行消费同一 config，一处覆写全链生效
        if concurrency > 1 and config.inner_concurrency > 1:
            config = replace(config, inner_concurrency=1)
        # gt 形制判别（Task 2 gt_scope）：按首行分派读入口与校验分支——
        # scene 四列走嵌套表 + 场景级搭配规则；character 四列走嵌套表 +
        # 角色级搭配规则；content 三列走现行为
        scope = gt_scope(gt_file)
        if scope == "scene":
            # 搭配规则（spec §4.2）：scene GT 必须且只能配 scene 粒度
            # ——粒度漏配/配错在起跑即拒，不产出「场景 GT 配影片级打标」
            # 的口径错位报告
            if config.target_scopes != ("scene",):
                received = (list(config.target_scopes)
                            if config.target_scopes else "全三级")
                raise EvalValidationError(
                    "gt 与粒度搭配不当：scene gt 只能配 "
                    f"target_scopes=[\"scene\"]（收到 {received}）")
            try:
                gt = load_scene_gt_file(gt_file)
            except ValueError as exc:
                raise EvalValidationError(str(exc)) from None
        elif scope == "character":
            # 搭配规则（character-closed-eval，同场景款）：character GT
            # 必须且只能配 character 粒度——漏配/配错起跑即拒
            if config.target_scopes != ("character",):
                received = (list(config.target_scopes)
                            if config.target_scopes else "全三级")
                raise EvalValidationError(
                    "gt 与粒度搭配不当：character gt 只能配 "
                    f"target_scopes=[\"character\"]（收到 {received}）")
            try:
                gt = load_character_gt_file(gt_file)
            except ValueError as exc:
                raise EvalValidationError(str(exc)) from None
        else:
            # 反向搭配（spec §4.2）：场景/角色粒度必须配各自形制的 GT。
            # 形制未知（None）不在此拦——畸形 gt 的读表报错更准确（现行为）
            if scope == "content" and config.target_scopes == ("scene",):
                raise EvalValidationError(
                    "gt 与粒度搭配不当：target_scopes=[\"scene\"] 必须配"
                    f" scene gt（{gt_file} 是 content 形制）")
            if scope == "content" and config.target_scopes == ("character",):
                raise EvalValidationError(
                    "gt 与粒度搭配不当：target_scopes=[\"character\"] 必须"
                    f"配 character gt（{gt_file} 是 content 形制）")
            try:
                gt = load_gt_file(gt_file)
            except ValueError as exc:
                raise EvalValidationError(str(exc)) from None
        try:
            selected = select_movies(usable_movies(root, gt),
                                     (movies or {}).get("mode"),
                                     (movies or {}).get("ids"))
        except ValueError as exc:
            raise EvalValidationError(str(exc)) from None
        if not selected:
            raise EvalValidationError("评测影片集为空：选片结果 0 部")
        if concurrency < 1:
            raise EvalValidationError(f"concurrency 必须 ≥ 1（收到 {concurrency}）")
        # 消融档位校验（2027-01）：三值之外的档位在起跑即拒（不占
        # 活跃集合），转 build_spec 的 frozenset 在 _run_movie 装配
        if input_modality not in ("plot", "plot_dialogue",
                                   "plot_dialogue_frame"):
            raise EvalValidationError(
                f"input_modality 必须是 plot / plot_dialogue / "
                f"plot_dialogue_frame 之一（收到 {input_modality!r}）")
        _MODALITY_SET = {"plot": frozenset({"plot"}),
                         "plot_dialogue": frozenset({"plot", "dialogue"}),
                         "plot_dialogue_frame": None}
        modalities = _MODALITY_SET[input_modality]
        # 装配一次（Task 5 快照语义 + Task 10 零 DB）：库/策略/生产器/模板
        # 常量在起跑时定格——干跑循环只走 build_spec（纯内存），run 中途
        # 改库行/换模板不影响本 run 产出（Review Focus #4 的结构保证）。
        # per-run 配置（closed-run-config 2026-12）：起跑一次解析定格
        # （已在 gt 形制分派前解析——搭配校验读 target_scopes），
        # max_tags 经 policy_json 注入（producer 消费 policy.max_tags）、
        # resolved 快照挂 context.closed_config 随 build_spec 透传进 spec
        context = load_assembly_context(
            "closed", library=library,
            policy_json=json.dumps({"max_tags": config.max_tags}))
        context.closed_config = config
        if context.library is None:
            raise EvalValidationError("标签库未就绪，无法启动闭环评测")
        library = context.library
        # 评测粒度三形的 gt 标签抽取与交集口径（scene/character-closed-eval）：
        # 嵌套表（scene/character 四列）下 tags.values() 是挂载实例 dict，
        # 标签须再下一层取；universe 只收库内对应粒度标签（scope_of_tag
        # 沿父目录继承）——gt 标签若只与 content 粒度标签相交，挂载报告
        # 将全部 invalid（GT 向量 ∩ universe 为空），起跑即拒
        eval_scope = {"scene": "scene", "character": "character"}.get(
            scope, "content")
        gt_tags = ({tag for mounts in gt.values()
                    for tags in mounts.values() for tag in tags}
                   if eval_scope in ("scene", "character")
                   else {tag for tags in gt.values() for tag in tags})
        library_ids = {tag.tag_id for tag in library.tags()}
        if eval_scope == "scene":
            universe_ids = {tag_id for tag_id in library_ids
                            if library.scope_of_tag(tag_id) == "scene"}
            if not gt_tags & universe_ids:
                raise EvalValidationError(
                    f"标签库与 gt 零交集（scene 口径：gt {len(gt_tags)} "
                    f"标签 ∩ 库 scene 粒度 {len(universe_ids)} 标签）——"
                    "先换库或换数据集，绝不产出全 0 指标的假报告")
        elif eval_scope == "character":
            universe_ids = {tag_id for tag_id in library_ids
                            if library.scope_of_tag(tag_id) == "character"}
            if not gt_tags & universe_ids:
                raise EvalValidationError(
                    f"标签库与 gt 零交集（character 口径：gt {len(gt_tags)} "
                    f"标签 ∩ 库 character 粒度 {len(universe_ids)} 标签）——"
                    "先换库或换数据集，绝不产出全 0 指标的假报告")
        else:
            universe_ids = library_ids
            if not gt_tags & universe_ids:
                raise EvalValidationError(
                    f"标签库与 gt 零交集（gt {len(gt_tags)} 标签 ∩ 库 "
                    f"{len(library_ids)} 标签）——先换库或换数据集，绝不产出"
                    "全 0 指标的假报告")
        # 整库直选起跑校验（2026-12-20）已随 2026-12-29 退役删除——
        # direct 不再可起跑（词表外 422）。
        if eval_scope == "scene":
            # 每部选中影片至少一个 GT 场景真实存在于该片 content.json
            # （scene-closed-eval 早失败纪律：越权 scene_id 不静默缩圈，
            # 与 select_movies custom 越权同款）——越权 (movieId, sceneId)
            # 全集与零可用场景的片名一并进报错明细
            reader = DatasetReader(root)
            unknown_pairs: list[str] = []
            empty_movies: list[str] = []
            for tt in selected:
                try:
                    content = reader.load(tt)
                except Exception as exc:  # noqa: BLE001 —— 校验段早失败
                    raise EvalValidationError(
                        f"影片内容不可读：{tt}"
                        f"（{type(exc).__name__}: {exc}）") from None
                known = {s.scene_id for s in content.content.scenes}
                gt_scenes = gt.get(tt, {})
                unknown_pairs.extend(
                    f"{tt}/{scene_id}" for scene_id in gt_scenes
                    if scene_id not in known)
                if not set(gt_scenes) & known:
                    empty_movies.append(tt)
            if unknown_pairs or empty_movies:
                detail = []
                if unknown_pairs:
                    detail.append("越权 scene_id："
                                  + ", ".join(sorted(unknown_pairs)))
                if empty_movies:
                    detail.append("无可用 GT 场景的影片："
                                  + ", ".join(sorted(empty_movies)))
                raise EvalValidationError(
                    "scene gt 与 content.json 场景对不上（早失败不静默"
                    "缩圈）——" + "；".join(detail))
        if eval_scope == "character":
            # GT 角色必须落在该片 producer 角色池内：名称+描述齐全取
            # 前 _MAX_SCORING_CHARACTERS 个（producer `_scoring_
            # character_pool` 口径，闭环优化 2027-01——池外角色结构性
            # 无产出，标了会把打标质量测成角色选择质量，no_output 拉低
            # 指标，spec §3.1 拍板 2026-12-20 分歧点 3）——早失败纪律
            # 同场景款（越权不静默缩圈），越权 (movieId, characterId)
            # 全集与无可用 GT 角色的片名一并进报错明细
            reader = DatasetReader(root)
            unknown_pairs: list[str] = []
            empty_movies: list[str] = []
            for tt in selected:
                try:
                    content = reader.load(tt)
                except Exception as exc:  # noqa: BLE001 —— 校验段早失败
                    raise EvalValidationError(
                        f"影片内容不可读：{tt}"
                        f"（{type(exc).__name__}: {exc}）") from None
                pool = [c for c in (content.content.characters or [])
                        if (c.name or "").strip()
                        and (c.description or "").strip()][
                    :_MAX_SCORING_CHARACTERS]
                known = {c.character_id for c in pool}
                gt_characters = gt.get(tt, {})
                unknown_pairs.extend(
                    f"{tt}/{character_id}"
                    for character_id in gt_characters
                    if character_id not in known)
                if not set(gt_characters) & known:
                    empty_movies.append(tt)
            if unknown_pairs or empty_movies:
                detail = []
                if unknown_pairs:
                    detail.append("越权 character_id（角色超出名称+描述齐全的前 10）："
                                  + ", ".join(sorted(unknown_pairs)))
                if empty_movies:
                    detail.append("无可用 GT 角色的影片："
                                  + ", ".join(sorted(empty_movies)))
                raise EvalValidationError(
                    "character gt 与 content.json 角色对不上（早失败不静默"
                    "缩圈）——" + "；".join(detail))

        # run 上下文快照（口径起跑时定格；纯读，失败前置到校验段）
        n_rows = (sum(len(tags) for mounts in gt.values()
                      for tags in mounts.values())
                  if eval_scope in ("scene", "character")
                  else sum(len(row) for row in gt.values()))
        try:
            with open(gt_file, "rb") as f:
                gt_sha8 = hashlib.sha256(f.read()).hexdigest()[:8]
        except OSError:
            gt_sha8 = ""
        # meta 口径沿用 DB 版本机制时代的整数语义（既有契约 version=1）：
        # 单一来源仍是 producer 协议声明（字符串留痕口径），消费方转 int。
        # producer 单臂口径恒以 producer.prompt_version 单一事实源为准，
        # 无帧档不再是独立模板版本——v5 腿自带档位裁剪（relevance 材料
        # 按 input_modalities 滤台词、visual 按权重与档位缺席）；不落
        # producer 类属性之外的档位分支（全量档版本随契约演进）。直选
        # 版本分支已随 2026-12-29 退役删除——恒整数版本号。
        prompt_version = int(context.producer.prompt_version)

        # cap 准入 + 注册（同一锁内原子完成：并发 start 的合计判定不撕裂）。
        # 全形态合计（eval-concurrent 2026-12）：自有活跃数 + 对端 probe 的
        # 活跃计数 ≥ eval_max_active_runs 即拒——单活跃限制与三方互斥合并
        # 为这一条。probe 是对端的无锁读（active_run_ids_lockless）——本锁
        # 内若再取对端锁，两服务互挂探针时即经典锁序倒置死锁（A 持 A 锁探
        # B、B 持 B 锁探 A 互相等）；无锁读单个 Python 属性是原子的，死锁
        # 不可能。良性竞态窗口：对端可能恰在本探测通过与对端自身注册之间
        # 放行（合计偏小、最坏超卖一两个 run），窗口为各自锁内注册前几条
        # 语句的微秒级，LLM 在途预算（llm_max_inflight）兜底——接受（与
        # OpenEvalService 模块 docstring「跨服务合计」同款说明）。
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
        # run 实际启动后才更新「当前标签库」（校验失败/忙时不覆盖——
        # gt∩库相关集/misses 名称回填的口径源随最近一次成功起跑走）
        self.remember_library(library)

        lib_meta = {"version": library.version,
                    "n_dirs": len(library.dirs()),
                    "n_tags": len(library.tags())}
        if library_xlsx_path:
            lib_meta["xlsx_path"] = library_xlsx_path
        if library_xlsx_md5:
            lib_meta["xlsx_md5"] = library_xlsx_md5
        dataset_meta = {"id": dataset_id, "gt_path": gt_file,
                        "gt_sha8": gt_sha8, "n_rows": n_rows,
                        # 起跑快照根（scene-closed-eval 裁决 1）：场景明细
                        # 端点靠它现读 content.json；content run 一并写入
                        # （无害，口径自描述）
                        "root": root}
        if eval_scope == "scene":
            # 场景口径快照（gt 全表——非选片子集）：影片数/场景数随
            # n_rows 一并落 meta，跨 run 比对样本规模可辨
            dataset_meta["n_movies"] = len(gt)
            dataset_meta["n_scenes"] = sum(
                len(scenes) for scenes in gt.values())
        elif eval_scope == "character":
            # 角色口径快照（gt 全表——非选片子集）：影片数/角色数随
            # n_rows 一并落 meta，跨 run 比对样本规模可辨
            dataset_meta["n_movies"] = len(gt)
            dataset_meta["n_characters"] = sum(
                len(characters) for characters in gt.values())
        meta = {
            "run_id": run_id,
            "dataset": dataset_meta,
            # 评测粒度留痕（scene/character-closed-eval）：content/scene/
            # character——读侧与挂载明细端点按它分派；schema 2 content
            # run 亦写（无害）
            "evaluation_scope": eval_scope,
            # 守卫包（eval-retry 2026-12，spec §4.1）：dataset_root 与
            # tag_universe 起跑留痕——retry 入场重建口径的守卫基线
            "dataset_root": root,
            "tag_universe": sorted(universe_ids & gt_tags),
            "library": lib_meta,
            "prompt": {"mode": "closed", "version": prompt_version},
            # 消融档位留痕（2027-01）：null 语义=全量（老 run 无此键 →
            # meta.get 兜底 None，前端展示「暂无」）；无帧档已体现在
            # prompt.version=4
            "input_modality": input_modality,
            "llm_model": getattr(self._llm, "model", ""),
            "embedding_model": getattr(self._embedder, "name", ""),
            # 在途 LLM 预算留痕（eval-concurrent 2026-12，spec §4.1）：起跑
            # 快照——多 run 并行时排队变慢的归因口径（「当时预算」可辨）
            "llm_max_inflight": self.settings.llm_max_inflight,
            # v10 召回策略留痕（spec 裁决 12：A/B 两臂事后可辨；其余
            # 设置走 .env，git 即版本，不入 meta）。closed-run-config
            # 2026-12 起换源 config.recall_mode（per-run 可配；缺省起跑
            # = settings 现值，双写键保留旧读侧兼容）
            "closed_recall_mode": config.recall_mode,
            # v11 帧预算留痕（同 recall_mode 口径：改 run 输入的旋钮，
            # 跨 run 可比性需可辨——spec
            # docs/superpowers/specs/2026-12-12-closed-empty-retry-frame-budget-design.md
            # ；换源 config.frame_budget，双写键保留）
            "closed_frame_budget": config.frame_budget,
            # per-run 配置生效值全集（D4）：三分组（recall/ranking/
            # confidence）含不可配项的生效值——请求覆盖 + 回落值都在，
            # 事后归因不翻部署记录
            "config": meta_config(config),
            "movies": {"mode": (movies or {}).get("mode"),
                       "ids": list(selected)},
            # 档位全局固定（报告重设计 2026-12-01）：meta 只作展示留痕，
            # worker 装配报告/读侧校验一律走常量——粒度三形各记各的网格
            # （content θ×K 与挂载 θ×K 不同，按 evaluation_scope 取）
            "thetas": list(MOUNT_THETAS
                           if eval_scope in ("scene", "character")
                           else DEFAULT_THETAS),
            "ks": list(MOUNT_KS if eval_scope in ("scene", "character")
                       else DEFAULT_KS),
            "concurrency": concurrency,
        }
        job = _EvalJob(run_id=run_id, movies=list(selected), gt=gt,
                       tag_universe=sorted(universe_ids & gt_tags),
                       concurrency=concurrency, started_at=started_at,
                       meta=meta, dataset_root=root, context=context,
                       config=config, modalities=modalities,
                       eval_scope=eval_scope)

        # run 目录骨架：meta 先行落盘 status=running（进程中断后可被历史
        # 扫描识别为 interrupted，不留无名目录）；live.json 起跑写空集——
        # 读侧 t=0 起统一口径（运行中明细 200 rows==[]，不 404）
        run_dir = Path(self.settings.eval_output_root) / run_id
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
            _dump_json(run_dir / "meta.json",
                       {**meta, "status": "running", "done": 0,
                        "total": len(selected), "failed": 0,
                        "started_at": started_at, "finished_at": None})
            _dump_json(run_dir / "live.json", [])
            thread = threading.Thread(target=self._worker, args=(job,),
                                      name=f"closed-eval-{run_id}", daemon=True)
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

    def retry(self, run_id: str, *, wait: bool = False) -> RunState:
        """失败用例原地重试（eval-retry 2026-12，spec §4.3-§4.6）。

        失败片（ok=False）与未跑余量片重跑、成功片结转、原 run 原地
        续写（D1=B）。校验序两段式：锁外重活（路径守卫 → meta 可读 →
        守卫 → 行集 → 重试集），锁内终判 + cap + 翻转（原子防双开；
        注册表无而 meta.status=running = 崩溃残留，放行）。锁外守卫含
        评分臂守卫（Phase 5，2026-12-16）：legacy meta（scorer 组缺失
        或臂值非 "v5"）显式拒；及 prompt 版本守卫（材料渲染方案终审
        2026-12-31）：meta.prompt.version 与当前 producer 口径不一致或
        缺 version 一律拒——两者均早于任何归档/翻转/meta 改写。入场动作：
        归档旧正典（retries/attempt-N——审计留痕 + 读侧文件门控自动切
        live）→ meta 覆写（status=running + retries 条目；崩溃可被历史
        扫描标 interrupted 的既有恢复语义接住）→ live 播种 ok 行 →
        worker 带 retry_ctx 种子重跑（终态合并写盘）。守卫失败不占
        活跃集合（与 start 同精神）；`wait=True` 供测试同步。
        """
        root = Path(self.settings.eval_output_root).resolve()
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

        # ---- 锁外：守卫段（spec §4.2）----
        # 场景级/角色级 run 显式拒（修复波 M-4 + character-closed-eval
        # 同款镜像）：守卫段最前、早于指纹校验与任何归档/meta 改写（守卫
        # 失败不占活跃集合纪律同 start）。retry 编排按内容级形制装配——
        # load_gt_file 对四列场景/角色文件会先撞「原评测 gt 不可读」的
        # 误导文案（gt 本身可读，是重试链路不支持挂载级 universe 重建：
        # 嵌套 gt 全表重载 + 粒度 tag_universe/行集口径都未接）
        if meta.get("evaluation_scope") == "scene":
            raise EvalValidationError("场景级 run 暂不支持原地重试")
        if meta.get("evaluation_scope") == "character":
            raise EvalValidationError("角色级 run 暂不支持原地重试")
        # 整库直选 2026-12-29 退役：producer 分支已删，放行重试会按多腿
        # 打分跑出混合口径结果——守卫与场景/角色同区、早于指纹校验与任何
        # 归档/meta 改写
        config_meta = meta.get("config")
        if (config_meta.get("strategy") if isinstance(config_meta, dict)
                else None) == "direct":
            raise EvalValidationError("整库直选 run 已退役，不支持原地重试")
        lib_meta = meta.get("library") or {}
        xlsx_path = lib_meta.get("xlsx_path")
        xlsx_md5 = lib_meta.get("xlsx_md5")
        missing = [key for key in
                   ("dataset_root", "tag_universe", "config",
                    "input_modality", "concurrency")
                   if not meta.get(key)]
        if not xlsx_path or not xlsx_md5 or missing:
            raise EvalValidationError(
                "该 run 无起跑指纹（早于重试特性），无法安全重试——"
                "请重跑全量评测")
        # 评分臂守卫（Phase 5，2026-12-16）：legacy 臂产物（scorer 组缺失
        # = 旧三组 meta，或缺省 "legacy"）原地重试显式拒——位置在锁外
        # 守卫段（xlsx 指纹之前），早于锁内翻转与归档：拒绝时 retries/
        # 目录不存在、meta.json 未被改写（Review Focus 1——legacy run
        # 不留半归档残留）
        scorer_group = (meta.get("config") or {}).get("scorer") or {}
        if scorer_group.get("scorer", "legacy") != "v5":
            raise EvalValidationError(
                "该 run 是已退役的 legacy 评分臂产物，原地重试不再支持——"
                "请以 v5 臂重跑全量评测")
        # prompt 版本守卫（材料渲染方案终审 Fix，2026-12-31）：meta.prompt.
        # version 与当前 producer 口径（ClosedTagProducer.prompt_version
        # 单一事实源）不一致 → 拒——原地重试按当前版本重跑重试片、成功片
        # 结转旧版产物，混版打分污染 A/B。meta 缺 prompt.version 的旧 run
        # （起跑于版本留痕之前）一律拒绝（与「锁外拒绝 legacy」守卫同
        # 精神，不做缺省放行）。位置在评分臂守卫旁（锁外守卫段、xlsx
        # 指纹之前），早于锁内翻转与归档：拒绝时不留半归档残留。
        prompt_meta = meta.get("prompt")
        meta_version = (prompt_meta.get("version")
                        if isinstance(prompt_meta, dict) else None)
        current_version = int(ClosedTagProducer.prompt_version)
        if meta_version != current_version:
            shown = (f"v{meta_version}" if meta_version is not None
                     else "无版本留痕")
            raise EvalValidationError(
                "run 起跑于版本留痕之前或 prompt 版本不一致"
                f"（meta {shown} vs 当前 v{current_version}），拒绝原地"
                "重试——请以当前 prompt 版本重跑全量评测")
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
        # gt 指纹守卫 + 全表重载（终审 Fix 1）：行集反演漏掉未跑片的 gt
        # （余量片救回后空 gt → invalid 静默缩水、先验基线口径漂移）——
        # meta 的 dataset.gt_path/gt_sha8 守卫后重载全表；sha8 守卫接棒
        # 行集反演「对 gt 事后变更免疫」的性质，不给混源开口子
        dataset_meta = meta.get("dataset") or {}
        gt_file = dataset_meta.get("gt_path")
        gt_sha8 = dataset_meta.get("gt_sha8")
        if not gt_file or not gt_sha8:
            raise EvalValidationError(
                "该 run 无起跑指纹（早于重试特性），无法安全重试——"
                "请重跑全量评测")
        try:
            gt_bytes = Path(gt_file).read_bytes()
        except OSError:
            raise EvalValidationError(
                f"gt 文件已变更或缺失（{gt_file}，指纹不符）——"
                "恢复原数据集或重跑全量评测") from None
        if hashlib.sha256(gt_bytes).hexdigest()[:8] != gt_sha8:
            raise EvalValidationError(
                f"gt 文件已变更或缺失（{gt_file}，指纹不符）——"
                "恢复原数据集或重跑全量评测")
        try:
            gt_table = load_gt_file(gt_file)
        except ValueError as exc:
            raise EvalValidationError(f"原评测 gt 不可读：{exc}") from None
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

        # ---- 锁外：行集读取（raw → live 回落，_movies_read 同款容错）----
        rows = None
        for name in ("raw_results.json", "live.json"):
            try:
                candidate = json.loads((source / name).read_text(
                    encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(candidate, list) and all(
                    isinstance(r, dict) and "tt" in r for r in candidate):
                rows = candidate
                break
        if rows is None:
            raise EvalValidationError(
                f"该 run 无单片明细（未完成或产物缺失）：{run_id!r}")
        ok_rows = [r for r in rows if r.get("ok")]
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
            # 终判含活跃集成员资格（终审 Fix 3，镜像 delete 先例）：
            # status 已终态但 worker 仍在终态写盘的窄窗口（落盘在 status
            # 翻转之后、活跃移除之前）——此刻 retry 放行会双 worker 交错
            # 写盘、活跃集重复追加后被老 worker 整体滤除（cap 不变量破）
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
        for name in ("raw_results.json", "breakdown.json", "report.json",
                     "report.md", "metrics.csv"):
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

        # job 重建（守卫后的库重载 + config 反解 + 模态三值映射）
        library = library_from_xlsx(xlsx_bytes)
        config = config_from_meta(new_meta["config"])
        context = load_assembly_context(
            "closed", library=library,
            policy_json=json.dumps({"max_tags": config.max_tags}))
        context.closed_config = config
        _RETRY_MODALITIES = {"plot": frozenset({"plot"}),
                             "plot_dialogue": frozenset({"plot", "dialogue"}),
                             "plot_dialogue_frame": None}
        seeds = tuple(self._result_from_row(r) for r in ok_rows)
        job = _EvalJob(
            run_id=run_id, movies=scope,
            gt=gt_table,
            tag_universe=list(new_meta["tag_universe"]),
            concurrency=meta["concurrency"], started_at=meta["started_at"],
            meta=new_meta, dataset_root=dataset_root, context=context,
            config=config, modalities=_RETRY_MODALITIES[meta["input_modality"]],
            retry_ctx=_RetryCtx(
                seed_results=seeds, total=meta["total"],
                live_order=tuple(movie_ids), scope=frozenset(scope)))
        # live 播种（镜像「起跑写空集」纪律）：读侧回落源切到 live
        self._publish_live(job, list(seeds))
        thread = threading.Thread(
            target=self._worker, args=(job,),
            name=f"closed-eval-retry-{run_id}", daemon=True)
        thread.start()
        if wait:
            thread.join()
        # run 实际重启后才更新「当前标签库」（镜像 start 口径）
        self.remember_library(library)
        return replace(self._runs[run_id])

    @staticmethod
    def _result_from_row(row: dict) -> MovieResult:
        """raw/live 行回构 MovieResult（eval-retry 2026-12）。

        按 dataclass 字段过滤：行多 gt 键；trace 键条件存在——缺行回构
        None（None≠0「暂无」纪律保持）。"""
        allowed = {f.name for f in fields(MovieResult)}
        return MovieResult(**{k: row[k] for k in row if k in allowed})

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

        活跃守卫用活跃集合 `_active_run_ids`（不是注册表 status——worker 落
        终态在 status 翻转之后、写盘收尾之前，窄窗口内 status 已终态但删
        除会与写盘竞态）；run_id 解析后必须是输出根下的**单段**目录——越界
        形态
        （`..`/绝对路径）与「解析后等于根」（`.`，终审 Critical：曾放行
        rmtree 整个输出根）、嵌套段（`a/b`）一律按不存在处理（False，
        与 router _run_dir 的 404 同口径）。磁盘 meta 残留 status=running
        但不在注册表 → interrupted 语义（进程死亡残留），可删（与 history
        推断同口径）。返回是否实际存在并删除。DB 零写入红线不变：只动
        eval_output_root 下本 run 目录。
        """
        root = Path(self.settings.eval_output_root)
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
        """历史扫描：`eval_output_root/*/meta.json` → 摘要行（started_at 降序）。

        磁盘是持久层、注册表是进程内存：meta.status=running 且在注册表 →
        status/done/total/failed 取注册表活值（meta.json 只在起跑/终态写盘，
        运行中逐片进度不落 meta）；不在注册表 → 进程已死，标 `interrupted`
        （与正常终态在磁盘上可区分，spec §6）。
        读侧容错（宁缺勿崩）：meta 缺失/损坏的 run 跳过；report.json 缺失或
        截断（meta→raw→report 写序的非原子窗口）→ 摘要四键为 None，不抛
        异常。摘要取格走统一约定（closed_ranking 常量）：p10/ndcg10 =
        θ≈0.2 的最近**有值**格 @K=10、r20 = θ≈0.8 的最近有值格 @K=20
        （并列取小、无有值格 → None，custom-θ run 回退最近有值档），
        coverage 中位与 θ 无关照常读。
        行还带两个起跑留痕键：`input_modality`（消融档位）与 `strategy`
        （打标策略，pipeline / direct，取 meta.config 顶层留痕）；老 run
        没有相应留痕 → None。
        挂载级 run（scene/character-closed-eval）：schema 3 报告 → 行带
        evaluation_scope（"scene"/"character"）与四键 p2/r2/ndcg2/hit2
        （θ0.8 K2 主格直取），内容五键 None——粒度形制不混排。
        evaluation_scope 键 report 侧优先、meta 兜底（修复波 M-1）：运行中
        run 未落 report.json → 组装行取 meta.evaluation_scope（与
        input_modality 同款手法），历史列表的评测粒度列不误显内容级；
        终态报告落盘后 report 侧键展开覆盖（同值），老 run 双双无键 →
        None（内容级口径照旧）。
        """
        root = Path(self.settings.eval_output_root)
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
                    # 进度只进注册表与 progress.jsonl（取 meta 会让列表
                    # 「进度」列一路 0/N 到终态才跳满）；
                    # 不在 → 进程死亡残留，标 interrupted（进度保留 meta 值）
                    if state is not None:
                        status = state.status
                        done, total, failed = (state.done, state.total,
                                               state.failed)
                    else:
                        status = "interrupted"
            # 打标策略（整库直选对照臂 2026-12-20）：取 meta.config 的顶层
            # strategy 留痕（run_config.meta_config 写出）。字段引入前的
            # run——没有 config 键、config 不是字典、或字典里没有该键——
            # 一律 None（「暂无」）：历史行如实反映留痕，不替旧 run 补写
            # 缺省的 pipeline
            config = meta.get("config")
            # 两个留痕键做类型守卫：手工改坏的 meta（非字符串值）不炸
            # 整个列表端点（RunSummaryOut 校验失败会 500）——与「老 run
            # 无键 → None」同一宽容口径
            raw_strategy = (config.get("strategy")
                            if isinstance(config, dict) else None)
            raw_modality = meta.get("input_modality")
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
                # 消融档位（2027-01）：老 run 无此键 → None（「暂无」）
                "input_modality": (raw_modality
                                   if isinstance(raw_modality, str)
                                   else None),
                "strategy": (raw_strategy
                             if isinstance(raw_strategy, str) else None),
                # 评测粒度 meta 兜底（修复波 M-1）：运行中 run 未落
                # report.json → _read_summary 不出 evaluation_scope 键，
                # 行会缺粒度自描述、历史列表误显内容级；report 侧键在后面
                # 展开、出现即覆盖（终态仍以 report 为准——场景报告落盘后
                # 与 meta 同值，content schema 2 报告不带键、meta 值 stands）
                "evaluation_scope": meta.get("evaluation_scope"),
                **self._read_summary(root / name),
            })
        rows.sort(key=lambda row: row.get("started_at") or "", reverse=True)
        return rows

    @staticmethod
    def _read_summary(run_dir: Path) -> dict:
        """report.json → 记录行摘要指标（版本门三形，character-closed-eval）。

        schema==3 且 evaluation_scope in ("scene", "character")（挂载级）：
        θ=0.8 K=2 主格（MOUNT_PRIMARY_THETA/MOUNT_PRIMARY_K）直取 →
        p2/r2/ndcg2/hit2，另带 evaluation_scope 键（历史行自描述粒度）；
        格缺/null → 对应键 None；内容五键恒 None（粒度不混排）。
        schema==2（内容级，报告重设计 2026-12-01）：现行为五指标，不写
        evaluation_scope 键。固定口径直取（取格回退整套退役——档位全局
        固定）：
        - p10 ← grid (θ0.2, K10) precision；r10 / r10_n_valid ← grid
          (θ0.8, K10) recall / n_valid（θ0.8 集空片剔出宏平均，n_valid
          必须随行展示才跨 run 可比）；
        - p10_n3 / r10_n3 ← n_grid (K10, N3) p / r_fixk（R=交集/10 固k）；
        - ndcg10_graded ← ndcg.graded (0.2, 0.8)@K10。
        版本门：report 无 "schema": 2（旧报告）→ 五键全 None（宁缺勿假，
        等迁移重算——不读旧 grid 半新半旧）；报告缺失/截断/格缺/null →
        对应键 None。
        """
        summary = {"p10": None, "r10": None, "r10_n_valid": None,
                   "p10_n3": None, "r10_n3": None, "ndcg10_graded": None}
        try:
            report = json.loads((run_dir / "report.json")
                                .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return summary
        if not isinstance(report, dict):
            return summary  # 残缺报告：全 None（None≠0）

        def _num(value):
            return value if isinstance(value, (int, float)) else None

        mount_scope = report.get("evaluation_scope")
        if (report.get("schema") == MOUNT_SCHEMA_VERSION
                and mount_scope in ("scene", "character")):
            # 挂载级摘要（scene/character-closed-eval）：主格直取，四键
            # None≠0；evaluation_scope 随报告自描述键透传（粒度二形不混排
            # ，scene 行为不变——character 只是同门扩形制）
            summary["evaluation_scope"] = mount_scope
            grid = report.get("grid")
            cell = next(
                (c for c in grid if isinstance(c, dict)
                 and c.get("theta") == MOUNT_PRIMARY_THETA
                 and c.get("k") == MOUNT_PRIMARY_K), None) \
                if isinstance(grid, list) else None
            summary["p2"] = _num(cell.get("precision")) if cell else None
            summary["r2"] = _num(cell.get("recall")) if cell else None
            summary["ndcg2"] = _num(cell.get("ndcg")) if cell else None
            summary["hit2"] = _num(cell.get("hit_rate")) if cell else None
            return summary
        if report.get("schema") != 2:
            return summary  # 旧 schema：版本门全 None（None≠0）

        grid = report.get("grid")
        if isinstance(grid, list):
            p10_cell = next((c for c in grid if isinstance(c, dict)
                             and c.get("theta") == DEFAULT_THETA_P
                             and c.get("k") == DEFAULT_K_P), None)
            if p10_cell is not None:
                summary["p10"] = _num(p10_cell.get("precision"))
            r10_cell = next((c for c in grid if isinstance(c, dict)
                             and c.get("theta") == DEFAULT_THETA_R
                             and c.get("k") == DEFAULT_K_P), None)
            if r10_cell is not None:
                summary["r10"] = _num(r10_cell.get("recall"))
                n_valid = r10_cell.get("n_valid")
                summary["r10_n_valid"] = (n_valid
                                          if isinstance(n_valid, int)
                                          else None)

        n_grid = report.get("n_grid")
        if isinstance(n_grid, list):
            ng = next((c for c in n_grid if isinstance(c, dict)
                       and c.get("k") == DEFAULT_K_P
                       and c.get("n") == DEFAULT_N), None)
            if ng is not None:
                summary["p10_n3"] = _num(ng.get("p"))
                summary["r10_n3"] = _num(ng.get("r"))

        ndcg_section = report.get("ndcg")
        if isinstance(ndcg_section, dict):
            graded = ndcg_section.get("graded")
            if isinstance(graded, list):
                point = next((p for p in graded if isinstance(p, dict)
                              and p.get("lo") == DEFAULT_THETA_P
                              and p.get("hi") == DEFAULT_THETA_R
                              and p.get("k") == DEFAULT_K_P), None)
                if point is not None:
                    summary["ndcg10_graded"] = _num(point.get("ndcg"))
        return summary

    # ---------------------------------------------------------------- worker

    def _worker(self, job: _EvalJob) -> None:
        """daemon worker 线程体：收敛 → 终态落盘 → 从活跃集合移除。

        任何意外（含收敛循环自身异常）都落终态、不滞留 running：
        status=failed + error 留痕，已完成的结果照常写盘。
        """
        # retry 挂钩①（spec §4.4）：种子预置——结转 ok 行随 results 进
        # 终态合并写盘（正常起跑 retry_ctx=None，行为不变红线）
        results: list[MovieResult] = (
            list(job.retry_ctx.seed_results)
            if job.retry_ctx is not None else [])
        status, error = "failed", None
        try:
            status = self._converge(job, results)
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
            logger.warning("评测 run %s 终态落盘失败：%s", job.run_id, exc)
        finally:
            with self._lock:
                # 终态清理：集合成员资格删除（锁内整体替换）——不清会让
                # cap 永久虚占一位，start 从此 409
                self._active_run_ids = tuple(
                    x for x in self._active_run_ids if x != job.run_id)

    def _converge(self, job: _EvalJob, results: list[MovieResult]) -> str:
        """主收敛循环：滑动提交 + 完成序收敛，返回终态 status。

        停止条件（停止后余量片从未进池、在途片跑完、结果照记）：
        - 完成序连续 `ABORT_CONSECUTIVE` 失败 → aborted；
        - cancel 事件置位 → cancelled。
        停止后到达的结果仍记入（增量落盘：停/崩不丢已完成片），但不再
        参与连败计数（终态已定，计数无意义）。
        """
        event = self._cancel_events[job.run_id]
        order = job.movies
        inflight: dict[Future, str] = {}
        next_index = 0
        consecutive = 0
        aborted = False
        with ThreadPoolExecutor(max_workers=job.concurrency,
                                thread_name_prefix="closed-eval") as pool:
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
                    # live.json 增量发布与 progress.jsonl 同位：停止后到达
                    # 的完成片照发——读侧实时进度照常推进
                    self._publish_live(job, results)
                    if aborted or event.is_set():
                        continue
                    consecutive = 0 if result.ok else consecutive + 1
                    if consecutive >= ABORT_CONSECUTIVE:
                        aborted = True
                        self._cancel_pending(inflight)
        if aborted:
            return "aborted"
        if event.is_set():
            return "cancelled"
        return "succeeded"

    @staticmethod
    def _cancel_pending(inflight: dict[Future, str]) -> None:
        """取消未启动的余量 future（已取消/在途的留在 inflight 由循环收敛）。"""
        for future in list(inflight):
            if future.cancel():
                inflight.pop(future)

    def _run_movie(self, job: _EvalJob, tt: str) -> MovieResult:
        """单片干跑（线程池内执行）：共 1+RETRY_PER_MOVIE 次尝试。

        每次尝试：load（数据集快照根）→ build_spec（起跑装配快照渲染，
        纯内存零 DB）→ produce（不写库）→ 产出按 (-sf, tag_id) 排序。
        干跑循环全程零 DB 交互：库/模板/策略随 job.context 起跑快照携带
        （Task 5 快照语义——装配后变更库行，干跑产出不变），池饿死事故
        （2026-11-21：会话横跨 produce 占死 QueuePool）的"produce 不持
        会话"纪律由结构保证——循环里根本没有会话可持，且 Task 4 起
        produce 协议已无 session 形参（producer 本不落库——未来 producer
        改用会话得先改协议签名，不会静默漂移）。内容从起跑快照根加载
        （job.dataset_root）——运行中切 override 不影响本 run。

        管线追踪（Task 2）：每 attempt 新建 ProduceTrace 传入 produce
        （trace=sink）——成功 attempt 的 snapshot() 随 MovieResult 带回，
        llm_raw 每片原始输出在池线程落盘（produce 成功后、_record_result
        前，不持锁——每片独立文件，mkdir(exist_ok=True) 天然并发安全）；
        失败 attempt 的 sink 整体丢弃（半截追踪不落，None≠0「暂无」纪律
        ），重试成功只留末次成功 attempt 的 trace。

        置信度二值分支（closed-run-config 2026-12）：produce 成功后按
        `job.config.confidence_enabled`（起跑快照）分流——开启则
        `apply_confidence` 算 Craw 覆写（永不抛错；整体失败返回空列表 →
        全部置 None，绝不回落 producer 的 Sevi）；未开启直接全部置 None。
        报告目录 per-run 传 `run_dir/audit`（镜像 _write_llm_raw 的
        run_dir 取法）。
        """
        started = time.perf_counter()
        title = ""
        error: str | None = None
        produced: list[dict] = []
        trace: dict | None = None
        scene_scope: str | None = None
        reader = DatasetReader(job.dataset_root)
        for _attempt in range(1 + RETRY_PER_MOVIE):
            sink = ProduceTrace()  # 每 attempt 独立采集器：失败尝试随之丢弃
            try:
                content = reader.load(tt)
                title = content.asset.title
                # 评测过滤（scene-closed-eval / Phase 2c）：场景级 run 只对
                # 该片 GT 声明的场景打标——job.gt 是全数据集嵌套表（裁决
                # 2：先验基线按全表排序），逐片取子集派生 eval_scene_ids；
                # content/character run None = 不过滤（生产链零变化——
                # 角色级无 eval_character_ids：producer 角色池恒名称+描述齐全前 10，
                # GT 前 10 约束使成本天然对齐，spec 拍板 2026-12-20）
                eval_scene_ids = (frozenset(job.gt.get(tt, {}))
                                  if job.eval_scope == "scene" else None)
                spec = build_spec(job.context, content=content,
                                  task_id=f"eval-{job.run_id}", asset_id=tt,
                                  run_id=f"{job.run_id}:{tt}",
                                  asset_dir=reader.asset_dir(tt),
                                  input_modalities=job.modalities,
                                  eval_scene_ids=eval_scene_ids)
                # 场景池口径（闭环优化 2027-01）：随 spec 从 producer 单源
                # 取（gt/highlight/all）——meta 留痕与 producer 打分同源，
                # 口径漂移在读侧不可辨
                scene_scope = _scoring_scenes(spec)[1]
                tags = job.context.producer.produce(
                    spec, self._llm, self._embedder, trace=sink)
                if job.config.confidence_enabled:
                    run_dir = Path(self.settings.eval_output_root) / job.run_id
                    # 置信度环节的 LLM 调用经用量代理记入 sink 的
                    # confidence 阶段（apply_confidence 签名零侵入）
                    results = apply_confidence(
                        tags, spec, title, None,
                        StageUsageLLM(self._llm, sink, "confidence"),
                        report_dir=run_dir / "audit")
                    if not results:
                        for tag in tags:
                            tag.confidence = None
                    else:
                        for tag, result in zip(tags, results):
                            if result.c_raw is None:
                                tag.confidence = None
                else:
                    for tag in tags:
                        tag.confidence = None
                produced = _produced_rows(tags)
                trace = sink.snapshot()
                self._write_llm_raw(job, tt, sink.raw_rows())
                error = None
                break
            except Exception as exc:  # noqa: BLE001 —— 单片失败兜底：记 error 继续收敛
                error = f"{type(exc).__name__}: {exc}"
                produced = []
                trace = None  # 失败尝试的 sink 丢弃（半截追踪不落）
                scene_scope = None  # 失败尝试的口径丢弃（无产出无可言口径）
        return MovieResult(tt=tt, title=title, ok=error is None, error=error,
                           produced=produced, trace=trace,
                           scene_scope=scene_scope,
                           elapsed_ms=int((time.perf_counter() - started) * 1000))

    def _write_llm_raw(self, job: _EvalJob, tt: str, rows: list[dict]) -> None:
        """单片 LLM 原始输出落盘（池线程调用，不持锁——每片独立文件）。

        `llm_raw/{tt}.json` = raw_rows() 的 JSON（content=成功份全文；
        原始输出不进 snapshot——不进 raw_results 正典行、不进 API 载荷）。
        tt 不过 `_TT_FILENAME_RE` 白名单或 rows 为空 → 直接 return（非法
        tt 不落文件，trace 照常落行）；run_dir 由 eval_output_root / run_id
        现算（目录骨架在 start 即建好），llm_raw 子目录按片懒建。
        """
        if not rows or not _TT_FILENAME_RE.fullmatch(tt):
            return
        run_dir = Path(self.settings.eval_output_root) / job.run_id
        (run_dir / "llm_raw").mkdir(exist_ok=True)
        _dump_json(run_dir / "llm_raw" / f"{tt}.json", rows)

    def _record_result(self, run_id: str, result: MovieResult) -> None:
        """锁内更新注册表并追加 progress.jsonl 一行（增量落盘）。"""
        state = self._runs.get(run_id)
        if state is None:
            return
        line = {"tt": result.tt, "ok": result.ok,
                "produced": result.produced, "elapsed_ms": result.elapsed_ms}
        if result.trace is not None:
            # 管线追踪（Task 2）：成功片增量行带 trace；失败片/老 run 无该键
            line["trace"] = result.trace
        if result.error is not None:
            line["error"] = result.error
        payload = json.dumps(line, ensure_ascii=False)
        with self._lock:
            state.done += 1
            if not result.ok:
                state.failed += 1
            with open(self._progress_path(run_id), "a", encoding="utf-8") as f:
                f.write(payload + "\n")

    @staticmethod
    def _result_rows(job: _EvalJob, results: list[MovieResult]) -> list[dict]:
        """raw_results.json / live.json 共用行构造（同形红线）。

        键序与 trace 条件展开即原 `_write_artifacts` 行构造原样上提：
        gt 向量并入（评测粒度二形——content={tag: rel}；scene=
        {scene_id: {tag_id: rel}} 嵌套，job.gt 直取即得，行构造与粒度
        无关）、produced 五键、trace 键非 None 才写（管线追踪
        Task 2）——失败片/老 run 的行无该键（消费方以键存在性区分
        「无追踪」与「追踪为空」）；snapshot 不含原始输出——llm_raw
        走每片独立文件（_write_llm_raw）。live.json 增量发布的部分
        行集与 raw_results.json 终态正典严格同形，读侧回落才可无缝
        切换（orchestration/eval._movies_read）。
        """
        return [{"tt": r.tt, "title": r.title, "ok": r.ok, "error": r.error,
                 "produced": r.produced, "gt": job.gt.get(r.tt, {}),
                 "elapsed_ms": r.elapsed_ms,
                 **({"trace": r.trace} if r.trace is not None else {}),
                 **({"scene_scope": r.scene_scope}
                    if r.scene_scope is not None else {})}
                for r in results]

    def _publish_live(self, job: _EvalJob, results: list[MovieResult]) -> None:
        """增量发布部分行集到 live.json（实时进度明细，与 raw_results 同形）。

        worker 主线程单点调用（_converge 完成序收敛处），无锁竞争；
        tmp + replace 原子替换（镜像 open_service._publish_live 模式），
        读侧不撞半截文件；发布失败只记日志不拖垮评测（旁路产物容错
        口径——主产物 raw_results.json / 报告不受影响）。
        """
        run_dir = Path(self.settings.eval_output_root) / job.run_id
        try:
            temporary = run_dir / "live.json.tmp"
            _dump_json(temporary, self._result_rows(job, results))
            temporary.replace(run_dir / "live.json")
        except Exception:  # noqa: BLE001 —— 旁路产物：发布失败不拖垮评测
            logger.exception("live.json 发布失败 %s", job.run_id)

    def _write_artifacts(self, job: _EvalJob, results: list[MovieResult],
                         status: str, error: str | None) -> None:
        """终态写盘（worker 主线程）：meta → raw_results → breakdown → 报告三件套 → live 清理。

        写序非原子（meta 先行、报告最后）：读侧（history）对缺失/截断的
        report.json 按「该 run 无报告」容错。live.json 的 unlink 收尾在
        报告三件套之后——Windows 开发盒上句柄占用窄窗的 unlink 抛错不再
        连坐正典产物（worker 外层把落盘异常降级为日志，清理失败只损目录
        语义）。报告口径用 job 携带的 gt/tag_universe（起跑时定格，run
        中途换库不影响本 run）与终态 meta（banner/warning 需要终态
        status/done/total/failed）。
        """
        run_dir = Path(self.settings.eval_output_root) / job.run_id
        meta = dict(job.meta)
        meta.update({
            "status": status,
            "done": len(results),
            # retry 挂钩②（spec §4.4）：total 取源 run 值（重试集大小
            # 不是口径——否则 done>total 坏 banner 与横比）
            "total": (job.retry_ctx.total
                      if job.retry_ctx is not None else len(job.movies)),
            "failed": sum(1 for r in results if not r.ok),
            "started_at": job.started_at,
            "finished_at": _now_iso(),
        })
        if error is not None:
            meta["error"] = error
        # 场景池口径留痕（闭环优化 2027-01）：meta.movies.scene_scope 按
        # 片记录（gt/highlight/all）——无 highlights 的片标 "all"（前端
        # 展示「全场景（无高光）」）；失败片 None（无产出无可言口径）。
        # 起跑时 meta["movies"] 只有 mode/ids（快照语义不变——口径在
        # 终态才有真值），终态原地补键（老 run 无此键 → 读侧
        # meta.get 兜底「暂无」）
        if "movies" in meta:
            meta["movies"] = {
                **meta["movies"],
                "scene_scope": {r.tt: r.scene_scope
                                for r in results if r.scene_scope},
            }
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
        # 行构造走 _result_rows（raw / live 同形红线）：trace 键非 None 才
        # 写（管线追踪 Task 2）——失败片/老 run 的行无该键（消费方以键
        # 存在性区分「无追踪」与「追踪为空」）；snapshot 不含原始输出——
        # llm_raw 走每片独立文件（_write_llm_raw）
        rows = self._result_rows(job, results)
        _dump_json(run_dir / "meta.json", meta)
        _dump_json(run_dir / "raw_results.json", rows)
        if job.eval_scope == "scene":
            # 场景级终态（scene-closed-eval）：schema 3 报告三件套——
            # θ×K 网格取 scene_report 常量档（MOUNT_THETAS/MOUNT_KS），
            # 先验基线吃 job.gt 全表（裁决 2）。breakdown.json 跳过：
            # 影片级汇总 summarize_movies 按 content 行算、嵌套 gt 不兼容
            # ，影片级汇总走 /scenes 场景明细端点（Task 9）。
            # 随机基线抽样池 = 库场景标签全集（拍板 2026-12-21：0/1 只写
            # 相关行 GT 下 n=|relevance| 退化，分母改全库场景标签数）
            library = job.context.library
            scene_pool = len({t.tag_id for t in (library.tags()
                                                 if library is not None else [])
                              if library.scope_of_tag(t.tag_id) == "scene"})
            report = assemble_scene_report(results, job.gt, job.tag_universe,
                                           random_pool_size=scene_pool,
                                           meta=meta)
            write_scene_report(run_dir, report)
        elif job.eval_scope == "character":
            # 角色级终态（character-closed-eval）：schema 3 报告三件套——
            # θ×K 网格取 mount 常量档（MOUNT_THETAS/MOUNT_KS），先验基线
            # 吃 job.gt 全表（裁决 2）。breakdown.json 跳过：影片级汇总
            # summarize_movies 按 content 行算、嵌套 gt 不兼容，影片级
            # 汇总走 /characters 角色明细端点（Task 5）。
            # 随机基线抽样池 = 库角色标签全集（拍板 2026-12-21，同场景款
            # ——0/1 只写相关行 GT 下 n=|relevance| 退化，分母改全库角色
            # 粒度标签数）
            library = job.context.library
            character_pool = len({t.tag_id for t in (library.tags()
                                                    if library is not None
                                                    else [])
                                  if library.scope_of_tag(t.tag_id)
                                  == "character"})
            report = assemble_character_report(results, job.gt,
                                               job.tag_universe,
                                               random_pool_size=character_pool,
                                               meta=meta)
            write_character_report(run_dir, report)
        else:
            # 评测指标落盘（2026-12-20）：逐片摘要按 run 自己的库（context 起
            # 跑快照——并发多 run 库不同也不交叉）现算冻结进 breakdown.json，
            # 读侧直读——服务重启不再有「进程内库快照清空 → 明细全 None 暂无」
            # 的窗口。库未就绪（无库运行）→ 空相关集口径与请求时现算一致。
            library_ids = ({t.tag_id for t in job.context.library.tags()}
                           if job.context.library is not None else set())
            _dump_json(run_dir / "breakdown.json",
                       summarize_movies(rows, library_ids))
            report = assemble_report(results, job.gt, job.tag_universe,
                                     DEFAULT_THETAS, DEFAULT_KS, meta=meta)
            write_report(run_dir, report)
        # live.json 终态清理（报告三件套之后的尾巴）：raw 优先级已盖过 live
        # （读侧回落序 raw → live），删是为目录语义干净（进程中断的残留
        # live.json 即部分明细，读侧照常回落可读）；放在正典产物之后——
        # unlink 的句柄占用窄窗抛错不跳过报告三件套
        (run_dir / "live.json").unlink(missing_ok=True)

    def _progress_path(self, run_id: str) -> str:
        return os.path.join(self.settings.eval_output_root, run_id,
                            "progress.jsonl")

    def _new_run_id(self) -> str:
        """`run-YYYYMMDD-HHMMSS-xxxx`：时间戳人读 + 2 字节随机防同秒撞名。

        输出根已有同名目录（撞名/残留）时换 token 重试，8 次仍撞 →
        EvalValidationError（多半是输出根异常，显式失败优于静默并入）。
        """
        for _ in range(8):
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            run_id = f"run-{stamp}-{secrets.token_hex(2)}"
            if not os.path.isdir(
                    os.path.join(self.settings.eval_output_root, run_id)):
                return run_id
        raise EvalValidationError(
            "run_id 生成重试 8 次仍撞名，请检查 eval_output_root")
