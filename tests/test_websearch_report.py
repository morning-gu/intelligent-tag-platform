"""联网评测报告单测（Task 9）：按目录指标与过滤漏斗的口径钉死。

口径：
- 名称比对沿用 `_normalize_name`（NFKC + 去全部空白 + 去尾缀「奖」）；
- 单片 × 单目录沿用 `_prf` 的 None≠0 纪律（该组合 GT 为空 → 不进分母，
  不是 0 分）；
- 目录级与列表级（summary）= 有效组合指标的算术平均，F1 先按单片算
  再平均（不是由平均 P/R 推回）；
- 漏斗：kept = 全部产出标签数、raw = kept + 被过滤条数、tag_valid =
  kept + 过滤原因不等于 CAUSE_CITATION 的条数；目录条目都没有
  tool_rounds 键（固定调用行）→ funnel None。

真值形态（Task 7）：`{"directories": [dirName, …], "tags":
{movieId: {dirName: [tagName, …]}}, "mismatched": [{"dir_name", "tag_name"}]}`
——即运行器起跑时写入的 meta["gt"] 快照。
"""

from __future__ import annotations

import pytest

from tagplatform.services.eval.websearch_report import (
    assemble_websearch_report,
    render_websearch_report_md,
)
from tagplatform.services.eval.websearch_service import WebSearchMovieResult

GT = {"directories": ["获奖情况/荣誉", "素材来源"],
      "tags": {"tt1": {"获奖情况/荣誉": ["第33届金鸡奖最佳影片"], "素材来源": ["小说改编"]},
               "tt2": {"获奖情况/荣誉": ["第44届奥斯卡最佳影片"], "素材来源": ["原创剧本"]}},
      "mismatched": []}


def _tag(item):
    """标签行：名称字符串或 (名称, tag_type) 二元组（报告比对只读名称）。"""
    name, tag_type = item if isinstance(item, tuple) else (item, None)
    generalized = tag_type == "val_generalized"
    return {"tag_id": None if generalized else f"t-{name}",
            "tag_name": name, "tag_type": tag_type,
            "origin": "generated" if generalized else "catalog",
            "reason": None, "evidence": []}


def _dir_entry(dir_name, tags, dropped=(), *, flow="multi_turn"):
    """目录条目（多轮调用形态；flow="fixed" 不带 tool_rounds/elapsed_ms）。"""
    item = {"dir_id": f"dir-{dir_name}", "dir_name": dir_name,
            "queries": [], "hit_count": 0, "note": "",
            "tags": [_tag(tag) for tag in tags],
            "dropped": list(dropped)}
    if flow == "multi_turn":
        item["tool_rounds"] = []
        item["elapsed_ms"] = 5
    return item


def _row(tt, ok=True, error=None, flow="multi_turn", **dirs):
    """构造单片结果行：dirs = {目录名: (产出标签清单, 被过滤行清单)}。

    标签项为名称字符串或 (名称, tag_type) 二元组；ok=False 的失败行
    directories 置空（运行器同口径：半截产出不可信）。
    """
    directories = ([] if not ok else
                   [_dir_entry(name, tags, dropped, flow=flow)
                    for name, (tags, dropped) in dirs.items()])
    return WebSearchMovieResult(tt=tt, title=tt, ok=ok, error=error,
                                elapsed_ms=1, directories=directories)


def test_directory_metrics_are_macro_averages():
    # tt1 奖项命中 1/1、来源命中 1/1；tt2 奖项产出 2 条命中 1 条、来源产出为空
    report = assemble_websearch_report(
        [_row("tt1", **{"获奖情况/荣誉": (["第33届金鸡奖最佳影片"], []),
                        "素材来源": (["小说改编"], [])}),
         _row("tt2", **{"获奖情况/荣誉": (["第44届奥斯卡最佳影片", "多出的奖"], []),
                        "素材来源": ([], [])})],
        {"status": "succeeded", "done": 2, "total": 2}, gt=GT)
    award = next(d for d in report["directories"] if d["dir_name"] == "获奖情况/荣誉")
    # F1 先按单片算（tt1 = 1.0，tt2 = 2×0.5×1÷1.5），目录级再取平均
    assert (award["n_movies"], award["precision"], award["recall"]) == (2, 0.75, 1.0)
    assert award["f1"] == pytest.approx((1.0 + 2 * 0.5 / 1.5) / 2)
    source = next(d for d in report["directories"] if d["dir_name"] == "素材来源")
    # tt2 产出为空：精确率与 F1 为空，只有 tt1 进平均
    assert (source["precision"], source["recall"], source["f1"]) == (1.0, 0.5, 1.0)
    assert report["summary"]["recall"] == pytest.approx(0.75)   # 列表级 = 四个组合的平均


def test_movie_with_empty_gt_is_excluded_and_empty_output_scores_zero_recall():
    report = assemble_websearch_report(
        [_row("tt1", **{"获奖情况/荣誉": (["不在真值里的奖"], []), "素材来源": (["小说改编"], [])})],
        {"status": "succeeded", "done": 1, "total": 1},
        gt={"directories": ["获奖情况/荣誉", "素材来源"], "tags": {"tt1": {"素材来源": ["小说改编"]}},
            "mismatched": []})
    award = next(d for d in report["directories"] if d["dir_name"] == "获奖情况/荣誉")
    assert (award["n_movies"], award["precision"], award["recall"]) == (0, None, None)


def test_failed_movie_and_dropped_tags_do_not_count():
    dropped = [{"tag_id": "g1", "tag_name": "被过滤的奖", "reason": "无引用", "cause": "未引用有效资料"}]
    report = assemble_websearch_report(
        [_row("tt1", ok=False, error="RuntimeError: x"),
         _row("tt2", **{"获奖情况/荣誉": ([], dropped)})],
        {"status": "succeeded", "done": 2, "total": 2}, gt=GT)
    assert report["funnel"] == {"raw": 1, "tag_valid": 0, "kept": 0}
    assert report["dropped"] == [{"tt": "tt2", "dir_name": "获奖情况/荣誉", **dropped[0]}]
    award = next(d for d in report["directories"] if d["dir_name"] == "获奖情况/荣誉")
    assert award["n_movies"] == 1 and award["recall"] == 0.0


def test_funnel_is_none_for_fixed_rows():
    """目录条目没有 tool_rounds 键（固定调用行）→ funnel None（漏斗是
    多轮调用口径）。"""
    report = assemble_websearch_report(
        [_row("tt1", flow="fixed",
              **{"获奖情况/荣誉": (["第33届金鸡奖最佳影片"], [])})],
        {"status": "succeeded", "done": 1, "total": 1}, gt=GT)
    assert report["funnel"] is None
    assert report["dropped"] == []
    award = next(d for d in report["directories"] if d["dir_name"] == "获奖情况/荣誉")
    assert (award["n_movies"], award["precision"]) == (1, 1.0)  # 指标照算


def test_funnel_counts_non_citation_drops_as_tag_valid():
    """漏斗 tag_valid 只排除引用过滤（cause=CAUSE_CITATION）——格式/重名等
    过滤是管线缺陷，与保留标签同侧计入 tag_valid。"""
    dropped = [{"tag_id": "g1", "tag_name": "格式坏的奖", "reason": "解析失败",
                "cause": "格式错误"},
               {"tag_id": "g2", "tag_name": "没引用的奖", "reason": "无引用",
                "cause": "未引用有效资料"}]
    report = assemble_websearch_report(
        [_row("tt1", **{"获奖情况/荣誉": (["第33届金鸡奖最佳影片"], dropped)})],
        {"status": "succeeded", "done": 1, "total": 1}, gt=GT)
    # kept=1；被过滤 2 条（1 条非引用原因）；raw = 1+2
    assert report["funnel"] == {"raw": 3, "tag_valid": 2, "kept": 1}
    assert [row["tag_name"] for row in report["dropped"]] == ["格式坏的奖", "没引用的奖"]


def test_normalize_name_matches_award_suffix():
    """产出带尾缀「奖」与真值不带——归一化后算同一条（命中而非漏检+多检）。"""
    report = assemble_websearch_report(
        [_row("tt1", **{"获奖情况/荣誉": (["第33届金鸡奖最佳影片奖"], [])})],
        {"status": "succeeded", "done": 1, "total": 1}, gt=GT)
    award = next(d for d in report["directories"] if d["dir_name"] == "获奖情况/荣誉")
    assert (award["precision"], award["recall"], award["f1"]) == (1.0, 1.0, 1.0)
    entry = report["movies"][0]["directories"][0]
    assert (entry["n_gt"], entry["n_produced"]) == (1, 1)
    assert entry["hits"] == ["第33届金鸡奖最佳影片"]  # 命中取真值原名
    assert entry["missed"] == [] and entry["false_positives"] == []


def test_multi_name_gt_row_hits_any_alias():
    """`|` 多名称真值（2026-12-18 用户口径）：一行多个可接受写法，命中
    任一别名整行算对；漏检/命中显示原始 `a|b` 串；召回分母按真值条目数
    （不因别名数膨胀）；未命中的写法不算产出多检。"""
    gt = {"directories": ["获奖情况/荣誉"], "mismatched": [],
          "tags": {"tt1": {"获奖情况/荣誉": [
              "第46届戛纳国际电影节最佳女演员奖|第46届戛纳国际电影节最佳女主角奖"]}}}
    # 产出命中其中一个别名 → 整行命中；另一别名不算多检
    report = assemble_websearch_report(
        [_row("tt1", **{"获奖情况/荣誉": (["第46届戛纳国际电影节最佳女演员"], [])})],
        {"status": "succeeded", "done": 1, "total": 1}, gt=gt)
    entry = report["movies"][0]["directories"][0]
    assert (entry["n_gt"], entry["n_produced"]) == (1, 1)
    assert entry["hits"] == ["第46届戛纳国际电影节最佳女演员奖|第46届戛纳国际电影节最佳女主角奖"]
    assert entry["missed"] == [] and entry["false_positives"] == []
    assert (entry["precision"], entry["recall"], entry["f1"]) == (1.0, 1.0, 1.0)

    # 两个别名都没命中 → 一条漏检（显示 a|b 原串），召回 0
    report = assemble_websearch_report(
        [_row("tt1", **{"获奖情况/荣誉": (["第46届戛纳国际电影节评审团大奖"], [])})],
        {"status": "succeeded", "done": 1, "total": 1}, gt=gt)
    entry = report["movies"][0]["directories"][0]
    assert entry["hits"] == []
    assert entry["missed"] == ["第46届戛纳国际电影节最佳女演员奖|第46届戛纳国际电影节最佳女主角奖"]
    assert entry["false_positives"] == ["第46届戛纳国际电影节评审团大奖"]
    assert (entry["precision"], entry["recall"]) == (0.0, 0.0)


def test_award_alias_via_gt_multi_name_row():
    """别名在 GT 文件的多名称行里（2026-12-18 用户拍板：别名加 GT 不加
    代码）——「…最佳配乐|…最佳原创配乐」行命中产出「…最佳原创配乐」；
    男/女演员变体同样按 GT 行别名接受。"""
    gt = {"directories": ["获奖情况/荣誉"], "mismatched": [],
          "tags": {"tt1": {"获奖情况/荣誉": [
              "第48届奥斯卡金像奖最佳配乐|第48届奥斯卡金像奖最佳原创配乐",
              "第30届金球奖最佳男主角|第30届金球奖最佳男演员",
              "第46届戛纳国际电影节最佳女演员奖"]}}}
    report = assemble_websearch_report(
        [_row("tt1", **{"获奖情况/荣誉": ([
            "第48届奥斯卡金像奖最佳原创配乐",   # 命中别名
            "第30届金球奖最佳男演员",           # 命中别名
            "第46届戛纳国际电影节最佳女主角奖",  # 戛纳行无此别名 → 多检
        ], [])})],
        {"status": "succeeded", "done": 1, "total": 1}, gt=gt)
    entry = report["movies"][0]["directories"][0]
    assert (entry["n_gt"], entry["n_produced"]) == (3, 3)
    assert sorted(entry["hits"]) == [
        "第30届金球奖最佳男主角|第30届金球奖最佳男演员",
        "第48届奥斯卡金像奖最佳配乐|第48届奥斯卡金像奖最佳原创配乐"]
    assert entry["missed"] == ["第46届戛纳国际电影节最佳女演员奖"]
    assert entry["false_positives"] == ["第46届戛纳国际电影节最佳女主角奖"]


def test_mismatched_gt_tags_passthrough():
    """meta["gt"]["mismatched"]（起跑时记录的不一致名称）透出为
    mismatched_gt_tags；无 gt → 空表。"""
    gt = {**GT, "mismatched": [{"dir_name": "素材来源", "tag_name": "不存在的名称"}]}
    report = assemble_websearch_report(
        [_row("tt1", **{"素材来源": (["小说改编"], [])})],
        {"status": "succeeded", "done": 1, "total": 1}, gt=gt)
    assert report["mismatched_gt_tags"] == [{"dir_name": "素材来源",
                                             "tag_name": "不存在的名称"}]
    no_gt = assemble_websearch_report(
        [_row("tt1", **{"素材来源": (["小说改编"], [])})],
        {"status": "succeeded", "done": 1, "total": 1})
    assert no_gt["mismatched_gt_tags"] == []
    assert no_gt["funnel"] == {"raw": 1, "tag_valid": 1, "kept": 1}


def test_calibre_records_strategy_and_tools():
    """calibre 记 strategy/tools（meta["prompt"] 口径留痕）；策略与工具
    标识 join 串（「bocha、douban」），md 口径段输出策略/工具两行。"""
    report = assemble_websearch_report(
        [_row("tt1", **{"素材来源": (["小说改编"], [])})],
        {"status": "succeeded", "done": 1, "total": 1,
         "prompt": {"mode": "websearch", "version": "websearch-multi-turn",
                    "strategy": "multi_turn", "tools": ["bocha", "douban"]}},
        gt=GT)
    assert report["calibre"]["strategy"] == "multi_turn"
    assert report["calibre"]["tools"] == "bocha、douban"
    assert report["calibre"]["prompt_version"] == "websearch-multi-turn"
    md = render_websearch_report_md(report)
    assert "策略：多轮调用（模型自主调用工具）" in md
    assert "工具：bocha、douban" in md


def test_calibre_fixed_strategy_md_line():
    """固定调用：md 口径段输出固定调用的策略行与单工具行。"""
    report = assemble_websearch_report(
        [_row("tt1", **{"素材来源": (["小说改编"], [])})],
        {"status": "succeeded", "done": 1, "total": 1,
         "prompt": {"mode": "websearch", "version": "websearch-fixed",
                    "strategy": "fixed", "tools": ["wikipedia"]}},
        gt=GT)
    assert report["calibre"]["strategy"] == "fixed"
    assert report["calibre"]["tools"] == "wikipedia"
    md = render_websearch_report_md(report)
    assert "策略：固定调用（系统按固定检索词调用工具，模型抽取）" in md
    assert "工具：wikipedia" in md
