"""GenerationImportRepository 的 SQLAlchemy 实现（数据层重构 Task 6）。

事务边界：实现持 `session_factory`，`import_run` 内 `with factory() as s:`
一事务——删旧插新、自动通过挂载、别名回写、commit 全部原子落库（调用方
只有执行器线程，见接口 docstring 的语义裁定）。

分层：本模块属 capabilities.storage.repositories——控制者裁定的
"接口在 services 层、SQLAlchemy 实现归本包"落地处，因此 import
`tagplatform.services.*`（persist_tags / T2 协议）是本包
的显式豁免（见包 `__init__` docstring）；业务语义仍以服务层为唯一事实。
别名回写（append_tag_alias，Task 9 前住 services.content.ingest）已随
ingest 的 DB 写函数清理迁入本包（repositories.library）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from sqlalchemy.orm import Session

from tagplatform.capabilities.storage.repositories.library import append_tag_alias
from tagplatform.services.generation.base import ProducedTag
from tagplatform.services.generation.persist import PersistSummary, persist_tags
from tagplatform.services.generation.results import produced_tag_from_dict
from tagplatform.services.runs.protocol import read_meta, read_results

logger = logging.getLogger(__name__)


class SqlGenerationImportRepository:
    """生成 run 结果入库仓储（SQLAlchemy 实现）。

    `session_factory`：`sessionmaker`（或任何返回 Session 的可调用对象）；
    import_run 每次调用开一个短会话、一事务内提交后关闭。
    """

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    def import_run(self, run_dir: Path, *, origin: str) -> PersistSummary:
        """读 run 目录正典结果按资产分组入库，跨资产累计汇总。"""
        run_dir = Path(run_dir)
        meta = read_meta(run_dir) or {}
        run_id = meta.get("run_id")
        run_id = str(run_id) if run_id else None
        # 按资产分组（保持行序，同资产行进同一组——dedup 在组内生效）
        grouped: dict[str, tuple[str, list[ProducedTag]]] = {}
        for row in read_results(run_dir):
            asset_id, asset_name, tag = produced_tag_from_dict(row)
            if asset_id not in grouped:
                grouped[asset_id] = (asset_name, [])
            grouped[asset_id][1].append(tag)

        total = PersistSummary(cleared=0, inserted=0, skipped_finalized=0)
        with self._session_factory() as session:
            for asset_id, (asset_name, tags) in grouped.items():
                summary = persist_tags(
                    session, asset_id, None, tags, origin,
                    asset_name=asset_name, run_id=run_id)
                _absorb(total, summary)
                _record_aliases(session, tags, asset_id=asset_id,
                                run_id=run_id, origin=origin)
            session.commit()
        return total


def _absorb(total: PersistSummary, part: PersistSummary) -> None:
    """把单资产的入库汇总累计进 run 级汇总（inserted_tags 一并收集）。"""
    total.cleared += part.cleared
    total.inserted += part.inserted
    total.skipped_finalized += part.skipped_finalized
    total.auto_approved += part.auto_approved
    total.mounted += part.mounted
    total.inserted_tags.extend(part.inserted_tags)


def _record_aliases(session: Session, tags: list[ProducedTag], *,
                    asset_id: str, run_id: str | None,
                    origin: str) -> None:
    """相似并入的别名回写 `tag_define.aliases`（原 execute.py 循环迁入）。

    失败不影响导入主流程（同旧链路口径：记 warning，人工可重放——
    append_tag_alias 幂等）。
    """
    for tag in tags:
        if tag.origin == "catalog" and tag.alias_name and tag.tag_id:
            try:
                append_tag_alias(
                    session, tag_id=tag.tag_id, alias=tag.alias_name,
                    source={"asset_id": asset_id, "run_id": run_id,
                            "origin": origin, "auto": True})
            except (OSError, ValueError) as exc:
                logger.warning("别名预览写入失败：%s", exc)
