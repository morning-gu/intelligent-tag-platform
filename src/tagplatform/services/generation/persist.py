"""标签结果入库：ProducedTag → `pre_asset_tag` 的「删旧插新 + 模式分流的审核门槛」。

对应设计文档 §6.1（重跑与幂等）与 §3.3 的审核口径：

- 任务写结果前，先删除该资产**同 origin** 的全部 `pending` 行（closed 重跑
  不清 open 的待审行，反之亦然）；
- **closed 任务**（`origin == "closed"`）：产出全部落 `pending` 进人工审核
  队列——闭环打分结果（相关度/置信度/证据）需人复审（doc §3.3 示例口径），
  不做系统自动通过；
- **open 任务**（`origin == "open"`）：库内命中（`ProducedTag.origin ==
  "catalog"`）沿用 v2"重复不入审"口径，直接落 `review_status="approved"`、
  `reviewer_id="system"` 并同步写正式挂载；库外新词（`origin ==
  "generated"`）落 `pending`，带候选目录（`candidate_dir_id`）与挂载点，
  等人工审核；
- **websearch 任务**（`origin == "websearch"`）：两类产出**全部落 `pending`**
  进人工审核——奖项是库外新词（需人核对届次/机构是否写全），素材来源虽是
  库内既有标签，但"这部片子是不是改编"这个判断本身要人确认（用户口径：
  命中才建标签进审核，不命中就不建）。因此本模式不进自动通过名单。
- 已定稿行（approved / rejected）不动——重跑不得复活人工已定或已驳回的标签；
- 去重边界是两个部分唯一索引：`ux_pre_tag_catalog`（asset×target×tag_id）
  与 `ux_pre_tag_candidate`（asset×target×candidate_name）。

分层红线：本模块不 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from sqlalchemy import delete
from sqlalchemy.orm import Session

from tagplatform.capabilities.storage.models import AssetTag, PreAssetTag
from tagplatform.services.generation.base import ProducedTag
from tagplatform.services.generation.provenance import CandidateProvenance

# 人工已定稿状态：重跑一律跳过（不覆盖、不复活）
FINALIZED_STATUSES = ("approved", "rejected")
# 系统自动判定的审核人标识
SYSTEM_REVIEWER = "system"
# 合法产出来源（= 任务 mode / run 的生成模式，落 pre_asset_tag.origin，
# 入库后不可变）
LEGAL_ORIGINS = ("closed", "open", "websearch")
# 库内命中即自动通过的来源：只有 open 走这条"重复不入审"口径。
# websearch 的素材来源虽然是库内标签，但"该片是否改编自它"要人确认，
# 因此明确不在名单内（原写法 `if origin == "closed"` 是二选一的白名单
# 反面，加第三种模式时会静默把 websearch 归到自动通过一侧）。
AUTO_APPROVE_ORIGINS = ("open",)


@dataclass
class PersistSummary:
    """入库结果：清掉的旧待审行 / 新插入行 / open 侧自动通过 / 跳过已定稿。"""

    cleared: int
    inserted: int
    skipped_finalized: int
    auto_approved: int = 0
    # 自动通过同时写进 asset_tag 的挂载行数（人工审核那条路在 review 服务里写）
    mounted: int = 0
    inserted_tags: list[tuple[PreAssetTag, ProducedTag]] = field(
        default_factory=list, compare=False, repr=False,
    )


def _mount_asset_tag(session: Session, *, asset_id: str, target_type: str,
                     target_id: str, tag_id: str, tag_name: str,
                     now: datetime) -> bool:
    """open 侧自动通过的行同步写正式挂载（幂等：同键已挂则跳过）。

    `asset_tag` 才是"资产有哪些标签"的权威口径；审核人工那条路在
    review 服务里写，open 的系统自动通过（同名命中/相似并入）也必须写，
    否则资产详情看不到这些标签。closed 已不走自动通过（全量入审）。
    """
    exists = (
        session.query(AssetTag.id)
        .filter(
            AssetTag.asset_id == asset_id,
            AssetTag.target_type == target_type,
            AssetTag.target_id == target_id,
            AssetTag.tag_id == tag_id,
        )
        .first()
    )
    if exists is not None:
        return False
    session.add(AssetTag(
        asset_id=asset_id,
        target_type=target_type,
        target_id=target_id,
        tag_id=tag_id,
        tag_name=tag_name,
        created_at=now,
        updated_at=now,
    ))
    return True


def _evidence_json(tag: ProducedTag) -> str:
    """Evidence 列表 → JSON 数组字符串（中文不转义）。"""
    return json.dumps([asdict(e) for e in tag.evidence], ensure_ascii=False)


def _existing(session: Session, asset_id: str, target_type: str, target_id: str,
              field, value) -> PreAssetTag | None:
    """按 (asset, target, tag_id|candidate_name) 查既有行（跨 origin）。"""
    return (
        session.query(PreAssetTag)
        .filter(
            PreAssetTag.asset_id == asset_id,
            PreAssetTag.target_type == target_type,
            PreAssetTag.target_id == target_id,
            field == value,
        )
        .one_or_none()
    )


def _auto_comment(tag: ProducedTag) -> str:
    """系统自动通过的留痕：同名与相似并入分开写，便于事后审计。"""
    if tag.alias_name:
        return f"系统自动并入库内标签「{tag.tag_name}」，原名「{tag.alias_name}」记为别名候选"
    return f"系统自动通过：与库内标签「{tag.tag_name}」同名"


def persist_tags(
    session: Session,
    asset_id: str,
    task_id: str | None,
    tags: list[ProducedTag],
    origin: str,
    *,
    asset_name: str = "",
    run_id: str | None = None,
) -> PersistSummary:
    """把 Producer 产出写进 `pre_asset_tag`（不 commit，调用方统一提交）。

    origin：生成模式（closed / open / websearch），即行的产出来源，落库后
    不可变；只有 `AUTO_APPROVE_ORIGINS` 里的来源会让库内命中直接通过。

    `asset_name` / `run_id`（Task 6 增参）：入库行携带资产名快照与 run
    回指——0023 起两表 asset_id 无 media_asset 外键，行自描述资产；
    run 链路（`GenerationImportRepository.import_run`）传 meta 的 run_id、
    task_id 传 None；旧任务链（execute.py，T7 删除）过渡期传 task_id
    兼作 run_id。`task_id` 形参落旧任务列（T14 删列）。
    """
    if origin not in LEGAL_ORIGINS:
        raise ValueError(
            f"未知 origin: {origin!r}（合法取值 {'|'.join(LEGAL_ORIGINS)}）")
    now = datetime.now(timezone.utc)
    cleared = session.execute(
        delete(PreAssetTag).where(
            PreAssetTag.asset_id == asset_id,
            PreAssetTag.origin == origin,
            PreAssetTag.review_status == "pending",
        )
    ).rowcount or 0

    summary = PersistSummary(cleared=cleared, inserted=0, skipped_finalized=0)
    for tag in tags:
        target_type = tag.target_type or "content"
        target_id = tag.target_id or asset_id
        if tag.origin == "catalog":
            if not tag.tag_id:
                raise ValueError(
                    "catalog 标签缺少 tag_id（ProducedTag 契约要求必填）")
            field, value = PreAssetTag.tag_id, tag.tag_id
            values: dict[str, object] = {
                "tag_id": tag.tag_id,
                "candidate_name": None,
                "candidate_description": None,
                "candidate_alias": tag.alias_name,
            }
            if origin in AUTO_APPROVE_ORIGINS:
                status = "approved"
                comment = _auto_comment(tag)
            else:
                # closed 打分需人复审、websearch 的来源判断需人确认
                # （doc §3.3）：都入审，不自动通过，也不在入库时写正式挂载
                status = "pending"
                comment = None
        elif tag.origin == "generated":
            if not tag.dir_id:
                raise ValueError(
                    f"新词缺少候选目录: {tag.tag_name!r}（生成侧必须给出 dir_id）")
            field, value = PreAssetTag.candidate_name, tag.tag_name
            values = {
                "tag_id": None,
                "candidate_name": tag.tag_name,
                "candidate_description": tag.candidate_description,
                "candidate_dir_id": tag.dir_id,
                "candidate_alias": None,
            }
            status = "pending"
            comment = None
        else:
            raise ValueError(
                f"未知产出类型: {tag.origin!r}（合法取值 catalog|generated）")

        provenance = CandidateProvenance(candidate_sources=tag.candidate_sources, web_memes=tag.web_memes)
        existing = _existing(session, asset_id, target_type, target_id,
                             field, value)
        if existing is not None:
            # 已定稿的开放标签可以补充新核实的网络来源，审核决定和挂载保持原记录。
            if (origin == existing.origin == "open" and existing.review_status == "approved"
                    and provenance.web_memes):
                stored = CandidateProvenance.from_storage(existing.candidate_provenance_json)
                for source in provenance.candidate_sources:
                    if source not in stored.candidate_sources:
                        stored.candidate_sources.append(source)
                for meme in provenance.web_memes:
                    if meme not in stored.web_memes:
                        stored.web_memes.append(meme)
                existing.candidate_provenance_json = stored.model_dump_json()
            summary.skipped_finalized += 1
            continue

        row = PreAssetTag(
            asset_id=asset_id,
            asset_name=asset_name,
            run_id=run_id,
            target_type=target_type,
            target_id=target_id,
            origin=origin,
            relevance_score=tag.relevance_score,
            confidence=tag.confidence,
            evidence_json=_evidence_json(tag),
            candidate_provenance_json=provenance.model_dump_json() if provenance.candidate_sources else None,
            review_status=status,
            reviewer_id=SYSTEM_REVIEWER if status == "approved" else None,
            review_comment=comment,
            task_id=task_id,
            created_at=now,
            updated_at=now,
            **values,
        )
        session.add(row)
        summary.inserted_tags.append((row, tag))
        summary.inserted += 1
        if status == "approved":
            summary.auto_approved += 1
            if _mount_asset_tag(
                session, asset_id=asset_id, target_type=target_type,
                target_id=target_id, tag_id=str(values["tag_id"]),
                tag_name=tag.tag_name, now=now,
            ):
                summary.mounted += 1

    return summary
