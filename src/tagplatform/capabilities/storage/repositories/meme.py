"""独立热梗挂载。事务归审核服务。"""

from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import AssetMemeTag


class SqlAssetMemeRepository:
    def __init__(self, session: Session):
        self.session = session

    def list_by_asset(self, asset_id: str) -> list[AssetMemeTag]:
        return (
            self.session.query(AssetMemeTag)
            .filter_by(asset_id=asset_id)
            .order_by(AssetMemeTag.id)
            .all()
        )

    def upsert_meme_tag(
        self,
        *,
        asset_id: str,
        target_type: str,
        target_id: str,
        tag_name: str,
        description: str,
        evidence_json: str | None,
    ) -> AssetMemeTag:
        """以数据库唯一键仲裁重复挂载，外层审核事务负责提交。"""
        identity = dict(
            asset_id=asset_id, target_type=target_type, target_id=target_id, tag_name=tag_name
        )
        now = datetime.now(timezone.utc)
        values = dict(description=description, evidence_json=evidence_json, updated_at=now)
        query = self.session.query(AssetMemeTag).filter_by(**identity)
        # 在外层事务先执行 UPDATE，兼容 SQLite 的保存点语义及不支持 ON CONFLICT 的数据库。
        if not query.update(values, synchronize_session=False):
            try:
                with self.session.begin_nested():
                    self.session.add(AssetMemeTag(**identity, created_at=now, **values))
                    self.session.flush()
            except IntegrityError:
                if not query.update(values, synchronize_session=False):
                    raise
        return query.populate_existing().one()
