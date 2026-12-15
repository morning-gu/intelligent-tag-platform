"""开放请求的网关信号。仅有明确规模信号才允许评分层缩小批次。"""

from email.utils import parsedate_to_datetime
from time import time


def retry_after(value):
    if value is not None:
        try:
            return max(0, float(value))
        except (TypeError, ValueError):
            try:
                return max(0, parsedate_to_datetime(str(value)).timestamp() - time())
            except (TypeError, ValueError, OverflowError):
                pass
    return None


def from_exception(exc):
    from .client import LLMCallTimeout, LLMResponse, _detect_json_format_error

    headers = getattr(getattr(exc, "response", None), "headers", {})
    name = type(exc).__name__
    raw = dict(error=str(exc), status_code=getattr(exc, "status_code", None),
               code=getattr(exc, "code", None), error_type=name,
               retry_after=retry_after(headers.get("retry-after") or headers.get("Retry-After")))
    if isinstance(exc, LLMCallTimeout):
        raw["timeout_type"] = "total"
    elif isinstance(exc, (TimeoutError, ConnectionError, OSError)) or name in (
        "APIConnectionError", "APITimeoutError", "ReadTimeout", "ConnectTimeout",
        "ConnectError", "ReadError", "RemoteProtocolError"
    ):
        raw["transport"] = True
        if "Timeout" in name:
            raw["timeout_type"] = "connect" if "Connect" in name else "read"
    elif _detect_json_format_error(exc):
        raw["json_unsupported"] = True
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
    if code in ("context_length_exceeded", "context_window_exceeded", "input_too_long") or (
        status in (400, 413) and "maximum context length" in str(error).lower()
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
    return "fatal"
