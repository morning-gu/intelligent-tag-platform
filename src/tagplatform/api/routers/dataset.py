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

权限：POST root 仅 admin（require_admin——评测侧 dataset-root 同款门槛，
根是服务器路径指针属运维动作）；GET 三端点登录即可（create_app include
时统一挂 protected_deps）。
"""

from fastapi import APIRouter, Depends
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
)
from tagplatform.schemas.content import ContentJSON

router = APIRouter(prefix="/api/v1/dataset")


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
