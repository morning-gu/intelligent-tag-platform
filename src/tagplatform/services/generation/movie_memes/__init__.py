"""影片热梗搜索会话，由命令行和开放生成共用。"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from string import Template
from typing import Annotated, Literal, get_args

from dotenv import load_dotenv
from pydantic import AfterValidator, BaseModel, Field, TypeAdapter

from tagplatform.capabilities.tools import build_baidu_search_tool, build_bocha_search_tool
from tagplatform.settings import DEFAULT_WEB_MEME_SEARCH_BUDGET as DEFAULT_BUDGET
from tagplatform.settings import Settings, get_settings

MODEL = "deepseek-v4.1-flash"
# 动作或交稿字段变化时递增。已结束的 v3 目录仍可恢复导出。
PROTOCOL = 4
PROMPTS = Path(__file__).parent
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


class EvidenceReference(Record, extra="ignore"):
    # 接受旧交稿的附带字段，实际证据从工具记录读取。
    url: NonEmptyText = Field(description="本轮工具返回的网页网址。标题和材料由程序回填")


class Evidence(Record):
    url: NonEmptyText
    title: NonEmptyText
    quotation: NonEmptyText


class CandidateFields(Record):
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


class CandidateDraft(CandidateFields):
    evidence: list[EvidenceReference] = Field(min_length=1, description="列出实际支撑本条用法的网页，至少一项")


class Candidate(CandidateFields):
    evidence: list[Evidence] = Field(min_length=1)


class SubmitAction(Record):
    candidates: list[CandidateDraft] = Field(max_length=8)


class Submission(Record):
    candidates: list[Candidate] = Field(max_length=8)


ACTION = TypeAdapter(Query | SubmitAction)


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
        "query_fields": field_guide(Query), "candidate_fields": field_guide(CandidateDraft),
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
        self, folder: Path | None, arm: str, film: str | None, budget: int | None,
        provider: SearchProvider | None = None, *,
        settings: Settings | None = None, deadline: float | None = None,
        model: str = MODEL,
        film_context: str = "", require_full_budget: bool = False,
    ):
        self.folder = folder
        self.settings = settings
        self.deadline = deadline
        self.provider = provider or "bocha"
        self.path = folder / "trace.json" if folder is not None else None
        if self.path is not None and self.path.exists():
            self.trace = json.loads(self.path.read_text(encoding="utf-8"))
            protocol = self.trace.get("protocol")
            if protocol != PROTOCOL and not (protocol == 3 and self.trace.get("stop_reason")):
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
                "requested_model": model if arm == "deepseek" else arm,
                "reported_models": [], "stop_reason": None, "messages": initial_messages(film, budget),
            }
            if require_full_budget:
                self.trace["require_full_budget"] = True
                self.trace["messages"][1]["content"] += "\n本轮须用完搜索额度再交稿。"
            if film_context:
                self.trace["messages"][1]["content"] += "\n\n本片素材线索（仅用于搜索方向）\n" + film_context
            self.save()
        self.messages = self.trace["messages"]

    def save(self) -> None:
        if self.path is not None:
            write_json(self.path, self.trace)

    def request_timeout(self, default: float) -> float:
        if self.deadline is None:
            return default
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("网络热梗搜索超时")
        return min(default, remaining)

    def _resolve_submission(self, action: SubmitAction, rejected: list[dict] | None = None) -> dict:
        pages = self.pages_by_url()
        candidates = []
        invalid = []
        for draft in action.candidates:
            sources = []
            for url in dict.fromkeys(reference.url for reference in draft.evidence):
                page = pages.get(url)
                if page is None:
                    invalid.append({"term": draft.term, "url": url, "reason": "未见网址"})
                    continue
                text = "\n".join(value for field in ("summary", "snippet")
                                 if (value := (page.get(field) or "").strip()))
                if not text:
                    invalid.append({"term": draft.term, "url": url, "reason": "缺少网页摘要或片段"})
                    continue
                sources.append({"url": url, "title": (page.get("title") or "").strip() or url,
                                "quotation": text})
            if sources:
                candidates.append({**draft.model_dump(exclude={"evidence"}), "evidence": sources})
        if invalid and not candidates:
            first = invalid[0]
            raise ValueError(f"{first['term']} 的来源无法核验，{first['reason']}：{first['url']}。"
                             "证据须引用本轮返回的网页")
        if rejected is not None:
            rejected.extend(invalid)
        return {"candidates": candidates}

    def candidates(self, result: dict | None = None) -> dict:
        if result is None:
            saved = json.loads(self.messages[-1]["content"])
            result = (self._resolve_submission(SubmitAction.model_validate(saved))
                      if self.trace["protocol"] == PROTOCOL else saved)
        # trace 先于导出文件写入。若上次中断在两次写入之间，恢复时补齐。
        if self.folder is not None:
            write_json(self.folder / "candidates.json", result)
        return result

    def advance(self, action: Query | SubmitAction) -> dict:
        if self.trace["stop_reason"]:
            if isinstance(action, SubmitAction):
                previous = SubmitAction.model_validate_json(self.messages[-1]["content"])
                if action == previous:
                    return self.candidates()
            raise ValueError("本轮搜索已结束")
        remaining = self.trace["remaining_searches"]
        if isinstance(action, SubmitAction):
            if remaining and self.trace.get("require_full_budget"):
                raise ValueError(f"本轮还需查询 {remaining} 次，请继续搜索不同线索再交稿")
            rejected: list[dict] = []
            resolved = self._resolve_submission(action, rejected)
            if rejected:
                self.trace["rejected_evidence"] = rejected
            self.messages.append(message("assistant", action.model_dump()))
            self.trace["stop_reason"] = "model_stopped" if remaining else "budget_reached"
            self.save()
            return self.candidates(resolved)
        if remaining == 0:
            raise ValueError("搜索额度已用完，请提交最终 candidates JSON")

        query = action.query.strip()
        sites = SOURCE_SITES.get(action.source, ())
        params = {"query": query, "max_results": 8}
        settings = self.settings or get_settings()
        if self.deadline is not None:
            settings = settings.model_copy(update={"http_timeout": self.request_timeout(settings.http_timeout)})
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
        if not remaining:
            next_action = "搜索额度已用完，请输出最终 candidates JSON"
        elif self.trace.get("require_full_budget"):
            next_action = "请继续查询其他线索或补充用法证据"
        else:
            next_action = "自行决定继续查询或提交最终 candidates JSON"
        reply = {
            "tool": tool.name, "query": query, "ok": False, "items": [],
            "error": "上次搜索中断，此次已计入额度。", "remaining_searches": remaining,
            "searches_by_category": dict(counts),
            "next": next_action,
        }
        # 请求可能在搜索服务扣费后中断。先记本次查询，恢复时沿用剩余额度。
        self.trace["remaining_searches"] = remaining
        self.messages.extend([message("assistant", action.model_dump()), message("user", reply)])
        self.save()
        seen = set(self.pages_by_url())
        result = tool.execute(params)
        reply.update(ok=result.ok, error=result.error, items=[page_item(page, seen) for page in result.items])
        self.messages[-1] = message("user", reply)
        self.save()
        return reply

    def pages_by_url(self) -> dict[str, dict]:
        pages = {}
        for entry in self.messages[2:]:
            if entry["role"] != "user":
                continue
            try:
                payload = json.loads(entry["content"])
            except ValueError:
                continue
            if isinstance(payload, dict) and isinstance(payload.get("items"), list):
                for item in payload["items"]:
                    if isinstance(item, dict) and item.get("url") and not item.get("repeat"):
                        pages.setdefault(item["url"], item)
        return pages


def page_item(page: dict, seen: set[str]) -> dict:
    """保留网页摘要和片段，省略已经发送过的网址内容和摘要内重复的片段。"""
    url = page["url"]
    if url and url in seen:
        return {"title": page["title"], "url": url, "repeat": True}
    seen.add(url)
    item = {"title": page["title"], "url": url, "summary": page["content"]}
    snippet = page["snippet"]
    if snippet and snippet not in item["summary"]:
        item["snippet"] = snippet
    item.update({key: page[key] for key in ("website", "date") if page[key]})
    return item


def model_client(session: SearchSession):
    from openai import OpenAI

    load_dotenv()
    settings = session.settings or get_settings()
    base_url = os.environ.get(settings.llm_base_url_env)
    key = os.environ.get(settings.llm_api_key_env)
    if not base_url or not key:
        raise ValueError(f"请配置 {settings.llm_base_url_env} 和 {settings.llm_api_key_env}")
    return OpenAI(base_url=base_url, api_key=key,
                  timeout=session.request_timeout(100.0), max_retries=0)


def complete_json(client, session: SearchSession, messages: list[dict], *, max_tokens: int = 16000,
                  attempt: int = 0, capture: dict | None = None) -> str:
    record = {"attempt": attempt, "model": session.trace["requested_model"]}
    session.trace.setdefault("model_calls", []).append(record)
    started = time.perf_counter()
    try:
        content = _complete_json(client, session, messages, max_tokens=max_tokens, capture=capture)
    except Exception as exc:
        record.update(ok=False, error=type(exc).__name__)
        raise
    else:
        record["ok"] = True
        return content
    finally:
        record["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        if capture is not None:
            capture.update(record, max_tokens=max_tokens)


def _complete_json(client, session: SearchSession, messages: list[dict], *, max_tokens: int,
                   capture: dict | None) -> str:
    from openai import APIError

    parts = []
    finish_reason = None
    models = set(session.trace["reported_models"])
    try:
        with client.chat.completions.create(
            model=session.trace["requested_model"], messages=messages,
            timeout=session.request_timeout(100.0), temperature=0,
            max_tokens=max_tokens, stream=True,
            response_format={"type": "json_object"},
        ) as stream:
            for chunk in stream:
                if chunk.model:
                    models.add(chunk.model)
                for choice in chunk.choices:
                    if choice.delta.content:
                        parts.append(choice.delta.content)
                    if capture is not None and choice.finish_reason is not None:
                        finish_reason = choice.finish_reason
                session.request_timeout(100.0)
    except APIError as exc:
        raise ValueError(f"模型请求失败（{type(exc).__name__}）") from exc
    finally:
        raw = "".join(parts)
        if capture is not None:
            capture.update(raw=raw, finish_reason=finish_reason)
    session.trace["reported_models"] = sorted(models)
    content = raw.strip()
    lines = content.splitlines()
    if len(lines) >= 2 and lines[0] in ("```json", "```") and lines[-1] == "```":
        return "\n".join(lines[1:-1])
    return content


def run_deepseek(session: SearchSession) -> dict:
    with model_client(session) as client:
        return run_search(client, session)


def run_search(client, session: SearchSession) -> dict:
    invalid = 0
    while True:
        content = complete_json(client, session, session.messages, attempt=invalid)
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
        if isinstance(action, SubmitAction):
            return result
        invalid = 0
