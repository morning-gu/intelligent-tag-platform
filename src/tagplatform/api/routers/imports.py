"""Excel/XML 标签导入 API，保留同步入口与后台任务入口。"""

from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from tagplatform.api import get_embedder, get_session
from tagplatform.orchestration._shared import ImportSummary, run_sync_import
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


@router.post("", response_model=ImportSummary)
def import_tags(
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
    embedder=Depends(get_embedder),
) -> ImportSummary:
    """同步上传标签 Excel/XML：解析 → 治理双表直写 → 结果摘要一次性返回。

    同步 def：治理流水线（embed + DB）为阻塞操作，走线程池不占事件循环。
    """
    return ImportSummary.model_validate(
        run_sync_import(
            session, embedder, file.file.read(), file.filename or "upload"
        ).summary
    )
