"""TagLibraryRepository 的 SQLAlchemy 实现（数据层重构 Task 6）。

会话持有两种形态（构造入参二选一）：

- `sessionmaker`（或任何返回 Session 的可调用）：**自管事务**——每次调用
  开短会话、一事务内提交（merge_new_tag 的批量调用方语义）；
- 现成 `Session`：**调用方事务**——`merge_new_tag` 只 flush 不 commit
  不关闭，由调用方统一提交（审核动作 apply_review 的"审核结果与新词
  入库同事务"旧语义，承接原 `ingest.record_tag_definition` 的"调用方
  负责 commit"）。**例外——`import_from_rows`**：它包的 `run_governance`
  内部自带 `session.commit()`（pipeline"导入任务摘要落库并提交"段），
  两种形态下提交都由治理流水线完成，传 Session 的调用方事务会在调用
  内被提交（T9 治理区改造时收敛此契约）。

`merge_new_tag` 的函数体自 record_tag_definition 迁移（幂等建行、
_next_tag_id 稳定 id、embedding 统一口径、tag_change_log 留痕）；原函数
在 ingest.py 保留至 T9 统一清理，实现不依赖它（T9 删函数不破坏本包）。

分层：本模块属 capabilities.storage.repositories——import
`tagplatform.services.*`（library / governance）是控制者裁定下本包的
显式豁免（见包 `__init__` docstring）。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from tagplatform.capabilities.storage.models import TagChangeLog, TagDefine
from tagplatform.capabilities.vectors import encode_vector
from tagplatform.services.tags.governance import GovernanceResult, TagRow, run_governance
from tagplatform.services.tags.library import (
    TagLibrary,
    load_library,
    parse_aliases,
    tag_embedding_text,
    try_load_library,
)


class SqlTagLibraryRepository:
    """标签库读写仓储（SQLAlchemy 实现）。"""

    def __init__(self, session_or_factory: Callable[[], Session] | Session,
                 *, embedder=None) -> None:
        # Session 不可调用、sessionmaker/lambda 可调用：以此区分两种形态
        self._factory: Callable[[], Session] | None = (
            session_or_factory if callable(session_or_factory) else None)
        self._session: Session | None = (
            session_or_factory if not callable(session_or_factory) else None)
        self._embedder = embedder

    @contextmanager
    def _session_scope(self):
        """会话作用域：自管形态开短会话（退出即关）；调用方形态直用不关。"""
        if self._session is not None:
            yield self._session
        else:
            assert self._factory is not None
            with self._factory() as session:
                yield session

    # ---------- 读 ----------

    def load_snapshot(self) -> TagLibrary:
        """读当前库快照（两表全量 → TagLibrary，指纹命中进程内缓存）。"""
        with self._session_scope() as session:
            return load_library(session)

    # ---------- 写：治理导入 ----------

    def import_from_rows(self, rows: list[TagRow]) -> GovernanceResult:
        """治理一批导入行落库（包 run_governance）。

        事务语义：`run_governance` 内部自带 `session.commit()`（导入任务
        摘要落库并提交段）——**调用返回时已提交**，传 Session 构造的调用
        方事务会在调用内被提交（与 merge_new_tag 的 flush-only 不同；
        T9 治理区改造时收敛）。
        """
        with self._session_scope() as session:
            return run_governance(rows, session, self._embedder)

    # ---------- 写：新词入库（原 ingest.record_tag_definition 语义） ----------

    def merge_new_tag(
        self,
        *,
        dir_id: str,
        tag_name: str,
        description: str = "",
        aliases: list[str] | None = None,
        source: dict | None = None,
    ) -> str:
        with self._session_scope() as session:
            tag_id = _merge_new_tag(
                session, dir_id=dir_id, tag_name=tag_name,
                description=description, aliases=aliases, source=source,
                embedder=self._embedder)
            if self._session is None:
                # 自管会话：一事务内提交（短会话退出即关）
                session.commit()
            return tag_id


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _dump(aliases: list[str]) -> str | None:
    return json.dumps(aliases, ensure_ascii=False) if aliases else None


def _next_tag_id(session: Session, dir_id: str, tag_name: str) -> str:
    """新标签 id：`tag_{sha1(dir_id/tag_name)[:8]}`（稳定、可复现）。"""
    digest = hashlib.sha1(f"{dir_id}/{tag_name}".encode("utf-8")).hexdigest()[:8]
    tag_id = f"tag_{digest}"
    if session.get(TagDefine, tag_id) is not None:
        tag_id = f"tag_{digest}{uuid.uuid4().hex[:4]}"
    return tag_id


def _merge_new_tag(
    session: Session, *, dir_id: str, tag_name: str, description: str = "",
    aliases: list[str] | None = None, source: dict | None = None,
    embedder=None,
) -> str:
    """新词入库：插一行 `tag_define`；同目录同名幂等返回既有 tag_id。

    自 `services/content/ingest.record_tag_definition` 逐字迁移（Task 6
    裁定：语义迁入仓储，ingest 原函数保留至 T9 清理）。目录校验经
    `try_load_library`（库不可用时跳过——与原函数 library=None 同口径，
    dir_id 的外键仍是最后防线）。只 flush 不 commit（事务归调用形态）。
    """
    name = tag_name.strip()
    if not name:
        raise ValueError("标签名不能为空")
    library = try_load_library(session)
    directory = library.directory(dir_id) if library is not None else None
    if library is not None and directory is None:
        raise ValueError(f"目录不存在: {dir_id}")

    existing = (session.query(TagDefine)
                .filter(TagDefine.dir_id == dir_id, TagDefine.tag_name == name)
                .one_or_none())
    if existing is not None:
        return existing.tag_id

    alias_list = [a.strip() for a in (aliases or []) if a.strip()]
    desc = (description or "").strip()
    embedding = (
        encode_vector(
            embedder.embed([tag_embedding_text(name, desc)], role="passage")[0])
        if embedder is not None else None
    )
    row = TagDefine(
        tag_id=_next_tag_id(session, dir_id, name),
        dir_id=dir_id,
        tag_name=name,
        tag_type="val_fixed",
        description=desc,
        aliases=_dump(alias_list),
        status="active",
        embedding=embedding,
        created_at=_now(),
        updated_at=_now(),
    )
    session.add(row)
    session.flush()
    payload = {
        "tag_id": row.tag_id,
        "dir_id": row.dir_id,
        "dir_name": directory.dir_name if directory else None,
        "tag_name": row.tag_name,
        "tag_type": row.tag_type,
        "description": row.description or "",
        "aliases": parse_aliases(row.aliases, normalize=True),
        "status": row.status,
        "source": source or {},
    }
    session.add(TagChangeLog(
        tag_id=row.tag_id, action="create",
        after_json=json.dumps(payload, ensure_ascii=False),
        operator=(source or {}).get("reviewer"), created_at=_now(),
    ))
    return row.tag_id
