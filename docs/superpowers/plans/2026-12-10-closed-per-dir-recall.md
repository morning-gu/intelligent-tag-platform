# 闭环分目录召回与预算方案（producer v10）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 闭环分类链路的召回从全局 top-k 改为按目录预算分配（B_0/B_i/C_i），打分批均衡分配，选择按「有效目录（组内最高 Sf > Z）」保底；旧全局召回路径以 `closed_recall_mode` 开关保留供 A/B。

**Architecture:** `recall.py` 新增 `recall_candidates_per_dir`（预算公式 + 目录内余弦 top-C）与 `is_scoring_dir` 谓词；`producer.py` v10 增量——召回分派、P 过滤（生成腿合并后）、均衡分批、Z 选择；settings 新增 5 个配置 + 校验；默认值翻转（batch 1→5、max_tags 30→10）收尾，websearch 奖项上限解耦钉 30。

**Tech Stack:** Python 3.11 / pytest / FastAPI（分层红线：closed 模块不得 import）；前端 vitest。

**Spec:** `docs/superpowers/specs/2026-12-10-closed-per-dir-recall-design.md`（12 项用户裁决在内，执行者必读）

## Global Constraints

- 分层红线：`closed/recall.py`、`closed/producer.py` 不得 import fastapi（spec §模块改动）。
- Sf 公式与门控不变：`Sf = 0.2·Semb + 0.5·Sapp + 0.3·Sevi`，门控 applicability ≥ 4（spec 裁决 3）。
- 默认值（spec 裁决 2/8）：K=10（`GenerationPolicy.max_tags`，Task 7 才翻转）、R=5、G=5（`closed_batch_size`，Task 7 才翻转）、T_D=50、Z=0.5、λ=6。
- `prompt_version` 保持 `"2"`；trace 快照形状（四键口径）不变（spec 裁决 12）。
- MockLLM 按 hash(run_id, tag_id) 采样——批构成变化不得破坏确定性。
- commit 消息风格：`feat(generation): <中文描述>`，结尾 `Co-Authored-By: Claude Code <noreply@anthropic.com>`。
- 每个任务全绿后才进下一任务；存量用例失败时的适配原则：**前提依赖旧全局召回路径的钉 `closed_recall_mode="global"`，其余按新语义更新期望**。

## Review Focus

1. **λ·G 整除边界**：N_i=29/30/31 时 `floor(N_i/(λG))` 跳变（29→0、30→1）——预算公式错一位就整体漂移。测试钉在 Task 1。
2. **生成腿映射到 P 外目录**（asset / 非 content scope）：合并后必须被 P 滤网剔除、不建组。测试钉在 Task 3。
3. **T_D=0 字面语义**：`min()` 逐项取 0 → 全部 C_i=0 → per_dir 召回返回 [] → produce 沿用「候选标签为空」显式失败。测试钉在 Task 3（produce 层）。
4. **F > M 时无效目录不占保底**：竞争只在有效目录间，无效目录全部条目只能经补足进榜。测试钉在 Task 5。
5. **mode 非法值启动即错**：`closed_recall_mode="bogus"`、`closed_recall_lambda=0` 在 Settings 构造时抛错（防除零）。测试钉在 Task 2。

---

### Task 1: `recall_candidates_per_dir` 分目录预算召回

**Files:**
- Modify: `src/tagplatform/services/generation/closed/recall.py`
- Test: `tests/test_generation_closed.py`（新增用例区，紧随现有 recall 用例之后）

**Interfaces:**
- Consumes: `library_index`、`RecallCandidate`（recall.py 既有）、`TagLibrary.scope_of`、`library.directory`、`DIR_STATIC/DIR_DYNAMIC`（tags/library.py）。
- Produces:
  - `recall_candidates_per_dir(library: TagLibrary, embedder, queries: list[str], *, dir_ids: list[str] | None = None, k: int, multiplier: int, batch: int, lambda_: int, per_dir_cap: int) -> list[RecallCandidate]`（Task 3 的 producer 调用方）
  - `is_scoring_dir(library: TagLibrary, dir_id: str) -> bool`（Task 3 的 P 滤网谓词：`dir_type ∈ {dir_static, dir_dynamic}` 且 `scope_of(dir_id) == "content"`；目录不存在 → False）
  - 返回序：参与目录按 `library.dirs()` 库序，组内跨查询最高余弦降序（tie-break 按索引位置，与现有 `recall_candidates` 同款）；候选 `score` 即该余弦（Semb 语义不变）。

- [ ] **Step 1: 写失败测试（预算公式 + 排序 + P 过滤）**

```python
def test_recall_per_dir_budget_and_order(session):
    """预算公式 + 目录内 top-C + P 过滤 + 库序输出。

    库：dir_a 31 条、dir_b 30 条、dir_mood 3 条（_seed_library 默认），
    外加 dir_c（空，static/content）与 dir_actor（asset，2 条）。
    参数 k=1, multiplier=5, batch=5, lambda_=6, per_dir_cap=50：
    T=5，D=3（dir_a/dir_b/dir_mood，空与 asset 不进 P），N_R=ceil(5/3)=2，
    B_0=max(1,ceil(2/5))=1；
    dir_a: B=1+31//30=2 → C=min(10,50,31)=10；dir_b: B=1+30//30=2 → C=10；
    dir_mood: B=1+0=1 → C=3；dir_c/dir_actor: 0。
    """
    _seed_library(extra_dirs=[{"dir_id": "dir_c", ...static/content...},
                              dict(_ASSET_DIR)], extra=_ASSET_TAGS,
                  extra_tags=[(f"tag_a{i:02d}", f"甲{i}", "dir_a", "描述")
                              for i in range(31)]
                             + [(f"tag_b{i:02d}", f"乙{i}", "dir_b", "描述")
                                for i in range(30)],
                  dirs=...dir_a/dir_b 目录行...)
    # 需在 dirs 里补 dir_a（static/content）与 dir_b（static/content）目录行
    out = recall_candidates_per_dir(try_load_library(), MOCK_EMBEDDER,
                                    _content_queries(content_fixture) 或
                                    embed_content_texts(content_fixture),
                                    k=1, multiplier=5, batch=5,
                                    lambda_=6, per_dir_cap=50)
    # 期望集：全局召回（同 embedder）在 dir_a/dir_b 各自的余弦降序前 10 + dir_mood 全 3
    expected = ...  # 用 recall_candidates(library, MOCK_EMBEDDER, queries, top_k=99)
                    # 按目录分组后取各组前 C_i，镜像现算
    assert [c.tag_id for c in out] == [c.tag_id for c in expected]
    # 组间序 = 库序（dir_a 在 dir_b 前、dir_mood 在后）；组内 score 降序
    # asset 与空目录零候选
    assert not any(c.dir_id in ("dir_actor", "dir_c") for c in out)
```

- [ ] **Step 2: 跑测试验证失败**

Run: `python -m pytest tests/test_generation_closed.py::test_recall_per_dir_budget_and_order -v`
Expected: FAIL（ImportError: `recall_candidates_per_dir` 未定义）

- [ ] **Step 3: 实现 `recall_candidates_per_dir` 与 `is_scoring_dir`（recall.py）**

算法（spec 公式，签名与测试未决定的部分全在此）：

```
queries 全空 → []（与 recall_candidates 的 guard 对称）；k<0 视同 0 参与
index = library_index(library, embedder, dir_ids)；空 → []
按 dir_id 归组 index 位置 → 每组过 is_scoring_dir 谓词 → 参与组（N_i>0 天然成立）
D = 参与组数；为 0 → []
T = k × multiplier；N_R = ceil(T/D)；B_0 = max(1, ceil(N_R/batch))
best = (matrix @ query_vecs.T).max(axis=1)   # 与 recall_candidates 同款
遍历 library.dirs() 库序中的参与目录：
    N_i = 组大小；B_i = B_0 + N_i // (lambda_ * batch)
    C_i = min(batch * B_i, per_dir_cap, N_i)
    组内按 (-best[pos], pos) 排序取前 C_i，逐条映射 RecallCandidate
    （字段映射抄 recall_candidates:90-99：by_id 查定义、scope_of、aliases）
```

模块 docstring 补一段 v10 说明（预算公式与 P 口径，含「k=0 不短路召回」的边界语义）。

- [ ] **Step 4: 补边界用例（cap / T_D=0 / λ 边界 / 空查询）**

```python
def test_recall_per_dir_cap_and_zero_cap(...):
    # 同库 k=1, multiplier=5, batch=5, lambda_=6, per_dir_cap=7：
    # dir_a C_i = min(10, 7, 31) = 7；dir_b C_i = 7；dir_mood = 3
    # per_dir_cap=0：全部 C_i=0 → 返回 []（字面 min 语义）
def test_recall_per_dir_empty_queries(...):
    # queries=["", "  "] → []（不触发嵌入）
```

（λ 整除边界已由 Step 1 的 30/31 两档覆盖：30 → floor=1、29 不入库；如实现取 `int()` 截断会差一位，被 30 档位逮住。）

- [ ] **Step 5: 跑全量 recall 用例验证无回归**

Run: `python -m pytest tests/test_generation_closed.py -k recall -v`
Expected: 全 PASS（`recall_candidates` 原函数未动）

- [ ] **Step 6: Commit**

```bash
git add src/tagplatform/services/generation/closed/recall.py tests/test_generation_closed.py
git commit -m "$(cat <<'EOF'
feat(generation): 闭环分目录预算召回 recall_candidates_per_dir

Co-Authored-By: Claude Code <noreply@anthropic.com>
EOF
)"
```

---

### Task 2: settings 新配置与校验（惰性落地，无行为变化）

**Files:**
- Modify: `src/tagplatform/settings.py:94-111`（closed 配置区追加）
- Test: `tests/test_generation_closed.py`

**Interfaces:**
- Produces（Task 3-7 消费）：`closed_recall_mode: str = "per_dir"`、`closed_recall_multiplier: int = 5`、`closed_recall_lambda: int = 6`、`closed_recall_per_dir_cap: int = 50`、`closed_selection_threshold: float = 0.5`；`field_validator` 两枚（款式仿 `db_schema` validator，settings.py:43）。

- [ ] **Step 1: 写失败测试**

```python
def test_closed_recall_settings_defaults_and_validation():
    s = Settings()
    assert (s.closed_recall_mode, s.closed_recall_multiplier,
            s.closed_recall_lambda, s.closed_recall_per_dir_cap,
            s.closed_selection_threshold) == ("per_dir", 5, 6, 50, 0.5)
    with pytest.raises(ValidationError):
        Settings(closed_recall_mode="bogus")
    with pytest.raises(ValidationError):
        Settings(closed_recall_lambda=0)
```

- [ ] **Step 2: 跑测试验证失败**

Run: `python -m pytest tests/test_generation_closed.py::test_closed_recall_settings_defaults_and_validation -v`
Expected: FAIL（字段不存在）

- [ ] **Step 3: 实现 settings 字段 + 两个 field_validator**

`closed_recall_mode` 合法值 `{global, per_dir}`（错误文案含合法值枚举）；`closed_recall_lambda` ≥ 1（文案点明防除零）。每字段一行中文注释（用途 + TAGPLT_ 环境变量可覆盖 + 指回 spec）。此时**没有任何消费方**——`closed_batch_size`/`max_tags` 默认值本任务不动（Task 7 统一翻转）。

- [ ] **Step 4: 跑测试验证通过**

Run: `python -m pytest tests/test_generation_closed.py::test_closed_recall_settings_defaults_and_validation -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/settings.py tests/test_generation_closed.py
git commit -m "$(cat <<'EOF'
feat(generation): 闭环分目录召回的 5 项配置与校验

Co-Authored-By: Claude Code <noreply@anthropic.com>
EOF
)"
```

---

### Task 3: producer 召回分派 + P 过滤（生成腿合并后）

**Files:**
- Modify: `src/tagplatform/services/generation/closed/producer.py:200-243`（召回/合并/过滤段）、模块 docstring（追加 v10 增量段）
- Test: `tests/test_generation_closed.py`

**Interfaces:**
- Consumes: Task 1 的 `recall_candidates_per_dir` / `is_scoring_dir`；Task 2 的 `closed_recall_mode` 等 settings。
- Produces: producer 行为——per_dir 模式下候选来自预算召回，合并生成腿后统一过 P 滤网；global 模式逐字节保持现状（含 dir_asset 事后过滤）。

- [ ] **Step 1: 写失败测试（per_dir 分派 + 预算生效）**

```python
def test_closed_produce_per_dir_budget_trims_candidates(session, content_fixture,
                                                         monkeypatch):
    """per_dir：dir_a 31 条只送 C_i=10 条进 prompt（预算裁剪可观察）。"""
    # 库同 Task 1（dir_a 31 / dir_b 30 / dir_mood 3），policy max_tags=1
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_recall_mode="per_dir",
                                         closed_batch_size=50))
    spec = _build_spec(session, content_fixture, run_id="r40",
                       policy=GenerationPolicy(max_tags=1))
    # spy 记录 prompt；断言 dir_a 块恰 10 条标签行、全属 dir_a、
    # 且恰为该目录余弦前 10（镜像现算）；dir_b 同理 10；dir_mood 3
```

- [ ] **Step 2: 跑测试验证失败**

Run: `python -m pytest tests/test_generation_closed.py::test_closed_produce_per_dir_budget_trims_candidates -v`
Expected: FAIL（producer 走 global 路径，31 条全进 prompt）

- [ ] **Step 3: 实现 producer 召回分派与 P 过滤**

producer.py 步骤 1.5 处改造：`batch_size = max(1, settings.closed_batch_size)` **上提**到召回之前（预算需要 G）；按 `settings.closed_recall_mode` 分派两条召回路径；`_merge_candidates` 照旧；合并后：

```
per_dir:  candidates = [c for c in candidates if is_scoring_dir(library, c.dir_id)]
global:   candidates = [c for c in candidates if c.dir_id not in asset_dir_ids]（原样）
```

空候选 `ValueError` 判空在过滤后（现状顺序，不动）。模块 docstring 追加 v10 增量段（分目录预算召回 + P 口径 + 开关语义：只切召回，分批/选择/Z/K 无条件生效）。

- [ ] **Step 4: 写生成腿 P 外剔除与 T_D=0 用例**

```python
def test_closed_produce_per_dir_genleg_outside_p_dropped(...):
    """生成腿映射到 asset 目录标签：合并后被 P 滤网剔除，不建组不出现在
    任何 prompt（桩模式抄 _GenLegEmbedder：生成词向量 [1,0] 与 asset 标签
    「张三」passage [1,0] 余弦 1.0 ≥ min_cos，其余标签 [0,1]）。"""
    # Settings(per_dir, closed_generate_recall=True, ...) + _GenScriptedLLM
    # 断言：所有 prompt 不含「张三」；trace candidates 无该 tag_id；产出不含

def test_closed_produce_per_dir_zero_cap_raises(...):
    """T_D=0 → 全部 C_i=0 → 候选空 → 沿用「候选标签为空」显式失败。"""
    # Settings(closed_recall_mode="per_dir", closed_recall_per_dir_cap=0)
    # pytest.raises(ValueError, match="候选标签为空")
```

- [ ] **Step 5: 跑测试验证通过，再跑全量 closed 用例并适配**

Run: `python -m pytest tests/test_generation_closed.py -v`
Expected: 新用例 PASS；存量失败项按下述**已知清单**钉 global（前提依赖旧全局召回）：
- `test_closed_produce_unmountable_dropped_before_selection`（787）与
  `test_closed_produce_unmountable_scene_unknown_evidence_backfills`（830）：
  scene/character scope 目录必须被召回——加
  `monkeypatch.setattr(closed_module, "get_settings", lambda: Settings(closed_recall_mode="global"))`
- `_gen_leg_settings()`（1537）：工厂内加 `closed_recall_mode="global"`
  （top_k 落榜前提依赖 global 召回）
- 其余失败：前提属旧路径 → 钉 global；语义本应变化 → 更新期望（如 asset
  用例的 docstring 前置证明仍直调 `recall_candidates` 模块函数，不受影响）

- [ ] **Step 6: Commit**

```bash
git add src/tagplatform/services/generation/closed/producer.py tests/test_generation_closed.py
git commit -m "$(cat <<'EOF'
feat(generation): producer v10 召回分派 per_dir 与 P 过滤

Co-Authored-By: Claude Code <noreply@anthropic.com>
EOF
)"
```

---

### Task 4: 均衡分批与 trace 批序（per_dir 模式）

**Files:**
- Modify: `src/tagplatform/services/generation/closed/producer.py:266-340`（批次循环）
- Test: `tests/test_generation_closed.py`

**Interfaces:**
- Consumes: Task 2 的 settings；Task 3 的分派结果。
- Produces: per_dir 模式批次构造 = 均衡分配；global 模式 = 顺序切片（原样）；两模式 trace 的 `batch` 序号统一为组内批序 0..S-1（global 现值 `start//batch_size` 与之恒等，行为不变）。

- [ ] **Step 1: 写失败测试**

```python
def test_closed_produce_balanced_batches(session, content_fixture, monkeypatch):
    """per_dir 均衡分批：dir_genre 12 条、batch=5 → S=3 批 4/4/4
    （顺序切片会是 5/5/2，可分辨）；global 同库 5/5/2（旧行为钉住）。"""
    # _seed_library(extra_tags=[(f"tag_g{i:02d}", ...) for i in range(9)])
    # （dir_genre 3+9=12 条；policy 默认 → C_i=12 全召回）
    # Settings(closed_recall_mode="per_dir", closed_batch_size=5)：spy 收
    # dir_genre 组的 3 个 prompt → 各 4 条标签行、并集=12、连续不重叠
    # trace snapshot candidates 的 batch 值恰为 {0,1,2} 且各批 4 条
    # Settings(closed_recall_mode="global", ...)：dir_genre 3 批 5/5/2
```

- [ ] **Step 2: 跑测试验证失败**

Run: `python -m pytest tests/test_generation_closed.py::test_closed_produce_balanced_batches -v`
Expected: FAIL（per_dir 当前仍是顺序切片 5/5/2）

- [ ] **Step 3: 实现均衡分批**

批次列表构造替换循环外壳（打分/重试/trace 体内逻辑不动）：

```
n = len(members)
per_dir:  s = ceil(n / batch_size)；q, r = divmod(n, s)
          batches = [members[j*q + min(j, r) : j*q + min(j, r) + q + (j < r)]
                     for j in range(s)]
global:   batches = [members[start:start+batch_size]
                     for start in range(0, n, batch_size)]（原样）
循环统一 for batch_no, batch in enumerate(batches)：
    trace.add_candidates(..., batch=batch_no)；trace.note_batch(dir_id, batch_no, ...)
```

（`j < r` 作 int 加法——前 r 批 q+1 条；batch=1 时 s=n、q=1、r=0，与顺序切片逐批恒等。）

- [ ] **Step 4: 跑全量 closed 用例**

Run: `python -m pytest tests/test_generation_closed.py -v`
Expected: 全 PASS（global 模式批序不变；per_dir 默认 batch 仍为 1 → 与旧行为恒等）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/closed/producer.py tests/test_generation_closed.py
git commit -m "$(cat <<'EOF'
feat(generation): per_dir 目录内均衡分批与批序口径

Co-Authored-By: Claude Code <noreply@anthropic.com>
EOF
)"
```

---

### Task 5: Z 选择——有效目录保底（两模式同口径）

**Files:**
- Modify: `src/tagplatform/services/generation/closed/producer.py:443-485`（全局选择段 + 5.6 日志）
- Test: `tests/test_generation_closed.py`

**Interfaces:**
- Consumes: Task 2 的 `closed_selection_threshold`（Sf 上、严格 `>`）。
- Produces: 选择规则——`best_per_dir` 照旧算组内最高；`tops = sorted([e for e in best_per_dir.values() if e[0] > threshold], key=-Sf)[:M]`；补足/去重/输出降序/trace kept-m_cap 语义全部原样。

- [ ] **Step 1: 写失败测试**

```python
def test_closed_selection_invalid_dir_loses_guarantee(session, content_fixture,
                                                       monkeypatch):
    """Z=0.7（测试用，拉开档位）：dir_genre 两条 A=5/E=5（Sf∈[0.8,1.0]）
    、dir_mood 一条 A=4/E=1,1,1（Sf=0.2·Semb+0.375≤0.575）。
    M=2：旧语义 mood 保底占一席 → {genre_最高, mood}；新语义 mood 无保底
    资格、genre 次高经补足进榜 → {genre_最高, genre_次高}。"""
    # 前提断言（镜像现算 _sf）：mood 条目 Sf < 0.7
    # Settings(closed_selection_threshold=0.7)，其余默认（per_dir 即可）
    # 输出断言 {t.tag_id} == dir_genre 组内 Sf 前二；输出按 Sf 降序
```

- [ ] **Step 2: 跑测试验证失败**

Run: `python -m pytest tests/test_generation_closed.py::test_closed_selection_invalid_dir_loses_guarantee -v`
Expected: FAIL（现状每组保底，mood 占席）

- [ ] **Step 3: 实现有效目录保底**

5.5 段改造：`best_per_dir` 构造不动；`tops` 换为有效目录（组内最高 Sf 严格 `>` threshold）降序截断 `[:M]`；`rest`/补足/整体降序/trace resolve 不动。5.6 日志保留「闭环全局选择完成：」前缀（827 行用例断言依赖），计数文案改「有效目录保底」并新增有效目录数值。docstring v10 段补选择语义一句。

- [ ] **Step 4: 跑全量 closed 用例**

Run: `python -m pytest tests/test_generation_closed.py -v`
Expected: 全 PASS（既有选择用例的胜者 Sf 均 > 0.5，已在计划期核算；失败项按「更新期望」处理——选择语义本应变化）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/closed/producer.py tests/test_generation_closed.py
git commit -m "$(cat <<'EOF'
feat(generation): 闭环选择改为有效目录保底（Sf>Z）

Co-Authored-By: Claude Code <noreply@anthropic.com>
EOF
)"
```

---

### Task 6: 评测 meta 增记 `closed_recall_mode`

**Files:**
- Modify: `src/tagplatform/services/eval/service.py:414-423`（meta 字典）
- Test: `tests/test_closed_eval.py:437-444`（meta 断言区）

**Interfaces:**
- Consumes: `self._settings.closed_recall_mode`（service 构造器已持 Settings，service.py:258）。
- Produces: meta.json 新键 `"closed_recall_mode"`（additive；A/B 两臂事后可辨，spec 裁决 12）。

- [ ] **Step 1: 写失败断言**

在既有 meta 断言用例（`assert meta["llm_model"] == "mock-1"` 处）追加：

```python
assert meta["closed_recall_mode"] == "per_dir"
```

- [ ] **Step 2: 跑测试验证失败**

Run: `python -m pytest tests/test_closed_eval.py -k meta -v`（若 -k 无命中则跑文件全量）
Expected: FAIL（KeyError: closed_recall_mode）

- [ ] **Step 3: 实现 meta 键**

meta 字典 `"embedding_model"` 行后加 `"closed_recall_mode": self._settings.closed_recall_mode,`（一行，含注释指回 spec 裁决 12）。

- [ ] **Step 4: 跑 closed eval 全量用例**

Run: `python -m pytest tests/test_closed_eval.py -v`
Expected: 全 PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/service.py tests/test_closed_eval.py
git commit -m "$(cat <<'EOF'
feat(eval): 闭环评测 meta 增记 closed_recall_mode

Co-Authored-By: Claude Code <noreply@anthropic.com>
EOF
)"
```

---

### Task 7: 默认值翻转 + websearch 解耦钉 30 + 前端文案 + 断言更新

**Files:**
- Modify: `src/tagplatform/settings.py:95-97`（closed_batch_size 默认与注释）、`src/tagplatform/services/generation/base.py:38-50`（max_tags 默认与 docstring）、`src/tagplatform/services/generation/websearch/producer.py:271-274`（钉常量）、`frontend/src/pages/generation/GenerationTasks.tsx:686`、`frontend/src/api/generationRuns.ts:166-168`、`frontend/src/pages/generation/GenerationTasks.test.tsx:383,393,396`
- Test: `tests/test_websearch_eval.py`（钉死回归用例）+ 全量回归

**Interfaces:**
- Consumes: Task 1-6 全部。
- Produces: 最终口径——K=10、G=5 为默认；websearch 奖项上限不再受 `policy.max_tags` 影响（模块常量 `_AWARD_CAP = 30`）；前端提示与后端默认一致。

- [ ] **Step 1: 写失败测试（websearch 钉死）**

```python
def test_websearch_award_cap_ignores_max_tags(...):
    """policy.max_tags=2 时奖项不被截到 2（上限钉 30，与 policy 解耦）。"""
    # 起一个 websearch 评测/产线用例，policy=GenerationPolicy(max_tags=2)
    # 断言产出奖项条数 > 2（桩数据 ≥3 条奖项）
```

- [ ] **Step 2: 跑测试验证失败**

Run: `python -m pytest tests/test_websearch_eval.py::test_websearch_award_cap_ignores_max_tags -v`
Expected: FAIL（现状按 max_tags=2 截断）

- [ ] **Step 3: 实现三处翻转与钉死**

settings：`closed_batch_size: int = 5`（注释改 G 语义：预算步长 + 批上限两用，两模式共享）；base：`max_tags: int = 10`（docstring 补 v10 有效目录保底口径与 K=10）；websearch：`_AWARD_CAP = 30` 替换 `spec.policy.max_tags`（注释指明 max_tags 已回归 closed 专属）；前端：占位符「默认 30」→「默认 10」、注释同步。

- [ ] **Step 4: 全量后端回归并更新断言**

Run: `python -m pytest tests/ -x -q`
Expected: 已知影响清单（按此更新，勿盲改）：
- `test_generation_closed.py`：默认 batch=5 下 3 条/组的小库从 3 次调用变 1 次（`S=ceil(3/5)=1`）——调用计数类断言更新；解析重试用例的批构成变化（每批一条 → 每组一批），语义不变；
- `test_closed_eval.py`：干跑每片 LLM 调用数下降、输出 ≤10；
- 其余 grep 锚点：`rg -n "默认 30|max_tags=30|<= 30" tests/ src/ frontend/src/` 逐个核对是否需更新；
- websearch 用例（奖项 ≤30 默认值未变）预期零改动。

- [ ] **Step 5: 前端回归**

Run: `cd frontend && npm test`
Expected: vitest 全 PASS（占位符三处测试键已同步）

- [ ] **Step 6: Commit**

```bash
git add -A src/ tests/ frontend/src/
git commit -m "$(cat <<'EOF'
feat(generation): 闭环 v10 默认口径切换 K=10/G=5，websearch 奖项上限解耦

Co-Authored-By: Claude Code <noreply@anthropic.com>
EOF
)"
```

---

## 自查记录（writing-plans Self-Review）

- **Spec 覆盖**：12 项裁决 → Task 1（1/4/5/6/7 号裁决的公式与 P）、Task 2（2 号默认值 + 校验）、Task 3（开关 + P 位置）、Task 5（Z 裁决 9）、Task 6（裁决 12）、Task 7（裁决 2/8 + websearch 外溢消解 + 前端）；裁决 3（门控保留）与 Sf 公式不变由 Global Constraints + 各任务「不动」边界保证；Y/N_S 不新增（裁决 6）由实现范围排除。
- **顺序依赖**：Task 2 惰性（无消费方）先行钉接口；默认值翻转压轴（Task 7），此前每任务保持存量绿。
- **类型一致性**：`recall_candidates_per_dir` 签名在 Task 1 Interfaces 与 Task 3 Step 3 调用一致；`is_scoring_dir` 同。
- **Review Focus 五项**均落到 Task 1/2/3/5 的显式测试。
