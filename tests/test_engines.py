"""数据库引擎工厂测试（数据层重构 Task 1；GaussVector 接入 Task 1 扩写）。

覆盖契约：`create_engine_from_url(url)` 按方言分发——sqlite 分支逐连接
强制 foreign_keys=ON；postgresql 分支已注册 Gauss 钩子（kwargs 解析：多
host 选主 / 密码覆盖 / 查询串拒绝 / SQL_ASCII 红线 client_encoding；多
host netloc 的 make_url 解析不了端口段，分发器回落 scheme 前缀取后端名；
版本 shim 幂等）；未注册后端（如 mysql）抛 ValueError；
`Settings.database_engine_url` 在 `database_url` 为空时回落 sqlite 文件路径；
Settings 层 db_schema 空值/纯空白归一 tagplatform（共享库 public 落点在
Settings 层堵死，连接层 public 兜底仅剩直接调用纯函数一条路）。
`ensure_schema`（GaussVector 接入 Task 2，alembic 在线迁移冷启动用）幂等
语义：schema 缺席先查 pg_namespace 再建、在场只查不建——桩连接只记录
`exec_driver_sql(sql, params)` 调用序并按 existing 出 scalar 结果，零网络。
Gauss 路径零网络红线：psycopg2 以 sys.modules 假驱动顶替（属性集照抄
feat/v3-gauss 的假驱动——SA 方言构建期要读 __version__/paramstyle/
extensions/extras，creator 异常路径读 Error），连接只到 kwargs 断言即止。
"""

import sys
import types

import pytest
from sqlalchemy.dialects.postgresql.base import PGDialect

from tagplatform.capabilities.storage.engines import (
    _gauss_connect_kwargs, _register_gauss_version_shim,
    create_engine_from_url, ensure_schema)
from tagplatform.settings import Settings, get_settings


def test_sqlite_url_gets_pragma():
    engine = create_engine_from_url("sqlite:///:memory:")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


def test_unknown_backend_raises():
    with pytest.raises(ValueError, match="未注册数据库后端"):
        create_engine_from_url("mysql+pymysql://u:p@h/db")


def test_settings_url_fallback():
    assert Settings(database_path="x.db").database_engine_url == "sqlite:///x.db"
    assert Settings(database_url="sqlite:///y.db").database_engine_url == "sqlite:///y.db"


def test_gauss_kwargs_multihost_and_overrides():
    kw = _gauss_connect_kwargs(
        "postgresql+psycopg2://gaussuser:pw%40fixture@10.1.1.1:27103,10.1.1.1:27104/ragdb",
        password="pw@1", schema="tagplatform")
    assert kw["host"] == "10.1.1.1,10.1.1.1"
    assert kw["port"] == "27103,27104"
    assert kw["dbname"] == "ragdb" and kw["user"] == "gaussuser"
    assert kw["password"] == "pw@1"          # password 参数覆盖 URL 段
    assert kw["client_encoding"] == "UTF8"   # SQL_ASCII 红线
    assert kw["target_session_attrs"] == "primary"
    assert kw["connect_timeout"] == 10
    assert kw["options"] == "-c search_path=tagplatform"


def test_gauss_kwargs_url_password_and_schema_default():
    kw = _gauss_connect_kwargs("postgresql+psycopg2://u:p%40ss@h:5432/db")
    assert kw["password"] == "p@ss"          # URL 段经 unquote
    assert kw["options"] == "-c search_path=public"  # schema 缺省


def test_gauss_kwargs_rejects_query():
    with pytest.raises(ValueError, match="sslmode"):
        _gauss_connect_kwargs("postgresql+psycopg2://u:p@h/db?sslmode=require")


def test_gauss_shim_idempotent():
    _register_gauss_version_shim()
    first = PGDialect._get_server_version_info
    _register_gauss_version_shim()
    assert PGDialect._get_server_version_info is first
    assert getattr(first, "_gauss_shim", False)


def test_gauss_engine_dispatch(monkeypatch):
    calls = {}
    class _Stub:
        # SA 方言构建期读 dbapi 的 __version__/paramstyle/extensions/extras，
        # creator 异常路径读 Error——裸 connect 会 AttributeError（属性集与
        # feat/v3-gauss 的假驱动同款）
        __version__ = "2.9.10-stub"
        paramstyle = "pyformat"
        extensions = types.ModuleType("psycopg2.extensions")
        extras = types.ModuleType("psycopg2.extras")

        class Error(Exception):
            pass

        @staticmethod
        def connect(**kw):
            calls.update(kw); raise RuntimeError("stub-stop")
    monkeypatch.setitem(sys.modules, "psycopg2", _Stub)
    monkeypatch.setenv("TAGPLT_DB_SCHEMA", "tagplatform")
    get_settings.cache_clear()
    try:
        engine = create_engine_from_url("postgresql+psycopg2://u:p@h1:1,h2:2/db")
        assert engine.dialect.name == "postgresql"
        with pytest.raises(RuntimeError, match="stub-stop"):
            engine.connect()                  # 触发 creator，验证 kwargs 真实送达
        assert calls["options"] == "-c search_path=tagplatform"
        assert calls["host"] == "h1,h2"
    finally:
        get_settings.cache_clear()


def test_settings_gauss_defaults(monkeypatch):
    monkeypatch.delenv("TAGPLT_DB_SCHEMA", raising=False)
    assert Settings(_env_file=None).db_schema == "tagplatform"
    # repr=False 卫生口径（口令不进 repr）：断言字段名缺席——简报原文
    # "secret" not in repr 会误命中 session_secret 默认值 'dev-secret'
    # 的子串，永不成立（pydantic 排除 repr=False 字段时字段名一并缺席）
    assert "database_password" not in repr(
        Settings(_env_file=None, database_password="secret"))


def test_settings_db_schema_empty_normalizes_to_tagplatform(monkeypatch):
    monkeypatch.delenv("TAGPLT_DB_SCHEMA", raising=False)
    # db_schema 归一（Settings validator）：显式空串/纯空白（pydantic
    # present-but-empty 会覆盖默认值）视同未配置，归一回 tagplatform——
    # 共享 Gauss 实例上空 schema 会在连接层回落 public（多租户互踩），
    # 该入口在 Settings 层堵死；非空值仅去首尾空白
    assert Settings(_env_file=None, db_schema="").db_schema == "tagplatform"
    assert Settings(_env_file=None, db_schema="  ").db_schema == "tagplatform"
    assert Settings(_env_file=None, db_schema="custom").db_schema == "custom"
    assert Settings(_env_file=None, db_schema=" custom ").db_schema == "custom"
    # 环境变量留空（TAGPLT_DB_SCHEMA 设了但值空白）走同一 validator 归一
    monkeypatch.setenv("TAGPLT_DB_SCHEMA", "  ")
    assert Settings(_env_file=None).db_schema == "tagplatform"


class _StubScalar:
    """exec_driver_sql 的返回桩：scalar() 出构造期定死的单值。"""

    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value


class _StubConn:
    """alembic 在线连接桩：按序记录 exec_driver_sql(sql, params) 调用。"""

    def __init__(self, existing: bool):
        self.existing = existing
        self.calls: list[tuple[str, dict | None]] = []

    def exec_driver_sql(self, sql, params=None):
        self.calls.append((sql, params))
        # existing 决定 pg_namespace 探查结果：1 = schema 在场，None = 缺席
        return _StubScalar(1 if self.existing else None)


def test_ensure_schema_creates_when_missing():
    conn = _StubConn(existing=False)   # 模块内自定义 stub：记录 exec_driver_sql(sql, params)
    ensure_schema(conn, "tagplatform")
    assert conn.calls[0][0].startswith("select 1 from pg_namespace")
    assert conn.calls[1][0] == 'CREATE SCHEMA "tagplatform"'


def test_ensure_schema_noop_when_present():
    conn = _StubConn(existing=True)
    ensure_schema(conn, "s")
    assert len(conn.calls) == 1        # 只查不建
