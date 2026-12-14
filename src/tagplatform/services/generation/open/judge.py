"""生产评分只恢复协议错误，证据不足直接按评分结果淘汰。"""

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
    for batch in batch_by_unique_tag(items, lambda x: x.tag):
        pending = batch
        for attempt in range(2):
            request = build_open_scoring_messages(
                material.text, pending, frame_parts=material.parts, retry=attempt > 0
            )
            ids = [item.candidate_id for item in pending]
            try:
                raw = complete(spec, client, "judge", request, audit, attempt=attempt)
            except RuntimeError as exc:
                trace["errors"].append(str(exc))
                continue
            trace["raw"].append(dict(ids=ids, attempt=attempt, content=raw))
            found = parse_reviews(raw, pending, material.known_ids, weights)
            if attempt:
                trace["salvaged"] += len(found)
            verdicts.update(found)
            for item in pending:
                if item.candidate_id in found:
                    audit["verdicts"][item.candidate_id] = dict(
                        asdict(found[item.candidate_id]), level=item.level
                    )
            pending = [i for i in pending if i.candidate_id not in found]
            if not pending:
                break
            trace["errors"].append({"missing": [i.candidate_id for i in pending]})
        if len(pending) == len(batch):
            raise JudgeError("生产评分整批未返回有效判决")
    return verdicts
