"""影片独立热梗正式挂载。"""
import sqlalchemy as sa
from alembic import op

revision = "v4_0002"
down_revision = "v4_0001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "asset_meme_tag",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("asset_id", sa.Text, nullable=False),
        sa.Column("dir_name", sa.Text, nullable=False, server_default="热梗"),
        sa.Column("target_type", sa.Text, nullable=False, server_default="content"),
        sa.Column("target_id", sa.Text, nullable=False),
        sa.Column("tag_name", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("evidence_json", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=True),
        sa.Column("updated_at", sa.DateTime, nullable=True),
        sa.CheckConstraint("target_type IN ('content', 'scene')", name="ck_asset_meme_tag_target_type"),
        sa.UniqueConstraint("asset_id", "target_type", "target_id", "tag_name", name="ux_asset_meme_tag"),
    )
    op.create_index("idx_asset_meme_tag_asset", "asset_meme_tag", ["asset_id"])


def downgrade():
    op.drop_table("asset_meme_tag")
