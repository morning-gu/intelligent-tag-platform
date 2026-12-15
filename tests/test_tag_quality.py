"""标签质量五档汇总指标测试（开放评测报告 open_report 复用）。"""

from tagplatform.services.eval.tag_quality import quality_metrics


def _score(relevance=2, semantics=2, value=2) -> dict:
    return {
        "relevance": {"score": relevance, "reason": "内容评分"},
        "semantics": {"score": semantics, "reason": "语义评分"},
        "value": {"score": value, "reason": "标签价值评分"},
    }


def test_explicit_null_does_not_enter_distribution():
    metrics = quality_metrics(3,[_score(1,1,1),_score(None,5,5)])
    assert metrics.coverage == 2/3
    assert metrics.undetermined_tags == 1
    assert metrics.relevance.distribution == [1,0,0,0,0]
    assert metrics.relevance.average == 1


def test_metrics_aggregates_on_five_level_scale():
    metrics = quality_metrics(2, [_score(4, 4, 3), _score(4, 4, 4)])
    assert metrics.coverage == 1
    assert metrics.min_score == 1 and metrics.max_score == 5
    assert metrics.relevance.distribution == [0, 0, 0, 2, 0]
    assert metrics.relevance.average == 4
    assert metrics.value.average == 3.5
    assert metrics.value.distribution == [0, 0, 1, 1, 0]


def test_metrics_supports_weighted_float_value_scores():
    # 2.85 四舍五入入 3 档，3.65 四舍五入入 4 档；均分保留精确小数 (2.85+3.65)/2 = 3.25
    metrics = quality_metrics(2, [_score(4, 4, 2.85), _score(4, 4, 3.65)])
    assert metrics.value.average == 3.25
    assert metrics.value.distribution == [0, 0, 1, 1, 0]
