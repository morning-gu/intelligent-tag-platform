# 影视智能标签平台

面向影视内容的**离线智能标签生产平台**：以标签库为资产底座，围绕影片内容提供
开放生成、闭环打标、联网搜索三种标签生产模式，配套标签治理、质量评测与人工
审核，统一存储、统一服务，支撑标签资产从生产到入库的完整闭环。

## 功能特性

- **标签库治理**：Excel 双表工作簿导入，目录树解析、语义归一去重、全量校验
- **开放生成**：全片 / 场景 / 角色三级目录并行生成，支持相似影片参考与网络热梗搜索
- **闭环打标**：库内标签向量召回 + 大模型打分门控，只引用库内已有标签
- **联网搜索**：固定调用（系统按固定检索词调用单个工具）与多轮调用（模型自主调用多个工具）两种策略，产出带网页证据的标签
- **评测体系**：开放侧三维盲评、闭环侧排序评测（P@K / R@K / nDCG），产物按 run 留存
- **人工审核**：任务管理、标签审核、置信度与证据查看、审核入库

各能力的概念级展开见 [docs/design.md](docs/design.md)。

## 启动指南

### 1. 后端

```bash
# 创建虚拟环境并安装（Python >= 3.11）
python -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 配置环境变量：复制 .env.example 为 .env 并填入真实值
cp .env.example .env
#   OPENAI_BASE_URL        OpenAI 兼容端点地址（标签生成必需）
#   OPENAI_API_KEY         端点密钥
#   TAGPLT_ADMIN_PASSWORD  首管理员口令（默认 admin123，生产务必修改）
#   TAGPLT_SESSION_SECRET  会话令牌密钥（生产务必改为强随机值）

# 数据库迁移（必须先于启动；应用启动即查询业务表，空库直接崩溃）
TAGPLT_DATABASE_PATH=data/tagplatform.db .venv/bin/python -m alembic upgrade head

# 启动服务
TAGPLT_DATABASE_PATH=data/tagplatform.db \
  .venv/bin/python -m uvicorn tagplatform.api:create_app --factory --host 127.0.0.1 --port 8000

# 冒烟验证
curl http://127.0.0.1:8000/health        # 期望 {"status":"ok"}
```

### 2. 前端

```bash
cd frontend && npm install
npm run dev        # Vite 开发服务器（默认 http://localhost:5173）
```

- `vite.config.ts` 将 `/api` 代理到 `http://127.0.0.1:8000`（免 CORS），需先启动后端。
- 浏览器打开 `http://localhost:5173`，用 admin 登录（口令 = `TAGPLT_ADMIN_PASSWORD`）；
  会话为 HttpOnly cookie，401 统一跳登录页。

## 部署指南

无 Docker 依赖：Python 直启 uvicorn + 前端构建产物静态托管，数据库支持
SQLite（默认）与 GaussVector（openGauss 向量扩展）两种后端。

### SQLite 部署

```bash
# 1) 服务器准备（Ubuntu 为例）：Python >= 3.11；前端构建机另需 Node.js >= 20.19
sudo apt update && sudo apt install -y git python3 python3-venv

# 2) 取得代码并安装
git clone <仓库地址> /opt/tagplatform && cd /opt/tagplatform
python3 -m venv .venv
.venv/bin/pip install -e .

# 3) 配置 .env（同启动指南；生产必改 TAGPLT_SESSION_SECRET 与 TAGPLT_ADMIN_PASSWORD）
cp .env.example .env && vi .env

# 4) 迁移（首次部署手动执行一次）
TAGPLT_DATABASE_PATH=/opt/tagplatform/data/tagplatform.db \
  .venv/bin/python -m alembic upgrade head

# 5) 前端构建（构建机执行；产物为纯静态文件，交由任意静态文件服务器托管）
cd frontend && npm ci && npm run build     # 产物输出 frontend/dist/

# 6) 启动（0.0.0.0 对外提供服务；生产常驻建议用 systemd 等进程管理器托管同一命令）
TAGPLT_DATABASE_PATH=/opt/tagplatform/data/tagplatform.db \
  .venv/bin/python -m uvicorn tagplatform.api:create_app --factory --host 0.0.0.0 --port 8000
```

验证：`curl http://<服务器IP>:8000/health` 期望 `{"status":"ok"}`；
浏览器打开 `http://<服务器IP>:8000/` 前端入口（或按上一节以开发模式访问 5173）。

### GaussVector 部署（openGauss 生产主库）

前置：可连通的 GaussVector/openGauss 实例；psycopg2 官方 Gauss 驱动
（cp39，兼容 Python 3.11）已部署，记录其动态库目录（下文 `<驱动lib>`）。

1. **配置 .env 三项**（凭据零入库：真实值只存在于部署机 `.env`，不进任何提交物）：

   ```bash
   TAGPLT_DATABASE_URL=postgresql+psycopg2://<user>@<host>:<port>/<db>
   TAGPLT_DATABASE_PASSWORD=<密码>
   TAGPLT_DB_SCHEMA=tagplatform
   ```

   `TAGPLT_DATABASE_URL` 优先于 `TAGPLT_DATABASE_PATH`；后者留着不动，
   即是回退 SQLite 的开关。

2. **迁移**（按方言自动分发：Gauss 分支先幂等补建 schema 再执行迁移链）：

   ```bash
   LD_LIBRARY_PATH=<驱动lib> TAGPLT_DATABASE_PATH=data/tagplatform.db \
     .venv/bin/python -m alembic upgrade head
   ```

3. **启动**（所有连 Gauss 的进程都带驱动库路径）：

   ```bash
   LD_LIBRARY_PATH=<驱动lib> \
     .venv/bin/python -m uvicorn tagplatform.api:create_app --factory --host 0.0.0.0 --port 8000
   ```

4. **治理库回填**：新库为空，浏览器登录「标签管理 → 导入批次」，上传标签库
   工作簿（Excel 双表格式，见 `docs/tags/`）完成目录与标签重导；随后在
   「指标」页核对目录 / 标签总数为预期值、中文名无乱码（乱码立即停止并检查
   驱动与编码配置）。

5. **回退**：将 `.env` 三行重新注释并重启，连接回落 SQLite（`TAGPLT_DATABASE_PATH`）；
   重新切换时取消注释、重跑迁移并重启即可。

## 操作指南

- **健康检查**：`GET /health`（无鉴权，直连后端）。
- **账号管理**：默认单管理员 `admin`（口令 `TAGPLT_ADMIN_PASSWORD`）；多账号经
  `TAGPLT_USERS_FILE` 指向用户 yaml（每条 username / password_hash / role，
  口令哈希由 `tagplatform.auth.hash_password` 生成）。换用户 / 改口令 = 改配置后重启。
- **数据备份与恢复**（SQLite）：备份数据库文件与 `TAGPLT_OUTPUT_ROOT` 任务产物
  目录（默认 `data/outputs`）；在线备份可用 `sqlite3 <db> ".backup <备份文件>"`，
  停写入后直接拷贝亦可。恢复 = 停服务 → 恢复文件（文件名与
  `TAGPLT_DATABASE_PATH` 一致）→ 重启（启动时自动执行迁移）。影片原始数据集
  存于库外，需单独保管。
- **版本升级**：拉取新代码 → `.venv/bin/pip install -e .` → 重启（启动时
  `ExecStartPre` 语义的自动迁移由启动命令前手动执行一次 `alembic upgrade head`
  等价完成）→ 核对 `alembic_version` 与 `alembic/versions/` 最新版本一致。

## 系统设计文档

- 平台总览（架构分层、核心能力、评测体系、数据与部署）：
  [docs/design.md](docs/design.md)
- 开发设计稿（现行架构与契约）：`docs/superpowers/specs/`
- 开放生成文档：`docs/open/`；标签库工作簿：`docs/tags/`
- 环境变量真身：[src/tagplatform/settings.py](src/tagplatform/settings.py)
  （前缀 `TAGPLT_`，读 `.env` 与进程环境）
