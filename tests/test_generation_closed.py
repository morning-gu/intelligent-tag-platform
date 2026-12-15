"""模式 A 封闭式标签提取测试：向量召回、输出解析与 ClosedTagProducer。

覆盖契约：
- embed_content_texts：[剧情摘要, 各场景描述] 查询文本列表；
- recall_candidates：向量单通道，每条标签取跨查询最高余弦，按余弦降序
  返回全局 top_k；排除 deprecate / 占位行，范围 dir_ids 生效，空库返回
  []；候选 score 即余弦，供闭环终分使用；
- parse_closed_output：键集与分值域校验、坏结构抛 LLMParseError；
- ClosedTagProducer：库缺失/空候选 → ValueError；dir_asset/dir_online
  目录的候选召回后剔除（不建组、不调 LLM、不产出，范围内全是来源目录
  按空候选显式失败）；终分 Sf = G·(0.2·Semb + 0.5·Sapp + 0.3·Sevi)（门控
  Sapp≥0.75，全局选择 max_tags=全局上限 M），Sf 与标签成对绑定
  （relevance_score）；结果是 catalog 行，带目录与挂载点（目录
  applicable_scope → content/scene/character）。
"""

import json
import re
from collections import Counter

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
from tagplatform.services.generation.trace import ProduceTrace, TraceCandidate
from tagplatform.services.generation.closed.recall import (
    RecallCandidate, embed_content_texts, recall_candidates,
    recall_candidates_per_dir)
from tagplatform.services.generation.closed.generate_recall import (
    _GEN_RETRY_HINT, _extract_terms, _parse_gen_output,
    generate_recall_candidates)
from tagplatform.services.tags.library import (
    DIR_ASSET,
    DIR_ONLINE,
    Directory,
    TagDef,
    TagLibrary,
    try_load_library,
)
from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.services.generation.closed.parse import LLMParseError, parse_closed_output
from tagplatform.capabilities.prompts import get_prompt, render_prompt
from tagplatform.services.generation.assemble import _render_content_text
from tagplatform.settings import Settings
from tests.library_fixture import library_root, write_library

def _app(score: int) -> dict:
    """v4 applicability 对象（score + 必填 reason，测试用常量文案）。"""
    return {"score": score, "reason": "测试判定理由"}


def _evi(sc: int, ss: int, sf: int,
         entries: dict[str, str] | None = None) -> dict:
    """v4 strengths 对象（三模态节各含 score 与 evidences 场景 map）。

    entries 为 None 时各模态节 evidences 皆为空 map——绝大多数用例只
    关心分值与门控/选择语义，证据展开有专项用例。
    """
    entries = entries or {}
    return {m: {"score": s, "evidences": dict(entries)}
            for m, s in (("content", sc), ("scene", ss), ("frame", sf))}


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


# ---- 候选标签块解析（v2：tag_block 文本块，非 JSON） ----

# 块内目录行 / 标签行（与 tag_block.render_candidate_block 逐字对齐）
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


def _parse_candidate_block(prompt: str) -> tuple[str, list[str]]:
    """从完整 prompt 中切出候选标签块，返回 (目录名, [tag_id, ...])。

    块从 `## 候选标签` 节起到 `## 影视内容` 节前截止（v2 前置注入）；
    目录名取「目录：」行，tag_id 取各标签行。
    """
    section = prompt.split("## 候选标签\n", 1)[1].split(
        "\n\n## 影视内容", 1)[0]
    dir_name = _BLOCK_DIR_RE.search(section).group(1)
    tag_ids = [tag_id for tag_id, _name in _BLOCK_TAG_RE.findall(section)]
    return dir_name, tag_ids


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


def test_closed_produce_balanced_batches(session, content_fixture, monkeypatch):
    """per_dir 均衡分批（v10）：dir_genre 12 条、G=5 → 3 批 4/4/4
    （顺序切片 5/5/2 可分辨）；global 同库 5/5/2（旧行为钉住）。

    policy 默认 max_tags=10（v10 口径）→ T=50、D=2、N_R=25、B_0=5 →
    C_genre=12 全召回。trace 批序 = 组内批序 0..S-1，与批构成同口径。
    """
    _seed_library(extra_tags=[(f"tag_g{i:02d}", f"丙{i}", "dir_genre",
                               "描述丙") for i in range(9)])

    def _genre_batches(mode: str) -> tuple[list[int], dict[int, int]]:
        monkeypatch.setattr(closed_module, "get_settings",
                            lambda: Settings(closed_recall_mode=mode,
                                             closed_batch_size=5))
        spec = _build_spec(session, content_fixture, run_id="r50")
        calls: list[str] = []

        class _SpyLLM(MOCK_LLM.__class__):
            def complete(self, messages, run_id):
                calls.append(messages[0]["content"])
                return super().complete(messages, run_id)

        trace = ProduceTrace()
        ClosedTagProducer().produce(spec, _SpyLLM(), MOCK_EMBEDDER,
                                    trace=trace)
        sizes = [len(_parse_candidate_block(prompt)[1])
                 for prompt in calls
                 if _DIR_NAME_IDS[_parse_candidate_block(prompt)[0]]
                 == "dir_genre"]
        rows = trace.snapshot()["candidates"]
        counter = Counter(row["batch"] for row in rows
                          if row["dir_id"] == "dir_genre")
        return sizes, dict(counter)

    assert _genre_batches("per_dir") == ([4, 4, 4], {0: 4, 1: 4, 2: 4})
    assert _genre_batches("global") == ([5, 5, 2], {0: 5, 1: 5, 2: 2})


def test_closed_selection_invalid_dir_loses_guarantee(session, content_fixture,
                                                       monkeypatch):
    """v10 有效目录保底：组内最高 Sf ≤ Z 的目录失去保底资格，席位让给
    全局补足的高分条目。

    Z=0.7（测试用值拉开档位）：dir_genre 两条 A=5/E=5（Sf∈[0.8,1.0]）、
    dir_mood 一条 A=4/E=1（Sf=0.2·Semb+0.375≤0.575<0.7）。M=2：旧语义
    mood 保底占席 → {genre 最高, tag_004}；新语义 mood 无资格、genre
    次高经补足进榜 → genre 组内 Sf 前二。
    """
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_selection_threshold=0.7))
    spec = _build_spec(session, content_fixture, run_id="r60",
                       policy=GenerationPolicy(max_tags=2))
    responses = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},
            {"tag_id": "tag_002", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},
        ],
        "dir_mood": [
            {"tag_id": "tag_004", "applicability": _app(4),
             "strengths": _evi(1, 1, 1)},
        ],
    }
    out = ClosedTagProducer().produce(spec, _ScriptedLLM(responses),
                                      MOCK_EMBEDDER)
    # 前提（镜像现算）：mood 唯一条目 Sf < 0.7
    candidates = recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=50)
    semb = {c.tag_id: c.score for c in candidates}

    def _sf(item: dict) -> float:
        sev = (0.3 * (item["strengths"]["content"]["score"] - 1) / 4
               + 0.3 * (item["strengths"]["scene"]["score"] - 1) / 4
               + 0.4 * (item["strengths"]["frame"]["score"] - 1) / 4)
        return (0.2 * semb[item["tag_id"]]
                + 0.5 * (item["applicability"]["score"] - 1) / 4 + 0.3 * sev)

    assert _sf(responses["dir_mood"][0]) < 0.7
    genre_ranked = sorted(responses["dir_genre"], key=_sf, reverse=True)
    # mood 失去保底资格 → 席位由 genre 次高（全局补足）顶替
    assert {t.tag_id for t in out} == {genre_ranked[0]["tag_id"],
                                       genre_ranked[1]["tag_id"]}
    scores = [t.relevance_score for t in out]
    assert scores == sorted(scores, reverse=True)


def test_closed_produce_per_dir_budget_trims_candidates(session, content_fixture,
                                                         monkeypatch):
    """per_dir 分派：预算裁剪可观察——dir_a 31 条只送余弦前 10 进 prompt。

    k=1（policy max_tags=1），R=5，G=5，λ=6，T_D=50 → T=5，D=5（含默认
    两目录与 29 条边界目录），N_R=1，B_0=1；dir_a/dir_b B=1+30//30=2 →
    C=10，dir_d B=1+29//30=1 → C=5（λ 边界档），dir_genre/dir_mood B=1 →
    C=3。global 路径会送 31 条全量——可分辨。批大小 5：dir_a/dir_b 各 2
    批，prompt 并集 = 该目录预算条目。
    """
    _seed_library(dirs=_DEFAULT_DIRS + _BIG_DIRS,
                  extra_dirs=[dict(_ASSET_DIR)], extra=list(_ASSET_TAGS),
                  extra_tags=_BIG_TAGS)
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_recall_mode="per_dir",
                                         closed_batch_size=5))
    spec = _build_spec(session, content_fixture, run_id="r40",
                       policy=GenerationPolicy(max_tags=1))
    calls: list[str] = []

    class _SpyLLM(MOCK_LLM.__class__):
        def complete(self, messages, run_id):
            calls.append(messages[0]["content"])
            return super().complete(messages, run_id)

    ClosedTagProducer().produce(spec, _SpyLLM(), MOCK_EMBEDDER)

    budgets = {"dir_genre": 3, "dir_mood": 3, "dir_a": 10, "dir_b": 10,
               "dir_d": 5}
    global_recall = recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=99)
    prompts_by_dir: dict[str, set[str]] = {}
    for prompt in calls:
        dir_name, member_ids = _parse_candidate_block(prompt)
        dir_id = _DIR_NAME_IDS[dir_name]
        prompts_by_dir.setdefault(dir_id, set()).update(member_ids)
    # 只有 P 内目录建组（asset 与空目录出局）
    assert set(prompts_by_dir) == set(budgets)
    for dir_id, cap in budgets.items():
        members = [c for c in global_recall if c.dir_id == dir_id]
        assert prompts_by_dir[dir_id] == {c.tag_id for c in members[:cap]}


def test_closed_produce_per_dir_zero_cap_raises(session, content_fixture,
                                                monkeypatch):
    """T_D=0 → 全部 C_i=0 → 候选空 → 沿用「候选标签为空」显式失败。"""
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_recall_mode="per_dir",
                                         closed_recall_per_dir_cap=0))
    spec = _build_spec(session, content_fixture, run_id="r41")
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

    def complete(self, messages, run_id):
        prompt = messages[0]["content"]
        if not prompt.startswith("## 影片基调标签自由生成"):
            self.judge_calls.append(prompt)
        return self._inner.complete(messages, run_id)


def test_closed_produce_per_dir_genleg_outside_p_dropped(
        session, content_fixture, monkeypatch):
    """per_dir P 滤网：生成腿映射到 asset 目录的候选在合并后被剔除——
    不建组、不出现在任何 prompt、不进 trace 候选册。"""
    _seed_library_with_asset()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_recall_mode="per_dir",
                                         closed_batch_size=50,
                                         closed_generate_recall=True,
                                         closed_generate_recall_count=5,
                                         closed_generate_recall_min_cos=0.45))
    spec = _build_spec(session, content_fixture, run_id="r42")
    embedder = _GenLegAssetEmbedder()
    responses = {
        "dir_genre": [{"tag_id": "tag_001", "applicability": _app(5),
                       "strengths": _evi(5, 5, 5)}],
        "dir_mood": [{"tag_id": "tag_004", "applicability": _app(5),
                      "strengths": _evi(5, 5, 5)}],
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
    assert llm.judge_calls, "至少一组判定调用应发生"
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
                policy=None, closed_config: object | None = None
                ) -> GenerationSpec:
    """按 runner 职责模拟组装：渲染 closed prompt（候选分组由 produce 注入）。

    四层重构 Task 3 起模板为本地常量（get_prompt），session 仅随签名保留。
    closed_config（run_config 注入用例，2026-12）：None = 生产链回落形态，
    非 None 透传 spec（评测链起跑定格快照的等价注入形态）。
    """
    library = try_load_library()
    policy = policy or GenerationPolicy()
    prompt_text = render_prompt(
        get_prompt("closed"),
        content=_render_content_text(content_fixture),
    )
    return GenerationSpec(
        task_id="t1", asset_id=content_fixture.asset.asset_id,
        content=content_fixture, policy=policy,
        prompt_text=prompt_text, run_id=run_id, library=library,
        closed_config=closed_config,
    )


class _ScriptedLLM:
    """按目录组返回固定判定结果（从候选标签块的目录行取目录名映射回
    dir_id）。

    候选块是文本行（v2：tag_block 渲染，非 JSON）：先切出块再取目录行。
    """

    def __init__(self, responses: dict[str, list[dict]]):
        self._responses = responses

    def complete(self, messages, run_id):
        dir_name, _tag_ids = _parse_candidate_block(
            messages[0]["content"])
        dir_id = _DIR_NAME_IDS[dir_name]
        return LLMResponse(
            content=json.dumps({"tags": self._responses[dir_id]},
                               ensure_ascii=False),
            usage={}, raw={}, ok=True)


def test_closed_produce_end_to_end(session, content_fixture):
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r2")
    out = ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)
    assert out and all(t.origin == "catalog" and t.tag_id for t in out)
    assert all(t.confidence >= 0.7 for t in out) and len(out) <= 10
    assert any(t.tag_id == "tag_001" for t in out)  # 必选中 run_id（r2）
    # catalog 来源：candidate_* 恒为 None；目录与挂载点来自库
    assert all(t.candidate_type is None and t.candidate_description is None
               for t in out)
    assert all(t.dir_id in {"dir_genre", "dir_mood"} for t in out)
    assert all(t.target_type == "content" and t.target_id
               == content_fixture.asset.asset_id for t in out)
    # 不编造目录外标签
    assert {t.tag_id for t in out} <= {tid for tid, *_ in _LIB_TAGS}


def test_closed_produce_groups_by_directory(session, content_fixture,
                                            monkeypatch):
    """候选按目录分组、逐组调用 LLM：每组 prompt 含一个候选标签块，结果合并。

    spy 记录每次 llm.complete 的 prompt：断言调用次数 = 目录组数、每组
    只含本组标签、块带目录名称/描述与标签行（tag_id/名称/描述/别名）、
    prompt 首尾与渲染后正文逐字一致（候选块插在「## 影视内容」前）。
    批大小固定放大（50 > 组成员数），每组只发一批——本测聚焦分组语义，
    分批切分由 test_closed_produce_batches_within_group 专测。
    """
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=50))
    spec = _build_spec(session, content_fixture, run_id="r2")
    library = try_load_library()

    calls: list[str] = []

    class _SpyLLM(MOCK_LLM.__class__):
        def complete(self, messages, run_id):
            calls.append(messages[0]["content"])
            return super().complete(messages, run_id)

    out = ClosedTagProducer().produce(spec, _SpyLLM(), MOCK_EMBEDDER)
    assert out  # 合并各组结果非空

    # 召回候选的目录集合 = 分组组数 = LLM 调用数（批大小 50 → 每组一批）
    candidates = recall_candidates(
        library, MOCK_EMBEDDER, embed_content_texts(content_fixture),
        top_k=50)
    dir_ids = {c.dir_id for c in candidates}
    assert len(calls) == len(dir_ids) >= 2

    # 渲染正文的头尾（候选块插中间：头 = 导语，尾 = 原文「## 影视内容」
    # 起的正文，含前导空行）
    idx_spec = spec.prompt_text.find("\n\n## 影视内容\n")
    spec_head = spec.prompt_text[:idx_spec]
    spec_tail = spec.prompt_text[idx_spec:]

    by_id = {c.tag_id: c for c in candidates}
    seen_tags: set[str] = set()
    for prompt in calls:
        head, _, _rest = prompt.partition("\n\n## 候选标签\n")
        assert head == spec_head  # 导语在前、逐字不变
        idx = prompt.find("\n\n## 影视内容\n")
        assert prompt[idx:] == spec_tail  # 原文「## 影视内容」起逐字不变
        dir_name, member_ids = _parse_candidate_block(prompt)
        directory = library.directory(_DIR_NAME_IDS[dir_name])
        section = prompt.split("## 候选标签\n", 1)[1].split(
            "\n\n## 影视内容", 1)[0]
        assert f"目录：{directory.dir_name}" in section.splitlines()
        assert f"目录描述：{directory.description}" in section.splitlines()
        assert member_ids == [c.tag_id for c in candidates
                              if c.dir_id == directory.dir_id]
        for line in section.splitlines():
            if line.startswith("- tag_id："):
                tag_id = line.split("：", 1)[1].split(" ", 1)[0]
                candidate = by_id[tag_id]
                # 标签行带名称，随后缩进行带描述（别名无则省略）
                assert candidate.tag_name in line
                assert (f"  标签描述：{candidate.description}"
                        in section.splitlines())
        assert section.count("  标签描述：") == len(member_ids)
        seen_tags |= set(member_ids)
    # 全部候选都恰好进了某一组
    assert seen_tags == {c.tag_id for c in candidates}


def test_closed_produce_batches_within_group(session, content_fixture,
                                             monkeypatch):
    """组内分批（v5）：批大小 2 下每目录按召回序连续切片、逐批调用。

    批次感知 scripted LLM：按候选块内标签行子集查表回放
    （_ScriptedLLM 按目录回放、不感知批次，无法验证切分）。断言：
    每目录调用数 = ceil(成员数/2)、各批目录信息一致且标签行为连续切片、
    并集 = 组成员；批只切调用，组级合并（门控 A≥4 + tag_id 去重保最高
    分）语义不变。
    """
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=2))
    spec = _build_spec(session, content_fixture, run_id="r5",
                       policy=GenerationPolicy(max_tags=2))
    # dir_genre 3 条 → 2 批；dir_mood 3 条 → 2 批。tag_001/tag_005 的
    # Sapp/Sevi 拉满（A=5,E=5）组内最高；A=3 的 4 条被门控（A≥4）丢弃。
    # 全局 M=2：两组各出 1 条保底胜者恰填满 M。若错做成"逐批截断"或
    # 门控沿用 A≥3，3 条分 2 批、6 条全存活 → 输出多于 2 条，断言可分辨
    responses = {
        "tag_001": [{"tag_id": "tag_001", "applicability": _app(5),
                     "strengths": _evi(5, 5, 5)}],
        "tag_002": [{"tag_id": "tag_002", "applicability": _app(3),
                     "strengths": _evi(3, 3, 3)}],
        "tag_003": [{"tag_id": "tag_003", "applicability": _app(3),
                     "strengths": _evi(3, 3, 3)}],
        "tag_004": [{"tag_id": "tag_004", "applicability": _app(3),
                     "strengths": _evi(3, 3, 3)}],
        "tag_005": [{"tag_id": "tag_005", "applicability": _app(5),
                     "strengths": _evi(5, 5, 5)}],
        "tag_006": [{"tag_id": "tag_006", "applicability": _app(3),
                     "strengths": _evi(3, 3, 3)}],
    }

    class _BatchScriptedLLM:
        """按批内 tag_id 回放（批次感知）：记录 prompt 供切分断言。"""

        def __init__(self):
            self.calls: list[str] = []

        def complete(self, messages, run_id):
            prompt = messages[0]["content"]
            self.calls.append(prompt)
            _dir_name, tag_ids = _parse_candidate_block(prompt)
            items = [dict(row) for tag_id in tag_ids
                     for row in responses[tag_id]]
            return LLMResponse(content=json.dumps({"tags": items},
                                                  ensure_ascii=False),
                               usage={}, raw={}, ok=True)

    llm = _BatchScriptedLLM()
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    library = try_load_library()
    candidates = recall_candidates(
        library, MOCK_EMBEDDER, embed_content_texts(content_fixture),
        top_k=50)
    group_order = list(dict.fromkeys(c.dir_id for c in candidates))

    # 每目录调用数 = ceil(成员数/2)，全局总调用数 = 各目录批数之和
    calls_by_dir: dict[str, list[list[str]]] = {d: [] for d in group_order}
    idx_spec = spec.prompt_text.find("\n\n## 影视内容\n")
    spec_head = spec.prompt_text[:idx_spec]
    spec_tail = spec.prompt_text[idx_spec:]
    for prompt in llm.calls:
        head, _, _rest = prompt.partition("\n\n## 候选标签\n")
        assert head == spec_head
        idx = prompt.find("\n\n## 影视内容\n")
        assert prompt[idx:] == spec_tail
        dir_name, tag_ids = _parse_candidate_block(prompt)
        directory = library.directory(_DIR_NAME_IDS[dir_name])
        assert directory is not None
        assert len(tag_ids) <= 2
        calls_by_dir[directory.dir_id].append(tag_ids)
    for dir_id in group_order:
        members = [c for c in candidates if c.dir_id == dir_id]
        batches = calls_by_dir[dir_id]
        assert len(batches) == -(-len(members) // 2)  # ceil
        # 各批标签行为召回序连续切片，并集恰为组成员
        sliced = [tag_id for batch in batches for tag_id in batch]
        assert sliced == [c.tag_id for c in members]
        assert len(set(sliced)) == len(sliced)  # 无跨批重复

    # 合并后门控：两组各留全场 Sf 最高的 tag_001/tag_005（跨批竞争胜出，
    # 证明门控与去重发生在组级合并之后而非逐批）；期望值用镜像召回 Semb 现算
    semb = {c.tag_id: c.score for c in candidates}
    for tid in ("tag_001", "tag_005"):
        expected_sf = 0.2 * semb[tid] + 0.5 * 1.0 + 0.3 * 1.0
        row = next(t for t in out if t.tag_id == tid)
        assert row.relevance_score == pytest.approx(expected_sf)
    assert [t.tag_id for t in out] == ["tag_001", "tag_005"]


def test_closed_produce_scores_and_selects_globally(session, content_fixture):
    """终分 Sf 全局降序、max_tags=1 时组保底间按 Sf 竞争截断。

    期望值不手算 mock 余弦：用与 produce 同口径的镜像召回拿 Semb，按
    Sf = 0.2·Semb + 0.5·Sapp + 0.3·Sevi 现算（mock 确定性）。
    """
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r3",
                       policy=GenerationPolicy(max_tags=1))
    responses = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(3),
             "strengths": _evi(5, 5, 5)},
            {"tag_id": "tag_002", "applicability": _app(4),
             "strengths": _evi(4, 4, 4)},
            {"tag_id": "tag_003", "applicability": _app(5),
             "strengths": _evi(2, 2, 2)},
        ],
        "dir_mood": [
            {"tag_id": "tag_004", "applicability": _app(4),
             "strengths": _evi(3, 3, 3)},
            {"tag_id": "tag_005", "applicability": _app(5),
             "strengths": _evi(4, 4, 4, {
                 content_fixture.content.scenes[0].scene_id: "场景摘要",
             })},
        ],
    }

    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER)
    # 镜像召回：与 produce 同参数，拿每个候选的 Semb（mock 确定性）
    candidates = recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=50)
    semb = {c.tag_id: c.score for c in candidates}

    def _sf(item: dict) -> float:
        # v8：Sevi 为三模态融合分（默认权重 0.3/0.3/0.4）
        sev = (0.3 * (item["strengths"]["content"]["score"] - 1) / 4
               + 0.3 * (item["strengths"]["scene"]["score"] - 1) / 4
               + 0.4 * (item["strengths"]["frame"]["score"] - 1) / 4)
        return 0.2 * semb[item["tag_id"]] \
            + 0.5 * (item["applicability"]["score"] - 1) / 4 + 0.3 * sev

    # 门控 A≥4：tag_001（A=3）整条丢弃；两组各剩 tag_002/tag_003 与
    # tag_004/tag_005，全局 M=1 → 两组保底按 Sf 竞争，只留最高 1 条
    gated = [it for group in responses.values()
             for it in group if it["applicability"]["score"] >= 4]
    winner = max(gated, key=_sf)
    assert [t.tag_id for t in out] == [winner["tag_id"]]
    assert len(out) == 1
    # Sf 与标签成对（relevance_score）；confidence 为三模态融合 Sevi
    assert out[0].relevance_score == pytest.approx(_sf(winner))
    assert out[0].confidence == pytest.approx(
        0.3 * (winner["strengths"]["content"]["score"] - 1) / 4
        + 0.3 * (winner["strengths"]["scene"]["score"] - 1) / 4
        + 0.4 * (winner["strengths"]["frame"]["score"] - 1) / 4)
    # Sf 理论值域 [0.375, 1]：A=4 保底 0.5·0.75
    assert 0.375 <= out[0].relevance_score <= 1.0
    # 带场景 evidence 的判定完整落行（解析契约：scene_id → 场景时间轴展开）
    if winner["tag_id"] == "tag_005":
        scene = content_fixture.content.scenes[0]
        assert out[0].evidence == [Evidence(
            scene_id=scene.scene_id,
            start_ms=scene.time_range.start_ms,
            end_ms=scene.time_range.end_ms,
            description="场景摘要",
        )] * 3  # _evi(entries) 同条目进三模态节 → 展平后 3 条


def test_closed_produce_global_selection_rules(session, content_fixture):
    """全局选择规则：每组保底 1 条 + 剩余按 Sf 降序补足 M−N。"""
    _seed_library()
    # 设计：高分组（dir_genre）3 条全过门控、低分组（dir_mood）只有 1 条
    # 过门控作组代表。M=3：两组代表保底（每组最高分），第三条从剩余 2 条
    # 中取全局 Sf 最高——即使它来自高分组、低分组的组内次高不顶替它。
    spec = _build_spec(session, content_fixture, run_id="r5",
                       policy=GenerationPolicy(max_tags=3))
    responses = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},  # 全场最高
            {"tag_id": "tag_002", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},  # 与 001 同 API 分，
            #  胜负取决于 Semb——不做假设，断言从镜像召回现算
            {"tag_id": "tag_003", "applicability": _app(4),
             "strengths": _evi(4, 4, 4)},  # 组内垫底
        ],
        "dir_mood": [
            # 组代表候选 tag_004：A=4/三模态 4，但 dir_mood 只有它过门控，
            #  即使全局 Sf 低于 dir_genre 次高，组保底也必须保它
            {"tag_id": "tag_004", "applicability": _app(4),
             "strengths": _evi(4, 4, 4)},
            {"tag_id": "tag_005", "applicability": _app(3),
             "strengths": _evi(5, 5, 5)},  # 门控外：丢弃
        ],
    }
    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER)
    candidates = recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=50)
    semb = {c.tag_id: c.score for c in candidates}

    def _sf(item: dict) -> float:
        sev = (0.3 * (item["strengths"]["content"]["score"] - 1) / 4
               + 0.3 * (item["strengths"]["scene"]["score"] - 1) / 4
               + 0.4 * (item["strengths"]["frame"]["score"] - 1) / 4)
        return (0.2 * semb[item["tag_id"]]
                + 0.5 * (item["applicability"]["score"] - 1) / 4 + 0.3 * sev)

    gated = [it for g in responses.values() for it in g
             if it["applicability"]["score"] >= 4]
    assert len(out) == 3
    # 低分组代表 tag_004 必在：组保底不受高分组次高挤压
    assert {t.tag_id for t in out} == {"tag_001", "tag_002", "tag_004"}
    # 另外两条 = dir_genre 的组最高与次高（本场景恰为组内 Sf 前二）
    genre_top2 = sorted(
        (it for it in responses["dir_genre"] if it["applicability"]["score"] >= 4),
        key=_sf, reverse=True)[:2]
    assert {t.tag_id for t in out} == {it["tag_id"] for it in genre_top2} | {"tag_004"}
    # 输出整体按 Sf 降序（入库行序 = 相关度降序口径）
    scores = [t.relevance_score for t in out]
    assert scores == sorted(scores, reverse=True)

    def _sevi(item: dict) -> float:
        return (0.3 * (item["strengths"]["content"]["score"] - 1) / 4
                + 0.3 * (item["strengths"]["scene"]["score"] - 1) / 4
                + 0.4 * (item["strengths"]["frame"]["score"] - 1) / 4)

    for row in out:
        src = next(it for it in gated if it["tag_id"] == row.tag_id)
        assert row.relevance_score == pytest.approx(_sf(src))
        # confidence = 三模态融合 Sevi（与 Sf 里的 Sevi 项同口径）
        assert row.confidence == pytest.approx(_sevi(src))


def test_closed_produce_groups_compete_when_exceeding_max(
        session, content_fixture):
    """N>M：组保底间按 Sf 竞争截断，严格不超 M，且不再补入。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r6",
                       policy=GenerationPolicy(max_tags=1))
    responses = {
        "dir_genre": [{"tag_id": "tag_003", "applicability": _app(5),
                       "strengths": _evi(1, 1, 1)}],
        "dir_mood": [{"tag_id": "tag_004", "applicability": _app(5),
                      "strengths": _evi(5, 5, 5)}],
    }
    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER)
    # tag_004 的 Sf = 0.2·Semb + 0.5 + 0.3 ≥ 0.8；tag_003 的 Sevi=0，
    # Sf 上界 0.2 + 0.5 + 0 = 0.7 < 0.8 → 保底竞争 tag_004 胜出
    assert [t.tag_id for t in out] == ["tag_004"]
    assert len(out) == 1  # 严格 ≤ M


def test_closed_produce_fabricated_id_filtered_before_scoring(
        session, content_fixture):
    """编造 tag_id 在打分前剔除：不占组保底名额，次高真实标签顶替入选。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r7",
                       policy=GenerationPolicy(max_tags=10))
    responses = {
        "dir_genre": [
            # 编造 id 给满分：若参与选择会抢走本组唯一保底名额
            {"tag_id": "tag_fake", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},
            {"tag_id": "tag_001", "applicability": _app(4),
             "strengths": _evi(4, 4, 4)},
        ],
        "dir_mood": [
            # 越组引用（tag_001 属 dir_genre）：同样前置剔除，不重复入选
            {"tag_id": "tag_001", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},
            {"tag_id": "tag_004", "applicability": _app(4),
             "strengths": _evi(4, 4, 4)},
        ],
    }
    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER)
    # tag_fake 丢弃；dir_genre 保底 = tag_001；dir_mood 的越组 tag_001 被剔，
    # 保底 = tag_004 → 全局 {tag_001, tag_004}，tag_001 只出现一次
    assert {t.tag_id for t in out} == {"tag_001", "tag_004"}
    assert [t.tag_id for t in out].count("tag_001") == 1


def test_closed_produce_parse_retry_recovers(
        session, content_fixture, caplog, monkeypatch):
    """v7 组级解析重试：某组首次返回缺键元素 → 记 warning 后带提示重调
    本组一次，重试返回合法 → 任务不失败，该组正常贡献，其他组零重调。

    同一场景顺带钉 llm_raw 行语义：解析重试批的原始输出只存成功份
    （parse_retried=True 且 content == 重试成功那份全文，首败原文仅存留于
    warning 日志，不进任何 trace 载荷）；快照批次行不带 content（llm_raw
    只经 raw_rows 落盘，不进 raw_results、不进 API 载荷）。

    批大小 50（整组一批）：断言的是"组级"重试次数；默认批大小 1 下每
    标签一批，调用计数会变成批数×重试，无法验证组级语义。"""
    import logging

    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=50))
    spec = _build_spec(session, content_fixture, run_id="r11",
                       policy=GenerationPolicy(max_tags=10))
    good = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(4),
             "strengths": _evi(4, 4, 4)}],
        "dir_mood": [
            {"tag_id": "tag_004", "applicability": _app(4),
             "strengths": _evi(4, 4, 4)}],
    }
    good_text = json.dumps({"tags": good["dir_genre"]}, ensure_ascii=False)

    class _FlakyLLM(_ScriptedLLM):
        """dir_genre 首次返回缺 applicability 的坏元素，重调返回合法；
        dir_mood 始终合法（用调用计数区分，与 run_id 无关）。"""

        def __init__(self):
            super().__init__(good)
            self.calls: dict[str, int] = {}
            self.retry_prompt: str | None = None

        def complete(self, messages, run_id):
            dir_name, _tag_ids = _parse_candidate_block(
                messages[0]["content"])
            dir_id = _DIR_NAME_IDS[dir_name]
            self.calls[dir_id] = self.calls.get(dir_id, 0) + 1
            if dir_id == "dir_genre" and self.calls[dir_id] == 1:
                # 复现线上失败形态：缺 applicability 键（合法 JSON 非截断，
                # 键控形态合规——失败点在元素缺键而非顶层形态）
                return LLMResponse(
                    content=json.dumps(
                        {"tags": [{"tag_id": "tag_001",
                                   "strengths": _evi(5, 5, 5)}]},
                        ensure_ascii=False),
                    usage={}, raw={}, ok=True)
            if "不符合契约" in messages[0]["content"]:
                self.retry_prompt = messages[0]["content"]
            return super().complete(messages, run_id)

    llm = _FlakyLLM()
    trace = ProduceTrace()
    with caplog.at_level(logging.WARNING,
                         logger="tagplatform.services.generation.closed.producer"):
        out = ClosedTagProducer().produce(spec,
                                          llm, MOCK_EMBEDDER, trace=trace)
    # 重试后该组正常贡献：两组标签都在，任务未失败
    assert {t.tag_id for t in out} == {"tag_001", "tag_004"}
    # 坏组恰好调了 2 次（1 次失败 + 1 次重试），好组 1 次（零重调）
    assert llm.calls == {"dir_genre": 2, "dir_mood": 1}
    # 首次解析失败有 warning（含 dir_id 与错误语义）
    assert any("解析失败" in r.message and "dir_genre" in r.message
               for r in caplog.records)
    # 重试 prompt = 原 prompt + 格式纠正提示（候选块仍在可解析区）
    assert llm.retry_prompt is not None
    dir_name, _tag_ids = _parse_candidate_block(llm.retry_prompt)
    assert _DIR_NAME_IDS[dir_name] == "dir_genre"
    # llm_raw 只存成功份：重试组 parse_retried=True 且 content 为重试成功
    # 那份全文（非首败原文），行键集固定；好组零重试
    rows = trace.raw_rows()
    genre = [r for r in rows if r["dir_id"] == "dir_genre"]
    assert len(genre) == 1 and genre[0]["parse_retried"] is True
    assert genre[0]["content"] == good_text
    assert genre[0]["n"] == 3
    assert set(genre[0]) == {"dir_id", "batch", "n", "parse_retried",
                             "content"}
    mood = [r for r in rows if r["dir_id"] == "dir_mood"]
    assert mood[0]["parse_retried"] is False  # 好组零重试
    # 快照批次行不带原始输出
    assert all("content" not in b for b in trace.snapshot()["batches"])


def test_closed_produce_parse_retry_exhaustion_raises(
        session, content_fixture, monkeypatch):
    """v7 重试耗尽：连续两次坏输出 → 抛 LLMParseError，消息含 dir_id 与
    最后一次原始输出摘录（任务 error 字段可定位是哪个组、什么输出）。

    批大小 50（整组一批）：默认 1 下每个单标签批都会坏、都会重试，调用
    计数与错误消息的组语义断言无法成立。"""
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=50))
    spec = _build_spec(session, content_fixture, run_id="r12",
                       policy=GenerationPolicy(max_tags=10))
    bad = {"tags": [{"tag_id": "tag_001", "strengths": _evi(5, 5, 5)}]}

    class _AlwaysBadLLM(_ScriptedLLM):
        def __init__(self):
            super().__init__({})
            self.calls: dict[str, int] = {}

        def complete(self, messages, run_id):
            dir_name, _tag_ids = _parse_candidate_block(
                messages[0]["content"])
            dir_id = _DIR_NAME_IDS[dir_name]
            self.calls[dir_id] = self.calls.get(dir_id, 0) + 1
            return LLMResponse(
                content=json.dumps(bad, ensure_ascii=False),
                usage={}, raw={}, ok=True)

    llm = _AlwaysBadLLM()
    with pytest.raises(LLMParseError, match=r"dir_(genre|mood)") as excinfo:
        ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    # 坏组恰好重试了一次（2 次调用）后放弃
    assert len(llm.calls) == 1 and list(llm.calls.values()) == [2]
    failed_dir = next(iter(llm.calls))
    assert failed_dir in str(excinfo.value)
    # 错误消息含最后一次原始输出摘录（坏元素文本在内，可对账定位）
    assert "重试后仍解析失败" in str(excinfo.value)
    assert "applicability" in str(excinfo.value)


def _seed_scoped_library() -> None:
    """三目录库：dir_genre/dir_mood（content）+ dir_char（character）。"""
    _seed_library(extra_dirs=[{
        "dir_id": "dir_char", "parent_id": None, "level": 1,
        "dir_name": "角色标签", "dir_type": "dir_dynamic",
        "applicable_scope": "character", "description": "角色原型与人设",
        "aliases": []}], extra_tags=[
        ("tag_101", "英雄", "dir_char", "承担主线使命的正派角色")])


def test_closed_produce_unmountable_dropped_before_selection(
        session, content_fixture, caplog, monkeypatch):
    """v6 前置修复：挂载失败的判定在全局选择**前**淘汰，不占 M 名额。

    复现线上"选满 30 只出 28"：角色目录标签在多角色内容上解析不出唯一
    挂载点。M=2 时若仍按老流程（先选后排挂载），tag_101 会以组头身份占走
    一个名额再被丢弃，输出只剩 1 条；前置后由可挂载的组头顶替，输出 2 条。
    分值设计让胜负与 mock Semb 无关：A5/E5 组 Sf ∈ [0.6, 1.0]、A4/E1 组
    ∈ [0.175, 0.575]，区间不重叠，结果确定。

    v10 钉 global：本测前提是 scene/character scope 目录**被召回并打分**
    （per_dir 模式 P 只含 content 目录，挂载分支无从触发）。

    同一场景顺带钉 trace 采集点 6：淘汰结局如实入册——tag_101 记
    "unmountable" 且 sf 有值（淘汰发生在打分之后），两个入选组头记
    "kept"。
    """
    import logging

    _seed_scoped_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_recall_mode="global"))
    # 多角色场景：character scope 定位不到唯一角色（挂载必败）
    for scene in content_fixture.content.scenes:
        scene.character_ids = ["char_a", "char_b"]
    spec = _build_spec(session, content_fixture, run_id="r9",
                       policy=GenerationPolicy(max_tags=2))
    responses = {
        # 角色目录组头：全局最高分，老流程必占 M 名额后被丢弃
        "dir_char": [
            {"tag_id": "tag_101", "applicability": _app(5),
             "strengths": _evi(5, 5, 5, {"scene_001": "主角孤胆"})}],
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)}],
        "dir_mood": [
            {"tag_id": "tag_004", "applicability": _app(4),
             "strengths": _evi(1, 1, 1)}],
    }
    trace = ProduceTrace()
    with caplog.at_level(logging.INFO, logger="tagplatform.services.generation.closed.producer"):
        out = ClosedTagProducer().produce(spec,
                                          _ScriptedLLM(responses),
                                          MOCK_EMBEDDER, trace=trace)
    # tag_101 挂载失败在前置阶段淘汰：M=2 名额由两个可挂载组头占满
    assert len(out) == 2
    assert {t.tag_id for t in out} == {"tag_001", "tag_004"}
    assert all(t.target_type == "content" for t in out)
    # 淘汰有 warning、选择完成有 INFO 汇总（两类丢弃各可追溯一条日志）
    assert any("解析不出挂载点" in r.message for r in caplog.records)
    assert any("闭环全局选择完成" in r.message for r in caplog.records)
    # trace 如实记录淘汰结局与 Sf（淘汰发生在打分之后，sf 必有值）
    by_id = {c["tag_id"]: c for c in trace.snapshot()["candidates"]}
    assert by_id["tag_101"]["outcome"] == "unmountable"
    assert by_id["tag_101"]["sf"] is not None
    assert by_id["tag_001"]["outcome"] == "kept"
    assert by_id["tag_004"]["outcome"] == "kept"


def test_closed_produce_unmountable_scene_unknown_evidence_backfills(
        session, content_fixture, monkeypatch):
    """v6 前置修复（scene 维度）：证据引用未知场景 → 挂载失败前置淘汰，
    M=1 名额回填给次高的可挂载组头（老流程会选它占位后再丢，输出 0 条）。

    v10 钉 global：前提是 scene scope 目录被召回打分（per_dir 的 P 只含
    content 目录，本测在 per_dir 下会因前提消失而"空转通过"——断言仍
    成立但已不再检验挂载路径）。"""
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_recall_mode="global"))
    _seed_library(extra_dirs=[{
        "dir_id": "dir_scene", "parent_id": None, "level": 1,
        "dir_name": "名场面", "dir_type": "dir_dynamic",
        "applicable_scope": "scene", "description": "具体情节事件",
        "aliases": []}], extra_tags=[
        ("tag_201", "剧情反转", "dir_scene", "关键时刻的情节反转")])
    spec = _build_spec(session, content_fixture, run_id="r10",
                       policy=GenerationPolicy(max_tags=1))
    responses = {
        # 全局最高分，但证据场景不存在 → 挂载不出 scene 挂载点
        "dir_scene": [
            {"tag_id": "tag_201", "applicability": _app(5),
             "strengths": _evi(5, 5, 5, {"scene_999": "不存在的场景"})}],
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(4),
             "strengths": _evi(1, 1, 1)}],
        "dir_mood": [],
    }
    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER)
    # tag_201 前置淘汰，M=1 回填给 tag_001（老流程：tag_201 占位后丢弃 → 空）
    assert [t.tag_id for t in out] == ["tag_001"]
    assert out[0].target_type == "content"


def test_closed_produce_ignores_unknown_scene_key(session, content_fixture,
                                                  caplog):
    """v4 evidences 场景 map 的未知键：warning + 跳过，任务不失败。

    spec D1：map 键 = 正文中已有 scene_id（模型侧契约），真实输出可能
    引用不存在场景——挂载层沿用忽略语义（warning + 跳过该证据）。content
    scope 目录的挂载不依赖场景证据：标签照常产出，scene_999 证据不
    出现在挂载 Evidence 列表。
    """
    import logging

    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r2",
                       policy=GenerationPolicy(max_tags=10))
    responses = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(5),
             "strengths": _evi(5, 5, 5, {"scene_999": "不存在的场景"})},
        ],
        "dir_mood": [],
    }
    with caplog.at_level(logging.WARNING,
                         logger="tagplatform.services.generation.closed.producer"):
        out = ClosedTagProducer().produce(spec, _ScriptedLLM(responses),
                                          MOCK_EMBEDDER)
    # 任务不失败、标签照常产出（content scope 挂载不依赖场景证据）
    assert [t.tag_id for t in out] == ["tag_001"]
    # scene_999 证据不出现在挂载证据里（唯一键未知 → Evidence 列表为空）
    assert out[0].evidence == []
    assert any("引用未知场景" in r.message and "scene_999" in r.message
               for r in caplog.records)


def test_closed_produce_title_only_empty_evidence_maps(session,
                                                       content_fixture,
                                                       caplog):
    """title-only 内容（无场景行）：三模态 evidences 皆空 map，产出正常。

    v4 下 evidences 为场景键控 map——无场景行（title + 摘要、scenes 为
    空）时 mock 端无键可挂、自然输出三模态空 map（D3 合法形态），producer
    端挂载空证据照常出 content 行，无 warning 炸链。r2：哈希门必选中
    tag_001（与 end-to-end 用例同 run_id），产出非空防假绿。
    """
    import logging

    _seed_library()
    content = content_fixture.model_copy(deep=True)
    content.content.scenes = []  # title + 摘要，无场景行
    spec = _build_spec(session, content, run_id="r2")
    judgments: list[str] = []

    class _RespSpyLLM(MOCK_LLM.__class__):
        """记录判定批的原始输出文本（断言 mock 端 map 形态）。"""

        def complete(self, messages, run_id):
            resp = super().complete(messages, run_id)
            if "## 候选标签" in str(messages[0]["content"]):
                judgments.append(resp.content)
            return resp

    with caplog.at_level(logging.WARNING,
                         logger="tagplatform.services.generation.closed.producer"):
        out = ClosedTagProducer().produce(spec, _RespSpyLLM(), MOCK_EMBEDDER)
    # 产出正常：r2 哈希门必选中 tag_001（与 end_to_end 用例同 run_id，非空
    # 防假绿；同 run_id 下选中集合与有无场景行无关——哈希只掺 run_id+tag_id）
    assert out and any(t.tag_id == "tag_001" for t in out)
    # mock 三模态 evidences 皆为空 map（无场景行 → 无键可挂，D3 合法）
    assert judgments
    parsed = [it for text in judgments for it in parse_closed_output(text)]
    assert parsed and all(
        it["strengths"][m]["evidences"] == {}
        for it in parsed for m in ("content", "scene", "frame"))
    # 挂载证据为空、无 warning 炸链（无未知场景/解析失败告警）
    assert all(t.evidence == [] for t in out)
    assert not caplog.records


def test_closed_produce_gate_drops_applicability_below_four(
        session, content_fixture):
    """门控 G：Sapp<0.75（A≤3）→ G=0 整条丢弃；A=4 恰在门线上保留。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r4",
                       policy=GenerationPolicy(max_tags=10))
    responses = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(4),
             "strengths": _evi(5, 5, 5)},
            {"tag_id": "tag_002", "applicability": _app(3),
             "strengths": _evi(5, 5, 5)},
        ],
        "dir_mood": [
            {"tag_id": "tag_004", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},
            {"tag_id": "tag_005", "applicability": _app(1),
             "strengths": _evi(5, 5, 5)},
        ],
    }
    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER)
    # max_tags=10 富余：A∈{1,3} 被丢只能因门控，A=4 恰好放行
    assert {t.tag_id for t in out} == {"tag_001", "tag_004"}
    semb = {c.tag_id: c.score for c in recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=50)}
    by_tag = {t.tag_id: t for t in out}
    # 权重算术显式展开：Sf = 0.2·Semb + 0.5·((4−1)/4) + 0.3·Sevi_fused，
    # Sevi_fused = 0.3·1 + 0.3·1 + 0.4·1（三模态全 5 分 → 融合 1.0）
    assert by_tag["tag_001"].relevance_score == pytest.approx(
        0.2 * semb["tag_001"] + 0.5 * 0.75 + 0.3 * 1.0)
    assert by_tag["tag_001"].confidence == pytest.approx(1.0)


def test_closed_produce_dedups_repeated_judgments(session, content_fixture):
    """同组重复判定同一标签：只保留最高分一条，不产生重复行。"""
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r8",
                       policy=GenerationPolicy(max_tags=10))
    responses = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(4),
             "strengths": _evi(4, 4, 4)},
            # 同标签重复判定、分数更低 → 被去重
            {"tag_id": "tag_001", "applicability": _app(4),
             "strengths": _evi(2, 2, 2)},
        ],
        "dir_mood": [
            {"tag_id": "tag_004", "applicability": _app(4),
             "strengths": _evi(4, 4, 4)},
            # 同标签重复判定、分数更高 → 覆盖前一条
            {"tag_id": "tag_004", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},
        ],
    }
    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER)
    assert [t.tag_id for t in out].count("tag_001") == 1
    assert [t.tag_id for t in out].count("tag_004") == 1
    candidates = recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=50)
    semb = {c.tag_id: c.score for c in candidates}
    by_tag = {t.tag_id: t for t in out}
    # tag_004 保留的是高分判定：Sf 用 A=5/三模态全 5 现算（Sevi=1.0）
    assert by_tag["tag_004"].relevance_score == pytest.approx(
        0.2 * semb["tag_004"] + 0.5 * 1.0 + 0.3 * 1.0)
    assert by_tag["tag_004"].confidence == pytest.approx(1.0)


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
    """来源目录的候选召回后剔除：不建组、不调 LLM、不出现在产出。

    库里三个目录（静态 + 动态 + 来源目录），来源目录挂两条会被召回的
    标签（镜像召回先证明确实召回了它们），produce 后断言：LLM 调用次数
    = 非来源目录组数、没有任何 prompt 提到来源目录或其标签、产出里没有
    来源目录标签（即便 ScriptedLLM 想返回它也不行——组都不存在）。

    批大小放大（50 > 组成员数）每组只发一批：本测聚焦来源目录过滤语义，
    调用数 = 组数；分批切分由 test_closed_produce_batches_within_group 专测
    """
    dir_def, dir_tags, dir_id, (name_a, name_b) = _SOURCE_DIR_CASES[dir_type]
    _seed_library(dirs=_DEFAULT_DIRS + [dict(dir_def)],
                  extra=list(dir_tags))
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=50))
    spec = _build_spec(session, content_fixture, run_id="r2")
    library = try_load_library()
    tag_ids = {t["tag_id"] for t in dir_tags}

    # 前置：来源目录的两条标签确实在召回范围内（过滤发生在 produce 内）
    recalled = recall_candidates(
        library, MOCK_EMBEDDER, embed_content_texts(content_fixture), top_k=50)
    assert {c.tag_id for c in recalled} >= tag_ids
    source_ids = {c.tag_id for c in recalled if c.dir_id == dir_id}
    assert source_ids == tag_ids

    calls: list[str] = []

    class _SpyLLM(MOCK_LLM.__class__):
        def complete(self, messages, run_id):
            calls.append(messages[0]["content"])
            return super().complete(messages, run_id)

    out = ClosedTagProducer().produce(spec, _SpyLLM(), MOCK_EMBEDDER)

    # 只为非来源目录建组调 LLM（静态 + 动态 = 2 组）
    assert len(calls) == 2
    group_dirs = {_DIR_NAME_IDS[_parse_candidate_block(p)[0]] for p in calls}
    assert group_dirs == {"dir_genre", "dir_mood"}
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


# ---- parse_closed_output：模式 A 契约校验（v4 strengths 拍平 + evidences 场景 map） ----


def _ev_dict(sc: int, ss: int, sf: int,
             entries: dict[str, str] | None = None) -> dict:
    """与 _evi 同构的显式字面量（解析层测试不经过 _evi，避免同源假绿）。

    v4：三模态节各含 score 与 evidences 场景 map（sid → 证据文字，
    entries 同进三模态节）；entries 缺省为空 map（D3：空 map 合法）。"""
    entries = entries or {}
    return {
        "content": {"score": sc, "evidences": dict(entries)},
        "scene": {"score": ss, "evidences": dict(entries)},
        "frame": {"score": sf, "evidences": dict(entries)},
    }


def test_parse_closed_keyed_contract():
    """键控契约：合法 = 顶层恰含 "tags" 键的对象、值为数组（v3 起不变）。

    2026-12-11 评测实锤（run-20261211-120540-0ce3）：json_object 模式下
    端点退化返回裸 {}（123/980），旧解析把「无键空对象」容忍为「未选中
    任何标签」，静默吞掉 34% 批次判定（3 部电影 0 标签）。契约收紧后
    裸 {} 与历史键名漂移（selected_tags/result 等共 268 次）全部落
    LLMParseError → v7 重试 → 持续失败任务响亮失败。
    """
    good = json.dumps({"tags": [
        {"tag_id": "tag_001",
         "applicability": {"score": 5, "reason": "高度符合标签定义"},
         "strengths": _ev_dict(4, 4, 4)}]}, ensure_ascii=False)
    items = parse_closed_output(good)
    assert items[0]["tag_id"] == "tag_001"
    # 空选择 = 合法零判定（本批所有候选均不适用）
    assert parse_closed_output('{"tags": []}') == []
    # 围栏包裹照剥（生产实测 Qwen 行为）
    assert parse_closed_output(f"```json\n{good}\n```")[0]["tag_id"] == "tag_001"
    # 裸 {}（端点退化形态）→ 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output("{}")
    # 历史键名漂移形态 → 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output('{"selected_tags": []}')
    with pytest.raises(LLMParseError):
        parse_closed_output('{"result": []}')
    # 裸数组（旧契约形态）→ 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output("[]")
    # 多键 → 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output('{"tags": [], "reasoning": "空"}')
    # tags 值非列表 → 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output('{"tags": "x"}')
    # 单判定对象直返（历史 79/980）→ 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps(
            {"tag_id": "x", "applicability": {"score": 4, "reason": "r"},
             "strengths": _ev_dict(4, 4, 4)}))


def test_parse_closed_rejects_duplicate_key_merge():
    """同一对象内重复键（多标签块合并形态）→ 拒绝（v3.1，2026-12-13）。

    run-20261212-100914-a02b 实锤：json_object 模式下 Qwen 偶发把多个
    标签块挤进 tags 数组的**同一个元素**——同一对象内重复出现
    "tag_id"/"applicability"/"strengths" 键。json.loads 默认保留最后一个键，
    产物恰好是合法单标签 → 校验放行 → 静默吞判定：该 run 50/300 批次
    受影响、624 个判定只剩 525（被吞的 99 个 gt≥0.2 命中率 67% 还高于留下
    的 59%）。重复键须抛 LLMParseError → v7 重试链重调。v4 起钩子天然
    保护 evidences 场景 map 的 scene 键（同对象重复键同一把尺子）。
    """
    # 生产形态：两个标签块的键拼进同一个对象（合法 JSON、键重复）
    merged = ('{"tags": [{"tag_id": "1020", "applicability": '
              '{"score": 4, "reason": "符合"}, '
              '"strengths": ' + json.dumps(_ev_dict(5, 5, 4)) + '}, '
              '"tag_id": "529", "applicability": '
              '{"score": 3, "reason": "略符合"}, '
              '"strengths": ' + json.dumps(_ev_dict(3, 3, 3)) + '}]}')
    with pytest.raises(LLMParseError):
        parse_closed_output(merged)
    # 嵌套层重复键（模态节内）同一把尺子拒绝
    nested = ('{"tags": [{"tag_id": "x", "applicability": '
              '{"score": 4, "reason": "r"}, "strengths": '
              '{"content": {"score": 4, "score": 5, "evidences": {}}, '
              '"scene": {"score": 4, "evidences": {}}, '
              '"frame": {"score": 4, "evidences": {}}}]}]}')
    with pytest.raises(LLMParseError):
        parse_closed_output(nested)
    # evidences 场景 map 内重复 scene 键（v4 新落网点）同样拒绝
    dup_scene = ('{"tags": [{"tag_id": "x", "applicability": '
                 '{"score": 4, "reason": "r"}, "strengths": '
                 '{"content": {"score": 4, "evidences": '
                 '{"scene_001": "a", "scene_001": "b"}}, '
                 '"scene": {"score": 4, "evidences": {}}, '
                 '"frame": {"score": 4, "evidences": {}}}]}]}')
    with pytest.raises(LLMParseError):
        parse_closed_output(dup_scene)
    # 顶层重复 tags 键同样拒绝（v4 模板排他语义的解析侧防线）
    with pytest.raises(LLMParseError):
        parse_closed_output('{"tags": [], "tags": []}')
    # 正常多标签（各自独立数组元素、无重复键）不受影响
    fine = json.dumps({"tags": [
        {"tag_id": "1020", "applicability": {"score": 4, "reason": "符合"},
         "strengths": _ev_dict(5, 5, 4)},
        {"tag_id": "529", "applicability": {"score": 3, "reason": "略符合"},
         "strengths": _ev_dict(3, 3, 3)},
    ]}, ensure_ascii=False)
    assert len(parse_closed_output(fine)) == 2


def test_parse_closed_rejects_v3_shape():
    """v4 起旧形态一律拒绝（spec §5 左列）：三处宽容兜底随结构删除（D5）。

    - 嵌套 evidence 对象（三模态节各含 evidence_strength + evidences 数组）
      → 缺 strengths 键拒绝；
    - 元素级 evidences 别名（值为 dict 的旧键名漂移兜底形态）→ 同样拒绝；
    - 节级单数 evidence 键（数组别名兜底形态）→ 缺 evidences 键拒绝。
    """
    # v3 完整形态（spec §5 表左列）
    v3 = json.dumps({"tags": [
        {"tag_id": "529", "applicability": 4,
         "evidence": {
             "content": {"evidence_strength": 4,
                         "evidences": [{"scene_id": "scene_002",
                                        "evidence": "剧情级证据文字"}]},
             "scene": {"evidence_strength": 5,
                       "evidences": [{"scene_id": "scene_004",
                                      "evidence": "场景级证据文字"}]},
             "frame": {"evidence_strength": 4,
                       "evidences": [{"scene_id": "scene_007",
                                      "evidence": "画面级证据文字"}]},
         }}]}, ensure_ascii=False)
    with pytest.raises(LLMParseError, match="缺少键"):
        parse_closed_output(v3)
    # 元素级 evidences 别名（值 = v3 嵌套对象）：v4 无此兜底
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "8", "applicability": {"score": 4, "reason": "r"},
             "evidences": _ev_dict(4, 4, 4)}]}, ensure_ascii=False))
    # 节级单数 evidence 键（v3 数组别名）：v4 无此兜底
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "9", "applicability": {"score": 3, "reason": "r"},
             "strengths": {
                 "content": {"score": 4,
                             "evidence": [{"scene_id": "scene_054",
                                           "evidence": "马头威胁"}]},
                 "scene": {"score": 4, "evidences": {}},
                 "frame": {"score": 4, "evidences": {}},
             }}]}, ensure_ascii=False))


def test_parse_closed_bad_structure():
    with pytest.raises(LLMParseError):
        parse_closed_output('{"not": "a list"}')  # 非 tags 键
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x"}]}))  # 缺键
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "strengths": _ev_dict(4, 4, 4)}]}))  # 缺 applicability
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": {"score": 6, "reason": "r"},
             "strengths": _ev_dict(4, 4, 4)}]}))  # applicability.score 越界
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": {"score": 4.5, "reason": "r"},
             "strengths": _ev_dict(4, 4, 4)}]}))  # score 非整数
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": {"score": True, "reason": "r"},
             "strengths": _ev_dict(4, 4, 4)}]}))  # score 为 bool（int 子类）
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": {"score": 4},
             "strengths": _ev_dict(4, 4, 4)}]}))  # applicability 缺 reason
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": {"score": 4, "reason": "  "},
             "strengths": _ev_dict(4, 4, 4)}]}))  # reason strip 后为空
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": 4,
             "strengths": _ev_dict(4, 4, 4)}]}))  # applicability 非对象
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": {"score": 4, "reason": "r"},
             "strengths": _ev_dict(4, 6, 4)}]}))  # 模态分越界
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": {"score": 4, "reason": "r"},
             "strengths": {"content": {"score": 4, "evidences": {}},
                           # 缺 frame 模态节
                           "scene": {"score": 4, "evidences": {}}}}]}))
    with pytest.raises(LLMParseError):
        # evidences 非对象（v3 数组形态）→ 拒绝
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": {"score": 4, "reason": "r"},
             "strengths": {
                 "content": {"score": 4, "evidences": [
                     {"scene_id": "s1", "evidence": "数组形态"}]},
                 "scene": {"score": 4, "evidences": {}},
                 "frame": {"score": 4, "evidences": {}}}}]},
            ensure_ascii=False))
    with pytest.raises(LLMParseError):
        # map 值空串（strip 后非空）
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": {"score": 4, "reason": "r"},
             "strengths": _ev_dict(4, 4, 4, {"scene_001": "  "})},
        ]}, ensure_ascii=False))
    with pytest.raises(LLMParseError):
        # map 键空串
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": {"score": 4, "reason": "r"},
             "strengths": _ev_dict(4, 4, 4, {"": "证据文字"})},
        ]}, ensure_ascii=False))
    with pytest.raises(LLMParseError):
        parse_closed_output("not json at all")  # 非 JSON 文本


def test_parse_closed_happy_path():
    items = parse_closed_output(json.dumps({"tags": [
        {"tag_id": "tag_001", "applicability": {"score": 5, "reason": "高度符合"},
         "strengths": _ev_dict(4, 4, 4, {"scene_001": "开场悬念"})},
        # 边界值 [1,5] 双侧含端点；空 evidences map 合法（D3）
        {"tag_id": "tag_002", "applicability": {"score": 1, "reason": "基本不符"},
         "strengths": _ev_dict(1, 1, 1)},
    ]}, ensure_ascii=False))
    assert items[0]["tag_id"] == "tag_001"
    assert (items[0]["strengths"]["content"]["evidences"]["scene_001"]
            == "开场悬念")
    assert items[1]["applicability"]["score"] == 1
    assert items[1]["strengths"]["frame"]["score"] == 1


def test_parse_closed_strips_markdown_code_fence():
    # 生产实测（2026-11-20 e2e，Qwen3.8-27B temperature=0.7）：模型会把 JSON
    # 包进 ```json 围栏，裸 json.loads 在首字符反引号上抛
    # "Expecting value: line 1 column 1 (char 0)" → 任务失败。
    # 围栏出现与否随采样波动（同 payload 上一次裸 JSON、这一次带围栏）。
    body = json.dumps({"tags": [
        {"tag_id": "tag_001", "applicability": {"score": 5, "reason": "高度符合"},
         "strengths": _ev_dict(4, 4, 4, {"scene_001": "开场悬念"})},
    ]}, ensure_ascii=False)
    fenced = f"```json\n{body}\n```"
    assert parse_closed_output(fenced)[0]["tag_id"] == "tag_001"
    # 无语言标注的裸围栏同样要剥
    bare = f"```\n{body}\n```"
    assert parse_closed_output(bare)[0]["tag_id"] == "tag_001"
    # 围栏前后有模型补充的空白也要容忍
    padded = f"\n{fenced}\n"
    assert parse_closed_output(padded)[0]["tag_id"] == "tag_001"


def test_parse_closed_rejects_non_tags_wrapper_keys():
    """键控契约：单键包装仅认 "tags"——其他键名一律拒绝。

    2026-12-11 前的线上实测键名漂移五态：tags 543 / selected_tags 220 /
    results 10 / result 3 / selected 1（980 批）；契约显式写明键名后收敛
    为 tags 唯一，漂移形态落 LLMParseError → v7 重试（提示含键名纠正）。
    """
    item = {"tag_id": "tag_001",
            "applicability": {"score": 4, "reason": "符合"},
            "strengths": _ev_dict(4, 4, 4)}
    items = parse_closed_output(json.dumps({"tags": [item]}, ensure_ascii=False))
    assert items == [item]
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"selected_tags": [item]},
                                       ensure_ascii=False))
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"result": [item]},
                                       ensure_ascii=False))
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps({"tags": [item], "warnings": []},
                                       ensure_ascii=False))  # 多键


def test_parse_closed_flat_format_rejected():
    """旧扁平四键输出（顶层 evidence_strength/evidences 列表）→ 严格
    报错触发重试：v4 契约下顶层必须有 strengths 对象；打分口径已变，
    静默放行旧格式会按缺键崩溃或算错融合 Sevi。"""
    with pytest.raises(LLMParseError, match="缺少键"):
        parse_closed_output(json.dumps({"tags": [
            {"tag_id": "x", "applicability": {"score": 4, "reason": "r"},
             "evidence_strength": 4, "evidences": []},
        ]}, ensure_ascii=False))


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


def test_parse_closed_int_tag_id_normalized():
    """嵌套容忍钉住：数字型 tag_id（LLM 常把 571 返回为 int）自动转 str。

    spec 裁决：顶层形态严格化的同时，嵌套层既有容忍（int tag_id 转换）
    显式保留——本钉防止未来重构静默删除该转换。
    """
    items = parse_closed_output(json.dumps({"tags": [
        {"tag_id": 571, "applicability": {"score": 4, "reason": "r"},
         "strengths": _ev_dict(4, 4, 4)}]}))
    assert items[0]["tag_id"] == "571" and isinstance(items[0]["tag_id"], str)


def test_closed_produce_empty_selection_no_retry(
        session, content_fixture, monkeypatch):
    """`{"tags": []}` = 合法零判定（本批均不适用）：不触发 v7 重试。

    批级调用恰一次（解析成功即 break）；全空选择产出 0 条、任务不失败
    ——与「裸 {} 落重试」的退化路径分界。
    """
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=50))
    spec = _build_spec(session, content_fixture, run_id="r13",
                       policy=GenerationPolicy(max_tags=10))
    calls: list[str] = []

    class _EmptySelectionLLM(_ScriptedLLM):
        def __init__(self):
            super().__init__({})  # 路由经父类，本类只包空选择
            self.by_dir: dict[str, int] = {}

        def complete(self, messages, run_id):
            dir_name, _tag_ids = _parse_candidate_block(
                messages[0]["content"])
            dir_id = _DIR_NAME_IDS[dir_name]
            self.by_dir[dir_id] = self.by_dir.get(dir_id, 0) + 1
            calls.append(messages[0]["content"])
            return LLMResponse(content='{"tags": []}', usage={}, raw={},
                               ok=True)

    llm = _EmptySelectionLLM()
    out = ClosedTagProducer().produce(spec, llm, MOCK_EMBEDDER)
    assert out == []
    # 每组恰一次调用（空选择合法，零重试）；重试特征串从未出现
    assert all(count == 1 for count in llm.by_dir.values()) and llm.by_dir
    assert not any("不符合契约" in prompt for prompt in calls)


def test_closed_template_tags_contract():
    """模板 v4 输出契约文案钉住：prompt/hint/parse 三方同口径键控。

    v4 配套（spec 2026-12-13 §4）：模板内嵌双标签完整示例（演示元素
    边界与输出止于一个 tags 数组——型 1 边界滑倒/型 2 尾随第二个 tags
    键的 prompt 解药）、空选择二选一排他表述与每模态 evidences 键上限。
    字面花括号按白名单纪律 {{ }} 双写转义，断言钉**渲染后**文本——模型
    实际看到的那份；重试提示描述同一契约（templates.py 既有注释：解析
    端与重试描述两侧必须同改）。
    """
    from tagplatform.capabilities.prompts import render_prompt
    from tagplatform.capabilities.prompts.templates import (
        CLOSED_RETRY_HINT, CLOSED_TEMPLATE_TEXT)
    rendered = render_prompt(CLOSED_TEMPLATE_TEXT, content="正文")
    # v4 键名在场（示例 JSON 键形）：strengths 拍平 + evidences 场景 map；
    # 双标签示例在场（恰两处 "tag_id"）且演示空 evidences 对象
    assert '"strengths"' in rendered and '"evidences"' in rendered
    assert rendered.count('"tag_id"') == 2
    assert '{}' in rendered
    # 空选择二选一排他表述（型 2 解药）与证据键上限（D7）
    assert '二选一' in rendered
    assert '不要在输出末尾追加第二个 tags 键' in rendered
    assert '至多' in rendered and '3 个键' in rendered
    assert '{"tags": []}' in rendered  # 二选一的空选择支
    # 重试提示 v4 同口径：新键名 + 二选一句；v3.1 独立元素句保留
    # （合并形态实锤 run-20261212-100914-a02b，重试提示须明说独立元素）
    assert 'strengths' in CLOSED_RETRY_HINT
    assert '恰含 "tags" 键' in CLOSED_RETRY_HINT
    assert '独立' in CLOSED_RETRY_HINT and '重复' in CLOSED_RETRY_HINT
    assert '二选一' in CLOSED_RETRY_HINT
    assert int(ClosedTagProducer.prompt_version) == 4


def test_closed_template_example_parses():
    """守卫：模板内嵌双标签示例与 v4 契约逐键一致（防手工转义括号数错）。

    render_prompt 是 str.format 语义——示例 JSON 的每个字面花括号都必须
    源码双写 {{ }}，手工转录数错一个即渲染出非法示例、模型照抄即全线
    LLMParseError。本测试把「示例逐键合法」变成机器保证：从渲染后文本
    的「输出示例」标记之后截出完整 JSON 子串（括号配平扫描，进字符串
    状态跳过引号内字符；标记行文案自含 }， { 边界演示——非 JSON 的
    配平候选跳过，取第一个解析为 JSON 对象的子串），交
    parse_closed_output 以与真实输出同一把尺子校验。
    """
    from tagplatform.capabilities.prompts import render_prompt
    from tagplatform.capabilities.prompts.templates import CLOSED_TEMPLATE_TEXT

    def extract_example(marker: str) -> str:
        """标记之后第一个可配平且解析为 JSON 对象的花括号子串。"""
        begin = rendered.index(marker) + len(marker)
        for start, ch in enumerate(rendered):
            if ch != "{" or start < begin:
                continue
            depth, in_str, escape = 0, False, False
            for i in range(start, len(rendered)):
                c = rendered[i]
                if in_str:
                    if escape:
                        escape = False
                    elif c == "\\":
                        escape = True
                    elif c == '"':
                        in_str = False
                elif c == '"':
                    in_str = True
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            candidate = rendered[start:i + 1]
                            if isinstance(json.loads(candidate), dict):
                                return candidate
                        except json.JSONDecodeError:
                            pass
                        break  # 配平但非 JSON 对象（文案花括号）→ 下一候选
            # depth 未归零（未闭合）→ 换下一个 { 候选
        raise AssertionError(f"「{marker}」之后截不到可解析的 JSON 示例")

    rendered = render_prompt(CLOSED_TEMPLATE_TEXT, content="正文")
    items = parse_closed_output(extract_example("输出示例"))
    assert len(items) == 2  # 双标签示例：恰好两个独立元素


# ---------------------------------------------------------------- 管线追踪（funnel trace）


def _seed_funnel_library() -> None:
    """漏斗全场景单目录库：dir_genre 下挂 tag_001..tag_004 四条候选。

    全漏斗一测需要"同目录 4 条可挂载候选"（组保底胜者 kept、同组次优
    m_cap、A=3 门控、模型未提及），默认两目录库每目录只有 3 条，凑不出
    "4 候选单批"，故按本文件 write_library 直落模式（如 asset 目录用例）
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
    """单目录 4 候选的全漏斗：五类结局各就各位，产出行为不变。

    判定给 3 条（A=5 保留、A=5 落选 m_cap、A=3 门控）+ 1 条不提
    + 1 条编造 id tag_999（A=5）；max_tags=1：同目录两条可挂载，证据
    分差锁死胜负（tag_001 三模态全 5 → Sevi=1.0，tag_004 全 1 → Sevi=0，
    Sf 区间 [0.8,1.0] 对 [0.5,0.7] 不重叠，与 mock Semb 取值无关），
    次优者落 m_cap。批大小放大（50 > 4）：单目录单批，batches[0].n == 4、
    编造 id 只记一次。
    """
    _seed_funnel_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=50))
    spec = _build_spec(session, content_fixture, run_id="r20",
                       policy=GenerationPolicy(max_tags=1))
    responses = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},   # 组内最高 → kept
            {"tag_id": "tag_004", "applicability": _app(5),
             "strengths": _evi(1, 1, 1)},   # 可挂载但名额被截 → m_cap
            {"tag_id": "tag_002", "applicability": _app(3),
             "strengths": _evi(3, 3, 3)},   # 门控不过 → gate
            {"tag_id": "tag_999", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},   # 编造 id → fabricated
        ],  # tag_003 刻意不提 → unmentioned
    }
    trace = ProduceTrace()
    out = ClosedTagProducer().produce(spec,
                                      _ScriptedLLM(responses), MOCK_EMBEDDER,
                                      trace=trace)
    snap = trace.snapshot()
    by_id = {c["tag_id"]: c for c in snap["candidates"]}
    assert by_id["tag_001"]["outcome"] == "kept"
    assert by_id["tag_001"]["sf"] is not None and by_id["tag_001"]["applicability"] == 5
    assert by_id["tag_002"]["outcome"] == "gate"      # A=3
    assert by_id["tag_003"]["outcome"] == "unmentioned"  # 模型没提
    assert by_id["tag_004"]["outcome"] == "m_cap"     # 挂载成但没选上
    assert snap["fabricated"] == ["tag_999"]          # 编造 id
    assert snap["batches"][0]["n"] == 4 and snap["max_tags"] == 1
    assert len(out) == 1                              # 行为不变：只出 1 条


def test_produce_trace_none_matches_no_trace(session, content_fixture,
                                             monkeypatch):
    """生产路径零漂移（全局红线）：传 trace 与不传的两次 produce 输出全等。

    同一 _ScriptedLLM 双跑：trace=ProduceTrace() 与缺省（None）各跑一次，
    ProducedTag 列表逐项全等（dataclass 结构等值）——采集器必须纯旁观；
    双跑都非空且含门控/编造路径，等值不是"双方恒空"的假绿。
    """
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=50))
    spec = _build_spec(session, content_fixture, run_id="r22",
                       policy=GenerationPolicy(max_tags=5))
    responses = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},
            {"tag_id": "tag_fake", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},  # 编造 id：采集路径也要走过
            {"tag_id": "tag_002", "applicability": _app(3),
             "strengths": _evi(3, 3, 3)},  # 门控丢弃
        ],
        "dir_mood": [
            {"tag_id": "tag_004", "applicability": _app(4),
             "strengths": _evi(1, 1, 1)},
        ],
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
    """生成+判定双路由桩：生成 prompt 回固定词表，判定 prompt 按目录回放。"""

    def __init__(self, responses: dict[str, list[dict]],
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

    def complete(self, messages, run_id):
        prompt = messages[0]["content"]
        if prompt.startswith("## 影片基调标签自由生成"):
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
        dir_name, _tag_ids = _parse_candidate_block(prompt)
        dir_id = _DIR_NAME_IDS[dir_name]
        return LLMResponse(
            content=json.dumps({"tags": self._responses[dir_id]},
                               ensure_ascii=False),
            usage={}, raw={}, ok=True)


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
    spec = _build_spec(session, content_fixture, run_id="r30")
    embedder = _GenLegEmbedder()

    # 前置证明：向量腿（top_k=2）不含 tag_006——它只能来自生成腿
    vector_leg = recall_candidates(try_load_library(), embedder,
                                   embed_content_texts(content_fixture),
                                   top_k=2)
    assert {c.tag_id for c in vector_leg} == {"tag_001", "tag_002"}

    responses = {
        "dir_genre": [{"tag_id": "tag_001", "applicability": _app(5),
                       "strengths": _evi(5, 5, 5)}],
        "dir_mood": [{"tag_id": "tag_006", "applicability": _app(5),
                      "strengths": _evi(5, 5, 5)}],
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
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: _gen_leg_settings(
                            closed_generate_recall_min_cos=2.0,
                            recall_top_k_per_type=2))
    spec = _build_spec(session, content_fixture, run_id="r30")
    embedder = _GenLegEmbedder()

    # 前置证明：无 tone 的向量腿查询召回不到 tag_006
    vector_leg = recall_candidates(try_load_library(), embedder,
                                   embed_content_texts(content_fixture),
                                   top_k=2)
    assert {c.tag_id for c in vector_leg} == {"tag_001", "tag_002"}

    responses = {
        "dir_genre": [{"tag_id": "tag_001", "applicability": _app(5),
                       "strengths": _evi(5, 5, 5)}],
        "dir_mood": [{"tag_id": "tag_006", "applicability": _app(5),
                      "strengths": _evi(5, 5, 5)}],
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
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: _gen_leg_settings(
                            closed_generate_recall_min_cos=2.0))
    # r42：哈希门在候选池 {tag_001,tag_002,tag_004,tag_005} 中选中
    # {tag_001,tag_002,tag_005}，保证输出非空（非假绿）。
    spec = _build_spec(session, content_fixture, run_id="r42")
    out_on = ClosedTagProducer().produce(spec, MOCK_LLM,
                                          MOCK_EMBEDDER)
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=50,
                                         recall_top_k_per_type=2,
                                         closed_recall_mode="global"))
    spec2 = _build_spec(session, content_fixture, run_id="r42")
    out_off = ClosedTagProducer().produce(spec2, MOCK_LLM,
                                           MOCK_EMBEDDER)
    assert out_on == out_off and out_on  # 全等且非空（非假绿）


def test_generate_leg_transport_failure_degrades(session, content_fixture,
                                                 monkeypatch):
    """(d) 传输失败降级：一次调用不重试，produce 照常产出，无生成批。"""
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: _gen_leg_settings())
    spec = _build_spec(session, content_fixture, run_id="r32")

    class _FailGenLLM(MOCK_LLM.__class__):
        def complete(self, messages, run_id):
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
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: _gen_leg_settings())
    # r39：哈希门在候选池中选中 tag_004，保证向量腿输出非空（非假绿）。
    spec = _build_spec(session, content_fixture, run_id="r39")

    class _BadGenLLM:
        """生成 prompt 恒返回不可解析文本；判定 prompt 走 mock 分流。"""

        def __init__(self):
            self.gen_prompts: list[str] = []

        def complete(self, messages, run_id):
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
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_batch_size=50))
    spec = _build_spec(session, content_fixture, run_id="r34")

    class _GenSpyLLM(MOCK_LLM.__class__):
        def __init__(self):
            self.gen_prompts = 0

        def complete(self, messages, run_id):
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
    """回归锚（生产链红线）：closed_config=None 回落 settings 现值——与显式
    from_settings(settings) 注入的产出整行一致（sf/confidence/evidence_scores/
    tag_id/target 全字段，dataclass eq）。

    settings 刻意取非默认值（global 召回 + 批 50 + 非默认 evi 权重 + Z=0.6）：
    ClosedRunConfig 数据类缺省与 Settings 缺省在 producer 读点上几乎同值，
    只有非默认 settings 能分辨「回落源是 settings」而非「误用数据类缺省」。
    """
    _seed_library()
    settings = Settings(closed_recall_mode="global", closed_batch_size=50,
                        closed_evi_weights="0.5,0.25,0.25",
                        closed_selection_threshold=0.6)
    monkeypatch.setattr(closed_module, "get_settings", lambda: settings)
    responses = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(5),
             "strengths": _evi(5, 3, 1)},
            {"tag_id": "tag_002", "applicability": _app(4),
             "strengths": _evi(2, 4, 3)},
        ],
        "dir_mood": [
            {"tag_id": "tag_004", "applicability": _app(5),
             "strengths": _evi(4, 4, 4)},
        ],
    }
    llm = _ScriptedLLM(responses)
    out_none = ClosedTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r70",
                    closed_config=None),
        llm, MOCK_EMBEDDER)
    out_explicit = ClosedTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r70",
                    closed_config=from_settings(settings)),
        llm, MOCK_EMBEDDER)
    # 整行逐字段一致（含 relevance_score/confidence/evidence_scores/
    # target_*）；非空防「双方恒空」假绿。evi 权重回落源（settings 现值
    # 0.5/0.25/0.25 vs 数据类缺省 0.3/0.3/0.4）的分辨力就在这条整行相等：
    # tag_001/tag_002 模态评分不对称（5/3/1 与 2/4/3）→ Sevi 随权重分布
    # 漂移，None 误取数据类缺省即破相等
    assert out_none == out_explicit and out_none
    # 镜像现算一份 settings 现值（非默认 evi 权重）下的 Sevi/sf 数值锚：
    # 钉住「settings 权重下产出长这样」。注意 tag_004 三模态评分全 4
    # （对称）→ 任意和为 1 的权重分布下 Sevi/sf 同值——这两条断言不
    # 分辨 evi 权重回落源，分辨力全在上面的整行相等
    semb = {c.tag_id: c.score for c in recall_candidates(
        try_load_library(), MOCK_EMBEDDER,
        embed_content_texts(content_fixture), top_k=50)}
    row = next(t for t in out_none if t.tag_id == "tag_004")
    # 三模态全 4（s_m=0.75）→ Sevi = (0.5+0.25+0.25)·0.75 = 0.75；
    # A=5 → sf = 0.2·Semb + 0.5 + 0.3·0.75
    assert row.confidence == pytest.approx(0.75)
    assert row.relevance_score == pytest.approx(
        0.2 * semb["tag_004"] + 0.5 * 1.0 + 0.3 * 0.75)


def test_gate_threshold_changes_drop(session, content_fixture, monkeypatch):
    """门控阈值 per-run 可配：gate_threshold=0.25 时 A=2（Sapp=(2−1)/4=0.25
    不小于阈值，边界含端点）的判定进入输出；默认 0.75（等价 A<4）下同一
    判定被门控丢弃。

    两臂其余配置同值（ClosedRunConfig 数据类缺省 = Settings 缺省），差异
    只能来自 gate_threshold。
    """
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings", lambda: Settings())
    responses = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(2),
             "strengths": _evi(5, 5, 5)},
            {"tag_id": "tag_002", "applicability": _app(5),
             "strengths": _evi(4, 4, 4)},
        ],
        "dir_mood": [],
    }
    llm = _ScriptedLLM(responses)
    # 对照臂：默认门控 0.75 → A=2 整条丢弃（只出 A=5 的 tag_002）
    out_default = ClosedTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r71"), llm,
        MOCK_EMBEDDER)
    assert {t.tag_id for t in out_default} == {"tag_002"}
    # 低阈值臂：Sapp=0.25 不小于 0.25 → tag_001 放行（M=10 富余，rest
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
    A/E 互补设计——默认 (0.2,0.5,0.3) 下 A/E 满分的 tag_002（sf=0.86 对
    0.575）居首；极端权重下 Semb 满分的 tag_001（sf=0.9375 对 0.37）
    反超。两臂其余配置同值，胜负差异只能来自权重。
    """
    _seed_library()
    monkeypatch.setattr(closed_module, "get_settings", lambda: Settings())
    embedder = _SembPinnedEmbedder()
    responses = {
        # tag_001：A=4/E 全 1 → s_app=0.75、Sevi=0（默认 sf=0.2+0.375=0.575；
        # 极端 sf=0.9+0.0375=0.9375）
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(4),
             "strengths": _evi(1, 1, 1)},
            # tag_002：A=5/E 全 5 → s_app=1.0、Sevi=1.0（默认
            # sf=0.06+0.5+0.3=0.86；极端 sf=0.27+0.05+0.05=0.37）
            {"tag_id": "tag_002", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},
        ],
        "dir_mood": [],
    }
    llm = _ScriptedLLM(responses)
    out_default = ClosedTagProducer().produce(
        _build_spec(session, content_fixture, run_id="r72"), llm,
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


# ---- closed scorer v5 臂（Phase 1+2 Task 8：produce 端到端集成） ----
# 漏斗口径（拍板 1 全量打分）：v5 臂 trace 终局只有 gate/kept/m_cap——
# relevance 腿覆盖全部候选（"scored" 中间态被选择阶段覆盖回填），
# "unmentioned" 结构性不出现；legacy 臂既有 69 测即回归门。


def _v5_cfg(**overrides) -> ClosedRunConfig:
    """v5 臂配置快照：scorer="v5" + 评测 partial 同款键覆盖。"""
    return ClosedRunConfig(scorer="v5", **overrides)


# 8 候选池：默认两目录 6 条 + 追加 2 条（每目录 4 条，per_dir 预算
# C_i=min(25,50,4)=4 全量召回——候选池恰 8 条的确定性前提）
_V5_EXTRA_TAGS = [
    ("tag_007", "冷峻", "dir_genre", "克制疏离的影像气质"),
    ("tag_008", "治愈", "dir_mood", "温暖抚慰的情绪基调"),
]


def _produce_v5_with_mock(session, content_fixture, n_candidates=8,
                          cfg=None, *, llm=None, policy=None, trace=None,
                          run_id="rg83", extra_dirs=None, extra_tags=None):
    """v5 臂端到端 mock 链路（沿用本文件既有 _seed_library/_build_spec/
    MOCK_LLM/MOCK_EMBEDDER 夹具）。

    run_id 缺省 "rg83"：8 候选 relevance 哈希分全 4——默认门 0.75 下全
    过（Srel=0.75 不小于阈值）、gate_threshold=1.0 下全弃（0.75<1.0），
    两个方向的断言都可控。需 4/5 分值混合的漏斗用例显式传 run_id="rv5"。
    n_candidates 只向上追加（基线 6 条，<6 时按 6 计）；extra_dirs/
    extra_tags 透传 _seed_library（scope/目录类型扩展用例）。
    """
    _seed_library(extra_tags=_V5_EXTRA_TAGS[:max(0, n_candidates - 6)]
                  + list(extra_tags or []),
                  extra_dirs=extra_dirs)
    spec = _build_spec(session, content_fixture, run_id=run_id,
                       policy=policy,
                       closed_config=cfg if cfg is not None else _v5_cfg())
    return ClosedTagProducer().produce(
        spec, llm if llm is not None else MOCK_LLM, MOCK_EMBEDDER,
        trace=trace)


class _CallLogLLM:
    """记录每次调用 prompt 的 LLM 包装（v5 腿级调用面断言）。"""

    def __init__(self, inner):
        self._inner = inner
        self.prompts: list[str] = []

    def complete(self, messages, run_id):
        content = messages[0]["content"]
        self.prompts.append(content if isinstance(content, str)
                            else "\n".join(part.get("text", "")
                                           for part in content))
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
        assert tag.evidence and all(
            e.scene_id == content_fixture.content.scenes[0].scene_id
            for e in tag.evidence)
    # 排序 = sf 降序（入库行序既有口径）
    sfs = [t.relevance_score for t in produced]
    assert sfs == sorted(sfs, reverse=True)


def test_v5_all_gated_empty_output(session, content_fixture):
    """全门控（Review Focus 4）：gate_threshold=1.0 → 空输出、证据腿零调用。"""
    llm = _CallLogLLM(MOCK_LLM)
    produced = _produce_v5_with_mock(session, content_fixture,
                                     cfg=_v5_cfg(gate_threshold=1.0),
                                     llm=llm)
    assert produced == []
    # 证据腿零调用：唯一一次 LLM 调用是 relevance 腿（8 候选一批），
    # goal 节无证据腿标志短语（mock 的腿判别锚同源）
    assert len(llm.prompts) == 1
    assert "证据的充分程度" not in llm.prompts[0]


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


def test_v5_non_content_scope_dropped(session, content_fixture):
    """v5 Phase 1+2 只挂 content scope：非 content 候选在选择前丢弃不占名额。

    钉 global 召回（per_dir 的 P 滤网只含 content 目录，前提会消失）；
    scene 目录标签过 relevance/证据腿后在挂载点淘汰，trace 记
    "unmountable"（dropped_unmountable 口径），输出只剩 content 行。
    """
    scene_dir = {
        "dir_id": "dir_scene", "parent_id": None, "level": 1,
        "dir_name": "名场面", "dir_type": "dir_dynamic",
        "applicable_scope": "scene", "description": "具体情节事件",
        "aliases": []}
    trace = ProduceTrace()
    produced = _produce_v5_with_mock(
        session, content_fixture, cfg=_v5_cfg(recall_mode="global"),
        policy=GenerationPolicy(max_tags=2), trace=trace,
        extra_dirs=[scene_dir],
        extra_tags=[("tag_301", "剧情反转", "dir_scene",
                     "关键时刻的情节反转")])
    assert produced
    assert all(t.target_type == "content" for t in produced)
    assert all(t.dir_id in {"dir_genre", "dir_mood"} for t in produced)
    by_id = {c["tag_id"]: c for c in trace.snapshot()["candidates"]}
    assert by_id["tag_301"]["outcome"] == "unmountable"
    assert by_id["tag_301"]["sf"] is not None  # 淘汰发生在打分之后


def test_legacy_unchanged_selection_extraction(session, content_fixture):
    """selection.py 搬出后 legacy 全链路产出与搬出前一致——既有测试全绿即门。

    本测再钉一道直接锚（选择语义搬出后的可观察结果）：两目录各过门 2 条、
    M=2 → 每目录组头（组内最高 Sf）保底各占 1 席、行序 Sf 降序——5.5 的
    组保底/竞争截断语义经 selection.global_select 后不变。
    """
    _seed_library()
    spec = _build_spec(session, content_fixture, run_id="r80",
                       policy=GenerationPolicy(max_tags=2))
    responses = {
        "dir_genre": [
            {"tag_id": "tag_001", "applicability": _app(5),
             "strengths": _evi(5, 5, 5)},
            {"tag_id": "tag_002", "applicability": _app(4),
             "strengths": _evi(4, 4, 4)},
        ],
        "dir_mood": [
            {"tag_id": "tag_004", "applicability": _app(5),
             "strengths": _evi(4, 4, 4)},
            {"tag_id": "tag_005", "applicability": _app(4),
             "strengths": _evi(3, 3, 3)},
        ],
    }
    out = ClosedTagProducer().produce(spec, _ScriptedLLM(responses),
                                      MOCK_EMBEDDER)
    # 两目录组头各占 1 席：M=2 恰被保底填满（无补足席位）
    assert {t.tag_id for t in out} == {"tag_001", "tag_004"}
    assert {t.dir_id for t in out} == {"dir_genre", "dir_mood"}
    sfs = [t.relevance_score for t in out]
    assert sfs == sorted(sfs, reverse=True)
