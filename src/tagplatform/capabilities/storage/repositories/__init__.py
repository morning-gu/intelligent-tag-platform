"""存储仓储实现包（数据层重构 Task 6）。

接口（`GenerationImportRepository` / `TagLibraryRepository`）定义在服务层
（`services/generation/repository.py` / `services/tags/repository.py`——
消费方在服务/编排侧可以零 sqlalchemy 依赖地编程）；本包放它们的
SQLAlchemy 实现（持会话工厂，事务边界在实现内）。

分层裁定的例外（控制者 2026-12-08 裁定：接口在 services 层定义、
SQLAlchemy 实现归本包）：实现的语义（persist_tags 的删旧插新/自动通过、
run_governance 治理流水线、record_tag_definition 新词入库）都在服务层，
因此本包模块会 import `tagplatform.services.*`——这是 capabilities 包
"不得反向 import"红线的**显式豁免，仅限本包**（T14 分层 lint 只检查
services 侧的 sqlalchemy import）。业务知识仍以服务层为唯一事实，本包
只做"会话持有 + 事务编排"的装配。
"""

from tagplatform.capabilities.storage.repositories.generation import (
    SqlGenerationImportRepository,
)
from tagplatform.capabilities.storage.repositories.library import (
    SqlTagLibraryRepository,
    append_tag_alias,
)

__all__ = [
    "SqlGenerationImportRepository",
    "SqlTagLibraryRepository",
    "append_tag_alias",
]
