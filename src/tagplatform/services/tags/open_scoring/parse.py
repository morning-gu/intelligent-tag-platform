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
            value=aggregate_value_score(scores, weights),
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


def parse_reviews(raw, items, known_ids, weights=None, *, by_id=False):
    return parse_batch(raw, items, known_ids, weights, by_id=by_id)[0]


def parse_batch(raw, items, known_ids, weights, *, by_id=False):
    """返回有效判决及逐项诊断。合法空数组和整包协议错误分开处理。"""
    try:
        rows = payload(raw)["reviews"]
        if not isinstance(rows, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        return {}, {"protocol_error": "评分响应缺少合法 reviews 数组"}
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
        pairs = enumerate(items, 1)
        model = IndexedRating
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
        pairs = ((normalize_key(i.tag), i) for i in items)
        model = Rating
        dup_reason = "重名"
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
    return result, dict(invalid=invalid, unknown=unknown)
