"""按实际评分条目统计，空分与缺失判决分开计算。"""

from typing import Literal

from pydantic import BaseModel

from tagplatform.services.tags.open_scoring import MAX_SCORE, MIN_SCORE
from tagplatform.services.tags.value_scoring import score_bucket

DIMENSIONS = ("relevance", "semantics", "value")


class DimensionMetrics(BaseModel):
    evaluated_tags: int
    average: float | None
    distribution: list[int]
    undetermined: int
    undetermined_rate: float | None


class QualityMetrics(BaseModel):
    total_tags: int
    evaluated_tags: int
    min_score: Literal[1] = MIN_SCORE
    max_score: Literal[5] = MAX_SCORE
    coverage: float | None
    undetermined_tags: int
    undetermined_rate: float | None
    relevance: DimensionMetrics
    semantics: DimensionMetrics
    value: DimensionMetrics


def ratio(n, d):
    return n / d if d else None


def dimension(values):
    counts = [0] * (MAX_SCORE - MIN_SCORE + 1)
    known = [v for v in values if v is not None]
    for v in known:
        counts[score_bucket(v) - MIN_SCORE] += 1
    missing = len(values) - len(known)
    return DimensionMetrics(
        evaluated_tags=len(values),
        average=ratio(sum(known), len(known)),
        distribution=counts,
        undetermined=missing,
        undetermined_rate=ratio(missing, len(values)),
    )


def quality_metrics(total, scores):
    rows = [{k: r[k]["score"] for k in DIMENSIONS if k in r} for r in scores]
    unknown = sum(None in r.values() for r in rows)
    return QualityMetrics(
        total_tags=total,
        evaluated_tags=len(rows),
        coverage=ratio(len(rows), total),
        undetermined_tags=unknown,
        undetermined_rate=ratio(unknown, len(rows)),
        **{k: dimension([r[k] for r in rows if k in r]) for k in DIMENSIONS},
    )
