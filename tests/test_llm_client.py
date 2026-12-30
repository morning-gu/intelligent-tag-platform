"""LLM 客户端层测试：OpenAI 兼容客户端（transport 注入）与工厂/懒导入。

零网络红线：全程不触发真实请求，`openai` 包不得进入 sys.modules（懒导入）。
"""

import sys
from types import SimpleNamespace

from tagplatform.capabilities.llm import MockLLMClient, OpenAIClient, make_llm_client
from tagplatform.capabilities.llm.timing import timed_complete, timed_stage, timing_audit
from tagplatform.settings import Settings


# ---------- OpenAIClient：transport 注入路径（不发真实请求） ----------


def test_openai_client_stream_options_degrade():
    """stream_options 降级链（阶段 token 统计根因修复）：默认带
    include_usage；端点报错不认该参数时去掉重试（不耗退避），usage
    退化为空（调用不受影响）。"""
    calls = []

    def transport(model, messages, temperature, response_format, extra_body,
                 max_tokens=None, include_usage=None):
        calls.append(include_usage)
        if calls[0] is True and len(calls) == 1:
            raise RuntimeError("Extra inputs are not permitted: stream_options")
        return {"choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3}}

    client = OpenAIClient("m", transport=transport, request_interval=0,
                          max_retries=3)
    resp = client.complete([{"role": "user", "content": "x"}], "r")
    assert resp.ok and calls == [True, False]
    assert resp.usage == {"prompt_tokens": 5, "completion_tokens": 3}


def test_openai_client_stream_options_off_passes_none():
    """降级后 include_usage=False：transport 收到 False，正常返回。"""
    seen = []

    def transport(model, messages, temperature, response_format, extra_body,
                  max_tokens=None, include_usage=None):
        seen.append(include_usage)
        return {"choices": [{"message": {"content": "ok"}}], "usage": {}}

    client = OpenAIClient("m", transport=transport, request_interval=0,
                          max_retries=2)
    assert client.complete([{"role": "user", "content": "x"}], "r").ok
    assert seen == [True]


def test_openai_client_json_fallback_and_retry():
    calls = []
    def flaky_transport(model, messages, temperature, response_format, extra_body,
                   max_tokens=None, include_usage=None):
        calls.append(response_format)
        if len(calls) == 1: raise RuntimeError("json_object not supported")
        return {"choices": [{"message": {"content": "[]"}}], "usage": {}}
    client = OpenAIClient("m", transport=flaky_transport, request_interval=0, max_retries=3)
    with timing_audit() as audit:
        resp = timed_stage("judge", timed_complete, client, [{"role": "user", "content": "x"}],
                           "r", attempt=1)
    assert resp.ok and resp.content == "[]" and calls[0] == {"type": "json_object"} and calls[1] is None
    (call,) = audit["model_calls"]
    assert (call["stage"], call["attempt"], call["ok"]) == ("judge", 1, True)
    assert [(req["attempt"], req["json_mode"], req["ok"]) for req in call["requests"]] == [
        (0, True, False), (1, False, True),
    ]
    assert all(0 <= req["elapsed_ms"] <= call["elapsed_ms"] for req in call["requests"])


def test_openai_client_all_fail_returns_not_ok():
    def broken(model, messages, temperature, response_format, extra_body,
             max_tokens=None, include_usage=None):
        raise RuntimeError("network down")
    client = OpenAIClient("m", transport=broken, request_interval=0, max_retries=2)
    resp = client.complete([{"role": "user", "content": "x"}], "r")
    assert not resp.ok and "network down" in resp.raw["error"]


def test_openai_client_json_mode_false_skips_response_format():
    """json_mode=False（召回腿裸数组契约，2026-12-24）：不发 response_format
    json_object——对象强制包装与数组契约冲突，流式下模型会以 {"error": ...}
    包装拒答（9e16 全灭复现）。降级链起点同样不带。"""
    calls = []
    def transport(model, messages, temperature, response_format, extra_body,
                  max_tokens=None, include_usage=None):
        calls.append(response_format)
        return {"choices": [{"message": {"content": "[1,2]"}}], "usage": {}}
    client = OpenAIClient("m", transport=transport, request_interval=0,
                          max_retries=3)
    resp = client.complete([{"role": "user", "content": "x"}], "r",
                           json_mode=False)
    assert resp.ok and calls == [None]


def test_openai_stream_preserves_finish_reason_and_trailing_usage(monkeypatch):
    usage = {"prompt_tokens": 10, "completion_tokens": 8192}
    stream = [
        {"choices": [{"delta": {"reasoning_content": "思考过程"}, "finish_reason": None}]},
        {"choices": [{"delta": {"content": '{"tags":['}, "finish_reason": None}]},
        {"choices": [{"delta": {"content": '{"id":1}'}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "length"}]},
        {"choices": [], "usage": usage},
    ]

    def create(**kwargs):
        assert kwargs["stream"] is True and kwargs["max_tokens"] == 8192
        return (SimpleNamespace(model_dump=lambda chunk=chunk: chunk) for chunk in stream)

    class FakeHttpClient:
        def __init__(self, **kwargs):
            pass  # 生产侧现传 timeout= kwarg（超时三件套），假体只需吞掉

        def send(self, request, **kwargs):
            return SimpleNamespace(status_code=request)

    def fake_openai(**kwargs):
        def send_and_create(**request):
            kwargs["http_client"].send(429)
            kwargs["http_client"].send(200)
            return create(**request)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=send_and_create)))

    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key")
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(
        OpenAI=fake_openai, DefaultHttpxClient=FakeHttpClient))
    client = OpenAIClient("m", request_interval=0, max_retries=1, max_tokens=8192)

    with timing_audit() as audit:
        response = timed_complete(client, [{"role": "user", "content": "评分"}], "r")

    assert response.ok
    assert response.content == '{"tags":[{"id":1}'
    assert response.raw["choices"][0]["finish_reason"] == "length"
    assert response.usage == usage
    (request,) = audit["model_calls"][0]["requests"]
    assert [send["status_code"] for send in request["http_sends"]] == [429, 200]


# ---------- 工厂与懒导入 ----------


def test_make_llm_client_branches():
    assert isinstance(make_llm_client(Settings(use_mock_llm=True)), MockLLMClient)
    assert isinstance(make_llm_client(Settings()), OpenAIClient)


def test_make_llm_client_passes_extra_body():
    # vLLM 端点需要 {"chat_template_kwargs": {"enable_thinking": false}}
    # 关思维链（否则 closed 判定输出从数组漂成单对象，147.3 实测）；
    # OpenAIClient 的 extra_body 管道已有，缺的是 settings → 工厂透传
    eb = {"chat_template_kwargs": {"enable_thinking": False}}
    client = make_llm_client(Settings(llm_extra_body=eb))
    assert isinstance(client, OpenAIClient)
    assert client.extra_body == eb
    assert make_llm_client(Settings()).extra_body == {}


def test_openai_lazy_import_red_line():
    """懒导入红线：mock 路径与注入 transport 路径全程不 import openai。

    先摘除再断言：若此前用例已真实触发过生产懒导入（如 web binding 重试路径），不误伤本红线。
    """
    saved = sys.modules.pop("openai", None)
    try:
        MockLLMClient().complete([{"role": "user", "content": "x"}], "r")
        OpenAIClient("m", transport=lambda m, ms, t, rf, eb: {"choices": [], "usage": {}},
                     request_interval=0).complete([{"role": "user", "content": "x"}], "r")
        make_llm_client(Settings(use_mock_llm=True))
        assert "openai" not in sys.modules
    finally:
        if saved is not None:
            sys.modules["openai"] = saved


# ---------- 传输超时三件套（2026-12-13 端点假死/滴流事故） ----------
# 三种挂起形态与对策：全静默（200 头后零字节，httpx2 read 超时触发）、
# 滴流（偶发字节不断重置 per-read 计时器，逐 chunk 总时限检查兜底）、
# 假死（迭代线程卡在底层 recv，chunk 永不到达——2026-12-14 ec86 悬挂
# 事故，watchdog 到点 shutdown 底层 socket 强制解除）。
# 零网络红线：不触发真实远端请求（watchdog 用例仅回环 socket 对，
# 模拟阻塞 recv）。

import asyncio
import socket
import threading
import time

import pytest

from tagplatform.capabilities.llm.client import (
    LLMCallTimeout,
    _drain_stream,
    _httpx2_timeout,
)
from tagplatform.capabilities.llm.scheduling import (
    CancellationSignal,
    cancellation_scope,
)


def _chunk(d):
    return SimpleNamespace(model_dump=lambda: d)


class _FakeStream:
    """可控假流：逐块产出前 sleep（模拟滴流），close 计数（断言掐断）。

    close 幂等（镜像 httpx2 Response.close 的 is_closed 守卫）：超时路径
    watchdog 与 finally 各 close 一次，生产侧双 close 无害，只计首次。
    """

    def __init__(self, chunk_dicts, per_chunk_sleep=0.0):
        self._chunk_dicts = list(chunk_dicts)
        self._sleep = per_chunk_sleep
        self.closed = 0
        self._closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if not self._chunk_dicts:
            raise StopIteration
        if self._sleep:
            time.sleep(self._sleep)
        return _chunk(self._chunk_dicts.pop(0))

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.closed += 1


def test_drain_stream_accumulates_and_closes():
    stream = _FakeStream([
        {"model": "qwen", "choices": [{"delta": {"content": '{"tags":'},
                                       "finish_reason": None}]},
        {"choices": [{"delta": {"content": "[1]"}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"usage": {"prompt_tokens": 10}},
    ])
    raw = _drain_stream(stream, call_timeout=30.0, model="m")
    assert raw["choices"][0]["message"]["content"] == '{"tags":[1]'
    assert raw["choices"][0]["finish_reason"] == "stop"
    assert raw["usage"] == {"prompt_tokens": 10}
    assert raw["model"] == "m" and raw["response_model"] == "qwen"
    assert stream.closed == 1  # 正常完成也统一 close（幂等无害）


def test_drain_stream_total_deadline_and_close():
    """滴流形态：chunk 持续到达（read 语义永不触发），总时限到点中止。"""
    drip = [{"choices": [{"delta": {"content": "x"}, "finish_reason": None}]}
            for _ in range(100)]
    stream = _FakeStream(drip, per_chunk_sleep=0.02)
    with pytest.raises(LLMCallTimeout):
        _drain_stream(stream, call_timeout=0.1, model="m")
    assert stream.closed == 1  # 超时路径必须掐断流（不留挂起连接）


def test_drain_stream_hard_cancel_unblocks_stuck_stream():
    """run 级取消：回调立即 close 流，传输异常被归一为 CancelledError。"""
    signal = CancellationSignal()
    entered, release = threading.Event(), threading.Event()

    class BlockingStream:
        def __init__(self):
            self.closed = 0
            self._closed = False

        def __iter__(self):
            return self

        def __next__(self):
            entered.set()
            assert release.wait(5)
            raise RuntimeError("stream closed by cancellation")

        def close(self):
            if self._closed:
                return
            self._closed = True
            release.set()
            self.closed += 1

    stream = BlockingStream()
    outcome = {}

    def run():
        try:
            _drain_stream(stream, call_timeout=30.0, model="m",
                          cancellation=signal)
        except BaseException as exc:  # noqa: BLE001 —— 测试记录取消异常
            outcome["exc"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert entered.wait(5)
    signal.set()
    worker.join(timeout=5)

    assert not worker.is_alive()
    assert isinstance(outcome.get("exc"), asyncio.CancelledError)
    assert stream.closed == 1


def test_openai_client_request_interval_sleep_is_cancellable():
    """请求间隔等待也能被 run 级取消立即唤醒，不等到 interval 到期。"""
    signal = CancellationSignal()
    client = OpenAIClient(
        "m",
        transport=lambda *args: {"choices": [], "usage": {}},
        request_interval=5,
    )
    timer = threading.Timer(0.05, signal.set)
    timer.start()
    try:
        with cancellation_scope(signal):
            with pytest.raises(asyncio.CancelledError):
                client.complete([{"role": "user", "content": "x"}], "r")
    finally:
        timer.cancel()
        timer.join()


def test_httpx2_timeout_shape():
    t = _httpx2_timeout(connect=5.0, read=60.0)
    # write/pool 维持 SDK 默认 600s：多帧 base64 上传不受 read 收紧影响
    assert (t.connect, t.read, t.write, t.pool) == (5.0, 60.0, 600.0, 600.0)


def test_openai_client_defaults_and_factory_passthrough():
    client = OpenAIClient("m", request_interval=0)
    assert (client.connect_timeout, client.read_timeout, client.call_timeout,
            client.max_retries) == (5.0, 60.0, 1200.0, 3)
    tuned = make_llm_client(Settings(llm_connect_timeout=2.0,
                                     llm_read_timeout=90.0,
                                     llm_call_timeout=600.0,
                                     llm_max_retries=2))
    assert (tuned.connect_timeout, tuned.read_timeout, tuned.call_timeout,
            tuned.max_retries) == (2.0, 90.0, 600.0, 2)


def test_subclients_forward_transport_settings():
    from tagplatform.services.eval.open_review import make_review_client
    from tagplatform.services.generation.open.pipeline import stage_client
    from tagplatform.services.generation.open.web_search import runner

    settings = Settings(
        use_mock_llm=False,
        llm_connect_timeout=3.0,
        llm_read_timeout=95.0,
        llm_call_timeout=1500.0,
        llm_max_retries=2,
        llm_request_interval=0.25,
        llm_extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        mtg_judge_temperature=0.15,
        open_eval_review_model="Custom-Review-Model",
        mtg_web_memes_timeout=420.0,
    )
    main = make_llm_client(settings)
    judge = stage_client(settings, main)
    verify = stage_client(settings, main, verify=True)
    review = make_review_client(settings, main)
    search = runner._client(settings, main)

    for sub in (judge, verify, review):
        assert (
            sub.connect_timeout,
            sub.read_timeout,
            sub.call_timeout,
            sub.max_retries,
            sub.request_interval,
        ) == (3.0, 95.0, 1500.0, 2, 0.25)
    assert judge.extra_body == {"chat_template_kwargs": {"enable_thinking": False}}
    assert verify.extra_body == {"chat_template_kwargs": {"enable_thinking": False}}
    assert review.temperature == judge.temperature == 0.15
    assert review.max_tokens == judge.max_tokens is None
    assert review.extra_body == judge.extra_body == {"chat_template_kwargs": {"enable_thinking": False}}
    assert review.model == "Custom-Review-Model"
    assert (
        search.connect_timeout,
        search.read_timeout,
        search.call_timeout,
        search.max_retries,
        search.request_interval,
        search.extra_body,
    ) == (3.0, 95.0, 420.0, 2, 0.25, {"chat_template_kwargs": {"enable_thinking": False}})


# ---------- 内置工具入口（OpenAI 联网搜索 web_search 等） ----------

def test_openai_client_tools_merged_into_extra_body():
    """tools 经 extra_body 顶层合并下发（不动 self.extra_body 原体）。"""
    seen = []
    tools = [{"type": "web_search"}]

    def transport(model, messages, temperature, response_format, extra_body,
                  max_tokens=None, include_usage=None):
        seen.append(extra_body)
        return {"choices": [{"message": {"content": "[]"}}], "usage": {}}

    eb = {"chat_template_kwargs": {"enable_thinking": False}}
    client = OpenAIClient("m", transport=transport, request_interval=0,
                          extra_body=eb, tools=tools)
    resp = client.complete([{"role": "user", "content": "x"}], "r")
    assert resp.ok
    assert seen == [{"chat_template_kwargs": {"enable_thinking": False},
                     "tools": [{"type": "web_search"}]}]
    # 不变异：原 extra_body 仍是纯 chat_template_kwargs
    assert client.extra_body == eb


def test_openai_client_tools_without_extra_body_and_default_none():
    """无 extra_body 时 tools 独占 extra；未配置 tools 时行为不变。"""
    seen = []

    def transport(model, messages, temperature, response_format, extra_body,
                  max_tokens=None, include_usage=None):
        seen.append(extra_body)
        return {"choices": [{"message": {"content": "[]"}}], "usage": {}}

    client = OpenAIClient("m", transport=transport, request_interval=0,
                          tools=[{"type": "web_search"}])
    assert client.complete([{"role": "user", "content": "x"}], "r").ok
    assert seen == [{"tools": [{"type": "web_search"}]}]

    # 默认：不配置 tools → extra_body 原样（None）透传，零行为变化
    seen.clear()
    plain = OpenAIClient("m", transport=transport, request_interval=0)
    assert plain.complete([{"role": "user", "content": "x"}], "r").ok
    assert seen == [None] and plain.tools is None


def test_openai_client_strip_tools_disables_function_calling():
    """strip_tools：单次调用按未配置工具处理——extra 不带
    tools/tool_choice，response_format=json_object 恢复生效（FC 模式下
    本被强制关掉）；客户端状态不变，后续调用恢复工具模式。"""
    seen = []
    tools = [{"type": "function",
              "function": {"name": "bocha_search", "parameters": {}}}]

    def transport(model, messages, temperature, response_format, extra_body,
                  max_tokens=None, include_usage=None):
        seen.append((response_format, extra_body))
        return {"choices": [{"message": {"content": "[]"}}], "usage": {}}

    eb = {"chat_template_kwargs": {"enable_thinking": False}}
    client = OpenAIClient("m", transport=transport, request_interval=0,
                          extra_body=eb, tools=tools, tool_choice="auto")

    # 普通调用：FC 语义 → 无 response_format，extra 带 tools/tool_choice
    assert client.complete([{"role": "user", "content": "x"}], "r").ok
    rf, extra = seen[-1]
    assert rf is None
    assert extra == {"chat_template_kwargs": {"enable_thinking": False},
                     "tools": tools, "tool_choice": "auto"}

    # 剥离调用：FC 关闭 → json_object 生效，extra 只剩原 extra_body
    assert client.complete([{"role": "user", "content": "x"}], "r",
                            strip_tools=True).ok
    rf, extra = seen[-1]
    assert rf == {"type": "json_object"}
    assert extra == {"chat_template_kwargs": {"enable_thinking": False}}

    # 状态不变：剥离后再普通调用，工具模式原样恢复
    assert client.complete([{"role": "user", "content": "x"}], "r").ok
    rf, extra = seen[-1]
    assert rf is None
    assert extra["tool_choice"] == "auto" and extra["tools"] == tools
    assert client.extra_body == eb  # 原体未被变异


def test_openai_client_json_fallback_on_status_400():
    """火山网关兼容：json_object 不被支持时报泛化 400 UpstreamError
    （无 response_format 字样）——按状态码识别并降级重试。"""
    class Upstream400(RuntimeError):
        status_code = 400

    calls = []

    def transport(model, messages, temperature, response_format, extra_body,
                  max_tokens=None, include_usage=None):
        calls.append(response_format)
        if len(calls) == 1:
            raise Upstream400("upstream error: 400 Bad Request")
        return {"choices": [{"message": {"content": "[]"}}], "usage": {}}

    client = OpenAIClient("m", transport=transport, request_interval=0,
                          max_retries=3)
    resp = client.complete([{"role": "user", "content": "x"}], "r",
                            strip_tools=True)
    assert resp.ok and resp.content == "[]"
    assert calls[0] == {"type": "json_object"} and calls[1] is None


def test_openai_client_json_fallback_not_triggered_in_fc_mode():
    """FC 循环轮（strip_tools=False）不下发 rf——其 400 与 json 模式
    无关，不触发降级重试（避免空耗尝试次数）。"""
    class Upstream400(RuntimeError):
        status_code = 400

    calls = []

    def transport(model, messages, temperature, response_format, extra_body,
                  max_tokens=None, include_usage=None):
        calls.append((response_format, extra_body))
        raise Upstream400("upstream error: 400 Bad Request")

    tools = [{"type": "function",
              "function": {"name": "bocha_search", "parameters": {}}}]
    client = OpenAIClient("m", transport=transport, request_interval=0,
                          max_retries=3, tools=tools, tool_choice="auto")
    resp = client.complete([{"role": "user", "content": "x"}], "r")
    assert not resp.ok
    assert all(rf is None for rf, _ in calls)  # 全程无 rf 下发
    assert len(calls) == 3  # 3 次尝试全是原始请求，无降级路径


def test_openai_call_timeout_flows_through_transport(monkeypatch):
    """全链路（_build_transport 真路径 + 假 SDK）：总时限超限走重试梯，
    每次尝试开新流且旧流被掐断，耗尽后 ok=False 且 error 带「总时限」。"""
    streams = []

    def create(**kwargs):
        stream = _FakeStream(
            [{"choices": [{"delta": {"content": "x"}, "finish_reason": None}]}
             for _ in range(100)], per_chunk_sleep=0.02)
        streams.append(stream)
        return stream

    class FakeHttpClient:
        def __init__(self, **kwargs):
            pass

        def send(self, request, **kwargs):
            return SimpleNamespace(status_code=200)

    def fake_openai(**kwargs):
        return SimpleNamespace(chat=SimpleNamespace(
            completions=SimpleNamespace(create=create)))

    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key")
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(
        OpenAI=fake_openai, DefaultHttpxClient=FakeHttpClient))
    client = OpenAIClient("m", request_interval=0, max_retries=2,
                          call_timeout=0.1)

    resp = client.complete([{"role": "user", "content": "x"}], "r")

    assert not resp.ok
    assert "总时限" in resp.raw["error"]
    assert len(streams) == 2  # max_retries 次尝试各开新流
    assert all(s.closed == 1 for s in streams)


def test_drain_stream_watchdog_unblocks_stuck_recv():
    """假死形态（ec86 事故）：迭代线程卡死在底层 recv，chunk 永不到达，
    逐 chunk 检查无机会执行——watchdog 到点 shutdown 底层 socket，卡死
    的 recv 必须被解除，并识别为总超时。"""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    stuck = socket.socket()
    stuck.settimeout(30)  # 模拟 SDK 有读取超时的 socket
    stuck.connect(listener.getsockname())
    peer, _ = listener.accept()
    # 保持对端打开且不发数据，避免 recv 提前收到 EOF。
    try:
        network = SimpleNamespace(_sock=stuck)
        connection = SimpleNamespace(_network_stream=network)
        inner = SimpleNamespace(_connection=connection)
        bound = SimpleNamespace(_stream=inner)
        response = SimpleNamespace(stream=bound, is_closed=False)

        class StuckStream:
            """openai Stream 假体：__next__ 阻塞在真 socket 的 recv。"""

            def __init__(self):
                self.response = response
                self.closed = 0

            def __iter__(self):
                return self

            def __next__(self):
                data = stuck.recv(4096)  # 卡死点：chunk 永不到达
                if not data:
                    raise StopIteration
                return _chunk({"choices": [{"delta": {"content": "x"}}]})

            def close(self):
                self.closed += 1
                stuck.close()

        stream = StuckStream()
        outcome = {}

        def run():
            try:
                outcome["raw"] = _drain_stream(stream, call_timeout=0.3, model="m")
            except BaseException as e:  # noqa: BLE001 —— 记录传播的异常
                outcome["exc"] = e

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(timeout=10)  # watchdog 0.3s 掐断 + 富余
        assert not worker.is_alive(), "watchdog 未能解除卡死的 recv（悬挂）"
        assert isinstance(outcome.get("exc"), LLMCallTimeout)
        assert stream.closed >= 1  # 掐断路径也统一 close 收口
    finally:
        peer.close()
        stuck.close()
        listener.close()


def test_watchdog_connection_error_classification():
    from tagplatform.capabilities.llm.outcomes import classify, from_exception

    class APIConnectionError(Exception):
        pass

    class Stream:
        def __init__(self):
            self.closed = threading.Event()

        def __iter__(self):
            self.closed.wait(2)
            raise APIConnectionError("Connection error.")

        def close(self):
            self.closed.set()

    with pytest.raises(LLMCallTimeout) as err:
        _drain_stream(Stream(), 0.05, "m")
    assert isinstance(err.value.__cause__, APIConnectionError)
    assert classify(from_exception(err.value)) == "total_timeout"

    stream = Stream()
    stream.close()
    with pytest.raises(APIConnectionError) as err:
        _drain_stream(stream, 30, "m")
    assert classify(from_exception(err.value)) == "transport"
