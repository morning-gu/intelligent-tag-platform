"""后台标签导入：串行执行，任务状态和摘要保存在输出目录。"""

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from shutil import copyfileobj
from threading import Lock
from typing import BinaryIO

from tagplatform.capabilities.storage.repositories.library import SqlTagLibraryRepository
from tagplatform.services.runs.protocol import create_run_dir, list_runs, read_meta, write_meta
from tagplatform.services.tags.governance.upload import TagImportFileError, parse_upload


logger = logging.getLogger(__name__)
ACTIVE_IMPORT_STATUSES = ("queued", "running")
_UPLOAD_NAME = "upload.bin"


class TagImportExecutor:
    def __init__(self, output_root: str, session_factory, embedder) -> None:
        self.root = Path(output_root).resolve()
        self._metadata_lock = Lock()
        self._repository = SqlTagLibraryRepository(session_factory, embedder=embedder)
        for task in list_runs(self.root):
            if task.get("status") in ACTIVE_IMPORT_STATUSES:
                run_id = task.get("run_id")
                run_dir = self._task_dir(run_id) if isinstance(run_id, str) else None
                if run_dir is None:
                    continue
                self._finish(run_dir, task, status="interrupted",
                             error="服务在导入期间停止，请核对标签库后重新上传")
                (run_dir / _UPLOAD_NAME).unlink(missing_ok=True)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tag-import")

    def shutdown(self) -> None:
        self._pool.shutdown(wait=True)

    def submit(self, upload: BinaryIO, file_name: str) -> dict:
        run_id, run_dir = create_run_dir(self.root)
        # 请求结束后 UploadFile 会关闭，先将上传文件复制到该任务的目录。
        upload_path = run_dir / _UPLOAD_NAME
        task = {
            "run_id": run_id, "file_name": file_name, "status": "queued",
            "step": "queued", "created_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            with upload_path.open("wb") as target:
                copyfileobj(upload, target)
            self._write(run_dir, task)
            self._pool.submit(self._run, run_dir, task.copy())
        except Exception:
            upload_path.unlink(missing_ok=True)
            (run_dir / "meta.json").unlink(missing_ok=True)
            raise
        return task

    def list(self) -> list[dict]:
        with self._metadata_lock:
            tasks = list_runs(self.root)
        return sorted(tasks, key=lambda task: task.get("created_at", ""), reverse=True)

    def get(self, run_id: str) -> dict | None:
        run_dir = self._task_dir(run_id)
        with self._metadata_lock:
            return read_meta(run_dir) if run_dir is not None else None

    def _task_dir(self, run_id: str) -> Path | None:
        candidate = (self.root / run_id).resolve()
        if candidate.parent == self.root and candidate.name == run_id:
            return candidate
        return None

    def _write(self, run_dir: Path, task: dict) -> None:
        # Windows 上读句柄打开时，原子替换会失败。
        with self._metadata_lock:
            write_meta(run_dir, task)

    def _finish(self, run_dir: Path, task: dict, *, status: str, **result) -> None:
        task.update(status=status, step="finished",
                    finished_at=datetime.now(timezone.utc).isoformat(), **result)
        self._write(run_dir, task)

    def _run(self, run_dir: Path, task: dict) -> None:
        upload_path = run_dir / _UPLOAD_NAME
        try:
            task.update(status="running", step="parsing")
            self._write(run_dir, task)
            parsed = parse_upload(upload_path.read_bytes(), task["file_name"])
            task.update(step="importing", parsed_rows=len(parsed.rows),
                        parse_error_count=len(parsed.errors))
            self._write(run_dir, task)
            result = self._repository.import_from_rows(parsed.rows, parse_errors=parsed.errors)
        except TagImportFileError as exc:
            self._finish(run_dir, task, status="failed", error=str(exc))
        except Exception:
            logger.exception("后台标签导入失败：%s", task["run_id"])
            self._finish(run_dir, task, status="failed",
                         error="标签导入失败，请查看服务日志")
        else:
            self._finish(run_dir, task, status="succeeded", summary=result.summary)
        finally:
            try:
                upload_path.unlink(missing_ok=True)
            except OSError:
                logger.warning("无法清理标签导入临时文件：%s", upload_path)
