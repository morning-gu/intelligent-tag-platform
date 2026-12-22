"""通用 FunctionTool 注册表：schema 派生、参数校验与同步/异步分发。

分层边界（同 base.py）：本模块只处理工具协议转换、JSON Schema 生成、
Pydantic 参数校验和调用分发，不含任何业务编排或领域规则。
"""
from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from pydantic import BaseModel, ValidationError

from tagplatform.capabilities.tool_protocol import (
    ToolCall,
    function_tool_schema,
    parse_tool_call,
    parse_tool_calls,
    tool_result_message,
)
from tagplatform.capabilities.tools.base import Tool, ToolResult


def _inline_schema_refs(node: Any, defs: dict[str, Any], seen: frozenset[str] = frozenset()) -> Any:
    """递归内联 JSON Schema 的 `$ref` 并移除噪音 `title` / `$defs`。"""
    if isinstance(node, list):
        return [_inline_schema_refs(item, defs, seen) for item in node]
    if not isinstance(node, dict):
        return node

    ref = node.get("$ref")
    cleaned = {}
    if ref is not None:
        name = ref.removeprefix("#/$defs/")
        if name not in defs or name in seen:
            raise ValueError(f"工具参数不支持递归或外部引用：{ref}")
        cleaned.update(_inline_schema_refs(defs[name], defs, seen | {name}))

    for key, value in node.items():
        if key in ("$ref", "$defs", "title"):
            continue
        if key in ("properties", "patternProperties", "dependentSchemas"):
            # 属性名可以恰好叫 title，只有字段的 Schema 才需要清理。
            cleaned[key] = {k: _inline_schema_refs(v, defs, seen) for k, v in value.items()}
        elif key in ("default", "examples", "enum", "const"):
            cleaned[key] = value
        else:
            cleaned[key] = _inline_schema_refs(value, defs, seen)
    return cleaned


def pydantic_parameters_schema(model_cls: type[BaseModel]) -> dict[str, Any]:
    """从 Pydantic 模型生成自包含、内联 `$ref` 的 OpenAI function parameters schema。"""
    raw = model_cls.model_json_schema()
    defs = raw.get("$defs") if isinstance(raw.get("$defs"), dict) else {}
    schema = _inline_schema_refs(raw, defs)
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError(f"模型 {model_cls.__name__} 须生成 type='object' 的 JSON Schema")
    return schema


def _default_format(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, ToolResult):
        payload: dict[str, Any] = {
            "tool": result.tool,
            "ok": result.ok,
            "items": result.items,
        }
        if result.error:
            payload["error"] = result.error
        return json.dumps(payload, ensure_ascii=False)
    try:
        return json.dumps(result, ensure_ascii=False)
    except TypeError:
        return str(result)


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc") or ())
        msg = str(err.get("msg") or "invalid")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "；".join(parts) or str(exc)


@dataclass(frozen=True)
class ToolExecution:
    """单次工具调用的执行回执。"""

    call_id: str
    name: str
    raw_arguments: str
    arguments: dict[str, Any] | None
    ok: bool
    content: str
    error: str = ""
    error_code: str = ""
    result: Any = None
    elapsed_ms: int = 0

    def to_message(self) -> dict[str, Any]:
        return tool_result_message(self.call_id, self.content)


def _validate_defaults(model: type[BaseModel], defaults: dict[str, Any]) -> None:
    """沿用实际调用的类型、约束和字段校验器，允许其他必填参数由模型补齐。"""
    try:
        model.model_validate(defaults)
    except ValidationError as exc:
        for err in exc.errors():
            loc = err["loc"]
            if err["type"] == "missing" and len(loc) == 1 and loc[0] not in defaults:
                continue
            field = ".".join(map(str, loc)) or model.__name__
            raise ValueError(f"工具默认值无效 {field}：{err['msg']}") from exc


class FunctionTool:
    """可注册给 `ToolRegistry` 的标准 function tool 描述与执行封装。"""

    def __init__(
        self,
        *,
        name: str,
        description: str,
        args_model: type[BaseModel],
        handler: Callable[[Any], Any],
        formatter: Callable[[Any], str] | None = None,
        strict: bool | None = None,
        defaults: dict[str, Any] | None = None,
    ) -> None:
        self._defaults = dict(defaults or {})
        parameters = pydantic_parameters_schema(args_model)
        for key, value in self._defaults.items():
            if key not in parameters.get("properties", {}):
                raise ValueError("默认值只适用于公开字段，隐藏参数请使用 fixed")
            parameters["properties"][key]["default"] = value
        if self._defaults:
            _validate_defaults(args_model, self._defaults)
            if "required" in parameters:
                parameters["required"] = [k for k in parameters["required"] if k not in self._defaults]
        self._schema = function_tool_schema(name, description, parameters, strict=strict)
        self.name = name
        self.description = description
        self.parameters = parameters
        self.handler = handler
        self.args_model = args_model
        self.formatter = formatter or _default_format
        self.strict = strict

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": dict(self._schema["function"]),
        }

    def validate_args(self, arguments: dict[str, Any]) -> Any:
        return self.args_model.model_validate({**self._defaults, **arguments})

    @classmethod
    def from_model(
        cls,
        name: str,
        description: str,
        args_model: type[BaseModel],
        handler: Callable[[Any], Any],
        *,
        formatter: Callable[[Any], str] | None = None,
        strict: bool | None = None,
        defaults: dict[str, Any] | None = None,
    ) -> FunctionTool:
        return cls(
            name=name,
            defaults=defaults,
            description=description,
            handler=handler,
            args_model=args_model,
            formatter=formatter,
            strict=strict,
        )

    @classmethod
    def from_tool(
        cls,
        tool: Tool,
        *,
        name: str | None = None,
        description: str | None = None,
        args_model: type[BaseModel] | None = None,
        fixed: dict[str, Any] | None = None,
        defaults: dict[str, Any] | None = None,
        formatter: Callable[[ToolResult], str] | None = None,
        strict: bool | None = None,
    ) -> FunctionTool:
        """用同一个模型生成协议并校验输入。fixed 是未公开的程序参数。"""
        model = args_model or getattr(tool, "args_model", None)
        if model is None:
            raise ValueError(f"工具 {tool.name!r} 缺少参数模型，请显式传入 args_model")
        fixed = dict(fixed or {})
        if fixed.keys() & model.model_fields.keys():
            raise ValueError("固定参数不能与模型公开字段重名")

        def handler(args: BaseModel) -> ToolResult:
            return tool.execute({**args.model_dump(), **fixed})

        return cls(
            name=name or tool.name,
            description=description if description is not None else tool.description,
            args_model=model,
            handler=handler,
            formatter=formatter,
            strict=strict,
            defaults=defaults,
        )


def _error_execution(
    call: ToolCall,
    *,
    error_code: str,
    error: str,
    elapsed_ms: int = 0,
) -> ToolExecution:
    return ToolExecution(
        call_id=call.id,
        name=call.name,
        raw_arguments=call.raw_arguments,
        arguments=call.arguments,
        ok=False,
        content=json.dumps(
            {"ok": False, "tool": call.name, "error_code": error_code, "error": error},
            ensure_ascii=False,
        ),
        error=error,
        error_code=error_code,
        result=None,
        elapsed_ms=elapsed_ms,
    )


def _finalize_execution(
    call: ToolCall,
    tool: FunctionTool,
    result: Any,
    started: float,
) -> ToolExecution:
    elapsed = round((perf_counter() - started) * 1000)
    if isinstance(result, ToolResult) and not result.ok:
        error = result.error or f"{tool.name} 执行失败"
        content = tool.formatter(result)
        return ToolExecution(
            call_id=call.id,
            name=call.name,
            raw_arguments=call.raw_arguments,
            arguments=call.arguments,
            ok=False,
            content=content,
            error=error,
            error_code="execution_error",
            result=result,
            elapsed_ms=elapsed,
        )
    content = tool.formatter(result)
    return ToolExecution(
        call_id=call.id,
        name=call.name,
        raw_arguments=call.raw_arguments,
        arguments=call.arguments,
        ok=True,
        content=content,
        result=result,
        elapsed_ms=elapsed,
    )


class ToolRegistry:
    """工具注册表：维护 `FunctionTool` 集合，提供 schema 导出与统一执行。"""

    def __init__(self, tools: Sequence[FunctionTool] = ()) -> None:
        self._tools: dict[str, FunctionTool] = {}
        if tools:
            self.register_many(tools)

    def register(self, tool: FunctionTool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"工具名重复注册：{tool.name!r}")
        self._tools[tool.name] = tool

    def register_many(self, tools: Sequence[FunctionTool]) -> None:
        for tool in tools:
            self.register(tool)

    def get(self, name: str) -> FunctionTool | None:
        return self._tools.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def schemas(self, names: Sequence[str] | None = None) -> list[dict[str, Any]]:
        if names is None:
            return [tool.to_openai_schema() for tool in self._tools.values()]
        result: list[dict[str, Any]] = []
        for name in names:
            tool = self._tools.get(name)
            if tool is None:
                raise KeyError(f"未注册的工具：{name!r}")
            result.append(tool.to_openai_schema())
        return result

    def _prepare(
        self,
        raw_call: ToolCall | dict[str, Any],
    ) -> tuple[ToolCall, FunctionTool, Any] | ToolExecution:
        call = parse_tool_call(raw_call)
        tool = self._tools.get(call.name)
        if tool is None:
            known = "、".join(sorted(self._tools)) or "（无可用工具）"
            return _error_execution(
                call,
                error_code="unknown_tool",
                error=f"工具 {call.name or '（空）'} 未注册，可用工具：{known}",
            )
        if not call.ok:
            return _error_execution(call, error_code="invalid_json", error=call.parse_error)
        try:
            validated = tool.validate_args(call.arguments or {})
        except ValidationError as exc:
            return _error_execution(
                call,
                error_code="invalid_arguments",
                error=f"参数校验失败：{_format_validation_error(exc)}",
            )
        except Exception as exc:  # noqa: BLE001 —— 将校验异常转为模型可理解的错误回执
            return _error_execution(
                call,
                error_code="invalid_arguments",
                error=f"参数校验失败：{exc}",
            )
        return call, tool, validated

    def execute(self, raw_call: ToolCall | dict[str, Any]) -> ToolExecution:
        prepared = self._prepare(raw_call)
        if isinstance(prepared, ToolExecution):
            return prepared
        call, tool, validated = prepared
        if inspect.iscoroutinefunction(tool.handler):
            raise TypeError(f"工具 {tool.name!r} 为异步处理器，请使用 execute_async")
        started = perf_counter()
        try:
            result = tool.handler(validated)
            if inspect.isawaitable(result):
                raise TypeError(f"工具 {tool.name!r} 返回了 awaitable，请使用 execute_async")
        except Exception as exc:  # noqa: BLE001 —— 工具执行异常转为回执不崩循环
            if isinstance(exc, TypeError) and "execute_async" in str(exc):
                raise
            return _error_execution(
                call,
                error_code="execution_error",
                error=f"工具执行失败：{exc}",
                elapsed_ms=round((perf_counter() - started) * 1000),
            )
        return _finalize_execution(call, tool, result, started)

    async def execute_async(self, raw_call: ToolCall | dict[str, Any]) -> ToolExecution:
        prepared = self._prepare(raw_call)
        if isinstance(prepared, ToolExecution):
            return prepared
        call, tool, validated = prepared
        started = perf_counter()
        try:
            if inspect.iscoroutinefunction(tool.handler):
                result = await tool.handler(validated)
            else:
                result = await asyncio.to_thread(tool.handler, validated)
                if inspect.isawaitable(result):
                    result = await result
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 —— 工具执行异常转为回执不崩循环
            return _error_execution(
                call,
                error_code="execution_error",
                error=f"工具执行失败：{exc}",
                elapsed_ms=round((perf_counter() - started) * 1000),
            )
        return _finalize_execution(call, tool, result, started)

    def execute_all(
        self,
        calls: Sequence[ToolCall | dict[str, Any]],
    ) -> list[ToolExecution]:
        return [self.execute(call) for call in parse_tool_calls(calls)]

    async def execute_all_async(
        self,
        calls: Sequence[ToolCall | dict[str, Any]],
        *,
        parallel: bool = True,
    ) -> list[ToolExecution]:
        calls = parse_tool_calls(calls)
        if not parallel or len(calls) == 1:
            return [await self.execute_async(call) for call in calls]
        return list(await asyncio.gather(*(self.execute_async(call) for call in calls)))


__all__ = [
    "FunctionTool",
    "ToolExecution",
    "ToolRegistry",
    "pydantic_parameters_schema",
]
