"""闭环 v2 召回策略运行器与均值组合器（闭环策略化 2026-12-23 T3/T4）。

- 六策略运行（spec docs/superpowers/specs/2026-12-23-closed-strategy-
  refactor-design.md §5.1）：full 全量（eligible 内容标签、score=1.0、
  库序）/ vector_global / vector_per_dir（包装 recall 现函数，行为零
  变化）/ llm_global / llm_per_dir（T4 接入——无 reason 契约，实验
  2026-12-23：零质量损失、输出 −81%）/ generate 生成式（包装
  generate_recall_candidates，实验判负仅可选、默认不在质量档）；
- generate 腿先跑，其 tone（整片基调概括）并入向量腿查询——治「英文
  内容查询 vs 中文标签索引」跨语言余弦惩罚（与 v1 producer 行为同款）；
- 组合（spec §5.2 拍板 2）：池 = 各策略并集；某标签分数 = 对全部所选
  策略取均值、未被某策略召回计 0 分（不做单源豁免、不为全量定制）；
  序 = (-score, 首见序)（确定性 tie-break）；tag 元数据取首见行。

分层红线：本模块不得 import fastapi（recall.py 同款）。
"""

from __future__ import annotations

from dataclasses import dataclass

from tagplatform.services.generation.closed.generate_recall import (
    generate_recall_candidates)
from tagplatform.services.generation.closed.llm_recall import (
    llm_recall_candidates, llm_recall_per_dir)
from tagplatform.services.generation.closed.tag_block import eligible_tags
from tagplatform.services.generation.closed.recall import (
    RecallCandidate, embed_content_texts, recall_candidates,
    recall_candidates_per_dir)
from tagplatform.services.generation.closed.run_config import (
    RECALL_FULL, RECALL_GENERATE, RECALL_LLM_GLOBAL, RECALL_LLM_PER_DIR,
    RECALL_VECTOR_GLOBAL, RECALL_VECTOR_PER_DIR, RecallStrategySpec)
from tagplatform.services.tags.library import TagLibrary


@dataclass(frozen=True)
class RecallContext:
    """策略运行的共享上下文（producer 每片构造一次）。

    spec 供 generate/LLM 腿取内容材料与 run_id；向量/全量腿不读 spec
    （测试可传 None）。queries 由 run_recall_strategies 内部从
    embed_content_texts(spec.content) 起算并按腿注入 tone，不在此预存。
    """

    library: TagLibrary
    embedder: object
    spec: object
    llm: object
    dir_ids: list[str] | None
    trace: object | None = None


def _run_full(ctx: RecallContext) -> list[RecallCandidate]:
    """全量召回：直选同款 eligible 口径（内容 scope、非弃用、非占位），
    score 恒 1.0、库序。与向量/LLM 策略组合时按同一均值规则参与
    （未覆盖其余策略的标签计 0——spec §5.2 无特例）。"""
    return [RecallCandidate(
        tag_id=tag.tag_id,
        tag_name=tag.tag_name,
        tag_type=tag.tag_type,
        description=tag.description,
        dir_id=tag.dir_id,
        scope=ctx.library.scope_of(tag.dir_id),
        score=1.0,
        aliases=tag.aliases,
    ) for tag in eligible_tags(ctx.library, ctx.dir_ids)]


def run_recall_strategies(
    specs: list[RecallStrategySpec],
    ctx: RecallContext,
    *,
    multiplier: int,
    per_dir_cap: int,
    batch: int,
    lambda_: int,
    generate_count: int,
    generate_min_cos: float,
    recall_top_k: int,
) -> tuple[list[RecallCandidate], str]:
    """按清单序执行召回策略并组合（spec §5.2）。

    每个策略产出一个有序 list[RecallCandidate]（即便空——空产出也占
    一个均值名额，缺失计 0 语义）；generate 腿先跑并取 tone 并入向量腿
    查询。llm_global/llm_per_dir 在 T4 接入（本任务 NotImplementedError）。
    返回 (组合候选列表, tone)。
    """
    specs = list(specs)
    queries = (embed_content_texts(ctx.spec.content)
               if ctx.spec is not None else [])
    ranked: list[list[RecallCandidate]] = []
    tone = ""
    if any(spec.type == RECALL_GENERATE for spec in specs):
        gen_candidates, tone = generate_recall_candidates(
            ctx.library, ctx.embedder, ctx.spec, ctx.llm,
            count=generate_count, min_cos=generate_min_cos, trace=ctx.trace)
        ranked.append(gen_candidates)
        if tone:
            queries = queries + [tone]
    for spec in specs:
        if spec.type == RECALL_FULL:
            ranked.append(_run_full(ctx))
        elif spec.type == RECALL_VECTOR_GLOBAL:
            # top_k 取 spec.top_k（请求显式值，缺省 50）——与 meta 留痕一致
            # （可复现红线；recall_top_k 参数保留作调用方兜底入口，v2 链
            # 不再直接消费 settings 值）
            ranked.append(recall_candidates(
                ctx.library, ctx.embedder, queries,
                dir_ids=ctx.dir_ids, top_k=spec.top_k))
        elif spec.type == RECALL_VECTOR_PER_DIR:
            ranked.append(recall_candidates_per_dir(
                ctx.library, ctx.embedder, queries,
                dir_ids=ctx.dir_ids, k=spec.top_k, multiplier=multiplier,
                batch=batch, lambda_=lambda_, per_dir_cap=per_dir_cap))
        elif spec.type == RECALL_LLM_GLOBAL:
            # LLM 召回候选域=内容级标签：纯挂载粒度库（scene/character
            # 数据集）下 eligible 为空 → 腿降级空列表不抛错（镜像生成腿
            # 哑火先例）；池全空仍由 _produce_v2_entry 的判空兜底
            llm_tags = eligible_tags(ctx.library, ctx.dir_ids)
            ranked.append(llm_recall_candidates(
                ctx.library, ctx.spec, ctx.llm, llm_tags, k=spec.top_k,
                prompt_variant=spec.prompt,
                trace=ctx.trace) if llm_tags else [])
        elif spec.type == RECALL_LLM_PER_DIR:
            ranked.append(llm_recall_per_dir(
                ctx.library, ctx.spec, ctx.llm, top_k=spec.top_k,
                multiplier=multiplier, per_dir_cap=per_dir_cap, batch=batch,
                lambda_=lambda_, dir_ids=ctx.dir_ids, trace=ctx.trace))
    return combine_recall(ranked, len(specs)), tone


def combine_recall(
    ranked_lists: list[list[RecallCandidate]],
    n_strategies: int,
) -> list[RecallCandidate]:
    """并集池 + 均值分（缺失计 0，spec §5.2 拍板 2）。

    某标签分数 = Σ(该策略召回分或 0) / n_strategies；序 = (-score,
    首见序)；tag 元数据（名称/目录/粒度/别名）取首见行、分数换组合值。
    """
    if n_strategies <= 0:  # 防御：直构调用无策略时按 1 计，避免除零
        n_strategies = 1
    totals: dict[str, float] = {}
    first_row: dict[str, RecallCandidate] = {}
    first_index: dict[str, int] = {}
    order = 0
    for ranked in ranked_lists:
        for candidate in ranked:
            totals[candidate.tag_id] = (
                totals.get(candidate.tag_id, 0.0) + candidate.score)
            if candidate.tag_id not in first_row:
                first_row[candidate.tag_id] = candidate
                first_index[candidate.tag_id] = order
                order += 1
    scored = []
    for tag_id, total in totals.items():
        base = first_row[tag_id]
        score = total / n_strategies
        scored.append((-score, first_index[tag_id],
                       RecallCandidate(
                           tag_id=base.tag_id,
                           tag_name=base.tag_name,
                           tag_type=base.tag_type,
                           description=base.description,
                           dir_id=base.dir_id,
                           scope=base.scope,
                           score=score,
                           aliases=base.aliases)))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored]
