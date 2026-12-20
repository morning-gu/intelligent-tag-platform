# 场景级闭环评测改造实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 闭环评测支持场景级 GT 数据集，评测单元下沉为「影片 × 场景」，主指标 P@2/R@2/nDCG@2/HitRate@2，配套种子 GT 与前端场景报告。

**Architecture:** 复用现有 ClosedEvalService 生命周期与 producer 生成链；新增 scene GT 读取/扫描（dataset.py）、场景级报告纯函数（scene_report.py）、`GenerationSpec.eval_scene_ids` 评测过滤（producer 场景池），API 加场景摘要/明细端点，前端按 `evaluation_scope` 分发渲染。内容级链路行为不变（过滤修复仅剔除混入的场景/角色行）。

**Tech Stack:** Python 3.11（纯标准库指标层，零 numpy/scipy）、pytest、FastAPI、React + antd + vitest。

**Spec:** `docs/superpowers/specs/scene-level-closed-eval-refactor.md`（2026-12-20 拍板定稿；标签方案背景见 `scene-tag-scheme.md`）

## Global Constraints

- 分层红线：`dataset.py` / `report.py` / `scene_report.py` 不 import fastapi、零 DB 交互；service 干跑循环零 DB。
- None≠0 纪律：分母为 0 / 算不出报 None，与 0.0 严格区分；失败片 trace 不落。
- 生产链零变化红线：`eval_scene_ids=None` 时 producer 行为逐字节不变（含 trace 入册序）。
- 老数据兼容：老 content run 无 `evaluation_scope` → 按 content 渲染；`_read_summary` 对 schema≠2/3 的报告全 None。
- 内容级既有 run 报告指标与改造前一致（Task 1 只剔除非 content 行）。
- GT 文件不入 git（`data/MovieTags/gt/` 已 gitignore）；`scripts/` 下脚本不配 pytest 用例。
- 前端门禁必须 `tsc -b`（solution-style 根 tsconfig 下 `tsc --noEmit` 静默零检查）；样式保持 antd 默认蓝。
- 测试命令统一 `PYTHONPATH=src .venv/bin/python -m pytest`；新测试不得显著拖慢套件（当前 ~29s）。
- 提交信息用仓库现有风格（中文短句），不加 attribution 之外的尾注。

## Review Focus

1. **非 GT 场景必须零打标**：eval_scene_ids 过滤失效 → 评测成本失控（场景中位 10 个/片）。测试：Task 4 两用例（过滤生效 + None 回归不变）。
2. **内容级指标回归**：过滤修复把场景/角色行剔出内容级 ranked 后，纯 content run 的格值必须与改造前同数。测试：Task 1 对照用例。
3. **同标签跨场景不去重、每场景固定分母 2**：场景级计分是实例级，代表制（movie_breakdown._scoring）绝不用于场景样本。测试：Task 5。
4. **0/1 种子 GT 的 θ 档位**：θ=0.8 与 θ=1 行对 0/1 GT 同值；分级 GT 下 θ=1 可能无有效场景 → None 而非 0。测试：Task 5。
5. **老 run 与跨 scope 端点兼容**：scene 端点对 content run 返回 400「该 run 不是场景级评测」；schema 2 报告摘要键不受影响。测试：Task 8/9。

---

### Task 1: 内容级报告过滤 target_type（Phase 1）

**Files:**
- Modify: `src/tagplatform/services/eval/report.py:176-186`（assemble_report 样本构造段）
- Test: `tests/test_closed_eval.py`

**Interfaces:**
- Consumes: 现有 `MovieResult.produced` 行（八键契约，老 run 五键缺 `target_type` → 按缺省 content 处理）。
- Produces: `assemble_report` 行为变化——`ranked` 只含 `target_type=="content"` 行；签名不变，后续任务不依赖其内部。

- [ ] **Step 1: 写失败测试**

在 `tests/test_closed_eval.py` 报告组装节（`test_report_grid_matches_metrics_module` 附近，复用 `_movie`/`_prow`/`_GT2`/`_UNIVERSE` 夹具）新增：

```python
def test_report_content_scope_filters_non_content_rows():
    # 多粒度 run：scene/character 实例行不得混入内容级 ranked（拍板修复）
    produced = [
        {**_prow("t1", 0.9), "target_type": "content", "target_id": "m1"},
        {**_prow("t2", 0.95), "target_type": "scene", "target_id": "scene_001"},
        {**_prow("t3", 0.85), "target_type": "character", "target_id": "char_001"},
    ]
    mixed = assemble_report([_movie("m1", produced)], _GT2, _UNIVERSE,
                            (0.5,), (2,), meta=_meta(done=1, total=1))
    pure = assemble_report([_movie("m1", [{**_prow("t1", 0.9),
                                           "target_type": "content",
                                           "target_id": "m1"}])],
                           _GT2, _UNIVERSE, (0.5,), (2,),
                           meta=_meta(done=1, total=1))
    # 混入行剔除后，格值与纯 content run 逐字节同数
    assert [g.precision for g in mixed["grid"]] == \
        [g.precision for g in pure["grid"]]
    assert [g.recall for g in mixed["grid"]] == \
        [g.recall for g in pure["grid"]]
    # 被剔除的非交集行计入 no_gt（剔除行计数不丢）
    assert mixed["sample_accounting"]["no_gt"] == \
        pure["sample_accounting"]["no_gt"] + 2
```

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py::test_report_content_scope_filters_non_content_rows -v`
Expected: FAIL（scene/character 行混入 ranked，格值与 pure 不等）

- [ ] **Step 3: 修改 `assemble_report` 样本构造**

`report.py` 中 `rows = [row for row in result.produced if row.get("tag_id") in universe]` 改为同时要求 `row.get("target_type", "content") == "content"`（缺键旧行按 content）。docstring 补一行：内容级样本只收 content 实例行，同 tag 多 content 实例结构性不可能（content 实例键 = (tag_id, "content", asset_id) 唯一），无需代表制去重。

- [ ] **Step 4: 跑测试确认通过 + 内容级回归**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py tests/test_movie_breakdown.py -v`
Expected: 全部 PASS（既有内容级用例格值不变）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/report.py tests/test_closed_eval.py
git commit -m "闭环报告：内容级样本过滤 target_type==content，多粒度 run 不再混排"
```

---

### Task 2: scene GT 读取与数据集扫描（Phase 2a）

**Files:**
- Modify: `src/tagplatform/services/eval/dataset.py`
- Test: `tests/test_closed_eval.py`（数据集扫描节）

**Interfaces:**
- Consumes: 现有 `usable_movies(root, table)`（只按 movieId 键取交集，嵌套结构通用）、`(path, mtime+size)` 缓存手法。
- Produces:
  - `SCENE_GT_HEADER = ["movieId", "sceneId", "tagId", "relevance"]`
  - `load_scene_gt_file(gt_path: str) -> dict[str, dict[str, dict[str, float]]]`（畸形 → ValueError 带路径；同键重复后写覆盖）
  - `scan_scene_datasets(root: str) -> list[DatasetInfo]`（scope="scene"，n_scenes=Σ 每片场景数）
  - `scene_movie_entries(root: str, dataset_id: str) -> list[dict[str, str]]`（与 `movie_entries` 同口径，扫 scene 数据集）
  - `gt_scope(gt_path: str) -> str | None`（读首行判 "content"/"scene"，无法解析 → None；Task 6 消费）
  - `DatasetInfo` 新字段 `scope: str = "content"`、`n_scenes: int | None = None`

- [ ] **Step 1: 写失败测试**

```python
def test_scan_scene_datasets(root):
    (Path(root) / "gt" / "scene-seed.csv").write_text(
        "movieId,sceneId,tagId,relevance\n"
        "tt0000001,scene_001,t1,1.0\n"
        "tt0000001,scene_001,t2,1.0\n"
        "tt0000001,scene_001,t2,0.8\n"   # 重复键后写覆盖
        "tt0000001,scene_002,t9,1.0\n"
        "tt0000002,scene_001,t1,1.0\n",
        encoding="utf-8")
    infos = scan_scene_datasets(root)
    assert [i.id for i in infos] == ["scene-seed"]
    info = infos[0]
    assert info.scope == "scene" and info.n_scenes == 3
    assert info.n_tags == 3  # t1/t2/t9
    assert info.usable_movies == ["tt0000001", "tt0000002"]


def test_scan_scene_datasets_malformed_skipped(root):
    (Path(root) / "gt" / "bad-scene.csv").write_text(
        "movieId,sceneId,tagId\nx,y,z\n", encoding="utf-8")
    assert scan_scene_datasets(root) == []


def test_gt_scope_header_dispatch(root):
    scene = Path(root) / "gt" / "scene-seed.csv"
    content = Path(root) / "gt" / "emotion.csv"
    assert gt_scope(str(scene)) == "scene"
    assert gt_scope(str(content)) == "content"
    assert gt_scope(str(Path(root) / "gt" / "nope.csv")) is None


def test_load_scene_gt_file_last_write_wins(root):
    table = load_scene_gt_file(str(Path(root) / "gt" / "scene-seed.csv"))
    assert table["tt0000001"]["scene_001"] == {"t1": 1.0, "t2": 0.8}
    assert table["tt0000001"]["scene_002"] == {"t9": 1.0}
```

（scene-seed.csv 夹具可在两用例间共享——抽一个写文件的本地 helper 或直接在 `test_scan_scene_datasets` 里写。）

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py -k "scene_datasets or gt_scope or scene_gt_file" -v`
Expected: FAIL（ImportError / 函数未定义）

- [ ] **Step 3: 实现 dataset.py 四项**

1. `DatasetInfo` 加 `scope: str = "content"`、`n_scenes: int | None = None`（既有构造点零改动）。
2. `_read_scene_gt_table(path)`：表头必须逐列等于 `SCENE_GT_HEADER`；数据行 4 列、relevance 可解析 float；`(movieId, sceneId, tagId)` 重复后写覆盖；独立 `_SCENE_GT_CACHE`（(path, mtime+size) 键，同 `_GT_CACHE` 手法）。
3. `load_scene_gt_file` / `gt_scope` / `scan_scene_datasets` / `scene_movie_entries`：错误口径与 `load_gt_file` / `movie_entries` 对齐（ValueError 带路径）；`scan_scene_datasets` 组装 `DatasetInfo(id, gt_path, n_movies=len(table), n_tags=去重标签数, usable_movies=usable_movies(root, table), scope="scene", n_scenes=Σ len(scenes))`。
4. `__all__` 补四个新名字。

- [ ] **Step 4: 跑测试确认通过**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py -v`
Expected: 全部 PASS（既有 scan_datasets 用例不受影响——DatasetInfo 新字段带默认值）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/dataset.py tests/test_closed_eval.py
git commit -m "评测数据层：scene GT 四列读取、scan_scene_datasets 扫描与 gt_scope 表头判别"
```

---

### Task 3: HitRate@k 原语（Phase 2b）

**Files:**
- Modify: `src/tagplatform/services/eval/closed_ranking.py`
- Test: `tests/test_eval_closed_ranking.py`

**Interfaces:**
- Produces: `hit_rate_at_k(ranked: Sequence[str], relevance: dict[str, float], k: int, *, relevant_grade: float) -> float`（top-k 内任一标签分 ≥θ → 1.0，否则 0.0；k≤0 或 relevance 空 → 0.0）。进 `__all__`。

- [ ] **Step 1: 写失败测试**（tests/test_eval_closed_ranking.py 新增）

```python
def test_hit_rate_at_k():
    rel = {"t1": 0.9, "t2": 0.5}
    assert hit_rate_at_k(("t3", "t1"), rel, 2, relevant_grade=0.8) == 1.0
    assert hit_rate_at_k(("t3", "t2"), rel, 2, relevant_grade=0.8) == 0.0
    assert hit_rate_at_k(("t2",), rel, 2, relevant_grade=0.8) == 0.0  # θ=0.8 不相关
    assert hit_rate_at_k((), rel, 2, relevant_grade=0.8) == 0.0       # 零产出记 0
```

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_eval_closed_ranking.py::test_hit_rate_at_k -v`
Expected: FAIL（未定义）

- [ ] **Step 3: 实现**——放在 `window_hits` 附近，复用 `_relevant_ids` 同款 ≥θ 口径（从 `ranking` 模块语义对齐：`any(item in relevant for item in ranked[:k])`）。

- [ ] **Step 4: 跑测试确认通过**；`Step 5: Commit`（`git commit -m "闭环指标：新增 hit_rate_at_k 原语"`）

---

### Task 4: GenerationSpec.eval_scene_ids 评测过滤（Phase 2c）

**Files:**
- Modify: `src/tagplatform/services/generation/base.py:185`（GenerationSpec 字段）
- Modify: `src/tagplatform/services/generation/assemble.py:254-284`（build_spec 透传）
- Modify: `src/tagplatform/services/generation/closed/producer.py:487-527,617`（场景池过滤）
- Test: `tests/test_generation_closed.py`

**Interfaces:**
- Produces:
  - `GenerationSpec.eval_scene_ids: frozenset[str] | None = None`（None=不过滤；空 frozenset=零场景打标，合法性由调用方保证）
  - `build_spec(context, ..., eval_scene_ids: frozenset[str] | None = None)` 透传，不做校验
  - producer 语义：`scored_scenes`（= 全量 scenes 或按 eval_scene_ids 过滤）用于 trace 场景候选入册（:527）与场景打分循环（:617）；`scenes_by_id`（:514）与 `_scene_ids` 挂载解析映射保持全量

- [ ] **Step 1: 写失败测试**（test_generation_closed.py，仿 `test_v5_target_scopes_scene_only` 的 `_produce_v5_with_mock` 模式）

```python
def test_v5_eval_scene_ids_filters_scene_pool(session, content_fixture):
    """拍板 2：eval_scene_ids 只保留 GT 场景进场景池（零候选零打分）。"""
    extra_tags = [("tag_301", "剧情反转", "dir_scene", "关键时刻的情节反转")]
    all_spec_produced = _produce_v5_with_mock(
        session, content_fixture, extra_dirs=[_SCENE_DIR],
        extra_tags=extra_tags)
    scene_rows_all = [t for t in all_spec_produced
                      if t.target_type == "scene"]
    assert scene_rows_all  # 前提：夹具在多场景上有产出（scene_001/002）
    produced = _produce_v5_with_mock(
        session, content_fixture, extra_dirs=[_SCENE_DIR],
        extra_tags=extra_tags, eval_scene_ids=frozenset({"scene_001"}))
    scene_rows = [t for t in produced if t.target_type == "scene"]
    assert scene_rows and all(t.target_id == "scene_001" for t in scene_rows)
    # 过滤独立性：scene_001 的产出与全量打标同 sf 同集合
    kept = {(t.tag_id, t.relevance_score) for t in scene_rows}
    kept_all = {(t.tag_id, t.relevance_score) for t in scene_rows_all
                if t.target_id == "scene_001"}
    assert kept == kept_all


def test_v5_eval_scene_ids_none_unchanged(session, content_fixture):
    """None = 不过滤，生产链零变化（与不设字段时逐字节同产出）。"""
    kwargs = dict(extra_dirs=[_SCENE_DIR],
                  extra_tags=[("tag_301", "剧情反转", "dir_scene",
                               "正反双方正面冲突")])
    a = _produce_v5_with_mock(session, content_fixture, **kwargs)
    b = _produce_v5_with_mock(session, content_fixture, eval_scene_ids=None,
                              **kwargs)
    assert [(t.tag_id, t.target_type, t.target_id, t.relevance_score)
            for t in a] == [(t.tag_id, t.target_type, t.target_id,
                             t.relevance_score) for t in b]
```

若 `_produce_v5_with_mock` 无 `eval_scene_ids` 形参：给该 helper 加同形参并透传到 `_build_spec`（build 后 `spec.eval_scene_ids = ...` 赋值亦可，二选一，helper 加参更整洁）。

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py -k eval_scene_ids -v`
Expected: FAIL（TypeError/字段不存在）

- [ ] **Step 3: 实现三处**

1. `base.py`：GenerationSpec 在 `input_modalities` 后加 `eval_scene_ids` 字段（注释一行：评测过滤——None=全量，生产链零变化）。
2. `assemble.py`：`build_spec` 加 keyword-only 形参 `eval_scene_ids=None`，原样进 `GenerationSpec(...)`。
3. `producer.py`：`characters` 切片之后计算 `scored_scenes`（`spec.eval_scene_ids is None` → `scenes` 原列表，否则按 `s.scene_id in spec.eval_scene_ids` 过滤）；:527 trace 入册循环与 :617 打分循环改遍历 `scored_scenes`；`scenes_by_id` 不动。

- [ ] **Step 4: 跑测试确认通过 + producer 回归**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py -v`
Expected: 全部 PASS（含既有 scene/character/target_scopes 用例）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/base.py src/tagplatform/services/generation/assemble.py src/tagplatform/services/generation/closed/producer.py tests/test_generation_closed.py
git commit -m "评测过滤：GenerationSpec.eval_scene_ids 只对 GT 场景打标，生产链 None 零变化"
```

---

### Task 5: scene_report 纯函数（Phase 2d 报告）

**Files:**
- Create: `src/tagplatform/services/eval/scene_report.py`
- Test: `tests/test_scene_report.py`（新建）

**Interfaces:**
- Consumes: `precision_at_k`/`recall_at_k`/`ndcg_at_k`/`macro_average`/`bootstrap_ci`/`random_precision_recall`（ranking）、`hit_rate_at_k`（Task 3）、`_dump_json`/`NOTE_SILVER`/`BANNER_PARTIAL`（report.py——从 report import，不复制）。场景报告直接用原语逐场景计分，不走 ClosedSample/evaluate_closed（其 θ×K 网格与 N×K 名次窗是内容级口径）。
- Produces:
  - 常量 `SCENE_SCHEMA_VERSION = 3`、`SCENE_THETAS = (0.5, 0.8, 1.0)`、`SCENE_KS = (1, 2)`
  - `assemble_scene_report(results, scene_gt, tag_universe, *, thetas=SCENE_THETAS, ks=SCENE_KS, meta) -> dict`
  - `render_scene_report_md(report) -> str`
  - `write_scene_report(run_dir: Path, report) -> None`
  - report dict 结构（schema 3，spec §4.6 + CI 扩展）：`grid` 行含 `theta/k/n_valid/precision/recall/ndcg/hit_rate` 及各自 `_ci` 与 `precision_random/recall_random`；`macro_movie` 含四指标；`baselines.random/prior` 各为 grid 同形列表；`sample_accounting = {movies:{total,ok,failed}, scenes:{total,valid,invalid,no_output,failed_scenes}}`（无 ignored 字段——过滤后恒 0 已退役）；`failed_movies`；`calibre`（与内容级同字段）；`note`

- [ ] **Step 1: 写失败测试**（tests/test_scene_report.py，MovieResult/produced 行手构仿 test_closed_eval `_movie`/`_prow` 手法，行带 target_type/target_id）

核心用例（命名即断言）：

1. `test_scene_top2_truncation_and_cross_scene_no_dedup`——同标签 t1 在 scene_001 与 scene_002 各有产出（sf 0.9/0.8），GT 两场景都含 t1：两场景样本各自计分、`P@2` 都按固定分母 2；把 scene_002 的 ranked 行数造到 3 行（手构 produced 超 2 条）→ 只取前 2 参与计分。
2. `test_scene_no_output_scores_zero`——GT 场景有相关标签但该场景零产出：该场景 P/R/nDCG/HitRate 按 0 计入平均（不进 invalid）。
3. `test_scene_invalid_excluded`——GT 标签全在 universe 外的场景：不进平均，`sample_accounting.scenes.invalid == 1`。
4. `test_scene_macro_and_macro_movie`——两片场景数不均（3+1）：`grid` 的宏平均=场景直平均；`macro_movie` 的 precision=先片内均值再跨片均值，两者不等时断言各自公式值（手算值进断言）。
5. `test_scene_theta_1_graded_vs_binary`——0/1 GT：θ=0.8 与 θ=1.0 两行格值相同；分级 GT（0.5/0.8）下 θ=1.0 无相关集 → 格值 None 且 n_valid=0。
6. `test_scene_baselines_present`——`baselines.random` 与 `baselines.prior` 各有与 grid 同 θ×K 行；随机行 = `random_precision_recall(n=|relevance|, r=#≥θ, k)` 的宏平均手算值。
7. `test_scene_md_and_csv_written`（tmp_path）——`write_scene_report` 落 report.json（schema==3、evaluation_scope=="scene"）、report.md（含「场景级」标题与样本核算行）、metrics.csv（首行 `section,theta,k,metric,macro,ci_low,ci_high,random_baseline`；section 有 `scene` 与 `prior` 两类行）。
8. `test_scene_banner_partial`——meta.status="cancelled" → banner 文案 = `BANNER_PARTIAL`；失败率 >10% → warning 非空。

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_scene_report.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 scene_report.py**

实现要点（签名钉死，正文实现者写）：

- 样本构造：每 ok 片 × 该片 GT 每个 scene_id 一条；`ranked` = produced 行中 `target_type=="scene" and target_id==scene_id and tag_id in universe`，防御性排 `(-sf, tag_id)` 后取前 2；`relevance` = GT 场景向量 ∩ universe；`label = f"{tt}:{scene_id}"`。
- 计分：逐场景用 ranking 原语算 P/R/nDCG/HitRate 四值（θ×K 网格循环在外）；`valid_θ` = 该 θ 下存在 ≥θ 相关标签的场景；`no_output`（ranked 空、relevance 非空）四值自然为 0.0 参与平均；macro = 场景直平均（bootstrap_ci 同分布）；macro_movie = 场景值按 tt 分组片内均值 → 跨片 macro。
- 基线：random 逐场景解析期望宏平均；prior = 场景 GT 全表标签均值降序（并列 tag_id 字典序）每场景取全局 Top 2，同管线计分。两者只进报告（禁先验纪律参照行）。
- accounting：`total` = 全部选中影片的 GT 场景数；`failed_scenes` = 失败片的 GT 场景数（不进 valid/invalid）；`valid` = ok 片 relevance∩universe 非空；`invalid` = ok 片零交集；`no_output ⊆ valid`。
- md 渲染与 metrics.csv：md 含标题「场景级闭环评测报告」、θ×K 网格表（P/R/nDCG/HitRate ± CI）、随机/先验基线表、宏平均对照、失败清单、口径、note；csv 每行 `("scene"|"prior", theta, k, metric, macro, ci_low, ci_high, random_baseline)`（random_baseline 仅 scene 行填解析随机值）。
- 分层红线：不 import fastapi；MovieResult 类型标注消费（TYPE_CHECKING）。

- [ ] **Step 4: 跑测试确认通过**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_scene_report.py tests/test_closed_eval.py -v`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/scene_report.py tests/test_scene_report.py
git commit -m "场景级报告：schema 3 纯函数（P@2/R@2/nDCG@2/HitRate@2 + 双宏平均 + 随机/先验基线）"
```

---

### Task 6: ClosedEvalService 场景级接入（Phase 2e）

**Files:**
- Modify: `src/tagplatform/services/eval/service.py`（start 校验段 :428-468、_EvalJob :199-235、_run_movie :1167-1183、_result_rows :1253-1264、_write_artifacts :1283-1343、_read_summary :977-999）
- Test: `tests/test_closed_eval.py`（service 节）

**Interfaces:**
- Consumes: Task 2 `gt_scope`/`load_scene_gt_file`、Task 4 `build_spec(eval_scene_ids=...)`、Task 5 `assemble_scene_report`/`write_scene_report`。
- Produces:
  - `_EvalJob.eval_scope: str = "content"`（frozen dataclass 尾部带默认新字段）
  - 起跑搭配规则（spec §4.2）：`gt_scope=="scene"` 必须且只能配 `config.target_scopes == ("scene",)`；`target_scopes==("scene",)` 配 content GT → 400
  - scene run 的 `tag_universe` = GT 标签 ∩ 库内 scene scope 标签（`library.scope_of_tag`）
  - meta 新键：`evaluation_scope`；`dataset` 内 `n_rows/n_movies/n_scenes`（scene run）
  - raw_results 行 `gt` 键：scene run 写嵌套 `{scene_id: {tag_id: rel}}`，content run 现行为不变
  - scene run 终态：`assemble_scene_report + write_scene_report`，跳过 breakdown.json（嵌套 gt 不兼容 summarize_movies；影片级汇总走 `/scenes`）
  - `_read_summary`：schema==3 且 evaluation_scope=="scene" → 返回 `{"evaluation_scope": "scene", "p2", "r2", "ndcg2", "hit2"}`（θ=0.8 K=2 格直取，格缺 → None；content 五键 None）；schema==2 → 现行为（不写 evaluation_scope 键）

- [ ] **Step 1: 写失败测试**（service 节，夹具）

在 `tests/eval_fixture.py` 加 scene 版迷你库 `_SCENE_EVAL_DIRS/_SCENE_EVAL_TAGS`（目录 `applicable_scope: "scene"`，两标签 t1/t2 复用同 tag_id——scene 库的 tag 命名空间与 content 库独立，测试库直接用 t1/t2 即可）与 `_scene_eval_library()`。测试用例：

```python
def test_closed_scene_run_end_to_end(root):
    # 场景 GT + scene 库 + target_scopes=["scene"] 起跑成功并落 schema 3 报告
    (Path(root) / "gt" / "scene-seed.csv").write_text(
        "movieId,sceneId,tagId,relevance\n"
        "tt0000001,scene_001,t1,1.0\ntt0000001,scene_001,t2,0.6\n",
        encoding="utf-8")
    svc = ClosedEvalService(_llm, _embedder, _settings(root))
    run_id = svc.start("scene-seed", {"mode": "all"},
                       library=_scene_eval_library(), config=resolve_eval_config(
                           svc.settings, {"target_scopes": ["scene"]}),
                       wait=True)
    run_dir = Path(svc.settings.eval_output_root) / run_id
    meta = json.loads((run_dir / "meta.json").read_text())
    assert meta["evaluation_scope"] == "scene"
    assert meta["dataset"]["n_scenes"] == 1
    raw = json.loads((run_dir / "raw_results.json").read_text())
    assert raw[0]["gt"] == {"scene_001": {"t1": 1.0, "t2": 0.6}}
    report = json.loads((run_dir / "report.json").read_text())
    assert report["schema"] == 3 and report["evaluation_scope"] == "scene"


def test_closed_scene_gt_scope_mismatch_rejected(root):
    # scene GT 配 content 粒度 → 400；场景粒度配 content GT → 400
    ...  # 两组断言 pytest.raises(EvalValidationError, match="搭配")


def test_closed_scene_gt_unknown_scene_id_rejected(root):
    # GT 声明 content.json 不存在的 scene_id → 起跑拒绝并列出越权行
    # （早失败不静默缩圈，与 select_movies custom 越权同款）
    (Path(root) / "gt" / "scene-seed.csv").write_text(
        "movieId,sceneId,tagId,relevance\n"
        "tt0000001,scene_999,t1,1.0\n", encoding="utf-8")
    ...  # pytest.raises(EvalValidationError, match="scene_999")
```

（service 构造与 MockLLM 注入仿 :295 既有用例；`resolve_eval_config` 从 `tagplatform.services.generation.closed.run_config` import。若夹具单场景模板只有 scene_001，GT 就只写 scene_001。）

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py -k scene -v`
Expected: FAIL

- [ ] **Step 3: 实现 service.py 六处**（按 Interfaces 清单逐条）

关键实现注记：
1. start 校验序：gt 读取前先 `scope = gt_scope(gt_file)`；scene 分支校验搭配、读嵌套表、校验库 scene 交集非空、校验每部选中影片至少一个 GT 场景存在于该片 content.json（`DatasetReader(root).load(tt)` 读 scene_id 集，越界片名进报错明细），GT 中 content.json 不存在的 scene_id 一并拒绝（ValueError 列出越权 `(movieId, sceneId)` 全集，不静默剔除）；content 分支现行为不变（但 `target_scopes==("scene",)` 时 400）。
2. `tag_universe` scene 分支 = `sorted({t.tag_id for t in library.tags() if library.scope_of_tag(t.dir_id) == "scene"} & gt_tags)`。
3. `_run_movie`：`eval_scene_ids = frozenset(job.gt.get(tt, {})) if job.eval_scope == "scene" else None`，传 `build_spec(..., eval_scene_ids=eval_scene_ids)`。
4. `_write_artifacts`：`if job.eval_scope == "scene": assemble_scene_report(...) + write_scene_report(...)` 并跳过 breakdown.json；else 现行为。
5. `_read_summary` 按 Interfaces 的版本门扩展；`history()` 行自然带出新键。
6. meta：`evaluation_scope` 顶层键；scene 时 `meta["dataset"]` 增 `n_rows`（GT 行数）、`n_movies`、`n_scenes`。

- [ ] **Step 4: 跑测试确认通过 + service 回归**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py tests/test_api_eval.py -v`
Expected: 全部 PASS（既有 content service/API 用例不变）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/service.py tests/eval_fixture.py tests/test_closed_eval.py
git commit -m "闭环 service：场景级起跑校验/评测过滤接线/schema 3 报告落盘与摘要"
```

---

### Task 7: 种子 GT 预标脚本（拍板 1）

**Files:**
- Create: `scripts/seed_scene_gt.py`
- Reference（模式来源）: `scripts/gen_websearch_gt.py`（make_llm_client/Settings/断点续跑手法，**不复制其硬编码 Windows 路径**）

**Interfaces:**
- Produces: 命令行脚本 `PYTHONPATH=src .venv/bin/python scripts/seed_scene_gt.py --root data/MovieTags --library docs/tags/movietags-gyt360-scene.xlsx --movies tt0047396,tt0049730 [--output gt/scene-seed-draft.csv]`——逐片读 content.json 场景（description+dialogues 文本），LLM 按场景提名候选标签（候选清单 = 库 53 个 scene 标签的 tag_id+名称+描述），产出四列草稿 CSV（relevance 恒 1，供人工逐行复核删改）；断点续跑 progress 缓存 `gt/.scene-gt-progress.json`。

- [ ] **Step 1: 实现脚本**

要点：路径全部相对仓库根或从 --root 解析；LLM 输出解析失败重试 ≤2 次；每场景一行 prompt（场景描述 + 台词摘录 + 全量候选标签表），要求只提名有把握的高光标签并给一句理由；CSV 行 `movieId,sceneId,tagId,1.0`（理由写并行 `.scene-gt-notes.json` 供复核参考）。不跑平台打标链路（GT 与系统产出不得同源）。

- [ ] **Step 2: 冒烟验证（不进 pytest）**

对 2 部片跑通，检查草稿 CSV 格式与 progress 续跑；产物仅供人工复核，不提交 CSV 本体（gitignore 已覆盖 data/MovieTags/gt/）。

- [ ] **Step 3: Commit**

```bash
git add scripts/seed_scene_gt.py
git commit -m "种子 GT：场景级 LLM 预标脚本（人工复核工作流）"
```

（人工复核与定稿 `gt/scene-seed.csv` 是计划外的人工步骤——脚本交付即完成本任务。）

---

### Task 8: 数据集列表与历史摘要 API（Phase 3a）

**Files:**
- Modify: `src/tagplatform/orchestration/eval.py:147-157`（DatasetInfoOut）、`:229-260`（RunSummaryOut）、`:822-828`（list_datasets）
- Modify: `src/tagplatform/api/routers/eval.py:288-296`（/datasets 文案无改，透传即可）
- Test: `tests/test_api_eval.py`

**Interfaces:**
- Produces:
  - `DatasetInfoOut` 新字段 `scope: str = "content"`、`n_scenes: int | None = None`
  - `list_datasets` = `scan_datasets + scan_scene_datasets` 合并（按 id 排序返回；同 id 冲突不可能——header 互斥）
  - `RunSummaryOut` 新字段 `evaluation_scope: str | None = None`、`p2/r2/ndcg2/hit2: float | None = None`（`list_eval_runs` 透传 history 行，无需额外组装）

- [ ] **Step 1: 写失败测试**

```python
def test_datasets_endpoint_lists_scene_scope(client_with_root):
    # client_with_root 为该文件既有 client+数据集根夹具（沿用现名）
    rows = client_with_root.get("/api/v1/eval/closed/datasets").json()
    scene = next(r for r in rows if r["id"] == "scene-seed")
    assert scene["scope"] == "scene" and scene["n_scenes"] >= 1
    content = next(r for r in rows if r["scope"] == "content")
    assert content["n_scenes"] is None


def test_run_summary_scene_metrics(client_with_root, tmp_path):
    # 磁盘预置一个 schema 3 run 目录（meta+report），/runs 摘要带出场景指标
    ...  # 写 meta.json + report.json（θ0.8 K2 格 precision=0.71 等手造值）
    row = next(r for r in client_with_root.get(
        "/api/v1/eval/closed/runs").json() if r["run_id"] == made_id)
    assert row["evaluation_scope"] == "scene" and row["p2"] == 0.71
    # 老 content run（schema 2）p2 为 None、p10 照常
```

- [ ] **Step 2: 跑测试确认失败** → **Step 3: 实现**（三处小改） → **Step 4: 跑测试确认通过**（`pytest tests/test_api_eval.py -v`）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/orchestration/eval.py tests/test_api_eval.py
git commit -m "评测 API：数据集列表带 scope/n_scenes，历史摘要带场景级四指标"
```

---

### Task 9: 场景读侧端点（Phase 3b）

**Files:**
- Modify: `src/tagplatform/services/eval/scene_report.py`（追加读侧纯函数）
- Modify: `src/tagplatform/orchestration/eval.py`（两个编排函数 + run 自带库缓存复用）
- Modify: `src/tagplatform/api/routers/eval.py`（两个端点）
- Test: `tests/test_api_eval.py`

**Interfaces:**
- Consumes: raw_results.json 行（`gt` 嵌套、`produced` 八键含 target_type/target_id/evidence）、run 自带库缓存 `_load_eval_library(meta.library.xlsx_path)`（既有手法，movies 端点同款）、Task 3 原语。
- Produces:
  - `scene_summaries(rows: list[dict], scene_library_ids: set[str], *, theta: float = 0.8, k: int = 2) -> dict`——`{"theta", "k", "rows": [{tt, title, scene_id, ok, n_produced, n_relevant, p_at_k, r_at_k, ndcg_at_k, hit_at_k, elapsed_ms}]}`；`n_relevant` = 该场景 GT∩库 中 ≥θ 计数；失败片场景行 `ok=False`、指标 None；排序仿 summarize_movies（失败置顶 → p 升序 → tt/scene_id 字典序）
  - `scene_detail(rows, tt, scene_id, library_ids, library_names, *, theta=0.8, k=2, content=None) -> dict | None`——`{scene: {scene_id, start_ms, end_ms, description}（content 提供时）, top: [排名/标签/Sf/GT分/命中/证据], misses: [标签/GT分/lost_at], out_of_space, trace: 该场景过滤后候选}`；`lost_at` 复用 `_lost_at` 思路但 outcome 按 `(tag_id, "scene", scene_id)` 复合键取（`_outcome_by_tag` 不改，新增模块内 `_outcome_by_mount(trace, target_id)`）；未知 scene_id → None
  - `GET /api/v1/eval/closed/runs/{run_id}/scenes?theta=0.8` → 404（未知 run）/400（`meta.evaluation_scope != "scene"`，文案「该 run 不是场景级评测」）/200
  - `GET /api/v1/eval/closed/runs/{run_id}/movies/{tt}/scenes/{scene_id}` → 同上 404/400/200（scene 元信息从 meta.dataset.root 的 content.json 现读，缺失 → None）

- [ ] **Step 1: 写失败测试**（tests/test_api_eval.py：磁盘预置 scene run 目录（meta 带 evaluation_scope/library/dataset.root + raw_results 嵌套 gt 两场景 + produced 行），断言 /scenes 行值手算对齐、明细 top/misses/out_of_space/trace 分区正确、content run 访问 400、未知 run 404）

- [ ] **Step 2: 跑测试确认失败**

- [ ] **Step 3: 实现**——scene_report.py 两纯函数（只读 raw 行与库 id，零 fastapi）；orchestration 两函数（404/400 映射 + `_load_eval_library` 取库）；router 两个 GET（`require_admin` 依赖与相邻端点一致）

- [ ] **Step 4: 跑测试确认通过**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -v`

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/scene_report.py src/tagplatform/orchestration/eval.py src/tagplatform/api/routers/eval.py tests/test_api_eval.py
git commit -m "场景读侧：/scenes 摘要与场景明细端点（复合键漏斗归因）"
```

---

### Task 10: 前端 API 层（Phase 4a）

**Files:**
- Modify: `frontend/src/api/eval.ts`

**Interfaces:**
- Produces（TS）:
  - `DatasetInfo` 增 `scope: 'content' | 'scene'`、`n_scenes: number | null`
  - `RunSummary` 增 `evaluation_scope?: 'content' | 'scene' | null`、`p2/r2/ndcg2/hit2?: number | null`
  - `SceneSummaryRow { tt; title; scene_id; ok; n_produced; n_relevant; p_at_k; r_at_k; ndcg_at_k; hit_at_k; elapsed_ms }`、`SceneSummaryPayload { theta; k; rows: SceneSummaryRow[] }`
  - `SceneDetailPayload`（Task 9 scene_detail 的镜像，含 scene/top/misses/out_of_space/trace）
  - `listRunScenes(runId: string, theta?: number): Promise<SceneSummaryPayload>`（GET `/api/v1/eval/closed/runs/${runId}/scenes`，theta query）
  - `getRunSceneDetail(runId: string, tt: string, sceneId: string): Promise<SceneDetailPayload>`

- [ ] **Step 1: 实现类型与两个 fetcher**（仿文件内既有 fetcher 风格）
- [ ] **Step 2: 验证**

Run: `cd frontend && npm run build`
Expected: tsc -b 零错误；`npx vitest run src/api` 无回归（如有 api 层测试）

- [ ] **Step 3: Commit**

```bash
git add frontend/src/api/eval.ts
git commit -m "前端 API：数据集 scope、run 摘要场景指标与场景读侧类型"
```

---

### Task 11: 起跑表单联动与历史列表（Phase 4b）

**Files:**
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx`
- Test: `frontend/src/pages/closed-eval/ClosedEval.test.tsx`

**Interfaces:**
- Consumes: Task 10 的 `DatasetInfo.scope/n_scenes`、`RunSummary.evaluation_scope/p2/...`。
- Produces: 起跑表单 scope 联动行为（spec §6.1）+ 历史列表评测粒度列（spec §6.2）。

- [ ] **Step 1: 写失败测试**（ClosedEval.test.tsx 新增）

1. 数据集 Select 渲染 scene 数据集时 option 带「场景级」标识，content 带「内容级」。
2. 选中 scene 数据集 → 粒度 Checkbox 只剩 scene 可选且锁定为 ["scene"]、出现提示「该数据集包含 N 个参与评测场景」；切回 content 数据集恢复默认多选。
3. 历史表含「评测粒度」列：evaluation_scope=="scene" 的行显示 P@2/R@2/nDCG@2/HitRate@2（取 RunSummary.p2 等字段），无 evaluation_scope 的行显示现有 P@10/R@10/nDCG@10。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npx vitest run src/pages/closed-eval/ClosedEval.test.tsx`
Expected: 新增用例 FAIL

- [ ] **Step 3: 实现**——dataset option 文案与选中 effect（setTargetScopes(["scene"]) + 粒度 Checkbox disable）；历史表列按 evaluation_scope 分支渲染指标。

- [ ] **Step 4: 跑测试确认通过 + 全量前端门禁**

Run: `cd frontend && npx vitest run && npm run build`
Expected: 全部 PASS、tsc -b 零错误

- [ ] **Step 5: Commit**

```bash
git add frontend/src/pages/closed-eval/ClosedEval.tsx frontend/src/pages/closed-eval/ClosedEval.test.tsx
git commit -m "闭环页：数据集 scope 联动锁定粒度，历史列表按评测粒度展示指标"
```

---

### Task 12: 场景报告组件（Phase 4c）

**Files:**
- Create: `frontend/src/components/ClosedEvalSceneReport.tsx`
- Create: `frontend/src/components/ClosedEvalSceneTable.tsx`（诊断表 + 详情抽屉）
- Modify: `frontend/src/components/ClosedEvalReport.tsx`（按 `report.evaluation_scope === 'scene'` 分发渲染 `ClosedEvalSceneReport`）
- Modify: `frontend/src/api/eval.ts`（补 `SceneReport` 类型，schema 3 镜像：banner/warning/sample_accounting/grid/macro_movie/baselines/failed_movies/calibre/note）
- Test: `frontend/src/components/ClosedEvalSceneReport.test.tsx`（新建）；`frontend/src/components/ClosedEvalReport.test.tsx`（分发用例）

**Interfaces:**
- Consumes: Task 10 `SceneReport`/`listRunScenes`/`getRunSceneDetail`。
- Produces: spec §6.3-6.5 的场景报告视图（KPI 卡 ×4：P@2/R@2/nDCG@2/HitRate@2；顶部 θ 选择（0.5/0.8/1.0，默认 0.8）与 K 切换（1/2，默认 2）；样本核算卡（影片数/参与场景/有效/无产出/无效）；基线对照（系统/随机/先验）；场景宏平均 vs 影片宏平均；诊断表 + 详情抽屉）。

- [ ] **Step 1: 写失败测试**

1. `ClosedEvalSceneReport.test.tsx`：手造 schema 3 report 夹具 → 四个 KPI 值与 `grid` 中 (θ0.8, K2) 行对齐；样本核算数字上屏；随机/先验基线两行可见；诊断表渲染行并可按影片筛选。
2. 详情抽屉：点击行 → `getRunSceneDetail` 被调（mock fetcher）→ 抽屉渲染场景时间区间、Top 2 表（排名/标签/Sf/GT 分/命中）、漏检表（丢失环节列）。
3. `ClosedEvalReport.test.tsx`：evaluation_scope=="scene" 的 report → 渲染场景组件；缺省（老 run）→ 现有内容级渲染不变。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npx vitest run src/components/ClosedEvalSceneReport.test.tsx src/components/ClosedEvalReport.test.tsx`
Expected: FAIL

- [ ] **Step 3: 实现两组件 + 分发**（列定义按 spec §6.4/§6.5 两张表；样式沿用 ClosedEvalReport 的 antd 卡片/表格既有风格，不引入新依赖）

- [ ] **Step 4: 跑测试确认通过 + 全量门禁**

Run: `cd frontend && npx vitest run && npm run build`
Expected: 全部 PASS、tsc -b 零错误

- [ ] **Step 5: Commit**

```bash
git add frontend/src/components/ClosedEvalSceneReport.tsx frontend/src/components/ClosedEvalSceneTable.tsx frontend/src/components/ClosedEvalReport.tsx frontend/src/components/ClosedEvalReport.test.tsx frontend/src/components/ClosedEvalSceneReport.test.tsx frontend/src/api/eval.ts
git commit -m "前端场景报告：KPI/核算/基线/诊断表与详情抽屉，按 evaluation_scope 分发"
```

---

## 收尾验收（对应 spec §10）

1. 内容级既有 run 报告指标与改造前一致（Task 1 回归 + 既有测试）。
2. 场景级 run 每个计分样本可追溯到 (movieId, sceneId)（Task 5 label 契约）。
3. 每场景最多 2 条产出参与计分（Task 5 截断用例）。
4. 同标签跨场景不去重（Task 5）。
5. 非 GT 场景零产出（Task 4）。
6. 种子 GT 起跑全链路成功（Task 6 端到端 + Task 7 产物人工定稿后真跑）。
7. 前端从 run 摘要进场景报告并下钻单场景（Task 11/12）。
