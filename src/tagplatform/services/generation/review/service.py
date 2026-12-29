"""人工审核服务：`pre_asset_tag` 待审行的审核动作。

动作语义（v2 设计文档 §6.2 + 本期目录归属口径）：
- approve：`review_status → approved`；若该行是库外新词，按候选目录经
  `SqlTagLibraryRepository.merge_new_tag`（Task 6 起，语义迁自
  `content.ingest.record_tag_definition`）写一行 `tag_define`；
- reject：`review_status → rejected`；
- modify：payload 字段写回行内（名称/描述/目录），随后**直接按通过处理**
  ——v2 把“修改”定义为“改完即可入库”，不再回 pending 重排；泛化值行
  （tag_id 指向 val_generalized 标签，v6）例外地开放修改，但只许改实际值
  （candidate_name / 展示别名 tag_name）；
- merge：并入库内既有标签——`tag_id` 赋目标标签、候选字段清空、状态
  approved；原候选名登记为目标标签的**别名预览**（将来写
  `tag_define.aliases`）。目标标签必须存在于标签库（JSON，不读 DB 表），
  且不能是泛化值标签（泛化值没有固定标准名可并，实际值只走通过/修改挂载）。

前置与错误（API 层映射 404/409/422）：
- 行不存在 → ValueError("标签行不存在")（API 层 404）；
- review_status != "pending" → ConflictError("该标签已被处理")（API 层 409）；
- merge 到同资产同实体已挂的标签 → 应用层前置检查抛
  ConflictError("该资产已挂此标签")（API 层 409）——v4_0005 取消
  `ux_pre_tag_catalog`（泛化值：同 tag_id 多行共存）后唯一性由这里前置兜底；
- modify 泛化值改后的实际值与同影片同挂载点同 tag_id 的**仍占位**另一行
  （pending/approved）重复 → 应用层前置检查抛 ConflictError("该资产已挂
  此标签")（`ux_pre_tag_candidate` 部分唯一索引只罩 tag_id IS NULL 的新
  词，泛化值行管不到）；已拒（rejected）行不算——其值从未挂载，不应
  挡后续 modify 到同值；
- 落库撞 `ux_pre_tag_candidate` 部分唯一索引（modify 改名撞已有候选）→
  ConflictError("该资产已挂此标签")（API 层 409）；
- 非法 action / modify 无可改字段 / 字段为空或超长 / merge 缺目标或目标
  不在标签库 / 泛化标签不能作为并入目标 / 泛化值行缺实际值或改了实际值
  以外的字段 / 新词没有归属目录 → ValueError（API 层 422）。

**服务内 commit**：审核是用户操作，即时落库；批量审核依赖“逐条独立提交”。
入库预览写在提交之后：即使 JSON 写失败，审核结果已生效，可重放补齐。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from tagplatform.services.generation.provenance import is_derived_meme_row
from tagplatform.capabilities.storage.repositories.meme import SqlAssetMemeRepository
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tagplatform.capabilities.storage.models import AssetTag, PreAssetTag, TagDefine
from tagplatform.capabilities.storage.repositories import (
    SqlTagLibraryRepository,
    append_tag_alias,
)
from tagplatform.services.generation.review_detail import parse_review_detail
from tagplatform.services.tags.library import TagLibrary, try_load_library

logger = logging.getLogger(__name__)


class ConflictError(Exception):
    """审核冲突：目标行已被处理（review_status 非 pending）、merge 目标已挂
    （应用层前置检查——v4_0005 取消 ux_pre_tag_catalog 后唯一性前置到变更前）、
    modify 泛化值改后的实际值与同挂载点同 tag_id 的仍占位另一行（pending/
    approved）重复，或落库撞 `ux_pre_tag_candidate`（同资产同实体已有同名
    候选）。"""


# modify 动作 payload 键 → 行内字段映射（canonical 键在前，展示别名在后）
_MODIFY_FIELDS = (
    ("candidate_name", "tag_name"),
    ("candidate_description", "description"),
    ("candidate_dir_id", "dir_id"),
)

_LEGAL_ACTIONS = ("approve", "reject", "modify", "merge")

# modify 字符串字段长度上限（strip 后按字符数计，超长 → ValueError → 422）
_MODIFY_MAX_LEN = 200


def _library_or_raise(session: Session) -> TagLibrary:
    library = try_load_library(session)
    if library is None:
        raise ValueError("标签库未就绪，无法执行入库动作")
    return library


def _is_generalized_tag(library: TagLibrary | None, tag_id: str | None) -> bool:
    """库内标签是否为泛化值标签（val_generalized：同 tag_id 下多实际值共存）。

    泛化值行的 `candidate_name` 是实际值本身（persist 侧契约，v6），挂载、
    修改与刷新的语义都因此与固定值标签不同。
    """
    if library is None or not tag_id:
        return False
    tag = library.tag(tag_id)
    return tag is not None and tag.tag_type == "val_generalized"


def _validate_new_tag_directory(library: TagLibrary, row: PreAssetTag, dir_id: str) -> None:
    directory = library.directory(dir_id)
    if directory is None:
        raise ValueError(f"目录不存在于标签库：{dir_id}")
    if not directory.allows_new_tags:
        raise ValueError(
            f"目录「{directory.dir_name}」是静态目录（dir_static），不允许扩充新标签")
    scope = library.scope_of(dir_id)
    if row.target_type != scope:
        raise ValueError(
            f"目录「{directory.dir_name}」的挂载粒度是 {scope}，"
            f"与候选行的 {row.target_type} 不一致")
    if row.origin == "open" and not library.is_open_generation_target(directory):
        raise ValueError(
            f"目录「{directory.dir_name}」不能扩充开放生成的新标签，"
            "目标必须是已有具体标签定义的动态叶子目录（dir_dynamic）")


def _ingest_new_tag(session: Session, row: PreAssetTag,
                    library: TagLibrary, reviewer: str, *,
                    embedder=None) -> str | None:
    """把一条已通过的新词写进 `tag_define`（无新词语义时返回 None）。

    Task 6 起改调 `SqlTagLibraryRepository.merge_new_tag`（语义自
    `ingest.record_tag_definition` 迁入仓储实现）：传入现成 Session 构造，
    仓储只 flush 不 commit——与审核动作同事务落库（调用方统一提交）。
    返回新标签的 tag_id。
    """
    if row.tag_id or not row.candidate_name:
        return None
    if not row.candidate_dir_id:
        raise ValueError(
            f"新标签「{row.candidate_name}」没有归属目录，无法入库——"
            "请先用 modify 指定 dir_id")
    _validate_new_tag_directory(library, row, row.candidate_dir_id)
    source = {
        "asset_id": row.asset_id,
        "pre_asset_tag_id": row.id,
        "reviewer": reviewer,
        "target_type": row.target_type,
        "target_id": row.target_id,
    }
    repo = SqlTagLibraryRepository(session, embedder=embedder)
    return repo.merge_new_tag(
        dir_id=row.candidate_dir_id,
        tag_name=row.candidate_name,
        description=row.candidate_description or "",
        aliases=[row.candidate_alias] if row.candidate_alias else [],
        source=source,
    )


def _mount_asset_tag(session: Session, row: PreAssetTag, *,
                     tag_id: str, tag_name: str, now: datetime) -> bool:
    """审核通过后写正式挂载行 `asset_tag`（已挂则跳过，返回是否新写）。

    这是"审核生效 → 正式挂载"的第二步：`pre_asset_tag` 留候选与证据，
    `asset_tag` 才是资产详情/标签库读的挂载关系。已存在判断含 `tag_name`
    （ux_asset_tag 唯一键同形）：固定值标签重名幂等跳过；泛化值标签同一
    tag_id 下不同实际值各自成行（同名才跳过——重复审核/同片两条同值候选）。
    """
    if not tag_id:
        raise ValueError("挂载需要 tag_id")
    exists = (session.query(AssetTag.id)
              .filter(AssetTag.asset_id == row.asset_id,
                      AssetTag.target_type == row.target_type,
                      AssetTag.target_id == row.target_id,
                      AssetTag.tag_id == tag_id,
                      AssetTag.tag_name == tag_name)
              .first())
    if exists is not None:
        return False
    session.add(AssetTag(
        asset_id=row.asset_id,
        target_type=row.target_type,
        target_id=row.target_id,
        target_name=row.target_name,
        tag_id=tag_id,
        # 冗余拷贝取 define 现值（doc §3.6/§6.3——candidate_* 不参与）
        tag_name=tag_name,
        created_at=now,
        updated_at=now,
    ))
    return True


def apply_review(session: Session, row_id: int, action: str,
                 reviewer: str, payload: dict | None, *,
                 embedder=None) -> PreAssetTag:
    """对 pre_asset_tag 行执行审核动作，服务内提交后返回该行。

    前置不满足/载荷非法按模块 docstring 抛错（ValueError/ConflictError，
    零副作用——校验全部先于任何行变更）。
    """
    row = session.get(PreAssetTag, row_id)
    if row is None:
        raise ValueError("标签行不存在")
    if row.review_status != "pending":
        raise ConflictError("该标签已被处理")

    # ---- 载荷校验（全部前置：失败时零副作用）----
    if action not in _LEGAL_ACTIONS:
        raise ValueError(
            f"未知 action: {action!r}（合法取值 approve|reject|modify|merge）")

    private = is_derived_meme_row(row)
    if private and action == "merge":
        raise ValueError("影片独立热梗不支持并入通用标签库，请使用通过、修改或拒绝")
    library = None if private else _library_or_raise(session)
    merge_to: str | None = None
    if action == "merge":
        merge_to = (payload or {}).get("merge_to_tag_id")
        if not merge_to:
            raise ValueError("merge 动作必须提供 merge_to_tag_id")
        target_tag = library.tag(merge_to)
        if target_tag is None:
            raise ValueError(f"目标标签不存在于标签库：{merge_to}")
        target_scope = library.scope_of(target_tag.dir_id)
        if row.target_type != target_scope:
            raise ValueError(
                f"目标标签「{target_tag.tag_name}」所属目录的挂载粒度是 {target_scope}，"
                f"与候选行的 {row.target_type} 不一致")
        if target_tag.tag_type == "val_generalized":
            # 泛化值标签（v6）不收编：并入语义是"候选名记为目标标签的别名"，
            # 泛化值没有固定标准名可并，实际值只经通过/修改挂载
            raise ValueError("泛化标签不能作为并入目标")
        # ux_pre_tag_catalog 取消（v4_0005）后唯一性前置到应用层：同资产同
        # 挂载点已有该标签的"已挂"行（tag_id 相同且候选名为空）则拒绝。
        # 泛化值行（同 tag_id、候选名非空）不算已挂——同一库内标签允许多个
        # 实际值共存。校验在一切行变更之前，失败零副作用。
        mounted = (
            session.query(PreAssetTag.id)
            .filter(
                PreAssetTag.asset_id == row.asset_id,
                PreAssetTag.target_type == row.target_type,
                PreAssetTag.target_id == row.target_id,
                PreAssetTag.tag_id == merge_to,
                PreAssetTag.candidate_name.is_(None),
                PreAssetTag.id != row.id,
            )
            .first()
        )
        if mounted is not None:
            raise ConflictError("该资产已挂此标签")

    new_fields: dict[str, str] = {}
    if action == "modify":
        if row.tag_id is not None:
            # v6：泛化值行例外开放修改（candidate_name 就是实际值），但只许
            # 改实际值（candidate_name / 展示别名 tag_name）；其余库内标签行
            # 维持禁止，避免候选名与正式库名分裂
            define = None if private else library.tag(row.tag_id)
            if define is None or define.tag_type != "val_generalized":
                raise ValueError("库内已有标签不支持审核修改，请使用通过、拒绝或合并")
            for canonical, alias in _MODIFY_FIELDS:
                if canonical != "candidate_name" and (
                        (payload or {}).get(canonical) is not None
                        or (payload or {}).get(alias) is not None):
                    raise ValueError("泛化值标签仅支持修改实际值")
        for canonical, alias in _MODIFY_FIELDS:
            value = (payload or {}).get(canonical)
            if value is None:
                value = (payload or {}).get(alias)
            if value is not None:
                if not isinstance(value, str):
                    raise ValueError(f"修改字段必须为字符串：{canonical}")
                stripped = value.strip()
                if not stripped:
                    raise ValueError("修改字段不能为空")
                if len(stripped) > _MODIFY_MAX_LEN:
                    raise ValueError(
                        f"修改字段超长：{canonical}"
                        f"（上限 {_MODIFY_MAX_LEN} 字符）")
                new_fields[canonical] = stripped
        if not new_fields:
            raise ValueError(
                "modify 动作至少提供一个可修改字段（candidate_name/tag_name、"
                "candidate_description/description、candidate_dir_id/dir_id）")
        dir_id = new_fields.get("candidate_dir_id")
        if private and dir_id is not None:
            raise ValueError("影片独立热梗不支持修改目录")
        if dir_id is not None and library.directory(dir_id) is None:
            raise ValueError(f"目录不存在于标签库：{dir_id}")

    # 新词入库必须有归属目录：通过/修改前就挡住（返回 422），不留半成品
    if not private and action in ("approve", "modify") and row.tag_id is None:
        final_name = new_fields.get("candidate_name", row.candidate_name)
        final_dir = new_fields.get("candidate_dir_id", row.candidate_dir_id)
        if final_name and not final_dir:
            raise ValueError(
                f"新标签「{final_name}」没有归属目录，无法入库——"
                "请先用 modify 指定 dir_id")
        if final_dir and final_name:
            _validate_new_tag_directory(library, row, final_dir)

    # 泛化值行（v6）前置：实际值必填（persist 侧已兜底，这里防御 422）、
    # modify 改后的实际值不得与同影片同挂载点同 tag_id 的仍占位另一行
    # （pending/approved）重复——ux_pre_tag_candidate 只罩 tag_id IS NULL
    # 的新词，泛化值行的唯一性同 merge 一样应用层前置，失败零副作用。
    # 已拒行不算：其值从未挂载（与通过路径无此预检的口径对称），不该挡
    # 后续 modify 到同值
    if (not private and action in ("approve", "modify")
            and _is_generalized_tag(library, row.tag_id)):
        value = new_fields.get("candidate_name", row.candidate_name)
        if not (value or "").strip():
            raise ValueError("泛化标签缺少实际值")
        if action == "modify":
            duplicate = (
                session.query(PreAssetTag.id)
                .filter(
                    PreAssetTag.asset_id == row.asset_id,
                    PreAssetTag.target_type == row.target_type,
                    PreAssetTag.target_id == row.target_id,
                    PreAssetTag.tag_id == row.tag_id,
                    PreAssetTag.candidate_name == value,
                    PreAssetTag.id != row.id,
                    PreAssetTag.review_status.in_(("pending", "approved")),
                )
                .first()
            )
            if duplicate is not None:
                raise ConflictError("该资产已挂此标签")

    # ---- 执行动作（前置已全部通过）----
    now = datetime.now(timezone.utc)
    comment = (payload or {}).get("comment")
    merged_alias: str | None = None

    if action == "approve":
        row.review_status = "approved"
    elif action == "reject":
        row.review_status = "rejected"
    elif action == "modify":
        for field, value in new_fields.items():
            setattr(row, field, value)
        # v2：修改即“改后通过”，终态 approved
        row.review_status = "approved"
    else:  # merge：并入既有标签（目标已前置校验）
        merged_alias = row.candidate_name
        row.tag_id = merge_to
        row.candidate_name = None
        row.candidate_description = None
        row.candidate_dir_id = None
        row.review_status = "approved"

    row.reviewer_id = reviewer
    if isinstance(comment, str) and comment.strip():
        row.review_comment = comment.strip()
    row.updated_at = now

    try:
        if private and row.review_status == "approved":
            evidence = parse_review_detail(row.detail_json).evidence
            SqlAssetMemeRepository(session).upsert_meme_tag(
                asset_id=row.asset_id, target_type=row.target_type, target_id=row.target_id,
                tag_name=row.candidate_name, description=row.candidate_description or "",
                evidence_json=json.dumps(
                    [item.model_dump() for item in evidence], ensure_ascii=False))
        session.commit()
        if private:
            return row
    except IntegrityError:
        # 撞部分唯一索引（ux_pre_tag_candidate）：modify 改名与已有候选重名。
        # merge 的"同资产已挂"冲突已前置为应用层检查（v4_0005 取消
        # ux_pre_tag_catalog），不再走落库兜底。
        session.rollback()
        raise ConflictError("该资产已挂此标签")

    except Exception:
        session.rollback()
        raise

    # ---- 入库（审核已生效，单独提交；写失败只记日志，可人工重放）----
    source = {"asset_id": row.asset_id, "pre_asset_tag_id": row.id,
              "reviewer": reviewer}
    try:
        if merged_alias and merge_to:
            append_tag_alias(session, tag_id=merge_to, alias=merged_alias,
                         source=source)
            define = session.get(TagDefine, merge_to)
            if define is not None:
                _mount_asset_tag(session, row, tag_id=define.tag_id,
                                 tag_name=define.tag_name, now=now)
        elif row.review_status == "approved" and not row.tag_id:
            tag_id = _ingest_new_tag(session, row, library, reviewer,
                                     embedder=embedder)
            if tag_id:
                # 回填行内 tag_id：审核后 pre 行与 asset_tag 用同一个库内 id，
                # 否则资产详情只能按候选名兜底匹配（历史行就是这么缺的）
                row.tag_id = tag_id
                define = session.get(TagDefine, tag_id)
                tag_name = (define.tag_name if define is not None
                            else (row.candidate_name or "").strip())
                _mount_asset_tag(session, row, tag_id=tag_id,
                                 tag_name=tag_name, now=now)
        elif row.review_status == "approved" and row.tag_id:
            # 命中库内标签的候选（judge 判重后替换成库内名 / 人工 modify 到库内名）：
            # 原候选名作为别名落进 `tag_define.aliases`，再写正式挂载行。
            define = session.get(TagDefine, row.tag_id)
            if define is None:
                raise ValueError(f"标签定义不存在：{row.tag_id}")
            if define.tag_type == "val_generalized":
                # 泛化值标签（v6）：实际值即挂载名，同一 tag_id 下多值共存；
                # 不登记别名——别名语义只属于固定值标签
                _mount_asset_tag(session, row, tag_id=define.tag_id,
                                 tag_name=(row.candidate_name or "").strip(), now=now)
            else:
                alias = (row.candidate_alias or "").strip()
                if alias and alias != define.tag_name:
                    append_tag_alias(session, tag_id=define.tag_id, alias=alias,
                                 source=source)
                _mount_asset_tag(session, row, tag_id=define.tag_id,
                                 tag_name=define.tag_name, now=now)
        else:
            return row
        session.commit()
    except (OSError, ValueError, IntegrityError) as exc:
        session.rollback()
        logger.warning("入库写入失败（审核已生效）：%s", exc)
    return row


# ---------- tag_name 冗余拷贝刷新（doc §6.3 契约助手） ----------

def refresh_mounted_tag_names(session: Session, tag_id: str) -> int:
    """把某标签定义的最新 tag_name 同步到其全部 `asset_tag` 挂载行。

    doc §6.3：`asset_tag.tag_name` 是 `tag_define.tag_name` 的冗余拷贝
    （val_fixed），定义侧改名/合并后调用本助手消除两处漂移。调用方先改
    `TagDefine.tag_name` 并提交（变更日志留痕段已随变更日志表删除，
    Task 14）；本助手只做挂载侧批量 UPDATE，flush 不 commit，与调用方
    同事务原子落库。定义不存在 → ValueError（API 层映射 422）。

    泛化值标签（val_generalized，v6）的挂载名是各行自己的实际值而非定义
    名的冗余拷贝，改名刷新语义不适用——直接返回 0 不动任何行。
    """
    define = session.get(TagDefine, tag_id)
    if define is None:
        raise ValueError(f"标签定义不存在：{tag_id}")
    if define.tag_type == "val_generalized":
        return 0
    rowcount = session.query(AssetTag).filter(AssetTag.tag_id == tag_id).update(
        {
            AssetTag.tag_name: define.tag_name,
            AssetTag.updated_at: datetime.now(timezone.utc),
        },
        synchronize_session=False,
    )
    session.flush()
    return rowcount
