# 闭环置信度计算开关——设计稿（2026-12-11）

## 意图与动机

闭环任务的置信度计算（Craw = Ccons + Cver + Cmod）每标签需要 3 次
LLM 调用（Ccons 重评 2 次 + Cver 核验 1 次）。运营侧需要一个全局配置
开关：关闭时跳过整个计算流程，省掉 3×N 次调用；此时标签的置信度列
为空，前端显示"暂无"。

现状关键事实（已核实）：
- 前端已天然支持空值：ReviewCenter 对 `confidence === null` 显示
  "暂无"（ReviewCenter.tsx:590-592）；任务结果表已判 null
  （TaskTagResults.tsx:157，显示"—"）。前端零逻辑改动。
- DB 列 `pre_asset_tag.confidence` nullable（models.py:201），审核
  排序 nullslast，评测分桶过滤 None——入库链路对 NULL 全友好。
- 卡点在后端三处：`ProducedTag.confidence` 必填 float（producer 一定
  填 Sevi）；`results.py:69` 反解析把 null 折 0.0（run 导入路径）；
  `GenerationRunResultOut.confidence: float = 0.0`（results 端点）。

## 方案

**分歧点拍板：A. 全局 Settings 开关**（备选 B 任务级 policy 字段、
C 两级，均否）。理由：动机是省调用成本，属部署级运营决策；任务级
字段有 `min_confidence`"建了没人消费"的前车之鉴；改动面最小。

## 改动清单

1. **`settings.py`**：新增 `closed_confidence_enabled: bool = True`
   （env `TAGPLT_CLOSED_CONFIDENCE_ENABLED` 覆盖，命名贴既有
   `closed_confidence_*` 族）。默认 True = 保持现状。注释写明：关 =
   不算 Craw、confidence 落 NULL、MD 报告不产出。
2. **`tasks/runner.py`**（`_produce_asset`，约 :289）：closed 分支
   条件加 `settings.closed_confidence_enabled`；关闭时把该资产全部
   tags 的 `confidence` 置 None。`_write_closed_audit` 的
   `confidence_results=[]` 空列表路径已存在（降级路径同款），audit
   JSON 自然无置信度节。
3. **`base.py`**：`ProducedTag.confidence: float` → `float | None`
   （类型放宽；所有 producer 照旧赋值，零行为变化；confidence.py:676
   已有 None 兜底 `else 0.5`）。
4. **`results.py:69`**：null 透传——`row.get("confidence") is None`
   时填 None，不再折 0.0。旧 results.json 行都带值，不受影响。
5. **`generation_runs.py:140`**：`confidence: float = 0.0` →
   `float | None = None`（results 端点透出 null）。
6. **前端**：仅 TaskTagResults.tsx:157 的"—"顺手统一为"暂无"。

## 语义边界（non-goals）

- **降级语义不动**：apply_confidence 内部失败时保留 producer 原
  confidence（Sevi）——既有用户口径"降级，不落任务 failed"是另一条
  语义，开关关闭 ≠ 计算失败。DB 里 confidence 三态：Craw（算过）/
  Sevi（算过但降级）/ NULL（开关关，没算）。
- **open/websearch 不受影响**：各自的 producer 照旧填 confidence，
  开关只管 closed 的 Craw 计算。
- **审核筛选行为**：confidence_min/max 筛选下 NULL 行被 SQL 语义
  天然排除——没算置信度的行不参与置信度筛选，预期行为不改。
- 不做任务级开关、不加前端表单项。
- DB 旧行不动。

## 测试计划

- 开关关（monkeypatch settings）：apply_confidence 不被调用（mock
  断言）、落库行 confidence 为 None、results.json 行 confidence 为
  null、audit JSON 无置信度节。
- 开关开：现有 `tests/test_closed_confidence.py` 全量回归。
- `results.py` 解析 null 行 → None（导入路径不再折 0.0）。
- `GenerationRunResultOut` 对 None 透传。
- 前端：TaskTagResults null → "暂无"。

## 验收口径

开关关时跑一个 closed 任务：审核中心该资产行置信度列显示"暂无"，
任务结果表显示"暂无"，`run_dir/audit/` 无置信度 MD，LLM 调用数
不包含重评/核验部分；开关开时行为与现状完全一致。
