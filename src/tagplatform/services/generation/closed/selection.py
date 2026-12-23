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

scope-unification B1b（2026-12-20，拍板 2）：M 收窄为内容级——
`global_select` 只吃 content 行；场景/角色行改走 `select_mount_rows`
逐挂载点 (target_type, target_id) 分组收窄（每挂载点 cap 条，超限
m_cap），不参与全局 K 竞争、不吃 M 名额。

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
    - mount：落库挂载点；
    - target_type/target_id：实例维度（Phase 3 多挂载实例——同 tag_id
      在 scene/character 池逐锚点多实例，各自独立进选择池竞争；缺省
      content 形态，content 路径行为不变）。同一标签多实例"各占名额"
      （用户拍板 3：不合并、不互斥）——实例键是选择/trace 的行身份。
    """

    sf: float
    tag_id: str
    dir_id: str
    applicability: int
    evidence: list
    mount: Mount
    target_type: str = "content"
    target_id: str = ""


def _instance_key(row: SelectionRow) -> tuple[str, str, str]:
    """行实例键（Phase 3 多实例维度）：(tag_id, target_type, target_id)。
    global_select / top_select 共用（闭环策略化 T6 提取）。"""
    return (row.tag_id, row.target_type, row.target_id)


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


def top_select(rows: list[SelectionRow], *, max_tags: int,
               trace: ProduceTrace | None) -> list[SelectionRow]:
    """全局保留（纯 top-M，闭环策略化 T6）：按 sf 降序取前 max_tags。

    无目录保底、无阈值——分数域无关（Sf / rank 分 / RRF 归一分统一
    适用，spec §5.6；12-23 实验"去保底"口径）。trace 口径与
    global_select 同款（选中 kept、其余 m_cap，实例键同款）；
    max_tags 钳 ≥0（负切片产生截尾怪相——与 global_select 同款口径）；
    池小于 M → 全保留。
    """
    max_tags = max(max_tags, 0)
    ordered = sorted(rows, key=lambda row: -row.sf)
    selected = ordered[:max_tags]
    if trace is not None:
        selected_keys = {_instance_key(row) for row in selected}
        for row in selected:
            trace.resolve(row.tag_id, "kept",
                          applicability=row.applicability, sf=row.sf,
                          target_type=row.target_type,
                          target_id=row.target_id)
        for row in rows:
            if _instance_key(row) not in selected_keys:
                trace.resolve(row.tag_id, "m_cap",
                              applicability=row.applicability, sf=row.sf,
                              target_type=row.target_type,
                              target_id=row.target_id)
    return selected


def global_select(rows: list[SelectionRow], *, max_tags: int,
                  threshold: float,
                  trace: ProduceTrace | None) -> list[SelectionRow]:
    """全局选择（producer 5.5 逐字节搬出 + 形状中性化）→ 终序行列表。

    保底集（`_guarantee_plan`）+ 补足池（top 键之外的入池行按 sf 降序
    取前 M−len(tops)）合并后整体按 sf 降序重排；trace 非空时回填终局
    kept/m_cap（纯旁观，不参与任何判定）。

    Phase 3 实例键：行身份从 tag_id 扩为 (tag_id, target_type,
    target_id)——同标签多实例各自计数（top 选中时另一实例不误判 m_cap；
    入池/选中集合按实例键求差）。保底组键仍是 dir_id（目录级保底语义
    不变——同目录多实例竞争组头）。trace resolve 按行携带的实例键
    （缺省 content 形态与 content 路径调用一致）。

    B1b（2026-12-20）起调用方只传 content 行（M 收窄为内容级——
    场景/角色行走 `select_mount_rows`，不在此吃 M 名额）；函数本体与
    content-only 输入的行为不变。
    """
    _valid_entries, tops = _guarantee_plan(rows, max_tags=max_tags,
                                           threshold=threshold)

    def _key(row: SelectionRow) -> tuple[str, str, str]:
        return (row.tag_id, row.target_type, row.target_id)

    top_keys = {_instance_key(row) for row in tops}
    rest = sorted((row for row in rows if _instance_key(row) not in top_keys),
                  key=lambda row: -row.sf)
    # 输出整体按 Sf 降序：保底与补足合并后重排（入库行序 = 相关度
    # 降序的既有口径，v5 起如此）
    selected = sorted(tops + rest[: max(max_tags - len(tops), 0)],
                      key=lambda row: -row.sf)
    if trace is not None:
        # 采集点 7：全局选择落定——selected 全员 kept；入池减 selected
        # 的差集（可挂载但被 M 截下）记 m_cap。两组实例键不相交，与
        # resolve 末次为准的覆盖语义互不干扰
        selected_keys = {_instance_key(row) for row in selected}
        for row in selected:
            trace.resolve(row.tag_id, "kept",
                          applicability=row.applicability, sf=row.sf,
                          target_type=row.target_type,
                          target_id=row.target_id)
        for row in rows:
            if _instance_key(row) not in selected_keys:
                trace.resolve(row.tag_id, "m_cap",
                              applicability=row.applicability, sf=row.sf,
                              target_type=row.target_type,
                              target_id=row.target_id)
    return selected


def select_mount_rows(rows: list[SelectionRow], *, cap: int,
                      trace: ProduceTrace | None) -> list[SelectionRow]:
    """场景/角色行的每挂载点收窄（scope-unification B1b，拍板 2）。

    按 (target_type, target_id) 分组、组内 sf 降序取前 cap——挂载点级
    名额与全局 M 解耦：mount 行不吃 M 名额、不参与内容级 K 竞争（M 只
    控 content 池，见 `global_select`），选出即直接进产出。trace 非空
    时回填终局 kept/m_cap（口径与 `global_select` 同款：组内前 cap 全员
    kept、超限差集 m_cap，按行携带的实例键 resolve）；trace None 时纯
    截断。cap 由调用方保证 ≥0（producer 侧传模块常量——负切片会产生
    「截尾怪相」，与 M 的钳制约定同款）；空入池行返回空列表（content-
    only 路径行为不变）。
    """
    groups: dict[tuple[str, str], list[SelectionRow]] = {}
    for row in rows:
        groups.setdefault((row.target_type, row.target_id), []).append(row)
    selected: list[SelectionRow] = []
    dropped: list[SelectionRow] = []
    for group_rows in groups.values():
        ordered = sorted(group_rows, key=lambda row: -row.sf)
        selected.extend(ordered[:cap])
        dropped.extend(ordered[cap:])
    if trace is not None:
        # 采集点：每挂载点收窄落定——组内前 cap kept、超限差集 m_cap
        # （纯旁观，不参与判定）
        for row in selected:
            trace.resolve(row.tag_id, "kept",
                          applicability=row.applicability, sf=row.sf,
                          target_type=row.target_type,
                          target_id=row.target_id)
        for row in dropped:
            trace.resolve(row.tag_id, "m_cap",
                          applicability=row.applicability, sf=row.sf,
                          target_type=row.target_type,
                          target_id=row.target_id)
    return selected
