"""clear-reset Task 2 API 测试：③ 清空标签库 + 预览的契约（Task 8 修剪，
Task 14 收口）。

覆盖 spec §3.1/§3.3：counts 五键精确断言、preview 与 DELETE 同数、
409（running 生成 run 在途——磁盘 meta 守卫）/403（reviewer）/401
（未登录）、③ 后既有接口空库可用。

Task 8：①②④⑤ 端点（/assets/{id}/tags、/content/tags、/assets/{id}、
/assets、/content/clear-preview）随内容资产链下线删除，本文件只剩 ③
（DELETE /api/v1/tags + GET /api/v1/tags/clear-preview）。

Task 14 收口：DB 任务表删除——守卫改扫生成 run 磁盘 meta（running
run 在途 → 409，与 reset_orphan_runs 同一正典）；counts 契约收缩为
五键（标签数据两表 + 标签库两表）。
"""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from tests.users_fixture import become_reviewer

from tagplatform.capabilities.storage.models import (
    AssetTag,
    PreAssetTag,
    TagCatalog,
    TagDefine,
)

# admin 专属的两个端点（403/401 用例逐一探测）
_ENDPOINTS = [
    ("delete", "/api/v1/tags"),
    ("get", "/api/v1/tags/clear-preview"),
]


def _db(client):
    return client.app.state.session_factory()


def _seed(client):
    """m1 挂全链标签数据（资产无 DB 行——行自描述，作用域只按显式
    asset_id 过滤）。"""
    with _db(client) as s:
        s.add_all([
            PreAssetTag(asset_id="m1", target_type="content", target_id="m1",
                        tag_id="tag_action", origin="closed",
                        review_status="approved"),
            PreAssetTag(asset_id="m1", target_type="content",
                        target_id="m1", tag_id="tag_drama", origin="closed",
                        review_status="pending"),
            AssetTag(asset_id="m1", target_type="content", target_id="m1",
                     tag_id="tag_action", tag_name="动作"),
        ])
        s.commit()


def _make_running_run(client, run_id: str) -> Path:
    """在 client 的生成输出根下造一个 running run 目录（守卫的挡路对象）。"""
    root = Path(client.app.state.settings.generation_output_root)
    run_dir = root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "meta.json").write_text(
        json.dumps({"run_id": run_id, "status": "running"}), encoding="utf-8")
    return run_dir


def test_clear_library_endpoint(client):
    """③ 清空标签库：四表清零，run 磁盘产物不在删除半径。"""
    _seed(client)
    run_dir = _make_running_run(client, "run-20261208-070000-ab12")
    # 终态 run 不挡路（守卫只看 running）
    (run_dir / "meta.json").write_text(
        json.dumps({"run_id": "run-20261208-070000-ab12",
                    "status": "succeeded"}), encoding="utf-8")
    resp = client.delete("/api/v1/tags")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["counts"] == {
        "pre_asset_tag": 2, "asset_tag": 1, "asset_meme_tag": 0,
        "tag_define": 7, "tag_catalog": 5,
    }
    with _db(client) as s:
        for model in (PreAssetTag, AssetTag, TagDefine, TagCatalog):
            assert s.query(model).count() == 0
    # run 磁盘产物幸存（正典不在 DB 删除半径）
    assert (run_dir / "meta.json").is_file()


def test_tags_preview_endpoint(client):
    _seed(client)
    resp = client.get("/api/v1/tags/clear-preview")
    assert resp.status_code == 200
    body = resp.json()
    assert body["scope"] == "library"
    assert body["counts"]["tag_define"] == 7
    assert body["counts"]["tag_catalog"] == 5
    assert body["counts"]["pre_asset_tag"] == 2


def test_running_generation_run_409(client):
    """③ 清库守卫（Task 14 口径）：running 生成 run 在途 → 409。"""
    _seed(client)
    _make_running_run(client, "run-20261208-070001-cd34")
    blocked = client.delete("/api/v1/tags")
    assert blocked.status_code == 409
    assert "生成 run 正在执行" in blocked.json()["detail"]
    # 库未被动过（守卫挡在删除前）
    with _db(client) as s:
        assert s.query(TagDefine).count() == 7
    # run 跑完（meta 终态）后清库放行
    root = Path(client.app.state.settings.generation_output_root)
    (root / "run-20261208-070001-cd34" / "meta.json").write_text(
        json.dumps({"run_id": "run-20261208-070001-cd34",
                    "status": "succeeded"}), encoding="utf-8")
    assert client.delete("/api/v1/tags").status_code == 200


def test_library_clear_keeps_api_usable(client):
    _seed(client)
    assert client.delete("/api/v1/tags").status_code == 200
    tags = client.get("/api/v1/tags")
    assert tags.status_code == 200
    assert tags.json()["items"] == []
    assert client.get("/api/v1/tags").status_code == 200  # ③ 后库仍在


def test_admin_only_403(client):
    _seed(client)
    become_reviewer(client)
    for method, path in _ENDPOINTS:
        resp = getattr(client, method)(path)
        assert resp.status_code == 403, f"{method} {path} → {resp.status_code}"


def test_requires_login_401(client):
    _seed(client)
    anon = TestClient(client.app)  # 不进 lifespan、不登录
    for method, path in _ENDPOINTS:
        resp = getattr(anon, method)(path)
        assert resp.status_code == 401, f"{method} {path} → {resp.status_code}"
