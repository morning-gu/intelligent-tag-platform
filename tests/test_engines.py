"""数据库引擎工厂测试（数据层重构 Task 1）。

覆盖契约：`create_engine_from_url(url)` 按方言分发——sqlite 分支逐连接
强制 foreign_keys=ON；未注册后端（如 postgresql）抛 ValueError；
`Settings.database_engine_url` 在 `database_url` 为空时回落 sqlite 文件路径。
"""

import pytest

from tagplatform.capabilities.storage.engines import create_engine_from_url
from tagplatform.settings import Settings


def test_sqlite_url_gets_pragma():
    engine = create_engine_from_url("sqlite:///:memory:")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


def test_unknown_backend_raises():
    with pytest.raises(ValueError, match="未注册数据库后端"):
        create_engine_from_url("postgresql+psycopg://u:p@h/db")


def test_settings_url_fallback():
    assert Settings(database_path="x.db").database_engine_url == "sqlite:///x.db"
    assert Settings(database_url="sqlite:///y.db").database_engine_url == "sqlite:///y.db"
