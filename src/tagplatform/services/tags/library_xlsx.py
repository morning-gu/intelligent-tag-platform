"""xlsx 标签库 → 内存 TagLibrary 桥接（评测任务去 DB 的前置件）。

评测闭环（spec「评测任务新闭环」）以磁盘标签库 xlsx 为输入：本模块把
`parse_tag_excel` 解析出的 TagRow 行集桥接为 `TagLibrary.from_rows` 的
行对象（`tag_catalog` / `tag_define` 同形），复用 from_rows 的指纹与
层级计算——不落库、不开 session，评测链路零 DB。

宽松落位（评测干跑宁宽松，与治理入库的严格校验相对）：
- 行分类沿治理规则（governance/pipeline.is_directory_row）：TagRow.is_dir
  显式表态优先，未表态（旧扁平模板）的行按"名称被批内 parent_tag 引用"
  推断为目录。规则在本模块内联实现——治理流水线住写侧且 import
  sqlalchemy，按计划 Global Constraints 分层红线不得经它转引；
- 目录行上级名查映射（目录名 → dir_id 只建一次，父行可在子行后出现）
  查不到 → 落根级（parent_id=None）；
- 标签行所属目录名查不到或为空 → 落自动「未分类」根目录（名称沿治理
  入库的扁平行落点约定，批内同名目录优先复用）——标签因此仍在目录
  范围索引内（tags_in_dirs 的 allowed 含全部目录 id），不会被静默丢出
  对齐目标；
- 缺失的目录 ID 根据父名、目录名和同名出现次序稳定生成，缺失的标签 ID 随机生成；
- dir_type 缺省/非法归一 dir_dynamic（governance.pipeline._normalize_
  dir_type 同口径），status/tag_type 缺省交 from_rows 归一
  active/val_fixed。

坏输入两条路径（计划 Review Focus 4：坏字节/缺 sheet/列头不全映射为
单一 ValueError，API 层据此 422，不 500）：
- 解析层 header_error（缺 sheet、列头不全）→ ValueError 带 header_error
  明细；
- 坏字节/损坏 xlsx（openpyxl 抛异常，excel.py 不捕获）→ ValueError 同
  header 口径（异常链保留）；
- 行级错误（ExcelParseResult.errors 非空）→ ValueError 聚合行号/名称/
  明细。

分层红线（计划 Global Constraints）：本模块不得 import sqlalchemy 或
capabilities.storage.models；也不绕过 from_rows 手搓 TagLibrary。
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass

from tagplatform.services.tags.governance.excel import parse_tag_excel
from tagplatform.services.tags.governance.models import RowError, TagRow
from tagplatform.services.tags.library import (
    DIR_ASSET,
    DIR_DYNAMIC,
    DIR_ONLINE,
    DIR_STATIC,
    TagLibrary,
)

# 标签库来源标识（from_rows 固定写 "db"，桥接库在构造后改标 xlsx：
# 只影响缓存键与日志口径，无行为分支）
SOURCE_XLSX = "xlsx"

# 上级/所属目录名查不到映射的标签行落点：自动「未分类」根目录
# （名称沿 governance.pipeline 的扁平行落点约定）
_UNCATEGORIZED_DIR_NAME = "未分类"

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
    """`TagLibrary.from_rows` 的标签行视图（`tag_define` 行同形）。

    无 embedding 属性：from_rows 经 getattr 取默认 None，向量由检索
    索引按 `tag_embedding_text` 口径实时补算。
    """

    tag_id: str
    dir_id: str
    tag_name: str
    tag_type: str | None
    description: str
    aliases: list[str]
    status: str | None


def _is_dir_row(row: TagRow, referenced_names: set[str]) -> bool:
    """行是否为目录行：is_dir 显式表态优先，未表态按被引用名推断。

    与 governance.pipeline.is_directory_row 同规则（内联实现，不 import
    写侧流水线）。
    """
    if row.is_dir is not None:
        return row.is_dir
    return row.tag_name in referenced_names


def _normalize_dir_type(raw: str | None) -> str:
    """目录类型归一：缺省/非法回退 dir_dynamic（治理入库同口径）。"""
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


def _ensure_uncategorized(dir_id_by_name: dict[str, str],
                          dir_rows: list[_DirRow]) -> str:
    """取/建「未分类」根目录：批内同名目录优先复用，不重复建第二个。"""
    existing = dir_id_by_name.get(_UNCATEGORIZED_DIR_NAME)
    if existing is not None:
        return existing
    dir_id = _xlsx_dir_id(None, _UNCATEGORIZED_DIR_NAME)
    dir_id_by_name[_UNCATEGORIZED_DIR_NAME] = dir_id
    dir_rows.append(_DirRow(
        dir_id=dir_id,
        dir_name=_UNCATEGORIZED_DIR_NAME,
        dir_type=DIR_DYNAMIC,
        applicable_scope=None,
        parent_id=None,
        description="",
        aliases=[],
    ))
    return dir_id


def library_from_xlsx(data: bytes) -> TagLibrary:
    """xlsx 标签库字节流 → 内存 TagLibrary（规则见模块 docstring）。

    header 级问题（header_error / 坏字节）与行级错误均抛 ValueError 带
    明细；父名查不到不报错（宽松落位）。
    """
    try:
        result = parse_tag_excel(data)
    except Exception as exc:  # noqa: BLE001 - 坏字节/损坏 xlsx 统一映射 ValueError
        raise ValueError(
            f"表头（header）解析失败：xlsx 字节流无法读取（{exc}）") from exc
    if result.header_error is not None:
        raise ValueError(f"表头（header）解析失败：{result.header_error}")
    if result.errors:
        raise ValueError(_row_error_detail(result.errors))

    rows = result.rows
    referenced_names = {r.parent_tag for r in rows if r.parent_tag is not None}
    classified = [(row, _is_dir_row(row, referenced_names)) for row in rows]

    # 第一遍：目录行定 id，建全量名称 → dir_id 映射（父行可在子行后出现，
    # parent 解析须待映射完整）
    dir_id_by_name: dict[str, str] = {}
    dir_specs: list[tuple[TagRow, str]] = []
    occurrences: Counter[tuple[str | None, str]] = Counter()
    for row, is_dir in classified:
        if not is_dir:
            continue
        key = (row.parent_tag, row.tag_name)
        occurrences[key] += 1
        dir_id = row.tag_id or _xlsx_dir_id(row.parent_tag, row.tag_name, occurrences[key])
        dir_id_by_name.setdefault(row.tag_name, dir_id)
        dir_specs.append((row, dir_id))

    # 第二遍：目录行按名称映射解析 parent（查不到 → 根级，不报错）
    dir_rows = [
        _DirRow(
            dir_id=dir_id,
            dir_name=row.tag_name,
            dir_type=_normalize_dir_type(row.dir_type),
            applicable_scope=row.applicable_scope,
            parent_id=(dir_id_by_name.get(row.parent_tag)
                       if row.parent_tag else None),
            description=row.description or "",
            aliases=list(row.aliases or []),
        )
        for row, dir_id in dir_specs
    ]

    # 标签行：所属目录名查不到/为空 → 「未分类」（查到映射或为空都宽进）
    tag_rows: list[_TagRowView] = []
    for row, is_dir in classified:
        if is_dir:
            continue
        target_dir_id = (dir_id_by_name.get(row.parent_tag)
                         if row.parent_tag else None)
        if target_dir_id is None:
            target_dir_id = _ensure_uncategorized(dir_id_by_name, dir_rows)
        tag_rows.append(_TagRowView(
            tag_id=row.tag_id or f"tag_{uuid.uuid4().hex[:8]}",
            dir_id=target_dir_id,
            tag_name=row.tag_name,
            tag_type=row.tag_type,
            description=row.description or "",
            aliases=list(row.aliases or []),
            status=row.status,
        ))

    library = TagLibrary.from_rows(dir_rows, tag_rows)
    library.source = SOURCE_XLSX  # from_rows 固定 "db"，此处改标真实来源
    return library
