"""搜索与逐场生成并行，共享截止时间，各自隔离失败。"""

from concurrent.futures import ThreadPoolExecutor, wait
from copy import deepcopy
from time import monotonic

from tagplatform.capabilities.llm import OpenAIClient

from . import derived, generic
from .session import SearchSession

_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="open-search")


def _client(settings, llm):
    return OpenAIClient(
        model=settings.mtg_web_memes_model,
        base_url_env=settings.llm_base_url_env,
        api_key_env=settings.llm_api_key_env,
        max_tokens=16000,
        temperature=0,
        request_interval=settings.llm_request_interval,
        connect_timeout=settings.llm_connect_timeout,
        read_timeout=settings.llm_read_timeout,
        call_timeout=settings.mtg_web_memes_timeout,
        max_retries=settings.llm_max_retries,
        extra_body=dict(settings.llm_extra_body) if settings.llm_extra_body else None,
        inflight_sem=getattr(llm, "inflight_sem", None),
    )


def _discover(fn, spec, settings, llm, deadline, audit, dirs):
    session = SearchSession(spec, settings, _client(settings, llm), deadline, audit)
    session.remaining_time()
    rows = fn(session, dirs)
    session.remaining_time()
    return rows


class WebSearch:
    def __init__(self, spec, settings, llm, dirs):
        self.deadline = monotonic() + settings.mtg_web_memes_timeout
        self.jobs = {}
        provider = spec.policy.web_memes_provider
        enabled = spec.policy.web_memes_enabled is True
        self.audit = dict(enabled=enabled, provider=provider, model=settings.mtg_web_memes_model)
        keys = {"bocha": settings.bocha_search_api_key, "qianfan": settings.baidu_search_api_key}
        if enabled and provider not in keys:
            raise ValueError(f"不支持的网络热梗搜索引擎：{provider}")
        asset = spec.content.asset
        status = "running"
        if not enabled:
            status = "disabled"
        elif settings.use_mock_llm or getattr(llm, "zero_network", False):
            status = "skipped"
        elif asset.asset_type != "movie" or not asset.title.strip():
            status = "no_movie_title"
        elif not keys[provider].strip():
            status = "unconfigured"
        for name, fn, budget in (
            ("derived", derived.discover, settings.mtg_web_derived_search_budget),
            ("generic", generic.discover, settings.mtg_web_generic_search_budget),
        ):
            state = (
                "no_directories"
                if name == "generic" and not dirs and status == "running"
                else status
            )
            audit = dict(status=state, budget=budget, submitted=0, trace={})
            self.audit[name] = audit
            if state == "running":
                self.jobs[name] = _POOL.submit(
                    _discover, fn, spec, settings, llm, self.deadline, audit, dirs
                )

    def collect(self, dropped):
        if not self.jobs:
            return []
        done, _ = wait(self.jobs.values(), timeout=max(0, self.deadline - monotonic()))
        collected = {"derived": [], "generic": []}
        for name, task in self.jobs.items():
            snapshot = deepcopy(self.audit[name])
            self.audit[name] = snapshot
            if task not in done or isinstance(task.exception(), TimeoutError):
                task.cancel()
                snapshot["status"] = "timeout"
            elif error := task.exception():
                snapshot.update(status="failed", error=type(error).__name__)
            else:
                snapshot["status"] = "completed"
                collected[name] = task.result()
        return resolve_conflicts(collected["generic"], collected["derived"], dropped)


def resolve_conflicts(common, private, dropped):
    kept = {c.tag: c.candidate_id for c in common}
    result = list(common)
    for item in private:
        if item.tag in kept:
            dropped.append(
                dict(
                    stage="web_search",
                    candidate_id=item.candidate_id,
                    source=item.source,
                    tag=item.tag,
                    kept=kept[item.tag],
                    why="与已绑定通用热梗完全同名",
                )
            )
        else:
            result.append(item)
    return result
