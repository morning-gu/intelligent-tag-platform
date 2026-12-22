"""按任务记录阶段、模型调用及底层请求的墙钟耗时。"""
from __future__ import annotations

from asyncio import CancelledError
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from hashlib import sha256
from time import perf_counter

from .outcomes import classify, from_exception
from .tool_calling import UNSET, LLMCallOptions, supported_kwargs

_audit: ContextVar[dict | None] = ContextVar("llm_timing_audit", default=None)
_stage: ContextVar[str | None] = ContextVar("llm_timing_stage", default=None)
_call: ContextVar[dict | None] = ContextVar("llm_timing_call", default=None)
_request: ContextVar[dict | None] = ContextVar("llm_timing_request", default=None)


def elapsed_ms(started: float) -> int:
    return round((perf_counter() - started) * 1000)


def current_timing() -> dict | None:
    return _audit.get()


@contextmanager
def timing_audit(*, detailed: bool = False):
    audit = {"stages_ms": {}, "model_calls": []}
    if detailed:
        audit.update(stage_details={}, embedding_requests=[])
    token = _audit.set(audit)
    try:
        yield audit
    finally:
        _audit.reset(token)


def audit_stage(name, **details):
    audit = _audit.get()
    if audit is not None and "stage_details" in audit:
        audit["stage_details"][name] = details


def detailed_audit_enabled():
    audit = _audit.get()
    return audit is not None and "stage_details" in audit


@contextmanager
def timed_embedding(model, texts):
    audit = _audit.get()
    if audit is None or "embedding_requests" not in audit:
        yield None
        return
    record = {"stage": _stage.get(), "model": model, "inputs": texts, "count": len(texts)}
    audit["embedding_requests"].append(record)
    started = perf_counter()
    try:
        yield record
    except Exception as exc:
        record.update(ok=False, error=str(exc))
        raise
    else:
        record["ok"] = True
    finally:
        record["elapsed_ms"] = elapsed_ms(started)


def _message_snapshot(messages):
    def snapshot_part(part):
        if part.get("type") != "image_url":
            return part
        url = part["image_url"]["url"]
        if url.startswith("data:"):
            return {"type": "image_url", "data_sha256": sha256(url.encode()).hexdigest()}
        return part

    return [
        {**message, "content": [snapshot_part(part) for part in message["content"]]}
        if isinstance(message.get("content"), list) else message
        for message in messages
    ]


def timed_stage(name, fn, *args, **kwargs):
    audit = _audit.get()
    if audit is None:
        return fn(*args, **kwargs)
    token = _stage.set(name)
    started = perf_counter()
    try:
        return fn(*args, **kwargs)
    finally:
        audit["stages_ms"][name] = elapsed_ms(started)
        _stage.reset(token)


async def async_stage(name, fn, *args, **kwargs):
    token = _stage.set(name)
    started = perf_counter()
    try:
        return await fn(*args, **kwargs)
    finally:
        if (audit := _audit.get()) is not None:
            audit["stages_ms"][name] = elapsed_ms(started)
        _stage.reset(token)


def timed_complete(
    client,
    messages,
    run_id,
    metadata=None,
    *,
    attempt: int = 0,
    recovery: bool = False,
    options: LLMCallOptions | None = None,
    json_mode: bool | None = None,
    tools=UNSET,
    tool_choice=UNSET,
    parallel_tool_calls=UNSET,
):
    tool_kwargs = {}
    if tools is not UNSET:
        tool_kwargs["tools"] = tools
    if tool_choice is not UNSET:
        tool_kwargs["tool_choice"] = tool_choice
    if parallel_tool_calls is not UNSET:
        tool_kwargs["parallel_tool_calls"] = parallel_tool_calls

    def invoke():
        if metadata and hasattr(client, "complete_once"):
            call_kwargs = dict(json_mode=metadata["json_mode"], **tool_kwargs)
            return client.complete_once(messages, **supported_kwargs(client.complete_once, call_kwargs))
        call_kwargs = dict(tool_kwargs)
        if json_mode is not None:
            call_kwargs["json_mode"] = json_mode
        return client.complete(messages, run_id, **supported_kwargs(client.complete, call_kwargs))

    audit = _audit.get()
    if audit is None:
        return invoke()
    record = {"stage": _stage.get(), "run_id": run_id,
              "model": getattr(client, "model", None), "attempt": attempt,
              "recovery": recovery, "requests": []}
    if metadata:
        record.update(metadata, started_at=datetime.now(timezone.utc).isoformat())
    audit["model_calls"].append(record)
    detailed = "stage_details" in audit
    if detailed:
        record["messages"] = _message_snapshot(messages)
        if tools is not UNSET and tools:
            record["tools"] = tools
        if tool_choice is not UNSET and tool_choice is not None:
            record["tool_choice"] = tool_choice
    started = perf_counter()
    token = _call.set(record)
    try:
        result = invoke()
        record["ok"] = getattr(result, "ok", True)
        if metadata:
            raw = result.raw or {}
            record.update(usage=result.usage, model=raw.get("response_model") or raw.get("model") or record["model"],
                          finish_reason=(raw.get("choices") or [{}])[0].get("finish_reason") or raw.get("finish_reason"),
                          signal=classify(result, options=options))
            for key in ("status_code", "code", "timeout_type", "retry_after"):
                if key in raw:
                    record[key] = raw[key]
        if detailed:
            response_record = {
                "content": result.content, "usage": result.usage, "raw": result.raw,
            }
            if getattr(result, "tool_calls", None):
                response_record["tool_calls"] = result.tool_calls
            record["response"] = response_record
        return result
    except CancelledError:
        record.update(ok=False, error="cancelled")
        raise
    except Exception as exc:
        record.update(ok=False, error=type(exc).__name__)
        if metadata:
            failure = from_exception(exc)
            record.update(signal=classify(failure, options=options))
            for key in ("status_code", "code", "timeout_type", "retry_after"):
                if failure.raw.get(key) is not None:
                    record[key] = failure.raw[key]
        raise
    finally:
        record["elapsed_ms"] = elapsed_ms(started)
        if metadata and (record["requests"] or (hasattr(client, "complete_once") and "error" in record)):
            # 全局信号量等待和客户端初始化属于排队，实际调用由单次传输计时。
            transport_ms = sum(r["elapsed_ms"] for r in record["requests"])
            record["queue_ms"] = record.get("queue_ms", 0) + max(0, record["elapsed_ms"] - transport_ms)
            record["elapsed_ms"] = transport_ms
        if metadata:
            record["finished_at"] = datetime.now(timezone.utc).isoformat()
        _call.reset(token)


@contextmanager
def timed_request(attempt: int, *, json_mode: bool):
    call = _call.get()
    if call is None:
        yield
        return
    record = {"attempt": attempt, "json_mode": json_mode}
    call["requests"].append(record)
    if "request_id" in call:
        call["started_at"] = datetime.now(timezone.utc).isoformat()
    started = perf_counter()
    token = _request.set(record)
    try:
        yield
    except (Exception, CancelledError) as exc:
        record.update(ok=False, error=type(exc).__name__)
        if (status := getattr(exc, "status_code", None)) is not None:
            record["status_code"] = status
        raise
    else:
        record["ok"] = True
    finally:
        record["elapsed_ms"] = elapsed_ms(started)
        _request.reset(token)


def timed_http_send(send, request, **kwargs):
    """记录 SDK 内部重试的每次发送。流式正文耗时计入外层请求。"""
    active = _request.get()
    if active is None:
        return send(request, **kwargs)
    sends = active.setdefault("http_sends", [])
    record = {"attempt": len(sends)}
    sends.append(record)
    started = perf_counter()
    try:
        response = send(request, **kwargs)
        record["status_code"] = response.status_code
        return response
    except Exception as exc:
        record["error"] = type(exc).__name__
        raise
    finally:
        record["headers_elapsed_ms"] = elapsed_ms(started)
