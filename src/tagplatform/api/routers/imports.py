"""Excel/XML 标签导入后台任务 API（同步导入统一走 POST /api/v1/tags/import）。"""

from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel

from tagplatform.orchestration._shared import ImportSummary
from tagplatform.tasks.tag_import import TagImportExecutor

router = APIRouter(prefix="/api/v1/imports")


class ImportTaskOut(BaseModel):
    run_id: str
    file_name: str
    status: Literal["queued", "running", "succeeded", "failed", "interrupted"]
    step: Literal["queued", "parsing", "importing", "finished"]
    created_at: str
    finished_at: str | None = None
    parsed_rows: int | None = None
    parse_error_count: int | None = None


class ImportTaskDetail(ImportTaskOut):
    summary: ImportSummary | None = None
    error: str | None = None


def get_import_executor(request: Request) -> TagImportExecutor:
    return request.app.state.tag_import_executor


@router.post("/tasks", response_model=ImportTaskOut, status_code=202)
def submit_import(
    file: UploadFile = File(...),
    executor: TagImportExecutor = Depends(get_import_executor),
) -> ImportTaskOut:
    return ImportTaskOut.model_validate(executor.submit(file.file, file.filename or "upload"))


@router.get("/tasks", response_model=list[ImportTaskOut])
def list_imports(executor: TagImportExecutor = Depends(get_import_executor)) -> list[ImportTaskOut]:
    return [ImportTaskOut.model_validate(task) for task in executor.list()]


@router.get("/tasks/{run_id}", response_model=ImportTaskDetail)
def get_import(
    run_id: str, executor: TagImportExecutor = Depends(get_import_executor),
) -> ImportTaskDetail:
    task = executor.get(run_id)
    if task is None:
        raise HTTPException(status_code=404, detail="标签导入任务不存在")
    return ImportTaskDetail.model_validate(task)
