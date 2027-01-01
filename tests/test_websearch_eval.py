"""websearch_eval 单测：WebSearchEvalService 干跑运行器的口径钉死。

夹具镜像 tests/test_open_eval.py（迷你 MovieTags 数据集 + 文件 DB + 联网
夹具标签库 _WS_DIRS/_WS_TAGS），runner 契约测试不跑真管线：monkeypatch
`websearch_service.WebSearchProducer` 名字把 producer 换成
FakeWebSearchProducer 工厂（canned ProducedTag + 多轮调用审计条目），管线行为
已有 test_websearch_fixed.py 覆盖。真值为 Task 7 新格式
gt/websearch.csv（movieId,dirName,tagName）。本测试无评审替身——联网
搜索评测没有评审步骤（produce 统计型）。

钉死口径：

1. 跑完写盘六件：meta.json / progress.jsonl / raw_results.json /
   report.json / report.md / metrics.csv（+ 运行中 live.json）；
2. 单片结果行按目录分组（produce 审计条目为序；无审计条目的目录按标签
   自带 dir_id 兜底归组——Review Focus）；
3. produce 熔断：完成序连续 ABORT_CONSECUTIVE 片失败 → aborted；
4. 跨服务合计 cap（eval-concurrent 2026-12，closed/open/websearch 全
   形态）：对端 probe 活跃计数计入 eval_max_active_runs——互斥语义退役
   为合计（cap=1 即互斥）；多活跃 run 并行起跑、终态清集合不虚占位；
5. 起跑校验序（数据集/gt 联网格式 → 真值目录在库 → 选片 → 并发 → 策略
   /工具组合 → 库就绪 → busy/上限）；
6. delete 路径守卫（`.`/嵌套段/越界按不存在，绝不 rmtree 输出根）；
7. cancel 契约：在途片跑完、结果保留、status=cancelled；
8. history 指标三键（precision / recall / f1）由
   websearch_report._read_websearch_summary 读 report.json；报告组装的
   专断言在 test_websearch_report.py；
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
    WEBSEARCH_REPORT_SCHEMA_VERSION,
    assemble_websearch_report,
)
from tagplatform.services.eval.websearch_service import (
    ABORT_CONSECUTIVE,
    DEFAULT_CONCURRENCY,
    RETRY_PER_MOVIE,
    EvalValidationError,
    RunActiveError,
    RunBusyError,
    WebSearchEvalService,
    WebSearchMovieResult,
)
from tagplatform.services.generation.base import Evidence, ProducedTag
from tagplatform.services.tags.library import try_load_library
from tagplatform.settings import Settings
from tests.eval_fixture import (
    _GateLLM,
    _WS_DIRS,
    _WS_TAGS,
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


# ---------------------------------------------------------------- 替身

def _web_evidence(index: int) -> Evidence:
    """canned 检索证据行（带来源链接，url=None 档用 index=2）。"""
    url = None if index == 2 else f"https://example.test/source-{index}"
    return Evidence(scene_id=f"web:{index}", start_ms=0, end_ms=0,
                    description=f"《A Movie》— 第{index}条检索摘要",
                    url=url)


def _hit(tag_id: str, name: str = "命中标签", reason: str | None = None,
         *, dir_id: str = "dir_ws_source",
         tag_type: str = "val_fixed") -> ProducedTag:
    """库内命中行（归纳产出契约：固定值/泛化值都 origin=catalog、tag_type
    随库内标签——泛化值的 tag_name 是模型给出的实际值）。"""
    return ProducedTag(
        origin="catalog", tag_id=tag_id, tag_name=name, candidate_type=None,
        candidate_description=None, relevance_score=None, confidence=1.0,
        evidence=[_web_evidence(1), _web_evidence(2)], level="film",
        dir_id=dir_id, tag_type=tag_type, generation_reason=reason)


# produce 审计条目的目录序（联网夹具库的库序：奖项 → 来源）
_AUDIT_DIRS = (
    {"dir_id": "dir_ws_award", "dir_name": "获奖情况/荣誉"},
    {"dir_id": "dir_ws_source", "dir_name": "素材来源"},
)


class FakeWebSearchProducer:
    """WebSearchProducer 替身：canned 产出 + 多轮调用审计条目 + 调用记录。

    - 记录每次 produce 的 (task_id, asset_id, run_id)——
      websearch 运行器无 audit 目录契约，无需镜像审计落盘；
    - `audit_out` 传入且 `audit_on_produce` 为真时按多轮调用形态填一个
      directories 列表（联网夹具库两目录，库序；tags 空列表——分组由
      运行器按产出标签的 dir_id 做）；`audit_on_produce=False` 模拟
      无审计条目的替身/旧形态（标签按自带 dir_id 归组）；
    - `gate` 非空时 produce 阻塞其上（busy/取消用例的时间窗）；
    - `fail_all` / `fail_tts` 注入 produce 失败（熔断用例，每次尝试都抛）。

    canned 行按归纳产出契约与缺省真值对齐：tt0000001 全命中（s1 + 奖项
    全名），tt0000002 的奖项行届次 20/21 与真值不一致（漏检钉死列表级
    recall=0.75 的差异项），其余影片各一条 s2（6 片数据集兜底）。
    """

    mode = "websearch"
    builds_prompt = True
    prompt_version = "websearch-fake-v1"
    audit_on_produce: bool = True

    DEFAULT_CANNED = {
        "tt0000001": [_hit("s1", "小说改编", reason="网络资料提到改编来源"),
                      _hit("g1", "第33届中国电影金鸡奖最佳故事片奖",
                           dir_id="dir_ws_award",
                           tag_type="val_generalized",
                           reason="检索到的获奖条目")],
        "tt0000002": [_hit("s2", "原创剧本"),
                      _hit("g1", "第21届模拟金鸡奖最佳导演奖",
                           dir_id="dir_ws_award",
                           tag_type="val_generalized",
                           reason="检索到的获奖条目")],
        "*": [_hit("s2", "原创剧本")],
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

    def produce(self, spec, llm, embedder, trace=None,
                audit_out: dict | None = None) -> list:
        self.calls.append({"task_id": spec.task_id, "asset_id": spec.asset_id,
                           "run_id": spec.run_id})
        if self._gate is not None:
            self._gate.wait(10)
        if self._fail_all or spec.asset_id in self._fail_tts:
            raise RuntimeError(f"注入失败：{spec.asset_id}")
        if audit_out is not None and self.audit_on_produce:
            audit_out["directories"] = [{
                "dir_id": item["dir_id"], "dir_name": item["dir_name"],
                "task_type": "summary", "tool_rounds": [],
                "tool_round_count": 0, "queries": [], "hit_count": 0,
                "elapsed_ms": 5, "skipped_reason": "", "dir_error": "",
                "dropped": [], "tags": [],
                "ai_queries": [f"《{item['dir_name']}》AI 查询"],
                "search_error": "AI Search 失败: 模拟额度不足",
                "second_hop": {"queries": ["补查词"], "query_count": 1,
                               "hit_count": 1,
                               "hits": [{"title": "二跳命中", "url": "https://t.test/2",
                                         "text": "二跳正文"}],
                               "search_error": "", "refined": True},
            } for item in _AUDIT_DIRS]
        return list(self.canned.get(spec.asset_id,
                                    self.canned.get("*", [])))


# ---------------------------------------------------------------- 服务夹具

@pytest.fixture
def websearch_setup(tmp_path, root, engine, monkeypatch):
    """联网搜索评测服务工厂：文件 DB + 联网夹具标签库 + 临时输出根 +
    fake producer 注入。

    monkeypatch `websearch_service.WebSearchProducer` 名字：服务模块
    start 内 `WebSearchProducer(settings=run_settings)` 构造被替换为返回
    fake 的工厂（替身构造器收 keyword-only settings 兼容该调用形态）。
    teardown 统一等 worker 收尾再解绑库引擎——不让 daemon 线程碰已
    dispose 的引擎。
    """
    bind_engine(engine)
    write_library(library_root(), dirs=_WS_DIRS, tags=_WS_TAGS)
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
    """轮询 get() 至终态，并等 worker 收尾完成（run_id 从活跃集合摘除）。

    终态≠收尾完成：注册表先翻终态，落盘与活跃集合摘除在其后（worker
    的写序，见 service._worker 的 finally 块）——取消后 worker 还要收尾
    在途片，删除守卫查活跃集合；并行压测下不等摘除就读盘会竞态。
    超时 fail 不静默。
    """
    deadline = time.monotonic() + timeout
    state = None
    while time.monotonic() < deadline:
        state = service.get(run_id)
        if state is not None and state.status != "running":
            break
        time.sleep(0.01)
    else:
        pytest.fail(f"run {run_id} 未在 {timeout}s 内到达终态")
    while run_id in service.active_run_ids():
        if time.monotonic() >= deadline:
            pytest.fail(f"run {run_id} 终态后未在 {timeout}s 内收尾")
        time.sleep(0.01)
    return state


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
        svc.start("nope", {"mode": "all"}, library=try_load_library())
    with pytest.raises(EvalValidationError, match="选片"):
        svc.start("websearch", {"mode": "custom", "ids": []},
                  library=try_load_library())
    with pytest.raises(EvalValidationError, match="concurrency"):
        svc.start("websearch", {"mode": "all"}, library=try_load_library(),
                  concurrency=0)
    assert svc.active_run_ids() == ()


def test_start_rejects_two_tools_for_fixed(websearch_setup):
    """固定调用策略只允许一个工具：两个工具 → EvalValidationError。"""
    from tagplatform.services.generation.base import GenerationPolicy

    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError,
                       match="固定调用策略只能选择一个工具"):
        svc.start("websearch", {"mode": "all"}, library=try_load_library(),
                  policy=GenerationPolicy(websearch_strategy="fixed",
                                          search_tools=["bocha", "baidu"]))
    assert svc.active_run_ids() == ()


def test_start_rejects_douban_for_fixed(websearch_setup):
    """douban 不在固定调用策略的工具词表 → EvalValidationError。"""
    from tagplatform.services.generation.base import GenerationPolicy

    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError, match="不能用于固定调用策略"):
        svc.start("websearch", {"mode": "all"}, library=try_load_library(),
                  policy=GenerationPolicy(websearch_strategy="fixed",
                                          search_tools=["douban"]))
    assert svc.active_run_ids() == ()


def test_start_rejects_empty_tools_for_multi_turn(websearch_setup):
    """多轮调用策略显式传空工具列表 → EvalValidationError（None=默认集
    合法，空列表是显式拒绝）。"""
    from tagplatform.services.generation.base import GenerationPolicy

    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError,
                       match="多轮调用策略至少选择一个工具"):
        svc.start("websearch", {"mode": "all"}, library=try_load_library(),
                  policy=GenerationPolicy(websearch_strategy="multi_turn",
                                          search_tools=[]))
    assert svc.active_run_ids() == ()


# ---------------------------------------------------------------- 三路径输入（数据层重构 Task 10）


def test_start_requires_explicit_library(websearch_setup):
    """评测链零 DB：起跑库必须显式传入，缺省不再回落 DB（零 DB 红线）。"""
    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError, match="标签库未就绪"):
        svc.start("websearch", {"mode": "all"})
    assert svc.active_run_ids() == ()


def test_start_uses_passed_library_not_db(websearch_setup):
    """库快照来自显式传入（xlsx 桥接），与 DB 当前库无关：DB 换空标签库
    起跑照常——meta 的 library 口径是传入库（联网夹具三标签）。"""
    write_library(library_root(), dirs=_WS_DIRS, tags=[])
    svc, _ = websearch_setup()
    run_id = svc.start("websearch", {"mode": "all"},
                       library=_eval_library(dirs=_WS_DIRS, tags=_WS_TAGS),
                       wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["library"]["n_tags"] == 3  # 传入库口径（联网夹具三标签）


def test_start_explicit_gt_path(websearch_setup, tmp_path):
    """显式 gt 文件路径：影片清单按该文件算（root 之外的 gt 照跑）。"""
    svc, _ = websearch_setup()
    gt = tmp_path / "websearch-gt.csv"
    gt.write_text("movieId,dirName,tagName\ntt0000001,素材来源,小说改编\n",
                  encoding="utf-8")
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(),
                       gt_path=str(gt), wait=True)
    state = svc.get(run_id)
    assert state.status == "succeeded" and state.total == 1


def test_start_explicit_gt_path_missing_file(websearch_setup, tmp_path):
    """显式 gt 路径文件不存在 → EvalValidationError（带路径）。"""
    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError, match="gt 数据不存在"):
        svc.start("websearch", {"mode": "all"}, library=try_load_library(),
                  gt_path=str(tmp_path / "nope.csv"))
    assert svc.active_run_ids() == ()


def test_start_dataset_root_request_field(websearch_setup, root, root6):
    """dataset_root 起跑参数（第三覆盖入口）：请求根优先于服务生效根。"""
    svc, _ = websearch_setup()
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(),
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
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(),
                       dataset_root=root,
                       library_xlsx_path=str(xlsx), library_xlsx_md5=md5,
                       wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["library"]["xlsx_path"] == str(xlsx)
    assert meta["library"]["xlsx_md5"] == md5
    assert meta["dataset_root"] == root

    # 缺省形态：不传 xlsx 时键不出现（保持旧形态，非 None 占位）
    run_id2 = svc.start("websearch", {"mode": "all"},
                        library=try_load_library(),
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
        svc.start("websearch", {"mode": "all"}, library=try_load_library())
    assert svc.active_run_ids() == ()


def test_start_rejects_unknown_directory_in_gt(websearch_setup, root):
    """真值目录名不在库的 dir_online 集合 → 阻断起跑（产出与真值对不上）。"""
    (Path(root) / "gt" / "websearch.csv").write_text(  # 覆盖夹具真值
        "movieId,dirName,tagName\ntt0000001,不存在的目录,某标签\n",
        encoding="utf-8")
    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError,
                       match="不存在的联网目录：不存在的目录"):
        svc.start("websearch", {"mode": "all"}, library=try_load_library())
    assert svc.active_run_ids() == ()


def test_start_rejects_closed_format_gt(websearch_setup):
    """闭环格式 gt（movieId,tagId,relevance 表头）→ 不是联网评测真值文件。"""
    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError, match="不是联网评测真值文件"):
        svc.start("emotion", {"mode": "all"}, library=try_load_library())
    assert svc.active_run_ids() == ()


def test_start_records_mismatched_fixed_value_names(websearch_setup, root):
    """固定值目录（素材来源，全 val_fixed）下不在标签清单里的真值名称
    记入 meta["gt"]["mismatched"]；泛化值目录（奖项）不校验清单。"""
    (Path(root) / "gt" / "websearch.csv").write_text(
        "movieId,dirName,tagName\n"
        "tt0000001,素材来源,不在清单的来源\n"
        "tt0000001,获奖情况/荣誉,清单之外的奖项名称\n",
        encoding="utf-8")
    svc, _ = websearch_setup()
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["gt"]["mismatched"] == [{"dir_name": "素材来源",
                                         "tag_name": "不在清单的来源"}]


# ---------------------------------------------------------------- 干跑主流程

def test_run_completes_writes_directory_rows_and_metrics(websearch_setup):
    """跑完写盘六件（+ 运行中 live.json）；结果行按目录分组（审计序）、
    meta 带新格式真值快照与流程口径、报告按目录出指标——tt0000002 的
    奖项行届次 20/21 与真值不一致不命中，列表级 recall =
    (1+0+1+1)/4 = 0.75。"""
    svc, fake = websearch_setup()
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(),
                       library_xlsx_path="x.xlsx", wait=True)
    assert svc.get(run_id).status == "succeeded"
    d = _run_dir(svc, run_id)
    assert (d / "meta.json").exists()
    assert (d / "progress.jsonl").exists()
    assert (d / "raw_results.json").exists()
    assert (d / "report.json").exists()
    assert (d / "report.md").exists()
    assert (d / "metrics.csv").exists()
    assert (d / "live.json").exists()

    rows = _raw_rows(svc, run_id)
    assert len(rows) == 2 and all(r["ok"] for r in rows)
    movie1 = next(r for r in rows if r["tt"] == "tt0000001")
    # raw 行契约（websearch：无 review/audit 键）：目录条目以审计序（库序）
    assert set(movie1) == {"tt", "title", "ok", "error", "elapsed_ms",
                           "directories"}
    assert movie1["title"] == "A Movie" and movie1["error"] is None
    assert [entry["dir_name"] for entry in movie1["directories"]] == \
        ["获奖情况/荣誉", "素材来源"]
    award = movie1["directories"][0]
    assert award["dir_id"] == "dir_ws_award"
    assert award["tool_rounds"] == [] and award["tool_round_count"] == 0
    assert award["queries"] == []
    assert award["hit_count"] == 0 and award["elapsed_ms"] == 5
    assert award["note"] == "" and award["dropped"] == []
    # 双发审计键透传（ai_queries/search_error/second_hop 原样进 raw 行）
    assert award["ai_queries"] == ["《获奖情况/荣誉》AI 查询"]
    assert award["search_error"] == "AI Search 失败: 模拟额度不足"
    assert award["second_hop"]["refined"] is True
    assert award["second_hop"]["queries"] == ["补查词"]
    (tag,) = award["tags"]
    assert tag == {"tag_id": "g1",
                   "tag_name": "第33届中国电影金鸡奖最佳故事片奖",
                   "tag_type": "val_generalized", "origin": "catalog",
                   "reason": "检索到的获奖条目",
                   "evidence": [
                       {"description": "《A Movie》— 第1条检索摘要",
                        "url": "https://example.test/source-1"},
                       {"description": "《A Movie》— 第2条检索摘要",
                        "url": None}]}
    source = movie1["directories"][1]
    assert source["dir_id"] == "dir_ws_source"
    assert [t["tag_name"] for t in source["tags"]] == ["小说改编"]

    # 报告：样本 + 总体三键 + 目录指标 + 漏斗
    report = json.loads((d / "report.json").read_text(encoding="utf-8"))
    assert report["schema_version"] == 3
    assert report["sample_accounting"] == {"total": 2, "ok": 2, "failed": 0}
    assert report["summary"]["recall"] == pytest.approx(0.75)
    award_dir = next(x for x in report["directories"]
                     if x["dir_name"] == "获奖情况/荣誉")
    assert (award_dir["n_movies"], award_dir["precision"],
            award_dir["recall"], award_dir["f1"]) == (2, 0.5, 0.5, 0.5)
    source_dir = next(x for x in report["directories"]
                      if x["dir_name"] == "素材来源")
    assert (source_dir["n_movies"], source_dir["precision"],
            source_dir["recall"], source_dir["f1"]) == (2, 1.0, 1.0, 1.0)
    assert report["funnel"] == {"raw": 4, "tag_valid": 4, "kept": 4}
    assert report["dropped"] == []
    assert report["banner"] == []
    # 单片行的目录条目带比对八键（命中取真值原名）+ 双发审计键透传
    mrow1 = next(m for m in report["movies"] if m["tt"] == "tt0000001")
    award_row = next(x for x in mrow1["directories"]
                     if x["dir_name"] == "获奖情况/荣誉")
    assert award_row["n_gt"] == 1 and award_row["n_produced"] == 1
    assert award_row["hits"] == ["第33届中国电影金鸡奖最佳故事片奖"]
    assert award_row["missed"] == [] and award_row["false_positives"] == []
    assert award_row["precision"] == pytest.approx(1.0)
    assert award_row["ai_queries"] == ["《获奖情况/荣誉》AI 查询"]
    assert award_row["search_error"] == "AI Search 失败: 模拟额度不足"
    assert award_row["second_hop"]["hit_count"] == 1
    md = (d / "report.md").read_text(encoding="utf-8")
    assert "## 目录指标" in md
    assert "第33届中国电影金鸡奖最佳故事片奖" in md

    # 增量进度：每片一行，键含每目录产出数与被过滤数
    entries = _progress_entries(svc, run_id)
    assert len(entries) == 2
    assert all({"tt", "ok", "directories", "elapsed_ms"} <= set(e)
               for e in entries)
    assert all(entry["n_tags"] == 1 and entry["n_dropped"] == 0
               for e in entries for entry in e["directories"])

    # meta 口径快照（新格式真值 + 策略/工具按 policy 取，不读 producer 类属性）
    meta = _read_meta(svc, run_id)
    assert meta["dataset"]["id"] == "websearch"
    assert meta["prompt"] == {"mode": "websearch", "version": "websearch-multi-turn",
                              "strategy": "multi_turn",
                              "tools": ["bocha", "douban"]}
    assert meta["gt"]["directories"] == ["获奖情况/荣誉", "素材来源"]
    assert meta["gt"]["tags"]["tt0000001"] == {
        "获奖情况/荣誉": ["第33届中国电影金鸡奖最佳故事片奖"],
        "素材来源": ["小说改编"]}
    assert meta["gt"]["tags"]["tt0000002"] == {
        "获奖情况/荣誉": ["第20届模拟金鸡奖最佳导演奖"],
        "素材来源": ["原创剧本"]}
    # 真值文件按夹具全量落 6 片（tt0000003–6 无内容不进 usable），
    # 快照 = 文件全量
    assert set(meta["gt"]["tags"]) == {f"tt000000{i}" for i in range(1, 7)}
    assert meta["gt"]["mismatched"] == []
    assert meta["llm_model"] == "mock-1" and meta["embedding_model"] == "mock"
    assert meta["movies"] == {"mode": "all", "ids": ["tt0000001", "tt0000002"]}
    assert meta["concurrency"] == DEFAULT_CONCURRENCY
    assert (meta["status"], meta["done"], meta["total"],
            meta["failed"]) == ("succeeded", 2, 2, 0)
    assert meta["policy"]["websearch_strategy"] == "multi_turn"
    assert meta["policy"]["search_tools"] is None

    # producer 收到正确的 task/run_id 形态（无 session 形参——Task 4）
    assert {c["asset_id"] for c in fake.calls} == {"tt0000001", "tt0000002"}
    call = next(c for c in fake.calls if c["asset_id"] == "tt0000001")
    assert call["task_id"] == "tt0000001"
    assert call["run_id"] == f"{run_id}:tt0000001"

    # 报告直调口径：raw 行回构 + meta 快照 → 同一指标（与盘上报告一致）
    rebuilt = assemble_websearch_report(
        [WebSearchMovieResult(**r) for r in rows],
        {**meta, "status": "succeeded"}, gt=meta["gt"])
    assert rebuilt["summary"]["recall"] == pytest.approx(0.75)


def test_run_movie_groups_tags_without_audit_entry(websearch_setup):
    """审计里没有目录条目时，标签仍按自身 dir_id 归组（Review Focus）。"""
    fake = FakeWebSearchProducer(
        canned={"*": [_hit("s1", "小说改编", dir_id="dir_ws_source")]})
    fake.audit_on_produce = False
    svc, _ = websearch_setup(producer=fake)
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), wait=True)
    row = _raw_rows(svc, run_id)[0]
    assert [d["dir_name"] for d in row["directories"]] == ["素材来源"]


class _EarlyReturnProducer(FakeWebSearchProducer):
    """producer 提前返回替身：零产出、audit 只有资产级 skipped_reason
    （无目录条目）——镜像真 producer 片名为空等早退路径的审计形态。"""

    def produce(self, spec, llm, embedder, trace=None,
                audit_out: dict | None = None) -> list:
        self.calls.append({"task_id": spec.task_id, "asset_id": spec.asset_id,
                           "run_id": spec.run_id})
        if audit_out is not None:
            audit_out["skipped_reason"] = "资产片名为空，无法检索"
        return []


def test_zero_output_movie_synthesizes_empty_directory_entries(websearch_setup):
    """ok 片零产出且无目录条目（producer 提前返回）→ 逐目录合成零产出条目
    （F2）：raw 行每真值目录一条、tags 空、note 取资产级 skipped_reason；
    报告把该片真值计为漏检——真值非空目录召回 0.0、精确率 None，目录召回
    不再虚高（设计口径「真值非空而产出为空 → 精确率记空、召回率 0」）。"""
    svc, _ = websearch_setup(producer=_EarlyReturnProducer())
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), wait=True)
    assert svc.get(run_id).status == "succeeded"
    rows = _raw_rows(svc, run_id)
    assert len(rows) == 2 and all(r["ok"] for r in rows)
    movie1 = next(r for r in rows if r["tt"] == "tt0000001")
    # 每个真值目录一条零产出条目（真值快照序 = 库序），形状与正常条目一致
    assert [entry["dir_name"] for entry in movie1["directories"]] == \
        ["获奖情况/荣誉", "素材来源"]
    for entry in movie1["directories"]:
        assert entry["tags"] == [] and entry["dropped"] == []
        assert entry["queries"] is None and entry["hit_count"] is None
        assert entry["note"] == "资产片名为空，无法检索"
        assert entry["dir_id"] in ("dir_ws_award", "dir_ws_source")
        # 双发审计键与固定调用正常条目一致：合成条目不带（未检索过）
        assert "ai_queries" not in entry and "search_error" not in entry
        assert "second_hop" not in entry

    # 报告：真值非空目录下该片 P=None / R=0.0（不虚高）
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    mrow = next(m for m in report["movies"] if m["tt"] == "tt0000001")
    assert len(mrow["directories"]) == 2
    for entry in mrow["directories"]:
        assert (entry["precision"], entry["recall"]) == (None, 0.0)
        assert entry["n_gt"] == 1 and entry["n_produced"] == 0
        assert entry["missed"] == [("第33届中国电影金鸡奖最佳故事片奖"
                                    if entry["dir_name"] == "获奖情况/荣誉"
                                    else "小说改编")]
    award_dir = next(x for x in report["directories"]
                     if x["dir_name"] == "获奖情况/荣誉")
    assert (award_dir["n_movies"], award_dir["recall"]) == (2, 0.0)
    assert award_dir["precision"] is None
    assert report["summary"]["recall"] == 0.0


def test_zero_output_fixed_run_has_no_flow_keys(websearch_setup):
    """固定调用 run 的合成零产出条目不带多轮专属键——漏斗按 tool_rounds
    键判口径，不得被合成条目误开（固定调用行为不变）。"""
    from tagplatform.services.generation.base import GenerationPolicy

    svc, _ = websearch_setup(producer=_EarlyReturnProducer())
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(),
                       policy=GenerationPolicy(websearch_strategy="fixed"),
                       wait=True)
    row = _raw_rows(svc, run_id)[0]
    assert [entry["dir_name"] for entry in row["directories"]] == \
        ["获奖情况/荣誉", "素材来源"]
    assert all("keyword_source" not in entry and "elapsed_ms" not in entry
               for entry in row["directories"])
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["funnel"] is None


def test_zero_output_multi_turn_run_synthesizes_agent_keys(websearch_setup):
    """多轮调用 run 的合成零产出条目带智能体专属键（tool_rounds 空、
    tool_round_count 0、elapsed_ms None）——漏斗按 tool_rounds 键判口径
    能开。"""
    svc, _ = websearch_setup(producer=_EarlyReturnProducer())
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), wait=True)
    row = _raw_rows(svc, run_id)[0]
    for entry in row["directories"]:
        assert entry["tool_rounds"] == [] and entry["tool_round_count"] == 0
        assert entry["elapsed_ms"] is None
        assert "keyword_source" not in entry and "keywords" not in entry
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["funnel"] is not None


# ---------------------------------------------------------------- 熔断

def test_produce_fuse_aborts(websearch_setup, root6):
    """produce 熔断：完成序连续 5 片失败 → aborted，余量片从未进池（并发 1）。"""
    svc, fake = websearch_setup(
        producer=FakeWebSearchProducer(fail_all=True), dataset_root=root6)
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(),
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
    # 失败片报告口径：directories 清空（半截产出不可信）
    rows = _raw_rows(svc, run_id)
    assert all(r["directories"] == [] for r in rows)
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["sample_accounting"]["failed"] == ABORT_CONSECUTIVE
    # aborted → 部分运行 banner
    assert any("部分" in line for line in report["banner"])


def test_partial_movie_failure_does_not_abort(websearch_setup):
    """单片失败不熔断（连续 <5）：run 照常 succeeded，该片 directories 空。"""
    svc, _ = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), wait=True)
    state = svc.get(run_id)
    assert state.status == "succeeded"
    assert (state.done, state.total, state.failed) == (2, 2, 1)
    rows = _raw_rows(svc, run_id)
    row2 = next(r for r in rows if r["tt"] == "tt0000002")
    assert row2["ok"] is False and row2["directories"] == []
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    # 2 片 1 失败 = 50% > 10% → 小样本警示
    assert any("小样本" in line for line in report["banner"])
    # 失败片不进目录分母（None≠0）：来源目录只有 tt0000001 参与
    source_dir = next(x for x in report["directories"]
                      if x["dir_name"] == "素材来源")
    assert source_dir["n_movies"] == 1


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
            svc.start("websearch", {"mode": "all"},
                      library=try_load_library())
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
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library())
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
    r1 = svc.start("websearch", {"mode": "all"}, library=try_load_library())
    try:
        with pytest.raises(RunBusyError) as exc:
            svc.start("websearch", {"mode": "all"},
                      library=try_load_library())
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
    r1 = svc.start("websearch", {"mode": "all"}, library=try_load_library())
    r2 = svc.start("websearch", {"mode": "all"}, library=try_load_library())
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
    r1 = svc.start("websearch", {"mode": "all"}, library=try_load_library())
    _await_terminal(svc, r1)
    _drain_active(svc)
    assert svc.active_run_ids() == ()
    r2 = svc.start("websearch", {"mode": "all"}, library=try_load_library())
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
    r1 = svc.start("websearch", {"mode": "all"}, library=try_load_library())
    r2 = None  # raises 校验失败（DID NOT RAISE）时未绑定——守卫清理不掩蔽诊断
    try:
        with pytest.raises(RunBusyError):  # 自有 1 + 对端 1 = 2 达上限
            svc.start("websearch", {"mode": "all"},
                      library=try_load_library())
        svc.busy_probe = lambda: ()  # 对端空闲（空 tuple）：未达上限可起
        r2 = svc.start("websearch", {"mode": "all"},
                       library=try_load_library())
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
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library())
    try:
        assert svc.active_run_ids() == (run_id,)
        with pytest.raises(RunBusyError, match="已达上限"):
            svc.start("websearch", {"mode": "all"},
                      library=try_load_library())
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
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), wait=True)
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
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), concurrency=1)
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
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), concurrency=1)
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
    """history 指标三键由 _read_websearch_summary 读 report.json；磁盘
    running 残留不在注册表 → interrupted、无报告 → 三键 None。"""
    svc, _ = websearch_setup()
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), wait=True)
    _drain_active(svc)
    out = Path(svc.settings.websearch_eval_output_root)
    # run-ghost：meta 残留 running 且不在进程内注册表 → interrupted
    ghost = out / "run-ghost"
    ghost.mkdir()
    (ghost / "meta.json").write_text(json.dumps({
        "run_id": "run-ghost", "status": "running", "done": 1, "total": 3,
        "failed": 0, "started_at": "2026-12-04T10:00:00+00:00",
        "dataset": {"id": "websearch"}}, ensure_ascii=False),
        encoding="utf-8")

    rows = svc.history()
    by_id = {r["run_id"]: r for r in rows}
    mine = by_id[run_id]
    assert mine["status"] == "succeeded"
    assert mine["finished_at"] is not None
    assert mine["dataset_id"] == "websearch"
    # 指标三键：tt0000002 的奖项行届次 20/21 不命中 → 4 组合 3 命中
    assert mine["precision"] == pytest.approx(0.75)
    assert mine["recall"] == pytest.approx(0.75)
    assert mine["f1"] == pytest.approx(0.75)
    assert by_id["run-ghost"]["status"] == "interrupted"
    three = ("precision", "recall", "f1")
    assert all(by_id["run-ghost"][k] is None for k in three)
    # started_at 降序
    started = [r["started_at"] or "" for r in rows]
    assert started == sorted(started, reverse=True)


def test_history_empty_when_root_missing(tmp_path):
    """输出根不存在 → []（宁缺勿崩）。"""
    svc = WebSearchEvalService(MOCK_LLM, MOCK_EMBEDDER, Settings(
        output_root=str(tmp_path / "no-such-root")))
    assert svc.history() == []


def test_policy_search_tools_flow_to_meta_and_calibre(websearch_setup):
    """policy.search_tools 覆盖进 meta 留痕与报告 calibre 的 tools
    join 串（固定调用单工具：bocha → baidu）。"""
    from tagplatform.services.generation.base import GenerationPolicy

    svc, _ = websearch_setup()
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(),
                       wait=True, policy=GenerationPolicy(
                           websearch_strategy="fixed",
                           search_tools=["baidu"]))
    meta = _read_meta(svc, run_id)
    assert meta["policy"]["websearch_strategy"] == "fixed"
    assert meta["policy"]["search_tools"] == ["baidu"]
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                       .read_text(encoding="utf-8"))
    assert report["calibre"]["strategy"] == "fixed"
    assert report["calibre"]["tools"] == "baidu"


def test_policy_multi_tools_flow_to_meta_and_calibre(websearch_setup):
    """多轮调用多工具：policy.search_tools 列表落 meta 留痕，报告
    calibre 的 tools 归一为 join 串（如「bocha、baidu」）。"""
    from tagplatform.services.generation.base import GenerationPolicy

    svc, _ = websearch_setup()
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(),
                       wait=True, policy=GenerationPolicy(
                           search_tools=["bocha", "baidu"]))
    meta = _read_meta(svc, run_id)
    assert meta["policy"]["search_tools"] == ["bocha", "baidu"]
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                       .read_text(encoding="utf-8"))
    assert report["calibre"]["strategy"] == "multi_turn"
    assert report["calibre"]["tools"] == "bocha、baidu"


def test_fixed_strategy_run_meta_prompt(websearch_setup):
    """固定调用起跑：meta["prompt"] 记 websearch-fixed / strategy=fixed。"""
    from tagplatform.services.generation.base import GenerationPolicy

    svc, _ = websearch_setup()
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), wait=True,
                       policy=GenerationPolicy(websearch_strategy="fixed"))
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["prompt"]["version"] == "websearch-fixed"
    assert meta["prompt"]["strategy"] == "fixed"
    assert meta["prompt"]["tools"] == ["bocha"]


def test_run_completes_multi_turn_meta_prompt(websearch_setup):
    """多轮调用缺省起跑：meta["prompt"] 记 websearch-multi-turn /
    strategy=multi_turn + 实际使用的默认工具列表；报告 calibre 策略/工具
    行同口径。"""
    svc, fake = websearch_setup()
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), wait=True)
    meta = _read_meta(svc, run_id)
    assert meta["prompt"] == {"mode": "websearch", "version": "websearch-multi-turn",
                              "strategy": "multi_turn",
                              "tools": ["bocha", "douban"]}
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["calibre"]["strategy"] == "multi_turn"
    assert report["calibre"]["tools"] == "bocha、douban"
    assert set(report["calibre"]) == {"llm_model", "embedding_model",
                                      "prompt_version", "strategy", "tools",
                                      "library_version", "dataset_id"}
    md = (_run_dir(svc, run_id) / "report.md").read_text(encoding="utf-8")
    assert "策略：多轮调用（模型自主调用工具）" in md
    assert "工具：bocha、douban" in md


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
    return service.start("websearch", {"mode": "all"},
                         library=try_load_library(),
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
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), wait=True)
    with pytest.raises(EvalValidationError, match="无起跑指纹"):
        svc.retry(run_id)


def test_retry_guard_policy_saved_before_rename(websearch_setup, tmp_path):
    """改名期 run（retry 特性已在、必有指纹）：策略含旧字段 → 入场即拒。"""
    svc, _ = websearch_setup()
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    meta_path = _run_dir(svc, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["policy"] = {
        **{k: v for k, v in meta["policy"].items()
           if k not in ("websearch_strategy", "search_tools")},
        "websearch_flow": "agent", "search_provider": "bocha"}
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(EvalValidationError, match="策略字段改名之前"):
        svc.retry(run_id)


def test_retry_guard_no_policy_key_hits_fingerprint(websearch_setup):
    """无 policy 键的 meta（早于策略字段的 run）→ 指纹守卫 400，不是 KeyError。"""
    svc, _ = websearch_setup()
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(), wait=True)
    meta_path = _run_dir(svc, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.pop("policy")
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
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
    assert any(t["tag_name"] == "原创剧本"
               for entry in saved["directories"]
               for t in entry["tags"])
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
    """websearch 特有：gt 快照从 meta 重建——结转片的目录比对逐字不变
    （参照没漂），救回片行出现（指标随救回重算是正确行为）。"""
    svc, fake = websearch_setup(producer=FakeWebSearchProducer(
        fail_tts={"tt0000002"}))
    run_id = _retry_start_ws(svc, tmp_path, wait=True)
    before = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    fake._fail_tts.clear()
    svc.retry(run_id, wait=True)
    after = json.loads((_run_dir(svc, run_id) / "report.json")
                       .read_text(encoding="utf-8"))
    before_dirs = next(m for m in before["movies"]
                       if m["tt"] == "tt0000001")["directories"]
    after_dirs = next(m for m in after["movies"]
                      if m["tt"] == "tt0000001")["directories"]
    assert after_dirs == before_dirs  # gt 参照重建无漂移（比对八键逐字同）
    assert {m["tt"] for m in after["movies"]} == {"tt0000001", "tt0000002"}
    before_hits = sum(len(e["hits"]) for m in before["movies"]
                      if m["ok"] for e in m["directories"])
    after_hits = sum(len(e["hits"]) for m in after["movies"]
                     if m["ok"] for e in m["directories"])
    assert after_hits == before_hits + 1  # 救回片新增素材来源命中


def test_retry_total_from_source(websearch_setup, root6, tmp_path):
    """aborted 余量补齐：终态 total = 源 run total（非重试集大小），
    done 到全量。"""
    svc, fake = websearch_setup(producer=FakeWebSearchProducer(fail_all=True),
                                dataset_root=root6)
    xlsx, md5 = _guard_xlsx_ws(tmp_path)
    run_id = svc.start("websearch", {"mode": "all"},
                       library=try_load_library(),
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
