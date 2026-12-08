"""数据库引擎工厂：按 URL 方言分发引擎构建（数据层重构 Task 1）。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。

后端注册表 `_BACKEND_HOOKS` 以 SQLAlchemy 后端名（`make_url(url).
get_backend_name()`，如 sqlite / postgresql，driver 不参与）为键，本期
只注册 sqlite；`register_backend` 是 pg 等后端的预留扩展点（设计文档
裁定本期不接入 pg 实例，驱动依赖留待真正接入时再引入）。
sqlite 分支保留原 `storage/__init__.py` 的全部行为：文件库自建父目录 +
每个新连接强制 `PRAGMA journal_mode=WAL` 与 `PRAGMA foreign_keys=ON`
（SQLite 外键默认关闭，必须逐连接开启）。
"""

from collections.abc import Callable
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url

BackendHook = Callable[[str], Engine]

# 后端注册表：键为 SQLAlchemy 后端名（如 "sqlite"）
_BACKEND_HOOKS: dict[str, BackendHook] = {}


def register_backend(name: str, hook: Callable[[str], Engine]) -> None:
    """注册数据库后端钩子（pg 预留扩展点，本期无调用方）。

    `name` 按后端名口径（`make_url(url).get_backend_name()`），
    如 "postgresql"："postgresql+psycopg" 与 "postgresql+psycopg2"
    的 URL 同键，方言差异收敛在钩子内部。
    """
    _BACKEND_HOOKS[name] = hook


def _create_sqlite_engine(url: str) -> Engine:
    """sqlite 后端钩子：自建父目录并逐连接强制 WAL / foreign_keys=ON。"""
    database = make_url(url).database
    if database and database != ":memory:":
        # SQLite 不会自建多级目录，缺父目录会报 unable to open database file
        Path(database).parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(url)

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        """每个新连接强制 WAL 与外键约束（这两个 PRAGMA 均逐连接生效）。"""
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


register_backend("sqlite", _create_sqlite_engine)


def create_engine_from_url(url: str) -> Engine:
    """按 URL 创建数据库引擎（未注册后端抛 `ValueError`）。

    分发按 SQLAlchemy 后端名（driver 不参与）：`sqlite:///...` 走 sqlite
    钩子（父目录自建 + PRAGMA）；`postgresql+psycopg://...` 需先经
    `register_backend("postgresql", ...)` 注册，否则抛 `ValueError`
    （本期 pg 仅为预留挂点，未注册）。
    """
    backend = make_url(url).get_backend_name()
    hook = _BACKEND_HOOKS.get(backend)
    if hook is None:
        raise ValueError(f"未注册数据库后端: {backend!r}，URL: {url}")
    return hook(url)
