"""GT 第二轮复核·第二轮：对第一轮无证据的 GT 行做定向博查查询。

输入 = 第一轮输出文件（✗ 行按 ### 片头归属）。每行最多 2 个查询变体：
  a) 《cn》 org cat      b) cn 第N届org cat
证据口径与第一轮一致：文档含届次+机构，行内含类目+中文片名。
输出同样供人工裁决。
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tagplatform.capabilities.tools.bocha_search import build_bocha_search_tool  # noqa: E402
from tagplatform.settings import get_settings  # noqa: E402

FIRST_PASS = Path("/tmp/gt_round2_evidence.txt")

MANUAL_CN = {
    "tt0071315": "唐人街", "tt0099653": "人鬼情未了", "tt0107822": "钢琴课",
    "tt0112641": "赌城风云", "tt0454876": "少年派的奇幻漂流",
}
EXTRA_CN = {
    "tt0105695": "不可饶恕", "tt0363771": "纳尼亚传奇", "tt0976051": "朗读者",
}


def org_short(pai: str) -> str:
    if "奥斯卡" in pai:
        return "奥斯卡"
    if "金球" in pai:
        return "金球奖"
    if "戛纳" in pai:
        return "戛纳"
    if "威尼斯" in pai:
        return "威尼斯电影节"
    if "柏林" in pai:
        return "柏林电影节"
    return ""


def main() -> None:
    import csv
    titles = {r["movieId"]: r["cn_title"]
              for r in csv.DictReader((ROOT / "gt-converted/baike-titles.csv")
                                      .open(encoding="utf-8-sig"))}
    titles.update(MANUAL_CN)
    titles.update(EXTRA_CN)

    cur_tt = cur_cn = None
    pending: list[tuple[str, str, str]] = []  # (tt, cn, row)
    for line in FIRST_PASS.read_text(encoding="utf-8").splitlines():
        head = re.match(r"^### (tt\d+) (.+?)：", line)
        if head:
            cur_tt, cur_cn = head.group(1), head.group(2)
            continue
        miss = re.match(r"^  ✗ 无证据 (.+)$", line)
        if miss and cur_tt:
            pending.append((cur_tt, cur_cn, miss.group(1).strip()))
    print(f"待定向核实 {len(pending)} 行")

    tool = build_bocha_search_tool(get_settings())
    n_ok = n_miss = 0
    for tt, cn, row in pending:
        cn = titles.get(tt) or cn
        session = re.match(r"^(第[0-9〇一二三四五六七八九十百千]+届)", row)
        org = org_short(row)
        cat = re.search(r"(最[^|]+)", row)
        cat = cat.group(1) if cat else row
        queries = []
        if org and cat:
            queries.append(f"《{cn}》{org} {cat}")
        if session:
            queries.append(f"{cn} {session.group(1)}{org} {cat}")
        evidence = []
        for q in queries:
            res = tool.execute({"query": q, "max_results": 10})
            time.sleep(0.5)
            if not res.ok:
                continue
            for item in res.items or []:
                doc = f"{item['title']}\n{item['content']}"
                if session and session.group(1) not in doc:
                    continue
                if org and org.rstrip("节") not in doc.replace("电影节", "") \
                        and org not in doc:
                    continue
                for line in doc.split("\n"):
                    if cn in line and cat.rstrip("奖") in line.rstrip("奖"):
                        evidence.append(f"[{q}] {line[:110]}")
                        break
            if evidence:
                break
        if evidence:
            n_ok += 1
            print(f"✓ {tt} {row}")
            for ev in evidence[:2]:
                print(f"    ← {ev}")
        else:
            n_miss += 1
            print(f"✗ 仍无证据 {tt} {row}   (查询: {' / '.join(queries)})")
    print(f"第二轮汇总：确认 {n_ok} / 仍无证据 {n_miss}")


if __name__ == "__main__":
    main()
