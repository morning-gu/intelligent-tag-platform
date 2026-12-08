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

from tagplatform.services.tags.governance import GovernanceResult, RowError
from tagplatform.services.tags.governance.models import TagRow
from tagplatform.services.tags.library import TagLibrary

@runtime_checkable
class TagLibraryRepository(Protocol):
    """标签库读写仓储（实现见 capabilities.storage.repositories）。"""

    def load_snapshot(self) -> TagLibrary:
        """读当前库快照（tag_catalog + tag_define → TagLibrary 视图）。"""
        ...

    def import_from_rows(
        self, rows: list[TagRow], *,
        parse_errors: list[RowError] | None = None,
    ) -> GovernanceResult:
        """治理一批导入行落库（包 run_governance；T9 去任务表后的契约）。

        事务语义：治理流水线只 flush 不 commit——Session 形态构造的实现
        flush-only、提交归调用方；sessionmaker 形态仓储自持一事务内
        提交（与 merge_new_tag 同口径，T9 收敛）。治理零任务表/审计表
        写入，批次号与结果摘要随 GovernanceResult 直接返回；
        `parse_errors` 传入时进摘要（行级解析错误明细）。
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
