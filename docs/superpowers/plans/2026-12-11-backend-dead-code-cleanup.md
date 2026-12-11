# 后端死代码与仅测试消费代码清理（阶段 A）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 删除后端已验证的死代码与仅测试消费的抽象（裁定③），修好 2 个预存失败测试，让全套 pytest 保持绿。

**Architecture:** 纯删除 + 文档语义搬迁，行为零变更。每任务独立可测、独立提交；不合并基类（裁定①）、不动 filtering（裁定②）、不动前端（裁定⑤，另有计划）。

**Tech Stack:** Python 3.11 / FastAPI / pytest（运行方式：`PYTHONPATH=src .venv/bin/python -m pytest`）

**Spec:** 冗余分析报告（2026-12-10 五代理分析 + 人工抽查验证）；用户裁定 2026-12-11：①不合并 eval 运行器基类 ②filtering 保持现状 ③删除仅测试消费的代码 ④测试激进收缩（另立计划）⑤前端排后端之后。

## Global Constraints

- pytest 一律用 `PYTHONPATH=src .venv/bin/python -m pytest`（worktree 陷阱见项目记忆）。
- 分层红线 §9.4：capabilities 层不得 import fastapi；orchestration 不得 import api。删除时不得引入新跨层 import。
- **保留 `POST /api/v1/tags/import`**（docs/tag-library-json.md 文档化端点；数据层 spec 2026-12-08 规定"保留一个同步导入端点"）。删除的是无文档的 `POST /api/v1/imports`。
- 每个任务一个 commit；删除前先 grep 全仓（src tests scripts docs）确认零引用。
- λ 边界 29 档种子（test_generation_closed.py:303-316）勿动。
- eval 域 DB 零写入红线不变（本计划不碰写库路径）。

## Review Focus

- 删符号后残留 import/docstring 引用导致 ImportError 或陈旧文档 → 每任务带 grep 步骤与 docstring 清理清单。
- 测试 helper（如 `build_xlsx`）被"删除的测试"与"保留的测试"共用 → 删测试后跑整文件确认 helper 去留。
- `/tags/import` 与 `/imports` 混淆误删文档化端点 → Task 7 后跑 test_api_tags.py 全绿。
- 删 Protocol 后丢失事务语义文档（flush/commit 口径） → Task 6 必须把语义并入 Sql 实现类 docstring。
- 动态引用（字符串 getattr）漏检 → grep 范围含 scripts/ 与 docs/。

---

### Task 1: 修 2 个预存失败测试，建立绿基线

**Files:**
- Modify: `tests/test_api_eval.py:884-894`（test_movies_run_dir_guard）、`tests/test_api_eval.py:1131-1147`（test_llm_raw_guards）

**Interfaces:**
- Consumes: 现生产 404 文案（orchestration/eval.py:579 `该 run 无单片明细（未完成或产物缺失）`、:850-861 `该 run 无此影片的原始输出`）
- Produces: 绿基线，后续任务的回归标尺

- [ ] **Step 1: 修 test_movies_run_dir_guard 断言**

892-894 三处 `"不存在" in r.json()["detail"]` 改为 `"单片明细" in r.json()["detail"]`；docstring 中「断言 detail 含『不存在』」改为「含『单片明细』」。（`..%5Cescape`/`C:%5CWindows%5Ctemp` 在 Linux 是单段目录名，走 rows 回落 404 分支，文案是"无单片明细"——404 语义正确，测试文案过期，d15b314 后未跟上。）

- [ ] **Step 2: 修 test_llm_raw_guards 断言**

1143 行 run 越界断言 `"原始输出" in r.json()["detail"]` 改为 `"单片明细" in r.json()["detail"]`（该路径先过 _movies_read 抬 404）；r2/r3 的"原始输出"断言保持不变（tt 白名单/不在行的 404 文案仍是"原始输出"）。

- [ ] **Step 3: 验证**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -q`
Expected: 全部 PASS（0 failed）

- [ ] **Step 4: Commit**

`git add tests/test_api_eval.py && git commit -m "test(eval): 修复 movies/llm-raw 守卫用例的过期文案断言"`

### Task 1b: registry mtg 组补齐 4 常量（计划修订，Ruling 1）

**Files:**
- Modify: `src/tagplatform/capabilities/prompts/registry.py:15-19,56-72`

**Interfaces:**
- Consumes: `tagplatform.capabilities.prompts.mtg` 中已存在但 registry 未收录的 4 个公开常量：`BATCH_FILM_GENERATION_RULES`、`BATCH_GENERATION_OUTPUT`、`BATCH_SCENE_GENERATION_RULES`、`SEMANTIC_DEDUP_PROMPT`
- Produces: `list_prompt_registry()` 的 mtg 组收录全部 mtg 公开常量（test_registry_covers_all_central_constants 由红转绿）

- [ ] **Step 1: 补 import 与条目**

registry.py 的 mtg import 块加 4 个常量；mtg 组 items 各加一条 `{"name": ..., "text": ...}`（BATCH_SCENE_GENERATION_RULES 放 SCENE_GENERATION_TEMPLATE 之后、BATCH_FILM_GENERATION_RULES 放 FILM_GENERATION_TEMPLATE 之后、BATCH_GENERATION_OUTPUT 与 SEMANTIC_DEDUP_PROMPT 放组尾；测试按集合比较，顺序不严格）。

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_prompts.py -q`
Expected: PASS（原红用例转绿）
Commit: `fix(prompts): registry 补齐 mtg 批量生成与语义去重四常量`

### Task 2: settings 死配置 + api/schemas.py + vectors.search_similar

**Files:**
- Modify: `src/tagplatform/settings.py:202-210`
- Delete: `src/tagplatform/api/schemas.py`
- Modify: `src/tagplatform/capabilities/vectors.py:26-45`、`tests/test_vectors.py`

**Interfaces:**
- Produces: 无（纯删除；`UtcDatetime` 的正典源在 orchestration/_shared，不受影响）

- [ ] **Step 1: grep 确认零引用**

Run: `grep -rn "asset_frames\|asset_workers\|asset_dialogue_limit\|asset_infer" src tests scripts .env.example`（仅 settings.py 定义处）；`grep -rn "api\.schemas" src tests scripts`（零命中）；`grep -rn "search_similar" src tests scripts`（仅定义 + test_vectors.py）

- [ ] **Step 2: 删除**

settings.py 删 4 个字段及其注释（202-210，保留 movie_asset_root/movie_asset_extra_roots）；删 api/schemas.py 整文件；vectors.py 删 search_similar（26-45）。

- [ ] **Step 3: 改 test_vectors.py**

删除 search_similar import 与 test_vector_roundtrip_and_search 中的 search 断言段，保留往返断言，测试改名 `test_vector_roundtrip`。

- [ ] **Step 4: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_vectors.py tests/test_settings_refs.py tests/test_api_config.py -q`
Expected: PASS
Commit: `refactor: 删除阶段5残留死配置、api/schemas 死re-export 与 search_similar 死函数`

### Task 2b: test_search_movie_memes 懒导入 openai（计划修订，Ruling 3）

**Files:**
- Modify: `tests/test_search_movie_memes.py:6,53`

**Interfaces:**
- Produces: 全套 pytest 在收集期不再污染 sys.modules——test_llm_client.py::test_openai_lazy_import_red_line 全套运行下也通过（基线最后一红转绿）

- [ ] **Step 1: 顶层 import 下沉到函数内**

删 :6 的顶层 `import openai`；在 :53 所在测试函数体内（monkeypatch.setattr(openai, "OpenAI", ...) 之前）加局部 `import openai`。

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_search_movie_memes.py tests/test_llm_client.py -q && PYTHONPATH=src .venv/bin/python -m pytest tests/ -q | tail -3`
Expected: 两文件 PASS；全套 0 failed
Commit: `test(movie_memes): 顶层 openai import 下沉为函数内懒导入，修复全套收集期污染`

### Task 2c: 红线用例与运行顺序解耦（计划修订，Ruling 4）

**Files:**
- Modify: `tests/test_llm_client.py:106-112`

**Interfaces:**
- Produces: test_openai_lazy_import_red_line 断言口径 = 「本用例内代码路径不触发 openai 导入」，与用例运行顺序解耦；全套 0 failed 达成

- [ ] **Step 1: 改断言口径**

用例开头 `saved = sys.modules.pop("openai", None)`，将既有三行调用与 `assert "openai" not in sys.modules` 包进 `try:`，`finally:` 里 `if saved is not None: sys.modules["openai"] = saved` 恢复。docstring 补一句「先摘除再断言：若此前用例已真实触发过生产懒导入（如 web binding 重试路径），不误伤本红线」。

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest "tests/test_generation_open.py::test_web_binding_retry_and_raw_response_audit" tests/test_llm_client.py -q && PYTHONPATH=src .venv/bin/python -m pytest tests/ -q 2>&1 | tail -2`
Expected: 最小复现 12 passed（原 1 failed 转绿）；全套 0 failed
Commit: `test(llm): 红线用例先摘除 openai 再断言，与用例运行顺序解耦`

### Task 3: prompts/assets.py 常量孤儿下线

**Files:**
- Delete: `src/tagplatform/capabilities/prompts/assets.py`
- Modify: `src/tagplatform/capabilities/prompts/registry.py:11-14,73-86`、`src/tagplatform/api/routers/prompts.py:48,76`、`tests/test_prompts.py:21,62,82`

**Interfaces:**
- Produces: `list_prompt_registry()` 返回三组（closed/mtg/open_review）

- [ ] **Step 1: 删除与收口**

删 assets.py；registry.py 删 import（11-14）与 assets 组（73-86），docstring「组序 closed → mtg → assets → open_review」改三组；routers/prompts.py 两处 docstring（RegistryGroupOut:48、端点:76）"closed/mtg/assets/open_review"、"四组" 改三组表述；test_prompts.py 删 assets import（:21）、expected 组（:62）、断言集合（:82）改 `{"closed", "mtg", "open_review"}`。

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_prompts.py -q`
Expected: PASS
Commit: `refactor(prompts): 下线已删媒体链的 assets 常量组`

### Task 4: adapters 注册表与适配器壳删除（裁定③）

**Files:**
- Delete: `src/tagplatform/capabilities/adapters/base.py`、`src/tagplatform/capabilities/adapters/platform.py`、`tests/test_adapters.py`
- Modify: `src/tagplatform/capabilities/adapters/__init__.py`、`src/tagplatform/capabilities/adapters/vision.py:61-71`、`tests/test_adapters_vision.py`

**Interfaces:**
- Produces: `to_content_json(up: UpstreamPayload) -> ContentJSON` 与 `parse_upstream(raw)` 保持不变（content_io.py:19 直连此路径，唯一生产入口）

- [ ] **Step 1: grep 确认**

`grep -rn "get_adapter\|list_adapters\|register_adapter\|PlatformAdapter\|VisionAdapter\|ContentAdapter" src tests scripts` → 仅 adapters 包自身 + test_adapters*.py（生产唯一 importer 是 content_io.py:19 的 to_content_json 直连）

- [ ] **Step 2: 删除**

删 base.py、platform.py、test_adapters.py；vision.py 删 VisionAdapter 类（61-71）；`adapters/__init__.py` 收成纯 docstring 模块（删全部 import/注册/__all__，说明包仅承载 vision 格式转换、直连 `adapters.vision.to_content_json`）。

- [ ] **Step 3: 改写 test_adapters_vision.py**

import 改为 `from tagplatform.capabilities.adapters.vision import to_content_json` + `from tagplatform.schemas.upstream import parse_upstream`（vision.py:39 的来源模块）；全文 `get_adapter("vision").adapt(X)` 机械替换为 `to_content_json(parse_upstream(X))`；删 docstring 注册表条目（:10）与注册表相关测试（如有）。

- [ ] **Step 4: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_adapters_vision.py tests/test_content_io.py tests/test_frames.py -q`
Expected: PASS
Commit: `refactor(adapters): 删除仅测试消费的注册表与适配器壳，直连纯函数`

### Task 5: tools 注册表删除（裁定③）

**Files:**
- Modify: `src/tagplatform/capabilities/tools/base.py:48-73`、`src/tagplatform/capabilities/tools/__init__.py:13-15,47-51`、`tests/test_tools.py:21-65`

**Interfaces:**
- Produces: `Tool` 协议、`ToolResult` 结构、BaiduSearchTool 及工厂全部保持不变（生产经工厂直连）

- [ ] **Step 1: 删除**

base.py 删 _REGISTRY/register_tool/get_tool/list_tools（48-73）并改模块 docstring（去"注册表"表述）；tools/__init__.py 删三个 re-export 与 __all__ 条目；test_tools.py 删 3 个注册表测试（test_register_and_get_tool、test_register_duplicate_raises、test_get_unregistered_raises）及对应 import。

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_tools.py -q`
Expected: PASS
Commit: `refactor(tools): 删除仅测试消费的工具注册表`

### Task 6: services 层单实现 Protocol 删除，语义并入实现（裁定③）

**Files:**
- Delete: `src/tagplatform/services/tags/repository.py`、`src/tagplatform/services/generation/repository.py`
- Modify: `src/tagplatform/capabilities/storage/repositories/library.py`、`src/tagplatform/capabilities/storage/repositories/generation.py`（类 docstring 承接契约）、`src/tagplatform/capabilities/storage/repositories/__init__.py:1-10`、`src/tagplatform/services/generation/__init__.py:19`、`src/tagplatform/orchestration/tags.py:149`、`src/tagplatform/tasks/runner.py:12-13,155,166`、`src/tagplatform/services/generation/assemble.py:170`、`src/tagplatform/services/generation/review/service.py:5,93`、`src/tagplatform/services/generation/persist.py:144`、`src/tagplatform/orchestration/_shared.py:278`（以上均为 docstring 提及处，改为直指 Sql 实现类）、`tests/test_generation_repository.py:38,41,216,224`

**Interfaces:**
- Produces: 无新接口；`SqlTagLibraryRepository` / `SqlGenerationImportRepository` 成为唯一契约源（含事务语义 docstring）

- [ ] **Step 1: 事务语义搬迁（先文档后删除）**

把 repository.py 两个 Protocol docstring 中的事务语义（flush vs commit、Session vs session_factory 形态、幂等/一事务内提交约定）**逐条并入** `SqlTagLibraryRepository`（library.py:50）与 `SqlGenerationImportRepository`（generation.py:32）的类 docstring。不得丢内容。

- [ ] **Step 2: 删除 Protocol 文件与引用**

删两个 repository.py；各处 docstring 中 `TagLibraryRepository`/`GenerationImportRepository` 字样改为对应 Sql 类名（纯文字替换，不改逻辑）；test_generation_repository.py 删两个 Protocol import（:38,:41）与两处 isinstance 断言（:216,:224，所在测试保留其余断言——若断言后无内容则删该测试函数）。

- [ ] **Step 3: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_repository.py tests/test_task_runner.py tests/test_api_generation_runs.py -q`
Expected: PASS
Commit: `refactor(services): 删除单实现 Protocol，契约语义并入 Sql 实现`

### Task 7: 删除同步导入端点 POST /api/v1/imports（保留 /tags/import）

**Files:**
- Modify: `src/tagplatform/api/routers/imports.py:59-73`、`tests/test_api_imports.py`

**Interfaces:**
- Produces: `/api/v1/imports` 仅剩 GET/POST `/tasks`、GET `/tasks/{run_id}`（异步链，前端消费）；`POST /api/v1/tags/import` 不变

- [ ] **Step 1: 删除端点**

imports.py 删 `import_tags`（59-73）与 import 清理（`get_embedder`、`get_session`、`run_sync_import` 若无他处使用；`ImportSummary` 保留——ImportTaskDetail 还用）；模块 docstring「保留同步入口与后台任务入口」改为仅后台任务入口，并注明同步导入统一走 `POST /api/v1/tags/import`。

- [ ] **Step 2: 删镜像测试**

test_api_imports.py 删 6 个同步用例：test_sync_import_returns_summary_and_writes_db、test_sync_import_xml、test_sync_import_duplicate_reports_issue、test_corrupt_file_422、test_bad_header_422、test_row_level_parse_errors_in_summary（等价契约已由 test_api_tags.py 的 /tags/import 用例覆盖）。检查 `build_xlsx` 等共享 helper 是否仍被保留的异步用例使用，是则保留。

- [ ] **Step 3: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_imports.py tests/test_api_tags.py -q`
Expected: PASS
Commit: `refactor(imports): 下线无文档的同步导入端点，统一走 /tags/import`

### Task 8: eval 域死函数（DEFAULT_K_R、load_gt、consistent_share）

**Files:**
- Modify: `src/tagplatform/services/eval/closed_ranking.py:55,84`、`src/tagplatform/services/eval/dataset.py:13,53,183,201-211,243`、`src/tagplatform/services/eval/consistency.py:44,203-214`、`src/tagplatform/services/eval/__init__.py:27,67`、`tests/test_closed_eval.py:42,156-165`、`tests/test_eval_consistency.py:15,154-165`

**Interfaces:**
- Produces: 无（`load_gt_file` 为生产正典路径，不动）

- [ ] **Step 1: 删除**

closed_ranking.py 删 DEFAULT_K_R 与 __all__ 条目；dataset.py 删 load_gt、__all__ 条目并清理 docstring 中 3 处提及（:13,:183,:243 改指 load_gt_file 口径）；consistency.py 删 consistent_share 与 __all__ 条目；eval/__init__.py 删 export；test_closed_eval.py 删 load_gt import 与 2 用例；test_eval_consistency.py 删 import 与 2 用例。

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py tests/test_eval_consistency.py -q && grep -rn "load_gt\b\|consistent_share\|DEFAULT_K_R" src tests scripts | grep -v "load_gt_file" | grep -v __pycache__`
Expected: PASS 且 grep 零命中
Commit: `refactor(eval): 删除零引用的 DEFAULT_K_R/load_gt/consistent_share`

### Task 9: library 目录指派与 reset 作用域死函数 + 死测试

**Files:**
- Modify: `src/tagplatform/services/tags/library.py:601-633`、`src/tagplatform/services/tags/reset.py:6,20,86-`、`src/tagplatform/services/eval/ranking.py:6-7,61`、`scripts/eval_dir_assignment.py:98`、`tests/test_library.py:7,36,38,145-169`、`tests/test_clear_reset_services.py:22,47-80`

**Interfaces:**
- Produces: 无（`clear_library` 为存留正典，reset 模块其余不动）

- [ ] **Step 1: grep 确认零生产调用**

Run: `grep -rn "assign_dir\|rank_dir_assignments\|clear_tag_data" src tests scripts | grep -v __pycache__` → 仅定义处、docstring 提及与测试

- [ ] **Step 2: 删除**

library.py 删 rank_dir_assignments + assign_dir；reset.py 删 clear_tag_data 并改写模块 docstring（:6,:20 去掉 clear_tag_data 表述，保留 clear_library 单事务口径）；ranking.py 与 eval_dir_assignment.py:98 的历史性 docstring/注释措辞改为不指向已删函数；test_library.py 删 3 用例与 import 及 docstring 条目；test_clear_reset_services.py 删 3 用例（test_clear_tag_data_all_wipes_two_tables_keeps_library / scoped_to_asset_ids / dry_run_counts_without_deleting）与 import。

- [ ] **Step 3: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_library.py tests/test_clear_reset_services.py tests/test_ranking_metrics.py -q`
Expected: PASS
Commit: `refactor(tags): 删除零调用的目录指派与 clear_tag_data 死函数及死测试`

### Task 10: llm/usage.combined_usage + orchestration/eval.py 死 import

**Files:**
- Modify: `src/tagplatform/capabilities/llm/usage.py:7,31-34`、`src/tagplatform/capabilities/llm/__init__.py:17,20`、`src/tagplatform/orchestration/eval.py:72,79,81`

**Interfaces:**
- Produces: 无（`accumulate_usage` 保留）

- [ ] **Step 1: 删除**

usage.py 删 combined_usage 与 docstring 行；llm/__init__.py 删 export；orchestration/eval.py 删未用 import `Sequence`、`DEFAULT_K_P`、`DEFAULT_N`（删前 `.venv/bin/python -m pyflakes` 或逐个 grep 验证本文件内无其他使用）。

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -c "import tagplatform.orchestration.eval, tagplatform.capabilities.llm" && PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -q`
Expected: import 成功且测试 PASS
Commit: `refactor: 删除 combined_usage 与编排层死 import`

### Task 11: runtime/ 残留目录与一次性迁移脚本下架

**Files:**
- Delete: `src/tagplatform/runtime/`（目录，仅 untracked __pycache__，`git ls-files src/tagplatform/runtime` 已确认为空）、`scripts/migrate_closed_reports.py`、`tests/test_migrate_closed_reports.py`
- Modify: `docs/eval.md:177,283`

**Interfaces:**
- Produces: 无

- [ ] **Step 1: 清理**

删 runtime/ 本地目录；删 migrate_closed_reports.py 与其测试；docs/eval.md:177 改为过去时表述（"经一次性迁移回填，已完成，脚本已下架（见 git 历史）"）、:283 的第 7 步操作指引改为已完成说明。

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/ -q --collect-only 2>&1 | tail -3`
Expected: 收集正常、无 import 错误
Commit: `chore: 清理 runtime 残留目录并下架已完成的一次性迁移脚本`

### Task 12: 全量回归与收尾核对

**Files:** 无新改动（只读验证）

- [ ] **Step 1: 全量测试**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/ -q`
Expected: 全绿 0 failed（Task 2b 已修复原 lazy_import 收集期污染；基线 4 failed → 0；用例数对照 Task 1 基线减约 20）

- [ ] **Step 2: 跑一次被删模块的引用终检**

Run: `grep -rn "search_similar\|combined_usage\|load_gt\b\|consistent_share\|DEFAULT_K_R\|rank_dir_assignments\|clear_tag_data\|api\.schemas\|get_adapter\|register_tool\|TagLibraryRepository\|GenerationImportRepository\|register_adapter" src tests scripts | grep -v __pycache__`
Expected: 零命中（或仅历史性 docstring 措辞，逐条确认非代码引用）

- [ ] **Step 3: 统计删减量**

Run: `git diff --stat <分支起点> -- src scripts tests docs | tail -3`
Expected: 约 -1000 行（源码+脚本 ~750，测试 ~250）

---

## 后续阶段（另行出计划，不在本文件）

- 阶段 B：后端测试激进收缩（API 层镜像业务断言、三层重钉、helper 收编 ~500 行）
- 阶段 C：eval 编排/路由/报告层参数化收敛、excel 双表解析合并、generation helper 收编
- 阶段 D：前端（死代码 → API 工厂 → 测试夹具去重 → useEvalRunsWorkspace hook）
