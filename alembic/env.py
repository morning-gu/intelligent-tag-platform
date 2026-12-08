"""Alembic 迁移环境（Task 2 骨架）。

约定：
- 数据库 URL 不硬编码于 alembic.ini，运行时从
  `tagplatform.settings.get_settings().database_engine_url` 动态取
  （`database_url` 优先，空则按 `database_path` 构造 sqlite URL），
  支持 `TAGPLT_DATABASE_URL` / `TAGPLT_DATABASE_PATH` 环境变量覆盖
  （供迁移测试使用）。
- target_metadata 指向 `tagplatform.capabilities.storage.models.Base`
  （四层重构 Task 2 起 ORM 于此处；迁移文件自身一律自包含字面量，
  不 import 活代码——0018 的 downgrade 从 templates.py 常量回填属
  任务定义的显式例外）。
"""

from logging.config import fileConfig

from alembic import context

from tagplatform.capabilities.storage import create_engine_from_url
from tagplatform.capabilities.storage.engines import ensure_schema
from tagplatform.capabilities.storage.models import Base
from tagplatform.settings import get_settings

config = context.config

# 应用 alembic.ini 中的日志配置。
# disable_existing_loggers=False：fileConfig 默认会把"配置文件没提到"的
# 已存在 logger 全部标记 disabled（进程级、不可恢复）。迁移测试与应用进程
# 同池跑时，tagplatform.* 的 logger 早已创建——一旦被禁，之后整个进程不再
# 产出任何日志（caplog 断言全灭）。alembic 只在 CLI/测试里运行，这里只需
# 自己的 handler 正常工作，不该动别人的 logger。
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _database_url() -> str:
    """从全局 Settings 读取数据库 URL（database_url 优先，空则 sqlite 文件路径）。"""
    return get_settings().database_engine_url


def run_migrations_offline() -> None:
    """离线模式：不连库，仅生成 SQL 脚本。"""
    context.configure(
        url=_database_url(),
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,  # SQLite 不支持多数 ALTER，用批量重建表
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """在线模式：连接数据库执行迁移。"""
    # 复用引擎工厂（sqlite 分支）：自动确保父目录存在，并逐连接强制
    # WAL/foreign_keys
    connectable = create_engine_from_url(_database_url())
    with connectable.connect() as connection:
        if connectable.dialect.name == "sqlite":
            # SQLite 批重建（batch_alter_table）要 drop 再改名父表；外键开着时
            # 带子行的父表删不掉。PRAGMA 在事务里是空操作，必须在 SQLAlchemy
            # 隐式 BEGIN 之前、用原始 DBAPI 连接关掉外键检查。
            raw = connection.connection.dbapi_connection
            cursor = raw.cursor()
            cursor.execute("PRAGMA foreign_keys=OFF")
            cursor.close()
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            render_as_batch=True,
        )
        if connectable.dialect.name != "sqlite":
            # alembic_version 先于任何迁移按 search_path 落库，schema 缺席即
            # 冷启动失败——先幂等补建（Gauss 9.2 无 CREATE SCHEMA IF NOT
            # EXISTS，engines.ensure_schema 先查 pg_namespace 再建）。位置必须
            # 在 configure 之后、run_migrations 之前：configure 时连接若已
            # autobegin（in_transaction 为真），alembic 会记为"外部事务接管"
            # 而全程不提交，连接关闭即回滚、静默零落库；先 configure 后补建，
            # 该事务由 alembic 的 begin_transaction 接管并在迁移后正常提交。
            ensure_schema(connection, get_settings().db_schema)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
