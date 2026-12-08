"""Alembic 迁移全链与带数据升级排练测试。

覆盖：
- 空库 0001 → head 全链走通，四核心表齐全、与 ORM 对齐、FK 无违例
  （0024 起 head 只余 4 张表：tag_catalog / tag_define / pre_asset_tag /
  asset_tag——7 张历史表已删）；
- v1（0006）带数据升至 head：历史表数据随 0024 整表删除（与 0023
  "清空重开张"的用户确认同口径），v2 约束/部分唯一索引生效；
- 0017：变更日志 task_id 回填与回滚（在 0023 验收——head 已删表）；
- 0019：tag_catalog.applicable_scope 历史组合值归一、CHECK 收紧、回滚重入；
- 0020：pre_asset_tag 增列 candidate_provenance_json，存量行与索引原样保留；
- 0021：任务表 mode 与 pre_asset_tag.origin 放行 websearch、存量行逐列
  照搬、回滚丢弃 websearch 行并恢复两值约束、再升可重入（head 已删
  任务表——历史语义在 0023 验收）；
- 0023：pre_asset_tag 增 asset_name/run_id 两列、两表 asset_id 去资产外
  键并清空重开张、partial 唯一索引重建；回滚可回 0022 形态；
- 0024：删 7 张历史表 + 删 pre_asset_tag.task_id 列（索引/外键随列消失）；
  回滚按父先子后重建 7 张空表并补回列/外键/索引，roundtrip 可重入。
"""

import os
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from tagplatform.capabilities.storage import create_engine_for, make_session_factory
from tagplatform.capabilities.storage.models import (
    PreAssetTag,
    TagCatalog,
    TagDefine,
)
from tagplatform.settings import get_settings

REPO_ROOT = Path(__file__).resolve().parents[1]
TS = "2026-12-01 08:00:00"

GONE_V1_TABLES = {"review_record", "media_context", "import_batch", "generation_task"}
# 0024 删除的 7 张历史表（任务/评估/审计/账号/资产链）
DROPPED_LEGACY_TABLES = {
    "media_asset",
    "asset_build_task",
    "tag_generation_task",
    "tag_quality_evaluation",
    "tag_import_task",
    "tag_change_log",
    "user_account",
}
# head 期望 4 张核心表（0024 收口）
EXPECTED_HEAD_TABLES = {
    "tag_catalog",
    "tag_define",
    "pre_asset_tag",
    "asset_tag",
}


@pytest.fixture
def rehearsal(tmp_path):
    """临时文件库 + alembic Config（隔离 TAGPLT_DATABASE_PATH 与设置缓存）。"""
    db_path = tmp_path / "rehearsal.db"
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    old = os.environ.get("TAGPLT_DATABASE_PATH")
    os.environ["TAGPLT_DATABASE_PATH"] = str(db_path)
    get_settings.cache_clear()
    try:
        yield cfg, db_path
    finally:
        if old is None:
            os.environ.pop("TAGPLT_DATABASE_PATH", None)
        else:
            os.environ["TAGPLT_DATABASE_PATH"] = old
        get_settings.cache_clear()


def _table_names(db_path: Path) -> set[str]:
    with sqlite3.connect(str(db_path)) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _pre_columns(db_path: Path) -> set[str]:
    return {c[0] for c in _table_columns(db_path, "pre_asset_tag")}


def _fk_referents(db_path: Path, table: str) -> set[str]:
    """某表外键引用的目标表集合（PRAGMA foreign_key_list 的第 3 列）。"""
    with sqlite3.connect(str(db_path)) as conn:
        return {fk[2] for fk in conn.execute(f"PRAGMA foreign_key_list({table})")}


def _table_columns(db_path: Path, table: str) -> list[tuple]:
    with sqlite3.connect(str(db_path)) as conn:
        return [(r[1], r[2], r[3], r[4]) for r in conn.execute(f"PRAGMA table_info({table})")]


def _create_table_sql(db_path: Path, table: str) -> str | None:
    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
    return row[0] if row else None


def _index_names(db_path: Path) -> set[str]:
    with sqlite3.connect(str(db_path)) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}


def _fk_check(db_path: Path) -> list[tuple]:
    with sqlite3.connect(str(db_path)) as conn:
        return conn.execute("PRAGMA foreign_key_check").fetchall()


def test_fresh_db_full_chain(rehearsal):
    """空库 0001 → head：四核心表齐备、7 张历史表与 prompt_template 已删。"""
    cfg, db_path = rehearsal
    command.upgrade(cfg, "head")

    names = _table_names(db_path)
    assert not (GONE_V1_TABLES & names)
    assert EXPECTED_HEAD_TABLES <= names, f"缺表: {EXPECTED_HEAD_TABLES - names}"
    assert not (DROPPED_LEGACY_TABLES & names), (
        f"0024 应删的历史表仍存在: {DROPPED_LEGACY_TABLES & names}")
    assert "prompt_template" not in names

    # 0023/0024 后 pre_asset_tag 的列集与 ORM 对齐（含 asset_name / run_id、
    # 不含 task_id——0024 删列）
    pre_cols = _pre_columns(db_path)
    assert pre_cols == {c.name for c in PreAssetTag.__table__.columns}
    assert "task_id" not in pre_cols
    assert _fk_referents(db_path, "pre_asset_tag") == {"tag_define", "tag_catalog"}
    assert _fk_referents(db_path, "asset_tag") == {"tag_define"}
    assert _fk_check(db_path) == []


def test_v1_0006_upgrade_to_head_drops_legacy_and_keeps_core(rehearsal):
    """带数据彩排：0006 存量账号与父/子资产升至 head 后随 0024 整表删除
    （数据不作迁移——与 0023 清空重开张的用户确认同口径），四核心表的
    v2 约束到位。"""
    cfg, db_path = rehearsal
    command.upgrade(cfg, "0006")

    ts = "2026-11-01 08:00:00"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(
        "INSERT INTO user_account (user_id, username, password_hash, role, created_at)"
        " VALUES ('user_admin01', 'admin', 'pbkdf2$200000$salt$hash', 'admin', ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO media_asset (asset_id, asset_type, parent_id, title, duration_ms,"
        " video_uri, created_at)"
        " VALUES ('asset_movie_001', 'movie', NULL, '彩排影片', 120000, '/media/demo.mp4', ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO media_asset (asset_id, asset_type, parent_id, title, duration_ms,"
        " video_uri, created_at)"
        " VALUES ('asset_scene_001', 'scene', 'asset_movie_001', '彩排场景一', NULL, NULL, ?)",
        (ts,),
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "head")

    names = _table_names(db_path)
    assert not (GONE_V1_TABLES & names)
    assert EXPECTED_HEAD_TABLES <= names
    assert not (DROPPED_LEGACY_TABLES & names)

    # 部分唯一索引与外键约束在升级后的库上真实生效
    engine = create_engine_for(str(db_path))
    try:
        with make_session_factory(engine)() as s:
            s.add(PreAssetTag(asset_id="asset_movie_001", target_id="probe_cand",
                              candidate_name="新词", origin="open"))
            s.commit()
            s.add(PreAssetTag(asset_id="asset_movie_001", target_id="probe_cand",
                              candidate_name="新词", origin="open"))
            with pytest.raises(IntegrityError):
                s.commit()
            s.rollback()
    finally:
        engine.dispose()

    assert _fk_check(db_path) == []


def test_0017_backfills_task_id_from_after_json_and_downgrades(rehearsal):
    """0017 upgrade 回填存量 import 行的 task_id，downgrade 可回。

    head（0024）已删变更日志表——历史语义在 0023 验收。"""
    cfg, db_path = rehearsal
    command.upgrade(cfg, "0016")

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO tag_change_log (tag_id, action, after_json, operator, created_at)"
            " VALUES ('tag_legacy', 'import', '{\"kind\": \"tag\", \"task_id\": \"task_old\"}',"
            " 'governance', '2026-11-01')"
        )
        conn.execute(
            "INSERT INTO tag_change_log (tag_id, action, before_json, after_json)"
            " VALUES ('t_life', 'deprecate', '{\"status\": \"active\"}',"
            " '{\"status\": \"deprecated\"}')"
        )
        conn.execute(
            "INSERT INTO tag_change_log (tag_id, action, after_json)"
            " VALUES ('t_bad', 'import', 'not-json')"
        )
        conn.commit()

    command.upgrade(cfg, "0023")
    assert "task_id" in {c[0] for c in _table_columns(db_path, "tag_change_log")}
    assert "idx_change_log_task" in _index_names(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        rows = dict(conn.execute("SELECT tag_id, task_id FROM tag_change_log").fetchall())
    assert rows == {"tag_legacy": "task_old", "t_life": None, "t_bad": None}

    command.downgrade(cfg, "0016")
    assert "task_id" not in {c[0] for c in _table_columns(db_path, "tag_change_log")}
    assert "idx_change_log_task" not in _index_names(db_path)


def test_0019_upgrade_rehearsal(rehearsal):
    """0019 upgrade：历史逗号组合 scope 归一为首合法值，收紧 CHECK 并保留索引与外键。"""
    cfg, db_path = rehearsal
    command.upgrade(cfg, "0018")

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(
        "INSERT INTO tag_catalog (dir_id, dir_name, dir_type, description,"
        " parent_id, applicable_scope, created_at, updated_at) VALUES"
        " ('dir_root', '根', 'dir_static', '根', NULL, 'content', ?, ?),"
        " ('dir_scene', '场景', 'dir_dynamic', '场', 'dir_root', 'scene', ?, ?),"
        " ('dir_combo', '历史组合', 'dir_asset', '旧', 'dir_root', 'scene,character', ?, ?),"
        " ('dir_all', '历史全选', 'dir_dynamic', '旧', 'dir_root', 'content,scene,character', ?, ?)",
        (TS, TS, TS, TS, TS, TS, TS, TS),
    )
    conn.execute(
        "INSERT INTO tag_define (tag_id, tag_name, tag_type, description, dir_id,"
        " status, created_at, updated_at) VALUES"
        " ('tag_1', '标签', 'val_fixed', '释义', 'dir_scene', 'active', ?, ?)",
        (TS, TS),
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "head")

    with sqlite3.connect(str(db_path)) as conn:
        rows = conn.execute(
            "SELECT dir_id, dir_type, applicable_scope FROM tag_catalog ORDER BY dir_id"
        ).fetchall()
        assert rows == [
            ("dir_all", "dir_dynamic", "content"),
            ("dir_combo", "dir_asset", "scene"),
            ("dir_root", "dir_static", "content"),
            ("dir_scene", "dir_dynamic", "scene"),
        ]
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO tag_catalog (dir_id, dir_name, dir_type, description, parent_id)"
            " VALUES ('dir_default', '默认', 'dir_static', '', NULL)"
        )
        assert conn.execute(
            "SELECT applicable_scope FROM tag_catalog WHERE dir_id='dir_default'"
        ).fetchone()[0] == "content"
        conn.rollback()

    assert ("applicable_scope", "TEXT", 0, "'content'") in _table_columns(db_path, "tag_catalog")
    sql = _create_table_sql(db_path, "tag_catalog") or ""
    assert "applicable_scope IN ('content', 'scene', 'character')" in sql
    assert "'content,scene'" not in sql
    assert {"idx_tag_catalog_type", "idx_tag_catalog_scope"} <= _index_names(db_path)

    engine = create_engine_for(str(db_path))
    try:
        with make_session_factory(engine)() as s:
            s.add(TagCatalog(dir_id="dir_char", dir_name="人物", dir_type="dir_dynamic",
                             description="", parent_id="dir_root", applicable_scope="character"))
            s.commit()

            for bad in ("content,scene", "bogus"):
                s.add(TagCatalog(dir_id=f"dir_{bad}", dir_name=f"坏_{bad}",
                                 dir_type="dir_static", description="", applicable_scope=bad))
                with pytest.raises(IntegrityError):
                    s.commit()
                s.rollback()
    finally:
        engine.dispose()

    assert _fk_check(db_path) == []


def test_0019_downgrade_and_roundtrip(rehearsal):
    """0019 downgrade 回 0018 再升回 head 可重入且外键完整（往返穿 0024
    的对称重建）。"""
    cfg, db_path = rehearsal
    command.upgrade(cfg, "head")

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(
        "INSERT INTO tag_catalog (dir_id, dir_name, dir_type, description,"
        " parent_id, applicable_scope) VALUES"
        " ('dir_root', '类型', 'dir_static', '', NULL, 'content')"
    )
    conn.commit()
    conn.close()

    command.downgrade(cfg, "0018")
    assert "'content,scene'" in (_create_table_sql(db_path, "tag_catalog") or "")

    command.upgrade(cfg, "head")
    sql_head = _create_table_sql(db_path, "tag_catalog") or ""
    assert "applicable_scope IN ('content', 'scene', 'character')" in sql_head
    assert ("applicable_scope", "TEXT", 0, "'content'") in _table_columns(db_path, "tag_catalog")

    engine = create_engine_for(str(db_path))
    try:
        with make_session_factory(engine)() as s:
            s.add(TagDefine(tag_id="tag_x", tag_name="标签", tag_type="val_fixed",
                            description="", dir_id="dir_root"))
            s.commit()
    finally:
        engine.dispose()

    assert _fk_check(db_path) == []


def _insert_asset(conn, asset_id):
    """彩排用最小资产行（多次调用同一 id 会撞主键，故单列出来）。"""
    conn.execute(
        "INSERT INTO media_asset (asset_id, asset_type, parent_id, title,"
        " duration_ms, video_uri, created_at)"
        " VALUES (?, 'movie', NULL, '彩排影片', 120000, NULL, ?)",
        (asset_id, TS),
    )


def _insert_task(conn, asset_id, task_id, mode):
    conn.execute(
        "INSERT INTO tag_generation_task (task_id, asset_id, mode, status)"
        " VALUES (?, ?, ?, 'succeeded')",
        (task_id, asset_id, mode),
    )


def test_0021_upgrade_widens_mode_and_origin(rehearsal):
    """0021 upgrade：两表 CHECK 放行 websearch，存量 closed/open 行逐列照搬。

    任务表历史语义在 0023 验收（head/0024 已删表）。"""
    cfg, db_path = rehearsal
    command.upgrade(cfg, "0020")

    conn = sqlite3.connect(str(db_path))
    _insert_asset(conn, "asset_1")
    _insert_task(conn, "asset_1", "task_old", "closed")
    conn.execute(
        "INSERT INTO pre_asset_tag (asset_id, target_type, target_id,"
        " candidate_name, origin, review_status)"
        " VALUES ('asset_1', 'content', 'asset_1', '旧候选', 'open', 'pending')"
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "0021")

    with sqlite3.connect(str(db_path)) as conn:
        # 存量数据原样保留（只加宽不改值）
        assert conn.execute(
            "SELECT mode FROM tag_generation_task WHERE task_id='task_old'"
        ).fetchone() == ("closed",)
        assert conn.execute(
            "SELECT origin FROM pre_asset_tag WHERE candidate_name='旧候选'"
        ).fetchone()[0] == "open"

    command.upgrade(cfg, "0023")

    task_sql = _create_table_sql(db_path, "tag_generation_task") or ""
    pre_sql = _create_table_sql(db_path, "pre_asset_tag") or ""
    assert "mode IN ('closed', 'open', 'websearch')" in task_sql
    assert "origin IN ('closed', 'open', 'websearch')" in pre_sql
    assert {"idx_gen_task_asset", "idx_gen_task_status", "idx_gen_task_batch",
            "idx_pre_tag_asset", "idx_pre_tag_task", "idx_pre_tag_review",
            "ux_pre_tag_catalog", "ux_pre_tag_candidate"} <= _index_names(db_path)
    # 0023 清空重开张：升级链走到 0023 后候选行已清；任务表（0023 不动）
    # 存量照旧，0022 的 started_at 为空
    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM pre_asset_tag WHERE candidate_name='旧候选'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT mode, started_at FROM tag_generation_task"
            " WHERE task_id='task_old'"
        ).fetchone() == ("closed", None)

    # 新取值可落库（行经 raw SQL——ORM 类已随 0024 收口删除），旧枚举之外
    # 的取值仍被 CHECK 挡住
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO pre_asset_tag (asset_id, target_type, target_id,"
            " candidate_name, origin, task_id, review_status)"
            " VALUES ('asset_1', 'content', 'asset_1',"
            " '第33届中国电影金鸡奖最佳故事片奖', 'websearch', 'task_old', 'pending')"
        )
        conn.execute(
            "UPDATE tag_generation_task SET mode='websearch' WHERE task_id='task_old'"
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO tag_generation_task (task_id, asset_id, mode, status)"
                " VALUES ('task_bad', 'asset_1', 'dummy', 'succeeded')"
            )

    assert _fk_check(db_path) == []


def test_0021_downgrade_drops_websearch_and_roundtrips(rehearsal):
    """0021 downgrade 回 0020：丢弃 websearch 产出、恢复两值 CHECK，可再升至 0023。"""
    cfg, db_path = rehearsal
    command.upgrade(cfg, "0021")

    conn = sqlite3.connect(str(db_path))
    _insert_asset(conn, "asset_1")
    _insert_task(conn, "asset_1", "task_closed", "closed")
    _insert_task(conn, "asset_1", "task_ws", "websearch")
    for name, origin, task_id in [("闭环候选", "closed", "task_closed"),
                                  ("联网奖项", "websearch", "task_ws")]:
        conn.execute(
            "INSERT INTO pre_asset_tag (asset_id, target_type, target_id,"
            " candidate_name, origin, task_id, review_status)"
            " VALUES ('asset_1', 'content', 'asset_1', ?, ?, ?, 'pending')",
            (name, origin, task_id),
        )
    conn.commit()
    conn.close()

    command.downgrade(cfg, "0020")
    task_sql = _create_table_sql(db_path, "tag_generation_task") or ""
    pre_sql = _create_table_sql(db_path, "pre_asset_tag") or ""
    assert "mode IN ('closed', 'open')" in task_sql
    assert "origin IN ('closed', 'open')" in pre_sql
    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute(
            "SELECT task_id FROM tag_generation_task ORDER BY task_id"
        ).fetchall() == [("task_closed",)]
        assert conn.execute(
            "SELECT candidate_name FROM pre_asset_tag ORDER BY candidate_name"
        ).fetchall() == [("闭环候选",)]

    command.upgrade(cfg, "0023")
    assert "mode IN ('closed', 'open', 'websearch')" in (
        _create_table_sql(db_path, "tag_generation_task") or "")
    assert "origin IN ('closed', 'open', 'websearch')" in (
        _create_table_sql(db_path, "pre_asset_tag") or "")
    assert _fk_check(db_path) == []


def test_0020_preserves_old_candidate_and_indexes(rehearsal):
    cfg, db_path = rehearsal
    command.upgrade(cfg, "0019")
    indexes = _index_names(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO media_asset (asset_id, asset_type, title) VALUES"
            " ('old-film', 'movie', '旧影片')"
        )
        conn.execute(
            "INSERT INTO pre_asset_tag (asset_id, target_type, target_id, origin,"
            " candidate_name) VALUES ('old-film', 'content', 'old-film', 'open', '旧候选')"
        )
    # 0020 的语义在 0020 验收：增列不改值、索引原样（0023 起两表清空重开张）
    command.upgrade(cfg, "0020")
    with sqlite3.connect(db_path) as conn:
        assert conn.execute(
            "SELECT candidate_name, candidate_provenance_json FROM pre_asset_tag"
        ).fetchone() == ("旧候选", None)
    command.upgrade(cfg, "head")
    with sqlite3.connect(db_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM pre_asset_tag"
        ).fetchone()[0] == 0
    command.downgrade(cfg, "0019")
    assert "candidate_provenance_json" not in _pre_columns(db_path)
    assert _index_names(db_path) == indexes
    assert _fk_check(db_path) == []


def test_0023_clears_tables_drops_media_asset_fk_and_adds_columns(rehearsal):
    """0023：清空重开张、asset_id 去 FK、增 asset_name/run_id、索引与约束保留。"""
    cfg, db_path = rehearsal
    command.upgrade(cfg, "0022")

    conn = sqlite3.connect(str(db_path))
    _insert_asset(conn, "asset_1")
    _insert_task(conn, "asset_1", "task_old", "closed")
    conn.execute(
        "INSERT INTO tag_catalog (dir_id, dir_name, dir_type, description)"
        " VALUES ('dir_root', '根', 'dir_static', '')"
    )
    conn.execute(
        "INSERT INTO tag_define (tag_id, tag_name, tag_type, description, dir_id)"
        " VALUES ('tag_1', '标签', 'val_fixed', '释义', 'dir_root')"
    )
    conn.execute(
        "INSERT INTO pre_asset_tag (asset_id, target_type, target_id, tag_id,"
        " origin, task_id, review_status)"
        " VALUES ('asset_1', 'content', 'asset_1', 'tag_1', 'closed',"
        " 'task_old', 'pending')"
    )
    conn.execute(
        "INSERT INTO asset_tag (asset_id, target_type, target_id, tag_id, tag_name)"
        " VALUES ('asset_1', 'content', 'asset_1', 'tag_1', '标签')"
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "head")

    # 清空重开张（用户已确认：旧任务链数据不作迁移）
    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM pre_asset_tag").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM asset_tag").fetchone()[0] == 0

    # 增列到位、外键解除（其余外键保留；0024 又摘了 task_id 外键）
    assert {"asset_name", "run_id"} <= _pre_columns(db_path)
    assert "task_id" not in _pre_columns(db_path)
    assert _fk_referents(db_path, "pre_asset_tag") == {
        "tag_define", "tag_catalog"}
    assert _fk_referents(db_path, "asset_tag") == {"tag_define"}

    # 索引全量重建（含 partial 唯一索引；idx_pre_tag_task 随 0024 列删除）
    assert {"idx_pre_tag_asset", "idx_pre_tag_review",
            "ux_pre_tag_catalog", "ux_pre_tag_candidate",
            "idx_asset_tag_asset", "idx_asset_tag_tag"} <= _index_names(db_path)
    assert "idx_pre_tag_task" not in _index_names(db_path)

    # 行为验收：无资产行可入库、tag_id 外键与 partial 唯一仍生效
    engine = create_engine_for(str(db_path))
    try:
        with make_session_factory(engine)() as s:
            s.add(PreAssetTag(asset_id="tt_no_asset", target_id="tt_no_asset",
                              candidate_name="新词", origin="open",
                              run_id="run-20261208-060000-ab12",
                              asset_name="无资产行的影片"))
            s.commit()
            s.add(PreAssetTag(asset_id="tt_no_asset", target_id="tt_no_asset",
                              candidate_name="新词", origin="open"))
            with pytest.raises(IntegrityError):
                s.commit()
            s.rollback()
            s.add(PreAssetTag(asset_id="tt_no_asset", target_id="tt_no_asset",
                              tag_id="tag_nope", origin="closed"))
            with pytest.raises(IntegrityError):
                s.commit()
            s.rollback()
    finally:
        engine.dispose()

    assert _fk_check(db_path) == []


def test_0023_downgrade_restores_fk_and_roundtrips(rehearsal):
    """0023 downgrade 回 0022：去两列、恢复 asset_id 外键，再升至 head 可重入。"""
    cfg, db_path = rehearsal
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0022")

    assert "asset_name" not in _pre_columns(db_path)
    assert "run_id" not in _pre_columns(db_path)
    assert _fk_referents(db_path, "pre_asset_tag") == {
        "media_asset", "tag_define", "tag_catalog", "tag_generation_task"}
    assert _fk_referents(db_path, "asset_tag") == {"media_asset", "tag_define"}
    assert {"idx_pre_tag_asset", "idx_pre_tag_task", "idx_pre_tag_review",
            "ux_pre_tag_catalog", "ux_pre_tag_candidate",
            "idx_asset_tag_asset", "idx_asset_tag_tag"} <= _index_names(db_path)

    command.upgrade(cfg, "head")
    assert {"asset_name", "run_id"} <= _pre_columns(db_path)
    assert "task_id" not in _pre_columns(db_path)
    assert _fk_referents(db_path, "pre_asset_tag") == {
        "tag_define", "tag_catalog"}
    assert _fk_check(db_path) == []


def test_0024_drops_legacy_tables_and_task_id(rehearsal):
    """0024：删 7 张历史表 + pre_asset_tag.task_id（列/索引/外键一起消失）。"""
    cfg, db_path = rehearsal
    command.upgrade(cfg, "0023")

    conn = sqlite3.connect(str(db_path))
    _insert_asset(conn, "asset_1")
    _insert_task(conn, "asset_1", "task_old", "closed")
    conn.execute(
        "INSERT INTO pre_asset_tag (asset_id, target_type, target_id, origin,"
        " task_id, candidate_name, review_status)"
        " VALUES ('asset_1', 'content', 'asset_1', 'open', 'task_old',"
        " '存活候选', 'pending')"
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "head")

    names = _table_names(db_path)
    assert not (DROPPED_LEGACY_TABLES & names)
    assert EXPECTED_HEAD_TABLES <= names
    # pre 行本身保留（删的是 task_id 列，非清表——0023 才清空重开张）
    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute(
            "SELECT candidate_name, run_id, asset_name FROM pre_asset_tag"
        ).fetchall() == [("存活候选", None, None)]
    assert "task_id" not in _pre_columns(db_path)
    assert "idx_pre_tag_task" not in _index_names(db_path)
    assert _fk_referents(db_path, "pre_asset_tag") == {"tag_define", "tag_catalog"}
    assert _fk_check(db_path) == []


def test_0024_downgrade_recreates_tables_and_roundtrips(rehearsal):
    """0024 downgrade 回 0023：按父先子后重建 7 张空表、补回 task_id 列 +
    外键 + 索引；再升至 head 可重入。"""
    cfg, db_path = rehearsal
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0023")

    names = _table_names(db_path)
    assert DROPPED_LEGACY_TABLES <= names, (
        f"downgrade 应重建历史表: {DROPPED_LEGACY_TABLES - names}")
    # 重建为空表（数据已弃，不回填）
    with sqlite3.connect(str(db_path)) as conn:
        for table in sorted(DROPPED_LEGACY_TABLES):
            assert conn.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0

    assert "task_id" in _pre_columns(db_path)
    assert "idx_pre_tag_task" in _index_names(db_path)
    assert _fk_referents(db_path, "pre_asset_tag") == {
        "tag_define", "tag_catalog", "tag_generation_task"}
    assert _fk_check(db_path) == []

    command.upgrade(cfg, "head")
    assert not (DROPPED_LEGACY_TABLES & _table_names(db_path))
    assert "task_id" not in _pre_columns(db_path)
    assert _fk_check(db_path) == []
