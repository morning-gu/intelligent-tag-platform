# 影视智能标签平台

面向影视内容的离线智能标签生产平台：标签库导入治理（阶段 1）+ LLM 标签生成引擎（阶段 2）+ 结果入库与人工审核支撑，统一存储于 SQLite，经 FastAPI 对外提供 API。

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

> 切换 GaussVector 生产主库不走上文 SQLite 默认流程，按
> `deploy/gauss-switch-runbook.md` 专册执行（彩排门禁 → 删库重建 →
> Excel 重导 → 冒烟，含回退路径）。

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

### 开放任务的并发与取消

开放生产任务和开放评测的 `concurrency` 均表示单次运行的最大并发模型请求数，默认 4。合批决定单次输入规模，`TAGPLT_LLM_MAX_INFLIGHT` 限制全进程在途请求数。生产任务执行器容量和评测同时运行数仍分别由 `TAGPLT_GENERATION_WORKERS`、`TAGPLT_EVAL_MAX_ACTIVE_RUNS` 控制。

生产任务可在详情页取消，接口为 `POST /api/v1/generation/runs/{run_id}/cancel`。取消后停止调度新请求，等待在途调用收尾，保留已完成影片结果和已有阶段审计。闭环任务及独立联网搜索的执行方式不变。

### 开放评测（admin）

「开放评测」页（仅 admin）零漂移干跑整条开放生成管线（不写入业务库，产物只落
`TAGPLT_OUTPUT_ROOT` 下的 `eval/open/`），并由独立评审模型按 1–5 五档量表逐条盲评
内容相关性、语义准确性、标签价值，再综合给出保留结论。报告提供评审通过率、新词占比、
三维均分与分布，并支持展开单部影片查看生产审计与逐次评审诊断，以及基于产出快照发起重评。

> 注：早期内嵌在「生产任务」中的附带标签质量评估已退役并由独立的「开放评测」替代；
> 历史评估产物在评测输出根下以 run 目录保留。详细口径见 [评测方法 §5](docs/eval.md)，
> 三维五档评分标准见 [标签质量评估设计](docs/open-tag-quality-evaluation.md)。

### 闭环评测（admin）

「闭环评测」页（仅 admin）使用所选数据集做干跑排序评测：
选数据集与影片（preset30 固定抽样 / all / custom）起跑 → 进度轮询与取消 →
θ×K 网格报告（P/R/nDCG ± 自举 CI，附先验基线、覆盖率与样本核算），产物
（report.md / metrics.csv / raw_results.json 等）可下载。单进程同时只允许
一个 run（重复起跑 409）。评测页默认读取 `TAGPLT_DATASET_ROOT`，可在页面切换目录。
产物落 `TAGPLT_OUTPUT_ROOT` 下的 `eval/closed/`；评测全程对业务库只读
（DB 零写入），产物只落该输出根。

### 生产部署（同源反代）

生产部署采用 **venv + systemd + nginx** 直接部署（无 Docker 依赖）：nginx 托管
`frontend/dist` 静态产物（SPA）并把 `/api` 反代到本机 uvicorn（同源，无 CORS），
uvicorn 以 systemd 服务常驻、启动前自动跑迁移。完整步骤（依赖锁定、迁移、
systemd/nginx 启用、验证、数据备份）见 **`deploy/deploy.md`**（配套 systemd
unit、nginx 站点配置与 `requirements.lock` 均在 `deploy/` 下）。

## 环境变量

前缀 `TAGPLT_`（读 `.env` 与进程环境）：

| 变量                                     | 默认值                  | 说明                                                                                                                                |
| ---------------------------------------- | ----------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `OPENAI_BASE_URL` / `OPENAI_API_KEY` | 无                      | OpenAI 兼容端点地址与密钥；LLM 生成必需，未设置时 complete 报错指引复制 `.env.example`                                            |
| `TAGPLT_DATABASE_URL`                 | 空                      | 数据库 URL（数据层重构 2026-12）：`sqlite:///data/tagplatform.db` 或 `postgresql+psycopg://…`；空则回落下行 `TAGPLT_DATABASE_PATH` 的 sqlite 文件口径 |
| `TAGPLT_DATABASE_PATH`                 | `data/tagplatform.db` | SQLite 数据库文件路径（迁移与应用共用；`TAGPLT_DATABASE_URL` 配置时本变量被忽略——保留作旧口径兼容映射）                            |
| `TAGPLT_USERS_FILE`                    | 空                      | 用户账号 yaml（顶层列表，每条 username/password_hash/role——口令为 hash_password 哈希值非明文）；空 = 单管理员 admin。换用户/改口令 = 改文件重启 |
| `TAGPLT_ADMIN_PASSWORD`                | `admin123`            | 未配置 users_file 时的单管理员口令（生产务必经 users_file 或本变量改强密码）                                                        |
| `TAGPLT_SESSION_SECRET`                | `dev-secret`          | 会话令牌 HMAC 密钥；**生产必改**（默认值仅供开发/测试，泄漏即可伪造任意用户登录态）                                           |
| `TAGPLT_USE_MOCK_LLM`                  | `false`               | true = 确定性 MockLLMClient（零网络，测试/冒烟）                                                                                    |
| `TAGPLT_USE_MOCK_EMBEDDER`             | `false`               | true = 确定性 MockEmbedder（不下载模型）                                                                                            |
| `TAGPLT_EMBEDDING_BACKEND`             | `local`               | 嵌入后端：`local`（sentence-transformers 本地）/ `remote`（OpenAI 兼容 /v1/embeddings）                                         |
| `TAGPLT_EMBEDDING_MODEL`               | `BAAI/bge-m3`         | local 后端句向量模型名或本地模型路径（1024 维）                                                                                     |
| `TAGPLT_EMBEDDING_API_BASE`            | 空                      | remote 后端服务地址（含 `/v1` 前缀，如 `http://9.15.87.193:8193/v1`）；backend=remote 时必填                                    |
| `TAGPLT_EMBEDDING_API_MODEL`           | `bge-m3`              | remote 后端请求的 model 名                                                                                                          |
| `TAGPLT_EMBEDDING_API_BATCH`           | `32`                  | remote 后端分批请求上限（大目录标签集按批编码）                                                                                     |
| `TAGPLT_EMBEDDING_API_TIMEOUT`         | `60`                  | remote 后端单请求超时秒数                                                                                                           |
| `TAGPLT_GENERATION_WORKERS`            | `2`                   | 生成任务线程池大小；0 = 同步执行（submit 返回即任务完成）                                                                           |
| `TAGPLT_LLM_MODEL`                     | `Qwen3.8-27B`         | LLM 模型名                                                                                                                          |
| `TAGPLT_LLM_CALL_TIMEOUT` | `1200` | 模型单次流式请求总时限（秒），热梗搜索与绑定单独配置 |
| `TAGPLT_LLM_MAX_RETRIES` | `3` | 每次模型调用的传输尝试次数上限，含首次请求 |
| `TAGPLT_MTG_JUDGE_MODEL`               | `Qwen3.8-27B`         | 模式 B 开放生成 Judge 审核模型名                                                                                                    |
| `TAGPLT_RECALL_TOP_K_PER_TYPE`         | `50`                  | 模式 A 向量 + BM25 召回经 RRF 融合后的全局候选上限（变量名为兼容旧配置保留）                                                        |
| `TAGPLT_CLOSED_BATCH_SIZE`             | `1`                   | 模式 A 目录组内分批上限：每批一次 LLM 调用（防输出截断），组内批次全部完成后合并再门控截断                                          |
| `TAGPLT_OPEN_LIBRARY_SUSPECT_COSINE`   | `0.75`                | 模式 B 库内对齐疑似余弦阈值：与库内最近标签相似度 ≥ 该值时送 LLM 概念复核                                                          |
| `TAGPLT_OPEN_LIBRARY_NAME_OVERLAP`     | `0.40`                | 模式 B 库内对齐疑似字面重合阈值：字符 Jaccard ≥ 该值时送 LLM 概念复核                                                              |
| `TAGPLT_DATASET_ROOT`                  | 空                    | 内容管理和评测启动时共用的默认数据集目录。留空时在页面选择目录后即可使用。普通生成跟随内容管理所选目录，评测使用评测页所选目录。 |
| `TAGPLT_OUTPUT_ROOT`                   | `data/outputs`        | 任务产物统一落盘根（数据层重构 2026-12）：`eval/closed`/`eval/open`/`eval/websearch` 为评测产物根（评测代码唯一的写盘位置），`generation` 下含开放生成审计与置信度报告兜底目录；取代原 `TAGPLT_EVAL_OUTPUT_ROOT`/`TAGPLT_OPEN_EVAL_OUTPUT_ROOT`/`TAGPLT_WEBSEARCH_EVAL_OUTPUT_ROOT`/`TAGPLT_MTG_REPORT_DIR`/`TAGPLT_CLOSED_CONFIDENCE_REPORT_DIR` 五变量 |
| `TAGPLT_OPEN_EVAL_REVIEW_MODEL`        | `Qwen3.8-27B`         | 开放评测独立评审模型名；留空时回落 `TAGPLT_LLM_MODEL`                                                                             |
| `TAGPLT_BAIDU_SEARCH_API_KEY`          | 空                      | 百度千帆联网搜索 API Key（`bce-v3/AK/SK`，作 Bearer token）；空 = 该供应商不可用                                                  |
| `TAGPLT_BOCHA_SEARCH_API_KEY`          | 空                      | 博查开放平台 API Key（Web Search 与 AI Search 共用）；空 = 该供应商不可用                                                           |
| `TAGPLT_BOCHA_SEARCH_MODE`             | `both`                 | 博查搜索默认模式（工具级开关）：`web` = Web Search，`ai` = 非流式 AI Search，`both` = 双发（缺省，打标链路每目录先 AI Search 再 Web Search，AI 提示词带目录名+描述、AI 命中排在 web 命中前）；工具实例只认 web/ai，`both` 在聚合入口与 `build_bocha_search_tool` 翻译成 `web`（AI 腿由 producer 直建工具发起）；params 显式 `mode` 永远优先，热梗搜索链路显式钉死 `mode="web"` 不受影响 |
| `TAGPLT_SEARCH_INCLUDE_SITES`          | 空                      | 联网搜索站点限定（多域 `\|` 或 `,` 分隔，如 `1905.com\|baike.sogou.com`）：博查透传 `include` 字符串、百度拆 `sites` 列表；博查索引无 baidu.com 系页面，限定百度域零命中；空 = 不限定 |
| `TAGPLT_HTTP_PROXY`                    | 空                      | 联网搜索与工具调用统一 HTTP 代理；空 = 直连                                                                                         |
| `TAGPLT_HTTP_VERIFY_SSL`               | `true`                | HTTP SSL 证书校验；企业内网代理拦截 TLS 时设 `false`，外网保持 `true`                                                           |
| `TAGPLT_HTTP_TIMEOUT`                  | `15`                  | 联网搜索单请求超时秒数                                                                                                              |
| `TAGPLT_LOG_LEVEL`                     | `INFO`                | 根日志级别；生成流水线与过滤责任链的逐步日志走 INFO，设 `DEBUG` 可看到每环节传入/传出的标签名                                     |

其余 `TAGPLT_*` 配置项（温度、限速间隔、白名单等）见 `src/tagplatform/settings.py`。

每部影片的内容放在 `data/<影片ID>/content.json`。场景帧放在同一影片的
`frames/` 下，例如 `data/tt0000001/frames/scene_001_frame_1.jpg`。
评测真值放在数据集的 `gt/` 下。生成和评测在任务开始时确定目录，前端切换对后续任务生效。

升级已有 `.env` 时，把原 `TAGPLT_EVAL_DATASET_ROOT` 的值填入
`TAGPLT_DATASET_ROOT`，覆盖旧的 MovieNet 补帧路径，然后删除
`TAGPLT_EVAL_DATASET_ROOT`、`TAGPLT_MOVIE_ASSET_ROOT` 和 `TAGPLT_MOVIE_ASSET_EXTRA_ROOTS`。

## 网页搜索与影片热梗实验

联网搜索有三个可互换的供应商（博查 / 百度千帆 / 维基百科），统一入口在
`tagplatform.capabilities.tools.search`：

```python
from tagplatform.capabilities.tools import SEARCH_PROVIDERS, build_web_search_tool, web_search
from tagplatform.settings import get_settings

# provider 取 "bocha" | "baidu" | "wikipedia"；未知值直接抛 ValueError，不静默回落到另一家
tool = build_web_search_tool(get_settings(), "bocha")
hits, error = web_search(tool, "电影《流浪地球》获奖", max_results=5)
for hit in hits:
    print(hit.title, hit.url, hit.text[:80])
```

`web_search` 把各家不同形状的 items 归一成 `SearchHit(title, url, text, source)`，
失败时 `hits` 为空、`error` 给原因。供应商密钥见环境变量表：
`TAGPLT_BOCHA_SEARCH_API_KEY` / `TAGPLT_BAIDU_SEARCH_API_KEY`，三条链路共用
`TAGPLT_HTTP_PROXY` / `TAGPLT_HTTP_VERIFY_SSL` / `TAGPLT_HTTP_TIMEOUT`。

**聚合口径**：选 `bocha` 或 `baidu` 时，统一入口返回"主供应商 + 维基百科"
聚合工具——每次搜索双发两家（共用同一网络配置），维基条目前置在主结果
之前；`ok` 以主供应商为准（主失败即整次失败，维基不救场；主成功而维基
失败时维基条目缺失，不拖垮主结果）；跨家同 url 去重（留维基侧）。检索
词里的 `site:` 前缀对博查/百度原样透传、对维基子请求自动清洗。选
`wikipedia` 时纯维基直通、不叠聚合。`max_results` 两家各自生效（合计
最多 2×，生成链路有每目录 8 条截断兜底）。

**维基百科**（`wikipedia`）走 [MediaWiki Action API](https://www.mediawiki.org/wiki/API:Main_page)
（`generator=search` 站内全文检索），免密钥，默认中文站
（`https://zh.wikipedia.org/w/api.php`）；匿名请求须带可识别 User-Agent（工具已带
默认值）、有速率上限，且只搜维基站内内容（检索词里的 `site:` 前缀会被清洗——
站内搜索不认该语法，实测带前缀零命中）。

需要更细的供应商能力（博查 AI Search、百度 `markdown_content` 与评分数）时，
仍可直接用各自工厂：

```python
from tagplatform.capabilities.tools import build_bocha_search_tool
from tagplatform.settings import get_settings

tool = build_bocha_search_tool(get_settings())
result = tool.execute({"query": "电影《流浪地球》访谈", "max_results": 5})
```

默认返回带摘要的网页。传入 `"mode": "ai"` 可使用非流式 AI Search，传入
`"answer": True` 可请求生成答案。网页见返回值的 `items`，生成答案和模态卡见 `raw`。
也可以不传 `mode`、用 `TAGPLT_BOCHA_SEARCH_MODE=ai` 把默认模式切成 AI Search
（settings.bocha_search_mode 透传，params 显式 `mode` 永远优先）。

打标链路（模式 C 联网搜索）默认双发（`TAGPLT_BOCHA_SEARCH_MODE=both`）：
每个目录先跑一次博查 AI Search（提示词 =《片名》+目录名+目录描述），
再跑既有 Web Search（《片名》+目录名），AI 命中排在 web 命中前、合并去重；
AI 腿失败降级纯 web，审计的目录条目带 `ai_queries` 留痕。
[博查 Web Search](https://docs.bocha.cn/api/web-search) · [博查 AI Search](https://docs.bocha.cn/api/ai-search)
· [百度千帆 AI 搜索](https://cloud.baidu.com/doc/qianfan-api/s/Fm7tunn8c)

### 开放生成中的相似影片参考

开放任务和开放评测都可开启[相似影片参考](docs/open-film-reference-evaluation.md)，默认关闭。二阶段按新片梗概检索参考片，只向模型展示本批目标目录的参考标签及对应片名和梗概。生产任务使用已正式挂载的全片标签，开放评测使用参考数据集中的 GT 标签。

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `TAGPLT_OPEN_FILM_REFERENCES_TOP_K` | 5 | 每片最多选取的参考影片数，范围 1–20 |
| `TAGPLT_OPEN_FILM_REFERENCES_MIN_SIMILARITY` | 0.5 | 梗概余弦相似度须严格大于此值 |
| `TAGPLT_OPEN_FILM_REFERENCES_MIN_RELEVANCE` | 0.8 | 仅用于在线开放评测，参考标签的 GT 相关性须严格大于此值 |

### 开放生成中的网络热梗

在开放任务或开放评测中启用网络热梗并选择搜索引擎。两项搜索与逐场生成并行，每路独立记账，可以提前交稿。使用 Mock 时跳过联网。两路各自限制搜索次数和单次模型请求时长，没有共享的总时限。一路失败时仍会采纳另一路的有效结果。每路至少要取得一条网页结果才能交稿。

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `TAGPLT_MTG_WEB_DERIVED_SEARCH_BUDGET` | 5 | 影片衍生梗搜索次数 |
| `TAGPLT_MTG_WEB_GENERIC_SEARCH_BUDGET` | 5 | 通用热梗搜索次数 |
| `TAGPLT_MTG_WEB_MEMES_TIMEOUT` | 180 | 热梗搜索及目录绑定的单次模型请求时限（秒） |
| `TAGPLT_TAG_VALUE_WEIGHTS_CONTENT` | 0.30,0.40,0.30 | 呈现、搜索、推荐三个方向的权重 |

生产 Judge 必经。通用热梗须先绑定全片目录。影片衍生梗可挂到全片或单个场景，审批后只写入影片独立的热梗表。详见[开放生成流程](docs/open-tag-generation.md)。

## 标签生成模式

「内容打标 → 创建任务」支持三种生成模式，模式决定输入哪些参数：

| 模式           | 模式键        | 必填参数                                         | 产出                                                         |
| -------------- | ------------- | ------------------------------------------------ | ------------------------------------------------------------ |
| 封闭式（闭环） | `closed`    | 标签目录、最大标签数、最低置信度                 | 从所选目录的既有标签里挑选（`origin=closed`）              |
| 开放式         | `open`      | 全片动态目录，可选双路网络搜索和相似影片参考                  | 通用标签与影片独立热梗，分流审核           |
| 联网搜索       | `websearch` | 仅需影片名称，可选标签目录（只列 `dir_online`，不选 = 全部） | 遍历 `dir_online` 目录，v6 为「关键字检索 → 带资料引用的标签归纳 → 按引用还原证据」；联网评测可选现有流程 v5 |

**联网搜索模式**只用片名（`MediaAsset.title`）作答，识别内容不进 prompt，
不设最大标签数与最低置信度；创建任务时可指定标签目录（只列 `dir_type=dir_online`
的目录，含其子目录，不选 = 全部联网目录），表单不再提供搜索引擎，后端用默认
供应商 `bocha`。标签落点由标签库结构声明，流程为 v6（`policy_json.websearch_flow`
留痕），逐目录四步：

1. **取关键字**：定制关键字（默认）直接用首跳检索词
   `site:baike.baidu.com《片名》目录名`；模型生成关键字（仅评测可选）由模型按
   目录名称、描述与标签清单产出 2–5 个关键字，检索词改为《片名》+关键字、
   一条关键字检索一次（不加 `site:` 前缀）；
2. **检索**：每条检索词最多 6 条结果、按链接去重，每目录最多 12 条进 prompt，
   资料按 `[1]`–`[n]` 编号；
3. **标签归纳**：每目录一次模型调用，输入片名、目录说明与标签清单（固定值与
   泛化值都进清单），输出 `tag_id + tag_name + reason`，`reason` 以 `[n]` 引用
   支持该标签的资料编号，一项事实一条标签；
4. **引用过滤**：逐条校验格式、`tag_id` 在目录标签清单内、名称合法、引用
   编号有效、去重（只有引用有效的行才占去重名额），任一步不过即过滤（被过滤
   标签带原因记入目录审计，打标详情与评测页漏斗可见）；通过标签的证据 =
   它自己引用的那几条资料，不再是目录的全部资料。

固定值标签写库内名称（`origin=catalog`，同一标签最多一条）；泛化值标签的
`tag_id` 指向泛化标签（如「金鸡奖」），`tag_name` 写实际值全称（含届次、
机构、奖项名等），同一个泛化标签可出多条，落库时实际值进 `candidate_name`。

任何一个 `dir_online` 目录都可以承载任意主题（获奖、素材来源或其他），
落点完全由标签库的 `dir_type` 声明决定：**目录缺失或没有 `dir_online`
目录则该轮零产出**，不会另找位置落库；片名为空时同样零产出，目录下一个
标签都没有时（v6）跳过该目录。目录检索失败或零命中时该目录直接零产出
（原因记入目录审计），不构建 prompt、不调用模型，也不牵连其他目录；只有
LLM 调用失败或两次解析失败才记 `dir_error` 并跳过该目录。产出全部为
`pending`，等人工审核。

现有流程 v5 原样保留（`policy_json.websearch_flow="v5"`）：每目录单检索词
《片名》+ 目录名（保留 `site:` 前缀，站点限定读 `TAGPLT_SEARCH_INCLUDE_SITES`），
按目录内有无可用 `val_fixed` 标签二分"分类 / 新词"，证据是该目录的全部检索
资料，v5 另有二跳检索。打标任务固定走 v6（请求带 v5 或生成关键字返回 422
「该配置仅评测可用」）；联网评测的流程三选一：现有流程 / 新流程·定制关键字 /
新流程·生成关键字，默认新流程·定制关键字，同一份真值上对比新旧流程。
mock LLM（`TAGPLT_USE_MOCK_LLM=true`）自带 `zero_network`，联网目录跳过检索、
直接零产出（不调用模型），因此联网模式的测试与冒烟全程不联网。

## 测试

```bash
.venv/Scripts/python -m pytest
```

全量 pytest 用例默认全走 mock，不联网、不下载模型。

前端测试（Vitest + Testing Library，含组件与 API 契约测试）：

```bash
cd frontend && npm test
```

## 架构概览

`src/tagplatform/` 是核心纯 Python 包，按四层架构拆分，分层红线：除 `api/`
子包外，任何模块不得 import fastapi——业务逻辑与 Web 框架解耦，`api/` 只是
FastAPI 薄层（依赖注入 + 协议转换，路由不写业务规则）。

```
src/tagplatform/
├── capabilities/           基础设施层：
│   ├── storage/            SQLAlchemy ORM 模型与数据库会话（结构由 alembic 管理）
│   ├── embed/ + vectors.py 句向量嵌入（local / remote / mock）与相似度计算
│   ├── llm/                OpenAI 兼容客户端 / Mock / 用量统计
│   ├── tools/              外部工具协议、注册表与联网搜索（`search` 统一分发博查/百度）
│   ├── prompts/            本地化提示词常量与只读注册表（closed / open / open_review / assets）
│   └── adapters/           内容源与视觉模型适配
├── schemas/                影视内容 JSON 契约与上游数据解析
├── services/               核心业务服务层：
│   ├── tags/               阶段 1：标签库导入治理（Excel/XML 同步直写）、目录树读取与挂载点解析
│   ├── content/            数据集 content 纯读助手与帧定位（媒体/导入链已下线）
│   ├── generation/         阶段 2：模式 A（closed 封闭提取）、模式 B（open 逐目录两阶段
│   │                       生成 + 逐场聚类 + Judge + 判重与库内对齐）、模式 C（websearch 只凭片名的
│   │                       联网搜索：v6 逐目录关键字检索 + 带资料引用的标签归纳，证据按引用还原）、过滤责任链、
│   │                       run 结果入库与人工审核
│   ├── eval/               闭环评测、开放评测（独立盲评与报告）、消融/排序/一致性与质量指标
│   ├── runs/               四域共用的 run 目录磁盘协议（meta/progress/results/audit）
│   └── auth/               阶段 3：账号密码哈希、会话认证（账号经 users yaml 配置）
├── orchestration/          跨服务编排与接口 DTO 装配（供 api/ 调用）
├── tasks/                  后台任务执行器：生成 run 线程池与启动孤儿复位
├── api/                    FastAPI 薄层（唯一 import fastapi 的入口；routers 仅做协议转换）
├── settings.py             全局配置（TAGPLT_* 环境变量）
└── reembed.py              重建标签和目录向量，清空预存梗概向量
```

**数据表**共 6 张，包括 `tag_catalog`（目录）、`tag_define`（通用标签）、`pre_asset_tag`（待审核）、`asset_tag`（通用挂载）、`asset_meme_tag`（影片独立热梗）和 `asset_summary_embedding`（参考片梗概向量）。
部署前执行 `alembic upgrade head`。在 `v4_0001` 基础上，`v4_0002` 增加影片独立热梗表，`v4_0003` 增加参考片梗概向量表，`v4_0004` 为 `pre_asset_tag` 和 `asset_tag` 增加可空角色姓名快照列 `target_name`。开放生成使用全新的提示词、审计、快照与报告协议，旧开放运行请保留作历史资料，重新生成后方可重评。

生成任务状态的正典是
`TAGPLT_OUTPUT_ROOT` 下 run 目录的 `meta.json`（磁盘正典），导入为同步直写
（无任务表），账号经 `TAGPLT_USERS_FILE` yaml 配置。`prompt_template` 表
不在 v4 基线，提示词统一本地化维护于 `capabilities/prompts/`。

**三阶段功能一览**：

- **阶段 1（导入与治理）**：Excel/XML 标签库上传 → 解析/检测 → 语义归一与向量持久化 →
  同步直写入库（一次性返回批次号与结果摘要，无任务轮询）。
- **阶段 2（生成引擎）**：数据集资产（`data/<资产>/content.json`）→ 起生成 run
  （模式 A 从库内混合召回候选做封闭式提取 / 模式 B 逐目录两阶段开放生成、
  逐场聚类选代表、Judge 三维过滤、语义判重与库内对齐 / 模式 C 联网搜索）→ 后台线程池执行
  （0 = 同步）→ 过过滤责任链 → results.json 磁盘正典 + 自动入库
  （`pre_asset_tag`，行携带资产名快照与 run_id 回指）。
- **阶段 3（审核后台与评测）**：登录认证（admin/reviewer 两级角色，除 `/health`
  外全 API 保护）→ 审核中心执行 `approve` / `reject` / `modify`（库外新词，及泛化值行的实际值）/ `merge`
  单条与批量审核（并发冲突保护、逐条独立不中断；新词通过自动入库并写入向量）→
  闭环评测、开放评测与质量指标复盘。
