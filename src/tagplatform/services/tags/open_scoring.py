"""开放生成 Judge 与开放评测的单标签评分判定。"""
from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping

from tagplatform.services.tags.value_scoring import VALUE_DIRECTIONS, format_score

OPEN_SCORE_FLOORS = {"relevance": 3, "semantics": 3, "value": 2}
OPEN_SCORING_BATCH_SIZE = 20
VALUE_DIRECTION_FLOOR = 3
WEB_USAGE_UNSUPPORTED = "网页摘录不足以支撑实际用法"
NO_SCENE_EVIDENCE = "无有效场景证据"
FILM_SINGLE_SCENE = "全片级但只有单场支撑"
_SCORE_LABELS = {"relevance": "内容相关性", "semantics": "语义准确性", "value": "加权标签价值"}


def open_scoring_batches(rows: list[dict], is_web_meme: Callable[[dict], bool]) -> list[tuple[bool, list[dict]]]:
    """按评分提示分组，保留每组输入顺序和原有批大小。"""
    regular = []
    web = []
    for row in rows:
        (web if is_web_meme(row) else regular).append(row)
    return [(is_web, group[start:start + OPEN_SCORING_BATCH_SIZE])
            for is_web, group in ((False, regular), (True, web))
            for start in range(0, len(group), OPEN_SCORING_BATCH_SIZE)]


def semantics_without_definition(score: int | None, description: str | None) -> bool:
    """缺少释义时，仅保留已确定的低档缺陷或模型给出的无法判断。"""
    return score in (2, 3, 4) and not (description or "").strip()


def select_open_scene_evidence(
    level: str | None, known_ids: Collection[str], source_ids: Iterable[str],
    cited_ids: Iterable[str], relevance_reason: str = "",
) -> tuple[list[str], list[str]]:
    """返回有效模型引用及实际用于放行的证据。无有效引用时可用来源场景。"""
    sources = list(dict.fromkeys(scene_id for scene_id in source_ids if scene_id in known_ids))
    allowed = set(sources) if level == "scene" else set(known_ids)
    cited = list(dict.fromkeys(scene_id for scene_id in cited_ids if scene_id in allowed))
    missing = allowed.difference(cited)
    if relevance_reason and missing and len(cited) < (2 if level == "film" else 1):
        ids = "|".join(re.escape(scene_id) for scene_id in sorted(missing, key=len, reverse=True))
        cited.extend(dict.fromkeys(re.findall(
            rf"(?<![A-Za-z0-9_-])(?:{ids})(?![A-Za-z0-9_-])", relevance_reason)))
    return cited, cited or sources


def open_scene_evidence_issue(level: str | None, count: int) -> str | None:
    if count == 0:
        return NO_SCENE_EVIDENCE
    if level == "film" and count < 2:
        return FILM_SINGLE_SCENE
    return None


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
