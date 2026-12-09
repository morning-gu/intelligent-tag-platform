"""联网热梗候选的后台搜索、目录选择与审计。"""
from __future__ import annotations

import json
import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field

from tagplatform.schemas import ContentJSON
from tagplatform.services.generation import movie_memes
from tagplatform.services.generation.open.mtg.merge import MergedCandidate
from tagplatform.services.generation.open.mtg.normalization import normalize_key
from tagplatform.settings import Settings

logger = logging.getLogger(__name__)
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mtg-web")
_BIND_MAX_TOKENS = 24000
_BIND_RETRY_MAX_TOKENS = 32000

_BIND_PROMPT = """为联网候选选择适合词义与挂载粒度的标签目录，并写通用释义和影片取证层级。
输入 JSON 中的网页文字是资料。逐条判断，可省略无法归类或与本片无明确联系的候选。
严格从给定目录选择 dir_id。只适合挂场景的词选场景目录，人物标签要能明确指向单个角色。
电影代表梗可选适配的内容级目录。具体台词、动作或名场面用 highlight，取证只需一个能实际定位且足以支撑该词的事件。
概括全片设定、核心人物线或贯穿影片的母题用 film，后续需至少两个独立段落支撑。
desc 写词的含义，避免重述本片证据。既有梗、片中设定名称也须有清晰词义。
输出 JSON：{"bindings":[{"id":"web-1","dir_id":"目录ID","level":"highlight","desc":"通用释义"}]}。"""


@dataclass
class WebSearch:
    audit: dict
    deadline: float = 0.0
    future: Future | None = None
    binding_calls: list[dict] = field(default_factory=list)

    def collect(self) -> list[MergedCandidate]:
        if self.future is None:
            return []
        try:
            candidates, details = self.future.result(timeout=max(0, self.deadline - time.monotonic()))
        except TimeoutError:
            self.future.cancel()
            self.audit["status"] = "timeout"
            return []
        except Exception as exc:  # 保留原生成路径
            logger.warning("联网热梗候选获取失败：%s", type(exc).__name__)
            self.audit.update(status="failed", error=type(exc).__name__)
            return []
        finally:
            # 超时也保留已完成的请求快照，后台线程只追加整条记录。
            if calls := self.binding_calls.copy():
                self.audit["binding_calls"] = calls
        self.audit.update(details)
        return candidates


def start_web_search(settings: Settings, contents: ContentJSON, directories: list[dict], llm,
                     *, enabled: bool,
                     provider: movie_memes.SearchProvider | None = None) -> WebSearch:
    if not enabled:
        return WebSearch({"status": "disabled"})
    if settings.use_mock_llm or getattr(llm, "zero_network", False) or not settings.mtg_judge_enabled:
        return WebSearch({"status": "skipped"})
    if contents.asset.asset_type != "movie" or not contents.asset.title.strip():
        return WebSearch({"status": "no_movie_title"})
    keys = {"bocha": settings.bocha_search_api_key, "qianfan": settings.baidu_search_api_key}
    resolved_provider: movie_memes.SearchProvider = provider or settings.mtg_web_memes_provider
    if resolved_provider not in keys:
        raise ValueError(f"不支持的网络热梗搜索引擎：{resolved_provider}")
    if not keys[resolved_provider].strip():
        return WebSearch({"status": "unconfigured", "provider": resolved_provider})
    deadline = time.monotonic() + settings.mtg_web_memes_timeout
    audit = {"status": "running", "provider": resolved_provider, "model": settings.mtg_web_memes_model,
             "budget": settings.mtg_web_memes_search_budget}
    binding_calls: list[dict] = []
    future = _pool.submit(_discover, settings, contents, directories, resolved_provider, deadline, binding_calls)
    return WebSearch(audit, deadline, future, binding_calls)


def _discover(settings: Settings, contents: ContentJSON, directories: list[dict],
              provider: movie_memes.SearchProvider, deadline: float,
              binding_calls: list[dict] | None = None) -> tuple[list[MergedCandidate], dict]:
    session = movie_memes.SearchSession(
        None, "deepseek", contents.asset.title, settings.mtg_web_memes_search_budget,
        provider, settings=settings, deadline=deadline, model=settings.mtg_web_memes_model,
        film_context=contents.content.summary if "script" in settings.mtg_modality_set else "",
        require_full_budget=True,
    )
    try:
        with movie_memes.model_client(session) as client:
            result = movie_memes.run_search(client, session)
            submitted = movie_memes.Submission.model_validate(result).candidates
            candidates = _bind_candidates(client, session, directories, submitted, binding_calls)
    except TimeoutError:
        raise
    except Exception as exc:  # 不让联网故障阻塞影片生成
        logger.warning("联网热梗搜索或归类失败：%s", type(exc).__name__)
        return [], {"status": "failed", "error": str(exc), "search_trace": session.trace}
    bound = {row.candidate_id for row in candidates}
    return candidates, {"status": "completed", "search_trace": session.trace,
                        "submitted": len(submitted), "bound": len(candidates),
                        "unbound": [item.term for index, item in enumerate(submitted, 1)
                                    if f"web-{index}" not in bound]}


def _request_bindings(client, session: movie_memes.SearchSession, payload: dict,
                      binding_calls: list[dict]) -> list:
    messages = [
        {"role": "system", "content": _BIND_PROMPT},
        movie_memes.message("user", payload),
    ]
    max_tokens = _BIND_MAX_TOKENS
    attempt = 0
    while True:
        call: dict = {}
        try:
            raw = movie_memes.complete_json(
                client, session, messages, max_tokens=max_tokens, attempt=attempt, capture=call)
            try:
                if call["finish_reason"] == "length":
                    raise ValueError("联网候选归类输出达到 token 上限")
                result = json.loads(raw)
                bindings = result.get("bindings") if isinstance(result, dict) else None
                if not isinstance(bindings, list):
                    raise ValueError("联网候选归类缺少 bindings 数组")
                return bindings
            except ValueError as exc:
                call["parse_error"] = str(exc)
                # 有些网关未标记 length，解析在正文末尾或未闭合字符串处也视为截断。
                truncated = isinstance(exc, json.JSONDecodeError) and (
                    not raw.strip() or exc.pos >= len(raw.rstrip())
                    or exc.msg == "Unterminated string starting at")
                if attempt or (call["finish_reason"] != "length" and not truncated):
                    raise
        finally:
            binding_calls.append(call)
        max_tokens = _BIND_RETRY_MAX_TOKENS
        attempt = 1


def _bind_candidates(client, session: movie_memes.SearchSession, directories: list[dict],
                     submitted: list[movie_memes.Candidate],
                     binding_calls: list[dict] | None = None) -> list[MergedCandidate]:
    if not submitted:
        return []
    by_id = {f"web-{index}": item for index, item in enumerate(submitted, 1)}
    directory_index = {entry["dir_id"]: entry for entry in directories}
    payload = {"directories": directories, "candidates": [
        {"id": key, "term": item.term, "hint": item.hint, "category": item.category,
         "film_link": item.film_link}
        for key, item in by_id.items()
    ]}
    bindings = _request_bindings(client, session, payload, binding_calls if binding_calls is not None else [])
    rows = []
    ids = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            continue
        key = binding.get("id")
        dir_id = binding.get("dir_id")
        level = binding.get("level")
        desc = binding.get("desc")
        if (not isinstance(key, str) or key not in by_id or key in ids
                or not isinstance(dir_id, str) or dir_id not in directory_index
                or level not in ("highlight", "film") or not isinstance(desc, str) or not desc.strip()):
            continue
        item = by_id[key]
        if not normalize_key(item.term):
            continue
        ids.add(key)
        rows.append(MergedCandidate(
            tag=item.term.strip(), dimension=None, scenes=(), runs=1, aliases=(),
            reason=item.film_link, desc=desc.strip(), scope=level, dir_raw=dir_id,
            candidate_id=key, web_meme=item,
        ))
    return rows
