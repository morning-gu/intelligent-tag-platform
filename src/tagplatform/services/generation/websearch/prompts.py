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

#: v6 归纳引用重试提示：产出格式合法但存在「未引用有效资料」被过滤的行
#: （结构合法不触发 LLMParseError，需专项补救——producer 检测到
#: CAUSE_CITATION 后追加，模型补写 [n] 重交一次；与解析重试共用一次配额）
WEBSEARCH_CITATION_RETRY_HINT = (
    "\n\n上一次输出里有标签因「reason 未引用有效资料编号」被过滤：reason 必须"
    "以 [n] 形式引用至少一条资料编号（n 是资料清单里存在的编号）。请只重写被"
    '过滤的标签，输出一个 JSON 对象：{"tags": [...]}，格式同前；'
    "已通过校验的标签不要重复输出。"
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
    "c) 固定值标签：tag_id 取自清单，tag_name 写该标签的名称；多项都"
    "有资料依据时逐项分别输出（一个 tag_id 只输出一条，不要重复）；",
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

#: 工具调用轮次上限（producer 钉常量，prompt 规则同步告知模型）。
#: 5 → 8（第八轮）：5 轮时「5 家机构各查一届」恰好占满预算，模型直查
#: 一届无本片后就交稿，没有余量补查相邻届（Lambs 第 41 届柏林银熊、
#: Avatar 第 67 届威尼斯 3-D 奖因此漏报）。
MAX_TOOL_ROUNDS_V7 = 8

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

#: 维基百科站内搜索的工具定义（v7 多选口径：与博查/百度 schema 并列
#: 下发）。MediaWiki 免密钥（api.php 匿名访问），参数面只开 query/
#: max_results；站点限定（sites）无站内语义、被执行层忽略（MediaWiki
#: 工具侧已处理）。schema 与 mediawiki_search.execute 的校验对齐。
WIKIPEDIA_SEARCH_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "wikipedia_search",
        "description": (
            "维基百科站内搜索：按查询词检索维基百科条目，返回条目标题、"
            "链接与摘要片段。适合核实影片背景资料、主创信息、改编来源等"
            "百科类信息。"),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "检索查询词（如：片名+主创名/奖项名）",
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

#: 豆瓣获奖页直查工具定义（v7 增益腿：与搜索供应商 schema 并列下发）。
#: 参数面只开 award（中文奖项名含届次）——工具按届次直抓豆瓣整页获奖
#: 枚举，绕开搜索摘要截断。schema 与 douban_awards.execute 的校验对齐。
DOUBAN_AWARDS_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "douban_awards",
        "description": (
            "豆瓣获奖名单直查：按奖项名（含届次，如「第42届金球奖」）返回"
            "该届电影类全部获奖条目（类目：获奖者《影片》），不受搜索摘要"
            "截断影响。核实电影节获奖情况时优先用本工具。"),
        "parameters": {
            "type": "object",
            "properties": {
                "award": {
                    "type": "string",
                    "description": "奖项名，含届次与机构（如：第42届金球奖、"
                    "第70届威尼斯国际电影节）",
                },
            },
            "required": ["award"],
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
    "a) 需要事实依据时调用工具核实（如本片的获奖情况、来源渠道、",
    "主创名单等）；资料里没有依据的标签不要产出；",
    "b) 核实获奖情况时优先用 douban_awards（award 写「第N届+机构名」，",
    "如「第42届金球奖」「第70届威尼斯国际电影节」）拿该届完整获奖名单，",
    "再用搜索工具补查豆瓣未收录的奖项（如工会奖、影评人协会奖）；豆瓣",
    "整页名单要通读后逐项核对——凡属本片的条目（含费比西、青年电影、",
    "电影未来等冷门类别）都逐项产出，不要只挑最显眼的一项；",
    "c) 检索词贴合要核实的方向（如「片名+奖项名+获奖名单」），一次一"
    f"个方向，最多 {MAX_TOOL_ROUNDS_V7} 轮；",
    "d) 命中获奖名单/枚举页但摘要被截断、看不到具体获奖项时，不要凭"
    "截断摘要交稿或漏报——用 douban_awards 按届次直查，或换「片名+具体"
    "奖项名（如最佳配乐、最佳化妆）」定向再查一轮，确认后再逐项产出；",
    "e) 影片可能获得多家机构（奥斯卡、金球、戛纳、威尼斯、柏林、工",
    "会奖等）的奖项：已知其中一家时不要就此停手，用 douban_awards 逐家",
    "核查其他主要机构（不同机构各查一次，不要把多家混进一个检索词；",
    "也不要用「戛纳 威尼斯 柏林」这类多机构混合检索词替代直查）——奥",
    "斯卡/金球之外，戛纳、威尼斯、柏林每家都要单独直查一轮；届次换算",
    "有陷阱（各电影节届次与公历年份的关系不稳定，同一部片可能参评上",
    "映年或次年甚至第三年的届），**不要自行推算届次**：先定向搜「片名+",
    "电影节+获奖/入围」从结果文字里读出「第N届」再直查该届；直查该届",
    "名单没有本片时**必须把前后相邻的届再各查一轮**（上一年与下一年",
    "两届都查），两届都没有才排除该机构；名单里没有的机构不要硬凑；",
    "f) 判定「素材来源」（改编/原创）看**剧本的一手来源与忠实程度**，",
    "并追到素材的**最早源头**：改编自纯虚构小说 → 只标小说改编；改编自",
    "当事人自传/回忆录/非虚构纪实作品，且影片忠实再现其真实经历（人物",
    "原型、事件经过基本照实）→ 同时标小说改编和真实事件改编两项；",
    "无既有作品依据、由编剧原创但忠实再现真实人物/事件（人物原型、事",
    "件经过基本照实）→ 真实事件改编；只借真实案件/人物作灵感、人物情节",
    "大幅虚构（主线经过、关键人物与结局都明显改写，改名换姓本身不算大",
    "幅虚构）→ 原创剧本，不要因「根据真实事件改编」的宣传语就标真实事",
    "件改编；改编自民间传说/影视作品/游戏等既有作品 → 对应改编类；",
    "续集片：沿用角色/世界观最早出自**已出版小说**（即使本片剧本并非",
    "直接改编自该小说，如侏罗纪公园3 沿用克莱顿小说的角色、魔戒/谍影",
    "重重续集）→ 小说改编；角色为**前作电影原创**（星战、夺宝奇兵、",
    "捉鬼敢死队、加勒比海盗等续集）→ 原创剧本；不要被维基「本片并非",
    "改编自小说」的表述带偏——只要角色/设定源自小说系列即算小说改编；",
    "f1) 追根溯源两则：既有小说原著、本片又翻拍自该小说的旧版电影 →",
    "只标小说改编（不再标影视作品改编，旧版电影只是中间载体）；经小",
    "说/戏剧/音乐剧改编但源头是民间传说/都市传说（如理发师陶德、德古",
    "拉）→ 民间传说改编；",
    "f2) 编剧工会（WGA）与奥斯卡的「最佳原创剧本」是工会资格口径（首",
    "部剧本未改编自既有作品即可参评），不等于影片主线事件不真实：若检",
    "索证据表明主线事件真实发生（如真实 FBI 行动 Abscam）且影片忠实再",
    "现其经过 → 按规则 f 标真实事件改编，不要拿 WGA/奥斯卡「原创剧本」",
    "获奖记录反推出「主线纯属虚构」；非虚构纪实作品的一手来源（如派",
    "勒吉《Casino》、古德费洛）在书页/影评/主创访谈里明确记载真实人物",
    "原型与真实事件经过 → **两项都要标**（小说改编+真实事件改编），只",
    "标其中一项即为漏报；**真实性的分界是「是否改编自已出版书籍」**：",
    "无书籍依据、主创仅口头/访谈提及人物原型或案件灵感（如盗火线，",
    "迈克尔·曼原创剧本、访谈里提及芝加哥警探与劫匪原型）→ 只标原创",
    "剧本，不因访谈里的真实原型记载改标真实事件改编；也不因聚合了多",
    "起案件元素而同时标「真实事件改编」；",
    "g) 资料足够或没有可核实的方向时，停止调用工具，直接按输出格式",
    "交稿；交稿后再调用工具无效。",
]

#: 交稿轮解析失败的重试提示：输出契约与 v6 归纳相同，复用
#: WEBSEARCH_SUMMARY_RETRY_HINT（以独立 user 消息追加）。

#: 轮次到上限仍想调工具时的强制交稿提示（producer 回填）
WEBSEARCH_V7_FORCE_FINALIZE_HINT = (
    "已达到工具调用轮次上限：不要再调用任何工具，现在直接按输出格式"
    "交稿（资料里没有依据就输出空数组）。"
)

#: 交稿轮仍返回工具调用后的专用重试提示：交稿阶段工具已在请求层剥离
#: （strip_tools），模型物理上无法再调用工具——把这一点讲明并强调直接
#: 输出交稿 JSON（含形状契约），区别于普通解析失败的
#: WEBSEARCH_SUMMARY_RETRY_HINT
WEBSEARCH_V7_NO_TOOLS_RETRY_HINT = (
    "\n\n上一次交稿时你仍在请求调用工具，但交稿阶段工具已禁用，请求不会"
    "被执行。现在直接按输出格式交稿：只输出一个 JSON 对象（以 { 开头、"
    '以 } 结尾），含 "tags" 一个数组键（资料里没有依据就输出空数组）；'
    '每行元素是 {"tag_id": "标签清单里的 tag_id", "tag_name": "标签名称", '
    '"reason": "一句话依据，引用 [n]"}。不要输出解释文字或 Markdown '
    "代码块。"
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
    "DOUBAN_AWARDS_TOOL_SCHEMA",
    "WEBSEARCH_RETRY_HINT",
    "WEBSEARCH_KEYWORD_RETRY_HINT",
    "WEBSEARCH_SUMMARY_RETRY_HINT",
    "WEBSEARCH_CITATION_RETRY_HINT",
    "WEBSEARCH_V7_FORCE_FINALIZE_HINT",
    "build_websearch_classify_prompt",
    "build_websearch_newword_prompt",
    "build_websearch_keyword_prompt",
    "build_websearch_summary_prompt",
    "build_websearch_agent_messages",
]
