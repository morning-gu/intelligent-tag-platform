"""清库预览和删除使用相同的统计口径，由 clear_library 统一提交。"""

from collections.abc import Collection

from sqlalchemy import func
from sqlalchemy.orm import Session

from tagplatform.capabilities.storage.models import (
    AssetMemeTag,
    AssetTag,
    PreAssetTag,
    TagCatalog,
    TagDefine,
)

# 五键 counts 契约（spec §3.1，Task 14 收口）：每个清空/删除操作的响应
# 与预览共用，缺省 0 不省略。
CLEAR_COUNT_KEYS: tuple[str, ...] = (
    "pre_asset_tag",
    "asset_tag",
    "asset_meme_tag",
    "tag_define",
    "tag_catalog",
)


def empty_counts() -> dict[str, int]:
    """五键全 0 计数（各操作以此为底填自己的键）。"""
    return dict.fromkeys(CLEAR_COUNT_KEYS, 0)


def _scoped(query, column, asset_ids: Collection[str] | None):
    """按资产行集合过滤（None = 全库）；集合为已展开的行 id。"""
    if asset_ids is None:
        return query
    return query.filter(column.in_(asset_ids))


def tag_data_counts(session: Session,
                    asset_ids: Collection[str] | None) -> dict[str, int]:
    """数标签数据三表的待删行数（dry_run 预览与实删响应的同一计数实现）。"""
    counts = empty_counts()
    counts["pre_asset_tag"] = _scoped(
        session.query(func.count(PreAssetTag.id)), PreAssetTag.asset_id,
        asset_ids).scalar() or 0
    counts["asset_meme_tag"] = _scoped(
        session.query(func.count(AssetMemeTag.id)), AssetMemeTag.asset_id,
        asset_ids).scalar() or 0
    counts["asset_tag"] = _scoped(
        session.query(func.count(AssetTag.id)), AssetTag.asset_id,
        asset_ids).scalar() or 0
    return counts


def delete_tag_data_rows(session: Session,
                         asset_ids: Collection[str] | None) -> dict[str, int]:
    """按 FK 子先父后删除标签数据三表行（不 commit——组合方保证单事务）。

    在途生成 run 的判定不在本层（run 状态在磁盘 meta，编排层守卫）。
    """
    counts = tag_data_counts(session, asset_ids)
    _scoped(session.query(PreAssetTag), PreAssetTag.asset_id,
            asset_ids).delete(synchronize_session=False)
    _scoped(session.query(AssetMemeTag), AssetMemeTag.asset_id,
            asset_ids).delete(synchronize_session=False)
    _scoped(session.query(AssetTag), AssetTag.asset_id,
            asset_ids).delete(synchronize_session=False)
    return counts


def clear_library(session: Session, *, dry_run: bool = False) -> dict[str, int]:
    """③ 主入口：清空标签库（tag_define + tag_catalog）+ 全部标签数据。

    外键决定清库必须先清全部挂载（pre_asset_tag.tag_id/candidate_dir_id、
    asset_tag.tag_id 指向两库表）。单事务：末尾一次 commit。在途守卫
    （409）在编排层（扫生成 run 磁盘 meta）。
    """
    counts = tag_data_counts(session, None)
    counts["tag_define"] = (
        session.query(func.count(TagDefine.tag_id)).scalar() or 0)
    counts["tag_catalog"] = (
        session.query(func.count(TagCatalog.dir_id)).scalar() or 0)
    if dry_run:
        return counts
    delete_tag_data_rows(session, None)
    session.query(TagDefine).delete(synchronize_session=False)
    session.query(TagCatalog).delete(synchronize_session=False)
    session.commit()
    return counts
