import pytest
from tagplatform.services.generation.websearch.strategy import (
    effective_search_tools, validate_websearch_policy)


def test_default_tools_by_strategy():
    assert effective_search_tools("fixed", None) == ("bocha",)
    assert effective_search_tools("multi_turn", None) == ("bocha", "douban")


def test_explicit_tools_dedupe_keep_order():
    assert effective_search_tools("multi_turn", ["baidu", "bocha", "baidu"]) == ("baidu", "bocha")


@pytest.mark.parametrize("strategy, tools, message", [
    ("v7", None, "未知的联网搜索策略"),
    ("fixed", None, None),
    ("fixed", ["wikipedia"], None),
    ("fixed", ["bocha", "baidu"], "固定调用策略只能选择一个工具"),
    ("fixed", [], "固定调用策略只能选择一个工具"),
    ("fixed", ["douban"], "不能用于固定调用策略"),
    ("multi_turn", None, None),
    ("multi_turn", ["bocha", "douban"], None),
    ("multi_turn", [], "多轮调用策略至少选择一个工具"),
    ("multi_turn", ["bing"], "不能用于多轮调用策略"),
])
def test_validate_rules(strategy, tools, message):
    if message is None:
        validate_websearch_policy(strategy, tools)
    else:
        with pytest.raises(ValueError, match=message):
            validate_websearch_policy(strategy, tools)
