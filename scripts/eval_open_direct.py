"""全片标签直出基线。复用开放评测请求的影片、文本模态、目录和并发设置。

从仓库根目录运行（去掉 --dry-run 才会请求模型）：
python scripts/eval_open_direct.py --request data/request16.json --count 10 --dry-run
可重复添加 --movie tt0117060 和 --directory 题材类型。数量是每片跨目录总数。
默认写入 data/experiments/direct-时间戳，保留原文、逐条评审和 summary.json。
"""
import argparse
import asyncio
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from tagplatform.api.routers.eval import StartOpenRunRequest
from tagplatform.capabilities.llm.client import make_llm_client
from tagplatform.capabilities.llm.response_json import payload
from tagplatform.capabilities.llm.scheduling import run_sync, scheduler
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.content.rendering import FilmMaterial, messages
from tagplatform.services.eval.dataset import select_movies
from tagplatform.services.eval.open_review import make_review_client, review_async, review_calibre
from tagplatform.services.generation.open.render import render_directories, target_directories
from tagplatform.services.tags.library_xlsx import library_from_xlsx
from tagplatform.settings import get_settings


def prompt(content, modalities, dirs, count):
    text = FilmMaterial.build(content, modalities).text
    return messages(
        "请根据影片材料，为整部影片生成能概括其内容和特点的中文标签。",
        f"{text}\n\n{render_directories(dirs)}\n\n"
        f"请从上述目录中选择合适的目录，共给出 {count} 个标签。"
        "每个标签按以下要求填写：\n"
        "- dir_path：所属目录的完整路径。\n"
        "- name：自然、独立可懂的中文词组，通常 2–8 字。保留能区分同类内容的核心限定，去掉本片专有细节。\n"
        "- desc：9–32 字通用释义，说明概念的对象和区别性特征，可跨片使用。\n"
        '只返回 JSON，格式为 {"tags":[{"dir_path":"目录路径","name":"名称","desc":"释义"}]}',
    )


def resolve_dir(key, dirs):
    matches = [d for d in dirs if key in (d.dir_path, d.dir_name)]
    return matches[0] if len(matches) == 1 else None


def parse_tags(raw, dirs, tt):
    obj = payload(raw)
    tags = obj.get("tags") if isinstance(obj, dict) else obj
    if not isinstance(tags, list):
        raise ValueError("缺少标签数组")
    rows, invalid = [], []
    for i, tag in enumerate(tags, 1):
        if not isinstance(tag, dict) or not isinstance(tag.get("name"), str) or not tag["name"].strip():
            invalid.append(i)
            continue
        path = tag.get("dir_path")
        directory = resolve_dir(path.strip(), dirs) if isinstance(path, str) else None
        desc = tag.get("desc")
        rows.append(dict(
            name=tag["name"].strip(), desc=desc.strip() if isinstance(desc, str) else "",
            target_type="content", target_id=tt,
            dir_path=directory.dir_path if directory else None,
            dir_description=directory.description if directory else None,
            submitted_dir=path, position=i,
        ))
    return rows, invalid


def summarize(rows, invalid, count):
    evaluated = sum(bool(r.get("review", {}).get("evaluated")) for r in rows)
    passed = sum(r.get("review", {}).get("pass") is True for r in rows)
    return dict(
        requested=count, returned=len(rows) + len(invalid), tags=len(rows),
        invalid=len(invalid), unknown_dir=sum(not r["dir_path"] for r in rows),
        repeated_names=len(rows) - len({r["name"] for r in rows}),
        evaluated=evaluated, passed=passed,
    )


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


async def evaluate(reader, ids, modalities, dirs, count, generator, reviewer, weights, out):
    async def movie(tt):
        result = {"tt": tt, "tags": [], "invalid_positions": []}
        stage = "material"
        try:
            content = await asyncio.to_thread(reader.load, tt)
            request = prompt(content, modalities, dirs, count)
            stage = "generation"
            # 调度上下文关闭 SDK 自动重试。直接调用一次，不走降级、补生成或筛选。
            reply = await scheduler().call(
                "direct", tt, lambda _: generator.complete_once(request, json_mode=False),
                client=generator, interval=generator.request_interval,
            )
            result.update(raw=reply.content, usage=reply.usage,
                          finish_reason=reply.raw["choices"][0].get("finish_reason"))
            stage = "parse"
            rows, invalid = parse_tags(reply.content, dirs, tt)
            result.update(tags=rows, invalid_positions=invalid)
            if not rows:
                raise ValueError("没有可评审的标签")
            write(out / f"{tt}.json", result)
            stage = "review"
            answers = await review_async(
                reviewer, content, rows, run_id=f"{out.name}:{tt}", modalities=modalities,
                value_weights=weights, trace=result.setdefault("review_trace", {}),
            )
            for row, answer in zip(rows, answers, strict=True):
                row["review"] = answer
        except Exception as exc:
            result["error"] = dict(stage=stage, type=type(exc).__name__, message=str(exc))
        stats = summarize(result["tags"], result["invalid_positions"], count)
        result["stats"] = stats
        write(out / f"{tt}.json", result)
        return dict(**stats, error_stage=result.get("error", {}).get("stage"))

    films = {}

    def collect(tt, stats):
        films[tt] = stats
        print(tt, stats, flush=True)

    await scheduler().map(ids, movie, collect)
    totals = Counter()
    for stats in films.values():
        totals.update({k: v for k, v in stats.items() if k != "error_stage"})
    rate = totals["passed"] / totals["evaluated"] if totals["evaluated"] else None
    failed = sum(bool(s["error_stage"]) for s in films.values())
    exact = sum(s["tags"] == count for s in films.values())
    summary = dict(totals, pass_rate=rate, failed_movies=failed, exact_count_movies=exact, movies=films)
    write(out / "summary.json", summary)
    print(f"数量符合要求 {exact}/{len(films)}，已评审 {totals['evaluated']}/{totals['tags']}")
    print(f"评审通过 {totals['passed']}/{totals['evaluated']}，失败影片 {failed}，结果目录 {out}")
    return int(bool(failed or totals["evaluated"] < totals["tags"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--request", type=Path, required=True, help="开放评测请求 JSON")
    parser.add_argument("--count", type=int, required=True, help="每片总标签数")
    parser.add_argument("--movie", action="append", help="替换请求中的片单，可重复")
    parser.add_argument("--directory", action="append", help="完整目录路径或唯一末级名称，可重复")
    parser.add_argument("--output", type=Path, help="新的输出目录")
    parser.add_argument("--dry-run", action="store_true", help="检查输入并列出目录，不请求模型")
    args = parser.parse_args()
    load_dotenv(".env", override=True)
    settings = get_settings()
    config = StartOpenRunRequest.model_validate_json(args.request.read_text(encoding="utf-8-sig"))
    options = config.start_options()
    modalities = config.modalities or ["script", "dialogue"]
    scopes = config.policy.target_scopes if config.policy else None
    if "video" in modalities or (scopes and set(scopes) != {"content"}):
        parser.error("直出基线仅支持全片级剧本、台词材料")
    if config.web_memes_enabled or config.film_references_enabled:
        parser.error("直出实验不使用网络热梗搜索和相似影片参考，请在请求中关闭")
    if args.count < 1 or options["concurrency"] < 1:
        parser.error("数量和并发度必须为正数")
    reader = DatasetReader(config.dataset_root or settings.dataset_root)
    ids = select_movies(reader.list_assets(), "custom" if args.movie else config.movies.mode,
                        args.movie or config.movies.ids)
    library = library_from_xlsx(Path(config.library_xlsx_path).read_bytes())
    dirs = target_directories(library, options["policy"].dir_ids, ["content"])
    if args.directory:
        selected = []
        for key in args.directory:
            directory = resolve_dir(key, dirs)
            if not directory:
                parser.error(f"目录不存在或有重名，请用 --dry-run 查看完整路径：{key}")
            if directory not in selected:
                selected.append(directory)
        dirs = selected
    if not ids or not dirs:
        parser.error("影片或目标目录为空")
    print(f"{len(ids)} 部影片，每片 {args.count} 个标签，{settings.llm_model}")
    if args.dry_run:
        print(render_directories(dirs))
        for tt in ids:
            print(tt, len(prompt(reader.load(tt), modalities, dirs, args.count)[1]["content"]), "字符")
        return 0

    if settings.use_mock_llm:
        parser.error("请关闭 TAGPLT_USE_MOCK_LLM 后运行直出实验")
    generator = make_llm_client(settings)
    reviewer = make_review_client(settings, generator)
    generator = generator.open_generator
    if reviewer.model == generator.model and not settings.open_eval_review_base_url_env:
        reviewer.base_url_env = generator.base_url_env
        reviewer.inflight_sem = generator.inflight_sem
    for client in (generator, reviewer):
        for key in (client.api_key_env, client.base_url_env):
            if not os.getenv(key):
                parser.error(f"未配置 {key}")
    calibre = review_calibre(settings, generator, reviewer)
    out = args.output or Path("data/experiments") / datetime.now().strftime("direct-%Y%m%d-%H%M%S-%f")
    out.mkdir(parents=True, exist_ok=False)
    write(out / "meta.json", dict(
        model=generator.model, gateway=generator.base_url_env, temperature=generator.temperature,
        review=calibre, review_gateway=reviewer.base_url_env, movies=ids, modalities=modalities,
        dataset_root=config.dataset_root or settings.dataset_root, library=config.library_xlsx_path,
        directories=[d.dir_path for d in dirs], count=args.count, concurrency=options["concurrency"],
    ))
    return run_sync(
        evaluate(reader, ids, modalities, dirs, args.count, generator, reviewer, calibre["weights"], out),
        concurrency=options["concurrency"], run_id=out.name,
    )


if __name__ == "__main__":
    raise SystemExit(main())
