"""生成结果序列化测试：ProducedTag ↔ results.json 行往返无损（Task 6）。

覆盖契约：
- 全字段往返：evidence（含 url 可选字段）、目录/挂载点、别名、生成理由、
  置信度原始读数（evidence_scores）、打分理由（applicability_reason，
  v4）、候选来源与网络说法——
  `produced_tag_to_dict` → `produced_tag_from_dict` 后与原 ProducedTag
  逐字段相等（dataclass eq）；
- asset_id / asset_name 随行携带：run 正典行自带资产标识，入库仓储据此
  分组（不再依赖 media_asset 外键）；
- 经 json.dumps/loads（run 目录真实落盘形态）后仍无损；
- 缺省字段不膨胀：evidence / candidate_sources 缺省为空列表；
- 读侧容错：缺可选键的行回落 dataclass 默认值（asset_name 缺失 → 空串），
  与 T2 协议"坏文件宁弃勿假"的读侧约定互不干扰。
- 联网标签增量：`tag_type` 随行往返、旧任务行缺键回落 None；`GenerationPolicy`
  新策略字段缺省回落多轮调用 + 默认工具集（`("multi_turn", None)`，旧任务的
  策略 JSON 形态）。
"""

from tagplatform.services.generation.base import (
    Evidence,
    GenerationPolicy,
    ProducedTag,
)
from tagplatform.services.generation.results import (
    produced_tag_from_dict,
    produced_tag_to_dict,
)


def _full_tag() -> ProducedTag:
    """覆盖全部可选字段的 catalog 命中标签（网络证据形态）。"""
    return ProducedTag(
        origin="catalog",
        tag_id="tag_revenge",
        tag_name="复仇",
        candidate_type=None,
        candidate_description=None,
        relevance_score=0.88,
        confidence=0.92,
        evidence=[
            Evidence("scene_001", 1000, 2000, "复仇动机确立",
                     url="https://example.com/a"),
            Evidence("scene_007", 42000, 45000, "复仇完成"),
        ],
        level="scene",
        dir_id="dir_theme",
        target_type="character",
        target_id="char_007",
        target_name="林舟",
        alias_name="报仇雪恨",
        generation_reason="标题与剧情双命中",
        evidence_scores={"content": 4, "scene": 5, "frame": 4},
        applicability_reason="复仇动机贯穿全片，剧情级适用",
        candidate_sources=["stage2","web_generic"],
    )


def test_round_trip_is_lossless():
    """全字段 to_dict → from_dict 往返后与原标签逐字段相等。"""
    tag = _full_tag()
    asset_id, asset_name, restored = produced_tag_from_dict(
        produced_tag_to_dict(tag, asset_id="tt001", asset_name="复仇者"))
    assert (asset_id, asset_name) == ("tt001", "复仇者")
    assert restored == tag


def test_review_projection_round_trips():
    tag = _full_tag()
    tag.semantic_similarity_score = 0.83
    tag.content_relevance_score = 4
    tag.content_relevance_reason = "相关"
    tag.evidence_sufficiency_score = 0.875
    tag.evidence_reasons = {"desc": "描述", "dialogue": "台词"}
    tag.semantic_quality_score = 4
    tag.semantic_quality_reason = "语义"
    tag.tag_value_score = 3.8
    tag.tag_value_scores = {"presentation": 4, "search": 4}
    tag.tag_value_reasons = {"presentation": "呈现", "search": "搜索"}
    tag.quality_passed = True
    tag.quality_decision_reason = "达标"

    row = produced_tag_to_dict(tag, asset_id="tt001", asset_name="复仇者")
    _, _, restored = produced_tag_from_dict(row)
    assert restored == tag


def test_round_trip_through_json_text():
    """经 json.dumps/loads（results.json 落盘形态）后仍无损。"""
    import json

    tag = _full_tag()
    row = json.loads(json.dumps(
        produced_tag_to_dict(tag, asset_id="tt001", asset_name="复仇者"),
        ensure_ascii=False))
    _, _, restored = produced_tag_from_dict(row)
    assert restored == tag


def test_round_trip_generated_defaults_stay_empty():
    """缺省 evidence / candidate_sources 往返后仍是空列表。"""
    tag = ProducedTag(
        origin="generated", tag_id=None, tag_name="多线叙事",
        candidate_type="theme", candidate_description="候选描述",
        relevance_score=None, confidence=0.5, evidence=[])
    _, asset_name, restored = produced_tag_from_dict(
        produced_tag_to_dict(tag, asset_id="tt002", asset_name=""))
    assert asset_name == ""
    assert restored == tag
    assert restored.evidence == []
    assert restored.candidate_sources == []
    assert restored.evidence_scores is None


def test_from_dict_tolerates_missing_optional_keys():
    """缺可选键的行回落 dataclass 默认值（asset_name 缺失 → 空串）。"""
    row = {
        "asset_id": "tt003", "origin": "catalog", "tag_id": "tag_action",
        "tag_name": "动作", "confidence": 0.9,
    }
    asset_id, asset_name, tag = produced_tag_from_dict(row)
    assert (asset_id, asset_name) == ("tt003", "")
    assert tag.tag_id == "tag_action" and tag.tag_name == "动作"
    assert tag.evidence == [] and tag.level == "film"
    assert tag.target_type == "content" and tag.target_id is None and tag.target_name is None
    assert tag.candidate_sources == []


def test_confidence_null_round_trips():
    """confidence 为 None（未计算置信度）的行往返保 None，不折 0.0。"""
    row = {
        "asset_id": "tt003", "origin": "catalog", "tag_id": "tag_action",
        "tag_name": "动作", "confidence": None,
    }
    _, _, tag = produced_tag_from_dict(row)
    assert tag.confidence is None
    out = produced_tag_to_dict(tag, asset_id="tt003", asset_name="")
    assert out["confidence"] is None
    # 缺键（老行容错）同样回落 None；有值行不受影响
    _, _, missing = produced_tag_from_dict({k: v for k, v in row.items()
                                            if k != "confidence"})
    assert missing.confidence is None
    _, _, valued = produced_tag_from_dict({**row, "confidence": 0.9})
    assert valued.confidence == 0.9


def test_round_trip_tag_type_and_old_row_defaults_none():
    """`tag_type` 随行往返；旧任务的行缺键回落 None。"""
    tag = _full_tag()
    tag.tag_type = "val_fixed"
    row = produced_tag_to_dict(tag, asset_id="tt001", asset_name="复仇者")
    assert row["tag_type"] == "val_fixed"
    assert produced_tag_from_dict(row)[2].tag_type == "val_fixed"
    row.pop("tag_type")  # 旧任务的行
    assert produced_tag_from_dict(row)[2].tag_type is None


def test_policy_defaults_are_multi_turn_with_default_tools():
    """GenerationPolicy 缺省：多轮调用策略 + 工具未指定（None=按策略取
    默认集）。"""
    policy = GenerationPolicy(**{})
    assert (policy.websearch_strategy, policy.search_tools) == ("multi_turn", None)
