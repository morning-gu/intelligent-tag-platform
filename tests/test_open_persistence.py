from tagplatform.capabilities.storage.repositories.meme import SqlAssetMemeRepository
from tagplatform.services.tags.reset import clear_library


def test_meme_isolation_and_clear(session):
    repo = SqlAssetMemeRepository(session)
    for asset in ("one", "two", "one"):
        repo.upsert_meme_tag(asset_id=asset, target_type="content", target_id=asset,
                             tag_name="独立梗", description="释义", evidence_json=None)
    assert len(repo.list_by_asset("one")) == 1
    assert clear_library(session, dry_run=True)["asset_meme_tag"] == 2
    assert clear_library(session)["asset_meme_tag"] == 2
    assert not repo.list_by_asset("two")
