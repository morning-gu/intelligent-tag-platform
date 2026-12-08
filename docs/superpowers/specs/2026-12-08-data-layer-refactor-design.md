# 数据层重构设计：四表精简、任务核心去 DB 化、统一磁盘输出（intelligent-tag-platform）

## 意图与动机

数据层现状的三个问题：

1. **表过多且职责交错**：11 张表里，`media_asset`、`tag_generation_task`、`tag_import_task`、`tag_change_log`、`user_account`、`asset_build_task`、`tag_quality_evaluation` 七张承载了与"标签"正交的职责（媒体管理、任务状态机、导入任务、审计、认证），维护成本高。
2. **任务核心与 DB 缠绕**：生成任务的核心计算（装配 spec → producer → 过滤 → 置信度）已基本不碰 DB（producer 收 session 但不用，评测侧传 `None` 跑通），但 `execute.py` 的状态机 commit、资产读取、`persist_tags`、别名回写与计算步骤交错在同一函数；`TagProducer` 协议把 session 焊死在签名上。核心的"无 DB"只靠约定，不靠结构。
3. **磁盘输出无统一规范**：`data/` 下隐式分区（media/audit/eval 与 DB 文件同级），三个评测 root 各自独立配置，生成结果只有 DB 副本没有磁盘正典；前端内容打标页只能查 DB 且携带审核状态，与"生成结果"和"审核状态"两个正交概念搅在一起。

本次重构目标形态：**DB 只管标签库与审核态，磁盘管任务输入与生成结果正典，任务核心是纯函数，存储可换方言**。

## 目标

- 表精简到 4 张：`tag_catalog`、`tag_define`、`pre_asset_tag`、`asset_tag`。
- 多数据库可扩展：引擎工厂按 URL 分方言（sqlite 现役；pg 仅预留挂点，本期不做端到端接入），方言差异收敛在 storage 层。
- 生成任务核心代码零 DB 依赖：参数进（spec）、参数出（results），输出先落磁盘、再自动入库 `pre_asset_tag`。
- 内容打标页结果只查磁盘、不体现审核状态；审核中心只查 DB。
- 评测任务完全去 DB：输入为三个磁盘路径（标签库 xlsx、数据集目录、真值文件），xlsx 直接解析为中间标签库。
- 全系统任务输出统一落 `data/outputs/` 下，共用 run 目录协议。
- 架构落点：仓储模式 + 引擎工厂 + 纯函数任务核心（用户选定方案 A）。

## 非目标 / 反目标

**非目标：**
- 不做 DB→磁盘的反向同步：磁盘是"生成态"正典（写完不再变），DB 是"审核态"正典（审核动作只改 DB），单向流动。
- 不接入 pg 实例：引擎工厂预留方言分支 + partial 索引 dialect_kwargs 双写即为"可扩展接口"；psycopg 依赖、pg CI、pg 部署均留待真正接入时（用户确认）。
- 不为被删功能找替代存储：媒体上传、建资产、导入任务轮询、变更审计直接删除。
- 不迁移存量数据：删表即弃数据（用户明示"删减"）。
- 不做输出索引文件（index/manifest）：任务列表扫目录读 meta.json，避免双写不一致。
- 不做前端视觉改版：新页面沿用现有 antd 风格与默认主色。

**反目标（结构性红线）：**
- 任务核心（生成/评测的计算模块）出现任何 `import` storage/ORM 或 session 形参。
- 评测链路出现任何 DB session。
- 内容打标页 API 响应出现审核状态字段。

## 约束

- 沿用 alembic 迁移链（新加一条 drop+alter 迁移，不重置历史）。
- 评测 run 目录内部协议（文件名、写序、读侧 raw→live 回落）保持不变，只挪根目录。
- 部署用 env 配置（`TAGPLT_*` 前缀，见 `deploy/tagplatform.service`），路径类配置项变更需同步 deploy 文档。
- 输入数据集格式固定为 `data/MovieTags` 形态：标签库 `movietags-qr1.xlsx`、数据集 `data/<tt>/content.json`、真值 `gt/*.csv`。
- xlsx 解析复用 `services/tags/governance/excel.py`（`parse_tag_excel`，支持与 `docs/movietags-template.xlsx` 同构的双 sheet 模板）。

## 备选方案（已讨论，用户选定）

**数据层架构**：
- A（选定）：仓储模式 + 引擎工厂 + 纯函数任务核心。接口归服务层定义，SQLAlchemy 实现归 storage 层（DIP）；核心计算 `produce(spec) -> results` 无 session。
- B（否决）：薄缝修补，不引入仓储。改动小，但"无 DB 保证"仍靠约定。
- C（否决）：完全六边形。对现有 services/orchestration 分层属过度工程。

**磁盘路径规范**：
- 1（选定）：统一输出根 `data/outputs/`，四域共用 run 目录协议。
- 2（否决）：各域独立根不变，只统一内部协议。"统一路径规范"名存实亡。

## 已拍板的决定（用户）

1. 表精简到 4 张核心表，其余 7 张删除。
2. 多数据库支持——后经确认：本期只做可扩展引擎接口（sqlite 现役，pg 预留挂点），不做 pg 功能。
3. 生成任务核心纯函数化；输出先落磁盘再入库；**入库由 runner 自动执行**（落盘终态后紧接着导入 `pre_asset_tag`，pending 态）。
4. 内容打标页只查磁盘、无审核状态；审核中心只查 DB。
5. 评测任务零 DB；输入为磁盘路径三元组（标签库 xlsx / 数据集 / 真值）。
6. 输入数据集以 `data/MovieTags` 为格式基准。
7. 输出统一根 `data/outputs/`（方案 1）。
8. 架构采用方案 A（仓储 + 工厂 + 纯核心）。
9. 生成任务标签库来源：**DB 正式库快照**（评测用 xlsx 临时库，二者职责分离）。
10. 内容管理页不再有上传/建资产，不操作 DB，直接指定数据集目录加载。
11. `services/content/` 删功能留助手：纯函数助手（`content_io.load_content`、`movie_import.resolve_scene_frames`、`assets/builder.pick_keyframes`）收进瘦身 content 读取包，核心可 import；带 Session 的 `ingest.record_tag_definition` 迁入仓储实现层（审核中心"新词合入"经 `TagLibraryRepository` 落库）。
12. pg 不做端到端：多数据库 = 可扩展引擎接口，sqlite 现役。
13. 0023 清空 `pre_asset_tag`/`asset_tag` 存量行（`tag_catalog`/`tag_define` 数据保留）。

## 我的默认决定（实施前请过目）

- **认证**：删 `user_account` 表后，账号改配置文件（`TAGPLT_USERS` env 或 `users.yaml`：username/password_hash/role），登录/会话机制不变；用户管理页与 `/api/v1/users` 删除。
- **`pre_asset_tag` 结构调整**：`asset_id` 去 FK 改普通 Text；`task_id` 改名 `run_id`（普通 Text，存 run 目录名）；新增 `asset_name` 列（入库时从 content.json 冗余，审核中心不再 join `media_asset`）。`asset_tag` 的 `asset_id` 同样去 FK。
- **partial 唯一索引**：`ux_pre_tag_catalog`/`ux_pre_tag_candidate` 改为 `sqlite_where` + `postgresql_where` 双写（SQLAlchemy 原生支持）。
- **open 来源自动通过语义保留**：现 `AUTO_APPROVE_ORIGINS=("open",)` 在导入步骤继续生效（open 命中库内标签自动 approved 并挂 `asset_tag`）。
- **别名回写移位**：现 `record_alias`（写 `tag_define.aliases`）移到自动入库步骤；`tag_change_log` 删除后无审计行。
- **Excel 导入同步化**：上传 xlsx → `parse_tag_excel` → 校验 → 同步直写 `tag_catalog`/`tag_define`，无任务表、无轮询；导入结果一次性返回。
- **迁移**：新增单条迁移（0023）：drop 7 张表、alter 4 张核心表、**清空 `pre_asset_tag`/`asset_tag` 存量行**（用户确认）；`test_migrations` 的 `EXPECTED_HEAD_TABLES` 更新为 4 张。
- **存量评测输出**：部署侧一次性 `mv data/eval/* data/outputs/eval/`（改 env 即可），代码不做双根兼容。
- **数据集浏览页不展示挂载标签**：只展示 content.json 内容；正式挂载标签只在审核中心看。
- **视频流端点删除**：`/assets/{id}/video` 与 `media_root` 上传链路随 `media_asset` 删除（MovieTags 数据集无视频文件）。
- **生成任务列表**：扫 `outputs/generation/*/meta.json`（同评测 run 列表做法）。
- **DB 配置**：新增 `TAGPLT_DATABASE_URL`（`sqlite:///…` 或 `postgresql+psycopg://…`），旧的 `TAGPLT_DATABASE_PATH` 兼容映射为 sqlite URL。

## 目标架构

### 分层总览

```
api/routers            （HTTP 层：参数校验、鉴权）
orchestration/          （编排层：装配 spec、驱动核心、落盘、触发入库；唯一允许同时碰 DB 和磁盘的层）
services/
  generation|eval/…     （任务核心：纯计算，spec in → results out，零 storage import）
  <各域>/repository.py   （仓储接口定义；高层拥有接口）
capabilities/storage/   （实现层：models.py 4 表、engines.py 工厂、repositories/ SQLAlchemy 实现）
```

依赖方向：api → orchestration → (services 核心 + storage 实现)；storage 实现依赖 services 定义的接口（DIP）。**任务核心不 import storage** 由结构保证：核心模块目录不允许出现 sqlalchemy import（可加 lint 检查）。

### 生成任务新闭环

```
POST /api/v1/generation/runs
  body: { dataset_root, assets: all|["tt…"], mode: closed|open|websearch, policy… }
→ orchestration:
    1. 建 run 目录 data/outputs/generation/run-YYYYMMDD-HHMMSS-xxxx/，写 meta.json(status=running)
    2. 后台线程（TaskExecutor 保留，但不再有 DB 任务行）：
       a. 装配：TagLibraryRepository.load_snapshot() → TagLibrary
                DatasetReader(dataset_root) → list[AssetContent]（读 data/<tt>/content.json）
                build_spec(mode, library, contents, policy) → GenerationSpec
       b. 核心：produce(spec, llm, embedder) → list[AssetTagResult]（纯计算）
       c. 落盘：progress.jsonl 逐资产追加 + llm_raw/<tt>.json + 终态 results.json + meta.json(终态)
       d. 入库：GenerationImportRepository.import_run(run_dir)
                — 读 results.json，删同 asset×origin 的 pending 旧行，
                  插 pre_asset_tag（pending；open 命中库内标签自动 approved + 挂 asset_tag），
                  别名回写 tag_define.aliases，asset_name 冗余自 content.json
→ 前端：
    GET /generation/runs            扫描 meta.json 列表
    GET /generation/runs/{id}/results   透传 results.json（无任何审核字段）
    GET /generation/runs/{id}/files/{name}  白名单产物下载（复用评测守卫）
    进度轮询：GET /generation/runs/{id}（meta + progress.jsonl 尾部）
```

核心契约：

```python
class GenerationSpec:   # 输入参数
    mode: str
    library: TagLibrary          # DB 快照（编排层装配）
    contents: list[AssetContent] # 磁盘 content.json 解析结果
    policy: …
class AssetTagResult:   # 输出（与磁盘 results.json、DB 导入行一一对应）
    asset_id, asset_name, target_type, target_id, origin,
    tag_id | candidate_name, candidate_dir_id, candidate_description,
    candidate_alias, relevance_score, confidence, evidence, provenance
# TagProducer 协议签名删去 session 形参：produce(spec, llm, embedder)
```

### 评测任务新闭环

```
POST /api/v1/eval/{closed|open|websearch}/runs
  body: { library_xlsx_path, dataset_root, gt_path, movies, concurrency, policy… }
→ 装配：parse_tag_excel(xlsx bytes) → TagRow[] → 桥接为 TagLibrary（新桥接函数）
        DatasetReader(dataset_root) → contents
        gt 文件按显式路径解析（不再由 root/gt/{id}.csv 推导；保留扫描式发现作为列表便利）
→ 核心：produce(spec, llm, embedder)（与生成共用同一核心，仅 spec.library 来源不同）
→ 落盘：data/outputs/eval/<mode>/<run_id>/（协议不变）
→ 零 DB。
```

评测现有起跑读库（`load_assembly_context` → `library_from_session`）改为 xlsx 桥接；`orchestration/eval.py` 的 `_library_tag_ids` overlap 计算改用内存 TagLibrary。

### 仓储接口（服务层定义，storage 层实现）

```python
class TagLibraryRepository:        # services/tags/repository.py
    def load_snapshot() -> TagLibrary                # 全量 tag_catalog+tag_define，内容指纹缓存（沿现 _CACHE 机制）
    def import_from_rows(rows: list[TagRow]) -> ImportSummary   # Excel 同步导入
class ReviewRepository:            # services/generation/review/repository.py
    def queue(filters) -> list[ReviewItem]           # pre_asset_tag join tag_define/tag_catalog
    def apply(item_id, action, reviewer, comment)    # approve → 复制挂 asset_tag
class GenerationImportRepository:  # services/generation/repository.py
    def import_run(run_dir: Path) -> ImportStats     # 磁盘 results.json → pre_asset_tag + 别名回写
```

### 引擎工厂与方言

```python
# capabilities/storage/engines.py
def create_engine_for(url: str) -> Engine:
    # sqlite:/// → 事件监听挂 PRAGMA WAL / foreign_keys（现 storage/__init__.py 行为迁移）
    # postgresql+psycopg:// → 无 PRAGMA（分支预留；驱动依赖留待真正接入 pg 时再引入）
# settings: TAGPLT_DATABASE_URL（新）；TAGPLT_DATABASE_PATH（旧，映射 sqlite:///{path}）
# 迁移 DDL：partial index 用 dialect_kwargs 双写；alembic env 从 settings 取 URL
```

## 磁盘输出路径规范

```
data/outputs/
├── generation/<run_id>/
│   ├── meta.json          # 状态机唯一真相：status(running|succeeded|failed)、mode、params、
│   │                      #   dataset_root、library 来源、assets、counts、started/finished_at、模型与 prompt 版本
│   ├── progress.jsonl     # 每资产一行（增量）
│   ├── llm_raw/<tt>.json  # 原始模型输出
│   ├── results.json       # 正典结果（终态原子写入）
│   ├── audit/             # open: mtg 审计 JSON（现 data/audit/mtg/{task}.json 迁入，按 tt 分文件）
│   │                      # closed: 置信度报告（现 data/audit/confidence 迁入）
│   └── report.json        # 汇总统计（评测式）
├── eval/closed/<run_id>/  # 原 data/eval/closed 整体迁移，内部协议不变
├── eval/open/<run_id>/
└── eval/websearch/<run_id>/
```

- `run_id = run-YYYYMMDD-HHMMSS-xxxx`（四域统一）。
- 写序沿用评测协议：起跑 meta.json(running) → 增量 progress.jsonl → 终态先 results.json 再 meta.json(终态)。
- 读侧统一走守卫（run 目录白名单 + 文件名白名单，复用 `orchestration/eval.py` 的目录守卫）。
- settings 收敛：新增 `output_root="data/outputs"`，删除 `eval_output_root`/`open_eval_output_root`/`websearch_eval_output_root`/`mtg_report_dir`/`closed_confidence_report_dir` 五项（分别改为 `output_root` 下的推导路径）。
- **输入不进 outputs**：数据集根、标签库 xlsx 由用户指定（页面输入/请求参数）。

## 数据库最终结构（4 张表）

- `tag_catalog`：不变（dir_id PK、dir_type、parent_id 自引用、embedding）。
- `tag_define`：不变（tag_id PK、dir_id FK、status、aliases、embedding）。
- `pre_asset_tag`：字段调整——`asset_id` Text 无 FK；`task_id`→`run_id` Text 无 FK；新增 `asset_name` Text；其余（origin、review 三件套、candidate 族、评分证据、provenance）不变；两个 partial 唯一索引改方言双写。
- `asset_tag`：`asset_id` 去 FK，其余不变。

## 前端改造范围

| 页面 | 改造 |
|---|---|
| 内容管理页 `/assets` | 重做为**数据集浏览页**：设定数据集根 → 扫描 `data/<tt>/` 列表 + content.json 摘要 → 详情只展示 content.json。删除上传、建资产、媒体预览。 |
| 内容打标页 `/tasks` | 切换为 generation runs：列表（扫 meta.json）、进度轮询、run 详情结果表（磁盘透传）；删除"审核状态"列与相关标签映射；open 模式双 Tab 保留但数据源改磁盘。 |
| 审核中心 `/review` | 逻辑不变；标题来源从 join `media_asset` 改为 `pre_asset_tag.asset_name` 冗余列。 |
| 评测三页 | 起跑表单增加标签库 xlsx 路径、真值文件路径、数据集路径三输入（数据集 root 输入已存在，沿用）。 |
| 登录/用户管理 | 登录保留（config 用户）；用户管理页删除。 |

## 端点删除白名单

随表/功能删除：`/api/v1/media/*`（上传、build-tasks、view）、`/api/v1/assets/*`（列表、详情、tags、video）、`/api/v1/generation/tasks*`（DB 任务端点，被 `/generation/runs*` 取代）、`/api/v1/imports/*`（任务列表/撤销/导出；保留一个同步导入端点）、`/api/v1/users/*`。保留：`/api/v1/metrics`（审核运营指标，读 4 表）、`/api/v1/tags`、`/api/v1/auth/*`、评测全部端点（输入参数扩展）。

## 删除清单（模块级）

- services：`content/` 删功能留助手——删除 media、asset_build、reset、content_import 与 movie_import 的导入流程；保留纯函数助手 `content_io.load_content`、`movie_import.resolve_scene_frames`、`assets/builder.pick_keyframes` 收进瘦身的 content 读取包（核心可 import，lint 红线不含此处）；带 Session 的 `ingest.record_tag_definition` 迁入仓储实现层。另删 `tags/reset.py` 中 quality evaluation 清理段。
- orchestration：`media.py`（视频流）、`content.py` 的 DB 资产部分（保留目录浏览逻辑改供数据集浏览）、`imports.py` 任务编排（改同步）。
- tasks：`runner.py` 中 DB 任务行读写；`tag_import.py` 异步执行器（同步化后删除）。
- api/routers：`media.py`、`video.py`、`users.py`；`imports.py`、`content.py`、`generation.py` 重写。
- 前端：`pages/assets/` 上传相关组件、用户管理页、`TaskTagResults` 审核状态列。
- 保留 `reembed.py` 与 library embedding（`tag_catalog`/`tag_define` 两表及其 embedding 列未动）。

## 执行策略（建议分期）

1. **storage 层**：models 精简、engines.py 工厂、迁移 0023、三个仓储实现 + 接口。
2. **输出根统一**：settings 收敛、评测三服务 root 切换、守卫复用、deploy env 变更说明。
3. **生成任务改造**：TagProducer 协议去 session、execute 拆缝（装配/核心/落盘/入库四步）、run 目录协议、自动导入、新 API。
4. **前端三页**：数据集浏览页、内容打标页切磁盘、审核中心 asset_name、评测表单三路径。
5. **评测去 DB**：xlsx→TagLibrary 桥、显式路径输入、`_library_tag_ids` 改内存。
6. **认证 config 化 + 清扫**：users 配置、删除清单落地、测试重建。

## 测试策略

- conftest：`create_all` 建 4 表内存库；核心计算测试不再建 session fixture。
- 新增：xlsx→TagLibrary 桥接测试（用 `docs/movietags-template.xlsx` 与 `data/MovieTags/movietags-qr1.xlsx` 实例）、import_run 磁盘→DB 测试（含 open 自动通过与 dedup 语义）、engines 工厂方言测试、run 目录协议读写测试。
- 重写：原依赖 11 表的 API 测试按新端点与 4 表结构重建；`test_migrations` 期望表清单改 4 张。
- pg 兼容：仅静态保证——partial 索引 dialect_kwargs 双写、引擎工厂方言分支；不跑 pg 实例（用户确认本期不做 pg 功能）。

## 留给计划阶段（builder）

- 仓储方法的精确签名与缓存失效策略（指纹缓存沿现有机制，入库后失效点）。
- `meta.json` 的精确字段 schema 与 `results.json` 行 schema（对齐 `AssetTagResult`）。
- 前端组件级拆改清单（复用评测页的 run 列表/进度轮询组件的具体映射）。
- 迁移 0023 的 DDL 细节（方言双写在 alembic 中的写法）。
- 旧 eval 输出一次性迁移脚本（deploy 侧）。
- content.json 中取 `asset_name` 的具体字段与回退（目录名）。
- 生成任务失败/部分成功的 meta 终态与入库边界（失败不入库；部分成功是否入库已成功资产）。
