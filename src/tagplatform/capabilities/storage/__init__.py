"""数据库基础层：引擎工厂与会话工厂。

分层红线：本包不得 import fastapi（设计文档 §9.4）。
引擎创建统一经 `engines.create_engine_from_url` 按 URL 方言分发（sqlite
分支逐连接强制 WAL 与 foreign_keys=ON——SQLite 外键默认关闭，必须逐连接
开启）；本模块的 `create_engine_for(path)` 是 sqlite 文件路径口径的兼容
入口，旧调用方（测试夹具、scripts、reembed 等）零改动。

能力层定位（四层重构 Task 2）：本包是存储技术基础（引擎/会话工厂，
models.py 为 ORM 列契约）；业务查询与事务流程归服务层；防滑坡规则：
流程编排、算法、领域规则禁止入层，业务知识上限 = schema 常量。
**例外（Task 6 起的 repositories 子包）**：控制者裁定"仓储接口在 services
层定义、SQLAlchemy 实现归本包"——该子包为实现落点，允许 import
tagplatform.services.*（见其 `__init__` docstring 的裁定记录）。
"""

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from tagplatform.capabilities.storage.engines import (
    create_engine_from_url,
    register_backend,
)

__all__ = [
    "create_engine_for",
    "create_engine_from_url",
    "make_session_factory",
    "register_backend",
]


def create_engine_for(path: str) -> Engine:
    """为 SQLite 数据库创建引擎（`:memory:` 或文件路径）。

    文件库会自动确保父目录存在（如默认的 `data/`）；内部转调
    `create_engine_from_url`，每个新连接执行
    `PRAGMA journal_mode=WAL` 与 `PRAGMA foreign_keys=ON`。
    """
    return create_engine_from_url(f"sqlite:///{path}")


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """创建绑定 engine 的会话工厂。

    `expire_on_commit=False`：提交后对象属性仍可读，避免会话关闭后
    访问已提交对象触发 DetachedInstanceError。
    """
    return sessionmaker(bind=engine, expire_on_commit=False)
