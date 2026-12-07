"""生成任务生命周期编排（创建/列表/详情/重跑）——orchestration/tasks 域。

用例清单（原 api/routers/generation.py 的任务端点内嵌逻辑，Task 11 原样
下沉；详情行装配已端点级单次库加载——入口 try_load_library 一次传参，
消逐行 _result_out→_dir_info 的 O(行×库) N+1，Task 12）：

- `create_generation_tasks`  批量创建生成任务并提交执行（mode 注册表校验、
  场景资产归并上溯、逐资产建 queued 任务、executor 提交、重读真实状态）
- `list_generation_tasks`    任务列表（status/mode/asset_id 过滤 + 分页）
- `get_task_detail`          任务详情 + 结果摘要行（_shared._result_out 装配）
- `retry_generation_task`    失败任务重跑（状态回 queued、清错误、重新提交）

薄路由契约：HTTP 错误映射随逻辑下沉本层原样保留（404 未知资产/任务、
422 未知 mode/无识别内容/仅失败可重试）；
接入层 router 只做 入参解析 → 调编排 → 返回。
"""

import json
import os
import uuid
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from tagplatform.orchestration._shared import (
    GenerationResultOut,
    UtcDatetime,
    _result_out,
    _tag_info,
)
from tagplatform.capabilities.storage.models import (
    MediaAsset,
    PreAssetTag,
    TagGenerationTask,
    TagQualityEvaluation,
)
from tagplatform.schemas.generation import OpenGenerationBatch
from tagplatform.services.eval.open_report import summarize_open_judge
from tagplatform.services.eval.tag_quality import QualityMetrics, quality_metrics
from tagplatform.services.generation import GenerationPolicy, list_producers
from tagplatform.services.generation.execute import TITLE_ONLY_MODES
from tagplatform.services.tags.library import try_load_library
from tagplatform.settings import Settings
from tagplatform.tasks import TaskExecutor


# ---------- 响应模型 ----------

class GenerationTaskItemOut(BaseModel):
    """创建响应单条：任务标识 + 资产 + 提交后状态（同步模式即终态）。"""

    task_id: str
    asset_id: str
    status: str


class GenerationTaskCreateResponse(BaseModel):
    """批量创建响应：逐资产一条任务。"""

    tasks: list[GenerationTaskItemOut]


class GenerationTaskOut(BaseModel):
    """任务列表项（asset_id 直连 media_asset，未知资产时为空）。"""

    task_id: str
    asset_id: str | None = None
    mode: str
    status: str
    model_version: str | None = None
    prompt_version: str | None = None
    error: str | None = None
    created_at: UtcDatetime | None = None
    finished_at: UtcDatetime | None = None


class OpenTaskLabelAudit(BaseModel):
    candidate: str | None = None
    generation_reason: str | None = None
    generated_scenes: list[str]
    mount_reason: str | None = None
    judge: dict | None = None


class GenerationTaskResultOut(GenerationResultOut):
    production_audit: OpenTaskLabelAudit | None = Field(default=None, exclude_if=lambda value: value is None)
    independent_review: dict | None = Field(default=None, exclude_if=lambda value: value is None)


class OpenTaskReview(BaseModel):
    status: str
    model: str
    prompt_version: str
    error: str | None = None
    note: str | None = None
    metrics: QualityMetrics


class GenerationTaskDetail(GenerationTaskOut):
    """任务详情：在列表字段之上附该任务全部结果摘要行。"""

    asset_title: str | None = None
    started_at: UtcDatetime | None = None
    elapsed_ms: int | None = None
    audit: dict | None = None
    judge: dict | None = None
    independent_review: OpenTaskReview | None = None
    results: list[GenerationTaskResultOut]


class GenerationTaskRetryResponse(BaseModel):
    """重试响应：提交受理语义（status 恒 queued，实际终态经 GET 查询）。"""

    task_id: str
    status: str


# ---------- 组装辅助 ----------

def _resolve_target_asset(session: Session, asset_id: str,
                          mode: str | None = None) -> MediaAsset:
    """请求资产 → 真正带识别内容的打标目标（场景资产上溯父影片）。

    v2 内容只落影片级：场景子资产（asset_type='scene'）的 content_json
    恒为 NULL（content_import 只给父级写内容），但用户在创建任务时选中
    某个场景是常见诉求（"按场景挑片"）。本函数把这类资产沿 parent_id
    上溯到**最近一个带 content_json 的祖先**，任务仍挂在影片级资产上跑：

    - 资产不存在 → 404（沿原契约）；
    - 资产自带 content_json → 直接返回自身（影片/剧集/已识别的场景行）；
    - 自身无内容但父级有内容 → 返回该父级（场景 → 影片的归并）；
    - 整条父链都没有内容（上传占位资产/父级未识别）→ 422，detail 指明
      是被归并的原资产与最终父级，便于定位是"没识别"还是"选错了"。

    `mode` 为只凭片名执行的模式（`TITLE_ONLY_MODES`，目前仅 websearch）时
    不做内容要求：联网搜索只按影片名检索，任何资产（含未识别的上传占位
    资产与场景行）都直接按自身建任务——上溯/422 只服务于"要读内容"的模式。
    """
    asset = session.get(MediaAsset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail=f"资产不存在：{asset_id}")
    if asset.content_json:
        return asset
    if mode in TITLE_ONLY_MODES:
        return asset
    # 上溯父链：visited 防御脏数据形成的环（parent 自指/互指）导致死循环
    current = asset
    visited: set[str] = {asset.asset_id}
    while current.parent_id and current.parent_id not in visited:
        parent = session.get(MediaAsset, current.parent_id)
        if parent is None:
            break
        if parent.content_json:
            return parent
        visited.add(parent.asset_id)
        current = parent
    # 无任何带内容的祖先：区分"归并失败"与"自身未识别"两种文案
    if asset.asset_type == "scene" or asset.parent_id:
        target = asset.parent_id or "（无父级）"
        raise HTTPException(
            status_code=422,
            detail=f"资产 {asset_id} 无识别内容，其父级资产 {target} 也未完成内容识别")
    raise HTTPException(status_code=422, detail=f"资产 {asset_id} 无识别内容")


# ---------- 用例 ----------

def create_generation_tasks(
    session: Session,
    executor: TaskExecutor,
    asset_ids: list[str],
    mode: str,
    policy: GenerationPolicy | None,
    *,
    settings: Settings,
    generation_batch: OpenGenerationBatch | None = None,
    web_memes_enabled: bool | None = None,
) -> GenerationTaskCreateResponse:
    """批量创建生成任务并提交执行。

    校验全部通过才建任务（任一失败整请求拒绝，零部分创建）：
    - mode 未注册 → 422（detail 列出可用 mode）；
    - 资产不存在 → 404；
    - 资产无识别内容 → 422。**场景子资产按归属影片归并**（v2 内容只落
      影片级，场景行 content_json 恒为 NULL）：请求里的场景资产沿
      parent_id 上溯到最近带 content_json 的祖先，任务挂影片级资产跑；
      自身上溯后仍无内容（上传占位/父级未识别）才 422，detail 指明原资产
          与父级。只凭片名执行的模式（websearch）不做内容要求也不上溯。
    归并后按 asset_id 去重（同时选中影片与其场景只建一条任务，保持请求
    顺序）。每资产建一条 queued 任务（policy_json 持久化请求策略），先
    落库（执行器线程用独立会话读行）再逐条 executor.submit；随后重读真实
    状态返回——同步模式（generation_workers=0）submit 返回即执行完，回
    succeeded/failed 终态；异步模式回 queued/running 中间态。
    """
    if mode not in list_producers():
        raise HTTPException(
            status_code=422,
            detail=f"未知 mode: {mode}（可用: {', '.join(list_producers())}）")

    if policy is not None:
        if generation_batch is None:
            generation_batch = policy.generation_batch
        if web_memes_enabled is None:
            web_memes_enabled = policy.web_memes_enabled
    if mode == "open":
        batch = generation_batch or OpenGenerationBatch.from_settings(settings)
        policy = replace(policy or GenerationPolicy(), generation_batch=batch,
                         web_memes_enabled=web_memes_enabled is True)
    elif web_memes_enabled is not None:
        raise HTTPException(status_code=422, detail="网络热梗搜索开关只适用于开放生成")
    elif generation_batch is not None:
        raise HTTPException(status_code=422, detail="合批配置仅适用于开放生成")
    policy_json = json.dumps(asdict(policy)) if policy is not None else None

    assets: list[MediaAsset] = []
    seen: set[str] = set()
    for asset_id in asset_ids:
        asset = _resolve_target_asset(session, asset_id, mode)
        if asset.asset_id in seen:
            continue  # 归并后重复（影片与其场景同选）：只建一条任务
        seen.add(asset.asset_id)
        assets.append(asset)

    now = datetime.now(timezone.utc)
    batch_id = f"batch_{uuid.uuid4().hex}"
    # 开放任务保存本次生效的合批大小，排队和重试使用同一组值。
    created: list[TagGenerationTask] = []
    for asset in assets:
        task = TagGenerationTask(
            task_id=f"gen_{uuid.uuid4().hex[:12]}",
            asset_id=asset.asset_id,
            mode=mode,
            batch_id=batch_id,
            policy_json=policy_json,
            status="queued",
            created_at=now,
        )
        session.add(task)
        created.append(task)
    session.commit()

    executor.submit_batch([task.task_id for task in created], mode=mode)

    # 重读执行状态（expire_on_commit=False 下对象属性不含线程内写入，须 refresh）
    items = []
    for task in created:
        session.refresh(task)
        items.append(GenerationTaskItemOut(
            task_id=task.task_id, asset_id=task.asset_id, status=task.status))
    return GenerationTaskCreateResponse(tasks=items)


def list_generation_tasks(
    session: Session,
    status: str | None,
    mode: str | None,
    asset_id: str | None,
    limit: int,
    offset: int,
) -> list[GenerationTaskOut]:
    """任务列表：status/mode/asset_id 过滤，created_at 降序（task_id 决胜），
    limit/offset 分页（默认 100/0）。资产直接来自任务行。"""
    query = session.query(TagGenerationTask)
    if status is not None:
        query = query.filter(TagGenerationTask.status == status)
    if mode is not None:
        query = query.filter(TagGenerationTask.mode == mode)
    if asset_id is not None:
        query = query.filter(TagGenerationTask.asset_id == asset_id)
    rows = query.order_by(
        TagGenerationTask.created_at.desc(), TagGenerationTask.task_id,
    ).offset(offset).limit(limit).all()
    return [
        GenerationTaskOut(
            task_id=task.task_id,
            asset_id=task.asset_id,
            mode=task.mode,
            status=task.status,
            model_version=task.model_version,
            prompt_version=task.prompt_version,
            error=task.error,
            created_at=task.created_at,
            finished_at=task.finished_at,
        )
        for task in rows
    ]


def _read_open_task_audit(task: TagGenerationTask, settings: Settings) -> dict | None:
    if task.mode != "open" or task.status not in ("succeeded", "failed"):
        return None
    try:
        root = Path(settings.mtg_report_dir).resolve()
        path = (root / f"{task.task_id}.json").resolve()
        if path.parent != root:
            return None
        with path.open(encoding="utf-8") as source:
            # 同一任务重试若在审计落盘前失败，忽略前一次执行的文件。
            if task.started_at is not None:
                started = task.started_at.replace(tzinfo=timezone.utc).timestamp()
                if os.fstat(source.fileno()).st_mtime < started:
                    return None
            audit = json.load(source)
    except (OSError, ValueError):
        return None
    return audit if isinstance(audit, dict) and audit.get("task_id") == task.task_id else None


def _with_open_label_audit(
    audit: dict, row: PreAssetTag, result: GenerationResultOut,
) -> OpenTaskLabelAudit | None:
    names = {result.tag_name, row.candidate_alias} - {None}
    matches = [
        item for item in audit.get("accepted") or []
        if isinstance(item, dict) and item.get("tag") in names
        and item.get("target_type") in (None, row.target_type)
        and item.get("target_id") in (None, row.target_id)
    ]
    if len(matches) > 1:
        matches = [item for item in matches if item.get("dir_id") == result.dir_id]
    if len(matches) != 1:
        return None
    item = matches[0]
    candidate_key = item.get("candidate_id") or item.get("candidate") or item["tag"]

    def candidate_row(section: str) -> dict | None:
        rows = [
            entry for entry in audit.get(section) or []
            if isinstance(entry, dict) and (entry.get("candidate_id") or entry.get("tag")) == candidate_key
        ]
        return rows[0] if len(rows) == 1 else None

    source = candidate_row("merged") or {}
    return OpenTaskLabelAudit(
        candidate=item.get("candidate"),
        generation_reason=source.get("generation_reason"),
        generated_scenes=source.get("scenes") or [],
        mount_reason=item.get("dir_reason"),
        judge=candidate_row("verdicts"),
    )


def get_task_detail(session: Session, task_id: str, settings: Settings) -> GenerationTaskDetail:
    """任务详情 + 结果摘要列表（tag_name 按 candidate_name/目录名解析）；
    未知任务 → 404。"""
    task = session.get(TagGenerationTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务不存在：{task_id}")
    rows = (
        session.query(PreAssetTag)
        .filter(PreAssetTag.task_id == task_id)
        .order_by(PreAssetTag.id)  # 入库行序（producer 产出序：相关度降序截断后）
        .all()
    )
    # 端点级单次库加载（Task 12 消 N+1）：入口 load 一次传参，逐行
    # _result_out 的目录解析共用同一份库视图
    library = try_load_library(session)
    info = _tag_info(rows, library)
    asset = session.get(MediaAsset, task.asset_id)
    audit = _read_open_task_audit(task, settings)
    review = session.get(TagQualityEvaluation, task_id) if task.mode == "open" else None
    reviews = review.scores if review is not None else {}
    results = []
    for row in rows:
        result = _result_out(row, info, library)
        results.append(GenerationTaskResultOut(
            **result.model_dump(),
            production_audit=_with_open_label_audit(audit, row, result) if audit else None,
            independent_review=reviews.get(str(row.id)),
        ))
    elapsed_ms = None
    if task.started_at is not None and task.finished_at is not None:
        elapsed_ms = max(0, round((task.finished_at - task.started_at).total_seconds() * 1000))
    elif audit is not None:
        elapsed_s = audit.get("elapsed_s")
        if isinstance(elapsed_s, (int, float)) and 0 <= elapsed_s < float("inf"):
            elapsed_ms = round(elapsed_s * 1000)
    return GenerationTaskDetail(
        task_id=task.task_id,
        asset_id=task.asset_id,
        mode=task.mode,
        status=task.status,
        model_version=task.model_version,
        prompt_version=task.prompt_version,
        error=task.error,
        created_at=task.created_at,
        finished_at=task.finished_at,
        started_at=task.started_at,
        asset_title=asset.title if asset else None,
        elapsed_ms=elapsed_ms,
        audit=audit,
        judge=summarize_open_judge([audit]) if audit else None,
        independent_review=OpenTaskReview(
            status=review.status, model=review.model, prompt_version=review.prompt_version,
            error=review.error, note=review.note,
            metrics=quality_metrics(len(review.labels), list(reviews.values())),
        ) if review is not None else None,
        results=results,
    )


def retry_generation_task(
    session: Session,
    executor: TaskExecutor,
    task_id: str,
) -> GenerationTaskRetryResponse:
    """重试失败任务：仅 failed 可重试（否则 422）；状态回 queued、
    error/finished_at 清空并重新提交执行。响应回提交受理态 queued，
    实际终态（同步模式 submit 返回时可能已执行完）经 GET 查询。"""
    task = session.get(TagGenerationTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务不存在：{task_id}")
    if task.status != "failed":
        raise HTTPException(status_code=422, detail="仅失败任务可重试")
    task.status = "queued"
    task.error = None
    task.started_at = None
    task.finished_at = None
    session.commit()
    executor.submit_batch([task_id], mode=task.mode)
    return GenerationTaskRetryResponse(task_id=task_id, status="queued")
