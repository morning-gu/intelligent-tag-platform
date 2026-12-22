"""通用多轮 OpenAI Tool Calling 执行循环（同步 + 异步共用规划逻辑）。

严格保证 OpenAI 会话协议不变量：
- 每条含 `tool_calls` 的 `assistant` 消息，后续必须紧跟与每个 `tool_call_id` 一一对应的
  `role="tool"` 消息（即使工具未注册、参数错误、超额、混用终结工具也不例外）；
- 支持两种终结模式：
  1. 文本终结（`parse_final`）：到达上限/预算后按 `finalize_tool_choice`（默认 `"none"`）
     与 `finalize_json_mode` 强制交稿；
  2. 终结工具（`terminal_tools`，如 `submit_tags`）：模型调用终结工具完成结构化交稿，
     失败回执以 `role="tool"` 反馈供模型自修正；
- 解析重试保留失败的 `assistant` 消息后再追加 `user` 纠正提示。
"""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.capabilities.tool_protocol import (
    ToolCall,
    ToolChoice,
    assistant_tool_call_message,
    parse_tool_calls,
)
from tagplatform.capabilities.llm.usage import accumulate_usage
from tagplatform.capabilities.tools.registry import ToolExecution, ToolRegistry

LoopStatus = Literal[
    "completed",
    "stopped",
    "max_rounds_exceeded",
    "parse_failed",
    "llm_failed",
]

_VALID_BUDGET_ERRORS = frozenset({"invalid_json", "unknown_tool", "invalid_arguments"})


@dataclass(frozen=True)
class ToolLoopConfig:
    max_rounds: int = 8
    max_tool_calls: int | None = None
    tool_choice: ToolChoice = "auto"
    parallel_tool_calls: bool | None = None
    execute_in_parallel: bool = True
    terminal_tools: frozenset[str] = frozenset()
    finalize_tool_choice: ToolChoice | None = "none"
    finalize_json_mode: bool | None = None
    finalize_prompt: str = ""
    max_parse_retries: int = 1
    parse_retry_prompt: str | Callable[[Exception], str] = ""
    budget_exceeded_message: str = "工具调用额度已用完，请直接结束并给出最终结果。"
    mixed_terminal_message: str = "本轮已执行其他工具，请结合返回结果后再单独调用提交工具。"


@dataclass(frozen=True)
class ToolLoopTurn:
    round: int
    phase: Literal["agent", "finalize"]
    tool_choice: ToolChoice | None
    response: LLMResponse
    tool_calls: tuple[ToolCall, ...]
    executions: tuple[ToolExecution, ...]
    error: str = ""


@dataclass(frozen=True)
class ToolLoopResult:
    status: LoopStatus
    messages: list[dict[str, Any]]
    turns: list[ToolLoopTurn]
    final_response: LLMResponse | None
    final_content: str
    parsed: Any
    terminal_execution: ToolExecution | None
    usage: dict[str, int]
    tool_call_count: int
    tool_round_count: int
    forced_finalize: bool
    error: str = ""


def _synthetic_error(call: ToolCall, error_code: str, message: str) -> ToolExecution:
    return ToolExecution(
        call_id=call.id,
        name=call.name,
        raw_arguments=call.raw_arguments,
        arguments=call.arguments,
        ok=False,
        content=json.dumps(
            {"ok": False, "tool": call.name, "error_code": error_code, "error": message},
            ensure_ascii=False,
        ),
        error=message,
        error_code=error_code,
    )


def _retry_hint(config: ToolLoopConfig, exc: Exception) -> str:
    if callable(config.parse_retry_prompt):
        return config.parse_retry_prompt(exc)
    return config.parse_retry_prompt or f"输出格式有误，请修正后重试：{exc}"


def _consumes_budget(execution: ToolExecution) -> bool:
    return execution.error_code not in _VALID_BUDGET_ERRORS and execution.error_code != "budget_exceeded"


def _budget_reached(config: ToolLoopConfig, tool_round_count: int, tool_call_count: int) -> bool:
    if tool_round_count >= config.max_rounds:
        return True
    if config.max_tool_calls is not None and tool_call_count >= config.max_tool_calls:
        return True
    return False


def _partition_calls(
    calls: Sequence[ToolCall],
    config: ToolLoopConfig,
    *,
    is_finalize: bool,
    remaining_calls: int | None,
) -> tuple[str, list[tuple[int, ToolCall]], dict[int, ToolExecution]]:
    """规划本轮工具调用：返回 (mode, to_execute, preset_executions)。

    mode:
    - "terminal_only": 全是终结工具（只执行首个，其余返回重复调用错误）
    - "regular": 含普通工具（或 finalize 阶段拒收普通工具）
    """
    terminal_indices = [i for i, c in enumerate(calls) if c.name in config.terminal_tools]
    regular_indices = [i for i, c in enumerate(calls) if c.name not in config.terminal_tools]

    preset: dict[int, ToolExecution] = {}
    if terminal_indices and not regular_indices:
        first_idx = terminal_indices[0]
        for extra_idx in terminal_indices[1:]:
            preset[extra_idx] = _synthetic_error(
                calls[extra_idx],
                "duplicate_terminal_tool",
                "同一轮只能调用一次提交工具",
            )
        return "terminal_only", [(first_idx, calls[first_idx])], preset

    for idx in terminal_indices:
        preset[idx] = _synthetic_error(
            calls[idx],
            "mixed_terminal_tool",
            config.mixed_terminal_message,
        )

    to_execute: list[tuple[int, ToolCall]] = []
    if is_finalize:
        for idx in regular_indices:
            preset[idx] = _synthetic_error(
                calls[idx],
                "budget_exceeded",
                config.budget_exceeded_message,
            )
        return "regular", to_execute, preset

    budget_left = remaining_calls
    for idx in regular_indices:
        call = calls[idx]
        if budget_left is not None and budget_left <= 0:
            preset[idx] = _synthetic_error(
                call,
                "budget_exceeded",
                config.budget_exceeded_message,
            )
            continue
        to_execute.append((idx, call))
        # 先预占额度，执行后若为参数校验/未知工具错误再在调用方回退计数
        if budget_left is not None:
            budget_left -= 1
    return "regular", to_execute, preset


def _assemble_executions(
    total: int,
    executed: Sequence[tuple[int, ToolExecution]],
    preset: dict[int, ToolExecution],
) -> list[ToolExecution]:
    by_idx = dict(preset)
    for idx, ex in executed:
        by_idx[idx] = ex
    return [by_idx[i] for i in range(total)]


def _handle_no_tool_calls(
    *,
    resp: LLMResponse,
    config: ToolLoopConfig,
    parse_final: Callable[[str], Any] | None,
    parse_retries: int,
    messages: list[dict[str, Any]],
) -> tuple[str, Any, str, int]:
    """处理纯文本响应：返回 (action, parsed, error, new_parse_retries)。

    action: "complete" | "retry" | "fail"
    """
    content = resp.content or ""
    messages.append({"role": "assistant", "content": content})
    if parse_final is not None:
        try:
            return "complete", parse_final(content), "", parse_retries
        except Exception as exc:  # noqa: BLE001 —— 交稿解析异常走统一重试/失败路径
            error = str(exc)
            if parse_retries < config.max_parse_retries:
                messages.append({"role": "user", "content": _retry_hint(config, exc)})
                return "retry", None, error, parse_retries + 1
            return "fail", None, error, parse_retries
    if config.terminal_tools:
        exc = ValueError("未调用提交工具")
        if parse_retries < config.max_parse_retries:
            messages.append({"role": "user", "content": _retry_hint(config, exc)})
            return "retry", None, str(exc), parse_retries + 1
        return "fail", None, str(exc), parse_retries
    return "complete", None, "", parse_retries


def _build_request_options(
    config: ToolLoopConfig,
    *,
    is_finalize: bool,
) -> tuple[ToolChoice | None, bool | None, bool | None]:
    if is_finalize:
        return (
            config.finalize_tool_choice,
            None,
            config.finalize_json_mode,
        )
    return (
        config.tool_choice,
        config.parallel_tool_calls,
        None,
    )


def _append_tool_round(
    messages: list[dict[str, Any]],
    resp: LLMResponse,
    calls: Sequence[ToolCall],
    executions: Sequence[ToolExecution],
) -> None:
    messages.append(assistant_tool_call_message(resp.content, calls))
    for ex in executions:
        messages.append(ex.to_message())


def _remaining_calls(config: ToolLoopConfig, tool_call_count: int) -> int | None:
    if config.max_tool_calls is None:
        return None
    return max(0, config.max_tool_calls - tool_call_count)


def _maybe_enter_finalize(
    *,
    config: ToolLoopConfig,
    messages: list[dict[str, Any]],
    tool_round_count: int,
    tool_call_count: int,
    is_finalize: bool,
    forced_finalize: bool,
) -> tuple[bool, bool]:
    if is_finalize:
        return True, forced_finalize
    if _budget_reached(config, tool_round_count, tool_call_count):
        if config.finalize_prompt:
            messages.append({"role": "user", "content": config.finalize_prompt})
        return True, True
    return False, forced_finalize


def _default_sync_caller(
    client,
) -> Callable[..., LLMResponse]:
    def call_llm(
        messages,
        *,
        tools,
        tool_choice,
        parallel_tool_calls,
        json_mode,
        turn,
        attempt,
    ):
        return client.complete(
            messages,
            f"tool-loop:{turn}:{attempt}",
            json_mode=json_mode,
            tools=tools,
            tool_choice=tool_choice,
            parallel_tool_calls=parallel_tool_calls,
        )

    return call_llm


def run_tool_loop(
    client,
    messages: Sequence[dict[str, Any]],
    registry: ToolRegistry,
    config: ToolLoopConfig | None = None,
    *,
    call_llm: Callable[..., LLMResponse] | None = None,
    parse_final: Callable[[str], Any] | None = None,
    should_stop: Callable[[ToolLoopTurn], bool] | None = None,
    on_turn: Callable[[ToolLoopTurn], None] | None = None,
) -> ToolLoopResult:
    """同步多轮 tool calling 循环。"""
    cfg = config or ToolLoopConfig()
    caller = call_llm or _default_sync_caller(client)
    history = [dict(m) for m in messages]
    schemas = registry.schemas()
    turns: list[ToolLoopTurn] = []
    usage: dict[str, int] = {}
    tool_call_count = 0
    tool_round_count = 0
    parse_retries = 0
    is_finalize = False
    forced_finalize = False
    turn_number = 0

    while True:
        is_finalize, forced_finalize = _maybe_enter_finalize(
            config=cfg,
            messages=history,
            tool_round_count=tool_round_count,
            tool_call_count=tool_call_count,
            is_finalize=is_finalize,
            forced_finalize=forced_finalize,
        )
        turn_number += 1
        phase: Literal["agent", "finalize"] = "finalize" if is_finalize else "agent"
        tool_choice, parallel_calls, json_mode = _build_request_options(
            cfg, is_finalize=is_finalize
        )
        resp = caller(
            list(history),
            tools=schemas,
            tool_choice=tool_choice,
            parallel_tool_calls=parallel_calls,
            json_mode=json_mode,
            turn=turn_number,
            attempt=parse_retries if is_finalize else 0,
        )
        accumulate_usage(usage, resp.usage)
        if not resp.ok:
            error = str((resp.raw or {}).get("error") or "LLM 调用失败")
            turn = ToolLoopTurn(turn_number, phase, tool_choice, resp, (), (), error=error)
            turns.append(turn)
            if on_turn:
                on_turn(turn)
            return ToolLoopResult(
                status="llm_failed",
                messages=history,
                turns=turns,
                final_response=resp,
                final_content=resp.content or "",
                parsed=None,
                terminal_execution=None,
                usage=usage,
                tool_call_count=tool_call_count,
                tool_round_count=tool_round_count,
                forced_finalize=forced_finalize,
                error=error,
            )

        try:
            calls = parse_tool_calls(resp.tool_calls)
        except ValueError as exc:
            turn = ToolLoopTurn(turn_number, phase, tool_choice, resp, (), (), error=str(exc))
            turns.append(turn)
            if on_turn:
                on_turn(turn)
            return ToolLoopResult(
                "parse_failed", history, turns, resp, resp.content or "", None, None,
                usage, tool_call_count, tool_round_count, forced_finalize, str(exc),
            )
        if not calls:
            action, parsed, error, new_retries = _handle_no_tool_calls(
                resp=resp,
                config=cfg,
                parse_final=parse_final,
                parse_retries=parse_retries,
                messages=history,
            )
            turn = ToolLoopTurn(turn_number, phase, tool_choice, resp, (), (), error=error)
            turns.append(turn)
            if on_turn:
                on_turn(turn)
            if action == "complete":
                return ToolLoopResult(
                    status="completed",
                    messages=history,
                    turns=turns,
                    final_response=resp,
                    final_content=resp.content or "",
                    parsed=parsed,
                    terminal_execution=None,
                    usage=usage,
                    tool_call_count=tool_call_count,
                    tool_round_count=tool_round_count,
                    forced_finalize=forced_finalize,
                )
            parse_retries = new_retries
            if action == "fail":
                return ToolLoopResult(
                    status="parse_failed",
                    messages=history,
                    turns=turns,
                    final_response=resp,
                    final_content=resp.content or "",
                    parsed=None,
                    terminal_execution=None,
                    usage=usage,
                    tool_call_count=tool_call_count,
                    tool_round_count=tool_round_count,
                    forced_finalize=forced_finalize,
                    error=error,
                )
            continue

        mode, to_execute, preset = _partition_calls(
            calls,
            cfg,
            is_finalize=is_finalize,
            remaining_calls=_remaining_calls(cfg, tool_call_count),
        )
        raw_results = registry.execute_all([c for _, c in to_execute])
        executed = [(idx, ex) for (idx, _), ex in zip(to_execute, raw_results, strict=True)]
        executions = _assemble_executions(len(calls), executed, preset)
        _append_tool_round(history, resp, calls, executions)

        if mode == "terminal_only":
            primary = executions[to_execute[0][0]]
            turn_error = "" if primary.ok else primary.error
            turn = ToolLoopTurn(
                turn_number, phase, tool_choice, resp, tuple(calls), tuple(executions), error=turn_error
            )
            turns.append(turn)
            if on_turn:
                on_turn(turn)
            if primary.ok:
                return ToolLoopResult(
                    status="completed",
                    messages=history,
                    turns=turns,
                    final_response=resp,
                    final_content=resp.content or "",
                    parsed=primary.result,
                    terminal_execution=primary,
                    usage=usage,
                    tool_call_count=tool_call_count,
                    tool_round_count=tool_round_count,
                    forced_finalize=forced_finalize,
                )
            if parse_retries < cfg.max_parse_retries:
                parse_retries += 1
                is_finalize = True
                continue
            return ToolLoopResult(
                status="parse_failed",
                messages=history,
                turns=turns,
                final_response=resp,
                final_content=resp.content or "",
                parsed=None,
                terminal_execution=primary,
                usage=usage,
                tool_call_count=tool_call_count,
                tool_round_count=tool_round_count,
                forced_finalize=forced_finalize,
                error=primary.error,
            )

        if is_finalize:
            error = cfg.budget_exceeded_message
            turn = ToolLoopTurn(
                turn_number, phase, tool_choice, resp, tuple(calls), tuple(executions), error=error
            )
            turns.append(turn)
            if on_turn:
                on_turn(turn)
            if parse_retries < cfg.max_parse_retries:
                parse_retries += 1
                continue
            return ToolLoopResult(
                status="max_rounds_exceeded",
                messages=history,
                turns=turns,
                final_response=resp,
                final_content=resp.content or "",
                parsed=None,
                terminal_execution=None,
                usage=usage,
                tool_call_count=tool_call_count,
                tool_round_count=tool_round_count,
                forced_finalize=forced_finalize,
                error=error,
            )

        tool_round_count += 1
        for _, ex in executed:
            if _consumes_budget(ex):
                tool_call_count += 1
        turn = ToolLoopTurn(
            turn_number, phase, tool_choice, resp, tuple(calls), tuple(executions)
        )
        turns.append(turn)
        if on_turn:
            on_turn(turn)
        if should_stop and should_stop(turn):
            return ToolLoopResult(
                status="stopped",
                messages=history,
                turns=turns,
                final_response=resp,
                final_content=resp.content or "",
                parsed=None,
                terminal_execution=None,
                usage=usage,
                tool_call_count=tool_call_count,
                tool_round_count=tool_round_count,
                forced_finalize=forced_finalize,
            )


async def run_tool_loop_async(
    messages: Sequence[dict[str, Any]],
    registry: ToolRegistry,
    call_llm: Callable[..., Awaitable[LLMResponse]],
    config: ToolLoopConfig | None = None,
    *,
    parse_final: Callable[[str], Any] | None = None,
    should_stop: Callable[[ToolLoopTurn], bool] | None = None,
    on_turn: Callable[[ToolLoopTurn], None] | None = None,
) -> ToolLoopResult:
    """异步多轮 tool calling 循环（配合 `RequestScheduler` / 并发工具执行）。"""
    cfg = config or ToolLoopConfig()
    history = [dict(m) for m in messages]
    schemas = registry.schemas()
    turns: list[ToolLoopTurn] = []
    usage: dict[str, int] = {}
    tool_call_count = 0
    tool_round_count = 0
    parse_retries = 0
    is_finalize = False
    forced_finalize = False
    turn_number = 0

    while True:
        is_finalize, forced_finalize = _maybe_enter_finalize(
            config=cfg,
            messages=history,
            tool_round_count=tool_round_count,
            tool_call_count=tool_call_count,
            is_finalize=is_finalize,
            forced_finalize=forced_finalize,
        )
        turn_number += 1
        phase: Literal["agent", "finalize"] = "finalize" if is_finalize else "agent"
        tool_choice, parallel_calls, json_mode = _build_request_options(
            cfg, is_finalize=is_finalize
        )
        resp = await call_llm(
            list(history),
            tools=schemas,
            tool_choice=tool_choice,
            parallel_tool_calls=parallel_calls,
            json_mode=json_mode,
            turn=turn_number,
            attempt=parse_retries if is_finalize else 0,
        )
        accumulate_usage(usage, resp.usage)
        if not resp.ok:
            error = str((resp.raw or {}).get("error") or "LLM 调用失败")
            turn = ToolLoopTurn(turn_number, phase, tool_choice, resp, (), (), error=error)
            turns.append(turn)
            if on_turn:
                on_turn(turn)
            return ToolLoopResult(
                status="llm_failed",
                messages=history,
                turns=turns,
                final_response=resp,
                final_content=resp.content or "",
                parsed=None,
                terminal_execution=None,
                usage=usage,
                tool_call_count=tool_call_count,
                tool_round_count=tool_round_count,
                forced_finalize=forced_finalize,
                error=error,
            )

        try:
            calls = parse_tool_calls(resp.tool_calls)
        except ValueError as exc:
            turn = ToolLoopTurn(turn_number, phase, tool_choice, resp, (), (), error=str(exc))
            turns.append(turn)
            if on_turn:
                on_turn(turn)
            return ToolLoopResult(
                "parse_failed", history, turns, resp, resp.content or "", None, None,
                usage, tool_call_count, tool_round_count, forced_finalize, str(exc),
            )
        if not calls:
            action, parsed, error, new_retries = _handle_no_tool_calls(
                resp=resp,
                config=cfg,
                parse_final=parse_final,
                parse_retries=parse_retries,
                messages=history,
            )
            turn = ToolLoopTurn(turn_number, phase, tool_choice, resp, (), (), error=error)
            turns.append(turn)
            if on_turn:
                on_turn(turn)
            if action == "complete":
                return ToolLoopResult(
                    status="completed",
                    messages=history,
                    turns=turns,
                    final_response=resp,
                    final_content=resp.content or "",
                    parsed=parsed,
                    terminal_execution=None,
                    usage=usage,
                    tool_call_count=tool_call_count,
                    tool_round_count=tool_round_count,
                    forced_finalize=forced_finalize,
                )
            parse_retries = new_retries
            if action == "fail":
                return ToolLoopResult(
                    status="parse_failed",
                    messages=history,
                    turns=turns,
                    final_response=resp,
                    final_content=resp.content or "",
                    parsed=None,
                    terminal_execution=None,
                    usage=usage,
                    tool_call_count=tool_call_count,
                    tool_round_count=tool_round_count,
                    forced_finalize=forced_finalize,
                    error=error,
                )
            continue

        mode, to_execute, preset = _partition_calls(
            calls,
            cfg,
            is_finalize=is_finalize,
            remaining_calls=_remaining_calls(cfg, tool_call_count),
        )
        raw_results = await registry.execute_all_async(
            [c for _, c in to_execute],
            parallel=cfg.execute_in_parallel,
        )
        executed = [(idx, ex) for (idx, _), ex in zip(to_execute, raw_results, strict=True)]
        executions = _assemble_executions(len(calls), executed, preset)
        _append_tool_round(history, resp, calls, executions)

        if mode == "terminal_only":
            primary = executions[to_execute[0][0]]
            turn_error = "" if primary.ok else primary.error
            turn = ToolLoopTurn(
                turn_number, phase, tool_choice, resp, tuple(calls), tuple(executions), error=turn_error
            )
            turns.append(turn)
            if on_turn:
                on_turn(turn)
            if primary.ok:
                return ToolLoopResult(
                    status="completed",
                    messages=history,
                    turns=turns,
                    final_response=resp,
                    final_content=resp.content or "",
                    parsed=primary.result,
                    terminal_execution=primary,
                    usage=usage,
                    tool_call_count=tool_call_count,
                    tool_round_count=tool_round_count,
                    forced_finalize=forced_finalize,
                )
            if parse_retries < cfg.max_parse_retries:
                parse_retries += 1
                is_finalize = True
                continue
            return ToolLoopResult(
                status="parse_failed",
                messages=history,
                turns=turns,
                final_response=resp,
                final_content=resp.content or "",
                parsed=None,
                terminal_execution=primary,
                usage=usage,
                tool_call_count=tool_call_count,
                tool_round_count=tool_round_count,
                forced_finalize=forced_finalize,
                error=primary.error,
            )

        if is_finalize:
            error = cfg.budget_exceeded_message
            turn = ToolLoopTurn(
                turn_number, phase, tool_choice, resp, tuple(calls), tuple(executions), error=error
            )
            turns.append(turn)
            if on_turn:
                on_turn(turn)
            if parse_retries < cfg.max_parse_retries:
                parse_retries += 1
                continue
            return ToolLoopResult(
                status="max_rounds_exceeded",
                messages=history,
                turns=turns,
                final_response=resp,
                final_content=resp.content or "",
                parsed=None,
                terminal_execution=None,
                usage=usage,
                tool_call_count=tool_call_count,
                tool_round_count=tool_round_count,
                forced_finalize=forced_finalize,
                error=error,
            )

        tool_round_count += 1
        for _, ex in executed:
            if _consumes_budget(ex):
                tool_call_count += 1
        turn = ToolLoopTurn(
            turn_number, phase, tool_choice, resp, tuple(calls), tuple(executions)
        )
        turns.append(turn)
        if on_turn:
            on_turn(turn)
        if should_stop and should_stop(turn):
            return ToolLoopResult(
                status="stopped",
                messages=history,
                turns=turns,
                final_response=resp,
                final_content=resp.content or "",
                parsed=None,
                terminal_execution=None,
                usage=usage,
                tool_call_count=tool_call_count,
                tool_round_count=tool_round_count,
                forced_finalize=forced_finalize,
            )


__all__ = [
    "LoopStatus",
    "ToolLoopConfig",
    "ToolLoopResult",
    "ToolLoopTurn",
    "run_tool_loop",
    "run_tool_loop_async",
]
