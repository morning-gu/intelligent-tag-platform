"""两个闭环评测 run 的逐片配对对比（只读，不写任何文件）。

用法（仓库根目录）：

    PYTHONPATH=src .venv/bin/python scripts/eval_closed_compare.py <run_a> <run_b> [--root <目录>] [--resamples N]

典型场景：整库直选对照臂（config.strategy=direct）对多腿打分管线 run 的
movie-by-movie 对照。同一批片子上跑两个 run 本来就是配对的，逐片取差做
配对 bootstrap 比比两个宏平均点估计灵敏得多（与 scripts/eval_ablation.py
同一判据，原语在 `eval/ablation.py` 的 `paired_bootstrap`）。

取数口径
========

- 只取两个 run 都成功（ok）的影片配对；每片的排序列表与相关度表按
  `assemble_report` 同款构造：产出行只留 `meta.tag_universe` 内的标签、
  防御性再排 (-sf, tag_id)，相关度取该行 gt 里落在同一范围的标签；
- 逐片指标 = `closed_ranking.per_movie_metrics`（键序见
  `PER_MOVIE_METRIC_KEYS`）；某指标在某 run 无定义（None）的影片不进该
  指标的配对——与网格把这类影片剔出格平均的口径一致，参与影片数逐
  指标单独报出；
- 差值方向固定为「第一个 run 减第二个 run」：正数 = 第一个 run 更好。

指纹纪律：gt（`dataset.gt_sha8`）或标签库（`library.xlsx_md5`）不一致
只打警告不中止——跨基准/跨标签库的对比数字是否采信由人判断。

安全设计：本脚本只读 run 目录，不连数据库、不调模型、不写盘。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tagplatform.services.eval.ablation import paired_bootstrap  # noqa: E402
from tagplatform.services.eval.closed_ranking import (  # noqa: E402
    PER_MOVIE_METRIC_KEYS,
    per_movie_metrics,
)


def _load_run(run_root: Path, run_id: str) -> tuple[dict, list[dict]]:
    """读一个 run 的 meta.json + raw_results.json（缺文件给可读的报错）。"""
    run_dir = run_root / run_id
    for name in ("meta.json", "raw_results.json"):
        if not (run_dir / name).is_file():
            raise SystemExit(f"run 目录不存在或缺 {name}：{run_dir}")
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    raw = json.loads((run_dir / "raw_results.json").read_text(encoding="utf-8"))
    return meta, raw


def _strategy(meta: dict) -> str:
    """meta.config.strategy → 展示值（老 run 无 config/strategy 留痕 → 未知）。"""
    config = meta.get("config")
    if isinstance(config, dict) and config.get("strategy"):
        return str(config["strategy"])
    return "未知"


def _movie_samples(meta: dict, raw: list[dict]
                   ) -> dict[str, tuple[tuple[str, ...], dict[str, float]]]:
    """ok 片 → `{tt: (排序列表, 相关度表)}`，构造方式与 assemble_report 一致。

    - 产出行只留 tag_universe 内的标签，防御性再排 (-sf, tag_id)
      （produced 本已排好，但本函数是公共入口，不信任输入序）；
    - 相关度 = 该行 gt 限同一 universe（交集外产出条目不计分）。
    """
    universe = set(meta.get("tag_universe") or [])
    samples: dict[str, tuple[tuple[str, ...], dict[str, float]]] = {}
    for row in raw:
        if not row.get("ok"):
            continue
        rows = [r for r in row.get("produced") or []
                if r.get("tag_id") in universe]
        rows.sort(key=lambda r: (-float(r.get("sf", 0.0)), r["tag_id"]))
        relevance = {tag: score for tag, score
                     in (row.get("gt") or {}).items() if tag in universe}
        samples[row["tt"]] = (tuple(r["tag_id"] for r in rows), relevance)
    return samples


def _fingerprint_warnings(meta_a: dict, meta_b: dict) -> list[str]:
    """gt / 标签库指纹不一致的警告清单（只警告不中止，见模块 docstring）。"""
    warnings: list[str] = []
    # tag_universe 缺失/为空 → _movie_samples 得到空宇宙，五项指标全部
    # 走「两侧都有值的影片为 0」——结果可读但恒为空，给一条可排障的警告
    for side, meta in (("A", meta_a), ("B", meta_b)):
        if not meta.get("tag_universe"):
            warnings.append(f"run {side} 的 meta 无 tag_universe 键，"
                            "排序列表将为空（该侧指标全部不可配对）")
    gt_a = (meta_a.get("dataset") or {}).get("gt_sha8")
    gt_b = (meta_b.get("dataset") or {}).get("gt_sha8")
    if gt_a != gt_b:
        warnings.append(f"gt 指纹不一致：A={gt_a or '未知'} / B={gt_b or '未知'}"
                        "（两 run 评的不是同一份基准）")
    lib_a = (meta_a.get("library") or {}).get("xlsx_md5")
    lib_b = (meta_b.get("library") or {}).get("xlsx_md5")
    if lib_a != lib_b:
        warnings.append(f"标签库指纹不一致：A={lib_a or '未知'} / "
                        f"B={lib_b or '未知'}（tag_universe 口径可能不同）")
    return warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="两个闭环评测 run 的逐片配对对比（只读）")
    parser.add_argument("run_a", help="第一个 run 的目录名（差值方向的被减数）")
    parser.add_argument("run_b", help="第二个 run 的目录名")
    parser.add_argument("--root", type=Path,
                        default=ROOT / "data/outputs/eval/closed",
                        help="run 目录的根（默认 data/outputs/eval/closed）")
    parser.add_argument("--resamples", type=int, default=5000,
                        help="配对 bootstrap 重采样次数（默认 5000）")
    args = parser.parse_args(argv)

    meta_a, raw_a = _load_run(args.root, args.run_a)
    meta_b, raw_b = _load_run(args.root, args.run_b)
    samples_a = _movie_samples(meta_a, raw_a)
    samples_b = _movie_samples(meta_b, raw_b)
    # 配对基准：两 run 都成功的影片（只成功一边的影片进不了配对）
    common = sorted(set(samples_a) & set(samples_b))
    if not common:
        print("两个 run 没有共同成功的影片，无法配对。")
        return 1

    print("== 闭环 run 逐片配对对比（差值方向固定：第一个 run − 第二个 run，"
          "正数 = 第一个 run 更好）")
    print(f"run A: {args.run_a}（策略 {_strategy(meta_a)} / 模型 "
          f"{meta_a.get('llm_model') or '未知'}）")
    print(f"run B: {args.run_b}（策略 {_strategy(meta_b)} / 模型 "
          f"{meta_b.get('llm_model') or '未知'}）")
    print(f"共同成功影片：{len(common)} 部")
    for warning in _fingerprint_warnings(meta_a, meta_b):
        print(f"⚠ {warning}")

    metrics_a = {tt: per_movie_metrics(*samples_a[tt]) for tt in common}
    metrics_b = {tt: per_movie_metrics(*samples_b[tt]) for tt in common}
    print()
    for key in PER_MOVIE_METRIC_KEYS:
        # 只在两侧都有值的影片上做差（None 是"算不出"，不是 0 分）
        pairs = [(metrics_a[tt][key], metrics_b[tt][key]) for tt in common
                 if metrics_a[tt][key] is not None
                 and metrics_b[tt][key] is not None]
        if not pairs:
            print(f"{key}: 两侧都有值的影片为 0，跳过")
            continue
        if len(pairs) < 2:
            # paired_bootstrap 对 n<2 硬返回 (0.0, 1.0, (0.0, 0.0))，
            # 打出来的差值会与两行均值表观矛盾——如实说明比硬套格式强
            print(f"{key}: 样本不足（n={len(pairs)}），跳过配对 bootstrap")
            continue
        left = [a for a, _ in pairs]
        right = [b for _, b in pairs]
        delta, p_value, (ci_low, ci_high) = paired_bootstrap(
            left, right, n_resamples=args.resamples)
        mean_a = sum(left) / len(left)
        mean_b = sum(right) / len(right)
        print(f"{key}: A={mean_a:.3f}  B={mean_b:.3f}  "
              f"差值(A−B)={delta:+.3f}  95%CI [{ci_low:+.3f}, {ci_high:+.3f}]  "
              f"p={p_value:.3f}  n={len(pairs)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
