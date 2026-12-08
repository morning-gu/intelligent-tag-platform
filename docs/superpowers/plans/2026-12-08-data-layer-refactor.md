# 数据层重构实施计划（四表精简、任务核心去 DB、统一磁盘输出）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把数据层精简为 4 张核心表，生成/评测任务核心改为零 DB 纯计算，任务输出统一落 `data/outputs/`，内容打标页只读磁盘、审核中心只读 DB，评测以磁盘路径三元组为输入。

**Architecture:** 仓储模式 + 引擎工厂 + 纯函数任务核心：接口归 services 层定义、SQLAlchemy 实现归 `capabilities/storage/repositories/`；编排层（orchestration）是唯一同时碰 DB 与磁盘的层；run 目录（meta/progress/results）是任务状态唯一真相。cutover 采用"先建旁路、逐域切换、最后删表"三段式，每任务后测试套件保持绿。

**Tech Stack:** FastAPI + SQLAlchemy 2.0 + alembic（sqlite 现役，pg 预留挂点）、openpyxl、React + antd 6 + vite/vitest。

**Spec:** `docs/superpowers/specs/2026-12-08-data-layer-refactor-design.md`

## Global Constraints

- 分层红线：`services/generation/**`（`repository.py` 除外）、`services/eval/**`、`services/runs/**`、`services/content/dataset.py`、`services/tags/library_xlsx.py` 不得 import `sqlalchemy` 或 `capabilities.storage.models`（Task 14 固化为 lint 测试，此前每任务自觉遵守）。
- 评测链路零 DB session；`/generation/runs*` 响应不得出现任何审核状态字段。
- run_id 统一格式 `run-YYYYMMDD-HHMMSS-xxxx`。
- 数据集格式 = `data/MovieTags`：`data/<tt>/content.json`、`gt/*.csv` 三列（movieId,tagId,relevance）、标签库 xlsx。
- alembic 迁移只保证 sqlite；sqlite 的 FK 变更必须走 `batch_alter_table`。
- 前端沿用 antd 默认风格与主色，零视觉改版（用户既定偏好）。
- 测试零网络、零模型下载：沿用 conftest 的 MockLLM/MockEmbedder 约定；磁盘类断言一律用 tmp_path。
- 磁盘是"生成态"正典：run 终态后 `results.json` 不再改写。
- 与设计的一处偏差：迁移拆为 0023（增列+去 FK+清空两表，服务生成切换）与 0024（删 7 表+删 `task_id` 列，收口）两条，保证每个任务可独立提交且套件绿；终态与设计一致。

## Review Focus

1. **损坏/半成品 run 目录**（meta.json 缺失或非法 JSON、写一半的 results.json）——读侧须跳过或返回 None，绝不让列表/详情端点 500。测试钉在 Task 2（protocol 层坏 meta 用例）与 Task 7（API 层坏 run 目录用例）。
2. **重复导入幂等**——同一资产同 origin 重跑 run 后：旧 pending 行被清、`approved/rejected` 已定稿行不动。测试钉在 Task 6（import_run 用例）。
3. **open 来源自动通过语义**——open 命中库内标签仍自动 approved 并写 `asset_tag`。测试钉在 Task 6。
4. **xlsx 坏输入**（缺 sheet/列头不全/坏字节）——解析层报 `header_error`/异常，API 映射 422 带明细，不 500。测试钉在 Task 3 与 Task 10。
5. **数据集目录脏内容**（子目录无 content.json、content.json 非法 JSON）——`list_assets` 跳过、`load` 抛可映射 404 的异常。测试钉在 Task 5。

---

### Task 1: 引擎工厂与数据库 URL

**Files:**
- Create: `src/tagplatform/capabilities/storage/engines.py`
- Modify: `src/tagplatform/capabilities/storage/__init__.py`、`src/tagplatform/settings.py`、`src/tagplatform/api/__init__.py`、`alembic/env.py`
- Test: `tests/test_engines.py`

**Interfaces:**
- Produces: `create_engine_from_url(url: str) -> Engine`（sqlite 走 PRAGMA WAL/foreign_keys；未注册后端抛 `ValueError`）；`register_backend(name: str, hook: Callable[[str], Engine]) -> None`（pg 预留扩展点）；`Settings.database_url: str = ""` + `Settings.database_engine_url -> str`（property：空则 `f"sqlite:///{database_path}"`）。
- 保持：`create_engine_for(path: str) -> Engine` 签名不变（内部转调 `create_engine_from_url`），现有测试/夹具零改动。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_engines.py
def test_sqlite_url_gets_pragma():
    engine = create_engine_from_url("sqlite:///:memory:")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1

def test_unknown_backend_raises():
    with pytest.raises(ValueError, match="未注册数据库后端"):
        create_engine_from_url("postgresql+psycopg://u:p@h/db")

def test_settings_url_fallback():
    assert Settings(database_path="x.db").database_engine_url == "sqlite:///x.db"
    assert Settings(database_url="sqlite:///y.db").database_engine_url == "sqlite:///y.db"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_engines.py -v`
Expected: FAIL（`create_engine_from_url` 未定义）

- [ ] **Step 3: 实现 `engines.py`**

后端注册表 `_BACKEND_HOOKS` 只注册 sqlite（含现 `__init__.py` 的 PRAGMA 事件监听迁移）；`__init__.py` 的 `create_engine_for` 改为 `create_engine_from_url(f"sqlite:///{path}")` 并保留父目录自建逻辑。`api/__init__.py:185` 与 `alembic/env.py` 改用 `settings.database_engine_url`。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_engines.py tests/test_models.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/capabilities/storage/ src/tagplatform/settings.py src/tagplatform/api/__init__.py alembic/env.py tests/test_engines.py
git commit -m "feat(storage): 数据库引擎工厂与 URL 化配置"
```

### Task 2: run 目录协议模块与输出根统一

**Files:**
- Create: `src/tagplatform/services/runs/__init__.py`、`src/tagplatform/services/runs/protocol.py`
- Modify: `src/tagplatform/settings.py`（删 `eval_output_root`/`open_eval_output_root`/`websearch_eval_output_root`/`mtg_report_dir`/`closed_confidence_report_dir` 五字段，增 `output_root: str = "data/outputs"`）、`services/eval/service.py`、`open_service.py`、`websearch_service.py`（root 取值改 property）、`services/generation/open/mtg/pipeline.py`（审计目录参数化）、`services/generation/closed/confidence.py`（报告目录参数化）、`tests/conftest.py`、`deploy/` 文档
- Test: `tests/test_runs_protocol.py`

**Interfaces:**
- Produces: `new_run_id() -> str`；`create_run_dir(root: Path) -> tuple[str, Path]`；`write_meta(run_dir, meta: dict) -> None`（原子替换）；`read_meta(run_dir) -> dict | None`（坏 JSON → None）；`append_progress(run_dir, record: dict) -> None`；`read_progress(run_dir) -> list[dict]`；`write_results(run_dir, rows: list[dict]) -> None`（tmp+rename 原子写）；`read_results(run_dir) -> list[dict]`；`list_runs(root: Path) -> list[dict]`（扫 meta，坏目录跳过）；`resolve_run_file(run_dir, name, whitelist: tuple[str, ...]) -> Path`（穿越/白名单外抛 `ValueError`）。
- Produces: `Settings.output_root` 及派生 property `generation_output_root -> str`（`output_root/generation`）、`eval_output_root -> str`（`output_root/eval/closed`）、`open_eval_output_root`、`websearch_eval_output_root`（同名 property 替代原字段，eval 三服务的取值点零改动）。
- Produces: mtg 审计与置信度报告目录经调用方传参：`pipeline._write_report(report_dir: Path, …)`、`confidence.apply_confidence(..., report_dir: Path)`（run 内 = `run_dir/"audit"`；评测 open 已有 per-run 重定向机制沿用）。

- [ ] **Step 1: 写失败测试**（`tests/test_runs_protocol.py`：round-trip meta/progress/results；坏 meta.json → `read_meta` 返回 None、`list_runs` 跳过；`resolve_run_file("../x", …)` 抛 ValueError；run_id 正则 `^run-\d{8}-\d{6}-[0-9a-z]{4}$`）
- [ ] **Step 2: 跑测试确认失败**（模块不存在）
- [ ] **Step 3: 实现 `protocol.py`**（纯 pathlib+json，零 DB；原子写统一 tmp 文件+`os.replace`）
- [ ] **Step 4: settings 收敛 + eval 三服务与审计目录切换**

conftest 的 `client` fixture 改传 `output_root=str(tmp_path / "outputs")`，删除五个旧字段传参与顶部 `TAGPLT_MTG_REPORT_DIR`/`TAGPLT_CLOSED_CONFIDENCE_REPORT_DIR` env；评测相关测试同步改路径断言；`deploy/` 内 env 名变更写入文档。

- [ ] **Step 5: 全量回归**（`python -m pytest -x -q`，eval 测试为新根路径）
- [ ] **Step 6: Commit**（`refactor(runs): 统一输出根与 run 目录协议`）

### Task 3: xlsx→TagLibrary 桥接

**Files:**
- Create: `src/tagplatform/services/tags/library_xlsx.py`
- Test: `tests/test_library_xlsx.py`

**Interfaces:**
- Consumes: `parse_tag_excel(data: bytes) -> ExcelParseResult`（`governance/excel.py:402`）；`TagLibrary.from_rows(dir_rows, tag_rows)`（`library.py:280`，接受带属性的任意行对象）；`TagRow` 字段（tag_id/tag_name/tag_type/description/parent_tag/aliases/applicable_scope/status/is_dir/dir_type）。
- Produces: `library_from_xlsx(data: bytes) -> TagLibrary`——header_error 时抛 `ValueError`（带明细）；`ExcelParseResult.errors` 非空时抛 `ValueError`（行级错误聚合）。目录行（is_dir=True）映射为 from_rows 的 dir 行（dir_id=tag_id、dir_name=tag_name、parent_id 由 parent_tag 名称查表解析、dir_type 缺省 dir_dynamic）；标签行映射 tag 行（status 缺省 active）。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_library_xlsx.py
def test_real_movietags_xlsx():
    lib = library_from_xlsx((Path("data/MovieTags/movietags-qr1.xlsx")).read_bytes())
    assert lib.tags and lib.dirs
    assert all(t.tag_id for t in lib.tags)

def test_bad_header_raises():
    with pytest.raises(ValueError, match="header"):
        library_from_xlsx(b"not-an-xlsx")

def test_row_errors_raise():
    # 用 openpyxl 现造：标签行缺 tag_id → parse errors 非空 → ValueError 聚合明细
```

- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 实现**（纯内存转换，目录名→dir_id 建一次映射；parent 名找不到时该行并入根级不报错——评测干跑宁宽松）
- [ ] **Step 4: 跑测试确认通过**（含 docs/movietags-template.xlsx 双表模板一例）
- [ ] **Step 5: Commit**（`feat(tags): xlsx 直读为评测标签库`）

### Task 4: TagProducer 协议去 session

**Files:**
- Modify: `src/tagplatform/services/generation/base.py:162`（协议签名）、`closed/producer.py:206`、`open/producer.py:37`（转调 pipeline）、`open/mtg/pipeline.py:798`、`websearch/producer.py:172`、`assemble.py`（`load_assembly_context` 删 session 形参，内部 `try_load_library()` 经全局引擎）、`services/eval/service.py:738`、`open_service.py`、`websearch_service.py`（`produce(spec, None, …)` → `produce(spec, …)`）
- Test: 既有 `tests/test_filtering.py`、`test_generation_*.py` 中 produce 调用点同步；新增断言

**Interfaces:**
- Produces: `TagProducer.produce(self, spec: GenerationSpec, llm, embedder, trace: ProduceTrace | None = None) -> list[ProducedTag]`（全仓库唯一签名，session 形参删除）。
- Produces: `load_assembly_context(mode: str, policy_json: str = "") -> AssemblyContext`（无 session 形参）。

- [ ] **Step 1: 新增失败测试**（grep 式守卫：读 `base.py` 源码断言 `produce` 签名不含 `session`；三个 producer 的调用点单测同步改）
- [ ] **Step 2: 确认失败**
- [ ] **Step 3: 全仓改签名**（producer 内部本就不用 session，纯删形参与调用点实参；`assemble.py` 的 `try_load_library(session)` 改无参调用）
- [ ] **Step 4: 全量回归**（`python -m pytest -x -q`）
- [ ] **Step 5: Commit**（`refactor(generation): TagProducer 协议去除 session 形参`）

### Task 5: DatasetReader 与 content 纯助手收编

**Files:**
- Create: `src/tagplatform/services/content/dataset.py`
- Modify: `src/tagplatform/services/eval/dataset.py:181-211`（content 加载改调共享函数）、`services/content/__init__.py`
- Test: `tests/test_dataset_reader.py`

**Interfaces:**
- Consumes: `content_io.load_content(raw_json: str) -> ContentJSON`（`services/content/content_io.py:40`，纯函数，原地保留）。
- Produces: `load_dataset_content(path: Path) -> ContentJSON`（= 读文件 + `load_content`，eval 的 `speak_id→speaker_id` 改名逻辑一并收编于此，eval/generation 共用）；`class DatasetReader: __init__(root: str | Path)`、`list_assets() -> list[str]`（扫 `root/data/*/content.json`，缺文件的目录跳过）、`load(asset_id) -> ContentJSON`（缺 → `FileNotFoundError`）、`asset_name(asset_id) -> str`（content 标题字段，无则目录名）。

- [ ] **Step 1: 写失败测试**（tmp_path 造迷你数据集：两个正常 tt 目录 + 一个空目录 + 一个坏 JSON 目录 → list 只回两个；load 缺失抛 FileNotFoundError；asset_name 回退目录名；eval dataset 测试改断言共享函数行为）
- [ ] **Step 2: 确认失败**
- [ ] **Step 3: 实现 `dataset.py`**（零 DB；`movie_import.resolve_scene_frames`、`assets/builder.pick_keyframes` 本任务不动——它们继续留在原文件，Task 8 删除功能时保留）
- [ ] **Step 4: 跑测试 + eval 测试回归**
- [ ] **Step 5: Commit**（`feat(content): DatasetReader 与共享 content 加载`）

### Task 6: 生成结果序列化、0023 迁移与入库仓储

**Files:**
- Create: `src/tagplatform/services/generation/results.py`、`src/tagplatform/services/generation/repository.py`（接口）、`src/tagplatform/capabilities/storage/repositories/__init__.py`、`.../library.py`、`.../generation.py`
- Modify: `src/tagplatform/capabilities/storage/models.py`（`pre_asset_tag` 增 `asset_name: Text | None`、`run_id: Text | None`；`pre_asset_tag`/`asset_tag` 的 `asset_id` 去 FK；`task_id` 列暂保留）、`services/generation/persist.py`（`persist_tags` 增 `asset_name`/`run_id` 参数）、`services/generation/review/service.py:84`（`_ingest_new_tag` 改调仓储，不再 import `ingest.record_tag_definition`）、`alembic/versions/0023_*.py`
- Test: `tests/test_results_io.py`、`tests/test_generation_repository.py`、改 `tests/test_models.py`

**Interfaces:**
- Produces: `produced_tag_to_dict(tag: ProducedTag, *, asset_id: str, asset_name: str) -> dict`；`produced_tag_from_dict(row: dict) -> tuple[str, str, ProducedTag]`（evidence 经 `asdict`/重建往返无损）。
- Produces: 接口 `class GenerationImportRepository(Protocol): def import_run(self, run_dir: Path, *, origin: str) -> PersistSummary`（读 `run_dir/results.json`，按 asset 分组；沿用 `persist_tags` 的 dedup/自动通过/挂载语义；`run_id` 取 `meta.json` 的 run_id；`record_alias` 别名回写 `tag_define.aliases` 移入此处；不 commit 语义改为一事务内 commit——调用方只有执行器线程）。
- Produces: 接口 `class TagLibraryRepository(Protocol): def load_snapshot(self) -> TagLibrary`；`def import_from_rows(self, rows: list[TagRow]) -> GovernanceResult`（包 `run_governance`，见 Task 9 改造）；`def merge_new_tag(self, *, dir_id: str, tag_name: str, description: str = "", aliases: list[str] | None = None) -> str`（返回 tag_id；承接原 `ingest.record_tag_definition` 语义）。
- Produces: alembic 0023：`batch_alter_table` 去 `pre_asset_tag`/`asset_tag` 的 asset_id FK、增两列、`DELETE FROM pre_asset_tag` / `DELETE FROM asset_tag`（清空重开张，用户已确认）。
- Produces: partial 唯一索引 `ux_pre_tag_catalog`/`ux_pre_tag_candidate` 补 `postgresql_where=text(…)`（与 `sqlite_where` 同谓词，pg 挂点的静态保证；sqlite 行为零变化）。

- [ ] **Step 1: 写失败测试**（`test_results_io.py`：ProducedTag 往返无损含 evidence/provenance；`test_generation_repository.py`：session 夹具 + tmp run 目录 → import_run 后断言 pending 行带 asset_name/run_id、重跑同 asset×origin 清旧行、finalized 行保留、open origin 命中库内自动 approved+asset_tag、别名回写 tag_define.aliases、closed 全量 pending）
- [ ] **Step 2: 确认失败**
- [ ] **Step 3: 实现**（`persist.py` 的 `task_id` 形参改 `run_id`、增 `asset_name`；`_mount_asset_tag` 不变；仓储实现持 `session_factory`，import_run 内 `with factory() as s:` 一事务）
- [ ] **Step 4: 跑迁移测试**（`test_migrations.py` 更新：0023 后 pre/asset_tag 无 media_asset FK、两表空；`EXPECTED_HEAD_TABLES` 暂仍 11 张——7 表 0024 才删）
- [ ] **Step 5: review 服务 `_ingest_new_tag` 切仓储**（`test_review_service.py` 回归）
- [ ] **Step 6: 全量回归 + Commit**（`feat(storage): 生成入库仓储、结果序列化与 0023 增列迁移`）

### Task 7: 生成 run 执行器与新 API（cutover）

**Files:**
- Create: `src/tagplatform/orchestration/generation_runs.py`
- Modify: `src/tagplatform/tasks/runner.py`（`TaskExecutor.submit_run(run_dir: Path, params: GenerationRunParams)`，去任务行/任务表读写）、`src/tagplatform/api/routers/generation.py`（整文件重写为 runs 端点）、`api/__init__.py`（路由注册与 executor 装配）、`orchestration/review.py:204-206,281`（title 改 `pre_asset_tag.asset_name`，去 media_asset join）
- Delete: `src/tagplatform/orchestration/tasks.py`、`services/generation/execute.py`
- Test: `tests/test_api_generation_runs.py`（新写）；删/改 `tests/test_api_generation.py`、`test_task_runner.py`、`test_persist.py`、`test_generation_tasks_*.py`

**Interfaces:**
- Consumes: Task 2 协议模块、Task 4 无 session 的 produce、Task 5 DatasetReader、Task 6 两仓储。
- Produces: `class GenerationRunRequest(BaseModel): dataset_root: str; assets: list[str] | None（None=全部）; mode: str; policy: GenerationPolicy | None; generation_batch: OpenGenerationBatch | None; web_memes_enabled: bool | None`。
- Produces: `start_generation_run(session, executor, body, *, settings) -> RunCreatedOut`（校验 mode/数据集存在性 → 建目录写 meta(running) → submit）；`list_generation_runs(settings) -> list[dict]`（protocol.list_runs）；`get_run_state(run_id, settings) -> dict`。
- Produces: 端点 `POST /api/v1/generation/runs`、`GET /api/v1/generation/runs`、`GET /api/v1/generation/runs/{run_id}`（meta+progress 尾部）、`GET /api/v1/generation/runs/{run_id}/results`（透传 results.json，响应模型**无任何审核字段**）、`GET /api/v1/generation/runs/{run_id}/files/{name}`（白名单 = report.json/report.md/meta.json/progress.jsonl/results.json/llm_raw/*）。
- Produces: 执行器四步序：装配（`TagLibraryRepository.load_snapshot` + DatasetReader + `load_assembly_context`/`build_spec`，`GenerationSpec.task_id` 字段填 run_id）→ 核心（produce 逐资产，写 progress.jsonl + llm_raw）→ 落盘（`write_results` + meta 终态）→ 入库（`GenerationImportRepository.import_run`，失败记 meta.import_error 不改 run 终态）。mtg 审计/置信度报告写 `run_dir/audit/`（Task 2 参数）。

- [ ] **Step 1: 写失败测试**（`test_api_generation_runs.py`：tmp 迷你数据集 + seed 库 + mock LLM/embedder + `generation_workers=0` 同步模式；断言 POST 返回 run_id、meta/results/progress/llm_raw 齐备、`GET results` 响应键不含 review/status 类字段、pre_asset_tag 行 pending 带 asset_name/run_id、llm_raw 按资产分文件；坏 run 目录的 GET 不 500；`dataset_root` 不存在 → 422）
- [ ] **Step 2: 确认失败**
- [ ] **Step 3: 实现编排与执行器**（`_execute_run` 内 DB 仅两处：装配前快照、终态后 import；其余纯计算+磁盘）
- [ ] **Step 4: 重写 router + 删旧链**（旧 `/generation/tasks*`、`/assets/{id}/tags` 端点删除；`api/__init__.py` 清任务相关引导；review join 切 asset_name；旧测试文件删除/重写为等价新链路断言）
- [ ] **Step 5: 全量回归 + Commit**（`refactor(generation): 生成任务切 run 磁盘正典并自动入库`）

### Task 8: 数据集浏览 API 与媒体功能下线

**Files:**
- Create: `src/tagplatform/api/routers/dataset.py`
- Modify: `src/tagplatform/api/__init__.py`、`orchestration/content.py`（资产列表/详情改 DatasetReader）
- Delete: `api/routers/media.py`、`api/routers/video.py`、`orchestration/media.py`、`services/content/media.py`、`services/content/asset_build.py`、`services/content/content_import.py`、`services/content/reset.py`、`services/content/movie_import.py`（**仅删除导入流程函数**；`resolve_scene_frames` 若被 producer 引用则移入 `services/content/frames.py` 纯函数模块）、`services/content/assets/`（`pick_keyframes` 同上移入）
- Test: `tests/test_api_dataset.py`（新写）；删 `test_api_media.py`、`test_api_video.py`、`test_api_asset_build.py`、`test_content_import.py`、`test_movie_import.py`、`test_e2e_vision_pipeline.py`、`test_clear_reset_*.py` 中媒体段

**Interfaces:**
- Produces: `POST /api/v1/dataset/root`（body `{root}`，进程内 override + 重启回落，复用评测 dataset-root 机制）、`GET /api/v1/dataset/assets` → `list[{asset_id, title}]`、`GET /api/v1/dataset/assets/{asset_id}` → ContentJSON（404 映射）。
- 注意：`services/content/ingest.py` 本任务**保留**（record_tag_definition 已在 Task 6 迁走，其余函数待 Task 9 治理改造时一并清）；`tag_change_log` 的引用点（content/ingest、tags/governance）在 Task 9 摘除。

- [ ] **Step 1: 写失败测试**（set root → list 出迷你数据集两资产；detail 回 ContentJSON；坏 root 422；无 content.json 的资产 404）
- [ ] **Step 2: 确认失败**
- [ ] **Step 3: 实现 router + 删媒体链**（删前 grep `from tagplatform.services.content` 与 `routers.media|video` 确认引用清零；frames 纯函数模块承接 producer 依赖）
- [ ] **Step 4: 全量回归 + Commit**（`refactor(content): 内容管理切换数据集浏览并下线媒体链路`）

### Task 9: Excel 导入同步化与治理去任务表

**Files:**
- Modify: `src/tagplatform/services/tags/governance/pipeline.py:655`（`run_governance(rows, session, embedder, *, file_name="governance", parse_errors=None) -> GovernanceResult`——删 `task` 形参与 TagImportTask 创建、删 tag_change_log 写入）、`api/routers/imports.py`（重写：`POST /api/v1/imports` 同步上传→parse→`TagLibraryRepository.import_from_rows`→返回 GovernanceResult；删除任务列表/撤销/导出端点）、`orchestration/imports.py`、`tasks/tag_import.py`（删）、`services/content/ingest.py`（删剩余 DB 写函数）、`orchestration/tags.py:161`（导入编排改直调）
- Test: 改 `tests/test_api_imports.py`（同步语义）、`test_governance.py`（无任务行断言）

**Interfaces:**
- Produces: `POST /api/v1/imports`（multipart xlsx/xml → 200 `GovernanceResult` 摘要 / 422 解析错误明细）；任务轮询、撤销、导出端点全部删除。

- [ ] **Step 1: 写失败测试**（同步导入返回摘要；坏文件 422 带 header/行错误；DB 断言 tag_catalog/tag_define 已写入、无 tag_import_task 行——该表此时尚在 models，断言"无写入"）
- [ ] **Step 2: 确认失败**
- [ ] **Step 3: 改造治理与路由**（pipeline 摘要不再依赖 task；audit log 写入整段删除）
- [ ] **Step 4: 全量回归 + Commit**（`refactor(imports): Excel 导入同步直写`）

### Task 10: 评测去 DB 与三路径输入

**Files:**
- Modify: `src/tagplatform/api/routers/eval.py`（closed/open/websearch 三处 `StartRunRequest` 增 `library_xlsx_path: str`、`dataset_root: str | None`、`gt_path: str`；起跑校验文件存在 → 404/422）、`orchestration/eval.py`（`_library_tag_ids` 改内存 TagLibrary；装配调 `library_from_xlsx`）、`services/eval/service.py`、`open_service.py`、`websearch_service.py`（`load_assembly_context` 调用点换 xlsx 库；dataset/gt 按显式路径）
- Test: 改 `tests/test_eval_*.py`、`test_api_eval*.py`；新增 xlsx 路径用例

**Interfaces:**
- Consumes: Task 3 `library_from_xlsx`、Task 5 `load_dataset_content`。
- Produces: 评测起跑输入 = 三路径（标签库 xlsx 必填、gt 文件路径必填、dataset_root 可空回落进程 override/settings）；评测链路自本任务起零 DB（grep 守卫进 Task 14 lint）。
- 既有 `dataset`（gt id）字段保留兼容：`gt_path` 缺省时按 `root/gt/{dataset}.csv` 推导。

- [ ] **Step 1: 写失败测试**（起跑请求带 `library_xlsx_path=data/MovieTags/movietags-qr1.xlsx`、`gt_path=.../qr1-scores.csv`；库不读 DB：造一个空 DB（`empty_library` 标记）起跑仍成功；坏路径 422/404）
- [ ] **Step 2: 确认失败**
- [ ] **Step 3: 装配切换**（`try_load_library` 全部调用点从评测链路移除；`_CACHE` 不再被评测触发）
- [ ] **Step 4: 全量回归 + Commit**（`refactor(eval): 评测三路径输入并彻底去 DB`）

### Task 11: 认证 config 化

**Files:**
- Create: `src/tagplatform/services/auth/users.py`
- Modify: `src/tagplatform/services/auth/service.py`（登录校验改配置用户；`create_user/get_user_by_username/bootstrap_admin` 删 DB 版）、`api/depends.py`、`api/__init__.py`（删 bootstrap_admin 引导）、`settings.py`（增 `users_file: str = ""`）
- Delete: `api/routers/users.py`
- Test: 改 `tests/test_auth_api.py`、`test_auth_password.py`；删 users 相关用例

**Interfaces:**
- Produces: `load_users(settings) -> list[AuthUser]`（`AuthUser: username, password_hash, role`）：`users_file` 非空读 yaml（字段 username/password_hash/role）；为空时回落单管理员 `admin` + 密码取 `TAGPLT_ADMIN_PASSWORD`（默认 admin123）——conftest 登录流程零改动。
- 前端登录页不动（API 契约不变）；用户管理页在 Task 12 删。

- [ ] **Step 1: 写失败测试**（yaml 多用户登录/角色断言；默认回落 admin；错误口令 401）
- [ ] **Step 2: 确认失败 → 实现 → 通过**
- [ ] **Step 3: 全量回归 + Commit**（`refactor(auth): 账号配置文件化`）

### Task 12: 前端——内容打标页与数据集浏览页

**Files:**
- Create: `frontend/src/api/generationRuns.ts`、`frontend/src/api/dataset.ts`
- Modify: `frontend/src/pages/generation/GenerationTasks.tsx`（改 run 列表：`GET /generation/runs` 轮询 meta；详情读 `/results`）、`frontend/src/components/TaskTagResults.tsx`（删"审核状态"列与 `REVIEW_STATUS_LABELS/COLORS` 引用）、`frontend/src/pages/content-management/`（重做为数据集浏览：root 输入 + 资产列表 + content.json 详情）、`frontend/src/App.tsx` 路由与 `Layout.tsx` 菜单；用户管理 UI 以 `grep -rn "api/users" frontend/src` 定位后删除（`api/users.ts` 一并删）
- Test: `frontend/src/api/generationRuns.test.ts`、`dataset.test.ts`（vitest）

**Interfaces:**
- Consumes: Task 7/8 的 API 契约（响应模型见彼任务 Interfaces）。
- Produces: `listRuns()`、`getRun(runId)`、`getRunResults(runId)`、`setDatasetRoot(root)`、`listAssets()`、`getAsset(assetId)` 等前端 API 函数；组件层沿用评测页的轮询/进度展示模式。

- [ ] **Step 1: 写 API 模块失败测试**（vitest mock fetch 断言 URL/方法/响应映射；results 类型不含 review 字段）
- [ ] **Step 2: 实现 API 模块 → 测试绿**
- [ ] **Step 3: 改造两页组件**（打标页：任务表→run 表（状态列来自 meta.status：running/succeeded/failed），详情表删审核列；内容管理页：上传/建资产 UI 全删，改 root 设定 + 目录列表 + 详情面板）
- [ ] **Step 4: 构建验证**（`cd frontend && npm run build && npm run test`）
- [ ] **Step 5: Commit**（`refactor(web): 内容打标与内容管理切磁盘数据源`）

### Task 13: 前端——评测三页三路径输入

**Files:**
- Modify: `frontend/src/api/eval.ts`、`evalOpen.ts`、`evalWebsearch.ts`（起跑参数增 library_xlsx_path/gt_path/dataset_root）、对应 `pages/closed-eval|open-eval|websearch-eval` 起跑表单（三个路径输入 + 文件存在性错误展示）
- Test: 改对应 `*.test.ts`

- [ ] **Step 1: 改 API 测试**（请求体含三路径字段）
- [ ] **Step 2: 实现表单与 API → vitest 绿 + `npm run build`**
- [ ] **Step 3: Commit**（`feat(web): 评测起跑三路径输入`）

### Task 14: 收口——删表迁移、分层 lint 与全量清扫

**Files:**
- Modify: `src/tagplatform/capabilities/storage/models.py`（删 7 个 ORM 类；`pre_asset_tag.task_id` 列删除）、`alembic/versions/0024_*.py`（drop 7 表 + drop task_id 列）、`orchestration/review.py`/`api/routers/metrics.py`/`services/tags/reset.py`（去 task_id/quality evaluation 残余引用）、`reembed.py` 检查（库表未动应零改动）、`README.md`、`deploy/deploy.md`（env 表：DATABASE_URL/output_root/users_file；旧 eval root 一次性 mv 说明）
- Delete: `services/content/ingest.py` 残余、其余 `__pycache__` 外死代码
- Test: `tests/test_layering.py`（新写 lint）、改 `test_migrations.py`（`EXPECTED_HEAD_TABLES` = 4 张）

**Interfaces:**
- Produces: `tests/test_layering.py`——遍历 `services/generation|services/eval|services/runs|services/content/dataset.py|services/tags/library_xlsx.py`（排除 `services/generation/repository.py`、`services/tags/repository.py`、`services/generation/review/repository.py`）源文件，断言无 `sqlalchemy`/`capabilities.storage` import；另断言 `api/routers/generation.py` 响应模型源码无 `review` 字段。

- [ ] **Step 1: 写 lint 失败测试**（现网应已满足——如有违例先修）
- [ ] **Step 2: models 删 7 表 + task_id 列；0024 迁移**（`test_migrations` 期望 4 表；升级链 0001→0024 fresh sqlite 跑通）
- [ ] **Step 3: 残余引用清扫**（`grep -rn "tag_generation_task\|media_asset\|tag_import_task\|tag_change_log\|user_account\|asset_build_task\|tag_quality_evaluation" src/` 清零，models/migrations 除外）
- [ ] **Step 4: 全量回归**（`python -m pytest -x -q` 全绿；`cd frontend && npm run test && npm run build`）
- [ ] **Step 5: 文档 + Commit**（`refactor(storage): 四表收口与分层红线固化`）
