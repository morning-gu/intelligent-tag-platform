"""开放评分按挂载层级（content/scene/character）使用对应价值权重。"""

from collections.abc import Mapping, Sequence
import math

VALUE_DIRECTIONS = ("presentation", "search", "recommendation")
DEFAULT_WEIGHTS = (0.30, 0.40, 0.30)
DEFAULT_WEIGHTS_BY_SCOPE: dict[str, tuple[float, float, float]] = {
    "meme": (0.40, 0.60, 0.00),
    "content": (0.30, 0.40, 0.30),
    "scene": (0.60, 0.40, 0.00),
    "character": (0.60, 0.40, 0.00),
}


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


def scope_weights(settings) -> dict[str, tuple[float, float, float]]:
    return {**settings.tag_value_weights, "meme": DEFAULT_WEIGHTS_BY_SCOPE["meme"]}


def resolve_weights(
    weights: Mapping[str, Sequence[float]] | Sequence[float] | None,
    scope: str = "content",
) -> tuple[float, float, float]:
    if scope == "meme":
        return DEFAULT_WEIGHTS_BY_SCOPE["meme"]
    if weights is None:
        return DEFAULT_WEIGHTS_BY_SCOPE.get(scope, DEFAULT_WEIGHTS)
    if isinstance(weights, Mapping):
        chosen = weights.get(scope) or weights.get("content")
        if chosen is None:
            return DEFAULT_WEIGHTS_BY_SCOPE.get(scope, DEFAULT_WEIGHTS)
        return tuple(float(x) for x in chosen)
    return tuple(float(x) for x in weights)


def aggregate_value_score(scores, weights=None) -> float:
    resolved = resolve_weights(weights)
    return round(
        sum(
            scores[k] * w for k, w in zip(VALUE_DIRECTIONS, resolved, strict=True) if w
        ),
        2,
    )


def score_bucket(score: float) -> int:
    return min(5, max(1, math.floor(score + 0.5)))


def format_score(score: float | None) -> str:
    if score is None:
        return "null"
    return str(int(score)) if float(score).is_integer() else f"{score:.2f}"
