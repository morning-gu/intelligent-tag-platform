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
                "select version_num from alembic_version")).scalar() == "v4_0006"
            pre_cols = {col["name"] for col in insp.get_columns("pre_asset_tag")}
            assert "detail_json" in pre_cols
            assert "evidence_json" not in pre_cols
            mount_cols = {col["name"] for col in insp.get_columns("asset_tag")}
            assert "target_name" in pre_cols and "target_name" in mount_cols
            # fetchall 先物化再 dict：直接 dict(CursorResult) 会走
            # Result.keys() 的映射路径（'not subscriptable'）——行集合
            # 物化后才是 (name, sql) 对的序列
            idx = dict(c.execute(sa.text(
                "select name, sql from sqlite_master where type='index' "
                "and sql is not null")).fetchall())
            # v4_0005 取消 ux_pre_tag_catalog（泛化值：同 tag_id 多行共存）
            assert "ux_pre_tag_catalog" not in idx
            assert "WHERE" in idx["ux_pre_tag_candidate"]
        command.upgrade(cfg, "head")                 # 幂等：二次 upgrade 无操作
        command.downgrade(cfg, "v4_0003")            # 降级：回滚 v4_0005（重建索引）与 v4_0004（移除 target_name 列）
        insp_down = sa.inspect(engine)
        assert "target_name" not in {col["name"] for col in insp_down.get_columns("pre_asset_tag")}
        assert "target_name" not in {col["name"] for col in insp_down.get_columns("asset_tag")}
        command.upgrade(cfg, "head")                 # 降级后再升回 head 幂等
        command.downgrade(cfg, "base")
        with engine.connect() as c:
            left = {r[0] for r in c.execute(sa.text(
                "select name from sqlite_master where type='table'"))} - {
                "alembic_version"}
            assert left == set()
        engine.dispose()
    finally:
        get_settings.cache_clear()


def test_upgrade_from_v4_0003_preserves_existing_rows_with_null_target_name(tmp_path, monkeypatch):
    """既有 v4_0003 旧库升至 head：原行保留且 target_name 为 NULL，新列可正常写入。"""
    db = tmp_path / "legacy_v4_0003.db"
    monkeypatch.setenv("TAGPLT_DATABASE_PATH", str(db))
    monkeypatch.setenv("TAGPLT_DATABASE_URL", "")
    get_settings.cache_clear()
    try:
        cfg = _alembic_config()
        command.upgrade(cfg, "v4_0003")
        engine = create_engine_from_url(f"sqlite:///{db}")
        with engine.begin() as c:
            c.execute(sa.text(
                "INSERT INTO tag_catalog (dir_id, dir_name, dir_type, description, applicable_scope) "
                "VALUES ('dir_char', '人物性格', 'dir_dynamic', '角色性格', 'character')"
            ))
            c.execute(sa.text(
                "INSERT INTO tag_define (tag_id, tag_name, tag_type, description, dir_id, status) "
                "VALUES ('tag_hero', '英雄', 'val_fixed', '英雄定义', 'dir_char', 'active')"
            ))
            c.execute(sa.text(
                "INSERT INTO pre_asset_tag (asset_id, target_type, target_id, tag_id, origin, review_status) "
                "VALUES ('m1', 'character', 'C01', 'tag_hero', 'open', 'approved')"
            ))
            c.execute(sa.text(
                "INSERT INTO asset_tag (asset_id, target_type, target_id, tag_id, tag_name) "
                "VALUES ('m1', 'character', 'C01', 'tag_hero', '英雄')"
            ))
        engine.dispose()

        command.upgrade(cfg, "head")
        engine = create_engine_from_url(f"sqlite:///{db}")
        with engine.connect() as c:
            assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == "v4_0006"
            assert c.execute(sa.text(
                "SELECT target_id, target_name FROM pre_asset_tag WHERE asset_id='m1'"
            )).one() == ("C01", None)
            assert c.execute(sa.text(
                "SELECT target_id, target_name FROM asset_tag WHERE asset_id='m1'"
            )).one() == ("C01", None)
        engine.dispose()
    finally:
        get_settings.cache_clear()
