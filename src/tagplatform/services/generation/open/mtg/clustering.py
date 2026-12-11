"""对通过过滤的逐场标签聚类，保留每簇的一个原始候选。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Cluster:
    """成员和代表均为输入向量的行索引。"""

    members: np.ndarray
    representative: int
    is_noise: bool = False


# 接收归一化后的向量和目标簇数。算法可按密度自行决定簇数。
Clusterer = Callable[[np.ndarray, int], list[Cluster]]


def kmeans(vectors: np.ndarray, n_clusters: int) -> list[Cluster]:
    """每簇选择欧氏距离最接近拟合中心的原始向量。"""
    from sklearn.cluster import KMeans

    model = KMeans(n_clusters=n_clusters, random_state=0, n_init=10).fit(vectors)
    clusters = []
    for label in range(n_clusters):
        members = np.flatnonzero(model.labels_ == label)
        if len(members):
            offsets = vectors[members] - model.cluster_centers_[label]
            nearest = np.argmin(np.sum(offsets * offsets, axis=1))
            clusters.append(Cluster(members, int(members[nearest])))
    return clusters


def _cosine_distance_matrix(vectors: np.ndarray) -> np.ndarray:
    from sklearn.metrics.pairwise import cosine_distances

    # 零向量与其他样本的距离为 1。
    return cosine_distances(vectors.astype(np.float64, copy=False))


def _clusters_with_medoids(labels: np.ndarray, distances: np.ndarray) -> list[Cluster]:
    clusters = []
    for label in np.unique(labels[labels >= 0]):
        members = np.flatnonzero(labels == label)
        mean_distances = distances[np.ix_(members, members)].mean(axis=1)
        nearest = np.argmin(mean_distances)
        clusters.append(Cluster(members, int(members[nearest])))
    return clusters


def agglomerative_cosine_average(vectors: np.ndarray, n_clusters: int) -> list[Cluster]:
    """用平均链接聚合簇，并以簇内平均余弦距离最小的成员作代表。"""
    from sklearn.cluster import AgglomerativeClustering

    if len(vectors) == 1:
        return [Cluster(np.array([0]), 0)]

    distances = _cosine_distance_matrix(vectors)
    labels = AgglomerativeClustering(
        n_clusters=n_clusters, metric="precomputed", linkage="average",
    ).fit_predict(distances)
    return _clusters_with_medoids(labels, distances)


def hdbscan_cosine(vectors: np.ndarray, _n_clusters: int) -> list[Cluster]:
    """按余弦距离做密度聚类，噪声点各自作为单样本组保留。"""
    from sklearn.cluster import HDBSCAN

    min_cluster_size = 3
    if len(vectors) < min_cluster_size:
        clusters = []
        noise = np.arange(len(vectors))
    else:
        distances = _cosine_distance_matrix(vectors)
        # 保留原距离矩阵用于选代表，避免被 HDBSCAN 就地修改。
        labels = HDBSCAN(
            min_cluster_size=min_cluster_size, min_samples=3,
            metric="precomputed", allow_single_cluster=True, copy=True,
        ).fit_predict(distances)
        clusters = _clusters_with_medoids(labels, distances)
        noise = np.flatnonzero(labels == -1)
    clusters.extend(Cluster(np.array([index]), int(index), is_noise=True) for index in noise)
    return clusters


def cluster_scene_candidates(
    accepted: list, embedder, *, scene_count: int, directory_count: int,
    clusterer: Clusterer = kmeans,
) -> tuple[list, dict, dict[str, np.ndarray]]:
    """准备逐场候选向量，调用聚类算法并将结果映射回候选。"""
    scene_rows = [row for row in accepted if row[0].scope == "scene"]
    target = min(len(scene_rows), max(1, scene_count * directory_count // 3))
    audit = {
        "algorithm": getattr(clusterer, "__name__", type(clusterer).__name__),
        "target": target,
        "input": len(scene_rows),
        "clusters": [],
    }
    if not scene_rows:
        return accepted, audit, {}

    names = list(dict.fromkeys(row[0].tag for row in scene_rows))
    by_name = dict(zip(names, embedder.embed(names, role="query"), strict=True))
    vectors = np.asarray([by_name[row[0].tag] for row in scene_rows], dtype=np.float32)
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    vectors /= np.where(norms > 0.0, norms, 1.0)
    n_clusters = min(target, len(np.unique(vectors, axis=0)))

    representatives = set()
    for cluster in clusterer(vectors, n_clusters):
        candidate_id = scene_rows[cluster.representative][0].candidate_id
        representatives.add(candidate_id)
        audit["clusters"].append({
            "representative": candidate_id,
            "members": [scene_rows[i][0].candidate_id for i in cluster.members],
            **({"noise": True} if cluster.is_noise else {}),
        })
    kept = [row for row in accepted if row[0].scope != "scene"
            or row[0].candidate_id in representatives]
    return kept, audit, by_name
