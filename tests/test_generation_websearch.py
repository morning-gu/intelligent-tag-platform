"""模式 C 联网搜索标签生成测试：落点解析、输出解析、prompt 组装与
WebSearchProducer。

覆盖契约：
- resolve_targets：奖项落「属性类标签/获奖情况/荣誉」、素材来源落「内容类
  标签/素材来源」，按目录名现查并锚定父级名称确认分支；父级对不上的同名
  目录**唯一**时降级采用（告警），多份同名一律判无（宁可少产不产错位置）；
  目录缺失/词表为空 → 该侧 None/空，`WebSearchTargets.empty` 即"两侧都没
  落点、本轮必然零产出"；已废弃标签不进来源词表；
- parse_websearch_output：结构性问题（非 JSON / 顶层非对象 / 某类键不是
  数组）抛 LLMParseError，awards 先于 sources 校验；单条畸形降级丢弃并
  计入 dropped（非对象、名称超长/占位/无年份届次、重名、tag_id 不在候选
  词表、重复 tag_id）——一条坏数据不毁整轮，这与 closed/parse 对畸形证据
  条目的口径一致；缺键与 null 视为该类无产出；单元素数组拆包、代码围栏
  剥离；名称去重按空白归一 + casefold 判等（落库用原串）；
- build_websearch_prompt：首段即 WEBSEARCH_MARKER（伪 LLM 分流标志），
  片名独占一行 `《片名》`，素材来源候选按 SOURCE_LINE_TEMPLATE 逐行渲染，
  无候选/无检索资料时给出显式占位说明（不是静默空段）；
- WebSearchProducer：奖项 → `origin="generated"` 落奖项目录（目录 scope
  决定 target_type，content → 挂 asset_id）；素材来源 → `origin="catalog"`
  带 tag_id 落来源目录；落点缺失的一侧零产出、库不可用/片名为空 → 空列表
  （生成不出来不算失败）；**证据口径：无搜索 API 命中即零产出**——零网络
  客户端跳过检索、检索失败、零结果一律告警 + 空列表，不采用 LLM 凭片名
  作答的结果（任务照常 succeeded）；有命中时检索资料进 prompt 并生成
  `web:{序号}` 证据卡（带来源链接，置信度取上档 1），两条检索词按 url
  跨词去重；policy.allow_new_tags=False 只留素材来源、max_tags>0 截断
  奖项（0 视为不限，前端隐藏该字段时传 0 不应变零产出）。

零网络红线：全程用 MockLLM（`zero_network = True`，命中"零网络 → 零产出"
分支）或注入桩 transport（`_bocha_transport` + `_RecordingLLM` 去零网络
能力位 + 带 bocha key 的 Settings），真实 httpx 不出网。MockLLM 按片名
哈希确定性产出，正向路径用例（注入检索命中）据此钉死期望值（片名
`示例电影` = 2 条奖项 + 1 条库内素材来源；片名 `流浪地球` = 1 条奖项 +
0 条来源）。
"""

import json

import pytest
from conftest import MOCK_EMBEDDER, MOCK_LLM

from tagplatform.capabilities.tools.search import SearchHit
from tagplatform.services.generation import Evidence, GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed.parse import LLMParseError
from tagplatform.services.generation.websearch.parse import (
    MAX_NAME_CHARS,
    normalize_name,
    parse_websearch_output,
)
from tagplatform.services.generation.websearch.producer import WebSearchProducer
from tagplatform.services.generation.websearch.prompts import (
    SOURCE_LINE_TEMPLATE,
    WEBSEARCH_MARKER,
    build_websearch_prompt,
)
from tagplatform.services.generation.websearch.targets import resolve_targets
from tagplatform.services.tags.library import TagDef, try_load_library
from tagplatform.settings import Settings
from tests.library_fixture import library_root, write_library

_UNSET = object()


# ---- 测试库构造（两落点 + 素材来源词表） ----

def _dir(dir_id, dir_name, *, parent_id=None, dir_type="dir_asset",
         scope="content", description="") -> dict:
    return {"dir_id": dir_id, "parent_id": parent_id, "level": 1,
            "dir_name": dir_name, "dir_type": dir_type,
            "applicable_scope": scope, "description": description,
            "aliases": []}


def _tag(tag_id, dir_id, tag_name, description="说明",
         status="active") -> dict:
    return {"tag_id": tag_id, "dir_id": dir_id, "tag_name": tag_name,
            "tag_type": "val_fixed", "description": description,
            "status": status}


#: 素材来源词表（tag_id 参与 MockLLM 的来源哈希，改动会改变期望值）
_SOURCE_TAGS = [
    _tag("tag_orig", "dir_source", "原创剧本", "原创故事，非改编"),
    _tag("tag_novel", "dir_source", "小说改编", "改编自既有小说"),
    _tag("tag_adapt", "dir_source", "IP改编", "改编自已有人气 IP"),
    _tag("tag_script", "dir_source", "剧本翻拍", "翻拍自既有剧本"),
]


def _seed_library(*, award: bool = True, source: bool = True,
                  source_tags: list[dict] | None = None,
                  extra_dirs: list[dict] | None = None,
                  extra_tags: list[dict] | None = None) -> None:
    """写一套带两个联网搜索落点的库（可裁掉任一侧）。"""
    dirs: list[dict] = []
    tags: list[dict] = []
    if award:
        dirs.append(_dir("dir_attr", "属性类标签"))
        dirs.append(_dir("dir_award", "获奖情况/荣誉", parent_id="dir_attr"))
        tags.append(_tag("tag_award_generic", "dir_award", "获奖情况/荣誉",
                         "奖项/荣誉全称"))
    if source:
        dirs.append(_dir("dir_content", "内容类标签", dir_type="dir_static"))
        dirs.append(_dir("dir_source", "素材来源", parent_id="dir_content"))
        tags.extend(source_tags if source_tags is not None else _SOURCE_TAGS)
    write_library(library_root(), dirs=dirs + list(extra_dirs or []),
                  tags=tags + list(extra_tags or []))


# ---- resolve_targets：两落点按名称 + 父级锚定 ----

def test_resolve_targets_finds_both_sides():
    _seed_library()
    targets = resolve_targets(try_load_library())
    assert targets.award_dir_id == "dir_award"
    assert [t.tag_id for t in targets.award_tags] == ["tag_award_generic"]
    assert targets.source_dir_id == "dir_source"
    assert {t.tag_id for t in targets.source_tags} == {
        "tag_orig", "tag_novel", "tag_adapt", "tag_script"}
    assert not targets.empty


def test_resolve_targets_missing_award_dir_keeps_source_side():
    """奖项目录不存在 → 该侧为 None/空，另一侧照常（缺失不等于整轮失败）。"""
    _seed_library(award=False)
    targets = resolve_targets(try_load_library())
    assert targets.award_dir_id is None
    assert targets.award_tags == ()
    assert targets.source_dir_id == "dir_source"
    assert not targets.empty


def test_resolve_targets_empty_when_no_target_dirs():
    """两侧都没有落点 → empty（调用方据此整轮零产出）。"""
    write_library(library_root(), dirs=[], tags=[])
    targets = resolve_targets(try_load_library())
    assert targets.award_dir_id is None and targets.source_dir_id is None
    assert targets.award_tags == () and targets.source_tags == ()
    assert targets.empty


def test_resolve_targets_skips_deprecated_source_tags():
    """已废弃标签不进来源词表（模型不能选到停用词）。"""
    _seed_library(source_tags=[
        _tag("tag_orig", "dir_source", "原创剧本"),
        _tag("tag_sold", "dir_source", "已停用来源", "停用", "deprecated"),
    ])
    targets = resolve_targets(try_load_library())
    assert [t.tag_id for t in targets.source_tags] == ["tag_orig"]


def test_resolve_targets_accepts_single_unanchored_same_name_dir():
    """同名目录只有一个、父级名称对不上 → 降级采用（告警而非放弃）。"""
    write_library(library_root(), dirs=[
        _dir("dir_other", "补充类标签"),
        _dir("dir_award", "获奖情况/荣誉", parent_id="dir_other"),
    ], tags=[])
    targets = resolve_targets(try_load_library())
    assert targets.award_dir_id == "dir_award"
    assert targets.source_dir_id is None
    assert not targets.empty


def test_resolve_targets_rejects_ambiguous_same_name_dirs():
    """同名目录多份且父级都不是目标父级 → 判无（不猜分支、不产错位置）。"""
    write_library(library_root(), dirs=[
        _dir("dir_a", "甲类标签"),
        _dir("dir_b", "乙类标签"),
        _dir("dir_award_a", "获奖情况/荣誉", parent_id="dir_a"),
        _dir("dir_award_b", "获奖情况/荣誉", parent_id="dir_b"),
    ], tags=[])
    targets = resolve_targets(try_load_library())
    assert targets.award_dir_id is None
    assert targets.empty


# ---- parse_websearch_output：两类候选的校验与降级 ----

_VOCAB = {
    "tag_a": TagDef(tag_id="tag_a", dir_id="dir_source", tag_name="原创剧本"),
    "tag_b": TagDef(tag_id="tag_b", dir_id="dir_source", tag_name="小说改编"),
}


def _payload(awards=(), sources=()) -> str:
    return json.dumps({"awards": list(awards), "sources": list(sources)},
                      ensure_ascii=False)


def test_parse_accepts_full_contract():
    content = _payload(
        awards=[{"name": "第33届中国电影金鸡奖最佳故事片奖", "reason": "金鸡奖"},
                {"name": "第72届戛纳电影节金棕榈奖"}],
        sources=[{"tag_id": "tag_a", "reason": "原创"}])
    out = parse_websearch_output(content, source_by_id=_VOCAB)
    assert [a.name for a in out.awards] == ["第33届中国电影金鸡奖最佳故事片奖",
                                            "第72届戛纳电影节金棕榈奖"]
    assert [a.reason for a in out.awards] == ["金鸡奖", ""]
    assert [s.tag.tag_id for s in out.sources] == ["tag_a"]
    assert out.sources[0].reason == "原创"
    assert out.dropped == 0
    assert not out.empty


def test_parse_drops_invalid_award_rows():
    """非对象 / 空名 / 无年份届次 / 占位行 / 超长 / 重名 逐条丢弃并计数。"""
    long_name = "第1届" + "超长" * 120
    assert len(long_name) > MAX_NAME_CHARS
    content = _payload(awards=[
        "第1届文字奖项",
        {"name": ""},
        {"name": "最佳影片奖"},
        {"name": "示例奖项2024"},
        {"name": long_name},
        {"name": "第33届中国电影金鸡奖最佳故事片奖"},
        {"name": "第33届中国电影金鸡奖最佳故事片奖"},
        {"name": "第33届 中国电影金鸡奖  最佳故事片奖"},
    ])
    out = parse_websearch_output(content, source_by_id=_VOCAB)
    assert [a.name for a in out.awards] == [
        "第33届中国电影金鸡奖最佳故事片奖",
        "第33届 中国电影金鸡奖 最佳故事片奖"]
    assert out.dropped == 6


def test_parse_drops_source_rows_outside_vocabulary():
    """非对象 / 词表外 tag_id / 空 id / 重复 tag_id 逐条丢弃并计数。"""
    content = _payload(sources=[
        "tag_a",
        {"tag_id": "tag_zzz"},
        {"tag_id": ""},
        {"tag_id": "tag_a", "reason": "原创"},
        {"tag_id": "tag_a"},
    ])
    out = parse_websearch_output(content, source_by_id=_VOCAB)
    assert [s.tag.tag_id for s in out.sources] == ["tag_a"]
    assert out.dropped == 4
    assert out.awards == ()


def test_parse_missing_or_null_keys_mean_no_output():
    """缺键与 null 都表示该类无产出，不是结构错误。"""
    for content in ("{}", '{"awards": null, "sources": null}'):
        out = parse_websearch_output(content, source_by_id=_VOCAB)
        assert out.awards == () and out.sources == ()
        assert out.dropped == 0
        assert out.empty


def test_parse_unwraps_single_element_list_and_code_fence():
    """模型把对象塞进单元素数组、或包了 Markdown 围栏时照样能解析。"""
    body = _payload(awards=[{"name": "第92届奥斯卡金像奖最佳影片"}])
    for content in (f"[{body}]", f"```json\n{body}\n```"):
        out = parse_websearch_output(content, source_by_id=_VOCAB)
        assert [a.name for a in out.awards] == ["第92届奥斯卡金像奖最佳影片"]


@pytest.mark.parametrize("content, needle", [
    ("不是 JSON", "不是合法 JSON"),
    ("[1, 2]", "不是 JSON 对象"),
    ('"text"', "不是 JSON 对象"),
    ('{"awards": "x"}', "awards 不是 JSON 数组"),
    ('{"awards": [], "sources": {}}', "sources 不是 JSON 数组"),
])
def test_parse_structural_errors_raise(content, needle):
    """结构性问题抛 LLMParseError（由 producer 走带纠正提示的重试）。"""
    with pytest.raises(LLMParseError) as exc:
        parse_websearch_output(content, source_by_id=_VOCAB)
    assert needle in str(exc.value)


def test_parse_checks_awards_before_sources():
    """两类都不是数组时先报 awards（错误定位稳定，不随字典序漂移）。"""
    with pytest.raises(LLMParseError) as exc:
        parse_websearch_output('{"awards": 1, "sources": 2}', source_by_id=_VOCAB)
    assert "awards" in str(exc.value)


def test_normalize_name_compresses_whitespace():
    """去重比较用归一形式（落库仍是原串）。"""
    assert normalize_name("  第33届 中国电影金鸡奖\n最佳故事片奖 ") == \
        "第33届 中国电影金鸡奖 最佳故事片奖"


# ---- build_websearch_prompt：分标志 / 片名 / 候选词表 ----

def test_prompt_marks_mode_and_places_title_alone():
    prompt = build_websearch_prompt("示例电影")
    assert prompt.startswith(WEBSEARCH_MARKER)
    # 片名行独占（mock 用 ^《(.+?)》$ 抓片名，规则示例里的书名号行首不是《）
    assert "\n《示例电影》\n" in prompt


def test_prompt_states_placeholders_when_nothing_available():
    """无检索资料/无素材来源候选时给显式说明，不留空段落。"""
    prompt = build_websearch_prompt("示例电影")
    assert "（本轮无检索资料" in prompt
    assert "（库内没有可用的素材来源候选" in prompt
    assert "## 已收录奖项" not in prompt


def test_prompt_renders_hits_awards_and_source_lines():
    tags = (TagDef(tag_id="tag_a", dir_id="dir_source", tag_name="原创剧本"),
            TagDef(tag_id="tag_b", dir_id="dir_source", tag_name="小说改编"))
    prompt = build_websearch_prompt(
        "夺冠",
        hits=(SearchHit(title="《夺冠》获奖", url="https://example.test/x",
                        text="金鸡奖最佳故事片奖", source="bocha"),),
        award_names=("第33届中国电影金鸡奖最佳故事片奖",),
        source_tags=tags)
    assert "- [1] 《夺冠》获奖｜金鸡奖最佳故事片奖（https://example.test/x）" in prompt
    assert "## 已收录奖项（同名直接复用，勿重复造词）" in prompt
    assert "- 已收录奖项：第33届中国电影金鸡奖最佳故事片奖" in prompt
    for tag in tags:
        assert SOURCE_LINE_TEMPLATE.format(tag_id=tag.tag_id,
                                           tag_name=tag.tag_name) in prompt


# ---- WebSearchProducer ----

def _spec(content, run_id="ws1", policy=None, library=_UNSET):
    return GenerationSpec(
        task_id=f"t-{run_id}", asset_id=content.asset.asset_id,
        content=content, policy=policy or GenerationPolicy(), prompt_text="",
        run_id=run_id,
        library=try_load_library() if library is _UNSET else library)


def _produce(content, **kwargs):
    """默认零产出口径：MOCK_LLM 零网络 → 无检索命中 → 空列表。"""
    return WebSearchProducer().produce(
        _spec(content, **kwargs), MOCK_LLM, MOCK_EMBEDDER)


def _producing(content, pages, **kwargs):
    """正向路径：注入博查桩（有检索命中）+ 去零网络 LLM + bocha key。"""
    producer = WebSearchProducer(
        search_transport=_bocha_transport(pages),
        settings=Settings(bocha_search_api_key="bocha-key"))
    return producer.produce(_spec(content, **kwargs),
                            _RecordingLLM(), MOCK_EMBEDDER)


def _award_page(title: str, text: str, url: str = "https://example.test/award",
                name: str | None = None) -> dict:
    """正向路径用检索页：文本进证据卡描述，url 随行。"""
    return {"name": name or f"《{title}》获奖记录", "url": url, "summary": text}


def test_producer_lands_awards_and_sources_on_their_dirs(content_fixture):
    """片名 `示例电影` → 2 条奖项新词 + 1 条库内素材来源（注入检索命中）。"""
    _seed_library()
    out = _producing(content_fixture, [_award_page(
        "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")])
    awards = [t for t in out if t.origin == "generated"]
    sources = [t for t in out if t.origin == "catalog"]

    assert [t.tag_name for t in awards] == [
        "第58届模拟国际电影节最佳影片奖",
        "2020年度模拟优秀网络视听作品推选活动优秀作品"]
    assert {t.dir_id for t in awards} == {"dir_award"}
    assert {t.target_type for t in awards} == {"content"}
    assert {t.target_id for t in awards} == {"movie_001"}
    assert all(t.tag_id is None for t in awards)
    assert all(t.relevance_score is None for t in awards)
    assert awards[0].candidate_description == "模拟检索资料：获奖记录"
    assert awards[1].candidate_description == "模拟检索资料：荣誉记录"

    assert [t.tag_id for t in sources] == ["tag_script"]
    assert [t.tag_name for t in sources] == ["剧本翻拍"]
    assert sources[0].dir_id == "dir_source"
    assert sources[0].candidate_description is None
    assert sources[0].generation_reason == "模拟检索资料：来源线索"

    # 有检索命中 → 每条产出带 web 证据卡（描述 + 来源链接），置信度上档
    assert all(len(t.evidence) == 1 for t in out)
    assert all(t.evidence[0].url == "https://example.test/award" for t in out)
    assert {t.confidence for t in out} == {1.0}


def test_producer_single_award_and_no_source_for_other_title(content_fixture):
    """换片名即换哈希：`流浪地球` = 1 条奖项、0 条来源（空数组也是合法输出）。"""
    _seed_library(source_tags=[_tag("tag_orig", "dir_source", "原创剧本"),
                               _tag("tag_script", "dir_source", "剧本翻拍")])
    content = content_fixture.model_copy(update={
        "asset": content_fixture.asset.model_copy(update={"title": "流浪地球"})})
    out = _producing(content, [_award_page(
        "流浪地球", "影片《流浪地球》获第20届模拟国际电影节最佳影片奖。")])
    awards = [t for t in out if t.origin == "generated"]
    assert [t.tag_name for t in awards] == ["第20届模拟国际电影节最佳影片奖"]
    assert not [t for t in out if t.origin == "catalog"]


def test_producer_missing_award_dir_drops_awards(content_fixture):
    _seed_library(award=False)
    out = _producing(content_fixture, [_award_page(
        "示例电影", "影片《示例电影》翻拍自既有剧本。")])
    assert [t.origin for t in out] == ["catalog"]
    assert out[0].tag_id == "tag_script"


def test_producer_missing_source_dir_drops_sources(content_fixture):
    _seed_library(source=False)
    out = _producing(content_fixture, [_award_page(
        "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")])
    assert {t.origin for t in out} == {"generated"}
    assert len(out) == 2


def test_producer_without_any_target_dir_yields_nothing(content_fixture):
    """默认库（既无奖项目录也无来源目录）→ 空列表，不"另找地方放"。"""
    assert WebSearchProducer().produce(
        _spec(content_fixture), MOCK_LLM, MOCK_EMBEDDER) == []


def test_producer_without_library_yields_nothing(content_fixture):
    _seed_library()
    assert _produce(content_fixture, library=None) == []


def test_producer_blank_title_yields_nothing(content_fixture):
    _seed_library()
    blank = content_fixture.model_copy(update={
        "asset": content_fixture.asset.model_copy(update={"title": "   "})})
    assert _produce(blank) == []


def test_producer_allow_new_tags_false_keeps_catalog_hits(content_fixture):
    _seed_library()
    out = _producing(content_fixture, [_award_page(
        "示例电影", "影片《示例电影》翻拍自既有剧本。")],
        policy=GenerationPolicy(allow_new_tags=False))
    assert [t.origin for t in out] == ["catalog"]
    assert out[0].tag_id == "tag_script"


def test_producer_award_cap_decoupled_from_max_tags(content_fixture):
    """v10 奖项上限与 policy.max_tags 解耦（钉常量 30）：closed 的 K 语义
    不再外溢到联网搜索——max_tags=1 也不截断奖项（原「max_tags 截断
    奖项」用例随解耦退役）。"""
    _seed_library()
    out = _producing(content_fixture, [_award_page(
        "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")],
        policy=GenerationPolicy(max_tags=1))
    assert len([t for t in out if t.origin == "generated"]) == 2
    assert len([t for t in out if t.origin == "catalog"]) == 1


def test_producer_max_tags_zero_means_unlimited(content_fixture):
    """字段被前端隐藏时传 0 不能被当成"零产出"（v10 解耦后 0 与任何值
    同口径：奖项只受常量 30 上限约束）。"""
    _seed_library()
    out = _producing(content_fixture, [_award_page(
        "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")],
        policy=GenerationPolicy(max_tags=0))
    assert len([t for t in out if t.origin == "generated"]) == 2


# ---- 证据口径：无搜索 API 命中 → 零产出（不采用 LLM 凭片名结果） ----

def test_producer_zero_network_llm_yields_nothing(content_fixture):
    """零网络客户端跳过检索 → 无命中 → 空列表，LLM 不被调用。"""
    _seed_library()
    assert _produce(content_fixture) == []


def test_producer_search_failure_yields_nothing(content_fixture):
    """检索接口报错（博查非 200）→ 无命中 → 空列表，不凭片名生成。"""
    _seed_library()

    def failing(url, headers, body):
        return 500, json.dumps({"code": 500, "msg": "bocha down"})

    producer = WebSearchProducer(
        search_transport=failing,
        settings=Settings(bocha_search_api_key="bocha-key"))
    out = producer.produce(_spec(content_fixture),
                           _RecordingLLM(), MOCK_EMBEDDER)
    assert out == []


def test_producer_no_hits_yields_nothing(content_fixture):
    """检索成功但 0 结果 → 无命中 → 空列表。"""
    _seed_library()
    assert _producing(content_fixture, []) == []


def _bocha_transport(pages):
    """博查响应桩：原始条目字段是 name / url / summary（见 _normalize_page）。"""
    calls = []

    def transport(url, headers, body):
        calls.append({"url": url, "headers": headers, "body": json.loads(body)})
        return 200, json.dumps({"code": 200, "data": {"webPages": {"value": pages}}})

    transport.calls = calls
    return transport


class _RecordingLLM:
    """MockLLM 去零网络能力位（触发检索）并记录 prompt。"""

    model = "mock-1"
    zero_network = False

    def __init__(self):
        self.prompts = []

    def complete(self, messages, run_id):
        self.prompts.append(messages[0]["content"])
        return MOCK_LLM.complete(messages, run_id)


def test_producer_searches_and_builds_evidence_cards(content_fixture):
    """注入 transport 才出网：两条检索词、跨词按 url 去重、证据卡 web:{序号}。"""
    _seed_library()
    pages = [{"name": "《示例电影》获奖记录", "url": "https://example.test/award",
              "summary": "影片《示例电影》获第58届模拟国际电影节最佳影片奖。"}]
    transport = _bocha_transport(pages)
    llm = _RecordingLLM()
    producer = WebSearchProducer(
        search_transport=transport,
        settings=Settings(bocha_search_api_key="bocha-key"))
    out = producer.produce(_spec(content_fixture), llm, MOCK_EMBEDDER)

    assert len(transport.calls) == 2
    queries = [call["body"]["query"] for call in transport.calls]
    assert queries == ["《示例电影》获奖 奖项 荣誉", "《示例电影》改编自 原著 剧本来源"]
    assert all(call["body"]["count"] == 6 for call in transport.calls)

    # 有检索资料 → 置信度上档，证据卡带 web:{序号} + 来源链接（本模式无场景可锚）
    assert {t.confidence for t in out} == {1.0}
    assert out[0].evidence == [Evidence(
        scene_id="web:1", start_ms=0, end_ms=0,
        description="《示例电影》— 影片《示例电影》获第58届模拟国际电影节最佳影片奖。",
        url="https://example.test/award")]

    prompt = llm.prompts[0]
    assert prompt.startswith(WEBSEARCH_MARKER)
    assert "https://example.test/award" in prompt
    assert SOURCE_LINE_TEMPLATE.format(tag_id="tag_script",
                                       tag_name="剧本翻拍") in prompt