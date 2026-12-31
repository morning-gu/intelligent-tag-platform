"""生成结果序列化：ProducedTag ↔ results.json 行（数据层重构 Task 6）。

run 目录的 `results.json` 是生成结果的正典落盘（T2 协议一次性原子写），
行形态由本模块定义：

- `produced_tag_to_dict`：Producer 产出 + 资产标识（asset_id / asset_name，
  随行自描述——入库仓储据此分组，不依赖资产行）打包为可 JSON 行；
  evidence 经 `asdict` 序列化（含 url 尾部可选字段）；
- `produced_tag_from_dict`：读侧还原 `(asset_id, asset_name, ProducedTag)`，
  evidence 逐条重建 Evidence；缺可选键回落 dataclass 默认值（与 T2 协议
  "坏文件宁弃勿假"的读侧容错互补——行内字段缺失不抛，整文件坏了协议层
  已经返回 []）。

往返无损契约（tests/test_results_io.py 钉住）：to_dict → json → from_dict
后与原 ProducedTag 逐字段相等，candidate_sources /
evidence_scores / applicability_reason / tag_type 等增量字段一并保留——评测（后续
任务）与入库（import_run）读同一份正典，不丢任何审核要看的证据。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

from dataclasses import asdict

from tagplatform.services.generation.base import Evidence, ProducedTag


def produced_tag_to_dict(tag: ProducedTag, *, asset_id: str,
                         asset_name: str, candidate_id: str | None = None) -> dict:
    """ProducedTag + 资产标识 → results.json 单行（JSON 原生类型）。"""
    return {
        **({"candidate_id": candidate_id} if candidate_id else {}),
        "asset_id": asset_id,
        "asset_name": asset_name,
        "origin": tag.origin,
        "tag_id": tag.tag_id,
        "tag_name": tag.tag_name,
        "candidate_type": tag.candidate_type,
        "candidate_description": tag.candidate_description,
        "relevance_score": tag.relevance_score,
        "confidence": tag.confidence,
        "evidence": [asdict(e) for e in tag.evidence],
        "level": tag.level,
        "dir_id": tag.dir_id,
        "target_type": tag.target_type,
        "target_id": tag.target_id,
        "target_name": tag.target_name,
        "alias_name": tag.alias_name,
        "generation_reason": tag.generation_reason,
        "tag_type": tag.tag_type,
        "semantic_similarity_score": tag.semantic_similarity_score,
        "content_relevance_score": tag.content_relevance_score,
        "content_relevance_reason": tag.content_relevance_reason,
        "evidence_sufficiency_score": tag.evidence_sufficiency_score,
        "evidence_reasons": tag.evidence_reasons,
        "semantic_quality_score": tag.semantic_quality_score,
        "semantic_quality_reason": tag.semantic_quality_reason,
        "tag_value_score": tag.tag_value_score,
        "tag_value_scores": tag.tag_value_scores,
        "tag_value_reasons": tag.tag_value_reasons,
        "quality_passed": tag.quality_passed,
        "quality_decision_reason": tag.quality_decision_reason,
        "evidence_scores": tag.evidence_scores,
        "applicability_reason": tag.applicability_reason,
        "candidate_sources": list(tag.candidate_sources),
    }


def produced_tag_from_dict(row: dict) -> tuple[str, str, ProducedTag]:
    """results.json 单行 → `(asset_id, asset_name, ProducedTag)`。

    缺 asset_name / 可选键时回落空串 / dataclass 默认值（行容错）；confidence
    null/缺失回落 None（未计算置信度，审核中心显示"暂无"，坏行不抛）。
    """
    evidence = [Evidence(**item) for item in (row.get("evidence") or [])]
    tag = ProducedTag(
        origin=str(row.get("origin") or ""),
        tag_id=row.get("tag_id"),
        tag_name=str(row.get("tag_name") or ""),
        candidate_type=row.get("candidate_type"),
        candidate_description=row.get("candidate_description"),
        relevance_score=row.get("relevance_score"),
        confidence=(None if row.get("confidence") is None
                    else float(row["confidence"])),
        evidence=evidence,
        level=str(row.get("level") or "film"),
        dir_id=row.get("dir_id"),
        target_type=str(row.get("target_type") or "content"),
        target_id=row.get("target_id"),
        target_name=row.get("target_name"),
        alias_name=row.get("alias_name"),
        generation_reason=row.get("generation_reason"),
        tag_type=row.get("tag_type"),
        semantic_similarity_score=row.get("semantic_similarity_score"),
        content_relevance_score=row.get("content_relevance_score"),
        content_relevance_reason=row.get("content_relevance_reason"),
        evidence_sufficiency_score=row.get("evidence_sufficiency_score"),
        evidence_reasons=row.get("evidence_reasons"),
        semantic_quality_score=row.get("semantic_quality_score"),
        semantic_quality_reason=row.get("semantic_quality_reason"),
        tag_value_score=row.get("tag_value_score"),
        tag_value_scores=row.get("tag_value_scores"),
        tag_value_reasons=row.get("tag_value_reasons"),
        quality_passed=row.get("quality_passed"),
        quality_decision_reason=row.get("quality_decision_reason"),
        evidence_scores=row.get("evidence_scores"),
        applicability_reason=row.get("applicability_reason"),
        candidate_sources=list(row.get("candidate_sources") or []),
    )
    return (str(row.get("asset_id") or ""), str(row.get("asset_name") or ""),
            tag)


def mount_key(tag: ProducedTag):
    """同一资产内，最终挂载点与标签名唯一确定审计归属。"""
    return tag.target_type, tag.target_id, tag.tag_name
