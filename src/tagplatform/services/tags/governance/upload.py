"""上传文件格式分发薄壳：xlsx/xml 判定 + 错误转译。

自 `tagplatform.tasks.tag_import` 迁入（Task 9：异步执行器删除后，解析
分发归位治理包——parse 业务本就在 `tagplatform.services.tags.governance`，
tasks 层原是横切执行器驻地）。`TagImportFileError`（可向上传者展示的
文件格式或表头错误）随迁；真正的解析与治理业务在 excel / xml / pipeline
子模块，本模块零业务实现。
"""

import logging

from tagplatform.services.tags.governance.excel import ImportParseResult
from tagplatform.services.tags.governance.excel import parse_tag_excel
from tagplatform.services.tags.governance.xml import parse_tag_xml

logger = logging.getLogger(__name__)


class TagImportFileError(ValueError):
    """可向上传者展示的文件格式或表头错误。"""


def parse_upload(data: bytes, file_name: str) -> ImportParseResult:
    name = file_name.lower()
    is_xml = name.endswith(".xml") or data.lstrip().startswith(b"<")
    if not is_xml and not name.endswith(".xlsx"):
        raise TagImportFileError("仅支持 .xlsx 或 .xml 文件")
    try:
        parsed = parse_tag_xml(data) if is_xml else parse_tag_excel(data)
    except Exception as exc:
        logger.exception("标签文件解析失败: %s", file_name)
        raise TagImportFileError("文件无法解析为有效的 XML 或 xlsx 文件") from exc
    if parsed.header_error:
        raise TagImportFileError(parsed.header_error)
    return parsed
