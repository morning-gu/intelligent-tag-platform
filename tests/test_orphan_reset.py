"""孤儿 run 启动复位测试（Task 14，T7 停放项的低成本实现）。

覆盖契约（reset_orphan_runs，扫 generation_output_root 的磁盘 meta）：
- meta=running 的 run → status=interrupted（终态）+ error 注明"进程重启前
  未完成"，其余 meta 键原样保留；
- 非在途（succeeded/failed/interrupted）与坏 meta（缺/坏 JSON）不受影响，
  复位计数只含在途孤儿；
- 根不存在 → 0（零孤儿语义；幂等：再调返回 0）；
- lifespan 集成：app 启动（TestClient 进入）时执行复位——上一进程残留
  的 running run 在新进程首个请求前已是 interrupted。

reset_orphan_runs 收输出根（run 磁盘正典——执行器是进程内线程池，本
进程启动时不可能有存活的执行线程，running 一律为上一进程崩溃/被杀残留）。
"""

from pathlib import Path

from fastapi.testclient import TestClient

from tagplatform.services.runs.protocol import read_meta, write_meta
from tagplatform.tasks import reset_orphan_runs


def _make_run(root: Path, run_id: str, meta: dict | None) -> Path:
    """在 root 下建一个 run 目录并写 meta（None = 只建目录不写文件）。"""
    run_dir = root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if meta is not None:
        write_meta(run_dir, {"run_id": run_id, **meta})
    return run_dir


def _running_meta() -> dict:
    return {"status": "running", "mode": "closed", "total": 3, "done": 1}


def test_orphan_running_runs_reset_to_interrupted(tmp_path):
    """running 孤儿 → interrupted：error 注明进程重启、其余 meta 键保留。"""
    root = tmp_path / "outputs" / "generation"
    _make_run(root, "run-20261208-060000-ab12", _running_meta())

    assert reset_orphan_runs(root) == 1

    meta = read_meta(root / "run-20261208-060000-ab12")
    assert meta["status"] == "interrupted"
    assert "进程重启" in meta["error"]
    assert meta["mode"] == "closed"  # 其余键原样
    assert meta["total"] == 3 and meta["done"] == 1


def test_orphan_reset_ignores_non_running_and_bad_meta(tmp_path):
    """非在途（succeeded/failed/interrupted）与坏 meta 不动，计数只含 running。"""
    root = tmp_path / "outputs" / "generation"
    _make_run(root, "run-20261208-060001-0001",
              {"status": "succeeded", "done": 3})
    _make_run(root, "run-20261208-060001-0002",
              {"status": "failed", "error": "boom"})
    _make_run(root, "run-20261208-060001-0003",
              {"status": "interrupted", "error": "上次重启"})
    _make_run(root, "run-20261208-060001-0004", _running_meta())
    # 坏 meta：坏 JSON 与缺文件各一
    bad_json = root / "run-20261208-060001-0005"
    bad_json.mkdir(parents=True)
    (bad_json / "meta.json").write_text("{not-json", encoding="utf-8")
    _make_run(root, "run-20261208-060001-0006", None)
    # 非目录条目忽略
    (root / "progress.jsonl").write_text("", encoding="utf-8")

    assert reset_orphan_runs(root) == 1

    assert read_meta(root / "run-20261208-060001-0001")["status"] == "succeeded"
    assert read_meta(root / "run-20261208-060001-0002")["status"] == "failed"
    assert read_meta(
        root / "run-20261208-060001-0003")["status"] == "interrupted"
    assert read_meta(
        root / "run-20261208-060001-0004")["status"] == "interrupted"
    # 坏 JSON 文件原样未动（复位跳过，不重写不删除）
    assert (bad_json / "meta.json").read_text(encoding="utf-8") == "{not-json"
    assert not (root / "run-20261208-060001-0006" / "meta.json").exists()

    # 幂等：在途孤儿清零后再调返回 0
    assert reset_orphan_runs(root) == 0


def test_orphan_reset_missing_root_returns_zero(tmp_path):
    """输出根不存在 → 0（无 run 可复位，不抛）。"""
    assert reset_orphan_runs(tmp_path / "no-such-root") == 0


def test_orphan_reset_empty_root_returns_zero(tmp_path):
    """输出根存在但无 run 目录 → 0。"""
    root = tmp_path / "outputs" / "generation"
    root.mkdir(parents=True)
    assert reset_orphan_runs(root) == 0


def test_lifespan_resets_orphans_on_startup(tmp_path, client):
    """lifespan 集成：新 TestClient 进入（启动）时复位上一进程残留的
    running run——服务就绪前 meta 已是 interrupted（client fixture 的 app
    复用同一 tmp 输出根，用第二个 TestClient 模拟"重启后启动"）。"""
    root = Path(client.app.state.settings.generation_output_root)
    _make_run(root, "run-20261208-060002-cd34", _running_meta())

    with TestClient(client.app) as restarted:
        # 启动即复位：无需发请求，进入上下文后 meta 已是终态
        assert read_meta(root / "run-20261208-060002-cd34")["status"] == (
            "interrupted")
        # 应用照常服务（fresh 客户端无 cookie → 401，即路由栈已就绪）
        assert restarted.get("/api/v1/metrics/summary").status_code == 401
