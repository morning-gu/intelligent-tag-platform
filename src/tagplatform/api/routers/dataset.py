"""`/api/v1/dataset/*` 数据集浏览薄路由（数据层重构 Task 8）。

内容管理页的数据源：设定数据集根（进程内 override，重启回落 settings
默认）→ 扫 `data/<asset_id>/content.json` 列资产 → 看单资产 ContentJSON。
接入层只做协议转换：请求模型声明校验（root 非空字符串，形状外 → 422
自动）→ Depends 注入（root 状态单例、admin 门槛）→ 调编排 → 返回。

根状态、校验序（目录存在 → ≥1 可加载资产）、读侧容错与路径穿越守卫
（asset_id 白名单 `^[A-Za-z0-9_-]{1,64}$`）全部在
tagplatform.orchestration.content（用例清单见该模块 docstring）；
数据集扫描与加载在 tagplatform.services.content.dataset（T5 的
DatasetReader，零 DB 纯文件系统读）。错误映射（坏根 422 / 未知资产
404 / 穿越 404）随逻辑在编排层。

压缩包上传（POST /upload，测试自动化送测）：UploadFile 收 zip/rar
（扩展名白名单 + 2GB 上限校验在路由层）→ 落盘临时文件 → 编排层
解压/校验/切根（失败 422 带原因，前端弹窗透出）。

权限：POST root / POST upload 仅 admin（require_admin——评测侧
dataset-root 同款门槛，根是服务器路径指针属运维动作；上传直接切根
同属运维动作）；GET 三端点登录即可（create_app include 时统一挂
protected_deps）。
"""

from pathlib import Path
import tempfile

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from tagplatform.api import get_dataset_root_state
from tagplatform.api.depends import require_admin
from tagplatform.services.auth.users import AuthUser
from tagplatform.orchestration import content as content_orch
from tagplatform.orchestration.content import (
    DatasetAssetOut,
    DatasetRootOut,
    DatasetRootState,
    DatasetUploadOut,
)
from tagplatform.schemas.content import ContentJSON
from tagplatform.settings import get_settings

router = APIRouter(prefix="/api/v1/dataset")

#: 上传压缩包体积上限（2GB；解压后总量的上限在 services/content/archive）。
MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024


# ---------- 请求模型 ----------

class SetDatasetRootRequest(BaseModel):
    """设置数据集根请求：非空字符串（空串 → 422 形状拒绝）；
    目录存在/扫描出可加载资产由编排层校验（不过 → 422 带原因）。"""

    root: str = Field(min_length=1)


# ---------- 路由 ----------

@router.get("/root", response_model=DatasetRootOut)
def get_dataset_root(
    state: DatasetRootState = Depends(get_dataset_root_state),
) -> DatasetRootOut:
    """当前生效的数据集根（override ?? settings 默认）与是否默认。"""
    return content_orch.get_dataset_root(state)


@router.post("/root", response_model=DatasetRootOut)
def set_dataset_root(
    payload: SetDatasetRootRequest,
    _admin: AuthUser = Depends(require_admin),
    state: DatasetRootState = Depends(get_dataset_root_state),
) -> DatasetRootOut:
    """设置数据集根（进程内 override，重启回落 settings 默认）。

    同步 def：目录扫描（list_assets 校验）为阻塞磁盘操作，走线程池不占
    事件循环。
    """
    return content_orch.set_dataset_root(state, payload.root)


@router.get("/assets", response_model=list[DatasetAssetOut])
def list_assets(
    state: DatasetRootState = Depends(get_dataset_root_state),
) -> list[DatasetAssetOut]:
    """可浏览资产清单（`list[{asset_id, title}]`，空/坏 JSON 目录跳过）。

    同步 def：目录扫描为阻塞磁盘操作，走线程池不占事件循环。
    """
    return content_orch.list_assets(state)


@router.get("/assets/{asset_id}", response_model=ContentJSON)
def get_asset(
    asset_id: str,
    state: DatasetRootState = Depends(get_dataset_root_state),
) -> ContentJSON:
    """单资产 ContentJSON（speak_id→speaker_id 改名在读入口完成）。

    同步 def：JSON 文件读取与解析为阻塞磁盘操作，走线程池不占事件循环。
    未知资产/无 content.json/穿越形态 asset_id → 404（编排层映射）。
    """
    return content_orch.get_asset(state, asset_id)


@router.get("/assets/{asset_id}/scenes/{scene_id}/keyframe")
def get_scene_keyframe(
    asset_id: str,
    scene_id: str,
    state: DatasetRootState = Depends(get_dataset_root_state),
) -> FileResponse:
    """单场景关键帧（帧序中位，缺失/非法 → 404）。"""
    return FileResponse(
        content_orch.get_scene_keyframe(state, asset_id, scene_id),
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.post("/upload", response_model=DatasetUploadOut)
def upload_archive(
    archive: UploadFile = File(..., description="zip 或 rar 压缩包（≤2GB；解压后布局需 data/<影片名>/content.json）"),
    _admin: AuthUser = Depends(require_admin),
    state: DatasetRootState = Depends(get_dataset_root_state),
) -> DatasetUploadOut:
    """上传压缩包解压为数据集（测试自动化送测，仅 admin）。

    收包 → 扩展名白名单（zip/rar，其余 422）→ 体积上限（>2GB 拒收）
    → 落盘临时文件 → 编排层解压校验切根（失败 422 带原因且清理残骸，
    成功返回产物根与资产清单）。同步 def：解压是 CPU+磁盘阻塞操作，
    走线程池不占事件循环（2GB 包解压可到分钟级，异步化收益有限——
    上传本身已同步阻塞在 multipart 流上）。
    """
    name = archive.filename or ""
    suffix = Path(name).suffix.lower()
    if suffix not in (".zip", ".rar"):
        raise HTTPException(
            status_code=422,
            detail=f"不支持的压缩包格式：{name or '（未命名）'}（支持 .zip / .rar）")

    # 流式落盘临时文件（UploadFile 实际是 SpooledTemporaryFile，大包会
    # 溢出内存 spool 到磁盘；这里再显式落盘是为了交给 zipfile/rarfile
    # 一个真实路径，并顺便量体积）
    tmp_fd, tmp_path_str = tempfile.mkstemp(suffix=suffix)
    tmp_path = Path(tmp_path_str)
    total = 0
    try:
        with open(tmp_fd, "wb") as out:
            while chunk := archive.file.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_ARCHIVE_BYTES:
                    raise HTTPException(
                        status_code=422,
                        detail="压缩包超过 2GB 上限")
                out.write(chunk)
    except HTTPException:
        tmp_path.unlink(missing_ok=True)
        raise
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    upload_root = str(Path(get_settings().output_root) / "uploads")
    Path(upload_root).mkdir(parents=True, exist_ok=True)
    return content_orch.upload_dataset_archive(
        state, tmp_path, name, upload_root)
