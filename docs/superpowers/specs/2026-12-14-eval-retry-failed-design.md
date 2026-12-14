# 评测失败用例原地重试(三形态)设计

状态:终稿(2026-12-14;D1-D5 拍板见 §2,builder check Q1-Q4 裁定/拍板
见 §9——Q2=a 历史行内入口,Q4=a 模型身份守卫)。

## 1. 动机与目标

评测 run 终态后,失败片(`ok=False`)与未跑余量片(aborted/cancelled/interrupted 的
`done < total`)使报告样本缩水:closed 报告只把 ok 片构造成 ClosedSample
(report.py:148「每部 ok 片一条 ClosedSample——失败片 produced 已清空,只进
failed_movies」),失败率 >10% 触发小样本警示,跨 run 横比不可辨。典型成因是
端点抖动/限流——重跑整轮浪费,失败片补齐即可。

**目标**:终态 run 上点击「重试失败用例」,原 run 原地重跑失败片与未跑余量片,
成功后报告回到全量口径。三形态(closed/open/websearch)一致支持。

**非目标/反目标**:
- 不做子 run 衍生(D1 裁定 B,理由见 §2);
- 不做重试时改配置/换库——守卫包钉死口径,想改配置 = 重跑全量;
- rereview 前端按钮维持不在(open 重评审 API-only 现状不变);
- 归档产物(retries/attempt-N/)不提供下载端点;历史列表不加「已重试」徽标。

## 2. 已裁定分歧点(2026-12-14 用户拍板)

| # | 分歧点 | 裁定 |
|---|---|---|
| D1 | 形态 | **B:原 run 重写**(非子 run)。rereview 另存的动机是新旧评审并排比较,旧评审是对照臂必须留;retry 是补全同一次测量,旧失败行是端点噪声,无可比性诉求。附带红利:旁路产物(llm_raw/produced/audit)零拷贝(失败片本就没有这些文件,重试成功按位新增,无覆写冲突);历史零膨胀。 |
| D2 | 口径保真 | **a:版本守卫**。重试时重建装配上下文,校验库文件指纹一致,不符明确拒绝。库 version 每次加载随机不可比对(library_xlsx 指纹语义,orchestration/eval.py:542 注释)——**唯一可靠守卫信号 = xlsx 文件 md5 + 路径**。起跑补记守卫包(§4.1)。 |
| D3 | 重试范围 | **失败 ∪ 未跑**:`ok=False` 行集 ∪ `meta.movies.ids − 行集 tts`(aborted/cancelled/interrupted 的余量片一并补齐)。 |
| D4(B-b) | 终态语义 | **沿用普通 run 词汇表**:converge 结果照写 succeeded/aborted/cancelled,failed 计数 = 重试后仍失败数。**支持重复重试**:attempt 归档链 + meta.retries 留痕(§4.5)。 |
| D5 | open 失败二分 | retry 只管 `ok=False`(produce 失败);评审失败(`review_error`)继续走 rereview,互不扩张。 |

## 3. 现状盘点(侦察结论)

- **失败语义**:三形态片级失败行(`ok=False, error, 产出清空`)进
  raw_results.json;片内已有 `1+RETRY_PER_MOVIE` 次在跑重试,连败
  ABORT_CONSECUTIVE 片才 aborted。meta 记 status/done/total/failed。
- **读侧门控是文件存在性,不是状态门控**:`_movies_read` 回落序
  raw_results.json → live.json(orchestration/eval.py:606-629);open/websearch
  报告读侧 report.json → live.json(报告形 live);closed 报告读侧仅
  report.json(running 时 404,现状)。→ 入场时把旧正典归档挪走后,重试中的
  run 对所有既有读路径呈现**普通 running run 的文件形态**,读侧零改动。
- **run 目录骨架纪律**:起跑 meta 先行落盘 status=running(进程中断可被历史
  扫描标 interrupted);live.json 起跑写空集。retry 入场沿用同一纪律(§4.3)。
- **注册表**:in-memory `_runs`/`_cancel_events`/`_active_run_ids`
  (copy-on-write 元组),单进程语义。终态 run 的 RunState 留在注册表(get 可
  查);跨进程重启后 run 只存在于盘上(history 扫描)。
- **守卫现状**:closed meta 有条件键 library.xlsx_path/xlsx_md5
  (service.py:496-502);open/websearch meta 只有 version/n_dirs/n_tags
  (open_service.py:443, websearch_service.py:437)——**无指纹**。closed
  meta 无 dataset_root/tag_universe;open meta 的 policy 只记 4 键子集
  (dir_ids/min_confidence/allow_new_tags/max_tags_per_dir,GenerationPolicy
  反解不全),film_reference_tags 只随 job 不落 meta(open_service.py:232,
  815 经 spec 注入影响 produce);websearch meta 的 policy 是全量
  asdict(除 generation_batch)、gt 快照已全量在 meta。
- **行回构先例**:rereview 用 `OpenMovieResult(**row)`(open 行=asdict 全键,
  open_service.py:1035);closed 行多 gt 键 + 条件 trace 键(需按 dataclass
  字段过滤);websearch 行 = asdict(WebSearchMovieResult) 全键。

## 4. 技术设计

### 4.1 起跑补记(守卫包)——三形态 meta 新增键

全部为**增量新键**,读侧无感(老 run 缺键 = 拒绝重试,见 §4.2):

| 形态 | 补记键 | 用途 |
|---|---|---|
| closed | `dataset_root`(start 实参 root)、`tag_universe`(sorted(library_ids∩gt_tags)) | 重试装配/报告口径重建 |
| open | `library.xlsx_path` + `library.xlsx_md5`(条件键,样式对齐 closed)、`dataset_root`、`policy` 扩为全量 `asdict(GenerationPolicy)`(除 generation_batch,加键不删键的超集兼容)、`film_reference_tags`(非空才记) | 守卫 + policy/film 重试重建 |
| websearch | `library.xlsx_path` + `library.xlsx_md5`、`dataset_root` | 守卫(policy/gt 已全量在 meta) |

xlsx_path/xlsx_md5 由编排层在 start 处已有(library_xlsx_path 实参,
_file_md5 同源)传入——服务层 start 签名增加对应形参(镜像 closed 现有
library_xlsx_path/md5 的传入方式)。

### 4.2 版本守卫(重试入场校验)

retry 入场时(锁外,重活先行):

1. **库指纹**:源 `meta.library.xlsx_path` 存在且可读,且
   `md5(文件) == meta.library.xlsx_md5` → `library_from_xlsx(bytes)` 重建库;
   文件缺失/md5 不符/无键 → `EvalValidationError`(422):
   「库文件已变更或缺失(<path>,指纹不符)——恢复原库文件或重跑全量评测」。
2. **模型身份守卫(Q4=a,2026-12-14 拍板)**:当前
   `getattr(self._llm, "model", "")` 与源 meta.llm_model、当前
   `getattr(self._embedder, "name", "")` 与源 meta.embedding_model 比对;
   open 另比当前 `review_calibre(settings, llm, review_client)` +
   `REVIEW_PROMPT_VERSION` 合成 dict 与源 meta["review"](与 start 落
   meta 时的合成同式)。任一不符 → 422:「模型已变更(X → Y)——重跑
   全量或恢复原端点配置」。守卫通过则 meta 顶层模型留痕天然仍准(值
   相等,顶层键零改动);llm_max_inflight **不守卫**(吞吐旋钮非输出
   口径),当轮值记入 retries 条目(§4.5)。
3. **守卫包完整性**:dataset_root(closed 另需 tag_universe;open 另需
   policy 全量/film_reference_tags 有据可查——缺省空)任一缺失 → 422:
   「该 run 无起跑指纹(早于重试特性),无法安全重试——请重跑全量评测」。
   (老 run 一律走此口拒绝;诚实失败优于无守卫的重试。)
4. **dataset_root 存在性**:目录不存在 → 422 早期明确(优于 worker 逐片失败)。
5. 上下文重建(校验通过后):
   - closed:`load_assembly_context("closed", library=库,
     policy_json={"max_tags": config.max_tags})`,`context.closed_config =
     config_from_meta(meta["config"])`(新增反解函数:三分组键 →
     ClosedRunConfig 字段,权重串经 parse_weight_triple);
   - open:`load_assembly_context("open", policy_json=json.dumps(
     meta["policy"]), library=库)`;
   - websearch:`load_assembly_context("websearch", policy_json=
     json.dumps(meta["policy"]), library=库)` 后
     `replace(context, producer=WebSearchProducer(settings=self.settings.
     model_copy()))`(镜像 start,websearch_service.py:396-402)。

### 4.3 retry 入场协议(三服务同形)

**校验序**(两段:锁外重活 → 锁内原子;失败不占活跃集合,与 start 同精神):

锁外(逐项,失败即抛,不持锁):
1. run_id 路径守卫(root/name 校验,镜像 rereview open_service.py:1008-1012);
2. meta.json 可读;
3. 版本守卫(§4.2:库指纹/守卫包/dataset_root);
4. 行集读取:raw_results.json → live.json 回落(复用 `_movies_read` 的容错
   语义;interrupted 崩溃 run 只有 live 部分行)→ **ok 行集**(结转)+
   **重试集** = {row.ok == False} ∪ {meta.movies.ids − 行集 tts};
   重试集空 → 422「无可重试用例:失败 0、余量 0」。

锁内(终判 + cap + 翻转一气呵成):
5. 终判:本进程注册表有该 run 且其 status == running → 拒「run 运行中」;
   否则 meta.status == running 视为**崩溃残留**(单进程语义:注册表无 =
   无活 worker)→ 放行(§4.6 崩溃自愈的入口);
6. cap 准入(与 start 完全同口径:自有活跃数 + 对端 probe tuple 合计
   ≥ eval_max_active_runs → RunBusyError/409,D6=A 先例原样适用);
7. RunState 复活/事件重建/活跃集合追加(见下)。

**锁内原子段**(防双开重试的根基):

- 终判:本进程注册表有该 run 且其 status == running → 拒「run 运行中」;
  否则 meta.status == running 视为**崩溃残留**(单进程语义:注册表无 =
  无活 worker)→ 放行(§4.6 崩溃自愈的入口);
- RunState 复活:status=running,done=len(ok 行集),failed=0(**重试轮从零
  计数**——终态写盘 done=len(results)/failed=sum(not ok) 与注册表累计天然
  一致),total=源 meta.total,started_at=**原 run started_at**(身份不变,
  轮次时间在 retries 条目),finished_at=None;
- `_cancel_events[run_id]` 重建;`_active_run_ids` 追加(不清场)。

**入场动作**(锁内翻转后、worker 拉起前,顺序钉死):

1. **归档**:`run_dir/retries/attempt-{N}/`(N = len(meta.retries)+1)←
   move raw_results.json + 报告三件套(report.json/report.md/metrics.csv,
   存在才移);meta.json **copy 留档**(随后覆写)。归档深度 3
   (root/run_id/retries/attempt-N/),history 扫描 `*/meta.json` glob 深度 2
   不受影响;files 白名单单段名,归档文件不经下载端点透出。
   归档一举两得:审计留痕 + 读侧文件门控自动切 live。
2. **meta 覆写**:status=running + `retries` 追加条目
   `{attempt, started_at, scope: [tts], n_failed_then, n_pending_then,
   llm_max_inflight}`
   (finished_at/outcome 由终态写盘回填,§4.5)+ 顶层 error 键清除
   (旧 error 是上一轮的;新轮 error 由 worker 终态按需写)。守卫包键
   (dataset_root/library 指纹/tag_universe/policy/film_reference_tags)
   原样保留——重复重试的守卫基线不变。
3. **live.json 播种**(镜像「起跑写空集」纪律,tmp+replace 原子):
   closed = ok 行集(行集形状);open/websearch = ok 行回构结果集
   **同时播种进 `job.live` 与 live.json**(报告形 live)——重试期间的 live
   报告含结转 ok 行 + 新完成片(§4.4 Q3 裁定)。
4. **worker 拉起**:job 重建(字段映射见 §4.4),retry_ctx 携带种子
   (§4.4 侵入边界),daemon 线程名
   `closed|open|websearch-eval-retry-{run_id}`。

closed 服务另在入场后 `remember_library(库)`(镜像 start:closed movies
端点名称回填的口径源随最近一次成功入场走)。

### 4.4 job 重建(三形态字段映射)

| _EvalJob/_OpenJob/_WebSearchJob 字段 | 重试来源 |
|---|---|
| run_id | 原值(不 _new_run_id) |
| movies | 重试集(保持源 meta.movies.ids 序) |
| gt | closed:行集反演(tt → row["gt"]);open:无;websearch:meta["gt"] deepcopy |
| tag_universe(closed) | meta["tag_universe"] |
| concurrency | meta["concurrency"](源 run 留痕值——口径可辨) |
| started_at | 原 run started_at |
| meta | 入场覆写后的 meta dict |
| dataset_root | meta["dataset_root"] |
| context | 守卫重建(§4.2) |
| config(closed) | config_from_meta(meta["config"]) |
| modalities(closed) | meta["input_modality"] → _MODALITY_SET |
| run_settings(open) | settings.model_copy(update={mtg_modalities, 批尺寸, detailed_audit?})(从 meta modalities/generation_batch 反推) |
| run_settings(websearch) | settings.model_copy()(镜像 start) |
| audit_dir(open) | run_dir/audit(旁路产物原地不动) |
| film_reference_tags(open) | meta["film_reference_tags"](缺省空) |

**行回构**:
- open:`OpenMovieResult(**row)`(rereview 先例);
- websearch:`WebSearchMovieResult(**row)`(行 = asdict 全键);
- closed:按 dataclass 字段过滤行(`{k: row[k] for k in fields if k in
  row}`——行多 gt 键;trace 键条件存在,缺 → None≠0「暂无」纪律保持:
  行无 trace 键回构为 None)。

**worker/终态的侵入边界(builder check Q1 裁定:最小增量挂钩,非零改动)**:

「`_converge/_worker/_write_artifacts` 原样复用」的字面断言不成立——
results 是 `_worker` 内局部空列表(service.py:787 等),`_write_artifacts`
写 `total=len(job.movies)`(= 重试集大小,会得出 done>total 的坏 meta),
open/websearch 的 `_publish_live` 按 `job.movies` 过滤行集(结转 ok 行进
不了 live 报告)。裁定:三形态 job 各加一个**可选 frozen 字段**
`retry_ctx: _RetryCtx | None = None`(默认 None——正常起跑路径行为不变),
统一携带:

- `seed_results: tuple`(ok 行回构的结果对象——worker 入口
  `results = list(job.retry_ctx.seed_results) if retry_ctx else []`);
- `total: int`(源 meta.total——`_write_artifacts` 的 total 取
  `retry_ctx.total if retry_ctx else len(job.movies)`,done=len(results)
  口径即正确);
- `live_order: tuple[str, ...]`(源 meta.movies.ids 序——open/websearch
  `_publish_live` 的行序/过滤源,live 报告**含结转 ok 行**(builder check
  Q3 裁定:与「重试中的 run 呈现普通 running run 形态」不变式一致——
  普通 running run 的 live 报告含全部已完成片,banner done=80/100 时
  明细也应是 80 片;closed 的 `_publish_live` 直写 results 列表,种子天然
  覆盖,无需此钩);
- `scope: frozenset[str]`(重试片集——`_write_artifacts` 终态回填
  `meta.retries[-1]` 的 finished_at/outcome/n_recovered(重试集中 ok 数),
  仅 retry_ctx 存在时执行)。

`_converge` 本体零改动(连败计数/取消只作用于新片,种子行不进池)。
注册表计数零改动:入场设 done=len(seed)、failed=0,`_record_result` 增量
累加,终态与写盘天然一致。回归面 = 四个共享函数各一个带守卫的分支,
正常起跑路径 retry_ctx=None 行为不变;既有三形态全量测试(61/28/38)+
终段全量回归为门。

raw_results 行序 = 预置行(源序)+ 新行(完成序)。llm_raw/audit/produced
旁路产物原地:成功片不动,重试片按位新增(失败片本就没有)。

### 4.5 重复重试与 attempt 归档

- 终态写盘时回填 `meta.retries[-1]`:`{..., finished_at, outcome
  (succeeded/aborted/cancelled), n_recovered(重试集中 ok 数)}`;
- 下次重试 = 对新终态再入场(行集重新读取,重试集=新失败 ∪ 新余量),
  attempt N+1,归档链 retries/attempt-1..N+1 逐层累积;
- status 词汇表不加新状态(D4 裁定):重试自身连败 aborted / 取消 cancelled
  照写——归档保证旧证据不丢,meta.retries 讲清每轮归因。

### 4.6 崩溃自愈

入场把 meta 覆写为 status=running(沿用起跑纪律)→ 进程崩 → history 扫描
(注册表无此 run)标 interrupted(既有语义原样接住)。已归档的 raw_results
在 retries/ 下不丢;live.json 崩前 ok 行在。用户再点重试:锁内终判
「注册表无 + meta.status==running」= 崩溃残留 → 放行(§4.3),行集读取回落
live.json 拿到崩前 ok 行,attempt N+1 继续。无数据丢失、无死锁态。

### 4.7 API(三路由)

```
POST /eval/closed     /runs/{run_id}/retry
POST /eval/open       /runs/{run_id}/retry
POST /eval/websearch  /runs/{run_id}/retry
```

- 无请求体(守卫包自给自足,xlsx 路径来自源 meta,不请求传入);
- 响应:`RunStateOut`(GET /runs/{run_id} 同形)——前端与 start 同一条
  接入路径(进 activeRuns 轮询);
- 错误映射对齐 rereview handler(orchestration/eval.py:1074-1081):
  RunBusyError → 409(cap 满含对端);EvalValidationError → 422(非终态/
  守卫不符/老 run 无指纹/空集/材料不可读,文案带明细);
- orchestration 各形态 `retry_*_run(service, run_id)` handler;服务层
  `retry(run_id, wait=False)`(wait 供测试同步,镜像 start)。

### 4.8 前端(三页 in-file,不跨页共享组件)

**入口 = 历史表格行内按钮(Q2=a,2026-12-14 拍板)**:

- 显隐:历史行摘要**非 running** 且(failed>0 或 done<total)——单一
  入口覆盖终态与 interrupted 崩溃残留全态(§4.6 的 UI 入口闭环);
  报告面板按钮**不做**(有报告的终态 run 从历史行同样可达,双入口 =
  三页双份实现);
- 数据源:history 的 RunSummary(status/done/total/failed 现成字段);
- 交互:点击 → POST retry → 成功:响应 RunState → 复用 start 的轮询
  入口(activeRunIdsRef.add + upsert activeRuns,多卡面板出现该 run
  的卡);失败:message.error(409 上限/422 守卫明细,既有 toast 路径);
- 终态:轮询 tick 既有逻辑移除卡 + 刷历史 → 再开报告 = 全量新口径;
- 卡片即普通进行中卡(run 自己翻回 running,无新卡型);running 期间
  显隐条件天然排除按钮。

## 5. 兼容性

- 起跑补记键全增量;老 run(缺守卫包)拒绝重试,文案明确;
- 归档挪文件期间读侧竞态:move 为逐文件原子 rename,读侧回落序对缺失文件
  按该源缺失容错(与起跑写序非原子窗口同款既有容错口径);
- history 扫描/files 白名单/progress.jsonl(重试轮照常 append,不区分轮次)
  均不受影响;
- meta.retries 不透出任何 API 模型(暂缓);RunSummaryOut/RunStateOut 零改动
  (retry 响应复用 RunStateOut)。

## 6. 测试策略

- **各形态服务级**(`tests/test_closed_eval.py` 等):
  准入矩阵(运行中拒/崩溃残留放行/守卫不符拒/**模型身份不符拒**/老 run
  无指纹拒/空集拒/cap 满 RunBusyError);行回构 round-trip(closed gt/trace
  键过滤);播种(live=ok 行);合并终态(报告=全量口径、failed 重算、
  行序、**total=源值非重试集大小**);重复重试(attempt 归档链 +
  meta.retries 回填);崩溃自愈(meta running + 无注册表
  → 放行,再入场 live 回落);重试中 cancel/abort(词汇表照旧);旁路产物
  原地不动断言;wait=True 同步路径;
- **open 特有**:review_error 片不进重试集(D5);film_reference_tags/
  policy 全量补记 round-trip;retry 与 rereview 互不干扰;
- **websearch 特有**:gt 快照重建;live 报告形播种;
- **API 层**(`tests/test_api_eval.py`):三路由接线、错误映射(409/422)、
  跨形态 cap 合计(cap=1 对端占用时 retry 拒);
- **前端**(三页 .test.tsx):**历史行内按钮**显隐(非 running 且
  failed>0/done<total 显——含 interrupted;running/无可重试隐)、点击后
  卡片入 activeRuns、终态移除+历史刷新、409/422 toast。

## 7. 遗留与暂缓

- closed 报告读侧在重试中 404(同普通 running closed run 现状——live 明细走
  movies 端点;closed 无报告级实时视图,不本次补);
- meta.retries 的 API 透出与历史徽标;
- 归档产物下载端点;
- rereview 前端按钮(维持 API-only);
- 多 worker 部署的跨进程互斥(单进程语义,与现状一致);
- progress.jsonl 轮次标记(append 即可,归因走 meta.retries)。

## 8. 风险与对策

- **TOCTOU(锁外读 meta/行集 vs 锁内终判)**:校验序钉死「锁外重活 →
  锁内终判+cap+翻转」;终判同时查注册表活值,活 run 的竞态窗口由锁内
  status 检查关闭;
- **双开重试(双击/双页)**:锁内原子翻转,第二次点击见 status=running 拒;
- **归档-读侧窗口**:见 §5(既有容错口径);
- **cap 与对端 probe 良性竞态**:与 start 完全同款(eval-concurrent 2026-12
  spec 已裁定),不重开。

## 9. Builder check 裁定与待拍板(2026-12-14)

builder check(独立子代理,核对了设计引用的全部代码)报 4 问,分堆:

**已裁定入文(我的裁定)**:
- Q1 侵入边界:job 可选 `retry_ctx` 字段 + 四个共享函数带守卫的最小
  挂钩(§4.4)——「原样复用」的字面断言不成立(results 局部列表/
  total=len(job.movies)/live 过滤),已如实改写;
- Q3 重试期间 live 报告含结转 ok 行(§4.4,「普通 running run 形态」
  不变式的直接推论);
- 校验序编号矛盾(锁内步骤夹在锁外步骤间)→ §4.3 改两段式;
- open 行回构按字段过滤等小项:builder 自决,不阻塞。

**已拍板(2026-12-14)**:
- **Q2 重试按钮入口 = (a) 历史表格行内**(§4.8)——单一入口覆盖终态 +
  interrupted 崩溃残留,报告面板按钮不做;
- **Q4 守卫扩界 = (a) 模型身份守卫**(§4.2)——llm/embedding(open 另
  review calibre)入场比对,不符 422;llm_max_inflight 不守卫、记入
  retries 条目;守卫通过则顶层留痕天然仍准。
