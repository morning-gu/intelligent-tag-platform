"""closed 历史报告回填迁移（报告重设计 2026-12-01，一次性）。

口径（设计文档 docs/superpowers/specs/2026-12-01-closed-report-redesign-design.md §9/§10）：

- 遍历 eval_output_root 下各 run 目录：raw_results.json 存在且可解析 →
  按 raw 自举重算——tag 空间 = 各行 gt 键并集（与当前标签库解耦，库版本
  漂移不进重算口径；ndcg_verify 已零漂移验证该路径），经
  report.assemble_report + write_report **同一路径**重写三件套
  （report.json / report.md / metrics.csv——只重算 json 会造成新 json +
  陈旧 md/csv 的不一致对）；
- raw 缺失/损坏 → 跳过不动旧三件（「没数据」不重算，None≠0 的迁移侧）；
- trace 不补（采集只能发生在 run 当时——2026-11-26 漏斗设计红线：老
  run 的漏斗对消费方恒「暂无」）；
- 幂等：纯重算同输入同输出（bootstrap seed 固定），重复执行安全；
- 锚点断言（§10 golden anchors）：run-20261127-105959-4965 在场时核对
  N 系/分级数值（容差 1e-3）与「旧 θ 网格 P@10(θ0.2) 迁移前后不变」——
  错值 → stderr 报清单、该 run 不落盘、main 退出非 0；run 缺席 → 跳过
  断言（该环境无此 run，如测试环境/147.3 部署树的 run 名不同）。

用法（部署树根目录）：

    python scripts/migrate_closed_reports.py <eval_output_root>          # 全量
    python scripts/migrate_closed_reports.py <root> --run run-xxx       # 只迁一个
    python scripts/migrate_closed_reports.py <root> --dry-run           # 只算不写
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

# 独立运行兜底：脚本在 scripts/ 下不是包，按脚本位置定位 src（服务器
# 部署树/本地 worktree 都按相对位置解析；sys.path 前插优先于 venv 的
# editable 安装——迁移必须吃本树的 report 装配代码）
_REPO_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_REPO_SRC) not in sys.path:
    sys.path.insert(0, str(_REPO_SRC))

from tagplatform.services.eval.closed_ranking import (  # noqa: E402
    DEFAULT_KS,
    DEFAULT_THETAS,
)
from tagplatform.services.eval.report import (  # noqa: E402
    assemble_report,
    write_report,
)

# 锚点 run 与数值（设计 §10 + 2026-12-02 N 系口径统一：P=交集/K → 旧
# R固k 值、R=交集/实际窗大小 → 稠密下旧 R真值窗值；来自
# run-20261127-105959-4965 @154.212）
ANCHOR_RUN = "run-20261127-105959-4965"
ANCHOR_N_GRID = {  # (k, n) → {字段: 期望值}
    (10, 3): {"p": 0.6863, "r": 0.2288},
}
ANCHOR_NDCG_GRADED = {  # (lo, hi, k) → {字段: 期望值}
    (0.2, 0.8, 10): {"ndcg": 0.6596},
}
_ANCHOR_TOL = 1e-3


def _load_json(path: Path):
    """容错读 JSON：缺失/损坏 → None（迁移读侧一律不炸）。"""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _results_from_rows(rows: list[dict]) -> list:
    """raw 行 → duck-typed MovieResult（assemble_report 只用 ok/tt/title/
    produced/error 五键，SimpleNamespace 足够）。"""
    return [SimpleNamespace(
        tt=row.get("tt"), title=row.get("title"),
        ok=bool(row.get("ok")), error=row.get("error"),
        produced=row.get("produced") or []) for row in rows]


def _gt_from_rows(rows: list[dict]) -> dict:
    """raw 行自举 gt 表：{tt: gt 向量}（行内 "gt" 键，缺失 → 空表）。"""
    return {row.get("tt"): dict(row.get("gt") or {}) for row in rows}


def _universe_from_rows(rows: list[dict]) -> list[str]:
    """raw 行自举 tag 空间：各行 gt 键并集（排序——确定性）。"""
    space: set[str] = set()
    for row in rows:
        space |= set(row.get("gt") or {})
    return sorted(space)


def _old_grid_precision(report) -> float | None:
    """旧 report 的 grid (θ0.2, K10) precision（锚点对照「迁移前后不变」；
    旧报告无该格/新形态无此键 → None 跳过该对照）。"""
    if not isinstance(report, dict):
        return None
    grid = report.get("grid")
    if not isinstance(grid, list):
        return None
    cell = next((c for c in grid if isinstance(c, dict)
                 and c.get("theta") == 0.2 and c.get("k") == 10), None)
    value = cell.get("precision") if cell is not None else None
    return value if isinstance(value, (int, float)) else None


def check_anchors(report: dict, old_grid_precision: float | None) -> list[str]:
    """锚点核对（设计 §10）：返回错误清单（空 = 通过）。

    - n_grid (k, n) 三值 + ndcg.graded (lo,hi,k) 一值，容差 1e-3；
    - 旧 θ 网格 P@10(θ0.2) 迁移前后不变（重算不吃库漂移的结构保证）。
    """
    errors: list[str] = []
    n_grid = report.get("n_grid")
    for (k, n), fields in ANCHOR_N_GRID.items():
        cell = (next((c for c in n_grid
                      if isinstance(c, dict) and c.get("k") == k
                      and c.get("n") == n), None)
                if isinstance(n_grid, list) else None)
        if cell is None:
            errors.append(f"锚点缺格：n_grid (k={k}, n={n})")
            continue
        for key, want in fields.items():
            got = cell.get(key)
            if not isinstance(got, (int, float)) or abs(got - want) > _ANCHOR_TOL:
                errors.append(f"锚点偏离：n_grid({k},{n}).{key}={got!r} ≠ {want}")
    ndcg_section = report.get("ndcg")
    graded = (ndcg_section.get("graded")
              if isinstance(ndcg_section, dict) else None)
    for (lo, hi, k), fields in ANCHOR_NDCG_GRADED.items():
        point = (next((p for p in graded
                       if isinstance(p, dict) and p.get("lo") == lo
                       and p.get("hi") == hi and p.get("k") == k), None)
                 if isinstance(graded, list) else None)
        if point is None:
            errors.append(f"锚点缺行：ndcg.graded ({lo},{hi},{k})")
            continue
        for key, want in fields.items():
            got = point.get(key)
            if not isinstance(got, (int, float)) or abs(got - want) > _ANCHOR_TOL:
                errors.append(f"锚点偏离：ndcg.graded({lo},{hi},{k}).{key}"
                              f"={got!r} ≠ {want}")
    if old_grid_precision is not None:
        grid = report.get("grid")
        cell = (next((c for c in grid
                      if isinstance(c, dict) and c.get("theta") == 0.2
                      and c.get("k") == 10), None)
                if isinstance(grid, list) else None)
        got = cell.get("precision") if cell is not None else None
        if not isinstance(got, (int, float)) or abs(got - old_grid_precision) > _ANCHOR_TOL:
            errors.append(f"θ 网格 P@10(θ0.2) 迁移漂移：{got!r} ≠ 旧值 "
                          f"{old_grid_precision}")
    return errors


def migrate_run(run_dir: Path, *, dry_run: bool = False) -> tuple[str, list[str]]:
    """迁移单个 run → (status, errors)。

    status：migrated（已重写三件套）/ dry-run（只算不写）/
    skipped-raw-missing（raw 缺失，旧三件原样）/
    skipped-parse-error（raw 损坏/非 list/行级非 dict，旧三件原样）/
    anchor-failed（锚点断言失败，**不落盘**——防实现漂移写脏正典）。
    """
    rows = _load_json(run_dir / "raw_results.json")
    if rows is None:
        return ("skipped-raw-missing",
                [f"raw_results.json 缺失或不可读：{run_dir.name}"])
    if not isinstance(rows, list) or not all(
            isinstance(r, dict) for r in rows):
        return ("skipped-parse-error",
                [f"raw_results.json 形状残缺（非 list 或行级非 dict）："
                 f"{run_dir.name}"])

    old_report = _load_json(run_dir / "report.json")
    meta = _load_json(run_dir / "meta.json")
    report = assemble_report(
        _results_from_rows(rows), _gt_from_rows(rows),
        _universe_from_rows(rows), DEFAULT_THETAS, DEFAULT_KS,
        meta=meta if isinstance(meta, dict) else {})

    if run_dir.name == ANCHOR_RUN:
        errors = check_anchors(report, _old_grid_precision(old_report))
        if errors:
            return ("anchor-failed", errors)
    if dry_run:
        return ("dry-run", [])
    write_report(run_dir, report)
    return ("migrated", [])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="closed 历史报告回填迁移（schema v2；详见脚本 docstring）")
    parser.add_argument("root", help="eval_output_root（run 目录的父目录）")
    parser.add_argument("--run", default=None,
                        help="只迁移指定 run_id（缺省全量）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只算不写（打印各 run 的迁移状态）")
    args = parser.parse_args(argv)

    root = Path(args.root)
    if not root.is_dir():
        print(f"迁移根目录不存在或不是目录，无事可做：{root}")
        return 0
    run_dirs = sorted(d for d in root.iterdir()
                      if d.is_dir()
                      and (args.run is None or d.name == args.run))
    if not run_dirs:
        print(f"无 run 目录可迁移：{root}（--run={args.run!r}）")
        return 0

    failures = 0
    for run_dir in run_dirs:
        status, errors = migrate_run(run_dir, dry_run=args.dry_run)
        print(f"{run_dir.name}: {status}")
        for message in errors:
            print(f"  - {message}", file=sys.stderr)
        if status in ("anchor-failed", "skipped-parse-error"):
            failures += 1
    print(f"完成：{len(run_dirs)} 个 run（失败 {failures}）"
          + ("；dry-run 未写盘" if args.dry_run else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
