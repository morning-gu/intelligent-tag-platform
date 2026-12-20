# 闭环评测「整库直选」对照分支实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在闭环评测里加一个 run 级开关「打标策略」；选「整库直选」时每片一次模型调用，从全部可选标签里直接选出 Top-N，产出沿用现有的落盘、报告与历史列表，可与多腿打分 run 逐片配对对比。

**Architecture:** 新模块 `closed/direct_select.py` 负责拼提示词、调用、解析重试和产出映射；`ClosedTagProducer.produce` 入口按 `ClosedRunConfig.strategy` 分派，直选不经过召回和打分。配置经起跑请求、`ClosedRunConfig`、留痕三处贯通，报告计算代码不变，只在直选 run 上加说明。前端在起跑表单加单选并置灰用不到的配置，摘要、历史、报告、漏斗四处按策略展示。另有一个只读脚本做两个 run 的配对对比。

**Tech Stack:** FastAPI + pydantic（后端）、React + antd + vitest（前端）、pytest。

**Spec:** `docs/superpowers/specs/2026-12-20-closed-direct-select-design.md`

## Global Constraints

- **兼容红线**：请求不带 `strategy`、历史留痕没有 `strategy` 键时，一律按多腿打分处理；多腿打分管线的提示词、调用次数、调用顺序、产出和 `report.json` 内容都不变，现有测试是回归门。
- **标签范围**：只取目录类型为 `dir_static` 或 `dir_dynamic` 的标签，先按 `spec.policy.dir_ids`（含子目录）限定目录范围；并且标签所在目录的适用粒度是内容级、标签未被废弃、名称不是模板占位行（与管线的内容级候选池资格一致）。
- **分数**：直选产出的 `relevance_score` 恒为 1.0，`confidence` 与 `evidence_scores` 为空。
- **输出契约**：`{"tags": [{"tag_id", "reason"}]}`，恰好 K 个元素；不合格时最多尝试 3 次，仍不合格抛 `LLMParseError`。
- **提示词**：文案逐字取自设计稿「提示词」一节，版本号 `direct-1`。
- **后端测试命令**：`PYTHONPATH=src .venv/bin/python -m pytest tests/<文件> -q`；前端：`cd frontend && npx vitest run <文件>`；前端构建验证用 `npm run build`。
- `scripts/` 下的脚本不新增 pytest 用例。
- 提交信息沿仓库风格 `type(scope): 中文摘要`，末尾带署名行 `Co-Authored-By: Claude Code <noreply@anthropic.com>`。在特性分支上执行（建议 `feat/closed-direct-select`）。

## Review Focus

1. **模型把标签名写进 tag_id**（试打 7 次调用里出现 2 次）：名称或别名唯一对应一个标签时回填 → Task 1 `test_parse_direct_output_backfills_name_and_alias`。
2. **回填有歧义**（两个标签同名或同别名）：不回填，按违规处理 → Task 1 `test_parse_direct_output_ambiguous_name_not_backfilled`。
3. **旧 run 的留痕没有 `strategy` 键**：配置重建、历史行、配置摘要三处都回落多腿打分 → Task 3 `test_strategy_resolve_validate_and_meta_roundtrip`、Task 4 `test_history_old_run_without_strategy_returns_null`、Task 7 摘要用例。
4. **可选标签不够选**（K 大于可选标签数，或标签库里没有可打分目录）：起跑时拒绝，不跑出一个全部失败的 run → Task 3 两个拒绝用例。
5. **旧报告没有 `strategy` 键**：报告页不显示说明，漏斗照常 → Task 8 `ClosedEvalReport.test.tsx` 的第二个用例。

---

### Task 1: 直选输出解析、提示词常量与 MockLLM 分支

**Files:**
- Modify: `src/tagplatform/capabilities/prompts/templates.py`（`SCORER_RETRY_HINT` 之后）
- Modify: `src/tagplatform/services/generation/closed/parse.py`（文件末尾）
- Modify: `src/tagplatform/capabilities/llm/mock.py`（`complete` 的分流链、新增 `_direct_output`）
- Test: `tests/test_closed_direct_select.py`（新建）

**Interfaces:**
- Produces（`templates`）：
  - `DIRECT_PROMPT_VERSION: str = "direct-1"`
  - `DIRECT_GOAL`、`DIRECT_STAND`、`DIRECT_FORMAT`：文案取自设计稿，各含 `{k}` 占位符；`DIRECT_FORMAT` 里 JSON 示例的花括号双写，由同一次 `.format(k=…)` 完成转义和注入
  - `DIRECT_STAND_HEADER = "# 选择标准"`、`DIRECT_CONTENT_HEADER = "# 影视内容"`
  - `DIRECT_RETRY_HEAD = "\n\n上一次输出不符合契约，违规点："`、`DIRECT_RETRY_TAIL`（含 `{k}`；两者之间拼上一次的错误消息，错误消息不经 `format`）
- Produces（`parse`）：
  - `build_name_index(tags: Iterable[tuple[str, str, Sequence[str]]]) -> dict[str, str]`：入参为 `(tag_id, 标签名, 别名)`，键为去掉首尾空白、连续空白折叠、`casefold` 后的名称或别名；一个键对应多个 tag_id 时不收录
  - `parse_direct_output(content: str, candidate_ids: Sequence[str], k: int, name_index: Mapping[str, str] | None = None) -> list[dict]`：返回 `[{"tag_id": str, "reason": str}]`，保持模型输出顺序
- Produces（`mock`）：`_direct_output(text: str, run_id: str) -> dict`

- [ ] **Step 1: 写失败测试**（新建 `tests/test_closed_direct_select.py`；`IDS` 与 `_body` 是本任务和 Task 2 共用的夹具）

```python
import json

import pytest

from tagplatform.capabilities.llm.mock import MockLLMClient
from tagplatform.capabilities.prompts.templates import (
    DIRECT_CONTENT_HEADER, DIRECT_FORMAT, DIRECT_GOAL, DIRECT_PROMPT_VERSION,
    DIRECT_STAND, DIRECT_STAND_HEADER)
from tagplatform.services.generation.closed.parse import (
    LLMParseError, build_name_index, parse_direct_output)

IDS = [str(i) for i in range(1, 13)]


def _body(ids, reason="依据"):
    """直选输出的合规体：每个 id 一个元素，reason 同文。"""
    return json.dumps(
        {"tags": [{"tag_id": i, "reason": reason} for i in ids]},
        ensure_ascii=False)


def test_parse_direct_output_keeps_model_order():
    out = parse_direct_output(_body(["3", "1", "2"]), IDS, 3)
    assert [item["tag_id"] for item in out] == ["3", "1", "2"]
    assert out[0]["reason"] == "依据"


def test_parse_direct_output_rejects_wrong_count():
    with pytest.raises(LLMParseError, match="元素数量为 2，应为 3"):
        parse_direct_output(_body(["1", "2"]), IDS, 3)


def test_parse_direct_output_reports_every_violation():
    body = json.dumps({"tags": [
        {"tag_id": "1", "reason": "a"}, {"tag_id": "1", "reason": "b"},
        {"tag_id": "zz", "reason": " "}]})
    with pytest.raises(LLMParseError) as exc:
        parse_direct_output(body, IDS, 3)
    message = str(exc.value)
    assert "tag_id 重复: '1'" in message
    assert "第 3 个元素的 tag_id 'zz' 不在标签库" in message
    assert "第 3 个元素的 reason 为空" in message


def test_parse_direct_output_backfills_name_and_alias():  # Review Focus 1
    index = build_name_index([
        ("10", "19th century", ("十九世纪",)), ("11", "Crime", ()),
        ("12", "crime fiction", ())])
    out = parse_direct_output(
        _body(["19th century", "crime", "1"]), ["1", "10", "11", "12"], 3, index)
    assert [item["tag_id"] for item in out] == ["10", "11", "1"]


def test_parse_direct_output_ambiguous_name_not_backfilled():  # Review Focus 2
    index = build_name_index([("1", "dup", ()), ("2", "dup", ())])
    with pytest.raises(LLMParseError, match="'dup' 不在标签库"):
        parse_direct_output(_body(["dup", "3", "4"]), ["1", "2", "3", "4"], 3,
                            index)


def test_parse_direct_output_accepts_int_ids_and_fence():
    raw = json.dumps({"tags": [{"tag_id": 1, "reason": "r"},
                               {"tag_id": 2, "reason": "r"},
                               {"tag_id": 3, "reason": "r"}]})
    out = parse_direct_output(f"```json\n{raw}\n```", IDS, 3)
    assert [item["tag_id"] for item in out] == ["1", "2", "3"]


def test_parse_direct_output_rejects_extra_top_level_key():
    with pytest.raises(LLMParseError):
        parse_direct_output('{"tags": [], "thought": "x"}', IDS, 3)


def test_direct_format_unescapes_braces_and_k():
    text = DIRECT_FORMAT.format(k=10)
    assert ('{"tags": [{"tag_id": "529", "reason": "一句话说明依据"}, ...]}'
            in text)
    assert "恰好包含 10 个元素" in text and "{k}" not in text
    assert DIRECT_PROMPT_VERSION == "direct-1"


def _direct_prompt(tags_block, material, k):
    """按设计稿的节序手拼直选提示词（Task 2 的组装器尚未存在）。"""
    return "\n\n".join([
        "# 目标\n" + DIRECT_GOAL.format(k=k),
        DIRECT_STAND_HEADER + "\n" + DIRECT_STAND.format(k=k),
        "# 标签列表\n" + tags_block,
        DIRECT_CONTENT_HEADER + "\n" + material,
        "# 输出要求\n" + DIRECT_FORMAT.format(k=k)])


_MATERIAL = ("- scene_001 [120000-180000] 两名人物在仓库中争执\n"
             "  台词：角色A（愤怒）：你为什么要背叛我？\n"
             "- scene_002 [200000-260000] 角色A独自在雨夜街头徘徊\n")
_BLOCK = ("- tag_id：101 标签名称：happy\n  标签描述：快乐\n"
          "- tag_id：102 标签名称：sad\n  标签描述：悲伤\n"
          "- tag_id：103 标签名称：tense\n  标签描述：紧张\n")


def test_mock_direct_output_picks_k_and_cites_scene():
    text = _direct_prompt(_BLOCK, _MATERIAL, 2)
    out = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    items = json.loads(out.content)["tags"]
    assert len(items) == 2 and {i["tag_id"] for i in items} <= {"101", "102", "103"}
    assert all("scene_00" in i["reason"] for i in items)
    assert parse_direct_output(out.content, ["101", "102", "103"], 2) == items


def test_mock_direct_output_deterministic():
    text = _direct_prompt(_BLOCK, _MATERIAL, 2)
    first = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    again = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    assert first.content == again.content


def test_mock_direct_headers_match_templates():
    """手抄节头的漂移锁（沿 _SCORER_MODALITY_LEGS 先例）。"""
    from tagplatform.capabilities.llm import mock
    assert mock._DIRECT_STAND_HEADER == DIRECT_STAND_HEADER
    assert mock._DIRECT_CONTENT_HEADER == DIRECT_CONTENT_HEADER
```

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_direct_select.py -q`
Expected: FAIL（`ImportError`：`DIRECT_*`、`build_name_index`、`parse_direct_output` 不存在）

- [ ] **Step 3: 在 `templates.py` 加 `Interfaces` 所列的 `DIRECT_*` 常量**

`DIRECT_GOAL` 与 `DIRECT_STAND` 只含 `{k}` 占位符，没有字面花括号；`DIRECT_FORMAT` 的 JSON 示例按 `SCORER_FORMAT_SCENE_REF` 的做法双写花括号。`DIRECT_RETRY_TAIL` 的文案：「请重新输出：顶层必须恰含 tags 键的 JSON 对象；tags 恰好包含 {k} 个元素，按相关程度从高到低排列；tag_id 必须是标签库中的 tag_id 且不重复；每个元素含非空 reason。只输出 JSON。」

- [ ] **Step 4: 在 `parse.py` 实现 `build_name_index` 与 `parse_direct_output`**

- 顶层解析复用 `_parse_keyed_tags`。
- 校验顺序：元素数量等于 K → 逐个元素把 `tag_id`（字符串或整数转字符串）不在候选里的用 `name_index` 回填 → 全部在候选里、不重复、`reason` 为非空字符串。
- 收集全部违规后一次抛出。消息格式与 Step 1 的断言一致：`元素数量为 {n}，应为 {k}`；`第 {i} 个元素的 tag_id '{v}' 不在标签库`（元素位置从 1 起）；`tag_id 重复: '{v}'`；`第 {i} 个元素的 reason 为空`。多条违规用「；」连接。
- 回填成功的元素数大于 0 时记一条信息日志。

- [ ] **Step 5: 在 `mock.py` 加直选分支**

- 在 `complete` 的分流链里、`_SCORER_STAND_HEADER` 判断之前加一支：文本同时含 `# 选择标准` 和 `# 标签列表` 时调用 `_direct_output`。两个新节头在 `mock.py` 里定义为字面常量 `_DIRECT_STAND_HEADER`、`_DIRECT_CONTENT_HEADER`。
- `_direct_output`：候选 tag_id 取「# 标签列表」到「# 影视内容」之间的标签行（`_CLOSED_TAG_RE`）；K 取目标段里「最能代表这部作品的 (\d+) 个标签」；按 `_hash_unit(f"direct|{run_id}|{tag_id}")` 升序取前 K 个；理由为 `mock 直选理由：{tag_id}（{scene_id}）`，场景按 `_hash_unit(f"direct_scene|{run_id}|{tag_id}")` 从 `_parse_scenes(text)` 里选，没有场景行时省略括号。

- [ ] **Step 6: 跑测试确认通过**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_direct_select.py tests/test_closed_scorer.py -q`
Expected: PASS（`test_closed_scorer.py` 确认评分腿的 mock 分流没有回归）

- [ ] **Step 7: 提交**

```bash
git add src/tagplatform/capabilities/prompts/templates.py src/tagplatform/services/generation/closed/parse.py src/tagplatform/capabilities/llm/mock.py tests/test_closed_direct_select.py
git commit -m "feat(closed): 直选输出的解析、提示词常量与 MockLLM 分支" -m "Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 2: 直选模块 `direct_select`

**Files:**
- Create: `src/tagplatform/services/generation/closed/direct_select.py`
- Modify: `src/tagplatform/services/generation/trace.py`（`TraceCandidate.recall` 类型）
- Test: `tests/test_closed_direct_select.py`（追加）

**Interfaces:**
- Consumes: Task 1 的 `DIRECT_*`、`build_name_index`、`parse_direct_output`；`scorer.relevance_material(spec)`、`scorer.extract_evidence(reason, scenes_by_id)`；`tag_block.render_multi_dir_candidate_block(dirs)`；`library.tags_in_dirs(dir_ids)`。
- Produces:
  - `eligible_tags(library, dir_ids: list[str] | None) -> list[TagDef]`
  - `direct_select(spec: GenerationSpec, cfg: ClosedRunConfig, llm, trace: ProduceTrace | None = None) -> list[ProducedTag]`
  - 模块常量 `TRACE_DIR = "direct"`

- [ ] **Step 1: 写失败测试**（追加到 `tests/test_closed_direct_select.py`）

共用夹具（写在测试文件里）：

- 替身模型用 `tests.test_closed_scorer._FlakyLLM`：按序吐出响应，`None` 表示传输失败，`requests` 记录每次收到的请求。
- 内容用 `tests.test_closed_scorer._content`（两个场景，`scene_001` 带台词）。
- `_library(only_asset_and_online=False)`：用 `tests.eval_fixture._eval_library` 构造的库，四个一级内容级目录各含一个标签——`d_static`（`dir_static`，标签 `t1`）、`d_dyn`（`dir_dynamic`，标签 `t2`）、`d_asset`（`dir_asset`，标签 `a1`）、`d_online`（`dir_online`，标签 `o1`）；参数为真时只含后两个目录。
- `_spec(library, input_modalities=None, dir_ids=None)`：带该库的 `GenerationSpec`。
- `_CFG = ClosedRunConfig(strategy="direct", max_tags=2)`。
- 测试用到的 `DIRECT_RETRY_HEAD`、`TRACE_DIR`、`eligible_tags`、`direct_select`、`ClosedRunConfig`、`ProduceTrace` 按需补导入。

```python
def test_eligible_tags_excludes_asset_and_online_dirs():
    assert [t.tag_id for t in eligible_tags(_library(), None)] == ["t1", "t2"]


def test_eligible_tags_follows_dir_scope():
    assert [t.tag_id for t in eligible_tags(_library(), ["d_dyn"])] == ["t2"]


def test_direct_select_maps_produced_tags():
    reason = "scene_001 中的争执展现反转"
    stub = _FlakyLLM([_body(["t2", "t1"], reason=reason)])
    trace = ProduceTrace()
    produced = direct_select(_spec(_library()), _CFG, stub, trace)
    assert [(p.tag_id, p.relevance_score, p.confidence) for p in produced] == [
        ("t2", 1.0, None), ("t1", 1.0, None)]
    assert produced[0].target_type == "content" and produced[0].target_id == "a1"
    assert produced[0].dir_id == "d_dyn"
    assert produced[0].applicability_reason == reason
    assert produced[0].generation_reason == reason
    assert [e.scene_id for e in produced[0].evidence] == ["scene_001"]
    prompt = stub.requests[0][0]["content"]
    assert "- tag_id：t2 标签名称：反转" in prompt
    assert "1080p" not in prompt and "金鸡奖" not in prompt
    assert (prompt.index("# 标签列表") < prompt.index("# 影视内容")
            < prompt.index("# 输出要求"))
    snapshot = trace.snapshot()
    assert {c["tag_id"]: c["outcome"] for c in snapshot["candidates"]} == {
        "t1": "kept", "t2": "kept"}
    assert all(c["recall"] is None and c["applicability"] is None
               for c in snapshot["candidates"])
    assert snapshot["batches"] == [
        {"dir_id": TRACE_DIR, "batch": 0, "n": 2, "parse_retried": False}]
    assert snapshot["max_tags"] == 2


def test_direct_select_retry_hint_names_violation():
    stub = _FlakyLLM([_body(["t2", "zz"]), _body(["t2", "t1"])])
    trace = ProduceTrace()
    direct_select(_spec(_library()), _CFG, stub, trace)
    assert len(stub.requests) == 2
    retry_prompt = stub.requests[1][0]["content"]
    assert DIRECT_RETRY_HEAD in retry_prompt
    assert "第 2 个元素的 tag_id 'zz' 不在标签库" in retry_prompt
    assert trace.snapshot()["batches"][0]["parse_retried"] is True


def test_direct_select_fails_loud_after_three_attempts():
    stub = _FlakyLLM(["坏输出", "坏输出", "坏输出"])
    with pytest.raises(LLMParseError):
        direct_select(_spec(_library()), _CFG, stub, None)
    assert len(stub.requests) == 3


def test_direct_select_transmission_failure_raises():
    stub = _FlakyLLM([None])
    with pytest.raises(RuntimeError, match="LLM 调用失败"):
        direct_select(_spec(_library()), _CFG, stub, None)
    assert len(stub.requests) == 1


def test_direct_select_zero_k_makes_no_call():
    stub = _FlakyLLM([])
    assert direct_select(
        _spec(_library()), ClosedRunConfig(strategy="direct", max_tags=0),
        stub, None) == []
    assert stub.requests == []


def test_direct_select_k_over_eligible_raises():
    with pytest.raises(ValueError, match="超过可选标签数"):
        direct_select(_spec(_library()),
                      ClosedRunConfig(strategy="direct", max_tags=3),
                      _FlakyLLM([]), None)


def test_direct_select_empty_eligible_raises():
    library = _library(only_asset_and_online=True)
    with pytest.raises(ValueError, match="候选标签为空"):
        direct_select(_spec(library), _CFG, _FlakyLLM([]), None)


def test_direct_select_dialogue_follows_input_tier():
    stub = _FlakyLLM([_body(["t1", "t2"]), _body(["t1", "t2"])])
    direct_select(_spec(_library(), frozenset({"plot"})), _CFG, stub, None)
    assert "台词：" not in stub.requests[0][0]["content"]
    direct_select(_spec(_library()), _CFG, stub, None)
    assert "台词：" in stub.requests[1][0]["content"]


def test_direct_select_with_mock_llm():
    produced = direct_select(_spec(_library()), _CFG, MockLLMClient(), None)
    assert len(produced) == 2 and {p.tag_id for p in produced} == {"t1", "t2"}
```

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_direct_select.py -q`
Expected: FAIL（`ModuleNotFoundError`：`direct_select`）

- [ ] **Step 3: 实现 `direct_select.py`，并把 `TraceCandidate.recall` 的类型改为 `float | None`**

- `eligible_tags`：`library.tags_in_dirs(dir_ids)` 里保留目录类型为 `DIR_STATIC` 或 `DIR_DYNAMIC`、适用粒度为内容级（`library.scope_of(dir_id) == SCOPE_CONTENT`）、未被废弃（`is_deprecated(tag.status)` 为假）、名称不是模板占位行（`is_placeholder(tag.tag_name)` 为假）的标签，保持库序。
- `direct_select` 的流程：
  1. 取可选标签，为空抛 `ValueError("候选标签为空，请先导入标签库")`。
  2. K 取 `max(cfg.max_tags, 0)`；K 为 0 直接返回空列表；K 大于可选标签数抛 `ValueError`，消息含「超过可选标签数」。
  3. 标签块按目录分组（首次出现的顺序），目录名和描述查 `library.directory`，缺失时用「未分类」和空串。内容文本取 `relevance_material(spec)`。
  4. `trace` 非空时：`set_max_tags(K)`，把全部可选标签登记为候选，`recall=None`、`batch=0`。
  5. 最多 3 次尝试。第 2 次起在提示词后依次拼接 `DIRECT_RETRY_HEAD`、上一次的错误消息、`DIRECT_RETRY_TAIL.format(k=K)`。传输失败抛 `RuntimeError("LLM 调用失败（整库直选）: …")`；3 次都不合格抛 `LLMParseError`，消息带末次错误。
  6. 解析成功后：`trace.note_batch(TRACE_DIR, 0, K, 是否重试, 最终成功的原始输出)`，每个选中标签 `resolve(tag_id, "kept", sf=1.0)`。
  7. 按模型输出顺序映射 `ProducedTag`：`origin="catalog"`，`relevance_score=1.0`，`confidence=None`，`evidence=extract_evidence(reason, scenes_by_id)`，`applicability_reason` 与 `generation_reason` 都是理由，`target_type="content"`，`target_id=spec.asset_id`。

- [ ] **Step 4: 跑测试确认通过**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_direct_select.py tests/test_generation_closed.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/tagplatform/services/generation/closed/direct_select.py src/tagplatform/services/generation/trace.py tests/test_closed_direct_select.py
git commit -m "feat(closed): 整库直选模块——一次调用从全部可选标签里选出 Top-N" -m "Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 3: 策略配置、起跑校验与生产器分派

**Files:**
- Modify: `src/tagplatform/services/generation/closed/run_config.py`（字段、`resolve_eval_config`、`meta_config`、`config_from_meta`，模块 docstring 的键数改 18——请求键 17→18）
- Modify: `src/tagplatform/services/generation/closed/producer.py`（`produce` 入口、类属性 `direct_prompt_version`、docstring 加 v18 增量）
- Modify: `src/tagplatform/services/eval/service.py`（`start` 的直选校验与版本号选择）
- Test: `tests/test_closed_run_config.py`、`tests/test_closed_direct_select.py`、`tests/test_closed_eval.py`

**Interfaces:**
- Consumes: Task 2 的 `direct_select`、`eligible_tags`；Task 1 的 `DIRECT_PROMPT_VERSION`。
- Produces:
  - `run_config.STRATEGY_PIPELINE = "pipeline"`、`run_config.STRATEGY_DIRECT = "direct"`、`run_config.STRATEGIES`
  - `ClosedRunConfig.strategy: str = "pipeline"`
  - `ClosedTagProducer.direct_prompt_version: str = "direct-1"`
  - `ClosedEvalService.start` 在策略为直选时的三条校验，失败抛 `EvalValidationError`

- [ ] **Step 1: 写失败测试**

`tests/test_closed_run_config.py`：把 `test_meta_config_group_keys` 的顶层键集改为 `{"recall", "ranking", "confidence", "scorer", "target_scopes", "strategy"}`，并追加：

```python
def test_strategy_resolve_validate_and_meta_roundtrip():
    """strategy 贯通：缺省与显式 None → pipeline；direct 覆盖；词表外
    ValueError；生产链回落形态恒 pipeline；meta 顶层留痕可逆映射；老留痕
    无键 → pipeline（Review Focus 3）。"""
    assert resolve_eval_config(Settings(), {}).strategy == "pipeline"
    assert resolve_eval_config(
        Settings(), {"strategy": None}).strategy == "pipeline"
    assert resolve_eval_config(
        Settings(), {"strategy": "direct"}).strategy == "direct"
    with pytest.raises(ValueError, match="strategy"):
        resolve_eval_config(Settings(), {"strategy": "nope"})
    assert from_settings(Settings()).strategy == "pipeline"
    record = meta_config(ClosedRunConfig(strategy="direct"))
    assert record["strategy"] == "direct"
    assert config_from_meta(record).strategy == "direct"
    keyless = meta_config(ClosedRunConfig(strategy="direct"))
    keyless.pop("strategy")
    assert config_from_meta(keyless).strategy == "pipeline"
```

`tests/test_closed_direct_select.py` 追加：

```python
class _NoCallEmbedder:
    def embed(self, *args, **kwargs):
        raise AssertionError("整库直选不应调用嵌入模型")


def test_producer_dispatches_direct_without_embedder():
    from tagplatform.services.generation.closed.producer import ClosedTagProducer
    spec = _spec(_library())
    spec.closed_config = _CFG
    produced = ClosedTagProducer().produce(
        spec, MockLLMClient(), _NoCallEmbedder(), trace=None)
    assert len(produced) == 2


def test_producer_direct_prompt_version():
    from tagplatform.services.generation.closed.producer import ClosedTagProducer
    assert ClosedTagProducer().direct_prompt_version == DIRECT_PROMPT_VERSION
```

`tests/test_closed_eval.py` 追加（`resolve_eval_config` 未导入则补导入）：

```python
def _direct_config(svc, **extra):
    return resolve_eval_config(svc.settings, {"strategy": "direct", **extra})


def test_start_direct_strategy_run(svc):
    """直选 run：meta 留痕 strategy 与 prompt 版本、每片产出 K 条且分数
    为 1、历史行带 strategy。"""
    run_id = svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                       config=_direct_config(svc, max_tags=2), wait=True)
    assert svc.get(run_id).status == "succeeded"
    meta = _read_meta(svc, run_id)
    assert meta["config"]["strategy"] == "direct"
    assert meta["prompt"] == {"mode": "closed", "version": "direct-1"}
    rows = _raw_rows(svc, run_id)
    assert rows and all(len(r["produced"]) == 2 for r in rows)
    assert all(p["sf"] == 1.0 for r in rows for p in r["produced"])
    assert next(r for r in svc.history()
                if r["run_id"] == run_id)["strategy"] == "direct"


def test_start_direct_rejects_confidence(svc):
    with pytest.raises(EvalValidationError, match="整库直选不支持置信度计算"):
        svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                  config=_direct_config(svc, enabled=True, max_tags=2))


def test_start_direct_rejects_k_over_eligible(svc):  # Review Focus 4
    with pytest.raises(EvalValidationError, match="超过可选标签数"):
        svc.start("emotion", {"mode": "all"}, library=_eval_library(),
                  config=_direct_config(svc))


def test_start_direct_rejects_library_without_scoring_dirs(svc):  # Review Focus 4
    dirs = [dict(_EVAL_DIRS[0], dir_type="dir_asset")]
    with pytest.raises(EvalValidationError, match="整库直选没有可选标签"):
        svc.start("emotion", {"mode": "all"},
                  library=_eval_library(dirs=dirs),
                  config=_direct_config(svc, max_tags=2))
```

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_run_config.py tests/test_closed_direct_select.py tests/test_closed_eval.py -q`
Expected: FAIL（`strategy` 相关断言失败）

- [ ] **Step 3: `run_config.py` 加 `strategy`**

- 三个常量与字段 `strategy: str = STRATEGY_PIPELINE` 放在字段列表末尾。
- `resolve_eval_config`：`strategy=pick("strategy", STRATEGY_PIPELINE)`，取值不在 `STRATEGIES` 里抛 `ValueError("strategy 需为 pipeline 或 direct，当前: …")`。`from_settings` 不设置该字段。
- `meta_config` 顶层加 `"strategy": config.strategy`；`config_from_meta` 取 `recorded.get("strategy", STRATEGY_PIPELINE)`。

- [ ] **Step 4: `producer.py` 加分派**

`produce` 在确认标签库就绪、取到 `cfg` 之后立刻判断：`cfg.strategy == STRATEGY_DIRECT` 时 `return direct_select(spec, cfg, llm, trace)`。判断点在生成式召回和向量召回之前。类属性 `direct_prompt_version = DIRECT_PROMPT_VERSION`。

- [ ] **Step 5: `service.py` 的 `start` 加直选校验与版本号**

- 在「标签库与 gt 零交集」校验之后，策略为直选时依次检查，失败抛 `EvalValidationError`：
  - `len(eligible_tags(library, None)) == 0` → 「整库直选没有可选标签：标签库里没有 dir_static 或 dir_dynamic 目录的标签」
  - `config.max_tags > 可选标签数` → 消息含「超过可选标签数」
  - `config.confidence_enabled` → 「整库直选不支持置信度计算，请关闭后重试」
- `prompt_version` 的取值：直选取 `context.producer.direct_prompt_version`，多腿打分保持 `int(context.producer.prompt_version)`。

- [ ] **Step 6: 跑测试确认通过**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_run_config.py tests/test_closed_direct_select.py tests/test_closed_eval.py tests/test_generation_closed.py -q`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
git add src/tagplatform/services/generation/closed/run_config.py src/tagplatform/services/generation/closed/producer.py src/tagplatform/services/eval/service.py tests/test_closed_run_config.py tests/test_closed_direct_select.py tests/test_closed_eval.py
git commit -m "feat(closed): 打标策略配置、直选起跑校验与生产器分派" -m "Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 4: 接口贯通与端到端

**Files:**
- Modify: `src/tagplatform/api/routers/eval.py`（`StartRunRequest`、`start_run`）
- Modify: `src/tagplatform/orchestration/eval.py`（`create_eval_run`、`ClosedConfigDefaultsOut`、`RunSummaryOut`、`get_closed_config_defaults`）
- Modify: `src/tagplatform/services/eval/service.py`（`history()` 的行）
- Test: `tests/test_api_eval.py`

**Interfaces:**
- Consumes: Task 3 的 `resolve_eval_config` 对 `strategy` 键的解析。
- Produces:
  - `POST /api/v1/eval/closed/runs` 请求体顶层字段 `strategy`，取值 `pipeline` 或 `direct`，可省略
  - `GET /config-defaults` 返回体新增 `strategy`
  - `GET /runs` 每行新增 `strategy`，旧 run 为 `null`

- [ ] **Step 1: 写失败测试**

先改两处既有断言：`test_config_defaults_endpoint` 的键集加 `"strategy"` 并断言 `body["strategy"] == "pipeline"`；`test_start_run_with_config_groups` 的顶层键集加 `"strategy"`。然后追加：

```python
def test_start_run_strategy_direct_end_to_end(client):
    _seed_dataset_and_library(client)
    r = _start_run(client, strategy="direct", ranking={"max_tags": 2})
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    assert _await_report(client, run_id).json()["sample_accounting"]["ok"] == 2
    rows = client.get(f"{_BASE}/runs/{run_id}/movies").json()["rows"]
    assert len(rows) == 2 and all(row["n_produced"] == 2 for row in rows)
    history = client.get(f"{_BASE}/runs").json()
    assert next(h for h in history if h["run_id"] == run_id)["strategy"] == "direct"
    config = client.get(f"{_BASE}/runs/{run_id}/config").json()["config"]
    assert config["strategy"] == "direct"


def test_start_run_default_strategy_pipeline(client):
    """不带 strategy 的请求按多腿打分处理（Review Focus 3）。"""
    _seed_dataset_and_library(client)
    run_id = _start_run(client).json()["run_id"]
    assert _await_terminal(client, run_id)["status"] == "succeeded"
    history = client.get(f"{_BASE}/runs").json()
    assert next(h for h in history
                if h["run_id"] == run_id)["strategy"] == "pipeline"


def test_history_old_run_without_strategy_returns_null(client):
    """本字段引入前落盘的 meta：历史行 strategy 为 null（Review Focus 3）。"""
    _seed_dataset_and_library(client)
    out = Path(client.app.state.settings.eval_output_root)
    old = out / "run-old-no-strategy"
    old.mkdir(parents=True)
    (old / "meta.json").write_text(json.dumps({
        "run_id": "run-old-no-strategy", "status": "succeeded", "done": 2,
        "total": 2, "dataset": {"id": "emotion"}}), encoding="utf-8")
    history = client.get(f"{_BASE}/runs").json()
    assert next(h for h in history
                if h["run_id"] == "run-old-no-strategy")["strategy"] is None


def test_start_run_strategy_rejections(client):
    """词表外的值 422；直选加置信度计算、直选数量超过可选标签数都是 400。"""
    _seed_dataset_and_library(client)
    assert _start_run(client, strategy="nope").status_code == 422
    r = _start_run(client, strategy="direct", ranking={"max_tags": 2},
                   confidence={"enabled": True})
    assert r.status_code == 400 and "整库直选不支持置信度计算" in r.text
    r = _start_run(client, strategy="direct")
    assert r.status_code == 400 and "超过可选标签数" in r.text
```

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -q -k "strategy or config_defaults or config_groups"`
Expected: FAIL

- [ ] **Step 3: 实现接口改动**

- `StartRunRequest` 加 `strategy: Literal["pipeline", "direct"] | None = None`；`start_run` 把 `payload.strategy` 传给 `create_eval_run` 的新参数 `strategy`，后者写入 `partial["strategy"]`。
- `ClosedConfigDefaultsOut` 加 `strategy: str`，`get_closed_config_defaults` 填 `config.strategy`。
- `RunSummaryOut` 加 `strategy: str | None = None`；`history()` 每行加 `"strategy"`，取 `meta["config"]["strategy"]`，`config` 不是字典时为 `None`。

- [ ] **Step 4: 跑测试确认通过**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/tagplatform/api/routers/eval.py src/tagplatform/orchestration/eval.py src/tagplatform/services/eval/service.py tests/test_api_eval.py
git commit -m "feat(eval): 起跑请求、缺省值与历史行贯通打标策略" -m "Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 5: 报告的直选说明

**Files:**
- Modify: `src/tagplatform/services/eval/report.py`（`assemble_report`、`render_report_md`）
- Test: `tests/test_closed_eval.py`

**Interfaces:**
- Produces: 直选 run 的 `report.json` 顶层键 `strategy: "direct"`（多腿打分 run 和旧 run 没有这个键）；`report.md` 标题下的说明行；`report.md` 口径一栏里的「v」前缀只加在整数版本的 prompt 版本前

- [ ] **Step 1: 写失败测试**

```python
def test_report_direct_strategy_note():
    """直选 run 的报告带 strategy 键与说明行；多腿打分 run 与无 config 的
    老 run 都没有（管线报告内容不变）。"""
    results = [_movie("m1", [_prow("t1", 1.0), _prow("t2", 1.0)])]
    direct = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                             meta=_meta(config={"strategy": "direct"}))
    assert direct["strategy"] == "direct"
    md = render_report_md(direct)
    assert "整库直选 run" in md and "nDCG 与 Spearman" in md
    for meta in (_meta(config={"strategy": "pipeline"}), _meta()):
        report = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                                 meta=meta)
        assert "strategy" not in report
        assert "整库直选" not in render_report_md(report)


def test_report_md_prompt_version_prefix():
    """口径一栏的 prompt 版本：整数前面带「v」（v7），字符串原样显示
    （direct-1，不出现 vdirect-1）。"""
    results = [_movie("m1", [_prow("t1", 0.9)])]
    direct = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                             meta=_meta(prompt={"version": "direct-1"}))
    md = render_report_md(direct)
    assert "prompt direct-1" in md and "vdirect-1" not in md
    pipeline = assemble_report(results, _GT2, _UNIVERSE, (0.5,), (5,),
                               meta=_meta(prompt={"version": 7}))
    assert "prompt v7" in render_report_md(pipeline)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py::test_report_direct_strategy_note tests/test_closed_eval.py::test_report_md_prompt_version_prefix -q`
Expected: FAIL（第一个用例 `KeyError: 'strategy'`；第二个用例出现「vdirect-1」）

- [ ] **Step 3: 实现**

- `assemble_report`：`meta["config"]` 是字典且 `strategy` 为 `"direct"` 时，在返回的字典里加 `"strategy": "direct"`。
- `render_report_md`：`report.get("strategy") == "direct"` 时，在 `warning` 行之后加一行 `> ℹ …`，文案为「整库直选 run：产出标签分数相同（均为 1），落盘顺序为标签 ID 顺序；nDCG 与 Spearman 两栏不反映模型给出的排序，P、R 各表不受影响。」
- `render_report_md` 的口径一栏：prompt 版本是整数时前面加「v」，是字符串时原样显示。

- [ ] **Step 4: 跑测试确认通过**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py tests/test_movie_breakdown.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/tagplatform/services/eval/report.py tests/test_closed_eval.py
git commit -m "feat(eval): 直选 run 的报告说明——nDCG 与 Spearman 不反映模型排序" -m "Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 6: 前端类型与起跑表单

**Files:**
- Modify: `frontend/src/api/eval.ts`
- Modify: `frontend/src/shared/labels.ts`
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx`
- Test: `frontend/src/pages/closed-eval/ClosedEval.test.tsx`

**Interfaces:**
- Produces:
  - `ClosedStrategy = 'pipeline' | 'direct'`（`api/eval.ts` 导出）
  - `StartRunRequest.strategy?: ClosedStrategy`、`ClosedConfigDefaults.strategy: ClosedStrategy`、`RunSummary.strategy?: ClosedStrategy | null`、`RunConfigGroups.strategy?: ClosedStrategy | null`、`ClosedEvalReport.strategy?: 'direct'`
  - `STRATEGY_LABELS: Record<string, string>`（`shared/labels.ts`：`pipeline` → 「多腿打分」，`direct` → 「整库直选」）
  - `DIRECT_RUN_FUNNEL_NOTE`、`DIRECT_RUN_REPORT_NOTE`（`shared/labels.ts`，文案取自设计稿「前端」与「报告」两节）
  - 表单字段 `strategy`，请求体恒带 `strategy`

- [ ] **Step 1: 写失败测试**（`ClosedEval.test.tsx` 追加；`ClosedConfigDefaults` 夹具补 `strategy: 'pipeline'`；既有严格比较起跑载荷的用例，期望对象补 `strategy: 'pipeline'`）

```ts
it('起跑：载荷恒带 strategy，默认多腿打分', async () => {
  mockIdleApis()
  mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
  mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
  render(<ClosedEval />)
  await screen.findByText('2026-11-19 10:00:00')
  await selectDataset('genome-scores')
  await fillStartPaths()
  fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))
  await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
  expect(mockedStartRun.mock.calls.at(-1)![0].strategy).toBe('pipeline')
})

it('起跑：选整库直选后载荷 strategy 为 direct，用不到的配置置灰，输入档位与全局输出上限仍可编辑；切回多腿打分后恢复', async () => {
  mockIdleApis()
  mockedStartRun.mockResolvedValue({ run_id: 'run-20261120-120000-xy90' })
  mockedGetRun.mockResolvedValue(SUCCEEDED_STATUS)
  render(<ClosedEval />)
  await screen.findByText('2026-11-19 10:00:00')
  await selectDataset('genome-scores')
  await fillStartPaths()
  fireEvent.click(screen.getByRole('radio', { name: '整库直选' }))
  await expandConfigPanel('评分与排序配置')
  expect(screen.getByLabelText('相关性批大小')).toBeDisabled()
  expect(screen.getByLabelText('帧预算')).toBeDisabled()
  expect(screen.getByLabelText('全局输出上限')).not.toBeDisabled()
  expect(screen.getByRole('radio', { name: '剧情+台词' })).not.toBeDisabled()
  expect(screen.getByRole('checkbox', { name: '全片' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: /起\s*跑/ }))
  await waitFor(() => expect(mockedStartRun).toHaveBeenCalledTimes(1))
  expect(mockedStartRun.mock.calls.at(-1)![0].strategy).toBe('direct')

  fireEvent.click(screen.getByRole('radio', { name: '多腿打分' }))
  expect(screen.getByLabelText('相关性批大小')).not.toBeDisabled()
  expect(screen.getByRole('checkbox', { name: '全片' })).not.toBeDisabled()
})
```

追加一条用例（沿上面两个用例的步骤打开表单、选中「整库直选」）：

```ts
it('起跑：切到整库直选时置信度计算自动关闭；直选的提示文案只在选中直选时显示', async () => {
  // 先展开「置信度计算配置」并打开「启用置信度计算」，再选「整库直选」
  expect(screen.getByRole('switch', { name: '启用置信度计算' })).toBeDisabled()
  expect(screen.getByRole('switch', { name: '启用置信度计算' })).not.toBeChecked()
  expect(screen.getByText(/每部片一次调用，输入内容文本和全部可选标签/)).toBeInTheDocument()
  // 起跑载荷里 confidence.enabled 为 false
  expect(mockedStartRun.mock.calls.at(-1)![0].confidence?.enabled).toBe(false)
  // 选「多腿打分」后提示文案消失
  fireEvent.click(screen.getByRole('radio', { name: '多腿打分' }))
  expect(screen.queryByText(/每部片一次调用，输入内容文本和全部可选标签/)).not.toBeInTheDocument()
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npx vitest run src/pages/closed-eval/ClosedEval.test.tsx`
Expected: FAIL（找不到「整库直选」单选项；载荷没有 `strategy`）

- [ ] **Step 3: 加类型与文案常量**

按 Interfaces 所列修改 `api/eval.ts` 与 `shared/labels.ts`。

- [ ] **Step 4: 改起跑表单**

- `EvalFormValues` 加 `strategy: ClosedStrategy`。
- 在「打标粒度」上方加 `Form.Item`：`name="strategy"`、`label="打标策略"`、`initialValue="pipeline"`，内含 `Radio.Group`（`aria-label="打标策略"`，选项「多腿打分」「整库直选」）。「整库直选」选项的提示文案：「每部片一次调用，输入内容文本和全部可选标签，直接选出 Top-N；不做召回与打分，产出分数均为 1；只使用文本，不使用关键帧」。
- 用 `Form.useWatch('strategy', createForm)` 得到当前策略，等于 `direct` 时这些字段置灰：打标粒度、整个「召回配置」面板、「评分与排序配置」里的相关性批大小、帧预算、评分臂证据权重、筛选阈值、Sf 权重、门控阈值、置信度计算的全部字段。置灰字段的值仍随请求发送。
- 策略切换为 `direct` 时，把「启用置信度计算」置为关闭（`createForm.setFieldValue('confEnabled', false)`）：直选不支持置信度计算，置灰的开关又无法操作，不自动关闭会让用户被起跑错误卡住。「整库直选」的提示文案只在选中它时显示。
- `handleStart` 的请求体加 `strategy: values.strategy`。

- [ ] **Step 5: 跑测试确认通过**

Run: `cd frontend && npx vitest run src/pages/closed-eval/ClosedEval.test.tsx`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add frontend/src/api/eval.ts frontend/src/shared/labels.ts frontend/src/pages/closed-eval/ClosedEval.tsx frontend/src/pages/closed-eval/ClosedEval.test.tsx
git commit -m "feat(eval-ui): 起跑表单加打标策略单选，直选时置灰用不到的配置" -m "Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 7: 配置摘要行与历史标签

**Files:**
- Modify: `frontend/src/components/RunConfigSummary.tsx`
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx`（历史表 run id 列）
- Test: `frontend/src/components/RunConfigSummary.test.tsx`、`frontend/src/pages/closed-eval/ClosedEval.test.tsx`

**Interfaces:**
- Consumes: Task 6 的 `STRATEGY_LABELS`、`RunSummary.strategy`、`RunConfigGroups.strategy`。

- [ ] **Step 1: 写失败测试**

`RunConfigSummary.test.tsx` 追加（`rowOf` 与 `expandSummary` 是该文件里已有的辅助函数）：

```ts
it('打标策略行：留痕 direct 显示「整库直选」，留痕 pipeline 与缺键的旧 run 都显示「多腿打分」', async () => {
  const cases: [RunConfigGroups, string][] = [
    [{ ...CONFIG, strategy: 'direct' }, '整库直选'],
    [{ ...CONFIG, strategy: 'pipeline' }, '多腿打分'],
    [{ ...CONFIG }, '多腿打分'],
  ]
  for (const [config, expected] of cases) {
    mockedGetRunConfig.mockResolvedValue({ config, input_modality: null })
    const { unmount } = render(<RunConfigSummary runId={RUN_ID} />)
    await waitFor(() => expect(mockedGetRunConfig).toHaveBeenCalled())
    expandSummary()
    expect(await within(rowOf('打标策略')).findByText(expected)).toBeInTheDocument()
    unmount()
  }
})
```

`ClosedEval.test.tsx` 追加：

```ts
it('历史表：直选 run 的状态标签旁显示「直选」标签，多腿打分 run 没有', async () => {
  mockIdleApis()
  mockedListRuns.mockResolvedValue([
    { ...RUNS_HISTORY[0], run_id: 'run-direct', strategy: 'direct' },
    { ...RUNS_HISTORY[0], run_id: 'run-pipeline', strategy: 'pipeline' },
  ])
  render(<ClosedEval />)
  await screen.findAllByText('2026-11-19 10:00:00')
  // 历史表没有 run id 列，run id 只出现在行的 data-row-key 上
  const directRow = document.querySelector('tr[data-row-key="run-direct"]')!
  const pipelineRow = document.querySelector('tr[data-row-key="run-pipeline"]')!
  expect(within(directRow).getByText('直选')).toBeInTheDocument()
  expect(within(pipelineRow).queryByText('直选')).not.toBeInTheDocument()
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npx vitest run src/components/RunConfigSummary.test.tsx src/pages/closed-eval/ClosedEval.test.tsx`
Expected: FAIL

- [ ] **Step 3: 实现**

- `RunConfigSummary`：在「输入档位」行之后加一行，label「打标策略」，值为 `STRATEGY_LABELS[config.strategy ?? 'pipeline']`，词表外的值原样显示。留痕没有这个键的旧 run 也显示这一行。
- 历史表的状态列：`strategy === 'direct'` 时在状态标签后渲染 `<Tag>直选</Tag>`。历史表没有 run id 列，所以标签放在状态列；不新增列，多腿打分 run 的行不变。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd frontend && npx vitest run src/components/RunConfigSummary.test.tsx src/pages/closed-eval/ClosedEval.test.tsx`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add frontend/src/components/RunConfigSummary.tsx frontend/src/components/RunConfigSummary.test.tsx frontend/src/pages/closed-eval/ClosedEval.tsx frontend/src/pages/closed-eval/ClosedEval.test.tsx
git commit -m "feat(eval-ui): 配置摘要与历史列表标出整库直选 run" -m "Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 8: 报告说明与漏斗替换

**Files:**
- Modify: `frontend/src/components/ClosedEvalReport.tsx`
- Modify: `frontend/src/components/ClosedEvalMovieTable.tsx`（新参数 `direct`）
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx`（打开进度明细时记录策略并传参）
- Test: `frontend/src/components/ClosedEvalReport.test.tsx`、`frontend/src/components/ClosedEvalMovieTable.test.tsx`、`frontend/src/pages/closed-eval/ClosedEval.test.tsx`

**Interfaces:**
- Consumes: Task 6 的 `DIRECT_RUN_FUNNEL_NOTE`、`DIRECT_RUN_REPORT_NOTE`、`ClosedEvalReport.strategy`。
- Produces: `ClosedEvalMovieTable` 的新参数 `direct?: boolean`。

- [ ] **Step 1: 写失败测试**

`ClosedEvalReport.test.tsx` 追加（`REPORT`、`RUN_ID`、`funnelRows()`、`mockedGetRunMovies`、`mockedMovieTable` 是该文件里已有的夹具和辅助函数）：

```ts
const MOVIES = { theta1: 0.2, theta2: 0.8, k: 10, n: 3,
  thetas: [0.2, 0.5, 0.8], ks: [10, 15, 20], ns: [1, 2, 3], rows: funnelRows() }

it('直选报告：顶部显示说明，整体漏斗区块换成说明文字，影片明细表收到 direct', async () => {
  mockedGetRunMovies.mockResolvedValue(MOVIES)
  render(<ClosedEvalReport report={{ ...REPORT, strategy: 'direct' }} runId={RUN_ID} />)
  expect(await screen.findByText(/nDCG 与 Spearman 两栏不反映模型给出的排序/)).toBeInTheDocument()
  expect(screen.getByTestId('report-funnel-direct')).toHaveTextContent('整库直选 run')
  expect(mockedMovieTable.mock.calls.at(-1)![0].direct).toBe(true)
  expect(mockedGetRunMovies).not.toHaveBeenCalled()
})

it('旧报告没有 strategy 键：不显示说明，整体漏斗照常', async () => {
  mockedGetRunMovies.mockResolvedValue(MOVIES)
  render(<ClosedEvalReport report={REPORT} runId={RUN_ID} />)
  await waitFor(() => expect(mockedGetRunMovies).toHaveBeenCalled())
  expect(screen.queryByText(/nDCG 与 Spearman 两栏/)).not.toBeInTheDocument()
  expect(mockedMovieTable.mock.calls.at(-1)![0].direct).toBe(false)
})
```

`ClosedEvalMovieTable.test.tsx` 追加（`openDrawerFor` 与 `openTraceTab` 是该文件里已有的辅助函数）：

```ts
it('direct：整体漏斗块换成说明文字，不渲染漏斗计数', async () => {
  render(<ClosedEvalMovieTable runId={RUN_ID} direct />)
  expect(await screen.findByTestId('run-funnel-direct')).toHaveTextContent('整库直选 run')
  expect(screen.queryByTestId('run-funnel')).not.toBeInTheDocument()
})

it('direct：诊断抽屉的管线漏斗条形图换成说明文字，只保留批次信息，踪迹表照常显示', async () => {
  mockedGetRunMovieDetail.mockResolvedValue(DETAIL)
  render(<ClosedEvalMovieTable runId={RUN_ID} showOverallFunnel={false} direct />)
  await screen.findByText('tt0000001')
  openDrawerFor('tt0000001')
  await openTraceTab()
  expect(await screen.findByTestId('detail-funnel-direct')).toHaveTextContent(/批次/)
  expect(screen.queryByTestId('detail-funnel')).not.toBeInTheDocument()
  expect(screen.getByTestId('detail-trace')).toBeInTheDocument()
})
```

`ClosedEval.test.tsx` 追加（`lastTableProps` 的返回类型加上 `direct?: boolean`）：

```ts
it('进度明细：直选 run 传给明细表 direct=true，多腿打分 run 不传', async () => {
  mockIdleApis()
  mockedListRuns.mockResolvedValue([{ ...RUNNING_SUMMARY, strategy: 'direct' }])
  mockedGetRun.mockResolvedValue(RUNNING_STATUS)
  render(<ClosedEval />)
  const card = (await screen.findByText('进行中：run-20261120-120000-xy90')).closest('section')!
  fireEvent.click(within(card).getByRole('button', { name: /查看进度明细/ }))
  await waitFor(() => expect(lastTableProps().direct).toBe(true))

  mockActiveRunApis()
  render(<ClosedEval />)
  const pipelineCard = (await screen.findByText('进行中：run-20261120-120000-xy90')).closest('section')!
  fireEvent.click(within(pipelineCard).getByRole('button', { name: /查看进度明细/ }))
  await waitFor(() => expect(lastTableProps().direct).toBeFalsy())
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npx vitest run src/components/ClosedEvalReport.test.tsx src/components/ClosedEvalMovieTable.test.tsx src/pages/closed-eval/ClosedEval.test.tsx`
Expected: FAIL

- [ ] **Step 3: 实现**

- `ClosedEvalReport`：`report.strategy === 'direct'` 时，在 `warning` 行之后显示 `DIRECT_RUN_REPORT_NOTE`（`Alert`，`type="info"`）；整体漏斗区块不渲染 `OverallFunnel`，改为显示 `DIRECT_RUN_FUNNEL_NOTE`（`data-testid="report-funnel-direct"`）；传给 `ClosedEvalMovieTable` 的 `direct` 为 `report.strategy === 'direct'`。
- `ClosedEvalMovieTable` 加参数 `direct?: boolean`：
  - `direct` 为真时，整体漏斗区块改为显示 `DIRECT_RUN_FUNNEL_NOTE`（`data-testid="run-funnel-direct"`）。
  - 抽屉「管线追踪」页签里，`direct` 为真时不渲染 `FunnelBar`，改为显示同一句说明，下面只留「批次 N（解析重试 M）」（`data-testid="detail-funnel-direct"`）。
  - 踪迹表不变。
- `ClosedEval.tsx`：`liveRun` 状态增加可选的 `strategy`。起跑成功后把 `{run_id → values.strategy}` 记进一个 `useRef` 里的映射；`openLive` 收到的策略取历史列表对应行的 `strategy`，没有这一行时取该映射。进入进度明细时把 `direct = strategy === 'direct'` 传给 `ClosedEvalMovieTable`。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd frontend && npx vitest run src/components/ClosedEvalReport.test.tsx src/components/ClosedEvalMovieTable.test.tsx src/pages/closed-eval/ClosedEval.test.tsx`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add frontend/src/components/ClosedEvalReport.tsx frontend/src/components/ClosedEvalMovieTable.tsx frontend/src/pages/closed-eval/ClosedEval.tsx frontend/src/components/ClosedEvalReport.test.tsx frontend/src/components/ClosedEvalMovieTable.test.tsx frontend/src/pages/closed-eval/ClosedEval.test.tsx
git commit -m "feat(eval-ui): 直选 run 的报告说明，漏斗区块替换为说明文字" -m "Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 9: 配对对比脚本

**Files:**
- Modify: `src/tagplatform/services/eval/closed_ranking.py`（新增 `per_movie_metrics`）
- Create: `scripts/eval_closed_compare.py`
- Test: `tests/test_eval_closed_ranking.py`

**Interfaces:**
- Produces: `per_movie_metrics(ranked: tuple[str, ...], relevance: dict[str, float]) -> dict[str, float | None]`，键为 `"P@10(θ.2)"`、`"R@10(θ.8)"`、`"P@10(N=3)"`、`"R@10(N=3)"`、`"nDCG@10"`；K、θ、N 取 `closed_ranking` 的缺省常量。
- Produces: `scripts/eval_closed_compare.py <run_a> <run_b> [--root <目录>] [--resamples N]`

- [ ] **Step 1: 写失败测试**（`tests/test_eval_closed_ranking.py` 追加）

```python
def test_per_movie_metrics_values_and_empty_strong_set():
    relevance = {"a": 0.9, "b": 0.85, "c": 0.3, "d": 0.1}
    metrics = per_movie_metrics(("a", "x", "c"), relevance)
    assert metrics["P@10(θ.2)"] == pytest.approx(2 / 10)
    assert metrics["R@10(θ.8)"] == pytest.approx(1 / 2)
    assert metrics["P@10(N=3)"] == pytest.approx(2 / 10)
    assert metrics["R@10(N=3)"] == pytest.approx(2 / 4)
    assert metrics["nDCG@10"] == ndcg_at_k(("a", "x", "c"), relevance, 10)
    # θ.8 下没有强标签的影片：强端召回无定义，记 None 而不是 0
    assert per_movie_metrics(("a",), {"a": 0.3})["R@10(θ.8)"] is None
```

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_eval_closed_ranking.py -q`
Expected: FAIL（`ImportError`：`per_movie_metrics`）

- [ ] **Step 3: 实现 `per_movie_metrics`**

按 `evaluate_closed` 里的同一口径逐片计算；θ 相关集为空时该 θ 的指标记 `None`（与网格里把这类影片剔出平均的口径一致）。

- [ ] **Step 4: 写脚本 `scripts/eval_closed_compare.py`**

- 沿 `scripts/rescore_websearch_runs.py` 的写法：`ROOT` 取仓库根，`sys.path` 加 `ROOT / "src"`。run 目录的默认根为 `ROOT / "data/outputs/eval/closed"`，可用 `--root` 覆盖。
- 两个 run 各读 `meta.json` 和 `raw_results.json`。gt 指纹（`meta["dataset"]["gt_sha8"`）或标签库指纹（`meta["library"]["xlsx_md5"`）不一致时打印警告，不中止。
- 只取两个 run 都成功的影片。每片的排序列表与相关度表的构造方式与 `assemble_report` 相同：产出行只留 `meta["tag_universe"]` 里的标签，按 `(-sf, tag_id)` 排序；相关度取该行 `gt` 里落在同一范围的标签。
- 每项指标在两个 run 都有值的影片上调用 `ablation.paired_bootstrap(a, b, n_resamples=…)`，差值方向固定为「第一个 run 减第二个 run」。
- 输出：表头（两个 run 的 id、策略、模型、共同成功影片数、警告）；每项指标一行：名称、两个 run 的均值、平均差、95% 置信区间、p 值、参与影片数。

- [ ] **Step 5: 跑单元测试，并在两个现有 run 上试跑脚本**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_eval_closed_ranking.py -q`
Expected: PASS

Run: `PYTHONPATH=src .venv/bin/python scripts/eval_closed_compare.py run-20261219-122205-0603 run-20261220-015235-12a0`
Expected: 打印 5 行指标，每行参与影片数为 130（12a0 成功 130 片）。差值（第一个 run 减第二个 run，保留三位小数）为：P@10(θ.2) +0.002、R@10(θ.8) +0.014、P@10(N=3) +0.012、R@10(N=3) +0.004、nDCG@10 −0.002。这两个 run 的 gt 指纹和标签库指纹相同，不出现警告。

- [ ] **Step 6: 提交**

```bash
git add src/tagplatform/services/eval/closed_ranking.py scripts/eval_closed_compare.py tests/test_eval_closed_ranking.py
git commit -m "feat(eval): 两个闭环 run 的逐片配对对比脚本" -m "Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## 收尾

- [ ] **Step 1: 后端全量测试**

Run: `PYTHONPATH=src .venv/bin/python -m pytest -q`
Expected: 全部通过，失败数为 0。

- [ ] **Step 2: 前端测试与构建**

Run: `cd frontend && npx vitest run && npm run build`
Expected: 测试全部通过；构建成功（`tsc -b && vite build`）。

- [ ] **Step 3: 真实端点冒烟**（需要端点可用，由用户决定何时执行）

部署后从页面的起跑表单选「整库直选」、影片集选预设 30 片，起一个 run。跑完后用对比脚本与 `run-20261219-122205-0603` 比较共同成功的影片。

- [ ] **Step 4: 设计文档与实施计划随分支一起提交**

```bash
git add docs/superpowers/specs/2026-12-20-closed-direct-select-design.md docs/superpowers/plans/2026-12-20-closed-direct-select.md
git commit -m "docs: 闭环评测整库直选对照分支的设计与实施计划" -m "Co-Authored-By: Claude Code <noreply@anthropic.com>"
```
