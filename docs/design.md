# 影视智能标签平台整体设计

> 本文是平台的整体设计导览：讲清系统现在是什么、怎么运转，细节链到各专题文档。
> 文档随代码演进，口径以链接文档与代码为真身；开发设计稿放 `superpowers/specs/`
> （只保留现行真身，历史设计看 git 历史），执行态 plan 不入库。

## 1. 平台定位与建设目标

面向影视内容的**离线智能标签生产平台**：标签库导入治理 + LLM 标签生成
（开放生成 / 闭环打标 / 联网搜索三模式）+ 结果入库与人工审核支撑，统一存储于
SQLite / GaussVector，经 FastAPI 对外提供 API，前端为 React + AntD SPA。

建设目标（承初版方案，更新至现状）：

- **统一数据标准**：标准化影视内容 JSON（`content.json`：场景、剧情、台词、帧）
  作为生成与评测的统一输入。
- **智能标签生产**：闭环打标（库内标签检索 + LLM 判定）、开放生成（产出库外新标签）、
  联网搜索（网页证据支撑的标签生产）。
- **标签体系治理**：Excel/XML 标签库导入、自动检测、语义归一、去重和入库。
- **质量审核管理**：统一后台实现任务管理、标签审核、评测报告、置信度与证据查看。
- **统一数据存储**：关系库 + 向量扩展统一管理标签资产。

## 2. 总体架构

后端按 **四层架构** 组织（2026-11-21 重构定稿，分层红线全库有效：
路由层不做 SQL、评测指标模块纯标准库）。详见
[four-layer 重构设计](superpowers/specs/2026-11-21-four-layer-refactor-design.md)。

| 层 | 目录 | 职责 |
|---|---|---|
| 接入层 | `src/tagplatform/api` | FastAPI 路由、协议转换、会话鉴权（HttpOnly cookie，401 统一跳登录） |
| 编排层 | `src/tagplatform/orchestration` | 请求编排、任务生命周期、跨服务调用 |
| 服务层 | `src/tagplatform/services` | 生成（open / closed / websearch）、评测（eval）、标签治理、库管理 |
| 能力层 | `src/tagplatform/capabilities` | LLM client、嵌入器、prompt 模板、存储引擎 |

- **后端**：Python ≥ 3.11，FastAPI + SQLAlchemy + Alembic。
- **存储**：SQLite 起步，生产主库 GaussVector（openGauss 向量扩展）；
  `TAGPLT_DATABASE_URL` 支持 `postgresql+psycopg`。
- **嵌入**：本地 `BAAI/bge-m3`（1024 维）或 OpenAI 兼容 remote 后端。
- **LLM**：OpenAI 兼容端点（`.env`），模型按 run 配置。
- **前端**：React + AntD SPA（`frontend/`，Vite 双进程开发流，按业务模块归位目录）。
- **配置**：环境变量前缀 `TAGPLT_`，真身 [src/tagplatform/settings.py](../src/tagplatform/settings.py)。
- **运行与部署**：仓库根 [README](../README.md)（快速启动）；
  生产部署 [deploy/deploy.md](../deploy/deploy.md)；GaussVector 换库
  [deploy/gauss-switch-runbook.md](../deploy/gauss-switch-runbook.md)。

## 3. 标签库与治理

- **数据模型**：`tag_catalog`（目录，树状，`dir_type` 区分来源与适用范围）
  + `tag_define`（标签）两表为唯一真身；早期 JSON 模拟库已退役（见 git 历史）。
  表结构历史设计与决策记录见 [table_design](superpowers/specs/table_design.md)。
- **导入与治理**：标签管理页 Excel 导入（`POST /api/v1/tags/import`），工作簿
  「标签目录 + 标签定义」双表；治理流水线
  `src/tagplatform/services/tags/governance/`（行分类 → 目录/标签双表落位 →
  归一/去重 → 入库）。
- **挂载粒度**：`target_type` 与目录 `applicable_scope` 严格取
  `content` / `scene` / `character` 之一（数据库 CHECK 收紧）。
- **工作簿**：[docs/tags/](tags/) 下 `movietags-*.xlsx/xml`——
  `movietags-template.xlsx` 为格式基准（`scripts/convert_tag_template.py`），
  `movietags-qr1.xlsx` 为闭环评测库，`movietags-online.xlsx` 为联网 v6 现行库，
  其余为历史/实验库。

## 4. 开放生成管线

生产任务与开放评测共用同一条生成管线
（`src/tagplatform/services/generation/open/pipeline.py`）。
全流程详解见 [开放标签生成流程](open/open-tag-generation.md)。

```
准备影片材料与目标目录（全片级 / 场景级 / 角色级动态叶子目录）
  ├─ 一阶段逐场生成（场景批次 × 目录批次并发）
  ├─ 角色级独立生成（合格角色批次 × 角色目录批次）
  ├─ 相似影片检索（仅全片级目录，可选）→ [参考片评估](open/open-film-reference-evaluation.md)
  └─ 两路网络热梗搜索（通用热梗多轮串行 + 影片衍生梗，可选）
→ 跨场景同名合并、聚类 → 二阶段生成 → 评分 / 判重
（语义判重、疑似同义库词复核）→ 按目录适用范围挂载 → 配额筛选
```

- **评分协议**：生产 Judge 与独立评审共用两步评分（先脱离影片的纯文本质量评分，
  再按目标范围做相关性取证），1–5 五档三维（内容相关性 / 语义准确性 / 标签价值）。
  见 [标签质量评估](open/open-tag-quality-evaluation.md)。
- **提示词**：模板真身在 `src/tagplatform/capabilities/prompts/`；全链路请求/回复
  实例见 [prompt 实例](open/open-tag-model-prompt-examples.md)。
- **联网搜索**：独立 websearch 模式（检索服务商博查，产出落 `dir_online` 目录，
  关键字检索 + 引用取证），现行设计见
  [websearch v6 设计](superpowers/specs/2026-12-17-websearch-v6-design.md)；
  全链路真实报文实录见
  [联网搜索打标全链路报文实录](open/websearch-全链路报文实录-tt0068646.md)。
- **prompt 采样**：运行时按批采集提示词样本到 `data/prompt_samples`
  （`mtg_prompt_sample_dir`，空字符串可关闭）。

## 5. 闭环打标管线

closed 模式从标签库中为影片挑选标签：**召回 → 生成打分 → 门控 → 选择**，
全程库内标签、不造新词。

1. **召回**：向量检索（Semb）分目录预算分配（`per_dir` 默认：每目录
   `C_i=min(G·B_i, T_D, N_i)`，治大目录垄断/小目录饥饿；`global` 臂保留作 A/B
   对照）。见 [分目录召回设计](superpowers/specs/2026-12-10-closed-per-dir-recall-design.md)。
2. **生成打分（v5 多腿平契约，prompt_version 7）**：relevance 全量打分
   （must-score-all，缺 tag_id 确定性重试）→ `Srel=(score−1)/4` 门控 →
   desc/dialogue/visual 三证据腿独立打分（`evi_weights` 默认 (0.5, 0.5, 0.0)，
   `w_visual=0` 整腿跳过）→ `fuse_sevi` 归一融合 →
   `Sf = a·Semb + b·Srel + c·Sevi`（默认 0.2/0.5/0.3）；证据从 reason 正则提取
   scene_id。设计与九条拍板见
   [closed scorer 重构设计](superpowers/specs/2026-12-14-closed-scorer-refactor-design.md)。
3. **门控**：适用性 `Sapp=(A−1)/4` 低于 `gate_threshold`（默认 0.75）整条丢弃。
4. **选择**：per-dir 保底 + `selection_threshold`（0.5）+ `max_tags` 全局截断。
5. **运行配置**：请求级 `ClosedRunConfig` 起跑定格（召回参数、批大小、三模态
   evi 权重、门控/选择阈值），settings 回落。见
   [run 级配置设计](superpowers/specs/2026-12-12-closed-run-config-design.md)。
6. **帧预算**：`closed_frame_budget` 默认 10——有帧场景按时长降序取前 N、每场景
   1 张中帧，防端点退化。见
   [帧预算与输出契约设计](superpowers/specs/2026-12-12-closed-empty-retry-frame-budget-design.md)。

输出契约沿革（v3 键控 → v4 拍平 → v5 平契约）见
[closed v4 契约设计](superpowers/specs/2026-12-13-closed-v4-contract-design.md)
与 scorer 重构设计稿。

## 6. 评测体系

评测口径分册（数字只有口径一致才可比较；换模型/换嵌入/换库后的分数不可直接横比）：

- **开放侧** [open/eval.md](open/eval.md)：一致性评测（Jaccard / ICC）、
  消融实验（单变量纪律 + 配对 bootstrap）、目录归属排序（NDCG + 随机基线）、
  开放评测运行口径（零漂移干跑 + 独立评审盲评、失败重试、快照重评、并发模型）。
- **闭环侧** [close/eval.md](close/eval.md)：θ×K×N 三轴网格 P@K / R@K / nDCG
  ± 自举 CI、随机/先验双基线、覆盖率封顶、漏斗追踪（outcome 五值 + `lost_at`
  漏检归因）、`live.json` 运行中实时明细。
- **实验存档**：[experiment-archive](superpowers/specs/experiment-archive.md)
  （+ [schema](superpowers/specs/experiment-archive.schema.json)）——一次实验的
  归档回答五件事：当时遇到了什么问题、从哪里接续、实际改了什么、用什么条件跑、
  逐片得到了什么；归档根可配置，git 存研发内容、运行时记录独立存放。
- **评测产物**：`TAGPLT_OUTPUT_ROOT/eval/{open,closed}/<run_id>/`
  （meta / progress / live / raw_results / report.json+md / metrics.csv）。

两侧通用的三条纪律：`None` ≠ 0；换口径必须换组；消融只改一个字段。

## 7. 存储

- **现行真身**：alembic 迁移（[alembic/versions](../alembic/versions/)）。
  启动前必须 `upgrade head`——应用启动即查询业务表，空库直接崩溃（README 红线）。
- **表结构**：10 张现行表 + 1 张历史兼容表；概念模型与语义规则引擎中立
  （SQLite 先落地、PostgreSQL/GaussVector 迁移目标）。历史 v2 设计与决策记录见
  [table_design](superpowers/specs/table_design.md)。
- **生产主库 GaussVector**：切换不走 SQLite 默认流程，按
  [gauss-switch-runbook](../deploy/gauss-switch-runbook.md) 专册执行
  （彩排门禁 → 删库重建 → Excel 重导 → 冒烟，含回退路径）；
  后端设计见 [GaussVector 后端设计](superpowers/specs/2026-12-08-gaussvector-backend-design.md)。

## 8. 文档地图

```
docs/
├── design.md              本文（整体导览）
├── superpowers/specs/     开发设计稿（现行架构 / 契约 / 规范；历史设计看 git 历史）
├── open/                  开放生成：管线、参考片、评分协议、prompt 实例、联网报文实录、开放评测口径
├── close/                 闭环打标：排序评测口径与漏斗追踪
└── tags/                  标签库工作簿（template 格式基准 + 各代标签库）
```

- 开发设计稿只保留现行真身与被代码引用的契约/规范；执行态 plan 不入库，
  需要时看 git 历史。
- 快速启动与部署：仓库根 [README](../README.md)、[deploy/deploy.md](../deploy/deploy.md)。
