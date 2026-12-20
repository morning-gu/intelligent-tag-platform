"""生成 run API 测试（数据层重构 Task 7 cutover）。

新链路契约：`POST /api/v1/generation/runs`（数据集根 + 资产子集 + mode
+ 策略）→ run 磁盘正典（meta/progress/results/llm_raw/audit，T2 协议）→
自动入库（pre_asset_tag 带 asset_name/run_id 快照）。同步模式
（conftest client fixture 钉死 generation_workers=0）：POST 返回即终态。

覆盖清单（brief Step 1）：
- POST closed 端到端：run_id 返回、meta/results/progress/llm_raw 齐备
  （llm_raw 按资产分文件）、audit/ 有置信度 MD 报告、pre_asset_tag 行
  pending 带 asset_name/run_id（行自描述资产 + run 回指）；
- GET results：响应键 = produced_tag_to_dict 的正典键集，**无任何审核
  字段**（review_status/reviewer_id/review_comment 不得出现）；
- GET /generation/runs：列表来自磁盘扫描（坏 run 目录跳过不 500）；
- GET /generation/runs/{run_id}：meta + progress 尾部；坏 run 目录（坏
  meta.json）404 不 500；run_id 形态外（非 run-…-xxxx）404；
- GET files/{name}：白名单守卫（meta/progress/results + llm_raw/<tt>.json
  + audit/ 报告）；越界/白名单外 404；
- POST 校验：dataset_root 不存在 422、mode 未知 422、assets=[] 422、
  未知资产 404、合批/热梗开关用于非 open 422；
- open run：mtg 审计落 run_dir/audit/（不再落旧兜底目录），详情端点
  内联返回 audit；合批/热梗策略定形留痕（meta.policy 与 mtg 审计 params
  一致，缺省合批取 settings）；提示词采样按 run 共享（样本 run_id 带
  run_id: 前缀）；
- websearch run：零网络零产出，run 照常 succeeded；
- 入库失败：run 终态不变（succeeded），meta.import_error 留痕；
- 空库 closed：run failed（error 透出原因），零入库。

Mock 咬合（同 test_api_generation 旧文件口径）：closed 用
policy.min_confidence=0.5（MockLLM confidence 值域 [0.5,1) 恒过线）+
30 枚候选（零选中概率 0.6^30 ≈ 2e-7）。
"""

import base64
import json
from copy import deepcopy
from pathlib import Path

import pytest

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "content_movie.json"
CONTENT_FIXTURE_DICT = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

# results 端点行键集：produced_tag_to_dict 的正典键 + 目录展示名/路径（审核字段一律不出现）
RESULT_KEYS = {
    "asset_id", "asset_name", "origin", "tag_id", "tag_name",
    "candidate_type", "candidate_description", "relevance_score",
    "confidence", "evidence", "level", "dir_id", "dir_name", "dir_path",
    "target_type", "target_id", "target_name", "alias_name", "generation_reason",
    "applicability_reason",
    "evidence_scores", "candidate_sources", "candidate_id",
}


def _write_dataset(root: Path, *, assets: int = 2) -> str:
    """迷你数据集：data/<asset_id>/content.json（平台形态 fixture 复制）。

    assets=2 时第二片换 asset_id/title（run 多资产路径）；目录布局与
    /cache/MovieTags 一致（DatasetReader 契约）。
    """
    (root / "data").mkdir(parents=True, exist_ok=True)
    for index in range(assets):
        movie = deepcopy(CONTENT_FIXTURE_DICT)
        asset_id = "movie_001" if index == 0 else f"movie_00{index + 1}"
        title = "示例电影" if index == 0 else f"示例电影{index + 1}"
        movie["asset"]["asset_id"] = asset_id
        movie["asset"]["title"] = title
        asset_dir = root / "data" / asset_id
        asset_dir.mkdir(parents=True, exist_ok=True)
        (asset_dir / "content.json").write_text(
            json.dumps(movie, ensure_ascii=False), encoding="utf-8")
    return str(root)


def _seed_library(per_type: int = 15) -> None:
    """写 per_type×2 枚标签的库（两个目录，closed 召回源头；30 枚消 flake）。"""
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


def _post_run(client, dataset_root: str, **body):
    payload = {"dataset_root": dataset_root, **body}
    return client.post("/api/v1/generation/runs", json=payload)


def _run_dir(client, run_id: str) -> Path:
    return Path(client.app.state.settings.generation_output_root) / run_id


# ---------------------------------------------------------------- POST 端到端


def test_run_e2e_closed_full_artifacts(client, tmp_path):
    """closed run 端到端（同步模式）：POST 即终态 + 磁盘四件 + audit 齐备。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")

    resp = _post_run(client, dataset_root, mode="closed",
                     policy={"max_tags": 30, "min_confidence": 0.5})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    run_id = body["run_id"]
    assert run_id.startswith("run-")
    assert body["status"] == "succeeded"  # 同步模式：POST 返回即终态

    run_dir = _run_dir(client, run_id)
    assert run_dir.is_dir()

    # meta：终态 + 计数 + 溯源字段
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["run_id"] == run_id
    assert meta["status"] == "succeeded" and meta["mode"] == "closed"
    assert meta["total"] == 2 and meta["done"] == 2 and meta["failed"] == 0
    assert meta["model_version"] == "mock-1"
    assert meta["prompt_version"] == "7"
    assert meta["started_at"] and meta["finished_at"]
    assert meta["dataset_root"] == dataset_root

    # progress：每资产一行（ok=true、produced 非零）
    progress = [json.loads(line) for line in
                (run_dir / "progress.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(progress) == 2
    assert {row["asset_id"] for row in progress} == {"movie_001", "movie_002"}
    assert all(row["ok"] and row["produced"] >= 1 for row in progress)

    # llm_raw：按资产分文件（closed 漏斗原始输出；v5 单臂批次行 dir_id
    # 是腿标签 relevance/evi_desc/evi_dialogue——trace.py 契约）
    raw_1 = json.loads((run_dir / "llm_raw" / "movie_001.json")
                       .read_text(encoding="utf-8"))
    assert raw_1 and raw_1[0]["dir_id"] == "relevance"
    assert (run_dir / "llm_raw" / "movie_002.json").is_file()

    # audit：closed 置信度 MD 报告落 run_dir/audit（T2 停靠项落地）
    audit_files = list((run_dir / "audit").glob("*.md"))
    assert audit_files, "closed 置信度报告应落 run_dir/audit/"

    # results：正典行（两资产的产出都在）
    results = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    assert len(results) >= 2
    assert {row["asset_id"] for row in results} == {"movie_001", "movie_002"}
    assert all(row["asset_name"] for row in results)

    # 旧兜底目录不再出现生成产物（T2 遗留切换）
    fallback = Path(client.app.state.settings.output_root) / "generation" / "audit"
    assert not fallback.exists() or not any(fallback.iterdir())


def test_run_state_endpoint_returns_meta_and_progress_tail(client, tmp_path):
    """GET /generation/runs/{run_id}：meta 字段 + progress 尾部。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    body = _post_run(client, dataset_root, mode="closed",
                     policy={"min_confidence": 0.5}).json()
    run_id = body["run_id"]

    detail = client.get(f"/api/v1/generation/runs/{run_id}")
    assert detail.status_code == 200
    state = detail.json()
    assert state["run_id"] == run_id and state["status"] == "succeeded"
    assert state["mode"] == "closed"
    assert state["total"] == 2 and state["done"] == 2
    assert isinstance(state["progress"], list) and len(state["progress"]) == 2
    assert {row["asset_id"] for row in state["progress"]} == {"movie_001",
                                                              "movie_002"}


def test_run_results_endpoint_has_no_review_fields(client, tmp_path):
    """GET results：键集 = 正典键（显式断言），审核字段零出现。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    run_id = _post_run(client, dataset_root, mode="closed",
                       policy={"min_confidence": 0.5}).json()["run_id"]

    resp = client.get(f"/api/v1/generation/runs/{run_id}/results")
    assert resp.status_code == 200
    rows = resp.json()
    assert rows
    for row in rows:
        assert set(row.keys()) == RESULT_KEYS
        # 审核类字段绝不出现（审核口径在 pre_asset_tag / review 端点）
        for banned in ("review_status", "reviewer_id", "review_comment", "id"):
            assert banned not in row
        # row.origin 是库内命中判定（catalog/generated），不是 run 模式
        assert row["origin"] in ("catalog", "generated")
        assert row["confidence"] >= 0.5
        assert row["evidence"]


def test_run_results_endpoint_null_confidence_row(client, tmp_path):
    """results.json 行 confidence 为 null：端点 200 透传 null（不 500）。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    run_id = _post_run(client, dataset_root, mode="closed",
                       policy={"min_confidence": 0.5}).json()["run_id"]
    # 人为把正典行的 confidence 改写为 null（模拟开关关闭产出的行形态）
    results_path = _run_dir(client, run_id) / "results.json"
    rows = json.loads(results_path.read_text(encoding="utf-8"))
    assert rows and all(row["confidence"] is not None for row in rows)
    for row in rows:
        row["confidence"] = None
    results_path.write_text(json.dumps(rows, ensure_ascii=False),
                            encoding="utf-8")

    resp = client.get(f"/api/v1/generation/runs/{run_id}/results")
    assert resp.status_code == 200
    out = resp.json()
    assert out and all(row["confidence"] is None for row in out)
    for row in out:
        assert set(row.keys()) == RESULT_KEYS


def test_run_imports_pending_rows_with_asset_name_and_run_id(client, tmp_path):
    """自动入库：pre 行 pending、asset_name/run_id 快照齐（行自描述）。"""
    from tagplatform.capabilities.storage.models import PreAssetTag

    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    run_id = _post_run(client, dataset_root, mode="closed",
                       policy={"min_confidence": 0.5}).json()["run_id"]

    with client.app.state.session_factory() as session:
        rows = session.query(PreAssetTag).order_by(PreAssetTag.id).all()
        assert rows
        for row in rows:
            assert row.origin == "closed"
            assert row.review_status == "pending"
            assert row.run_id == run_id
            assert row.asset_name in ("示例电影", "示例电影2")

    # 审核中心能看到这些行：asset_title 来自 pre 行 asset_name 快照
    review = client.get("/api/v1/review/items?status=pending&asset_id=movie_001")
    assert review.status_code == 200
    items = review.json()["items"]
    assert items
    assert all(item["asset_title"] == "示例电影" for item in items)


def test_run_assets_subset_runs_only_requested_assets(client, tmp_path):
    """assets 子集：只跑选中的资产（None=全部见 e2e 用例）。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    resp = _post_run(client, dataset_root, mode="closed", assets=["movie_002"],
                     policy={"min_confidence": 0.5})
    assert resp.status_code == 200
    run_id = resp.json()["run_id"]
    run_dir = _run_dir(client, run_id)
    results = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    assert {row["asset_id"] for row in results} == {"movie_002"}


# ---------------------------------------------------------------- open run


def test_run_open_audit_lands_in_run_dir(client, tmp_path, monkeypatch):
    """open run：mtg 审计按资产分文件落 run_dir/audit/（多资产 N 份独立
    文件，不互相覆盖），详情端点聚合内联返回。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    monkeypatch.setattr(client.app.state.settings, "mtg_modalities", "script,video")
    frames = Path(dataset_root) / "data" / "movie_001" / "frames"
    frames.mkdir()
    (frames / "scene_001_frame_1.png").write_bytes(b"selected scene")
    resp = _post_run(client, dataset_root, mode="open",
                     policy={"min_confidence": 0.5})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "succeeded"
    run_id = resp.json()["run_id"]

    # 两资产 run → audit/ 下两份独立审计（按资产命名，Task 7 修复）
    audit_dir = _run_dir(client, run_id) / "audit"
    audit_files = sorted(audit_dir.glob("*.json"))
    assert [path.name for path in audit_files] == [
        "movie_001.json", "movie_002.json"]
    audit = json.loads((audit_dir / "movie_001.json").read_text(encoding="utf-8"))
    assert audit["asset_id"] == "movie_001"
    assert audit["frames"] == 1
    assert audit["task_id"] == run_id  # spec.task_id = run_id（控制者钉死）

    detail = client.get(f"/api/v1/generation/runs/{run_id}").json()
    assert detail["audit"] == {
        "movie_001": json.loads((audit_dir / "movie_001.json")
                                .read_text(encoding="utf-8")),
        "movie_002": json.loads((audit_dir / "movie_002.json")
                                .read_text(encoding="utf-8")),
    }
    assert detail["status"] == "succeeded"

    # open 产出新词行（origin=generated，库内命中判定）→ pending 进审核
    # 队列（不自动通过）
    resp = client.get(f"/api/v1/generation/runs/{run_id}/results")
    rows = resp.json()
    assert rows and all(row["origin"] == "generated" for row in rows)
    assert detail["judge"]["funnel"]["final"] == len(rows)
    scene_id = audit["accepted"][0]["evidence"][0]
    scene = next(row for row in CONTENT_FIXTURE_DICT["content"]["scenes"]
                 if row["scene_id"] == scene_id)
    assert scene["description"] in detail["scene_text"]["movie_001"][scene_id]

    (Path(dataset_root) / "data" / "movie_001" / "content.json").unlink()
    after = client.get(f"/api/v1/generation/runs/{run_id}").json()
    assert after["audit"] == detail["audit"]
    assert "movie_001" not in after["scene_text"]


def test_run_open_policy_recorded_in_meta_and_audit(client, tmp_path, monkeypatch):
    """open 策略定形留痕：合批/热梗开关并进 policy（meta 与 mtg 审计
    params 一致）；缺省合批取 settings 值。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset", assets=1)
    monkeypatch.setattr(client.app.state.settings, "mtg_scene_batch_size", 4)
    monkeypatch.setattr(client.app.state.settings, "mtg_directory_batch_size", 3)
    monkeypatch.setattr(client.app.state.settings, "mtg_character_batch_size", 2)

    defaults = client.get("/api/v1/generation/open-batch-defaults")
    assert defaults.status_code == 200
    assert defaults.json()["scenes"] == 4
    assert defaults.json()["directories"] == 3
    assert defaults.json()["characters"] == 2

    assert _post_run(client, dataset_root, mode="open", concurrency=0).status_code == 422
    # 词表外字段仍被 extra="forbid" 拒绝（max_tags 自拍板 1 起已是开放策略
    # 合法字段——内容级 Top-N，拒绝探针换用真正的未知字段）
    rejected = _post_run(client, dataset_root, mode="open", policy={"no_such_field": 1})
    assert rejected.status_code == 422, rejected.text

    resp = _post_run(client, dataset_root, mode="open",
                     concurrency=1, generation_batch={"scenes": 1, "directories": 1, "characters": 3},
                     web_memes_enabled=True, web_memes_provider="bocha",
                     film_references_enabled=True)
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]
    run_dir = _run_dir(client, run_id)
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["policy"]["generation_batch"] == {"scenes": 1, "directories": 1, "characters": 3}
    assert meta["policy"]["web_memes_enabled"] is True
    # 未设 max_tags 以 None 留痕（拍板 1：未设回落现状 10/2）
    assert meta["policy"]["max_tags"] is None
    assert meta["produced"] > 0
    assert meta["policy"]["web_memes_provider"] == "bocha"
    audit = json.loads((run_dir / "audit" / "movie_001.json")
                       .read_text(encoding="utf-8"))
    assert audit["params"]["generation_batch"] == {"scenes": 1, "directories": 1, "characters": 3}
    assert meta["concurrency"] == audit["params"]["concurrency"] == 1
    assert meta["request_progress"]["inflight"] == 0
    assert audit["params"]["web_memes_enabled"] is True
    assert meta["policy"]["film_references_enabled"] is True
    assert audit["params"]["film_references_enabled"] is True
    assert audit["params"]["max_content_tags"] == 10
    assert {"max_total_tags", "max_final_tags"}.isdisjoint(audit["params"])
    assert audit["params"]["web_memes_provider"] == "bocha"

    # 旧格式仅传 scenes/directories 时兼容补默认值 characters=1
    legacy = _post_run(client, dataset_root, mode="open",
                       generation_batch={"scenes": 2, "directories": 2})
    assert legacy.status_code == 200, legacy.text
    legacy_meta = json.loads((_run_dir(client, legacy.json()["run_id"]) / "meta.json")
                             .read_text(encoding="utf-8"))
    assert legacy_meta["policy"]["generation_batch"] == {"scenes": 2, "directories": 2, "characters": 1}

    # 拍板 1/9：显式 max_tags 成为开放策略合法字段并贯通到 mtg 审计 params
    topn = _post_run(client, dataset_root, mode="open", policy={"max_tags": 5})
    assert topn.status_code == 200, topn.text
    topn_dir = _run_dir(client, topn.json()["run_id"])
    topn_meta = json.loads((topn_dir / "meta.json").read_text(encoding="utf-8"))
    assert topn_meta["policy"]["max_tags"] == 5
    topn_audit = json.loads((topn_dir / "audit" / "movie_001.json").read_text(encoding="utf-8"))
    assert topn_audit["params"]["max_content_tags"] == 5

    # 启用热梗时必须显式指定引擎
    resp = _post_run(client, dataset_root, mode="open", web_memes_enabled=True)
    assert resp.status_code == 422, resp.text
    assert "请选择搜索引擎" in resp.json()["detail"]

    # 缺省合批：settings 值（4/3/2）随默认策略并进 policy；热梗关闭时引擎留空
    resp = _post_run(client, dataset_root, mode="open")
    assert resp.status_code == 200, resp.text
    meta = json.loads((_run_dir(client, resp.json()["run_id"]) / "meta.json")
                      .read_text(encoding="utf-8"))
    assert meta["concurrency"] == 4
    assert meta["policy"]["generation_batch"] == {"scenes": 4, "directories": 3, "characters": 2}
    assert meta["policy"]["web_memes_enabled"] is False
    assert meta["policy"]["web_memes_provider"] is None


def test_run_open_prompt_samples_captured_per_stage(client, tmp_path):
    """开放生成的提示词采集：run 级共享一个 PromptSampleBatch，每阶段
    认领首个成功请求（样本文件的 run_id 带 run_id: 前缀）。

    数据形状沿旧 test_api_generation 同款：两场景影片 + 叙事主题/情节
    事件两目录（content/scene 两种 scope）——六阶段全跑得到。
    """
    from copy import deepcopy as _deepcopy

    from tests.library_fixture import add_dirs, add_tags

    _seed_library()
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
    dataset_root = tmp_path / "dataset"
    movie = _deepcopy(CONTENT_FIXTURE_DICT)
    scene = _deepcopy(movie["content"]["scenes"][0])
    scene["scene_id"] = "scene_002"
    movie["content"]["scenes"].append(scene)
    (dataset_root / "data" / "movie_001").mkdir(parents=True)
    (dataset_root / "data" / "movie_001" / "content.json").write_text(
        json.dumps(movie, ensure_ascii=False), encoding="utf-8")

    resp = _post_run(client, str(dataset_root), mode="open",
                     policy={"min_confidence": 0.5})
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]

    sample_dir = Path(client.app.state.settings.mtg_prompt_sample_dir)
    # 默认 mock 流程跑到的五个阶段（Judge 拆分为质量与相关性两步，verify 需要疑似
    # 库词的特殊构造触发，非本任务契约点）
    for stage in ("stage1", "stage2", "judge_quality", "judge_relevance",
                  "semantic_dedup"):
        example = json.loads(
            (sample_dir / f"{stage}_example.json").read_text(encoding="utf-8"))
        assert example["run_id"].startswith(f"{run_id}:"), (stage, example)
        assert example["model"] == "mock-1"
        assert example["messages"]
        assert (sample_dir / f"{stage}_result.txt").read_text(encoding="utf-8")
        if stage == "judge_quality":
            assert "## 开放标签纯文本质量评分" in example["messages"][0]["content"]
        elif stage == "judge_relevance":
            assert "## 开放标签" in example["messages"][0]["content"]
            assert "## 开放标签纯文本质量评分" not in example["messages"][0]["content"]
        elif stage == "stage2":
            template = (sample_dir / f"{stage}_template.json").read_text(encoding="utf-8")
            prompt = json.dumps(example["messages"], ensure_ascii=False)
            for text in (template, prompt):
                assert "## 库里已有的标签" not in text
                assert "请输出尚未收录的表述" not in text
            assert "## 第一阶段逐场候选" in prompt
            assert "dir_theme" not in prompt
            assert "情节事件" not in prompt


def test_run_websearch_succeeds_with_zero_output(client, tmp_path):
    """websearch run：库里有 dir_online 目录但零网络（MockLLM）→ 无检索
    命中 → 零产出，run 照常 succeeded（证据口径：不采用 LLM 凭片名作答
    的结果）。"""
    from tests.library_fixture import library_root, write_library

    dirs = [
        {"dir_id": "dir_attr", "parent_id": None, "level": 1,
         "dir_name": "属性类标签", "dir_type": "dir_asset",
         "applicable_scope": "content", "description": "", "aliases": []},
        {"dir_id": "dir_award", "parent_id": "dir_attr", "level": 2,
         "dir_name": "获奖情况/荣誉", "dir_type": "dir_online",
         "applicable_scope": "content",
         "description": "影片获得的奖项与荣誉全称", "aliases": []},
        {"dir_id": "dir_content", "parent_id": None, "level": 1,
         "dir_name": "内容类标签", "dir_type": "dir_static",
         "applicable_scope": "content", "description": "", "aliases": []},
        {"dir_id": "dir_source", "parent_id": "dir_content", "level": 2,
         "dir_name": "素材来源", "dir_type": "dir_online",
         "applicable_scope": "content",
         "description": "作品的内容来源与改编出处", "aliases": []},
    ]
    tags = [
        {"tag_id": "tag_script", "dir_id": "dir_source", "tag_name": "剧本翻拍",
         "tag_type": "val_fixed", "description": "翻拍来源", "status": "active"},
    ]
    write_library(library_root(), dirs=dirs, tags=tags)
    dataset_root = _write_dataset(tmp_path / "dataset", assets=1)

    resp = _post_run(client, dataset_root, mode="websearch",
                     policy={"search_provider": "baidu"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "succeeded"
    run_id = resp.json()["run_id"]

    detail = client.get(f"/api/v1/generation/runs/{run_id}").json()
    assert detail["status"] == "succeeded"
    assert detail["prompt_version"] == "websearch-v6"  # 打标任务默认走 v6 新流程
    assert detail["model_version"] == "mock-1"
    assert client.get(f"/api/v1/generation/runs/{run_id}/results").json() == []


# ---------------------------------------------------------------- 列表与守卫


def test_run_list_comes_from_disk_scan(client, tmp_path):
    """GET /generation/runs：磁盘扫描（目录名降序 = 最新在前），坏目录跳过。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    first = _post_run(client, dataset_root, mode="closed",
                      policy={"min_confidence": 0.5}).json()["run_id"]
    second = _post_run(client, dataset_root, mode="open",
                       policy={"min_confidence": 0.5}).json()["run_id"]

    # 坏 run 目录：坏 meta.json（扫描跳过，不 500）
    bad_dir = Path(client.app.state.settings.generation_output_root) / "run-broken"
    bad_dir.mkdir(parents=True)
    (bad_dir / "meta.json").write_text("{oops", encoding="utf-8")

    resp = client.get("/api/v1/generation/runs")
    assert resp.status_code == 200
    listing = resp.json()
    ids = [row["run_id"] for row in listing]
    # 最新在前（目录名降序 = 时间序；同秒内随机段无序，接受协议口径）
    assert set(ids[:2]) == {second, first}
    assert all(row.get("status") for row in listing)
    assert "run-broken" not in ids


def test_bad_run_dir_get_detail_not_500(client, tmp_path):
    """坏 run 目录（坏 meta.json）：详情 404 不 500（读侧容错）。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    good = _post_run(client, dataset_root, mode="closed",
                     policy={"min_confidence": 0.5}).json()["run_id"]
    bad_dir = _run_dir(client, "run-20260101-000000-bad1")
    bad_dir.mkdir(parents=True)
    (bad_dir / "meta.json").write_text("{oops", encoding="utf-8")

    assert client.get(f"/api/v1/generation/runs/{good}").status_code == 200
    resp = client.get("/api/v1/generation/runs/run-20260101-000000-bad1")
    assert resp.status_code == 404
    assert "不存在" in resp.json()["detail"]


def test_run_open_terminal_malformed_started_at_not_500(client, tmp_path):
    """open 终态 run 的 meta.started_at 畸形：详情 200 不 500（回归钉）。

    _read_open_run_audit 对 started_at 做 fromisoformat（mtime 陈旧守卫的
    起点）——畸形值在修复前直接 ValueError 冒泡 500，修复后按"无起点"
    处理（守卫失活），详情照常返回且 audit 聚合不受影响。对照
    test_bad_run_dir_get_detail_not_500 的写法：真跑一个 open run（audit
    已落盘）→ 只把 started_at 改写成畸形值（meta 其余字段保持完好）。
    """
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    run_id = _post_run(client, dataset_root, mode="open",
                       policy={"min_confidence": 0.5}).json()["run_id"]
    meta_path = _run_dir(client, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["status"] == "succeeded"  # open 终态（audit 已落盘）

    meta["started_at"] = "not-a-timestamp"  # 畸形：fromisoformat 必炸
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    resp = client.get(f"/api/v1/generation/runs/{run_id}")
    assert resp.status_code == 200, resp.text
    state = resp.json()
    assert state["status"] == "succeeded"
    assert state["started_at"] == "not-a-timestamp"
    # open 终态 audit 聚合照常返回（mtime 守卫失活，asset_id 校验仍在）
    assert set(state.get("audit") or {}) == {"movie_001", "movie_002"}


def test_run_id_path_guard(client):
    """run_id 路径守卫：越界形态（反斜杠/绝对路径）404 非 500；未知 run 404。"""
    assert client.get(
        "/api/v1/generation/runs/..%5Cescape").status_code == 404
    resp = client.get("/api/v1/generation/runs/C:%5CWindows%5Ctemp")
    assert resp.status_code == 404 and "不存在" in resp.json()["detail"]
    assert client.get(
        "/api/v1/generation/runs/run-20261208-000000-abcd").status_code == 404
    # run_id 形态校验锚定：形态外的 id 直接 404（不进目录解析）
    assert client.get("/api/v1/generation/runs/run-123").status_code == 404


# ---------------------------------------------------------------- files 端点


def test_run_files_whitelist_and_llm_raw_download(client, tmp_path):
    """files 白名单：meta/progress/results + llm_raw/<tt>.json + audit 报告
    可下；白名单外 / 越界 404。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    run_id = _post_run(client, dataset_root, mode="closed",
                       policy={"min_confidence": 0.5}).json()["run_id"]
    base = f"/api/v1/generation/runs/{run_id}/files"

    assert client.get(f"{base}/meta.json").status_code == 200
    assert client.get(f"{base}/progress.jsonl").status_code == 200
    assert client.get(f"{base}/results.json").status_code == 200
    raw = client.get(f"{base}/llm_raw/movie_001.json")
    assert raw.status_code == 200
    assert json.loads(raw.content)

    # closed 置信度 MD 报告（audit/ 下动态名）：可下
    audit_dir = _run_dir(client, run_id) / "audit"
    report_name = f"audit/{next(audit_dir.glob('*.md')).name}"
    assert client.get(f"{base}/{report_name}").status_code == 200

    # 白名单外与越界：404（`..%2F` 编码形态直达守卫；裸 ../ 会被 httpx2
    # 规整成白名单内的 meta.json——穿越防线在 resolve_run_file）
    assert client.get(f"{base}/meta.json.tmp").status_code == 404
    assert client.get(f"{base}/..%2F..%2Fmeta.json").status_code == 404
    assert client.get(f"{base}/llm_raw/..%2F..%2Fmeta.json").status_code == 404
    assert client.get(f"{base}/llm_raw/bad..name.json").status_code == 404
    assert client.get(f"{base}/whatever.txt").status_code == 404


# ---------------------------------------------------------------- run 删除


def test_delete_generation_run_removes_dir_then_404(client, tmp_path):
    """终态 run 删除：目录消失、列表少一行；重复删 404。"""
    _seed_library()
    root = _write_dataset(tmp_path / "dataset")
    run_id = _post_run(client, root, mode="closed",
                       policy={"min_confidence": 0.5}).json()["run_id"]
    out = Path(client.app.state.settings.generation_output_root) / run_id
    assert out.is_dir()
    assert client.delete(f"/api/v1/generation/runs/{run_id}").json() == {"ok": True}
    assert not out.exists()
    # 列表少一行：DELETE 后 run_id 集不含该 run（磁盘扫描不出已删目录）
    listed = {row["run_id"] for row in client.get("/api/v1/generation/runs").json()}
    assert run_id not in listed
    assert client.delete(f"/api/v1/generation/runs/{run_id}").status_code == 404


def test_delete_generation_run_active_409(client, tmp_path):
    """meta status=running → 409，目录保留。"""
    _seed_library()
    root = _write_dataset(tmp_path / "dataset")
    run_id = _post_run(client, root, mode="closed",
                       policy={"min_confidence": 0.5}).json()["run_id"]
    p = Path(client.app.state.settings.generation_output_root) / run_id / "meta.json"
    meta = json.loads(p.read_text(encoding="utf-8"))
    meta["status"] = "running"
    p.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    assert client.delete(f"/api/v1/generation/runs/{run_id}").status_code == 409
    assert p.parent.exists()  # 目录保留（封「rmtree 挪到 409 前」的回归路径）


def test_delete_generation_run_missing_meta_deletable(client, tmp_path):
    """meta 缺失/损坏目录可删（Review Focus 3：半途垃圾目录正是删除对象）。"""
    d = Path(client.app.state.settings.generation_output_root) / "run-20260101-000000-bad1"
    d.mkdir(parents=True)
    (d / "meta.json").write_text("{oops", encoding="utf-8")
    assert client.delete("/api/v1/generation/runs/run-20260101-000000-bad1").json() == {"ok": True}
    assert not d.exists()


# ---------------------------------------------------------------- POST 校验


def test_post_run_dataset_root_missing_422(client, tmp_path):
    _seed_library()
    resp = _post_run(client, str(tmp_path / "no-such-dataset"), mode="closed")
    assert resp.status_code == 422
    assert "数据集" in resp.json()["detail"]


def test_post_run_unknown_mode_422(client, tmp_path):
    dataset_root = _write_dataset(tmp_path / "dataset")
    resp = _post_run(client, dataset_root, mode="hybrid")
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert "closed" in detail and "open" in detail


def test_post_run_unknown_asset_404_and_empty_assets_422(client, tmp_path):
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")
    resp = _post_run(client, dataset_root, mode="closed",
                     assets=["tt_none"])
    assert resp.status_code == 404
    assert "tt_none" in resp.json()["detail"]

    resp = _post_run(client, dataset_root, mode="closed", assets=[])
    assert resp.status_code == 422


def test_post_run_batch_and_web_memes_only_for_open_422(client, tmp_path):
    dataset_root = _write_dataset(tmp_path / "dataset")
    resp = _post_run(client, dataset_root, mode="closed",
                     generation_batch={"scenes": 1, "directories": 1})
    assert resp.status_code == 422
    resp = _post_run(client, dataset_root, mode="closed",
                     web_memes_enabled=False)
    assert resp.status_code == 422
    resp = _post_run(client, dataset_root, mode="closed",
                     web_memes_provider="bocha")
    assert resp.status_code == 422
    resp = _post_run(client, dataset_root, mode="open",
                     web_memes_enabled=True, web_memes_provider="unknown")
    assert resp.status_code == 422


def test_post_run_websearch_flow_only_for_eval_422(client, tmp_path):
    """websearch 打标任务固定 v6 新流程与定制关键字：v5 / 生成词源仅评测
    任务可用（编排层 422）。"""
    dataset_root = _write_dataset(tmp_path / "dataset")
    resp = _post_run(client, dataset_root, mode="websearch",
                     policy={"websearch_flow": "v5"})
    assert resp.status_code == 422 and "该配置仅评测可用" in resp.json()["detail"]
    resp = _post_run(client, dataset_root, mode="websearch",
                     policy={"websearch_keyword_source": "generated"})
    assert resp.status_code == 422 and "该配置仅评测可用" in resp.json()["detail"]


@pytest.mark.parametrize(("configured", "expected"), [
    ("dialogue,video", ["dialogue", "video"]),
    ("invalid", None),
])
def test_open_batch_defaults_include_configured_modalities(client, monkeypatch, configured, expected):
    monkeypatch.setattr(client.app.state.settings, "mtg_modalities", configured)
    resp = client.get("/api/v1/generation/open-batch-defaults")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"scenes", "directories", "characters", "web_memes_enabled", "modalities"}
    assert body["modalities"] == expected


# ---------------------------------------------------------------- 失败路径


def test_run_empty_library_fails_with_error(client, tmp_path):
    """空库 closed：run failed（error 透出），零入库。"""
    from tests.library_fixture import library_root, write_library

    write_library(library_root(), dirs=[], tags=[])
    dataset_root = _write_dataset(tmp_path / "dataset")
    resp = _post_run(client, dataset_root, mode="closed")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "failed"

    meta = json.loads((_run_dir(client, body["run_id"]) / "meta.json")
                      .read_text(encoding="utf-8"))
    assert meta["status"] == "failed"
    assert "候选标签为空" in meta["error"]
    assert meta["failed"] == 2 and meta["done"] == 0

    with client.app.state.session_factory() as session:
        from tagplatform.capabilities.storage.models import PreAssetTag
        assert session.query(PreAssetTag).count() == 0


def test_run_import_failure_records_import_error(client, tmp_path, monkeypatch):
    """入库失败：创建响应和 run 详情都报告 failed 并保留失败原因。"""
    from tagplatform.capabilities.storage.repositories.generation import (
        SqlGenerationImportRepository,
    )

    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")

    def boom(self, run_dir, *, origin):
        raise RuntimeError("导入故障（桩）")

    monkeypatch.setattr(SqlGenerationImportRepository, "import_run", boom)
    resp = _post_run(client, dataset_root, mode="closed",
                     policy={"min_confidence": 0.5})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "failed"

    detail = client.get(f"/api/v1/generation/runs/{body['run_id']}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "failed"
    assert "导入故障" in detail.json()["import_error"]

    with client.app.state.session_factory() as session:
        from tagplatform.capabilities.storage.models import PreAssetTag
        assert session.query(PreAssetTag).count() == 0  # 导入失败零入库


def test_run_uses_content_dataset_root_when_omitted_and_exposes_closed_audit(
    client, tmp_path, monkeypatch,
):
    """未传 dataset_root 时默认采用内容管理生效配置；closed 详情含结构化审计，结果含目录路径。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset", assets=1)
    default_root = Path(client.get("/api/v1/dataset/root").json()["root"])
    _write_dataset(default_root, assets=1)
    for root, label in ((default_root, "default"), (Path(dataset_root), "selected")):
        frames = root / "data" / "movie_001" / "frames"
        frames.mkdir()
        for i in range(1, 6):
            (frames / f"scene_001_frame_{i}.png").write_bytes(f"{label}-{i}".encode())
    seen_frames = set()
    complete = client.app.state.llm.complete

    def record_frames(messages, run_id):
        for message in messages:
            if isinstance(message["content"], list):
                for part in message["content"]:
                    if part["type"] == "image_url":
                        seen_frames.add(base64.b64decode(part["image_url"]["url"].split(",")[1]))
        return complete(messages, run_id)

    monkeypatch.setattr(client.app.state.llm, "complete", record_frames)
    set_resp = client.post("/api/v1/dataset/root", json={"root": dataset_root})
    assert set_resp.status_code == 200

    resp = client.post(
        "/api/v1/generation/runs",
        json={"assets": ["movie_001"], "mode": "closed", "policy": {"min_confidence": 0.5}},
    )
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]
    assert seen_frames == {b"selected-3"}  # v11 帧预算默认 10：单场景取中帧

    detail = client.get(f"/api/v1/generation/runs/{run_id}").json()
    assert detail["dataset_root"] == dataset_root
    assert detail["asset_id"] == "movie_001"
    assert detail["asset_name"] == "示例电影"
    closed_audit = detail["closed_audit"]["movie_001"]
    assert closed_audit["mode"] == "closed"
    assert closed_audit["funnel"]["n_recall"] > 0
    assert closed_audit["trace"]["candidates"]
    assert closed_audit["confidence"]

    results = client.get(f"/api/v1/generation/runs/{run_id}/results").json()
    assert results
    assert all(row["dir_name"] in ("主类型", "情绪基调") for row in results)
    assert all(row["dir_path"] in ("主类型", "情绪基调") for row in results)


def test_run_websearch_exposes_structured_audit(client, tmp_path):
    """websearch 任务落盘并内联返回检索审计数据。

    v2：默认库没有 dir_online 目录 → 整轮跳过（skipped_reason 提示把
    参与目录改成 dir_online），审计结构含 target_dir_count/directories。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset", assets=1)
    resp = _post_run(client, dataset_root, assets=["movie_001"], mode="websearch")
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]

    detail = client.get(f"/api/v1/generation/runs/{run_id}").json()
    ws_audit = detail["websearch_audit"]["movie_001"]
    assert ws_audit["mode"] == "websearch"
    assert ws_audit["asset_id"] == "movie_001"
    assert ws_audit["title"] == "示例电影"
    assert ws_audit["provider"] == "bocha"
    assert ws_audit["prompt_version"] == "websearch-v6"  # 打标任务默认走 v6 新流程
    assert ws_audit["target_dir_count"] == 0
    assert ws_audit["directories"] == []
    assert ws_audit["skipped_reason"]


def test_run_closed_levels_recorded_in_meta(client, tmp_path):
    """closed 粒度开关留痕：policy.levels 并进 meta.policy；缺省回落
    全三开（向后兼容老 payload/评测注入）。"""
    _seed_library()
    dataset_root = _write_dataset(tmp_path / "dataset")

    body = _post_run(client, dataset_root, mode="closed",
                     policy={"min_confidence": 0.5,
                             "levels": ["content"]}).json()
    run_id = body["run_id"]
    assert body["status"] == "succeeded", body.get("message", "")

    meta = json.loads((_run_dir(client, run_id) / "meta.json")
                      .read_text(encoding="utf-8"))
    assert meta["policy"]["levels"] == ["content"]

    # 缺省：不传 levels → 落盘回全三开默认
    body2 = _post_run(client, dataset_root, mode="closed",
                      policy={"min_confidence": 0.5}).json()
    run_id2 = body2["run_id"]
    meta2 = json.loads((_run_dir(client, run_id2) / "meta.json")
                       .read_text(encoding="utf-8"))
    assert meta2["policy"]["levels"] == ["content", "scene", "character"]
