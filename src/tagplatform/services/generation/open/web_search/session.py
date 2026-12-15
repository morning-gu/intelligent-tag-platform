"""独立预算的多轮搜索。只有工具回执使用 JSON 动态输入。"""

import asyncio
import json
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from tagplatform.capabilities.llm.response_json import payload
from tagplatform.capabilities.llm.scheduling import check_cancelled
from tagplatform.capabilities.prompts.open_generation import (
    WEB_SEARCH_ACTION_RETRY_HINT,
)
from tagplatform.capabilities.tools import (
    build_baidu_search_tool,
    build_bocha_search_tool,
)
from tagplatform.capabilities.tools.search import MAX_TEXT_CHARS
from tagplatform.services.content.rendering import messages

from ..calls import request_text
from ..parse import Proposal, clean


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source: Literal["community", "weibo", "all"]
    why: str = Field(min_length=1)
    query: str = Field(min_length=1)


SITES = {"community": ["bilibili.com", "douban.com"], "weibo": ["weibo.com"], "all": []}


def search(settings, provider, source, query):
    check_cancelled()
    params = {"query": query, "max_results": 8}
    sites = SITES[source]
    if provider == "qianfan":
        tool = build_baidu_search_tool(settings)
        if sites:
            params["sites"] = sites
    else:
        tool = build_bocha_search_tool(settings)
        params.update(mode="web", summary=True)
        if sites:
            params["include"] = "|".join(sites)
    return tool.execute(params)


def page_item(page, seen):
    url = page.get("url")
    row = dict(title=page.get("title"), url=url)
    if url and url in seen:
        row.update(duplicate=True)
    else:
        seen.add(url)
        # 博查将请求的 summary 放入 content，千帆的 content 则可能是整页正文。
        snippet = clean(page.get("snippet"))
        content = clean(page.get("content"))
        text = (content or snippet) if page.get("source") == "bocha" else (snippet or content)
        row.update(
            site=page.get("website"),
            date=page.get("date"),
            snippet=text[:MAX_TEXT_CHARS],
        )
    return {k: v for k, v in row.items() if v}


@dataclass(frozen=True)
class Submission:
    candidate_id: str
    proposal: Proposal
    level: str


def decode(raw, stage, remaining):
    body = payload(raw)
    if not isinstance(body, dict):
        raise ValueError("动作须为单个对象")
    if set(body) == {"tags"} and isinstance(body["tags"], list):
        result = []
        for index, row in enumerate(body["tags"]):
            item = Proposal.read(row)
            if not item:
                continue
            if stage == "web_generic" and (not item.desc or not item.reason):
                continue
            level = "scene" if stage == "web_derived" and clean(row.get("level")) == "scene" else "content"
            result.append(Submission(f"{stage}-{index}", item, level))
        return result[:6]
    if not remaining:
        raise ValueError("额度已用完，请直接交稿")
    try:
        return Query.model_validate(body)
    except ValueError:
        raise ValueError("请仅填写有效的 source、why、query") from None


@dataclass
class SearchSession:
    spec: object
    settings: object
    client: object
    audit: dict

    async def ask(self, stage, history, attempt=0, batch=1):
        return await request_text(self.spec, self.client, stage, list(history), self.audit,
                                  attempt=attempt, batch=batch)

    async def _action(self, history, stage, remaining):
        for attempt in range(2):
            raw = await self.ask(stage, history, attempt, self.audit["budget"] - remaining + 1)
            entry = dict(raw=raw)
            self.audit["trace"]["turns"].append(entry)
            history.append(dict(role="assistant", content=raw))
            try:
                return decode(raw, stage, remaining), entry
            except ValueError as exc:
                entry["error"] = str(exc)
                if attempt:
                    raise
                history.append(
                    dict(role="user", content=WEB_SEARCH_ACTION_RETRY_HINT.format(error=exc))
                )

    async def run(self, stage, system, user):
        content = self.spec.content
        summary = (
            clean(content.content.summary) if "script" in self.settings.mtg_modality_set else ""
        )
        budget = self.audit["budget"]
        intro = user.format(
            film_title=content.asset.title.strip(),
            budget=budget,
            optional_film_summary_bullet="- 剧情梗概（仅作搜索方向线索）：" + summary
            if summary
            else "",
        ).strip()
        self.audit["trace"] = dict(initial=intro, turns=[])
        history = messages(system, intro)
        seen = set()
        web_results = 0
        for remaining in range(budget, -1, -1):
            action, turn = await self._action(history, stage, remaining)
            if isinstance(action, list):
                used = budget - remaining
                if not web_results:
                    self.audit.update(submitted=0, used=used, no_web_results=True)
                    if action:
                        self.audit["rejected_without_web_results"] = len(action)
                    return []
                self.audit.update(submitted=len(action), used=used)
                return action
            turn["action"] = action.model_dump()
            result = await asyncio.to_thread(search,
                self.settings,
                self.spec.policy.web_memes_provider,
                action.source,
                action.query,
            )
            pages = (
                [item for p in result.items[:8] if (item := page_item(p, seen))]
                if result.ok
                else []
            )
            web_results += len(pages)
            reply = dict(
                query=action.query,
                status="success" if result.ok else "failed",
                remaining=remaining - 1,
                results=pages,
                next="线索充分可交稿，否则继续搜索"
                if remaining > 1
                else "搜索额度已用完，请直接交稿",
            )
            if result.error:
                reply["error"] = result.error
            turn["reply"] = reply
            if remaining == 1 and not web_results:
                self.audit.update(submitted=0, used=budget, no_web_results=True)
                return []
            history.append(dict(role="user", content=json.dumps(reply, ensure_ascii=False)))
        raise RuntimeError("搜索会话缺少交稿")
