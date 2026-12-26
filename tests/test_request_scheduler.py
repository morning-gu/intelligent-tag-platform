import asyncio
import threading

from tagplatform.capabilities.llm.scheduling import join, run_sync, scheduler


def test_slots_priority_and_lazy_loading():
    calls, loaded, done = [], [], []
    barrier = threading.Barrier(2)
    release = threading.Event()

    def request(key, info):
        calls.append(key)
        if key in ("A", "B0"):
            barrier.wait(timeout=3)
            assert "C" not in loaded
            if key == "B0":
                assert release.wait(3)
        if key == "A2":
            release.set()

    async def workflow(key):
        loaded.append(key)

        async def call(name):
            await scheduler().call("stage", name, lambda info: request(name, info))

        if key == "A":
            await call(key)
            await call("A2")
        else:
            await join(*(call(key + str(i)) for i in range(10)))

    async def run():
        await scheduler().map("ABC", workflow, lambda k, _: done.append(k))

    run_sync(run(), 2)
    assert calls.index("A2") < calls.index("B2")
    assert loaded == list("ABC") and sorted(done) == loaded


def test_cancel_drops_queue_and_drains_inflight():
    stop = threading.Event()
    calls = []

    def request(info):
        calls.append(info["asset_id"])
        stop.set()

    async def workflow(key):
        await join(*(scheduler().call("stage", str(i), request) for i in range(5)))

    async def run():
        await scheduler().map("ABC", workflow, lambda *_: 1 / 0)
        assert scheduler().primary.active == 0 and not scheduler().primary.ready

    run_sync(run(), 1, stop=stop)
    assert calls == ["A"]


def test_rate_limit_releases_slot_and_preserves_global_budget():
    from tagplatform.capabilities.llm.client import OpenAIClient
    from tagplatform.capabilities.llm.timing import timing_audit

    calls = []
    sem = threading.BoundedSemaphore(1)

    def send(model, messages, *_):
        calls.append(messages[0]["content"])
        if len(calls) == 1:
            exc = RuntimeError("limited")
            exc.status_code = 429
            exc.response = type("Response", (), {"headers": {"Retry-After": "0.05"}})
            raise exc
        return {"choices": [{"message": {"content": "ok"}}]}

    client = OpenAIClient("m", transport=send, inflight_sem=sem, request_interval=0)

    async def run():
        return await join(*(scheduler().complete(client, [{"content": key}], key, "judge")
                            for key in "AB"))

    with timing_audit() as timing:
        assert all(r.ok for r in run_sync(run(), 1))
    assert calls == ["A", "B", "A"]
    assert timing["model_calls"][-1]["parent_id"] == "A"
    assert sem.acquire(blocking=False)
    sem.release()


def test_cancellation_during_retry_after_does_not_resend():
    from tagplatform.capabilities.llm.client import LLMResponse

    stop = threading.Event()
    calls = []

    class Client:
        def complete(self, messages, run_id):
            calls.append(run_id)
            return LLMResponse("", {}, {"status_code": 429, "retry_after": 60}, False)

    async def run():
        asyncio.get_running_loop().call_later(0.03, stop.set)
        try:
            await scheduler().complete(Client(), [], "r", "judge")
        except asyncio.CancelledError:
            assert scheduler().primary.active == 0
        else:
            raise AssertionError("应取消")

    run_sync(run(), 1, stop=stop)
    assert calls == ["r"]


def test_two_runs_share_process_semaphore_without_repeating_initialization():
    from concurrent.futures import ThreadPoolExecutor
    from time import sleep
    from tagplatform.capabilities.llm.client import OpenAIClient

    sem = threading.BoundedSemaphore(2)
    lock = threading.Lock()
    barrier = threading.Barrier(2)
    active = peak = builds = 0

    class Client(OpenAIClient):
        def _build_transport(self):
            nonlocal builds
            builds += 1
            sleep(0.01)

            def send(*_):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(active, peak)
                sleep(0.03)
                with lock:
                    active -= 1
                return {"choices": [{"message": {"content": "ok"}}]}

            return send

    client = Client("mock", inflight_sem=sem, request_interval=0)

    def run(name):
        async def workflow():
            return await join(*(scheduler().complete(client, [], f"{name}-{i}", "judge")
                                for i in range(5)))
        barrier.wait(3)
        return run_sync(workflow(), 4, run_id=name)

    with ThreadPoolExecutor(2) as runs:
        assert all(r.ok for group in runs.map(run, "AB") for r in group)
    assert builds == 1 and peak == 2
    assert sem.acquire(blocking=False) and sem.acquire(blocking=False)
    sem.release(2)


def test_cancel_after_dispatch_returns_the_granted_slot():
    async def run():
        sched = scheduler()
        # 第一个请求占住唯一槽位，第二个在 gate 放行后、协程恢复前被取消。
        sched.primary.active = 1
        queued = asyncio.create_task(sched.call("judge", "queued", lambda _: 1 / 0))
        await asyncio.sleep(0)
        sched.primary.active = 0
        sched._dispatch()
        queued.cancel()
        await asyncio.gather(queued, return_exceptions=True)
        assert queued.cancelled() and not sched.primary.ready and sched.primary.active == 0
        assert await sched.call("judge", "next", lambda _: True)

    run_sync(run(), 1)


def test_interval_is_shared_by_concurrent_requests():
    from tagplatform.capabilities.llm.client import OpenAIClient

    def send(*args):
        return {"choices": [{"message": {"content": "ok"}}]}

    client = OpenAIClient("m", transport=send, request_interval=0.04)

    async def run():
        loop = asyncio.get_running_loop()
        start = loop.time()
        results = await join(*(scheduler().complete(client, [], str(i), "stage1") for i in range(3)))
        assert all(r.ok for r in results)
        assert loop.time() - start >= 0.079

    run_sync(run(), 3)


def test_gateway_errors_and_json_fallback_with_one_attempt():
    import httpx2
    from types import SimpleNamespace
    from tagplatform.capabilities.llm.client import OpenAIClient
    from tagplatform.capabilities.llm.outcomes import classify, from_exception, retry_after

    assert retry_after("inf") is None
    assert classify(from_exception(httpx2.WriteTimeout("upload"))) == "transport"
    exc = RuntimeError("stream interrupted")
    exc.body = {"error": {"code": "rate_limit_exceeded"}}
    exc.response = SimpleNamespace(headers=None)
    assert classify(from_exception(exc)) == "rate_limit"
    exc.body = {"status": 400, "message": "Prompt is too long"}
    assert classify(from_exception(exc)) == "context"

    formats = []

    def send(model, messages, temperature, response_format, *_):
        formats.append(response_format)
        if response_format:
            raise ValueError("unsupported response_format")
        return {"choices": [{"message": {"content": "ok"}}]}

    async def run():
        client = OpenAIClient("m", transport=send, request_interval=0, max_retries=1)
        return await scheduler().complete(client, [], "r", "judge")

    assert run_sync(run()).ok
    assert formats == [{"type": "json_object"}, None]


def test_open_gateway_limits_are_independent(monkeypatch):
    from tagplatform.capabilities.llm.client import make_llm_client
    from tagplatform.settings import Settings

    monkeypatch.setenv("TAGPLT_LLM_BASE_URL_ENV", "OPENAI_BASE_URL")
    monkeypatch.setenv("OPENAI_BASE_URL2", "https://secondary.invalid")
    main = make_llm_client(Settings(use_mock_llm=False, llm_request_interval=0))
    second = main.open_generator
    assert main.base_url_env == "OPENAI_BASE_URL"
    assert second.base_url_env == "OPENAI_BASE_URL2"
    assert second.inflight_sem is not main.inflight_sem

    async def run(limit):
        release = threading.Event()
        started = []
        loop = asyncio.get_running_loop()
        full = asyncio.Event()

        def send(name):
            started.append(name)
            if len(started) == limit + 8:
                loop.call_soon_threadsafe(full.set)
            assert release.wait(5)
            return {"choices": [{"message": {"content": "ok"}}]}

        main._transport = lambda *args: send("main")
        second._transport = lambda *args: send("second")
        tasks = [asyncio.create_task(scheduler().complete(client, [], str(i), "stage"))
                 for client, count in [(second, 10), (main, limit + 1)] for i in range(count)]
        try:
            await asyncio.wait_for(full.wait(), 3)
            assert started.count("main") == limit
            assert started.count("second") == 8
            assert len(scheduler().secondary.ready) == 2
            assert len(scheduler().primary.ready) == 1
        finally:
            release.set()
            await asyncio.gather(*tasks)

    run_sync(run(8))
    run_sync(run(1), concurrency=1)
