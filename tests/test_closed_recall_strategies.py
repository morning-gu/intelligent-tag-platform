"""闭环召回策略运行器与均值组合器测试（闭环策略化 2026-12-23 T3）。

覆盖契约：
- combine_recall（spec §5.2 拍板 2）：池=各策略并集；某标签分数 = 对
  全部所选策略取均值、未被某策略召回计 0 分；序 = (-score, 首见序)；
  tag 元数据取首见行（分数换组合值）；
- run_full：eligible 内容标签全量、score 恒 1.0、库序；
- run_recall_strategies：generate 腿的 tone 并入向量腿查询（治「英文
  内容查询 vs 中文标签索引」跨语言余弦惩罚——与 v1 producer 行为同款）；
  llm_global/llm_per_dir 分支 T4 接入（本任务 NotImplementedError 骨架）。

夹具：临时 JSON 库（两目录 × 各 3 条 content scope 标签）+ 零向量
RecordingEmbedder（全零余弦 → 索引序稳定）。
"""

import numpy as np
import pytest

from conftest import MOCK_EMBEDDER

from tagplatform.services.generation.closed.recall import RecallCandidate
from tagplatform.services.generation.closed.recall_strategies import (
    RecallContext,
    combine_recall,
    run_recall_strategies,
)
from tagplatform.services.generation.closed.run_config import (
    RECALL_FULL,
    RECALL_GENERATE,
    RECALL_LLM_GLOBAL,
    RECALL_VECTOR_GLOBAL,
    RecallStrategySpec,
)
from tagplatform.services.tags.library import try_load_library
from tests.library_fixture import library_root, write_library

_DIRS = [
    {"dir_id": "dir_genre", "parent_id": None, "level": 1,
     "dir_name": "主类型", "dir_type": "dir_static",
     "applicable_scope": "content", "description": "故事类型", "aliases": []},
    {"dir_id": "dir_mood", "parent_id": None, "level": 1,
     "dir_name": "情绪基调", "dir_type": "dir_dynamic",
     "applicable_scope": "content",
     "description": "情绪与氛围", "aliases": []},
]
_TAGS = [
    ("tag_001", "悬疑", "dir_genre", "推理"),
    ("tag_002", "剧情", "dir_genre", "人物关系驱动"),
    ("tag_003", "动作", "dir_genre", "追逐打斗"),
    ("tag_004", "紧张", "dir_mood", "情绪紧绷"),
    ("tag_005", "温馨", "dir_mood", "柔和治愈"),
    ("tag_006", "压抑", "dir_mood", "低沉沉重"),
]


def _seed_two_dir_library() -> None:
    tags = [{"tag_id": tag_id, "dir_id": dir_id, "tag_name": name,
             "tag_type": "val_fixed", "description": desc,
             "status": "active"}
            for tag_id, name, dir_id, desc in _TAGS]
    write_library(library_root(), dirs=_DIRS, tags=tags)


def _cand(tag_id: str, score: float) -> RecallCandidate:
    return RecallCandidate(tag_id=tag_id, tag_name=tag_id,
                           tag_type="val_fixed", description="描述",
                           dir_id="dir_genre", scope="content", score=score)


class _RecordingEmbedder:
    """记录 embed 调用的零向量替身（全零余弦 → 召回序=索引序）。"""

    name = "recording"
    dim = 2

    def __init__(self) -> None:
        self.seen: list[list[str]] = []

    def embed(self, texts: list[str], *, role: str) -> np.ndarray:
        self.seen.append(list(texts))
        return np.zeros((len(texts), self.dim), dtype=np.float32)


# ---- combine_recall ----

def test_combine_mean_missing_zero():
    """两策略：A 双源 (0.6+0.4)/2=0.5、B 单源 0.8/2=0.4；序按分降序。"""
    combined = combine_recall([[_cand("A", 0.6)],
                               [_cand("B", 0.8), _cand("A", 0.4)]], 2)
    assert {c.tag_id: c.score for c in combined} == pytest.approx(
        {"A": 0.5, "B": 0.4})
    assert [c.tag_id for c in combined] == ["A", "B"]


def test_combine_single_source_full_score_when_n_equals_1():
    """单策略：分数原样（均值分母=1）。"""
    combined = combine_recall([[_cand("A", 0.6), _cand("B", 0.2)]], 1)
    assert {c.tag_id: c.score for c in combined} == pytest.approx(
        {"A": 0.6, "B": 0.2})


def test_combine_tie_first_seen():
    """同分 tie-break = 首见序（确定性，跨 run 稳定）。"""
    combined = combine_recall([[_cand("X", 0.5), _cand("Y", 0.5)]], 1)
    assert [c.tag_id for c in combined] == ["X", "Y"]


def test_combine_metadata_from_first_seen_row():
    """tag 元数据取首见行（同名标签两策略各自行——以先出现者为准）。"""
    first = RecallCandidate(tag_id="A", tag_name="首见名", tag_type="t",
                            description="首见描述", dir_id="dir_genre",
                            scope="content", score=0.6)
    second = RecallCandidate(tag_id="A", tag_name="后见名", tag_type="t",
                             description="后见描述", dir_id="dir_mood",
                             scope="content", score=0.4)
    combined = combine_recall([[first], [second]], 2)
    assert len(combined) == 1
    row = combined[0]
    assert row.tag_name == "首见名" and row.description == "首见描述"
    assert row.dir_id == "dir_genre"
    assert row.score == pytest.approx(0.5)


# ---- run_full / run_recall_strategies ----

def test_run_full_scores_one_library_order():
    """全量策略：eligible 内容标签全部返回、score 恒 1.0、库序。"""
    _seed_two_dir_library()
    ctx = RecallContext(library=try_load_library(), embedder=None,
                        spec=None, llm=None, dir_ids=None)
    candidates, tone = run_recall_strategies(
        [RecallStrategySpec(RECALL_FULL)], ctx,
        multiplier=5, per_dir_cap=50, batch=5, lambda_=6,
        generate_count=20, generate_min_cos=0.45, recall_top_k=50)
    assert tone == ""
    assert [c.tag_id for c in candidates] == [t[0] for t in _TAGS]
    assert all(c.score == 1.0 for c in candidates)
    assert all(c.scope == "content" for c in candidates)


def test_run_recall_strategies_tone_feeds_vector(monkeypatch):
    """generate 腿先跑，tone 并入向量腿查询列表（与 v1 producer 同款）。"""
    import tagplatform.services.generation.closed.recall_strategies as rs

    _seed_two_dir_library()
    embedder = _RecordingEmbedder()
    ctx = RecallContext(library=try_load_library(), embedder=embedder,
                        spec=None, llm=None, dir_ids=None)
    monkeypatch.setattr(
        rs, "generate_recall_candidates",
        lambda *args, **kwargs: ([], "赛博朋克霓虹雨夜"))
    candidates, tone = run_recall_strategies(
        [RecallStrategySpec(RECALL_GENERATE),
         RecallStrategySpec(RECALL_VECTOR_GLOBAL)],
        ctx, multiplier=5, per_dir_cap=50, batch=5, lambda_=6,
        generate_count=20, generate_min_cos=0.45, recall_top_k=50)
    assert tone == "赛博朋克霓虹雨夜"
    # 向量腿收到并入 tone 的查询（generate 腿自身的 embed 调用在其之前）
    assert "赛博朋克霓虹雨夜" in embedder.seen[-1]
    # generate 空产出也占一个策略名额（缺失计 0 语义），池=向量腿产出
    assert all(c.score == pytest.approx(0.0) for c in candidates)


def test_run_recall_strategies_llm_global_branch():
    """llm_global 接线：运行器把 eligible 标签交给 LLM 腿，返回按模型序
    计分的候选（分支注册回归锚）。"""
    import json as _json

    from tests.test_closed_scorer import _FlakyLLM, _spec

    _seed_two_dir_library()
    stub = _FlakyLLM([_json.dumps(["tag_001", "tag_003"])])
    ctx = RecallContext(library=try_load_library(), embedder=None,
                        spec=_spec(), llm=stub, dir_ids=None)
    candidates, tone = run_recall_strategies(
        [RecallStrategySpec(RECALL_LLM_GLOBAL, 2)], ctx,
        multiplier=5, per_dir_cap=50, batch=5, lambda_=6,
        generate_count=20, generate_min_cos=0.45, recall_top_k=50)
    assert tone == ""
    assert [c.tag_id for c in candidates] == ["tag_001", "tag_003"]
    assert [round(c.score, 6) for c in candidates] == [0.5, 0.0]


def test_vector_global_top_k_override():
    """全局向量 top_k 覆盖生效（终评 I1：spec.top_k 而非 settings 值）——
    meta 落盘值必须与实际召回数一致（可复现红线）。"""
    _seed_two_dir_library()
    from tests.test_closed_scorer import _spec
    ctx = RecallContext(library=try_load_library(),
                        embedder=_RecordingEmbedder(),
                        spec=_spec(library=try_load_library()),
                        llm=None, dir_ids=None)
    candidates, tone = run_recall_strategies(
        [RecallStrategySpec(RECALL_VECTOR_GLOBAL, 2)], ctx,
        multiplier=5, per_dir_cap=50, batch=5, lambda_=6,
        generate_count=20, generate_min_cos=0.45, recall_top_k=50)
    assert tone == ""
    assert len(candidates) == 2  # top_k=2 而非 settings 的 50


# ---- prompt 变体贯通（弱模型提升实验 2026-12-29）----

def test_llm_global_prompt_variant_passthrough(monkeypatch):
    """llm_global 腿把条目 prompt 传入 llm_recall_candidates（仅该腿消费）。"""
    from tagplatform.services.generation.closed.run_config import (
        RECALL_LLM_GLOBAL)

    seen = {}

    def _fake(library, spec, llm, tags, *, k, trace=None,
              prompt_variant="default"):
        seen["prompt_variant"] = prompt_variant
        return []

    monkeypatch.setattr(
        "tagplatform.services.generation.closed.recall_strategies."
        "llm_recall_candidates", _fake)
    _seed_two_dir_library()
    ctx = RecallContext(library=try_load_library(), embedder=None,
                        spec=None, llm=None, dir_ids=None)
    run_recall_strategies(
        [RecallStrategySpec(RECALL_LLM_GLOBAL, 50,
                            prompt="emotion_synonym")],
        ctx, multiplier=5, per_dir_cap=50, batch=5, lambda_=6,
        generate_count=20, generate_min_cos=0.45, recall_top_k=50)
    assert seen["prompt_variant"] == "emotion_synonym"
