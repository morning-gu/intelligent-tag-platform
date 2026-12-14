"""独立热梗挂载。事务归审核服务。"""
from datetime import datetime

from sqlalchemy.orm import Session

from ..models import AssetMemeTag


class SqlAssetMemeRepository:
    def __init__(self, session: Session):
        self.session = session

    def list_by_asset(self, asset_id: str) -> list[AssetMemeTag]:
        return self.session.query(AssetMemeTag).filter_by(asset_id=asset_id).order_by(AssetMemeTag.id).all()

    def upsert_meme_tag(self, *, asset_id: str, target_type: str, target_id: str,
                        tag_name: str, description: str, evidence_json: str | None) -> AssetMemeTag:
        key = dict(asset_id=asset_id, target_type=target_type, target_id=target_id, tag_name=tag_name)
        row = self.session.query(AssetMemeTag).filter_by(**key).one_or_none()
        now = datetime.now()
        if row is None:
            row = AssetMemeTag(**key, created_at=now)
            self.session.add(row)
        row.description = description
        row.evidence_json = evidence_json
        row.updated_at = now
        self.session.flush()
        return row
