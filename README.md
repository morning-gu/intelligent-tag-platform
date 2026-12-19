# 影视智能标签平台

面向影视内容的离线智能标签生产平台：标签库导入治理（阶段 1）+ LLM 标签生成引擎（阶段 2）+ 结果入库与人工审核支撑，统一存储于 SQLite，经 FastAPI 对外提供 API。

整体设计与文档地图见 [docs/design.md](docs/design.md)。

## 功能特性

- **标签库治理**：Excel 双表工作簿导入，目录树解析、语义归一去重、全量校验
- **开放生成**：全片 / 场景 / 角色三级目录并行生成，支持相似影片参考与网络热梗搜索
- **闭环打标**：库内标签向量召回 + 大模型打分门控，只引用库内已有标签
- **联网搜索**：关键字检索 + 网页引用取证，产出带证据链的标签
- **评测体系**：开放侧三维盲评、闭环侧排序评测（P@K / R@K / nDCG），产物按 run 留存
- **人工审核**：任务管理、标签审核、置信度与证据查看、审核入库

各能力的概念级展开见 [docs/design.md](docs/design.md)。

## 快速启动

> 顺序必须严格：**先迁移、后启动**。应用启动即查询业务表（孤儿任务清理等），
> 空库（未跑迁移）直接崩溃——这不是可选步骤。

```bash
# 1) 创建虚拟环境并安装（Python >= 3.11）
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"

# 2) 数据库迁移（必须；TAGPLT_DATABASE_PATH 指定库文件位置）
TAGPLT_DATABASE_PATH=data/tagplatform.db .venv/Scripts/python -m alembic upgrade head

# 3) 启动服务（冒烟模式：mock 开关全开，零网络、零模型下载）
TAGPLT_DATABASE_PATH=data/tagplatform.db \
TAGPLT_USE_MOCK_EMBEDDER=true \
TAGPLT_USE_MOCK_LLM=true \
.venv/Scripts/python -m uvicorn tagplatform.api:create_app --factory

# 4) 冒烟验证
curl http://127.0.0.1:8000/health        # {"status":"ok"}
```

冒烟开关说明：

- `TAGPLT_USE_MOCK_LLM=true`：用确定性 MockLLMClient（哈希即输出），不访问任何 LLM 端点；
- `TAGPLT_USE_MOCK_EMBEDDER=true`：用确定性 MockEmbedder，不下载 sentence-transformers 模型。

两者都适合首次冒烟与离线演示；接真实模型时去掉对应开关即可（见下）。

### 接真实模型

- **LLM**：复制 `.env.example` 为 `.env`，填入 `OPENAI_BASE_URL` 与
  `OPENAI_API_KEY`（OpenAI 兼容端点）。不设 `TAGPLT_USE_MOCK_LLM`（默认
  false）即走真实端点；未配置就发起生成任务时，complete 会报错并提示
  "复制 .env.example 为 .env"。
- **嵌入器**：默认采用本地 `BAAI/bge-m3`（1024 维句向量，不设 `TAGPLT_USE_MOCK_EMBEDDER` 时首次使用自动加载）；也可设 `TAGPLT_EMBEDDING_BACKEND=remote` 并配置 `TAGPLT_EMBEDDING_API_BASE` 对接 OpenAI 兼容 `/v1/embeddings` 服务。

### 前端启动（双进程开发流）

前端为 React + AntD SPA（`frontend/`），开发时与后端**双进程并行**：

```bash
# 1) 安装依赖（Node >= 20.19）
cd frontend && npm install

# 2) 启动 Vite 开发服务器（默认 http://localhost:5173）
npm run dev
```

- **代理说明**：`vite.config.ts` 将 `/api` 代理到 `http://127.0.0.1:8000`——
  前端代码只写相对路径（免 CORS），需先按上文步骤把 FastAPI 跑在 8000 端口。
- **登录**：浏览器打开 `http://localhost:5173`，用 admin 账号登录
  （账号来自配置：`TAGPLT_USERS_FILE` 指向用户 yaml，未配置时单管理员
  admin，密码取 `TAGPLT_ADMIN_PASSWORD`，默认 `admin123`）；会话为
  HttpOnly cookie，401 统一跳登录页。换用户/改口令 = 改配置后重启
  （无运行时建号）。
- **测试与构建**：`npm test`（Vitest + Testing Library）、`npm run build`
  （tsc 类型检查 + 产物输出 `dist/`）。

## 生产部署（同源反代）

生产部署采用 **venv + systemd + nginx** 直接部署（无 Docker 依赖）：nginx 托管
`frontend/dist` 静态产物（SPA）并把 `/api` 反代到本机 uvicorn（同源，无 CORS），
uvicorn 以 systemd 服务常驻、启动前自动跑迁移。完整步骤（依赖锁定、迁移、
systemd/nginx 启用、验证、数据备份）见 **`deploy/deploy.md`**（配套 systemd
unit、nginx 站点配置与 `requirements.lock` 均在 `deploy/` 下）。

环境变量以 `src/tagplatform/settings.py` 为准（前缀 `TAGPLT_`，读 `.env`
与进程环境；部署所需子集见 `deploy/deploy.md`）。
