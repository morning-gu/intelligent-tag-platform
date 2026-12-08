"""孤儿任务启动复位测试（Task 13）。

覆盖契约（brief 用例 + 非 running 行不受影响）：
- test_asset_build_orphan_reset：AssetBuildTask running 孤儿 → failed
  （error="进程重启中断"、finished_at 落库——措辞对齐 generation
  reset_orphan_running 现文案）；
- test_orphan_reset_ignores_non_running：非在途行（queued/succeeded）不受
  影响，复位计数只含在途孤儿（幂等语义同 reset_orphan_running：无在途
  可清时返回 0）。

Task 9：标签导入任务表退役（同步导入不再落任务行），reset_orphan_tasks
的 TagImportTask processing 复位段随之删除——本模块只剩资产构建孤儿。

reset_orphan_tasks(engine) 收引擎：内部自建独立 session 一次事务提交
（与 lifespan 启动期调用形态一致）；测试经 session.get_bind() 取当前
内存库引擎，复位后 expire_all 强制重读（跨 session 写入不进本 session
身份映射）。
"""

from tagplatform.capabilities.storage.models import (
    AssetBuildTask,
    MediaAsset,
)
from tagplatform.tasks import reset_orphan_tasks


def _seed_asset(session, asset_id: str = "movie_orphan_1") -> None:
    """播种媒体资产父行（asset_build_task.asset_id 外键指向 media_asset）。"""
    if session.get(MediaAsset, asset_id) is None:
        session.add(MediaAsset(asset_id=asset_id, asset_type="movie",
                               title="孤儿复位测试", created_at=None))
        session.flush()


def _add_build_task(session, task_id: str, status: str) -> AssetBuildTask:
    task = AssetBuildTask(task_id=task_id, asset_id="movie_orphan_1",
                          movie_id="movie_orphan_1", status=status,
                          total_scenes=3, done_scenes=1)
    session.add(task)
    return task


def test_asset_build_orphan_reset(session):
    """AssetBuildTask running 孤儿复位 failed：error 含重启说明 + finished_at 落库。"""
    _seed_asset(session)
    _add_build_task(session, "build_orphan", "running")
    session.commit()

    engine = session.get_bind()
    assert reset_orphan_tasks(engine) == 1

    session.expire_all()
    row = session.get(AssetBuildTask, "build_orphan")
    assert row.status == "failed"
    assert row.error == "进程重启中断"
    assert row.finished_at is not None


def test_orphan_reset_ignores_non_running(session):
    """非在途行不受影响：queued/succeeded 原样保留，复位计数只含 running。"""
    _seed_asset(session)
    _add_build_task(session, "build_queued", "queued")
    _add_build_task(session, "build_succeeded", "succeeded")
    _add_build_task(session, "build_running", "running")
    session.commit()

    engine = session.get_bind()
    assert reset_orphan_tasks(engine) == 1

    session.expire_all()
    statuses = {t.task_id: t.status for t in session.query(AssetBuildTask).all()}
    assert statuses == {
        "build_queued": "queued",
        "build_succeeded": "succeeded",
        "build_running": "failed",
    }
    # 幂等：在途孤儿清零后再调返回 0（与 reset_orphan_running 同语义）
    assert reset_orphan_tasks(engine) == 0
