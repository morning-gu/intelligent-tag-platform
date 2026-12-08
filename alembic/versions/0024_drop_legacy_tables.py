"""四表收口：删除 7 张历史表与 pre_asset_tag.task_id 列。

数据层重构 Task 14（终态迁移）：生成/评测/导入/账号链路全部切换到
run 磁盘正典、同步导入与配置文件账号后，除四张核心表（tag_catalog /
tag_define / pre_asset_tag / asset_tag）外的全部表失去功能依赖——

- drop 7 表：media_asset / tag_generation_task / tag_quality_evaluation /
  tag_import_task / tag_change_log / user_account / asset_build_task
  （表内数据随表删除，不作迁移——与 0023"清空重开张"的用户确认同口径）；
- drop `pre_asset_tag.task_id` 列（0023 已增 `run_id` 回指，入库行经
  asset_name / run_id 自描述，旧任务链留痕列退役）及其索引
  `idx_pre_tag_task` 与指向 tag_generation_task 的外键。

实现口径：SQLite 的删列带外键必须走 batch（move-and-copy，0023 同款）。
本迁移不传 copy_from，直接反射现表（0023 形态即当前结构）——反射式
batch 会随迁移重建其余索引/外键（0023 用 copy_from 才需要显式补索引，
两种形态各按其待遇），batch 内只做 drop_index + drop_column。PG 分支走
原生 ALTER：外键按 PG 缺省名 `<表>_<列>_fkey` 删除（创建时未命名，
0023 同款）。

downgrade 对称回 0023：按父先子后重建 7 张空表（结构照抄 0023 时刻的
真实 DDL，数据已弃不回填），再给 pre_asset_tag 补回 task_id 列 + 外键 +
索引（反射式 batch 重建，同 upgrade 的实现口径）。

alembic env 在线模式逐连接 `PRAGMA foreign_keys=OFF`，父子顺序在
迁移事务内非硬约束——仍按依赖序书写（子先父后删、父先子后建）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0024"
down_revision: Union[str, Sequence[str], None] = "0023"
branch_labels = None
depends_on = None


def _is_sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def _drop_legacy_tables() -> None:
    """drop 7 张历史表（子先父后；索引随表删除，无需显式 drop）。"""
    op.drop_table("tag_quality_evaluation")
    op.drop_table("asset_build_task")
    op.drop_table("tag_generation_task")
    op.drop_table("media_asset")
    op.drop_table("tag_import_task")
    op.drop_table("tag_change_log")
    op.drop_table("user_account")


def upgrade() -> None:
    # 1) 先摘 pre_asset_tag.task_id（列 + 索引 + 外键一起随 batch 重建消失）
    if _is_sqlite():
        with op.batch_alter_table("pre_asset_tag", recreate="always") as batch_op:
            batch_op.drop_index("idx_pre_tag_task")
            batch_op.drop_column("task_id")
    else:
        op.drop_index("idx_pre_tag_task", table_name="pre_asset_tag")
        # 创建时未命名：PG 缺省名 <表>_<列>_fkey（0023 同款口径）
        op.drop_constraint("pre_asset_tag_task_id_fkey", "pre_asset_tag",
                           type_="foreignkey")
        op.drop_column("pre_asset_tag", "task_id")

    # 2) 再删 7 张历史表（pre_asset_tag 对 tag_generation_task 的外键已随 1) 消失）
    _drop_legacy_tables()


def _create_legacy_tables() -> None:
    """重建 7 张历史表（父先子后；结构照抄 0023 时刻 DDL，空表）。"""
    op.create_table(
        "media_asset",
        sa.Column("asset_id", sa.Text(), nullable=False),
        sa.Column("asset_type", sa.Text(), nullable=False),
        sa.Column("parent_id", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("video_uri", sa.Text(), nullable=True),
        sa.Column("content_json", sa.Text(), nullable=True),
        sa.Column("source", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("asset_type IN ('movie', 'series', 'scene')",
                           name="ck_media_asset_asset_type"),
        sa.ForeignKeyConstraint(["parent_id"], ["media_asset.asset_id"]),
        sa.PrimaryKeyConstraint("asset_id"),
    )
    op.create_index("idx_media_asset_parent", "media_asset", ["parent_id"])
    op.create_index("idx_media_asset_type", "media_asset", ["asset_type"])

    op.create_table(
        "tag_generation_task",
        sa.Column("task_id", sa.Text(), nullable=False),
        sa.Column("asset_id", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("model_version", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("policy_json", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("batch_id", sa.Text(), nullable=True),
        sa.Column("quality_model", sa.Text(), nullable=True),
        sa.CheckConstraint("mode IN ('closed', 'open', 'websearch')",
                           name="ck_tag_gen_task_mode"),
        sa.CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')",
                           name="ck_tag_gen_task_status"),
        sa.ForeignKeyConstraint(["asset_id"], ["media_asset.asset_id"]),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.create_index("idx_gen_task_asset", "tag_generation_task", ["asset_id"])
    op.create_index("idx_gen_task_status", "tag_generation_task", ["status"])
    op.create_index("idx_gen_task_batch", "tag_generation_task", ["batch_id"])

    op.create_table(
        "tag_quality_evaluation",
        sa.Column("task_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("labels", sa.JSON(), nullable=False),
        sa.Column("scores", sa.JSON(), nullable=False),
        sa.Column("content_json", sa.Text(), nullable=True),
        sa.Column("frame_paths", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'partial', "
            "'failed', 'not_needed')",
            name="ck_tag_quality_status"),
        sa.ForeignKeyConstraint(["task_id"], ["tag_generation_task.task_id"]),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.create_index("idx_tag_quality_status", "tag_quality_evaluation",
                    ["status"])

    op.create_table(
        "asset_build_task",
        sa.Column("task_id", sa.Text(), nullable=False),
        sa.Column("asset_id", sa.Text(), nullable=False),
        sa.Column("movie_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("total_scenes", sa.Integer(), nullable=False,
                  server_default=sa.text("0")),
        sa.Column("done_scenes", sa.Integer(), nullable=False,
                  server_default=sa.text("0")),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_asset_build_task_status"),
        sa.ForeignKeyConstraint(["asset_id"], ["media_asset.asset_id"]),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.create_index("idx_build_task_asset", "asset_build_task", ["asset_id"])
    op.create_index("idx_build_task_status", "asset_build_task", ["status"])

    op.create_table(
        "tag_import_task",
        sa.Column("task_id", sa.Text(), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("result_summary", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('processing', 'completed', 'failed', 'revoked')",
            name="ck_tag_import_task_status"),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.create_index("idx_import_task_status", "tag_import_task", ["status"])

    op.create_table(
        "tag_change_log",
        sa.Column("log_id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("before_json", sa.Text(), nullable=True),
        sa.Column("after_json", sa.Text(), nullable=True),
        sa.Column("operator", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("task_id", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "action IN ('create', 'update', 'merge', 'deprecate', "
            "'import', 'delete')",
            name="ck_tag_change_log_action"),
        sa.PrimaryKeyConstraint("log_id"),
    )
    op.create_index("idx_change_log_tag", "tag_change_log", ["tag_id"])
    op.create_index("idx_change_log_task", "tag_change_log", ["task_id"])

    op.create_table(
        "user_account",
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("username", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("user_id"),
        sa.UniqueConstraint("username"),
    )


def _restore_task_id_column() -> None:
    """pre_asset_tag 补回 task_id 列 + 外键 + 索引（照抄 0023 形态）。"""
    if _is_sqlite():
        # 反射式 batch 重建：add_column + FK 一并在重建表上生效，其余
        # 索引/外键随反射保留；task_id 索引在 batch 外补建
        with op.batch_alter_table("pre_asset_tag", recreate="always") as batch_op:
            batch_op.add_column(sa.Column("task_id", sa.Text(), nullable=True))
            batch_op.create_foreign_key(
                "pre_asset_tag_task_id_fkey", "tag_generation_task",
                ["task_id"], ["task_id"])
        op.create_index("idx_pre_tag_task", "pre_asset_tag", ["task_id"])
    else:
        op.add_column("pre_asset_tag",
                      sa.Column("task_id", sa.Text(), nullable=True))
        op.create_foreign_key(
            "pre_asset_tag_task_id_fkey", "pre_asset_tag",
            "tag_generation_task", ["task_id"], ["task_id"])
        op.create_index("idx_pre_tag_task", "pre_asset_tag", ["task_id"])


def downgrade() -> None:
    # 1) 先重建 7 张历史表（父先子后；pre_asset_tag 的外键目标须先存在）
    _create_legacy_tables()

    # 2) 再补回 pre_asset_tag.task_id（列 + 外键 + 索引）
    _restore_task_id_column()
