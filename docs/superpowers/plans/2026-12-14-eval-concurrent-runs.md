# 评测并发 run（多活跃 + 全局在途预算）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 三个评测服务（closed/open/websearch）支持多活跃 run（全形态合计上限可配，默认 4），LLM 在途请求全进程信号量封顶（默认 16）。

**Architecture:** 隔离层（注册表 dict、run 目录、起跑快照）本就按多 run 设计，服务层把 `_active_run_id` 单值改为不可变活跃集合（copy-on-write + 无锁读）并把准入从「互斥」改为「合计 < 上限」；网关保护是 LLM client 里一个进程级 `BoundedSemaphore`，所有旁建 client（评审、judge/verify）显式共享它。

**Tech Stack:** Python/FastAPI + threading.BoundedSemaphore；前端 React 19 + antd 6 + vitest。

**Spec:** `docs/superpowers/specs/2026-12-14-eval-concurrent-runs-design.md`

## Global Constraints

- 环境变量前缀 `TAGPLT_`（pydantic `env_prefix`，新旋钮自动映射）：`llm_max_inflight`（默认 16，`ge=1`）、`eval_max_active_runs`（默认 4，`ge=1`）
- 起跑校验序不变：Busy/上限检查仍在校验段最后一位；超限仍 `RunBusyError → 409`
- 无锁读纪律不变：跨服务 probe 不取对端锁（锁序死锁规避）；活跃集合无锁读必须返回不可变对象
- meta 留痕纪律：每个 run 的 `meta.json` 新增 `llm_max_inflight` 键（起跑快照）；rereview 子 run 同样补
- 三服务同构机械复制，**不做**合并去重（spec §5）；不引入排队（409 拒绝）
- 后端测试：repo 根 `python -m pytest tests/<file> -v`（worktree 内需 `PYTHONPATH=src`，见 memory）；前端测试：`cd frontend && npx vitest run src/pages/<page>/<page>.test.tsx`
- 语义红线：`_EvalJob` 起跑快照、run 目录落盘、progress.jsonl 增量追加一概不动

## Review Focus

1. **信号量槽位泄漏**（失败/json 降级路径不归还 → 全进程后续请求饿死）→ Task 1 `test_failed_call_releases_slot` + `test_json_degrade_releases_between_attempts`
2. **活跃集合泄漏**（worker 意外崩溃后集合残留 → start 永久 409）→ Task 3 `test_terminal_clears_active_set_and_restarts`
3. **多 run 同时收尾报告互相覆盖**（前端 4 卡连开报告 4 次）→ Task 7 终态自动开报告仅限当前 live 视图 run 的断言
4. **挂载时只认一个 running 行**（页面刷新丢其余活跃卡）→ Task 7 `filter` 采纳 + 多卡渲染断言
5. **跨形态合计在 API 层失真**（probe 仍单值/str 被当 tuple）→ Task 6 跨形态计数 API 测试（closed 2 + open 1 + websearch 1 → 第 5 个 409）

---

### Task 1: OpenAIClient 在途信号量 + `llm_max_inflight` 旋钮

**Files:**
- Modify: `src/tagplatform/settings.py`（llm 组末尾加字段）
- Modify: `src/tagplatform/capabilities/llm/client.py`
- Test: `tests/test_llm_inflight.py`（新建）

**Interfaces:**
- Produces: `OpenAIClient.__init__(..., inflight_sem: threading.BoundedSemaphore | None = None)`（形参加在现有形参之后，缺省 None=无限制零行为变化）；公开属性 `self.inflight_sem`（Task 2 经 `getattr` 共享）；`make_llm_client(settings)` 构建 `BoundedSemaphore(settings.llm_max_inflight)` 传入；`Settings.llm_max_inflight: int = Field(default=16, ge=1)`

- [ ] **Step 1: 写失败测试** `tests/test_llm_inflight.py`

```python
"""LLM 在途信号量：预算封顶、失败/降级路径槽位归还（eval-concurrent-runs 2026-12-14）。"""
import threading
import time

from tagplatform.capabilities.llm.client import OpenAIClient


def _counting_transport(state, delay=0.05, fail_times=0):
    def transport(model, messages, temperature, response_format,
                  extra_body, max_tokens=None):
        with state["lock"]:
            state["inside"] += 1
            state["peak"] = max(state["peak"], state["inside"])
        time.sleep(delay)
        with state["lock"]:
            state["inside"] -= 1
        state["calls"] += 1
        if state["calls"] <= fail_times:
            raise RuntimeError("注入传输失败")
        return {"choices": [{"message": {"content": "{}"},
                             "finish_reason": "stop"}],
                "usage": {}, "model": model}
    return transport


def _spawn_two(client):
    ts = [threading.Thread(target=lambda: client.complete(
        [{"role": "user", "content": "x"}], "run-t")) for _ in range(2)]
    for t in ts: t.start()
    for t in ts: t.join()


def test_inflight_capped_at_semaphore_budget():
    state = {"lock": threading.Lock(), "inside": 0, "peak": 0, "calls": 0}
    client = OpenAIClient(model="m", transport=_counting_transport(state),
                          request_interval=0.0,
                          inflight_sem=threading.BoundedSemaphore(1))
    _spawn_two(client)
    assert state["peak"] == 1  # 预算 1：第二路在信号量上排队


def test_inflight_sem_none_keeps_current_behavior():
    state = {"lock": threading.Lock(), "inside": 0, "peak": 0, "calls": 0}
    client = OpenAIClient(model="m", transport=_counting_transport(state),
                          request_interval=0.0)
    _spawn_two(client)
    assert state["peak"] == 2  # 缺省无限制：两路同时进入（现状）


def test_failed_call_releases_slot():
    state = {"lock": threading.Lock(), "inside": 0, "peak": 0, "calls": 0}
    sem = threading.BoundedSemaphore(1)
    client = OpenAIClient(model="m", transport=_counting_transport(state, fail_times=1),
                          request_interval=0.0, inflight_sem=sem, max_retries=1)
    res = client.complete([{"role": "user", "content": "x"}], "run-t")
    assert res.ok is False
    assert sem.acquire(blocking=False) is True  # 失败后槽位已归还
    sem.release()


def test_json_degrade_releases_between_attempts():
    # 第一次抛 json 不支持错误（走 continue 降级重试），第二次成功：
    # 降级重试之间槽位必须归还（finally 路径）
    calls = {"n": 0}

    def transport(model, messages, temperature, response_format,
                  extra_body, max_tokens=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("response_format json_object not supported")
        return {"choices": [{"message": {"content": "{}"},
                             "finish_reason": "stop"}],
                "usage": {}, "model": model}

    sem = threading.BoundedSemaphore(1)
    client = OpenAIClient(model="m", transport=transport,
                          request_interval=0.0, inflight_sem=sem, max_retries=2)
    res = client.complete([{"role": "user", "content": "x"}], "run-t")
    assert res.ok is True and calls["n"] == 2
    assert sem.acquire(blocking=False) is True
    sem.release()
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_llm_inflight.py -v`
Expected: FAIL（`TypeError: unexpected keyword 'inflight_sem'`）

- [ ] **Step 3: 实现**

`settings.py` LLM 组末尾（`llm_max_retries` 附近）：`llm_max_inflight: int = Field(default=16, ge=1)`，注释一句「在途 LLM 请求全进程预算（信号量容量，4 run × 并发 4 满配口径）」。

`client.py`：`__init__` 尾参 `inflight_sem=None` 存 `self.inflight_sem`；`complete()` 重试循环内每次尝试包 acquire/release——acquire 在 `with timed_request(...)` 之前（排队时间计入请求时长，归因诚实），release 在该次尝试的 `finally`（json 降级的 `continue` 也先过 finally 归还再重取）。`make_llm_client`：真客户端分支构建 `threading.BoundedSemaphore(settings.llm_max_inflight)` 传入。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_llm_inflight.py -v`
Expected: 4 PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/settings.py src/tagplatform/capabilities/llm/client.py tests/test_llm_inflight.py
git commit -m "feat(llm): 在途请求全进程信号量（llm_max_inflight=16）"
```

### Task 2: 旁建 client 共享信号量（评审 + judge/verify 阶段）

**Files:**
- Modify: `src/tagplatform/services/eval/open_review.py`（`make_review_client`）
- Modify: `src/tagplatform/services/generation/open/mtg/pipeline.py`（`_make_stage_client`）
- Test: `tests/test_llm_inflight.py`（追加）

**Interfaces:**
- Consumes: `getattr(llm, "inflight_sem", None)`（Task 1 公开属性）
- Produces: 两工厂签名不变；构造真实 `OpenAIClient` 时传 `inflight_sem=<共享值>`。真实主 client 一律带信号量（Task 1 的 `make_llm_client`），mock 路径（`use_mock_llm` / `zero_network`）原样直返 llm。

- [ ] **Step 1: 追加失败测试**

```python
def test_review_client_shares_main_semaphore():
    from tagplatform.settings import Settings
    from tagplatform.services.eval.open_review import make_review_client
    settings = Settings(use_mock_llm=False)  # transport 懒构建，不联网
    main = OpenAIClient(model="m",
                        inflight_sem=threading.BoundedSemaphore(4))
    review = make_review_client(settings, main)
    assert getattr(review, "inflight_sem", None) is main.inflight_sem


def test_stage_clients_share_main_semaphore():
    from tagplatform.services.generation.open.mtg.pipeline import (
        _make_judge_client, _make_verify_client)
    from tagplatform.settings import Settings
    settings = Settings(use_mock_llm=False)
    main = OpenAIClient(model="m",
                        inflight_sem=threading.BoundedSemaphore(4))
    assert _make_judge_client(settings, main).inflight_sem is main.inflight_sem
    assert _make_verify_client(settings, main).inflight_sem is main.inflight_sem
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_llm_inflight.py -v`
Expected: 新增 2 个 FAIL（旁建 client 无 `inflight_sem` / 为 None）

- [ ] **Step 3: 实现**

两个工厂的 `OpenAIClient(...)` 调用各加一行 `inflight_sem=getattr(llm, "inflight_sem", None)`。mock 复用分支不动。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_llm_inflight.py -v`
Expected: 6 PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/open_review.py src/tagplatform/services/generation/open/mtg/pipeline.py tests/test_llm_inflight.py
git commit -m "feat(llm): 评审与 judge/verify 旁建 client 共享在途信号量"
```

### Task 3: closed 服务活跃集合 + cap 准入 + `eval_max_active_runs` 旋钮

**Files:**
- Modify: `src/tagplatform/settings.py`（eval 组：`eval_max_active_runs: int = Field(default=4, ge=1)`）
- Modify: `src/tagplatform/services/eval/service.py`
- Test: `tests/test_closed_eval.py`

**Interfaces:**
- Produces: `ClosedEvalService.active_run_ids() -> tuple[str, ...]`（锁内读，替代 `active_run_id()`）；`active_run_ids_lockless() -> tuple[str, ...]`（无锁读不可变快照）；桥接 `active_run_id_lockless() -> str | None` 临时保留（返回集合首个元素或 None——未迁移对端的「任一活跃？」探测仍然真实；Task 6 删除）；`RunBusyError` 文案 `并发评测 run 已达上限 {cap}（全形态合计）：{ids}`；`meta.json` 新键 `llm_max_inflight`（值 = `self.settings.llm_max_inflight`）

7 个触点（行号为现状锚点）：init `:292`；start 准入 `:470-482`；启动失败回滚 `:549-556`；delete 守卫 `:585/:604`；`active_run_id()` `:617`；lockless `:623-629`；worker 终态清理 `:786-787`。集合一律 `tuple`，锁内整体替换（copy-on-write），删除元素写 `tuple(x for x in self._active_run_ids if x != run_id)`。

**start 准入（锁内，Busy 检查位置不变）：**

```python
peer = self.busy_probe() if self.busy_probe else None
# 过渡期对端 probe 仍可能返回 str|None（旧单值）；终接后为 tuple
peer_ids = (peer,) if isinstance(peer, str) else (peer or ())
cap = self.settings.eval_max_active_runs
if len(self._active_run_ids) + len(peer_ids) >= cap:
    raise RunBusyError(
        f"并发评测 run 已达上限 {cap}（全形态合计）："
        + ", ".join(self._active_run_ids + peer_ids))
```

- [ ] **Step 1: 改/写失败测试** `tests/test_closed_eval.py`

改既有（同文件内查找全部 `active_run_id()` 用法一并更新）：
- `_drain_active`：`while service.active_run_ids():`
- `test_busy_run_rejects` → `test_cap_rejects_above_limit`：`service.settings.eval_max_active_runs = 1` 后第一个 start 占位、第二个 `pytest.raises(RunBusyError)` 且 `str(exc.value)` 含 `"已达上限"`；`finally` 里 cancel + `_await_terminal`
- meta 断言（加进 `test_run_completes_and_writes_artifacts`）：`meta["llm_max_inflight"] == service.settings.llm_max_inflight`

新增：

```python
def test_parallel_runs_both_complete(eval_setup, root):
    service = eval_setup(_SlowLLM())
    r1 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    r2 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    assert service.active_run_ids() == (r1, r2)  # 集合顺序=起跑序
    s1 = _await_terminal(service, r1)
    s2 = _await_terminal(service, r2)
    assert s1.status == "succeeded" and s2.status == "succeeded"
    # 双 run 产物目录互不覆盖
    d1 = Path(service.settings.eval_output_root) / r1
    d2 = Path(service.settings.eval_output_root) / r2
    assert (d1 / "raw_results.json").exists() and (d2 / "raw_results.json").exists()

def test_terminal_clears_active_set_and_restarts(eval_setup, root):
    # 熔断终态（worker 兜底路径）后集合必须清空，否则 start 永久 409
    service = eval_setup(_FailAllLLM())
    r1 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    _await_terminal(service, r1)
    _drain_active(service)
    assert service.active_run_ids() == ()
    r2 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    assert service.active_run_ids() == (r2,)
    assert service.cancel(r2) is True

def test_peer_counts_toward_cap(eval_setup, root):
    service = eval_setup(_SlowLLM())
    service.settings.eval_max_active_runs = 2
    service.busy_probe = lambda: ("run-peer-x",)
    r1 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    with pytest.raises(RunBusyError):  # 自有 1 + 对端 1 = 2 达上限
        service.start("emotion", {"mode": "all"}, library=_eval_library())
    service.busy_probe = lambda: None  # 对端空闲：未达上限可起
    r2 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    assert service.active_run_ids() == (r1, r2)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_closed_eval.py -v`
Expected: 新增/改写用例 FAIL（`active_run_ids` 不存在 / 第二个 start 不再抛 RunBusyError）

- [ ] **Step 3: 实现 service.py 七触点 + settings 字段**

集合用 tuple、锁内整体替换；`active_run_id_lockless` 桥接实现 `return self._active_run_ids[0] if self._active_run_ids else None`，docstring 注明「过渡桥：Task 6 终接删除」。meta dict 加 `"llm_max_inflight": self.settings.llm_max_inflight`。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_closed_eval.py -v`
Expected: 全 PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/settings.py src/tagplatform/services/eval/service.py tests/test_closed_eval.py
git commit -m "feat(eval): closed 多活跃 run 集合与 cap 准入（eval_max_active_runs）"
```

### Task 4: open 服务迁移 + rereview 统一 cap 口径（D6=A）

**Files:**
- Modify: `src/tagplatform/services/eval/open_service.py`
- Modify: `src/tagplatform/orchestration/eval.py`（rereview 异常映射 `:1081`）
- Test: `tests/test_open_eval.py`

**Interfaces:**
- Consumes: Task 3 的同构形状（`_active_run_ids` tuple / `active_run_ids()` / `active_run_ids_lockless()` / 桥接 / 准入公式 / meta 键）
- Produces: `OpenEvalService` 同 Task 3 接口；`rereview()` 准入改抛 `RunBusyError`（原 `RunActiveError`——该异常保留给 delete 守卫）；`_rereview_source: str | None` 维持单值

**rereview 差异点（其余触点镜像 Task 3）：**
- 准入 `:979-982`：替换为与 start 相同的合计公式（`RunActiveError("已有评测运行...")` → `RunBusyError`）
- 占位 `:1036`：`self._active_run_id = child_id` → `self._active_run_ids = self._active_run_ids + (child_id,)`（**追加**，不清场——其他 run 可能活跃）
- `finally`（`:1036` 附近）：移除 child_id 一个元素（不是置 None）
- delete 守卫 `:543`：`run_id in self._active_run_ids or run_id == self._rereview_source`
- 子 run meta（meta.update 块）：加 `"llm_max_inflight": self.settings.llm_max_inflight`
- orchestration `rereview_open_run` `:1081`：`except OpenRunActiveError` → `except OpenRunBusyError`（OpenRunBusyError 已 import `:92`）；docstring「活跃 run → 409」改「达上限 → 409」

- [ ] **Step 1: 改/写失败测试** `tests/test_open_eval.py`（镜像 Task 3 的四个用例 + rereview 两个）

```python
def test_rereview_allowed_while_run_active(...):
    # D6=A：重评审不再要求全形态空闲——cap 未满即可起
    # 前置：一个已完成 open run（复用既有完成用例的夹具/材料）
    service.settings.eval_max_active_runs = 2
    r1 = service.start(... )            # 占 1
    out = service.rereview(done_run_id)  # 合计 1 < 2 → 允许
    assert out["run_id"] != r1
    assert set(service.active_run_ids()) >= {r1, out["run_id"]}  # 子 run 计入
    finally 清理：cancel r1 / 等 rereview 返回后集合不含 child_id

def test_rereview_rejected_at_cap(...):
    service.settings.eval_max_active_runs = 1
    r1 = service.start(...)              # 占满
    with pytest.raises(RunBusyError):    # 达上限（不再是 RunActiveError）
        service.rereview(done_run_id)
```

既有 rereview 用例（断言 `RunActiveError` 的）同步改口径；既有 `active_run_id()` 用法一并更新。

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_open_eval.py -v`
Expected: FAIL

- [ ] **Step 3: 实现**（镜像 + 上述 6 个差异点）

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_open_eval.py tests/test_closed_eval.py -v`
Expected: 全 PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/open_service.py src/tagplatform/orchestration/eval.py tests/test_open_eval.py
git commit -m "feat(eval): open 多活跃 run + rereview 统一 cap 准入"
```

### Task 5: websearch 服务迁移

**Files:**
- Modify: `src/tagplatform/services/eval/websearch_service.py`
- Test: `tests/test_websearch_eval.py`

**Interfaces:**
- Consumes / Produces: 与 Task 3 完全同构（无 rereview、无 `_rereview_source`）。

- [ ] **Step 1: 改/写失败测试**——把 Task 3 的四个用例按 `tests/test_websearch_eval.py` 的既有夹具/慢 LLM 替身移植（cap 拒绝、并行双 run、终态清集合、peer 计数），既有 `active_run_id()` 用法更新。
- [ ] **Step 2: 跑测试确认失败** `python -m pytest tests/test_websearch_eval.py -v`
- [ ] **Step 3: 实现**——镜像 Task 3 七触点（本文件无 rereview 分支）。
- [ ] **Step 4: 跑测试确认通过** `python -m pytest tests/test_websearch_eval.py -v`
- [ ] **Step 5: Commit** `git commit -m "feat(eval): websearch 多活跃 run 集合与 cap 准入"`

### Task 6: api 装配终接（probe 重接 + 桥删除）

**Files:**
- Modify: `src/tagplatform/api/__init__.py`（probe 三连 `:225-233`）
- Modify: `src/tagplatform/services/eval/service.py` / `open_service.py` / `websearch_service.py`（删桥接 `active_run_id_lockless`）
- Test: `tests/test_api_eval.py`

**Interfaces:**
- Consumes: 三服务的 `active_run_ids_lockless()`
- Produces: `busy_probe: Callable[[], tuple[str, ...]]`（两对端活跃 id 拼接）——probe 契约定型为 tuple；三服务 start 里的过渡期 str 归一化删除

```python
app.state.closed_eval.busy_probe = (
    lambda: (app.state.open_eval.active_run_ids_lockless()
             + app.state.websearch_eval.active_run_ids_lockless()))
# open / websearch 两个 probe 同型轮换对端
```

- [ ] **Step 1: 改/写失败测试** `tests/test_api_eval.py`

既有单 run 409 用例改口径（`eval_max_active_runs` monkeypatch 成 1 → 第二个 409，detail 含「已达上限」）。新增跨形态合计（app 级，mock LLM）：

```python
def test_cross_form_total_cap(client, ...):
    # 默认 cap=4：closed 2 + open 1 + websearch 1 = 4 满员
    # 第 5 个（任一形态）POST → 409 且 detail 含 4 个 run id
```

（起跑用各形态最小合法载荷——参考该文件既有起跑用例的载荷构造。）

- [ ] **Step 2: 跑测试确认失败** `python -m pytest tests/test_api_eval.py -v`
- [ ] **Step 3: 实现**——重接三个 probe；删三服务的桥接方法与其 docstring「跨服务互斥」段落中过时的单值描述（改为「合计计数」口径）；删三 start 内 `isinstance(peer, str)` 归一化（probe 契约已定型 tuple）。
- [ ] **Step 4: 跑全量后端回归**

Run: `python -m pytest tests -q`
Expected: 全 PASS（三服务单测 + API 全绿——桥删除无残余调用方）

- [ ] **Step 5: Commit** `git commit -m "feat(api): 三方互斥退役为全形态合计 cap（probe tuple 契约终接）"`

### Task 7: 前端 closed 页面（多进行中卡 + 共享面板）

**Files:**
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx`
- Test: `frontend/src/pages/closed-eval/ClosedEval.test.tsx`

**Interfaces:**
- Consumes: 后端 409 detail（达上限文案）；`RunStatus`（既有类型）
- Produces: `activeRuns: RunStatus[]` 状态；轮询改为**单定时器多 run**：`activeRunIdsRef: useRef<Set<string>>`，`beginPolling(runId)` 向集合加 id（不清其他）并在无定时器时启动共享 tick；tick 逐 id `getRun`，终态 → 从集合剔除 + `setActiveRuns(filter)` + （仅当 `liveRunRef.current?.runId === runId` 时）`openReport(runId)`（D7=A：报告不被非当前 run 的终态覆盖）；`stopPolling()` 清全部（卸载）。进行中卡抽为同文件子组件 `ActiveRunCard({ run, onCancel, onDetail })`（内部即现 `ui-live-surface` 段：标题/RunConfigSummary/Progress/计数文案/两按钮），`activeRuns.map` 渲染。起跑按钮 `disabled={activeRun !== null}` 与互斥提示文案删除——409 经既有错误 Alert 透出。

- [ ] **Step 1: 改/写失败测试** `ClosedEval.test.tsx`

- 历史两行 `status: 'running'` → 渲染**两张**卡（`进行中：run-a` / `进行中：run-b` 各自出现）
- 点第二张卡「取消」→ `cancelRun` 以 `run-b` 调用（每卡独立取消）
- 挂载采纳：mock `listRuns` 返回 2 个 running → 两卡出现（Review Focus 4）
- 终态自动开报告仅限当前 live 视图：run-a 在 live 视图、run-b 不在，两者都到终态 → 报告区只出现 run-a 的报告（Review Focus 3）
- 既有「起跑禁用」用例改写：running 行存在时起跑按钮**不再禁用**；`startEval` 拒绝（409 mock）→ Alert 透出 detail

- [ ] **Step 2: 跑测试确认失败** `cd frontend && npx vitest run src/pages/closed-eval/ClosedEval.test.tsx`
- [ ] **Step 3: 实现**（按 Interfaces 块；卡片子组件与列表渲染放同一文件，遵循该页面现结构）
- [ ] **Step 4: 跑测试确认通过** 同 Step 2 命令；`npx tsc -b` 无错
- [ ] **Step 5: Commit** `git commit -m "feat(web): closed 评测多进行中卡与共享 live/报告面板"`

### Task 8: 前端 open 页面

**Files:**
- Modify: `frontend/src/pages/open-eval/OpenEval.tsx`
- Test: `frontend/src/pages/open-eval/OpenEval.test.tsx`

**Interfaces:**
- Consumes: Task 7 的形状（`activeRuns` + 单定时器多 run + `ActiveRunCard` 模式——本页自建同型子组件，不跨页 import）
- 差异点：`busyHint` `:489-493` 两条文案改达上限口径（`已有进行中的开放评测 run（…）` → `并发评测 run 达上限后起跑将被拒绝（当前进行中：…ids…）`；`closed 互斥`那条改为并列计数口径）；rereview 按钮的 409 文案断言同步（达上限才拒）

- [ ] **Step 1: 改/写失败测试**——镜像 Task 7 四个场景（双卡渲染/每卡取消/挂载采纳/终态仅 live 视图开报告）+ busyHint 新文案断言；既有「closed 互斥」用例（`:564`）改口径。
- [ ] **Step 2: 跑测试确认失败** `cd frontend && npx vitest run src/pages/open-eval/OpenEval.test.tsx`
- [ ] **Step 3: 实现**（镜像 + 差异点）
- [ ] **Step 4: 跑测试确认通过** 同命令；`npx tsc -b`
- [ ] **Step 5: Commit** `git commit -m "feat(web): open 评测多进行中卡与达上限口径提示"`

### Task 9: 前端 websearch 页面 + 全量回归

**Files:**
- Modify: `frontend/src/pages/websearch-eval/WebSearchEval.tsx`
- Test: `frontend/src/pages/websearch-eval/WebSearchEval.test.tsx`

**Interfaces:**
- Consumes: Task 7 形状；本页已拉 closed/open 两形态历史（`closedBusyRunId`/`openBusyRunId` `:211/:217`）
- 差异点：`busyHint` `:469-471` 三分支（自有 active / closed busy / open busy）合并为「当前并发 N 个评测 run（全形态合计）」计数口径提示；`:374` 效果守卫的 `activeRun !== null` → `activeRuns.length > 0`（对端 busy 分支暂保原语义，仅文案变）

- [ ] **Step 1: 改/写失败测试**——镜像 Task 7 场景 + 计数提示断言（自有 1 + closed busy 1 → 文案含「2 个」）。
- [ ] **Step 2: 跑测试确认失败** `cd frontend && npx vitest run src/pages/websearch-eval/WebSearchEval.test.tsx`
- [ ] **Step 3: 实现**（镜像 + 差异点）
- [ ] **Step 4: 跑测试确认通过** 同命令；`npx tsc -b`
- [ ] **Step 5: 全量回归**

Run: `cd frontend && npx vitest run` 与 `python -m pytest tests -q`
Expected: 全 PASS

- [ ] **Step 6: Commit** `git commit -m "feat(web): websearch 评测多进行中卡与计数口径提示"`
