"""open_eval 单测：OpenEvalService 干跑运行器的口径钉死（Task 4）。

夹具镜像 tests/test_closed_eval.py（迷你 MovieTags 数据集 + 文件 DB + 迷你
评测标签库），runner 契约测试不跑真管线：monkeypatch
`open_service.load_assembly_context` 把 producer 换成 FakeOpenProducer
（canned ProducedTag + 镜像真管线的审计落盘契约），管线行为已有
test_generation_open.py 覆盖；评审层同样用替身（_ReviewOkStub /
_ReviewFailStub）替换 `svc._review_client`——make_review_client 的
选择逻辑已有 test_eval_open_review.py 覆盖。

钉死口径：

1. 跑完写盘六件 + audit/（meta.json / progress.jsonl / raw_results.json /
   report.json / report.md / metrics.csv / audit/<tt>.json）——Task 5
   接线后 _write_artifacts 末尾组装报告三件套（组装口径归
   test_eval_open_report.py）；
2. FakeOpenProducer 收到 run 级 settings 副本（modalities / audit 目录
   生效；produce 协议无 session 形参——Task 4，池饿死纪律由结构保证）；
3. 评审失败契约（spec §6）：产出完整保留、行 review=None、review_error
   落 raw、不计入 produce 失败（failed=0）；
4. 双熔断各自触发：produce 连败 ≥ABORT_CONSECUTIVE 与评审连败
   ≥ABORT_REVIEW_CONSECUTIVE 互相独立（ok=True 且 review_error 才计
   评审连败；produce 失败片不计评审连败）；
5. 跨服务合计两个方向（closed 活跃计入 open 的 cap 拒绝，反之亦然——
   互斥语义退役为 eval_max_active_runs 全形态合计，cap 准入 + 多活跃
   run 并行 + 终态清场 + rereview 并入同一口径）；
6. 起跑使用生产模态配置，配置含未知模态时拒绝；
7. 无 gt 依赖：库标签与历史 gt 无交集也照常起跑（开放评测没有排序
   真值任务，θ/集合准确率口径已移除）；
8. delete 路径守卫（`.`/嵌套段/越界按不存在，绝不 rmtree 输出根）；
9. review calibre（model / same_model / prompt_version）进 meta；
10. history 五摘要键（pass_rate / new_pass / hit_pass / new_ratio /
    three_high）由 open_report._read_open_summary 读 report.json；
    报告组装的专测在 test_eval_open_report.py。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import text

from conftest import MOCK_EMBEDDER, MOCK_LLM
from tagplatform.capabilities.prompts.open_review import REVIEW_PROMPT_VERSION
from tagplatform.services.eval import open_service
from tagplatform.services.eval.open_service import (
    ABORT_CONSECUTIVE,
    ABORT_REVIEW_CONSECUTIVE,
    DEFAULT_CONCURRENCY,
    RETRY_PER_MOVIE,
    EvalValidationError,
    OpenEvalService,
    RunActiveError,
    RunBusyError,
)
from tagplatform.services.eval.service import (
    ClosedEvalService,
    RunBusyError as ClosedRunBusyError,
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

    eng = create_engine_for(str(tmp_path / "open-eval.db"))
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


# 评测迷你标签库：gt 标签 t1/t2/t7/t9 全部入库（交集非空），挂 content
# 级目录（closed 款已收编 tests.eval_fixture；本地这份仅 description
# 文案不同，为开放评测变体）
_EVAL_DIRS = [
    {"dir_id": "dir_eval", "parent_id": None, "level": 1, "dir_name": "评测标签",
     "dir_type": "dir_static", "applicable_scope": "content",
     "description": "开放评测单测用迷你目录", "aliases": []},
]


# ---------------------------------------------------------------- 替身

def _hit(tag_id: str, name: str = "命中标签", reason: str | None = None) -> ProducedTag:
    """库内命中行（origin=catalog，tag_id 非空）——干跑产出的 canned 形。"""
    return ProducedTag(
        origin="catalog", tag_id=tag_id, tag_name=name, candidate_type=None,
        candidate_description=None, relevance_score=0.9, confidence=0.8,
        evidence=[Evidence(scene_id="scene_001", start_ms=0, end_ms=60000,
                           description="开场证据")], level="film", generation_reason=reason)


def _new_word(name: str, desc: str = "测试新词通用释义", *,
              reason: str | None = None) -> ProducedTag:
    """新词行（origin=generated，tag_id=None）。"""
    return ProducedTag(
        origin="generated", tag_id=None, tag_name=name,
        candidate_type="val_fixed", candidate_description=desc,
        relevance_score=0.7, confidence=0.6,
        evidence=[Evidence(scene_id="scene_001", start_ms=0, end_ms=60000,
                           description="开场证据")], level="film", dir_id="dir_eval",
        generation_reason=reason)


class FakeOpenProducer:
    """OpenTagProducer 替身：canned 产出 + 调用记录 + 审计落盘契约镜像。

    - 记录每次 produce 的 (task_id, asset_id, run_id, settings,
      report_dir)，供断言 run 级 settings 副本与审计目录重定向；
    - `gate` 非空时 produce 阻塞其上（busy/取消用例的时间窗）；
    - `fail_all` / `fail_tts` 注入 produce 失败（熔断用例，每次尝试都抛）；
    - 成功路径镜像真管线的审计契约：report_dir/<task_id>.json——runner 的
      职责是把 report_dir 重定向进 run 目录（Task 2 参数化），替身落一份
      stub JSON 让「四件写盘」断言可见（审计内容归管线测试管）。
    """

    mode = "open"
    builds_prompt = True
    prompt_version = "mtg-fake-v1"

    # 缺省 canned：tt0000001 = 两命中（t1 交集内带 gt 分 + tX 交集外）+ 一
    # 新词，tt0000002 = 一命中 + 一新词；其余影片（6 片数据集/兜底）各一
    # 命中 + 一新词——评审失败/评审熔断用例够用
    DEFAULT_CANNED = {
        "tt0000001": [_hit("t1", "悬疑", reason="角色的说法彼此矛盾"), _hit("tX", "交集外词"),
                      _new_word("新词甲", reason="开场冲突贯穿后续剧情")],
        "tt0000002": [_hit("t9", "爱情"), _new_word("新词乙")],
        "*": [_hit("t1"), _new_word("兜底新词")],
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

    def produce(self, spec, llm, embedder, judge_client=None,
                settings=None, report_dir=None) -> list[ProducedTag]:
        self.calls.append({"task_id": spec.task_id, "asset_id": spec.asset_id,
                           "run_id": spec.run_id,
                           "settings": settings, "report_dir": report_dir})
        if self._gate is not None:
            self._gate.wait(10)
        if self._fail_all or spec.asset_id in self._fail_tts:
            raise RuntimeError(f"注入失败：{spec.asset_id}")
        tags = self.canned.get(spec.asset_id, self.canned.get("*", []))
        self._write_audit(report_dir, spec.task_id)
        return list(tags)

    @staticmethod
    def _write_audit(report_dir, task_id: str) -> None:
        """镜像 pipeline._write_report 契约：report_dir/<task_id>.json。"""
        target = Path(report_dir)
        target.mkdir(parents=True, exist_ok=True)
        (target / f"{task_id}.json").write_text(
            json.dumps({"task_id": task_id, "stub": True}, ensure_ascii=False),
            encoding="utf-8")


class _ReviewOkStub:
    model = "mock-1"

    """评审替身：回三维分 4/3/3，并引用两处夹具场景。

    返回纯文本（open_review._unwrap 对 str 按成功处理）；多出的 id（超出
    实际行数）由 open_review 按批内 index 出界忽略。`delay` 供取消用例
    拉开片完成间隔。
    """

    def __init__(self, total: int = 48, delay: float = 0.0) -> None:
        self.calls: list[str] = []
        self.labels: list[dict] = []
        self._total = total
        self._delay = delay

    def complete(self, messages, run_id) -> str:
        if self._delay:
            time.sleep(self._delay)
        self.calls.append(run_id)
        labels = json.loads(messages[-1]["content"].rsplit("## 待评估标签\n", 1)[1])
        self.labels.extend(labels)
        reviews = [{"id": label["id"],
                    "relevance": {"score": 4, "reason": "场景有据"},
                    "semantics": {"score": 3, "reason": "名称清晰"},
                    "value_scores": {
                        "presentation": {"score": 3, "reason": "有内容看点"},
                        "search": {"score": 3, "reason": "支持检索"},
                        "recommendation": {"score": 3, "reason": "推荐可用"},
                    },
                    "evidence_scene_ids": ["scene_001", "scene_002"]} for label in labels[:self._total]]
        return json.dumps({"reviews": reviews}, ensure_ascii=False)


class _ReviewFailStub:
    """评审替身：恒抛错（评审失败契约 / 评审熔断用例）。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def complete(self, messages, run_id) -> str:
        self.calls.append(run_id)
        raise RuntimeError("评审端点宕机")


# ---------------------------------------------------------------- 服务夹具

@pytest.fixture
def open_setup(tmp_path, root, engine, monkeypatch):
    """开放评测服务工厂：文件 DB + 迷你评测标签库 + 临时输出根 + fake 装配。

    monkeypatch `open_service.load_assembly_context`：保留真实装配的库加载
    与策略解析（「库就绪」校验路径照真走），仅把 producer 换成本测试的
    FakeOpenProducer。注意同一测试内多次 _make 共享最近注入的 fake（用例
    至多一个跑起来的 open 服务）。teardown 统一等 worker 收尾再解绑库
    引擎——不让 daemon 线程碰已 dispose 的引擎。
    """
    bind_engine(engine)
    write_library(library_root(), dirs=_EVAL_DIRS, tags=_EVAL_TAGS)
    made: list[tuple[OpenEvalService, FakeOpenProducer]] = []
    real_load = open_service.load_assembly_context

    def _make(llm=MOCK_LLM, producer: FakeOpenProducer | None = None,
              dataset_root: str | None = None,
              settings_kwargs: dict | None = None,
              dataset_root_owner=None) -> tuple[OpenEvalService, FakeOpenProducer]:
        fake = producer if producer is not None else FakeOpenProducer()

        def _fake_load(mode, policy_json="", library=None):
            ctx = real_load(mode, policy_json, library=library)
            return replace(ctx, producer=fake)

        monkeypatch.setattr(open_service, "load_assembly_context", _fake_load)
        settings = Settings(
            dataset_root=dataset_root or root,
            output_root=str(tmp_path / "outputs"),
            **(settings_kwargs or {}))
        svc = OpenEvalService(llm, MOCK_EMBEDDER, settings,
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
    return Path(service.settings.open_eval_output_root) / run_id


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

def test_start_validation_order(open_setup):
    """校验序前段：选片非空 → concurrency（失败不占 busy 位）。"""
    svc, _ = open_setup()
    with pytest.raises(EvalValidationError, match="选片"):
        svc.start({"mode": "custom", "ids": []},
                  library=_eval_library())
    with pytest.raises(EvalValidationError, match="concurrency"):
        svc.start({"mode": "all"}, library=_eval_library(),
                  concurrency=0)
    assert svc.active_run_ids() == ()


def test_start_rejects_invalid_production_modalities(open_setup):
    svc, _ = open_setup(settings_kwargs={"mtg_modalities": "script,foo"})
    with pytest.raises(EvalValidationError, match="未知模态"):
        svc.start({"mode": "all"}, library=_eval_library())
    assert svc.active_run_ids() == ()


# ---------------------------------------------------------------- 三路径输入（数据层重构 Task 10）


def test_start_requires_explicit_library(open_setup):
    """评测链零 DB：起跑库必须显式传入，缺省不再回落 DB（零 DB 红线）。"""
    svc, _ = open_setup()
    with pytest.raises(EvalValidationError, match="标签库未就绪"):
        svc.start({"mode": "all"})
    assert svc.active_run_ids() == ()


def test_start_uses_passed_library_not_db(open_setup):
    """库快照来自显式传入（xlsx 桥接），与 DB 当前库无关：DB 换零交集库
    起跑照常（开放评测无 gt 交集校验，meta 的 library 口径是传入库）。"""
    write_library(library_root(), dirs=_EVAL_DIRS, tags=_DISJOINT_TAGS)
    svc, _ = open_setup()
    svc._review_client = _ReviewOkStub()
    run_id = svc.start({"mode": "all"}, library=_eval_library(),
                       wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["library"]["n_tags"] == 4  # 传入库口径（xlsx 四标签）


def test_start_meta_records_guard_package(open_setup, root, tmp_path):
    """起跑守卫包补记（eval-retry 2026-12）：库指纹/dataset_root/policy
    全量/film_reference_tags 留痕——retry 重建与守卫的基线（spec §4.1）。"""
    import hashlib

    from tests.eval_fixture import _eval_xlsx_bytes

    payload = _eval_xlsx_bytes()
    xlsx = tmp_path / "guard-library.xlsx"
    xlsx.write_bytes(payload)
    md5 = hashlib.md5(payload).hexdigest()
    svc, _ = open_setup()
    svc._review_client = _ReviewOkStub()
    run_id = svc.start({"mode": "all"}, library=_eval_library(),
                       dataset_root=root,
                       library_xlsx_path=str(xlsx), library_xlsx_md5=md5,
                       film_reference_tags={"tt0000001": {"d1": ("t1", "t2")}},
                       wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["library"]["xlsx_path"] == str(xlsx)
    assert meta["library"]["xlsx_md5"] == md5
    assert meta["dataset_root"] == root
    # policy 全量 asdict（除 generation_batch）——retry 重建 policy_json 的源
    assert set(meta["policy"]) == {
        "max_tags", "min_confidence", "dir_ids", "allow_new_tags",
        "max_tags_per_dir", "search_provider",
        "web_memes_enabled", "web_memes_provider"}
    assert "generation_batch" not in meta["policy"]
    # film_reference_tags 原样留痕（盘上 JSON 元组 → list）
    assert meta["film_reference_tags"] == {"tt0000001": {"d1": ["t1", "t2"]}}

    # 守卫包缺省形态：不传 xlsx/film 时键不出现（保持旧形态，非 None 占位）
    run_id2 = svc.start({"mode": "all"}, library=_eval_library(),
                        dataset_root=root, wait=True)
    meta2 = _read_meta(svc, run_id2)
    assert "xlsx_path" not in meta2["library"]
    assert "xlsx_md5" not in meta2["library"]
    assert "film_reference_tags" not in meta2


def test_start_dataset_root_request_field(open_setup, root, root6):
    """dataset_root 起跑参数（第三覆盖入口）：请求根优先于服务生效根。"""
    svc, _ = open_setup()
    svc._review_client = _ReviewOkStub()
    run_id = svc.start({"mode": "all"}, library=_eval_library(),
                       dataset_root=root6, wait=True)
    state = svc.get(run_id)
    # root 只有 2 部 usable；root6 有 6 部——总数证明用的是请求根
    assert state.status == "succeeded" and state.total == 6


# ---------------------------------------------------------------- 干跑主流程

def test_run_completes_writes_all_artifacts(open_setup):
    """跑完写盘六件 + audit/：meta / progress / raw / report.json /
    report.md / metrics.csv / audit/<tt>.json（Task 5 接线报告三件套）。"""
    svc, fake = open_setup()
    stub = _ReviewOkStub()
    svc._review_client = stub
    run_id = svc.start({"mode": "all"}, library=_eval_library(), wait=True)
    assert svc.get(run_id).status == "succeeded"
    d = _run_dir(svc, run_id)
    assert (d / "meta.json").exists()
    assert (d / "progress.jsonl").exists()
    assert (d / "raw_results.json").exists()
    assert (d / "audit" / "tt0000001.json").exists()
    assert (d / "audit" / "tt0000002.json").exists()
    # 评审逐批原始响应随片落盘（成功片也留，供诊断端点复盘）
    assert (d / "review" / "tt0000001.json").exists()
    # Task 5 接线：报告三件套与实时快照落盘
    assert (d / "report.json").exists()
    assert (d / "report.md").exists()
    assert (d / "metrics.csv").exists()
    assert (d / "live.json").exists()
    assert json.loads((d / "live.json").read_text(encoding="utf-8"))["summary"]["total_tags"] == 5
    report = json.loads((d / "report.json").read_text(encoding="utf-8"))
    assert report["sample_accounting"] == {
        "total": 2, "ok": 2, "failed": 0, "review_failed": 0}
    # 全量成功、无失败核算超 10%，但夹具未配独立评审端点 → 仅同模警示
    assert any("共享判断偏差" in line for line in report["banner"])
    # 替身审计（{"task_id","stub":True}）无漏斗键 → judge 空聚合
    assert report["judge"]["funnel"] is None
    assert report["judge"]["scores"]["relevance"]["n"] == 0
    assert report["calibre"]["review_same_model"] is True
    assert report["calibre"]["review_config"]["pass_mode"] == "score"
    # 汇总：5 条产出（3+2），新词 2 条；替身评审全过线 → 通过率 1.0
    assert report["summary"]["total_tags"] == 5
    assert report["summary"]["new_words"] == 2
    assert report["summary"]["new_ratio"] == pytest.approx(2 / 5)
    assert report["summary"]["pass_rate"] == pytest.approx(1.0)
    assert (report["summary"]["passed_tags"], report["summary"]["judged_tags"]) == (4, 4)
    assert report["summary"]["metrics"]["relevance"]["average"] == pytest.approx(4.0)
    markdown = (d / "report.md").read_text(encoding="utf-8")
    for explanation in ("程序按共享评分规则判定", "四项评分条件均达标", "无法判断",
                        "场景有据", "名称清晰", "有内容看点", "支持检索", "推荐可用"):
        assert explanation in markdown

    rows = _raw_rows(svc, run_id)
    assert len(rows) == 2 and all(r["ok"] for r in rows)
    row1 = next(r for r in rows if r["tt"] == "tt0000001")
    # raw 行契约（Task 5 组装 open_report 的输入形状）
    assert set(row1) == {"tt", "title", "ok", "error", "hits", "new_words",
                         "review_error", "elapsed_ms"}
    assert row1["title"] == "A Movie" and row1["error"] is None
    assert row1["review_error"] is None
    # 产出二分：命中行 / 新词行（judge_reference 替身审计无判决 → None）
    assert len(row1["hits"]) == 2 and len(row1["new_words"]) == 1
    h1 = next(h for h in row1["hits"] if h["tag_id"] == "t1")
    assert (h1["tag_name"], h1["desc"], h1["dir_id"]) == ("悬疑", "评测夹具标签", "dir_eval")
    assert h1["scene_ids"] == ["scene_001"]
    assert h1["judge_reference"] is None
    assert h1["review"]["pass"] is True
    assert h1["review"]["reason"] == "四项评分条件均达标"
    assert h1["review"]["evidence_scene_ids"] == ["scene_001", "scene_002"]
    assert h1["review"]["relevance"] == {"score": 4, "reason": "场景有据"}
    hx = next(h for h in row1["hits"] if h["tag_id"] == "tX")
    assert hx["review"]["pass"] is None
    assert hx["review"]["semantics"]["score"] is None
    nw = row1["new_words"][0]
    assert set(nw) == {"name", "desc", "level", "scene_ids", "judge_reference", "review",
                       "dir_id", "dir_name", "dir_path", "target_type"}
    assert (nw["dir_id"], nw["dir_name"], nw["dir_path"], nw["target_type"]) == (
        "dir_eval", "评测标签", "评测标签", "content")
    assert nw["name"] == "新词甲" and nw["review"]["pass"] is True

    # 增量进度：每片一行，review="ok"
    entries = _progress_entries(svc, run_id)
    assert len(entries) == 2
    assert all({"tt", "ok", "review", "hits", "new_words", "elapsed_ms"}
               <= set(e) for e in entries)
    assert all(e["review"] == "ok" and e["ok"] for e in entries)

    # 评审按片发起：run_id 带 :tt 后缀（LLM 调用标签口径）
    assert len(stub.calls) == 2
    reasons = {label["name"]: label["source_reason"] for label in stub.labels}
    assert reasons["悬疑"] == "角色的说法彼此矛盾"
    assert reasons["新词甲"] == "开场冲突贯穿后续剧情"
    assert reasons["交集外词"] is None
    assert sorted(c.rsplit(":t", 1)[0] for c in stub.calls) == [
        f"{run_id}:tt0000001", f"{run_id}:tt0000002"]  # 批次范围后缀

    # meta 口径快照
    meta = _read_meta(svc, run_id)
    assert meta["dataset_root"] == svc.effective_root
    assert meta["prompt"] == {"mode": "open", "version": "mtg-fake-v1"}
    assert meta["llm_model"] == "mock-1" and meta["embedding_model"] == "mock"
    # 在途 LLM 预算留痕（eval-concurrent 2026-12）：起跑快照——多 run
    # 并行时排队变慢的归因口径（「当时预算」可辨）
    assert meta["llm_max_inflight"] == svc.settings.llm_max_inflight
    assert meta["movies"] == {"mode": "all", "ids": ["tt0000001", "tt0000002"]}
    assert "thetas" not in meta  # 闭环遗留口径已移除
    assert meta["modalities"] == sorted(svc.settings.mtg_modality_set)
    assert meta["concurrency"] == DEFAULT_CONCURRENCY
    assert (meta["status"], meta["done"], meta["total"],
            meta["failed"]) == ("succeeded", 2, 2, 0)
    assert meta.get("warning") is None  # 有交集 → 无 warning


def test_producer_receives_run_settings_copy(open_setup):
    """produce 收到 run 级 settings 副本（modalities 生效）与 run 级审计
    目录重定向（report_dir = run_dir/audit，Task 2 参数化）；produce 协议
    无 session 形参（Task 4），producer 不持会话由签名结构保证。"""
    svc, fake = open_setup(settings_kwargs={"mtg_modalities": "script"})
    svc._review_client = _ReviewOkStub()
    modalities_before = svc.settings.mtg_modalities
    run_id = svc.start({"mode": "all"}, library=_eval_library(), wait=True)
    assert {c["asset_id"] for c in fake.calls} == {"tt0000001", "tt0000002"}
    call = next(c for c in fake.calls if c["asset_id"] == "tt0000001")
    assert call["settings"] is not svc.settings  # run 级副本而非原对象
    assert call["settings"].mtg_modalities == "script"
    assert _read_meta(svc, run_id)["modalities"] == ["script"]
    assert call["report_dir"] == Path(
        svc.settings.open_eval_output_root) / run_id / "audit"
    assert call["task_id"] == "tt0000001"  # 审计文件名 = task_id
    assert call["run_id"] == f"{run_id}:tt0000001"
    # 原服务 settings 不被 run 副本污染（起跑前后原值不变，不写死默认）
    assert svc.settings.mtg_modalities == modalities_before


# ---------------------------------------------------------------- 评审失败契约

def test_review_failure_preserves_output(open_setup):
    """评审失败（spec §6）：产出完整保留、行 review=None、review_error 落 raw、
    片仍计 ok（不进 produce 失败），progress 行 review="failed"。"""
    svc, fake = open_setup()
    stub = _ReviewFailStub()
    svc._review_client = stub
    run_id = svc.start({"mode": "all"}, library=_eval_library(), wait=True)
    state = svc.get(run_id)
    assert state.status == "succeeded" and state.failed == 0
    rows = _raw_rows(svc, run_id)
    assert all(r["ok"] for r in rows)
    row1 = next(r for r in rows if r["tt"] == "tt0000001")
    assert row1["review_error"] and "评审" in row1["review_error"]
    assert len(row1["hits"]) == 2 and len(row1["new_words"]) == 1  # 产出保留
    assert all(h["review"] is None for h in row1["hits"])
    assert all(n["review"] is None for n in row1["new_words"])
    entries = _progress_entries(svc, run_id)
    assert all(e["review"] == "failed" and e["ok"] for e in entries)
    # 评审每片一次（产出行 3 条 < 切分阈值，单片单批）
    assert len(stub.calls) == 2
    assert sorted(c.rsplit(":t", 1)[0] for c in stub.calls) == [
        f"{run_id}:tt0000001", f"{run_id}:tt0000002"]  # 批次范围后缀
    # Task 5 接线：报告侧按评审失败契约核算（两类片分开，不进 produce 失败）
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["sample_accounting"] == {
        "total": 2, "ok": 2, "failed": 0, "review_failed": 2}
    assert report["summary"]["pass_rate"] is None  # 评审失败排除出分母（None≠0）
    assert report["summary"]["total_tags"] == 5  # 产出不作废
    assert [m["tt"] for m in report["review_failed_movies"]] == [
        "tt0000001", "tt0000002"]
    assert all(m["hit_pass"] is None and m["new_pass"] is None
               for m in report["movies"])
    # 失败现场：原始响应与失败原因按片落盘，报告之外还能还原具体形态
    trace = json.loads((_run_dir(svc, run_id) / "review" / "tt0000001.json")
                       .read_text(encoding="utf-8"))
    assert "评审端点宕机" in trace["error"]
    assert trace["batches"][0]["error"].startswith("评审调用失败")
    assert trace["timing"]["stages_ms"]["independent_review"] >= 0
    (call,) = trace["timing"]["model_calls"]
    assert call["stage"] == "independent_review" and call["ok"] is False
    assert trace["errors"]


# ---------------------------------------------------------------- 双熔断

def test_produce_fuse_aborts(open_setup, root6):
    """produce 熔断：完成序连续 5 片失败 → aborted，余量片从未进池（并发 1）。"""
    svc, fake = open_setup(producer=FakeOpenProducer(fail_all=True),
                           dataset_root=root6)
    run_id = svc.start({"mode": "all"}, library=_eval_library(),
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


def test_review_fuse_aborts(open_setup, root6):
    """评审熔断（独立于 produce 熔断）：连续 5 片评审失败 → aborted、
    failed=0（评审失败不算 produce 失败）、meta.error 注明评审端点熔断。"""
    svc, fake = open_setup(dataset_root=root6)
    svc._review_client = _ReviewFailStub()
    run_id = svc.start({"mode": "all"}, library=_eval_library(),
                        concurrency=1, wait=True)
    state = svc.get(run_id)
    assert state.status == "aborted"
    assert state.done == ABORT_REVIEW_CONSECUTIVE
    assert state.failed == 0  # 评审失败片照常 ok
    rows = _raw_rows(svc, run_id)
    assert len(rows) == ABORT_REVIEW_CONSECUTIVE
    assert all(r["ok"] and r["review_error"] for r in rows)
    assert all(r["hits"] and r["hits"][0]["review"] is None for r in rows)
    meta = _read_meta(svc, run_id)
    assert meta["status"] == "aborted"
    assert "评审端点熔断" in (meta.get("error") or "")


# ---------------------------------------------------------------- 跨服务合计（cap 准入）

def test_cross_service_counts_toward_cap_both_directions(open_setup, root, tmp_path):
    """跨服务合计（eval-concurrent 2026-12）：closed 活跃计入 open 的 cap
    （open 消费对端 tuple 探针），open 活跃计入 closed 的 cap（closed
    消费 tuple 探针）——互斥语义退役为全形态合计，cap=1 即互斥。

    互挂探针 = Task 6 app 装配同款：双方各挂对端的
    active_run_ids_lockless（无锁读，防锁序死锁；probe 契约 tuple 终接）。"""
    # 闭环服务在这个合计测试中仍使用自己的 GT 真值。
    gt = Path(root) / "gt"
    gt.mkdir(exist_ok=True)
    (gt / "emotion.csv").write_text(
        "movieId,tagId,relevance\ntt0000001,t1,0.9\ntt0000002,t2,0.9\n",
        encoding="utf-8")
    closed_llm = _GateLLM()
    closed_svc = _closed_service(root, str(tmp_path / "closed-out"),
                                 llm=closed_llm)
    svc, fake = open_setup()
    closed_svc.busy_probe = svc.active_run_ids_lockless
    svc.busy_probe = closed_svc.active_run_ids_lockless

    # 方向一：closed 活跃 → open 起跑拒绝（闸门 hold 住 closed run；cap=1
    # 下对端 1 个活跃即满，对端探针返回单元素 tuple）
    svc.settings.eval_max_active_runs = 1
    closed_llm.gate.clear()
    closed_run = closed_svc.start("emotion", {"mode": "all"}, library=_eval_library())
    try:
        with pytest.raises(RunBusyError, match="已达上限"):
            svc.start({"mode": "all"}, library=_eval_library())
        assert svc.active_run_ids() == ()  # 校验失败不占活跃集合
    finally:
        closed_llm.gate.set()
    _await_terminal(closed_svc, closed_run)
    _drain_active(closed_svc)

    # 方向二：open 活跃 → closed 起跑拒绝（闸门假 producer 保持 open 活跃，
    # closed 的合计公式消费 open 的 tuple 探针）
    closed_svc.settings.eval_max_active_runs = 1
    open_gate = threading.Event()
    svc2, _ = open_setup(producer=FakeOpenProducer(gate=open_gate))
    svc2.busy_probe = closed_svc.active_run_ids_lockless
    closed_svc.busy_probe = svc2.active_run_ids_lockless
    open_run = svc2.start({"mode": "all"}, library=_eval_library())
    try:
        with pytest.raises(ClosedRunBusyError, match="已达上限"):
            closed_svc.start("emotion", {"mode": "all"}, library=_eval_library())
    finally:
        open_gate.set()
    _await_terminal(svc2, open_run)
    _drain_active(svc2)
    _drain_active(closed_svc)


def test_cap_rejects_above_limit(open_setup):
    """cap 准入（eval-concurrent 2026-12）：eval_max_active_runs=1 时第二个
    start 抛 RunBusyError（文案含「已达上限」与活跃 run_id）——单活跃限制
    由 cap 接管，校验段最后一位与 409 映射不动。"""
    gate = threading.Event()
    svc, _ = open_setup(producer=FakeOpenProducer(gate=gate))
    svc.settings.eval_max_active_runs = 1
    r1 = svc.start({"mode": "all"}, library=_eval_library())
    try:
        with pytest.raises(RunBusyError) as exc:
            svc.start({"mode": "all"}, library=_eval_library())
        assert "已达上限" in str(exc.value)
        assert r1 in str(exc.value)  # detail 带活跃 run_id（409 文案契约）
    finally:
        gate.set()
        _await_terminal(svc, r1)
        _drain_active(svc)
    assert svc.active_run_ids() == ()  # 终态清场：不虚占 cap 位


def test_parallel_runs_both_complete(open_setup):
    """多活跃 run（D1=B）：cap 内两个 run 并行起跑，各自终态互不干扰，
    产物目录按 run_id 隔离互不覆盖——隔离本就 run_id 键控，放开的是准入。"""
    gate = threading.Event()
    svc, _ = open_setup(producer=FakeOpenProducer(gate=gate))
    svc._review_client = _ReviewOkStub()
    gate.clear()  # hold 住 produce：两 run 确定性地同时在活跃集合内
    r1 = svc.start({"mode": "all"}, library=_eval_library())
    r2 = svc.start({"mode": "all"}, library=_eval_library())
    assert svc.active_run_ids() == (r1, r2)  # 集合顺序=起跑序
    gate.set()
    s1 = _await_terminal(svc, r1)
    s2 = _await_terminal(svc, r2)
    assert s1.status == "succeeded" and s2.status == "succeeded"
    _drain_active(svc)  # 终态先进注册表后落盘——等写盘收尾再读产物
    # 双 run 产物目录互不覆盖
    assert (_run_dir(svc, r1) / "raw_results.json").exists()
    assert (_run_dir(svc, r2) / "raw_results.json").exists()


def test_terminal_clears_active_set_and_restarts(open_setup):
    # 终态（worker 兜底路径）后集合必须清空，否则 start 永久 409
    svc, _ = open_setup(producer=FakeOpenProducer(fail_all=True))
    r1 = svc.start({"mode": "all"}, library=_eval_library())
    _await_terminal(svc, r1)
    _drain_active(svc)
    assert svc.active_run_ids() == ()
    r2 = svc.start({"mode": "all"}, library=_eval_library())
    assert svc.active_run_ids() == (r2,)
    assert svc.cancel(r2) is True
    _await_terminal(svc, r2)
    _drain_active(svc)


def test_peer_counts_toward_cap(open_setup):
    """全形态合计：对端 probe 的活跃计数参与 cap（互斥语义退役为合计）；
    probe 契约 = tuple（Task 6 终接），None 仅出现在零装配默认态。"""
    gate = threading.Event()
    svc, _ = open_setup(producer=FakeOpenProducer(gate=gate))
    svc.settings.eval_max_active_runs = 2
    svc.busy_probe = lambda: ("run-peer-x",)
    r1 = svc.start({"mode": "all"}, library=_eval_library())  # wait=False
    r2 = None  # raises 校验失败（DID NOT RAISE）时未绑定——守卫清理不掩蔽诊断
    try:
        with pytest.raises(RunBusyError):  # 自有 1 + 对端 1 = 2 达上限
            svc.start({"mode": "all"}, library=_eval_library())
        svc.busy_probe = lambda: ()  # 对端空闲（空 tuple）：未达上限可起
        r2 = svc.start({"mode": "all"}, library=_eval_library())
        assert svc.active_run_ids() == (r1, r2)
    finally:
        gate.set()
        _await_terminal(svc, r1)
        if r2 is not None:
            _await_terminal(svc, r2)
        _drain_active(svc)


def test_own_busy_rejects(open_setup):
    """open 自有活跃集合：同服务重复起跑按 cap 拒绝（与对端探针无关）；
    活跃集合守卫同时保护 delete（运行中不可删）。"""
    gate = threading.Event()
    svc, _ = open_setup(producer=FakeOpenProducer(gate=gate))
    svc.settings.eval_max_active_runs = 1
    run_id = svc.start({"mode": "all"}, library=_eval_library())
    try:
        assert svc.active_run_ids() == (run_id,)
        with pytest.raises(RunBusyError, match="已达上限"):
            svc.start({"mode": "all"}, library=_eval_library())
        with pytest.raises(RunActiveError):
            svc.delete(run_id)  # 活跃集合守卫：运行中不可删
    finally:
        gate.set()
    _await_terminal(svc, run_id)
    _drain_active(svc)


def test_effective_root_uses_owner_override(open_setup, root):
    """effective_root：owner（ClosedEvalService）优先——共享闭环页 override。"""
    closed_svc = _closed_service(root, str(root) + "-out")
    closed_svc.dataset_root_override = "/cache/Other"
    svc, _ = open_setup(dataset_root_owner=closed_svc)
    assert svc.effective_root == "/cache/Other"
    svc2, _ = open_setup()
    assert svc2.effective_root == root  # 无 owner → settings.dataset_root


# ---------------------------------------------------------------- 零交集 / calibre

def test_library_without_gt_overlap_proceeds(open_setup):
    """开放评测无 gt 依赖：库标签与历史 gt 零交集也照常跑完（无 warning）。"""
    svc, fake = open_setup()
    write_library(library_root(), dirs=_EVAL_DIRS, tags=_DISJOINT_TAGS)
    svc._review_client = _ReviewOkStub()
    run_id = svc.start({"mode": "all"},
                       library=_eval_library(tags=_DISJOINT_TAGS), wait=True)
    state = svc.get(run_id)
    assert state.status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta.get("warning") is None
    report = json.loads((_run_dir(svc, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["sample_accounting"] == {
        "total": 2, "ok": 2, "failed": 0, "review_failed": 0}
    assert report["summary"]["hit_pass"] == None


# ---------------------------------------------------------------- 生命周期

def test_delete_path_guards(open_setup):
    """delete 路径守卫：`.`/嵌套段/越界按不存在，绝不 rmtree 输出根。"""
    svc, _ = open_setup()
    svc._review_client = _ReviewOkStub()
    run_id = svc.start({"mode": "all"}, library=_eval_library(), wait=True)
    _drain_active(svc)
    assert svc.delete(".") is False
    assert svc.delete("a/b") is False
    assert svc.delete("../outside") is False
    assert svc.delete("run-nope") is False
    # 爆炸半径核验：输出根与已完成 run 均完好
    out = Path(svc.settings.open_eval_output_root)
    assert out.exists() and _run_dir(svc, run_id).exists()
    assert svc.delete(run_id) is True
    assert not _run_dir(svc, run_id).exists()
    assert svc.get(run_id) is None


def test_get_and_cancel_unknown(open_setup):
    svc, _ = open_setup()
    assert svc.get("run-nope") is None
    assert svc.cancel("run-nope") is False


def test_cancel_keeps_completed_results(open_setup, root6):
    """取消：在途片跑完、结果保留、status=cancelled、done<total。"""
    svc, fake = open_setup(dataset_root=root6)
    svc._review_client = _ReviewOkStub(delay=0.1)  # 每片评审 0.1s，拉开完成间隔
    run_id = svc.start({"mode": "all"}, library=_eval_library(),
                        concurrency=1)
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline and svc.get(run_id).done < 1:
        time.sleep(0.01)
    assert svc.cancel(run_id) is True
    state = _await_terminal(svc, run_id)
    _drain_active(svc)
    assert state.status == "cancelled"
    rows = _raw_rows(svc, run_id)
    assert 1 <= len(rows) < state.total
    assert all(r["ok"] for r in rows)
    meta = _read_meta(svc, run_id)
    assert meta["status"] == "cancelled" and meta["done"] < meta["total"]
    child = svc.rereview(run_id)["run_id"]
    child_meta = _read_meta(svc, child)
    assert {key: child_meta[key] for key in ("status", "done", "total", "failed")} == {
        key: meta[key] for key in ("status", "done", "total", "failed")}
    assert len(_raw_rows(svc, child)) == len(rows)


# ---------------------------------------------------------------- 重评与历史扫描


def test_rereview_reuses_snapshot_without_produce(open_setup):
    """rereview 复用产出快照重评审：不重跑生成，换评审替身后报告更新。"""
    svc, fake = open_setup()
    svc._review_client = _ReviewOkStub()
    run_id = svc.start({"mode": "all"}, library=_eval_library(), wait=True)
    _drain_active(svc)
    d = _run_dir(svc, run_id)
    snapshot = json.loads((d / "produced" / "tt0000001.json").read_text(encoding="utf-8"))
    assert snapshot["labels"][0]["target_type"] == "content"
    assert snapshot["labels"][0]["source_reason"] == "角色的说法彼此矛盾"
    calls_before = len(fake.calls)
    # 换评审替身为失败 → rereview 后评审失败但产出保留，produce 不重跑
    before = (d / "report.json").read_bytes()
    # 重评读取原材料快照。当前根目录切换也不影响。
    svc.settings.dataset_root = str(d / "missing-dataset")
    svc._review_client = _ReviewFailStub()
    svc._review_client.model = "new-review-model"
    out = svc.rereview(run_id)
    assert out["reviewed"] == 2 and out["review_failed"] == 2
    assert len(fake.calls) == calls_before  # 没重跑生成
    assert (d / "report.json").read_bytes() == before
    child = _run_dir(svc, out["run_id"])
    report = json.loads((child / "report.json").read_text(encoding="utf-8"))
    assert report["source_run_id"] == run_id
    assert report["calibre"]["review_model"] == "new-review-model"
    assert report["sample_accounting"]["review_failed"] == 2
    assert report["summary"]["total_tags"] == 5  # 产出不作废
    assert report["summary"]["pass_rate"] is None  # 评审失败排除出分母
    assert report["movies"][0]["hits"][0]["target_type"] == "content"


def test_rereview_preserves_zero_output_and_original_produce_failure(open_setup):
    svc, _ = open_setup(producer=FakeOpenProducer(canned={}, fail_tts={"tt0000002"}))
    run_id = svc.start({"mode": "all"}, library=_eval_library(), wait=True)
    out = svc.rereview(run_id)
    assert out["reviewed"] == 0
    assert _raw_rows(svc, out["run_id"]) == _raw_rows(svc, run_id)
    meta = _read_meta(svc, out["run_id"])
    assert (meta["done"], meta["failed"]) == (2, 1)
    # 重评审子 run 的在途 LLM 预算留痕（同 start 口径）
    assert meta["llm_max_inflight"] == svc.settings.llm_max_inflight


def test_rereview_allowed_while_run_active(open_setup):
    """D6=A：重评审并入 cap 合计口径——其他 run 活跃时（cap 未满）照常
    起跑；子 run 计入活跃集合（在途快照经评审替身抓取），返回后 finally
    只移除 child 一个元素；重评审源在途时 delete 守卫拒删。"""
    gate = threading.Event()
    gate.set()  # 完成 run 先放行；占位 run 起跑前再关闸
    svc, _ = open_setup(producer=FakeOpenProducer(gate=gate))
    svc._review_client = _ReviewOkStub()
    done_id = svc.start({"mode": "all"}, library=_eval_library(), wait=True)
    _drain_active(svc)
    captured: list[tuple[str, ...]] = []

    class _CapturingReview(_ReviewOkStub):
        def complete(self, messages, run_id):
            captured.append(svc.active_run_ids())
            if svc._rereview_source == done_id:
                # 仅重评在途时验证源守卫（此后 r1 的评审也走本替身，但
                # rereview 已返回、守卫合法解除，不得再试删）
                with pytest.raises(RunActiveError):
                    svc.delete(done_id)
            return super().complete(messages, run_id)

    svc._review_client = _CapturingReview()
    svc.settings.eval_max_active_runs = 2
    gate.clear()  # hold 占位 run
    r1 = svc.start({"mode": "all"}, library=_eval_library())
    try:
        out = svc.rereview(done_id)  # 合计 1 < 2 → 允许
        assert out["run_id"] not in (r1, done_id)
        assert out["reviewed"] == 2 and out["review_failed"] == 0
        # 子 run 计入活跃集合：评审调用时 r1 与 child 同时在集合内
        assert captured and all(
            {r1, out["run_id"]} <= set(ids) for ids in captured)
    finally:
        gate.set()
        _await_terminal(svc, r1)
        _drain_active(svc)
    # rereview 返回后 finally 只移除 child_id（r1 留待自身收尾后清场）
    assert out["run_id"] not in svc.active_run_ids()
    assert svc.active_run_ids() == ()


def test_rereview_rejected_at_cap(open_setup):
    """D6=A：重评审达上限抛 RunBusyError（不再是 RunActiveError——该异常
    保留给 delete 守卫）；拒绝不虚占活跃位。"""
    gate = threading.Event()
    gate.set()
    svc, _ = open_setup(producer=FakeOpenProducer(gate=gate))
    svc._review_client = _ReviewOkStub()
    done_id = svc.start({"mode": "all"}, library=_eval_library(), wait=True)
    _drain_active(svc)
    svc.settings.eval_max_active_runs = 1
    gate.clear()
    r1 = svc.start({"mode": "all"}, library=_eval_library())  # 占满
    try:
        with pytest.raises(RunBusyError, match="已达上限"):
            svc.rereview(done_id)
        assert svc.active_run_ids() == (r1,)  # 拒绝不虚占位
    finally:
        gate.set()
        _await_terminal(svc, r1)
        _drain_active(svc)


def test_history_running_progress_uses_registry(open_setup, root6):
    """回归：运行中 history 行进度取注册表活值，而非 meta.json 起跑值。

    meta.json 只在起跑/终态写盘（运行中 done 恒 0），前端进度条轮询
    history 列表——取 meta 会一路 0% 到终态才跳 100%。运行中行的
    done/total/failed 须与注册表一致；终态后回落 meta 值。
    """
    svc, _ = open_setup(dataset_root=root6)
    svc._review_client = _ReviewOkStub(delay=0.3)  # 拉开片完成间隔，稳住运行中窗口
    run_id = svc.start({"mode": "all"}, library=_eval_library(),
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
    assert svc.cancel(run_id) is True
    _await_terminal(svc, run_id)
    _drain_active(svc)
    meta = _read_meta(svc, run_id)
    row = next(r for r in svc.history() if r["run_id"] == run_id)
    assert (row["done"], row["total"], row["failed"]) == (
        meta["done"], meta["total"], meta["failed"])


def test_history_summary_from_report(open_setup):
    """history 五摘要键由 _read_open_summary 读 report.json（Task 5 接线）；
    磁盘 running 残留不在注册表 → interrupted、无报告 → 五键 None。"""
    svc, _ = open_setup()
    svc._review_client = _ReviewOkStub()
    run_id = svc.start({"mode": "all"}, library=_eval_library(), wait=True)
    _drain_active(svc)
    out = Path(svc.settings.open_eval_output_root)
    # run-ghost：meta 残留 running 且不在进程内注册表 → interrupted
    ghost = out / "run-ghost"
    ghost.mkdir()
    (ghost / "meta.json").write_text(json.dumps({
        "run_id": "run-ghost", "status": "running", "done": 1, "total": 3,
        "failed": 0, "started_at": "2026-11-21T10:00:00+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")

    rows = svc.history()
    by_id = {r["run_id"]: r for r in rows}
    mine = by_id[run_id]
    assert mine["status"] == "succeeded"
    assert mine["finished_at"] is not None
    assert mine["dataset_id"] is None
    assert by_id["run-ghost"]["dataset_id"] == "emotion"
    # 夹具全 pass：通过率均 1.0；新词占比微口径 2/5；三维 4/3/3 非全满分
    assert mine["pass_rate"] == pytest.approx(1.0)
    assert mine["new_pass"] == pytest.approx(1.0)
    assert mine["hit_pass"] == pytest.approx(1.0)
    assert mine["new_ratio"] == pytest.approx(2 / 5)
    assert mine["three_high"] is None  # 新报告停算，历史接口保留兼容字段
    assert by_id["run-ghost"]["status"] == "interrupted"
    five = ("pass_rate", "new_pass", "hit_pass", "new_ratio", "three_high")
    assert all(by_id["run-ghost"][k] is None for k in five)
    # started_at 降序
    started = [r["started_at"] or "" for r in rows]
    assert started == sorted(started, reverse=True)


def test_history_empty_when_root_missing(tmp_path):
    """输出根不存在 → []（宁缺勿崩）。"""
    svc = OpenEvalService(MOCK_LLM, MOCK_EMBEDDER, Settings(
        output_root=str(tmp_path / "no-such-root")))
    assert svc.history() == []


# ---------------------------------------------------------------- 失败用例原地重试（eval-retry 2026-12，spec §4.3-§4.6 + D5）

def _await_terminal_open(service, run_id, timeout=15.0):
    """轮询 get() 至终态（gate 释放后 worker 还要收尾在途片）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = service.get(run_id)
        if state is not None and state.status != "running":
            return state
        time.sleep(0.01)
    pytest.fail(f"run {run_id} 未在 {timeout}s 内到达终态")


def _guard_xlsx_open(tmp_path) -> tuple[str, str]:
    """守卫包起跑素材：迷你库 xlsx 落盘 + md5（retry 入场守卫重载比对）。

    文件只写一次后复用——openpyxl 字节含时间戳,重复重写会跨秒变指纹
    （同测试多次起跑共享同一守卫文件与 md5）。"""
    import hashlib

    from tests.eval_fixture import _eval_xlsx_bytes

    xlsx = tmp_path / "guard-library.xlsx"
    if not xlsx.is_file():
        xlsx.write_bytes(_eval_xlsx_bytes())
    return str(xlsx), hashlib.md5(xlsx.read_bytes()).hexdigest()


def _retry_start_open(service, tmp_path, **kwargs) -> str:
    """带守卫包的 open start 透传（默认全片 + wait=True）。"""
    xlsx, md5 = _guard_xlsx_open(tmp_path)
    return service.start({"mode": "all"}, library=_eval_library(),
                         library_xlsx_path=xlsx, library_xlsx_md5=md5,
                         **kwargs)


class _ReviewFailTT(_ReviewOkStub):
    """选择性评审失败（D5 用例）：仅指定片的评审抛错——ok 片带
    review_error 的种子结转语义。run_id 形如 `run-x:tt:批区间`，
    按 `:tt:` 段匹配。"""

    def __init__(self, tt: str):
        super().__init__()
        self._marker = f":{tt}:"
        self.failed_calls: list[str] = []

    def complete(self, messages, run_id) -> str:
        if self._marker in run_id:
            self.failed_calls.append(run_id)
            raise RuntimeError("评审端点宕机")
        return super().complete(messages, run_id)


class _SpecRecordingProducer(FakeOpenProducer):
    """追加记录 spec.film_reference_tags（重试重建断言用）。"""

    def produce(self, spec, *args, **kwargs):
        result = super().produce(spec, *args, **kwargs)
        self.calls[-1]["film_reference_tags"] = dict(
            spec.film_reference_tags or {})
        return result


def test_retry_admission_running_rejected(open_setup, tmp_path):
    """活 run（起跑未终态）不可重试：锁内终判拒「运行中」。"""
    gate = threading.Event()
    gate.clear()
    svc, fake = open_setup(producer=FakeOpenProducer(gate=gate))
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=False)
    with pytest.raises(EvalValidationError, match="运行中"):
        svc.retry(run_id)
    assert svc.get(run_id).status == "running"
    gate.set()
    _await_terminal_open(svc, run_id)


def test_retry_crashed_residual_admitted(open_setup, root, tmp_path):
    """崩溃残留放行（spec §4.6）：盘上 meta status=running 且注册表无
    此 run（新服务实例模拟新进程）→ retry 照常入场补全。"""
    first, fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    first._review_client = _ReviewOkStub()
    run_id = _retry_start_open(first, tmp_path, wait=True)
    assert first.get(run_id).failed == 1
    fake._fail_tts.clear()
    meta_path = _run_dir(first, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["status"] = "running"  # 模拟崩溃残留
    meta_path.write_text(json.dumps(meta, ensure_ascii=False),
                         encoding="utf-8")
    second, _ = open_setup()  # 注册表空、同输出根（load 装配同 monkeypatch）
    second._review_client = _ReviewOkStub()
    state = second.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0


def test_retry_guard_library_md5_mismatch(open_setup, tmp_path):
    """库指纹守卫：库文件内容变更 → 拒。"""
    from tests.eval_fixture import _eval_xlsx_bytes

    svc, _ = open_setup()
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
    (tmp_path / "guard-library.xlsx").write_bytes(
        _eval_xlsx_bytes() + b"mutated")
    with pytest.raises(EvalValidationError, match="库文件已变更或缺失"):
        svc.retry(run_id)


def test_retry_guard_model_mismatch(open_setup, tmp_path):
    """模型身份守卫（Q4=a）：源 run 的 llm 留痕与当前端点不符 → 拒。"""
    svc, _ = open_setup()
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
    meta_path = _run_dir(svc, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["llm_model"] = "other-model"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False),
                         encoding="utf-8")
    with pytest.raises(EvalValidationError, match="模型已变更"):
        svc.retry(run_id)


def test_retry_guard_review_calibre(open_setup, tmp_path):
    """评审口径守卫（open 特有，Q4=a）：源 meta.review 与当前 calibre
    不符 → 拒「模型已变更」。"""
    svc, _ = open_setup()
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
    meta_path = _run_dir(svc, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["review"] = {**meta["review"], "temperature": 0.123}
    meta_path.write_text(json.dumps(meta, ensure_ascii=False),
                         encoding="utf-8")
    with pytest.raises(EvalValidationError, match="模型已变更"):
        svc.retry(run_id)


def test_retry_guard_legacy_run_missing_keys(open_setup):
    """老 run（无库指纹键）拒绝：诚实失败优于无守卫重试。"""
    svc, _ = open_setup()
    svc._review_client = _ReviewOkStub()
    run_id = svc.start({"mode": "all"}, library=_eval_library(), wait=True)
    with pytest.raises(EvalValidationError, match="无起跑指纹"):
        svc.retry(run_id)


def test_retry_empty_scope(open_setup, tmp_path):
    """空集拒绝：全 ok 且无余量的 run 无可重试用例。"""
    svc, _ = open_setup()
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
    with pytest.raises(EvalValidationError, match="无可重试用例"):
        svc.retry(run_id)


def test_retry_cap_busy(open_setup, tmp_path):
    """cap 准入与 start 同口径：自有活跃 1 + cap=1 → retry 拒
    RunBusyError（文案含活跃 run_id）。"""
    gate = threading.Event()
    gate.clear()
    svc, recover_fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    svc._review_client = _ReviewOkStub()
    svc.settings.eval_max_active_runs = 1
    retryable = _retry_start_open(svc, tmp_path, wait=True)
    assert svc.get(retryable).failed == 1
    recover_fake._fail_tts.clear()
    recover_fake._gate = gate
    busy_id = _retry_start_open(svc, tmp_path, wait=False)
    with pytest.raises(RunBusyError) as exc:
        svc.retry(retryable)
    assert "已达上限" in str(exc.value) and busy_id in str(exc.value)
    gate.set()
    _await_terminal_open(svc, busy_id)


def test_retry_double_call_rejected(open_setup, tmp_path):
    """双开重试防护：入场翻转后二次 retry 见 running 被拒，不双 worker。"""
    gate = threading.Event()
    gate.clear()
    svc, fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
    fake._fail_tts.clear()
    fake._gate = gate  # 重试片阻塞在途 → 稳定窗
    svc.retry(run_id)
    with pytest.raises(EvalValidationError, match="运行中"):
        svc.retry(run_id)
    gate.set()
    _await_terminal_open(svc, run_id)


def test_retry_seeds_live(open_setup, tmp_path):
    """入场播种：live.json 是报告形 dict（读侧回落源），movies 只含结转
    ok 片；归档挪走 raw 后文件形态 = 普通 running run。"""
    svc, fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
    gate = threading.Event()
    gate.clear()
    fake._fail_tts.clear()
    fake._gate = gate
    svc.retry(run_id)
    live = json.loads((_run_dir(svc, run_id) / "live.json")
                      .read_text(encoding="utf-8"))
    assert isinstance(live, dict) and live["status"] == "running"
    assert [m["tt"] for m in live["movies"]] == ["tt0000001"]
    assert not (_run_dir(svc, run_id) / "raw_results.json").exists()
    assert not (_run_dir(svc, run_id) / "report.json").exists()
    gate.set()
    _await_terminal_open(svc, run_id)


def test_retry_merges_and_recomputes(open_setup, tmp_path):
    """合并终态：救回片入 raw（含评审段）、报告重算、meta.retries 回填、
    attempt-1 归档旧证据、produced/audit 原地不动（spec §4.4/§4.5）。"""
    svc, fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
    assert svc.get(run_id).failed == 1
    produced_t1 = _run_dir(svc, run_id) / "produced" / "tt0000001.json"
    audit_t1 = _run_dir(svc, run_id) / "audit" / "tt0000001.json"
    assert produced_t1.is_file() and audit_t1.is_file()
    fake._fail_tts.clear()
    state = svc.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0
    assert state.done == state.total == 2
    rows = json.loads((_run_dir(svc, run_id) / "raw_results.json")
                      .read_text(encoding="utf-8"))
    assert len(rows) == 2 and all(r["ok"] for r in rows)
    saved = next(r for r in rows if r["tt"] == "tt0000002")
    assert saved["hits"] and saved["elapsed_ms"] is not None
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
    assert produced_t1.is_file() and audit_t1.is_file()  # 原地不动
    assert (_run_dir(svc, run_id) / "produced" / "tt0000002.json").is_file()
    assert (_run_dir(svc, run_id) / "audit" / "tt0000002.json").is_file()


def test_retry_skips_review_error_rows(open_setup, tmp_path):
    """D5：review_error 行是 ok 片——进种子不进重试集，原样结转不被
    重新评审；produce 失败片照常重试。"""
    svc, fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    review = _ReviewFailTT("tt0000001")
    svc._review_client = review
    run_id = _retry_start_open(svc, tmp_path, wait=True)
    before = len(review.failed_calls)
    rows = json.loads((_run_dir(svc, run_id) / "raw_results.json")
                      .read_text(encoding="utf-8"))
    tt1 = next(r for r in rows if r["tt"] == "tt0000001")
    assert tt1["ok"] is True and tt1["review_error"]
    fake._fail_tts.clear()
    state = svc.retry(run_id, wait=True)
    assert state.failed == 0  # produce 失败已救回
    rows = json.loads((_run_dir(svc, run_id) / "raw_results.json")
                      .read_text(encoding="utf-8"))
    tt1_after = next(r for r in rows if r["tt"] == "tt0000001")
    assert tt1_after["review_error"] == tt1["review_error"]  # 原样结转
    assert len(review.failed_calls) == before  # 未被重新评审
    meta = _read_meta(svc, run_id)
    assert meta["retries"][0]["scope"] == ["tt0000002"]


def test_retry_rebuilds_policy_and_film(open_setup, tmp_path):
    """open 特有重建：policy / film_reference_tags / run_settings（模态
    与批尺寸）从 meta 反解后进 spec——fake 记录调用断言。"""
    from tagplatform.services.generation.base import GenerationPolicy

    svc, fake = open_setup(producer=_SpecRecordingProducer(
        fail_tts={"tt0000002"}))
    svc._review_client = _ReviewOkStub()
    policy = GenerationPolicy(max_tags=3, min_confidence=0.5,
                              dir_ids=["dir_eval"])
    film = {"tt0000002": {"dir_eval": ("t1",)}}
    xlsx, md5 = _guard_xlsx_open(tmp_path)
    run_id = svc.start({"mode": "all"}, library=_eval_library(),
                       policy=policy, film_reference_tags=film,
                       modalities=["script"],
                       library_xlsx_path=xlsx, library_xlsx_md5=md5,
                       wait=True)
    fake._fail_tts.clear()
    fake.calls.clear()
    state = svc.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0
    retried = [c for c in fake.calls if c["asset_id"] == "tt0000002"]
    assert retried, "重试片未发起 produce"
    assert retried[0]["film_reference_tags"] == {"dir_eval": ["t1"]}
    settings = retried[0]["settings"]
    assert settings is not None
    # 模态/run_settings 从 meta 反解 round-trip（起跑显式 script 档）
    assert settings.mtg_modality_set == frozenset({"script"})


def test_retry_rereview_coexist(open_setup, tmp_path):
    """retry 与 rereview 互不干扰：retry 补全后 rereview 照常产出子
    run（既有领地不扩张，spec §2 D5）。"""
    svc, fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
    fake._fail_tts.clear()
    svc.retry(run_id, wait=True)
    out = svc.rereview(run_id)
    assert out["run_id"] != run_id and out["source_run_id"] == run_id
    assert out["reviewed"] == 2


def test_retry_total_from_source(open_setup, root6, tmp_path):
    """aborted 余量补齐：终态 total = 源 run total（非重试集大小），
    done 到全量。"""
    svc, fake = open_setup(producer=FakeOpenProducer(fail_all=True),
                           dataset_root=root6)
    svc._review_client = _ReviewOkStub()
    xlsx, md5 = _guard_xlsx_open(tmp_path)
    run_id = svc.start({"mode": "all"}, library=_eval_library(),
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


def test_retry_repeated_attempts(open_setup, tmp_path):
    """重复重试（B-b 裁定）：attempt 链单调递增、每条回填。"""
    svc, fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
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


def test_retry_registry_counts(open_setup, tmp_path):
    """入场计数：done=结转 ok 数 / failed=0 / total=源值 / started_at=
    原值；终态与盘一致。"""
    svc, fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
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
    final = _await_terminal_open(svc, run_id)
    meta = _read_meta(svc, run_id)
    assert (final.status, final.done, final.failed) == (
        meta["status"], meta["done"], meta["failed"])


def test_retry_cancel_midway(open_setup, tmp_path):
    """重试中取消：终态 cancelled（普通词汇表照旧），归档完好、
    meta.retries.outcome 留痕。"""
    svc, fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
    fake._fail_tts.clear()
    gate = threading.Event()
    gate.clear()
    fake._gate = gate
    svc.retry(run_id)
    assert svc.cancel(run_id) is True
    gate.set()
    state = _await_terminal_open(svc, run_id)
    assert state.status == "cancelled"
    arch = _run_dir(svc, run_id) / "retries" / "attempt-1"
    assert (arch / "raw_results.json").is_file()
    assert (arch / "meta.json").is_file()
    meta = _read_meta(svc, run_id)
    assert meta["retries"][0]["outcome"] == "cancelled"


# ---------------------------------------------------------------- 终审修复（2026-12-14 final review）

def test_retry_rejected_during_drain_window(open_setup, tmp_path):
    """终态落盘窄窗口（终审 Fix 3，镜像 delete 先例）：status 已终态但
    活跃集成员资格仍在 → retry 拒「运行中」。"""
    svc, fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    svc._review_client = _ReviewOkStub()
    run_id = _retry_start_open(svc, tmp_path, wait=True)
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


def test_retry_crash_midrun_resumes_from_live(open_setup, root, tmp_path):
    """真实中崩残留（终审 Fix 2）：raw 从未写、live.json 是报告形 dict
    （部分完成片）——行集从 live movies 回构，attempt 1 照常补全，
    无数据丢失、无死锁态（spec §4.6 承诺）。"""
    first, fake = open_setup(producer=FakeOpenProducer(
        fail_tts={"tt0000002"}))
    first._review_client = _ReviewOkStub()
    run_id = _retry_start_open(first, tmp_path, wait=True)
    d = _run_dir(first, run_id)
    fake._fail_tts.clear()
    # 造真实中崩盘面：终态三件套从未写（删掉）、live.json 报告形（以
    # 终态报告作崩前快照，status 翻 running）、meta 翻 running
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
    second, _ = open_setup()  # 注册表空（新进程语义）
    second._review_client = _ReviewOkStub()
    state = second.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0
    rows = json.loads((_run_dir(second, run_id) / "raw_results.json")
                      .read_text(encoding="utf-8"))
    assert len(rows) == 2 and all(r["ok"] for r in rows)
