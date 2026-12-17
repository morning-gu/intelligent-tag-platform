# 联网标签 v6 流程实现计划（关键字检索 + 引用取证 + 联网评测重构）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现设计文档：新增联网打标流程 v6（关键字检索 → 带资料引用的标签归纳 → 按引用还原证据），泛化值标签带 `tag_id` 落库，联网评测改为按目录出指标并重构为四级页面。

**Architecture:** `WebSearchProducer.produce` 按策略字段在 v5（现有代码不动）与 v6 之间分支；v6 的 prompt、解析校验放在 `services/generation/websearch/` 内的新函数里。泛化值行复用 `catalog` 形态并新增 `ProducedTag.tag_type` 标识，入库写 `candidate_name`，唯一索引用增量迁移删除。评测数据集改为 `gt/` 下的新格式真值文件，运行器结果行改为按目录分组，报告按目录算指标并带漏斗；前端评测页拆成列表、总体详情、单片列表、单片抽屉四块。

**Tech Stack:** Python / FastAPI / pydantic / SQLAlchemy / alembic / pytest（后端）；React / antd / vitest（前端）。

**Spec:** docs/superpowers/specs/2026-12-17-websearch-v6-design.md

## Global Constraints

- **v5 行为不变**：`websearch_flow="v5"` 时走现有代码；v5 的检索词、prompt、解析、二跳、产出行不改。`tests/test_generation_websearch.py` 的既有用例断言不改（只改 `_spec` 的默认策略，见 Task 3）。
- 打标任务恒为 v6 + 定制关键字；`websearch_flow` 默认 `"v6"`，`websearch_keyword_source` 默认 `"custom"`。
- 被过滤的标签不计入产出，也不计入评测指标。
- 服务层不得 import fastapi；评测对业务表零写入，产物只写 `websearch_eval_output_root`。
- 测试不联网：模型用 `conftest.MOCK_LLM`，检索用注入的 transport 桩。
- 前端保持 antd 默认主题，不引入新的界面库。
- 测试命令（worktree 内先 `ln -s /workspace/intelligent-tag-platform/.venv .venv` 与 `ln -s /workspace/intelligent-tag-platform/frontend/node_modules frontend/node_modules`）：后端 `PYTHONPATH=src .venv/bin/python -m pytest <路径> -q`；前端在 `frontend/` 下 `npm test -- <文件>`；类型检查用 `npm run build`（`tsc --noEmit` 在本仓库不生效）。
- 提交信息用中文、带 conventional 前缀，末尾加一行 `Co-Authored-By: Claude Code <noreply@anthropic.com>`。

## Review Focus

- **引用写法的变体**：模型把引用写成 `[3,5]`、`[3，5]`、`【3】`、`[ 3 ]` 时，使用者会期望它算有效引用，而不是把正确的标签过滤掉；`[99]`（超出资料数）不算。测试：Task 2 `test_extract_citations_accepts_common_variants`。
- **零网络或检索失败时不白调模型**：v6 生成模式下，模型客户端是零网络或检索全部失败时，使用者会期望该目录直接零产出、不发起关键字和归纳两次调用，其他目录不受影响。测试：Task 3 `test_v6_zero_hits_makes_no_llm_calls`。
- **旧数据要能读**：旧的打标任务结果行没有 `tag_type`，旧的策略 JSON 没有两个新字段；读取时应当回落为空值和默认值，不报错。测试：Task 1 `test_round_trip_tag_type_and_old_row_defaults_none`、`test_policy_defaults_are_v6_and_custom`。
- **v5 评测的标签不丢**：v5 运行的标签行如果目录没有对应的审计条目（测试替身、旧形态），评测结果里仍要按标签自带的 `dir_id` 归到对应目录，否则指标会凭空少算。测试：Task 10 `test_run_movie_groups_tags_without_audit_entry`。
- **真值文件的手写差异**：带 BOM、CRLF 换行、空行、重复行的真值文件应当正常读入，重复行只算一条。测试：Task 7 `test_load_websearch_gt_tolerates_bom_crlf_and_duplicates`。

---

### Task 1: 契约字段与目录范围（后端）

**Files:**
- Modify: `src/tagplatform/services/generation/base.py`（`GenerationPolicy`、`ProducedTag`）
- Modify: `src/tagplatform/services/generation/results.py`
- Modify: `src/tagplatform/services/generation/websearch/targets.py`
- Modify: `src/tagplatform/orchestration/generation_runs.py`（`_merge_policy`）
- Test: `tests/test_results_io.py`、`tests/test_generation_websearch.py`、`tests/test_api_generation_runs.py`

**Interfaces:**
- Produces:
  - `GenerationPolicy.websearch_flow: str = "v6"`（取值 `"v6"` / `"v5"`）、`GenerationPolicy.websearch_keyword_source: str = "custom"`（取值 `"custom"` / `"generated"`）。
  - `ProducedTag.tag_type: str | None = None`；`produced_tag_to_dict` 输出 `tag_type`，`produced_tag_from_dict` 缺键回落 `None`。
  - `WebSearchDirTarget.all_tags: tuple[TagDef, ...] = ()`：目录（含子目录）下全部未废弃标签，固定值和泛化值都算，库内顺序。
  - `resolve_targets(library: TagLibrary, dir_ids: Sequence[str] | None = None) -> tuple[WebSearchDirTarget, ...]`：`dir_ids` 非空时只保留 `dir_id` 落在 `library.descendants(list(dir_ids))` 里的目录。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_results_io.py
def test_round_trip_tag_type_and_old_row_defaults_none():
    tag = _full_tag()
    tag.tag_type = "val_fixed"
    row = produced_tag_to_dict(tag, asset_id="tt001", asset_name="复仇者")
    assert row["tag_type"] == "val_fixed"
    assert produced_tag_from_dict(row)[2].tag_type == "val_fixed"
    row.pop("tag_type")  # 旧任务的行
    assert produced_tag_from_dict(row)[2].tag_type is None


def test_policy_defaults_are_v6_and_custom():
    policy = GenerationPolicy(**{})  # 旧任务的策略 JSON
    assert (policy.websearch_flow, policy.websearch_keyword_source) == ("v6", "custom")
```

```python
# tests/test_generation_websearch.py（resolve_targets 一节）
def test_resolve_targets_dir_ids_keeps_selected_and_children():
    _seed_library()
    targets = resolve_targets(try_load_library(), ["dir_content"])
    assert [t.dir_id for t in targets] == ["dir_source"]


def test_resolve_targets_all_tags_includes_both_types():
    generalized = {**_tag("tag_horse", "dir_award", "金马奖"), "tag_type": "val_generalized"}
    _seed_library(extra_tags=[generalized])
    award, source = resolve_targets(try_load_library())
    assert [t.tag_id for t in award.all_tags] == ["tag_horse"]
    assert award.task_type == TASK_NEWWORD  # v5 二分不变
    assert [t.tag_id for t in source.all_tags] == ["tag_orig", "tag_novel", "tag_adapt", "tag_script"]
    assert [t.tag_id for t in source.tags] == [t.tag_id for t in source.all_tags]
```

```python
# tests/test_api_generation_runs.py（test_post_run_batch_and_web_memes_only_for_open_422 之后）
def test_post_run_websearch_flow_only_for_eval_422(client, tmp_path):
    dataset_root = _write_dataset(tmp_path / "dataset")
    resp = _post_run(client, dataset_root, mode="websearch", policy={"websearch_flow": "v5"})
    assert resp.status_code == 422 and "该配置仅评测可用" in resp.json()["detail"]
    resp = _post_run(client, dataset_root, mode="websearch",
                     policy={"websearch_keyword_source": "generated"})
    assert resp.status_code == 422 and "该配置仅评测可用" in resp.json()["detail"]
```

（`_post_run(client, dataset_root, **body)` 已支持任意请求体字段。）

- [ ] **Step 2: 跑测试确认失败**：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_results_io.py tests/test_generation_websearch.py tests/test_api_generation_runs.py -q`
- [ ] **Step 3: 实现**——按 Interfaces 加字段；`resolve_targets` 加 `dir_ids` 形参并填充 `all_tags`；`_merge_policy` 在非 open 分支里，`body.mode == "websearch"` 且 `policy` 带非默认的 `websearch_flow` 或 `websearch_keyword_source` 时抛 `HTTPException(422, "该配置仅评测可用：打标任务固定使用新流程和定制关键字")`。
- [ ] **Step 4: 跑测试确认通过**（同命令）
- [ ] **Step 5: Commit** `git commit -m "feat(websearch): 策略流程开关、tag_type 契约与目录范围解析"`

### Task 2: v6 的 prompt 与解析校验

**Files:**
- Modify: `src/tagplatform/services/generation/websearch/prompts.py`、`src/tagplatform/services/generation/websearch/parse.py`
- Test: `tests/test_websearch_v6.py`（新建）

**Interfaces:**
- Produces（prompts）:
  - `WEBSEARCH_KEYWORD_MARKER = "## 联网搜索关键字生成"`、`WEBSEARCH_SUMMARY_MARKER = "## 联网搜索标签归纳"`、`WEBSEARCH_V6_PROMPT_VERSION = "websearch-v6"`。
  - `V6_TAG_LINE_TEMPLATE = "- 标签：{tag_id}｜{tag_name}｜{tag_type}｜{description}"`（`tag_type` 写原值 `val_fixed` / `val_generalized`）。
  - `build_websearch_keyword_prompt(title: str, *, dir_name: str, description: str, tags: Sequence[TagDef]) -> str`
  - `build_websearch_summary_prompt(title: str, *, dir_name: str, description: str, hits: Sequence[SearchHit], tags: Sequence[TagDef]) -> str`：资料行沿用 `- [{index}] {title}｜{text}（{url}）`。
  - `WEBSEARCH_KEYWORD_RETRY_HINT: str`、`WEBSEARCH_SUMMARY_RETRY_HINT: str`。
- Produces（parse）:
  - `MAX_KEYWORDS = 5`、`MAX_KEYWORD_CHARS = 30`、`MAX_SUMMARY_REASON_CHARS = 500`
  - `parse_websearch_keywords(content: str) -> tuple[str, ...]`：去首尾空白、去空、去重（casefold）、丢弃超过 30 字的、最多 5 个；非 JSON 对象或 `keywords` 不是数组抛 `LLMParseError`，缺键或 null 返回空元组。
  - `extract_citations(reason: str) -> tuple[int, ...]`：按出现顺序去重。
  - `SummaryTag(tag: TagDef, name: str, reason: str, refs: tuple[int, ...])`、`DroppedTag(tag_id: str, tag_name: str, reason: str, cause: str)`、`WebSearchSummaryOutput(kept: tuple[SummaryTag, ...], dropped: tuple[DroppedTag, ...])`
  - `parse_websearch_summary(content: str, *, tags_by_id: Mapping[str, TagDef], hit_count: int) -> WebSearchSummaryOutput`
  - 过滤原因常量：`CAUSE_FORMAT = "格式错误"`、`CAUSE_TAG_ID = "tag_id 不在目录标签清单"`、`CAUSE_NAME = "名称不合法"`、`CAUSE_DUPLICATE = "重复"`、`CAUSE_CITATION = "未引用有效资料"`。

- [ ] **Step 1: 写失败测试**（`tests/test_websearch_v6.py`；标签用 `tests.library_fixture.write_library` 写入库后 `try_load_library()` 取）

```python
def test_extract_citations_accepts_common_variants():
    assert extract_citations("依据[3]与[3,5]另有【7】") == (3, 5, 7)
    assert extract_citations("依据[ 3，5 ]") == (3, 5)
    assert extract_citations("无引用") == ()


def test_parse_keywords_cleans_dedupes_and_caps():
    content = json.dumps({"keywords": [" 获奖名单 ", "获奖名单", "", "x" * 31, "原著",
                                       "改编", "来源", "剧情", "导演"]})
    assert parse_websearch_keywords(content) == ("获奖名单", "原著", "改编", "来源", "剧情")
    assert parse_websearch_keywords('{"keywords": null}') == ()


@pytest.mark.parametrize("content", ["不是 JSON", "[1, 2]", '{"keywords": "获奖"}'])
def test_parse_keywords_structural_errors_raise(content):
    with pytest.raises(LLMParseError):
        parse_websearch_keywords(content)


def test_parse_summary_keeps_valid_tags_and_drops_invalid_with_cause():
    tags = _v6_tags()  # g1=金鸡奖(val_generalized)、s1=小说改编(val_fixed)
    content = json.dumps({"tags": [
        {"tag_id": "g1", "tag_name": "第33届中国电影金鸡奖最佳故事片奖", "reason": "资料明确记载[2]"},
        {"tag_id": "s1", "tag_name": "小说改编", "reason": "改编自同名小说[1]"},
        {"tag_id": "s1", "tag_name": "小说改编", "reason": "重复[1]"},
        {"tag_id": "g1", "tag_name": "金鸡奖", "reason": "只写了泛化名[1]"},
        {"tag_id": "g1", "tag_name": "第34届金鸡奖最佳导演奖", "reason": "没有引用"},
        {"tag_id": "g1", "tag_name": "第35届金鸡奖最佳摄影奖", "reason": "引用了不存在的编号[9]"},
        {"tag_id": "zz", "tag_name": "未知", "reason": "[1]"},
        {"tag_name": "缺 tag_id", "reason": "[1]"},
    ]})
    out = parse_websearch_summary(content, tags_by_id={t.tag_id: t for t in tags}, hit_count=3)
    assert [(k.tag.tag_id, k.name, k.refs) for k in out.kept] == [
        ("g1", "第33届中国电影金鸡奖最佳故事片奖", (2,)),
        ("s1", "小说改编", (1,)),
    ]
    assert [(d.tag_name, d.cause) for d in out.dropped] == [
        ("小说改编", CAUSE_DUPLICATE), ("金鸡奖", CAUSE_NAME),
        ("第34届金鸡奖最佳导演奖", CAUSE_CITATION), ("第35届金鸡奖最佳摄影奖", CAUSE_CITATION),
        ("未知", CAUSE_TAG_ID), ("缺 tag_id", CAUSE_FORMAT),
    ]


def test_parse_summary_fixed_tag_uses_library_name():
    tags = _v6_tags()
    content = json.dumps({"tags": [{"tag_id": "s1", "tag_name": "小说 改编", "reason": "[1]"}]})
    out = parse_websearch_summary(content, tags_by_id={t.tag_id: t for t in tags}, hit_count=1)
    assert out.kept[0].name == "小说改编"
```

另加三个用例，断言要点写在函数 docstring：`test_keyword_prompt_starts_with_marker_and_lists_tags`（首行是 `WEBSEARCH_KEYWORD_MARKER`，含 `## 目标目录`、每个标签一行 `V6_TAG_LINE_TEMPLATE`、输出格式 `{"keywords": [...]}`）、`test_summary_prompt_renders_numbered_hits_and_type_rules`（首行是 `WEBSEARCH_SUMMARY_MARKER`，资料行形如 `- [1] …`，含“固定值”“泛化值”两类规则和 `[n]` 引用要求）、`test_parse_summary_structural_errors_raise`（非 JSON 对象或 `tags` 不是数组抛 `LLMParseError`）。

- [ ] **Step 2: 跑测试确认失败**：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_websearch_v6.py -q`
- [ ] **Step 3: 实现**
  - `extract_citations` 的匹配式：`[\[【]\s*(\d+(?:\s*[,，]\s*\d+)*)\s*[\]】]`。
  - `parse_websearch_summary` 对每条依次做四步检查，顺序和原因严格对应测试：格式（三个键都是非空字符串）→ `tag_id` 在 `tags_by_id` → 固定值按 `tag_id` 去重并把名称写成库内名称 / 泛化值校验名称（非空、不超过 200 字、不是占位词、不等于泛化标签名、同目录内按空白归一去重）→ 引用里至少有一个编号在 1 到 `hit_count` 之间。
  - 引用提取用模型给出的完整 `reason`；存入 `SummaryTag.reason` 时截到 500 字。
  - 泛化值的实际值用 `normalize_name` 之前去掉首尾空白的原串；去重比较用 `normalize_name(...).casefold()`。
- [ ] **Step 4: 跑测试确认通过**（同命令）
- [ ] **Step 5: Commit** `git commit -m "feat(websearch): v6 关键字与标签归纳 prompt、解析与引用校验"`

### Task 3: mock 分支与 v6 主流程

**Files:**
- Modify: `src/tagplatform/capabilities/llm/mock.py`
- Modify: `src/tagplatform/services/generation/websearch/producer.py`
- Modify: `src/tagplatform/services/generation/websearch/__init__.py`（导出）
- Test: `tests/test_websearch_v6.py`、`tests/test_generation_websearch.py`、`tests/test_api_generation_runs.py`

**Interfaces:**
- Consumes: Task 1 的 `all_tags`、`websearch_flow`、`websearch_keyword_source`、`ProducedTag.tag_type`；Task 2 的 prompt 与解析函数。
- Produces:
  - `flow_prompt_version(policy: GenerationPolicy) -> str`：v6 返回 `"websearch-v6"`，否则返回 `WEBSEARCH_PROMPT_VERSION`。
  - `_v6_queries(title: str, target: WebSearchDirTarget, keywords: tuple[str, ...]) -> tuple[str, ...]`：定制返回现有 `_queries(title, target)`；生成返回 `tuple(f"《{title}》{k}" for k in keywords)`。
  - 常量 `_MAX_HITS_PER_DIR_V6 = 12`。
  - v6 目录审计条目在 v5 字段之上新增：`task_type="summary"`、`keyword_source`、`keywords`、`tags_raw_count`、`dropped`（每项 `tag_id`、`tag_name`、`reason`、`cause`）、`elapsed_ms`；`catalog_count` 记固定值标签数，`new_tag_count` 记泛化值标签数。资产级审计新增 `flow`，`prompt_version` 取 `flow_prompt_version`。
  - `WebSearchProducer.produce` 的签名不变。

- [ ] **Step 1: 让 v5 测试显式走 v5**

`tests/test_generation_websearch.py` 的 `_spec` 把默认策略改为 `GenerationPolicy(websearch_flow="v5")`（`policy or GenerationPolicy(websearch_flow="v5")`）。只改这一处，既有断言不动。

- [ ] **Step 2: 写失败测试**（`tests/test_websearch_v6.py`；新增夹具 `_seed_library_v6()`：`dir_award` 下两个泛化值标签 `tag_horse`=金马奖、`tag_globe`=金球奖，`dir_source` 下沿用 `_SOURCE_TAGS`；`_produce_v6(content, pages, llm, **policy)` 注入 `_bocha_transport`，写法参照 `tests/test_generation_websearch.py` 的 `_producing`）

```python
def test_v6_custom_queries_equal_v5_first_hop(content_fixture):
    _seed_library_v6()
    transport = _bocha_transport([_page("示例电影", "《示例电影》获第58届模拟金马奖最佳影片。")])
    audit, llm = {}, _RecordingLLM()
    out = _produce_v6(content_fixture, transport, llm)
    assert [q for d in audit["directories"] for q in d["queries"]] == [
        "site:baike.baidu.com《示例电影》获奖情况/荣誉",
        "site:baike.baidu.com《示例电影》素材来源"]
    assert audit["flow"] == "v6" and audit["prompt_version"] == "websearch-v6"
    assert all(t.tag_type in ("val_fixed", "val_generalized") for t in out)
    assert all(t.origin == "catalog" for t in out)
    generalized = [t for t in out if t.tag_type == "val_generalized"]
    assert all(t.tag_id in ("tag_horse", "tag_globe") and t.tag_name != t.tag_id for t in generalized)


def test_v6_generated_uses_llm_keywords_one_search_each(content_fixture):
    _seed_library_v6()
    transport = _bocha_transport([_page("示例电影", "《示例电影》获奖记录。")])
    audit, llm = {}, _RecordingLLM()
    _produce_v6(content_fixture, transport, llm,
                GenerationPolicy(websearch_keyword_source="generated"))
    award = audit["directories"][0]
    assert award["keyword_source"] == "generated" and len(award["keywords"]) == 2
    assert award["queries"] == [f"《示例电影》{k}" for k in award["keywords"]]
    assert sum("## 联网搜索关键字生成" in p for p in llm.prompts) == 2  # 每目录一次
    # 聚合检索工具每次检索会同时向博查和维基百科发请求，这里只数博查的
    bocha_calls = [c for c in transport.calls if "bocha" in c["url"]]
    assert len(bocha_calls) == 4  # 两个目录各两条检索词


def test_v6_each_tag_evidence_is_only_its_cited_hits(content_fixture):
    _seed_library_v6()
    pages = [_page("示例电影", "获奖资料", "https://example.test/a"),
             _page("示例电影", "来源资料", "https://example.test/b")]
    out = _produce_v6(content_fixture, _bocha_transport(pages), _RecordingLLM(), audit={})
    assert out
    for tag in out:
        urls = [e.url for e in tag.evidence]
        cited = {int(n) for n in re.findall(r"\[(\d+)\]", tag.generation_reason)}
        assert urls == [pages[i - 1]["url"] for i in sorted(cited)]


def test_v6_zero_hits_makes_no_llm_calls(content_fixture):
    _seed_library_v6()
    llm = _RecordingLLM(zero_network=True)
    audit = {}
    out = _produce_v6(content_fixture, _bocha_transport([]), llm,
                      GenerationPolicy(websearch_keyword_source="generated"), audit=audit)
    assert out == [] and llm.prompts == []
    assert all(d["skipped_reason"] == "零网络客户端跳过检索" for d in audit["directories"])
```

另加四个用例：`test_v6_dropped_tags_recorded_in_audit`（用自定义 LLM 返回一条无引用的标签：产出为空，`dropped` 含该标签且 `cause == CAUSE_CITATION`）、`test_v6_dir_without_tags_skipped`（目录无标签：`skipped_reason == "目录下没有标签"`，不检索不调模型）、`test_v6_policy_dir_ids_limits_targets`（`GenerationPolicy(dir_ids=["dir_content"])` 只处理 `dir_source`）、`test_v6_single_dir_llm_failure_only_skips_that_dir`。把 `tests/test_api_generation_runs.py::test_run_websearch_exposes_structured_audit` 里的 `"websearch-v5"` 改为 `"websearch-v6"`（打标任务默认走 v6）。

- [ ] **Step 3: 跑测试确认失败**：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_websearch_v6.py tests/test_generation_websearch.py tests/test_api_generation_runs.py -q`
- [ ] **Step 4: 实现**
  - mock：`MockLLMClient.complete` 在现有 v5 联网分支之前加两个分支（按 `first_message.startswith`）。关键字分支返回 `{"keywords": [f"{目录名}记录", f"{目录名}名单"]}`（目录名取 `## 目标目录` 的下一行）；归纳分支按 `V6_TAG_LINE_TEMPLATE` 解析标签行、数出 `- [n]` 资料行数：有资料时第一个标签必产出且理由为 `"模拟依据[1]"`，其余标签按 `_hash_unit("websearch-v6|" + 片名 + tag_id) < 0.5` 决定是否产出；泛化值标签的名称为 `f"第{20 + int(_hash_unit(...) * 40)}届模拟{标签名}奖"`；最后一个标签额外按哈希 `< 0.35` 产出一条理由不含引用的行（覆盖过滤路径）；无资料行时返回空数组。
  - producer：`produce` 开头取 `flow = spec.policy.websearch_flow`，目标解析改为 `resolve_targets(library, spec.policy.dir_ids)`（v5、v6 都按目录范围过滤），循环里 v5 调现有 `_process_directory`，v6 调新方法 `_process_directory_v6(...)`。v6 单目录顺序：`all_tags` 为空则记原因返回 → 取关键字（生成模式调模型并用 `parse_websearch_keywords`，失败带 `WEBSEARCH_KEYWORD_RETRY_HINT` 重试一次）→ `_collect_hits` 截到 12 条 → 零命中记原因返回（零网络客户端在最前面就按 v5 同样的原因返回，不调模型）→ `build_websearch_summary_prompt` 调模型并用 `parse_websearch_summary` 解析（结构错误带 `WEBSEARCH_SUMMARY_RETRY_HINT` 重试一次）→ `dropped` 写入审计 → 每条 `SummaryTag` 生成一条 `ProducedTag`：`origin="catalog"`、`tag_id=tag.tag_id`、`tag_name=name`、`tag_type=tag.tag_type`、`tag_type` 来自库内标签、`dir_id=target.dir_id`、`generation_reason=reason`、`candidate_description=None`、`confidence=1.0`，证据用现有 `_evidence(title, 引用的资料, hit_counter)`。
- [ ] **Step 5: 跑测试确认通过**（同命令）
- [ ] **Step 6: Commit** `git commit -m "feat(websearch): v6 主流程（关键字检索、归纳、引用过滤）与 mock 分支"`

### Task 4: 取消唯一索引与泛化值入库

**Files:**
- Create: `alembic/versions/v4_0004_drop_pre_tag_catalog_unique.py`
- Modify: `src/tagplatform/capabilities/storage/models.py`（`PreAssetTag.__table_args__`）
- Modify: `src/tagplatform/services/generation/persist.py`
- Modify: `src/tagplatform/services/generation/review/service.py`（`merge` 的冲突检查）
- Test: `tests/test_persist.py`、`tests/test_baseline_migration.py`、`tests/test_review_service.py`

**Interfaces:**
- Consumes: Task 1 的 `ProducedTag.tag_type`。
- Produces: `pre_asset_tag` 上不再有 `ux_pre_tag_catalog`；`persist_tags` 对 `tag_type="val_generalized"` 的行写 `tag_id` + `candidate_name`（实际值），重复判断键为（影片、挂载点、`tag_id`、`candidate_name`）；审核的 `merge` 在变更前由应用层检查冲突。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_persist.py
def _gtag(value: str) -> ProducedTag:
    return ProducedTag(origin="catalog", tag_id="g1", tag_name=value, candidate_type=None,
                       candidate_description=None, relevance_score=None, confidence=1.0,
                       evidence=[], dir_id="dir_award", tag_type="val_generalized")


def test_websearch_generalized_rows_keep_two_values_under_one_tag_id(session):
    values = ["第33届中国电影金鸡奖最佳故事片奖", "第33届中国电影金鸡奖最佳导演奖"]
    summary = persist_tags(session, "a1", [_gtag(v) for v in values], "websearch")
    assert summary.inserted == 2
    rows = session.query(PreAssetTag).order_by(PreAssetTag.id).all()
    assert [(r.tag_id, r.candidate_name) for r in rows] == [("g1", values[0]), ("g1", values[1])]


def test_websearch_generalized_duplicate_in_batch_lands_once(session):
    assert persist_tags(session, "a1", [_gtag("同一个奖"), _gtag("同一个奖")], "websearch").inserted == 1


def test_websearch_generalized_without_value_raises(session):
    with pytest.raises(ValueError, match="泛化标签缺少实际值"):
        persist_tags(session, "a1", [_gtag("  ")], "websearch")
```

```python
# tests/test_baseline_migration.py：版本号与索引断言
assert c.execute(sa.text("select version_num from alembic_version")).scalar() == "v4_0004"
assert "ux_pre_tag_catalog" not in idx
assert "WHERE" in idx["ux_pre_tag_candidate"]
```

- [ ] **Step 2: 跑测试确认失败**：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_persist.py tests/test_baseline_migration.py tests/test_review_service.py -q`
- [ ] **Step 3: 实现**
  - 新迁移：`revision = "v4_0004"`、`down_revision = "v4_0003"`；`upgrade` 执行 `op.drop_index("ux_pre_tag_catalog", table_name="pre_asset_tag")`；`downgrade` 按基线原样重建，文件头注明库里有同影片同 `tag_id` 多行时重建会失败。
  - `models.py` 删除该 `Index(...)` 定义。
  - `persist.py`：catalog 分支里 `tag.tag_type == "val_generalized"` 时要求 `tag.tag_name.strip()` 非空，否则 `ValueError("泛化标签缺少实际值")`，并写入 `candidate_name`；把 `_existing` 换成按（`tag_id` 或 `candidate_name` 为空、`candidate_name` 值）查找重复行的实现，其余来源的判断结果保持不变。
  - `review/service.py` 的 `merge`：变更前查询同影片、同挂载点下是否有另一行满足 `tag_id == merge_to` 且 `candidate_name` 为空，有则抛 `ConflictError("该资产已挂此标签")`（原来靠唯一索引触发，`test_merge_onto_mounted_tag_conflict` 必须继续通过）。
- [ ] **Step 4: 跑测试确认通过**（同命令）
- [ ] **Step 5: Commit** `git commit -m "feat(storage): 删除待审核表 tag_id 唯一索引，泛化值写 candidate_name"`

### Task 5: 审核支持泛化值（后端 + 审核中心）

**Files:**
- Modify: `src/tagplatform/services/generation/review/service.py`
- Modify: `frontend/src/pages/review/ReviewCenter.tsx`、`frontend/src/api/review.ts`（注释）
- Test: `tests/test_review_service.py`、`tests/test_api_review.py`、`frontend/src/pages/review/ReviewCenter.test.tsx`

**Interfaces:**
- Consumes: Task 4 的落库形态。
- Produces: 审核动作对 `val_generalized` 标签的行：通过时挂载 `candidate_name`；允许 `modify`，且载荷只允许 `candidate_name`；并入冲突改由应用层检查并抛 `ConflictError("该资产已挂此标签")`。

- [ ] **Step 1: 写失败测试**（`tests/test_review_service.py`；新增两个 helper：`_seed_generalized_define(session, tag_id="tag_award")` 把一个 `val_generalized` 标签定义写进库，`_seed_generalized_row(session, value: str, **kwargs)` 写一行 `tag_id="tag_award"`、`candidate_name=value` 的待审核行——现有 `_seed_row` 在带 `tag_id` 时会把 `candidate_name` 置空，不能直接用）

```python
def test_approve_generalized_mounts_candidate_name_as_value(session):
    _seed_generalized_define(session)
    row = _seed_generalized_row(session, "第33届中国电影金鸡奖最佳故事片奖")
    apply_review(session, row.id, "approve", "alice", None)
    mounted = session.query(AssetTag).all()
    assert [(m.tag_id, m.tag_name) for m in mounted] == [("tag_award", "第33届中国电影金鸡奖最佳故事片奖")]


def test_approve_generalized_two_values_both_mounted(session):
    _seed_generalized_define(session)
    first = _seed_generalized_row(session, "第33届金鸡奖最佳影片")
    second = _seed_generalized_row(session, "第33届金鸡奖最佳导演")
    apply_review(session, first.id, "approve", "alice", None)
    apply_review(session, second.id, "approve", "alice", None)
    assert len(session.query(AssetTag).all()) == 2


def test_modify_allowed_for_generalized_value_only(session):
    _seed_generalized_define(session)
    row = _seed_generalized_row(session, "第33届金鸡奖最佳故事片")
    apply_review(session, row.id, "modify", "alice", {"candidate_name": "第33届中国电影金鸡奖最佳故事片奖"})
    assert session.get(PreAssetTag, row.id).candidate_name == "第33届中国电影金鸡奖最佳故事片奖"
    other = _seed_generalized_row(session, "另一个奖")
    with pytest.raises(ValueError):
        apply_review(session, other.id, "modify", "alice", {"candidate_dir_id": "dir_x"})


def test_merge_into_generalized_tag_rejected(session):
    _seed_generalized_define(session)
    row = _seed_row(session)
    with pytest.raises(ValueError, match="泛化标签不能作为并入目标"):
        apply_review(session, row.id, "merge", "alice", {"merge_to_tag_id": "tag_award"})


def test_refresh_mounted_tag_names_skips_generalized(session):
    _seed_generalized_define(session)
    session.add(AssetTag(asset_id="a1", target_type="content", target_id="a1", tag_id="tag_award",
                         tag_name="第33届金鸡奖最佳影片"))
    session.commit()
    assert refresh_mounted_tag_names(session, "tag_award") == 0
```

前端测试（`ReviewCenter.test.tsx`）加 `泛化值标签行显示修改按钮，提交只带实际值`：`tag_type: 'val_generalized'` 且 `tag_id` 非空的行渲染「修改」，弹窗只有「实际值」和「备注」两项，提交载荷为 `{ candidate_name, comment }`。

- [ ] **Step 2: 跑测试确认失败**：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_review_service.py tests/test_api_review.py -q`；`cd frontend && npm test -- src/pages/review/ReviewCenter.test.tsx`
- [ ] **Step 3: 实现**
  - `_mount_asset_tag`（审核服务内）的已存在判断加 `AssetTag.tag_name == tag_name`。
  - 通过路径里带 `tag_id` 的分支：库内标签是 `val_generalized` 时取 `row.candidate_name.strip()`，为空抛 `ValueError("泛化标签缺少实际值")`，否则以它作 `tag_name` 挂载，不记录别名。
  - `modify`：行带 `tag_id` 时，仅当库内标签是 `val_generalized` 且载荷字段只有 `candidate_name`（或其别名 `tag_name`）才放行；改后的值与同影片同挂载点同 `tag_id` 的另一行重复时抛 `ConflictError("该资产已挂此标签")`。其余带 `tag_id` 的行保持现有报错。
  - `merge`：目标标签是 `val_generalized` 抛 `ValueError("泛化标签不能作为并入目标")`（并入后的冲突检查已在 Task 4 加入）。
  - `refresh_mounted_tag_names`：库内标签是 `val_generalized` 时直接返回 0。
  - 前端：修改按钮条件改为 `item.tag_id === null || item.tag_type === 'val_generalized'`；泛化值行的弹窗只渲染实际值和备注。
- [ ] **Step 4: 跑测试确认通过**（同命令）
- [ ] **Step 5: Commit** `git commit -m "feat(review): 泛化值标签的挂载、修改与并入冲突检查"`

### Task 6: 打标任务页

**Files:**
- Modify: `frontend/src/api/directoryOptions.ts`、`frontend/src/api/generationRuns.ts`（`WebSearchDirAudit` 类型）
- Modify: `frontend/src/pages/generation/GenerationTasks.tsx`
- Modify: `frontend/src/components/TaskTagResults.tsx`、`frontend/src/components/TaskAuditPanel.tsx`
- Test: `frontend/src/pages/generation/GenerationTasks.test.tsx`、`frontend/src/components/TaskTagResults.test.tsx`

**Interfaces:**
- Consumes: Task 3 的审计字段；Task 1 的 `policy.dir_ids` 生效。
- Produces: `fetchTagDirectoryOptions(): Promise<{ value: string; label: string; dir_type: DirType | null }[]>`；`WebSearchDirAudit` 新增可选字段 `keyword_source?`、`keywords?`、`tags_raw_count?`、`dropped?: { tag_id: string; tag_name: string; reason: string; cause: string }[]`、`elapsed_ms?`；`GenerationRunResult.tag_type?: string | null`。

- [ ] **Step 1: 写失败测试**
  - `GenerationTasks.test.tsx` 加 `联网搜索模式：标签目录只列 dir_online，表单无搜索引擎，载荷带 dir_ids`：目录选项含一个 `dir_static` 和一个 `dir_online`，下拉里只出现后者；页面没有「联网搜索 API」；提交载荷为 `{ assets, mode: 'websearch', policy: { dir_ids: ['dir_online_1'] } }`，不含 `search_provider`。
  - `TaskTagResults.test.tsx` 加 `联网搜索模式：标签列只有标签名，证据列标题为检索资料`：行带 `candidate_description: '理由甲'`、`generation_reason: '理由甲'`，标签列不出现第二行，页面文本中「理由甲」只出现一次；列标题为「检索资料」。
- [ ] **Step 2: 跑测试确认失败**：`cd frontend && npm test -- src/pages/generation/GenerationTasks.test.tsx src/components/TaskTagResults.test.tsx`
- [ ] **Step 3: 实现**
  - `directoryOptions.ts`：返回值带上目录的 `dir_type`。
  - 创建弹窗：模式为 `websearch` 时渲染「标签目录」多选（选项过滤 `dir_type === 'dir_online'`，不选表示全部），删除「联网搜索 API」下拉；提交时 `websearch` 分支写 `policy.dir_ids`，不再写 `search_provider`。
  - `TaskTagResults`：联网搜索模式下标签列不渲染 `candidate_description`，证据列标题改为「检索资料」。
  - 审计面板的目录块：`task_type === 'summary'` 时任务类型显示「归纳」，描述项增加关键字来源、关键字、耗时；`dropped` 非空时列出「被过滤标签」（标签名、理由、原因）。
- [ ] **Step 4: 跑测试与类型检查**：同上测试命令；`npm run build`
- [ ] **Step 5: Commit** `git commit -m "feat(ui): 联网打标任务支持选目录、标签列只留名称、审计显示被过滤标签"`

### Task 7: 评测数据集层（新真值格式）

**Files:**
- Modify: `src/tagplatform/services/eval/dataset.py`
- Modify: `src/tagplatform/orchestration/eval.py`（联网数据集两个编排函数）、`src/tagplatform/api/routers/eval.py`（两个数据集端点改调新函数）
- Test: `tests/test_websearch_dataset.py`（新建）、`tests/test_api_eval.py`

**Interfaces:**
- Produces:
  - `WEBSEARCH_GT_HEADER = ("movieId", "dirName", "tagName")`
  - `load_websearch_gt(path: str) -> dict[str, dict[str, list[str]]] | None`：返回 `{movieId: {dirName: [tagName, …]}}`；表头不是上述三列或数据行不是三列 → `None`；同一（影片、目录、标签）只保留一条；空行跳过。
  - `scan_websearch_datasets(root: str) -> list[DatasetInfo]`：只收 `gt/*.csv` 中 `load_websearch_gt` 成功的文件；`n_movies` 为真值里的影片数，`n_tags` 为不同（目录、标签）组合数，`usable_movies` 为真值影片中存在 `data/<movieId>/content.json` 的那些。
  - `websearch_usable_movies(root: str, gt: dict) -> list[str]`（按影片 ID 排序）。
  - 编排函数 `list_websearch_datasets(service) -> list[DatasetInfoOut]`、`list_websearch_dataset_movies(service, dataset_id: str) -> list[MovieRefOut]`（未知数据集 → 404）。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_websearch_dataset.py
def test_load_websearch_gt_tolerates_bom_crlf_and_duplicates(tmp_path):
    path = tmp_path / "websearch.csv"
    path.write_bytes("﻿movieId,dirName,tagName\r\ntt1,素材来源,小说改编\r\n\r\ntt1,素材来源,小说改编\r\n"
                     "tt1,获奖情况/荣誉,第33届金鸡奖最佳影片\r\n".encode("utf-8"))
    assert load_websearch_gt(str(path)) == {
        "tt1": {"素材来源": ["小说改编"], "获奖情况/荣誉": ["第33届金鸡奖最佳影片"]}}


def test_load_websearch_gt_rejects_closed_format(tmp_path):
    closed = tmp_path / "emotion.csv"  # 闭环格式：表头 movieId,tagId,relevance
    closed.write_text("movieId,tagId,relevance\ntt1,t1,0.9\n", encoding="utf-8")
    assert load_websearch_gt(str(closed)) is None


def test_scan_websearch_datasets_skips_closed_files(tmp_path):
    # gt/ 下同时放闭环格式与新格式各一份，另有一个 data/tt1/content.json
    infos = scan_websearch_datasets(str(tmp_path))
    assert [i.id for i in infos] == ["websearch"]
    assert infos[0].usable_movies == ["tt1"]
```

- [ ] **Step 2: 跑测试确认失败**：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_websearch_dataset.py -q`
- [ ] **Step 3: 实现**（按 Interfaces）；两个路由改调新的编排函数。`tests/test_api_eval.py` 的 websearch 管理员 403 用例照常覆盖这两个端点。
- [ ] **Step 4: 跑测试确认通过**：同命令 + `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -q -k websearch`
- [ ] **Step 5: Commit** `git commit -m "feat(eval): 联网评测真值文件读取与数据集发现"`

### Task 8: 旧真值转换脚本

**Files:**
- Create: `scripts/convert_websearch_gt.py`
- Test: `tests/test_convert_websearch_gt.py`（新建；用 `importlib.util.spec_from_file_location` 按路径导入脚本，写法参照 `tests/test_eval_dir_assignment.py`）

**Interfaces:**
- Consumes: Task 7 的真值格式；`library_from_xlsx(bytes)`、`TagLibrary.dirs_by_name`、`TagLibrary.tags_in_dirs`。
- Produces:
  - `CATEGORY_TO_DIR = {"award": "获奖情况/荣誉", "source_material": "素材来源"}`、`RENAMES = {"民间传说/神话改编": "民间传说改编"}`
  - `convert(gt_scores: Path, categories: Path, library: TagLibrary) -> tuple[list[tuple[str, str, str]], dict[str, int]]`：返回（按影片、目录、名称排序的 `(movieId, dirName, tagName)` 行，被去掉的名称及条数）。
  - 命令行：`python scripts/convert_websearch_gt.py <数据集根> [--library docs/movietags-online.xlsx] [--output gt/websearch.csv]`，结束时打印每个目录的行数和被去掉的名称及条数。

- [ ] **Step 1: 写失败测试**（合成输入：`websearch-scores.csv` 四行 + `tag-categories.csv`；库用 `docs/movietags-online.xlsx` 的字节）

```python
def test_convert_renames_and_drops_names_missing_from_library(tmp_path):
    rows, dropped = convert(scores, categories, library)
    assert ("tt1", "素材来源", "民间传说改编") in rows          # 改名对应
    assert dropped == {"影视作品改编": 1, "真实人物传记改编": 1}
    assert ("tt1", "获奖情况/荣誉", "第44届奥斯卡金像奖最佳影片") in rows
```

另加 `test_convert_is_idempotent`（同一输出路径重复运行，文件内容不变）。

- [ ] **Step 2: 跑测试确认失败**：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_convert_websearch_gt.py -q`
- [ ] **Step 3: 实现**——按 `category` 映射目录；先套 `RENAMES`；目录下标签全是固定值且名称不在该目录标签清单里的行去掉；获奖目录的名称全部保留。
- [ ] **Step 4: 跑测试确认通过**（同命令）
- [ ] **Step 5: Commit** `git commit -m "feat(scripts): 旧联网真值转换为新格式"`

### Task 9: 评测报告（按目录指标与漏斗）

**执行说明：本任务与 Task 10 在同一次实现里完成。** 报告函数的新签名与运行器里的调用处互相依赖，分开做会让两次任务之间的测试不通过。

**Files:**
- Modify: `src/tagplatform/services/eval/websearch_report.py`、`src/tagplatform/services/eval/websearch_service.py`（仅 `WebSearchMovieResult` 加字段）
- Test: `tests/test_websearch_report_v6.py`（新建）

**Interfaces:**
- Consumes: Task 7 的真值形态。
- Produces:
  - `WebSearchMovieResult` 新增 `directories: list[dict] = field(default_factory=list)`（本任务只加字段，旧字段留给 Task 10 清理）。
  - 单片结果行里每个目录条目的形状：`{"dir_id", "dir_name", "keyword_source", "keywords", "queries", "hit_count", "elapsed_ms", "note", "tags": [{"tag_id", "tag_name", "tag_type", "origin", "reason", "evidence": [{"description", "url"}]}], "dropped": [{"tag_id", "tag_name", "reason", "cause"}]}`；报告为它补上 `n_gt`、`n_produced`、`hits`、`missed`、`false_positives`、`precision`、`recall`、`f1`。
  - `assemble_websearch_report(results: list[WebSearchMovieResult], meta: dict, gt: dict | None = None) -> dict`，`gt` 即 `meta["gt"]`，形状 `{"directories": [dirName, …], "tags": {movieId: {dirName: [tagName, …]}}, "mismatched": [{"dir_name", "tag_name"}]}`。
  - 报告结构：`schema_version = 3`；`summary = {"precision", "recall", "f1"}`（列表级宏平均）；`directories = [{"dir_name", "n_movies", "precision", "recall", "f1"}]`；`funnel = {"raw", "tag_valid", "kept"}`（没有任何目录条目带 `keyword_source` 时为 `None`）；`dropped`（全部被过滤标签，带 `tt`、`dir_name`）；`mismatched_gt_tags`；`movies`（单片行，目录条目带指标）；`failed_movies`、`banner`、`sample_accounting`、`calibre`（增加 `flow`、`keyword_source`）。
  - `_read_websearch_summary(run_dir: Path) -> dict`：返回键为 `precision`、`recall`、`f1`。
  - 删除 `upgrade_websearch_report` 与旧维度的对比函数；`render_websearch_report_md`、`write_websearch_report` 按新结构重写。

- [ ] **Step 1: 写失败测试**（`tests/test_websearch_report_v6.py`；用 helper `_row(tt, ok=True, **dirs)` 直接构造结果行，`dirs` 形如 `{"获奖情况/荣誉": ([("第33届金鸡奖最佳影片", "val_generalized")], [])}`）

```python
GT = {"directories": ["获奖情况/荣誉", "素材来源"],
      "tags": {"tt1": {"获奖情况/荣誉": ["第33届金鸡奖最佳影片"], "素材来源": ["小说改编"]},
               "tt2": {"获奖情况/荣誉": ["第44届奥斯卡最佳影片"], "素材来源": ["原创剧本"]}},
      "mismatched": []}


def test_directory_metrics_are_macro_averages():
    # tt1 奖项命中 1/1、来源命中 1/1；tt2 奖项产出 2 条命中 1 条、来源产出为空
    report = assemble_websearch_report(
        [_row("tt1", **{"获奖情况/荣誉": (["第33届金鸡奖最佳影片"], []),
                        "素材来源": (["小说改编"], [])}),
         _row("tt2", **{"获奖情况/荣誉": (["第44届奥斯卡最佳影片", "多出的奖"], []),
                        "素材来源": ([], [])})],
        {"status": "succeeded", "done": 2, "total": 2}, gt=GT)
    award = next(d for d in report["directories"] if d["dir_name"] == "获奖情况/荣誉")
    # F1 先按单片算（tt1 = 1.0，tt2 = 2×0.5×1÷1.5），目录级再取平均
    assert (award["n_movies"], award["precision"], award["recall"]) == (2, 0.75, 1.0)
    assert award["f1"] == pytest.approx((1.0 + 2 * 0.5 / 1.5) / 2)
    source = next(d for d in report["directories"] if d["dir_name"] == "素材来源")
    # tt2 产出为空：精确率与 F1 为空，只有 tt1 进平均
    assert (source["precision"], source["recall"], source["f1"]) == (1.0, 0.5, 1.0)
    assert report["summary"]["recall"] == pytest.approx(0.75)   # 列表级 = 四个组合的平均


def test_movie_with_empty_gt_is_excluded_and_empty_output_scores_zero_recall():
    report = assemble_websearch_report(
        [_row("tt1", **{"获奖情况/荣誉": (["不在真值里的奖"], []), "素材来源": (["小说改编"], [])})],
        {"status": "succeeded", "done": 1, "total": 1},
        gt={"directories": ["获奖情况/荣誉", "素材来源"], "tags": {"tt1": {"素材来源": ["小说改编"]}},
            "mismatched": []})
    award = next(d for d in report["directories"] if d["dir_name"] == "获奖情况/荣誉")
    assert (award["n_movies"], award["precision"], award["recall"]) == (0, None, None)


def test_failed_movie_and_dropped_tags_do_not_count():
    dropped = [{"tag_id": "g1", "tag_name": "被过滤的奖", "reason": "无引用", "cause": "未引用有效资料"}]
    report = assemble_websearch_report(
        [_row("tt1", ok=False, error="RuntimeError: x"),
         _row("tt2", **{"获奖情况/荣誉": ([], dropped)})],
        {"status": "succeeded", "done": 2, "total": 2}, gt=GT)
    assert report["funnel"] == {"raw": 1, "tag_valid": 0, "kept": 0}
    assert report["dropped"] == [{"tt": "tt2", "dir_name": "获奖情况/荣誉", **dropped[0]}]
    award = next(d for d in report["directories"] if d["dir_name"] == "获奖情况/荣誉")
    assert award["n_movies"] == 1 and award["recall"] == 0.0
```

另加 `test_funnel_is_none_for_v5_rows`（目录条目没有 `keyword_source` 键 → `funnel is None`）和 `test_normalize_name_matches_award_suffix`（产出「金鸡奖最佳影片奖」与真值「金鸡奖最佳影片」算同一条）。

- [ ] **Step 2: 跑测试确认失败**：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_websearch_report_v6.py -q`
- [ ] **Step 3: 实现**——比对沿用 `_normalize_name`；单片 × 单目录沿用 `_prf` 的口径；目录级与列表级为算术平均。漏斗三个数：`kept` 是全部标签数，`raw` 是 `kept` 加被过滤的条数，`tag_valid` 是 `kept` 加过滤原因不等于 `CAUSE_CITATION` 的条数。`render_websearch_report_md` 依次写总体指标表、目录指标表、漏斗、被过滤标签表；`metrics.csv` 仍为 `metric,value,n` 三列长表。
- [ ] **Step 4: 跑测试确认通过**（同命令）
- [ ] **Step 5: Commit** `git commit -m "feat(eval): 联网评测报告改为按目录指标与过滤漏斗"`

### Task 10: 评测运行器与接口

**Files:**
- Modify: `src/tagplatform/services/eval/websearch_service.py`、`src/tagplatform/orchestration/eval.py`、`src/tagplatform/api/routers/eval.py`
- Modify: `tests/eval_fixture.py`、`tests/test_websearch_eval.py`、`tests/test_api_eval.py`

**Interfaces:**
- Consumes: Task 3 的审计条目与 `flow_prompt_version`；Task 7 的 `load_websearch_gt`、`scan_websearch_datasets`、`websearch_usable_movies`；Task 9 的报告函数与 `gt` 形态。
- Produces:
  - `WebSearchMovieResult(tt, title, ok, error, elapsed_ms, directories: list[dict])`（删除 `awards`、`sources`、`evidence`、`confidence`）。
  - `_movie_directories(produced: list[ProducedTag], audit: dict) -> list[dict]`：以审计条目为序；标签按 `dir_id` 归入；没有审计条目的目录补一个只含 `tags` 的条目。
  - `meta["gt"]` 为 Task 9 约定的形状；`meta["prompt"] = {"mode": "websearch", "version": flow_prompt_version(policy), "flow": policy.websearch_flow, "keyword_source": policy.websearch_keyword_source}`。
  - `history()` 行的指标键为 `precision`、`recall`、`f1`。
  - `WebSearchRunSummaryOut`：`run_id, dataset_id, status, done, total, failed, started_at, finished_at, error, precision, recall, f1`。
  - `WebSearchRunPolicyRequest` 增加 `websearch_flow: Literal["v5", "v6"] | None = None`、`websearch_keyword_source: Literal["custom", "generated"] | None = None`。

- [ ] **Step 1: 改测试夹具**（`tests/eval_fixture.py`）

```python
_WS_DIRS = [
    {"dir_id": "dir_ws_award", "parent_id": None, "level": 1, "dir_name": "获奖情况/荣誉",
     "dir_type": "dir_online", "applicable_scope": "content", "description": "联网评测夹具：奖项", "aliases": []},
    {"dir_id": "dir_ws_source", "parent_id": None, "level": 1, "dir_name": "素材来源",
     "dir_type": "dir_online", "applicable_scope": "content", "description": "联网评测夹具：来源", "aliases": []},
]
_WS_TAGS = [
    {"tag_id": "g1", "dir_id": "dir_ws_award", "tag_name": "金鸡奖", "tag_type": "val_generalized",
     "description": "夹具泛化标签", "status": "active"},
    {"tag_id": "s1", "dir_id": "dir_ws_source", "tag_name": "小说改编", "tag_type": "val_fixed",
     "description": "夹具固定标签", "status": "active"},
    {"tag_id": "s2", "dir_id": "dir_ws_source", "tag_name": "原创剧本", "tag_type": "val_fixed",
     "description": "夹具固定标签", "status": "active"},
]


def _write_websearch_gt(root: Path) -> Path:
    """写 gt/websearch.csv：tt0000001/2 各两条，tt0000003–6 各一条素材来源（6 片数据集的熔断用例用）。"""
```

`_write_dataset` 末尾调用 `_write_websearch_gt(root)`。真值内容：`tt0000001` =（素材来源，小说改编）、（获奖情况/荣誉，第33届中国电影金鸡奖最佳故事片奖）；`tt0000002` =（素材来源，原创剧本）、（获奖情况/荣誉，第20届模拟金鸡奖最佳导演奖）；`tt0000003` 到 `tt0000006` 各一条（素材来源，原创剧本）。

- [ ] **Step 2: 改运行器测试**（`tests/test_websearch_eval.py`）
  - `FakeWebSearchProducer.produce` 签名改为 `(self, spec, llm, embedder, trace=None, audit_out=None)`；`audit_out` 传入时按 v6 形态填一个 `directories` 列表（每条含 `dir_id`、`dir_name`、`keyword_source="custom"`、`tags` 为空列表、`dropped`、`elapsed_ms=5`、其余键给空值）。缺省产出改为：`tt0000001` = `s1`（小说改编，`dir_id="dir_ws_source"`、`tag_type="val_fixed"`）+ 泛化值行（`tag_id="g1"`、`tag_name="第33届中国电影金鸡奖最佳故事片奖"`、`dir_id="dir_ws_award"`、`tag_type="val_generalized"`）；`tt0000002` = `s2` + 泛化值行「第21届模拟金鸡奖最佳导演奖」；其余影片各一条 `s2`。
  - `websearch_setup` 的库改写为 `_WS_DIRS` + `_WS_TAGS`，起跑用的数据集名改为 `websearch`。
  - 生命周期类用例（并发上限、熔断、取消、删除守卫、重试、并行）保留，把涉及旧结果字段的断言改到新行形态（`directories`、`tags`）。
  - 删除旧 GT 对比与 `upgrade_websearch_report` 的用例（报告口径已由 Task 9 覆盖），新增：

```python
def test_run_completes_writes_directory_rows_and_metrics(websearch_setup):
    svc, _ = websearch_setup()
    run_id = svc.start("websearch", {"mode": "all"}, library=try_load_library(),
                       library_xlsx_path="x.xlsx", wait=True)
    rows = _raw_rows(svc, run_id)
    movie1 = next(r for r in rows if r["tt"] == "tt0000001")
    assert [d["dir_name"] for d in movie1["directories"]] == ["获奖情况/荣誉", "素材来源"]
    report = assemble_websearch_report([WebSearchMovieResult(**r) for r in rows],
                                       {**_read_meta(svc, run_id), "status": "succeeded"}, gt=_read_meta(svc, run_id)["gt"])
    assert report["summary"]["recall"] == pytest.approx(0.75)


def test_run_movie_groups_tags_without_audit_entry(websearch_setup):
    """审计里没有目录条目时，标签仍按自身 dir_id 归组（Review Focus）。"""
    fake = FakeWebSearchProducer(canned={"*": [_hit("s1", "小说改编", dir_id="dir_ws_source")]})
    fake.audit_on_produce = False
    svc, _ = websearch_setup(producer=fake)
    run_id = svc.start("websearch", {"mode": "all"}, library=try_load_library(), wait=True)
    row = _raw_rows(svc, run_id)[0]
    assert [d["dir_name"] for d in row["directories"]] == ["素材来源"]


def test_start_rejects_unknown_directory_in_gt(websearch_setup):
    (library_root().parent / "gt" / "websearch.csv").write_text(  # 覆盖夹具真值
        "movieId,dirName,tagName\ntt0000001,不存在的目录,某标签\n", encoding="utf-8")
    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError, match="不存在的联网目录：不存在的目录"):
        svc.start("websearch", {"mode": "all"}, library=try_load_library())


def test_start_rejects_closed_format_gt(websearch_setup):
    svc, _ = websearch_setup()
    with pytest.raises(EvalValidationError, match="不是联网评测真值文件"):
        svc.start("emotion", {"mode": "all"}, library=try_load_library())
```

（`_hit` helper 加 `dir_id`、`tag_type` 形参；`FakeWebSearchProducer` 加开关 `audit_on_produce: bool = True`；`test_start_rejects_unknown_directory_in_gt` 里的真值路径用该测试 `root` 夹具的目录，文件顶部补 `from tagplatform.services.tags.library import try_load_library`。）

- [ ] **Step 3: 改接口测试**（`tests/test_api_eval.py` 的 websearch 段）——`_CannedWebsearchProducer.produce` 加 `audit_out=None` 形参、产出行带 `dir_id` 与 `tag_type`；`_websearch_start_run` 的默认数据集改为 `websearch`；`_seed_dataset_and_library` 写入联网夹具库；`test_websearch_run_end_to_end` 断言 `schema_version == 3`、`summary` 含 `precision`、`recall`、`f1`，单片行带 `directories`。
- [ ] **Step 4: 跑测试确认失败**：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_websearch_eval.py -q` 和 `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -q -k websearch`
- [ ] **Step 5: 实现**
  - `start()`：`gt = load_websearch_gt(gt_file)`，为空抛 `EvalValidationError("…不是联网评测真值文件（表头应为 movieId,dirName,tagName）")`；真值里的目录名不在库的 `dir_online` 目录名集合里 → `EvalValidationError(f"真值文件里有标签库中不存在的联网目录：{', '.join(未知名称)}")`；可用影片取 `websearch_usable_movies(root, gt)`；固定值目录下不在标签清单里的名称记入 `mismatched`；`meta["gt"]` 按约定写入。
  - `_run_movie`：传入空的 `audit_out` 调 `produce`，用 `_movie_directories(produced, audit)` 组装行。
  - `_publish_live`、`_write_artifacts`：调用 `assemble_websearch_report(results, meta, gt=job.gt)`；`progress.jsonl` 的一行写 `tt`、`ok`、每个目录的产出数与被过滤数、`elapsed_ms`、`error`。
  - `retry()`：`gt=copy.deepcopy(new_meta.get("gt"))`，重建 job 时沿用。
  - 编排层：`create_websearch_run` 用 `scan_websearch_datasets` 判断数据集是否存在（不存在 → 404）；`get_websearch_run_report` 删除惰性升级，`schema_version` 不等于 3 时返回 410。
  - 清理 `WebSearchMovieResult` 的旧字段与 `_snapshot_gt`、`_gt_movies`、`_gt_names`。
- [ ] **Step 6: 跑测试确认通过**（Step 4 的命令）
- [ ] **Step 7: Commit** `git commit -m "feat(eval): 联网评测运行器接入新真值与按目录结果行"`

### Task 11: 评测页四级（前端）

**Files:**
- Modify: `frontend/src/api/evalWebsearch.ts`、`frontend/src/pages/websearch-eval/WebSearchEval.tsx`
- Create: `frontend/src/pages/websearch-eval/WebSearchRunDetail.tsx`、`frontend/src/pages/websearch-eval/WebSearchMovieDrawer.tsx`
- Test: `frontend/src/pages/websearch-eval/WebSearchEval.test.tsx`

**Interfaces:**
- Consumes: Task 10 的接口形状。
- Produces:
  - `WebSearchRunSummary`（前端类型）字段与 Task 10 的输出模型一致。
  - `WebSearchFlow = 'v5' | 'v6'`、`WebSearchKeywordSource = 'custom' | 'generated'`；`StartWebSearchRunRequest.policy` 增加 `websearch_flow?`、`websearch_keyword_source?`。
  - 起跑表单值类型 `WebSearchEvalFormValues` 增加 `flow: 'v5' | 'v6' | 'v6-custom' | 'v6-generated'`。

- [ ] **Step 1: 写失败测试**（重写 `WebSearchEval.test.tsx` 的夹具与用例；保留既有的并发计数、数据集根切换、取消、删除、重试用例的意图）
  - `总体列表按顺序展示九列`：表头依次为 开始时间、结束时间、数据集、状态、完成数量、精确率、召回率、F1、操作。
  - `流程默认选中「新流程·定制关键字」，起跑载荷带两个策略字段`：依次选择三项起跑，`startWebSearchRun` 收到的 `policy.websearch_flow` 与 `policy.websearch_keyword_source` 分别为（`v5`、不带）、（`v6`、`custom`）、（`v6`、`generated`）；三次都带 `search_provider: 'bocha'`。
  - `展开运行后显示目录指标表与单片列表`：总体详情里目录表三行数据与夹具一致；单片列表默认选中第一个目录，列含 精确率、召回率、F1、产出数、耗时；切换目录后数值随之变化。
  - `v6 运行的漏斗可展开被过滤标签`：点击「被过滤」后列出被过滤的标签名与原因。
  - `v5 运行不显示漏斗，耗时为空`。
  - `点击单片打开抽屉，按目录显示命中、漏检、多检`。
- [ ] **Step 2: 跑测试确认失败**：`cd frontend && npm test -- src/pages/websearch-eval/WebSearchEval.test.tsx`
- [ ] **Step 3: 实现**
  - 列表：列顺序按设计；运行中的行指标取实时报告，取不到显示为空；操作列为 详情、取消（运行中）、重试失败用例（条件同现有）、删除（终态）。
  - `WebSearchRunDetail`：顶部信息（运行 ID、流程、搜索引擎、标签库文件、模型、影片集）、不一致名称提示、目录指标表、漏斗与被过滤标签表、单片列表（目录用 `Tabs` 切换）、下载 report.md 与 metrics.csv 的入口。
  - `WebSearchMovieDrawer`：按目录分组显示命中、漏检、多检、被过滤。
  - 新建弹窗：`流程` 用 `Radio.Group`，三项为 现有流程、新流程·定制关键字、新流程·生成关键字，默认第二项；起跑时映射为两个策略字段。保留搜索服务商。
  - `WebSearchEval.tsx` 里的轮询、并发提示、取消、重试、删除逻辑保持不变，只替换列表列与报告区。
- [ ] **Step 4: 跑测试与类型检查**：同上测试命令；`npm run build`
- [ ] **Step 5: Commit** `git commit -m "feat(ui): 联网评测页重构为列表、总体详情、单片列表与单片抽屉"`

### Task 12: 旧记录清理与文档

**Files:**
- Delete: `data/outputs/eval/websearch/run-20261217-051440-dc53`、`data/outputs/eval/websearch/run-20261217-052947-a3e7`（合并回 main 后在主检出执行）
- Modify: `README.md`（模式表与联网搜索一节）、`docs/design.md`（3.3.5 节）

- [ ] **Step 1: 合并回 main 后，先列出再删除**：`ls data/outputs/eval/websearch/`，确认只有上述两个目录，然后 `rm -rf` 这两个目录。
- [ ] **Step 2: 更新 README**——模式表的联网搜索一行改为：遍历 `dir_online` 目录，v6 为“关键字检索 → 带资料引用的标签归纳 → 按引用还原证据”，并说明评测可选 v5。
- [ ] **Step 3: 更新 `docs/design.md` 3.3.5**——按设计文档第 3 节改写流程说明，保留 v5 的一段作为“现有流程”。
- [ ] **Step 4: 跑全量测试**——`PYTHONPATH=src .venv/bin/python -m pytest -q` 与 `cd frontend && npm test` 全部通过。
- [ ] **Step 5: Commit** `git commit -m "docs: 联网标签 v6 流程说明"`

### Task 13: 数据准备（转换真值、替换标签库）

需要运行中的服务。两步都会改动数据，执行前把即将改动的数量告诉用户。

- [ ] **Step 1: 转换真值**——数据集根目录取联网评测页显示的「当前生效」路径，然后 `PYTHONPATH=src .venv/bin/python scripts/convert_websearch_gt.py <数据集根>`。预期输出：获奖情况/荣誉 141 行、素材来源 120 行，去掉 影视作品改编 11、真实人物传记改编 6、舞台剧改编 3。联网评测页的数据集列表出现 `websearch`。
- [ ] **Step 2: 展示待删除行数**——调用 `GET /api/v1/tags/clear-preview`，把五张表的行数告诉用户。
- [ ] **Step 3: 清空并导入**——标签管理页执行清空，再导入 `docs/movietags-online.xlsx`。
- [ ] **Step 4: 验证**——目录列表含 属性类标签、内容类标签 两个一级目录和 获奖情况/荣誉、素材来源 两个 `dir_online` 目录；标签 16 条。打标页新建联网任务时，「标签目录」下拉里出现这两个联网目录。
