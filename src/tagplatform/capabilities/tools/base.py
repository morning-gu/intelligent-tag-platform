"""通用工具调用能力：Tool 协议、ToolResult 结构与工具注册表。

能力层定位（与 llm/embed/adapters 平行）：本包收口外部工具调用（联网搜
索、知识检索等），提供统一的协议契约与注册表。每个工具实现 Tool 协议，
通过 execute(params) 返回 ToolResult。传输层可注入便于测试零网络。

防滑坡规则：流程编排、领域规则禁止入层，业务知识上限 = schema 常量。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class ToolResult:
    """工具调用统一返回结构。

    - tool: 工具名（与 Tool.name 一致）
    - ok: 成功标志；False 时 error 非空
    - items: 结构化结果列表（每项为 dict，字段由工具定义）
    - error: 错误信息（成功时为空串）
    - raw: 原始响应（调试/审计用，成功时有值）
    """

    tool: str
    ok: bool
    items: list[dict] = field(default_factory=list)
    error: str = ""
    raw: dict | None = None


class Tool(Protocol):
    """通用工具协议：外部能力调用的统一契约。

    约定：
    - name 唯一标识工具（如 "baidu_search"），同一 name 不可重复注册；
    - description 供调用方理解工具用途；
    - execute(params) 接收参数字典，返回 ToolResult。
    """

    name: str
    description: str

    def execute(self, params: dict) -> ToolResult: ...


# 模块级注册表：name -> 工具实例（阶段 1 单进程足够，与 adapters 一致）
_REGISTRY: dict[str, Tool] = {}


def register_tool(tool: Tool) -> None:
    """注册工具；name 重复抛 ValueError。"""
    if tool.name in _REGISTRY:
        raise ValueError(
            f"工具 name 已注册: {tool.name}（可用: {list_tools()}）"
        )
    _REGISTRY[tool.name] = tool


def get_tool(name: str) -> Tool:
    """按 name 取工具；未注册抛 KeyError，信息列出可用 name。"""
    try:
        return _REGISTRY[name]
    except KeyError:
        raise KeyError(
            f"未注册的工具 name: {name!r}（可用: {list_tools()}）"
        ) from None


def list_tools() -> list[str]:
    """列出全部已注册工具名（排序返回，保证确定性）。"""
    return sorted(_REGISTRY)
