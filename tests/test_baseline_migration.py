"""空库及已有四表基线的升级、幂等与降级。"""

from pathlib import Path

import pytest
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


@pytest.mark.parametrize("existing", [False, True])
def test_baseline_upgrade_idempotent_and_downgrade(tmp_path, monkeypatch, existing):
    db = tmp_path / "baseline.db"
    monkeypatch.setenv("TAGPLT_DATABASE_PATH", str(db))
    monkeypatch.setenv("TAGPLT_DATABASE_URL", "")
    get_settings.cache_clear()
    try:
        cfg = _alembic_config()
        if existing:
            command.upgrade(cfg, "v4_0001")
        command.upgrade(cfg, "head")
        engine = create_engine_from_url(f"sqlite:///{db}")
        insp = sa.inspect(engine)
        tables = {t for t in insp.get_table_names() if t != "alembic_version"}
        assert tables == {"tag_catalog", "tag_define", "pre_asset_tag",
                          "asset_tag", "asset_meme_tag", "asset_summary_embedding"}
        with engine.connect() as c:
            assert c.execute(sa.text(
                "select version_num from alembic_version")).scalar() == "v4_0004"
            # fetchall 先物化再 dict：直接 dict(CursorResult) 会走
            # Result.keys() 的映射路径（'not subscriptable'）——行集合
            # 物化后才是 (name, sql) 对的序列
            idx = dict(c.execute(sa.text(
                "select name, sql from sqlite_master where type='index' "
                "and sql is not null")).fetchall())
            # v4_0004 取消 ux_pre_tag_catalog（泛化值：同 tag_id 多行共存）
            assert "ux_pre_tag_catalog" not in idx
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
