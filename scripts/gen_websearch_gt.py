"""联网评测真值数据集生成脚本（一次性工具，不进平台代码）。

结合平台现有生成方式（WebSearchProducer v2 逐目录流水线）为
`C:/Users/admin/Desktop/aaa` 数据集生成联网评测真值：

1. **获奖标签**：对 131 部影片逐部调 bocha API 联网检索（检索词与
   producer 同口径：`《片名》目录名` + 描述拼装），再走真实 LLM 用
   `build_websearch_newword_prompt`（与平台完全相同的 prompt）生成奖项
   名称。用户口径（收窄后）：只收九类奖项——奥斯卡金像奖、华表奖、
   金鸡奖、百花奖、香港电影金像奖、金球奖、戛纳/威尼斯/柏林国际电影
   节（限主竞赛官方奖项）；LLM 规则层 + 落盘侧 `is_in_scope_award`
   双保险——progress 缓存按旧宽口径收的奖项重跑落盘时同样被收窄，
   无需重调 API。
2. **素材来源标签**：从平台标签库 `data/tagplatform.db` 的
   `素材来源`（dir_8d0dace4）目录取 14 个 val_fixed 标签（与平台
   classify 任务同一候选清单），用真实 LLM 走
   `build_websearch_classify_prompt` 分类出影片实际的来源类型。

产出（幂等追加）：
- `gt/tag-categories.csv`：追加获奖标签（category=award）与素材来源
  标签（category=source_material）行，tagId 接续现有最大值；
- `gt/websearch-scores.csv`：`movieId,tagId,relevance` 三列，gt 评分
  1 = 有，没有不写（score=1.0）。

与平台生成链路的一致性：
- 检索：`build_web_search_tool` + `web_search`（同一 bocha 供应商、同
  截断参数）；
- prompt：`build_websearch_newword_prompt` / `build_websearch_classify_prompt`
  原文（含目录描述与候选清单）；
- 解析：`parse_websearch_output`；
- 目录解析：`resolve_targets`（读数据库实况：获奖目录无可用标签 →
  newword；素材来源有 val_fixed → classify）。

差异（真值数据集需要）：
- 获奖新词在 prompt 规则里加一条九类奖项范围过滤（用户口径），
  落盘侧 `is_in_scope_award` 同口径兜底；
- 断点续跑：逐片结果落 `gt/.websearch-gt-progress.json`，重跑跳过已
  完成影片。
"""

from __future__ import annotations

import csv
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, r"C:\Users\admin\Desktop\intelligent-tag-platform")

from tagplatform.capabilities.llm.client import make_llm_client
from tagplatform.capabilities.tools.search import (
    build_web_search_tool,
    web_search,
)
from tagplatform.settings import Settings
from tagplatform.services.generation.websearch.parse import (
    parse_websearch_output,
)
from tagplatform.services.generation.websearch.prompts import (
    WEBSEARCH_RETRY_HINT,
    build_websearch_classify_prompt,
    build_websearch_newword_prompt,
)
from tagplatform.services.generation.websearch.targets import (
    resolve_targets,
)
from tagplatform.services.tags.library import load_library

# ---------------------------------------------------------------- 常量

DATASET_ROOT = Path(r"C:\Users\admin\Desktop\aaa")
GT_DIR = DATASET_ROOT / "gt"
TAG_CATEGORIES = GT_DIR / "tag-categories.csv"
WEBSEARCH_SCORES = GT_DIR / "websearch-scores.csv"
PROGRESS_FILE = GT_DIR / ".websearch-gt-progress.json"

AWARD_DIR_NAME = "获奖情况/荣誉"
SOURCE_DIR_NAME = "素材来源"

# 获奖范围过滤规则（用户口径：只收九类奖项，电影节限主竞赛官方奖项）
AWARD_LEVEL_RULE = (
    "奖项范围要求（重要）：只收录以下九类奖项的实际获奖——奥斯卡"
    "金像奖、中国电影华表奖、中国电影金鸡奖、大众电影百花奖、香港"
    "电影金像奖、金球奖、戛纳国际电影节、威尼斯国际电影节、柏林国"
    "际电影节。戛纳/威尼斯/柏林只计主竞赛官方奖项（金棕榈奖、金狮"
    "奖、金熊奖、评审团大奖、最佳导演、最佳男/女演员等）；未来数字"
    "电影奖等展映或技术类单元奖，以及英国电影学院奖、土星奖、影评"
    "人协会等其他机构奖项一律不要输出。只收录实际获奖，仅有提名未"
    "获奖的不算。"
)


def is_in_scope_award(name: str) -> bool:
    """九类奖项口径的落盘侧兜底过滤（与 AWARD_LEVEL_RULE 同口径）。

    progress 缓存里可能有按旧宽口径收入的其他机构奖项（英国电影学院
    奖、土星奖、影评人协会等），写 GT 前统一收窄；威尼斯「未来数字
    电影奖」属技术类单元奖，不算主竞赛官方奖项。"""
    if "香港" in name and "金像" in name:
        return True
    if any(key in name for key in
           ("奥斯卡", "华表", "金鸡", "百花", "金球", "戛纳", "柏林")):
        return True
    if "威尼斯" in name:
        return "未来数字电影奖" not in name
    return False

# 与 producer 同口径的检索参数
MAX_RESULTS_PER_QUERY = 6
MAX_HITS_PER_DIR = 8


def main() -> None:
    settings = Settings()
    # 标签库引擎绑定（独立于 API 进程运行，需手动绑定当前数据库）
    from tagplatform.capabilities.storage import create_engine_from_url
    from tagplatform.services.tags import library as library_module
    library_module.bind_engine(create_engine_from_url(
        settings.database_engine_url))
    llm = make_llm_client(settings)
    library = load_library()
    targets = resolve_targets(library)

    award_target = next(
        (t for t in targets if t.dir_name == AWARD_DIR_NAME), None)
    source_target = next(
        (t for t in targets if t.dir_name == SOURCE_DIR_NAME), None)
    if award_target is None or source_target is None:
        sys.exit(f"标签库缺 dir_online 目录：award={award_target} "
                 f"source={source_target}")
    print(f"获奖目录: {award_target.dir_id} task={award_target.task_type}")
    print(f"素材来源目录: {source_target.dir_id} task={source_target.task_type}")
    print(f"素材来源候选 {len(source_target.tags)} 个")

    search_tool = build_web_search_tool(settings, "bocha")

    # 影片清单：qr1 数据集（131 部，与平台 websearch 评测同池）
    movie_ids = read_qr1_movies()
    print(f"影片 {len(movie_ids)} 部")

    progress = load_progress()

    for index, tt in enumerate(movie_ids, 1):
        if tt in progress:
            continue
        title = read_title(tt)
        print(f"[{index}/{len(movie_ids)}] {tt} {title}", flush=True)
        entry = {"title": title, "awards": [], "sources": []}

        # --- 获奖（newword：与平台同 prompt + 级别过滤规则） ---
        try:
            entry["awards"] = run_award(
                settings, llm, search_tool, award_target, title)
        except Exception as exc:  # noqa: BLE001
            print(f"  获奖失败: {exc}")
            entry["awards"] = []
        # --- 素材来源（classify：与平台完全同 prompt） ---
        try:
            entry["sources"] = run_source(
                llm, search_tool, source_target, title)
        except Exception as exc:  # noqa: BLE001
            print(f"  素材来源失败: {exc}")
            entry["sources"] = []

        progress[tt] = entry
        save_progress(progress)
        time.sleep(0.3)

    # 全部跑完后写最终 CSV
    write_outputs(progress, source_target, award_target)
    print("完成。")


def read_qr1_movies() -> list[str]:
    path = GT_DIR / "qr1-scores.csv"
    movies: list[str] = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if not row or row[0] == "movieId":
                continue
            if row[0] not in movies:
                movies.append(row[0])
    return movies


def read_title(tt: str) -> str:
    path = DATASET_ROOT / "data" / tt / "content.json"
    with open(path, encoding="utf-8") as f:
        return str((json.load(f).get("asset") or {}).get("title") or "")


# ---------------------------------------------------------------- 单片子流程

def collect_hits(search_tool, title: str, dir_name: str,
                 description: str,
                 extra_queries: tuple[str, ...] = (),
                 extra_only: bool = False) -> list:
    """跑检索词并去重（producer._collect_hits 同口径），可选附加兜底词。

    首轮一条（producer v3 同口径）：`《片名》目录名 目录描述`
    （描述为空时退化为 `《片名》目录名`）。
    extra_queries：兜底轮检索词（更明确的「获奖名单 / 电视剧改编」类
    关键词）。extra_only=True 时只跑兜底词——原口径命中常为播放列表/
    字幕页，与兜底词合并截断后会把兜底命中挤出 prompt，故重试轮
    单独收集。"""
    base = f"《{title}》{dir_name}"
    queries: list[str] = []
    if not extra_only:
        description = description.strip()
        queries.append(f"{base} {description}" if description else base)
    queries.extend(extra_queries)
    collected = []
    for query in queries:
        hits, error = web_search(search_tool, query,
                                 max_results=MAX_RESULTS_PER_QUERY)
        collected.extend(hits)
        if error:
            print(f"  检索告警: {error[:120]}")
    # 去重（同 url 同条；无 url 用 title+text）
    seen: set[str] = set()
    kept = []
    for hit in collected:
        key = hit.url or f"{hit.title}\n{hit.text}"
        if key in seen:
            continue
        seen.add(key)
        kept.append(hit)
    return kept[:MAX_HITS_PER_DIR]


def run_award(settings, llm, search_tool, award_target,
              title: str) -> list[str]:
    """单片获奖：检索 → newword prompt（含级别过滤）→ 解析出奖项名。

    空产出时用「获奖名单」类兜底检索词重试一轮（首轮检索命中的往往
    是播放列表/字幕页，无奖项信息）。"""
    hits = collect_hits(search_tool, title, award_target.dir_name,
                        award_target.description)
    names: list[str] = []
    if hits:
        names = _ask_award(llm, award_target, title, hits)
    if not names:
        fallback = (f"《{title}》奥斯卡获奖名单",
                    f"{title} awards won",
                    )
        hits = collect_hits(search_tool, title, award_target.dir_name,
                            award_target.description, extra_queries=fallback,
                            extra_only=True)
        if hits:
            print("  获奖兜底检索重试")
            names = _ask_award(llm, award_target, title, hits)
    return names


def _ask_award(llm, award_target, title: str, hits) -> list[str]:
    prompt = build_websearch_newword_prompt(
        title,
        dir_name=award_target.dir_name,
        description=award_target.description,
        hits=tuple(hits),
    )
    # 用户口径级别过滤：插在「输出格式」段之前（规则层的扩展位）
    prompt = prompt.replace(
        "\n\n## 输出格式",
        "\n" + AWARD_LEVEL_RULE + "\n\n## 输出格式",
    )
    output = parse_with_retry(llm, prompt, award_target, title)
    return [item.name for item in output.new_tags
            if "提名" not in item.name]


def parse_with_retry(llm, prompt, target, title) -> object:
    catalog_by_id = (
        {tag.tag_id: tag for tag in target.tags}
        if target.is_classify else None
    )
    last_raw = ""
    for attempt in range(2):
        text = prompt if attempt == 0 else prompt + WEBSEARCH_RETRY_HINT
        resp = llm.complete([{"role": "user", "content": text}],
                            f"gt-gen:{title}")
        if not resp.ok:
            raise RuntimeError(f"LLM 调用失败: {resp.raw.get('error')}")
        try:
            return parse_websearch_output(
                resp.content, catalog_by_id=catalog_by_id)
        except Exception as exc:  # noqa: BLE001
            last_raw = resp.content or ""
            print(f"  解析失败(第{attempt + 1}次): {str(exc)[:100]}")
    raise RuntimeError(f"重试后仍解析失败；原始输出前 200 字：{last_raw[:200]}")


ORIGINAL_SCRIPT_ID = "tag_2ca24a0d"


def run_source(llm, search_tool, source_target, title: str) -> list[str]:
    """单片素材来源：检索 → classify prompt → tag_id 列表。

    首轮输出为「原创剧本」或空时，用「改编」类兜底检索词复核一轮：
    首轮检索常无改编证据，模型在 classify 候选约束下倾向默认猜
    「原创剧本」；兜底词（电视剧改编/剧本 改编）命中改编证据页后
    能翻案（X Files → 影视作品改编），真原创片复核后保持不变。"""
    hits = collect_hits(search_tool, title, source_target.dir_name,
                        source_target.description)
    tag_ids: list[str] = []
    if hits:
        tag_ids = _ask_source(llm, source_target, title, hits)
    if ORIGINAL_SCRIPT_ID not in tag_ids and tag_ids:
        return tag_ids
    fallback = (f"{title} 电视剧改编",
                f"{title} 剧本 改编",
                )
    hits = collect_hits(search_tool, title, source_target.dir_name,
                        source_target.description, extra_queries=fallback,
                        extra_only=True)
    if hits:
        print("  素材来源兜底检索重试")
        retry_ids = _ask_source(llm, source_target, title, hits)
        if retry_ids:
            return retry_ids
    return tag_ids


def _ask_source(llm, source_target, title: str, hits) -> list[str]:
    prompt = build_websearch_classify_prompt(
        title,
        dir_name=source_target.dir_name,
        description=source_target.description,
        hits=tuple(hits),
        candidate_tags=source_target.tags,
    )
    output = parse_with_retry(llm, prompt, source_target, title)
    return [item.tag.tag_id for item in output.catalog_tags]


# ---------------------------------------------------------------- 进度与落盘

def load_progress() -> dict:
    if PROGRESS_FILE.exists():
        with open(PROGRESS_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_progress(progress: dict) -> None:
    tmp = PROGRESS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(progress, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(PROGRESS_FILE)


def write_outputs(progress: dict, source_target, award_target) -> None:
    """追加 tag-categories.csv + 生成 websearch-scores.csv（幂等：category∈
    {award, source_material} 行以脚本产出为唯一来源，重跑时整体重写）。"""
    # 1. 读现有 categories（本脚本追加行 category∈{award, source_material}
    # 幂等移除后重写，因此不算入「已存在」标签名，也不影响 max_tag_id 基准）
    rows: list[list] = []
    existing_tags: set[str] = set()
    max_tag_id = 0
    with open(TAG_CATEGORIES, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        for row in reader:
            if len(row) == 4:
                if row[2] in ("award", "source_material"):
                    continue
                rows.append(row)
                existing_tags.add(row[1])
                max_tag_id = max(max_tag_id, int(row[0]))

    # 2. 收集新标签名（跨片去重，保持首见顺序）
    award_names: list[str] = []
    source_names: list[str] = []
    source_id_by_name = {t.tag_name: t.tag_id for t in source_target.tags}
    unresolved_source_ids: set[str] = set()
    for tt in sorted(progress):
        entry = progress[tt]
        for name in entry.get("awards", []):
            name = name.strip()
            if not is_in_scope_award(name):
                continue  # 九类口径：范围外奖项不进真值
            if name and name not in award_names and name not in existing_tags:
                award_names.append(name)
        for tag_id in entry.get("sources", []):
            name = next((t.tag_name for t in source_target.tags
                         if t.tag_id == tag_id), None)
            if name is None:
                unresolved_source_ids.add(tag_id)
            elif name not in source_names and name not in existing_tags:
                source_names.append(name)
    if unresolved_source_ids:
        print(f"警告：{len(unresolved_source_ids)} 个素材来源 tag_id 在目录"
              f"中解析不到名称（库重建会换 id），对应真值行将被丢弃："
              f"{sorted(unresolved_source_ids)}")

    # 3. 分配 tagId（接续最大值）
    tag_id_by_name: dict[str, int] = {}
    next_id = max_tag_id + 1
    for name in award_names:
        tag_id_by_name[name] = next_id
        next_id += 1
    for name in source_names:
        tag_id_by_name[name] = next_id
        next_id += 1

    # 4. 追加 categories 行
    for name in award_names:
        rows.append([str(tag_id_by_name[name]), name, "award", 0])
    for name in source_names:
        rows.append([str(tag_id_by_name[name]), name, "source_material", 0])

    with open(TAG_CATEGORIES, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)

    # 5. 写 websearch-scores.csv（score=1.0 = 有；没有不写）
    score_rows = []
    for tt in sorted(progress):
        entry = progress[tt]
        for name in entry.get("awards", []):
            name = name.strip()
            if name in tag_id_by_name:
                score_rows.append([tt, tag_id_by_name[name], "1.0"])
        for tag_id in entry.get("sources", []):
            name = next((t.tag_name for t in source_target.tags
                         if t.tag_id == tag_id), None)
            if name and name in tag_id_by_name:
                score_rows.append([tt, tag_id_by_name[name], "1.0"])

    with open(WEBSEARCH_SCORES, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["movieId", "tagId", "relevance"])
        writer.writerows(score_rows)

    print(f"tag-categories.csv：追加获奖 {len(award_names)} 条、"
          f"素材来源 {len(source_names)} 条（tagId {max_tag_id + 1} 起）")
    print(f"websearch-scores.csv：{len(score_rows)} 行")


if __name__ == "__main__":
    main()
