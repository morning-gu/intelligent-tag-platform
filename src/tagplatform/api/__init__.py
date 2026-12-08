"""FastAPI 应用装配层（本包是唯一允许 import fastapi 的应用组装入口）。

依赖注入（供各 router `Depends` 引用）：
- `get_settings_dep`：每请求取 app 级 Settings；
- `get_session`：每请求 ORM 会话（请求结束自动关闭，不做隐式提交——
  写路由自行 commit）；
- `get_embedder`：app 级嵌入器单例（`create_app` 按
  `settings.use_mock_embedder` 构建一次，mock 路径零模型下载）；
- `get_executor`：app 级生成任务执行器单例（lifespan 启动时按
  `settings.generation_workers` 构建，0 = 同步执行，Task 9）；
- `get_closed_eval`：app 级闭环评测服务单例（create_app 构建此后常驻，
  评测对业务表只读、产物只写 settings.eval_output_root，Task 6）；
- `get_open_eval`：app 级开放评测服务单例（同上，产物只写
  settings.open_eval_output_root，open-eval Task 6）；
- `get_dataset_root_state`：数据集浏览根状态单例（Task 8：进程内 override、
  重启回落 settings.eval_dataset_root；与评测侧闭环服务的 override 各持
  一份互不串扰）；
- `get_current_user` / `require_admin`（api/depends.py）：会话认证两级
  门槛（阶段 3 B2）。

生命周期（lifespan）：启动时先做首管理员引导（user_account 空表经
`bootstrap_admin` 创建 admin，密码取 `TAGPLT_ADMIN_PASSWORD`，默认
admin123），随后构建执行器并孤儿清理（进程重启留下的资产构建/标签导入
在途任务复位 failed；生成侧随任务表退役——run 状态在磁盘 meta，无 DB
在途行）；关停时 `executor.shutdown()` 等待在途任务。

全 API 保护（阶段 3 B2）：除 `/health` 外的全部业务 router 在 create_app
include 时统一挂 `dependencies=[Depends(get_current_user)]`（一处 include
统一做法，后续新 router 同样在此挂）；auth router 例外——login 是取会话
的入口必须开放，/me 经端点级 get_current_user 自行保护，logout 仅清 cookie。

注意：本模块的 depends/router 导入语句必须放在依赖函数定义**之后**——
depends 与 router 模块会 `from tagplatform.api import get_session` 反向
引用本模块，若先导入则依赖函数尚不存在（循环导入）。
"""

import logging
import os
from collections.abc import Iterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from sqlalchemy.orm import Session
from tagplatform.services.auth import bootstrap_admin
from tagplatform.services.eval.open_service import OpenEvalService
from tagplatform.services.eval.service import ClosedEvalService
from tagplatform.services.eval.websearch_service import WebSearchEvalService
from tagplatform.capabilities.storage import create_engine_from_url, make_session_factory
from tagplatform.capabilities.embed import Embedder, build_embedder
from tagplatform.capabilities.llm import make_llm_client
from tagplatform.settings import Settings, get_settings
from tagplatform.tasks import TaskExecutor, reset_orphan_tasks
from tagplatform.tasks.tag_import import TagImportExecutor


def _configure_logging(settings: Settings) -> None:
    """装配根日志（uvicorn 只配置自己的 logger，应用 logger 默认静默）。

    没有这一步时 `logger.info`（生成流水线、过滤责任链）只会被 lastResort
    处理器吃到 WARNING 以上，INFO 全丢——现象就是"标签被丢了但日志里没
    任何线索"。仅在 root 尚未装 handler 时 basicConfig：不覆盖 uvicorn 与
    测试（caplog/pytest）已有的日志配置。
    """
    if logging.getLogger().handlers:
        return
    logging.basicConfig(
        level=str(settings.log_level).upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def get_settings_dep(request: Request) -> Settings:
    """请求级配置依赖：返回挂到 app.state 的 Settings 实例（每 app 一份）。"""
    return request.app.state.settings


def get_session(request: Request) -> Iterator[Session]:
    """每请求 ORM 会话依赖：从 app 级会话工厂取会话，请求结束自动关闭。"""
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_embedder(request: Request) -> Embedder:
    """嵌入器依赖：app 启动时按 settings 构建的单例（见 create_app）。"""
    return request.app.state.embedder


def get_executor(request: Request) -> TaskExecutor:
    """生成任务执行器依赖：lifespan 启动时构建的单例（见 create_app）。"""
    return request.app.state.executor


def get_closed_eval(request: Request) -> ClosedEvalService:
    """闭环评测服务依赖：create_app 构建的 app 级单例（同 get_executor 模式，
    Task 6）。"""
    return request.app.state.closed_eval


def get_open_eval(request: Request) -> OpenEvalService:
    """开放评测服务依赖：create_app 构建的 app 级单例（同 get_closed_eval
    模式，open-eval Task 6）。"""
    return request.app.state.open_eval


def get_websearch_eval(request: Request) -> WebSearchEvalService:
    """联网搜索评测服务依赖：create_app 构建的 app 级单例（同
    get_closed_eval 模式）。"""
    return request.app.state.websearch_eval


def get_tag_import_executor(request: Request) -> TagImportExecutor:
    return request.app.state.tag_import_executor


# 数据集浏览根状态类型（Task 8）：依赖定义在 router 导入之前（见模块尾注）
from tagplatform.orchestration.content import DatasetRootState  # noqa: E402


def get_dataset_root_state(request: Request) -> DatasetRootState:
    """数据集浏览根状态依赖：create_app 构建的 app 级单例
    （进程内 override，重启回落 settings 默认，见 orchestration.content）。"""
    return request.app.state.dataset_root_state


from tagplatform.api.depends import get_current_user, require_admin  # noqa: E402

from tagplatform.api.routers import (  # noqa: E402  (须在依赖定义之后)
    auth,
    config,
    dataset,
    generation,
    health,
    imports,
    library,
    metrics,
    prompts,
    review,
    tags,
    users,
)
from tagplatform.api.routers import eval as eval_router  # noqa: E402


def create_app(settings: Settings | None = None) -> FastAPI:
    """构建 FastAPI 应用并装配全部路由。

    未传入 settings 时回落到全局 `get_settings()`；
    传入的自定义 settings（如测试用临时文件库）挂到 `app.state.settings`
    供依赖取用。app 级资源（引擎/会话工厂/嵌入器/LLM 客户端）各构建一次
    挂 state：
    - 引擎与会话工厂绑定 settings.database_engine_url（database_url
      优先，空则 sqlite 文件路径；文件库父目录由引擎工厂的 sqlite 分支
      确保；表结构由 alembic 迁移管理，应用不建表）；
    - 嵌入器按 use_mock_embedder 构建单例（mock 用于测试与冒烟）；
    - LLM 客户端按 use_mock_llm 构建单例（mock 零网络，测试与冒烟）。
    lifespan：启动时先做首管理员引导（空表创建 admin，密码取
    TAGPLT_ADMIN_PASSWORD，默认 admin123），随后按 generation_workers 构建
    TaskExecutor（0 = 同步执行，生成 run 的四步执行序住执行器）并孤儿清理
    （资产构建 running 与标签导入 processing 复位 failed；生成侧随任务表
    退役，无 DB 在途行）；关停时关线程池等待在途任务结束。
    """
    if settings is None:
        settings = get_settings()
    _configure_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """启动：首管理员引导（最前）+ executor 构建 + 孤儿清理；关停：线程池等待在途任务。"""
        # 启动引导放最前（先于 executor 构建与孤儿清理）：user_account 空表
        # 时创建首管理员 admin（密码取 TAGPLT_ADMIN_PASSWORD，默认 admin123，
        # 生产环境务必经环境变量改密——README 注明）
        session = app.state.session_factory()
        try:
            bootstrap_admin(
                session,
                os.environ.get("TAGPLT_ADMIN_PASSWORD", "admin123"))
        finally:
            session.close()
        app.state.executor = TaskExecutor(
            app.state.session_factory, app.state.llm, app.state.embedder,
            workers=settings.generation_workers,
            prompt_sample_dir=settings.mtg_prompt_sample_dir, settings=settings)
        app.state.tag_import_executor = TagImportExecutor(app.state.session_factory, app.state.embedder)
        try:
            reset_orphan_tasks(app.state.engine)
            yield
        finally:
            app.state.tag_import_executor.shutdown()
            app.state.executor.shutdown()

    app = FastAPI(title="影视智能标签平台", lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = create_engine_from_url(settings.database_engine_url)
    app.state.session_factory = make_session_factory(app.state.engine)
    # 标签库直接读 tag_catalog / tag_define：把 app 引擎绑成"当前数据源"，
    # 生成线程池里的工作线程也因此取到同一个库视图（见 library.bind_engine）
    # （局部导入避免与 routers.library 重名）
    from tagplatform.services.tags import library as library_module

    library_module.bind_engine(app.state.engine)
    app.state.embedder = build_embedder(settings)
    app.state.llm = make_llm_client(settings)
    # 闭环评测服务（Task 6）：app 级单例——评测对业务表只读（DB 零写入
    # 红线），产物只写 settings.eval_output_root；session_factory 参数已随
    # Task 11 裁定删除（服务体内零 DB，干跑装配走全局引擎）
    app.state.closed_eval = ClosedEvalService(
        app.state.llm, app.state.embedder, settings)
    # 开放评测服务（open-eval Task 6）：app 级单例，红线同闭环——
    # dataset_root_owner 挂闭环服务（数据集根共享其 override 状态：open
    # 的数据集三端点 Depends(get_closed_eval)，override 只写闭环服务）；
    # busy_probe 互挂对端 active_run_id_lockless（跨服务互斥：同一时刻
    # 全进程只允许一个评测 run）。probe 必须无锁读——探测发生在本服务
    # start 持有自身锁的窗口内，再取对端锁即锁序倒置死锁（见 open_service
    # 模块 docstring「跨服务互斥」）
    app.state.open_eval = OpenEvalService(
        app.state.llm, app.state.embedder, settings,
        dataset_root_owner=app.state.closed_eval)
    # 联网搜索评测服务：app 级单例，红线与数据集根共享同开放。三方互斥
    # （closed/open/websearch）：每服务 probe 组合两对端 active_run_id_
    # lockless 之和（任一对端活跃 → 本服务 start 409；probe 无锁读纪律
    # 不变——三方锁序同开放双服务的协定）
    app.state.websearch_eval = WebSearchEvalService(
        app.state.llm, app.state.embedder, settings,
        dataset_root_owner=app.state.closed_eval)
    # 数据集浏览根状态（Task 8）：app 级单例——进程内 override、重启回落
    # settings.eval_dataset_root（数据集布局 data/<asset_id>/content.json 与
    # MovieTags 同构）；与评测闭环服务的 override 互不串扰（各持一份）
    app.state.dataset_root_state = DatasetRootState(settings.eval_dataset_root)
    app.state.closed_eval.busy_probe = (
        lambda: (app.state.open_eval.active_run_id_lockless()
                 or app.state.websearch_eval.active_run_id_lockless()))
    app.state.open_eval.busy_probe = (
        lambda: (app.state.closed_eval.active_run_id_lockless()
                 or app.state.websearch_eval.active_run_id_lockless()))
    app.state.websearch_eval.busy_probe = (
        lambda: (app.state.closed_eval.active_run_id_lockless()
                 or app.state.open_eval.active_run_id_lockless()))
    # /health 开放（存活探测无需登录）；其余业务 router 统一挂会话保护
    # （一处 include 统一做法；users router 的 admin 门槛在其端点级
    # require_admin——依赖缓存保证 get_current_user 每请求只解析一次）
    protected_deps = [Depends(get_current_user)]
    app.include_router(health.router)
    app.include_router(tags.router, dependencies=protected_deps)
    app.include_router(library.router, dependencies=protected_deps)
    app.include_router(imports.router, dependencies=protected_deps)
    app.include_router(dataset.router, dependencies=protected_deps)
    app.include_router(generation.router, dependencies=protected_deps)
    app.include_router(prompts.router, dependencies=protected_deps)
    app.include_router(users.router, dependencies=protected_deps)
    app.include_router(review.router, dependencies=protected_deps)
    app.include_router(metrics.router, dependencies=protected_deps)
    app.include_router(config.router, dependencies=protected_deps)
    app.include_router(eval_router.router, dependencies=protected_deps)
    app.include_router(eval_router.open_router, dependencies=protected_deps)
    app.include_router(eval_router.websearch_router, dependencies=protected_deps)
    # auth router：login 必须开放（见模块 docstring），/me 端点级自保护
    app.include_router(auth.router)
    return app
