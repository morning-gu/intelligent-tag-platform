"""Gauss 彩排门禁（env 门控）：真库一次性 schema 上全链验收。

Gauss 后端 Task 4：Task 1 钩子 / Task 2 ensure_schema / Task 3 基线链
各自已有 sqlite 口径单测，但 Gauss 线上行为——多 host creator 选主、
server_version shim、SQL_ASCII 服务端的中文往返、pg_indexes 侧 partial
唯一索引 WHERE——只有真库能证。本测试是生产切换（Task 6，runbook）前
的强制门禁：

- 进程 env 带 `TAGPLT_GAUSS_REHEARSAL=1` + 彩排专用连接变量
  （`TAGPLT_GAUSS_REHEARSAL_URL` / `_PASSWORD`）时才运行，默认 SKIP：
  共享 Gauss 实例多租户（12+ schema），绝不能进常规测试套件；
- 凭据只经专用变量进进程 env，测试体内转正成 `TAGPLT_DATABASE_*`
  （conftest 会在 import 期无条件清空这三变量，shell 直设会被压掉），
  密码永不落仓库；连接值取自 `.env` 注释块（人工逐行复制）；
- 全链 = `alembic upgrade head` 在一次性 `tagplatform_rehearsal` schema
  冷启动（ensure_schema 幂等补建）→ 四表断言 → pg_indexes 侧 partial
  唯一索引 WHERE 断言 → 中文往返（SQL_ASCII + creator client_encoding
  =UTF8 红线）→ 清场；
- 清场在 finally：断言失败也必须删 rehearsal schema（共享库纪律，
  schema 不得泄漏）——计划原稿的 drop 在 try 尾部，断言失败即被跳过。
"""

import os
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from tagplatform.capabilities.storage import create_engine_from_url
from tagplatform.settings import get_settings

REPO_ROOT = Path(__file__).resolve().parents[1]
REHEARSAL_SCHEMA = "tagplatform_rehearsal"

pytestmark = pytest.mark.skipif(
    not os.environ.get("TAGPLT_GAUSS_REHEARSAL"),
    reason="需显式 TAGPLT_GAUSS_REHEARSAL=1 + TAGPLT_GAUSS_REHEARSAL_URL（见 deploy/gauss-switch-runbook.md）")


def _drop_rehearsal_schema(engine: sa.engine.Engine) -> None:
    """幂等清场：先查 pg_namespace 再 drop cascade（只删 rehearsal schema）。

    不用 `drop schema if exists`：Gauss 9.2 血统不赌 IF EXISTS 行为，沿用
    engines.ensure_schema 的 pg_namespace 查询口径。schema 名是测试内常量，
    绝不触碰共享库其他 schema（tagplatform 等由 Task 6 按授权处理）。
    """
    with engine.begin() as c:
        exists = c.execute(sa.text(
            "select 1 from pg_namespace where nspname = :s"),
            {"s": REHEARSAL_SCHEMA}).scalar()
        if exists:
            c.execute(sa.text(f"drop schema {REHEARSAL_SCHEMA} cascade"))


def test_gauss_rehearsal_full_chain(monkeypatch):
    # 连接走专用变量（conftest 无条件清空 TAGPLT_DATABASE_* 三变量，shell 直设
    # 会被清掉）：测试体内注入，晚于 conftest 生效。凭据从 .env 注释块取，不入库。
    monkeypatch.setenv("TAGPLT_DATABASE_URL", os.environ["TAGPLT_GAUSS_REHEARSAL_URL"])
    monkeypatch.setenv("TAGPLT_DATABASE_PASSWORD",
                       os.environ.get("TAGPLT_GAUSS_REHEARSAL_PASSWORD", ""))
    monkeypatch.setenv("TAGPLT_DB_SCHEMA", REHEARSAL_SCHEMA)
    get_settings.cache_clear()
    engine = None
    try:
        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        command.upgrade(cfg, "head")
        engine = create_engine_from_url(get_settings().database_engine_url)
        with engine.connect() as c:
            tabs = {r[0] for r in c.execute(sa.text(
                "select tablename from pg_tables where schemaname=:s"),
                {"s": REHEARSAL_SCHEMA})}
            assert {"tag_catalog", "tag_define", "pre_asset_tag", "asset_tag"} <= tabs
            defs = [r[0] for r in c.execute(sa.text(
                "select indexdef from pg_indexes where schemaname=:s"
                " and indexname in ('ux_pre_tag_candidate',)"),
                {"s": REHEARSAL_SCHEMA})]
            # v4_0004 取消 ux_pre_tag_catalog（泛化值：同 tag_id 多行共存），
            # 候选名部分唯一索引保留且必须带 WHERE
            assert len(defs) == 1 and all("WHERE" in d for d in defs)
        with engine.begin() as c:   # 中文往返（SQL_ASCII + client_encoding 红线）
            c.execute(sa.text(
                "insert into tag_catalog (dir_id, dir_name, dir_type, description)"
                " values ('smoke_cn', :n, 'dir_static', :d)"),
                {"n": "彩排中文目录", "d": "中文往返验证"})
            got = c.execute(sa.text(
                "select dir_name from tag_catalog where dir_id='smoke_cn'")).scalar()
            assert got == "彩排中文目录"
    finally:
        # 清场保证（对计划原稿的加固）：drop 从 try 尾部移进 finally——原稿
        # 断言失败即跳过尾部 drop，rehearsal schema 泄漏在共享库上。引擎可能
        # 尚未建（upgrade 即败）→ 现场补一个只用于清场的引擎；清场失败会顶替
        # 原异常成为失败主因——共享库泄漏必须响亮报错，不允许静默吞掉。
        try:
            if engine is None:
                engine = create_engine_from_url(get_settings().database_engine_url)
            _drop_rehearsal_schema(engine)
        finally:
            if engine is not None:
                engine.dispose()
            get_settings.cache_clear()
