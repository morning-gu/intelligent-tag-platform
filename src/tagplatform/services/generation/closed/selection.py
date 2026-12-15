"""全局选择（closed 两臂共用）：per-dir 保底 + 补足 + 终序（Phase 1+2 Task 8）。

producer 现行 5.5（v10 有效目录保底语义）逐字节搬出 + 形状中性化：选择
输入从挂载元组 `(sf, it, evidence, mount)` 改为 `SelectionRow` 行对象
（dir_id/applicability 预解析入行，选择阶段的键与打分/挂载阶段的值一一
对应，语义零变化）。closed-scorer Phase 1+2 的提取目标：legacy 臂与
scorer v5 臂共用同一选择本体。

- 每组（dir_id）Sf 最高 1 条保底，组内最高 Sf **严格大于** Z
  （closed_selection_threshold）的目录才有保底资格——无资格目录的条目
  全部并入补足池靠全局 Sf 竞争；
- 有效目录数超 M 时保底间按 Sf 竞争截断（严格不超 M）；
- 剩余判定按 Sf 降序取前 M−len(保底) 补足；输出整体按 Sf 降序重排
  （入库行序 = 相关度降序的既有口径，v5 起如此）；
- trace 非空时采集终局：selected 全员 kept；入池减 selected 的差集记
  m_cap（两组 tag_id 不相交，与 resolve 末次为准的覆盖语义互不干扰）。

选择发生在挂载解析之后（v6 前置）——入池行必已可挂载，选出的每一条
都能落库。M 由调用方钳 ≥0（负切片产生截尾怪相；前端 InputNumber 已
min=1）。5.6 汇总日志不在此发射：logger 归属 producer 模块（既有测试
对 producer logger 的 caplog 断言是搬出零漂移的回归锚），口径数经
`selection_counts` 与选择本体同源取用。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

from dataclasses import dataclass

from tagplatform.services.generation.trace import ProduceTrace
from tagplatform.services.tags.mounting import Mount


@dataclass
class SelectionRow:
    """全局选择的一行：挂载完成、终分已定的判定。

    - sf：终分（legacy = a·Semb+b·Sapp+c·Sevi、门控 G 已在入池前淘汰为
      0 分行；v5 = a·Semb+b·Srel+c·Sevi，门控淘汰同样前置）；
    - tag_id：标签 id（库内候选；编造 id 两臂都在入池前过滤）；
    - dir_id：候选归属目录（per-dir 保底的组键，召回时即定死）；
    - applicability：适用性/relevance 腿的 1–5 原分（trace 回填口径）；
    - evidence：该判定的证据列表（挂载解析产物）；
    - mount：落库挂载点。
    """

    sf: float
    tag_id: str
    dir_id: str
    applicability: int
    evidence: list
    mount: Mount


def _guarantee_plan(rows: list[SelectionRow], *, max_tags: int,
                    threshold: float) -> tuple[list[SelectionRow],
                                               list[SelectionRow]]:
    """per-dir 组头 → 有效目录 → 保底竞争截断（5.5 前半，单源）。

    best_per_dir 取组内 sf 最高（首个遇平局保留——与搬出前同款严格 >
    比较语义）；valid_entries 为组头 sf 严格 > threshold 的有效目录行；
    tops 按 sf 降序截断 M——保底集。
    """
    best_per_dir: dict[str, SelectionRow] = {}
    for row in rows:
        kept = best_per_dir.get(row.dir_id)
        if kept is None or row.sf > kept.sf:
            best_per_dir[row.dir_id] = row
    valid_entries = [row for row in best_per_dir.values()
                     if row.sf > threshold]
    tops = sorted(valid_entries, key=lambda row: -row.sf)[:max_tags]
    return valid_entries, tops


def selection_counts(rows: list[SelectionRow], *, max_tags: int,
                     threshold: float) -> tuple[int, int]:
    """(有效目录数, 保底数)：两臂 5.6 选择汇总日志的口径数。

    与 `global_select` 同一 `_guarantee_plan` 单源取数——汇总口径随选择
    本体走，不会两处漂移。max_tags 假定已钳 ≥0（调用方口径）。
    """
    valid_entries, tops = _guarantee_plan(rows, max_tags=max_tags,
                                          threshold=threshold)
    return len(valid_entries), len(tops)


def global_select(rows: list[SelectionRow], *, max_tags: int,
                  threshold: float,
                  trace: ProduceTrace | None) -> list[SelectionRow]:
    """全局选择（producer 5.5 逐字节搬出 + 形状中性化）→ 终序行列表。

    保底集（`_guarantee_plan`）+ 补足池（top_ids 之外的入池行按 sf 降序
    取前 M−len(tops)）合并后整体按 sf 降序重排；trace 非空时回填终局
    kept/m_cap（纯旁观，不参与任何判定）。
    """
    _valid_entries, tops = _guarantee_plan(rows, max_tags=max_tags,
                                           threshold=threshold)
    top_ids = {row.tag_id for row in tops}
    rest = sorted((row for row in rows if row.tag_id not in top_ids),
                  key=lambda row: -row.sf)
    # 输出整体按 Sf 降序：保底与补足合并后重排（入库行序 = 相关度
    # 降序的既有口径，v5 起如此）
    selected = sorted(tops + rest[: max(max_tags - len(tops), 0)],
                      key=lambda row: -row.sf)
    if trace is not None:
        # 采集点 7：全局选择落定——selected 全员 kept；入池减 selected
        # 的差集（可挂载但被 M 截下）记 m_cap。两组 tag_id 不相交，与
        # resolve 末次为准的覆盖语义互不干扰
        selected_ids = {row.tag_id for row in selected}
        for row in selected:
            trace.resolve(row.tag_id, "kept",
                          applicability=row.applicability, sf=row.sf)
        for row in rows:
            if row.tag_id not in selected_ids:
                trace.resolve(row.tag_id, "m_cap",
                              applicability=row.applicability, sf=row.sf)
    return selected
