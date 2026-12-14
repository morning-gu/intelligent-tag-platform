import json

import pytest

from tagplatform.services.tags.open_scoring import (
    ScoringItem, batch_by_unique_tag, build_open_scoring_messages, parse_reviews,
)

ITEM = ScoringItem("internal", "短词", "释义", "content", "方向/路径", "定义")
IDS = {"s_01", "s_010", "s_2"}


def review(tag="短词", relevance=4, semantics=4, values=(4, 3, 2), ids=("s_2",), reason="见s_01和s_010"):
    return dict(tag=tag, relevance=dict(score=relevance, reason=reason),
                semantics=dict(score=semantics, reason="依据"),
                value_scores={d: dict(score=v, reason="理由") for d, v in
                              zip(("presentation", "search", "recommendation"), values)},
                confidence=0.9, evidence_scene_ids=ids)


def parse(*rows, items=(ITEM,)):
    return parse_reviews(json.dumps({"reviews": rows}), items, IDS)


def test_evidence_and_mapping():
    other = ScoringItem("two", "短词扩展", "释义", "scene", None, None)
    dup = ScoringItem("three", "短 词", "释义", "scene", None, None)
    assert batch_by_unique_tag([ITEM, dup, other], lambda i: i.tag) == [[ITEM, other], [dup]]
    assert "internal" not in str(build_open_scoring_messages("材料", [ITEM]))
    result = parse(review(other.tag, ids=[], reason="s_010 s_012 s_01-extra"),
                   review(ids=["xx", "s_2", "s_010", "s_2"]), items=[ITEM, other])
    assert result["internal"].evidence_scene_ids == ("s_2", "s_010", "s_01")
    assert result["two"].evidence_scene_ids == ("s_010",)
    assert result["two"].score_pass
    assert not parse(review("短词扩展"))
    assert not parse(review(), review())


@pytest.mark.parametrize("kw, expected", [
    ({}, True), (dict(relevance=3), False), (dict(semantics=3), False),
    (dict(values=(4, 1, 1)), False), (dict(values=(3, 3, 3)), False),
    (dict(reason="仅s_2"), False), (dict(relevance=None), None),
    (dict(semantics=5, relevance=5.0, values=(5, 5, 5)), True),
])
def test_decision(kw, expected):
    assert parse(review(**kw))["internal"].score_pass is expected


@pytest.mark.parametrize("bad", [0, True, 4.5, "5", 6])
def test_invalid_score(bad):
    assert not parse(review(relevance=bad))
    assert not parse(review(values=(bad, 4, 4)))


def test_missing_definition():
    item = ScoringItem("id", ITEM.tag, "", "content", None, None)
    for score in [1, 2, 3, 4, 5]:
        verdict = parse(review(semantics=score), items=[item])["id"]
        assert verdict.semantics == (score if score < 3 else None)
