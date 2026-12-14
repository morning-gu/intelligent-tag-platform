"""独立预算的多轮搜索。只有工具回执使用 JSON 动态输入。"""
from dataclasses import dataclass
import json
from time import monotonic

from tagplatform.capabilities.prompts.open_generation import WEB_SEARCH_ACTION_RETRY_HINT
from tagplatform.capabilities.tools import build_baidu_search_tool, build_bocha_search_tool
from tagplatform.services.content.rendering import messages
from ..calls import complete
from ..parse import clean, parse_unified_tags

SITES = {"community": ["bilibili.com", "douban.com"], "weibo": ["weibo.com"], "all": []}


def search(settings, provider, source, query, remaining_time):
    opts = settings.model_copy(update={"http_timeout": min(settings.http_timeout, remaining_time)})
    params = {"query": query, "max_results": 8}
    sites = SITES[source]
    if provider == "qianfan":
        tool = build_baidu_search_tool(opts)
        if sites:
            params["sites"] = sites
    else:
        tool = build_bocha_search_tool(opts)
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
        row.update(site=page.get("website"), date=page.get("date"),
                   snippet=page.get("snippet") or page.get("content"))
    return {k: v for k, v in row.items() if v}


@dataclass
class SearchSession:
    spec: object
    settings: object
    client: object
    deadline: float
    audit: dict

    def remaining_time(self):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def ask(self, stage, history, attempt=0):
        self.remaining_time()
        raw = complete(self.spec, self.client, stage, history.copy(), self.audit, attempt=attempt)
        self.remaining_time()
        return raw

    def run(self, stage, system, user):
        film = self.spec.content
        summary = film.content.summary.strip() if "script" in self.settings.mtg_modality_set else ""
        remaining = self.audit["budget"]
        initial = user.format(film_title=film.asset.title.strip(), budget=remaining,
                              optional_film_summary_bullet=f"- 剧情梗概（仅作搜索方向线索）：{summary}" if summary else "")
        history = messages(system, initial.strip())
        trace = self.audit["trace"] = dict(initial=initial, turns=[])
        seen = set()
        retry = 0
        while True:
            raw = self.ask(stage, history, retry)
            record = {"raw": raw}
            trace["turns"].append(record)
            history.append(dict(role="assistant", content=raw))
            try:
                action = json.loads(raw)
                if not isinstance(action, dict):
                    raise ValueError("需要单个动作对象")
                if set(action) == {"tags"}:
                    rows = parse_unified_tags(raw, derived=stage == "web_derived")[:6]
                    self.audit["submitted"] = len(rows)
                    return rows
                if not remaining:
                    raise ValueError("搜索额度已用完，请直接交稿")
                if (set(action) != {"source", "why", "query"} or clean(action["source"]) not in SITES
                        or not clean(action["query"]) or not clean(action["why"])):
                    raise ValueError("须填写 source、why、query")
            except ValueError as exc:
                record["error"] = str(exc)
                if retry:
                    raise
                history.append(dict(role="user", content=WEB_SEARCH_ACTION_RETRY_HINT.format(error=exc)))
                retry = 1
                continue
            retry = 0
            remaining -= 1
            record.update(action=action, remaining=remaining)
            result = search(self.settings, self.spec.policy.web_memes_provider, action["source"].strip(),
                            action["query"], self.remaining_time())
            reply = dict(query=action["query"], status="success" if result.ok else "failed",
                         remaining=remaining, results=[page_item(p, seen) for p in result.items[:8]],
                         next="线索充分可交稿，否则继续搜索" if remaining else "搜索额度已用完，请直接交稿")
            if result.error:
                reply["error"] = result.error
            record["reply"] = reply
            history.append(dict(role="user", content=json.dumps(reply, ensure_ascii=False)))
