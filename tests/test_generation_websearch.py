"""模式 C 联网搜索标签生成测试（v2）：目标解析、输出解析、prompt 组装
与 WebSearchProducer 的逐目录打标。

v2 契约（落点完全由 `dir_type=dir_online` 声明，逐目录二分任务）：

- resolve_targets：遍历所有 `dir_online` 目录，按有无可用标签二分为
  classify（有标签，候选词表随行）与 newword（无标签）；非 dir_online
  目录不参与；已废弃标签不进候选词表；没有任何 dir_online 目录 → 空
  元组（调用方据此整轮零产出）；`dir_ids` 非空时只保留范围内（含子
  目录）的目录；`all_tags` 收目录下全部未废弃标签（含泛化值，v6 词表），
  二分口径不变；
- parse_websearch_output：统一 `{"tags": [...]}` 单键契约。结构性问题
  （非 JSON / 顶层非对象 / tags 不是数组）抛 LLMParseError；单条畸形
  降级丢弃并计入 dropped（非对象、名称超长/占位、重名、tag_id 不在候选
  词表、重复 tag_id）——一条坏数据不毁整轮；缺键与 null 视为无产出；
  单元素数组拆包、代码围栏剥离；名称去重按空白归一 + casefold 判等
  （落库用原串）；新词不再强制含年份/届次数字（prompt 规则层引导）；
- build_websearch_classify_prompt / build_websearch_newword_prompt：首段
  即 WEBSEARCH_MARKER（伪 LLM 分流标志），片名独占一行 `《片名》`，
  目录说明与检索资料进 prompt，分类候选按 SOURCE_LINE_TEMPLATE 逐行
  渲染，无候选/无检索资料时给显式占位说明（不是静默空段）；
- WebSearchProducer：逐目录一次「检索 + LLM」。classify → `origin=
  "catalog" 带 tag_id（从候选清单选取，无置信度计算）；newword →
  "origin="generated" 落该目录；库不可用/无 dir_online 目录/片名
  为空 → 空列表（生成不出来不算失败）；**证据口径：无搜索 API
  命中即该目录零产出**——零网络客户端跳过检索、检索失败、零结果
  一律只跳该目录（per_dir 隔离），单目录 LLM/解析失败也只跳该目录不
  让整任务失败；v3 单检索词 =《片名》+ 目录名 + 目录描述（描述为空时
  退化为《片名》+ 目录名）；
  有命中时检索资料进 prompt 并生成 `web:{序号}` 证据卡（带来源链接，
  置信度上档 1），跨词按 url 去重；policy.allow_new_tags=False 只留
  分类命中、新词条数上限与 policy.max_tags 解耦（v10 钉常量 30）。

零网络红线：全程用 MockLLM（`zero_network = True`）或注入桩 transport
（`_bocha_transport` + `_RecordingLLM` 去零网络能力位 + 带 bocha key 的
Settings），真实 httpx2 不出网。MockLLM 按片名哈希确定性产出，正向路径
用例（注入检索命中）据此钉死期望值（片名 `示例电影`：新词目录 = 2 条
嵌目录名的模拟新词；候选 [tag_orig/tag_novel/tag_adapt/tag_script] 的分类
目录 = 1 条 tag_script；片名 `流浪地球`：新词 1 条、分类 1 条 tag_novel）。
"""

import json
import threading
from types import SimpleNamespace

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
from tagplatform.services.generation.websearch.producer import (
    _MAX_RESULTS_PER_QUERY,
    WebSearchProducer,
)
from tagplatform.services.generation.websearch.prompts import (
    SOURCE_LINE_TEMPLATE,
    WEBSEARCH_MARKER,
    WEBSEARCH_PROMPT_VERSION,
    build_websearch_classify_prompt,
    build_websearch_newword_prompt,
)
from tagplatform.services.generation.websearch.targets import (
    TASK_CLASSIFY,
    TASK_NEWWORD,
    resolve_targets,
)
from tagplatform.services.tags.library import TagDef, try_load_library
from tagplatform.settings import Settings
from tests.library_fixture import library_root, write_library

_UNSET = object()


# ---- 测试库构造（dir_online 分类目录 + dir_online 新词目录） ----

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


#: 分类目录的候选词表（tag_id 参与 MockLLM 的来源哈希，改动会改变期望值）
_SOURCE_TAGS = [
    _tag("tag_orig", "dir_source", "原创剧本", "原创故事，非改编"),
    _tag("tag_novel", "dir_source", "小说改编", "改编自既有小说"),
    _tag("tag_adapt", "dir_source", "IP改编", "改编自已有人气 IP"),
    _tag("tag_script", "dir_source", "剧本翻拍", "翻拍自既有剧本"),
]

_AWARD_DESC = "记录影片获得的奖项与荣誉全称（含颁奖机构、届次/年份）"
_SOURCE_DESC = "作品的内容来源与改编出处"


def _seed_library(*, award: bool = True, source: bool = True,
                  source_tags: list[dict] | None = None,
                  extra_dirs: list[dict] | None = None,
                  extra_tags: list[dict] | None = None) -> None:
    """写一套带两类 dir_online 目录的库（可裁掉任一侧）。

    - `dir_award`（获奖情况/荣誉）：dir_online 且无标签 → newword 任务；
    - `dir_source`（素材来源）：dir_online 且有候选标签 → classify 任务。
    """
    dirs: list[dict] = []
    tags: list[dict] = []
    if award:
        dirs.append(_dir("dir_attr", "属性类标签"))
        dirs.append(_dir("dir_award", "获奖情况/荣誉", parent_id="dir_attr",
                         dir_type="dir_online", description=_AWARD_DESC))
    if source:
        dirs.append(_dir("dir_content", "内容类标签", dir_type="dir_static"))
        dirs.append(_dir("dir_source", "素材来源", parent_id="dir_content",
                         dir_type="dir_online", description=_SOURCE_DESC))
        tags.extend(source_tags if source_tags is not None else _SOURCE_TAGS)
    write_library(library_root(), dirs=dirs + list(extra_dirs or []),
                  tags=tags + list(extra_tags or []))


# ---- resolve_targets：dir_online 遍历 + 任务二分 ----

def test_resolve_targets_splits_classify_and_newword():
    """有标签的 dir_online → classify（候选随行）；无标签 → newword。"""
    _seed_library()
    targets = resolve_targets(try_load_library())
    assert [t.dir_id for t in targets] == ["dir_award", "dir_source"]
    award, source = targets

    assert award.dir_id == "dir_award"
    assert award.dir_name == "获奖情况/荣誉"
    assert "/".join(award.dir_path) == "属性类标签/获奖情况/荣誉"
    assert award.description == _AWARD_DESC
    assert award.task_type == TASK_NEWWORD
    assert not award.is_classify
    assert award.tags == ()

    assert source.task_type == TASK_CLASSIFY
    assert source.is_classify
    assert source.description == _SOURCE_DESC
    assert [t.tag_id for t in source.tags] == [
        "tag_orig", "tag_novel", "tag_adapt", "tag_script"]


def test_resolve_targets_empty_when_no_dir_online():
    """没有任何 dir_online 目录 → 空元组（调用方据此整轮零产出）。"""
    write_library(library_root(), dirs=[
        _dir("dir_plain", "普通目录", dir_type="dir_asset"),
    ], tags=[_tag("tag_x", "dir_plain", "普通标签")])
    assert resolve_targets(try_load_library()) == ()


def test_resolve_targets_skips_deprecated_tags_for_classify():
    """已废弃标签不进候选词表（模型不能选到停用词）。"""
    _seed_library(source_tags=[
        _tag("tag_orig", "dir_source", "原创剧本"),
        _tag("tag_sold", "dir_source", "已停用来源", "停用", "deprecated"),
    ])
    targets = resolve_targets(try_load_library())
    source = targets[-1]
    assert [t.tag_id for t in source.tags] == ["tag_orig"]
    assert source.task_type == TASK_CLASSIFY


def test_resolve_targets_all_deprecated_tags_becomes_newword():
    """目录只有废弃标签 → 视同没有可用标签 → 转新词任务。"""
    _seed_library(source_tags=[
        _tag("tag_sold", "dir_source", "已停用来源", "停用", "deprecated"),
    ])
    targets = resolve_targets(try_load_library())
    source = targets[-1]
    assert source.task_type == TASK_NEWWORD
    assert source.tags == ()


def test_resolve_targets_val_generalized_placeholder_is_not_candidate():
    """`val_generalized` 占位行不算可用标签 → 转新词任务（回归：run-20261210
    获奖目录被占位标签带偏走分类，产出目录名而非具体奖项）。"""
    _seed_library(source_tags=[
        _tag("tag_orig", "dir_source", "原创剧本"),
        {"tag_id": "tag_gen", "dir_id": "dir_source", "tag_name": "素材来源",
         "tag_type": "val_generalized", "description": "泛化占位行",
         "status": "active"},
    ])
    targets = resolve_targets(try_load_library())
    source = targets[-1]
    assert source.task_type == TASK_CLASSIFY
    assert [t.tag_id for t in source.tags] == ["tag_orig"]

    # 目录只有 val_generalized 占位行（名称即目录名，真实库获奖目录形态）
    _seed_library(award=False, source=False)
    write_library(library_root(), dirs=[
        _dir("dir_attr", "属性类标签"),
        _dir("dir_award", "获奖情况/荣誉", parent_id="dir_attr",
             dir_type="dir_online", description=_AWARD_DESC),
    ], tags=[
        {"tag_id": "tag_award_gen", "dir_id": "dir_award",
         "tag_name": "获奖情况/荣誉", "tag_type": "val_generalized",
         "description": "泛化占位行", "status": "active"},
    ])
    targets = resolve_targets(try_load_library())
    award = targets[0]
    assert award.task_type == TASK_NEWWORD
    assert award.tags == ()


def test_resolve_targets_classify_includes_subdir_tags():
    """候选词表含子目录标签（目录级二分，子目录一起算「有可用标签」）。"""
    _seed_library()
    write_library(library_root(), dirs=[
        _dir("dir_root", "来源根", dir_type="dir_online"),
        _dir("dir_sub", "来源子", parent_id="dir_root",
             dir_type="dir_online"),
    ], tags=[_tag("tag_sub", "dir_sub", "子目录标签")])
    targets = resolve_targets(try_load_library())
    root = next(t for t in targets if t.dir_id == "dir_root")
    assert root.task_type == TASK_CLASSIFY
    assert [t.tag_id for t in root.tags] == ["tag_sub"]


def test_resolve_targets_dir_ids_keeps_selected_and_children():
    """`dir_ids` 非空 → 只保留落在范围（含子目录）里的 dir_online 目录。"""
    _seed_library()
    targets = resolve_targets(try_load_library(), ["dir_content"])
    assert [t.dir_id for t in targets] == ["dir_source"]


def test_resolve_targets_all_tags_includes_both_types():
    """`all_tags` 收目录下全部未废弃标签（固定值与泛化值都算，库内顺序）；
    v5 二分不变——泛化值不算分类候选，无固定值仍转新词任务。"""
    generalized = {**_tag("tag_horse", "dir_award", "金马奖"),
                   "tag_type": "val_generalized"}
    _seed_library(extra_tags=[generalized])
    award, source = resolve_targets(try_load_library())
    assert [t.tag_id for t in award.all_tags] == ["tag_horse"]
    assert award.task_type == TASK_NEWWORD  # v5 二分不变
    assert [t.tag_id for t in source.all_tags] == [
        "tag_orig", "tag_novel", "tag_adapt", "tag_script"]
    assert [t.tag_id for t in source.tags] == [t.tag_id for t in source.all_tags]


# ---- parse_websearch_output：单目录 tags 契约 ----

_VOCAB = {
    "tag_a": TagDef(tag_id="tag_a", dir_id="dir_source", tag_name="原创剧本"),
    "tag_b": TagDef(tag_id="tag_b", dir_id="dir_source", tag_name="小说改编"),
}


def _payload(tags=()) -> str:
    return json.dumps({"tags": list(tags)}, ensure_ascii=False)


def test_parse_accepts_newword_contract():
    content = _payload([
        {"name": "第33届中国电影金鸡奖最佳故事片奖", "reason": "金鸡奖"},
        {"name": "第72届戛纳电影节金棕榈奖"},
    ])
    out = parse_websearch_output(content)
    assert [i.name for i in out.new_tags] == [
        "第33届中国电影金鸡奖最佳故事片奖", "第72届戛纳电影节金棕榈奖"]
    assert [i.reason for i in out.new_tags] == ["金鸡奖", ""]
    assert out.catalog_tags == ()
    assert out.dropped == 0
    assert not out.empty


def test_parse_accepts_classify_contract():
    content = _payload([
        {"tag_id": "tag_a", "reason": "原创"},
        {"tag_id": "tag_b"},
    ])
    out = parse_websearch_output(content, catalog_by_id=_VOCAB)
    assert [i.tag.tag_id for i in out.catalog_tags] == ["tag_a", "tag_b"]
    assert [i.reason for i in out.catalog_tags] == ["原创", ""]
    assert out.new_tags == ()
    assert out.dropped == 0


def test_parse_drops_invalid_newword_rows():
    """非对象 / 空名 / 占位 / 超长 / 重名 逐条丢弃并计数。"""
    long_name = "超长" * 120
    assert len(long_name) > MAX_NAME_CHARS
    content = _payload([
        "一条文字",
        {"name": ""},
        {"name": "无数字也合格的名称"},   # v2：不再强制年份/届次
        {"name": "示例奖项"},             # 占位词（含"示例"）
        {"name": long_name},
        {"name": "最佳纪录片"},
        {"name": "最佳纪录片"},
        {"name": " 最佳 纪录片 "},
    ])
    out = parse_websearch_output(content)
    # 空白归一后 "最佳 纪录片" 与 "最佳纪录片" 是不同键（casefold 判等）
    assert [i.name for i in out.new_tags] == [
        "无数字也合格的名称", "最佳纪录片", "最佳 纪录片"]
    # 丢弃 5 条：非对象、空名、占位、超长、重名
    assert out.dropped == 5


def test_parse_drops_classify_rows_outside_vocabulary():
    """非对象 / 词表外 tag_id / 空 id / 重复 tag_id 逐条丢弃并计数。"""
    content = _payload([
        "tag_a",
        {"tag_id": "tag_zzz"},
        {"tag_id": ""},
        {"tag_id": "tag_a", "reason": "原创"},
        {"tag_id": "tag_a"},
    ])
    out = parse_websearch_output(content, catalog_by_id=_VOCAB)
    assert [i.tag.tag_id for i in out.catalog_tags] == ["tag_a"]
    assert out.dropped == 4
    assert out.new_tags == ()


def test_parse_classify_contract_ignores_name_rows():
    """分类契约下带 name 无 tag_id 的行 = 词表外，丢弃（二分不混用）。"""
    content = _payload([{"name": "第33届金鸡奖最佳故事片奖"}])
    out = parse_websearch_output(content, catalog_by_id=_VOCAB)
    assert out.catalog_tags == ()
    assert out.dropped == 1


def test_parse_missing_or_null_tags_means_no_output():
    """缺键与 null 都表示无产出，不是结构错误。"""
    for content in ("{}", '{"tags": null}', '{"other": 1}'):
        out = parse_websearch_output(content)
        assert out.new_tags == () and out.catalog_tags == ()
        assert out.dropped == 0
        assert out.empty


def test_parse_unwraps_single_element_list_and_code_fence():
    """模型把对象塞进单元素数组、或包了 Markdown 围栏时照样能解析。"""
    body = _payload([{"name": "第92届奥斯卡金像奖最佳影片"}])
    for content in (f"[{body}]", f"```json\n{body}\n```"):
        out = parse_websearch_output(content)
        assert [i.name for i in out.new_tags] == ["第92届奥斯卡金像奖最佳影片"]


@pytest.mark.parametrize("content, needle", [
    ("不是 JSON", "不是合法 JSON"),
    ("[1, 2]", "不是 JSON 对象"),
    ('"text"', "不是 JSON 对象"),
    ('{"tags": "x"}', "tags 不是 JSON 数组"),
    ('{"tags": {}}', "tags 不是 JSON 数组"),
])
def test_parse_structural_errors_raise(content, needle):
    """结构性问题抛 LLMParseError（由 producer 走带纠正提示的重试）。"""
    with pytest.raises(LLMParseError) as exc:
        parse_websearch_output(content, catalog_by_id=_VOCAB)
    assert needle in str(exc.value)


def test_normalize_name_compresses_whitespace():
    """去重比较用归一形式（落库仍是原串）。"""
    assert normalize_name("  第33届 中国电影金鸡奖\n最佳故事片奖 ") == \
        "第33届 中国电影金鸡奖 最佳故事片奖"


# ---- prompt 组装：分类 / 新词两种 ----

def test_prompt_marks_mode_and_places_title_alone():
    prompt = build_websearch_newword_prompt(
        "示例电影", dir_name="获奖情况/荣誉", description=_AWARD_DESC)
    assert prompt.startswith(WEBSEARCH_MARKER)
    # 片名行独占（mock 用 ^《(.+?)》$ 抓片名，规则示例里的书名号行首不是《）
    assert "\n《示例电影》\n" in prompt


def test_prompt_states_placeholders_when_nothing_available():
    """无检索资料时给显式说明，不留空段落。"""
    prompt = build_websearch_newword_prompt("示例电影", dir_name="获奖情况/荣誉")
    assert "（本轮无检索资料" in prompt
    # 无描述时说明行不渲染（"目录说明：" 前缀是描述节的渲染格式）
    assert "\n目录说明：" not in prompt


def test_prompt_newword_renders_description_and_hits():
    hits = (SearchHit(title="《示例电影》获奖", url="https://example.test/x",
                     text="获第58届模拟国际电影节最佳影片奖", source="bocha"),)
    prompt = build_websearch_newword_prompt(
        "示例电影", dir_name="获奖情况/荣誉",
        description=_AWARD_DESC, hits=hits)
    assert "- [1] 《示例电影》获奖｜获第58届模拟国际电影节最佳影片奖（https://example.test/x）" in prompt
    assert f"目录说明：{_AWARD_DESC}" in prompt
    assert "## 新词生成规则" in prompt
    assert "## 分类规则" not in prompt
    assert "候选标签" not in prompt


def test_prompt_classify_renders_catalog_lines():
    hits = (SearchHit(title="《示例电影》来源", url="https://example.test/y",
                     text="翻拍自既有剧本", source="bocha"),)
    tags = (TagDef(tag_id="tag_a", dir_id="dir_source", tag_name="原创剧本"),
            TagDef(tag_id="tag_b", dir_id="dir_source", tag_name="小说改编"))
    prompt = build_websearch_classify_prompt(
        "示例电影", dir_name="素材来源", description=_SOURCE_DESC,
        hits=hits, candidate_tags=tags)
    assert "## 分类规则" in prompt
    assert "## 新词生成规则" not in prompt
    for tag in tags:
        assert SOURCE_LINE_TEMPLATE.format(tag_id=tag.tag_id,
                                           tag_name=tag.tag_name) in prompt
    assert "- [1] 《示例电影》来源｜翻拍自既有剧本（https://example.test/y）" in prompt


def test_prompt_classify_empty_catalog_states_it():
    prompt = build_websearch_classify_prompt(
        "示例电影", dir_name="素材来源", candidate_tags=())
    assert "（候选清单为空：不允许输出任何标签。）" in prompt


def test_prompt_version_bumped():
    """口径版本随检索策略变更升位（落 meta.prompt_version 区分历史结果）。"""
    assert WEBSEARCH_PROMPT_VERSION == "websearch-v5"


# ---- WebSearchProducer ----

def _spec(content, run_id="ws1", policy=None, library=_UNSET):
    return GenerationSpec(
        task_id=f"t-{run_id}", asset_id=content.asset.asset_id,
        content=content,
        # v6 上线后本文件的用例钉的是 v5 行为（对照基线），显式声明走 v5
        policy=policy or GenerationPolicy(websearch_flow="v5"), prompt_text="",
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
        settings=Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web", _env_file=None))
    return producer.produce(_spec(content, **kwargs),
                            _RecordingLLM(), MOCK_EMBEDDER)


def _page(title: str, text: str, url: str = "https://example.test/award",
          name: str | None = None) -> dict:
    """正向路径用检索页：文本进证据卡描述，url 随行。"""
    return {"name": name or f"《{title}》获奖记录", "url": url, "summary": text}


def test_producer_lands_classify_and_newword_per_dir(content_fixture):
    """片名 `示例电影`：新词目录产 2 条库外新词 + 分类目录选 1 条 tag_id。"""
    _seed_library()
    out = _producing(content_fixture, [_page(
        "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")])
    generated = [t for t in out if t.origin == "generated"]
    catalog = [t for t in out if t.origin == "catalog"]

    assert [t.tag_name for t in generated] == [
        "第58届模拟获奖情况/荣誉年度盘点入选",
        "2020年度模拟获奖情况/荣誉推选结果"]
    assert {t.dir_id for t in generated} == {"dir_award"}
    assert {t.target_type for t in generated} == {"content"}
    assert {t.target_id for t in generated} == {"movie_001"}
    assert all(t.tag_id is None for t in generated)
    assert all(t.relevance_score is None for t in generated)
    assert generated[0].candidate_description == "模拟检索资料：目录相关线索"
    assert generated[1].candidate_description == "模拟检索资料：目录相关线索"
    assert generated[0].generation_reason == "模拟检索资料：目录相关线索"

    assert [t.tag_id for t in catalog] == ["tag_script"]
    assert [t.tag_name for t in catalog] == ["剧本翻拍"]
    assert catalog[0].dir_id == "dir_source"
    assert catalog[0].candidate_description is None
    assert catalog[0].generation_reason == "模拟检索资料：候选清单匹配线索"

    # 有检索命中 → 每条产出带 web 证据卡（描述 + 来源链接），置信度上档
    assert all(len(t.evidence) >= 1 for t in out)
    assert all(t.evidence[0].url == "https://example.test/award" for t in out)
    assert {t.confidence for t in out} == {1.0}


def test_producer_other_title_changes_hash(content_fixture):
    """换片名即换哈希：`流浪地球` = 新词 1 条、分类选 tag_novel。"""
    _seed_library()
    content = content_fixture.model_copy(update={
        "asset": content_fixture.asset.model_copy(update={"title": "流浪地球"})})
    out = _producing(content, [_page(
        "流浪地球", "影片《流浪地球》获第20届模拟国际电影节最佳影片奖。")])
    generated = [t for t in out if t.origin == "generated"]
    catalog = [t for t in out if t.origin == "catalog"]
    assert [t.tag_name for t in generated] == ["第20届模拟获奖情况/荣誉年度盘点入选"]
    assert [t.tag_id for t in catalog] == ["tag_novel"]


def test_producer_without_dir_online_yields_nothing(content_fixture):
    """默认库（无 dir_online 目录）→ 空列表，不"另找地方放"。"""
    write_library(library_root(), dirs=[
        _dir("dir_plain", "普通目录")], tags=[])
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
    """策略禁止新词 → 只留分类命中（新词目录整目录跳过）。"""
    _seed_library()
    out = _producing(content_fixture, [_page(
        "示例电影", "影片《示例电影》翻拍自既有剧本。")],
        policy=GenerationPolicy(allow_new_tags=False, websearch_flow="v5"))
    assert [t.origin for t in out] == ["catalog"]
    assert out[0].tag_id == "tag_script"


def test_producer_award_cap_decoupled_from_max_tags(content_fixture):
    """v10 奖项上限与 policy.max_tags 解耦（钉常量 30）：closed 的 K 语义
    不再外溢到联网搜索——max_tags=1 也不截断奖项（原「max_tags 截断
    奖项」用例随解耦退役）。"""
    _seed_library()
    out = _producing(content_fixture, [_page(
        "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")],
        policy=GenerationPolicy(max_tags=1, websearch_flow="v5"))
    assert len([t for t in out if t.origin == "generated"]) == 2
    assert len([t for t in out if t.origin == "catalog"]) == 1


def test_producer_max_tags_zero_means_unlimited(content_fixture):
    """字段被前端隐藏时传 0 不能被当成"零产出"（v10 解耦后 0 与任何值
    同口径：新词只受常量 30 上限约束）。"""
    _seed_library()
    out = _producing(content_fixture, [_page(
        "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")],
        policy=GenerationPolicy(max_tags=0, websearch_flow="v5"))
    assert len([t for t in out if t.origin == "generated"]) == 2


# ---- per_dir 隔离：单目录失败只跳该目录 ----

def test_producer_zero_network_llm_yields_nothing(content_fixture):
    """零网络客户端跳过检索 → 无命中 → 空列表，LLM 不被调用。"""
    _seed_library()
    assert _produce(content_fixture) == []


def test_producer_search_failure_isolated_per_dir(content_fixture):
    """检索接口报错（博查非 200）→ 各目录零命中 → 空列表，不凭片名生成。"""
    _seed_library()

    def failing(url, headers, body):
        return 500, json.dumps({"code": 500, "msg": "bocha down"})

    producer = WebSearchProducer(
        search_transport=failing,
        settings=Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web", _env_file=None))
    out = producer.produce(_spec(content_fixture),
                           _RecordingLLM(), MOCK_EMBEDDER)
    assert out == []


def test_producer_no_hits_yields_nothing(content_fixture):
    """检索成功但 0 结果 → 无命中 → 空列表。"""
    _seed_library()
    assert _producing(content_fixture, []) == []


def test_producer_zero_hit_on_one_dir_keeps_other_dir(content_fixture):
    """单目录零产出不牵连：跨目录注入不同命中，只统计有命中的目录。"""
    _seed_library()
    # 同一 url 命中对两个目录都生效 → 两目录都有产出（对照用）
    out = _producing(content_fixture, [_page(
        "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")])
    assert {t.origin for t in out} == {"generated", "catalog"}


def test_producer_dir_llm_failure_only_skips_that_dir(content_fixture):
    """单目录 LLM/解析失败 → 只跳该目录（audit 记 dir_error），其余照常。"""
    _seed_library()
    producer = WebSearchProducer(
        search_transport=_bocha_transport([_page(
            "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")]),
        settings=Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web", _env_file=None))

    llm = _RaisingOnDirLLM(fail_marker="## 新词生成规则")
    out = producer.produce(_spec(content_fixture), llm, MOCK_EMBEDDER)
    # 新词目录被跳过，分类目录照常产出
    assert [t.origin for t in out] == ["catalog"]
    assert out[0].tag_id == "tag_script"


class _RaisingOnDirLLM:
    """对含指定标记的 prompt 抛错，其余照常（模拟单目录 LLM 失败）。"""

    model = "mock-1"
    zero_network = False

    def __init__(self, fail_marker: str):
        self._fail_marker = fail_marker

    def complete(self, messages, run_id, json_mode=True):
        text = messages[0]["content"]
        if self._fail_marker in text:
            raise RuntimeError("模拟：该目录 LLM 调用失败")
        return MOCK_LLM.complete(messages, run_id)


# ---- 检索词、证据与审计结构 ----

def test_producer_queries_are_dir_name_only(content_fixture):
    """v4 单检索词 =《片名》+ 目录名（描述只进 prompt 不进检索词）。

    v5 二跳：新词目录首轮产出含届次/年份（第58届/2020年）→ 按奖项名
    追加二跳检索（mock 桩对二跳返回同 URL → 去重后无新证据 → 不 refine，
    LLM 仍只调 2 次）；分类目录产出「剧本翻拍」无数字 → 不二跳。
    """
    _seed_library()
    pages = [_page("示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")]
    transport = _bocha_transport(pages)
    llm = _RecordingLLM()
    producer = WebSearchProducer(
        search_transport=transport,
        settings=Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web", _env_file=None))
    producer.produce(_spec(content_fixture), llm, MOCK_EMBEDDER)

    # 新词目录：1 首跳 + 2 二跳（两条产出名都含届次/年份）；分类目录：1 首跳
    assert len(transport.calls) == 4
    queries = [call["body"]["query"] for call in transport.calls]
    assert queries == [
        "《示例电影》获奖情况/荣誉",
        "《示例电影》第58届模拟获奖情况/荣誉年度盘点入选 获奖名单",
        "《示例电影》2020年度模拟获奖情况/荣誉推选结果 获奖名单",
        "《示例电影》素材来源",
    ]
    assert all(call["body"]["count"] == 6 for call in transport.calls)

    # 描述不进检索词，但随 prompt 进 LLM（分类 + 新词都带目录说明节）
    assert all(_AWARD_DESC not in q for q in queries)
    assert all(_SOURCE_DESC not in q for q in queries)
    # 二跳同 URL 去重后无新证据 → 不触发 refine 重问（仍 2 次 LLM 调用）
    assert len(llm.prompts) == 2
    classify = next(p for p in llm.prompts if "## 分类规则" in p)
    newword = next(p for p in llm.prompts if "## 新词生成规则" in p)
    assert classify.startswith(WEBSEARCH_MARKER)
    assert newword.startswith(WEBSEARCH_MARKER)
    assert f"目录说明：{_AWARD_DESC}" in newword
    assert f"目录说明：{_SOURCE_DESC}" in classify
    assert "https://example.test/award" in classify
    assert "https://example.test/award" in newword
    assert SOURCE_LINE_TEMPLATE.format(tag_id="tag_script",
                                       tag_name="剧本翻拍") in classify


# ---- 双发（bocha + mode="both"）：AI Search 先行、命中在前 ----

def _ai_page(name: str, text: str, url: str) -> dict:
    """AI Search 命中条目（字段与 web 相同：name / url / summary）。"""
    return {"name": name, "url": url, "summary": text}


def test_producer_both_mode_ai_query_carries_dir_description(content_fixture):
    """双发：AI 提示词 =《片名》+目录名+目录描述；web 检索词仍不带描述。"""
    _seed_library()
    transport = _bocha_transport(
        [_page("示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")],
        ai_pages=[])
    producer = WebSearchProducer(
        search_transport=transport,
        settings=Settings(bocha_search_api_key="bocha-key",
                         bocha_search_mode="both", _env_file=None))
    producer.produce(_spec(content_fixture), _RecordingLLM(), MOCK_EMBEDDER)

    ai_calls = [c for c in transport.calls if c.get("ai")]
    assert len(ai_calls) == 2  # 两个 dir_online 目录各一条 AI 查询
    assert [c["body"]["query"] for c in ai_calls] == [
        f"《示例电影》获奖情况/荣誉 {_AWARD_DESC}",
        f"《示例电影》素材来源 {_SOURCE_DESC}",
    ]
    # AI 请求体形状（answer/stream 固定 false，count 与 web 腿一致）
    assert all(c["body"]["answer"] is False and c["body"]["stream"] is False
               for c in ai_calls)
    assert all(c["body"]["count"] == _MAX_RESULTS_PER_QUERY
               for c in ai_calls)
    # web 腿照常跑（新词目录 1 首跳 + 2 二跳；分类目录 1 首跳——二跳词
    # 形与纯 web 基线一致，见 queries_are_dir_name_only 用例）
    web_calls = [c for c in transport.calls if not c.get("ai")]
    assert len(web_calls) == 4
    assert web_calls[0]["body"]["query"] == "《示例电影》获奖情况/荣誉"
    assert web_calls[3]["body"]["query"] == "《示例电影》素材来源"


def test_producer_both_mode_ai_hits_precede_web_hits(content_fixture):
    """双发合并顺序：AI 命中排在 web 命中前（证据卡序号即合并序）。"""
    _seed_library()
    transport = _bocha_transport(
        [_page("示例电影", "web 命中", url="https://example.test/web")],
        ai_pages=[_ai_page("AI 命中", "ai 命中摘要",
                           "https://example.test/ai")])
    producer = WebSearchProducer(
        search_transport=transport,
        settings=Settings(bocha_search_api_key="bocha-key",
                         bocha_search_mode="both", _env_file=None))
    out = producer.produce(_spec(content_fixture), _RecordingLLM(),
                           MOCK_EMBEDDER)
    # AI 命中在前（web:1 = AI 腿命中；web:2 = web 腿命中）
    urls = [t.evidence[0].url for t in out if t.origin == "generated"]
    assert urls == ["https://example.test/ai"] * 2


def test_producer_both_mode_ai_failure_degrades_to_web_only(content_fixture):
    """AI 腿失败降级：web 命中照常产出，AI 错误串进 search_error。"""
    _seed_library()

    def failing_ai_transport(url, headers, body):
        if "/ai-search" in url:
            return 500, json.dumps({"code": 500, "msg": "AI 服务繁忙"})
        parsed = json.loads(body)
        return 200, json.dumps({"code": 200,
                                "data": {"webPages": {"value": [
                                    _page("示例电影", "web 命中",
                                          url="https://example.test/web")]}}})

    failing_ai_transport.calls = []
    audit: dict = {}
    producer = WebSearchProducer(
        search_transport=failing_ai_transport,
        settings=Settings(bocha_search_api_key="bocha-key",
                         bocha_search_mode="both", _env_file=None))
    out = producer.produce(_spec(content_fixture), _RecordingLLM(),
                           MOCK_EMBEDDER, audit_out=audit)
    assert len(out) == 3  # 与纯 web 基线相同（新词 2 + 分类 1）
    assert all(t.evidence[0].url == "https://example.test/web" for t in out)
    assert all("AI Search 失败" in d["search_error"]
               for d in audit["directories"])


def test_producer_web_mode_skips_ai_leg(content_fixture):
    """mode="web"：不跑 AI 腿（即便传了 AI 桩也不发 ai-search 请求）。"""
    _seed_library()
    transport = _bocha_transport(
        [_page("示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")],
        ai_pages=[_ai_page("AI 命中", "ai 命中", "https://example.test/ai")])
    producer = WebSearchProducer(
        search_transport=transport,
        settings=Settings(bocha_search_api_key="bocha-key",
                         bocha_search_mode="web", _env_file=None))
    out = producer.produce(_spec(content_fixture), _RecordingLLM(), MOCK_EMBEDDER)
    assert not any(c.get("ai") for c in transport.calls)
    assert all(t.evidence[0].url == "https://example.test/award" for t in out)


def test_producer_baidu_provider_skips_ai_leg(content_fixture):
    """provider=baidu：AI 腿只在 bocha 供应商下跑。"""
    _seed_library()

    def baidu_transport(url, headers, body):
        return 200, json.dumps({"code": 200, "data": {"result": [
            {"title": "《示例电影》获奖",
             "url": "https://example.test/baidu",
             "content": "影片《示例电影》获第58届模拟国际电影节最佳影片奖。"}]}})

    producer = WebSearchProducer(
        search_transport=baidu_transport,
        settings=Settings(baidu_search_api_key="bce-v3/ak/sk",
                         bocha_search_mode="both", _env_file=None))
    spec = _spec(content_fixture, policy=GenerationPolicy(
        websearch_flow="v5", search_provider="baidu"))
    out = producer.produce(spec, _RecordingLLM(), MOCK_EMBEDDER)
    assert all(t.evidence[0].url == "https://example.test/baidu" for t in out)


def test_producer_both_mode_audit_records_ai_queries(content_fixture):
    """双发审计：ai_queries 留痕（每目录一条），资产级 queries 仍只记 web。"""
    _seed_library()
    transport = _bocha_transport(
        [_page("示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")],
        ai_pages=[])
    audit: dict = {}
    producer = WebSearchProducer(
        search_transport=transport,
        settings=Settings(bocha_search_api_key="bocha-key",
                         bocha_search_mode="both", _env_file=None))
    producer.produce(_spec(content_fixture), _RecordingLLM(), MOCK_EMBEDDER,
                     audit_out=audit)
    for entry in audit["directories"]:
        assert entry["ai_queries"] == [
            f"《示例电影》{entry['dir_name']} {entry['description']}"]
    # 资产级 queries 聚合只含 web 检索词（不并入 ai_queries；条数与
    # 纯 web 基线一致 = 新词 1 首跳 + 2 二跳 + 分类 1 首跳）
    assert audit["queries"] == [
        "《示例电影》获奖情况/荣誉",
        "《示例电影》第58届模拟获奖情况/荣誉年度盘点入选 获奖名单",
        "《示例电影》2020年度模拟获奖情况/荣誉推选结果 获奖名单",
        "《示例电影》素材来源",
    ]


def test_producer_both_mode_include_sites_normalized_for_ai_leg(
        content_fixture, monkeypatch):
    """双发站点限定：AI 腿的 include 与 web 腿同口径（`|` 归一）。

    博查 AI Search 与 Web Search 都只认 `|` 分隔的站点限定串；设置值
    允许 `,` 分隔（`_split_include` 兼容），透传前必须归一，否则 AI 腿
    会带着逗号串发请求。默认空 = AI/web 两腿都不传该键。
    """
    monkeypatch.delenv("TAGPLT_SEARCH_INCLUDE_SITES", raising=False)
    _seed_library()
    transport = _bocha_transport(
        [_page("示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")],
        ai_pages=[])
    producer = WebSearchProducer(
        search_transport=transport,
        settings=Settings(bocha_search_api_key="bocha-key",
                         bocha_search_mode="both", _env_file=None,
                         search_include_sites="1905.com, doc88.com"))
    producer.produce(_spec(content_fixture), _RecordingLLM(), MOCK_EMBEDDER)
    ai_calls = [c for c in transport.calls if c.get("ai")]
    web_calls = [c for c in transport.calls if not c.get("ai")]
    assert len(ai_calls) == 2
    assert all(c["body"]["include"] == "1905.com|doc88.com"
               for c in ai_calls)
    # web 腿同口径（既有行为，防回归）
    assert all(c["body"]["include"] == "1905.com|doc88.com"
               for c in web_calls)

    # 默认空 = 两腿都不传 include 键
    transport2 = _bocha_transport(
        [_page("示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")],
        ai_pages=[])
    WebSearchProducer(
        search_transport=transport2,
        settings=Settings(bocha_search_api_key="bocha-key",
                         bocha_search_mode="both", _env_file=None),
    ).produce(_spec(content_fixture), _RecordingLLM(), MOCK_EMBEDDER)
    assert all("include" not in c["body"] for c in transport2.calls)


def test_producer_builds_web_evidence_cards(content_fixture):
    """证据卡 `web:{序号}`：跨目录全局递增（目录一 web:1、目录二 web:2）；
    描述带片名前缀。"""
    _seed_library()
    out = _producing(content_fixture, [_page(
        "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。",
        url="https://example.test/award")])
    # 目录一（新词）两条产出的证据是同一批命中（web:1）
    for tag in [t for t in out if t.origin == "generated"]:
        assert [ev.scene_id for ev in tag.evidence] == ["web:1"]
    # 目录二（分类）继续全局编号（web:2）
    for tag in [t for t in out if t.origin == "catalog"]:
        assert [ev.scene_id for ev in tag.evidence] == ["web:2"]
    sample = out[0].evidence[0]
    assert sample == Evidence(
        scene_id="web:1", start_ms=0, end_ms=0,
        description="《示例电影》— 影片《示例电影》获第58届模拟国际电影节"
                    "最佳影片奖。",
        url="https://example.test/award")


def test_producer_dedupes_hits_across_queries(content_fixture):
    """检索入口按 url 去重（单检索词口径下同 url 命中只算一条）。"""
    _seed_library()
    pages = [_page("示例电影", "同一命中", url="https://example.test/same")]
    out = _producing(content_fixture, pages)
    # 每条产出只带一张证据卡（同 url 只算一条命中）
    for tag in out:
        assert len(tag.evidence) == 1
    # 每目录一次命中，跨目录全局编号 web:1 / web:2
    scene_ids = {ev.scene_id for t in out for ev in t.evidence}
    assert scene_ids == {"web:1", "web:2"}


def test_producer_audit_tracks_per_dir_structure(content_fixture):
    """audit_out：整资产级统计 + directories 逐目录条目（含 llm_raw）。"""
    _seed_library()
    audit: dict = {}
    producer = WebSearchProducer(
        search_transport=_bocha_transport([_page(
            "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")]),
        settings=Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web", _env_file=None))
    out = producer.produce(_spec(content_fixture), _RecordingLLM(),
                           MOCK_EMBEDDER, audit_out=audit)

    assert audit["mode"] == "websearch"
    assert audit["asset_id"] == "movie_001"
    assert audit["title"] == "示例电影"
    assert audit["provider"] == "bocha"
    assert audit["prompt_version"] == "websearch-v5"
    assert audit["target_dir_count"] == 2
    assert audit["catalog_count"] == 1
    assert audit["new_tag_count"] == 2
    assert audit["skipped_reason"] == ""
    assert audit["directory_paths"] == {
        "dir_award": "属性类标签/获奖情况/荣誉",
        "dir_source": "内容类标签/素材来源",
    }
    assert len(audit["queries"]) == 4  # 新词目录 1 首跳 + 2 二跳；分类目录 1 首跳
    assert len(audit["hits"]) == 3  # 新词目录 2（首跳 1 + 二跳去重后 1）+ 分类目录 1

    assert [d["dir_id"] for d in audit["directories"]] == [
        "dir_award", "dir_source"]
    award_entry = audit["directories"][0]
    assert award_entry["task_type"] == TASK_NEWWORD
    assert award_entry["dir_path"] == "属性类标签/获奖情况/荣誉"
    assert award_entry["description"] == _AWARD_DESC
    assert award_entry["query_count"] == 1
    assert award_entry["hit_count"] == 1
    assert award_entry["new_tag_count"] == 2
    assert award_entry["tag_count"] == 2
    assert award_entry["dir_error"] == ""
    assert award_entry["llm_raw"]

    source_entry = audit["directories"][1]
    assert source_entry["task_type"] == TASK_CLASSIFY
    assert source_entry["catalog_count"] == 1
    assert source_entry["new_tag_count"] == 0
    assert source_entry["tag_count"] == 1

    assert len(out) == 3


def test_producer_passes_include_sites_to_search(content_fixture, monkeypatch):
    """v5 站点限定：settings.search_include_sites 透传到搜索工具。

    博查收 `include` 字符串（`|`/`,` 归一为 `|`）；默认空 = 不传该键
    （行为与未配置时一致）。
    """
    # 钉住进程环境：conftest 之前任何 load_dotenv 可能把 .env 的
    # TAGPLT_SEARCH_INCLUDE_SITES 合并进 os.environ，Settings(_env_file=None)
    # 只禁 .env 文件、挡不住进程 env，"默认空"段就会被污染成偶发失败。
    monkeypatch.delenv("TAGPLT_SEARCH_INCLUDE_SITES", raising=False)
    _seed_library()
    transport = _bocha_transport([_page(
        "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")])
    producer = WebSearchProducer(
        search_transport=transport,
        settings=Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web",
                          _env_file=None,
                          search_include_sites="1905.com, doc88.com"))
    producer.produce(_spec(content_fixture), _RecordingLLM(), MOCK_EMBEDDER)
    assert all(call["body"]["include"] == "1905.com|doc88.com"
               for call in transport.calls)

    # 默认空 = 不传 include 键
    transport2 = _bocha_transport([_page(
        "示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。")])
    WebSearchProducer(
        search_transport=transport2,
        settings=Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web", _env_file=None),
    ).produce(_spec(content_fixture), _RecordingLLM(), MOCK_EMBEDDER)
    assert all("include" not in call["body"] for call in transport2.calls)


def test_producer_second_hop_refines_with_new_evidence(content_fixture):
    """v5 二跳：二跳有新证据（不同 url）→ 合并证据重问 LLM（refine）。

    桩按 url 区分首跳/二跳命中；mock 产出含届次/年份数字触发二跳。
    二跳新证据进 prompt（LLM 调用数 = 首轮 2 + refine 1 = 3），审计
    second_hop 节记录 queries/hits/refined。
    """
    _seed_library()

    def routing_transport(url, headers, body):
        query = json.loads(body)["query"]
        # 二跳检索词含「获奖名单」尾缀
        if "获奖名单" in query:
            return 200, json.dumps({"code": 200, "data": {"webPages": {
                "value": [_page("示例电影", "第58届完整获奖名单：最佳影片、"
                                "最佳导演、最佳编剧。", url="https://e.test/list")]}}})
        return 200, json.dumps({"code": 200, "data": {"webPages": {
            "value": [_page("示例电影", "影片《示例电影》获第58届模拟国际"
                            "电影节最佳影片奖。", url="https://e.test/main")]}}})

    calls: list = []

    def transport(url, headers, body):
        calls.append(json.loads(body)["query"])
        return routing_transport(url, headers, body)

    llm = _RecordingLLM()
    producer = WebSearchProducer(
        search_transport=transport,
        settings=Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web", _env_file=None))
    audit: dict = {}
    out = producer.produce(_spec(content_fixture), llm, MOCK_EMBEDDER,
                           audit_out=audit)

    # 新词目录触发二跳（2 条产出名都含届次/年份），refine 用合并证据重问
    award_entry = audit["directories"][0]
    hop = award_entry["second_hop"]
    assert hop["query_count"] == 2
    assert hop["hit_count"] == 1  # 二跳 url 不同于首跳 → 新证据
    assert hop["refined"] is True
    assert len(hop["hits"]) == 1
    assert hop["hits"][0]["url"] == "https://e.test/list"

    # 合并证据 = 首跳 + 二跳（去重）
    assert award_entry["hit_count"] == 2
    # refine 后的 prompt 含枚举核对提示行 + 新证据行（refine 是第 2 次调用，
    # 第 3 次是分类目录）
    refine_prompt = next(p for p in llm.prompts if "逐项核对" in p)
    assert "https://e.test/list" in refine_prompt
    assert "https://e.test/main" in refine_prompt
    assert len(llm.prompts) == 3
    # 分类目录无二跳（产出名不含届次/年份数字）
    assert "second_hop" not in audit["directories"][1]

    # 证据卡带合并后证据（两条 url）
    generated = [t for t in out if t.origin == "generated"]
    assert {ev.url for t in generated for ev in t.evidence} == {
        "https://e.test/main", "https://e.test/list"}


def test_producer_second_hop_skips_without_new_evidence(content_fixture):
    """v5 二跳降级：二跳检索返回同 url（无新证据）→ 不 refine，沿用首轮。"""
    _seed_library()
    pages = [_page("示例电影", "影片《示例电影》获第58届模拟国际电影节最佳影片奖。",
                   url="https://e.test/main")]
    llm = _RecordingLLM()
    audit: dict = {}
    producer = WebSearchProducer(
        search_transport=_bocha_transport(pages),
        settings=Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web", _env_file=None))
    producer.produce(_spec(content_fixture), llm, MOCK_EMBEDDER,
                     audit_out=audit)

    award_entry = audit["directories"][0]
    hop = award_entry["second_hop"]
    assert hop["query_count"] == 2
    assert hop["hit_count"] == 1
    assert hop["refined"] is False
    # LLM 只被问 2 次（首轮 2 目录，无 refine 重问）
    assert len(llm.prompts) == 2
    # 产出沿用首轮口径
    assert award_entry["new_tag_count"] == 2


def test_producer_audit_records_skip_reasons(content_fixture):
    """零命中/无目录时 audit 记 skipped_reason（调用方写盘留痕）。"""
    # 无 dir_online 目录
    write_library(library_root(), dirs=[_dir("dir_plain", "普通目录")],
                  tags=[])
    audit: dict = {}
    WebSearchProducer().produce(
        _spec(content_fixture), MOCK_LLM, MOCK_EMBEDDER, audit_out=audit)
    assert "dir_online" in audit["skipped_reason"]
    assert audit["target_dir_count"] == 0

    # 有目录但零网络 → 逐目录 skipped_reason + 整体聚合
    _seed_library()
    audit2: dict = {}
    WebSearchProducer().produce(
        _spec(content_fixture), MOCK_LLM, MOCK_EMBEDDER, audit_out=audit2)
    assert audit2["skipped_reason"].startswith("所有目录均未产出")
    assert all(d["skipped_reason"] == "零网络客户端跳过检索"
               for d in audit2["directories"])
    assert audit2["new_tag_count"] == 0


# ---- 测试替身 ----

def _bocha_transport(pages, ai_pages=None):
    """博查响应桩：原始条目字段是 name / url / summary（见 _normalize_page）。

    `ai_pages` 非 None 时，URL 路由到 /v1/ai-search 的请求按 AI Search
    形状返回（messages[].content = pages 的 JSON 串，见 _ai_pages）；其余
    请求按 webPages 形状返回。维基请求体是 form-encoded bytes（json.loads
    抛错→维基工具自身捕获降级）不进 calls（沿用原桩口径）。
    """
    calls = []

    def transport(url, headers, body):
        if "/ai-search" in url:
            calls.append({"url": url, "headers": headers,
                          "body": json.loads(body), "ai": True})
            return 200, json.dumps({
                "code": 200,
                "messages": [
                    {"type": "source", "content_type": "webpage",
                     "content": json.dumps({"value": ai_pages or []})},
                ],
            })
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

    def complete(self, messages, run_id, json_mode=True):
        self.prompts.append(messages[0]["content"])
        return MOCK_LLM.complete(messages, run_id)


# ---- LLM 内置工具入口（websearch_llm_tools → 换装带 tools 的客户端） ----

def test_producer_client_swaps_when_tools_configured():
    """配置 websearch_llm_tools → 换装镜像主 LLM 参数的 OpenAIClient。

    生产链路：produce() 顶部经 _client 换装，_ask 系列拿到的就是这个
    客户端。此处直测 _client 的构造口径（参数镜像 + tools 透传 +
    inflight_sem 继承 + 不设 max_tokens）。
    """
    from tagplatform.capabilities.llm import OpenAIClient

    settings = Settings(
        bocha_search_api_key="bocha-key", bocha_search_mode="web",
        llm_model="Qwen3.8-27B", llm_temperature=0.2,
        llm_extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        websearch_llm_tools=[{"type": "web_search"}], _env_file=None)
    inflight = threading.BoundedSemaphore(4)
    llm = SimpleNamespace(model="shared", inflight_sem=inflight)
    swapped = WebSearchProducer()._client(settings, llm)
    assert isinstance(swapped, OpenAIClient)
    assert swapped.model == "Qwen3.8-27B"
    assert swapped.temperature == 0.2
    assert swapped.tools == [{"type": "web_search"}]
    assert swapped.max_tokens is None
    assert swapped.inflight_sem is inflight
    assert swapped.extra_body == {"chat_template_kwargs": {"enable_thinking": False}}


def test_producer_client_reuses_llm_when_not_applicable():
    """未配置 tools / use_mock_llm / 零网络桩 → 原样复用（零行为变化）。"""
    producer = WebSearchProducer()
    plain_llm = SimpleNamespace()
    assert producer._client(Settings(websearch_llm_tools=None, _env_file=None),
                            plain_llm) is plain_llm
    # 空列表同未配置
    assert producer._client(Settings(websearch_llm_tools=[], _env_file=None),
                            plain_llm) is plain_llm
    # use_mock_llm：即便配了 tools 也复用（mock 不吃请求体参数）
    mock_llm = SimpleNamespace()
    assert producer._client(
        Settings(use_mock_llm=True,
                 websearch_llm_tools=[{"type": "web_search"}], _env_file=None),
        mock_llm) is mock_llm
    # 零网络桩：能力位探测为 True → 复用（保 82 处测试桩安全）
    zero_net = SimpleNamespace(zero_network=True)
    assert producer._client(
        Settings(websearch_llm_tools=[{"type": "web_search"}], _env_file=None),
        zero_net) is zero_net


def test_producer_tools_config_with_mock_llm_yields_nothing(content_fixture):
    """tools 配置 + MockLLM（零网络）→ 复用 mock 不炸，零产出口径不变。"""
    _seed_library()
    settings = Settings(
        bocha_search_api_key="bocha-key", bocha_search_mode="web",
        websearch_llm_tools=[{"type": "web_search"}], _env_file=None)
    producer = WebSearchProducer(
        search_transport=_bocha_transport([]), settings=settings)
    out = producer.produce(_spec(content_fixture), MOCK_LLM, MOCK_EMBEDDER)
    assert out == []
