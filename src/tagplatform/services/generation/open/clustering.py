"""一阶段聚类。按逐场样本选代表，按候选身份回填去留。"""

from collections import Counter

import numpy as np

_MIN_CONTENT_CLUSTER_SIZE = 3


def embed_missing(names, cache, embedder):
    missing = list(dict.fromkeys(name for name in names if name not in cache))
    if missing:
        vectors = np.asarray(embedder.embed(missing, role="query"), dtype=np.float64)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        cache.update(zip(missing, vectors / np.where(norms > 0, norms, 1), strict=True))


def kmeans(vectors, target):
    from sklearn.cluster import KMeans

    unique_vectors = len(np.unique(vectors, axis=0))
    k = min(target, unique_vectors)
    model = KMeans(n_clusters=k, random_state=0, n_init=10).fit(vectors)
    costs = np.linalg.norm(vectors - model.cluster_centers_[model.labels_], axis=1)
    return model.labels_, costs, {"target": target, "k": k, "unique_vectors": unique_vectors}


def agglomerative_cosine_average(vectors, target, *, distance_threshold=0.25):
    from sklearn.cluster import AgglomerativeClustering
    from sklearn.metrics.pairwise import cosine_distances

    distances = cosine_distances(vectors)
    labels = (
        AgglomerativeClustering(
            n_clusters=None,
            distance_threshold=distance_threshold,
            metric="precomputed",
            linkage="average",
        ).fit_predict(distances)
        if len(vectors) > 1
        else np.array([0])
    )
    return labels, distances, {"distance_threshold": distance_threshold}


def hdbscan_cosine(vectors, target):
    """保留 HDBSCAN 稳定簇，并在同一棵树上限制最大互达距离。"""
    from sklearn.cluster import HDBSCAN
    from sklearn.metrics.pairwise import cosine_distances

    distances = cosine_distances(vectors)
    max_reachability = 0.25
    minimum = _MIN_CONTENT_CLUSTER_SIZE
    params = dict(min_cluster_size=minimum, min_samples=minimum, allow_single_cluster=True)
    labels = np.full(len(vectors), -1, dtype=int)
    if len(vectors) >= minimum:
        model = HDBSCAN(**params, metric="precomputed", copy=True).fit(distances)
        # 允许单簇可保留全片只有一组密集样本的情况，但稀疏的根节点也可能入选。
        # 用同一层次树的距离切面拆开过于稀疏的连接，不合并稳定簇、不复活噪声。
        cut = model.dbscan_clustering(max_reachability, min_cluster_size=minimum)
        groups = {}
        for i, (stable, dense) in enumerate(zip(model.labels_, cut, strict=True)):
            if stable >= 0 and dense >= 0:
                groups.setdefault((stable, dense), []).append(i)
        for label, indexes in enumerate(groups.values()):
            if len(indexes) >= minimum:
                labels[indexes] = label
    return labels, distances, dict(params, max_reachability=max_reachability)


def select_representatives(
    first, samples, embedder, scene_count, directory_count, audit, dropped, clusterer=hdbscan_cosine
):
    """samples 按逐场生成频次引用合并候选，仅在聚类时使用。"""
    cache = {}
    audit.update(
        algorithm=getattr(
            clusterer, "__name__", getattr(getattr(clusterer, "func", None), "__name__", "")
        ),
        input=len(samples),
        candidate_count=len(first),
        clusters=[],
    )
    if not samples:
        return [], cache
    candidates = {c.candidate_id: c for c in first}
    embed_missing((c.tag for c in first), cache, embedder)
    target = min(len(samples), max(1, scene_count * directory_count // 3))
    labels, costs, params = clusterer(np.stack([cache[candidates[cid].tag] for cid in samples]), target)
    audit["parameters"] = params
    groups = {}
    noise = Counter()
    for i, label in enumerate(labels):
        if label < 0:
            noise[samples[i]] += 1
        else:
            groups.setdefault(int(label), []).append(i)
    if noise:
        audit["noise_by_candidate"] = dict(noise)
    kept = set()
    outcomes = {}
    for indexes in groups.values():
        scores = costs[indexes] if costs.ndim == 1 else costs[np.ix_(indexes, indexes)].mean(axis=1)
        rep = candidates[samples[indexes[int(np.argmin(scores))]]]
        members = list(dict.fromkeys(samples[i] for i in indexes))
        audit["clusters"].append(
            dict(
                representative=rep.candidate_id,
                members=members,
                size=len(indexes),
                noise=False,
            )
        )
        if len(indexes) >= _MIN_CONTENT_CLUSTER_SIZE:
            kept.add(rep.candidate_id)
        # 同一候选只计一次去留，噪声不参与代表选择或簇大小统计。
        for cid in members:
            if cid not in outcomes or len(indexes) > outcomes[cid][1]:
                outcomes[cid] = (rep, len(indexes))

    for c in first:
        if c.candidate_id in kept:
            continue
        if c.candidate_id not in outcomes:
            dropped.append(
                dict(
                    candidate_id=c.candidate_id,
                    tag=c.tag,
                    source=c.source,
                    stage="clustering",
                    why="未归入有效簇",
                    noise_samples=noise[c.candidate_id],
                )
            )
            continue
        rep, size = outcomes[c.candidate_id]
        dropped.append(
            dict(
                candidate_id=c.candidate_id,
                tag=c.tag,
                source=c.source,
                stage="clustering",
                representative=rep.candidate_id,
                representative_tag=rep.tag,
                cluster_size=size,
                why="非簇代表"
                if c != rep
                else f"一阶段全片级挂载要求簇内至少 {_MIN_CONTENT_CLUSTER_SIZE} 个样本",
            )
        )
    return [c for c in first if c.candidate_id in kept], cache
