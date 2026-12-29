"""Replace pre_asset_tag evidence storage with the review detail projection."""

import sqlalchemy as sa
from alembic import op

revision = "v4_0006"
down_revision = "v4_0005"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("pre_asset_tag", sa.Column("detail_json", sa.Text(), nullable=True))
    op.drop_column("pre_asset_tag", "evidence_json")


def downgrade():
    op.add_column("pre_asset_tag", sa.Column("evidence_json", sa.Text(), nullable=True))
    op.drop_column("pre_asset_tag", "detail_json")
