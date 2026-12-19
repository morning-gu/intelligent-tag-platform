"""旧联网真值（v2 机器生成）→ 联网评测真值（v6）的一次性转换脚本。

旧真值由 `scripts/gen_websearch_gt.py` 用当时的联网流程（v2）生成：同一
数据集根的 `gt/` 下两份 CSV——`websearch-scores.csv`（`movieId,tagId,
relevance`，relevance 列无转换语义）与 `tag-categories.csv`（`tagId,tag,
category,movies_rel_gt_0.4`，末列无关；这份文件同时含闭环真值几百行其他
category 的行）。联网评测（v6）改读 `gt/*.csv` 三列
`movieId,dirName,tagName`（一行一个标签，见
`tagplatform.services.eval.dataset.load_websearch_gt`），本脚本把旧真值
转成这种形制，落盘到同一 `gt/` 目录下的 `websearch.csv`。

转换规则（设计文档 §6「由旧真值转换」）：

1. **对应关系**按 `category` 判断（不按 tagId 取值范围）：`award` → 目录
   「获奖情况/荣誉」，`source_material` → 目录「素材来源」；其他 category
   （闭环真值的行）不进联网真值；
2. **名称**取 `tag-categories.csv` 的 `tag` 列，先套改名对应（新库把
   「民间传说/神话改编」改成了「民间传说改编」，两者描述相同），再过滤：
   目录下的标签**全是固定值**（val_fixed）时，名称不在该目录标签清单里的
   行直接去掉；获奖目录是泛化值（val_generalized）目录，真值名称（具体
   奖项）全部保留；
3. **输出**按影片、目录、名称排序，覆盖写（重复运行幂等）；旧文件不改动；
4. 结束时打印每个目录的行数与被去掉的名称及条数。

用法：
    python scripts/convert_websearch_gt.py <数据集根> \
        [--library docs/tags/movietags-online.xlsx] [--output gt/websearch.csv]

按旧真值计算的预期结果：获奖情况/荣誉 141 行、素材来源 120 行，去掉
影视作品改编 11 条、真实人物传记改编 6 条、舞台剧改编 3 条。
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tagplatform.services.eval.dataset import WEBSEARCH_GT_HEADER  # noqa: E402
from tagplatform.services.tags.library import TagLibrary  # noqa: E402
from tagplatform.services.tags.library_xlsx import library_from_xlsx  # noqa: E402

# 旧真值 category → 新格式目录名（联网评测按目录名对应标签库的 dir_online 目录）
CATEGORY_TO_DIR = {"award": "获奖情况/荣誉", "source_material": "素材来源"}
# 旧名称 → 新库名称（新库改名，两者描述相同）
RENAMES = {"民间传说/神话改编": "民间传说改编"}

# 缺省标签库：仓库内的联网标签库（按脚本位置解析，不依赖运行目录）
DEFAULT_LIBRARY = (Path(__file__).resolve().parent.parent
                   / "docs" / "tags" / "movietags-online.xlsx")

_SCORES_HEADER = ["movieId", "tagId", "relevance"]
_CATEGORIES_COLUMNS = {"tagId", "tag", "category"}


def _read_scores(path: Path) -> list[tuple[str, str]]:
    """`websearch-scores.csv` → [(movieId, tagId), …]（relevance 不参与转换）。

    首行不是三列 `movieId,tagId,relevance` → ValueError（该文件是必填输入，
    与评测扫描的"宁缺勿崩"不同——这里宁可失败也不产出残缺真值）。
    """
    rows: list[tuple[str, str]] = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        if next(reader, None) != _SCORES_HEADER:
            raise ValueError(f"{path}：首行不是 {'/'.join(_SCORES_HEADER)}")
        for row in reader:
            if not row:
                continue  # 空行不算数据行
            if len(row) != 3:
                raise ValueError(f"{path}：数据行列数不是 3（{row}）")
            rows.append((row[0], row[1]))
    return rows


def _read_categories(path: Path) -> dict[str, tuple[str, str]]:
    """`tag-categories.csv` → {tagId: (标签名, category)}。

    容忍缺第 4 列（末列 `movies_rel_gt_0.4` 与转换无关）；缺 tagId/tag 的
    行跳过（与 `load_gt_tag_categories` 同口径）。
    """
    mapping: dict[str, tuple[str, str]] = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None or not _CATEGORIES_COLUMNS <= set(
                reader.fieldnames):
            raise ValueError(f"{path}：缺列 {_CATEGORIES_COLUMNS}")
        for row in reader:
            tag_id = (row.get("tagId") or "").strip()
            name = (row.get("tag") or "").strip()
            category = (row.get("category") or "").strip()
            if not tag_id or not name:
                continue
            mapping[tag_id] = (name, category)
    return mapping


def _dir_tag_names(library: TagLibrary, dir_name: str) -> tuple[set[str], bool]:
    """目录名 → (该目录的标签名清单, 是否固定值目录)。

    联网评测按目录名对应 `dir_online` 目录，库里查不到该名称 → ValueError
    （多半是拿错标签库，宁可失败也不把整目录真值静默清零）。
    """
    dirs = library.dirs_by_name(dir_name)
    if not dirs:
        raise ValueError(f"标签库缺目录「{dir_name}」（拿错标签库？）")
    tags = library.tags_in_dirs([dirs[0].dir_id])
    fixed = all(tag.tag_type == "val_fixed" for tag in tags)
    return {tag.tag_name for tag in tags}, fixed


def convert(gt_scores: Path, categories: Path,
            library: TagLibrary) -> tuple[list[tuple[str, str, str]],
                                          dict[str, int]]:
    """旧真值两文件 → (新格式行, 被去掉的名称及条数)。

    行是 `(movieId, dirName, tagName)`，按影片、目录、名称排序，与源行
    一一对应（不去重——`load_websearch_gt` 读侧本就把重复（影片, 目录,
    标签）收成一条，输出保持逐行忠实，总数对得上"源行数 − 去掉条数"）。
    被去掉的条数按源行计（同一名称可来自多部影片）。
    """
    name_by_id = _read_categories(categories)
    allow: dict[str, set[str]] = {}
    fixed_dir: dict[str, bool] = {}
    for dir_name in CATEGORY_TO_DIR.values():
        allow[dir_name], fixed_dir[dir_name] = _dir_tag_names(library, dir_name)

    rows: list[tuple[str, str, str]] = []
    dropped: dict[str, int] = {}
    unknown_ids: set[str] = set()
    for movie_id, tag_id in _read_scores(gt_scores):
        entry = name_by_id.get(tag_id)
        if entry is None:
            unknown_ids.add(tag_id)  # 打分行在分类表里查不到：跳过并告警
            continue
        name, category = entry
        dir_name = CATEGORY_TO_DIR.get(category)
        if dir_name is None:
            continue  # 闭环真值的行（category 不在映射里）不进联网真值
        name = RENAMES.get(name, name)
        if fixed_dir[dir_name] and name not in allow[dir_name]:
            dropped[name] = dropped.get(name, 0) + 1
            continue
        rows.append((movie_id, dir_name, name))
    if unknown_ids:
        print(f"警告：{len(unknown_ids)} 个 tagId 在 tag-categories.csv 里"
              f"查不到，对应真值行被丢弃：{sorted(unknown_ids)}")
    rows.sort()
    return rows, dropped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="旧联网真值（movieId,tagId,relevance）→ 联网评测真值"
                    "（movieId,dirName,tagName）")
    parser.add_argument("root", help="数据集根目录（含 gt/websearch-scores.csv"
                                     " 与 gt/tag-categories.csv）")
    parser.add_argument("--library", default=str(DEFAULT_LIBRARY),
                        help="联网标签库 xlsx（默认仓库内"
                             " docs/tags/movietags-online.xlsx）")
    parser.add_argument("--output", default="gt/websearch.csv",
                        help="输出 CSV 路径（相对路径按数据集根解析；"
                             "默认 gt/websearch.csv，覆盖写）")
    args = parser.parse_args(argv)

    root = Path(args.root)
    scores = root / "gt" / "websearch-scores.csv"
    categories = root / "gt" / "tag-categories.csv"
    for path in (scores, categories, Path(args.library)):
        if not path.is_file():
            print(f"错误：输入文件不存在：{path}", file=sys.stderr)
            return 1

    try:
        library = library_from_xlsx(Path(args.library).read_bytes())
        rows, dropped = convert(scores, categories, library)
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    output = Path(args.output) if Path(args.output).is_absolute() \
        else root / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    with open(output, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(WEBSEARCH_GT_HEADER)
        writer.writerows(rows)

    counts = Counter(dir_name for _movie_id, dir_name, _name in rows)
    for dir_name in CATEGORY_TO_DIR.values():
        print(f"{dir_name}: {counts.get(dir_name, 0)} 行")
    print(f"去掉 {sum(dropped.values())} 条：")
    for name, count in sorted(dropped.items(),
                              key=lambda item: (-item[1], item[0])):
        print(f"  {name}: {count} 条")
    print(f"已写入 {output}：{len(rows)} 行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
