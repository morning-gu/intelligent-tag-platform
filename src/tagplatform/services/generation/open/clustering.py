"""一阶段聚类。先选代表，再按簇内候选数决定全片挂载资格。"""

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

    k = min(target, len(np.unique(vectors, axis=0)))
    model = KMeans(n_clusters=k, random_state=0, n_init=10).fit(vectors)
    costs = np.linalg.norm(vectors - model.cluster_centers_[model.labels_], axis=1)
    return model.labels_, costs, {"target": target}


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
    from sklearn.cluster import HDBSCAN
    from sklearn.metrics.pairwise import cosine_distances

    distances = cosine_distances(vectors)
    params = dict(min_cluster_size=3, min_samples=3)
    labels = (
        HDBSCAN(**params, metric="precomputed", allow_single_cluster=True, copy=True).fit_predict(
            distances
        )
        if len(vectors) >= 3
        else np.full(len(vectors), -1)
    )
    return labels, distances, params


def select_representatives(
    rows, embedder, scene_count, directory_count, audit, dropped, clusterer=kmeans
):
    first = [c for c in rows if c.source == "stage1"]
    cache = {}
    audit.update(
        algorithm=getattr(
            clusterer, "__name__", getattr(getattr(clusterer, "func", None), "__name__", "")
        ),
        input=len(first),
        clusters=[],
    )
    if not first:
        return rows, cache
    embed_missing((c.tag for c in first), cache, embedder)
    target = min(len(first), max(1, scene_count * directory_count // 3))
    labels, costs, params = clusterer(np.stack([cache[c.tag] for c in first]), target)
    audit["parameters"] = params
    groups = {}
    for i, label in enumerate(labels):
        groups.setdefault(int(label) if label >= 0 else -i - 1, []).append(i)
    kept = set()
    for key, indexes in groups.items():
        scores = costs[indexes] if costs.ndim == 1 else costs[np.ix_(indexes, indexes)].mean(axis=1)
        rep = first[indexes[int(np.argmin(scores))]]
        members = [first[i].candidate_id for i in indexes]
        audit["clusters"].append(
            dict(representative=rep.candidate_id, members=members, noise=key < 0)
        )
        for i in indexes:
            c = first[i]
            if c == rep and len(indexes) >= _MIN_CONTENT_CLUSTER_SIZE:
                kept.add(c.candidate_id)
                continue
            dropped.append(
                dict(
                    candidate_id=c.candidate_id,
                    tag=c.tag,
                    source=c.source,
                    stage="clustering",
                    representative=rep.candidate_id,
                    representative_tag=rep.tag,
                    cluster_size=len(indexes),
                    why="非簇代表"
                    if c != rep
                    else f"一阶段全片级挂载要求簇内至少 {_MIN_CONTENT_CLUSTER_SIZE} 个样本",
                )
            )
    return [c for c in rows if c.source != "stage1" or c.candidate_id in kept], cache
