# 闭环键控契约严格化 + 帧预算 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** closed 输出契约严格化为 `{"tags": [...]}`(裸 `{}` 等异常形态落 v7 重试/任务失败),并为多模态请求加帧预算(默认 10 帧,每场景 1 张中帧,按时长降序)。

**Architecture:** 解析层(parse.py)从「三补丁容忍」翻转为「恰含 tags 键的严格校验」;mock 与测试桩对齐新形态;模板升 v3 显式声明键控契约(与 json_object 强制的对象输出对齐,客户端零改动);帧预算在 `_resolve_frame_parts` 按 settings 旋钮分三档(>0 预算 / 0 纯文本 / 负旧 v8 行为)。

**Tech Stack:** Python 3.11 + pytest(命令:`.venv/bin/python -m pytest tests/<file> -q`,repo 根目录执行);pydantic Settings。

**Spec:** docs/superpowers/specs/2026-12-12-closed-empty-retry-frame-budget-design.md(终版:键控契约)

## Global Constraints

- 分层红线:parse.py / mock.py 不得 import fastapi(设计文档 §9.4 口径)。
- 客户端零改动:`response_format=json_object` 保留,`complete()` 签名不动。
- trace / llm_raw 语义不改(批次行仍只存最终成功那份输出)。
- 嵌套层容忍保留:元素内 int 型 tag_id 自动转 str、evidences 键名别名归一——**不得**扩大严格化到嵌套层。
- producer 重试环零新增:不合规形态全部走既有 v7 通道(解析失败 → 带 CLOSED_RETRY_HINT 重调一次 → 仍失败抛 LLMParseError)。
- Mock 确定性哈希口径不变:`_closed_output` 只外包一层 `{"tags": ...}` 键,不改采样逻辑与哈希键。
- prompt_version 升 "2"→"3";新旧 run 分数不可跨组比较(meta 留痕口径)。

## Review Focus

测试未覆盖、最可能咬人的五类输入(spec 隐含):

1. 裸 `{}`(2026-12-11 端点退化实锤形态,123 次)→ 必须抛 LLMParseError 走 v7 重试 → Task 1 新测试钉死。
2. `{"tags": []}` 空选择 → 必须合法返回零判定,不重试不抛错(裁决「空选择合法」) → Task 1 新测试钉死。
3. 围栏包裹的键控输出(```json {"tags": ...}```)→ 剥围栏后接受(生产实测 Qwen 行为) → Task 1 新测试钉死。
4. `{"tags": [...]}` 之外的单键包装(selected_tags/result 等,历史 268 次)→ 拒绝 → Task 1 改写 accepts_wrapped_array 钉死。
5. 帧预算边界:场景无帧目录跳过、budget=0 纯文本、budget<0 恢复头/中/尾三帧(A/B 臂)→ Task 3 新测试钉死。

---

### Task 1: 键控契约翻转(parse 收紧 + mock/测试桩对齐)

**Files:**
- Modify: `src/tagplatform/services/generation/closed/parse.py`(`_parse_array` 重构为键控严格校验,删三个容忍补丁)
- Modify: `src/tagplatform/capabilities/llm/mock.py:197`(`_closed_output` 返回值包 `{"tags": items}`)
- Modify: `tests/test_generation_closed.py`(parse 测试输入形态 + `_ScriptedLLM`/`_BatchScriptedLLM`/`_FlakyLLM` 输出包键)
- Modify: `tests/test_closed_confidence.py:276,646`(confidence 流程复用 `parse_closed_output`——两处脚本化裸数组输出包 `{"tags": [...]}`)

**Interfaces:**
- Consumes: 既有 `parse_closed_output(content: str) -> list[dict]`、`LLMParseError`、`_validate_closed_items`(不动)。
- Produces: `parse_closed_output` 签名不变、语义收紧(合法 = dict 恰含 `"tags"` 键且值为 list);`_closed_output(text: str, run_id: str) -> dict`(返回 `{"tags": [...]}`)。Task 2 的模板文案、Task 3/4 依赖本任务的解析语义。

- [ ] **Step 1: 写失败测试 + 更新既有测试输入形态(tests/test_generation_closed.py)**

新增 `test_parse_closed_keyed_contract`:

```python
def test_parse_closed_keyed_contract():
    good = json.dumps({"tags": [
        {"tag_id": "tag_001", "applicability": 5, "evidence": _ev_dict(4, 4, 4)}]},
        ensure_ascii=False)
    items = parse_closed_output(good)
    assert items[0]["tag_id"] == "tag_001"
    # 空选择 = 合法零判定
    assert parse_closed_output('{"tags": []}') == []
    # 围栏包裹照剥
    assert parse_closed_output(f"```json\n{good}\n```")[0]["tag_id"] == "tag_001"
    # 裸 {}(2026-12-11 端点退化形态)→ 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output("{}")
    # 历史键名漂移形态 → 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output('{"selected_tags": []}')
    with pytest.raises(LLMParseError):
        parse_closed_output('{"result": []}')
    # 裸数组(旧契约形态)→ 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output("[]")
    # 多键 → 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output('{"tags": [], "reasoning": "空"}')
    # tags 值非列表 → 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output('{"tags": "x"}')
    # 单判定对象直返(历史 79 次)→ 拒绝
    with pytest.raises(LLMParseError):
        parse_closed_output(json.dumps(
            {"tag_id": "x", "applicability": 4, "evidence": _ev_dict(4, 4, 4)}))
```

更新既有测试(全部 `json.dumps([...])` → `json.dumps({"tags": [...]})` 包键):`test_parse_closed_bad_structure`(元素级坏例也包键,首例 `'{"not": "a list"}'` 保留——仍是拒绝)、`test_parse_closed_happy_path`、`test_parse_closed_strips_markdown_code_fence`、`test_parse_closed_drops_bare_string_evidence_entries`、`test_parse_closed_evidence_key_singular_alias`、`test_parse_closed_evidence_alias_stays_strict_for_non_list`、`test_parse_closed_evidences_key_alias_dict_value`、`test_parse_closed_flat_format_rejected`。
改写 `test_parse_closed_accepts_wrapped_array` → `test_parse_closed_rejects_non_tags_wrapper_keys`:断言 `{"tags": [...]}` 接受、`{"selected_tags": [...]}` / `{"result": [...]}` 抛 LLMParseError。
测试桩包键:`_ScriptedLLM.complete`(tests:676-684)`json.dumps({"tags": self._responses[dir_id]}, ensure_ascii=False)`;`_BatchScriptedLLM.complete`(tests:820)`json.dumps({"tags": items}, ensure_ascii=False)`;`test_closed_produce_parse_retry_recovers` 的 `good_text`(tests:1080)`json.dumps({"tags": good["dir_genre"]}, ensure_ascii=False)`。

- [ ] **Step 2: 跑测试确认红**

Run: `.venv/bin/python -m pytest tests/test_generation_closed.py -q`
Expected: `test_parse_closed_keyed_contract`、`test_parse_closed_rejects_non_tags_wrapper_keys` FAIL(裸 `{}`/其他键名当前被容忍);既有更新后的用例 PASS(键控形态当前被「单列表值容忍」接受)。

- [ ] **Step 3: 实现键控严格解析(parse.py)+ mock 包键**

`_parse_array` 替换为 `_parse_keyed_tags(content: str) -> list`:剥围栏(`_strip_code_fence` 保留)→ `json.loads`;非 dict、键集 ≠ `{"tags"}`、`"tags"` 值非 list → `LLMParseError`(消息含实际类型/键名);合法返回 `data["tags"]`。删除「空 dict 容忍」「单列表值容忍」「单元素直返兜底」三分支及 `required` 参数(`parse_closed_output` = `_validate_closed_items(_parse_keyed_tags(content))`)。模块 docstring 的契约段同步(键控契约 + 2026-12-11 退化实锤缘由)。
mock.py `_closed_output`:`return items` → `return {"tags": items}`,docstring 增一句「输出与键控契约对齐(v3)」。

- [ ] **Step 4: 跑测试确认绿**

Run: `.venv/bin/python -m pytest tests/test_generation_closed.py tests/test_closed_confidence.py -q`
Expected: 全 PASS(含 mock 驱动的 producer 端到端——mock 新形态被新 parse 接受;confidence 流程脚本输出包键后同样合规)。

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/generation/closed/parse.py src/tagplatform/capabilities/llm/mock.py tests/test_generation_closed.py tests/test_closed_confidence.py
git commit -m "feat(closed): 输出契约严格化为 {\"tags\": [...]}——裸 {} 与键名漂移落 v7 重试"
```

### Task 2: 模板 v3 + 重试提示 + prompt_version

**Files:**
- Modify: `src/tagplatform/capabilities/prompts/templates.py:60-76`(CLOSED_TEMPLATE_TEXT 输出契约段 + 自查段;CLOSED_RETRY_HINT 全文)
- Modify: `src/tagplatform/services/generation/closed/producer.py:196`(`prompt_version = "3"`;docstring 增 v11 增量段)
- Test: `tests/test_generation_closed.py`(新增模板钉住测试);更新 `tests/test_assemble.py:161`(2→3)、`tests/test_api_generation_runs.py:131`("2"→"3")、`tests/test_closed_eval.py:365`(2→3)

**Interfaces:**
- Consumes: Task 1 的键控解析语义(文案与解析两侧必须同改——templates.py:66 既有注释的口径)。
- Produces: CLOSED_TEMPLATE_TEXT v3(含 `{"tags": [...]}` 契约文案);`ClosedTagProducer.prompt_version == "3"`。

- [ ] **Step 1: 写失败测试(模板契约文案钉住)**

新增 `test_closed_template_tags_contract`:

```python
def test_closed_template_tags_contract():
    from tagplatform.capabilities.prompts.templates import (
        CLOSED_TEMPLATE_TEXT, CLOSED_RETRY_HINT)
    assert '只输出 JSON 对象 {"tags": [...]}' in CLOSED_TEMPLATE_TEXT
    assert '{"tags": []}' in CLOSED_TEMPLATE_TEXT  # 空选择语义
    assert '"tags"' in CLOSED_RETRY_HINT
    assert int(ClosedTagProducer.prompt_version) == 3
```

同步把三处旧断言改 3:`tests/test_assemble.py:161`、`tests/test_api_generation_runs.py:131`、`tests/test_closed_eval.py:365`。

- [ ] **Step 2: 跑测试确认红**

Run: `.venv/bin/python -m pytest tests/test_generation_closed.py tests/test_assemble.py -q`
Expected: 新测试 FAIL(模板仍是数组文案);三处旧断言相关用例 FAIL(版本仍是 2)。

- [ ] **Step 3: 改模板与提示文案,升版本**

CLOSED_TEMPLATE_TEXT 末段(templates.py:60-62)替换为(spec 定稿文案):

```
输出前自查：是否以恰含 "tags" 键的 JSON 对象 {"tags": [...]} 输出；每个
tag_id 是否原样来自候选标签清单；每条 scene_id 是否来自正文已有场景。
只输出 JSON 对象 {"tags": [...]}：tags 为选中标签的数组（元素只含上述
字段）；本批所有候选均不适用时输出 {"tags": []}。不要输出 tags 以外的
任何键名、裸数组、解释文字或 Markdown 代码块。未选中的标签不要输出。
```

CLOSED_RETRY_HINT 全文替换为:

```python
CLOSED_RETRY_HINT = (
    "\n\n上一次输出不符合契约：顶层必须输出恰含 \"tags\" 键的 JSON 对象"
    ' {"tags": [...]}——tags 为选中标签数组（每个元素含 "tag_id"（字符串）、'
    '"applicability"（1–5 整数）与 "evidence"（对象））；若本批所有候选'
    '均不适用，输出 {"tags": []}。evidence 内必须含 "content"、"scene"、'
    '"frame" 三个模态节，每节含 "evidence_strength"（1–5 整数）与'
    ' "evidences"（数组，元素含 "scene_id" 与 "evidence" 字符串）。'
    "不要用其他键名包装、不要裸数组或空对象、不要任何解释文字或 Markdown"
    " 代码块。"
)
```

producer.py:196 `prompt_version = "2"` → `"3"`,注释改「模板升 v3(输出契约键控化 {"tags": [...]})——git 即版本」;模块 docstring 增 v11 段(契约严格化 + 帧预算,引 spec 路径)。

- [ ] **Step 4: 跑测试确认绿**

Run: `.venv/bin/python -m pytest tests/test_generation_closed.py tests/test_assemble.py tests/test_closed_eval.py tests/test_api_generation_runs.py -q`
Expected: 全 PASS(含 eval meta 的 prompt.version=3 断言)。

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/capabilities/prompts/templates.py src/tagplatform/services/generation/closed/producer.py tests/test_generation_closed.py tests/test_assemble.py tests/test_api_generation_runs.py tests/test_closed_eval.py
git commit -m "feat(closed): 模板 v3 输出契约键控文案 + 重试提示同步 + prompt_version 3"
```

### Task 3: 帧预算(closed_frame_budget + _resolve_frame_parts)

**Files:**
- Modify: `src/tagplatform/settings.py:113` 附近(closed 设置块加 `closed_frame_budget: int = 10`)
- Modify: `src/tagplatform/services/generation/closed/producer.py:122-163`(`_resolve_frame_parts` 三档预算)
- Test: `tests/test_generation_closed.py`(新增 `_resolve_frame_parts` 单测);更新 `tests/test_api_generation_runs.py:707`(头/中/尾 → 中帧)

**Interfaces:**
- Consumes: `read_scene_frames`、`encode_image`、`keyframe_parts`、`get_settings`(producer.py 已 import);`GenerationSpec`(dataclass,直接构造)。
- Produces: `Settings.closed_frame_budget: int = 10`(语义:>0 = 预算;0 = 纯文本;负 = v8 旧行为);`_resolve_frame_parts(spec) -> list[dict]` 签名不变。Task 4 的 meta 留痕消费该字段。

- [ ] **Step 1: 写失败测试**

新增 `test_resolve_frame_parts_budget`(直接构造 GenerationSpec,无需 DB):

```python
def test_resolve_frame_parts_budget(tmp_path, content_fixture, monkeypatch):
    from tagplatform.services.generation.closed import producer as closed_module
    # content_fixture 场景数 >= 3 时:改写各场景时长使排序可断言
    # 帧文件按 read_scene_frames 命名规约落盘:frames/{scene_id}_frame_{n}.png
    ...
    monkeypatch.setattr(closed_module, "get_settings",
                        lambda: Settings(closed_frame_budget=2))
    parts = closed_module._resolve_frame_parts(spec)
    imgs = [p for p in parts if p["type"] == "image_url"]
    labels = [p["text"] for p in parts if p["type"] == "text"]
    assert len(imgs) == 2                      # 预算生效
    assert all("第 1/1 张" in t for t in labels)  # 每场景一帧
    # 断言命中的是时长最长的两个场景(scene_id 集合)
    # 断言每场景取的是中帧(5 帧目录 → 命中 frame_3)
```

再写两个边界用例:`budget=0` → parts == `[]`;`budget=-1` → 旧行为(单场景 5 帧 → 3 张头/中/尾、标签「第 1/3 张」);平局用例:两场景同时长 → 场景序靠前者入选(稳定排序);无帧目录场景跳过。
更新 `tests/test_api_generation_runs.py:707`:`assert seen_frames == {b"selected-3"}`(单场景 5 帧、默认预算 10 → 1 张中帧)。

- [ ] **Step 2: 跑测试确认红**

Run: `.venv/bin/python -m pytest tests/test_generation_closed.py tests/test_api_generation_runs.py -q`
Expected: 新用例 FAIL(`Settings` 无 `closed_frame_budget` 字段);`test_api_generation_runs` 帧断言 FAIL(仍是 {1,3,5} 三帧)。

- [ ] **Step 3: 实现**

settings.py closed 块加 `closed_frame_budget: int = 10`(docstring:三档语义,spec 原文)。`_resolve_frame_parts` 重构:`budget = get_settings().closed_frame_budget`;`budget == 0` 返回 `[]`;收集 `[(scene, frames)`]` 有帧场景;`budget > 0` 时按 `-(end_ms - start_ms)` 稳定排序取前 N、每场景取 `frames[len(frames) // 2]`(中帧);`budget < 0` 走原 `_pick_head_mid_tail`;编码失败 warning 与 INFO 汇总日志保留(文案加帧数与预算值)。`_pick_head_mid_tail` 保留(负值臂复用)。

- [ ] **Step 4: 跑测试确认绿**

Run: `.venv/bin/python -m pytest tests/test_generation_closed.py tests/test_api_generation_runs.py tests/test_closed_eval.py tests/test_closed_confidence.py -q`
Expected: 全 PASS(confidence 复用 `_resolve_frame_parts`,预算语义随附)。

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/settings.py src/tagplatform/services/generation/closed/producer.py tests/test_generation_closed.py tests/test_api_generation_runs.py
git commit -m "feat(closed): 帧预算 closed_frame_budget——每场景中帧按时长降序,默认 10"
```

### Task 4: eval meta 留痕 closed_frame_budget

**Files:**
- Modify: `src/tagplatform/services/eval/service.py:437`(closed_recall_mode 行后加键)
- Test: `tests/test_closed_eval.py:369`(断言行)

**Interfaces:**
- Consumes: Task 3 的 `Settings.closed_frame_budget`。
- Produces: eval run meta.json 顶层键 `"closed_frame_budget"`(配置溯源口径,同 v10 记 recall_mode)。

- [ ] **Step 1: 写失败断言**

`tests/test_closed_eval.py:369` 后加:`assert meta["closed_frame_budget"] == 10`。

- [ ] **Step 2: 跑测试确认红**

Run: `.venv/bin/python -m pytest tests/test_closed_eval.py -q`
Expected: 断言 KeyError/FAIL。

- [ ] **Step 3: 实现**

meta dict(service.py:437 `closed_recall_mode` 行后)加 `"closed_frame_budget": self.settings.closed_frame_budget,`,注释引 v10 recall_mode 留痕口径(帧预算改变 run 输入,跨 run 可比性需可辨)。

- [ ] **Step 4: 跑测试确认绿**

Run: `.venv/bin/python -m pytest tests/test_closed_eval.py -q`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/service.py tests/test_closed_eval.py
git commit -m "feat(eval): meta 留痕 closed_frame_budget(跨 run 可比性口径)"
```

---

## 收尾验证

全量回归:`.venv/bin/python -m pytest tests/ -q`(重点:test_generation_closed / test_closed_eval / test_closed_confidence / test_api_generation_runs / test_assemble / test_api_eval)。设计稿 `docs/superpowers/specs/2026-12-12-closed-empty-retry-frame-budget-design.md` 已入库,无需额外文档。
