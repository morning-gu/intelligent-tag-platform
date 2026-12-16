"""搜索与逐场生成并行，按单次调用时限控制请求，各自隔离失败。"""

import asyncio
from time import perf_counter

from tagplatform.capabilities.llm import OpenAIClient
from tagplatform.capabilities.llm.scheduling import run_sync
from tagplatform.capabilities.llm.timing import async_stage, elapsed_ms

from . import derived, generic
from .session import SearchSession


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


async def _discover(name, fn, spec, settings, llm, audit, dirs):
    started = perf_counter()
    session = SearchSession(spec, settings, _client(settings, llm), audit)
    try:
        return await async_stage(f"web_{name}", fn, session, dirs)
    finally:
        audit["elapsed_ms"] = elapsed_ms(started)


class WebSearch:
    def __init__(self, spec, settings, llm, dirs):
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
                self.jobs[name] = (name, fn, spec, settings, llm, audit, dirs)

    def collect(self, dropped):
        return run_sync(self.collect_async(dropped))

    async def collect_async(self, dropped):
        results = await asyncio.gather(
            *(_discover(*args) for args in self.jobs.values()), return_exceptions=True
        )
        collected = {"derived": [], "generic": []}
        for name, result in zip(self.jobs, results, strict=True):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, Exception):
                self.audit[name].update(status="failed", error=type(result).__name__)
            else:
                self.audit[name]["status"] = "completed"
                collected[name] = result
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
