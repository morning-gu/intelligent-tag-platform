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

组装用列表拼接而非 `str.format`：输出契约里全是字面花括号，拼接从根上
避免转义漏写。
"""

from __future__ import annotations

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


__all__ = [
    "SOURCE_LINE_TEMPLATE",
    "WEBSEARCH_MARKER",
    "WEBSEARCH_PROMPT_VERSION",
    "WEBSEARCH_RETRY_HINT",
    "build_websearch_classify_prompt",
    "build_websearch_newword_prompt",
]
