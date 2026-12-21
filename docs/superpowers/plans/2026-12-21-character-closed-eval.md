# 角色级闭环评测改造实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 闭环评测支持角色级 GT 数据集，评测单元下沉为「影片 × 角色」（characters[] 表序前 10），复用场景级（PR #117）已落地的泛化层，前端 Segmented 扩三段位。

**Architecture:** dataset.py 三形制 GT（content/scene/character 表头互斥）；scene_report 内部按 `target_type` 参数化泛化（公开名不变，场景行为零变化）；`character_report.py` 薄壳模块复用泛化核；service 起跑校验加角色专属规则（GT 只标表序前 10、越权拒绝）；orchestration/前端镜像场景级端点与 Segmented 三段位。角色级不加 `eval_character_ids` 过滤（producer 角色池恒表序前 10，GT 前 10 约束使成本天然对齐）。

**Tech Stack:** Python 3.11（纯标准库指标层）、pytest、FastAPI、React + antd + vitest。

**Spec:** `docs/superpowers/specs/character-level-closed-eval-refactor.md`（2026-12-20 拍板定稿）

## Global Constraints

- 分层红线：`character_report.py` 不 import fastapi、零 DB；service 干跑循环零 DB。
- None≠0 纪律贯穿（与场景级同款）。
- 生产链零变化红线：producer 角色池恒 `content.characters[]` 表序前 10（`_MAX_SCORING_CHARACTERS`），本计划不改 producer。
- 场景级行为零变化：Task 2 是纯重构——`assemble_scene_report`/`scene_summaries`/`scene_detail` 公开签名与行为逐字节不变，场景既有测试为守护面。
- 老 run 兼容：无 `evaluation_scope` → 内容级；schema 2 门照旧。
- GT 文件不入 git；`scripts/` 不配 pytest。
- 前端门禁 `tsc -b`（`npm run build`）；测试命令 `PYTHONPATH=src .venv/bin/python -m pytest`。
- 已知存量失败（与计划无关勿追）：前端 App.test.tsx / OpenEval.test.tsx 开放页 2 用例。

## Review Focus

1. **GT 表序前 10 越权拒绝**：GT 声明 `characters[]` 表序 10 之外的角色 → 起跑拒绝（结构性 no_output 会把打标质量测成角色选择质量）。测试：Task 4 越权用例（列出越权 (movieId, characterId) 全集）。
2. **character universe 粒度口径**：universe = GT 标签 ∩ 库 character 粒度标签——content/scene 粒度标签混入会使相关集虚增。测试：Task 4 universe 口径断言（混合粒度库夹具）。
3. **复合键归因 target_type="character"**：scene 实例的 kept 不得掩护 character 实例的 unrecalled/m_cap。测试：Task 3 干扰模式用例（他粒度 kept × 本粒度 unrecalled/m_cap 四桶）。
4. **_read_summary 三形制门**：character schema 3 报告 → 四键；scene schema 3 不受影响；schema 2 照旧。测试：Task 4 三门用例。
5. **Segmented 三段位分组**：character 行只进角色 tab（徽标计数、老 run 归内容级、场景行不进角色表）。测试：Task 7 分组用例。

---

### Task 1: dataset.py 角色级 GT 数据层

**Files:**
- Modify: `src/tagplatform/services/eval/dataset.py`
- Test: `tests/test_closed_eval.py`（数据集扫描节，仿 `_write_scene_gt` 夹具加 `_write_character_gt`）

**Interfaces:**
- Produces:
  - `CHARACTER_GT_HEADER = ["movieId", "characterId", "tagId", "relevance"]`
  - `load_character_gt_file(gt_path: str) -> dict[str, dict[str, dict[str, float]]]`（三层嵌套 tt→characterId→tag→score；畸形 ValueError；后写覆盖；`_CHARACTER_GT_CACHE` 同款 (path, mtime+size)）
  - `scan_character_datasets(root: str) -> list[DatasetInfo]`（scope="character"，n_characters=Σ 每片角色数，n_tags 去重）
  - `character_movie_entries(root: str, dataset_id: str) -> list[dict[str, str]]`
  - `DatasetInfo` 新字段 `n_characters: int | None = None`
  - `gt_scope` 扩三形制：`CHARACTER_GT_HEADER` → "character"（scene 分支先判——两 4 列表头仅第二列不同）

- [ ] **Step 1: 写失败测试**（仿场景节：`test_scan_character_datasets`——scope/n_characters/n_tags/usable 断言、后写覆盖、畸形跳过；`test_gt_scope_header_dispatch` 扩 character 分支断言；character_movie_entries 标题断言）
- [ ] **Step 2: 跑测试确认失败**（ImportError）
- [ ] **Step 3: 实现**——逐行镜像 `load_scene_gt_file`/`scan_scene_datasets`/`scene_movie_entries`（场景版在 dataset.py:479-569）；`gt_scope` 加 character 分支（scene 判断在前）；`__all__` 补四个名字
- [ ] **Step 4: 跑测试确认通过**：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py -v`
- [ ] **Step 5: Commit** `评测数据层：character GT 四列读取、scan_character_datasets 扫描与 gt_scope 三形制判别`

---

### Task 2: scene_report 最小泛化（纯重构，场景零变化）

**Files:**
- Modify: `src/tagplatform/services/eval/scene_report.py`
- Modify: `src/tagplatform/services/eval/service.py`、`src/tagplatform/orchestration/eval.py`（常量名迁移）
- Test: `tests/test_scene_report.py`（零改动——本任务守护面）；`tests/test_api_eval.py`（常量引用改名）

**Interfaces:**
- Produces:
  - 常量 MOUNT 化：`MOUNT_SCHEMA_VERSION = 3`、`MOUNT_THETAS = (0.5, 0.8, 1.0)`、`MOUNT_KS = (1, 2)`、`MOUNT_TOP_K = 2`、`MOUNT_PRIMARY_THETA = 0.8`、`MOUNT_PRIMARY_K = 2`；scene_report 保留 `SCENE_* = MOUNT_*` 别名导出（兼容旧引用，docstring 注明两者同物）
  - `_assemble_mount_report(results, gt, universe, *, thetas, ks, random_pool_size, meta, target_type, evaluation_scope, report_title, csv_section)`——现 `assemble_scene_report` 函数体原样迁入（`_scene_samples` 的 ranked 过滤、report["evaluation_scope"]、metrics.csv section 值改用形参）；`assemble_scene_report` 变薄壳（传 scene 四参）；`render_scene_report_md` → `_render_mount_md(report, title)`（标题形参化，`write_scene_report` 薄壳）
  - `_scene_samples(..., target_type: str = "scene")`、`_outcome_by_mount(trace, target_id, target_type: str = "scene")`——形参带缺省，场景调用点零改动
- Consumes: 现有 `assemble_scene_report`（service.py:1575）、`SCENE_THETAS/SCENE_KS`（service.py:103-107、orchestration/eval.py:110,1398-1401）

- [ ] **Step 1: 确认守护面就绪**——跑 `PYTHONPATH=src .venv/bin/python -m pytest tests/test_scene_report.py tests/test_api_eval.py tests/test_closed_eval.py -q` 全绿后才开始
- [ ] **Step 2: 泛化实现**（常量 MOUNT 化 + 别名、`_assemble_mount_report`/`_render_mount_md` 抽取、两个 target_type 形参）；service/orchestration 的 SCENE_* 引用改 MOUNT_*（`SCENE_THETAS` 2 处、`SCENE_KS` 2 处）
- [ ] **Step 3: 回归确认**：同 Step 1 命令全绿（场景行为逐字节不变的证据）
- [ ] **Step 4: Commit** `场景报告泛化：mount 核抽出与常量 MOUNT 化（场景公开面零变化）`

---

### Task 3: character_report 薄壳模块

**Files:**
- Create: `src/tagplatform/services/eval/character_report.py`
- Test: `tests/test_character_report.py`（新建，仿 tests/test_scene_report.py 手法：`_movie`/`_prow` 行带 target_type="character"、target_id=character_id）

**Interfaces:**
- Consumes: Task 2 `_assemble_mount_report`/`_render_mount_md`/`_scene_samples(target_type=...)`/`_outcome_by_mount(trace, target_id, target_type)`/`_scene_gt_space`/`_eligible`、`_lost_at`/`funnel_counts`（movie_breakdown）、`random_precision_recall`（closed_ranking）、`_dump_json`/`NOTE_SILVER`/`BANNER_PARTIAL`（report）
- Produces:
  - `assemble_character_report(results, character_gt, tag_universe, *, thetas=MOUNT_THETAS, ks=MOUNT_KS, random_pool_size=None, meta) -> dict`——薄壳：evaluation_scope="character"、target_type="character"、report_title="角色级闭环评测报告"、csv_section="character"
  - `render_character_report_md(report)` / `write_character_report(run_dir, report)`（薄壳同上）
  - `character_summaries(rows, character_library_ids, *, theta=0.8, k=2) -> dict`——行字段与 scene_summaries 同 11 键（scene_id→character_id），排序同款；失败片行 ok=False 指标 None；hit_at_k 布尔
  - `character_detail(rows, tt, character_id, library_ids, library_names, *, theta=0.8, k=2, content=None) -> dict | None`——五区（character: character_id/name/description 来自 `content.content.characters[]`；top/misses/out_of_space/trace）；归因走 `_outcome_by_mount(trace, character_id, target_type="character")`；未知 character_id → None
- [ ] **Step 1: 写失败测试**——核心用例（命名即断言）：`test_character_top2_and_cross_character_no_dedup`（同标签跨角色不去重 + 超 2 截断）、`test_character_no_output_zero`、`test_character_invalid_excluded`、`test_character_mount_attribution_interference`（**Review Focus 3**：scene_001 实例 kept 不掩护 char_001 同标签 unrecalled；另一 scene kept 不掩盖 char 的 m_cap——四桶 + None 全钉）、`test_character_detail_five_sections`（含 name/description 上屏）、`test_character_md_and_csv_written`（section="character"）、`test_character_baselines_present`（random_pool_size 语义同场景）
- [ ] **Step 2: 跑测试确认失败**（模块不存在）
- [ ] **Step 3: 实现**——薄壳 + character 专属组装（detail 的 meta 区从 `content.content.characters[]` 提取；summaries/detail 主体镜像 scene 版但 ranked 过滤 `target_type=="character"`、gt 空间/资格域同 `_scene_gt_space`/`_eligible` 逻辑）
- [ ] **Step 4: 跑测试确认通过** + 场景回归（`tests/test_scene_report.py` 全绿）
- [ ] **Step 5: Commit** `角色级报告：character_report 薄壳模块（mount 核复用 + 复合键归因）`

---

### Task 4: service.py 角色级接入

**Files:**
- Modify: `src/tagplatform/services/eval/service.py`（start 分派段 ~:489-603、meta 段 ~:735-747、_write_artifacts ~:1569、_read_summary schema 3 门）
- Modify: `tests/eval_fixture.py`（加 `_CHARACTER_EVAL_DIRS/_CHARACTER_EVAL_TAGS` + `_character_eval_library()`，目录 applicable_scope="character"）
- Test: `tests/test_closed_eval.py`（service 节）

**Interfaces:**
- Consumes: Task 1 `gt_scope`/`load_character_gt_file`、Task 3 `assemble_character_report`/`write_character_report`、Task 2 `MOUNT_THETAS/MOUNT_KS`
- Produces:
  - 搭配规则：character GT ↔ `config.target_scopes == ("character",)` 双向拒绝（400，文案同场景款「搭配」）
  - character run：universe = GT 标签 ∩ 库 character 粒度标签（零交集 400）；**表序前 10 越权拒绝**——GT characterId 必须在该片 `content.content.characters[:10]` 的 character_id 集内，越权 (movieId, characterId) 全集 + 「角色超出表序前 10」文案拒绝（Review Focus 1）；每部选中影片至少一个 GT 角色通过该检查
  - meta：`evaluation_scope="character"`、dataset 增 n_rows/n_movies/n_characters
  - worker：不传 eval_scene_ids（None——角色池恒表序前 10，无过滤）
  - 终态：character → `assemble_character_report + write_character_report`（random_pool_size = 库 character 粒度标签数）、跳过 breakdown
  - `_read_summary` schema 3 门：`evaluation_scope in ("scene", "character")` → 四键（scene 行为不变）
- [ ] **Step 1: 写失败测试**（仿场景 service 用例）：`test_closed_character_run_end_to_end`（schema 3、meta n_characters、raw gt 嵌套、随机池留痕）、`test_closed_character_gt_scope_mismatch_rejected`、`test_closed_character_gt_beyond_top10_rejected`（GT 声明 characters[11] → 400 含越权明细；表序前 10 夹具至少 11 个角色——content.json 模板 characters 数组扩充）、`test_read_summary_character_gate`（character schema 3 → p2 四键；scene schema 3 → 仍 scene 口径；schema 2 → 全 None）
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 实现**（六处接线，镜像场景版：分派/校验/universe/越权/meta/终态/摘要门；`random_pool_size` 同场景款从 `job.context.library` 算 character 粒度标签数）
- [ ] **Step 4: 跑测试确认通过** + 全量回归（`tests/ -q` 零新失败）
- [ ] **Step 5: Commit** `闭环 service：角色级起跑校验（表序前 10 越权拒绝）/终态落盘/摘要三形制门`

---

### Task 5: orchestration + router 角色级读侧

**Files:**
- Modify: `src/tagplatform/orchestration/eval.py`（DatasetInfoOut、list_datasets 三合并、`_dataset_or_404` 三扫描、`_character_run_read`/`_character_library_parts`/`_character_universe`/`_character_content` 仿 scene 四件、两个编排函数）、`src/tagplatform/api/routers/eval.py`（两个 GET 端点）
- Modify: `src/tagplatform/services/eval/scene_report.py`（`_outcome_by_mount` 若 Task 2 未加形参则此处补）
- Test: `tests/test_api_eval.py`

**Interfaces:**
- Produces:
  - `DatasetInfoOut.n_characters: int | None = None`；`list_datasets` = 三扫描合并按 id 排序
  - `GET /runs/{run_id}/characters?theta=0.8` → `character_summaries`（404 未知 run / 400 非 character run「该 run 不是角色级评测」/200）
  - `GET /runs/{run_id}/movies/{tt}/characters/{character_id}` → `character_detail`（meta 从 meta.dataset.root 现读 content.json，容错 None）
  - theta 档位校验文案：「theta 需为场景档位之一」→「theta 需为挂载档位之一」（scene 端点共用该函数则一并改）
- [ ] **Step 1: 写失败测试**（仿场景端点用例：/characters 行手算对齐、明细五区、content run 400、未知 404；`_dataset_or_404` 三扫描断言并入既有 `test_dataset_or_404_resolves_scene_dataset` 改名扩 character）
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 实现**（镜像场景四件套 + 两端点；theta 校验文案改挂载档位）
- [ ] **Step 4: 跑测试确认通过**（`tests/test_api_eval.py -v` 零回归）
- [ ] **Step 5: Commit** `角色读侧：/characters 摘要与明细端点、数据集列表三扫描合并`

---

### Task 6: 前端 API 层

**Files:**
- Modify: `frontend/src/api/eval.ts`

**Interfaces:**
- Produces:
  - `DatasetInfo` 增 `n_characters: number | null`
  - `CharacterSummaryRow`（11 键，character_id 替代 scene_id）/`CharacterSummaryPayload`/`CharacterDetailPayload`（镜像 character_summaries/detail）
  - `listRunCharacters(runId, theta?)` / `getRunCharacterDetail(runId, tt, characterId)`
- [ ] **Step 1: 实现类型与两个 fetcher**（镜像场景七件套；复用 EvidenceItem/OutOfSpaceTag/FunnelCounts/TraceCandidate）
- [ ] **Step 2: 验证**：`cd frontend && npm run build` 零错误 + `npx vitest run src/api` 无回归
- [ ] **Step 3: Commit** `前端 API：角色级读侧类型与 fetcher、数据集 n_characters`

---

### Task 7: 前端 Segmented 三段位 + 数据集联动

**Files:**
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx`
- Test: `frontend/src/pages/closed-eval/ClosedEval.test.tsx`

**Interfaces:**
- Consumes: Task 6 类型/fetcher、Task 5 DatasetInfoOut.n_characters
- Produces:
  - `historyScope` 类型扩 `'content' | 'scene' | 'character'`；分组 memo 三向（老 run 归内容级）；Segmented options 三项（徽标计数）
  - `characterMetricColumns`（P@2(θ0.8)/R@2(θ0.8)/nDCG@2/HitRate@2——与场景列同名但挂 character 行数据，列定义复用即可：提取 `mountMetricColumns` 供 scene/character 两表共用）
  - 选中 character 数据集 → targetScopes 锁 ["character"]（复用 sceneLocked 机制泛化为 scopeLocked）+ 提示「该数据集包含 N 个参与评测角色」；切回内容级恢复
  - 角色段位空态 Empty 引导「暂无角色级评测——起跑时选择角色级数据集即产生角色级评测」
- [ ] **Step 1: 写失败测试**（三段位分组：character 行只进角色 tab；内容表无场景/角色列；徽标计数三段；空态文案；数据集联动锁定/恢复双向；直选标签仍在内容 tab 状态列）
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 实现**（sceneLocked 泛化为按 dataset scope 计算；Segmented 三项；列组复用）
- [ ] **Step 4: 跑测试确认通过** + 全量前端门禁（`npx vitest run && npm run build`；2 个存量开放页失败除外零新失败）
- [ ] **Step 5: Commit** `闭环历史：Segmented 三段位（内容级/场景级/角色级）与数据集 scope 联动扩展`

---

### Task 8: 前端角色级报告视图泛化

**Files:**
- Modify: `frontend/src/components/ClosedEvalSceneReport.tsx` → 泛化为 `ClosedEvalUnitReport`（保留文件名或新文件均可——实现者按改动面择小者，公开导出名二选一钉死）
- Modify: `frontend/src/components/ClosedEvalSceneTable.tsx` → 同上泛化 `ClosedEvalUnitTable`
- Modify: `frontend/src/components/ClosedEvalReport.tsx`（分发扩 'character'）
- Modify: `frontend/src/api/eval.ts`（若 Task 6 命名与组件消费不一致，此处对齐）
- Test: `frontend/src/components/ClosedEvalSceneReport.test.tsx`（迁移为双 scope 用例）+ `ClosedEvalReport.test.tsx`（character 分发用例）

**Interfaces:**
- Consumes: Task 6 `listRunCharacters/getRunCharacterDetail/CharacterDetailPayload`、SceneReport 类型（schema 3 形状同构——evaluation_scope/网格/核算/基线逐字段一致，类型复用）
- Produces:
  - 报告视图组件带 `scope: 'scene' | 'character'` prop：内部按 scope 切 fetcher（listRunScenes/listRunCharacters）、明细 fetcher、unit id 字段名（scene_id/character_id）、空态与标题词（场景级/角色级）；KPI/核算/基线/双宏/诊断表列定义两 scope 完全同构（复用）
  - `ClosedEvalReport` 分发：evaluation_scope==='character' → 视图组件（scope='character'）
- [ ] **Step 1: 写失败测试**——scene 既有用例迁移（scope='scene' 断言不变）+ character 用例：分发（character 报告 → 视图组件挂载、内容级基线节不出现）、抽屉 character meta（name/description 上屏）、诊断表行渲染
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 实现**（scene 组件体参数化；antd v6 Modal 关闭态冻结坑规避——抽屉断言全程保持打开，见 memory frontend-test-gotchas）
- [ ] **Step 4: 跑测试确认通过** + 全量前端门禁
- [ ] **Step 5: Commit** `前端角色报告：scene 组件泛化为 mount 视图（scope 参数化），分发扩三形`

---

### Task 9: 角色种子 GT 预标脚本

**Files:**
- Create: `scripts/seed_character_gt.py`
- Reference: `scripts/seed_scene_gt.py`（逐段仿写：CLI/断点续跑/解析重试/notes 并行/`--dry-run`）

**Interfaces:**
- Produces: 四列草稿 CSV（`movieId,characterId,tagId,relevance` relevance 恒 1.0）+ notes JSON；候选清单 = `docs/tags/movietags-gyt360-character.xlsx` 51 个角色标签（tag_id+名称+描述）；**锚点约束 = 每片 `content.content.characters[]` 表序前 10**（与 GT 规范一致，prompt 只给前 10 角色的 name+description 材料）；`--root/--library/--movies/--output/--dry-run`
- [ ] **Step 1: 实现脚本**（路径相对仓库根；不跑平台打标链路）
- [ ] **Step 2: 冒烟**——真实 LLM 2 部片或 `--dry-run` 降级（同场景版授权）；产物落 `data/scene-gt-smoke/../character-gt-smoke/gt/`（影子根只读规避同款）
- [ ] **Step 3: Commit** `种子 GT：角色级 LLM 预标脚本（表序前 10 锚点）`

---

### Task 10: 示例 GT 制作与端到端示例 run

**Files:**
- Create（不入 git）: `data/character-gt-smoke/gt/character-seed-demo.csv`
- Modify（验证用）: 无代码改动——service 重启 + 起跑验证

**Interfaces:**
- Consumes: Task 4 service、Task 5 端点、Task 8 脚本、Segmented 前端（Task 7）
- [ ] **Step 1: 示例 GT**——预标草稿复制为 `character-seed-demo.csv`（明确 demo 口径、未复核）；验证 `scan_character_datasets` 识别（scope="character"、n_characters 计数）
- [ ] **Step 2: 重启服务**（restart-service 技能：dist 重建 + pidfile kill/start + 三探活）
- [ ] **Step 3: 起跑示例 run**——`POST /eval/closed/runs`：dataset="character-seed-demo"、mode all、角色库 xlsx、`target_scopes=["character"]`、dataset_root 指向角色影子根；等终态
- [ ] **Step 4: 验证报告**——schema 3、evaluation_scope="character"、随机基线 P_random ≈ r/51（抽样池修复语义）；`/characters` 摘要与明细抽查；前端 Segmented 角色段位出现该 run（构建产物已更新，UI 断言由测试覆盖）
- [ ] **Step 5: Commit**（如有示例过程发现的小修；示例 GT 本身不入 git）

---

## 收尾验收（对应 spec §10）

1. 内容级/场景级既有 run 报告与行为不变（Task 2 纯重构守护 + 全量回归）。
2. 角色级每个计分样本可追溯 (movieId, characterId)（Task 3 label 契约）。
3. 每角色最多 2 条产出参与计分；同标签跨角色不去重（Task 3）。
4. GT 表序前 10 越权起跑拒绝（Task 4）。
5. 前端三段位 Segmented 分组正确、徽标计数、空态引导（Task 7）。
6. 示例 run 全链路成功并产出角色级报告（Task 9）。
