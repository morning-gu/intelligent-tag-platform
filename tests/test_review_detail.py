"""Review detail JSON contract tests."""

import json

from tagplatform.services.generation.review_detail import parse_review_detail
from tagplatform.services.generation.base import Evidence, ProducedTag
from tagplatform.services.generation.review_detail import build_review_detail


def test_parse_review_detail_populates_all_dimensions():
    raw = json.dumps({
        "version": 1,
        "evidence": [{
            "scene_id": "scene_005", "start_ms": 1, "end_ms": 2,
            "description": "证据", "url": None,
        }],
        "score_dimensions": {
            "semantic_similarity": {"score": 0.83},
            "content_relevance": {
                "score": 4, "normalized_score": 0.75, "reason": "相关",
            },
            "evidence_sufficiency": {
                "normalized_score": 0.875,
                "scores": {"desc": 5, "dialogue": 4},
                "reasons": {"desc": "描述", "dialogue": "台词"},
            },
            "semantic_quality": {"score": 4, "reason": "语义"},
            "tag_value": {
                "score": 3.8,
                "scores": {"presentation": 4, "search": 4},
                "reasons": {"presentation": "呈现", "search": "搜索"},
            },
        },
        "quality_decision": {"passed": True, "reason": "达标"},
    }, ensure_ascii=False)

    detail = parse_review_detail(raw)
    assert detail.version == 1
    assert detail.evidence[0].scene_id == "scene_005"
    assert detail.score_dimensions.semantic_similarity.score == 0.83
    assert detail.score_dimensions.content_relevance.score == 4
    assert detail.score_dimensions.evidence_sufficiency.scores == {
        "desc": 5, "dialogue": 4,
    }
    assert detail.quality_decision.passed is True


def test_parse_review_detail_empty_and_invalid_fallback():
    empty = parse_review_detail(None)
    assert empty.evidence == []
    assert empty.score_dimensions.semantic_similarity is None
    assert empty.quality_decision is None

    invalid = parse_review_detail("{not-json")
    assert invalid == empty


def test_parse_review_detail_rejects_wrong_version():
    try:
        parse_review_detail('{"version": 2}')
    except ValueError as exc:
        assert "detail version" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_build_review_detail_from_produced_tag():
    tag = ProducedTag(
        origin="catalog", tag_id="tag_action", tag_name="动作",
        candidate_type=None, candidate_description=None,
        relevance_score=0.88, confidence=0.92,
        evidence=[Evidence("scene_001", 1, 2, "证据")],
        semantic_similarity_score=0.83,
        content_relevance_score=4,
        content_relevance_reason="相关",
        evidence_sufficiency_score=0.875,
        evidence_scores={"desc": 5, "dialogue": 4},
        evidence_reasons={"desc": "描述", "dialogue": "台词"},
    )
    detail = build_review_detail(tag)
    assert detail.score_dimensions.semantic_similarity.score == 0.83
    assert detail.score_dimensions.content_relevance.normalized_score == 0.75
    assert detail.score_dimensions.evidence_sufficiency.scores == {
        "desc": 5, "dialogue": 4,
    }
    assert detail.quality_decision is None


def test_build_review_detail_uses_generation_reason_for_websearch():
    tag = ProducedTag(
        origin="generated", tag_id=None, tag_name="获奖信息",
        candidate_type=None, candidate_description="候选描述",
        relevance_score=None, confidence=None,
        evidence=[Evidence("scene_web", 0, 1, "来源证据",
                           url="https://example.com")],
        generation_reason="检索资料支持该获奖信息",
    )
    detail = build_review_detail(tag)
    assert detail.score_dimensions.content_relevance.reason == "检索资料支持该获奖信息"
    assert detail.score_dimensions.content_relevance.score is None


def test_open_review_projection_maps_judge_verdict():
    from tagplatform.services.generation.review_detail import open_review_projection

    projection = open_review_projection(
        relevance=4,
        relevance_reason="相关",
        semantics=4,
        semantics_reason="语义",
        value=3.8,
        value_scores={"presentation": 4, "search": 4},
        value_reasons={"presentation": "呈现", "search": "搜索"},
        score_pass=True,
        score_reason="达标",
    )
    assert projection == {
        "content_relevance_score": 4,
        "content_relevance_reason": "相关",
        "semantic_quality_score": 4,
        "semantic_quality_reason": "语义",
        "tag_value_score": 3.8,
        "tag_value_scores": {"presentation": 4, "search": 4},
        "tag_value_reasons": {"presentation": "呈现", "search": "搜索"},
        "quality_passed": True,
        "quality_decision_reason": "达标",
    }
