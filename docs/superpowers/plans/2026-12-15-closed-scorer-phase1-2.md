# closed scorer 重构 Phase 1+2 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 closed 相关性评分从 v4 单调用（嵌套 strengths 契约）重构为平契约多维 scorer 腿（relevance + desc/dialogue/visual 证据腿，双臂并存），Phase 1+2 只做 content scope。

**Architecture:** 新 `closed/scorer.py` 编排五段式统一模板的多腿调用（全量打分契约 + 缺 tag 确定性重试）；producer 按 `cfg.scorer` 双臂分发（legacy 零行为变化）；选择逻辑抽到 `closed/selection.py` 两臂共用（语义逐字节不变）；run_config/eval/API 三层加 v5 臂配置与留痕。

**Tech Stack:** Python 3.11 标准库 + pytest；无新依赖。

**Spec:** `docs/2026-12-14-closed-scorer-refactor-design.md`（七项拍板已折入 §0）——计划以 spec 为准，执行者需读 §0/§3/§4/§5/§6/§10.1。

## Global Constraints

- 分层红线：scorer.py / parse.py / selection.py / tag_block.py 不得 import fastapi；templates.py 无 DB 依赖（模块 docstring 红线）
- 模板文本字面花括号必须双写 `{{}}` 转义（render_prompt 是 str.format；test_prompts.py 有残留断言）
- Mock 哈希采样键含 run_id——同 run_id 重调确定性（Ccons=1.0 语义）
- 生产链默认恒 legacy：`from_settings` 不读新字段、settings 不加字段；v5 只经评测 partial 键开启
- prompt_version 语义：6 = scorer v5 臂（5 已被无帧两栏模板占用，4 = legacy 全量）——eval meta 由 service 判定，producer 类属性保持 "4"
- 视觉腿 w=0 时不调用模型、不编码帧（拍板 3）；Sevi 权重按实际启用腿归一
- 端点真跑并发 ≤3（llm-endpoint-empty-json 记忆的安全线）
- 全量打分契约（拍板 1）：所有腿输出必须覆盖输入候选全部 tag_id，缺失/未知/重复均 LLMParseError → 重试一次 → 响亮失败
- 测试命令统一 `.venv/bin/python -m pytest`（主检出根目录执行；PYTHONPATH 已由 conftest 处理）

## Review Focus

1. **端点退化返回裸 `{}` / 空 tags**（v4 时代 123 次实锤）→ parse_unified_output 必须抛 LLMParseError 走重试，不得静默当「全不适用」——Task 1 测试 `test_bare_object_rejected`
2. **元素级重复 tag_id**（v3.1 合并形态的平契约变体：两个元素同 tag_id，完整性计数恰好被覆盖）→ 解析层拒绝——Task 1 测试 `test_duplicate_tag_id_rejected`
3. **reason 引用未知 scene_id** → Evidence 提取跳过 + warning，不失败（v4 同语义）——Task 7 测试 `test_unknown_scene_ref_skipped`
4. **过门集为空**（全部 gate 掉）→ 证据腿零调用、产出空列表，选择阶段空入不炸——Task 8 测试 `test_all_gated_empty_output`
5. **relevance 腿批切出空尾批 / 候选数 < 批大小** → 不产生空调用——Task 6 测试 `test_small_pool_single_batch`

---

### Task 1: 平契约解析 `parse_unified_output`

**Files:**
- Modify: `src/tagplatform/services/generation/closed/parse.py`
- Test: `tests/test_closed_scorer.py`（新建）

**Interfaces:**
- Produces: `parse_unified_output(content: str, candidate_ids: list[str], *, require_scene_ref: bool = False) -> list[dict]`，返回元素 `{"tag_id": str, "score": int, "reason": str}`——**每个 candidate_id 恰好一个元素**；复用既有 `_strip_code_fence` / `_reject_duplicate_keys` / `_parse_keyed_tags` / `LLMParseError`
- Produces: 模块级 `_SCENE_REF_RE = re.compile(r"\bscene_\d+\b")`（Task 7 Evidence 提取同源复用）

- [ ] **Step 1: 写失败测试**

```python
# tests/test_closed_scorer.py
import pytest
from tagplatform.services.generation.closed.parse import (
    LLMParseError, parse_unified_output)

def _ok(content, ids, **kw):
    return parse_unified_output(content, ids, **kw)

def test_happy_path_full_coverage():
    out = _ok('{"tags": [{"tag_id": "529", "score": 4, "reason": "scene_003 冲突"}]}',
              ["529"])
    assert out == [{"tag_id": "529", "score": 4, "reason": "scene_003 冲突"}]

def test_int_tag_id_coerced():
    out = _ok('{"tags": [{"tag_id": 571, "score": 2, "reason": "弱关联"}]}', ["571"])
    assert out[0]["tag_id"] == "571"

def test_score_clamped():
    out = _ok('{"tags": [{"tag_id": "1", "score": 7, "reason": "x"},'
              '{"tag_id": "2", "score": 0, "reason": "x"}]}', ["1", "2"])
    assert [e["score"] for e in out] == [5, 1]

def test_bool_score_rejected():
    with pytest.raises(LLMParseError):
        _ok('{"tags": [{"tag_id": "1", "score": true, "reason": "x"}]}', ["1"])

def test_missing_tag_id_rejected():  # 完整性（拍板 1）
    with pytest.raises(LLMParseError, match="未覆盖|缺失"):
        _ok('{"tags": [{"tag_id": "1", "score": 3, "reason": "x"}]}', ["1", "2"])

def test_unknown_tag_id_rejected():
    with pytest.raises(LLMParseError):
        _ok('{"tags": [{"tag_id": "9", "score": 3, "reason": "x"}]}', ["1"])

def test_duplicate_tag_id_rejected():  # Review Focus 2
    body = '{"tags": [{"tag_id": "1", "score": 3, "reason": "x"},' \
           '{"tag_id": "1", "score": 4, "reason": "y"}]}'
    with pytest.raises(LLMParseError):
        _ok(body, ["1"])

def test_bare_object_rejected():  # Review Focus 1
    with pytest.raises(LLMParseError):
        _ok("{}", ["1"])

def test_empty_candidates_allows_empty_array():
    assert _ok('{"tags": []}', []) == []

def test_scene_ref_required_when_score_ge_3():
    with pytest.raises(LLMParseError, match="scene"):
        _ok('{"tags": [{"tag_id": "1", "score": 3, "reason": "无引用"}]}',
            ["1"], require_scene_ref=True)

def test_scene_ref_not_required_when_score_lt_3():
    out = _ok('{"tags": [{"tag_id": "1", "score": 2, "reason": "弱"}]}',
              ["1"], require_scene_ref=True)
    assert out[0]["score"] == 2

def test_fence_stripped():
    out = _ok('```json\n{"tags": [{"tag_id": "1", "score": 3, "reason": "scene_001"}]}\n```',
              ["1"], require_scene_ref=True)
    assert out[0]["tag_id"] == "1"
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_closed_scorer.py -v`
Expected: FAIL（ImportError: parse_unified_output 不存在）

- [ ] **Step 3: 在 parse.py 实现**

`_parse_keyed_tags` 复用（顶层恰含 tags 键 + 重复键拒绝 + 围栏剥离——与 v4 同一把尺子）。元素校验新函数 `_validate_unified_items(items, candidate_ids, require_scene_ref)`：
- tag_id str|int→str 非空（复用 v4 同款转换）；score 排除 bool、必须 int、钳 [1,5]；reason 非空 str
- 收集输出 tag_id 集：与 `set(candidate_ids)` 不等 → 缺失或未知抛 LLMParseError（消息列出缺失/未知 id）；元素级重复 tag_id 抛（与 `_reject_duplicate_keys` 的对象内重复键互补）
- `require_scene_ref and score >= 3 and not _SCENE_REF_RE.search(reason)` → 抛
- 不动 `parse_closed_output`（legacy 臂契约，Phase 5 才退役）

- [ ] **Step 4: 运行测试通过**

Run: `.venv/bin/python -m pytest tests/test_closed_scorer.py -v`
Expected: PASS 全绿

- [ ] **Step 5: 回归旧解析**

Run: `.venv/bin/python -m pytest tests/test_generation_closed.py -v`
Expected: PASS（legacy 契约零变化）

- [ ] **Step 6: Commit**

```bash
git add src/tagplatform/services/generation/closed/parse.py tests/test_closed_scorer.py
git commit -m "feat(closed): 平契约解析 parse_unified_output（全量打分完整性校验）"
```

---

### Task 2: SCORER_* 统一模板常量组

**Files:**
- Modify: `src/tagplatform/capabilities/prompts/templates.py`
- Modify: `src/tagplatform/capabilities/prompts/registry.py`（closed 组 import + items——`test_registry_covers_all_central_constants` 完备性守门要求全部公开 str 常量进清单）
- Test: `tests/test_prompts.py`

**Interfaces:**
- Produces（常量，文案逐字取 spec §3.1/§3.2/§3.5/§4.3，字面花括号双写转义）：
  - `SCORER_TEMPLATE_TEXT`：五段式骨架，占位符 `{goal}{stand}{tags}{input}{format}`，段头 `# 目标` / `# 评分标准` / `# 标签列表` / `# 输入数据` / `# 输出要求`
  - `SCORER_GOAL_RELEVANCE_CONTENT`：内容级相关性 goal（spec §3.1 第一条）
  - `SCORER_GOAL_EVIDENCE_CONTENT`：内容级证据 goal，含 `{modality_name}` 占位（spec §3.1 证据第一条）
  - `SCORER_STAND_RELEVANCE` / `SCORER_STAND_EVIDENCE`：两份 1–5 评分标准（spec §3.2 逐字）
  - `SCORER_FORMAT_SCENE_REF`：含全量打分句的输出要求（spec §3.5 内容级版，含 `{{"tags": [...]}}` 示例双写转义）
  - `SCORER_RETRY_HINT`：统一重试提示（spec §4.3 文案 + 拍板 1 补「必须覆盖全部标签」句；本常量经 scorer 原文拼接，字面单花括号合法）
- Phase 1+2 只落内容级文案；场景级 goal/format（spec §3.1/§3.5 场景级版）**不落**（Phase 3 再加，YAGNI）

- [ ] **Step 1: 写失败测试**

```python
# tests/test_prompts.py 追加
from tagplatform.capabilities.prompts.templates import (
    SCORER_TEMPLATE_TEXT, SCORER_GOAL_RELEVANCE_CONTENT,
    SCORER_GOAL_EVIDENCE_CONTENT, SCORER_STAND_RELEVANCE,
    SCORER_STAND_EVIDENCE, SCORER_FORMAT_SCENE_REF, SCORER_RETRY_HINT)

def test_scorer_template_slots():
    text = SCORER_TEMPLATE_TEXT.format(goal="G", stand="S", tags="T",
                                       input="I", format="F")
    for section in ("# 目标", "# 评分标准", "# 标签列表", "# 输入数据", "# 输出要求"):
        assert section in text
    for slot in ("goal", "stand", "tags", "input", "format"):
        assert "{" + slot + "}" not in text  # 全部占位符已消费

def test_scorer_evidence_goal_has_modality_slot():
    assert "{modality_name}" in SCORER_GOAL_EVIDENCE_CONTENT

def test_scorer_copy_pins():
    assert "不得跳过" in SCORER_FORMAT_SCENE_REF and "不得跳过" in SCORER_RETRY_HINT
    assert "1 = 标签与内容完全不相关" in SCORER_STAND_RELEVANCE
    assert "1 = 该模态无支持或反驳该标签的证据" in SCORER_STAND_EVIDENCE
    assert "全片视角" in SCORER_GOAL_RELEVANCE_CONTENT
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_prompts.py -v`
Expected: FAIL（ImportError）

- [ ] **Step 3: 在 templates.py 落常量**

按模块 docstring 既有规约：模板文本双写花括号；SCORER_RETRY_HINT 标注「原文拼接不经 render_prompt」同 CLOSED_RETRY_HINT 款式。常量组前置一行注释指回 spec `docs/2026-12-14-closed-scorer-refactor-design.md`。随后在 registry.py 的 closed 组 import 七个 SCORER_* 常量并各加一行 items 条目（registry docstring 自述「新增公开常量时同步本清单」——`test_registry_covers_all_central_constants` 是自动门）。

- [ ] **Step 4: 运行测试通过**

Run: `.venv/bin/python -m pytest tests/test_prompts.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/capabilities/prompts/templates.py \
  src/tagplatform/capabilities/prompts/registry.py tests/test_prompts.py
git commit -m "feat(prompts): scorer v5 统一五段式模板常量组（spec §3 逐字）"
```

---

### Task 3: 多目录候选块 + 材料渲染

**Files:**
- Create: `src/tagplatform/services/generation/closed/scorer.py`
- Modify: `src/tagplatform/services/generation/closed/tag_block.py`
- Test: `tests/test_closed_scorer.py`

**Interfaces:**
- Produces（tag_block.py）：`render_multi_dir_candidate_block(dirs: list[tuple[str, str, list[tuple[str, str, str, tuple[str, ...]]]]]) -> str`——单个 `## 候选标签` 节，每个元素 (dir_name, dir_description, tags)；目录头/标签行格式与 `render_candidate_block` 完全同款（复用 `_one_line`）
- Produces（scorer.py 材料函数，纯函数读 spec）：
  - `relevance_material(spec: GenerationSpec) -> str`：标题+摘要+人物+场景列表+明细行，台词按 `spec.input_modalities`（"dialogue" 不在 → 滤除）——实现 = `assemble._render_content_text(spec.content, include_dialogue="dialogue" in _modalities_or_full(spec.input_modalities))`
  - `desc_material(spec) -> str`：标题+摘要+人物行 + 逐场景 `- {scene_id} [{start}-{end}] {description}` + 氛围/地点缩进行（无台词/无人物情绪/无音乐声音——仅描述模态材料）
  - `dialogue_material(spec) -> str`：标题+摘要+人物行 + 逐场景行 + 台词缩进行（`{speaker}（{tone}）：{text}`，tone 空则省）
  - `visual_frame_parts(spec, cfg) -> list[dict]`：帧预算同款语义（>0 取时长降序前 N 场景中帧、负值头中尾、0 空；复用 `read_scene_frames`/`encode_image`/`keyframe_parts`，实现独立于 producer 不复用其私有函数——避免 import 环）
- Consumes: `assemble._render_content_text` / `assemble._modalities_or_full`、`mtg.prompts.keyframe_parts/encode_image`、`content.frames.read_scene_frames`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_closed_scorer.py 追加（fixture 复用 tests/test_generation_closed.py
# 的 content 构造方式——从该文件搬最小 ContentJSON 构造 helper）
def test_multi_dir_block_single_header():
    from tagplatform.services.generation.closed.tag_block import (
        render_multi_dir_candidate_block)
    text = render_multi_dir_candidate_block([
        ("情绪-积极", "desc1", [("101", "happy", "描述", ())]),
        ("情绪-消极", "desc2", [("102", "sad", "描述", ("down",))]),
    ])
    assert text.count("## 候选标签") == 1
    assert "- tag_id：101" in text and "- tag_id：102" in text
    assert "目录：情绪-消极" in text

def test_desc_material_excludes_dialogue():
    mat = desc_material(_spec())
    assert "台词：" not in mat and "氛围：" in mat

def test_dialogue_material_only_dialogue():
    mat = dialogue_material(_spec())
    assert "台词：" in mat and "氛围：" not in mat and "音乐：" not in mat

def test_relevance_material_follows_modality():
    full = relevance_material(_spec(input_modalities=None))
    plot = relevance_material(_spec(input_modalities=frozenset({"plot"})))
    assert "台词：" in full and "台词：" not in plot
```

- [ ] **Step 2: 运行确认失败** → FAIL（模块/函数不存在）

- [ ] **Step 3: 实现**

`scorer.py` 模块 docstring 写明 v5 臂定位（spec §2/§5 映射 + 拍板记录引用）。材料函数逐场景读 `spec.content.content.scenes`（字段：scene_id/time_range/description/emotions/location/dialogues——与 assemble `_render_scene_details` 同源字段）。`_spec()` 测试 helper 构造双场景 ContentJSON（一场景带台词、一带氛围）。

- [ ] **Step 4: 运行测试通过** → PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/closed/scorer.py \
  src/tagplatform/services/generation/closed/tag_block.py tests/test_closed_scorer.py
git commit -m "feat(closed): scorer v5 材料渲染与多目录候选块"
```

---

### Task 4: run_config 三字段 + round-trip

**Files:**
- Modify: `src/tagplatform/services/generation/closed/run_config.py`
- Test: `tests/test_closed_run_config.py`

**Interfaces:**
- Produces（ClosedRunConfig 新字段，缺省 = 评测链缺省形态）：
  - `scorer: str = "legacy"`（"legacy" | "v5"）
  - `relevance_batch: int = 25`
  - `scorer_evi_weights: tuple[float, float, float] = (0.5, 0.5, 0.0)`（desc/dialogue/visual，`parse_weight_triple` 归一）
- Produces：`resolve_eval_config` partial 新键 `"scorer"` / `"relevance_batch"` / `"scorer_evi_weights"`（权重串经 parse_weight_triple，非法 ValueError）；`meta_config` 增第四组 `"scorer": {"scorer", "relevance_batch", "evi_weights"}`；`config_from_meta` 回填该组（eval-retry round-trip）
- `from_settings` 三字段恒常量缺省（生产链 legacy，Global Constraints）——`evi_weights` 旧字段（content/scene/frame 0.3/0.3/0.4）**不动**，legacy 臂继续消费

- [ ] **Step 1: 写失败测试**

```python
# tests/test_closed_run_config.py 追加
def test_defaults_scorer_legacy():
    cfg = resolve_eval_config(_settings(), None)
    assert cfg.scorer == "legacy" and cfg.relevance_batch == 25
    assert cfg.scorer_evi_weights == (0.5, 0.5, 0.0)

def test_partial_scorer_keys():
    cfg = resolve_eval_config(_settings(), {
        "scorer": "v5", "relevance_batch": 50,
        "scorer_evi_weights": "0.4,0.4,0"})
    assert cfg.scorer == "v5" and cfg.relevance_batch == 50
    assert abs(cfg.scorer_evi_weights[0] - 0.5) < 1e-9  # 0.4/0.8 归一

def test_meta_roundtrip_scorer():
    cfg = resolve_eval_config(_settings(), {"scorer": "v5"})
    rt = config_from_meta(meta_config(cfg))
    assert rt.scorer == "v5" and rt.relevance_batch == cfg.relevance_batch
    assert rt.scorer_evi_weights == cfg.scorer_evi_weights

def test_from_settings_stays_legacy():
    assert from_settings(_settings()).scorer == "legacy"
```

（`_settings()` 用该文件既有 settings 构造方式。）

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**：dataclass 三字段 + `resolve_eval_config` pick 三键 + `meta_config` 第四组 + `config_from_meta` 回填。注意 `meta_config` 的 evi_weights 键名沿 `_weights_str` 款式。

- [ ] **Step 4: 运行测试通过** → PASS（含该文件既有 round-trip 测试全绿）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/closed/run_config.py tests/test_closed_run_config.py
git commit -m "feat(closed): run_config 增 scorer 双臂/relevance_batch/scorer_evi_weights"
```

---

### Task 5: MockLLM v5 腿输出

**Files:**
- Modify: `src/tagplatform/capabilities/llm/mock.py`
- Test: `tests/test_closed_scorer.py`

**Interfaces:**
- Produces: `_scorer_output(text: str, run_id: str) -> dict`——识别 v5 腿 prompt（判据：text 含 `"# 评分标准"` 且含 `"# 标签列表"`，v4 模板无此节头）；`MockLLMClient.complete` 在 `_closed_output` 之前先探 v5 锚
- 输出 `{"tags": [{"tag_id", "score", "reason"}]}`：**覆盖「# 标签列表」节内全部候选行**（`_CLOSED_TAG_RE` 解析「# 标签列表」到「# 输入数据」之间的节）；score 哈希键 `"scorer_rel|{run_id}|{tag_id}"`（relevance 腿）/ `"scorer_evi|{leg}|{run_id}|{tag_id}"`（证据腿，leg ∈ desc/dialogue/visual，按 goal 文案中 modality_name 判别）；reason 形如 `f"mock 判定理由：{tag_id}（{scene_id}）"`——score≥3 时含 `_parse_scenes` 解析出的真实 scene_id（无场景时引用省略，score 压 2：`_score_five_point` 键追加 `"|noscene"` 钳低）
- 腿类型判别：goal 节文本含「证据的充分程度」→ 证据腿（modality_name = 「场景描述」/「场景台词」/「场景视觉」三选一）；否则 relevance 腿

- [ ] **Step 1: 写失败测试**

```python
def test_mock_scorer_output_full_coverage():
    from tagplatform.capabilities.llm.mock import _scorer_output
    prompt = _build_relevance_prompt_for_test([("101", "happy"), ("102", "sad")])
    out = _scorer_output(prompt, "run-x")
    ids = {e["tag_id"] for e in out["tags"]}
    assert ids == {"101", "102"}  # must-score-all
    for e in out["tags"]:
        assert 1 <= e["score"] <= 5 and e["reason"]

def test_mock_scorer_output_deterministic():
    assert _scorer_output(prompt, "run-x") == _scorer_output(prompt, "run-x")

def test_mock_v4_untouched():
    # v4 模板 prompt（无 "# 评分标准"）仍走 _closed_output——既有 mock 测试为门
```

（`_build_relevance_prompt_for_test` 用 Task 6 的 prompt 组装或手拼五段式文本。）

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（按 Interfaces 判别/哈希键/reason 规则）

- [ ] **Step 4: 运行测试通过** + 既有 mock 相关套件绿

Run: `.venv/bin/python -m pytest tests/test_closed_scorer.py tests/test_generation_closed.py -v`

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/capabilities/llm/mock.py tests/test_closed_scorer.py
git commit -m "feat(mock): v5 scorer 腿平契约 mock 输出（全量打分+确定性哈希）"
```

---

### Task 6: RelevanceScorer 腿（score_relevance）

**Files:**
- Modify: `src/tagplatform/services/generation/closed/scorer.py`
- Modify: `src/tagplatform/services/generation/trace.py`（outcome 枚举 docstring 五值→六值，新增 "scored" 中间态）
- Test: `tests/test_closed_scorer.py`

**Interfaces:**
- Produces: `score_relevance(llm, spec, candidates: list, cfg: ClosedRunConfig, trace: ProduceTrace | None) -> list[dict]`
  - candidates 为召回候选对象（含 tag_id/tag_name/description/aliases/dir_id/recall=score——legacy producer 同款对象）
  - 按 `cfg.relevance_batch` 切批（尾批不足一批照常；空候选不调用）；每批 prompt = `SCORER_TEMPLATE_TEXT.format(goal=SCORER_GOAL_RELEVANCE_CONTENT, stand=SCORER_STAND_RELEVANCE, tags=render_multi_dir_candidate_block(本批按 dir 聚合), input=relevance_material(spec), format=SCORER_FORMAT_SCENE_REF.format())`——**format 槽必须空参 `.format()` 反转义**（T2 实测：`.format` 的替换值不再重扫，直接代入会把 `{{}}` 双写花括号漏进最终 prompt；goal/stand 无花括号可直接代入）
  - 消息纯文本 `[{"role": "user", "content": text}]`（relevance 腿无帧，拍板 2/3 语义）
  - 调用+解析 2 次尝试（v7 语义）：首败 warning + `prompt + SCORER_RETRY_HINT` 重调一次；传输失败 `RuntimeError`（带腿语境）；仍解析失败抛 LLMParseError
  - `parse_unified_output(resp.content, 本批 tag_id 清单, require_scene_ref=True)`
  - trace 非空：`trace.note_batch(dir_id="relevance", batch=批序, n=len(batch), parse_retried, raw=resp.content)`；rel 分数经 `trace.resolve(tag_id, "scored", applicability=score)` 预填（终局 outcome 由 Task 8 选择阶段覆盖回填——kept/m_cap/gate）
  - 返回全批汇总 `[{tag_id, score, reason}]`（候选序）

**TraceCandidate 语义扩展（本任务落）**：`resolve` 的 outcome 枚举新增 `"scored"` 中间态（docstring 五值 → 六值），Phase 1+2 legacy 臂不产出该值——纯 additive。

- [ ] **Step 1: 写失败测试**

```python
def test_score_relevance_covers_all_candidates():
    verdicts = score_relevance(_mock_llm(), _spec(), _candidates(3), _cfg(), None)
    assert {v["tag_id"] for v in verdicts} == {"101", "102", "103"}

def test_score_relevance_retry_on_missing_tag():
    # stub llm：第一次返回缺 102，第二次全量 → 成功且 parse_retried 记录
    stub = _FlakyLLM([_drop_one_body(), _full_body()])
    tr = ProduceTrace()
    verdicts = score_relevance(stub, _spec(), _candidates(2), _cfg(), tr)
    assert len(verdicts) == 2 and tr.snapshot()["batches"][0]["parse_retried"]

def test_score_relevance_loud_failure():
    stub = _FlakyLLM([_bad_body(), _bad_body()])
    with pytest.raises(LLMParseError):
        score_relevance(stub, _spec(), _candidates(2), _cfg(), None)

def test_small_pool_single_batch():  # Review Focus 5
    assert len(_batch_splits(_candidates(3), batch=25)) == 1
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（批切、prompt 组装、双次尝试、trace 上报按 Interfaces）

- [ ] **Step 4: 运行测试通过** → PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/closed/scorer.py \
  src/tagplatform/services/generation/trace.py tests/test_closed_scorer.py
git commit -m "feat(closed): relevance 腿 score_relevance（全量打分+双次重试）"
```

---

### Task 7: EvidenceScorer 腿 + Evidence 提取

**Files:**
- Modify: `src/tagplatform/services/generation/closed/scorer.py`
- Test: `tests/test_closed_scorer.py`

**Interfaces:**
- Produces: `score_evidence(llm, spec, tags: list[dict], leg: str, cfg, trace) -> list[dict]`
  - leg ∈ `"desc"` / `"dialogue"` / `"visual"`；tags 为过门判定 `[{tag_id, score(未用), reason(未用)}, ...]`——证据腿只评其 tag_id 集
  - prompt：goal=`SCORER_GOAL_EVIDENCE_CONTENT.format(modality_name=腿名)`（场景描述/场景台词/场景视觉；该 format 调用同时完成自身双写反转义）、stand=SCORER_STAND_EVIDENCE、tags=过门判定候选块、format=**`SCORER_FORMAT_SCENE_REF.format()`**（空参反转义，同 Task 6 陷阱）、input=desc_material / dialogue_material / visual 帧消息（visual 腿消息 = text part + `visual_frame_parts(spec, cfg)`，text part 用 desc+对白压缩导语；desc/dialogue 腿纯文本）
  - 分批/重试/trace 同 score_relevance（`trace.note_batch(dir_id=f"evi_{leg}", ...)`）；`parse_unified_output(..., require_scene_ref=True)`
- Produces: `extract_evidence(reason: str, scenes_by_id: dict[str, object]) -> list[Evidence]`——`_SCENE_REF_RE.findall(reason)` 去重保序；已知 scene → `Evidence(scene_id, start_ms, end_ms, description=reason)`；未知 → `logger.warning` + 跳过（Review Focus 3）
- Produces: `fuse_sevi(scores: dict[str, int], weights: dict[str, float]) -> float`——按权重非零腿归一后 `Σ w·(score−1)/4`（拍板 3：w=0 腿不进调用也不进融合）

- [ ] **Step 1: 写失败测试**

```python
def test_extract_evidence_dedup_and_unknown():
    ev = extract_evidence("scene_001 冲突；scene_001 重复；scene_999 未知",
                          _scenes_by_id())
    assert len(ev) == 1 and ev[0].scene_id == "scene_001"
    assert ev[0].description == "scene_001 冲突；scene_001 重复；scene_999 未知"
    assert ev[0].start_ms == _scene("scene_001").time_range.start_ms

def test_score_evidence_covers_passing_tags():
    out = score_evidence(_mock_llm(), _spec(), [{"tag_id": "101"}],
                         "desc", _cfg(), None)
    assert [e["tag_id"] for e in out] == ["101"]

def test_fuse_sevi_normalizes_enabled_legs():
    # 期望值修正：0.5·(3−1)/4 + 0.5·(5−1)/4 = 0.75（原文 0.5 系笔误，
    # 与接口钉死的公式/设计 §5.3/legacy Sevi 口径三方对不齐——T4 笔误
    # 先例同款处置，2026-12-15 T7 实现时同步修正）
    assert fuse_sevi({"desc": 3, "dialogue": 5},
                     {"desc": 0.5, "dialogue": 0.5, "visual": 0.0}) == 0.75
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（按 Interfaces）

- [ ] **Step 4: 运行测试通过** → PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/closed/scorer.py tests/test_closed_scorer.py
git commit -m "feat(closed): 证据腿 score_evidence + reason 正则提证 + Sevi 归一融合"
```

---

### Task 8: selection.py 提取 + producer v5 臂集成

**Files:**
- Create: `src/tagplatform/services/generation/closed/selection.py`
- Modify: `src/tagplatform/services/generation/closed/producer.py`
- Test: `tests/test_generation_closed.py`（追加 v5 端到端 + legacy 回归）

**Interfaces:**
- Produces（selection.py，producer 5.5 逐字节搬出 + 形状中性化）：
  - `@dataclass class SelectionRow: sf: float; tag_id: str; dir_id: str; applicability: int; evidence: list; mount: Mount`
  - `global_select(rows: list[SelectionRow], *, max_tags: int, threshold: float, trace) -> list[SelectionRow]`——per-dir 保底（组内最高 sf 严格 > threshold）+ 保底竞争截断 + 补足 + 终序 sf 降序 + trace kept/m_cap 采集（语义与 producer 现行 5.5/5.6 完全一致）
- Produces（producer.py）：`produce` 公共前段（召回/滤网/空候选失败/by_id/trace.set_max_tags+add_candidates——现步骤 1–4 不动）之后分支：
  - legacy：现行分批打分路径改为产出 `SelectionRow` 列表后调 `global_select`（行为零变化）
  - v5（`cfg.scorer == "v5"`）：`_produce_v5(spec, llm, trace, cfg, candidates, by_id, library)`——
    1. `score_relevance(...)` 全候选 → `Srel=(score−1)/4`
    2. gate：`Srel < cfg.gate_threshold`（默认 0.75）→ 丢弃 + `trace.resolve(tag_id, "gate", applicability=score)` + dropped_gate 计数
    3. 过门集 → `score_evidence(desc)` + `score_evidence(dialogue)`；`scorer_evi_weights[2] > 0` 且帧可用 → `score_evidence(visual)`
    4. `Sevi = fuse_sevi(...)`；`Sf = cfg.sf_weights[0]·candidate.score + cfg.sf_weights[1]·Srel + cfg.sf_weights[2]·Sevi`
    5. Evidence = `extract_evidence(过门 relevance reason, scenes_by_id)`；mount：content scope 直挂 `Mount("content", spec.asset_id)`，非 content scope 候选 warning + 丢弃（dropped_unmountable 口径，当前池不出现）
    6. `global_select(SelectionRow 列表, max_tags, cfg.selection_threshold, trace)`
    7. ProducedTag：`relevance_score=sf, confidence=sevi, evidence, dir_id, target_type/target_id, evidence_scores={"desc": s, "dialogue": s}（visual 启用时加键）, applicability_reason=relevance reason`
- 视觉腿启用判据独立函数 `_visual_leg_on(cfg, spec) -> bool`（权重>0 且 spec.input_modalities None 或含 "frame"）
- `producer.prompt_version` 保持 `"4"`；meta 侧版本归 Task 9

- [ ] **Step 1: 写失败测试**

```python
# tests/test_generation_closed.py 追加（mock 链路构造沿用该文件既有 fixture）
def test_v5_end_to_end_mock():
    produced = _produce_v5_with_mock(n_candidates=8, cfg=_v5_cfg())
    assert len(produced) <= 10
    for tag in produced:
        assert tag.origin == "catalog"
        assert set(tag.evidence_scores) == {"desc", "dialogue"}  # 视觉默认关
        assert tag.applicability_reason
        assert tag.relevance_score > 0
    # 排序 = sf 降序（入库行序既有口径）
    sfs = [t.relevance_score for t in produced]
    assert sfs == sorted(sfs, reverse=True)

def test_v5_all_gated_empty_output():  # Review Focus 4
    produced = _produce_v5_with_mock(cfg=_v5_cfg(gate_threshold=1.0))
    assert produced == []

def test_v5_no_unmentioned():  # 拍板 1 的漏斗口径
    tr = _produce_v5_trace_with_mock()
    outcomes = {c["outcome"] for c in tr["candidates"]}
    assert "unmentioned" not in outcomes

def test_legacy_unchanged_selection_extraction():
    # selection.py 搬出后 legacy 全链路产出与搬出前一致——既有测试全绿即门
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（selection.py 搬出 + producer 分支 + _produce_v5）

- [ ] **Step 4: 运行全量回归**

Run: `.venv/bin/python -m pytest tests/test_generation_closed.py tests/test_closed_scorer.py tests/test_closed_confidence.py -v`
Expected: PASS（legacy 臂零行为变化是本任务回归门；confidence 套件消费 spec.prompt_text/Ccons 走 legacy 路径不受影响）

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/closed/selection.py \
  src/tagplatform/services/generation/closed/producer.py tests/test_generation_closed.py
git commit -m "feat(closed): producer v5 臂集成（relevance→gate→证据腿→Sf→全局选择）"
```

---

### Task 9: eval/API 接线（请求组 + meta 留痕 + prompt_version 6）

**Files:**
- Modify: `src/tagplatform/api/routers/eval.py`
- Modify: `src/tagplatform/services/eval/service.py`
- Test: `tests/test_closed_eval.py`（或 tests/test_api_eval.py，按起跑请求测试现状就近追加）

**Interfaces:**
- Produces（api/routers/eval.py）：`ClosedScorerConfigRequest(BaseModel, extra="forbid")`——`scorer: Literal["legacy", "v5"] | None = None`、`relevance_batch: int | None = Field(default=None, ge=1)`、`scorer_evi_weights: str | None = None`；`StartRunRequest` 增 `scorer: ClosedScorerConfigRequest | None = None` 字段，编排层展平进 partial（键名与 Task 4 的三个 flat 键一致）；`get_closed_config_defaults` 增同组缺省展示
- Produces（eval/service.py）：
  - 起跑 partial 透传三键
  - `prompt_version` 判定：`config.scorer == "v5"` → 6；否则无帧档 → 5；否则 `int(producer.prompt_version)`（现 service.py:490-492 处扩展，v5 优先）
  - meta 增 `scorer` 生效值组（meta_config 已带，无需另拼——确认 meta 序列化路径包含 config 即可；`config_from_meta` round-trip 已在 Task 4 测）

- [ ] **Step 1: 写失败测试**

```python
def test_start_with_scorer_v5_meta_version_6():
    # 起跑请求带 scorer={"scorer": "v5"} → mock llm 跑通（小 GT 小库 fixture），
    # meta.prompt.version == 6，meta.config.scorer.scorer == "v5"
    ...

def test_start_rejects_bad_scorer_value():
    # scorer={"scorer": "bogus"} → 422（pydantic Literal）
    ...

def test_legacy_default_meta_version_4():
    # 不带 scorer 组起跑 → prompt.version 沿用 4（无帧档 5 规则不回归）
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（按 Interfaces）

- [ ] **Step 4: 运行测试通过**

Run: `.venv/bin/python -m pytest tests/test_closed_eval.py tests/test_api_eval.py tests/test_ablation_modality.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/api/routers/eval.py src/tagplatform/services/eval/service.py tests/
git commit -m "feat(eval): scorer v5 起跑配置组与 meta 留痕（prompt_version 6）"
```

---

### Task 10: 真跑冒烟与消融准备（需用户协调端点窗口）

**Files:** 无代码改动——运行验收 + 归档。

- [ ] **Step 1: 与用户确认端点可用窗口与模型（qwen3.8-27B / glm-5.3-flash / qwen3.7-plus）**

- [ ] **Step 2: v5 臂起跑（131 片全量，并发 ≤3）**

请求带 `scorer={"scorer": "v5"}`、`input_modality="plot_dialogue"`（对齐 5047 消融臂口径，视觉腿默认关与之自洽）；其余参数与 5123 基线逐字段一致（per_dir、mult=5、cap=50、batch=5、max_tags=10、gate=0.75）。

- [ ] **Step 3: 验收清单**

- meta.prompt.version == 6、meta.config.scorer 组留痕正确
- run succeeded、0 fabricated；llm_raw 出现 relevance/desc/dialogue 三类腿行
- progress.jsonl trace：outcome 无 "unmentioned"；腿批次数 ≈ 1 relevance + 2 证据腿×过门批/片（调用量 ~393）
- 三件套指标对照 5123（P@10(θ.2) / R@10(θ.8) / NDCG@10）+ 逐片配对自举——写入 `docs/closed-eval-ablation-badcase-analysis-2026-12.md` 新增节
- 检查 leg 空回复率（llm-endpoint-empty-json 判别法：空批是否按 run 时间聚簇）

- [ ] **Step 4: 消融结论归档与 Phase 3 决策输入**

---

## 依赖顺序

Task 1/2 并行无依赖 → Task 3（用 2 无、用 1 无）→ Task 4 独立可并行 → Task 5（依赖 2/3 的 prompt 形态）→ Task 6（依赖 1/2/3/4/5）→ Task 7（依赖 6 同文件）→ Task 8（依赖 6/7）→ Task 9（依赖 4/8）→ Task 10（依赖 9，用户协调）。
