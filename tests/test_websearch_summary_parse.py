"""联网搜索归纳输出解析（extract_citations / parse_websearch_summary）
的校验契约测试。

契约：

- extract_citations：`[3]`、`[3,5]`、`[3，5]`、`【3】`等写法都算引用，
  按出现顺序去重；编号是否落在资料范围内由调用方（归纳解析）判断；
- parse_websearch_summary：`{"tags": [{tag_id, tag_name, reason}]}` 逐条
  校验（格式 → tag_id → 类型规则 → 引用 → 去重），任一步不过按原因进
  dropped；固定值名称一律写成库内名称，泛化值写去首尾空白的实际值并
  按目录内空白归一名去重（固定值按 tag_id 去重：多项有据逐项分别产出，
  同一 tag_id 只收一条，2026-12-23 用户口径）；引用用完整 reason 提取，
  落库截 500 字；
  **通过引用校验的行才占据去重名额**——引用无效的行被过滤后，后续
  同名行仍可凭有效引用产出（2026-12-17 controller ruling）。

零网络红线：纯解析函数，不出网。
"""

import json

import pytest

from tagplatform.services.generation.closed.parse import LLMParseError
from tagplatform.services.generation.websearch.parse import (
    CAUSE_CITATION,
    CAUSE_DUPLICATE,
    CAUSE_FORMAT,
    CAUSE_NAME,
    CAUSE_TAG_ID,
    extract_citations,
    parse_websearch_summary,
)
from tagplatform.services.tags.library import TagDef


def _agent_tags() -> tuple[TagDef, ...]:
    """解析测试用的两枚标签：g1=金鸡奖（泛化值）、s1=小说改编（固定值）。"""
    return (
        TagDef(tag_id="g1", dir_id="dir_award", tag_name="金鸡奖",
               tag_type="val_generalized",
               description="影片获得的金鸡奖各奖项全称（含届次、奖项名）"),
        TagDef(tag_id="s1", dir_id="dir_source", tag_name="小说改编",
               tag_type="val_fixed", description="改编自既有小说"),
    )


def _tags_by_id() -> dict:
    return {t.tag_id: t for t in _agent_tags()}


def test_extract_citations_accepts_common_variants():
    assert extract_citations("依据[3]与[3,5]另有【7】") == (3, 5, 7)
    assert extract_citations("依据[ 3，5 ]") == (3, 5)
    assert extract_citations("无引用") == ()


def test_parse_summary_keeps_valid_tags_and_drops_invalid_with_cause():
    tags = _agent_tags()  # g1=金鸡奖(val_generalized)、s1=小说改编(val_fixed)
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
    tags = _agent_tags()
    content = json.dumps({"tags": [{"tag_id": "s1", "tag_name": "小说 改编", "reason": "[1]"}]})
    out = parse_websearch_summary(content, tags_by_id={t.tag_id: t for t in tags}, hit_count=1)
    assert out.kept[0].name == "小说改编"


def test_parse_summary_prior_kept_blocks_duplicates_for_retry_round():
    """引用补救轮的 prior_kept：首轮已产出的行占去重名额——补救轮重复
    输出同 tag_id / 同泛化名按 CAUSE_DUPLICATE 过滤，只有新行可产出。"""
    tags = _agent_tags()  # g1=金鸡奖(val_generalized)、s1=小说改编(val_fixed)
    tags_by_id = {t.tag_id: t for t in tags}
    first = parse_websearch_summary(json.dumps({"tags": [
        {"tag_id": "s1", "tag_name": "小说改编", "reason": "改编自同名小说[1]"},
        {"tag_id": "g1", "tag_name": "第33届金鸡奖最佳故事片奖", "reason": "[1]"},
    ]}), tags_by_id=tags_by_id, hit_count=1)
    assert len(first.kept) == 2
    retry = parse_websearch_summary(json.dumps({"tags": [
        # 重复 s1（首轮已产出）
        {"tag_id": "s1", "tag_name": "小说改编", "reason": "补写引用[1]"},
        # 重复 g1 同名泛化值（首轮已产出）
        {"tag_id": "g1", "tag_name": "第33届金鸡奖最佳故事片奖", "reason": "[1]"},
        # 新行：不同泛化值 → 可产出
        {"tag_id": "g1", "tag_name": "第33届金鸡奖最佳导演奖", "reason": "[1]"},
    ]}), tags_by_id=tags_by_id, hit_count=1, prior_kept=first.kept)
    assert [(k.tag.tag_id, k.name) for k in retry.kept] == [
        ("g1", "第33届金鸡奖最佳导演奖")]
    assert [d.cause for d in retry.dropped] == [
        CAUSE_DUPLICATE, CAUSE_DUPLICATE]


def test_parse_summary_strips_trailing_parenthetical():
    """泛化值 tag_name 的尾部括号附注确定性剥除（2026-12-20 用户口径：
    「第45届奥斯卡金像奖最佳影片（Best Motion Picture of the Year，
    《教父》，制片人…）」应只显示「第45届奥斯卡金像奖最佳影片」）——
    prompt 规则层已约束，解析侧兜底；全角/半角、多段连续剥，中缀括号
    保留。"""
    tags = _agent_tags()
    tags_by_id = {t.tag_id: t for t in tags}
    content = json.dumps({"tags": [
        # 全角单段（真实捕获形态：英文原名+片名+获奖人）
        {"tag_id": "g1", "reason": "[1]", "tag_name":
         "第45届奥斯卡金像奖最佳影片（Best Motion Picture of the Year，"
         "《教父》，制片人艾伯特·S·拉迪）"},
        # 半角括号 + 尾部多段连续剥
        {"tag_id": "g1", "reason": "[1]", "tag_name":
         "第30届金球奖最佳原创配乐(Nino Rota)（The Godfather）"},
        # 中缀括号保留不动
        {"tag_id": "g1", "reason": "[1]", "tag_name":
         "美国电影学会(AFI)百年百大电影"},
    ]})
    out = parse_websearch_summary(content, tags_by_id=tags_by_id, hit_count=1)
    assert [k.name for k in out.kept] == [
        "第45届奥斯卡金像奖最佳影片",
        "第30届金球奖最佳原创配乐",
        "美国电影学会(AFI)百年百大电影",
    ]


def test_parse_summary_parenthetical_strip_edge_cases():
    """剥括号边角：剥空 / 剥完等于泛化标签名 → CAUSE_NAME 丢弃；剥完
    重复的以裸名去重。"""
    from tagplatform.services.generation.websearch.parse import (
        strip_trailing_parenthetical,
    )
    # helper 直测：剥空返回空串
    assert strip_trailing_parenthetical("（仅附注）") == ""
    assert strip_trailing_parenthetical("（a）(b)") == ""
    tags = _agent_tags()  # g1=金鸡奖(val_generalized)
    tags_by_id = {t.tag_id: t for t in tags}
    content = json.dumps({"tags": [
        # 剥空 → 名称不合法
        {"tag_id": "g1", "tag_name": "（第58届金鸡奖最佳影片）", "reason": "[1]"},
        # 剥完恰为泛化标签名 → 名称不合法
        {"tag_id": "g1", "tag_name": "金鸡奖（第58届）", "reason": "[1]"},
        # 带附注与裸名重复：先到的裸名占名额，后到的附注行剥完判重复
        {"tag_id": "g1", "tag_name": "第58届金鸡奖最佳影片", "reason": "[1]"},
        {"tag_id": "g1", "tag_name": "第58届金鸡奖最佳影片（李安）", "reason": "[1]"},
    ]})
    out = parse_websearch_summary(content, tags_by_id=tags_by_id, hit_count=1)
    assert [k.name for k in out.kept] == ["第58届金鸡奖最佳影片"]
    assert [(d.tag_name, d.cause) for d in out.dropped] == [
        ("（第58届金鸡奖最佳影片）", CAUSE_NAME),
        ("金鸡奖（第58届）", CAUSE_NAME),
        ("第58届金鸡奖最佳影片（李安）", CAUSE_DUPLICATE),
    ]


@pytest.mark.parametrize("content", ["不是 JSON", "[1, 2]", '{"tags": "获奖"}'])
def test_parse_summary_structural_errors_raise(content):
    """非 JSON 对象或 tags 不是数组抛 LLMParseError。"""
    with pytest.raises(LLMParseError):
        parse_websearch_summary(content, tags_by_id=_tags_by_id(), hit_count=3)


def test_duplicate_after_uncited_row_is_kept():
    """回归（2026-12-17 ruling）：引用无效的行不占据去重名额。

    去重只在通过引用校验之后生效——第一条同名行因无引用被过滤后，
    第二条带有效引用的同名行照常产出，而不是被判「重复」。"""
    tags = _agent_tags()
    content = json.dumps({"tags": [
        {"tag_id": "g1", "tag_name": "第33届金鸡奖最佳影片", "reason": "没有引用"},
        {"tag_id": "g1", "tag_name": "第33届金鸡奖最佳影片", "reason": "资料明确记载[1]"},
    ]})
    out = parse_websearch_summary(content, tags_by_id={t.tag_id: t for t in tags}, hit_count=2)
    assert [(k.tag.tag_id, k.name) for k in out.kept] == [("g1", "第33届金鸡奖最佳影片")]
    assert [(d.tag_name, d.cause) for d in out.dropped] == [("第33届金鸡奖最佳影片", CAUSE_CITATION)]


def test_fixed_tags_dedupe_per_tag_id():
    """固定值按 tag_id 去重（2026-12-23 用户口径）：多项有据时逐项分别
    输出——不同 tag_id 各收一条；同一 tag_id 第二条判重复；引用无效的
    坏行不占名额。"""
    s1 = TagDef(tag_id="s1", dir_id="dir_source", tag_name="小说改编",
                tag_type="val_fixed", description="")
    s2 = TagDef(tag_id="s2", dir_id="dir_source", tag_name="原创剧本",
                tag_type="val_fixed", description="")
    tags_by_id = {t.tag_id: t for t in (s1, s2)}
    content = json.dumps({"tags": [
        {"tag_id": "s2", "tag_name": "原创剧本", "reason": "没有引用"},       # 坏行不占名额
        {"tag_id": "s1", "tag_name": "小说改编", "reason": "改编自同名小说[1]"},
        {"tag_id": "s2", "tag_name": "原创剧本", "reason": "资料称原创[2]"},  # 不同 tag_id 照收
        {"tag_id": "s2", "tag_name": "原创剧本", "reason": "重复出现[1]"},   # 同 tag_id 判重
    ]})
    out = parse_websearch_summary(content, tags_by_id=tags_by_id, hit_count=2)
    assert [(k.tag.tag_id, k.name) for k in out.kept] == [
        ("s1", "小说改编"), ("s2", "原创剧本")]
    assert [(d.tag_id, d.cause) for d in out.dropped] == [
        ("s2", CAUSE_CITATION), ("s2", CAUSE_DUPLICATE)]
