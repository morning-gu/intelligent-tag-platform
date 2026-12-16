"""开放评分使用一组内容权重，取证层级只影响证据门槛。"""

import math

VALUE_DIRECTIONS = ("presentation", "search", "recommendation")
DEFAULT_WEIGHTS = (0.30, 0.40, 0.30)


def parse_direction_weights(raw_value: str, field_name: str) -> tuple[float, float, float]:
    try:
        p, s, r = map(float, raw_value.split(","))
    except ValueError as exc:
        raise ValueError(f"{field_name} 需要三项逗号分隔的权重") from exc
    total = p + s + r
    if min(p, s, r) < 0 or not math.isfinite(total) or total <= 0:
        raise ValueError(f"{field_name} 权重须为有限非负数且总和大于零")
    return p / total, s / total, r / total


def content_weights(settings):
    return parse_direction_weights(settings.tag_value_weights_content, "tag_value_weights_content")


def aggregate_value_score(scores, weights=None) -> float:
    return round(
        sum(
            scores[k] * w for k, w in zip(VALUE_DIRECTIONS, weights or DEFAULT_WEIGHTS, strict=True)
        ),
        2,
    )


def score_bucket(score: float) -> int:
    return min(5, max(1, math.floor(score + 0.5)))


def format_score(score: float | None) -> str:
    if score is None:
        return "null"
    return str(int(score)) if float(score).is_integer() else f"{score:.2f}"
