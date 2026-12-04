"""按任务记录阶段、模型调用及底层请求的墙钟耗时。"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

_audit: ContextVar[dict | None] = ContextVar("llm_timing_audit", default=None)
_stage: ContextVar[str | None] = ContextVar("llm_timing_stage", default=None)
_call: ContextVar[dict | None] = ContextVar("llm_timing_call", default=None)
_request: ContextVar[dict | None] = ContextVar("llm_timing_request", default=None)


def elapsed_ms(started: float) -> int:
    return round((perf_counter() - started) * 1000)


def current_timing() -> dict | None:
    return _audit.get()


@contextmanager
def timing_audit():
    audit = {"stages_ms": {}, "model_calls": []}
    token = _audit.set(audit)
    try:
        yield audit
    finally:
        _audit.reset(token)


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


def timed_complete(client, messages, run_id, *, attempt: int = 0, recovery: bool = False):
    audit = _audit.get()
    if audit is None:
        return client.complete(messages, run_id)
    record = {"stage": _stage.get(), "run_id": run_id,
              "model": getattr(client, "model", None), "attempt": attempt,
              "recovery": recovery, "requests": []}
    audit["model_calls"].append(record)
    started = perf_counter()
    token = _call.set(record)
    try:
        result = client.complete(messages, run_id)
        record["ok"] = getattr(result, "ok", True)
        return result
    except Exception as exc:
        record.update(ok=False, error=type(exc).__name__)
        raise
    finally:
        record["elapsed_ms"] = elapsed_ms(started)
        _call.reset(token)


@contextmanager
def timed_request(attempt: int, *, json_mode: bool):
    call = _call.get()
    if call is None:
        yield
        return
    record = {"attempt": attempt, "json_mode": json_mode}
    call["requests"].append(record)
    started = perf_counter()
    token = _request.set(record)
    try:
        yield
    except Exception as exc:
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
