"""LLM 在途信号量：预算封顶、失败/降级路径槽位归还（eval-concurrent-runs 2026-12-14）。"""
import threading
import time

import pytest

from tagplatform.capabilities.llm.client import OpenAIClient


def _counting_transport(state, delay=0.05, fail_times=0):
    def transport(model, messages, temperature, response_format,
                  extra_body, max_tokens=None):
        with state["lock"]:
            state["inside"] += 1
            state["peak"] = max(state["peak"], state["inside"])
        time.sleep(delay)
        with state["lock"]:
            state["inside"] -= 1
        state["calls"] += 1
        if state["calls"] <= fail_times:
            raise RuntimeError("注入传输失败")
        return {"choices": [{"message": {"content": "{}"},
                             "finish_reason": "stop"}],
                "usage": {}, "model": model}
    return transport


def _spawn_two(client):
    ts = [threading.Thread(target=lambda: client.complete(
        [{"role": "user", "content": "x"}], "run-t")) for _ in range(2)]
    for t in ts: t.start()
    for t in ts: t.join()


def test_inflight_capped_at_semaphore_budget():
    state = {"lock": threading.Lock(), "inside": 0, "peak": 0, "calls": 0}
    client = OpenAIClient(model="m", transport=_counting_transport(state),
                          request_interval=0.0,
                          inflight_sem=threading.BoundedSemaphore(1))
    _spawn_two(client)
    assert state["peak"] == 1  # 预算 1：第二路在信号量上排队


def test_inflight_sem_none_keeps_current_behavior():
    state = {"lock": threading.Lock(), "inside": 0, "peak": 0, "calls": 0}
    client = OpenAIClient(model="m", transport=_counting_transport(state),
                          request_interval=0.0)
    _spawn_two(client)
    assert state["peak"] == 2  # 缺省无限制：两路同时进入（现状）


def test_failed_call_releases_slot():
    state = {"lock": threading.Lock(), "inside": 0, "peak": 0, "calls": 0}
    sem = threading.BoundedSemaphore(1)
    client = OpenAIClient(model="m", transport=_counting_transport(state, fail_times=1),
                          request_interval=0.0, inflight_sem=sem, max_retries=1)
    res = client.complete([{"role": "user", "content": "x"}], "run-t")
    assert res.ok is False
    assert sem.acquire(blocking=False) is True  # 失败后槽位已归还
    sem.release()


def test_json_degrade_releases_between_attempts():
    # 第一次抛 json 不支持错误（走 continue 降级重试），第二次成功：
    # 降级重试之间槽位必须归还（finally 路径）
    calls = {"n": 0}

    def transport(model, messages, temperature, response_format,
                  extra_body, max_tokens=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("response_format json_object not supported")
        return {"choices": [{"message": {"content": "{}"},
                             "finish_reason": "stop"}],
                "usage": {}, "model": model}

    sem = threading.BoundedSemaphore(1)
    client = OpenAIClient(model="m", transport=transport,
                          request_interval=0.0, inflight_sem=sem, max_retries=2)
    res = client.complete([{"role": "user", "content": "x"}], "run-t")
    assert res.ok is True and calls["n"] == 2
    assert sem.acquire(blocking=False) is True
    sem.release()


def test_backoff_sleep_does_not_hold_slot(monkeypatch):
    # spec §4.1：退避空档不占槽——传输失败进入退避睡眠时槽位必须已归还
    state = {"lock": threading.Lock(), "inside": 0, "peak": 0, "calls": 0}
    sem = threading.BoundedSemaphore(1)
    client = OpenAIClient(model="m",
                          transport=_counting_transport(state, delay=0, fail_times=1),
                          request_interval=0.0, inflight_sem=sem, max_retries=2)
    probed = []

    def fake_sleep(seconds):
        if seconds > 0:  # 退避秒数恒 >0；delay=0 的 transport sleep 与 interval 不探针
            free = sem.acquire(blocking=False)
            probed.append(free)
            if free:
                sem.release()
            else:
                pytest.fail("退避睡眠期间在途槽位仍被占用（退避空档不占槽）")

    monkeypatch.setattr(time, "sleep", fake_sleep)
    res = client.complete([{"role": "user", "content": "x"}], "run-t")
    assert res.ok is True and state["calls"] == 2
    assert probed == [True]  # 恰一次退避探针，且探针时槽位空闲


def test_review_client_shares_main_semaphore():
    from tagplatform.settings import Settings
    from tagplatform.services.eval.open_review import make_review_client
    settings = Settings(use_mock_llm=False)  # transport 懒构建，不联网
    main = OpenAIClient(model="m",
                        inflight_sem=threading.BoundedSemaphore(4))
    review = make_review_client(settings, main)
    assert getattr(review, "inflight_sem", None) is main.inflight_sem


def test_primary_review_does_not_consume_secondary_generation_slots():
    from tagplatform.capabilities.llm.client import make_llm_client
    from tagplatform.services.eval.open_review import make_review_client
    from tagplatform.settings import Settings

    settings = Settings(use_mock_llm=False, llm_base_url_env="OPENAI_BASE_URL2",
                        open_eval_review_base_url_env="OPENAI_BASE_URL", llm_max_inflight=1)
    generator = make_llm_client(settings)
    review = make_review_client(settings, generator)
    assert review.inflight_sem is not generator.inflight_sem
    assert review.inflight_sem is make_review_client(settings, generator).inflight_sem
    with review.inflight_sem:
        assert not review.inflight_sem.acquire(blocking=False)
        assert generator.inflight_sem.acquire(blocking=False)
        generator.inflight_sem.release()


def test_stage_clients_share_main_semaphore():
    from tagplatform.services.generation.open.pipeline import stage_client
    from tagplatform.settings import Settings
    settings = Settings(use_mock_llm=False, llm_base_url_env="OPENAI_BASE_URL")
    main = OpenAIClient(model="m",
                        inflight_sem=threading.BoundedSemaphore(4))
    assert stage_client(settings, main).inflight_sem is main.inflight_sem
    assert stage_client(settings, main, verify=True).inflight_sem is main.inflight_sem
