"""模式 A 向量召回：多段内容查询 + 最高余弦 + 全局 top_k / 分目录预算。

1. 摘要和各场景分别作为查询，对每条标签取跨查询最高余弦；
2. 按最高余弦降序取全局 top_k，返回候选；候选 score 即该余弦，供
   prompt、落库归属与 closed 终分公式（Semb）使用。

v10 分目录预算召回（recall_candidates_per_dir）：召回名额按目录分配，
治全局 top-k 的大目录垄断/小目录饥饿。预算公式（spec 2026-12-10）：

    参与目录集合 P = 范围 ∩ dir_type ∈ {dir_static, dir_dynamic}
                    ∩ scope=content ∩ N_i > 0（N_i 按索引可用标签计）
    T = K×R；N_R = ceil(T/D)；B_0 = max(1, ceil(N_R/G))
    B_i = B_0 + N_i // (λ·G)；C_i = min(G·B_i, T_D, N_i)

目录内仍按跨查询最高余弦取 top C_i（tie-break 与全局召回同款）；
输出序 = 参与目录按库序、组内余弦降序。K=0 不短路召回（B_0 ≥ 1 保底，
选择阶段输出空）；T_D ≤ 0 按字面 min 语义钳为 C_i=0 → 返回空列表。
允许 ΣC_i 超过预期 T（spec 裁决 7：T 只是保底推导输入，非全局上限）。

索引通过 TagLibrary 只读视图取得，不在本模块直接查询数据库。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from tagplatform.services.tags.library import (
    DIR_DYNAMIC, DIR_STATIC, SCOPES, TagLibrary, library_index)
from tagplatform.schemas import ContentJSON


@dataclass(frozen=True)
class RecallCandidate:
    """闭式召回的候选行（渲染 candidates 文本 / 生成 catalog 行都用它）。

    候选列表按向量余弦降序；`score` 是该标签与内容查询文本的最高余弦
    （closed 终分公式的 Semb 输入）。默认 0 兼容手构候选行。
    """

    tag_id: str
    tag_name: str
    tag_type: str
    description: str
    dir_id: str
    scope: str
    score: float = 0.0
    aliases: tuple[str, ...] = ()


def embed_content_texts(content: ContentJSON) -> list[str]:
    """内容 JSON → 召回查询文本列表：[剧情摘要, 场景1描述, 场景2描述, ...]。"""
    return [content.content.summary,
            *(scene.description for scene in content.content.scenes)]


def recall_candidates(
    library: TagLibrary,
    embedder,
    queries: list[str],
    *,
    dir_ids: list[str] | None = None,
    top_k: int = 50,
) -> list[RecallCandidate]:
    """向量召回，按跨查询最高余弦降序返回全局 top_k。

    - 范围：`dir_ids`（含子目录）；空 = 全库；
    - 库为空 / 查询为空 → 返回 []（调用方决定是否按"库未就绪"失败）；
    - 每条标签取跨 query 的最高余弦，排序后截断到 top_k；
    - 候选 score 即最高余弦，供闭环终分使用。
    """
    if not queries or top_k <= 0:
        return []
    nonempty_queries = [query for query in queries if query.strip()]
    if not nonempty_queries:
        return []
    index = library_index(library, embedder, dir_ids)
    if not index:
        return []

    query_vecs = np.asarray(
        embedder.embed(nonempty_queries, role="query"), dtype=np.float32)
    if query_vecs.size == 0:
        return []
    matrix = np.stack([tag.vector for tag in index])
    best = (matrix @ query_vecs.T).max(axis=1)

    ranked = sorted(range(len(index)),
                    key=lambda pos: (-float(best[pos]), pos))
    by_id = {tag.tag_id: tag for tag in library.tags()}
    picked: list[RecallCandidate] = []
    seen: set[str] = set()
    for pos in ranked:
        tag = index[pos]
        if tag.tag_id in seen:
            continue
        seen.add(tag.tag_id)
        definition = by_id.get(tag.tag_id)
        if definition is None:
            continue
        picked.append(RecallCandidate(
            tag_id=definition.tag_id,
            tag_name=definition.tag_name,
            tag_type=definition.tag_type,
            description=definition.description,
            dir_id=definition.dir_id,
            scope=library.scope_of(definition.dir_id),
            score=float(best[pos]),
            aliases=definition.aliases,
        ))
        if len(picked) >= top_k:
            break
    return picked


def is_scoring_dir(library: TagLibrary, dir_id: str) -> bool:
    """目录是否属于 closed 分类的参与集合 P（v10；Phase 3 放宽三级粒度）。

    P = dir_type ∈ {dir_static, dir_dynamic} ∩ scope ∈ {content, scene,
    character}（Phase 3 拍板 4：场景/角色级目录候选参与召回与打分）。
    producer 在生成腿合并后用它过滤候选池（P 滤网，镜像 dir_asset
    事后过滤模式）；目录不存在 → False。dir_type 逐目录判定不沿子目录
    继承（与 asset 过滤同口径）；scope 走 scope_of（沿父目录继承，与
    挂载解析同口径）。非法 scope 值沿父链最终回落 content（scope_of 的
    兜底语义），仍在集合内。
    """
    directory = library.directory(dir_id)
    if directory is None or directory.dir_type not in (DIR_STATIC,
                                                       DIR_DYNAMIC):
        return False
    return library.scope_of(dir_id) in SCOPES


def per_dir_budgets(
    n_by_dir: dict[str, int], *, k: int, multiplier: int, batch: int,
    lambda_: int, per_dir_cap: int,
) -> dict[str, int]:
    """分目录预算公式（v10 spec 2026-12-10；闭环策略化 2026-12-23 抽为
    共享配额器——向量分目录与 LLM 分目录召回共用）：

        T = k×multiplier；N_R = ceil(T/D)；B_0 = max(1, ceil(N_R/batch))
        B_i = B_0 + N_i // (lambda_·batch)；C_i = max(0, min(batch·B_i,
        per_dir_cap, N_i))

    k=0 不短路（B_0 ≥ 1 保底，选择阶段输出空）；per_dir_cap ≤ 0 →
    C_i=0（T_D ≤ 0 的字面语义收敛，与原内联实现一致）；空 n_by_dir →
    空字典。batch 与 lambda_ 由调用方保证 ≥ 1（producer 侧钳制 /
    settings 校验）。允许 ΣC_i 超过预期 T（T 只是保底推导输入）。
    """
    d = len(n_by_dir)
    if d == 0:
        return {}
    t = max(k, 0) * multiplier
    n_r = math.ceil(t / d)
    b_0 = max(1, math.ceil(n_r / batch))
    budgets: dict[str, int] = {}
    for dir_id, n_i in n_by_dir.items():
        b_i = b_0 + n_i // (lambda_ * batch)
        budgets[dir_id] = max(0, min(batch * b_i, per_dir_cap, n_i))
    return budgets


def recall_candidates_per_dir(
    library: TagLibrary,
    embedder,
    queries: list[str],
    *,
    dir_ids: list[str] | None = None,
    k: int,
    multiplier: int,
    batch: int,
    lambda_: int,
    per_dir_cap: int,
) -> list[RecallCandidate]:
    """分目录预算召回（v10）：每目录取 top C_i，库序 + 组内余弦降序。

    - 范围与查询口径同 recall_candidates（dir_ids 含子目录；库为空 /
      查询全空 → []）；k 钳非负后参与公式——k=0 不短路召回（B_0 ≥ 1
      保底，选择阶段输出空），T_D ≤ 0 按字面 min 语义钳为 C_i=0 返回
      空列表；
    - 预算公式与 P 口径见模块 docstring；batch（G）与 lambda_ 由调用方
      保证 ≥ 1（producer 侧钳制 / settings 校验）；
    - 候选 score 即跨查询最高余弦（Semb 语义不变）；返回序 = 参与目录
      按库序（library.dirs()），组内按余弦降序、tie-break 按索引位置
      （与全局召回同款）。
    """
    if not queries:
        return []
    nonempty_queries = [query for query in queries if query.strip()]
    if not nonempty_queries:
        return []
    index = library_index(library, embedder, dir_ids)
    if not index:
        return []
    positions_by_dir: dict[str, list[int]] = {}
    for pos, tag in enumerate(index):
        if is_scoring_dir(library, tag.dir_id):
            positions_by_dir.setdefault(tag.dir_id, []).append(pos)
    d = len(positions_by_dir)
    if d == 0:
        return []
    query_vecs = np.asarray(
        embedder.embed(nonempty_queries, role="query"), dtype=np.float32)
    if query_vecs.size == 0:
        return []
    matrix = np.stack([tag.vector for tag in index])
    best = (matrix @ query_vecs.T).max(axis=1)

    by_id = {tag.tag_id: tag for tag in library.tags()}
    # 预算公式抽共享配额器（闭环策略化 T2：LLM 分目录召回复用同款）；
    # 逐目录遍历仍按库序，组内余弦降序 + 索引位置 tie-break 不变
    budgets = per_dir_budgets(
        {dir_id: len(positions)
         for dir_id, positions in positions_by_dir.items()},
        k=k, multiplier=multiplier, batch=batch, lambda_=lambda_,
        per_dir_cap=per_dir_cap)
    picked: list[RecallCandidate] = []
    for directory in library.dirs():
        positions = positions_by_dir.get(directory.dir_id)
        if not positions:
            continue
        c_i = budgets.get(directory.dir_id, 0)
        ranked = sorted(positions,
                        key=lambda pos: (-float(best[pos]), pos))
        for pos in ranked[:c_i]:
            tag = index[pos]
            definition = by_id.get(tag.tag_id)
            if definition is None:
                continue
            picked.append(RecallCandidate(
                tag_id=definition.tag_id,
                tag_name=definition.tag_name,
                tag_type=definition.tag_type,
                description=definition.description,
                dir_id=definition.dir_id,
                scope=library.scope_of(definition.dir_id),
                score=float(best[pos]),
                aliases=definition.aliases,
            ))
    return picked
