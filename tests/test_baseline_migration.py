"""单条基线迁移 v4_0001 的升级/幂等/降级测试。

Gauss 后端 Task 3（迁移链清零）：删除 0001–0024 共 24 步历史链后，
新链只有一条基线迁移 `v4_0001`（down_revision=None）。本测试验收：

- 空库 `alembic upgrade head` 一步建全 4 张核心表
  （tag_catalog / tag_define / pre_asset_tag / asset_tag）且仅此 4 表；
- alembic_version 落 `v4_0001`（旧链 0024 的库与本链不兼容，
  删库重建口径，runbook 另记）；
- 双方言 partial 唯一索引 `ux_pre_tag_catalog` / `ux_pre_tag_candidate`
  在 SQLite 上带 WHERE 子句（`sqlite_where` 生效的证据）；
- 二次 `upgrade head` 幂等无操作；
- `downgrade base` 后除 alembic_version 外全部表消失（downgrade 可达）。

Config 脚手架沿用旧 test_migrations 的构造：alembic.ini + 显式
script_location，URL 经 TAGPLT_DATABASE_PATH / TAGPLT_DATABASE_URL
环境变量由 env.py 动态解析（不硬编码）。
"""

from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from tagplatform.capabilities.storage import create_engine_from_url
from tagplatform.settings import get_settings

REPO_ROOT = Path(__file__).resolve().parents[1]


def _alembic_config() -> Config:
    """alembic Config（同旧 test_migrations 的构造：ini + script_location）。"""
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    return cfg


def test_baseline_upgrade_idempotent_and_downgrade(tmp_path, monkeypatch):
    db = tmp_path / "baseline.db"
    monkeypatch.setenv("TAGPLT_DATABASE_PATH", str(db))
    monkeypatch.setenv("TAGPLT_DATABASE_URL", "")
    get_settings.cache_clear()
    try:
        cfg = _alembic_config()
        command.upgrade(cfg, "head")
        engine = create_engine_from_url(f"sqlite:///{db}")
        insp = sa.inspect(engine)
        tables = {t for t in insp.get_table_names() if t != "alembic_version"}
        assert tables == {"tag_catalog", "tag_define", "pre_asset_tag", "asset_tag"}
        with engine.connect() as c:
            assert c.execute(sa.text(
                "select version_num from alembic_version")).scalar() == "v4_0001"
            # fetchall 先物化再 dict：直接 dict(CursorResult) 会走
            # Result.keys() 的映射路径（'not subscriptable'）——行集合
            # 物化后才是 (name, sql) 对的序列
            idx = dict(c.execute(sa.text(
                "select name, sql from sqlite_master where type='index' "
                "and sql is not null")).fetchall())
            assert "WHERE" in idx["ux_pre_tag_catalog"]
            assert "WHERE" in idx["ux_pre_tag_candidate"]
        command.upgrade(cfg, "head")                 # 幂等：二次 upgrade 无操作
        command.downgrade(cfg, "base")
        with engine.connect() as c:
            left = {r[0] for r in c.execute(sa.text(
                "select name from sqlite_master where type='table'"))} - {
                "alembic_version"}
            assert left == set()
        engine.dispose()
    finally:
        get_settings.cache_clear()
