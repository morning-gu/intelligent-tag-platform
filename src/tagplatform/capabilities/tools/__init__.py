"""工具调用能力包出口：Tool 协议、ToolResult、注册表与百度搜索工具。

能力层定位（四层重构，与 llm/embed/adapters 平行）：本包是通用工具调用
能力（Tool 协议 + 注册表），百度联网搜索是首个实现。传输层可注入便于
测试零网络；防滑坡规则：流程编排、领域规则禁止入层，业务知识上限 =
schema 常量。
"""

from tagplatform.capabilities.tools.baidu_search import (
    BAIDU_SEARCH_URL,
    BaiduSearchTool,
    HttpTransport,
    build_baidu_search_tool,
    make_baidu_search_tool,
)
from tagplatform.capabilities.tools.base import (
    Tool,
    ToolResult,
    get_tool,
    list_tools,
    register_tool,
)

__all__ = [
    "BAIDU_SEARCH_URL",
    "BaiduSearchTool",
    "HttpTransport",
    "Tool",
    "ToolResult",
    "build_baidu_search_tool",
    "get_tool",
    "list_tools",
    "make_baidu_search_tool",
    "register_tool",
]
