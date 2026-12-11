"""标签导入后台任务 API 测试（/api/v1/imports/tasks 异步链）。

同步导入契约（解析 → 治理直写、422 解析错误、坏行明细）由
test_api_tags.py 的 POST /api/v1/tags/import 用例覆盖——唯一保留
的同步导入端点；重复导入（幂等复用/skipped）无 API 级用例，行为在
治理层覆盖（见 test_governance.py）。本模块覆盖：
- POST /api/v1/imports/tasks：202 立即返回 run_id（治理在后台执行，
  请求返回时 DB 尚无治理行，删除全库仍被导入中锁门拦截 → 409）；
- GET /api/v1/imports/tasks/{run_id}：完成态携带 summary 落历史、
  坏文件失败态带 error 且 summary 为空，未知 run_id → 404；
- 任务端点整体下线：/api/v1/import/tasks 的列表/详情/撤销/导出 → 404。

xlsx 字节流由 build_xlsx 用 openpyxl 现场构造，不依赖外部文件。
"""

import io
from threading import Event
from time import monotonic, sleep

import openpyxl
import pytest

from tagplatform.capabilities.storage.models import (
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


# 层级模板：一级/二级目录 + 标签（2 目录 + 1 标签）
HIER_XLSX_BYTES = build_xlsx([
    ["一级标签名称", "二级标签名称", "三级标签名称", "标签", "标签描述", "标签生成方式"],
    ["内容", "剧情", None, "反转", "", None],
])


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
