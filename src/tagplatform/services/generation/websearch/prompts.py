"""联网搜索模式的 prompt 文案与组装（供 WebSearchProducer 调用）。

为什么不进 `capabilities/prompts/`：那里是"库里可配置模板"的注册表，只认
closed/open 两种 mode（`MODES = ("closed",)` 有断言守口），而本模式声明
`builds_prompt = True`（自拼多段消息、含检索结果与库内词表），执行器装配
时不会去取库模板。因此文案以本模块私有常量就地维护，改文案 = 改本文件。

组装用列表拼接而非 `str.format`：输出契约里全是字面花括号，拼接从根上
避免转义漏写。
"""

from __future__ import annotations

from tagplatform.capabilities.tools.search import SearchHit
from tagplatform.services.tags.library import TagDef

#: 本模式伪 LLM 分流标志（mock.py 逐字对齐，改动需同改两侧）
WEBSEARCH_MARKER = "## 联网搜索标签生成"

#: 口径版本（落 generation_task.prompt_version，换算法时区分历史结果）
WEBSEARCH_PROMPT_VERSION = "websearch-v1"

#: 素材来源候选行的格式（mock.py 逐字对齐解析）
SOURCE_LINE_TEMPLATE = "- 素材来源：{tag_id}｜{tag_name}"

#: 解析重试提示：描述的输出形状必须与 parse.parse_websearch_output 同改
WEBSEARCH_RETRY_HINT = (
    "\n\n上一次输出无法解析：请只输出一个 JSON 对象（以 { 开头、以 } 结尾），"
    "含 \"awards\" 与 \"sources\" 两个数组键；awards 的元素是 "
    "{\"name\": \"奖项全称\", \"reason\": \"依据\"}，sources 的元素是 "
    "{\"tag_id\": \"候选清单里的 tag_id\", \"reason\": \"依据\"}。"
    "不要输出解释文字或 Markdown 代码块。"
)

_ROLE_LINES = [
    WEBSEARCH_MARKER,
    "你是影视内容标签专家。本任务只依据影片名称与联网检索资料，产出两类标签：",
    "1) 获奖情况/荣誉：该视听节目获得的奖项/荣誉全称；",
    "2) 素材来源：该作品的内容来源类型（原创、改编自何物等）。",
    "不得凭猜测编造奖项，也不得为凑数硬凑素材来源。",
]

_AWARD_RULE_LINES = [
    "## 获奖情况/荣誉判定规则",
    "a) 每项奖项/荣誉必须给出完整名称，含颁奖机构、届次（如有）与具体",
    "   奖项名称；只收国内外省级以上、国家级协会或机构、国际专业组织",
    "   颁发的奖项，不含提名、入围、展映、票房纪录与影评人榜单；",
    "b) 一部作品获得多项奖项时必须逐项分别输出，每项一条独立记录；",
    "c) 名称里必须写清年份或届次 + 奖项类型，例如「第33届中国电影金鸡奖",
    "   最佳故事片奖」「国家广播电视总局2021年度优秀网络视听作品推选活动",
    "   优秀作品」；写不清届次/年份的（如仅「金鸡奖最佳故事片」）不要输出；",
    "d) 示例：电影《夺冠》→ 第33届中国电影金鸡奖最佳故事片奖；电影《寄生虫》",
    "   → 第92届奥斯卡金像奖最佳影片、第72届戛纳电影节金棕榈奖；",
    "   《我，就是中国》→ 国家广播电视总局2021年度优秀网络视听作品推选活动",
    "   优秀作品。",
]

_SOURCE_RULE_LINES = [
    "## 素材来源判定规则",
    "素材来源只能从下方候选清单里选，输出其 tag_id；清单里没有能准确描述",
    "该作品来源的候选时，sources 必须是空数组，不要新造名称。",
]

_OUTPUT_FORMAT_LINES = [
    "## 输出格式",
    "只输出一个 JSON 对象，两个键均为数组：",
    '{"awards": [{"name": "奖项全称", "reason": "一句话依据"}],',
    ' "sources": [{"tag_id": "候选清单里的 tag_id", "reason": "一句话依据"}]}',
    "没有可输出的类别用空数组。不要输出任何其他文字。",
]


def _hit_line(index: int, hit: SearchHit) -> str:
    """一条检索资料的渲染行（标题 / 摘要 / 链接，摘要已由 tools.search 截断）。"""
    return f"- [{index}] {hit.title}｜{hit.text}（{hit.url}）"


def build_websearch_prompt(
    title: str,
    *,
    hits: tuple[SearchHit, ...] | list[SearchHit] = (),
    award_names: tuple[str, ...] | list[str] = (),
    source_tags: tuple[TagDef, ...] | list[TagDef] = (),
) -> str:
    """拼出本模式的 user 消息正文（标志节在最前，供伪 LLM 分流）。"""
    lines = list(_ROLE_LINES)
    lines += ["", "## 影片", f"《{title}》", ""]

    lines.append("## 联网检索资料")
    if hits:
        lines += [_hit_line(index, hit) for index, hit in enumerate(hits, 1)]
    else:
        lines.append("（本轮无检索资料，请仅基于影片名称与你既有知识作答，"
                     "无法确认时不输出。）")
    lines.append("")

    lines += _AWARD_RULE_LINES
    if award_names:
        lines += ["", "## 已收录奖项（同名直接复用，勿重复造词）"]
        lines += [f"- 已收录奖项：{name}" for name in award_names]
    lines.append("")

    lines += _SOURCE_RULE_LINES
    lines.append("")
    lines.append("## 素材来源候选")
    if source_tags:
        lines += [
            SOURCE_LINE_TEMPLATE.format(tag_id=tag.tag_id, tag_name=tag.tag_name)
            for tag in source_tags
        ]
    else:
        lines.append("（库内没有可用的素材来源候选，sources 必须为空数组。）")
    lines.append("")

    lines += _OUTPUT_FORMAT_LINES
    return "\n".join(lines)


__all__ = [
    "SOURCE_LINE_TEMPLATE",
    "WEBSEARCH_MARKER",
    "WEBSEARCH_PROMPT_VERSION",
    "WEBSEARCH_RETRY_HINT",
    "build_websearch_prompt",
]