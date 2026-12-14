"""预存影视资产剧情梗概向量表（供开放生成在线相似影片参考检索复用）。"""
import sqlalchemy as sa
from alembic import op

revision = "v4_0003"
down_revision = "v4_0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "asset_summary_embedding",
        sa.Column("asset_id", sa.Text, primary_key=True),
        sa.Column("summary_sha256", sa.Text, nullable=False),
        sa.Column("embedding_model", sa.Text, nullable=False),
        sa.Column("embedding", sa.LargeBinary, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=True),
    )


def downgrade():
    op.drop_table("asset_summary_embedding")
