"""模型只提供评分事实。内部身份、权重、证据和放行结论由程序确定。"""

from collections import defaultdict
from dataclasses import dataclass
from typing import Annotated

from pydantic import (
    BaseModel,
    Field,
    StrictInt,
    StringConstraints,
    ValidationError,
    field_validator,
)

from tagplatform.capabilities.llm.response_json import payload
from tagplatform.services.tags.value_scoring import (
    VALUE_DIRECTIONS,
    aggregate_value_score,
    resolve_weights,
)

from .decision import MAX_SCORE, MIN_SCORE, OPEN_SCORE_FLOORS, decide_quality, decide_with_evidence
from .evidence import select_open_scene_evidence
from .messages import normalize_key
from .types import JudgeVerdict, ScoringItem

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Score = Annotated[StrictInt, Field(ge=MIN_SCORE, le=MAX_SCORE)]


class Axis(BaseModel):
    score: Score | None
    reason: Text

    @field_validator("score", mode="before")
    @classmethod
    def accept_integral_float(cls, value):
        return int(value) if type(value) is float and value.is_integer() else value


class Direction(Axis):
    score: Score


@dataclass(frozen=True)
class QualityResult:
    semantics: int | None
    semantics_reason: str
    value_scores: dict[str, int]
    value_reasons: dict[str, str]
    value: float | None
    confidence: float
    quality_pass: bool | None
    quality_reason: str

    def to_eliminated_verdict(self, item: ScoringItem) -> JudgeVerdict:
        rel_reason = (
            "纯文本质量无法判断，跳过相关性取证"
            if self.quality_pass is None
            else "纯文本质量未达标，跳过相关性取证"
        )
        return JudgeVerdict(
            candidate_id=item.candidate_id,
            tag=item.tag,
            relevance=None,
            relevance_reason=rel_reason,
            semantics=self.semantics,
            semantics_reason=self.semantics_reason,
            value_scores=self.value_scores,
            value_reasons=self.value_reasons,
            value=self.value,
            evidence_scene_ids=(),
            confidence=self.confidence,
            score_pass=self.quality_pass,
            score_reason=self.quality_reason,
        )


class TextRating(BaseModel):
    id: Annotated[StrictInt, Field(ge=1)]
    confidence: float = Field(strict=True, ge=0, le=1)

    @field_validator("id", mode="before")
    @classmethod
    def accept_integral_float(cls, value):
        return int(value) if type(value) is float and value.is_integer() else value


class SemanticRating(TextRating):
    semantics: Axis

    def evaluate(self, item):
        sem = self.semantics
        if not (item.desc or "").strip() and sem.score in (3, 4, 5):
            sem = Axis(score=None, reason="缺少释义")
        floor = OPEN_SCORE_FLOORS["semantics"]
        if sem.score is None:
            return QualityResult(None, sem.reason, {}, {}, None, self.confidence, None, "无法判断：语义准确性")
        passed = sem.score >= floor
        reason = "语义准确性达标" if passed else f"语义准确性 {sem.score} < {floor}"
        return QualityResult(sem.score, sem.reason, {}, {}, None, self.confidence, passed, reason)


class ValueRating(TextRating):
    presentation: Direction
    search: Direction
    recommendation: Direction | None = None

    def evaluate_value(self, item, weights, semantic):
        directions = {
            "presentation": self.presentation,
            "search": self.search,
            "recommendation": self.recommendation,
        }
        if item.quality_scope == "meme":
            del directions["recommendation"]
        scores = {k: direction.score for k, direction in directions.items()}
        value = aggregate_value_score(scores, resolve_weights(weights, item.quality_scope))
        q_pass, q_reason = decide_quality(semantic.semantics, value, scores)
        return QualityResult(
            semantics=semantic.semantics,
            semantics_reason=semantic.semantics_reason,
            value_scores=scores,
            value_reasons={k: directions[k].reason for k in scores},
            value=value,
            confidence=min(self.confidence, semantic.confidence),
            quality_pass=q_pass,
            quality_reason=q_reason,
        )


class QualityRating(ValueRating, SemanticRating):
    """独立评审一次返回语义和价值。"""


class _BaseRelevanceRating(BaseModel):
    relevance: Axis
    confidence: float = Field(strict=True, ge=0, le=1)

    def evaluate(self, item: ScoringItem, known_ids, quality: QualityResult) -> JudgeVerdict:
        evidence = select_open_scene_evidence(known_ids, self.relevance.reason)
        if item.target.scope == "scene":
            evidence = tuple(sid for sid in evidence if sid == item.target.id)
        axes = dict(
            relevance=self.relevance.score,
            semantics=quality.semantics,
            value_scores=quality.value_scores,
            value=quality.value,
        )
        passed, why = decide_with_evidence(item, evidence, **axes)
        return JudgeVerdict(
            candidate_id=item.candidate_id,
            tag=item.tag,
            **axes,
            relevance_reason=self.relevance.reason,
            semantics_reason=quality.semantics_reason,
            value_reasons=quality.value_reasons,
            confidence=min(quality.confidence, self.confidence),
            evidence_scene_ids=evidence,
            score_pass=passed,
            score_reason=why,
        )


class RelevanceRating(_BaseRelevanceRating):
    tag: Text


class IndexedRelevanceRating(_BaseRelevanceRating):
    id: Annotated[StrictInt, Field(ge=1)]

    @field_validator("id", mode="before")
    @classmethod
    def accept_integral_float(cls, value):
        return int(value) if type(value) is float and value.is_integer() else value


class _BaseRating(BaseModel):
    relevance: Axis
    semantics: Axis
    presentation: Direction
    search: Direction
    recommendation: Direction
    confidence: float = Field(strict=True, ge=0, le=1)

    def evaluate(self, item, known_ids, weights):
        sem = self.semantics
        if not (item.desc or "").strip() and sem.score in (3, 4, 5):
            sem = Axis(score=None, reason="缺少释义")
        evidence = select_open_scene_evidence(known_ids, self.relevance.reason)
        if item.target.scope == "scene":
            evidence = tuple(sid for sid in evidence if sid == item.target.id)
        directions = {
            "presentation": self.presentation,
            "search": self.search,
            "recommendation": self.recommendation,
        }
        scores = {k: directions[k].score for k in VALUE_DIRECTIONS}
        axes = dict(
            relevance=self.relevance.score,
            semantics=sem.score,
            value_scores=scores,
            value=aggregate_value_score(scores, resolve_weights(weights, item.target.scope)),
        )
        passed, why = decide_with_evidence(item, evidence, **axes)
        return JudgeVerdict(
            candidate_id=item.candidate_id,
            tag=item.tag,
            **axes,
            relevance_reason=self.relevance.reason,
            semantics_reason=sem.reason,
            value_reasons={k: directions[k].reason for k in scores},
            confidence=self.confidence,
            evidence_scene_ids=evidence,
            score_pass=passed,
            score_reason=why,
        )


class Rating(_BaseRating):
    tag: Text


class IndexedRating(_BaseRating):
    id: Annotated[StrictInt, Field(ge=1)]

    @field_validator("id", mode="before")
    @classmethod
    def accept_integral_float(cls, value):
        return int(value) if type(value) is float and value.is_integer() else value


def _batch_id(value) -> int | None:
    if type(value) is int:
        return value
    if type(value) is float and value.is_integer():
        return int(value)
    return None


def _group_rows(raw, items, *, by_id: bool):
    try:
        rows = payload(raw)["reviews"]
        if not isinstance(rows, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        return None, None, None, {"protocol_error": "评分响应缺少合法 reviews 数组"}
    grouped = defaultdict(list)
    unknown = []
    if by_id:
        expected = set(range(1, len(items) + 1))
        for row in rows:
            if not isinstance(row, dict) or "id" not in row:
                continue
            bid = _batch_id(row["id"])
            if bid in expected:
                grouped[bid].append(row)
            else:
                unknown.append(row["id"])
        pairs = list(enumerate(items, 1))
        dup_reason = "重复编号"
    else:
        expected = {normalize_key(i.tag) for i in items}
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("tag"), str):
                key = normalize_key(row["tag"])
                if key in expected:
                    grouped[key].append(row)
                else:
                    unknown.append(row["tag"])
        pairs = [(normalize_key(i.tag), i) for i in items]
        dup_reason = "重名"
    return grouped, pairs, dup_reason, unknown


def parse_quality_batch(raw, items, weights, *, step="quality", semantics=None):
    """解析纯文本质量评分批次（按候选编号 id 回填）。"""
    model = {"quality": QualityRating, "semantics": SemanticRating, "value": ValueRating}[step]
    grouped, pairs, dup_reason, extra = _group_rows(raw, items, by_id=True)
    if grouped is None:
        return {}, extra
    result, invalid = {}, {}
    for key, item in pairs:
        matches = grouped[key]
        if len(matches) != 1:
            invalid[item.candidate_id] = dup_reason if matches else "缺项"
            continue
        try:
            rating = model.model_validate(matches[0])
            if step == "semantics":
                result[item.candidate_id] = rating.evaluate(item)
                continue
            if item.quality_scope != "meme" and rating.recommendation is None:
                invalid[item.candidate_id] = "recommendation"
                continue
            semantic = semantics[item.candidate_id] if step == "value" else rating.evaluate(item)
            result[item.candidate_id] = rating.evaluate_value(item, weights, semantic)
        except ValidationError as exc:
            invalid[item.candidate_id] = str(exc.errors()[0]["loc"])
    return result, dict(invalid=invalid, unknown=extra)


def parse_relevance_batch(raw, items, known_ids, quality_by_id, *, by_id=False):
    """解析带片源相关性取证批次，并与前置质量结果合并为完整 JudgeVerdict。"""
    grouped, pairs, dup_reason, extra = _group_rows(raw, items, by_id=by_id)
    if grouped is None:
        return {}, extra
    model = IndexedRelevanceRating if by_id else RelevanceRating
    result, invalid = {}, {}
    for key, item in pairs:
        matches = grouped[key]
        if len(matches) != 1:
            invalid[item.candidate_id] = dup_reason if matches else "缺项"
            continue
        try:
            rating = model.model_validate(matches[0])
            result[item.candidate_id] = rating.evaluate(
                item, known_ids, quality_by_id[item.candidate_id]
            )
        except ValidationError as exc:
            invalid[item.candidate_id] = str(exc.errors()[0]["loc"])
    return result, dict(invalid=invalid, unknown=extra)


def parse_reviews(raw, items, known_ids, weights=None, *, by_id=False):
    return parse_batch(raw, items, known_ids, weights, by_id=by_id)[0]


def parse_batch(raw, items, known_ids, weights, *, by_id=False):
    """返回有效判决及逐项诊断。合法空数组和整包协议错误分开处理。"""
    grouped, pairs, dup_reason, extra = _group_rows(raw, items, by_id=by_id)
    if grouped is None:
        return {}, extra
    model = IndexedRating if by_id else Rating
    result, invalid = {}, {}
    for key, item in pairs:
        matches = grouped[key]
        if len(matches) != 1:
            invalid[item.candidate_id] = dup_reason if matches else "缺项"
            continue
        try:
            rating = model.model_validate(matches[0])
            result[item.candidate_id] = rating.evaluate(item, known_ids, weights)
        except ValidationError as exc:
            invalid[item.candidate_id] = str(exc.errors()[0]["loc"])
        except KeyError as exc:
            invalid[item.candidate_id] = f"缺少价值方向 {exc}"
    return result, dict(invalid=invalid, unknown=extra)
