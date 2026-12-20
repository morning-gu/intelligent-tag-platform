# 打标任务与闭环评测「粒度体验统一」实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 落地设计稿 9 项拍板——创建弹窗默认闭环 + 统一「内容级 Top-N / 打标粒度」表单、闭环管线支持粒度过滤与每挂载点上限、开放 Top-N 派生、任务详情层级选择框与证据场景描述、评测表单粒度选择与诊断空栏隐藏。

**Architecture:** 后端一个机制核心（closed producer 按粒度过滤候选池 + 选择语义收窄）服务生产与评测两通道（policy.target_scopes / ClosedRunConfig.target_scopes）；开放 Top-N 复用 mount 配额机制按粒度分键派生；前端五处 UI 改动 + 一处词表收口。

**Tech Stack:** FastAPI + pydantic（后端）、React + antd + vitest（前端）、pytest。

**Spec:** `docs/superpowers/specs/2026-12-20-scope-unification-design.md`（9 项拍板为唯一口径来源）

## Global Constraints

- **兼容红线**：`target_scopes` / `max_tags` 未设置 → 旧行为逐字节不变（全三级池、K=10 全局、开放 10/2 常量、老 run meta 无新键照常渲染）。
- 闭环证据落盘口径不动（`description=reason`），仅前端展示层换场景描述。
- 评测计分链不动：gt_space / 漏检 / P@K·R@K 维持全 GT 口径（拍板 7）。
- trace=None 生产路径零行为变化红线（trace 纯旁观）延续。
- 后端测试命令：`PYTHONPATH=src .venv/bin/python -m pytest tests/<file> -q`；前端：`cd frontend && npx vitest run <file>`。
- 提交信息沿仓库风格：`type(scope): 中文摘要`，正文可省。

## Review Focus

1. **兼容红线**：所有新字段未设时老路径行为不变 → Task 2/3/4/5 各有「未设回落」断言钉住。
2. **开放 dirs 为空除零**：`ceil(Top-N/0)` → Task 5 守卫断言钉住。
3. **老 run meta 无 target_scopes 键**：RunConfigSummary 不渲染该行、config_from_meta 回落 None → Task 2/8 各有断言。
4. **老任务详情无 target_type 行**：选择框隐藏 → Task 7 断言。
5. **scene_text 缺失（老 run/数据集根漂移）**：闭环证据正文回落判定理由，不空白 → Task 7 断言。

---

### Task 1: 闭环行补 generation_reason（B2）

**Files:**
- Modify: `src/tagplatform/services/generation/closed/producer.py:725` 附近（ProducedTag 映射）
- Test: `tests/test_generation_closed.py`

**Interfaces:**
- Produces: 闭环 ProducedTag.generation_reason = relevance 判定 reason（API `GenerationRunResultOut` 已透出该字段，前端无需改动）

- [ ] **Step 1: 写失败测试**（沿 `test_v5_end_to_end_mock`（:1794）的 `_produce_v5_with_mock` 夹具形态，新增用例）

```python
def test_v5_generation_reason_populated(session, content_fixture):
    """拍板 4：闭环行带 relevance 判定 reason（生成原因栏数据源）。"""
    produced = _produce_v5_with_mock(session, content_fixture)
    assert produced
    for tag in produced:
        assert tag.generation_reason          # 与 applicability_reason 同源
        assert tag.generation_reason == tag.applicability_reason
```

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py::test_v5_generation_reason_populated -q`
Expected: FAIL（generation_reason 为 None）

- [ ] **Step 3: 实现**：`producer.py` ProducedTag 映射（`applicability_reason=verdict["reason"]` 同处）加一行 `generation_reason=verdict["reason"],`

- [ ] **Step 4: 跑测试确认通过**（同 Step 2 命令，Expected: PASS；再跑全文件 `tests/test_generation_closed.py -q` 确认无回归）

- [ ] **Step 5: Commit**：`feat(closed): 闭环产出行补 generation_reason 贯通生成原因栏`

---

### Task 2: 评测链 target_scopes 贯通（B4 后端）

**Files:**
- Modify: `src/tagplatform/services/generation/closed/run_config.py`（ClosedRunConfig 字段 + resolve_eval_config + meta_config/config_from_meta）
- Modify: `src/tagplatform/api/routers/eval.py:128`（StartRunRequest）及 closed 起跑 handler（~:304 附近把字段传编排层）
- Modify: `src/tagplatform/orchestration/eval.py:847-853`（create 入口组装 partial）
- Test: `tests/test_closed_run_config.py`、`tests/test_api_eval.py`

**Interfaces:**
- Produces: `ClosedRunConfig.target_scopes: tuple[str, ...] | None`（Task 3 producer 消费）；`StartRunRequest.target_scopes`；meta `config["target_scopes"]`（Task 8 RunConfigSummary 消费）

- [ ] **Step 1: 写失败测试**（test_closed_run_config.py 追加）

```python
def test_target_scopes_resolve_and_meta_roundtrip():
    cfg = resolve_eval_config(Settings(), {"target_scopes": ["content"]})
    assert cfg.target_scopes == ("content",)
    assert resolve_eval_config(Settings(), {}).target_scopes is None  # 未设 → None（全三级）

    record = meta_config(ClosedRunConfig(target_scopes=("scene", "character")))
    assert record["target_scopes"] == ["scene", "character"]
    assert config_from_meta(record).target_scopes == ("scene", "character")
    # 老 meta 无键 → None
    assert config_from_meta(meta_config(ClosedRunConfig())).target_scopes is None
```

test_api_eval.py 追加（沿 `test_start_run_three_path_inputs`（:326）的 client 起跑 + `_await_file` meta 断言形态）：

```python
def test_start_run_target_scopes_meta(client):
    # 起跑 payload 带 "target_scopes": ["content"] → meta["config"]["target_scopes"] == ["content"]
def test_start_run_target_scopes_invalid_422(client):
    # "target_scopes": ["bogus"] → 422
```

- [ ] **Step 2: 跑测试确认失败**：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_run_config.py -q tests/test_api_eval.py -q`（分别跑）Expected: 新用例 FAIL

- [ ] **Step 3: 实现**：
  - `ClosedRunConfig` 加 `target_scopes: tuple[str, ...] | None = None`；`resolve_eval_config` 加 `target_scopes=(tuple(v) if (v := overrides.get("target_scopes")) else None)`；`meta_config` 顶层加 `"target_scopes": list(config.target_scopes) if config.target_scopes else None`；`config_from_meta` 逆映射同键（缺键/空 → None）。
  - `StartRunRequest` 加 `target_scopes: list[Literal["content","scene","character"]] | None = Field(default=None, min_length=1)`；router handler 透传编排层；编排 create 入口在 `partial` 组装后加 `partial["target_scopes"] = target_scopes`（新参数）。

- [ ] **Step 4: 跑测试确认通过**（Step 2 全量命令 + `tests/test_closed_run_config.py tests/test_api_eval.py -q` 整体无回归）

- [ ] **Step 5: Commit**：`feat(eval): 闭环评测起跑贯通 target_scopes（请求→解析→meta 留痕）`

---

### Task 3: 闭环 producer 粒度过滤（B1a）

**Files:**
- Modify: `src/tagplatform/services/generation/closed/producer.py`（`produce()` 拆池前，~:448）
- Test: `tests/test_generation_closed.py`

**Interfaces:**
- Consumes: Task 2 的 `ClosedRunConfig.target_scopes`
- Produces: effective_scopes 解析语义（Task 4 复用同一判定，建议提取模块级函数 `effective_scopes(spec, cfg) -> frozenset[str]`）

- [ ] **Step 1: 写失败测试**（沿 `test_v5_non_content_scope_dropped`（:1848）的 scene_dir 夹具形态，`_produce_v5_with_mock` 支持 `extra_dirs`/`policy`/`cfg`）

```python
def test_v5_target_scopes_policy_filter(session, content_fixture):
    """拍板 1-2：policy.target_scopes 过滤池——content-only 场景目录零实例。"""
    produced = _produce_v5_with_mock(
        session, content_fixture, scene_dir=_SCENE_DIR,
        policy=GenerationPolicy(target_scopes=["content"]))
    assert all(t.target_type == "content" for t in produced)
    assert not any(t.target_type == "scene" for t in produced)

def test_v5_target_scopes_scene_only(session, content_fixture):
    """scene-only：content 池整体跳过（不评分）。"""
    produced = _produce_v5_with_mock(
        session, content_fixture, scene_dir=_SCENE_DIR,
        policy=GenerationPolicy(target_scopes=["scene"]))
    assert all(t.target_type == "scene" for t in produced)

def test_v5_target_scopes_closed_config_precedence(session, content_fixture):
    """评测通道优先：closed_config.target_scopes 覆盖 policy 未设 → 同过滤。"""
    produced = _produce_v5_with_mock(
        session, content_fixture, scene_dir=_SCENE_DIR,
        cfg=_v5_cfg(target_scopes=("scene",)))
    assert all(t.target_type == "scene" for t in produced)
```

`_SCENE_DIR` = `test_v5_non_content_scope_dropped`（:1858-1862）的 dir_scene dict 提为模块常量复用；`_v5_cfg` 补 `target_scopes` 透传（或测试内直接构造 `ClosedRunConfig` 替换）。未设回落：既有 `test_v5_non_content_scope_dropped` 本身就是回归门（不加 target_scopes 时 scene 实例照常产出）。

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py -k target_scopes -q`
Expected: FAIL（过滤不生效）

- [ ] **Step 3: 实现**：`produce()` 内 `cfg = _config_for_spec(spec)` 之后解析 `scopes = effective_scopes(spec, cfg)`（优先级 `cfg.target_scopes` → `spec.policy.target_scopes` → 全三级，`or` 链）；召回结果进拆池前过滤 `candidates = [c for c in candidates if c.scope in scopes]`——scene/character 池随之自然为空（`if scene_pool and scenes:` 结构性跳过），trace 入册/漏斗计数自然收敛。

- [ ] **Step 4: 跑测试确认通过**（`-k target_scopes` + 全文件 `-q` 无回归）

- [ ] **Step 5: Commit**：`feat(closed): producer 按 target_scopes 过滤候选池（policy/closed_config 双通道）`

---

### Task 4: Top-N 收窄为内容级 + 每挂载点上限 2（B1b）

**Files:**
- Modify: `src/tagplatform/services/generation/closed/selection.py`（新增 `select_mount_rows`）
- Modify: `src/tagplatform/services/generation/closed/producer.py:694-712`（选择段拆分）+ 模块常量 `_MAX_TAGS_PER_MOUNT = 2`
- Test: `tests/test_generation_closed.py`

**Interfaces:**
- Consumes: Task 3 的池过滤
- Produces: `select_mount_rows(rows: list[SelectionRow], *, cap: int, trace: ProduceTrace | None) -> list[SelectionRow]`（按 (target_type, target_id) 分组 sf 降序取前 cap；超限 `trace.resolve(..., "m_cap", applicability=..., sf=..., target_type=..., target_id=...)`；trace None 时纯截断）

- [ ] **Step 1: 写失败测试**

```python
def test_mount_rows_per_mount_cap(session, content_fixture):
    """拍板 2：每挂载点最多 2——同场景第 3 条过门实例记 m_cap。"""
    # scene_dir + 3 条 scene 标签全部过门（沿 :1848 夹具扩展 extra_tags）
    trace = ProduceTrace()
    produced = _produce_v5_with_mock(
        session, content_fixture, scene_dir=_SCENE_DIR,
        extra_tags=<3 条 scene 目录标签>, trace=trace,
        cfg=_v5_cfg(gate_threshold=<放行值>))
    scene_rows = [t for t in produced if t.target_type == "scene"]
    assert len(scene_rows) == 2            # cap 生效
    outcomes = {c["outcome"] for c in trace.snapshot()["candidates"]
                if c["target_type"] == "scene"}
    assert outcomes == {"kept", "m_cap"}

def test_max_tags_content_only(session, content_fixture):
    """拍板 2：M 只控内容级——M=1 时 scene 实例不受全局 K 竞争。"""
    produced = _produce_v5_with_mock(
        session, content_fixture, scene_dir=_SCENE_DIR,
        extra_tags=<2 条 scene 目录标签>,
        policy=GenerationPolicy(max_tags=1))
    assert sum(t.target_type == "content" for t in produced) <= 1
    assert sum(t.target_type == "scene" for t in produced) == 2
```

`<...>` 处的具体标签/门参取值按 `_produce_v5_with_mock` 现有 scene 用例（:1848-1900）的 mock 分数形态取「必然过门」值，实现者读该用例后填具体值。

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py -k "per_mount_cap or max_tags_content_only" -q`
Expected: FAIL（现行为：全局 K 竞争、无每挂载点上限）

- [ ] **Step 3: 实现**：
  - `selection.py` 新增 `select_mount_rows`（签名见 Interfaces）。
  - `producer.py` 选择段（:694）拆分：

```python
content_rows = [r for r in rows if r.target_type == SCOPE_CONTENT]
mount_rows = [r for r in rows if r.target_type != SCOPE_CONTENT]
selected = global_select(content_rows, max_tags=max_tags,
                         threshold=threshold, trace=trace)
selected += select_mount_rows(mount_rows, cap=_MAX_TAGS_PER_MOUNT,
                              trace=trace)
selected.sort(key=lambda row: -row.sf)
```

  - `selection_counts` 改传 `content_rows`（保底计划只算内容目录）； ProducedTag 映射与日志的「进入选择」计数说明改为内容级口径（日志文案补「场景/角色每挂载点 ≤ 2」）。

- [ ] **Step 4: 跑测试确认通过**（`-k` 过滤 + 全文件 `-q`；既有 `test_v5_no_unmentioned`、`test_v5_end_to_end_mock` 是 content-only 路径回归门）

- [ ] **Step 5: Commit**：`feat(closed): max_tags 收窄为内容级上限，场景/角色每挂载点 ≤2（超限 m_cap）`

---

### Task 5: 开放 Top-N 贯通（B3）

**Files:**
- Modify: `src/tagplatform/orchestration/generation_runs.py:95`（`_OpenGenerationRunPolicy` 加字段）
- Modify: `src/tagplatform/api/routers/eval.py:160`（`OpenRunPolicyRequest` 加字段，拍板 9 对齐）
- Modify: `src/tagplatform/services/generation/open/mount.py`（配额按粒度分键）+ `open/pipeline.py:113-124`（派生计算）
- Test: `tests/test_generation_policy.py`（沿 `test_open_max_tags_per_dir_caps_output`（:52）形态）

**Interfaces:**
- Consumes: `GenerationPolicy.max_tags`（dataclass 直通，None 合法）
- Produces: `derive_open_caps(max_tags: int | None, max_tags_per_dir: int | None, dir_count: int) -> tuple[int, int]`（纯函数，pipeline 调用）——返回 `(content_cap, per_dir)`：`content_cap = max_tags ?? 10`；`per_dir = max_tags_per_dir or ceil(max_tags/dir_count) or 2`（dir_count=0 → ceil 项跳过，Review Focus 2）；`mount(spec, common, private, verdicts, matches, audit, *, content_cap: int | None = None, per_dir: int | None = None)`——None 回落原常量

- [ ] **Step 1: 写失败测试**（test_generation_policy.py 追加）

```python
def test_derive_open_caps():
    """拍板 1/8 + Review Focus 2：ceil 派生、显式 per_dir 优先、除零守卫、未设回落。"""
    assert derive_open_caps(5, None, 3) == (5, 2)      # ceil(5/3)=2
    assert derive_open_caps(4, None, 3) == (4, 2)      # ceil(4/3)=2
    assert derive_open_caps(4, 3, 3) == (4, 3)         # 显式 per_dir 优先
    assert derive_open_caps(None, None, 3) == (10, 2)  # 未设回落现状
    assert derive_open_caps(5, None, 0) == (5, 2)      # dirs 空 → 守卫回落

def test_open_max_tags_content_cap_and_per_dir_derivation(content_fixture, tmp_path):
    """拍板 1/8：max_tags=5、3 个参与目录 → content 产出 ≤5 且单目录 ≤2；
    scene 级挂载不受该 cap（维持每挂载点 10）。"""
    # 构造库：3 个 content 目录各多标签 + 断言 content 产出 ≤5 且
    # 单目录 ≤2；scene 目录标签产出数不受 max_tags 影响
def test_open_max_tags_unset_unchanged(content_fixture, tmp_path):
    """兼容红线：max_tags 未设 → 全局 10 / 每目录 2 现行为不变。"""
```

（`test_open_max_tags_*` 的具体库构造沿 :52 现有用例的 seed 形态，实现者读该用例后填。）

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_policy.py -q`
Expected: 新用例 FAIL（derive_open_caps 未定义；max_tags 对开放无效果）

- [ ] **Step 3: 实现**：
  - 两个 policy 模型加 `max_tags: int | None = Field(default=None, ge=1)`。
  - `pipeline.py` 加 `derive_open_caps` 纯函数；`_generate` 内 `dirs = target_directories(...)`（:113）后调用，`mount()` 调用点传入 `content_cap`/`per_dir`。
  - `mount()` 加 `content_cap`/`per_dir` 关键字参数（None 回落原常量）；配额判定（mount.py:72）按粒度分键：`cap = content_cap if mount_target[0] == "content" else _MAX_CONTENT_TAGS`（拍板 8——scene/character 挂载维持每挂载点 10）。

- [ ] **Step 4: 跑测试确认通过**（`tests/test_generation_policy.py tests/test_open_pipeline.py tests/test_open_eval.py -q` 无回归）

- [ ] **Step 5: Commit**：`feat(open): 开放任务内容级 Top-N（每目录 ceil 派生；场景/角色配额维持现状）`

---

### Task 6: 创建打标任务弹窗统一（F1 + applicable_scope 透传）

**Files:**
- Modify: `frontend/src/api/catalog.ts:22`（TagNode 加 `applicable_scope: string | null`）
- Modify: `frontend/src/api/directoryOptions.ts`（返回值带 applicable_scope）
- Modify: `frontend/src/pages/generation/GenerationTasks.tsx`（弹窗）
- Test: `frontend/src/pages/generation/GenerationTasks.test.tsx`

**Interfaces:**
- Consumes: Task 5 的 `policy.max_tags`（开放侧）
- Produces: 表单载荷契约——两模式（非 websearch）恒发 `policy.target_scopes`、选填 `policy.max_tags`

- [ ] **Step 1: 写失败测试**（vitest，沿该文件既有 render/mock api 形态）

```tsx
it('默认模式为闭环', ...)            // 打开弹窗 → 闭环 radio checked
it('两模式统一显示内容级 Top-N 与打标粒度，默认仅内容级', ...)
it('开放载荷带 policy.max_tags 与 policy.target_scopes', ...)
it('闭环载荷带 policy.max_tags 与 policy.target_scopes', ...)
it('闭环选中场景目录后粒度锁定跟随', ...)  // 选 1 个 applicable_scope=scene 的目录 → 粒度 checkbox 全禁用且场景级选中
```

- [ ] **Step 2: 跑测试确认失败**：`cd frontend && npx vitest run src/pages/generation/GenerationTasks.test.tsx`

- [ ] **Step 3: 实现**：
  - mode `initialValue="closed"`（:705）；`TAG_TARGET_SCOPE_OPTIONS`/`ALL_TAG_TARGET_SCOPES` 已 import。
  - 「内容级 Top-N」（复用现 `max_tags` Form.Item）与「打标粒度」（新 `target_scopes` Form.Item，`initialValue={['content']}`，`Checkbox.Group`）两字段移出模式条件渲染，对 open/closed 统一显示；Top-N extra 文案「场景/角色每挂载点最多 2」。
  - 联动（拍板 6）：closed 模式 `dir_ids` onChange——恰选 1 个目录时把 `target_scopes` 设为 `[该目录 applicable_scope]` 并 disable（用 ref 记住锁定前的自由选择值），目录清空/改多时恢复 enable 与原值。
  - `handleCreateSubmit`：open 分支补 `policy.max_tags`（defined 时）与 `policy.target_scopes`（恒发）；closed 分支 `max_tags` 保持现逻辑、`target_scopes` 恒发。
  - `fetchTagDirectoryOptions` 返回值与选项对象补 `applicable_scope`。

- [ ] **Step 4: 跑测试确认通过**（该文件 + `npx vitest run` 全量无回归）

- [ ] **Step 5: Commit**：`feat(ui): 创建打标任务默认闭环并统一 Top-N/打标粒度表单（粒度跟随目录联动）`

---

### Task 7: 任务详情层级选择框 + 证据场景描述（F2/F3）

**Files:**
- Modify: `frontend/src/shared/labels.ts`（新增 `SCOPE_LABELS = { content: '内容级', scene: '场景级', character: '角色级' }` 收口）
- Modify: `frontend/src/components/TaskTagResults.tsx`
- Test: `frontend/src/components/TaskTagResults.test.tsx`

**Interfaces:**
- Consumes: Task 1 的 `generation_reason`（closed 行生成原因栏点亮，零前端改动）
- Produces: `SCOPE_LABELS`（Task 8 RunConfigSummary 复用）

- [ ] **Step 1: 写失败测试**

```tsx
it('closed 恒显示挂载层级选择框，全三级带计数，默认内容级', ...)
  // results 含 content+scene 行 → 选择框渲染；选项 label 含（计数）；
  // 表格默认只显示 content 行
it('内容级 0 条时默认首个非空层级', ...)   // Review Focus 4 的镜像：scene-dir 任务详情不空屏
it('无 target_type 行（老数据）选择框隐藏', ...)
it('closed 证据正文展示场景描述（sceneText 命中）', ...)
it('closed 证据正文 sceneText 缺失回落判定理由', ...)  // Review Focus 5
```

- [ ] **Step 2: 跑测试确认失败**：`cd frontend && npx vitest run src/components/TaskTagResults.test.tsx`

- [ ] **Step 3: 实现**：
  - 选择框显示条件：`(isOpen || mode === 'closed') && rows.some(r => r.result.target_type)`（websearch 不变，Review Focus 4）；`targetFilter` 初始值 `content`，内容级 0 条时初始化为首个非空层级（序 content→scene→character）；选项 = `全部层级（rows.length）` + 三级固定全列（含 0 计数，`SCOPE_LABELS`）。
  - 证据抽屉正文（:379-384）：closed 分支改为 `sceneMap?.[ev.scene_id] ? extractOpenSceneSummary(null, sceneMap[ev.scene_id]) : ev.description`（sceneText 命中 → 场景描述；缺失 → 回落现 description=判定理由）；open/websearch 分支不动。
  - `MOUNT_LEVEL_LABELS` 就近替换为共享 `SCOPE_LABELS`（本地副本删除）。

- [ ] **Step 4: 跑测试确认通过**（该文件 + 全量）

- [ ] **Step 5: Commit**：`feat(ui): 任务详情挂载层级选择框恒显示（含计数）+ 闭环证据正文换场景描述`

---

### Task 8: 评测表单粒度选择 + 配置摘要展示（F4）

**Files:**
- Modify: `frontend/src/api/eval.ts`（`StartRunRequest` 加 `target_scopes?: string[]`）
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx`（EvalFormValues + 表单 + handleStart）
- Modify: `frontend/src/components/RunConfigSummary.tsx`（meta `config.target_scopes` 渲染）
- Test: `frontend/src/pages/closed-eval/ClosedEval.test.tsx`、`frontend/src/components/RunConfigSummary.test.tsx`（无则新建）

**Interfaces:**
- Consumes: Task 2 的 `StartRunRequest.target_scopes` / meta `config["target_scopes"]`；Task 7 的 `SCOPE_LABELS`
- Produces: 无（末端）

- [ ] **Step 1: 写失败测试**

```tsx
// ClosedEval.test.tsx
it('新建评测表单显示打标粒度且默认仅内容级', ...)
it('起跑载荷携带 target_scopes', ...)          // 提交后断言 startRun 调用参数
// RunConfigSummary.test.tsx
it('meta 带 target_scopes 时渲染打标粒度行', ...)   // ["scene"] → 「场景级」
it('老 run meta 无该键不渲染', ...)              // Review Focus 3
```

- [ ] **Step 2: 跑测试确认失败**：`cd frontend && npx vitest run src/pages/closed-eval src/components/RunConfigSummary`

- [ ] **Step 3: 实现**：
  - `EvalFormValues` 加 `targetScopes: TagTargetScope[]`；「并发度」之后加 Form.Item「打标粒度」（`Checkbox.Group`，`TAG_TARGET_SCOPE_OPTIONS`，`initialValue={['content']}`，min 1 校验）；`handleStart` 的 `req.target_scopes = values.targetScopes`。
  - RunConfigSummary：GROUPS 循环之外渲染 `config.target_scopes`（数组 → `SCOPE_LABELS` 映射 join「、」；缺键/null → 不渲染该行）。

- [ ] **Step 4: 跑测试确认通过**（两文件 + 全量）

- [ ] **Step 5: Commit**：`feat(ui): 新建闭环评测支持打标粒度选择（默认内容级）+ 起跑配置摘要展示`

---

### Task 9: 单片诊断页空栏隐藏（F5）

**Files:**
- Modify: `frontend/src/components/ClosedEvalMovieTable.tsx:481`（`SCOPE_ORDER.map` 处）
- Test: `frontend/src/components/ClosedEvalMovieTable.test.tsx`

**Interfaces:**
- Consumes: 无（纯前端展示裁剪）
- Produces: 无

- [ ] **Step 1: 写失败测试**

```tsx
it('场景级/角色级 0 条时不渲染对应块，内容级恒渲染', ...)
  // detail.produced 全 content → queryByTestId('detail-produced-scene') 为 null，
  // detail-produced-content 仍在
it('场景级非空时照常渲染', ...)
```

（detail mock 沿该文件既有 MovieDetail 构造形态。）

- [ ] **Step 2: 跑测试确认失败**：`cd frontend && npx vitest run src/components/ClosedEvalMovieTable.test.tsx`

- [ ] **Step 3: 实现**：`SCOPE_ORDER.map(scope => producedScopeBlock(scope))` 改为——content 恒渲染；scene/character 在 `producedByScope[scope].length > 0` 时渲染。

- [ ] **Step 4: 跑测试确认通过**（该文件 + 全量；受影响存量断言 `detail-produced-scene/character` 跟改）

- [ ] **Step 5: Commit**：`feat(ui): 闭环评测单片诊断隐藏空粒度栏`

---

## 收尾

- [ ] 全量回归：后端 `PYTHONPATH=src .venv/bin/python -m pytest tests -q`；前端 `cd frontend && npx vitest run`。
- [ ] 对照设计稿 9 项拍板逐条勾验（含两条 Non-goal 未越界：计分链未动、证据落盘口径未动）。
