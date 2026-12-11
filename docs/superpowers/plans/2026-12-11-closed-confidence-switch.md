# 闭环置信度计算开关 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 全局 Settings 开关 `closed_confidence_enabled` 控制 closed 任务是否运行置信度计算；关闭时标签 confidence 落 NULL，前端显示"暂无"。

**Architecture:** 开关在 TaskExecutor 执行层生效——关闭时跳过 `apply_confidence` 并把该资产 tags 的 confidence 置 None；配套把 confidence 通道三处放宽为可空（ProducedTag 类型、results.json 反解析、results 端点 schema），前端仅改显示文案。

**Tech Stack:** Python 3.11 + pydantic-settings + SQLAlchemy + pytest（后端）；React + antd + vitest + @testing-library（前端）。

**Spec:** `docs/superpowers/specs/2026-12-11-closed-confidence-switch-design.md`

## Global Constraints

- 默认值 `closed_confidence_enabled: bool = True`（现状不变）；env 名 `TAGPLT_CLOSED_CONFIDENCE_ENABLED`（pydantic-settings 前缀自动派生，不手写）。
- 降级语义不动：`apply_confidence` 内部失败时保留 producer 原 confidence（既有用户口径，本计划零触碰 confidence.py 计算逻辑）。
- 开关只影响 closed 模式；open/websearch 的 producer 照旧填 confidence。
- 分层红线：confidence.py 不得 import fastapi（本计划不修改该模块）。
- 测试命令：后端 `pytest tests/<file>::<test> -v`（repo 根，pyproject 已配 testpaths）；前端 `cd frontend && npm run test`。
- 前端不引入新样式/换肤，沿用 antd 默认（用户钉过的偏好）。

## Review Focus

1. **旧 results.json 行回归**（有值行折 None/抛错）→ Task 1 `test_confidence_null_round_trips` 断言 0.9 值行仍往返为 0.9；既有 `test_round_trip_is_lossless` 回归。
2. **run 导入路径 null 折 0.0 复发**（`or 0.0` 写法回潮）→ Task 1 该测试显式断言 None 行解析为 None。
3. **results 端点对 null 行 pydantic ValidationError → 500** → Task 1 API 测试 GET results 断言 200 + null。
4. **开关开着时行为漂移**（MD/audit/confidence 值变化）→ Task 2 依赖既有 `test_submit_run_sync_writes_artifacts_and_imports`、`tests/test_closed_confidence.py` 全量回归，不新增断言。
5. **前端 null 行 toFixed 崩溃** → Task 3 前端测试断言 null → "暂无"、0.8 → "0.80"。

---

### Task 1: confidence 可空通道（类型/序列化/端点 schema）

**Files:**
- Modify: `src/tagplatform/services/generation/base.py:99`（`ProducedTag.confidence` 字段与 docstring）
- Modify: `src/tagplatform/services/generation/results.py:57-69`（`produced_tag_from_dict` docstring 与 confidence 行）
- Modify: `src/tagplatform/orchestration/generation_runs.py:140`（`GenerationRunResultOut.confidence`）
- Test: `tests/test_results_io.py`（新增）
- Test: `tests/test_api_generation_runs.py`（新增）

**Interfaces:**
- Produces: `ProducedTag.confidence: float | None`（后续任务依赖：runner 可置 None、persist 透传落 NULL 列）；`produced_tag_from_dict` 对 `"confidence": None` 或缺键 → `tag.confidence is None`；`GenerationRunResultOut.confidence: float | None = None`。

- [ ] **Step 1: Write the failing test（序列化层）**

`tests/test_results_io.py` 末尾新增（import 已有所需符号）：

```python
def test_confidence_null_round_trips():
    """confidence 为 None（未计算置信度）的行往返保 None，不折 0.0。"""
    row = {
        "asset_id": "tt003", "origin": "catalog", "tag_id": "tag_action",
        "tag_name": "动作", "confidence": None,
    }
    _, _, tag = produced_tag_from_dict(row)
    assert tag.confidence is None
    out = produced_tag_to_dict(tag, asset_id="tt003", asset_name="")
    assert out["confidence"] is None
    # 缺键（老行容错）同样回落 None；有值行不受影响
    _, _, missing = produced_tag_from_dict({k: v for k, v in row.items()
                                            if k != "confidence"})
    assert missing.confidence is None
    _, _, valued = produced_tag_from_dict({**row, "confidence": 0.9})
    assert valued.confidence == 0.9
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_results_io.py::test_confidence_null_round_trips -v`
Expected: FAIL（`assert None == 0.9` 之类——`or 0.0` 把 None 折成 0.0；缺键行同样失败）

- [ ] **Step 3: Implement 三处放宽**

`base.py:99`：`confidence: float` → `confidence: float | None`；在字段行上方的 docstring 增补一行说明 `None = 未计算置信度（开关关闭；区别于降级失败保留原值）`。
`results.py:69`：改为 `confidence=(None if row.get("confidence") is None else float(row["confidence"])),`；同步把 docstring 里「confidence 缺失回落 0.0」改为「confidence null/缺失回落 None（未计算置信度，审核中心显示"暂无"）」。
`generation_runs.py:140`：`confidence: float = 0.0` → `confidence: float | None = None`。

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_results_io.py -v`
Expected: PASS（含既有全部往返测试）

- [ ] **Step 5: Write the failing test（端点 schema 透传）**

`tests/test_api_generation_runs.py` 新增（复用 `_seed_library/_write_dataset/_post_run/_run_dir` 既有 helper 与 RESULT_KEYS 常量）：

```python
def test_run_results_endpoint_null_confidence_row(client, tmp_path):
    """results.json 行 confidence 为 null：端点 200 透传 null（不 500）。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    run_id = _post_run(client, dataset_root, mode="closed",
                       policy={"min_confidence": 0.5}).json()["run_id"]
    # 人为把正典行的 confidence 改写为 null（模拟开关关闭产出的行形态）
    results_path = _run_dir(client, run_id) / "results.json"
    rows = json.loads(results_path.read_text(encoding="utf-8"))
    assert rows and all(row["confidence"] is not None for row in rows)
    for row in rows:
        row["confidence"] = None
    results_path.write_text(json.dumps(rows, ensure_ascii=False),
                            encoding="utf-8")

    resp = client.get(f"/api/v1/generation/runs/{run_id}/results")
    assert resp.status_code == 200
    out = resp.json()
    assert out and all(row["confidence"] is None for row in out)
    for row in out:
        assert set(row.keys()) == RESULT_KEYS
```

- [ ] **Step 6: Run test to verify it fails then passes**

Run: `pytest tests/test_api_generation_runs.py::test_run_results_endpoint_null_confidence_row -v`
Expected: 先 FAIL（pydantic ValidationError → 500，`confidence: float` 不收 None）；Step 3 已改 schema 后此步直接 PASS。若 Step 3 已使此测试直接通过，先临时还原 `generation_runs.py:140` 验证 FAIL 再恢复（TDD 顺序可对调，两改动互为红绿）。

- [ ] **Step 7: Commit**

```bash
git add src/tagplatform/services/generation/base.py src/tagplatform/services/generation/results.py src/tagplatform/orchestration/generation_runs.py tests/test_results_io.py tests/test_api_generation_runs.py
git commit -m "feat: confidence 通道放宽为可空（ProducedTag/results 行/端点 schema），null=未计算"
```

### Task 2: Settings 开关 + runner 跳过逻辑

**Files:**
- Modify: `src/tagplatform/settings.py`（约 :166 后，`closed_confidence_fusion_j` 与 `generation_workers` 之间）
- Modify: `src/tagplatform/tasks/runner.py:286-293`（`_produce_asset` 置信度分支）
- Test: `tests/test_task_runner.py`（新增；`_make_executor` 增设 settings 透传）

**Interfaces:**
- Consumes: Task 1 的 `ProducedTag.confidence: float | None`。
- Produces: `Settings.closed_confidence_enabled: bool = True`（env `TAGPLT_CLOSED_CONFIDENCE_ENABLED`）；`_make_executor(factory, workers, *, output_root, **settings_overrides)`。

- [ ] **Step 1: Write the failing test**

`tests/test_task_runner.py`：`_make_executor` 签名改为
`def _make_executor(factory, workers, *, output_root, **settings_overrides):`，
函数体 `Settings(output_root=str(output_root))` → `Settings(output_root=str(output_root), **settings_overrides)`（现有调用零改动）。末尾新增测试：

```python
def test_submit_run_confidence_switch_off_persists_null(tmp_path):
    """closed_confidence_enabled=False：跳过 Craw 计算，confidence 落 NULL。"""
    from tests.library_fixture import bind_engine, unbind_engine

    engine = create_engine_for(str(tmp_path / "runner_conf_off.db"))
    Base.metadata.create_all(engine)
    bind_engine(engine)
    factory = make_session_factory(engine)
    with factory() as s:
        _seed_catalog(s)
    output_root = tmp_path / "outputs"
    dataset_root = _write_dataset(tmp_path / "dataset")

    executor = _make_executor(factory, 0, output_root=output_root,
                               closed_confidence_enabled=False)
    try:
        run_dir = _new_run_dir(output_root)
        executor.submit_run(run_dir, GenerationRunParams(
            dataset_root=dataset_root, asset_ids=["movie_001"],
            mode="closed", policy=None))
        meta = read_meta(run_dir)
        assert meta["status"] == "succeeded" and meta["error"] is None
        assert meta["done"] == 1 and meta["failed"] == 0
        results = json.loads((run_dir / "results.json").read_text())
        assert results and all(row["confidence"] is None for row in results)
        # 置信度 MD 报告不产出（audit 目录允许有 funnel 的 movie_001.json，
        # 但不允许有任何 .md）
        audit_dir = run_dir / "audit"
        assert not list(audit_dir.glob("*.md"))
        with factory() as s:
            rows = s.query(PreAssetTag).all()
            assert rows and all(r.confidence is None for r in rows)
    finally:
        unbind_engine(engine)
        executor.shutdown()
    engine.dispose()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_task_runner.py::test_submit_run_confidence_switch_off_persists_null -v`
Expected: FAIL——Settings 是 `extra="ignore"`，未知字段被静默忽略，开关未生效：run 走完整置信度计算，断言在 `row["confidence"] is None`（mock 算出的是 Craw 值）或 `audit/*.md` 存在处失败

- [ ] **Step 3: Implement settings 字段与 runner 分支**

`settings.py` 在 `closed_confidence_fusion_j` 之后插入（贴既有注释风格）：

```python
    # closed 置信度计算总开关（TAGPLT_CLOSED_CONFIDENCE_ENABLED）：False =
    # 跳过 Craw 计算与 MD 报告（省每标签 3 次 LLM 调用），标签 confidence
    # 落 NULL（审核中心显示"暂无"）。开关开启时内部降级语义不变（计算失败
    # 保留 producer 原值）。
    closed_confidence_enabled: bool = True
```

`runner.py` 置信度分支（:286-293）改为：外层条件不变，`if mode == "closed" and tags:` 内先判 `self._settings.closed_confidence_enabled`——真：原样调 `apply_confidence`；假：`for tag in tags: tag.confidence = None`（注释一行说明：开关关闭 = 未计算，区别于降级失败保留原值）。注释块同步补一句"开关关闭时 confidence 置 None、MD 不产出"。

- [ ] **Step 4: Run tests to verify pass + 回归**

Run: `pytest tests/test_task_runner.py -v && pytest tests/test_closed_confidence.py -v`
Expected: 全 PASS（开关关闭新测试 + 既有同步/线程池/open/空库/导入失败五测试 + 置信度计算全量——证明开关默认开时零行为漂移）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/settings.py src/tagplatform/tasks/runner.py tests/test_task_runner.py
git commit -m "feat: closed_confidence_enabled 全局开关——关闭时跳过置信度计算并落 NULL"
```

### Task 3: 前端类型放宽 + "暂无"统一

**Files:**
- Modify: `frontend/src/api/generationRuns.ts:167-177`（`GenerationRunResult.confidence` 类型与 doc 注释）
- Modify: `frontend/src/components/TaskTagResults.tsx:153-160`（置信度列渲染）
- Test: `frontend/src/components/TaskTagResults.test.tsx`（新建）

**Interfaces:**
- Consumes: 后端 results 端点行（`confidence: number | null`）。
- Produces: `GenerationRunResult.confidence: number | null`。

- [ ] **Step 1: Write the failing test**

新建 `frontend/src/components/TaskTagResults.test.tsx`（testing-library 风格同既有测试，如 `pages/Dashboard.test.tsx`；用例放 `describe('TaskTagResults 置信度列')` 下）：

```tsx
import { render, screen } from '@testing-library/react'
import TaskTagResults from './TaskTagResults'
import type { GenerationRunResult } from '../api/generationRuns'

const baseResult = {
  asset_id: 'movie_001', asset_name: '示例电影', origin: 'catalog',
  tag_id: 'tag_g_00', tag_name: '类型标签0', candidate_type: null,
  candidate_description: null, relevance_score: null, evidence: [],
  level: 'film', dir_id: 'dir_genre', target_type: 'content',
  target_id: 'movie_001', alias_name: null, generation_reason: null,
  evidence_scores: null, candidate_sources: [], web_memes: [],
} satisfies Partial<GenerationRunResult> as GenerationRunResult

it('confidence 为 null 时显示"暂无"', () => {
  render(<TaskTagResults mode="closed" results={[{ ...baseResult, confidence: null }]} />)
  expect(screen.getByText('暂无')).toBeInTheDocument()
})

it('confidence 有值时显示两位小数', () => {
  render(<TaskTagResults mode="closed" results={[{ ...baseResult, confidence: 0.8 }]} />)
  expect(screen.getByText('0.80')).toBeInTheDocument()
})
```

（`confidence` 字段按 TS 接口实际必填集补齐；若 `satisfies` 因缺必填字段报错，直接把 confidence 加进 baseResult。）

- [ ] **Step 2: Run test to verify it fails**

Run: `cd frontend && npm run test`
Expected: FAIL（TS 编译错：`confidence: null` 不能赋给 `number`；且现文案是"—"匹配不到"暂无"）

- [ ] **Step 3: Implement**

`api/generationRuns.ts:177`：`confidence: number` → `confidence: number | null`；doc 注释「confidence 契约必填（默认 0.0）」改为「confidence：null = 未计算（开关关闭），审核中心与结果表显示"暂无"」。
`TaskTagResults.tsx:157`：`{result.confidence != null ? result.confidence.toFixed(2) : '—'}` 的 `'—'` 改为 `<Text type="secondary">暂无</Text>`（与相邻 relevance 列的空值渲染同款，`Text` 已解构）。null 判断保持 `!= null` 不变。

- [ ] **Step 4: Run test to verify it passes + 前端回归**

Run: `cd frontend && npm run test`
Expected: 全 PASS（新两用例 + 既有套件；`GenerationTasks.test.tsx` 中 `confidence: 0.92` 等 fixture 与 `number | null` 兼容）

- [ ] **Step 5: Commit**

```bash
git add frontend/src/api/generationRuns.ts frontend/src/components/TaskTagResults.tsx frontend/src/components/TaskTagResults.test.tsx
git commit -m "feat: 结果表置信度列空值统一显示「暂无」（null = 未计算）"
```

## 收尾验收（人工，对齐 spec 验收口径）

开关关（env `TAGPLT_CLOSED_CONFIDENCE_ENABLED=false`）跑一个 closed 任务：审核中心行置信度列"暂无"、任务结果表"暂无"、`run_dir/audit/` 无 `.md`、meta succeeded；开关开复跑，行为与 main 一致。
