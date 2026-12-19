"""GT 第二轮复核驱动（2026-12-19）：无百科抓取数据的影片逐行博查核实。

参考渠道=博查网页搜索（合规渠道）。每片 2 条查询收集快照，逐行匹配
获奖行证据：届次+机构必须同行出现，类目按 GT 行各别名做子串匹配。
匹配到证据=确认保留；无证据≠错误，需第二轮定向查询或强反证才删。
输出逐片证据清单供人工裁决，不做自动增删。
"""
from __future__ import annotations

import csv
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tagplatform.capabilities.tools.bocha_search import build_bocha_search_tool  # noqa: E402
from tagplatform.settings import get_settings  # noqa: E402

GT = ROOT / "data/MovieTags/gt/websearch.csv"
BAIKE = ROOT / "baike-awards.csv"

# 复核目标的中文片名（原 baike-titles.csv 已删，表内嵌自足；通行译名，
# 仅用于查询，非消歧义词条名）
CN_TITLES = {
    "tt0071315": "唐人街", "tt0073195": "大白鲨", "tt0075148": "洛奇",
    "tt0076759": "星球大战", "tt0080684": "星球大战2：帝国反击战",
    "tt0099653": "人鬼情未了", "tt0105695": "不可饶恕", "tt0107822": "钢琴课",
    "tt0112641": "赌城风云", "tt0116209": "英国病人", "tt0116629": "独立日",
    "tt0119654": "黑衣人", "tt0120737": "指环王1：护戒使者",
    "tt0363771": "纳尼亚传奇", "tt0408236": "理发师陶德",
    "tt0454876": "少年派的奇幻漂流", "tt0499549": "阿凡达",
    "tt0796366": "星际迷航11", "tt0947798": "黑天鹅", "tt0976051": "朗读者",
    "tt1454468": "地心引力", "tt1723811": "羞耻", "tt1800241": "美国骗局",
    "tt2024544": "为奴十二年",
}

_AWARD_SUFFIX = re.compile(r"奖+$")


def norm_cat(cat: str) -> str:
    folded = re.sub(r"\s+", "", cat)
    return _AWARD_SUFFIX.sub("", folded)


def split_row(row: str) -> list[str]:
    """多名称行 → 各别名；每个别名再剥出（届次机构, 类目）。"""
    out = []
    for alias in str(row).split("|"):
        alias = alias.strip()
        m = re.match(r"^(第[0-9〇一二三四五六七八九十百千]+届[^最]+?)(最.*)$", alias)
        if m:
            out.append((m.group(1), norm_cat(m.group(2))))
        else:
            out.append((alias, norm_cat(alias)))
    return out


def main() -> None:
    baike = {r["movieId"] for r in csv.DictReader(BAIKE.open(encoding="utf-8-sig"))}
    rows: dict[str, list[str]] = defaultdict(list)
    for r in csv.DictReader(GT.open(encoding="utf-8-sig")):
        if r["dirName"] == "获奖情况/荣誉" and r["movieId"] not in baike:
            rows[r["movieId"]].append(r["tagName"])

    tool = build_bocha_search_tool(get_settings())
    n_ok = n_miss = 0
    for tt in sorted(rows):
        cn = CN_TITLES.get(tt) or ""
        if not cn:
            print(f"### {tt}: 无中文片名，跳过")
            continue
        docs: list[tuple[str, str]] = []
        for q in (f"《{cn}》获奖名单", f"《{cn}》 获奖"):
            res = tool.execute({"query": q, "max_results": 10})
            time.sleep(0.5)
            if not res.ok:
                print(f"### {tt} Q={q}: 失败 {res.error}")
                continue
            for item in res.items or []:
                docs.append((item["title"], f"{item['title']}\n{item['content']}"))
        print(f"### {tt} {cn}：资料 {len(docs)} 条")
        for row in rows[tt]:
            alts = split_row(row)
            evidence: list[str] = []
            for title, doc in docs:
                for pai, cat in alts:
                    session = re.match(r"^(第[0-9〇一二三四五六七八九十百千]+届)", pai)
                    org = "奥斯卡" if "奥斯卡" in pai else (
                        "金球" if "金球" in pai else pai[:6])
                    if not (session and session.group(1) in doc
                            and org in doc):
                        continue
                    for line in doc.split("\n"):
                        if cn in line and cat and cat in line:
                            evidence.append(line[:120])
                            break
                    break
            if evidence:
                n_ok += 1
                print(f"  ✓ {row}")
                for ev in evidence[:2]:
                    print(f"      ← {ev}")
            else:
                n_miss += 1
                print(f"  ✗ 无证据 {row}")
        print()
    print(f"汇总：确认 {n_ok} / 无证据 {n_miss}")


if __name__ == "__main__":
    main()
