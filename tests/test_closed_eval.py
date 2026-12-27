"""closed_eval 单测：数据集层 + 干跑运行器服务层的口径钉死。

夹具 `_write_dataset` 在 tmp 内搭一套迷你 MovieTags 数据集（绝不扫 /cache/*）：

1. **畸形 gt 不崩扫描**（Review Focus 1）——bad.csv 首行两列 → 扫描直接
   跳过该文件，合法的 emotion.csv 照常出现（宁缺勿崩）；
2. **usable = gt 有分 ∩ content.json 存在**——tt0000003 只有 gt 分没有
   content.json，不进可用列表；
3. **speak_id 改名**——远端 content.json 的台词字段是 `speak_id`（平台
   上游契约是 `speaker_id`），加载时统一改名，说话人不能退化成「未知」；
4. **选片确定性**——preset30 同 seed 同结果（输入顺序不同也算相等）、
   不足 30 全取、custom 越权 id 显式报错；
5. **干跑运行器（Task 4 服务层）**——起跑校验序（数据集→选片→库→
   库∩gt 交集→busy）、每片 3 次尝试、完成序 5 连败中止、取消保留已完成
   片、终态 meta/raw_results + 增量 progress.jsonl 落盘、DB 零写入红线
   （Review Focus 3）。测试一律文件 DB（SQLite 文件库跨线程可见，
   :memory: 每连接独立、工作线程看不到主线程数据）；
6. **报告组装 + 历史扫描（Task 5）**——assemble_report 的格值与
   `evaluate_closed` 直算同数（服务层只做样本构造）、先验基线钉死
   （tag_universe 按 gt 全影片均值降序）、universe 过滤（交集外条目
   不计分只计 no_gt）、部分运行 banner / 失败率警示、report 三件套
   落盘、history 磁盘扫描 + interrupted 推断 + 读侧容错（Review
   Focus 4/5）；
7. **场景级 gt（scene-closed-eval Task 2）**——四列
   `movieId,sceneId,tagId,relevance` 形制独立扫描（与三列闭环 gt 按
   表头互斥）、重复键后写覆盖、畸形整份跳过、首行判形制 `gt_scope`；
8. **场景级 run（scene-closed-eval Task 6）**——scene GT + scene 库 +
   `target_scopes=["scene"]` 起跑成功落 schema 3 报告（meta 场景口径 /
   raw 嵌套 gt / 历史摘要场景四键）；gt↔粒度搭配双向拒绝；GT 越权
   scene_id 起跑即拒（早失败不静默缩圈）；
9. **角色级 gt（character-closed-eval Task 1）**——四列
   `movieId,characterId,tagId,relevance` 形制独立扫描（与场景四列仅
   第二列不同，按表头互斥）、重复键后写覆盖、畸形整份跳过、
   `gt_scope` 三形制判别（content/scene/character）；
10. **角色级 run（character-closed-eval Task 4）**——character GT +
    character 库 + `target_scopes=["character"]` 起跑成功落 schema 3
    报告（meta 角色口径 / raw 嵌套 gt / 随机池 = 库 character 粒度标签
    数）；gt↔粒度搭配双向拒绝；GT 表序前 10 越权起跑即拒（producer
    角色池 = `_MAX_SCORING_CHARACTERS`，越权不静默缩圈）；
    `_read_summary` 三形制门（character/scene schema 3 各出各的四键、
    schema 2 照旧）。
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from conftest import MOCK_EMBEDDER, MOCK_LLM
from tagplatform.services.content.dataset import load_dataset_content
from tagplatform.services.eval.dataset import (
    PRESET_SEED,
    PRESET_SIZE,
    character_movie_entries,
    gt_scope,
    load_character_gt_file,
    load_movie_content,
    load_scene_gt_file,
    movie_entries,
    scan_character_datasets,
    scan_datasets,
    scan_scene_datasets,
    scene_movie_entries,
    select_movies,
)
from tagplatform.services.eval.report import (
    assemble_report,
    render_report_md,
    write_report,
)
from tagplatform.services.eval.service import (
    ABORT_CONSECUTIVE,
    DEFAULT_CONCURRENCY,
    RETRY_PER_MOVIE,
    ClosedEvalService,
    EvalValidationError,
    MovieResult,
    RunActiveError,
    RunBusyError,
)
from tagplatform.services.eval.closed_ranking import ClosedSample, evaluate_closed
from tagplatform.capabilities.llm import MockLLMClient
from tagplatform.services.generation.closed.run_config import (
    ClosedRunConfig,
    meta_config,
    resolve_eval_config,
)

from tests.eval_fixture import (
    _DISJOINT_TAGS,
    _EVAL_DIRS,
    _EVAL_TAGS,
    _character_eval_library,
    _eval_library,
    _scene_eval_library,
)


# ---------------------------------------------------------------- 夹具

_UPSTREAM_TEMPLATE = """{{
  "schema_version": "1.0",
  "asset": {{"asset_id": "{tt}", "asset_type": "movie", "title": "{title}"}},
  "content": {{
    "description": "一部测试影片的整体剧情描述。",
    "characters": [{{"character_id": "character_001", "name": "主角"}}],
    "scenes": [
      {{
        "scene_id": "scene_001", "start_ms": 0, "end_ms": 60000,
        "description": "开场对话。",
        "dialogues": [
          {{"dialogue_id": "d1", "speak_id": "character_001", "text": "你好。",
             "start_ms": 1000, "end_ms": 2000}}
        ]
      }}
    ]
  }}
}}
"""


def _write_dataset(root: Path, *, six: bool = False) -> None:
    """内置夹具：迷你 MovieTags 数据集（gt 两份 + 影片内容 JSON）。

    - gt/emotion.csv：三列首行 `movieId,tagId,relevance`，默认 3 影片 ×
      4 标签（t1/t2/t7/t9，与测试库 {t1, t9} 交集恰 2）；six=True 时
      gt 与内容各扩到 6 片（tt0000001-tt0000006）；
    - gt/bad.csv：首行两列——畸形文件，扫描必须跳过而不是崩；
    - data/tt0000001、tt0000002/content.json：上游形态、台词用 `speak_id`；
      默认 tt0000003 只有 gt 分、没有 content.json（→ 不进 usable），
      six=True 时补齐到 6 片（中止/取消用例需要从未启动的余量片）。
    """
    gt = root / "gt"
    gt.mkdir(parents=True)
    gt_ids = ["tt0000001", "tt0000002", "tt0000003"]
    if six:
        gt_ids += ["tt0000004", "tt0000005", "tt0000006"]
    rows = ["movieId,tagId,relevance"]
    for tt in gt_ids:
        for tag, rel in (("t1", "0.9"), ("t2", "0.4"), ("t7", "0.1"),
                         ("t9", "0.8")):
            rows.append(f"{tt},{tag},{rel}")
    (gt / "emotion.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (gt / "bad.csv").write_text("movieId,tagId\ntt0000001,t1\n",
                                encoding="utf-8")
    entries = [("tt0000001", "A Movie"), ("tt0000002", "B Movie")]
    if six:
        entries += [("tt0000003", "C Movie"), ("tt0000004", "D Movie"),
                    ("tt0000005", "E Movie"), ("tt0000006", "F Movie")]
    data = root / "data"
    for tt, title in entries:
        movie_dir = data / tt
        movie_dir.mkdir(parents=True)
        (movie_dir / "content.json").write_text(
            _UPSTREAM_TEMPLATE.format(tt=tt, title=title), encoding="utf-8")


@pytest.fixture
def root(tmp_path):
    """临时数据集根（str）：每测试独立一套迷你 MovieTags。"""
    _write_dataset(tmp_path)
    return str(tmp_path)


# ---------------------------------------------------------------- 扫描

def test_scan_datasets_skips_invalid(root):  # Review Focus 1
    infos = scan_datasets(root)
    assert [i.id for i in infos] == ["emotion"]
    assert (infos[0].n_movies, infos[0].n_tags) == (3, 4)
    # 交集口径退役（数据集列表优化 Task 2）：DatasetInfo 不再有库交集字段
    assert not hasattr(infos[0], "library_overlap")


def test_scan_datasets_new_signature(root):
    """scan_datasets 新签名只收 root：library_tag_ids 形参已随数据集交集
    退役删除（数据集发现零库依赖——gt 目录下的 csv 文件就是数据集）。"""
    with pytest.raises(TypeError):
        scan_datasets(root, set())  # type: ignore[misc]


def test_scan_datasets_usable_excludes_missing_content(root):
    assert scan_datasets(root)[0].usable_movies == ["tt0000001", "tt0000002"]


# ---- 场景级 gt（scene-closed-eval Task 2）：四列 movieId,sceneId,tagId,relevance

def _write_scene_gt(root: Path) -> None:
    """scene-seed.csv 夹具（四列场景级真值）：两用例共享同一份内容——
    2 影片 × 3 场景 × 3 标签，含一行重复键（后写覆盖）。"""
    (root / "gt" / "scene-seed.csv").write_text(
        "movieId,sceneId,tagId,relevance\n"
        "tt0000001,scene_001,t1,1.0\n"
        "tt0000001,scene_001,t2,1.0\n"
        "tt0000001,scene_001,t2,0.8\n"  # 重复键后写覆盖
        "tt0000001,scene_002,t9,1.0\n"
        "tt0000002,scene_001,t1,1.0\n",
        encoding="utf-8")


def test_scan_scene_datasets(root):
    _write_scene_gt(Path(root))
    infos = scan_scene_datasets(root)
    assert [i.id for i in infos] == ["scene-seed"]
    info = infos[0]
    assert info.scope == "scene" and info.n_scenes == 3
    assert info.n_tags == 3  # t1/t2/t9
    assert info.usable_movies == ["tt0000001", "tt0000002"]


def test_scan_scene_datasets_malformed_skipped(root):
    (Path(root) / "gt" / "bad-scene.csv").write_text(
        "movieId,sceneId,tagId\nx,y,z\n", encoding="utf-8")
    assert scan_scene_datasets(root) == []


def test_load_scene_gt_file_last_write_wins(root):
    _write_scene_gt(Path(root))
    table = load_scene_gt_file(str(Path(root) / "gt" / "scene-seed.csv"))
    assert table["tt0000001"]["scene_001"] == {"t1": 1.0, "t2": 0.8}
    assert table["tt0000001"]["scene_002"] == {"t9": 1.0}


def test_scene_movie_entries_titles(root):
    _write_scene_gt(Path(root))
    entries = scene_movie_entries(root, "scene-seed")
    assert entries == [{"tt": "tt0000001", "title": "A Movie"},
                       {"tt": "tt0000002", "title": "B Movie"}]
    with pytest.raises(ValueError, match="nope"):
        scene_movie_entries(root, "nope")


# ---- 角色级 gt（character-closed-eval Task 1）：四列 movieId,characterId,tagId,relevance

def _write_character_gt(root: Path) -> None:
    """character-seed.csv 夹具（四列角色级真值）：与场景夹具同构——
    2 影片 × 3 角色 × 3 标签，含一行重复键（后写覆盖）。"""
    (root / "gt" / "character-seed.csv").write_text(
        "movieId,characterId,tagId,relevance\n"
        "tt0000001,character_001,t1,1.0\n"
        "tt0000001,character_001,t2,1.0\n"
        "tt0000001,character_001,t2,0.8\n"  # 重复键后写覆盖
        "tt0000001,character_002,t9,1.0\n"
        "tt0000002,character_001,t1,1.0\n",
        encoding="utf-8")


def test_scan_character_datasets(root):
    _write_character_gt(Path(root))
    infos = scan_character_datasets(root)
    assert [i.id for i in infos] == ["character-seed"]
    info = infos[0]
    assert info.scope == "character" and info.n_characters == 3
    assert info.n_tags == 3  # t1/t2/t9
    assert info.usable_movies == ["tt0000001", "tt0000002"]
    # 重复键后写覆盖（load_character_gt_file 与场景版同口径）
    table = load_character_gt_file(
        str(Path(root) / "gt" / "character-seed.csv"))
    assert table["tt0000001"]["character_001"] == {"t1": 1.0, "t2": 0.8}
    assert table["tt0000001"]["character_002"] == {"t9": 1.0}


def test_scan_character_datasets_malformed_skipped(root):
    (Path(root) / "gt" / "bad-character.csv").write_text(
        "movieId,characterId,tagId\nx,y,z\n", encoding="utf-8")
    assert scan_character_datasets(root) == []


def test_gt_scope_header_dispatch(root):
    _write_scene_gt(Path(root))
    _write_character_gt(Path(root))
    scene = Path(root) / "gt" / "scene-seed.csv"
    character = Path(root) / "gt" / "character-seed.csv"
    content = Path(root) / "gt" / "emotion.csv"
    assert gt_scope(str(scene)) == "scene"
    assert gt_scope(str(character)) == "character"
    assert gt_scope(str(content)) == "content"
    assert gt_scope(str(Path(root) / "gt" / "nope.csv")) is None


def test_character_movie_entries_titles(root):
    _write_character_gt(Path(root))
    entries = character_movie_entries(root, "character-seed")
    assert entries == [{"tt": "tt0000001", "title": "A Movie"},
                       {"tt": "tt0000002", "title": "B Movie"}]
    with pytest.raises(ValueError, match="nope"):
        character_movie_entries(root, "nope")


# ---------------------------------------------------------------- gt 加载

def test_gt_cache_rereads_after_mtime_change(root):
    # 进程内缓存按 (path, mtime) 失效：文件变化后复扫必须看到新行数
    assert scan_datasets(root)[0].n_movies == 3
    with (Path(root) / "gt" / "emotion.csv").open("a", encoding="utf-8") as f:
        f.write("tt0000009,t1,0.5\n")
    assert scan_datasets(root)[0].n_movies == 4


# ---------------------------------------------------------------- 影片加载

def test_load_movie_content_renames_speak_id(root):
    # 收编验收（数据层重构 Task 5）：eval 包装与共享纯函数
    # content.dataset.load_dataset_content 同一份文件同结果——
    # speak_id 改名 + 形态转换只有一份实现
    path = Path(root) / "data" / "tt0000001" / "content.json"
    for content in (load_movie_content(root, "tt0000001"),
                    load_dataset_content(path)):
        d = content.content.scenes[0].dialogues[0]
        # speak_id 改名后按角色表反查真名：说话人不得退化成「未知」或裸 id
        assert d.speaker == "主角"
        assert d.speaker_name == "主角"
        assert d.speaker_id == "character_001"


def test_movie_entries_titles(root):
    entries = movie_entries(root, "emotion")
    assert entries == [{"tt": "tt0000001", "title": "A Movie"},
                       {"tt": "tt0000002", "title": "B Movie"}]


# ---------------------------------------------------------------- 选片

def test_select_movies_preset_deterministic(root):
    a = select_movies(["x1", "x2", "x3"], "preset30")
    b = select_movies(["x3", "x1", "x2"], "preset30")
    assert a == b and len(a) == 3          # 不足 30 → 全取
    assert select_movies(["b", "a", "b"], "all") == ["a", "b"]
    assert select_movies(["b", "a", "b"], "custom", ["b", "a"]) == ["a", "b"]
    with pytest.raises(ValueError, match="tt9999"):
        select_movies(["x1"], "custom", ["x1", "tt9999"])


# ---------------------------------------------------------------- 干跑运行器（Task 4 服务层）

# 迷你评测标签库（_EVAL_DIRS/_EVAL_TAGS/_DISJOINT_TAGS/_eval_xlsx_bytes/
# _eval_library）与 open/websearch 款 _write_dataset/_GateLLM 已收编
# tests/eval_fixture.py（Task 7）；本文件保留 closed 专属的单场景模板
# _write_dataset（与 open/websearch 两场景模板真实不同）与按片门控 _GateLLM。


class _FailMovieLLM(MockLLMClient):
    """失败注入：仅指定影片恒抛错（producer 收到的 spec.run_id 以 :tt 结尾）。

    记录每次抛错的 run_id，供断言重试次数（1 + RETRY_PER_MOVIE 次尝试）。
    """

    def __init__(self, tt: str):
        super().__init__()
        self._suffix = f":{tt}"
        self.failed_calls: list[str] = []

    def complete(self, messages, run_id, json_mode=True):
        if run_id.endswith(self._suffix):
            self.failed_calls.append(run_id)
            raise RuntimeError(f"注入失败：{run_id}")
        return super().complete(messages, run_id)


class _FailAllLLM(MockLLMClient):
    """全部调用恒抛错（中止用例：完成序连续 ABORT_CONSECUTIVE 失败）。"""

    def complete(self, messages, run_id, json_mode=True):
        raise RuntimeError(f"注入失败：{run_id}")


class _SlowLLM(MockLLMClient):
    """慢 LLM 测试缝隙：每次调用睡 0.1s（起跑 busy/取消用例的时间窗）。"""

    def complete(self, messages, run_id, json_mode=True):
        time.sleep(0.1)
        return super().complete(messages, run_id)


@pytest.fixture
def engine(tmp_path):
    """评测服务用文件 DB（四层重构 Task 3 起 prompt 本地化：create_all
    不再播种 prompt_template——after_create 钩子随本地化退役）。"""
    from tagplatform.capabilities.storage import create_engine_for
    from tagplatform.capabilities.storage.models import Base

    eng = create_engine_for(str(tmp_path / "closed-eval.db"))
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def root6(tmp_path):
    """6 片数据集根（中止/取消用例：完成序连败后须有从未启动的余量片）。"""
    _write_dataset(tmp_path / "ds6", six=True)
    return str(tmp_path / "ds6")


@pytest.fixture
def eval_setup(tmp_path, root, engine):
    """服务工厂：文件 DB + 评测标签库（∩ gt 非空）+ 临时 eval 输出根。

    失败/慢速注入经 llm 参数换客户端（包装 conftest 的 MOCK_LLM）；6 片
    用例经 dataset_root 换数据集根。teardown 统一等 worker 收尾再解绑库
    引擎——不让 daemon 线程碰已 dispose 的引擎（输出保整洁）。
    """
    from tagplatform.settings import Settings
    from tests.library_fixture import (
        bind_engine,
        library_root,
        unbind_engine,
        write_library,
    )

    bind_engine(engine)
    write_library(library_root(), dirs=_EVAL_DIRS, tags=_EVAL_TAGS)
    made: list[ClosedEvalService] = []

    def _make(llm=MOCK_LLM, dataset_root=None) -> ClosedEvalService:
        # session_factory 参数已随 Task 11 裁定从 ClosedEvalService 删除
        # （服务体内零 DB，该参数零消费者）
        service = ClosedEvalService(
            llm, MOCK_EMBEDDER,
            Settings(dataset_root=dataset_root or root,
                     output_root=str(tmp_path / "outputs")))
        made.append(service)
        return service

    yield _make
    for service in made:
        _drain_active(service)
    unbind_engine(engine)


@pytest.fixture
def svc(eval_setup):
    """默认服务：MOCK_LLM + root（2 片）数据集 + 临时 eval 输出根。"""
    return eval_setup()


def _run_dir(service, run_id) -> Path:
    return Path(service.settings.eval_output_root) / run_id


def _raw_rows(service, run_id) -> list[dict]:
    return json.loads((_run_dir(service, run_id) / "raw_results.json")
                      .read_text(encoding="utf-8"))


def _read_meta(service, run_id) -> dict:
    return json.loads((_run_dir(service, run_id) / "meta.json")
                      .read_text(encoding="utf-8"))


def _await_terminal(service, run_id, timeout=15.0):
    """轮询 get() 至终态，并等 worker 收尾完成（run_id 从活跃集合摘除）。

    终态≠收尾完成：注册表先翻终态，落盘与活跃集合摘除在其后（worker
    的写序，见 service._worker 的 finally 块）；retry 守卫与 meta/report
    读侧都以摘除为准——不等摘除就读盘/重试，在并行压测（xdist 多
    worker CPU 争抢拉宽窗口）下稳定复现 400「运行中」/JSONDecodeError。
    取消后 worker 还要收尾在途片，同样由本等待覆盖。超时 fail 不静默。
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


def test_run_completes_and_writes_artifacts(svc, root):
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    assert svc.get(run_id).status == "succeeded"
    d = Path(svc.settings.eval_output_root) / run_id
    assert (d / "meta.json").exists() and (d / "raw_results.json").exists()
    rows = json.loads((d / "raw_results.json").read_text(encoding="utf-8"))
    assert len(rows) == 2 and all(r["ok"] for r in rows)
    # raw 行契约：gt 向量并入（含无内容片的满表向量），produced 行
    # Phase 3 八键齐全（target 两键 + evidence 列表——多挂载实例维度）
    assert {r["tt"] for r in rows} == {"tt0000001", "tt0000002"}
    for r in rows:
        assert r["gt"] == {"t1": 0.9, "t2": 0.4, "t7": 0.1, "t9": 0.8}
        for p in r["produced"]:
            assert set(p) == {"tag_id", "tag_name", "sf", "confidence",
                              "evidence_count", "target_type",
                              "target_id", "evidence"}
    # 增量进度：每片一行（锁内追加）
    lines = (d / "progress.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    entries = [json.loads(line) for line in lines]
    assert all(e["ok"] and {"tt", "produced", "elapsed_ms"} <= set(e)
               for e in entries)
    # meta 口径快照（dataset/library/prompt/模型/选片/终态计数）
    meta = _read_meta(svc, run_id)
    assert meta["dataset"]["id"] == "emotion"
    assert meta["dataset"]["n_rows"] == 12  # 3 片 × 4 标签（gt 全表，含无内容片）
    assert len(meta["dataset"]["gt_sha8"]) == 8
    assert meta["prompt"] == {"mode": "closed", "version": 7}
    # 2027-01 三档消融：默认档（plot_dialogue_frame）留痕 = 全量口径
    assert meta["input_modality"] == "plot_dialogue_frame"
    assert meta["library"]["n_dirs"] == 1 and meta["library"]["n_tags"] == 4
    assert meta["llm_model"] == "mock-1" and meta["embedding_model"] == "mock"
    # v10：召回策略入 meta（A/B 两臂事后可辨，spec 裁决 12）
    assert meta["closed_recall_mode"] == "per_dir"
    # v11：帧预算入 meta（改 run 输入的旋钮，跨 run 可比性需可辨）
    assert meta["closed_frame_budget"] == 10
    # 在途 LLM 预算留痕（eval-concurrent 2026-12）：起跑快照——排队变慢
    # 归因「当时预算」的口径源
    assert meta["llm_max_inflight"] == svc.settings.llm_max_inflight
    assert meta["movies"] == {"mode": "all", "ids": ["tt0000001", "tt0000002"]}
    assert (meta["status"], meta["done"], meta["total"],
            meta["failed"]) == ("succeeded", 2, 2, 0)
    # 报告三件套与历史扫描终态摘要（含 finished_at）
    assert (d / "report.json").exists() and (d / "report.md").exists() and (d / "metrics.csv").exists()
    state = svc.get(run_id)
    assert state.finished_at is not None
    mine = next(r for r in svc.history() if r["run_id"] == run_id)
    assert mine["status"] == "succeeded" and mine["finished_at"] is not None
    # 记录行五指标（schema v2 新 run：五格全有值——worker 产 schema 2）
    assert mine["p10"] is not None and mine["r10"] is not None
    assert mine["p10_n3"] is not None and mine["r10_n3"] is not None
    assert mine["ndcg10_graded"] is not None
    # meta 档位快照：起跑自定义退役 → 固定三档（用户 spec「只设置三档」）
    assert meta["thetas"] == [0.2, 0.5, 0.8] and meta["ks"] == [10, 15, 20]


def test_meta_records_library_xlsx_source(svc, root):
    """库文件来源留痕：library_xlsx_path/md5 入 meta.library。

    xlsx 库指纹随加载随机（dir_id 每次重新生成），跨 run 不可比对——
    「这次 run 用的哪份库文件」事后只能靠这对字段归因。编排层起跑
    总是传；直接调用方不传时键不出现（保持旧形态，非 None 占位）。"""
    run_id = svc.start(
        "emotion", {"mode": "all"}, library=_eval_library(),
        library_xlsx_path="/mirror/library.xlsx",
        library_xlsx_md5="d41d8cd98f00b204e9800998ecf8427e", wait=True)
    meta = _read_meta(svc, run_id)
    assert meta["library"]["xlsx_path"] == "/mirror/library.xlsx"
    assert meta["library"]["xlsx_md5"] == "d41d8cd98f00b204e9800998ecf8427e"

    run_id2 = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                        wait=True)
    meta2 = _read_meta(svc, run_id2)
    assert "xlsx_path" not in meta2["library"]
    assert "xlsx_md5" not in meta2["library"]


def test_start_meta_records_guard_package(svc, root):
    """起跑守卫包补记（eval-retry 2026-12）：dataset_root 与 tag_universe
    留痕——retry 入场重建口径的守卫基线（spec §4.1）。"""
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       wait=True)
    meta = _read_meta(svc, run_id)
    assert meta["dataset_root"] == root
    # tag_universe = 库∩gt 的 sorted 列表（报告 universe 口径的重建源）
    assert meta["tag_universe"] == ["t1", "t2", "t7", "t9"]


def test_run_uses_run_start_library_snapshot(eval_setup):
    """快照语义验收（Review Focus #4）：run 启动装配一次后变更库行，
    干跑产出不变。

    时序由闸门 LLM 钉死：起跑装配（快照）完成后首片阻塞在 LLM 调用上，
    期间把库行清空；放行后第二片才装配——若装配退回每片读库（回归），
    第二片召回空库必以「候选标签为空」失败，本用例翻红；快照语义下
    两片都用起跑库，产出只含旧库标签。
    """
    from tests.library_fixture import library_root, write_library

    llm = _RecordingGateLLM()
    service = eval_setup(llm=llm)
    llm.hold()
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library())
    write_library(library_root(), dirs=[], tags=[])  # 起跑装配后清空库行
    llm.release()
    state = _await_terminal(service, run_id)
    _drain_active(service)
    assert state.status == "succeeded" and state.failed == 0
    rows = _raw_rows(service, run_id)
    assert len(rows) == 2 and all(r["ok"] for r in rows)
    for row in rows:
        for produced in row["produced"]:
            assert produced["tag_id"] in {"t1", "t2", "t7", "t9"}  # 旧库标签
    meta = _read_meta(service, run_id)
    assert meta["library"]["n_tags"] == 4  # 起跑快照口径，非清空后口径


# ---------------------------------------------------------------- 三路径输入（Task 10）


def test_start_requires_explicit_library(svc):
    """评测链零 DB：起跑库必须显式传入（library 形参），缺省不再回落
    DB——未传 → EvalValidationError（不占 busy 位）。"""
    with pytest.raises(EvalValidationError, match="标签库未就绪"):
        svc.start("emotion", {"mode": "all"})
    assert svc.active_run_ids() == ()


def test_start_uses_passed_library_not_db(eval_setup):
    """库快照来自显式传入（xlsx 桥接），与 DB 当前库无关：DB 换零交集库
    起跑照常（若回落 DB 会以「零交集」拒绝）——评测链零 DB 的服务层验收。"""
    from tests.library_fixture import library_root, write_library

    write_library(library_root(), dirs=_EVAL_DIRS, tags=_DISJOINT_TAGS)
    service = eval_setup()
    run_id = service.start("emotion", {"mode": "all"},
                           library=_eval_library(), wait=True)
    assert service.get(run_id).status == "succeeded"
    meta = _read_meta(service, run_id)
    assert meta["library"]["n_tags"] == 4  # 传入库口径（xlsx 四标签）


def test_start_input_modality_transmits_and_records(svc):
    """三档消融起跑透传：plot 档 → meta.input_modality 留痕、
    prompt.version=7（producer 单臂 v7——v5 腿自带档位裁剪，无帧不再是
    独立模板版本）、produced 行 evidence_count ≤ 2（v5 证据从 relevance
    reason 的 scene_id 引用提取，mock reason 恰引一场景）；默认档
    version=7（现行为红线，另见 test_run_completes）。"""
    with pytest.raises(EvalValidationError, match="input_modality"):
        svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                  input_modality="bogus")

    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       input_modality="plot", wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["input_modality"] == "plot"
    assert meta["prompt"] == {"mode": "closed", "version": 7}
    for r in _raw_rows(svc, run_id):
        for p in r["produced"]:
            assert p["evidence_count"] <= 2  # reason 引用至多一场景（mock 契约）


def test_start_input_modality_default_and_dialogue(svc):
    """plot_dialogue 档：version=7（单臂，档位只裁 relevance 材料）但台词
    保留；默认档留痕 plot_dialogue_frame + version=7；history 行带
    input_modality。"""
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       input_modality="plot_dialogue", wait=True)
    meta = _read_meta(svc, run_id)
    assert meta["input_modality"] == "plot_dialogue"
    assert meta["prompt"] == {"mode": "closed", "version": 7}

    run_id2 = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                        wait=True)
    meta2 = _read_meta(svc, run_id2)
    assert meta2["input_modality"] == "plot_dialogue_frame"
    assert meta2["prompt"] == {"mode": "closed", "version": 7}

    rows = svc.history()
    by_id = {row["run_id"]: row for row in rows}
    assert by_id[run_id]["input_modality"] == "plot_dialogue"
    assert by_id[run_id2]["input_modality"] == "plot_dialogue_frame"


def test_start_explicit_gt_path(svc, root, tmp_path):
    """显式 gt 文件路径：可位于 root/gt 之外（自定义位置照跑）；dataset
    标签沿用传入 id，meta 的 gt_path 如实记显式路径，gt 向量按该文件。"""
    gt = tmp_path / "custom" / "my-gt.csv"
    gt.parent.mkdir()
    gt.write_text("movieId,tagId,relevance\n"
                  "tt0000001,t1,0.9\ntt0000001,t9,0.8\n",
                  encoding="utf-8")
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       gt_path=str(gt), wait=True)
    state = svc.get(run_id)
    assert state.status == "succeeded" and state.total == 1
    meta = _read_meta(svc, run_id)
    assert meta["dataset"]["gt_path"] == str(gt)
    assert meta["dataset"]["id"] == "emotion"
    assert _raw_rows(svc, run_id)[0]["gt"] == {"t1": 0.9, "t9": 0.8}


def test_start_explicit_gt_path_missing_file(svc, root, tmp_path):
    """显式 gt 路径文件不存在 → EvalValidationError（带路径，不占 busy 位）。"""
    with pytest.raises(EvalValidationError, match="gt 数据不存在"):
        svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                  gt_path=str(tmp_path / "nope.csv"))
    assert svc.active_run_ids() == ()


def test_start_dataset_root_request_field(svc, root, root6):
    """dataset_root 起跑参数（第三覆盖入口）：请求根优先于 settings 默认
    与进程 override，快照进 job——worker 按请求根选片与加载内容；请求
    字段不持久化——起跑后服务生效根仍是 override。"""
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       dataset_root=root6, wait=True)
    state = svc.get(run_id)
    # root 只有 2 部 usable；root6 有 6 部——总数证明用的是请求根
    assert state.status == "succeeded" and state.total == 6
    meta = _read_meta(svc, run_id)
    assert meta["dataset"]["gt_path"].startswith(str(root6))

    # 请求根 > 进程 override：override 指 root6（6 部），请求指 root
    # （2 部 usable）——总数 2 证明起跑用的是请求根而非 override
    svc.dataset_root_override = str(root6)
    run_id2 = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                        dataset_root=root, wait=True)
    state2 = svc.get(run_id2)
    assert state2.status == "succeeded" and state2.total == 2
    # 请求字段不持久化：起跑后 override 与生效根仍是 root6
    assert svc.dataset_root_override == str(root6)
    assert svc.effective_root == str(root6)


# ---------------------------------------------------------------- 场景级 run（scene-closed-eval Task 6）

_SCENE_GT_MINIMAL = ("movieId,sceneId,tagId,relevance\n"
                     "tt0000001,scene_001,t1,1.0\n"
                     "tt0000001,scene_001,t2,0.6\n")


def test_closed_scene_run_end_to_end(svc, root):
    """场景 GT + scene 库 + target_scopes=["scene"]：起跑成功 → meta 场景
    口径 + raw 行嵌套 gt + schema 3 报告三件套（跳过影片级 breakdown）+
    历史摘要场景四键（内容五键 None）。"""
    (Path(root) / "gt" / "scene-seed.csv").write_text(
        _SCENE_GT_MINIMAL, encoding="utf-8")
    run_id = svc.start(
        "scene-seed", {"mode": "all"}, library=_scene_eval_library(),
        config=resolve_eval_config(svc.settings,
                                   {"target_scopes": ["scene"]}),
        wait=True)
    assert svc.get(run_id).status == "succeeded"
    d = _run_dir(svc, run_id)
    meta = _read_meta(svc, run_id)
    assert meta["evaluation_scope"] == "scene"
    # dataset 快照（scene 口径）：n_rows=GT 行数（2）、n_movies=全表影片、
    # n_scenes=全表场景；root=起跑快照根（场景明细端点现读 content.json）
    assert meta["dataset"]["n_rows"] == 2
    assert meta["dataset"]["n_movies"] == 1
    assert meta["dataset"]["n_scenes"] == 1
    assert meta["dataset"]["root"] == str(root)
    assert meta["tag_universe"] == ["t1", "t2"]
    assert meta["thetas"] == [0.5, 0.8, 1.0] and meta["ks"] == [1, 2]
    raw = json.loads((d / "raw_results.json").read_text(encoding="utf-8"))
    assert len(raw) == 1
    assert raw[0]["gt"] == {"scene_001": {"t1": 1.0, "t2": 0.6}}
    # 评测过滤生效：场景产出行只挂 GT 声明的场景
    for p in raw[0]["produced"]:
        if p["target_type"] == "scene":
            assert p["target_id"] == "scene_001"
    report = json.loads((d / "report.json").read_text(encoding="utf-8"))
    assert report["schema"] == 3 and report["evaluation_scope"] == "scene"
    assert (d / "report.md").exists() and (d / "metrics.csv").exists()
    assert not (d / "breakdown.json").exists()
    # 历史摘要：场景四键直取主格（θ0.8 K2）恒有值（scene_001 有效），
    # 内容五键 None；meta['evaluation_scope'] 随行带出
    mine = next(r for r in svc.history() if r["run_id"] == run_id)
    assert mine["evaluation_scope"] == "scene"
    assert mine["p2"] is not None and mine["r2"] is not None
    assert mine["ndcg2"] is not None and mine["hit2"] is not None
    for key in ("p10", "r10", "r10_n_valid", "p10_n3", "r10_n3",
                "ndcg10_graded"):
        assert mine[key] is None


def test_closed_scene_gt_scope_mismatch_rejected(svc, root):
    """搭配规则（spec §4.2）：scene GT 必须且只能配 target_scopes=
    ["scene"]——scene GT 配 content/缺省（全三级）粒度 → 400；场景粒度配
    content GT → 400。校验失败不占活跃集合。"""
    (Path(root) / "gt" / "scene-seed.csv").write_text(
        _SCENE_GT_MINIMAL, encoding="utf-8")
    # scene GT + 缺省粒度（None = 全三级，含 content）→ 拒
    with pytest.raises(EvalValidationError, match="搭配"):
        svc.start("scene-seed", {"mode": "all"},
                  library=_scene_eval_library())
    # scene GT + 显式 content 粒度 → 拒
    with pytest.raises(EvalValidationError, match="搭配"):
        svc.start("scene-seed", {"mode": "all"},
                  library=_scene_eval_library(),
                  config=resolve_eval_config(
                      svc.settings, {"target_scopes": ["content"]}))
    assert svc.active_run_ids() == ()
    # 场景粒度配 content GT（emotion 三列）→ 拒
    with pytest.raises(EvalValidationError, match="搭配"):
        svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                  config=resolve_eval_config(
                      svc.settings, {"target_scopes": ["scene"]}))
    assert svc.active_run_ids() == ()


def test_closed_scene_gt_unknown_scene_id_rejected(svc, root):
    """GT 声明 content.json 不存在的 scene_id → 起跑拒绝并列出越权
    (movieId, sceneId)（早失败不静默缩圈，与 select_movies custom 越权
    同款）。"""
    (Path(root) / "gt" / "scene-seed.csv").write_text(
        "movieId,sceneId,tagId,relevance\n"
        "tt0000001,scene_999,t1,1.0\n", encoding="utf-8")
    with pytest.raises(EvalValidationError, match="scene_999"):
        svc.start("scene-seed", {"mode": "all"},
                  library=_scene_eval_library(),
                  config=resolve_eval_config(
                      svc.settings, {"target_scopes": ["scene"]}))
    assert svc.active_run_ids() == ()


# ---------------------------------------------------------------- 角色级 run（character-closed-eval Task 4）

_CHARACTER_GT_MINIMAL = ("movieId,characterId,tagId,relevance\n"
                         "tt0000001,character_001,t1,1.0\n"
                         "tt0000001,character_001,t2,0.6\n")


def test_closed_character_run_end_to_end(svc, root):
    """角色 GT + character 库 + target_scopes=["character"]：起跑成功 →
    meta 角色口径（n_rows/n_movies/n_characters）+ raw 行嵌套 gt + schema 3
    报告三件套（随机基线抽样池 = 库 character 粒度标签数、跳过影片级
    breakdown）+ 历史摘要角色四键（内容五键 None）。

    起跑 config 带 gate_threshold=0.0（合法 per-run 评测字段）：mock 对
    角色腿 relevance 判分恰好全数落门下（场景腿同夹具可过门——prompt 文
    本不同哈希不同），放行才有角色挂载产出行可断言；不改变被测接线（起
    跑分派/universe/meta/终态落盘均与档位无关）。"""
    (Path(root) / "gt" / "character-seed.csv").write_text(
        _CHARACTER_GT_MINIMAL, encoding="utf-8")
    run_id = svc.start(
        "character-seed", {"mode": "all"}, library=_character_eval_library(),
        config=resolve_eval_config(svc.settings,
                                   {"target_scopes": ["character"],
                                    "ranking": {"gate_threshold": 0.0}}),
        wait=True)
    assert svc.get(run_id).status == "succeeded"
    d = _run_dir(svc, run_id)
    meta = _read_meta(svc, run_id)
    assert meta["evaluation_scope"] == "character"
    # dataset 快照（character 口径）：n_rows=GT 行数（2）、n_movies=全表
    # 影片、n_characters=全表角色；root=起跑快照根（角色明细端点现读
    # content.json）
    assert meta["dataset"]["n_rows"] == 2
    assert meta["dataset"]["n_movies"] == 1
    assert meta["dataset"]["n_characters"] == 1
    assert meta["dataset"]["root"] == str(root)
    # universe = GT 标签 ∩ 库 character 粒度标签；θ×K 网格取 mount 常量档
    assert meta["tag_universe"] == ["t1", "t2"]
    assert meta["thetas"] == [0.5, 0.8, 1.0] and meta["ks"] == [1, 2]
    raw = json.loads((d / "raw_results.json").read_text(encoding="utf-8"))
    assert len(raw) == 1
    assert raw[0]["gt"] == {"character_001": {"t1": 1.0, "t2": 0.6}}
    # 角色级无 eval_character_ids 过滤（producer 角色池恒表序前 10）：
    # 角色挂载产出行非空且只挂 GT 声明的角色
    mounted = [p for p in raw[0]["produced"]
               if p["target_type"] == "character"]
    assert mounted
    assert all(p["target_id"] == "character_001" for p in mounted)
    report = json.loads((d / "report.json").read_text(encoding="utf-8"))
    assert report["schema"] == 3 and report["evaluation_scope"] == "character"
    # 随机池留痕：抽样池 = 库 character 粒度标签数（2）——θ0.8 K2 主格
    # E[P]=r/n=1/2=0.5（r=1：仅 t1≥0.8）、E[R]=min(2,2)/2=1.0；退化的
    # 旧口径 n=|relevance|=1 会给出 E[P]=1.0，据此钉死
    primary = next(g for g in report["baselines"]["random"]
                   if g["theta"] == 0.8 and g["k"] == 2)
    assert primary["precision_random"] == 0.5
    assert primary["recall_random"] == 1.0
    assert (d / "report.md").exists() and (d / "metrics.csv").exists()
    assert not (d / "breakdown.json").exists()
    # 历史摘要：角色四键直取主格（θ0.8 K2）恒有值（character_001 有效），
    # 内容五键 None；meta['evaluation_scope'] 随行带出
    mine = next(r for r in svc.history() if r["run_id"] == run_id)
    assert mine["evaluation_scope"] == "character"
    assert mine["p2"] is not None and mine["r2"] is not None
    assert mine["ndcg2"] is not None and mine["hit2"] is not None
    for key in ("p10", "r10", "r10_n_valid", "p10_n3", "r10_n3",
                "ndcg10_graded"):
        assert mine[key] is None


def test_closed_character_gt_scope_mismatch_rejected(svc, root):
    """搭配规则（spec §4.2）：character GT 必须且只能配 target_scopes=
    ["character"]——character GT 配缺省（全三级）/content/scene 粒度 → 400；
    角色粒度配 content GT 与 scene GT → 400。校验失败不占活跃集合。"""
    (Path(root) / "gt" / "character-seed.csv").write_text(
        _CHARACTER_GT_MINIMAL, encoding="utf-8")
    # character GT + 缺省粒度（None = 全三级）→ 拒
    with pytest.raises(EvalValidationError, match="搭配"):
        svc.start("character-seed", {"mode": "all"},
                  library=_character_eval_library())
    # character GT + 显式 content 粒度 → 拒
    with pytest.raises(EvalValidationError, match="搭配"):
        svc.start("character-seed", {"mode": "all"},
                  library=_character_eval_library(),
                  config=resolve_eval_config(
                      svc.settings, {"target_scopes": ["content"]}))
    # character GT + scene 粒度 → 拒
    with pytest.raises(EvalValidationError, match="搭配"):
        svc.start("character-seed", {"mode": "all"},
                  library=_character_eval_library(),
                  config=resolve_eval_config(
                      svc.settings, {"target_scopes": ["scene"]}))
    assert svc.active_run_ids() == ()
    # 角色粒度配 content GT（emotion 三列）→ 拒
    with pytest.raises(EvalValidationError, match="搭配"):
        svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                  config=resolve_eval_config(
                      svc.settings, {"target_scopes": ["character"]}))
    # 角色粒度配 scene GT（scene-seed 四列）→ 拒
    (Path(root) / "gt" / "scene-seed.csv").write_text(
        _SCENE_GT_MINIMAL, encoding="utf-8")
    with pytest.raises(EvalValidationError, match="搭配"):
        svc.start("scene-seed", {"mode": "all"},
                  library=_scene_eval_library(),
                  config=resolve_eval_config(
                      svc.settings, {"target_scopes": ["character"]}))
    assert svc.active_run_ids() == ()


def test_closed_character_gt_beyond_top10_rejected(svc, root):
    """GT 声明表序前 10 之外的角色（characters[] 第 11 个——producer 角色
    池 = `content.content.characters[:10]`，表序 10 之外结构性无产出，标
    了会把打标质量测成角色选择质量）→ 起跑拒绝，越权 (movieId,
    characterId) 全集与「角色超出表序前 10」进文案（早失败不静默缩圈）；
    表序前 10 内的角色照常（同表 character_001 不进越权明细）。校验失败
    不占活跃集合。"""
    # 夹具：content.json 扩到 11 个角色（characters[:10] 之外恰 1 个）
    path = Path(root) / "data" / "tt0000001" / "content.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["content"]["characters"] = [
        {"character_id": f"character_{i:03d}", "name": f"角色{i}"}
        for i in range(1, 12)]
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (Path(root) / "gt" / "character-seed.csv").write_text(
        "movieId,characterId,tagId,relevance\n"
        "tt0000001,character_001,t1,1.0\n"
        "tt0000001,character_011,t1,1.0\n", encoding="utf-8")
    with pytest.raises(EvalValidationError) as exc_info:
        svc.start("character-seed", {"mode": "all"},
                  library=_character_eval_library(),
                  config=resolve_eval_config(
                      svc.settings, {"target_scopes": ["character"]}))
    message = str(exc_info.value)
    # 越权 (movieId, characterId) 全集 + 表序前 10 文案；片内可用角色
    # character_001 不在明细（该片不算「无可用 GT 角色」）
    assert "tt0000001/character_011" in message
    assert "角色超出表序前 10" in message
    assert "character_001" not in message
    assert svc.active_run_ids() == ()


def test_read_summary_character_gate(svc):
    """_read_summary 三形制门：character schema 3 → 角色四键
    p2/r2/ndcg2/hit2 + evaluation_scope=character；scene schema 3 → 仍场景
    口径（行为不变）；schema 2 → 四键与内容五键全 None（版本门不漏挂载
    键）。"""
    out = Path(svc.settings.eval_output_root)
    for run_id, scope in (("run-chargate", "character"),
                          ("run-scenagate", "scene")):
        d = out / run_id
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps(
            {"run_id": run_id, "status": "succeeded", "done": 1,
             "total": 1, "failed": 0,
             "started_at": "2026-12-21T10:00:00+00:00",
             "dataset": {"id": "character-seed" if scope == "character"
                         else "scene-seed"}},
            ensure_ascii=False), encoding="utf-8")
        (d / "report.json").write_text(json.dumps(
            {"schema": 3, "evaluation_scope": scope,
             "grid": [{"theta": 0.8, "k": 2, "n_valid": 1,
                       "precision": 0.5, "recall": 1.0, "ndcg": 0.75,
                       "hit_rate": 1.0}]},
            ensure_ascii=False), encoding="utf-8")
    # run-schema2gate：schema 2（内容级）+ 恰好含 (0.8, 2) 格——版本门
    # 必须不漏读成挂载四键；内容五键的取格 (0.2,10)/(0.8,10) 不在 → 全 None
    d = out / "run-schema2gate"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps(
        {"run_id": "run-schema2gate", "status": "succeeded", "done": 2,
         "total": 2, "failed": 0,
         "started_at": "2026-12-21T10:00:00+00:00",
         "dataset": {"id": "emotion"}}, ensure_ascii=False),
        encoding="utf-8")
    (d / "report.json").write_text(json.dumps(
        {"schema": 2,
         "grid": [{"theta": 0.8, "k": 2, "n_valid": 2, "precision": 0.9,
                   "recall": 0.9, "ndcg": 0.9, "hit_rate": 0.9}]},
        ensure_ascii=False), encoding="utf-8")
    rows = svc.history()
    char_row = next(r for r in rows if r["run_id"] == "run-chargate")
    assert char_row["evaluation_scope"] == "character"
    assert (char_row["p2"], char_row["r2"], char_row["ndcg2"],
            char_row["hit2"]) == (0.5, 1.0, 0.75, 1.0)
    for key in ("p10", "r10", "r10_n_valid", "p10_n3", "r10_n3",
                "ndcg10_graded"):
        assert char_row[key] is None
    scene_row = next(r for r in rows if r["run_id"] == "run-scenagate")
    assert scene_row["evaluation_scope"] == "scene"
    assert (scene_row["p2"], scene_row["r2"], scene_row["ndcg2"],
            scene_row["hit2"]) == (0.5, 1.0, 0.75, 1.0)
    for key in ("p10", "r10", "r10_n_valid", "p10_n3", "r10_n3",
                "ndcg10_graded"):
        assert scene_row[key] is None
    schema2_row = next(r for r in rows if r["run_id"] == "run-schema2gate")
    # 手造 meta 无 evaluation_scope、schema 2 摘要门不出该键 → None
    # （meta 兜底口径——真实 schema 2 run 的 meta 会写 "content"）
    assert schema2_row["evaluation_scope"] is None
    # schema 2 摘要门不出挂载键（键缺位——API 层 pydantic 默认 None 兜底
    # ，与内容五键 None 语义一致）；内容五键取格 (0.2,10)/(0.8,10) 不在
    # → None
    for key in ("p2", "r2", "ndcg2", "hit2"):
        assert key not in schema2_row
    for key in ("p10", "r10", "r10_n_valid", "p10_n3", "r10_n3",
                "ndcg10_graded"):
        assert schema2_row[key] is None


def test_closed_character_run_retry_rejected(svc, root):
    """角色级 run 原地重试显式拒（镜像 scene 修复波 M-4）：守卫链最前给
    准确文案——重试链按内容级形制装配（load_gt_file 对角色四列表会先撞
    「原评测 gt 不可读」的误导文案），角色级 universe 重建未接。"""
    (Path(root) / "gt" / "character-seed.csv").write_text(
        _CHARACTER_GT_MINIMAL, encoding="utf-8")
    run_id = svc.start("character-seed", {"mode": "all"},
                       library=_character_eval_library(),
                       config=resolve_eval_config(
                           svc.settings, {"target_scopes": ["character"]}),
                       wait=True)
    assert svc.get(run_id).status == "succeeded"
    with pytest.raises(EvalValidationError, match="角色级 run 暂不支持原地重试"):
        svc.retry(run_id)
    assert svc.active_run_ids() == ()


def test_delete_terminal_run_removes_disk_and_registry(svc):
    """删除终态 run：磁盘 run 目录、注册表、历史列表三处一并清除。"""
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    _drain_active(svc)  # worker 完全收尾（active 位释放）
    assert svc.delete(run_id) is True
    assert svc.get(run_id) is None
    assert not _run_dir(svc, run_id).exists()
    assert all(r["run_id"] != run_id for r in svc.history())


def test_delete_active_run_refused(eval_setup):
    """运行中不可删（active 位守卫——worker 在跑或在收尾落盘均算活跃）。"""
    gate = _RecordingGateLLM()
    gate.hold()
    service = eval_setup(llm=gate)
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library())
    try:
        with pytest.raises(RunActiveError):
            service.delete(run_id)
        assert _run_dir(service, run_id).exists()
    finally:
        gate.release()
    _await_terminal(service, run_id)
    _drain_active(service)


def test_delete_unknown_returns_false(svc):
    assert svc.delete("run-nope") is False


def test_delete_interrupted_disk_residual(svc):
    """进程死亡残留（磁盘 status=running、注册表无）= interrupted，可删。"""
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    with svc._lock:
        svc._runs.pop(run_id)
    assert svc.delete(run_id) is True
    assert not _run_dir(svc, run_id).exists()


def test_delete_path_traversal_returns_false(svc):
    """run_id 路径越界形态（../）按不存在处理，绝不对输出根外动手。"""
    assert svc.delete("../outside") is False


def test_delete_dot_and_nested_rejected(svc):
    """「解析后等于根」与嵌套段形态按不存在处理（终审 Critical）：
    delete(".") 曾把整个 eval_output_root 连同全部 run 目录 rmtree 清空。"""
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    _drain_active(svc)
    assert svc.delete(".") is False
    assert svc.delete("a/b") is False
    # 爆炸半径核验：输出根与已完成 run 均完好（守卫放行即全灭）
    root_dir = Path(svc.settings.eval_output_root)
    assert root_dir.exists()
    assert _run_dir(svc, run_id).exists()


def test_db_zero_writes(engine, svc, root):  # Review Focus 3
    svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    with engine.connect() as con:
        # 评测零 DB 写入红线：业务表无新增行（tag_catalog/tag_define 为
        # 夹具预置的标签库，不计入——四表收口后评测可写的只剩标签数据两表）
        for table in ("pre_asset_tag", "asset_tag"):
            assert con.execute(text(f"select count(*) from {table}")).scalar() == 0


def test_intersection_empty_rejected(svc, root):  # Review Focus 2
    """库∩gt 零交集拒绝：传入零交集库（xlsx 桥接的 _DISJOINT_TAGS）→
    EvalValidationError（DB 侧写不写零交集库都不影响——评测链零 DB）。"""
    from tests.library_fixture import library_root, write_library

    write_library(library_root(), dirs=_EVAL_DIRS, tags=_DISJOINT_TAGS)
    with pytest.raises(EvalValidationError):
        svc.start("emotion", {"mode": "all"},
                  library=_eval_library(tags=_DISJOINT_TAGS), wait=True)
    assert svc.active_run_ids() == ()  # 校验失败不占活跃集合


def test_single_movie_failure_records_and_continues(eval_setup, root):
    failer = _FailMovieLLM("tt0000002")
    service = eval_setup(failer)
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    state = service.get(run_id)
    assert state.status == "succeeded" and state.failed == 1
    rows = _raw_rows(service, run_id)
    bad = next(r for r in rows if r["tt"] == "tt0000002")
    assert bad["ok"] is False and bad["error"]
    good = next(r for r in rows if r["tt"] == "tt0000001")
    assert good["ok"] is True
    # 重试语义钉死：失败片共 1 + RETRY_PER_MOVIE 次尝试（每次首发调用即抛）
    assert (sum(1 for r in failer.failed_calls
                if r.endswith(":tt0000002")) == 1 + RETRY_PER_MOVIE)
    # 失败片的进度行带 error 键（增量落盘里失败也可见）
    entries = [json.loads(line) for line in
               (_run_dir(service, run_id) / "progress.jsonl")
               .read_text(encoding="utf-8").splitlines()]
    assert "error" in next(e for e in entries if e["tt"] == "tt0000002")
    assert "error" not in next(e for e in entries if e["tt"] == "tt0000001")


def test_six_movies_full_run_default_concurrency(eval_setup, root6):
    # 默认并发 4 × 6 片：滑窗补位提交两波（131 部全量评测的实际路径）
    service = eval_setup(dataset_root=root6)
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    state = service.get(run_id)
    assert state.status == "succeeded"
    assert state.done == state.total == 6 and state.failed == 0
    assert len(_raw_rows(service, run_id)) == 6


def test_consecutive_failures_abort(eval_setup, root6):
    service = eval_setup(_FailAllLLM(), dataset_root=root6)
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library(),
                          concurrency=1, wait=True)
    state = service.get(run_id)
    assert state.status == "aborted"
    assert state.done < state.total
    # 滑动提交：完成序 5 连败即停，第 6 部从未进池（并发 1 下确定）
    assert state.done == ABORT_CONSECUTIVE
    assert state.failed == ABORT_CONSECUTIVE
    assert len(_raw_rows(service, run_id)) == ABORT_CONSECUTIVE
    meta = _read_meta(service, run_id)
    assert meta["status"] == "aborted" and meta["done"] < meta["total"]


def test_cap_rejects_above_limit(eval_setup, root):
    """cap 准入（eval-concurrent 2026-12）：eval_max_active_runs=1 时第二
    个 start 抛 RunBusyError（文案含「已达上限」与活跃 run_id）——单活跃
    限制由 cap 接管，校验段最后一位与 409 映射不动。"""
    service = eval_setup(_SlowLLM())
    service.settings.eval_max_active_runs = 1
    r1 = service.start("emotion", {"mode": "all"}, library=_eval_library())  # wait=False
    try:
        with pytest.raises(RunBusyError) as exc:
            service.start("emotion", {"mode": "all"}, library=_eval_library())
        assert "已达上限" in str(exc.value)
        assert r1 in str(exc.value)  # detail 带活跃 run_id（409 文案契约）
    finally:
        assert service.cancel(r1) is True
        _await_terminal(service, r1)  # 在途片跑完再退出（teardown 不碰活线程）


def test_parallel_runs_both_complete(eval_setup, root):
    """多活跃 run（D1=B）：cap 内两个 run 并行起跑，各自终态互不干扰，
    产物目录按 run_id 隔离互不覆盖——隔离本就 run_id 键控，放开的是准入。"""
    service = eval_setup(_SlowLLM())
    r1 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    r2 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    assert service.active_run_ids() == (r1, r2)  # 集合顺序=起跑序
    s1 = _await_terminal(service, r1)
    s2 = _await_terminal(service, r2)
    assert s1.status == "succeeded" and s2.status == "succeeded"
    _drain_active(service)  # 终态先进注册表后落盘——等写盘收尾再读产物
    # 双 run 产物目录互不覆盖
    d1 = Path(service.settings.eval_output_root) / r1
    d2 = Path(service.settings.eval_output_root) / r2
    assert (d1 / "raw_results.json").exists() and (d2 / "raw_results.json").exists()


def test_terminal_clears_active_set_and_restarts(eval_setup, root):
    # 终态（worker 兜底路径）后集合必须清空，否则 start 永久 409
    service = eval_setup(_FailAllLLM())
    r1 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    _await_terminal(service, r1)
    _drain_active(service)
    assert service.active_run_ids() == ()
    r2 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    assert service.active_run_ids() == (r2,)
    assert service.cancel(r2) is True


def test_peer_counts_toward_cap(eval_setup, root):
    """全形态合计：对端 probe 的活跃计数参与 cap（互斥语义退役为合计）；
    probe 契约 = tuple（Task 6 终接），None 仅出现在零装配默认态。"""
    service = eval_setup(_SlowLLM())
    service.settings.eval_max_active_runs = 2
    service.busy_probe = lambda: ("run-peer-x",)
    r1 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    with pytest.raises(RunBusyError):  # 自有 1 + 对端 1 = 2 达上限
        service.start("emotion", {"mode": "all"}, library=_eval_library())
    service.busy_probe = lambda: ()  # 对端空闲（空 tuple）：未达上限可起
    r2 = service.start("emotion", {"mode": "all"}, library=_eval_library())
    assert service.active_run_ids() == (r1, r2)


def test_cancel_keeps_completed_results(eval_setup, root6):
    service = eval_setup(_SlowLLM(), dataset_root=root6)
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library(),
                          concurrency=1)
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline and service.get(run_id).done < 1:
        time.sleep(0.01)
    assert service.get(run_id).done >= 1
    assert service.cancel(run_id) is True
    state = _await_terminal(service, run_id)
    _drain_active(service)  # 终态先进注册表后落盘——等写盘收尾再读产物
    assert state.status == "cancelled"
    rows = _raw_rows(service, run_id)
    assert len(rows) < state.total
    assert rows and rows[0]["ok"] is True and rows[0]["gt"]  # 已完成片保留
    meta = _read_meta(service, run_id)
    assert meta["status"] == "cancelled" and meta["done"] < meta["total"]


# ---------------------------------------------------------------- 报告组装（Task 5）

_GT2 = {
    "m1": {"t1": 0.9, "t2": 0.5, "t3": 0.1},
    "m2": {"t1": 0.2, "t2": 0.8, "t3": 0.6},
    "m3": {"t5": 0.7},  # gt∩universe 为空 → invalid 样本
}
_UNIVERSE = ["t1", "t2", "t3"]


def _movie(tt, produced, *, ok=True, error=None):
    """手构 MovieResult（报告组装单测不需要服务/DB/LLM）。"""
    return MovieResult(tt=tt, title=f"title-{tt}", ok=ok, error=error,
                       produced=produced, elapsed_ms=1)


def _prow(tag_id, sf):
    """produced 行（五键契约；sf 可乱序——assemble 需防御性再排）。"""
    return {"tag_id": tag_id, "tag_name": f"名-{tag_id}", "sf": sf,
            "confidence": 0.5, "evidence_count": 1}


def _meta(**extra):
    base = {"status": "succeeded", "done": 3, "total": 3, "failed": 0}
    base.update(extra)
    return base


def test_report_grid_matches_metrics_module():
    # 同一批 MovieResult 喂 assemble_report，与手工构造 ClosedSample 喂
    # evaluate_closed：格值必须同数（服务层只做样本构造，指标只属于指标模块）
    results = [
        _movie("m1", [_prow("t1", 0.9), _prow("t2", 0.5)]),
        _movie("m2", [_prow("t2", 0.8), _prow("t1", 0.2), _prow("t3", 0.55)]),  # 乱序
        _movie("m3", [_prow("t5", 0.8)]),  # t5 交集外 → no_gt；gt∩universe 空 → invalid
    ]
    report = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                             meta=_meta())
    samples = [
        ClosedSample(ranked=("t1", "t2"), relevance=_GT2["m1"],
                     system_scores={"t1": 0.9, "t2": 0.5}, label="m1"),
        ClosedSample(ranked=("t2", "t3", "t1"), relevance=_GT2["m2"],
                     system_scores={"t2": 0.8, "t1": 0.2, "t3": 0.55}, label="m2"),
        ClosedSample(ranked=(), relevance={}, system_scores={}, label="m3"),
    ]
    expected = evaluate_closed(samples, thetas=(0.5,), ks=(5,))
    cell = next(g for g in report["grid"]
                if g["theta"] == 0.5 and g["k"] == 5)
    exp = expected.grid[0]
    assert cell["precision"] == pytest.approx(exp.precision)
    assert cell["recall"] == pytest.approx(exp.recall)
    assert cell["precision_random"] == pytest.approx(exp.precision_random)
    assert cell["recall_random"] == pytest.approx(exp.recall_random)
    # nDCG 对账迁独立节（schema v2；格内键退役——见
    # test_report_v2_reconciles_with_metrics_module 的三节逐值对账）
    cont = next(g for g in report["ndcg"]["continuous"] if g["k"] == 5)
    exp_cont = next(g for g in expected.ndcg_continuous if g.k == 5)
    assert cont["ndcg"] == pytest.approx(exp_cont.ndcg)
    # 聚合侧同口径：coverage/Spearman 与 ClosedReport 一致；核算含 invalid/no_gt
    assert report["coverage"]["median"] == pytest.approx(expected.coverage_median)
    assert report["spearman"]["macro"] == pytest.approx(expected.spearman_macro)
    assert report["sample_accounting"] == {"total": 3, "ok": 3, "failed": 0,
                                           "invalid": 1, "no_gt": 1}


def test_report_content_scope_filters_non_content_rows():
    # 多粒度 run：scene/character 实例行不得混入内容级 ranked（拍板修复）
    produced = [
        {**_prow("t1", 0.9), "target_type": "content", "target_id": "m1"},
        {**_prow("t2", 0.95), "target_type": "scene", "target_id": "scene_001"},
        {**_prow("t3", 0.85), "target_type": "character", "target_id": "char_001"},
    ]
    mixed = assemble_report([_movie("m1", produced)], _GT2, _UNIVERSE,
                            (0.5,), (2,), meta=_meta(done=1, total=1))
    pure = assemble_report([_movie("m1", [{**_prow("t1", 0.9),
                                           "target_type": "content",
                                           "target_id": "m1"}])],
                           _GT2, _UNIVERSE, (0.5,), (2,),
                           meta=_meta(done=1, total=1))
    # 混入行剔除后，格值与纯 content run 逐字节同数
    assert [g["precision"] for g in mixed["grid"]] == \
        [g["precision"] for g in pure["grid"]]
    assert [g["recall"] for g in mixed["grid"]] == \
        [g["recall"] for g in pure["grid"]]
    # 被剔除的非交集行计入 no_gt（剔除行计数不丢）
    assert mixed["sample_accounting"]["no_gt"] == \
        pure["sample_accounting"]["no_gt"] + 2


def test_prior_baseline_present():
    # 先验序钉死：tag_universe 按 gt 全影片均值降序（并列 tag_id 字典序）。
    # 均值（gt 全表）：t1=0.55、t2=0.65、t3=0.35 → 先验序 (t2, t1, t3)
    results = [
        _movie("m1", [_prow("t1", 0.9)]),
        _movie("m2", [_prow("t3", 0.3)]),
    ]
    report = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                             meta=_meta(done=2, total=2))
    prior = report["baselines"]["prior"]
    assert prior["grid"]  # 非空：先验样本与系统同机制算出的完整网格
    prior_samples = [
        ClosedSample(ranked=("t2", "t1", "t3"), relevance=_GT2[m],
                     system_scores={"t2": 0.65, "t1": 0.55, "t3": 0.35},
                     label=m)
        for m in ("m1", "m2")
    ]
    expected = evaluate_closed(prior_samples, thetas=(0.5,), ks=(5,))
    cell = next(g for g in prior["grid"]
                if g["theta"] == 0.5 and g["k"] == 5)
    exp = expected.grid[0]
    assert cell["precision"] == pytest.approx(exp.precision)
    assert cell["recall"] == pytest.approx(exp.recall)
    # 先验侧新节（schema v2）：n_grid 与 ndcg 同机制同形（口径统一 2026-12-02：
    # P=hits/K、R=hits/实际窗大小）
    exp_ng = next(g for g in expected.n_grid if g.k == 5 and g.n == 1)
    got_ng = next(g for g in prior["n_grid"]
                  if g["k"] == 5 and g["n"] == 1)
    assert got_ng["r"] == pytest.approx(exp_ng.r)
    exp_graded = next(g for g in expected.ndcg_graded
                      if (g.lo, g.hi, g.k) == (0.2, 0.8, 5))
    got_graded = next(g for g in prior["ndcg"]["graded"]
                      if (g["lo"], g["hi"], g["k"]) == (0.2, 0.8, 5))
    assert got_graded["ndcg"] == pytest.approx(exp_graded.ndcg)


def test_universe_filtering_no_gt_counted():  # spec §5 保护原则
    # 产出行含 tag_universe 外的标签（且 sf 更高）：该行不进 ranked
    # （P 值与"从未产出过它"完全相同——白给 precision/冤枉 recall 都不要），
    # 只计入 sample_accounting.no_gt
    with_outside = [_movie("m1", [_prow("tX", 0.95), _prow("t1", 0.9)])]
    without = [_movie("m1", [_prow("t1", 0.9)])]
    meta = _meta(done=1, total=1)
    a = assemble_report(with_outside, _GT2, _UNIVERSE, (0.5,), (5,), meta=meta)
    b = assemble_report(without, _GT2, _UNIVERSE, (0.5,), (5,), meta=meta)
    assert a["sample_accounting"]["no_gt"] == 1
    assert b["sample_accounting"]["no_gt"] == 0
    assert a["grid"] == b["grid"]  # tX 不占 K 位、不进任何指标
    assert a["coverage"] == b["coverage"]
    assert a["spearman"] == b["spearman"]


def test_partial_run_banner():  # Review Focus 5
    results = [_movie("m1", [_prow("t1", 0.9)])]
    cancelled = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                                meta=_meta(status="cancelled", done=1, total=2))
    assert cancelled["banner"] is not None and "部分运行" in cancelled["banner"]
    # 样本核算响亮：成功 1 / 总 2（不允许悄悄缩水）
    acc = cancelled["sample_accounting"]
    assert acc["ok"] < acc["total"] and (acc["total"], acc["ok"]) == (2, 1)
    # succeeded 但 done<total（取消/中止后仍有未跑余量）同样不可横比
    shrank = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                             meta=_meta(done=1, total=2))
    assert shrank["banner"] is not None
    # 全量成功 → 无 banner
    full = assemble_report([_movie("m1", [_prow("t1", 0.9)]),
                            _movie("m2", [_prow("t2", 0.8)])],
                           _GT2, _UNIVERSE, (0.5,), (5,),
                           meta=_meta(done=2, total=2))
    assert full["banner"] is None


def test_failure_rate_warning():
    gt10 = {f"m{i}": dict(_GT2["m1"]) for i in range(10)}
    results = ([_movie(f"m{i}", [_prow("t1", 0.9)]) for i in range(8)]
               + [_movie("m8", [], ok=False, error="RuntimeError: 注入甲"),
                  _movie("m9", [], ok=False, error="RuntimeError: 注入乙")])
    report = assemble_report(results, gt10, _UNIVERSE, (0.5,), (5,),
                             meta=_meta(done=10, total=10, failed=2))
    assert report["warning"] is not None  # 2/10 = 20% > 10%
    assert report["failed_movies"] == [
        {"tt": "m8", "error": "RuntimeError: 注入甲"},
        {"tt": "m9", "error": "RuntimeError: 注入乙"}]
    clean = assemble_report(results[:8], gt10, _UNIVERSE, (0.5,), (5,),
                            meta=_meta(done=8, total=8))
    assert clean["warning"] is None and clean["failed_movies"] == []


def test_report_md_and_csv_written(tmp_path):
    results = [_movie("m1", [_prow("t1", 0.9), _prow("t2", 0.5)]),
               _movie("m2", [_prow("t2", 0.8), _prow("t3", 0.55)])]
    meta = {"status": "succeeded", "done": 2, "total": 2, "failed": 0,
            "llm_model": "mock-1", "embedding_model": "mock",
            "prompt": {"mode": "closed", "version": 1},
            "library": {"version": 7, "n_dirs": 1, "n_tags": 4},
            "dataset": {"id": "emotion", "gt_sha8": "abcd1234"}}
    report = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,), meta=meta)
    assert report["calibre"] == {"llm_model": "mock-1",
                                 "embedding_model": "mock",
                                 "prompt_version": 1, "library_version": 7,
                                 "input_modality": None,
                                 "dataset_id": "emotion", "gt_sha8": "abcd1234"}
    run_dir = tmp_path / "run-x"
    run_dir.mkdir()
    write_report(run_dir, report)
    assert all((run_dir / name).exists()
               for name in ("report.json", "report.md", "metrics.csv"))
    md = (run_dir / "report.md").read_text(encoding="utf-8")
    assert md == render_report_md(report)
    assert "| θ |" in md and "银标准" in md and "mock-1" in md
    assert "N×K 网格" in md and "nDCG（三档分级" in md
    lines = (run_dir / "metrics.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == ("section,theta,k,n_mult,lo,hi,metric,macro,"
                        "ci_low,ci_high,random_baseline")
    rows = [line.split(",") for line in lines[1:]]
    # θ1×K1 → grid 2 行（P/R）；n_grid 1K×3N → 3 格 × 2 指标 = 6 行；
    # ndcg 1+3 行
    assert len(rows) == 12
    assert {r[0] for r in rows} == {"grid", "n_grid", "ndcg"}
    assert not any(r[0] == "grid" and r[6] == "ndcg" for r in rows)
    assert any(r[0] == "n_grid" and r[6] == "r" for r in rows)  # 口径统一后单 R
    assert any(r[0] == "ndcg" and r[3] == "" and r[6] == "ndcg"
               for r in rows)  # 连续行 n_mult 空
    assert any(r[0] == "ndcg" and r[4] == "0.2" and r[5] == "0.8"
               for r in rows)


# ---------------------------------------------------------------- 报告 schema v2（报告重设计 Task 3）

def _report_v2_fixture():
    """schema v2 测试公共夹具：2 成功片 + m3 无交集（invalid）。"""
    results = [
        _movie("m1", [_prow("t1", 0.9), _prow("t2", 0.5)]),
        _movie("m2", [_prow("t2", 0.8), _prow("t1", 0.2), _prow("t3", 0.55)]),
        _movie("m3", [_prow("t5", 0.8)]),
    ]
    return assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                           meta=_meta())


def test_report_schema_v2_sections():
    report = _report_v2_fixture()
    assert report["schema"] == 2
    # θ 网格格内 nDCG 退役（nDCG 迁独立节）
    assert "ndcg" not in report["grid"][0]
    assert "ndcg_ci" not in report["grid"][0]
    # n_grid 键齐 + 手算锚（k=5, n=1：窗=各自全 gt——m1 窗 {t1,t2,t3} 3 标签、
    # m2 窗 {t1,t2,t3}；口径统一 2026-12-02：P=hits/K 固定、R=hits/实际窗大小）
    ng = next(g for g in report["n_grid"] if g["k"] == 5 and g["n"] == 1)
    assert {"k", "n", "n_valid", "p", "p_ci", "r", "r_ci", "hits",
            "p_random", "r_random"} <= set(ng)
    # m1：top5=(t1,t2) → hits 2：P=2/5、R=2/3（窗大小 3）
    # m2：top5=(t2,t3,t1) → hits 3：P=3/5、R=1.0（窗大小 3）
    assert ng["n_valid"] == 2 and ng["hits"] == 5
    assert ng["p"] == pytest.approx((2 / 5 + 3 / 5) / 2)
    assert ng["r"] == pytest.approx((2 / 3 + 1.0) / 2)
    # ndcg 节：连续 + 三档（缺省 pairs 含 (0.2,0.8)）
    cont = next(g for g in report["ndcg"]["continuous"] if g["k"] == 5)
    assert cont["lo"] is None and cont["hi"] is None
    graded = next(g for g in report["ndcg"]["graded"]
                  if (g["lo"], g["hi"], g["k"]) == (0.2, 0.8, 5))
    assert "ndcg_random" in graded and "n_valid" in graded
    # baselines.prior 由裸列表改三节 dict（与系统节同形）
    prior = report["baselines"]["prior"]
    assert {"grid", "n_grid", "ndcg"} <= set(prior)
    assert "ndcg" not in prior["grid"][0]


def test_report_v2_reconciles_with_metrics_module():
    # 对账模式照搬 test_report_grid_matches_metrics_module：n_grid/ndcg 节
    # 与手工 ClosedSample 喂 evaluate_closed 逐值相等（服务层零指标逻辑）
    report = _report_v2_fixture()
    samples = [
        ClosedSample(ranked=("t1", "t2"), relevance=_GT2["m1"],
                     system_scores={"t1": 0.9, "t2": 0.5}, label="m1"),
        ClosedSample(ranked=("t2", "t3", "t1"), relevance=_GT2["m2"],
                     system_scores={"t2": 0.8, "t1": 0.2, "t3": 0.55},
                     label="m2"),
        ClosedSample(ranked=(), relevance={}, system_scores={}, label="m3"),
    ]
    expected = evaluate_closed(samples, thetas=(0.5,), ks=(5,))
    exp_ng = next(g for g in expected.n_grid if g.k == 5 and g.n == 1)
    got_ng = next(g for g in report["n_grid"] if g["k"] == 5 and g["n"] == 1)
    assert got_ng["p"] == pytest.approx(exp_ng.p)
    assert got_ng["r"] == pytest.approx(exp_ng.r)
    assert got_ng["hits"] == exp_ng.hits
    exp_graded = next(g for g in expected.ndcg_graded
                      if (g.lo, g.hi, g.k) == (0.2, 0.8, 5))
    got_graded = next(g for g in report["ndcg"]["graded"]
                      if (g["lo"], g["hi"], g["k"]) == (0.2, 0.8, 5))
    assert got_graded["ndcg"] == pytest.approx(exp_graded.ndcg)
    assert got_graded["n_valid"] == exp_graded.n_valid
    exp_cont = next(g for g in expected.ndcg_continuous if g.k == 5)
    got_cont = next(g for g in report["ndcg"]["continuous"] if g["k"] == 5)
    assert got_cont["ndcg"] == pytest.approx(exp_cont.ndcg)


def test_csv_v2_header_and_rows(tmp_path):
    import csv as _csv
    report = _report_v2_fixture()
    run_dir = tmp_path / "run-v2"
    run_dir.mkdir()
    write_report(run_dir, report)
    with open(run_dir / "metrics.csv", encoding="utf-8") as f:
        rows = list(_csv.reader(f))
    assert rows[0] == ["section", "theta", "k", "n_mult", "lo", "hi",
                       "metric", "macro", "ci_low", "ci_high",
                       "random_baseline"]
    # 三节行都在：grid（P/R 两行/格）、n_grid（口径统一后 P/R 两指标/格）、
    # ndcg（连续+三档）
    assert {r[0] for r in rows[1:]} == {"grid", "n_grid", "ndcg"}
    assert any(r[0] == "n_grid" and r[6] == "r" for r in rows[1:])
    assert not any(r[0] == "n_grid" and r[6] in ("r_fixk", "r_gtwin")
                   for r in rows[1:])  # 双 R 列已统一为单 r
    assert any(r[0] == "ndcg" and r[4] == "" for r in rows[1:])       # 连续行
    assert any(r[0] == "ndcg" and r[4] == "0.2" and r[5] == "0.8"
               for r in rows[1:])
    # grid 行不再有 ndcg metric
    assert not any(r[0] == "grid" and r[6] == "ndcg" for r in rows[1:])


def test_md_v2_renders_new_sections_no_keyerror():
    report = _report_v2_fixture()
    md = render_report_md(report)
    assert "θ×K 网格" in md
    assert "N×K 网格" in md
    assert "nDCG" in md
    assert "先验基线" in md and "银标准" in md


# ---- 整库直选 run 的报告（打标策略留痕 → strategy 键、说明行、版本前缀）----
# 设计稿 docs/superpowers/specs/2026-12-20-closed-direct-select-design.md
# 「报告」一节：报告的计算代码不变，只在直选 run 上加说明。

def test_report_direct_strategy_note():
    """直选 run 的报告带 strategy 键与说明行；多腿打分 run 与无 config 的
    老 run 都没有（管线报告内容不变）。"""
    results = [_movie("m1", [_prow("t1", 1.0), _prow("t2", 1.0)])]
    direct = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                             meta=_meta(config={"strategy": "direct"}))
    assert direct["strategy"] == "direct"
    md = render_report_md(direct)
    assert "整库直选 run" in md and "nDCG 与 Spearman" in md
    for meta in (_meta(config={"strategy": "pipeline"}), _meta()):
        report = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                                 meta=meta)
        assert "strategy" not in report
        assert "整库直选" not in render_report_md(report)


def test_report_md_prompt_version_prefix():
    """口径一栏的 prompt 版本：整数前面带「v」（v7），字符串原样显示
    （direct-1，不出现 vdirect-1）。"""
    results = [_movie("m1", [_prow("t1", 0.9)])]
    direct = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                             meta=_meta(prompt={"version": "direct-1"}))
    md = render_report_md(direct)
    assert "prompt direct-1" in md and "vdirect-1" not in md
    pipeline = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                               meta=_meta(prompt={"version": 7}))
    assert "prompt v7" in render_report_md(pipeline)


# ---- 补充用例：说明行位置、非直选 trace 不出说明行、版本前缀的类型
# 参数化 ----

def test_report_direct_note_line_after_banner_and_warning():
    """说明行的位置与全文：标题、banner、warning 之后（各隔一个空行）、
    「样本核算」之前，是一行以「> ℹ 」起头的引用，文案逐字。"""
    gt10 = {f"m{i}": dict(_GT2["m1"]) for i in range(10)}
    results = ([_movie(f"m{i}", [_prow("t1", 1.0)]) for i in range(8)]
               + [_movie("m8", [], ok=False, error="RuntimeError: 注入甲"),
                  _movie("m9", [], ok=False, error="RuntimeError: 注入乙")])
    report = assemble_report(
        results, gt10, _UNIVERSE, (0.5,), (5,),
        meta=_meta(config={"strategy": "direct"}, status="aborted",
                   done=10, total=10, failed=2))
    assert report["banner"] and report["warning"]  # 前置：两条头部提示都在
    lines = render_report_md(report).splitlines()
    assert lines[:5] == ["# 闭环排序评测报告", "",
                         f"> ⚠ {report['banner']}", "",
                         f"> ⚠ {report['warning']}"]
    assert lines[5:8] == [
        "",
        "> ℹ 整库直选 run：产出标签分数相同（均为 1），落盘顺序为标签"
        " ID 顺序；nDCG 与 Spearman 两栏不反映模型给出的排序，P、R 各表"
        "不受影响。",
        ""]
    assert lines[8].startswith("样本核算：")


@pytest.mark.parametrize("config", [
    # 有 config 留痕、但没有 strategy 键：per-run 配置留痕（meta_config）已
    # 有、打标策略字段尚未加入时起的 run 都是这种形态
    {"recall": {"recall_mode": "per_dir"}, "target_scopes": None},
    # config 不是字典：读侧容错口径（与 ClosedEvalService.history 相同）
    ["not", "a", "dict"],
])
def test_report_no_strategy_key_without_direct_trace(config):
    """留痕不指向直选的报告不带 strategy 键与说明行：config 是字典但没有
    strategy 键、config 不是字典，两种形态都按「无留痕」处理，不抛异常。"""
    results = [_movie("m1", [_prow("t1", 1.0)])]
    report = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                             meta=_meta(config=config))
    assert "strategy" not in report
    assert "整库直选" not in render_report_md(report)


# ---- recall_order 召回序直通说明行（2026-12-28 对照臂） ----

def test_report_note_recall_order_present():
    """直通 run 的报告带 ranking_passthrough 键与说明行（无阈直取口径
    标注——排序分数全 1 的语义随行说清）。"""
    results = [_movie("m1", [_prow("t1", 1.0), _prow("t2", 1.0)])]
    report = assemble_report(
        results, _GT2, _UNIVERSE, (0.5,), (5,),
        meta=_meta(config={"ranking": {"strategies": [
            {"type": "recall_order"}]}}))
    assert report["ranking_passthrough"] is True
    md = render_report_md(report)
    assert "召回序直通 run" in md and "无阈直取" in md


def test_report_note_recall_order_absent_for_normal_ranking():
    """普通排序组合（含直选 run）不带直通键与说明行——触发面恰为
    ranking.strategies 含 recall_order。"""
    results = [_movie("m1", [_prow("t1", 1.0)])]
    for config in ({"ranking": {"strategies": [
                        {"type": "relevance_est"}, {"type": "llm_rank"}]}},
                   {"strategy": "direct"},
                   {"ranking": {"strategies": [
                       {"type": "llm_rank"}]}}):
        report = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                                 meta=_meta(config=config))
        assert "ranking_passthrough" not in report
        assert "召回序直通" not in render_report_md(report)


def test_report_note_recall_order_hardened_shapes():
    """检测加固（deferred minor 1）：config 是字典但 ranking 子组为 truthy
    非 dict（手工改/外来 meta 形态）→ 按无留痕处理，不抛异常。"""
    results = [_movie("m1", [_prow("t1", 1.0)])]
    for bad in (["not", "a", "dict"], "recall_order", 3):
        report = assemble_report(
            results, _GT2, _UNIVERSE, (0.5,), (5,),
            meta=_meta(config={"ranking": bad}))
        assert "ranking_passthrough" not in report
        assert "召回序直通" not in render_report_md(report)


def test_report_note_recall_order_skipped_for_direct():
    """直选不执行排序（deferred minor 2）：strategy=direct 且 config 留痕
    含 recall_order → 无直通说明行（触发面=实际使用）；直选自己的说明行
    照常。"""
    results = [_movie("m1", [_prow("t1", 1.0), _prow("t2", 1.0)])]
    report = assemble_report(
        results, _GT2, _UNIVERSE, (0.5,), (5,),
        meta=_meta(config={"strategy": "direct",
                           "ranking": {"strategies": [
                               {"type": "recall_order"}]}}))
    assert report["strategy"] == "direct"
    assert "ranking_passthrough" not in report
    md = render_report_md(report)
    assert "整库直选 run" in md and "召回序直通" not in md


@pytest.mark.parametrize("version,expected", [
    (None, "prompt 暂无"),  # 没有 prompt 版本留痕：「暂无」前面也不加「v」
    (True, "prompt True"),  # bool 是 int 的子类，不算整数版本
])
def test_report_md_prompt_version_other_types(version, expected):
    """口径一栏的 prompt 版本既不是整数也不是字符串时，同样原样显示。"""
    results = [_movie("m1", [_prow("t1", 0.9)])]
    report = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                             meta=_meta(prompt={"version": version}))
    assert expected in render_report_md(report)


# ---------------------------------------------------------------- 历史扫描（Task 5）

def test_history_scans_disk_and_infers_interrupted(svc):  # Review Focus 4
    out = Path(svc.settings.eval_output_root)
    assert svc.history() == []  # 输出根不存在 → []
    # run-old：终态 + 报告齐全（统一取格约定的 θ0.2/θ0.8 档 + θ0.4 行在）
    old = out / "run-old"
    old.mkdir(parents=True)
    (old / "meta.json").write_text(json.dumps({
        "run_id": "run-old", "status": "succeeded", "done": 2, "total": 2,
        "failed": 0, "started_at": "2026-11-19T10:00:00+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")
    (old / "report.json").write_text(json.dumps({
        "grid": [
            {"theta": 0.2, "k": 10, "n_valid": 2, "precision": 0.55,
             "recall": 0.65, "ndcg": 0.75, "precision_random": 0.2,
             "recall_random": 0.4},
            {"theta": 0.8, "k": 20, "n_valid": 2, "precision": 0.3,
             "recall": 0.45, "ndcg": 0.5, "precision_random": 0.1,
             "recall_random": 0.5},
            {"theta": 0.4, "k": 10, "n_valid": 2, "precision": 0.5,
             "recall": 0.6, "ndcg": 0.7, "precision_random": 0.2,
             "recall_random": 0.4},
            {"theta": 0.4, "k": 20, "n_valid": 2, "precision": 0.4,
             "recall": 0.5, "ndcg": 0.6, "precision_random": 0.2,
             "recall_random": 0.9},
        ],
        "coverage": {"min": 0.1, "median": 0.8, "max": 0.9,
                     "values": [0.8]},
    }, ensure_ascii=False), encoding="utf-8")
    # run-new：meta 残留 running 且不在进程内注册表 → interrupted
    new = out / "run-new"
    new.mkdir()
    (new / "meta.json").write_text(json.dumps({
        "run_id": "run-new", "status": "running", "done": 1, "total": 3,
        "failed": 0, "started_at": "2026-11-20T10:00:00+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")
    # run-wrongtheta：报告只有 θ=0.6 档（custom-θ run）→ 统一取格回退
    # 最近有值格：p10/ndcg10 取 0.6 格、r20 无 K=20 行 → None（覆盖率照读）
    wrong = out / "run-wrongtheta"
    wrong.mkdir()
    (wrong / "meta.json").write_text(json.dumps({
        "run_id": "run-wrongtheta", "status": "succeeded", "done": 1,
        "total": 1, "failed": 0, "started_at": "2026-11-18T10:00:00+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")
    (wrong / "report.json").write_text(json.dumps({
        "grid": [{"theta": 0.6, "k": 10, "precision": 0.9, "recall": 0.9,
                  "ndcg": 0.9}],
        "coverage": {"median": 0.5}}, ensure_ascii=False), encoding="utf-8")
    # run-trunc：report.json 截断（meta→raw→report 写序的非原子窗口）
    # → 按"该 run 无报告"处理，不抛异常
    trunc = out / "run-trunc"
    trunc.mkdir()
    (trunc / "meta.json").write_text(json.dumps({
        "run_id": "run-trunc", "status": "succeeded", "done": 1, "total": 1,
        "failed": 0, "started_at": "2026-11-17T10:00:00+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")
    (trunc / "report.json").write_text('{"grid": [ 截断', encoding="utf-8")

    rows = svc.history()
    # started_at 降序；状态推断与摘要容错一次钉死
    assert [r["run_id"] for r in rows] == ["run-new", "run-old",
                                           "run-wrongtheta", "run-trunc"]
    assert rows[0]["status"] == "interrupted"
    _SUMMARY_KEYS = ("p10", "r10", "r10_n_valid", "p10_n3", "r10_n3",
                     "ndcg10_graded")
    assert all(rows[0][key] is None for key in _SUMMARY_KEYS)
    assert rows[1]["status"] == "succeeded"
    # 旧 schema（无 schema 键/新节）→ 版本门：五指标全 None（宁缺勿假，
    # 等迁移重算——不读旧 grid 半新半旧）
    assert all(rows[1][key] is None for key in _SUMMARY_KEYS)
    assert all(rows[2][key] is None for key in _SUMMARY_KEYS)
    assert all(rows[3][key] is None for key in _SUMMARY_KEYS)
    assert all(r["dataset_id"] == "emotion" for r in rows)


def test_history_summary_five_metrics(svc):
    """记录行五指标（schema v2 固定格直取，无取格回退）：p10/r10 ← grid
    (0.2,10)/(0.8,10)、p10_n3/r10_n3 ← n_grid (10,3)、ndcg10_graded ←
    ndcg.graded (0.2,0.8)@10；r10 带 n_valid。"""
    out = Path(svc.settings.eval_output_root)
    d = out / "run-v2"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({
        "run_id": "run-v2", "status": "succeeded", "done": 131, "total": 131,
        "failed": 0, "started_at": "2026-11-27T10:59:59+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")
    (d / "report.json").write_text(json.dumps({
        "schema": 2,
        "grid": [
            {"theta": 0.2, "k": 10, "n_valid": 131, "precision": 0.4127,
             "recall": 0.29, "precision_ci": None, "recall_ci": None,
             "precision_random": 0.1, "recall_random": 0.1},
            {"theta": 0.8, "k": 10, "n_valid": 86, "precision": 0.5,
             "recall": 0.62, "precision_ci": None, "recall_ci": None,
             "precision_random": 0.1, "recall_random": 0.12},
        ],
        "n_grid": [
            {"k": 10, "n": 3, "n_valid": 131, "p": 0.6863, "p_ci": None,
             "r": 0.2288, "r_ci": None, "hits": 899,
             "p_random": 0.361, "r_random": 0.12},
            {"k": 15, "n": 3, "n_valid": 131, "p": 0.7125, "p_ci": None,
             "r": 0.2375, "r_ci": None, "hits": 1400,
             "p_random": 0.54, "r_random": 0.18},
        ],
        "ndcg": {"continuous": [], "graded": [
            {"lo": 0.2, "hi": 0.8, "k": 10, "n_valid": 131, "ndcg": 0.6596,
             "ndcg_ci": None, "ndcg_random": 0.5},
        ]},
    }, ensure_ascii=False), encoding="utf-8")
    row = next(r for r in svc.history() if r["run_id"] == "run-v2")
    assert (row["p10"], row["r10"], row["r10_n_valid"]) == (0.4127, 0.62, 86)
    # 口径统一 2026-12-02：P@10(N=3)=交集/10（旧 R固k 值）、R@10(N=3)=
    # 交集/实际窗大小（稠密=旧 R真值窗值）
    assert (row["p10_n3"], row["r10_n3"]) == (0.6863, 0.2288)
    assert row["ndcg10_graded"] == 0.6596


def test_history_running_progress_uses_registry(eval_setup, root6):
    """回归：运行中 history 行进度取注册表活值（meta.json 起跑/终态才
    写盘，运行中 done 恒 0——列表「进度」列取 meta 会一路 0/N 到终态
    才跳满）。终态后回落 meta 值。"""
    service = eval_setup(_SlowLLM(), dataset_root=root6)
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library(),
                          concurrency=1)
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline and service.get(run_id).done < 1:
        time.sleep(0.01)
    state = service.get(run_id)
    assert state.status == "running" and state.done >= 1
    assert _read_meta(service, run_id)["done"] == 0  # 运行中 meta 不推进
    row = next(r for r in service.history() if r["run_id"] == run_id)
    assert row["status"] == "running"
    assert 1 <= row["done"] < row["total"]
    assert row["total"] == state.total
    assert service.cancel(run_id) is True
    _await_terminal(service, run_id)
    _drain_active(service)  # 终态先进注册表后落盘——等写盘收尾再读 meta
    meta = _read_meta(service, run_id)
    row = next(r for r in service.history() if r["run_id"] == run_id)
    assert (row["done"], row["total"], row["failed"]) == (
        meta["done"], meta["total"], meta["failed"])


def test_history_summary_schema2_null_cells_none(svc):  # Review Focus 2
    """schema v2 固定格直取的 None 规则：目标格值为 null（该 θ 无有效
    影片）→ 该键 None；节缺格（如无 n_grid 的残缺报告）→ None。宁缺勿
    假，无回退（报告重设计：档位固定，取格回退整套退役）。"""
    out = Path(svc.settings.eval_output_root)
    # run-emptycell：schema 2 但 (0.2,10) precision=None、(0.8,10) 缺行
    # → p10=None、r10=None；n_grid (10,3) 在 → N 系两键照读
    d = out / "run-emptycell"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({
        "run_id": "run-emptycell", "status": "succeeded", "done": 2, "total": 2,
        "failed": 0, "started_at": "2026-11-19T10:00:00+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")
    (d / "report.json").write_text(json.dumps({
        "schema": 2,
        "grid": [
            {"theta": 0.2, "k": 10, "n_valid": 0, "precision": None,
             "recall": None},
            {"theta": 0.8, "k": 15, "n_valid": 2, "precision": 0.3,
             "recall": 0.4},
        ],
        "n_grid": [
            {"k": 10, "n": 3, "n_valid": 2, "p": 0.7, "r": 0.6},
        ]}, ensure_ascii=False), encoding="utf-8")
    rows = svc.history()
    row = next(r for r in rows if r["run_id"] == "run-emptycell")
    assert row["p10"] is None        # (0.2,10) precision=None → None
    assert row["r10"] is None        # 无 (0.8,10) 行 → None（不回退 K15）
    assert row["r10_n_valid"] is None
    assert (row["p10_n3"], row["r10_n3"]) == (0.7, 0.6)
    assert row["ndcg10_graded"] is None  # 无 ndcg 节 → None


def test_read_summary_old_schema_all_none(svc):  # Review Focus 1
    """旧 schema report.json（手造、含旧 ndcg 键、无 schema/新节）→
    记录行五指标全 None 不崩（版本门：等迁移重算——半新半旧宁缺勿假）。"""
    out = Path(svc.settings.eval_output_root)
    d = out / "run-oldschema"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({
        "run_id": "run-oldschema", "status": "succeeded", "done": 2,
        "total": 2, "failed": 0, "started_at": "2026-11-19T10:00:00+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")
    (d / "report.json").write_text(json.dumps({
        "grid": [
            {"theta": 0.2, "k": 10, "n_valid": 2, "precision": 0.55,
             "recall": 0.65, "ndcg": 0.75},
            {"theta": 0.8, "k": 20, "n_valid": 2, "precision": 0.3,
             "recall": 0.45, "ndcg": 0.5},
        ],
        "coverage": {"median": 0.8}}, ensure_ascii=False), encoding="utf-8")
    row = next(r for r in svc.history() if r["run_id"] == "run-oldschema")
    for key in ("p10", "r10", "r10_n_valid", "p10_n3", "r10_n3",
                "ndcg10_graded"):
        assert row[key] is None


# ---------------------------------------------------------------- 数据集根快照（Task 2）


class _RecordingGateLLM(MockLLMClient):
    """记录型 + 闸门 LLM：complete 留存完整 messages（断言懒加载来源），
    hold 后阻塞调用（钉运行中切根的时序）；10s 未放行自恢复防挂死。"""

    def __init__(self) -> None:
        super().__init__()
        self._gate = threading.Event()
        self._gate.set()
        self.prompts: list[str] = []

    def hold(self) -> None:
        self._gate.clear()

    def release(self) -> None:
        self._gate.set()

    def complete(self, messages, run_id, json_mode=True):
        self._gate.wait(10)
        self.prompts.append(json.dumps(messages, ensure_ascii=False))
        return super().complete(messages, run_id)


def _mark_scenes(root: Path, marker: str) -> str:
    """给场景文本和帧写入数据集标记，返回对应的图像 URL。"""
    for movie_dir in sorted((root / "data").iterdir()):
        path = movie_dir / "content.json"
        text_ = path.read_text(encoding="utf-8")
        path.write_text(text_.replace("开场对话。", f"开场对话。{marker}"),
                        encoding="utf-8")
        frames = movie_dir / "frames"
        frames.mkdir()
        (frames / "scene_001_frame_1.png").write_bytes(marker.encode())
    return "data:image/png;base64," + base64.b64encode(marker.encode()).decode()


def test_run_with_override_uses_override_root(tmp_path, eval_setup):
    """带 override 起跑时，worker 从该根加载场景文本和帧。

    v5 单臂下帧只经视觉腿进消息（relevance/desc/dialogue 腿纯文本，
    拍板 2/3）——起跑 config 开视觉腿（scorer_evi_weights[2]>0），
    帧断言才有可观察面。"""
    root_a, root_b = tmp_path / "ds-a", tmp_path / "ds-b"
    root_a.mkdir()
    root_b.mkdir()
    _write_dataset(root_a)
    _write_dataset(root_b)
    frame_a = _mark_scenes(root_a, "MARKER_A")
    frame_b = _mark_scenes(root_b, "MARKER_B")
    llm = _RecordingGateLLM()
    svc = eval_setup(llm=llm, dataset_root=str(root_a))
    svc.dataset_root_override = str(root_b)
    svc.start("emotion", {"mode": "all"}, library=_eval_library(),
              config=ClosedRunConfig(scorer_evi_weights=(0.4, 0.3, 0.3)),
              wait=True)
    blob = "".join(llm.prompts)
    assert "MARKER_B" in blob and frame_b in blob
    assert "MARKER_A" not in blob and frame_a not in blob


def test_root_switch_mid_run_uses_snapshot(tmp_path, eval_setup):
    """运行中切根：在跑 run 的余量片继续按起跑根加载（spec 隔离红线守卫）。

    concurrency=1 + 6 片：hold 首调用期间切 override，后续 5 片在切根后
    才懒加载——必须仍来自起跑根（快照），不得读运行时 effective_root。
    v5 单臂下帧只经视觉腿进消息——起跑 config 开视觉腿，帧断言才有
    可观察面。
    """
    root_a, root_b = tmp_path / "ds-a2", tmp_path / "ds-b2"
    root_a.mkdir()
    root_b.mkdir()
    _write_dataset(root_a, six=True)
    _write_dataset(root_b, six=True)
    frame_a = _mark_scenes(root_a, "MARKER_A")
    frame_b = _mark_scenes(root_b, "MARKER_B")
    llm = _RecordingGateLLM()
    svc = eval_setup(llm=llm, dataset_root=str(root_a))
    llm.hold()
    svc.start("emotion", {"mode": "all"}, library=_eval_library(),
              concurrency=1,
              config=ClosedRunConfig(scorer_evi_weights=(0.4, 0.3, 0.3))
              )  # 不等：首片阻塞在闸上
    svc.dataset_root_override = str(root_b)
    llm.release()
    _drain_active(svc)
    blob = "".join(llm.prompts)
    assert "MARKER_A" in blob and frame_a in blob
    assert "MARKER_B" not in blob and frame_b not in blob


# ---------------------------------------------------------------- 管线追踪落盘（管线追踪 Task 2）


class _FailFirstCallLLM(MockLLMClient):
    """有状态 LLM：每片（spec.run_id = `{run_id}:{tt}`）首次 complete 抛错，
    其后委托 MOCK_LLM（mock 判定零网络，委托即成功路径）。

    末次成功 attempt 语义的注入桩：_run_movie 首次 attempt 在该片的第
    一个 LLM 调用上抛错（该 attempt 的 ProduceTrace 随失败整体丢弃），
    第二次 attempt 才成功。calls() 按片计数供断言「批次行数 = 成功调用
    数」——失败尝试的采集不得并入 trace。
    """

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._calls: dict[str, int] = {}

    def calls(self, run_id: str) -> int:
        with self._lock:
            return self._calls.get(run_id, 0)

    def complete(self, messages, run_id, json_mode=True):
        with self._lock:
            n = self._calls.get(run_id, 0) + 1
            self._calls[run_id] = n
        if n == 1:
            raise RuntimeError(f"注入首败：{run_id}")
        return super().complete(messages, run_id)


def test_run_writes_trace_and_llm_raw(svc, root):
    """成功 run 三处落盘：raw_results 正典行带 trace、progress 增量行带
    trace、llm_raw/{tt}.json 每片原始输出（行含 content=成功份全文）。"""
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    rows = _raw_rows(svc, run_id)
    for r in rows:                                   # 成功片：trace 键 + 结构
        assert {"max_tags", "candidates", "batches", "fabricated"} <= set(r["trace"])
        assert all(c["outcome"] in ("kept", "unmentioned", "gate",
                                    "unmountable", "m_cap")
                   for c in r["trace"]["candidates"])
    lines = (_run_dir(svc, run_id) / "progress.jsonl").read_text(
        encoding="utf-8").splitlines()
    assert all("trace" in json.loads(line) for line in lines)   # 增量行带 trace
    raw = json.loads((_run_dir(svc, run_id) / "llm_raw" / "tt0000001.json")
                     .read_text(encoding="utf-8"))
    assert raw and all({"dir_id", "batch", "n", "parse_retried", "content"}
                       <= set(e) for e in raw)


def test_failed_movie_has_no_trace(eval_setup):
    """失败片三处全不落（None≠0「暂无」纪律）：raw 正典行与 progress 增量
    行都无 trace 键、llm_raw/ 无该 tt 文件；成功片对照三处照常落。"""
    service = eval_setup(_FailMovieLLM("tt0000002"))
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    assert service.get(run_id).failed == 1
    rows = _raw_rows(service, run_id)
    bad = next(r for r in rows if r["tt"] == "tt0000002")
    assert bad["ok"] is False and "trace" not in bad
    good = next(r for r in rows if r["tt"] == "tt0000001")
    assert good["ok"] is True and "trace" in good          # 对照：成功片照常带
    entries = [json.loads(line) for line in
               (_run_dir(service, run_id) / "progress.jsonl")
               .read_text(encoding="utf-8").splitlines()]
    assert "trace" not in next(e for e in entries if e["tt"] == "tt0000002")
    llm_raw = _run_dir(service, run_id) / "llm_raw"
    assert not (llm_raw / "tt0000002.json").exists()
    assert (llm_raw / "tt0000001.json").exists()


def test_retry_keeps_only_last_success(eval_setup):
    """首败重试成功：该片 trace 非 None 且为末次成功 attempt 的 snapshot
    ——批次行数 = 该片成功 LLM 调用数（失败 attempt 的 sink 整体丢弃，
    半截采集不得并入）；llm_raw 与一次成功片无差别落盘。"""
    llm = _FailFirstCallLLM()
    service = eval_setup(llm)
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    state = service.get(run_id)
    assert state.status == "succeeded" and state.failed == 0
    for r in _raw_rows(service, run_id):
        assert r["ok"] is True
        assert {"max_tags", "candidates", "batches", "fabricated"} <= set(r["trace"])
        # 每片调用数 = 1（首败 attempt 的唯一调用）+ 成功 attempt 批次数
        n_calls = llm.calls(f"{run_id}:{r['tt']}")
        assert n_calls >= 2 and len(r["trace"]["batches"]) == n_calls - 1
    assert (_run_dir(service, run_id) / "llm_raw" / "tt0000001.json").exists()


def test_write_llm_raw_skips_unsafe_tt(tmp_path):
    """单元直调 _write_llm_raw：tt 进文件名前过白名单正则——../ 路径穿越
    / 空串 / 超 64 字符不过 → 不落任何文件不抛错；rows 为空同样直接
    return；合法 tt 正控照常落（防「恒跳过」假绿）。"""
    from tagplatform.settings import Settings

    service = ClosedEvalService(MOCK_LLM, MOCK_EMBEDDER,
                                Settings(output_root=str(tmp_path / "out")))
    run_dir = Path(service.settings.eval_output_root) / "run-unit"
    run_dir.mkdir(parents=True)  # 生产时序：run 目录骨架在 start 即建好
    job = SimpleNamespace(run_id="run-unit")  # _write_llm_raw 只消费 job.run_id
    rows = [{"dir_id": "dir_eval", "batch": 0, "n": 1,
             "parse_retried": False, "content": "{}"}]
    for tt in ("../evil", "", "a" * 65):   # 非法 tt：零文件零异常
        service._write_llm_raw(job, tt, rows)
    assert not (run_dir / "llm_raw").exists()
    service._write_llm_raw(job, "tt0000001", [])   # rows 为空：同样直接 return
    assert not (run_dir / "llm_raw").exists()
    service._write_llm_raw(job, "tt0000001", rows)  # 正控：合法 tt 照常落盘
    assert json.loads((run_dir / "llm_raw" / "tt0000001.json")
                      .read_text(encoding="utf-8")) == rows


# ---------------------------------------------------------------- 实时进度 live.json


class _GateLLM(MockLLMClient):
    """门 LLM：指定影片的调用阻塞至事件置位（其余照常）——live.json
    中途观测的确定性缝隙。gate 第二片，让第一片的完成态可被稳定轮询到。"""

    def __init__(self, tt: str, event: threading.Event):
        super().__init__()
        self._suffix = f":{tt}"
        self._event = event

    def complete(self, messages, run_id, json_mode=True):
        if run_id.endswith(self._suffix):
            assert self._event.wait(10), "gate 10s 未放行"
        return super().complete(messages, run_id)


def _read_live(service, run_id) -> list | None:
    try:
        return json.loads((_run_dir(service, run_id) / "live.json")
                          .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _await_live(service, run_id, n_rows, timeout=10.0):
    """轮询 live.json 直到行数 ≥ n_rows（gate 保证窗口稳定不闪失）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = _read_live(service, run_id)
        if isinstance(rows, list) and len(rows) >= n_rows:
            return rows
        time.sleep(0.01)
    pytest.fail(f"live.json 未在 {timeout}s 内达到 {n_rows} 行")


def test_live_json_lifecycle(eval_setup):
    """生命周期：起跑同步写空集 → 每完成一片增量发布（与 raw_results 同形：
    gt 并入、produced 五键、成功片带 trace 键）→ 终态删除（raw 为正典、
    tmp 无残留）。concurrency=1 + gate 第二片。"""
    gate = threading.Event()
    svc = eval_setup(llm=_GateLLM("tt0000002", gate))
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                          concurrency=1)
    assert _read_live(svc, run_id) == []          # start 返回即有（不依赖调度）
    rows = _await_live(svc, run_id, 1)
    assert rows[0]["tt"] == "tt0000001"
    assert rows[0]["gt"] == {"t1": 0.9, "t2": 0.4, "t7": 0.1, "t9": 0.8}
    assert all(set(p) == {"tag_id", "tag_name", "sf", "confidence",
                          "evidence_count", "target_type", "target_id",
                          "evidence"} for p in rows[0]["produced"])
    assert "trace" in rows[0]                     # MOCK 成功片带 trace
    gate.set()
    _await_terminal(svc, run_id)
    # 终态翻注册表先于落盘（_worker 写序），live 清理又是落盘尾巴——等
    # worker 完全收尾（active 位释放）再验目录，避免与 unlink 竞态
    _drain_active(svc)
    d = _run_dir(svc, run_id)
    assert not (d / "live.json").exists() and not (d / "live.json.tmp").exists()
    raw = _raw_rows(svc, run_id)
    assert len(raw) == 2 and all(r["ok"] for r in raw)


def test_live_publish_failure_tolerated(eval_setup, monkeypatch):
    """live 发布失败只记日志：run 照常 succeeded、终态产物完整（旁路产物
    容错口径——spec）。只对 live.json.tmp 注入 OSError。"""
    import tagplatform.services.eval.service as svc_mod
    real_dump = svc_mod._dump_json

    def _boom(path, payload):
        if str(path).endswith("live.json.tmp"):
            raise OSError("磁盘满（注入）")
        return real_dump(path, payload)

    monkeypatch.setattr(svc_mod, "_dump_json", _boom)
    svc = eval_setup()
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    assert svc.get(run_id).status == "succeeded"
    d = _run_dir(svc, run_id)
    assert (d / "raw_results.json").exists()
    assert len(_raw_rows(svc, run_id)) == 2


# ---------------------------------------------------------------- per-run 起跑配置（closed-run-config Task 4）


class _StableHashLLM(MockLLMClient):
    """固定哈希键 LLM：complete 一律以固定 run_id 委托。

    mock 的候选选择按 `_hash_unit(run_id + tag_id)` 采样，而评测 run_id
    含随机 token——产出随 run 漂移，置信度语义断言的「有产出」正控会
    与选择抽签耦合（偶发空产出 → 断言闪失）。钉死哈希键让产出确定性：
    键 "stable" 下 t1/t7/t9 稳定入选（t2 稳定落选），confidence 的
    Ccons 重评同键重调 → As=0 → Ccons=1.0 亦可预期。"""

    def complete(self, messages, run_id, json_mode=True):
        return super().complete(messages, "stable")


def test_start_default_config_confidence_off(eval_setup):
    """缺省起跑（config=None → resolve_eval_config(settings, None)）：
    meta.config 全量留痕生效值（各键=缺省回落值、confidence.enabled=False
    ——D1 评测置信度默认关）、raw 行 confidence 全 None（二值语义：未开启
    即无置信度，绝不回落 producer 的 Sevi 占位）。"""
    svc = eval_setup(llm=_StableHashLLM())
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(), wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["config"] == meta_config(resolve_eval_config(svc.settings, None))
    assert meta["config"]["confidence"]["enabled"] is False
    assert meta["config"]["ranking"]["max_tags"] == 10
    assert meta["config"]["recall"]["mode"] == "per_dir"
    produced_rows = [p for r in _raw_rows(svc, run_id) for p in r["produced"]]
    assert produced_rows  # 正控：有产出，None 才不是「空产出」的假绿
    for p in produced_rows:
        assert p["confidence"] is None


def test_start_config_overrides_flow_to_meta(svc):
    """config 覆盖（recall_mode=global、frame_budget=0）→ meta.config 全量
    留痕生效值 + 顶层双写键同值（closed_recall_mode / closed_frame_budget
    换源 config.recall_mode / config.frame_budget；缺省起跑时与 settings
    现值同值——见 test_start_default_config_confidence_off 的对照断言）。"""
    config = ClosedRunConfig(recall_mode="global", frame_budget=0)
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       config=config, wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["config"] == meta_config(config)
    assert meta["config"]["recall"]["mode"] == "global"
    assert meta["config"]["recall"]["frame_budget"] == 0
    assert meta["closed_recall_mode"] == "global"
    assert meta["closed_frame_budget"] == 0


def test_confidence_enabled_runs_craw(eval_setup):
    """enabled=True 起跑 → 置信度分支真算 Craw：raw 行 confidence 非 None
    非 0（_StableHashLLM 同键重调 = 相同输出 → As=0 → Ccons=1.0 可预期）、
    run_dir/audit/ 出现 MD 报告（per-run 传参，不再兜底 generation/audit）。"""
    svc = eval_setup(llm=_StableHashLLM())
    config = ClosedRunConfig(confidence_enabled=True)
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       config=config, wait=True)
    assert svc.get(run_id).status == "succeeded"
    produced_rows = [p for r in _raw_rows(svc, run_id) for p in r["produced"]]
    assert produced_rows  # 正控：有产出，置信度断言才有意义
    for p in produced_rows:
        assert p["confidence"] is not None and p["confidence"] != 0
    assert list((_run_dir(svc, run_id) / "audit").glob("*.md"))
    meta = _read_meta(svc, run_id)
    assert meta["config"]["confidence"]["enabled"] is True


def test_confidence_degraded_all_null(eval_setup, monkeypatch):
    """enabled=True + apply_confidence 整体失败（内部兜底返回空列表）→
    raw 行全 confidence None（Review Focus 4：不回落 producer 的 Sevi——
    二值语义下「算不出」就是无置信度，不是拿证据维读数凑数）。"""
    import tagplatform.services.generation.closed.confidence as confidence_mod

    def _boom(spec):
        raise RuntimeError("注入：配置读取整体失败")

    monkeypatch.setattr(confidence_mod, "_config_for_spec", _boom)
    svc = eval_setup(llm=_StableHashLLM())
    config = ClosedRunConfig(confidence_enabled=True)
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       config=config, wait=True)
    # 降级红线：置信度环节绝不把 run 落 failed
    assert svc.get(run_id).status == "succeeded"
    produced_rows = [p for r in _raw_rows(svc, run_id) for p in r["produced"]]
    assert produced_rows  # 正控：有产出，None 才不是「空产出」的假绿
    for p in produced_rows:
        assert p["confidence"] is None


def test_max_tags_via_policy(svc):
    """config.max_tags=5 → 经 policy_json 注入装配（policy.max_tags 才是
    producer 的消费点）→ 产出 ≤5 且 meta.config.ranking.max_tags=5 留痕；
    trace.max_tags=5 证明策略真到了 producer（漏斗钉 max_tags 口径）。"""
    config = ClosedRunConfig(max_tags=5)
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       config=config, wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["config"]["ranking"]["max_tags"] == 5
    for r in _raw_rows(svc, run_id):
        assert len(r["produced"]) <= 5
        assert r["trace"]["max_tags"] == 5


# ---------------------------------------------------------------- 失败用例原地重试（eval-retry 2026-12，spec §4.3-§4.6）

class _RecoverableLLM(MockLLMClient):
    """可翻失败注入（retry 用例）：recovered=False 时对 fail_tts 片（或
    全部）恒抛错，可附 slow 延时；翻 True 后恢复——「端点抖动后恢复」
    的模拟（首跑失败、重试成功）。"""

    def __init__(self, fail_tts=(), fail_all=False, slow=0.0):
        super().__init__()
        self._fail_suffixes = {f":{tt}" for tt in fail_tts}
        self.fail_all = fail_all
        self.slow = slow
        self.recovered = False

    def complete(self, messages, run_id, json_mode=True):
        if self.slow:
            time.sleep(self.slow)
        if not self.recovered and (self.fail_all or any(
                run_id.endswith(s) for s in self._fail_suffixes)):
            raise RuntimeError(f"注入失败：{run_id}")
        return super().complete(messages, run_id)


class _PhaseLLM(MockLLMClient):
    """相位控制（gate 默认开）：gate 关时全部调用阻塞——retry 入场后的
    稳定观察窗（读 live 播种 / 注册表计数不被 worker 抢跑）。"""

    def __init__(self):
        super().__init__()
        self.gate = threading.Event()
        self.gate.set()

    def complete(self, messages, run_id, json_mode=True):
        self.gate.wait()
        return super().complete(messages, run_id)


def _guard_xlsx(tmp_path) -> tuple[str, str]:
    """守卫包起跑素材：迷你库 xlsx 落盘 + md5（retry 入场守卫要重载比对）。

    文件只写一次后复用——openpyxl 字节含时间戳,重复重写会跨秒变指纹
    （同测试多次起跑共享同一守卫文件与 md5）。"""
    import hashlib

    from tests.eval_fixture import _eval_xlsx_bytes

    xlsx = tmp_path / "guard-library.xlsx"
    if not xlsx.is_file():
        xlsx.write_bytes(_eval_xlsx_bytes())
    return str(xlsx), hashlib.md5(xlsx.read_bytes()).hexdigest()


def _retry_start(service, tmp_path, **kwargs) -> str:
    """带守卫包的 start 透传（默认全片 + wait=True）：retry 用例起跑基线。"""
    xlsx, md5 = _guard_xlsx(tmp_path)
    return service.start("emotion", {"mode": "all"}, library=_eval_library(),
                         library_xlsx_path=xlsx, library_xlsx_md5=md5,
                         **kwargs)


def test_retry_admission_running_rejected(eval_setup, tmp_path):
    """活 run（起跑未终态）不可重试：锁内终判拒「运行中」，不占重试。"""
    gated = _PhaseLLM()
    gated.gate.clear()
    service = eval_setup(gated)
    run_id = _retry_start(service, tmp_path, wait=False)
    with pytest.raises(EvalValidationError, match="运行中"):
        service.retry(run_id)
    assert service.get(run_id).status == "running"
    gated.gate.set()
    _await_terminal(service, run_id)


def test_retry_crashed_residual_admitted(eval_setup, tmp_path):
    """崩溃残留放行（spec §4.6）：盘上 meta status=running 但本进程注册表
    无此 run（重启语义）→ retry 照常入场补全——新服务实例模拟新进程。"""
    first = eval_setup(_RecoverableLLM(fail_tts=["tt0000002"]))
    run_id = _retry_start(first, tmp_path, wait=True)
    assert first.get(run_id).failed == 1
    meta_path = _run_dir(first, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["status"] = "running"  # 模拟崩溃残留（终态未及落盘的中断）
    meta_path.write_text(json.dumps(meta, ensure_ascii=False),
                         encoding="utf-8")
    second = eval_setup()  # 注册表空、同输出根/数据集根
    state = second.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0
    assert len(_raw_rows(second, run_id)) == 2


def test_retry_rearchives_and_rewrites_breakdown_json(eval_setup, tmp_path):
    """评测指标落盘（2026-12-20）×原地重试：入场归档把 breakdown.json 一并
    移入 retries/attempt-N（重跑期间读侧不得直读陈旧指标——读侧落回
    live/raw 现算口径）；终态重写 canonical breakdown——重试救回片在该
    文件里指标出数（ok=False → ok=True、p_at_k 非 None）。"""
    first = eval_setup(_RecoverableLLM(fail_tts=["tt0000002"]))
    run_id = _retry_start(first, tmp_path, wait=True)
    assert first.get(run_id).failed == 1
    run_dir = _run_dir(first, run_id)
    old = json.loads((run_dir / "breakdown.json").read_text(encoding="utf-8"))
    old_bad = next(r for r in old["rows"] if r["tt"] == "tt0000002")
    assert old_bad["ok"] is False and old_bad["p_at_k"] is None
    second = eval_setup()  # 注册表空、同输出根/数据集根
    state = second.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0
    breakdown = json.loads(
        (run_dir / "breakdown.json").read_text(encoding="utf-8"))
    new_bad = next(r for r in breakdown["rows"] if r["tt"] == "tt0000002")
    assert new_bad["ok"] is True and new_bad["p_at_k"] is not None
    archived = json.loads(
        (run_dir / "retries" / "attempt-1" / "breakdown.json")
        .read_text(encoding="utf-8"))
    archived_bad = next(r for r in archived["rows"] if r["tt"] == "tt0000002")
    assert archived_bad["ok"] is False


def test_retry_guard_library_md5_mismatch(eval_setup, tmp_path):
    """库指纹守卫：库文件内容变更后 md5 不符 → 拒（不产出混源报告）。"""
    from tests.eval_fixture import _eval_xlsx_bytes

    service = eval_setup()
    run_id = _retry_start(service, tmp_path, wait=True)
    (tmp_path / "guard-library.xlsx").write_bytes(
        _eval_xlsx_bytes() + b"mutated")
    with pytest.raises(EvalValidationError, match="库文件已变更或缺失"):
        service.retry(run_id)


def test_retry_guard_model_mismatch(eval_setup, tmp_path):
    """模型身份守卫（Q4=a）：源 run 的 llm 留痕与当前端点不符 → 拒。"""
    service = eval_setup()
    run_id = _retry_start(service, tmp_path, wait=True)
    meta_path = _run_dir(service, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["llm_model"] = "other-model"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False),
                         encoding="utf-8")
    with pytest.raises(EvalValidationError, match="模型已变更"):
        service.retry(run_id)


def test_retry_guard_legacy_run_missing_keys(eval_setup):
    """老 run（早于重试特性，无库指纹/守卫包键）拒绝：诚实失败优于
    无守卫重试（spec §4.2 守卫包完整性）。"""
    service = eval_setup()
    run_id = service.start("emotion", {"mode": "all"},
                           library=_eval_library(), wait=True)
    with pytest.raises(EvalValidationError, match="无起跑指纹"):
        service.retry(run_id)


def test_retry_guard_legacy_scorer_arm_rejected(eval_setup, tmp_path):
    """Phase 5 评分臂守卫（Review Focus 1）：meta.config.scorer.scorer
    == "legacy"（退役臂产物）→ retry 显式拒；守卫在锁外守卫段（xlsx
    指纹之前）、早于锁内翻转与归档——retries/ 目录不存在、meta.json
    字节原样、注册表不翻转（状态仍 succeeded），不留半归档残留。"""
    service = eval_setup()
    run_id = _retry_start(service, tmp_path, wait=True)
    meta_path = _run_dir(service, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["config"]["scorer"]["scorer"] = "legacy"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False),
                         encoding="utf-8")
    before = meta_path.read_bytes()
    with pytest.raises(EvalValidationError, match="legacy 评分臂"):
        service.retry(run_id)
    assert not (_run_dir(service, run_id) / "retries").exists()
    assert meta_path.read_bytes() == before
    assert service.get(run_id).status == "succeeded"  # 未翻转


def test_retry_guard_old_three_group_meta_rejected(eval_setup, tmp_path):
    """同上：scorer 组缺失（scorer 组落盘前的旧三组 meta——守卫按
    缺省 "legacy" 语义）→ 同样显式拒、未归档未改写。"""
    service = eval_setup()
    run_id = _retry_start(service, tmp_path, wait=True)
    meta_path = _run_dir(service, run_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["config"].pop("scorer")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False),
                         encoding="utf-8")
    before = meta_path.read_bytes()
    with pytest.raises(EvalValidationError, match="legacy 评分臂"):
        service.retry(run_id)
    assert not (_run_dir(service, run_id) / "retries").exists()
    assert meta_path.read_bytes() == before
    assert service.get(run_id).status == "succeeded"


def test_retry_empty_scope(eval_setup, tmp_path):
    """空集拒绝：全 ok 且无余量的 run 无可重试用例。"""
    service = eval_setup()
    run_id = _retry_start(service, tmp_path, wait=True)
    with pytest.raises(EvalValidationError, match="无可重试用例"):
        service.retry(run_id)


def test_retry_cap_busy(eval_setup, tmp_path):
    """cap 准入与 start 同口径：自有活跃 1 + cap=1 → retry 拒
    RunBusyError（D6=A 先例，文案含活跃 run_id）。"""
    gated = _PhaseLLM()
    gated.gate.clear()
    service = eval_setup(gated)
    service.settings.eval_max_active_runs = 1
    recover = _RecoverableLLM(fail_tts=["tt0000002"])
    service._llm = recover  # 先以可翻端点造可重试终态 run
    recover_run = _retry_start(service, tmp_path, wait=True)
    assert service.get(recover_run).failed == 1
    service._llm = gated  # worker 运行时读 self._llm：换端点须保持不回滚
    busy_id = _retry_start(service, tmp_path, wait=False)
    with pytest.raises(RunBusyError) as exc:
        service.retry(recover_run)
    assert "已达上限" in str(exc.value) and busy_id in str(exc.value)
    gated.gate.set()
    _await_terminal(service, busy_id)


def test_retry_double_call_rejected(eval_setup, tmp_path):
    """双开重试防护：入场翻转后二次 retry 见 running 被拒，不双 worker。"""
    llm = _RecoverableLLM(fail_tts=["tt0000002"], slow=0.3)
    service = eval_setup(llm)
    run_id = _retry_start(service, tmp_path, wait=True)
    service.retry(run_id)  # wait=False：重试片在途（0.3s × 尝试）
    with pytest.raises(EvalValidationError, match="运行中"):
        service.retry(run_id)
    _await_terminal(service, run_id)


def test_retry_seeds_live(eval_setup, tmp_path):
    """入场播种：live.json == ok 行集（行形，与 raw 同形红线）；归档挪走
    raw 后读侧回落源即 live（spec §4.3 入场动作）。"""
    service = eval_setup(_RecoverableLLM(fail_tts=["tt0000002"]))
    run_id = _retry_start(service, tmp_path, wait=True)
    gated = _PhaseLLM()
    gated.gate.clear()
    service._llm = gated  # 稳定观察窗：重试片阻塞在途
    service.retry(run_id)
    live = json.loads((_run_dir(service, run_id) / "live.json")
                      .read_text(encoding="utf-8"))
    assert [r["tt"] for r in live] == ["tt0000001"] and live[0]["ok"] is True
    assert live[0]["gt"] == {"t1": 0.9, "t2": 0.4, "t7": 0.1, "t9": 0.8}
    assert not (_run_dir(service, run_id) / "raw_results.json").exists()
    gated.gate.set()
    _await_terminal(service, run_id)


def test_retry_merges_and_recomputes(eval_setup, tmp_path):
    """合并终态：救回片入 raw、报告重算（失败率警示消除）、meta.retries
    回填、attempt-1 归档旧证据、旁路产物原地不动（spec §4.4/§4.5）。"""
    llm = _RecoverableLLM(fail_tts=["tt0000002"])
    service = eval_setup(llm)
    run_id = _retry_start(service, tmp_path, wait=True)
    assert service.get(run_id).failed == 1
    llm_raw_t1 = _run_dir(service, run_id) / "llm_raw" / "tt0000001.json"
    assert llm_raw_t1.exists()
    llm.recovered = True
    state = service.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0
    assert state.done == state.total == 2
    rows = _raw_rows(service, run_id)
    assert len(rows) == 2 and all(r["ok"] for r in rows)
    assert next(r for r in rows if r["tt"] == "tt0000002")["produced"]
    meta = _read_meta(service, run_id)
    assert (meta["status"], meta["done"], meta["total"],
            meta["failed"]) == ("succeeded", 2, 2, 0)
    report = json.loads((_run_dir(service, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["banner"] is None  # 失败率 >10% 警示随全量口径消除
    assert len(meta["retries"]) == 1
    entry = meta["retries"][0]
    assert (entry["attempt"], entry["n_recovered"], entry["outcome"]) == (
        1, 1, "succeeded")
    assert entry["finished_at"] and entry["scope"] == ["tt0000002"]
    assert entry["llm_max_inflight"] == service.settings.llm_max_inflight
    arch = _run_dir(service, run_id) / "retries" / "attempt-1"
    old_rows = json.loads((arch / "raw_results.json")
                          .read_text(encoding="utf-8"))
    assert next(r for r in old_rows if r["tt"] == "tt0000002")["ok"] is False
    assert (arch / "meta.json").is_file() and (arch / "report.json").is_file()
    assert llm_raw_t1.exists()  # 成功片旁路产物原地不动
    lines = (_run_dir(service, run_id) / "progress.jsonl").read_text(
        encoding="utf-8").splitlines()
    assert sum(1 for line in lines
               if json.loads(line)["tt"] == "tt0000002") >= 2  # 续 append


def test_retry_total_from_source(eval_setup, root6, tmp_path):
    """aborted 余量补齐：终态 total = 源 run total（非重试集大小——Q1
    坏数据坑），done 到全量，余量片照出行。"""
    llm = _RecoverableLLM(fail_all=True)
    service = eval_setup(llm, dataset_root=root6)
    xlsx, md5 = _guard_xlsx(tmp_path)
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library(),
                           concurrency=1, library_xlsx_path=xlsx,
                           library_xlsx_md5=md5, wait=True)
    state = service.get(run_id)
    assert state.status == "aborted" and state.done == ABORT_CONSECUTIVE
    llm.recovered = True
    state = service.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0
    assert state.done == state.total == 6
    meta = _read_meta(service, run_id)
    assert meta["total"] == 6  # 源值
    rows = _raw_rows(service, run_id)
    assert len(rows) == 6 and all(r["ok"] for r in rows)
    assert meta["retries"][0]["n_pending_then"] == 1
    assert meta["retries"][0]["n_failed_then"] == ABORT_CONSECUTIVE


def test_retry_repeated_attempts(eval_setup, tmp_path):
    """重复重试（B-b 裁定）：attempt 链单调递增、每条回填；attempt-2
    归档的是第一次重试后的正典（仍含失败行）。"""
    llm = _RecoverableLLM(fail_tts=["tt0000002"])
    service = eval_setup(llm)
    run_id = _retry_start(service, tmp_path, wait=True)
    state = service.retry(run_id, wait=True)  # 未恢复：仍失败
    assert state.status == "succeeded" and state.failed == 1
    llm.recovered = True
    state = service.retry(run_id, wait=True)
    assert state.failed == 0
    meta = _read_meta(service, run_id)
    assert [e["attempt"] for e in meta["retries"]] == [1, 2]
    assert meta["retries"][0]["n_recovered"] == 0
    assert meta["retries"][1]["n_recovered"] == 1
    arch2 = _run_dir(service, run_id) / "retries" / "attempt-2"
    old = json.loads((arch2 / "raw_results.json").read_text(encoding="utf-8"))
    assert next(r for r in old if r["tt"] == "tt0000002")["ok"] is False


def test_retry_registry_counts(eval_setup, tmp_path):
    """入场计数：done=结转 ok 数 / failed=0（重试轮从零）/ total=源值 /
    started_at=原值（身份不变，轮次时间在 retries）；终态与盘一致。"""
    llm = _RecoverableLLM(fail_tts=["tt0000002"])
    service = eval_setup(llm)
    run_id = _retry_start(service, tmp_path, wait=True)
    original_started = _read_meta(service, run_id)["started_at"]
    llm.recovered = True
    gated = _PhaseLLM()
    gated.gate.clear()
    service._llm = gated
    service.retry(run_id)
    state = service.get(run_id)
    assert state.status == "running"
    assert (state.done, state.failed, state.total) == (1, 0, 2)
    assert state.started_at == original_started and state.finished_at is None
    gated.gate.set()
    final = _await_terminal(service, run_id)
    meta = _read_meta(service, run_id)
    assert (final.status, final.done, final.failed) == (
        meta["status"], meta["done"], meta["failed"])


def test_retry_cancel_midway(eval_setup, tmp_path):
    """重试中取消：终态 cancelled（普通词汇表照旧），归档完好、
    meta.retries.outcome 留痕（spec §4.5 / B-b 裁定）。"""
    llm = _RecoverableLLM(fail_tts=["tt0000002"], slow=0.2)
    service = eval_setup(llm)
    run_id = _retry_start(service, tmp_path, wait=True)
    llm.recovered = True
    service.retry(run_id)  # 重试片在途（0.2s × 尝试）
    assert service.cancel(run_id) is True
    state = _await_terminal(service, run_id)
    assert state.status == "cancelled"
    arch = _run_dir(service, run_id) / "retries" / "attempt-1"
    assert (arch / "raw_results.json").is_file()
    assert (arch / "meta.json").is_file()
    meta = _read_meta(service, run_id)
    assert meta["retries"][0]["outcome"] == "cancelled"


def test_config_from_meta_roundtrip():
    """config_from_meta 逆映射（spec §4.2）：meta_config 四分组逐键回填
    （scorer 组臂值恒 "v5" 常量——组内两键 round-trip；legacy meta 的
    拒绝用例见 test_closed_run_config 与 retry 守卫），缺省与自定义两态
    round-trip 相等（权重串经 parse_weight_triple）。"""
    from tagplatform.services.generation.closed.run_config import (
        config_from_meta,
    )
    from tagplatform.settings import Settings

    settings = Settings(dataset_root="/tmp/na", output_root="/tmp/na")
    default = resolve_eval_config(settings, None)
    assert config_from_meta(meta_config(default)) == default
    custom = resolve_eval_config(
        settings, {"recall_multiplier": 7, "sf_weights": "0.2,0.5,0.3",
                   "confidence_enabled": True})
    assert config_from_meta(meta_config(custom)) == custom


# ---------------------------------------------------------------- 终审修复（2026-12-14 final review）

def test_retry_rejected_during_drain_window(eval_setup, tmp_path):
    """终态落盘窄窗口（终审 Fix 3，镜像 delete 先例）：status 已终态但
    活跃集成员资格仍在（worker 仍在 _write_artifacts）→ retry 拒
    「运行中」，不双 worker、不破 cap 计数。"""
    llm = _RecoverableLLM(fail_tts=["tt0000002"])
    service = eval_setup(llm)
    run_id = _retry_start(service, tmp_path, wait=True)
    assert service.get(run_id).status == "succeeded"
    # 模拟 drain 中间态：终态已翻、活跃集未清
    with service._lock:
        service._active_run_ids = service._active_run_ids + (run_id,)
    try:
        with pytest.raises(EvalValidationError, match="运行中"):
            service.retry(run_id)
    finally:
        with service._lock:
            service._active_run_ids = tuple(
                x for x in service._active_run_ids if x != run_id)


def test_retry_reloads_full_gt_for_pending_movies(eval_setup, root6, tmp_path):
    """余量片 gt 全表重载（终审 Fix 1）：行集反演漏掉未跑片的 gt——重试
    后余量片行带满 gt 向量、不进 invalid，报告回到真全量口径。"""
    llm = _RecoverableLLM(fail_all=True)
    service = eval_setup(llm, dataset_root=root6)
    xlsx, md5 = _guard_xlsx(tmp_path)
    run_id = service.start("emotion", {"mode": "all"}, library=_eval_library(),
                           concurrency=1, library_xlsx_path=xlsx,
                           library_xlsx_md5=md5, wait=True)
    assert service.get(run_id).status == "aborted"
    llm.recovered = True
    state = service.retry(run_id, wait=True)
    assert state.done == state.total == 6
    rows = _raw_rows(service, run_id)
    assert len(rows) == 6
    for r in rows:
        assert r["gt"] == {"t1": 0.9, "t2": 0.4, "t7": 0.1, "t9": 0.8}
    report = json.loads((_run_dir(service, run_id) / "report.json")
                        .read_text(encoding="utf-8"))
    # 救回的余量片不进 invalid（行集反演口径下空 gt 行被静默剔出平均）
    assert report["sample_accounting"]["invalid"] == 0


def test_retry_guard_gt_file_mismatch(eval_setup, tmp_path):
    """gt 文件指纹守卫（终审 Fix 1）：gt 文件变更 → 拒——重载全表不给
    混源开口子（行集反演对 gt 事后变更免疫的性质由 sha8 守卫接棒）。"""
    service = eval_setup()
    run_id = _retry_start(service, tmp_path, wait=True)
    gt_file = Path(_read_meta(service, run_id)["dataset"]["gt_path"])
    gt_file.write_text(gt_file.read_text(encoding="utf-8")
                       + "tt9999,t1,0.5\n", encoding="utf-8")
    with pytest.raises(EvalValidationError, match="gt 文件已变更或缺失"):
        service.retry(run_id)


# ---------------------------------------------------------------- 整库直选对照臂（2026-12-20）：打标策略
# 设计稿 docs/superpowers/specs/2026-12-20-closed-direct-select-design.md。
# 本节钉服务层：直选的起跑校验（三条，注册之前）、meta 留痕（strategy 与
# prompt 版本）、每片产出、落盘报告。报告层的单测（strategy 键、说明行、
# 版本前缀）在前面「整库直选 run 的报告」一小节。


def _direct_config(svc, **extra):
    """直选起跑配置（v2 嵌套组形状）：调用点的扁平键按组归位——
    max_tags/selection_threshold/sf_weights/gate_threshold → ranking、
    enabled/weights/... → confidence、relevance_batch/... → scorer、
    multiplier/.../frame_budget → recall；未知键直接报错（不静默丢）。"""
    partial: dict = {"strategy": "direct"}
    for group, keys in (
            ("ranking", ("max_tags", "selection_threshold", "sf_weights",
                         "gate_threshold")),
            ("confidence", ("enabled", "weights", "variance_tolerance",
                            "fusion_j")),
            ("scorer", ("relevance_batch", "scorer_evi_weights")),
            ("recall", ("multiplier", "per_dir_cap", "batch_size",
                        "frame_budget"))):
        picked = {k: extra.pop(k) for k in keys if k in extra}
        if picked:
            partial[group] = picked
    assert not extra, f"未知配置键: {extra}"
    return resolve_eval_config(svc.settings, partial)


def test_start_direct_strategy_run(svc):
    """直选 run：meta 留痕 strategy 与 prompt 版本、每片产出 K 条且分数
    为 1。"""
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       config=_direct_config(svc, max_tags=2), wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["config"]["strategy"] == "direct"
    assert meta["prompt"] == {"mode": "closed", "version": "direct-1"}
    rows = _raw_rows(svc, run_id)
    assert rows and all(len(r["produced"]) == 2 for r in rows)
    assert all(p["sf"] == 1.0 for r in rows for p in r["produced"])


def test_start_direct_rejects_confidence(svc):
    with pytest.raises(EvalValidationError, match="整库直选不支持置信度计算"):
        svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                  config=_direct_config(svc, enabled=True, max_tags=2))


def test_start_direct_rejects_k_over_eligible(svc):  # Review Focus 4
    with pytest.raises(EvalValidationError, match="超过可选标签数"):
        svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                  config=_direct_config(svc))


def test_start_direct_rejects_library_without_scoring_dirs(svc):  # Review Focus 4
    dirs = [dict(_EVAL_DIRS[0], dir_type="dir_asset")]
    with pytest.raises(EvalValidationError, match="整库直选没有可选标签"):
        svc.start("emotion", {"mode": "all"},
                  library=_eval_library(dirs=dirs),
                  config=_direct_config(svc, max_tags=2))


# ---- 补充用例：直选起跑校验顺序与不留 run、pipeline 缺省、重试与报告
# 的 strategy 留痕 ----

@pytest.mark.parametrize("asset_only,extra,message", [
    # 校验顺序：可选标签检查先于 K 检查——没有可选标签时即便 K 也越界，
    # 报的仍是「没有可选标签」
    (True, {}, "整库直选没有可选标签"),
    # K 检查先于置信度检查——K 越界且开了置信度计算，报的仍是 K 越界
    (False, {"enabled": True}, "超过可选标签数"),
])
def test_start_direct_checks_in_order_and_leave_no_run(
        svc, asset_only, extra, message):
    """三条校验按固定顺序报第一个失败项（用户一次只看到最靠前的那个
    原因）；校验发生在注册之前——被拒的直选起跑不占活跃集合、不建 run
    目录、「当前标签库」不被覆盖。"""
    before = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       wait=True)
    current = svc.current_library
    dirs = [dict(_EVAL_DIRS[0], dir_type="dir_asset")] if asset_only else None
    with pytest.raises(EvalValidationError, match=message):
        svc.start("emotion", {"mode": "all"},
                  library=_eval_library(dirs=dirs),
                  config=_direct_config(svc, **extra))
    assert svc.active_run_ids() == ()
    out = Path(svc.settings.eval_output_root)
    assert [p.name for p in out.iterdir()] == [before]
    assert svc.current_library is current


def test_start_pipeline_strategy_is_the_default(svc):
    """兼容红线（服务层）：请求不带 strategy 与显式带 pipeline 的起跑
    行为相同——都走多腿打分（prompt 版本是整数 7）、留痕 strategy 为
    pipeline；直选的三条校验对多腿打分不起作用（默认 K=10 大于迷你库的
    可选标签数，照常起跑）。"""
    plain = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                      wait=True)
    explicit = svc.start(
        "emotion", {"mode": "all"}, library=_eval_library(),
        config=resolve_eval_config(svc.settings, {"strategy": "pipeline"}),
        wait=True)
    for run_id in (plain, explicit):
        assert svc.get(run_id).status == "succeeded"
        meta = _read_meta(svc, run_id)
        assert meta["config"]["strategy"] == "pipeline"
        assert meta["prompt"] == {"mode": "closed", "version": 7}


def test_retry_direct_run_keeps_strategy(eval_setup, tmp_path):
    """直选 run 原地重试：配置从 meta 留痕重建（config_from_meta 读回
    strategy），救回片仍走直选——产出 K 条、分数为 1；prompt 版本留痕
    不变。"""
    llm = _RecoverableLLM(fail_tts=["tt0000002"])
    service = eval_setup(llm)
    run_id = _retry_start(
        service, tmp_path, wait=True,
        config=_direct_config(service, max_tags=2))
    assert service.get(run_id).failed == 1
    llm.recovered = True
    state = service.retry(run_id, wait=True)
    assert state.status == "succeeded" and state.failed == 0
    rows = _raw_rows(service, run_id)
    recovered = next(r for r in rows if r["tt"] == "tt0000002")
    assert len(recovered["produced"]) == 2
    assert all(p["sf"] == 1.0 for r in rows for p in r["produced"])
    assert _read_meta(service, run_id)["prompt"] == {
        "mode": "closed", "version": "direct-1"}


def test_direct_run_report_carries_strategy_and_note(svc):
    """直选 run 落盘的报告（起跑留痕 → assemble_report 的贯通）：
    report.json 顶层带 strategy，report.md 标题下带说明行、口径一栏的
    prompt 版本原样显示。落盘异常在 worker 里只记日志、run 状态照常，所以
    报告是否生成要读文件确认。"""
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       config=_direct_config(svc, max_tags=2), wait=True)
    run_dir = _run_dir(svc, run_id)
    report = json.loads((run_dir / "report.json")
                        .read_text(encoding="utf-8"))
    assert report["strategy"] == "direct"
    md = (run_dir / "report.md").read_text(encoding="utf-8")
    lines = md.splitlines()
    assert lines[0] == "# 闭环排序评测报告"
    assert lines[2].startswith("> ℹ 整库直选 run：")
    assert "prompt direct-1" in md and "vdirect-1" not in md


# ---- 闭环策略化 T7：preset10 / direct 弃用日志 ----

def test_select_movies_preset10():
    """preset10（拍板 10b）：>10 抽 10（固定 seed 可复现）、<10 全取；
    未知模式报错文案列 preset10。"""
    from tagplatform.services.eval.dataset import (
        PRESET10_SIZE, select_movies)
    usable = [f"tt{i:07d}" for i in range(25)]
    picked = select_movies(usable, "preset10")
    assert PRESET10_SIZE == 10
    assert len(picked) == 10
    assert picked == sorted(picked)
    assert picked == select_movies(usable, "preset10")  # 固定 seed
    assert select_movies(["tt1", "tt2"], "preset10") == ["tt1", "tt2"]
    with pytest.raises(ValueError, match="preset10"):
        select_movies(usable, "nope")


def test_start_direct_deprecation_logged(svc, caplog):
    """direct 弃用期（spec §8 拍板 7）：起跑仍成功 + service 层 WARNING
    弃用日志（等价表达提示）。"""
    import logging
    with caplog.at_level(logging.WARNING,
                         logger="tagplatform.services.eval.service"):
        run_id = svc.start("emotion", {"mode": "all"},
                           library=_eval_library(),
                           config=_direct_config(svc, max_tags=2), wait=True)
    assert svc.get(run_id).status == "succeeded"
    assert any("弃用期" in record.message for record in caplog.records)
