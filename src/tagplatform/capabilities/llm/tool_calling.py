"""标准 OpenAI Function Calling 协议辅助模块（纯标准库，零外部依赖）。

职责边界：
- 定义 `UNSET` 哨兵、`ToolChoice` 类型与 `ToolCall` 结构化解析对象；
- 构造与校验 OpenAI `tools` / `tool_choice` schema；
- 提供标准 `assistant(tool_calls)` 与 `role="tool"` 消息构造器；
- 判定当前请求是否处于活跃 function calling 语义（与服务端内置工具区分）；
- 检测端点不支持 `tool_choice` / `parallel_tool_calls` 的协议错误，供降级重试；
- 按调用方签名过滤可选关键字参数，兼容精简测试桩（仅收 `messages, run_id`）。
"""
from __future__ import annotations

import inspect
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

UNSET: Any = object()

ToolChoice = Literal["auto", "none", "required"] | dict[str, Any]

_TOOL_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def _validate_tool_name(name: str) -> str:
    if not isinstance(name, str) or not _TOOL_NAME_RE.match(name):
        raise ValueError(
            f"工具名 {name!r} 非法：须匹配 ^[a-zA-Z0-9_-]{{1,64}}$"
        )
    return name


def force_tool(name: str) -> dict[str, Any]:
    """构造强制调用指定 function 工具的 `tool_choice` 对象。"""
    return {"type": "function", "function": {"name": _validate_tool_name(name)}}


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


def function_tool_schema(
    name: str,
    description: str,
    parameters: dict[str, Any],
    *,
    strict: bool | None = None,
) -> dict[str, Any]:
    """构造并校验标准 OpenAI function tool schema。"""
    _validate_tool_name(name)
    if not isinstance(parameters, dict) or parameters.get("type") != "object":
        raise ValueError(f"工具 {name!r} 的 parameters 须为 type='object' 的 JSON Schema dict")
    function: dict[str, Any] = {
        "name": name,
        "description": description,
        "parameters": parameters,
    }
    if strict is not None:
        function["strict"] = strict
    return {"type": "function", "function": function}


@dataclass(frozen=True)
class ToolCall:
    """解析后的单个模型工具调用。"""

    id: str
    name: str
    raw_arguments: str
    arguments: dict[str, Any] | None
    parse_error: str = ""
    type: str = "function"

    @property
    def ok(self) -> bool:
        return self.arguments is not None and not self.parse_error

    def to_openai_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "function": {
                "name": self.name,
                "arguments": self.raw_arguments,
            },
        }


def parse_tool_call(raw_call: dict[str, Any] | ToolCall) -> ToolCall:
    """将 OpenAI tool_call dict 解析为 `ToolCall`（解析失败不抛异常，写入 `parse_error`）。"""
    if isinstance(raw_call, ToolCall):
        return raw_call
    call_id = str(raw_call.get("id") or "")
    call_type = str(raw_call.get("type") or "function")
    function = raw_call.get("function") if isinstance(raw_call.get("function"), dict) else {}
    name = str(function.get("name") or "")
    raw_args = function.get("arguments")

    if raw_args is None or (isinstance(raw_args, str) and not raw_args.strip()):
        return ToolCall(
            id=call_id,
            name=name,
            raw_arguments="" if raw_args is None else raw_args,
            arguments={},
            type=call_type,
        )
    if isinstance(raw_args, dict):
        return ToolCall(
            id=call_id,
            name=name,
            raw_arguments=json.dumps(raw_args, ensure_ascii=False),
            arguments=dict(raw_args),
            type=call_type,
        )
    if not isinstance(raw_args, str):
        return ToolCall(
            id=call_id,
            name=name,
            raw_arguments=str(raw_args),
            arguments=None,
            parse_error="工具参数须为 JSON 对象字符串",
            type=call_type,
        )
    try:
        decoded = json.loads(raw_args)
    except (TypeError, ValueError) as exc:
        return ToolCall(
            id=call_id,
            name=name,
            raw_arguments=raw_args,
            arguments=None,
            parse_error=f"工具参数 JSON 解析失败：{exc}",
            type=call_type,
        )
    if not isinstance(decoded, dict):
        return ToolCall(
            id=call_id,
            name=name,
            raw_arguments=raw_args,
            arguments=None,
            parse_error="工具参数须为 JSON 对象",
            type=call_type,
        )
    return ToolCall(
        id=call_id,
        name=name,
        raw_arguments=raw_args,
        arguments=decoded,
        type=call_type,
    )


def parse_tool_calls(
    raw_calls: Sequence[dict[str, Any] | ToolCall] | None,
) -> list[ToolCall]:
    """批量解析 tool_calls 列表。"""
    if not raw_calls:
        return []
    return [parse_tool_call(call) for call in raw_calls]


def assistant_tool_call_message(
    content: str | None,
    tool_calls: Sequence[dict[str, Any] | ToolCall],
) -> dict[str, Any]:
    """构造标准 OpenAI `assistant` 工具调用回填消息。"""
    return {
        "role": "assistant",
        "content": content or "",
        "tool_calls": [
            call.to_openai_dict() if isinstance(call, ToolCall) else dict(call)
            for call in tool_calls
        ],
    }


def tool_result_message(
    tool_call_id: str,
    content: str,
    *,
    name: str | None = None,
) -> dict[str, Any]:
    """构造标准 OpenAI `role="tool"` 回执消息。"""
    message: dict[str, Any] = {
        "role": "tool",
        "tool_call_id": tool_call_id,
        "content": content,
    }
    if name:
        message["name"] = name
    return message


def detect_tool_choice_error(exc: Exception) -> bool:
    """识别端点拒绝 `tool_choice` 参数（如仅支持 "auto"）的错误文本。"""
    text = str(exc).lower()
    if "tool_choice" not in text:
        return False
    return any(
        marker in text
        for marker in (
            "unsupported",
            "not supported",
            "does not support",
            "invalid",
            "must be",
            "only",
            "auto",
            "none",
        )
    )


def detect_parallel_tool_calls_error(exc: Exception) -> bool:
    """识别端点不支持 `parallel_tool_calls` 参数的错误文本。"""
    return "parallel_tool_calls" in str(exc).lower()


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
