from tagplatform.services.tags.value_scoring import VALUE_DIRECTIONS

MIN_SCORE = 1
MAX_SCORE = 5
OPEN_SCORE_FLOORS = {"relevance": 4, "semantics": 4, "value": 3}
VALUE_DIRECTION_FLOOR = 4


def semantics_without_definition(score: int | None, description: str | None) -> bool:
    return score in (3, 4, 5) and not (description or "").strip()


def decide_open_tag(relevance, semantics, value, value_scores):
    axes = (("相关性", relevance, 4), ("语义准确性", semantics, 4), ("价值", value, 3))
    missing = [label for label, score, _ in axes if score is None]
    if missing:
        return None, "无法判断：" + "、".join(missing)
    below = [f"{label} {score} < {floor}" for label, score, floor in axes if score < floor]
    if not any(value_scores[d] >= VALUE_DIRECTION_FLOOR for d in VALUE_DIRECTIONS):
        below.append("没有价值方向达到 4 分")
    return (False, "；".join(below)) if below else (True, "四项评分条件均达标")


def decide_with_evidence(relevance, semantics, value, scores, level, evidence):
    passed, reason = decide_open_tag(relevance, semantics, value, scores)
    if passed and not evidence:
        return False, "无有效场景证据"
    if passed and level == "content" and len(evidence) < 2:
        return False, "全片级标签有效场景证据不足 2 个"
    return passed, reason
