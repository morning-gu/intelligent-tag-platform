"""v4 链唯一起点：从 ORM 模型生成的四表基线（Gauss 后端 Task 3）。

迁移链清零：0001–0024 共 24 步历史链（含 v1→v2 重建、任务/账号/审计
表的生灭、四表收口）已整体删除——那些演进过程对既有库的兼容价值随
"删库重建"口径归零（dev 流程删库重跑 `alembic upgrade head`，runbook
另记）。新链只有本条基线：

- `revision = "v4_0001"`、`down_revision = None`：链上唯一起点，
  空 `upgrade head` 一步建全 4 张核心表（tag_catalog / tag_define /
  pre_asset_tag / asset_tag），与 `models.Base.metadata` 逐列对齐；
  `ck_tag_catalog_dir_type` 含 `dir_online`（联网搜索来源目录，
  2026-12-09 并入基线——改历史=显式删库，与链清零纪律同口径）；
- 既有 `alembic_version=0024` 的旧库与本链不兼容（版本号对不上即
  拒绝），按删库重建口径处理——不做 stamp 假装等价（历史链的表
  结构虽有 DDL 差异小到可 stamp，但保留"改历史=显式删库"的纪律）。

实现口径：alembic autogenerate 对空库生成（models → DDL），再手工
收口——文件自包含字面量（不 import 活代码，仓库约定）；建表按
父先子后（tag_catalog → tag_define → asset_tag → pre_asset_tag，
PG 建外键要求父表已存在）；partial 唯一索引 `ux_pre_tag_catalog` /
`ux_pre_tag_candidate` 同时带 `sqlite_where` 与 `postgresql_where`
（同一谓词双方言，Gauss 上静态生效，SQLite 上 DDL 带 WHERE——
0023 同款口径）。

downgrade 按子先父后（asset_tag → pre_asset_tag → tag_define →
tag_catalog）整表删除；索引/约束随表消失，无需逐个 drop（0024
同款口径）。基线不是演进链的一环，downgrade 只服务"回到空库重来"
的排练场景。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "v4_0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tag_catalog",
        sa.Column("dir_id", sa.Text(), nullable=False),
        sa.Column("dir_name", sa.Text(), nullable=False),
        sa.Column("dir_type", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("parent_id", sa.Text(), nullable=True),
        sa.Column("aliases", sa.Text(), nullable=True),
        sa.Column("applicable_scope", sa.Text(), server_default="content",
                  nullable=True),
        sa.Column("embedding", sa.LargeBinary(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "dir_type IN ('dir_static', 'dir_dynamic', 'dir_asset', 'dir_online')",
            name="ck_tag_catalog_dir_type"),
        sa.CheckConstraint(
            "applicable_scope IN ('content', 'scene', 'character')",
            name="ck_tag_catalog_applicable_scope"),
        sa.ForeignKeyConstraint(["parent_id"], ["tag_catalog.dir_id"]),
        sa.PrimaryKeyConstraint("dir_id"),
        sa.UniqueConstraint("parent_id", "dir_name",
                            name="ux_tag_catalog_parent_name"),
    )
    op.create_index("idx_tag_catalog_type", "tag_catalog", ["dir_type"])
    op.create_index("idx_tag_catalog_scope", "tag_catalog",
                    ["applicable_scope"])

    op.create_table(
        "tag_define",
        sa.Column("tag_id", sa.Text(), nullable=False),
        sa.Column("tag_name", sa.Text(), nullable=False),
        sa.Column("tag_type", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("dir_id", sa.Text(), nullable=False),
        sa.Column("aliases", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default="active",
                  nullable=True),
        sa.Column("embedding", sa.LargeBinary(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "tag_type IN ('val_fixed', 'val_generalized')",
            name="ck_tag_define_tag_type"),
        sa.CheckConstraint("status IN ('active', 'deprecated')",
                           name="ck_tag_define_status"),
        sa.ForeignKeyConstraint(["dir_id"], ["tag_catalog.dir_id"]),
        sa.PrimaryKeyConstraint("tag_id"),
        sa.UniqueConstraint("dir_id", "tag_name",
                            name="ux_tag_define_dir_name"),
    )
    op.create_index("idx_tag_define_dir", "tag_define", ["dir_id"])
    op.create_index("idx_tag_define_status", "tag_define", ["status"])

    op.create_table(
        "asset_tag",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("asset_id", sa.Text(), nullable=False),
        sa.Column("target_type", sa.Text(), server_default="content",
                  nullable=False),
        sa.Column("target_id", sa.Text(), nullable=False),
        sa.Column("tag_id", sa.Text(), nullable=False),
        sa.Column("tag_name", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "target_type IN ('content', 'scene', 'character')",
            name="ck_asset_tag_target_type"),
        sa.ForeignKeyConstraint(["tag_id"], ["tag_define.tag_id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("asset_id", "target_type", "target_id", "tag_id",
                            "tag_name", name="ux_asset_tag"),
    )
    op.create_index("idx_asset_tag_asset", "asset_tag", ["asset_id"])
    op.create_index("idx_asset_tag_tag", "asset_tag", ["tag_id"])

    op.create_table(
        "pre_asset_tag",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("asset_id", sa.Text(), nullable=False),
        sa.Column("asset_name", sa.Text(), nullable=True),
        sa.Column("target_type", sa.Text(), server_default="content",
                  nullable=False),
        sa.Column("target_id", sa.Text(), nullable=False),
        sa.Column("tag_id", sa.Text(), nullable=True),
        sa.Column("candidate_name", sa.Text(), nullable=True),
        sa.Column("candidate_dir_id", sa.Text(), nullable=True),
        sa.Column("candidate_description", sa.Text(), nullable=True),
        sa.Column("candidate_alias", sa.Text(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("relevance_score", sa.REAL(), nullable=True),
        sa.Column("confidence", sa.REAL(), nullable=True),
        sa.Column("evidence_json", sa.Text(), nullable=True),
        sa.Column("candidate_provenance_json", sa.Text(), nullable=True),
        sa.Column("run_id", sa.Text(), nullable=True),
        sa.Column("review_status", sa.Text(), server_default="pending",
                  nullable=False),
        sa.Column("reviewer_id", sa.Text(), nullable=True),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "target_type IN ('content', 'scene', 'character')",
            name="ck_pre_tag_target_type"),
        sa.CheckConstraint("origin IN ('closed', 'open', 'websearch')",
                           name="ck_pre_tag_origin"),
        sa.CheckConstraint(
            "review_status IN ('pending', 'approved', 'rejected')",
            name="ck_pre_tag_review_status"),
        sa.ForeignKeyConstraint(["candidate_dir_id"],
                                ["tag_catalog.dir_id"]),
        sa.ForeignKeyConstraint(["tag_id"], ["tag_define.tag_id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_pre_tag_asset", "pre_asset_tag", ["asset_id"])
    op.create_index("idx_pre_tag_review", "pre_asset_tag",
                    ["review_status"])
    op.create_index(
        "ux_pre_tag_catalog", "pre_asset_tag",
        ["asset_id", "target_type", "target_id", "tag_id"],
        unique=True,
        sqlite_where=sa.text("tag_id IS NOT NULL"),
        postgresql_where=sa.text("tag_id IS NOT NULL"),
    )
    op.create_index(
        "ux_pre_tag_candidate", "pre_asset_tag",
        ["asset_id", "target_type", "target_id", "candidate_name"],
        unique=True,
        sqlite_where=sa.text("tag_id IS NULL AND candidate_name IS NOT NULL"),
        postgresql_where=sa.text(
            "tag_id IS NULL AND candidate_name IS NOT NULL"),
    )


def downgrade() -> None:
    # 子先父后（PG drop 外键父表需子表先删）；索引/约束随表消失
    op.drop_table("asset_tag")
    op.drop_table("pre_asset_tag")
    op.drop_table("tag_define")
    op.drop_table("tag_catalog")
