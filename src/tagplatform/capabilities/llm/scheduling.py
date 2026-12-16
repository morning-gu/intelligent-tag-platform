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

    def __enter__(self):
        self.token = _current.set(self)
        self._watch_stop()
        return self

    def __exit__(self, *args):
        if self._watch is not None:
            self._watch.cancel()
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
            _, _, gate = heapq.heappop(self.ready)
            if not gate.done():
                if self.stop.is_set():
                    gate.cancel()
                else:
                    self.active += 1
                    gate.set_result(None)
        self._notify()

    async def call(self, stage, request_id, fn, *, recovery=False, **metadata):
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
        heapq.heappush(self.ready, (index, next(self.order), gate))
        self._dispatch()
        await gate
        try:
            check_cancelled()
            info = dict(task_id=self.run_id, asset_id=key, stage=stage, request_id=request_id,
                        queue_ms=elapsed_ms(queued), recovery=recovery, **metadata)
            result = await loop.run_in_executor(self.pool, copy_context().run, fn, info)
            check_cancelled()
            return result
        finally:
            counters["retried" if recovery else "done"] += 1
            self.active -= 1
            self._dispatch()

    async def delay(self, seconds):
        deadline = perf_counter() + seconds
        while (remaining := deadline - perf_counter()) > 0:
            check_cancelled()
            await asyncio.sleep(min(remaining, 0.1))

    async def complete(self, client, messages, request_id, stage, *, attempt=0, **metadata):
        json_mode = True
        parent = metadata.pop("parent_id", None)
        backoff = 0
        limit = max(1, getattr(client, "max_retries", 3))
        if hasattr(client, "complete_once"):
            await self.delay(client.request_interval)
        for retry in range(limit):
            rid = f"{request_id}:transport:{retry}" if retry else request_id
            try:
                response = await self.call(
                    stage, rid, partial(timed_complete, client, messages, rid, attempt=attempt),
                    recovery=bool(attempt or retry), transport_attempt=retry,
                    parent_id=parent, json_mode=json_mode, backoff_s=backoff, **metadata,
                )
            except Exception as exc:
                response = from_exception(exc)
                if not hasattr(client, "complete_once") and classify(response) == "fatal":
                    raise
            signal = classify(response)
            if retry + 1 >= limit:
                break
            if signal == "json_unsupported" and json_mode:
                json_mode = False
            elif signal in ("rate_limit", "transport"):
                delay = retry_after(response.raw.get("retry_after"))
                backoff = delay if delay is not None else 0.5 * 2**retry
                await self.delay(backoff)
            else:
                break
            metadata["reason"] = signal
            parent = rid
        return response
