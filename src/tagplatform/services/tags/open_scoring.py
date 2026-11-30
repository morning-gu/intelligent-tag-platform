"""开放生成 Judge 与开放评测的单标签评分判定。"""
from __future__ import annotations

from collections.abc import Mapping

from tagplatform.services.tags.value_scoring import VALUE_DIRECTIONS, format_score

OPEN_SCORE_FLOORS = {"relevance": 3, "semantics": 3, "value": 2}
VALUE_DIRECTION_FLOOR = 3
_SCORE_LABELS = {"relevance": "内容相关性", "semantics": "语义准确性", "value": "加权标签价值"}


def semantics_without_definition(score: int | None, description: str | None) -> bool:
    """缺少释义时，仅保留已确定的低档缺陷或模型给出的无法判断。"""
    return score in (2, 3, 4) and not (description or "").strip()


def decide_open_tag(
    relevance: int | None,
    semantics: int | None,
    value: float | None,
    value_scores: Mapping[str, int | None],
) -> tuple[bool | None, str]:
    """返回是否通过及程序判定依据。None 表示无法判断。"""
    scores = {"relevance": relevance, "semantics": semantics, "value": value}
    missing = [_SCORE_LABELS[key] for key, score in scores.items() if score is None]
    if missing:
        return None, "无法判断：" + "、".join(missing)

    below = [f"{_SCORE_LABELS[key]} {format_score(score)} < {OPEN_SCORE_FLOORS[key]}"
             for key, score in scores.items()
             if score is not None and score < OPEN_SCORE_FLOORS[key]]
    if not any((value_scores.get(direction) or 0) >= VALUE_DIRECTION_FLOOR
               for direction in VALUE_DIRECTIONS):
        below.append(f"呈现、搜索、推荐均低于 {VALUE_DIRECTION_FLOOR} 分")
    if below:
        return False, "；".join(below)
    return True, "四项评分条件均达标"
