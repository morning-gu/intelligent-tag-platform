"""识别本片候选中的重复语义，并由 Judge 分数选出组内代表。"""
from __future__ import annotations

import json
import logging

from tagplatform.capabilities.llm.timing import timed_complete
from tagplatform.capabilities.llm.usage import accumulate_usage
from tagplatform.capabilities.prompts.mtg import SEMANTIC_DEDUP_PROMPT

logger = logging.getLogger(__name__)

SCORE_WEIGHTS = {"relevance": 0.3, "semantics": 0.3, "value": 0.4}


def _messages(candidates: list[dict]) -> list[dict]:
    return [
        {"role": "system", "content": SEMANTIC_DEDUP_PROMPT},
        {"role": "user", "content": json.dumps(candidates, ensure_ascii=False)},
    ]


def build_semantic_dedup_template() -> dict:
    return {"messages": _messages([
        {"id": 1, "name": "{{候选标签一}}", "description": "{{候选释义一}}"},
        {"id": 2, "name": "{{候选标签二}}", "description": "{{候选释义二}}"},
    ])}


def _duplicate_groups(data: object, count: int) -> list[list[int]]:
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        raise ValueError("判重输出缺少 groups 数组")

    # 兼容模型将同一组拆成有共同成员的多对，确保每个候选只参加一次选词。
    parents: dict[int, int] = {}

    def root(candidate_id: int) -> int:
        parents.setdefault(candidate_id, candidate_id)
        while parents[candidate_id] != candidate_id:
            candidate_id = parents[candidate_id]
        return candidate_id

    for group in groups:
        if (not isinstance(group, list) or len(group) < 2
                or any(type(item) is not int or not 1 <= item <= count for item in group)
                or len(set(group)) != len(group)):
            raise ValueError("重复组须包含至少两个不同的已知候选 ID")
        first = root(group[0])
        for candidate_id in group[1:]:
            parents[root(candidate_id)] = first

    connected: dict[int, list[int]] = {}
    for candidate_id in sorted(parents):
        connected.setdefault(root(candidate_id), []).append(candidate_id)
    return list(connected.values())


def select_duplicate_winners(client, accepted: list, *, run_id: str) -> tuple[dict[int, int], dict]:
    """请求一次模型。返回按输入顺序编号的 {淘汰 ID: 保留 ID} 与审计。"""
    candidates = {
        index: (candidate, verdict)
        for index, (candidate, verdict, _) in enumerate(accepted, 1)
    }
    request = [{"id": index, "name": candidate.tag, "description": candidate.desc}
               for index, (candidate, _) in candidates.items()]
    usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    audit = {"input": len(request), "kept": len(request), "groups": [],
             "weights": SCORE_WEIGHTS, "usage": usage}
    try:
        response = timed_complete(client, _messages(request), f"{run_id}:semantic-dedup")
    except Exception as exc:  # 判重不可用时保留候选
        accumulate_usage(usage)
        logger.warning("候选语义判重调用失败：%s", type(exc).__name__)
        return {}, {**audit, "status": "failed", "error": type(exc).__name__}

    accumulate_usage(usage, response.usage)
    if not response.ok:
        logger.warning("候选语义判重响应失败")
        return {}, {**audit, "status": "failed", "error": "模型响应失败"}
    audit["raw"] = response.content
    try:
        if (response.raw.get("choices") or [{}])[0].get("finish_reason") == "length":
            raise ValueError("判重输出被截断")
        groups = _duplicate_groups(json.loads(response.content), len(request))
    except ValueError as exc:
        logger.warning("候选语义判重输出无效：%s", exc)
        return {}, {**audit, "status": "failed", "error": str(exc)}

    losers: dict[int, int] = {}
    for group in groups:
        scores = {
            index: round(sum(candidates[index][1][axis] * weight
                             for axis, weight in SCORE_WEIGHTS.items()), 3)
            for index in group
        }
        # 组内 ID 已按输入顺序排列，综合分相同时保留先出现的候选。
        winner = max(group, key=scores.__getitem__)
        losers.update({index: winner for index in group if index != winner})
        audit["groups"].append({
            "kept_candidate_id": candidates[winner][0].candidate_id,
            "members": [{"candidate_id": candidates[index][0].candidate_id,
                         "tag": candidates[index][0].tag, "score": scores[index]}
                        for index in group],
        })
    return losers, {**audit, "status": "completed", "kept": len(request) - len(losers)}
