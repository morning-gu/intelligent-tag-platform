"""pytest 公共 fixture。

`client` fixture 基于临时文件库 + mock 嵌入器 + mock LLM 配置构建 FastAPI
应用（真 app、真文件 DB），经 TestClient 在进程内发请求（不起真实服务端口）。
注：计划原文为 `httpx.Client(transport=ASGITransport(app=...))`，但 httpx 的
ASGITransport 仅支持异步（无同步 handle_request），故改用 FastAPI 官方推荐的
TestClient——同为 httpx 之上的同步封装，契约（同步、进程内、临时库）不变。
应用本身不建表（生产由 alembic 迁移管理），fixture 先按 `Base.metadata`
对临时库建表再启动 app。
`session` fixture 为 ORM 测试提供函数级隔离的内存库会话：每测试新建
`:memory:` 引擎并按 `Base.metadata` 建表，测试间零残留。
"""

import os
import tempfile

import pytest
from fastapi.testclient import TestClient

from tagplatform.capabilities.embed import make_embedder
from tagplatform.capabilities.llm import MockLLMClient
from tagplatform.settings import Settings

# 测试隔离：统一输出根与数据集根都指向临时目录，避免单测往仓库里写
# 文件、或误扫 /cache/MovieNet（零网络、零外部依赖红线）。get_settings()
# 的进程级缓存会带上这里的 TAGPLT_OUTPUT_ROOT（execute 路径的置信度
# 报告、mtg 审计兜底目录随之隔离；client fixture 另传每测试 tmp 输出根）。
os.environ.setdefault("TAGPLT_OUTPUT_ROOT", tempfile.mkdtemp(prefix="outputs-"))
os.environ.setdefault("TAGPLT_DATASET_ROOT", tempfile.mkdtemp(prefix="mtg-dataset-"))
# 只由显式指定临时目录的夹具采样，避免 Mock 流程覆盖本地实跑样本。
os.environ.setdefault("TAGPLT_MTG_PROMPT_SAMPLE_DIR", "")
# 评审模型默认空（同模回落）：env 优先级高于 .env，隔离本地 .env 里配的
# 独立评审模型，避免「默认无评审模型」类单测被本地配置污染。
os.environ.setdefault("TAGPLT_OPEN_EVAL_REVIEW_MODEL", "")
# 生成召回腿默认关：同上理由，本地 .env 的 TAGPLT_CLOSED_GENERATE_RECALL=
# true（33 部对比 run 时的实验开关）会污染「默认关零漂移」类单测——
# 显式开启的用例经 monkeypatch 的 Settings 覆盖，不受此影响。
os.environ.setdefault("TAGPLT_CLOSED_GENERATE_RECALL", "false")
# llm_raw 落盘默认不带 LLM 原始输入：同上理由，本地 .env 的诊断开关会
# 毒化「批次行精确键集」类单测（llm_raw 行多出 messages 键）——显式
# 开启的用例经 monkeypatch 的 Settings 覆盖，不受此影响。
os.environ.setdefault("TAGPLT_CLOSED_LLM_RAW_INPUT", "false")
# Gauss 三变量：无条件置空（.env 激活与运维 shell 残留一并压掉——pydantic 进程
# env 强于 .env，setdefault 挡不住 shell 毒化）。不屏蔽则 app 级测试全走 psycopg2
# creator（进程无 LD_LIBRARY_PATH 即 ImportError），且可能真连共享库。Gauss 彩排
# 走专用变量 TAGPLT_GAUSS_REHEARSAL_URL/_PASSWORD（本清空不碰），测试体内注入
# ——见 Task 4。
os.environ["TAGPLT_DATABASE_URL"] = ""
os.environ["TAGPLT_DATABASE_PASSWORD"] = ""
os.environ["TAGPLT_DB_SCHEMA"] = ""

# 治理流水线（Task 7）等测试共用的确定性 mock 嵌入器（零网络、零模型下载）
MOCK_EMBEDDER = make_embedder("mock", mock=True)

# 生成流水线（Task 5/6/8）等测试共用的确定性 mock LLM 客户端（零网络、零随机源）
MOCK_LLM = MockLLMClient()


@pytest.fixture(autouse=True)
def tag_library(tmp_path):
    """每个测试一份临时标签库（JSON 夹具 + 一个"无 session/client 时"的兜底库）。

    不请求 `session` / `client` 的用例（如纯召回/对齐单测）直接
    `try_load_library()`，读的就是这里绑定的临时库；`session` / `client`
    fixture 之后会再绑它们自己的引擎并灌默认行（那一步受
    `@pytest.mark.empty_library` 控制，避免污染"空库"用例）。
    """
    from tagplatform.services.tags import library as library_mod
    from tagplatform.capabilities.storage import create_engine_for
    from tagplatform.capabilities.storage.models import Base
    from tests.library_fixture import bind_engine, unbind_engine, write_library

    engine = create_engine_for(str(tmp_path / "taglibrary.db"))
    Base.metadata.create_all(engine)
    bind_engine(engine)

    root = write_library(tmp_path / "taglibrary")

    library_mod._CACHE.clear()
    library_mod._INDEX_CACHE.clear()
    library_mod._DIR_VECTOR_CACHE.clear()
    yield root
    unbind_engine(engine)
    engine.dispose()
    library_mod._CACHE.clear()
    library_mod._INDEX_CACHE.clear()
    library_mod._DIR_VECTOR_CACHE.clear()


@pytest.fixture
def client(tmp_path, request):
    """进程内同步测试客户端：真 app + 临时文件 DB + mock 嵌入器 + mock LLM。

    API 层（Task 10/11）的导入/批次/标签/生成路由需要文件库与嵌入器/LLM：
    - database_path 指向 tmp_path 下的临时文件（每测试隔离，测试间零残留）；
    - use_mock_embedder=True 使 create_app 构建确定性 MockEmbedder；
    - use_mock_llm=True 使 create_app 构建确定性 MockLLMClient（零网络，
      生成路由端到端可用，Task 9）；
    - generation_workers=0 钉死同步执行：executor.submit_run 返回即 run
      完成，POST /generation/runs 响应已是真实终态（T7 的端到端测试模式）；
    - 表结构先经 Base.metadata.create_all 写入临时库（应用不负责建表）；
    - 启动后即以 admin 登录：cookie 随 TestClient 会话自动携带，既有
      API 测试断言零改动即处于已认证上下文（阶段 3 B2 全 API 保护）。
      口令取 settings.admin_password——与 create_app 内 load_users 的
      回落口令**同源同对象**（Task 11 账号配置化：users_file 为空时回落
      单管理员 admin、口令即 settings.admin_password；lifespan 已不再
      引导 admin）。不直读 os.environ：pydantic-settings 使进程 env 与
      .env 均生效（进程 env 优先），而 os.environ 要等 create_app 内
      make_llm_client 的 load_dotenv 把 .env 合并进进程 env 后才看得见
      口令——旧写法靠这层偶合时序才碰巧同值，走 settings 则无论合并
      与否都与登录校验侧同源。在 fixture 内读取而非依赖测试体
      monkeypatch（fixture 与测试体的执行顺序不保证）。
    """
    # api 延迟 import：与 session/content_fixture 同理——顶部 import 会经
    # tagplatform.api → tasks/routers 拉起全链路服务模块，其 models 导入在
    # 表结构切换期（Task 1-10）未就位时拖垮整个测试套件的收集；放进
    # fixture 体内只影响使用 client 的测试。
    from tagplatform.api import create_app
    from tagplatform.capabilities.storage import create_engine_for
    from tagplatform.capabilities.storage.models import Base

    db_path = tmp_path / "tagplatform.db"
    settings = Settings(database_path=str(db_path), use_mock_embedder=True,
                        use_mock_llm=True, generation_workers=0,
                        # 模型视图字段钉死默认值：.env / 进程环境可能覆盖
                        # （如 TAGPLT_OPEN_EVAL_REVIEW_MODEL），契约测试
                        # 要确定性断言
                        mtg_judge_model="deepseek-v4.1-flash",
                        mtg_judge_enabled=True,
                        embedding_backend="local",
                        embedding_model="BAAI/bge-m3",
                        open_eval_review_model="",
                        mtg_prompt_sample_dir=str(tmp_path / "prompt-samples"),
                        # 数据集根指向空目录：上传不会误命中真实 MovieNet，
                        # 也避免测试去扫 /cache/MovieNet
                        dataset_root=str(tmp_path / "movienet"),
                        # 评测根同理隔离：数据集根指向空目录（评测 API 测试
                        # 往这里写迷你 MovieTags，绝不扫真实 /cache/MovieTags）；
                        # 产物统一根 output_root 隔离进 tmp（数据层重构
                        # Task 2：eval closed/open/websearch 与 generation
                        # 的派生根、mtg 审计与置信度报告兜底目录全部落在
                        # tmp 下，报告/meta 落盘不污染 data/）
                        eval_dataset_root=str(tmp_path / "eval-ds"),
                        output_root=str(tmp_path / "outputs"))
    engine = create_engine_for(str(db_path))
    Base.metadata.create_all(engine)
    engine.dispose()  # 建表引擎即弃，app 内部自建引擎

    app = create_app(settings)
    # 标签库两表是 pre_asset_tag 的外键父表：把 app 引擎绑定到测试库，
    # 非「空库」用例再灌一遍默认库（测试中途 write_library 会自动同步）
    from tests.library_fixture import bind_engine, seed_database, unbind_engine

    bind_engine(app.state.engine)
    if not request.node.get_closest_marker("empty_library"):
        seed_database(app.state.engine)
    with TestClient(app) as http_client:
        # 口令与 load_users 回落口令同源（settings 而非 os.environ：
        # .env 里配的口令也生效——终审必修项 2）
        login = http_client.post("/api/v1/auth/login", json={
            "username": "admin",
            "password": settings.admin_password,
        })
        assert login.status_code == 200, f"client fixture 登录失败：{login.text}"
        yield http_client
    unbind_engine(app.state.engine)
    app.state.engine.dispose()  # 释放 app 级连接（Windows 文件句柄）


@pytest.fixture
def content_fixture():
    """解析 fixtures/content_movie.json 为 ContentJSON（内容导入测试输入）。

    parse_content 延迟 import：与 session fixture 同理，模型层未就位时
    只影响使用本 fixture 的测试，不拖垮整套件收集。
    """
    import json
    from pathlib import Path

    from tagplatform.schemas import parse_content

    fixture_path = Path(__file__).parent / "fixtures" / "content_movie.json"
    data = json.loads(fixture_path.read_text(encoding="utf-8"))
    return parse_content(data)


@pytest.fixture
def session(tag_library, request):
    """函数级隔离的内存库 ORM 会话（每测试重建库与表）。

    models 延迟 import：models.py 属 Task 3 产物，若放在模块顶部，
    其未就位时整个测试套件的收集都会失败；放进 fixture 体内只影响
    使用 session 的测试。

    引擎绑成标签库"当前数据源"，并灌一遍默认库（目录 + 标签），这样
    `pre_asset_tag` 的外键父行、以及“库内已有标签”的用例都不必各自造数据。
    断言"空库"行数的模块用 `@pytest.mark.empty_library` 关掉这次预置。
    """
    from tagplatform.capabilities.storage import create_engine_for, make_session_factory
    from tagplatform.capabilities.storage.models import Base
    from tests.library_fixture import bind_engine, seed_database, unbind_engine

    engine = create_engine_for(":memory:")
    Base.metadata.create_all(engine)
    bind_engine(engine)
    if not request.node.get_closest_marker("empty_library"):
        seed_database(engine)
    factory = make_session_factory(engine)
    with factory() as orm_session:
        yield orm_session
    unbind_engine(engine)
    engine.dispose()
