"""联网搜索模式的 prompt 文案与组装（供 WebSearchProducer 逐目录调用）。

v2 重构：每个 `dir_online` 目录**独立**一次调用，prompt 按目录任务二分：

- **分类式**（目录有可用标签）：候选清单逐行渲染，模型只能输出
  `tag_id`，选不中输出空数组；
- **新词式**（目录无可用标签）：凭检索资料产出库外新词（name + reason），
  依据文本 = 目录描述。

为什么不进 `capabilities/prompts/`：那里是"库里可配置模板"的注册表
（Phase 5 Task 3 起 `MODES = ()`——closed 转 v5 自拼后已无外部模板
mode，读取表空置但设施保留），而本模式声明 `builds_prompt = True`
（自拼多段消息、含检索结果与库内词表），执行器装配时不会去取库模板。
因此文案以本模块私有常量就地维护，改文案 = 改本文件。

v6 增量（关键字检索 + 引用取证）：关键字生成与标签归纳两段独立
prompt（标志行 `WEBSEARCH_KEYWORD_MARKER` / `WEBSEARCH_SUMMARY_MARKER`），
标签清单按 `V6_TAG_LINE_TEMPLATE` 渲染（含 tag_type），归纳资料沿用
`_hit_line` 的 `- [n]` 编号行供模型引用。文案就地维护的思路不变。

组装用列表拼接而非 `str.format`：输出契约里全是字面花括号，拼接从根上
避免转义漏写。
"""

from __future__ import annotations

from collections.abc import Sequence

from tagplatform.capabilities.tools.search import SearchHit
from tagplatform.services.tags.library import TagDef

#: 本模式伪 LLM 分流标志（mock.py 逐字对齐，改动需同改两侧）
WEBSEARCH_MARKER = "## 联网搜索标签生成"

#: 口径版本（落 generation_task.prompt_version，换算法时区分历史结果）
#: v5：检索资料节可带「逐项枚举核对」提示行（二跳 refine prompt）+ 检索
#: 站点限定（include）与二跳检索上线
WEBSEARCH_PROMPT_VERSION = "websearch-v5"

#: 分类候选行的格式（mock.py 逐字对齐解析）
SOURCE_LINE_TEMPLATE = "- 候选标签：{tag_id}｜{tag_name}"

#: 解析重试提示：描述的输出形状必须与 parse.parse_websearch_output 同改
WEBSEARCH_RETRY_HINT = (
    "\n\n上一次输出无法解析：请只输出一个 JSON 对象（以 { 开头、以 } 结尾），"
    '含 "tags" 一个数组键；每行元素是 {"tag_id": "候选清单里的 tag_id", '
    '"reason": "一句话依据"}（分类任务）或 {"name": "标签全称", '
    '"reason": "一句话依据"}（新词任务）。不要输出解释文字或 Markdown 代码块。'
)

_ROLE_LINES = [
    WEBSEARCH_MARKER,
    "你是影视内容标签专家。本任务只依据影片名称与联网检索资料，为指定",
    "标签目录产出标签。不得凭猜测编造，也不得为凑数硬凑。",
]

_TAG_RULE_LINES = [
    "## 标签产出规则",
    "a) 标签名称须完整、可直接读，含必要的限定信息（机构、届次、年份等，"
    "如有）；",
    "b) 一项事实一条标签，多项时逐条分别输出；",
    "c) 检索资料里没有依据时输出空数组，不要凭空编造。",
]

_OUTPUT_FORMAT_LINES_CLASSIFY = [
    "## 输出格式",
    "只输出一个 JSON 对象：",
    '{"tags": [{"tag_id": "候选清单里的 tag_id", "reason": "一句话依据"}]}',
    "没有可输出的标签用空数组。不要输出任何其他文字。",
]

_OUTPUT_FORMAT_LINES_NEWWORD = [
    "## 输出格式",
    "只输出一个 JSON 对象：",
    '{"tags": [{"name": "标签全称", "reason": "一句话依据"}]}',
    "没有可输出的标签用空数组。不要输出任何其他文字。",
]


# ---- v6（关键字生成 + 标签归纳）----

#: v6 关键字生成分支的伪 LLM 分流标志（mock.py 逐字对齐，改动需同改两侧）
WEBSEARCH_KEYWORD_MARKER = "## 联网搜索关键字生成"

#: v6 标签归纳分支的伪 LLM 分流标志（mock.py 逐字对齐，改动需同改两侧）
WEBSEARCH_SUMMARY_MARKER = "## 联网搜索标签归纳"

#: v6 口径版本（落 generation_task.prompt_version）
WEBSEARCH_V6_PROMPT_VERSION = "websearch-v6"

#: v6 目录标签清单行的格式（tag_type 写库内原值；mock.py 逐字对齐解析）
V6_TAG_LINE_TEMPLATE = "- 标签：{tag_id}｜{tag_name}｜{tag_type}｜{description}"

#: v6 关键字解析重试提示：描述的输出形状必须与 parse.parse_websearch_keywords 同改
WEBSEARCH_KEYWORD_RETRY_HINT = (
    "\n\n上一次输出无法解析：请只输出一个 JSON 对象（以 { 开头、以 } 结尾），"
    '含 "keywords" 一个字符串数组键（2 到 5 个检索关键字）。'
    "不要输出解释文字或 Markdown 代码块。"
)

#: v6 归纳解析重试提示：描述的输出形状必须与 parse.parse_websearch_summary 同改
WEBSEARCH_SUMMARY_RETRY_HINT = (
    "\n\n上一次输出无法解析：请只输出一个 JSON 对象（以 { 开头、以 } 结尾），"
    '含 "tags" 一个数组键；每行元素是 {"tag_id": "标签清单里的 tag_id", '
    '"tag_name": "标签名称", "reason": "一句话依据，引用 [n]"}。'
    "不要输出解释文字或 Markdown 代码块。"
)

_V6_KEYWORD_ROLE_LINES = [
    "你是影视内容标签专家。为指定标签目录设计联网检索关键字，帮助找到",
    "能佐证该影片标签的资料。",
]

_V6_KEYWORD_RULE_LINES = [
    "## 关键字规则",
    "a) 设计 2 到 5 个检索关键字，每个不超过 12 个字；",
    "b) 关键字是资料里会出现的词（奖项名、名单、来源类型等），不是长句，"
    "也不要把片名放进关键字；",
    "c) 关键字贴合目录说明与标签清单，能覆盖不同的标签方向；",
    "d) 不生成「提名」「入围」「候选」类关键字——它们会拉回提名名单页，"
    "而目录口径只认实际获奖/实际来源。",
]

_OUTPUT_FORMAT_LINES_KEYWORD = [
    "## 输出格式",
    "只输出一个 JSON 对象：",
    '{"keywords": ["关键字1", "关键字2"]}',
    "没有合适的关键字用空数组。不要输出任何其他文字。",
]

_V6_SUMMARY_ROLE_LINES = [
    "你是影视内容标签专家。本任务只依据下方联网检索资料，为指定标签目录",
    "归纳标签。不得凭猜测编造，也不得为凑数硬凑。",
]

_V6_SUMMARY_RULE_LINES = [
    "## 归纳规则",
    "a) 只依据检索资料，资料里没有依据时输出空数组，不要凭空编造；",
    "b) 一项事实一条标签，多项时逐条分别输出；",
    "c) 固定值标签：tag_id 取自清单，tag_name 写该标签的名称，整个目录"
    "最多输出一条固定值标签（互斥分类取最贴切的一个，不要多条并列）；",
    "d) 泛化值标签：tag_id 取自清单（表示类别），tag_name 写实际值全称，"
    "按该标签描述的要求写全（含届次、机构、奖项名等，如有）；tag_name "
    "本身不要加括号附注（英文原名、片名、获奖人等写进 reason）；同一个 "
    "tag_id 可以输出多条；不能把泛化标签本身的名称当作 tag_name；",
    "e) reason 用一句话说明依据，并以 [n] 的形式引用支持该标签的资料"
    "编号，可引用多个；只写依据本身，不要把「修正思考」等推理过程"
    "写进 reason。",
]

_OUTPUT_FORMAT_LINES_SUMMARY = [
    "## 输出格式",
    "只输出一个 JSON 对象：",
    '{"tags": [{"tag_id": "标签清单里的 tag_id", "tag_name": "标签名称", '
    '"reason": "一句话依据，引用 [n]"}]}',
    "没有可输出的标签用空数组。不要输出任何其他文字。",
]


# ---- v7（智能体 function calling：搜索工具交给模型自主调用）----

#: v7 智能体分支的伪 LLM 分流标志（mock.py 逐字对齐，改动需同改两侧）
WEBSEARCH_V7_MARKER = "## 联网搜索智能体"

#: v7 口径版本（落 generation_task.prompt_version）
WEBSEARCH_V7_PROMPT_VERSION = "websearch-v7"

#: 工具调用轮次上限（producer 钉常量，prompt 规则同步告知模型）
MAX_TOOL_ROUNDS_V7 = 5

#: 博查搜索的工具定义（OpenAI function calling 形态）。参数面只开
#: query/max_results：站点限定（include/sites）由 producer 按
#: settings.search_include_sites 统一补默认（模型不感知部署配置）；
#: mode 恒 web（AI 双发是 v5/v6 增强层，v7 不保留——何时检索、搜什么
#: 由模型自主决定）。schema 与 bocha_search.execute 的校验对齐。
BOCHA_SEARCH_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "bocha_search",
        "description": (
            "博查联网搜索：按查询词检索中文网页，返回标题、摘要与链接。"
            "适合核实获奖名单、新闻报道、百科词条等公开资料。"),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "检索查询词（如：片名+奖项名+获奖名单）",
                },
                "max_results": {
                    "type": "integer", "minimum": 1, "maximum": 10,
                    "description": "返回条数（默认 6）",
                },
            },
            "required": ["query"],
        },
    },
}

#: 百度搜索的工具定义（口径同博查；sites 不开给模型——由 producer
#: 按设置补默认）
BAIDU_SEARCH_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "baidu_search",
        "description": "百度联网搜索：按查询词检索网页，返回标题、正文摘要与链接。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "检索查询词（如：片名+奖项名+获奖名单）",
                },
                "max_results": {
                    "type": "integer", "minimum": 1, "maximum": 10,
                    "description": "返回条数（默认 6）",
                },
            },
            "required": ["query"],
        },
    },
}

_V7_ROLE_LINES = [
    WEBSEARCH_V7_MARKER,
    "你是影视内容标签专家。你可以调用搜索工具核实资料，为指定标签",
    "目录产出标签。只依据检索到的资料产出，不得凭猜测编造，也不得为",
    "凑数硬凑。",
]

_V7_TOOL_RULE_LINES = [
    "## 工具使用规则",
    "a) 需要事实依据时调用搜索工具核实（如本片的获奖情况、来源渠道、",
    "主创名单等）；资料里没有依据的标签不要产出；",
    "b) 检索词贴合要核实的方向（如「片名+奖项名+获奖名单」），一次一"
    f"个方向，最多 {MAX_TOOL_ROUNDS_V7} 轮；",
    "c) 资料足够或没有可核实的方向时，停止调用工具，直接按输出格式"
    "交稿；交稿后再调用工具无效。",
]

#: 交稿轮解析失败的重试提示：输出契约与 v6 归纳相同，复用
#: WEBSEARCH_SUMMARY_RETRY_HINT（以独立 user 消息追加）。

#: 轮次到上限仍想调工具时的强制交稿提示（producer 回填）
WEBSEARCH_V7_FORCE_FINALIZE_HINT = (
    "已达到工具调用轮次上限：不要再调用任何工具，现在直接按输出格式"
    "交稿（资料里没有依据就输出空数组）。"
)


def build_websearch_agent_messages(
    title: str,
    *,
    dir_name: str,
    description: str,
    tags: Sequence[TagDef],
) -> list[dict]:
    """v7 智能体初始消息（单条 user）：目录与标签清单 + 工具规则 + 交稿契约。

    检索资料不在初始消息里——由模型自主调工具逐轮带回（`role=tool`
    消息回填，producer 侧循环）。标签清单沿用 v6 行格式（`_v6_tag_line`，
    mock 分流逐字对齐）；产出规则与交稿契约复用 v6 归纳的常量（v7 只换
    「资料从哪来」：v6 是 producer 预检索拼接进 prompt，v7 是模型自主
    检索）。产出契约与 parse.parse_websearch_summary 同改。
    """
    lines = list(_V7_ROLE_LINES)
    lines += ["", "## 影片", f"《{title}》", ""]
    lines += ["## 目标目录", f"{dir_name}"]
    if description:
        lines += ["", f"目录说明：{description}"]
    lines.append("")
    lines.append("## 目录标签清单")
    lines += [_v6_tag_line(tag) for tag in tags]
    lines.append("")
    lines += _V7_TOOL_RULE_LINES
    lines.append("")
    lines += _V6_SUMMARY_RULE_LINES
    lines.append("")
    lines += _OUTPUT_FORMAT_LINES_SUMMARY
    return [{"role": "user", "content": "\n".join(lines)}]


def _v6_tag_line(tag: TagDef) -> str:
    """一条目录标签清单行（tag_type 写库内原值，mock 逐字对齐解析）。"""
    return V6_TAG_LINE_TEMPLATE.format(
        tag_id=tag.tag_id, tag_name=tag.tag_name,
        tag_type=tag.tag_type, description=tag.description)


def _hit_line(index: int, hit: SearchHit) -> str:
    """一条检索资料的渲染行（标题 / 摘要 / 链接，摘要已由 tools.search 截断）。"""
    return f"- [{index}] {hit.title}｜{hit.text}（{hit.url}）"


#: 二跳 refine prompt 的枚举核对提示行（producer `_refine_with_second_hop`
#: 传 enumerate_hint=True 时插入检索资料节前；mock 分流 marker 不受影响）
_ENUMERATE_HINT_LINE = (
    "（提示：下方资料可能来自获奖名单/枚举页，请逐项核对资料中出现的"
    "每一项获奖条目——同一届奖项常含最佳影片、最佳导演、最佳编剧等多项"
    "细分项，一项一条标签，不得合并成「等奖项」或只挑最大的一项。）"
)


def _base_lines(title: str, dir_name: str, description: str,
                hits: tuple[SearchHit, ...] | list[SearchHit],
                *, enumerate_hint: bool = False) -> list[str]:
    """标志节 + 影片 + 目录说明 + 检索资料（两种任务共用骨架）。"""
    lines = list(_ROLE_LINES)
    lines += ["", "## 影片", f"《{title}》", ""]
    lines += ["## 目标目录", f"{dir_name}"]
    if description:
        lines += ["", f"目录说明：{description}"]
    lines.append("")
    lines.append("## 联网检索资料")
    if hits:
        lines += [_hit_line(index, hit) for index, hit in enumerate(hits, 1)]
    else:
        lines.append("（本轮无检索资料，请仅基于影片名称与你既有知识作答，"
                     "无法确认时不输出。）")
    if enumerate_hint:
        lines.insert(
            lines.index("## 联网检索资料") + 1, _ENUMERATE_HINT_LINE)
    lines.append("")
    lines += _TAG_RULE_LINES
    return lines


def build_websearch_classify_prompt(
    title: str,
    *,
    dir_name: str,
    description: str = "",
    hits: tuple[SearchHit, ...] | list[SearchHit] = (),
    candidate_tags: tuple[TagDef, ...] | list[TagDef] = (),
    enumerate_hint: bool = False,
) -> str:
    """分类任务 prompt：目录有候选词表，模型只能输出 tag_id。"""
    lines = _base_lines(title, dir_name, description, hits,
                        enumerate_hint=enumerate_hint)
    lines += [
        "",
        "## 分类规则",
        "只能从下方候选清单里选，输出其 tag_id；清单里没有能准确描述",
        "该作品的候选时，tags 必须是空数组，不要新造名称。",
    ]
    lines.append("")
    lines.append("## 候选标签清单")
    if candidate_tags:
        lines += [
            SOURCE_LINE_TEMPLATE.format(tag_id=tag.tag_id, tag_name=tag.tag_name)
            for tag in candidate_tags
        ]
    else:
        lines.append("（候选清单为空：不允许输出任何标签。）")
    lines.append("")
    lines += _OUTPUT_FORMAT_LINES_CLASSIFY
    return "\n".join(lines)


def build_websearch_newword_prompt(
    title: str,
    *,
    dir_name: str,
    description: str = "",
    hits: tuple[SearchHit, ...] | list[SearchHit] = (),
    enumerate_hint: bool = False,
) -> str:
    """新词任务 prompt：目录无既有标签，模型产出库外新词（name）。"""
    lines = _base_lines(title, dir_name, description, hits,
                        enumerate_hint=enumerate_hint)
    lines += [
        "",
        "## 新词生成规则",
        "目录下暂无既有标签，为该作品生成贴合上述目录说明的新标签；",
        "每条新词一个独立标签值，名称写完整（含机构、届次/年份等",
        "可核验信息，如有）。",
    ]
    lines.append("")
    lines += _OUTPUT_FORMAT_LINES_NEWWORD
    return "\n".join(lines)


def build_websearch_keyword_prompt(
    title: str,
    *,
    dir_name: str,
    description: str,
    tags: Sequence[TagDef],
) -> str:
    """v6 关键字生成 prompt：按目录标签清单设计 2-5 个检索关键字。

    检索资料节没有（此调用发生在检索之前）；片名进 prompt 仅用于"关键字
    不含片名"的约束。产出契约与 parse.parse_websearch_keywords 同改。
    """
    lines = [WEBSEARCH_KEYWORD_MARKER]
    lines += _V6_KEYWORD_ROLE_LINES
    lines += ["", "## 影片", f"《{title}》", ""]
    lines += ["## 目标目录", f"{dir_name}"]
    if description:
        lines += ["", f"目录说明：{description}"]
    lines.append("")
    lines.append("## 目录标签清单")
    if tags:
        lines += [_v6_tag_line(tag) for tag in tags]
    else:
        lines.append("（该目录暂无标签，请按目录说明设计通用关键字。）")
    lines.append("")
    lines += _V6_KEYWORD_RULE_LINES
    lines.append("")
    lines += _OUTPUT_FORMAT_LINES_KEYWORD
    return "\n".join(lines)


def build_websearch_summary_prompt(
    title: str,
    *,
    dir_name: str,
    description: str,
    hits: Sequence[SearchHit],
    tags: Sequence[TagDef],
    enumerate_hint: bool = False,
) -> str:
    """v6 标签归纳 prompt：资料按 `[n]` 编号，模型输出 tag_id + tag_name +
    reason（reason 引用资料编号）。

    资料行沿用 `_hit_line` 的 `- [{index}] 标题｜摘要（链接）`（编号在本次
    目录调用内有效）；调用方保证 hits 与 tags 非空（零命中目录不调模型、
    无标签目录直接跳过）。`enumerate_hint=True` 在资料节前插「逐项枚举
    核对」提示行（v6·定制二跳重问用，与 v5 二跳同款）。产出契约与
    parse.parse_websearch_summary 同改。
    """
    lines = [WEBSEARCH_SUMMARY_MARKER]
    lines += _V6_SUMMARY_ROLE_LINES
    lines += ["", "## 影片", f"《{title}》", ""]
    lines += ["## 目标目录", f"{dir_name}"]
    if description:
        lines += ["", f"目录说明：{description}"]
    lines.append("")
    lines.append("## 目录标签清单")
    lines += [_v6_tag_line(tag) for tag in tags]
    lines.append("")
    lines.append("## 联网检索资料")
    if enumerate_hint:
        lines.append(_ENUMERATE_HINT_LINE)
    lines += [_hit_line(index, hit) for index, hit in enumerate(hits, 1)]
    lines.append("")
    lines += _V6_SUMMARY_RULE_LINES
    lines.append("")
    lines += _OUTPUT_FORMAT_LINES_SUMMARY
    return "\n".join(lines)


__all__ = [
    "SOURCE_LINE_TEMPLATE",
    "V6_TAG_LINE_TEMPLATE",
    "WEBSEARCH_MARKER",
    "WEBSEARCH_KEYWORD_MARKER",
    "WEBSEARCH_SUMMARY_MARKER",
    "WEBSEARCH_V7_MARKER",
    "WEBSEARCH_PROMPT_VERSION",
    "WEBSEARCH_V6_PROMPT_VERSION",
    "WEBSEARCH_V7_PROMPT_VERSION",
    "MAX_TOOL_ROUNDS_V7",
    "BOCHA_SEARCH_TOOL_SCHEMA",
    "BAIDU_SEARCH_TOOL_SCHEMA",
    "WEBSEARCH_RETRY_HINT",
    "WEBSEARCH_KEYWORD_RETRY_HINT",
    "WEBSEARCH_SUMMARY_RETRY_HINT",
    "WEBSEARCH_V7_FORCE_FINALIZE_HINT",
    "build_websearch_classify_prompt",
    "build_websearch_newword_prompt",
    "build_websearch_keyword_prompt",
    "build_websearch_summary_prompt",
    "build_websearch_agent_messages",
]
