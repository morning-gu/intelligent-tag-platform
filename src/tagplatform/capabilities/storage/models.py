"""通用标签库、待审行、正式挂载和影片独立热梗。"""

from datetime import datetime

from sqlalchemy import (
    REAL,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """全平台 ORM 基类；metadata 供 alembic autogenerate 使用。"""


class TagCatalog(Base):
    """标签目录（v2）：目录树节点，标签定义见 `TagDefine`。

    与 main 分支的 v2 schema 逐字对齐（v2 重建时从 v1 混合表切换过来）：
    `dir_type` 区分静态/动态目录（含元数据与联网搜索来源），`applicable_scope` 声明该目录的挂载粒度
    （content / scene / character），`parent_id` 自引用构成目录树。
    标签本体在 `tag_define`，`pre_asset_tag.candidate_dir_id` 指这里的 dir_id。
    """

    __tablename__ = "tag_catalog"

    __table_args__ = (
        CheckConstraint(
            "dir_type IN ('dir_static', 'dir_dynamic', 'dir_asset', 'dir_online')",
            name="ck_tag_catalog_dir_type",
        ),
        CheckConstraint(
            "applicable_scope IN ('content', 'scene', 'character')",
            name="ck_tag_catalog_applicable_scope",
        ),
        UniqueConstraint("parent_id", "dir_name", name="ux_tag_catalog_parent_name"),
        Index("idx_tag_catalog_type", "dir_type"),
        Index("idx_tag_catalog_scope", "applicable_scope"),
    )

    dir_id: Mapped[str] = mapped_column(Text, primary_key=True)
    dir_name: Mapped[str] = mapped_column(Text, nullable=False)
    # 取值 dir_static|dir_dynamic|dir_asset|dir_online（元数据/联网搜索
    # 来源目录，扩充语义同 dir_dynamic）
    dir_type: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("tag_catalog.dir_id"), nullable=True
    )
    # JSON 数组字符串，由服务层序列化
    aliases: Mapped[str | None] = mapped_column(Text, nullable=True)
    applicable_scope: Mapped[str | None] = mapped_column(
        Text, nullable=True, server_default="content"
    )
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TagDefine(Base):
    """标签定义（v2）：挂在目录下的标签本体，`pre_asset_tag.tag_id` 指这里。

    `tag_type` 区分 val_fixed（固定值标签）/ val_generalized（预留：同标签可挂
    多个实际值，如"执行导演→张三"）；`status` 支持 active/deprecated 软下架；
    (dir_id, tag_name) 唯一，与 main 的 `ux_tag_define_dir_name` 对齐。
    """

    __tablename__ = "tag_define"

    __table_args__ = (
        CheckConstraint(
            "tag_type IN ('val_fixed', 'val_generalized')",
            name="ck_tag_define_tag_type",
        ),
        CheckConstraint(
            "status IN ('active', 'deprecated')", name="ck_tag_define_status"
        ),
        UniqueConstraint("dir_id", "tag_name", name="ux_tag_define_dir_name"),
        Index("idx_tag_define_dir", "dir_id"),
        Index("idx_tag_define_status", "status"),
    )

    tag_id: Mapped[str] = mapped_column(Text, primary_key=True)
    tag_name: Mapped[str] = mapped_column(Text, nullable=False)
    # 取值 val_fixed|val_generalized
    tag_type: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    dir_id: Mapped[str] = mapped_column(
        Text, ForeignKey("tag_catalog.dir_id"), nullable=False
    )
    aliases: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str | None] = mapped_column(
        Text, nullable=True, server_default="active"
    )
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class PreAssetTag(Base):
    """待审核标签：生成结果 + 审核队列（asset×tag 去重，每资产每标签一行）。

    - `origin` 记录产出来源（closed/open/websearch），不可变；
    - `tag_id` 有值 = 命中库内标签（closed 全量；open 的重复项合入时赋值）；
    - `tag_id` 为空 + `candidate_name` 有值 = 库外新词，审核通过后由合入流程
      补 `tag_id` / `candidate_dir_id`；
    - `target_type/target_id` 显式挂载粒度，本期只写 content（= asset_id），
      scene/character 为结构预留（取 `content_json` 里的 scene_id/character_id）；
    - `asset_id` 为普通 Text（0023 起无资产行外键）：run 正典链路（T7）的
      入库行来自数据集资产——资产标识经 `asset_name` 快照与 `run_id`
      回指自描述（旧任务链的 `task_id` 列已删除，v4_0001 基线不含）。

    v2 的 `tag_id` 外键目标是 `tag_define`、`candidate_dir_id` 指向
    `tag_catalog`(目录表)；标签库已从 v1 的 `tag_catalog` 单表拆成
    `tag_catalog` + `tag_define`（v2 重建）。
    """

    __tablename__ = "pre_asset_tag"
    __table_args__ = (
        CheckConstraint(
            "target_type IN ('content', 'scene', 'character')",
            name="ck_pre_tag_target_type",
        ),
        CheckConstraint(
            "origin IN ('closed', 'open', 'websearch')",
            name="ck_pre_tag_origin",
        ),
        CheckConstraint(
            "review_status IN ('pending', 'approved', 'rejected')",
            name="ck_pre_tag_review_status",
        ),
        Index(
            "ux_pre_tag_catalog",
            "asset_id",
            "target_type",
            "target_id",
            "tag_id",
            unique=True,
            sqlite_where=text("tag_id IS NOT NULL"),
            postgresql_where=text("tag_id IS NOT NULL"),
        ),
        Index(
            "ux_pre_tag_candidate",
            "asset_id",
            "target_type",
            "target_id",
            "candidate_name",
            unique=True,
            sqlite_where=text("tag_id IS NULL AND candidate_name IS NOT NULL"),
            postgresql_where=text(
                "tag_id IS NULL AND candidate_name IS NOT NULL"),
        ),
        Index("idx_pre_tag_asset", "asset_id"),
        Index("idx_pre_tag_review", "review_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # 普通 Text（0023 起）：run 链路资产来自数据集，DB 无资产行
    asset_id: Mapped[str] = mapped_column(Text, nullable=False)
    # 资产名快照（run 正典行携带；审核列表/资产详情按行自描述展示）
    asset_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 挂载粒度：content（本期启用）| scene | character（结构预留）
    target_type: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="content"
    )
    # content 级 = asset_id；场景/角色级 = content_json 里的 scene_id / character_id
    target_id: Mapped[str] = mapped_column(Text, nullable=False)
    # 挂载对象名称快照（角色级存角色姓名；全片/场景及老数据可为空）
    target_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 命中库内标签时赋值；库外新词为空，合入标签库时补
    tag_id: Mapped[str | None] = mapped_column(
        ForeignKey("tag_define.tag_id"), nullable=True
    )
    candidate_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 人工最终采纳的归属目录（指向 v2 目录表；生成时可空，审核 modify 可改）
    candidate_dir_id: Mapped[str | None] = mapped_column(
        ForeignKey("tag_catalog.dir_id"), nullable=True
    )
    candidate_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 系统自动并入时模型给出的原词：将来写入 tag_define.aliases
    candidate_alias: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 产出来源：closed | open | websearch（不可变）
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    relevance_score: Mapped[float | None] = mapped_column(REAL, nullable=True)
    confidence: Mapped[float | None] = mapped_column(REAL, nullable=True)
    evidence_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    candidate_provenance_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # run 回指（0023 起）：产出该行的生成 run 目录 id（run-YYYYMMDD-…）
    run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="pending"
    )
    # 审核人 = 会话用户名；备注 = 审核（尤其修改）时填写的说明
    reviewer_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AssetTag(Base):
    """资产-标签正式挂载行（v2）：审核通过的标签复制到这里。

    只保留挂载关系与展示值（`tag_name` 冗余拷贝），评分/证据留在
    `pre_asset_tag`；`ux_asset_tag` 含 `tag_name` 是为泛化值预留——同一
    tag_id 可在同一资产挂多个实际值（如多位导演）。与 main 分支逐字对齐，
    v2 重建（v1 的 15 列旧表已废弃）。`asset_id` 为普通 Text
    （0023 起，与 `pre_asset_tag` 同口径——入库行自描述资产）。
    """

    __tablename__ = "asset_tag"
    __table_args__ = (
        CheckConstraint(
            "target_type IN ('content', 'scene', 'character')",
            name="ck_asset_tag_target_type",
        ),
        UniqueConstraint(
            "asset_id",
            "target_type",
            "target_id",
            "tag_id",
            "tag_name",
            name="ux_asset_tag",
        ),
        Index("idx_asset_tag_asset", "asset_id"),
        Index("idx_asset_tag_tag", "tag_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # 普通 Text（0023 起，与 pre_asset_tag 同口径）
    asset_id: Mapped[str] = mapped_column(Text, nullable=False)
    # 挂载粒度：content（本期启用）| scene | character（结构预留）
    target_type: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="content"
    )
    target_id: Mapped[str] = mapped_column(Text, nullable=False)
    # 挂载对象名称快照（从 pre_asset_tag 复制，角色级存角色姓名）
    target_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    tag_id: Mapped[str] = mapped_column(
        Text, ForeignKey("tag_define.tag_id"), nullable=False
    )
    # 展示值：val_fixed 拷贝 tag_define.tag_name，定义改名/合并时同步刷新
    tag_name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AssetMemeTag(Base):
    """影片独立热梗标签表（每部影片独立的单目录小型标签库，物理隔离于通用标签库）。

    - 仅存放审核通过的影片衍生梗（来自 web_derived 搜索任务）；
    - 不写入 tag_catalog / tag_define / asset_tag；
    - 闭环召回、相似影片参考、通用标签库治理导出均完全不读取本表。
    """

    __tablename__ = "asset_meme_tag"
    __table_args__ = (
        CheckConstraint(
            "target_type IN ('content', 'scene')",
            name="ck_asset_meme_tag_target_type",
        ),
        UniqueConstraint(
            "asset_id", "target_type", "target_id", "tag_name",
            name="ux_asset_meme_tag",
        ),
        Index("idx_asset_meme_tag_asset", "asset_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_id: Mapped[str] = mapped_column(Text, nullable=False)
    dir_name: Mapped[str] = mapped_column(Text, nullable=False, server_default="热梗")
    target_type: Mapped[str] = mapped_column(Text, nullable=False, server_default="content")
    target_id: Mapped[str] = mapped_column(Text, nullable=False)
    tag_name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    evidence_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AssetSummaryEmbedding(Base):
    """已入库影视资产的剧情梗概预存向量（与 tag_define.embedding 同口径）。"""

    __tablename__ = "asset_summary_embedding"

    asset_id: Mapped[str] = mapped_column(Text, primary_key=True)
    embedding: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
