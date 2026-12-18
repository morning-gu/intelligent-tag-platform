# Gauss 生产切换 runbook

SQLite（开发态）→ GaussVector（生产主库）一次性割接操作手册。本册是
切换执行脚本：步骤 1–8 顺序执行，每步带验证命令与期望输出；`tests/
test_gauss_rehearsal.py`（第 1 步门禁）的 skipif 提示指向本文件。

配套口径：

- 当前[迁移链](../alembic/versions/)从 `v4_0001` 建立四张基础表，`v4_0002` 新增影片独立热梗表，`v4_0003` 新增参考片梗概向量表，`v4_0004` 为 `pre_asset_tag` 和 `asset_tag` 新增可空 `target_name` 快照列。
- **凭据零入库红线**：本册与仓库任何提交物都不含 Gauss 明文连接值
  （主机/账号/密码）。真实值只存在于部署机 `.env` 尾部的 Gauss 注释块
  （`.env` 已 gitignore）——执行时人工复制进命令的环境变量（第 1/2 步），
  或取消注释让应用自读（第 3 步起）；
- 命令一律在**部署检出根目录**执行：`Settings` 的 `env_file=".env"` 与
  `alembic.ini` 都按 cwd 解析；
- 驱动：psycopg2 走官方 Gauss cp39 驱动（兼容 py3.11），凡连 Gauss 的
  进程必须带 `LD_LIBRARY_PATH=/workspace/gaussvector/driver-py39/lib`
  （若目标机驱动另装他处，按实际路径替换——psycopg2 import 报动态库
  找不到即是此因）。

## 1. 前置门禁：彩排测试 PASS

真库彩排（`tests/test_gauss_rehearsal.py`）在一次性 `tagplatform_rehearsal`
schema 上检查 Alembic 冷启动、四张基础表是否存在、partial 唯一索引、
SQL_ASCII 中文往返，最后清场（断言失败也删 rehearsal schema，共享
库不留泄漏）。连接值从 `.env` 注释块人工逐行复制，经专用变量注入：

```bash
LD_LIBRARY_PATH=/workspace/gaussvector/driver-py39/lib \
TAGPLT_GAUSS_REHEARSAL=1 \
TAGPLT_GAUSS_REHEARSAL_URL='<连接串：.env 注释块 TAGPLT_DATABASE_URL 行原值>' \
TAGPLT_GAUSS_REHEARSAL_PASSWORD='<密码：.env 注释块 TAGPLT_DATABASE_PASSWORD 行原值>' \
PYTHONPATH=src .venv/bin/python -m pytest tests/test_gauss_rehearsal.py -v
```

期望输出：`1 passed`。未设 `TAGPLT_GAUSS_REHEARSAL` 时该测试 SKIP
（共享 Gauss 实例多租户，绝不进常规套件）——**SKIP 或 FAIL 均不得
进入第 2 步**。

## 2. drop 旧 schema（已授权）

用户已授权删除生产 `tagplatform` schema（与共享库其他租户 schema 互不
触碰；第 1 步的 `tagplatform_rehearsal` 已随彩排自清）。此时 `.env`
Gauss 三行尚未激活，连接值以环境变量注入（取 `.env` 注释块原值），
并复用应用同一引擎工厂（多 host 自动选主 + UTF8 client_encoding +
密码覆盖——与应用进程同一条连接路径）：

```bash
LD_LIBRARY_PATH=/workspace/gaussvector/driver-py39/lib PYTHONPATH=src \
TAGPLT_DATABASE_URL='<连接串：.env 注释块 TAGPLT_DATABASE_URL 行原值>' \
TAGPLT_DATABASE_PASSWORD='<密码：.env 注释块 TAGPLT_DATABASE_PASSWORD 行原值>' \
TAGPLT_DB_SCHEMA=tagplatform \
.venv/bin/python -c "
from sqlalchemy import text
from tagplatform.capabilities.storage import create_engine_from_url
from tagplatform.settings import get_settings
engine = create_engine_from_url(get_settings().database_engine_url)
with engine.begin() as c:
    c.exec_driver_sql('DROP SCHEMA IF EXISTS tagplatform CASCADE')
with engine.connect() as c:
    left = c.execute(text('select count(*) from pg_namespace where nspname = :s'),
                     {'s': get_settings().db_schema}).scalar()
engine.dispose()
print('pg_namespace 残留:', left)
"
```

期望输出：`pg_namespace 残留: 0`。

> Gauss 9.2 血统若拒绝 `DROP SCHEMA IF EXISTS` 语法，退回「先查
> pg_namespace 命中再 drop（不带 IF EXISTS）」口径——同
> `tests/test_gauss_rehearsal.py` 的清场实现。

## 3. 激活 .env Gauss 三行

编辑部署机 `.env`，把尾部 Gauss 注释块的以下三行**取消注释**（值保持
原样，勿复制进任何提交物）：

- `TAGPLT_DATABASE_URL`
- `TAGPLT_DATABASE_PASSWORD`
- `TAGPLT_DB_SCHEMA`

`TAGPLT_DATABASE_PATH` 行**留着不动**：URL 优先（`Settings.
database_engine_url` 在 `database_url` 非空时直取之，空才回落
`database_path` 的 sqlite）——这条优先级同时是第 8 步回退开关。

验证（只打印口径，不打印密值）：

```bash
PYTHONPATH=src .venv/bin/python -c "
from tagplatform.settings import get_settings
s = get_settings()
print('后端:', s.database_engine_url.split('://', 1)[0])
print('schema:', s.db_schema)
print('密码已配置:', bool(s.database_password))
"
```

期望输出：

```
后端: postgresql+psycopg2
schema: tagplatform
密码已配置: True
```

## 4. 迁移：alembic upgrade head

`alembic/env.py` 按方言分发，Gauss 分支先幂等补建 schema（Gauss 9.2 无
`CREATE SCHEMA IF NOT EXISTS`，先查 pg_namespace 再建）再执行迁移。

```bash
LD_LIBRARY_PATH=/workspace/gaussvector/driver-py39/lib \
PYTHONPATH=src .venv/bin/python -m alembic upgrade head
```

命令应正常退出。空库会从 `v4_0001` 依次执行至 `v4_0004`。

验证（版本号 + 表清单）：

```bash
LD_LIBRARY_PATH=/workspace/gaussvector/driver-py39/lib PYTHONPATH=src \
.venv/bin/python -c "
from sqlalchemy import text
from tagplatform.capabilities.storage import create_engine_from_url
from tagplatform.settings import get_settings
engine = create_engine_from_url(get_settings().database_engine_url)
with engine.connect() as c:
    ver = c.execute(text('select version_num from alembic_version')).scalar()
    tabs = sorted(r[0] for r in c.execute(text(
        'select tablename from pg_tables where schemaname = :s'),
        {'s': get_settings().db_schema}))
engine.dispose()
print('alembic_version:', ver)
print('tables:', tabs)
"
```

期望输出：

```
alembic_version: v4_0004
tables: ['alembic_version', 'asset_meme_tag', 'asset_summary_embedding', 'asset_tag', 'pre_asset_tag', 'tag_catalog', 'tag_define']
```

第 1 步的彩排只断言四张基础表存在。此处还需核对 `asset_meme_tag` 和 `asset_summary_embedding`，共六张业务表。

## 5. 启动

从部署检出根目录启动（`run_server.py` 在根目录；`Settings` 按 cwd 读
`.env`，Gauss 三行已激活；本阶段直起 uvicorn，不经 systemd/nginx）：

```bash
LD_LIBRARY_PATH=/workspace/gaussvector/driver-py39/lib \
.venv/bin/python -m uvicorn run_server:app --host 0.0.0.0 --port 8102
```

验证（另开终端）：

```bash
curl http://127.0.0.1:8102/health
```

期望输出：`{"status":"ok"}`，且启动日志无数据库连接报错（多 host 选主
后应连上 primary）。

## 6. Excel 重导（治理库）

割接口径是删库重建（第 2/4 步），治理库（目录 + 标签）经 Excel 重导
回填。浏览器打开 `http://<服务器IP>:8102/` → admin 登录（密码 =
`TAGPLT_ADMIN_PASSWORD`，默认 `admin123`）→「标签管理」页「导入批次」
tab → 上传 `data/MovieTags/movietags-qr1.xlsx`（后端 `POST
/api/v1/tags/import`，同步直写并返回批次号与结果摘要）。

> 上传源口径：文件经**操作员浏览机**的文件选择器选取，非服务器进程读盘。
> 服务器上 `data/MovieTags/movietags-qr1.xlsx` 为 root:root 0600：需先
> `sudo chmod a+r` 或 sudo/scp 拷到浏览机；或直接用逐字节相同的可读副本
> `docs/movietags-qr1.xlsx`（同源：16 目录 / 236 标签）。

验证：

```bash
LD_LIBRARY_PATH=/workspace/gaussvector/driver-py39/lib PYTHONPATH=src \
.venv/bin/python -c "
from sqlalchemy import text
from tagplatform.capabilities.storage import create_engine_from_url
from tagplatform.settings import get_settings
engine = create_engine_from_url(get_settings().database_engine_url)
with engine.connect() as c:
    dirs = c.execute(text('select count(*) from tag_catalog')).scalar()
    tags = c.execute(text('select count(*) from tag_define')).scalar()
    names = [r[0] for r in c.execute(text(
        'select dir_name from tag_catalog order by dir_id limit 5'))]
engine.dispose()
print('tag_catalog:', dirs)
print('tag_define:', tags)
print('目录名样例:', names)
"
```

期望输出：`tag_catalog: 16`、`tag_define: 236`，目录名样例为**正常
中文**（SQL_ASCII 服务端 + creator 强制 UTF8 client_encoding 的往返
红线——若出现乱码或 UnicodeEncodeError，停止切换，按第 8 步回退并
反馈）。

## 7. 冒烟

metrics 家族端点与标签列表都挂会话保护，先经登录端点取 HttpOnly
cookie（curl 走 cookie jar）：

```bash
# 7.1 登录（账号以部署配置为准；未配 users_file 时单管理员 admin）
curl -s -c /tmp/tagplt-smoke.cookies -X POST http://127.0.0.1:8102/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username": "admin", "password": "<TAGPLT_ADMIN_PASSWORD，默认 admin123>"}'
# 期望：{"user_id":"user_xxxxxxxx","username":"admin","role":"admin"}

# 7.2 指标端点（HTTP 状态码）
curl -s -o /dev/null -w '%{http_code}\n' -b /tmp/tagplt-smoke.cookies \
  http://127.0.0.1:8102/api/v1/metrics/summary
# 期望：200（刚重导的库无 pre 行：summary 里 pending_count=0 属正常）

# 7.3 标签总数（kind=tag 只数标签；items 默认限 100 条，total 为分页前总数）
curl -s -b /tmp/tagplt-smoke.cookies 'http://127.0.0.1:8102/api/v1/tags?kind=tag' \
  | .venv/bin/python -c "import json, sys; print('total:', json.load(sys.stdin)['total'])"
# 期望：total: 236

rm /tmp/tagplt-smoke.cookies   # 收尾清理
```

## 8. 回退路径

任一步失败或需退回开发态：

1. `.env` Gauss 三行**重新注释** → 重启（第 5 步同款命令）：URL 清空后
   `database_engine_url` 回落 `TAGPLT_DATABASE_PATH` 的本地 SQLite。
   旧 `data/tagplatform-v3.db` 原地保留，但它是**过期存档**：其
   `alembic_version=0024` 属已清零的旧 24 步链，与 `v4_0001` 单基线
   新链不兼容（版本号不在链上，`alembic upgrade head` 直接拒绝）。
2. 回退后的开发态 = **删库重建 + Excel 重导**：

   ```bash
   mv data/tagplatform-v3.db data/tagplatform-v3.db.bak     # 旧链存档保留
   PYTHONPATH=src .venv/bin/python -m alembic upgrade head     # 空库迁移至当前 head（SQLite）
   ```

   然后重启并按第 6 步重导 Excel（导入目标变为 SQLite 库）。
3. 保留 Gauss 侧的 `tagplatform` schema 和已导入的治理库。再次切换时重新激活三行（第 3 步），执行迁移并核对版本和表清单（第 4 步），然后重启（第 5 步）。
