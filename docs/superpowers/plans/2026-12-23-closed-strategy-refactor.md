# 闭环打标召回/排序策略化重构 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把闭环管线的召回/排序抽象为可插拔策略（6 召回 + 2 排序 + 2 保留）与组合器（均值融合 / RRF），schema v2 化，默认质量档，评测页面四分组改版。

**Architecture:** 在 `ClosedRunConfig` 上新增 v2 策略字段（`recall_strategies`/`ranking_strategies`/`retention`/`rrf_k`），producer 按 `recall_strategies is None`（v1 兼容路径，旧 run 重试）分派；v2 路径复用 scorer 原语与新策略模块，挂载池（scene/character）两版本共用同一打分段（纯搬出提取）。前端表单重排四分组 + 记录列表精简。

**Tech Stack:** Python 3.12 / FastAPI / pydantic（后端），React + antd 6 + vitest（前端），pytest。

**Spec:** `docs/superpowers/specs/2026-12-23-closed-strategy-refactor-design.md`（拍板记录 §12 一并生效；本计划与其冲突时以 spec 为准并停下确认）。

## Global Constraints

- v1 行为逐字节不变红线：`recall_strategies is None` 路径（旧 run 重试、`tests/test_generation_closed.py` 存量用例）零漂移；对 `_produce_v5` 的改动只允许"纯搬出"提取（仓库先例：`selection.py` 形状中性化）。
- 分层红线：`services/generation/closed/**` 不得 import fastapi。
- 模板红线：新模板常量放 `capabilities/prompts/templates.py`，节头沿用 `DIRECT_*_HEADER` 不新造；JSON 示例花括号双写转义；`{k}` 等占位符注入必须经一次 `.format(...)`。
- 禁用先验知识：新 prompt 不得引入数据集统计量。
- 兼容红线：旧 run（meta 无 `config.version`）列表展示、起跑配置摘要、重试（`config_from_meta`）一律走 v1 渲染/路径；`strategy="direct"` API 保留可起跑 + deprecation WARNING 日志。
- 权重串/None≠0 纪律沿用（前端 0/false 显式值必须随载荷发出，不得按 falsy 过滤）。
- 环境命令一律在仓库根执行、用 `.venv/bin/python`；worktree 内需先按惯例备好 `.venv` 符号链接与 `PYTHONPATH=src`。
- 提交信息中文短句 + 结尾 `Co-Authored-By: Claude Code <noreply@anthropic.com>`；每任务独立提交。

## Review Focus

1. **0/false 显式值**：前端提交 `frame_budget=0`、`enabled=false` 必须原样进载荷——测试：Task 8 提交用例断言 `req.recall.frame_budget === 0` 不被剔除。
2. **v1 旧 run 重试不误入 v2**：`config_from_meta` 遇无 `version` 键的 meta 必须产出 `recall_strategies=None`——测试：Task 1 用例断言 v1 meta 重建后 `recall_strategies is None` 且 `config_version==1`。
3. **llm_rank 单独使用**：无门控前提，重排输入=全部内容候选——测试：Task 6 用例断言 rerank 收到的候选数=池大小而非过门数。
4. **全量召回×相关性估计成本路径**：220 标签全池进批评分不崩、产出 M 条——测试：Task 6 小库全池端到端。
5. **RRF 归一分×top-M**：池小于 M 时输出=全池（不报错、不补假行）；RRF 序确定性（同分 tie-break）——测试：Task 5 `rrf_combine` 与 Task 6 `top_select` 用例。

---

### Task 1: run_config v2 字段与解析

**Files:**
- Modify: `src/tagplatform/services/generation/closed/run_config.py`
- Test: `tests/test_closed_run_config.py`

**Interfaces:**
- Produces（后续全部任务依赖）:
  - 词表常量：`RECALL_FULL/RECALL_VECTOR_GLOBAL/RECALL_VECTOR_PER_DIR/RECALL_LLM_GLOBAL/RECALL_LLM_PER_DIR/RECALL_GENERATE`（值 `"full"/"vector_global"/"vector_per_dir"/"llm_global"/"llm_per_dir"/"generate"`），`RECALL_STRATEGIES`；`RANK_RELEVANCE_EST="relevance_est"`、`RANK_LLM_RANK="llm_rank"`、`RANK_STRATEGIES`；`RETENTION_GLOBAL="global"`、`RETENTION_PER_DIR="per_dir"`、`RETENTIONS`；`VECTOR_RECALL_TYPES = (RECALL_VECTOR_GLOBAL, RECALL_VECTOR_PER_DIR)`。
  - `@dataclass(frozen=True) RecallStrategySpec(type: str, top_k: int = 50)`；`@dataclass(frozen=True) RankStrategySpec(type: str)`。
  - `ClosedRunConfig` 新字段：`config_version: int = 2`、`recall_strategies: tuple[RecallStrategySpec, ...] | None = (RecallStrategySpec(RECALL_VECTOR_GLOBAL), RecallStrategySpec(RECALL_LLM_GLOBAL))`、`ranking_strategies: tuple[RankStrategySpec, ...] | None = (RankStrategySpec(RANK_RELEVANCE_EST), RankStrategySpec(RANK_LLM_RANK))`、`retention: str = RETENTION_GLOBAL`、`rrf_k: int = 60`（数据类缺省=质量档；`from_settings` 不写这四个字段 → 生产链自动质量档）。
  - `resolve_eval_config(settings, partial)`：partial 改读 v2 键——`recall`（dict：`strategies: [{type, top_k?}]`、`multiplier?`、`per_dir_cap?`）、`ranking`（dict：`strategies: [{type}]`、`retention?`、`rrf_k?`、`max_tags?`、`selection_threshold?`、`sf_weights?`、`gate_threshold?`）、`confidence`/`scorer`/`target_scopes` 沿用。校验：strategy type 词表外 / retention 词表外 / `ranking.strategies` 空列表 → ValueError；交叉校验（ValueError → 编排层 400）：`target_scopes` 含 `scene/character` 且 recall strategies 无向量型 → "粒度含挂载级时召回策略须包含向量策略（挂载级标签由向量召回供给）"；`confidence.enabled` 为真且 ranking strategies 无 `relevance_est` → "排序策略不含相关性估计时不支持置信度计算，请关闭后重试"。
  - `meta_config(config)`：v2 输出 `{"version": 2, "target_scopes":…, "strategy":…, "recall": {"strategies": [{"type","top_k"}…], "multiplier", "per_dir_cap", "batch_size", "frame_budget", "recall_lambda", "top_k"}, "ranking": {"strategies": [{"type"}…], "retention", "rrf_k", "max_tags", "selection_threshold", "sf_weights", "gate_threshold"}, "confidence"/"scorer" 原样}`；`config.recall_strategies is None`（v1 重建）时 `version` 落 1 且 recall/ranking 组落 v1 键集（现形状不变）。
  - `config_from_meta(recorded)`：`recorded.get("version") == 2` → v2 回填（round-trip 与原 config 字段相等）；否则 v1 旧解析（现有逻辑不动）+ `recall_strategies=None, ranking_strategies=None, config_version=1`。

- [ ] **Step 1: 写失败测试**（`tests/test_closed_run_config.py` 追加）
  - `test_v2_defaults_are_quality_tier`：`ClosedRunConfig()` 缺省 `recall_strategies == (vector_global(50), llm_global(50))`、`ranking_strategies == (relevance_est, llm_rank)`、`retention == "global"`、`rrf_k == 60`、`config_version == 2`。
  - `test_resolve_v2_partial_and_validation`：partial 带 strategies 覆盖生效；strategy 词表外 / retention 词表外 / 挂载粒度无向量 / 置信度无 relevance_est 四种 ValueError（消息含上述文案关键词）。
  - `test_meta_v2_roundtrip`：`config_from_meta(meta_config(cfg)) == cfg` 对 v2 cfg 成立（dataclass 相等）。
  - `test_from_meta_v1_is_legacy`：手工 v1 形状 meta（现 `meta_config` 键集、无 `version`）→ `recall_strategies is None`、`config_version == 1`。
  - `test_from_settings_quality_tier`：`from_settings(settings)` 的四 v2 字段=缺省质量档。
- [ ] **Step 2: 跑测确认失败**：`.venv/bin/python -m pytest tests/test_closed_run_config.py -q` → 新用例 FAIL（字段不存在）。
- [ ] **Step 3: 实现**：按 Interfaces 加词表/Spec/字段/解析/校验/meta 双版本。`resolve_eval_config` 的 v1 扁平键（`recall_mode` 等）从 partial 键集移除（API 层 extra=forbid 会 422 旧客户端——预期破坏，spec §6 已裁决）；`from_settings` 保留 v1 字段读取（meta 留痕用），不读 v2 字段。
- [ ] **Step 4: 跑测通过**：同上命令 → 全 PASS（存量用例不动应仍绿）。
- [ ] **Step 5: 提交**：`git add -A && git commit -m "闭环策略化 T1：run_config v2 策略字段/解析/校验/meta 双版本"`。

### Task 2: 共享分目录配额器

**Files:**
- Modify: `src/tagplatform/services/generation/closed/recall.py`
- Test: `tests/test_generation_closed.py`（追加）

**Interfaces:**
- Produces: `per_dir_budgets(n_by_dir: dict[str, int], *, k: int, multiplier: int, batch: int, lambda_: int, per_dir_cap: int) -> dict[str, int]`——纯函数：`T=k×multiplier；N_R=ceil(T/D)；B_0=max(1,ceil(N_R/batch))；B_i=B_0+N_i//(lambda_·batch)；C_i=max(0, min(batch·B_i, per_dir_cap, N_i))`，返回 `{dir_id: C_i}`（`n_by_dir` 缺目录键 → 无键；D=0 → 空字典）。
- Consumes: 无（独立纯函数）。

- [ ] **Step 1: 写失败测试**：`test_per_dir_budgets_formula`——n_by_dir={A:100,B:10,C:5}、k=50, multiplier=5, batch=5, lambda_=6, per_dir_cap=50，按公式手算断言各 C_i；`test_per_dir_budgets_edge`——k=0 仍 B_0≥1、T_D≤0 → 0、空 n_by_dir → {}。
- [ ] **Step 2: 跑测确认失败**：`.venv/bin/python -m pytest tests/test_generation_closed.py -q -k per_dir_budgets` → FAIL。
- [ ] **Step 3: 实现**：在 recall.py 抽出公式为纯函数；`recall_candidates_per_dir` 改为调它（`positions_by_dir` 计数传入、按返回预算取 top C_i），库序遍历与 tie-break 不变。
- [ ] **Step 4: 跑测通过**：全文件 PASS（`recall_candidates_per_dir` 存量用例=行为不变回归锚）。
- [ ] **Step 5: 提交**：`git commit -m "闭环策略化 T2：分目录预算公式抽共享配额器"`。

### Task 3: 召回策略运行器与组合器

**Files:**
- Create: `src/tagplatform/services/generation/closed/recall_strategies.py`
- Test: `tests/test_closed_recall_strategies.py`（新建）

**Interfaces:**
- Consumes: `recall.recall_candidates / recall_candidates_per_dir / is_scoring_dir`、`generate_recall.generate_recall_candidates`、`direct_select.eligible_tags`、Task 1 的 `RecallStrategySpec` 与词表。
- Produces:
  - `@dataclass(frozen=True) RecallContext(library, embedder, spec, llm, dir_ids, trace)`——queries 由运行器内部从 `embed_content_texts(spec.content)` 起算。
  - `run_recall_strategies(specs: list[RecallStrategySpec], ctx, *, multiplier, per_dir_cap, generate_count, generate_min_cos, recall_top_k) -> tuple[list[RecallCandidate], str]`——按 specs 序执行各策略得各 `list[RecallCandidate]`；`generate` 腿先跑并取其 tone 并入向量腿查询；`full` = `eligible_tags(library, dir_ids)` 全部、score=1.0、库序；`llm_global/llm_per_dir` 分支 Task 4 接入（本任务先留 `raise NotImplementedError` 的分支骨架+测试跳过）。
  - `combine_recall(ranked_lists: list[list[RecallCandidate]], n_strategies: int) -> list[RecallCandidate]`——并集按 tag_id；score = Σ(该列表分或 0)/n_strategies；序 = `(-score, 首见序)`；tag 元数据取首见行（score 换新）。

- [ ] **Step 1: 写失败测试**：`test_combine_mean_missing_zero`——两列表 [A(cos0.6)], [B(rank0.8), A(rank0.4)]、n=2 → A=0.5、B=0.4、序 A 前 B 后（0.5>0.4）；`test_combine_single_source_full_score_when_n_equals_1`；`test_combine_tie_first_seen`（同分按首见序）；`test_run_full_scores_one_library_order`（Fake library 3 标签 → score 全 1.0、库序）；`test_run_recall_strategies_tone_feeds_vector`（generate FakeLLM 返回 tone → 断言 embedder 收到的 queries 含 tone）。
- [ ] **Step 2: 跑测确认失败**：`.venv/bin/python -m pytest tests/test_closed_recall_strategies.py -q` → FAIL（模块不存在）。
- [ ] **Step 3: 实现**：按 Interfaces；vector 包装时按现 producer 语义传参（global→`recall_candidates(top_k=recall_top_k)`；per_dir→`recall_candidates_per_dir(k=top_k, multiplier, batch=cfg.batch_size 同源参数, lambda_, per_dir_cap)`——batch 由调用方（Task 6 producer）传 cfg.batch_size，运行器签名加 `batch: int` 参数）。
- [ ] **Step 4: 跑测通过**。`- [ ] Step 5: 提交`：`git commit -m "闭环策略化 T3：召回策略运行器+均值组合器"`。

### Task 4: LLM 召回两腿（无 reason 契约）

**Files:**
- Create: `src/tagplatform/services/generation/closed/llm_recall.py`
- Modify: `src/tagplatform/capabilities/prompts/templates.py`、`recall_strategies.py`（接入 llm 分支）
- Test: `tests/test_closed_llm_recall.py`（新建）

**Interfaces:**
- Consumes: `eligible_tags`、`group_tags_by_dir`/`render_multi_dir_candidate_block`、`relevance_material`、`parse._strip_code_fence/_fold_name/build_name_index/LLMParseError`、`DIRECT_GOAL/DIRECT_STAND/DIRECT_*_HEADER/DIRECT_RETRY_HEAD`、Task 2 `per_dir_budgets`。
- Produces:
  - templates.py 新常量：`LLM_RECALL_FORMAT`（裸数组契约+区间话术：`"只输出一个 JSON 数组，形如 [\"529\", \"10011\", ...]。给出 {lo} 至 {k} 个元素，按相关程度从高到低排列；元素必须是上方标签库中的 tag_id 字符串（每个 tag_id 只出现一次），不要输出标签名、reason 或任何说明。只输出 JSON，不要解释文字或 Markdown 代码块。"`）；`LLM_RECALL_RETRY_TAIL.format(lo=…, k=…)`（重申区间+降序+不重复）。
  - `parse_id_array(raw, valid_ids, name_index, k, min_n) -> list[str]`——移植 /tmp/recall_rank_exp/recall_noreason.py 的宽容链（JSON 数组 / 单 list 值 dict / 键值对 dict 按命中率取序 / 名称回填去重；有效数 < min_n → LLMParseError）。
  - `llm_recall_candidates(library, spec, llm, tags, *, k) -> list[RecallCandidate]`——五节 prompt（goal=DIRECT_GOAL.format(k=k)、stand=DIRECT_STAND.format(k=k)、tags、content、format=LLM_RECALL_FORMAT.format(k=k, lo=min_n)，`min_n=max(1, ceil(0.8*k))`）；`_MAX_ATTEMPTS = 2`（首跑+1 次纠正，429 错误体 `'"code": 429' in s[:200]` → `sleep(min(330, 65*次))` 重试不消耗 attempt）；score=(k−i)/k（i 为 1 基名次）；输出 `RecallCandidate`（tag 元数据从 library 回填）。
  - `llm_recall_per_dir(library, spec, llm, *, top_k, multiplier, per_dir_cap, dir_ids) -> list[RecallCandidate]`——eligible 内容标签按 dir 分组计 N_i → `per_dir_budgets` 得各 dir k=n_i → 逐 dir 调 `llm_recall_candidates`（该 dir 的标签子集）→ score=(n_i−i)/n_i；拼接返回。
  - `recall_strategies.run_recall_strategies` 的 llm 两分支改为真实调用并注册。

- [ ] **Step 1: 写失败测试**（FakeLLM 模式照 `tests/test_closed_direct_select.py`）：`test_parse_id_array_tolerant_chain`（数组/键值对/名称回填/不足 min_n 抛错四例）；`test_llm_recall_happy_scores_desc`（FakeLLM 返回合法数组 → score=(k−i)/k 断言）；`test_llm_recall_retry_then_success`（首轮拒答 error 体、次轮合法 → 成功且 note_batch parse_retried=True）；`test_llm_recall_429_backoff`（monkeypatch sleep，断言等待 65s 且 attempt 不消耗）；`test_llm_recall_exhausted_raises`（两轮拒答 → LLMParseError）；`test_llm_recall_per_dir_scores`（两 dir 预算 n_i=3/2 → 各 dir 内 (n_i−i)/n_i）。
- [ ] **Step 2: 跑测确认失败**。`- [ ] Step 3: 实现`（模板常量注释注明实验来源 2026-12-23 无 reason 臂：拒答 13% 可恢复、输出 −81%）。
- [ ] **Step 4: 跑测通过**（含 Task 3 文件回归）。`- [ ] Step 5: 提交`。

### Task 5: 排序策略（relevance_est / llm_rank / RRF）

**Files:**
- Create: `src/tagplatform/services/generation/closed/rank_strategies.py`
- Modify: `src/tagplatform/capabilities/prompts/templates.py`（RERANK_* 常量）
- Test: `tests/test_closed_rank_strategies.py`（新建）

**Interfaces:**
- Consumes: `scorer.score_relevance/score_evidence/fuse_sevi`、`parse.parse_direct_output/build_name_index`、`extract_evidence`、`DIRECT_STAND/DIRECT_*_HEADER/DIRECT_RETRY_HEAD/DIRECT_RETRY_TAIL`。
- Produces:
  - templates.py：`RERANK_GOAL.format(k=k)`（"下方候选标签已通过相关性门控，按相关性分数降序排列。请通读影视内容，对全部候选做一次整体重排：选出与影片内容最相关的 {k} 个标签（用 tag_id 表示），按相关程度从高到低输出，并为每个标签给出 reason。"）；`RERANK_FORMAT.format(k=k, min_n=min_n)`（输出契约同 DIRECT_FORMAT 的 `{"tags":[{tag_id, reason}]}` 形状，但数量为区间："最多 {k} 个、至少 {min_n} 个"）。
  - `RERANK_MAX_K = 20`（模块常量）。
  - `rank_relevance_est(spec, llm, cfg, candidates, by_id, trace) -> tuple[list[SelectionRow], list[str]]`——内容池：`score_relevance` → 门控 `cfg.gate_threshold`（丢弃 trace "gate"）→ `score_evidence` desc/dialogue/visual（visual 判据复用 `_visual_leg_on`）→ `fuse_sevi` → `sf = a·candidate.score + b·srel + c·sevi` → content `SelectionRow` 列表 + 过门 tag_id 序（Sf 降序）。
  - `llm_rank_order(spec, llm, candidate_ids, by_id, *, k_cap=RERANK_MAX_K) -> list[str]`——`k=min(k_cap, len(candidate_ids))`、`min_n=max(5, k//2)`；prompt 五节（goal=RERANK_GOAL、stand=DIRECT_STAND、tags=过门候选块、content、format=RERANK_FORMAT）；解析复用 `parse_direct_output`；`_MAX_ATTEMPTS=2` 修复重试（DIRECT_RETRY_HEAD/TAIL）；429 同 Task 4 处理；返回有序 tag_id。
  - `rrf_combine(ranked_lists: list[list[str]], *, k: int = 60) -> dict[str, float]`——`score=Σ 1/(k+rank_i)`（1 基），归一化除以 `n_lists/(k+1)`；同分 tie-break 由调用方排序（本函数只回 dict）。

- [ ] **Step 1: 写失败测试**：`test_rank_relevance_est_gate_and_sf`（FakeLLM 判定 5→过门、2→gate；Sf=0.2·semb+0.5·0.25+…手算断言）；`test_llm_rank_order_reason_contract_and_retry`（缺 reason 报错→次轮合法）；`test_llm_rank_range_k_min_n`（k=min(20,len)、min_n=max(5,k//2) 进 prompt 文案断言）；`test_rrf_combine_math`（两列表 [A,B,C]/[B,A]、k=60 → 归一分手算断言：A=2/61/…、B=(1/62+1/61)/…、C=1/63/…，归一除数 2/61）。
- [ ] **Step 2: 跑测确认失败**。`- [ ] Step 3: 实现`。`- [ ] Step 4: 跑测通过`。`- [ ] Step 5: 提交`。

### Task 6: 保留策略 top_select + producer v2 编排

**Files:**
- Modify: `src/tagplatform/services/generation/closed/selection.py`、`producer.py`
- Test: `tests/test_generation_closed.py`（追加；本文件=选择/召回/producer 存量回归锚）

**Interfaces:**
- Consumes: Task 3 `run_recall_strategies`、Task 5 三个函数、Task 1 配置字段、既有 `global_select/select_mount_rows/SelectionRow`。
- Produces:
  - `selection.top_select(rows, *, max_tags, trace) -> list[SelectionRow]`——按 sf 降序取前 max_tags；trace 口径同 `global_select`（选中 kept、其余 m_cap，实例键同款）。
  - producer 提取（纯搬出，v1 回归锚=存量用例）：`_score_mount_pools(spec, llm, trace, cfg, scene_pool, character_pool, by_id, scenes_by_id, evi_weights) -> tuple[list[SelectionRow], dict[verdict_by_key 增量], dict[sevi 增量], dict[leg_scores 增量], int(丢弃门控数)]`（现 `_produce_v5` 场景/角色段原样搬出）；`_rows_to_produced(selected, by_id, verdict_by_key, sevi_by_key, leg_scores_by_key) -> list[ProducedTag]`（现 7. 映射段搬出）。
  - `produce` 分派：direct → 原样；`cfg.recall_strategies is None` → 现 v1 段（1~3.1 + `_produce_v5`）原样；否则 v2 路径 `_produce_v2(spec, llm, trace, cfg, candidates, by_id)`。
  - `_produce_v2`：内容池=`scope==content` 候选；ranking 链——relevance_est 在列 → `rank_relevance_est` 得 rows+过门序；llm_rank 在列 → 输入=（relevance_est 在列 ? 过门 id 序 : 全部内容候选 id），`llm_rank_order` 得序；两策略都在 → `rrf_combine([sf序[:50], rerank序[:20]], k=cfg.rrf_k)`，rows 的 sf 改写为归一 RRF 分（rows 覆盖 RRF dict 全键）；仅 llm_rank → 按 rank 分新建 rows（`sf=(k−i)/k`、`applicability=0`、`evidence=extract_evidence(reason)`、`evidence_scores={}`、`applicability_reason/generation_reason=重排 reason`）；仅 relevance_est → rows 原样。挂载池走 `_score_mount_pools`。保留策略：`cfg.retention == RETENTION_GLOBAL` → `top_select(content_rows, max_tags)`；否则 `global_select(content_rows, max_tags, threshold=cfg.selection_threshold)`。合并/日志/映射复用提取的共用段。
  - 挂载供给防御：`effective_scopes(spec, cfg)` 含 scene/character 且 recall strategies 无向量型 → `ValueError("挂载级标签由向量召回供给…")`（API 校验前置，此处纵深防御）。
  - v2 池过滤：asset 来源目录过滤（同 global 分支）+ scope 过滤，二者都对合并池施加。

- [ ] **Step 1: 写失败测试**：
  - `test_top_select_pure_top_m`（6 行 M=4 → 前 4、trace kept/m_cap 计数）；`test_top_select_pool_smaller_than_m`（2 行 M=4 → 全 2）。
  - `test_v2_quality_tier_end_to_end`（FakeLLM+FakeEmbedder 小库：质量档配置 → 断言 recall 组合含两源、rerank 收到过门候选、最终 relevance_score 为 RRF 归一分、输出 ≤M）。
  - `test_v2_llm_rank_standalone_uses_full_pool`（仅 llm_rank：rerank 输入数=内容池大小——Review Focus 3）。
  - `test_v2_retention_per_dir_uses_global_select`（monkeypatch 断言调用）。
  - `test_v2_mount_supply_defense`（挂载粒度+纯 LLM 召回 → ValueError）。
  - `test_v1_path_unchanged`（v1 cfg（recall_strategies=None）走旧段——存量用例即锚，另加一条显式构造断言不进 v2 分支）。
- [ ] **Step 2: 跑测确认失败**。`- [ ] Step 3: 实现`（两段提取须存量用例全绿后才动 v2 新逻辑）。`- [ ] Step 4: 跑测通过`：`tests/test_generation_closed.py` 全绿 + 新用例绿。`- [ ] Step 5: 提交`。

### Task 7: API v2 schema、起跑校验、preset10、library-files 端点

**Files:**
- Modify: `src/tagplatform/api/routers/eval.py`、`src/tagplatform/services/eval/service.py`、`src/tagplatform/services/eval/dataset.py`、`src/tagplatform/services/eval/orchestration/eval.py`（partial 组装）
- Test: `tests/test_closed_eval.py`（追加）

**Interfaces:**
- Consumes: Task 1 `resolve_eval_config` v2 契约、词表常量。
- Produces:
  - eval.py 请求模型（组内 `extra="forbid"`）：`RecallStrategyIn(type: Literal[六词表], top_k: int|None = Field(None, ge=1, le=200))`；`ClosedRecallConfigRequest(strategies: list[RecallStrategyIn]|None = Field(None, min_length=1, max_length=6), multiplier: int|None = Field(None, ge=1), per_dir_cap: int|None = Field(None, ge=1), batch_size/frame_budget 沿用现状键)`；`RankStrategyIn(type: Literal["relevance_est","llm_rank"])`；`ClosedRankingConfigRequest(strategies: list[RankStrategyIn]|None = Field(None, min_length=1, max_length=2), retention: Literal["global","per_dir"]|None = None, rrf_k: int|None = Field(None, ge=1), max_tags/selection_threshold/sf_weights/gate_threshold 沿用)`。`MovieSelection.mode` 加 `"preset10"`。旧 v1 组内键消失 → 422（预期破坏）。
  - orchestration `create_eval_run`：partial 组装改 v2 键（`request.recall.model_dump(exclude_none=True)` 等；0/false 显式值保留——用 `exclude_unset` 而非 `exclude_none` 剔除，与现纪律一致则以现实现为准）。
  - service.start 校验（现 direct 校验块 641 旁追加）：Task 1 的两条交叉校验已在 resolve 层 → 此处只补 direct 分支的 `logger.warning("整库直选已进入弃用期：等价表达为 召回[full]+排序[llm_rank]+全局保留，下个大版本移除")`。
  - `dataset.select_movies`：`mode == "preset10"` → `sorted(random.Random(seed).sample(pool, min(PRESET10_SIZE, len(pool))))`，模块常量 `PRESET10_SIZE = 10`；未知模式报错文案补 preset10。
  - 新端点：`GET /eval/closed/library-files?dataset_root=…` → `LibraryFilesOut {root: str, files: list[str]}`——root 解析（参数 ?? 进程 override ?? settings），列 root 下 `*.xlsx` 基名排序（不递归）；root 不存在/非目录 → 400。
  - `GET /eval/closed/runs/{run_id}/config` 响应加顶层 `llm_model: str | None`（meta 读取处顺带透出，无则 None）。
  - `get_closed_config_defaults`（orchestration）扩 v2 键：`recall_strategies`（质量档二策略）、`ranking_strategies`、`retention`、`rrf_k`。

- [ ] **Step 1: 写失败测试**：`test_start_v2_request_ok`（质量档载荷 → run 注册成功、meta.config 含 version=2 与 strategies）；`test_start_rejects_mount_without_vector`（挂载粒度+纯 llm_global → 400）；`test_start_rejects_confidence_without_relevance_est`（400）；`test_start_direct_still_works_with_deprecation_log`（caplog WARNING + 起跑成功）；`test_select_movies_preset10`（>10 抽 10、<10 全取、固定 seed）；`test_library_files_endpoint`（tmp 树两 xlsx + 一子目录 xlsx → 只列两层、排序；root 不存在 → 400）；`test_run_config_response_has_llm_model`。
- [ ] **Step 2: 跑测确认失败**。`- [ ] Step 3: 实现`。`- [ ] Step 4: 跑测通过`。`- [ ] Step 5: 提交`。

### Task 8: 前端类型 + 创建表单四分组

**Files:**
- Modify: `frontend/src/api/eval.ts`、`frontend/src/pages/closed-eval/ClosedEval.tsx`
- Test: `frontend/src/pages/closed-eval/ClosedEval.test.tsx`（追加）

**Interfaces:**
- Consumes: Task 7 端点/模型。
- Produces:
  - eval.ts：`ClosedRecallStrategy {type: 'full'|'vector_global'|'vector_per_dir'|'llm_global'|'llm_per_dir'|'generate'; top_k?: number}`；`ClosedRecallConfig {strategies?: ClosedRecallStrategy[]; multiplier?: number; per_dir_cap?: number; batch_size?: number; frame_budget?: number}`；`ClosedRankingStrategy {type: 'relevance_est'|'llm_rank'}`；`ClosedRankingConfig {strategies?: ClosedRankingStrategy[]; retention?: 'global'|'per_dir'; rrf_k?: number; max_tags?; selection_threshold?; sf_weights?; gate_threshold?}`；`MovieSelection.mode` 加 `'preset10'`；`listLibraryFiles(root?: string)` + `LibraryFiles {root: string; files: string[]}`；`RunConfigGroups` 顶层加 `version?: number`、recall/ranking 组类型同步 v2。
  - ClosedEval.tsx 表单重排（Modal 内四个分组小标题，布局按 spec §9.1 线框）：基础配置（数据集+标签库一行、影片集(默认 `all`，选项 全部/试点10/自定义)+并发度+最大标签数一行、打标粒度+输入数据一行——输入数据默认档保持 `plot_dialogue`）、召回配置（策略 Checkbox.Group 六项，默认勾选 vector_global+llm_global；Top-K 数字输入；勾任一分目录策略显示倍率/单目录上限；勾 generate 显示生成数/最小余弦；targetScopes 含 scene/character 时 vector_global 强制勾选且 disabled）、排序配置（策略 Checkbox.Group 两项，默认 relevance_est+llm_rank；保留策略 Radio 全局/分目录 默认 global；relevance_est 参数子块=现评分与排序面板字段）、置信度配置（现状不动；排序策略不含 relevance_est 时 Switch disabled 且置 false）。
  - 打标策略 radio 删除（pipeline 恒定，载荷不再发 strategy；直选 run 的历史行「直选」Tag 展示保留）。
  - 标签库控件：AutoComplete（options=`listLibraryFiles(effectiveRoot).files`，自由输入兜底=手填路径）。
  - `handleStart` 载荷映射 v2 组（pruneEmpty 纪律保留，0/false 显式值不断——Review Focus 1）。

- [ ] **Step 1: 写失败测试**：`test_form_defaults_quality_tier`（影片集默认 全部、召回默认两勾、保留默认 全局）；`test_mount_scope_locks_vector_checkbox`（勾场景粒度 → vector_global disabled 且 checked）；`test_confidence_disabled_without_relevance_est`（取消 relevance_est → confEnabled disabled）；`test_submit_payload_v2`（提交后 `startRun` 收到 strategies/retention 及 `frame_budget===0` 保留）；`test_pilot10_option`（试点10 选项 → movies.mode==='preset10'）；`test_library_autocomplete_lists_files`（mock listLibraryFiles）。vitest 命令：`cd frontend && npm test -- ClosedEval`。
- [ ] **Step 2: 跑测确认失败**。`- [ ] Step 3: 实现`。`- [ ] Step 4: 跑测通过` + `npm run build`（tsc -b 零错误）。`- [ ] Step 5: 提交`。

### Task 9: 前端记录列表精简 + 起跑配置四组

**Files:**
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx`（列表列）、`frontend/src/components/RunConfigSummary.tsx`、`frontend/src/api/eval.ts`（RunConfigGroups/RunConfig 响应加 `llm_model?: string | null`）
- Test: `frontend/src/components/RunConfigSummary.test.tsx`、`frontend/src/pages/closed-eval/ClosedEval.test.tsx`（追加）

**Interfaces:**
- Consumes: Task 7 的 run-config 响应 `llm_model`。
- Produces:
  - 记录列表列 = 开始时间、结束时间、数据集、输入数据、完成数量、P@10(θ0.2)、R@10(θ0.8)、P@10(N=3)、操作（删除/重试失败用例保留在操作列）；移除 状态、失败、R@10(N=3) 列。
  - RunConfigSummary：`config.version === 2` 时渲染四组——基础配置（模型名称=响应 llm_model（null → 暂无）、输入档位、打标策略、打标粒度、M 上限）、召回配置（strategies → 中文 join，如 "向量全局(top50)、LLM全局(top50)"；倍率/单目录上限/批大小/帧预算/λ/top_k 行）、排序配置（strategies join + 保留策略 + RRF k + Sf 权重/门控/选择门槛 + 相关性批大小/证据权重）、置信度配置（现状键）；`version` 缺省（v1 旧 run）→ 现有四组布局逐字节不变。直选 run 分支保留现状。
  - 词表中文映射：`RECALL_TYPE_LABELS = {full:'全量', vector_global:'向量全局', vector_per_dir:'向量分目录', llm_global:'LLM全局', llm_per_dir:'LLM分目录', generate:'生成式'}`、`RANK_TYPE_LABELS = {relevance_est:'相关性估计', llm_rank:'LLM排序'}`、`RETENTION_LABELS = {global:'全局保留', per_dir:'分目录保留'}`（放 `frontend/src/shared/labels.ts`，与既有 label 同源）。

- [ ] **Step 1: 写失败测试**：RunConfigSummary——`test_v2_config_four_groups_with_model`（v2 config+llm_model → 基础配置组含模型名称行、召回组 strategies 中文 join）；`test_v1_config_legacy_layout`（无 version 键 → 断言旧组标题仍在）；ClosedEval——`test_record_list_columns_trimmed`（断言表头含 P@10(θ0.2) 等七列+操作，不含 状态/失败/R@10(N=3)）。
- [ ] **Step 2: 跑测确认失败**：`cd frontend && npm test -- RunConfigSummary` 等。`- [ ] Step 3: 实现`。`- [ ] Step 4: 跑测通过` + `npm run build`。`- [ ] Step 5: 提交`。

### Task 10: 全量回归与冒烟

**Files:** 无新改动（回归任务；发现问题回对应任务修）。

- [ ] **Step 1: 后端全量**：`.venv/bin/python -m pytest -q` → 全绿（套件基线 ~29s 不显著回退）。
- [ ] **Step 2: 前端全量**：`cd frontend && npm test` 全绿 + `npm run build` 成功。
- [ ] **Step 3: 冒烟**（用户在场时）：按 restart-service 技能重建 dist 起服务（固定 8200，三探活），页面走查：新建评测默认质量档预填 → 起跑 → 列表列与起跑配置四组展示。
- [ ] **Step 4: 提交遗漏（如有）并汇报**。

---

## Self-Review 记录

- Spec 覆盖：§5.1-5.7 → T3/T4/T5/T6；§6 → T1/T7；§7 默认质量档 → T1（数据类缺省）+T8（表单预填）；§8 直选弃用 → T7（日志；UI 退役在 T8）；§9.1 → T8；§9.2 → T9；§11 builder 判断 → T4/T6/T7 已内联定案（429 退避常量、端点路由归属 eval.py、xlsx 仅列两层）。§12 四条定案 → T6（挂载防御/纯 top-M）、T1+T7（置信度校验）、T8（输入档默认）。
- 步骤扫描：每步单一动作；未发现 TBD 行。
- 类型一致性：`run_recall_strategies` 的 batch 参数（T3 签名）与 T6 调用一致；`rrf_combine` 返回归一 dict 与 T6 rows 改写一致；`parse_direct_output` 复用签名与 direct_select 现状一致。
- Review Focus 五项均有归属测试（T8-1、T1-2、T6-3、T6-4、T5/T6-5）。
- 比例：计划聚焦决策与接口，无成段实现转写。
