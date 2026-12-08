# GaussVector 双后端接入设计：开发态 SQLite / 线上 Gauss（intelligent-tag-platform）

## 意图与动机

平台 12-08 数据层重构后为"4 表 + 引擎工厂"架构，`register_backend("postgresql", ...)`
是预留挂点（重构设计已拍板 #12：本期不做 pg）。现用户决定真正启用：**同一套代码双后端
并存——开发态跑 SQLite，线上环境跑 GaussVector（ragdb @ 9.15.111.154:27103/27104）**，
切换只靠环境变量，不改业务代码。

同时用户裁定**旧割接脚本退役 + 迁移链清零重启**：删除 0001–0024 全部历史迁移与旧
数据割接脚本，schema 的唯一真相源收敛到 `models.py` 的 metadata；重建的初始化脚本
（单条基线迁移）作为**新基线**，后续 schema 变化在基线上叠加增量迁移。两库数据搬家
一律 **drop + Excel 重导**（同步导入端点现成），不做 ETL 工具。SQLite 开发库可随时
删库重建。

连通性已验证（2026-12-08 冒烟全绿）：TCP 主备双通道、cp39 驱动 py3.11 可用、认证
0.03s、CRUD / FloatVector(1024) KNN / SQLAlchemy 路径全 PASS。ragdb 上 12-07 部署的
旧 `tagplatform` schema（4 表，数据滞后于本地 SQLite）经用户确认 **drop 重建**。

移植蓝本：`feat/v3-gauss` @e001136 的四件套（creator 注入 + 版本 shim +
search_path 隔离 + client_encoding=UTF8）曾实跑 236 标签入库，不在 main 血统，按
函数级摘取移植。

## 目标

- `TAGPLT_DATABASE_URL` 配置即切：线上 `postgresql+psycopg2://…`，开发态留空回落
  `sqlite:///data/tagplatform-v3.db`（现机制，零新增开关）。
- **迁移链清零重启**：新链 = 单条基线迁移（按 models 生成，方言双写）；初始化 =
  `alembic upgrade head`（天然幂等）。未来 schema 变化 = 叠加新迁移文件。
- **迁移两库可移植**：增量迁移不得含 SQLite 专属 SQL（PRAGMA / `substr`·`instr` /
  先删父表重建等），Gauss 彩排测试做门禁。
- 两库数据搬家 = drop schema/删库 → upgrade → Excel 重导（Web 同步导入端点）。
- Gauss 切换 runbook：drop 旧 schema → upgrade → Excel 重导 → 激活 `.env` → 带
  `LD_LIBRARY_PATH` 重启本机 uvicorn。

## 非目标 / 反目标

- **不做向量能力**：embedding 保持 BLOB/BYTEA，不引入 FloatVector / gsdiskann /
  `<+>`。任务核心"零 storage import"与评测"零 DB"红线一寸不动。
- **不做 ETL 工具**：不做 SQLite↔Gauss 数据搬运；数据再生 = Excel 重导。当前本地
  SQLite 的 10 条 pending 预挂行（测试遗留）随之弃（用户接受）。
- 不做 docker 镜像烘焙（本机直跑形态，用户确认）；不做双库同步（两库各自独立演进）。
- 不改 4 表 schema、不改仓储接口与调用方（`api/__init__.py:186`
  `create_engine_from_url(settings.database_engine_url)` 调用点不变）。
- 应用启动仍不建表：upgrade 是显式运维动作，不挂在 app startup 里。

## 约束

- ragdb 是共享多租户实例（lvu / movie_agent 等 12+ schema 同库）→ 平台数据必须
  收敛在自有 schema（`TAGPLT_DB_SCHEMA`，代码默认 `tagplatform`）内。
- ragdb 服务端编码 **SQL_ASCII**：creator 必须带 `client_encoding="UTF8"`，否则中文
  写入即 UnicodeEncodeError（12-07 实测，feat/v3-gauss e9d7b7f 修复）。
- Gauss wire 层认证为专有 SASL：只能用官方驱动（`/workspace/gaussvector/driver-py39/`），
  连 Gauss 的进程需 `LD_LIBRARY_PATH` 指其 lib 目录；PyPI psycopg2-binary 物理不可用。
- Gauss `server_version` 报 9.2.4（openGauss 血统）：SQLAlchemy pg 方言按 PG 9.2 取
  特性集，版本 shim 必须在引擎创建前注册；Gauss 9.2 不支持 `CREATE SCHEMA IF NOT
  EXISTS`（env.py gauss 分支先查 pg_namespace 再建）。
- 密码含 `@`：URL 密码段转义易错 → `TAGPLT_DATABASE_PASSWORD` 整串覆盖（`.env`
  注释块已按此备好）。
- 沿用仓库既有部署习惯：alembic 工具保留（alembic.ini / env.py），只清零历史链。

## 已拍板的决定（用户）

1. 双后端并存：开发态 SQLite，线上 Gauss，env 切换。
2. ragdb 旧 `tagplatform` schema **drop 重建**（破坏性动作已确认）。
3. 线上 = 本机 uvicorn（8102 端口形态）切换测试，不走 docker 通道。
4. 接入实现从 `feat/v3-gauss` 四件套移植。
5. 范围只 4 张关系表；生成/评测 run 维持磁盘正典。
6. 旧割接脚本全部退役，统一为单条基线；后续增量迁移在基线上叠加。
7. **两库数据搬家一律 drop + Excel 重导**（含本次切换；Gauss 侧亦然），不做 ETL。
8. SQLite 开发库后续直接删库重建（数据 Excel 重灌）。

## 我的默认决定（实施前请过目）

- **基线机制 = alembic 链清零重启**：新链单条基线迁移（如 `v4_0001_baseline`），
  `down_revision=None`；alembic 工具/ini/env.py 保留，旧 24 条与 `test_migrations.py`
  删除。理由：版本表、幂等 upgrade、offline SQL 均现成，Gauss 有 `alembic_version`
  溯源；自研脚本目录 = 重造版本管理轮子。
- **基线迁移按 models 生成**（autogenerate 或手工对齐 models），partial 唯一索引
  天然带 `sqlite_where` + `postgresql_where` 双写（models 已双写，旧链没双写的债
  随链清零一并消灭）。基线与 models 的一致性由"conftest create_all = 迁移终态"
  的既有 parity 口径 + 彩排断言共同守护。
- **`db_schema` 代码默认 `"tagplatform"`**：builder 审查指出"字段默认空串 →
  search_path 落 public"在共享库上是坑；给默认值后只配 URL 也不会误落 public。
- **gauss 钩子内取 Settings**：hook 签名只有 url，`database_password` / `db_schema`
  由钩子内部经 `get_settings()` 读取。Settings 新增两字段：
  `database_password: str = Field(default="", repr=False)`、`db_schema: str =
  "tagplatform"`。
- **URL 查询串参数直接抛 ValueError**（如 sslmode）——不静默丢弃配置。
- **连接参数**：多 host 逗号串 + `target_session_attrs="primary"` 自动选主
  （27103/27104 反代双通道）、`connect_timeout=10`、`pool_pre_ping=True`（反代长闲
  断连兜底）、`options="-c search_path={schema}"`。
- **psycopg2 只准在 gauss 钩子与 env.py 的 gauss 分支内惰性导入**：开发态/测试进程无驱动
  与 LD_LIBRARY_PATH 时不得在 import 期炸。
- **env.py 方言化**：`PRAGMA foreign_keys=OFF` 仅 sqlite 方言执行（现无条件执行，
  Gauss 上语法报错）；gauss 连接先 `_ensure_schema`（查 pg_namespace 无则 CREATE
  SCHEMA——alembic_version 表先于任何迁移按 search_path 落库，schema 不在场冷启动
  即失败）。两者从 `feat/v3-gauss` env.py 移植。
- **conftest 无条件清空三变量**：`os.environ["TAGPLT_DATABASE_URL"] = ""`（及
  PASSWORD / DB_SCHEMA）——同时压掉 `.env` 激活与运维 shell 残留两类毒化向量
  （pydantic 进程 env 强于 `.env`，setdefault 挡不住 shell 毒化）。Gauss 彩排
  走专用变量 TAGPLT_GAUSS_REHEARSAL_URL/_PASSWORD，测试体内注入（conftest 不碰）。
- **`test_engines.py` 更新**：现断言"未注册 postgresql 抛 ValueError"的用例改写为
  注册后行为。
- **清扫范围**：alembic/versions 旧 24 条 + `tests/test_migrations.py`（655 行）+
  `scripts/backfill_asset_tags.py`（核实为旧 schema 遗物、零引用，删除）；
  **`scripts/migrate_closed_reports.py` 经核实保留**（磁盘侧报告格式一次性迁移
  工具，非旧 schema 遗物——带活测试与 docs/eval.md 产品文档引用，退役属另行
  决策）+ 全仓 alembic 历史链注释与 deploy/
  README/docs 引用改口径。`tests/test_smoke_fresh_db.py` 只改注释口径。
- **未来迁移的移植纪律**：双方言、无 SQLite 专属函数；downgrade 照仓库惯例继续写
  （Gauss 线上降级场景少，但不禁止）。

## 目标架构

```python
# capabilities/storage/engines.py —— 新增 gauss 钩子（移植映射；注册键必须为
# postgresql——SQLAlchemy 后端名口径，URL 方言决定，不可叫 gauss）
_gauss_connect_kwargs(url, password, schema) -> dict     # 纯函数：URL→creator 参数
                                                          # （拒绝查询串；多 host 解析）
_register_gauss_version_shim()                           # 幂等：PGDialect._get_server
                                                          # _version_info 读 show server
                                                          # _version
def _create_gauss_engine(url: str) -> Engine:            # 钩子：惰性 import psycopg2，
    s = get_settings()                                   # creator=psycopg2.connect(**kw)
    ...                                                  # + pool_pre_ping + shim
register_backend("postgresql", _create_gauss_engine)     # postgresql+psycopg / +psycopg2
                                                          # 同键（backend 名口径）

# alembic/env.py —— 方言化两处（自 feat/v3-gauss 移植）
# ① PRAGMA foreign_keys=OFF 仅 sqlite
# ② _ensure_schema：gauss 先查 pg_namespace 无则 CREATE SCHEMA

# alembic/versions/v4_0001_baseline.py —— 新链唯一起点
# create_table × 4 + 索引/约束（对齐 models，partial 索引双方言）
# 初始化 = alembic upgrade head（幂等）；未来变更 = v4_0002、v4_0003…叠加
```

数据流不变：api → orchestration → repositories → engines 工厂。任务核心 / 评测 /
run 磁盘协议零改动。

## 工作项分解

| # | 项 | 内容 |
|---|---|---|
| W1 | 引擎接入 | engines.py gauss 钩子 + Settings 两字段 + conftest 三变量屏蔽 + test_engines 更新 |
| W2 | 迁移链清零 | 单条基线迁移（对齐 models 双方言）+ env.py 方言化（PRAGMA 门控 + schema 冷启动） |
| W3 | 旧链清扫 | 删 0001–0024 + test_migrations + 过时数据脚本（先核实）+ 注释/文档/依赖口径收口 |
| W4 | Gauss 彩排测试 | env 门控：rehearsal schema 上 `upgrade head` → 断言 4 表 + partial 索引存在 → drop 清场；永不进默认 CI |
| W5 | 切换 runbook | drop schema → upgrade → Excel 重导（Web 端点）→ `.env` 激活 → 带 LD_LIBRARY_PATH 重启 8102；含验证清单（236 标签中文往返、审核流冒烟） |

## 测试策略

- 默认套件：全 SQLite（含三变量屏蔽），现有用例语义零变化；test_migrations 删除后，
  其"链终态 = 4 表"守恒职责由基线迁移单测（sqlite 临时库 upgrade → inspector 断言
  表/索引）与 conftest create_all parity 接棒。
- 新增单元测试不连库：`_psycopg_connect_kwargs` 解析（多 host、密码覆盖、查询串
  拒绝、schema 缺省）、shim 幂等、factory 分发到 pg 钩子、基线迁移 sqlite 重放。
- Gauss 彩排（W4）：上线前在本机显式跑一次作为 W5 前置门禁。

## 风险

| 风险 | 处置 |
|---|---|
| 基线 DDL 在 Gauss 上的未知不兼容（9.2 血统特性集窄） | W4 彩排测试兜底；上线顺序=先彩排后切换 |
| 未来迁移破坏两库移植性（引入 SQLite 专属 SQL） | 彩排门禁 + dev upgrade 双库路径；评审清单固化"双方言"纪律 |
| 基线与 models 漂移 | 基线单测（upgrade → inspector 对比 models）+ conftest create_all parity |
| Excel 重导丢审核态/别名回写 | 用户已接受（数据可再生口径）；别名随下次生成 run 回写 |
| SQL_ASCII 中文乱码 | creator `client_encoding="UTF8"`（已验证修复） |
| 共享实例误碰他人 schema | 只操作自有 schema；彩排用独立 rehearsal schema；`db_schema` 默认 tagplatform |
| 反代通道长闲断连 | `pool_pre_ping` + `connect_timeout` |
| 开发态误连 Gauss（.env 激活后跑测试） | conftest 三变量屏蔽（env 优先于 .env） |

## 留给计划阶段（builder）

- 基线迁移的生成方式（autogenerate vs 手工）与文件命名（v4_0001 前缀口径）。
- `_create_gauss_engine` 内 psycopg2 ImportError 的报错文案与测试替身方式。
- 基线单测与彩排测试的具体断言集（索引名/列集合粒度）。
- 彩排测试的环境变量命名与 schema 清场方式（DROP SCHEMA CASCADE）。
- 过时脚本删除清单逐个核实（backfill_asset_tags / migrate_closed_reports）。
- runbook 文件落位与 `.env` 切换的行级 diff（注释块已备好，取消注释即激活）。
- README / deploy 文档中 alembic 段落改写点。
