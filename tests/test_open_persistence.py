import pytest

from tagplatform.capabilities.storage.models import AssetTag, PreAssetTag, TagDefine
from tagplatform.capabilities.storage.repositories.meme import SqlAssetMemeRepository
from tagplatform.services.eval.metrics import tag_dir_coverage
from tagplatform.services.generation.base import ProducedTag
from tagplatform.services.generation.persist import persist_tags
from tagplatform.services.generation.provenance import is_derived_meme_row
from tagplatform.services.generation.review.service import apply_review
from tagplatform.services.tags.reset import clear_library


def test_meme_isolation_and_clear(session):
    repo = SqlAssetMemeRepository(session)
    for asset in ("one", "two", "one"):
        repo.upsert_meme_tag(
            asset_id=asset,
            target_type="content",
            target_id=asset,
            tag_name="独立梗",
            description="释义",
            evidence_json=None,
        )
    assert len(repo.list_by_asset("one")) == 1
    assert clear_library(session, dry_run=True)["asset_meme_tag"] == 2
    assert clear_library(session)["asset_meme_tag"] == 2
    assert not repo.list_by_asset("two")


@pytest.mark.parametrize("action", ["approve", "modify", "reject"])
def test_private_approval_and_repeat(session, action):
    original = session.query(TagDefine).count()
    tag = ProducedTag(
        "generated",
        None,
        "专属称呼",
        None,
        "定义",
        None,
        0.8,
        [],
        target_type="scene",
        target_id="s",
        candidate_sources=["web_derived"],
    )
    persist_tags(session, "movie", [tag], "open")
    session.commit()
    row = session.query(PreAssetTag).one()
    assert is_derived_meme_row(row)
    assert row.tag_id is row.candidate_dir_id is None
    for invalid, payload in [("merge", {}), ("modify", {"dir_id": "dir_theme"})]:
        with pytest.raises(ValueError, match="影片独立热梗"):
            apply_review(session, row.id, invalid, "alice", payload)
    apply_review(
        session, row.id, action, "alice", {"candidate_name": "新称呼", "description": "新定义"}
    )
    assert session.query(TagDefine).count() == original
    assert session.query(AssetTag).count() == 0
    items = SqlAssetMemeRepository(session).list_by_asset("movie")
    assert len(items) == int(action != "reject")
    if action == "modify":
        assert (items[0].tag_name, items[0].description) == ("新称呼", "新定义")
        tag.tag_name = "新称呼"
    assert tag_dir_coverage(session) == [
        dict(dir_name="热梗", total=1, approved=int(action != "reject"))
    ]
    assert persist_tags(session, "movie", [tag], "open").skipped_finalized == 1


def test_missing_dir_does_not_imply_private(session):
    tag = ProducedTag(
        "generated",
        None,
        "普通新词",
        None,
        "定义",
        None,
        0.8,
        [],
        candidate_sources=["web_generic"],
    )
    with pytest.raises(ValueError, match="候选目录"):
        persist_tags(session, "m", [tag], "open")


def test_meme_update_and_rollback(session):
    repo = SqlAssetMemeRepository(session)

    def write(description):
        return repo.upsert_meme_tag(
            asset_id="film",
            target_type="scene",
            target_id="s",
            tag_name="词",
            description=description,
            evidence_json=None,
        )

    original = write("初稿")
    session.commit()
    assert write("新稿").id == original.id
    assert original.description == "新稿"
    session.rollback()
    assert repo.list_by_asset("film")[0].description == "初稿"


def test_open_scene_tag_persist_review_and_queue_multi_scene_mounts(session):
    from tagplatform.orchestration.review import list_review_queue

    tags = [
        # 同一个库内场景标签挂载到两个不同场景 -> 均自动通过并分别写入 asset_tag
        ProducedTag(
            "catalog", "tag_twist", "剧情反转", None, None, 1.0, 0.9, [],
            level="scene", dir_id="dir_scene", target_type="scene", target_id="s1",
            candidate_sources=["stage1"],
        ),
        ProducedTag(
            "catalog", "tag_twist", "剧情反转", None, None, 1.0, 0.9, [],
            level="scene", dir_id="dir_scene", target_type="scene", target_id="s2",
            candidate_sources=["stage1"],
        ),
        # 同一个新词场景标签挂载到两个不同场景 -> 均入审且各自保留 target_id
        ProducedTag(
            "generated", None, "极限反杀", None, "逆境中完成反击", None, 0.85, [],
            level="scene", dir_id="dir_scene", target_type="scene", target_id="s1",
            candidate_sources=["stage1"],
        ),
        ProducedTag(
            "generated", None, "极限反杀", None, "逆境中完成反击", None, 0.85, [],
            level="scene", dir_id="dir_scene", target_type="scene", target_id="s2",
            candidate_sources=["stage1"],
        ),
    ]
    summary = persist_tags(session, "movie_scene", tags, "open", asset_name="场景片")
    session.commit()
    assert summary.inserted == 4
    assert summary.auto_approved == 2 and summary.mounted == 2

    queue = list_review_queue(session, "pending", None, None, None, "open", "movie_scene", None, None, 1, 20)
    assert len(queue.items) == 2
    assert [(i.tag_name, i.target_type, i.target_id) for i in queue.items] == [
        ("极限反杀", "scene", "s1"),
        ("极限反杀", "scene", "s2"),
    ]

    for item in queue.items:
        apply_review(session, item.id, "approve", "alice", None)
    defines = session.query(TagDefine).filter_by(dir_id="dir_scene", tag_name="极限反杀").all()
    assert len(defines) == 1
    mounts = (
        session.query(AssetTag)
        .filter_by(asset_id="movie_scene", target_type="scene")
        .order_by(AssetTag.tag_name, AssetTag.target_id)
        .all()
    )
    assert [(m.tag_name, m.target_id) for m in mounts] == [
        ("剧情反转", "s1"),
        ("剧情反转", "s2"),
        ("极限反杀", "s1"),
        ("极限反杀", "s2"),
    ]


def test_open_character_tag_persist_review_and_multi_character_mounts(session):
    from tagplatform.orchestration.review import list_review_queue

    tags = [
        # 两位不同角色命中同一库内角色标签 -> 自动通过并分别落两条 asset_tag，携带角色姓名快照
        ProducedTag(
            "catalog", "tag_hero", "英雄", None, None, 1.0, 0.9, [],
            level="character", dir_id="dir_char", target_type="character", target_id="c1",
            target_name="林舟", candidate_sources=["character"],
        ),
        ProducedTag(
            "catalog", "tag_hero", "英雄", None, None, 1.0, 0.9, [],
            level="character", dir_id="dir_char", target_type="character", target_id="c2",
            target_name="许宁", candidate_sources=["character"],
        ),
        # 两位不同角色产出同一新词 -> 均进入审核队列，审核通过后共用一条 tag_define、落两条 asset_tag
        ProducedTag(
            "generated", None, "细致严谨", None, "注重细节并反复核实", None, 0.85, [],
            level="character", dir_id="dir_char", target_type="character", target_id="c1",
            target_name="林舟", candidate_sources=["character"],
        ),
        ProducedTag(
            "generated", None, "细致严谨", None, "注重细节并反复核实", None, 0.85, [],
            level="character", dir_id="dir_char", target_type="character", target_id="c2",
            target_name="许宁", candidate_sources=["character"],
        ),
    ]
    summary = persist_tags(session, "movie_char", tags, "open", asset_name="渡口")
    session.commit()
    assert summary.inserted == 4
    assert summary.auto_approved == 2 and summary.mounted == 2

    queue = list_review_queue(session, "pending", None, None, None, "open", "movie_char", None, None, 1, 20)
    assert len(queue.items) == 2
    assert [(i.tag_name, i.target_type, i.target_id, i.target_name, i.candidate_sources) for i in queue.items] == [
        ("细致严谨", "character", "c1", "林舟", ["character"]),
        ("细致严谨", "character", "c2", "许宁", ["character"]),
    ]

    for item in queue.items:
        apply_review(session, item.id, "approve", "alice", None)
    defines = session.query(TagDefine).filter_by(dir_id="dir_char", tag_name="细致严谨").all()
    assert len(defines) == 1
    mounts = (
        session.query(AssetTag)
        .filter_by(asset_id="movie_char", target_type="character")
        .order_by(AssetTag.tag_name, AssetTag.target_id)
        .all()
    )
    assert [(m.tag_name, m.target_id, m.target_name) for m in mounts] == [
        ("细致严谨", "c1", "林舟"),
        ("细致严谨", "c2", "许宁"),
        ("英雄", "c1", "林舟"),
        ("英雄", "c2", "许宁"),
    ]
