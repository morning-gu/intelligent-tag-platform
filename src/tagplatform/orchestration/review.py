"""审核域编排：审核操作（单条/批量）与审核列表/筛选。

用例清单（原 api/routers/review.py 的内嵌查询装配与批量循环，Task 11 原样
下沉；列表分页/筛选本就 SQL 侧完成。数据层重构 Task 14：行批键 task_id
随旧任务链的 task_id 列删除退役——行回指走 run_id（本端点暂不透出，
详情溯源经审核列表的资产标识 + /generation/runs 列表）：

- `submit_review`       单条审核四动作（apply_review 服务调用 + 行摘要装配）
- `submit_review_batch` 批量审核逐条独立执行（失败不中断、per-item detail）
- `list_review_queue`   审核中心列表（八筛选参数、confidence 降序、分页）
- `get_review_filters`  筛选下拉（库内 tag_types/dirs + 契约固定枚举）

错误映射随逻辑下沉本层原样保留：单条 404（行不存在）/409（ConflictError：
已被处理或 merge/modify 撞部分唯一索引）/422（ValueError：merge 载荷缺坏、
modify 空值超长；非法 action 由请求模型 Literal 在接入层 422）；批量
per-item 失败不升级 500（防御性 IntegrityError 兜底 + rollback）。
"""

import json
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import nullslast, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tagplatform.capabilities.storage.models import PreAssetTag
from tagplatform.orchestration._shared import (
    AssetTagOut,
    EvidenceOut,
    _parse_evidence,
    _result_out,
    _tag_info,
)
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.generation.persist import SYSTEM_REVIEWER
from tagplatform.services.generation.provenance import CandidateProvenance, is_derived_meme_row
from tagplatform.services.generation.review import ConflictError, apply_review
from tagplatform.services.runs.protocol import AUDIT_DIRNAME, read_meta
from tagplatform.services.tags.library import try_load_library
from tagplatform.settings import Settings


# ---------- 请求/响应模型 ----------

class BatchReviewItemOut(BaseModel):
    """批量结果单条：ok=False 时 detail 携带失败原因（逐条独立不中断）。"""

    id: int
    ok: bool
    detail: str | None = None


class BatchReviewResponse(BaseModel):
    """批量审核响应：与请求 ids 等长、同序。"""

    results: list[BatchReviewItemOut]


# 契约固定枚举（statuses/modes 不查库，与数据模型注释的取值集合同源）
_REVIEW_STATUSES = ["pending", "approved", "rejected"]
_GENERATION_MODES = ["closed", "open", "websearch"]


class ReviewItemOut(CandidateProvenance):
    """审核列表单行。

    tag_name/tag_type 展示解析 candidate_* 优先、目录回退：行带非空
    candidate_name（审核 modify 落在行内的展示字段，改了什么显示什么）
    → 候选名；否则带 tag_id（命中库内标签的行）→ tag_catalog 字典名。
    """

    id: int
    asset_id: str
    asset_title: str | None = None
    tag_id: str | None = None
    tag_name: str
    origin: str
    mode: str | None = None
    tag_type: str | None = None
    confidence: float | None = None
    relevance: float | None = None
    review_status: str
    # 挂载粒度与归属目录：目录的 applicable_scope 决定挂载层级
    target_type: str = "content"
    target_id: str | None = None
    target_name: str | None = None
    dir_id: str | None = None
    dir_name: str | None = None
    dir_path: str | None = None
    evidence: list[EvidenceOut] = []
    reviewer_id: str | None = None
    review_comment: str | None = None


class ReviewItemsResponse(BaseModel):
    """审核列表响应：当前页行 + 过滤后总数 + 页码（前端分页用）。"""

    items: list[ReviewItemOut]
    total: int
    page: int


class ReviewDirOption(BaseModel):
    """筛选/选择用的目录选项（来自 JSON 标签库）。"""

    dir_id: str
    dir_name: str
    path: str
    dir_type: str
    applicable_scope: str


class ReviewFiltersOut(BaseModel):
    """筛选下拉选项：tag_types 为标签库内去重，dirs 为目录树，
    statuses/modes 为契约固定枚举。"""

    tag_types: list[str]
    statuses: list[str]
    modes: list[str]
    dirs: list[ReviewDirOption] = []


# ---------- 用例 ----------

def submit_review(
    session: Session,
    asset_tag_id: int,
    action: Literal["approve", "reject", "modify", "merge"],
    reviewer: str,
    payload: dict | None,
    *,
    embedder=None,
) -> AssetTagOut:
    """单条审核：四动作即时落库，返回更新后的行摘要（与 AssetTagOut 同形）。

    404 未知行；409 行已被处理（Review Focus 1 并发保护）或 merge/modify
    落库撞部分唯一索引（"该资产已挂此标签"）；422 载荷非法（merge 缺/坏
    merge_to、modify 空值/空串/超长）或非法 action（Literal 声明校验）。
    """
    if session.get(PreAssetTag, asset_tag_id) is None:
        raise HTTPException(status_code=404,
                            detail=f"标签行不存在：{asset_tag_id}")
    try:
        row = apply_review(session, asset_tag_id, action,
                           reviewer, payload, embedder=embedder)
    except ConflictError as exc:
        # 已被处理（重复提交/并发抢先）：409，detail 即服务层消息
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        # merge 载荷非法 / modify 空值等：422
        raise HTTPException(status_code=422, detail=str(exc))
    info = _tag_info([row])
    return AssetTagOut(**_result_out(row, info).model_dump(),
                       created_at=row.created_at)


def submit_review_batch(
    session: Session,
    ids: list[int],
    action: Literal["approve", "reject", "modify", "merge"],
    reviewer: str,
    payload: dict | None,
    *,
    embedder=None,
) -> BatchReviewResponse:
    """批量审核：逐条独立执行（服务层逐条提交），未知行/冲突/载荷失败/
    索引冲突不中断其余条目——失败原因进 per-item detail（Review Focus 4）；
    action 级非法由请求模型 422 整请求拒绝（零部分执行）。"""
    results: list[BatchReviewItemOut] = []
    for asset_tag_id in ids:
        try:
            apply_review(session, asset_tag_id, action,
                         reviewer, payload, embedder=embedder)
            results.append(BatchReviewItemOut(id=asset_tag_id, ok=True))
        except (ConflictError, ValueError, IntegrityError) as exc:
            # 服务层已把 IntegrityError 转译为 ConflictError（含回滚），
            # 此处再捕 IntegrityError 为防御性冗余——兜底服务层未来改动
            # 直接上抛索引异常的情形，保证批量 per-item 失败不升级 500；
            # rollback 撤销本条可能残留的未提交变更，后续条目继续
            session.rollback()
            results.append(BatchReviewItemOut(id=asset_tag_id, ok=False,
                                              detail=str(exc)))
    return BatchReviewResponse(results=results)


def _safe_segment(value: str | None) -> bool:
    return bool(
        isinstance(value, str)
        and value
        and value not in (".", "..")
        and not any(ch in value for ch in "/\\:\0")
    )


def _names_from_open_audit(audit_path: Path) -> dict[str, str]:
    names: dict[str, str] = {}
    try:
        data = json.loads(audit_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return names
    if not isinstance(data, dict):
        return names
    for row in data.get("accepted") or ():
        if (
            isinstance(row, dict)
            and row.get("target_type") == "character"
            and isinstance(row.get("target_id"), str)
            and isinstance(row.get("target_name"), str)
            and row["target_name"].strip()
        ):
            names[row["target_id"]] = row["target_name"].strip()
    char_audit = data.get("character")
    if isinstance(char_audit, dict):
        for req in char_audit.get("requests") or ():
            if not isinstance(req, dict):
                continue
            for entry in req.get("characters") or ():
                if (
                    isinstance(entry, dict)
                    and isinstance(entry.get("character_id"), str)
                    and isinstance(entry.get("name"), str)
                    and entry["name"].strip()
                ):
                    names.setdefault(entry["character_id"], entry["name"].strip())
    return names


def _resolve_character_names(
    rows: list[PreAssetTag],
    *,
    settings: Settings | None = None,
    dataset_root: str | None = None,
) -> dict[tuple[str, str], str]:
    char_rows = [r for r in rows if r.target_type == "character" and r.target_id]
    if not char_rows:
        return {}
    resolved: dict[tuple[str, str], str] = {}
    audit_cache: dict[tuple[str, str], dict[str, str]] = {}
    run_roots: dict[str, str] = {}
    if settings is not None:
        gen_root = Path(settings.generation_output_root)
        for row in char_rows:
            if not _safe_segment(row.run_id) or not _safe_segment(row.asset_id):
                continue
            key = (str(row.run_id), row.asset_id)
            if key not in audit_cache:
                run_dir = gen_root / str(row.run_id)
                audit_cache[key] = _names_from_open_audit(
                    run_dir / AUDIT_DIRNAME / f"{row.asset_id}.json"
                )
                if str(row.run_id) not in run_roots:
                    meta = read_meta(run_dir)
                    root = meta.get("dataset_root") if isinstance(meta, dict) else None
                    if isinstance(root, str) and root.strip():
                        run_roots[str(row.run_id)] = root.strip()
            if name := audit_cache[key].get(row.target_id):
                resolved[(row.asset_id, row.target_id)] = name

    unresolved = [r for r in char_rows if (r.asset_id, r.target_id) not in resolved]
    if not unresolved:
        return resolved

    content_cache: dict[tuple[str, str], dict[str, str]] = {}
    fallback_roots = [
        r.strip()
        for r in (dataset_root, settings.dataset_root if settings is not None else None)
        if isinstance(r, str) and r.strip()
    ]
    for row in unresolved:
        if not _safe_segment(row.asset_id):
            continue
        roots = []
        if row.run_id and row.run_id in run_roots:
            roots.append(run_roots[row.run_id])
        roots.extend(fallback_roots)
        for root in dict.fromkeys(roots):
            ckey = (root, row.asset_id)
            if ckey not in content_cache:
                names: dict[str, str] = {}
                try:
                    content = DatasetReader(root).load(row.asset_id)
                    for c in content.content.characters:
                        if isinstance(c.character_id, str) and c.character_id.strip():
                            cname = (c.name or "").strip()
                            if cname:
                                names[c.character_id] = cname
                except (OSError, ValueError):
                    pass
                content_cache[ckey] = names
            if name := content_cache[ckey].get(row.target_id):
                resolved[(row.asset_id, row.target_id)] = name
                break
    return resolved


def list_review_queue(
    session: Session,
    status: str | None,
    confidence_min: float | None,
    confidence_max: float | None,
    tag_type: str | None,
    mode: str | None,
    asset_id: str | None,
    origin: str | None,
    dir_id: str | None,
    page: int,
    page_size: int,
    *,
    settings: Settings | None = None,
    dataset_root: str | None = None,
) -> ReviewItemsResponse:
    """审核列表：待审核/已审行，八筛选参数自由组合。

    asset_title 取 `pre_asset_tag.asset_name` 快照（Task 7：行自描述资产，
    资产 join 退役——该列为空即显示空，无回退）；
    库内标签名与类型经 try_load_library 的库视图解析（`_tag_info`，非 SQL
    join）；mode 与 origin 同义（行的产出来源即任务模式）；默认
    confidence 降序（无置信度行置后）；page/page_size 分页，
    total 为过滤后总数；未知筛选值一律空列表（不报错）。
    """
    library = try_load_library()
    query = session.query(PreAssetTag, PreAssetTag.asset_name)
    # 审核中心只放"人要看"的行：库内命中（同名 / 疑似重复被判重）由后端自动
    # 判定——同名的直接忽略，判重的把模型原词记成库内标签别名——这两类都不
    # 该出现在这里（它们不是待审候选，也没有可审的标签属性）。留在表里供
    # 系统自动通过行的追溯（origin/挂载语义随行自描述）。
    query = query.filter(or_(
        PreAssetTag.reviewer_id.is_(None),
        PreAssetTag.reviewer_id != SYSTEM_REVIEWER,
    ))
    if status is not None:
        query = query.filter(PreAssetTag.review_status == status)
    if confidence_min is not None:
        query = query.filter(PreAssetTag.confidence >= confidence_min)
    if confidence_max is not None:
        query = query.filter(PreAssetTag.confidence <= confidence_max)
    if tag_type is not None:
        # 类型取自 JSON 标签库（库外新词在库内没有类型，必然筛不中）
        if library is not None:
            tag_ids = [t.tag_id for t in library.tags() if t.tag_type == tag_type]
            query = query.filter(PreAssetTag.tag_id.in_(tag_ids or [""]))
        else:
            query = query.filter(PreAssetTag.tag_id.is_(None))
    if mode is not None:
        query = query.filter(PreAssetTag.origin == mode)
    if asset_id is not None:
        query = query.filter(PreAssetTag.asset_id == asset_id)
    if origin is not None:
        query = query.filter(PreAssetTag.origin == origin)
    if dir_id is not None:
        # 目录筛选按"含子目录"匹配：选中大类也能看到子目录下的行。
        # 库内行没有 candidate_dir_id，要按标签自身目录算——先把这两个目录集
        # 下的标签 id 找出来，与候选目录做 OR，避免在 Python 里二次过滤破坏分页。
        if library is not None:
            allowed_dirs = library.descendants([dir_id])
            library_tag_ids = [t.tag_id for t in library.tags_in_dirs([dir_id])]
            query = query.filter(or_(
                PreAssetTag.candidate_dir_id.in_(allowed_dirs or [""]),
                PreAssetTag.tag_id.in_(library_tag_ids or [""]),
            ))
        else:
            query = query.filter(PreAssetTag.candidate_dir_id == dir_id)

    total = query.count()
    rows = (
        query
        .order_by(nullslast(PreAssetTag.confidence.desc()), PreAssetTag.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    page_rows = [row for row, _title in rows]
    info = _tag_info(page_rows)
    char_names = _resolve_character_names(
        page_rows, settings=settings, dataset_root=dataset_root
    )

    items = []
    for row, asset_title in rows:
        definition = info.get(row.tag_id or "", {})
        private = is_derived_meme_row(row)
        dir_id = None if private else row.candidate_dir_id or definition.get("dir_id")
        directory = library.directory(dir_id) if library is not None else None
        path = library.path_of(dir_id) if (library is not None and dir_id) else []
        target_name = (
            char_names.get((row.asset_id, row.target_id))
            if row.target_type == "character" and row.target_id
            else None
        )
        items.append(ReviewItemOut(
            id=row.id,
            asset_id=row.asset_id,
            asset_title=asset_title,
            tag_id=row.tag_id,
            # 展示解析 candidate_name 优先、库内标签回退
            # 三级回退同 _shared._result_out：历史行的 tag_id 不在 JSON
            # 库里时显示 id，而不是空白
            tag_name=(row.candidate_name or definition.get("tag_name")
                      or row.tag_id or ""),
            origin=row.origin,
            mode=row.origin,
            tag_type=definition.get("tag_type"),
            confidence=row.confidence,
            relevance=row.relevance_score,
            review_status=row.review_status,
            target_type=row.target_type,
            target_id=row.target_id,
            target_name=target_name,
            dir_id=dir_id,
            dir_name="热梗" if private else directory.dir_name if directory else None,
            dir_path="热梗" if private else "/".join(path) if path else None,
            evidence=_parse_evidence(row.evidence_json),
            **CandidateProvenance.from_storage(row.candidate_provenance_json).model_dump(),
            reviewer_id=row.reviewer_id,
            review_comment=row.review_comment,
        ))
    return ReviewItemsResponse(items=items, total=total, page=page)


def get_review_filters(session: Session) -> ReviewFiltersOut:
    """筛选下拉选项：tag_types/dirs 来自 JSON 标签库（排序保证确定性）；
    statuses/modes 为契约固定枚举，不查库。"""
    library = try_load_library()
    tag_types = sorted({t.tag_type for t in library.tags()}) if library else []
    dirs = []
    if library is not None:
        dirs = [
            ReviewDirOption(
                dir_id=directory.dir_id,
                dir_name=directory.dir_name,
                path="/".join(library.path_of(directory.dir_id)),
                dir_type=directory.dir_type,
                applicable_scope=directory.applicable_scope,
            )
            for directory in library.dirs()
        ]
    return ReviewFiltersOut(
        tag_types=tag_types,
        statuses=list(_REVIEW_STATUSES),
        modes=list(_GENERATION_MODES),
        dirs=dirs,
    )
