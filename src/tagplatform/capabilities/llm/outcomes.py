"""开放请求的网关信号。仅有明确规模信号才允许评分层缩小批次。"""

from email.utils import parsedate_to_datetime
from math import isfinite
from time import time

import httpx2


def retry_after(value):
    if value is not None:
        try:
            seconds = float(value)
            return max(0, seconds) if isfinite(seconds) else None
        except (TypeError, ValueError):
            try:
                return max(0, parsedate_to_datetime(str(value)).timestamp() - time())
            except (TypeError, ValueError, OverflowError):
                pass
    return None


def from_exception(exc):
    from .client import LLMCallTimeout, LLMResponse, _detect_json_format_error
    from .tool_calling import detect_parallel_tool_calls_error, detect_tool_choice_error

    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) or {}
    # 流式错误事件可能只有 SDK 的 body，没有 HTTP 响应头。
    body = getattr(exc, "body", None)
    detail = body.get("error", body) if isinstance(body, dict) else {}
    if not isinstance(detail, dict):
        detail = {}
    name = type(exc).__name__
    status = (getattr(exc, "status_code", None) or getattr(response, "status_code", None)
              or detail.get("status_code") or detail.get("status"))
    raw = dict(error=detail.get("message") or str(exc), status_code=status,
               code=getattr(exc, "code", None) or detail.get("code"), error_type=name,
               retry_after=retry_after(headers.get("retry-after") or headers.get("Retry-After")))
    if isinstance(exc, LLMCallTimeout):
        raw["timeout_type"] = "total"
    elif isinstance(exc, (httpx2.LocalProtocolError, httpx2.UnsupportedProtocol)):
        pass  # 本地请求构造错误，原样重试无效。
    elif isinstance(exc, (OSError, httpx2.TransportError, httpx2.DecodingError)) or name in (
        "APIConnectionError", "APITimeoutError"
    ):
        raw["transport"] = True
        if "Timeout" in name:
            raw["timeout_type"] = "connect" if "Connect" in name else "read"
    elif _detect_json_format_error(exc):
        raw["json_unsupported"] = True
    elif detect_parallel_tool_calls_error(exc):
        raw["parallel_tool_calls_unsupported"] = True
    elif detect_tool_choice_error(exc):
        raw["tool_choice_unsupported"] = True
    return LLMResponse("", {}, raw, False)


def classify(response):
    raw = response.raw or {}
    reason = (raw.get("choices") or [{}])[0].get("finish_reason") or raw.get("finish_reason")
    if reason in ("length", "max_tokens"):
        return "length"
    if response.ok:
        return "ok"
    error = raw.get("error")
    detail = error if isinstance(error, dict) else {}
    status = raw.get("status_code") or raw.get("http_status") or detail.get("status")
    code = raw.get("code") or detail.get("code")
    if status in (401, 403):
        return "auth"
    if status == 429 or code == "rate_limit_exceeded":
        return "rate_limit"
    if code in ("material_too_long", "fixed_context_exceeded") or raw.get("fixed_context_exceeded"):
        return "fixed_context"
    if status == 413 or code in ("context_length_exceeded", "context_window_exceeded", "input_too_long") or (
        status == 400 and any(marker in str(error).lower() for marker in (
            "maximum context length", "context length exceeded", "prompt is too long", "too many tokens"
        ))
    ):
        return "context"
    if raw.get("timeout_type") == "total" or code == "generation_timeout":
        return "total_timeout"
    if status in (408, 500, 502, 503, 504) or raw.get("transport") or (
        raw.get("timeout_type") in ("connect", "read") or error == "timeout"
    ):
        return "transport"
    if raw.get("json_unsupported"):
        return "json_unsupported"
    if raw.get("parallel_tool_calls_unsupported"):
        return "parallel_tool_calls_unsupported"
    if raw.get("tool_choice_unsupported"):
        return "tool_choice_unsupported"
    return "fatal"
