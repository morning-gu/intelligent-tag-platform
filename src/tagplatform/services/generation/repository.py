"""生成入库仓储接口（数据层重构 Task 6）。

`GenerationImportRepository`：生成 run 结果入库的边界——执行器线程（T7）
跑完 run 落盘后调 `import_run` 把 results.json 的正典结果写进
`pre_asset_tag`。接口定义在服务层（消费方零 sqlalchemy 依赖即可面向它
编程）；SQLAlchemy 实现在
`tagplatform.capabilities.storage.repositories`（见该包 docstring 的分层
裁定记录）。

本模块是 T14 分层 lint 的排除清单成员（允许 import sqlalchemy 类型，
如 PersistSummary 所在的 persist 模块）。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from tagplatform.services.generation.persist import PersistSummary


@runtime_checkable
class GenerationImportRepository(Protocol):
    """生成 run 结果入库仓储：run 目录正典 → `pre_asset_tag`。

    实现语义（与旧 persist_tags 链路逐条对齐）：
    - 读 `run_dir/results.json`（T2 协议：缺/坏 → []），行经
      `produced_tag_from_dict` 还原，按 asset 分组逐组入库；
    - `run_id` 取 `meta.json` 的 run_id（缺 meta → 行 run_id 落空）；
    - 沿用 `persist_tags` 的删旧插新 / dedup / open 自动通过 / 挂载语义
      （closed 全量入审、websearch 全量入审、finalized 不动）；
    - 相似并入的别名回写 `tag_define.aliases`（原 execute.py 的
      record_alias 循环迁入）；
    - 一事务内 commit：调用方只有执行器线程（原"不 commit、调用方统一
      提交"的任务级事务语义，随任务表一并退役）。
    """

    def import_run(self, run_dir: Path, *, origin: str) -> PersistSummary:
        """把一个 run 的生成结果入库，返回汇总（跨资产累计）。"""
        ...
