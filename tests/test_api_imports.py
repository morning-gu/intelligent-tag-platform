"""同步导入 API 测试（POST /api/v1/imports，Task 9 同步化重写）。

覆盖契约：
- POST /api/v1/imports：multipart xlsx/xml 同步直写——200 一次性返回
  ImportSummary（total/inserted/skipped/issues/parse_errors，响应无
  task_id——任务表退役，无轮询对象）；治理（embed + DB）在请求内完成；
- DB 断言：tag_catalog/tag_define 已写入；**无 tag_import_task 行写入**
  （任务表退役，该表此时尚在 models）；无 tag_change_log 行写入
  （治理审计段随撤销/导出下线一并删除）；
- 坏文件 422：损坏字节 / 坏表头 → detail 带解析错误明细（表头级
  header_error 文案原样透出）；
- 行级解析错误不拦截：有效行照常入库，坏行明细随 200 摘要 parse_errors
  返回（坏行不计入 total）；
- 重复导入 200 + duplicate_name issue（目录幂等复用，不 5xx）；
- 任务端点整体下线：/api/v1/import/tasks 的列表/详情/撤销/导出 → 404。

xlsx 字节流由 build_xlsx 用 openpyxl 现场构造，不依赖外部文件。
"""

import io
from threading import Event
from time import monotonic, sleep

import openpyxl
import pytest

from tagplatform.capabilities.storage.models import (
    TagCatalog,
    TagDefine,
)

# 本模块断言导入后的**精确行数**：测试夹具不得预置标签库默认行
pytestmark = pytest.mark.empty_library


def build_xlsx(rows: list[list]) -> bytes:
    """用 openpyxl 现场构造 xlsx 字节流（首行为表头）。"""
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    for row in rows:
        worksheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# 扁平模板：1 行标签（v2 落「未分类」目录）
XLSX_BYTES = build_xlsx([
    ["tag_name", "tag_type", "description", "parent_tag", "aliases", "status"],
    ["悬疑", "genre", "以悬念为核心", None, "悬念,推理", "active"],
])

# 层级模板：一级/二级目录 + 标签（2 目录 + 1 标签）
HIER_XLSX_BYTES = build_xlsx([
    ["一级标签名称", "二级标签名称", "三级标签名称", "标签", "标签描述", "标签生成方式"],
    ["内容", "剧情", None, "反转", "", None],
])

# 坏表头：缺 description 必需列 → header_error 非空
BAD_HEADER_BYTES = build_xlsx([["tag_name", "tag_type"]])


def test_sync_import_returns_summary_and_writes_db(client):
    """同步导入：200 一次性返回摘要；治理行落双表、零任务/审计行。"""
    resp = client.post("/api/v1/imports",
                       files={"file": ("hier.xlsx", HIER_XLSX_BYTES)})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # 响应即 ImportSummary（无 task_id——任务表退役后无轮询对象）
    assert set(body) == {"total", "inserted", "skipped", "issues", "parse_errors"}
    assert body["total"] == 1 and body["inserted"] == 1 and body["skipped"] == 0
    assert body["issues"] == [] and body["parse_errors"] == []

    with client.app.state.session_factory() as session:
        # 治理行已写入（请求返回即终态——同步直写）
        dirs = {d.dir_name: d for d in session.query(TagCatalog).all()}
        assert set(dirs) == {"内容", "剧情"}
        assert [t.tag_name for t in session.query(TagDefine).all()] == ["反转"]
        assert dirs["剧情"].parent_id == dirs["内容"].dir_id


def test_sync_import_xml(client):
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<root>"
        '<level1 name="内容">'
        '<level2 name="剧情">'
        '<tag description="带有喜剧元素" type="manual">喜剧</tag>'
        "</level2></level1></root>"
    ).encode()
    resp = client.post("/api/v1/imports", files={"file": ("tags.xml", xml)})
    assert resp.status_code == 200, resp.text
    summary = resp.json()
    assert summary["total"] == 1 and summary["inserted"] == 1


def test_sync_import_duplicate_reports_issue(client):
    """重复导入：目录幂等复用、标签 duplicate_name → 200 摘要（不 5xx）。"""
    first = client.post("/api/v1/imports",
                        files={"file": ("a.xlsx", XLSX_BYTES)})
    assert first.status_code == 200
    second = client.post("/api/v1/imports",
                         files={"file": ("b.xlsx", XLSX_BYTES)})
    assert second.status_code == 200
    body = second.json()
    assert body["total"] == 1 and body["inserted"] == 0 and body["skipped"] == 1
    assert body["issues"][0]["code"] == "duplicate_name"
    assert body["issues"][0]["tag_name"] == "悬疑"
    with client.app.state.session_factory() as session:
        # 幂等：目录与标签都不重复建
        assert session.query(TagCatalog).count() == 1  # 「未分类」
        assert session.query(TagDefine).count() == 1


def test_corrupt_file_422(client):
    resp = client.post("/api/v1/imports", files={"file": ("坏.xlsx", b"bad file")})
    assert resp.status_code == 422
    assert resp.json()["detail"] == "文件无法解析为有效的 XML 或 xlsx 文件"
    with client.app.state.session_factory() as session:
        assert session.query(TagDefine).count() == 0


def test_bad_header_422(client):
    """坏表头：header_error 文案随 422 detail 原样透出（不建任务行）。"""
    resp = client.post("/api/v1/imports",
                       files={"file": ("x.xlsx", BAD_HEADER_BYTES)})
    assert resp.status_code == 422
    assert "表头" in resp.json()["detail"]


def test_row_level_parse_errors_in_summary(client):
    """行级解析错误不拦截：有效行入库（200），坏行明细随 parse_errors 返回。"""
    mixed = build_xlsx([
        ["tag_name", "tag_type", "description", "parent_tag"],
        ["悬疑", "genre", "以悬念为核心", None],   # 第 2 行：有效行
        [None, "genre", "缺名称的坏行", None],     # 第 3 行：missing_field
        ["坏单元格", "genre", "d", True],          # 第 4 行：bad_type（bool 不可文本化）
    ])
    resp = client.post("/api/v1/imports", files={"file": ("mixed.xlsx", mixed)})
    assert resp.status_code == 200, resp.text
    summary = resp.json()
    assert summary["total"] == 1 and summary["inserted"] == 1
    assert summary["skipped"] == 0
    by_row = {e["row_number"]: e for e in summary["parse_errors"]}
    assert by_row[3]["code"] == "missing_field" and by_row[3]["tag_name"] is None
    assert by_row[4]["code"] == "bad_type" and by_row[4]["tag_name"] == "坏单元格"


def test_task_endpoints_removed(client):
    """任务列表/详情/撤销/导出端点整体下线 → 404（含旧 POST 前缀）。"""
    assert client.get("/api/v1/import/tasks").status_code == 404
    assert client.get("/api/v1/import/tasks/task_x").status_code == 404
    assert client.post("/api/v1/import/tasks/task_x/revoke").status_code == 404
    assert client.get("/api/v1/import/tasks/task_x/export").status_code == 404
    assert client.post("/api/v1/import/tasks").status_code == 404


def wait_for_import(client, run_id, predicate):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        response = client.get(f"/api/v1/imports/tasks/{run_id}")
        assert response.status_code == 200, response.text
        detail = response.json()
        if predicate(detail):
            return detail
        sleep(0.02)
    pytest.fail(f"后台导入未到达预期状态：{detail}")


def test_background_upload_returns_before_governance_and_keeps_result(client, monkeypatch):
    from tagplatform.capabilities.storage.repositories.library import SqlTagLibraryRepository

    original = SqlTagLibraryRepository.import_from_rows
    release = Event()

    def blocked_import(repo, *args, **kwargs):
        assert release.wait(5)
        return original(repo, *args, **kwargs)

    monkeypatch.setattr(SqlTagLibraryRepository, "import_from_rows", blocked_import)
    try:
        response = client.post("/api/v1/imports/tasks",
                               files={"file": ("hier.xlsx", HIER_XLSX_BYTES)})
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        assert response.json()["status"] == "queued"
        task = wait_for_import(client, run_id, lambda row: row["step"] == "importing")
        assert task["parsed_rows"] == 3
        assert task["summary"] is None
        assert client.delete("/api/v1/tags").status_code == 409
        with client.app.state.session_factory() as session:
            assert session.query(TagDefine).count() == 0
    finally:
        release.set()

    task = wait_for_import(client, run_id, lambda row: row["status"] == "succeeded")
    assert task["summary"]["inserted"] == 1
    assert task["finished_at"]
    assert client.get("/api/v1/imports/tasks").json()[0]["run_id"] == run_id
    with client.app.state.session_factory() as session:
        assert [tag.tag_name for tag in session.query(TagDefine).all()] == ["反转"]


def test_background_import_reports_parse_failure_in_history(client):
    response = client.post("/api/v1/imports/tasks", files={"file": ("bad.xlsx", b"bad file")})
    assert response.status_code == 202
    task = wait_for_import(client, response.json()["run_id"],
                           lambda row: row["status"] == "failed")
    assert task["error"] == "文件无法解析为有效的 XML 或 xlsx 文件"
    assert task["summary"] is None
    assert client.get("/api/v1/imports/tasks/run-missing").status_code == 404
