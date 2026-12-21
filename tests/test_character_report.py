"""角色级报告单测（character-closed-eval Task 3）：薄壳身份 + 实例级计分 + 复合键归因钉死。

夹具全部手构（assemble 侧仿 test_scene_report `_movie`/`_prow` 手法——
MovieResult + produced 行带 target_type="character"/target_id=character_id；
读侧手构 raw_results.json 行 dict——不起服务/DB/LLM）。钉死的口径：

1. **实例级计分**——同标签跨角色不去重（t1 在两角色各算各的）、每角色
   P@2 固定分母 2、超产只取前 2（MOUNT_TOP_K 产品口径，用 k=3 诊断格
   观察截断）；
2. **no_output 是测出来的 0 分**——GT 非空产出空的角色四值 0.0 进平均、
   进 valid 不进 invalid；
3. **invalid 单独报**——GT 标签全在 universe 外的角色不进任何平均；
4. **薄壳身份**——assemble/render/write 三壳同一处常量声明：md 标题
   「角色级闭环评测报告」、正文粒度词「角色宏平均/角色直平均」（输出面
   禁「场景」字样）、report.json evaluation_scope="character" +
   sample_accounting["characters"]（内层失败键 failed_characters）、
   metrics.csv section="character"；
5. **复合键归因（Review Focus 3）**——trace 候选按
   (tag_id, target_type, target_id) 过滤：scene 实例的 kept 不掩护
   char 实例的 unrecalled/m_cap，kept_below_k/gate 照常；漏斗计数只数
   本角色候选；kept_below_k / gate / m_cap / unrecalled 四桶 + trace
   缺失 None 全钉（读侧 character_summaries/character_detail）；
6. **基线参照行**——随机 = random_precision_recall 解析期望宏平均
   （random_pool_size 显式池 + 缺省回落 |tag_universe| 两语义，与场景
   同款）；先验 = 角色 GT 全表标签均值降序（并列 tag_id 字典序）每角色
   取全局 Top 2，同管线计分。

断言值全部手算（已用 ranking 原语逐角色验算）进断言。
"""

from __future__ import annotations

import json

import pytest

from tagplatform.schemas.content import ContentJSON
from tagplatform.services.eval.character_report import (
    assemble_character_report,
    character_detail,
    character_summaries,
    render_character_report_md,
    write_character_report,
)
from tagplatform.services.eval.service import MovieResult


# ---------------------------------------------------------------- 夹具

def _movie(tt, produced, *, ok=True, error=None):
    """手构 MovieResult（报告组装单测不需要服务/DB/LLM）。"""
    return MovieResult(tt=tt, title=f"title-{tt}", ok=ok, error=error,
                       produced=produced, elapsed_ms=1)


def _prow(tag_id, sf, character_id):
    """角色 produced 行（八键中角色计分消费的键；target_type/target_id
    必带——角色样本按 (target_type, target_id) 复合键过滤）。"""
    return {"tag_id": tag_id, "tag_name": f"名-{tag_id}", "sf": sf,
            "confidence": 0.5, "evidence_count": 1,
            "target_type": "character", "target_id": character_id}


def _crow(tag_id, sf, target_type, target_id):
    """raw_results 行 produced 条目（读侧夹具——挂载粒度显式，供干扰
    模式造他粒度 scene 行）。"""
    return {"tag_id": tag_id, "tag_name": f"名-{tag_id}", "sf": sf,
            "confidence": 0.5, "evidence_count": 1,
            "target_type": target_type, "target_id": target_id}


def _meta(**extra):
    base = {"status": "succeeded", "done": 1, "total": 1, "failed": 0}
    base.update(extra)
    return base


def _cell(report, theta, k):
    """取（θ, k）格（网格循环 θ 在外 k 在内）。"""
    return next(g for g in report["grid"]
                if g["theta"] == theta and g["k"] == k)


# ------------------------------------------------ 1 截断与跨角色不去重

def test_character_top2_and_cross_character_no_dedup():
    # t1 在 char_001/char_002 各有产出（sf 0.9/0.8）——两角色样本各自
    # 计分，不因同标签去重或串角色（合法多实例）；char_002 造 3 行产出
    # 入样，只取前 2。
    gt = {"tt0000001": {"char_001": {"t1": 1.0},
                        "char_002": {"t1": 1.0, "t3": 1.0}}}
    rows = [_prow("t1", 0.9, "char_001"),
            _prow("t1", 0.8, "char_002"),
            _prow("t2", 0.7, "char_002"),
            _prow("t3", 0.6, "char_002")]  # 第 3 行（按 sf 排在末位）
    report = assemble_character_report([_movie("tt0000001", rows)], gt,
                                       ["t1", "t2", "t3"], thetas=(1.0,),
                                       ks=(2, 3), meta=_meta())
    # k=2：char_001 单行 P@2 = 1/2；char_002 top2 = (t1, t2) 只有 t1
    # 相关 → P@2 = 1/2（若跨角色去重 n_valid 或分母会变）——固定分母 2
    c2 = _cell(report, 1.0, 2)
    assert c2["n_valid"] == 2
    assert c2["precision"] == pytest.approx(0.5)
    # R@2 = (1/1 + 1/2) / 2（char_002 相关集 {t1, t3} 只命中 t1）
    assert c2["recall"] == pytest.approx(0.75)
    # k=3 观察截断：第 3 行 t3@0.6 被截掉——若混入 ranked，
    # P@3 会是 1/2、R@3 会是 1.0
    c3 = _cell(report, 1.0, 3)
    assert c3["precision"] == pytest.approx(1 / 3)   # (1/3 + 1/3) / 2
    assert c3["recall"] == pytest.approx(0.75)       # (1/1 + 1/2) / 2


# ------------------------------------------------ 2 no_output 记 0 分

def test_character_no_output_zero():
    # char_002 有 GT 相关标签但零产出：四值按 0 计入平均（不进 invalid）；
    # char_999 是非 GT 角色的产出行（角色级无过滤、真实存在）——不进指标
    # 只进 ignored_character_instances 核算（spec §4.6 + 裁决，按行计）
    gt = {"tt0000001": {"char_001": {"t1": 1.0},
                        "char_002": {"t1": 1.0}}}
    report = assemble_character_report(
        [_movie("tt0000001", [_prow("t1", 0.9, "char_001"),
                              _prow("t1", 0.5, "char_999")])], gt, ["t1"],
        thetas=(1.0,), ks=(2,), meta=_meta())
    c = _cell(report, 1.0, 2)
    assert c["n_valid"] == 2
    # (1/2 + 0/2)/2、(1.0 + 0.0)/2
    assert c["precision"] == pytest.approx(0.25)
    assert c["recall"] == pytest.approx(0.5)
    assert c["ndcg"] == pytest.approx(0.5)
    assert c["hit_rate"] == pytest.approx(0.5)
    # 核算键随粒度走：外层 "characters"（无 "scenes"）、内层失败键
    # failed_characters + 角色专属 ignored_character_instances（spec §4.6）
    assert report["sample_accounting"]["characters"] == {
        "total": 2, "valid": 2, "invalid": 0, "no_output": 1,
        "failed_characters": 0, "ignored_character_instances": 1}
    assert "scenes" not in report["sample_accounting"]


# ------------------------------------------------ 3 invalid 剔出平均

def test_character_invalid_excluded():
    # char_001 的 GT 标签 t9 全在 universe 外：不进平均（t1 产出行也救
    # 不回——invalid 看的是 GT∩universe，不是产出）
    gt = {"tt0000001": {"char_001": {"t9": 1.0}, "char_002": {"t1": 1.0}}}
    report = assemble_character_report(
        [_movie("tt0000001", [_prow("t1", 0.9, "char_001"),
                              _prow("t1", 0.9, "char_002")])],
        gt, ["t1", "t2"], thetas=(1.0,), ks=(2,), meta=_meta())
    c = _cell(report, 1.0, 2)
    assert c["n_valid"] == 1
    assert c["precision"] == pytest.approx(0.5)   # 只有 char_002：1/2
    assert c["recall"] == pytest.approx(1.0)
    assert report["sample_accounting"]["characters"] == {
        "total": 2, "valid": 1, "invalid": 1, "no_output": 0,
        "failed_characters": 0, "ignored_character_instances": 0}


# ------------------------------------------------ 4 复合键归因干扰（读侧）

def test_character_mount_attribution_interference():
    """Review Focus 3：trace 候选按 (tag_id, target_type, target_id) 复合
    键归因——scene 实例的 kept 不掩护 char 实例的 unrecalled/m_cap；四桶
    （kept_below_k/gate/m_cap/unrecalled）+ trace 缺失 None 全钉。"""
    rows = [
        {
            "tt": "tt0000001", "title": "title-tt0000001", "ok": True,
            "error": None, "elapsed_ms": 1,
            # char_001 六个相关标签（全 ≥θ）：t3/t4 产出进 Top 2、t6 产出
            # 名次 3（kept_below_k）、t5 在册 gate、t2 在册 m_cap、t1 无
            # 本角色候选（unrecalled——scene_001 的 t1 kept 是干扰源）
            "gt": {"char_001": {"t1": 1.0, "t2": 0.8, "t3": 1.0,
                                "t4": 1.0, "t5": 1.0, "t6": 0.8}},
            "produced": [
                _crow("t3", 0.9, "character", "char_001"),
                _crow("t4", 0.8, "character", "char_001"),
                _crow("t6", 0.7, "character", "char_001"),
                # 他粒度干扰实例：同标签 scene kept + 产出行在场
                _crow("t1", 0.95, "scene", "scene_001"),
                _crow("t2", 0.9, "scene", "scene_002"),
            ],
            "trace": {
                "candidates": [
                    {"tag_id": "t3", "target_type": "character",
                     "target_id": "char_001", "outcome": "kept",
                     "applicability": 0.9},
                    {"tag_id": "t4", "target_type": "character",
                     "target_id": "char_001", "outcome": "kept",
                     "applicability": 0.8},
                    {"tag_id": "t6", "target_type": "character",
                     "target_id": "char_001", "outcome": "kept",
                     "applicability": 0.7},
                    {"tag_id": "t5", "target_type": "character",
                     "target_id": "char_001", "outcome": "gate",
                     "applicability": 0.4},
                    {"tag_id": "t2", "target_type": "character",
                     "target_id": "char_001", "outcome": "m_cap",
                     "applicability": 0.8},
                    # 干扰源：同标签 scene 候选 kept（tag 级聚合会把 t1
                    # 判成 kept→None、t2 判成 kept→None，掩盖两桶）
                    {"tag_id": "t1", "target_type": "scene",
                     "target_id": "scene_001", "outcome": "kept",
                     "applicability": 0.95},
                    {"tag_id": "t2", "target_type": "scene",
                     "target_id": "scene_002", "outcome": "kept",
                     "applicability": 0.9},
                ],
                "batches": [], "fabricated": [], "max_tags": 10},
        },
        {
            # trace 缺失片：unproduced 相关标签 lost_at=None（没数据 ≠
            # 没召回），零产出四值 0 分
            "tt": "tt0000002", "title": "title-tt0000002", "ok": True,
            "error": None, "elapsed_ms": 1,
            "gt": {"char_001": {"t1": 1.0}},
            "produced": [],
        },
    ]
    library_ids = {"t1", "t2", "t3", "t4", "t5", "t6"}
    payload = character_summaries(rows, library_ids)
    assert set(payload) == {"theta", "k", "rows"}
    assert (payload["theta"], payload["k"]) == (0.8, 2)
    # 排序同款：失败置顶（无）→ p 升序 → 零产出片在前
    assert [(r["tt"], r["character_id"]) for r in payload["rows"]] == [
        ("tt0000002", "char_001"), ("tt0000001", "char_001")]
    # 干扰不进指标：char_001 挂载产出只数本粒度 3 行（scene 行不入册）；
    # ranked = (t3, t4) 全命中 → P@2=1.0、R@2=2/6、nDCG=1.0（若 scene 行
    # 泄入 ranked，top-2 变 (t1, t2)，nDCG 掉到 ≈0.9226）
    r1 = payload["rows"][1]
    assert (r1["ok"], r1["n_produced"], r1["n_relevant"]) == (True, 3, 6)
    assert r1["p_at_k"] == pytest.approx(1.0)
    assert r1["r_at_k"] == pytest.approx(1 / 3)
    assert r1["ndcg_at_k"] == pytest.approx(1.0)
    assert r1["hit_at_k"] is True
    # 角色名通道未传映射 → None（None≠0「暂无」，spec §5.2 character_name）
    assert r1["character_name"] is None
    # 零产出片：测出来的 0 分（hit False 而非 None）
    r2 = payload["rows"][0]
    assert (r2["n_produced"], r2["n_relevant"]) == (0, 1)
    assert (r2["p_at_k"], r2["r_at_k"], r2["ndcg_at_k"]) == (0.0, 0.0, 0.0)
    assert r2["hit_at_k"] is False
    assert r2["character_name"] is None

    names = {f"t{i}": f"名-t{i}" for i in range(1, 7)}
    detail = character_detail(rows, "tt0000001", "char_001", library_ids,
                              names)
    # top：只有本角色挂载产出（scene 的 t1@0.95/t2@0.9 sf 更高也不入榜）
    assert detail["top"] == [
        {"rank": 1, "tag_id": "t3", "tag_name": "名-t3", "sf": 0.9,
         "gt_score": 1.0, "hit": True, "evidence": []},
        {"rank": 2, "tag_id": "t4", "tag_name": "名-t4", "sf": 0.8,
         "gt_score": 1.0, "hit": True, "evidence": []}]
    # misses 四桶全钉（按 (-gt, tag_id) 序）：t1 unrecalled（scene_001
    # kept 不掩护）、t5 gate、t2 m_cap（scene_002 kept 不掩盖）、
    # t6 kept_below_k（产出名次 3 ≥ k）
    assert detail["misses"] == [
        {"tag_id": "t1", "tag_name": "名-t1", "gt_score": 1.0,
         "lost_at": "unrecalled"},
        {"tag_id": "t5", "tag_name": "名-t5", "gt_score": 1.0,
         "lost_at": "gate"},
        {"tag_id": "t2", "tag_name": "名-t2", "gt_score": 0.8,
         "lost_at": "m_cap"},
        {"tag_id": "t6", "tag_name": "名-t6", "gt_score": 0.8,
         "lost_at": "kept_below_k"}]
    assert detail["out_of_space"] == []
    # trace：复合键过滤后只余本角色 5 候选（scene 干扰行不进漏斗），
    # 漏斗计数对齐过滤子集（max_tags 影片级上下文原样带入）
    assert [c["tag_id"] for c in detail["trace"]["candidates"]] == [
        "t3", "t4", "t6", "t5", "t2"]
    assert detail["trace"]["counts"] == {
        "n_recall": 5, "n_mentioned": 5, "n_kept": 3, "n_gate": 1,
        "n_unmountable": 0, "n_m_cap": 1, "n_fabricated": 0, "n_batches": 0,
        "parse_retries": 0, "max_tags": 10}

    # trace 缺失片：lost_at=None（暂无）+ trace=None（键恒在）
    detail2 = character_detail(rows, "tt0000002", "char_001", library_ids,
                               names)
    assert detail2["misses"] == [
        {"tag_id": "t1", "tag_name": "名-t1", "gt_score": 1.0,
         "lost_at": None}]
    assert detail2["trace"] is None
    assert detail2["character"] is None  # content 未传 → 元信息「暂无」


# ------------------------------------------------ 5 明细五区 + 摘要纪律

def _five_section_rows():
    """五区夹具：char_001（zz 空间外产出 + t3 gate 漏检 + trace 在册）、
    失败片 tt0000002（三表全空 trace=None）。"""
    return [
        {
            "tt": "tt0000001", "title": "title-tt0000001", "ok": True,
            "error": None, "elapsed_ms": 1,
            "gt": {"char_001": {"t1": 1.0, "t2": 0.8, "t3": 0.9},
                   "char_002": {"t1": 1.0}},
            "produced": [
                _crow("zz", 0.99, "character", "char_001"),  # 空间外
                _crow("t2", 0.9, "character", "char_001"),
                _crow("t1", 0.85, "character", "char_001"),
                _crow("t1", 0.8, "character", "char_002"),
            ],
            "trace": {
                "candidates": [
                    {"tag_id": "t3", "target_type": "character",
                     "target_id": "char_001", "outcome": "gate",
                     "applicability": 0.5},
                ],
                "batches": [], "fabricated": [], "max_tags": 6},
        },
        {
            "tt": "tt0000002", "title": "title-tt0000002", "ok": False,
            "error": "RuntimeError: 注入", "elapsed_ms": 1,
            "gt": {"char_001": {"t1": 1.0}},
        },
    ]


def _five_section_content():
    """ContentJSON 手构（detail meta 区从 content.content.characters[]
    提取 name/description）。"""
    return ContentJSON.model_validate({
        "schema_version": "1.0",
        "asset": {"asset_type": "movie", "title": "测试片"},
        "content": {"summary": "剧情摘要", "scenes": [],
                    "characters": [
                        {"character_id": "char_001", "name": "林晓",
                         "description": "表面冷淡内心柔软"},
                        {"character_id": "char_002", "name": "陈默"}]},
        "metadata": {"source": "unit-test", "recognition_status": "done"}})


def test_character_detail_five_sections():
    rows = _five_section_rows()
    content = _five_section_content()
    library_ids = {"t1", "t2", "t3"}
    names = {"t1": "悬疑", "t2": "动作", "t3": "喜剧"}
    detail = character_detail(rows, "tt0000001", "char_001", library_ids,
                              names, content=content)
    # 包层全键：五区 = character meta + top/misses/out_of_space/trace
    assert set(detail) == {"tt", "title", "ok", "error", "elapsed_ms",
                           "theta", "k", "character", "top", "misses",
                           "out_of_space", "trace"}
    assert (detail["tt"], detail["title"], detail["ok"], detail["error"],
            detail["elapsed_ms"], detail["theta"], detail["k"]) == (
        "tt0000001", "title-tt0000001", True, None, 1, 0.8, 2)
    # 区 1 角色元信息：name/description 从 content.content.characters[]
    # 提取（character_id 对齐）；content 缺失 → None（另见干扰用例尾部）
    assert detail["character"] == {"character_id": "char_001",
                                   "name": "林晓",
                                   "description": "表面冷淡内心柔软"}
    # 区 2 top：资格条目 (-sf, tag) 排序前 2——zz@0.99 空间外不入榜；
    # gt 原分/θ 门命中/证据原样
    assert detail["top"] == [
        {"rank": 1, "tag_id": "t2", "tag_name": "名-t2", "sf": 0.9,
         "gt_score": 0.8, "hit": True, "evidence": []},
        {"rank": 2, "tag_id": "t1", "tag_name": "名-t1", "sf": 0.85,
         "gt_score": 1.0, "hit": True, "evidence": []}]
    # 区 3 misses：≥θ 相关 − top2 = {t3}，trace 复合键 outcome=gate
    assert detail["misses"] == [
        {"tag_id": "t3", "tag_name": "喜剧", "gt_score": 0.9,
         "lost_at": "gate"}]
    # 区 4 out_of_space：挂载产出不在计分资格域（zz），(-sf, tag) 序
    assert detail["out_of_space"] == [
        {"tag_id": "zz", "tag_name": "名-zz", "sf": 0.99}]
    # 区 5 trace：本角色过滤候选 + 过滤子集漏斗十键
    assert detail["trace"] == {
        "counts": {"n_recall": 1, "n_mentioned": 1, "n_kept": 0,
                   "n_gate": 1, "n_unmountable": 0, "n_m_cap": 0,
                   "n_fabricated": 0, "n_batches": 0, "parse_retries": 0,
                   "max_tags": 6},
        "candidates": [{"tag_id": "t3", "target_type": "character",
                        "target_id": "char_001", "outcome": "gate",
                        "applicability": 0.5}]}
    # 同片另一角色：meta 提 name-only（description 缺省 None）；trace 在
    # 册但无本角色候选 → 空候选 + 漏斗全 0（trace 不是 None——trace 存在
    # 哪怕空子集也给计数）
    detail2 = character_detail(rows, "tt0000001", "char_002", library_ids,
                               names, content=content)
    assert detail2["character"] == {"character_id": "char_002",
                                    "name": "陈默", "description": None}
    assert detail2["top"] == [
        {"rank": 1, "tag_id": "t1", "tag_name": "名-t1", "sf": 0.8,
         "gt_score": 1.0, "hit": True, "evidence": []}]
    assert detail2["misses"] == []
    assert detail2["trace"] is not None
    assert detail2["trace"]["candidates"] == []
    assert detail2["trace"]["counts"]["n_recall"] == 0
    # 未知 character_id（含他片角色）/未知 tt → None（编排层 404）
    assert character_detail(rows, "tt0000001", "char_999", library_ids,
                            names) is None
    assert character_detail(rows, "tt9999999", "char_001", library_ids,
                            names) is None

    # 失败片：三表全空、error 原样、trace=None（meta 照常——数据集元信息
    # 与 run 成败无关）
    fail = character_detail(rows, "tt0000002", "char_001", library_ids,
                            names, content=content)
    assert fail["ok"] is False and fail["error"] == "RuntimeError: 注入"
    assert fail["character"] == {"character_id": "char_001", "name": "林晓",
                                 "description": "表面冷淡内心柔软"}
    assert fail["top"] == [] and fail["misses"] == []
    assert fail["out_of_space"] == [] and fail["trace"] is None

    # 摘要失败行纪律：指标全 None（None≠0）、n_relevant 照数；角色名通道
    # 传入映射（嵌套 {tt: {character_id: name}}）→ 上屏；映射缺角色 → None
    payload = character_summaries(
        [rows[0]], library_ids,
        character_names={"tt0000001": {"char_001": "林晓"}})
    by_cid = {r["character_id"]: r for r in payload["rows"]}
    assert by_cid["char_001"]["character_name"] == "林晓"
    assert by_cid["char_002"]["character_name"] is None
    payload = character_summaries([rows[1]], library_ids)
    srow = payload["rows"][0]
    assert srow["ok"] is False
    assert (srow["p_at_k"], srow["r_at_k"], srow["ndcg_at_k"],
            srow["hit_at_k"]) == (None, None, None, None)
    assert srow["n_relevant"] == 1 and srow["n_produced"] == 0
    assert srow["character_name"] is None  # 无映射 → None（失败行同样）


# ------------------------------------------------ 6 落盘三件套与薄壳身份

def test_character_md_and_csv_written(tmp_path):
    gt = {"tt0000001": {"char_001": {"t1": 1.0},
                        "char_002": {"t1": 1.0, "t2": 1.0}}}
    results = [_movie("tt0000001", [_prow("t1", 0.9, "char_001"),
                                    _prow("t1", 0.8, "char_002"),
                                    _prow("t2", 0.7, "char_002")])]
    meta = {"status": "succeeded", "done": 1, "total": 1, "failed": 0,
            "llm_model": "mock-1", "embedding_model": "mock",
            "prompt": {"mode": "closed", "version": 7},
            "library": {"version": 7, "n_dirs": 1, "n_tags": 4},
            "dataset": {"id": "character-seed", "gt_sha8": "abcd1234"}}
    report = assemble_character_report(results, gt, ["t1", "t2"],
                                       thetas=(0.8,), ks=(2,), meta=meta)
    assert report["calibre"]["llm_model"] == "mock-1"
    assert report["calibre"]["dataset_id"] == "character-seed"
    assert report["evaluation_scope"] == "character"
    assert report["sample_accounting"]["characters"] == {
        "total": 2, "valid": 2, "invalid": 0, "no_output": 0,
        "failed_characters": 0, "ignored_character_instances": 0}
    cell = _cell(report, 0.8, 2)
    assert cell["n_valid"] == 2
    assert cell["precision"] == pytest.approx(0.75)  # (1/2 + 1)/2
    assert cell["recall"] == pytest.approx(1.0)
    run_dir = tmp_path / "run-x"
    run_dir.mkdir()
    write_character_report(run_dir, report)
    loaded = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    assert loaded["schema"] == 3
    assert loaded["evaluation_scope"] == "character"
    assert isinstance(loaded["grid"][0]["precision_ci"], list)
    assert "scenes" not in loaded["sample_accounting"]
    md = (run_dir / "report.md").read_text(encoding="utf-8")
    assert md == render_character_report_md(report)
    # 薄壳身份：标题 + 正文粒度词（角色宏平均/角色直平均）；输出面禁
    # 「场景」字样（交接清单 1——unit_label 形参化后的措辞）
    assert "角色级闭环评测报告" in md and "样本核算" in md
    assert "角色宏平均" in md and "角色直平均" in md
    assert "场景" not in md
    lines = (run_dir / "metrics.csv").read_text(
        encoding="utf-8").splitlines()
    assert lines[0] == ("section,theta,k,metric,macro,ci_low,ci_high,"
                        "random_baseline")
    csv_rows = [line.split(",") for line in lines[1:]]
    # 1 格 × 4 指标 × (character + prior) = 8 行
    assert len(csv_rows) == 8
    assert {r[0] for r in csv_rows} == {"character", "prior"}
    character_rows = [r for r in csv_rows if r[0] == "character"]
    prior_rows = [r for r in csv_rows if r[0] == "prior"]
    assert {r[3] for r in character_rows} == {"precision", "recall",
                                              "ndcg", "hit_rate"}
    # random_baseline 仅 character 行填解析随机值（nDCG/HitRate 无解析式）
    by_metric = {r[3]: r[7] for r in character_rows}
    assert by_metric["precision"] and by_metric["recall"]
    assert by_metric["ndcg"] == "" and by_metric["hit_rate"] == ""
    assert all(r[7] == "" for r in prior_rows)


# ------------------------------------------------ 7 随机/先验基线

def test_character_baselines_present():
    gt = {"tt0000001": {"char_001": {"t1": 1.0, "t2": 1.0},
                        "char_002": {"t1": 1.0, "t2": 0.5, "t3": 1.0}},
          "tt0000002": {"char_001": {"t1": 1.0}}}
    results = [
        _movie("tt0000001", [_prow("t1", 0.9, "char_001"),
                             _prow("t2", 0.8, "char_001"),
                             _prow("t1", 0.9, "char_002"),
                             _prow("t3", 0.8, "char_002")]),
        _movie("tt0000002", [_prow("t1", 0.9, "char_001")]),
    ]
    report = assemble_character_report(results, gt, ["t1", "t2", "t3"],
                                       thetas=(0.8,), ks=(2,),
                                       random_pool_size=53,
                                       meta=_meta(done=2, total=2))
    grid_pairs = {(g["theta"], g["k"]) for g in report["grid"]}
    assert grid_pairs == {(0.8, 2)}
    random_rows = report["baselines"]["random"]
    prior_rows = report["baselines"]["prior"]
    assert {(r["theta"], r["k"]) for r in random_rows} == grid_pairs
    assert {(r["theta"], r["k"]) for r in prior_rows} == grid_pairs
    # 系统格（手算）：char_001 (t1,t2) P=R=1.0；char_002 (t1,t3)
    # P=R=1.0；tt2 char_001 P=0.5、R=1.0 → P = 5/6、R = 1.0
    cell = _cell(report, 0.8, 2)
    assert cell["n_valid"] == 3
    assert cell["precision"] == pytest.approx(5 / 6)
    assert cell["recall"] == pytest.approx(1.0)
    # 随机行 = random_precision_recall(n=随机抽样池, r=#≥θ, k) 宏平均
    # （抽样池语义同场景：显式池 53 手算——三角色 (r=2)→(2/53, 2/53)、
    # (r=2)→(2/53, 2/53)、(r=1)→(1/53, 2/53)）
    rnd = random_rows[0]
    assert rnd["n_valid"] == 3
    assert rnd["precision"] == pytest.approx((2 / 53 + 2 / 53 + 1 / 53) / 3)
    assert rnd["recall"] == pytest.approx(2 / 53)
    assert rnd["ndcg"] is None and rnd["hit_rate"] is None
    # 缺省（不传 random_pool_size）→ 回落 |tag_universe|：池 3 手算
    # (r=2)→(2/3, 2/3)、(r=2)→(2/3, 2/3)、(r=1)→(1/3, 2/3) → P=R=5/9
    fallback = assemble_character_report(results, gt, ["t1", "t2", "t3"],
                                         thetas=(0.8,), ks=(2,),
                                         meta=_meta(done=2, total=2))
    frnd = fallback["baselines"]["random"][0]
    assert frnd["precision"] == pytest.approx(5 / 9)
    # E[R]=min(k,池)/池 与 r 无关：池 3 ≥ k 2 → 每角色 2/3，宏平均 2/3
    assert frnd["recall"] == pytest.approx(2 / 3)
    # 先验序 = 角色 GT 全表均值降序：t1 = t3 = 1.0（并列字典序 t1<t3）、
    # t2 = 0.75（出现两次仍垫底）→ 每角色 ranked = (t1, t3)。手算：
    # P = (0.5 + 1.0 + 0.5)/3、R = (0.5 + 1.0 + 1.0)/3
    pr = prior_rows[0]
    assert pr["precision"] == pytest.approx(2 / 3)
    assert pr["recall"] == pytest.approx(5 / 6)
    # nDCG 手算：char_001 DCG=1/理想(1+1/log2(3))、char_002/tt2 = 1
    assert pr["ndcg"] == pytest.approx(0.8710490642551528)
    assert pr["hit_rate"] == pytest.approx(1.0)
    # 随机基线与 ranked 无关：系统格、先验格、随机行三处同值
    assert cell["precision_random"] == pytest.approx(rnd["precision"])
    assert pr["precision_random"] == pytest.approx(rnd["precision"])


# ------------------------------------------------ 8 读侧 universe 转传

def test_character_read_side_universe_passthrough():
    """Minor 3（修复波 I-2 同款）：character_summaries/character_detail 加
    universe 转传 `_scoring_space`——子集 run 的抽屉口径对齐写侧
    meta.tag_universe；None 回落批内 gt_space ∩ 库（旧行为）。"""
    row = {
        "tt": "tt0000001", "title": "title-tt0000001", "ok": True,
        "error": None, "elapsed_ms": 1,
        # 批内 gt 键并集 = {t1, t2}；写侧 universe 还含 t9（GT 批外片贡献）
        "gt": {"char_001": {"t1": 1.0, "t2": 0.8}},
        "produced": [
            _crow("t9", 0.95, "character", "char_001"),  # 库内、批内 gt 外
            _crow("t1", 0.9, "character", "char_001"),
            _crow("zz", 0.99, "character", "char_001"),  # 库外恒空间外
        ],
    }
    library_ids = {"t1", "t2", "t9"}
    names = {"t1": "悬疑", "t2": "动作", "t9": "爱情"}
    # 回落（不传 universe）：批内 gt 键 ∩ 库 = {t1, t2}——t9 空间外、
    # t1 独占 top；t2 成漏检（无 trace → lost_at None）
    fb = character_detail([row], "tt0000001", "char_001", library_ids, names)
    assert [e["tag_id"] for e in fb["top"]] == ["t1"]
    assert [e["tag_id"] for e in fb["out_of_space"]] == ["zz", "t9"]
    assert [m["tag_id"] for m in fb["misses"]] == ["t2"]
    # 传 universe（写侧同源域 {t1,t2,t9}）：t9 进资格域 → 入榜（本角色
    # gt 无此标签 → gt_score None 不命中），out_of_space 只余库外 zz
    univ = character_detail([row], "tt0000001", "char_001", library_ids,
                            names, universe=["t1", "t2", "t9"])
    assert [e["tag_id"] for e in univ["top"]] == ["t9", "t1"]
    assert (univ["top"][0]["gt_score"], univ["top"][0]["hit"]) == (None, False)
    assert (univ["top"][1]["gt_score"], univ["top"][1]["hit"]) == (1.0, True)
    assert [e["tag_id"] for e in univ["out_of_space"]] == ["zz"]
    assert [m["tag_id"] for m in univ["misses"]] == ["t2"]
    # 摘要同款：universe 进资格域（t9 占一位）→ nDCG 低于回落口径
    fb_s = character_summaries([row], library_ids)["rows"][0]
    univ_s = character_summaries([row], library_ids,
                                 universe=["t1", "t2", "t9"])["rows"][0]
    assert fb_s["n_produced"] == univ_s["n_produced"] == 3
    assert univ_s["ndcg_at_k"] < fb_s["ndcg_at_k"]
