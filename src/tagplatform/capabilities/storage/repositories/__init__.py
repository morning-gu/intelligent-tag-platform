"""存储仓储实现包（数据层重构 Task 6）。

`SqlGenerationImportRepository` / `SqlTagLibraryRepository`：本包的两个
SQLAlchemy 仓储实现（持会话工厂/会话，事务边界在实现内，契约语义见各类
docstring）。原服务层 Protocol 接口模块（services/generation/repository.py
与 services/tags/repository.py）已随单实现清理删除——实现类即唯一契约源，
消费方直接面向实现类编程。

分层裁定的例外（控制者 2026-12-08 裁定：SQLAlchemy 实现归本包；原
「接口定义在服务层」的形态已随上述 Protocol 删除收敛为直连实现）：
实现的语义（persist_tags 的删旧插新/自动通过、run_governance 治理
流水线、record_tag_definition 新词入库）都在服务层，因此本包模块会
import `tagplatform.services.*`——这是 capabilities 包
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
