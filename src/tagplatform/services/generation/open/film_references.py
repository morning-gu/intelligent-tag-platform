"""开放生成在线相似影片参考检索：参考池预存向量复用 + 新片实时检索。

职责拆分（与库内标签向量 `library_index` / `tag_define.embedding` 同口径）：
- 参考池（FilmReferencePool）在任务装配阶段构建，优先复用已存储的参考片梗概向量
  （生产任务复用 DB `asset_summary_embedding`；开放评测复用进程内缓存），
  缺失或与当前嵌入器维度不符时实时补算，预计算不计入单影片在线检索耗时；
- 单片生成进入二阶段前调用 `retrieve_film_references`，仅对当前新影片梗概
  做在线向量化、余弦相似度计算、排序与目标目录过滤，由 `timed_stage("film_references", ...)`
  精确记录在线耗时。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

import numpy as np

from tagplatform.capabilities.vectors import decode_vector, encode_vector

from .types import FilmReference

_REFERENCE_EMBED_BATCH_SIZE = 4


def _normalize_rows(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.where(norms > 0, norms, 1.0)


@dataclass(frozen=True)
class FilmReferenceEntry:
    asset_id: str
    title: str
    summary: str
    tags_by_dir: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class FilmReferencePool:
    entries: tuple[FilmReferenceEntry, ...]
    vectors: np.ndarray  # shape = (len(entries), dim), 已 L2 归一化
    exclude_ids: frozenset[str] = frozenset()


def _embed_entries(
    items: list[FilmReferenceEntry], embedder
) -> dict[str, np.ndarray]:
    out: dict[str, np.ndarray] = {}
    ordered = sorted(items, key=lambda item: len(item.summary))
    for start in range(0, len(ordered), _REFERENCE_EMBED_BATCH_SIZE):
        batch = ordered[start : start + _REFERENCE_EMBED_BATCH_SIZE]
        encoded = embedder.embed([item.summary.strip() for item in batch], role="passage")
        for item, raw_vec in zip(batch, encoded, strict=True):
            out[item.asset_id] = np.asarray(raw_vec, dtype=np.float32)
    return out


def build_reference_pool(
    entries: Iterable[FilmReferenceEntry],
    embedder,
    *,
    cached_vectors: dict[str, bytes] | None = None,
    on_computed: Callable[[dict[str, bytes]], None] | None = None,
    exclude_ids: Iterable[str] = (),
) -> FilmReferencePool:
    """构建归一化参考片向量池：复用预存向量字节，缺失或维度不符时补算（同 library_index）。"""
    excluded = frozenset(exclude_ids)
    valid = tuple(
        e for e in entries if e.asset_id not in excluded and e.summary.strip() and e.tags_by_dir
    )
    if not valid:
        return FilmReferencePool((), np.empty((0, 0), dtype=np.float32), excluded)

    cached = cached_vectors or {}
    expected_dim = getattr(embedder, "dim", None)
    resolved: dict[str, np.ndarray] = {}
    missing: list[FilmReferenceEntry] = []

    for entry in valid:
        blob = cached.get(entry.asset_id)
        if blob:
            try:
                vec = decode_vector(blob)
                if vec.ndim == 1 and vec.size > 0 and (expected_dim is None or vec.shape[0] == expected_dim):
                    resolved[entry.asset_id] = vec
                    continue
            except (ValueError, TypeError):
                pass
        missing.append(entry)

    newly_computed: dict[str, bytes] = {}
    if missing:
        computed = _embed_entries(missing, embedder)
        for aid, vec in computed.items():
            resolved[aid] = vec
            newly_computed[aid] = encode_vector(vec)
        actual_dim = next(iter(computed.values())).shape[0]
        mismatched = [
            entry for entry in valid
            if resolved[entry.asset_id].shape[0] != actual_dim
        ]
        if mismatched:
            recomputed = _embed_entries(mismatched, embedder)
            for aid, vec in recomputed.items():
                resolved[aid] = vec
                newly_computed[aid] = encode_vector(vec)
    elif expected_dim is None:
        dims = {vec.shape[0] for vec in resolved.values()}
        if len(dims) > 1:
            recomputed = _embed_entries(list(valid), embedder)
            for aid, vec in recomputed.items():
                resolved[aid] = vec
                newly_computed[aid] = encode_vector(vec)

    if on_computed is not None and newly_computed:
        on_computed(newly_computed)

    matrix = _normalize_rows(np.stack([resolved[e.asset_id] for e in valid]).astype(np.float32))
    return FilmReferencePool(valid, matrix, excluded)


def retrieve_film_references(
    spec,
    pool: FilmReferencePool,
    embedder,
    dirs,
    *,
    top_k: int = 5,
    min_similarity: float = 0.5,
) -> tuple[FilmReference, ...]:
    """在线相似影片检索：对新片梗概向量化 → 与预存参考池算相似度 → 排序过滤。"""
    if not pool.entries or top_k < 1:
        return ()
    summary = spec.content.content.summary.strip()
    if not summary:
        return ()
    allowed = {d.dir_id for d in dirs}
    if not allowed:
        return ()

    candidates: list[tuple[int, FilmReferenceEntry, dict[str, tuple[str, ...]]]] = []
    for idx, entry in enumerate(pool.entries):
        if entry.asset_id == spec.asset_id or entry.asset_id in pool.exclude_ids:
            continue
        filtered = {k: v for k, v in entry.tags_by_dir.items() if k in allowed and v}
        if filtered:
            candidates.append((idx, entry, filtered))
    if not candidates:
        return ()

    query_vec = np.asarray(embedder.embed([summary], role="passage"), dtype=np.float32)
    if query_vec.ndim == 2:
        query_vec = query_vec[0]
    norm = float(np.linalg.norm(query_vec))
    if norm > 0:
        query_vec = query_vec / norm

    indices = [idx for idx, _, _ in candidates]
    scores = pool.vectors[indices] @ query_vec
    ranked = sorted(
        zip(scores.tolist(), candidates, strict=True),
        key=lambda item: (-item[0], item[1][1].asset_id),
    )
    refs = [
        FilmReference(
            asset_id=entry.asset_id,
            title=entry.title,
            summary=entry.summary,
            similarity=float(score),
            tags_by_dir=filtered,
        )
        for score, (_, entry, filtered) in ranked
        if score > min_similarity
    ]
    return tuple(refs[:top_k])
