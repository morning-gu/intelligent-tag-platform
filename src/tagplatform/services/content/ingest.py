"""最近入库记录只读视图（`/ingest/preview` 的数据源）。

v2 起标签库就是 `tag_catalog` / `tag_define` 两张正式表（早期 JSON 库已删除）。
本模块原带三个入库写函数（新词入库 / 别名登记）：
- `record_tag_definition` 已在 Task 6 迁入仓储（`TagLibraryRepository.
  merge_new_tag`）；
- `record_alias` 已在 Task 9 随 ingest 的 DB 写函数清理迁入仓储
  （`capabilities.storage.repositories.library.append_tag_alias`）。

现只剩 `recent_ingest`：读 `tag_change_log` 的 create/update/merge 行
装配"最近入库记录"（字段与旧预览行一致，前端与调用方无需改动）。
别名文本解析（JSON 数组 / 老逗号格式 / 已解析 list）统一走
`services.tags.library.parse_aliases`。

分层红线：本模块不 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import json

from sqlalchemy.orm import Session

from tagplatform.capabilities.storage.models import TagChangeLog


def recent_ingest(session: Session, limit: int = 50) -> tuple[list[dict], list[dict]]:
    """最近入库记录：新标签（create）与别名（update/merge），读变更日志。"""
    logs = (session.query(TagChangeLog)
            .filter(TagChangeLog.action.in_(("create", "update", "merge")))
            .order_by(TagChangeLog.log_id.desc()).limit(limit).all())
    definitions: list[dict] = []
    aliases: list[dict] = []
    for log in logs:
        try:
            payload = json.loads(log.after_json) if log.after_json else {}
        except json.JSONDecodeError:
            payload = {}
        if log.action == "create":
            definitions.append({
                "tag_id": log.tag_id,
                "dir_id": payload.get("dir_id"),
                "dir_name": payload.get("dir_name"),
                "tag_name": payload.get("tag_name"),
                "tag_type": payload.get("tag_type"),
                "description": payload.get("description") or "",
                "aliases": payload.get("aliases") or [],
                "status": payload.get("status") or "active",
                "source": payload.get("source") or {},
            })
            continue
        for alias in payload.get("aliases") or []:
            aliases.append({
                "tag_id": log.tag_id,
                "tag_name": payload.get("tag_name"),
                "dir_id": payload.get("dir_id"),
                "alias": alias,
                "source": {"operator": log.operator},
            })
    return definitions, aliases
