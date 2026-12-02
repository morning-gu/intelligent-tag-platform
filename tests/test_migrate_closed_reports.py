"""scripts/migrate_closed_reports.py 的单测：历史报告回填迁移口径钉死。

覆盖（计划 Review Focus 5 + 设计 §9/§10）：

1. **三件套重写**：raw 在场 → report.json/md/csv 按新口径（schema 2 +
   n_grid/ndcg 节）经 assemble_report + write_report 同一路径重写落盘；
2. **幂等**：二跑三件套逐字节不变（bootstrap seed 固定 + 纯函数装配）；
3. **raw 缺失/损坏**→ 跳过不动旧三件（None≠0 的迁移侧：没数据不重算）；
4. **锚点断言**：ANCHOR_RUN 在场且数值偏离 §10 golden anchors →
   该 run 不落盘、main 退出非 0（真实 run 缺席 → 跳过断言）；
5. **dry-run**：只算不写。

夹具为手造 run 目录（meta + raw_results.json 行 + 旧形状 report.json），
raw 自举（tag 空间 = 各行 gt 键并集）。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "migrate_closed_reports.py"


def _load_script():
    """按路径导入脚本（scripts/ 下不是包，模式同 test_eval_dir_assignment）。"""
    spec = importlib.util.spec_from_file_location("migrate_closed_reports",
                                                  SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _raw_rows():
    """手造 raw_results.json 两行（含 gt 向量——迁移的输入自举源）。"""
    return [
        {"tt": "m1", "title": "片一", "ok": True, "error": None,
         "produced": [{"tag_id": "t1", "tag_name": "悬疑", "sf": 0.9,
                       "confidence": 0.5, "evidence_count": 1}],
         "gt": {"t1": 0.9, "t2": 0.5, "t3": 0.1}, "elapsed_ms": 10},
        {"tt": "m2", "title": "片二", "ok": True, "error": None,
         "produced": [{"tag_id": "t2", "tag_name": "动作", "sf": 0.8,
                       "confidence": 0.5, "evidence_count": 1}],
         "gt": {"t1": 0.2, "t2": 0.8, "t3": 0.6}, "elapsed_ms": 10},
    ]


def _write_run(root: Path, run_id: str, *, with_raw=True,
               raw_text: str | None = None):
    """手造一个终态 run 目录（meta + 可选 raw + 旧形状 report.json）。"""
    d = root / run_id
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({
        "run_id": run_id, "status": "succeeded", "done": 2, "total": 2,
        "failed": 0, "started_at": "2026-11-20T10:00:00+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")
    if with_raw:
        text = (raw_text if raw_text is not None
                else json.dumps(_raw_rows(), ensure_ascii=False))
        (d / "raw_results.json").write_text(text, encoding="utf-8")
    (d / "report.json").write_text(json.dumps({
        "grid": [{"theta": 0.2, "k": 10, "n_valid": 2,
                  "precision": 0.55, "recall": 0.65, "ndcg": 0.75}],
    }, ensure_ascii=False), encoding="utf-8")
    return d


def test_migration_rewrites_three_artifacts(tmp_path):
    mod = _load_script()
    d = _write_run(tmp_path, "run-a")
    status, errors = mod.migrate_run(d)
    assert status == "migrated" and errors == []
    report = json.loads((d / "report.json").read_text(encoding="utf-8"))
    assert report["schema"] == 2
    # raw 自举：tag 空间 = 各行 gt 键并集 {t1,t2,t3}；三节齐
    assert report["sample_accounting"]["ok"] == 2
    assert report["n_grid"] and report["ndcg"]["graded"]
    assert "N×K 网格" in (d / "report.md").read_text(encoding="utf-8")
    lines = (d / "metrics.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("section,theta,k,n_mult")


def test_migration_idempotent(tmp_path):
    mod = _load_script()
    d = _write_run(tmp_path, "run-a")
    mod.migrate_run(d)
    first = {name: (d / name).read_bytes()
             for name in ("report.json", "report.md", "metrics.csv")}
    status, _ = mod.migrate_run(d)
    assert status == "migrated"
    second = {name: (d / name).read_bytes()
              for name in ("report.json", "report.md", "metrics.csv")}
    assert first == second  # 纯重算同输入同输出（幂等，重复执行安全）


def test_migration_skips_raw_missing(tmp_path):
    mod = _load_script()
    d = _write_run(tmp_path, "run-b", with_raw=False)
    old_bytes = (d / "report.json").read_bytes()
    status, errors = mod.migrate_run(d)
    assert status == "skipped-raw-missing" and errors
    assert (d / "report.json").read_bytes() == old_bytes  # 旧三件原样
    assert not (d / "report.md").exists() and not (d / "metrics.csv").exists()


def test_migration_skips_raw_corrupt(tmp_path):
    mod = _load_script()
    # 合法 JSON 但非 list（形状残缺）→ parse-error；旧三件原样
    d = _write_run(tmp_path, "run-d", raw_text='{"not": "a list"}')
    old_bytes = (d / "report.json").read_bytes()
    status, errors = mod.migrate_run(d)
    assert status == "skipped-parse-error" and errors
    assert (d / "report.json").read_bytes() == old_bytes


def test_migration_anchor_assertion(tmp_path):
    """ANCHOR_RUN 在场但数值偏离 §10 锚点（手造小数据必然偏）→ 不落盘、
    main 退出非 0——防实现漂移的最后一道闸（真实环境才有真值）。"""
    mod = _load_script()
    d = _write_run(tmp_path, mod.ANCHOR_RUN)
    old_bytes = (d / "report.json").read_bytes()
    status, errors = mod.migrate_run(d)
    assert status == "anchor-failed" and errors
    assert any("n_grid" in e for e in errors)
    assert (d / "report.json").read_bytes() == old_bytes  # 锚点失败不落盘
    # main 对锚点失败退出非 0
    code = mod.main([str(tmp_path)])
    assert code != 0


def test_migration_dry_run_no_write(tmp_path):
    mod = _load_script()
    d = _write_run(tmp_path, "run-c")
    old_bytes = (d / "report.json").read_bytes()
    status, _ = mod.migrate_run(d, dry_run=True)
    assert status == "dry-run"
    assert (d / "report.json").read_bytes() == old_bytes
    assert not (d / "report.md").exists()
    # main --dry-run 退出 0 且不写
    code = mod.main([str(tmp_path), "--dry-run"])
    assert code == 0
    assert (d / "report.json").read_bytes() == old_bytes


def test_migration_run_filter_and_missing_dir(tmp_path, capsys):
    """--run 只迁指定 run；根目录缺失 → 不炸退出 0（打印说明）。"""
    mod = _load_script()
    _write_run(tmp_path, "run-a")
    other = _write_run(tmp_path, "run-b")
    code = mod.main([str(tmp_path), "--run", "run-a"])
    assert code == 0
    # run-b 未被点名 → 旧 report 原样（无 md）
    assert not (other / "report.md").exists()
    assert mod.main([str(tmp_path / "nonexistent")]) == 0
    assert "不存在" in capsys.readouterr().out
