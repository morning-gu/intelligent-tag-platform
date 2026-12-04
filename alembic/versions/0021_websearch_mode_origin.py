"""放开 tag_generation_task.mode 与 pre_asset_tag.origin 的取值，容纳 websearch。

Revision ID: 0021
Revises: 0020

第三种生成模式「联网搜索」（mode = origin = 'websearch'）需要两张表的 CHECK
约束放行新取值：任务表 `ck_tag_gen_task_mode` 与候选表 `ck_pre_tag_origin`。
SQLite 改不了既有 CHECK，按 0019 的表重建套路处理（PRAGMA foreign_keys=OFF
→ 建 _new → INSERT … SELECT → drop → rename → 重建索引）。数据逐列照搬，
无归一逻辑——两个约束都只是枚举加宽，历史值一定合法。pre_asset_tag 重建时
需带上 0020 已增的 candidate_provenance_json 列，否则该列会在重建中丢失。

downgrade 回到 0020 的两值约束；若库里已有 websearch 行，降级前必须先处理
（否则重建时 CHECK 直接失败），因此这里先显式删除这些行再重建——与 upgrade
的"只加宽不改数据"形成明确对称的取舍：降级即放弃该模式的全部产出。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0021"
down_revision: Union[str, Sequence[str], None] = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("PRAGMA foreign_keys=OFF")

    # ---- tag_generation_task：mode 三值 ----
    op.create_table(
        "_tag_generation_task_new",
        sa.Column("task_id", sa.Text(), nullable=False),
        sa.Column("asset_id", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("model_version", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("policy_json", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("batch_id", sa.Text(), nullable=True),
        sa.Column("quality_model", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "mode IN ('closed', 'open', 'websearch')",
            name="ck_tag_gen_task_mode",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_tag_gen_task_status",
        ),
        sa.ForeignKeyConstraint(["asset_id"], ["media_asset.asset_id"]),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.execute(
        "INSERT INTO _tag_generation_task_new (task_id, asset_id, mode, "
        "model_version, prompt_version, policy_json, status, error, created_at, "
        "finished_at, batch_id, quality_model) "
        "SELECT task_id, asset_id, mode, model_version, prompt_version, "
        "policy_json, status, error, created_at, finished_at, batch_id, "
        "quality_model FROM tag_generation_task"
    )
    op.drop_table("tag_generation_task")
    op.rename_table("_tag_generation_task_new", "tag_generation_task")
    op.create_index("idx_gen_task_asset", "tag_generation_task", ["asset_id"])
    op.create_index("idx_gen_task_status", "tag_generation_task", ["status"])
    op.create_index("idx_gen_task_batch", "tag_generation_task", ["batch_id"])

    # ---- pre_asset_tag：origin 三值 ----
    op.create_table(
        "_pre_asset_tag_new",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("asset_id", sa.Text(), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=False,
                  server_default="content"),
        sa.Column("target_id", sa.Text(), nullable=False),
        sa.Column("tag_id", sa.Text(), nullable=True),
        sa.Column("candidate_name", sa.Text(), nullable=True),
        sa.Column("candidate_dir_id", sa.Text(), nullable=True),
        sa.Column("candidate_description", sa.Text(), nullable=True),
        sa.Column("candidate_alias", sa.Text(), nullable=True),
        sa.Column("candidate_provenance_json", sa.Text(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("relevance_score", sa.Float(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("evidence_json", sa.Text(), nullable=True),
        sa.Column("task_id", sa.Text(), nullable=True),
        sa.Column("review_status", sa.Text(), nullable=False,
                  server_default="pending"),
        sa.Column("reviewer_id", sa.Text(), nullable=True),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "target_type IN ('content', 'scene', 'character')",
            name="ck_pre_tag_target_type",
        ),
        sa.CheckConstraint(
            "origin IN ('closed', 'open', 'websearch')",
            name="ck_pre_tag_origin",
        ),
        sa.CheckConstraint(
            "review_status IN ('pending', 'approved', 'rejected')",
            name="ck_pre_tag_review_status",
        ),
        sa.ForeignKeyConstraint(["asset_id"], ["media_asset.asset_id"]),
        sa.ForeignKeyConstraint(["tag_id"], ["tag_define.tag_id"]),
        sa.ForeignKeyConstraint(["candidate_dir_id"], ["tag_catalog.dir_id"]),
        sa.ForeignKeyConstraint(["task_id"],
                                ["tag_generation_task.task_id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.execute(
        "INSERT INTO _pre_asset_tag_new (id, asset_id, target_type, target_id, "
        "tag_id, candidate_name, candidate_dir_id, candidate_description, "
        "candidate_alias, candidate_provenance_json, origin, relevance_score, "
        "confidence, evidence_json, task_id, review_status, reviewer_id, "
        "review_comment, created_at, updated_at) "
        "SELECT id, asset_id, target_type, target_id, tag_id, candidate_name, "
        "candidate_dir_id, candidate_description, candidate_alias, "
        "candidate_provenance_json, origin, relevance_score, confidence, "
        "evidence_json, task_id, review_status, reviewer_id, review_comment, "
        "created_at, updated_at FROM pre_asset_tag"
    )
    op.drop_table("pre_asset_tag")
    op.rename_table("_pre_asset_tag_new", "pre_asset_tag")
    op.create_index("idx_pre_tag_asset", "pre_asset_tag", ["asset_id"])
    op.create_index("idx_pre_tag_task", "pre_asset_tag", ["task_id"])
    op.create_index("idx_pre_tag_review", "pre_asset_tag", ["review_status"])
    op.create_index(
        "ux_pre_tag_catalog", "pre_asset_tag",
        ["asset_id", "target_type", "target_id", "tag_id"],
        unique=True, sqlite_where=sa.text("tag_id IS NOT NULL"),
    )
    op.create_index(
        "ux_pre_tag_candidate", "pre_asset_tag",
        ["asset_id", "target_type", "target_id", "candidate_name"],
        unique=True,
        sqlite_where=sa.text("tag_id IS NULL AND candidate_name IS NOT NULL"),
    )

    op.execute("PRAGMA foreign_keys=ON")


def downgrade() -> None:
    op.execute("PRAGMA foreign_keys=OFF")

    # 降级即放弃该模式产出：两值约束装不下 websearch 行
    op.execute("DELETE FROM pre_asset_tag WHERE origin = 'websearch'")
    op.execute("DELETE FROM tag_generation_task WHERE mode = 'websearch'")

    # ---- tag_generation_task：mode 回两值 ----
    op.create_table(
        "_tag_generation_task_old",
        sa.Column("task_id", sa.Text(), nullable=False),
        sa.Column("asset_id", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("model_version", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("policy_json", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("batch_id", sa.Text(), nullable=True),
        sa.Column("quality_model", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "mode IN ('closed', 'open')", name="ck_tag_gen_task_mode"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_tag_gen_task_status",
        ),
        sa.ForeignKeyConstraint(["asset_id"], ["media_asset.asset_id"]),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.execute(
        "INSERT INTO _tag_generation_task_old (task_id, asset_id, mode, "
        "model_version, prompt_version, policy_json, status, error, created_at, "
        "finished_at, batch_id, quality_model) "
        "SELECT task_id, asset_id, mode, model_version, prompt_version, "
        "policy_json, status, error, created_at, finished_at, batch_id, "
        "quality_model FROM tag_generation_task"
    )
    op.drop_table("tag_generation_task")
    op.rename_table("_tag_generation_task_old", "tag_generation_task")
    op.create_index("idx_gen_task_asset", "tag_generation_task", ["asset_id"])
    op.create_index("idx_gen_task_status", "tag_generation_task", ["status"])
    op.create_index("idx_gen_task_batch", "tag_generation_task", ["batch_id"])

    # ---- pre_asset_tag：origin 回两值 ----
    op.create_table(
        "_pre_asset_tag_old",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("asset_id", sa.Text(), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=False,
                  server_default="content"),
        sa.Column("target_id", sa.Text(), nullable=False),
        sa.Column("tag_id", sa.Text(), nullable=True),
        sa.Column("candidate_name", sa.Text(), nullable=True),
        sa.Column("candidate_dir_id", sa.Text(), nullable=True),
        sa.Column("candidate_description", sa.Text(), nullable=True),
        sa.Column("candidate_alias", sa.Text(), nullable=True),
        sa.Column("candidate_provenance_json", sa.Text(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("relevance_score", sa.Float(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("evidence_json", sa.Text(), nullable=True),
        sa.Column("task_id", sa.Text(), nullable=True),
        sa.Column("review_status", sa.Text(), nullable=False,
                  server_default="pending"),
        sa.Column("reviewer_id", sa.Text(), nullable=True),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "target_type IN ('content', 'scene', 'character')",
            name="ck_pre_tag_target_type",
        ),
        sa.CheckConstraint(
            "origin IN ('closed', 'open')", name="ck_pre_tag_origin"),
        sa.CheckConstraint(
            "review_status IN ('pending', 'approved', 'rejected')",
            name="ck_pre_tag_review_status",
        ),
        sa.ForeignKeyConstraint(["asset_id"], ["media_asset.asset_id"]),
        sa.ForeignKeyConstraint(["tag_id"], ["tag_define.tag_id"]),
        sa.ForeignKeyConstraint(["candidate_dir_id"], ["tag_catalog.dir_id"]),
        sa.ForeignKeyConstraint(["task_id"],
                                ["tag_generation_task.task_id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.execute(
        "INSERT INTO _pre_asset_tag_old (id, asset_id, target_type, target_id, "
        "tag_id, candidate_name, candidate_dir_id, candidate_description, "
        "candidate_alias, candidate_provenance_json, origin, relevance_score, "
        "confidence, evidence_json, task_id, review_status, reviewer_id, "
        "review_comment, created_at, updated_at) "
        "SELECT id, asset_id, target_type, target_id, tag_id, candidate_name, "
        "candidate_dir_id, candidate_description, candidate_alias, "
        "candidate_provenance_json, origin, relevance_score, confidence, "
        "evidence_json, task_id, review_status, reviewer_id, review_comment, "
        "created_at, updated_at FROM pre_asset_tag"
    )
    op.drop_table("pre_asset_tag")
    op.rename_table("_pre_asset_tag_old", "pre_asset_tag")
    op.create_index("idx_pre_tag_asset", "pre_asset_tag", ["asset_id"])
    op.create_index("idx_pre_tag_task", "pre_asset_tag", ["task_id"])
    op.create_index("idx_pre_tag_review", "pre_asset_tag", ["review_status"])
    op.create_index(
        "ux_pre_tag_catalog", "pre_asset_tag",
        ["asset_id", "target_type", "target_id", "tag_id"],
        unique=True, sqlite_where=sa.text("tag_id IS NOT NULL"),
    )
    op.create_index(
        "ux_pre_tag_candidate", "pre_asset_tag",
        ["asset_id", "target_type", "target_id", "candidate_name"],
        unique=True,
        sqlite_where=sa.text("tag_id IS NULL AND candidate_name IS NOT NULL"),
    )

    op.execute("PRAGMA foreign_keys=ON")