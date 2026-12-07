"""judge 审核：按统一三维评分标准逐候选评分（relevance/semantics/value_scores）。

候选分批送审，逐条返回内容相关性、语义准确性（含名称清晰度、释义一致性与
目标目录匹配度）以及标签价值三方向分（presentation/search/recommendation）。
程序按候选所属标签种类（content/scene/character）对应的权重将三方向分聚合成
保留两位小数的标签价值总分 value。

每次调用的原始响应都写进 `trace`（上层落审计 JSON）：整批归零时能分清
到底是模型显式 null、漏字段，还是响应格式漂移。

评分协议按请求 ID 对齐。旧形状的响应仍可用候选 ID 或标签名恢复匹配。

judge 客户端与生成客户端分离：生成用 qwen3.7-plus，judge 用
`settings.mtg_judge_model`（deepseek-v4.1-flash），temperature=0。
"""
from __future__ import annotations

import logging
from collections.abc import Mapping

from tagplatform.capabilities.llm.timing import timed_complete
from tagplatform.capabilities.llm.usage import accumulate_usage
from tagplatform.capabilities.prompts.mtg import JUDGE_RETRY_HINT
from tagplatform.capabilities.prompts.open_review import WEB_MEME_REVIEW_PROMPT_VERSION
from tagplatform.services.generation.open.mtg.normalization import normalize_key
from tagplatform.services.generation.open.mtg.parse import MTGParseError, parse_judge_items
from tagplatform.services.generation.open.mtg.prompts import (
    build_open_scoring_messages, open_scoring_label, render_content,
)
from tagplatform.services.tags.open_scoring import (
    decide_open_tag, open_scoring_batches, semantics_without_definition,
)
from tagplatform.services.tags.value_scoring import aggregate_value_score
from tagplatform.schemas import ContentJSON


logger = logging.getLogger(__name__)

def build_judge_template(*, web_meme: bool = False) -> dict:
    label = open_scoring_label(
        "{{标签 ID}}", name="{{标签名称}}", desc="{{通用释义}}",
        level="scene", target_type="scene", dir_path="{{目录路径}}",
        dir_description="{{目录定义}}", scene_ids=["{{来源场景 ID}}"],
        source_reason="{{来源线索}}",
        web_meme={"category": "{{热梗类型}}", "usage_claim": "{{实际用法}}", "evidence": [
            {"url": "{{网页地址}}", "title": "{{网页标题}}", "quotation": "{{网页摘录}}"}]}
        if web_meme else None,
    )
    return {
        "messages": build_open_scoring_messages(
            "{{影片资料与按场景组织的内容文本}}", [label],
            web_meme_film_title="{{片名}}" if web_meme else None),
        "retry_suffix": JUDGE_RETRY_HINT,
    }


class JudgeError(RuntimeError):
    """judge 调用或解析失败（任务应置 failed，不得静默放行）。"""


def _map_items(items: list[dict], candidates: list[dict]) -> dict[str, dict]:
    """判决项 → {候选归一化标签: 判决}：精确优先，其次唯一前缀匹配。"""
    tags_by_id = {c["candidate_id"]: c["tag"] for c in candidates if c.get("candidate_id")}
    tags_by_key = {normalize_key(c["tag"]): c["tag"] for c in candidates
                   if not c.get("candidate_id") and normalize_key(c["tag"])}
    mapped: dict[str, dict] = {}
    leftovers: list[tuple[str, dict]] = []
    for item in items:
        candidate_id = item.get("candidate_id")
        if candidate_id:
            if candidate_id in tags_by_id:
                item["tag"] = tags_by_id[candidate_id]
                mapped.setdefault(candidate_id, item)
            continue
        key = normalize_key(item["tag"])
        if key in tags_by_key:
            mapped.setdefault(key, item)
        else:
            leftovers.append((key, item))
    for key, item in leftovers:
        if not key:
            continue
        hits = [candidate_key for candidate_key in tags_by_key
                if key.startswith(candidate_key) or candidate_key.startswith(key)]
        if len(hits) == 1 and hits[0] not in mapped:
            mapped[hits[0]] = item
    for key, item in mapped.items():
        if key in tags_by_key:
            item["tag"] = tags_by_key[key]
    return mapped


def judge_candidates(
    client, content: ContentJSON, candidates: list[dict],
    *, run_id: str, retries: int = 1,
    modalities=("script", "dialogue"),
    frame_parts: list[dict] | None = None,
    usage: dict | None = None,
    trace: dict | None = None,
    dirs: list[dict] | None = None,
    value_weights: Mapping[str, tuple[float, float, float]] | None = None,
    web_meme_client=None,
) -> dict[str, dict]:
    """候选 → {候选 ID 或归一化标签名: 判决 dict}。

    usage 传入 dict 时累计本阶段的调用数与 tokens（审计报告用）；
    trace 传入 dict 时记录逐次原始响应（`raw`）、解析错误（`errors`）与
    末轮兜底保住的判决条数（`salvaged`）——审计据此还原异常形态。
    每条判决按候选的标签种类和 value_weights 聚合出保留两位小数的 value 总分。
    """
    verdicts: dict[str, dict] = {}
    errors: list[JudgeError] = []
    film_text = render_content(content, modalities=modalities)
    batches = open_scoring_batches(candidates, lambda row: row.get("web_meme") is not None)
    for number, (is_web_meme, batch) in enumerate(batches, 1):
        batch_run_id = run_id if len(batches) == 1 else f"{run_id}:batch-{number:03d}"
        batch_client = web_meme_client if is_web_meme and web_meme_client is not None else client
        try:
            verdicts.update(_judge_batch(
                batch_client, film_text, batch, run_id=batch_run_id, retries=retries,
                frame_parts=frame_parts, usage=usage, trace=trace,
                dirs=dirs, value_weights=value_weights,
                web_meme_film_title=content.asset.title if is_web_meme else None))
        except JudgeError as exc:
            errors.append(exc)
            logger.warning("judge 批次 %s 未取得有效判决：%s", batch_run_id, exc)
    if errors and not verdicts:
        raise errors[0]
    return verdicts


def _candidate_label(candidate: dict, index: int, dirs: dict[str, dict]) -> dict:
    dir_id = next(iter(candidate.get("dir_ids") or []), None)
    directory = dirs.get(dir_id, {})
    level = candidate.get("scope")
    return open_scoring_label(
        candidate.get("candidate_id") or f"t{index}",
        name=candidate["tag"], desc=candidate.get("desc"),
        level="scene" if level == "excerpt" else level,
        target_type=candidate.get("tag_kind") or directory.get("scope") or "content",
        dir_path=directory.get("path"), dir_description=directory.get("description"),
        scene_ids=candidate.get("scenes"), source_reason=candidate.get("reason"),
        web_meme=candidate.get("web_meme"),
    )


def _judge_batch(client, film_text, candidates, *, run_id, retries, frame_parts,
                 usage, trace, dirs, value_weights, web_meme_film_title=None) -> dict[str, dict]:
    pending = {row.get("candidate_id") or normalize_key(row["tag"]): row
               for row in candidates}
    trace_offset = len(trace.get("raw", [])) if trace is not None else 0
    verdicts: dict[str, dict] = {}
    dir_index = {entry["dir_id"]: entry for entry in (dirs or [])}
    labels = {key: _candidate_label(candidate, index, dir_index)
              for index, (key, candidate) in enumerate(pending.items())}
    candidates_by_id = {label["id"]: pending[key] for key, label in labels.items()}
    last_error = ""
    last_raw = ""
    for attempt in range(retries + 1):
        request = build_open_scoring_messages(
            film_text, [labels[key] for key in pending],
            frame_parts=frame_parts, retry=attempt > 0, web_meme_film_title=web_meme_film_title)
        response = timed_complete(client, request, f"{run_id}:judge{'' if attempt == 0 else attempt}",
                                  attempt=attempt)
        if usage is not None:
            accumulate_usage(usage, response.usage)
        raw_text = response.content or ""
        last_raw = raw_text[:400]
        if trace is not None:
            record = {"attempt": trace_offset + attempt, "content": raw_text}
            if web_meme_film_title is not None:
                record["prompt_version"] = WEB_MEME_REVIEW_PROMPT_VERSION
            trace.setdefault("raw", []).append(record)
        problems = []
        if response.ok:
            try:
                items = parse_judge_items(raw_text, candidates_by_id=candidates_by_id)
            except MTGParseError as exc:
                items = exc.items
                problems.append(str(exc))
            for key, item in _map_items(items, candidates).items():
                if key not in pending:
                    continue
                candidate = pending.pop(key)
                tag_kind = labels[key]["target_type"]
                item["tag_kind"] = tag_kind
                item["value"] = aggregate_value_score(
                    item["value_scores"], tag_kind, weights=value_weights)
                if semantics_without_definition(item["semantics"], candidate.get("desc")):
                    item["semantics"] = None
                    item["semantics_reason"] = "缺少释义"
                item["score_pass"], item["score_reason"] = decide_open_tag(
                    item["relevance"], item["semantics"], item["value"], item["value_scores"])
                verdicts[key] = item
        else:
            problems.append(f"judge 调用失败: {response.raw.get('error')}")
        missing_tags = [row["tag"] for key, row in pending.items() if key not in verdicts]
        if missing_tags:
            problems.append("缺少有效判决：" + "、".join(missing_tags))
        if problems:
            last_error = "；".join(problems)
            if trace is not None:
                trace.setdefault("errors", []).append(
                    {"attempt": trace_offset + attempt, "error": last_error})
        if not pending or not response.ok:
            break
    if pending:
        if not verdicts:
            raise JudgeError(f"{last_error}；原始输出前 400 字: {last_raw!r}")
        if trace is not None:
            trace["salvaged"] = trace.get("salvaged", 0) + len(verdicts)
        logger.warning("judge 部分候选未判，保留 %d 条合格判决：%s", len(verdicts), last_error)
    return verdicts
