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
        assert scheduler().active == 0 and not scheduler().ready

    run_sync(run(), 1, stop=stop)
    assert calls == ["A"]
