"""独立的 Chat Completions 函数定义、调用解析和消息构造。"""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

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
