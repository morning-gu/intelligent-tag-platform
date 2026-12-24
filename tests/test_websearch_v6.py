"""联网搜索 v6（关键字检索 + 引用取证）的 prompt 组装、解析校验与
v6 主流程（mock 分支 + producer 分流）测试。

v6 契约（design 2026-12-17-websearch-v6 §3）：

- extract_citations：`[3]`、`[3,5]`、`[3，5]`、`【3】`等写法都算引用，
  按出现顺序去重；编号是否落在资料范围内由调用方（归纳解析）判断；
- parse_websearch_keywords：`{"keywords": [...]}` 清洗契约——去首尾空白、
  去空、casefold 去重、丢弃超 30 字的、最多 5 个；结构性问题（非 JSON
  对象、keywords 不是数组）抛 LLMParseError，缺键与 null 视为无产出；
- parse_websearch_summary：`{"tags": [{tag_id, tag_name, reason}]}` 逐条
  校验（格式 → tag_id → 类型规则 → 引用 → 去重），任一步不过按原因进
  dropped；固定值名称一律写成库内名称，泛化值写去首尾空白的实际值并
  按目录内空白归一名去重（固定值按 tag_id 去重：多项有据逐项分别产出，
  同一 tag_id 只收一条，2026-12-23 用户口径）；引用用完整 reason 提取，
  落库截 500 字；
  **通过引用校验的行才占据去重名额**——引用无效的行被过滤后，后续
  同名行仍可凭有效引用产出（2026-12-17 controller ruling）；
- build_websearch_keyword_prompt / build_websearch_summary_prompt：首行
  即 v6 伪 LLM 分流标志节，标签清单按 V6_TAG_LINE_TEMPLATE 逐行渲染
  （mock 逐字对齐解析），归纳资料沿用 v5 的 `- [n] 标题｜摘要（链接）`；
- WebSearchProducer（v6 主流程）：按 `policy.websearch_flow` 分流，v6
  逐目录「取关键字 → 检索 → 归纳 → 引用过滤」；定制关键字复用 v5 首跳
  检索词，生成关键字每目录一次模型调用、一条关键字检索一次；零网络
  客户端在关键字之前就跳过（不调模型）；每条产出标签的证据只取它
  引用的资料；被过滤标签带原因进目录审计 `dropped`。

零网络红线：mock 模型 + 注入桩 transport，真实 httpx 不出网。
"""

import json
import re

import pytest
from conftest import MOCK_EMBEDDER, MOCK_LLM

from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.capabilities.tools.search import SearchHit
from tagplatform.services.generation import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed.parse import LLMParseError
from tagplatform.services.generation.websearch.parse import (
    CAUSE_CITATION,
    CAUSE_DUPLICATE,
    CAUSE_FORMAT,
    CAUSE_NAME,
    CAUSE_TAG_ID,
    DroppedTag,
    SummaryTag,
    WebSearchSummaryOutput,
    extract_citations,
    parse_websearch_keywords,
    parse_websearch_summary,
)
from tagplatform.services.generation.websearch.prompts import (
    V6_TAG_LINE_TEMPLATE,
    WEBSEARCH_KEYWORD_MARKER,
    WEBSEARCH_KEYWORD_RETRY_HINT,
    WEBSEARCH_SUMMARY_MARKER,
    build_websearch_keyword_prompt,
    build_websearch_summary_prompt,
)
from tagplatform.services.generation.websearch.producer import (
    WebSearchProducer,
    _merge_summary_outputs,
    flow_prompt_version,
)
from tagplatform.services.tags.library import TagDef, try_load_library
from tagplatform.settings import Settings
from tests.test_generation_websearch import (
    _AWARD_DESC,
    _SOURCE_DESC,
    _bocha_transport,
    _page,
    _seed_library,
)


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


def test_parse_keywords_drops_nomination_words():
    """提名词禁令（2026-12-18）：含提名/入围/候选/nomination 的关键字清洗
    阶段确定性丢弃——提名页是获奖 FP 的主要来源。"""
    content = json.dumps({"keywords": ["金球奖 提名", "奥斯卡提名名单", "入围影片",
                                       "Awards & Nominations", "Nominated for Oscar",
                                       "金球奖", "最佳影片"]})
    assert parse_websearch_keywords(content) == ("金球奖", "最佳影片")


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


def test_parse_summary_prior_kept_blocks_duplicates_for_retry_round():
    """引用补救轮的 prior_kept：首轮已产出的行占去重名额——补救轮重复
    输出同 tag_id / 同泛化名按 CAUSE_DUPLICATE 过滤，只有新行可产出。"""
    tags = _v6_tags()  # g1=金鸡奖(val_generalized)、s1=小说改编(val_fixed)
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
    tags = _v6_tags()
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
    tags = _v6_tags()  # g1=金鸡奖(val_generalized)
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


def test_summary_prompt_enumerate_hint_optional():
    """enumerate_hint=True 时在资料节前插「逐项枚举核对」提示行（v6·定制
    二跳重问用），默认不带——提示行位于资料标题之后、编号资料行之前。"""
    hits = [SearchHit(title="获奖名单", url="https://example.test/a",
                      text="第33届中国电影金鸡奖最佳故事片", source="bocha")]
    base = build_websearch_summary_prompt(
        "示例电影", dir_name="获奖情况/荣誉", description=_AWARD_DESC,
        hits=hits, tags=_v6_tags())
    hinted = build_websearch_summary_prompt(
        "示例电影", dir_name="获奖情况/荣誉", description=_AWARD_DESC,
        hits=hits, tags=_v6_tags(), enumerate_hint=True)
    assert "逐项核对" not in base
    assert hinted.index("逐项核对") > hinted.index("## 联网检索资料")
    assert hinted.index("逐项核对") < hinted.index("- [1] ")


@pytest.mark.parametrize("content", ["不是 JSON", "[1, 2]", '{"tags": "获奖"}'])
def test_parse_summary_structural_errors_raise(content):
    """非 JSON 对象或 tags 不是数组抛 LLMParseError。"""
    with pytest.raises(LLMParseError):
        parse_websearch_summary(content, tags_by_id=_tags_by_id(), hit_count=3)


def test_duplicate_after_uncited_row_is_kept():
    """回归（2026-12-17 ruling）：引用无效的行不占据去重名额。

    去重只在通过引用校验之后生效——第一条同名行因无引用被过滤后，
    第二条带有效引用的同名行照常产出，而不是被判「重复」。"""
    tags = _v6_tags()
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


# ---- v6 主流程：mock 分支 + producer 分流 ----


def _spec(content, run_id="ws-v6", policy=None):
    return GenerationSpec(
        task_id=f"t-{run_id}", asset_id=content.asset.asset_id,
        content=content, policy=policy or GenerationPolicy(websearch_flow="v6"),
        prompt_text="", run_id=run_id, library=try_load_library())


def _produce_v6(content, transport, llm, policy=None, *, audit=None):
    """v6 正向路径：注入博查桩（有检索命中）+ 指定 LLM 替身（写法参照
    v5 测试的 `_producing`）。"""
    producer = WebSearchProducer(
        search_transport=transport,
        settings=Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web", _env_file=None))
    return producer.produce(_spec(content, policy=policy), llm,
                            MOCK_EMBEDDER, audit_out=audit)


def _generalized(tag_id: str, dir_id: str, tag_name: str, description: str) -> dict:
    """一条泛化值标签（「该目录收自由文本值」的声明行）。"""
    return {"tag_id": tag_id, "dir_id": dir_id, "tag_name": tag_name,
            "tag_type": "val_generalized", "description": description,
            "status": "active"}


def _seed_library_v6() -> None:
    """v6 测试库：dir_award 两个泛化值标签（金马奖/金球奖），
    dir_source 沿用 v5 测试的 _SOURCE_TAGS（固定值）。"""
    _seed_library(extra_tags=[
        _generalized("tag_horse", "dir_award", "金马奖",
                     "影片获得的金马奖各奖项全称（含届次、奖项名）"),
        _generalized("tag_globe", "dir_award", "金球奖",
                     "影片获得的金球奖各奖项全称（含届次、奖项名）"),
    ])


class _RecordingLLM:
    """MockLLM 去零网络能力位（触发检索）并记录 prompt；`zero_network`
    可选置位（模拟零网络客户端：producer 跳过检索、不调模型）。"""

    model = "mock-1"
    zero_network = False

    def __init__(self, zero_network: bool = False):
        self.prompts = []
        self.zero_network = zero_network

    def complete(self, messages, run_id, json_mode=True):
        self.prompts.append(messages[0]["content"])
        return MOCK_LLM.complete(messages, run_id)


class _FailDirSummaryLLM:
    """对指定目录的归纳调用抛错（按「## 目标目录」节判别），其余透传
    mock（模拟单目录 LLM 失败，per_dir 隔离）。"""

    model = "mock-1"
    zero_network = False

    def __init__(self, fail_dir_name: str):
        self._fail_dir_name = fail_dir_name

    def complete(self, messages, run_id, json_mode=True):
        text = messages[0]["content"]
        if (text.startswith(WEBSEARCH_SUMMARY_MARKER)
                and f"## 目标目录\n{self._fail_dir_name}" in text):
            raise RuntimeError("模拟：该目录归纳调用失败")
        return MOCK_LLM.complete(messages, run_id)


class _KeywordAnswerLLM:
    """对指定目录的关键字调用固定返回给定内容（两次尝试都如此），其余
    调用透传 mock（模拟关键字生成失败：非 JSON / 清洗后空清单）；
    `prompts` 记录全部收到的 prompt（验证重试与调用次数）。"""

    model = "mock-1"
    zero_network = False

    def __init__(self, fail_dir_name: str, answer: str):
        self._fail_dir_name = fail_dir_name
        self._answer = answer
        self.prompts = []

    def complete(self, messages, run_id, json_mode=True):
        self.prompts.append(messages[0]["content"])
        text = messages[0]["content"]
        if (text.startswith(WEBSEARCH_KEYWORD_MARKER)
                and f"## 目标目录\n{self._fail_dir_name}" in text):
            return LLMResponse(content=self._answer, usage={}, raw={}, ok=True)
        return MOCK_LLM.complete(messages, run_id)


class _SecondHopLLM:
    """归纳调用按「逐项核对」提示行分流：首轮答案 vs 二跳 refine 答案。

    `answers` 按「## 目标目录」节里的目录名分流（v5 `_FailDirSummaryLLM`
    同款判别）；未列出的目录与关键字调用透传 mock。"""
    model = "mock-1"
    zero_network = False

    def __init__(self, answers: dict):
        self._answers = answers
        self.prompts = []

    def complete(self, messages, run_id, json_mode=True):
        text = messages[0]["content"]
        self.prompts.append(text)
        if text.startswith(WEBSEARCH_SUMMARY_MARKER):
            for dir_name, (first, refine) in self._answers.items():
                if f"## 目标目录\n{dir_name}" in text:
                    answer = refine if "逐项核对" in text else first
                    return LLMResponse(content=answer, usage={}, raw={}, ok=True)
        return MOCK_LLM.complete(messages, run_id)


def test_flow_prompt_version_selects_by_flow():
    """v6 → websearch-v6；v5 → 沿用 v5 版本号（历史结果按版本区分口径）；
    缺省 → v7（新流程，function calling 智能体）。"""
    assert flow_prompt_version(GenerationPolicy()) == "websearch-v7"
    assert flow_prompt_version(GenerationPolicy(websearch_flow="v6")) == "websearch-v6"
    assert flow_prompt_version(GenerationPolicy(websearch_flow="v5")) == "websearch-v5"


def test_v6_custom_queries_equal_v5_first_hop(content_fixture):
    _seed_library_v6()
    transport = _bocha_transport([_page("示例电影", "《示例电影》获第58届模拟金马奖最佳影片。")])
    audit, llm = {}, _RecordingLLM()
    out = _produce_v6(content_fixture, transport, llm, audit=audit)
    assert [q for d in audit["directories"] for q in d["queries"]] == [
        "《示例电影》获奖情况/荣誉",
        "《示例电影》素材来源"]
    assert audit["flow"] == "v6" and audit["prompt_version"] == "websearch-v6"
    assert all(t.tag_type in ("val_fixed", "val_generalized") for t in out)
    assert all(t.origin == "catalog" for t in out)
    generalized = [t for t in out if t.tag_type == "val_generalized"]
    assert all(t.tag_id in ("tag_horse", "tag_globe") and t.tag_name != t.tag_id for t in generalized)


def test_v6_custom_second_hop_refines_with_new_evidence(content_fixture):
    """v6·定制二跳：首轮产出含届次实际值 → 二跳检索有新证据（不同 url）
    → 合并证据带「逐项核对」提示重问归纳，refine 产出替换首轮。"""
    _seed_library_v6()

    def routing_transport(url, headers, body):
        query = json.loads(body)["query"]
        if "获奖名单" in query:  # 二跳检索词尾缀
            return 200, json.dumps({"code": 200, "data": {"webPages": {
                "value": [_page("示例电影", "第58届完整获奖名单：最佳导演、最佳男主角。",
                                url="https://e.test/list")]}}})
        return 200, json.dumps({"code": 200, "data": {"webPages": {
            "value": [_page("示例电影", "《示例电影》获第58届模拟金马奖最佳影片。",
                            url="https://e.test/main")]}}})

    calls = []

    def transport(url, headers, body):
        calls.append(json.loads(body)["query"])
        return routing_transport(url, headers, body)

    audit = {}
    llm = _SecondHopLLM({"获奖情况/荣誉": (
        json.dumps({"tags": [{"tag_id": "tag_horse",
                              "tag_name": "第58届模拟金马奖最佳影片",
                              "reason": "首轮依据[1]"}]}),
        json.dumps({"tags": [
            {"tag_id": "tag_horse", "tag_name": "第58届模拟金马奖最佳影片",
             "reason": "依据[1]"},
            {"tag_id": "tag_globe", "tag_name": "第58届模拟金球奖最佳导演",
             "reason": "名单页依据[2]"}]}))})
    out = _produce_v6(content_fixture, transport, llm, audit=audit)

    award = audit["directories"][0]
    hop = award["second_hop"]
    assert hop["query_count"] == 1  # 首轮 1 条实际值 → 1 条二跳检索词
    assert hop["hit_count"] == 1    # 二跳 url 不同于首跳 → 新证据
    assert hop["refined"] is True
    assert hop["hits"][0]["url"] == "https://e.test/list"
    assert award["hit_count"] == 2  # 合并证据 = 首跳 + 二跳（去重）
    refine_prompt = next(p for p in llm.prompts if "逐项核对" in p)
    assert "https://e.test/main" in refine_prompt
    assert "https://e.test/list" in refine_prompt
    # refine 产出替换首轮：金球奖行（首轮没有）进产出，证据只引名单页
    globe = next(t for t in out if t.tag_id == "tag_globe")
    assert [e.url for e in globe.evidence] == ["https://e.test/list"]
    # 二跳检索词形如《片名》+实际值+获奖名单
    assert hop["queries"] == ["《示例电影》第58届模拟金马奖最佳影片 获奖名单"]


def test_v6_custom_second_hop_merges_first_round_survivors(content_fixture):
    """二跳合并语义（union）：refine 漏掉首轮已产出项时不回退，新项照常
    并入——替换语义曾实测丢 9 条已命中项（844c 对照）。"""
    _seed_library_v6()

    def routing_transport(url, headers, body):
        query = json.loads(body)["query"]
        if "获奖名单" in query:
            return 200, json.dumps({"code": 200, "data": {"webPages": {
                "value": [_page("示例电影", "第58届完整获奖名单：最佳导演。",
                                url="https://e.test/list")]}}})
        return 200, json.dumps({"code": 200, "data": {"webPages": {
            "value": [_page("示例电影", "《示例电影》获第58届模拟金马奖最佳影片。",
                            url="https://e.test/main")]}}})

    audit = {}
    llm = _SecondHopLLM({"获奖情况/荣誉": (
        json.dumps({"tags": [{"tag_id": "tag_horse",
                              "tag_name": "第58届模拟金马奖最佳影片",
                              "reason": "首轮依据[1]"}]}),
        # refine 只产出金球奖（漏掉首轮的金马奖），合并后两者都在
        json.dumps({"tags": [{"tag_id": "tag_globe",
                              "tag_name": "第58届模拟金球奖最佳导演",
                              "reason": "名单页依据[2]"}]}))})
    out = _produce_v6(content_fixture,
                      lambda u, h, b: routing_transport(u, h, b), llm, audit=audit)
    hop = audit["directories"][0]["second_hop"]
    assert hop["refined"] is True
    assert (hop["first_kept"], hop["refined_kept"], hop["union_kept"]) == (1, 1, 2)
    names = {t.tag_id: [e.url for e in t.evidence] for t in out
             if t.tag_id in ("tag_horse", "tag_globe")}
    assert names == {"tag_horse": ["https://e.test/main"],
                     "tag_globe": ["https://e.test/list"]}


def test_merge_summary_outputs_union_dedup():
    """合并去重键与 parse 同款：固定值按 tag_id、泛化值按空白归一名
    （casefold）；dropped 取并集。"""
    fixed = TagDef(tag_id="s1", dir_id="dir_source", tag_name="小说改编",
                   tag_type="val_fixed", description="")
    g1 = TagDef(tag_id="g1", dir_id="dir_award", tag_name="金鸡奖",
                tag_type="val_generalized", description="")
    g2 = TagDef(tag_id="g2", dir_id="dir_award", tag_name="金球奖",
                tag_type="val_generalized", description="")
    first = WebSearchSummaryOutput(
        kept=(SummaryTag(tag=fixed, name="小说改编", reason="a[1]", refs=(1,)),
              SummaryTag(tag=g1, name="第33届金鸡奖最佳影片", reason="a[1]", refs=(1,))),
        dropped=(DroppedTag(tag_id="g2", tag_name="占位", cause=CAUSE_CITATION),))
    refined = WebSearchSummaryOutput(
        kept=(SummaryTag(tag=fixed, name="小说改编", reason="b[2]", refs=(2,)),
              SummaryTag(tag=g1, name=" 第33届金鸡奖最佳影片 ", reason="b[2]", refs=(2,)),
              SummaryTag(tag=g2, name="第58届金球奖最佳导演", reason="b[2]", refs=(2,))),
        dropped=(DroppedTag(tag_id="g1", tag_name="金鸡奖", cause=CAUSE_NAME),))
    merged = _merge_summary_outputs(first, refined)
    assert [(t.tag.tag_id, t.name) for t in merged.kept] == [
        ("s1", "小说改编"),
        ("g1", "第33届金鸡奖最佳影片"),
        ("g2", "第58届金球奖最佳导演")]
    assert len(merged.dropped) == 2


def test_merge_summary_outputs_fixed_dedup_is_per_tag_id():
    """合并的固定值去重按 tag_id（与 parse 口径一致）：refined 里另一枚
    固定值标签补收，同一 tag_id 的重复不收。"""
    s1 = TagDef(tag_id="s1", dir_id="dir_source", tag_name="小说改编",
                tag_type="val_fixed", description="")
    s2 = TagDef(tag_id="s2", dir_id="dir_source", tag_name="原创剧本",
                tag_type="val_fixed", description="")
    first = WebSearchSummaryOutput(kept=(
        SummaryTag(tag=s1, name="小说改编", reason="a[1]", refs=(1,)),))
    refined = WebSearchSummaryOutput(kept=(
        SummaryTag(tag=s2, name="原创剧本", reason="b[2]", refs=(2,)),
        SummaryTag(tag=s1, name="小说改编", reason="b[1]", refs=(1,))))
    merged = _merge_summary_outputs(first, refined)
    assert [t.tag.tag_id for t in merged.kept] == ["s1", "s2"]


def test_v6_custom_second_hop_skips_without_new_evidence(content_fixture):
    """v6·定制二跳降级：二跳返回同 url（无新证据）→ 不重问，沿用首轮；
    素材目录产出（固定值名）不含届次数字 → 无二跳。"""
    _seed_library_v6()
    audit, llm = {}, _RecordingLLM()
    out = _produce_v6(
        content_fixture,
        _bocha_transport([_page("示例电影",
                                "《示例电影》获第58届模拟金马奖最佳影片。")]),
        llm, audit=audit)
    hop = audit["directories"][0]["second_hop"]
    assert hop["refined"] is False and hop["hit_count"] == 1
    assert "second_hop" not in audit["directories"][1]
    assert len(llm.prompts) == 2  # 两目录各 1 次归纳，无 refine 重问
    assert out


def test_v6_generated_mode_has_no_second_hop(content_fixture):
    """生成模式不二跳：查询本身已按奖项定向，归纳产出含届次也不触发。"""
    _seed_library_v6()
    audit, llm = {}, _RecordingLLM()
    _produce_v6(content_fixture,
                _bocha_transport([_page("示例电影", "《示例电影》获奖记录。")]),
                llm, GenerationPolicy(websearch_flow="v6", websearch_keyword_source="generated"),
                audit=audit)
    assert all("second_hop" not in d for d in audit["directories"])


def test_v6_generated_uses_llm_keywords_one_search_each(content_fixture):
    _seed_library_v6()
    transport = _bocha_transport([_page("示例电影", "《示例电影》获奖记录。")])
    audit, llm = {}, _RecordingLLM()
    _produce_v6(content_fixture, transport, llm,
                GenerationPolicy(websearch_flow="v6", websearch_keyword_source="generated"), audit=audit)
    award = audit["directories"][0]
    assert award["keyword_source"] == "generated" and len(award["keywords"]) == 2
    assert award["queries"] == [f"《示例电影》{k}" for k in award["keywords"]]
    assert sum("## 联网搜索关键字生成" in p for p in llm.prompts) == 2  # 每目录一次
    # 聚合检索工具每次检索会同时向博查和维基百科发请求，这里只数博查的
    bocha_calls = [c for c in transport.calls if "bocha" in c["url"]]
    assert len(bocha_calls) == 4  # 两个目录各两条检索词


def test_v6_both_mode_ai_search_runs_before_web(content_fixture):
    """v6 双发：AI 腿在 web 腿之前发起，提示词带目录名+描述，ai_queries 留痕。"""
    _seed_library_v6()
    ai_pages = [{"name": "AI 命中", "url": "https://example.test/ai",
                 "summary": "《示例电影》获奖资料（AI 归纳）"}]
    transport = _bocha_transport(
        [_page("示例电影", "《示例电影》获奖记录。")], ai_pages=ai_pages)
    audit, llm = {}, _RecordingLLM()
    producer = WebSearchProducer(
        search_transport=transport,
        settings=Settings(bocha_search_api_key="bocha-key",
                          bocha_search_mode="both", _env_file=None))
    producer.produce(_spec(content_fixture), llm, MOCK_EMBEDDER, audit_out=audit)

    award = audit["directories"][0]
    assert award["ai_queries"] == [
        f"《示例电影》获奖情况/荣誉 {_AWARD_DESC}"]
    source = audit["directories"][1]
    assert source["ai_queries"] == [
        f"《示例电影》素材来源 {_SOURCE_DESC}"]
    # AI 请求先于 web 请求发出（首目录调用序列：ai → web 首跳）
    award_calls = [c for c in transport.calls if c.get("ai")]
    assert len(award_calls) == 2  # 每目录一条 AI 查询
    assert transport.calls[0]["ai"] is True
    # AI 命中在合并结果最前（归纳 prompt 的资料行第一条 = AI 命中）
    award_prompt = next(p for p in llm.prompts if "获奖情况/荣誉" in p
                        and "## 联网搜索关键字生成" not in p)
    assert "https://example.test/ai" in award_prompt


def test_v6_each_tag_evidence_is_only_its_cited_hits(content_fixture):
    _seed_library_v6()
    pages = [_page("示例电影", "获奖资料", "https://example.test/a"),
             _page("示例电影", "来源资料", "https://example.test/b")]
    out = _produce_v6(content_fixture, _bocha_transport(pages), _RecordingLLM(), audit={})
    assert out
    for tag in out:
        urls = [e.url for e in tag.evidence]
        cited = {int(n) for n in re.findall(r"\[(\d+)\]", tag.generation_reason)}
        assert urls == [pages[i - 1]["url"] for i in sorted(cited)]


def test_v6_zero_hits_makes_no_llm_calls(content_fixture):
    _seed_library_v6()
    llm = _RecordingLLM(zero_network=True)
    audit = {}
    out = _produce_v6(content_fixture, _bocha_transport([]), llm,
                      GenerationPolicy(websearch_flow="v6", websearch_keyword_source="generated"), audit=audit)
    assert out == [] and llm.prompts == []
    assert all(d["skipped_reason"] == "零网络客户端跳过检索" for d in audit["directories"])


def test_v6_dropped_tags_recorded_in_audit(content_fixture):
    """归纳产出无引用标签 → 产出为空，目录审计 dropped 记标签与原因。"""
    _seed_library_v6()
    transport = _bocha_transport([_page("示例电影", "《示例电影》获第58届模拟金马奖最佳影片。")])

    class _UncitedSummaryLLM:
        """归纳调用固定返回一条无引用标签，其余调用透传 mock。"""

        model = "mock-1"
        zero_network = False

        def complete(self, messages, run_id, json_mode=True):
            if messages[0]["content"].startswith(WEBSEARCH_SUMMARY_MARKER):
                content = json.dumps({"tags": [{
                    "tag_id": "tag_horse", "tag_name": "第58届金马奖最佳影片",
                    "reason": "资料在手但忘了写引用"}]}, ensure_ascii=False)
                return LLMResponse(content=content, usage={}, raw={}, ok=True)
            return MOCK_LLM.complete(messages, run_id)

    audit: dict = {}
    out = _produce_v6(content_fixture, transport, _UncitedSummaryLLM(), audit=audit)
    assert out == []
    award = audit["directories"][0]
    assert award["tags_raw_count"] == 1
    assert [(d["tag_id"], d["cause"]) for d in award["dropped"]] == [
        ("tag_horse", CAUSE_CITATION)]
    assert audit["skipped_reason"].startswith("所有目录均未产出")


def test_v6_dir_without_tags_skipped(content_fixture):
    """目录无标签：v6 直接跳过（不检索、不调模型）。"""
    _seed_library(award=True, source=False)  # 只有 dir_award（online）且无标签
    transport = _bocha_transport([])
    llm = _RecordingLLM()
    audit: dict = {}
    out = _produce_v6(content_fixture, transport, llm, audit=audit)
    assert out == []
    assert audit["directories"][0]["skipped_reason"] == "目录下没有标签"
    assert transport.calls == [] and llm.prompts == []


def test_v6_policy_dir_ids_limits_targets(content_fixture):
    """policy.dir_ids 限定目录范围：只处理范围内的 dir_online 目录。"""
    _seed_library_v6()
    transport = _bocha_transport([_page("示例电影", "《示例电影》翻拍自既有剧本。")])
    audit, llm = {}, _RecordingLLM()
    out = _produce_v6(content_fixture, transport, llm,
                      GenerationPolicy(dir_ids=["dir_content"]), audit=audit)
    assert [d["dir_id"] for d in audit["directories"]] == ["dir_source"]
    assert audit["target_dir_count"] == 1
    assert out and all(t.dir_id == "dir_source" for t in out)


def test_v6_single_dir_llm_failure_only_skips_that_dir(content_fixture):
    """单目录归纳调用失败只跳该目录（dir_error 留痕），其余目录照常。"""
    _seed_library_v6()
    transport = _bocha_transport([_page("示例电影", "《示例电影》获第58届模拟金马奖最佳影片。")])
    audit, llm = {}, _FailDirSummaryLLM("获奖情况/荣誉")
    out = _produce_v6(content_fixture, transport, llm, audit=audit)
    assert audit["directories"][0]["dir_error"]
    assert audit["directories"][1]["dir_error"] == ""
    assert out and all(t.dir_id == "dir_source" for t in out)


def _keyword_failure_case(content_fixture, answer):
    """生成模式关键字失败共用骨架：返回 (audit, llm, out, bocha_calls)。"""
    _seed_library_v6()
    transport = _bocha_transport([_page("示例电影", "《示例电影》获奖记录。")])
    audit, llm = {}, _KeywordAnswerLLM("获奖情况/荣誉", answer)
    out = _produce_v6(content_fixture, transport, llm,
                      GenerationPolicy(websearch_flow="v6", websearch_keyword_source="generated"),
                      audit=audit)
    bocha = [c for c in transport.calls if "bocha" in c["url"]]
    return audit, llm, out, bocha


def test_v6_generated_empty_keywords_retry_then_skip(content_fixture):
    """回归（ruling R5）：生成模式清洗后空关键字清单按生成失败处理——
    带纠正提示重试一次，仍空则该目录零产出、不发检索请求，
    **不回落**定制（site: 前缀）检索词；另一目录不受影响。"""
    audit, llm, out, bocha = _keyword_failure_case(
        content_fixture, json.dumps({"keywords": []}))
    award = audit["directories"][0]
    assert award["skipped_reason"] == "关键字生成失败"
    keyword_prompts = [p for p in llm.prompts if p.startswith(WEBSEARCH_KEYWORD_MARKER)
                       and "获奖情况/荣誉" in p]
    assert len(keyword_prompts) == 2  # 首次 + 带纠正提示的重试
    assert award["queries"] == [] and award["hit_count"] == 0
    assert all("获奖情况/荣誉" not in c["body"]["query"] for c in bocha)
    # 另一目录不受影响：照常生成关键字、检索、产出
    source = audit["directories"][1]
    assert source["skipped_reason"] == "" and source["keyword_source"] == "generated"
    assert source["keywords"] == ["素材来源记录", "素材来源名单"]
    assert out and all(t.dir_id == "dir_source" for t in out)


def test_v6_generated_keyword_parse_failure_skips_dir(content_fixture):
    """关键字输出两次都解析不出（非 JSON）→ 目录记「关键字生成失败」
    跳过、不发检索请求；重试带纠正提示；其余目录照常产出。"""
    audit, llm, out, bocha = _keyword_failure_case(content_fixture, "抱歉，我不会输出 JSON")
    award = audit["directories"][0]
    assert award["skipped_reason"] == "关键字生成失败"
    keyword_prompts = [p for p in llm.prompts if p.startswith(WEBSEARCH_KEYWORD_MARKER)
                       and "获奖情况/荣誉" in p]
    assert len(keyword_prompts) == 2  # 首次 + 重试
    assert keyword_prompts[1].endswith(WEBSEARCH_KEYWORD_RETRY_HINT)  # 重试带纠正提示
    assert award["queries"] == []
    assert all("获奖情况/荣誉" not in c["body"]["query"] for c in bocha)
    # 另一目录不受影响：归纳调用走 mock，照常产出
    source = audit["directories"][1]
    assert source["skipped_reason"] == ""
    assert out and all(t.dir_id == "dir_source" for t in out)
