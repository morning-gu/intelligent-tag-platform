# UI 优化批次实现计划（摘要折叠+档位、生成任务删除、配置分层、评测立即取消）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现设计文档四项：闭环卡片/报告「起跑配置」摘要折叠并补输入档位；生成任务删除（端点+按钮）；生成创建表单只留对外配置；闭环/联网评测取消立即生效（管线内协作检查点）。

**Architecture:** 后端三处小改（RunConfigOut 加字段、generation_runs 加删除编排、eval service/producer/scorer 加 cancel_check 协作取消）+ 前端三处（RunConfigSummary 折叠、GenerationTasks 操作列与表单分层、api 类型）。取消用自定义 `MovieCancelledError(BaseException)`，converge 显式捕获不记账。

**Tech Stack:** Python/FastAPI/pydantic（后端）、React/antd 6/vitest（前端）、pytest。

**Spec:** docs/superpowers/specs/2026-12-16-ui-batch-closed-eval-generation-design.md

## Global Constraints

- 生成任务路径 `produce` 不传 `cancel_check` → 行为零变化（runner 与 open 评测共用 producer）。
- `MovieCancelledError` 继承 **BaseException**（防被管线 `except Exception` 降级分支吞掉）。
- 取消片**不记账**：不进 results、不写 progress.jsonl（done<total，重试补跑）。
- 生成删除只动 `generation_output_root` 下本 run 目录，DB 零写入（评测删除红线沿用）。
- 热梗默认搜索引擎 = **博查**（`web_memes_provider: "bocha"`，用户拍板）。
- 评测历史/详情等既有端点契约不变；antd 默认蓝主题不动。
- 测试命令：后端 `pytest tests/<file>::<test> -v`（仓库根）；前端 `npm test -- <file>`（frontend/ 目录）。

## Review Focus

- **取消事件在途窗口**：`_cancel_events[run_id]` 终态清理后取 event 不得 KeyError——`_run_movie` 入口取一次 event 引用；已提交未启动的片安全退出。测试：Task 7 `test_cancel_aborts_inflight_without_record`。
- **降级分支吞取消**：`generate_recall_candidates` 等处 `except Exception` 不得捕获取消——异常继承 BaseException。测试：Task 6 `test_produce_cancel_raises_through_degrade_branch`。
- **删除 vs 终态写盘竞态**：meta 可读且 `status=="running"` → 409；meta 缺失/损坏 → 可删（半途垃圾目录正是删除对象）。测试：Task 3 `test_delete_generation_run_missing_meta_deletable`。
- **旧 run 无档位键**：`meta.input_modality` 缺失 → 前端「暂无」、header 无 Tag，不炸。测试：Task 1 `test_run_config_input_modality_old_run_null` + Task 2 组件 null 用例。
- **表单隐藏字段载荷回归**：热梗开启漏带 provider → 后端 422；隐藏后载荷必须仍含 `web_memes_provider="bocha"`、不含 `generation_batch`/`concurrency`。测试：Task 5 `test_open_mode_submit_uses_defaults_and_bocha_provider`。

---

### Task 1: config 端点返回 input_modality（后端 + 前端 API 类型）

**Files:**
- Modify: `src/tagplatform/orchestration/eval.py:186-191`（RunConfigOut）、`src/tagplatform/orchestration/eval.py:1004-1017`（get_run_config）
- Test: `tests/test_api_eval.py`（per-run 配置节，test_start_run_with_config_groups 附近）
- Modify: `frontend/src/api/eval.ts:355-364`（getRunConfig 返回类型）

**Interfaces:**
- Produces: `RunConfigOut(config: dict | None, input_modality: str | None)`；前端 `getRunConfig(runId): Promise<{ config: RunConfigGroups | null; input_modality: string | null }>`——Task 2 消费。

- [ ] **Step 1: 写失败测试**（tests/test_api_eval.py，紧邻既有 config 回读用例）

```python
def test_run_config_input_modality_echoed_and_old_run_null(client):
    """GET runs/{id}/config：meta 顶层 input_modality 透出；老 run 无键 →
    None（Review Focus 4：null 不炸）。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client, input_modality="plot_dialogue").json()["run_id"]
    _await_file(client, run_id, "meta.json")
    out = client.get(f"{_BASE}/runs/{run_id}/config").json()
    assert out["input_modality"] == "plot_dialogue"
    # 老 run 形态：手改 meta 删键
    p = Path(client.app.state.settings.eval_output_root) / run_id / "meta.json"
    meta = json.loads(p.read_text(encoding="utf-8"))
    meta.pop("input_modality")
    p.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    assert client.get(f"{_BASE}/runs/{run_id}/config").json()["input_modality"] is None
```

（`_seed_dataset_and_library`/`_start_run`/`_await_file`/`_BASE` 为该文件既有夹具与 helper；`json`/`Path` 已 import。）

- [ ] **Step 2: 跑测试确认失败**：`pytest tests/test_api_eval.py::test_run_config_input_modality_echoed_and_old_run_null -v` → FAIL（KeyError 或断言失败：响应无 input_modality 键）
- [ ] **Step 3: 实现**——RunConfigOut 加 `input_modality: str | None = None`；get_run_config 取 `meta.get("input_modality")`，`isinstance(str)` 守卫后传入模型。
- [ ] **Step 4: 跑测试确认通过**（同命令 → PASS）；`pytest tests/test_api_eval.py -q` 全绿。
- [ ] **Step 5: 前端类型**——`frontend/src/api/eval.ts` getRunConfig 返回类型改为 `Promise<{ config: RunConfigGroups | null; input_modality: string | null }>`，注释同步。
- [ ] **Step 6: Commit** `git add -A && git commit -m "feat(eval): run config 端点透出 input_modality"`

### Task 2: RunConfigSummary 折叠 + 档位（前端）

**Files:**
- Modify: `frontend/src/shared/labels.ts`（新增映射与 helper）
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx:277-285`（删本地映射，改 import）
- Modify: `frontend/src/components/RunConfigSummary.tsx`
- Test: `frontend/src/components/RunConfigSummary.test.tsx`

**Interfaces:**
- Consumes: Task 1 的 `getRunConfig` 返回 `input_modality`。
- Produces: `INPUT_MODALITY_LABELS`、`inputModalityText(v: string | null | undefined): string`（shared/labels.ts，ClosedEval 历史列同源复用）。

- [ ] **Step 1: labels.ts 加档位映射**

```ts
export const INPUT_MODALITY_LABELS: Record<string, string> = {
  plot: '剧情',
  plot_dialogue: '剧情+台词',
  plot_dialogue_frame: '剧情+台词+关键帧',
}
export function inputModalityText(v: string | null | undefined): string {
  return v == null || !(v in INPUT_MODALITY_LABELS) ? '暂无' : INPUT_MODALITY_LABELS[v]
}
```

- [ ] **Step 2: ClosedEval.tsx 删本地 `MODALITY_LABELS`/`modalityText`，改 `import { inputModalityText } from '../../shared/labels'`，历史列 render 同名替换。**
- [ ] **Step 3: 更新 RunConfigSummary.test.tsx**（mock 返回加 `input_modality: 'plot_dialogue'`）：

```tsx
// 默认收起：分组 Descriptions 不在文档；header 档位 Tag 可见
expect(screen.queryByText('召回模式')).not.toBeInTheDocument()
expect(screen.getByText('剧情+台词')).toBeInTheDocument()
// 展开后：档位行置顶 + 原四组可见
fireEvent.click(screen.getByText('起跑配置'))
expect(screen.getByText('输入档位')).toBeInTheDocument()
expect(screen.getByText('召回模式')).toBeInTheDocument()
// config null + modality null：无 Tag、展开走「暂无（旧 run 未留痕）」
```

- [ ] **Step 4: 跑测试确认失败**：`npm test -- src/components/RunConfigSummary.test.tsx` → FAIL（组件仍常驻展开）
- [ ] **Step 5: 实现 RunConfigSummary**——外层 div（保留 `data-testid="run-config-summary"`）内改 antd `Collapse`（单 panel，默认收起即不传 activeKey）：label = `起跑配置` 文本 + 档位 `Tag`（仅 `input_modality !== null` 渲染，`inputModalityText`）；children = 档位 Descriptions 行（label 输入档位）置顶 + 既有四组渲染原样。取数 effect 同步存 `input_modality` 到新 state。样式（ghost 与否）按卡片现状定，不动 ui-live-surface。
- [ ] **Step 6: 跑测试确认通过**；`npm test -- src/components/RunConfigSummary.test.tsx src/pages/closed-eval/ClosedEval.test.tsx` 全绿（ClosedEval 页测试不触摘要内部，仅回归）。
- [ ] **Step 7: Commit** `git commit -m "feat(web): 起跑配置摘要折叠 + 输入档位行与 header Tag"`

### Task 3: 生成任务删除（后端）

**Files:**
- Modify: `src/tagplatform/orchestration/generation_runs.py`（import shutil + 新编排函数）
- Modify: `src/tagplatform/api/routers/generation.py`（DELETE 路由）
- Test: `tests/test_api_generation_runs.py`

**Interfaces:**
- Produces: `delete_generation_run(settings, run_id) -> dict`（编排层，HTTPException 404/409）；`DELETE /api/v1/generation/runs/{run_id}` → `{"ok": true}`。Task 4 前端消费。

- [ ] **Step 1: 写失败测试**（tests/test_api_generation_runs.py，用既有 `_post_run`/`_seed_library`/`_write_dataset` helper）

```python
def test_delete_generation_run_removes_dir_then_404(client, tmp_path):
    """终态 run 删除：目录消失、列表少一行；重复删 404。"""
    _seed_library()
    root = _write_dataset(tmp_path / "dataset")
    run_id = _post_run(client, root, mode="closed",
                       policy={"min_confidence": 0.5}).json()["run_id"]
    out = Path(client.app.state.settings.generation_output_root) / run_id
    assert out.is_dir()
    assert client.delete(f"/api/v1/generation/runs/{run_id}").json() == {"ok": True}
    assert not out.exists()
    assert client.delete(f"/api/v1/generation/runs/{run_id}").status_code == 404

def test_delete_generation_run_active_409(client, tmp_path):
    """meta status=running → 409，目录保留。"""
    _seed_library()
    root = _write_dataset(tmp_path / "dataset")
    run_id = _post_run(client, root, mode="closed",
                       policy={"min_confidence": 0.5}).json()["run_id"]
    p = Path(client.app.state.settings.generation_output_root) / run_id / "meta.json"
    meta = json.loads(p.read_text(encoding="utf-8"))
    meta["status"] = "running"
    p.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    assert client.delete(f"/api/v1/generation/runs/{run_id}").status_code == 409

def test_delete_generation_run_missing_meta_deletable(client, tmp_path):
    """meta 缺失/损坏目录可删（Review Focus 3：半途垃圾目录正是删除对象）。"""
    d = Path(client.app.state.settings.generation_output_root) / "run-broken"
    d.mkdir(parents=True)
    (d / "meta.json").write_text("{oops", encoding="utf-8")
    assert client.delete("/api/v1/generation/runs/run-broken").json() == {"ok": True}
    assert not d.exists()
```

- [ ] **Step 2: 跑测试确认失败**：`pytest tests/test_api_generation_runs.py::test_delete_generation_run_removes_dir_then_404 -v` → FAIL（405/404：路由不存在）
- [ ] **Step 3: 实现编排函数**

```python
def delete_generation_run(settings: Settings, run_id: str) -> dict:
    """删除生成 run（磁盘目录整删；DB 零写入红线同评测删除）。meta 可读
    且 status==running → 409（活跃）；meta 缺失/损坏 → 可删（半途垃圾目录
    正是删除要清理的对象，评测 EvalService.delete 同款口径）。"""
    run_dir = _run_dir(settings, run_id)
    if run_dir is None or not run_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"生成 run 不存在：{run_id!r}")
    meta = read_meta(run_dir)
    if meta is not None and meta.get("status") == "running":
        raise HTTPException(status_code=409,
                            detail=f"生成 run 进行中，不可删除：{run_id!r}")
    shutil.rmtree(run_dir)
    return {"ok": True}
```

- [ ] **Step 4: 加路由**（generation.py，镜像 cancel 端点款式的薄路由 + docstring 一行）
- [ ] **Step 5: 跑测试确认通过**：`pytest tests/test_api_generation_runs.py -q` 全绿
- [ ] **Step 6: Commit** `git commit -m "feat(generation): run 删除端点（活跃 409/终态删目录/meta 损坏可删）"`

### Task 4: 生成任务删除（前端）

**Files:**
- Modify: `frontend/src/api/generationRuns.ts:227-262`（新增函数）
- Modify: `frontend/src/pages/generation/GenerationTasks.tsx`（操作列 + handler；`Popconfirm` 加入 antd import）
- Test: `frontend/src/pages/generation/GenerationTasks.test.tsx`

**Interfaces:**
- Consumes: Task 3 的 `DELETE /api/v1/generation/runs/{run_id}`。
- Produces: `deleteGenerationRun(runId: string): Promise<{ ok: boolean }>`。

- [ ] **Step 1: 写失败测试**（沿用该文件既有 mock `../../api/generationRuns` 的模式，mock 增加 `deleteGenerationRun: vi.fn().mockResolvedValue({ ok: true })`）

```tsx
it('终态任务行删除：确认后调用 DELETE、刷新列表、展开行收起', async () => {...})
// 断言：succeeded 行可见「删除」按钮；点击 → Popconfirm「删除该任务及其磁盘产物？」→ 确定；
// deleteGenerationRun 以 run_id 调用；success toast；reloadTick 触发 listRuns 再拉
it('running 行删除按钮禁用', async () => {...})
// 断言：running 行删除按钮 disabled，Popconfirm 不触发
```

- [ ] **Step 2: 跑测试确认失败**：`npm test -- src/pages/generation/GenerationTasks.test.tsx` → FAIL（无删除按钮）
- [ ] **Step 3: 实现**——`columns` 末尾加操作列（width 76）：`Popconfirm title="删除该任务及其磁盘产物？" description="磁盘目录一并移除，不可恢复" okText="确定" cancelText="取消" onConfirm={() => void handleDelete(run.run_id)}` 包 danger text small Button「删除」，`disabled={run.status === 'running'}`。`handleDelete`：调 `deleteGenerationRun` → success toast `已删除任务 ${runId}` → `expandedRunId === runId && setExpandedRunId(null)` → `setReloadTick(n+1)`；catch → message.error。列 cell 内 `onClick={(e) => e.stopPropagation()}` 防误触发行展开。
- [ ] **Step 4: 跑测试确认通过**：`npm test -- src/pages/generation/GenerationTasks.test.tsx` 全绿
- [ ] **Step 5: Commit** `git commit -m "feat(web): 生成任务列表删除按钮（终态可删，Popconfirm）"`

### Task 5: 生成创建表单分层（只留对外配置）

**Files:**
- Modify: `frontend/src/pages/generation/GenerationTasks.tsx`（CreateFormValues、open 模式表单段、handleCreateSubmit 载荷、imports）
- Test: `frontend/src/pages/generation/GenerationTasks.test.tsx`

**Interfaces:**
- Consumes: 无新接口（后端 `_merge_policy` 422 守卫与 Field 默认值是既有契约）。
- Produces: open 模式载荷形状——**无** `generation_batch`/`concurrency` 键；`web_memes_enabled` 恒带（true/false）；开启时带 `web_memes_provider: "bocha"`；`film_references_enabled: true` 仅开启时带。

- [ ] **Step 1: 改写既有测试到新契约**（该文件约 397 行「模型请求并发度」用例、431 行 `it.each(['qianfan','bocha',undefined])` 用例、609 行附近 generation_batch 载荷断言）：

```tsx
it('open 模式不渲染合批/并发/搜索引擎字段', ...)   // 断言三字段 queryByRole 均 null
it('开启热梗提交 provider=bocha，关闭不带 provider 键', ...)
// 断言：开启 → payload 含 web_memes_enabled: true 与 web_memes_provider: 'bocha'，
// 不含 generation_batch/concurrency；关闭 → web_memes_enabled: false、无 provider 键
```

- [ ] **Step 2: 跑测试确认失败**：`npm test -- src/pages/generation/GenerationTasks.test.tsx` → FAIL（旧字段仍渲染、payload 带 concurrency）
- [ ] **Step 3: 实现表单与载荷**——删 imports：`OpenGenerationBatchFields`/`openGenerationBatchOverride`/`useOpenGenerationBatchDefaults`/`OpenGenerationBatchDraft` 及 `batchConfig` 调用、`WebMemesProvider` 类型 import（不再用）；CreateFormValues 删 `generation_batch`/`concurrency`/`web_memes_provider` 字段。open 模式表单段：`<OpenGenerationBatchFields {...batchConfig} />` 替换为两 Switch（`开启网络热梗搜索`→`web_memes_enabled`、`开启相似影片参考`→`film_references_enabled`，`getValueProps={(v) => ({ checked: v ?? false })}`，`Switch` 加入 antd import）；删「模型请求并发度」Form.Item。payload open 段改为：

```ts
...(values.mode === 'open'
  ? {
      web_memes_enabled: values.web_memes_enabled,
      ...(values.web_memes_enabled ? { web_memes_provider: 'bocha' as const } : {}),
      ...(values.film_references_enabled ? { film_references_enabled: true } : {}),
    }
  : {}),
```

（websearch 分支 `联网搜索 API` select 与 closed 分支 max_tags/min_confidence/dir_ids 不动。）
- [ ] **Step 4: 跑测试确认通过**：`npm test -- src/pages/generation/GenerationTasks.test.tsx` 全绿；`npm test` 全套回归。
- [ ] **Step 5: Commit** `git commit -m "feat(web): 生成创建表单只留对外配置+特性开关，内部参数走服务端默认"`

### Task 6: MovieCancelledError + produce 管线检查点

**Files:**
- Modify: `src/tagplatform/services/generation/base.py`（异常类 + helper）
- Modify: `src/tagplatform/services/generation/closed/producer.py:296-390`（produce 签名与三处检查）、`producer.py:409+`（_produce_v5 透传）
- Modify: `src/tagplatform/services/generation/closed/scorer.py:256/399`（score_relevance/score_evidence 签名与批循环检查）
- Test: `tests/test_closed_scorer.py`

**Interfaces:**
- Produces: `MovieCancelledError(BaseException)`（base.py 模块级）；`raise_if_cancelled(cancel_check: Callable[[], bool] | None) -> None`（命中即 raise）；`ClosedTagProducer.produce(spec, llm, embedder, trace=None, cancel_check=None)`；`score_relevance(llm, spec, candidates, cfg, trace, cancel_check=None)`；`score_evidence(llm, spec, tags, leg, cfg, trace, cancel_check=None)`；`_produce_v5(spec, llm, trace, cfg, candidates, by_id, cancel_check=None)`。Task 7/8 消费。

- [ ] **Step 1: base.py 加异常与 helper**（模块级，带 docstring 一行说明 BaseException 理由）
- [ ] **Step 2: 写失败测试**（test_closed_scorer.py，沿用既有 fake llm/produce 级夹具）

```python
def test_produce_cancel_between_relevance_batches():
    """cancel_check 首批后置位 → MovieCancelledError；后续批零调用。"""
    # fake llm 记录调用次数；cancel_check = lambda: llm.calls >= 1
    with pytest.raises(MovieCancelledError):
        ClosedTagProducer().produce(spec, llm, embedder, cancel_check=lambda: llm.calls >= 1)
    assert llm.calls == 1  # 第二批起零调用

def test_produce_cancel_raises_through_degrade_branch():
    """Review Focus 2：生成腿降级 except Exception 不吞取消——
    cancel_check 在 generate_recall 腿内命中 → 异常穿透非 BaseException 捕获面。"""
    # cancel_check 恒 True → produce 入口即抛（首个检查点），不进任何降级分支
    with pytest.raises(MovieCancelledError):
        ClosedTagProducer().produce(spec, llm, embedder, cancel_check=lambda: True)
```

（spec/library/embedder 夹具用该文件既有款式；`pytest.raises` 对 BaseException 子类正常工作。）
- [ ] **Step 3: 跑测试确认失败**：`pytest tests/test_closed_scorer.py::test_produce_cancel_between_relevance_batches -v` → FAIL（TypeError: 意外参数 cancel_check）
- [ ] **Step 4: 实现**——produce：入口、generate_recall 后、recall 后各 `raise_if_cancelled(cancel_check)`，`_produce_v5(..., cancel_check=cancel_check)`；_produce_v5：三条证据腿之间与选择循环前各查一处；scorer 两函数：批循环体首行查（`for batch_no, batch in enumerate(batches):` 内第一行）。
- [ ] **Step 5: 跑测试确认通过**：`pytest tests/test_closed_scorer.py -q` 全绿（既有不传回调用例回归即零行为变化验证）；`pytest tests/test_task_runner.py -q` 全绿（生成任务路径回归）。
- [ ] **Step 6: Commit** `git commit -m "feat(generation): produce 管线协作取消检查点（cancel_check 可选参数）"`

### Task 7: 闭环评测取消记账（service）

**Files:**
- Modify: `src/tagplatform/services/eval/service.py`（import 异常；`_run_movie:1126-1197`；`_converge:1097-1103`）
- Test: `tests/test_closed_eval.py`（test_cancel_keeps_completed_results 旁，~line 790）

**Interfaces:**
- Consumes: Task 6 的 `MovieCancelledError`、produce `cancel_check` 参数。
- Produces: 取消语义——在途片当前 LLM 调用结束即停、取消片不记账；`_converge` 内 future.result() 显式捕 `_MovieCancelledError`。

- [ ] **Step 1: 写失败测试**（沿用 `_SlowLLM`/`eval_setup`/`_await_terminal`/`_raw_rows`/`_read_meta` 既有夹具；可控取消用阻塞 LLM）

```python
class _GateLLM:
    """首次调用后置位 started 并阻塞在 release——测试 cancel 后放行。"""
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
    def complete(self, request, run_id):
        self.started.set()
        self.release.wait(timeout=10)
        return _ok_response()   # 沿该文件既有 fake 响应款式

def test_cancel_aborts_inflight_without_record(eval_setup, root6):
    """取消立即生效：在途片当前调用结束即停于检查点，不记账
    （done=0、progress 无行、raw_results 无行），终态 cancelled。"""
    llm = _GateLLM()
    service = eval_setup(llm, dataset_root=root6)
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library(), concurrency=1)
    assert llm.started.wait(timeout=10)
    assert service.cancel(run_id) is True
    llm.release.set()
    state = _await_terminal(service, run_id)
    _drain_active(service)
    assert state.status == "cancelled"
    assert state.done == 0 and (state.failed or 0) == 0
    assert _raw_rows(service, run_id) == []
```

- [ ] **Step 2: 跑测试确认失败**：`pytest tests/test_closed_eval.py::test_cancel_aborts_inflight_without_record -v` → FAIL（在途片跑完被记账：done==1）
- [ ] **Step 3: 实现**——`_run_movie`：入口 `event = self._cancel_events[job.run_id]`（取一次引用，防终态清理 KeyError）；attempt 循环首行与 produce 返回后置信度前 `if event.is_set(): raise MovieCancelledError(...)`；produce 调用加 `cancel_check=event.is_set`。`_converge`：`result = future.result()` 包 `try / except MovieCancelledError: continue`（不进 results、不 `_record_result`）。
- [ ] **Step 4: 跑测试确认通过**：`pytest tests/test_closed_eval.py::test_cancel_aborts_inflight_without_record tests/test_closed_eval.py::test_cancel_keeps_completed_results tests/test_closed_eval.py::test_retry_cancel_midway -v` 全绿（既有取消用例回归——已完成片保留口径不变）
- [ ] **Step 5: 全量回归** `pytest tests/test_closed_eval.py -q` 全绿
- [ ] **Step 6: Commit** `git commit -m "feat(eval): 闭环评测立即取消——管线检查点 + 取消片不记账"`

### Task 8: 联网搜索评测对齐

**Files:**
- Modify: `src/tagplatform/services/eval/websearch_service.py`（import 异常；`_run_movie:784+`；`_converge:742`）
- Test: `tests/test_websearch_eval.py`（test_cancel_keeps_completed_results 旁，~line 766）

**Interfaces:**
- Consumes: Task 6 的异常与 produce 参数（websearch 调同一 `ClosedTagProducer.produce`）。

- [ ] **Step 1: 写失败测试**（镜像 Task 7 用例，用 `websearch_setup` 既有夹具与 `_GateLLM` 同款可控 LLM）

```python
def test_cancel_aborts_inflight_without_record(websearch_setup, root6):
    """联网评测同款：取消后取消片不记账（done=0、行集空）、终态 cancelled。"""
    # 断言同 Task 7：status == "cancelled"、done == 0、raw 行集 == []
```

- [ ] **Step 2: 跑测试确认失败**：`pytest tests/test_websearch_eval.py::test_cancel_aborts_inflight_without_record -v` → FAIL（done==1）
- [ ] **Step 3: 实现**——`_run_movie`：入口取 event 引用；attempt 循环首行检查；produce 调用加 `cancel_check=event.is_set`；attempt 循环后（二分段前）补一处检查。`_converge`：`result = future.result()`（:742）包 `try / except MovieCancelledError: continue`。
- [ ] **Step 4: 跑测试确认通过**：`pytest tests/test_websearch_eval.py::test_cancel_aborts_inflight_without_record tests/test_websearch_eval.py::test_cancel_keeps_completed_results tests/test_websearch_eval.py::test_retry_cancel_midway -v` 全绿；`pytest tests/test_websearch_eval.py -q` 全绿。
- [ ] **Step 5: Commit** `git commit -m "feat(websearch-eval): 取消立即生效对齐闭环（管线检查点 + 不记账）"`

---

## 收尾

- 全量回归：后端 `pytest tests -q`（套件现基线 ~29s，xdist）；前端 `npm test`；前端 lint `npm run lint`。
- 手工验收走查设计文档「验收」四条（起跑配置折叠/删除/表单/取消——取消用开发环境真实 run 感受延迟）。
