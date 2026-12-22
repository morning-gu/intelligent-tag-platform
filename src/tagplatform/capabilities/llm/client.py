"""OpenAI 兼容 LLM 客户端：transport 可注入便于测试，openai SDK 懒导入。

不做输出解析——解析在 services/generation/closed/parse.py（生成域，四层重构 Task 4 迁入），
重试解析在任务执行器（任务 8）。本层只负责：传输、重试、response_format 降级、限速间隔、
传输超时三件套（connect/read/call 总时限，2026-12-13 端点假死/滴流事故后引入）
+ watchdog 强制掐断（2026-12-14 ec86 悬挂事故：迭代线程卡死在底层
recv，chunk 永不到达，逐 chunk 检查无机会执行）、
usage 记录。不做响应磁盘缓存（YAGNI，接口允许后加）。
"""
from __future__ import annotations

import os
import socket
import threading
import time
from dataclasses import dataclass
from time import perf_counter
from typing import Callable

from tagplatform.capabilities.llm.timing import timed_http_send, timed_request
from tagplatform.capabilities.tool_protocol import ToolCall, ToolChoice, parse_tool_calls
from tagplatform.settings import Settings

from .scheduling import check_cancelled, scheduled
from .tool_calling import (
    UNSET,
    detect_parallel_tool_calls_error,
    detect_tool_choice_error,
    has_only_function_tools,
    is_active_function_calling,
)

Transport = Callable[[str, list[dict], float, dict | None, dict | None, int | None], dict]


class LLMCallTimeout(RuntimeError):
    """LLM 流式响应超过单次请求总时限（滴流形态的兜底防线）。"""


def _httpx2_timeout(connect: float, read: float):
    """SDK http 客户端超时：connect/read 显式，write/pool 维持 SDK 默认
    600s（多帧 base64 上传不随 read 收紧）。"""
    import httpx2

    return httpx2.Timeout(600.0, connect=connect, read=read)


def _merge_tool_call_delta(pending: dict[int, dict], deltas: list) -> None:
    """按 index 合并流式 `delta.tool_calls[]` 分片（OpenAI 增量协议）。

    每个分片形如 `{"index": 0, "id": "call_1", "function": {"name": "s",
    "arguments": "{\"q"}}`——id/name 只在首片带（首个非空即定），
    arguments 是跨片拼接的字符串分片。若网关省略/置空 `index`，按 id
    复用已有槽位或按新 id 顺序分配槽位。结果列表在 _drain_stream 收尾时
    按 index 排序产出。
    """
    for delta in deltas or []:
        if not isinstance(delta, dict):
            continue
        raw_index = delta.get("index")
        delta_id = delta.get("id")
        if isinstance(raw_index, int) and not isinstance(raw_index, bool):
            index = raw_index
        elif delta_id:
            existing = next(
                (i for i, slot in pending.items() if slot.get("id") == delta_id),
                None,
            )
            index = existing if existing is not None else (max(pending) + 1 if pending else 0)
        else:
            index = max(pending) if pending else 0
        slot = pending.setdefault(
            index,
            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
        )
        if delta_id:
            slot["id"] = delta_id
        if delta.get("type"):
            slot["type"] = delta["type"]
        function = delta.get("function")
        if isinstance(function, dict):
            if function.get("name"):
                slot["function"]["name"] = function["name"]
            args_piece = function.get("arguments")
            if isinstance(args_piece, str) and args_piece:
                slot["function"]["arguments"] += args_piece


def _drain_stream(stream, call_timeout: float, model: str) -> dict:
    """消费 SDK 流式补全并按单次请求总时限守卫，任何退出路径都 close 流。

    三种挂起形态三道防线：全静默（200 头后零字节）由 httpx2 read 超时触发
    APITimeoutError；滴流（偶发字节不断重置 per-read 计时器）由逐 chunk 的
    总时限检查兜底；假死（迭代线程卡死在底层 recv，chunk 永不到达，检查
    代码无机会执行——2026-12-14 ec86 事故：worker 线程悬挂 1h+，cancel
    与 complete 重试全部失效）由 watchdog 线程兜底——到总时限点对底层
    socket 执行 shutdown，把卡死的 recv 强制变成 OSError，走传输异常统一
    退避重试。正常完成时 watchdog 静默退出，close 幂等无害，收口统一。
    """
    started = perf_counter()
    content_parts: list[str] = []
    finish_reason: str | None = None
    response_model: str | None = None
    usage: dict = {}
    tool_calls: dict[int, dict] = {}
    deadline = started + call_timeout

    def _hard_close(target) -> None:
        """从另一线程强制掐断在途流（watchdog 到点回调）。

        shutdown 底层 socket 使阻塞中的 recv 立即以 OSError 返回（close
        在 Windows 上不保证唤醒另一线程的阻塞读，shutdown 才是可靠手段）。
        对象链逐层 getattr 探测（openai Stream.response → httpx2
        Response.stream._stream → httpcore2 字节流._connection →
        HTTP11Connection._network_stream（SyncStream/SSLStream 共享
        _sock）→ 原生 socket），任一环节缺失则退回 close 兜底；响应已
        正常收尾（is_closed）则直接退出，不碰已回池的连接。
        """
        try:
            response = getattr(target, "response", None)
            if getattr(response, "is_closed", False):
                return  # 正常收尾竞态：连接已回池复用，不可再动其 socket
            response_stream = getattr(response, "stream", None)
            inner = getattr(response_stream, "_stream", None)
            connection = getattr(inner, "_connection", None)
            network_stream = (getattr(connection, "_network_stream", None)
                              if connection is not None
                              else getattr(inner, "_network_stream", None))
            sock = getattr(network_stream, "_sock", None)
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # 已断线/竞态：交给 close 兜底
        close = getattr(target, "close", None)
        if close is not None:
            try:
                close()
            except Exception:  # noqa: BLE001 —— 掐断路径不允许新异常逃逸
                pass

    watchdog = threading.Timer(deadline - perf_counter(), _hard_close,
                                args=(stream,))
    watchdog.daemon = True
    watchdog.start()
    try:
        for chunk in stream:
            check_cancelled()
            if perf_counter() > deadline:
                raise LLMCallTimeout(
                    f"LLM 流式响应超过 {call_timeout:.0f}s 总时限（滴流疑似"
                    "端点假死，掐断重试）")
            d = chunk.model_dump() if hasattr(chunk, "model_dump") else {}
            response_model = d.get("model") or response_model
            choices = d.get("choices", [])
            if choices:
                choice = choices[0]
                if choice.get("finish_reason") is not None:
                    finish_reason = choice["finish_reason"]
                delta = choice.get("delta") or {}
                c = delta.get("content")
                if c:
                    content_parts.append(c)
                _merge_tool_call_delta(tool_calls, delta.get("tool_calls"))
            if d.get("usage"):
                usage = d["usage"]
    finally:
        watchdog.cancel()
        close = getattr(stream, "close", None)
        if close is not None:
            close()
    # tool_calls 仅非空时附键：现有测试对 message 形状有精确断言（无工具
    # 调用的流不能多出空键）
    message: dict = {"content": "".join(content_parts)}
    if tool_calls:
        message["tool_calls"] = [tool_calls[i] for i in sorted(tool_calls)]
    return {"choices": [{"message": message, "finish_reason": finish_reason}],
            "usage": usage, "model": model, "response_model": response_model}


@dataclass
class LLMResponse:
    content: str
    usage: dict
    raw: dict
    ok: bool
    # function-calling 轮次的模型工具调用（[{"id","type","function":{"name",
    # "arguments"}}]）：非工具轮次为 None。带默认值——既有测试按 4 位置参
    # 构造，不破坏
    tool_calls: list | None = None

    @property
    def finish_reason(self) -> str | None:
        raw = self.raw or {}
        choices = raw.get("choices") or [{}]
        return choices[0].get("finish_reason") or raw.get("finish_reason")

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)

    def parsed_tool_calls(self) -> list[ToolCall]:
        return parse_tool_calls(self.tool_calls)


class OpenAIClient:
    def __init__(self, model: str, base_url_env: str = "OPENAI_BASE_URL",
                 api_key_env: str = "OPENAI_API_KEY", temperature: float = 0.7,
                 request_interval: float = 0.5, transport: Transport | None = None,
                 max_retries: int = 3, extra_body: dict | None = None,
                 max_tokens: int | None = None, connect_timeout: float = 5.0,
                 read_timeout: float = 60.0, call_timeout: float = 1200.0,
                 inflight_sem: threading.BoundedSemaphore | None = None,
                 tools: list[dict] | None = None,
                 tool_choice: ToolChoice | None = None,
                 parallel_tool_calls: bool | None = None):
        self.model = model
        self.base_url_env = base_url_env
        self.api_key_env = api_key_env
        self.temperature = temperature
        self.request_interval = request_interval
        self.max_retries = max_retries
        self.extra_body = dict(extra_body) if extra_body else {}
        # 输出上限：推理模型偶尔会把思考写爆（实测一次复核烧了 27k tokens），
        # 只在需要卡住延迟的调用点设置，生成主链不设
        self.max_tokens = max_tokens
        # 传输超时三件套：connect 建连；read 相邻 SSE 字节静默上限；
        # call 单次请求总时限（滴流兜底，见 _drain_stream）
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.call_timeout = call_timeout
        # 全进程在途预算（None=无限制，零行为变化）；Task 2 经 getattr 共享
        self.inflight_sem = inflight_sem
        # 默认工具定义：内置工具（[{"type": "web_search"}]）或 function tools；
        # 请求级可通过 complete(..., tools=...) 覆盖或传 tools=[] 禁用
        self.tools = list(tools) if tools else None
        # 默认工具选择策略（"auto"/"none"/"required"/{"type":"function",...}）
        self.tool_choice = tool_choice
        # 默认并行工具调用开关（None=不附加，由端点决定）
        self.parallel_tool_calls = parallel_tool_calls
        self._transport = transport
        self._transport_lock = threading.Lock()

    def _build_transport(self) -> Transport:
        """按环境变量构建真实 SDK transport（仅首次 complete 且未注入时调用）。"""
        base_url = os.environ.get(self.base_url_env)
        api_key = os.environ.get(self.api_key_env)
        if not base_url or not api_key:
            raise RuntimeError(
                f"环境变量 {self.base_url_env} / {self.api_key_env} 未设置"
                "（复制 .env.example 为 .env 并填入）")
        from openai import DefaultHttpxClient, OpenAI

        class TimedHttpClient(DefaultHttpxClient):
            def send(self, request, **kwargs):
                return timed_http_send(super().send, request, **kwargs)

        sdk = OpenAI(base_url=base_url, api_key=api_key,
                     http_client=TimedHttpClient(
                         timeout=_httpx2_timeout(self.connect_timeout,
                                                self.read_timeout)))

        def transport(model: str, messages: list[dict], temperature: float,
                      response_format: dict | None, extra_body: dict | None,
                      max_tokens: int | None = None) -> dict:
            kwargs: dict = {"model": model, "messages": messages,
                            "temperature": temperature, "stream": True}
            if max_tokens is not None:
                kwargs["max_tokens"] = max_tokens
            if response_format is not None:
                kwargs["response_format"] = response_format
            if extra_body:
                extra = dict(extra_body)
                if has_only_function_tools(extra.get("tools")):
                    # 标准 OpenAI function tools 走 SDK 顶层一等参数；内置工具
                    # （如 [{"type": "web_search"}]）仍留 extra_body
                    kwargs["tools"] = extra.pop("tools")
                    if "tool_choice" in extra:
                        kwargs["tool_choice"] = extra.pop("tool_choice")
                    if "parallel_tool_calls" in extra:
                        kwargs["parallel_tool_calls"] = extra.pop("parallel_tool_calls")
                if extra:
                    kwargs["extra_body"] = extra
            # fuyao 网关即使非流式也返回 SSE chunk，故显式 stream=True 并累积
            # （总时限守卫在 _drain_stream：逐 chunk 检查累计耗时，超限掐断）
            endpoint = sdk.with_options(max_retries=0) if scheduled() else sdk
            stream = endpoint.chat.completions.create(**kwargs)
            return _drain_stream(stream, self.call_timeout, model)

        return transport

    def _initialize(self):
        if self._transport is None:
            with self._transport_lock:
                if self._transport is None:
                    self._transport = self._build_transport()

    def _resolve_call_options(
        self,
        *,
        json_mode: bool | None = None,
        tools: list[dict] | None | object = UNSET,
        tool_choice: ToolChoice | None | object = UNSET,
        parallel_tool_calls: bool | None | object = UNSET,
    ) -> tuple[bool, list[dict] | None, ToolChoice | None, bool | None]:
        """合并实例默认与请求级覆盖，返回 (eff_json, eff_tools, eff_tool_choice, eff_parallel)。"""
        eff_tools = self.tools if tools is UNSET else (list(tools) if tools else None)
        eff_choice = self.tool_choice if tool_choice is UNSET else tool_choice
        eff_parallel = (
            self.parallel_tool_calls if parallel_tool_calls is UNSET else parallel_tool_calls
        )
        # OpenAI 协议禁止无 tools 时单独下发 tool_choice / parallel_tool_calls
        if not eff_tools:
            eff_choice = None
            eff_parallel = None
        active_fc = is_active_function_calling(eff_tools, eff_choice)
        if not active_fc:
            eff_parallel = None
        eff_json = (not active_fc) if json_mode is None else (bool(json_mode) and not active_fc)
        return eff_json, eff_tools, eff_choice, eff_parallel

    def complete_once(
        self,
        messages,
        *,
        json_mode: bool | None = None,
        tools: list[dict] | None | object = UNSET,
        tool_choice: ToolChoice | None | object = UNSET,
        parallel_tool_calls: bool | None | object = UNSET,
    ):
        """调度路径只发一次，等待退避和协议降级由调用协程管理。"""
        self._initialize()
        eff_json, eff_tools, eff_choice, eff_parallel = self._resolve_call_options(
            json_mode=json_mode,
            tools=tools,
            tool_choice=tool_choice,
            parallel_tool_calls=parallel_tool_calls,
        )
        sem = self.inflight_sem
        if sem is not None:
            while not sem.acquire(timeout=0.1):
                check_cancelled()
        try:
            check_cancelled()
            with timed_request(0, json_mode=eff_json):
                return self._call(
                    self._transport,
                    messages,
                    allow_json=eff_json,
                    tools=eff_tools,
                    tool_choice=eff_choice,
                    parallel_tool_calls=eff_parallel,
                )
        finally:
            if sem is not None:
                sem.release()

    def complete(
        self,
        messages: list[dict],
        run_id: str,
        *,
        json_mode: bool | None = None,
        tools: list[dict] | None | object = UNSET,
        tool_choice: ToolChoice | None | object = UNSET,
        parallel_tool_calls: bool | None | object = UNSET,
    ) -> LLMResponse:
        """单次补全：run_id 仅用于日志语境（缓存键在 pipeline 层构造）。

        重试语义：json_object / parallel_tool_calls / 非 auto tool_choice 不被
        端点支持 → 自动降级后立即重试（不耗退避）；其他传输异常 → 指数退避
        重试至多 max_retries 次，仍失败返回 ok=False（不抛异常，由上层决定
        任务失败语义）。退避与降级的空档不占在途槽（信号量在每次尝试的
        finally 先归还）。
        """
        self._initialize()
        time.sleep(self.request_interval)

        eff_json, eff_tools, eff_choice, eff_parallel = self._resolve_call_options(
            json_mode=json_mode,
            tools=tools,
            tool_choice=tool_choice,
            parallel_tool_calls=parallel_tool_calls,
        )
        last_err: Exception | None = None
        use_json = eff_json
        backoff = 0.0
        for attempt in range(self.max_retries):
            # acquire 在 timed_request 之前：每次尝试的计时不含信号量排队
            # （排队仅计入外层 complete 总时长）；口径取舍——传输计时纯净
            # 利于端点健康归因，排队归因靠 meta.llm_max_inflight 与外层总时长
            if self.inflight_sem is not None:
                self.inflight_sem.acquire()
            try:
                with timed_request(attempt, json_mode=use_json):
                    return self._call(
                        self._transport,
                        messages,
                        allow_json=use_json,
                        tools=eff_tools,
                        tool_choice=eff_choice,
                        parallel_tool_calls=eff_parallel,
                    )
            except Exception as e:  # noqa: BLE001 —— 传输层任何异常统一处理
                if use_json and _detect_json_format_error(e):
                    use_json = False   # 端点不支持 json_object → 降级后重试
                    continue
                if eff_parallel is not None and detect_parallel_tool_calls_error(e):
                    eff_parallel = None  # 端点不支持 parallel_tool_calls → 去掉后重试
                    continue
                if eff_choice not in (None, "auto", "none") and detect_tool_choice_error(e):
                    eff_choice = "auto"  # 端点不支持强制 tool_choice → 降级 auto 重试
                    continue
                last_err = e
                backoff = 0.5 * (2 ** attempt)
            finally:
                if self.inflight_sem is not None:
                    self.inflight_sem.release()
            # 退避睡眠放在 finally 归还之后：空档不占槽（spec §4.1），否则端点
            # 抖动时睡觉的请求蚕食其它 run 健康请求的全局预算
            time.sleep(backoff)
        return LLMResponse(content="", usage={}, raw={"error": str(last_err)}, ok=False)

    def _call(
        self,
        transport: Transport,
        messages: list[dict],
        allow_json: bool,
        *,
        tools: list[dict] | None | object = UNSET,
        tool_choice: ToolChoice | None | object = UNSET,
        parallel_tool_calls: bool | None | object = UNSET,
    ) -> LLMResponse:
        eff_json, eff_tools, eff_choice, eff_parallel = self._resolve_call_options(
            json_mode=allow_json,
            tools=tools,
            tool_choice=tool_choice,
            parallel_tool_calls=parallel_tool_calls,
        )
        rf = {"type": "json_object"} if eff_json else None
        # tools 合并进一次性 extra 副本（不变异 self.extra_body）：
        # _build_transport 对标准 function tools 提升至 SDK 一等参数，
        # 内置工具（如 [{"type":"web_search"}]）留在 extra_body
        extra: dict | None = None
        if eff_tools:
            extra = dict(self.extra_body) if self.extra_body else {}
            extra["tools"] = eff_tools
            if eff_choice is not None:
                extra["tool_choice"] = eff_choice
            if eff_parallel is not None:
                extra["parallel_tool_calls"] = eff_parallel
        elif self.extra_body:
            extra = self.extra_body
        raw = transport(self.model, messages, self.temperature, rf,
                        extra, self.max_tokens)
        message = raw.get("choices", [{}])[0].get("message", {})
        content = message.get("content", "")
        return LLMResponse(content=content or "", usage=raw.get("usage", {}),
                           raw=raw, ok=True,
                           tool_calls=message.get("tool_calls") or None)


def _detect_json_format_error(e: Exception) -> bool:
    """端点不支持 response_format=json_object 的错误文本识别。"""
    text = str(e).lower()
    return "response_format" in text or "json_object" in text or "json mode" in text


def make_llm_client(settings: Settings):
    """工厂：use_mock_llm → MockLLMClient（不联网）；否则 OpenAIClient。

    load_dotenv 放工厂内（而非模块顶层）保持 import 无副作用——README 的
    文档化步骤是 cp .env.example .env，此处负责把 .env 装入进程环境，
    否则该步骤是空操作。
    """
    from dotenv import load_dotenv
    load_dotenv()
    if settings.use_mock_llm:
        from tagplatform.capabilities.llm.mock import MockLLMClient  # 延迟导入避免 client↔mock 循环
        return MockLLMClient()
    return OpenAIClient(
        model=settings.llm_model,
        base_url_env=settings.llm_base_url_env,
        api_key_env=settings.llm_api_key_env,
        temperature=settings.llm_temperature,
        request_interval=settings.llm_request_interval,
        connect_timeout=settings.llm_connect_timeout,
        read_timeout=settings.llm_read_timeout,
        call_timeout=settings.llm_call_timeout,
        max_retries=settings.llm_max_retries,
        inflight_sem=threading.BoundedSemaphore(settings.llm_max_inflight),
        extra_body=dict(settings.llm_extra_body) if settings.llm_extra_body else None)
