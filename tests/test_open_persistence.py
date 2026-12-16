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
