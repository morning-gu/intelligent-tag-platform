"""双表 xlsx 标签库 → 内存 TagLibrary 桥接（评测任务零 DB 输入）。

只接受双表模板（「标签目录」+「标签定义」两 sheet），不兼容旧的单表扁平格式，
也不自动构造「未分类」目录：
1. 先解析「标签目录」sheet，沿父链构建有效目录树（父目录不存在或成环的目录
   及其子目录均不纳入）；
2. 再根据解析成功的目录集合，从「标签定义」sheet 中仅提取所属目录存在的标签
   （所属目录不在已解析目录中的标签行跳过）；
3. 坏字节、缺 sheet、缺必需列或行级格式错误均抛 ValueError 带明细；
4. 缺失的目录 ID 按父名、目录名与同名序号稳定生成，缺失的标签 ID 随机生成；
   dir_type 缺省/非法归一 dir_dynamic，status/tag_type 缺省交 from_rows 归一。

分层红线：本模块不得 import sqlalchemy 或 capabilities.storage.models，也不绕过
TagLibrary.from_rows 手工拼装。
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass

from tagplatform.services.tags.governance.excel import parse_dual_sheet_excel
from tagplatform.services.tags.governance.models import RowError, TagRow
from tagplatform.services.tags.library import (
    DIR_ASSET,
    DIR_DYNAMIC,
    DIR_ONLINE,
    DIR_STATIC,
    TagLibrary,
)

SOURCE_XLSX = "xlsx"

_DIR_TYPES = (DIR_STATIC, DIR_DYNAMIC, DIR_ASSET, DIR_ONLINE)

__all__ = ["SOURCE_XLSX", "library_from_xlsx"]


@dataclass
class _DirRow:
    """`TagLibrary.from_rows` 的目录行视图（`tag_catalog` 行同形）。"""

    dir_id: str
    dir_name: str
    dir_type: str
    applicable_scope: str | None
    parent_id: str | None
    description: str
    aliases: list[str]


@dataclass
class _TagRowView:
    """`TagLibrary.from_rows` 的标签行视图（`tag_define` 行同形）。"""

    tag_id: str
    dir_id: str
    tag_name: str
    tag_type: str | None
    description: str
    aliases: list[str]
    status: str | None


def _normalize_dir_type(raw: str | None) -> str:
    """目录类型归一：缺省/非法回退 dir_dynamic。"""
    return raw if raw in _DIR_TYPES else DIR_DYNAMIC


def _row_error_detail(errors: list[RowError]) -> str:
    """行级错误聚合：每条带行号/标签名/明细。"""
    parts = [
        f"第 {error.row_number} 行（{error.tag_name or '未知名称'}）：{error.detail}"
        for error in errors
    ]
    return f"行级解析错误 {len(errors)} 处：{'；'.join(parts)}"


def _xlsx_dir_id(parent: str | None, name: str, occurrence: int = 1) -> str:
    key = f"tagplatform:xlsx-dir\0{parent or ''}\0{name}\0{occurrence}"
    return f"dir_{uuid.uuid5(uuid.NAMESPACE_URL, key).hex}"


def _resolve_directories(rows: list[TagRow]) -> tuple[list[_DirRow], dict[str, str]]:
    """按父链解析「标签目录」sheet 中的有效目录树。

    根目录直接生效，子目录仅在父目录已解析生效时纳入；父目录缺失或成环的目录
    及其后代均跳过，不静默降级为根目录。
    """
    pending = [row for row in rows if row.is_dir]
    dir_id_by_name: dict[str, str] = {}
    dir_rows: list[_DirRow] = []
    occurrences: Counter[tuple[str | None, str]] = Counter()

    while pending:
        next_pending: list[TagRow] = []
        progressed = False
        for row in pending:
            if row.parent_tag is not None and row.parent_tag not in dir_id_by_name:
                next_pending.append(row)
                continue
            key = (row.parent_tag, row.tag_name)
            occurrences[key] += 1
            dir_id = row.tag_id or _xlsx_dir_id(row.parent_tag, row.tag_name, occurrences[key])
            dir_id_by_name.setdefault(row.tag_name, dir_id)
            dir_rows.append(
                _DirRow(
                    dir_id=dir_id,
                    dir_name=row.tag_name,
                    dir_type=_normalize_dir_type(row.dir_type),
                    applicable_scope=row.applicable_scope,
                    parent_id=dir_id_by_name[row.parent_tag] if row.parent_tag else None,
                    description=row.description or "",
                    aliases=list(row.aliases or []),
                )
            )
            progressed = True
        if not progressed:
            break
        pending = next_pending

    return dir_rows, dir_id_by_name


def library_from_xlsx(data: bytes) -> TagLibrary:
    """双表 xlsx 字节流 → 内存 TagLibrary（先解析目录，再按已解析目录取标签）。"""
    try:
        result = parse_dual_sheet_excel(data)
    except Exception as exc:  # noqa: BLE001 - 坏字节/损坏 xlsx 统一映射 ValueError
        raise ValueError(
            f"表头（header）解析失败：xlsx 字节流无法读取（{exc}）"
        ) from exc
    if result.header_error is not None:
        raise ValueError(f"表头（header）解析失败：{result.header_error}")
    if result.errors:
        raise ValueError(_row_error_detail(result.errors))

    dir_rows, dir_id_by_name = _resolve_directories(result.rows)

    tag_rows: list[_TagRowView] = []
    for row in result.rows:
        if row.is_dir:
            continue
        target_dir_id = dir_id_by_name.get(row.parent_tag) if row.parent_tag else None
        if target_dir_id is None:
            continue
        tag_rows.append(
            _TagRowView(
                tag_id=row.tag_id or f"tag_{uuid.uuid4().hex[:8]}",
                dir_id=target_dir_id,
                tag_name=row.tag_name,
                tag_type=row.tag_type,
                description=row.description or "",
                aliases=list(row.aliases or []),
                status=row.status,
            )
        )

    library = TagLibrary.from_rows(dir_rows, tag_rows)
    library.source = SOURCE_XLSX
    return library
