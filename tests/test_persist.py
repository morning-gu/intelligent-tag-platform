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
- 契约校验：catalog 缺 tag_id / generated 缺 dir_id / 未知 origin → ValueError。
"""

import json

import pytest

from tagplatform.capabilities.storage.models import (
    AssetTag,
    MediaAsset,
    PreAssetTag,
    TagGenerationTask,
)
from tagplatform.services.generation import Evidence, ProducedTag
from tagplatform.services.generation.persist import PersistSummary, persist_tags
from tagplatform.services.generation.provenance import CandidateProvenance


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


@pytest.fixture(autouse=True)
def _seed_fk_parents(session):
    # task_id 外键父行（旧任务链留痕列，T14 删除）；MediaAsset 行是
    # tag_generation_task.asset_id 外键的父行（pre_asset_tag.asset_id 自
    # 0023 起无外键——行自描述资产）
    session.add(MediaAsset(asset_id="a1", asset_type="movie", title="测试影片"))
    session.add_all([
        TagGenerationTask(task_id="t1", asset_id="a1", mode="closed",
                          status="succeeded"),
        TagGenerationTask(task_id="t2", asset_id="a1", mode="closed",
                          status="succeeded"),
    ])
    session.commit()


def test_closed_catalog_lands_pending(session):
    """closed 任务库内命中也入审：pending、无审核人、不写正式挂载。"""
    s = persist_tags(session, "a1", "t1", [_ptag("tag_action", "动作")], "closed")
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
    s = persist_tags(session, "a1", "t1",
                     [_ptag("tag_revenge", "复仇", alias="报仇雪恨")], "closed")
    row = session.query(PreAssetTag).one()
    assert s.inserted == 1 and s.auto_approved == 0
    assert row.review_status == "pending"
    assert row.candidate_alias == "报仇雪恨"


def test_open_catalog_hit_is_auto_approved(session):
    """open 任务库内命中沿用 v2 口径：系统自动通过并同步挂载。"""
    s = persist_tags(session, "a1", "t1", [_ptag("tag_action", "动作")], "open")
    row = session.query(PreAssetTag).one()
    assert s == PersistSummary(cleared=0, inserted=1, skipped_finalized=0,
                               auto_approved=1, mounted=1)
    assert row.review_status == "approved"
    assert row.reviewer_id == "system"
    assert "同名" in (row.review_comment or "")
    # 自动通过同时写正式挂载（资产详情读 asset_tag，不能只靠 pre 行）
    mount = session.query(AssetTag).one()
    assert mount.tag_id == "tag_action" and mount.tag_name == "动作"


def test_open_mount_retains_web_provenance_on_rerun(session):
    tag = _ptag("tag_action", "动作")
    tag.candidate_sources = ["film"]
    persist_tags(session, "a1", "t1", [tag], "open")
    session.commit()

    tag.candidate_sources = ["web"]
    tag.web_memes = [{
        "term": "网络说法", "hint": "说法释义", "category": "generic",
        "scope": "this_film", "film_link": "桥段线索", "usage_claim": "真实用法",
        "confidence": "corroborated",
        "evidence": [{"url": "https://example.com/a", "title": "标题", "quotation": "引文"}],
    }]
    for _ in range(2):
        summary = persist_tags(session, "a1", "t2", [tag], "open")
        session.commit()
        assert summary.inserted == 0 and summary.skipped_finalized == 1

    review_row = session.query(PreAssetTag).one()
    assert review_row.task_id == "t1" and review_row.review_status == "approved"
    # provenance 随 pre 行落库（挂载视图读侧经 pre 行回填——asset_tag 不存来源）
    provenance = CandidateProvenance.from_storage(
        review_row.candidate_provenance_json)
    assert provenance.candidate_sources == ["film", "web"]
    assert [meme.model_dump() for meme in provenance.web_memes] == tag.web_memes


def test_open_catalog_similar_records_alias(session):
    s = persist_tags(session, "a1", "t1",
                     [_ptag("tag_revenge", "复仇", alias="报仇雪恨")], "open")
    row = session.query(PreAssetTag).one()
    assert s.auto_approved == 1
    assert row.candidate_alias == "报仇雪恨"
    assert "别名候选" in (row.review_comment or "")


def test_scene_scope_mounts_on_scene(session):
    persist_tags(session, "a1", "t1",
                 [_ptag("tag_twist", "剧情反转", target_type="scene",
                        target_id="scene_001")], "closed")
    row = session.query(PreAssetTag).one()
    assert (row.target_type, row.target_id) == ("scene", "scene_001")


def test_generated_candidate_lands_pending_with_dir(session):
    s = persist_tags(session, "a1", "t1",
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
        persist_tags(session, "a1", "t1",
                     [_ptag(None, "多线叙事", origin="generated")], "open")


def test_rerun_replaces_pending_generated(session):
    persist_tags(session, "a1", "t1",
                 [_ptag(None, "多线叙事", origin="generated", dir_id="dir_theme",
                        conf=0.95)], "open")
    s = persist_tags(session, "a1", "t2",
                     [_ptag(None, "多线叙事", origin="generated", dir_id="dir_theme",
                            conf=0.5)], "open")
    row = session.query(PreAssetTag).one()
    assert s.cleared == 1 and s.inserted == 1
    assert row.confidence == 0.5 and row.task_id == "t2"


def test_rerun_replaces_pending_catalog(session):
    """closed 重跑替换 pending 行：值刷新（closed 全量入审后的重跑语义）。"""
    persist_tags(session, "a1", "t1", [_ptag("tag_action", "动作", conf=0.95)],
                 "closed")
    s = persist_tags(session, "a1", "t2", [_ptag("tag_action", "动作", conf=0.5)],
                     "closed")
    row = session.query(PreAssetTag).one()
    assert s.cleared == 1 and s.inserted == 1
    assert row.review_status == "pending"
    assert row.confidence == 0.5 and row.task_id == "t2"


def test_rerun_keeps_finalized_catalog(session):
    """人工已定稿的 closed 行重跑不覆盖：approved/rejected 都跳过。"""
    persist_tags(session, "a1", "t1", [_ptag("tag_action", "动作", conf=0.95)],
                 "closed")
    session.query(PreAssetTag).one().review_status = "approved"
    session.commit()
    s = persist_tags(session, "a1", "t2", [_ptag("tag_action", "动作", conf=0.5)],
                     "closed")
    row = session.query(PreAssetTag).one()
    assert s.skipped_finalized == 1
    assert row.confidence == 0.95 and row.task_id == "t1"


def test_open_rerun_keeps_auto_approved(session):
    """open 系统自动通过的行是定稿行：重跑不覆盖（避免置信度来回跳）。"""
    persist_tags(session, "a1", "t1", [_ptag("tag_action", "动作", conf=0.95)],
                 "open")
    s = persist_tags(session, "a1", "t2", [_ptag("tag_action", "动作", conf=0.5)],
                     "open")
    row = session.query(PreAssetTag).one()
    assert s.skipped_finalized == 1
    assert row.confidence == 0.95 and row.task_id == "t1"


def test_rerun_keeps_rejected(session):
    persist_tags(session, "a1", "t1",
                 [_ptag(None, "多线叙事", origin="generated", dir_id="dir_theme")],
                 "open")
    session.query(PreAssetTag).one().review_status = "rejected"
    session.commit()
    s = persist_tags(session, "a1", "t2",
                     [_ptag(None, "多线叙事", origin="generated",
                            dir_id="dir_theme", conf=0.5)], "open")
    row = session.query(PreAssetTag).one()
    assert s.skipped_finalized == 1
    assert row.review_status == "rejected"


def test_origin_isolation(session):
    """closed 的待审行不被 open 重跑清掉（两模式各管各的未审行）。"""
    persist_tags(session, "a1", "t1",
                 [_ptag(None, "闭环新词", origin="generated", dir_id="dir_theme")],
                 "closed")
    persist_tags(session, "a1", "t2",
                 [_ptag(None, "多线叙事", origin="generated", dir_id="dir_theme")],
                 "open")
    assert session.query(PreAssetTag).count() == 2
    s = persist_tags(session, "a1", "t2",
                     [_ptag(None, "多线叙事", origin="generated",
                            dir_id="dir_theme")], "open")
    assert s.cleared == 1 and session.query(PreAssetTag).count() == 2


def test_duplicate_in_batch_lands_once(session):
    """同一批里的重复产出只落一行（库内唯一索引 + 逐条存在性检查）。"""
    s = persist_tags(session, "a1", "t1",
                     [_ptag("tag_action", "动作"),
                      _ptag("tag_action", "动作", conf=0.4)], "closed")
    assert s.inserted == 1
    assert session.query(PreAssetTag).count() == 1


def test_persist_writes_evidence_json_and_timestamps(session):
    persist_tags(session, "a1", "t1", [_ptag("tag_action", "动作")], "closed")
    row = session.query(PreAssetTag).one()
    assert json.loads(row.evidence_json) == [
        {"scene_id": "scene_001", "start_ms": 1000, "end_ms": 2000,
         "description": "证据", "url": None}
    ]
    assert row.created_at is not None and row.updated_at is not None


def test_persist_catalog_without_tag_id_raises(session):
    with pytest.raises(ValueError):
        persist_tags(session, "a1", "t1", [_ptag(None)], "closed")


def test_persist_unknown_origin_raises(session):
    with pytest.raises(ValueError):
        persist_tags(session, "a1", "t1", [_ptag("tag_action")], "alien")


def test_websearch_catalog_hit_lands_pending(session):
    """websearch 的素材来源命中库内也不自动通过：联网线索必须过人工。"""
    s = persist_tags(session, "a1", "t1",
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
        session, "a1", "t1",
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
    persist_tags(session, "a1", "t1",
                 [_ptag("tag_action", "动作")], "closed")
    persist_tags(session, "a1", "t1",
                 [_ptag(None, "闭环新词", origin="generated",
                        dir_id="dir_theme")], "websearch")
    s = persist_tags(session, "a1", "t1",
                     [_ptag(None, "新奖项", origin="generated",
                            dir_id="dir_genre")], "websearch")
    assert s.cleared == 1 and s.inserted == 1
    rows = session.query(PreAssetTag).order_by(PreAssetTag.origin).all()
    assert [r.origin for r in rows] == ["closed", "websearch"]
    assert rows[1].candidate_name == "新奖项"


def test_websearch_rerun_keeps_finalized(session):
    """已审核定稿的 websearch 行不被重跑覆盖或复活。"""
    persist_tags(session, "a1", "t1",
                 [_ptag(None, "第33届中国电影金鸡奖最佳故事片奖",
                        origin="generated", dir_id="dir_genre")], "websearch")
    row = session.query(PreAssetTag).one()
    row.review_status = "approved"
    session.commit()
    s = persist_tags(session, "a1", "t1",
                     [_ptag(None, "第33届中国电影金鸡奖最佳故事片奖",
                            origin="generated", dir_id="dir_genre")], "websearch")
    assert s.skipped_finalized == 1 and s.cleared == 0
    assert session.query(PreAssetTag).count() == 1
