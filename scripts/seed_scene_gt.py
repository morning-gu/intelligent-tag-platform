"""场景级种子 GT 预标脚本（一次性工具，不进平台代码）。

为场景级闭环评测（scene-closed-eval）生成**人工复核用**的 GT 草稿：
逐片读 `data/<tt>/content.json` 的场景（description + dialogues），对
每个场景调一次 LLM，从标签库 `docs/tags/movietags-gyt360-scene.xlsx`
的 53 个 scene 粒度标签（情节事件 + 名场面类型两目录）里提名候选，
产出四列草稿 CSV 供人工逐行复核删改（relevance 恒 1.0——预标只回
答「哪些标签可能成立」，分值语义由人工复核定夺）。

产出（写 `--output` 所在目录，默认 `data/MovieTags/gt/`）：
- `scene-seed-draft.csv`：四列 `movieId,sceneId,tagId,relevance`
  （表头与 `tagplatform.services.eval.dataset.SCENE_GT_HEADER` 同一
  常量，落盘即可被 `scan_scene_datasets` 识别为场景数据集）；
- `.scene-gt-notes.json`：并行理由清单 `{tt: {title, scenes:
  {scene_id: [{tag_id, tag_name, reason}]}}}`，LLM 提名理由供人工
  复核参考（CSV 只有 id，复核时对着这份看）；
- `.scene-gt-progress.json`：断点续跑缓存，与 notes 同结构、同一次
  落盘写出——重跑按 scene 粒度跳过已完成场景，只补缺失的。

用法（仓库根目录）：

    PYTHONPATH=src .venv/bin/python scripts/seed_scene_gt.py \
        --root data/MovieTags \
        --library docs/tags/movietags-gyt360-scene.xlsx \
        --movies tt0047396,tt0049730

    # 降级冒烟：只渲染 prompt 不调 LLM（验证 CLI/解析/库加载/写路径）
    PYTHONPATH=src .venv/bin/python scripts/seed_scene_gt.py \
        --root data/MovieTags --movies tt0047396 --dry-run

与平台生成链路的差异（GT 与系统产出不得同源）：
- **不走平台打标链路**——不进 closed/generation 流水线，不复用平台
  prompt/解析器（本脚本自带独立的提名 prompt 与 JSON 解析），真值
  生成与被测系统产出完全隔离，评测才有效度；
- LLM 输出 JSON 解析失败重试 ≤2 次，重试仍失败的场景不写入（重跑
  断点续跑会重试该场景）；LLM 把标签名写进 tag_id 的常见错位按名
  称回查兜底，回查不到的提名丢弃并告警；
- 路径全部相对仓库根（脚本位置的上级）解析，不依赖运行时 cwd。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "src"))

from tagplatform.capabilities.llm.client import make_llm_client
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.eval.dataset import SCENE_GT_HEADER
from tagplatform.settings import Settings

# ---------------------------------------------------------------- 常量

# 默认路径均相对仓库根；--output 相对 --root
DEFAULT_ROOT = "data/MovieTags"
DEFAULT_LIBRARY = "docs/tags/movietags-gyt360-scene.xlsx"
DEFAULT_OUTPUT = "gt/scene-seed-draft.csv"

# scene 粒度（标签库 applicable_scope=scene）之外的标签不进候选清单
SCENE_SCOPE = "scene"

# prompt 截断预算（防止超长场景撑爆上下文；GT 预标只需要足够辨别的证据）
DESC_MAX_CHARS = 1500
SUMMARY_MAX_CHARS = 400
DIALOGUE_MAX_CHARS = 1200
DIALOGUE_MAX_LINES = 40

# 解析失败重试：首次 + 至多 2 次重试（brief 口径）
PARSE_RETRIES = 2

RETRY_HINT = (
    "\n\n上一次输出无法解析为合法 JSON。请严格按「输出格式」重新输出："
    '只输出一个 JSON 对象，形如 {"tags": [{"tag_id": "清单中的 tag_id",'
    ' "reason": "一句理由"}]}，不要包含 markdown 代码块或任何解释文字。'
)


def main() -> None:
    args = _parse_args()
    settings = Settings()
    llm = make_llm_client(settings)

    library = _load_library(args.library)
    candidates = _scene_candidates(library)
    if not candidates:
        sys.exit(f"标签库没有 scene 粒度标签：{args.library}")
    tag_by_id = {tag.tag_id: tag for tag in candidates}
    tag_by_name = {tag.tag_name: tag for tag in candidates}

    movies = _resolve_movies(args.root, args.movies)
    progress = _load_progress(args.progress_path)
    done_movies: list[str] = []
    total_picks = 0
    prompt_printed = False
    for index, (tt, title) in enumerate(movies, 1):
        print(f"[{index}/{len(movies)}] {tt} {title}", flush=True)
        scenes = DatasetReader(args.root).load(tt).content.scenes
        scenes = [s for s in scenes if s.description or s.dialogues]
        if not scenes:
            print("  无可用场景（描述与台词均空），跳过")
            continue
        entry = progress.setdefault(tt, {"title": title, "scenes": {}})
        for scene in scenes:
            if scene.scene_id in entry["scenes"]:
                continue  # 断点续跑：已完成场景跳过
            prompt = build_scene_prompt(
                title, scene, candidates, library,
                summary=_movie_summary(args.root, tt))
            if args.dry_run:
                if not prompt_printed:
                    print(f"--- 首场景 prompt（{len(prompt)} 字）---")
                    print(prompt)
                    prompt_printed = True
                continue  # 只渲染，不调 LLM、不写进度
            try:
                picks = ask_llm(llm, prompt, tag_by_id, tag_by_name)
            except Exception as exc:  # noqa: BLE001
                print(f"  场景 {scene.scene_id} 预标失败: {str(exc)[:120]}")
                continue  # 不写入 → 重跑重试该场景
            entry["scenes"][scene.scene_id] = picks
            total_picks += len(picks)
            _save_progress(args.progress_path, progress)
        done_movies.append(tt)
        print(f"  场景 {len(entry['scenes'])}/{len(scenes)} 已预标")

    if args.dry_run:
        print(f"\n[dry-run] 候选清单 {len(candidates)} 个；不调 LLM。")
    else:
        print(f"\n完成 {len(done_movies)}/{len(movies)} 部；本次新增提名 "
              f"{total_picks} 条（失败场景重跑会补）。")
    write_outputs(args.output_path, args.notes_path, progress)
    print(f"草稿 CSV: {args.output_path}")
    print(f"理由清单: {args.notes_path}")
    print(f"进度缓存: {args.progress_path}")


# ---------------------------------------------------------------- 参数与路径

def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="场景级 GT 的 LLM 预标（人工复核工作流的输入）")
    parser.add_argument("--root", default=DEFAULT_ROOT,
                        help=f"数据集根（默认 {DEFAULT_ROOT}，相对仓库根）")
    parser.add_argument("--library", default=DEFAULT_LIBRARY,
                        help=f"标签库 xlsx（默认 {DEFAULT_LIBRARY}，相对仓库根）")
    parser.add_argument("--movies", required=True,
                        help="逗号分隔的影片 id（如 tt0047396,tt0049730）")
    parser.add_argument("--output", default=DEFAULT_OUTPUT,
                        help=f"草稿 CSV 路径（默认 {DEFAULT_OUTPUT}，相对 --root）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只渲染 prompt 不调 LLM（降级冒烟；产物只含既有进度）")
    args = parser.parse_args()

    args.root = str(_resolve(Path(args.root)))
    args.library = str(_resolve(Path(args.library)))
    args.output_path = _resolve(Path(args.output)
                                if Path(args.output).is_absolute()
                                else Path(args.root) / args.output)
    args.output_path.parent.mkdir(parents=True, exist_ok=True)
    args.notes_path = args.output_path.with_name(".scene-gt-notes.json")
    args.progress_path = args.output_path.with_name(".scene-gt-progress.json")
    return args


def _resolve(path: Path) -> Path:
    return path if path.is_absolute() else (_REPO_ROOT / path).resolve()


def _load_library(path: str):
    from tagplatform.services.tags.library_xlsx import library_from_xlsx
    data = Path(path).read_bytes()
    return library_from_xlsx(data)


def _scene_candidates(library) -> list:
    """全库标签里筛 scene 粒度标签（挂载粒度沿父链回退判定）。"""
    return [tag for tag in library.tags()
            if library.scope_of_tag(tag.tag_id) == SCENE_SCOPE]


def _resolve_movies(root: str, raw: str) -> list[tuple[str, str]]:
    movies: list[tuple[str, str]] = []
    seen: set[str] = set()
    for tt in [part.strip() for part in raw.split(",") if part.strip()]:
        if tt in seen:
            continue
        seen.add(tt)
        path = Path(root) / "data" / tt / "content.json"
        if not path.is_file():
            sys.exit(f"影片内容不存在：{path}")
        try:
            title = json.loads(path.read_text(encoding="utf-8")).get(
                "asset", {}).get("title") or tt
        except (OSError, ValueError):
            title = tt
        movies.append((tt, str(title)))
    return movies


def _movie_summary(root: str, tt: str) -> str:
    """整片剧情摘要（场景判定的背景上下文；读不出为空串）。"""
    try:
        content = DatasetReader(root).load(tt).content
        return _clip(content.summary, SUMMARY_MAX_CHARS)
    except (OSError, ValueError):
        return ""


# ---------------------------------------------------------------- prompt

def build_scene_prompt(title: str, scene, candidates, library,
                       summary: str) -> str:
    """单场景提名 prompt：判定要求 + 目录描述 + 全量候选标签表 + 场景证据。"""
    lines = [
        "你是影视标签专家。下面给出一个电影场景（描述 + 台词摘录）与候选"
        "场景级标签清单，请判断该场景突出体现了哪些候选标签。",
        "",
        "## 判定要求",
        "- 只提名有把握的高光标签：场景内容必须明确支撑该标签，宁缺勿滥；",
        "- 每个被提名的标签给一句简短理由（不超过 40 字，引用场景中的关键证据）；",
        "- 只能从候选清单里选，tag_id 必须逐字来自清单；",
        "- 普通场景可能一个标签都不提名，tags 为空列表也是合法输出。",
        "",
        "## 候选标签清单（场景级，共 %d 个）" % len(candidates),
    ]
    # 目录描述 + 候选表按目录分组（复核时对照库口径）
    by_dir: dict[str, list] = {}
    for tag in candidates:
        by_dir.setdefault(tag.dir_id, []).append(tag)
    for dir_id, tags in by_dir.items():
        directory = library.directory(dir_id)
        lines.append(f"### 目录：{directory.dir_name if directory else dir_id}")
        if directory and directory.description:
            lines.append(f"目录描述：{directory.description.strip()}")
        lines.append("| tag_id | 标签名 | 描述 |")
        lines.append("| --- | --- | --- |")
        for tag in tags:
            lines.append(f"| {tag.tag_id} | {tag.tag_name} | "
                         f"{(tag.description or '').strip()} |")
        lines.append("")

    lines.append("## 影片背景")
    lines.append(f"《{title}》")
    if summary:
        lines.append(f"剧情摘要：{summary}")
    lines.append("")
    lines.append(f"## 当前场景 {scene.scene_id}")
    description = _clip(scene.description, DESC_MAX_CHARS)
    lines.append(f"【场景描述】{description or '（无）'}")
    dialogue_lines = _dialogue_excerpt(scene.dialogues)
    if dialogue_lines:
        lines.append(f"【台词摘录】（{len(dialogue_lines)} 条）")
        lines.extend(dialogue_lines)
    else:
        lines.append("【台词摘录】（无）")
    lines.append("")
    lines.append("## 输出格式")
    lines.append('输出 JSON 对象（不要输出其他文本）：')
    lines.append('{"tags": [{"tag_id": "清单中的 tag_id", "reason": "一句理由"}]}')
    return "\n".join(lines)


def _clip(text: str | None, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _dialogue_excerpt(dialogues) -> list[str]:
    lines: list[str] = []
    total = 0
    for dialogue in dialogues:
        speaker = dialogue.speaker_name or dialogue.speaker or "?"
        text = _clip(dialogue.text, 120)
        if not text:
            continue
        line = f"- {speaker}: {text}"
        total += len(line)
        if len(lines) >= DIALOGUE_MAX_LINES or total > DIALOGUE_MAX_CHARS:
            break
        lines.append(line)
    return lines


# ---------------------------------------------------------------- LLM 调用与解析

def ask_llm(llm, prompt: str, tag_by_id, tag_by_name) -> list[dict]:
    """单场景提名：LLM 调用 + 解析，解析失败重试至多 PARSE_RETRIES 次。"""
    last_raw = ""
    for attempt in range(1 + PARSE_RETRIES):
        text = prompt if attempt == 0 else prompt + RETRY_HINT
        resp = llm.complete([{"role": "user", "content": text}],
                            "scene-gt-seed")
        if not resp.ok:
            raise RuntimeError(f"LLM 调用失败: {str(resp.raw.get('error'))[:120]}")
        try:
            return parse_nominations(resp.content, tag_by_id, tag_by_name)
        except ValueError as exc:
            last_raw = resp.content or ""
            print(f"  解析失败(第{attempt + 1}次): {str(exc)[:100]}")
    raise RuntimeError(f"重试后仍解析失败；原始输出前 200 字：{last_raw[:200]}")


def parse_nominations(content: str, tag_by_id, tag_by_name) -> list[dict]:
    """LLM 输出 → [{tag_id, tag_name, reason}]；结构不符抛 ValueError。

    容错：markdown 围栏 / 前后杂文本（取首个 { 到末个 }）；模型把标签名
    写进 tag_id 时按名称回查兜底（近重名错位是该模型已观测的错法）；
    未知 tag_id 的提名丢弃（宁缺勿错——GT 里不能出现库外标签）。
    """
    data = _load_json_object(content)
    rows = data.get("tags") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("缺少 tags 数组")
    picks: list[dict] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        raw_id = str(row.get("tag_id") or "").strip()
        reason = str(row.get("reason") or "").strip()
        tag = tag_by_id.get(raw_id) or tag_by_name.get(raw_id)
        if tag is None:
            print(f"  提名丢弃(第{index + 1}条)：tag_id 不在候选清单：{raw_id!r}")
            continue
        if tag.tag_id in seen:
            continue
        seen.add(tag.tag_id)
        picks.append({"tag_id": tag.tag_id, "tag_name": tag.tag_name,
                      "reason": reason})
    return picks


def _load_json_object(content: str) -> dict:
    text = (content or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
        text = text.strip()
    try:
        data = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("输出中没有 JSON 对象")
        data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("顶层不是 JSON 对象")
    return data


# ---------------------------------------------------------------- 进度与落盘

def _load_progress(path: Path) -> dict:
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def _save_progress(path: Path, progress: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(progress, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(path)


def write_outputs(csv_path: Path, notes_path: Path, progress: dict) -> None:
    """重写草稿 CSV（四列，表头与场景 gt 读入口同一常量）与理由清单。

    幂等整体重写：每次跑完（或 dry-run）按当前进度重出两份产物，部分
    完成（中途断掉）的进度也能得到一份已完成的草稿供先行复核。
    """
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(SCENE_GT_HEADER)
        for tt in sorted(progress):
            scenes = progress[tt].get("scenes", {})
            for scene_id in sorted(scenes):
                for pick in scenes[scene_id]:
                    writer.writerow([tt, scene_id, pick["tag_id"], "1.0"])
    notes_path.write_text(json.dumps(progress, ensure_ascii=False, indent=1),
                          encoding="utf-8")


if __name__ == "__main__":
    main()
