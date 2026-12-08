"""run 目录协议测试（数据层重构 Task 2）。

钉住 `services/runs/protocol.py` 的纯磁盘契约：
- run_id 形态 `run-YYYYMMDD-HHMMSS-xxxx`（时间戳 + 4 位小写十六进制）；
- meta / progress / results 的写读 round-trip；meta 原子替换（tmp +
  os.replace，不留 tmp 残留）；
- 读侧容错：坏 meta.json → read_meta 返回 None、list_runs 跳过该目录
  （设计文档 §执行策略：损坏/半成品 run 目录绝不让上层端点 500）；
- resolve_run_file 白名单 + 防穿越：`../`、绝对路径、白名单外一律
  ValueError。

纯 pathlib+json、零 DB——本文件不依赖任何 fixture（tmp_path 足矣）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tagplatform.services.runs.protocol import (
    append_progress,
    create_run_dir,
    generation_audit_root,
    list_runs,
    new_run_id,
    read_meta,
    read_progress,
    read_results,
    resolve_run_file,
    write_meta,
    write_results,
)

_RUN_ID_RE = re.compile(r"^run-\d{8}-\d{6}-[0-9a-z]{4}$")


# ---------------------------------------------------------------- run_id

def test_new_run_id_shape_and_uniqueness():
    """run_id 形态钉死：时间戳人读 + 4 位小写随机段；同批抽样近乎不撞名。

    随机段 2 字节是「防同秒撞名」的 best-effort（撞名由 create_run_dir
    的换 token 重试兜底），这里只断言抽样层面的低碰撞率，不做绝对唯一。
    """
    ids = [new_run_id() for _ in range(64)]
    for run_id in ids:
        assert _RUN_ID_RE.match(run_id), run_id
    assert len(set(ids)) >= 60  # 64 次抽样的碰撞期望 < 0.1，留足余量


def test_create_run_dir_returns_id_and_dir(tmp_path):
    """create_run_dir：目录建好、路径 = root/run_id、名字过白名单正则。"""
    root = tmp_path / "outputs"
    run_id, run_dir = create_run_dir(root)
    assert _RUN_ID_RE.match(run_id)
    assert run_dir == root / run_id
    assert run_dir.is_dir()
    # root 不存在时连父目录一起建
    again_id, again_dir = create_run_dir(tmp_path / "outputs" / "sub")
    assert again_dir.is_dir() and again_id != run_id


# ---------------------------------------------------------------- meta

def test_meta_round_trip_and_atomic_replace(tmp_path):
    """write_meta → read_meta 往返；重复写为原子替换且不留 tmp 残留。"""
    _, run_dir = create_run_dir(tmp_path)
    meta = {"run_id": "x", "status": "running", "total": 3}
    write_meta(run_dir, meta)
    assert read_meta(run_dir) == meta
    meta2 = {**meta, "status": "succeeded", "done": 3}
    write_meta(run_dir, meta2)
    assert read_meta(run_dir) == meta2
    # 原子写收尾干净：tmp 文件已被 os.replace 吃掉，不残留
    assert list(run_dir.glob("*.tmp")) == []


def test_read_meta_missing_and_bad_json(tmp_path):
    """坏目录容错：meta 缺失 → None；坏 JSON / 非 dict → None（不抛）。"""
    _, run_dir = create_run_dir(tmp_path)
    assert read_meta(run_dir) is None  # 尚未写 meta
    (run_dir / "meta.json").write_text("{not-json", encoding="utf-8")
    assert read_meta(run_dir) is None
    (run_dir / "meta.json").write_text(json.dumps([1, 2]), encoding="utf-8")
    assert read_meta(run_dir) is None  # 合法 JSON 但非 dict 同样不可用


# ---------------------------------------------------------------- progress

def test_progress_round_trip(tmp_path):
    """append_progress 增量追加 → read_progress 按序读回；缺文件 → []。"""
    _, run_dir = create_run_dir(tmp_path)
    assert read_progress(run_dir) == []
    append_progress(run_dir, {"tt": "tt1", "ok": True})
    append_progress(run_dir, {"tt": "tt2", "ok": False, "error": "x"})
    assert read_progress(run_dir) == [
        {"tt": "tt1", "ok": True},
        {"tt": "tt2", "ok": False, "error": "x"},
    ]


def test_read_progress_skips_bad_lines(tmp_path):
    """半写行（进程中断残留）跳过不崩：只回可解析的行。"""
    _, run_dir = create_run_dir(tmp_path)
    append_progress(run_dir, {"tt": "tt1", "ok": True})
    with open(run_dir / "progress.jsonl", "a", encoding="utf-8") as f:
        f.write('{"tt": "tt2", "ok": tr')  # 写一半的截断行
    assert read_progress(run_dir) == [{"tt": "tt1", "ok": True}]


def test_read_progress_truncated_mid_multibyte_no_raise(tmp_path):
    """截断在多字节字符中间的半写尾行（中文 JSON 进程中断的最常见形态）：
    read_text 抛 UnicodeDecodeError（ValueError 子类），读侧必须吸收不外抛。

    整文件 UTF-8 解码失败按坏文件口径整体回 []（与 read_meta /
    read_results 捕 (OSError, ValueError) 对称——宁弃勿假）；行级坏 JSON
    （合法 UTF-8）才走逐行跳过（上一用例）。
    """
    _, run_dir = create_run_dir(tmp_path)
    append_progress(run_dir, {"tt": "tt1", "ok": True})
    append_progress(run_dir, {"tt": "tt2", "error": "网络超时"})
    path = run_dir / "progress.jsonl"
    raw = path.read_bytes()
    # 截在「网」（3 字节 UTF-8）的第 1 字节之后：文件尾成非法 UTF-8
    cut = raw.index("网络超时".encode("utf-8")) + 1
    path.write_bytes(raw[:cut])
    assert read_progress(run_dir) == []


# ---------------------------------------------------------------- results

def test_results_round_trip(tmp_path):
    """write_results 原子写 → read_results 往返；缺文件 → []。"""
    _, run_dir = create_run_dir(tmp_path)
    assert read_results(run_dir) == []
    rows = [{"asset_id": "tt1", "tag": "悬疑"}, {"asset_id": "tt2", "tag": "爱情"}]
    write_results(run_dir, rows)
    assert read_results(run_dir) == rows
    assert list(run_dir.glob("*.tmp")) == []


# ---------------------------------------------------------------- list_runs

def test_list_runs_scans_meta_and_skips_bad_dirs(tmp_path):
    """list_runs：好目录出 meta、坏目录（坏 meta/无 meta）与非目录跳过；
    root 不存在 → []。"""
    root = tmp_path / "outputs"
    _, good1 = create_run_dir(root)
    write_meta(good1, {"run_id": good1.name, "status": "succeeded"})
    _, good2 = create_run_dir(root)
    write_meta(good2, {"run_id": good2.name, "status": "running"})

    _, bad_json = create_run_dir(root)  # 坏 meta.json：跳过
    (bad_json / "meta.json").write_text("{oops", encoding="utf-8")
    create_run_dir(root)  # 无 meta.json：跳过
    (root / "stray.txt").write_text("not a run", encoding="utf-8")  # 非目录：跳过

    runs = list_runs(root)
    assert sorted(r["run_id"] for r in runs) == sorted([good1.name, good2.name])
    assert list_runs(tmp_path / "no-such-root") == []


def test_list_runs_with_ids_fills_missing_run_id_from_dirname(tmp_path):
    """list_runs_with_ids（Task 7 消费侧）：meta 缺 run_id 回填目录名
    （setdefault——已有值不覆盖）；坏目录同 list_runs 跳过。"""
    from tagplatform.services.runs.protocol import list_runs_with_ids

    root = tmp_path / "outputs"
    _, good1 = create_run_dir(root)
    write_meta(good1, {"status": "succeeded"})  # 缺 run_id：回填目录名
    _, good2 = create_run_dir(root)
    write_meta(good2, {"run_id": "custom-id", "status": "running"})  # 已有：不覆盖
    create_run_dir(root)  # 无 meta：跳过

    runs = list_runs_with_ids(root)
    by_status = {r["status"]: r for r in runs}
    assert by_status["succeeded"]["run_id"] == good1.name
    assert by_status["running"]["run_id"] == "custom-id"
    assert len(runs) == 2
    # list_runs 本体不回填（原契约不变：缺 run_id 的 meta 原样返回）
    plain = [r for r in list_runs(root) if r["status"] == "succeeded"]
    assert "run_id" not in plain[0]


# ---------------------------------------------------------------- resolve_run_file

_WHITELIST = ("meta.json", "results.json", "progress.jsonl")


def test_resolve_run_file_whitelist_ok(tmp_path):
    """白名单内名字 → run 目录内的绝对路径（存在与否不管，纯解析）。"""
    _, run_dir = create_run_dir(tmp_path)
    path = resolve_run_file(run_dir, "meta.json", _WHITELIST)
    assert path == (run_dir / "meta.json").resolve()


@pytest.mark.parametrize("bad", [
    "../x",                      # 显式穿越
    "../../etc/passwd",          # 多级穿越
    "/etc/passwd",               # 绝对路径（拼接时整体替换）
    "meta.json/../../x",         # 白名单名打头再穿越
    "meta.json.tmp",             # 白名单外（tmp 残留不外泄）
    ".",                         # run 目录本身
    "",                          # 空名
])
def test_resolve_run_file_rejects_traversal_and_off_whitelist(tmp_path, bad):
    """穿越 / 白名单外 / 边角形态一律 ValueError（调用方转 404）。"""
    _, run_dir = create_run_dir(tmp_path)
    with pytest.raises(ValueError):
        resolve_run_file(run_dir, bad, _WHITELIST)


# ---------------------------------------------------------------- 审计兜底目录

def test_generation_audit_root_layout():
    """无 run 目录时的审计兜底：output_root/generation/audit。"""
    assert generation_audit_root("data/outputs") == \
        Path("data/outputs/generation/audit")
    assert generation_audit_root(Path("/srv/outputs")) == \
        Path("/srv/outputs/generation/audit")
