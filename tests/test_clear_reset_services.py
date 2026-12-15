"""标签数据/标签库级联清空原语测试（clear-reset Task 1，Task 8 修剪，
Task 14 收口）。

覆盖 spec §1/§3.2 的 ③（清空标签库）：删除半径（counts 五键；dry_run
与实删同一计数实现）、FK 子先父后删除顺序（全程无 IntegrityError）、
清空后四表皆空。①② 已随内容资产链下线（Task 8）；dry_run 预览与
run 产物幸存（磁盘正典，不在删除半径）的端点级契约见 test_clear_reset_api。

Task 14 收口：任务/评估/审计表（生成任务、质量评估、导入任务、变更
日志、资产构建、媒体资产）随 0024 删除——counts 契约收缩为五键
（pre_asset_tag / asset_tag / tag_define / tag_catalog），active_task_counts
守卫随 DB 任务表退役（编排层改扫生成 run 磁盘 meta，见 test_clear_reset_api）。
"""

from tagplatform.capabilities.storage.models import (
    AssetTag,
    PreAssetTag,
    TagCatalog,
    TagDefine,
)
from tagplatform.services.tags.reset import clear_library


def _seed(s):
    """m1 挂全链标签数据，m2 裸行。

    session fixture 预置库：tag_catalog 5 行、tag_define 7 行
    （tag_action/tag_drama/tag_epic/tag_revenge/tag_nonlinear/tag_twist/tag_hero）。
    资产无 DB 行（0023 起 pre/asset 行自描述资产，作用域只按显式
    asset_id 过滤，不 join 资产表）。
    """
    s.add_all([
        PreAssetTag(asset_id="m1", target_type="content", target_id="m1",
                    tag_id="tag_action", origin="closed",
                    review_status="approved"),
        PreAssetTag(asset_id="m1", target_type="content", target_id="m1",
                    tag_id="tag_drama", origin="closed",
                    review_status="pending"),
        AssetTag(asset_id="m1", target_type="content", target_id="m1",
                 tag_id="tag_action", tag_name="动作"),
    ])
    s.commit()


def test_clear_library_wipes_all_leaves_nothing(session):
    """③ 清空标签库：标签数据两表 + 标签库两表全清（counts 五键齐全）。"""
    _seed(session)
    result = clear_library(session)
    assert result == {
        "pre_asset_tag": 2, "asset_tag": 1, "asset_meme_tag": 0,
        "tag_define": 7, "tag_catalog": 5,
    }
    for model in (PreAssetTag, AssetTag, TagDefine, TagCatalog):
        assert session.query(model).count() == 0
