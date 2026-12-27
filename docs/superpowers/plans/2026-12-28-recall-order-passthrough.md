# 召回序直通对照臂（recall_order）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 排序词表新增 `recall_order` 直通策略（零排序调用，最终输出 = 召回池原序前 M、分数全 1），并跑通「llm_global k10 + 直通」对照 run 归档入锚。

**Architecture:** 纯增量策略——config 层加词表项与交叉校验，producer `_produce_v2` 在既有建行链前插直通分支（不动三腿分派/融合路径），report 层加说明行；随后起跑对照 run 并对账，同步归档文档与页面。

**Tech Stack:** Python（pydantic-free 数据类）/ pytest / FastAPI 评测编排（既有）

**Spec:** docs/superpowers/specs/2026-12-28-recall-order-passthrough-design.md

## Global Constraints

- 分支 `feat/closed-recall-order`；设计稿+计划随分支入库（2026-12-28 拍板）。
- **REF 复现红线**：既有三腿分派（producer.py:576-596）、融合（:597-667）、选择（:676-695）路径逐字节不改动；直通只新增分支。
- 词表纪律：词表外/值非法 ValueError，参数不得静默当缺省。
- 直通 run 口径与此前批次一致：content-scores 数据集 / movietags-content.xlsx（v9db23582）/ 全部 131 部 / 置信度关 / Qwen3.8-27B（服务端缺省）。
- 服务固定 8200；kill 与 start 分两次调用；三探活（health / SPA 200 / API 401）；日志 /tmp/tagplatform-backend.log。
- 提交署名 `Co-Authored-By: Claude Code <noreply@anthropic.com>`。
- .env（BOCHA key/SESSION_SECRET/DB 密码）绝不入库；.git/credentials 的 token 勿回显。
- 网关 418 风控整墙期（~4h，ok=True 包装体）：探针判别后择机续跑，不盲目重试。

## Review Focus

1. **recall_order 与其他排序腿混交请求**——合理预期：400 拒绝，不静默忽略多余腿。test_recall_order_combination_rejected（Task 1）。
2. **直通 run 的 trace 漏斗不变量**——每个候选收敛 kept/m_cap，无 scored/gate 中间态残留（终评 I2 同款）。test_v2_recall_order_trace_funnel_and_m_truncation（Task 2）。
3. **池小于 M**——LLM 少给 id 或 max_tags > 池时全保留输出，不崩、不静默丢。Task 2 池 2 条 M=10 断言。
4. **meta 往返保真**（retry 场景 config_from_meta）——recall_order 条目往返后 ranking_strategies 相等。test_recall_order_meta_roundtrip（Task 1）。
5. **报告说明行触发面**——仅直通 run 显示说明行，普通 run（含直选 run）不受影响。Task 3 两向测试。

---

### Task 1: 配置层——词表、解析与交叉校验

**Files:**
- Modify: `src/tagplatform/services/generation/closed/run_config.py`（词表区 ~:100-121；交叉校验区 resolve_eval_config 内 ~:520-545）
- Test: `tests/test_closed_run_config.py`

**Interfaces:**
- Consumes: 既有 `RankStrategySpec`（type/input_domain/criterion/top_k）、`resolve_eval_config(settings, partial)`、交叉校验二（置信度）/四（weighted）原样。
- Produces: 常量 `RANK_RECALL_ORDER: str = "recall_order"`；`RANK_STRATEGIES` 含第 4 项；校验行为（下述测试即契约）。

- [ ] **Step 1: 写失败测试**（沿用本文件既有 settings 构造模式）

```python
def test_recall_order_parse_single_leg():
    # resolve_eval_config(settings, {"ranking": {"strategies": [{"type": "recall_order"}]}})
    # → ranking_strategies == (RankStrategySpec("recall_order"),)

def test_recall_order_combination_rejected():
    # strategies=[{"type": "recall_order"}, {"type": "relevance_est"}]
    # → pytest.raises(ValueError, match="单独使用")

def test_recall_order_per_dir_retention_rejected():
    # ranking.strategies=[recall_order] + retention="per_dir" → ValueError match="单独"

def test_recall_order_mount_scopes_rejected():
    # target_scopes=["scene"] → ValueError match="挂载"

def test_recall_order_confidence_rejected():
    # confidence.enabled=True → ValueError（既有校验二覆盖——pin 防回归）

def test_recall_order_weighted_fusion_rejected():
    # ranking.fusion={"type": "weighted"} → ValueError（既有校验四覆盖——pin）

def test_recall_order_meta_roundtrip():
    # meta_config(cfg) → config_from_meta 往返：ranking_strategies 相等
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_closed_run_config.py -k recall_order -v`
Expected: FAIL（词表无 recall_order → 解析报「type 需为 …」类失败；组合校验类测试以缺校验失败）

- [ ] **Step 3: 实现**

- 词表：`RANK_RECALL_ORDER: str = "recall_order"`，入 `RANK_STRATEGIES` 元组末位。解析零改动（`_parse_rank_specs` 泛化，`RankStrategySpec` 缺省参数对 recall_order 无语义）。
- 交叉校验五（插在交叉校验四之后、`_finalize_fusion` 之前）：`recall_order` 在场且 `len(ranking_specs) > 1` → ValueError「召回序直通须单独使用，不与其他排序策略组合」；`retention == RETENTION_PER_DIR` 且 recall_order 在场 → ValueError（同前缀文案 + 「per_dir 保留不适用」）；`target_scopes` 含 scene/character 且 recall_order 在场 → ValueError（文案含「挂载」）。
- 置信度（校验二）/ weighted（校验四）对 recall_order 的拒绝是既有逻辑的自然结果，不新增代码。

- [ ] **Step 4: 跑测试确认通过 + 本文件全量回归**

Run: `python -m pytest tests/test_closed_run_config.py -v`
Expected: 全 PASS（含既有测试零漂移）

- [ ] **Step 5: Commit**（设计稿+计划随分支入库，一并 add）

```bash
git checkout -b feat/closed-recall-order
git add docs/superpowers/specs/2026-12-28-recall-order-passthrough-design.md \
        docs/superpowers/plans/2026-12-28-recall-order-passthrough.md \
        src/tagplatform/services/generation/closed/run_config.py \
        tests/test_closed_run_config.py
git commit -m "feat: 排序词表新增 recall_order 直通策略与交叉校验"
```

### Task 2: 编排层——producer 直通建行分支

**Files:**
- Modify: `src/tagplatform/services/generation/closed/producer.py`（`_produce_v2` 建行链 ~:597-667 之前插分支）
- Test: `tests/test_generation_closed.py`

**Interfaces:**
- Consumes: `RANK_RECALL_ORDER`（Task 1）；`SelectionRow`（selection.py:41，content 形态缺省）；既有 content_pool/trace 结构（:555-568 候选入册已先行）。
- Produces: 直通建行行为——content_pool 现序逐条建 `SelectionRow(sf=1.0, …, applicability=0, evidence=[])`；`verdict_by_key[key] = {"tag_id", "score": 0, "reason": ""}`、`leg_scores_by_key[key] = {}`、`sevi_by_key[key] = 0.0`（key=(tag_id, SCOPE_CONTENT, "")，模式同 ：652-667）。

- [ ] **Step 1: 写失败测试**（镜像 `test_v2_llm_rank_standalone_uses_full_pool` :2275 的 fixture/记录器模式）

```python
def test_v2_recall_order_passthrough_pool_order_and_sf(session, content_fixture):
    # 召回池序构造为 [t_c, t_a, t_b]（故意非字母序，证明非排序序）
    # 断言：产出序 == 池序； ProducedTag 分数全 == 1.0；llm 重排记录器零调用

def test_v2_recall_order_trace_funnel_and_m_truncation(session, content_fixture):
    # policy M=2、池 3 条：产出 2 条=池序前 2
    # trace 断言：前 2 kept、第 3 m_cap；无 scored/gate 残留（漏斗不变量）

def test_v2_recall_order_pool_smaller_than_m(session, content_fixture):
    # 池 2 条、M=10：全保留输出，序=池序
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_generation_closed.py -k recall_order -v`
Expected: FAIL（分支不存在——产出行为不符：现有路径对无 relevance_est/无重排腿的 rank_types 产出空 content_rows）

- [ ] **Step 3: 实现**

在建行链最前加直通分支（既有三分支整体保持为后续 elif/else，**不缩进改写其内部**）：

```python
if RANK_RECALL_ORDER in rank_types:
    # 召回序直通（2026-12-28）：池序建行、sf 全 1（无分数语义，与
    # 直选臂同构）——稳定排序保池序落盘，nDCG 读到池序
    for cand in content_pool:
        key = (cand.tag_id, SCOPE_CONTENT, "")
        content_rows.append(SelectionRow(
            sf=1.0, tag_id=cand.tag_id, dir_id=cand.dir_id,
            applicability=0, evidence=[],
            mount=Mount(SCOPE_CONTENT, spec.asset_id)))
        verdict_by_key[key] = {"tag_id": cand.tag_id, "score": 0, "reason": ""}
        leg_scores_by_key[key] = {}
        sevi_by_key[key] = 0.0
elif ranking is not None and not extra_orders:
    ...（既有三分支原样）
```

前置三腿分派块（:576-596）对 recall_order 自然空转（rank_types 不含三者）——不动。下游：retention=global → `top_select`（纯 top-M 稳定降序）保持池序；分数全 1 落盘即无阈直取口径。

- [ ] **Step 4: 跑测试确认通过 + 全文件回归（REF 红线）**

Run: `python -m pytest tests/test_generation_closed.py -v`
Expected: 全 PASS（既有 v2 测试零漂移=REF 复现红线守住）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/closed/producer.py tests/test_generation_closed.py
git commit -m "feat: producer 召回序直通建行分支（池序 sf 全 1）"
```

### Task 3: 报告层——直通说明行

**Files:**
- Modify: `src/tagplatform/services/eval/report.py`（`NOTE_DIRECT` 邻区 ~:66-73 加常量；检测 ~:279-281；插入 ~:341-342）
- Test: `tests/test_closed_eval.py`

**Interfaces:**
- Consumes: report 组装函数内 `config = meta.get("config")`（dict）与 md 头部说明行插入点（:341-342 NOTE_DIRECT 同款）。
- Produces: report 键 `ranking_passthrough`（True 仅直通 run）+ md 说明行。

- [ ] **Step 1: 写失败测试**（沿用本文件 NOTE_DIRECT 的既有测试模式）

```python
def test_report_note_recall_order_present():
    # meta.config.ranking.strategies=[{"type": "recall_order"}]
    # → report md 含「召回序直通 run」说明行；report["ranking_passthrough"] is True

def test_report_note_recall_order_absent_for_normal_ranking():
    # strategies=[{"type": "relevance_est", ...}] → 无该说明行、无该键
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_closed_eval.py -k recall_order -v`
Expected: FAIL（键/说明行不存在）

- [ ] **Step 3: 实现**

- 常量（字面量 "recall_order" 直接写在 report 层，**不 import generation 包**——同 NOTE_DIRECT 分层红线注释 ：275-278）：

```python
NOTE_RECALL_ORDER = (
    "召回序直通 run：排序分数无语义（全部为 1），P/R 各表的 θ 列为"
    "无阈直取口径；输出序 = 召回池原序，nDCG 与 Spearman 反映召回池"
    "序质量。")
```

- 检测（:281 前后）：

```python
if isinstance(config, dict) and any(
        s.get("type") == "recall_order"
        for s in ((config.get("ranking") or {}).get("strategies") or [])):
    report["ranking_passthrough"] = True
```

- 插入（:342 旁）：`if report.get("ranking_passthrough"): lines += [f"> ℹ {NOTE_RECALL_ORDER}", ""]`

- [ ] **Step 4: 跑测试确认通过 + 本文件回归**

Run: `python -m pytest tests/test_closed_eval.py -v`
Expected: 全 PASS（直选 run 的 NOTE_DIRECT 行为不受影响）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/report.py tests/test_closed_eval.py
git commit -m "feat: 直通 run 报告说明行（无阈直取口径标注）"
```

### Task 4: 对照 run 起跑与数值对账（实验执行，无代码改动）

**Files:** 无（产物 = run 落盘 data/outputs/eval/closed/ + ledger 记录）

**Interfaces:**
- Consumes: Task 1-3 代码（服务以分支工作树起跑即生效）；A2 run（run-20261226-110438-7261）meta 反查 dataset/movies/并发起跑参数。

- [ ] **Step 1: 起服务（分支代码）**

走 restart-service 技能。豁免记录：本特性纯后端、无 UI 改动，跳过其第 1 步前端重建（dist 不变），kill / start / 三探活照做（kill 与 start 分两次调用）。

- [ ] **Step 2: 起跑对照 run**

POST /api/v1/eval/runs（admin 鉴权沿用此前批次配方；dataset/movies/concurrency/library/gt/input_modality（plot_dialogue）从 A2 run meta 反查同款）。配置体核心字段：

```json
{"recall": {"strategies": [{"type": "llm_global", "top_k": 10}]},
 "ranking": {"strategies": [{"type": "recall_order"}], "retention": "global"},
 "confidence": {"enabled": false},
 "strategy": "pipeline"}
```

Expected: 202/RunCreatedOut；轮询至 succeeded 131/131。418 风控 → 探针判别择机续跑。

- [ ] **Step 3: 数值对账（全过才算任务完成）**

Run: 提取 report.json 三主指标；`scripts/eval_closed_compare.py` 对 REF（run-20261223-154004-2df6）与 65ee。
Expected:
- vs REF 0.838/0.658/0.750：三指标全面更低（对照预期「远逊管线」，差距量级与直选锚 68f2 0.713/0.550/0.595 相当或更好）
- vs 65ee K50 直取下界 0.698/0.617/0.607：量级一致（K10 精度导向提示词的 P 侧效应记录在案，不做显著性断言）
- nDCG@10 / P@10(N=3) 与全表可比（直通特有：nDCG 有效读池序）
- 直通 run 的 report.md 含 Task 3 说明行

- [ ] **Step 4: ledger 记录数字与 run 尾号**

### Task 5: 归档文档与页面同步

**Files:**
- Modify: `docs/close/2026-12-25-recall-rank-experiment-matrix.md`（§3.1 对照锚点表加行；§6 run 索引加行；§1/§4 若有新结论一句话）
- Modify（不提交）: `docs/close/2026-12-28-recall-rank-matrix.html`（`DATA.baseline_rows` 加行 + 相关说明；实施时读文件定位渲染）

**Interfaces:**
- Consumes: Task 4 的 run 尾号与三主指标 + nDCG。

- [ ] **Step 1: 文档更新**——对照锚点表加行：`召回序直通（llm_global k10，run 尾号）| P | R | N3 | 单调用基线：无阈直取口径，θ 列不适用；vs 65ee K50 直取行 = 覆盖/精度导向提示词对照`；run 索引加行。
- [ ] **Step 2: 页面同步**（untracked 冻结快照，顺手更新不入库）——`DATA.baseline_rows` 加直通行；git status 确认 HTML 仍未 staged。
- [ ] **Step 3: Commit 文档**

```bash
git add docs/close/2026-12-25-recall-rank-experiment-matrix.md
git commit -m "docs: 召回序直通对照锚入档"
```

- [ ] **Step 4: 走 finishing-a-development-branch**（推送建 PR 待用户拍板）
