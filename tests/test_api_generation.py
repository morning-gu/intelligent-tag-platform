"""生成任务 API 测试（Task 9）。

覆盖契约（错误映射约定见 brief）：
- POST /api/v1/generation/tasks：端到端同步执行（conftest client fixture
  generation_workers=0，submit 返回即执行完）——closed 模式成功路径
  （响应 tasks 状态 succeeded、详情 results 取 pre_asset_tag、
  /assets/{id}/tags 仅 approved 挂载）、open 模式 mtg 产线成功路径
  （全部 open 自由候选行：origin=open、candidate_name 原文、tag_id 空）、
  mode 未知 422（列可用 mode）、资产未识别 422（自身及父链均无
  content_json；场景子资产则会归并到所属影片，归并后去重）、空 asset_ids
    422、未知资产 404；websearch 模式（只凭片名）不要求 content_json——
    奖项落「属性类标签/获奖情况/荣誉」新词候审、素材来源只取「内容类标签/
    素材来源」既有词，两个落点目录缺失则任务成功但零产出；
- GET /api/v1/generation/tasks：status/mode/asset_id 过滤 + created_at
  降序（task_id 决胜）+ limit/offset 分页；
- GET /api/v1/generation/tasks/{task_id}：详情 + results 摘要（tag_name
  按 origin 取、evidence 解析、行 id 主键（B3 暴露，Task 4 审核操作定位
  键）、prompt_version 为字符串 "1"——TEXT 列经 SQLite 亲和读回，T8 附
  注）；未知任务 404；
- POST /api/v1/generation/tasks/{task_id}/retry：仅 failed 可重试（否则
  422 "仅失败任务可重试"）——先造 failed 任务（标签库未导入时 closed
  生成失败），补导标签库后重试至 succeeded；未知任务 404；
- GET /api/v1/prompts?mode=：只读契约视图（closed/open 各一，无版本字段）；
- GET /api/v1/assets/{asset_id}/tags：资产全部标签行（摘要形状 + 行 id
  主键 + tag_id/candidate_name 原样）；未知资产 404。

Mock 技巧（与 llm/mock.py 咬合，T8 测试同款消 flake 构造）：closed 用
policy.min_confidence=0.5（MockLLM confidence 值域 [0.5,1) 恒过线）+
30 枚候选（零选中概率 0.6^30 ≈ 2e-7）；名称/描述逐枚不同，MockEmbedder
规范化后近似正交，治理 semantic_similar（阈值 0.90）不会误拦。
"""

import io
import json
import time
from base64 import b64decode
from copy import deepcopy
from pathlib import Path

import openpyxl

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "content_movie.json"
CONTENT_FIXTURE_DICT = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

# 结果摘要形状（详情 results）与资产标签行（摘要 + 标识原样）的键集契约
# （id 为 pre_asset_tag 行主键，审核操作路由的定位键）
RESULT_KEYS = {"id", "tag_name", "tag_id", "candidate_name", "origin",
               "relevance_score", "confidence", "review_status", "target_type",
               "dir_id", "dir_name", "dir_path", "evidence"}
ASSET_TAG_KEYS = RESULT_KEYS | {"created_at"}
RESULT_KEYS = RESULT_KEYS | {"description"}
# 任务列表项键集（brief 钉死九字段）
TASK_KEYS = {"task_id", "asset_id", "mode", "status", "model_version",
             "prompt_version", "error", "created_at", "finished_at"}


def _import_content(client) -> dict:
    """导入示例影片内容，返回导入响应（asset_id/scene_asset_ids）。"""
    resp = client.post("/api/v1/content/import", json={
        "kind": "platform", "video_root": None, "data": CONTENT_FIXTURE_DICT})
    assert resp.status_code == 200
    return resp.json()


def _seed_library(per_type: int = 15) -> None:
    """写 per_type×2 枚标签的 JSON 标签库（两个目录，closed 召回源头）。

    30 枚候选配 min_confidence=0.5 消 MockLLM 采样 flake（见模块 docstring）。
    本期生成只认 JSON 库：/tags/import 仍写 DB（走旧表），不进生成链路。
    """
    from tests.library_fixture import library_root, write_library

    dirs = [
        {"dir_id": "dir_genre", "parent_id": None, "level": 1,
         "dir_name": "主类型", "dir_type": "dir_static",
         "applicable_scope": "content", "description": "故事类型", "aliases": []},
        {"dir_id": "dir_mood", "parent_id": None, "level": 1,
         "dir_name": "情绪基调", "dir_type": "dir_dynamic",
         "applicable_scope": "content", "description": "情绪与氛围", "aliases": []},
    ]
    tags = []
    for i in range(per_type):
        tags.append({"tag_id": f"tag_g_{i:02d}", "dir_id": "dir_genre",
                     "tag_name": f"类型标签{i}", "tag_type": "val_fixed",
                     "description": f"类型描述文本{i}", "status": "active"})
        tags.append({"tag_id": f"tag_m_{i:02d}", "dir_id": "dir_mood",
                     "tag_name": f"情绪标签{i}", "tag_type": "val_fixed",
                     "description": f"情绪描述文本{i}", "status": "active"})
    write_library(library_root(), dirs=dirs, tags=tags)


def _import_catalog(client, per_type: int = 15) -> None:
    """兼容旧调用名：现在等同写 JSON 标签库（closed 生成的数据源）。"""
    _seed_library(per_type)


# ---- POST /generation/tasks：端到端同步执行 ----


def test_generation_e2e_closed_succeeded(client):
    """导标签库 → 导内容 → POST closed → succeeded → 详情 results 非空 →
    资产标签视图非空（计划 Step 1 主链路）。"""
    _import_catalog(client)
    _import_content(client)
    resp = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_001"], "mode": "closed",
        "policy": {"max_tags": 30, "min_confidence": 0.5}})
    assert resp.status_code == 200
    tasks = resp.json()["tasks"]
    assert len(tasks) == 1
    item = tasks[0]
    assert item["asset_id"] == "movie_001"
    # 同步模式（generation_workers=0）：POST 返回时任务已执行完
    assert item["status"] == "succeeded"
    task_id = item["task_id"]
    assert task_id

    # 任务详情：results 非空且字段齐全
    detail_resp = client.get(f"/api/v1/generation/tasks/{task_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["task_id"] == task_id
    assert detail["asset_id"] == "movie_001"
    assert detail["mode"] == "closed" and detail["status"] == "succeeded"
    # 生产附带质量评估已移除：详情不再带评估字段，评估端点不复存在
    assert "quality_evaluation" not in detail
    assert client.post(f"/api/v1/generation/tasks/{task_id}/quality/retry").status_code == 404
    assert detail["model_version"] == "mock-1"
    # prompt_version 列为 TEXT：API 响应以字符串出现（T8 附注）
    assert detail["prompt_version"] == "2"
    assert detail["error"] is None and detail["finished_at"] is not None
    assert detail["created_at"] is not None
    results = detail["results"]
    assert len(results) >= 1
    first = results[0]
    assert set(first.keys()) == RESULT_KEYS
    assert isinstance(first["id"], int) and first["id"] > 0  # 行主键（B3 暴露）
    assert len({r["id"] for r in results}) == len(results)  # 行 id 唯一
    assert first["origin"] == "closed"
    assert first["tag_name"].startswith(("类型标签", "情绪标签"))
    assert first["dir_id"] in {"dir_genre", "dir_mood"}
    # 闭环产出全部进人工审核队列（库内命中也不自动通过）
    assert first["review_status"] == "pending"
    assert 0.5 <= first["confidence"] <= 1.0
    assert 0.0 <= first["relevance_score"] <= 1.0
    # MockLLM 场景证据（v8）：closed 行证据 = 三模态（content/scene/frame）
    # 各一条卡展平；fixture 单场景 → 三模态都取同一场景行（恒定）
    expected_card = {
        "scene_id": "scene_001", "start_ms": 120000, "end_ms": 180000,
        "description": "两名人物在仓库中发生激烈争执", "url": None}
    assert first["evidence"] == [expected_card] * 3

    # pending 行不写正式挂载：等审核通过后由 review 服务挂载
    tags_resp = client.get("/api/v1/assets/movie_001/tags")
    assert tags_resp.status_code == 200
    assert tags_resp.json() == []
    # 待审行出现在审核中心（reviewer_id 为空，不被 system 过滤掉）
    review_resp = client.get("/api/v1/review/items?status=pending&asset_id=movie_001")
    assert review_resp.status_code == 200
    review_rows = review_resp.json()["items"]
    assert len(review_rows) == len(results)
    assert all(r["review_status"] == "pending" for r in review_rows)


def test_timestamps_render_utc_with_z_suffix(client):
    """时间戳契约（2026-11-19 起）：API 输出 ISO-8601 UTC 带 Z 后缀。

    DB 存 naive UTC（写入点 datetime.now(timezone.utc) 经 SQLite 亲和剥
    tzinfo），响应模型经 UtcDatetime 序列化补回 UTC。此前输出裸
    "2026-11-18T10:31:32"，前端按本地时间读导致 UTC+8 用户误读 8 小时
    （gen_4845957f9239 排查根因链）。

    挂载行由审核链路产出（PR #16 起 closed 全量入审不再自动通过）：
    closed 产出 pending 行 → 人工 approve → 写正式挂载，再验资产标签
    行的 created_at 同契约。
    """
    from datetime import datetime as dt

    _import_catalog(client)
    _import_content(client)
    resp = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_001"], "mode": "closed",
        "policy": {"max_tags": 30, "min_confidence": 0.5}})
    assert resp.status_code == 200
    item = resp.json()["tasks"][0]
    assert item["status"] == "succeeded"
    task_id = item["task_id"]

    # 任务详情端点：created_at/finished_at 带 Z 且为合法 RFC3339
    detail = client.get(f"/api/v1/generation/tasks/{task_id}").json()
    for field in ("created_at", "finished_at"):
        value = detail[field]
        assert value is not None and value.endswith("Z")
        dt.fromisoformat(value)  # 3.11+ 认 Z，解析失败即格式非法

    # 列表端点同一契约（响应为裸数组）
    listing = client.get("/api/v1/generation/tasks").json()
    assert listing[0]["created_at"].endswith("Z")

    # 资产标签行的 created_at 同契约（AssetTagOut 已挂 UtcDatetime）。
    # closed 产出自 852ab7a 起全量入审，pending 阶段不写正式挂载——
    # 先批量审核通过，再断言挂载行的时间戳（契约断言语义不变）
    review = client.get("/api/v1/review/items?status=pending&asset_id=movie_001")
    assert review.status_code == 200
    ids = [r["id"] for r in review.json()["items"]]
    assert ids, "closed 成功路径应产出待审行"
    reviewed = client.post("/api/v1/asset-tags/batch-review",
                           json={"ids": ids, "action": "approve"})
    assert reviewed.status_code == 200, reviewed.text
    tags = client.get("/api/v1/assets/movie_001/tags").json()
    assert tags, "审核通过后应写出正式挂载行"
    assert all(tag["created_at"].endswith("Z") for tag in tags)


def test_generation_e2e_open_generated_rows(client):
    """单场三目录生成后保留一个聚类代表，复核通过后才正式挂载。"""
    _import_catalog(client)
    _import_content(client)
    resp = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_001"], "mode": "open",
        "policy": {"min_confidence": 0.5}})
    assert resp.status_code == 200
    assert resp.json()["tasks"][0]["status"] == "succeeded"
    task_id = resp.json()["tasks"][0]["task_id"]

    detail = client.get(f"/api/v1/generation/tasks/{task_id}").json()
    assert detail["status"] == "succeeded"
    results = detail["results"]
    assert len(results) == 1
    audit = detail["audit"]
    assert audit["merged"] and all(
        {"description", "generation_reason", "scenes", "generated_dir_id"} <= set(row)
        for row in audit["merged"]
    )
    assert audit["accepted"][0]["dir_path"]
    assert audit["accepted"][0]["description"] == results[0]["description"]
    accepted = audit["accepted"][0]
    verdict = next(row for row in audit["verdicts"]
                   if row["candidate_id"] == accepted["candidate_id"])
    assert results[0]["production_audit"]["judge"] == verdict
    assert detail["judge"]["funnel"]["final"] == 1
    assert detail["independent_review"] is None
    names = {r["tag_name"] for r in results}
    assert names <= {"多线叙事", "情感张力", "视听风格"}
    for row in results:
        assert row["origin"] == "open"
        assert isinstance(row["id"], int) and row["id"] > 0  # 行主键（B3 暴露）
        # 相关度 = 与库内最相近标签的余弦（对齐 top-1）：判成新词也有值，
        # 它是"离库内最近的东西有多近"的信号；库为空/未参与对齐才是 None。
        assert isinstance(row["relevance_score"], float)
        assert 0.0 <= row["relevance_score"] <= 1.0
        assert row["review_status"] == "pending"
        # MockLLM 场景证据：open 行证据卡同样来自场景行（单场景恒定）
        assert row["evidence"] == [{
            "scene_id": "scene_001", "start_ms": 120000, "end_ms": 180000,
            "description": "两名人物在仓库中发生激烈争执", "url": None}]

    # 新词行审核通过前不进正式挂载；通过后由审核链路写 asset_tag（带新词 tag_id）
    assert client.get("/api/v1/assets/movie_001/tags").json() == []
    for row in results:
        assert client.post(f"/api/v1/asset-tags/{row['id']}/review",
                           json={"action": "approve"}).status_code == 200
    tags = client.get("/api/v1/assets/movie_001/tags").json()
    assert len(tags) == len(results)
    for row in tags:
        assert set(row.keys()) == ASSET_TAG_KEYS | {"candidate_sources"}
        assert row["candidate_sources"] == ["scene"]
        # 新词入库拿到自己的 tag_id（asset_tag 存的是库内 id，不是候选名）
        assert row["tag_id"] is not None
        assert row["candidate_name"] == row["tag_name"]
    assert {row["candidate_name"] for row in tags} == names


def test_open_task_detail_uses_kept_candidate_and_reads_existing_review(client):
    from tagplatform.capabilities.storage.models import TagQualityEvaluation

    _import_catalog(client)
    _import_content(client)
    response = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_001"], "mode": "open",
    })
    assert response.status_code == 200, response.text
    task_id = response.json()["tasks"][0]["task_id"]
    url = f"/api/v1/generation/tasks/{task_id}"
    original = client.get(url).json()
    result = original["results"][0]
    audit = original["audit"]
    kept_judge = result["production_audit"]["judge"]
    audit["verdicts"].append({
        **kept_judge, "candidate_id": "same-name-dropped", "relevance": 0,
    })
    audit["dropped"].append({
        "tag": kept_judge["tag"], "candidate_id": "same-name-dropped", "why": "未过线",
    })
    path = Path(client.app.state.settings.mtg_report_dir) / f"{task_id}.json"
    path.write_text(json.dumps(audit), encoding="utf-8")
    score = {"relevance": {"score": 3, "reason": "历史复评理由"}}
    with client.app.state.session_factory() as session:
        session.add(TagQualityEvaluation(
            task_id=task_id, status="completed", model="review-model", prompt_version="v4",
            labels=[{"id": result["id"], "name": result["tag_name"]}],
            scores={str(result["id"]): score}, frame_paths={},
        ))
        session.commit()

    response = client.get(url)
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["results"][0]["production_audit"]["judge"] == kept_judge
    assert detail["results"][0]["independent_review"] == score
    assert detail["independent_review"]["metrics"]["relevance"]["average"] == 3
    assert detail["judge"]["scores"]["relevance"]["distribution"][0] >= 1


def test_generation_e2e_websearch_needs_only_title(client):
    """websearch 模式只凭片名：资产无识别内容也受理。e2e 环境零网络
    （MOCK_LLM.zero_network）→ 无搜索 API 命中 → 按证据口径零产出
    （任务照常 succeeded，LLM 不被调用）；有检索命中的正向路径由
    test_generation_websearch.py 的 producer 级测试覆盖。"""
    from tagplatform.capabilities.storage.models import MediaAsset
    from tests.library_fixture import library_root, write_library

    dirs = [
        {"dir_id": "dir_attr", "parent_id": None, "level": 1,
         "dir_name": "属性类标签", "dir_type": "dir_asset",
         "applicable_scope": "content", "description": "", "aliases": []},
        {"dir_id": "dir_award", "parent_id": "dir_attr", "level": 2,
         "dir_name": "获奖情况/荣誉", "dir_type": "dir_asset",
         "applicable_scope": "content", "description": "", "aliases": []},
        {"dir_id": "dir_content", "parent_id": None, "level": 1,
         "dir_name": "内容类标签", "dir_type": "dir_static",
         "applicable_scope": "content", "description": "", "aliases": []},
        {"dir_id": "dir_source", "parent_id": "dir_content", "level": 2,
         "dir_name": "素材来源", "dir_type": "dir_asset",
         "applicable_scope": "content", "description": "", "aliases": []},
    ]
    tags = [
        {"tag_id": "tag_script", "dir_id": "dir_source", "tag_name": "剧本翻拍",
         "tag_type": "val_fixed", "description": "翻拍来源",
         "status": "active"},
        {"tag_id": "tag_orig", "dir_id": "dir_source", "tag_name": "原创剧本",
         "tag_type": "val_fixed", "description": "原创来源",
         "status": "active"},
    ]
    write_library(library_root(), dirs=dirs, tags=tags)
    # 只有片名、没有 content_json：websearch 不要求内容识别（也不归并到父级）
    with client.app.state.session_factory() as s:
        s.add(MediaAsset(asset_id="movie_title_only", asset_type="movie",
                         title="示例电影", created_at=None))
        s.commit()

    resp = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_title_only"], "mode": "websearch",
        "policy": {"search_provider": "baidu"}})
    assert resp.status_code == 200, resp.text
    assert resp.json()["tasks"][0]["status"] == "succeeded"
    task_id = resp.json()["tasks"][0]["task_id"]

    detail = client.get(f"/api/v1/generation/tasks/{task_id}").json()
    assert detail["status"] == "succeeded"
    assert detail["prompt_version"] == "websearch-v1"
    assert detail["model_version"] == "mock-1"

    # 零网络无检索命中 → 零产出（不采用 LLM 凭片名结果）
    assert detail["results"] == []
    # 审核前不写正式挂载
    assert client.get("/api/v1/assets/movie_title_only/tags").json() == []


def test_generation_e2e_websearch_without_target_dirs_yields_nothing(client):
    """两个落点目录都不存在时不"另找地方放"：任务仍成功，但零产出。"""
    from tagplatform.capabilities.storage.models import MediaAsset
    from tests.library_fixture import library_root, write_library

    write_library(library_root(), dirs=[], tags=[])
    with client.app.state.session_factory() as s:
        s.add(MediaAsset(asset_id="movie_nowhere", asset_type="movie",
                         title="示例电影", created_at=None))
        s.commit()

    resp = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_nowhere"], "mode": "websearch"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["tasks"][0]["status"] == "succeeded"
    task_id = resp.json()["tasks"][0]["task_id"]
    assert client.get(f"/api/v1/generation/tasks/{task_id}").json()["results"] == []


def test_open_batch_settings_are_persisted_and_used_by_generation(client, tmp_path, monkeypatch):
    from tagplatform.capabilities.storage.models import TagGenerationTask
    from tests.library_fixture import add_dirs, add_tags

    app_settings = client.app.state.settings
    monkeypatch.setattr(app_settings, "mtg_scene_batch_size", 4)
    monkeypatch.setattr(app_settings, "mtg_directory_batch_size", 3)
    monkeypatch.setattr(app_settings, "mtg_report_dir", str(tmp_path))

    response = client.get("/api/v1/generation/open-batch-defaults")
    assert response.status_code == 200
    assert response.json() == {"scenes": 4, "directories": 3, "web_memes_enabled": False}

    _import_catalog(client)
    add_dirs([
        {"dir_id": "dir_theme", "dir_name": "叙事主题", "dir_type": "dir_dynamic",
         "applicable_scope": "content"},
        {"dir_id": "dir_event", "dir_name": "情节事件", "dir_type": "dir_dynamic",
         "applicable_scope": "scene"},
    ])
    add_tags([
        {"tag_id": "tag_theme", "dir_id": "dir_theme", "tag_name": "身份冲突"},
        {"tag_id": "tag_event", "dir_id": "dir_event", "tag_name": "立场转变"},
    ])
    movie = deepcopy(CONTENT_FIXTURE_DICT)
    scene = deepcopy(movie["content"]["scenes"][0])
    scene["scene_id"] = "scene_002"
    movie["content"]["scenes"].append(scene)
    imported = client.post("/api/v1/content/import", json={
        "kind": "platform", "video_root": None, "data": movie,
    })
    assert imported.status_code == 200

    payload = {"asset_ids": ["movie_001"], "mode": "open", "policy": {"max_tags": 4}}
    for override, batch, calls, web_enabled in [
        ({}, {"scenes": 4, "directories": 3}, (1, 1), False),
        ({"generation_batch": {"scenes": 1, "directories": 1}, "web_memes_enabled": True},
         {"scenes": 1, "directories": 1}, (6, 2), True),
    ]:
        response = client.post("/api/v1/generation/tasks", json={**payload, **override})
        assert response.status_code == 200, response.text
        task, = response.json()["tasks"]
        assert task["status"] == "succeeded"
        with client.app.state.session_factory() as session:
            stored = json.loads(session.get(TagGenerationTask, task["task_id"]).policy_json)
        assert stored["generation_batch"] == batch
        assert stored["web_memes_enabled"] is web_enabled
        assert stored["max_tags"] == 4
        audit = json.loads((tmp_path / f"{task['task_id']}.json").read_text(encoding="utf-8"))
        assert audit["params"]["generation_batch"] == batch
        assert audit["params"]["web_memes_enabled"] is web_enabled
        assert audit["web_search"]["status"] == ("skipped" if web_enabled else "disabled")
        detail = client.get(f"/api/v1/generation/tasks/{task['task_id']}").json()
        assert detail["audit"] == audit
        assert detail["asset_title"] == movie["asset"]["title"]
        assert detail["finished_at"] >= detail["started_at"]
        assert detail["elapsed_ms"] >= 0
        assert audit["directory_paths"]["dir_theme"] == "叙事主题"
        assert tuple(run["calls"] for run in audit["runs"]) == calls

    assert client.post("/api/v1/generation/tasks", json={
        **payload, "generation_batch": {"scenes": 0, "directories": 3},
    }).status_code == 422
    assert client.post("/api/v1/generation/tasks", json={
        **payload, "mode": "closed", "generation_batch": {"scenes": 4, "directories": 3},
    }).status_code == 422
    assert client.post("/api/v1/generation/tasks", json={
        **payload, "mode": "closed", "web_memes_enabled": False,
    }).status_code == 422
    assert client.get("/api/v1/generation/open-batch-defaults").json() == {
        "scenes": 4, "directories": 3, "web_memes_enabled": False,
    }

def test_open_prompt_samples_capture_first_call_per_stage_and_batch(client, tmp_path,
                                                                   monkeypatch):
    from tagplatform.services.generation.open.mtg import pipeline
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tests.library_fixture import add_tags

    movie = deepcopy(CONTENT_FIXTURE_DICT)
    scene = deepcopy(movie["content"]["scenes"][0])
    scene["scene_id"] = "scene_002"
    movie["content"]["scenes"].append(scene)
    for asset_id, title in [("movie_001", "第一部测试影片"), ("movie_002", "第二部测试影片")]:
        movie["asset"].update(asset_id=asset_id, title=title)
        result = client.post("/api/v1/content/import", json={
            "kind": "platform", "video_root": None, "data": movie,
        })
        assert result.status_code == 200, result.text
    add_tags([{"tag_id": "tag_narration", "dir_id": "dir_theme", "tag_name": "叙事",
               "tag_type": "val_fixed", "description": "叙事手法", "status": "active"}])

    # 多模态请求的图片要按实际编码完整落盘。
    image = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/"
             "x8AAwMCAO+aG7sAAAAASUVORK5CYII=")
    frame = tmp_path / "frame.png"
    frame.write_bytes(b64decode(image))
    monkeypatch.setattr(pipeline.keyframes_mod, "plan_scene_frames",
                        lambda *args, **kwargs: {"scene_001": (frame,)})
    monkeypatch.setattr(client.app.state.settings, "mtg_report_dir", str(tmp_path / "audit"))

    calls = []
    original = MockLLMClient.complete

    def record(self, messages, run_id):
        response = original(self, messages, run_id)
        if run_id.endswith(":film-dir-001"):
            # 使用待规范的释义触发补写。缺失释义会在 Judge 阶段判为无法判断。
            candidates = json.loads(response.content)
            candidates[-1]["desc"] = "本片通过仓库争执推动冲突升级"
            response.content = json.dumps(candidates, ensure_ascii=False)
        calls.append((run_id, messages, response.content))
        return response

    monkeypatch.setattr(MockLLMClient, "complete", record)
    sample_dir = tmp_path / "prompt-samples"

    def submit_and_check(asset_ids):
        calls.clear()
        response = client.post("/api/v1/generation/tasks", json={
            "asset_ids": asset_ids, "mode": "open",
        })
        assert response.status_code == 200, response.text
        tasks = response.json()["tasks"]
        assert all(task["status"] == "succeeded" for task in tasks)
        initial_requests = {"generation_scene": ":scene-001-dir-001",
                            "generation_film": ":film-dir-001", "judge": ":judge",
                            "semantic_dedup": ":semantic-dedup",
                            "verify": ":verify", "description": ":desc"}
        for stage, suffix in initial_requests.items():
            phase_calls = [call for call in calls if call[0].endswith(suffix)]
            assert len(phase_calls) == len(asset_ids), (stage, [call[0] for call in calls])
            run_id, messages, result = phase_calls[0]
            assert run_id.startswith(tasks[0]["task_id"] + ":")
            example_path = sample_dir / f"{stage}_example.json"
            example = json.loads(example_path.read_text(encoding="utf-8"))
            assert example == {"run_id": run_id, "model": "mock-1", "messages": messages}
            saved = (sample_dir / f"{stage}_result.txt").read_bytes().decode("utf-8")
            assert saved == result
            template = (sample_dir / f"{stage}_template.json").read_text(encoding="utf-8")
            assert json.loads(template)["messages"] and "{{" in template
            if stage.startswith("generation_"):
                frame_part = {"type": "image_url",
                              "image_url": {"url": f"data:image/png;base64,{image}"}}
                assert frame_part in messages[0]["content"]

    submit_and_check(["movie_001", "movie_002"])
    submit_and_check(["movie_002"])


def test_open_prompt_sample_write_failure_keeps_generation_result(client, tmp_path):
    _import_content(client)
    (tmp_path / "prompt-samples").write_text("路径已被文件占用", encoding="utf-8")

    response = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_001"], "mode": "open",
    })
    assert response.status_code == 200
    task = response.json()["tasks"][0]
    assert task["status"] == "succeeded"
    assert client.get(f"/api/v1/generation/tasks/{task['task_id']}").json()["results"]


def test_create_task_unknown_mode_422(client):
    """mode 未知 → 422 且 detail 列出可用 mode（closed/open 均已注册）。"""
    resp = client.post("/api/v1/generation/tasks",
                       json={"asset_ids": ["movie_001"], "mode": "hybrid"})
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert "closed" in detail and "open" in detail


def test_create_task_scene_resolves_to_parent_movie(client):
    """选中场景子资产 → 归并到所属影片建任务（v2 内容只落影片级）。

    场景行 content_json 恒为 NULL，但"按场景挑片建任务"是常见操作：创建
    时沿 parent_id 上溯到带内容的影片，任务挂影片级资产跑，响应 asset_id
    即影片 id（任务列表里出现的 asset_id 与所选场景不同是有意为之）。
    """
    imported = _import_content(client)
    movie_id = imported["asset_id"]
    scene_id = imported["scene_asset_ids"][0]
    _import_catalog(client)
    resp = client.post("/api/v1/generation/tasks", json={
        "asset_ids": [scene_id], "mode": "closed",
        "policy": {"max_tags": 30, "min_confidence": 0.5}})
    assert resp.status_code == 200
    tasks = resp.json()["tasks"]
    assert len(tasks) == 1
    assert tasks[0]["asset_id"] == movie_id  # 归并到影片
    assert tasks[0]["status"] == "succeeded"
    # 结果行同样落影片级资产（pre 行 asset_id = 影片）
    detail = client.get(f"/api/v1/generation/tasks/{tasks[0]['task_id']}").json()
    assert detail["asset_id"] == movie_id and detail["results"]


def test_create_task_scene_and_movie_deduped(client):
    """同时选中影片与其场景 → 归并后去重，只建一条任务。"""
    imported = _import_content(client)
    movie_id = imported["asset_id"]
    scene_id = imported["scene_asset_ids"][0]
    _import_catalog(client)
    resp = client.post("/api/v1/generation/tasks", json={
        "asset_ids": [movie_id, scene_id], "mode": "closed",
        "policy": {"max_tags": 30, "min_confidence": 0.5}})
    assert resp.status_code == 200
    assert [t["asset_id"] for t in resp.json()["tasks"]] == [movie_id]


def test_create_task_orphan_scene_422(client):
    """父级影片也无识别内容（上传占位场景）→ 422，detail 指明场景与父级。"""
    from tagplatform.capabilities.storage.models import MediaAsset

    with client.app.state.session_factory() as s:
        s.add(MediaAsset(asset_id="movie_blank", asset_type="movie",
                         title="占位影片", created_at=None))
        s.flush()
        s.add(MediaAsset(asset_id="movie_blank::scene_1", asset_type="scene",
                         parent_id="movie_blank", title="占位场景",
                         created_at=None))
        s.commit()
    resp = client.post("/api/v1/generation/tasks",
                       json={"asset_ids": ["movie_blank::scene_1"], "mode": "closed"})
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert "movie_blank::scene_1" in detail and "movie_blank" in detail


def test_create_task_unknown_asset_404(client):
    resp = client.post("/api/v1/generation/tasks",
                       json={"asset_ids": ["asset_none"], "mode": "closed"})
    assert resp.status_code == 404
    assert "asset_none" in resp.json()["detail"]


# ---- POST /generation/tasks/{task_id}/retry ----


def test_retry_failed_task_then_succeeds(client):
    """重试路径：标签库未导入时 closed 任务失败 → 补导后 retry → queued →
    succeeded；顺带覆盖非 failed 重试 422（重试后的 succeeded 任务）。"""
    from tests.library_fixture import library_root, write_library

    _import_content(client)
    # 标签库为空：closed 模式召回空候选，同步执行已落 failed 终态
    write_library(library_root(), dirs=[], tags=[])
    resp = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_001"], "mode": "closed"})
    assert resp.status_code == 200
    assert resp.json()["tasks"][0]["status"] == "failed"
    failed_id = resp.json()["tasks"][0]["task_id"]
    detail = client.get(f"/api/v1/generation/tasks/{failed_id}").json()
    assert detail["status"] == "failed" and "候选标签为空" in detail["error"]

    # 非 failed 不可重试（failed 状态本身合法，先验证 succeeded 任务被拒）
    _import_catalog(client)
    ok_resp = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_001"], "mode": "open",
        "policy": {"min_confidence": 0.5}})
    ok_id = ok_resp.json()["tasks"][0]["task_id"]
    denied = client.post(f"/api/v1/generation/tasks/{ok_id}/retry")
    assert denied.status_code == 422
    assert denied.json()["detail"] == "仅失败任务可重试"

    # 重试失败任务：状态回 queued（提交受理语义），同步执行随即完成
    retry = client.post(f"/api/v1/generation/tasks/{failed_id}/retry")
    assert retry.status_code == 200
    assert retry.json() == {"task_id": failed_id, "status": "queued"}

    detail = client.get(f"/api/v1/generation/tasks/{failed_id}").json()
    assert detail["status"] == "succeeded"
    assert len(detail["results"]) >= 1  # 标签库已补导，重试真触发生成
    assert detail["error"] is None and detail["finished_at"] is not None
    assert detail["prompt_version"] == "2"


# ---- GET /generation/tasks：列表过滤与分页 ----


def test_task_list_filters_and_pagination(client):
    _import_catalog(client)
    _import_content(client)
    first = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_001"], "mode": "closed",
        "policy": {"min_confidence": 0.5}}).json()["tasks"][0]
    time.sleep(0.02)  # 保证 created_at 严格递增（Windows 时钟粒度粗）
    second = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_001"], "mode": "open",
        "policy": {"min_confidence": 0.5}}).json()["tasks"][0]

    listing = client.get("/api/v1/generation/tasks").json()
    assert len(listing) == 2
    assert all(set(row.keys()) == TASK_KEYS for row in listing)
    from tagplatform.services.generation.open.producer import OpenTagProducer

    # created_at 降序：后创建的 open 任务在前
    assert [row["task_id"] for row in listing] == [second["task_id"], first["task_id"]]
    assert listing[0]["prompt_version"] == OpenTagProducer.prompt_version
    assert listing[0]["asset_id"] == "movie_001"

    # status / mode / asset_id 过滤
    assert [r["task_id"] for r in
            client.get("/api/v1/generation/tasks?status=succeeded").json()] == \
        [second["task_id"], first["task_id"]]
    assert client.get("/api/v1/generation/tasks?status=failed").json() == []
    assert [r["task_id"] for r in
            client.get("/api/v1/generation/tasks?mode=closed").json()] == \
        [first["task_id"]]
    assert [r["task_id"] for r in
            client.get("/api/v1/generation/tasks?asset_id=movie_001").json()] == \
        [second["task_id"], first["task_id"]]
    assert client.get("/api/v1/generation/tasks?asset_id=asset_none").json() == []

    # limit/offset 分页（默认 100/0）
    assert [r["task_id"] for r in
            client.get("/api/v1/generation/tasks?limit=1").json()] == \
        [second["task_id"]]
    assert [r["task_id"] for r in
            client.get("/api/v1/generation/tasks?limit=1&offset=1").json()] == \
        [first["task_id"]]


# ---- 404：未知任务/资产 ----


def test_unknown_task_and_asset_404(client):
    assert client.get("/api/v1/generation/tasks/task_none").status_code == 404
    assert client.post(
        "/api/v1/generation/tasks/task_none/retry").status_code == 404
    assert client.get("/api/v1/assets/asset_none/tags").status_code == 404


# ---- lifespan 启动孤儿清理 ----


def test_lifespan_orphan_reset_on_startup(tmp_path):
    """create_app 启动即孤儿清理：预置 running 任务在 app 启动后被复位 failed
    （lifespan 三件之 reset_orphan_running，进程重启兜底语义的 API 装配验证）。"""
    from fastapi.testclient import TestClient

    from tagplatform.api import create_app
    from tagplatform.capabilities.storage import create_engine_for, make_session_factory
    from tagplatform.capabilities.storage.models import Base, MediaAsset, TagGenerationTask
    from tagplatform.settings import Settings

    db_path = str(tmp_path / "orphan.db")
    settings = Settings(database_path=db_path, use_mock_embedder=True,
                        use_mock_llm=True, generation_workers=0)
    engine = create_engine_for(db_path)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    # 预置资产/上下文/running 孤儿任务（模拟进程崩溃滞留；flush 保证
    # 外键父行先落库——同批 flush 按类名字母序会先插子行而炸外键）
    with factory() as s:
        s.add(MediaAsset(asset_id="movie_001", asset_type="movie",
                         title="示例电影", created_at=None))
        s.flush()
        s.add(TagGenerationTask(task_id="task_orphan", asset_id="movie_001",
                                mode="closed", status="running"))
        s.commit()
        task_id = "task_orphan"

    app = create_app(settings)
    with TestClient(app):  # 上下文进入触发 lifespan 启动（孤儿清理执行）
        pass
    with factory() as s:
        row = s.get(TagGenerationTask, task_id)
        assert row.status == "failed" and row.error == "进程重启中断"
        assert row.finished_at is not None
    app.state.engine.dispose()
    engine.dispose()


# ---------- Task 12：N+1 消除（端点级单次库加载） ----------


def _run_closed_task(client) -> str:
    """预置库/内容并跑一个 closed 任务到 succeeded，返回 task_id。"""
    _import_catalog(client)
    _import_content(client)
    resp = client.post("/api/v1/generation/tasks", json={
        "asset_ids": ["movie_001"], "mode": "closed",
        "policy": {"max_tags": 30, "min_confidence": 0.5}})
    assert resp.status_code == 200
    item = resp.json()["tasks"][0]
    assert item["status"] == "succeeded"
    return item["task_id"]


def _spy_shared_library_load(monkeypatch):
    """对标签库加载计数（打点在 services.tags.library.load_library——所有
    try_load_library 包装与其余编排模块的 from-import 都经由该模块全局
    调用，补丁对全部加载路径生效）。"""
    from tagplatform.services.tags import library as library_mod

    real = library_mod.load_library
    calls: list[int] = []

    def spy(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(library_mod, "load_library", spy)
    return calls


def test_task_detail_single_library_load_per_request(client, monkeypatch):
    """任务详情（GET /generation/tasks/{id}）一次请求只做一次标签库加载
    （Task 12 消 N+1：编排入口 load 一次传参；旧行为 _tag_info 一次 +
    逐行 _result_out→_dir_info 各自 try_load_library）。"""
    task_id = _run_closed_task(client)
    calls = _spy_shared_library_load(monkeypatch)

    detail = client.get(f"/api/v1/generation/tasks/{task_id}")
    assert detail.status_code == 200
    results = detail.json()["results"]
    assert len(results) >= 1  # 多行装配场景成立
    # 旧行为（_tag_info + 逐行 _dir_info）在此 RED：计数 > 1
    assert len(calls) == 1


def test_asset_tags_single_library_load_per_request(client, monkeypatch):
    """资产挂载视图（GET /assets/{id}/tags）一次请求只做一次标签库加载
    （Task 12 消 N+1：旧行为 _tag_info 一次 + 逐挂载 _dir_info 各自加载）。"""
    task_id = _run_closed_task(client)
    # 审核通过第一行 → asset_tag 正式挂载非空（视图逐行解析目录）
    detail = client.get(f"/api/v1/generation/tasks/{task_id}")
    row_id = detail.json()["results"][0]["id"]
    review = client.post(f"/api/v1/asset-tags/{row_id}/review",
                         json={"action": "approve"})
    assert review.status_code == 200
    calls = _spy_shared_library_load(monkeypatch)

    resp = client.get("/api/v1/assets/movie_001/tags")
    assert resp.status_code == 200
    assert len(resp.json()) >= 1
    # 旧行为在此 RED：计数 > 1
    assert len(calls) == 1
