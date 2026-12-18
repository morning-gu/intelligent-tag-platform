"""枚举拼接查询探针：获奖 9 机构词、素材 7 类型词拼进同一条查询实测。

对照查询（现状模板查询）逐片对比命中质量：本片获奖页 vs 泛奖项科普页。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tagplatform.capabilities.tools.bocha_search import build_bocha_search_tool  # noqa: E402
from tagplatform.settings import Settings  # noqa: E402

# (英文片名即资产标题, 中文参考名)
FILMS = [
    ("The Godfather: Part II (1974)", "教父2"),
    ("The Silence of the Lambs (1991)", "沉默的羔羊"),
    ("Amadeus (1984)", "莫扎特传"),
    ("Rear Window (1954)", "后窗"),
]

AWARD_ORGS = ("华表奖 金鸡奖 百花奖 香港金像奖 奥斯卡金像奖 "
              "金球奖 戛纳国际电影节 威尼斯国际电影节 柏林国际电影节")
SOURCE_TYPES = ("原创剧本 小说改编 漫画改编 动画改编 游戏改编 "
                "真实事件改编 民间传说改编")


def probe(tool, label: str, query: str) -> None:
    result = tool.execute({"query": query, "max_results": 6})
    if not result.ok:
        print(f"  [{label}] ERROR: {result.error}")
        return
    print(f"  [{label}] n={len(result.items)} {query[:60]}")
    for item in result.items[:6]:
        title = (item.get("title") or "")[:50]
        content = (item.get("content") or "").replace("\n", " ")[:70]
        print(f"    {item.get('url', '')[:60]} | {title}")
        print(f"      {content}")


def main() -> None:
    tool = build_bocha_search_tool(Settings())
    for en, cn in FILMS:
        print(f"== {en}")
        probe(tool, "现状模板", f"《{en}》获奖情况/荣誉")
        probe(tool, "获奖枚举拼接", f"《{en}》{AWARD_ORGS}")
        probe(tool, "素材枚举拼接", f"《{en}》{SOURCE_TYPES}")
        print()


if __name__ == "__main__":
    main()
