"""取消 pre_asset_tag 的部分唯一索引 ux_pre_tag_catalog（v6 泛化值入库前置）。

v6 联网标签流程的泛化值行（`tag_type="val_generalized"`：tag_id 指向库内
泛化标签，candidate_name 落模型给出的实际值）要求同一影片同一 tag_id 下
允许多行（一届颁奖礼产出多个奖项），与 `ux_pre_tag_catalog`
（asset×target×tag_id WHERE tag_id IS NOT NULL）互斥，故删除。

同资产同 tag_id 的去重由应用层兜底：入库侧 `persist._existing` 按
（tag_id×candidate_name）判重，审核侧 merge 在变更前前置检查"已挂"行；
`ux_pre_tag_candidate`（tag_id 为空的候选名唯一）保持不变。

降级注意：按基线原样重建该索引；若库中已存在同影片同挂载点同 tag_id 的
多行（泛化值行），唯一索引重建会失败——先归并/清理重复数据再降级。
"""
import sqlalchemy as sa
from alembic import op

revision = "v4_0005"
down_revision = "v4_0004"
branch_labels = None
depends_on = None


def upgrade():
    # 幂等守卫：本地库曾在合并前自占的 v4_0004 编号下删过该索引，迁移链
    # 重排（v4_0004 归并入库的 target_name 迁移、本迁移顺延为 v4_0005）后
    # 按序执行不能因索引已不存在而失败
    bind = op.get_bind()
    if "ux_pre_tag_catalog" in sa.inspect(bind).get_indexes("pre_asset_tag"):
        op.drop_index("ux_pre_tag_catalog", table_name="pre_asset_tag")


def downgrade():
    # 按基线（v4_0001）原样重建；库中已有同影片同 tag_id 多行时会失败
    op.create_index(
        "ux_pre_tag_catalog", "pre_asset_tag",
        ["asset_id", "target_type", "target_id", "tag_id"],
        unique=True,
        sqlite_where=sa.text("tag_id IS NOT NULL"),
        postgresql_where=sa.text("tag_id IS NOT NULL"),
    )
