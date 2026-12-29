"""审核操作 API 与审核列表/筛选 API 测试（v2：pre_asset_tag 单一数据源）。

审核操作（四动作业务语义——approve/reject 落终态、modify 改完直接
approved（v2 语义）、merge 并入库内既有标签与撞已挂标签 409——由
tests/test_review_service.py 覆盖，本文件只钉 API 协议契约）：
- approve 冒烟：行摘要形状固定（ASSET_TAG_KEYS）、状态落库、
  reviewer_id 取会话用户名（client fixture 已 admin 登录）；
- 重复审核 409、未知行 404、非法 action 422；
- modify：库内标签行 422 与新词候选行 200（审核列表/正式挂载同步）；
- 批量逐条独立：未知 id / 冲突 / 撞索引均 per-item ok=false，action 级
  422 整请求拒绝且零副作用。

审核列表：
- 八筛选参数（status/confidence_min/confidence_max/tag_type/mode/asset_id/
  origin/dir_id），默认 confidence 降序；
- tag_type 只来自库内标签（库外新词无类型），mode 与 origin 同义；
- 行形状含 target_type（本期恒 content）与 reviewer_id / review_comment。
"""

import json
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from tagplatform.capabilities.storage.models import PreAssetTag

_NOW = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)

# 行摘要键集契约（与 generation.py 的 AssetTagOut 同形）
ASSET_TAG_KEYS = {"candidate_sources", "id", "tag_name", "origin", "relevance_score", "confidence",
                  "review_status", "target_type", "target_id", "target_name", "dir_id", "dir_name",
                  "dir_path", "evidence", "tag_id", "candidate_name", "created_at"}

REVIEW_ITEM_KEYS = {"candidate_sources", "id", "asset_id", "asset_title", "tag_id", "tag_name", "origin",
                    "mode", "tag_type", "confidence", "relevance",
                    "review_status", "target_type", "target_id", "target_name", "dir_id", "dir_name",
                    "dir_path", "evidence", "reviewer_id",
                    "review_comment", "description",
                    "semantic_similarity_score", "content_relevance_score",
                    "content_relevance_normalized_score", "content_relevance_reason",
                    "evidence_sufficiency_score", "evidence_scores", "evidence_reasons",
                    "semantic_quality_score", "semantic_quality_reason", "tag_value_score",
                    "tag_value_scores", "tag_value_reasons", "quality_passed",
                    "quality_decision_reason"}

DETAIL_JSON = json.dumps({
    "version": 1,
    "evidence": [{
        "scene_id": "s1", "start_ms": 0, "end_ms": 100,
        "description": "证据", "url": None,
    }],
    "score_dimensions": {
        "semantic_similarity": {"score": 0.83},
        "content_relevance": {
            "score": 4, "normalized_score": 0.75, "reason": "相关",
        },
        "evidence_sufficiency": {
            "normalized_score": 0.875,
            "scores": {"desc": 5, "dialogue": 4},
            "reasons": {"desc": "描述", "dialogue": "台词"},
        },
    },
}, ensure_ascii=False)


def _seed_rows(client, count=1, origin="open") -> list[int]:
    """向 client fixture 的临时库播种 pending pre_asset_tag 行，返回行 id。"""
    factory = client.app.state.session_factory
    with factory() as s:
        # 行自描述资产（0023 起 asset_id 无资产行外键，无需播种父行）
        ids = []
        for i in range(count):
            row = PreAssetTag(
                asset_id="a1",
                target_type="content",
                target_id="a1",
                tag_id=None,
                candidate_name=f"候选{i}",
                candidate_description="候选描述",
                candidate_dir_id="dir_theme",
                origin=origin,
                relevance_score=None,
                confidence=0.8,
                detail_json=None,
                review_status="pending",
                created_at=_NOW,
                updated_at=_NOW,
            )
            s.add(row)
            s.flush()
            ids.append(row.id)
        s.commit()
    return ids


# ---------- 单条审核 ----------


def test_review_approve_returns_row_summary(client):
    """approve 200：响应形状固定、状态落库、reviewer_id 取会话用户名。"""
    (row_id,) = _seed_rows(client)
    resp = client.post(f"/api/v1/asset-tags/{row_id}/review",
                       json={"action": "approve"})
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == ASSET_TAG_KEYS
    assert body["id"] == row_id
    assert body["review_status"] == "approved"
    assert body["origin"] == "open"
    assert body["candidate_name"] == "候选0"
    assert body["target_type"] == "content"
    assert body["target_id"] == "a1"

    with client.app.state.session_factory() as s:
        from tagplatform.capabilities.storage.models import TagDefine

        row = s.get(PreAssetTag, row_id)
        assert row.reviewer_id == "admin"
        created = s.get(TagDefine, row.tag_id)
        assert created is not None and created.embedding is not None


def test_review_conflict_409(client):
    (row_id,) = _seed_rows(client)
    first = client.post(f"/api/v1/asset-tags/{row_id}/review",
                        json={"action": "approve"})
    assert first.status_code == 200
    second = client.post(f"/api/v1/asset-tags/{row_id}/review",
                         json={"action": "approve"})
    assert second.status_code == 409
    assert second.json()["detail"] == "该标签已被处理"


def test_review_unknown_id_404(client):
    resp = client.post("/api/v1/asset-tags/999/review",
                       json={"action": "approve"})
    assert resp.status_code == 404
    assert "999" in resp.json()["detail"]


def test_review_invalid_action_422(client):
    (row_id,) = _seed_rows(client)
    resp = client.post(f"/api/v1/asset-tags/{row_id}/review",
                       json={"action": "alien"})
    assert resp.status_code == 422
    with client.app.state.session_factory() as s:
        assert s.get(PreAssetTag, row_id).review_status == "pending"


# ---------- 落库撞部分唯一索引 ----------


def test_batch_review_index_conflict_per_item(client):
    """批量含撞索引条目：整请求 200，后撞条目 ok=false，行已回滚。"""
    ids = _seed_rows(client, count=2)
    resp = client.post("/api/v1/asset-tags/batch-review", json={
        "ids": ids, "action": "merge",
        "payload": {"merge_to_tag_id": "tag_action"}})
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert results[0] == {"id": ids[0], "ok": True, "detail": None}
    assert results[1]["ok"] is False
    assert results[1]["detail"] == "该资产已挂此标签"
    with client.app.state.session_factory() as s:
        statuses = {r.id: r.review_status for r in s.query(PreAssetTag).all()}
        assert statuses[ids[0]] == "approved"
        assert statuses[ids[1]] == "pending"


# ---------- 批量审核 ----------


def test_batch_review_per_item_independent(client):
    ids = _seed_rows(client, count=3)
    resp = client.post("/api/v1/asset-tags/batch-review", json={
        "ids": [ids[0], 999, ids[2]], "action": "approve"})
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert [r["id"] for r in results] == [ids[0], 999, ids[2]]
    assert results[0] == {"id": ids[0], "ok": True, "detail": None}
    assert results[1]["ok"] is False and "标签行不存在" in results[1]["detail"]
    assert results[2] == {"id": ids[2], "ok": True, "detail": None}

    with client.app.state.session_factory() as s:
        statuses = {r.id: r.review_status for r in s.query(PreAssetTag).all()}
        assert statuses[ids[0]] == "approved"
        assert statuses[ids[2]] == "approved"
        assert statuses[ids[1]] == "pending"


def test_batch_review_partial_conflict(client):
    ids = _seed_rows(client, count=2)
    first = client.post(f"/api/v1/asset-tags/{ids[0]}/review",
                        json={"action": "approve"})
    assert first.status_code == 200
    resp = client.post("/api/v1/asset-tags/batch-review", json={
        "ids": [ids[0], ids[1]], "action": "approve"})
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert results[0]["ok"] is False
    assert results[0]["detail"] == "该标签已被处理"
    assert results[1] == {"id": ids[1], "ok": True, "detail": None}


def test_batch_review_invalid_action_rejects_whole_request(client):
    ids = _seed_rows(client, count=2)
    resp = client.post("/api/v1/asset-tags/batch-review", json={
        "ids": ids, "action": "alien"})
    assert resp.status_code == 422
    with client.app.state.session_factory() as s:
        assert all(r.review_status == "pending"
                   for r in s.query(PreAssetTag).all())


def test_batch_review_empty_ids_422(client):
    resp = client.post("/api/v1/asset-tags/batch-review",
                       json={"ids": [], "action": "approve"})
    assert resp.status_code == 422


# ---------- 认证门槛 ----------


def test_review_requires_login(client):
    with TestClient(client.app) as fresh:
        assert fresh.post("/api/v1/asset-tags/1/review",
                          json={"action": "approve"}).status_code == 401
        assert fresh.post("/api/v1/asset-tags/batch-review",
                          json={"ids": [1], "action": "approve"}).status_code == 401
        assert fresh.get("/api/v1/review/items").status_code == 401
        assert fresh.get("/api/v1/review/filters").status_code == 401


# ---------- 审核列表与筛选 ----------


def _seed_list_scene(client) -> dict[str, int]:
    """两资产、两库内标签、closed/open 两任务、五行错开置信度与状态。

    - r1：新词"反转"，closed，conf 0.3，pending，带真实 evidence；
    - r2：库内 tag_action（动作/val_fixed），closed，conf 0.7，rel 0.9，pending；
    - r3：库内 tag_epic（史诗/val_generalized），open，conf 0.5，approved；
    - r4：新词"群像"，open，conf 0.95，rejected；
    - r5：新词"老友重逢"，open，conf 0.6，pending。
    """
    factory = client.app.state.session_factory
    with factory() as s:
        # 行自描述资产（0023 起 asset_id 无资产行外键；任务留痕列已删）
        s.flush()

        def _row(asset_id, **kw) -> int:
            base = dict(asset_id=asset_id, asset_name="悬疑片A" if asset_id == "a1" else "剧集B",
                        target_type="content",
                        target_id=asset_id, created_at=_NOW, updated_at=_NOW,
                        review_status="pending", detail_json=None)
            base.update(kw)
            row = PreAssetTag(**base)
            s.add(row)
            s.flush()
            return row.id

        ids = {
            "r1": _row("a1", candidate_name="反转", origin="closed",
                       candidate_description="候选描述", detail_json=DETAIL_JSON,
                       candidate_dir_id="dir_scene",
                       confidence=0.3, relevance_score=None),
            "r2": _row("a1", tag_id="tag_action", origin="closed",
                       relevance_score=0.9, confidence=0.7),
            "r3": _row("a2", tag_id="tag_epic", origin="open", confidence=0.5,
                       relevance_score=0.8, review_status="approved"),
            "r4": _row("a2", candidate_name="群像", origin="open",
                       candidate_dir_id="dir_char",
                       confidence=0.95, relevance_score=None,
                       review_status="rejected"),
            "r5": _row("a1", candidate_name="老友重逢", origin="open",
                       candidate_dir_id="dir_theme",
                       confidence=0.6, relevance_score=None),
        }
        s.commit()
    return ids


def test_review_items_default_ordering_and_row_shape(client):
    ids = _seed_list_scene(client)
    resp = client.get("/api/v1/review/items")
    assert resp.status_code == 200
    body = resp.json()
    assert body["page"] == 1 and body["total"] == 5
    assert [it["id"] for it in body["items"]] == [
        ids["r4"], ids["r2"], ids["r5"], ids["r3"], ids["r1"]]

    by_id = {it["id"]: it for it in body["items"]}
    r1 = by_id[ids["r1"]]
    assert set(r1.keys()) == REVIEW_ITEM_KEYS
    assert r1["tag_id"] is None
    assert r1["tag_name"] == "反转" and r1["tag_type"] is None  # 库外新词无类型
    assert r1["dir_id"] == "dir_scene" and r1["dir_name"] == "微观语义标签"
    assert r1["dir_path"] == "微观语义标签"
    assert r1["origin"] == "closed" and r1["mode"] == "closed"
    assert r1["asset_id"] == "a1" and r1["asset_title"] == "悬疑片A"
    assert r1["confidence"] == 0.3 and r1["relevance"] is None
    assert r1["review_status"] == "pending"
    assert r1["target_type"] == "content"
    assert r1["target_id"] == "a1"
    assert r1["evidence"] == [{"scene_id": "s1", "start_ms": 0, "end_ms": 100,
                               "description": "证据", "url": None}]
    assert r1["description"] == "候选描述"
    assert r1["semantic_similarity_score"] == 0.83
    assert r1["content_relevance_score"] == 4
    assert r1["content_relevance_normalized_score"] == 0.75
    assert r1["content_relevance_reason"] == "相关"
    assert r1["evidence_sufficiency_score"] == 0.875
    assert r1["evidence_scores"] == {"desc": 5, "dialogue": 4}
    assert r1["evidence_reasons"] == {"desc": "描述", "dialogue": "台词"}
    assert r1["semantic_quality_score"] is None
    assert r1["semantic_quality_reason"] is None
    assert r1["tag_value_score"] is None
    assert r1["tag_value_scores"] is None
    assert r1["tag_value_reasons"] is None
    assert r1["quality_passed"] is None
    assert r1["quality_decision_reason"] is None
    r2 = by_id[ids["r2"]]
    assert r2["tag_id"] == "tag_action"
    assert r2["tag_name"] == "动作" and r2["tag_type"] == "val_fixed"
    assert r2["dir_id"] == "dir_genre" and r2["dir_name"] == "主类型"
    assert r2["dir_path"] == "内容特征标签/主类型"
    assert r2["relevance"] == 0.9 and r2["reviewer_id"] is None
    r3 = by_id[ids["r3"]]
    assert r3["tag_name"] == "史诗" and r3["tag_type"] == "val_generalized"
    assert r3["origin"] == "open" and r3["review_status"] == "approved"
    r4 = by_id[ids["r4"]]
    assert r4["tag_type"] is None and r4["review_status"] == "rejected"
    r5 = by_id[ids["r5"]]
    assert r5["mode"] == "open"
    assert r5["description"] is None
    assert r5["evidence"] == []
    assert r5["semantic_similarity_score"] is None
    assert r5["content_relevance_score"] is None
    assert r5["content_relevance_normalized_score"] is None
    assert r5["content_relevance_reason"] is None
    assert r5["evidence_sufficiency_score"] is None
    assert r5["evidence_scores"] is None
    assert r5["evidence_reasons"] is None
    assert r5["semantic_quality_score"] is None
    assert r5["semantic_quality_reason"] is None
    assert r5["tag_value_score"] is None
    assert r5["tag_value_scores"] is None
    assert r5["tag_value_reasons"] is None
    assert r5["quality_passed"] is None
    assert r5["quality_decision_reason"] is None


def test_review_items_filter_status(client):
    ids = _seed_list_scene(client)
    resp = client.get("/api/v1/review/items", params={"status": "approved"})
    assert resp.json()["total"] == 1
    assert [it["id"] for it in resp.json()["items"]] == [ids["r3"]]

    resp = client.get("/api/v1/review/items", params={"status": "pending"})
    assert resp.json()["total"] == 3
    assert client.get("/api/v1/review/items",
                      params={"status": "nonexistent"}).json()["total"] == 0


def test_review_items_filter_confidence_bounds(client):
    ids = _seed_list_scene(client)
    resp = client.get("/api/v1/review/items", params={
        "confidence_min": 0.5, "confidence_max": 0.7})
    assert resp.json()["total"] == 3
    assert [it["id"] for it in resp.json()["items"]] == [
        ids["r2"], ids["r5"], ids["r3"]]
    assert client.get("/api/v1/review/items",
                      params={"confidence_min": 0.8}).json()["total"] == 1
    assert client.get("/api/v1/review/items",
                      params={"confidence_max": 0.5}).json()["total"] == 2


def test_review_items_filter_tag_type(client):
    """tag_type 只认库内标签：新词行无类型，不会被任何 tag_type 命中。"""
    ids = _seed_list_scene(client)
    resp = client.get("/api/v1/review/items", params={"tag_type": "val_fixed"})
    assert resp.json()["total"] == 1
    assert resp.json()["items"][0]["id"] == ids["r2"]

    resp = client.get("/api/v1/review/items",
                      params={"tag_type": "val_generalized"})
    assert resp.json()["total"] == 1
    assert resp.json()["items"][0]["id"] == ids["r3"]


def test_review_items_filter_dir_includes_children(client):
    """目录筛选含子目录：选 dir_content 能看到 dir_genre 下的行。"""
    ids = _seed_list_scene(client)
    resp = client.get("/api/v1/review/items", params={"dir_id": "dir_content"})
    # dir_genre（r2 动作、r3 史诗）+ dir_theme（r5 新词）
    assert resp.json()["total"] == 3
    assert {it["id"] for it in resp.json()["items"]} == {
        ids["r2"], ids["r3"], ids["r5"]}

    resp = client.get("/api/v1/review/items", params={"dir_id": "dir_theme"})
    assert resp.json()["total"] == 1
    assert resp.json()["items"][0]["id"] == ids["r5"]


def test_review_items_filter_asset_mode_and_origin(client):
    ids = _seed_list_scene(client)
    resp = client.get("/api/v1/review/items", params={"asset_id": "a1"})
    assert resp.json()["total"] == 3
    assert {it["id"] for it in resp.json()["items"]} == {
        ids["r1"], ids["r2"], ids["r5"]}

    assert {it["id"] for it in client.get(
        "/api/v1/review/items", params={"mode": "closed"}).json()["items"]} == {
        ids["r1"], ids["r2"]}
    assert {it["id"] for it in client.get(
        "/api/v1/review/items", params={"mode": "open"}).json()["items"]} == {
        ids["r3"], ids["r4"], ids["r5"]}
    assert client.get("/api/v1/review/items",
                      params={"origin": "closed"}).json()["total"] == 2
    assert client.get("/api/v1/review/items",
                      params={"origin": "open"}).json()["total"] == 3
    assert client.get("/api/v1/review/items", params={
        "asset_id": "a1", "origin": "closed"}).json()["total"] == 2


def test_review_items_pagination(client):
    ids = _seed_list_scene(client)
    resp = client.get("/api/v1/review/items", params={"page": 2, "page_size": 2})
    body = resp.json()
    assert body["page"] == 2 and body["total"] == 5
    assert [it["id"] for it in body["items"]] == [ids["r5"], ids["r3"]]

    resp = client.get("/api/v1/review/items", params={"page": 3, "page_size": 2})
    assert [it["id"] for it in resp.json()["items"]] == [ids["r1"]]
    assert resp.json()["total"] == 5

    resp = client.get("/api/v1/review/items", params={"page": 4, "page_size": 2})
    assert resp.json()["items"] == [] and resp.json()["total"] == 5


def test_modify_rejected_on_catalog_row_and_synced_on_candidate_row(client):
    """库内已有标签行禁止 modify（422）；新词候选行 modify 后审核列表、任务详情与资产标签同步。"""
    factory = client.app.state.session_factory
    with factory() as s:
        s.flush()
        catalog_row = PreAssetTag(asset_id="a_mod", target_type="content",
                                  target_id="a_mod", tag_id="tag_action",
                                  origin="closed", confidence=0.8,
                                  detail_json=None, review_status="pending",
                                   created_at=_NOW, updated_at=_NOW)
        cand_row = PreAssetTag(asset_id="a_mod", target_type="content",
                               target_id="a_mod", tag_id=None,
                               candidate_name="原始新词", candidate_description="原始定义",
                               candidate_dir_id="dir_theme",
                               origin="open", confidence=0.7,
                               detail_json=None, review_status="pending",
                                created_at=_NOW, updated_at=_NOW)
        s.add_all([catalog_row, cand_row])
        s.flush()
        catalog_id, cand_id = catalog_row.id, cand_row.id
        s.commit()

    # 库内已有标签行禁止 modify → 422 且状态不变
    rejected = client.post(f"/api/v1/asset-tags/{catalog_id}/review", json={
        "action": "modify", "payload": {"tag_name": "动作改"}})
    assert rejected.status_code == 422
    assert "库内已有标签不支持审核修改" in rejected.json()["detail"]

    # 新词候选行 modify → 200，并同步写入 tag_define 与 asset_tag
    modified = client.post(f"/api/v1/asset-tags/{cand_id}/review", json={
        "action": "modify", "payload": {"tag_name": "修正新词"}})
    assert modified.status_code == 200
    assert modified.json()["tag_name"] == "修正新词"

    items = {it["id"]: it for it in client.get("/api/v1/review/items").json()["items"]}
    assert items[catalog_id]["tag_id"] == "tag_action"
    assert items[catalog_id]["review_status"] == "pending"
    assert items[cand_id]["tag_name"] == "修正新词"
    # 修改同步写 tag_define 与正式挂载（asset_tag 行——挂载视图端点已随
    # 旧任务链退役，DB 断言挂载名）
    from tagplatform.capabilities.storage.models import AssetTag

    with client.app.state.session_factory() as s:
        mounts = s.query(AssetTag).filter(AssetTag.asset_id == "a_mod").all()
        assert [m.tag_name for m in mounts] == ["修正新词"]


def test_bad_evidence_degrades_to_empty_list(client):
    factory = client.app.state.session_factory
    with factory() as s:
        s.flush()
        s.add(PreAssetTag(
            asset_id="a_bad", target_type="content", target_id="a_bad",
            candidate_name="坏证据行", origin="closed", confidence=0.4,
            detail_json='{"version": 1, "evidence": [{"scene_id": "s1"}]}',
            review_status="pending",
            created_at=_NOW, updated_at=_NOW))
        s.commit()

    listing = client.get("/api/v1/review/items").json()
    assert listing["total"] == 1
    assert listing["items"][0]["evidence"] == []

    # 详情行（审核列表同一装配口径）对坏证据同样降级为空列表不 500
    detail = client.get("/api/v1/review/items?asset_id=a_bad")
    assert detail.status_code == 200
    assert detail.json()["items"][0]["evidence"] == []


def test_review_filters_endpoint(client):
    _seed_list_scene(client)
    resp = client.get("/api/v1/review/filters")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"tag_types", "statuses", "modes", "dirs"}
    assert body["tag_types"] == ["val_fixed", "val_generalized"]
    assert body["statuses"] == ["pending", "approved", "rejected"]
    assert body["modes"] == ["closed", "open", "websearch"]
    dirs = {d["dir_id"]: d for d in body["dirs"]}
    assert dirs["dir_theme"]["applicable_scope"] == "content"
    assert dirs["dir_theme"]["dir_type"] == "dir_dynamic"
    assert dirs["dir_scene"]["applicable_scope"] == "scene"
    assert dirs["dir_char"]["applicable_scope"] == "character"
    assert dirs["dir_genre"]["path"] == "内容特征标签/主类型"


def test_review_items_hides_system_auto_rows(client):
    """库内命中（同名/判重）是后端自动处理，不进审核中心列表。

    这两类行仍留在 pre_asset_tag 里供 `GET /assets/{id}/tags` 展示"已通过标签"，
    但审核列表按 reviewer_id='system' 排除——它们没有可审的东西（审核表也没有
    标签属性字段，类型无从显示）。
    """
    _seed_list_scene(client)
    factory = client.app.state.session_factory
    with factory() as s:
        s.add(PreAssetTag(
            asset_id="a1", target_type="content", target_id="a1",
            tag_id="tag_revenge", candidate_name=None, candidate_dir_id=None,
            candidate_alias="报仇", origin="open",
            relevance_score=0.9, confidence=0.99, detail_json=None,
            review_status="approved", reviewer_id="system",
            review_comment="系统自动并入库内标签「复仇」，原名「报仇」记为别名候选",
            created_at=_NOW, updated_at=_NOW))
        s.commit()

    body = client.get("/api/v1/review/items?status=approved").json()
    assert [it["reviewer_id"] for it in body["items"]] == [None]
    assert body["total"] == 1
    # 全量列表同样不含系统行（5 行种子 + 1 行系统行 → 仍是 5）
    assert client.get("/api/v1/review/items?page_size=50").json()["total"] == 5


def test_review_items_closed_ordered_by_confidence_desc(client):
    """闭环筛选时按置信度从高到低排列（null 置后）。"""
    _seed_list_scene(client)
    factory = client.app.state.session_factory
    with factory() as s:
        s.add(PreAssetTag(
            asset_id="a1", target_type="content", target_id="a1",
            tag_id=None, candidate_name="低相关闭环", candidate_dir_id="dir_genre",
            origin="closed", relevance_score=0.61, confidence=0.95,
            detail_json=None, review_status="pending",
            created_at=_NOW, updated_at=_NOW))
        s.add(PreAssetTag(
            asset_id="a1", target_type="content", target_id="a1",
            tag_id=None, candidate_name="暂无评分", candidate_dir_id="dir_genre",
            origin="closed", relevance_score=1.0, confidence=None,
            detail_json=None, review_status="pending",
            created_at=_NOW, updated_at=_NOW))
        s.commit()

    body = client.get("/api/v1/review/items", params={"origin": "closed"}).json()
    confidences = [item["confidence"] for item in body["items"]]
    assert confidences == [0.95, 0.7, 0.3, None]


def test_open_meme_directory_in_queue_and_approval(client):
    from tagplatform.capabilities.storage.models import AssetMemeTag
    from tagplatform.services.generation.base import ProducedTag
    from tagplatform.services.generation.persist import persist_tags

    factory = client.app.state.session_factory
    with factory() as session:
        tag = ProducedTag("generated", None, "本片称呼", None, "释义", None, 0.8, [],
                          target_type="scene", target_id="s1", candidate_sources=["web_derived"])
        persist_tags(session, "a1", [tag], "open")
        session.commit()

    item, = client.get("/api/v1/review/items").json()["items"]
    url = f"/api/v1/asset-tags/{item['id']}/review"
    response = client.post(url, json={"action": "approve"})
    assert response.status_code == 200
    for value in (item, response.json()):
        assert value["dir_id"] is None
        assert value["dir_name"] == value["dir_path"] == "热梗"
        assert value["candidate_sources"] == ["web_derived"]
    with factory() as session:
        assert session.query(AssetMemeTag).one().target_id == "s1"


def test_review_api_character_item_queue_and_approval(client):
    from tagplatform.capabilities.storage.models import AssetTag
    from tagplatform.services.generation.base import ProducedTag
    from tagplatform.services.generation.persist import persist_tags

    factory = client.app.state.session_factory
    with factory() as session:
        persist_tags(
            session,
            "a1",
            [
                ProducedTag(
                    "generated", None, "细致严谨", None, "注重细节", None, 0.88, [],
                    level="character", dir_id="dir_char", target_type="character",
                    target_id="C01", target_name="林舟",
                    candidate_sources=["character"],
                ),
                ProducedTag(
                    "generated", None, "神秘", None, "无快照旧行", None, 0.80, [],
                    level="character", dir_id="dir_char", target_type="character",
                    target_id="C99", target_name=None,
                    candidate_sources=["character"],
                ),
            ],
            "open",
            asset_name="渡口",
        )
        session.commit()

    items = client.get("/api/v1/review/items", params={"asset_id": "a1"}).json()["items"]
    by_tid = {it["target_id"]: it for it in items}
    assert set(by_tid["C01"].keys()) == REVIEW_ITEM_KEYS
    assert by_tid["C01"]["target_type"] == "character"
    assert by_tid["C01"]["target_name"] == "林舟"
    assert by_tid["C01"]["candidate_sources"] == ["character"]
    assert by_tid["C99"]["target_name"] is None

    resp = client.post(f"/api/v1/asset-tags/{by_tid['C01']['id']}/review", json={"action": "approve"})
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == ASSET_TAG_KEYS
    assert body["target_type"] == "character"
    assert body["target_id"] == "C01"
    assert body["target_name"] == "林舟"
    with factory() as session:
        mount = session.query(AssetTag).filter_by(asset_id="a1", target_type="character", target_id="C01").one()
        assert mount.tag_name == "细致严谨"
        assert mount.target_name == "林舟"
