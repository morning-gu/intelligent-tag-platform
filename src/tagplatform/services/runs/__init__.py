"""run 目录协议包（数据层重构 Task 2）。

四域（generation / eval closed / open / websearch）共用的 run 目录
读写协议住在 `protocol.py`：纯 pathlib+json、零 DB、零业务语义。
"""
from tagplatform.services.runs.protocol import (
    AUDIT_DIRNAME,
    META_NAME,
    PROGRESS_NAME,
    RESULTS_NAME,
    append_progress,
    create_run_dir,
    generation_audit_root,
    list_runs,
    list_runs_with_ids,
    new_run_id,
    read_meta,
    read_progress,
    read_results,
    resolve_run_file,
    write_meta,
    write_results,
)

__all__ = [
    "AUDIT_DIRNAME",
    "META_NAME",
    "PROGRESS_NAME",
    "RESULTS_NAME",
    "append_progress",
    "create_run_dir",
    "generation_audit_root",
    "list_runs",
    "list_runs_with_ids",
    "new_run_id",
    "read_meta",
    "read_progress",
    "read_results",
    "resolve_run_file",
    "write_meta",
    "write_results",
]
