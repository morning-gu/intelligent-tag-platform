"""xlsx → TagLibrary 桥接测试（评测任务去 DB 的前置件，数据层重构 Task 3）。

覆盖契约（brief 三用例 + 双表模板实例 + 映射细节）：
- 真实双表实例（docs/movietags-qr1.xlsx，入库的同源副本——data/* 被
  gitignore，直读 data/MovieTags/ 在 fresh clone/CI 上必
  FileNotFoundError）→ 有目录有标签、tag_id 全非空的库；
- docs/movietags-template.xlsx 双表模板（ID 列整体留空 → id 由桥接层生成，
  37 目录 + 514 标签，与治理管线同口径）；
- 坏字节（非 xlsx）→ header 口径 ValueError（match "header"）；缺数据
  sheet → 解析层 header_error 明细并入 ValueError；
- 行级解析错误（标签行缺所属目录名称）→ ValueError 聚合行号/名称/明细；
- 宽松落位（评测干跑宁宽松）：目录行上级名查不到 → 落根级；标签行所属
  目录名查不到或为空 → 落自动「未分类」根目录（批内同名目录优先复用），
  均不报错也不丢标签（tags_in_dirs(None) 全库仍可见）；
- 行自带 ID 透传、别名/描述流转；dir_type 缺省 dir_dynamic、
  applicable_scope 缺省 content、status 缺省 active、tag_type 缺省
  val_fixed；
- 旧扁平英文表头（TagRow.is_dir 未表态）→ 名称被 parent_tag 引用的行
  推断为目录（与治理分类同规则）。

xlsx 字节流由 _build_dual_xlsx 用 openpyxl 现场构造（双表模板形制），
不依赖外部文件；两处真实实例（docs/movietags-qr1.xlsx 与模板）均按
pytest 运行根相对解析、仓库内自包含。
"""

import io
from pathlib import Path

import openpyxl
import pytest

from tagplatform.services.tags.governance.excel import (
    DUAL_DIR_COLUMNS,
    DUAL_DIR_SHEET,
    DUAL_TAG_COLUMNS,
    DUAL_TAG_SHEET,
)
from tagplatform.services.tags.library_xlsx import library_from_xlsx


def _build_dual_xlsx(dir_rows: list[list] | None = None,
                     tag_rows: list[list] | None = None, *,
                     include_dir_sheet: bool = True,
                     include_tag_sheet: bool = True) -> bytes:
    """构造双表模板 xlsx：填写说明页首位 + 两数据 sheet（列头行在首行）。"""
    workbook = openpyxl.Workbook()
    workbook.active.title = "填写说明"
    workbook.active.append(["模板说明：请按下方两 sheet 填写"])
    if include_dir_sheet:
        worksheet = workbook.create_sheet(DUAL_DIR_SHEET)
        worksheet.append(list(DUAL_DIR_COLUMNS))
        for row in dir_rows or []:
            worksheet.append(row)
    if include_tag_sheet:
        worksheet = workbook.create_sheet(DUAL_TAG_SHEET)
        worksheet.append(list(DUAL_TAG_COLUMNS))
        for row in tag_rows or []:
            worksheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_real_movietags_xlsx():
    # 读入库的 docs 副本（与 data/MovieTags/ 运行期副本同源同字节）：
    # data/* 不入库，读 data 路径在 fresh clone/CI 上必 FileNotFoundError
    # 而非解析失败——测试须仓库内自包含（终审必修项 1）
    lib = library_from_xlsx(Path("docs/movietags-qr1.xlsx").read_bytes())
    assert lib.tags() and lib.dirs()
    assert all(t.tag_id for t in lib.tags())


def test_bad_header_raises():
    with pytest.raises(ValueError, match="header"):
        library_from_xlsx(b"not-an-xlsx")


def test_missing_sheet_header_error_detail():
    # 缺「标签定义」sheet → 解析层 header_error → ValueError 带 sheet 名明细
    data = _build_dual_xlsx(
        dir_rows=[["", "", None, "题材", None, None, "", ""]],
        include_tag_sheet=False,
    )
    with pytest.raises(ValueError, match="标签定义"):
        library_from_xlsx(data)


def test_row_errors_raise():
    # 用 openpyxl 现造：标签行缺所属目录名称（必需字段）→ parse errors
    # 非空 → ValueError 聚合行级明细（行号 + 标签名 + detail）
    data = _build_dual_xlsx(
        dir_rows=[["", "", None, "题材", None, None, "", ""]],
        tag_rows=[["", "悬疑", None, "genre", "以悬念为核心", ""]],
    )
    with pytest.raises(ValueError, match="悬疑") as exc_info:
        library_from_xlsx(data)
    assert "缺少所属目录名称" in str(exc_info.value)


def test_dual_template_xlsx():
    lib = library_from_xlsx(Path("docs/movietags-template.xlsx").read_bytes())
    # ID 列整体留空 → id 全部由桥接层生成；结构钉模板实例口径
    assert len(lib.dirs()) == 37
    assert len(lib.tags()) == 514
    assert all(d.dir_id for d in lib.dirs())
    assert all(t.tag_id for t in lib.tags())
    dir_ids = {d.dir_id for d in lib.dirs()}
    assert all(t.dir_id in dir_ids for t in lib.tags())
    assert {d.dir_name for d in lib.root_dirs()} == {
        "内容特征标签", "业务运营标签", "微观语义标签", "情感共鸣标签"}
    assert all(t.status == "active" for t in lib.tags())
    assert lib.version and lib.source == "xlsx"


def test_row_ids_and_aliases_pass_through():
    data = _build_dual_xlsx(
        dir_rows=[["D1", "", None, "题材", None, None, "题材目录", "题裁"]],
        tag_rows=[["T1", "悬疑", "题材", "genre", "以悬念为核心", "悬念,推理"]],
    )
    lib = library_from_xlsx(data)
    directory = lib.dirs()[0]
    assert (directory.dir_id, directory.dir_name) == ("D1", "题材")
    assert directory.description == "题材目录"
    assert directory.aliases == ("题裁",)
    tag = lib.tags()[0]
    assert (tag.tag_id, tag.tag_name) == ("T1", "悬疑")
    assert tag.dir_id == "D1"
    assert tag.description == "以悬念为核心"
    assert tag.aliases == ("悬念", "推理")


def test_defaults_dir_type_scope_status():
    # 列值留空 → 目录 dir_dynamic / content，标签 active / val_fixed
    data = _build_dual_xlsx(
        dir_rows=[["", "", None, "题材", None, None, "", ""]],
        tag_rows=[["", "悬疑", "题材", None, "", ""]],
    )
    lib = library_from_xlsx(data)
    assert lib.dirs()[0].dir_type == "dir_dynamic"
    assert lib.dirs()[0].applicable_scope == "content"
    tag = lib.tags()[0]
    assert tag.status == "active"
    assert tag.tag_type == "val_fixed"


def test_unresolved_parent_falls_to_root_loosely():
    # 宽松落位：目录行上级名查不到 → 落根级（parent_id=None）；标签行
    # 所属目录名查不到 → 落自动「未分类」根目录——不报错也不丢标签
    data = _build_dual_xlsx(
        dir_rows=[
            ["", "1", None, "题材", None, None, "", ""],
            ["", "2", "幽灵上级", "子目录", None, None, "", ""],
        ],
        tag_rows=[
            ["", "悬疑", "题材", "genre", "", ""],
            ["", "孤标签", "幽灵目录", "genre", "", ""],
        ],
    )
    lib = library_from_xlsx(data)
    by_name = {d.dir_name: d for d in lib.dirs()}
    assert by_name["子目录"].parent_id is None
    uncat = [d for d in lib.root_dirs() if d.dir_name == "未分类"]
    assert len(uncat) == 1
    tag_by_name = {t.tag_name: t for t in lib.tags()}
    assert tag_by_name["悬疑"].dir_id == by_name["题材"].dir_id
    assert tag_by_name["孤标签"].dir_id == uncat[0].dir_id
    # 未分类标签仍在全库范围内（tags_in_dirs 空 = 全库，不静默丢标签）
    assert {t.tag_name for t in lib.tags_in_dirs(None)} == {"悬疑", "孤标签"}


def test_uncategorized_dir_reused_not_duplicated():
    # 批内已有「未分类」目录 → 宽松标签复用，不重复建第二个同名根目录
    data = _build_dual_xlsx(
        dir_rows=[["", "", None, "未分类", None, None, "", ""]],
        tag_rows=[["", "孤标签", "幽灵目录", "genre", "", ""]],
    )
    lib = library_from_xlsx(data)
    assert len(lib.dirs()) == 1
    assert lib.tags()[0].dir_id == lib.dirs()[0].dir_id


def test_flat_template_infers_dirs_and_uncategorized():
    # 旧扁平英文表头（is_dir 未表态）：名称被 parent_tag 引用的行推断为
    # 目录；parent_tag 为空的标签行落「未分类」（沿治理入库落点约定）
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.append(["tag_name", "tag_type", "description", "parent_tag"])
    worksheet.append(["题材", "val_fixed", "", None])
    worksheet.append(["悬疑", "genre", "以悬念为核心", "题材"])
    worksheet.append(["氛围", "mood", "", None])
    buffer = io.BytesIO()
    workbook.save(buffer)
    lib = library_from_xlsx(buffer.getvalue())
    dir_by_name = {d.dir_name: d for d in lib.dirs()}
    assert set(dir_by_name) == {"题材", "未分类"}
    tag_by_name = {t.tag_name: t for t in lib.tags()}
    assert tag_by_name["悬疑"].dir_id == dir_by_name["题材"].dir_id
    assert tag_by_name["氛围"].dir_id == dir_by_name["未分类"].dir_id
