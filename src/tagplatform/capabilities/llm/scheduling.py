"""每个运行一个事件循环。只将已取得槽位的同步请求送进执行器。"""

import asyncio
import heapq
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from functools import partial
from itertools import count
from threading import Event
from time import perf_counter

from .outcomes import classify, from_exception, retry_after
from .timing import elapsed_ms, timed_complete
from .tool_calling import UNSET, is_active_function_calling

_current = ContextVar("request_scheduler")
_unit = ContextVar("workflow_unit", default=(0, ""))


def scheduled():
    return _current.get(None) is not None


def scheduler():
    return _current.get()


def check_cancelled():
    run = _current.get(None)
    if run and run.stop.is_set():
        raise asyncio.CancelledError()


async def join(*awaitables):
    """先收齐兄弟分支再传播异常，避免失败后仍有请求写入本片审计。"""
    answers = await asyncio.gather(*awaitables, return_exceptions=True)
    for result in answers:
        if isinstance(result, BaseException):
            raise result
    return answers


def run_sync(workflow, concurrency=4, **kwargs):
    async def main():
        with RequestScheduler(concurrency, **kwargs):
            return await workflow

    return asyncio.run(main())


class RequestScheduler:
    def __init__(self, concurrency, *, stop=None, progress=None, run_id=""):
        self.limit = concurrency
        self.stop = stop or Event()
        self.run_id = run_id
        self.progress = progress
        self.pool = ThreadPoolExecutor(concurrency, thread_name_prefix="llm-request")
        self.ready = []
        self.order = count()
        self.active = 0
        self.changed = asyncio.Event()
        self.units = {}
        self.retries = 0
        self._watch = None
        self._wake = None
        self._next_send = 0.0

    def __enter__(self):
        self.token = _current.set(self)
        self._watch_stop()
        return self

    def __exit__(self, *args):
        if self._watch is not None:
            self._watch.cancel()
        if self._wake is not None:
            self._wake.cancel()
        self.pool.shutdown(wait=True, cancel_futures=True)
        _current.reset(self.token)

    def _watch_stop(self):
        if self.stop.is_set():
            self._dispatch()
        else:
            self._watch = asyncio.get_running_loop().call_later(0.1, self._watch_stop)

    def _notify(self):
        self.changed.set()
        if self.progress:
            self.progress(dict(concurrency=self.limit, inflight=self.active,
                               queued=len(self.ready), retries=self.retries, movies=self.units))

    async def map(self, keys, workflow, on_result):
        """只在有空槽时启动下一项。等新流程提交首批请求或结束后再检查需求。"""
        pending = iter(enumerate(keys))
        tasks = set()
        preparing = None

        async def execute(index, key):
            nonlocal preparing
            _unit.set((index, key))
            try:
                result = await workflow(key)
                check_cancelled()
                on_result(key, result)
            finally:
                self.units.pop(key, None)
                if preparing == key:
                    preparing = None
                self._notify()

        try:
            while True:
                self.changed.clear()
                for task in list(tasks):
                    if task.done():
                        tasks.remove(task)
                        if not task.cancelled():
                            task.result()
                if preparing in self.units and self.units[preparing]["stages"]:
                    preparing = None
                if not self.stop.is_set() and preparing is None and self.active < self.limit and not self.ready:
                    item = next(pending, None)
                    if item is not None:
                        preparing = item[1]
                        tasks.add(asyncio.create_task(execute(*item)))
                if not tasks:
                    break
                await self.changed.wait()
        finally:
            if tasks:
                self.stop.set()
                self._dispatch()
                await asyncio.gather(*tasks, return_exceptions=True)

    def describe(self, *, title=None, stage=None):
        """更新本地计算等不占请求槽位的工作状态。"""
        check_cancelled()
        _, key = _unit.get()
        unit = self.units.setdefault(key, dict(stage=stage, stages={}))
        if title:
            unit["title"] = title
        if stage:
            unit["stage"] = stage
        self._notify()

    def _dispatch(self):
        while self.ready and (self.stop.is_set() or self.active < self.limit):
            _, _, gate, interval = self.ready[0]
            if gate.done() or self.stop.is_set():
                heapq.heappop(self.ready)
                gate.cancel()
                continue
            # 等待间隔的请求留在优先队列中，不占工作线程或运行槽位。
            delay = self._next_send - perf_counter()
            if delay > 0:
                if self._wake is None:
                    self._wake = asyncio.get_running_loop().call_later(delay, self._resume)
                break
            heapq.heappop(self.ready)
            self._next_send = perf_counter() + interval
            self.active += 1
            gate.set_result(None)
        self._notify()

    def _resume(self):
        self._wake = None
        self._dispatch()

    async def call(self, stage, request_id, fn, *, recovery=False, interval=0, **metadata):
        check_cancelled()
        loop = asyncio.get_running_loop()
        index, key = _unit.get()
        unit = self.units.setdefault(key, dict(stage=stage, stages={}))
        unit["stage"] = stage
        counters = unit["stages"].setdefault(stage, dict(total=0, done=0, retries=0, retried=0))
        counters["retries" if recovery else "total"] += 1
        self.retries += int(recovery)
        gate = loop.create_future()
        queued = perf_counter()
        heapq.heappush(self.ready, (index, next(self.order), gate, interval))
        try:
            self._dispatch()
            await gate
            check_cancelled()
            info = dict(task_id=self.run_id, asset_id=key, stage=stage, request_id=request_id,
                        queue_ms=elapsed_ms(queued), recovery=recovery, **metadata)
            result = await loop.run_in_executor(self.pool, copy_context().run, fn, info)
            check_cancelled()
            return result
        finally:
            counters["retried" if recovery else "done"] += 1
            # 已放行但尚未从 await 恢复时也可能收到取消。
            if gate.done() and not gate.cancelled():
                self.active -= 1
            self._dispatch()

    async def delay(self, seconds):
        deadline = perf_counter() + seconds
        while (remaining := deadline - perf_counter()) > 0:
            check_cancelled()
            await asyncio.sleep(min(remaining, 0.1))

    async def complete(
        self,
        client,
        messages,
        request_id,
        stage,
        *,
        attempt=0,
        json_mode=None,
        tools=UNSET,
        tool_choice=UNSET,
        parallel_tool_calls=UNSET,
        **metadata,
    ):
        eff_tools = getattr(client, "tools", None) if tools is UNSET else (list(tools) if tools else None)
        eff_choice = getattr(client, "tool_choice", None) if tool_choice is UNSET else tool_choice
        eff_parallel = (
            getattr(client, "parallel_tool_calls", None)
            if parallel_tool_calls is UNSET
            else parallel_tool_calls
        )
        if not eff_tools:
            eff_choice = None
            eff_parallel = None
        active_fc = is_active_function_calling(eff_tools, eff_choice)
        if not active_fc:
            eff_parallel = None
        eff_json = (not active_fc) if json_mode is None else (bool(json_mode) and not active_fc)

        call_tools = tools
        call_tool_choice = tool_choice
        call_parallel = parallel_tool_calls
        parent = metadata.pop("parent_id", None)
        backoff = 0
        limit = max(1, getattr(client, "max_retries", 3))
        interval = getattr(client, "request_interval", 0) if hasattr(client, "complete_once") else 0
        retry = failures = 0
        while True:
            rid = f"{request_id}:transport:{retry}" if retry else request_id
            try:
                response = await self.call(
                    stage,
                    rid,
                    partial(
                        timed_complete,
                        client,
                        messages,
                        rid,
                        attempt=attempt,
                        json_mode=json_mode,
                        tools=call_tools,
                        tool_choice=call_tool_choice,
                        parallel_tool_calls=call_parallel,
                    ),
                    interval=interval,
                    recovery=bool(attempt or retry),
                    transport_attempt=retry,
                    parent_id=parent,
                    json_mode=eff_json,
                    backoff_s=backoff,
                    **metadata,
                )
            except Exception as exc:
                response = from_exception(exc)
                if not hasattr(client, "complete_once") and classify(response) == "fatal":
                    raise
            signal = classify(response)
            if signal == "json_unsupported" and eff_json:
                # 格式降级只允许一次，不消耗传输故障的重试额度。
                eff_json = False
                backoff = 0
            elif signal == "parallel_tool_calls_unsupported" and eff_parallel is not None:
                eff_parallel = None
                call_parallel = None
                backoff = 0
            elif signal == "tool_choice_unsupported" and eff_choice not in (None, "auto", "none"):
                eff_choice = "auto"
                call_tool_choice = "auto"
                backoff = 0
            elif signal in ("rate_limit", "transport") and failures + 1 < limit:
                delay = retry_after(response.raw.get("retry_after"))
                backoff = delay if delay is not None else 0.5 * 2**failures
                failures += 1
                await self.delay(backoff)
            else:
                break
            metadata["reason"] = signal
            parent = rid
            retry += 1
        return response
