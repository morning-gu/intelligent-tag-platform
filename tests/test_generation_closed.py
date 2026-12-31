"""模式 A 封闭式标签提取测试：向量召回、输出解析与 ClosedTagProducer。

覆盖契约：
- embed_content_texts：[剧情摘要, 各场景描述] 查询文本列表；
- recall_candidates：向量单通道，每条标签取跨查询最高余弦，按余弦降序
  返回全局 top_k；排除 deprecate / 占位行，范围 dir_ids 生效，空库返回
  []；候选 score 即余弦，供闭环终分使用；
- ClosedTagProducer（Phase 5 起恒走 v5 多腿）：库缺失/空候选 →
  ValueError；dir_asset/dir_online 目录的候选召回后剔除（不进判定、
  不产出，范围内全是来源目录按空候选显式失败）；relevance 全量打分
  → Srel=(score−1)/4 门控（<0.75 丢弃）→ desc/dialogue 证据腿 →
  Sevi=fuse_sevi 归一融合 → Sf = 0.2·Semb + 0.5·Srel + 0.3·Sevi，
  全局选择 max_tags=全局上限 M，Sf 与标签成对绑定（relevance_score）；
  结果是 catalog 行，content scope 直挂（§5.4）。

v4 嵌套契约解析族（parse_closed_output 全族测试与模板契约测试）已随
Phase 5 Task 3 退役删除（2026-12-16）——平契约（parse_unified_output）
的解析测试在 tests/test_closed_scorer.py。
"""

import json
import re

import numpy as np
import pytest
from pydantic import ValidationError
from conftest import MOCK_EMBEDDER, MOCK_LLM
from sqlalchemy.orm import Session

from tagplatform.services.generation import Evidence, GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed import producer as closed_module
from tagplatform.services.generation.closed.producer import ClosedTagProducer
from tagplatform.services.generation.closed.run_config import (
    ClosedRunConfig, from_settings)
from tagplatform.services.generation.trace import (
    ProduceTrace,
    StageUsageLLM,
    TraceCandidate,
)
from tagplatform.services.generation.closed.recall import (
    RecallCandidate, embed_content_texts, per_dir_budgets,
    recall_candidates, recall_candidates_per_dir)
from tagplatform.services.generation.closed.selection import (
    SelectionRow, top_select)
from tagplatform.services.tags.mounting import Mount
from tagplatform.services.generation.closed.generate_recall import (
    _GEN_RETRY_HINT, _extract_terms, _parse_gen_output,
    generate_recall_candidates)
from tagplatform.services.tags.library import (
    DIR_ASSET,
    DIR_ONLINE,
    SCOPE_CONTENT,
    Directory,
    TagDef,
    TagLibrary,
    try_load_library,
)
from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.capabilities.llm.mock import _extract_text
from tagplatform.services.generation.closed.parse import LLMParseError
from tagplatform.settings import Settings
from tests.library_fixture import library_root, write_library
from tagplatform.schemas.content import (Character, CharacterEmotion,
                                         ContentJSON, Highlight, Scene,
                                         TimeRange)

# 两个目录 × 各 3 条：dir_genre（静态）/ dir_mood（动态）
_LIB_TAGS = [
    ("tag_001", "悬疑", "dir_genre", "推理"),
    ("tag_002", "剧情", "dir_genre", "人物关系驱动"),
    ("tag_003", "动作", "dir_genre", "追逐打斗"),
    ("tag_004", "紧张", "dir_mood", "情绪紧绷"),
    ("tag_005", "温馨", "dir_mood", "柔和治愈"),
    ("tag_006", "压抑", "dir_mood", "低沉沉重"),
]


def _seed_library(*, status: dict | None = None,
                  extra: list[dict] | None = None,
                  dirs: list[dict] | None = None,
                  extra_dirs: list[dict] | None = None,
                  extra_tags: list[tuple] | None = None) -> None:
    """写一套干净的两目录库（dir_mood 动态、dir_genre 静态）。

    `dirs` 传入整份目录列表时原样落库（`extra` 仍是追加标签），供
    dir_asset 过滤等需要额外目录类型的用例使用；extra_dirs/extra_tags
    供挂载用例追加 scene/character scope 目录与标签（主目录集保持
    content scope 不变，老用例零改动）。
    """
    status = status or {}
    all_dirs = (_DEFAULT_DIRS if dirs is None else dirs) \
        + list(extra_dirs or [])
    tags = [{"tag_id": tag_id, "dir_id": dir_id, "tag_name": name,
             "tag_type": "val_fixed", "description": desc,
             "status": status.get(tag_id, "active")}
            for tag_id, name, dir_id, desc in _LIB_TAGS]
    tags += [{"tag_id": tag_id, "dir_id": dir_id, "tag_name": name,
              "tag_type": "val_fixed", "description": desc, "status": "active"}
             for tag_id, name, dir_id, desc in extra_tags or []]
    write_library(library_root(), dirs=all_dirs,
                  tags=tags + list(extra or []))


# 两目录默认库：dir_genre（静态）/ dir_mood（动态）
_DEFAULT_DIRS = [
    {"dir_id": "dir_genre", "parent_id": None, "level": 1,
     "dir_name": "主类型", "dir_type": "dir_static",
     "applicable_scope": "content", "description": "故事类型", "aliases": []},
    {"dir_id": "dir_mood", "parent_id": None, "level": 1,
     "dir_name": "情绪基调", "dir_type": "dir_dynamic",
     "applicable_scope": "content",
     "description": "情绪与氛围", "aliases": []},
]

# dir_asset 目录 + 其下两条标签（元数据导入来源，closed 不打分）
_ASSET_DIR = {"dir_id": "dir_actor", "parent_id": None, "level": 1,
              "dir_name": "演员关键词", "dir_type": DIR_ASSET,
              "applicable_scope": "content",
              "description": "联网搜索获取的演员标签", "aliases": []}
_ASSET_TAGS = [
    {"tag_id": "tag_101", "dir_id": "dir_actor", "tag_name": "张三",
     "tag_type": "val_fixed", "description": "主演", "status": "active"},
    {"tag_id": "tag_102", "dir_id": "dir_actor", "tag_name": "李四",
     "tag_type": "val_fixed", "description": "配角", "status": "active"},
]

# dir_online 目录 + 其下两条标签（联网搜索来源，closed 不打分）
_ONLINE_DIR = {"dir_id": "dir_award", "parent_id": None, "level": 1,
               "dir_name": "获奖情况", "dir_type": DIR_ONLINE,
               "applicable_scope": "content",
               "description": "联网搜索产出的奖项标签", "aliases": []}
_ONLINE_TAGS = [
    {"tag_id": "tag_201", "dir_id": "dir_award", "tag_name": "金鸡奖最佳影片",
     "tag_type": "val_fixed", "description": "奖项", "status": "active"},
    {"tag_id": "tag_202", "dir_id": "dir_award", "tag_name": "百花奖最佳导演",
     "tag_type": "val_fixed", "description": "奖项", "status": "active"},
]


def _seed_library_with_asset() -> None:
    """两目录默认库 + 一个 dir_asset 目录（挂两条会被召回的标签）。"""
    _seed_library(dirs=_DEFAULT_DIRS + [dict(_ASSET_DIR)],
                  extra=list(_ASSET_TAGS))


# ---- 候选标签块行解析（tag_block 文本块，非 JSON） ----

# 块内目录行 / 标签行（与 tag_block.render_multi_dir_candidate_block
# 逐字对齐——v5 判定 prompt「# 标签列表」节内的多目录候选块同一行格式）
_BLOCK_DIR_RE = re.compile(r"^目录：(.+)$", re.MULTILINE)
_BLOCK_TAG_RE = re.compile(r"^- tag_id：(\S+) 标签名称：(.+)$", re.MULTILINE)

# 测试库目录名 → dir_id（桩 LLM 靠目录名路由回放表）
_DIR_NAME_IDS = {
    "主类型": "dir_genre",
    "情绪基调": "dir_mood",
    "角色标签": "dir_char",
    "名场面": "dir_scene",
    "演员关键词": "dir_actor",
    "甲目录": "dir_a",
    "乙目录": "dir_b",
    "丁目录": "dir_d",
}

# ---- embed_content_texts ----


def test_embed_content_texts(content_fixture):
    queries = embed_content_texts(content_fixture)
    assert queries[0] == content_fixture.content.summary
    assert queries[1:] == [s.description for s in content_fixture.content.scenes]


# ---- recall_candidates：向量召回 / 全局 top-k / 去重 / 范围 ----


def test_closed_recall_global_top_k_and_dedup():
    _seed_library()
    cats = recall_candidates(try_load_library(), MOCK_EMBEDDER, ["悬疑推理"],
                             top_k=4)
    assert len({c.tag_id for c in cats}) == len(cats) == 4
    # 每条都带目录与挂载粒度（新词归属与 target_type 的依据）
    assert all(c.dir_id and c.scope == "content" for c in cats)


class _FixedRecallEmbedder:
    # name 是 Embedder 协议字段（library 的向量缓存键按它区分模型）——
    # 与其余替身（RecordingEmbedder/_FixedEmbedder 等）同约定
    name = "fixed-recall"
    dim = 2

    def __init__(self, passage_vectors: dict[str, list[float]]):
        self.passage_vectors = passage_vectors

    def embed(self, texts: list[str], *, role: str) -> np.ndarray:
        if role == "passage":
            vectors = [self.passage_vectors[text] for text in texts]
        else:
            vectors = [[1.0, 0.0] for _ in texts]
        return np.asarray(vectors, dtype=np.float32)


def _fixed_recall_library() -> TagLibrary:
    """两目录两标签；tag_revenge 的别名不再参与召回（仅向量通道）。"""
    return TagLibrary(
        [
            Directory("dir_vector", "向量目录"),
            Directory("dir_keyword", "关键词目录"),
        ],
        [
            TagDef("tag_vector", "dir_vector", "悬疑", description="制造谜团"),
            TagDef(
                "tag_revenge",
                "dir_keyword",
                "复仇",
                description="主角追查凶手",
                aliases=("报仇",),
            ),
        ],
    )


def test_closed_recall_ranks_by_highest_cosine():
    embedder = _FixedRecallEmbedder({
        "悬疑。制造谜团": [1.0, 0.0],
        "复仇。主角追查凶手": [0.8, 0.6],
    })
    candidates = recall_candidates(
        _fixed_recall_library(), embedder, ["报仇"], top_k=1)

    assert len(candidates) == 1
    assert candidates[0].tag_id == "tag_vector"
    assert candidates[0].score == pytest.approx(1.0)


def test_closed_recall_takes_max_across_queries():
    embedder = _FixedRecallEmbedder({
        "悬疑。制造谜团": [1.0, 0.0],
        "复仇。主角追查凶手": [0.8, 0.6],
    })
    candidates = recall_candidates(
        _fixed_recall_library(), embedder, ["报仇", "追查凶手"], top_k=2)

    by_tag = {c.tag_id: c.score for c in candidates}
    assert by_tag == pytest.approx({"tag_vector": 1.0, "tag_revenge": 0.8})


def test_closed_recall_empty_library():
    assert recall_candidates(TagLibrary([], []), MOCK_EMBEDDER, ["任何"],
                             top_k=5) == []


def test_closed_recall_excludes_deprecate_and_placeholder():
    _seed_library(status={"tag_001": "deprecate"},
                  extra=[{"tag_id": "tag_bad", "dir_id": "dir_genre",
                          "tag_name": "按 YYYY-MM-DD 填写",
                          "tag_type": "val_fixed", "description": "模板占位",
                          "status": "active"}])
    cats = recall_candidates(try_load_library(), MOCK_EMBEDDER, ["悬疑推理"],
                             top_k=50)
    ids = {c.tag_id for c in cats}
    assert "tag_001" not in ids and "tag_bad" not in ids
    assert "tag_003" in ids  # 其余有效行正常召回


def test_closed_recall_respects_dir_scope():
    _seed_library()
    cats = recall_candidates(try_load_library(), MOCK_EMBEDDER, ["悬疑推理"],
                             dir_ids=["dir_mood"], top_k=50)
    assert cats and {c.dir_id for c in cats} == {"dir_mood"}
    assert all(c.scope == "content" for c in cats)


# ---- recall_candidates_per_dir：分目录预算召回（v10） ----

# 预算用大目录：dir_a 31 条（static）/ dir_b 30 条（dynamic）/ dir_d 29 条
# （λ 边界档：floor(29/30)=0 vs floor(31/30)=1——错一位的公式只在这档露馅）
# / dir_c 空
_BIG_DIR_A = {"dir_id": "dir_a", "parent_id": None, "level": 1,
              "dir_name": "甲目录", "dir_type": "dir_static",
              "applicable_scope": "content", "description": "预算大目录A",
              "aliases": []}
_BIG_DIR_B = {"dir_id": "dir_b", "parent_id": None, "level": 1,
              "dir_name": "乙目录", "dir_type": "dir_dynamic",
              "applicable_scope": "content", "description": "预算大目录B",
              "aliases": []}
_BIG_DIR_D = {"dir_id": "dir_d", "parent_id": None, "level": 1,
              "dir_name": "丁目录", "dir_type": "dir_static",
              "applicable_scope": "content", "description": "预算边界目录",
              "aliases": []}
_EMPTY_DIR_C = {"dir_id": "dir_c", "parent_id": None, "level": 1,
                "dir_name": "丙目录", "dir_type": "dir_static",
                "applicable_scope": "content", "description": "空目录",
                "aliases": []}
_BIG_TAGS = ([(f"tag_a{i:02d}", f"甲{i}", "dir_a", "描述甲")
              for i in range(31)]
             + [(f"tag_b{i:02d}", f"乙{i}", "dir_b", "描述乙")
                for i in range(30)]
             + [(f"tag_d{i:02d}", f"丁{i}", "dir_d", "描述丁")
                for i in range(29)])
_BIG_DIRS = [_BIG_DIR_A, _BIG_DIR_B, _BIG_DIR_D, _EMPTY_DIR_C]


# ---- per_dir_budgets：共享配额器（闭环策略化 2026-12-23 T2） ----

def test_per_dir_budgets_formula():
    """预算公式手算锚：T=K×R、N_R=ceil(T/D)、B_0=max(1,ceil(N_R/G))、
    B_i=B_0+N_i//(λ·G)、C_i=min(G·B_i, T_D, N_i)。"""
    budgets = per_dir_budgets({"A": 100, "B": 10, "C": 5},
                              k=50, multiplier=5, batch=5,
                              lambda_=6, per_dir_cap=50)
    # T=250、N_R=ceil(250/3)=84、B_0=ceil(84/5)=17
    assert budgets["A"] == 50   # B=17+100//30=20 → min(100,50,100)
    assert budgets["B"] == 10   # B=17+10//30=17 → min(85,50,10)
    assert budgets["C"] == 5    # B=17+5//30=17  → min(85,50,5)


def test_per_dir_budgets_edge():
    """k=0 不短路（B_0≥1 保底，选择阶段才输出空）；per_dir_cap=0
    （T_D≤0）→ 全 0；空输入 → 空字典。"""
    budgets = per_dir_budgets({"A": 100, "B": 10, "C": 5},
                              k=0, multiplier=5, batch=5,
                              lambda_=6, per_dir_cap=50)
    # T=0、N_R=0、B_0=max(1,0)=1 → A: B=1+100//30=4 → min(20,50,100)
    assert budgets["A"] == 20
    assert budgets["B"] == 5
    assert budgets["C"] == 5
    assert per_dir_budgets({"A": 100}, k=50, multiplier=5, batch=5,
                           lambda_=6, per_dir_cap=0) == {"A": 0}
    assert per_dir_budgets({}, k=50, multiplier=5, batch=5,
                           lambda_=6, per_dir_cap=50) == {}


def test_recall_per_dir_budget_and_order(session, content_fixture):
    """预算公式 + 目录内 top-C + P 过滤 + 库序输出。

    库：默认两目录（dir_genre/dir_mood 各 3 条）+ dir_a 31 + dir_b 30
    + dir_d 29 + dir_c（空，static/content）+ dir_actor（asset，2 条）。
    k=1, R=5, G=5, λ=6, T_D=50 → T=5，D=5，N_R=1，B_0=1：
    dir_a B=1+31//30=2 → C=10；dir_b B=1+30//30=2 → C=10；dir_d
    B=1+29//30=1 → C=5（**λ 边界档**：29/30 商 0——错一位的公式
    （如 (N_i+1)//(λG)）只在这档露馅，30/31 档两式同值逮不住）；
    dir_genre/dir_mood B=1 → C=3；空目录与 asset 目录不进 P、零候选。
    期望集镜像现算：全局召回（同 embedder 同 tie-break）逐目录截断到
    C_i；库序 = fixture 目录行序（rowid 插入序）。
    """
    _seed_library(dirs=_DEFAULT_DIRS + _BIG_DIRS,
                  extra_dirs=[dict(_ASSET_DIR)], extra=list(_ASSET_TAGS),
                  extra_tags=_BIG_TAGS)
    library = try_load_library()
    queries = embed_content_texts(content_fixture)
    out = recall_candidates_per_dir(
        library, MOCK_EMBEDDER, queries,
        k=1, multiplier=5, batch=5, lambda_=6, per_dir_cap=50)

    # 镜像：全局召回 top_k=99 全量，逐目录取前 C_i（全局序与目录内序共用
    # 同一 (-best, pos) tie-break，子序列即目录内降序前 C_i）
    budgets = {"dir_genre": 3, "dir_mood": 3, "dir_a": 10, "dir_b": 10,
               "dir_d": 5}
    totals = {"dir_genre": 3, "dir_mood": 3, "dir_a": 31, "dir_b": 30,
              "dir_d": 29}
    global_recall = recall_candidates(library, MOCK_EMBEDDER, queries,
                                      top_k=99)
    expected: list[str] = []
    for dir_id in ("dir_genre", "dir_mood", "dir_a", "dir_b", "dir_d"):  # 库序
        members = [c for c in global_recall if c.dir_id == dir_id]
        assert len(members) == totals[dir_id]
        expected.extend(c.tag_id for c in members[:budgets[dir_id]])

    assert [c.tag_id for c in out] == expected
    assert len(out) == 31  # 3 + 3 + 10 + 10 + 5
    # 组内余弦降序（候选 score 即该余弦，Semb 语义不变）
    by_dir: dict[str, list] = {}
    for candidate in out:
        by_dir.setdefault(candidate.dir_id, []).append(candidate)
    for members in by_dir.values():
        scores = [c.score for c in members]
        assert scores == sorted(scores, reverse=True)
    # 空目录与 asset 目录零候选
    assert not any(c.dir_id in ("dir_actor", "dir_c") for c in out)


def test_recall_per_dir_cap_and_zero_cap(session, content_fixture):
    """T_D 截断与字面 0 语义：cap=7 → C_i=min(10,7,N_i)；cap=0 → []。"""
    _seed_library(dirs=_DEFAULT_DIRS + _BIG_DIRS,
                  extra_dirs=[dict(_ASSET_DIR)], extra=list(_ASSET_TAGS),
                  extra_tags=_BIG_TAGS)
    library = try_load_library()
    queries = embed_content_texts(content_fixture)
    out = recall_candidates_per_dir(
        library, MOCK_EMBEDDER, queries,
        k=1, multiplier=5, batch=5, lambda_=6, per_dir_cap=7)
    counts: dict[str, int] = {}
    for candidate in out:
        counts[candidate.dir_id] = counts.get(candidate.dir_id, 0) + 1
    assert counts == {"dir_genre": 3, "dir_mood": 3, "dir_a": 7, "dir_b": 7,
                      "dir_d": 5}

    empty = recall_candidates_per_dir(
        library, MOCK_EMBEDDER, queries,
        k=1, multiplier=5, batch=5, lambda_=6, per_dir_cap=0)
    assert empty == []
    # T_D < 0 同口径（spec：T_D ≤ 0 按字面 min 语义 → C_i=0 → 空列表；
    # 负值曾是 env 拼写错误入口——负停止切片 ranked[:-5] 会静默给出
    # N_i−5 条近全量召回）
    negative = recall_candidates_per_dir(
        library, MOCK_EMBEDDER, queries,
        k=1, multiplier=5, batch=5, lambda_=6, per_dir_cap=-5)
    assert negative == []


def test_recall_per_dir_empty_queries(session, content_fixture):
    """查询全空 → []（不触发嵌入，与 recall_candidates guard 对称）。"""
    _seed_library()
    assert recall_candidates_per_dir(
        try_load_library(), MOCK_EMBEDDER, ["", "  "],
        k=10, multiplier=5, batch=5, lambda_=6, per_dir_cap=50) == []


def test_closed_recall_settings_defaults_and_validation():
    """v10 配置默认值与校验：mode 限 {global, per_dir}，λ ≥ 1 防除零。"""
    settings = Settings()
    assert (settings.closed_recall_mode, settings.closed_recall_multiplier,
            settings.closed_recall_lambda, settings.closed_recall_per_dir_cap,
            settings.closed_selection_threshold) == ("per_dir", 5, 6, 50, 0.5)
    with pytest.raises(ValidationError):
        Settings(closed_recall_mode="bogus")
    with pytest.raises(ValidationError):
        Settings(closed_recall_lambda=0)
    with pytest.raises(ValidationError):
        Settings(closed_recall_per_dir_cap=-1)


def test_closed_selection_invalid_dir_loses_guarantee(session, content_fixture,
                                                       monkeypatch):
    """v10 有效目录保底（v5 语义）：组内最高 Sf ≤ Z 的目录失去保底资格，
    席位让给全局补足的高分条目。

    Z=0.7（测试用值拉开档位）：dir_genre 两条 rel=5/evi=5（Srel=1、
    Sevi=1 → Sf∈[0.8,1.0]）、dir_mood 一条 rel=4/evi=1（Srel=0.75、
    Sevi=0 → Sf=0.2·Semb+0.375≤0.575<0.7）。M=2：mood 无保底资格、
    genre 次高经补足进榜 → genre 组内 Sf 前二。responses 形状 =
    {tag_id: (rel, evi)}（relevance 腿回放 rel、证据腿回放 evi——
    desc/dialogue 同分下 Sevi=(evi−1)/4）。
    """
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r60",
                       policy=GenerationPolicy(max_tags=2),
                       closed_config=ClosedRunConfig(
                           selection_threshold=0.7))
    responses = {
        "tag_001": (5, 5),
        "tag_002": (5, 5),
        "tag_004": (4, 1),
        # 其余候选门控外（Srel=0 < 0.75）
        "tag_003": (1, 1),
        "tag_005": (1, 1),
        "tag_006": (1, 1),
    }
    out = ClosedTagProducer().produce(spec, _ScriptedLLM(responses),
                                      MOCK_EMBEDDER)
    # 前提（镜像现算）：mood 唯一过门条目 Sf < 0.7
    candidates = recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=50)
    semb = {c.tag_id: c.score for c in candidates}

    def _sf(tag_id: str) -> float:
        rel, evi = responses[tag_id]
        return (0.2 * semb[tag_id]
                + 0.5 * (rel - 1) / 4 + 0.3 * (evi - 1) / 4)

    assert _sf("tag_004") < 0.7
    genre_ranked = sorted(("tag_001", "tag_002"), key=_sf, reverse=True)
    # mood 失去保底资格 → 席位由 genre 次高（全局补足）顶替
    assert {t.tag_id for t in out} == set(genre_ranked[:2])
    scores = [t.relevance_score for t in out]
    assert scores == sorted(scores, reverse=True)


def _tags_by_dir(prompt: str) -> dict[str, list[str]]:
    """判定 prompt「# 标签列表」节 → {dir_id: [tag_id, ...]}。

    多目录候选块（render_multi_dir_candidate_block）：目录头行（目录：X）
    分组、其后的 tag 行归属该目录——评分腿单次调用覆盖跨目录候选，预算
    裁剪的可观察面 =「prompt 候选块内的目录分组」。prompt 为
    _extract_text 拼接的全文（system+user——材料渲染方案 Task 5 起候选
    块在 user 末尾，无结束节头）。
    """
    section = prompt.partition("# 标签列表")[2]
    by_dir: dict[str, list[str]] = {}
    current: str | None = None
    for line in section.splitlines():
        dir_match = _BLOCK_DIR_RE.match(line)
        if dir_match:
            current = _DIR_NAME_IDS[dir_match.group(1)]
            by_dir.setdefault(current, [])
            continue
        tag_match = _BLOCK_TAG_RE.match(line)
        if tag_match and current is not None:
            by_dir[current].append(tag_match.group(1))
    return by_dir


def test_closed_produce_per_dir_budget_trims_candidates(session, content_fixture,
                                                         monkeypatch):
    """per_dir 分派：预算裁剪可观察——dir_a 31 条只送余弦前 10 进判定。

    k=1（policy max_tags=1），R=5，G=5，λ=6，T_D=50 → T=5，D=5（含默认
    两目录与 29 条边界目录），N_R=1，B_0=1；dir_a/dir_b B=1+30//30=2 →
    C=10，dir_d B=1+29//30=1 → C=5（λ 边界档），dir_genre/dir_mood B=1 →
    C=3。global 路径会送 31 条全量——可分辨。v5 下 relevance 腿单次调用
    覆盖跨目录候选（缺省 relevance_batch=10 → 31 条切 4 批，批数无
    断言面），裁剪面读
    relevance prompt 候选块的目录分组（证据腿只送过门标签，不作预算
    断言面）。批大小 5 只影响召回批参数（v5 打分批走 relevance_batch）。
    """
    _seed_library(dirs=_DEFAULT_DIRS + _BIG_DIRS,
                  extra_dirs=[dict(_ASSET_DIR)], extra=list(_ASSET_TAGS),
                  extra_tags=_BIG_TAGS)
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_recall_mode="per_dir",
                                         closed_batch_size=5))
    spec = _build_spec(session, content_fixture, run_id="r40",
                       closed_config=ClosedRunConfig(
                           recall_mode="per_dir", batch_size=5),
                       policy=GenerationPolicy(max_tags=1))
    calls: list[str] = []

    class _SpyLLM(MOCK_LLM.__class__):
        def complete(self, messages, run_id, json_mode=True):
            calls.append(_extract_text(messages))
            return super().complete(messages, run_id)

    ClosedTagProducer().produce(spec, _SpyLLM(), MOCK_EMBEDDER)

    budgets = {"dir_genre": 3, "dir_mood": 3, "dir_a": 10, "dir_b": 10,
               "dir_d": 5}
    global_recall = recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=99)
    prompts_by_dir: dict[str, set[str]] = {}
    for prompt in calls:
        # 只取 relevance 腿 prompt（system 角色段无「仅根据」证据腿判别锚）
        if "仅根据" in prompt.partition("评分标准（1-5）：")[0]:
            continue
        for dir_id, member_ids in _tags_by_dir(prompt).items():
            prompts_by_dir.setdefault(dir_id, set()).update(member_ids)
    # 只有 P 内目录进判定候选块（asset 与空目录出局）
    assert set(prompts_by_dir) == set(budgets)
    for dir_id, cap in budgets.items():
        members = [c for c in global_recall if c.dir_id == dir_id]
        assert prompts_by_dir[dir_id] == {c.tag_id for c in members[:cap]}


def test_closed_produce_per_dir_zero_cap_raises(session, content_fixture,
                                                monkeypatch):
    """T_D=0 → 全部 C_i=0 → 候选空 → 沿用「候选标签为空」显式失败。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r41",
                       closed_config=ClosedRunConfig(
                           recall_mode="per_dir",
                           recall_per_dir_cap=0))
    with pytest.raises(ValueError, match="候选标签为空"):
        ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)


class _GenLegAssetEmbedder:
    """生成腿 P 外映射桩：生成词「主演名单」与 asset 标签张三/李四
    余弦 1.0（映射必成），库内其余标签 [0,1]、内容查询 [0.6,0.8]。

    name 独立取值避开其余替身的向量缓存键。"""
    name = "gen-asset"
    dim = 2

    def __init__(self):
        self.passages = {
            **{f"{_name}。{_desc}": [0.0, 1.0]
               for _tid, _name, _dir, _desc in _LIB_TAGS},
            "张三。主演": [1.0, 0.0],
            "李四。配角": [1.0, 0.0],
        }
        self.queries = {
            "影片整体剧情摘要": [0.6, 0.8],
            "两名人物在仓库中发生激烈争执": [0.6, 0.8],
            "主演名单": [1.0, 0.0],
        }

    def embed(self, texts: list[str], *, role: str) -> np.ndarray:
        if role == "passage":
            vectors = [self.passages[text] for text in texts]
        else:
            vectors = [self.queries.get(text, [0.6, 0.8])
                       for text in texts]
        return np.asarray(vectors, dtype=np.float32)


class _JudgmentSpy:
    """包一层生成桩，补记判定 prompt（基类只记 gen_calls）——P 滤网
    断言用。组合而非继承：_GenScriptedLLM 定义在本文件后部，继承会在
    模块加载期解析基类名。"""

    def __init__(self, inner):
        self._inner = inner
        self.judge_calls: list[str] = []

    def complete(self, messages, run_id, json_mode=True):
        prompt = messages[0]["content"]
        if not str(prompt).startswith("## 影片基调标签自由生成"):
            self.judge_calls.append(_extract_text(messages))
        return self._inner.complete(messages, run_id)


def test_closed_produce_per_dir_genleg_outside_p_dropped(
        session, content_fixture, monkeypatch):
    """per_dir P 滤网：生成腿映射到 asset 目录的候选在合并后被剔除——
    不进判定、不出现在任何 prompt、不进 trace 候选册。"""
    _seed_library_with_asset()
    spec = _build_spec(session, content_fixture, run_id="r42",
                       closed_config=ClosedRunConfig(
                           recall_mode="per_dir", batch_size=50,
                           generate_recall=True,
                           generate_recall_count=5,
                           generate_recall_min_cos=0.45))
    embedder = _GenLegAssetEmbedder()
    responses = {
        "tag_001": (5, 5),
        "tag_004": (5, 5),
    }
    llm = _JudgmentSpy(_GenScriptedLLM(responses, gen_terms=["主演名单"],
                                       gen_tone=""))
    trace = ProduceTrace()
    out = ClosedTagProducer().produce(spec, llm, embedder, trace=trace)
    # 生成词确实映射到 asset 标签（前置证明：直调生成腿映射）
    gen_leg, _tone = generate_recall_candidates(
        try_load_library(), embedder, spec,
        _GenScriptedLLM(responses, gen_terms=["主演名单"], gen_tone=""),
        count=5, min_cos=0.45)
    assert {c.tag_id for c in gen_leg} == {"tag_101", "tag_102"}
    # 但 per_dir 模式下 P 滤网把它们剔除：判定 prompt/trace/产出三处全无
    assert llm.judge_calls, "至少一次判定调用应发生"
    for prompt in llm.judge_calls:
        assert "张三" not in prompt and "李四" not in prompt
        assert "演员关键词" not in prompt
    snap = trace.snapshot()
    assert all(c["dir_id"] != "dir_actor"
               for c in snap["candidates"])
    assert all("张三" not in (c.get("tag_name") or "")
               for c in snap["candidates"])
    assert {t.tag_id for t in out} <= {tid for tid, *_ in _LIB_TAGS}
    assert all(t.dir_id != "dir_actor" for t in out)


# ---- ClosedTagProducer：produce 七步流程（召回 → asset 过滤 → 判空 → 分组 → 逐组 LLM → 终分 → 映射） ----


def _build_spec(session: Session, content_fixture, run_id: str,
                policy=None, closed_config: object | None = None,
                eval_scene_ids: frozenset[str] | None = None
                ) -> GenerationSpec:
    """按 runner 职责模拟组装（closed Phase 5 起 builds_prompt=True）。

    spec.prompt_text 恒空串——v5 评分腿在 scorer.py 内自拼 prompt，
    装配层不再渲染 closed 模板（prompts MODES 已清空）；session 仅随
    签名保留。closed_config（run_config 注入用例，2026-12）：None =
    生产链回落形态，非 None 透传 spec（评测链起跑定格快照的等价注入
    形态）。eval_scene_ids（评测过滤，Phase 2c）：None = 不过滤（生产
    链形态），非 None 透传 spec——场景池只打这些 GT 场景。
    """
    library = try_load_library()
    policy = policy or GenerationPolicy()
    return GenerationSpec(
        task_id="t1", asset_id=content_fixture.asset.asset_id,
        content=content_fixture, policy=policy,
        prompt_text="", run_id=run_id, library=library,
        closed_config=closed_config,
        eval_scene_ids=eval_scene_ids,
    )


def _v5_scripted_items(text: str, responses: dict) -> list[dict]:
    """平契约回放：按腿分流取分，逐候选行产出 {tag_id, score, reason}。

    腿判别复刻 MockLLM 模式 D 的锚（system 角色段含「仅根据」→ 证据腿，
    材料渲染方案 Task 5 消息结构）；候选行从「# 标签列表」节解析（多目录
    候选块，行格式与 v4 候选块同款）。responses：{tag_id: (rel, evi)}
    ——relevance 腿回放 rel 分、证据腿回放 evi 分（desc/dialogue 两腿同
    分 → Sevi 期望值 (evi−1)/4 直算）；不在表内的候选回放 (1, 1)（门控
    外——完整性契约要求全量打分，桩恒覆盖 prompt 全部候选行）。reason
    引 scene_001（fixture 唯一场景；score>=3 引真实场景的 mock 镜像
    ——extract_evidence 据此产出证据条目）。
    """
    evidence_leg = "仅根据" in text.partition("评分标准（1-5）：")[0]
    section = text.partition("# 标签列表")[2]
    items = []
    for tag_id, _name in _BLOCK_TAG_RE.findall(section):
        rel, evi = responses.get(tag_id, (1, 1))
        items.append({
            "tag_id": tag_id,
            "score": evi if evidence_leg else rel,
            "reason": f"回放判定理由：{tag_id}（scene_001）",
        })
    return items


class _ScriptedLLM:
    """平契约回放桩（Phase 5：produce 恒走多腿，判定形态唯一）：
    按腿分流回放 responses（{tag_id: (rel, evi)}）。

    relevance 腿回放 rel 分、证据腿（desc/dialogue 同分）回放 evi 分。
    原 v4 按目录组路由的形态（候选块目录行 → dir_id → 组响应）随
    legacy 臂退役——单次调用覆盖跨目录候选，路由键只能是 tag_id。
    判定消息取 _extract_text 全文（材料渲染方案 Task 5 起
    [system, user] 两消息——腿判别锚在 system 角色段）。
    """

    def __init__(self, responses: dict[str, tuple[int, int]]):
        self._responses = responses

    def complete(self, messages, run_id, json_mode=True):
        return LLMResponse(
            content=json.dumps(
                {"tags": _v5_scripted_items(_extract_text(messages),
                                            self._responses)},
                ensure_ascii=False),
            usage={}, raw={}, ok=True)


def test_closed_produce_end_to_end(session, content_fixture):
    """v5 全链端到端（mock 模式 D）：relevance 全量打分（4/5 过门）→
    证据腿 → Sevi=Sf → 全局选择 → ProducedTag 映射。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r2",
                       closed_config=ClosedRunConfig())
    out = ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)
    assert out and all(t.origin == "catalog" and t.tag_id for t in out)
    # mock 哈希分 4/5：Srel∈{0.75,1} 全过门、Sevi∈[0.75,1]（视觉腿默认关
    # → 证据腿 desc/dialogue 各 0.5 权重）
    assert all(t.confidence >= 0.7 for t in out) and len(out) <= 10
    assert all(set(t.evidence_scores) == {"desc", "dialogue"} for t in out)
    assert all(t.applicability_reason for t in out)
    assert any(t.tag_id == "tag_001" for t in out)  # 必选中 run_id（r2）
    # catalog 来源：candidate_* 恒为 None；目录与挂载点来自库（content
    # scope 直挂 §5.4）
    assert all(t.candidate_type is None and t.candidate_description is None
               for t in out)
    assert all(t.dir_id in {"dir_genre", "dir_mood"} for t in out)
    assert all(t.target_type == "content" and t.target_id
               == content_fixture.asset.asset_id for t in out)
    # 不编造目录外标签（v5 全量打分契约结构性排除）
    assert {t.tag_id for t in out} <= {tid for tid, *_ in _LIB_TAGS}


def test_closed_produce_scores_and_selects_globally(session, content_fixture):
    """终分 Sf 全局降序、max_tags=1 时组保底间按 Sf 竞争截断（v5 语义）。

    期望值不手算 mock 余弦：用与 produce 同口径的镜像召回拿 Semb，按
    Sf = 0.2·Semb + 0.5·Srel + 0.3·Sevi 现算（responses 的 (rel, evi)
    确定性；desc/dialogue 同分 → Sevi=(evi−1)/4）。
    """
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r3",
                       policy=GenerationPolicy(max_tags=1),
                       closed_config=ClosedRunConfig())
    responses = {
        # tag_001：rel=3 → Srel=0.5 < 0.75 门控丢弃
        "tag_001": (3, 5),
        "tag_002": (4, 4),  # Srel=0.75、Sevi=0.75
        "tag_003": (5, 2),  # Srel=1.0、Sevi=0.25
        "tag_004": (4, 3),  # Srel=0.75、Sevi=0.5
        "tag_005": (5, 4),  # Srel=1.0、Sevi=0.75
        "tag_006": (1, 1),  # Srel=0 → 门控外
    }

    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER)
    # 镜像召回：与 produce 同参数，拿每个候选的 Semb（mock 确定性）
    candidates = recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=50)
    semb = {c.tag_id: c.score for c in candidates}

    def _sf(tag_id: str) -> float:
        # v5：Srel=(rel−1)/4、Sevi=fuse_sevi(desc/dialogue 各 0.5 →
        # 同分下 (evi−1)/4)
        rel, evi = responses[tag_id]
        return (0.2 * semb[tag_id]
                + 0.5 * (rel - 1) / 4 + 0.3 * (evi - 1) / 4)

    # 门控 Srel≥0.75（rel≥4）：tag_001/tag_006 丢弃；两组各剩
    # tag_002/tag_003 与 tag_004/tag_005，全局 M=1 → 两组保底按 Sf 竞争
    gated = [tid for tid, (rel, _evi) in responses.items() if rel >= 4]
    winner = max(gated, key=_sf)
    assert [t.tag_id for t in out] == [winner]
    assert len(out) == 1
    # Sf 与标签成对（relevance_score）；confidence 为证据腿融合 Sevi
    assert out[0].relevance_score == pytest.approx(_sf(winner))
    assert out[0].confidence == pytest.approx(
        (responses[winner][1] - 1) / 4)
    # Sf 理论值域 [0.375, 1]：过门 Srel≥0.75 保 0.5·0.75
    assert 0.375 <= out[0].relevance_score <= 1.0
    # reason 引 scene_001 → extract_evidence 完整落行（解析契约：
    # scene_id → 场景时间轴展开，description 存整句 reason）
    scene = content_fixture.content.scenes[0]
    assert out[0].evidence == [Evidence(
        scene_id=scene.scene_id,
        start_ms=scene.time_range.start_ms,
        end_ms=scene.time_range.end_ms,
        description=f"回放判定理由：{winner}（scene_001）",
    )]


def test_closed_produce_global_selection_rules(session, content_fixture):
    """全局选择规则：每组保底 1 条 + 剩余按 Sf 降序补足 M−N。"""
    _seed_library()
    # 设计：高分组（dir_genre）3 条全过门控、低分组（dir_mood）只有 1 条
    # 过门控作组代表。M=3：两组代表保底（每组最高分），第三条从剩余 2 条
    # 中取全局 Sf 最高——即使它来自高分组、低分组的组内次高不顶替它。
    spec = _build_spec(session, content_fixture, run_id="r5",
                       policy=GenerationPolicy(max_tags=3),
                       closed_config=ClosedRunConfig())
    responses = {
        "tag_001": (5, 5),  # 全场最高
        "tag_002": (5, 5),  # 与 001 同 (rel, evi)，胜负取决于 Semb——
        #  不做假设，断言从镜像召回现算
        "tag_003": (4, 4),  # 组内垫底
        # 组代表候选 tag_004：rel=4/evi=4，但 dir_mood 只有它过门控，
        #  即使全局 Sf 低于 dir_genre 次高，组保底也必须保它
        "tag_004": (4, 4),
        "tag_005": (3, 5),  # Srel=0.5 → 门控外：丢弃
        "tag_006": (1, 1),  # 门控外
    }
    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER)
    candidates = recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=50)
    semb = {c.tag_id: c.score for c in candidates}

    def _sf(tag_id: str) -> float:
        rel, evi = responses[tag_id]
        return (0.2 * semb[tag_id]
                + 0.5 * (rel - 1) / 4 + 0.3 * (evi - 1) / 4)

    gated = [tid for tid, (rel, _evi) in responses.items() if rel >= 4]
    assert len(out) == 3
    # 低分组代表 tag_004 必在：组保底不受高分组次高挤压
    assert {t.tag_id for t in out} == {"tag_001", "tag_002", "tag_004"}
    # 另外两条 = dir_genre 的组最高与次高（本场景恰为组内 Sf 前二）
    genre_top2 = sorted(
        (tid for tid in ("tag_001", "tag_002", "tag_003") if tid in gated),
        key=_sf, reverse=True)[:2]
    assert {t.tag_id for t in out} == set(genre_top2) | {"tag_004"}
    # 输出整体按 Sf 降序（入库行序 = 相关度降序口径）
    scores = [t.relevance_score for t in out]
    assert scores == sorted(scores, reverse=True)

    for row in out:
        assert row.relevance_score == pytest.approx(_sf(row.tag_id))
        # confidence = 证据腿融合 Sevi（与 Sf 里的 Sevi 项同口径：
        # desc/dialogue 同分 → (evi−1)/4）
        assert row.confidence == pytest.approx(
            (responses[row.tag_id][1] - 1) / 4)


def test_closed_produce_groups_compete_when_exceeding_max(
        session, content_fixture):
    """N>M：组保底间按 Sf 竞争截断，严格不超 M，且不再补入。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r6",
                       policy=GenerationPolicy(max_tags=1),
                       closed_config=ClosedRunConfig())
    responses = {
        "tag_003": (5, 1),
        "tag_004": (5, 5),
        # 其余候选门控外（Srel=0）
        "tag_001": (1, 1),
        "tag_002": (1, 1),
        "tag_005": (1, 1),
        "tag_006": (1, 1),
    }
    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER)
    # tag_004 的 Sf = 0.2·Semb + 0.5 + 0.3 ≥ 0.8；tag_003 的 Sevi=0，
    # Sf 上界 0.2 + 0.5 + 0 = 0.7 < 0.8 → 保底竞争 tag_004 胜出
    assert [t.tag_id for t in out] == ["tag_004"]
    assert len(out) == 1  # 严格 ≤ M


def test_closed_no_candidates_raises(session, content_fixture):
    """空库：召回零候选 → 显式 ValueError（先导库再生成），不调 LLM。"""
    spec = GenerationSpec(task_id="t1", asset_id=content_fixture.asset.asset_id,
                          content=content_fixture, policy=GenerationPolicy(),
                          prompt_text="", run_id="r1",
                          library=TagLibrary([], []))
    with pytest.raises(ValueError, match="候选标签为空"):
        ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)


# 来源目录用例表（dir_asset / dir_online 生产同路径：per_dir 模式 P 滤网
# is_scoring_dir 把非 static/dynamic 目录一并出局，global 模式
# dir_type in (DIR_ASSET, DIR_ONLINE) 单一集合判定，PR #70 同口径——
# v6 增量 2026-12-09 把 online 扩入）：dir_type → (目录字典, 该目录
# 标签列表, 目录 id, 标签名对)
_SOURCE_DIR_CASES = {
    DIR_ASSET: (_ASSET_DIR, _ASSET_TAGS, "dir_actor", ("张三", "李四")),
    DIR_ONLINE: (_ONLINE_DIR, _ONLINE_TAGS, "dir_award",
                 ("金鸡奖最佳影片", "百花奖最佳导演")),
}


@pytest.mark.parametrize("dir_type", [DIR_ASSET, DIR_ONLINE])


def test_closed_produce_skips_source_dir(dir_type, session, content_fixture,
                                         monkeypatch):
    """来源目录的候选召回后剔除：不进判定、不调 LLM 提及、不出现在产出。

    库里三个目录（静态 + 动态 + 来源目录），来源目录挂两条会被召回的
    标签（镜像召回先证明确实召回了它们），produce 后断言：判定 prompt
    的候选块只覆盖非来源目录、没有任何 prompt 提到来源目录或其标签、
    产出里没有来源目录标签（v5 下候选池 P 滤网在打分之前——来源目录
    候选根本不进 relevance 腿）。判定调用 = relevance + 证据腿若干次
    （mock 全量打分全过门），目录覆盖面从各腿 prompt 的候选块目录头读
    （_tags_by_dir）。
    """
    dir_def, dir_tags, dir_id, (name_a, name_b) = _SOURCE_DIR_CASES[dir_type]
    _seed_library(dirs=_DEFAULT_DIRS + [dict(dir_def)],
                  extra=list(dir_tags))

    # 前置：来源目录的两条标签确实在召回范围内（过滤发生在 produce 内）
    spec = _build_spec(session, content_fixture, run_id="r2",
                       closed_config=ClosedRunConfig(batch_size=50))
    library = try_load_library()
    tag_ids = {t["tag_id"] for t in dir_tags}
    recalled = recall_candidates(
        library, MOCK_EMBEDDER, embed_content_texts(content_fixture), top_k=50)
    assert {c.tag_id for c in recalled} >= tag_ids
    source_ids = {c.tag_id for c in recalled if c.dir_id == dir_id}
    assert source_ids == tag_ids

    calls: list[str] = []

    class _SpyLLM(MOCK_LLM.__class__):
        def complete(self, messages, run_id, json_mode=True):
            calls.append(_extract_text(messages))
            return super().complete(messages, run_id)

    out = ClosedTagProducer().produce(spec, _SpyLLM(), MOCK_EMBEDDER)

    # 判定候选块只覆盖非来源目录（静态 + 动态 = 2 目录；v5 单次调用
    # 跨目录，目录语义从候选块目录头读）
    assert calls, "判定调用应发生"
    judgment_dirs: set[str] = set()
    for prompt in calls:
        judgment_dirs |= set(_tags_by_dir(prompt))
    assert judgment_dirs == {"dir_genre", "dir_mood"}
    # 任何 prompt 都不提来源目录与其标签
    for prompt in calls:
        assert dir_id not in prompt
        assert name_a not in prompt and name_b not in prompt
    # 产出不含来源目录标签
    assert {t.tag_id for t in out} <= {tid for tid, *_ in _LIB_TAGS}
    assert all(t.dir_id != dir_id for t in out)


@pytest.mark.parametrize("dir_type", [DIR_ASSET, DIR_ONLINE])


def test_closed_all_source_dir_raises(dir_type, session, content_fixture):
    """范围内全是来源目录：过滤后候选为空 → 复用空候选显式失败。"""
    dir_def, dir_tags, dir_id, _names = _SOURCE_DIR_CASES[dir_type]
    write_library(library_root(), dirs=[dict(dir_def)],
                  tags=list(dir_tags))
    spec = _build_spec(session, content_fixture, run_id="r2",
                       policy=GenerationPolicy(dir_ids=[dir_id]))
    with pytest.raises(ValueError, match="候选标签为空"):
        ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)


def test_closed_without_library_raises(session, content_fixture):
    spec = GenerationSpec(task_id="t1", asset_id=content_fixture.asset.asset_id,
                          content=content_fixture, policy=GenerationPolicy(),
                          prompt_text="", run_id="r1", library=None)
    with pytest.raises(ValueError, match="标签库未就绪"):
        ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)


def _budget_spec(tmp_path, content_fixture, durations_ms=(60_000, 50_000,
                                                          40_000, 30_000),
                closed_config: object | None = None):
    """构造帧预算测试 spec：n 场景（时长各异）+ frames/ 下每场景 5 帧。

    closed_config（run_config 注入用例，2026-12）：None = 生产链回落，
    非 None 透传 spec。
    """
    from tagplatform.schemas.content import Scene, TimeRange
    content = content_fixture.model_copy(deep=True)
    content.content.scenes = [
        Scene(scene_id=f"scene_{i:03d}",
              time_range=TimeRange(start_ms=0, end_ms=duration))
        for i, duration in enumerate(durations_ms, start=1)
    ]
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    for i in range(1, len(durations_ms) + 1):
        for n in range(1, 6):
            (frames_dir / f"scene_{i:03d}_frame_{n}.png").write_bytes(
                f"s{i}f{n}".encode())
    return GenerationSpec(task_id="t", asset_id="a", content=content,
                          policy=GenerationPolicy(), prompt_text="",
                          run_id="r", library=None, asset_dir=tmp_path,
                          closed_config=closed_config)


def test_resolve_frame_parts_budget(tmp_path, content_fixture, monkeypatch):
    """v11 帧预算：>0 = 有帧场景按时长降序取前 N、每场景 1 张中帧。

    2026-12-11 实测：每批全量重发场景帧（15-159 张）与端点退化触发率
    正相关（r≈0.71）；预算把单请求帧数压到 N，砍掉十倍冗余。
    """
    import base64
    spec = _budget_spec(tmp_path, content_fixture)
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_frame_budget=2))
    parts = closed_module._resolve_frame_parts(spec)
    imgs = [p for p in parts if p["type"] == "image_url"]
    labels = [p["text"] for p in parts if p["type"] == "text"]
    assert len(imgs) == 2  # 预算生效
    assert all("第 1/1 张" in t for t in labels)  # 每场景一帧
    # 时长降序前 2 = scene_001(60s)/scene_002(50s)；5 帧取中帧 frame_3
    got = {base64.b64decode(p["image_url"]["url"].split(",", 1)[1])
           for p in imgs}
    assert got == {b"s1f3", b"s2f3"}


def test_resolve_frame_parts_budget_zero_and_legacy(
        tmp_path, content_fixture, monkeypatch):
    """帧预算边界：0 = 纯文本不发帧；负 = 旧 v8 头/中/尾三帧全量。"""
    import base64
    spec = _budget_spec(tmp_path, content_fixture)
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_frame_budget=0))
    assert closed_module._resolve_frame_parts(spec) == []
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_frame_budget=-1))
    parts = closed_module._resolve_frame_parts(spec)
    imgs = [p for p in parts if p["type"] == "image_url"]
    labels = [p["text"] for p in parts if p["type"] == "text"]
    assert len(imgs) == 12  # 4 场景 × 头/中/尾
    assert any("第 1/3 张" in t for t in labels)
    got = {base64.b64decode(p["image_url"]["url"].split(",", 1)[1])
           for p in imgs}
    assert got == {b"s1f1", b"s1f3", b"s1f5", b"s2f1", b"s2f3", b"s2f5",
                   b"s3f1", b"s3f3", b"s3f5", b"s4f1", b"s4f3", b"s4f5"}


def test_resolve_frame_parts_budget_tie_and_frameless(
        tmp_path, content_fixture, monkeypatch):
    """平局稳定排序（同时长取场景序靠前者）+ 无帧目录场景跳过。"""
    import base64
    # scene_001/002 同时长 60s；scene_003 无帧（时长最长 90s 也跳过）
    spec = _budget_spec(tmp_path, content_fixture,
                        durations_ms=(60_000, 60_000, 90_000))
    for n in range(1, 6):
        (tmp_path / "frames" / f"scene_003_frame_{n}.png").unlink()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_frame_budget=1))
    parts = closed_module._resolve_frame_parts(spec)
    imgs = [p for p in parts if p["type"] == "image_url"]
    assert len(imgs) == 1
    got = base64.b64decode(imgs[0]["image_url"]["url"].split(",", 1)[1])
    assert got == b"s1f3"  # 平局 → 场景序靠前的 scene_001


# ---------------------------------------------------------------- 管线追踪（funnel trace）


def _seed_funnel_library() -> None:
    """漏斗全场景单目录库：dir_genre 下挂 tag_001..tag_004 四条候选。

    全漏斗一测需要"同目录 4 条可挂载候选"（组保底胜者 kept、同组次优
    m_cap、rel<4 门控），默认两目录库每目录只有 3 条，凑不出"4 候选
    单批"，故按本文件 write_library 直落模式（如 asset 目录用例）
    单独落库。
    """
    write_library(library_root(), dirs=[dict(_DEFAULT_DIRS[0])],
                  tags=[{"tag_id": f"tag_{i:03d}", "dir_id": "dir_genre",
                         "tag_name": name, "tag_type": "val_fixed",
                         "description": desc, "status": "active"}
                        for i, name, desc in [
                            (1, "悬疑", "推理谜团"),
                            (2, "剧情", "人物关系驱动"),
                            (3, "动作", "追逐打斗"),
                            (4, "紧张", "情绪紧绷"),
                        ]])


def test_produce_trace_full_funnel(session, content_fixture, monkeypatch):
    """单目录 4 候选的 v5 全漏斗：终局枚举恰三类，产出行为不变。

    v5 全量打分契约：relevance 腿覆盖全部候选（"unmentioned" 结构性
    不出现——"scored" 中间态被选择阶段覆盖回填）、编造 id 结构性排除
    （完整性校验：输出 tag_id 集恰等于候选清单）。max_tags=1：tag_001
    （rel=5/evi=5 → Sf∈[0.8,1.0]）胜出 kept；tag_004（rel=5/evi=1 →
    Sf∈[0.5,0.7]）与 tag_003（rel=4 过门）落 m_cap；tag_002（rel=2 →
    Srel=0.25<0.75）门控。批次行 dir_id 是腿标签（"relevance"/"evi_*
    "——trace.py 契约），4 候选 < relevance_batch 单批覆盖。
    """
    _seed_funnel_library()
    spec = _build_spec(session, content_fixture, run_id="r20",
                       policy=GenerationPolicy(max_tags=1),
                       closed_config=ClosedRunConfig())
    responses = {
        "tag_001": (5, 5),   # 全场最高 → kept
        "tag_004": (5, 1),   # 过门但名额被截 → m_cap
        "tag_003": (4, 4),   # 过门垫底 → m_cap
        "tag_002": (2, 2),   # Srel=0.25 → gate
    }
    trace = ProduceTrace()
    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER,
                                      trace=trace)
    snap = trace.snapshot()
    by_id = {c["tag_id"]: c for c in snap["candidates"]}
    assert by_id["tag_001"]["outcome"] == "kept"
    assert by_id["tag_001"]["sf"] is not None and by_id["tag_001"]["applicability"] == 5
    assert by_id["tag_002"]["outcome"] == "gate"      # Srel=0.25 < 0.75
    assert by_id["tag_003"]["outcome"] == "m_cap"     # 过门但没选上
    assert by_id["tag_004"]["outcome"] == "m_cap"     # 过门但没选上
    assert snap["fabricated"] == []          # v5 结构性无编造
    assert {c["outcome"] for c in snap["candidates"]} == {"kept", "m_cap", "gate"}
    assert snap["batches"][0] == {"dir_id": "relevance", "batch": 0,
                                  "n": 4, "parse_retried": False}
    assert snap["max_tags"] == 1
    assert len(out) == 1                              # 行为不变：只出 1 条


def test_produce_trace_none_matches_no_trace(session, content_fixture,
                                             monkeypatch):
    """生产路径零漂移（全局红线，v5 臂同样适用）：传 trace 与不传的两次
    produce 输出全等。

    同一 _ScriptedLLM 双跑：trace=ProduceTrace() 与缺省（None）各跑一次，
    ProducedTag 列表逐项全等（dataclass 结构等值）——采集器必须纯旁观；
    双跑都非空且含门控路径，等值不是"双方恒空"的假绿。
    """
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=50))
    spec = _build_spec(session, content_fixture, run_id="r22",
                       policy=GenerationPolicy(max_tags=5),
                       closed_config=ClosedRunConfig(batch_size=50))
    responses = {
        "tag_001": (5, 5),   # kept
        "tag_002": (2, 2),   # 门控丢弃（采集路径也要走过）
        "tag_004": (4, 1),   # kept（Sf=0.2·Semb+0.375）
    }
    llm = _ScriptedLLM(responses)
    out_with = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER,
                                           trace=ProduceTrace())
    out_without = ClosedTagProducer().produce(spec, llm,
                                              MOCK_EMBEDDER)
    assert out_with == out_without
    assert len(out_with) == 2  # tag_001 + tag_004：等值且非恒空


def test_produce_trace_snapshot_rules():
    """采集器单元语义：resolve 末次为准（整行覆盖）、未注册 id no-op、
    编造清单不去重、未 resolve 的候选快照归一 unmentioned。"""
    t = ProduceTrace()
    t.add_candidates([TraceCandidate(tag_id="a", tag_name="A", dir_id="d",
                                     recall=0.5, batch=0)])
    t.resolve("a", "gate", applicability=3)
    t.resolve("a", "kept", applicability=5, sf=0.9)   # 末次为准
    t.resolve("ghost", "gate")                        # 未注册 no-op
    t.note_fabricated("x"); t.note_fabricated("x")    # 清单不去重
    t.add_candidates([TraceCandidate(tag_id="b", tag_name="B", dir_id="d",
                                     recall=0.4, batch=1)])
    snap = t.snapshot()
    assert snap["candidates"][0]["outcome"] == "kept" and snap["candidates"][0]["sf"] == 0.9
    assert snap["candidates"][0]["applicability"] == 5  # 末次为准覆盖全部字段
    assert snap["candidates"][1]["outcome"] == "unmentioned"  # 未 resolve 归一
    assert snap["fabricated"] == ["x", "x"]


# ---- ICXML 生成召回（generate_recall 加法腿，阶段 2.6 + 2.7 扩展） ----
# 开关默认关：闭合路径与旧实现逐字节一致（(f) 证）；开启后生成腿在
# 向量召回之前执行（terms 映射候选 + tone 并入向量查询），(a) 救回
# 向量腿落榜的 tag_006、(a2) 验证 tone 并入查询后 tag_006 由向量腿
# 自己召回；失败全部降级空列表不抛错（(d)/(e)）；_extract_terms、
# _parse_gen_output 与 _merge_candidates 各自单元测（(b)/(h)/(g)）。


class _GenLegEmbedder:
    """按文本区分 query 向量的 2 维替身（生成腿语义专用）。

    与 _FixedRecallEmbedder 的关键差异：query 向量按文本查表而非
    统一 [1,0]——否则向量腿本身就会召回 tag_006，"生成腿救回"的
    语义不成立。passage 口径与库一致（tag_name。description）：
    tag_006「压抑。低沉沉重」→ [1,0]，其余五条 → [0,1]。内容
    查询（摘要/场景描述）→ [0.6,0.8]，生成词「压抑沉闷」→ [1,0]：
    与 tag_001-005 余弦 0.8、与 tag_006 余弦 0.6——无 tone 时向量
    腿 top_k=2 出 {tag_001,tag_002}（0.8 并列取前二）而 tag_006 落
    榜；tone 查询 [1,0] 并入后 tag_006 跨查询最高余弦 1.0 严格居
    首，由向量腿召回（(a2) 口径）。生成词「压抑沉闷」只与 tag_006
    余弦 1.0，映射回它。name 取独立值避开其余替身的向量缓存键。
    """

    name = "gen-recall"
    dim = 2

    # 生成腿顺路产出的基调概括（阶段 2.7 B 扩展）：_GenScriptedLLM 默认
    # 输出的 tone 句。查询表为其单列向量 [1,0]——并入向量腿后 tag_006
    # 也被向量腿召回（cos 1.0 > 内容查询对它的 0.6），供 (a2) 断言
    # tone 扩展生效。
    _TONE_QUERY = "整体基调压抑沉重，情绪低落的黑暗剧情片"

    def __init__(self):
        self.passages = {**{f"{_name}。{_desc}": [0.0, 1.0]
                            for _tid, _name, _dir, _desc in
                            _LIB_TAGS[:5]},
                        "压抑。低沉沉重": [1.0, 0.0]}
        self.queries = {
            "影片整体剧情摘要": [0.6, 0.8],
            "两名人物在仓库中发生激烈争执": [0.6, 0.8],
            "压抑沉闷": [1.0, 0.0],
            self._TONE_QUERY: [1.0, 0.0],
        }

    def embed(self, texts: list[str], *, role: str) -> np.ndarray:
        if role == "passage":
            vectors = [self.passages[text] for text in texts]
        else:
            vectors = [self.queries.get(text, [0.0, 1.0])
                       for text in texts]
        return np.asarray(vectors, dtype=np.float32)


class _GenScriptedLLM:
    """生成+判定双路由桩：生成 prompt 回固定词表，判定 prompt 走 v5
    平契约回放（_v5_scripted_items 同款——responses 形状与 _ScriptedLLM
    同构：{tag_id: (rel, evi)}）。"""

    def __init__(self, responses: dict[str, tuple[int, int]],
                 gen_terms: list[str] | None = None,
                 gen_tone: str | None = None,
                 raw_output: str | None = None):
        self._responses = responses
        self._gen_terms = gen_terms if gen_terms is not None \
            else ["压抑沉闷"]
        # raw_output 注入原始生成输出（覆盖旧形态纯数组等异常路径）；
        # 缺省按新契约输出 {"terms": [...], "tone": ...}（阶段 2.7）。
        self._gen_tone = gen_tone
        self._raw_output = raw_output
        self.gen_calls: list[str] = []  # 每次生成调用的 prompt 全文

    def complete(self, messages, run_id, json_mode=True):
        prompt = messages[0]["content"]
        if str(prompt).startswith("## 影片基调标签自由生成"):
            self.gen_calls.append(prompt)
            if self._raw_output is not None:
                content = self._raw_output
            else:
                content = json.dumps(
                    {"terms": self._gen_terms,
                     "tone": self._gen_tone
                     if self._gen_tone is not None
                     else _GenLegEmbedder._TONE_QUERY},
                    ensure_ascii=False)
            return LLMResponse(
                content=content,
                usage={}, raw={}, ok=True)
        return LLMResponse(
            content=json.dumps(
                {"tags": _v5_scripted_items(_extract_text(messages),
                                            self._responses)},
                ensure_ascii=False),
            usage={}, raw={}, ok=True)


def _gen_leg_cfg(**overrides) -> ClosedRunConfig:
    """生成腿用例的公共 legacy 配置（与 _gen_leg_settings 同值——v2 起
    producer 走显式 closed_config，settings 回落形态=质量档不再承载
    v1 语义）。字段名 = ClosedRunConfig 键。"""
    values = dict(batch_size=50, generate_recall=True,
                  recall_top_k=2,
                  generate_recall_count=5,
                  generate_recall_min_cos=0.45,
                  recall_mode="global")
    values.update(overrides)
    return ClosedRunConfig(**values)


def _gen_leg_settings(**overrides) -> Settings:
    """生成腿用例的公共 Settings：开关开 + 批大小放大。

    v10 钉 global：生成腿用例的前提普遍是「向量腿 top_k=2 落榜、候选
    只能由生成腿救回」——per_dir 预算召回不受 top_k 控制（G=50 下小库
    全量召回），前提失效。钉回 global 保住用例语义。"""
    values = dict(closed_batch_size=50, closed_generate_recall=True,
                  recall_top_k_per_type=2,
                  closed_generate_recall_count=5,
                  closed_generate_recall_min_cos=0.45,
                  closed_recall_mode="global")
    values.update(overrides)
    return Settings(**values)


def test_generate_leg_rescues_missed_candidate(session, content_fixture,
                                               monkeypatch):
    """(a) 开关开全链：生成腿救回向量腿落榜的 tag_006（tone 空）。

    gen_tone="" 显式空基调：向量腿查询与旧路径一致（无 tone 扩展），
    救回语义只由生成腿映射承担——保持阶段 2.6 用例口径不变。tone
    并入查询的专项验证在 (a2)。
    """
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: _gen_leg_settings())
    spec = _build_spec(session, content_fixture, run_id="r30",
                       closed_config=_gen_leg_cfg())
    embedder = _GenLegEmbedder()

    # 前置证明：向量腿（top_k=2）不含 tag_006——它只能来自生成腿
    vector_leg = recall_candidates(try_load_library(), embedder,
                                   embed_content_texts(content_fixture),
                                   top_k=2)
    assert {c.tag_id for c in vector_leg} == {"tag_001", "tag_002"}

    responses = {
        "tag_001": (5, 5),
        "tag_006": (5, 5),
        # tag_002 由向量腿带入候选池（v5 全量打分必须覆盖）→ 门控外
        "tag_002": (1, 1),
    }
    llm = _GenScriptedLLM(responses, gen_tone="")
    trace = ProduceTrace()
    out = ClosedTagProducer().produce(spec, llm, embedder,
                                       trace=trace)
    # tag_006 被生成腿救回且经判定入册
    assert {t.tag_id for t in out} == {"tag_001", "tag_006"}
    # 生成调用恰一次（无重试）
    assert len(llm.gen_calls) == 1
    snap = trace.snapshot()
    # 生成批先于判定批记入（生成腿先于向量召回执行）
    assert snap["batches"][0] == {"dir_id": "__generate", "batch": 0,
                                  "n": 1, "parse_retried": False}
    # 原始生成输出只经 raw_rows 落盘（新契约 {"terms":..., "tone":...}）
    raw = [r for r in trace.raw_rows() if r["dir_id"] == "__generate"]
    assert len(raw) == 1 and raw[0]["content"] \
        == json.dumps({"terms": ["压抑沉闷"], "tone": ""},
                      ensure_ascii=False)
    # 救回候选入册且终局 kept，recall = 生成腿映射余弦
    by_id = {c["tag_id"]: c for c in snap["candidates"]}
    assert by_id["tag_006"]["outcome"] == "kept"
    assert by_id["tag_006"]["recall"] == pytest.approx(1.0)


def test_generate_leg_tone_extends_vector_queries(session, content_fixture,
                                                 monkeypatch):
    """(a2) 阶段 2.7 B：tone 并入向量腿查询，tag_006 由向量腿自己召回。

    tone 句向量 [1,0] 与 tag_006 余弦 1.0，严格高于内容查询对它的
    0.6：并入后向量腿 top_k=2 变为 {tag_006, tag_001}（tag_006 以
    1.0 居首）——即使生成腿映射全滤（min_cos=2.0 哑火），tag_006
    仍在候选池，证明它来自 tone 扩展的查询而非生成腿。terms 解析
    成功（["压抑沉闷"]）故生成批照记（映射候选全滤），candidates 里
    tag_006 的 recall = 1.0 来自向量腿。
    """
    _seed_library()
    content_fixture.content.scenes = [content_fixture.content.scenes[0]]
    spec = _build_spec(session, content_fixture, run_id="r30",
                       closed_config=_gen_leg_cfg(
                           generate_recall_min_cos=2.0))
    embedder = _GenLegEmbedder()

    # 前置证明：无 tone 的向量腿查询召回不到 tag_006
    vector_leg = recall_candidates(try_load_library(), embedder,
                                   embed_content_texts(content_fixture),
                                   top_k=2)
    assert {c.tag_id for c in vector_leg} == {"tag_001", "tag_002"}

    responses = {
        "tag_001": (5, 5),
        "tag_006": (5, 5),
    }
    # 生成腿默认 tone（_TONE_QUERY）；min_cos=2.0 让生成腿映射空
    llm = _GenScriptedLLM(responses)
    trace = ProduceTrace()
    out = ClosedTagProducer().produce(spec, llm, embedder,
                                       trace=trace)
    assert {t.tag_id for t in out} == {"tag_001", "tag_006"}
    snap = trace.snapshot()
    # terms=["压抑沉闷"] 解析成功但映射全滤 → 生成腿批照记（调用发生过）
    assert snap["batches"][0]["dir_id"] == "__generate"
    # tag_006 的 recall 来自向量腿的 tone 扩展查询（cos 1.0）
    by_id = {c["tag_id"]: c for c in snap["candidates"]}
    assert by_id["tag_006"]["recall"] == pytest.approx(1.0)


def test_extract_terms_element_normalization():
    """(b) 元素层归一：字符串直收 / 对象按键取词 / 坏元素跳过 / 去重保序。"""
    parsed = ["悬念", "  反转  ", {"tag": "黑色幽默"},
              {"name": "诗意"}, {"label": "冷峻"}, {"value": "疏离"},
              {"no_term": "x"}, {"tag": ""}, 42, None, "悬念", ""]
    assert _extract_terms(parsed) == ["悬念", "反转", "黑色幽默",
                                      "诗意", "冷峻", "疏离"]
    assert _extract_terms([]) == []


def test_generate_leg_off_by_default(monkeypatch, session,
                                     content_fixture):
    """(c) 默认关零漂移：min_cos=2.0 全滤下开关开/关两次输出全等。

    生成腿候选取 min_cos=2.0 全滤为空（余弦域 [-1,1]），合并退化为
    拷贝向量腿——两次 produce 输出全等即证明开关开且腿哑火时行为与
    关完全一致（加法腿红线）。MOCK_LLM 对生成 prompt 落 _open_output
    兜底分支（3 个 {"tag": ...} 对象，元素归一后照常映射），天然
    覆盖「真实形态输出经元素归一」路径。
    """
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r42",
                       closed_config=_gen_leg_cfg(
                           generate_recall_min_cos=2.0))
    out_on = ClosedTagProducer().produce(spec, MOCK_LLM,
                                          MOCK_EMBEDDER)
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=50,
                                         recall_top_k_per_type=2,
                                         closed_recall_mode="global"))
    spec2 = _build_spec(
        session, content_fixture, run_id="r42",
        closed_config=ClosedRunConfig(batch_size=50, recall_top_k=2,
                                      recall_mode="global"))
    out_off = ClosedTagProducer().produce(spec2, MOCK_LLM,
                                           MOCK_EMBEDDER)
    assert out_on == out_off and out_on  # 全等且非空（非假绿）


def test_generate_leg_transport_failure_degrades(session, content_fixture,
                                                 monkeypatch):
    """(d) 传输失败降级：一次调用不重试，produce 照常产出，无生成批。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r32",
                       closed_config=_gen_leg_cfg())

    class _FailGenLLM(MOCK_LLM.__class__):
        def complete(self, messages, run_id, json_mode=True):
            if str(messages[0]["content"]).startswith(
                    "## 影片基调标签自由生成"):
                return LLMResponse(content="", usage={}, raw={
                    "error": "模拟传输失败"}, ok=False)
            return super().complete(messages, run_id)

    llm = _FailGenLLM()
    calls: list[str] = []
    orig = llm.complete

    def _spy(messages, run_id):
        calls.append(str(messages[0]["content"]))
        return orig(messages, run_id)

    llm.complete = _spy  # type: ignore[method-assign]
    trace = ProduceTrace()
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER,
                                       trace=trace)
    gen_prompts = [p for p in calls
                   if p.startswith("## 影片基调标签自由生成")]
    assert len(gen_prompts) == 1  # 传输失败不重调
    assert out  # 向量召回照常工作
    # 生成腿 terms 为空 → 不记 __generate 批
    assert all(b["dir_id"] != "__generate"
               for b in trace.snapshot()["batches"])


def test_generate_leg_parse_retry_then_degrade(session, content_fixture,
                                               monkeypatch):
    """(e) 两次不可解析降级：重调一次带纠正提示，仍失败空列表不抛错。"""
    _seed_library()
    # r39：哈希门在候选池中选中 tag_004，保证向量腿输出非空（非假绿）。
    spec = _build_spec(session, content_fixture, run_id="r39",
                       closed_config=_gen_leg_cfg())

    class _BadGenLLM:
        """生成 prompt 恒返回不可解析文本；判定 prompt 走 mock 分流。"""

        def __init__(self):
            self.gen_prompts: list[str] = []

        def complete(self, messages, run_id, json_mode=True):
            prompt = str(messages[0]["content"])
            if prompt.startswith("## 影片基调标签自由生成"):
                self.gen_prompts.append(prompt)
                return LLMResponse(content="抱歉，我无法按该格式输出",
                                   usage={}, raw={}, ok=True)
            return MOCK_LLM.complete(messages, run_id)

    llm = _BadGenLLM()
    trace = ProduceTrace()
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER,
                                       trace=trace)
    assert len(llm.gen_prompts) == 2  # 首次 + 一次格式纠正重调
    assert _GEN_RETRY_HINT in llm.gen_prompts[1]
    assert "上一次输出无法解析" in llm.gen_prompts[1]
    assert llm.gen_prompts[0].startswith("## 影片基调标签自由生成")
    assert out  # 判定批照常产出
    assert all(b["dir_id"] != "__generate"
               for b in trace.snapshot()["batches"])


def test_generate_leg_disabled_by_default(session, content_fixture,
                                           monkeypatch):
    """(f) 默认关：不传 closed_generate_recall 时零生成调用。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r34",
                       closed_config=ClosedRunConfig(batch_size=50))

    class _GenSpyLLM(MOCK_LLM.__class__):
        def __init__(self):
            self.gen_prompts = 0

        def complete(self, messages, run_id, json_mode=True):
            if str(messages[0]["content"]).startswith(
                    "## 影片基调标签自由生成"):
                self.gen_prompts += 1
            return super().complete(messages, run_id)

    llm = _GenSpyLLM()
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    assert out and llm.gen_prompts == 0


def test_merge_candidates_semantics():
    """(g) _merge_candidates 三分支：拷贝 / 追加尾部 / 原位替换取高分。"""
    def _rc(tag_id: str, score: float) -> RecallCandidate:
        return RecallCandidate(
            tag_id=tag_id, tag_name=f"标签{tag_id[-1]}", tag_type="val_fixed",
            description="描述", dir_id="dir_mood", scope="content",
            score=score)

    # 空生成腿：返回向量腿拷贝（新列表对象，元素相等）
    vector_leg = [_rc("tag_001", 0.9), _rc("tag_002", 0.8)]
    merged = closed_module._merge_candidates(vector_leg, [])
    assert merged == vector_leg and merged is not vector_leg
    # 新 tag_id 追加尾部，向量腿序不动
    merged = closed_module._merge_candidates(
        vector_leg, [_rc("tag_006", 0.7)])
    assert [c.tag_id for c in merged] == ["tag_001", "tag_002", "tag_006"]
    # 已有 tag_id：生成分严格更高才原位替换，否则保向量腿行
    merged = closed_module._merge_candidates(
        vector_leg, [_rc("tag_002", 0.95), _rc("tag_001", 0.5)])
    assert [c.tag_id for c in merged] == ["tag_001", "tag_002"]
    assert merged[1].score == 0.95 and merged[0].score == 0.9


def test_generate_recall_candidates_direct(content_fixture):
    """generate_recall_candidates 直调单元：映射、阈值与 count 截断。

    生成词经 embed 嵌入后与库标签对齐：词「压抑沉闷」与 tag_006
    余弦 1.0（过阈值），其余 0.0 全滤；count 截断与 dir_ids 范围
    （dir_ids=["dir_mood"] 时 tag_001/tag_002/tag_003 不入索引）。
    返回值是 (candidates, tone) 二元组（阶段 2.7 扩展）。
    """
    _seed_library()
    library = try_load_library()
    spec = GenerationSpec(
        task_id="t1", asset_id="movie_001", content=content_fixture,
        policy=GenerationPolicy(dir_ids=["dir_mood"]),
        prompt_text="unused", run_id="r35", library=library,
    )
    llm = _GenScriptedLLM({}, gen_terms=["压抑沉闷"], gen_tone="压抑基调")
    out, tone = generate_recall_candidates(
        library, _GenLegEmbedder(), spec, llm, count=5, min_cos=0.45)
    assert [c.tag_id for c in out] == ["tag_006"]
    assert out[0].score == pytest.approx(1.0)
    assert tone == "压抑基调"  # tone 顺路产出（B 扩展契约）
    # count 截断：0 < 1 → 空列表
    out, tone = generate_recall_candidates(
        library, _GenLegEmbedder(), spec, llm, count=0, min_cos=0.45)
    assert out == [] and tone == ""
    # min_cos 高于最高余弦 → 全滤（cos 域 [-1,1]，取 2.0 保证必滤；
    # 0.99 不行——「压抑沉闷」与 tag_006 余弦恰为 1.0，1.0 < 0.99 为假）
    out, tone = generate_recall_candidates(
        library, _GenLegEmbedder(), spec, llm, count=5, min_cos=2.0)
    assert out == [] and tone == "压抑基调"  # 词已产出，tone 照返


def test_parse_gen_output_dual_forms():
    """(h) _parse_gen_output 双形态：新契约对象 / 旧形态纯数组 / 坏输入。"""
    # 新契约：terms 列表 + tone 字符串
    elements, tone = _parse_gen_output(
        '{"terms": ["压抑", "怪诞"], "tone": "整体基调压抑"}')
    assert elements == ["压抑", "怪诞"] and tone == "整体基调压抑"
    # 围栏包裹的新契约
    fenced = "```json\n" + json.dumps(
        {"terms": ["治愈"], "tone": "温暖治愈"}) + "\n```"
    elements, tone = _parse_gen_output(fenced)
    assert elements == ["治愈"] and tone == "温暖治愈"
    # tone 缺失 → 空串；terms 元素层归一不在此做
    elements, tone = _parse_gen_output('{"terms": ["压抑"]}')
    assert elements == ["压抑"] and tone == ""
    # tone 非字符串 → 空串
    elements, tone = _parse_gen_output(
        '{"terms": ["压抑"], "tone": 42}')
    assert elements == ["压抑"] and tone == ""
    # 旧形态纯数组（MockLLM 兜底 / 模型偶发回退）→ 兼容路径
    elements, tone = _parse_gen_output(
        json.dumps(["压抑沉闷", {"tag": "怪诞"}], ensure_ascii=False))
    assert elements == ["压抑沉闷", {"tag": "怪诞"}] and tone == ""
    # 非法 JSON / 非对象非数组 → LLMParseError
    with pytest.raises(LLMParseError):
        _parse_gen_output("抱歉，我无法按该格式输出")
    with pytest.raises(LLMParseError):
        _parse_gen_output('"单个字符串"')
    with pytest.raises(LLMParseError):
        _parse_gen_output('{"a": 1, "b": 2}')  # dict 无列表值


# ---- run_config 注入（2026-12-12 closed-run-config）：spec.closed_config ?? settings 回落 ----


def test_producer_none_config_matches_defaults(session, content_fixture,
                                                monkeypatch):
    """回归锚（生产链红线）：closed_config=None 回落 from_settings——
    v2 起回落形态=质量档（拍板 9，config 级整字段断言）；v1 回落语义的
    产出锚由显式 legacy cfg 承载（数值锚 mirror v5 公式，mock 哈希键
    scorer_rel/scorer_evi|desc/scorer_evi|dialogue）。"""
    from tagplatform.services.generation.closed.run_config import (
        config_for_spec, from_settings as _from_settings)
    _seed_library()
    settings = Settings(closed_recall_mode="global", closed_batch_size=50,
                        closed_selection_threshold=0.6)
    monkeypatch.setattr(closed_module, "get_settings", lambda: settings)
    # 回落同源（config 级）：None → producer._config_for_spec →
    # from_settings(get_settings())（monkeypatch 经 producer 模块绑定生效）
    spec_none = _build_spec(session, content_fixture, run_id="r70",
                            closed_config=None)
    assert closed_module._config_for_spec(spec_none) == _from_settings(
        settings)
    assert closed_module._config_for_spec(spec_none).config_version == 2
    assert closed_module._config_for_spec(
        spec_none).recall_strategies is not None
    # 产出数值锚（legacy 显式 cfg——旧回落语义的承载方式；settings 刻意
    # 非默认：global 召回 + Z=0.6 可分辨误取缺省的回归）
    llm = MOCK_LLM
    out_none = ClosedTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r70",
                    closed_config=ClosedRunConfig(
                        recall_mode="global", batch_size=50,
                        selection_threshold=0.6)),
        llm, MOCK_EMBEDDER)
    assert out_none
    # 数值锚：v5 公式镜像现算（哈希键与 MockLLM 模式 D 同源）
    from tagplatform.capabilities.llm.mock import _score_five_point
    semb = {c.tag_id: c.score for c in recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=50)}
    for row in out_none:
        s_rel = (_score_five_point(f"scorer_rel|r70|{row.tag_id}") - 1) / 4
        s_desc = (_score_five_point(
            f"scorer_evi|desc|r70|{row.tag_id}") - 1) / 4
        s_dlg = (_score_five_point(
            f"scorer_evi|dialogue|r70|{row.tag_id}") - 1) / 4
        sevi = 0.5 * s_desc + 0.5 * s_dlg
        assert row.confidence == pytest.approx(sevi)
        assert row.relevance_score == pytest.approx(
            0.2 * semb[row.tag_id] + 0.5 * s_rel + 0.3 * sevi)


def test_gate_threshold_changes_drop(session, content_fixture, monkeypatch):
    """门控阈值 per-run 可配（v5 Srel 尺度）：gate_threshold=0.25 时
    rel=2（Srel=(2−1)/4=0.25 不小于阈值，边界含端点）的判定进入输出；
    默认 0.75（等价 rel<4）下同一判定被门控丢弃。

    两臂其余配置同值（ClosedRunConfig 数据类缺省 = Settings 缺省），差异
    只能来自 gate_threshold。
    """
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings", lambda: Settings())
    responses = {
        "tag_001": (2, 5),
        "tag_002": (5, 4),
        # 其余候选门控外（两臂同判）
        "tag_003": (1, 1),
        "tag_004": (1, 1),
        "tag_005": (1, 1),
        "tag_006": (1, 1),
    }
    llm = _ScriptedLLM(responses)
    # 对照臂：默认门控 0.75 → rel=2 整条丢弃（只出 rel=5 的 tag_002）
    out_default = ClosedTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r71",
                    closed_config=ClosedRunConfig()), llm,
        MOCK_EMBEDDER)
    assert {t.tag_id for t in out_default} == {"tag_002"}
    # 低阈值臂：Srel=0.25 不小于 0.25 → tag_001 放行（M=10 富余，rest
    # 补足必入选）
    out_low = ClosedTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r71",
                    closed_config=ClosedRunConfig(gate_threshold=0.25)),
        llm, MOCK_EMBEDDER)
    assert {t.tag_id for t in out_low} == {"tag_001", "tag_002"}


class _SembPinnedEmbedder:
    """钉死 Semb 的 2 维替身：passage 向量按文本查表（tag_001→1.0、
    tag_002→0.3、其余→0），query 恒 [1,0]——sf 权重用例的分值可控前提。

    name 独立取值避开其余替身的向量缓存键。"""

    name = "semb-pinned"
    dim = 2

    _PASSAGES = {
        "悬疑。推理": [1.0, 0.0],
        "剧情。人物关系驱动": [0.3, 0.9539392014169457],
    }

    def embed(self, texts: list[str], *, role: str) -> np.ndarray:
        if role == "passage":
            vectors = [self._PASSAGES.get(text, [0.0, 1.0])
                       for text in texts]
        else:
            vectors = [[1.0, 0.0] for _ in texts]
        return np.asarray(vectors, dtype=np.float32)


def test_sf_weights_change_ranking(session, content_fixture, monkeypatch):
    """Sf 三权重 per-run 可配：极端 (0.9, 0.05, 0.05) 翻转输出 sf 序。

    Semb 钉死（_SembPinnedEmbedder）：tag_001=1.0、tag_002=0.3；判定
    rel/evi 互补设计——默认 (0.2,0.5,0.3) 下 rel/evi 满分的 tag_002
    （sf=0.86 对 0.575）居首；极端权重下 Semb 满分的 tag_001（sf=0.9375
    对 0.37）反超。两臂其余配置同值，胜负差异只能来自权重。
    """
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings", lambda: Settings())
    embedder = _SembPinnedEmbedder()
    responses = {
        # tag_001：rel=4/evi 全 1 → Srel=0.75、Sevi=0（默认
        # sf=0.2+0.375=0.575；极端 sf=0.9+0.0375=0.9375）
        "tag_001": (4, 1),
        # tag_002：rel=5/evi 全 5 → Srel=1.0、Sevi=1.0（默认
        # sf=0.06+0.5+0.3=0.86；极端 sf=0.27+0.05+0.05=0.37）
        "tag_002": (5, 5),
        # 其余候选门控外
        "tag_003": (1, 1),
        "tag_004": (1, 1),
        "tag_005": (1, 1),
        "tag_006": (1, 1),
    }
    llm = _ScriptedLLM(responses)
    out_default = ClosedTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r72",
                    closed_config=ClosedRunConfig()), llm,
        embedder)
    out_extreme = ClosedTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r72",
                    closed_config=ClosedRunConfig(
                        sf_weights=(0.9, 0.05, 0.05))),
        llm, embedder)
    assert [t.tag_id for t in out_default] == ["tag_002", "tag_001"]
    assert [t.tag_id for t in out_extreme] == ["tag_001", "tag_002"]
    # 极端权重 sf 数值镜像现算（证明权重真入了终分公式，非序的偶得）
    by_tag = {t.tag_id: t for t in out_extreme}
    assert by_tag["tag_001"].relevance_score == pytest.approx(
        0.9 * 1.0 + 0.05 * 0.75)
    assert by_tag["tag_002"].relevance_score == pytest.approx(
        0.9 * 0.3 + 0.05 * 1.0 + 0.05 * 1.0)


def test_frame_budget_from_config(tmp_path, content_fixture, monkeypatch):
    """帧预算读 spec.closed_config：frame_budget=0 → 纯文本臂（空 parts）。

    settings 同拍钉 10（帧目录 4 场景×5 帧全量可发）：若仍读 settings 会
    返回非空 parts——配置快照对 settings 的优先级（起跑定格语义）由此
    可分辨。
    """
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_frame_budget=10))
    spec = _budget_spec(tmp_path, content_fixture,
                        closed_config=ClosedRunConfig(frame_budget=0))
    assert closed_module._resolve_frame_parts(spec) == []


# ---- closed scorer v5（Phase 5 起唯一路径）：produce 端到端集成 ----
# 漏斗口径（拍板 1 全量打分）：v5 trace 终局只有 gate/kept/m_cap——
# relevance 腿覆盖全部候选（"scored" 中间态被选择阶段覆盖回填），
# "unmentioned" 结构性不出现；legacy 臂 2026-12-16 Phase 5 退役。


def _v5_cfg(**overrides) -> ClosedRunConfig:
    """v5 评测 partial 同款形态（Phase 5 起无臂选择键——scorer 字段已
    随 Task 4 删除，ClosedRunConfig 缺省即 v5 路径）。"""
    return ClosedRunConfig(**overrides)


# 8 候选池：默认两目录 6 条 + 追加 2 条（每目录 4 条，per_dir 预算
# C_i=min(25,50,4)=4 全量召回——候选池恰 8 条的确定性前提）
_V5_EXTRA_TAGS = [
    ("tag_007", "冷峻", "dir_genre", "克制疏离的影像气质"),
    ("tag_008", "治愈", "dir_mood", "温暖抚慰的情绪基调"),
]


def _produce_v5_with_mock(session, content_fixture, n_candidates=8,
                          cfg=None, *, llm=None, policy=None, trace=None,
                          run_id="rg83", extra_dirs=None, extra_tags=None,
                          eval_scene_ids=None):
    """v5 臂端到端 mock 链路（沿用本文件既有 _seed_library/_build_spec/
    MOCK_LLM/MOCK_EMBEDDER 夹具）。

    run_id 缺省 "rg83"：8 候选 relevance 哈希分全 4——默认门 0.75 下全
    过（Srel=0.75 不小于阈值）、gate_threshold=1.0 下全弃（0.75<1.0），
    两个方向的断言都可控。需 4/5 分值混合的漏斗用例显式传 run_id="rv5"。
    n_candidates 只向上追加（基线 6 条，<6 时按 6 计）；extra_dirs/
    extra_tags 透传 _seed_library（scope/目录类型扩展用例）；
    eval_scene_ids 透传 _build_spec（场景池过滤用例，Phase 2c）。
    """
    _seed_library(extra_tags=_V5_EXTRA_TAGS[:max(0, n_candidates - 6)]
                  + list(extra_tags or []),
                  extra_dirs=extra_dirs)
    spec = _build_spec(session, content_fixture, run_id=run_id,
                       policy=policy,
                       closed_config=cfg if cfg is not None else _v5_cfg(),
                       eval_scene_ids=eval_scene_ids)
    return ClosedTagProducer().produce(
        spec, llm if llm is not None else MOCK_LLM, MOCK_EMBEDDER,
        trace=trace)


class _CallLogLLM:
    """记录每次调用 prompt 全文的 LLM 包装（腿级调用面断言；全文 =
    _extract_text 拼接——评分腿消息是 [system, user] 两消息）。"""

    def __init__(self, inner):
        self._inner = inner
        self.prompts: list[str] = []

    def complete(self, messages, run_id, json_mode=True):
        self.prompts.append(_extract_text(messages))
        return self._inner.complete(messages, run_id)


def _produce_v5_trace_with_mock(session, content_fixture) -> dict:
    """v5 全漏斗 trace 快照：gate/kept/m_cap 三类终局齐备。

    run_id="rv5"（8 候选 relevance 分 4/5 各半）+ gate 0.8：4 分者全弃
    （gate）、5 分者 4 条过门，M=2 两目录保底占满 → 2 kept + 2 m_cap。
    """
    trace = ProduceTrace()
    _produce_v5_with_mock(session, content_fixture,
                          cfg=_v5_cfg(gate_threshold=0.8),
                          policy=GenerationPolicy(max_tags=2),
                          trace=trace, run_id="rv5")
    return trace.snapshot()


def test_v5_end_to_end_mock(session, content_fixture):
    """v5 臂端到端（mock 全链路）：relevance→gate→证据腿→Sf→全局选择。"""
    produced = _produce_v5_with_mock(session, content_fixture,
                                     n_candidates=8, cfg=_v5_cfg())
    assert 0 < len(produced) <= 10
    for tag in produced:
        assert tag.origin == "catalog"
        assert set(tag.evidence_scores) == {"desc", "dialogue"}  # 视觉默认关
        assert tag.applicability_reason
        assert tag.relevance_score > 0
        # content scope 直挂：挂载点 = 整片资产（§5.4 Phase 1+2）
        assert tag.target_type == "content"
        assert tag.target_id == content_fixture.asset.asset_id
        # 拍板 7：证据从 relevance reason 提取（mock 分≥3 恒引 scene_id）
        scene_ids = {s.scene_id for s in content_fixture.content.scenes}
        assert tag.evidence and all(e.scene_id in scene_ids for e in tag.evidence)
    # 排序 = sf 降序（入库行序既有口径）
    sfs = [t.relevance_score for t in produced]
    assert sfs == sorted(sfs, reverse=True)


def test_v5_generation_reason_populated(session, content_fixture):
    """拍板 4：闭环行带 relevance 判定 reason（生成原因栏数据源）。"""
    produced = _produce_v5_with_mock(session, content_fixture)
    assert produced
    for tag in produced:
        assert tag.generation_reason          # 与 applicability_reason 同源
        assert tag.generation_reason == tag.applicability_reason


def test_v5_all_gated_empty_output(session, content_fixture):
    """全门控（Review Focus 4）：gate_threshold=1.0 → 空输出、证据腿零调用。"""
    llm = _CallLogLLM(MOCK_LLM)
    produced = _produce_v5_with_mock(session, content_fixture,
                                     cfg=_v5_cfg(gate_threshold=1.0),
                                     llm=llm)
    assert produced == []
    # 证据腿零调用：唯一一次 LLM 调用是 relevance 腿（8 候选一批），
    # system 角色段无「仅根据」证据腿判别锚（mock 的腿判别同口径）
    assert len(llm.prompts) == 1
    assert "仅根据" not in llm.prompts[0]


def test_v5_no_unmentioned(session, content_fixture):
    """拍板 1 的漏斗口径：全量打分 → trace 终局无 "unmentioned"。"""
    tr = _produce_v5_trace_with_mock(session, content_fixture)
    outcomes = {c["outcome"] for c in tr["candidates"]}
    assert "unmentioned" not in outcomes
    # v5 终局枚举恰三类（"scored" 中间态已被选择阶段覆盖回填）
    assert outcomes == {"gate", "kept", "m_cap"}


def test_v5_visual_leg_adds_evidence_key(session, content_fixture):
    """视觉腿启用判据 _visual_leg_on：scorer_evi_weights[2]>0 → visual 腿
    跑、evidence_scores 加 "visual" 键（行键数是档位可观察差异）。"""
    produced = _produce_v5_with_mock(session, content_fixture,
                                     cfg=_v5_cfg(
                                         scorer_evi_weights=(0.4, 0.3, 0.3)))
    assert produced
    assert all(set(t.evidence_scores) == {"desc", "dialogue", "visual"}
               for t in produced)


def test_v5_stage_usage_recorded(session, content_fixture):
    """v19 四阶段 token 统计（produce 链埋点）：relevance/evidence 两阶段
    恒有账（MockLLMClient 每次调用 usage 100/50——calls × (100, 50) 即
    累计值）；produce 本体不含 confidence（该阶段由 runner/评测调用方包
    StageUsageLLM 代理记账）。"""
    trace = ProduceTrace()
    _produce_v5_with_mock(session, content_fixture, trace=trace)
    su = trace.snapshot()["stage_usage"]
    for stage in ("relevance", "evidence"):
        assert stage in su, f"{stage} 阶段应记账"
        assert su[stage]["prompt_tokens"] == 100 * su[stage]["calls"]
        assert su[stage]["completion_tokens"] == 50 * su[stage]["calls"]
        assert su[stage]["calls"] >= 1
    assert "confidence" not in su


def test_stage_timing_recorded_and_snapshot_shape(session, content_fixture):
    """v20 阶段耗时埋点：produce 链每次 LLM 调用同步记 latency——
    relevance/evidence 两阶段有账且口径为 {calls,total,min,max}（最小
    约束：min≤avg≤max、total≥min×calls——不钉死具体值，延迟非确定）；
    latency None（替身未测）不计数；snapshot 老键不受影响、
    stage_timing 缺省为 {}。"""
    trace = ProduceTrace()
    snap = trace.snapshot()
    assert snap["stage_timing"] == {}  # 未上报 → 空对象（旧 run 同形）
    _produce_v5_with_mock(session, content_fixture, trace=trace)
    st = trace.snapshot()["stage_timing"]
    for stage in ("relevance", "evidence"):
        assert stage in st, f"{stage} 阶段应记耗时"
        row = st[stage]
        assert set(row) == {"calls", "total_ms", "min_ms", "max_ms"}
        assert row["calls"] >= 1
        assert row["min_ms"] <= row["total_ms"] // row["calls"]
        assert row["total_ms"] >= row["min_ms"] * row["calls"]
        assert row["max_ms"] >= row["min_ms"]
    # MockLLMClient 补 latency_ms=0 → 计数与 usage 侧 calls 同源
    su = trace.snapshot()["stage_usage"]
    assert all(st[s]["calls"] == su[s]["calls"]
               for s in ("relevance", "evidence"))


def test_note_timing_none_not_counted():
    """latency None（测试替身/旧客户端）不计入——stage_timing 保持空，
    与 stage_usage 的 calls 口径允许差值属预期。"""
    trace = ProduceTrace()
    trace.note_timing("confidence", None)
    trace.note_usage("confidence", {"prompt_tokens": 10,
                                    "completion_tokens": 5})
    snap = trace.snapshot()
    assert snap["stage_timing"] == {}
    assert snap["stage_usage"]["confidence"]["calls"] == 1


def test_stage_usage_llm_proxy_notes_timing():
    """StageUsageLLM 代理同步记 usage + latency（confidence 阶段埋点）。"""
    trace = ProduceTrace()

    class _Resp:
        usage = {"prompt_tokens": 7, "completion_tokens": 3}
        latency_ms = 42

    class _LLM:
        def complete(self, *args, **kwargs):
            return _Resp()

    proxy = StageUsageLLM(_LLM(), trace, "confidence")
    proxy.complete([{"role": "user", "content": "x"}], "run")
    assert trace.snapshot()["stage_timing"]["confidence"] == {
        "calls": 1, "total_ms": 42, "min_ms": 42, "max_ms": 42}


def test_v5_inner_concurrency_equivalence(session, content_fixture):
    """v19 锚点级并发：同一输入 inner_concurrency=1（串行）与 4（线程
    池）产出全等——行值与 trace 候选册序都按锚点序合并，与串行同序
    同值。两场景锚点（jobs=2）确保并发路径真实触发。"""
    common = dict(policy=GenerationPolicy(max_tags=10),
                  extra_dirs=[_SCENE_DIR],
                  extra_tags=[("tag_301", "剧情反转", "dir_scene",
                               "关键时刻的情节反转")])
    trace_s, trace_c = ProduceTrace(), ProduceTrace()
    serial = _produce_v5_with_mock(
        session, content_fixture, trace=trace_s,
        cfg=_v5_cfg(recall_mode="global", inner_concurrency=1), **common)
    conc = _produce_v5_with_mock(
        session, content_fixture, trace=trace_c,
        cfg=_v5_cfg(recall_mode="global", inner_concurrency=4), **common)
    assert serial and serial == conc

    def _fingerprint(tr):
        return [(c["tag_id"], c.get("target_type"), c.get("target_id"),
                 c["outcome"]) for c in tr.snapshot()["candidates"]]

    assert _fingerprint(trace_s) == _fingerprint(trace_c)


# dir_scene（scene scope 动态目录）：scene 池用例的追加目录形态——
# 多挂载实例用例与 target_scopes 粒度过滤用例共用
_SCENE_DIR = {
    "dir_id": "dir_scene", "parent_id": None, "level": 1,
    "dir_name": "名场面", "dir_type": "dir_dynamic",
    "applicable_scope": "scene", "description": "具体情节事件",
    "aliases": []}


def test_v5_non_content_scope_dropped(session, content_fixture):
    """v5 Phase 3 多挂载实例：scene scope 候选逐场景产出实例（拍板 2/3/7）。

    钉 global 召回（per_dir 的 P 滤网现含 scene 目录，Phase 3 拍板 4）；
    scene 目录标签在挂载场景 scene_001 上产出 scene 级实例：target_type
    = "scene"、target_id=scene_001、证据非空（reason 无场景引用时兜底
    挂载场景时间段，拍板 7）、evidence_scores 只 desc/dialogue 两键
    （§6.2 场景级 visual 默认关时两腿）。同标签多实例各占名额独立进
    选择池（拍板 3）。未设 target_scopes（policy/closed_config 均无）
    ——本用例同时是 B1a 粒度过滤的回落回归门（scene 实例照常产出）。
    """
    trace = ProduceTrace()
    produced = _produce_v5_with_mock(
        session, content_fixture, cfg=_v5_cfg(recall_mode="global"),
        policy=GenerationPolicy(max_tags=10), trace=trace,
        extra_dirs=[_SCENE_DIR],
        extra_tags=[("tag_301", "剧情反转", "dir_scene",
                     "关键时刻的情节反转")])
    assert produced
    scene_rows = [t for t in produced if t.target_type == "scene"]
    assert scene_rows, "scene scope 候选应产出场景级实例（Phase 3）"
    for tag in scene_rows:
        assert tag.target_id in {s.scene_id
                                 for s in content_fixture.content.scenes}
        assert tag.dir_id == "dir_scene"
        assert tag.evidence, "场景级空证据应兜底挂载场景（拍板 7）"
        assert set(tag.evidence_scores) <= {"desc", "dialogue", "visual"}
        assert tag.relevance_score > 0
    # 实例键身份：同 tag_id 的行按 (target_type, target_id) 可区分
    keys = {(t.tag_id, t.target_type, t.target_id or "")
            for t in produced}
    assert len(keys) == len(produced)
    # trace 候选行按复合键入册（Phase 3）：tag_301 的 scene 实例可查
    snap = {(c["tag_id"], c.get("target_type", "content"),
             c.get("target_id", "")): c
            for c in trace.snapshot()["candidates"]}
    assert ("tag_301", "scene", "scene_001") in snap


def test_mount_rows_per_mount_cap(session, content_fixture):
    """拍板 2（B1b）：每挂载点最多 2——同场景第 3 条过门实例记 m_cap。

    3 条 scene 目录标签（run_id="rg83" mock relevance 分恒 ≥4 → Srel
    ≥0.75，默认门 0.75 全过）在两个挂载场景各产出 3 实例——cap=2 逐
    挂载点 (target_type, target_id) 收窄（组内 sf 降序取前 2，第三条
    记 m_cap），scene 行不进全局 K 竞争。trace 终局 scene 实例只有
    kept/m_cap 两值（选择阶段回填）。
    """
    trace = ProduceTrace()
    produced = _produce_v5_with_mock(
        session, content_fixture, cfg=_v5_cfg(recall_mode="global"),
        trace=trace, extra_dirs=[_SCENE_DIR],
        extra_tags=[("tag_301", "剧情反转", "dir_scene",
                     "关键时刻的情节反转"),
                    ("tag_302", "高潮对决", "dir_scene",
                     "正反双方正面冲突"),
                    ("tag_303", "伏笔揭示", "dir_scene",
                     "前埋线索的揭示时刻")])
    per_mount: dict[str, int] = {}
    for t in (t for t in produced if t.target_type == "scene"):
        per_mount[t.target_id] = per_mount.get(t.target_id, 0) + 1
    assert per_mount == {"scene_001": 2, "scene_002": 2}  # cap 生效
    outcomes = {c["outcome"] for c in trace.snapshot()["candidates"]
                if c["target_type"] == "scene"}
    assert outcomes == {"kept", "m_cap"}
    # scene 行不吃 M 名额的镜像证据：M=10 ≥ 内容行数 8，content 实例
    # 应全员 kept（旧全局竞争语义下 2 条 content 行被 scene 挤成 m_cap）
    snap = trace.snapshot()["candidates"]
    assert {c["outcome"] for c in snap
            if c["target_type"] == "content"} == {"kept"}
    assert sum(1 for c in snap if c["target_type"] == "scene"
               and c["outcome"] == "m_cap") == 2  # 每挂载点各记 1 条


def test_max_tags_content_only(session, content_fixture):
    """拍板 2（B1b）：M 只控内容级——M=1 时 scene 实例不受全局 K 竞争。

    2 条 scene 目录标签（两场景各 2 实例，cap=2 恰满）+ M=1：content
    池按保底/补足竞争只出 ≤1 条，scene 实例不吃 M 名额直接进 produced
    （旧语义下 8 content + 4 scene 竞争 1 个全局名额，scene 行近乎
    全灭——本用例即该回归的对照面）。
    """
    produced = _produce_v5_with_mock(
        session, content_fixture, cfg=_v5_cfg(recall_mode="global"),
        policy=GenerationPolicy(max_tags=1),
        extra_dirs=[_SCENE_DIR],
        extra_tags=[("tag_301", "剧情反转", "dir_scene",
                     "关键时刻的情节反转"),
                    ("tag_302", "高潮对决", "dir_scene",
                     "正反双方正面冲突")])
    assert sum(t.target_type == "content" for t in produced) <= 1
    per_mount: dict[str, int] = {}
    for t in (t for t in produced if t.target_type == "scene"):
        per_mount[t.target_id] = per_mount.get(t.target_id, 0) + 1
    assert per_mount == {"scene_001": 2, "scene_002": 2}


def test_v5_target_scopes_policy_filter(session, content_fixture):
    """拍板 1-2：policy.target_scopes 过滤池——content-only 场景目录零实例。

    tag_301（scene 目录）在召回池内但被粒度过滤剔除——scene 池结构性
    空缺（不评分、trace 不入册），产出只 content 实例。
    """
    produced = _produce_v5_with_mock(
        session, content_fixture, extra_dirs=[_SCENE_DIR],
        extra_tags=[("tag_301", "剧情反转", "dir_scene",
                     "关键时刻的情节反转")],
        policy=GenerationPolicy(target_scopes=["content"]))
    assert produced
    assert all(t.target_type == "content" for t in produced)
    assert not any(t.target_type == "scene" for t in produced)


def test_v5_target_scopes_scene_only(session, content_fixture):
    """scene-only：content 池整体跳过（不评分）。

    10 条 content 目录候选全被过滤——content 池空、relevance 腿空入
    （零 LLM 调用），产出只 scene 实例。
    """
    produced = _produce_v5_with_mock(
        session, content_fixture, extra_dirs=[_SCENE_DIR],
        extra_tags=[("tag_301", "剧情反转", "dir_scene",
                     "关键时刻的情节反转")],
        policy=GenerationPolicy(target_scopes=["scene"]))
    assert produced
    assert all(t.target_type == "scene" for t in produced)


def test_v5_target_scopes_closed_config_precedence(session, content_fixture):
    """评测通道优先：closed_config.target_scopes 覆盖 policy 未设 → 同过滤。

    policy 缺省（None）+ cfg.target_scopes=("scene",)——or 链落到
    cfg 侧，过滤生效与 scene-only 用例同形。
    """
    produced = _produce_v5_with_mock(
        session, content_fixture, extra_dirs=[_SCENE_DIR],
        extra_tags=[("tag_301", "剧情反转", "dir_scene",
                     "关键时刻的情节反转")],
        cfg=_v5_cfg(target_scopes=("scene",)))
    assert produced
    assert all(t.target_type == "scene" for t in produced)


def test_v5_eval_scene_ids_filters_scene_pool(session, content_fixture):
    """拍板 2：eval_scene_ids 只保留 GT 场景进场景池（零候选零打分）。"""
    extra_tags = [("tag_301", "剧情反转", "dir_scene", "关键时刻的情节反转")]
    all_spec_produced = _produce_v5_with_mock(
        session, content_fixture, extra_dirs=[_SCENE_DIR],
        extra_tags=extra_tags)
    scene_rows_all = [t for t in all_spec_produced
                      if t.target_type == "scene"]
    assert scene_rows_all  # 前提：夹具在多场景上有产出（scene_001/002）
    produced = _produce_v5_with_mock(
        session, content_fixture, extra_dirs=[_SCENE_DIR],
        extra_tags=extra_tags, eval_scene_ids=frozenset({"scene_001"}))
    scene_rows = [t for t in produced if t.target_type == "scene"]
    assert scene_rows and all(t.target_id == "scene_001" for t in scene_rows)
    # 过滤独立性：scene_001 的产出与全量打标同 sf 同集合
    kept = {(t.tag_id, t.relevance_score) for t in scene_rows}
    kept_all = {(t.tag_id, t.relevance_score) for t in scene_rows_all
                if t.target_id == "scene_001"}
    assert kept == kept_all


def test_v5_eval_scene_ids_none_unchanged(session, content_fixture):
    """None = 不过滤，生产链零变化（与不设字段时逐字节同产出）。"""
    kwargs = dict(extra_dirs=[_SCENE_DIR],
                  extra_tags=[("tag_301", "剧情反转", "dir_scene",
                               "正反双方正面冲突")])
    a = _produce_v5_with_mock(session, content_fixture, **kwargs)
    b = _produce_v5_with_mock(session, content_fixture, eval_scene_ids=None,
                              **kwargs)
    assert [(t.tag_id, t.target_type, t.target_id, t.relevance_score)
            for t in a] == [(t.tag_id, t.target_type, t.target_id,
                             t.relevance_score) for t in b]


def test_scoring_scenes_highlight_filter(session, content_fixture):
    """闭环优化 2027-01：有 highlights 的片只打时间区间重叠的场景。

    夹具加两个场景（scene_002/003）+ 两条高光（只覆盖 scene_001 与
    scene_002）→ 场景池只剩 scene_001/002（scene_003 无高光不打）。
    """
    import copy

    data = copy.deepcopy(content_fixture)
    data.content.scenes = [
        Scene(scene_id="scene_001", time_range=TimeRange(
            start_ms=0, end_ms=60000), description="开场对话。"),
        Scene(scene_id="scene_002", time_range=TimeRange(
            start_ms=60000, end_ms=90000), description="两人再次相遇。"),
        Scene(scene_id="scene_003", time_range=TimeRange(
            start_ms=90000, end_ms=120000), description="尾声。"),
    ]
    data.content.highlights = [
        Highlight(highlight_id="h1", title="开场争执",
                   time_range=TimeRange(start_ms=0, end_ms=30000)),
        Highlight(highlight_id="h2", title="重逢",
                   time_range=TimeRange(start_ms=60000, end_ms=70000)),
    ]
    extra_tags = [("tag_301", "剧情反转", "dir_scene", "关键时刻的情节反转")]
    produced = _produce_v5_with_mock(
        session, data, extra_dirs=[_SCENE_DIR], extra_tags=extra_tags)
    scene_targets = {t.target_id for t in produced
                     if t.target_type == "scene"}
    assert scene_targets <= {"scene_001", "scene_002"}
    assert "scene_003" not in scene_targets


def test_scoring_scenes_no_highlights_fallback(session, content_fixture):
    """闭环优化 2027-01：无 highlights 的片回退全场景（老数据兼容红线）。"""
    import copy

    data = copy.deepcopy(content_fixture)
    data.content.scenes = [
        Scene(scene_id="scene_001", time_range=TimeRange(
            start_ms=0, end_ms=60000), description="开场对话。"),
        Scene(scene_id="scene_002", time_range=TimeRange(
            start_ms=60000, end_ms=90000), description="两人再次相遇。"),
    ]
    assert data.content.highlights == []
    extra_tags = [("tag_301", "剧情反转", "dir_scene", "关键时刻的情节反转")]
    produced = _produce_v5_with_mock(
        session, data, extra_dirs=[_SCENE_DIR], extra_tags=extra_tags)
    scene_targets = {t.target_id for t in produced
                     if t.target_type == "scene"}
    assert scene_targets == {"scene_001", "scene_002"}


def test_scoring_scenes_gt_wins_over_highlight(session, content_fixture):
    """闭环优化 2027-01：eval_scene_ids（GT 过滤）优先于高光过滤。

    高光覆盖 scene_001/002，但 GT 只声明 scene_002 → 场景池只剩
    scene_002（答案表优先——gt_wins 拍板）。
    """
    import copy

    data = copy.deepcopy(content_fixture)
    data.content.scenes = [
        Scene(scene_id="scene_001", time_range=TimeRange(
            start_ms=0, end_ms=60000), description="开场对话。"),
        Scene(scene_id="scene_002", time_range=TimeRange(
            start_ms=60000, end_ms=90000), description="两人再次相遇。"),
    ]
    data.content.highlights = [
        Highlight(highlight_id="h1", title="开场争执",
                  time_range=TimeRange(start_ms=0, end_ms=30000)),
        Highlight(highlight_id="h2", title="重逢",
                  time_range=TimeRange(start_ms=60000, end_ms=70000)),
    ]
    extra_tags = [("tag_301", "剧情反转", "dir_scene", "关键时刻的情节反转")]
    produced = _produce_v5_with_mock(
        session, data, extra_dirs=[_SCENE_DIR], extra_tags=extra_tags,
        eval_scene_ids=frozenset({"scene_002"}))
    scene_targets = {t.target_id for t in produced
                     if t.target_type == "scene"}
    assert scene_targets == {"scene_002"}


def test_scoring_character_pool_filters_name_description(
        session, content_fixture):
    """闭环优化 2027-01：角色池只收名称+描述齐全的角色（前 10 不足不补）。

    夹具 3 角色：char_001 齐全、char_002 无描述（滤出）、char_003 无名称
    （滤出）→ 池只剩 char_001；角色级实例只可能锚 char_001。
    """
    import copy

    data = copy.deepcopy(content_fixture)
    data.content.characters = [
        Character(character_id="char_001", name="角色A",
                  description="急躁的仓库管理员"),
        Character(character_id="char_002", name="角色B",
                  description=None),
        Character(character_id="char_003", name=None,
                  description="无名角色的描述"),
    ]
    for scene in data.content.scenes:
        scene.character_ids = ["char_001", "char_002", "char_003"]
    from tagplatform.services.generation.closed.producer import (
        ClosedTagProducer as _Producer)
    character_dir = {
        "dir_id": "dir_character", "parent_id": None, "level": 1,
        "dir_name": "角色特质", "dir_type": "dir_dynamic",
        "applicable_scope": "character", "description": "人物性格特质",
        "aliases": []}
    _seed_library(extra_dirs=[character_dir],
                  extra_tags=[("tag_401", "性格急躁", "dir_character",
                               "易怒冲动的人物性格")])
    spec = _build_spec(session, data, run_id="rg83",
                       policy=GenerationPolicy(max_tags=10),
                       closed_config=_v5_cfg(recall_mode="global"))
    produced = _Producer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)
    char_targets = {t.target_id for t in produced
                    if t.target_type == "character"}
    assert char_targets <= {"char_001"}


def _v5_character_content(content_fixture) -> "ContentJSON":
    """在 content_fixture 基础上自建含角色表的角色级测试内容。

    角色表 2 个（角色A/角色B），scene_001 的 character_ids 只挂角色A——
    character_scenes 出场判定真实生效（角色B 无出场场景 → 材料零场景
    行，relevance 打分照跑）。返回新 ContentJSON 对象（原 fixture 不动）。
    """
    import copy

    data = copy.deepcopy(content_fixture)
    data.content.characters = [
        Character(character_id="char_001", name="角色A",
                  aliases=["阿A"], description="急躁的仓库管理员"),
        Character(character_id="char_002", name="角色B",
                  aliases=[], description=None),
    ]
    for scene in data.content.scenes:
        scene.character_ids = ["char_001"]
        scene.character_emotions = [
            CharacterEmotion(character="角色A", emotion="愤怒",
                             character_id="char_001")]
        for dialogue in scene.dialogues:
            dialogue.speaker_id = "char_001"
    return data


def test_v5_character_scope_multi_mount(session, content_fixture):
    """v5 Phase 3 角色级：character scope 候选锚 characters[] 表序前 10。

    钉 global 召回；character 目录标签在出场角色上产出 character 级实例
    （target_type="character"、target_id=character_id）；角色级证据腿只
    desc/dialogue（§6.2 无视觉腿）；Evidence 从 relevance reason 正则
    提取（角色级材料出场场景行天然携带场景行——mock 高分引 scene_id）；
    trace 候选行按 (tag_id, character, character_id) 复合键入册。
    """
    from tagplatform.services.generation.closed.producer import (
        ClosedTagProducer as _Producer)
    character_dir = {
        "dir_id": "dir_character", "parent_id": None, "level": 1,
        "dir_name": "角色特质", "dir_type": "dir_dynamic",
        "applicable_scope": "character", "description": "人物性格特质",
        "aliases": []}
    content = _v5_character_content(content_fixture)
    trace = ProduceTrace()
    _seed_library(
        extra_dirs=[character_dir],
        extra_tags=[("tag_401", "性格急躁", "dir_character",
                     "易怒冲动的人物性格")])
    spec = _build_spec(session, content, run_id="rg83",
                       policy=GenerationPolicy(max_tags=10),
                       closed_config=_v5_cfg(recall_mode="global"))
    produced = _Producer().produce(spec, MOCK_LLM, MOCK_EMBEDDER,
                                   trace=trace)
    assert produced
    char_rows = [t for t in produced if t.target_type == "character"]
    # 角色B 无出场场景：character_scenes 空 → 材料零场景行 → mock 钳低
    # 分门控淘汰；角色A 出场 → 高分实例存活
    assert char_rows, "character scope 候选应产出角色级实例（Phase 3）"
    for tag in char_rows:
        assert tag.target_id == "char_001"
        assert tag.dir_id == "dir_character"
        assert set(tag.evidence_scores) <= {"desc", "dialogue"}
        assert tag.relevance_score > 0
    snap = {(c["tag_id"], c.get("target_type", "content"),
             c.get("target_id", "")): c
            for c in trace.snapshot()["candidates"]}
    assert ("tag_401", "character", "char_001") in snap


# ---- 闭环策略化 T6：top_select（全局保留=纯 top-M）+ producer v2 编排 ----

def _srow(tag_id: str, sf: float) -> SelectionRow:
    return SelectionRow(sf=sf, tag_id=tag_id, dir_id="dir_genre",
                        applicability=4, evidence=[],
                        mount=Mount(SCOPE_CONTENT, "a1"))


def test_top_select_pure_top_m():
    """全局保留（纯 top-M）：按 sf 降序取前 M；trace kept/m_cap 口径同
    global_select（实例键同款）。"""
    trace = ProduceTrace()
    rows = [_srow(f"t{i}", 0.1 * i) for i in range(1, 7)]
    trace.add_candidates([TraceCandidate(tag_id=r.tag_id, tag_name=r.tag_id,
                                         dir_id=r.dir_id, recall=0.0,
                                         batch=0) for r in rows])
    selected = top_select(rows, max_tags=4, trace=trace)
    assert [r.tag_id for r in selected] == ["t6", "t5", "t4", "t3"]
    snap = trace.snapshot()["candidates"]
    kept = sorted(c["tag_id"] for c in snap if c["outcome"] == "kept")
    m_cap = sorted(c["tag_id"] for c in snap if c["outcome"] == "m_cap")
    assert kept == ["t3", "t4", "t5", "t6"]
    assert m_cap == ["t1", "t2"]


def test_top_select_pool_smaller_than_m():
    """池小于 M → 全保留（不补假行、不报错——Review Focus 5）。"""
    rows = [_srow("a", 0.2), _srow("b", 0.1)]
    assert [r.tag_id for r in top_select(rows, max_tags=4,
                                         trace=None)] == ["a", "b"]


class _V2ScriptedLLM:
    """v2 策略链桩：按 prompt 形态分流——LLM 召回（裸数组契约）回放
    recall_ids；重排（RERANK_GOAL「整体重排」锚）回放 rerank_ids（带
    reason）；其余按 v5 平契约 {tag_id: (rel, evi)} 回放（复用
    _v5_scripted_items）。"""

    def __init__(self, responses: dict[str, tuple[int, int]],
                 recall_ids: list[str], rerank_ids: list[str] | None = None):
        self._responses = responses
        self._recall_ids = recall_ids
        self._rerank_ids = rerank_ids
        self.requests: list = []

    def complete(self, messages, run_id, json_mode=True):
        self.requests.append(messages)
        text = _extract_text(messages)
        if "整体重排" in text:
            body = json.dumps({"tags": [
                {"tag_id": tid, "reason": f"重排依据{tid}"}
                for tid in self._rerank_ids]}, ensure_ascii=False)
        elif "JSON 数组" in text and "# 输出格式" in text:
            body = json.dumps(self._recall_ids, ensure_ascii=False)
        else:
            body = json.dumps(
                {"tags": _v5_scripted_items(text, self._responses)},
                ensure_ascii=False)
        return LLMResponse(content=body, usage={}, raw={}, ok=True)


def _v2_cfg(**kw) -> ClosedRunConfig:
    """质量档 v2 配置（可覆盖字段；裸缺省 legacy 由 _v2_cfg 显式覆写）。"""
    from tagplatform.services.generation.closed.run_config import (
        RANK_LLM_RANK, RANK_RELEVANCE_EST, RankStrategySpec,
        RECALL_LLM_GLOBAL, RECALL_VECTOR_GLOBAL, RecallStrategySpec)
    base = dict(
        recall_strategies=(RecallStrategySpec(RECALL_VECTOR_GLOBAL),
                           RecallStrategySpec(RECALL_LLM_GLOBAL, 5)),
        ranking_strategies=(RankStrategySpec(RANK_RELEVANCE_EST),
                            RankStrategySpec(RANK_LLM_RANK)),
        retention="global", rrf_k=60, config_version=2)
    base.update(kw)
    return ClosedRunConfig(**base)


def test_v2_quality_tier_end_to_end(session, content_fixture):
    """质量档端到端：组合池含两源、rerank 只见过门候选、最终
    relevance_score = RRF 归一分（两行 Sf 序互逆 → 对称同分 ≤1）、
    输出 ≤M 且映射面（evidence/reason）与 v1 同款。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rv2a",
                       policy=GenerationPolicy(max_tags=10),
                       closed_config=_v2_cfg())
    llm = _V2ScriptedLLM(
        responses={"tag_001": (5, 5), "tag_003": (4, 4),
                   "tag_002": (1, 1), "tag_004": (1, 1),
                   "tag_005": (1, 1), "tag_006": (1, 1)},
        recall_ids=["tag_001", "tag_003", "tag_005", "tag_002", "tag_006"],
        rerank_ids=["tag_003", "tag_001"])
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    rerank_req = next(r[0]["content"] for r in llm.requests
                      if "整体重排" in r[0]["content"])
    # rerank 只见过门者（tag_001/tag_003），不见门控外标签
    assert "tag_001" in rerank_req and "tag_003" in rerank_req
    assert "tag_002" not in rerank_req
    assert {t.tag_id for t in out} == {"tag_001", "tag_003"}
    # RRF 归一分：两行 RRF 对称（Sf 序互逆）→ 同分且 ∈ (0, 1]
    scores = sorted((t.relevance_score for t in out), reverse=True)
    assert abs(scores[0] - scores[1]) < 1e-9
    assert 0 < scores[0] <= 1.0
    assert all(set(t.evidence_scores) == {"desc", "dialogue"} for t in out)
    assert all(t.applicability_reason for t in out)
    assert {t.tag_id for t in out} <= {tid for tid, *_ in _LIB_TAGS}


def test_v2_llm_rank_standalone_uses_full_pool(session, content_fixture):
    """仅 llm_rank：重排输入 = 全部内容候选（无门控前提——Review Focus 3）；
    产出按 (k−i)/k 计分、reason 来自重排、evidence_scores 空且
    confidence=0（无相关性判定）。"""
    from tagplatform.services.generation.closed.run_config import (
        RANK_LLM_RANK, RankStrategySpec, RECALL_LLM_GLOBAL,
        RecallStrategySpec)
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rv2b",
                       policy=GenerationPolicy(max_tags=10),
                       closed_config=_v2_cfg(
                           recall_strategies=(
                               RecallStrategySpec(RECALL_LLM_GLOBAL, 3),),
                           ranking_strategies=(
                               RankStrategySpec(RANK_LLM_RANK),),
                           target_scopes=("content",)))
    llm = _V2ScriptedLLM(responses={},
                         recall_ids=["tag_001", "tag_003", "tag_005"],
                         rerank_ids=["tag_005", "tag_001", "tag_003"])
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    rerank_req = next(r[0]["content"] for r in llm.requests
                      if "整体重排" in r[0]["content"])
    # 输入域 = 全池 3 条（含 llm 召回第 3 名 tag_005——无门控淘汰）
    for tid in ("tag_001", "tag_003", "tag_005"):
        assert tid in rerank_req
    scores = {t.tag_id: t.relevance_score for t in out}
    assert scores == pytest.approx(
        {"tag_005": 2 / 3, "tag_001": 1 / 3, "tag_003": 0.0})
    assert all(t.applicability_reason.startswith("重排依据") for t in out)
    assert all(set(t.evidence_scores) == set() for t in out)
    assert all(t.confidence == 0.0 for t in out)


def test_v2_llm_rank_pool_input_audience(session, content_fixture):
    """llm_rank 腿 input_domain="pool"+criterion="audience"+top_k=10
    （统一比较式重排腿 2026-12-25）：组合 relevance_est 时重排输入=全池
    （含被门控淘汰的 tag_002）、提示词为观众认可判据（「整体重排」锚
    保留）；RRF 融合与产出映射不受影响。"""
    from tagplatform.services.generation.closed.run_config import (
        RANK_LLM_RANK, RANK_RELEVANCE_EST, RankStrategySpec)
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rv2d",
                       policy=GenerationPolicy(max_tags=10),
                       closed_config=_v2_cfg(
                           ranking_strategies=(
                               RankStrategySpec(RANK_RELEVANCE_EST),
                               RankStrategySpec(RANK_LLM_RANK,
                                                input_domain="pool",
                                                criterion="audience",
                                                top_k=10))))
    llm = _V2ScriptedLLM(
        responses={"tag_001": (5, 5), "tag_003": (4, 4),
                   "tag_002": (1, 1), "tag_004": (1, 1),
                   "tag_005": (1, 1), "tag_006": (1, 1)},
        recall_ids=["tag_001", "tag_003", "tag_005", "tag_002", "tag_006"],
        rerank_ids=["tag_003", "tag_001", "tag_005", "tag_002", "tag_006"])
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    rerank_req = next(r[0]["content"] for r in llm.requests
                      if "整体重排" in r[0]["content"])
    # 全池输入：门控外候选 tag_002/tag_006 也进重排；判据为观众认可
    assert "tag_002" in rerank_req and "tag_006" in rerank_req
    assert "认可程度（从高到低）" in rerank_req
    assert "相关程度（从高到低）" not in rerank_req
    # RRF 融合照常产出（rerank 序与过门序互逆 → 对称同分）
    assert {t.tag_id for t in out} == {"tag_001", "tag_003"}


def test_v2_retention_policy_dispatch(session, content_fixture,
                                      monkeypatch):
    """保留策略分派：默认 global → top_select；retention="per_dir" →
    global_select（现有效目录保底原样）。"""
    from tagplatform.services.generation.closed.run_config import (
        RANK_RELEVANCE_EST, RankStrategySpec, RECALL_LLM_GLOBAL,
        RecallStrategySpec)
    _seed_library()
    calls: list[str] = []
    real_top = closed_module.top_select
    real_global = closed_module.global_select
    monkeypatch.setattr(
        closed_module, "top_select",
        lambda rows, **kw: (calls.append("top"), real_top(rows, **kw))[1])
    monkeypatch.setattr(
        closed_module, "global_select",
        lambda rows, **kw: (calls.append("global"),
                            real_global(rows, **kw))[1])
    llm = _V2ScriptedLLM(responses={"tag_001": (5, 5), "tag_003": (4, 4),
                                    "tag_005": (1, 1)},
                         recall_ids=["tag_001", "tag_003", "tag_005"])
    spec = _build_spec(session, content_fixture, run_id="rv2c1",
                       closed_config=_v2_cfg(
                           recall_strategies=(
                               RecallStrategySpec(RECALL_LLM_GLOBAL, 3),),
                           ranking_strategies=(
                               RankStrategySpec(RANK_RELEVANCE_EST),),
                           target_scopes=("content",)))
    ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    assert calls[-1] == "top"
    spec2 = _build_spec(session, content_fixture, run_id="rv2c2",
                        closed_config=_v2_cfg(
                            recall_strategies=(
                                RecallStrategySpec(RECALL_LLM_GLOBAL, 3),),
                            ranking_strategies=(
                                RankStrategySpec(RANK_RELEVANCE_EST),),
                            retention="per_dir",
                            target_scopes=("content",)))
    ClosedTagProducer().produce(spec2, llm, MOCK_EMBEDDER)
    assert calls[-1] == "global"


def test_v2_mount_supply_defense(session, content_fixture):
    """挂载池供给防御（纵深）：粒度含挂载级 + 召回无向量策略 →
    ValueError（API 校验的前置兜底，spec §5.7）。"""
    from tagplatform.services.generation.closed.run_config import (
        RANK_RELEVANCE_EST, RankStrategySpec, RECALL_LLM_GLOBAL,
        RecallStrategySpec)
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rv2d",
                       closed_config=_v2_cfg(
                           recall_strategies=(
                               RecallStrategySpec(RECALL_LLM_GLOBAL),),
                           ranking_strategies=(
                               RankStrategySpec(RANK_RELEVANCE_EST),),
                           target_scopes=("scene",)))
    with pytest.raises(ValueError, match="挂载级"):
        ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)


def test_v1_path_unchanged(session, content_fixture, monkeypatch):
    """v1 兼容路径：裸 ClosedRunConfig()（recall_strategies=None）走旧段，
    不进策略链（Review Focus 2 的 producer 侧锚）。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rv1x",
                       closed_config=ClosedRunConfig())
    monkeypatch.setattr(
        closed_module, "run_recall_strategies",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("v1 路径不应调用策略链")))
    out = ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)
    assert out and all(t.origin == "catalog" for t in out)


def test_produce_none_config_end_to_end(session, content_fixture):
    """生产缺省路径端到端（终评补救）：closed_config=None → from_settings
    → v2 质量档，直接 produce 走策略链成功（MockLLM 已学 llm_recall/rerank
    契约）——None 回落路径不再是仅 config 级断言。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rnone")
    out = ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)
    assert out and all(t.origin == "catalog" for t in out)
    assert len(out) <= 10  # M 上限


def test_v2_rrf_drops_have_no_scored_outcome(session, content_fixture):
    """RRF 组合淘汰的过门行终态不得停留 "scored"（终评 I2：漏斗不变量
    ——scored 是瞬态中间态，snapshot 须收敛到 kept/m_cap/gate）。

    60 标签库、gate=0 全过门 → Sf 序前 50 进 RRF、重排前 20 哈希子集——
    第 51-60 名中未被重排救回者若停留 scored 即破不变量。"""
    extra = [(f"tag_x{i:02d}", f"扩展{i}", "dir_genre", "扩展标签")
             for i in range(54)]
    # 直接重写库：默认 6 条 + 54 条 = 60，全部 content scope
    tags = [{"tag_id": tid, "dir_id": dir_id, "tag_name": name,
             "tag_type": "val_fixed", "description": desc,
             "status": "active"}
            for tid, name, dir_id, desc in _LIB_TAGS + extra]
    write_library(library_root(), dirs=_DEFAULT_DIRS, tags=tags)
    # gate=0 强制全过门（60 条）→ Sf 序前 50 进 RRF，31 条被淘汰——
    # 这些行若停留 relevance 腿预填的 "scored" 终态即破漏斗不变量
    spec = _build_spec(
        session, content_fixture, run_id="rrfdrain",
        policy=GenerationPolicy(max_tags=10),
        # 召回 top_k=60（全池）+ gate=0（全过门）→ Sf 序 60 条中前 50 进
        # RRF，10 条被组合淘汰（终评 I2 泄漏场景）
        closed_config=_v2_cfg(
            gate_threshold=0.0,
            recall_strategies=(
                _v2_cfg().recall_strategies[0].__class__(
                    _v2_cfg().recall_strategies[0].type, 60),
                _v2_cfg().recall_strategies[1].__class__(
                    _v2_cfg().recall_strategies[1].type, 60))))
    # MOCK_LLM 已学全契约（llm_recall 裸数组/relevance 批判/重排 tags+reason）
    # ——60 候选全过门（mock 分 4/5）→ Sf 序前 50 进 RRF、重排哈希前 20，
    # 31 条 RRF 外（终评 I2 泄漏场景）
    trace = ProduceTrace()
    out = ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER, trace=trace)
    assert out and len(out) <= 10
    outcomes = [c["outcome"] for c in trace.snapshot()["candidates"]]
    assert outcomes, "trace 候选册不应为空——本用例池非空"
    assert all(o in ("kept", "m_cap", "gate", "unmentioned")
               for o in outcomes), (
        f"scored 泄漏：{sorted(set(outcomes))}")


# ---- recall_order 召回序直通（2026-12-28 对照臂）----

def test_v2_recall_order_passthrough_pool_order_and_sf(session,
                                                       content_fixture):
    """直通：产出序 = 召回池原序（非字母序构造，证明非排序序）、sf=召回池
    名次分 (k−rank)/k（k=池大小，1 基名次末名 0 分——与 llm_recall 名次分
    同式；单调降保池序落盘）；全程仅召回一次 LLM 调用（零排序调用——单
    调用对照臂的编排侧契约）。"""
    import pytest
    from tagplatform.services.generation.closed.run_config import (
        RANK_RECALL_ORDER, RankStrategySpec, RECALL_LLM_GLOBAL,
        RecallStrategySpec)
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rv2ro1",
                       policy=GenerationPolicy(max_tags=10),
                       closed_config=_v2_cfg(
                           recall_strategies=(
                               RecallStrategySpec(RECALL_LLM_GLOBAL, 3),),
                           ranking_strategies=(
                               RankStrategySpec(RANK_RECALL_ORDER),),
                           target_scopes=("content",)))
    llm = _V2ScriptedLLM(responses={},
                         recall_ids=["tag_005", "tag_001", "tag_003"])
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    assert [t.tag_id for t in out] == ["tag_005", "tag_001", "tag_003"]
    assert [t.relevance_score for t in out] == pytest.approx(
        [2 / 3, 1 / 3, 0.0])
    assert len(llm.requests) == 1  # 仅召回调用，零排序调用


def test_v2_recall_order_trace_funnel_and_m_truncation(session,
                                                       content_fixture):
    """直通 M 截断与漏斗不变量：池 3 条 M=2 → 产出池序前 2；trace 终态
    kept×2 + m_cap×1（无 scored/gate 残留——终评 I2 同款）。"""
    from tagplatform.services.generation.closed.run_config import (
        RANK_RECALL_ORDER, RankStrategySpec, RECALL_LLM_GLOBAL,
        RecallStrategySpec)
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rv2ro2",
                       policy=GenerationPolicy(max_tags=2),
                       closed_config=_v2_cfg(
                           recall_strategies=(
                               RecallStrategySpec(RECALL_LLM_GLOBAL, 3),),
                           ranking_strategies=(
                               RankStrategySpec(RANK_RECALL_ORDER),),
                           target_scopes=("content",)))
    llm = _V2ScriptedLLM(responses={},
                         recall_ids=["tag_003", "tag_001", "tag_005"])
    trace = ProduceTrace()
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER, trace=trace)
    assert [t.tag_id for t in out] == ["tag_003", "tag_001"]
    outcomes = {c["tag_id"]: c["outcome"]
                for c in trace.snapshot()["candidates"]}
    assert outcomes == {"tag_003": "kept", "tag_001": "kept",
                        "tag_005": "m_cap"}


def test_v2_recall_order_pool_smaller_than_m(session, content_fixture):
    """池小于 M：全保留输出（top_select 池小全保留口径），序=池序。"""
    from tagplatform.services.generation.closed.run_config import (
        RANK_RECALL_ORDER, RankStrategySpec, RECALL_LLM_GLOBAL,
        RecallStrategySpec)
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rv2ro3",
                       policy=GenerationPolicy(max_tags=10),
                       closed_config=_v2_cfg(
                           recall_strategies=(
                               RecallStrategySpec(RECALL_LLM_GLOBAL, 2),),
                           ranking_strategies=(
                               RankStrategySpec(RANK_RECALL_ORDER),),
                           target_scopes=("content",)))
    llm = _V2ScriptedLLM(responses={}, recall_ids=["tag_001", "tag_005"])
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    assert [t.tag_id for t in out] == ["tag_001", "tag_005"]
    assert [t.relevance_score for t in out] == [0.5, 0.0]


# ---- rerank_model 腿接线（网关交叉编码器重排 2026-12-24）----

_DOC_BY_TAG = {tid: f"{name}。{desc}"
               for tid, name, _dir, desc in _LIB_TAGS}
_DOC_BY_TAG_INV = {doc: tid for tid, doc in _DOC_BY_TAG.items()}


def _stub_rerank_post(monkeypatch, score_by_doc: dict[str, float]):
    """/rerank HTTP 桩：按 documents 序打分（捕获载荷供断言输入域）。"""
    from tagplatform.services.generation.closed import rank_strategies
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gw.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    captured: dict = {}

    def fake_post(base, key, payload, *timeouts):
        captured["documents"] = payload["documents"]
        captured["model"] = payload["model"]
        return {"results": [
            {"index": i, "relevance_score": score_by_doc[doc]}
            for i, doc in enumerate(payload["documents"])]}

    monkeypatch.setattr(rank_strategies, "_post_rerank", fake_post)
    return captured


def _order_from_scores(score_by_doc: dict[str, float],
                       documents: list[str]) -> list[str]:
    """documents（输入序）× 分值 → tag id 降序（rerank 腿返回序）。"""
    score_by_tag = {_DOC_BY_TAG_INV[doc]: score_by_doc[doc]
                    for doc in documents}
    return sorted(score_by_tag, key=lambda tid: -score_by_tag[tid])


def test_v2_rerank_model_combined_with_relevance(session, content_fixture,
                                                 monkeypatch):
    """relevance_est+rerank_model 组合：rerank 输入=过门者（tag_002 门控
    外不进载荷）；行分=RRF([过门序, rerank序]) 精确值；cfg.rank_rerank_model
    进请求 model。"""
    from tagplatform.services.generation.closed.rank_strategies import (
        rrf_combine)
    from tagplatform.services.generation.closed.run_config import (
        RANK_RELEVANCE_EST, RANK_RERANK_MODEL, RankStrategySpec,
        RECALL_LLM_GLOBAL, RecallStrategySpec)
    score_by_doc = {doc: 0.1 * (3 - i) for i, doc in enumerate(
        [_DOC_BY_TAG["tag_001"], _DOC_BY_TAG["tag_003"],
         _DOC_BY_TAG["tag_005"]])}
    captured = _stub_rerank_post(monkeypatch, score_by_doc)
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rv2r1",
                       policy=GenerationPolicy(max_tags=10),
                       closed_config=_v2_cfg(
                           recall_strategies=(
                               RecallStrategySpec(RECALL_LLM_GLOBAL, 4),),
                           ranking_strategies=(
                               RankStrategySpec(RANK_RELEVANCE_EST),
                               RankStrategySpec(RANK_RERANK_MODEL)),
                           rank_rerank_model="MyRerank",
                           target_scopes=("content",)))
    llm = _V2ScriptedLLM(
        responses={"tag_001": (5, 5), "tag_003": (4, 4),
                   "tag_005": (5, 5), "tag_002": (1, 1),
                   "tag_004": (1, 1), "tag_006": (1, 1)},
        recall_ids=["tag_001", "tag_003", "tag_005", "tag_002"])
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    # 输入域=过门者：tag_002（Srel=0）不在 /rerank 载荷；过门 3 条全在
    assert _DOC_BY_TAG["tag_002"] not in captured["documents"]
    assert captured["model"] == "MyRerank"
    passed_order = [_DOC_BY_TAG_INV[doc]
                    for doc in captured["documents"]]
    rerank_order = _order_from_scores(score_by_doc, captured["documents"])
    expected = rrf_combine([passed_order, rerank_order], k=60)
    scores = {t.tag_id: t.relevance_score for t in out}
    assert set(scores) == set(passed_order)
    for tid, score in scores.items():
        assert score == pytest.approx(expected[tid])


def test_v2_rerank_model_standalone_uses_full_pool(session, content_fixture,
                                                   monkeypatch):
    """仅 rerank_model：输入=全部内容候选（无门控前提）；产出按 (k−i)/k
    计分、evidence 空、confidence=0（无相关性判定——同仅 llm_rank 语义）。"""
    from tagplatform.services.generation.closed.run_config import (
        RANK_RERANK_MODEL, RankStrategySpec, RECALL_LLM_GLOBAL,
        RecallStrategySpec)
    docs = [_DOC_BY_TAG["tag_001"], _DOC_BY_TAG["tag_003"],
            _DOC_BY_TAG["tag_005"]]
    captured = _stub_rerank_post(
        monkeypatch, {docs[1]: 0.9, docs[0]: 0.5, docs[2]: 0.2})
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rv2r2",
                       policy=GenerationPolicy(max_tags=10),
                       closed_config=_v2_cfg(
                           recall_strategies=(
                               RecallStrategySpec(RECALL_LLM_GLOBAL, 3),),
                           ranking_strategies=(
                               RankStrategySpec(RANK_RERANK_MODEL),),
                           target_scopes=("content",)))
    llm = _V2ScriptedLLM(responses={},
                         recall_ids=["tag_001", "tag_003", "tag_005"])
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    # 输入域=全池 3 条（无门控淘汰）
    assert set(captured["documents"]) == set(docs)
    scores = {t.tag_id: t.relevance_score for t in out}
    assert scores == pytest.approx(
        {"tag_003": 2 / 3, "tag_001": 1 / 3, "tag_005": 0.0})
    assert all(set(t.evidence_scores) == set() for t in out)
    assert all(t.confidence == 0.0 for t in out)


def test_v2_three_leg_rrf(session, content_fixture, monkeypatch):
    """三腿（relevance_est+llm_rank+rerank_model）：RRF 三列表（过门序 50
    截 + llm_rank 序 20 截 + rerank 序 20 截），行分=三列表融合精确值。"""
    from tagplatform.services.generation.closed.rank_strategies import (
        rrf_combine)
    from tagplatform.services.generation.closed.run_config import (
        RANK_LLM_RANK, RANK_RELEVANCE_EST, RANK_RERANK_MODEL,
        RankStrategySpec, RECALL_LLM_GLOBAL, RecallStrategySpec)
    docs = [_DOC_BY_TAG["tag_001"], _DOC_BY_TAG["tag_003"],
            _DOC_BY_TAG["tag_005"]]
    score_by_doc = {docs[0]: 0.8, docs[1]: 0.6, docs[2]: 0.4}
    captured = _stub_rerank_post(monkeypatch, score_by_doc)
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="rv2r3",
                       policy=GenerationPolicy(max_tags=10),
                       closed_config=_v2_cfg(
                           recall_strategies=(
                               RecallStrategySpec(RECALL_LLM_GLOBAL, 3),),
                           ranking_strategies=(
                               RankStrategySpec(RANK_RELEVANCE_EST),
                               RankStrategySpec(RANK_LLM_RANK),
                               RankStrategySpec(RANK_RERANK_MODEL)),
                           target_scopes=("content",)))
    llm = _V2ScriptedLLM(
        responses={"tag_001": (5, 5), "tag_003": (4, 4), "tag_005": (5, 5)},
        recall_ids=["tag_001", "tag_003", "tag_005"],
        rerank_ids=["tag_005", "tag_001", "tag_003"])
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    passed_order = [_DOC_BY_TAG_INV[doc] for doc in captured["documents"]]
    rerank_order = _order_from_scores(score_by_doc, captured["documents"])
    expected = rrf_combine([passed_order,
                            ["tag_005", "tag_001", "tag_003"],
                            rerank_order], k=60)
    scores = {t.tag_id: t.relevance_score for t in out}
    assert set(scores) == set(passed_order)
    for tid, score in scores.items():
        assert score == pytest.approx(expected[tid])


def test_v2_weighted_fusion_combined(session, content_fixture):
    """加权融合接线（2026-12-26）：relevance_est+llm_rank、weights
    sf0.9/llm0.1——行集=过门全集（无 RRF 淘汰口径）；行分 = 0.9·Sf +
    0.1·名次分（名次分=(K+1−rank)/K，K=|llm 序|=2）；未进 llm 序的行
    规则 b=单一评分源取 Sf 原样（与仅 relevance_est 基线 run 逐片同
    stubbing 对账，Sf 取基线 relevance_score）。"""
    from tagplatform.services.generation.closed.run_config import (
        FUSION_WEIGHTED, FusionSpec, RANK_LLM_RANK, RANK_RELEVANCE_EST,
        RankStrategySpec, RECALL_LLM_GLOBAL, RecallStrategySpec)
    responses = {"tag_001": (5, 5), "tag_003": (4, 4), "tag_005": (4, 4),
                 "tag_002": (1, 1), "tag_004": (1, 1), "tag_006": (1, 1)}
    recall_cfg = (RecallStrategySpec(RECALL_LLM_GLOBAL, 6),)
    recall_ids = ["tag_001", "tag_003", "tag_005", "tag_002", "tag_006"]
    _seed_library()
    # 基线：仅 relevance_est（同 stubbing）→ 每过门行 Sf
    base_spec = _build_spec(
        session, content_fixture, run_id="rvwf0",
        policy=GenerationPolicy(max_tags=10),
        closed_config=_v2_cfg(recall_strategies=recall_cfg,
                              ranking_strategies=(
                                  RankStrategySpec(RANK_RELEVANCE_EST),),
                              target_scopes=("content",)))
    out0 = ClosedTagProducer().produce(
        base_spec,
        _V2ScriptedLLM(responses=responses, recall_ids=recall_ids),
        MOCK_EMBEDDER)
    sf = {t.tag_id: t.relevance_score for t in out0}
    assert set(sf) == {"tag_001", "tag_003", "tag_005"}
    # weighted：llm 序把 Sf 最低的 tag_003 翻到首位；tag_001 未进 llm 序
    spec = _build_spec(
        session, content_fixture, run_id="rvwf1",
        policy=GenerationPolicy(max_tags=10),
        closed_config=_v2_cfg(
            recall_strategies=recall_cfg,
            # llm_rank top_k=2：K=2、区间 [2,2]——3 条过门只回 2 条，
            # tag_001 真实落出 llm 序（规则 b 才可验）
            ranking_strategies=(RankStrategySpec(RANK_RELEVANCE_EST),
                                RankStrategySpec(RANK_LLM_RANK, top_k=2)),
            ranking_fusion=FusionSpec(FUSION_WEIGHTED,
                                      {"relevance_est": 0.9,
                                       "llm_rank": 0.1}),
            target_scopes=("content",)))
    out = ClosedTagProducer().produce(
        spec,
        _V2ScriptedLLM(responses=responses, recall_ids=recall_ids,
                       rerank_ids=["tag_003", "tag_005"]),
        MOCK_EMBEDDER)
    scores = {t.tag_id: t.relevance_score for t in out}
    assert set(scores) == set(sf)  # 行集不变（无 RRF 淘汰）
    assert scores["tag_003"] == pytest.approx(
        0.9 * sf["tag_003"] + 0.1 * 1.0)
    assert scores["tag_005"] == pytest.approx(
        0.9 * sf["tag_005"] + 0.1 * 0.5)
    assert scores["tag_001"] == pytest.approx(sf["tag_001"])  # 规则 b


def test_rows_to_produced_retains_review_projection():
    from types import SimpleNamespace

    from tagplatform.services.generation.closed.producer import _rows_to_produced
    from tagplatform.services.generation.closed.selection import SelectionRow
    from tagplatform.services.tags.mounting import Mount

    row = SelectionRow(
        sf=0.88, tag_id="t1", dir_id="dir_theme", applicability=4,
        evidence=[], mount=Mount("content", "a1"),
    )
    tags = _rows_to_produced(
        [row],
        by_id={"t1": SimpleNamespace(score=0.83)},
        verdict_by_key={("t1", "content", ""): {
            "tag_id": "t1", "score": 4, "reason": "相关",
        }},
        sevi_by_key={("t1", "content", ""): 0.875},
        leg_scores_by_key={("t1", "content", ""): {
            "desc": 5, "dialogue": 4,
        }},
        leg_reasons_by_key={("t1", "content", ""): {
            "desc": "描述证据", "dialogue": "台词证据",
        }},
        scenes_by_id={},
    )
    tag = tags[0]
    assert tag.semantic_similarity_score == 0.83
    assert tag.content_relevance_score == 4
    assert tag.content_relevance_reason == "相关"
    assert tag.evidence_sufficiency_score == 0.875
    assert tag.evidence_reasons == {
        "desc": "描述证据", "dialogue": "台词证据",
    }


def test_rows_to_produced_aggregates_evidence_dimension_scenes():
    from types import SimpleNamespace

    from tagplatform.services.generation.closed.producer import _rows_to_produced
    from tagplatform.services.generation.closed.selection import SelectionRow
    from tagplatform.services.generation.review_detail import build_review_detail
    from tagplatform.services.tags.mounting import Mount

    scene_001 = SimpleNamespace(
        time_range=SimpleNamespace(start_ms=0, end_ms=100))
    scene_002 = SimpleNamespace(
        time_range=SimpleNamespace(start_ms=100, end_ms=200))
    row = SelectionRow(
        sf=0.88,
        tag_id="t1",
        dir_id="dir_theme",
        applicability=4,
        evidence=[],
        mount=Mount("content", "a1"),
    )
    tags = _rows_to_produced(
        [row],
        by_id={"t1": SimpleNamespace(score=0.83)},
        verdict_by_key={("t1", "content", ""): {
            "tag_id": "t1", "score": 4, "reason": "scene_001 支撑相关性",
        }},
        sevi_by_key={("t1", "content", ""): 0.875},
        leg_scores_by_key={("t1", "content", ""): {
            "desc": 5, "dialogue": 4,
        }},
        leg_reasons_by_key={("t1", "content", ""): {
            "desc": "scene_002 支撑场景描述",
            "dialogue": "scene_2 支撑台词，且重复引用 scene_002",
        }},
        scenes_by_id={"scene_001": scene_001, "scene_002": scene_002},
    )

    assert [(item.scene_id, item.start_ms, item.end_ms)
            for item in tags[0].evidence] == [
        ("scene_001", 0, 100),
        ("scene_002", 100, 200),
    ]
    detail = build_review_detail(tags[0])
    assert [item.scene_id for item in detail.evidence] == [
        "scene_001", "scene_002"
    ]
