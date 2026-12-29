"""评分门槛与最终证据门槛分开判定。"""


MIN_SCORE, MAX_SCORE = 1, 5
MIN_CHARACTER_EVIDENCE_SCENES = 2
OPEN_SCORE_FLOORS = dict(relevance=4, semantics=4, value=3)
VALUE_DIRECTION_FLOOR = 4
_LABELS = dict(relevance="相关性", semantics="语义准确性", value="价值")


def _value_errors(value, value_scores):
    minimum = OPEN_SCORE_FLOORS["value"]
    if value >= minimum or max(value_scores.values()) >= VALUE_DIRECTION_FLOOR:
        return []
    return [
        f"价值 {value} < {minimum}",
        f"没有价值方向达到 {VALUE_DIRECTION_FLOOR} 分",
    ]


def decide_quality(semantics, value, value_scores):
    axes = dict(semantics=semantics, value=value)
    missing = [_LABELS[k] for k, s in axes.items() if s is None]
    if missing:
        return None, "无法判断：" + "、".join(missing)
    errors = []
    if semantics < OPEN_SCORE_FLOORS["semantics"]:
        errors.append(f"语义准确性 {semantics} < {OPEN_SCORE_FLOORS['semantics']}")
    errors.extend(_value_errors(value, value_scores))
    return (False, "；".join(errors)) if errors else (True, "纯文本质量达标")


def decide_open_tag(relevance, semantics, value, value_scores):
    axes = dict(relevance=relevance, semantics=semantics, value=value)
    missing = [_LABELS[k] for k, s in axes.items() if s is None]
    if missing:
        return None, "无法判断：" + "、".join(missing)
    errors = [
        f"{_LABELS[k]} {axes[k]} < {minimum}"
        for k, minimum in OPEN_SCORE_FLOORS.items()
        if k != "value" and axes[k] < minimum
    ]
    errors.extend(_value_errors(value, value_scores))
    return (False, "；".join(errors)) if errors else (True, "四项评分条件均达标")


def decide_with_evidence(item, evidence, **scores):
    result, reason = decide_open_tag(**scores)
    if result is not True:
        return result, reason
    if item.target.scope == "scene":
        if item.target.id not in evidence:
            return False, f"缺少目标场景 {item.target.id} 的有效证据"
        return result, reason
    if item.target.scope == "character":
        if len(evidence) < MIN_CHARACTER_EVIDENCE_SCENES:
            return False, f"角色级标签有效场景证据不足 {MIN_CHARACTER_EVIDENCE_SCENES} 个"
        return result, reason
    if not evidence:
        return False, "无有效场景证据"
    if item.level == "content" and len(evidence) < 2:
        return False, "全片级标签有效场景证据不足 2 个"
    return result, reason
