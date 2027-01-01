"""每次调用带有阶段、片内请求序号和样本采集上下文。"""

from dataclasses import dataclass
from time import perf_counter

from tagplatform.capabilities.llm.scheduling import scheduler
from tagplatform.capabilities.llm.usage import accumulate_usage
from tagplatform.capabilities.prompts.open_generation import GENERATION_RETRY_HINT

from .parse import parse_unified_tags, resolve_dir_path
from .render import prefix, request


class GenerationRequestError(RuntimeError):
    """已完成请求级重试，避免整片重放。"""


# 带关键帧的请求有概率让模型直接输出空对象 {}（2027-01-01 两臂审计：
# 旧材料结构 7%、统一材料结构 17%），首次之外再给两次重试机会。
REQUEST_ATTEMPTS = 3


async def _request(spec, client, stage, messages, audit, *, batch=1, attempt=0):
    base = f"{spec.run_id}:{stage}:{batch}"
    rid = f"{base}:{attempt}"
    response = await scheduler().complete(
        client, messages, rid, stage, attempt=attempt, batch=batch,
        parent_id=f"{base}:{attempt-1}" if attempt else None,
    )
    accumulate_usage(audit.setdefault("usage", {}), response.usage)
    if not response.ok:
        error = GenerationRequestError if stage in ("stage1", "stage2", "character") else RuntimeError
        raise error(f"{stage} 请求失败：{response.raw}")
    return rid, response


async def request_text(spec, client, stage, messages, audit, *, batch=1, attempt=0):
    rid, response = await _request(spec, client, stage, messages, audit, batch=batch, attempt=attempt)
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

    async def proposals(
        self,
        number,
        scenes,
        dirs,
        *,
        audio=True,
        context=(),
        material_parts=None,
        scene_ids=None,
        extra_record=None,
    ):
        parts = (
            tuple(material_parts)
            if material_parts is not None
            else tuple(prefix(self.spec.content, scenes, self.modalities, self.frames, audio=audio))
        )
        context = list(context)
        record = dict(
            batch=number,
            scenes=list(scene_ids) if scene_ids is not None else [s.scene_id for s in scenes],
            directories=[d.dir_path for d in dirs],
            **(extra_record or {}),
        )
        self.audit.setdefault("requests", []).append(record)
        start = perf_counter()
        for attempt in range(REQUEST_ATTEMPTS):
            messages = request(self.system, parts, dirs, context)
            rid, response = await _request(self.spec, self.client, self.stage, messages, self.audit,
                                           batch=number, attempt=attempt)
            raw = response.content or ""
            record.update(elapsed_s=perf_counter() - start, raw=raw)
            try:
                rows = parse_unified_tags(raw)
                break
            except ValueError as exc:
                if attempt == REQUEST_ATTEMPTS - 1:
                    raise GenerationRequestError(str(exc)) from exc
                if not attempt:
                    record["retry"] = {"reason": str(exc), "original": raw}
                    context.append(GENERATION_RETRY_HINT)
        if self.spec.prompt_samples is not None:
            self.spec.prompt_samples.capture(self.stage, self.client, messages, rid, response)
        record["items"] = len(rows)
        result = []
        for offset, row in enumerate(rows):
            cid = f"{self.stage}-{number}-{offset}"
            d = resolve_dir_path(row.path, dirs)
            if d is None:
                self.invalid(cid, row, "目录不在本批")
            else:
                result.append((cid, d, row))
        return result

    def invalid(self, cid, row, why):
        entry = dict(candidate_id=cid, tag=row.tag, dir=row.path, scenes=row.scenes, why=why)
        if row.character is not None:
            entry["character"] = row.character
        self.audit.setdefault("invalid_routes", []).append(entry)
