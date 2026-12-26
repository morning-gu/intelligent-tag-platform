"""`/api/v1/generation` 薄路由（数据层重构 Task 7：runs 端点族）。

接入层只做协议转换：请求模型声明校验（policy 形状）→ Depends 注入
（session/executor/settings）→ 调编排 → 返回。业务规则与读路径装配全部
在编排层 `tagplatform.orchestration.generation_runs`：

- `POST /api/v1/generation/runs`：创建 run（校验/建目录/提交在编排层；
  同步模式 generation_workers=0 下 POST 响应即真实终态，异步回 running
  受理态，终态经 GET 轮询）；
- `POST /api/v1/generation/runs/{run_id}/cancel`：请求取消（所有 mode，
  硬中断在途 LLM 请求，保留已完成结果）；
- `GET /api/v1/generation/runs`：run 列表（磁盘扫描 meta）；
- `GET /api/v1/generation/runs/{run_id}`：run 详情（meta + progress 尾部
  + open 审计内联）；
- `DELETE /api/v1/generation/runs/{run_id}`：run 删除（整目录 rmtree，
  磁盘正典一并消失；活跃 409 / 不存在 404 映射在编排层）；
- `GET /api/v1/generation/runs/{run_id}/results`：正典结果行（响应模型
  `GenerationRunResultOut` 显式列字段——无任何审核字段）；
- `GET /api/v1/generation/runs/{run_id}/files/{name}`：产物下载
  （resolve_run_file 白名单守卫：三件套 + 报告 + llm_raw/<资产>.json +
  audit/ 报告）；
- `GET /api/v1/generation/open-batch-defaults`：开放生成的合批、热梗及模态默认值。

旧任务链端点（/generation/tasks* 与 /assets/{asset_id}/tags）已随任务表
退役删除：生成的正典状态在 run 磁盘目录，结果经审核中心（/review/items
与 /asset-tags/*）消费。
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from tagplatform.api import (
    get_dataset_root_state,
    get_executor,
    get_session,
    get_settings_dep,
)
from tagplatform.orchestration import generation_runs as runs_orch
from tagplatform.orchestration.content import DatasetRootState
from tagplatform.orchestration.generation_runs import (
    GenerationRunRequest,
    GenerationRunResultOut,
    RunCreatedOut,
)
from tagplatform.settings import Settings
from tagplatform.tasks import TaskExecutor

router = APIRouter(prefix="/api/v1")


# ---------- 端点 ----------

class OpenGenerationDefaults(BaseModel):
    scenes: int
    directories: int
    characters: int = 1
    web_memes_enabled: bool = False
    modalities: list[str] | None = None


@router.get("/generation/open-batch-defaults", response_model=OpenGenerationDefaults)
def get_open_batch_defaults(
    settings: Settings = Depends(get_settings_dep),
) -> OpenGenerationDefaults:
    try:
        modalities = sorted(settings.mtg_modality_set)
    except ValueError:
        # 模态配置无效时仍可显示其他默认值，并允许开放评测手工选模态。
        modalities = None
    return OpenGenerationDefaults(
        scenes=settings.mtg_scene_batch_size,
        directories=settings.mtg_directory_batch_size,
        characters=settings.mtg_character_batch_size,
        modalities=modalities,
    )


@router.post("/generation/runs", response_model=RunCreatedOut)
def create_generation_run(
    body: GenerationRunRequest,
    session: Session = Depends(get_session),
    executor: TaskExecutor = Depends(get_executor),
    settings: Settings = Depends(get_settings_dep),
    dataset_root_state: DatasetRootState = Depends(get_dataset_root_state),
) -> RunCreatedOut:
    """创建生成 run 并提交执行（校验/建目录/提交在编排层）。"""
    return runs_orch.start_generation_run(
        session, executor, body,
        settings=settings,
        default_dataset_root=dataset_root_state.effective_root,
    )


@router.post("/generation/runs/{run_id}/cancel")
def cancel_generation_run(run_id: str, executor: TaskExecutor = Depends(get_executor)) -> dict:
    """请求取消生成 run（硬中断在途请求，保留已完成结果）。"""
    return {"ok": executor.cancel(run_id)}


@router.get("/generation/runs")
def list_generation_runs(
    settings: Settings = Depends(get_settings_dep),
) -> list[dict]:
    """run 列表（磁盘扫描 meta，最新在前；坏 run 目录跳过）。"""
    return runs_orch.list_generation_runs(settings)


@router.get("/generation/runs/{run_id}")
def get_generation_run(
    run_id: str,
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    """run 详情：meta + progress 尾部（+ open 审计内联）。"""
    return runs_orch.get_run_state(run_id, settings)


@router.delete("/generation/runs/{run_id}")
def delete_generation_run(
    run_id: str,
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    """run 删除（整目录 rmtree；活跃 409、不存在 404，映射在编排层）。"""
    return runs_orch.delete_generation_run(settings, run_id)


@router.get("/generation/runs/{run_id}/results",
            response_model=list[GenerationRunResultOut])
def get_generation_run_results(
    run_id: str,
    settings: Settings = Depends(get_settings_dep),
) -> list[GenerationRunResultOut]:
    """run 正典结果（results.json 透传；响应模型无任何审核字段）。"""
    return runs_orch.get_run_results(run_id, settings)


@router.get("/generation/runs/{run_id}/files/{name:path}")
def get_generation_run_file(
    run_id: str,
    name: str,
    settings: Settings = Depends(get_settings_dep),
):
    """run 产物下载（白名单守卫；llm_raw/<资产>.json 与 audit/ 报告按需放行）。

    `name` 用 path 转换器（白名单项可含子路径，如 llm_raw/<资产>.json）；
    穿越与白名单外形态由 resolve_run_file 守卫拦（404）。
    """
    return runs_orch.get_run_file(settings, run_id, name)
