"""judge 评分协议：统一三维标准（relevance/semantics/value_scores）、三方向加权与重试兜底。

契约：
- relevance / semantics 允许显式 null（分别对应缺少影片材料、缺少释义）；
- value_scores 必须含 presentation / search / recommendation 三个 0-4 整数，
  不接受 null、漏字段或非法值；
- 协议错误抛 MTGParseError（带同批合格判决），由 judge_candidates 重试；
- judge_candidates 按候选所属标签种类（content/scene/character）与权重表确定性
  聚合保留两位小数的 value 总分；
- 目录匹配度已融合进 semantics，不再使用独立 dir_fits 协议；
- 每次原始响应进 trace，供审计落盘。
"""

import json

import pytest

from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.services.generation.open.mtg.judge import JudgeError, judge_candidates
from tagplatform.services.generation.open.mtg.parse import MTGParseError, parse_judge_items


def _verdict(tag="冷峻压抑", **overrides):
    row = {
        "tag": tag,
        "relevance": 3,
        "semantics": 3,
        "value_scores": {"presentation": 2, "search": 2, "recommendation": 2},
        "confidence": 0.8,
        "scenes": ["scene_001"],
        "quote": "原文摘录",
        "reason": "桩判定",
    }
    row.update(overrides)
    return row


def _text(*rows):
    return json.dumps(list(rows), ensure_ascii=False)


def _labels(messages):
    content = messages[1]["content"].rsplit("## 待评估标签\n", 1)[1]
    return json.JSONDecoder().raw_decode(content)[0]


class _ScriptedJudge:
    """按调用序返回预置响应的 judge 桩。"""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0
        self.messages = []

    def complete(self, messages, run_id):
        index = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        self.messages.append(messages)
        return LLMResponse(content=self.responses[index], usage={}, raw={}, ok=True)


def test_judge_routes_web_candidates_to_separate_prompt(content_fixture):
    from tagplatform.capabilities.prompts.open_review import (
        REVIEW_PROMPT, WEB_MEME_REVIEW_PROMPT, WEB_MEME_REVIEW_PROMPT_VERSION,
    )

    regular = _ScriptedJudge(_text(_verdict("被人跟踪", id="scene-1")))
    web = _ScriptedJudge(_text(_verdict("替罪羊", id="web-1", web_usage_supported=True)))
    trace = {}
    result = judge_candidates(
        regular, content_fixture, [
            {"tag": "替罪羊", "desc": "被诬陷并替人担责", "candidate_id": "web-1",
             "web_meme": {"category": "generic", "usage_claim": "被人冤枉"}},
            {"tag": "被人跟踪", "desc": "有人暗中跟踪", "candidate_id": "scene-1"},
        ], run_id="r", trace=trace, web_meme_client=web,
    )
    assert set(result) == {"scene-1", "web-1"}
    assert regular.messages[0][0]["content"] == REVIEW_PROMPT
    assert web.messages[0][0]["content"] == WEB_MEME_REVIEW_PROMPT
    assert [row["id"] for row in _labels(regular.messages[0])] == ["scene-1"]
    assert [row["id"] for row in _labels(web.messages[0])] == ["web-1"]
    assert content_fixture.asset.title in web.messages[0][1]["content"]
    assert result["web-1"]["web_usage_supported"] is True
    assert [call.get("prompt_version") for call in trace["raw"]] == [None, WEB_MEME_REVIEW_PROMPT_VERSION]


# ---- 解析层：显式 null / 漏字段 / 非法值 ----


def test_explicit_null_is_allowed_for_relevance_and_semantics():
    items = parse_judge_items(_text(_verdict(relevance=None, semantics=None)))
    assert items[0]["relevance"] is None
    assert items[0]["semantics"] is None
    assert items[0]["value_scores"] == {"presentation": 2, "search": 2, "recommendation": 2}
    assert "dir_fits" not in items[0]


def test_value_scores_accepts_chinese_keys_and_value_object_fallback():
    items = parse_judge_items(_text({
        "tag": "硬科幻",
        "relevance": 4,
        "semantics": 4,
        "value": {"内容呈现": 3, "内容搜索": 4, "内容推荐": 1},
        "confidence": 0.9,
        "scenes": ["scene_001"],
        "quote": "原文摘录",
        "reason": "中文键兼容",
    }))
    assert items[0]["value_scores"] == {"presentation": 3, "search": 4, "recommendation": 1}


def test_judge_keeps_each_reason_and_computes_score_decision(content_fixture):
    directions = {
        "presentation": {"score": 3, "reason": "词名传达明确桥段"},
        "search": {"score": 2, "reason": "搜索分类较宽"},
        "recommendation": {"score": 1, "reason": "只隐含观看倾向"},
    }
    row = _verdict(relevance={"score": 3, "reason": "主角从暗门逃出"},
                   semantics={"score": 3, "reason": "名称与定义边界一致"},
                   value_scores=directions, **{"pass": False})
    client = _ScriptedJudge(_text(row))
    verdict = judge_candidates(client, content_fixture,
                               [{"tag": row["tag"], "desc": "通用释义"}], run_id="r")[row["tag"]]
    assert verdict["score_pass"] is True
    assert verdict["reason"] == "主角从暗门逃出"
    assert verdict["semantics_reason"] == "名称与定义边界一致"
    assert verdict["value_reasons"] == {key: detail["reason"] for key, detail in directions.items()}


@pytest.mark.parametrize("row", [
    _verdict(value_scores=None),
    {key: value for key, value in _verdict().items() if key != "value_scores"},
    _verdict(value_scores={"presentation": None, "search": 2, "recommendation": 2}),
    _verdict(value_scores={"presentation": 2, "search": 2}),
    _verdict(value_scores={"presentation": True, "search": 2, "recommendation": 2}),
    _verdict(value_scores={"presentation": 5, "search": 2, "recommendation": 2}),
    _verdict(value_scores={"presentation": "3", "search": 2, "recommendation": 2}),
])
def test_value_scores_protocol_violations_raise(row):
    with pytest.raises(MTGParseError):
        parse_judge_items(_text(row))


def test_missing_material_axis_is_protocol_error_not_null():
    row = {key: value for key, value in _verdict().items() if key != "relevance"}
    with pytest.raises(MTGParseError, match="漏字段"):
        parse_judge_items(_text(row))


def test_protocol_error_carries_the_valid_verdicts():
    text = _text(_verdict(tag="合格标签"), _verdict(tag="坏标签", value_scores=None))
    with pytest.raises(MTGParseError) as excinfo:
        parse_judge_items(text)
    assert [item["tag"] for item in excinfo.value.items] == ["合格标签"]

    with pytest.raises(MTGParseError) as empty_exc:
        parse_judge_items(_text(_verdict(value_scores=None)))
    assert empty_exc.value.items == []


# ---- 调用层：权重聚合、重试、兜底、原始响应 ----


def test_value_aggregation_uses_tag_kind_weights(content_fixture):
    scores = {"presentation": 4, "search": 2, "recommendation": 0}
    dirs = [
        {"dir_id": "d_content", "path": "题材", "scope": "content"},
        {"dir_id": "d_scene", "path": "名场面", "scope": "scene"},
        {"dir_id": "d_char", "path": "人物", "scope": "character"},
    ]
    candidates = [
        {"tag": "硬科幻", "candidate_id": "c_content", "dir_ids": ["d_content"]},
        {"tag": "雨夜追击", "candidate_id": "c_scene", "dir_ids": ["d_scene"]},
        {"tag": "孤胆英雄", "candidate_id": "c_char", "dir_ids": ["d_char"]},
    ]
    client = _ScriptedJudge(_text(
        _verdict("硬科幻", candidate_id="c_content", value_scores=scores),
        _verdict("雨夜追击", candidate_id="c_scene", value_scores=scores),
        _verdict("孤胆英雄", candidate_id="c_char",
                 value_scores={"presentation": 4, "search": 1, "recommendation": 0}),
    ))
    verdicts = judge_candidates(client, content_fixture, candidates, dirs=dirs, run_id="r")
    # content: 0.30*4 + 0.40*2 + 0.30*0 = 2.0
    assert verdicts["c_content"]["tag_kind"] == "content"
    assert verdicts["c_content"]["value"] == 2.0
    # scene: 0.50*4 + 0.40*2 + 0.10*0 = 2.8
    assert verdicts["c_scene"]["tag_kind"] == "scene"
    assert verdicts["c_scene"]["value"] == 2.8
    # character: 0.55*4 + 0.30*1 + 0.15*0 = 2.5
    assert verdicts["c_char"]["tag_kind"] == "character"
    assert verdicts["c_char"]["value"] == 2.5


def test_batch_null_value_retries_instead_of_zeroing_the_film(content_fixture):
    bad = _text(_verdict(tag="冷峻压抑", value_scores=None),
                _verdict(tag="粗粝写实", value_scores=None))
    good = _text(_verdict(tag="冷峻压抑"), _verdict(tag="粗粝写实"))
    client = _ScriptedJudge(bad, good)
    trace: dict = {}
    candidates = [{"tag": "冷峻压抑"}, {"tag": "粗粝写实"}]
    verdicts = judge_candidates(client, content_fixture, candidates,
                                run_id="r", trace=trace)
    assert client.calls == 2
    assert {tag: row["value"] for tag, row in verdicts.items()} == {
        "冷峻压抑": 2.0, "粗粝写实": 2.0}
    assert [row["content"] for row in trace["raw"]] == [bad, good]
    assert trace["errors"][0]["attempt"] == 0


def test_last_attempt_salvages_valid_verdicts(content_fixture):
    mixed = _text(_verdict(tag="合格标签"), _verdict(tag="坏标签", value_scores=None))
    client = _ScriptedJudge(mixed, mixed)
    trace: dict = {}
    verdicts = judge_candidates(client, content_fixture,
                                [{"tag": "合格标签"}, {"tag": "坏标签"}],
                                run_id="r", trace=trace)
    assert list(verdicts) == ["合格标签"]
    assert trace["salvaged"] == 1
    assert len(trace["raw"]) == 2


def test_two_bad_responses_still_raise(content_fixture):
    client = _ScriptedJudge("不是 JSON", "还不是 JSON")
    with pytest.raises(JudgeError):
        judge_candidates(client, content_fixture, [{"tag": "冷峻压抑"}], run_id="r")


def test_omitted_verdict_retries_only_missing_candidate(content_fixture):
    client = _ScriptedJudge(_text(_verdict()), _text(_verdict("粗粝写实")))
    trace = {}
    verdicts = judge_candidates(client, content_fixture,
                                [{"tag": "冷峻压抑"}, {"tag": "粗粝写实"}],
                                run_id="r", trace=trace)
    assert set(verdicts) == {"冷峻压抑", "粗粝写实"}
    assert "粗粝写实" in trace["errors"][0]["error"]
    assert [(label["id"], label["name"]) for label in _labels(client.messages[1])] == [
        ("t1", "粗粝写实")]


def test_unmatched_responses_cannot_complete_the_task(content_fixture):
    client = _ScriptedJudge(_text(_verdict("冷峻压抑", id="未知ID")))
    with pytest.raises(JudgeError, match="缺少有效判决：冷峻压抑"):
        judge_candidates(client, content_fixture, [{"tag": "冷峻压抑"}], run_id="r")
    assert client.calls == 2


def test_bad_scene_field_retries_without_discarding_the_other_verdict(content_fixture):
    client = _ScriptedJudge(
        _text(_verdict(), _verdict("粗粝写实", scenes=1)),
        _text(_verdict(value_scores=None), _verdict("粗粝写实")),
    )
    verdicts = judge_candidates(client, content_fixture,
                                [{"tag": "冷峻压抑"}, {"tag": "粗粝写实"}], run_id="r")
    assert set(verdicts) == {"冷峻压抑", "粗粝写实"}


# ---- 提示词：目录融入 semantics、带入释义、无 dir_fits ----


def test_judge_prompt_carries_desc_target_dir_and_unified_criteria_without_dir_fits(content_fixture):
    dirs = [{"dir_id": "dir_mood", "path": "内容类标签/情感氛围",
             "scope": "content",
             "description": "描述内容传递给观众的整体情感基调和氛围。"}]
    reason = "屋顶追逐交火\n雨水使主角难以看清对手"
    client = _ScriptedJudge(_text(_verdict(**{"id": "scene-000001"})))
    judge_candidates(
        client, content_fixture,
        [{"tag": "屋顶枪战追逐", "desc": "角色在屋顶展开紧张追逐交火的动作桥段",
          "scope": "scene", "scenes": ["scene_001"],
          "dir_ids": ["dir_mood"], "candidate_id": "scene-000001",
          "reason": reason}],
        dirs=dirs, run_id="r")
    assert _labels(client.messages[0]) == [{
        "id": "scene-000001", "name": "屋顶枪战追逐",
        "desc": "角色在屋顶展开紧张追逐交火的动作桥段", "level": "scene",
        "target_type": "content", "dir_path": dirs[0]["path"],
        "dir_description": dirs[0]["description"], "scene_ids": ["scene_001"],
        "source_reason": reason,
    }]


def test_judge_and_review_send_identical_messages_for_identical_data(content_fixture):
    from tagplatform.schemas.content import Character
    from tagplatform.services.eval.open_review import review_movie_tags

    content_fixture.content.characters = [
        Character(character_id=f"c{i}", name=f"角色{i}", description=f"角色简介{i}")
        for i in range(1, 11)
    ]
    rating = json.dumps({"reviews": [{
        "id": "t0", "relevance": {"score": 3, "reason": "场景有据"},
        "semantics": {"score": 3, "reason": "名称与释义相符"},
        "value_scores": {direction: {"score": 3, "reason": "明确用途"}
                         for direction in ("presentation", "search", "recommendation")},
        "confidence": 0.9, "evidence_scene_ids": ["scene_001"],
    }]}, ensure_ascii=False)
    judge_client = _ScriptedJudge("格式错误", rating)
    review_client = _ScriptedJudge("格式错误", rating)
    dirs = [{"dir_id": "d1", "path": "内容/主题", "description": "主题定义", "scope": "content"}]
    scores = judge_candidates(
        judge_client, content_fixture,
        [{"tag": "示例", "desc": "定义", "scope": "scene", "scenes": ["scene_001"],
          "dir_ids": ["d1"]}], run_id="judge", dirs=dirs, modalities=("script",))
    reviews = review_movie_tags(
        review_client, content_fixture,
        [{"name": "示例", "desc": "定义", "level": "scene", "scene_ids": ["scene_001"],
          "target_type": "content", "dir_path": "内容/主题", "dir_description": "主题定义"}],
        run_id="review", modalities=("script",))
    assert scores["示例"]["score_pass"] is reviews[0]["pass"] is True
    assert judge_client.messages == review_client.messages
    assert "角色10（角色简介10）" in judge_client.messages[0][1]["content"]


def test_candidate_ids_keep_same_name_verdicts_separate_across_batches(
        content_fixture, monkeypatch):
    from tagplatform.services.generation.open.mtg import judge

    from tagplatform.services.tags import open_scoring

    monkeypatch.setattr(open_scoring, "OPEN_SCORING_BATCH_SIZE", 2)
    same_name = "宿命循环"
    candidates = [
        {"tag": same_name, "candidate_id": f"c{i}", "dir_ids": [f"d{i}"]}
        for i in range(3)
    ]
    dirs = [{"dir_id": f"d{i}", "path": f"d{i}", "scope": "content"} for i in range(3)]
    client = _ScriptedJudge(
        _text(_verdict(same_name, id="c1",
                       value_scores={"presentation": 4, "search": 4, "recommendation": 4}),
              _verdict(same_name,
                       value_scores={"presentation": 2, "search": 2, "recommendation": 2})),
        _text(_verdict(same_name, id="c0",
                       value_scores={"presentation": 3, "search": 3, "recommendation": 3})),
        _text(_verdict(same_name, id="c2",
                       value_scores={"presentation": 2, "search": 2, "recommendation": 2})),
    )
    trace = {}
    verdicts = judge_candidates(client, content_fixture, candidates,
                                dirs=dirs, run_id="r", trace=trace)
    assert {key: row["value"] for key, row in verdicts.items()} == {
        "c0": 3.0, "c1": 4.0, "c2": 2.0,
    }
    assert [row["attempt"] for row in trace["raw"]] == [0, 1, 2]
    assert [label["id"] for label in _labels(client.messages[1])] == ["c0"]
