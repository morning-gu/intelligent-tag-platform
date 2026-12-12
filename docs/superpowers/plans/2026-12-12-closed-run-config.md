# 闭环评测起跑配置（per-run config）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 闭环评测起跑请求按分组携带 per-run 配置（召回/排序/置信度），run 级快照注入管线、meta 全量留痕、前端分组折叠表单 + 详情配置摘要；评测链接入 Craw 置信度（默认关，二值语义）。

**Architecture:** 请求级 partial → `resolve_eval_config` 起跑一次解析成 resolved `ClosedRunConfig` 快照 → `AssemblyContext.closed_config` → `GenerationSpec.closed_config` → producer/confidence 统一读 `run_config.config_for_spec(spec)`（None 回落 settings，生产链行为不变）。max_tags 走既有 `GenerationPolicy` 通道（policy_json）。

**Tech Stack:** Python 3.11 / FastAPI / pydantic / pytest（后端）；React 19 + antd v6 + vitest（前端）。

**Spec:** `docs/superpowers/specs/2026-12-12-closed-run-config-design.md`（已批准，含全部裁决）

## Global Constraints

- 分层红线：`services/generation/**`、`services/eval/**` 不得 import fastapi / sqlalchemy / `capabilities.storage`（tests/test_layering.py AST 检查，每任务收尾跑）
- 评测链 DB 零写入红线不变
- None≠0 纪律：缺数据一律 null「暂无」，不落 0
- 生产链（tasks/runner.py）行为逐字节不变：`closed_config=None` 回落 settings（既有测试全绿是硬门）
- 评测 confidence 二值语义：enabled=false 或整体降级 → null；Sevi 不透出到评测行
- meta 留痕：`config` 键 = 生效值全集；顶层 `closed_recall_mode`/`closed_frame_budget` 双写保留
- 前端：antd 默认蓝，不引新 UI/图表库；未填项不发（0 与 false 是合法显式值必须发）
- 测试命令：仓库根 `pytest tests/<file> -v`；前端 `cd frontend && npm test`（vitest run）
- 提交信息：conventional commits 中文（`feat(closed): ...` / `feat(eval): ...` / `feat(frontend): ...`），尾行 `Co-Authored-By: Claude Code <noreply@anthropic.com>`

## Review Focus

1. **生产链回归**：`closed_config=None` 时 producer/confidence 输出须与现状逐字节一致（错一处 = 生产生成结果漂移）。→ Task 2/3 各含"None 回落 = 旧输出"对照测试；Task 2/3/4 收尾跑 `pytest tests/test_generation_closed.py tests/test_closed_confidence.py tests/test_task_runner.py -v` 全绿。
2. **权重串非法输入**：非三数/负数/和零 → 400 带参数名（不是 422、不是 500）。→ Task 5 测试 `test_start_run_invalid_weight_string_400`。
3. **0 与 false 的载荷语义**：前端 `frame_budget=0`（纯文本臂）与 `generate_recall=false` 必须随载荷发出，undefined/null 才是不发（漏了 = 用户选不了 0 值臂）。→ Task 6 测试 `起跑：帧预算填 0 随载荷发出`。
4. **评测 confidence 二值语义**：enabled=true 但 `apply_confidence` 整体降级（返回空）→ 全行 null，不回落 Sevi。→ Task 4 测试 `test_confidence_degraded_all_null`。
5. **老 run 容错**：`GET /runs/{run_id}/config` 遇无 config 键/截断 meta → `{"config": null}` 不 500；前端渲染「暂无（旧 run 未留痕）」。→ Task 5 测试 + Task 7 组件测试。

---

### Task 1: `run_config.py`——ClosedRunConfig 与权重解析收口

**Files:**
- Create: `src/tagplatform/services/generation/closed/run_config.py`
- Modify: `src/tagplatform/settings.py:265-303`（两个权重 property 委托 `parse_weight_triple`）
- Test: `tests/test_closed_run_config.py`（新建）

**Interfaces:**
- Produces（后续任务依赖，签名钉死）:
  - `parse_weight_triple(raw: str, name: str) -> tuple[float, float, float]`——三非负数逗号串、和>0、按和归一化；非法抛 `ValueError`（消息含 `name` 与原文）
  - `@dataclass(frozen=True) class ClosedRunConfig`——字段与缺省：`recall_mode="per_dir"`, `recall_multiplier=5`, `recall_per_dir_cap=50`, `batch_size=5`, `frame_budget=10`, `generate_recall=False`, `generate_recall_count=20`, `generate_recall_min_cos=0.45`, `recall_lambda=6`, `recall_top_k=50`, `max_tags=10`, `selection_threshold=0.5`, `sf_weights=(0.2, 0.5, 0.3)`, `gate_threshold=0.75`, `evi_weights=(0.3, 0.3, 0.4)`, `confidence_enabled=False`, `confidence_weights=(0.45, 0.30, 0.25)`, `confidence_variance_tolerance=0.2`, `confidence_fusion_j=0.5`
  - `from_settings(settings) -> ClosedRunConfig`——生产链回落形态：settings 现值；`sf_weights`/`gate_threshold` 恒常量；`confidence_enabled=settings.closed_confidence_enabled`
  - `config_for_spec(spec) -> ClosedRunConfig`——`spec.closed_config` 非 None 原样返回，否则 `from_settings(get_settings())`（settings 用函数内延迟 import，镜像 settings.py:310 的 `parse_direction_weights` 先例）
  - `resolve_eval_config(settings, partial: dict | None) -> ClosedRunConfig`——评测起跑解析：partial 键集固定为 15 键（请求 JSON 字段名）：`recall_mode, recall_multiplier, recall_per_dir_cap, batch_size, frame_budget, generate_recall, max_tags, selection_threshold, sf_weights, gate_threshold, evi_weights, enabled, weights, variance_tolerance, fusion_j`（映射：`enabled` → confidence_enabled、`weights` → confidence_weights、`max_tags` 直取）；各键覆盖 ?? settings 回落；**例外**：`confidence_enabled` ?? False（不回落 settings）；`sf_weights`/`gate_threshold`/`max_tags` ?? 常量缺省；三个权重串键（`sf_weights`/`evi_weights`/`weights`）经 `parse_weight_triple` 解析（非法 ValueError 外抛，编排层 catch → 400）；partial 为 None/空 → 全缺省
  - `meta_config(config: ClosedRunConfig) -> dict`——D4 生效值全集，三分组形态：`{"recall": {...10 键}, "ranking": {max_tags, selection_threshold, sf_weights, gate_threshold, evi_weights}, "confidence": {enabled, weights, variance_tolerance, fusion_j}}`；三组权重以归一化逗号串落（如 `"0.2,0.5,0.3"`，与 settings 款式一致）

- [ ] **Step 1: 写失败测试**

`tests/test_closed_run_config.py` 覆盖：`parse_weight_triple` 合法/比例归一化（"3,3,4" → (0.3,0.3,0.4) 容差 1e-9）/非三数/负数/和零/非数字各抛 ValueError 且消息含参数名；`resolve_eval_config` 空 partial 全缺省（confidence_enabled False）、单键覆盖（frame_budget=0 生效）、`enabled=True` 覆盖、权重串覆盖、非法权重串外抛 ValueError；`from_settings` 读 settings 值且 sf/gate 取常量、confidence_enabled 跟 settings；`meta_config` 三分组键集与串格式。

- [ ] **Step 2: 跑测试确认失败**

Run: `pytest tests/test_closed_run_config.py -v`
Expected: FAIL（ModuleNotFoundError: run_config）

- [ ] **Step 3: 实现 run_config.py**

纯 stdlib（dataclasses/typing），零 tagplatform import（`config_for_spec` 内 settings 延迟 import 除外）。模块 docstring 说明 partial 键名契约与两个例外（confidence_enabled 评测缺省 False、sf/gate/max_tags 常量缺省）。

- [ ] **Step 4: settings.py 两个 property 委托**

`closed_evi_weight_values`/`closed_confidence_weight_values`（settings.py:265-303）改为函数内 `from tagplatform.services.generation.closed.run_config import parse_weight_triple` 后调用（name 传各自字段名，错误消息保持含字段名——既有测试断言消息文案，若断言具体措辞则同步微调断言）。延迟 import 镜像同文件 `tag_value_weights` 先例（settings.py:310 附近）。

- [ ] **Step 5: 跑新旧测试**

Run: `pytest tests/test_closed_run_config.py -v && grep -rn "closed_evi_weight\|closed_confidence_weight" tests/ -l | head -5`（对命中的既有测试文件逐个跑，如 test_generation_closed.py/test_closed_confidence.py）
Expected: 新测试 PASS，既有权重解析测试全绿

- [ ] **Step 6: Commit**

```bash
git add src/tagplatform/services/generation/closed/run_config.py src/tagplatform/settings.py tests/test_closed_run_config.py
git commit -m "feat(closed): run_config 配置对象与权重解析收口（评测 per-run 配置地基）"
```

---

### Task 2: `GenerationSpec.closed_config` + producer 读法收口（gate/sf 可配）

**Files:**
- Modify: `src/tagplatform/services/generation/base.py:120-138`（GenerationSpec 加字段）
- Modify: `src/tagplatform/services/generation/closed/producer.py`（读点收口）
- Test: `tests/test_generation_closed.py`（追加）

**Interfaces:**
- Consumes: Task 1 的 `ClosedRunConfig`、`config_for_spec`
- Produces: `GenerationSpec.closed_config: object | None = None`（与既有 `library: object | None` 同款形态，避免 base→closed import）；producer 全部配置读点经 `cfg = config_for_spec(spec)`（producer.py:233 附近一次取值贯穿 produce；`_resolve_frame_parts` 内自取）

- [ ] **Step 1: 写失败测试**

`tests/test_generation_closed.py` 追加（沿用文件内既有 producer 测试的 spec/夹具构造方式）：
- `test_producer_none_config_matches_defaults`：`spec.closed_config=None` 与显式 `from_settings(settings)` 产出逐字节一致（sf/relevance/confidence/evidence_scores 全比较）
- `test_gate_threshold_changes_drop`：低 gate（如 0.25，A=2 仍 (2-1)/4=0.25 不小于 0.25 → 保留）下原先被门控丢弃的判定进入输出（对照默认 0.75 时被丢）
- `test_sf_weights_change_ranking`：极端权重（如 (0.9, 0.05, 0.05)）改变 selected 的 sf 序（构造两项 Semb 差异大的判定）
- `test_frame_budget_from_config`：config.frame_budget=0 时 `_resolve_frame_parts` 返回空列表（纯文本臂）

- [ ] **Step 2: 跑测试确认失败**

Run: `pytest tests/test_generation_closed.py -v -k "gate_threshold or sf_weights or none_config or frame_budget_from_config"`
Expected: 新增 4 例 FAIL（无 closed_config 字段/仍读 settings）

- [ ] **Step 3: 实现**

base.py GenerationSpec 尾部加 `closed_config: object | None = None`（注释一行：闭环 run 级配置快照，None=生产链回落 settings）。producer.py 改动点：
- `_resolve_frame_parts`（producer.py:145-187）：`budget = config_for_spec(spec).frame_budget`
- `produce`（producer.py:233-284）：`cfg = config_for_spec(spec)`；`closed_generate_recall`/`count`/`min_cos`（241-248）、`batch_size`（261）、`recall_mode`（262）、`multiplier`/`lambda_`/`per_dir_cap`（273-276）、`recall_top_k_per_type`（284）全改读 `cfg`
- 门控（producer.py:428）：`if (it["applicability"] - 1) / 4 < cfg.gate_threshold:`（0.75 时与 `applicability < 4` 等价——(A−1)/4 二进制精确）；warning 文案同步引用 cfg 值
- Sf 终分（producer.py:461-462）：`a, b, c = cfg.sf_weights` 后 `sf = (a * candidate.score + b * s_app + c * s_evi)`
- 选择门槛（producer.py:531）：`threshold = cfg.selection_threshold`
- 三模态权重（producer.py:335）：`w_content, w_scene, w_frame = cfg.evi_weights`；第 579-581 行 confidence 处的 s_evi 复用同一组 `w_*`

- [ ] **Step 4: 跑测试确认通过（含回归）**

Run: `pytest tests/test_generation_closed.py tests/test_task_runner.py -v`
Expected: 全 PASS（既有测试零改动全绿 = 生产链不变红线）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/base.py src/tagplatform/services/generation/closed/producer.py tests/test_generation_closed.py
git commit -m "feat(closed): producer 配置读点收口 spec.closed_config，Sf 权重与门控开放可配"
```

---

### Task 3: confidence 读 `spec.closed_config`

**Files:**
- Modify: `src/tagplatform/services/generation/closed/confidence.py:623-635`
- Test: `tests/test_closed_confidence.py`（追加）

**Interfaces:**
- Consumes: Task 1 `config_for_spec`
- Produces: `apply_confidence` 权重/参数读 `cfg = config_for_spec(spec)`——`cfg.confidence_weights`、`cfg.confidence_variance_tolerance`、`cfg.confidence_fusion_j`、`cfg.evi_weights`；`_resolve_frame_parts(spec)` 不动（Task 2 已改）

- [ ] **Step 1: 写失败测试**

追加：`test_confidence_uses_spec_config`——spec 携带非默认 `ClosedRunConfig`（confidence_weights 如 (1.0, 0.0, 0.0)、b、j、evi_weights 各异），MockLLM 输出固定，断言 Craw = 1.0·Ccons + 0·Cver + 0·Cmod、报告头部公式行含 (1.00, 0.00, 0.00)；`test_confidence_none_config_matches_settings`——`closed_config=None` 与 settings 现值输出一致（回归锚）。

- [ ] **Step 2: 跑测试确认失败**

Run: `pytest tests/test_closed_confidence.py -v -k "spec_config"`
Expected: 新增 FAIL

- [ ] **Step 3: 实现**

`apply_confidence`（confidence.py:623-635）settings 读取段（625-629）换成 `cfg = config_for_spec(spec)` + 四个字段；`_render_report` 传参沿用现有形参（weights/b/j 已是形参，仅取值来源变）。

- [ ] **Step 4: 跑测试确认通过**

Run: `pytest tests/test_closed_confidence.py tests/test_task_runner.py -v`
Expected: 全 PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/closed/confidence.py tests/test_closed_confidence.py
git commit -m "feat(closed): 置信度计算参数改读 spec.closed_config（None 回落 settings）"
```

---

### Task 4: 评测服务——start(config)、worker 置信度二值语义、meta.config 留痕

**Files:**
- Modify: `src/tagplatform/services/generation/assemble.py:143-212`（AssemblyContext 加字段 + build_spec 透传）
- Modify: `src/tagplatform/services/eval/service.py`（start/_EvalJob/_worker/_produced_rows/meta）
- Test: `tests/test_closed_eval.py`（追加）

**Interfaces:**
- Consumes: Task 1 `ClosedRunConfig`/`resolve_eval_config`/`meta_config`；Task 3 `apply_confidence`
- Produces:
  - `AssemblyContext.closed_config: object | None = None`（新尾字段）；`build_spec` 填 `spec.closed_config = context.closed_config`
  - `ClosedEvalService.start(dataset_id, movies, concurrency=DEFAULT_CONCURRENCY, *, library=None, gt_path=None, dataset_root=None, library_xlsx_path=None, library_xlsx_md5=None, config: ClosedRunConfig | None = None, wait=False)`——config None → `resolve_eval_config(self.settings, None)`；`load_assembly_context("closed", library=library, policy_json=json.dumps({"max_tags": config.max_tags}))`；context 装配后 `context.closed_config = config`
  - `_EvalJob.config: ClosedRunConfig`（新字段，起跑快照）
  - `_produced_rows`：`"confidence": tag.confidence`（None 透传，sf 键不动）
  - meta：`"config": meta_config(config)`；顶层 `"closed_recall_mode": config.recall_mode`、`"closed_frame_budget": config.frame_budget`（替换 settings 直读，双写保留）

- [ ] **Step 1: 写失败测试**

`tests/test_closed_eval.py` 追加（沿用既有 `eval_setup`/`svc` 夹具与 MockLlm）：
- `test_start_default_config_confidence_off`：缺省起跑 → meta.config.confidence.enabled 为 False、config 各键=缺省值、raw 行 confidence 为 None
- `test_start_config_overrides_flow_to_meta`：config 覆盖 recall_mode/global、frame_budget=0 → meta.config 全量留痕生效值 + 顶层双写键同值
- `test_confidence_enabled_runs_craw`：enabled=True 起跑 → raw 行 confidence 非 None 非 0（MockLlm 同 run_id 重调 Ccons=1.0 可预期）、`run_dir/audit/` 出现 MD 报告
- `test_confidence_degraded_all_null`：enabled=True + mock 使 apply_confidence 整体抛错（内部兜底返回空）→ raw 行全 confidence None（Review Focus 4：不回落 Sevi）
- `test_max_tags_via_policy`：config.max_tags=5 → 产出 ≤5 且 meta.config.ranking.max_tags=5

- [ ] **Step 2: 跑测试确认失败**

Run: `pytest tests/test_closed_eval.py -v -k "config or confidence"`
Expected: 新增 FAIL（start 无 config 形参）

- [ ] **Step 3: 实现**

assemble.py：`AssemblyContext` 尾加 `closed_config: object | None = None`；`build_spec` 的 GenerationSpec 构造加 `closed_config=context.closed_config`。service.py：start 加 config 形参与解析、policy_json 组装、context.closed_config 赋值、_EvalJob.config、meta.config/双写键；`_run_movie` produce 成功后（`self._write_llm_raw` 前）插入置信度分支——

```python
if job.config.confidence_enabled:
    results = apply_confidence(tags, spec, title, None, self._llm,
                               report_dir=run_dir / "audit")
    if not results:
        for tag in tags:
            tag.confidence = None
    else:
        for tag, result in zip(tags, results):
            if result.c_raw is None:
                tag.confidence = None
else:
    for tag in tags:
        tag.confidence = None
```

（run_dir 本函数已算 `Path(self.settings.eval_output_root) / job.run_id`——镜像 `_write_llm_raw` 的取法；apply_confidence 模块级 import）。`_produced_rows` confidence 键改 None 透传。

- [ ] **Step 4: 跑测试确认通过（含回归）**

Run: `pytest tests/test_closed_eval.py tests/test_api_eval.py -v`
Expected: 全 PASS（既有用例不因 confidence 键 null 而崩——若既有断言 `confidence==0.0` 需按新语义改为 None，逐处核对属预期语义变更）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/assemble.py src/tagplatform/services/eval/service.py tests/test_closed_eval.py
git commit -m "feat(eval): 评测起跑 per-run 配置注入 worker，置信度二值语义 + meta.config 全量留痕"
```

---

### Task 5: API 请求模型 + 编排层 + 两个新端点

**Files:**
- Modify: `src/tagplatform/api/routers/eval.py:75-97`（请求模型）+ 新端点
- Modify: `src/tagplatform/orchestration/eval.py`（create_eval_run + 两个用例）
- Test: `tests/test_api_eval.py`（追加）

**Interfaces:**
- Consumes: Task 1 `resolve_eval_config`/`meta_config`；Task 4 `service.start(config=...)`
- Produces:
  - 请求模型（`extra="forbid"`，全字段 None=未覆盖）：`ClosedRecallConfigRequest{recall_mode: Literal["per_dir","global"]|None, recall_multiplier: int|None=Field(ge=1), recall_per_dir_cap: int|None=Field(ge=0), batch_size: int|None=Field(ge=1), frame_budget: int|None（无界——负值合法三态）, generate_recall: bool|None}`；`ClosedRankingConfigRequest{max_tags: int|None=Field(ge=0), selection_threshold: float|None=Field(ge=0,le=1), sf_weights: str|None, gate_threshold: float|None=Field(ge=0,le=1), evi_weights: str|None}`；`ClosedConfidenceConfigRequest{enabled: bool|None, weights: str|None, variance_tolerance: float|None=Field(gt=0), fusion_j: float|None=Field(ge=0,le=1)}`
  - `StartRunRequest` += `recall/ranking/confidence` 三可选字段
  - 编排 `create_eval_run(service, dataset, movies, concurrency, *, library_xlsx_path, gt_path=None, dataset_root=None, recall=None, ranking=None, confidence=None)`：三模型 `model_dump(exclude_none=True)` 合并 flat partial（键名 = Task 1 partial 契约）→ `resolve_eval_config` try/except ValueError → 400（detail 原文）
  - `GET /api/v1/eval/closed/config-defaults` → `ClosedConfigDefaultsOut`（15 键 flat，键名同请求字段；值 = `resolve_eval_config(service.settings, None)` 各字段，权重三组为归一化串；`enabled=False` 为评测缺省）
  - `GET /api/v1/eval/closed/runs/{run_id}/config` → `RunConfigOut{config: dict | None}`：`_run_dir` 守卫 → meta.json `config` 键（缺失/截断/非 dict → null，读侧容错 `_read_json_object` 同款）

- [ ] **Step 1: 写失败测试**

`tests/test_api_eval.py` 追加（沿用文件内既有 TestClient/admin 夹具）：
- `test_start_run_with_config_groups`：POST /runs 带 recall.frame_budget=0 + ranking.sf_weights="0.1,0.6,0.3" + confidence.enabled=true → 200 run_id；随后 GET runs/{id}/config 回三组生效值
- `test_start_run_invalid_weight_string_400`（Review Focus 2）：sf_weights="a,b,c" → 400 detail 含 sf_weights；负数权重、两数串同测
- `test_start_run_rejects_unknown_config_field`：recall 分组塞未知键 → 422（extra=forbid）
- `test_config_defaults_endpoint`：GET config-defaults → 15 键全在、enabled=False、sf_weights="0.2,0.5,0.3"
- `test_run_config_old_run_returns_null`（Review Focus 5）：手工造无 config 键的 meta 目录 → `{"config": null}` 不 500
- `test_run_config_path_traversal_404`：run_id `../x` → 404（`_run_dir` 守卫既有口径）

- [ ] **Step 2: 跑测试确认失败**

Run: `pytest tests/test_api_eval.py -v -k "config"`
Expected: 新增 FAIL

- [ ] **Step 3: 实现**

routers/eval.py 三模型 + StartRunRequest 扩展 + POST /runs 端点把三字段传入编排（`payload.recall` 等直接传模型）；两个 GET 端点 `Depends(require_admin)` + service/settings 注入同既有端点。orchestration/eval.py：`create_eval_run` 扩展与校验；`get_closed_config_defaults(service)`；`get_run_config(settings, run_id)`（复用 `_run_dir` + `_read_json_object`——后者模块内已有，open 侧在用；闭环侧如未导入则补）。校验序插在 `_resolve_start_inputs` 之后、service.start 之前（422 路径输入先于 400 语义校验，与既有 `θ 门校验集中编排层` 模式一致）。

- [ ] **Step 4: 跑测试确认通过（含回归）**

Run: `pytest tests/test_api_eval.py tests/test_layering.py -v`
Expected: 全 PASS（routers import 编排零 fastapi 下沉，分层 lint 绿）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/api/routers/eval.py src/tagplatform/orchestration/eval.py tests/test_api_eval.py
git commit -m "feat(eval): 起跑请求三分组配置 + config-defaults / run config 端点（400/422 映射）"
```

---

### Task 6: 前端——api 类型 + 创建表单分组折叠

**Files:**
- Modify: `frontend/src/api/eval.ts`（类型 + getConfigDefaults）
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx:389-427`（handleStart 载荷组装）+ `:651-780`（Modal 表单区）
- Test: `frontend/src/api/eval.test.ts`、`frontend/src/pages/closed-eval/ClosedEval.test.tsx`（追加）

**Interfaces:**
- Consumes: Task 5 端点契约（15 键 flat defaults、三分组请求体）
- Produces:
  - `ClosedRecallConfig`/`ClosedRankingConfig`/`ClosedConfidenceConfig`（全可选接口，键名同后端请求字段）+ `StartRunRequest` += `recall?/ranking?/confidence?`
  - `ClosedConfigDefaults`（15 键）+ `getConfigDefaults(): Promise<ClosedConfigDefaults>`
  - 表单：Modal 宽 600→720；antd `Collapse` 三面板（召回配置/排序配置/置信度计算配置）默认收起；控件——recall_mode=Radio.Group（per_dir 分目录/global 全局）、数值=InputNumber、generate_recall/enabled=Switch、三组权重=各三个 InputNumber（表单名 `sfWeightsA/B/C` 等平铺，提交拼 `"a,b,c"`；三项"全填或全空"校验）；每项 `extra` 显示 `默认 {值}（服务端）`（defaults 端点数据，加载失败显示「默认值以服务端为准」不阻塞）；帧预算 extra 提示三态（`>0 按时长取前 N 中帧；0 纯文本；负 头/中/尾全量`）
  - `handleStart` 载荷组装：递归剔除 undefined/null（**0 与 false 必须保留**）；Collapse 收起不影响提交（Form 不 preserve 折叠态）

- [ ] **Step 1: 写失败测试**

`eval.test.ts`：`getConfigDefaults` GET 端点断言。`ClosedEval.test.tsx` 追加（沿用文件内 mock apiFetch 模式）：
- `创建表单：三折叠面板默认收起，展开召回面板见 6 控件与默认值角标`（mock defaults 响应）
- `起跑：帧预算填 0 随载荷发出`（Review Focus 3：`recall.frame_budget === 0` 断言）
- `起跑：未填分组不进载荷`（默认直接起跑 → 载荷无 recall/ranking/confidence 键）
- `起跑：填 confidence.enabled=true → 载荷 confidence.enabled===true`
- `起跑：权重三项拼串`（填 0.1/0.6/0.3 → sf_weights "0.1,0.6,0.3"）
- `权重残填被拦`（只填 a 不填 b/c → 表单错误不发请求）

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npm test -- ClosedEval eval.test`
Expected: 新增 FAIL

- [ ] **Step 3: 实现**

按 Interfaces 实现；defaults 在 Modal 打开时拉取（`setCreateOpen(true)` 触发 useEffect，失败静默降级文案）；载荷组装在 handleStart 内（值形态已平铺——`values.recallMode` 等表单名由实现者按现有 `movieMode` 平铺先例命名，提交时映射成分组对象）。

- [ ] **Step 4: 跑测试确认通过（含回归）**

Run: `cd frontend && npm test`
Expected: 全 PASS（既有 16 例起跑/轮询用例不破坏）

- [ ] **Step 5: Commit**

```bash
git add frontend/src/api/eval.ts frontend/src/api/eval.test.ts frontend/src/pages/closed-eval/ClosedEval.tsx frontend/src/pages/closed-eval/ClosedEval.test.tsx
git commit -m "feat(frontend): 新建闭环评测分组折叠配置表单（0/false 保留的载荷过滤）"
```

---

### Task 7: 前端——run 配置摘要（进行中卡片 + 报告视图）

**Files:**
- Create: `frontend/src/components/RunConfigSummary.tsx`
- Modify: `frontend/src/api/eval.ts`（getRunConfig + RunConfigGroups 类型）
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx:537-562`（进行中卡片）+ `:621-627`（报告卡片）
- Test: `frontend/src/components/RunConfigSummary.test.tsx`（新建）、`frontend/src/pages/closed-eval/ClosedEval.test.tsx`、`frontend/src/components/ClosedEvalMovieTable.test.tsx`（追加）

**Interfaces:**
- Consumes: Task 5 `GET /runs/{run_id}/config` 契约
- Produces:
  - `RunConfigGroups = { recall: Record<string, unknown>; ranking: ...; confidence: ... }`；`getRunConfig(runId: string): Promise<{ config: RunConfigGroups | null }>`
  - `RunConfigSummary({ runId }: { runId: string })`：挂载即拉取；antd `Descriptions`（column 2/3 自适应）三分组小标题（召回/排序/置信度计算）+ 逐键行（label 中文：召回模式/召回倍数 R/单目录上限 T_D/分批大小 G/帧预算/生成腿/…/M 上限/选择门槛 Z/Sf 权重/门控/证据权重/启用/权重/波动容忍 b/融合系数 j）；config null → 整节 `暂无（旧 run 未留痕）`；请求失败同文案不崩

- [ ] **Step 1: 写失败测试**

`RunConfigSummary.test.tsx`：mock 非空 config 渲染三分组与 4 位串权重；mock null 渲染暂无文案；mock reject 渲染暂无不崩。`ClosedEval.test.tsx` 追加：展开历史行报告时 `getRunConfig` 被调用且卡片内出现「召回模式」行；activeRun 卡片同样渲染；**明细行 conf null → 「暂无」**（设计 B 的前端列渲染核对——`frontend/src/components/ClosedEvalMovieTable.test.tsx` 追加一例：行数据 confidence 为 null 时该列渲染暂无而非 0）。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npm test -- RunConfigSummary ClosedEval`
Expected: 新增 FAIL

- [ ] **Step 3: 实现**

组件纯展示 + 自取数（useEffect + runId 变化重拉）；两处挂载点各插一行 `<RunConfigSummary runId={...} />`（进行中卡片 `:537` 区域标题下方；报告卡片 `:621` ClosedEvalReportView 之前）。

- [ ] **Step 4: 跑测试确认通过（全量）**

Run: `cd frontend && npm test && cd .. && pytest tests/ -q`
Expected: 前后端全绿（后端全量兜底回归）

- [ ] **Step 5: Commit**

```bash
git add frontend/src/components/RunConfigSummary.tsx frontend/src/components/RunConfigSummary.test.tsx frontend/src/api/eval.ts frontend/src/pages/closed-eval/ClosedEval.tsx frontend/src/pages/closed-eval/ClosedEval.test.tsx
git commit -m "feat(frontend): run 配置摘要（进行中卡片+报告视图，旧 run 暂无容错）"
```
