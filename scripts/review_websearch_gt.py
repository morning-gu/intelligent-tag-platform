"""联网评测 GT 复核整理（2026-12-18）。

事实依据：baike-awards.csv（百科影片页获奖表抓取，94 行 / 24 部片）。
清洗规则（按序）：
  1. 去年份前缀（1982年第54届… → 第54届…）；
  2. 去重复机构前缀 / 重复类目后缀（抓取伪影）；
  3. 机构简名：美国电影电视金球奖|美国金球奖|美国电影金球奖→金球奖，
     奥斯卡奖→奥斯卡金像奖，威尼斯电影节→威尼斯国际电影节；
  4. 金球奖类目措辞归一（剧情类电影-最佳X→剧情类最佳X、电影类-最佳编剧
     →最佳编剧、最佳电影导演→最佳导演、音乐喜剧类→音乐/喜剧类等）；
  5. 奥斯卡类目定向修正（最佳男演员→最佳男主角、最佳电影→最佳影片、
     化装→化妆、艺术指导布景→艺术指导、57届编剧→改编剧本、
     补缺届数等）。
奖项类目核心名沿用该片百科页的措辞（模型读的就是这些页面）。
逐行特殊处理：系列页串片行丢弃（夺宝奇兵 第57/62届属续作）；
不在数据集内的影片（拜金一族）排除；百科缺行的真实奖项从旧 GT 保留。
输出：gt-converted/websearch.csv（新 GT）+ websearch-prev.csv（旧版备份）
     + gt-review-changes.csv（逐行变更记录）。
"""

from __future__ import annotations

import csv
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BAIKE = ROOT / "baike-awards.csv"
OLD_GT = ROOT / "gt-converted/websearch.csv"
NEW_GT = ROOT / "gt-converted/websearch.csv"
BACKUP = ROOT / "gt-converted/websearch-prev.csv"
CHANGES = ROOT / "gt-converted/gt-review-changes.csv"
META = ROOT / "data/outputs/eval/websearch/run-20261218-010610-bf4b/meta.json"

AWARD_DIR = "获奖情况/荣誉"
MATERIAL_DIR = "素材来源"
DIR_ORDER = [AWARD_DIR, MATERIAL_DIR]

# 不在数据集内的影片（baike-awards.csv 里的拜金一族）
EXCLUDED_TT = {"tt0104348"}
# 系列页串片：获奖属续作，不属于 1981 年正片
FRANCHISE_DROP = {
    "1985年第57届": "系列页串片：第57届最佳视觉效果属《魔宫传奇》",
    "1990年第62届": "系列页串片：第62届最佳音效剪辑属《圣战奇兵》",
}
# 百科缺行、经核实的真实奖项（从旧 GT 保留）
CARRY_OVER = [
    ("tt0082971", "第54届奥斯卡金像奖最佳原创配乐",
     "百科页缺此行；第54届最佳原创配乐实为《夺宝奇兵》获奖（John Williams），保留旧行"),
]
# 事实错误：旧 GT 有、百科及史实均不符 → 删除
FACT_WRONG = [
    ("tt0383574", "第79届奥斯卡金像奖最佳混音",
     "事实错误：第79届最佳混音获奖为《追梦女孩》，本片获最佳视觉效果（改按百科行）"),
]

YEAR_PREFIX = re.compile(r"^\d{4}年第(\d+)届")
DUP_PREFIX = re.compile(r"^(第\d+届[一-鿿·（）()]+?奖)\1")
DUP_SUFFIX = re.compile(r"(.{2,}?)\1$")
ORG_MAP = [
    (re.compile(r"美国电影电视金球奖|美国金球奖|美国电影金球奖"), "金球奖"),
    (re.compile(r"奥斯卡奖(?!金像)"), "奥斯卡金像奖"),
    (re.compile(r"(?<!国际)威尼斯电影节"), "威尼斯国际电影节"),
]
GLOBE_RULES = [
    (re.compile(r"剧情类电影-最佳"), "剧情类最佳"),
    (re.compile(r"最佳电影（剧情类）|最佳电影\(剧情类\)"), "剧情类最佳影片"),
    (re.compile(r"音乐喜剧类最佳"), "音乐/喜剧类最佳"),
    (re.compile(r"音乐/喜剧片最佳"), "音乐/喜剧类最佳"),
    (re.compile(r"电影类-?最佳编剧|电影类最佳编剧"), "最佳编剧"),
    (re.compile(r"最佳电影导演"), "最佳导演"),
    (re.compile(r"[（(]电影类[)）]最佳|电影类最佳"), "最佳"),
]
OSCAR_RULES = [
    (re.compile(r"最佳男演员"), "最佳男主角"),
    (re.compile(r"最佳电影(?!剪辑)"), "最佳影片"),
    (re.compile(r"最佳化装"), "最佳化妆"),
    (re.compile(r"最佳艺术指导布景"), "最佳艺术指导"),
    (re.compile(r"奥斯卡金像奖奥斯卡"), "奥斯卡金像奖"),
]


def _apply(rules: list, name: str) -> str:
    for pattern, repl in rules:
        name = pattern.sub(repl, name)
    return name


def clean_award(raw: str) -> str:
    name = raw.strip()
    name = YEAR_PREFIX.sub(r"第\1届", name)
    name = DUP_PREFIX.sub(r"\1", name)
    while True:
        collapsed = DUP_SUFFIX.sub(r"\1", name)
        if collapsed == name:
            break
        name = collapsed
    for pattern, repl in ORG_MAP:
        name = pattern.sub(repl, name)
    if "金球奖" in name:
        name = _apply(GLOBE_RULES, name)
    elif "奥斯卡" in name:
        name = _apply(OSCAR_RULES, name)
    return name


# 清洗后仍需定向修正的行：(movieId, 清洗后名称) → 最终名称
OVERRIDES = {
    ("tt0086879", "第57届奥斯卡金像奖最佳音效"): "第57届奥斯卡金像奖最佳音响",
    ("tt0086879", "第57届奥斯卡金像奖最佳编剧"): "第57届奥斯卡金像奖最佳改编剧本",
    ("tt0114814", "奥斯卡金像奖最佳原创剧本"): "第68届奥斯卡金像奖最佳原创剧本",
    ("tt0114814", "奥斯卡金像奖最佳男配角"): "第68届奥斯卡金像奖最佳男配角",
    ("tt0082971", "第54届奥斯卡金像奖特别成就奖"): "第54届奥斯卡金像奖特别成就奖",
}


def norm(name: str) -> str:
    folded = unicodedata.normalize("NFKC", str(name or ""))
    folded = re.sub(r"\s+", "", folded)
    return folded.rstrip("奖")


def main() -> None:
    dataset_ids = set(json.loads(META.read_text())["movies"]["ids"])

    baike_rows = list(csv.DictReader(BAIKE.open(encoding="utf-8-sig")))
    canonical: dict[str, list[tuple[str, str]]] = defaultdict(list)
    excluded: list[tuple[str, str]] = []
    dropped: list[tuple[str, str, str]] = []
    for row in baike_rows:
        tt, raw = row["movieId"], row["award"].strip()
        if tt in EXCLUDED_TT or tt not in dataset_ids:
            excluded.append((tt, f"{row['title']} {raw}（不在数据集内，排除）"))
            continue
        franchise = next((msg for key, msg in FRANCHISE_DROP.items()
                          if raw.startswith(key)), None)
        if franchise:
            dropped.append((tt, raw, franchise))
            continue
        name = clean_award(raw)
        name = OVERRIDES.get((tt, name), name)
        if not name.startswith("第") and "奥斯卡" in name:
            raise SystemExit(f"缺届数未处理: {tt} {raw} -> {name}")
        canonical[tt].append((name, raw))

    print(f"百科 {len(baike_rows)} 行 → 数据集内 {sum(len(v) for v in canonical.values())} 行"
          f" / 丢弃 {len(dropped)} / 排除 {len(excluded)}")

    old_rows = list(csv.DictReader(OLD_GT.open(encoding="utf-8-sig")))
    BACKUP.write_bytes(OLD_GT.read_bytes())

    old_award: dict[str, list[str]] = defaultdict(list)
    old_material: dict[str, list[str]] = defaultdict(list)
    for row in old_rows:
        target = old_award if row["dirName"] == AWARD_DIR else old_material
        target[row["movieId"]].append(row["tagName"])

    carry_map = defaultdict(list)
    for tt, name, note in CARRY_OVER:
        carry_map[tt].append((name, note))

    changes: list[dict] = []
    new_rows: list[tuple[str, str, str]] = []

    rebuilt_or_kept = set(canonical) | set(carry_map)
    for tt in sorted(set(old_award) | set(canonical)):
        old = old_award.get(tt, [])
        if tt not in rebuilt_or_kept:
            # 无百科参考的影片：原样保留，标注未复核
            for name in old:
                new_rows.append((tt, AWARD_DIR, name))
                changes.append({"movieId": tt, "dirName": AWARD_DIR,
                                "action": "保留（未复核）", "old": name,
                                "new": name, "basis": "无百科参考数据"})
            continue
        new_names: list[str] = []
        for name, raw in canonical.get(tt, []):
            new_names.append(name)
            basis = f"百科行「{raw}」清洗为规范名"
            old_norm = {norm(n): n for n in old}
            if norm(name) in old_norm:
                same = old_norm[norm(name)]
                action = "保留同形" if same == name else "更名"
                changes.append({"movieId": tt, "dirName": AWARD_DIR,
                                "action": action, "old": same, "new": name,
                                "basis": basis})
            else:
                changes.append({"movieId": tt, "dirName": AWARD_DIR,
                                "action": "新增", "old": "", "new": name,
                                "basis": basis})
        for name, note in carry_map.get(tt, []):
            new_names.append(name)
            old_norm = {norm(n): n for n in old}
            if norm(name) in old_norm:
                changes.append({"movieId": tt, "dirName": AWARD_DIR,
                                "action": "保留", "old": old_norm[norm(name)],
                                "new": name, "basis": note})
            else:
                changes.append({"movieId": tt, "dirName": AWARD_DIR,
                                "action": "新增", "old": "", "new": name,
                                "basis": note})
        for name in old:
            if norm(name) not in {norm(n) for n in new_names}:
                wrong = next((note_ for t, n, note_ in FACT_WRONG
                              if t == tt and norm(n) == norm(name)), "")
                action = "删除（事实错误）" if wrong else "删除（同奖项，见对应新增行）"
                basis = wrong or "旧名与百科页措辞不一致，同奖项已按百科措辞新增"
                changes.append({"movieId": tt, "dirName": AWARD_DIR,
                                "action": action, "old": name, "new": "",
                                "basis": basis})
        for name in new_names:
            new_rows.append((tt, AWARD_DIR, name))

    # 素材来源：全部原样保留
    for tt, names in old_material.items():
        for name in names:
            new_rows.append((tt, MATERIAL_DIR, name))
            changes.append({"movieId": tt, "dirName": MATERIAL_DIR,
                            "action": "保留（未复核）", "old": name,
                            "new": name, "basis": "本轮不复核素材来源"})

    dir_rank = {d: i for i, d in enumerate(DIR_ORDER)}
    new_rows.sort(key=lambda r: (r[0], dir_rank[r[1]], r[2]))

    with NEW_GT.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["movieId", "dirName", "tagName"])
        writer.writerows(new_rows)
    with CHANGES.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["movieId", "dirName",
                                                "action", "old", "new", "basis"])
        writer.writeheader()
        writer.writerows(changes)

    n_award = sum(1 for r in new_rows if r[1] == AWARD_DIR)
    n_material = sum(1 for r in new_rows if r[1] == MATERIAL_DIR)
    from collections import Counter
    actions = Counter(c["action"] for c in changes)
    print(f"新 GT：获奖 {n_award} 行 / 素材来源 {n_material} 行，共 {len(new_rows)} 行")
    print("变更分布:", dict(actions))
    print(f"排除 {len(excluded)} 行, 丢弃 {len(dropped)} 行")
    for tt, raw, note in dropped:
        print(f"  [丢] {tt} {raw}: {note}")
    for tt, msg in excluded:
        print(f"  [排] {msg}")
    print(f"\n清洗后的全部获奖规范名（逐行核对用）：")
    for tt in sorted(canonical):
        for name, raw in canonical[tt]:
            mark = "" if raw == name else f"   ←「{raw}」"
            print(f"  {tt} {name}{mark}")


if __name__ == "__main__":
    main()
