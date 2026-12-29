"""内容域编排：数据集浏览（root 设定 + 资产发现 + 单资产内容读取）。

数据层重构 Task 8：内容管理从「DB 资产登记（上传/导入）」切换为
「数据集目录只读浏览」。原 DB 资产列表/详情/内容导入/影片目录
导入/clear-reset 用例随媒体链下线整段删除（端点删除白名单见设计文档；
DB 侧残余表与行由后续任务治理）。本模块现只服务
`api/routers/dataset.py` 的三个端点（用例清单）：

- `get_dataset_root`   当前生效根（override ?? settings 默认）与是否默认
- `set_dataset_root`   设置根（进程内 override，重启回落 settings 默认）
- `list_assets`        可浏览资产清单（`data/<asset_id>/content.json` 扫描）
- `get_asset`          单资产 ContentJSON（缺失/坏 JSON/穿越 → 404）
- `get_scene_keyframe` 单场景关键帧（帧序中位，缺失/非法 → 404）

内容管理和评测启动时共用 `settings.dataset_root`。内容管理把前端切换的
目录保存在 `app.state.dataset_root_state`，浏览和普通生成从中选取数据集。
各评测页共享评测服务自己的目录选择。服务重启后，两处都重新读取配置。

错误映射（集中在本层）：
- 坏根（不存在/非目录/零可加载资产）→ 422 带原因（评测侧为 400——本域
  按 brief 钉死 422，语义 = 请求参数非法；空串 422 由请求模型形状拒绝），
  失败不变更生效值；
- 未知资产/无 content.json 的资产/坏 JSON → 404；
- **路径穿越守卫**：asset_id 形态校验 `^[A-Za-z0-9_-]{1,64}$`（同评测侧
  `_TT_FILENAME_RE` 的白名单做法，Task 5 停放项落地）——`../`、绝对路径、
  点串、超长一律按 404 处理，不区分「非法形态」与「不存在」（探测不泄露
  哪些形态被拦）。
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel

from tagplatform.schemas.content import ContentJSON
from tagplatform.services.content.archive import (
    ArchiveError,
    extract_dataset_archive,
)
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.content.frames import read_scene_frames

__all__ = [
    "DatasetAssetOut",
    "DatasetRootOut",
    "DatasetRootState",
    "DatasetUploadOut",
    "get_asset",
    "get_dataset_root",
    "get_scene_keyframe",
    "list_assets",
    "set_dataset_root",
    "upload_dataset_archive",
]

#: asset_id 白名单（Task 5 停放项「load 无路径穿越守卫」的 API 化落地）：
#: 宽松收下常规 id 形态（ttXXXXXXX / movie_tt… / 下划线短横线），挡死
#: `../`、绝对路径、点串与超长输入——形态非法与不存在同报 404。
_ASSET_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


# ---------- 响应模型 ----------

class DatasetRootOut(BaseModel):
    """当前生效根与是否 settings 默认（重启后 override 消失 → 回落默认）。"""

    root: str
    is_default: bool


class DatasetUploadOut(BaseModel):
    """压缩包上传解压结果：解压产物根 + 资产清单 + 生效数据集根。

    `root` = 解压产物目录（已自动设为生效数据集根）；`asset_ids` =
    布局校验通过的资产目录名清单；`dataset_root` = 校验后的生效根
    （与 root 一致，语义上区分「上传产物」与「当前数据集根」）。
    """

    root: str
    asset_ids: list[str]
    dataset_root: str


class DatasetAssetOut(BaseModel):
    """资产清单行：目录名（asset_id）、标题及基本统计（时长/角色数/场景数）。"""

    asset_id: str
    title: str
    duration_ms: int | None = None
    character_count: int = 0
    scene_count: int = 0


# ---------- 根状态（app 级单例） ----------

class DatasetRootState:
    """数据集浏览根的进程内状态：override 优先，回落构造时的默认根。

    机制同评测闭环服务（`service.dataset_root_override` /
    `effective_root`）：POST root 写 override（进程内有效，重启回落默认，
    由 `is_default` 表达）；读端点经 `effective_root` 即时跟随。挂在
    `app.state` 由 create_app 每应用构建一份（测试多 app 互不串扰）。
    """

    def __init__(self, default_root: str):
        self._default_root = default_root
        self.override: str | None = None

    @property
    def effective_root(self) -> str:
        """当前生效根：override ?? 默认（settings.dataset_root）。"""
        return (self.override
                if self.override is not None
                else self._default_root)


# ---------- 用例 ----------

def get_dataset_root(state: DatasetRootState) -> DatasetRootOut:
    """当前生效的数据集根（override ?? settings 默认）与是否默认。"""
    return DatasetRootOut(root=state.effective_root,
                          is_default=state.override is None)


def set_dataset_root(state: DatasetRootState, root: str) -> DatasetRootOut:
    """设置数据集根（进程内 override，重启回落 settings 默认）。

    校验序：目录存在（is_dir）→ 扫描出 ≥1 个可加载资产；任一不过 →
    422 带原因且不变更生效值（同评测 set_dataset_root 的「失败零副作用」
    口径）。浏览读请求即时跟随新根；生成 run 的数据集根来自请求体
    （起跑即固定），不受影响。
    """
    if not Path(root).is_dir():
        raise HTTPException(
            status_code=422,
            detail=f"数据集根目录不存在或不是目录：{root}")
    if not DatasetReader(root).list_assets():
        raise HTTPException(
            status_code=422,
            detail=f"目录 {root} 下未扫描到可加载资产（需 data/<asset_id>/content.json）")
    state.override = root
    return DatasetRootOut(root=state.effective_root, is_default=False)


def list_assets(state: DatasetRootState) -> list[DatasetAssetOut]:
    """可浏览资产清单：扫 `data/*/content.json`（空/坏 JSON 目录跳过）。

    列表 = 可加载集合的硬不变量（T5 DatasetReader 契约）；缺根 → 空列表
    不抛异常。title 取 content 标题，读不出回退目录名。走
    `list_asset_summaries` 单遍一次拿全（旧路径 list_assets + 逐资产
    asset_name 每资产解析两遍；现命中 mtime 指纹缓存时整份零解析）。
    """
    reader = DatasetReader(state.effective_root)
    return [
        DatasetAssetOut(
            asset_id=summary.asset_id,
            title=summary.title,
            duration_ms=summary.duration_ms,
            character_count=summary.character_count,
            scene_count=summary.scene_count,
        )
        for summary in reader.list_asset_summaries()
    ]


def get_asset(state: DatasetRootState, asset_id: str) -> ContentJSON:
    """单资产 ContentJSON（speak_id→speaker_id 改名在共享读入口完成）。

    错误映射（统一 404）：asset_id 形态非法（穿越/超长，见 `_ASSET_ID_RE`）、
    资产目录无 content.json（FileNotFoundError）、坏 JSON（ValueError）——
    后两者按「该资产不可用」处理，与列表「宁缺勿崩」口径一致。
    """
    if not _ASSET_ID_RE.fullmatch(asset_id):
        raise HTTPException(status_code=404,
                            detail=f"资产不存在：{asset_id}")
    try:
        return DatasetReader(state.effective_root).load(asset_id)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=404,
                            detail=f"资产不存在或不可读：{asset_id}（{exc}）") from None


def get_scene_keyframe(state: DatasetRootState, asset_id: str,
                       scene_id: str) -> Path:
    """返回指定场景的关键帧（帧序列表中位帧）。"""
    reader = DatasetReader(state.effective_root)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", asset_id):
        raise HTTPException(status_code=404, detail="资产不存在")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", scene_id):
        raise HTTPException(status_code=404, detail="场景不存在")
    frames = read_scene_frames(reader.asset_dir(asset_id),
                                allow_short_name=True).get(scene_id)
    if not frames:
        raise HTTPException(status_code=404, detail="场景关键帧不存在")
    return frames[len(frames) // 2]


# ---------- 压缩包上传（测试自动化送测） ----------

def upload_dataset_archive(
    state: DatasetRootState,
    archive_path: Path,
    original_name: str,
    upload_root: str,
) -> DatasetUploadOut:
    """解压上传的 zip/rar 作为新数据集根（admin 动作，同步阻塞）。

    流程（测试自动化送测入口）：
    1. 落盘到 `<output_root>/uploads/<UTC时间戳+随机后缀>/`（防重名覆盖，
       与 run 目录同宿主 output_root——测试包属任务产物语义）；
    2. `extract_dataset_archive`：安全解压（穿越/加密/超限拒收）→ 剥
       包裹目录 → 布局校验（`data/<asset>/content.json` 可加载）——
       任一失败 → 422 带原因且清理残骸（失败零残留）；
    3. 校验通过 → 把该目录设为生效数据集根（state.override，机制同
       set_dataset_root；成功时必 ≥1 可加载资产，无需再扫）。

    `archive_path` 是路由层已收下的临时文件（UploadFile 落盘产物），
    无论成败本函数负责删除（临时文件不留）。错误映射：ArchiveError →
    422（弹窗文案 = reason，直白面向送测人员）；解压过程未知异常 →
    500（不吞栈）。
    """
    from datetime import datetime, timezone
    import secrets

    dest_root = (Path(upload_root) /
                 f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}"
                 f"-{secrets.token_hex(4)}")
    try:
        dest_root.mkdir(parents=True, exist_ok=False)
        final_root, asset_ids = extract_dataset_archive(
            archive_path, dest_root)
    except ArchiveError as exc:
        raise HTTPException(status_code=422, detail=exc.reason) from None
    except FileExistsError:
        raise HTTPException(
            status_code=500,
            detail=f"解压目标目录冲突，请重试上传：{dest_root}") from None
    finally:
        # 临时压缩包文件使命结束（解压产物已在 dest_root）
        try:
            archive_path.unlink(missing_ok=True)
        except OSError:
            pass

    state.override = str(final_root)
    return DatasetUploadOut(root=str(final_root),
                            asset_ids=asset_ids,
                            dataset_root=state.effective_root)
