"""`/api/v1/imports` 薄路由：Excel/XML 标签文件同步导入。

接入层只做协议转换：multipart 解析 → 调共享用例体 → 返回。解析分发
（xml/xlsx 判定 + 错误转译）、治理直写（`TagLibraryRepository.
import_from_rows`）与请求会话提交在 `orchestration._shared.run_sync_import`
（与 `/tags/import` 同源，两域只差响应形状）。

Task 9（Excel 导入同步化）：任务表/轮询/撤销/导出端点整体下线——
v1 的 `/api/v1/import/tasks` 前缀（POST 建任务 + 列表/详情/导出/撤销）
不再注册；上传 → 解析 → 治理入库在请求内完成，200 一次性返回结果
摘要（`ImportSummary`），解析失败 422 带 header/坏字节错误明细，行级
解析错误不拦截（明细随摘要 parse_errors 返回）。
"""

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy.orm import Session

from tagplatform.api import get_embedder, get_session
from tagplatform.orchestration._shared import ImportSummary, run_sync_import

router = APIRouter(prefix="/api/v1/imports")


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
