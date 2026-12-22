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

from tagplatform.capabilities.llm import LLMResponse, accumulate_usage
from tagplatform.capabilities.tool_protocol import (
    ToolCall,
    ToolChoice,
    assistant_tool_call_message,
    force_tool,
    parse_tool_calls,
)
from tagplatform.capabilities.tools.registry import ToolExecution, ToolRegistry

LoopStatus = Literal[
    "completed",
    "stopped",
    "max_rounds_exceeded",
    "parse_failed",
    "llm_failed",
]

_NON_BILLABLE_ERRORS = frozenset({"invalid_json", "unknown_tool", "invalid_arguments"})


@dataclass(frozen=True)
class ToolLoopConfig:
    max_rounds: int = 8
    max_tool_calls: int | None = None
    tool_choice: ToolChoice = "auto"
    parallel_tool_calls: bool | None = None
    execute_in_parallel: bool = True
    terminal_tools: frozenset[str] = frozenset()
    finalize_tool_choice: ToolChoice | None = None
    finalize_json_mode: bool | None = None
    finalize_prompt: str = ""
    max_parse_retries: int = 1
    parse_retry_prompt: str | Callable[[Exception], str] = ""
    budget_exceeded_message: str = "工具调用额度已用完，请直接结束并给出最终结果。"
    mixed_terminal_message: str = "本轮已执行其他工具，请结合返回结果后再单独调用提交工具。"
    # 默认保持工具定义和顺序稳定。仅在端点需要时隐藏非终结工具。
    prune_tools_on_finalize: bool = False

    def __post_init__(self) -> None:
        if self.max_rounds < 0 or self.max_parse_retries < 0 or (
            self.max_tool_calls is not None and self.max_tool_calls < 0
        ):
            raise ValueError("轮次、调用预算及重试次数不能为负数")
        choice = self.finalize_tool_choice
        if choice is None:
            if len(self.terminal_tools) == 1:
                choice = force_tool(next(iter(self.terminal_tools)))
            else:
                choice = "required" if self.terminal_tools else "none"
            object.__setattr__(self, "finalize_tool_choice", choice)
        if self.terminal_tools:
            if choice == "none" or self.finalize_json_mode:
                raise ValueError("工具交稿不能禁用工具或强制文本 JSON 输出")
        if isinstance(choice, dict):
            function = choice.get("function")
            name = function.get("name") if isinstance(function, dict) else None
            if choice.get("type") != "function" or not isinstance(name, str) or name not in self.terminal_tools:
                raise ValueError("指定的交稿工具不在终结工具集合中")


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
    return execution.error_code not in _NON_BILLABLE_ERRORS and execution.error_code != "budget_exceeded"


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


def _remaining_calls(config: ToolLoopConfig, tool_call_count: int) -> int | None:
    if config.max_tool_calls is None:
        return None
    return max(0, config.max_tool_calls - tool_call_count)


@dataclass(frozen=True)
class _Plan:
    response: LLMResponse
    calls: list[ToolCall]
    terminal: bool
    selected: list[tuple[int, ToolCall]]
    preset: dict[int, ToolExecution]

    @property
    def pending(self) -> list[ToolCall]:
        return [call for _, call in self.selected]


class _LoopState:
    """共享的会话状态。请求和工具执行由外层同步或异步入口负责。"""

    def __init__(
        self,
        messages: Sequence[dict[str, Any]],
        registry: ToolRegistry,
        config: ToolLoopConfig | None,
        parse_final: Callable[[str], Any] | None,
        should_stop: Callable[[ToolLoopTurn], bool] | None,
        on_turn: Callable[[ToolLoopTurn], None] | None,
    ) -> None:
        self.cfg = config or ToolLoopConfig()
        self.parse_final = parse_final
        self.should_stop = should_stop
        self.on_turn = on_turn
        self.history = [dict(m) for m in messages]
        self.schemas = registry.schemas()
        self.final_schemas = self.schemas
        if self.cfg.terminal_tools:
            if parse_final is not None:
                raise ValueError("文本解析和终结工具只能选一种交稿方式")
            missing = self.cfg.terminal_tools.difference(registry.names())
            if missing:
                raise ValueError(f"未注册的交稿工具：{sorted(missing)}")
            if self.cfg.prune_tools_on_finalize:
                self.final_schemas = [
                    s for s in self.schemas if s["function"]["name"] in self.cfg.terminal_tools
                ]
        self.turns: list[ToolLoopTurn] = []
        self.usage: dict[str, int] = {}
        self.call_count = self.round_count = self.attempt = 0
        self.finalizing = self.forced = False
        self.result: ToolLoopResult | None = None

    @property
    def choice(self) -> ToolChoice | None:
        return self.cfg.finalize_tool_choice if self.finalizing else self.cfg.tool_choice

    def request(self) -> dict[str, Any]:
        if not self.finalizing and _budget_reached(self.cfg, self.round_count, self.call_count):
            self.finalizing = self.forced = True
            if self.cfg.finalize_prompt:
                self.history.append({"role": "user", "content": self.cfg.finalize_prompt})
        return dict(
            tools=self.final_schemas if self.finalizing else self.schemas,
            tool_choice=self.choice,
            parallel_tool_calls=self.cfg.parallel_tool_calls,
            json_mode=self.cfg.finalize_json_mode if self.finalizing else None,
            turn=len(self.turns) + 1,
            attempt=self.attempt,
        )

    def record(
        self, response: LLMResponse, calls: Sequence[ToolCall] = (),
        executions: Sequence[ToolExecution] = (), error: str = "",
    ) -> ToolLoopTurn:
        turn = ToolLoopTurn(
            len(self.turns) + 1, "finalize" if self.finalizing else "agent",
            self.choice, response, tuple(calls), tuple(executions), error,
        )
        self.turns.append(turn)
        if self.on_turn:
            self.on_turn(turn)
        return turn

    def finish(self, status: LoopStatus, *, parsed=None, terminal=None) -> None:
        turn = self.turns[-1]
        self.result = ToolLoopResult(
            status=status, messages=self.history, turns=self.turns,
            final_response=turn.response, final_content=turn.response.content or "",
            parsed=parsed, terminal_execution=terminal, usage=self.usage,
            tool_call_count=self.call_count, tool_round_count=self.round_count,
            forced_finalize=self.forced, error=turn.error,
        )

    def receive(self, response: LLMResponse) -> _Plan | None:
        accumulate_usage(self.usage, response.usage)
        if not response.ok:
            self.record(response, error=str((response.raw or {}).get("error") or "LLM 调用失败"))
            self.finish("llm_failed")
            return None
        try:
            calls = parse_tool_calls(response.tool_calls)
        except ValueError as exc:
            self.record(response, error=str(exc))
            self.finish("parse_failed")
            return None
        if not calls:
            self.receive_text(response)
            return None
        mode, selected, preset = _partition_calls(
            calls, self.cfg, is_finalize=self.finalizing,
            remaining_calls=_remaining_calls(self.cfg, self.call_count),
        )
        return _Plan(response, calls, mode == "terminal_only", selected, preset)

    def receive_text(self, response: LLMResponse) -> None:
        content = response.content or ""
        self.history.append({"role": "assistant", "content": content})
        try:
            if self.cfg.terminal_tools:
                raise ValueError("未调用提交工具")
            parsed = self.parse_final(content) if self.parse_final else None
        except Exception as exc:  # 调用方解析失败时保留原回复供模型修正。
            self.record(response, error=str(exc))
            if self.attempt >= self.cfg.max_parse_retries:
                self.finish("parse_failed")
            else:
                self.attempt += 1
                if self.parse_final is not None:
                    self.finalizing = True
                self.history.append({"role": "user", "content": _retry_hint(self.cfg, exc)})
            return
        self.record(response)
        self.finish("completed", parsed=parsed)

    def receive_tools(self, plan: _Plan, results: list[ToolExecution]) -> None:
        ordered = dict(plan.preset)
        for (index, _), execution in zip(plan.selected, results, strict=True):
            ordered[index] = execution
        executions = [ordered[i] for i in range(len(plan.calls))]
        self.history.append(assistant_tool_call_message(plan.response.content, plan.calls))
        self.history.extend(ex.to_message() for ex in executions)

        if plan.terminal or self.finalizing:
            primary = results[0] if plan.terminal else None
            error = primary.error if primary else self.cfg.budget_exceeded_message
            self.record(plan.response, plan.calls, executions, error)
            if primary and primary.ok:
                self.finish("completed", parsed=primary.result, terminal=primary)
            elif self.attempt < self.cfg.max_parse_retries:
                self.attempt += 1
                self.finalizing = True
            else:
                self.finish("parse_failed" if primary else "max_rounds_exceeded", terminal=primary)
            return

        self.round_count += 1
        self.call_count += sum(_consumes_budget(ex) for ex in results)
        self.attempt = 0
        turn = self.record(plan.response, plan.calls, executions)
        if self.should_stop and self.should_stop(turn):
            self.finish("stopped")


def _default_sync_caller(client) -> Callable[..., LLMResponse]:
    def call_llm(messages, *, turn, attempt, **options):
        return client.complete(messages, f"tool-loop:{turn}:{attempt}", **options)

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
    caller = call_llm or _default_sync_caller(client)
    state = _LoopState(messages, registry, config, parse_final, should_stop, on_turn)
    while state.result is None:
        options = state.request()
        plan = state.receive(caller(list(state.history), **options))
        if plan is not None:
            state.receive_tools(plan, registry.execute_all(plan.pending))
    return state.result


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
    state = _LoopState(messages, registry, config, parse_final, should_stop, on_turn)
    while state.result is None:
        options = state.request()
        plan = state.receive(await call_llm(list(state.history), **options))
        if plan is not None:
            results = await registry.execute_all_async(plan.pending, parallel=state.cfg.execute_in_parallel)
            state.receive_tools(plan, results)
    return state.result


__all__ = [
    "LoopStatus",
    "ToolLoopConfig",
    "ToolLoopResult",
    "ToolLoopTurn",
    "run_tool_loop",
    "run_tool_loop_async",
]
