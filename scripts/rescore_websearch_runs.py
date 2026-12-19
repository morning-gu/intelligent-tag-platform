"""用复核后的 GT 对已完成联网评测运行重打分（不重跑模型）。

用法：PYTHONPATH=src .venv/bin/python scripts/rescore_websearch_runs.py <run_id> ...
报告写入 data/outputs/eval/websearch/rescored/<run_id>.report.json。
"""

from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tagplatform.services.eval.dataset import load_websearch_gt  # noqa: E402
from tagplatform.services.eval.websearch_report import (  # noqa: E402
    assemble_websearch_report,
)
from tagplatform.services.eval.websearch_service import (  # noqa: E402
    WebSearchMovieResult,
)

GT_CSV = ROOT / "data/MovieTags/gt/websearch.csv"
OUT_DIR = ROOT / "data/outputs/eval/websearch/rescored"
AWARD_DIR = "获奖情况/荣誉"
MATERIAL_DIR = "素材来源"


def main(run_ids: list[str]) -> None:
    rows = list(csv.DictReader(GT_CSV.open(encoding="utf-8-sig")))
    gt_tags: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        gt_tags[row["movieId"]][row["dirName"]].append(row["tagName"])
    gt = {"directories": [AWARD_DIR, MATERIAL_DIR],
          "tags": {tt: dict(dirs) for tt, dirs in gt_tags.items()},
          "mismatched": []}

    # 校验：读取函数与正式评测同一入口
    loaded = load_websearch_gt(GT_CSV)
    assert loaded is not None
    assert sum(len(v) for m in loaded.values() for v in m.values()) == len(rows)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for run_id in run_ids:
        run_dir = ROOT / f"data/outputs/eval/websearch/{run_id}"
        meta = json.loads((run_dir / "meta.json").read_text())
        raw = json.loads((run_dir / "raw_results.json").read_text())
        results = [WebSearchMovieResult(
            tt=m["tt"], title=m["title"], ok=m["ok"], error=m["error"],
            elapsed_ms=m["elapsed_ms"], directories=m.get("directories") or [])
            for m in raw]
        old_report = json.loads((run_dir / "report.json").read_text())
        meta = {**meta, "status": old_report["status"],
                "total": old_report["sample_accounting"]["total"],
                "done": old_report["sample_accounting"]["ok"]}
        report = assemble_websearch_report(results, meta, gt=gt)
        out = OUT_DIR / f"{run_id}.report.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=1))
        s, dirs = report["summary"], report["directories"]
        print(f"== {run_id} ({meta['prompt']['flow']}/"
              f"{meta['prompt'].get('keyword_source', '-')})")
        print(f"   总体 P={s['precision']:.3f} R={s['recall']:.3f} F1={s['f1']:.3f}")
        for d in dirs:
            print(f"   {d['dir_name']}: P={d['precision']:.3f} "
                  f"R={d['recall']:.3f} F1={d['f1']:.3f} (n={d['n_movies']})")
        print(f"   漏斗: {report['funnel']}  命中合计 "
              f"{sum(len(e['hits']) for m in report['movies'] for e in m['directories'])}"
              f" / GT {sum(e.get('n_gt') or 0 for m in report['movies'] for e in m['directories'])}")
        print(f"   → {out}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
