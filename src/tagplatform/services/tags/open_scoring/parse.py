"""模型只提供评分事实。内部身份、权重、证据和放行结论由程序确定。"""

from collections import defaultdict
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
)

from .decision import MAX_SCORE, MIN_SCORE, decide_with_evidence
from .evidence import select_open_scene_evidence
from .messages import normalize_key
from .types import JudgeVerdict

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


class Rating(BaseModel):
    tag: Text
    relevance: Axis
    semantics: Axis
    value_scores: dict[str, Direction]
    evidence_scene_ids: list
    confidence: float = Field(strict=True, ge=0, le=1)

    def evaluate(self, item, known_ids, weights):
        sem = self.semantics
        if not (item.desc or "").strip() and sem.score in (3, 4, 5):
            sem = Axis(score=None, reason="缺少释义")
        allowed_ids = (
            frozenset((item.target_scene_id,)) & frozenset(known_ids)
            if item.target_scene_id
            else known_ids
        )
        evidence = select_open_scene_evidence(
            allowed_ids, self.evidence_scene_ids, self.relevance.reason
        )
        scores = {k: self.value_scores[k].score for k in VALUE_DIRECTIONS}
        axes = dict(
            relevance=self.relevance.score,
            semantics=sem.score,
            value_scores=scores,
            value=aggregate_value_score(scores, weights),
        )
        passed, why = decide_with_evidence(item, evidence, **axes)
        return JudgeVerdict(
            candidate_id=item.candidate_id,
            tag=item.tag,
            **axes,
            relevance_reason=self.relevance.reason,
            semantics_reason=sem.reason,
            value_reasons={k: self.value_scores[k].reason for k in scores},
            confidence=self.confidence,
            evidence_scene_ids=evidence,
            score_pass=passed,
            score_reason=why,
        )


def parse_reviews(raw, items, known_ids, weights=None):
    return parse_batch(raw, items, known_ids, weights)[0]


def parse_batch(raw, items, known_ids, weights):
    """返回有效判决及逐项诊断。合法空数组和整包协议错误分开处理。"""
    try:
        rows = payload(raw)["reviews"]
        if not isinstance(rows, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        return {}, {"protocol_error": "评分响应缺少合法 reviews 数组"}
    by_name = defaultdict(list)
    expected = {normalize_key(i.tag) for i in items}
    unknown = []
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("tag"), str):
            key = normalize_key(row["tag"])
            if key in expected:
                by_name[key].append(row)
            else:
                unknown.append(row["tag"])
    result, invalid = {}, {}
    for item in items:
        matches = by_name[normalize_key(item.tag)]
        if len(matches) != 1:
            invalid[item.candidate_id] = "重名" if matches else "缺项"
            continue
        try:
            rating = Rating.model_validate(matches[0])
            result[item.candidate_id] = rating.evaluate(item, known_ids, weights)
        except ValidationError as exc:
            invalid[item.candidate_id] = str(exc.errors()[0]["loc"])
        except KeyError as exc:
            invalid[item.candidate_id] = f"缺少价值方向 {exc}"
    return result, dict(invalid=invalid, unknown=unknown)
