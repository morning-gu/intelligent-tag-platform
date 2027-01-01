"""标签结果入库服务测试：ProducedTag → pre_asset_tag（v2 语义）。

覆盖契约：
- **closed 任务**：产出（含库内命中 origin=catalog）全部落 `pending` 进
  人工审核队列，reviewer_id 为空、不写正式挂载（闭环打分需人复审）；
- **open 任务**：命中库内（origin=catalog）→ 直接 approved +
  reviewer_id="system"，不进入人工队列；同名写"自动通过"，带 alias_name
  写"相似并入"；库外新词（origin=generated）→ pending，必须带 dir_id
  （候选目录）与挂载点（content → asset_id；scene → scene_id；
  character → character_id）；
- 重跑替换：同 origin 的 pending 行先被清掉再插新（不叠行、值刷新）；
- 已定稿保留：approved / rejected 行重跑跳过（不覆盖、不复活）；
- origin 隔离：closed 重跑不清 open 的待审行，反之亦然；
- **websearch 任务**：两类产出（奖项新词 origin=generated、素材来源库内
  命中 origin=catalog）全部落 `pending`，不自动通过、不写正式挂载——联网
  检索是"线索"，奖项名称与素材来源必须过人工；重跑只清本模式自己的待审
  行；
- 唯一索引兜底：同批重复产出只落一行（第二个被跳过）；
- 泛化值（联网多轮调用流程）：`tag_type="val_generalized"` 的库内命中行把实际值写进
  `candidate_name`——同一库内标签（tag_id）下允许多个实际值共存
  （`ux_pre_tag_catalog` 已随 v4_0005 取消），去重键含实际值；
- 契约校验：catalog 缺 tag_id / 泛化值缺实际值 / generated 缺 dir_id /
  未知 origin → ValueError。
"""

import json

import pytest

from tagplatform.capabilities.storage.models import (
    AssetTag,
    PreAssetTag,
    TagCatalog,
    TagDefine,
)
from tagplatform.services.generation import Evidence, ProducedTag
from tagplatform.services.generation.persist import PersistSummary, persist_tags
from tagplatform.services.generation.provenance import CandidateProvenance
from tagplatform.services.generation.review_detail import parse_review_detail


def _ptag(tag_id=None, name="悬疑", origin="catalog", conf=0.9, *,
          dir_id=None, target_type="content", target_id=None, alias=None):
    return ProducedTag(
        origin=origin, tag_id=tag_id, tag_name=name,
        candidate_type=None, candidate_description="候选描述",
        relevance_score=0.9, confidence=conf,
        evidence=[Evidence("scene_001", 1000, 2000, "证据")],
        dir_id=dir_id, target_type=target_type, target_id=target_id,
        alias_name=alias,
    )


def test_closed_catalog_lands_pending(session):
    """closed 任务库内命中也入审：pending、无审核人、不写正式挂载。"""
    s = persist_tags(session, "a1", [_ptag("tag_action", "动作")], "closed")
    row = session.query(PreAssetTag).one()
    assert s == PersistSummary(cleared=0, inserted=1, skipped_finalized=0,
                               auto_approved=0, mounted=0)
    assert row.review_status == "pending"
    assert row.reviewer_id is None and row.review_comment is None
    assert row.target_type == "content" and row.target_id == "a1"
    assert row.origin == "closed" and row.tag_id == "tag_action"
    assert row.candidate_name is None and row.candidate_alias is None
    # 未写正式挂载：等审核通过后由 review 服务写 asset_tag
    assert session.query(AssetTag).count() == 0


def test_closed_catalog_keeps_alias_preview(session):
    """closed 相似并入的别名预览保留在候选行，等审核时参考。"""
    s = persist_tags(session, "a1",
                     [_ptag("tag_revenge", "复仇", alias="报仇雪恨")], "closed")
    row = session.query(PreAssetTag).one()
    assert s.inserted == 1 and s.auto_approved == 0
    assert row.review_status == "pending"
    assert row.candidate_alias == "报仇雪恨"


def test_open_catalog_hit_is_auto_approved(session):
    """open 任务库内命中沿用 v2 口径：系统自动通过并同步挂载。"""
    s = persist_tags(session, "a1", [_ptag("tag_action", "动作")], "open")
    row = session.query(PreAssetTag).one()
    assert s == PersistSummary(cleared=0, inserted=1, skipped_finalized=0,
                               auto_approved=1, mounted=1)
    assert row.review_status == "approved"
    assert row.reviewer_id == "system"
    assert "同名" in (row.review_comment or "")
    # 自动通过同时写正式挂载（资产详情读 asset_tag，不能只靠 pre 行）
    mount = session.query(AssetTag).one()
    assert mount.tag_id == "tag_action" and mount.tag_name == "动作"


def test_open_catalog_similar_records_alias(session):
    s = persist_tags(session, "a1",
                     [_ptag("tag_revenge", "复仇", alias="报仇雪恨")], "open")
    row = session.query(PreAssetTag).one()
    assert s.auto_approved == 1
    assert row.candidate_alias == "报仇雪恨"
    assert "别名候选" in (row.review_comment or "")


def test_scene_scope_mounts_on_scene(session):
    persist_tags(session, "a1",
                 [_ptag("tag_twist", "剧情反转", target_type="scene",
                        target_id="scene_001")], "closed")
    row = session.query(PreAssetTag).one()
    assert (row.target_type, row.target_id) == ("scene", "scene_001")


def test_generated_candidate_lands_pending_with_dir(session):
    s = persist_tags(session, "a1",
                     [_ptag(None, "多线叙事", origin="generated",
                            dir_id="dir_theme")], "open")
    row = session.query(PreAssetTag).one()
    assert s.inserted == 1 and s.auto_approved == 0
    assert row.review_status == "pending"
    assert row.candidate_name == "多线叙事" and row.tag_id is None
    assert row.candidate_dir_id == "dir_theme"
    assert row.reviewer_id is None
    assert row.origin == "open"


def test_generated_without_dir_raises(session):
    with pytest.raises(ValueError):
        persist_tags(session, "a1",
                     [_ptag(None, "多线叙事", origin="generated")], "open")


def test_rerun_replaces_pending_generated(session):
    persist_tags(session, "a1",
                 [_ptag(None, "多线叙事", origin="generated", dir_id="dir_theme",
                        conf=0.95)], "open", run_id="run-t1")
    s = persist_tags(session, "a1",
                     [_ptag(None, "多线叙事", origin="generated", dir_id="dir_theme",
                            conf=0.5)], "open", run_id="run-t2")
    row = session.query(PreAssetTag).one()
    assert s.cleared == 1 and s.inserted == 1
    assert row.confidence == 0.5 and row.run_id == "run-t2"


def test_rerun_replaces_pending_catalog(session):
    """closed 重跑替换 pending 行：值刷新（closed 全量入审后的重跑语义）。"""
    persist_tags(session, "a1", [_ptag("tag_action", "动作", conf=0.95)],
                 "closed", run_id="run-t1")
    s = persist_tags(session, "a1", [_ptag("tag_action", "动作", conf=0.5)],
                     "closed", run_id="run-t2")
    row = session.query(PreAssetTag).one()
    assert s.cleared == 1 and s.inserted == 1
    assert row.review_status == "pending"
    assert row.confidence == 0.5 and row.run_id == "run-t2"


def test_rerun_keeps_finalized_catalog(session):
    """人工已定稿的 closed 行重跑不覆盖：approved/rejected 都跳过。"""
    persist_tags(session, "a1", [_ptag("tag_action", "动作", conf=0.95)],
                 "closed", run_id="run-t1")
    session.query(PreAssetTag).one().review_status = "approved"
    session.commit()
    s = persist_tags(session, "a1", [_ptag("tag_action", "动作", conf=0.5)],
                     "closed", run_id="run-t2")
    row = session.query(PreAssetTag).one()
    assert s.skipped_finalized == 1
    assert row.confidence == 0.95 and row.run_id == "run-t1"


def test_open_rerun_keeps_auto_approved(session):
    """open 系统自动通过的行是定稿行：重跑不覆盖（避免置信度来回跳）。"""
    persist_tags(session, "a1", [_ptag("tag_action", "动作", conf=0.95)],
                 "open", run_id="run-t1")
    s = persist_tags(session, "a1", [_ptag("tag_action", "动作", conf=0.5)],
                     "open", run_id="run-t2")
    row = session.query(PreAssetTag).one()
    assert s.skipped_finalized == 1
    assert row.confidence == 0.95 and row.run_id == "run-t1"


def test_rerun_keeps_rejected(session):
    persist_tags(session, "a1",
                 [_ptag(None, "多线叙事", origin="generated", dir_id="dir_theme")],
                 "open")
    session.query(PreAssetTag).one().review_status = "rejected"
    session.commit()
    s = persist_tags(session, "a1",
                     [_ptag(None, "多线叙事", origin="generated",
                            dir_id="dir_theme", conf=0.5)], "open")
    row = session.query(PreAssetTag).one()
    assert s.skipped_finalized == 1
    assert row.review_status == "rejected"


def test_rerun_skips_finalized_name_even_after_tag_id_backfill(session):
    tag = _ptag(None, "动作", origin="generated", dir_id="dir_theme")
    persist_tags(session, "a1", [tag], "open")
    approved = session.query(PreAssetTag).one()
    approved.review_status = "approved"
    approved.tag_id = "tag_action"
    session.flush()
    assert persist_tags(session, "a1", [tag], "open").skipped_finalized == 1

    session.add(PreAssetTag(asset_id="a1", target_type="content", target_id="a1",
                            candidate_name="动作", origin="open", review_status="rejected"))
    session.flush()
    summary = persist_tags(session, "a1", [tag], "open")
    assert summary.skipped_finalized == 1 and summary.inserted == 0


def test_origin_isolation(session):
    """closed 的待审行不被 open 重跑清掉（两模式各管各的未审行）。"""
    persist_tags(session, "a1",
                 [_ptag(None, "闭环新词", origin="generated", dir_id="dir_theme")],
                 "closed")
    persist_tags(session, "a1",
                 [_ptag(None, "多线叙事", origin="generated", dir_id="dir_theme")],
                 "open")
    assert session.query(PreAssetTag).count() == 2
    s = persist_tags(session, "a1",
                     [_ptag(None, "多线叙事", origin="generated",
                            dir_id="dir_theme")], "open")
    assert s.cleared == 1 and session.query(PreAssetTag).count() == 2


def test_duplicate_in_batch_lands_once(session):
    """同一批里的重复产出只落一行（库内唯一索引 + 逐条存在性检查）。"""
    s = persist_tags(session, "a1",
                     [_ptag("tag_action", "动作"),
                      _ptag("tag_action", "动作", conf=0.4)], "closed")
    assert s.inserted == 1
    assert session.query(PreAssetTag).count() == 1


def test_persist_writes_detail_json_and_timestamps(session):
    tag = _ptag("tag_action", "动作")
    tag.semantic_similarity_score = 0.83
    tag.content_relevance_score = 4
    tag.content_relevance_reason = "相关"
    tag.evidence_sufficiency_score = 0.875
    tag.evidence_scores = {"desc": 5, "dialogue": 4}
    tag.evidence_reasons = {"desc": "描述", "dialogue": "台词"}
    persist_tags(session, "a1", [tag], "closed")
    row = session.query(PreAssetTag).one()
    detail = json.loads(row.detail_json)
    assert detail["version"] == 1
    assert detail["evidence"] == [
        {"scene_id": "scene_001", "start_ms": 1000, "end_ms": 2000,
         "description": "证据"},
    ]
    assert parse_review_detail(row.detail_json).evidence[0].url is None
    assert detail["score_dimensions"]["semantic_similarity"]["score"] == 0.83
    assert detail["score_dimensions"]["content_relevance"]["score"] == 4
    assert detail["score_dimensions"]["evidence_sufficiency"]["scores"] == {
        "desc": 5, "dialogue": 4,
    }
    assert row.created_at is not None and row.updated_at is not None


def test_persist_catalog_without_tag_id_raises(session):
    with pytest.raises(ValueError):
        persist_tags(session, "a1", [_ptag(None)], "closed")


def test_persist_unknown_origin_raises(session):
    with pytest.raises(ValueError):
        persist_tags(session, "a1", [_ptag("tag_action")], "alien")


def test_websearch_catalog_hit_lands_pending(session):
    """websearch 的素材来源命中库内也不自动通过：联网线索必须过人工。"""
    s = persist_tags(session, "a1",
                     [_ptag("tag_action", "动作")], "websearch")
    row = session.query(PreAssetTag).one()
    assert s == PersistSummary(cleared=0, inserted=1, skipped_finalized=0,
                               auto_approved=0, mounted=0)
    assert row.review_status == "pending"
    assert row.reviewer_id is None and row.review_comment is None
    assert row.origin == "websearch" and row.tag_id == "tag_action"
    # 未自动通过 ⇒ 不写正式挂载
    assert session.query(AssetTag).count() == 0


def test_websearch_generated_award_lands_pending_with_dir(session):
    """获奖新词落 pending 并带候选目录（此处借夹具目录，FK 只校验存在性）。"""
    s = persist_tags(
        session, "a1",
        [_ptag(None, "第33届中国电影金鸡奖最佳故事片奖", origin="generated",
               dir_id="dir_genre")], "websearch")
    row = session.query(PreAssetTag).one()
    assert s.auto_approved == 0 and s.mounted == 0
    assert row.review_status == "pending"
    assert row.origin == "websearch"
    assert row.tag_id is None
    assert row.candidate_name == "第33届中国电影金鸡奖最佳故事片奖"
    assert row.candidate_dir_id == "dir_genre"


def test_websearch_rerun_replaces_pending_keeps_other_origins(session):
    """websearch 重跑只清本模式待审行，不动 closed/open 的未审行。"""
    persist_tags(session, "a1",
                 [_ptag("tag_action", "动作")], "closed")
    persist_tags(session, "a1",
                 [_ptag(None, "闭环新词", origin="generated",
                        dir_id="dir_theme")], "websearch")
    s = persist_tags(session, "a1",
                     [_ptag(None, "新奖项", origin="generated",
                            dir_id="dir_genre")], "websearch")
    assert s.cleared == 1 and s.inserted == 1
    rows = session.query(PreAssetTag).order_by(PreAssetTag.origin).all()
    assert [r.origin for r in rows] == ["closed", "websearch"]
    assert rows[1].candidate_name == "新奖项"


def test_websearch_rerun_keeps_finalized(session):
    """已审核定稿的 websearch 行不被重跑覆盖或复活。"""
    persist_tags(session, "a1",
                 [_ptag(None, "第33届中国电影金鸡奖最佳故事片奖",
                        origin="generated", dir_id="dir_genre")], "websearch")
    row = session.query(PreAssetTag).one()
    row.review_status = "approved"
    session.commit()
    s = persist_tags(session, "a1",
                     [_ptag(None, "第33届中国电影金鸡奖最佳故事片奖",
                            origin="generated", dir_id="dir_genre")], "websearch")
    assert s.skipped_finalized == 1 and s.cleared == 0
    assert session.query(PreAssetTag).count() == 1


# ---------- 泛化值入库（联网多轮调用流程：同库内标签下多个实际值） ----------


def _seed_award_tag(session):
    """泛化值标签 g1 的父行（tag_id 外键指 tag_define，先补目录与定义）。"""
    session.add(TagCatalog(dir_id="dir_award", dir_name="获奖荣誉",
                           dir_type="dir_online", description="联网检索的奖项荣誉",
                           applicable_scope="content"))
    session.add(TagDefine(tag_id="g1", tag_name="获奖荣誉",
                          tag_type="val_generalized",
                          description="泛化值标签：一届颁奖礼可产出多个奖项",
                          dir_id="dir_award"))
    session.flush()


def _gtag(value: str) -> ProducedTag:
    return ProducedTag(origin="catalog", tag_id="g1", tag_name=value, candidate_type=None,
                       candidate_description=None, relevance_score=None, confidence=1.0,
                       evidence=[], dir_id="dir_award", tag_type="val_generalized")


def test_websearch_generalized_rows_keep_two_values_under_one_tag_id(session):
    _seed_award_tag(session)
    values = ["第33届中国电影金鸡奖最佳故事片奖", "第33届中国电影金鸡奖最佳导演奖"]
    summary = persist_tags(session, "a1", [_gtag(v) for v in values], "websearch")
    assert summary.inserted == 2
    rows = session.query(PreAssetTag).order_by(PreAssetTag.id).all()
    assert [(r.tag_id, r.candidate_name) for r in rows] == [("g1", values[0]), ("g1", values[1])]


def test_websearch_generalized_duplicate_in_batch_lands_once(session):
    _seed_award_tag(session)
    assert persist_tags(session, "a1", [_gtag("同一个奖"), _gtag("同一个奖")], "websearch").inserted == 1


def test_websearch_generalized_without_value_raises(session):
    _seed_award_tag(session)
    with pytest.raises(ValueError, match="泛化标签缺少实际值"):
        persist_tags(session, "a1", [_gtag("  ")], "websearch")
