"""基于原生 OpenAI function calling 的多轮网络热梗搜索会话。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from tagplatform.capabilities.llm import (
    ToolLoopConfig,
    force_tool,
    run_tool_loop_async,
)
from tagplatform.capabilities.llm.scheduling import check_cancelled
from tagplatform.capabilities.prompts.open_generation import (
    WEB_SEARCH_ACTION_RETRY_HINT,
)
from tagplatform.capabilities.tools import (
    FunctionTool,
    ToolRegistry,
    build_baidu_search_tool,
    build_bocha_search_tool,
)
from tagplatform.capabilities.tools.search import MAX_TEXT_CHARS
from tagplatform.services.content.rendering import messages

from ..calls import request_response, request_text
from ..parse import Proposal, clean


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source: Literal["community", "weibo", "all"] = Field(
        description="搜索范围：community（B站、豆瓣）、weibo（微博）或 all（全网）"
    )
    why: str = Field(min_length=1, description="一两句话说明本轮搜索想确认什么")
    query: str = Field(min_length=1, description="发给搜索引擎的关键词")


class DerivedTagItem(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    tag: str = Field(description="观众直接说出口的热梗叫法或流行句式，不加括号说明")
    desc: str = Field(default="", description="9–32 字清晰释义，解释这条梗本身的含义与用法")
    dir: str = Field(default="热梗", description='固定填 "热梗"')
    scenes: list[str] = Field(default_factory=list, description="固定填空数组 []")
    reason: str = Field(default="", description="说明该梗出自本片哪段剧情、哪个人物或哪个看点")
    level: Literal["content", "scene"] = Field(
        default="content",
        description="取证层级：content（全片）或 scene（具体台词/动作/名场面）",
    )


class DerivedSubmitArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tags: list[DerivedTagItem] = Field(description="最多 6 条影片衍生梗标签，证据不足可为空数组")


class GenericTagItem(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    tag: str = Field(description="通用网络热词本身，不加括号说明")
    desc: str = Field(min_length=1, description="9–32 字词典式通用释义")
    reason: str = Field(min_length=1, description="说明该热词如何对应本片核心剧情、人物处境或典型桥段")


class GenericSubmitArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tags: list[GenericTagItem] = Field(description="最多 6 条通用热梗热词标签，证据不足可为空数组")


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


def _normalize_submissions(stage: str, items: Sequence[BaseModel]) -> list[Submission]:
    result: list[Submission] = []
    for index, model in enumerate(items):
        row = model.model_dump()
        item = Proposal.read(row)
        if not item:
            continue
        if stage == "web_generic" and (not item.desc or not item.reason):
            continue
        level = "scene" if stage == "web_derived" and clean(row.get("level")) == "scene" else "content"
        result.append(Submission(f"{stage}-{index}", item, level))
    return result[:6]


def _turn_trace_entry(turn) -> dict:
    entry: dict = {
        "round": turn.round,
        "phase": turn.phase,
        "tool_choice": turn.tool_choice,
        "raw": turn.response.content or "",
    }
    if turn.tool_calls:
        entry["tool_calls"] = [c.to_openai_dict() for c in turn.tool_calls]
    if turn.executions:
        entry["tool_results"] = [
            {
                "tool_call_id": ex.call_id,
                "tool": ex.name,
                "ok": ex.ok,
                "error_code": ex.error_code or None,
                "error": ex.error or None,
                "content": ex.content,
            }
            for ex in turn.executions
        ]
    if turn.error:
        entry["error"] = turn.error
    return entry


@dataclass
class SearchSession:
    spec: object
    settings: object
    client: object
    audit: dict

    async def ask(self, stage, history, attempt=0, batch=1):
        return await request_text(
            self.spec,
            self.client,
            stage,
            list(history),
            self.audit,
            attempt=attempt,
            batch=batch,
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
        history = messages(system, intro)
        seen: set[str] = set()
        used = 0
        web_results = 0

        async def handle_search(args: Query):
            nonlocal used, web_results
            result = await asyncio.to_thread(
                search,
                self.settings,
                self.spec.policy.web_memes_provider,
                args.source,
                args.query,
            )
            used += 1
            remaining = max(0, budget - used)
            pages = (
                [item for p in result.items[:8] if (item := page_item(p, seen))]
                if result.ok
                else []
            )
            web_results += len(pages)
            reply = {
                "query": args.query,
                "status": "success" if result.ok else "failed",
                "remaining": remaining,
                "results": pages,
                "next": (
                    "线索充分可调用 submit_tags 交稿，否则继续调用 web_search 搜索"
                    if remaining > 0
                    else "搜索额度已用完，请直接调用 submit_tags 交稿"
                ),
            }
            if result.error:
                reply["error"] = result.error
            return reply

        def handle_submit(args: DerivedSubmitArgs | GenericSubmitArgs) -> list[Submission]:
            return _normalize_submissions(stage, args.tags)

        submit_model = DerivedSubmitArgs if stage == "web_derived" else GenericSubmitArgs
        registry = ToolRegistry(
            [
                FunctionTool.from_model(
                    "web_search",
                    "调用网页搜索引擎检索影片热梗与社区讨论，每次提交一条查询，最多返回 8 条结果。",
                    Query,
                    handle_search,
                ),
                FunctionTool.from_model(
                    "submit_tags",
                    "提交最终筛选出的热梗标签候选（最多 6 条），提交后本轮搜索会话结束。",
                    submit_model,
                    handle_submit,
                    formatter=lambda rows: json.dumps(
                        {"status": "accepted", "count": len(rows)}, ensure_ascii=False
                    ),
                ),
            ]
        )

        trace_turns: list[dict] = []
        self.audit["trace"] = {
            "initial": intro,
            "protocol": "native_tool_calling",
            "tools": registry.schemas(),
            "turns": trace_turns,
        }

        async def call_llm(
            messages_arg,
            *,
            tools,
            tool_choice,
            parallel_tool_calls,
            json_mode,
            turn,
            attempt,
        ):
            return await request_response(
                self.spec,
                self.client,
                stage,
                list(messages_arg),
                self.audit,
                batch=turn,
                attempt=attempt,
                json_mode=json_mode,
                tools=tools,
                tool_choice=tool_choice,
                parallel_tool_calls=parallel_tool_calls,
            )

        config = ToolLoopConfig(
            max_rounds=budget + 2,
            max_tool_calls=budget,
            tool_choice="auto",
            parallel_tool_calls=False,
            execute_in_parallel=False,
            terminal_tools=frozenset({"submit_tags"}),
            finalize_tool_choice=force_tool("submit_tags"),
            max_parse_retries=1,
            parse_retry_prompt=lambda exc: WEB_SEARCH_ACTION_RETRY_HINT.format(error=exc),
            budget_exceeded_message="搜索额度已用完，请直接调用 submit_tags 交稿。",
            mixed_terminal_message="本轮已执行搜索，请结合新检索结果后单独调用 submit_tags 交稿。",
        )

        result = await run_tool_loop_async(
            history,
            registry,
            call_llm,
            config,
            should_stop=lambda _turn: used >= budget and web_results == 0,
            on_turn=lambda turn: trace_turns.append(_turn_trace_entry(turn)),
        )

        if result.status == "stopped":
            self.audit.update(submitted=0, used=used, no_web_results=True)
            return []
        if result.status != "completed":
            raise RuntimeError(result.error or "搜索会话缺少交稿")

        submissions: list[Submission] = result.parsed or []
        if not web_results:
            self.audit.update(submitted=0, used=used, no_web_results=True)
            if submissions:
                self.audit["rejected_without_web_results"] = len(submissions)
            return []
        self.audit.update(submitted=len(submissions), used=used)
        return submissions
