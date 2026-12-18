"""检索词探针：对比现状（英文片名）与中文片名查询的命中质量。

零产出片（获奖 GT 有、v6 一条没产）与已能产出片（对照）各取几部，
逐查询打印 top 结果的 url 与内容首行，人工比对相关性。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tagplatform.capabilities.tools.bocha_search import build_bocha_search_tool  # noqa: E402
from tagplatform.settings import Settings  # noqa: E402

# (tt, 中文片名, 英文片名, 该片 v6 获奖产出情况)
FILMS = [
    ("tt0086879", "莫扎特传", "Amadeus (1984)", "零产出"),
    ("tt0082971", "夺宝奇兵", "Raiders of the Lost Ark (1981)", "零产出"),
    ("tt0070735", "骗中骗", "The Sting (1973)", "零产出"),
    ("tt0071562", "教父2", "The Godfather: Part II (1974)", "有产出"),
    ("tt0102926", "沉默的羔羊", "The Silence of the Lambs (1991)", "有产出"),
]


def probe(tool, label: str, query: str) -> None:
    result = tool.execute({"query": query, "max_results": 6})
    if not result.ok:
        print(f"  [{label}] ERROR: {result.error}")
        return
    print(f"  [{label}] {query}")
    for item in result.items[:6]:
        content = (item.get("content") or "").replace("\n", " ")[:80]
        print(f"    {item.get('url', '')[:70]}")
        print(f"      {content}")


def main() -> None:
    tool = build_bocha_search_tool(Settings())
    for tt, cn, en, status in FILMS:
        print(f"== {tt} {en}（{status}）")
        probe(tool, "现状", f"site:baike.baidu.com《{en}》获奖情况/荣誉")
        probe(tool, "中文A", f"site:baike.baidu.com《{cn}》获奖情况/荣誉")
        probe(tool, "中文B", f"《{cn}》获奖情况")
        print()


if __name__ == "__main__":
    main()
