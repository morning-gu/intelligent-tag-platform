"""按请求批次的唯一名称回填。缺失或无效条目交给调用者恢复。"""
from collections import Counter
import json

from tagplatform.services.tags.value_scoring import VALUE_DIRECTIONS, aggregate_value_score
from .types import ScoringItem, JudgeVerdict
from .messages import normalize_key
from .decision import MIN_SCORE, MAX_SCORE, semantics_without_definition, decide_with_evidence
from .evidence import select_open_scene_evidence


def _dimension(block, *, nullable=False):
    if not isinstance(block, dict) or not isinstance(block.get("reason"), str) or not block["reason"].strip():
        raise ValueError("缺少理由")
    score = block["score"]
    if nullable and score is None:
        return None, block["reason"].strip()
    if nullable and type(score) is float and score.is_integer():
        score = int(score)
    if type(score) is not int or not MIN_SCORE <= score <= MAX_SCORE:
        raise ValueError("分值超出协议")
    return score, block["reason"].strip()


def _verdict(item, row, known_ids, weights):
    relevance, reason = _dimension(row["relevance"], nullable=True)
    semantics, meaning = _dimension(row["semantics"], nullable=True)
    if semantics_without_definition(semantics, item.desc):
        semantics, meaning = None, "缺少释义"
    scores, reasons = {}, {}
    for direction in VALUE_DIRECTIONS:
        scores[direction], reasons[direction] = _dimension(row["value_scores"][direction])
    value = aggregate_value_score(scores, "content", weights={"content": weights} if weights else None)
    ids = row["evidence_scene_ids"]
    confidence = row["confidence"]
    if not isinstance(ids, list) or type(confidence) not in (float, int) or not 0 <= confidence <= 1:
        raise ValueError("证据或置信度格式错误")
    evidence = select_open_scene_evidence(known_ids, (sid for sid in ids if isinstance(sid, str)), reason)
    passed, why = decide_with_evidence(relevance, semantics, value, scores, item.level, evidence)
    return JudgeVerdict(item.candidate_id, item.tag, relevance, reason, semantics, meaning,
                        scores, reasons, value, evidence, confidence, passed, why)


def parse_reviews(raw: str, items: list[ScoringItem], known_ids, weights=None) -> dict[str, JudgeVerdict]:
    try:
        payload, _ = json.JSONDecoder().raw_decode(raw[raw.index("{"):])
        rows = payload["reviews"]
    except (ValueError, KeyError, TypeError):
        return {}
    if not isinstance(rows, list):
        return {}
    index = {normalize_key(i.tag): i for i in items}
    if len(index) != len(items):
        raise ValueError("批内标签重名")
    valid = [r for r in rows if isinstance(r, dict) and isinstance(r.get("tag"), str)]
    counts = Counter(normalize_key(r["tag"]) for r in valid)
    result = {}
    for row in valid:
        key = normalize_key(row["tag"])
        if key not in index or counts[key] != 1:
            continue
        item = index[key]
        try:
            result[item.candidate_id] = _verdict(item, row, known_ids, weights)
        except (KeyError, TypeError, ValueError):
            continue
    return result
