"""生产评分只恢复协议与批级传输错误，证据不足直接按评分结果淘汰。"""

from collections import deque
from dataclasses import asdict

from tagplatform.services.tags.open_scoring import (
    ScoringItem,
    batch_by_unique_tag,
    build_open_scoring_messages,
    parse_reviews,
)

from .calls import complete


class JudgeError(RuntimeError):
    pass


def judge_candidates(spec, client, candidates, material, weights, audit):
    trace = dict(raw=[], errors=[], salvaged=0)
    audit.update(trace=trace, verdicts={}, usage={})
    items = [
        ScoringItem(c.candidate_id, c.tag, c.desc, c.level, c.dir_path, c.dir_description)
        for c in candidates
    ]
    verdicts = {}
    for initial in batch_by_unique_tag(items, lambda x: x.tag):
        queue = deque([(initial, 0)])
        singles = deque()
        budget = 3 * len(initial)
        attempts = 0
        single_tries = {}
        while (queue or singles) and attempts < budget:
            batch, depth = (queue or singles).popleft()
            attempts += 1
            request = build_open_scoring_messages(
                material.text, batch, frame_parts=material.parts, retry=depth > 0
            )
            ids = [item.candidate_id for item in batch]
            transport_failed = False
            try:
                raw = complete(spec, client, "judge", request, audit, attempt=depth)
            except RuntimeError as exc:
                trace["errors"].append({"ids": ids, "attempt": depth, "error": str(exc)})
                transport_failed = True
            else:
                trace["raw"].append(dict(ids=ids, attempt=depth, content=raw))
                found = parse_reviews(raw, batch, material.known_ids, weights)
                if depth:
                    trace["salvaged"] += len(found)
                verdicts.update(found)
                for item in batch:
                    if item.candidate_id in found:
                        audit["verdicts"][item.candidate_id] = dict(
                            asdict(found[item.candidate_id]), level=item.level
                        )
            missing = [item for item in batch if item.candidate_id not in verdicts]
            if not missing:
                continue
            if not transport_failed:
                trace["errors"].append({"missing": [item.candidate_id for item in missing]})
            if len(missing) > 1:
                mid = len(missing) // 2
                queue.extend([(missing[:mid], depth + 1), (missing[mid:], depth + 1)])
            else:
                cid = missing[0].candidate_id
                if len(batch) == 1:
                    single_tries[cid] = single_tries.get(cid, 0) + 1
                    if not transport_failed and single_tries[cid] < 2:
                        singles.append((missing, depth + 1))
                elif single_tries.get(cid, 0) < 1:
                    singles.append((missing, depth + 1))
        if all(item.candidate_id not in verdicts for item in initial):
            raise JudgeError("生产评分整批未返回有效判决")
    return verdicts
