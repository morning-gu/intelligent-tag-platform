"""Versioned review detail projection stored in pre_asset_tag.detail_json."""

from __future__ import annotations

from pydantic import BaseModel, Field, ValidationError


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
