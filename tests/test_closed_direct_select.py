"""闭环评测「整库直选」对照分支测试（设计稿
docs/superpowers/specs/2026-12-20-closed-direct-select-design.md）。

Task 1 追加（输出解析 + 提示词常量 + MockLLM 分支）：
- parse_direct_output：保持模型输出顺序；数量不等于 K、tag_id 不在标签库
  （回填后）、tag_id 重复、reason 为空——全部违规收集后一次抛出，消息
  带元素位置（1 起）；顶层复用键控契约（恰含 tags 键、拒重复键、剥围栏）；
- 名称回填：模型把标签名/别名写进 tag_id 时按 build_name_index 回填
  （试打 7 次调用里出现 2 次），一个键对应多个标签时不回填；
- DIRECT_* 常量：文案含 {k} 占位符，JSON 示例花括号经同一次 format
  反转义；
- MockLLM 直选分支：识别直选提示词，从标签块按哈希升序选 K 个，理由带
  正文里存在的 scene_id；手抄节头的漂移锁（沿 _SCORER_MODALITY_LEGS 先例）。

Task 2 追加（直选模块 direct_select）：
- eligible_tags：只留内容级（目录粒度 content）的 dir_static / dir_dynamic
  目录里未废弃、非占位名的标签，目录范围含子目录，保持库序；
- direct_select：提示词五节布局、标签块按目录分组、产出映射（分数恒 1.0、
  按模型输出顺序、挂内容级）、解析重试提示带违规点、3 次失败与传输失败
  响亮抛错、K=0 不调用、trace 登记（recall 为空、未选中归 unmentioned）。

策略分派追加（producer.ClosedTagProducer.produce 按 ClosedRunConfig.strategy
分派，设计稿同上）：
- 直选策略经生产器入口分派到 direct_select：不召回、不打分，全程不调用
  嵌入模型；
- 类属性 ClosedTagProducer.direct_prompt_version 与 DIRECT_PROMPT_VERSION
  同值（eval service 起跑时按策略选用，直选 run 的 meta.prompt.version
  记它）。
"""

import json
import logging

import pytest

from tagplatform.capabilities.llm.mock import MockLLMClient
from tagplatform.capabilities.prompts.templates import (
    DIRECT_CONTENT_HEADER, DIRECT_FORMAT, DIRECT_GOAL, DIRECT_PROMPT_VERSION,
    DIRECT_RETRY_HEAD, DIRECT_RETRY_TAIL, DIRECT_STAND, DIRECT_STAND_HEADER)
from tagplatform.services.generation import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed.direct_select import (
    TRACE_DIR, direct_select, eligible_tags)
from tagplatform.services.generation.closed.parse import (
    LLMParseError, build_name_index, parse_direct_output)
from tagplatform.services.generation.closed.run_config import ClosedRunConfig
from tagplatform.services.generation.closed.scorer import relevance_material
from tagplatform.services.generation.trace import ProduceTrace
from tagplatform.services.tags.library import (
    DIR_STATIC, SCOPE_CONTENT, Directory, TagDef, TagLibrary)
from tests.eval_fixture import _eval_library
from tests.test_closed_scorer import _FlakyLLM, _content

IDS = [str(i) for i in range(1, 13)]


def _body(ids, reason="依据"):
    """直选输出的合规体：每个 id 一个元素，reason 同文。"""
    return json.dumps(
        {"tags": [{"tag_id": i, "reason": reason} for i in ids]},
        ensure_ascii=False)


def test_parse_direct_output_keeps_model_order():
    out = parse_direct_output(_body(["3", "1", "2"]), IDS, 3)
    assert [item["tag_id"] for item in out] == ["3", "1", "2"]
    assert out[0]["reason"] == "依据"


def test_parse_direct_output_rejects_wrong_count():
    with pytest.raises(LLMParseError, match="元素数量为 2，应为 3"):
        parse_direct_output(_body(["1", "2"]), IDS, 3)


def test_parse_direct_output_reports_every_violation():
    body = json.dumps({"tags": [
        {"tag_id": "1", "reason": "a"}, {"tag_id": "1", "reason": "b"},
        {"tag_id": "zz", "reason": " "}]})
    with pytest.raises(LLMParseError) as exc:
        parse_direct_output(body, IDS, 3)
    message = str(exc.value)
    assert "tag_id 重复: '1'" in message
    assert "第 3 个元素的 tag_id 'zz' 不在标签库" in message
    assert "第 3 个元素的 reason 为空" in message


def test_parse_direct_output_backfills_name_and_alias():  # Review Focus 1
    index = build_name_index([
        ("10", "19th century", ("十九世纪",)), ("11", "Crime", ()),
        ("12", "crime fiction", ())])
    out = parse_direct_output(
        _body(["19th century", "crime", "1"]), ["1", "10", "11", "12"], 3, index)
    assert [item["tag_id"] for item in out] == ["10", "11", "1"]


def test_parse_direct_output_ambiguous_name_not_backfilled():  # Review Focus 2
    index = build_name_index([("1", "dup", ()), ("2", "dup", ())])
    with pytest.raises(LLMParseError, match="'dup' 不在标签库"):
        parse_direct_output(_body(["dup", "3", "4"]), ["1", "2", "3", "4"], 3,
                            index)


def test_parse_direct_output_accepts_int_ids_and_fence():
    raw = json.dumps({"tags": [{"tag_id": 1, "reason": "r"},
                               {"tag_id": 2, "reason": "r"},
                               {"tag_id": 3, "reason": "r"}]})
    out = parse_direct_output(f"```json\n{raw}\n```", IDS, 3)
    assert [item["tag_id"] for item in out] == ["1", "2", "3"]


def test_parse_direct_output_strips_tag_id_whitespace():
    """模型偶尔输出带空白的 id（" 10 "）——去空白后命中候选，不烧重试。"""
    out = parse_direct_output(_body([" 1 ", " 2", "3 "]), IDS, 3)
    assert [item["tag_id"] for item in out] == ["1", "2", "3"]


def test_parse_direct_output_rejects_bool_tag_id():
    body = json.dumps({"tags": [{"tag_id": True, "reason": "r"},
                                {"tag_id": 2, "reason": "r"},
                                {"tag_id": 3, "reason": "r"}]})
    with pytest.raises(LLMParseError, match="布尔|bool|不是字符串或整数"):
        parse_direct_output(body, IDS, 3)


def test_parse_direct_output_backfill_collision_is_duplicate():
    """回填后的 id 与另一元素直写的 id 撞车 → 按重复报，两个元素都不算数。"""
    index = build_name_index([("10", "19th century", ())])
    body = json.dumps({"tags": [{"tag_id": "19th century", "reason": "r"},
                                {"tag_id": "10", "reason": "r"},
                                {"tag_id": 3, "reason": "r"}]})
    with pytest.raises(LLMParseError, match="tag_id 重复: '10'"):
        parse_direct_output(body, ["10", "3"], 3, index)


def test_parse_direct_output_drops_extra_element_keys():
    """元素上模型多写的键不透出——产出只有 tag_id 与 reason 两键。"""
    body = json.dumps({"tags": [
        {"tag_id": 1, "reason": "r", "score": 4, "confidence": 0.9},
        {"tag_id": 2, "reason": "r", "thought": "多余"},
        {"tag_id": 3, "reason": "r"}]})
    out = parse_direct_output(body, IDS, 3)
    assert out == [{"tag_id": "1", "reason": "r"},
                   {"tag_id": "2", "reason": "r"},
                   {"tag_id": "3", "reason": "r"}]


def test_parse_direct_output_rejects_extra_top_level_key():
    with pytest.raises(LLMParseError):
        parse_direct_output('{"tags": [], "thought": "x"}', IDS, 3)


def test_direct_format_unescapes_braces_and_k():
    text = DIRECT_FORMAT.format(k=10)
    assert ('{"tags": [{"tag_id": "529", "reason": "一句话说明依据"}, ...]}'
            in text)
    assert "恰好包含 10 个元素" in text and "{k}" not in text
    assert DIRECT_PROMPT_VERSION == "direct-1"


def _direct_prompt(tags_block, material, k):
    """按设计稿的节序手拼直选提示词（不经 direct_select——只测 mock 分流本身）。"""
    return "\n\n".join([
        "# 目标\n" + DIRECT_GOAL.format(k=k),
        DIRECT_STAND_HEADER + "\n" + DIRECT_STAND.format(k=k),
        "# 标签列表\n" + tags_block,
        DIRECT_CONTENT_HEADER + "\n" + material,
        "# 输出要求\n" + DIRECT_FORMAT.format(k=k)])


_MATERIAL = ("- scene_001 [120000-180000] 两名人物在仓库中争执\n"
             "  台词：角色A（愤怒）：你为什么要背叛我？\n"
             "- scene_002 [200000-260000] 角色A独自在雨夜街头徘徊\n")
_BLOCK = ("- tag_id：101 标签名称：happy\n  标签描述：快乐\n"
          "- tag_id：102 标签名称：sad\n  标签描述：悲伤\n"
          "- tag_id：103 标签名称：tense\n  标签描述：紧张\n")


def test_mock_direct_output_picks_k_and_cites_scene():
    text = _direct_prompt(_BLOCK, _MATERIAL, 2)
    out = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    items = json.loads(out.content)["tags"]
    assert len(items) == 2 and {i["tag_id"] for i in items} <= {"101", "102", "103"}
    assert all("scene_00" in i["reason"] for i in items)
    assert parse_direct_output(out.content, ["101", "102", "103"], 2) == items


def test_mock_direct_output_deterministic():
    text = _direct_prompt(_BLOCK, _MATERIAL, 2)
    first = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    again = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    assert first.content == again.content


def test_mock_direct_headers_match_templates():
    """手抄节头的漂移锁（沿 _SCORER_MODALITY_LEGS 先例）。"""
    from tagplatform.capabilities.llm import mock
    assert mock._DIRECT_STAND_HEADER == DIRECT_STAND_HEADER
    assert mock._DIRECT_CONTENT_HEADER == DIRECT_CONTENT_HEADER


# ---- 补充用例：解析异常路径与回填日志、重试提示格式、Mock 直选哈希
# 排序与无场景形态 ----

def test_parse_direct_output_rejects_duplicate_key():
    with pytest.raises(LLMParseError, match="重复键"):
        parse_direct_output(
            '{"tags": [], "tags": []}', IDS, 0)


def test_parse_direct_output_reports_malformed_elements():
    """元素形态偏离（非对象/缺键/类型错）同样是 LLMParseError，不是
    AttributeError/TypeError——上层按 LLMParseError 走重试。"""
    body = json.dumps({"tags": [
        ["1", "r"], {"reason": "r"}, {"tag_id": None, "reason": "r"},
        {"tag_id": 1, "reason": 5}]})
    with pytest.raises(LLMParseError) as exc:
        parse_direct_output(body, ["1", "2"], 4)
    message = str(exc.value)
    assert "第 1 个元素非法：不是对象（list）" in message
    assert "第 2 个元素非法：缺少 tag_id 键" in message
    assert "第 3 个元素非法：tag_id 不是字符串或整数（NoneType）" in message
    assert "第 4 个元素非法：reason 不是字符串（int）" in message


def test_build_name_index_normalizes_keys():
    """键 = 去首尾空白 + 连续空白折叠 + casefold；空白名称不收录；一个键
    对应多个 tag_id 时不收录（同一标签的名称与别名同键不受影响）。"""
    index = build_name_index([
        ("1", "Film  Noir", (" 黑色\n电影 ", "")),
        ("2", "film noir", ()),
        ("3", "Crime", ("crime", "犯罪"))])
    assert index == {"黑色 电影": "1", "crime": "3", "犯罪": "3"}


def test_parse_direct_output_logs_backfill_count(caplog):
    index = build_name_index([("10", "19th century", ()), ("11", "Crime", ())])
    logger_name = "tagplatform.services.generation.closed.parse"
    with caplog.at_level(logging.INFO, logger=logger_name):
        parse_direct_output(
            _body(["19th century", "crime", "1"]), ["1", "10", "11"], 3, index)
        parse_direct_output(_body(["1", "10", "11"]), ["1", "10", "11"], 3, index)
    records = [r for r in caplog.records
               if r.name == logger_name and r.levelno == logging.INFO]
    assert len(records) == 1 and "2 个" in records[0].getMessage()


def test_direct_retry_tail_formats_k():
    text = DIRECT_RETRY_TAIL.format(k=10)
    assert "tags 恰好包含 10 个元素" in text and "{k}" not in text
    # 尾段以句号起头：拼在上一次的错误消息之后读作「…应为 3。请重新输出：…」
    assert ("元素数量为 2，应为 3" + DIRECT_RETRY_TAIL.format(k=3)
            ).startswith("元素数量为 2，应为 3。请重新输出：")


def test_mock_direct_output_ranks_by_hash():
    """选取规则钉住：按 _hash_unit(f"direct|{run_id}|{tag_id}") 升序取前
    K 个——输出顺序即 mock 的「相关程度从高到低」。"""
    from tagplatform.capabilities.llm.mock import _hash_unit
    text = _direct_prompt(_BLOCK, _MATERIAL, 2)
    out = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    picked = [i["tag_id"] for i in json.loads(out.content)["tags"]]
    expected = sorted(["101", "102", "103"],
                      key=lambda t: _hash_unit(f"direct|r1|{t}"))[:2]
    assert picked == expected


def test_mock_direct_output_without_scene_omits_parenthesis():
    text = _direct_prompt(_BLOCK, "- 人物：角色A\n", 3)
    out = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    items = json.loads(out.content)["tags"]
    assert len(items) == 3
    assert all(i["reason"] == f"mock 直选理由：{i['tag_id']}" for i in items)
    assert parse_direct_output(out.content, ["101", "102", "103"], 3) == items


# ---- Task 2：直选模块 direct_select（组装提示词 → 调用 → 解析重试 → 映射产出） ----

_DIRECT_DIRS = [
    {"dir_id": "d_static", "parent_id": None, "level": 1, "dir_name": "题材",
     "dir_type": "dir_static", "applicable_scope": "content",
     "description": "作品讲述的故事类型", "aliases": []},
    {"dir_id": "d_dyn", "parent_id": None, "level": 1, "dir_name": "叙事手法",
     "dir_type": "dir_dynamic", "applicable_scope": "content",
     "description": "讲故事的方式", "aliases": []},
    {"dir_id": "d_asset", "parent_id": None, "level": 1, "dir_name": "技术规格",
     "dir_type": "dir_asset", "applicable_scope": "content",
     "description": "素材的规格信息", "aliases": []},
    {"dir_id": "d_online", "parent_id": None, "level": 1, "dir_name": "获奖情况",
     "dir_type": "dir_online", "applicable_scope": "content",
     "description": "联网检索的奖项", "aliases": []},
]


def _tag(tag_id, dir_id, tag_name):
    return {"tag_id": tag_id, "dir_id": dir_id, "tag_name": tag_name,
            "tag_type": "val_fixed", "description": f"{tag_name}的描述",
            "status": "active"}


def _library(only_asset_and_online=False):
    """迷你库：四个一级内容级目录各含一个标签——d_static（dir_static，
    标签 t1）、d_dyn（dir_dynamic，标签 t2）、d_asset（dir_asset，标签
    a1）、d_online（dir_online，标签 o1）；参数为真时只含后两个目录。
    库序（标签块与可选标签的顺序）= 下面的列出序。"""
    tags = [_tag("t1", "d_static", "悬疑"), _tag("t2", "d_dyn", "反转"),
            _tag("a1", "d_asset", "1080p"), _tag("o1", "d_online", "金鸡奖")]
    dirs = _DIRECT_DIRS
    if only_asset_and_online:
        dirs, tags = dirs[2:], tags[2:]
    return _eval_library(dirs=dirs, tags=tags)


def _spec(library, input_modalities=None, dir_ids=None):
    """直选模块测试 spec：test_closed_scorer 的双场景内容（scene_001 带
    台词）+ 给定标签库、输入档位与目录范围（None = 全库）。"""
    return GenerationSpec(
        task_id="t", asset_id="a1", content=_content(),
        policy=GenerationPolicy(dir_ids=dir_ids or []), prompt_text="",
        run_id="r", library=library, input_modalities=input_modalities)


# 直选的 run 级配置：K=2；strategy="direct" 是生产器入口分派到直选的
# 开关（direct_select 本身只读 max_tags，不看 strategy）
_CFG = ClosedRunConfig(strategy="direct", max_tags=2)


def test_eligible_tags_excludes_asset_and_online_dirs():
    assert [t.tag_id for t in eligible_tags(_library(), None)] == ["t1", "t2"]


def test_eligible_tags_follows_dir_scope():
    assert [t.tag_id for t in eligible_tags(_library(), ["d_dyn"])] == ["t2"]


def test_direct_select_maps_produced_tags():
    reason = "scene_001 中的争执展现反转"
    stub = _FlakyLLM([_body(["t2", "t1"], reason=reason)])
    trace = ProduceTrace()
    produced = direct_select(_spec(_library()), _CFG, stub, trace)
    assert [(p.tag_id, p.relevance_score, p.confidence) for p in produced] == [
        ("t2", 1.0, None), ("t1", 1.0, None)]
    assert produced[0].target_type == "content" and produced[0].target_id == "a1"
    assert produced[0].dir_id == "d_dyn"
    assert produced[0].applicability_reason == reason
    assert produced[0].generation_reason == reason
    assert [e.scene_id for e in produced[0].evidence] == ["scene_001"]
    prompt = stub.requests[0][0]["content"]
    assert "- tag_id：t2 标签名称：反转" in prompt
    assert "1080p" not in prompt and "金鸡奖" not in prompt
    assert (prompt.index("# 标签列表") < prompt.index("# 影视内容")
            < prompt.index("# 输出要求"))
    snapshot = trace.snapshot()
    assert {c["tag_id"]: c["outcome"] for c in snapshot["candidates"]} == {
        "t1": "kept", "t2": "kept"}
    assert all(c["recall"] is None and c["applicability"] is None
               for c in snapshot["candidates"])
    assert snapshot["batches"] == [
        {"dir_id": TRACE_DIR, "batch": 0, "n": 2, "parse_retried": False}]
    assert snapshot["max_tags"] == 2


def test_direct_select_retry_hint_names_violation():
    stub = _FlakyLLM([_body(["t2", "zz"]), _body(["t2", "t1"])])
    trace = ProduceTrace()
    direct_select(_spec(_library()), _CFG, stub, trace)
    assert len(stub.requests) == 2
    retry_prompt = stub.requests[1][0]["content"]
    assert DIRECT_RETRY_HEAD in retry_prompt
    assert "第 2 个元素的 tag_id 'zz' 不在标签库" in retry_prompt
    assert trace.snapshot()["batches"][0]["parse_retried"] is True


def test_direct_select_fails_loud_after_three_attempts():
    stub = _FlakyLLM(["坏输出", "坏输出", "坏输出"])
    with pytest.raises(LLMParseError):
        direct_select(_spec(_library()), _CFG, stub, None)
    assert len(stub.requests) == 3


def test_direct_select_transmission_failure_raises():
    stub = _FlakyLLM([None])
    with pytest.raises(RuntimeError, match="LLM 调用失败"):
        direct_select(_spec(_library()), _CFG, stub, None)
    assert len(stub.requests) == 1


def test_direct_select_zero_k_makes_no_call():
    stub = _FlakyLLM([])
    assert direct_select(
        _spec(_library()), ClosedRunConfig(max_tags=0),
        stub, None) == []
    assert stub.requests == []


def test_direct_select_k_over_eligible_raises():
    with pytest.raises(ValueError, match="超过可选标签数"):
        direct_select(_spec(_library()),
                      ClosedRunConfig(max_tags=3),
                      _FlakyLLM([]), None)


def test_direct_select_empty_eligible_raises():
    library = _library(only_asset_and_online=True)
    with pytest.raises(ValueError, match="候选标签为空"):
        direct_select(_spec(library), _CFG, _FlakyLLM([]), None)


def test_direct_select_dialogue_follows_input_tier():
    stub = _FlakyLLM([_body(["t1", "t2"]), _body(["t1", "t2"])])
    direct_select(_spec(_library(), frozenset({"plot"})), _CFG, stub, None)
    assert "台词：" not in stub.requests[0][0]["content"]
    direct_select(_spec(_library()), _CFG, stub, None)
    assert "台词：" in stub.requests[1][0]["content"]


def test_direct_select_with_mock_llm():
    produced = direct_select(_spec(_library()), _CFG, MockLLMClient(), None)
    assert len(produced) == 2 and {p.tag_id for p in produced} == {"t1", "t2"}


# ---- 补充用例：候选资格边界、提示词布局与目录分组、trace 留痕、重试
# 细节与产出边界 ----

def test_eligible_tags_excludes_scene_and_character_scoped_dirs():
    """场景级目录的 dir_static 标签与角色级目录的 dir_dynamic 标签不进
    候选：直选产出影片级标签，而管线按目录粒度挂载，直选不能把场景级/
    角色级标签挑出来再挂到影片级。内容级目录的标签照常保留（库序）。"""
    dirs = [
        _DIRECT_DIRS[0],  # d_static：内容级
        {"dir_id": "d_scene", "parent_id": None, "level": 1,
         "dir_name": "场景氛围", "dir_type": "dir_static",
         "applicable_scope": "scene", "description": "", "aliases": []},
        {"dir_id": "d_char", "parent_id": None, "level": 1,
         "dir_name": "角色性格", "dir_type": "dir_dynamic",
         "applicable_scope": "character", "description": "", "aliases": []},
    ]
    library = _eval_library(dirs=dirs, tags=[
        _tag("s1", "d_scene", "紧张"), _tag("t1", "d_static", "悬疑"),
        _tag("c1", "d_char", "勇敢")])
    assert [t.tag_id for t in eligible_tags(library, None)] == ["t1"]


def test_eligible_tags_excludes_deprecated_and_placeholder_tags():
    """已废弃（status 为 deprecated）与占位名（模板填写说明）的标签不进
    候选，与管线向量索引的过滤同口径（library._build_library_index）。
    xlsx 夹具没有状态列，这里直接建内存库。"""
    library = TagLibrary(
        dirs=[Directory(dir_id="d_static", dir_name="题材", dir_type=DIR_STATIC,
                        applicable_scope=SCOPE_CONTENT)],
        tags=[
            TagDef(tag_id="t2", dir_id="d_static", tag_name="反转"),
            TagDef(tag_id="t1", dir_id="d_static", tag_name="悬疑"),
            TagDef(tag_id="t3", dir_id="d_static", tag_name="旧悬疑",
                   status="deprecated"),
            TagDef(tag_id="t4", dir_id="d_static", tag_name="按 YYYY-MM-DD 填写"),
        ])
    assert [t.tag_id for t in eligible_tags(library, None)] == ["t2", "t1"]


def test_direct_select_prompt_has_five_sections_in_layout():
    """提示词布局：五节各以节头独占一行起头、节间恰空一行；{k} 与 JSON
    示例花括号由同一次 format 渲染（不残留 {k}、不漏出双写花括号）；
    不含评分腿节头（MockLLM 分流的互斥锚）。"""
    stub = _FlakyLLM([_body(["t1", "t2"])])
    direct_select(_spec(_library()), _CFG, stub, None)
    prompt = stub.requests[0][0]["content"]
    assert prompt.startswith("\n\n".join([
        "# 目标\n" + DIRECT_GOAL.format(k=2),
        DIRECT_STAND_HEADER + "\n" + DIRECT_STAND.format(k=2),
        "# 标签列表"]) + "\n")
    assert prompt.endswith(
        "\n\n" + DIRECT_CONTENT_HEADER + "\n"
        + relevance_material(_spec(_library()))
        + "\n\n# 输出要求\n" + DIRECT_FORMAT.format(k=2))
    assert "{k}" not in prompt
    assert ('{"tags": [{"tag_id": "529", "reason": "一句话说明依据"}, ...]}'
            in prompt)
    assert "# 评分标准" not in prompt and "# 输入数据" not in prompt


def test_direct_select_groups_tags_by_directory_in_first_seen_order():
    """标签块按目录分组：目录顺序 = 标签里首次出现的顺序（既不是目录
    表序，也不是目录 id 序），目录头带名称与描述，组内保持库序。"""
    # 目录表序故意把 d_dyn 排在 d_static 之前——按目录表序或按目录 id 排序
    # 都会得到「叙事手法」在前，与首次出现序相反
    dirs = [_DIRECT_DIRS[1], _DIRECT_DIRS[0], *_DIRECT_DIRS[2:]]
    library = _eval_library(dirs=dirs, tags=[
        _tag("t1", "d_static", "悬疑"), _tag("t2", "d_dyn", "反转"),
        _tag("t3", "d_dyn", "伏笔"), _tag("a1", "d_asset", "1080p")])
    stub = _FlakyLLM([_body(["t1", "t2"]), _body(["t1", "t2"])])
    direct_select(_spec(library), _CFG, stub, None)
    prompt = stub.requests[0][0]["content"]
    block = prompt[prompt.index("# 标签列表"):prompt.index("# 影视内容")]
    positions = [block.index(marker) for marker in (
        "目录：题材", "- tag_id：t1 ", "目录：叙事手法", "- tag_id：t2 ",
        "- tag_id：t3 ")]
    assert all(before < after
               for before, after in zip(positions, positions[1:]))
    assert "目录描述：讲故事的方式" in block
    assert "- tag_id：t3 标签名称：伏笔\n  标签描述：伏笔的描述" in block
    assert "1080p" not in block


def test_direct_select_registers_all_eligible_and_leaves_rest_unmentioned():
    """全部可选标签入册（recall 为空、batch=0）；未选中的保持
    unmentioned（漏检诊断归「未提及」而非「未召回」）；批次 n = K。"""
    stub = _FlakyLLM([_body(["t2"])])
    trace = ProduceTrace()
    produced = direct_select(_spec(_library()), ClosedRunConfig(max_tags=1),
                             stub, trace)
    assert [p.tag_id for p in produced] == ["t2"]
    snapshot = trace.snapshot()
    rows = {c["tag_id"]: c for c in snapshot["candidates"]}
    assert rows["t2"]["outcome"] == "kept" and rows["t2"]["sf"] == 1.0
    assert rows["t1"]["outcome"] == "unmentioned"
    assert rows["t1"]["sf"] is None and rows["t1"]["recall"] is None
    assert rows["t1"]["batch"] == 0
    assert snapshot["batches"] == [
        {"dir_id": TRACE_DIR, "batch": 0, "n": 1, "parse_retried": False}]
    assert snapshot["max_tags"] == 1


def test_direct_select_backfills_tag_name_written_as_tag_id():
    """模型把标签名写进 tag_id（试打 7 次里 2 次）：按可选标签的名称
    索引回填，不触发重试。"""
    stub = _FlakyLLM([_body(["反转", "悬疑"])])
    produced = direct_select(_spec(_library()), _CFG, stub, None)
    assert [p.tag_id for p in produced] == ["t2", "t1"]
    assert len(stub.requests) == 1


def test_direct_select_retry_prompt_splices_error_verbatim():
    """重试提示 = 原提示词 + HEAD + 上次错误消息 + TAIL；错误消息原样
    拼接、不过 str.format（模型写进 tag_id 的 {k} 不被当成占位符）。"""
    stub = _FlakyLLM([_body(["{k}", "t1"]), _body(["t1", "t2"])])
    direct_select(_spec(_library()), _CFG, stub, None)
    original = stub.requests[0][0]["content"]
    retry = stub.requests[1][0]["content"]
    assert retry.startswith(original + DIRECT_RETRY_HEAD)
    assert "第 1 个元素的 tag_id '{k}' 不在标签库" in retry
    assert retry.endswith(DIRECT_RETRY_TAIL.format(k=2))


def test_direct_select_each_retry_names_latest_violation():
    """每次重试带的是上一次（不是第一次）的违规点；trace 只留最终成功
    那份原始输出。"""
    good = _body(["t1", "t2"])
    stub = _FlakyLLM([_body(["t2"]), _body(["t2", "t2"]), good])
    trace = ProduceTrace()
    direct_select(_spec(_library()), _CFG, stub, trace)
    assert len(stub.requests) == 3
    second = stub.requests[1][0]["content"]
    third = stub.requests[2][0]["content"]
    assert "元素数量为 1，应为 2" in second
    assert "tag_id 重复: 't2'" in third
    assert "元素数量为 1，应为 2" not in third
    assert trace.raw_rows() == [
        {"dir_id": TRACE_DIR, "batch": 0, "n": 2, "parse_retried": True,
         "content": good}]


def test_direct_select_negative_k_clamped_to_zero():
    stub = _FlakyLLM([])
    assert direct_select(
        _spec(_library()), ClosedRunConfig(max_tags=-1), stub, None) == []
    assert stub.requests == []


def test_direct_select_produced_tag_fields_without_scene_reference():
    """理由不引场景 → evidence 为空列表；标签名与目录取自标签库，
    evidence_scores 为空，不设候选描述。"""
    stub = _FlakyLLM([_body(["t1"], reason="全片基调悬疑")])
    produced = direct_select(_spec(_library()), ClosedRunConfig(max_tags=1),
                             stub, None)
    assert len(produced) == 1
    assert produced[0].evidence == []
    assert produced[0].origin == "catalog" and produced[0].tag_name == "悬疑"
    assert produced[0].dir_id == "d_static"
    assert produced[0].evidence_scores is None
    assert (produced[0].candidate_type is None
            and produced[0].candidate_description is None)


# ---- 策略分派（ClosedTagProducer.produce 入口按 ClosedRunConfig.strategy 分派） ----

class _NoCallEmbedder:
    def embed(self, *args, **kwargs):
        raise AssertionError("整库直选不应调用嵌入模型")


def test_producer_dispatches_direct_without_embedder():
    from tagplatform.services.generation.closed.producer import ClosedTagProducer
    spec = _spec(_library())
    spec.closed_config = _CFG
    produced = ClosedTagProducer().produce(
        spec, MockLLMClient(), _NoCallEmbedder(), trace=None)
    assert len(produced) == 2


def test_producer_direct_prompt_version():
    from tagplatform.services.generation.closed.producer import ClosedTagProducer
    assert ClosedTagProducer().direct_prompt_version == DIRECT_PROMPT_VERSION


# ---- 补充用例：生产器入口分派的产出与 direct_select 直调同形 ----

def test_producer_direct_dispatch_maps_produced_like_direct_select():
    """经生产器入口分派的产出与 direct_select 同形：分数恒 1.0、挂内容级、
    K 取 cfg.max_tags、只含可选标签（资产类/联网类目录的标签不在其中）；
    trace 由入口原样透传——可选标签全部入册，选中的记 kept、其余保持
    unmentioned。"""
    from tagplatform.services.generation.closed.producer import ClosedTagProducer
    spec = _spec(_library())
    spec.closed_config = ClosedRunConfig(strategy="direct", max_tags=1)
    trace = ProduceTrace()
    produced = ClosedTagProducer().produce(
        spec, MockLLMClient(), _NoCallEmbedder(), trace=trace)
    assert len(produced) == 1
    assert produced[0].tag_id in {"t1", "t2"}
    assert (produced[0].relevance_score == 1.0
            and produced[0].confidence is None
            and produced[0].target_type == "content"
            and produced[0].target_id == "a1")
    snapshot = trace.snapshot()
    assert [c["tag_id"] for c in snapshot["candidates"]] == ["t1", "t2"]
    assert {c["outcome"] for c in snapshot["candidates"]} == {
        "kept", "unmentioned"}
