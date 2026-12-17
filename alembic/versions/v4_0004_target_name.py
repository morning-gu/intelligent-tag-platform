"""为 pre_asset_tag 与 asset_tag 增加可空挂载对象名称快照列 target_name（供角色级标签自描述展示）。"""

import sqlalchemy as sa
from alembic import op

revision = "v4_0004"
down_revision = "v4_0003"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("pre_asset_tag", sa.Column("target_name", sa.Text(), nullable=True))
    op.add_column("asset_tag", sa.Column("target_name", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("asset_tag", "target_name")
    op.drop_column("pre_asset_tag", "target_name")
