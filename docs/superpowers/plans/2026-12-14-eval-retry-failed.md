# 评测失败用例原地重试(三形态)Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 终态评测 run 上原地重跑失败片与未跑余量片(三形态),成功后报告回到全量口径;支持重复重试与崩溃自愈。

**Architecture:** 三服务各加 `retry()` 入场方法(守卫→锁内终判/cap/翻转→归档旧正典→live 播种→worker 带 `retry_ctx` 种子重跑);共享 worker 链仅四处带守卫挂钩,起跑路径行为不变。API 三路由 409/400 映射对齐 rereview;前端历史行内按钮复用多卡轮询。

**Tech Stack:** Python/FastAPI(后端文件型存储)、React 18 + antd + vitest(前端)。

**Spec:** docs/superpowers/specs/2026-12-14-eval-retry-failed-design.md(裁定 D1-D5 + Q1-Q4 全在其中,本计划按 spec 行文,不再复述理由)

## Global Constraints

- worktree 内测试必须 `PYTHONPATH=src .venv/bin/python -m pytest ...`(否则静默测主检出);前端类型检查必须 `npm run build`(tsc -b,`npx tsc --noEmit` 空转)。
- **起跑路径行为不变红线**:三形态 job 的 `retry_ctx` 字段默认 None,共享函数挂钩全部带 `if job.retry_ctx:` 守卫;既有测试(除本计划显式新增)零改动、零删除。
- 错误映射**对齐 rereview 实际代码**(orchestration/eval.py:1074-1086):`RunBusyError → 409`,`EvalValidationError → 400`。
- meta 新键全增量;顶层既有键只许动 `status`/`retries`/`error`(入场清 error);归档目录 `retries/attempt-{N}/` 深度 3(root/run_id/retries/attempt-N),history 扫描 glob 深度 2 不受影响。
- 状态词汇表不加新状态(succeeded/aborted/cancelled 照 converge 结果);cap 准入与 start 完全同口径(锁内 + 对端 probe tuple 合计)。
- 守卫文案(spec §4.2/§4.3 原文,测试断言 match 子串):库指纹「库文件已变更或缺失」、守卫包「无起跑指纹」、模型「模型已变更」、空集「无可重试用例」、活 run「运行中」。
- 前端三页 in-file 实现,不跨页 import(沿用 ActiveRunCard 迁移约定)。
- 三形态×复制是主线(spec 与仓内既有裁定):不做跨形态抽象去重;Task 3/4 复制 Task 2 的模式,差异在各自 task 钉死。

## Review Focus

(每条已映射到 owning task 的测试步骤)

1. **归档-读侧窗口**:入场挪走 raw/report 瞬间,movies/report 端点按「该源缺失」容错回落 live 播种,不 500 → Task 5 步骤「读侧回落」。
2. **双开重试**:连续两次 retry,第二次锁内见 running 被拒,不双 worker → Task 2/3/4 准入矩阵。
3. **total 口径**:重试终态 meta 的 `done ≤ total` 且 `total = 源 run total`(重试集大小不是 total——Q1 发现的坏数据坑)→ Task 2/3/4 合并终态测试。
4. **meta.retries 链**:重复重试 attempt 号单调、每条回填 finished_at/outcome/n_recovered → Task 2/3/4 重复重试测试。
5. **守卫不误放行**:老 run 缺键/库 md5 不符/模型不符分别被拒,不产出混源报告 → Task 2/3/4 守卫矩阵。

---

### Task 1: 守卫包补记(三形态起跑 meta 键)

**Files:**
- Modify: `src/tagplatform/services/eval/service.py:507-535`(closed meta 构造)
- Modify: `src/tagplatform/services/eval/open_service.py:347-470`(start 签名 + meta 构造)
- Modify: `src/tagplatform/services/eval/websearch_service.py:327-470`(同)
- Modify: `src/tagplatform/orchestration/eval.py:1033-1041`(open start 调用点)、`:1218-1229`(websearch start 调用点)
- Test: `tests/test_closed_eval.py`、`tests/test_open_eval.py`、`tests/test_websearch_eval.py`

**Interfaces:**
- Produces(meta 键,Task 2/3/4 的守卫与重建消费):
  - closed:`meta["dataset_root"]`(start 实参 root 值)、`meta["tag_universe"]`(与 job.tag_universe 同一 sorted 列表);
  - open:`meta["library"]` 增条件键 `xlsx_path`/`xlsx_md5`、`meta["dataset_root"]`、`meta["policy"]` = `asdict(policy)` 除 `generation_batch`(超集兼容,现有 4 键保留)、`meta["film_reference_tags"]`(实参非空才记,原样 dict);
  - websearch:`meta["library"]` 增条件键 `xlsx_path`/`xlsx_md5`、`meta["dataset_root"]`。
- Produces(服务签名):open/websearch `start(...)` 增 keyword 形参 `library_xlsx_path: str | None = None, library_xlsx_md5: str | None = None`(样式对齐 closed 现有形参,service.py:334-336)。

- [ ] **Step 1: 写失败测试(三形态各一)**

`tests/test_closed_eval.py`:`test_start_meta_records_guard_package` —— start(wait=True) 后读盘上 meta.json,断言含 `dataset_root`(== 起跑 root)与 `tag_universe`(== job 口径的 sorted 列表,可直接断言为 list 且元素即库∩gt)。
`tests/test_open_eval.py`:`test_start_meta_records_guard_package` —— 断言 meta.library 含 xlsx_path/xlsx_md5(md5 == orchestration `_file_md5` 同式,测试内直接 `hashlib.md5(Path(xlsx).read_bytes()).hexdigest()` 比对)、`dataset_root`、`policy` 含 GenerationPolicy 全字段键(max_tags/min_confidence/dir_ids/allow_new_tags/max_tags_per_dir/search_provider/web_memes_enabled/web_memes_provider,无 generation_batch)、传 film_reference_tags 时逐键相等。
`tests/test_websearch_eval.py`:`test_start_meta_records_guard_package` —— xlsx_path/xlsx_md5/dataset_root 三键断言。

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py::test_start_meta_records_guard_package tests/test_open_eval.py::test_start_meta_records_guard_package tests/test_websearch_eval.py::test_start_meta_records_guard_package -q`
Expected: 3 FAIL(KeyError/断言差)

- [ ] **Step 3: 实现**

closed meta 构造处加两键(`tag_universe` 用 start 里已算的 `sorted(library_ids & gt_tags)` 同一变量);open/websearch start 加形参、meta 加键(条件键样式抄 closed service.py:496-502);两处 orchestration 调用点传 `library_xlsx_path=library_xlsx_path, library_xlsx_md5=_file_md5(library_xlsx_path)`(orchestration/eval.py:541 已有该函数)。open 的 `meta["policy"]` 由现 4 键改为 `{k: v for k, v in asdict(context.policy).items() if k != "generation_batch"}`。

- [ ] **Step 4: 跑测试确认通过,并跑三形态全量**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py tests/test_open_eval.py tests/test_websearch_eval.py -q`
Expected: 全 PASS(既有零红)

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/ src/tagplatform/orchestration/eval.py tests/
git commit -m "feat(eval): 起跑补记守卫包(三形态 dataset_root/库指纹/policy 全量)"
```

### Task 2: closed retry 服务层(入场协议 + retry_ctx 挂钩 + 合并终态)

**Files:**
- Modify: `src/tagplatform/services/generation/closed/run_config.py`(新增 `config_from_meta`)
- Modify: `src/tagplatform/services/eval/service.py`(`_RetryCtx`/`_EvalJob.retry_ctx`/`retry()`/worker 挂钩)
- Test: `tests/test_closed_eval.py`

**Interfaces:**
- Consumes: Task 1 的 meta 键(dataset_root/tag_universe/library.xlsx_path/xlsx_md5)。
- Produces:
  - `config_from_meta(meta_config: dict) -> ClosedRunConfig`(run_config.py,`meta_config` 的逐键逆映射;权重串经 `parse_weight_triple`);
  - `_RetryCtx`(frozen dataclass):`seed_results: tuple[MovieResult, ...]`、`total: int`、`live_order: tuple[str, ...]`、`scope: frozenset[str]`;
  - `_EvalJob.retry_ctx: _RetryCtx | None = None`;
  - `ClosedEvalService.retry(run_id: str, *, wait: bool = False) -> RunState`(wait=True join worker 后返回,镜像 start);
  - `_result_from_row(row: dict) -> MovieResult`(按 dataclass 字段过滤:行多 `gt` 键;无 `trace` 键 → None)。
- 共享挂钩(带守卫):`_worker` 的 results 初始化 = `list(job.retry_ctx.seed_results) if job.retry_ctx else []`;`_write_artifacts` 的 `total` = `job.retry_ctx.total if job.retry_ctx else len(job.movies)` 且 retry_ctx 存在时回填 `meta["retries"][-1]` 的 `finished_at=_now_iso()`/`outcome=status`/`n_recovered=sum(1 for r in results if r.tt in job.retry_ctx.scope and r.ok)`。

- [ ] **Step 1: 写失败测试(准入矩阵 + 播种 + 合并 + 重复重试 + 词汇表)**

夹具:沿用现有「注入失败」模式(test_closed_eval.py:227-240 的 failed_calls 注入式 fake;first-run 失败/second-run 成功用可重置的 fake)。测试清单(test_closed_eval.py 追加):

- `test_retry_admission_running_rejected`:活 run 注册表内 → `EvalValidationError` match「运行中」;
- `test_retry_crashed_residual_admitted`:终态 run 起跑后手工把盘上 meta.json status 改回 "running" 且从注册表语境外调用(服务无此 run)→ retry 放行(崩溃残留口径);
- `test_retry_guard_library_md5_mismatch`:改 xlsx 内容 → match「库文件已变更或缺失」;
- `test_retry_guard_model_mismatch`:改盘上 meta.llm_model → match「模型已变更」;
- `test_retry_guard_legacy_run_missing_keys`:删 meta 的 dataset_root/tag_universe 键 → match「无起跑指纹」;
- `test_retry_empty_scope`:全 ok 的 succeeded run → match「无可重试用例」;
- `test_retry_cap_busy`:对端 probe 占满(镜像现有 cap 测试 :743 的搭法)→ `RunBusyError`;
- `test_retry_double_call_rejected`:入场成功(wait=False)后立即二次 retry → match「运行中」;
- `test_retry_seeds_live`:入场(wait=False)后读 live.json == ok 行集(_result_rows 同形);
- `test_retry_merges_and_recomputes`:2 片失败起跑 → retry(producer 转成功,wait=True)→ run_id 不变;终态 status=succeeded、failed=0、done=total;raw_results 救回行 ok 且带 produced;报告三件套重算(banner failed=0);`retries/attempt-1/` 含旧 raw_results(2 失败行)/meta 副本/旧 report.json;`meta["retries"][0]` 含 attempt=1/scope/n_recovered=2/outcome/finished_at;llm_raw 成功片文件原地仍在;
- `test_retry_total_from_source`:ABORT_CONSECUTIVE 起跑得 aborted(done<total)→ retry 补余量 → 终态 `total == 源 meta total` 且 done==total(不是重试集大小);
- `test_retry_repeated_attempts`:对仍留失败的终态再 retry → `retries/attempt-2/` 存在、`meta["retries"]` 长 2、attempt 号 1,2;
- `test_retry_registry_counts`:入场时 `get(run_id)` 返回 done==len(ok 行)/failed==0/total==源 total/started_at==原值;wait=True 终态与盘上 meta 一致;
- `test_retry_cancel_midway`:重试中 cancel → 终态 cancelled(词汇表照旧),归档完好;
- `test_config_from_meta_roundtrip`:`meta_config(config_from_meta(meta_config(resolve_eval_config(settings, None)))) == meta_config(resolve_eval_config(settings, None))`(等值 round-trip)。

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py -q -k retry`
Expected: 全 FAIL/ERROR(无 retry 属性)

- [ ] **Step 3: 实现 retry() + 挂钩**

`retry()` 按序(spec §4.3 两段式):锁外——路径守卫(镜像 `get` 的 root/name 校验)→ meta.json 可读 → 守卫(xlsx 路径存在+md5 相等;`getattr(self._llm, "model", "")`/`getattr(self._embedder, "name", "")` 与 meta 留痕相等;dataset_root/tag_universe/config 键在;dataset_root 目录在)→ 行集读取(raw_results.json → live.json 回落,复用 `_movies_read` 的容错条件)→ ok 行集与重试集(`{row tt: not row["ok"]}` ∪ `meta["movies"]["ids"] − 行集 tts`,按 ids 序)。锁内——终判(注册表有且 running → 拒;否则放行)→ cap(probe 同 start)→ RunState 复活(done=len(ok),failed=0,total=meta["total"],started_at=meta["started_at"],finished_at=None)+ cancel event + `_active_run_ids` 追加。锁外入场动作——归档(`retries/attempt-{N}/`,N=len(meta.get("retries",[]))+1:move raw_results.json/report.json/report.md/metrics.csv 各自 missing_ok 语义,meta.json copy)→ meta 覆写(status=running、retries 追加 `{attempt, started_at, scope, n_failed_then, n_pending_then, llm_max_inflight}`、error 键删除、盘上重写)→ live 播种(构造 job 后调 `self._publish_live(job, list(seeds))`)→ worker 线程(name=`closed-eval-retry-{run_id}`,wait=True 时 join)。入场后 `remember_library(库)`。
job 重建字段表照 spec §4.4:movies=重试集、gt=`{row["tt"]: row["gt"] for row in 行集}`(全行,不只 ok)、tag_universe=meta 键、concurrency=meta 键、started_at=原值、meta=覆写后 dict、dataset_root=meta 键、context=`load_assembly_context("closed", library=库, policy_json=json.dumps({"max_tags": config.max_tags}))` + `closed_config=config_from_meta(...)`、config 同前、modalities=meta["input_modality"] 三值映射(抄 start 的 `_MODALITY_SET`)、retry_ctx=_RetryCtx(...)。
`_result_from_row`:`{f.name: row[f.name] for f in dataclasses.fields(MovieResult) if f.name in row}`(**MovieResult,trace 行无键 → 缺省 None)。

- [ ] **Step 4: 跑测试确认通过 + 三形态全量**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_closed_eval.py -q`
Expected: 全 PASS(既有 61 + 新增,零红)

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/service.py src/tagplatform/services/generation/closed/run_config.py tests/test_closed_eval.py
git commit -m "feat(eval): closed 失败用例原地重试(入场协议/retry_ctx 合并终态)"
```

### Task 3: open retry 服务层(同构 Task 2 + policy/film 重建 + review 守卫)

**Files:**
- Modify: `src/tagplatform/services/eval/open_service.py`
- Test: `tests/test_open_eval.py`

**Interfaces:**
- Consumes: Task 1 的 open meta 键(policy 全量/film_reference_tags/xlsx 指纹/dataset_root);Task 2 的模式(`_RetryCtx`/`retry` 签名/入场协议,复制不抽象)。
- Produces:`OpenEvalService.retry(run_id: str, *, wait: bool = False) -> RunState`;`_OpenJob.retry_ctx: _RetryCtx | None = None`(open_service.py 内定义同名 `_RetryCtx`,字段同 Task 2,seed 类型 OpenMovieResult——复制主线,不跨模块 import)。
- 形态差异(钉死):
  - 守卫包完整性检查键换 open 集:dataset_root/library.xlsx_path+xlsx_md5/policy 全量/film_reference_tags(缺省空);
  - 行回构:`OpenMovieResult(**row)`(行 = asdict 全键,rereview 先例 open_service.py:1035);
  - 守卫加一项:当前 `{**review_calibre(self._settings, self._llm, self._review_client), "prompt_version": REVIEW_PROMPT_VERSION}` 与 `meta["review"]` 相等,不等 → match「模型已变更」;
  - job 重建:`policy = GenerationPolicy(**{k: v for k, v in meta["policy"].items()})`(meta 已除 generation_batch);`run_settings = self.settings.model_copy(update={"mtg_modalities": ",".join(meta["modalities"]), "mtg_scene_batch_size": meta["generation_batch"]["scenes"], "mtg_directory_batch_size": meta["generation_batch"]["directories"]})`;`context = load_assembly_context("open", json.dumps(asdict(policy)), library=库)`;`audit_dir = Path(open_eval_output_root)/run_id/"audit"`;`film_reference_tags = meta.get("film_reference_tags", {})`;
  - `_publish_live` 挂钩:行集顺序/过滤源改 `job.retry_ctx.live_order if job.retry_ctx else job.movies`(种子结果入场时播种进 `job.live`,播种 = 构 job 后调一次 `_publish_live(job)`);
  - 重试集**只含 ok=False 行**(D5:review_error 行是 ok=True,天然进种子不进重试)。

- [ ] **Step 1: 写失败测试**

镜像 Task 2 清单(准入矩阵/播种/合并/total 口径/重复重试/cancel/注册表计数),另加:
- `test_retry_skips_review_error_rows`:构造 review_error 片(ok=True)→ 不进重试集,种子原样结转;
- `test_retry_guard_review_calibre`:改盘上 meta["review"] → match「模型已变更」;
- `test_retry_rebuilds_policy_and_film`:起跑带非默认 policy/film_reference_tags → retry 后重试片 spec 收到同一 policy/film(fake producer 断言入参);
- `test_retry_rereview_coexist`:retry 后对同 run 调 rereview 正常产出子 run(互不干扰)。

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_open_eval.py -q -k retry`
Expected: FAIL/ERROR

- [ ] **Step 3: 实现(复制 Task 2 模式 + 上述差异)**

- [ ] **Step 4: 跑测试确认通过 + open 全量**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_open_eval.py -q`
Expected: 全 PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/open_service.py tests/test_open_eval.py
git commit -m "feat(eval): open 失败用例原地重试(policy/film 重建/review 守卫)"
```

### Task 4: websearch retry 服务层(同构 + gt 快照 + live 报告形播种)

**Files:**
- Modify: `src/tagplatform/services/eval/websearch_service.py`
- Test: `tests/test_websearch_eval.py`

**Interfaces:**
- Consumes: Task 1 的 websearch meta 键;Task 2 模式。
- Produces:`WebSearchEvalService.retry(run_id: str, *, wait: bool = False) -> RunState`;`_WebSearchJob.retry_ctx`(同构)。
- 形态差异(钉死):
  - 守卫包完整性检查键换 websearch 集:dataset_root/library.xlsx_path+xlsx_md5(policy/gt 本就在 meta,不在守卫包新增项);
  - 行回构:`WebSearchMovieResult(**row)`;
  - job 重建:`policy = GenerationPolicy(**meta["policy"])`;`run_settings = self.settings.model_copy()`;`context = load_assembly_context("websearch", json.dumps(asdict(policy)), library=库)` 后 `replace(context, producer=WebSearchProducer(settings=run_settings))`(抄 start,websearch_service.py:396-402);`gt = copy.deepcopy(meta.get("gt"))`;
  - `_publish_live` 挂钩:同 Task 3(live_order);播种 = 种子进 `job.live` 后调 `_publish_live(job)`(live.json 是报告形 dict,读侧 get_websearch_run_report 回落它);
  - 无模型守卫差异(llm/embedding 两键同 Task 2;无 review 段)。

- [ ] **Step 1: 写失败测试**

镜像 Task 2 清单,另加:
- `test_retry_rebuilds_gt`:带 gt 快照起跑 → retry 后终态报告 GT 段口径与源一致(指标不漂);
- `test_retry_live_seeded_report_shape`:入场后 live.json 是 dict 且 schema_version == `WEBSEARCH_REPORT_SCHEMA_VERSION`,含结转 ok 行(读侧回落可用)。

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_websearch_eval.py -q -k retry`
Expected: FAIL/ERROR

- [ ] **Step 3: 实现(复制 Task 2 模式 + 上述差异)**

- [ ] **Step 4: 跑测试确认通过 + websearch 全量**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_websearch_eval.py -q`
Expected: 全 PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/services/eval/websearch_service.py tests/test_websearch_eval.py
git commit -m "feat(eval): websearch 失败用例原地重试(gt 快照重建/live 报告形播种)"
```

### Task 5: API 三路由 + orchestration handlers

**Files:**
- Modify: `src/tagplatform/orchestration/eval.py`(closed/open/websearch retry handlers)
- Modify: `src/tagplatform/api/routers/eval.py`(closed `:312` cancel 旁、open `:498` rereview 旁、websearch `:636` cancel 旁)
- Test: `tests/test_api_eval.py`

**Interfaces:**
- Consumes: Task 2/3/4 的 `service.retry(run_id) -> RunState`。
- Produces:
  - orchestration:`retry_closed_run(service, run_id) -> RunStateOut`、`retry_open_run(...)`、`retry_websearch_run(...)`——映射抄 rereview(orchestration/eval.py:1074-1086):`RunBusyError → 409`、`EvalValidationError → 400`(各形态异常类 import 同各自 start handler);state → RunStateOut 转换抄相邻 get handler;
  - 路由:`POST /runs/{run_id}/retry` ×3(`response_model=RunStateOut`,鉴权/前缀随各 router 现状)。

- [ ] **Step 1: 写失败测试**

`tests/test_api_eval.py` 追加:
- `test_retry_route_closed/open/websearch`:起跑造失败片 → POST retry → 200 body 是 RunState 形(status=running,run_id 同);GET runs/{id} 同步 running;
- `test_retry_route_busy_409`:cap 占满 → 409;
- `test_retry_route_guard_400`:改库文件 → 400 明细;
- `test_retry_readside_fallback_after_admission`(Review Focus #1):POST retry(wait=False 语义,worker 在跑)后立刻 GET `runs/{id}/movies` → 200 且行集 == live 播种行(归档挪走 raw 后读侧回落不 500);open/websearch GET report → live 报告 200;closed GET report → 404(同普通 running closed run)。

- [ ] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -q -k retry`
Expected: FAIL(404 路由不存在)

- [ ] **Step 3: 实现 handlers + 路由**

- [ ] **Step 4: 跑测试确认通过 + api 全量**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_api_eval.py -q`
Expected: 全 PASS

- [ ] **Step 5: Commit**

```bash
git add src/tagplatform/orchestration/eval.py src/tagplatform/api/routers/eval.py tests/test_api_eval.py
git commit -m "feat(api): 三形态失败用例重试端点(409/400 映射对齐 rereview)"
```

### Task 6: closed 前端(历史行内按钮 + 轮询接入)

**Files:**
- Modify: `frontend/src/api/eval.ts`(getRun/cancelRun 旁)
- Modify: `frontend/src/pages/closed-eval/ClosedEval.tsx`(历史表格行操作 + beginPolling 接入)
- Test: `frontend/src/pages/closed-eval/ClosedEval.test.tsx`、`frontend/src/api/eval.test.ts`

**Interfaces:**
- Consumes: Task 5 的 `POST /api/v1/eval/closed/runs/{id}/retry`;页面现有 `beginPolling(runId)`(ClosedEval.tsx:550)与历史刷新(`refreshRuns`)。
- Produces:`retryRun(runId: string): Promise<RunStatus>`(eval.ts,apiFetch POST,样式抄 cancelRun :374)。

- [ ] **Step 1: 写失败测试**

- `frontend/src/api/eval.test.ts`:`retryRun` 发 POST 到 `/api/v1/eval/closed/runs/{id}/retry` 并透传 RunStatus(mock fetch);
- `ClosedEval.test.tsx`:历史行「重试失败用例」按钮显隐——非 running 且 failed>0 显;非 running 且 done<total 显(aborted/interrupted);running 隐;无可重试(succeeded 且 failed=0 且 done=total)隐。点击:mock retryRun resolve RunStatus → 断言 beginPolling 被接管(轮询集合含该 id)/历史刷新;reject(409 文案)→ message.error 出现。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npx vitest run src/pages/closed-eval/ClosedEval.test.tsx src/api/eval.test.ts`
Expected: FAIL(无 retryRun/按钮)

- [ ] **Step 3: 实现**

`retryRun` 一函数;历史表格行操作列(现有删除按钮旁)加 Button(size="small",loading 态),显隐条件 `row.status !== 'running' && (row.failed > 0 || (row.done ?? 0) < (row.total ?? 0))`(字段名以页面 RunSummary 本地类型为准);onClick → `retryRun(run_id).then(s => { beginPolling(s.run_id); void refreshRuns() }).catch(err => message.error(err instanceof Error ? err.message : '重试失败'))`。

- [ ] **Step 4: 跑测试确认通过 + 页面全量**

Run: `cd frontend && npx vitest run src/pages/closed-eval/ src/api/eval.test.ts && npm run build`
Expected: 全 PASS + tsc 干净

- [ ] **Step 5: Commit**

```bash
git add frontend/src/api/eval.ts frontend/src/pages/closed-eval/ frontend/src/api/eval.test.ts
git commit -m "feat(web): closed 评测历史行内重试失败用例按钮"
```

### Task 7: open 前端(同构 Task 6)

**Files:**
- Modify: `frontend/src/api/evalOpen.ts`
- Modify: `frontend/src/pages/open-eval/OpenEval.tsx`
- Test: `frontend/src/pages/open-eval/OpenEval.test.tsx`、`frontend/src/api/evalOpen.test.ts`

**Interfaces:**
- Consumes: `POST /api/v1/eval/open/runs/{id}/retry`;页面现有 beginPolling/历史刷新(与 Task 6 同构,函数名以 OpenEval.tsx 现状为准)。
- Produces: `retryRun(runId: string): Promise<RunStatus>`(evalOpen.ts)。

- [ ] **Step 1: 写失败测试**(同构 Task 6 两件:api 路径 `/api/v1/eval/open/...`;按钮显隐/接入/toast)

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npx vitest run src/pages/open-eval/OpenEval.test.tsx src/api/evalOpen.test.ts`
Expected: FAIL

- [ ] **Step 3: 实现**(复制 Task 6 模式)

- [ ] **Step 4: 跑测试确认通过 + 页面全量**

Run: `cd frontend && npx vitest run src/pages/open-eval/ src/api/evalOpen.test.ts && npm run build`
Expected: 全 PASS + tsc 干净

- [ ] **Step 5: Commit**

```bash
git add frontend/src/api/evalOpen.ts frontend/src/pages/open-eval/
git commit -m "feat(web): open 评测历史行内重试失败用例按钮"
```

### Task 8: websearch 前端(同构 Task 6)

**Files:**
- Modify: `frontend/src/api/evalWebsearch.ts`
- Modify: `frontend/src/pages/websearch-eval/WebSearchEval.tsx`
- Test: `frontend/src/pages/websearch-eval/WebSearchEval.test.tsx`、`frontend/src/api/evalWebsearch.test.ts`

**Interfaces:**
- Consumes: `POST /api/v1/eval/websearch/runs/{id}/retry`;页面现有 beginPolling/历史刷新。
- Produces: `retryRun(runId: string): Promise<RunStatus>`(evalWebsearch.ts)。

- [ ] **Step 1: 写失败测试**(同构 Task 6,api 路径 `/api/v1/eval/websearch/...`)

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npx vitest run src/pages/websearch-eval/WebSearchEval.test.tsx src/api/evalWebsearch.test.ts`
Expected: FAIL

- [ ] **Step 3: 实现**(复制 Task 6 模式)

- [ ] **Step 4: 跑测试确认通过 + 页面全量**

Run: `cd frontend && npx vitest run src/pages/websearch-eval/ src/api/evalWebsearch.test.ts && npm run build`
Expected: 全 PASS + tsc 干净

- [ ] **Step 5: Commit**

```bash
git add frontend/src/api/evalWebsearch.ts frontend/src/pages/websearch-eval/
git commit -m "feat(web): websearch 评测历史行内重试失败用例按钮"
```

### Task 9: 全量回归门

**Files:**
- 无新代码;只跑门 + 必要的红修(红修须回报原因,不许跳过)

- [ ] **Step 1: 后端全量**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests -q`
Expected: 全 PASS(基线 1246 passed/1 skipped + 本特性新增)

- [ ] **Step 2: 前端全量 + 类型门**

Run: `cd frontend && npx vitest run && npm run build`
Expected: 全 PASS(基线 361 + 新增)+ tsc 干净

- [ ] **Step 3: Commit(仅当有红修)**

```bash
git add -A && git commit -m "fix(eval-retry): 全量回归红修"
```
