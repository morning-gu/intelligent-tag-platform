# docs 重组与瘦身:主题子目录 + 整体设计导览(设计稿)

日期:2026-12-19 | 状态:待最终确认 | 分支:`feat/docs-reorg`

## 0. 拍板记录(2026-12-19)

1. **四子目录**:`superpowers/`(开发 spec 与 plan)、`open/`(开放生成)、`close/`(闭环打标)、`tags/`(标签库)。docs 根目录只留新生成的 `design.md`,其余根级文件全部清空。
2. **横切文档 eval.md 拆分**入 open + close(口径各自成文,文首互链)。
3. **失效文档删除**:tag-library-json.md(已退役)、movietags-converted.xlsx / movietags-converted.xml(可由 `scripts/convert_tag_template.py` 再生成,无引用)。
4. **新 design.md 采用导览型重写**:现行真身自写,细节链接子目录文档;不合并子文档内容,不做旧文增量补丁。
5. **提交方式**:分支 + PR(gh-proxy)。
6. **删减(第二轮拍板)**:
   - `plans/` 38 篇**全删**——执行态中间文件,功能均已上线;"为什么做"由 specs 承载,"怎么做"由 git log / PR 承载。
   - `specs/` 删 18 篇(15 篇过程型 + 3 篇边界:closed-loop-eval、open-eval、report-redesign),**留 7 篇** + 移入 3 件,见 §1。
   - **分析报告删 5 篇**:close 三份消融/badcase 分析、websearch-20rounds-report(纯逐轮报表)、web-meme-judge-experiment(实验总结)。
   - **movietags 前缀标签库 9 件全部保留**入 tags/(用户明确要求,推翻"无引用可删"倾向)。
7. **保留核实**:open-tag-model-prompt-examples.md 基准提交 2b5657d(PR #107,2026-12-18),其后 prompt 模板零改动,为现行文档,保留。
8. **open-tag-prompts/ 整目录删除**(用户拍板):目录内被 git 跟踪的仅 README + scoring/ 两个 system prompt 参考副本(无任何代码读取);模板/示例均为 .gitignore 的本地产物。连带一项一行代码修改:`settings.py` 的 `mtg_prompt_sample_dir` 默认值 `"docs/open-tag-prompts"` → `"data/prompt_samples"`——该配置是开放生成运行时的 prompt 采样**写目录**(`prompt_samples.py:44` 自建目录),不改则被删目录会在 docs/ 下复活且失去原 .gitignore 遮蔽;`data/*` 已被根 .gitignore 整体忽略,采样行为保持不变。
9. **引用处置(用户拍板:直接删除)**:代码注释/文档字符串中指向 docs 文档的引用一律**删除**,不重新指向。涉及:tests/test_closed_run_config.py:3(plans 引用)、.gitignore:1(注释中的 plans 路径)、parse.py/producer.py/scorer.py/tag_block.py/templates.py/tests/test_closed_scorer.py 中共 8 处 `docs/2026-12-14-...design.md` 片段、pipeline.py:3 的 `docs/table_design.md` 片段。**例外(功能性路径必须改指)**:scripts/测试实际读取的 movietags xlsx/xml 共 17 处改指 `docs/tags/`(删了代码就跑不通);settings.py:252 采样默认值改指 `data/prompt_samples`。
10. **README 简化(用户拍板:仅保留部署指南)**:保留一句话简介、快速启动(venv→迁移→启动→冒烟)、接真实模型、前端启动、生产部署指针(deploy/deploy.md),约 80 行;删除评测介绍、并发取消说明、环境变量全表(真身 `src/tagplatform/settings.py`,design.md 给指引)。保留段落内无 docs/ 链接(原 4 处 docs 链接均在被删段落)。

## 1. 终态文件映射

### 1.1 superpowers/specs/(终态 10 件)

| 文件 | 动作 |
|---|---|
| 2026-11-21-four-layer-refactor-design.md | 保留(现行架构分层) |
| 2026-12-10-closed-per-dir-recall-design.md | 保留(代码直引) |
| 2026-12-12-closed-empty-retry-frame-budget-design.md | 保留(代码直引) |
| 2026-12-12-closed-run-config-design.md | 保留(代码直引) |
| 2026-12-13-closed-v4-contract-design.md | 保留(代码直引+闭环契约) |
| 2026-12-17-websearch-v6-design.md | 保留(联网现行) |
| 2026-12-08-gaussvector-backend-design.md | 保留(边界拍板:留) |
| table_design.md(自根目录移入,保持原文件名) | git mv |
| experiment-archive.md + experiment-archive.schema.json(自根目录移入) | git mv |
| 2026-12-14-closed-scorer-refactor-design.md(自根目录移入,代码 8 处引用同步改路径) | git mv |
| 2026-12-19-docs-reorg-design.md(本文) | 新增;**PR 合并前按"plans 不留库"同口径删除本文件与 plan** |

specs 删除清单(18 篇):2026-10-31-intelligent-tag-platform-design、2026-11-20-closed-loop-eval-design、2026-11-20-eval-dataset-root-design、2026-11-21-eval-movie-badcase-view-design、2026-11-21-eval-run-lifecycle-design、2026-11-22-frontend-page-consolidation-design、2026-11-22-open-eval-design、2026-11-22-prompt-copy-centralization-design、2026-11-24-clear-reset-design、2026-11-26-closed-eval-funnel-design、2026-11-26-closed-eval-funnel-ui-design、2026-11-27-closed-eval-live-progress-design、2026-12-01-closed-report-redesign-design、2026-12-08-data-layer-refactor-design、2026-12-11-closed-confidence-switch-design、2026-12-14-eval-concurrent-runs-design、2026-12-14-eval-retry-failed-design、2026-12-16-ui-batch-closed-eval-generation-design。

> 注:第一轮选项描述误把 phase1-4 / v2-schema-switch 计入 specs 删单(实为 plans/ 文件);specs 实删以上述 18 篇为准。

### 1.2 superpowers/plans/ — 全删(38 篇)

### 1.3 open/(终态 6 文件)

| 文件 | 动作 |
|---|---|
| open-tag-generation.md | git mv(根 → open/) |
| open-film-reference-evaluation.md | git mv |
| open-tag-model-prompt-examples.md | git mv |
| open-tag-quality-evaluation.md | git mv |
| websearch-全链路报文实录-tt0068646.md | git mv(报文教学实录,非分析报告) |
| eval.md ← 原 eval.md §1-§3 + §5 + §6 | 新拆分 |

open-tag-prompts/ 整目录删除(拍板记录 §0.8;连带有 settings 默认值改指 data/prompt_samples)。

### 1.4 close/(终态 1 文件)

| 文件 | 动作 |
|---|---|
| eval.md ← 原 eval.md §4 + §6 | 新拆分 |
| closed-eval-ablation-badcase-analysis-2026-12.md | 删除 |
| multidir-closed-eval-analysis-report(12.15).md | 删除 |
| new-closed-eval-analysis-report.md | 删除 |

### 1.5 tags/(终态 9 件)

movietags.xlsx、movietags-emotion.xlsx、movietags-gyt360.xlsx、movietags-gyt360-qr1.xlsx、movietags-movielens.xlsx、movietags-online.xlsx、movietags-qr1.xlsx、movietags-template.xlsx、movietags-template.xml —— 全部 git mv(根 → tags/)。

### 1.6 删除清单汇总(连同 §1.1/§1.2/§1.4 之外)

tag-library-json.md、movietags-converted.xlsx、movietags-converted.xml、websearch-20rounds-report.md、web-meme-judge-experiment.md、open-tag-prompts/(整目录)。

### 1.7 根目录与仓库根

- docs/ 根仅 `design.md`(全新撰写,见 §3)。
- 仓库根 `README.md` 按 §0.10 简化为部署指南形态。

## 2. eval.md 拆分规格

- `open/eval.md`:原 §1(一致性)、§2(消融)、§3(目录归属排序)、§5(开放评测口径)+ §6(三条通用纪律)。文首说明本篇覆盖开放侧口径,闭环侧见 `../close/eval.md`。原指向 open-tag-generation.md / open-film-reference-evaluation.md 的链接改同目录相对路径。
- `close/eval.md`:原 §4(闭环排序 θ×K×N、实时进度 live.json、漏斗追踪)+ §6(三条通用纪律)。文首说明闭环口径,开放侧见 `../open/eval.md`。
- §6 三条通用纪律两侧都放(仅 3 条,各自自洽;用户已拍板接受复制)。
- 只搬运正文与修链接,不改写口径内容。

## 3. 新 design.md 大纲(导览型,约 300 行)

1. **平台定位与建设目标**(承旧 design.md 精神,更新至现状:开放生成/闭环打标/联网搜索三模式 + 评测体系)
2. **总体架构**(four-layer 重构后的分层;FastAPI + SQLite/GaussVector;React+AntD 前端;链接 four-layer spec)
3. **标签库与治理**(目录/标签模型、Excel 导入、归一治理;链接 tags/ 与 table_design)
4. **开放生成管线**(三级目录生成、联网搜索 v6、相似影片参考;链接 open/ 各篇)
5. **闭环打标管线**(召回→门控→v5 scorer→选择;链接 v4-contract / per-dir-recall / frame-budget / run-config / 12-14 scorer 设计稿)
6. **评测体系**(开放侧口径 → open/eval.md;闭环侧口径 → close/eval.md;实验存档规范 → experiment-archive)
7. **存储**(现行真身 alembic 迁移;历史设计 → specs/table_design.md;GaussVector → gaussvector spec)
8. **文档地图**(四子目录索引;注明 plans 为执行态工件不入库,git 历史可查)

写作依据:README.md、旧 design.md、four-layer spec、各保留 spec;不虚构未在现行文档/代码中出现的细节。

## 4. 引用与链接修复清单(按 §0.9 口径:注释类引用删除,功能性路径改指)

1. **删除引用**(注释/文档字符串中指向 docs 文档的指针,去悬空 §x 指代、保留语句其余部分):
   - tests/test_closed_run_config.py:3(plans/2026-12-12-closed-run-config.md)
   - .gitignore:1(注释内 plans/2026-10-31-phase1-data-foundation.md 路径)
   - parse.py:7、parse.py:196、producer.py:117、scorer.py:3/281/430、capabilities/prompts/templates.py:49、tag_block.py:9、tests/test_closed_scorer.py:3 中 `docs/2026-12-14-closed-scorer-refactor-design.md` 片段
   - services/tags/governance/pipeline.py:3 的 `docs/table_design.md §2.1/§8` 片段
   - README 被删段落自带的 4 处 docs 链接随简化一并消失
2. **改指新路径**(功能性,删了跑不通):
   - `docs/movietags-template.xlsx`(9)/`movietags-template.xml`(3)/`movietags-qr1.xlsx`(3)/`movietags-online.xlsx`(3)/`movietags-gyt360-qr1.xlsx`(2)→ `docs/tags/…`
   - settings.py:252 采样默认值 → `"data/prompt_samples"`(拍板记录 §0.8)
3. **README 简化**(§0.10 形态:简介+快速启动+接真实模型+前端启动+生产部署指针,删评测介绍/并发取消/环境变量全表)。
4. **保留文档互链**:移入子目录后,`../src/...`、`../alembic/...` 改 `../../...`;指向被删文档的链接清掉或改指现存文档(逐链接审计,以 grep 全仓收尾)。

## 5. 验证

1. `grep -rn "docs/movietags-\|docs/eval.md\|docs/table_design\|docs/2026-12-14\|docs/open-tag\|docs/experiment-archive\|docs/websearch\|docs/web-meme\|docs/tag-library\|superpowers/plans\|docs/closed-eval\|docs/multidir\|docs/new-closed" src tests scripts README.md deploy .gitignore` 零命中(movietags 仅允许 `docs/tags/` 前缀)。
2. 全量测试套件(pytest -n auto,约 29s 基线)通过。
3. 保留文档内 markdown 链接目标逐一存在(脚本核对)。

## 6. 执行顺序

1. git mv 搬迁(保留历史)→ 2. 删除(失效 + plans + 18 specs + 5 报告 + open-tag-prompts)→ 3. eval.md 拆分 → 4. 引用与链接修复 + settings 改值 → 5. README 简化 → 6. 撰写 design.md → 7. 跑测试与链接核对 → 8. 提交(设计稿先行,随后实现提交)→ 9. gh-proxy 建 PR → 10. 合并前删除本文与本轮 plan(执行态工件口径)。

## 7. 非目标

- 不改任何保留文档的实质内容(仅拆分搬运与链接修正)。
- 不动 src/、data/、deploy/ 结构与 alembic 迁移。
- 不处理 docs/ 之外的历史产物(如 data/MovieTags/gt 本地化口径不变)。
