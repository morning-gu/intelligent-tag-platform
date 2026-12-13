# 评测并发 run 设计（多活跃 run + 全局在途预算）

- 日期：2026-12-14
- 状态：已批准（2026-12-14；D6/D7 按推荐口径 A/A 裁定）
- 前置讨论：D1 选 B（同一形态内并行多 run，如两个 closed run 对比消融档）；
  D2 选方案一（全局在途信号量）；总上限可配，须同时支撑 4 run × 每 run
  并发 4 = 16 在途请求

## 1. 意图与动因

用户要在同一评测形态内并行起跑多个 run（对照实验不再排队等上一个跑完）。
现状挡路的有两道：各服务 `_active_run_id` 单活跃限制，以及
closed/open/websearch 三方跨服务互斥（busy_probe）。

原设限理由（closed-loop-eval-design.md:159「LLM 端点是共享生产设施」）
仍然成立，不能裸拆。两个关键事实：

- **现有护栏名不副实**：`llm_request_interval=0.5s` 是各调用独立
  `time.sleep`，不串行化——N 路线程各自睡 0.5s 后同时打向网关；单 run
  的 4 并发下它已形同虚设，全靠单活跃 run 这道准入在挡总量。
- **client 天然可并发**：每 run worker 自带
  `ThreadPoolExecutor(默认 4)`，共享单例 client 本来就被 4 路并发调用，
  无共享可变状态（transport 懒构建有一个良性竞态，现状已存在）。

因此本设计 = 放开准入（run 数上限）+ 补上真正的网关护栏（在途信号量）。

## 2. 目标 / 非目标 / 反目标

**目标**

- 任意形态可并行起跑；全进程活跃评测 run **总数**（三形态合计）上限
  `eval_max_active_runs`（默认 4，可配）
- LLM 在途请求数全进程预算 `llm_max_inflight`（默认 16 = 4 run × 4 并发
  满配口径，可配）；超出预算的请求排队等待而非拒绝
- 起跑超限仍走既有 409 契约（detail 文案改口径）
- 4×4 满配（4 个 run、每个 run 内并发 4）下信号量不成为瓶颈（16=16
  恰好放行）；生成流量与评测共存时共享同一预算

**非目标**

- 排队起跑（queued 自动接续）——独立后续增强，本期 409 拒绝
- 评测 ↔ 生成的准入互斥——不做；共享预算已经是更强保护（现状两者共存
  本来就无上限）
- embedder（每片 1 嵌入批）与 websearch 搜索 API 的限流——负载小得多，
  接受放大，仅 meta 留痕预算值供归因
- 改 run 内执行模型——worker 滑动提交、重试、熔断（ABORT_CONSECUTIVE）
  一概不动

**反目标**

- 网关裸奔（方案三已否决：设限理由作废，端点假死/滴流事故上周刚修）
- 起跑校验序变化（Busy 检查仍在校验段最后一位）

## 3. 方案

- **方案一（选中）**：LLM client 层全局在途信号量 + 服务层活跃集合与
  run 总数上限。护栏精确（总在途封顶、run1 结束 run2 自动吃满释放的
  预算）、单点改动（client ×1 + 服务 ×3 机械复制）。
- **方案二（否决）**：准入算术（start 时按「活跃 run 的 concurrency 之
  和 ≤ 预算」压低新 run 并发）。静态分配：run1 跑完 run2 不提速；每片
  实际是 1 嵌入批 + 1–2 次 LLM 调，算术只是近似。
- **方案三（否决）**：只加 run 数上限不加网关保护——见反目标。

## 4. 设计

### 4.1 LLM 在途预算（信号量）

- `Settings` 新增 `llm_max_inflight: int = Field(default=16, ge=1)`
  （环境变量 `TAGPLT_LLM_MAX_INFLIGHT`）。
- `OpenAIClient.__init__` 新增形参 `inflight_sem:
  threading.BoundedSemaphore | None = None`（缺省 None = 无限制，测试
  零改动）。`complete()` 重试循环内**每次尝试**acquire → 传输（含流式
  消费）→ release：退避睡眠与 json 降级重试的空档不占槽。等待发生在
  worker 线程池线程上——run 变慢但总量封顶，这正是保护语义。
- `make_llm_client` 构建 `BoundedSemaphore(settings.llm_max_inflight)`
  传入主 client。
- **旁建 client 必须共享同一信号量（共两处工厂、三个构建点）**：
  - `make_review_client(settings, llm)`（open_service 内部调用）：独立
    new 一个 OpenAIClient（默认同端点同模型），从它已收到的 `llm` 形参
    取 `getattr(llm, "inflight_sem", None)` 传入。评审配置成独立端点时
    仍共享主预算（保守：两处总在途仍封顶）。
  - `_make_stage_client(settings, llm, ...)`（generation/open/mtg/
    pipeline.py:123——judge / verify / 候选判重三特化共用此工厂）：
    同款 getattr 共享。该工厂被** open 生成与 open 评测共用**（评测经
    `context.producer.produce` 走同一管线），不共享则 open 形态流量
    游离在预算外，「全进程一张网」不成立。
- Mock client（use_mock_llm / `zero_network` 能力位）不参与，零网络零
  限制。
- 覆盖面：closed/open/websearch 三服务 + TaskExecutor（生成）+ open
  评审 + open 管线 judge/verify——全部走主 client 或经上述两工厂共享其
  信号量，全进程一张网。
- meta 留痕：各 run `meta.json` 新增 `llm_max_inflight` 键（起跑快照），
  事后归因「当时预算」——遵循「改 run 行为的旋钮必须可辨」的既有纪律。

### 4.2 活跃 run 集合与准入（×3 服务，同构机械复制）

现状 `_active_run_id` 共 7 个触点（service.py:292/471-482/555-556/
585/604/618-629/786-787；open/websearch 同构），全部按集合语义重写：

- `self._active_run_id: str | None` → `self._active_run_ids: tuple[str,
  ...]`（**不可变快照，锁内整体替换**——copy-on-write）。无锁读返回的
  是不可变对象，迭代安全：沿用「probe 必须无锁读」的纪律（锁序死锁
  规避，见 open-eval plan 与三服务 docstring），同时规避「迭代中被改
  大小 → RuntimeError」。
- `active_run_id_lockless()` → `active_run_ids_lockless()`（返回元组）；
  `busy_probe` 语义从「对端任一活跃 → 拒绝」变为「对端活跃数参与合计」。
- `start` 锁内准入（Busy 检查位置不变，仍在校验段最后）：

  ```
  total = len(self._active_run_ids) + len(peer1()) + len(peer2())
  if total >= settings.eval_max_active_runs:
      raise RunBusyError(
          f"并发评测 run 已达上限 {cap}（全形态合计）：{ids…}")
  ```

  自有单活跃检查与三方互斥检查合并为这一条；probe 仍是对端无锁读，
  良性竞态窗口（微秒级、友好拒绝语义、上限语义下最坏超卖一两个 run）
  沿用现有 docstring 口径，信号量兜底。
- 启动失败回滚 / worker 终态清理：单值置 None → 集合移除（锁内整体
  替换快照）；delete 活跃守卫（RunActiveError）→ 集合成员判定。
- `RunBusyError` 文案改口径（互斥 → 达上限）；API 层 `RunBusyError →
  409` 映射三处不动。
- `get / cancel / history / live / report` 全部本就 run_id 键控（注册表
  dict、run 目录、progress.jsonl），零改动——这是本设计成立的地基：
  **隔离性已按多 run 设计，单 run 限制纯是准入策略**。per-run 起跑
  快照（库/数据集/配置/装配上下文不可变）是既有 spec 红线，继续保证
  run 间互不可见。
- 已知语义微调：`current_library`（badcase 视图口径源）本就是「最近
  一次成功起跑」，并发下口径不变、时序由起跑序决定——接受。

### 4.3 Settings 新增

- `eval_max_active_runs: int = Field(default=4, ge=1)`
  （`TAGPLT_EVAL_MAX_ACTIVE_RUNS`）：全进程活跃评测 run 总数上限。
- `llm_max_inflight: int = Field(default=16, ge=1)`：见 4.1。

两值独立可配（4×4 是默认组合，不是耦合常量）。

### 4.4 前端（×3 页面：closed-eval / open-eval / websearch-eval）

- `activeRun` 单状态 → `activeRuns: RunStatus[]`；历史轮询
  `rows.find(r => r.status === 'running')` → `filter` + 逐 run
  轮询（每 run 一个既有 get() 轮询，4 路 × 2s 可接受）。
- 「进行中」单卡 → 卡片竖排列表，每卡复用现有内部（进度条 / 取消
  按钮 / RunConfigSummary / 实时明细切换）——抽一个单卡子组件，
  列表只是 map。
- 起跑按钮**禁用逻辑退役**：不再前端预判上限，409 detail 经既有
  Alert 透出（后端文案自带「上限 N + 活跃 ids」）；跨形态互斥提示
  文案（closed 1226 / open busyHint 489）改为达上限口径。

### 4.5 生成侧

TaskExecutor 与三评测服务共用 `app.state.llm` → 主链路自动进同一预算；
open 生成的 judge/verify 阶段 client 经 §4.1 的 `_make_stage_client`
共享点同入预算（不经共享则 open 流量游离预算外）。
现状生成与评测共存本就无上限（可能 4+4=8 甚至更多在途），预算封顶
是净改善；代价是生成高峰时评测请求在信号量上排队变慢——共享生产
设施的诚实语义，接受。

### 4.6 测试

- **信号量**（client 层，注入 transport）：计数 + 屏障断言在途峰值
  ≤ max_inflight；退避睡眠期间槽位释放（失败重试不长期占槽）。
- **服务 ×3**：cap+1 个 start → 第 cap+1 个 409 且 detail 带上限与
  ids；并行 2 run（wait=False + stub）各自终态互不干扰；终态后可再
  起跑（集合清理）；跨服务合计（closed 2 + open 1 + websearch 1 = 4
  → 任一形态第 5 个 409）；无锁读返回不可变快照（worker 变动中迭代
  不炸）。
- **前端 ×3**：多进行中卡渲染、每卡独立取消、409 文案透出。
- 既有钉死单 run 409 的用例改口径（「第二个 409」→「第 N+1 个 409」）。

### 4.7 builder check 裁定（2026-12-14 用户批准）

- **rereview 准入语义 = A 统一 cap 公式**：rereview 子 run 与普通 run
  同口径——合计 < `eval_max_active_runs` 即可起（不再要求全形态空闲）。
  依据：rereview 足迹仅 review_concurrency=1 的同步评审调用，且只读
  已终态 run 的磁盘快照，与在跑 run 无数据冲突。rereview 子 run 的
  meta 补 `llm_max_inflight` 留痕（口径统一）。delete 守卫改为
  `run_id ∈ 活跃集合 or run_id == _rereview_source`。
- **前端 live/报告面板 = A 共享单面板**：N 张进行中卡共享一个 live
  明细/报告视图，点卡片切换当前查看的 run；终态自动开报告仅对当前
  live 视图的 run 生效——沿用「报告与明细互斥」现有架构（live-progress
  plan 2026-11-27），避免多 run 同时收尾时报告视图被连环覆盖。

## 5. 明确不做的事

- 排队起跑（queued 状态机）——体验增强，独立设计
- 信号量等待时长的请求级埋点——timing.py 现有机制够用，meta 留痕预算
  已满足归因
- 三服务去重合并——本期按同构机械复制；去重是冗余分析另一条线的分歧点

## 6. 留给实现者的

- `complete()` 里 acquire 的精确包裹边界（per attempt，含
  timed_request 上下文进槽还是出槽——倾向进槽，时间统计含排队更诚实）
- 前端卡片列表的 antd 结构细节（竖排 Space/Card）
- 409 detail 的 ids 排序（建议 started_at 序，与 history 一致）
