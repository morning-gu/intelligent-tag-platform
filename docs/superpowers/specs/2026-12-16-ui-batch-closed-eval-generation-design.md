# 闭环评测与生成任务 UI 优化批次设计（2026-12-16）

四个独立优化：起跑配置摘要折叠+档位、生成任务删除、生成/评测配置分层、闭环立即取消。

## 意图与背景

- **摘要折叠**：闭环评测进行中卡片与报告卡上的「起跑配置」摘要（RunConfigSummary）常驻展开四组 Descriptions，占屏大；且不含输入档位（输入档位只在历史表格列）。新建评测弹窗已是三折叠面板且含输入档位（de812fd），不在本批范围。
- **生成任务删除**：生成任务（内容打标）无删除端点/按钮；评测三形态已有 `DELETE /runs/{id}`（终态删磁盘目录，活跃 409）先例可镜像。
- **配置分层**：生成任务创建表单暴露内部执行参数（合批 j/k、并发度、搜索引擎）；评测任务创建表单展示全部内部配置（消融实验用）——保留。生成侧只留对外配置。
- **立即取消**：闭环评测 cancel 只在影片之间检查（`_converge`），单片管线内部零检查点——取消后在途片要跑完整个管线（含 RETRY_PER_MOVIE 重试）才停。开放评测的取消语义（管线内密集协作检查点 + 在途调用跑完即停）是既有先例，闭环对齐。

## 目标 / 非目标

**目标**：见下面四节设计。
**非目标**：
- 不做 LLM 客户端流内逐 chunk 掐断——取消延迟以「当前在途调用结束」为界（用户拍板对齐开放评测语义）。
- 不删除生成 run 的已入库标签——删除只清磁盘 run 目录（DB 零写入红线同评测删除）。
- 生成任务（闭环打标）不加管线内取消——本次只做闭环评测。
- 不改新建评测弹窗三折叠面板结构；不动 antd 默认蓝主题。

## 拍板记录

- **D1 摘要落点**：卡片/报告摘要（用户拍板）；新建弹窗不动。
- **D2 字段切分**：保留特性开关（用户拍板）——热梗搜索/相似影片参考是业务特性开关保留；合批 j/k、并发度、搜索引擎隐藏走默认。**热梗默认搜索引擎 = 博查（用户拍板，覆盖组件原 initialValue=qianfan）**。
- **D3 取消粒度**：对齐开放评测协作检查点粒度（用户问「开放评测是怎么立即取消的」后拍板——开放评测即此语义：排队请求秒撤、在途调用跑完即停于下一检查点）；取消片**不记完成**（Claude 提案：保留重试补跑语义，badcase 不虚增失败数）。
- **D4 取消范围**：联网搜索评测一并对齐（用户拍板）——websearch_service 同款管线检查点 + 记账，三个评测页取消体验一致。

## 设计

### 1. 起跑配置摘要折叠 + 输入档位

**后端**（orchestration/eval.py）：
- `RunConfigOut` 增 `input_modality: str | None`；`get_run_config` 从 meta 顶层取 `input_modality`（2027-01 档位留痕键，老 run None → 「暂无」）。一次取数同时带 config 与档位。

**前端**（components/RunConfigSummary.tsx）：
- 外层改 antd `Collapse`（单面板，**默认收起**）；header：`起跑配置` + 输入档位 Tag（`MODALITY_LABELS` 中文映射：剧情 / 剧情+台词 / 剧情+台词+关键帧；None 不显示 Tag）。
- 展开体：现有四组分组渲染不动；档位行置顶（label 输入档位）。
- 兼容：config null（旧 run 未留痕）降级文案不变；档位来自同一端点的新字段，独立于 config 分组——有档位无 config 时收起态 header 照常显示 Tag。
- 进行中卡片（ActiveRunCard）与报告卡共用本组件，自动同款。

### 2. 生成任务删除

**后端**：
- orchestration/generation_runs.py 新增 `delete_generation_run(settings, run_id)`：路径守卫同评测先例——resolve 到 `generation_output_root` 下（防穿越），**不要求 meta 可读**；活跃判定 = meta 可读且 `status == "running"` → 409 带原因（meta 缺失/损坏 → 视作可删垃圾目录，评测 `EvalService.delete` 同款——半途崩溃的 run 目录正是删除要清理的对象）；终态/meta 不可读 → `shutil.rmtree` run 目录整删（meta/results/progress/llm_raw/audit）。错误映射镜像 `delete_eval_run`：活跃 409、不存在（越界）404。
- 路由（api/routers/generation.py）：`@router.delete("/generation/runs/{run_id}")`。

**前端**（GenerationTasks.tsx + api/generationRuns.ts）：
- 列表加「操作」列：删除按钮（danger text small）+ Popconfirm「删除该任务及其磁盘产物？磁盘目录一并移除，不可恢复」；running 行禁用（同评测）。
- `deleteGenerationRun(runId)` API 函数；删除成功 toast + 刷新列表；若删除的是当前展开行，收起。

### 3. 生成任务创建表单分层

**前端**（GenerationTasks.tsx）：
- open 模式：移除 `OpenGenerationBatchFields`（合批 j/k + 搜索引擎单选不再出现），改为直接渲染两个特性开关（开启网络热梗搜索 / 开启相似影片参考，默认关）；移除「模型请求并发度」字段。closed/websearch 模式不动（websearch 的联网搜索 API 是对外配置）。
- `OpenGenerationBatchFields` 组件保留——开放评测页在用（评测任务展示内部详细配置）。
- **载荷补偿**：`web_memes_enabled=true` 时隐式携带 `web_memes_provider: "bocha"`（后端 `_merge_policy` 422 守卫：热梗开启必须带 provider；搜索引擎不再暴露 → 默认博查，用户拍板）。`concurrency` 不带（后端 Field default=4）；`generation_batch` 不带（后端 `OpenGenerationBatch.from_settings` 回落）。

### 4. 闭环评测立即取消

**取消传播**（services/eval/service.py）：
- `_run_movie` 经 `job`/参数携带 `cancel_check: Callable[[], bool]`（闭包捕获 `self._cancel_events[run_id]` 的 event）。

**管线检查点**（closed producer/scorer，None 安全——生成任务路径不传回调，零行为变化）：
- `ClosedTagProducer.produce` 新增 `cancel_check: Callable[[], bool] | None = None` 参数；`_produce_v5`、scorer 打分循环透传。
- 检查点位置：produce 入口、generate_recall 后、recall 后、relevance **每批之间**、各证据腿之间、fuse/选择前；`_run_movie` 每次 attempt 开头、置信度计算前。
- 检查点行为：置位 → raise `_MovieCancelledError`。**继承 BaseException**（防被管线内「失败降级」类 blanket `except Exception` 吞掉——语义同 asyncio.CancelledError 的开放评测先例；闭环管线纯同步无事件循环，用自定义异常）。

**记账**（converge 循环）：
- `_run_movie` 不捕获 `_MovieCancelledError`（直接冒泡）；`_converge` 在 `future.result()` 处显式捕获：不入 results、不 `_record_result`（**不记完成**——done<total，前端「重试失败用例」条件 `(failed>0 or done<total)` 天然覆盖补跑），继续收敛直至 inflight 清空 → 终态 `cancelled`。
- llm_raw：取消片无成功 attempt → 天然不落。
- `_worker` 兜底 `except Exception` 不动——`_MovieCancelledError` 已在 converge 内消化，不冒泡到 worker（若意外逃逸则线程终止，留给实现者在 converge 捕获处保证穷尽）。

**签名变更面**：`produce` 加可选参数（加性）；runner（生成任务）调用不传 → None；open 评测走独立 open 管线不涉及。

**联网搜索评测对齐**（D4，services/eval/websearch_service.py）：
- websearch 的 `_converge`/`_run_movie` 与闭环同构且调同一 `ClosedTagProducer.produce`：`_run_movie` 同款携带 cancel_check（websearch 自有 cancel 事件）→ produce 传参；`_converge` 在 `future.result()` 处同款显式捕获 `_MovieCancelledError`：不记账、继续收敛、终态 `cancelled`。
- `_MovieCancelledError` 定义在两 service 共享可达的模块级位置（如 eval services 共用模块），闭环/联网两处 import 同一异常类。

## 约束

- 删除有 Popconfirm；取消幂等语义不变（已结束 run 取消 → 「该 run 已结束」提示）。
- 删除只动 `generation_output_root` 下本 run 目录；评测 DB 零写入红线沿用。
- 前端主题、布局框架不动。

## 验收

1. 进行中卡片/报告的「起跑配置」默认收起，header 带档位 Tag；展开含输入档位行与四组配置；旧 run（无 config）展开显示「暂无（旧 run 未留痕）」，档位有留痕则 Tag 照常。
2. 生成任务列表终态行删除后：磁盘 run 目录消失、列表少一行、展开行收起；running 行按钮禁用；409（活跃）/404（越界不存在）与评测同口径；meta 缺失/损坏的目录可删。
3. 生成任务 open 模式表单只见：影片/模式/标签目录/两特性开关/最低置信度；提交载荷无 `generation_batch`/`concurrency`，热梗开启带 `web_memes_provider="bocha"`；任务正常起跑（后端回落默认合批与并发）。
4. 闭环评测与联网搜索评测运行中点取消：排队片秒撤（既有）；在途片当前 LLM 调用结束即停（几十秒级，非整管线数分钟）；终态 cancelled、done<total；「重试失败用例」可补跑余量。

## 留给实现者

- Collapse 样式（ghost 与否、与 ui-live-surface 协调）按页面现状定。
- `_MovieCancelledError` 命名/导出位置（service.py 模块级即可）。
- 检查点调用形态（局部函数 `cancelled() or` vs 内联判断）随实现顺手。
