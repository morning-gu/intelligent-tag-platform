"""统一阶段请求用量、首条成功样本和计时。"""
from tagplatform.capabilities.llm.timing import timed_complete
from tagplatform.capabilities.llm.usage import accumulate_usage


def complete(spec, client, stage, messages, audit, *, attempt=0):
    run_id = f"{spec.run_id}:{stage}:{audit.get('usage', {}).get('calls', 0)}"
    response = timed_complete(client, messages, run_id, attempt=attempt)
    accumulate_usage(audit.setdefault("usage", {}), response.usage)
    if spec.prompt_samples:
        spec.prompt_samples.capture(stage, lambda: {"system": messages[0]["content"]},
                                    client, messages, run_id, response)
    if not response.ok:
        raise RuntimeError(f"{stage} 请求失败：{response.raw}")
    return response.content or ""


def generate(spec, client, stage, messages, audit, dirs, scenes):
    from .parse import parse_unified_tags

    record = {"directories": [d.dir_path for d in dirs], "scenes": [s.scene_id for s in scenes]}
    audit.setdefault("requests", []).append(record)
    raw = complete(spec, client, stage, messages, audit)
    record["raw"] = raw
    rows = parse_unified_tags(raw)
    record["items"] = len(rows)
    return rows


def batched(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]
