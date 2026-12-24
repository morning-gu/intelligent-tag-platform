"""生成 run 执行器测试（数据层重构 Task 7 cutover）。

TaskExecutor.submit_run(run_dir, GenerationRunParams) 的四步执行序契约：
- test_submit_run_sync_writes_artifacts_and_imports：workers=0 同步执行
  （submit 返回即终态）——meta/progress/results/llm_raw 齐备、pre 行
  pending 带 asset_name/run_id（run 回指 meta 的 run id；任务留痕列已删）；
- test_submit_run_thread_pool：真线程池 + 文件库（:memory: 每连接独立，
  跨线程不可见），submit 后轮询 meta 至 succeeded（上限 10s），验证
  线程内仓储短会话路径（装配快照与入库两处 DB）；
- test_submit_run_open_mode_succeeds：open 模式走 mtg 产线（审计落
  run_dir/audit、不回填向量）；
- test_submit_run_empty_library_fails：空库 closed → run failed（error
  透出"候选标签为空"）、零入库、results 空正典照常落盘；
- test_submit_run_import_failure_marks_run_failed：入库失败（桩
  抛错）将 run 置为 failed，meta.import_error 留痕。

夹具口径同 test_api_generation_runs：迷你数据集（data/<asset_id>/
content.json）+ 30 枚库标签（MockLLM 模式 D 全量打分——Phase 5 起
closed 恒走 v5 多腿，30 枚候选零产出是小概率事件）。
"""

import json
import time
from pathlib import Path

from conftest import MOCK_EMBEDDER, MOCK_LLM

from tagplatform.capabilities.storage import create_engine_for, make_session_factory
from tagplatform.capabilities.storage.models import Base, PreAssetTag
from tagplatform.capabilities.storage.repositories.generation import (
    SqlGenerationImportRepository,
)
from tagplatform.services.runs.protocol import read_meta, read_progress
from tagplatform.settings import Settings
from tagplatform.tasks import GenerationRunParams, TaskExecutor

_CONTENT_DATA = json.loads(
    (Path(__file__).parent / "fixtures" / "content_movie.json").read_text(
        encoding="utf-8")
)


def _seed_catalog(session, per_type: int = 15) -> None:
    """播种 per_type × 2（genre/mood）枚目录标签（30 枚消 Mock 采样 flake）。

    沿用 v2 库口径：write_library 直灌已绑定引擎（tag_catalog/tag_define）。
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
        name, desc = f"类型标签{i}", f"类型描述文本{i}"
        tags.append({"tag_id": f"tag_g_{i:02d}", "dir_id": "dir_genre",
                     "tag_name": name, "tag_type": "val_fixed",
                     "description": desc, "status": "active"})
    for i in range(per_type):
        name, desc = f"情绪标签{i}", f"情绪描述文本{i}"
        tags.append({"tag_id": f"tag_m_{i:02d}", "dir_id": "dir_mood",
                     "tag_name": name, "tag_type": "val_fixed",
                     "description": desc, "status": "active"})
    write_library(library_root(), dirs=dirs, tags=tags)


def _write_dataset(root: Path) -> str:
    """迷你数据集：data/movie_001/content.json（平台形态 fixture）。"""
    asset_dir = root / "data" / "movie_001"
    asset_dir.mkdir(parents=True, exist_ok=True)
    (asset_dir / "content.json").write_text(
        json.dumps(_CONTENT_DATA, ensure_ascii=False), encoding="utf-8")
    return str(root)


def _make_executor(factory, workers: int, *, output_root: Path,
                   **settings_overrides) -> TaskExecutor:
    """构建执行器（workers=0 同步 / >0 线程池），输出根指向 tmp。

    settings_overrides：透传给 Settings 的字段覆盖（如
    closed_confidence_enabled=False 驱动开关关闭用例）。
    """
    settings = Settings(output_root=str(output_root), **settings_overrides)
    return TaskExecutor(factory, MOCK_LLM, MOCK_EMBEDDER, workers,
                        settings=settings)


def _new_run_dir(output_root: Path) -> Path:
    """建 run 目录并写 running 骨架 meta（模拟编排层提交前的准备）。"""
    from tagplatform.services.runs.protocol import create_run_dir, write_meta

    run_id, run_dir = create_run_dir(Path(output_root) / "generation")
    write_meta(run_dir, {"run_id": run_id, "status": "running", "mode": "closed",
                         "total": 1, "done": 0, "failed": 0})
    return run_dir


# ---- submit_run：workers=0 同步模式 ----


def test_submit_run_sync_writes_artifacts_and_imports(tmp_path):
    from tests.library_fixture import bind_engine, unbind_engine

    engine = create_engine_for(str(tmp_path / "runner_sync.db"))
    Base.metadata.create_all(engine)
    bind_engine(engine)  # 标签库 JSON → tag_catalog/tag_define（外键父行）
    factory = make_session_factory(engine)
    with factory() as s:
        _seed_catalog(s)
    output_root = tmp_path / "outputs"
    dataset_root = _write_dataset(tmp_path / "dataset")

    executor = _make_executor(factory, 0, output_root=output_root)
    try:
        run_dir = _new_run_dir(output_root)
        executor.submit_run(run_dir, GenerationRunParams(
            dataset_root=dataset_root, asset_ids=["movie_001"],
            mode="closed", policy=None))
        meta = read_meta(run_dir)
        assert meta["status"] == "succeeded" and meta["error"] is None
        assert meta["total"] == 1 and meta["done"] == 1 and meta["failed"] == 0
        assert meta["model_version"] == "mock-1" and meta["prompt_version"] == "7"
        assert meta.get("import_error") is None
        progress = read_progress(run_dir)
        assert len(progress) == 1 and progress[0]["ok"]
        assert progress[0]["produced"] >= 1
        assert (run_dir / "llm_raw" / "movie_001.json").is_file()
        results = json.loads((run_dir / "results.json").read_text(encoding="utf8"))
        assert results and results[0]["asset_id"] == "movie_001"
        with factory() as s:
            rows = s.query(PreAssetTag).all()
            assert rows
            assert all(r.run_id == meta["run_id"] for r in rows)
            assert all(r.asset_name == _CONTENT_DATA["asset"]["title"]
                       for r in rows)
    finally:
        unbind_engine(engine)
        executor.shutdown()
    engine.dispose()


def test_submit_run_thread_pool(tmp_path):
    """真线程池 + 文件库：线程内仓储短会话执行，submit 后轮询 meta 至终态。

    :memory: 库每连接独立，工作线程会话看不到主线程数据——必须文件库。
    """
    from tests.library_fixture import bind_engine, unbind_engine

    engine = create_engine_for(str(tmp_path / "runner_pool.db"))
    Base.metadata.create_all(engine)
    bind_engine(engine)
    factory = make_session_factory(engine)
    with factory() as s:
        _seed_catalog(s)
    output_root = tmp_path / "outputs"
    dataset_root = _write_dataset(tmp_path / "dataset")

    executor = _make_executor(factory, 2, output_root=output_root)
    try:
        run_dir = _new_run_dir(output_root)
        executor.submit_run(run_dir, GenerationRunParams(
            dataset_root=dataset_root, asset_ids=["movie_001"], mode="closed"))
        deadline = time.monotonic() + 10.0
        meta = read_meta(run_dir) or {}
        while time.monotonic() < deadline:
            meta = read_meta(run_dir) or {}
            if meta.get("status") not in (None, "running"):
                break
            time.sleep(0.05)
        assert meta.get("status") == "succeeded", meta
        with factory() as s:
            assert s.query(PreAssetTag).count() >= 1
    finally:
        unbind_engine(engine)
        executor.shutdown()
    engine.dispose()


def test_submit_run_open_mode_succeeds(tmp_path):
    """open 模式走 mtg 产线：run 终态 succeeded、审计落 run_dir/audit。"""
    from tests.library_fixture import bind_engine, unbind_engine

    engine = create_engine_for(str(tmp_path / "runner_open.db"))
    Base.metadata.create_all(engine)
    bind_engine(engine)
    factory = make_session_factory(engine)
    with factory() as s:
        _seed_catalog(s)
    output_root = tmp_path / "outputs"
    dataset_root = _write_dataset(tmp_path / "dataset")

    executor = _make_executor(factory, 0, output_root=output_root)
    try:
        run_dir = _new_run_dir(output_root)
        meta = read_meta(run_dir)
        executor.submit_run(run_dir, GenerationRunParams(
            dataset_root=dataset_root, asset_ids=["movie_001"], mode="open"))
        meta = read_meta(run_dir)
        assert meta["status"] == "succeeded", meta
        assert meta["prompt_version"]  # mtg 口径版本
        # mtg 审计按资产分文件落 run_dir/audit（T7 修复：不落兜底目录、
        # 不按 run_id 命名——多资产独立）
        audit_path = run_dir / "audit" / "movie_001.json"
        assert audit_path.is_file()
        fallback = Path(output_root) / "generation" / "audit"
        assert not fallback.exists() or not any(fallback.iterdir())
        with factory() as s:
            assert s.query(PreAssetTag).count() >= 1
    finally:
        unbind_engine(engine)
        executor.shutdown()
    engine.dispose()


def test_submit_run_empty_library_fails(tmp_path):
    """空库 closed → run failed（error 透出原因），零入库。"""
    from tests.library_fixture import bind_engine, library_root, unbind_engine, write_library

    engine = create_engine_for(str(tmp_path / "runner_empty.db"))
    Base.metadata.create_all(engine)
    bind_engine(engine)
    write_library(library_root(), dirs=[], tags=[])
    factory = make_session_factory(engine)
    output_root = tmp_path / "outputs"
    dataset_root = _write_dataset(tmp_path / "dataset")

    executor = _make_executor(factory, 0, output_root=output_root)
    try:
        run_dir = _new_run_dir(output_root)
        executor.submit_run(run_dir, GenerationRunParams(
            dataset_root=dataset_root, asset_ids=["movie_001"], mode="closed"))
        meta = read_meta(run_dir)
        assert meta["status"] == "failed"
        assert "候选标签为空" in meta["error"]
        assert meta["failed"] == 1 and meta["done"] == 0
        results = json.loads((run_dir / "results.json").read_text(encoding="utf8"))
        assert results == []  # 失败 run 的正典照常落盘（空集）
        with factory() as s:
            assert s.query(PreAssetTag).count() == 0
    finally:
        unbind_engine(engine)
        executor.shutdown()
    engine.dispose()


def test_submit_run_import_failure_marks_run_failed(tmp_path, monkeypatch):
    """入库时仍处于 running，失败后发布 failed 并保留产物。"""
    from tests.library_fixture import bind_engine, unbind_engine

    engine = create_engine_for(str(tmp_path / "runner_import.db"))
    Base.metadata.create_all(engine)
    bind_engine(engine)
    factory = make_session_factory(engine)
    with factory() as s:
        _seed_catalog(s)
    output_root = tmp_path / "outputs"
    dataset_root = _write_dataset(tmp_path / "dataset")

    observed = {}

    def boom(self, run_dir, *, origin):
        observed.update(read_meta(run_dir))
        raise RuntimeError("导入桩故障")

    monkeypatch.setattr(SqlGenerationImportRepository, "import_run", boom)
    executor = _make_executor(factory, 0, output_root=output_root)
    try:
        run_dir = _new_run_dir(output_root)
        executor.submit_run(run_dir, GenerationRunParams(
            dataset_root=dataset_root, asset_ids=["movie_001"], mode="closed"))
        meta = read_meta(run_dir)
        assert observed["status"] == "running"
        assert not observed.get("finished_at")
        assert meta["status"] == "failed"
        assert meta["finished_at"]
        assert "导入桩故障" in meta["import_error"]
        assert json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
        with factory() as s:
            assert s.query(PreAssetTag).count() == 0
    finally:
        unbind_engine(engine)
        executor.shutdown()
    engine.dispose()


def test_submit_run_confidence_switch_off_persists_null(tmp_path):
    """closed_confidence_enabled=False：跳过 Craw 计算，confidence 落 NULL。"""
    from tests.library_fixture import bind_engine, unbind_engine

    engine = create_engine_for(str(tmp_path / "runner_conf_off.db"))
    Base.metadata.create_all(engine)
    bind_engine(engine)
    factory = make_session_factory(engine)
    with factory() as s:
        _seed_catalog(s)
    output_root = tmp_path / "outputs"
    dataset_root = _write_dataset(tmp_path / "dataset")

    executor = _make_executor(factory, 0, output_root=output_root,
                               closed_confidence_enabled=False)
    try:
        run_dir = _new_run_dir(output_root)
        executor.submit_run(run_dir, GenerationRunParams(
            dataset_root=dataset_root, asset_ids=["movie_001"],
            mode="closed", policy=None))
        meta = read_meta(run_dir)
        assert meta["status"] == "succeeded" and meta["error"] is None
        assert meta["done"] == 1 and meta["failed"] == 0
        results = json.loads((run_dir / "results.json").read_text(encoding="utf8"))
        assert results and all(row["confidence"] is None for row in results)
        # 置信度 MD 报告不产出（audit 目录允许有 funnel 的 movie_001.json，
        # 但不允许有任何 .md）
        audit_dir = run_dir / "audit"
        assert not list(audit_dir.glob("*.md"))
        with factory() as s:
            rows = s.query(PreAssetTag).all()
            assert rows and all(r.confidence is None for r in rows)
    finally:
        unbind_engine(engine)
        executor.shutdown()
    engine.dispose()


def test_cancel_open_run_stops_queued_requests_and_keeps_checkpoint(tmp_path, monkeypatch):
    from threading import Event
    from tests.library_fixture import bind_engine, unbind_engine
    from tagplatform.capabilities.llm.mock import MockLLMClient

    engine = create_engine_for(str(tmp_path / "cancel.db"))
    Base.metadata.create_all(engine)
    bind_engine(engine)
    factory = make_session_factory(engine)
    entered, release = Event(), Event()
    calls = []

    class Client(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            calls.append(run_id)
            if ":judge:" in run_id:
                entered.set()
                assert release.wait(8)
            return super().complete(messages, run_id)

    executor = TaskExecutor(factory, Client(), MOCK_EMBEDDER, 1, settings=Settings(use_mock_llm=True))
    try:
        with factory() as session:
            _seed_catalog(session)
        run = _new_run_dir(tmp_path)
        executor.submit_run(run, GenerationRunParams(
            _write_dataset(tmp_path / "dataset"), ["movie_001"], "open", concurrency=1))
        assert entered.wait(8)
        for _ in range(100):
            progress = read_meta(run).get("request_progress")
            if progress and progress["movies"].get("movie_001", {}).get("stage") == "judge":
                break
            Event().wait(0.02)
        assert progress["movies"]["movie_001"]["stage"] == "judge"
        assert progress["inflight"] == 1
        # 唯一 worker 尚在处理第一片，第二个任务在队列中取消。
        from unittest.mock import Mock
        queued = _new_run_dir(tmp_path)
        executor.submit_run(queued, GenerationRunParams(str(tmp_path), ["movie_001"], "open"))
        assert executor.cancel(queued.name)
        load, persist = Mock(), Mock()
        monkeypatch.setattr(executor._library_repo, "load_snapshot", load)
        monkeypatch.setattr(executor._import_repo, "import_run", persist)
        assert executor.cancel(run.name)
        assert not executor.cancel(run.name)
        release.set()
        executor.shutdown()
        assert read_meta(queued)["status"] == "cancelled"
        load.assert_not_called()
        persist.assert_not_called()
        meta = read_meta(run)
        assert meta["status"] == "cancelled" and meta["done"] == 0
        assert ":judge:" in calls[-1]
        audit = json.loads((run / "audit/movie_001.json").read_text(encoding="utf8"))
        assert audit["candidates"] and audit["stage"] == "cancelled"
    finally:
        release.set()
        executor.shutdown()
        unbind_engine(engine)
        engine.dispose()
