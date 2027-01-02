"""联网搜索策略词表、默认工具集与策略校验。

两种策略：
- ``fixed``（固定调用）：单轮固定检索，只能选一个工具；
- ``multi_turn``（多轮调用）：Agent 多轮检索，可组合多个工具。
"""

from collections.abc import Sequence

STRATEGY_FIXED = "fixed"
STRATEGY_MULTI_TURN = "multi_turn"
WEBSEARCH_STRATEGIES = (STRATEGY_FIXED, STRATEGY_MULTI_TURN)

FIXED_TOOLS = ("bocha", "baidu", "wikipedia")
MULTI_TURN_TOOLS = ("bocha", "baidu", "wikipedia", "douban")

_STRATEGY_LABELS = {
    STRATEGY_FIXED: "固定调用",
    STRATEGY_MULTI_TURN: "多轮调用",
}

_TOOLS_BY_STRATEGY = {
    STRATEGY_FIXED: FIXED_TOOLS,
    STRATEGY_MULTI_TURN: MULTI_TURN_TOOLS,
}

_DEFAULT_TOOLS = {
    STRATEGY_FIXED: ("bocha",),
    STRATEGY_MULTI_TURN: ("bocha", "douban"),
}


def _check_strategy(strategy: str) -> None:
    if strategy not in WEBSEARCH_STRATEGIES:
        options = "、".join(WEBSEARCH_STRATEGIES)
        raise ValueError(f"未知的联网搜索策略：'{strategy}'（可选：{options}）")


def _dedupe_keep_order(tools: Sequence[str]) -> tuple[str, ...]:
    unique: dict[str, None] = {}
    for tool in tools:
        unique.setdefault(tool, None)
    return tuple(unique)


def effective_search_tools(strategy: str, tools: Sequence[str] | None) -> tuple[str, ...]:
    """归一化工具列表：未指定时按策略取默认集，指定时去重并保持顺序。"""
    _check_strategy(strategy)
    if tools is None:
        return _DEFAULT_TOOLS[strategy]
    return _dedupe_keep_order(tools)


def validate_websearch_policy(strategy: str, tools: Sequence[str] | None) -> None:
    """校验策略与工具组合，不合法时抛 :class:`ValueError`。

    校验顺序：策略名 → 每个工具是否属于该策略 → 工具个数。
    """
    _check_strategy(strategy)
    label = _STRATEGY_LABELS[strategy]
    allowed = _TOOLS_BY_STRATEGY[strategy]
    if tools is not None:
        for tool in tools:
            if tool not in allowed:
                raise ValueError(f"工具 '{tool}' 不能用于{label}策略")
    effective = effective_search_tools(strategy, tools)
    if strategy == STRATEGY_FIXED:
        if len(effective) != 1:
            raise ValueError("固定调用策略只能选择一个工具")
    elif not effective:
        raise ValueError("多轮调用策略至少选择一个工具")
