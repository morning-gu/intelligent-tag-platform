"""Versioned review detail projection stored in pre_asset_tag.detail_json."""

from __future__ import annotations

from pydantic import BaseModel, Field, ValidationError

from tagplatform.services.generation.base import ProducedTag


class EvidenceDetail(BaseModel):
    scene_id: str
    start_ms: int
    end_ms: int
    description: str
    url: str | None = None


class SemanticSimilarityDetail(BaseModel):
    score: float


class ContentRelevanceDetail(BaseModel):
    score: int | None = None
    normalized_score: float | None = None
    reason: str | None = None


class EvidenceSufficiencyDetail(BaseModel):
    normalized_score: float | None = None
    scores: dict[str, int] = Field(default_factory=dict)
    reasons: dict[str, str] = Field(default_factory=dict)


class SemanticQualityDetail(BaseModel):
    score: int | None = None
    reason: str | None = None


class TagValueDetail(BaseModel):
    score: float | None = None
    scores: dict[str, int] = Field(default_factory=dict)
    reasons: dict[str, str] = Field(default_factory=dict)


class QualityDecision(BaseModel):
    passed: bool
    reason: str


class ScoreDimensions(BaseModel):
    semantic_similarity: SemanticSimilarityDetail | None = None
    content_relevance: ContentRelevanceDetail | None = None
    evidence_sufficiency: EvidenceSufficiencyDetail | None = None
    semantic_quality: SemanticQualityDetail | None = None
    tag_value: TagValueDetail | None = None


class ReviewDetail(BaseModel):
    version: int = 1
    evidence: list[EvidenceDetail] = Field(default_factory=list)
    score_dimensions: ScoreDimensions = Field(default_factory=ScoreDimensions)
    quality_decision: QualityDecision | None = None


def parse_review_detail(raw: str | None) -> ReviewDetail:
    if not raw:
        return ReviewDetail()
    try:
        detail = ReviewDetail.model_validate_json(raw)
    except ValidationError as exc:
        if any(error["loc"] == ("version",) for error in exc.errors()):
            raise ValueError("unsupported review detail version") from exc
        return ReviewDetail()
    if detail.version != 1:
        raise ValueError("unsupported review detail version")
    return detail


def open_review_projection(*, relevance, relevance_reason, semantics,
                           semantics_reason, value, value_scores,
                           value_reasons, score_pass, score_reason):
    return {
        "content_relevance_score": relevance,
        "content_relevance_reason": relevance_reason,
        "semantic_quality_score": semantics,
        "semantic_quality_reason": semantics_reason,
        "tag_value_score": value,
        "tag_value_scores": value_scores,
        "tag_value_reasons": value_reasons,
        "quality_passed": score_pass,
        "quality_decision_reason": score_reason,
    }


def _normalized_relevance(score: int | None) -> float | None:
    return None if score is None else (score - 1) / 4


def build_review_detail(tag: ProducedTag) -> ReviewDetail:
    dimensions = ScoreDimensions()
    if tag.semantic_similarity_score is not None:
        dimensions.semantic_similarity = SemanticSimilarityDetail(
            score=tag.semantic_similarity_score)
    if (tag.content_relevance_score is not None
            or tag.content_relevance_reason is not None
            or tag.generation_reason is not None):
        dimensions.content_relevance = ContentRelevanceDetail(
            score=tag.content_relevance_score,
            normalized_score=_normalized_relevance(tag.content_relevance_score),
            reason=tag.content_relevance_reason or tag.generation_reason,
        )
    if (tag.evidence_sufficiency_score is not None
            or tag.evidence_scores or tag.evidence_reasons):
        dimensions.evidence_sufficiency = EvidenceSufficiencyDetail(
            normalized_score=tag.evidence_sufficiency_score,
            scores=tag.evidence_scores or {},
            reasons=tag.evidence_reasons or {},
        )
    if (tag.semantic_quality_score is not None
            or tag.semantic_quality_reason is not None):
        dimensions.semantic_quality = SemanticQualityDetail(
            score=tag.semantic_quality_score,
            reason=tag.semantic_quality_reason,
        )
    if (tag.tag_value_score is not None or tag.tag_value_scores
            or tag.tag_value_reasons):
        dimensions.tag_value = TagValueDetail(
            score=tag.tag_value_score,
            scores=tag.tag_value_scores or {},
            reasons=tag.tag_value_reasons or {},
        )
    decision = None
    if tag.quality_passed is not None and tag.quality_decision_reason:
        decision = QualityDecision(passed=tag.quality_passed,
                                   reason=tag.quality_decision_reason)
    return ReviewDetail(
        evidence=[
            EvidenceDetail(
                scene_id=item.scene_id,
                start_ms=item.start_ms,
                end_ms=item.end_ms,
                description=item.description,
                url=item.url,
            )
            for item in tag.evidence
        ],
        score_dimensions=dimensions,
        quality_decision=decision,
    )
