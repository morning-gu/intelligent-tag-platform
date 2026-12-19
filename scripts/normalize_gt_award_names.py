"""GT 奖项名类别归一（命名规范第二轮，2026-12-18）。

机构名第一轮已全部为简名；本轮把类别名归一到固定写法（与 xlsx 目录
说明中的命名规范一致，prompt 示例同源）：

  剧情片：最佳剧情片 / 电影类最佳剧情片 → 剧情类最佳影片
  金球导演：剧情类最佳导演 → 最佳导演（金球导演不分类别）
  剧情类剧情片最佳女主角 → 剧情类最佳女主角
  音乐/喜剧片：电影类最佳音乐/喜剧片 → 音乐/喜剧类最佳影片；
    电影类音乐/喜剧片最佳男主角/女主角 → 音乐/喜剧类最佳男主角/女主角
  金球配角不分类别：电影类最佳女配角 / 电影类音乐/喜剧片最佳女配角 → 最佳女配角
  奥斯卡/金球：最佳男演员/女演员 → 最佳男主角/女主角（欧洲电影节保持）
  剪辑：最佳电影剪辑 → 最佳剪辑
  配乐：最佳原创配乐 / 最佳电影配乐 → 最佳配乐
  声音（单一奖项）：最佳音效 → 最佳音响；最佳混音 → 最佳音响效果
  机构：戛纳电影节 → 戛纳国际电影节

输出 gt-converted/websearch.csv（原地更新）+ gt-review-changes-v2.csv。
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GT = ROOT / "gt-converted/websearch.csv"
CHANGES = ROOT / "gt-converted/gt-review-changes-v2.csv"
AWARD_DIR = "获奖情况/荣誉"

RULES: list[tuple[re.Pattern, str, str]] = [
    (re.compile(r"戛纳电影节"), "戛纳国际电影节", "机构简名"),
    (re.compile(r"剧情类最佳导演"), "最佳导演", "金球导演不分类别"),
    (re.compile(r"^(第[0-9〇一二三四五六七八九十百千]+届金球奖)"
                r"(电影类\+?|电影类)?最佳剧情片奖?$"), r"\1剧情类最佳影片",
     "金球剧情片归一"),
    (re.compile(r"^(第[0-9〇一二三四五六七八九十百千]+届金球奖)"
                r"电影类最佳剧情片奖?$"), r"\1剧情类最佳影片", "金球剧情片归一"),
    (re.compile(r"^(第[0-9〇一二三四五六七八九十百千]+届金球奖)"
                r"电影类剧情片最佳女主角奖?$"), r"\1剧情类最佳女主角",
     "金球女主角前缀归一"),
    (re.compile(r"^(第[0-9〇一二三四五六七八九十百千]+届金球奖)"
                r"电影类最佳音乐/喜剧片$"), r"\1音乐/喜剧类最佳影片",
     "金球音乐喜剧片归一"),
    (re.compile(r"^(第[0-9〇一二三四五六七八九十百千]+届金球奖)"
                r"电影类音乐/喜剧片最佳(男主角|女主角)$"), r"\1音乐/喜剧类最佳\2",
     "金球音乐喜剧主角前缀归一"),
    (re.compile(r"^(第[0-9〇一二三四五六七八九十百千]+届金球奖)"
                r"(电影类|音乐/喜剧类|音乐/喜剧片)?最佳(男配角|女配角)(奖)?$"),
     r"\1最佳\3", "金球配角不分类别"),
    (re.compile(r"^(第[0-9〇一二三四五六七八九十百千]+届(奥斯卡金像奖|金球奖))"
                r"最佳男演员$"), r"\1最佳男主角", "奥斯卡/金球男主角"),
    (re.compile(r"^(第[0-9〇一二三四五六七八九十百千]+届(奥斯卡金像奖|金球奖))"
                r"最佳女演员$"), r"\1最佳女主角", "奥斯卡/金球女主角"),
    (re.compile(r"最佳电影剪辑$"), "最佳剪辑", "剪辑别名"),
    (re.compile(r"最佳(原创|电影)配乐奖?$"), "最佳配乐", "配乐归一"),
    (re.compile(r"最佳音效奖?$"), "最佳音响", "单一声音奖"),
    (re.compile(r"最佳混音奖?$"), "最佳音响效果", "混音别名"),
    (re.compile(r"最佳电影歌曲$"), "最佳原创歌曲", "歌曲别名"),
]


def normalize(name: str) -> tuple[str, str, str] | None:
    for pattern, repl, rule in RULES:
        new = pattern.sub(repl, name)
        if new != name:
            return new, rule, pattern.pattern
    return None


def main() -> None:
    rows = list(csv.DictReader(GT.open(encoding="utf-8-sig")))
    changes = []
    for row in rows:
        if row["dirName"] != AWARD_DIR:
            continue
        applied = normalize(row["tagName"])
        if not applied:
            continue
        new_name, rule, pattern = applied
        changes.append({"movieId": row["movieId"], "old": row["tagName"],
                        "new": new_name, "rule": rule, "pattern": pattern})
        row["tagName"] = new_name
    with GT.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["movieId", "dirName",
                                                "tagName"])
        writer.writeheader()
        writer.writerows(rows)
    with CHANGES.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["movieId", "old", "new",
                                                "rule", "pattern"])
        writer.writeheader()
        writer.writerows(changes)
    print(f"归一 {len(changes)} 行，明细：")
    for c in changes:
        print(f"  {c['movieId']} {c['old']} → {c['new']}（{c['rule']}）")


if __name__ == "__main__":
    main()
