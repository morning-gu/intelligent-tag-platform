# GaussVector 双后端接入 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 同一套代码开发态跑 SQLite、线上跑 GaussVector（ragdb），`TAGPLT_DATABASE_URL` 切换；alembic 迁移链清零重启为单条基线，两库 drop + Excel 重导。

**Architecture:** 引擎工厂注册 Gauss 钩子（backend 注册键必须为 `postgresql`——SQLAlchemy 后端名口径，URL 方言决定；creator 注入 + 版本 shim + search_path + client_encoding，四件套自 `feat/v3-gauss` @e001136 移植）；alembic 旧链 0001–0024 删除，新链单条基线迁移 `v4_0001`；env.py 方言化（PRAGMA 门控 + schema 冷启动）。数据不搬家，线上 drop + Excel 重导。

**Tech Stack:** Python 3.11 + SQLAlchemy 2.x + alembic + psycopg2（官方 Gauss cp39 驱动，`/workspace/gaussvector/driver-py39/`）。

**Spec:** `docs/superpowers/specs/2026-12-08-gaussvector-backend-design.md`

## Global Constraints

- ragdb 服务端编码 SQL_ASCII：creator 必须 `client_encoding="UTF8"`（spec 约束节）。
- Gauss wire 专有 SASL：连 Gauss 的进程必须 `LD_LIBRARY_PATH=/workspace/gaussvector/driver-py39/lib`；psycopg2 只准在 gauss 钩子与 env.py gauss 分支内惰性导入。
- 命名口径：自有标识符/注释一律 gauss（`_gauss_connect_kwargs`、gauss 钩子、gauss 分支）；**必须保持 postgresql 字样的三处**——`register_backend("postgresql", ...)` 注册键、URL scheme `postgresql+psycopg2://`、系统目录表名 `pg_namespace`/`pg_tables`/`pg_indexes`。
- 连接参数固定：多 host 逗号串 + `target_session_attrs="primary"`、`connect_timeout=10`、`pool_pre_ping=True`、`options="-c search_path={schema}"`。
- `db_schema` 代码默认 `"tagplatform"`（防共享库误落 public）；URL 查询串参数抛 `ValueError`，不静默丢弃。
- partial 唯一索引必须 `sqlite_where` + `postgresql_where` 双写；迁移文件自包含字面量，不 import 活代码（仓库既有约定，env.py docstring）。
- 红线不动：不做向量列/ETL；任务核心零 storage import；评测零 DB；run 磁盘正典；应用启动不建表。
- 凭据不入库：计划、runbook、测试一律不写明文密码（凭据在 `.env` 注释块，git 不跟踪）。
- 测试命令 `.venv/bin/python -m pytest`；alembic CLI `.venv/bin/python -m alembic`（仓库根执行）。
- 既有 8102 服务为本检出区交互式 uvicorn（当前已停）；切换 runbook 记录重启命令。

## Review Focus

1. `.env` 激活 Gauss 后跑 pytest 误连共享库 / ImportError → 套件必须仍全绿：Task 1 Step 5 毒化 env 全量跑。
2. SQL_ASCII 下中文写入 UnicodeEncodeError → `client_encoding="UTF8"`：Task 1 kwargs 断言 + Task 4 彩排中文往返 + Task 6 切换验证。
3. URL 带查询串（如 sslmode）被静默丢 → 必须 `ValueError` 点名：Task 1 test_psycopg_kwargs_rejects_query。
4. `TAGPLT_DB_SCHEMA` 未配时空串落共享库 public → Settings 默认 `tagplatform`：Task 1 test_settings_gauss_defaults。
5. 基线 DDL 在 Gauss 9.2 血统上不兼容（partial 索引丢 WHERE 等）→ Task 3 基线单测（sqlite 侧 WHERE 断言）+ Task 4 彩排 `pg_indexes.indexdef` WHERE 断言。

---

### Task 1: Gauss 引擎钩子（engines.py + Settings 字段 + conftest 屏蔽）

**Files:**
- Modify: `src/tagplatform/capabilities/storage/engines.py`
- Modify: `src/tagplatform/settings.py:35`（`database_url` 字段后新增两字段）
- Modify: `tests/conftest.py:38`（`TAGPLT_CLOSED_GENERATE_RECALL` 行后新增屏蔽）
- Modify: `tests/test_engines.py`

**Interfaces:**
- Consumes: 既有 `register_backend(name, hook)` / `create_engine_from_url(url)`（engines.py:26,59）。
- Produces: `_gauss_connect_kwargs(database_url: str, *, password: str = "", schema: str = "") -> dict`；`_register_gauss_version_shim() -> None`；`_create_gauss_engine(url: str) -> Engine`（已 `register_backend("postgresql", _create_gauss_engine)`——键为 SQLAlchemy 后端名，不可用 gauss）；`Settings.database_password: str`（repr=False）、`Settings.db_schema: str`（默认 `"tagplatform"`）。

- [ ] **Step 1: 写失败测试（tests/test_engines.py 扩写）**

```python
import sys
import types
import pytest
from sqlalchemy.dialects.postgresql.base import PGDialect

from tagplatform.capabilities.storage.engines import (
    _gauss_connect_kwargs, _register_gauss_version_shim,
    create_engine_from_url)
from tagplatform.settings import Settings, get_settings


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
    # repr=False：字段名不出现（不能断言 "secret" 子串——无关的
    # session_secret="dev-secret" 默认值恒含该子串，永假）
    assert "database_password" not in repr(
        Settings(_env_file=None, database_password="secret"))
```

同时改既有 `test_unknown_backend_raises`（test_engines.py:20）的 URL 为 `mysql+pymysql://u:p@h/db`（postgresql 已注册，不能再当未注册样本），并更新模块 docstring 口径。

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_engines.py -v`
Expected: FAIL（ImportError: cannot import name `_gauss_connect_kwargs`）

- [ ] **Step 3: 实现（engines.py + settings.py + conftest.py）**

`engines.py`：按 `git show feat/v3-gauss:src/tagplatform/capabilities/storage/__init__.py` 的 `_psycopg_connect_kwargs` / `_register_gauss_version_shim` 函数体移植（前者**更名 `_gauss_connect_kwargs`**；含 URL 查询串抛错、多 host 解析、unquote、空 schema→public、`client_encoding="UTF8"`、`connect_timeout=10`、`target_session_attrs="primary"`、`options` search_path）；模块 docstring 的"pg 预留挂点"口径改为"gauss 后端现役（注册键 postgresql——后端名口径）"；新增钩子并注册：

```python
def _create_gauss_engine(url: str) -> Engine:
    s = get_settings()
    kwargs = _psycopg_connect_kwargs(url, password=s.database_password, schema=s.db_schema)
    _register_gauss_version_shim()
    import psycopg2  # 惰性：无驱动环境不得在 import 期炸
    return create_engine("postgresql+psycopg2://",
                         creator=lambda: psycopg2.connect(**kwargs),
                         pool_pre_ping=True)
register_backend("postgresql", _create_gauss_engine)
```

`create_engine_from_url` 分发器加回落（多 host netloc 的 `make_url` 直接 `ValueError: int('1,h2:2')`——线上 `.env` 的 Gauss URL 正是多 host，不修则分发到不了钩子）：

```python
    try:
        backend = make_url(url).get_backend_name()
    except ValueError:
        # libpq 多 host netloc（h1:1,h2:2）make_url 解析不了端口段：回落 scheme
        # 前缀取后端名（与 make_url 后端名口径一致），URL 原样交钩子解析
        backend = url.split("://", 1)[0].split("+", 1)[0]
```

可解析 URL 走原路径零变化；`test_gauss_engine_dispatch` 的多 host 断言（`host == "h1,h2"`）即验证该回落。

`settings.py`（`database_url` 字段后）：
```python
    # Gauss/PG：TAGPLT_DATABASE_PASSWORD 整串覆盖 URL 密码段（密码含 @ 免转义）
    database_password: str = Field(default="", repr=False)
    # Gauss 目标 schema（search_path 隔离；共享实例默认收敛 tagplatform）
    db_schema: str = "tagplatform"
```

`tests/conftest.py`（line 38 后）：
```python
# Gauss 三变量：无条件置空（.env 激活与运维 shell 残留一并压掉——pydantic 进程
# env 强于 .env，setdefault 挡不住 shell 毒化）。不屏蔽则 app 级测试全走 psycopg2
# creator（进程无 LD_LIBRARY_PATH 即 ImportError），且可能真连共享库。Gauss 彩排
# 走专用变量 TAGPLT_GAUSS_REHEARSAL_URL/_PASSWORD（本清空不碰），测试体内注入
# ——见 Task 4。
os.environ["TAGPLT_DATABASE_URL"] = ""
os.environ["TAGPLT_DATABASE_PASSWORD"] = ""
os.environ["TAGPLT_DB_SCHEMA"] = ""
```

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_engines.py -v`
Expected: PASS（全绿）

- [ ] **Step 5: 毒化 env 全量验证（屏蔽生效证明）**

Run: `TAGPLT_DATABASE_URL="postgresql+psycopg2://u:p@10.255.255.1/db" .venv/bin/python -m pytest -q`
Expected: 全套件 PASS（conftest 屏蔽后仍走 sqlite）

- [ ] **Step 6: Commit**

```bash
git add src/tagplatform/capabilities/storage/engines.py src/tagplatform/settings.py tests/conftest.py tests/test_engines.py
git commit -m "feat(storage): 引擎工厂注册 Gauss 钩子（creator/shim/编码/主备选主）"
```

### Task 2: env.py 方言化 + ensure_schema

**Files:**
- Modify: `src/tagplatform/capabilities/storage/engines.py`（新增 `ensure_schema`）
- Modify: `alembic/env.py:53-72`（`run_migrations_online` 方言分支）
- Test: `tests/test_engines.py`（追加用例）

**Interfaces:**
- Consumes: Task 1 的 `get_settings` 钩子取值路径。
- Produces: `ensure_schema(connection, schema: str) -> None`（幂等；Gauss 9.2 无 `CREATE SCHEMA IF NOT EXISTS`，先查 `pg_namespace`）；env.py 在线迁移对 sqlite 才执行 `PRAGMA foreign_keys=OFF`，gauss 先 `ensure_schema`。

- [ ] **Step 1: 写失败测试**

```python
def test_ensure_schema_creates_when_missing():
    conn = _StubConn(existing=False)   # 模块内自定义 stub：记录 exec_driver_sql(sql, params)
    ensure_schema(conn, "tagplatform")
    assert conn.calls[0][0].startswith("select 1 from pg_namespace")
    assert conn.calls[1][0] == 'CREATE SCHEMA "tagplatform"'

def test_ensure_schema_noop_when_present():
    conn = _StubConn(existing=True)
    ensure_schema(conn, "s")
    assert len(conn.calls) == 1        # 只查不建
```

`_StubConn.exec_driver_sql(sql, params=None)` 返回带 `.scalar()` 的对象（existing 决定 1/None）。

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_engines.py -v`
Expected: FAIL（ImportError: `ensure_schema`）

- [ ] **Step 3: 实现**

`engines.py` 追加（照 `git show feat/v3-gauss:alembic/env.py` 的 `_ensure_schema` 语义，落位 engines）：
```python
def ensure_schema(connection, schema: str) -> None:
    """gauss 目标 schema 幂等保证（Gauss 9.2 无 CREATE SCHEMA IF NOT EXISTS）。"""
    exists = connection.exec_driver_sql(
        "select 1 from pg_namespace where nspname = %(s)s", {"s": schema}).scalar()
    if not exists:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
```

`alembic/env.py` 的 `run_migrations_online` 中，把无条件 PRAGMA 块（现 57-64 行）改为（**ensure_schema 落位 = configure 之后、begin_transaction 之前**，feat/v3-gauss 同款——alembic 在 configure 时刻捕获 in_transaction，若 ensure_schema 先执行其 SELECT/DDL 会隐式 BEGIN，begin_transaction() 判定外部事务接管退化为 nullcontext、无人 commit，schema 与迁移静默回滚零落库；alembic 1.20.1 migration.py:154-156/406-407 实证）：
```python
        if connectable.dialect.name == "sqlite":
            # （保留原注释）PRAGMA 必须在 SQLAlchemy 隐式 BEGIN 之前执行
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
            # alembic_version 先于任何迁移按 search_path 落库，schema 缺席即冷启动失败
            ensure_schema(connection, get_settings().db_schema)
        with context.begin_transaction():
            context.run_migrations()
```

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_engines.py -q && .venv/bin/python -m pytest -q`
Expected: PASS（全套件，sqlite 路径零回归）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/capabilities/storage/engines.py alembic/env.py tests/test_engines.py
git commit -m "feat(alembic): env.py 方言化——PRAGMA 门控与 pg schema 冷启动"
```

### Task 3: 迁移链清零——单条基线 v4_0001

**Files:**
- Delete: `alembic/versions/00*.py`（0001–0024 共 24 条）+ `tests/test_migrations.py`
- Create: `alembic/versions/v4_0001_baseline.py`
- Test: `tests/test_baseline_migration.py`

**Interfaces:**
- Consumes: Task 2 方言化后的 env.py。
- Produces: 新链唯一起点 `revision = "v4_0001"`, `down_revision = None`；`alembic upgrade head` = 建全 4 表；既有 `alembic_version=0024` 的旧库与此链不兼容（删库重建口径，runbook 记录）。

- [ ] **Step 1: 写失败测试（tests/test_baseline_migration.py）**

沿用旧 `tests/test_migrations.py` 的 Config 脚手架（`REPO_ROOT`、`Config(str(REPO_ROOT / "alembic.ini"))` + `script_location`）：

```python
def test_baseline_upgrade_idempotent_and_downgrade(tmp_path, monkeypatch):
    db = tmp_path / "baseline.db"
    monkeypatch.setenv("TAGPLT_DATABASE_PATH", str(db))
    monkeypatch.setenv("TAGPLT_DATABASE_URL", "")
    get_settings.cache_clear()
    cfg = _alembic_config()                      # 同旧 test_migrations 的构造
    command.upgrade(cfg, "head")
    engine = create_engine_from_url(f"sqlite:///{db}")
    insp = sqlalchemy.inspect(engine)
    tables = {t for t in insp.get_table_names() if t != "alembic_version"}
    assert tables == {"tag_catalog", "tag_define", "pre_asset_tag", "asset_tag"}
    with engine.connect() as c:
        assert c.execute(sa.text("select version_num from alembic_version")).scalar() == "v4_0001"
        # fetchall 先物化再 dict：直接 dict(CursorResult) 走 Result.keys() 映射路径，SA 2.x 报 not subscriptable
        idx = dict(c.execute(sa.text(
            "select name, sql from sqlite_master where type='index' and sql is not null")).fetchall())
        assert "WHERE" in idx["ux_pre_tag_catalog"]
        assert "WHERE" in idx["ux_pre_tag_candidate"]
    command.upgrade(cfg, "head")                 # 幂等：二次 upgrade 无操作
    command.downgrade(cfg, "base")
    with engine.connect() as c:
        left = {r[0] for r in c.execute(sa.text(
            "select name from sqlite_master where type='table'"))} - {"alembic_version"}
        assert left == set()
```

（注意：测试模块需 `import sqlalchemy as sa`、`from alembic import command`、`from alembic.config import Config`、`get_settings` 缓存 try/finally 清理，照旧 test_migrations 的夹具习惯。）

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_baseline_migration.py -v`
Expected: FAIL（`version_num == "0024"` ≠ `"v4_0001"`）

- [ ] **Step 3: 删旧链 + 生成基线**

```bash
git rm alembic/versions/00*.py tests/test_migrations.py
touch /tmp/baseline-empty.db
TAGPLT_DATABASE_URL= TAGPLT_DATABASE_PATH=/tmp/baseline-empty.db \
  .venv/bin/python -m alembic revision --autogenerate -m "v4_0001_baseline"
```

对生成文件手工收口（评审清单，逐项过）：
- 改 `revision = "v4_0001"`、`down_revision = None`，文件名改 `v4_0001_baseline.py`；
- 自包含字面量：不 import 活代码（仓库约定）；
- `create_index` 的 `ux_pre_tag_catalog` / `ux_pre_tag_candidate` 必须同时带 `sqlite_where` 与 `postgresql_where`（autogenerate 自 models 渲染；缺则手工补）；
- downgrade 为 autogenerate 生成的 drop_table 逆序（asset_tag→pre_asset_tag→tag_define→tag_catalog），核对子表在前。

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_baseline_migration.py -v`
Expected: PASS

- [ ] **Step 5: 全量回归 + Commit**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS（test_migrations 已删，无其他用例依赖旧链）

```bash
git add alembic/versions/v4_0001_baseline.py
git commit -m "refactor(alembic): 迁移链清零——单条双方言基线 v4_0001"
```

### Task 4: Gauss 彩排测试（env 门控）

**Files:**
- Create: `tests/test_gauss_rehearsal.py`

**Interfaces:**
- Consumes: Task 1 钩子、Task 2 `ensure_schema`、Task 3 基线链。
- Produces: 彩排入口——进程 env 带 `TAGPLT_GAUSS_REHEARSAL=1` + Gauss 连接变量时在一次性 `tagplatform_rehearsal` schema 上全链验证；默认 SKIP。

- [ ] **Step 1: 写测试**

```python
import os
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

REHEARSAL_SCHEMA = "tagplatform_rehearsal"
pytestmark = pytest.mark.skipif(
    not os.environ.get("TAGPLT_GAUSS_REHEARSAL"),
    reason="需显式 TAGPLT_GAUSS_REHEARSAL=1 + TAGPLT_GAUSS_REHEARSAL_URL（见 deploy/gauss-switch-runbook.md）")

def test_gauss_rehearsal_full_chain(tmp_path, monkeypatch):
    # 连接走专用变量（conftest 无条件清空 TAGPLT_DATABASE_* 三变量，shell 直设
    # 会被清掉）：测试体内注入，晚于 conftest 生效。凭据从 .env 注释块取，不入库。
    monkeypatch.setenv("TAGPLT_DATABASE_URL", os.environ["TAGPLT_GAUSS_REHEARSAL_URL"])
    monkeypatch.setenv("TAGPLT_DATABASE_PASSWORD",
                       os.environ.get("TAGPLT_GAUSS_REHEARSAL_PASSWORD", ""))
    monkeypatch.setenv("TAGPLT_DB_SCHEMA", REHEARSAL_SCHEMA)
    get_settings.cache_clear()
    try:
        cfg = Config("alembic.ini"); cfg.set_main_option("script_location", "alembic")
        command.upgrade(cfg, "head")
        engine = create_engine_from_url(get_settings().database_engine_url)
        with engine.connect() as c:
            tabs = {r[0] for r in c.execute(sa.text(
                "select tablename from pg_tables where schemaname=:s"),
                {"s": REHEARSAL_SCHEMA})}
            assert {"tag_catalog", "tag_define", "pre_asset_tag", "asset_tag"} <= tabs
            defs = [r[0] for r in c.execute(sa.text(
                "select indexdef from pg_indexes where schemaname=:s"
                " and indexname in ('ux_pre_tag_catalog','ux_pre_tag_candidate')"),
                {"s": REHEARSAL_SCHEMA})]
            assert len(defs) == 2 and all("WHERE" in d for d in defs)
        with engine.begin() as c:   # 中文往返（SQL_ASCII + client_encoding 红线）
            c.execute(sa.text(
                "insert into tag_catalog (dir_id, dir_name, dir_type, description)"
                " values ('smoke_cn', :n, 'dir_static', :d)"),
                {"n": "彩排中文目录", "d": "中文往返验证"})
            got = c.execute(sa.text(
                "select dir_name from tag_catalog where dir_id='smoke_cn'")).scalar()
            assert got == "彩排中文目录"
        with engine.begin() as c:   # 清场
            c.execute(sa.text(f'drop schema {REHEARSAL_SCHEMA} cascade'))
    finally:
        get_settings.cache_clear()
```

（写入时删除占位行，`create_engine_from_url` / `get_settings` 从 tagplatform 导入；表名带 schema 依赖 search_path 已指向 rehearsal schema，与连接 options 一致。）

- [ ] **Step 2: 验证门控（默认 SKIP）**

Run: `.venv/bin/python -m pytest tests/test_gauss_rehearsal.py -v`
Expected: SKIP（1 skipped）

- [ ] **Step 3: 真库彩排（本机执行，凭据取 `.env` 注释块）**

```bash
# 连接值逐行从 .env 注释块复制（URL 已按多 host+转义密码备好），此处一律占位
# ——凭据不入库（Global Constraints）。彩排专用变量，conftest 清空不影响。
LD_LIBRARY_PATH=/workspace/gaussvector/driver-py39/lib \
TAGPLT_GAUSS_REHEARSAL=1 \
TAGPLT_GAUSS_REHEARSAL_URL='<.env 注释块中的 postgresql+psycopg2 多 host URL>' \
TAGPLT_GAUSS_REHEARSAL_PASSWORD='<.env 注释块中的明文密码>' \
  PYTHONPATH=src .venv/bin/python -m pytest tests/test_gauss_rehearsal.py -v
```
Expected: PASS（含 Gauss 侧 partial 索引 WHERE 断言——经系统目录 `pg_indexes`——与中文往返）

- [ ] **Step 4: Commit**

```bash
git add tests/test_gauss_rehearsal.py
git commit -m "test(storage): Gauss 彩排门禁——rehearsal schema 全链升级与中文往返"
```

### Task 5: 旧割接脚本清扫 + 切换 runbook

**Files:**
- Delete: `scripts/backfill_asset_tags.py`（零引用、旧 FK 时代补数对象已随 0023 清空——真遗物）。**`scripts/migrate_closed_reports.py` 经核实保留**：磁盘侧报告格式一次性迁移工具，非旧 schema 遗物——带 7 个活测试（tests/test_migrate_closed_reports.py）与 docs/eval.md 产品文档引用，退役属另行决策。
- Create: `deploy/gauss-switch-runbook.md`
- Modify: `README.md:16` 附近、`deploy/deploy.md:157-158,184`、`docs/table_design.md` 尾注

**Interfaces:**
- Consumes: 无代码依赖（backfill_asset_tags standalone，`sys.path` 自插入，无 import 方）。
- Produces: runbook = Task 6 的执行脚本；文档口径与新链一致。

- [ ] **Step 1: 核实并删除脚本**

Run: `grep -rn "backfill_asset_tags" --include='*.py' --include='*.md' src/ tests/ deploy/ README.md docs/ | grep -v superpowers`
Expected: 除脚本自身与历史 spec/plan 外零引用 → `git rm scripts/backfill_asset_tags.py`

- [ ] **Step 2: 写 runbook（deploy/gauss-switch-runbook.md）**

内容骨架（每步含验证命令）：
1. 前置门禁：Task 4 Step 3 彩排 PASS；
2. drop 旧 schema（用户已授权）：`LD_LIBRARY_PATH=… .venv/bin/python -c`（psycopg2 连接执行 `DROP SCHEMA IF EXISTS tagplatform CASCADE`，凭据取 `.env` 注释块）；
3. 激活 `.env` Gauss 三行（取消注释 `TAGPLT_DATABASE_URL` / `TAGPLT_DATABASE_PASSWORD` / `TAGPLT_DB_SCHEMA`；`TAGPLT_DATABASE_PATH` 留着不冲突——URL 优先）；
4. `LD_LIBRARY_PATH=… .venv/bin/python -m alembic upgrade head` → 验证 `tagplatform.alembic_version = 'v4_0001'` 且 4 表在场；
5. 启动：`LD_LIBRARY_PATH=/workspace/gaussvector/driver-py39/lib .venv/bin/python -m uvicorn run_server:app --host 0.0.0.0 --port 8102`；
6. Excel 重导：Web 登录 → 标签导入 → `data/MovieTags/movietags-qr1.xlsx` → 验证 `tag_catalog=16`、`tag_define=236`、目录名中文正常；
7. 冒烟：`/api/v1/metrics` 返回 200，标签列表 236 条；
8. 回退路径：`.env` Gauss 三行重新注释 → 重启（回落本地 SQLite，旧 `data/tagplatform-v3.db` 原地保留，但其 `alembic_version=0024` 与新链不兼容——回退开发态需删库重建 + Excel 重导）。

- [ ] **Step 3: 文档口径收口**

- `deploy/deploy.md:157-158,184`：删"旧库 + 新代码先 upgrade"与"跑删表迁移（0024）"叙述，改为"旧 0024 血统库与新链不兼容：删库 → `alembic upgrade head` → Excel 重导"；新增指针到 gauss-switch-runbook.md。
- `README.md` 快速开始处补一行：切换 Gauss 见 `deploy/gauss-switch-runbook.md`。
- `docs/table_design.md` 文末加两行附注：2026-12-08 迁移链清零为 v4_0001 单基线，历史彩排口径仅存档。

- [ ] **Step 4: 验证 + Commit**

Run: `.venv/bin/python -m pytest -q`（全绿）；`grep -rn "0024" deploy/ README.md`（零残留，docs/table_design.md 历史附注除外）

```bash
git add -A scripts/ deploy/ README.md docs/table_design.md
git commit -m "chore(deploy): backfill_asset_tags 退役与 Gauss 切换 runbook 入库"
```

### Task 6: 上线切换执行（ops，需用户在场确认）

**Files:** 无代码改动；执行 `deploy/gauss-switch-runbook.md`。

**Interfaces:**
- Consumes: Task 1–5 全部产物；runbook。
- Produces: 8102 服务运行在 Gauss 上，ragdb `tagplatform` schema 持有全量标签库。

- [ ] **Step 1: 彩排门禁**

Run: Task 4 Step 3 命令。Expected: PASS（不通过则停，回 Task 3/4 排查）

- [ ] **Step 2: drop 旧 schema（破坏性，用户在场再确认一次）**

向用户复述动作（ragdb `tagplatform` 整 schema 删除，设计已授权）后执行 runbook 第 2 步。
验证：`select count(*) from pg_tables where schemaname='tagplatform'` = 0

- [ ] **Step 3: 激活 .env + 基线升级**

按 runbook 第 3–4 步执行。
验证：`alembic_version='v4_0001'`，4 表在场，索引名含 `ux_pre_tag_catalog`/`ux_pre_tag_candidate`

- [ ] **Step 4: 启动服务 + Excel 重导**

按 runbook 第 5–6 步执行（服务由用户终端启动）。
验证：`tag_catalog=16`、`tag_define=236`、中文目录名 SELECT 原样返回

- [ ] **Step 5: 冒烟验证**

`curl -s http://127.0.0.1:8102/api/v1/metrics`（登录态按平台口径）+ 前端标签列表页目检 236 条、中文正常。
Expected: 全部通过 → 切换完成；失败则走 runbook 第 8 步回退。

---

## 任务依赖

Task 1 → Task 2 → Task 3 → Task 4 → Task 5 → Task 6（线性；Task 6 是 ops 执行，前置门禁为 Task 4 真库彩排）。
