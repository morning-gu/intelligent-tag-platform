# closed 输出契约 v4 切换 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 closed 生成输出 JSON 契约从 v3（嵌套 evidence 三模态节）切到 v4（strengths 拍平 + evidences 场景 map + applicability reason 必填），prompt_version 升 4。

**Architecture:** 契约是跨模块硬接口——parse（校验）、producer（门控/Sevi/挂载/映射）、confidence（Ccons 重读取分）、mock（确定性输出）同读一处形状，因此**代码切换是单个原子任务**（Task 1，一绿一提交）；模板文案（Task 2）与 reason 贯通到 Cver（Task 3）可独立提交；Task 4 收尾验收。

**Tech Stack:** Python 3.11、pytest、stdlib json（object_pairs_hook）。

**Spec:** `docs/superpowers/specs/2026-12-13-closed-v4-contract-design.md`（契约形状、校验规则、消费方映射、决策记录 D1–D8——本计划所有形状与规则以 spec §2/§3/§5 为准）

## Global Constraints

- 分层红线：`parse.py` / `confidence.py` 不得 import fastapi（设计文档 §9.4）
- mock 哈希键**沿用旧键名**（`applicability|{run_id}|{tag_id}`、`evidence_strength|{modality}|{run_id}|{tag_id}`）——分数连续、同 run_id 重调确定性（Ccons=1.0 语义）不漂移
- `producer.py:251` `prompt_version = "4"`（字符串）
- 模板字面量里的 JSON 花括号一律 `{{ }}` 双写（render_prompt 是 format 语义）
- 每任务收尾：全量 `pytest tests/` 绿 + 一次提交；提交信息风格 `feat(closed): …` 中文
- 测试命令统一：`PYTHONPATH=src .venv/bin/python -m pytest tests/<file>::<test> -q`（先红后绿）

## Review Focus

1. **v3 旧形态喂 v4 解析器必须响亮拒绝**（防静默兼容退路悄悄吞错）→ Task 1 Step 1 测试 `test_parse_closed_rejects_v3_shape`
2. **evidences map 键或值为空字符串** → 拒绝（值 strip 后空 = 拒，键空 = 拒）→ Task 1 Step 1 断言组
3. **map 重复 scene 键 / 顶层重复 tags 键**（生产实锤形态的 v4 化对应）→ v3.1 重复键钩子拒绝 → Task 1 Step 1 保留改造 `test_parse_closed_rejects_duplicate_key_merge`
4. **未知 scene_id 键** → producer 忽略该证据 + warning，不炸（现行语义 D1）→ Task 1 Step 5 `test_closed_produce_ignores_unknown_scene_key`
5. **mock 无场景行（title-only 内容）** → 三模态 evidences 皆空映射，挂载/置信度链不炸 → Task 1 Step 6 `test_closed_produce_title_only_empty_evidence_maps`

---

### Task 1: v4 契约原子切换（parse + producer + confidence + mock + 版本位）

**Files:**
- Modify: `src/tagplatform/services/generation/closed/parse.py`（契约重写 + 模块 docstring v3→v4）
- Modify: `src/tagplatform/services/generation/closed/producer.py:460-539, 612-631, 251`（读点改道 + prompt_version + 相关注释/docstring）
- Modify: `src/tagplatform/services/generation/closed/confidence.py:394-403`（Ccons 重读取分路径）
- Modify: `src/tagplatform/capabilities/llm/mock.py:160-199`（`_closed_output` v4 + docstring）
- Modify: `tests/test_generation_closed.py`（`_evi`/`_ev_dict` 助手 v4 化、parse 测试节重写、producer/置信度测试的 content 对齐、`:1917` 版本断言）
- Modify: `tests/test_task_runner.py:127`、`tests/test_api_generation_runs.py:131`、`tests/test_assemble.py:161`（版本断言 "3"→"4"）
- Modify: `tests/test_closed_confidence.py`、`tests/eval_fixture.py`、`tests/test_eval_closed.py`（若 grep 命中 v3 形态字面量）

**Interfaces:**
- Produces: `parse_closed_output(content: str) -> list[dict]`，元素形状（后续任务与 mock 依赖此形状）：
  `{"tag_id": str, "applicability": {"score": int(1-5), "reason": str(非空)}, "strengths": {"content": {"score": int(1-5), "evidences": dict[str,str]}, "scene": 同构, "frame": 同构}}`
- Produces: `ClosedTagProducer.prompt_version == "4"`
- 校验规则逐条见 spec §3；删除三处宽容兜底（元素级 `evidences` 别名、节级 `evidence` 别名、裸字符串条目降级）；`_reject_duplicate_keys` 钩子原样保留。

- [ ] **Step 1: 重写 parse 测试节（先红）**

改 `_ev_dict` 为 v4（同签名语义换轨：三参 = 三模态 score，`entries: dict[str,str] | None`）：

```python
def _ev_dict(sc: int, ss: int, sf: int,
             entries: dict[str, str] | None = None) -> dict:
    entries = entries or {}
    return {"content": {"score": sc, "evidences": dict(entries)},
            "scene": {"score": ss, "evidences": dict(entries)},
            "frame": {"score": sf, "evidences": dict(entries)}}
```

测试节逐用例改造（`tests/test_generation_closed.py:1459` 起）：
- `test_parse_closed_keyed_contract`：合法样例换 v4 形状（元素含 `applicability` 对象与 `strengths`）；保留裸 `{}`、键名漂移、裸数组、多键、`tags` 非列表、单判定直返的拒绝断言
- `test_parse_closed_bad_structure`：缺 `reason`、`score` 越界/非整数/bool、`strengths` 缺模态键、`evidences` 非对象、map 值空串、map 键空串 → 各一条拒绝断言
- **新增** `test_parse_closed_rejects_v3_shape`：喂 spec §5 表左列的 v3 形状（嵌套 `evidence` 三模态节、`evidence_strength` 键）→ `pytest.raises(LLMParseError)`
- `test_parse_closed_rejects_duplicate_key_merge`：保留结构，形态换 v4（元素内重复 `tag_id`/`strengths` 键；`evidences` map 内重复 scene 键；顶层重复 `tags` 键）
- `test_parse_closed_happy_path` / `test_parse_closed_strips_markdown_code_fence`：载荷换 v4
- **删除** `test_parse_closed_drops_bare_string_evidence_entries`（裸字符串条目在 map 结构下不存在——spec D5）

- [ ] **Step 2: 跑 parse 测试确认红**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py -k "parse_closed" -q`
Expected: FAIL（新形状无 `strengths` 键 → 缺键类报错；`reason` 无处校验）

- [ ] **Step 3: 重写 `parse.py` 契约实现**

- `_CLOSED_REQUIRED = ("tag_id", "applicability", "strengths")`；`_CLOSED_MODALITIES` 不变
- 元素校验：`tag_id` 规则不变（str/int→str、非空）；`applicability` 须为 dict 且含 `score`（1–5 整数，bool 排除——复用 `_check_five_point_score`）与 `reason`（str、strip 非空）；`strengths` 须为 dict 且含三模态键，每节 dict 含 `score`（1–5 整数）与 `evidences`（dict；键 str 非空、值 str 且 strip 非空；空 dict 合法）
- 删除：元素级 `evidences` 别名兜底、节级 `evidence` 别名兜底、条目级裸字符串降级循环（整段消失）
- 保留：`_strip_code_fence`、`_parse_keyed_tags`（含 `object_pairs_hook=_reject_duplicate_keys`）、错误消息风格（含首坏元素下标）
- 模块 docstring：v3→v4 术语更新，附 spec 链接与 run-20261212 实锤缘由（沿用现文档体例）

- [ ] **Step 4: parse 测试转绿**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py -k "parse_closed" -q`
Expected: PASS（此时 producer/confidence 相关测试仍红——任务内后续步骤处理）

- [ ] **Step 5: producer 读点改道（先补两个失败测试再改）**

先加（producer 测试节，用 v4 `_evi` 助手——同 Step 1 方式换轨 `tests/test_generation_closed.py:54` 的 `_evi`）：

```python
def test_closed_produce_ignores_unknown_scene_key(...):
    # strengths.scene.evidences 含 {"scene_999": "…"}（正文没有该场景）
    # 断言：任务不失败；该证据不出现在挂载证据里（Evidence 列表无 scene_999）

def test_closed_produce_title_only_empty_evidence_maps(...):
    # content 只有 title 无场景行（复用 test_assemble 的 title-only 装配）
    # 断言：产出正常，mock 三模态 evidences 皆为 {}，无 warning 炸链
```

再改 `producer.py` 读点（spec §5 映射表逐行）：
- `:460` 门控：`(it["applicability"]["score"] - 1) / 4 < cfg.gate_threshold`；`:466`/`:470-472` trace 与 warning 的 applicability 取 `.score`
- `:489-492`：`sections = it["strengths"]`，`sections["content"]["score"]` 等三处
- `:526-538` 挂载展开：`for sid, desc in it["strengths"][modality]["evidences"].items():` → `scenes_by_id.get(sid)`，`Evidence(..., description=desc)`；未知键沿用 warning+跳过
- `:612-631` 第 6 步映射：同 `sections` 路径；`evidence_scores = {"content": sections["content"]["score"], ...}`
- `:251` `prompt_version = "4"`
- 相邻注释/docstring 术语同步（嵌套 evidence → strengths/evidences map）

- [ ] **Step 6: confidence Ccons 重评取分路径**

`confidence.py:394-403`：`matched["evidence"][m]["evidence_strength"]` → `matched["strengths"][m]["score"]`（三行）；函数 docstring 中 evidence_strength 术语换 score。`test_closed_confidence.py` 的桩输出字面量同步 v4（grep `'"evidence"'` 定位）。

- [ ] **Step 7: mock `_closed_output` v4 化**

`mock.py:160-199`：items 元素换 spec §2 形状；**分数哈希键不动**（`applicability|…`、`evidence_strength|{modality}|…`）；`reason` 定为确定性短文案 `f"mock 判定理由：{tag_id}"`；`evidences` map = `{item["scene_id"]: item["description"] for item in picked}`（`_pick_evidence` 与其哈希键不动，无场景行自然得 `{}`）；docstring 同步。

- [ ] **Step 8: 版本断言位与全量对齐**

`producer.py:251` 已改；测试断言位换 "4"：`tests/test_generation_closed.py:1917`、`tests/test_task_runner.py:127`、`tests/test_api_generation_runs.py:131`、`tests/test_assemble.py:161`。
残扫：`grep -rn '"evidence_strength"' tests/ src/ --include="*.py"`——允许命中仅限 mock 哈希键与历史 docstring；命中测试字面量处改 v4（重点 `tests/test_closed_confidence.py`、`tests/eval_fixture.py`、`tests/test_eval_closed.py`、`tests/test_api_eval.py`）。

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/ -q`
Expected: 全绿（若 eval 侧桩因 mock 换轨而失败，改桩不改逻辑）

- [ ] **Step 9: Commit**

```bash
git add src/tagplatform/services/generation/closed/parse.py \
        src/tagplatform/services/generation/closed/producer.py \
        src/tagplatform/services/generation/closed/confidence.py \
        src/tagplatform/capabilities/llm/mock.py tests/
git commit -m "feat(closed): 输出契约 v4——strengths 拍平+evidences 场景 map+applicability reason 必填，prompt_version 4"
```

---

### Task 2: 模板 v4（双标签示例 + 空选择排他 + 键上限）

**Files:**
- Modify: `src/tagplatform/capabilities/prompts/templates.py:21-83`（CLOSED_TEMPLATE_TEXT 全文、CLOSED_RETRY_HINT）及 CONFIDENCE notes 中 v3 术语（`:193`、`:223`）
- Test: `tests/test_generation_closed.py:1898-1917`（钉住测试）

**Interfaces:**
- Consumes: Task 1 的 v4 契约形状（示例必须与 parse 合法形态逐键一致）
- Produces: 渲染后含双标签示例的模板文本；`CLOSED_RETRY_HINT` v4

- [ ] **Step 1: 钉住断言先改（先红）**

`test_closed_template_tags_contract` 断言组替换为：
- rendered 含 `"strengths"` 与 `"evidences"`、示例含空对象 `{}`、含两处 `"tag_id"`（双标签示例在场）
- rendered 含「二选一」与「不要在输出末尾追加第二个 tags 键」
- rendered 含「至多」与「3 个键」（证据上限）
- `CLOSED_RETRY_HINT` 含 `"strengths"`、含 `独立`（v3.1 句保留）、含 `二选一`
- `int(ClosedTagProducer.prompt_version) == 4`

**新增守卫测试** `test_closed_template_example_parses`（防手工转义括号数错）：render 后取「输出示例」标记之后的第一个 `{` 起做括号配平（进字符串状态跳过引号内字符）截出完整 JSON 子串 → `parse_closed_output(该子串)` 必须解析通过且元素数 == 2。此测试把「示例与契约逐键一致」变成机器保证。

- [ ] **Step 2: 确认红**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py::test_closed_template_tags_contract tests/test_generation_closed.py::test_closed_template_example_parses -q`
Expected: FAIL（新断言子串不存在 / 守卫测试无示例可截）

- [ ] **Step 3: 替换 CLOSED_TEMPLATE_TEXT 全文**

字面量如下（JSON 花括号全部 `{{ }}` 双写，`{content}` 占位符是唯一单括号；Step 1 的守卫测试会抓出任何配平错误）：

```python
CLOSED_TEMPLATE_TEXT = "\n".join([
    "你是影视内容标签专家。下面先给出本批候选标签清单（来自同一目录，",
    "每个标签给出 tag_id、标签名称、标签描述与标签别名），随后是影视",
    "内容的结构化描述；请逐个判断候选标签是否适用于该内容。",
    "",
    "## 影视内容",
    "{content}",
    "",
    "## 评估流程",
    "对每个候选标签依次执行：",
    "1. 读标签名称、标签描述与标签别名，理解标签的确切内涵与使用条件；",
    "2. 分别从摘要（content 模态）、场景描述（scene 模态）、关键帧图片",
    "   （frame 模态）检索支持或反驳该标签的证据；",
    "3. 先定 applicability（1–5）并写一句理由，再逐模态独立评定 score",
    "   （1–5），以场景为键摘录证据；",
    "4. 仅输出适用的标签，不适用则跳过。",
    "",
    "## 任务与输出格式",
    "Applicability 与各模态 score 是独立维度，必须分别评分，不能互相",
    "替代。每个选中标签输出以下字段：",
    "- tag_id（必须与候选标签清单中的 tag_id 完全一致，不得编造）；",
    "- applicability：对象 {{\"score\": 整数, \"reason\": 字符串}}。score 为",
    "  1–5（1=完全不适用；2=存在弱关联；3=部分符合但非主要特征；",
    "  4=高度符合且具有明显内容特征；5=完全符合且是作品核心特征），",
    "  reason 为一句话打分理由（非空）。",
    "- strengths：对象，必含 content、scene、frame 三个模态节，每节为",
    "  {{\"score\": 整数, \"evidences\": 对象}}。score 为 1–5 整数；",
    "  evidences 以场景为键：键必须是正文中已有的 scene_id，值为该模态",
    "  下此场景的证据摘要（每模态至多 3 个键，选最有力的；无证据时",
    "  evidences 为空对象 {{}}）。",
    "",
    "输出示例（两个标签——注意元素之间用 }}, {{ 分隔、整个输出止于",
    "一个 tags 数组）：",
    "{{\"tags\": [",
    "  {{\"tag_id\": \"101\", \"applicability\": {{\"score\": 4, \"reason\": \"高度符合：核心特征贯穿全片\"}},",
    "   \"strengths\": {{",
    "     \"content\": {{\"score\": 4, \"evidences\": {{\"scene_001\": \"摘要中的证据摘要\"}}}},",
    "     \"scene\":   {{\"score\": 3, \"evidences\": {{}}}},",
    "     \"frame\":   {{\"score\": 4, \"evidences\": {{\"scene_002\": \"关键帧画面的证据摘要\"}}}}",
    "   }}}},",
    "  {{\"tag_id\": \"102\", \"applicability\": {{\"score\": 5, \"reason\": \"完全符合：作品核心特征\"}},",
    "   \"strengths\": {{",
    "     \"content\": {{\"score\": 5, \"evidences\": {{\"scene_001\": \"摘要中的证据摘要\"}}}},",
    "     \"scene\":   {{\"score\": 5, \"evidences\": {{\"scene_003\": \"场景描述的证据摘要\"}}}},",
    "     \"frame\":   {{\"score\": 4, \"evidences\": {{}}}}",
    "   }}}}",
    "]}}",
    "",
    "输出前自查：是否以恰含 \"tags\" 键的 JSON 对象输出；每个标签是否为",
    "独立对象（元素之间 }}, {{ 分隔，同一对象内不重复键）；evidences 的",
    "键是否都来自正文已有场景。",
    "二选一：tags 为非空数组，或恰为 {{\"tags\": []}}（本批全部不适用）——",
    "不要在输出末尾追加第二个 tags 键。只输出 JSON，不要解释文字或",
    "Markdown 代码块。未选中的标签不要输出。",
])
```

同步 `CLOSED_RETRY_HINT`（v4 术语 + 保留 v3.1 独立元素句 + 二选一句）：

```python
CLOSED_RETRY_HINT = (
    "\n\n上一次输出不符合契约：顶层必须输出恰含 \"tags\" 键的 JSON 对象"
    ' {"tags": [...]}；每个标签是 tags 数组的一个独立元素（元素之间用 '
    '}, { 分隔，同一对象内不得重复 tag_id/applicability/strengths 键，'
    '也不要在末尾追加第二个 tags 键）。每个元素含：tag_id（字符串，与'
    "候选清单一致）；applicability 对象 {\"score\": 1–5 整数, \"reason\": "
    "非空一句话理由}；strengths 对象，必含 content/scene/frame 三节，"
    "每节 {\"score\": 1–5 整数, \"evidences\": 对象}（键为正文中已有的 "
    "scene_id、值为证据摘要，可为空对象）。二选一：非空数组，或恰为 "
    "{\"tags\": []}。不要裸数组、解释文字或 Markdown 代码块。"
)
```

CONFIDENCE notes 的 v3 术语同步（`evidence_strength` → `strengths.score`、`evidences 数组` → `evidences 场景对象`，位置 `templates.py:193`、`:223`）。

- [ ] **Step 4: 绿 + 全量回归**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_generation_closed.py::test_closed_template_tags_contract -q && PYTHONPATH=src .venv/bin/python -m pytest tests/ -q`
Expected: PASS / 全绿

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/capabilities/prompts/templates.py tests/test_generation_closed.py
git commit -m "feat(closed): 模板 v4——双标签示例/空选择排他/证据键上限，hint 与置信度 notes 同步"
```

---

### Task 3: applicability.reason 贯通到 Cver 核验

**Files:**
- Modify: `src/tagplatform/services/generation/base.py:116` 后（`ProducedTag` 加字段）
- Modify: `src/tagplatform/services/generation/closed/producer.py:612-631`（第 6 步映射填值）
- Modify: `src/tagplatform/services/generation/closed/confidence.py:437-455`（`_verify_evidence` 加行）
- Test: `tests/test_closed_confidence.py`

**Interfaces:**
- Consumes: Task 1 的 `it["applicability"]["reason"]`
- Produces: `ProducedTag.applicability_reason: str | None = None`（additive，默认 None，向后兼容注释体例同 `evidence_scores`）；Cver 自拼材料新增一行

- [ ] **Step 1: 失败测试（先红）**

`test_closed_confidence.py` 加：构造带 reason 的 closed 产出 → 跑 `apply_confidence` → 断言捕获的核验 prompt 含 `打分理由：mock 判定理由：` 行（桩 LLM 消息捕获方式沿用文件内既有 spy 模式）；`applicability_reason is None` 时核验 prompt 不含「打分理由」行。

- [ ] **Step 2: 红确认**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_confidence.py -k reason -q`
Expected: FAIL（字段不存在/行不存在）

- [ ] **Step 3: 实现**

`base.py`：`evidence_scores` 字段后加 `applicability_reason: str | None = None`（注释引 spec D8）。`producer.py` 第 6 步映射：`applicability_reason=it["applicability"]["reason"]`。`confidence.py` `_verify_evidence`：别名行之后加
`lines.append(f"打分理由：{tag.applicability_reason}")`（仅当非 None）。

- [ ] **Step 4: 绿 + 全量**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_confidence.py -q && PYTHONPATH=src .venv/bin/python -m pytest tests/ -q`
Expected: PASS / 全绿

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/base.py \
        src/tagplatform/services/generation/closed/producer.py \
        src/tagplatform/services/generation/closed/confidence.py tests/test_closed_confidence.py
git commit -m "feat(closed): applicability reason 贯通 Cver 核验材料（ProducedTag.applicability_reason）"
```

---

### Task 4: 收尾验收（无新代码）

**Files:**
- Verify only（无修改；发现问题回对应任务修）

- [ ] **Step 1: v3 形态残留清零核对**

Run: `grep -rn '\["evidence"\]' src/ --include="*.py"` 与 `grep -rn '"evidences"' src/ --include="*.py"`
Expected: 仅 parse.py 校验路径与 producer.py `it["strengths"][modality]["evidences"]` 新路径命中；无 v3 读法残留。

- [ ] **Step 2: 旧数据无静默兼容证据**

Run: `PYTHONPATH=src .venv/bin/python -c "from tagplatform.services.generation.closed.parse import parse_closed_output, LLMParseError; c=json.load(open('data/outputs/eval/closed/run-20261212-100914-a02b/llm_raw/tt0070735.json'))[0]['content'];
try: parse_closed_output(c); print('BAD: v3 shape accepted')
except LLMParseError: print('OK: rejected')"`
Expected: `OK: rejected`

- [ ] **Step 3: 全量套件 + 契约文档对账**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/ -q`
Expected: 全绿。人工核对 spec §2 形状与 parse.py 实现逐键一致、§5 映射表与代码逐行一致（发现漂移改代码不改 spec）。

- [ ] **Step 4: （可选，人工）真实端点冒烟**

30 片 preset 起一个 mini run（并发 ≤3）：观测 llm_raw 合并形态率与 `parse_retried` 救回率，对照 a02b 基线（52/300 批合并、重试救回 82%）。此项需端点可用，不阻塞收尾提交。

- [ ] **Step 5: Commit（若 Step 1–3 触发修正）**

```bash
git commit -m "fix(closed): v4 切换收尾对账修正"
```
