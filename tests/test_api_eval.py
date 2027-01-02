"""闭环评测 admin API 路由契约（Task 6 基础 + Task 2 单片明细 + Task 4
llm-raw）：14 端点 + 错误映射 + app 装配；open-eval Task 6 追加开放评测
端点族（/api/v1/eval/open 11 端点，文件末节）；closed-run-config
2026-12 Task 5 追加 per-run 起跑配置（POST /runs 三分组覆盖 + GET
config-defaults + GET runs/{id}/config，16 端点，文件末节）；整库直选
对照臂 2026-12-20 追加顶层打标策略 strategy（起跑请求 / config-defaults
/ 历史行三处贯通，见「打标策略」一节）。

路由契约钉死（plan Task 6，全部端点 require_admin）：
- GET /datasets → DatasetInfoOut（usable_movies 输出为**数量**；畸形 gt
  文件在扫描层就被跳过，API 列表只见合法数据集；gt 目录下的 csv 文件
  就是数据集——列表零库依赖，library_overlap 键已随交集口径退役）；
- GET /datasets/{id}/movies → [{tt, title}]（未知 dataset 404）；
- POST /runs（Task 10 三路径输入）：错误映射集中在编排层——输入路径
  422（library_xlsx_path 必填/文件存在、gt_path 或 dataset 至少其一、
  dataset_root 是目录）、未知 dataset 404（推导口径才扫描）、服务层
  EvalValidationError → 400、RunBusyError → 409（detail 含「已达上限」与
  活跃 run_id——全形态合计 cap 口径，eval-concurrent 2026-12）；pydantic
  形状校验 422 自动；
- GET /runs → history 摘要行；GET /runs/{id} → RunState 形（404 未知；
  进程内注册表没有时按磁盘历史兜底——/runs 列表里有的 id，详情必须能
  打开）；POST cancel → {ok}（未知/已终态 → ok=false，幂等意图）；
- GET report → report.json（无报告/截断 → 404，与 history 读侧容错同
  口径）；GET files/{name} → FileResponse 白名单五件套（report.json 走
  专用端点不在白名单、白名单外 404）；
- GET runs/{id}/movies → 单片摘要包层 {theta1, theta2, k, n, thetas, ks,
  ns, rows}（报告重设计 2026-12-01 门参化；行序失败置顶、P 升序；gt∩库
  相关集按当前标签库——Task 10 起即 service.current_library）；
  GET runs/{id}/movies/{tt} → 单片明细三表（produced 双 hit 门 + misses
  双门一表；misses 名称回填同按当前标签库）；读侧容错：raw_results.json
  缺失/截断/非 list → 404
  「无单片明细」，档位缺省走常量 0.2/0.8/10/3（meta 档不再参与取值），
  未知 tt → 404；
- GET runs/{id}/movies/{tt}/llm-raw（管线追踪 Task 4）→ 单片 LLM 原始
  输出下载（FileResponse 直下，不进 API 载荷）：三重守卫全 404——run
  目录越界 / tt 文件名白名单外 / tt 不在 raw 行或文件缺失（失败片与老
  run 本就无 raw 文件，404 是既定语义）；摘要行 funnel / 明细 trace /
  misses lost_at 三键恒在，trace 缺失 → null（None≠0）。

夹具：`_write_dataset`（来自 test_closed_eval.py）往
client.app.state.settings.dataset_root 写迷你 MovieTags（绝不扫
/cache/*）；激活 closed 模板由 Base.metadata.create_all 的 after_create
钩子自动播种（Task 3 发现，无需手插）；评测库 = eval 根下 library.xlsx
（`_eval_xlsx_bytes` 双表模板形制，与 gt 标签全集同 id 同名）——Task 10
起评测链零 DB，DB 不再灌评测库，进程内「当前标签库」由种子直设
current_library（等价一次起跑后的 remember 状态）。

busy / cancel / 运行中无报告的确定性时间窗：`_GateLLM` 以 Event 闸住
LLM 调用（经文档化测试缝隙 `app.state.closed_eval._llm` 换入）——首发
run 阻塞在 complete()，第二发起跑必撞 busy，时序由测试显式控制，不靠
sleep 赌机器快慢。
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.users_fixture import become_reviewer

from tagplatform.capabilities.llm import MockLLMClient
from tagplatform.orchestration.content import DatasetRootState
from tagplatform.services.tags.library_xlsx import library_from_xlsx
from test_closed_eval import (
    _write_character_gt,
    _write_dataset,
    _write_scene_gt,
)
from tests.eval_fixture import (
    _CHARACTER_EVAL_DIRS,
    _EVAL_DIRS,
    _EVAL_TAGS,
    _SCENE_EVAL_DIRS,
    _WS_DIRS,
    _WS_TAGS,
    _eval_xlsx_bytes,
    _write_websearch_gt,
)

# 评测 API 端点前缀（本文件所有用例共用）
_BASE = "/api/v1/eval/closed"


class _GateLLM(MockLLMClient):
    """LLM 调用闸门：hold() 后所有 complete 阻塞至 release()。

    busy 409 / cancel / 运行中无报告 404 的时间窗由此钉死（首发 run 的
    complete 阻塞在闸上）；10s 未放行则抛错——测试忘 release 也不会挂死
    套件（run 以失败终态收尾，worker 退出不滞留）。
    """

    def __init__(self) -> None:
        super().__init__()
        self._gate = threading.Event()
        self._gate.set()  # 初始放行

    def hold(self) -> None:
        self._gate.clear()

    def release(self) -> None:
        self._gate.set()

    def complete(self, messages, run_id, json_mode=True):
        if not self._gate.wait(timeout=10):
            raise RuntimeError("闸门超时未放行（测试未 release）")
        return super().complete(messages, run_id)


# 联网评测夹具库文件名（_seed_dataset_and_library 额外写入 eval 根；
# 联网起跑的 library_xlsx_path 缺省指向它——联网目录必须在库里）
_WS_XLSX = "websearch-library.xlsx"


def _seed_dataset_and_library(client: TestClient) -> Path:
    """往 app 的评测数据集根写迷你 MovieTags + 三路径输入用的库 xlsx。

    - 数据集根来自 client fixture 的隔离设置（tmp_path/eval-ds），测试
      间零残留；
    - 库 = eval 根下 library.xlsx（双表模板形制，t1/t2/t7/t9 与 gt 全
      交集）——起跑请求缺省的 library_xlsx_path 指向它（数据层重构
      Task 10：评测库来自磁盘 xlsx，DB 不再灌评测库）；
    - 联网评测夹具随写：gt/websearch.csv（联网格式真值，与闭环列表互
      不可见）+ websearch-library.xlsx（_WS_DIRS/_WS_TAGS，两个
      dir_online 目录——联网起跑缺省的库文件）；
    - 进程内「当前标签库」（movies 端点 gt∩库相关集与 misses 名称回填
      的口径源）同步指到该库——等价于一次起跑后的 remember 状态，供不起跑
      就调读侧端点的用例；
    - 激活 closed 模板由建表钩子自动播种（见模块 docstring），无需手插。
    """
    root = Path(client.app.state.settings.dataset_root)
    _write_dataset(root)
    _write_websearch_gt(root)
    path = root / "library.xlsx"
    path.write_bytes(_eval_xlsx_bytes())
    (root / _WS_XLSX).write_bytes(
        _eval_xlsx_bytes(dirs=_WS_DIRS, tags=_WS_TAGS))
    client.app.state.closed_eval.current_library = library_from_xlsx(
        path.read_bytes())
    return path


def _websearch_library_path(client: TestClient) -> str:
    """联网起跑请求缺省的库文件路径（联网夹具库，含 dir_online 目录）。"""
    return str(Path(client.app.state.settings.dataset_root) / _WS_XLSX)


def _library_xlsx_path(client: TestClient) -> str:
    """三路径输入用例的库文件路径（_seed_* 夹具写入 eval 根的 library.xlsx）。"""
    return str(Path(client.app.state.settings.dataset_root) / "library.xlsx")


def _start_run(client: TestClient, dataset: str = "emotion",
               movies: dict | None = None, **extra) -> dict:
    """起跑（默认 all 模式）→ 响应 body（断言 200 由调用方按需做）。

    library_xlsx_path 缺省指向种子库文件（Task 10 起必填）；显式传
    library_xlsx_path/gt_path/dataset_root 的用例经 **extra 覆盖。"""
    payload = {"dataset": dataset,
               "movies": movies or {"mode": "all"},
               "library_xlsx_path": _library_xlsx_path(client), **extra}
    return client.post(f"{_BASE}/runs", json=payload)


def _await_terminal(client: TestClient, run_id: str,
                    timeout: float = 15.0, base: str = _BASE) -> dict:
    """轮询 GET /runs/{run_id} 至终态，并等 worker 收尾完成（run_id 从
    活跃集合摘除）才返回。

    终态≠收尾完成：注册表先翻终态，落盘与活跃集合摘除在其后（worker
    的写序，见 service._worker 的 finally 块）；retry/删除守卫查的是
    活跃集合——不等到摘除就发 retry，在并行压测（xdist 多 worker CPU
    争抢拉宽窗口）下稳定复现 400「运行中」。base：closed/open 端点族
    共用。超时 fail 不静默。
    """
    deadline = time.monotonic() + timeout
    body: dict = {}
    while time.monotonic() < deadline:
        body = client.get(f"{base}/runs/{run_id}").json()
        if body.get("status") != "running":
            break
        time.sleep(0.01)
    else:
        pytest.fail(f"run {run_id} 未在 {timeout}s 内到达终态")
    service = (client.app.state.closed_eval if "closed" in base
               else client.app.state.open_eval)
    while run_id in service.active_run_ids():
        if time.monotonic() >= deadline:
            pytest.fail(f"run {run_id} 终态后未在 {timeout}s 内收尾")
        time.sleep(0.01)
    return body


def _await_report(client: TestClient, run_id: str,
                  timeout: float = 15.0, base: str = _BASE):
    """轮询报告端点至 200。

    终态落盘存在文档化的非原子窗口（meta→raw→report 写序，注册表先翻
    终态、报告后落盘；读侧 404「无报告」是既定容错语义）——测试轮询到
    报告出现再断言内容，不赌毫秒级窗口。base：closed/open 端点族共用。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.get(f"{base}/runs/{run_id}/report")
        if r.status_code == 200:
            return r
        time.sleep(0.01)
    pytest.fail(f"run {run_id} 的报告未在 {timeout}s 内落盘")


def _await_file(client: TestClient, run_id: str, name: str,
                timeout: float = 5.0, base: str = _BASE):
    """轮询产物文件端点至 200。

    write_report 写序 report.json → report.md → metrics.csv（closed_eval
    :1209 起）：等 report.json 200 后紧接断言 md/csv 仍可能撞上毫秒级
    窗口（负载下的实测 flake，2026-11-21）——同 _await_report 口径轮询。
    base：closed/open 端点族共用。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.get(f"{base}/runs/{run_id}/files/{name}")
        if r.status_code == 200:
            return r
        time.sleep(0.01)
    pytest.fail(f"run {run_id} 的产物 {name} 未在 {timeout}s 内落盘")


def _await_busy_released(service, timeout: float = 5.0) -> None:
    """轮询评测服务活跃集合清空（active_run_ids == ()）。

    既有语义窗口：worker 把注册表 status 翻成终态在先、终态落盘与活跃
    位释放在后（delete 守卫依赖活跃位覆盖写盘窗口——见
    OpenEvalService.delete docstring）。跨形态合计用例在「等对端终态」
    之后立刻反向起跑会撞上这个窗口（对端活跃位尚未释放 → 409），
    轮询到空闲再发起——同 test_delete_run_endpoint 的删除轮询口径。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if service.active_run_ids() == ():
            return
        time.sleep(0.01)
    pytest.fail("对端评测活跃集合未在时限内清空")


# ---------------------------------------------------------------- 数据集列表


def test_datasets_endpoint_shape(client):
    """GET /datasets：合法数据集列表 + 字段契约（usable_movies 是数量；
    交集口径退役——响应不含 library_overlap 键）。"""
    _seed_dataset_and_library(client)
    r = client.get(f"{_BASE}/datasets")
    assert r.status_code == 200
    rows = r.json()
    # 畸形 bad.csv 被扫描层跳过：列表只有 emotion
    assert len(rows) == 1 and rows[0]["id"] == "emotion"
    assert rows[0]["n_movies"] == 3 and rows[0]["n_tags"] == 4
    # 数据集=gt 文件，列表零库依赖：library_overlap 键已退役
    assert "library_overlap" not in rows[0]
    # usable_movies 输出为数量：tt0000003 只有 gt 分没有 content.json → 2
    assert rows[0]["usable_movies"] == 2
    assert rows[0]["gt_path"].endswith("emotion.csv")


def test_dataset_movies_endpoint(client):
    """GET /datasets/{id}/movies：usable 影片 [{tt, title}]；未知 id 404。"""
    _seed_dataset_and_library(client)
    r = client.get(f"{_BASE}/datasets/emotion/movies")
    assert r.status_code == 200
    assert r.json() == [{"tt": "tt0000001", "title": "A Movie"},
                        {"tt": "tt0000002", "title": "B Movie"}]
    missing = client.get(f"{_BASE}/datasets/nope/movies")
    assert missing.status_code == 404 and "不存在" in missing.json()["detail"]


def test_dataset_movies_endpoint_scene_scope(client):
    """GET /datasets/{id}/movies 按 gt 形制分派（修复波 I-1）：scene 数据集
    返回 usable 清单（此前 `_dataset_or_404` 只查三列扫描、movies 只走
    movie_entries → 恒 404，spec §4.2-4「custom 仍按影片选择」支持 scene GT
    + custom）；未知 id 404 文案与 content 分支一致。"""
    _seed_dataset_and_library(client)
    _write_scene_gt(Path(client.app.state.settings.dataset_root))
    r = client.get(f"{_BASE}/datasets/scene-seed/movies")
    assert r.status_code == 200
    assert r.json() == [{"tt": "tt0000001", "title": "A Movie"},
                        {"tt": "tt0000002", "title": "B Movie"}]
    missing = client.get(f"{_BASE}/datasets/scene-nope/movies")
    assert missing.status_code == 404 and "不存在" in missing.json()["detail"]


def test_dataset_movies_endpoint_character_scope(client):
    """GET /datasets/{id}/movies 按 gt 形制分派（修复波 I-1）：character 数据集
    返回 usable 清单（此前 dispatch 只接 content/scene 两支、character GT 落入
    movie_entries 三列扫描 → ValueError → 404，spec §4.2-4「custom 仍按影片
    选择」同样保留 character GT + custom 选片）；未知 id 404 文案与 content
    分支一致。"""
    _seed_dataset_and_library(client)
    _write_character_gt(Path(client.app.state.settings.dataset_root))
    r = client.get(f"{_BASE}/datasets/character-seed/movies")
    assert r.status_code == 200
    assert r.json() == [{"tt": "tt0000001", "title": "A Movie"},
                        {"tt": "tt0000002", "title": "B Movie"}]
    missing = client.get(f"{_BASE}/datasets/character-nope/movies")
    assert missing.status_code == 404 and "不存在" in missing.json()["detail"]


# ------------------------------------------- 场景级列表与摘要（scene Phase 3a）


def test_datasets_endpoint_lists_scene_and_character_scope(client):
    """GET /datasets 合并 content+scene+character 三扫描（按 id 排序）：
    scene 数据集带 scope="scene"/n_scenes；character 数据集带
    scope="character"/n_characters；content 数据集 scope="content"、两粒度
    计数恒 None。"""
    _seed_dataset_and_library(client)
    _write_scene_gt(Path(client.app.state.settings.dataset_root))
    _write_character_gt(Path(client.app.state.settings.dataset_root))
    rows = client.get(f"{_BASE}/datasets").json()
    # 同 gt 目录三形制互斥并存，合并后按 id 排序
    assert [r["id"] for r in rows] == ["character-seed", "emotion",
                                       "scene-seed"]
    scene = next(r for r in rows if r["id"] == "scene-seed")
    assert scene["scope"] == "scene"
    # _write_scene_gt：tt0000001 两场景 + tt0000002 一场景 = 3
    assert scene["n_scenes"] == 3
    assert scene["n_movies"] == 2 and scene["n_tags"] == 3
    assert scene["n_characters"] is None
    character = next(r for r in rows if r["id"] == "character-seed")
    assert character["scope"] == "character"
    # _write_character_gt：tt0000001 两角色 + tt0000002 一角色 = 3
    assert character["n_characters"] == 3
    assert character["n_movies"] == 2 and character["n_tags"] == 3
    assert character["n_scenes"] is None
    content = next(r for r in rows if r["id"] == "emotion")
    assert content["scope"] == "content"
    assert content["n_scenes"] is None and content["n_characters"] is None


def test_dataset_or_404_resolves_scene_and_character_datasets(client):
    """scene-closed-eval + character-closed-eval：_dataset_or_404 按
    gt_scope 三扫描分派——场景级/角色级数据集按 dataset id 起跑（UI 唯一
    路径）不再 404；三形制都查不到才是真 404（报错文案与既往一致）。"""
    from fastapi import HTTPException

    from tagplatform.orchestration.eval import _dataset_or_404

    _seed_dataset_and_library(client)
    _write_scene_gt(Path(client.app.state.settings.dataset_root))
    _write_character_gt(Path(client.app.state.settings.dataset_root))
    root = client.app.state.settings.dataset_root
    scene = _dataset_or_404(root, "scene-seed")
    assert scene.scope == "scene" and scene.n_scenes == 3
    character = _dataset_or_404(root, "character-seed")
    assert character.scope == "character" and character.n_characters == 3
    content = _dataset_or_404(root, "emotion")
    assert content.scope == "content"
    with pytest.raises(HTTPException) as exc:
        _dataset_or_404(root, "scene-nope")
    assert exc.value.status_code == 404
    assert "不存在" in exc.value.detail


def test_run_summary_scene_metrics(client):
    """/runs 摘要按粒度二形带出：schema 3 场景 run 带 evaluation_scope=
    "scene" 与场景四键（θ0.8/K2 主格直取，内容五键 None）；老 content run
    （schema 2）场景键 None、p10 照常——pydantic 默认值兜底，老 run 零影响。"""
    out = Path(client.app.state.settings.eval_output_root)
    scene_dir = out / "run-scene"
    scene_dir.mkdir(parents=True)
    (scene_dir / "meta.json").write_text(json.dumps({
        "run_id": "run-scene", "status": "succeeded", "done": 2, "total": 2,
        "failed": 0, "started_at": "2026-12-20T10:00:00+00:00",
        "dataset": {"id": "scene-seed"}}, ensure_ascii=False), encoding="utf-8")
    (scene_dir / "report.json").write_text(json.dumps({
        "schema": 3, "evaluation_scope": "scene",
        "grid": [{"theta": 0.8, "k": 2, "n_valid": 3, "precision": 0.71,
                  "recall": 0.55, "ndcg": 0.66, "hit_rate": 0.62}],
    }, ensure_ascii=False), encoding="utf-8")
    content_dir = out / "run-content"
    content_dir.mkdir()
    (content_dir / "meta.json").write_text(json.dumps({
        "run_id": "run-content", "status": "succeeded", "done": 131,
        "total": 131, "failed": 0,
        "started_at": "2026-12-19T10:00:00+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")
    # schema 2 内容报告（与 test_history_summary_five_metrics 同形制手造值）
    (content_dir / "report.json").write_text(json.dumps({
        "schema": 2,
        "grid": [
            {"theta": 0.2, "k": 10, "n_valid": 131, "precision": 0.4127,
             "recall": 0.29, "precision_random": 0.1, "recall_random": 0.1},
            {"theta": 0.8, "k": 10, "n_valid": 86, "precision": 0.5,
             "recall": 0.62, "precision_random": 0.1, "recall_random": 0.12},
        ],
        "n_grid": [{"k": 10, "n": 3, "n_valid": 131, "p": 0.6863, "r": 0.2288,
                    "hits": 899, "p_random": 0.361, "r_random": 0.12}],
        "ndcg": {"continuous": [], "graded": [
            {"lo": 0.2, "hi": 0.8, "k": 10, "n_valid": 131, "ndcg": 0.6596,
             "ndcg_random": 0.5}]},
    }, ensure_ascii=False), encoding="utf-8")

    rows = client.get(f"{_BASE}/runs").json()
    scene = next(r for r in rows if r["run_id"] == "run-scene")
    assert scene["evaluation_scope"] == "scene"
    assert (scene["p2"], scene["r2"], scene["ndcg2"], scene["hit2"]) == \
        (0.71, 0.55, 0.66, 0.62)
    # 粒度二形不混排：场景行内容五键恒 None
    assert scene["p10"] is None and scene["ndcg10_graded"] is None
    old = next(r for r in rows if r["run_id"] == "run-content")
    assert old["evaluation_scope"] is None and old["p2"] is None
    assert (old["p10"], old["r10"], old["ndcg10_graded"]) == \
        (0.4127, 0.62, 0.6596)


def test_run_summary_running_scene_scope_from_meta(client):
    """运行中 scene run 的评测粒度不误显内容级（修复波 M-1）：report.json
    未落盘 → _read_summary 不出 evaluation_scope 键，history 组装行用 meta
    兜底（与 input_modality 同款手法）；终态 report 侧键优先
    （test_run_summary_scene_metrics 钉死），指标仍宁缺勿假全 None。"""
    out = Path(client.app.state.settings.eval_output_root)
    d = out / "run-scene-running"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({
        "run_id": "run-scene-running", "status": "running", "done": 0,
        "total": 2, "failed": 0,
        "started_at": "2026-12-20T11:00:00+00:00",
        "evaluation_scope": "scene", "dataset": {"id": "scene-seed"}},
        ensure_ascii=False), encoding="utf-8")
    rows = client.get(f"{_BASE}/runs").json()
    row = next(r for r in rows if r["run_id"] == "run-scene-running")
    assert row["status"] == "interrupted"  # 注册表无 → 进程死亡残留语义
    assert row["evaluation_scope"] == "scene"  # meta 兜底
    assert (row["p2"], row["r2"], row["ndcg2"], row["hit2"]) == \
        (None, None, None, None)


# ---------------------------------------------------------------- 起跑与错误映射


def test_start_validation_400(client):
    """未知 dataset → 404；服务层 EvalValidationError → 400（不占 busy 位）。"""
    _seed_dataset_and_library(client)
    r_missing = _start_run(client, dataset="nope")
    assert r_missing.status_code == 404 and "不存在" in r_missing.json()["detail"]
    r = _start_run(client, movies={"mode": "custom", "ids": ["tt9999"]})
    assert r.status_code == 400
    r2 = _start_run(client, concurrency=0)
    assert r2.status_code == 400
    # 校验失败不占 busy 位：紧随其后的合法起跑照常受理
    r3 = _start_run(client)
    assert r3.status_code == 200
    assert _await_terminal(client, r3.json()["run_id"])["status"] == "succeeded"


def test_start_run_accepts_recall_order_ranking(client):
    """API 排序词表含 recall_order（2026-12-28 直通对照臂）：请求级
    Literal 放行、run 正常收敛；组合腿在服务层 400（校验五，不占 busy）。"""
    _seed_dataset_and_library(client)
    ok = _start_run(client, ranking={"strategies": [{"type": "recall_order"}],
                                     "retention": "global"})
    assert ok.status_code == 200
    assert _await_terminal(client, ok.json()["run_id"])["status"] == "succeeded"
    combo = _start_run(client, ranking={"strategies": [
        {"type": "recall_order"}, {"type": "relevance_est"}]})
    assert combo.status_code == 400
    assert "单独使用" in combo.json()["detail"]


def test_start_busy_409(client, monkeypatch):
    """cap 准入（端点层，eval-concurrent 2026-12）：eval_max_active_runs=1
    时双发起跑——闸门 LLM 闸住首发 run → 第二发 409，detail 含「已达上限」
    与活跃 run_id。"""
    _seed_dataset_and_library(client)
    monkeypatch.setattr(client.app.state.settings, "eval_max_active_runs", 1)
    gate = _GateLLM()
    gate.hold()
    service = client.app.state.closed_eval
    original_llm = service._llm
    service._llm = gate  # 文档化测试缝隙：换慢 LLM 创造 busy 时间窗
    try:
        r1 = _start_run(client)
        assert r1.status_code == 200
        run_id = r1.json()["run_id"]
        r2 = _start_run(client)
        assert r2.status_code == 409
        assert "已达上限" in r2.json()["detail"]
        assert run_id in r2.json()["detail"]
    finally:
        gate.release()
        service._llm = original_llm
    # 放行后首发 run 正常收敛（终态 succeeded，活跃位随 worker 释放）
    assert _await_terminal(client, run_id)["status"] == "succeeded"


# ---------------------------------------------------------------- 三路径输入（数据层重构 Task 10）
#
# 起跑请求新口径：library_xlsx_path（必填）+ gt_path（显式优先，dataset
# 推导兜底）+ dataset_root（可空回落 override/settings）；库来自磁盘 xlsx
# （library_from_xlsx 桥接），评测链零 DB。


def test_start_run_three_path_inputs(client):
    """三路径给全：library_xlsx_path + gt_path + dataset_root → 起跑成功，
    meta 的 gt_path/dataset 口径如实记录。"""
    _seed_dataset_and_library(client)
    root = client.app.state.settings.dataset_root
    gt = str(Path(root) / "gt" / "emotion.csv")
    r = _start_run(client, gt_path=gt, dataset_root=root)
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    meta = _await_file(client, run_id, "meta.json").json()
    assert meta["dataset"]["gt_path"] == gt
    assert meta["dataset"]["id"] == "emotion"
    assert meta["library"]["n_tags"] == 4  # xlsx 库口径
    # 库来源留痕：起跑 xlsx 路径 + 文件 md5（指纹随机跨 run 不可比对，
    # 归因靠这对字段）
    xlsx = _library_xlsx_path(client)
    assert meta["library"]["xlsx_path"] == xlsx
    assert meta["library"]["xlsx_md5"] == hashlib.md5(
        Path(xlsx).read_bytes()).hexdigest()


@pytest.mark.empty_library
def test_start_run_library_not_from_db(client):
    """库不读 DB（零 DB 红线）：DB 标签两表为空（empty_library 关掉默认
    灌入）起跑仍成功——库来自 library_xlsx_path 的 xlsx。"""
    _seed_dataset_and_library(client)
    from sqlalchemy import text

    with client.app.state.engine.connect() as con:
        for table in ("tag_catalog", "tag_define"):
            assert con.execute(
                text(f"select count(*) from {table}")).scalar() == 0
    r = _start_run(client)
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"


def test_start_run_input_path_errors_422(client):
    """三路径输入校验（422 口径，输入契约先于 404/400/409）：

    - library_xlsx_path 文件不存在 → 422 带路径；
    - 库文件坏字节（非 xlsx）→ 422 带 library_from_xlsx 解析明细；
    - gt_path 文件不存在 → 422 带路径；
    - gt_path 与 dataset 都缺 → 422（兼容口径：至少其一）；
    - dataset_root 不是目录 → 422 带路径。
    """
    _seed_dataset_and_library(client)
    r = _start_run(client, library_xlsx_path="/no/such/library.xlsx")
    assert r.status_code == 422 and "/no/such/library.xlsx" in r.json()["detail"]
    bad = Path(client.app.state.settings.dataset_root) / "bad-library.xlsx"
    bad.write_bytes(b"not-an-xlsx")
    r = _start_run(client, library_xlsx_path=str(bad))
    assert r.status_code == 422 and "header" in r.json()["detail"]
    r = _start_run(client, gt_path="/no/such/gt.csv")
    assert r.status_code == 422 and "/no/such/gt.csv" in r.json()["detail"]
    r = client.post(f"{_BASE}/runs", json={
        "library_xlsx_path": _library_xlsx_path(client),
        "movies": {"mode": "all"}})
    assert r.status_code == 422 and "gt_path" in r.json()["detail"]
    r = _start_run(client, dataset_root="/no/such/root")
    assert r.status_code == 422 and "/no/such/root" in r.json()["detail"]
    # 输入契约失败不占 busy 位：紧随其后的合法起跑照常受理
    r_ok = _start_run(client)
    assert r_ok.status_code == 200
    assert _await_terminal(client, r_ok.json()["run_id"])["status"] == "succeeded"


def test_start_run_gt_path_accepted(client, tmp_path):
    """起跑带显式 gt_path → 200 且响应含 run_id 键（端点契约：dataset 给
    扫描不存在的 id 也照收——编排层 gt 显式时不走 dataset 404）。三路径
    优先级与 meta 口径属 service 语义，对位见 test_closed_eval.py::
    test_start_explicit_gt_path。"""
    _seed_dataset_and_library(client)
    root = Path(client.app.state.settings.dataset_root)
    # gt_path 指向 emotion.csv 的副本，dataset 给扫描不存在的 id
    gt = tmp_path / "renamed-gt.csv"
    gt.write_text((root / "gt" / "emotion.csv").read_text(encoding="utf-8"),
                  encoding="utf-8")
    r = _start_run(client, dataset="nope-id", gt_path=str(gt))
    assert r.status_code == 200, r.text
    assert "run_id" in r.json()


def test_datasets_response_has_no_overlap_key(client):
    """交集口径退役（数据集列表优化 Task 2）：datasets 响应零库依赖——
    起跑（xlsx 库进入进程）前后都不含 library_overlap 键，列表与
    remember 的「当前标签库」状态无关。"""
    root = Path(client.app.state.settings.dataset_root)
    _write_dataset(root)
    # 库文件就位但未起跑：库未进入进程
    (root / "library.xlsx").write_bytes(_eval_xlsx_bytes())
    rows = client.get(f"{_BASE}/datasets").json()
    assert "library_overlap" not in rows[0]
    r = _start_run(client)
    assert r.status_code == 200
    run_id = r.json()["run_id"]
    _await_terminal(client, run_id)
    _await_busy_released(client.app.state.closed_eval)
    # 起跑后库已 remember 进进程：列表依旧零库依赖（不再读库算交集）
    rows = client.get(f"{_BASE}/datasets").json()
    assert "library_overlap" not in rows[0]


# ---------------------------------------------------------------- 端到端


def test_run_end_to_end(client):
    """起跑 → 轮询终态 → 报告 / 文件 / 历史一条龙（mock llm 毫秒级）。"""
    _seed_dataset_and_library(client)
    r = _start_run(client)
    assert r.status_code == 200
    run_id = r.json()["run_id"]
    body = _await_terminal(client, run_id)
    assert body["status"] == "succeeded"
    assert body["done"] == body["total"] == 2 and body["failed"] == 0
    # RunState 形字段齐全（含终态时刻）
    assert {"run_id", "status", "done", "total", "failed", "started_at",
            "finished_at", "error"} <= set(body)
    assert body["finished_at"] is not None  # 终态时刻（ISO 串）

    rep = _await_report(client, run_id)
    assert "grid" in rep.json()
    assert rep.json()["banner"] is None  # 全量成功无部分运行 banner

    # 文件白名单内：report.md 可下载（md/csv 在 json 后落盘，轮询到出现）
    assert _await_file(client, run_id, "report.md").status_code == 200

    # 历史列表含本 run（记录行五指标随报告落盘：格 (θ0.2, K10) 在固定档内）
    rows = client.get(f"{_BASE}/runs").json()
    mine = next(row for row in rows if row["run_id"] == run_id)
    assert mine["status"] == "succeeded" and mine["dataset_id"] == "emotion"
    assert mine["p10"] is not None and mine["ndcg10_graded"] is not None
    assert mine["p10_n3"] is not None and mine["r10_n3"] is not None
    assert mine["finished_at"] is not None  # 历史行也透出终态时刻


def test_files_whitelist_404(client):
    """files 白名单：五件套 200；report.json 走专用端点不在白名单、
    白名单外任意名 → 404。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client).json()["run_id"]
    _await_terminal(client, run_id)
    # 先等报告落盘（终态写序 meta→raw→report 的窄窗口），再验白名单全量稳定
    # （md/csv 在 json 后毫秒级落盘，逐文件轮询——同 _await_report 口径）
    _await_report(client, run_id)
    base = f"{_BASE}/runs/{run_id}/files"
    for name in ("report.md", "metrics.csv", "raw_results.json",
                 "meta.json", "progress.jsonl"):
        assert _await_file(client, run_id, name).status_code == 200, name
    assert client.get(f"{base}/whatever.txt").status_code == 404
    assert client.get(f"{base}/report.json").status_code == 404


# ---------------------------------------------------------------- 删除


def test_delete_run_endpoint(client):
    """DELETE 终态 run：200 {ok} → 详情/列表 404；重复删除 → 404。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client).json()["run_id"]
    _await_terminal(client, run_id)
    _await_report(client, run_id)
    # 报告落盘后 active 位可能还有毫秒级释放窗口：短轮询到 200
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        r = client.delete(f"{_BASE}/runs/{run_id}")
        if r.status_code == 200:
            break
        time.sleep(0.01)
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert client.get(f"{_BASE}/runs/{run_id}").status_code == 404
    # 重复删除 → 404（资源消失语义，与 GET 未知 run 同口径）
    assert client.delete(f"{_BASE}/runs/{run_id}").status_code == 404
    # 历史列表不再含该 run
    assert all(row["run_id"] != run_id
               for row in client.get(f"{_BASE}/runs").json())


def test_delete_active_run_409(client):
    """运行中删除 → 409 带原因（active 位守卫）。"""
    _seed_dataset_and_library(client)
    gate = _GateLLM()
    gate.hold()
    service = client.app.state.closed_eval
    original_llm = service._llm
    service._llm = gate
    try:
        run_id = _start_run(client).json()["run_id"]
        r = client.delete(f"{_BASE}/runs/{run_id}")
        assert r.status_code == 409
        assert "不可删除" in r.json()["detail"]
    finally:
        gate.release()
        service._llm = original_llm
    _await_terminal(client, run_id)


# ---------------------------------------------------------------- 取消


def test_cancel_endpoint(client):
    """cancel：受理 {ok: true} → 终态 cancelled；重复取消 {ok: false}；
    运行中无报告 → 404，终态后报告落盘（部分运行 banner 响亮）。"""
    _seed_dataset_and_library(client)
    gate = _GateLLM()
    gate.hold()
    service = client.app.state.closed_eval
    original_llm = service._llm
    service._llm = gate
    try:
        run_id = _start_run(client).json()["run_id"]
        # 在途运行、报告未落盘 → 404「无报告」（与 history 读侧容错同口径）
        assert client.get(f"{_BASE}/runs/{run_id}/report").status_code == 404
        r = client.post(f"{_BASE}/runs/{run_id}/cancel")
        assert r.status_code == 200 and r.json() == {"ok": True}
    finally:
        gate.release()
        service._llm = original_llm
    body = _await_terminal(client, run_id)
    assert body["status"] == "cancelled"
    # 幂等：已终态再取消 → ok=false（不报错、不影响已落盘结果）
    assert client.post(f"{_BASE}/runs/{run_id}/cancel").json() == {"ok": False}
    # 取消 run 的报告随终态落盘：部分运行 banner 必在
    rep = _await_report(client, run_id)
    assert rep.json()["banner"] is not None


# ---------------------------------------------------------------- run 详情与未知


def test_unknown_run_404_and_empty_listing(client):
    """未知 run_id：详情/报告/文件 404；无 run 时历史列表为空。"""
    _seed_dataset_and_library(client)
    assert client.get(f"{_BASE}/runs/run-unknown").status_code == 404
    assert client.get(f"{_BASE}/runs/run-unknown/report").status_code == 404
    assert client.get(
        f"{_BASE}/runs/run-unknown/files/report.md").status_code == 404
    assert client.get(f"{_BASE}/runs").json() == []


def test_get_run_disk_only_fallback(client):
    """详情端点「注册表 miss 磁盘兜底 200」分支：注册表没有的 run 按磁盘
    历史兜底（上一进程残留），meta.status=running 且不在注册表 →
    interrupted（与 /runs 列表口径一致）；老 run meta 无 finished_at
    键 → None（兼容）。open/websearch 两形逐字镜像同一 get_eval_run
    分支，closed 一处即钉住三形共享契约。"""
    _seed_dataset_and_library(client)
    out = Path(client.app.state.settings.eval_output_root)
    d = out / "run-diskonly"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({
        "run_id": "run-diskonly", "status": "running", "done": 1,
        "total": 3, "failed": 0, "started_at": "2026-11-19T10:00:00+00:00",
        "dataset": {"id": "emotion"}}, ensure_ascii=False), encoding="utf-8")
    r = client.get(f"{_BASE}/runs/run-diskonly")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "interrupted"
    assert body["done"] == 1 and body["total"] == 3
    assert body["run_id"] == "run-diskonly"
    assert body["finished_at"] is None  # 老 run meta 无该键 → None（兼容）


# ---------------------------------------------------------------- admin 门槛


# ---------------------------------------------------------------- 数据集根路径


def test_empty_startup_root_cannot_read_working_directory(client, tmp_path, monkeypatch):
    _write_dataset(tmp_path)
    library = tmp_path / "library.xlsx"
    library.write_bytes(_eval_xlsx_bytes())
    monkeypatch.chdir(tmp_path)
    client.app.state.dataset_root_state = DatasetRootState("")
    monkeypatch.setattr(client.app.state.settings, "dataset_root", "")

    content_url = "/api/v1/dataset"
    assert client.get(f"{content_url}/root").json() == {"root": "", "is_default": True}
    assert client.get(f"{content_url}/assets").json() == []
    assert client.get(f"{content_url}/assets/tt0000001").status_code == 404
    generation = client.post("/api/v1/generation/runs", json={"mode": "closed"})
    assert generation.status_code == 422
    assert "未配置数据集根目录" in generation.json()["detail"]

    for mode in ("closed", "open", "websearch"):
        url = f"/api/v1/eval/{mode}"
        assert client.get(f"{url}/dataset-root").json() == {"root": "", "is_default": True}
        payload = {"movies": {"mode": "all"}, "library_xlsx_path": str(library)}
        if mode == "open":
            assert client.get(f"{url}/movies").status_code == 422
        else:
            assert client.get(f"{url}/datasets").json() == []
            payload["dataset"] = "emotion"
        response = client.post(f"{url}/runs", json=payload)
        assert response.status_code == 422
        assert "未配置数据集根目录" in response.json()["detail"]

    assert client.post(f"{content_url}/root", json={"root": str(tmp_path)}).status_code == 200
    assert client.get(f"{content_url}/assets/tt0000001").status_code == 200
    assert client.post(f"{_BASE}/dataset-root", json={"root": str(tmp_path)}).status_code == 200
    assert [row["id"] for row in client.get(f"{_BASE}/datasets").json()] == ["emotion"]


def test_dataset_root_default_and_switch(client, tmp_path):
    """GET 默认态 → POST 切有效根（读路径跟随）→ 无效根 400/422，失败不变更。

    进程内 override（spec 2026-11-20-eval-dataset-root-design）：重启回落
    .env 默认由 is_default 表达；400 语义 = 目录不存在/非目录/扫描零有效
    数据集，原因写进 detail。
    """
    _seed_dataset_and_library(client)
    # 默认态：root = settings 值、is_default=True
    r = client.get(f"{_BASE}/dataset-root")
    assert r.status_code == 200
    body = r.json()
    assert body["root"] == str(client.app.state.settings.dataset_root)
    assert body["is_default"] is True

    # 第二个有效根（同构迷你数据集）→ 200；GET 反映且 is_default=False；
    # GET /datasets 的 gt_path 指向新根（读路径走 effective_root）
    root_b = tmp_path / "ds-b"
    root_b.mkdir()
    _write_dataset(root_b)
    r = client.post(f"{_BASE}/dataset-root", json={"root": str(root_b)})
    assert r.status_code == 200
    assert r.json() == {"root": str(root_b), "is_default": False}
    body = client.get(f"{_BASE}/dataset-root").json()
    assert body["root"] == str(root_b)
    assert body["is_default"] is False
    rows = client.get(f"{_BASE}/datasets").json()
    assert len(rows) == 1 and rows[0]["id"] == "emotion"
    assert rows[0]["gt_path"].startswith(str(root_b))

    # 二次 POST 相同根 → 200 幂等
    assert client.post(f"{_BASE}/dataset-root",
                       json={"root": str(root_b)}).status_code == 200

    # 空字符串 → 422（形状校验）
    assert client.post(f"{_BASE}/dataset-root",
                       json={"root": ""}).status_code == 422
    # 不存在路径 → 400 带原因
    r = client.post(f"{_BASE}/dataset-root",
                    json={"root": str(tmp_path / "nope")})
    assert r.status_code == 400
    assert "不存在" in r.json()["detail"]
    # 文件（非目录）→ 400
    a_file = tmp_path / "plain.txt"
    a_file.write_text("x", encoding="utf-8")
    assert client.post(f"{_BASE}/dataset-root",
                       json={"root": str(a_file)}).status_code == 400
    # 目录存在但扫描零有效数据集 → 400 带原因
    empty_dir = tmp_path / "empty-dir"
    empty_dir.mkdir()
    r = client.post(f"{_BASE}/dataset-root", json={"root": str(empty_dir)})
    assert r.status_code == 400
    assert "数据集" in r.json()["detail"]
    # 失败的 POST 不变更生效值
    assert client.get(f"{_BASE}/dataset-root").json()["root"] == str(root_b)


def test_dataset_root_accepts_scene_or_character_only_root(client, tmp_path):
    """只有 scene/character 四列 gt（无 content 三列 gt）的根也能设置
    dataset-root（修复 2026-12-31：此前 set_dataset_root 只校验三列
    scan_datasets → 场景/角色-only 根 400 误拒，与 list_datasets 三扫描
    合并口径矛盾）；空根照旧 400。"""
    # scene-only 根
    scene_root = tmp_path / "scene-only"
    _write_dataset(scene_root)
    (scene_root / "gt" / "emotion.csv").unlink()
    _write_scene_gt(scene_root)
    r = client.post(f"{_BASE}/dataset-root", json={"root": str(scene_root)})
    assert r.status_code == 200
    rows = client.get(f"{_BASE}/datasets").json()
    assert [row["id"] for row in rows] == ["scene-seed"]
    assert rows[0]["scope"] == "scene"
    # character-only 根
    char_root = tmp_path / "char-only"
    _write_dataset(char_root)
    (char_root / "gt" / "emotion.csv").unlink()
    _write_character_gt(char_root)
    r = client.post(f"{_BASE}/dataset-root", json={"root": str(char_root)})
    assert r.status_code == 200
    rows = client.get(f"{_BASE}/datasets").json()
    assert [row["id"] for row in rows] == ["character-seed"]
    assert rows[0]["scope"] == "character"
    # 两粒度都缺（gt 目录空）→ 400 照旧
    no_gt_root = tmp_path / "no-gt"
    _write_dataset(no_gt_root)
    (no_gt_root / "gt" / "emotion.csv").unlink()
    r = client.post(f"{_BASE}/dataset-root", json={"root": str(no_gt_root)})
    assert r.status_code == 400
    assert "数据集" in r.json()["detail"]


def test_admin_only_all_endpoints(client):
    """全部 15 端点仅 admin：建 reviewer → 换登录态 → 逐一 403。"""
    _seed_dataset_and_library(client)
    become_reviewer(client)

    run_id = "run-anything"
    checks = [
        lambda: client.get(f"{_BASE}/datasets"),
        lambda: client.get(f"{_BASE}/datasets/emotion/movies"),
        lambda: client.post(f"{_BASE}/runs",
                            json={"dataset": "emotion",
                                  "movies": {"mode": "all"}}),
        lambda: client.get(f"{_BASE}/runs"),
        lambda: client.get(f"{_BASE}/runs/{run_id}"),
        lambda: client.post(f"{_BASE}/runs/{run_id}/cancel"),
        lambda: client.delete(f"{_BASE}/runs/{run_id}"),
        lambda: client.get(f"{_BASE}/runs/{run_id}/report"),
        lambda: client.get(f"{_BASE}/runs/{run_id}/files/report.md"),
        lambda: client.get(f"{_BASE}/runs/{run_id}/movies"),
        lambda: client.get(f"{_BASE}/runs/{run_id}/movies/{run_id}"),
        lambda: client.get(f"{_BASE}/dataset-root"),
        lambda: client.post(f"{_BASE}/dataset-root",
                            json={"root": "/cache/MovieTags"}),
        # per-run 配置两读端点（closed-run-config Task 5）同门槛
        lambda: client.get(f"{_BASE}/config-defaults"),
        lambda: client.get(f"{_BASE}/runs/{run_id}/config"),
        # 场景读侧两端点（scene-closed-eval Phase 3b）同门槛
        lambda: client.get(f"{_BASE}/runs/{run_id}/scenes"),
        lambda: client.get(f"{_BASE}/runs/{run_id}/movies/{run_id}"
                           "/scenes/scene_001"),
    ]
    for check in checks:
        assert check().status_code == 403
    client.post("/api/v1/auth/logout")
    for check in checks:
        assert check().status_code == 401


# ---------------------------------------------------------------- 单片明细两端点（badcase 视图）

# 手写 run 目录的默认 id（本节用例共用）
_MOVIES_RUN = "run-movies"


def _movies_row(tt, gt, produced, *, ok=True, error=None, elapsed_ms=1200):
    """手造一条 raw_results.json 行（形状 = closed_eval 终态落盘行）。"""
    return {"tt": tt, "title": f"片名 {tt}", "ok": ok, "error": error,
            "produced": produced, "gt": dict(gt), "elapsed_ms": elapsed_ms}


def _movies_prod(tag_id, sf, *, tag_name=None):
    """手造一条 produced 条目（confidence/evidence_count 给常规值）。"""
    return {"tag_id": tag_id, "tag_name": tag_name or tag_id, "sf": sf,
            "confidence": 0.9, "evidence_count": 2}


def _movies_rows():
    """默认行数据：一部 hit（A）+ 一部失败（B），指标手算值钉死：

    - A（tt0000001）：produced 故意乱序（t2 在 t1 前）——明细按 (-sf, tag)
      防御重排后 t1 在前；zz 不在本批 gt 并集 → 空间外；t9 gt=0.1 < θ →
      产出不命中；t7 ≥θ 未产出 → 漏检（库映射 t7→喜剧 回填名称）。
      p@10 = 2/10、r@20 = 2/3、spearman = 0.4（四键秩 [4,3,1,2]×[4,2,3,1]）。
    - B（tt0000002）：ok=False + error → 摘要置顶、指标全 None
      （n_relevant 仍按 gt∩库 ≥θ 计 1）。
    """
    a = _movies_row(
        "tt0000001", {"t1": 0.9, "t2": 0.8, "t7": 0.85, "t9": 0.1},
        [_movies_prod("t2", 0.80, tag_name="动作"),
         _movies_prod("t1", 0.90, tag_name="悬疑"),
         _movies_prod("zz", 0.99, tag_name="噪声"),
         _movies_prod("t9", 0.75, tag_name="爱情")])
    b = _movies_row("tt0000002", {"t7": 0.9}, [], ok=False, error="boom",
                    elapsed_ms=300)
    return [a, b]


def _write_movies_run(client, *, run_id=_MOVIES_RUN, rows=None,
                      write_raw=True, write_meta=True, grid=True,
                      thetas=None):
    """手写一个终态 run 目录（磁盘夹具模式：直接落盘 meta/raw、不经起跑）：
    raw_results.json + meta.json；grid=False 时 meta 不带 thetas/ks 键
    （老 run 形态）；thetas 覆写夹具网格（拆 θ 用例需要 0.8 档）。"""
    out = Path(client.app.state.settings.eval_output_root)
    d = out / run_id
    d.mkdir(parents=True)
    if write_raw:
        (d / "raw_results.json").write_text(
            json.dumps(rows if rows is not None else _movies_rows(),
                       ensure_ascii=False), encoding="utf-8")
    if write_meta:
        meta = {"run_id": run_id, "status": "succeeded", "done": 2,
                "total": 2, "failed": 1, "dataset": {"id": "emotion"},
                "started_at": "2026-11-21T10:00:00+00:00",
                # 真 run 起跑即写 library 定位（读侧按 run 自己的库取口径）
                "library": {"xlsx_path": _library_xlsx_path(client)}}
        if grid:
            meta["thetas"] = [0.2, 0.4, 0.6]
            meta["ks"] = [5, 10, 20]
        if thetas is not None:
            meta["thetas"] = thetas
        (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False),
                                     encoding="utf-8")
    return d


def test_run_movies_endpoint(client):
    """GET /runs/{id}/movies：包层常量缺省（0.2/0.8/10/3，meta 档不再
    参与取值）；行序失败置顶（输入序 A,B → 输出 B,A）；摘要行全键齐 +
    五指标手算值。"""
    _seed_dataset_and_library(client)
    _write_movies_run(client)
    r = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies")
    assert r.status_code == 200
    body = r.json()
    assert (body["theta1"], body["theta2"], body["k"],
            body["n"]) == (0.2, 0.8, 10, 3)
    assert body["thetas"] == [0.2, 0.5, 0.8]
    assert body["ks"] == [10, 15, 20]
    assert body["ns"] == [1, 2, 3]
    assert [row["tt"] for row in body["rows"]] == ["tt0000002", "tt0000001"]
    fail, hit = body["rows"]
    assert fail["ok"] is False and fail["error"] == "boom"
    assert fail["p_at_k"] is None and fail["r_at_k"] is None
    assert fail["spearman"] is None and fail["n_relevant"] == 1
    assert hit["ok"] is True
    assert hit["p_at_k"] == pytest.approx(0.2)  # 2 命中 / k=10
    assert hit["r_at_k"] == pytest.approx(2 / 3)  # 2 / 3 个相关（0.8 边界入 θ2 集）
    # 口径统一 2026-12-02：窗=全 gt 4 标签（< n·k=30）→ hits=3 →
    # p_n=3/10（固定分母）、r_n=3/4（实际窗大小）
    assert hit["p_n_at_k"] == pytest.approx(0.3)
    assert hit["r_n_at_k"] == pytest.approx(0.75)
    # 分级 nDCG@10 (0.2/0.8)：实际 [2,2,0]、理想 [2,2,2,0]
    assert hit["ndcg_at_k"] == pytest.approx(0.7654, abs=1e-3)
    assert hit["spearman"] == pytest.approx(0.4)
    assert (hit["n_produced"], hit["n_relevant"]) == (4, 3)
    # 摘要行全键契约（不多不少；管线追踪 Task 4 增 funnel 恒在键——
    # 本夹具 raw 行无 trace → null；闭环优化 2027-01 增 scene_scope
    # 恒在键——raw 行无该键 → null）
    assert {"tt", "title", "ok", "error", "spearman", "p_at_k", "r_at_k",
            "p_n_at_k", "r_n_at_k", "ndcg_at_k", "elapsed_ms", "n_produced",
            "n_relevant", "funnel", "scene_scope"} == set(hit)
    assert hit["scene_scope"] is None  # 老 run 无键 → null（None≠「all」）


def test_run_movie_detail_endpoint(client):
    """GET /runs/{id}/movies/{tt}：三表齐全 + 双 hit 门 + misses 双标记与
    名称回填；防御重排（produced 原始序 t2 在前 → t1 在前）；失败片三表
    全空；未知 tt → 404。"""
    _seed_dataset_and_library(client)
    _write_movies_run(client)
    r = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt0000001")
    assert r.status_code == 200
    body = r.json()
    assert body["tt"] == "tt0000001" and body["ok"] is True
    assert (body["theta1"], body["theta2"], body["k"],
            body["n"]) == (0.2, 0.8, 10, 3)
    assert [p["tag_id"] for p in body["produced"]] == ["t1", "t2", "t9"]
    # 双 hit 门：gt≥θ1 与 ∈窗（窗=全 gt 4 标签 < n·k=30 → 全 True）
    assert [(p["hit_theta1"], p["hit_n"]) for p in body["produced"]] == [
        (True, True), (True, True), (False, True)]
    assert body["produced"][0]["gt_score"] == 0.9
    assert body["produced"][0]["tag_name"] == "悬疑"
    assert body["produced"][2]["gt_score"] == 0.1  # 产出但 <θ1 → 不命中
    assert set(body["produced"][0]) == {"tag_id", "tag_name", "sf",
                                        "confidence", "evidence_count",
                                        "gt_score", "hit_theta1", "hit_n",
                                        "target_type", "target_id", "evidence"}
    assert body["out_of_space"] == [
        {"tag_id": "zz", "tag_name": "噪声", "sf": 0.99}]
    # misses：θ2 门 {t1,t2,t7} ∪ 窗 − top-K {t1,t2,t9} = {t7}（双标记全真）
    assert body["misses"] == [
        {"tag_id": "t7", "tag_name": "喜剧", "gt_score": 0.85,
         "miss_theta2": True, "miss_n": True,
         "lost_at": None}]  # 夹具 raw 行无 trace → lost_at null（None≠0）
    # 失败片：三表全空、error 原样、档位键仍在
    r2 = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt0000002")
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["ok"] is False and d2["error"] == "boom"
    assert (d2["produced"] == [] and d2["out_of_space"] == []
            and d2["misses"] == [])
    assert (d2["theta1"], d2["theta2"], d2["k"],
            d2["n"]) == (0.2, 0.8, 10, 3)
    # 未知 tt → 404
    r3 = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt9999999")
    assert r3.status_code == 404
    assert "tt9999999" in r3.json()["detail"]


def _meta_with_library(client, run_dir: Path) -> None:
    """磁盘夹具 meta 补 library.xlsx_path（真 run 起跑即写的形态）。"""
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    meta["library"] = {"xlsx_path": _library_xlsx_path(client)}
    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False),
                                       encoding="utf-8")


def _ban_db_library(monkeypatch) -> None:
    """评测链禁读 DB 库守卫：try_load_library 打洞即炸（读侧不得兜底 DB）。"""
    from tagplatform.services.tags import library as tags_library

    def _forbidden(*args, **kwargs):
        raise AssertionError("评测链禁读 DB 库（try_load_library 被调用）")

    monkeypatch.setattr(tags_library, "try_load_library", _forbidden)


def test_movies_served_from_persisted_breakdown(client, monkeypatch):
    """评测指标落盘（2026-12-20）：终态 run 的 breakdown.json 命中即直读
    ——orchestration.summarize_movies 打洞后端点仍 200 且逐字段一致
    （重启不再依赖进程内库快照现算）。"""
    _seed_dataset_and_library(client)
    _write_movies_run(client)
    first = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies")
    assert first.status_code == 200
    # 模拟终态落盘：写入与端点载荷同形的 breakdown.json
    run_dir = Path(client.app.state.settings.eval_output_root) / _MOVIES_RUN
    (run_dir / "breakdown.json").write_text(first.text, encoding="utf-8")
    from tagplatform.orchestration import eval as closed_orch

    def _forbidden(*args, **kwargs):
        raise AssertionError("命中 breakdown.json 时读侧不得现算")

    monkeypatch.setattr(closed_orch, "summarize_movies", _forbidden)
    second = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies")
    assert second.status_code == 200
    assert second.json() == first.json()


def test_movies_metrics_survive_restart_via_meta_library(client, monkeypatch):
    """重启回归钉（8200 重启 → current_library=None → 全部「暂无」）：
    无 breakdown.json 的老 run 形态下，读侧按 run meta 记录的 xlsx 装载
    库现算——指标出数；评测链禁读 DB 库。"""
    _seed_dataset_and_library(client)
    run_dir = _write_movies_run(client)
    _meta_with_library(client, run_dir)
    client.app.state.closed_eval.current_library = None
    _ban_db_library(monkeypatch)
    body = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies").json()
    hit = next(row for row in body["rows"] if row["ok"])
    assert hit["p_at_k"] == pytest.approx(0.2)
    assert hit["r_at_k"] == pytest.approx(2 / 3)
    assert hit["n_relevant"] == 3


def test_movie_detail_survives_restart_via_meta_library(client, monkeypatch):
    """明细端点同口径（重启场景）：misses 分类与名称回填按 run meta 的
    xlsx 库（期望值与 test_run_movie_detail_endpoint 完全一致——
    current_library=None 不再降级口径）；评测链禁读 DB 库。"""
    _seed_dataset_and_library(client)
    run_dir = _write_movies_run(client)
    _meta_with_library(client, run_dir)
    client.app.state.closed_eval.current_library = None
    _ban_db_library(monkeypatch)
    r = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt0000001")
    assert r.status_code == 200
    body = r.json()
    assert body["misses"] == [
        {"tag_id": "t7", "tag_name": "喜剧", "gt_score": 0.85,
         "miss_theta2": True, "miss_n": True, "lost_at": None}]
    assert body["produced"][0]["tag_name"] == "悬疑"


def test_movies_404_when_raw_results_missing_or_truncated(client):
    """读侧容错：raw_results.json 缺失 / 截断 / 非 list → 404「无单片明细」
    （运行中 run 与 meta→raw 写序非原子窗口，不 500）；摘要与明细端点
    同口径。"""
    _seed_dataset_and_library(client)
    d = _write_movies_run(client, write_raw=False)
    r = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies")
    assert r.status_code == 404
    assert "无单片明细" in r.json()["detail"]
    # 截断 JSON → 同 404（两端点都断言）
    (d / "raw_results.json").write_text("{截断", encoding="utf-8")
    r2 = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies")
    assert r2.status_code == 404 and "无单片明细" in r2.json()["detail"]
    r2d = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt0000001")
    assert r2d.status_code == 404 and "无单片明细" in r2d.json()["detail"]
    # 合法 JSON 但非 list → 同 404
    (d / "raw_results.json").write_text('{"tt": "x"}', encoding="utf-8")
    r3 = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies")
    assert r3.status_code == 404 and "无单片明细" in r3.json()["detail"]


def test_movies_404_when_rows_not_dict_shaped(client):
    """行级形状守卫（终审 Important）：raw_results.json 是合法 JSON list
    但行不是 dict（['abc'] → AttributeError）或行缺 tt 键（[{'nott': 1}]
    → KeyError）→ 同 404「无单片明细」，不 500（读侧容错承诺延伸到行级，
    两端点同口径）。"""
    _seed_dataset_and_library(client)
    d = _write_movies_run(client, rows=["abc"])
    r = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies")
    assert r.status_code == 404 and "无单片明细" in r.json()["detail"]
    r2 = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt0000001")
    assert r2.status_code == 404 and "无单片明细" in r2.json()["detail"]
    # 行是 dict 但缺 tt 键 → 同 404
    (d / "raw_results.json").write_text('[{"nott": 1}]', encoding="utf-8")
    r3 = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies")
    assert r3.status_code == 404 and "无单片明细" in r3.json()["detail"]


def test_movies_default_grid_when_meta_missing(client):
    """meta.json 缺失 / 有 meta 但无 thetas·ks 键（老 run）/ 只有 ks 无
    thetas → 档位一律常量缺省（报告重设计 2026-12-01：档位全局固定，
    meta 档不再参与取值——含 ks 也不再用）。"""
    _seed_dataset_and_library(client)
    _write_movies_run(client, write_meta=False)
    r = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies")
    assert r.status_code == 200
    body = r.json()
    assert (body["theta1"], body["theta2"], body["k"],
            body["n"]) == (0.2, 0.8, 10, 3)
    assert len(body["rows"]) == 2  # 指标照算（rows 有数）
    # meta 存在但缺 thetas/ks 键 → 同常量缺省
    _write_movies_run(client, run_id="run-movies-oldmeta", grid=False)
    body2 = client.get(f"{_BASE}/runs/run-movies-oldmeta/movies").json()
    assert (body2["theta1"], body2["theta2"], body2["k"],
            body2["n"]) == (0.2, 0.8, 10, 3)
    # meta 只有 ks 无 thetas → ks 也不参与（k 恒常量 10）
    out = Path(client.app.state.settings.eval_output_root)
    d3 = out / "run-movies-ks-only"
    d3.mkdir()
    (d3 / "raw_results.json").write_text(
        json.dumps(_movies_rows(), ensure_ascii=False), encoding="utf-8")
    (d3 / "meta.json").write_text(
        json.dumps({"run_id": "run-movies-ks-only", "ks": [5]},
                   ensure_ascii=False), encoding="utf-8")
    body3 = client.get(f"{_BASE}/runs/run-movies-ks-only/movies").json()
    assert (body3["theta1"], body3["theta2"], body3["k"],
            body3["n"]) == (0.2, 0.8, 10, 3)


def test_movies_run_dir_guard(client):
    """run_id 路径守卫（同 files 端点守卫模式）：越界形态 run_id → 404。
    `..%2F` 解码后含 / 路由段即不匹配；反斜杠/绝对路径形态能进端点。
    Linux 上走 rows 回落（「单片明细」）；Windows resolve 会先判 run 越界
    （「run 不存在」）——两者同为守卫 404，非路由裸 Not Found。"""
    _seed_dataset_and_library(client)
    assert client.get(f"{_BASE}/runs/..%2Fescape/movies").status_code == 404
    r = client.get(f"{_BASE}/runs/..%5Cescape/movies")
    assert r.status_code == 404 and (
        "单片明细" in r.json()["detail"] or "评测 run 不存在" in r.json()["detail"])
    r2 = client.get(f"{_BASE}/runs/..%5Cescape/movies/tt0000001")
    assert r2.status_code == 404 and (
        "单片明细" in r2.json()["detail"] or "评测 run 不存在" in r2.json()["detail"])
    r3 = client.get(f"{_BASE}/runs/C:%5CWindows%5Ctemp/movies")
    assert r3.status_code == 404 and (
        "单片明细" in r3.json()["detail"] or "评测 run 不存在" in r3.json()["detail"])


# ------------------------------------------ 场景读侧两端点（scene Phase 3b）

# 手写 scene run 目录的默认 id（本节用例共用）
_SCENE_RUN = "run-scenes"


def _scene_prod(tag_id, sf, scene_id, *, tag_name=None):
    """手造一条场景挂载 produced 条目（Phase 3 八键形制，证据一条）。"""
    return {"tag_id": tag_id, "tag_name": tag_name or tag_id, "sf": sf,
            "confidence": 0.9, "evidence_count": 1,
            "target_type": "scene", "target_id": scene_id,
            "evidence": [{"scene_id": scene_id, "start_ms": 0,
                          "end_ms": 60000, "description": f"{tag_id} 证据"}]}


def _scene_cand(tag_id, scene_id, outcome, *, sf=None, applicability=None):
    """手造一条 trace 候选行（复合键 (tag_id, "scene", scene_id) 挂载）。"""
    return {"tag_id": tag_id, "tag_name": tag_id, "dir_id": "dir_scene_eval",
            "dir_path": None, "recall": 0.9, "batch": 1,
            "target_type": "scene", "target_id": scene_id,
            "outcome": outcome, "applicability": applicability, "sf": sf}


def _scene_rows():
    """默认行数据（手算基准钉死：θ=0.8、k=2；库 scene 粒度 = {t1,t2,t7,t9}
    ——t5 挂 content 粒度目录，专门钉「相关集只收 scene 粒度标签」过滤）：

    - A（tt0000001，ok）三场景：
      scene_001 relevance={t1,t2,t7}（≥0.8 全 3 个；t5∈gt 但非 scene 粒度
      被过滤、t9∈库但不在本场景 gt），挂载 4 条（空间外 zz + 库内非本场景
      gt 的 t9@0.95 占坑），eligible 排序后 ranked=(t9,t2) → P@2=0.5、
      R@2=1/3、nDCG@2=0.8·log₃2/(1+0.9·log₃2)≈0.322、Hit=True；misses：
      t1 本场景排名 2≥k → kept_below_k、t7 本场景无候选（他场景 kept 不
      掩护——复合键归因）→ unrecalled；
      scene_002 relevance={t9,t7,t2}、ranked=(t9,t7) → P@2=1.0、R@2=2/3、
      nDCG@2=1.0；misses：t2 本场景候选 m_cap → outcome 透传（t2 未在本
      场景产出，他场景 kept 不掩蔽）；
      scene_003 gt 全在库外（zz9）→ 无效场景：四指标 None、n_relevant 0。
    - B（tt0000002，ok）：scene_001 ranked=(t1,) → P@2=0.5、R@2=1/3、
      nDCG@2≈0.627；misses：t7 候选 gate → gate、t2 无候选 → unrecalled。
    - C（tt0000003，failed）：error=boom → 场景行 ok=False、指标 None、
      n_relevant 照数 1。
    行序（失败置顶 → p 升序 → null 垫底 → tt/scene_id）：C/s1、A/s1、
    B/s1、A/s2、A/s3。
    """
    a = {
        "tt": "tt0000001", "title": "片名 tt0000001", "ok": True,
        "error": None, "elapsed_ms": 1200,
        "gt": {"scene_001": {"t1": 1.0, "t2": 0.8, "t7": 0.9, "t5": 0.9},
               "scene_002": {"t9": 1.0, "t7": 0.85, "t2": 0.84},
               "scene_003": {"zz9": 1.0}},
        "produced": [
            _scene_prod("zz", 0.99, "scene_001", tag_name="噪声"),
            _scene_prod("t9", 0.95, "scene_001", tag_name="爱情"),
            _scene_prod("t2", 0.90, "scene_001", tag_name="动作"),
            _scene_prod("t1", 0.80, "scene_001", tag_name="悬疑"),
            _scene_prod("t9", 0.88, "scene_002", tag_name="爱情"),
            _scene_prod("t7", 0.86, "scene_002", tag_name="喜剧"),
        ],
        "trace": {
            "max_tags": 10,
            "candidates": [
                _scene_cand("t1", "scene_001", "kept", sf=0.80,
                            applicability=5),
                _scene_cand("t2", "scene_001", "kept", sf=0.90,
                            applicability=5),
                _scene_cand("t9", "scene_001", "kept", sf=0.95,
                            applicability=4),
                _scene_cand("t9", "scene_002", "kept", sf=0.88,
                            applicability=4),
                _scene_cand("t7", "scene_002", "kept", sf=0.86,
                            applicability=3),
                _scene_cand("t2", "scene_002", "m_cap", applicability=2),
            ],
            "batches": [{"dir_id": "dir_scene_eval", "batch": 1, "n": 6,
                         "parse_retried": False}],
            "fabricated": [],
        },
    }
    b = {
        "tt": "tt0000002", "title": "片名 tt0000002", "ok": True,
        "error": None, "elapsed_ms": 900,
        "gt": {"scene_001": {"t1": 0.9, "t7": 0.85, "t2": 0.82}},
        "produced": [_scene_prod("t1", 0.88, "scene_001", tag_name="悬疑")],
        "trace": {
            "max_tags": 10,
            "candidates": [
                _scene_cand("t7", "scene_001", "gate", applicability=3),
                _scene_cand("t9", "scene_001", "unmentioned"),
                _scene_cand("t1", "scene_001", "kept", sf=0.88,
                            applicability=5),
            ],
            "batches": [{"dir_id": "dir_scene_eval", "batch": 1, "n": 3,
                         "parse_retried": False}],
            "fabricated": [],
        },
    }
    c = {
        "tt": "tt0000003", "title": "片名 tt0000003", "ok": False,
        "error": "boom", "elapsed_ms": 300,
        "gt": {"scene_001": {"t1": 1.0}},
        "produced": [],
    }
    return [a, b, c]


def _write_scene_run(client, *, run_id=_SCENE_RUN, rows=None, write_raw=True,
                     root=True, tag_universe=None):
    """手写一个终态 scene run 目录（磁盘夹具模式，_write_movies_run 同款）：
    meta 带 evaluation_scope/library/dataset.root（裁决 1——场景明细端点
    现读 content.json）；raw_results 行 gt 为嵌套场景表。库 = 混合粒度
    评测库（dir_scene_eval scene 粒度 t1/t2/t7/t9 + dir_eval content 粒度
    t5），md5 照实计算（_run_library 缓存键）；root=False 时 meta 不带
    dataset.root（老 run 形态——scene 元信息 None）。tag_universe 缺省不写
    （旧 run 形态——读侧回落批内 gt_space）；传入即 meta 起跑留痕键
    （修复波 I-2 用例钉「计分资格域 = meta.tag_universe」）。"""
    out = Path(client.app.state.settings.eval_output_root)
    d = out / run_id
    d.mkdir(parents=True)
    if write_raw:
        (d / "raw_results.json").write_text(
            json.dumps(rows if rows is not None else _scene_rows(),
                       ensure_ascii=False), encoding="utf-8")
    ds_root = Path(client.app.state.settings.dataset_root)
    xlsx = ds_root / "scene-library.xlsx"
    scene_tags = [
        {"tag_id": tag_id, "dir_id": "dir_scene_eval", "tag_name": name,
         "tag_type": "val_fixed", "description": "场景评测夹具标签",
         "status": "active"}
        for tag_id, name in (("t1", "悬疑"), ("t2", "动作"),
                             ("t7", "喜剧"), ("t9", "爱情"))]
    xlsx.write_bytes(_eval_xlsx_bytes(
        dirs=[*_EVAL_DIRS, *_SCENE_EVAL_DIRS],
        tags=[*scene_tags,
              {"tag_id": "t5", "dir_id": "dir_eval", "tag_name": "内容粒度",
               "tag_type": "val_fixed", "description": "内容级夹具标签",
               "status": "active"}]))
    xlsx_md5 = hashlib.md5(xlsx.read_bytes()).hexdigest()
    meta = {"run_id": run_id, "status": "succeeded", "done": 3, "total": 3,
            "failed": 1, "started_at": "2026-12-20T10:00:00+00:00",
            "evaluation_scope": "scene", "dataset": {"id": "scene-seed"},
            "library": {"xlsx_path": str(xlsx), "xlsx_md5": xlsx_md5}}
    if root:
        meta["dataset"]["root"] = str(ds_root)
    if tag_universe is not None:
        meta["tag_universe"] = tag_universe
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False),
                                 encoding="utf-8")
    return d


def test_run_scenes_endpoint(client):
    """GET /runs/{id}/scenes（spec §5.2）：包层恰三键、行序失败置顶 →
    p 升序 → tt/scene_id；逐场景四指标手算对齐 + 全键契约；无效场景与
    失败片场景行指标 None（None≠0）；θ 档可拆（1.0 档相关集只剩 t1）。"""
    _seed_dataset_and_library(client)
    _append_scene_002(client)  # content 补 scene_002（明细元信息用例）
    _write_scene_run(client)
    r = client.get(f"{_BASE}/runs/{_SCENE_RUN}/scenes")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"theta", "k", "rows"}
    assert (body["theta"], body["k"]) == (0.8, 2)
    assert [(row["tt"], row["scene_id"]) for row in body["rows"]] == [
        ("tt0000003", "scene_001"),  # 失败置顶
        ("tt0000001", "scene_001"), ("tt0000002", "scene_001"),
        ("tt0000001", "scene_002"), ("tt0000001", "scene_003")]
    c1, a1, b1, a2, a3 = body["rows"]
    # 行全键契约（spec §5.2 十一键，不多不少）
    assert set(a1) == {"tt", "title", "scene_id", "ok", "n_produced",
                       "n_relevant", "p_at_k", "r_at_k", "ndcg_at_k",
                       "hit_at_k", "elapsed_ms"}
    assert (a1["ok"], a1["n_produced"], a1["n_relevant"]) == (True, 4, 3)
    assert a1["p_at_k"] == pytest.approx(0.5)
    assert a1["r_at_k"] == pytest.approx(1 / 3)
    assert a1["ndcg_at_k"] == pytest.approx(0.3219, abs=1e-3)
    assert a1["hit_at_k"] is True and a1["elapsed_ms"] == 1200
    assert b1["p_at_k"] == pytest.approx(0.5)
    assert b1["r_at_k"] == pytest.approx(1 / 3)
    assert b1["ndcg_at_k"] == pytest.approx(0.6266, abs=1e-3)
    assert (b1["n_produced"], b1["n_relevant"], b1["hit_at_k"]) == (1, 3, True)
    assert (a2["p_at_k"], a2["r_at_k"], a2["ndcg_at_k"]) == (
        pytest.approx(1.0), pytest.approx(2 / 3), pytest.approx(1.0))
    assert a2["hit_at_k"] is True and a2["n_relevant"] == 3
    # 无效场景（gt 全在库外）：四指标 None、n_relevant 0（None≠0）
    assert (a3["p_at_k"], a3["r_at_k"], a3["ndcg_at_k"],
            a3["hit_at_k"]) == (None, None, None, None)
    assert (a3["n_relevant"], a3["n_produced"], a3["ok"]) == (0, 0, True)
    # 失败片场景行：ok=False、指标 None、n_relevant 照数
    assert c1["ok"] is False
    assert (c1["p_at_k"], c1["r_at_k"], c1["ndcg_at_k"],
            c1["hit_at_k"]) == (None, None, None, None)
    assert (c1["n_relevant"], c1["n_produced"]) == (1, 0)
    # θ 档可拆（1.0：relevance 只剩 t1 → 产出 t9/t2 全脱靶，零产出≠缺数据）
    body10 = client.get(f"{_BASE}/runs/{_SCENE_RUN}/scenes?theta=1.0").json()
    assert body10["theta"] == 1.0
    row = next(r for r in body10["rows"]
               if (r["tt"], r["scene_id"]) == ("tt0000001", "scene_001"))
    assert (row["n_relevant"], row["p_at_k"], row["r_at_k"]) == (1, 0.0, 0.0)
    assert row["hit_at_k"] is False


def test_run_scenes_theta_validation(client):
    """θ 档位校验（movies 端点同款语义校验集中编排层）：挂载档位外 → 400
    带合法值清单。"""
    _seed_dataset_and_library(client)
    _write_scene_run(client)
    r = client.get(f"{_BASE}/runs/{_SCENE_RUN}/scenes?theta=0.3")
    assert r.status_code == 400 and "0.5" in r.json()["detail"]


def test_run_scene_detail_endpoint(client):
    """GET /runs/{id}/movies/{tt}/scenes/{scene_id}（spec §5.3/§6.5）：
    包层全键 + 场景元信息（meta.dataset.root 现读 content.json，裁决 1）+
    top（eligible 排序 / gt 原分 / θ 门命中 / 证据）+ misses（复合键
    lost_at：kept_below_k vs unrecalled）+ out_of_space + 场景过滤 trace
    （dir_path 回填、m_cap 计数）；失败片三表全空 trace=None；未知
    tt/scene → 404。"""
    _seed_dataset_and_library(client)
    _append_scene_002(client)
    _write_scene_run(client)
    r = client.get(
        f"{_BASE}/runs/{_SCENE_RUN}/movies/tt0000001/scenes/scene_001")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"tt", "title", "ok", "error", "elapsed_ms", "theta",
                         "k", "scene", "top", "misses", "out_of_space",
                         "trace"}
    assert (body["theta"], body["k"], body["ok"]) == (0.8, 2, True)
    assert body["scene"] == {"scene_id": "scene_001", "start_ms": 0,
                             "end_ms": 60000, "description": "开场对话。"}
    # top：eligible（库∩gt 空间）(-sf, tag) 防御排序后 top-2——t9@0.95
    # （库内、gt 空间内但本场景 gt 无此标签 → gt_score None 不命中）压过
    # t2@0.90（0.8 边界 ≥θ 命中）；证据四字段（url 可选键缺省 null 透出，
    # 与 movies 明细 EvidenceItemOut 同序列化口径）
    assert body["top"] == [
        {"rank": 1, "tag_id": "t9", "tag_name": "爱情", "sf": 0.95,
         "gt_score": None, "hit": False,
         "evidence": [{"scene_id": "scene_001", "start_ms": 0,
                       "end_ms": 60000, "description": "t9 证据",
                       "url": None}]},
        {"rank": 2, "tag_id": "t2", "tag_name": "动作", "sf": 0.9,
         "gt_score": 0.8, "hit": True,
         "evidence": [{"scene_id": "scene_001", "start_ms": 0,
                       "end_ms": 60000, "description": "t2 证据",
                       "url": None}]}]
    # misses：≥θ 相关 − top2 = {t1, t7}，按 gt 分降序；复合键归因——
    # t1 本场景排名 2≥k → kept_below_k；t7 本场景无候选（仅他场景 kept，
    # 影片级聚合会误判 None）→ unrecalled
    assert body["misses"] == [
        {"tag_id": "t1", "tag_name": "悬疑", "gt_score": 1.0,
         "lost_at": "kept_below_k"},
        {"tag_id": "t7", "tag_name": "喜剧", "gt_score": 0.9,
         "lost_at": "unrecalled"}]
    assert body["out_of_space"] == [
        {"tag_id": "zz", "tag_name": "噪声", "sf": 0.99}]
    # trace：场景过滤候选（服务端序=召回序）+ 过滤子集漏斗十键 + dir_path
    # 回填（run 自带库）
    assert [c["tag_id"] for c in body["trace"]["candidates"]] == [
        "t1", "t2", "t9"]
    assert body["trace"]["candidates"][0]["dir_path"] == "场景标签"
    assert body["trace"]["counts"] == {
        "n_recall": 3, "n_mentioned": 3, "n_kept": 3, "n_gate": 0,
        "n_unmountable": 0, "n_m_cap": 0, "n_fabricated": 0, "n_batches": 1,
        "parse_retries": 0, "max_tags": 10}
    # scene_002：元信息取自 content 第二场景；top 全命中；misses：t2 未在
    # 本场景产出、候选 m_cap → outcome 透传（他场景 kept 不掩蔽）
    d2 = client.get(
        f"{_BASE}/runs/{_SCENE_RUN}/movies/tt0000001/scenes/scene_002").json()
    assert d2["scene"] == {"scene_id": "scene_002", "start_ms": 60000,
                           "end_ms": 120000, "description": "开场对话。"}
    assert [(t["tag_id"], t["rank"], t["gt_score"], t["hit"])
            for t in d2["top"]] == [("t9", 1, 1.0, True),
                                    ("t7", 2, 0.85, True)]
    assert d2["misses"] == [
        {"tag_id": "t2", "tag_name": "动作", "gt_score": 0.84,
         "lost_at": "m_cap"}]
    assert [c["tag_id"] for c in d2["trace"]["candidates"]] == [
        "t9", "t7", "t2"]
    assert d2["trace"]["counts"]["n_m_cap"] == 1
    # scene_003（无效场景）：content 无此场景 → scene=None；三表全空
    d3 = client.get(
        f"{_BASE}/runs/{_SCENE_RUN}/movies/tt0000001/scenes/scene_003").json()
    assert d3["scene"] is None
    assert (d3["top"], d3["misses"], d3["out_of_space"]) == ([], [], [])
    assert d3["trace"]["candidates"] == []
    # B：gate / unrecalled 归因 + unmentioned 候选透传（sf None）
    d4 = client.get(
        f"{_BASE}/runs/{_SCENE_RUN}/movies/tt0000002/scenes/scene_001").json()
    assert [(m["tag_id"], m["lost_at"]) for m in d4["misses"]] == [
        ("t7", "gate"), ("t2", "unrecalled")]
    assert [(c["tag_id"], c["outcome"], c["sf"])
            for c in d4["trace"]["candidates"]] == [
        ("t7", "gate", None), ("t9", "unmentioned", None),
        ("t1", "kept", 0.88)]
    assert d4["trace"]["counts"]["n_mentioned"] == 2
    # 失败片：三表全空、error 原样、trace=None、scene=None（tt0000003 无
    # content.json——元信息读取失败不弄挂端点）
    d5 = client.get(
        f"{_BASE}/runs/{_SCENE_RUN}/movies/tt0000003/scenes/scene_001").json()
    assert d5["ok"] is False and d5["error"] == "boom"
    assert (d5["top"], d5["misses"], d5["out_of_space"]) == ([], [], [])
    assert d5["trace"] is None and d5["scene"] is None
    # 未知 tt / 未知 scene_id → 404
    r6 = client.get(
        f"{_BASE}/runs/{_SCENE_RUN}/movies/tt9999999/scenes/scene_001")
    assert r6.status_code == 404
    r7 = client.get(
        f"{_BASE}/runs/{_SCENE_RUN}/movies/tt0000001/scenes/scene_999")
    assert r7.status_code == 404


def test_run_scene_guards(client):
    """错误映射：未知 run 两端点 404「评测 run 不存在」；content run（老
    run 无 evaluation_scope 键同拒）400「该 run 不是场景级评测」（文案钉
    死，spec §7.2）；他片场景 404；raw_results 缺失 404「无单片明细」；
    dataset.root 缺失（老 run 形态）明细照常 200、scene 元信息 None。"""
    _seed_dataset_and_library(client)
    _write_movies_run(client)  # content run（meta 无 evaluation_scope 键）
    _write_scene_run(client)
    assert client.get(f"{_BASE}/runs/run-nope/scenes").status_code == 404
    r = client.get(f"{_BASE}/runs/run-nope/movies/tt0000001/scenes/scene_001")
    assert r.status_code == 404 and "评测 run 不存在" in r.json()["detail"]
    for path in (f"{_BASE}/runs/{_MOVIES_RUN}/scenes",
                 f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt0000001"
                 "/scenes/scene_001"):
        resp = client.get(path)
        assert resp.status_code == 400
        assert resp.json()["detail"] == "该 run 不是场景级评测"
    # scene_002 是 tt0000001 的场景：跨片查询同 404（明细按 tt 行内查找）
    r2 = client.get(
        f"{_BASE}/runs/{_SCENE_RUN}/movies/tt0000002/scenes/scene_002")
    assert r2.status_code == 404
    _write_scene_run(client, run_id="run-scenes-noraw", write_raw=False)
    r3 = client.get(f"{_BASE}/runs/run-scenes-noraw/scenes")
    assert r3.status_code == 404 and "无单片明细" in r3.json()["detail"]
    _write_scene_run(client, run_id="run-scenes-noroot", root=False)
    resp = client.get(
        f"{_BASE}/runs/run-scenes-noroot/movies/tt0000001/scenes/scene_001")
    assert resp.status_code == 200 and resp.json()["scene"] is None


def _universe_rows():
    """I-2 子集 run 夹具：单 ok 片单场景，批内 gt 只有 t1；产出 t3@0.95
    （只在 meta.tag_universe——模拟 preset30/custom 子集 run 里「批外片
    贡献的 universe 标签」）+ t1@0.85（库 scene 粒度、批内 gt 都在）。"""
    return [{
        "tt": "tt0000001", "title": "片名 tt0000001", "ok": True,
        "error": None, "elapsed_ms": 1000,
        "gt": {"scene_001": {"t1": 1.0}},
        "produced": [_scene_prod("t3", 0.95, "scene_001", tag_name="批外宇宙"),
                     _scene_prod("t1", 0.85, "scene_001", tag_name="悬疑")],
    }]


def test_scene_readside_universe_from_meta(client):
    """读侧计分资格域 = meta.tag_universe（修复波 I-2）：子集 run 的标签
    只在 meta.tag_universe、不在批内 gt 键并集——产出照常进计分（t3 占
    Top 2 一坑把 t1 压到 rank 2，nDCG 降为折扣值）且不出空间外；meta 无键
    的旧 run 回落批内 gt_space（现行为：同一条产出不计分、回空间外）。"""
    _seed_dataset_and_library(client)
    _write_scene_run(client, run_id="run-scenes-universe",
                     rows=_universe_rows(),
                     tag_universe=["t1", "t2", "t3", "t7", "t9"])
    body = client.get(f"{_BASE}/runs/run-scenes-universe/scenes").json()
    row = body["rows"][0]
    assert (row["n_produced"], row["n_relevant"]) == (2, 1)
    assert row["p_at_k"] == pytest.approx(0.5)  # t3 不相关占坑、t1@rank2 命中
    assert row["r_at_k"] == pytest.approx(1.0) and row["hit_at_k"] is True
    assert row["ndcg_at_k"] == pytest.approx(1 / 1.58496, abs=1e-3)  # rank2 折扣
    detail = client.get(
        f"{_BASE}/runs/run-scenes-universe/movies/tt0000001"
        "/scenes/scene_001").json()
    assert [t["tag_id"] for t in detail["top"]] == ["t3", "t1"]
    assert detail["out_of_space"] == []  # t3 在 meta.tag_universe → 不列空间外
    # 旧 run（meta 无 tag_universe）→ 回落批内 gt_space ∩ 库：t3 不计分、
    # 回空间外（现行为，老 run 兼容口径）
    _write_scene_run(client, run_id="run-scenes-legacy", rows=_universe_rows())
    legacy = client.get(
        f"{_BASE}/runs/run-scenes-legacy/scenes").json()["rows"][0]
    assert (legacy["n_produced"], legacy["n_relevant"]) == (2, 1)
    assert legacy["p_at_k"] == pytest.approx(0.5)  # ranked=(t1,) → hits 1/2
    assert legacy["ndcg_at_k"] == pytest.approx(1.0)  # t1 rank1 满增益
    ldetail = client.get(
        f"{_BASE}/runs/run-scenes-legacy/movies/tt0000001"
        "/scenes/scene_001").json()
    assert [t["tag_id"] for t in ldetail["top"]] == ["t1"]
    assert [t["tag_id"] for t in ldetail["out_of_space"]] == ["t3"]


# -------------------------------------- 角色读侧两端点（character-closed-eval Task 5）

# 手写 character run 目录的默认 id（本节用例共用）
_CHARACTER_RUN = "run-characters"


def _character_prod(tag_id, sf, character_id, *, tag_name=None):
    """手造一条角色挂载 produced 条目（八键形制，证据一条）。"""
    return {"tag_id": tag_id, "tag_name": tag_name or tag_id, "sf": sf,
            "confidence": 0.9, "evidence_count": 1,
            "target_type": "character", "target_id": character_id,
            "evidence": [{"scene_id": "scene_001", "start_ms": 0,
                          "end_ms": 60000, "description": f"{tag_id} 证据"}]}


def _character_cand(tag_id, character_id, outcome, *, sf=None,
                    applicability=None):
    """手造一条 trace 候选行（复合键 (tag_id, "character", character_id)
    挂载）。"""
    return {"tag_id": tag_id, "tag_name": tag_id,
            "dir_id": "dir_character_eval", "dir_path": None, "recall": 0.9,
            "batch": 1, "target_type": "character", "target_id": character_id,
            "outcome": outcome, "applicability": applicability, "sf": sf}


def _character_rows():
    """默认行数据（手算基准钉死：θ=0.8、k=2；库 character 粒度 =
    {t1,t2,t7,t9}——t5 挂 content 粒度目录，专门钉「相关集只收 character
    粒度标签」过滤）：

    - A（tt0000001，ok）三角色（character_name 取自 content.json：
      character_001→「主角」、character_002/003 不在 content → None）：
      character_001 relevance={t1,t2,t7}（≥0.8 全 3 个；t5∈gt 但非
      character 粒度被过滤、t9∈库但不在本角色 gt），挂载 4 条（空间外 zz
      + 库内非本角色 gt 的 t9@0.95 占坑），eligible 排序后 ranked=(t9,t2)
      → P@2=0.5、R@2=1/3、nDCG@2=0.8·log₃2/(1+0.9·log₃2)≈0.322、Hit=True；
      misses：t1 本角色排名 2≥k → kept_below_k、t7 本角色无候选（他角色
      kept 不掩护——复合键归因）→ unrecalled；
      character_002 relevance={t9,t7,t2}、ranked=(t9,t7) → P@2=1.0、
      R@2=2/3、nDCG@2=1.0；misses：t2 本角色候选 m_cap → outcome 透传
      （t2 未在本角色产出，他角色 kept 不掩蔽）；
      character_003 gt 全在库外（zz9）→ 无效角色：四指标 None、
      n_relevant 0。
    - B（tt0000002，ok）：character_001 ranked=(t1,) → P@2=0.5、R@2=1/3、
      nDCG@2≈0.627；misses：t7 候选 gate → gate、t2 无候选 → unrecalled。
    - C（tt0000003，failed）：error=boom → 角色行 ok=False、指标 None、
      n_relevant 照数 1。
    行序（失败置顶 → p 升序 → null 垫底 → tt/character_id）：C/c1、A/c1、
    B/c1、A/c2、A/c3。
    """
    a = {
        "tt": "tt0000001", "title": "片名 tt0000001", "ok": True,
        "error": None, "elapsed_ms": 1200,
        "gt": {"character_001": {"t1": 1.0, "t2": 0.8, "t7": 0.9, "t5": 0.9},
               "character_002": {"t9": 1.0, "t7": 0.85, "t2": 0.84},
               "character_003": {"zz9": 1.0}},
        "produced": [
            _character_prod("zz", 0.99, "character_001", tag_name="噪声"),
            _character_prod("t9", 0.95, "character_001", tag_name="爱情"),
            _character_prod("t2", 0.90, "character_001", tag_name="动作"),
            _character_prod("t1", 0.80, "character_001", tag_name="悬疑"),
            _character_prod("t9", 0.88, "character_002", tag_name="爱情"),
            _character_prod("t7", 0.86, "character_002", tag_name="喜剧"),
        ],
        "trace": {
            "max_tags": 10,
            "candidates": [
                _character_cand("t1", "character_001", "kept", sf=0.80,
                                applicability=5),
                _character_cand("t2", "character_001", "kept", sf=0.90,
                                applicability=5),
                _character_cand("t9", "character_001", "kept", sf=0.95,
                                applicability=4),
                _character_cand("t9", "character_002", "kept", sf=0.88,
                                applicability=4),
                _character_cand("t7", "character_002", "kept", sf=0.86,
                                applicability=3),
                _character_cand("t2", "character_002", "m_cap",
                                applicability=2),
            ],
            "batches": [{"dir_id": "dir_character_eval", "batch": 1, "n": 6,
                         "parse_retried": False}],
            "fabricated": [],
        },
    }
    b = {
        "tt": "tt0000002", "title": "片名 tt0000002", "ok": True,
        "error": None, "elapsed_ms": 900,
        "gt": {"character_001": {"t1": 0.9, "t7": 0.85, "t2": 0.82}},
        "produced": [_character_prod("t1", 0.88, "character_001",
                                     tag_name="悬疑")],
        "trace": {
            "max_tags": 10,
            "candidates": [
                _character_cand("t7", "character_001", "gate",
                                applicability=3),
                _character_cand("t9", "character_001", "unmentioned"),
                _character_cand("t1", "character_001", "kept", sf=0.88,
                                applicability=5),
            ],
            "batches": [{"dir_id": "dir_character_eval", "batch": 1, "n": 3,
                         "parse_retried": False}],
            "fabricated": [],
        },
    }
    c = {
        "tt": "tt0000003", "title": "片名 tt0000003", "ok": False,
        "error": "boom", "elapsed_ms": 300,
        "gt": {"character_001": {"t1": 1.0}},
        "produced": [],
    }
    return [a, b, c]


def _append_character_002(client):
    """tt0000001 的 content.json 补 character_002（明细元信息用例——name/
    description 上屏；与场景节 _append_scene_002 同位手法）。"""
    path = (Path(client.app.state.settings.dataset_root) / "data"
            / "tt0000001" / "content.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["content"]["characters"] = [
        {"character_id": "character_001", "name": "主角"},
        {"character_id": "character_002", "name": "配角",
         "description": "二号人物。"}]
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _write_character_run(client, *, run_id=_CHARACTER_RUN, rows=None,
                         write_raw=True, root=True, tag_universe=None):
    """手写一个终态 character run 目录（磁盘夹具模式，_write_scene_run
    同款）：meta 带 evaluation_scope/library/dataset.root（角色明细端点
    现读 content.json）；raw_results 行 gt 为嵌套角色表。库 = 混合粒度
    评测库（dir_character_eval character 粒度 t1/t2/t7/t9 + dir_eval
    content 粒度 t5），md5 照实计算（_run_library 缓存键）；root=False 时
    meta 不带 dataset.root（老 run 形态——角色元信息/角色名 None）。
    tag_universe 缺省不写（旧 run 形态——读侧回落批内 gt_space）；传入即
    meta 起跑留痕键（修复波 I-2 用例钉「计分资格域 = meta.tag_universe」）。"""
    out = Path(client.app.state.settings.eval_output_root)
    d = out / run_id
    d.mkdir(parents=True)
    if write_raw:
        (d / "raw_results.json").write_text(
            json.dumps(rows if rows is not None else _character_rows(),
                       ensure_ascii=False), encoding="utf-8")
    ds_root = Path(client.app.state.settings.dataset_root)
    xlsx = ds_root / "character-library.xlsx"
    character_tags = [
        {"tag_id": tag_id, "dir_id": "dir_character_eval", "tag_name": name,
         "tag_type": "val_fixed", "description": "角色评测夹具标签",
         "status": "active"}
        for tag_id, name in (("t1", "悬疑"), ("t2", "动作"),
                             ("t7", "喜剧"), ("t9", "爱情"))]
    xlsx.write_bytes(_eval_xlsx_bytes(
        dirs=[*_EVAL_DIRS, *_CHARACTER_EVAL_DIRS],
        tags=[*character_tags,
              {"tag_id": "t5", "dir_id": "dir_eval", "tag_name": "内容粒度",
               "tag_type": "val_fixed", "description": "内容级夹具标签",
               "status": "active"}]))
    xlsx_md5 = hashlib.md5(xlsx.read_bytes()).hexdigest()
    meta = {"run_id": run_id, "status": "succeeded", "done": 3, "total": 3,
            "failed": 1, "started_at": "2026-12-20T10:00:00+00:00",
            "evaluation_scope": "character",
            "dataset": {"id": "character-seed"},
            "library": {"xlsx_path": str(xlsx), "xlsx_md5": xlsx_md5}}
    if root:
        meta["dataset"]["root"] = str(ds_root)
    if tag_universe is not None:
        meta["tag_universe"] = tag_universe
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False),
                                 encoding="utf-8")
    return d


def test_run_characters_endpoint(client):
    """GET /runs/{id}/characters（spec §5.2）：包层恰三键、行序失败置顶 →
    p 升序 → tt/character_id；逐角色四指标手算对齐 + 12 键契约（11 键 +
    character_name 通道）；character_name 双向——content.json 有名上屏、
    角色不在 content / 片无 content.json → None（None≠0）；无效角色与失败
    片角色行指标 None（None≠0）；θ 档可拆（1.0 档相关集只剩 t1）。"""
    _seed_dataset_and_library(client)
    _write_character_run(client)
    r = client.get(f"{_BASE}/runs/{_CHARACTER_RUN}/characters")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"theta", "k", "rows"}
    assert (body["theta"], body["k"]) == (0.8, 2)
    assert [(row["tt"], row["character_id"]) for row in body["rows"]] == [
        ("tt0000003", "character_001"),  # 失败置顶
        ("tt0000001", "character_001"), ("tt0000002", "character_001"),
        ("tt0000001", "character_002"), ("tt0000001", "character_003")]
    c1, a1, b1, a2, a3 = body["rows"]
    # 行全键契约（spec §5.2 十二键，不多不少——character_name 在
    # character_id 之后、ok 之前）
    assert list(a1) == ["tt", "title", "character_id", "character_name",
                        "ok", "n_produced", "n_relevant", "p_at_k", "r_at_k",
                        "ndcg_at_k", "hit_at_k", "elapsed_ms"]
    assert (a1["ok"], a1["n_produced"], a1["n_relevant"]) == (True, 4, 3)
    assert a1["p_at_k"] == pytest.approx(0.5)
    assert a1["r_at_k"] == pytest.approx(1 / 3)
    assert a1["ndcg_at_k"] == pytest.approx(0.3219, abs=1e-3)
    assert a1["hit_at_k"] is True and a1["elapsed_ms"] == 1200
    assert a1["character_name"] == "主角"
    assert b1["p_at_k"] == pytest.approx(0.5)
    assert b1["r_at_k"] == pytest.approx(1 / 3)
    assert b1["ndcg_at_k"] == pytest.approx(0.6266, abs=1e-3)
    assert (b1["n_produced"], b1["n_relevant"], b1["hit_at_k"]) == (1, 3, True)
    assert b1["character_name"] == "主角"
    assert (a2["p_at_k"], a2["r_at_k"], a2["ndcg_at_k"]) == (
        pytest.approx(1.0), pytest.approx(2 / 3), pytest.approx(1.0))
    assert a2["hit_at_k"] is True and a2["n_relevant"] == 3
    # 角色不在 content.json → 角色名 None（名称缺失不影响指标列）
    assert a2["character_name"] is None
    # 无效角色（gt 全在库外）：四指标 None、n_relevant 0（None≠0）
    assert (a3["p_at_k"], a3["r_at_k"], a3["ndcg_at_k"],
            a3["hit_at_k"]) == (None, None, None, None)
    assert (a3["n_relevant"], a3["n_produced"], a3["ok"]) == (0, 0, True)
    assert a3["character_name"] is None
    # 失败片角色行：ok=False、指标 None、n_relevant 照数；tt0000003 无
    # content.json → 角色名 None
    assert c1["ok"] is False
    assert (c1["p_at_k"], c1["r_at_k"], c1["ndcg_at_k"],
            c1["hit_at_k"]) == (None, None, None, None)
    assert (c1["n_relevant"], c1["n_produced"]) == (1, 0)
    assert c1["character_name"] is None
    # θ 档可拆（1.0：relevance 只剩 t1 → 产出 t9/t2 全脱靶，零产出≠缺数据）
    body10 = client.get(
        f"{_BASE}/runs/{_CHARACTER_RUN}/characters?theta=1.0").json()
    assert body10["theta"] == 1.0
    row = next(row for row in body10["rows"]
               if (row["tt"], row["character_id"]) ==
               ("tt0000001", "character_001"))
    assert (row["n_relevant"], row["p_at_k"], row["r_at_k"]) == (1, 0.0, 0.0)
    assert row["hit_at_k"] is False


def test_run_characters_theta_validation(client):
    """θ 档位校验（scenes 端点同款语义校验集中编排层）：挂载档位外 → 400
    带合法值清单（文案改「挂载档位」——scene/character 两端点共用口径）。"""
    _seed_dataset_and_library(client)
    _write_character_run(client)
    r = client.get(f"{_BASE}/runs/{_CHARACTER_RUN}/characters?theta=0.3")
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "0.5" in detail and "挂载档位" in detail


def test_run_character_detail_endpoint(client):
    """GET /runs/{id}/movies/{tt}/characters/{character_id}（spec §5.3）：
    包层全键 + 角色元信息三键（meta.dataset.root 现读 content.json——name/
    description 双向：有名上屏、不在 content/片缺 content → None）+ top
    （eligible 排序 / gt 原分 / θ 门命中 / 证据）+ misses（复合键 lost_at：
    kept_below_k vs unrecalled）+ out_of_space + 角色过滤 trace（dir_path
    回填、m_cap 计数）；失败片三表全空 trace=None；未知 tt/character →
    404。"""
    _seed_dataset_and_library(client)
    _append_character_002(client)
    _write_character_run(client)
    r = client.get(
        f"{_BASE}/runs/{_CHARACTER_RUN}/movies/tt0000001"
        "/characters/character_001")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"tt", "title", "ok", "error", "elapsed_ms", "theta",
                         "k", "character", "top", "misses", "out_of_space",
                         "trace"}
    assert (body["theta"], body["k"], body["ok"]) == (0.8, 2, True)
    # 元信息：模板角色无 description → None（None≠0「暂无」）
    assert body["character"] == {"character_id": "character_001",
                                 "name": "主角", "description": None}
    # top：eligible（库∩gt 空间）(-sf, tag) 防御排序后 top-2——t9@0.95
    # （库内、gt 空间内但本角色 gt 无此标签 → gt_score None 不命中）压过
    # t2@0.90（0.8 边界 ≥θ 命中）；证据四字段原样透出
    assert body["top"] == [
        {"rank": 1, "tag_id": "t9", "tag_name": "爱情", "sf": 0.95,
         "gt_score": None, "hit": False,
         "evidence": [{"scene_id": "scene_001", "start_ms": 0,
                       "end_ms": 60000, "description": "t9 证据",
                       "url": None}]},
        {"rank": 2, "tag_id": "t2", "tag_name": "动作", "sf": 0.9,
         "gt_score": 0.8, "hit": True,
         "evidence": [{"scene_id": "scene_001", "start_ms": 0,
                       "end_ms": 60000, "description": "t2 证据",
                       "url": None}]}]
    # misses：≥θ 相关 − top2 = {t1, t7}，按 gt 分降序；复合键归因——
    # t1 本角色排名 2≥k → kept_below_k；t7 本角色无候选（仅他角色 kept，
    # 影片级聚合会误判 None）→ unrecalled
    assert body["misses"] == [
        {"tag_id": "t1", "tag_name": "悬疑", "gt_score": 1.0,
         "lost_at": "kept_below_k"},
        {"tag_id": "t7", "tag_name": "喜剧", "gt_score": 0.9,
         "lost_at": "unrecalled"}]
    assert body["out_of_space"] == [
        {"tag_id": "zz", "tag_name": "噪声", "sf": 0.99}]
    # trace：角色过滤候选（服务端序=召回序）+ 过滤子集漏斗十键 + dir_path
    # 回填（run 自带库）
    assert [c["tag_id"] for c in body["trace"]["candidates"]] == [
        "t1", "t2", "t9"]
    assert body["trace"]["candidates"][0]["dir_path"] == "角色标签"
    assert body["trace"]["counts"] == {
        "n_recall": 3, "n_mentioned": 3, "n_kept": 3, "n_gate": 0,
        "n_unmountable": 0, "n_m_cap": 0, "n_fabricated": 0, "n_batches": 1,
        "parse_retries": 0, "max_tags": 10}
    # character_002：元信息 name/description 全上屏（补夹具）；top 全命中；
    # misses：t2 未在本角色产出、候选 m_cap → outcome 透传（他角色 kept
    # 不掩蔽——t2 在 character_001 kept 不掩护本角色 m_cap）
    d2 = client.get(
        f"{_BASE}/runs/{_CHARACTER_RUN}/movies/tt0000001"
        "/characters/character_002").json()
    assert d2["character"] == {"character_id": "character_002",
                               "name": "配角", "description": "二号人物。"}
    assert [(t["tag_id"], t["rank"], t["gt_score"], t["hit"])
            for t in d2["top"]] == [("t9", 1, 1.0, True),
                                    ("t7", 2, 0.85, True)]
    assert d2["misses"] == [
        {"tag_id": "t2", "tag_name": "动作", "gt_score": 0.84,
         "lost_at": "m_cap"}]
    assert [c["tag_id"] for c in d2["trace"]["candidates"]] == [
        "t9", "t7", "t2"]
    assert d2["trace"]["counts"]["n_m_cap"] == 1
    # character_003（无效角色）：content 无此角色 → character=None；三表
    # 全空、trace 空候选
    d3 = client.get(
        f"{_BASE}/runs/{_CHARACTER_RUN}/movies/tt0000001"
        "/characters/character_003").json()
    assert d3["character"] is None
    assert (d3["top"], d3["misses"], d3["out_of_space"]) == ([], [], [])
    assert d3["trace"]["candidates"] == []
    # B：gate / unrecalled 归因 + unmentioned 候选透传（sf None）
    d4 = client.get(
        f"{_BASE}/runs/{_CHARACTER_RUN}/movies/tt0000002"
        "/characters/character_001").json()
    assert [(m["tag_id"], m["lost_at"]) for m in d4["misses"]] == [
        ("t7", "gate"), ("t2", "unrecalled")]
    assert [(c["tag_id"], c["outcome"], c["sf"])
            for c in d4["trace"]["candidates"]] == [
        ("t7", "gate", None), ("t9", "unmentioned", None),
        ("t1", "kept", 0.88)]
    assert d4["trace"]["counts"]["n_mentioned"] == 2
    # 失败片：三表全空、error 原样、trace=None、character=None（tt0000003
    # 无 content.json——元信息读取失败不弄挂端点）
    d5 = client.get(
        f"{_BASE}/runs/{_CHARACTER_RUN}/movies/tt0000003"
        "/characters/character_001").json()
    assert d5["ok"] is False and d5["error"] == "boom"
    assert (d5["top"], d5["misses"], d5["out_of_space"]) == ([], [], [])
    assert d5["trace"] is None and d5["character"] is None
    # 未知 tt / 未知 character_id / 他片角色（跨片不串）→ 404
    r6 = client.get(
        f"{_BASE}/runs/{_CHARACTER_RUN}/movies/tt9999999"
        "/characters/character_001")
    assert r6.status_code == 404
    r7 = client.get(
        f"{_BASE}/runs/{_CHARACTER_RUN}/movies/tt0000001"
        "/characters/character_999")
    assert r7.status_code == 404
    r8 = client.get(
        f"{_BASE}/runs/{_CHARACTER_RUN}/movies/tt0000002"
        "/characters/character_002")
    assert r8.status_code == 404


def test_run_character_guards(client):
    """错误映射：未知 run 两端点 404「评测 run 不存在」；content run（老
    run 无 evaluation_scope 键同拒）与 scene run（三形制互斥——meta 是
    scene 不是 character）都 400「该 run 不是角色级评测」（文案钉死）；
    raw_results 缺失 404「无单片明细」；dataset.root 缺失（老 run 形态）
    两端点照常 200、角色名/角色元信息 None（他片角色 404 已在明细用例
    r8 钉过）。"""
    _seed_dataset_and_library(client)
    _write_movies_run(client)  # content run（meta 无 evaluation_scope 键）
    _write_scene_run(client)
    _write_character_run(client)
    assert client.get(
        f"{_BASE}/runs/run-nope/characters").status_code == 404
    r = client.get(
        f"{_BASE}/runs/run-nope/movies/tt0000001/characters/character_001")
    assert r.status_code == 404 and "评测 run 不存在" in r.json()["detail"]
    for path in (f"{_BASE}/runs/{_MOVIES_RUN}/characters",
                 f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt0000001"
                 "/characters/character_001",
                 f"{_BASE}/runs/{_SCENE_RUN}/characters",
                 f"{_BASE}/runs/{_SCENE_RUN}/movies/tt0000001"
                 "/characters/character_001"):
        resp = client.get(path)
        assert resp.status_code == 400
        assert resp.json()["detail"] == "该 run 不是角色级评测"
    # 他片角色（跨片不串）已在明细用例 r8 钉过——此处补 raw 缺失容错
    _write_character_run(client, run_id="run-characters-noraw",
                         write_raw=False)
    r3 = client.get(f"{_BASE}/runs/run-characters-noraw/characters")
    assert r3.status_code == 404 and "无单片明细" in r3.json()["detail"]
    _write_character_run(client, run_id="run-characters-noroot", root=False)
    resp = client.get(f"{_BASE}/runs/run-characters-noroot/characters")
    assert resp.status_code == 200
    assert all(row["character_name"] is None
               for row in resp.json()["rows"])
    resp = client.get(
        f"{_BASE}/runs/run-characters-noroot/movies/tt0000001"
        "/characters/character_001")
    assert resp.status_code == 200 and resp.json()["character"] is None


def _character_universe_rows():
    """I-2 子集 run 夹具（角色款）：单 ok 片单角色，批内 gt 只有 t1；产出
    t3@0.95（只在 meta.tag_universe——模拟 preset30/custom 子集 run 里
    「批外片贡献的 universe 标签」）+ t1@0.85（库 character 粒度、批内 gt
    都在）。"""
    return [{
        "tt": "tt0000001", "title": "片名 tt0000001", "ok": True,
        "error": None, "elapsed_ms": 1000,
        "gt": {"character_001": {"t1": 1.0}},
        "produced": [_character_prod("t3", 0.95, "character_001",
                                     tag_name="批外宇宙"),
                     _character_prod("t1", 0.85, "character_001",
                                     tag_name="悬疑")],
    }]


def test_character_readside_universe_from_meta(client):
    """读侧计分资格域 = meta.tag_universe（修复波 I-2 角色接线）：子集 run
    的标签只在 meta.tag_universe、不在批内 gt 键并集——产出照常进计分
    （t3 占 Top 2 一坑把 t1 压到 rank 2，nDCG 降为折扣值）且不出空间外；
    meta 无键的旧 run 回落批内 gt_space（现行为：同一条产出不计分、回
    空间外）。"""
    _seed_dataset_and_library(client)
    _write_character_run(client, run_id="run-characters-universe",
                         rows=_character_universe_rows(),
                         tag_universe=["t1", "t2", "t3", "t7", "t9"])
    body = client.get(
        f"{_BASE}/runs/run-characters-universe/characters").json()
    row = body["rows"][0]
    assert (row["n_produced"], row["n_relevant"]) == (2, 1)
    assert row["p_at_k"] == pytest.approx(0.5)  # t3 不相关占坑、t1@rank2 命中
    assert row["r_at_k"] == pytest.approx(1.0) and row["hit_at_k"] is True
    assert row["ndcg_at_k"] == pytest.approx(1 / 1.58496, abs=1e-3)  # rank2 折扣
    detail = client.get(
        f"{_BASE}/runs/run-characters-universe/movies/tt0000001"
        "/characters/character_001").json()
    assert [t["tag_id"] for t in detail["top"]] == ["t3", "t1"]
    assert detail["out_of_space"] == []  # t3 在 meta.tag_universe → 不列空间外
    # 旧 run（meta 无 tag_universe）→ 回落批内 gt_space ∩ 库：t3 不计分、
    # 回空间外（现行为，老 run 兼容口径）
    _write_character_run(client, run_id="run-characters-legacy",
                         rows=_character_universe_rows())
    legacy = client.get(
        f"{_BASE}/runs/run-characters-legacy/characters").json()["rows"][0]
    assert (legacy["n_produced"], legacy["n_relevant"]) == (2, 1)
    assert legacy["p_at_k"] == pytest.approx(0.5)  # ranked=(t1,) → hits 1/2
    assert legacy["ndcg_at_k"] == pytest.approx(1.0)  # t1 rank1 满增益
    ldetail = client.get(
        f"{_BASE}/runs/run-characters-legacy/movies/tt0000001"
        "/characters/character_001").json()
    assert [t["tag_id"] for t in ldetail["top"]] == ["t1"]
    assert [t["tag_id"] for t in ldetail["out_of_space"]] == ["t3"]


# ---------------------------------------------------------------- θ 可调（增补 2026-11-22）


def _theta_split_rows():
    """拆 θ 夹具（run thetas 含 0.8 档；标签用 seeded 库的 t1/t2/t7）：
    t1=0.3 ∈[0.2,0.4) 只影响 P 门、t2=0.7 ∈[0.4,0.8) 影响 R 门 0.4 vs
    0.8 的相关集、t7=0.9 ≥0.8 未产出（两门皆漏检）。"""
    return [
        _movies_row("tt-split", {"t1": 0.3, "t2": 0.7, "t7": 0.9},
                    [_movies_prod("t1", 0.90, tag_name="悬疑"),
                     _movies_prod("t2", 0.80, tag_name="动作")]),
    ]


_THETA_GRID = [0.2, 0.4, 0.6, 0.8]


def test_movies_theta_query_validation(client):
    """门参校验（对固定常量三档）：θ 非三档 → 400 带合法值清单（两端点）；
    合法拆门 → p 用 θ1、r/n_relevant 用 θ2；缺省 → 常量 0.2/0.8。
    thetas 选项源回常量三档（meta 档不再参与）。"""
    _seed_dataset_and_library(client)
    _write_movies_run(client, rows=_theta_split_rows(), thetas=_THETA_GRID)

    bad_p = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies",
                       params={"theta1": 0.3})
    assert bad_p.status_code == 400
    detail = bad_p.json()["detail"]
    assert "theta1" in detail and "0.2" in detail and "0.8" in detail
    bad_r = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt-split",
                       params={"theta2": 0.3})
    assert bad_r.status_code == 400
    assert "theta2" in bad_r.json()["detail"]

    ok = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies",
                    params={"theta1": 0.2, "theta2": 0.8})
    assert ok.status_code == 200
    body = ok.json()
    assert (body["theta1"], body["theta2"]) == (0.2, 0.8)
    assert body["thetas"] == [0.2, 0.5, 0.8]  # 选项源=常量三档
    row = body["rows"][0]
    assert row["p_at_k"] == pytest.approx(0.2)  # θ1=0.2：t1 入相关 → 2/10
    assert row["r_at_k"] == pytest.approx(0.0)  # θ2=0.8：分母只 t7，未产出
    assert row["n_relevant"] == 1  # 只数 ≥0.8

    default = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies").json()
    assert (default["theta1"], default["theta2"]) == (0.2, 0.8)
    drow = default["rows"][0]
    assert drow["p_at_k"] == pytest.approx(0.2)  # θ1=0.2：t1(0.3) 入相关 → 2/10
    assert drow["r_at_k"] == pytest.approx(0.0)  # θ2=0.8：分母只 t7，未产出
    assert drow["n_relevant"] == 1


def test_metric_params_validation_400(client):
    """门参四参校验（对固定常量）：θ 非三档 / θ1≥θ2 / k 非档 / n 非档 →
    400 带参数名与合法值清单（两端点同规）；合法组合照常出数。"""
    _seed_dataset_and_library(client)
    _write_movies_run(client)
    base = f"{_BASE}/runs/{_MOVIES_RUN}/movies"
    cases = [
        ({"theta1": 0.4}, "theta1"),               # 非三档（0.4 已退役）
        ({"theta2": 0.3}, "theta2"),
        ({"theta1": 0.8, "theta2": 0.2}, "theta1"),  # θ1 ≥ θ2 → 拒
        ({"theta1": 0.5, "theta2": 0.5}, "theta1"),  # 相等也拒
        ({"k": 7}, "k"),
        ({"n": 5}, "n"),
    ]
    for params, name in cases:
        bad = client.get(base, params=params)
        assert bad.status_code == 400, params
        assert name in bad.json()["detail"], params
    bad_detail = client.get(f"{base}/tt0000001", params={"k": 7})
    assert bad_detail.status_code == 400 and "k" in bad_detail.json()["detail"]

    # 合法组合：k=15 / θ1=0.5 / θ2=0.8 / n=2（A 片行五键 + p@15 手算）
    ok = client.get(base, params={"k": 15, "theta1": 0.5, "theta2": 0.8,
                                  "n": 2})
    assert ok.status_code == 200
    body = ok.json()
    assert (body["theta1"], body["theta2"], body["k"], body["n"]) == (
        0.5, 0.8, 15, 2)
    row = body["rows"][1]  # 失败置顶后 A 片在第二行
    assert {"p_at_k", "r_at_k", "p_n_at_k", "r_n_at_k",
            "ndcg_at_k"} <= set(row)
    assert row["p_at_k"] == pytest.approx(2 / 15)  # 2 命中 / k=15


def test_start_run_ignores_thetas_ks(client):
    """起跑自定义 θ/K 退役：payload 带 thetas/ks 被忽略（不 422），meta
    落固定三档——用户 spec「启动阈值：档位只设置三档」。"""
    _seed_dataset_and_library(client)
    r = _start_run(client, thetas=[0.2, 0.4], ks=[5])
    assert r.status_code == 200
    run_id = r.json()["run_id"]
    _await_terminal(client, run_id)
    out = Path(client.app.state.settings.eval_output_root)
    meta = json.loads((out / run_id / "meta.json").read_text(encoding="utf-8"))
    assert meta["thetas"] == [0.2, 0.5, 0.8]
    assert meta["ks"] == [10, 15, 20]


def test_movie_detail_theta_query(client):
    """明细带门参：hit_theta1 跟 θ1（0.2 → t1/t2 双 True）、miss_theta2
    跟 θ2；θ2 收紧/放宽改变 r 与 n_relevant（0.8 → r=0、n=1；0.4 →
    t2 入相关 r=0.5、n=2）；misses 恒只 t7（t2 ∈top-K）。"""
    _seed_dataset_and_library(client)
    _write_movies_run(client, rows=_theta_split_rows(), thetas=_THETA_GRID)

    r = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt-split",
                   params={"theta1": 0.2, "theta2": 0.8})
    assert r.status_code == 200
    body = r.json()
    assert (body["theta1"], body["theta2"]) == (0.2, 0.8)
    assert [(p["hit_theta1"], p["hit_n"]) for p in body["produced"]] == [
        (True, True), (True, True)]  # gt 0.3/0.7 ≥0.2；窗=全 gt
    assert [(m["tag_id"], m["miss_theta2"], m["miss_n"])
            for m in body["misses"]] == [("t7", True, True)]

    mid = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt-split",
                     params={"theta2": 0.5}).json()
    assert (mid["theta1"], mid["theta2"]) == (0.2, 0.5)
    assert [m["tag_id"] for m in mid["misses"]] == ["t7"]  # t2 ∈top-K 不算漏
    # 摘要侧 r/n_relevant 随 θ2 变（θ2=0.5：t2/t7 相关 → r=1/2、n=2）
    summary_mid = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies",
                             params={"theta2": 0.5}).json()
    assert summary_mid["rows"][0]["r_at_k"] == pytest.approx(0.5)  # t2 / 2 相关
    assert summary_mid["rows"][0]["n_relevant"] == 2


# ---------------------------------------------------------------- llm-raw 与 trace 键（管线追踪 Task 4）
# （rebase 解冲突记录：test_movies_theta_non_admin_401 未随本分支保留——
# main 3c18b76 测试精简已将其判为冗余删除；本节 llm-raw 门禁用例
# test_llm_raw_admin_gate 覆盖新端点的同款门槛。）

# 手造 trace（ProduceTrace.snapshot 形状，管线追踪 Task 2）：候选 4（t1
# kept / t2 gate / t7 unmountable / t9 unmentioned）+ 批次 2（d2 重试 1
# 次）+ 编造 1（zz）+ 全局上限 M=10 → 漏斗十键手算基准 _FUNNEL 钉死
_TRACE = {
    "max_tags": 10,
    "stage_usage": {  # v19 四阶段 token 用量（MovieTraceOut 透出口）
        "recall": {"calls": 3, "prompt_tokens": 300,
                   "completion_tokens": 150},
        "relevance": {"calls": 2, "prompt_tokens": 200,
                       "completion_tokens": 100},
        "evidence": {"calls": 4, "prompt_tokens": 400,
                     "completion_tokens": 200},
        "confidence": {"calls": 1, "prompt_tokens": 100,
                       "completion_tokens": 50},
    },
    "stage_timing": {  # v20 阶段耗时（StageTimingOut 透出口）
        "recall": {"calls": 3, "total_ms": 3000, "min_ms": 800,
                   "max_ms": 1200},
        "relevance": {"calls": 2, "total_ms": 2000, "min_ms": 900,
                      "max_ms": 1100},
        "evidence": {"calls": 4, "total_ms": 4000, "min_ms": 900,
                     "max_ms": 1200},
        "confidence": {"calls": 1, "total_ms": 500, "min_ms": 500,
                       "max_ms": 500},
    },
    "candidates": [
        {"tag_id": "t1", "tag_name": "悬疑", "dir_id": "d1", "recall": 0.8,
         "batch": 1, "outcome": "kept", "applicability": 2, "sf": 0.9},
        {"tag_id": "t2", "tag_name": "动作", "dir_id": "d1", "recall": 0.7,
         "batch": 1, "outcome": "gate", "applicability": 1, "sf": None},
        {"tag_id": "t7", "tag_name": "喜剧", "dir_id": "d2", "recall": 0.6,
         "batch": 2, "outcome": "unmountable", "applicability": 0,
         "sf": None},
        {"tag_id": "t9", "tag_name": "爱情", "dir_id": "d2", "recall": 0.5,
         "batch": 2, "outcome": "unmentioned", "applicability": None,
         "sf": None},
    ],
    "batches": [
        {"dir_id": "d1", "batch": 1, "n": 2, "parse_retried": False},
        {"dir_id": "d2", "batch": 2, "n": 2, "parse_retried": True},
    ],
    "fabricated": ["zz"],
}

# 上 trace 的漏斗十键手算值（funnel_counts 派生基准；t7 的 applicability=0
# 是合法值非 None → 计入 n_mentioned）
_FUNNEL = {
    "n_recall": 4, "n_mentioned": 3, "n_kept": 1, "n_gate": 1,
    "n_unmountable": 1, "n_m_cap": 0, "n_fabricated": 1, "n_batches": 2,
    "parse_retries": 1, "max_tags": 10,
}


def _trace_rows():
    """默认行数据 + A 片（tt0000001）挂 trace：t7（gt 0.85 ≥θ 未产出）
    是漏检 → lost_at 交叉到 unmountable；B 失败片无 trace。"""
    rows = _movies_rows()
    rows[0]["trace"] = _TRACE
    return rows


def _write_llm_raw(d: Path, tt: str = "tt0000001") -> None:
    """写一份 llm_raw/{tt}.json（raw_rows 形：批次行含 content=成功份全文）。"""
    raw = d / "llm_raw"
    raw.mkdir(exist_ok=True)
    (raw / f"{tt}.json").write_text(
        json.dumps([{"dir_id": "d1", "batch": 1, "n": 2,
                     "parse_retried": False,
                     "content": "…最终成功份原始输出…"}], ensure_ascii=False),
        encoding="utf-8")


def test_movies_endpoints_carry_trace_fields(client):
    """trace 键透出三处：摘要行 funnel（带 trace → 十键 dict；失败片无
    trace → null）、明细 trace 包层（counts/candidates/batches/fabricated/
    max_tags 原样透出）+ misses lost_at 交叉（unmountable）；老 run（raw
    行无 trace 键）→ 三处全 null（None≠0「暂无」，键恒在）。"""
    _seed_dataset_and_library(client)
    _write_movies_run(client, rows=_trace_rows())
    r = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies")
    assert r.status_code == 200
    body = r.json()
    assert body["rows"][0]["tt"] == "tt0000002"  # 失败片置顶
    assert body["rows"][0]["funnel"] is None  # 失败片无 trace → null
    assert body["rows"][1]["funnel"] == _FUNNEL  # 十键手算值逐键相等
    detail = client.get(
        f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt0000001").json()
    assert detail["trace"] == {
        "counts": _FUNNEL,
        "candidates": [{"dir_path": None, "target_type": "content",
                        "target_id": None, **c}
                        for c in _TRACE["candidates"]],
        "batches": _TRACE["batches"],
        "fabricated": ["zz"],
        "max_tags": 10,
        "stage_usage": _TRACE["stage_usage"],
        "stage_timing": _TRACE["stage_timing"],
    }
    assert detail["misses"] == [{"tag_id": "t7", "tag_name": "喜剧",
                                 "gt_score": 0.85, "miss_theta2": True,
                                 "miss_n": True, "lost_at": "unmountable"}]
    # 老 run（raw 行无 trace 键）：funnel / trace / lost_at 全 null（键恒在）
    _write_movies_run(client, run_id="run-no-trace")
    old = client.get(f"{_BASE}/runs/run-no-trace/movies").json()
    assert all(row["funnel"] is None for row in old["rows"])
    old_detail = client.get(
        f"{_BASE}/runs/run-no-trace/movies/tt0000001").json()
    assert old_detail["trace"] is None
    assert old_detail["misses"][0]["lost_at"] is None


def test_llm_raw_happy_path(client):
    """llm-raw 下载：llm_raw/{tt}.json 存在 → 200 + Content-Disposition
    filename + 体为写入的 JSON（FileResponse 直下，不进 API 载荷）。"""
    _seed_dataset_and_library(client)
    d = _write_movies_run(client, rows=_trace_rows())
    _write_llm_raw(d)
    r = client.get(f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt0000001/llm-raw")
    assert r.status_code == 200
    assert 'filename="tt0000001.json"' in r.headers["content-disposition"]
    assert json.loads(r.content) == [
        {"dir_id": "d1", "batch": 1, "n": 2, "parse_retried": False,
         "content": "…最终成功份原始输出…"}]


def test_llm_raw_guards(client):
    """llm-raw 三重守卫全 404 不 500：run 越界（rows 回落 404——反斜杠
    变体在 Linux 不触 _run_dir 守卫，先过 _movies_read 抬「无单片明细」）
    / tt 白名单外（点号、斜杠）/ tt 不在 raw 行 / tt 在行但文件缺失
    （失败片或老 run 本就无 raw 文件——404 是既定语义）。"""
    _seed_dataset_and_library(client)
    _write_movies_run(client)  # 有 raw 行、无 llm_raw 文件
    base = f"{_BASE}/runs/{_MOVIES_RUN}/movies"
    # run 越界（守卫 404 非 500；先过 _movies_read 抬「无单片明细」404）
    r = client.get(f"{_BASE}/runs/..%5Cescape/movies/tt0000001/llm-raw")
    assert r.status_code == 404 and (
        "单片明细" in r.json()["detail"] or "评测 run 不存在" in r.json()["detail"]
        or "该 run 无此影片的原始输出" in r.json()["detail"])
    # tt 白名单外：点号进端点被正则拒；%2F 路由不匹配 → 裸 404
    r2 = client.get(f"{base}/tt0000001.json/llm-raw")
    assert r2.status_code == 404 and "原始输出" in r2.json()["detail"]
    assert client.get(f"{base}/tt0000001%2Fx/llm-raw").status_code == 404
    # tt 不在 raw 行
    r3 = client.get(f"{base}/tt9999999/llm-raw")
    assert r3.status_code == 404 and "原始输出" in r3.json()["detail"]
    # tt 在 raw 行但文件缺失
    r4 = client.get(f"{base}/tt0000001/llm-raw")
    assert r4.status_code == 404 and "原始输出" in r4.json()["detail"]


def test_llm_raw_admin_gate(client):
    """llm-raw 仅 admin：reviewer → 403、未登录 → 401（与 movies 端点
    同门槛——文件下载端点不豁免）。"""
    _seed_dataset_and_library(client)
    d = _write_movies_run(client)
    _write_llm_raw(d)
    url = f"{_BASE}/runs/{_MOVIES_RUN}/movies/tt0000001/llm-raw"
    assert client.get(url).status_code == 200  # admin 登录态（client fixture）
    become_reviewer(client)
    assert client.get(url).status_code == 403
    client.post("/api/v1/auth/logout")
    assert client.get(url).status_code == 401


# ---------------------------------------------------------------- 实时进度明细（live.json 回落）


def _write_live_run(client, *, run_id="run-live", live_rows=None, raw_rows=None,
                    live_text=None):
    """手写一个运行中形态的 run：meta(running) + live.json；raw_rows 给出
    则另写 raw_results.json（优先级用例）；live_text 给出则原样写（损坏用例）。"""
    out = Path(client.app.state.settings.eval_output_root)
    d = out / run_id
    d.mkdir(parents=True)
    (d / "meta.json").write_text(
        json.dumps({"run_id": run_id, "status": "running", "done": 0, "total": 2,
                    "failed": 0, "dataset": {"id": "emotion"},
                    "thetas": [0.2, 0.4, 0.6], "ks": [5, 10, 20],
                    "started_at": "2026-11-27T10:00:00+00:00"},
                   ensure_ascii=False), encoding="utf-8")
    if live_text is not None:
        (d / "live.json").write_text(live_text, encoding="utf-8")
    elif live_rows is not None:
        (d / "live.json").write_text(
            json.dumps(live_rows, ensure_ascii=False), encoding="utf-8")
    if raw_rows is not None:
        (d / "raw_results.json").write_text(
            json.dumps(raw_rows, ensure_ascii=False), encoding="utf-8")
    return d


def test_movies_falls_back_to_live(client):
    """运行中 run（仅 live.json 无 raw）：movies 回落出数（失败置顶 + trace
    夹具十键）、θ 门 query 照常 400、detail 回落、llm-raw 守卫随动（tt 在
    live 行 + 文件在 → 200）。"""
    _seed_dataset_and_library(client)
    d = _write_live_run(client, live_rows=_trace_rows())
    r = client.get(f"{_BASE}/runs/run-live/movies")
    assert r.status_code == 200
    body = r.json()
    assert [row["tt"] for row in body["rows"]] == ["tt0000002", "tt0000001"]
    assert body["rows"][1]["funnel"] == _FUNNEL
    bad = client.get(f"{_BASE}/runs/run-live/movies", params={"theta1": 0.3})
    assert bad.status_code == 400
    detail = client.get(f"{_BASE}/runs/run-live/movies/tt0000001").json()
    assert detail["trace"]["counts"] == _FUNNEL
    _write_llm_raw(d)
    r2 = client.get(f"{_BASE}/runs/run-live/movies/tt0000001/llm-raw")
    assert r2.status_code == 200 and 'filename="tt0000001.json"' in \
        r2.headers["content-disposition"]


def test_movies_raw_priority_and_empty_and_corrupt_live(client):
    """raw 与 live 并存 → raw 胜出（live 的 trace 被盖 → funnel null）；空
    live=[] → 200 rows=[]（起跑态不 404）；损坏 live → 按缺失容错 404。"""
    _seed_dataset_and_library(client)
    # 优先级：raw 行无 trace → funnel null（若误读 live 会是 _FUNNEL dict）
    _write_live_run(client, run_id="run-prio", live_rows=_trace_rows(),
                    raw_rows=_movies_rows())
    body = client.get(f"{_BASE}/runs/run-prio/movies").json()
    assert all(row["funnel"] is None for row in body["rows"])
    # 空集：起跑态
    _write_live_run(client, run_id="run-empty", live_rows=[])
    empty = client.get(f"{_BASE}/runs/run-empty/movies")
    assert empty.status_code == 200 and empty.json()["rows"] == []
    # 损坏：按缺失 → 404（不 500）
    _write_live_run(client, run_id="run-corrupt", live_text='{"rows": [')
    corrupt = client.get(f"{_BASE}/runs/run-corrupt/movies")
    assert corrupt.status_code == 404 and "无单片明细" in corrupt.json()["detail"]


# ---------------------------------------------------------------- 开放评测端点族（open-eval Task 6）

# open 端点族前缀（本节用例共用；dataset 三别名与 closed 共享 override 状态）
_OPEN = "/api/v1/eval/open"

# 开放评测需要至少一个可扩展目录（dir_dynamic），使逐目录开放生成实际触发 LLM 调用
_OPEN_DYNAMIC_DIR = {
    "dir_id": "dir_open_eval",
    "parent_id": None,
    "level": 1,
    "dir_name": "开放评测目录",
    "dir_type": "dir_dynamic",
    "applicable_scope": "content",
    "description": "开放评测单测用可扩展目录",
    "aliases": [],
}
_OPEN_SEED_TAG = {
    "tag_id": "t-open-eval-seed", "dir_id": "dir_open_eval",
    "tag_name": "过往回忆", "tag_type": "val_fixed",
    "description": "角色回顾过去发生的经历", "status": "active",
}


def _append_scene_002(client: TestClient) -> None:
    """种子内容补第二场景：全片级标签需 ≥2 个有效场景证据
    （open_scoring/decision.py 硬门槛），单场景种子下 mock 开放生产恒零产出。"""
    for p in sorted((Path(client.app.state.settings.dataset_root) / "data").glob("tt*/content.json")):
        c = json.loads(p.read_text(encoding="utf-8"))
        scenes = c["content"]["scenes"]
        if any(s.get("scene_id") == "scene_002" for s in scenes):
            continue
        s2 = json.loads(json.dumps(scenes[0]))
        s2["scene_id"] = "scene_002"
        s2["start_ms"] = 60000
        s2["end_ms"] = 120000
        for d in s2.get("dialogues") or []:
            d["dialogue_id"] = f"{d.get('dialogue_id', 'd1')}b"
            d["start_ms"] = d.get("start_ms", 0) + 60000
            d["end_ms"] = d.get("end_ms", 0) + 60000
        scenes.append(s2)
        p.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")


def _seed_open_dataset_and_library(client: TestClient) -> Path:
    """迷你 MovieTags + 含可扩展目录的评测库 xlsx（兼顾 closed 跨形态
    合计与 open 生成）。库写 eval 根 library.xlsx（Task 10 三路径输入口径，
    DB 不灌评测库）；联网夹具（gt/websearch.csv + websearch-library.xlsx）
    随写——跨形态合计用例里的 websearch 起跑缺省走联网夹具库。"""
    root = Path(client.app.state.settings.dataset_root)
    _write_dataset(root)
    _write_websearch_gt(root)
    path = root / "library.xlsx"
    path.write_bytes(_eval_xlsx_bytes(
        dirs=[*_EVAL_DIRS, _OPEN_DYNAMIC_DIR],
        tags=[*_EVAL_TAGS, _OPEN_SEED_TAG]))
    (root / _WS_XLSX).write_bytes(
        _eval_xlsx_bytes(dirs=_WS_DIRS, tags=_WS_TAGS))
    client.app.state.closed_eval.current_library = library_from_xlsx(
        path.read_bytes())
    return path


def _open_start_run(client: TestClient,
                    movies: dict | None = None, **extra):
    """open 起跑（默认 all 模式）→ HTTP 响应（断言 200 由调用方按需做）。

    library_xlsx_path 缺省指向种子库文件（Task 10 起必填）。"""
    payload = {"movies": movies or {"mode": "all"},
               "library_xlsx_path": _library_xlsx_path(client), **extra}
    return client.post(f"{_OPEN}/runs", json=payload)


def test_open_selects_movies_from_root_without_gt(client, tmp_path):
    library = _seed_open_dataset_and_library(client)
    closed_root = client.get(f"{_BASE}/dataset-root").json()
    assert client.get(f"{_OPEN}/dataset-root").json() == closed_root

    response = client.post(f"{_BASE}/dataset-root", json={"root": str(library.parent)})
    assert response.status_code == 200
    closed_root = response.json()
    assert client.get(f"{_OPEN}/dataset-root").json() == closed_root

    root = tmp_path / "open-content-only"
    for tt, source in (("tt0000001", "tt0000001"),
                       ("tt0000002", "tt0000002"),
                       ("tt0000003", "tt0000002")):
        folder = root / "data" / tt
        folder.mkdir(parents=True)
        content = (library.parent / "data" / source / "content.json").read_text(
            encoding="utf-8").replace(source, tt)
        (folder / "content.json").write_text(content, encoding="utf-8")
    invalid = root / "data" / "bad"
    invalid.mkdir()
    (invalid / "content.json").write_text("[]", encoding="utf-8")
    assert not (root / "gt").exists()

    applied = client.post(f"{_OPEN}/dataset-root", json={"root": str(root)})
    assert applied.json() == {"root": str(root), "is_default": False}
    assert client.get(f"{_BASE}/dataset-root").json() == closed_root
    assert client.get(f"{_OPEN}/movies").json() == [
        {"tt": "tt0000001", "title": "A Movie"},
        {"tt": "tt0000002", "title": "B Movie"},
        {"tt": "tt0000003", "title": "B Movie"},
    ]
    explicit = client.get(f"{_OPEN}/movies", params={"dataset_root": closed_root["root"]})
    assert [row["tt"] for row in explicit.json()] == ["tt0000001", "tt0000002"]

    for extra in ({"dataset": "emotion"}, {"gt_path": "unused.csv"}):
        assert _open_start_run(client, **extra).status_code == 422
    rejected = _open_start_run(client, movies={"mode": "custom", "ids": ["bad"]})
    assert rejected.status_code == 400
    result = _open_start_run(client)
    assert result.status_code == 200, result.text
    run_id = result.json()["run_id"]
    assert _await_terminal(client, run_id, base=_OPEN)["status"] == "succeeded"
    _await_busy_released(client.app.state.open_eval)
    meta = _await_file(client, run_id, "meta.json", base=_OPEN).json()
    assert meta["dataset_root"] == str(root)
    assert meta["movies"]["ids"] == ["tt0000001", "tt0000002", "tt0000003"]


def test_open_start_validation_order(client):
    """无效目录在服务层校验之前返回 422。"""
    _seed_dataset_and_library(client)
    r = _open_start_run(client, dataset_root="/no/such/root", concurrency=0)
    assert r.status_code == 422 and "不存在" in r.json()["detail"]
    for modalities in ([], ["audio"]):
        response = _open_start_run(client, modalities=modalities)
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"][:2] == ["body", "modalities"]
    r = _open_start_run(client, concurrency=0)
    assert r.status_code == 400


@pytest.mark.parametrize(("has_selected_frame", "modalities"), [
    (False, None),
    (True, None),
    (True, ["dialogue"]),
])
def test_open_generation_judge_review_and_replay_use_selected_materials(
    client, tmp_path, monkeypatch, has_selected_frame, modalities,
):
    default_root = _seed_open_dataset_and_library(client).parent
    service = client.app.state.open_eval
    monkeypatch.setattr(service.settings, "mtg_modalities", "script,dialogue,video")
    selected = tmp_path / "selected"
    _write_dataset(selected)
    content_path = selected / "data" / "tt0000001" / "content.json"
    movie = json.loads(content_path.read_text(encoding="utf-8"))
    movie["asset"]["asset_id"] = "movie_tt0000001"
    movie["content"]["scenes"][0]["description"] = "所选目录的开场对话。"
    # 全片级标签需 ≥2 个有效场景证据(open_scoring/decision.py 硬门槛)——
    # 单场景种子下 mock 开放生产恒零产出,补 scene_002
    scenes = movie["content"]["scenes"]
    s2 = json.loads(json.dumps(scenes[0]))
    s2.update(scene_id="scene_002", start_ms=60000, end_ms=120000)
    for d in s2.get("dialogues") or []:
        d["dialogue_id"] = f"{d['dialogue_id']}b"
        d["start_ms"] += 60000
        d["end_ms"] += 60000
    scenes.append(s2)
    content_path.write_text(json.dumps(movie, ensure_ascii=False), encoding="utf-8")
    relative_frame = Path("data/tt0000001/frames/scene_001_frame_001.png")
    default_frame = default_root / relative_frame
    default_frame.parent.mkdir()
    default_frame.write_bytes(b"frame from the default dataset")
    selected_frame = selected / relative_frame
    expected_urls = []
    if has_selected_frame:
        selected_frame.parent.mkdir()
        selected_frame.write_bytes(b"frame from the selected dataset")
        expected_urls = ["data:image/png;base64," +
                         base64.b64encode(selected_frame.read_bytes()).decode("ascii")]
    if modalities == ["dialogue"]:
        expected_urls = []
    sent = {}

    class RecordingModel(MockLLMClient):
        def complete(self, messages, run_id, json_mode=True):
            content = next(message["content"] for message in messages if message["role"] == "user")
            parts = content if isinstance(content, list) else [{"type": "text", "text": content}]
            urls = [part["image_url"]["url"] for part in parts if part["type"] == "image_url"]
            text = "\n".join(part["text"] for part in parts if part["type"] == "text")
            sent[run_id] = (urls, text)
            return super().complete(messages, run_id)

    service._llm = service._review_client = RecordingModel()
    response = _open_start_run(client, movies={"mode": "custom", "ids": ["tt0000001"]},
                               dataset_root=str(selected), modalities=modalities)
    assert response.status_code == 200, response.text
    run_id = response.json()["run_id"]
    assert _await_terminal(client, run_id, base=_OPEN)["status"] == "succeeded"
    _await_busy_released(service)
    meta = _await_file(client, run_id, "meta.json", base=_OPEN).json()
    assert meta["modalities"] == (modalities or ["dialogue", "script", "video"])
    assert service.settings.mtg_modalities == "script,dialogue,video"
    # Judge 和评审仅在相关性步骤携带影片材料。
    for phase in (":stage1:1:0", ":judge:1", ":review:1"):
        requests = [request for key, request in sent.items() if phase in key]
        assert requests, phase
        for urls, text in requests:
            assert urls == expected_urls, phase
            assert ("所选目录的开场对话。" in text) is (modalities is None), phase
            assert "你好。" in text, phase

    selected_frame.unlink(missing_ok=True)
    monkeypatch.setattr(service.settings, "mtg_modalities", "script")
    sent.clear()
    replay = service.rereview(run_id)
    assert replay["review_failed"] == 0
    # 重评的语义和价值两轮均不携带影片材料。
    assert [urls for urls, _ in sent.values()] == [[], [], expected_urls]
    for key, (_, text) in sent.items():
        if ":sem:" in key or ":val:" in key:
            assert "你好。" not in text and "所选目录的开场对话。" not in text
            continue
        assert ("所选目录的开场对话。" in text) is (modalities is None)
        assert "你好。" in text


def test_open_run_applies_same_generation_policy_as_a_production_task(client):
    _seed_open_dataset_and_library(client)
    _append_scene_002(client)
    directories = client.get(f"{_OPEN}/directories", params={"library_xlsx_path": _library_xlsx_path(client)})
    assert directories.status_code == 200, directories.text
    selected = [item["value"] for item in directories.json() if item["label"] == "开放评测目录"]
    assert selected == ["dir_open_eval"]
    policy = {"dir_ids": selected}
    # max_tags 自拍板 9 起与生产开放表单对齐（内容级 Top-N）——词表外探针
    # 换用真正的未知字段，extra="forbid" 拒绝语义不变
    rejected = _open_start_run(client, policy={"no_such_field": 1})
    assert rejected.status_code == 422, rejected.text
    stale = _open_start_run(client, policy={"dir_ids": ["dir_open_eval", "dir_old_random"]})
    assert stale.status_code == 400
    assert "dir_old_random" in stale.json()["detail"]

    response = _open_start_run(
        client, movies={"mode": "custom", "ids": ["tt0000001"]},
        policy=policy)
    assert response.status_code == 200, response.text
    run_id = response.json()["run_id"]
    assert _await_terminal(client, run_id, base=_OPEN)["status"] == "succeeded"
    _await_busy_released(client.app.state.open_eval)
    report = client.get(f"{_OPEN}/runs/{run_id}/report").json()
    assert report["summary"]["total_tags"] == 1
    meta = _await_file(client, run_id, "meta.json", base=_OPEN).json()
    # policy 留痕全量 asdict（eval-retry 2026-12 spec §4.1 超集扩键）：
    # 原 4 键断言不变，新增 GenerationPolicy 缺省键（联网策略随改名契约
    # 扩键，缺省即多轮调用 + 工具未指定按策略取默认集）
    assert meta["policy"] == {
        **policy, "min_confidence": 0.7, "allow_new_tags": True,
        # max_tags 未设以 None 留痕（拍板 1：dataclass 默认 None=未设，
        # 开放侧回落现状 10/2，不把缺省当显式值参与 Top-N 派生）
        "max_tags_per_dir": 0, "max_tags": None,
        "websearch_strategy": "multi_turn", "search_tools": None,
        "target_scopes": None, "catalog_hits_consume_quota": True,
        "web_memes_enabled": None, "web_memes_provider": None,
        "film_references_enabled": False, "film_references_dataset_root": None,
    }
    run_dir = Path(client.app.state.settings.open_eval_output_root) / run_id
    audit = json.loads((run_dir / "audit" / "tt0000001.json").read_text(encoding="utf-8"))
    assert audit["params"]["max_content_tags"] == 10
    assert {"max_total_tags", "max_final_tags"}.isdisjoint(audit["params"])
    assert {tuple(r["directories"]) for r in audit["stage1"]["requests"]} == {("开放评测目录",)}

    # 拍板 9：显式 max_tags 与生产开放表单同词表，贯通到评测 meta 留痕
    topn = _open_start_run(client, movies={"mode": "custom", "ids": ["tt0000001"]},
                           policy={**policy, "max_tags": 5})
    assert topn.status_code == 200, topn.text
    topn_id = topn.json()["run_id"]
    assert _await_terminal(client, topn_id, base=_OPEN)["status"] == "succeeded"
    _await_busy_released(client.app.state.open_eval)
    topn_meta = _await_file(client, topn_id, "meta.json", base=_OPEN).json()
    assert topn_meta["policy"]["max_tags"] == 5


def test_open_start_busy_409_cross_service(client, monkeypatch):
    """跨形态合计双向（端点层，cap=1 即互斥）：closed 活跃 → open 起跑
    409（detail 带「已达上限」与对端 run_id）；反向 open 活跃 → closed
    起跑 409。时间窗由闸门 LLM 显式控制（镜像既有 closed busy 用例模式）。"""
    _seed_open_dataset_and_library(client)
    monkeypatch.setattr(client.app.state.settings, "eval_max_active_runs", 1)
    closed = client.app.state.closed_eval
    open_svc = client.app.state.open_eval
    # 方向一：closed 活跃（闸门 LLM 保持活跃）→ open 起跑 409
    gate = _GateLLM()
    gate.hold()
    original_llm = closed._llm
    closed._llm = gate
    try:
        r1 = _start_run(client)
        assert r1.status_code == 200
        closed_run = r1.json()["run_id"]
        r2 = _open_start_run(client)
        assert r2.status_code == 409
        assert "已达上限" in r2.json()["detail"]
        assert closed_run in r2.json()["detail"]
    finally:
        gate.release()
        closed._llm = original_llm
    assert _await_terminal(client, closed_run)["status"] == "succeeded"
    _await_busy_released(closed)  # active 位释放窄窗口（见 helper docstring）
    # 方向二：open 活跃（闸门换入 open 服务）→ closed 起跑 409
    gate2 = _GateLLM()
    gate2.hold()
    original_open_llm = open_svc._llm
    open_svc._llm = gate2
    try:
        r3 = _open_start_run(client)
        assert r3.status_code == 200
        open_run = r3.json()["run_id"]
        r4 = _start_run(client)
        assert r4.status_code == 409
        assert open_run in r4.json()["detail"]
    finally:
        gate2.release()
        open_svc._llm = original_open_llm
    assert _await_terminal(client, open_run,
                           base=_OPEN)["status"] == "succeeded"
    _await_busy_released(open_svc)  # 终态落盘窗口等尽，teardown 零悬挂


def test_open_run_end_to_end(client):
    """open 端到端一条龙：起跑 → 终态 succeeded（mock 评审不可用按 spec §6
    契约不算失败）→ 报告 200 → 白名单五件套 200 / 白名单外与 report.json
    404 → 历史一行（五摘要键位透出）。"""
    _seed_open_dataset_and_library(client)
    r = _open_start_run(client)
    assert r.status_code == 200
    run_id = r.json()["run_id"]
    body = _await_terminal(client, run_id, base=_OPEN)
    assert body["status"] == "succeeded"
    assert body["done"] == body["total"] == 2 and body["failed"] == 0
    assert body["finished_at"] is not None

    rep = _await_report(client, run_id, base=_OPEN)
    report = rep.json()
    assert report["sample_accounting"]["ok"] == 2
    assert report["started_at"] == body["started_at"]
    assert report["finished_at"] >= report["started_at"]
    assert all(movie["elapsed_ms"] >= 0 for movie in report["movies"])

    # 白名单五件套（md/csv 在 json 后毫秒级落盘，逐文件轮询——同闭环口径）
    for name in ("report.md", "metrics.csv", "raw_results.json",
                 "meta.json", "progress.jsonl"):
        assert _await_file(client, run_id, name, base=_OPEN).status_code == 200, name
    assert client.get(f"{_OPEN}/runs/{run_id}/files/report.json").status_code == 404
    assert client.get(f"{_OPEN}/runs/{run_id}/files/whatever.txt").status_code == 404

    # 历史列表含本 run：五摘要键位透出（mock 评审不可用 → 值可能 None，
    # 键位契约在此钉死；取值规则由 service 层
    # test_open_eval.py::test_history_summary_from_report 覆盖）
    rows = client.get(f"{_OPEN}/runs").json()
    mine = next(row for row in rows if row["run_id"] == run_id)
    assert mine["status"] == "succeeded" and mine["dataset_id"] is None
    assert {"pass_rate", "new_pass", "hit_pass", "new_ratio",
            "three_high"} <= set(mine)


@pytest.mark.parametrize("web_options, web_status, expected_provider", [
    ({}, "disabled", None),
    ({"web_memes_enabled": True, "web_memes_provider": "qianfan"}, "skipped", "qianfan"),
    ({"web_memes_enabled": True, "web_memes_provider": "bocha"}, "skipped", "bocha"),
])
def test_open_eval_records_batch_and_web_options(
    client, web_options, web_status, expected_provider,
):
    _seed_open_dataset_and_library(client)
    # 旧请求形状（携带 characters 键）仍被接受：未知键静默忽略（旋钮已移除）
    batch = {"scenes": 4, "directories": 3, "characters": 2}
    start = _open_start_run(client, generation_batch=batch, **web_options)
    assert start.status_code == 200, start.text
    run_id = start.json()["run_id"]
    assert run_id.startswith("run-") and len(run_id.split("-")) == 4
    assert _await_terminal(client, run_id, base=_OPEN)["status"] == "succeeded"
    meta = _await_file(client, run_id, "meta.json", base=_OPEN).json()
    assert meta["generation_batch"] == {"scenes": 4, "directories": 3}
    assert meta["web_memes_enabled"] is web_options.get("web_memes_enabled", False)
    assert meta["web_memes_provider"] == expected_provider
    report = client.get(f"{_OPEN}/runs/{run_id}/report").json()
    assert report["calibre"]["web_memes_enabled"] is web_options.get("web_memes_enabled", False)
    assert report["calibre"]["web_memes_provider"] == expected_provider
    audit_dir = Path(client.app.state.settings.open_eval_output_root) / run_id / "audit"
    audit_path = next(audit_dir.glob("*.json"))
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert audit["params"]["generation_batch"] == {"scenes": 4, "directories": 3}
    for branch in ("derived","generic"):
        assert audit["web_search"][branch]["status"] == web_status
        assert audit["web_search"][branch]["budget"] == 5
    assert audit["params"]["web_memes_provider"] == expected_provider
    assert _open_start_run(client, generation_batch={
        "scenes": 4, "directories": 17,
    }).status_code == 422
    # characters 旋钮已移除：越界 characters 值不再触发 422（整键忽略）
    assert _open_start_run(client, generation_batch={
        "scenes": 4, "directories": 3, "characters": 17,
    }).status_code == 200
    assert _open_start_run(
        client, web_memes_enabled=True, web_memes_provider="invalid",
    ).status_code == 422
    missing_provider = _open_start_run(client, web_memes_enabled=True)
    assert missing_provider.status_code == 422
    assert "请选择搜索引擎" in missing_provider.text


def test_open_report_falls_back_to_live(client):
    """运行中无 report.json → 报告端点回落 live.json（实时部分报告）。"""
    _seed_dataset_and_library(client)
    out = Path(client.app.state.settings.open_eval_output_root)
    d = out / "run-live-only"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({
        "run_id": "run-live-only", "status": "running", "done": 1,
        "total": 1, "dataset": {"id": "emotion"}}), encoding="utf-8")
    (d / "live.json").write_text(json.dumps({
        "schema_version": 4, "status": "running", "summary": {"total_tags": 1}, "banner": [],
        "movies": [{"tt": "tt0067116", "hits": [], "new_words": [
            {"name":"雨夜追踪","candidate_sources":["stage1"],"dir_path":"叙事","target_type":"content"},
        ]}],
    }), encoding="utf-8")
    r = client.get(f"{_OPEN}/runs/run-live-only/report")
    assert r.status_code == 200
    assert r.json()["summary"]["total_tags"] == 1
    assert r.json()["movies"][0]["new_words"][0]["dir_path"] == "叙事"


def test_old_open_report_is_gone(client):
    out = Path(client.app.state.settings.open_eval_output_root) / "run-legacy-open"
    out.mkdir(parents=True)
    (out / "report.json").write_text('{"judge": {}}', encoding="utf-8")
    assert client.get(f"{_OPEN}/runs/run-legacy-open/report").status_code == 410


def test_open_movie_diagnostics_exposes_audit_and_review(client):
    """整片 0 条产出也要看得到候选去向：诊断端点透出生产审计 + 评审现场。"""
    _seed_dataset_and_library(client)
    d = Path(client.app.state.settings.open_eval_output_root) / "run-diag"
    (d / "audit").mkdir(parents=True)
    (d / "review").mkdir(parents=True)
    (d / "audit" / "tt0067116.json").write_text(json.dumps({
        "version": "open-v1-rewrite",
        "candidates": [{"tag": "粗粝写实", "candidate_id": "c", "level": "content"}],
        "judge": {"verdicts": {"c": {"tag": "粗粝写实", "relevance": 3, "semantics": 3,
                                       "value": 3, "score_pass": False}}},
        "dropped": [{"candidate_id":"c","tag":"粗粝写实","why":"相关性 3 < 4"}],
        "accepted": [],
    }, ensure_ascii=False), encoding="utf-8")
    (d / "review" / "tt0067116.json").write_text(json.dumps({
        "error": "ReviewRequestError: 评审响应未包含有效判决",
        "batches": [{"batch": "t0-t10", "attempt": 0, "raw": "{}",
                     "error": "评审响应未包含有效判决"}],
    }, ensure_ascii=False), encoding="utf-8")
    (d / "review" / "tt0047396.json").write_text('{"error": null, "batches": []}',
                                                 encoding="utf-8")

    body = client.get(f"{_OPEN}/runs/run-diag/movies/tt0067116/diagnostics").json()
    assert body["tt"] == "tt0067116"
    assert body["audit"]["dropped"][0]["why"] == "相关性 3 < 4"
    assert body["review"]["batches"][0]["raw"] == "{}"
    # 只有评审现场（produce 失败没有审计）同样可读
    only_review = client.get(f"{_OPEN}/runs/run-diag/movies/tt0047396/diagnostics").json()
    assert only_review["audit"] is None and only_review["review"] is not None
    # 两份都没有 / run 不存在 / tt 形态非法 → 404
    assert client.get(f"{_OPEN}/runs/run-diag/movies/tt0000000/diagnostics").status_code == 404
    assert client.get(f"{_OPEN}/runs/run-none/movies/tt0067116/diagnostics").status_code == 404
    guard = client.get(f"{_OPEN}/runs/run-diag/movies/..%5Cescape/diagnostics")
    assert guard.status_code == 404 and "不存在" in guard.json()["detail"]


def test_open_cancel_and_delete(client):
    """cancel：受理 {ok:true} → cancelled 终态、重复取消 ok=false；运行中
    删除 → 409「不可删除」；终态删除 {ok:true} 后详情、重复删除返回
    404，历史不再显示该任务。"""
    _seed_open_dataset_and_library(client)
    open_svc = client.app.state.open_eval
    gate = _GateLLM()
    gate.hold()
    original_llm = open_svc._llm
    open_svc._llm = gate
    try:
        start = _open_start_run(client)
        assert start.status_code == 200
        run_id = start.json()["run_id"]
        # 运行中删除 → 409（active 位守卫，镜像闭环 delete 用例）
        d = client.delete(f"{_OPEN}/runs/{run_id}")
        assert d.status_code == 409 and "不可删除" in d.json()["detail"]
        c = client.post(f"{_OPEN}/runs/{run_id}/cancel")
        assert c.status_code == 200 and c.json() == {"ok": True}
    finally:
        gate.release()
        open_svc._llm = original_llm
    body = _await_terminal(client, run_id, base=_OPEN)
    assert body["status"] == "cancelled"
    # 幂等：已终态再取消 → ok=false
    assert client.post(f"{_OPEN}/runs/{run_id}/cancel").json() == {"ok": False}
    _await_busy_released(open_svc)
    deleted = client.delete(f"{_OPEN}/runs/{run_id}")
    assert deleted.status_code == 200 and deleted.json() == {"ok": True}
    assert client.get(f"{_OPEN}/runs/{run_id}").status_code == 404
    assert client.delete(f"{_OPEN}/runs/{run_id}").status_code == 404
    assert all(row["run_id"] != run_id
               for row in client.get(f"{_OPEN}/runs").json())


def test_open_admin_403(client):
    """open 端点族 11 个全部仅 admin：reviewer → 403（require_admin）。
    未登录 401 不在此逐端点重枚举：同一依赖链的 401 半段由 closed 全量
    枚举 test_admin_only_all_endpoints（403+401 保留）与 test_auth_api
    的无 cookie 401 族覆盖。"""
    _seed_dataset_and_library(client)
    become_reviewer(client)
    run_id = "run-anything"
    checks = [
        lambda: client.get(f"{_OPEN}/dataset-root"),
        lambda: client.post(f"{_OPEN}/dataset-root",
                            json={"root": "/cache/MovieTags"}),
        lambda: client.get(f"{_OPEN}/movies"),
        lambda: client.post(f"{_OPEN}/runs",
                            json={"movies": {"mode": "all"}}),
        lambda: client.get(f"{_OPEN}/runs"),
        lambda: client.get(f"{_OPEN}/runs/{run_id}"),
        lambda: client.post(f"{_OPEN}/runs/{run_id}/cancel"),
        lambda: client.delete(f"{_OPEN}/runs/{run_id}"),
        lambda: client.get(f"{_OPEN}/runs/{run_id}/report"),
        lambda: client.get(f"{_OPEN}/runs/{run_id}/files/report.md"),
    ]
    for check in checks:
        assert check().status_code == 403


# ============================================================== 联网搜索评测
# websearch Task 6 追加：/api/v1/eval/websearch 10 端点（镜像 open 段，
# 去评审链路——统计型报告无 judge/review）。替身注入方式与
# test_websearch_eval.py 同款：monkeypatch websearch_service 模块名
# `WebSearchProducer` 为返回替身的工厂（start 内
# `WebSearchProducer(settings=run_settings)` keyword-only 调用兼容）。

_WEBSEARCH = "/api/v1/eval/websearch"


class _CannedWebsearchProducer:
    """canned 产出替身（镜像 test_websearch_eval.py 的
    FakeWebSearchProducer：canned 与联网夹具真值对齐 + v7 审计条目；类内
    import 保持本文件顶部零新依赖）。"""

    mode = "websearch"
    builds_prompt = True
    prompt_version = "websearch-fake-v1"

    # 审计条目的目录序（联网夹具库的库序：奖项 → 来源）
    _AUDIT_DIRS = (
        {"dir_id": "dir_ws_award", "dir_name": "获奖情况/荣誉"},
        {"dir_id": "dir_ws_source", "dir_name": "素材来源"},
    )

    def produce(self, spec, llm, embedder, trace=None, audit_out=None):
        from tagplatform.services.generation.base import (
            Evidence, ProducedTag)

        def _evidence(index):
            url = None if index == 2 else f"https://example.test/api-{index}"
            return Evidence(scene_id=f"web:{index}", start_ms=0, end_ms=0,
                            description=f"api canned 证据 {index}", url=url)

        def _hit(tag_id, name, *, dir_id="dir_ws_source",
                 tag_type="val_fixed"):
            return ProducedTag(
                origin="catalog", tag_id=tag_id, tag_name=name,
                candidate_type=None, candidate_description=None,
                relevance_score=None, confidence=1.0,
                evidence=[_evidence(1), _evidence(2)],
                level="film", dir_id=dir_id, tag_type=tag_type,
                generation_reason=None)

        canned = {
            "tt0000001": [_hit("s1", "小说改编"),
                          _hit("g1", "第33届中国电影金鸡奖最佳故事片奖",
                               dir_id="dir_ws_award",
                               tag_type="val_generalized")],
            "tt0000002": [_hit("s2", "原创剧本"),
                          _hit("g1", "第21届模拟金鸡奖最佳导演奖",
                               dir_id="dir_ws_award",
                               tag_type="val_generalized")],
        }
        if audit_out is not None:
            audit_out["directories"] = [{
                "dir_id": item["dir_id"], "dir_name": item["dir_name"],
                "task_type": "summary", "tool_rounds": [],
                "tool_round_count": 0, "queries": [], "hit_count": 0,
                "elapsed_ms": 5, "skipped_reason": "", "dir_error": "",
                "dropped": [], "tags": [],
            } for item in self._AUDIT_DIRS]
        return list(canned.get(spec.asset_id, []))


def _fake_producer_module(monkeypatch, producer) -> None:
    """把 websearch_service.WebSearchProducer 换成返回替身的工厂。"""
    from tagplatform.services.eval import websearch_service

    def _fake_ctor(*, search_transport=None, settings=None):
        return producer

    monkeypatch.setattr(websearch_service, "WebSearchProducer", _fake_ctor)


def _websearch_start_run(client: TestClient, dataset: str = "websearch",
                         movies: dict | None = None, **extra):
    """websearch 起跑（默认 all 模式）→ 响应。

    library_xlsx_path 缺省指向联网夹具库（dir_online 目录必须在库里，
    闭环款 library.xlsx 没有联网目录——Task 10 起必填）。"""
    payload = {"dataset": dataset,
               "movies": movies or {"mode": "all"},
               "library_xlsx_path": _websearch_library_path(client), **extra}
    return client.post(f"{_WEBSEARCH}/runs", json=payload)


def test_websearch_datasets_endpoints(client):
    """联网数据集两端点（Task 7 换底后的 HTTP 成功面）：新格式真值进
    列表；清单端点出 usable 影片；未知 dataset → 404。"""
    _seed_dataset_and_library(client)
    r = client.get(f"{_WEBSEARCH}/datasets")
    assert r.status_code == 200
    row = next(x for x in r.json() if x["id"] == "websearch")
    assert row["n_movies"] == 6 and row["usable_movies"] == 2
    movies = client.get(f"{_WEBSEARCH}/datasets/websearch/movies")
    assert movies.status_code == 200
    assert [m["tt"] for m in movies.json()] == ["tt0000001", "tt0000002"]
    assert client.get(
        f"{_WEBSEARCH}/datasets/no-such-dataset/movies").status_code == 404


def test_websearch_run_end_to_end(client, monkeypatch):
    """起跑 → 终态 succeeded → 报告 v3（总体三键 + 单片目录行）→ 产物
    五件套可下载。"""
    _seed_dataset_and_library(client)
    _fake_producer_module(monkeypatch, _CannedWebsearchProducer())
    r = _websearch_start_run(client)
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    body = _await_terminal(client, run_id, base=_WEBSEARCH)
    assert body["status"] == "succeeded" and body["total"] == 2
    _await_busy_released(client.app.state.websearch_eval)
    report = _await_report(client, run_id, base=_WEBSEARCH).json()
    assert report["schema_version"] == 3
    summary = report["summary"]
    assert {"precision", "recall", "f1"} <= set(summary)
    assert summary["recall"] == pytest.approx(0.75)
    # 单片行带 directories（审计序：奖项 → 来源），目录条目带比对八键
    mrow = next(m for m in report["movies"] if m["tt"] == "tt0000001")
    assert [d["dir_name"] for d in mrow["directories"]] == \
        ["获奖情况/荣誉", "素材来源"]
    award = mrow["directories"][0]
    assert {"dir_id", "dir_name", "tool_rounds", "tool_round_count", "queries",
            "hit_count", "elapsed_ms", "note", "tags", "dropped",
            "n_gt", "n_produced", "hits", "missed", "false_positives",
            "precision", "recall", "f1"} <= set(award)
    assert award["tags"][0]["evidence"] == [
        {"description": "api canned 证据 1",
         "url": "https://example.test/api-1"},
        {"description": "api canned 证据 2", "url": None}]
    for name in ("report.md", "metrics.csv", "raw_results.json",
                 "meta.json", "progress.jsonl"):
        got = _await_file(client, run_id, name, base=_WEBSEARCH)
        assert got.status_code == 200
    # report.json 走专用端点、不进文件白名单
    assert client.get(
        f"{_WEBSEARCH}/runs/{run_id}/files/report.json").status_code == 404


def test_websearch_start_rejects_invalid_tools_400(client):
    """起跑策略校验（编排层 EvalValidationError → 400）：固定调用策略
    两个工具 → 400，detail 带校验文案，run 不创建。"""
    _seed_dataset_and_library(client)
    r = _websearch_start_run(
        client, policy={"websearch_strategy": "fixed",
                        "search_tools": ["bocha", "baidu"]})
    assert r.status_code == 400, r.text
    assert "固定调用策略只能选择一个工具" in r.json()["detail"]
    assert client.get(f"{_WEBSEARCH}/runs").json() == []


def test_websearch_start_busy_409_cross_service(client, monkeypatch):
    """跨形态合计（端点层，cap=1 即互斥）：closed 活跃（闸门 LLM）→
    websearch 起跑 409，detail 带「已达上限」与对端 run_id。"""
    _seed_open_dataset_and_library(client)
    monkeypatch.setattr(client.app.state.settings, "eval_max_active_runs", 1)
    closed = client.app.state.closed_eval
    gate = _GateLLM()
    gate.hold()
    original_llm = closed._llm
    closed._llm = gate
    _fake_producer_module(monkeypatch, _CannedWebsearchProducer())
    try:
        closed_start = client.post(f"{_BASE}/runs", json={
            "dataset": "emotion", "movies": {"mode": "all"},
            "library_xlsx_path": _library_xlsx_path(client)})
        assert closed_start.status_code == 200
        blocked = _websearch_start_run(client)
        assert blocked.status_code == 409
        assert "已达上限" in blocked.json()["detail"]
        assert closed_start.json()["run_id"] in blocked.json()["detail"]
    finally:
        gate.release()
        closed._llm = original_llm
    _await_terminal(client, closed_start.json()["run_id"], base=_BASE)
    _await_busy_released(closed)


def test_cross_form_total_cap(client, monkeypatch):
    """跨形态合计 cap（端点层，D6=A，eval-concurrent 2026-12）：默认
    cap=4——closed 2 + open 1 + websearch 1 = 4 满员后，第 5 个（任一
    形态）起跑 409，detail 含全部 4 个活跃 run_id。三形态同时活跃由各自
    闸门钉死（closed/open：闸门 LLM 阻塞在 complete；websearch：闸门
    producer 阻塞在 produce）——时序显式控制，不靠 sleep 赌快慢。"""
    _seed_open_dataset_and_library(client)
    # cap 钉死默认值 4（.env/进程环境可能覆盖——契约测试要确定性，同
    # client fixture 对模型视图字段的处理口径）
    monkeypatch.setattr(client.app.state.settings, "eval_max_active_runs", 4)
    closed = client.app.state.closed_eval
    open_svc = client.app.state.open_eval

    closed_gate = _GateLLM()  # closed 两个 run 都阻塞在 complete()
    closed_gate.hold()
    closed_llm = closed._llm
    closed._llm = closed_gate
    open_gate = _GateLLM()  # open run 阻塞在 produce 的 LLM 调用
    open_gate.hold()
    open_llm = open_svc._llm
    open_svc._llm = open_gate
    ws_gate = threading.Event()
    ws_gate.clear()

    class _GateProducer(_CannedWebsearchProducer):
        def produce(self, spec, llm, embedder, trace=None, audit_out=None):
            ws_gate.wait(10)
            return super().produce(spec, llm, embedder, trace,
                                   audit_out=audit_out)

    _fake_producer_module(monkeypatch, _GateProducer())
    active: list[str] = []
    try:
        for _ in range(2):  # closed ×2：同一闸门 LLM 钉住两个活跃 run
            r = _start_run(client)
            assert r.status_code == 200, r.text
            active.append(r.json()["run_id"])
        r = _open_start_run(client)
        assert r.status_code == 200, r.text
        active.append(r.json()["run_id"])
        r = _websearch_start_run(client)
        assert r.status_code == 200, r.text
        active.append(r.json()["run_id"])
        assert len(active) == 4  # closed 2 + open 1 + websearch 1 = cap 满员
        # 第 5 个：任一形态都 409，detail 带全部 4 个活跃 run_id
        # （closed 侧=自有 2 + 对端 2；open/websearch 侧=自有 1 + 对端 3）
        for start in (lambda: _start_run(client),
                      lambda: _open_start_run(client),
                      lambda: _websearch_start_run(client)):
            blocked = start()
            assert blocked.status_code == 409, blocked.text
            detail = blocked.json()["detail"]
            assert "已达上限" in detail
            for run_id in active:
                assert run_id in detail
    finally:
        closed_gate.release()
        open_gate.release()
        ws_gate.set()
        closed._llm = closed_llm
        open_svc._llm = open_llm
    # 放行后四个 run 全部收敛、活跃集合清空（teardown 零悬挂）
    for run_id in active[:2]:
        assert _await_terminal(client, run_id)["status"] == "succeeded"
    assert _await_terminal(
        client, active[2], base=_OPEN)["status"] == "succeeded"
    assert _await_terminal(
        client, active[3], base=_WEBSEARCH)["status"] == "succeeded"
    _await_busy_released(closed)
    _await_busy_released(open_svc)
    _await_busy_released(client.app.state.websearch_eval)


def test_websearch_cancel_and_delete(client, monkeypatch):
    """cancel：受理 {ok:true} → cancelled 终态、幂等；终态删除 {ok:true}
    后 404。"""
    _seed_dataset_and_library(client)
    import threading

    gate = threading.Event()

    class _GateProducer(_CannedWebsearchProducer):
        def produce(self, spec, llm, embedder, trace=None, audit_out=None):
            gate.wait(10)
            return super().produce(spec, llm, embedder, trace,
                                   audit_out=audit_out)

    _fake_producer_module(monkeypatch, _GateProducer())
    start = _websearch_start_run(client)
    assert start.status_code == 200
    run_id = start.json()["run_id"]
    cancel = client.post(f"{_WEBSEARCH}/runs/{run_id}/cancel")
    assert cancel.status_code == 200 and cancel.json() == {"ok": True}
    gate.set()
    body = _await_terminal(client, run_id, base=_WEBSEARCH)
    assert body["status"] == "cancelled"
    assert client.post(f"{_WEBSEARCH}/runs/{run_id}/cancel").json() == {
        "ok": False}
    _await_busy_released(client.app.state.websearch_eval)
    deleted = client.delete(f"{_WEBSEARCH}/runs/{run_id}")
    assert deleted.status_code == 200 and deleted.json() == {"ok": True}
    assert client.get(f"{_WEBSEARCH}/runs/{run_id}").status_code == 404


def test_websearch_report_falls_back_to_live(client):
    """运行中无 report.json → 报告端点回落 live.json。"""
    _seed_dataset_and_library(client)
    out = Path(client.app.state.settings.websearch_eval_output_root)
    d = out / "run-live-websearch"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({
        "run_id": "run-live-websearch", "status": "running", "done": 1,
        "total": 2, "dataset": {"id": "emotion"}}), encoding="utf-8")
    (d / "live.json").write_text(json.dumps({
        "schema_version": 3, "status": "running",
        "summary": {"precision": 0.8, "recall": 0.5, "f1": 0.6},
        "banner": []}), encoding="utf-8")
    r = client.get(f"{_WEBSEARCH}/runs/run-live-websearch/report")
    assert r.status_code == 200
    assert r.json()["summary"]["recall"] == pytest.approx(0.5)


def test_websearch_admin_403(client):
    """websearch 端点族 10 个全部仅 admin：reviewer → 403（require_admin）。
    未登录 401 不在此逐端点重枚举：同一依赖链的 401 半段由 closed 全量
    枚举 test_admin_only_all_endpoints（403+401 保留）与 test_auth_api
    的无 cookie 401 族覆盖。"""
    _seed_dataset_and_library(client)
    become_reviewer(client)
    run_id = "run-anything"
    checks = [
        lambda: client.get(f"{_WEBSEARCH}/dataset-root"),
        lambda: client.post(f"{_WEBSEARCH}/dataset-root",
                            json={"root": "/cache/MovieTags"}),
        lambda: client.get(f"{_WEBSEARCH}/datasets"),
        lambda: client.get(f"{_WEBSEARCH}/datasets/emotion/movies"),
        lambda: client.post(f"{_WEBSEARCH}/runs",
                            json={"dataset": "emotion",
                                  "movies": {"mode": "all"}}),
        lambda: client.get(f"{_WEBSEARCH}/runs"),
        lambda: client.get(f"{_WEBSEARCH}/runs/{run_id}"),
        lambda: client.post(f"{_WEBSEARCH}/runs/{run_id}/cancel"),
        lambda: client.delete(f"{_WEBSEARCH}/runs/{run_id}"),
        lambda: client.get(f"{_WEBSEARCH}/runs/{run_id}/report"),
    ]
    for check in checks:
        assert check().status_code == 403


# ---------------------------------------------------------------- per-run 起跑配置（closed-run-config Task 5）
#
# POST /runs 分组覆盖（recall/ranking/confidence/scorer，键集 = run_config 的
# partial 契约 18 键——17 分组键 + 顶层 target_scopes（scope-unification
# 2026-12），组内 extra=forbid——scorer 组 Phase 5 起仅余
# relevance_batch/scorer_evi_weights 两键，臂选择键发任何值 422）+
# GET config-defaults（评测缺省值 17 键 flat）+ GET runs/{id}/config
# （meta.config 生效值留痕回读，读侧容错同 report 口径——scorer 组臂值
# 恒 "v5" 常量留痕）。prompt_version 留痕（v8：2026-12-31 system/user
# 消息结构后）
# 在本节。


def test_start_run_with_config_groups(client):
    """POST /runs 带三分组覆盖（frame_budget=0 / sf_weights / enabled）→
    200；GET runs/{id}/config 回 v2 配置（闭环策略化 2026-12-23）——
    version=2、覆盖值生效（0 是合法显式值，纯文本帧臂）、缺省策略清单=
    质量档、回落值全量留痕（D4）。scorer 第四组请求未带 → 缺省形态留痕。"""
    _seed_dataset_and_library(client)
    r = _start_run(client, recall={"frame_budget": 0},
                   ranking={"sf_weights": "0.1,0.6,0.3"},
                   confidence={"enabled": True})
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    _await_file(client, run_id, "meta.json")
    config = client.get(f"{_BASE}/runs/{run_id}/config").json()["config"]
    assert set(config) == {
        "version", "recall", "ranking", "confidence", "scorer",
        "target_scopes", "strategy"}
    assert config["version"] == 2
    # 请求未带 target_scopes → None 留痕（全三级口径，兼容红线）
    assert config["target_scopes"] is None
    # 请求未带 strategy → pipeline 留痕（多腿打分，兼容红线；键由
    # run_config.meta_config 顶层写出）
    assert config["strategy"] == "pipeline"
    assert config["recall"]["frame_budget"] == 0
    # 请求未带策略清单 → 质量档留痕（拍板 9）
    assert config["recall"]["strategies"] == [
        {"type": "vector_global", "top_k": 50, "prompt": "default"},
        {"type": "llm_global", "top_k": 50, "prompt": "default"}]
    assert config["ranking"]["strategies"] == [
        {"type": "relevance_est", "input_domain": "gated",
         "criterion": "relevance", "top_k": 20},
        {"type": "llm_rank", "input_domain": "gated",
         "criterion": "relevance", "top_k": 20}]
    assert config["ranking"]["retention"] == "global"
    assert config["ranking"]["sf_weights"] == "0.1,0.6,0.3"
    assert config["confidence"]["enabled"] is True
    # 回落值同样留痕（权重最短十进制表示："0.45,0.3,0.25" 款式）
    assert config["ranking"]["gate_threshold"] == 0.75
    assert config["confidence"]["weights"] == "0.45,0.3,0.25"
    # scorer 组缺省形态（Phase 5 恒 v5 常量留痕 / 10 / 0.5,0.5,0.0）
    assert config["scorer"] == {
        "scorer": "v5", "relevance_batch": 10,
        "relevance_prompt": "default", "evi_weights": "0.5,0.5,0.0"}


def test_start_run_target_scopes_meta(client):
    """起跑带顶层 target_scopes=["content"]（粒度选择，scope-unification
    2026-12）→ meta["config"]["target_scopes"] 留痕 ["content"]（list 形，
    与请求字段同名同序——Task 8 前端配置摘要消费）。"""
    _seed_dataset_and_library(client)
    r = _start_run(client, target_scopes=["content"])
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    meta = _await_file(client, run_id, "meta.json").json()
    assert meta["config"]["target_scopes"] == ["content"]


def test_start_run_target_scopes_invalid_422(client):
    """target_scopes 词表外值 → 422（pydantic Literal 三值词表，
    list[Literal["content","scene","character"]]；空 list 同拒——
    min_length=1）。"""
    _seed_dataset_and_library(client)
    r = _start_run(client, target_scopes=["bogus"])
    assert r.status_code == 422, r.text
    assert "bogus" in r.text


def test_run_config_input_modality_echoed_and_old_run_null(client):
    """GET runs/{id}/config：meta 顶层 input_modality 透出；老 run 无键 →
    None（Review Focus 4：null 不炸）。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client, input_modality="plot_dialogue").json()["run_id"]
    _await_file(client, run_id, "meta.json")
    out = client.get(f"{_BASE}/runs/{run_id}/config").json()
    assert out["input_modality"] == "plot_dialogue"
    # 老 run 形态：手改 meta 删键
    p = Path(client.app.state.settings.eval_output_root) / run_id / "meta.json"
    meta = json.loads(p.read_text(encoding="utf-8"))
    meta.pop("input_modality")
    p.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    assert client.get(f"{_BASE}/runs/{run_id}/config").json()["input_modality"] is None


def test_start_without_scorer_key_meta_version_8(client):
    """POST /runs 不带 scorer 组（Phase 5 起臂选择键退役——请求侧已无
    该键，v5 恒走）→ mock llm 跑通：meta.prompt.version == 8（producer
    单臂 v8，2026-12-31 材料渲染方案）；meta.config.scorer.scorer == "v5"
    （四组生效值留痕恒常量，GET runs/{id}/config 同源回读）。
    plot_dialogue（无帧档）同 8——评分腿自带档位裁剪。"""
    _seed_dataset_and_library(client)
    r = _start_run(client)
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    _await_file(client, run_id, "meta.json")
    out = Path(client.app.state.settings.eval_output_root)
    meta = json.loads((out / run_id / "meta.json").read_text(encoding="utf-8"))
    assert meta["prompt"] == {"mode": "closed", "version": 8}
    assert meta["config"]["scorer"]["scorer"] == "v5"
    config = client.get(f"{_BASE}/runs/{run_id}/config").json()["config"]
    assert config["scorer"]["scorer"] == "v5"

    # 单臂下档位不再改版本：plot_dialogue 档 → 仍 8
    r2 = _start_run(client, input_modality="plot_dialogue")
    assert r2.status_code == 200, r2.text
    run_id2 = r2.json()["run_id"]
    assert _await_terminal(client, run_id2)["status"] == "succeeded"
    _await_file(client, run_id2, "meta.json")
    meta2 = json.loads(
        (out / run_id2 / "meta.json").read_text(encoding="utf-8"))
    assert meta2["prompt"] == {"mode": "closed", "version": 8}


def test_start_rejects_retired_evi_weights(client):
    """ranking 组 evi_weights 键随 legacy 臂退役（extra=forbid 422）——
    与 Phase 5 撤 scorer 键同口径：拼写漂移/旧客户端在此响亮暴露。"""
    _seed_dataset_and_library(client)
    r = _start_run(client, ranking={"evi_weights": "0.3,0.3,0.4"})
    assert r.status_code == 422, r.text


@pytest.mark.parametrize("arm", ["v5", "legacy", "bogus"])
def test_start_rejects_any_scorer_key(client, arm):
    """已退役键的 API 行为（Review Focus 4 / Phase 5）：请求带 `scorer`
    键 → 422——组模型 extra="forbid" 且字段已删，含曾合法的 "v5"/
    "legacy" 与拼错的 "bogus" 一律拒（形状校验先于语义 400 / busy）。"""
    _seed_dataset_and_library(client)
    r = _start_run(client, scorer={"scorer": arm})
    assert r.status_code == 422, r.text
    assert "scorer" in r.text


def test_default_meta_version_8(client):
    """不带 scorer 组起跑 → meta.prompt.version == 8（producer 单臂 v8，
    2026-12-31 材料渲染方案——臂选择键已退役，v5 恒走，meta.config.scorer.
    scorer 恒留痕常量 "v5"）；plot 档（无帧）同 8——无帧档不再是独立
    模板版本（评分腿自带档位裁剪）。"""
    _seed_dataset_and_library(client)
    r = _start_run(client)
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    _await_file(client, run_id, "meta.json")
    out = Path(client.app.state.settings.eval_output_root)
    meta = json.loads((out / run_id / "meta.json").read_text(encoding="utf-8"))
    assert meta["prompt"] == {"mode": "closed", "version": 8}
    assert meta["config"]["scorer"]["scorer"] == "v5"

    r2 = _start_run(client, input_modality="plot")
    assert r2.status_code == 200, r2.text
    run_id2 = r2.json()["run_id"]
    assert _await_terminal(client, run_id2)["status"] == "succeeded"
    _await_file(client, run_id2, "meta.json")
    meta2 = json.loads(
        (out / run_id2 / "meta.json").read_text(encoding="utf-8"))
    assert meta2["prompt"] == {"mode": "closed", "version": 8}


@pytest.mark.parametrize("sf_weights", [
    "a,b,c",        # 非数字
    "-1,0.5,0.5",   # 负数权重
    "0.2,0.5",      # 两数串（非三数）
])
def test_start_run_invalid_weight_string_400(client, sf_weights):
    """非法权重串 → 400 detail 含 sf_weights（编排层 catch
    resolve_eval_config 的 ValueError，Review Focus 2：非数字/负数/两数
    串同测）；语义校验失败不占 busy 位——紧随的合法起跑照常受理。"""
    _seed_dataset_and_library(client)
    r = _start_run(client, ranking={"sf_weights": sf_weights})
    assert r.status_code == 400, r.text
    assert "sf_weights" in r.json()["detail"]
    r_ok = _start_run(client)
    assert r_ok.status_code == 200
    assert _await_terminal(client, r_ok.json()["run_id"])["status"] == "succeeded"


def test_start_run_rejects_unknown_config_field(client):
    """四组 extra=forbid：recall 塞未知键 → 422（形状校验先于 400 语义
    校验）。"""
    _seed_dataset_and_library(client)
    r = _start_run(client, recall={"frame_budget": 0, "nope": 1})
    assert r.status_code == 422
    assert "nope" in r.text


def test_config_defaults_endpoint(client):
    """GET config-defaults → v2 键集（闭环策略化 T7）：策略清单/retention/
    rrf_k 取质量档缺省（拍板 9，与起跑解析同源 resolve_eval_config）；
    v1 的 recall_mode/generate_recall 两键随策略清单退役；scorer 组仅
    两键（臂选择键 Phase 5 已退役）；含顶层 strategy——缺省 pipeline；
    enabled=False（D1）；权重为归一化最短十进制串；inner_concurrency
    为片内并发旋钮缺省（锚点池 + confidence 标签池共用，2027-01 全并行
    拍板）。"""
    _seed_dataset_and_library(client)
    r = client.get(f"{_BASE}/config-defaults")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {
        "recall_strategies", "multiplier", "per_dir_cap", "batch_size",
        "frame_budget", "ranking_strategies", "retention", "rrf_k",
        "max_tags", "selection_threshold", "sf_weights", "gate_threshold",
        "enabled", "weights", "variance_tolerance", "fusion_j",
        "relevance_batch", "scorer_evi_weights", "strategy",
        "inner_concurrency"}
    # 打标策略缺省 = 多腿打分（起跑表单的缺省选中项；与实际起跑解析同一个
    # resolve_eval_config）
    assert body["strategy"] == "pipeline"
    assert body["enabled"] is False
    assert body["sf_weights"] == "0.2,0.5,0.3"
    assert body["weights"] == "0.45,0.3,0.25"
    assert body["max_tags"] == 10
    assert body["gate_threshold"] == 0.75
    # scorer 组缺省展示（与起跑解析同源 resolve_eval_config）
    assert body["relevance_batch"] == 10
    assert body["scorer_evi_weights"] == "0.5,0.5,0.0"
    # 片内并发缺省 = settings.closed_inner_concurrency（测试环境 Settings
    # 缺省 4）
    assert body["inner_concurrency"] == 4
    # v2 缺省 = 质量档（拍板 9）
    assert body["recall_strategies"] == [
        {"type": "vector_global", "top_k": 50},
        {"type": "llm_global", "top_k": 50}]
    assert body["ranking_strategies"] == ["relevance_est", "llm_rank"]
    assert body["retention"] == "global"
    assert body["rrf_k"] == 60


def test_run_config_old_run_returns_null(client):
    """GET runs/{id}/config 读侧容错（Review Focus 5）：老 run meta 无
    config 键 / meta 整份缺失 / 截断（非原子写序窗口）/ config 值非 dict
    → {"config": null, "input_modality": null, "llm_model": null}
    （顶层档位/模型名键同口径为 None，闭环策略化 T7 加 llm_model），
    一律不 500。"""
    _seed_dataset_and_library(client)
    out = Path(client.app.state.settings.eval_output_root)
    old = out / "run-old-no-config"
    old.mkdir(parents=True)
    (old / "meta.json").write_text(json.dumps({
        "run_id": "run-old-no-config", "status": "succeeded", "done": 2,
        "total": 2, "dataset": {"id": "emotion"}}), encoding="utf-8")
    r = client.get(f"{_BASE}/runs/run-old-no-config/config")
    assert r.status_code == 200
    assert r.json() == {"config": None, "input_modality": None,
                        "llm_model": None}
    # meta.json 整份缺失（空壳目录）→ null
    (out / "run-empty").mkdir(parents=True)
    assert client.get(f"{_BASE}/runs/run-empty/config").json() == {
        "config": None, "input_modality": None, "llm_model": None}
    # 截断 JSON → null（_read_json_object 同款容错）
    trunc = out / "run-trunc"
    trunc.mkdir(parents=True)
    (trunc / "meta.json").write_text('{"run_id": "run-trunc", "con',
                                     encoding="utf-8")
    assert client.get(f"{_BASE}/runs/run-trunc/config").json() == {
        "config": None, "input_modality": None, "llm_model": None}
    # config 键存在但非 dict → null
    weird = out / "run-weird"
    weird.mkdir(parents=True)
    (weird / "meta.json").write_text(json.dumps(
        {"run_id": "run-weird", "config": ["not", "a", "dict"]}),
        encoding="utf-8")
    assert client.get(f"{_BASE}/runs/run-weird/config").json() == {
        "config": None, "input_modality": None, "llm_model": None}


def test_run_config_path_traversal_404(client):
    """run_id 路径越界守卫（`_run_dir` 既有口径）：`../x` 形态 → 404。"""
    _seed_dataset_and_library(client)
    r = client.get(f"{_BASE}/runs/..%2Fx/config")
    assert r.status_code == 404


# ---------------------------------------------------------------- 打标策略（整库直选对照臂 2026-12-20）
#
# 顶层 strategy 字段三处贯通：POST /runs 起跑请求（直选 2026-12-29 退役，
# 词表仅 pipeline、可省略——省略即多腿打分）、GET config-defaults（缺省
# 值）、GET runs 历史行（历史行 strategy 仍可为 "direct"——旧 run 读侧
# 留痕照读）。


def test_start_run_strategy_direct_rejected(client):
    """strategy="direct" 已退役：词表外 422（请求模型 Literal 不含
    direct），错误明细列出合法值。"""
    _seed_dataset_and_library(client)
    r = _start_run(client, strategy="direct", ranking={"max_tags": 2})
    assert r.status_code == 422, r.text
    assert "pipeline" in r.text and "direct" in r.text


def test_start_run_default_strategy_pipeline(client):
    """不带 strategy 的请求按多腿打分处理（Review Focus 3）。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client).json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    history = client.get(f"{_BASE}/runs").json()
    assert next(h for h in history
                if h["run_id"] == run_id)["strategy"] == "pipeline"


def test_history_old_run_without_strategy_returns_null(client):
    """本字段引入前落盘的 meta：历史行 strategy 为 null（Review Focus 3）。"""
    _seed_dataset_and_library(client)
    out = Path(client.app.state.settings.eval_output_root)
    old = out / "run-old-no-strategy"
    old.mkdir(parents=True)
    (old / "meta.json").write_text(json.dumps({
        "run_id": "run-old-no-strategy", "status": "succeeded", "done": 2,
        "total": 2, "dataset": {"id": "emotion"}}), encoding="utf-8")
    history = client.get(f"{_BASE}/runs").json()
    assert next(h for h in history
                if h["run_id"] == "run-old-no-strategy")["strategy"] is None


def test_start_run_strategy_rejections(client):
    """词表外的值（含已退役的 direct）一律 422——直选起跑校验已随
    2026-12-29 退役删除，词表只剩 pipeline。"""
    _seed_dataset_and_library(client)
    assert _start_run(client, strategy="nope").status_code == 422
    r = _start_run(client, strategy="direct", ranking={"max_tags": 2},
                   confidence={"enabled": True})
    assert r.status_code == 422


def test_history_strategy_null_when_config_lacks_it(client):
    """历史行 strategy 的读侧容错：meta.config 不是字典、是字典但没有
    strategy 键（per-run 配置留痕已有、本字段尚未加入时的 run 形态）、
    或 strategy 值不是字符串（手工改坏的 meta）→ 都为 null，列表不 500。
    input_modality 同一守卫口径。"""
    _seed_dataset_and_library(client)
    out = Path(client.app.state.settings.eval_output_root)
    for run_id, config in (("run-config-not-a-dict", ["not", "a", "dict"]),
                           ("run-config-no-strategy", {"recall": {}}),
                           ("run-config-strategy-not-string",
                            {"strategy": 123,
                             "recall": {"mode": "per_dir"}})):
        (out / run_id).mkdir(parents=True)
        (out / run_id / "meta.json").write_text(json.dumps({
            "run_id": run_id, "status": "succeeded", "done": 2, "total": 2,
            "config": config}), encoding="utf-8")
    r = client.get(f"{_BASE}/runs")
    assert r.status_code == 200, r.text
    strategy_by_id = {h["run_id"]: h["strategy"] for h in r.json()}
    assert strategy_by_id["run-config-not-a-dict"] is None
    assert strategy_by_id["run-config-no-strategy"] is None
    assert strategy_by_id["run-config-strategy-not-string"] is None


# ---------------------------------------------------------------- 失败用例原地重试（eval-retry 2026-12）

def _mark_row_failed(client, base: str, run_id: str, tt: str) -> None:
    """终态 run 的盘上 raw_results 造一个失败行（API 层 retry 用例的
    可重试源——不依赖服务级失败注入）。"""
    run_dir = {
        _BASE: Path(client.app.state.settings.eval_output_root),
        _OPEN: Path(client.app.state.settings.open_eval_output_root),
        _WEBSEARCH: Path(
            client.app.state.settings.websearch_eval_output_root),
    }[base] / run_id
    rows = json.loads((run_dir / "raw_results.json")
                      .read_text(encoding="utf-8"))
    row = next(r for r in rows if r["tt"] == tt)
    row["ok"] = False
    row["error"] = "boom"
    for produced_key in ("produced", "hits", "new_words", "awards",
                         "sources", "evidence", "directories"):
        if produced_key in row:
            row[produced_key] = []
    (run_dir / "raw_results.json").write_text(
        json.dumps(rows, ensure_ascii=False), encoding="utf-8")


def test_retry_route_closed(client):
    """POST /closed/runs/{id}/retry：入场 200（RunState 形，status=
    running），重试救回后全量口径。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client).json()["run_id"]
    _await_terminal(client, run_id)
    _mark_row_failed(client, _BASE, run_id, "tt0000002")
    response = client.post(f"{_BASE}/runs/{run_id}/retry")
    assert response.status_code == 200, response.text
    body = response.json()
    assert {"run_id", "status", "done", "total", "failed",
            "started_at"} <= set(body)
    assert body["status"] == "running" and body["run_id"] == run_id
    final = _await_terminal(client, run_id)
    assert final["status"] == "succeeded"
    assert final["done"] == final["total"] == 2 and final["failed"] == 0
    run_dir = Path(client.app.state.settings.eval_output_root) / run_id
    rows = json.loads((run_dir / "raw_results.json")
                      .read_text(encoding="utf-8"))
    assert len(rows) == 2 and all(r["ok"] for r in rows)
    assert (run_dir / "retries" / "attempt-1" / "raw_results.json").is_file()


def test_retry_route_open(client, monkeypatch):
    """POST /open/runs/{id}/retry：入场 200，重试救回后全量口径。"""
    _seed_open_dataset_and_library(client)
    run_id = _open_start_run(client).json()["run_id"]
    _await_terminal(client, run_id, base=_OPEN)
    _mark_row_failed(client, _OPEN, run_id, "tt0000002")
    from tagplatform.services.eval import open_service

    load_library = open_service.library_from_xlsx

    def during_retry(data):
        with pytest.raises(open_service.RunActiveError):
            client.app.state.open_eval.delete(run_id)
        return load_library(data)

    monkeypatch.setattr(open_service, "library_from_xlsx", during_retry)
    response = client.post(f"{_OPEN}/runs/{run_id}/retry")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "running"
    final = _await_terminal(client, run_id, base=_OPEN)
    assert final["status"] == "succeeded"
    assert final["done"] == final["total"] == 2 and final["failed"] == 0
    run_dir = Path(client.app.state.settings.open_eval_output_root) / run_id
    rows = json.loads((run_dir / "raw_results.json")
                      .read_text(encoding="utf-8"))
    assert len(rows) == 2 and all(r["ok"] for r in rows)
    assert (run_dir / "retries" / "attempt-1" / "raw_results.json").is_file()


def test_retry_route_websearch(client, monkeypatch):
    """POST /websearch/runs/{id}/retry：入场 200，重试救回后全量口径
    （fake producer 保持 patched——retry 的 producer 替换走同工厂）。"""
    _seed_dataset_and_library(client)
    _fake_producer_module(monkeypatch, _CannedWebsearchProducer())
    run_id = _websearch_start_run(client).json()["run_id"]
    _await_terminal(client, run_id, base=_WEBSEARCH)
    _mark_row_failed(client, _WEBSEARCH, run_id, "tt0000002")
    response = client.post(f"{_WEBSEARCH}/runs/{run_id}/retry")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "running"
    final = _await_terminal(client, run_id, base=_WEBSEARCH)
    assert final["status"] == "succeeded"
    assert final["done"] == final["total"] == 2 and final["failed"] == 0


def test_retry_route_busy_409(client, monkeypatch):
    """cap 满含对端 → 409（对齐 rereview 映射；probe 注入占位）。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client).json()["run_id"]
    _await_terminal(client, run_id)
    _mark_row_failed(client, _BASE, run_id, "tt0000002")
    client.app.state.closed_eval.settings.eval_max_active_runs = 1
    client.app.state.closed_eval.busy_probe = lambda: ("run-occupied",)
    response = client.post(f"{_BASE}/runs/{run_id}/retry")
    assert response.status_code == 409, response.text
    assert "已达上限" in response.json()["detail"]
    client.app.state.closed_eval.busy_probe = None
    _await_terminal(client, run_id)  # 已入场的重试收尾


def test_retry_route_guard_400(client):
    """库文件变更 → 400 明细（对齐 rereview 的 EvalValidationError 映射）。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client).json()["run_id"]
    _await_terminal(client, run_id)
    _mark_row_failed(client, _BASE, run_id, "tt0000002")
    xlsx = Path(_library_xlsx_path(client))
    xlsx.write_bytes(xlsx.read_bytes() + b"mutated")
    response = client.post(f"{_BASE}/runs/{run_id}/retry")
    assert response.status_code == 400, response.text
    assert "库文件已变更或缺失" in response.json()["detail"]


def test_retry_route_scene_run_rejected(client):
    """scene run 原地重试显式拒（修复波 M-4）：守卫链最前给出准确文案
    「场景级 run 暂不支持原地重试」——此前守卫链走到 load_gt_file 对四列
    文件报「原评测 gt 不可读」（误导：gt 本身可读，是重试编排不支持场景
    形制）。守卫在锁外守卫段最前，早于指纹校验与任何归档/meta 改写。"""
    _seed_dataset_and_library(client)
    _write_scene_run(client)
    response = client.post(f"{_BASE}/runs/{_SCENE_RUN}/retry")
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "场景级 run 暂不支持原地重试"
    run_dir = Path(client.app.state.settings.eval_output_root) / _SCENE_RUN
    assert not (run_dir / "retries").exists()  # 不留半归档残留


def test_retry_route_direct_run_rejected(client):
    """旧直选 run 原地重试显式拒（direct 2026-12-29 退役）：守卫段与
    场景/角色守卫同区、早于指纹校验——直选 producer 分支已删，重试若
    放行会按多腿打分跑出混合口径结果。meta 手改为 direct 模拟旧 run。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client).json()["run_id"]
    _await_terminal(client, run_id)
    meta_path = (Path(client.app.state.settings.eval_output_root)
                 / run_id / "meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["config"]["strategy"] = "direct"
    meta["status"] = "failed"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False),
                         encoding="utf-8")
    response = client.post(f"{_BASE}/runs/{run_id}/retry")
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "整库直选 run 已退役，不支持原地重试"
    run_dir = Path(client.app.state.settings.eval_output_root) / run_id
    assert not (run_dir / "retries").exists()  # 不留半归档残留


class _GatedLLM:
    """闸门包装（运行时包住 service 现役 llm，不依赖具体 mock 类）：
    gate 关时全部调用阻塞——retry 入场后的读侧观察窗；model 透传
    （retry 的模型身份守卫要读）。"""

    def __init__(self, inner):
        self._inner = inner
        self.gate = threading.Event()
        self.gate.set()
        self.model = getattr(inner, "model", "")

    def complete(self, messages, run_id, json_mode=True):
        self.gate.wait()
        return self._inner.complete(messages, run_id)


def test_retry_readside_fallback_closed(client):
    """归档-读侧窗口（Review Focus 1）：入场后 movies 端点回落 live 播种
    行（200 不 500），closed 报告端点 404（同普通 running run）。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client).json()["run_id"]
    _await_terminal(client, run_id)
    _mark_row_failed(client, _BASE, run_id, "tt0000002")
    gated = _GatedLLM(client.app.state.closed_eval._llm)
    gated.gate.clear()
    client.app.state.closed_eval._llm = gated
    response = client.post(f"{_BASE}/runs/{run_id}/retry")
    assert response.status_code == 200, response.text
    movies = client.get(f"{_BASE}/runs/{run_id}/movies")
    assert movies.status_code == 200, movies.text
    assert [r["tt"] for r in movies.json()["rows"]] == ["tt0000001"]
    report = client.get(f"{_BASE}/runs/{run_id}/report")
    assert report.status_code == 404  # 旧报告已归档（同 running 现状）
    gated.gate.set()
    _await_terminal(client, run_id)


def test_retry_readside_fallback_open(client):
    """open 读侧：入场后报告端点回落 live（200 报告形 dict，含结转片）。"""
    _seed_open_dataset_and_library(client)
    run_id = _open_start_run(client).json()["run_id"]
    _await_terminal(client, run_id, base=_OPEN)
    _mark_row_failed(client, _OPEN, run_id, "tt0000002")
    gated = _GatedLLM(client.app.state.open_eval._llm)
    gated.gate.clear()
    client.app.state.open_eval._llm = gated
    response = client.post(f"{_OPEN}/runs/{run_id}/retry")
    assert response.status_code == 200, response.text
    report = client.get(f"{_OPEN}/runs/{run_id}/report")
    assert report.status_code == 200, report.text
    live = report.json()
    assert isinstance(live, dict) and live["status"] == "running"
    assert [m["tt"] for m in live["movies"]] == ["tt0000001"]
    gated.gate.set()
    _await_terminal(client, run_id, base=_OPEN)


def test_retry_readside_fallback_websearch(client, monkeypatch):
    """websearch 读侧：入场后报告端点回落 live（200 报告形 dict）。"""

    class _GatedCannedProducer(_CannedWebsearchProducer):
        def __init__(self):
            self.gate = threading.Event()
            self.gate.set()

        def produce(self, spec, llm, embedder, trace=None, audit_out=None):
            self.gate.wait()
            return super().produce(spec, llm, embedder, trace=trace,
                                   audit_out=audit_out)

    _seed_dataset_and_library(client)
    producer = _GatedCannedProducer()
    _fake_producer_module(monkeypatch, producer)
    run_id = _websearch_start_run(client).json()["run_id"]
    _await_terminal(client, run_id, base=_WEBSEARCH)
    _mark_row_failed(client, _WEBSEARCH, run_id, "tt0000002")
    producer.gate.clear()
    response = client.post(f"{_WEBSEARCH}/runs/{run_id}/retry")
    assert response.status_code == 200, response.text
    report = client.get(f"{_WEBSEARCH}/runs/{run_id}/report")
    assert report.status_code == 200, report.text
    live = report.json()
    assert isinstance(live, dict)
    assert [m["tt"] for m in live["movies"]] == ["tt0000001"]
    producer.gate.set()
    _await_terminal(client, run_id, base=_WEBSEARCH)


# ---- 闭环策略化 T7：preset10 / library-files / llm_model / defaults v2 ----

def test_start_v2_request_strategies(client):
    """显式策略清单起跑：载荷 strategies/retention/rrf_k 生效并留痕
    （v2 meta）。"""
    _seed_dataset_and_library(client)
    r = _start_run(client,
                   recall={"strategies": [
                       {"type": "vector_global", "top_k": 30},
                       {"type": "llm_global"}]},
                   ranking={"strategies": [{"type": "relevance_est"},
                                           {"type": "llm_rank"}],
                            "retention": "per_dir", "rrf_k": 50})
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    _await_file(client, run_id, "meta.json")
    config = client.get(f"{_BASE}/runs/{run_id}/config").json()["config"]
    assert config["recall"]["strategies"] == [
        {"type": "vector_global", "top_k": 30, "prompt": "default"},
        {"type": "llm_global", "top_k": 50, "prompt": "default"}]
    assert config["ranking"]["strategies"] == [
        {"type": "relevance_est", "input_domain": "gated",
         "criterion": "relevance", "top_k": 20},
        {"type": "llm_rank", "input_domain": "gated",
         "criterion": "relevance", "top_k": 20}]
    assert config["ranking"]["retention"] == "per_dir"
    assert config["ranking"]["rrf_k"] == 50


def test_start_v2_rerank_model_strategy(client, monkeypatch):
    """rerank_model 排序策略端到端：起跑→succeeded；config 留痕
    strategies + rank_rerank_model；/rerank 走注入桩（网关形状）。"""
    from tagplatform.services.generation.closed import rank_strategies
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gw.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setattr(rank_strategies, "_post_rerank",
                        lambda *a: {"results": [
                            {"index": 0, "relevance_score": 0.9}]})
    _seed_dataset_and_library(client)
    r = _start_run(client,
                   ranking={"strategies": [{"type": "relevance_est"},
                                           {"type": "rerank_model"}],
                            "rerank_model": "StubRerank"})
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    _await_file(client, run_id, "meta.json")
    config = client.get(f"{_BASE}/runs/{run_id}/config").json()["config"]
    assert config["ranking"]["strategies"] == [
        {"type": "relevance_est", "input_domain": "gated",
         "criterion": "relevance", "top_k": 20},
        {"type": "rerank_model", "input_domain": "gated",
         "criterion": "relevance", "top_k": 20}]
    assert config["ranking"]["rank_rerank_model"] == "StubRerank"


def test_start_rejects_mount_without_vector(client):
    """交叉校验一（spec §12 定案 1）经 API：挂载粒度 + 纯 LLM 召回 →
    400（resolve 层 ValueError → 编排层 catch）。"""
    _seed_dataset_and_library(client)
    r = _start_run(client, target_scopes=["scene"],
                   recall={"strategies": [{"type": "llm_global"}]})
    assert r.status_code == 400
    assert "挂载级" in r.text


def test_start_rejects_confidence_without_relevance_est(client):
    """交叉校验二（spec §12 定案 3）经 API：置信度开 + 排序无相关性估计 →
    400。"""
    _seed_dataset_and_library(client)
    r = _start_run(client, confidence={"enabled": True},
                   ranking={"strategies": [{"type": "llm_rank"}]})
    assert r.status_code == 400
    assert "不支持置信度计算" in r.text


def test_start_rejects_llm_rank_gated_without_relevance_est(client):
    """交叉校验三（统一腿 2026-12-26）经 API：单独 llm_rank + 缺省 gated
    → 400（缺省回填同罚；提示显式 pool）。"""
    _seed_dataset_and_library(client)
    r = _start_run(client,
                   ranking={"strategies": [{"type": "llm_rank"}]})
    assert r.status_code == 400
    assert "需组合相关性估计" in r.text
    ok = _start_run(client, ranking={"strategies": [
        {"type": "llm_rank", "input_domain": "pool"}]})
    assert ok.status_code == 200, ok.text


def test_start_v2_ranking_fusion_weighted(client):
    """加权融合（2026-12-26）经 API：fusion=weighted 生效并留痕（缺省
    权重表双腿 sf0.9/llm0.1）；显式 weights 同样落 meta。"""
    _seed_dataset_and_library(client)
    r = _start_run(client,
                   ranking={"strategies": [{"type": "relevance_est"},
                                           {"type": "llm_rank"}],
                            "fusion": {"type": "weighted"}})
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    _await_file(client, run_id, "meta.json")
    config = client.get(f"{_BASE}/runs/{run_id}/config").json()["config"]
    assert config["ranking"]["fusion"] == {
        "type": "weighted",
        "weights": {"relevance_est": 0.9, "llm_rank": 0.1}}
    r2 = _start_run(client,
                    ranking={"strategies": [{"type": "relevance_est"},
                                            {"type": "llm_rank"}],
                             "fusion": {"type": "weighted",
                                        "weights": {"relevance_est": 0.7,
                                                    "llm_rank": 0.3}}})
    assert r2.status_code == 200, r2.text
    run_id2 = r2.json()["run_id"]
    assert _await_terminal(client, run_id2)["status"] == "succeeded"
    _await_file(client, run_id2, "meta.json")
    config2 = client.get(f"{_BASE}/runs/{run_id2}/config").json()["config"]
    assert config2["ranking"]["fusion"] == {
        "type": "weighted",
        "weights": {"relevance_est": 0.7, "llm_rank": 0.3}}


def test_start_rejects_weighted_fusion_without_relevance_est(client):
    """交叉校验四（加权融合 2026-12-26）经 API：weighted 无相关性估计 →
    400；权重和≠1 → 400。"""
    _seed_dataset_and_library(client)
    r = _start_run(client,
                   ranking={"strategies": [{"type": "llm_rank",
                                            "input_domain": "pool"}],
                            "fusion": {"type": "weighted"}})
    assert r.status_code == 400
    assert "加权融合需组合相关性估计" in r.text
    r2 = _start_run(client,
                    ranking={"strategies": [{"type": "relevance_est"},
                                            {"type": "llm_rank"}],
                             "fusion": {"type": "weighted",
                                        "weights": {"relevance_est": 0.5,
                                                    "llm_rank": 0.4}}})
    assert r2.status_code == 400
    assert "权重和" in r2.text


def test_library_files_endpoint(client, tmp_path):
    """GET /library-files：列 dataset_root 下顶层 *.xlsx（不递归、排序、
    仅基名）；root 不存在 → 400。"""
    (tmp_path / "lib_b.xlsx").write_bytes(b"x")
    (tmp_path / "lib_a.xlsx").write_bytes(b"x")
    (tmp_path / "notes.txt").write_bytes(b"x")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "nested.xlsx").write_bytes(b"x")
    r = client.get(f"{_BASE}/library-files",
                   params={"dataset_root": str(tmp_path)})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["root"] == str(tmp_path)
    assert body["files"] == ["lib_a.xlsx", "lib_b.xlsx"]
    r = client.get(f"{_BASE}/library-files",
                   params={"dataset_root": str(tmp_path / "nope")})
    assert r.status_code == 400


def test_run_config_response_has_llm_model(client):
    """GET /runs/{id}/config 顶层带 llm_model（meta.llm_model 透出，
    老 run / meta 缺键 → None）。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client).json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    _await_file(client, run_id, "meta.json")
    meta = _await_file(client, run_id, "meta.json").json()
    body = client.get(f"{_BASE}/runs/{run_id}/config").json()
    assert body["llm_model"] == meta.get("llm_model")
