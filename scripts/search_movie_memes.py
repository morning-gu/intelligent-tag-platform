"""用博查或百度千帆为一部影片找热梗热词，DeepSeek 和逐步操作的 Codex 共用搜索会话。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from filelock import FileLock, Timeout

from tagplatform.services.generation.movie_memes import (
    CATEGORIES, DEFAULT_BUDGET, SEARCH_PROVIDERS, SOURCES, Query, SearchSession,
    SubmitAction, run_deepseek,
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="本轮、当前模型独用的结果目录")
    parser.add_argument("--film", help="片名，可附原名与年份")
    parser.add_argument("--budget", type=int, help=f"本轮搜索上限，默认 {DEFAULT_BUDGET} 次")
    parser.add_argument("--provider", choices=SEARCH_PROVIDERS, help="网页搜索后端，新实验默认为 bocha")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--run", action="store_true", help="用 DeepSeek 自动运行或续跑")
    group.add_argument("--start", action="store_true", help="返回 Codex 组的提示词和已有对话")
    group.add_argument("--query", help="执行 Codex 提交的一次查询，需同时给出 --category、--source、--lead 和 --why")
    group.add_argument("--final", type=Path, help="提交 Codex 的最终 candidates JSON 文件")
    parser.add_argument("--category", choices=CATEGORIES, help="查询动作的 category")
    parser.add_argument("--source", choices=SOURCES, help="查询动作的 source")
    parser.add_argument("--lead", help="查询动作的 lead")
    parser.add_argument("--why", help="查询动作的 why")
    args = parser.parse_args(argv)
    action_fields = {"category": args.category, "source": args.source, "lead": args.lead, "why": args.why}
    if args.query is not None and None in action_fields.values():
        parser.error("--query 需同时提供 --category、--source、--lead 和 --why")
    if args.query is None and any(value is not None for value in action_fields.values()):
        parser.error("--category、--source、--lead 和 --why 只用于 --query")
    if not (args.start or args.run) and not (args.folder / "trace.json").is_file():
        parser.error("请先用 --start 建立本轮实验")
    try:
        args.folder.mkdir(parents=True, exist_ok=True)
        with FileLock(args.folder / ".lock", timeout=0):
            session = SearchSession(
                args.folder, "deepseek" if args.run else "codex", args.film, args.budget, args.provider,
            )
            if args.start:
                result = session.messages
            elif args.run:
                result = session.candidates() if session.trace["stop_reason"] else run_deepseek(session)
            elif args.query is not None:
                result = session.advance(Query(**action_fields, query=args.query))
            else:
                result = session.advance(SubmitAction.model_validate_json(args.final.read_text(encoding="utf-8-sig")))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Timeout:
        parser.exit(1, "该实验目录正在使用中。\n")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
