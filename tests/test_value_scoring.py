"""标签价值三方向权重配置、聚合与分档归桶单测。"""

from __future__ import annotations

import pytest

from tagplatform.services.tags.value_scoring import (
    DEFAULT_WEIGHTS_BY_SCOPE,
    aggregate_value_score,
    content_weights,
    format_score,
    parse_direction_weights,
    resolve_weights,
    scope_weights,
    score_bucket,
)
from tagplatform.settings import Settings


def test_open_weights_ignore_other_scopes():
    settings = Settings(
        tag_value_weights_content="2,3,5",
        tag_value_weights_scene="unused",
        tag_value_weights_character="unused",
    )
    weights = content_weights(settings)
    assert weights == pytest.approx((0.2, 0.3, 0.5))
    scores = {"presentation": 4, "search": 2, "recommendation": 1}
    assert aggregate_value_score(scores, weights) == 1.9
    assert aggregate_value_score(scores) == 2.3


@pytest.mark.parametrize(
    "bad", ["", "1,2", "1,2,3,4", "-1,2,3", "0,0,0", "nan,1,2", "1,1,inf", "a,b,c"]
)
def test_invalid_weights_raise(bad):
    with pytest.raises(ValueError):
        parse_direction_weights(bad, "tag_value_weights_content")


def test_score_bucket_uses_half_up_and_format_score():
    assert score_bucket(0.49) == 1
    assert score_bucket(4.50) == 5
    assert score_bucket(6) == 5
    assert score_bucket(0.50) == 1
    assert score_bucket(1.50) == 2
    assert score_bucket(2.50) == 3
    assert score_bucket(3.49) == 3
    assert score_bucket(3.50) == 4
    assert score_bucket(4.0) == 4
    assert format_score(None) == "null"
    assert format_score(3) == "3"
    assert format_score(3.0) == "3"
    assert format_score(2.85) == "2.85"


def test_scope_weights_and_resolve_weights():
    settings = Settings()
    weights = scope_weights(settings)
    assert weights["content"] == pytest.approx(DEFAULT_WEIGHTS_BY_SCOPE["content"])
    assert weights["scene"] == pytest.approx((0.6, 0.4, 0.0))
    assert weights["character"] == pytest.approx((0.6, 0.4, 0.0))
    assert resolve_weights(weights, "scene") == pytest.approx((0.6, 0.4, 0.0))
    assert resolve_weights(weights, "character") == pytest.approx((0.6, 0.4, 0.0))
    assert resolve_weights((0.3, 0.4, 0.3), "scene") == pytest.approx((0.3, 0.4, 0.3))
    assert resolve_weights(None, "scene") == pytest.approx((0.6, 0.4, 0.0))
