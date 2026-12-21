"""场景级报告单测（scene-closed-eval Task 5）：样本构造 + θ×K 打分 + 落盘口径钉死。

夹具全部手构（MovieResult + produced 行带 target_type/target_id，仿
test_closed_eval `_movie`/`_prow` 手法——不起服务/DB/LLM）。钉死的口径：

1. **实例级计分**——同标签跨场景不去重（t1 在两场景各算各的）、每场景
   P@2 固定分母 2、超产只取前 2（SCENE_TOP_K 产品口径，用 k=3 诊断格
   观察截断：第 3 行若混入 ranked，P@3/R@3 会变大）；
2. **no_output 是测出来的 0 分**——GT 非空产出空的场景四值 0.0 进平均、
   进 valid 不进 invalid；
3. **invalid 单独报**——GT 标签全在 universe 外的场景不进任何平均；
4. **双宏平均**——grid 宏平均 = 场景直平均；macro_movie = 先片内均值再
   跨片均值（主格 θ=0.8、K=2），两者不等时各自手算公式值进断言；
5. **None≠0 在聚合层**——0/1 GT 下 θ=0.8 与 θ=1.0 格值相同；分级 GT
   （0.5/0.8）下 θ=1.0 无相关集 → 格值 None 且 n_valid=0（valid 核算是
   θ 无关的，格 None-ness 是 θ 相关的）；
6. **基线参照行**——随机 = random_precision_recall 解析期望宏平均（与
   ranked 无关，系统/先验/随机三处同值）；先验 = 场景 GT 全表标签均值
   降序（并列 tag_id 字典序）每场景取全局 Top 2，同管线计分；
7. **落盘三件套**——report.json schema 3 + evaluation_scope=scene、
   report.md 场景级标题 + 样本核算、metrics.csv 长表（section ∈
   {scene, prior}，random_baseline 仅 scene 行填解析随机值）；
8. **部分口径响亮**——cancelled → banner = BANNER_PARTIAL；失败率
   >10% → warning 非空；失败片场景进 failed_scenes 不进平均。

断言值全部手算（已用 ranking 原语逐场景验算）进断言。
"""

from __future__ import annotations

import json

import pytest

from tagplatform.services.eval.report import BANNER_PARTIAL
from tagplatform.services.eval.scene_report import (
    assemble_scene_report,
    render_scene_report_md,
    write_scene_report,
)
from tagplatform.services.eval.service import MovieResult


# ---------------------------------------------------------------- 夹具

def _movie(tt, produced, *, ok=True, error=None):
    """手构 MovieResult（报告组装单测不需要服务/DB/LLM）。"""
    return MovieResult(tt=tt, title=f"title-{tt}", ok=ok, error=error,
                       produced=produced, elapsed_ms=1)


def _prow(tag_id, sf, scene_id):
    """场景 produced 行（Phase 3 八键中场景计分消费的键；target_type/
    target_id 必带——场景样本按 (target_type, target_id) 过滤）。"""
    return {"tag_id": tag_id, "tag_name": f"名-{tag_id}", "sf": sf,
            "confidence": 0.5, "evidence_count": 1,
            "target_type": "scene", "target_id": scene_id}


def _meta(**extra):
    base = {"status": "succeeded", "done": 1, "total": 1, "failed": 0}
    base.update(extra)
    return base


def _cell(report, theta, k):
    """取（θ, k）格（网格循环 θ 在外 k 在内）。"""
    return next(g for g in report["grid"]
                if g["theta"] == theta and g["k"] == k)


# ------------------------------------------------ 1 截断与跨场景不去重

def test_scene_top2_truncation_and_cross_scene_no_dedup():
    # t1 在 scene_001/scene_002 各有产出（sf 0.9/0.8）——两场景样本各自
    # 计分，不因同标签去重或串场；scene_002 造 3 行产出入样，只取前 2。
    gt = {"tt0000001": {"scene_001": {"t1": 1.0},
                        "scene_002": {"t1": 1.0, "t3": 1.0}}}
    rows = [_prow("t1", 0.9, "scene_001"),
            _prow("t1", 0.8, "scene_002"),
            _prow("t2", 0.7, "scene_002"),
            _prow("t3", 0.6, "scene_002")]  # 第 3 行（按 sf 排在末位）
    report = assemble_scene_report([_movie("tt0000001", rows)], gt,
                                   ["t1", "t2", "t3"], thetas=(1.0,),
                                   ks=(2, 3), meta=_meta())
    # k=2：scene_001 单行 P@2 = 1/2；scene_002 top2 = (t1, t2) 只有 t1
    # 相关 → P@2 = 1/2（若跨场景串行/去重，分子或分母会变）——固定分母 2
    c2 = _cell(report, 1.0, 2)
    assert c2["n_valid"] == 2
    assert c2["precision"] == pytest.approx(0.5)
    # R@2 = (1/1 + 1/2) / 2（scene_002 相关集 {t1, t3} 只命中 t1）
    assert c2["recall"] == pytest.approx(0.75)
    # k=3 观察截断：第 3 行 t3@0.6 被截掉——若混入 ranked，
    # P@3 会是 2/3、R@3 会是 1.0
    c3 = _cell(report, 1.0, 3)
    assert c3["precision"] == pytest.approx(1 / 3)   # (1/3 + 1/3) / 2
    assert c3["recall"] == pytest.approx(0.75)       # (1/1 + 1/2) / 2


# ------------------------------------------------ 2 no_output 记 0 分

def test_scene_no_output_scores_zero():
    # scene_002 有 GT 相关标签但零产出：四值按 0 计入平均（不进 invalid）
    gt = {"tt0000001": {"scene_001": {"t1": 1.0},
                        "scene_002": {"t1": 1.0}}}
    report = assemble_scene_report(
        [_movie("tt0000001", [_prow("t1", 0.9, "scene_001")])], gt, ["t1"],
        thetas=(1.0,), ks=(2,), meta=_meta())
    c = _cell(report, 1.0, 2)
    assert c["n_valid"] == 2
    # (1/2 + 0/2)/2、(1.0 + 0.0)/2
    assert c["precision"] == pytest.approx(0.25)
    assert c["recall"] == pytest.approx(0.5)
    assert c["ndcg"] == pytest.approx(0.5)
    assert c["hit_rate"] == pytest.approx(0.5)
    assert report["sample_accounting"]["scenes"] == {
        "total": 2, "valid": 2, "invalid": 0, "no_output": 1,
        "failed_scenes": 0}


# ------------------------------------------------ 3 invalid 剔出平均

def test_scene_invalid_excluded():
    # scene_001 的 GT 标签 t9 全在 universe 外：不进平均（t1 产出行也救
    # 不回——invalid 看的是 GT∩universe，不是产出）
    gt = {"tt0000001": {"scene_001": {"t9": 1.0}, "scene_002": {"t1": 1.0}}}
    report = assemble_scene_report(
        [_movie("tt0000001", [_prow("t1", 0.9, "scene_001"),
                              _prow("t1", 0.9, "scene_002")])],
        gt, ["t1", "t2"], thetas=(1.0,), ks=(2,), meta=_meta())
    c = _cell(report, 1.0, 2)
    assert c["n_valid"] == 1
    assert c["precision"] == pytest.approx(0.5)   # 只有 scene_002：1/2
    assert c["recall"] == pytest.approx(1.0)
    assert report["sample_accounting"]["scenes"] == {
        "total": 2, "valid": 1, "invalid": 1, "no_output": 0,
        "failed_scenes": 0}


# ------------------------------------------------ 4 双宏平均对照

def test_scene_macro_and_macro_movie():
    # 两片场景数不均（3+1）：grid 宏平均 = 场景直平均；macro_movie =
    # 先片内均值再跨片均值——R/nDCG/HitRate 两口径不等，各自公式值进断言
    gt = {"tt0000001": {"scene_001": {"t1": 1.0, "t2": 1.0},
                        "scene_002": {"t1": 1.0},
                        "scene_003": {"t3": 1.0}},
          "tt0000002": {"scene_004": {"t1": 1.0}}}
    results = [
        _movie("tt0000001", [_prow("t1", 0.9, "scene_001"),
                             _prow("t2", 0.8, "scene_001"),
                             _prow("t1", 0.9, "scene_002"),
                             _prow("t4", 0.9, "scene_003")]),
        _movie("tt0000002", [_prow("t1", 0.9, "scene_004")]),
    ]
    report = assemble_scene_report(results, gt, ["t1", "t2", "t3", "t4"],
                                   meta=_meta(done=2, total=2))
    # 场景直平均（手算）：P (1 + .5 + 0 + .5)/4、R (1 + 1 + 0 + 1)/4
    c = _cell(report, 0.8, 2)
    assert c["precision"] == pytest.approx(0.5)
    assert c["recall"] == pytest.approx(0.75)
    assert c["ndcg"] == pytest.approx(0.75)
    assert c["hit_rate"] == pytest.approx(0.75)
    # 片内均值→跨片均值（手算）：A 片 P = (1 + .5 + 0)/3 = 0.5、
    # R = nDCG = HR = 2/3；B 片 P = .5、R = nDCG = HR = 1.0 → P = 0.5、
    # R = nDCG = HR = 5/6（P 恰同值、R 与直平均 0.75 不等）
    mm = report["macro_movie"]
    assert mm["precision"] == pytest.approx(0.5)
    assert mm["recall"] == pytest.approx(5 / 6)
    assert mm["ndcg"] == pytest.approx(5 / 6)
    assert mm["hit_rate"] == pytest.approx(5 / 6)
    assert mm["recall"] != c["recall"]


# ------------------------------------------------ 5 θ=1.0：二值 vs 分级

def test_scene_theta_1_graded_vs_binary():
    # 0/1 GT：θ=0.8 与 θ=1.0 的相关集相同 → 两行格值逐键相同
    binary_gt = {"tt0000001": {"scene_001": {"t1": 1.0},
                               "scene_002": {"t1": 1.0, "t2": 0.0}}}
    report = assemble_scene_report(
        [_movie("tt0000001", [_prow("t1", 0.9, "scene_001"),
                              _prow("t1", 0.8, "scene_002"),
                              _prow("t2", 0.7, "scene_002")])],
        binary_gt, ["t1", "t2"], thetas=(0.8, 1.0), ks=(2,), meta=_meta())
    lo = _cell(report, 0.8, 2)
    hi = _cell(report, 1.0, 2)
    for key in ("precision", "recall", "ndcg", "hit_rate", "n_valid"):
        assert lo[key] == hi[key]
    assert lo["n_valid"] == 2 and lo["precision"] == pytest.approx(0.5)

    # 分级 GT（0.5/0.8）：θ=1.0 无相关集 → 格值 None 且 n_valid=0（对照
    # θ=0.5 行有值——None≠0）；valid 核算是 θ 无关的（交集非空即有效）
    graded_gt = {"tt0000001": {"scene_001": {"t1": 0.8},
                               "scene_002": {"t2": 0.5}}}
    report = assemble_scene_report(
        [_movie("tt0000001", [_prow("t1", 0.9, "scene_001"),
                              _prow("t2", 0.9, "scene_002")])],
        graded_gt, ["t1", "t2"], thetas=(0.5, 1.0), ks=(2,), meta=_meta())
    none_cell = _cell(report, 1.0, 2)
    assert none_cell["n_valid"] == 0
    for key in ("precision", "recall", "ndcg", "hit_rate", "precision_ci",
                "recall_ci", "ndcg_ci", "hit_rate_ci", "precision_random",
                "recall_random"):
        assert none_cell[key] is None
    valued = _cell(report, 0.5, 2)
    assert valued["n_valid"] == 2
    assert valued["precision"] == pytest.approx(0.5)
    assert valued["recall"] == pytest.approx(1.0)
    assert report["sample_accounting"]["scenes"]["valid"] == 2


# ------------------------------------------------ 6 随机/先验基线

def test_scene_baselines_present():
    gt = {"tt0000001": {"scene_001": {"t1": 1.0, "t2": 1.0},
                        "scene_002": {"t1": 1.0, "t2": 0.5, "t3": 1.0}},
          "tt0000002": {"scene_004": {"t1": 1.0}}}
    results = [
        _movie("tt0000001", [_prow("t1", 0.9, "scene_001"),
                             _prow("t2", 0.8, "scene_001"),
                             _prow("t1", 0.9, "scene_002"),
                             _prow("t3", 0.8, "scene_002")]),
        _movie("tt0000002", [_prow("t1", 0.9, "scene_004")]),
    ]
    report = assemble_scene_report(results, gt, ["t1", "t2", "t3"],
                                   thetas=(0.8,), ks=(2,),
                                   random_pool_size=53,
                                   meta=_meta(done=2, total=2))
    grid_pairs = {(g["theta"], g["k"]) for g in report["grid"]}
    assert grid_pairs == {(0.8, 2)}
    random_rows = report["baselines"]["random"]
    prior_rows = report["baselines"]["prior"]
    assert {(r["theta"], r["k"]) for r in random_rows} == grid_pairs
    assert {(r["theta"], r["k"]) for r in prior_rows} == grid_pairs
    # 系统格（手算）：scene_001 (t1,t2) P=R=1.0；scene_002 (t1,t3)
    # P=R=1.0；scene_004 P=0.5、R=1.0 → P = 5/6、R = 1.0
    cell = _cell(report, 0.8, 2)
    assert cell["n_valid"] == 3
    assert cell["precision"] == pytest.approx(5 / 6)
    assert cell["recall"] == pytest.approx(1.0)
    # 随机行 = random_precision_recall(n=随机抽样池, r=#≥θ, k) 宏平均
    # （拍板 2026-12-21：池 = 库场景标签全集，示例 run 实测 0/1 只写相关行
    # GT 下旧口径 n=|relevance|=r 使 E[P]=1.0 退化）。显式池 53 手算：
    # 三场景 (r=2)→(2/53, 2/53)、(r=2)→(2/53, 2/53)、(r=1)→(1/53, 2/53)
    rnd = random_rows[0]
    assert rnd["n_valid"] == 3
    assert rnd["precision"] == pytest.approx((2 / 53 + 2 / 53 + 1 / 53) / 3)
    assert rnd["recall"] == pytest.approx(2 / 53)
    assert rnd["ndcg"] is None and rnd["hit_rate"] is None
    # 缺省（不传 random_pool_size）→ 回落 |tag_universe|：池 3 手算
    # (r=2)→(2/3, 2/3)、(r=2)→(2/3, 2/3)、(r=1)→(1/3, 2/3) → P=R=5/9
    fallback = assemble_scene_report(results, gt, ["t1", "t2", "t3"],
                                     thetas=(0.8,), ks=(2,),
                                     meta=_meta(done=2, total=2))
    frnd = fallback["baselines"]["random"][0]
    assert frnd["precision"] == pytest.approx(5 / 9)
    # E[R]=min(k,池)/池 与 r 无关：池 3 ≥ k 2 → 每场景 2/3，宏平均 2/3
    assert frnd["recall"] == pytest.approx(2 / 3)
    # 先验序 = 场景 GT 全表均值降序：t1 = t3 = 1.0（并列字典序 t1<t3）、
    # t2 = 0.75（出现两次仍垫底）→ 每场景 ranked = (t1, t3)。手算：
    # P = (0.5 + 1.0 + 0.5)/3、R = (0.5 + 1.0 + 1.0)/3
    pr = prior_rows[0]
    assert pr["precision"] == pytest.approx(2 / 3)
    assert pr["recall"] == pytest.approx(5 / 6)
    # nDCG 手算：scene_001 DCG=1/理想(1+1/log2(3))、scene_002/004 = 1
    assert pr["ndcg"] == pytest.approx(0.8710490642551528)
    assert pr["hit_rate"] == pytest.approx(1.0)
    # 随机基线与 ranked 无关：系统格、先验格、随机行三处同值
    assert cell["precision_random"] == pytest.approx(rnd["precision"])
    assert pr["precision_random"] == pytest.approx(rnd["precision"])


# ------------------------------------------------ 7 落盘三件套

def test_scene_md_and_csv_written(tmp_path):
    gt = {"tt0000001": {"scene_001": {"t1": 1.0},
                        "scene_002": {"t1": 1.0, "t2": 1.0}}}
    results = [_movie("tt0000001", [_prow("t1", 0.9, "scene_001"),
                                    _prow("t1", 0.8, "scene_002"),
                                    _prow("t2", 0.7, "scene_002")])]
    meta = {"status": "succeeded", "done": 1, "total": 1, "failed": 0,
            "llm_model": "mock-1", "embedding_model": "mock",
            "prompt": {"mode": "closed", "version": 7},
            "library": {"version": 7, "n_dirs": 1, "n_tags": 4},
            "dataset": {"id": "scene-seed", "gt_sha8": "abcd1234"}}
    report = assemble_scene_report(results, gt, ["t1", "t2"],
                                   thetas=(0.8,), ks=(2,), meta=meta)
    assert report["calibre"]["llm_model"] == "mock-1"
    assert report["calibre"]["dataset_id"] == "scene-seed"
    run_dir = tmp_path / "run-x"
    run_dir.mkdir()
    write_scene_report(run_dir, report)
    loaded = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    assert loaded["schema"] == 3
    assert loaded["evaluation_scope"] == "scene"
    assert isinstance(loaded["grid"][0]["precision_ci"], list)
    md = (run_dir / "report.md").read_text(encoding="utf-8")
    assert md == render_scene_report_md(report)
    assert "场景级闭环评测报告" in md and "样本核算" in md
    lines = (run_dir / "metrics.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == ("section,theta,k,metric,macro,ci_low,ci_high,"
                        "random_baseline")
    rows = [line.split(",") for line in lines[1:]]
    # 1 格 × 4 指标 × (scene + prior) = 8 行
    assert len(rows) == 8
    assert {r[0] for r in rows} == {"scene", "prior"}
    scene_rows = [r for r in rows if r[0] == "scene"]
    prior_rows = [r for r in rows if r[0] == "prior"]
    assert {r[3] for r in scene_rows} == {"precision", "recall", "ndcg",
                                          "hit_rate"}
    # random_baseline 仅 scene 行填解析随机值（P/R 有解析式，nDCG/HitRate 无）
    by_metric = {r[3]: r[7] for r in scene_rows}
    assert by_metric["precision"] and by_metric["recall"]
    assert by_metric["ndcg"] == "" and by_metric["hit_rate"] == ""
    assert all(r[7] == "" for r in prior_rows)


# ------------------------------------------------ 8 部分口径响亮

def test_scene_banner_partial():
    # cancelled → banner 文案 = BANNER_PARTIAL（全量口径不可横比）
    report = assemble_scene_report(
        [_movie("tt0000001", [_prow("t1", 0.9, "scene_001")])],
        {"tt0000001": {"scene_001": {"t1": 1.0}}}, ["t1"], thetas=(1.0,),
        ks=(2,), meta=_meta(status="cancelled", done=1, total=2))
    assert report["banner"] == BANNER_PARTIAL
    assert report["warning"] is None

    # 失败率 2/10 > 10% → warning 非空；失败片场景进 failed_scenes
    # 不进平均（n_valid=8），核算恒等式 valid+invalid+failed_scenes=total
    gt10 = {f"m{i}": {"scene_001": {"t1": 1.0}} for i in range(10)}
    results = ([_movie(f"m{i}", [_prow("t1", 0.9, "scene_001")])
                for i in range(8)]
               + [_movie("m8", [], ok=False, error="RuntimeError: 注入甲"),
                  _movie("m9", [], ok=False, error="RuntimeError: 注入乙")])
    report = assemble_scene_report(results, gt10, ["t1"], thetas=(1.0,),
                                   ks=(2,), meta=_meta(done=10, total=10,
                                                       failed=2))
    assert report["banner"] is None
    assert report["warning"] is not None
    assert report["failed_movies"] == [
        {"tt": "m8", "error": "RuntimeError: 注入甲"},
        {"tt": "m9", "error": "RuntimeError: 注入乙"}]
    acc = report["sample_accounting"]
    assert acc["movies"] == {"total": 10, "ok": 8, "failed": 2}
    scenes = acc["scenes"]
    assert scenes == {"total": 10, "valid": 8, "invalid": 0, "no_output": 0,
                      "failed_scenes": 2}
    assert (scenes["valid"] + scenes["invalid"]
            + scenes["failed_scenes"]) == scenes["total"]
    assert report["grid"][0]["n_valid"] == 8
