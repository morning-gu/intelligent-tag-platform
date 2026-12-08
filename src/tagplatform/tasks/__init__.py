"""任务执行器包出口：纯任务管理器（提交/调度/线程池/孤儿复位）。

数据层重构 Task 7 定稿：本包只管任务生命周期调度——TaskExecutor 线程池
封装在 `runner` 子模块（submit_run 提交生成 run 的四步执行序列，执行
序列住 runner._execute_run：装配快照 → 零 DB 核心循环 → 磁盘正典落盘 →
自动入库；旧任务链的 DB 任务行不在 v4_0001 基线）。reset_orphan_runs 为
启动期孤儿复位（meta=running 的 run 置 interrupted，Task 14）。此处
重导出任务管理公共名字供 API 层与测试统一从 `tagplatform.tasks` 引用。

分层红线：本包不得 import fastapi（设计文档 §9.4）。
"""

from tagplatform.tasks.runner import (
    GenerationRunParams,
    TaskExecutor,
    reset_orphan_runs,
)

__all__ = [
    "GenerationRunParams",
    "TaskExecutor",
    "reset_orphan_runs",
]
