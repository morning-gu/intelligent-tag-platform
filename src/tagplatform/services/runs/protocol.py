"""run 目录磁盘协议（数据层重构 Task 2）。

四域（generation / eval closed / open / websearch）任务产物统一落
`<output_root>/<域>/<run_id>/`，run 目录固定三件文件 + 一个审计子目录：

    meta.json        状态机唯一真相（status/counts/started/finished_at…）
    progress.jsonl   增量进度行（每片一行，追加写）
    results.json     终态正典结果（一次性原子写）
    audit/           mtg 审计 JSON（open）与 closed 置信度 MD 报告共用

协议纪律：
- 纯 pathlib+json，零 DB、零业务语义——本模块不知道任何 Settings 字段，
  输出根一律由调用方传入；
- 写侧原子：整文件先写同目录 tmp 再 `os.replace`（同文件系统保证原子），
  进程中断只可能留下「旧文件」或「完整新文件」，绝无半截；
- 读侧容错：坏 meta 返回 None、list_runs 跳过坏目录、坏进度行跳过
  （设计文档 §执行策略：损坏/半成品 run 目录绝不让上层列表/详情端点 500）。

历史衔接：三个评测服务（eval/service.py、open_service.py、
websearch_service.py）在 Task 2 只切输出根（Settings 派生 property），
run 目录的创建/读写仍走各自实现；generation 侧在 Task 6 换到本协议。
"""
from __future__ import annotations

import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

#: run 目录固定文件名（meta / progress / results 三件）
META_NAME = "meta.json"
PROGRESS_NAME = "progress.jsonl"
RESULTS_NAME = "results.json"
#: run 内审计子目录名（mtg 审计 JSON 与 closed 置信度 MD 报告共用）
AUDIT_DIRNAME = "audit"

#: run_id 形态：`run-YYYYMMDD-HHMMSS-xxxx`（UTC 时间戳 + 4 位小写十六进制，
#: 与三个评测服务既有的 _new_run_id 同款；token 2 字节防同秒撞名）
_RUN_ID_RE = re.compile(r"run-\d{8}-\d{6}-[0-9a-z]{4}")


def new_run_id() -> str:
    """生成 run_id：`run-YYYYMMDD-HHMMSS-xxxx`（时间戳人读 + 随机防撞）。"""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"run-{stamp}-{secrets.token_hex(2)}"


def create_run_dir(root: Path) -> tuple[str, Path]:
    """在 root 下新建 run 目录，返回 `(run_id, run_dir)`。

    root 不存在时连父目录一起建（`parents=True`）。撞名（同秒并发、
    残留目录）换 token 重试 8 次，仍撞 → RuntimeError（输出根异常的
    显式失败优于静默并入，与评测服务同款语义）。
    """
    for _ in range(8):
        run_id = new_run_id()
        run_dir = Path(root) / run_id
        try:
            run_dir.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            continue
        return run_id, run_dir
    raise RuntimeError(f"run 目录创建重试 8 次仍撞名，请检查输出根: {root}")


def _atomic_write(path: Path, text: str) -> None:
    """整文件原子替换：同目录 tmp + `os.replace`（不留半截文件）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def write_meta(run_dir: Path, meta: dict) -> None:
    """写 meta.json（原子替换；起跑骨架与终态收尾共用同一入口）。"""
    _atomic_write(Path(run_dir) / META_NAME,
                  json.dumps(meta, ensure_ascii=False, indent=1))


def read_meta(run_dir: Path) -> dict | None:
    """读 meta.json：文件缺失 / 坏 JSON / 非 dict → None（不抛）。"""
    try:
        data = json.loads((Path(run_dir) / META_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def append_progress(run_dir: Path, record: dict) -> None:
    """追加一行进度（progress.jsonl；run 目录不存在则先建）。"""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    with open(run_dir / PROGRESS_NAME, "a", encoding="utf-8") as target:
        target.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_progress(run_dir: Path) -> list[dict]:
    """读 progress.jsonl：缺文件 → []；坏行/半写行跳过（不抛）。

    整文件读侧与 read_meta / read_results 同口径捕 (OSError, ValueError)：
    截断在多字节字符中间的半写尾行（中文 JSON 进程中断的常见形态）会让
    整文件 UTF-8 解码失败，按坏文件整体回 []（宁弃勿假）；合法解码后的
    行级坏 JSON 才走逐行跳过。
    """
    try:
        lines = (Path(run_dir) / PROGRESS_NAME).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        # UnicodeDecodeError ⊂ ValueError：多字节截断与缺文件同回 []
        return []
    rows: list[dict] = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def write_results(run_dir: Path, rows: list[dict]) -> None:
    """写 results.json（终态正典，tmp+rename 原子写）。"""
    _atomic_write(Path(run_dir) / RESULTS_NAME,
                  json.dumps(rows, ensure_ascii=False, indent=1))


def read_results(run_dir: Path) -> list[dict]:
    """读 results.json：缺文件 / 坏 JSON / 非 list → []（不抛）。"""
    try:
        data = json.loads((Path(run_dir) / RESULTS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _scan_run_dirs(root: Path) -> list[tuple[Path, dict]]:
    """扫 root 下各 run 目录 → `(run 目录, meta)` 对（目录名降序）。

    坏目录（meta 缺失/坏 JSON/非 dict）与非目录条目一律跳过；root 不
    存在 → []。排序按目录名降序——run_id 内嵌时间戳，名字序即时间序
    （同秒内的随机段无时间含义，接受）；消费方要按 started_at 精排的
    自行再排。
    """
    root = Path(root)
    try:
        entries = sorted((entry for entry in root.iterdir() if entry.is_dir()),
                         key=lambda entry: entry.name, reverse=True)
    except OSError:
        return []
    scanned: list[tuple[Path, dict]] = []
    for entry in entries:
        meta = read_meta(entry)
        if meta is not None:
            scanned.append((entry, meta))
    return scanned


def list_runs(root: Path) -> list[dict]:
    """扫 root 下各 run 目录的 meta.json → meta 列表（目录名降序）。

    坏目录（meta 缺失/坏 JSON/非 dict）与非目录条目一律跳过；root 不
    存在 → []。排序语义与容错见 `_scan_run_dirs`。
    """
    return [meta for _entry, meta in _scan_run_dirs(root)]


def list_runs_with_ids(root: Path) -> list[dict]:
    """同 `list_runs`，但 meta 缺 `run_id` 键时回填目录名（setdefault）。

    Task 7 消费侧裁定：列表消费方（编排层 runs 端点）以 run_id 定位
    详情与产物，历史/手写的 meta 可能缺该键——目录名即缺省身份
    （run 目录名 = run_id 是 create_run_dir 的创建约定）。
    """
    metas: list[dict] = []
    for entry, meta in _scan_run_dirs(root):
        meta.setdefault("run_id", entry.name)
        metas.append(meta)
    return metas


def resolve_run_file(run_dir: Path, name: str,
                     whitelist: tuple[str, ...]) -> Path:
    """run 内文件解析守卫：白名单 + 防穿越，违规抛 ValueError。

    - `name` 必须逐字命中 whitelist（白名单项可含子路径，如
      "audit/x.json"；tmp 残留、空名、`.` 等白名单外形态一律拒绝）；
    - 拼接后 resolve 必须仍落在 run_dir 内——`../` 穿越、绝对路径
      （拼接被整体替换）、符号链接变体全部拦下（与
      orchestration/eval._run_dir 的 404 守卫同语义，这里抛错由
      调用方决定转 404 还是 400）。
    """
    if name not in whitelist:
        raise ValueError(f"文件名不在白名单内: {name!r}")
    run_dir = Path(run_dir)
    candidate = (run_dir / name).resolve()
    try:
        candidate.relative_to(run_dir.resolve())
    except ValueError:
        raise ValueError(f"文件路径越出 run 目录: {name!r}") from None
    return candidate


def generation_audit_root(output_root: str | Path) -> Path:
    """无 run 目录时的审计兜底目录：`output_root/generation/audit`。

    mtg 审计 JSON 与 closed 置信度 MD 报告的落盘目录经调用方传参
    （run 内 = `run_dir/AUDIT_DIRNAME`——评测 open 的 per-run 重定向、
    Task 6 的生成 run 都传这个）；DB 任务执行路径（execute.py）在
    Task 6 前没有 run 目录，双方先落本兜底目录。
    """
    return Path(output_root) / "generation" / AUDIT_DIRNAME
