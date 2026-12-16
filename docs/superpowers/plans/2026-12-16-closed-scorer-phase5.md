# closed scorer Phase 5：legacy 单调用臂退役 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 删除 closed 生成链的 legacy 单调用评分臂（v4 嵌套契约全套），v5 多腿平契约成为唯一路径；Ccons 置信度重评随行切到 v5 腿；旧 run 的行内重试对 legacy 臂显式拒绝；前端撤评分臂单选。

**Architecture:** 六任务递进，每任务结束时全套件绿（允许 3 个预存失败，见 Global Constraints）。删除顺序按依赖倒序：先让消费者停止引用（producer 单臂化 → Ccons 适配），再删被引用物（parse/templates → run_config 字段 → 前端）。合入决策不在本计划内——ab15（131 片 v7 复跑）验收无回退后才合（用户拍板 2026-12-16）。

**Tech Stack:** Python 3.9+ / pytest（PYTHONPATH=src）；React 18 + antd + vitest（frontend/）。

**Spec:** `docs/2026-12-14-closed-scorer-refactor-design.md`（§9 消除清单、§10 Phase 5；拍板记录 §0）+ 用户 2026-12-16 拍板：等 ab15 落地后再删（本分支先行开发，不合入）。

## Global Constraints

- **测试基线**：worktree 内 `PYTHONPATH=src .venv/bin/python -m pytest tests/ -q` 每任务结束全绿，**允许且仅允许 3 个预存失败**：`test_baseline_migration.py::test_baseline_upgrade_idempotent_and_downgrade[False]`、`[True]`、`test_library_xlsx.py::test_real_movietags_xlsx`（origin/main 自带，Task 6 顺手修）。出现任何新失败即任务未完成。
- **前端基线**：`cd frontend && npx vitest run` 全绿；`npx tsc --noEmit` 零错误。
- **分层红线**：`closed/producer.py`、`closed/parse.py`、`closed/confidence.py`、`closed/scorer.py` 不得 import fastapi / sqlalchemy。
- **mock 哈希键不变**：`scorer_rel|{run_id}|{tag_id}`、`scorer_evi|{leg}|{run_id}|{tag_id}` 前缀与语义保持——跨版本分数连续是既有回归锚。
- **禁用先验知识约束**：不得引入标签基率/热门度先验（本计划纯删除，不涉及）。
- **git 纪律**：在 worktree 分支上小步提交；不 push、不碰 main（PR 流程等 ab15 验收后由控制者发起）。
- **删除红线**：只删拍板清单内的东西；`closed/selection.py`、`closed/scorer.py`、`closed/tag_block.py` 的 `render_multi_dir_candidate_block`、`closed/recall.py`、`generate_recall.py`、`trace.py`、`_resolve_frame_parts`、`_pick_head_mid_tail`、`_merge_candidates`、`_visual_leg_on`、`CLOSED_VERIFICATION_PROMPT` 及全部 SCORER_* 常量**保留**。

## Review Focus

1. **旧 run 重试守卫时序**：legacy meta 的 retry 必须在任何归档/状态翻转之前拒绝（守卫在锁外守卫段），否则半归档状态残留。测试钉在 Task 4。
2. **Ccons 口径一致性**：重评腿集（desc/dialogue 恒跑、visual 按 `_visual_leg_on`）与权重（`cfg.scorer_evi_weights` 经 fuse_sevi 归一）必须与生成时该标签的 Sevi 计算同源——否则方差测的不是稳定性。测试钉在 Task 2。
3. **空 prompt_text 下的置信度链路**：closed 转 `builds_prompt=True` 后 `spec.prompt_text` 为空串——Cver 自拼材料不读它、Ccons 新路径不读它，任何残留读取都会静默产出空材料。Task 2 的 e2e 断言钉死。
4. **已退役键的 API 行为**：起跑请求带 `scorer` 键 → pydantic `extra="forbid"` 422（消息可读）；`config-defaults` 17 键。Task 4 钉死。
5. **旧 meta 读侧兼容**：前端 RunConfigSummary 对旧 run（meta scorer=legacy）仍能渲染（scorer 组 labels 保留）；新 meta 恒写 `"scorer": "v5"` 常量。Task 4/5 钉死。

---

### Task 1: producer v5 单臂化（cfg.scorer 分发退役）

**Files:**
- Modify: `src/tagplatform/services/generation/closed/producer.py`
- Modify: `src/tagplatform/services/eval/service.py:484-500`（prompt_version 判定）
- Test: `tests/test_generation_closed.py`、`tests/test_closed_eval.py`、`tests/test_closed_scorer.py`、`tests/test_ablation_modality.py`、`tests/test_assemble.py`

**Interfaces:**
- Consumes: `closed/scorer.py` 现有函数（不动）；`closed/run_config.py` 的 `ClosedRunConfig.scorer` 字段**本任务保留**（Task 4 才删字段）——producer 停止读取它。
- Produces: `ClosedTagProducer.produce` 恒走 v5 路径；`ClosedTagProducer.prompt_version == "7"`；`ClosedRunConfig.scorer` 成为死配置（本任务后无人读，Task 4 删除）。

- [ ] **Step 1: 改测试先行——producer 版本与 meta 版本断言翻 7**

  - `tests/test_generation_closed.py:1992`：`assert int(ClosedTagProducer.prompt_version) == 4` → `== 7`。
  - `tests/test_assemble.py:161`：`assert int(context.producer.prompt_version) == 4` → `== 7`。
  - `tests/test_closed_eval.py:371`：`meta["prompt"] == {"mode": "closed", "version": 4}` → `version: 7`（默认臂即 v5）。
  - `tests/test_closed_eval.py:488-519`：无帧两栏模板的 version 5 / 全量 version 4 断言 → 一律 `version: 7`（v5 模板自带档位裁剪，无帧不再是独立模板版本）。
  - 运行确认失败：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py tests/test_assemble.py tests/test_closed_eval.py -q`。

- [ ] **Step 2: producer.py 删 legacy 路径**

  - `produce()`：删除 `if cfg.scorer == "v5": return _produce_v5(...)` 分支判断，前段（库检查/生成腿/召回分派/合并/P 滤网/空候选失败/by_id/trace.set_max_tags）之后**无条件** `return _produce_v5(spec, llm, trace, cfg, candidates, by_id)`。
  - 删除 legacy 主体：目录分组（`groups`）、`_resolve_frame_parts` 在 produce 内的调用（函数本身保留——confidence 还用）、组内分批循环、v4 解析重试循环（CLOSED_RETRY_HINT 消费点）、`(A−1)/4 < cfg.gate_threshold` 门控段（v5 路径内已有）、`scored_by_tag` 去重、5.4 挂载解析段（`resolve_mount` 调用、`judgments_by_tag`）、6 号映射段（`evidence_scores` 三键 content/scene/frame 构造）。`_produce_v5` 及其后全部代码原样保留（函数名不改——v5 是臂名不是分支名）。
  - 删除随之死掉的 import：`CLOSED_RETRY_HINT`、`CLOSED_RETRY_HINT_NO_FRAME`、`parse_closed_output`、`_CLOSED_MODALITIES`、`_CLOSED_MODALITIES_NO_FRAME`、`resolve_mount`（`Mount` 保留——v5 用）、`render_candidate_block`、`splice_candidate_block`、`Evidence`、`math`（确认批切分不再用后删）。
  - `prompt_version = "4"` → `"7"`，注释改为 v7（三句药方：防重复 tag / scene_id 零填充 / 氛围类标签引场景——SCORER_* 模板现文案）。
  - `builds_prompt` 暂保持 `False`（Task 2 翻转，避免本任务破坏 Ccons 的 spec.prompt_text 依赖）。
  - 模块 docstring：追加 v15 增量段（legacy 臂退役、v5 恒走、prompt_version 7、双臂分发删除）。
  - 运行：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py -q`——预期大量 legacy 行为测试失败（Step 3 处理）。

- [ ] **Step 3: legacy 行为测试处置（删/改清单）**

  `tests/test_generation_closed.py`：
  - **删除**（legacy-only 行为，v5 等价物已在 `tests/test_closed_scorer.py`）：`test_closed_produce_balanced_batches`（组内批切分是 legacy 概念）、`test_closed_produce_batches_within_group`、`test_closed_produce_fabricated_id_filtered_before_scoring`（v5 全量打分契约结构性排除编造 id）、`test_closed_produce_parse_retry_recovers`、`test_closed_produce_parse_retry_exhaustion_raises`（v4 解析重试；v5 重试等价物在 test_closed_scorer）、`test_closed_produce_unmountable_dropped_before_selection`、`test_closed_produce_unmountable_scene_unknown_evidence_backfills`、`test_closed_produce_ignores_unknown_scene_key`、`test_closed_produce_title_only_empty_evidence_maps`、`test_closed_produce_gate_drops_applicability_below_four`、`test_closed_produce_dedups_repeated_judgments`、`test_closed_produce_empty_selection_no_retry`。
  - **改写到 v5 语义**（经 produce 的端到端覆盖，价值保留）：`test_closed_produce_end_to_end`、`test_closed_selection_invalid_dir_loses_guarantee`、`test_closed_produce_per_dir_budget_trims_candidates`、`test_closed_produce_per_dir_zero_cap_raises`、`test_closed_produce_per_dir_genleg_outside_p_dropped`、`test_closed_produce_groups_compete_when_exceeding_max`、`test_closed_produce_scores_and_selects_globally`、`test_closed_produce_global_selection_rules`、`test_produce_trace_full_funnel`、`test_produce_trace_none_matches_no_trace`。改法：mock 走模式 D（`## 候选标签` 由 v5 tags 槽渲染、mock 全量打分）；期望值按 v5 公式重算（Srel=(score−1)/4、Sevi=fuse_sevi(0.5,0.5,0 归一)、Sf=0.2·Semb+0.5·Srel+0.3·Sevi、gate=Srel<0.75）；哈希键 `scorer_rel|{run_id}|{tag_id}` / `scorer_evi|desc|…`。`_ScriptedLLM` 类改产出平契约 JSON。
  - **不动**（前置/共享，应已绿）：召回测试（185-421）、`test_closed_no_candidates_raises`、`test_closed_produce_skips_source_dir`、`test_closed_all_source_dir_raises`、`test_closed_without_library_raises`、`test_resolve_frame_parts_*`、parse_closed 测试（1555-1926，parse.py 本任务不动）、模板测试（1962/1995）、`test_generate_leg_rescues_missed_candidate`、v5 臂集成测试（2765 起——`_v5_config` 里 `scorer="v5"` 键此时仍合法，保留）。

  `tests/test_closed_scorer.py`：搜 `scorer="legacy"` / 双臂对照测试——若有驱动 legacy 臂的对照用例，删除（legacy 臂不复存在）。

  `tests/test_ablation_modality.py`：
  - **删除** `test_producer_two_column_weights`（legacy Sevi 两栏归一——v5 无此语义，scorer_evi_weights 与 evi_weights 两套独立）。
  - **改写** `test_producer_frame_gated`：断言 `_resolve_frame_parts` 的档位门控本身（保留），去掉 produce 级 legacy 期望。
  - 其余（模板/mock/parse 相关测试）本任务不动（Task 2/3 处理）。

- [ ] **Step 4: service.py prompt_version 判定简化**

  `src/tagplatform/services/eval/service.py:496-500`：删 `if config.scorer == "v5": prompt_version = 7 / elif … no_frame …: prompt_version = 5`，保留 `prompt_version = int(context.producer.prompt_version)`；注释更新为「producer 单臂 v7（2026-12-16 Phase 5），无帧档不再是独立模板版本——v5 腿自带档位裁剪」。

- [ ] **Step 5: 全套件验证**

  Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/ -q`
  Expected: 除 Global Constraints 列出的 3 个预存失败外全绿。

- [ ] **Step 6: Commit**

  ```bash
  git add -A && git commit -m "refactor(closed): producer 恒走 v5 多腿路径——legacy v4 打分臂删除，prompt_version 升 7"
  ```

### Task 2: Ccons v5 适配 + builds_prompt 翻转 + mock 模式 A 删除

**Files:**
- Modify: `src/tagplatform/services/generation/closed/confidence.py`
- Modify: `src/tagplatform/services/generation/closed/producer.py`（builds_prompt 翻转）
- Modify: `src/tagplatform/services/generation/assemble.py`
- Modify: `src/tagplatform/capabilities/llm/mock.py`
- Test: `tests/test_closed_confidence.py`、`tests/test_ablation_modality.py`、`tests/test_assemble.py`、`tests/test_generation_closed.py`（残留 mock 引用）

**Interfaces:**
- Consumes: `closed/scorer.py` 的 `score_evidence(llm, spec, tags, leg, cfg, trace)`（tags 元素只需 `tag_id` 键）、`fuse_sevi(scores, weights)`；`closed/producer.py` 的 `_visual_leg_on(cfg, spec)`。
- Produces: `_reconsistency_sevi(spec, tag, llm, cfg) -> list[float]`（2 个重评 Sevi）；`ClosedTagProducer.builds_prompt == True`；closed 模式 `spec.prompt_text == ""`。

- [ ] **Step 1: 改测试先行**

  `tests/test_ablation_modality.py`：
  - `test_no_frame_tier_uses_two_column_template` → 改名 `test_closed_spec_prompt_text_empty`：断言 closed（含全量档与无帧档）`spec.prompt_text == ""`（builds_prompt=True）。
  - **删除** `test_mock_two_column_output`、`test_retry_hints_are_disjoint`（模式 A/双 retry hint 退役）。

- [ ] **Step 2: producer.py 翻 builds_prompt**

  `builds_prompt = False` → `True`；注释改为「v5 腿在 scorer.py 内经 SCORER_TEMPLATE_TEXT 五槽自拼 prompt，本生产器不再消费外部模板」。

- [ ] **Step 3: assemble.py 清两栏模板引用**

  `build_spec`：删除 `CLOSED_TEMPLATE_NO_FRAME_TEXT` 三元选择与 import；closed（builds_prompt=True）不进渲染分支。保留通用渲染分支与 `_render_content_text`/`render_prompt` import（scorer/confidence 材料仍用 `_render_content_text`；`render_prompt` 保留给通用分支）。`load_assembly_context` 的 `get_prompt` 调用保留（closed 不再走到）。`input_modalities` 归一/校验**不动**（v5 relevance 材料依赖它）。

- [ ] **Step 4: confidence.py Ccons 切 v5 腿**

  - 新函数 `_reconsistency_sevi(spec, tag, llm, cfg) -> list[float]`：对单标签跑 2 轮重评——每轮对启用腿集各调 `score_evidence(llm, spec, [{"tag_id": tag.tag_id}], leg, cfg, None)` 取分；腿集 = `["desc", "dialogue"]` + `(["visual"] if _visual_leg_on(cfg, spec) else [])`；每轮 `fuse_sevi(leg_scores, {"desc": cfg.scorer_evi_weights[0], "dialogue": cfg.scorer_evi_weights[1], "visual": cfg.scorer_evi_weights[2]})` 得该轮 Sevi。返回 `[Sevi_2, Sevi_3]`（第 1 次仍是 `tag.confidence` 原判，不重调——语义与旧 Ccons 一致）。
  - 删除 `_reconsistency_scores`、`_build_candidate_block`、`_sevi_from_scores`；删除 import `parse_closed_output`、`render_candidate_block`、`splice_candidate_block`（`_one_line` 保留——Cver 用）。`scorer`/`producer` 的 import 走函数内延迟（既有 `_resolve_frame_parts` 先例，防环）。
  - `_compute_for_tag` 签名：`evi_weights` 形参换成 `cfg: ClosedRunConfig`（Ccons 用 scorer_evi_weights；Cmod 的 j 从 cfg 读——既有）；`apply_confidence` 调用点同步。
  - 失败语义不变：重评任一异常 → `logger.warning` + `[base, base, base]` + `cons_partial=True`。
  - Cver/Cmod **不动**（Cver 自拼材料不读 spec.prompt_text；Cmod 键集守卫对 v5 词表恒走 0.5 占位——Phase 4 重定义）。Cmod 相关注释与报告文案不强制改（Task 3 统一改 notes）。
  - 模块 docstring：「Ccons 重评」段改为 v5 口径（证据腿×2 轮，Sevi 同源 fuse_sevi）。
  - 运行：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_confidence.py -q`——预期 Ccons 相关失败（Step 5 处理）。

- [ ] **Step 5: test_closed_confidence.py 适配**

  - `test_reconsistency_scores_with_frames_multimodal` → 改名/改写 `test_reconsistency_sevi_via_evidence_legs`：`_ScriptedConfLLM` 改回平契约（`{"tags": [{"tag_id", "score", "reason"}]}`）；断言每轮 2-3 腿调用（visual 腿启用时带帧 parts）、Sevi = fuse_sevi 期望值。
  - `test_apply_confidence_full_flow`、`test_confidence_uses_spec_config`、`test_confidence_none_config_matches_settings`：期望值按「mock 模式 D 单标签哈希分」重算（哈希键 `scorer_evi|{leg}|{run_id}|{tag_id}`——与生成时同键同分，若标签经 produce 生成则 Ccons=1.0；手工构造标签则按哈希分算方差）。MockLLM 走模式 D：单标签 tags 槽 + 材料含场景行 → `score>=3` 引 scene。
  - `test_apply_confidence_degrades_when_llm_fails`、`test_apply_confidence_v5_vocab_evidence_scores_partial`、`test_apply_confidence_never_raises`、`test_apply_confidence_empty_tags`、`test_apply_confidence_missing_evidence_scores_degrades`：走新路径后应仍绿（降级/占位语义不变），失败则修期望。
  - `test_verify_evidence_prompt_structure`、`test_verify_evidence_prompt_no_evidence_placeholder`、`test_apply_confidence_threads_applicability_reason`：Cver 不动，应仍绿。

- [ ] **Step 6: mock.py 删模式 A**

  - 删除 `_closed_output`、`_CLOSED_MARKER`、`_CLOSED_THREE_MODALITIES_MARKER`、`_CLOSED_TWO_MODALITIES_MARKER`、`_SELECT_PROB`、`_pick_evidence`（确认无他处引用后）。
  - `complete()` 分发：删 `elif _CLOSED_MARKER in text: out = _closed_output(text, run_id)`；`_SCORER_STAND_HEADER` 双锚分支保留并前移注释（不再需要「先于 _CLOSED_MARKER」的次序说明，改为「v5 唯一生成契约」）。
  - 模块 docstring：删模式 A 段、模式重编号（B/C/D → 保留字母不变亦可，注明 A 已退役）；「场景证据（Task 6）」段改为仅模式 D 描述。
  - 保留：`_CLOSED_TAG_RE`（模式 D 用）、`_SCENE_LINE_RE`、`_parse_scenes`、`_closed_verify_output`（Cver）。

- [ ] **Step 7: 全套件验证**

  Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/ -q`
  Expected: 除 3 个预存失败外全绿。重点盯 `tests/test_generation_closed.py`（v5 集成段经 mock 模式 D）与 `tests/test_closed_eval.py`（评测 worker 端到端走 mock）。

- [ ] **Step 8: Commit**

  ```bash
  git add -A && git commit -m "refactor(closed): Ccons 重评切 v5 证据腿、closed 转 builds_prompt、mock 模式 A 退役"
  ```

### Task 3: parse/templates/registry 旧契约常量删除

**Files:**
- Modify: `src/tagplatform/services/generation/closed/parse.py`
- Modify: `src/tagplatform/capabilities/prompts/templates.py`
- Modify: `src/tagplatform/capabilities/prompts/registry.py`
- Modify: `src/tagplatform/capabilities/prompts/__init__.py`
- Test: `tests/test_generation_closed.py`、`tests/test_prompts.py`、`tests/test_ablation_modality.py`

**Interfaces:**
- Consumes: Task 1/2 后 `parse_closed_output`、四个 CLOSED_TEMPLATE/RETRY 常量已无 src 消费者（除 registry/prompts __init__ 展示层）。
- Produces: `parse.py` 只余平契约族（`parse_unified_output` 等）；prompts 包 `MODES == ()`（GET /api/v1/prompts 返回空列表）；registry closed 组只含 SCORER_*/核验/说明条目。

- [ ] **Step 1: parse.py 删 v4 契约族**

  删除：`parse_closed_output`、`_validate_closed_items`、`_check_five_point_score`、`_CLOSED_REQUIRED`、`_CLOSED_MODALITIES`、`_CLOSED_MODALITIES_NO_FRAME`。保留：`LLMParseError`、`_bad_element`、`_FENCE_RE`、`_strip_code_fence`、`_reject_duplicate_keys`、`_parse_keyed_tags`（平契约共用顶层）、`_SCENE_REF_RE`（scorer.extract_evidence 用）、`_validate_unified_items`、`parse_unified_output`。docstring 重写（v4 契约历史段压缩为退役注记）。

- [ ] **Step 2: templates.py 删常量、改说明**

  删除 `CLOSED_TEMPLATE_TEXT`、`CLOSED_TEMPLATE_NO_FRAME_TEXT`、`CLOSED_RETRY_HINT`、`CLOSED_RETRY_HINT_NO_FRAME`。重写四个说明常量（保留常量名）：
  - `CLOSED_ASSEMBLY_NOTE`：v5 组装说明（SCORER_TEMPLATE_TEXT 五槽 {goal}/{stand}/{tags}/{input}/{format}；tags 槽=render_multi_dir_candidate_block；input 槽=relevance/desc/dialogue/visual 各材料；visual 腿带帧 parts；帧预算语义保留）。锚词保留「原始资产插入位置」「关键帧」（test_prompts 断言）。
  - `CLOSED_CONFIDENCE_ASSETS_NOTE`：Ccons=证据腿重评（不再以 spec.prompt_text 起头）；Cver 不变；Cmod 纯本地。锚词保留「携带资产」「关键帧」。
  - `CLOSED_CONFIDENCE_CCONS_NOTE`：新口径（desc/dialogue(/visual) 腿各 2 轮、fuse_sevi、exp(−As/b)）。
  - `CLOSED_CONFIDENCE_CMOD_NOTE`：注明 v5 词表 desc/dialogue/visual 下恒占位 0.5+partial（Phase 4 重定义）。

- [ ] **Step 3: registry.py + prompts/__init__.py**

  - registry closed 组 items：删 4 个 legacy 条目；SCORER_*/核验/说明条目保留（`test_registry_covers_all_central_constants` 守门自动同步）。
  - `prompts/__init__.py`：`MODES = ()`、`_MODE_TEMPLATES = {}`、`REQUIRED_PLACEHOLDERS = {}`；删 `CLOSED_TEMPLATE_TEXT` import 与 `__all__` 条目；docstring 注明 closed 转自拼（builds_prompt=True）后无外部模板 mode。`ALLOWED_FIELDS`/`render_prompt`/`get_prompt` 保留（未知 mode 抛 ValueError 语义不变）。

- [ ] **Step 4: 测试处置**

  - `tests/test_generation_closed.py`：删除 `test_parse_closed_*` 全族（1555-1926 区间的 v4 契约测试）与 `test_closed_template_tags_contract`、`test_closed_template_example_parses`（模板本体已删；平契约测试在 test_closed_scorer）。
  - `tests/test_prompts.py`：`test_template_constant_placeholders_and_syntax` 参数化 `["closed"]` → 删参（无 mode）；`test_prompts_endpoint_contract_filter_and_non_admin_read` 断言 rows `== []`、`mode=closed` 过滤返回 `[]`；`test_registry_closed_assembly_notes` 按 Step 2 新锚词改断言。
  - `tests/test_ablation_modality.py`：删除 `test_parse_two_column_contract`。
  - 运行全套件（允许 3 预存失败）。

- [ ] **Step 5: Commit**

  ```bash
  git add -A && git commit -m "refactor(closed): 删 v4 嵌套契约解析与双模板常量——prompts mode 清空、说明文案换 v5 口径"
  ```

### Task 4: run_config scorer 字段退役 + 评测 API + 旧 run 重试守卫

**Files:**
- Modify: `src/tagplatform/services/generation/closed/run_config.py`
- Modify: `src/tagplatform/services/eval/service.py`（retry 守卫）
- Modify: `src/tagplatform/api/routers/eval.py`
- Modify: `src/tagplatform/orchestration/eval.py`
- Test: `tests/test_closed_run_config.py`、`tests/test_api_eval.py`、`tests/test_closed_eval.py`、`tests/test_generation_closed.py`（_v5_config fixture）

**Interfaces:**
- Consumes: Task 1 后无人读 `cfg.scorer`；Task 2 后 mock/producer 与 scorer 键无关。
- Produces: `ClosedRunConfig` 无 `scorer` 字段；`meta_config()["scorer"] = {"scorer": "v5", "relevance_batch", "evi_weights"}`（"v5" 为常量留痕）；`config_from_meta` 对非 v5 meta 抛 `ValueError`；`service.retry` 对 legacy run 早期拒绝（`EvalValidationError`）；API `ClosedScorerConfigRequest` 仅余 `relevance_batch`/`scorer_evi_weights`；`config-defaults` 17 键。

- [ ] **Step 1: run_config.py**

  - 删 `scorer` 字段与 `_SCORER` 常量；`from_settings`/`resolve_eval_config` 同步删（partial 键集 18→17，docstring 键清单更新）。
  - `meta_config`：scorer 组 `"scorer": "v5"`（模块级常量 `_SCORER_ARM = "v5"`）；注释注明「臂已退役、恒 v5 留痕，读侧（前端 summary）与重试守卫按此识别」。
  - `config_from_meta`：scorer 组缺失或 `scorer != "v5"` → `raise ValueError("legacy 评分臂已退役（2026-12-16 Phase 5），该 run 配置无法重建——请以 v5 臂重跑全量评测")`；四组严格度其余不变。

- [ ] **Step 2: service.py retry 早期守卫**

  `retry()` 锁外守卫段（「无起跑指纹」守卫块之后、xlsx 指纹之前）插入：
  ```python
  scorer_group = (meta.get("config") or {}).get("scorer") or {}
  if scorer_group.get("scorer", "legacy") != "v5":
      raise EvalValidationError(
          "该 run 是已退役的 legacy 评分臂产物，原地重试不再支持——"
          "请以 v5 臂重跑全量评测")
  ```
  位置必须早于锁内翻转与归档（Review Focus 1）。`config_from_meta` 调用点保留（守卫通过后重建）。

- [ ] **Step 3: API/编排层**

  - `routers/eval.py`：`ClosedScorerConfigRequest` 删 `scorer` 字段（`extra="forbid"` 使旧客户端发该键得 422）；docstring 更新。
  - `orchestration/eval.py`：`get_closed_config_defaults` 删 `scorer=config.scorer` 行；`ClosedConfigDefaultsOut` 删 `scorer` 字段（模型定义处同步，注释 18→17 键）。
  - `service.py` start 段的 `config.scorer` 引用已在 Task 1 清零（复核 grep `\.scorer` 无残留读点）。

- [ ] **Step 4: 测试处置**

  - `tests/test_closed_run_config.py`：`test_defaults_scorer_legacy` → 删（改名 `test_defaults_no_scorer_field`：断言 `ClosedRunConfig` 无 `scorer` 属性/`dataclasses.fields` 不含）；`test_partial_scorer_keys` → 改二键覆盖（scorer 键传入被忽略——partial 未知键忽略语义）；meta_config 测试：`meta["scorer"]["scorer"] == "v5"` 恒常量；`config_from_meta`：新增 legacy meta（显式 `scorer: "legacy"`）与旧三组 meta 两个用例断言 `ValueError`。
  - `tests/test_api_eval.py`：`test_start_with_scorer_v5_meta_version_7` → 改「不带 scorer 键默认 v5、meta version 7」；新增「请求带 `scorer` 键 → 422」；config-defaults 断言 17 键。
  - `tests/test_closed_eval.py`：retry 测试的 meta 夹具补 scorer 组（`{"scorer": "v5", "relevance_batch": 25, "evi_weights": "0.5,0.5,0.0"}`）；新增两个守卫用例：`scorer: "legacy"` meta → retry 400 且**未归档未翻转**（断言 `retries/` 目录不存在、meta.json 未变）；无 scorer 组（旧三组 meta）→ 同样拒绝。
  - `tests/test_generation_closed.py`：`_v5_config` fixture 删 `scorer="v5"` kwarg。
  - 运行全套件（允许 3 预存失败）。

- [ ] **Step 5: Commit**

  ```bash
  git add -A && git commit -m "refactor(closed): scorer 双臂配置退役——字段删除、meta 恒留痕 v5、legacy run 重试显式拒绝、API 17 键"
  ```

### Task 5: 前端撤评分臂单选

**Files:**
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx`
- Modify: `frontend/src/api/eval.ts`
- Modify: `frontend/src/components/RunConfigSummary.tsx`（注释级）
- Test: `frontend/src/pages/closed-eval/ClosedEval.test.tsx`、`frontend/src/api/eval.test.ts`

**Interfaces:**
- Consumes: Task 4 的 17 键 defaults 与「请求带 scorer 键 422」。
- Produces: 表单无评分臂 Radio；`ClosedScorerConfig` 类型仅 `relevance_batch`/`scorer_evi_weights`；`RunConfigSummary` 对 meta scorer 组（含旧 run 的 legacy 值）照常渲染。

- [ ] **Step 1: ClosedEval.tsx**

  删 `scorerArm` 表单字段与 Radio.Group（「评分臂」单选）、`scorerArm` state 类型键；submit 的 scorer 组构造删 `scorer: values.scorerArm` 行；面板文案「评分与排序配置」保留，字段序：输入档位 → 相关性批大小 → 评分臂证据权重 → 排序旋钮。`pruneEmpty` 语义不变（relevance_batch/scorer_evi_weights 显式 0 保留不适用——均为正数/串）。

- [ ] **Step 2: api/eval.ts**

  `ClosedScorerConfig` 删 `scorer` 字段；`ClosedConfigDefaults` 删 `scorer` 键；注释更新（「评分臂已退役，v5 恒走；scorer 组余两键」）。

- [ ] **Step 3: RunConfigSummary.tsx**

  `SCORER_LABELS` 保留 `scorer: '评分臂'`（meta 恒 v5、旧 run 显示 legacy——读侧兼容）；注释补一句。`GROUPS` 过滤逻辑不动（旧 run 无 scorer 组则不渲染该组——既有行为）。

- [ ] **Step 4: 测试**

  - `ClosedEval.test.tsx`：删评分臂 Radio 断言/交互用例；补「提交载荷 scorer 组不含 scorer 键」断言；defaults 夹具删 `scorer` 键。
  - `eval.test.ts`：`ClosedConfigDefaults` 夹具 17 键；`startRun` scorer 组序列化用例删 scorer 字段。
  - Run: `cd frontend && npx vitest run && npx tsc --noEmit`。全绿。

- [ ] **Step 5: Commit**

  ```bash
  git add -A && git commit -m "feat(web): 撤评分臂单选——v5 恒走，评分臂配置组余批大小与证据权重"
  ```

### Task 6: 全量回归 + 预存失败顺手修 + 文档收口

**Files:**
- Modify: `tests/test_library_xlsx.py`、`tests/test_baseline_migration.py`（视调查结果）
- Modify: `docs/2026-12-14-closed-scorer-refactor-design.md`（Phase 5 状态）

**Interfaces:**
- Consumes: Task 1-5 全部合入本分支。
- Produces: 分支终态——全套件绿（理想含 3 个预存失败修复）；设计文档标注 Phase 5 已执行。

- [ ] **Step 1: 后端 + 前端全量回归**

  `PYTHONPATH=src .venv/bin/python -m pytest tests/ -q` 与 `cd frontend && npx vitest run && npx tsc --noEmit`。逐项核对无新失败。

- [ ] **Step 2: 顺手修 3 个预存失败（用户已批准）**

  - `test_library_xlsx.py::test_real_movietags_xlsx`：235≠236 断言——先确认真实 xlsx 行数与解析器行为哪边对（数据文件为准），再修断言或解析（预期一行）。
  - `test_baseline_migration.py::test_baseline_upgrade_idempotent_and_downgrade[False/True]`：先跑单测看 traceback 归因；若是环境/schema 漂移类非平凡问题，**不强行修**——在分支提交信息与 PR 描述里留 note（超出本计划范围）。
  - 修不了的不阻塞收尾（Global Constraints 本就允许这 3 个失败）。

- [ ] **Step 3: 设计文档收口**

  `docs/2026-12-14-closed-scorer-refactor-design.md`：§10 Phase 5 条目改「已执行（2026-12-16，分支 closed-scorer-phase5，待 ab15 验收合入）」；§0 追加第 9 条拍板（Phase 5 执行时序：ab15 验收前不合入；Ccons 随行切 v5 证据腿；旧 run 重试拒绝 legacy）。

- [ ] **Step 4: Commit**

  ```bash
  git add -A && git commit -m "test+docs: Phase 5 收口——预存失败修复与设计文档状态更新"
  ```
