"""角色级闭环评测报告：mount 泛化核的薄壳 + 角色专属读侧（badcase 角色视图）。

为什么需要这个模块
==================

角色级 GT（四列 movieId,characterId,tagId,relevance）把闭环评测单元从
「影片」下沉为「影片 × 角色」（character-level-closed-eval spec §4.3）：
系统对每个 GT 角色独立打 Top 2 标签，主指标 P@2/R@2/nDCG@2/HitRate@2。
报告三件套与场景级共用同一套粒度无关的 mount 核（scene_report 的
`_assemble_mount_report`/`_render_mount_md`/`_write_mount_report`，sample
构造/计分/聚合/基线全在核内）——两粒度报告的唯一差异是挂载身份
（target_type / evaluation_scope / 报告标题 / metrics.csv section）与
粒度措辞（unit_label / 核算键 accounting_key），本模块以薄壳声明身份、
零口径复制；角色专属的只有两处：

- **detail meta 区来源**：角色元信息（character_id/name/description）
  取自 `content.content.characters[]`（spec §5.3——场景版的场景四键
  换角色三键）；
- **复合键归因的挂载粒度**：trace 候选按 (tag_id, target_type,
  target_id) 过滤（`_outcome_by_mount(trace, character_id,
  target_type="character")`）——他粒度（scene）实例的 kept 不掩护本
  角色实例的 unrecalled/m_cap（spec §4.5：movie_breakdown._outcome_by_tag
  的 tag_id 跨挂载聚合口径绝不能用于角色级，同标签跨角色结局互不串扰）。

口径纪律
========

与场景级逐字同款（单一事实源在 scene_report 模块 docstring 与各核
docstring，此处只列角色侧的语义落点）：

- **实例级计分**：同标签跨角色不去重、不做同标签代表制；每角色 P@2
  固定分母 2（短产出罚分）；表序前 10 之外的角色结构性无产出（producer
  角色池 = `_MAX_SCORING_CHARACTERS` 前 10、滤掉无名称或无描述的
  角色（闭环优化 2027-01），越权 GT 在起跑侧拒绝，spec §3.1）；
- **None≠0**：某 θ 下无有效角色（相关集全空）→ 该格四值 None 且
  n_valid=0；no_output（GT 非空、产出空）是测出来的 0 分，四值自然
  0.0 参与平均；
- **核算键随粒度走**：sample_accounting 外层键 "characters"、内层失败
  键 failed_characters（`accounting_key` 派生）——输出面（md/csv/
  report.json/API 载荷）不出现 scene 字样；
- **基线只进报告**：随机基线 = `random_precision_recall` 解析期望
  （E[P]=r/n、E[R]=min(k,n)/n，不采样可复现；n = 随机抽样池 = 库角色
  标签全集，服务传库 character 粒度标签数，缺省回落 |tag_universe|——
  0/1「只写相关行」GT 下 n=|relevance|=r 会使 E[P] 恒 1.0 退化，拍板
  2026-12-21 与场景级同步）；先验基线 = 角色 GT 全表标签均值降序、每
  角色取全局 Top 2，与系统同管线计分——两者都是参照行（禁先验纪律：
  数据集统计量不入系统侧）。

分层红线：本层不 import fastapi（设计文档 §9.4）；MovieResult /
ContentJSON 以类型标注消费（TYPE_CHECKING 引用，运行时零反向依赖
service/schemas）；落盘/文案常量（`_dump_json`/`NOTE_SILVER`/
`BANNER_PARTIAL`）不进本模块——mount 核已直接从 report.py 取用，本层
零复制零转发（若未来本层直接需要，须从 report.py import，不得借道
scene_report）；脚本与未来离线工具可独立复用（与 scene_report/closed_ranking
§9.4 同款约束）。
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Sequence

from tagplatform.services.eval.movie_breakdown import _lost_at, funnel_counts
from tagplatform.services.eval.scene_report import (
    MOUNT_KS,
    MOUNT_PRIMARY_K,
    MOUNT_PRIMARY_THETA,
    MOUNT_THETAS,
    _assemble_mount_report,
    _eligible,
    _mounted,
    _outcome_by_mount,
    _render_mount_md,
    _scoring_space,
    _write_mount_report,
    _scene_metrics,
)

if TYPE_CHECKING:
    from tagplatform.schemas.content import ContentJSON
    from tagplatform.services.eval.service import MovieResult

__all__ = [
    "assemble_character_report",
    "character_detail",
    "character_summaries",
    "render_character_report_md",
    "write_character_report",
]

# ---------------------------------------------------------------- 身份常量
#
# 角色薄壳的身份声明一处定义（assemble/render/write 三壳与读侧归因共用
# 同一来源——壳内身份同源，无字面量重复）：target_type/evaluation_scope/
# 报告标题/metrics.csv section + md 措辞粒度词/核算键。

_CHARACTER_TARGET_TYPE = "character"
_CHARACTER_EVALUATION_SCOPE = "character"
# md 一级标题（assemble/render/write 三壳同值）
_CHARACTER_REPORT_TITLE = "角色级闭环评测报告"
# metrics.csv grid 行 section（spec §4.6）
_CHARACTER_CSV_SECTION = "character"
# md 正文粒度词（「角色宏平均」「角色直平均」「…角色共 N 个」）
_CHARACTER_UNIT_LABEL = "角色"
# sample_accounting 核算键（内层失败键 failed_characters 随之派生）
_CHARACTER_ACCOUNTING_KEY = "characters"


# ---------------------------------------------------------------- 报告三件套

def assemble_character_report(results: list[MovieResult],
                              character_gt: dict[
                                  str, dict[str, dict[str, float]]],
                              tag_universe: Sequence[str],
                              *,
                              thetas: Sequence[float] = MOUNT_THETAS,
                              ks: Sequence[int] = MOUNT_KS,
                              random_pool_size: int | None = None,
                              meta: dict) -> dict:
    """干跑结果 × 角色 GT → report.json 结构（schema 3，spec §4.6 + CI 扩展）。

    角色薄壳（`_assemble_mount_report` + 角色身份：挂载
    target_type="character"、evaluation_scope="character"、报告标题
    「角色级闭环评测报告」、metrics.csv section "character"、措辞粒度词
    "角色"/核算键 "characters"）；`random_pool_size` 语义同场景（随机
    抽样池 = 库角色标签全集，缺省回落 |tag_universe|）；口径细节见核
    docstring。
    """
    return _assemble_mount_report(results, character_gt, set(tag_universe),
                                  thetas=thetas, ks=ks,
                                  random_pool_size=random_pool_size,
                                  meta=meta,
                                  target_type=_CHARACTER_TARGET_TYPE,
                                  evaluation_scope=_CHARACTER_EVALUATION_SCOPE,
                                  report_title=_CHARACTER_REPORT_TITLE,
                                  csv_section=_CHARACTER_CSV_SECTION,
                                  unit_label=_CHARACTER_UNIT_LABEL,
                                  accounting_key=_CHARACTER_ACCOUNTING_KEY)


def render_character_report_md(report: dict) -> str:
    """report dict → 人读 markdown（角色薄壳：`_render_mount_md` + 角色
    标题与角色措辞——正文粒度词「角色宏平均」等随 unit_label 走）。"""
    return _render_mount_md(report, _CHARACTER_REPORT_TITLE,
                            unit_label=_CHARACTER_UNIT_LABEL,
                            accounting_key=_CHARACTER_ACCOUNTING_KEY)


def write_character_report(run_dir: Path, report: dict) -> None:
    """角色报告三件套落盘（薄壳：`_write_mount_report` + 角色身份——
    grid 行 section="character"、标题「角色级闭环评测报告」、md 措辞
    角色粒度词）。"""
    _write_mount_report(run_dir, report, _CHARACTER_CSV_SECTION,
                        _CHARACTER_REPORT_TITLE,
                        unit_label=_CHARACTER_UNIT_LABEL,
                        accounting_key=_CHARACTER_ACCOUNTING_KEY)


# ------------------------------------------------ 读侧（badcase 角色视图，spec §5.2/§5.3）
#
# 消费 raw_results.json 行（gt 嵌套 {character_id: {tag_id: rel}}、produced
# 八键含 target_type/target_id/evidence、trace 候选行带复合键）+ meta 起跑
# 留痕，出逐角色摘要行与单角色明细两表——主体镜像 scene 版（同一套
# `_scene_metrics` 计分、`_eligible` 资格域、排序与 None≠0 纪律），差异
# 两处：ranked/挂载/归因全按 target_type="character" 过滤（同标签跨角色
# 实例互不串扰）；meta 区从 content.content.characters[] 提取角色三键。

def _character_meta(content: "ContentJSON | None",
                    character_id: str) -> dict | None:
    """content（编排层现读的 ContentJSON）中该角色的元信息三键
    （character_id/name/description）；content 缺失（root 缺失/读不了
    ——编排层已兜 None）或角色不在 content → None（None≠0「暂无」，
    元信息失败不弄挂明细端点）。"""
    if content is None:
        return None
    for character in (getattr(getattr(content, "content", None),
                              "characters", None) or []):
        if getattr(character, "character_id", None) == character_id:
            return {"character_id": character.character_id,
                    "name": character.name,
                    "description": character.description}
    return None


def character_summaries(rows: list[dict], character_library_ids: set[str], *,
                        character_names: (
                            dict[str, dict[str, str]] | None) = None,
                        universe: Sequence[str] | None = None,
                        theta: float = MOUNT_PRIMARY_THETA,
                        k: int = MOUNT_PRIMARY_K) -> dict:
    """逐角色摘要（badcase 角色视图主表，spec §5.2）：raw 行 × 该行嵌套
    gt 的每个角色一行。

    - 每行 12 键（scene_summaries 11 键 + 角色名通道，spec §5.2 + 裁决）：
      四指标（p_at_k/r_at_k/ndcg_at_k/hit_at_k，θ 门统一——该 θ 下相关集
      全空或失败片 → None；零产出自然 0 分；hit 转 bool）+ n_produced
      （该角色挂载条数，含空间外）+ n_relevant（角色 gt∩库 ≥θ 计数，
      失败片也照数，与 summarize_movies 同纪律）+ elapsed_ms；
    - `character_names`：角色名通道（spec §5.2 character_name 列，Task 5
      编排层自 content.json 构建传入）——嵌套 {tt: {character_id: name}}，
      行内 character_id 之后、ok 之前上屏；映射缺该角色/形参缺省 → None
      （None≠0「暂无」，名称缺失不影响指标列）；
    - `universe`：计分资格域（meta.tag_universe 转传，`_scoring_space`；
      None = 旧 run 回落批内 gt_space ∩ 库——与 scene_summaries 同款，
      修复波 I-2：子集 run 不再与写侧 universe 漂移）；
    - ranked = 计分资格条目（`_eligible`，target_type="character"）前 k
      ——实例级计分，同标签跨角色不去重不做代表制（写侧样本口径同款）；
    - 排序仿 scene_summaries：失败置顶 → p_at_k 升序 → null 垫底 →
      同分 tt/character_id 字典序（垫底键只看 p）；
    - 载荷恰三键 {theta, k, rows}（与 scene_summaries 同形）。
    """
    theta = float(theta)
    k = int(k)
    space = _scoring_space(rows, character_library_ids, universe)
    names_by_movie = character_names or {}
    out: list[dict] = []
    for row in rows:
        ok = row.get("ok")
        movie_names = names_by_movie.get(row["tt"]) or {}
        for character_id, tags in (row.get("gt") or {}).items():
            relevance = {tag: float(score)
                         for tag, score in (tags or {}).items()
                         if tag in character_library_ids}
            entries = _eligible(row, character_id, space,
                                target_type=_CHARACTER_TARGET_TYPE)
            if ok:
                p, r, ndcg, hit = _scene_metrics(
                    tuple(entry["tag_id"] for entry in entries[:k]),
                    relevance, theta, k)
            else:  # 失败片角色行：指标 None（与 summarize_movies 同纪律）
                p = r = ndcg = hit = None
            out.append({
                "tt": row["tt"],
                "title": row.get("title"),
                "character_id": character_id,
                "character_name": movie_names.get(character_id),
                "ok": ok,
                "n_produced": len(_mounted(
                    row, character_id,
                    target_type=_CHARACTER_TARGET_TYPE)),
                "n_relevant": sum(1 for score in relevance.values()
                                  if score >= theta),
                "p_at_k": p,
                "r_at_k": r,
                "ndcg_at_k": ndcg,
                "hit_at_k": hit,
                "elapsed_ms": row.get("elapsed_ms"),
            })
    out.sort(key=lambda item: (item["ok"] is True, item["p_at_k"] is None,
                               item["p_at_k"] if item["p_at_k"] is not None
                               else 0.0,
                               item["tt"], item["character_id"]))
    return {"theta": theta, "k": k, "rows": out}


def character_detail(rows: list[dict], tt: str, character_id: str,
                     library_ids: set[str], library_names: dict[str, str], *,
                     universe: Sequence[str] | None = None,
                     theta: float = MOUNT_PRIMARY_THETA,
                     k: int = MOUNT_PRIMARY_K,
                     content: "ContentJSON | None" = None) -> dict | None:
    """单角色明细（badcase 角色视图抽屉载荷，spec §5.3）。

    - 包层：tt/title/ok/error/elapsed_ms/theta/k + 角色元信息三键
      （content 提供且角色在 `content.content.characters[]` 时；缺失 →
      None——None≠0「暂无」）；
    - `universe`：计分资格域（meta.tag_universe 转传，`_scoring_space`；
      None = 旧 run 回落批内 gt_space ∩ 库——与 scene_detail 同款，
      修复波 I-2：子集 run 不再与写侧 universe 漂移）；
    - `top`：计分资格条目前 k（rank 1 起）——标签/Sf/GT 原分（本角色 gt
      无该标签 → None：资格域资格 ≠ 本角色相关）/命中（gt_score ≥ θ
      门）/证据（EvidenceCard 四字段列表原样）；
    - `misses`：≥θ 相关 ∧ 不在系统 top-k（R@k 语义的漏检面；GT 原分可见，
      别的门槛肉眼可判），按 (-gt_score, tag_id) 排，tag_name 从库回填
      （缺 → None）；`lost_at` 复用 movie_breakdown._lost_at（kept_below_k
      / unrecalled / outcome 透传 / trace 缺失 → None，恒写键）——outcome
      按 (tag_id, "character", character_id) 复合键取（`_outcome_by_mount`
      target_type="character"：他粒度/他角色的 kept 不掩护本角色的
      unrecalled/m_cap，spec §4.5），名次取截断前全表（rank_of），
      kept_below_k 不依赖 trace；
    - `out_of_space`：挂载产出中不在计分资格域的条目（不计分只列名，与
      门参无关）；
    - `trace`：角色过滤候选（target_type=="character" ∧
      target_id==character_id，服务端序=召回序）+ 过滤子集漏斗十键
      （funnel_counts 同数；batches/fabricated/max_tags 为影片级上下文
      原样带入——批次与编造不挂角色维度）；trace 缺失（老 run/失败片）
      → None（键恒在）；
    - 失败片三表全空、error 原样、trace=None（角色元信息照常——数据集
      元信息与 run 成败无关）；未知 tt 或 character_id 不在该行嵌套 gt
      （含他片角色）→ None（编排层 404）。
    """
    row = next((item for item in rows if item.get("tt") == tt), None)
    if row is None or character_id not in (row.get("gt") or {}):
        return None
    theta = float(theta)
    k = int(k)
    gt_character = row.get("gt").get(character_id) or {}
    relevance = {tag: float(score) for tag, score in gt_character.items()
                 if tag in library_ids}
    space = _scoring_space(rows, library_ids, universe)
    entries = _eligible(row, character_id, space,
                        target_type=_CHARACTER_TARGET_TYPE)
    rank_of = {entry["tag_id"]: index
               for index, entry in enumerate(entries)}
    detail = {
        "tt": row["tt"],
        "title": row.get("title"),
        "ok": row.get("ok"),
        "error": row.get("error"),
        "elapsed_ms": row.get("elapsed_ms"),
        "theta": theta,
        "k": k,
        "character": _character_meta(content, character_id),
        "top": [],
        "misses": [],
        "out_of_space": [],
        "trace": None,
    }
    if not row.get("ok"):
        return detail  # 失败片：三表全空、error 原样、trace=None
    for index, entry in enumerate(entries[:k]):
        gt_score = gt_character.get(entry["tag_id"])
        detail["top"].append({
            "rank": index + 1,
            "tag_id": entry["tag_id"],
            "tag_name": entry.get("tag_name"),
            "sf": entry.get("sf"),
            "gt_score": gt_score,
            "hit": gt_score is not None and gt_score >= theta,
            "evidence": list(entry.get("evidence") or []),
        })
    detail["out_of_space"] = sorted(
        ({"tag_id": entry["tag_id"], "tag_name": entry.get("tag_name"),
          "sf": entry.get("sf")}
         for entry in _mounted(row, character_id,
                               target_type=_CHARACTER_TARGET_TYPE)
         if entry["tag_id"] not in space),
        key=lambda item: (-float(item.get("sf", 0.0)), item["tag_id"]))
    top_k = {entry["tag_id"] for entry in entries[:k]}
    trace = row.get("trace")
    if not isinstance(trace, dict):
        trace = None
    outcome_by_mount = (None if trace is None else _outcome_by_mount(
        trace, character_id, target_type=_CHARACTER_TARGET_TYPE))
    detail["misses"] = [
        {"tag_id": tag,
         "tag_name": library_names.get(tag),
         "gt_score": relevance[tag],
         "lost_at": _lost_at(tag, outcome_by_mount, rank_of, k)}
        for tag in sorted((t for t, score in relevance.items()
                           if score >= theta and t not in top_k),
                          key=lambda t: (-relevance[t], t))]
    if trace is not None:
        character_candidates = [
            c for c in (trace.get("candidates") or [])
            if c.get("target_type") == _CHARACTER_TARGET_TYPE
            and c.get("target_id") == character_id]
        detail["trace"] = {
            # 过滤子集漏斗：候选键替换为角色子集、影片级批次/编造/上限
            # 原样带入（funnel_counts 对形状残缺键有缺省防御）
            "counts": funnel_counts(
                {**trace, "candidates": character_candidates}),
            "candidates": character_candidates,
        }
    return detail
