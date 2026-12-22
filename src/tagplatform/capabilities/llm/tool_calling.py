"""LLM 请求的工具选项判断、降级识别和兼容适配。"""
from __future__ import annotations

import inspect
from dataclasses import dataclass, replace
from collections.abc import Callable, Sequence
from typing import Any

from tagplatform.capabilities.tool_protocol import ToolChoice

UNSET = object()


def is_function_tool(spec: Any) -> bool:
    """判断单个工具定义是否为标准 OpenAI function tool。"""
    return isinstance(spec, dict) and spec.get("type") == "function"


def has_only_function_tools(tools: Sequence[dict] | None) -> bool:
    """工具列表非空且全部为标准 OpenAI function tool 时返回 True。"""
    return bool(tools) and all(is_function_tool(t) for t in tools)


def is_active_function_calling(
    tools: Sequence[dict] | None,
    tool_choice: ToolChoice | None,
) -> bool:
    """判定当前请求是否启用活跃 function calling 语义（与 `json_object` 互斥）。

    语义矩阵：
    - `tools=None, tool_choice=None` -> False（普通调用：closed/open/websearch v5/v6）
    - `tools=[{"type":"web_search"}], tool_choice=None` -> False（服务端内置工具，保留 json_mode）
    - `tools=[fn_schema], tool_choice=None` -> True（标准 OpenAI 默认等效 "auto"）
    - `tools=[fn_schema], tool_choice="auto"|"required"|force_tool(...)` -> True
    - `tools=[fn_schema], tool_choice="none"` -> False（禁止调工具，交稿轮可启用 json_mode）
    """
    if not tools or tool_choice == "none":
        return False
    if tool_choice is not None:
        return True
    return any(is_function_tool(t) for t in tools)


@dataclass(frozen=True)
class LLMCallOptions:
    """一次请求的有效选项。降级仅修改本次请求，不改客户端默认值。"""

    json_mode: bool
    tools: list[dict] | None
    tool_choice: ToolChoice | None
    parallel_tool_calls: bool | None

    @classmethod
    def resolve(cls, client, *, json_mode=None, tools=UNSET, tool_choice=UNSET,
                parallel_tool_calls=UNSET) -> LLMCallOptions:
        if tools is UNSET:
            tools = getattr(client, "tools", None)
        if tool_choice is UNSET:
            tool_choice = getattr(client, "tool_choice", None)
        if parallel_tool_calls is UNSET:
            parallel_tool_calls = getattr(client, "parallel_tool_calls", None)
        tools = list(tools) if tools else None
        if not tools:
            tool_choice = None
        active = is_active_function_calling(tools, tool_choice)
        return cls(
            json_mode=not active and json_mode is not False,
            tools=tools,
            tool_choice=tool_choice,
            parallel_tool_calls=parallel_tool_calls if active else None,
        )

    def downgrade(self, signal: str) -> LLMCallOptions | None:
        if signal == "json_unsupported" and self.json_mode:
            return replace(self, json_mode=False)
        if signal == "parallel_tool_calls_unsupported" and self.parallel_tool_calls is not None:
            return replace(self, parallel_tool_calls=None)
        if signal == "tool_choice_unsupported" and self.tool_choice not in (None, "auto", "none"):
            return replace(self, tool_choice="auto")
        return None


def protocol_errors(message: str, status: int | None) -> dict[str, bool]:
    """保留所有协议线索。反代返回 500 时需有明确的参数拒绝信息。"""
    text = message.lower()
    rejected = any(marker in text for marker in (
        "unsupported", "not supported", "does not support", "incompatible",
        "not compatible", "not allowed", "only supports", "must be",
        "unknown parameter", "unrecognized", "unexpected keyword",
    ))
    if status == 500 and not rejected:
        return {}
    signals = {}
    if any(key in text for key in ("response_format", "json_object", "json mode")):
        signals["json_unsupported"] = True
    if "parallel_tool_calls" in text:
        signals["parallel_tool_calls_unsupported"] = True
    if "tool_choice" in text and (rejected or any(
        marker in text for marker in ("invalid", "only", "auto", "none")
    )):
        signals["tool_choice_unsupported"] = True
    return signals


def supported_kwargs(fn: Callable[..., Any], kwargs: dict[str, Any]) -> dict[str, Any]:
    """按目标函数签名筛选其接受的关键字参数（兼容精简测试桩）。"""
    if not kwargs:
        return {}
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return kwargs
    params = sig.parameters.values()
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params):
        return kwargs
    accepted = {
        p.name
        for p in params
        if p.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    }
    return {k: v for k, v in kwargs.items() if k in accepted}
