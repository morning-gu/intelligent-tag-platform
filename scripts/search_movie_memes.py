"""用博查或百度千帆为一部影片找热梗热词，DeepSeek 和逐步操作的 Codex 共用搜索会话。"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from string import Template
from typing import Annotated, Literal, get_args

from dotenv import load_dotenv
from filelock import FileLock, Timeout
from pydantic import AfterValidator, BaseModel, Field, TypeAdapter

from tagplatform.capabilities.tools import build_baidu_search_tool, build_bocha_search_tool
from tagplatform.settings import get_settings

MODEL = "deepseek-v4.1-flash"
DEFAULT_BUDGET = 10
# 动作或交稿字段变化时递增，旧目录的记录不再续跑。
PROTOCOL = 3
PROMPTS = Path(__file__).with_name("prompts") / "movie_memes"
NonEmptyText = Annotated[str, Field(pattern=r"\S")]
Category = Literal["film_derived", "generic"]
CATEGORIES = get_args(Category)
Source = Literal["community", "weibo", "all"]
SOURCES = get_args(Source)
SOURCE_SITES = {"community": ("bilibili.com", "douban.com"), "weibo": ("weibo.com",)}
SearchProvider = Literal["bocha", "qianfan"]
SEARCH_PROVIDERS = get_args(SearchProvider)


def _plain_term(value: str) -> str:
    if re.search(r"[（）()【】\[\]]", value):
        raise ValueError("term 只写叫法本身，不加括号说明，说明放进 hint")
    return value


Term = Annotated[NonEmptyText, AfterValidator(_plain_term)]


class Record(BaseModel, extra="forbid"):
    pass


# 字段说明会原样渲染进 system 提示词，修改时同时检查提示词的读法。
class Query(Record):
    category: Category = Field(description="这次搜索服务哪类候选，film_derived 或 generic")
    source: Source = Field(
        description="搜索范围：community 限 B 站和豆瓣，适合捞影迷玩梗、二创和社区讨论；"
                    "weibo 限微博，适合看超话、热搜话题和网友实时吐槽；all 为全网搜索，适合补充或兜底")
    lead: NonEmptyText = Field(
        description="要查证的候选或线索：写具体梗、一句话人物处境，或写“摸底本片热梗/外号/名场面”做广搜")
    why: NonEmptyText = Field(description="一两句话写想确认什么，以及结合已有结果为什么这样查")
    query: NonEmptyText = Field(description="发给网页搜索工具的关键词")


class Evidence(Record):
    url: NonEmptyText = Field(description="逐字照抄工具结果里的网址")
    title: NonEmptyText = Field(description="逐字照抄该网页的标题")
    quotation: NonEmptyText = Field(description="从该网页的 summary 或 snippet 逐字摘一小段")


class Candidate(Record):
    term: Term = Field(description="观众会直接说出口的叫法或一句流行句式，只写一个，不加括号说明")
    hint: NonEmptyText = Field(description="十几个字说明这条梗指什么，和标签一起展示")
    category: Category = Field(
        description="film_derived 表示从本片传出的外号、称呼、台词或句式；"
                    "generic 表示片外早已流行、能说中本片人物处境的网络说法")
    scope: Literal["this_film", "prequel", "series"] = Field(
        description="film_link 所落的作品。this_film 表示本片情节；"
                    "prequel 表示前作情节或前作已传开的梗，本片沿用或呼应；series 表示整个系列或原著设定")
    film_link: NonEmptyText = Field(description="落到哪段剧情、哪个人物或哪个看点")
    usage_claim: NonEmptyText = Field(
        description="网页呈现的具体玩法或片外用法：二创、改写、表情包、评论区/弹幕高频玩梗或片外挪用都算，写清谁怎么用，必要时写出梗的原话")
    confidence: Literal["corroborated", "weak"] = Field(
        description="corroborated 表示工具结果里既能看到它和本片的对应，也能看到具体玩梗、二创或片外挪用（纯剧情复述、纯正经影评和纯台词摘抄不算）；"
                    "weak 表示只看到其中一侧，另一侧凭先验知识补上，并在 usage_claim 里注明缺哪一侧")
    evidence: list[Evidence] = Field(min_length=1, description="支撑本条的网页，至少一项，每项含以下字段")


class Submission(Record):
    candidates: list[Candidate] = Field(max_length=8)


ACTION = TypeAdapter(Query | Submission)


def field_guide(model: type[BaseModel], indent: str = "") -> str:
    lines = []
    for name, field in model.model_fields.items():
        if not field.description:
            raise ValueError(f"{model.__name__}.{name} 缺少字段说明")
        lines.append(f"{indent}- {name}：{field.description}")
        nested = get_args(field.annotation)
        if nested and isinstance(nested[0], type) and issubclass(nested[0], BaseModel):
            lines.append(field_guide(nested[0], indent + "  "))
    return "\n".join(lines)


def initial_messages(film: str, budget: int) -> list[dict]:
    """system 不含本轮参数，换片时可复用前缀缓存。"""
    values = {
        "film": film, "budget": budget,
        "query_fields": field_guide(Query), "candidate_fields": field_guide(Candidate),
    }
    messages = []
    for role in ("system", "user"):
        # 统一换行，避免不同检出方式让同一提示词出现不同字节。
        text = (PROMPTS / f"{role}.txt").read_text(encoding="utf-8").replace("\r\n", "\n").strip()
        messages.append({"role": role, "content": Template(text).substitute(values)})
    return messages


def write_json(path: Path, value: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def message(role: str, payload: dict) -> dict:
    return {"role": role, "content": json.dumps(payload, ensure_ascii=False)}


class SearchSession:
    def __init__(
        self, folder: Path, arm: str, film: str | None, budget: int | None,
        provider: SearchProvider | None = None,
    ):
        self.folder = folder
        self.provider = provider or "bocha"
        self.path = folder / "trace.json"
        if self.path.exists():
            self.trace = json.loads(self.path.read_text(encoding="utf-8"))
            if self.trace.get("protocol") != PROTOCOL:
                raise ValueError("该目录保存了早期协议的实验记录，请为新实验另选目录")
            self.provider = self.trace.get("provider", "bocha")
            if provider is not None and provider != self.provider:
                raise ValueError("该目录已有其他实验配置（provider），请核对目录")
            for key, value in (("arm", arm), ("film", film), ("budget", budget)):
                if value is not None and self.trace.get(key) != value:
                    raise ValueError(f"该目录已有其他实验配置（{key}），请核对目录")
        else:
            if not film or not film.strip():
                raise ValueError("新实验需要用 --film 指定影片")
            budget = DEFAULT_BUDGET if budget is None else budget
            if budget < 1:
                raise ValueError("搜索额度必须为正整数")
            self.trace = {
                "protocol": PROTOCOL, "arm": arm, "film": film, "budget": budget,
                "provider": self.provider,
                "remaining_searches": budget, "searches_by_category": dict.fromkeys(CATEGORIES, 0),
                "requested_model": MODEL if arm == "deepseek" else arm,
                "reported_models": [], "stop_reason": None, "messages": initial_messages(film, budget),
            }
            self.save()
        self.messages = self.trace["messages"]

    def save(self) -> None:
        write_json(self.path, self.trace)

    def candidates(self) -> dict:
        result = json.loads(self.messages[-1]["content"])
        # trace 先于导出文件写入。若上次中断在两次写入之间，恢复时补齐。
        write_json(self.folder / "candidates.json", result)
        return result

    def advance(self, action: Query | Submission) -> dict:
        if self.trace["stop_reason"]:
            if isinstance(action, Submission) and action.model_dump() == json.loads(self.messages[-1]["content"]):
                return self.candidates()
            raise ValueError("本轮搜索已结束")
        remaining = self.trace["remaining_searches"]
        if isinstance(action, Submission):
            seen = self.seen_urls()
            missing = [ev.url for cand in action.candidates for ev in cand.evidence if ev.url not in seen]
            if missing:
                raise ValueError(f"evidence.url 必须逐字出自本轮网页搜索结果，未见网址：{missing[0]}")
            self.messages.append(message("assistant", action.model_dump()))
            self.trace["stop_reason"] = "model_stopped" if remaining else "budget_reached"
            self.save()
            return self.candidates()
        if remaining == 0:
            raise ValueError("搜索额度已用完，请提交最终 candidates JSON")

        query = action.query.strip()
        sites = SOURCE_SITES.get(action.source, ())
        params = {"query": query, "max_results": 8}
        settings = get_settings()
        if self.provider == "qianfan":
            tool = build_baidu_search_tool(settings)
            if sites:
                params["sites"] = list(sites)
        else:
            tool = build_bocha_search_tool(settings)
            params.update(mode="web", summary=True)
            if sites:
                params["include"] = "|".join(sites)
        remaining -= 1
        counts = self.trace["searches_by_category"]
        counts[action.category] += 1
        reply = {
            "tool": tool.name, "query": query, "ok": False, "items": [],
            "error": "上次搜索中断，此次已计入额度。", "remaining_searches": remaining,
            "searches_by_category": dict(counts),
            "next": ("自行决定继续查询或提交最终 candidates JSON" if remaining
                     else "搜索额度已用完，请输出最终 candidates JSON"),
        }
        # 请求可能在搜索服务扣费后中断。先记本次查询，恢复时沿用剩余额度。
        self.trace["remaining_searches"] = remaining
        self.messages.extend([message("assistant", action.model_dump()), message("user", reply)])
        self.save()
        seen = self.seen_urls()
        result = tool.execute(params)
        reply.update(ok=result.ok, error=result.error, items=[page_item(page, seen) for page in result.items])
        self.messages[-1] = message("user", reply)
        self.save()
        return reply

    def seen_urls(self) -> set[str]:
        urls = set()
        for entry in self.messages[2:]:
            if entry["role"] != "user":
                continue
            try:
                payload = json.loads(entry["content"])
            except ValueError:
                continue
            if isinstance(payload, dict) and isinstance(payload.get("items"), list):
                urls.update(item["url"] for item in payload["items"] if isinstance(item, dict) and item.get("url"))
        return urls


def page_item(page: dict, seen: set[str]) -> dict:
    """压缩一条网页结果。本轮已返回过的网址只留标题和网址，摘要已含的 snippet 不再重复。"""
    url = page["url"]
    if url and url in seen:
        return {"title": page["title"], "url": url, "repeat": True}
    seen.add(url)
    item = {"title": page["title"], "url": url, "summary": page["content"][:1400]}
    snippet = page["snippet"][:650]
    if snippet and snippet not in item["summary"]:
        item["snippet"] = snippet
    item.update({key: page[key] for key in ("website", "date") if page[key]})
    return item


def run_deepseek(session: SearchSession) -> dict:
    from openai import APIError, OpenAI

    load_dotenv()
    settings = get_settings()
    base_url = os.environ.get(settings.llm_base_url_env)
    key = os.environ.get(settings.llm_api_key_env)
    if not base_url or not key:
        raise ValueError(f"请配置 {settings.llm_base_url_env} 和 {settings.llm_api_key_env}")
    with OpenAI(base_url=base_url, api_key=key, timeout=100.0, max_retries=0) as client:
        invalid = 0
        while True:
            parts = []
            models = set(session.trace["reported_models"])
            try:
                with client.chat.completions.create(
                    model=session.trace["requested_model"], messages=session.messages,
                    temperature=0, max_tokens=16000, stream=True,
                    response_format={"type": "json_object"},
                ) as stream:
                    for chunk in stream:
                        if chunk.model:
                            models.add(chunk.model)
                        for choice in chunk.choices:
                            if choice.delta.content:
                                parts.append(choice.delta.content)
            except APIError as exc:
                raise ValueError(f"模型请求失败（{type(exc).__name__}），可在同一目录继续") from exc
            session.trace["reported_models"] = sorted(models)
            content = "".join(parts).strip()
            lines = content.splitlines()
            if len(lines) >= 2 and lines[0] in ("```json", "```") and lines[-1] == "```":
                content = "\n".join(lines[1:-1])
            try:
                action = ACTION.validate_json(content)
                result = session.advance(action)
            except ValueError as exc:
                session.messages.extend([
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": f"请按约定修正 JSON 动作。{exc}"},
                ])
                session.save()
                invalid += 1
                if invalid >= 3:
                    raise ValueError("模型连续三次未提交有效动作，记录已保存") from exc
                continue
            if isinstance(action, Submission):
                return result
            invalid = 0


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
                result = session.advance(Submission.model_validate_json(args.final.read_text(encoding="utf-8-sig")))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Timeout:
        parser.exit(1, "该实验目录正在使用中。\n")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
