"""对通过过滤的逐场标签聚类，保留每簇的一个原始候选。"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Cluster:
    """成员和代表均为输入向量的行索引。"""

    members: np.ndarray
    representative: int
    is_noise: bool = False


@dataclass(frozen=True)
class ClusteringContext:
    scene_count: int
    directory_count: int


@dataclass(frozen=True)
class ClusteringResult:
    algorithm: str
    clusters: list[Cluster]
    parameters: Mapping[str, int | float]


Clusterer = Callable[[np.ndarray, ClusteringContext], ClusteringResult]


def kmeans(vectors: np.ndarray, context: ClusteringContext) -> ClusteringResult:
    """每簇选择欧氏距离最接近拟合中心的原始向量。"""
    target = min(len(vectors), max(1, context.scene_count * context.directory_count // 3))
    parameters = {"target": target}
    if not target:
        return ClusteringResult("kmeans", [], parameters)

    from sklearn.cluster import KMeans

    n_clusters = min(target, len(np.unique(vectors, axis=0)))
    model = KMeans(n_clusters=n_clusters, random_state=0, n_init=10).fit(vectors)
    clusters = []
    for label in range(n_clusters):
        members = np.flatnonzero(model.labels_ == label)
        if len(members):
            offsets = vectors[members] - model.cluster_centers_[label]
            nearest = np.argmin(np.sum(offsets * offsets, axis=1))
            clusters.append(Cluster(members, int(members[nearest])))
    return ClusteringResult("kmeans", clusters, parameters)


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


def agglomerative_cosine_average(
    vectors: np.ndarray, _context: ClusteringContext | None = None, *,
    distance_threshold: float = 0.25,
) -> ClusteringResult:
    """以簇间平均余弦距离阈值切树，选择簇内平均余弦距离最小的成员。"""
    parameters = {"distance_threshold": distance_threshold}
    if len(vectors) < 2:
        clusters = [Cluster(np.array([0]), 0)] if len(vectors) else []
        return ClusteringResult("agglomerative_cosine_average", clusters, parameters)

    from sklearn.cluster import AgglomerativeClustering

    distances = _cosine_distance_matrix(vectors)
    labels = AgglomerativeClustering(
        n_clusters=None, distance_threshold=distance_threshold, compute_full_tree=True,
        metric="precomputed", linkage="average",
    ).fit_predict(distances)
    return ClusteringResult(
        "agglomerative_cosine_average", _clusters_with_medoids(labels, distances), parameters,
    )


def hdbscan_cosine(
    vectors: np.ndarray, _context: ClusteringContext | None = None,
) -> ClusteringResult:
    """按余弦距离做密度聚类，噪声点各自作为单样本组保留。"""
    min_cluster_size = 3
    min_samples = 3
    if len(vectors) < min_cluster_size:
        clusters = []
        noise = np.arange(len(vectors))
    else:
        from sklearn.cluster import HDBSCAN

        distances = _cosine_distance_matrix(vectors)
        # 保留原距离矩阵用于选代表，避免被 HDBSCAN 就地修改。
        labels = HDBSCAN(
            min_cluster_size=min_cluster_size, min_samples=min_samples,
            metric="precomputed", allow_single_cluster=True, copy=True,
        ).fit_predict(distances)
        clusters = _clusters_with_medoids(labels, distances)
        noise = np.flatnonzero(labels == -1)
    clusters.extend(Cluster(np.array([index]), int(index), is_noise=True) for index in noise)
    return ClusteringResult("hdbscan_cosine", clusters, {
        "min_cluster_size": min_cluster_size, "min_samples": min_samples,
    })


def cluster_scene_candidates(
    accepted: list, embedder, *, scene_count: int, directory_count: int,
    clusterer: Clusterer = kmeans,
) -> tuple[list, dict, dict[str, np.ndarray]]:
    """准备逐场候选向量，调用聚类算法并将结果映射回候选。"""
    scene_rows = [row for row in accepted if row[0].scope == "scene"]
    if scene_rows:
        names = list(dict.fromkeys(row[0].tag for row in scene_rows))
        by_name = dict(zip(names, embedder.embed(names, role="query"), strict=True))
        vectors = np.asarray([by_name[row[0].tag] for row in scene_rows], dtype=np.float32)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        vectors /= np.where(norms > 0.0, norms, 1.0)
    else:
        vectors = np.empty((0, 0), dtype=np.float32)
        by_name = {}

    result = clusterer(vectors, ClusteringContext(scene_count, directory_count))
    audit = {
        "algorithm": result.algorithm,
        **result.parameters,
        "input": len(scene_rows),
        "clusters": [],
    }
    if not scene_rows:
        return accepted, audit, by_name

    representatives = set()
    for cluster in result.clusters:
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
