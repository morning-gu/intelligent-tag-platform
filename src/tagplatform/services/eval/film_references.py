"""用全片梗概检索独立参考片，为开放评测准备二阶段提示。"""
from __future__ import annotations

import hashlib
import json
import random
import threading
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

import numpy as np

from tagplatform.capabilities.embed.embedding import Embedder
from tagplatform.capabilities.vectors import decode_vector, encode_vector
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.generation.open.film_references import (
    FilmReferenceEntry,
    FilmReferencePool,
    build_reference_pool,
    embedder_key,
)
from tagplatform.services.generation.open.types import FilmReference
from tagplatform.services.eval.dataset import load_gt_file
from tagplatform.services.tags.library import TagLibrary

_REFERENCE_EMBED_BATCH_SIZE = 4
_CACHE_LOCK = threading.Lock()
_DATASET_CACHE: dict[tuple[str, str], dict[str, tuple[str, bytes]]] = {}


def split_reference_movies(
    asset_ids: list[str], required_ids: list[str], *, holdout_count: int, seed: int,
) -> tuple[list[str], list[str]]:
    """返回固定留出片和剩余参考片。输入资产列表的顺序不影响划分。"""
    available = set(asset_ids)
    required = set(required_ids)
    missing = required - available
    if missing:
        raise ValueError(f"找不到指定留出影片：{', '.join(sorted(missing))}")
    if not len(required) <= holdout_count < len(available):
        raise ValueError("留出数量必须容纳指定影片，并且保留至少一部参考片")
    extra = random.Random(seed).sample(sorted(available - required), holdout_count - len(required))
    holdout = sorted(required.union(extra))
    return holdout, sorted(available.difference(holdout))


def rank_reference_movies(
    reader: DatasetReader, holdout_ids: list[str], reference_ids: list[str], embedder: Embedder,
) -> dict[str, list[tuple[str, float]]]:
    """使用同一文本嵌入器计算全部留出片与参考片的余弦相似度。"""
    if not holdout_ids or not reference_ids or set(holdout_ids).intersection(reference_ids):
        raise ValueError("留出片和参考片必须是互不重叠的非空集合")
    summaries = {asset_id: reader.load(asset_id).content.summary.strip()
                 for asset_id in [*holdout_ids, *reference_ids]}
    empty = [asset_id for asset_id, text in summaries.items() if not text]
    if empty:
        raise ValueError(f"以下影片缺少剧情梗概：{', '.join(empty)}")
    ordered_ids = sorted(summaries, key=lambda asset_id: len(summaries[asset_id]))
    vectors = {}
    # BGE-M3 对查询和文档采用相同编码。短批次限制长梗概造成的内存开销。
    for start in range(0, len(ordered_ids), _REFERENCE_EMBED_BATCH_SIZE):
        batch = ordered_ids[start:start + _REFERENCE_EMBED_BATCH_SIZE]
        encoded = embedder.embed([summaries[asset_id] for asset_id in batch], role="passage")
        vectors.update(zip(batch, encoded, strict=True))
    references = np.stack([vectors[asset_id] for asset_id in reference_ids])
    targets = np.stack([vectors[asset_id] for asset_id in holdout_ids])
    scores = targets @ references.T
    ranked = {}
    for target_id, row in zip(holdout_ids, scores, strict=True):
        pairs = zip(reference_ids, map(float, row), strict=True)
        ranked[target_id] = sorted(pairs, key=lambda pair: (-pair[1], pair[0]))
    return ranked


def select_reference_neighbors(
    rankings: dict[str, list[tuple[str, float]]], *, min_similarity: float, top_k: int,
) -> dict[str, list[tuple[str, float]]]:
    """在已按相似度排序的结果中应用严格阈值与影片数上限。"""
    if not -1 <= min_similarity <= 1 or top_k < 1:
        raise ValueError("余弦相似度阈值须在 [-1, 1]，近邻数量须大于 0")
    return {asset_id: [(neighbor_id, score) for neighbor_id, score in ranked[:top_k]
                       if score > min_similarity]
            for asset_id, ranked in rankings.items()}


def collect_film_references(
    neighbors: dict[str, list[tuple[str, float]]],
    reader: DatasetReader,
    gt_path: Path,
    library: TagLibrary,
    *,
    min_relevance: float = 0.8,
) -> dict[str, tuple[FilmReference, ...]]:
    """收集留出片的相似参考片及高相关标签（含片名、梗概、目录与标签四项）。

    隔离规则：仅收录通用 TagLibrary 中 applicable_scope == "content" 目录下的标签，
    不涉及任何影片独立热梗目录。
    """
    gt = load_gt_file(str(gt_path))
    result = {}
    for asset_id, matches in neighbors.items():
        refs = []
        for neighbor, similarity in sorted(matches, key=lambda pair: -pair[1]):
            if neighbor in neighbors:
                raise ValueError(f"留出影片 {neighbor} 被用作参考")
            groups = defaultdict(dict)
            for tag_id, score in sorted(gt.get(neighbor, {}).items(), key=lambda t: (-t[1], t[0])):
                if score <= min_relevance:
                    continue
                tag = library.tag(tag_id)
                if tag is None:
                    raise ValueError(f"GT 标签 ID {tag_id} 不在参考标签词典中")
                if library.scope_of(tag.dir_id) == "content":
                    groups[tag.dir_id][tag.tag_name] = None
            if groups:
                film = reader.load(neighbor)
                refs.append(FilmReference(neighbor, film.asset.title.strip(), film.content.summary.strip(),
                                          similarity, {k: tuple(v) for k, v in groups.items()}))
        result[asset_id] = tuple(refs)
    return result


def _disk_cache_path(ref_root: Path, model_key: str) -> Path:
    digest = hashlib.sha1(model_key.encode("utf-8")).hexdigest()[:12]
    return ref_root / ".cache" / f"film_summary_embeddings_{digest}.json"


def _load_disk_cache(path: Path, model_key: str) -> dict[str, tuple[str, bytes]]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("model_key") != model_key:
            return {}
        out: dict[str, tuple[str, bytes]] = {}
        for aid, item in (payload.get("items") or {}).items():
            sha = item.get("sha256")
            vec = item.get("vector")
            if isinstance(sha, str) and isinstance(vec, list) and vec:
                out[aid] = (sha, encode_vector(np.asarray(vec, dtype=np.float32)))
        return out
    except (OSError, ValueError, TypeError):
        return {}


def _save_disk_cache(path: Path, model_key: str, data: dict[str, tuple[str, bytes]]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        items = {
            aid: {"sha256": sha, "vector": decode_vector(blob).astype(float).tolist()}
            for aid, (sha, blob) in data.items()
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"model_key": model_key, "items": items}, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError:
        pass


def load_dataset_reference_pool(
    ref_root: str | Path,
    library: TagLibrary,
    embedder: Embedder,
    *,
    exclude_ids: Iterable[str] = (),
    min_relevance: float = 0.8,
) -> FilmReferencePool:
    """从参考数据集（data/ + gt/*.csv）构建预存向量参考池（零 DB，开放评测用）。

    仅收录命中当前 library 且 applicable_scope == 'content' 的高相关标签（score > min_relevance），
    不涉及任何独立热梗目录。同数据集评测时 exclude_ids 自动排除本次留出影片。
    """
    root = Path(ref_root).resolve()
    reader = DatasetReader(root)
    gt_dir = root / "gt"
    gt_scores: dict[str, dict[str, float]] = defaultdict(dict)
    if gt_dir.is_dir():
        for csv_path in sorted(gt_dir.glob("*.csv")):
            try:
                loaded = load_gt_file(str(csv_path))
            except (OSError, ValueError):
                continue
            for aid, tag_map in loaded.items():
                target = gt_scores[aid]
                for tid, score in tag_map.items():
                    if score > target.get(tid, float("-inf")):
                        target[tid] = score

    excluded = frozenset(exclude_ids)
    available = set(reader.list_assets())
    entries: list[FilmReferenceEntry] = []
    for aid in sorted(available - excluded):
        scores = gt_scores.get(aid)
        if not scores:
            continue
        groups: dict[str, dict[str, None]] = defaultdict(dict)
        for tid, score in sorted(scores.items(), key=lambda item: (-item[1], item[0])):
            if score <= min_relevance:
                continue
            tag = library.tag(tid)
            if tag is None:
                continue
            if library.scope_of(tag.dir_id) == "content":
                groups[tag.dir_id][tag.tag_name] = None
        if not groups:
            continue
        try:
            film = reader.load(aid)
        except Exception:
            continue
        summary = film.content.summary.strip()
        if not summary:
            continue
        entries.append(
            FilmReferenceEntry(
                asset_id=aid,
                title=film.asset.title.strip() or aid,
                summary=summary,
                tags_by_dir={dir_id: tuple(tags) for dir_id, tags in groups.items()},
            )
        )

    model_key = embedder_key(embedder)
    cache_key = (str(root), model_key)
    disk_path = _disk_cache_path(root, model_key)
    with _CACHE_LOCK:
        cached = dict(_DATASET_CACHE.get(cache_key) or {})
    if not cached:
        cached = _load_disk_cache(disk_path, model_key)
        if cached:
            with _CACHE_LOCK:
                _DATASET_CACHE[cache_key] = dict(cached)

    def _persist(new_items: dict[str, tuple[str, bytes]]) -> None:
        with _CACHE_LOCK:
            merged = dict(_DATASET_CACHE.get(cache_key) or cached)
            merged.update(new_items)
            _DATASET_CACHE[cache_key] = merged
        _save_disk_cache(disk_path, model_key, merged)

    return build_reference_pool(
        entries, embedder, cached_vectors=cached, on_computed=_persist, exclude_ids=excluded
    )
