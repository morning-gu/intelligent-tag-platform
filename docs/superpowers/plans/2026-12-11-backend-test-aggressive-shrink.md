# 后端测试套件激进收缩（阶段 B）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按用户裁定④"API 层只留端点特有契约"激进收缩后端测试：删除 API 层镜像 service/治理层业务断言的用例、合并 test_generation_closed 内部重复、收编三份复制的测试 helper；全套保持 0 failed。

**Architecture:** 纯测试侧改动（除 helper 共享模块外零生产代码触碰）。每个删除动作都带已核实的对位 service 层用例名；端点特有契约（鉴权/状态码映射/文件白名单/busy_probe 接线/响应形状）逐项保留。

**Tech Stack:** Python 3.11 / pytest（`PYTHONPATH=src .venv/bin/python -m pytest`）

**Spec:** 2026-12-10 测试套件冗余分析（五代理之一，等价对已逐条核实）+ 用户裁定④；基线为阶段 A 合入后的 main（faf605c，1126 passed / 1 skipped / 0 failed）。

## Global Constraints

- pytest 一律 `PYTHONPATH=src .venv/bin/python -m pytest`。
- 每任务一个 commit；**不改任何生产代码**（src/ 零触碰——唯一例外：无）。
- **删除守卫**：每删一个 API 用例，先 grep 确认任务里给出的对位 service/治理层用例存在且断言覆盖同一行为；对位不存在或覆盖不完整 → 保留该用例并报告，不删。
- **端点特有契约保留清单**（不得删）：各形 start 的 400/409 状态码映射（closed 的 test_start_validation_400 / test_start_busy_409 族）、test_files_whitelist_404、busy_probe 跨服务接线（test_open_start_busy_409_cross_service 与 test_websearch_start_busy_409_cross_service 双向）、test_admin_only_all_endpoints（closed 全量枚举 403+401）、test_llm_raw_admin_gate、各形 e2e 冒烟（test_run_end_to_end / test_open_run_end_to_end / test_websearch_run_end_to_end 保留不瘦）、test_old_open_report_is_gone、tombstone 用例（test_import_batch_export_endpoint_removed、test_task_endpoints_removed 等）。
- **λ 边界 29 档种子块勿动**：test_generation_closed.py:303-316 一带的 29 条 dir_d 种子与共享它的全部用例（per-dir recall 族）不在本计划范围。
- 行号为 faf605c 快照，一律按用例名定位。

## Review Focus

- 误删致覆盖丢失 → 每任务删除前 grep 对位用例（删除守卫），任务内验证步骤含对位清单核对。
- 瘦身后断言弱化 → 本计划不瘦身 e2e（全保留），仅删整条镜像，避免"删一半留一半"的模糊态。
- helper 收编改变 fixture 语义 → Task 7 必须 diff 三份副本后只合并逐字相同/可参数化者，真实差异者保留原样并报告。
- 删除后 import/引用悬空 → 每任务跑整测试文件而非单用例。
- admin 401 半段删除影响鉴权覆盖 → closed 全量枚举保留 403+401；auth 行为另有 test_auth_api 覆盖（删除前 grep 确认）。

---

### Task 1: test_api_eval closed 段收缩（3 个 service 镜像）

**Files:**
- Modify: `tests/test_api_eval.py`

**Interfaces:** 无新接口。

- [ ] **Step 1: 删 3 个镜像用例（先核对对位）**

| 删除（test_api_eval.py） | 对位 service 用例（先 grep 确认存在） |
|---|---|
| `test_start_run_gt_path_wins_over_dataset`(:347) 的后半段业务断言——**改法：瘦身为只断言 200 + run_id 形状**（三路径优先级属 service 语义） | `test_closed_eval.py::test_start_explicit_gt_path`(:524)、`test_start_explicit_gt_path_missing_file`(:542) |
| `test_start_run_dataset_root_request_priority`(:377) 整条删除 | `test_closed_eval.py::test_start_dataset_root_request_field`(:550)（grep 确认断言覆盖请求字段优先级） |
| `test_get_run_disk_only_fallback`(:556) 整条删除 | `test_closed_eval.py::test_history_scans_disk_and_infers_interrupted`(:1014) |

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -q`
Expected: PASS，用例数 -2（一删一瘦）
Commit: `test(eval): API 层闭环段收缩——删除 service 层已覆盖的输入优先级与磁盘回落镜像`

### Task 2: test_api_eval open 段收缩（4 删 + admin 401 半段）

**Files:**
- Modify: `tests/test_api_eval.py`

- [ ] **Step 1: 删 4 个镜像 + admin 半段**

| 动作 | 对位（先 grep 确认） |
|---|---|
| 删 `test_open_start_validation_order`(:1324) | `test_open_eval.py::test_start_validation_order`(:410) |
| 删 `test_open_history_summary_five_keys`(:1571) | `test_open_eval.py::test_history_summary_from_report`(:929) |
| 删 `test_open_run_dir_guard`(:1604) | `test_movies_run_dir_guard`(:884) + 编排守卫三镜像逐字同（阶段 C 将参数化合并；closed 版已钉守卫模式） |
| 删 `test_old_open_report_is_gone`? **否——保留**（tombstone 契约） | — |
| `test_open_admin_403_401`(:1690) 删 401 半段（logout 后的重复枚举），403 枚举保留 | 401 行为已由 `test_admin_only_all_endpoints`(:637) + tests/test_auth_api.py 覆盖（grep 确认 401 断言存在） |
| `test_open_dataset_endpoints_share_closed_state`(:1287) **保留**（它是 websearch 版的超集，websearch 版在 Task 3 删） | — |

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -q`
Expected: PASS
Commit: `test(eval): API 层开放段收缩——删除校验序/历史摘要/守卫镜像与 401 半段`

### Task 3: test_api_eval websearch 段收缩（4 删 + admin 401 半段）

**Files:**
- Modify: `tests/test_api_eval.py`

- [ ] **Step 1: 删 4 个镜像 + admin 半段**

| 动作 | 对位（先 grep 确认） |
|---|---|
| 删 `test_websearch_dataset_endpoints_share_closed_state`(:1793) | open 版(:1287) 的纯子集（docstring 自述"同款"） |
| 删 `test_websearch_start_validation_order`(:1814) | `test_websearch_eval.py::test_start_validation_order`(:347) |
| 删 `test_websearch_history_summary_five_keys`(:1914) | `test_websearch_eval.py::test_history_summary_from_report`(:737) |
| 删 `test_websearch_run_dir_guard`(:1962) | 同 Task 2 口径 |
| `test_websearch_admin_403_401`(:1973) 删 401 半段，403 枚举保留 | 同 Task 2 口径 |
| e2e（`test_websearch_run_end_to_end`:1826）**保留不瘦**；busy_probe(:1859)/cancel_and_delete(:1884)/report_falls_back_to_live(:1943) **保留** | — |

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -q`
Expected: PASS
Commit: `test(eval): API 层联网段收缩——删除三镜像与 401 半段`

### Task 4: test_api_tags 导入镜像收缩（2 删 + docstring 修正）

**Files:**
- Modify: `tests/test_api_tags.py`

- [ ] **Step 1: 删 2 镜像 + 修 docstring**

- 删 `test_import_allows_same_tag_name_under_different_parents`(:126)——对位 `test_excel_parse.py::test_hierarchy_template_allows_same_tag_name_under_different_directories`(:122)（grep 确认）
- 删 `test_import_dual_sheet_empty_leaf_directory_stays_directory`(:243，53 行造簿)——对位 `test_governance.py::test_empty_leaf_directory_marked_is_dir_stays_directory`(:128)（grep 确认）
- 修模块 docstring :6 的「重复导入 skipped==1」夸大表述（阶段 A 挂账项）：改为与文件内实际断言（skipped==0）一致的口径，重复导入行为注明由治理层覆盖
- 冒烟与契约保留：test_import_excel_via_api、test_import_xml_via_api、test_bad_header_422、test_corrupt_xlsx_422、test_import_parse_errors_in_response、test_import_dual_sheet_template_via_api

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_tags.py tests/test_governance.py tests/test_excel_parse.py -q`
Expected: PASS
Commit: `test(tags): 导入 API 层收缩——同名异父与空叶目录镜像下沉治理层，修 docstring 夸大`

### Task 5: test_api_review 4 镜像收缩

**Files:**
- Modify: `tests/test_api_review.py`

- [ ] **Step 1: 删 4 镜像（先核对 test_review_service 对位）**

删除（对位 grep 于 tests/test_review_service.py）：
- `test_review_modify_empty_422`(:141) ↔ modify 空字段 raise 用例（grep `modify_blank\|modify_without`）
- `test_review_modify_updates_and_approves`(:123) ↔ `test_modify_fields_and_approves`(:88)
- `test_review_merge_moves_to_catalog_tag`(:151) ↔ `test_merge_into_existing_tag`(:150)
- `test_review_merge_onto_mounted_tag_409`(:167) ↔ `test_merge_onto_mounted_tag_conflict`(:176)

保留：approve 冒烟（:73）、409/404/422 映射（:96/:107/:114）、batch 族 4 条（batch 是 API 编排特有）。

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_review.py tests/test_review_service.py -q`
Expected: PASS
Commit: `test(review): API 层收缩——modify/merge 业务镜像下沉 service 层`

### Task 6: test_generation_closed 内部去重

**Files:**
- Modify: `tests/test_generation_closed.py`、`tests/test_generation_policy.py`

- [ ] **Step 1: 三组去重**

1. `test_closed_produce_skips_dir_online`(:1397) 与 `test_closed_produce_skips_dir_asset`(:1341) 逐字近似（生产是单一路径 `dir_type in (DIR_ASSET, DIR_ONLINE)`）→ 合并为一个 2-way parametrize 用例（`@pytest.mark.parametrize("dir_type", [...])`），断言不变。
2. "候选标签为空"守卫 5 处（:553 T_D=0 版、:1331、:1386、:1440 + test_generation_policy.py:69）→ **先读 5 个用例**：仅当断言同一 raise 且入口路径相同时合并/删除冗余者；入口路径不同（如 policy 门 vs produce 门）则保留各路径 1 条。λ 种子块与 per-dir recall 族（:303-316 一带）勿动。
3. `test_produce_trace_unmountable_outcome`(:1755) 是复用场景 + 4 行 trace 断言 → 把 trace 断言并入被复用的原场景用例，删本条；`test_produce_trace_raw_rows_success_only`(:1849，162 行) 同型重放 → 与其原场景用例合并（保留两侧独有断言）。

- [ ] **Step 2: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py tests/test_generation_policy.py -q`
Expected: PASS，用例数净减 ≥4
Commit: `test(generation): 合并 dir_asset/dir_online 参数化与候选空守卫、trace 重放去重`

### Task 7: 测试 helper 收编（diff 驱动，只合并逐字相同者）

**Files:**
- Create: `tests/eval_fixture.py`（评测三件套共享模块）
- Modify: `tests/test_excel_parse.py`、`tests/test_api_imports.py`、`tests/test_api_tags.py`、`tests/test_closed_eval.py`、`tests/test_open_eval.py`、`tests/test_websearch_eval.py`、`tests/test_api_eval.py`

**Interfaces:**
- Produces: `tests/eval_fixture.py` 导出 `build_xlsx`、`_write_dataset`、`_EVAL_DIRS`、`_GateLLM`（及 diff 后可合并的其余件）；各测试文件改 import 来源，模块内定义删除。

- [ ] **Step 1: build_xlsx ×3 收编**

`build_xlsx` 在 test_excel_parse.py:26 / test_api_imports.py:31 / test_api_tags.py:54 逐字三份 → 移入 `tests/eval_fixture.py`（或独立 `tests/xlsx_helper.py`，与既有 `tests/library_fixture.py` 同模式命名），三文件改 import。若三份有真实差异 → 只收编逐字相同部分并报告。

- [ ] **Step 2: 评测三件套 ×3 收编（diff 驱动）**

`_write_dataset`（closed:89 / open:98 / websearch:87）、`_EVAL_DIRS`（closed:201 / open:157 / websearch:146）、`_GateLLM`（closed:1410 / open:304 / websearch:190）、`root`/`root6` fixture（closed:126/:322 / open:130/:137 / websearch:119/:126）——逐对 diff：**逐字相同者**移入共享模块；仅注释/常量名差异者参数化合并；**语义真实不同者保留原样并在报告列出**。test_api_eval.py:65 已从 test_closed_eval import 的四个名字改为从共享模块 import。`_CannedWebsearchProducer`（api:1729）与 `FakeWebSearchProducer`（websearch:203）diff 后按同口径处理。

- [ ] **Step 3: 验证 + Commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py tests/test_open_eval.py tests/test_websearch_eval.py tests/test_api_eval.py tests/test_excel_parse.py tests/test_api_imports.py tests/test_api_tags.py -q`
Expected: PASS（用例数不变——本任务只搬不删）
Commit: `test(eval): 收编三份复制的 build_xlsx 与评测三件套至共享模块`

### Task 8: 全量回归与统计

- [ ] **Step 1: 全量测试**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/ -q`
Expected: 0 failed；用例数较基线 1126 净减约 15-20（Task 1-6 合计删/并 14-17 条 + 保留项微调）；Task 7 不减用例。

- [ ] **Step 2: 删减统计**

Run: `git diff --stat <分支起点> -- tests | tail -3`
Expected: 约 -900 到 -1200 行（删除 ~700 + helper 收编净减 ~300-500）

- [ ] **Step 3: 生产零触碰终检**

Run: `git diff <分支起点> --stat -- src | wc -l`
Expected: 0（src 无任何改动）

---

## 后续阶段（另行出计划）

- 阶段 C：eval 编排/路由/报告层参数化收敛（~600-700 行）
- 阶段 D：前端（死代码 → API 工厂 → 测试夹具去重 → useEvalRunsWorkspace hook）
