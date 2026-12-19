"""双表 xlsx → TagLibrary 桥接测试。

覆盖契约：
- 真实双表实例（docs/tags/movietags-qr1.xlsx、docs/tags/movietags-template.xlsx、
  docs/tags/movietags-gyt360-qr1.xlsx）解析目录与标签口径；
- 坏字节、非双表模板、缺 sheet、行级解析错误均抛 ValueError 带明细；
- 先解析「标签目录」有效目录树（父目录缺失或成环的子目录不纳入），再只提取
  所属目录在已解析目录集合中的「标签定义」行，不创建「未分类」目录；
- 行自带 ID 透传、别名/描述流转与默认字段归一。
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
    lib = library_from_xlsx(Path("docs/tags/movietags-qr1.xlsx").read_bytes())
    # 2026-12-15 xlsx 收版（65ec88b）后数据行 236→235（双表头不变，行数为准）
    assert len(lib.dirs()) == 16 and len(lib.tags()) == 235
    assert all(t.tag_id for t in lib.tags())


def test_gyt360_qr1_skips_orphan_tags_without_uncategorized():
    lib = library_from_xlsx(Path("docs/tags/movietags-gyt360-qr1.xlsx").read_bytes())
    assert len(lib.dirs()) == 56
    assert len(lib.tags()) == 828
    assert all(d.dir_name != "未分类" for d in lib.dirs())
    assert {"/".join(lib.path_of(d.dir_id)) for d in lib.open_generation_dirs(())} == {
        "内容类标签/内容特征/题材类型",
        "内容类标签/情感氛围",
        "补充类标签/情感共鸣标签/爽感来源",
        "补充类标签/情感共鸣标签/共情主题",
        "补充类标签/情感共鸣标签/社会议题",
    }
    assert all(t.tag_name != "绝境求生" for t in lib.tags())


def test_bad_header_raises():
    with pytest.raises(ValueError, match="header"):
        library_from_xlsx(b"not-an-xlsx")


def test_missing_sheet_header_error_detail():
    data = _build_dual_xlsx(
        dir_rows=[["", "", None, "题材", None, None, "", ""]],
        include_tag_sheet=False,
    )
    with pytest.raises(ValueError, match="标签定义"):
        library_from_xlsx(data)


def test_non_dual_sheet_workbook_rejected():
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.append(["tag_name", "tag_type", "description", "parent_tag"])
    worksheet.append(["悬疑", "genre", "以悬念为核心", None])
    buffer = io.BytesIO()
    workbook.save(buffer)
    with pytest.raises(ValueError, match="标签目录"):
        library_from_xlsx(buffer.getvalue())


def test_row_errors_raise():
    data = _build_dual_xlsx(
        dir_rows=[["", "", None, "题材", None, None, "", ""]],
        tag_rows=[["", "悬疑", None, "genre", "以悬念为核心", ""]],
    )
    with pytest.raises(ValueError, match="悬疑") as exc_info:
        library_from_xlsx(data)
    assert "缺少所属目录名称" in str(exc_info.value)


def test_dual_template_xlsx():
    lib = library_from_xlsx(Path("docs/tags/movietags-template.xlsx").read_bytes())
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


def test_only_tags_under_parsed_directories_are_loaded():
    # 子行先于父行也能正确挂树；父目录缺失或成环的目录及其下标签全部忽略，不建「未分类」
    data = _build_dual_xlsx(
        dir_rows=[
            ["", "2", "内容", "题材", "dir_dynamic", "content", "", ""],
            ["", "1", None, "内容", "dir_static", "content", "", ""],
            ["", "2", "幽灵上级", "孤儿目录", "dir_dynamic", "content", "", ""],
            ["", "2", "环乙", "环甲", "dir_dynamic", "content", "", ""],
            ["", "2", "环甲", "环乙", "dir_dynamic", "content", "", ""],
        ],
        tag_rows=[
            ["", "悬疑", "题材", "val_fixed", "", ""],
            ["", "孤标签", "幽灵目录", "val_fixed", "", ""],
            ["", "孤儿目录下标签", "孤儿目录", "val_fixed", "", ""],
            ["", "环目录下标签", "环甲", "val_fixed", "", ""],
        ],
    )
    lib = library_from_xlsx(data)
    by_name = {d.dir_name: d for d in lib.dirs()}
    assert set(by_name) == {"内容", "题材"}
    assert by_name["题材"].parent_id == by_name["内容"].dir_id
    assert [t.tag_name for t in lib.tags()] == ["悬疑"]
    assert lib.tags()[0].dir_id == by_name["题材"].dir_id
