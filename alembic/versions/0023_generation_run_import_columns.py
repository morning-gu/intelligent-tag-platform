"""生成入库列与外键解除：pre_asset_tag / asset_tag 脱钩 media_asset。

Revision ID: 0023
Revises: 0022

数据层重构 Task 6：生成结果改为 run 目录正典 + 入库仓储（T7 切换），
入库行不再要求 media_asset 资产行先存在（run 消费数据集资产，DB 侧无
对应行）：

- `pre_asset_tag` 增 `asset_name`（资产名快照）/ `run_id`（run 回指）两列
  （nullable）；
- 两表 `asset_id` 去 media_asset 外键（普通 Text）——行经 asset_name /
  run_id 自描述资产；其余外键（tag_id → tag_define、candidate_dir_id →
  tag_catalog、task_id → tag_generation_task）保留，`task_id` 列保留
  （T14 / 0024 删除）；
- 两表清空重开张（用户已确认：旧任务链数据不作迁移，T7 起以 run 为
  正典重新积累）；
- partial 唯一索引 `ux_pre_tag_catalog` / `ux_pre_tag_candidate` 重建并补
  `postgresql_where`（与 `sqlite_where` 同谓词——pg 挂点的静态保证，
  sqlite 行为零变化）。

实现口径：SQLite 的外键变更必须走 batch（move-and-copy）——`copy_from`
直接给出重建目标结构（**不含 asset_id 外键**、带上其余约束），这是删除
无外键名的旧约束的文档化做法；`recreate="always"` 强制重建（仅
add_column 在 sqlite 是原生 ALTER，不触发重建）。copy_from 不带索引
定义，两表索引在重建后显式重建（与模型的双方言声明对齐）。PG 分支走
原生 ALTER：外键按 PG 缺省名 `<表>_<列>_fkey` 删除（创建时未命名）。

downgrade 对称回 0022：清空两表（升级已清，防御性再清）、去两列、
恢复 asset_id 外键；数据已弃，不做回填。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0023"
down_revision: Union[str, Sequence[str], None] = "0022"
branch_labels = None
depends_on = None

# partial 唯一索引的谓词（sqlite / postgresql 同谓词双写）
_CATALOG_WHERE = "tag_id IS NOT NULL"
_CANDIDATE_WHERE = "tag_id IS NULL AND candidate_name IS NOT NULL"


def _is_sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


# ---- 表结构字面量（copy_from 用；迁移文件自包含，不 import 活代码） ----


def _pre_asset_tag_source(with_asset_fk: bool, with_run_columns: bool) -> sa.Table:
    """pre_asset_tag 的 copy_from 结构。

    `with_asset_fk`：False = 升级（重建出的新表不带该外键）；
    True = 降级（结构里带上外键，重建即恢复）。
    """
    columns = [
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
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
    ]
    if with_run_columns:
        columns.append(sa.Column("asset_name", sa.Text(), nullable=True))
        columns.append(sa.Column("run_id", sa.Text(), nullable=True))
    columns.extend([
        sa.Column("review_status", sa.Text(), nullable=False,
                  server_default="pending"),
        sa.Column("reviewer_id", sa.Text(), nullable=True),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    ])
    constraints: list = [
        sa.CheckConstraint(
            "target_type IN ('content', 'scene', 'character')",
            name="ck_pre_tag_target_type"),
        sa.CheckConstraint(
            "origin IN ('closed', 'open', 'websearch')",
            name="ck_pre_tag_origin"),
        sa.CheckConstraint(
            "review_status IN ('pending', 'approved', 'rejected')",
            name="ck_pre_tag_review_status"),
        sa.ForeignKeyConstraint(["tag_id"], ["tag_define.tag_id"]),
        sa.ForeignKeyConstraint(["candidate_dir_id"], ["tag_catalog.dir_id"]),
        sa.ForeignKeyConstraint(["task_id"], ["tag_generation_task.task_id"]),
    ]
    if with_asset_fk:
        constraints.append(
            sa.ForeignKeyConstraint(["asset_id"], ["media_asset.asset_id"]))
    return sa.Table("pre_asset_tag", sa.MetaData(), *columns, *constraints)


def _asset_tag_source(with_asset_fk: bool) -> sa.Table:
    """asset_tag 的 copy_from 结构（with_asset_fk 语义同上）。"""
    constraints: list = [
        sa.CheckConstraint(
            "target_type IN ('content', 'scene', 'character')"),
        sa.ForeignKeyConstraint(["tag_id"], ["tag_define.tag_id"]),
        sa.UniqueConstraint(
            "asset_id", "target_type", "target_id", "tag_id", "tag_name",
            name="ux_asset_tag"),
    ]
    if with_asset_fk:
        constraints.append(
            sa.ForeignKeyConstraint(["asset_id"], ["media_asset.asset_id"]))
    return sa.Table(
        "asset_tag", sa.MetaData(),
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("asset_id", sa.Text(), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=False,
                  server_default="content"),
        sa.Column("target_id", sa.Text(), nullable=False),
        sa.Column("tag_id", sa.Text(), nullable=False),
        sa.Column("tag_name", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        *constraints,
    )


# ---- 索引重建（copy_from 不带索引：batch 重建后全部显式补回） ----


def _create_pre_indexes() -> None:
    op.create_index("idx_pre_tag_asset", "pre_asset_tag", ["asset_id"])
    op.create_index("idx_pre_tag_task", "pre_asset_tag", ["task_id"])
    op.create_index("idx_pre_tag_review", "pre_asset_tag", ["review_status"])
    op.create_index(
        "ux_pre_tag_catalog", "pre_asset_tag",
        ["asset_id", "target_type", "target_id", "tag_id"],
        unique=True,
        sqlite_where=sa.text(_CATALOG_WHERE),
        postgresql_where=sa.text(_CATALOG_WHERE),
    )
    op.create_index(
        "ux_pre_tag_candidate", "pre_asset_tag",
        ["asset_id", "target_type", "target_id", "candidate_name"],
        unique=True,
        sqlite_where=sa.text(_CANDIDATE_WHERE),
        postgresql_where=sa.text(_CANDIDATE_WHERE),
    )


def _create_asset_tag_indexes() -> None:
    op.create_index("idx_asset_tag_asset", "asset_tag", ["asset_id"])
    op.create_index("idx_asset_tag_tag", "asset_tag", ["tag_id"])


def upgrade() -> None:
    # 清空重开张（用户已确认：旧任务链数据不作迁移）
    op.execute("DELETE FROM pre_asset_tag")
    op.execute("DELETE FROM asset_tag")

    if _is_sqlite():
        # batch 重建（recreate="always"：add_column 在 sqlite 是原生 ALTER，
        # 不强制重建，必须显式指定）；copy_from 不声明 asset_id 外键即达成删除
        with op.batch_alter_table(
                "pre_asset_tag",
                copy_from=_pre_asset_tag_source(
                    with_asset_fk=False, with_run_columns=False),
                recreate="always") as batch_op:
            batch_op.add_column(sa.Column("asset_name", sa.Text(),
                                          nullable=True))
            batch_op.add_column(sa.Column("run_id", sa.Text(), nullable=True))
        with op.batch_alter_table(
                "asset_tag",
                copy_from=_asset_tag_source(with_asset_fk=False),
                recreate="always"):
            pass  # 无列变更：整表替换只为去 asset_id 外键
        _create_pre_indexes()
        _create_asset_tag_indexes()
    else:
        op.add_column("pre_asset_tag",
                      sa.Column("asset_name", sa.Text(), nullable=True))
        op.add_column("pre_asset_tag",
                      sa.Column("run_id", sa.Text(), nullable=True))
        # 创建时未命名：PG 缺省名 <表>_<列>_fkey
        op.drop_constraint("pre_asset_tag_asset_id_fkey", "pre_asset_tag",
                           type_="foreignkey")
        op.drop_constraint("asset_tag_asset_id_fkey", "asset_tag",
                           type_="foreignkey")
        # partial 唯一索引补 postgresql_where（其余普通索引不受影响）
        op.drop_index("ux_pre_tag_catalog", table_name="pre_asset_tag")
        op.drop_index("ux_pre_tag_candidate", table_name="pre_asset_tag")
        _create_pre_indexes()


def downgrade() -> None:
    # 升级已清空两表；防御性再清（head 期间新写入的行不满足恢复后的外键）
    op.execute("DELETE FROM pre_asset_tag")
    op.execute("DELETE FROM asset_tag")

    if _is_sqlite():
        # copy_from 带上 asset_id 外键即恢复 0022 形态；drop_column 去两列
        with op.batch_alter_table(
                "pre_asset_tag",
                copy_from=_pre_asset_tag_source(
                    with_asset_fk=True, with_run_columns=True),
                recreate="always") as batch_op:
            batch_op.drop_column("asset_name")
            batch_op.drop_column("run_id")
        with op.batch_alter_table(
                "asset_tag",
                copy_from=_asset_tag_source(with_asset_fk=True),
                recreate="always"):
            pass  # 无列变更：整表替换只为恢复 asset_id 外键
        _create_pre_indexes()
        _create_asset_tag_indexes()
    else:
        op.drop_column("pre_asset_tag", "asset_name")
        op.drop_column("pre_asset_tag", "run_id")
        op.create_foreign_key(
            "pre_asset_tag_asset_id_fkey", "pre_asset_tag", "media_asset",
            ["asset_id"], ["asset_id"])
        op.create_foreign_key(
            "asset_tag_asset_id_fkey", "asset_tag", "media_asset",
            ["asset_id"], ["asset_id"])
        # 索引重建沿用双方言声明（谓词与 0022 的 sqlite_where 逐字相同：
        # sqlite DDL 不变；pg 上 WHERE 子句即原 sqlite_where 谓词，语义等价）
        op.drop_index("ux_pre_tag_catalog", table_name="pre_asset_tag")
        op.drop_index("ux_pre_tag_candidate", table_name="pre_asset_tag")
        _create_pre_indexes()
