"""工具调用能力包出口，包含工具协议和联网搜索工具。"""

from tagplatform.capabilities.tools._http import HttpTransport
from tagplatform.capabilities.tools.baidu_search import (
    BAIDU_SEARCH_URL,
    BaiduSearchTool,
    build_baidu_search_tool,
    make_baidu_search_tool,
)
from tagplatform.capabilities.tools.base import (
    Tool,
    ToolResult,
)
from tagplatform.capabilities.tools.bocha_search import (
    BOCHA_AI_SEARCH_URL,
    BOCHA_SEARCH_URL,
    BochaSearchTool,
    build_bocha_search_tool,
    make_bocha_search_tool,
)
from tagplatform.capabilities.tools.douban_awards import (
    DoubanAwardsTool,
    build_douban_awards_tool,
    make_douban_awards_tool,
)
from tagplatform.capabilities.tools.mediawiki_search import (
    MEDIAWIKI_SEARCH_URL,
    MediaWikiSearchTool,
    build_mediawiki_search_tool,
    make_mediawiki_search_tool,
)
from tagplatform.capabilities.tools.search import (
    DEFAULT_MAX_RESULTS,
    SEARCH_PROVIDERS,
    SearchHit,
    build_web_search_tool,
    web_search,
)

__all__ = [
    "BAIDU_SEARCH_URL",
    "BOCHA_AI_SEARCH_URL",
    "BOCHA_SEARCH_URL",
    "MEDIAWIKI_SEARCH_URL",
    "DEFAULT_MAX_RESULTS",
    "SEARCH_PROVIDERS",
    "BaiduSearchTool",
    "BochaSearchTool",
    "DoubanAwardsTool",
    "MediaWikiSearchTool",
    "HttpTransport",
    "SearchHit",
    "Tool",
    "ToolResult",
    "build_baidu_search_tool",
    "build_bocha_search_tool",
    "build_douban_awards_tool",
    "build_mediawiki_search_tool",
    "build_web_search_tool",
    "make_baidu_search_tool",
    "make_bocha_search_tool",
    "make_douban_awards_tool",
    "make_mediawiki_search_tool",
    "web_search",
]
