"""websearch_eval 单测：WebSearchEvalService 干跑运行器的口径钉死。

夹具镜像 tests/test_open_eval.py（迷你 MovieTags 数据集 + 文件 DB + 迷你
评测标签库），runner 契约测试不跑真管线：monkeypatch
`websearch_service.WebSearchProducer` 名字把 producer 换成
FakeWebSearchProducer 工厂（canned ProducedTag），管线行为已有
test_generation_websearch.py 覆盖。本测试无评审替身——联网搜索评测没有
评审步骤（produce 统计型）。

钉死口径：

1. 跑完写盘六件：meta.json / progress.jsonl / raw_results.json /
   report.json / report.md / metrics.csv（+ 运行中 live.json）；
2. FakeWebSearchProducer 收到正确 run_id 形态（produce 协议无 session
   形参——Task 4，池饿死纪律由结构保证）；
3. produce 熔断：完成序连续 ABORT_CONSECUTIVE 片失败 → aborted；
4. 跨服务合计 cap（eval-concurrent 2026-12，closed/open/websearch 全
   形态）：对端 probe 活跃计数计入 eval_max_active_runs——互斥语义退役
   为合计（cap=1 即互斥）；多活跃 run 并行起跑、终态清集合不虚占位；
5. 起跑校验序（数据集 → 选片 → 并发 → 库就绪 → busy/上限）；
6. delete 路径守卫（`.`/嵌套段/越界按不存在，绝不 rmtree 输出根）；
7. cancel 契约：在途片跑完、结果保留、status=cancelled；
8. history 摘要键（awards / sources / new_ratio /
   confidence_with_hits / avg_per_movie + gt_precision / gt_recall /
   gt_f1）由 websearch_report._read_websearch_summary 读 report.json；
   报告组装的专断言在 test_websearch_report.py；
9. producer 注入：run 级 settings 副本构造（服务模块的
   WebSearchProducer 名字被 monkeypatch，起跑内构造）。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from conftest import MOCK_EMBEDDER, MOCK_LLM
from tagplatform.services.eval import websearch_service
from tagplatform.services.eval.service import ClosedEvalService
from tagplatform.services.eval.websearch_report import (
    assemble_websearch_report,
    upgrade_websearch_report,
)
from tagplatform.services.eval.websearch_service import (
    ABORT_CONSECUTIVE,
    DEFAULT_CONCURRENCY,
    RETRY_PER_MOVIE,
    EvalValidationError,
    RunActiveError,
    RunBusyError,
    WebSearchEvalService,
)
from tagplatform.services.generation.base import Evidence, ProducedTag
from tagplatform.settings import Settings
from tests.eval_fixture import (
    _DISJOINT_TAGS,
    _EVAL_TAGS,
    _GateLLM,
    _eval_library,
    _write_dataset,
)
from tests.library_fixture import (
    bind_engine,
    library_root,
    unbind_engine,
    write_library,
)


# ---------------------------------------------------------------- 夹具

@pytest.fixture
def root(tmp_path):
    """临时数据集根（str）：每测试独立一套迷你 MovieTags（2 片可用）。"""
    _write_dataset(tmp_path)
    return str(tmp_path)


@pytest.fixture
def root6(tmp_path):
    """6 片数据集根（熔断用例：完成序连败后须有从未启动的余量片）。"""
    _write_dataset(tmp_path / "ds6", six=True)
    return str(tmp_path / "ds6")


@pytest.fixture
def engine(tmp_path):
    """评测服务用文件 DB（跨线程可见；:memory: 工作线程看不到主线程数据）。"""
    from tagplatform.capabilities.storage import create_engine_for
    from tagplatform.capabilities.storage.models import Base

    eng = create_engine_for(str(tmp_path / "websearch-eval.db"))
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


# 评测迷你标签库：gt 标签 t1/t2/t7/t9 全部入库（交集非空），挂 content
# 级目录（closed 款已收编 tests.eval_fixture；本地这份仅 description
# 文案不同，为联网搜索评测变体）
_EVAL_DIRS = [
    {"dir_id": "dir_eval", "parent_id": None, "level": 1, "dir_name": "评测标签",
     "dir_type": "dir_static", "applicable_scope": "content",
     "description": "联网搜索评测单测用迷你目录", "aliases": []},
]


# ---------------------------------------------------------------- 替身

def _web_evidence(index: int) -> Evidence:
    """canned 检索证据行（带来源链接，url=None 档用 index=2）。"""
    url = None if index == 2 else f"https://example.test/source-{index}"
    return Evidence(scene_id=f"web:{index}", start_ms=0, end_ms=0,
                    description=f"《A Movie》— 第{index}条检索摘要",
                    url=url)


def _hit(tag_id: str, name: str = "命中标签", reason: str | None = None,
         *, confidence: float = 1.0) -> ProducedTag:
    """库内命中行（origin=catalog，tag_id 非空）——素材来源的 canned 形。"""
    return ProducedTag(
        origin="catalog", tag_id=tag_id, tag_name=name, candidate_type=None,
        candidate_description=None, relevance_score=0.9, confidence=confidence,
        evidence=[_web_evidence(1), _web_evidence(2)], level="film",
        generation_reason=reason)


def _award(name: str, desc: str = "测试奖项通用释义", *,
           reason: str | None = None) -> ProducedTag:
    """奖项新词行（origin=generated，tag_id=None）。"""
    return ProducedTag(
        origin="generated", tag_id=None, tag_name=name,
        candidate_type="val_fixed", candidate_description=desc,
        relevance_score=0.7, confidence=1.0,
        evidence=[_web_evidence(1), _web_evidence(2)], level="film",
        dir_id="dir_eval", generation_reason=reason)


class FakeWebSearchProducer:
    """WebSearchProducer 替身：canned 产出 + 调用记录（无审计契约）。

    - 记录每次 produce 的 (task_id, asset_id, run_id)——
      websearch 运行器无 audit 目录契约，无需镜像审计落盘；
    - `gate` 非空时 produce 阻塞其上（busy/取消用例的时间窗）；
    - `fail_all` / `fail_tts` 注入 produce 失败（熔断用例，每次尝试都抛）。

    canned 行分 origin：generated → 奖项新词（tag_id=None），catalog →
    素材来源命中。confidence 字段为片级两档（canned 全 1.0——检索到
    资料；无资料档用 confidence=0.0 的行构造）。
    """

    mode = "websearch"
    builds_prompt = True
    prompt_version = "websearch-fake-v1"

    # 缺省 canned：tt0000001 = 两来源命中（t1 库内 + tX 库外）+ 一奖项
    # 新词；tt0000002 = 一来源 + 一奖项；兜底（6 片数据集）各一来源 +
    # 一奖项——熔断用例够用
    DEFAULT_CANNED = {
        "tt0000001": [_hit("t1", "悬疑", reason="网络资料提到获奖记录"),
                      _hit("tX", "交集外词"),
                      _award("金棕榈奖", reason="检索到的获奖条目")],
        "tt0000002": [_hit("t9", "爱情"),
                      _award("奥斯卡最佳影片", reason="检索到条目")],
        "*": [_hit("t1"), _award("兜底奖项")],
    }

    def __init__(self, canned: dict | None = None, *,
                 gate: threading.Event | None = None,
                 fail_all: bool = False,
                 fail_tts: set[str] | None = None) -> None:
        self.canned = canned if canned is not None else self.DEFAULT_CANNED
        self.calls: list[dict] = []
        self._gate = gate
        self._fail_all = fail_all
        self._fail_tts = set(fail_tts or ())

    def produce(self, spec, llm, embedder, trace=None) -> list:
        self.calls.append({"task_id": spec.task_id, "asset_id": spec.asset_id,
                           "run_id": spec.run_id})
        if self._gate is not None:
            self._gate.wait(10)
        if self._fail_all or spec.asset_id in self._fail_tts:
            raise RuntimeError(f"注入失败：{spec.asset_id}")
        return list(self.canned.get(spec.asset_id,
                                    self.canned.get("*", [])))


# ---------------------------------------------------------------- 服务夹具

@pytest.fixture
def websearch_setup(tmp_path, root, engine, monkeypatch):
    """联网搜索评测服务工厂：文件 DB + 迷你评测标签库 + 临时输出根 +
    fake producer 注入。

    monkeypatch `websearch_service.WebSearchProducer` 名字：服务模块
    start 内 `WebSearchProducer(settings=run_settings)` 构造被替换为返回
    fake 的工厂（替身构造器收 keyword-only settings 兼容该调用形态）。
    teardown 统一等 worker 收尾再解绑库引擎——不让 daemon 线程碰已
    dispose 的引擎。
    """
    bind_engine(engine)
    write_library(library_root(), dirs=_EVAL_DIRS, tags=_EVAL_TAGS)
    made: list[tuple[WebSearchEvalService, FakeWebSearchProducer]] = []

    def _make(llm=MOCK_LLM, producer: FakeWebSearchProducer | None = None,
              dataset_root: str | None = None,
              settings_kwargs: dict | None = None,
              dataset_root_owner=None
              ) -> tuple[WebSearchEvalService, FakeWebSearchProducer]:
        fake = producer if producer is not None else FakeWebSearchProducer()

        def _fake_producer_ctor(*, search_transport=None, settings=None):
            return fake

        monkeypatch.setattr(websearch_service, "WebSearchProducer",
                            _fake_producer_ctor)
        settings = Settings(
            dataset_root=dataset_root or root,
            output_root=str(tmp_path / "outputs"),
            **(settings_kwargs or {}))
        svc = WebSearchEvalService(llm, MOCK_EMBEDDER, settings,
                                   dataset_root_owner=dataset_root_owner)
        made.append((svc, fake))
        return svc, fake

    yield _make
    for svc, _fake in made:
        _drain_active(svc)
    unbind_engine(engine)


def _closed_service(root: str, output_root: str,
                    llm=MOCK_LLM) -> ClosedEvalService:
    """闭环服务（互斥/owner 用例）：同根、临时输出根、可注入慢速 LLM。"""
    return ClosedEvalService(llm, MOCK_EMBEDDER,
                             Settings(dataset_root=root,
                                      output_root=output_root))


# ---------------------------------------------------------------- 断言助手

def _run_dir(service, run_id) -> Path:
    return Path(service.settings.websearch_eval_output_root) / run_id


def _raw_rows(service, run_id) -> list[dict]:
    return json.loads((_run_dir(service, run_id) / "raw_results.json")
                      .read_text(encoding="utf-8"))


def _read_meta(service, run_id) -> dict:
    return json.loads((_run_dir(service, run_id) / "meta.json")
                      .read_text(encoding="utf-8"))


def _progress_entries(service, run_id) -> list[dict]:
    lines = (_run_dir(service, run_id) / "progress.jsonl") \
        .read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def _await_terminal(service, run_id, timeout=15.0):
    """轮询 get() 至终态（取消后 worker 还要收尾在途片，需给它时间）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = service.get(run_id)
        if state is not None and state.status != "running":
            return state
        time.sleep(0.01)
    pytest.fail(f"run {run_id} 未在 {timeout}s 内到达终态")


def _drain_active(service, timeout=15.0):
    """teardown 用：等活跃 run 完全收尾（worker 退出、活跃集合清空）。"""
    deadline = time.monotonic() + timeout
    while service.active_run_ids() and time.monotonic() < deadline:
        time.sleep(0.01)


# ---------------------------------------------------------------- 起跑校验

def test_start_validation_order(websearch_setup):
    """校验序：数据集存在 → 选片非空 → concurrency（失败不占 busy 位）。"""
    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError, match="数据集不存在"):
        svc.start("nope", {"mode": "all"}, library=_eval_library())
    with pytest.raises(EvalValidationError, match="选片"):
        svc.start("emotion", {"mode": "custom", "ids": []},
                  library=_eval_library())
    with pytest.raises(EvalValidationError, match="concurrency"):
        svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                  concurrency=0)
    assert svc.active_run_ids() == ()


# ---------------------------------------------------------------- 三路径输入（数据层重构 Task 10）


def test_start_requires_explicit_library(websearch_setup):
    """评测链零 DB：起跑库必须显式传入，缺省不再回落 DB（零 DB 红线）。"""
    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError, match="标签库未就绪"):
        svc.start("emotion", {"mode": "all"})
    assert svc.active_run_ids() == ()


def test_start_uses_passed_library_not_db(websearch_setup):
    """库快照来自显式传入（xlsx 桥接），与 DB 当前库无关：DB 换零交集库
    起跑照常——meta 的 library 口径是传入库（xlsx 四标签）。"""
    write_library(library_root(), dirs=_EVAL_DIRS, tags=_DISJOINT_TAGS)
    svc, _ = websearch_setup()
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["library"]["n_tags"] == 4  # 传入库口径（xlsx 四标签）


def test_start_explicit_gt_path(websearch_setup, tmp_path):
    """显式 gt 文件路径：影片清单按该文件算（root 之外的 gt 照跑）。"""
    svc, _ = websearch_setup()
    gt = tmp_path / "websearch-gt.csv"
    gt.write_text("movieId,tagId,relevance\ntt0000001,t1,0.9\n",
                  encoding="utf-8")
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       gt_path=str(gt), wait=True)
    state = svc.get(run_id)
    assert state.status == "succeeded" and state.total == 1


def test_start_explicit_gt_path_missing_file(websearch_setup, tmp_path):
    """显式 gt 路径文件不存在 → EvalValidationError（带路径）。"""
    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError, match="gt 数据不存在"):
        svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                  gt_path=str(tmp_path / "nope.csv"))
    assert svc.active_run_ids() == ()


def test_start_dataset_root_request_field(websearch_setup, root, root6):
    """dataset_root 起跑参数（第三覆盖入口）：请求根优先于服务生效根。"""
    svc, _ = websearch_setup()
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       dataset_root=root6, wait=True)
    state = svc.get(run_id)
    # root 只有 2 部 usable；root6 有 6 部——总数证明用的是请求根
    assert state.status == "succeeded" and state.total == 6


def test_start_meta_records_guard_package(websearch_setup, root, tmp_path):
    """起跑守卫包补记（eval-retry 2026-12）：库指纹/dataset_root 留痕
    ——retry 入场守卫的基线（spec §4.1）。"""
    import hashlib

    from tests.eval_fixture import _eval_xlsx_bytes

    payload = _eval_xlsx_bytes()
    xlsx = tmp_path / "guard-library.xlsx"
    xlsx.write_bytes(payload)
    md5 = hashlib.md5(payload).hexdigest()
    svc, _ = websearch_setup()
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       dataset_root=root,
                       library_xlsx_path=str(xlsx), library_xlsx_md5=md5,
                       wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["library"]["xlsx_path"] == str(xlsx)
    assert meta["library"]["xlsx_md5"] == md5
    assert meta["dataset_root"] == root

    # 缺省形态：不传 xlsx 时键不出现（保持旧形态，非 None 占位）
    run_id2 = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                        dataset_root=root, wait=True)
    meta2 = _read_meta(svc, run_id2)
    assert "xlsx_path" not in meta2["library"]
    assert "xlsx_md5" not in meta2["library"]


def test_start_rejects_when_library_unready(websearch_setup, monkeypatch):
    """库未就绪（load_assembly_context 返回 library=None）→ EvalValidationError。"""
    svc, _ = websearch_setup()

    class _EmptyCtx:
        library = None
        producer = None
        prompt_text = ""
        policy = None

    monkeypatch.setattr(websearch_service, "load_assembly_context",
                        lambda *a, **k: _EmptyCtx())
    with pytest.raises(EvalValidationError, match="标签库未就绪"):
        svc.start("emotion", {"mode": "all"}, library=_eval_library())
    assert svc.active_run_ids() == ()


# ---------------------------------------------------------------- 干跑主流程

def test_run_completes_writes_all_artifacts(websearch_setup):
    """跑完写盘六件：meta / progress / raw / report.json / report.md /
    metrics.csv（+ 运行中 live.json）；产出二分与置信度两档钉死。"""
    svc, fake = websearch_setup()
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    assert svc.get(run_id).status == "succeeded"
    d = _run_dir(svc, run_id)
    assert (d / "meta.json").exists()
    assert (d / "progress.jsonl").exists()
    assert (d / "raw_results.json").exists()
    assert (d / "report.json").exists()
    assert (d / "report.md").exists()
    assert (d / "metrics.csv").exists()
    assert (d / "live.json").exists()

    report = json.loads((d / "report.json").read_text(encoding="utf-8"))
    assert report["sample_accounting"] == {"total": 2, "ok": 2, "failed": 0}
    # 汇总：tt0000001（2 来源 + 1 奖项）+ tt0000002（1 来源 + 1 奖项）
    # = awards 2 / sources 3 / produced_total 5
    assert report["summary"]["awards"] == 2
    assert report["summary"]["sources"] == 3
    assert report["summary"]["produced_total"] == 5
    assert report["summary"]["new_ratio"] == pytest.approx(2 / 5)
    # canned 全部 confidence=1.0（检索到资料）→ 有检索资料片占比 1.0
    assert report["summary"]["confidence_with_hits"] == pytest.approx(1.0)
    assert report["summary"]["avg_per_movie"] == pytest.approx(2.5)
    # 全量成功 → 无部分运行 banner
    assert report["banner"] == []
    assert report["calibre"]["prompt_version"] == "websearch-fake-v1"
    assert report["calibre"]["search_provider"] == "bocha"  # GenerationPolicy 默认

    rows = _raw_rows(svc, run_id)
    assert len(rows) == 2 and all(r["ok"] for r in rows)
    row1 = next(r for r in rows if r["tt"] == "tt0000001")
    # raw 行契约（websearch：无 review/audit 键）
    assert set(row1) == {"tt", "title", "ok", "error", "awards",
                         "sources", "evidence", "confidence", "elapsed_ms"}
    assert row1["title"] == "A Movie" and row1["error"] is None
    assert row1["confidence"] == 1.0
    assert len(row1["awards"]) == 1 and len(row1["sources"]) == 2
    # 证据链：全片标签共享同一 Evidence 列表 → 去重后 2 行（url 档 + None 档）
    assert row1["evidence"] == [
        {"description": "《A Movie》— 第1条检索摘要",
         "url": "https://example.test/source-1"},
        {"description": "《A Movie》— 第2条检索摘要", "url": None},
    ]
    a1 = row1["awards"][0]
    assert set(a1) == {"name", "desc", "reason"}
    assert a1["name"] == "金棕榈奖"
    assert a1["reason"] == "检索到的获奖条目"
    s1 = next(s for s in row1["sources"] if s["tag_id"] == "t1")
    assert set(s1) == {"tag_id", "tag_name", "reason"}
    assert s1["tag_name"] == "悬疑"
    assert s1["reason"] == "网络资料提到获奖记录"

    # 增量进度：每片一行，键含 confidence 与 evidence
    entries = _progress_entries(svc, run_id)
    assert len(entries) == 2
    assert all({"tt", "ok", "awards", "sources", "evidence", "confidence",
                "elapsed_ms"} <= set(e) for e in entries)
    assert all(e["ok"] for e in entries)
    assert entries[0]["evidence"][0]["url"] == "https://example.test/source-1"

    # report.json movies 行携带证据 + report.md 渲染证据与链接
    mrow1 = next(m for m in report["movies"] if m["tt"] == "tt0000001")
    assert mrow1["evidence"] == row1["evidence"]
    md = (d / "report.md").read_text(encoding="utf-8")
    assert "https://example.test/source-1" in md
    assert "第1条检索摘要" in md

    # meta 口径快照
    meta = _read_meta(svc, run_id)
    assert meta["dataset"]["id"] == "emotion"
    assert meta["prompt"] == {"mode": "websearch", "version": "websearch-fake-v1"}
    assert meta["llm_model"] == "mock-1" and meta["embedding_model"] == "mock"
    # 在途 LLM 预算留痕（eval-concurrent 2026-12，spec §4.1）：起跑快照
    assert meta["llm_max_inflight"] == svc.settings.llm_max_inflight
    assert meta["movies"] == {"mode": "all", "ids": ["tt0000001", "tt0000002"]}
    assert meta["concurrency"] == DEFAULT_CONCURRENCY
    assert (meta["status"], meta["done"], meta["total"],
            meta["failed"]) == ("succeeded", 2, 2, 0)
    assert meta["policy"]["search_provider"] == "bocha"

    # producer 收到正确的 task/run_id 形态（无 session 形参——Task 4）
    assert {c["asset_id"] for c in fake.calls} == {"tt0000001", "tt0000002"}
    call = next(c for c in fake.calls if c["asset_id"] == "tt0000001")
    assert call["task_id"] == "tt0000001"
    assert call["run_id"] == f"{run_id}:tt0000001"


def test_zero_produced_confidence_is_zero(websearch_setup):
    """零产出成功片 confidence=0.0（检索到资料但抽取为空无从判定，与
    producer 无资料档同口径归 0）；无资料档（confidence=0.0 行）→
    confidence_with_hits=0。"""
    no_hits = {"tt0000001": [_hit("t1", confidence=0.0)],
               "tt0000002": []}
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(canned=no_hits))
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    assert svc.get(run_id).status == "succeeded"
    rows = _raw_rows(svc, run_id)
    row1 = next(r for r in rows if r["tt"] == "tt0000001")
    assert row1["confidence"] == 0.0
    row2 = next(r for r in rows if r["tt"] == "tt0000002")
    assert row2["confidence"] == 0.0  # 零产出 → 0.0 档
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["summary"]["confidence_with_hits"] == pytest.approx(0.0)
    assert report["summary"]["avg_per_movie"] == pytest.approx(0.5)


# ---------------------------------------------------------------- 熔断

def test_produce_fuse_aborts(websearch_setup, root6):
    """produce 熔断：完成序连续 5 片失败 → aborted，余量片从未进池（并发 1）。"""
    svc, fake = websearch_setup(
        producer=FakeWebSearchProducer(fail_all=True), dataset_root=root6)
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                        concurrency=1, wait=True)
    state = svc.get(run_id)
    assert state.status == "aborted"
    assert state.done == ABORT_CONSECUTIVE
    assert state.failed == ABORT_CONSECUTIVE
    assert len(_raw_rows(svc, run_id)) == ABORT_CONSECUTIVE
    # 每失败片 1 + RETRY_PER_MOVIE 次尝试
    attempts: dict[str, int] = {}
    for call in fake.calls:
        attempts[call["asset_id"]] = attempts.get(call["asset_id"], 0) + 1
    assert set(attempts.values()) == {1 + RETRY_PER_MOVIE}
    meta = _read_meta(svc, run_id)
    assert meta["status"] == "aborted" and meta["done"] < meta["total"]
    # 失败片报告口径：awards/sources 清空、confidence=None（未知）
    rows = _raw_rows(svc, run_id)
    assert all(r["awards"] == [] and r["sources"] == [] and
               r["confidence"] is None for r in rows)
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["sample_accounting"]["failed"] == ABORT_CONSECUTIVE
    # aborted → 部分运行 banner
    assert any("部分" in line for line in report["banner"])


def test_partial_movie_failure_does_not_abort(websearch_setup):
    """单片失败不熔断（连续 <5）：run 照常 succeeded，该片 confidence=None。"""
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    state = svc.get(run_id)
    assert state.status == "succeeded"
    assert (state.done, state.total, state.failed) == (2, 2, 1)
    rows = _raw_rows(svc, run_id)
    row2 = next(r for r in rows if r["tt"] == "tt0000002")
    assert row2["ok"] is False and row2["confidence"] is None
    assert row2["awards"] == [] and row2["sources"] == []
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    # 2 片 1 失败 = 50% > 10% → 小样本警示
    assert any("小样本" in line for line in report["banner"])


# ---------------------------------------------------------------- 跨服务合计（cap 准入）

def test_cross_service_closed_counts_toward_websearch_cap(websearch_setup,
                                                          root, tmp_path):
    """跨服务合计（eval-concurrent 2026-12）：closed 活跃计入 websearch 的
    cap——websearch 消费对端 tuple 探针（active_run_ids_lockless）；
    互斥语义退役为全形态合计，cap=1 即互斥。互挂探针 = Task 6 app 装配
    同款（无锁读，防锁序死锁；probe 契约 tuple 终接）。"""
    closed_llm = _GateLLM()
    closed_svc = _closed_service(root, str(tmp_path / "closed-out"),
                                 llm=closed_llm)
    svc, _ = websearch_setup()
    svc.busy_probe = closed_svc.active_run_ids_lockless
    svc.settings.eval_max_active_runs = 1

    closed_llm.gate.clear()
    closed_run = closed_svc.start("emotion", {"mode": "all"},
                                  library=_eval_library())
    try:
        with pytest.raises(RunBusyError, match="已达上限"):
            svc.start("emotion", {"mode": "all"}, library=_eval_library())
        assert svc.active_run_ids() == ()  # 校验失败不占活跃集合
    finally:
        closed_llm.gate.set()
    _await_terminal(closed_svc, closed_run)
    _drain_active(closed_svc)


def test_cross_service_websearch_counts_toward_closed_cap(websearch_setup,
                                                          root, tmp_path):
    """跨服务合计（eval-concurrent 2026-12）方向二：websearch 活跃计入
    closed 的 cap——closed 消费本服务 tuple 探针（active_run_ids_lockless）
    ——两个方向同型 tuple 探针互补成对（Task 6 契约终接后无归一分叉）。"""
    from tagplatform.services.eval.service import (
        RunBusyError as ClosedRunBusyError,
    )

    closed_svc = _closed_service(root, str(tmp_path / "closed-out"))
    gate = threading.Event()
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(gate=gate))
    closed_svc.busy_probe = svc.active_run_ids_lockless
    closed_svc.settings.eval_max_active_runs = 1
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library())
    try:
        assert svc.active_run_ids() == (run_id,)
        with pytest.raises(ClosedRunBusyError, match="已达上限"):
            closed_svc.start("emotion", {"mode": "all"},
                             library=_eval_library())
    finally:
        gate.set()
    _await_terminal(svc, run_id)
    _drain_active(svc)


def test_cap_rejects_above_limit(websearch_setup):
    """cap 准入（eval-concurrent 2026-12）：eval_max_active_runs=1 时第二个
    start 抛 RunBusyError（文案含「已达上限」与活跃 run_id）——单活跃限制
    由 cap 接管，校验段最后一位与 409 映射不动。"""
    gate = threading.Event()
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(gate=gate))
    svc.settings.eval_max_active_runs = 1
    r1 = svc.start("emotion", {"mode": "all"}, library=_eval_library())
    try:
        with pytest.raises(RunBusyError) as exc:
            svc.start("emotion", {"mode": "all"}, library=_eval_library())
        assert "已达上限" in str(exc.value)
        assert r1 in str(exc.value)  # detail 带活跃 run_id（409 文案契约）
    finally:
        gate.set()
        _await_terminal(svc, r1)
        _drain_active(svc)
    assert svc.active_run_ids() == ()  # 终态清场：不虚占 cap 位


def test_parallel_runs_both_complete(websearch_setup):
    """多活跃 run（D1=B）：cap 内两个 run 并行起跑，各自终态互不干扰，
    产物目录按 run_id 隔离互不覆盖——隔离本就 run_id 键控，放开的是准入。"""
    gate = threading.Event()
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(gate=gate))
    gate.clear()  # hold 住 produce：两 run 确定性地同时在活跃集合内
    r1 = svc.start("emotion", {"mode": "all"}, library=_eval_library())
    r2 = svc.start("emotion", {"mode": "all"}, library=_eval_library())
    assert svc.active_run_ids() == (r1, r2)  # 集合顺序=起跑序
    gate.set()
    s1 = _await_terminal(svc, r1)
    s2 = _await_terminal(svc, r2)
    assert s1.status == "succeeded" and s2.status == "succeeded"
    _drain_active(svc)  # 终态先进注册表后落盘——等写盘收尾再读产物
    # 双 run 产物目录互不覆盖
    assert (_run_dir(svc, r1) / "raw_results.json").exists()
    assert (_run_dir(svc, r2) / "raw_results.json").exists()


def test_terminal_clears_active_set_and_restarts(websearch_setup):
    """终态后集合必须清空，否则 cap 永久虚占一位、start 从此 409。

    produce 全失败片走 succeeded-with-failures 终态（2 片 < 熔断阈值 5），
    与 aborted 走同一 worker finally 清理路径。"""
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(fail_all=True))
    r1 = svc.start("emotion", {"mode": "all"}, library=_eval_library())
    _await_terminal(svc, r1)
    _drain_active(svc)
    assert svc.active_run_ids() == ()
    r2 = svc.start("emotion", {"mode": "all"}, library=_eval_library())
    assert svc.active_run_ids() == (r2,)
    assert svc.cancel(r2) is True
    _await_terminal(svc, r2)
    _drain_active(svc)


def test_peer_counts_toward_cap(websearch_setup):
    """全形态合计：对端 probe 的活跃计数参与 cap（互斥语义退役为合计）；
    probe 契约 = tuple（Task 6 终接），None 仅出现在零装配默认态。"""
    gate = threading.Event()
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(gate=gate))
    svc.settings.eval_max_active_runs = 2
    svc.busy_probe = lambda: ("run-peer-x",)
    r1 = svc.start("emotion", {"mode": "all"}, library=_eval_library())
    r2 = None  # raises 校验失败（DID NOT RAISE）时未绑定——守卫清理不掩蔽诊断
    try:
        with pytest.raises(RunBusyError):  # 自有 1 + 对端 1 = 2 达上限
            svc.start("emotion", {"mode": "all"}, library=_eval_library())
        svc.busy_probe = lambda: ()  # 对端空闲（空 tuple）：未达上限可起
        r2 = svc.start("emotion", {"mode": "all"}, library=_eval_library())
        assert svc.active_run_ids() == (r1, r2)
    finally:
        gate.set()
        _await_terminal(svc, r1)
        if r2 is not None:
            _await_terminal(svc, r2)
        _drain_active(svc)


def test_own_busy_rejects(websearch_setup):
    """websearch 自有活跃集合：同服务重复起跑按 cap 拒绝（与对端探针无关）；
    活跃集合守卫同时保护 delete（运行中不可删）。"""
    gate = threading.Event()
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(gate=gate))
    svc.settings.eval_max_active_runs = 1
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library())
    try:
        assert svc.active_run_ids() == (run_id,)
        with pytest.raises(RunBusyError, match="已达上限"):
            svc.start("emotion", {"mode": "all"}, library=_eval_library())
        with pytest.raises(RunActiveError):
            svc.delete(run_id)  # 活跃集合守卫：运行中不可删
    finally:
        gate.set()
    _await_terminal(svc, run_id)
    _drain_active(svc)


def test_effective_root_uses_owner_override(websearch_setup, root):
    """effective_root：owner（ClosedEvalService）优先——共享闭环页 override。"""
    closed_svc = _closed_service(root, str(root) + "-out")
    closed_svc.dataset_root_override = "/cache/Other"
    svc, _ = websearch_setup(dataset_root_owner=closed_svc)
    assert svc.effective_root == "/cache/Other"
    svc2, _ = websearch_setup()
    assert svc2.effective_root == root  # 无 owner → settings.dataset_root


# ---------------------------------------------------------------- 生命周期

def test_delete_path_guards(websearch_setup):
    """delete 路径守卫：`.`/嵌套段/越界按不存在，绝不 rmtree 输出根。"""
    svc, _ = websearch_setup()
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    _drain_active(svc)
    assert svc.delete(".") is False
    assert svc.delete("a/b") is False
    assert svc.delete("../outside") is False
    assert svc.delete("run-nope") is False
    # 爆炸半径核验：输出根与已完成 run 均完好
    out = Path(svc.settings.websearch_eval_output_root)
    assert out.exists() and _run_dir(svc, run_id).exists()
    assert svc.delete(run_id) is True
    assert not _run_dir(svc, run_id).exists()
    assert svc.get(run_id) is None


def test_get_and_cancel_unknown(websearch_setup):
    svc, _ = websearch_setup()
    assert svc.get("run-nope") is None
    assert svc.cancel("run-nope") is False


def test_cancel_keeps_completed_results(websearch_setup, root6):
    """取消：在途片跑完、结果保留、status=cancelled、done<total。"""
    gate = threading.Event()
    # 并发 1 + 闸门 producer：完成 1 片后置闸门再取消，稳住部分完成窗口
    svc, _ = websearch_setup(dataset_root=root6,
                             producer=FakeWebSearchProducer(gate=gate))
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                        concurrency=1)
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline and svc.get(run_id).done < 1:
        time.sleep(0.01)
    assert svc.cancel(run_id) is True
    gate.set()  # 放行在途片（若尚有）
    state = _await_terminal(svc, run_id)
    _drain_active(svc)
    assert state.status == "cancelled"
    rows = _raw_rows(svc, run_id)
    assert 1 <= len(rows) < state.total
    assert all(r["ok"] for r in rows)
    meta = _read_meta(svc, run_id)
    assert meta["status"] == "cancelled" and meta["done"] < meta["total"]


# ---------------------------------------------------------------- 历史扫描

def test_history_running_progress_uses_registry(websearch_setup, root6):
    """回归：运行中 history 行进度取注册表活值，而非 meta.json 起跑值。"""
    gate = threading.Event()
    svc, _ = websearch_setup(dataset_root=root6,
                             producer=FakeWebSearchProducer(gate=gate))
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                        concurrency=1)
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline and svc.get(run_id).done < 1:
        time.sleep(0.01)
    state = svc.get(run_id)
    assert state.status == "running" and state.done >= 1
    assert _read_meta(svc, run_id)["done"] == 0  # 运行中 meta 不推进
    row = next(r for r in svc.history() if r["run_id"] == run_id)
    assert row["status"] == "running"
    assert 1 <= row["done"] < row["total"]
    assert row["total"] == state.total
    gate.set()
    assert svc.cancel(run_id) is True
    _await_terminal(svc, run_id)
    _drain_active(svc)
    meta = _read_meta(svc, run_id)
    row = next(r for r in svc.history() if r["run_id"] == run_id)
    assert (row["done"], row["total"], row["failed"]) == (
        meta["done"], meta["total"], meta["failed"])


def test_history_summary_from_report(websearch_setup):
    """history 五摘要键由 _read_websearch_summary 读 report.json；磁盘
    running 残留不在注册表 → interrupted、无报告 → 五键 None。"""
    svc, _ = websearch_setup()
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    _drain_active(svc)
    out = Path(svc.settings.websearch_eval_output_root)
    # run-ghost：meta 残留 running 且不在进程内注册表 → interrupted
    ghost = out / "run-ghost"
    ghost.mkdir()
    (ghost / "meta.json").write_text(json.dumps({
        "run_id": "run-ghost", "status": "running", "done": 1, "total": 3,
        "failed": 0, "started_at": "2026-12-04T10:00:00+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")

    rows = svc.history()
    by_id = {r["run_id"]: r for r in rows}
    mine = by_id[run_id]
    assert mine["status"] == "succeeded"
    assert mine["finished_at"] is not None
    assert mine["dataset_id"] == "emotion"
    # canned：awards 2 / sources 3 / new_ratio 2/5 / 全 1.0 档 / 片均 2.5
    assert mine["awards"] == 2
    assert mine["sources"] == 3
    assert mine["new_ratio"] == pytest.approx(2 / 5)
    assert mine["confidence_with_hits"] == pytest.approx(1.0)
    assert mine["avg_per_movie"] == pytest.approx(2.5)
    assert by_id["run-ghost"]["status"] == "interrupted"
    five = ("awards", "sources", "new_ratio", "confidence_with_hits",
            "avg_per_movie")
    assert all(by_id["run-ghost"][k] is None for k in five)
    # started_at 降序
    started = [r["started_at"] or "" for r in rows]
    assert started == sorted(started, reverse=True)


def test_history_empty_when_root_missing(tmp_path):
    """输出根不存在 → []（宁缺勿崩）。"""
    svc = WebSearchEvalService(MOCK_LLM, MOCK_EMBEDDER, Settings(
        output_root=str(tmp_path / "no-such-root")))
    assert svc.history() == []


def test_policy_search_provider_flows_to_meta(websearch_setup):
    """policy.search_provider 覆盖进 meta 与报告 calibre（bocha → baidu）。"""
    from tagplatform.services.generation.base import GenerationPolicy

    svc, _ = websearch_setup()
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       wait=True, policy=GenerationPolicy(search_provider="baidu"))
    meta = _read_meta(svc, run_id)
    assert meta["policy"]["search_provider"] == "baidu"
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                       .read_text(encoding="utf-8"))
    assert report["calibre"]["search_provider"] == "baidu"


# ---------------------------------------------------------------- GT 对比（v2）

def _write_gt_scores(root, rows_by_movie: dict[str, list[tuple[str, str]]]) -> None:
    """写 gt/websearch-scores.csv（GT 对比专用真值：片 → [(tagId, rel)]）。"""
    lines = ["movieId,tagId,relevance"]
    for tt, pairs in rows_by_movie.items():
        for tag_id, rel in pairs:
            lines.append(f"{tt},{tag_id},{rel}")
    (Path(root) / "gt" / "websearch-scores.csv").write_text(
        "\n".join(lines) + "\n", encoding="utf-8")


def test_gt_compare_metrics_and_artifacts(websearch_setup, root):
    """GT 对比核心口径：分维度 P/R/F1 宏平均 + coverage + 逐片命中/
    漏检/假阳性 + summary/history 三键 + metrics.csv 三行。

    夹具（tag-categories：t9=爱情 source_material、t11=金棕榈奖 award、
    t12=奥斯卡最佳影片 award、t1/t2/t7=emotion 不参与）：
    - tt0000001 GT {t9 爱情, t11 金棕榈奖}，产出 sources{悬疑,交集外词}
      + awards{金棕榈奖} → awards 满命中；sources 漏检爱情 + 两假阳性；
    - tt0000002 GT {t9 爱情, t12 奥斯卡最佳影片}，产出 sources{爱情}
      + awards{奥斯卡最佳影片} → 全命中。
    """
    _write_gt_scores(root, {
        "tt0000001": [("t9", "1.0"), ("t11", "1.0")],
        "tt0000002": [("t9", "1.0"), ("t12", "1.0")],
    })
    svc, _ = websearch_setup()
    run_id = svc.start("websearch-scores", {"mode": "all"},
                       library=_eval_library(), wait=True)
    assert svc.get(run_id).status == "succeeded"
    d = _run_dir(svc, run_id)

    # meta 带 GT 快照（行集 + 引用到的名称子集）
    meta = _read_meta(svc, run_id)
    assert meta["gt"]["movies"] == {
        "tt0000001": {"t9": 1.0, "t11": 1.0},
        "tt0000002": {"t9": 1.0, "t12": 1.0}}
    assert meta["gt"]["names"] == {
        "t9": {"name": "爱情", "category": "source_material"},
        "t11": {"name": "金棕榈奖", "category": "award"},
        "t12": {"name": "奥斯卡最佳影片", "category": "award"}}

    report = json.loads((d / "report.json").read_text(encoding="utf-8"))
    assert report["schema_version"] == 3
    gt = report["gt"]
    assert gt is not None
    assert gt["gt_movies"] == 2 and gt["produced_movies"] == 2
    assert gt["coverage"] == pytest.approx(1.0)  # 3 GT 标签全覆盖
    dims = gt["dimensions"]
    # awards：两片均满命中 → 宏 P=R=F1=1
    assert dims["awards"] == {"precision": 1.0, "recall": 1.0, "f1": 1.0,
                              "n": 2}
    # sources：片1 P=0/R=0（漏检爱情+两假阳性）、片2 满命中 → 宏 0.5
    assert dims["sources"]["precision"] == pytest.approx(0.5)
    assert dims["sources"]["recall"] == pytest.approx(0.5)
    assert dims["sources"]["f1"] == pytest.approx(0.5)
    assert dims["sources"]["n"] == 2
    # combined：片1 P=1/3 R=1/2 F1=0.4、片2 全命中 → 宏 P=2/3 R=3/4 F1=0.7
    assert dims["combined"]["precision"] == pytest.approx(2 / 3)
    assert dims["combined"]["recall"] == pytest.approx(0.75)
    assert dims["combined"]["f1"] == pytest.approx(0.7)
    assert dims["combined"]["n"] == 2

    # 逐片 combined 口径清单（归一化名称，排序稳定）
    by_tt = {row["tt"]: row for row in gt["per_movie"]}
    assert set(by_tt) == {"tt0000001", "tt0000002"}
    assert set(by_tt["tt0000001"]) == {"tt", "hits", "missed",
                                       "false_positives"}
    assert by_tt["tt0000001"]["hits"] == ["金棕榈"]  # 归一化剥尾「奖」
    assert by_tt["tt0000001"]["missed"] == ["爱情"]
    assert by_tt["tt0000001"]["false_positives"] == ["交集外词", "悬疑"]
    assert by_tt["tt0000002"]["hits"] == ["奥斯卡最佳影片", "爱情"]
    assert by_tt["tt0000002"]["missed"] == []
    assert by_tt["tt0000002"]["false_positives"] == []

    # summary 三键 = combined 宏平均
    assert report["summary"]["gt_precision"] == pytest.approx(2 / 3)
    assert report["summary"]["gt_recall"] == pytest.approx(0.75)
    assert report["summary"]["gt_f1"] == pytest.approx(0.7)

    # history 三键透传
    row = next(r for r in svc.history() if r["run_id"] == run_id)
    assert row["gt_precision"] == pytest.approx(2 / 3)
    assert row["gt_recall"] == pytest.approx(0.75)
    assert row["gt_f1"] == pytest.approx(0.7)

    # metrics.csv 三行（n = combined 参与片数）
    lines = (d / "metrics.csv").read_text(encoding="utf-8").splitlines()
    metrics = {line.split(",")[0]: line.split(",", 1)[1]
               for line in lines[1:]}
    assert metrics["gt_precision"] == f"{2 / 3},2"
    assert metrics["gt_recall"] == "0.75,2"
    assert metrics["gt_f1"] == "0.7,2"

    # report.md 渲染 GT 段
    md = (d / "report.md").read_text(encoding="utf-8")
    assert "## GT 对比" in md
    assert "| combined |" in md
    assert "漏检（GT 有 / 产出无）" in md
    assert "交集外词" in md  # 假阳性入 md 明细表


def test_gt_compare_normalization_matches_award_suffix(websearch_setup, root):
    """名称归一化：尾缀「奖」差异 + 全角/空白差异后仍命中。

    GT 名称「金棕榈」（无奖）vs 产出「金棕榈奖」→ 归一化后相等；
    GT「爱情　故事」（全角空格）vs 产出「爱情故事」→ 相等。
    """
    gt_dir = Path(root) / "gt"
    (gt_dir / "tag-categories.csv").write_text(
        "tagId,tag,category,movies_rel_gt_0.4\n"
        "t11,金棕榈,award,1\n"
        "t13,爱情　故事,source_material,1\n",
        encoding="utf-8")
    _write_gt_scores(root, {"tt0000001": [("t11", "1.0"), ("t13", "1.0")]})
    # 产出侧带噪声：全角/半角空白 + 尾缀「奖」，均需归一化后命中
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(canned={
        "tt0000001": [_hit("tX", "爱 情 故 事"),
                      _award("金棕榈奖")]}))
    run_id = svc.start("websearch-scores", {"mode": "all"},
                       library=_eval_library(), wait=True)
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    row = report["gt"]["per_movie"][0]
    # 金棕榈奖 / 爱情故事 均经归一化命中（存放侧用产出归一化形态）
    assert row["hits"] == ["爱情故事", "金棕榈"]
    assert row["missed"] == [] and row["false_positives"] == []
    dims = report["gt"]["dimensions"]
    assert dims["awards"]["f1"] == pytest.approx(1.0)
    assert dims["sources"]["f1"] == pytest.approx(1.0)
    assert dims["combined"]["f1"] == pytest.approx(1.0)


def test_gt_compare_normalization_matches_naming_variants(
        websearch_setup, root):
    """名称归一化：奖项措辞变体（`_VARIANT_RULES`）差异后仍命中。

    实测 run-20261214 系统性微差：金球奖缺「电影类」前缀 /「美国」
    冠名、威尼斯柏林缺「国际」、戏剧/剧情、化装/化妆、音响系措辞——
    GT 为 canonical 形态，产出为检索抽取的变体形态，归一化后相等。
    """
    gt_dir = Path(root) / "gt"
    (gt_dir / "tag-categories.csv").write_text(
        "tagId,tag,category,movies_rel_gt_0.4\n"
        "t11,第30届金球奖电影类最佳剧情片,award,1\n"
        "t12,第71届金球奖电影类最佳音乐/喜剧片,award,1\n"
        "t13,第54届威尼斯国际电影节金狮奖,award,1\n"
        "t14,第43届柏林国际电影节金熊奖,award,1\n"
        "t15,第54届奥斯卡金像奖最佳音效剪辑奖,award,1\n"
        "t16,第67届奥斯卡金像奖最佳化妆奖,award,1\n"
        "t17,第64届奥斯卡金像奖最佳音响奖,award,1\n",
        encoding="utf-8")
    _write_gt_scores(root, {
        "tt0000001": [("t11", "1.0"), ("t12", "1.0"), ("t13", "1.0"),
                      ("t14", "1.0"), ("t15", "1.0"), ("t16", "1.0"),
                      ("t17", "1.0")]})
    # 产出侧全变体：美国冠名/缺电影类/缺国际/戏剧类/化装/音响剪辑/混音
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(canned={
        "tt0000001": [
            _award("第30届美国金球奖剧情类最佳影片"),
            _award("第71届金球奖最佳音乐/喜剧片"),
            _award("第54届威尼斯电影节金狮奖"),
            _award("第43届柏林电影节金熊奖"),
            _award("第54届奥斯卡金像奖最佳音响剪辑奖"),
            _award("第67届奥斯卡金像奖最佳化装奖"),
            _award("第64届奥斯卡金像奖最佳混音奖"),
        ]}))
    run_id = svc.start("websearch-scores", {"mode": "all"},
                       library=_eval_library(), wait=True)
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    row = report["gt"]["per_movie"][0]
    assert row["missed"] == [] and row["false_positives"] == []
    # 存放侧用产出归一化形态（美国冠名剥除、金球奖补「电影类」、
    # 威尼斯柏林补「国际」、化装→化妆、混音→音响、尾缀「奖」剥除）
    assert row["hits"] == [
        "第30届金球奖电影类最佳剧情片",
        "第43届柏林国际电影节金熊",
        "第54届奥斯卡金像奖最佳音效剪辑",
        "第54届威尼斯国际电影节金狮",
        "第64届奥斯卡金像奖最佳音响",
        "第67届奥斯卡金像奖最佳化妆",
        "第71届金球奖电影类最佳音乐/喜剧片",
    ]
    dims = report["gt"]["dimensions"]
    assert dims["awards"]["f1"] == pytest.approx(1.0)
    assert dims["combined"]["f1"] == pytest.approx(1.0)


def test_normalize_name_variant_rules_are_idempotent():
    """归一化幂等：规则不产生新变体（套用两次 = 套用一次）。"""
    from tagplatform.services.eval.websearch_report import _normalize_name
    names = [
        "第30届美国金球奖剧情类最佳影片", "第30届金球奖电影类最佳剧情片",
        "第67届金球奖最佳剧情类影片", "第71届金球奖最佳音乐/喜剧片",
        "第65届金球奖电影类 音乐/喜剧片最佳男主角",
        "第54届威尼斯电影节金狮奖", "第43届柏林电影节金熊奖",
        "第54届奥斯卡金像奖最佳音响剪辑奖", "第67届奥斯卡金像奖最佳化装奖",
        "第64届奥斯卡金像奖最佳混音奖", "第36届香港电影金像奖最佳电影剪辑",
        "第30届评论家选择奖最佳女演员奖", "金球奖", "威尼斯国际电影节",
    ]
    for name in names:
        once = _normalize_name(name)
        assert _normalize_name(once) == once, name


def test_gt_compare_dimension_empty_gt_is_none(websearch_setup, root):
    """None≠0 纪律：某维度 GT 全空 → 该维度宏平均 None（不占位不为 0）。

    GT 只给 source（t9），无任何 award 标签 → awards 维度 None；
    combined 仍有值（sources 参与）；该片 awards GT 空 → 不进 awards
    分母。"""
    _write_gt_scores(root, {"tt0000001": [("t9", "1.0")]})
    svc, _ = websearch_setup()
    run_id = svc.start("websearch-scores", {"mode": "all"},
                       library=_eval_library(), wait=True)
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    dims = report["gt"]["dimensions"]
    assert dims["awards"] is None
    # 默认 canned：悬疑/交集外词/金棕榈奖 均非 GT → P=0（有产出）、
    # R=0（真零分）、F1=0（P+R=0 分支）
    assert dims["sources"] == {"precision": 0.0, "recall": 0.0,
                               "f1": 0.0, "n": 1}
    assert dims["combined"] == dims["sources"]
    row = report["gt"]["per_movie"][0]
    assert row["hits"] == []
    assert row["missed"] == ["爱情"]
    assert row["false_positives"] == ["交集外词", "悬疑", "金棕榈"]
    assert report["summary"]["gt_precision"] == 0.0
    assert report["summary"]["gt_recall"] == 0.0
    assert report["summary"]["gt_f1"] == 0.0


def test_gt_compare_zero_production(websearch_setup, root):
    """GT 非空产出空 → precision None（分母 0）+ recall 0.0（真零分）。"""
    _write_gt_scores(root, {"tt0000001": [("t11", "1.0")]})
    no_produce = {"tt0000001": []}
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(
        canned=no_produce))
    run_id = svc.start("websearch-scores", {"mode": "all"},
                       library=_eval_library(), wait=True)
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    dims = report["gt"]["dimensions"]
    assert dims["awards"] == {"precision": None, "recall": 0.0, "f1": None,
                              "n": 1}
    assert dims["sources"] is None
    assert dims["combined"] == {"precision": None, "recall": 0.0, "f1": None,
                                "n": 1}
    assert report["summary"]["gt_precision"] is None
    assert report["summary"]["gt_recall"] == 0.0
    assert report["summary"]["gt_f1"] is None
    # metrics.csv：None → 空串（不造 0）
    lines = (_run_dir(svc, run_id) / "metrics.csv").read_text(
        encoding="utf-8").splitlines()
    metrics = {line.split(",")[0]: line.split(",", 1)[1]
               for line in lines[1:]}
    assert metrics["gt_precision"] == ",1"
    assert metrics["gt_recall"] == "0.0,1"
    assert metrics["gt_f1"] == ",1"


def test_gt_compare_movie_not_in_gt_excluded(websearch_setup, root):
    """片不在 GT（GT 表只有另一片）→ 该片不进对比（不进分母）。"""
    _write_gt_scores(root, {"tt0000002": [("t9", "1.0")]})
    svc, _ = websearch_setup()
    run_id = svc.start("websearch-scores", {"mode": "all"},
                       library=_eval_library(), wait=True)
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    gt = report["gt"]
    assert gt["gt_movies"] == 1 and gt["produced_movies"] == 1
    assert [row["tt"] for row in gt["per_movie"]] == ["tt0000002"]


def test_gt_missing_categories_file_degrades(websearch_setup, root):
    """tag-categories 缺失 → GT 段整段 None，评测照常成功（增强项）。"""
    (Path(root) / "gt" / "tag-categories.csv").unlink()
    _write_gt_scores(root, {"tt0000001": [("t9", "1.0")]})
    svc, _ = websearch_setup()
    run_id = svc.start("websearch-scores", {"mode": "all"},
                       library=_eval_library(), wait=True)
    assert svc.get(run_id).status == "succeeded"
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["gt"] is None
    assert report["summary"]["gt_precision"] is None
    assert report["summary"]["gt_recall"] is None
    assert report["summary"]["gt_f1"] is None
    assert "gt" not in _read_meta(svc, run_id)  # 快照也缺席
    # report.md 无 GT 段
    md = (_run_dir(svc, run_id) / "report.md").read_text(encoding="utf-8")
    assert "GT 对比" not in md
    row = next(r for r in svc.history() if r["run_id"] == run_id)
    assert row["gt_f1"] is None


def test_gt_only_emotion_categories_section_none(websearch_setup, root):
    """GT 标签全在非参与 category（emotion）→ gt 段 None（无可比真值）。

    与缺 tag-categories 的区别：快照存在（names 有映射）但全部被
    category 过滤 → 无任何维度指标 → 整段 None。"""
    _write_gt_scores(root, {"tt0000001": [("t1", "0.9"), ("t2", "0.4")]})
    svc, _ = websearch_setup()
    run_id = svc.start("websearch-scores", {"mode": "all"},
                       library=_eval_library(), wait=True)
    meta = _read_meta(svc, run_id)
    assert meta["gt"]["names"] == {
        "t1": {"name": "悬疑", "category": "emotion"},
        "t2": {"name": "动作", "category": "emotion"}}
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["gt"] is None


def test_gt_compare_failed_movie_excluded(websearch_setup, root):
    """produce 失败片不参与对比（半截产出不可信）。"""
    _write_gt_scores(root, {
        "tt0000001": [("t9", "1.0"), ("t11", "1.0")],
        "tt0000002": [("t9", "1.0")],
    })
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = svc.start("websearch-scores", {"mode": "all"},
                       library=_eval_library(), wait=True)
    state = svc.get(run_id)
    assert state.status == "succeeded" and state.failed == 1
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    gt = report["gt"]
    assert gt["gt_movies"] == 1 and gt["produced_movies"] == 1
    assert [row["tt"] for row in gt["per_movie"]] == ["tt0000001"]


def test_upgrade_websearch_report_v1_with_snapshot(websearch_setup, root):
    """v1 旧报告 + meta 带 GT 快照 → 惰性升级重建三件套补全 gt 段。"""
    _write_gt_scores(root, {
        "tt0000001": [("t9", "1.0"), ("t11", "1.0")],
        "tt0000002": [("t9", "1.0"), ("t12", "1.0")],
    })
    svc, _ = websearch_setup()
    run_id = svc.start("websearch-scores", {"mode": "all"},
                       library=_eval_library(), wait=True)
    d = _run_dir(svc, run_id)
    report = json.loads((d / "report.json").read_text(encoding="utf-8"))
    md_v2 = (d / "report.md").read_text(encoding="utf-8")
    metrics_v2 = (d / "metrics.csv").read_text(encoding="utf-8")

    # 手工降级成 v1：去 gt 段与 summary 三键（模拟旧 run 产物）
    v1 = dict(report)
    v1["schema_version"] = 1
    v1.pop("gt")
    v1["summary"] = {k: v for k, v in report["summary"].items()
                     if not k.startswith("gt_")}
    (d / "report.json").write_text(json.dumps(v1, ensure_ascii=False),
                                   encoding="utf-8")
    (d / "metrics.csv").write_text(
        "metric,value,n\nawards,2,2\n", encoding="utf-8")

    assert upgrade_websearch_report(d) is True
    upgraded = json.loads((d / "report.json").read_text(encoding="utf-8"))
    assert upgraded["schema_version"] == 3
    assert upgraded["gt"] == report["gt"]  # 重建段与首跑一致
    assert upgraded["summary"]["gt_f1"] == pytest.approx(0.7)
    # md 与 metrics 恢复 v2 形态
    assert (d / "report.md").read_text(encoding="utf-8") == md_v2
    assert (d / "metrics.csv").read_text(encoding="utf-8") == metrics_v2
    # 幂等：已是 v2 → False 不动盘
    assert upgrade_websearch_report(d) is False


def test_upgrade_websearch_report_v1_without_snapshot(websearch_setup, root):
    """v1 旧报告无 GT 快照（真·旧 run）→ 升 schema 号、gt 键 None。"""
    _write_gt_scores(root, {"tt0000001": [("t9", "1.0")]})
    svc, _ = websearch_setup()
    run_id = svc.start("websearch-scores", {"mode": "all"},
                       library=_eval_library(), wait=True)
    d = _run_dir(svc, run_id)
    report = json.loads((d / "report.json").read_text(encoding="utf-8"))
    v1 = dict(report)
    v1["schema_version"] = 1
    v1.pop("gt")
    v1["summary"] = {k: v for k, v in report["summary"].items()
                     if not k.startswith("gt_")}
    meta = _read_meta(svc, run_id)
    meta.pop("gt")
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False),
                                 encoding="utf-8")
    (d / "report.json").write_text(json.dumps(v1, ensure_ascii=False),
                                   encoding="utf-8")

    assert upgrade_websearch_report(d) is True
    upgraded = json.loads((d / "report.json").read_text(encoding="utf-8"))
    assert upgraded["schema_version"] == 3
    assert upgraded["gt"] is None
    assert upgraded["summary"]["gt_f1"] is None


def test_upgrade_websearch_report_missing_raw(websearch_setup):
    """raw_results.json 缺失 → False 不动盘（无原始产出可重建）。"""
    svc, _ = websearch_setup()
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       wait=True)
    d = _run_dir(svc, run_id)
    report = json.loads((d / "report.json").read_text(encoding="utf-8"))
    v1 = dict(report)
    v1["schema_version"] = 1
    (d / "report.json").write_text(json.dumps(v1, ensure_ascii=False),
                                   encoding="utf-8")
    (d / "raw_results.json").unlink()
    assert upgrade_websearch_report(d) is False
    on_disk = json.loads((d / "report.json").read_text(encoding="utf-8"))
    assert on_disk["schema_version"] == 1  # 未被动过


def test_assemble_direct_gt_shapes():
    """assemble 直调口径：gt/gt_names 任一空 → gt 段 None（不经运行器）。"""
    from tagplatform.services.eval.websearch_service import (
        WebSearchMovieResult,
    )
    meta = {"status": "succeeded", "total": 1, "done": 1}
    result = WebSearchMovieResult(
        tt="tt0000001", title="A Movie", ok=True, error=None,
        awards=[{"name": "金棕榈奖", "desc": "", "reason": None}],
        sources=[], evidence=[], confidence=1.0, elapsed_ms=1)
    both = assemble_websearch_report(
        [result], meta, gt={"tt0000001": {"t11": 1.0}},
        gt_names={"t11": ("金棕榈奖", "award")})
    assert both["gt"]["dimensions"]["awards"]["f1"] == pytest.approx(1.0)
    no_names = assemble_websearch_report(
        [result], meta, gt={"tt0000001": {"t11": 1.0}}, gt_names=None)
    assert no_names["gt"] is None
    no_gt = assemble_websearch_report(
        [result], meta, gt=None,
        gt_names={"t11": ("金棕榈奖", "award")})
    assert no_gt["gt"] is None


# ---------------------------------------------------------------- 失败用例原地重试（eval-retry 2026-12，spec §4.3-§4.6）

def _await_terminal_ws(service, run_id, timeout=15.0):
    """轮询 get() 至终态（gate 释放后 worker 还要收尾在途片）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = service.get(run_id)
        if state is not None and state.status != "running":
            return state
        time.sleep(0.01)
    pytest.fail(f"run {run_id} 未在 {timeout}s 内到达终态")


def _guard_xlsx_ws(tmp_path) -> tuple[str, str]:
    """守卫包起跑素材：迷你库 xlsx 落盘 + md5（retry 入场守卫重载比对）。

    文件只写一次后复用——openpyxl 字节含时间戳,重复重写会跨秒变指纹
    （同测试多次起跑共享同一守卫文件与 md5）。"""
    import hashlib

    from tests.eval_fixture import _eval_xlsx_bytes

    xlsx = tmp_path / "guard-library.xlsx"
    if not xlsx.is_file():
        xlsx.write_bytes(_eval_xlsx_bytes())
    return str(xlsx), hashlib.md5(xlsx.read_bytes()).hexdigest()


def _retry_start_ws(service, tmp_path, **kwargs) -> str:
    """带守卫包的 websearch start 透传（默认全片 + wait=True）。"""
    xlsx, md5 = _guard_xlsx_ws(tmp_path)
    return service.start("emotion", {"mode": "all"}, library=_eval_library(),
                         library_xlsx_path=xlsx, library_xlsx_md5=md5,
                         **kwargs)


def test_retry_admission_running_rejected(websearch_setup, tmp_path):
    """活 run（起跑未终态）不可重试：锁外早判/锁内终判拒「运行中」。"""
    gate = threading.Event()
    gate.clear()
    svc, fake = websearch_setup(producer=FakeWebSearchProducer(gate=gate))
    run_id = _retry_start_ws(svc, tmp_path, wait=False)
    with pytest.raises(EvalValidationError, match="运行中"):
        svc.retry(run_id)
    assert svc.get(run_id).status == "running"
    gate.set()
    _await_terminal_ws(svc, run_id)


def test_retry_crashed_residual_admitted(websearch_setup, tmp_path):
    """崩溃残留放行（spec §4.6）：盘上 meta status=running 且注册表无
    此 run（新服务实例模拟新进程）→ retry 照常入场补全。"""
    first, fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = _retry_start_ws(first, tmp_path, wait=True)
    assert first.get(run_id).failed == 1
    fake._fail_tts.clear()
    meta_path = _run_dir(first, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["status"] = "running"  # 模拟崩溃残留
    meta_path.write_text(json.dumps(meta, ensure_ascii=False),
                         encoding="utf-8")
    second, _ = websearch_setup()  # 注册表空、同输出根
    state = second.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0


def test_retry_guard_library_md5_mismatch(websearch_setup, tmp_path):
    """库指纹守卫：库文件内容变更 → 拒。"""
    from tests.eval_fixture import _eval_xlsx_bytes

    svc, _ = websearch_setup()
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    (tmp_path / "guard-library.xlsx").write_bytes(
        _eval_xlsx_bytes() + b"mutated")
    with pytest.raises(EvalValidationError, match="库文件已变更或缺失"):
        svc.retry(run_id)


def test_retry_guard_model_mismatch(websearch_setup, tmp_path):
    """模型身份守卫（Q4=a）：源 run 的 llm 留痕与当前端点不符 → 拒。"""
    svc, _ = websearch_setup()
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    meta_path = _run_dir(svc, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["llm_model"] = "other-model"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False),
                         encoding="utf-8")
    with pytest.raises(EvalValidationError, match="模型已变更"):
        svc.retry(run_id)


def test_retry_guard_legacy_run_missing_keys(websearch_setup):
    """老 run（无库指纹键）拒绝：诚实失败优于无守卫重试。"""
    svc, _ = websearch_setup()
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       wait=True)
    with pytest.raises(EvalValidationError, match="无起跑指纹"):
        svc.retry(run_id)


def test_retry_empty_scope(websearch_setup, tmp_path):
    """空集拒绝：全 ok 且无余量的 run 无可重试用例。"""
    svc, _ = websearch_setup()
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    with pytest.raises(EvalValidationError, match="无可重试用例"):
        svc.retry(run_id)


def test_retry_cap_busy(websearch_setup, tmp_path):
    """cap 准入与 start 同口径：自有活跃 1 + cap=1 → retry 拒
    RunBusyError（文案含活跃 run_id）。"""
    gate = threading.Event()
    gate.clear()
    svc, recover_fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    svc.settings.eval_max_active_runs = 1
    retryable = _retry_start_ws(svc, tmp_path, wait=True)
    assert svc.get(retryable).failed == 1
    recover_fake._fail_tts.clear()
    recover_fake._gate = gate
    busy_id = _retry_start_ws(svc, tmp_path, wait=False)
    with pytest.raises(RunBusyError) as exc:
        svc.retry(retryable)
    assert "已达上限" in str(exc.value) and busy_id in str(exc.value)
    gate.set()
    _await_terminal_ws(svc, busy_id)


def test_retry_double_call_rejected(websearch_setup, tmp_path):
    """双开重试防护：入场翻转后二次 retry 见 running 被拒，不双 worker。"""
    gate = threading.Event()
    gate.clear()
    svc, fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    fake._fail_tts.clear()
    fake._gate = gate  # 重试片阻塞在途 → 稳定窗
    svc.retry(run_id)
    with pytest.raises(EvalValidationError, match="运行中"):
        svc.retry(run_id)
    gate.set()
    _await_terminal_ws(svc, run_id)


def test_retry_seeds_live(websearch_setup, tmp_path):
    """入场播种：live.json 是报告形 dict（schema_version 匹配读侧契约，
    movies 只含结转 ok 片）；归档挪走 raw/report 后文件形态 = 普通
    running run。"""
    from tagplatform.services.eval.websearch_report import (
        WEBSEARCH_REPORT_SCHEMA_VERSION,
    )

    svc, fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    gate = threading.Event()
    gate.clear()
    fake._fail_tts.clear()
    fake._gate = gate
    svc.retry(run_id)
    live = json.loads((_run_dir(svc, run_id) / "live.json")
                      .read_text(encoding="utf-8"))
    assert isinstance(live, dict)
    assert live["schema_version"] == WEBSEARCH_REPORT_SCHEMA_VERSION
    assert [m["tt"] for m in live["movies"]] == ["tt0000001"]
    assert not (_run_dir(svc, run_id) / "raw_results.json").exists()
    assert not (_run_dir(svc, run_id) / "report.json").exists()
    gate.set()
    _await_terminal_ws(svc, run_id)


def test_retry_merges_and_recomputes(websearch_setup, tmp_path):
    """合并终态：救回片入 raw、报告重算、meta.retries 回填、attempt-1
    归档旧证据（spec §4.4/§4.5）。"""
    svc, fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    assert svc.get(run_id).failed == 1
    fake._fail_tts.clear()
    state = svc.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0
    assert state.done == state.total == 2
    rows = json.loads((_run_dir(svc, run_id) / "raw_results.json")
                      .read_text(encoding="utf-8"))
    assert len(rows) == 2 and all(r["ok"] for r in rows)
    saved = next(r for r in rows if r["tt"] == "tt0000002")
    assert saved["sources"] and saved["awards"]
    meta = _read_meta(svc, run_id)
    assert (meta["status"], meta["done"], meta["total"],
            meta["failed"]) == ("succeeded", 2, 2, 0)
    entry = meta["retries"][0]
    assert (entry["attempt"], entry["n_recovered"], entry["outcome"]) == (
        1, 1, "succeeded")
    assert entry["scope"] == ["tt0000002"]
    arch = _run_dir(svc, run_id) / "retries" / "attempt-1"
    old = json.loads((arch / "raw_results.json").read_text(encoding="utf-8"))
    assert next(r for r in old if r["tt"] == "tt0000002")["ok"] is False
    assert (arch / "meta.json").is_file() and (arch / "report.json").is_file()


def test_retry_rebuilds_gt(websearch_setup, tmp_path):
    """websearch 特有：gt 参照从 meta 快照重建——结转片的比对行逐字
    不变（参照没漂），救回片行出现（指标随救回重算是正确行为）。"""
    svc, fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    before = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))["gt"]
    fake._fail_tts.clear()
    svc.retry(run_id, wait=True)
    after = json.loads((_run_dir(svc, run_id) / "report.json")
                       .read_text(encoding="utf-8"))["gt"]
    assert before is not None and after is not None
    before_tt1 = next(m for m in before["per_movie"]
                      if m["tt"] == "tt0000001")
    after_tt1 = next(m for m in after["per_movie"]
                     if m["tt"] == "tt0000001")
    assert after_tt1 == before_tt1  # gt 参照重建无漂移
    assert {m["tt"] for m in after["per_movie"]} == {
        "tt0000001", "tt0000002"}
    assert after["produced_movies"] == 2 and before["produced_movies"] == 1


def test_retry_total_from_source(websearch_setup, root6, tmp_path):
    """aborted 余量补齐：终态 total = 源 run total（非重试集大小），
    done 到全量。"""
    svc, fake = websearch_setup(producer=FakeWebSearchProducer(fail_all=True),
                                dataset_root=root6)
    xlsx, md5 = _guard_xlsx_ws(tmp_path)
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       concurrency=1, library_xlsx_path=xlsx,
                       library_xlsx_md5=md5, wait=True)
    state = svc.get(run_id)
    assert state.status == "aborted" and state.done == ABORT_CONSECUTIVE
    fake._fail_all = False
    state = svc.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0
    assert state.done == state.total == 6
    meta = _read_meta(svc, run_id)
    assert meta["total"] == 6
    assert meta["retries"][0]["n_pending_then"] == 1
    assert meta["retries"][0]["n_failed_then"] == ABORT_CONSECUTIVE


def test_retry_repeated_attempts(websearch_setup, tmp_path):
    """重复重试（B-b 裁定）：attempt 链单调递增、每条回填。"""
    svc, fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    state = svc.retry(run_id, wait=True)  # 仍失败（未翻）
    assert state.failed == 1
    fake._fail_tts.clear()
    state = svc.retry(run_id, wait=True)
    assert state.failed == 0
    meta = _read_meta(svc, run_id)
    assert [e["attempt"] for e in meta["retries"]] == [1, 2]
    assert meta["retries"][0]["n_recovered"] == 0
    assert meta["retries"][1]["n_recovered"] == 1
    assert (_run_dir(svc, run_id) / "retries" / "attempt-2").is_dir()


def test_retry_registry_counts(websearch_setup, tmp_path):
    """入场计数：done=结转 ok 数 / failed=0 / total=源值 / started_at=
    原值；终态与盘一致。"""
    svc, fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    original_started = _read_meta(svc, run_id)["started_at"]
    fake._fail_tts.clear()
    gate = threading.Event()
    gate.clear()
    fake._gate = gate
    svc.retry(run_id)
    state = svc.get(run_id)
    assert state.status == "running"
    assert (state.done, state.failed, state.total) == (1, 0, 2)
    assert state.started_at == original_started
    assert state.finished_at is None
    gate.set()
    final = _await_terminal_ws(svc, run_id)
    meta = _read_meta(svc, run_id)
    assert (final.status, final.done, final.failed) == (
        meta["status"], meta["done"], meta["failed"])


def test_retry_cancel_midway(websearch_setup, tmp_path):
    """重试中取消：终态 cancelled（普通词汇表照旧），归档完好、
    meta.retries.outcome 留痕。"""
    svc, fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    fake._fail_tts.clear()
    gate = threading.Event()
    gate.clear()
    fake._gate = gate
    svc.retry(run_id)
    assert svc.cancel(run_id) is True
    gate.set()
    state = _await_terminal_ws(svc, run_id)
    assert state.status == "cancelled"
    arch = _run_dir(svc, run_id) / "retries" / "attempt-1"
    assert (arch / "raw_results.json").is_file()
    assert (arch / "meta.json").is_file()
    meta = _read_meta(svc, run_id)
    assert meta["retries"][0]["outcome"] == "cancelled"


# ---------------------------------------------------------------- 终审修复（2026-12-14 final review）

def test_retry_rejected_during_drain_window(websearch_setup, tmp_path):
    """终态落盘窄窗口（终审 Fix 3，镜像 delete 先例）：status 已终态但
    活跃集成员资格仍在 → retry 拒「运行中」。"""
    svc, fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    assert svc.get(run_id).status == "succeeded"
    with svc._lock:
        svc._active_run_ids = svc._active_run_ids + (run_id,)
    try:
        with pytest.raises(EvalValidationError, match="运行中"):
            svc.retry(run_id)
    finally:
        with svc._lock:
            svc._active_run_ids = tuple(
                x for x in svc._active_run_ids if x != run_id)


def test_retry_crash_midrun_resumes_from_live(websearch_setup, tmp_path):
    """真实中崩残留（终审 Fix 2）：raw 从未写、live.json 报告形 dict——
    行集从 live movies 回构，attempt 1 照常补全（spec §4.6 承诺）。"""
    first, fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = _retry_start_ws(first, tmp_path, wait=True)
    d = _run_dir(first, run_id)
    fake._fail_tts.clear()
    report = json.loads((d / "report.json").read_text(encoding="utf-8"))
    report["status"] = "running"
    (d / "live.json").write_text(json.dumps(report, ensure_ascii=False),
                                 encoding="utf-8")
    for name in ("raw_results.json", "report.json", "report.md",
                 "metrics.csv"):
        (d / name).unlink(missing_ok=True)
    meta_path = d / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["status"] = "running"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False),
                         encoding="utf-8")
    second, _ = websearch_setup()  # 注册表空（新进程语义）
    state = second.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0
    rows = json.loads((_run_dir(second, run_id) / "raw_results.json")
                      .read_text(encoding="utf-8"))
    assert len(rows) == 2 and all(r["ok"] for r in rows)
