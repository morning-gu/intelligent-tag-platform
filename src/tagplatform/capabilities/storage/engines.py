"""数据库引擎工厂：按 URL 方言分发引擎构建（数据层重构 Task 1）。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。

后端注册表 `_BACKEND_HOOKS` 以 SQLAlchemy 后端名（`make_url(url).
get_backend_name()`，如 sqlite / postgresql，driver 不参与）为键：sqlite
与 gauss 后端现役（gauss 注册键为 postgresql——后端名口径，
`postgresql+psycopg` 与 `postgresql+psycopg2` 同键，方言差异收敛在钩子
内部）；`register_backend` 是其余后端的扩展点。
sqlite 分支保留原 `storage/__init__.py` 的全部行为：文件库自建父目录 +
每个新连接强制 `PRAGMA journal_mode=WAL` 与 `PRAGMA foreign_keys=ON`
（SQLite 外键默认关闭，必须逐连接开启）。gauss 分支（GaussVector 接入
Task 1，自 feat/v3-gauss 移植）：URL 解析为 psycopg2 creator 显式连接
参数（多 host 选主 / 密码覆盖 / 查询串拒绝 / UTF8 编码），PGDialect 版本
shim 幂等挂接；psycopg2 只在钩子内惰性导入——无驱动环境不得在 import
期炸（设计文档红线）。`ensure_schema` 供 alembic 在线迁移冷启动调用：
Gauss 9.2 血统无 `CREATE SCHEMA IF NOT EXISTS`，先查 pg_namespace 再幂等
补建目标 schema，保证 alembic_version 表落得了库。
"""

from collections.abc import Callable
from pathlib import Path
from urllib.parse import unquote, urlsplit

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url

from tagplatform.settings import get_settings

BackendHook = Callable[[str], Engine]

# 后端注册表：键为 SQLAlchemy 后端名（如 "sqlite"）
_BACKEND_HOOKS: dict[str, BackendHook] = {}


def register_backend(name: str, hook: Callable[[str], Engine]) -> None:
    """注册数据库后端钩子（本模块自注册 sqlite 与 postgresql，其余后端的扩展点）。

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


def _gauss_connect_kwargs(database_url: str, *, password: str = "",
                          schema: str = "") -> dict:
    """解析 postgresql+psycopg2 URL 为 creator 显式连接参数（纯函数）。

    netloc 约定：`user:pass@h1:p1,h2:p2`——userinfo 前缀整体，hostport 按
    逗号切分，host/port 各自拼逗号串（libpq 多 host + target_session_attrs
    自动选主）。URL 密码段经 unquote 解码；password 参数非空时覆盖。
    schema 去首尾空白，空 → 兜底 public：该兜底仅覆盖直接调用本纯函数且
    显式传空 schema 的场景（行为有测试钉死）；app 路径（_create_gauss_
    engine 经 get_settings）与 alembic/env.py 送达的是同一 Settings 值，
    Settings 的 db_schema validator 已把空串归一 tagplatform——空 schema
    到不了这里，public 兜底不会在共享实例上静默生效。
    URL 查询串参数不透传：非空即抛 ValueError 点名被丢参数（如 sslmode），
    防静默丢配置——连接属性一律走显式入参/环境变量，勿放 URL query。
    """
    parts = urlsplit(database_url)
    if parts.query:
        dropped = ", ".join(dict.fromkeys(
            segment.split("=", 1)[0]
            for segment in parts.query.split("&") if segment)) or parts.query
        raise ValueError(
            f"postgresql+psycopg2 URL 不支持查询串参数（将丢弃：{dropped}）；"
            "creator 路径仅解析 host/port/dbname/user/password，连接属性请走"
            "显式配置（密码 TAGPLT_DATABASE_PASSWORD、schema TAGPLT_DB_SCHEMA）"
        )
    pieces = parts.netloc.rsplit("@", 1)
    userinfo, hostport = ("", pieces[0]) if len(pieces) == 1 else pieces
    user, _, url_password = userinfo.partition(":")
    hosts: list[str] = []
    ports: list[str] = []
    for segment in hostport.split(","):
        host, _, port = segment.partition(":")
        hosts.append(host)
        ports.append(port)
    target_schema = (schema or "").strip() or "public"
    return {
        "host": ",".join(hosts),
        "port": ",".join(ports),
        "dbname": parts.path.lstrip("/"),
        "user": user,
        "password": password or unquote(url_password),
        "connect_timeout": 10,
        "target_session_attrs": "primary",
        "options": f"-c search_path={target_schema}",
        # ragdb 服务端编码为 SQL_ASCII（线上实测）：psycopg2 按连接编码把
        # str 参数编码为 ASCII，中文写入即 UnicodeEncodeError。SQL_ASCII
        # 服务端按字节原样存取，两侧一致为 UTF8 即正确往返。
        "client_encoding": "UTF8",
    }


def _register_gauss_version_shim() -> None:
    """Gauss wire 层 server_version 串 SA 解析不了——改读 show server_version。

    开发指南 §5 三件套之一；对真 PG 无害（同样返回版本串）。幂等：函数对象
    打 `_gauss_shim` 标记，已注册则不重复包装。
    """
    from sqlalchemy.dialects.postgresql import base as pgbase

    fn = pgbase.PGDialect._get_server_version_info
    if getattr(fn, "_gauss_shim", False):
        return

    def _gauss_server_version_info(self, connection):
        """取 `show server_version` 原始串前三段（SA 默认正则不认 Gauss 串）。"""
        version = connection.exec_driver_sql("show server_version").scalar()
        return tuple(int(part) for part in str(version).split(".")[:3])

    _gauss_server_version_info._gauss_shim = True
    pgbase.PGDialect._get_server_version_info = _gauss_server_version_info


def _create_gauss_engine(url: str) -> Engine:
    """postgresql 后端钩子：creator 显式连接参数 + 版本 shim + pool_pre_ping。

    password / schema 经 `get_settings()` 读取（钩子签名只有 url）；
    psycopg2 只在函数体内惰性导入——无驱动环境不得在 import 期炸。
    """
    s = get_settings()
    kwargs = _gauss_connect_kwargs(url, password=s.database_password,
                                   schema=s.db_schema)
    _register_gauss_version_shim()
    import psycopg2
    return create_engine("postgresql+psycopg2://",
                         creator=lambda: psycopg2.connect(**kwargs),
                         pool_pre_ping=True)


register_backend("postgresql", _create_gauss_engine)


def create_engine_from_url(url: str) -> Engine:
    """按 URL 创建数据库引擎（未注册后端抛 `ValueError`）。

    分发按 SQLAlchemy 后端名（driver 不参与）：`sqlite:///...` 走 sqlite
    钩子（父目录自建 + PRAGMA）；`postgresql+psycopg2://...` 走 gauss 钩子
    （creator 显式连接参数 + 版本 shim）；未注册后端（如 mysql）抛
    `ValueError`。libpq 多 host netloc（`h1:1,h2:2`）make_url 解析不了
    端口段——ValueError 回落 scheme 前缀取后端名（与 make_url 后端名口径
    一致），URL 原样交钩子解析。
    """
    try:
        backend = make_url(url).get_backend_name()
    except ValueError:
        # libpq 多 host netloc（h1:1,h2:2）make_url 解析不了端口段：回落 scheme
        # 前缀取后端名（与 make_url 后端名口径一致），URL 原样交钩子解析
        backend = url.split("://", 1)[0].split("+", 1)[0]
    hook = _BACKEND_HOOKS.get(backend)
    if hook is None:
        raise ValueError(f"未注册数据库后端: {backend!r}，URL: {url}")
    return hook(url)


def ensure_schema(connection, schema: str) -> None:
    """gauss 目标 schema 幂等保证（Gauss 9.2 无 CREATE SCHEMA IF NOT EXISTS）。"""
    exists = connection.exec_driver_sql(
        "select 1 from pg_namespace where nspname = %(s)s", {"s": schema}).scalar()
    if not exists:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
