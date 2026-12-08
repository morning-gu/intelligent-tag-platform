# 数据层重构后优化实施计划（列表单遍缓存 + 评测 gt 简化）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 消除 `GET /api/v1/dataset/assets` 的双解析无缓存性能问题（内容管理页与生成弹窗共用）；评测起跑表单去掉 gt 文件必选输入，数据集下拉即真值选择，数据集列表不再计算交集。

**Architecture:** Task A 纯后端（dataset 模块单遍 + mtime 指纹缓存，编排与前端零改动受益）；Task B 后端删 `library_overlap` 语义 + 前端三评测页表单简化（gt_path 请求字段保留兼容）。

**Tech Stack:** FastAPI + pydantic（后端）；React + antd + vitest（前端）。

**Spec:** 本文档（方案经用户 2026-12-08 会话确认："确认，两个都直接开干"）。

## Global Constraints

- 分层红线：`services/content/dataset.py` 保持零 DB import（缓存为进程内纯内存结构）。
- `GET /dataset/assets` 响应契约不变（`list[{asset_id, title}]`）——A 是纯性能优化。
- B 的兼容边界：`StartRunRequest.gt_path` 后端继续接受（显式优先，None → 按 `root/gt/{dataset}.csv` 推导）；`library_xlsx_path` 仍必填。
- 测试约定：`PYTHONPATH=src .venv/bin/python -m pytest ...`（worktree 内，不带 PYTHONPATH 会静默测主检出）；前端 `cd frontend && npm run test / npm run build`。
- 基线存量失败 4 个（勿修，判据=不新增失败）：test_api_eval.py::test_movies_run_dir_guard、test_api_eval.py::test_llm_raw_guards、test_llm_client.py::test_openai_lazy_import_red_line、test_prompts.py::test_registry_covers_all_central_constants。
- 前端 antd 默认主色与现有表单风格，零视觉改版。

## Review Focus

1. **缓存失效正确性**：content.json 内容变化但 mtime 不变（同 ns 窗口改写）理论上可漏失效——mtime_ns+size 双因子已覆盖实际场景；缓存命中的清单与无缓存路径逐字一致。测试钉在 Task 1。
2. **坏目录语义保持**：坏 JSON/空目录跳过、title 回退目录名——单遍改造后不得漂移。测试钉在 Task 1。
3. **gt 推导闭环**：UI 只选 dataset（不填 gt_path）→ 起跑成功且 run 读的是 `root/gt/{dataset}.csv`。测试钉在 Task 2（后端已有兼容口径用例，前端补请求体断言）。
4. **overlap 退役彻底**：`library_overlap`/`scan_datasets(library_tag_ids)`/"最近起跑库"进程状态全链零残留。grep 钉在 Task 2。

---

### Task 1: 数据集列表单遍解析与 mtime 指纹缓存

**Files:**
- Modify: `src/tagplatform/services/content/dataset.py`（新增 `list_asset_summaries() -> list[AssetSummary]`（`AssetSummary: asset_id, title`）单遍实现；`list_assets()` 改为其 id 投影；模块级缓存 `_LISTING_CACHE: dict[str, tuple[fingerprint, list[AssetSummary]]]`，fingerprint = `data/*/content.json` 的 `(目录名, mtime_ns, size)` 有序元组；命中直接回缓存，未命中单遍解析后写入；`load()`/`asset_name()` 行为不变）
- Modify: `src/tagplatform/orchestration/content.py:127-136`（`list_assets` 编排改调 `list_asset_summaries()` 一次拿全；`set_dataset_root` 校验沿 `list_assets()` 自动受益）
- Test: `tests/test_dataset_reader.py`（改造 + 新增）

**Interfaces:**
- Produces: `DatasetReader.list_asset_summaries() -> list[AssetSummary]`（AssetSummary 为模块内小 dataclass：asset_id/title）；`list_assets() -> list[str]` 签名不变（内部走同一缓存）。
- 缓存键 = `Path(root).resolve()`；指纹 stat 开销毫秒级；线程安全靠 dict 单键赋值原子性（读旧值无害）。

- [ ] **Step 1: 失败测试**：①`list_asset_summaries` 存在且单遍——monkeypatch `load_content`（或 `load_dataset_content`）计数，一次调用解析次数 == 资产数（非两倍）；②缓存——第二次调用零解析、改 content.json 内容（touch 改 mtime）后重新解析且新 title 生效；③坏 JSON/空目录跳过与 title 回退目录名语义保持；④`list_assets()` 返回 summaries 的 id 投影
- [ ] **Step 2: 确认失败 → 实现 → 通过**（聚焦 `PYTHONPATH=src .venv/bin/python -m pytest tests/test_dataset_reader.py tests/test_api_dataset.py -q`）
- [ ] **Step 3: 全量回归不新增失败 + 前端 `npm run test` 不受影响（响应契约未变可抽查）**
- [ ] **Step 4: Commit**（`perf(content): 数据集列表单遍解析与 mtime 指纹缓存`，末尾 Co-Authored-By 行）

### Task 2: 评测 gt 非必选与数据集交集退役

**Files:**
- Modify: `src/tagplatform/services/eval/dataset.py`（`DatasetInfo` 删 `library_overlap` 字段；`scan_datasets(root)` 删 `library_tag_ids` 形参与交集计算；相关 docstring 同步）
- Modify: `src/tagplatform/orchestration/eval.py`（`DatasetInfoOut` 删 `library_overlap`；datasets 端点调用简化；"进程内最近一次起跑的 xlsx 库"状态（last-library 持有处）整体删除）
- Modify: `frontend/src/api/eval.ts`、`evalOpen.ts`、`evalWebsearch.ts`（datasets 响应类型删 overlap；gt_path 改为不填的兼容可选字段并注明）
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx`、`open-eval/OpenEval.tsx`、`websearch-eval/WebSearchEval.tsx`（删 gt 文件输入 Form.Item 及其值装配；删数据集列表 overlap 展示列/文案；数据集下拉保留为自动识别清单主选择）
- Test: 改 `tests/test_api_eval.py` 相关断言 + `frontend/src/api/*.test.ts` 与三页测试（请求体不含 gt_path、表单无 gt 输入、起跑成功闭环）

**Interfaces:**
- Consumes: Task 1 无交集（独立）。
- Produces: `GET /api/v1/eval/{mode}/datasets` 响应无 `library_overlap` 键；`scan_datasets(root: str) -> list[DatasetInfo]` 新签名；前端起跑请求体 = `{library_xlsx_path, dataset, dataset_root?}`（gt_path 不携带）。

- [ ] **Step 1: 失败测试**：后端——datasets 响应无 overlap 键、scan 新签名、grep `library_overlap|最近一次起跑|last_library` 零残留；前端——三页请求体断言不含 gt_path、表单无 gt 输入、数据集选择后起跑 mock 成功
- [ ] **Step 2: 确认失败 → 实现 → 通过**（后端聚焦 + 前端三页 vitest）
- [ ] **Step 3: 全量双端回归不新增失败**
- [ ] **Step 4: Commit**（`refactor(eval): gt 非必选与数据集交集退役`，末尾 Co-Authored-By 行）
