"""同一电影只发布一个完整快照，失败时保留此前各阶段明细。"""

import json
from dataclasses import asdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter

from tagplatform.capabilities.llm.usage import accumulate_usage


def is_filter_stage_drop(row):
    return row.get("stage") == "judge"


def publish(directory, audit, timing, started):
    total_usage = {}
    for block in (
        audit.stage1,
        audit.stage2,
        audit.judge,
        audit.semantic_dedup,
        audit.web_search.get("derived", {}),
        audit.web_search.get("generic", {}),
        audit.library.get("verify_trace", {}),
    ):
        usage = block.get("usage", {})
        accumulate_usage(total_usage, usage, calls=usage.get("calls", 0))
    audit.usage = total_usage
    body = dict(asdict(audit), timing=timing, elapsed_s=perf_counter() - started)
    if not audit.asset_id or any(char in audit.asset_id for char in "/\\:\0"):
        raise ValueError("非法资产标识")
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf8", dir=path, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(body, stream, ensure_ascii=False, indent=2)
        except Exception:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    temp.replace(path / f"{audit.asset_id}.json")
