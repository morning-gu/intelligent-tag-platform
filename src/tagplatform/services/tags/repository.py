"""标签库仓储接口（数据层重构 Task 6，控制者裁决 R2）。

`TagLibraryRepository`：标签库（tag_catalog / tag_define 两表）的读快照
与写入口——生成装配取活库（load_snapshot）、治理导入落库
（import_from_rows）、审核通过的新词入库（merge_new_tag）。接口定义在
服务层；SQLAlchemy 实现在
`tagplatform.capabilities.storage.repositories`。

本模块是 T14 分层 lint 的排除清单成员（允许 import sqlalchemy 相关
类型——实现语义所在的 governance / library 模块链）。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from tagplatform.services.tags.governance import GovernanceResult
from tagplatform.services.tags.governance.models import TagRow
from tagplatform.services.tags.library import TagLibrary

@runtime_checkable
class TagLibraryRepository(Protocol):
    """标签库读写仓储（实现见 capabilities.storage.repositories）。"""

    def load_snapshot(self) -> TagLibrary:
        """读当前库快照（tag_catalog + tag_define → TagLibrary 视图）。"""
        ...

    def import_from_rows(self, rows: list[TagRow]) -> GovernanceResult:
        """治理一批导入行落库（包 run_governance；去任务表改造见 T9）。

        事务语义：run_governance 内部自带 commit（导入任务摘要落库并
        提交段）——**调用返回时已提交**；传 Session 构造实现的调用方事务
        会在调用内被提交（与 merge_new_tag 的 flush-only 不同，T9 收敛）。
        """
        ...

    def merge_new_tag(
        self,
        *,
        dir_id: str,
        tag_name: str,
        description: str = "",
        aliases: list[str] | None = None,
        source: dict | None = None,
    ) -> str:
        """新词入库：写一行 `tag_define`，返回 tag_id（承接原
        `ingest.record_tag_definition` 语义）。

        - 同目录同名幂等：返回既有行的 tag_id，不重复建行；
        - `source`：留痕进 tag_change_log（reviewer 记 operator，
          其余键进 after_json 供追溯——原 record_tag_definition 同口径）；
        - 会话形态（实现构造入参）：session_factory 时一事务内提交；传入
          现成 Session 时只 flush、由调用方统一提交（审核事务同提交的
          旧语义）。
        """
        ...
