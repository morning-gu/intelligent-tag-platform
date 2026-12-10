"""对已解析挂载的全片级候选作生产侧复核。"""
from __future__ import annotations

import json

from tagplatform.capabilities.llm.timing import timed_complete
from tagplatform.capabilities.llm.usage import accumulate_usage
from tagplatform.capabilities.prompts.mtg import FILM_MOUNT_REVIEW_PROMPT


def _parse_reviews(content: str, requested: set[int]) -> dict[int, dict]:
    data = json.loads(content)
    rows = data.get("reviews") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("挂载复核响应缺少 reviews")
    results = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("挂载复核判定必须为对象")
        key, keep, reason = row.get("id"), row.get("keep"), row.get("reason")
        if (type(key) is not int or key not in requested or key in results
                or type(keep) is not bool or not isinstance(reason, str) or not reason.strip()):
            raise ValueError("挂载复核判定的 ID、结论或理由无效")
        results[key] = {"keep": keep, "reason": reason.strip()}
    return results


def review_film_mounts(client, film_text: str, frame_parts: list[dict], *,
                       labels: list[dict], run_id: str, audit: dict) -> dict[int, dict]:
    """批量复核，重试未得到有效判定的标签。未判定项不占用产出额度。"""
    pending = {row["id"]: row for row in labels}
    results: dict[int, dict] = {}
    for attempt in range(2):
        text = "## 待复核挂载\n" + json.dumps(list(pending.values()), ensure_ascii=False)
        user = ([*([{"type": "text", "text": film_text}] if film_text else []),
                 *frame_parts, {"type": "text", "text": text}]
                if frame_parts else f"{film_text}\n\n{text}")
        messages = [{"role": "system", "content": FILM_MOUNT_REVIEW_PROMPT},
                    {"role": "user", "content": user}]
        call = {"run_id": run_id, "attempt": attempt + 1, "ids": list(pending)}
        audit["calls"].append(call)
        try:
            response = timed_complete(client, messages, run_id, attempt=attempt)
        except Exception as exc:
            accumulate_usage(audit["usage"])
            call["error"] = type(exc).__name__
            continue
        accumulate_usage(audit["usage"], response.usage)
        if not response.ok:
            call["error"] = "模型响应失败"
            continue
        call["raw"] = response.content
        try:
            if (response.raw.get("choices") or [{}])[0].get("finish_reason") == "length":
                raise ValueError("挂载复核输出被截断")
            parsed = _parse_reviews(response.content, set(pending))
        except (ValueError, TypeError) as exc:
            call["error"] = str(exc)
            continue
        results.update(parsed)
        for key in parsed:
            del pending[key]
        if not pending:
            break
    return results
