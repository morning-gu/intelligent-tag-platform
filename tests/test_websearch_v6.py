"""联网搜索 v6（关键字检索 + 引用取证）的 prompt 组装与解析校验测试。

v6 契约（design 2026-12-17-websearch-v6 §3）：

- extract_citations：`[3]`、`[3,5]`、`[3，5]`、`【3】`等写法都算引用，
  按出现顺序去重；编号是否落在资料范围内由调用方（归纳解析）判断；
- parse_websearch_keywords：`{"keywords": [...]}` 清洗契约——去首尾空白、
  去空、casefold 去重、丢弃超 30 字的、最多 5 个；结构性问题（非 JSON
  对象、keywords 不是数组）抛 LLMParseError，缺键与 null 视为无产出；
- parse_websearch_summary：`{"tags": [{tag_id, tag_name, reason}]}` 逐条
  四步校验（格式 → tag_id → 类型规则 → 引用），任一步不过按原因进
  dropped；固定值名称一律写成库内名称，泛化值写去首尾空白的实际值并
  按目录内空白归一名去重；引用用完整 reason 提取，落库截 500 字；
- build_websearch_keyword_prompt / build_websearch_summary_prompt：首行
  即 v6 伪 LLM 分流标志节，标签清单按 V6_TAG_LINE_TEMPLATE 逐行渲染
  （mock 逐字对齐解析），归纳资料沿用 v5 的 `- [n] 标题｜摘要（链接）`。

零网络红线：纯函数测试，不触标签库、不出网（标签直接构造 TagDef）。
"""

import json

import pytest

from tagplatform.capabilities.tools.search import SearchHit
from tagplatform.services.generation.closed.parse import LLMParseError
from tagplatform.services.generation.websearch.parse import (
    CAUSE_CITATION,
    CAUSE_DUPLICATE,
    CAUSE_FORMAT,
    CAUSE_NAME,
    CAUSE_TAG_ID,
    extract_citations,
    parse_websearch_keywords,
    parse_websearch_summary,
)
from tagplatform.services.generation.websearch.prompts import (
    V6_TAG_LINE_TEMPLATE,
    WEBSEARCH_KEYWORD_MARKER,
    WEBSEARCH_SUMMARY_MARKER,
    build_websearch_keyword_prompt,
    build_websearch_summary_prompt,
)
from tagplatform.services.tags.library import TagDef

_AWARD_DESC = "记录影片获得的奖项与荣誉全称（含颁奖机构、届次/年份）"


def _v6_tags() -> tuple[TagDef, ...]:
    """v6 解析测试用的两枚标签：g1=金鸡奖（泛化值）、s1=小说改编（固定值）。"""
    return (
        TagDef(tag_id="g1", dir_id="dir_award", tag_name="金鸡奖",
               tag_type="val_generalized",
               description="影片获得的金鸡奖各奖项全称（含届次、奖项名）"),
        TagDef(tag_id="s1", dir_id="dir_source", tag_name="小说改编",
               tag_type="val_fixed", description="改编自既有小说"),
    )


def _tags_by_id() -> dict:
    return {t.tag_id: t for t in _v6_tags()}


def test_extract_citations_accepts_common_variants():
    assert extract_citations("依据[3]与[3,5]另有【7】") == (3, 5, 7)
    assert extract_citations("依据[ 3，5 ]") == (3, 5)
    assert extract_citations("无引用") == ()


def test_parse_keywords_cleans_dedupes_and_caps():
    content = json.dumps({"keywords": [" 获奖名单 ", "获奖名单", "", "x" * 31, "原著",
                                       "改编", "来源", "剧情", "导演"]})
    assert parse_websearch_keywords(content) == ("获奖名单", "原著", "改编", "来源", "剧情")
    assert parse_websearch_keywords('{"keywords": null}') == ()


@pytest.mark.parametrize("content", ["不是 JSON", "[1, 2]", '{"keywords": "获奖"}'])
def test_parse_keywords_structural_errors_raise(content):
    with pytest.raises(LLMParseError):
        parse_websearch_keywords(content)


def test_parse_summary_keeps_valid_tags_and_drops_invalid_with_cause():
    tags = _v6_tags()  # g1=金鸡奖(val_generalized)、s1=小说改编(val_fixed)
    content = json.dumps({"tags": [
        {"tag_id": "g1", "tag_name": "第33届中国电影金鸡奖最佳故事片奖", "reason": "资料明确记载[2]"},
        {"tag_id": "s1", "tag_name": "小说改编", "reason": "改编自同名小说[1]"},
        {"tag_id": "s1", "tag_name": "小说改编", "reason": "重复[1]"},
        {"tag_id": "g1", "tag_name": "金鸡奖", "reason": "只写了泛化名[1]"},
        {"tag_id": "g1", "tag_name": "第34届金鸡奖最佳导演奖", "reason": "没有引用"},
        {"tag_id": "g1", "tag_name": "第35届金鸡奖最佳摄影奖", "reason": "引用了不存在的编号[9]"},
        {"tag_id": "zz", "tag_name": "未知", "reason": "[1]"},
        {"tag_name": "缺 tag_id", "reason": "[1]"},
    ]})
    out = parse_websearch_summary(content, tags_by_id=_tags_by_id(), hit_count=3)
    assert [(k.tag.tag_id, k.name, k.refs) for k in out.kept] == [
        ("g1", "第33届中国电影金鸡奖最佳故事片奖", (2,)),
        ("s1", "小说改编", (1,)),
    ]
    assert [(d.tag_name, d.cause) for d in out.dropped] == [
        ("小说改编", CAUSE_DUPLICATE), ("金鸡奖", CAUSE_NAME),
        ("第34届金鸡奖最佳导演奖", CAUSE_CITATION), ("第35届金鸡奖最佳摄影奖", CAUSE_CITATION),
        ("未知", CAUSE_TAG_ID), ("缺 tag_id", CAUSE_FORMAT),
    ]


def test_parse_summary_fixed_tag_uses_library_name():
    tags = _v6_tags()
    content = json.dumps({"tags": [{"tag_id": "s1", "tag_name": "小说 改编", "reason": "[1]"}]})
    out = parse_websearch_summary(content, tags_by_id={t.tag_id: t for t in tags}, hit_count=1)
    assert out.kept[0].name == "小说改编"


def test_keyword_prompt_starts_with_marker_and_lists_tags():
    """关键字 prompt：首行是关键字标志节；含 ## 目标目录；每个标签一行
    V6_TAG_LINE_TEMPLATE；输出格式是 {"keywords": [...]}。"""
    prompt = build_websearch_keyword_prompt(
        "示例电影", dir_name="获奖情况/荣誉", description=_AWARD_DESC,
        tags=_v6_tags())
    assert prompt.splitlines()[0] == WEBSEARCH_KEYWORD_MARKER
    assert "## 目标目录" in prompt and "获奖情况/荣誉" in prompt
    for tag in _v6_tags():
        assert V6_TAG_LINE_TEMPLATE.format(
            tag_id=tag.tag_id, tag_name=tag.tag_name,
            tag_type=tag.tag_type, description=tag.description) in prompt
    assert '{"keywords": [' in prompt


def test_summary_prompt_renders_numbered_hits_and_type_rules():
    """归纳 prompt：首行是归纳标志节；资料行形如 `- [1] 标题｜摘要（链接）`；
    固定值与泛化值两类规则齐备；要求 reason 用 [n] 引用资料编号。"""
    hits = [SearchHit(title="获奖名单", url="https://example.test/a",
                      text="第33届中国电影金鸡奖最佳故事片", source="bocha")]
    prompt = build_websearch_summary_prompt(
        "示例电影", dir_name="获奖情况/荣誉", description=_AWARD_DESC,
        hits=hits, tags=_v6_tags())
    assert prompt.splitlines()[0] == WEBSEARCH_SUMMARY_MARKER
    assert ("- [1] 获奖名单｜第33届中国电影金鸡奖最佳故事片"
            "（https://example.test/a）") in prompt
    assert "固定值" in prompt and "泛化值" in prompt
    assert "[n]" in prompt


@pytest.mark.parametrize("content", ["不是 JSON", "[1, 2]", '{"tags": "获奖"}'])
def test_parse_summary_structural_errors_raise(content):
    """非 JSON 对象或 tags 不是数组抛 LLMParseError。"""
    with pytest.raises(LLMParseError):
        parse_websearch_summary(content, tags_by_id=_tags_by_id(), hit_count=3)
