# 复判模式（评审归一 v2）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 开放评测评审改为「同一输入两模型复判」——B（复判）拿与生产 judge（A）逐字节相同的请求重判 A 放行条目，输出协议扁平化为逐维 {score, reason}，证据核验层整体退役，报告头条改一致率。

**Architecture:** 在 v14 共享引擎（`mtg/verdicts.py`）上收敛：条目表 builder、输出协议、批策略、后处理两侧唯一（B 只换 client）；`finalize_verdict` 瘦身为 value 聚合+派生 reason（quote/场景核验/verify_fail 退役）；audit 新增 judge 载荷供 B 与 rereview 重建同输入；报告 schema 5 出两格一致率+产品子集。

**Tech Stack:** Python 3.11 / pytest；React + Vitest。

**Spec:** `docs/superpowers/specs/2026-11-29-review-replication-mode-design.md`（已批准；基 v14 spec `2026-11-28-open-eval-review-unification-design.md`）

## Global Constraints

- 版本号逐字：`REVIEW_PROMPT_VERSION = "open-review-v15"`；`MTG_VERSION = "mtg-v16-replication"`；`OPEN_REPORT_SCHEMA_VERSION = 5`；`meta.review.pass_mode = "agreement"`。
- 条目表字段（9 个，逐字）：`id/name/desc/level/target_type/dir_path/dir_description/scene_ids`——**无 reason**。
- 输出协议示例（spec §2 逐字）：`{"verdicts":[{"id":"c000001","relevance":{"score":4,"reason":"简短理由"},"semantics":{"score":3,"reason":"简短理由"},"value":{"presentation":3,"search":4,"recommendation":2,"reason":"三方向一条总结理由"}}]}`。
- null 纪律：relevance/semantics 显式 null = 无法判断；value 三方向 0-4 整数不收 null；value 级 reason 缺省 ""。
- mock 分流标志串不得改：`## 审核任务`、`## 标签质量评估`、`## 开放评测补充规则`、`## 待评估标签`（若评审侧消息改用统一 builder，需保留一个 mock 可识别的稳定标志节——统一 header 起始串即天然标志，测试钉住）。
- 旧协议（v14/v13）输出形状解析**容忍且忽略**（quote/scenes/confidence/pass 等多余键不报错）——过渡期 mock 与历史 replay 不炸。
- `_DROP_QUOTE_FAIL` 常量保留在 pipeline.py（历史审计读侧，沿 `_DROP_DIR_MISMATCH` 先例），但不再产生。
- `same_model` 比较基准 = 复判模型 vs **judge 模型**（`settings.mtg_judge_model` 生效值）。
- 分层红线：capabilities 不 import services；services/eval 不 import fastapi。
- rereview：从子 run 复制的 audit/ 里 `judge_payload` 重建 B 条目表；无 `judge_payload` 的旧 run **显式报错**（不静默换口径）。

## Review Focus

1. **旧 v14 输出形状**（value 三方向 {score,reason} 嵌套 + 顶层 quote/scenes/confidence）→ 新解析器容忍、多余键忽略、value 三方向照常归一 → T1 解析器测试。
2. **新协议主形状**：value 三方向裸整数 + value 级 `reason` 键与方向键并存 → 正确提取总结 reason、不误当方向 → T1 解析器测试。
3. **audit 无 judge_payload 的旧 run**：复判输入重建与 rereview 均显式报错（语义如「该 run 早于复判协议，无 judge 载荷，需重新起跑」），不静默落回终态名/释义 → T7 服务层测试。
4. **belt 两闸在 verdict.scenes 消失后**：`_evidence_for` 回落 candidate.scenes 仍生效——空证据/全片单场照常淘汰 → T5 过滤段测试。
5. **legacy 报告升级到 schema 5**：缺 judge_reference 行进可见第四计数 `no_judge_reference`（不折进 b_null、不静默出分母）→ T8 报告测试。

---

### Task 1: 协议常量 v2 + parse_verdicts 扩展

**Files:**
- Modify: `src/tagplatform/capabilities/prompts/_evaluation.py`（VERDICT_OUTPUT_SPEC/VERDICT_RETRY_HINT）
- Modify: `src/tagplatform/services/generation/open/mtg/verdicts.py`（parse_verdicts value 块）
- Test: `tests/test_mtg_verdicts.py`

**Interfaces:**
- Produces: `VERDICT_OUTPUT_SPEC`（v2 文案：逐维 {score,reason}、value 三方向裸分+一条总结 reason、无 quote/scenes/confidence；含上面的逐字示例）；`VERDICT_RETRY_HINT`（v2）。
- parse_verdicts 条目键族 v2：`value` = `{"presentation": 3|"…"{score,reason}, "search":…, "recommendation":…, "reason": str}`（value 级 reason 与方向键并存；方向裸值与 {score,reason} 双形状容忍）；顶层 `quote/scenes/confidence/pass` 出现时**忽略不报错**。

- [ ] **Step 1: 写失败测试**（value 级 reason 提取；旧 v14 嵌套形状容忍；多余键忽略；value 级 reason 缺省 ""；方向裸整数解析）
- [ ] **Step 2: 跑 RED**：`PYTHONPATH=src <主检出>/.venv/Scripts/python.exe -m pytest tests/test_mtg_verdicts.py -v`（worktree venv 坑：必须 PYTHONPATH=src）
- [ ] **Step 3: 实现**：改 `_evaluation.py` 两常量（文案+逐字示例）；parse_verdicts 的 value 块清洗取 value 级 `reason` 键（容忍中文键名"理由"），多余顶层键直通忽略
- [ ] **Step 4: 跑 GREEN**（含既有用例）
- [ ] **Step 5: Commit**：`feat: 输出协议 v2 常量+解析扩展——逐维 reason/value 总结/容忍旧形状（复判 Task 1）`

### Task 2: finalize_verdict 瘦身（证据核验退役）

**Files:**
- Modify: `src/tagplatform/services/generation/open/mtg/verdicts.py`
- Test: `tests/test_mtg_verdicts.py`

**Interfaces:**
- 新签名：`finalize_verdict(item, target, *, value_weights=None) -> dict`（haystack/scene_texts/semantics_null_without_desc 参数删除）。
- 返回键族 v2：`relevance/semantics: {"score","reason"}`、`value: {"score","reason","tag_kind","weights","dimensions"}`、`reason`（派生顶层）——**quote/scenes/confidence/verify_fail 键退役**。
- 派生 reason：各维 reason + value 总结拼接（现款式保留）。

- [ ] **Step 1: 写失败测试**（新返回键族恰为 5 键；无核验路径；value 聚合照旧对拍；派生 reason 含 value 总结）
- [ ] **Step 2: 跑 RED**
- [ ] **Step 3: 实现**：删 quote 核验/场景计数/压分/verify_fail/缺释义规则与 `_normalize_quote/_quote_ok/_SCENE_MIN_COUNTS` 等核验辅助；`run_verdicts` 同步删 haystack/scene_texts/semantics_null_without_desc 参数（引擎测试同步改）
- [ ] **Step 4: 跑 GREEN**
- [ ] **Step 5: Commit**：`feat: finalize_verdict 瘦身——证据核验/verify_fail/缺释义退役，返回键族 v2（复判 Task 2）`

### Task 3: 统一条目表 builder + 模板重组

**Files:**
- Modify: `src/tagplatform/services/generation/open/mtg/prompts.py`（新 `render_verdict_request`；candidate_line/judge_dir_block/_judge_output_example 退役）
- Modify: `src/tagplatform/capabilities/prompts/mtg.py`（JUDGE_TEMPLATE 重组）、`capabilities/prompts/open_review.py`（REVIEW_PROMPT v15 同源组装）
- Test: `tests/test_mtg_judge.py` / `tests/test_prompts.py`（registry 完备性）

**Interfaces:**
- Produces: `render_verdict_request(content_text: str, entries: list[dict], *, header: str) -> list[dict]`——单条 user 消息 `[header + "\n\n## 影片内容\n" + content_text + "\n\n## 待评估条目\n" + json.dumps(entries, ensure_ascii=False) + criteria + VERDICT_OUTPUT_SPEC]`；entries 即 9 字段条目表。
- judge 侧 entries 构造：`judge_entry_rows(candidates, dirs) -> list[dict]`（prompts.py；从候选 payload 投影 9 字段，level 取 scope 映射 excerpt→scene，多目录候选取首挂载目录 path/description）。
- REVIEW_PROMPT 与 JUDGE_TEMPLATE 收敛：共享 header/条目表节/criteria/输出规范；REVIEW_PROMPT_VERSION → open-review-v15；`## 开放评测补充规则` 节退役（统一 header 起始串 `## 标签质量评估` 保留为 mock 标志）。

- [ ] **Step 1: 写失败测试**（render_verdict_request 产出含 9 字段 JSON 与两常量全文；REVIEW_PROMPT_VERSION=="open-review-v15"；两模板嵌入同一输出规范对象；registry 完备性仍绿；mock 标志串存活断言）
- [ ] **Step 2: 跑 RED**
- [ ] **Step 3: 实现**（旧 candidate_line/judge_dir_block/_judge_output_example/render_judge_messages 退役路径——保留 wrapper 供 judge.py 过渡或直接切换，以最小改动为准）
- [ ] **Step 4: 跑 GREEN**（中间态：旧 mock 输出仍可被解析器容忍 → 全量不红）
- [ ] **Step 5: Commit**：`feat: 统一条目表 builder render_verdict_request——两模板收敛 v15（复判 Task 3）`

### Task 4: judge.py 接新 builder + audit judge 载荷

**Files:**
- Modify: `src/tagplatform/services/generation/open/mtg/judge.py`、`pipeline.py`（audit 落 judge_payload）
- Modify: `src/tagplatform/capabilities/llm/mock.py`（_judge_output 新协议）
- Test: `tests/test_mtg_judge.py`、`tests/test_generation_open.py`

**Interfaces:**
- `judge_candidates` 签名不变；内部 `build_messages` 改 `render_verdict_request(render_content(...), judge_entry_rows(batch...), header=...)`；attempt>0 附 VERDICT_RETRY_HINT。
- pipeline audit 新键：`"judge_payload": judge_entry_rows(全部送审候选)`（9 字段条目表原样落盘，Task 7/8 消费）。
- mock `_judge_output`：`{"verdicts":[{id, relevance:{score,reason}, semantics:{score,reason}, value:{三方向裸分+reason}}]}`（id 取候选 ID 或 tag 名；无 quote/scenes/confidence）。

- [ ] **Step 1: 写失败测试**（judge 流程用新 builder——消息含条目表 JSON 无候选行；audit 含 judge_payload 与送审数一致；mock 路径全绿）
- [ ] **Step 2: 跑 RED**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑 GREEN** + 全量
- [ ] **Step 5: Commit**：`feat: judge 接统一 builder+audit 落 judge_payload，mock 新协议（复判 Task 4）`

### Task 5: pipeline 过滤段核验退役（mtg-v16）

**Files:**
- Modify: `src/tagplatform/services/generation/open/mtg/pipeline.py`
- Test: `tests/test_generation_open.py`

**Interfaces:**
- `_filter_candidates`：删 verify_fail 分支与专属原因映射——楼层检查仅 `verdict_pass`（None/False 淘汰，None 标注「无法判断」）；belt 两闸保留（`_evidence_for` 回落 candidate.scenes 成唯一证据源——`verdict.get("scenes")` 键已不存在，天然回落）。
- `_DROP_QUOTE_FAIL` 常量保留不产生；`is_filter_stage_drop` 不变（历史读侧）。
- `MTG_VERSION = "mtg-v16-replication"`（版本注释追加一行）。

- [ ] **Step 1: 写失败测试**（无核验路径：高分低证据不再压分——纯三下限淘汰；belt 闸用 candidate.scenes 照常淘汰空证据/全片单场；_DROP_QUOTE_FAIL 不再出现于新 dropped）
- [ ] **Step 2: 跑 RED**
- [ ] **Step 3: 实现**（删 `_require_quotes` 残余引用/scene_texts 构造/excerpts 投影）
- [ ] **Step 4: 跑 GREEN**
- [ ] **Step 5: Commit**：`feat: 过滤段核验退役——纯三下限+belt 闸回落，mtg-v16-replication（复判 Task 5）`

### Task 6: open_review.py 复判重写

**Files:**
- Modify: `src/tagplatform/services/eval/open_review.py`
- Modify: `src/tagplatform/capabilities/llm/mock.py`（_quality_output 新协议）
- Test: `tests/test_eval_open_review.py`

**Interfaces:**
- `review_movie_tags` 签名改：`(client, entries: list[dict], *, run_id, value_weights=None, trace=None, request_slot=None) -> tuple[dict[str, dict], dict[str, str]]`——**输入即 audit 的 judge_payload 子集**（A 放行条目，9 字段），内部 `render_verdict_request` + `run_verdicts(policy=VerdictPolicy(max_batch_size=20), match_by_name=True)`；返回 (candidate_id→终判 dict, candidate_id→错误串)。
- `review_calibre`：`same_model = review_model == judge 生效模型`（`settings.mtg_judge_model`）；`pass_mode = "agreement"`；`REVIEW_PROMPT_VERSION = "open-review-v15"` re-export 保持。
- `make_review_client` 不变；`ReviewRequestError` 语义保持（零判决抛）。
- mock `_quality_output`：`{"verdicts":[{id, relevance:{score,reason}, semantics:{score,reason}, value:{裸分+reason}}]}`——继续靠 `\n\n## 待评估条目\n` 分隔解析（新 builder 的节名）。

- [ ] **Step 1: 写失败测试**（B 请求与 judge 同构——含条目表 JSON/criteria/输出规范、无 system 消息；行回填 5 键 + derived pass；失败行契约；calibre same_model 基准=judge 模型、pass_mode=agreement；mock 路径消化）
- [ ] **Step 2: 跑 RED**
- [ ] **Step 3: 实现**（整片批策略/旧 labels 构造/上下文逻辑删净）
- [ ] **Step 4: 跑 GREEN**
- [ ] **Step 5: Commit**：`feat: 评审改复判——B 与 A 同构调用/judge 模型同模基准/agreement 模式（复判 Task 6）`

### Task 7: open_service 行契约 + rereview audit 重建

**Files:**
- Modify: `src/tagplatform/services/eval/open_service.py`
- Test: `tests/test_open_eval.py`、`tests/test_api_eval.py`

**Interfaces:**
- `_review_produced` 重构：B 输入 = run 的 audit/<tt>.json `judge_payload` 中 **accepted 行的 candidate_id 子集**（终判按 candidate_id 挂回行——行构造增 candidate_id 键）；audit 缺 `judge_payload` → 该片记 review_error「该 run 早于复判协议，无 judge 载荷」**不静默落回终态标签**。
- review 行字段元组：`("pass", "relevance", "semantics", "value", "reason", "evaluated")`（quote/confidence/evidence_scene_ids 退役）。
- rereview：从复制进子 run 的 audit/ 重建（同 `_review_produced` 路径）；无 judge_payload 的旧 run → 409/400 显式报错（沿用「缺材料需重跑」先例语义）。
- `meta.review` 由 review_calibre 透传（pass_mode=agreement 自动生效）。

- [ ] **Step 1: 写失败测试**（行含 candidate_id+5 键；audit 无载荷片 review_error 语义；rereview 新 run 走 audit 重建/旧 run 报错；meta pass_mode=agreement）
- [ ] **Step 2: 跑 RED**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑 GREEN** + 全量
- [ ] **Step 5: Commit**：`feat: service 行契约+复判输入从 judge_payload 重建，rereview audit 路线（复判 Task 7）`

### Task 8: open_report schema 5 + 一致率

**Files:**
- Modify: `src/tagplatform/services/eval/open_report.py`
- Test: `tests/test_eval_open_report.py`

**Interfaces:**
- `OPEN_REPORT_SCHEMA_VERSION = 5`。
- `summary.consistency` v2 键逐字：`{"denominator", "both_pass", "a_pass_b_fail", "disagreement_rate", "b_null", "no_judge_reference", "axis_delta": {axis: {"mean_abs","exact_rate","n"}}}`——denominator = B 判到的 A 放行条目（A 判决按构造在；legacy 缺 judge_reference 行进 `no_judge_reference` 可见第四计数）；disagreement_rate = a_pass_b_fail/denominator（0 分母→None）；value 维 axis 对拍 judge_reference.value vs review value.score。
- 行级 `agreement` 键：`"both_pass" | "a_pass_b_fail" | "b_null" | null`（B 漏判/评审失败→null）。
- `_group_stats` 派生 pass 不变（verdict_pass on B 分数）；summary 增 `b_pass_rate_on_a_passed`（= 旧通过率语义，新词/命中分开键沿 new_pass/hit_pass 更名或保留键名——保留现键名，语义注释更新）。
- banner：同模文案改「复判与 judge 复用同一模型…复读对照」；legacy banner 保留；CSV/MD 同步（disagreement_rate/both_pass/a_pass_b_fail 行）；惰性升级沿复算路径。
- 旧 v4 行的 quote/confidence/evidence_scene_ids 键读侧容忍（键存在性）。

- [ ] **Step 1: 写失败测试**（一致性 v2 键族数字手推：两格+b_null+no_ref 四计数互斥完备；b_pass_rate 产品子集；legacy 升级 no_judge_reference 计数；schema 5）
- [ ] **Step 2: 跑 RED**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑 GREEN** + 全量
- [ ] **Step 5: Commit**：`feat: 报告 schema 5——两格一致率+第四计数+产品子集，复判口径（复判 Task 8）`

### Task 9: 前端适配

**Files:**
- Modify: `frontend/src/components/OpenEvalReport.tsx`、`frontend/src/components/OpenEvalMovieAudit.tsx`、`frontend/src/api/evalOpen.ts`
- Test: `frontend/src/components/OpenEvalReport.test.tsx`、`frontend/src/components/OpenEvalMovieAudit.test.tsx`

**Interfaces:**
- consistency 段渲染 v2 键族（both_pass/a_pass_b_fail/b_null/no_judge_reference 四计数 + 分歧率 + axis_delta）；quote/证据场景/confidence 列退役（旧 run 数据键存在性容忍）；labelDetail 理由源改三维 reason；同模 banner 新文案。
- OpenEvalMovieAudit：judge verdict 行展示对 quote/scenes/verify_fail/confidence 键**缺失容忍**（新 audit 不再落这些键；旧 run 夹具照常渲染）；trace 键族不变。
- evalOpen.ts：TagReview 键族收缩 + consistency v2 类型 + pass_mode 'agreement' + JudgeVerdictRow 新键可选化。

- [ ] **Step 1: 写失败测试**（v2 夹具渲染断言 + 旧 v4 夹具不崩 + 新 audit verdict 行缺键不崩）
- [ ] **Step 2: 跑 RED**：`cd frontend && npx vitest run src/components/OpenEvalReport.test.tsx`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑 GREEN**：`cd frontend && npx vitest run`
- [ ] **Step 5: Commit**：`feat: 前端复判口径——一致率四计数/理由列/退役列容错（复判 Task 9）`

### Task 10: 文档与全量回归

**Files:**
- Modify: `docs/eval.md`（§5 重写为复判口径 + 口径变更声明 v2 四条逐字）、`docs/open-tag-quality-evaluation.md`、README sweep
- Test: 全量

- [ ] **Step 1: 更新文档**（口径变更声明 v2：①评审=复判（同输入换模型），通过率语义=B 眼中产品过线率、头条改一致率 ②证据核验退役撤销原#3 ③judge 协议 v16 变化（失 reason 线索/目录内嵌/扁平输出）——新旧不可横比 ④独立盲评语义退役+同模复读警示）
- [ ] **Step 2: 全量回归**：后端 `PYTHONPATH=src …pytest -q` 全绿；前端 `npx vitest run` 全绿；如实记录数字
- [ ] **Step 3: Commit**：`docs: eval.md §5 复判口径+口径变更 v2（复判 Task 10）`
