# 闭环评测报告重设计 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 落地已批准的闭环评测报告重设计——θ(0.2/0.5/0.8)×K(10/15/20)×N(1/2/3) 三轴口径、N×K 网格双 R、分级 nDCG 节、记录行五指标、整体漏斗呈现、单片双门明细、历史回填迁移。

**Architecture:** 三层推进：纯标准库指标层（closed_ranking/ranking，先加原语再加节）→ 报告组装层（report.py 三件套 schema v2）→ 读侧 API + React 视图（起跑档位退役、选择器前置、明细双门）。最后一次性迁移脚本回填历史 run。设计文档 §5 的公式是唯一口径来源。

**Tech Stack:** Python 3（指标层纯标准库红线）/ FastAPI 读侧 / React 18 + antd + vitest 前端。

**Spec:** `docs/superpowers/specs/2026-12-01-closed-report-redesign-design.md`（已批准；§4 拍板表 + §5 公式表 + §8-11 是本计划的口径依据）

## Global Constraints

- 指标层红线：`closed_ranking.py` / `movie_breakdown.py` / `report.py` 不 import fastapi/numpy/scipy（只标准库 + `services.eval.ranking` 原语）。
- None≠0：空 θ 集、IDCG≤0、无 trace、旧 schema 一律 None/「暂无」，绝不记 0；唯一例外 = 计分清单空的片 P@K(N)=0.0（真实零产出，spec §4）。
- 确定性 tie-break 一律 `(-分, tag_id)`。
- CI 沿用 `ranking.bootstrap_ci` 默认（2000 次、seed 20260101、95%），不自造参数。
- 随机基线一律解析解（不采样）；N 系随机复用 `random_precision_recall(len(relevance), N·K, k)`（E[P]=E[R固k]=N·K/n、E[R真值窗]=min(k,n)/n）。
- 后端测试命令（worktree venv 坑：主检出 .venv 的 editable 指向主检出，**必须**带 worktree PYTHONPATH）：
  `PYTHONPATH=src "C:/code/research-topics/movie-tag-research/intelligent-tag-platform/.venv/Scripts/python.exe" -m pytest tests/<file>.py -v`（在 worktree 根目录执行）。
- 前端测试：`cd frontend && npm test -- src/<路径>.test.tsx`（vitest run）；lint `npm run lint`。
- 提交信息：中文 conventional commits（`feat:`/`test:`/`docs:`），一次一提交。
- 每个任务的「跑全量受影响测试」= 该任务点名的测试文件 + `tests/test_eval_closed_ranking.py`、`tests/test_assemble.py`、`tests/test_closed_eval.py`、`tests/test_api_eval.py`、`tests/test_movie_breakdown.py` 中被触碰者。

## Review Focus

1. **旧 schema report.json / 无新节的旧 run**：history 记录行、报告页各节、单片端点必须出 None/「暂无」不崩、不 NaN。→ 测试钉在 Task 5（`test_read_summary_old_schema_all_none`）与 Task 8（旧形状 fixture 渲染）。
2. **空集语义区分**：θ2 集空的片 R@K(θ2)=None（剔出平均）vs 计分清单空的片 P@K(N)=0.0（进平均）。→ Task 4 `test_empty_theta2_set_vs_empty_scoring_list`。
3. **参数校验 400 不是 500**：theta1≥theta2、k∉{10,15,20}、n∉{1,2,3}、theta∉{0.2,0.5,0.8}。→ Task 5 `test_metric_params_validation_400`。
4. **tie-break 确定性**：gt 分并列时 `gt_top_ids` 按 tag_id 字典序取前 n，两次调用同结果。→ Task 1 `test_gt_top_ids_tie_break`。
5. **迁移幂等与 raw 缺失**：重复迁移产出逐字节相同；raw 缺失的 run 三件套原样不动。→ Task 6 `test_migration_idempotent` / `test_migration_skips_raw_missing`。

---

### Task 1: 窗口与分级原语（gt_top_ids / window_hits / make_grader / ndcg 增益参数）

**Files:**
- Modify: `src/tagplatform/services/eval/ranking.py`（`ndcg_at_k` 加可选 `gain`）
- Modify: `src/tagplatform/services/eval/closed_ranking.py`（新增三个纯函数，不动既有）
- Test: `tests/test_eval_closed_ranking.py`（本任务全部新用例集中此文件）

**Interfaces:**
- Produces（后续任务全部依赖）:
  - `gt_top_ids(relevance: dict[str, float], n: int) -> frozenset[str]`——按 `(-分, tag_id)` 取前 n 个 tag_id
  - `window_hits(ranked: Sequence[str], window: Collection[str], k: int) -> int`——`ranked[:k]` 落在 window 内的条数
  - `make_grader(lo: float, hi: float) -> Callable[[float], float]`——`v>=hi→2.0；v>=lo→1.0；否则 0.0`（≥ 边界，平台惯例）
  - `ndcg_at_k(ranked, relevance, k, *, gain: Callable[[float], float] | None = None) -> float`——gain=None 时与现行为逐字节一致（既有测试不许动）

- [ ] **Step 1: 写失败测试**

`tests/test_eval_closed_ranking.py` 追加：
```python
def test_gt_top_ids_tie_break():
    rel = {"b": 0.5, "a": 0.5, "c": 0.9}
    assert gt_top_ids(rel, 2) == frozenset({"c", "a"})   # 并列 0.5 取 tag_id 小者
    assert gt_top_ids(rel, 5) == frozenset(rel)          # n 超界 → 全集

def test_window_hits_counts_top_k_only():
    assert window_hits(("t0", "t1", "t2", "t3"), {"t1", "t3"}, 2) == 1
    assert window_hits((), {"t1"}, 2) == 0

def test_make_grader_boundaries():
    g = make_grader(0.2, 0.8)
    assert g(0.79) == 1.0 and g(0.8) == 2.0 and g(0.2) == 1.0 and g(0.19) == 0.0
```
`tests/test_eval_closed_ranking.py` 追加（分级增益测 grader + `ndcg_at_k` gain 参数组合，原语归属 closed_ranking 故统一放本文件）：
```python
def test_ndcg_gain_graded():
    from tagplatform.services.eval.ranking import ndcg_at_k
    rel = {"a": 0.9, "b": 0.5, "c": 0.1}
    g = make_grader(0.2, 0.8)
    v = ndcg_at_k(("b", "c", "a"), rel, 3, gain=g)
    # 分级：a→2、b→1、c→0；理想 [2,1,0]、实际 [1,0,2]
    assert v == pytest.approx((1/1 + 0/1.585 + 2/2) / (2/1 + 1/1.585))
```

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src "C:/.../intelligent-tag-platform/.venv/Scripts/python.exe" -m pytest tests/test_eval_closed_ranking.py tests/test_ranking_metrics.py -v`
Expected: FAIL（ImportError / 函数不存在）

- [ ] **Step 3: 实现三个纯函数 + gain 参数**

`gt_top_ids`：`sorted(relevance.items(), key=lambda kv: (-kv[1], kv[0]))[:n]` 取 tag_id 集。`window_hits`：`sum(1 for t in ranked[:k] if t in window)`。`make_grader`：闭包返回 2/1/0。`ndcg_at_k` 的 gain：实际侧 `relevance.get(item, 0.0)` 过 gain、理想侧 `sorted` 后过 gain（缺省 None = 恒等，行为不变）。

- [ ] **Step 4: 跑测试确认通过（含既有全绿——gain 缺省不许改变现值）**

Run: 同 Step 2。Expected: 全 PASS。

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/ranking.py src/tagplatform/services/eval/closed_ranking.py tests/test_ranking_metrics.py tests/test_eval_closed_ranking.py
git commit -m "feat: N 系窗口原语 gt_top_ids/window_hits + 三档分级增益 make_grader + ndcg_at_k 可选 gain"
```

### Task 2: evaluate_closed 扩展（常量收敛 + n_grid/ndcg 节，GridPoint.ndcg 暂留）

**Files:**
- Modify: `src/tagplatform/services/eval/closed_ranking.py`
- Test: `tests/test_eval_closed_ranking.py`

**Interfaces:**
- Consumes: Task 1 的 `gt_top_ids`/`window_hits`/`make_grader`；`ranking.ndcg_at_k`、`ranking.random_baseline`、`random_precision_recall`。
- Produces:
  - 常量：`DEFAULT_THETAS=(0.2, 0.5, 0.8)`、`DEFAULT_KS=(10, 15, 20)`、`DEFAULT_NS=(1, 2, 3)`、`DEFAULT_PAIRS=((0.2, 0.5), (0.2, 0.8), (0.5, 0.8))`
  - `@dataclass NGridPoint`：`k: int`、`n: int`（倍数）、`n_valid: int`、`p/p_ci/r_fixk/r_fixk_ci/r_gtwin/r_gtwin_ci: float|None`（CI 为 tuple|None）、`hits: int`、`p_random/r_fixk_random/r_gtwin_random: float|None`
  - `@dataclass NdcgPoint`：`k: int`、`lo/hi: float|None`（连续=None）、`n_valid: int`、`ndcg/ndcg_ci/ndcg_random: float|None`
  - `ClosedReport` 新字段：`n_grid: list[NGridPoint]`、`ndcg_continuous: list[NdcgPoint]`、`ndcg_graded: list[NdcgPoint]`
  - `evaluate_closed(samples, thetas=DEFAULT_THETAS, ks=DEFAULT_KS, ns=DEFAULT_NS, pairs=DEFAULT_PAIRS) -> ClosedReport`
  - 口径：n_grid 逐片 P=hits/len(ranked[:k])（空清单记 0.0）、R固k=hits/k、R真值窗=hits/(n·k)、hits=Σ逐片命中；n_valid=ok 片数恒满。ndcg 节逐片算，**IDCG≤0 → None 剔除**（与现网格 0.0 混入不同——分级 (0.5,0.8) 下有 2 片全 0 增益）；`ndcg_random` 逐片 `random_baseline(len(s.relevance), {t: gain(v)}, k)["ndcg"]` 宏平均；n_grid random 逐片 `random_precision_recall(len(s.relevance), n*k, k)`（r_fixk_random = p_random 同值）。
  - **本任务不动 `GridPoint.ndcg`**（θ 网格照旧算，Task 3 一并退役——单独删会让 report 层立即红）。

- [ ] **Step 1: 写失败测试**

`tests/test_eval_closed_ranking.py` 追加（手算例钉死公式）：
```python
def test_n_grid_hand_case():
    # 10 标签：gt t0=0.9,t1=0.8,t2=0.7,t3=0.6 其余 0.1；系统前 5 = t0,t2,t4,t6,t8
    rel = {f"t{i}": (0.9 - 0.1*i if i < 4 else 0.1) for i in range(10)}
    s = ClosedSample(ranked=("t0","t2","t4","t6","t8"), relevance=rel,
                     system_scores={"t0":1.0,"t2":0.9,"t4":0.8,"t6":0.7,"t8":0.6})
    r = evaluate_closed([s], thetas=(0.5,), ks=(5,), ns=(2,), pairs=((0.2,0.8),))
    ng = r.n_grid[0]        # k=5, n=2 → 窗 = gt 前 10 = 全部
    assert ng.hits == 5     # 前 5 全在窗内
    assert ng.p == pytest.approx(1.0) and ng.r_fixk == pytest.approx(1.0)
    assert ng.r_gtwin == pytest.approx(5/10)
    assert ng.p_random == pytest.approx(10/10)      # N·K/n = 10/10
    assert ng.n_valid == 1

def test_n_grid_short_list_p_uses_actual_len():
    # 产出仅 3 条（< k=5）：P=hits/3、R固k=hits/5
    rel = {f"t{i}": 0.9 - 0.1*i for i in range(10)}
    s = ClosedSample(ranked=("t0","t1","t5"), relevance=rel, system_scores={})
    r = evaluate_closed([s], thetas=(0.5,), ks=(5,), ns=(1,), pairs=((0.2,0.8),))
    ng = r.n_grid[0]        # 窗 = gt 前 5 = t0..t4
    assert ng.hits == 2
    assert ng.p == pytest.approx(2/3) and ng.r_fixk == pytest.approx(2/5)

def test_ndcg_graded_idcg_zero_excluded():
    # 全部 gt < 0.5 → (0.5,0.8) 分级全 0 → 该片 None 剔除，n_valid=0 → None
    rel = {"a": 0.3, "b": 0.2}
    s = ClosedSample(ranked=("a","b"), relevance=rel, system_scores={})
    r = evaluate_closed([s], thetas=(0.2,), ks=(2,), ns=(1,), pairs=((0.5,0.8),))
    assert r.ndcg_graded[0].ndcg is None and r.ndcg_graded[0].n_valid == 0

def test_ndcg_sections_and_grid_constants():
    r = evaluate_closed([], ns=(1,), pairs=((0.2,0.8),))
    assert DEFAULT_THETAS == (0.2, 0.5, 0.8) and DEFAULT_KS == (10, 15, 20)
    assert DEFAULT_NS == (1, 2, 3)
    assert r.ndcg_continuous[0].lo is None and r.ndcg_graded[0].lo == 0.2
```

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src ... -m pytest tests/test_eval_closed_ranking.py -v`。Expected: FAIL（无 n_grid 属性/常量未变）。

- [ ] **Step 3: 实现**

常量替换；`ClosedReport`/`NGridPoint`/`NdcgPoint` 如 Interfaces；`evaluate_closed` 在 θ 网格循环后追加两段：n_grid 对每个 (k, n) 逐 usable 片算 `window = gt_top_ids(s.relevance, n*k)`、`hits = window_hits(s.ranked, window, k)` 三比值 + bootstrap_ci + random；ndcg 节对每个 k（连续）与每个 (pair, k)（分级）逐片 `ndcg_at_k(..., gain=...)`，**值≤0 视为 None 剔除**（IDCG≤0 时原语返回 0.0——以「该片全部分级增益和为 0」前置判断转 None），macro + CI + random。
既有用默认档的测试若因常量收敛红：改测试显式传旧档（`thetas=(0.2,0.4,0.6,0.8)`）保持手算值不变，不改公式。

- [ ] **Step 4: 跑全量指标层测试**

Run: `... -m pytest tests/test_eval_closed_ranking.py tests/test_assemble.py tests/test_movie_breakdown.py tests/test_closed_eval.py -v`。Expected: PASS（assemble/closed_eval 走显式传参路径不受常量影响；受影响者按 Step 3 尾注修）。

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/closed_ranking.py tests/test_eval_closed_ranking.py
git commit -m "feat: evaluate_closed 扩展——θ/K 档收敛三档 + N 系网格（P/R固k/R真值窗）+ 连续/分级 nDCG 节（IDCG≤0 剔除）"
```

### Task 3: report.py schema v2（grid 退役 ndcg + n_grid/ndcg 节 + baselines 三表 + md/csv 三件套）

**Files:**
- Modify: `src/tagplatform/services/eval/closed_ranking.py`（删 `GridPoint.ndcg/ndcg_ci` 字段与格内计算）
- Modify: `src/tagplatform/services/eval/report.py`
- Test: `tests/test_assemble.py`

**Interfaces:**
- Consumes: Task 2 的 `ClosedReport.n_grid/ndcg_continuous/ndcg_graded`、`DEFAULT_NS/DEFAULT_PAIRS`。
- Produces（report.json 契约，前端 Task 7/8 消费）:
  - `assemble_report(results, gt, tag_universe, thetas, ks, ns=DEFAULT_NS, pairs=DEFAULT_PAIRS, *, meta) -> dict`
  - 顶层新键 `"schema": 2`
  - `grid` 格键：`theta/k/n_valid/precision/recall/precision_ci/recall_ci/precision_random/recall_random`（**ndcg/ndcg_ci 删**）
  - `n_grid` 格键：`k/n/n_valid/p/p_ci/r_fixk/r_fixk_ci/r_gtwin/r_gtwin_ci/hits/p_random/r_fixk_random/r_gtwin_random`
  - `ndcg` 键：`{"continuous": [{k, n_valid, ndcg, ndcg_ci, ndcg_random}], "graded": [{lo, hi, k, n_valid, ndcg, ndcg_ci, ndcg_random}]}`
  - `baselines.prior` 由裸 grid 列表改为 `{"grid": [...], "n_grid": [...], "ndcg": {...同 ndcg 形...}}`（先验样本走同一 evaluate_closed 管线自动获得全部节）
  - metrics.csv 表头改 `("section", "theta", "k", "n_mult", "lo", "hi", "metric", "macro", "ci_low", "ci_high", "random_baseline")`；行：grid 节 metric∈precision/recall、n_grid 节 metric∈p/r_fixk/r_gtwin、ndcg 节 metric=ndcg（continuous 行 lo/hi 空）

- [ ] **Step 1: 写失败测试**

`tests/test_assemble.py` 追加（fixture 沿用该文件既有 MovieResult 造法）：
```python
def test_report_schema_v2_sections():
    report = assemble_report(results, gt, universe, (0.2, 0.5, 0.8), (10, 15, 20), meta=meta)
    assert report["schema"] == 2
    assert "ndcg" not in report["grid"][0]
    ng = report["n_grid"][0]
    assert set(ng) >= {"k", "n", "p", "r_fixk", "r_gtwin", "hits"}
    graded = report["ndcg"]["graded"][0]
    assert (graded["lo"], graded["hi"], graded["k"]) == (0.2, 0.5, 10)
    prior = report["baselines"]["prior"]
    assert {"grid", "n_grid", "ndcg"} <= set(prior)

def test_csv_header_and_rows(tmp_path):
    write_report(tmp_path, report)
    rows = list(csv.reader(open(tmp_path / "metrics.csv", encoding="utf-8")))
    assert rows[0] == ["section","theta","k","n_mult","lo","hi","metric","macro","ci_low","ci_high","random_baseline"]
    assert any(r[0] == "n_grid" and r[6] == "r_fixk" for r in rows[1:])
    assert any(r[0] == "ndcg" and r[4] == "0.2" for r in rows[1:])

def test_md_renders_new_sections_no_keyerror():
    md = render_report_md(report)
    assert "N×K 网格" in md and "nDCG" in md and "θ×K" in md
```
既有断言 `grid[0]["ndcg"]` 的测试改删（口径退役）。

- [ ] **Step 2: 跑测试确认失败**

Run: `... -m pytest tests/test_assemble.py -v`。Expected: FAIL（schema 键不存在 / grid 仍带 ndcg / csv 表头旧）。

- [ ] **Step 3: 实现**

`closed_ranking.py`：删 GridPoint 的 ndcg 两字段与格内 ndcgs 计算（Task 2 已把 nDCG 移入专节；`tests/test_eval_closed_ranking.py` 既有 `test_ndcg_identical_ranking_is_one` 等网格 nDCG 断言改指 `ndcg_continuous` 节）。`report.py`：`_grid_rows` 删 ndcg 键；新增 `_n_grid_rows`/`_ndcg_rows`（CI tuple→[lo,hi]）；`assemble_report` 落 `schema: 2` 与三节（先验 prior_closed 同源）；`render_report_md` 重排（θ×K 表 P/R 随机两列、N×K 表 P/R固k/R真值窗、nDCG 节连续+三档两表、先验三表；覆盖/Spearman/失败/口径/银标准不动）；csv 按 Interfaces 行形状展开三节。起跑 worker（service.py:833 传 `job.meta.get("thetas")`）暂不动——Task 5 处理；本任务内 assemble 新参有缺省，worker 不传 ns/pairs 即可跑。

- [ ] **Step 4: 跑全量后端测试**

Run: `... -m pytest tests/test_assemble.py tests/test_eval_closed_ranking.py tests/test_closed_eval.py tests/test_movie_breakdown.py -v`。Expected: PASS（test_closed_eval 若端到端断言旧 report 形状，改断言新节——口径变更属本任务）。

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/closed_ranking.py src/tagplatform/services/eval/report.py tests/test_assemble.py tests/test_closed_eval.py
git commit -m "feat: report schema v2——grid 退役 nDCG + n_grid/ndcg 节 + baselines 三表 + md/csv 三件套随新口径"
```

### Task 4: movie_breakdown 五指标 + 双门明细 + kept_below_k

**Files:**
- Modify: `src/tagplatform/services/eval/movie_breakdown.py`
- Test: `tests/test_movie_breakdown.py`

**Interfaces:**
- Consumes: Task 1/2 原语与常量；`ranking.precision_at_k/recall_at_k`。
- Produces（Task 5 API 消费）:
  - `summarize_movies(rows, library_ids, *, theta1=None, theta2=None, k=None, n=None) -> dict`——缺省 0.2/0.8/10/3；`thetas/ks` 旧参数与 `pick_theta/pick_k` 从本模块两入口退役（query 校验移 Task 5 的 API 层）；返回 `{"theta1","theta2","k","n","thetas","ks","ns","rows"}`，行键 `p_at_k/r_at_k/p_n_at_k/r_n_at_k/ndcg_at_k`（θ1 门 P、θ2 门 R、P@K(N)、R@K(N)固k=hits/k、分级 nDCG）+ 既有 `spearman/n_produced/n_relevant/funnel` 等
  - `breakdown_movie(rows, tt, library_ids, library_names, *, theta1=None, theta2=None, k=None, n=None) -> dict | None`
  - produced 行键：`hit_theta1: bool`（gt_score ≥ θ1）、`hit_n: bool`（∈ 窗(k,n)）；`hit` 单门退役
  - misses 行键：`miss_theta2: bool`（gt≥θ2 ∧ ∉top-K）、`miss_n: bool`（∈窗 ∧ ∉top-K）、`lost_at` 扩枚举 `kept_below_k`（产出但名次 ≥ K）
  - miss 语义变更：相关 ∧ 不在系统 top-K（原=未产出）——θ2 门与 N 门一表双标记，任一命中即入表

- [ ] **Step 1: 写失败测试**

`tests/test_movie_breakdown.py` 追加：
```python
def test_five_metrics_and_dual_gates():
    payload = summarize_movies(rows, library_ids, theta1=0.2, theta2=0.8, k=10, n=3)
    row = payload["rows"][0]
    assert {"p_at_k","r_at_k","p_n_at_k","r_n_at_k","ndcg_at_k"} <= set(row)
    detail = breakdown_movie(rows, tt, library_ids, library_names,
                             theta1=0.2, theta2=0.8, k=10, n=3)
    assert {"hit_theta1", "hit_n"} <= set(detail["produced"][0])
    assert {"miss_theta2", "miss_n"} <= set(detail["misses"][0])

def test_empty_theta2_set_vs_empty_scoring_list():
    # 片 A：gt={t0:0.5}、produced=[t0] → θ2=0.8 集空 → r_at_k=None（None≠0）；
    # 窗(top-30)={t0} → p_n_at_k=1/1=1.0 照算
    rows_a = [{"tt": "A", "title": "a", "ok": True, "produced": [
        {"tag_id": "t0", "tag_name": "t0", "sf": 0.9, "confidence": 0.5,
         "evidence_count": 2}], "gt": {"t0": 0.5}}]
    row = summarize_movies(rows_a, {"t0"}, theta1=0.2, theta2=0.8,
                           k=10, n=3)["rows"][0]
    assert row["r_at_k"] is None
    assert row["p_n_at_k"] == 1.0
    # 片 B：ok=True、produced=[]、gt={t0:0.5} → 计分清单空 → 零产出非缺数据：
    # p_n_at_k=r_n_at_k=0.0（p_at_k 走原语 0/10=0.0）
    rows_b = [{"tt": "B", "title": "b", "ok": True, "produced": [],
               "gt": {"t0": 0.5}}]
    row_b = summarize_movies(rows_b, {"t0"}, theta1=0.2, theta2=0.8,
                             k=10, n=3)["rows"][0]
    assert row_b["p_n_at_k"] == 0.0 and row_b["r_n_at_k"] == 0.0

def test_miss_semantics_below_k_and_lost_at():
    # gt={t0:0.9,t1:0.85,t2:0.3}、k=1、θ2=0.8、n=1（窗={t0}）；
    # produced 按 sf 序 t1 在前 → top-1={t1}
    # → t0：miss_theta2=True（gt≥0.8 ∉top-1）、miss_n=True（∈窗 ∉top-1）、
    #        lost_at="kept_below_k"（产出但名次 2 ≥ k=1，不依赖 trace）
    # → t1/t2 不入表（t1 ∈top-1；t2 两门都不命中）
    ...
def test_reconciliation_with_grid_extends_to_n_and_graded():
    # 同一批 rows 构造 ClosedSample 喂 evaluate_closed：
    # 逐片 p_n_at_k/r_n_at_k == n_grid 对应 (k,n) 格 p/r_fixk 精确相等；
    # 逐片 ndcg_at_k == ndcg_graded 对应 (lo,hi,k) 值相等（None 片两侧同 None）
    ...
```
既有 `pick_theta`/`pick_k`/`theta_p/theta_r` 签名用例改写为门参语义（`pick_theta`/`pick_k` 函数删除）。

- [ ] **Step 2: 跑测试确认失败**

Run: `... -m pytest tests/test_movie_breakdown.py -v`。Expected: FAIL。

- [ ] **Step 3: 实现**

`_movie_metrics` 扩为五元组（θ1 门 p、θ2 门 r、`window_hits` 派生 p_n/r_n、`ndcg_at_k(..., gain=make_grader(theta1, theta2))`）；θ 空集判 None 逻辑各门各管（p_at_k 在 θ1 集空时 None、r_at_k 在 θ2 集空时 None——对账格的 None 规则同 evaluate）；`_lost_at` 增 `kept_below_k` 分支（tag 在 produced 且名次 ≥ k）；misses 构造改 `relevant ∧ ∉ ranked[:k]` 双门并集，按 `(-gt_score, tag_id)` 排。docstring 更新口径（漏检=召回侧语义含排序不力）。

- [ ] **Step 4: 跑测试确认通过 + 对账绿**

Run: `... -m pytest tests/test_movie_breakdown.py tests/test_assemble.py -v`。Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/movie_breakdown.py tests/test_movie_breakdown.py
git commit -m "feat: 单片五指标（θ1/θ2/N/固k/分级nDCG）+ produced 双 hit 门 + misses 双门一表 + kept_below_k 丢失环节"
```

### Task 5: 读侧 API——起跑档位退役 + 新 query 参数 + 记录行五指标

**Files:**
- Modify: `src/tagplatform/api/routers/eval.py`、`src/tagplatform/orchestration/eval.py`、`src/tagplatform/services/eval/service.py`
- Test: `tests/test_api_eval.py`、`tests/test_closed_eval.py`

**Interfaces:**
- Consumes: Task 3 `assemble_report` 新签名、Task 4 `summarize_movies/breakdown_movie` 新签名。
- Produces:
  - `StartRunRequest` 删 `thetas/ks` 字段；`service.start(dataset_id, movies, concurrency, *, wait=False)`（thetas/ks 参数删除，meta 落 `"thetas": list(DEFAULT_THETAS)`、`"ks": list(DEFAULT_KS)` 固定值）；worker（service.py:833）改传常量。
  - 电影两端点 query：`k: int|None`、`theta1: float|None`、`theta2: float|None`、`n: int|None`（替代 theta_p/theta_r）；校验：theta1/theta2 ∈ DEFAULT_THETAS 且 theta1 < theta2、k ∈ DEFAULT_KS、n ∈ DEFAULT_NS，否则 400 带合法值清单；`_movies_read` 删 meta 档读取（只回 rows）；`_theta_or_400` 校验基准改常量。
  - `ClosedRunSummaryOut` 字段：`p10/r10/r10_n_valid/p10_n3/r10_n3/ndcg10_graded`（旧 `ndcg10/p10/r20/coverage_median` 退役）；`_read_summary` 读 `grid(θ0.2,K10).precision`、`grid(θ0.8,K10).recall + .n_valid`、`n_grid(k=10,n=3).p/.r_fixk`、`ndcg.graded(0.2,0.8,K10).ndcg`——旧 schema（键缺失）一律 None。
  - `MovieSummaryOut/MovieDetailOut` 及行模型字段随 Task 4（`theta1/theta2/k/n/thetas/ks/ns` 包层；行键五指标 + 双 hit/双 miss）。

- [ ] **Step 1: 写失败测试**

`tests/test_api_eval.py` 追加：
```python
def test_start_run_without_thetas_ks():
    # POST /runs 不带 thetas/ks → 201；meta 落固定档
def test_metric_params_validation_400():
    # theta1=0.8,theta2=0.2 / k=7 / n=5 / theta1=0.4 → 各 400 带「需为…」detail
def test_run_movies_with_new_params():
    # GET /runs/{id}/movies?k=15&theta1=0.5&theta2=0.8&n=2 → 包层回传同值、行带五键
def test_read_summary_old_schema_all_none():
    # report.json 只有旧节（手造）→ history 行五指标全 None 不崩
```
`tests/test_closed_eval.py`：start 签名/默认档落盘断言更新。

- [ ] **Step 2: 跑测试确认失败**

Run: `... -m pytest tests/test_api_eval.py tests/test_closed_eval.py -v`。Expected: FAIL。

- [ ] **Step 3: 实现**

按 Interfaces 逐处修改（routers 的 StartRunRequest/两 query 端点、orchestration 的 create_eval_run/get_run_movies/get_run_movie_detail/_movies_read/_theta_or_400、service 的 start/meta/worker/_read_summary）。校验错误文案含合法值清单（模式同现 `_theta_or_400`）。

- [ ] **Step 4: 跑后端全量**

Run: `... -m pytest tests/test_api_eval.py tests/test_closed_eval.py tests/test_assemble.py tests/test_movie_breakdown.py tests/test_eval_closed_ranking.py -v`。Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/api/routers/eval.py src/tagplatform/orchestration/eval.py src/tagplatform/services/eval/service.py tests/test_api_eval.py tests/test_closed_eval.py
git commit -m "feat: 起跑自定义 θ/K 退役 + 指标门 query 四参（校验对固定常量）+ 记录行五指标（旧 schema 容错 None）"
```

### Task 6: 历史回填迁移脚本

**Files:**
- Create: `scripts/migrate_closed_reports.py`
- Test: `tests/test_migrate_closed_reports.py`

**Interfaces:**
- Consumes: `report.assemble_report/write_report`（Task 3 签名）、`closed_ranking` 常量。
- Produces:
  - CLI：`python scripts/migrate_closed_reports.py <eval_output_root> [--run RUN_ID] [--dry-run]`
  - 逐 run：meta.json 存在且 raw_results.json 可解析 → 由 raw 自举（行→duck-typed results：`SimpleNamespace(ok/tt/produced/error)`；gt={tt: 行 gt}；tag_universe=各行 gt 键并集排序）→ `assemble_report(results, gt, universe, DEFAULT_THETAS, DEFAULT_KS, meta=meta)` → `write_report`（三件套同写）；raw 缺失/损坏 → 跳过（打印、不动旧三件）
  - 内置锚点断言（run-20261127-105959-4965 在场时；缺席跳过）：n_grid(k=10,n=3) p≈0.7115/r_fixk≈0.6863/r_gtwin≈0.2288、ndcg.graded(0.2,0.8)@10≈0.6596、grid(0.2,10).precision 取 report 原值（迁移前后不变）——容差 1e-3
  - 幂等：纯重算同输入同输出（bootstrap seed 固定）；`--dry-run` 只算不写

- [ ] **Step 1: 写失败测试**

`tests/test_migrate_closed_reports.py`（新建）：
```python
def test_migration_rewrites_three_artifacts(tmp_path): ...
def test_migration_idempotent(tmp_path):          # 二次运行后三件套内容不变
def test_migration_skips_raw_missing(tmp_path):   # raw 缺失 run 的旧 report.json 逐字节不变
def test_migration_anchor_assertion(tmp_path):    # 手造 run-20261127 名 + 期望值错值 → 断言失败退出码非 0
```

- [ ] **Step 2: 跑测试确认失败**

Run: `... -m pytest tests/test_migrate_closed_reports.py -v`。Expected: FAIL（脚本不存在）。

- [ ] **Step 3: 实现**

如 Interfaces；错误处理（json 解析失败 → 跳过并打印 run_id 与原因；锚点断言失败 → 非零退出、不落盘该 run）。脚本顶部 docstring 写明 §9 口径（raw 自举、trace 不补、三件套同写）。

- [ ] **Step 4: 跑测试确认通过**

Run: `... -m pytest tests/test_migrate_closed_reports.py -v`。Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add scripts/migrate_closed_reports.py tests/test_migrate_closed_reports.py
git commit -m "feat: closed 历史报告回填迁移——raw 自举重算三件套 + run-20261127 锚点断言 + 幂等/dry-run"
```

### Task 7: 前端类型层 + 记录行五列 + 起跑表单退役

**Files:**
- Modify: `frontend/src/api/eval.ts`、`frontend/src/pages/closed-eval/ClosedEval.tsx`
- Test: `frontend/src/pages/closed-eval/ClosedEval.test.tsx`

**Interfaces:**
- Produces（Task 8/9 消费的类型契约）:
  - `RunSummary` 字段改 `p10/r10/r10_n_valid/p10_n3/r10_n3/ndcg10_graded: number | null`
  - `StartRunRequest` 删 `thetas/ks`
  - `ClosedEvalReport` 类型：`schema: number`、`grid: GridRow[]`（GridRow 删 ndcg/ndcg_ci）、`n_grid: NGridRow[]`、`ndcg: {continuous: NdcgRow[]; graded: GradedNdcgRow[]}`、`baselines: {prior: {grid: GridRow[]; n_grid: NGridRow[]; ndcg: {...}}}`
  - `NGridRow = {k: number; n: number; n_valid: number; p: number|null; p_ci: [number,number]|null; r_fixk: number|null; r_fixk_ci: [number,number]|null; r_gtwin: number|null; r_gtwin_ci: [number,number]|null; hits: number; p_random: number|null; r_fixk_random: number|null; r_gtwin_random: number|null}`
  - `NdcgRow = {k: number; n_valid: number; ndcg: number|null; ndcg_ci: [number,number]|null; ndcg_random: number|null}`；`GradedNdcgRow = NdcgRow & {lo: number; hi: number}`
  - `getRunMovies/getRunMovieDetail` 的 query 类型 `ThetaQuery` 改 `MetricParams = {k?: number; theta1?: number; theta2?: number; n?: number}`
  - `MovieSummaryRow` 增 `p_n_at_k/r_n_at_k/ndcg_at_k: number | null`、`MovieSummaryPayload` 包层 `theta1/theta2/k/n/ks/ns`、`ProducedTag.hit_theta1/hit_n: boolean`、`MissTag.miss_theta2/miss_n: boolean`（Task 9 消费）
- ClosedEval.tsx 历史表列：`P@10(θ0.2) / R@10(θ0.8)（title 带 n）/ P@10(N=3) / R@10(N=3) / nDCG@10三档(0.2,0.8)`；新建评测表单删 θ/K 档位输入。

- [ ] **Step 1: 写失败测试**

`ClosedEval.test.tsx`：五列渲染断言（mock history 返回五字段行；null → 暂无）；表单无 θ/K 输入（`queryByPlaceholderText(/θ/i)` 为 null）。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npm test -- src/pages/closed-eval/ClosedEval.test.tsx`。Expected: FAIL。

- [ ] **Step 3: 实现** 按 Interfaces（api/eval.ts 全部类型与两函数 query 形状；ClosedEval.tsx 列定义 202-205 区与表单 478 区）。

- [ ] **Step 4: 跑前端测试 + lint**

Run: `npm test -- src/pages/closed-eval/ClosedEval.test.tsx && npm run lint`。Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/api/eval.ts frontend/src/pages/closed-eval/ClosedEval.tsx frontend/src/pages/closed-eval/ClosedEval.test.tsx
git commit -m "feat: 前端类型契约 v2 + 记录行五指标列 + 起跑表单 θ/K 档位退役"
```

### Task 8: 报告页 8 节重排 + 三选择器 + 基线对照五指标

**Files:**
- Modify: `frontend/src/components/ClosedEvalReport.tsx`
- Test: `frontend/src/components/ClosedEvalReport.test.tsx`

**Interfaces:**
- Consumes: Task 7 类型（`n_grid/ndcg/baselines.prior/MetricParams`）、`ClosedEvalMovieTable` 的导出 `RunFunnelSummary`。
- Produces:
  - 组件状态 `{k, theta1, theta2, n}`（初值 10/0.2/0.8/3）；选择器：K∈{10,15,20}、θ 对∈三组合、N∈{1,2,3}
  - 节序：① 基线对照（系统/先验/随机 × `P@K(θ1)/R@K(θ2)/P@K(N)/R@K(N)固k/nDCG@K三档(θ1θ2)`，全跟选择器）② 整体漏斗（挂载时 `getRunMovies(runId)` 无参拉一次 → `RunFunnelSummary rows={payload.rows}`；404/失败 → 「暂无」块；θ 无关不随选择器重拉）③ θ×K 网格（P/R±CI/n_valid）④ N×K 网格（P/R固k/R真值窗±CI + 节脚注「(K=20,N=3) 真值窗=top-60/83（宇宙 72%），解释力弱；论文口径建议 N≤2」）⑤ nDCG 节（连续@K 恒显 + 三档跟选择器）⑥ 覆盖分布 ⑦ Spearman ⑧ 单片明细（`ClosedEvalMovieTable` 接收选择器四参 props）
  - `pickRow/pickField`/汇总五卡/`K_P/K_R/THETA_*_TARGET` 常量删除（选择器直取）；随机行五列：P/R 取 `grid` 格 random、N 两列取 `n_grid` 格 random、nDCG 取 `ndcg.graded` 行 `ndcg_random`（系统节内嵌）；产物下载/失败影片/银标准/口径块不动
  - props 增 `params` 透传（Task 9 消费名义：本任务把四参作 props 传给单片表——Task 9 完成消费端）

- [ ] **Step 1: 写失败测试**

`ClosedEvalReport.test.tsx`：新 schema fixture 渲染——基线表 5 列 3 行断言（含随机行 nDCG 非「暂无」）；选择器切换 K=15 后基线表取 k=15 行值；N×K 表头含「R固k/R真值窗」；nDCG 节三档行跟 θ 对；旧 schema fixture（无新节）→ 各新节「暂无」不崩。注意 `ClosedEvalMovieTable` 子组件 mock 掉（现测已 mock 模式沿用）。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npm test -- src/components/ClosedEvalReport.test.tsx`。Expected: FAIL。

- [ ] **Step 3: 实现** 按 Interfaces 重排组件（选择器 antd Select；节 ② 的无参拉取与 404 容错模式照抄 ClosedEvalMovieTable 挂载效果）。

- [ ] **Step 4: 跑测试 + lint**

Run: `npm test -- src/components/ClosedEvalReport.test.tsx && npm run lint`。Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/components/ClosedEvalReport.tsx frontend/src/components/ClosedEvalReport.test.tsx
git commit -m "feat: 报告页 8 节重排——K/θ对/N 三选择器 + 基线对照五指标三行 + N×K 网格 + nDCG 节 + 整体漏斗前置"
```

### Task 9: 单片明细表——参数化取数 + 双门列 + 漏斗点击下钻

**Files:**
- Modify: `frontend/src/components/ClosedEvalMovieTable.tsx`、`frontend/src/api/eval.ts`（getRunMovies/Detail 的 MetricParams 拼参，Task 7 已定类型）
- Test: `frontend/src/components/ClosedEvalMovieTable.test.tsx`

**Interfaces:**
- Consumes: Task 7 `MetricParams`/行类型；Task 8 报告页传入 `params` props。
- Produces:
  - props：`{runId, refreshTick?, params?: MetricParams}`（内部 θ 选择器/`changeTheta/thetaQuery` 退役；params 变化 → 重拉摘要 + 清明细缓存 + 收起展开（代际守卫沿用）；undefined → 不带参走服务端缺省——live 进度视图零改动）
  - 摘要行五指标列（表头 `P@{k}(θ{θ1}) / R@{k}(θ{θ2}) / P@{k}(N{n}) / R@{k}(N{n}) / nDCG@{k}三档`，值 payload 包层拼）
  - produced 表：`hit_theta1/hit_n` 两列（●/—）+ 行可展开（antd Table expandable 或行点击）——展开内容 = 该标签完整字段组合（sf/confidence/evidence_count + trace 候选联查 applicability/recall/outcome，按 tag_id join `detail.trace.candidates`；trace null → 只显 produced 字段并注「无追踪数据」）
  - misses 表：`miss_theta2/miss_n` 双标记列 + `lost_at`（映射表加 `kept_below_k: '排序 K 外'`）
  - 漏斗下钻：`FunnelBar`/`FunnelBars` 条可点击 → 设置 `TraceSection` 结局筛选（条↔结局映射：召回=全部、提及=unmentioned 之外、门控丢弃/挂载失败/截断/保留对应 outcome；组件内 state 提升到 DetailGroups 层）

- [ ] **Step 1: 写失败测试**

`ClosedEvalMovieTable.test.tsx`：params props 触发的请求 URL 断言（k/theta1/theta2/n 四参）；五指标列渲染；produced 双命中列；misses 双标记；`kept_below_k` 中文「排序 K 外」；漏斗条点击后踪迹表筛选值变化。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npm test -- src/components/ClosedEvalMovieTable.test.tsx`。Expected: FAIL。

- [ ] **Step 3: 实现** 按 Interfaces（代际守卫/懒加载缓存/轮询重拉逻辑保持——只换触发源：θ 选择器 → params props 深比较）。

- [ ] **Step 4: 跑测试 + lint + 前端全量**

Run: `npm test && npm run lint`。Expected: 全 PASS。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/components/ClosedEvalMovieTable.tsx frontend/src/api/eval.ts frontend/src/components/ClosedEvalMovieTable.test.tsx
git commit -m "feat: 单片明细五指标行 + produced 双命中可展开完整字段 + misses 双门标记 + 漏斗条点击下钻候选踪迹"
```

### Task 10: 文档收尾 + 全量回归

**Files:**
- Modify: `docs/eval.md`（口径变更记录）、`docs/superpowers/specs/2026-12-01-closed-report-redesign-design.md`（状态行改「已批准并实施」）
- Test: 无新增（回归确认）

**Interfaces:**
- Consumes: 前九任务全部产物。
- Produces: docs/eval.md 增补：① 档位常量与 27 组合预计算说明 ② P 分母双轨（θ 系平台固定 K / N 系实际条数）③ R 行级口径=交集/K ④ 记录行五指标定义 ⑤ 起跑档位退役 ⑥ 迁移脚本用法（两台服务器各跑一遍 + 锚点） ⑦ misses 语义变更（∉top-K + kept_below_k）。

- [ ] **Step 1: 补 docs/eval.md 与设计文档状态行**
- [ ] **Step 2: 后端全量回归**

Run: `PYTHONPATH=src "...python.exe" -m pytest tests/ -v`。Expected: 全 PASS（除已知无关失败——如有，逐条列出并说明）。

- [ ] **Step 3: 前端全量回归**

Run: `cd frontend && npm test && npm run lint`。Expected: 全 PASS。

- [ ] **Step 4: Commit**

```bash
git add docs/eval.md docs/superpowers/specs/2026-12-01-closed-report-redesign-design.md
git commit -m "docs: eval.md 口径变更记录（三轴/双轨分母/记录行/迁移）+ 设计文档状态收尾"
```

---

## 部署提醒（不属任务，执行完成后交给用户）

1. 迁移在 154.212 与 147.3 各执行：`python scripts/migrate_closed_reports.py <eval_output_root>`（先 `--dry-run` 看清单）。
2. 后端 + 前端同包部署（grid nDCG 退役与前端列变更需同步上线）。
3. 早于 2026-11-26 的 run 漏斗「暂无」为既定语义（trace 不可回补）。
