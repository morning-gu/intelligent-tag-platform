"""标签库读写仓储的 SQLAlchemy 实现（数据层重构 Task 6）。

原服务层接口模块（`services/tags/repository.py` 的 Protocol）已随单实现
清理删除：`SqlTagLibraryRepository` 即唯一契约源，会话形态与事务契约见
类 docstring。T9 治理去任务表后，`import_from_rows` 包的 `run_governance`
不再内部 commit（原"导入任务摘要落库并提交"段已删），两个写方法的事务
契约收敛为同一口径：Session 形态 flush-only、sessionmaker 形态仓储自持
提交。

`merge_new_tag` 的函数体自 record_tag_definition 迁移（幂等建行、
_next_tag_id 稳定 id、embedding 统一口径）；`append_tag_alias` 自
`services.content.ingest.record_alias` 迁入（Task 9 清理 ingest 的 DB
写函数：别名追加幂等）。两函数原先的变更日志留痕段已随变更日志表删除
（数据层重构 Task 14，audit 行为随表退役；入库动作本身语义不变）。

分层：本模块属 capabilities.storage.repositories——import
`tagplatform.services.*`（library / governance）是控制者裁定下本包的
显式豁免（见包 `__init__` docstring）。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from tagplatform.capabilities.storage.models import AssetSummaryEmbedding, AssetTag, TagDefine
from tagplatform.capabilities.vectors import encode_vector
from tagplatform.services.tags.governance import GovernanceResult, RowError, TagRow, run_governance
from tagplatform.services.tags.library import (
    TagLibrary,
    load_library,
    parse_aliases,
    tag_embedding_text,
    try_load_library,
)


class SqlTagLibraryRepository:
    """标签库读写仓储（SQLAlchemy 实现；原服务层 Protocol 删除后即唯一
    契约源）。

    标签库（tag_catalog / tag_define 两表）的读快照与写入口——生成装配
    取活库（load_snapshot）、治理导入落库（import_from_rows）、审核通过
    的新词入库（merge_new_tag）。

    会话持有两种形态（构造入参二选一）：

    - `sessionmaker`（或任何返回 Session 的可调用）：**自管事务**——每次
      调用开短会话、一事务内提交（merge_new_tag / import_from_rows 的
      批量调用方语义）；
    - 现成 `Session`：**调用方事务**——只 flush 不 commit 不关闭，由调用
      方统一提交（审核动作 apply_review 的"审核结果与新词入库同事务"旧
      语义，承接原 `ingest.record_tag_definition` 的"调用方负责
      commit"）。

    T9 治理去任务表后两个写方法收敛为同一口径：Session 形态 flush-only、
    sessionmaker 形态仓储自持提交。`merge_new_tag` 同目录同名幂等（返回
    既有行的 tag_id，不重复建行）；`source` 为调用方语义锚点（变更日志表
    删除后不再落库，形参保留兼容既有调用方）。
    """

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
        """读当前库快照（tag_catalog + tag_define → TagLibrary 视图；
        两表全量，指纹命中进程内缓存）。"""
        with self._session_scope() as session:
            return load_library(session)

    def load_asset_content_tags(self) -> dict[str, dict[str, tuple[str, ...]]]:
        """读取业务库已入库的影片通用全片标签（仅 asset_tag.target_type='content'，不读独立热梗）。"""
        with self._session_scope() as session:
            rows = (
                session.query(AssetTag.asset_id, TagDefine.dir_id, AssetTag.tag_name)
                .join(TagDefine, AssetTag.tag_id == TagDefine.tag_id)
                .filter(AssetTag.target_type == "content")
                .all()
            )
        grouped: dict[str, dict[str, dict[str, None]]] = defaultdict(lambda: defaultdict(dict))
        for asset_id, dir_id, tag_name in rows:
            if asset_id and dir_id and tag_name:
                grouped[str(asset_id)][str(dir_id)][str(tag_name)] = None
        return {
            asset_id: {dir_id: tuple(tags) for dir_id, tags in dirs.items()}
            for asset_id, dirs in grouped.items()
        }

    def load_summary_embeddings(self, embedding_model: str) -> dict[str, tuple[str, bytes]]:
        """读取指定嵌入模型下已预存的影视资产梗概向量。"""
        with self._session_scope() as session:
            rows = (
                session.query(
                    AssetSummaryEmbedding.asset_id,
                    AssetSummaryEmbedding.summary_sha256,
                    AssetSummaryEmbedding.embedding,
                )
                .filter(AssetSummaryEmbedding.embedding_model == embedding_model)
                .all()
            )
        return {str(aid): (str(sha), blob) for aid, sha, blob in rows}

    def upsert_summary_embeddings(
        self, embedding_model: str, items: dict[str, tuple[str, bytes]]
    ) -> None:
        """增量落盘新计算的影视资产梗概向量，供后续任务直接复用。"""
        if not items:
            return
        now = _now()
        with self._session_scope() as session:
            for asset_id, (sha, blob) in items.items():
                existing = session.get(AssetSummaryEmbedding, asset_id)
                if existing is None:
                    session.add(
                        AssetSummaryEmbedding(
                            asset_id=asset_id,
                            summary_sha256=sha,
                            embedding_model=embedding_model,
                            embedding=blob,
                            updated_at=now,
                        )
                    )
                else:
                    existing.summary_sha256 = sha
                    existing.embedding_model = embedding_model
                    existing.embedding = blob
                    existing.updated_at = now
            if self._session is None:
                session.commit()
            else:
                session.flush()

    # ---------- 写：治理导入 ----------

    def import_from_rows(
        self, rows: list[TagRow], *,
        parse_errors: list[RowError] | None = None,
    ) -> GovernanceResult:
        """治理一批导入行落库（包 run_governance；T9 去任务表后的契约）。

        事务语义（T9 治理去任务表后收敛，与 merge_new_tag 同契约）：
        Session 形态只 flush、提交归调用方；sessionmaker 形态仓储自持
        一事务内提交（短会话退出即关）。治理零任务表/审计表写入，批次号
        与结果摘要随 GovernanceResult 直接返回；`parse_errors` 传入时进
        摘要（行级解析错误明细随 GovernanceResult.summary 返回）。
        """
        with self._session_scope() as session:
            result = run_governance(rows, session, self._embedder,
                                    parse_errors=parse_errors)
            if self._session is None:
                # 自管会话：一事务内提交（短会话退出即关）
                session.commit()
            return result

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
        """新词入库：写一行 `tag_define`，返回 tag_id（承接原
        `ingest.record_tag_definition` 语义；实现细则见 `_merge_new_tag`）。

        - 同目录同名幂等：返回既有行的 tag_id，不重复建行；
        - `source`：调用方语义锚点（变更日志表删除后不再落库，Task 14；
          形参保留兼容既有调用方）；
        - 会话形态（实现构造入参）：session_factory 时一事务内提交；传入
          现成 Session 时只 flush、由调用方统一提交（审核事务同提交的
          旧语义）。
        """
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

    自 `services/content.ingest.record_tag_definition` 逐字迁移（Task 6
    裁定：语义迁入仓储，ingest 原函数保留至 T9 清理）。目录校验经
    `try_load_library`（库不可用时跳过——与原函数 library=None 同口径，
    dir_id 的外键仍是最后防线）。只 flush 不 commit（事务归调用形态）。
    变更日志留痕段已随变更日志表删除（数据层重构 Task 14）；`source`
    形参保留为调用方语义锚点（忽略不落库）。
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
    return row.tag_id


def append_tag_alias(session: Session, *, tag_id: str, alias: str,
                     source: dict | None = None) -> bool:
    """库内标签新增别名：写进 `tag_define.aliases`；已存在返回 False。

    自 `services/content.ingest.record_alias` 迁入（Task 9：ingest 的 DB
    写函数清理，语义逐字随迁——幂等追加）。消费方：审核合并（review
    service）与生成入库的别名回写（repositories.generation）。只 flush
    不 commit（事务归调用方）。update 留痕段已随变更日志表删除（数据层
    重构 Task 14）；`source` 形参保留为调用方语义锚点（忽略不落库）。
    """
    alias = alias.strip()
    if not alias:
        return False
    row = session.get(TagDefine, tag_id)
    if row is None:
        raise ValueError(f"标签不存在: {tag_id}")
    current = parse_aliases(row.aliases, normalize=True)
    if alias in current:
        return False
    row.aliases = _dump([*current, alias])
    row.updated_at = _now()
    session.flush()
    return True
