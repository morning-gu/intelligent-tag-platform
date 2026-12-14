"""每次调用带有阶段、片内请求序号和样本采集上下文。"""

from dataclasses import dataclass
from time import perf_counter

from tagplatform.capabilities.llm.timing import timed_complete
from tagplatform.capabilities.llm.usage import accumulate_usage
from tagplatform.capabilities.prompts.open_generation import GENERATION_RETRY_HINT

from .parse import parse_unified_tags, resolve_dir_path
from .render import prefix, request


def complete(spec, client, stage, messages, audit, *, attempt=0):
    usage = audit.setdefault("usage", {})
    rid = f"{spec.run_id}:{stage}:{usage.get('calls', 0)}"
    response = timed_complete(client, messages, rid, attempt=attempt)
    accumulate_usage(usage, response.usage)
    if not response.ok:
        raise RuntimeError(f"{stage} 请求失败：{response.raw}")
    if spec.prompt_samples is not None:
        spec.prompt_samples.capture(stage, client, messages, rid, response)
    return response.content or ""


def batches(rows, n):
    for i in range(0, len(rows), n):
        yield rows[i : i + n]


@dataclass
class GenerationPass:
    stage: str
    system: str
    spec: object
    client: object
    dirs: list
    batch: object
    modalities: frozenset
    frames: dict
    audit: dict

    def proposals(self, scenes, heading, context=lambda dirs: ()):
        parts = tuple(prefix(self.spec.content, scenes, self.modalities, self.frames, heading))
        for dirs in batches(self.dirs, self.batch.directories):
            messages = request(self.system, parts, dirs, context(dirs))
            calls = self.audit.setdefault("requests", [])
            record = dict(
                scenes=[s.scene_id for s in scenes], directories=[d.dir_path for d in dirs]
            )
            calls.append(record)
            start = perf_counter()
            for attempt in range(2):
                raw = complete(
                    self.spec, self.client, self.stage, messages, self.audit, attempt=attempt
                )
                record.update(elapsed_s=perf_counter() - start, raw=raw)
                try:
                    rows = parse_unified_tags(raw)
                    break
                except ValueError as exc:
                    if attempt:
                        raise
                    record["retry"] = {"reason": str(exc), "original": raw}
                    messages = request(
                        self.system, parts, dirs, [*context(dirs), GENERATION_RETRY_HINT]
                    )
            record["items"] = len(rows)
            for offset, row in enumerate(rows):
                cid = f"{self.stage}-{len(calls)}-{offset}"
                d = resolve_dir_path(row.path, dirs)
                if d is None:
                    self.invalid(cid, row, "目录不在本批")
                else:
                    yield cid, d, row

    def invalid(self, cid, row, why):
        self.audit.setdefault("invalid_routes", []).append(
            dict(candidate_id=cid, tag=row.tag, dir=row.path, scenes=row.scenes, why=why)
        )
