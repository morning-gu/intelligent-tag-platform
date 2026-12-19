# 闭环评测方法：排序口径与漏斗追踪

本文说明闭环排序评测的**口径**，以及为什么口径要写死。数字只有口径一致才可比较；
换模型、换嵌入、换库之后的分数不能直接对比，只能在同一口径内做回归。
开放侧（一致性、消融、目录归属排序、开放评测运行口径）见 [open/eval.md](../open/eval.md)。

---

## 1. 闭环排序评测（`services/eval/closed_ranking.py` + 评测服务三分）

回答的问题：**闭环任务给一部片打的标签，排得准不准、分数有没有排序意义、覆盖全不全？**

以 `/cache/MovieTags` 基准（131 部片 + MovieLens genome 0–1 相关性）为真值，
把闭环产出当作一次检索：每部成功片一条样本，在（相关门槛 θ × 截断深度 K ×
名次窗倍数 N）三轴上算 P@K / R@K / N 系三指标 / nDCG（连续 + 三档分级）
宏平均，另报 Spearman 秩相关、覆盖率分布与随机/先验两条基线。指标装配在
`services/eval/closed_ranking.py`（纯标准库，与前三节同款红线）；原单文件
`closed_eval.py` 已四层重构三分进 `services/eval/`：数据集读与选片在
`dataset.py`、干跑运行器（`ClosedEvalService`）在 `service.py`、报告
组装/渲染/落盘在 `report.py`（服务层，与生产共用 `assemble_spec` →
`ClosedTagProducer.produce` 组装段，全程 DB 零写入，报告只落
`settings.eval_output_root/<run_id>/`）。

**2026-12-01 报告重设计（schema v2）**：θ 档收敛三档（0.2/0.5/0.8，0.5 为
genome 校准锚）、K 档收敛 10/15/20（贴近产出现实中位）、新增 N 轴（GT 名次
窗倍数 1/2/3——名次真值对分数标定噪声免疫，作稳健性补充）、nDCG 迁独立节
（连续 + 三档 0/1/2 线性增益）。θ 网格纯集合指标 P/R；N 系网格三指标
P@K(N)=交集/实际条数、R固k=交集/K（行级口径）、R真值窗=交集/(N·K)（仅网格
出）。全部组合（K3×θ对3×N3=27）预计算进 report.json，前端切换零请求。
历史报告经一次性迁移回填（raw 自举重算三件套，详见「报告重设计口径变更
声明」）——迁移已完成，迁移脚本已下架（见 git 历史）。

**真值本身是银标准**。genome relevance 是相关性**模型输出**，近似而非人工
标注（MovieTags README §6.5）——所有指标衡量的是「系统与该模型口径的一致
性」，不是「与人工真理的一致」。report.json / report.md 头部固定渲染这条
警示；跨口径（换 LLM / 嵌入 / 模板 / 库 / 数据集）的分数不可直接横比。

### 样本构造

每部成功片一条样本（`ClosedSample`）：

- `ranked` = 产出行中**库∩gt 交集内**的条目，按 (-Sf, tag_id) 排序；
- `relevance` = 该片 gt 向量限交集（连续 0–1 原值入表）；
- `system_scores` = {tag_id: Sf}，Spearman 里未产出的交集标签按 0 分补位；
- **交集外产出条目不计分只计数**（`sample_accounting.no_gt`）：交集外条目
  占着 K 位会白给 precision，算进应产出集合会冤枉 recall——都不许。

### 六条必须写明的口径

**θ 是 gt 的二值化档，与系统分无关**。gt 分 ≥ θ 才算「相关」；拍一个 θ 报
一组数，结论随拍法漂移，所以整条默认网格 θ∈{0.2, 0.5, 0.8} ×
K∈{10, 15, 20}（0.5 是 genome 校准锚「标签适用于影片」、K 贴产出中位
16 条/片）一起算，「结论是否随 θ 稳健」本身就是结果的一部分。nDCG 不在
θ 网格内（迁独立节）：连续增益 + 三档分级 0/1/2（≥θ2 记 2、≥θ1 记 1，
线性增益、折损同款）双呈现。

**P 分母统一固定 K（2026-12-02 修订）**。θ 系与 N 系一律交集/K——短列表
罚分、跨样本可比（平台原语 `precision_at_k` 同款；N 系曾短暂用实际条数
分母的「双轨」已统一）。

**N 轴（名次窗）是稳健性补充**。GT 名次窗 = gt 按 (-分, tag_id) 前 N·K 个
（tie-break 确定性）；N×K 网格与 θ×K **同形**（relevant set = 名次窗）：
P@K(N) = 交集/K（固定分母）、R@K(N) = 交集/**实际窗大小**（真值数量；
稠密 gt（|gt| ≥ N·K）下 = 交集/(N·K)）——2026-12-02 口径统一（此前 R
双列固k/真值窗已合一）。记录行/基线对照的 R@10(N=3) 即此 R。对分数标定
噪声免疫（gt 是银标准，绝对分可疑时片内名次更稳）；全序比较的正典工具
仍是 Spearman（已有）。(K=20, N=3) 真值窗 = top-60/83（宇宙 72%），
解释力弱——论文引用口径建议 N≤2。

**None ≠ 0**（通用纪律第 1 条的网格版）：该 θ 下相关集为空的影片不进该格
平均（`n_valid` 记实际参与数），格值为 None 表示「算不出」，不是「得 0 分」；
无交集标签的影片只计 `invalid`，不混进任何平均。N 系三指标恒有定义（窗恒
可构造）——计分清单空的 ok 片记 0.0（真实零产出，非缺数据）；nDCG 节
IDCG≤0 的片剔出（分级下全零增益，n_valid 随降）。

**随机 + 先验基线必读**。随机基线是不放回均匀抽 k 的解析期望（E[P@k]=r/n、
E[R@k]=min(k,n)/n），逐片算好再宏平均；先验基线 = tag_universe 按 gt **全
影片**均值降序的固定排序（衡量「不看电影只看先验能到哪」），与系统样本同
机制喂 `evaluate_closed`。没有基线的绝对分数不可解读——系统与基线（含 95%
自举 CI）分不分得开，才是判据。

**覆盖率封顶 R@K**。闭环只打它认为值得打的标签（召回 top-50、适用性门控、
目录截断），R@K 的上限被产出行数封死：`coverage = 产出行数 / 交集标签数`
是一等指标，报 min/中位/max 分布。读 R@K 必须同读覆盖率——天花板不是
「模型差」。

**部分运行不横比**。取消/中止的 run 照常出报告（已完成片照算），但报告头
banner 明写「部分运行：指标仅覆盖完成影片，与全量口径不可直接横比」；失败
率 > 10% 追加小样本警示。指标只在成功片上算，但样本核算（total/ok/failed/
invalid/no_gt）永远响亮——不允许少评几条把平均拉高。

### 产物与历史

每个 run 落 `<run_id>/` 七件：meta.json（口径快照：数据集 sha8 / 库版本 /
模板版本 / 模型端点 / 选片清单 / 固定档位留痕）、progress.jsonl（增量
落盘）、live.json（实时进度明细——运行中增量发布的部分行集，见下节）、
raw_results.json（逐片留痕，离线重算指标不必重烧 LLM）、report.json
（前端契约结构，schema v2：`schema` 键 + grid 纯 P/R + `n_grid` 三指标 +
`ndcg` {continuous, graded} 节 + `baselines.prior` 三节同形）、report.md
（人读版）、metrics.csv（长表 `section,theta,k,n_mult,lo,hi,metric,macro,
ci_low,ci_high,random_baseline`——grid/n_grid/ndcg 三节）。历史列表只扫
磁盘：meta.status=running 且无进程内注册表项 → `interrupted`（进程死亡在
磁盘上可辨认）；report.json 缺失或截断的 run 按无报告处理。

**记录行五指标（schema v2 版本门直取固定格，取格回退整套退役）**：
`P@10(θ0.2)` / `R@10(θ0.8)`（带 n_valid——θ0.8 集空片剔出宏平均，跨 run
必须同读 n）/ `P@10(N=3)` / `R@10(N=3)`=交集/10（固k）/ `nDCG@10
三档(0.2,0.8)`。旧 schema 报告（无 `schema: 2` 键）→ 五键全 None「暂无」
（宁缺勿假半新半旧），等迁移重算。**前端呈现（显示优化 2026-12-02）**：
历史表只显示前四列（nDCG@10三档 载荷字段与计算保留、列隐藏）；指标数值
一律 4 位小数截尾（尾零保留短形，长浮点不再全精度上屏）。

### 报告重设计口径变更声明（2026-12-01，schema v2）

1. **档位全局固定**：θ(0.2/0.5/0.8) × K(10/15/20) × N(1/2/3) 常量，
   27 组合全预计算；起跑自定义 θ/K 退役（POST /runs 不再收 thetas/ks，
   旧客户端负载被忽略不报错）；meta 落固定档作展示留痕。
2. **P 分母双轨**：θ 系平台原语固定 K；N 系用户口径实际条数（见上「六条
   口径」第 2 条）。
3. **R 行级口径 = 交集/K（固k）**：记录行/基线对照/单片折叠行统一；N×K
   网格双 R 列（R固k + R真值窗）保全貌。
4. **nDCG 迁独立节**：θ 网格格内 nDCG 退役（θ 行只改 n_valid 的「同指标
   多连发」消失）；随机基线 nDCG 解析式（均值增益×折扣和/IDCG）进
   `ndcg_random`。
5. **起跑表单 θ/K 输入退役**：报告页三选择器（K/θ对/N）直取固定格，切换
   零请求；单片明细门参化（k/theta1/theta2/n query，校验对固定常量）。
6. **misses 语义变更**：漏检 = **相关 ∧ 不在系统 top-K**（原=相关未产出）
   ——θ2 门与 N 门一表双标记（`miss_theta2`/`miss_n`）；produced 双 hit
   门（`hit_theta1`=gt≥θ1、`hit_n`=∈名次窗）；`lost_at` 新增
   `kept_below_k` 档（产出但排序在 K 外：管线无罪、排序不力，不依赖 trace）。
   **前端呈现（显示优化 2026-12-02）**：漏检表只显示 θ2 门命中行（GT ≥ θ2
   ——与 R@K(θ2) 漏检语义对齐；miss_n/miss_theta2 字段与判定保留、N 门
   独有行不展示）；单片摘要主表 nDCG/Spearman/相关数/漏斗列隐藏（字段
   与整体漏斗块保留——分级 nDCG 在报告页 nDCG 节、Spearman 宏在报告页
   Spearman 节看）。
7. **历史回填迁移（已完成）**：历史报告曾由一次性迁移脚本（已下架，见
   git 历史）回填——raw 在场则按 raw 自举（tag 空间 = 各行 gt 键并集，
   与当前标签库解耦）经同一路径重写三件套；幂等可重跑；内置
   run-20261127 的 §10 golden anchor 断言（数值偏 → 不落盘、退出非 0）；
   raw 缺失跳过不动旧件。**154.212 与 147.3 各跑一遍**，迁移已完成；
   trace 不可回补（采集只发生在 run 当时——早于 2026-11-26 的 run 漏斗
   恒「暂无」）。

**2026-12-02 N 系口径统一（修订声明 #2/#3/#4 部分）**：
- P@K(N) 分母统一为**固定 K**（#2 的「P 分母双轨」退役——短表罚分与 θ 系
  一致）；R@K(N) = 交集/**实际窗大小**（真值数量，稠密 gt 下 = 交集/(N·K)）；
- N×K 网格 R固k/R真值窗**双列合一为单 R**（与 θ×K 网格同形：P（±CI）/
  R（±CI）/随机 P/随机 R）；记录行 R@10(N=3) 与基线对照取同一 R；
- 随机基线随口径：E[P]=w/n、E[R]=min(k,n)/n（w=实际窗大小）；
- 单片摘要主表 R@K(N) 列隐藏（r_n_at_k 字段与判定保留——R@(N) 在报告页
  N×K 网格/基线对照看）；
- 迁移锚点随口径换值：n_grid(10,3) → p=0.6863（= 旧 R固k，同 hits/K 式）、
  r=0.2288（= 旧 R真值窗，稠密 gt 下同 hits/窗）。

### 实时进度明细（live.json）

回答的问题：**run 还没跑完，逐片明细能不能先看？** movies / detail /
llm-raw 三端点原只认终态的 raw_results.json，运行中一律 404；live.json
让运行中的 run 也能打开逐片明细（写侧照抄开放评测报告的 live.json 模式）。

机制五条：

1. **起跑写空集**：start 落 meta 骨架后同步写 `live.json = []`——读侧从
   t=0 起统一口径（运行中访问得 200 `rows==[]`，不 404）；
2. **每片完成原子增量发布**：与 progress.jsonl 同位（完成序收敛处）把
   **部分行集**整体重写进 live.json（tmp + replace 原子替换，读侧不撞半截
   文件）；行集与 raw_results.json 严格同形（同一 `_result_rows` 构造：
   gt 并入、produced 五键、成功片带 trace 键），发布失败只记日志不拖垮
   评测（旁路产物容错口径）；
3. **终态删除**：报告三件套落盘后删除 live.json（写序 meta → raw →
   report → unlink——raw 优先级已盖过 live，删是为目录语义干净；清理收尾
   在正典产物之后，unlink 抛错不连坐报告三件套）；进程中断的残留
   live.json 即部分明细，照常可读；
4. **读侧回落序 raw → live → 404**：`_movies_read` 先读
   raw_results.json，缺失/截断/形状非法再回落 live.json，两处都无合法源
   才 404「无单片明细」——单片明细 / detail / llm-raw 三端点经同一读侧
   自动随动，失败置顶、θ 门、trace/lost_at 全链路行为不变；
5. **前端入口三处**：running/interrupted 历史行点击、活跃卡「查看进度明细」
   按钮 → 进度明细视图（运行横幅 + 整块单片明细表，报告与明细互斥、互开即
   替换）；活跃 run 的 2s 轮询每 tick 驱动明细表带当前 θ 门静默重拉（行只增
   不改——不清展开/明细缓存、失败静默下一 tick 重试），run 推进终态末次
   bump 把 raw 全量送入仍开着的明细，报告就绪才收明细切报告（404 写序窗口
   期明细保留）；interrupted 行打开不轮询（无活跃快照推进，明细一次性）；
   横幅含状态/已完成/失败数，interrupted 行的 done/failed 渲染「—」（磁盘
   meta 起跑骨架恒 0，真实进度只在 progress.jsonl——根修留后续）。

### 管线追踪（漏斗口径）

回答的问题：**一部片的标签从「召回在册」到「最终产出」，每一环各丢多少、漏检的标签死在哪一环？**

闭环干跑在既有生产流程的七处采集点上顺路采集漏斗踪迹（producer 注释
编号 1–7；`generation/trace.py` 的 `ProduceTrace` 被动收集器，可选参数
`trace=None` 走与旧代码逐字节相同的路径——采集器纯旁观，不参与任何判定）：
`set_max_tags` 记全局输出上限 M（策略原值）、`add_candidates` 召回后按批
入册（`recall` = 召回余弦 Semb）、`note_batch` 批次解析成功落册、`resolve`
在门控/挂载/选择各点回填结局（全局选择环节 kept 与 m_cap 是两个 resolve
调用位）、`note_fabricated` 记编造/越组 id。漏斗计数由候选行**纯派生**
（`funnel_counts`——落盘只存逐候选行，单一事实源），经逐片摘要的
`funnel` 键、单片明细的 `trace` 包层与 misses 的 `lost_at` 列透出。

**outcome 五值；dir_asset/dir_online 剔除不设独立 outcome（已拍板）**。候选结局
枚举 `kept | unmentioned | gate | unmountable | m_cap`：

| outcome | 语义 |
|---|---|
| `kept` | 最终产出（`applicability`/`sf` 随行留痕） |
| `unmentioned` | 召回在册但模型未提及（无显式上报点，快照时对结局为 None 的候选归一补齐） |
| `gate` | 适用性门控丢弃（A≤3 → Sapp=(A−1)/4 < 0.75，Sf=0 整条丢弃） |
| `unmountable` | 挂载解析失败（选择前淘汰，不占 M 名额；sf 已算出随结局留痕） |
| `m_cap` | 可挂载但被全局上限 M 截下 |

dir_asset / dir_online 目录（元数据导入/联网搜索来源）的候选在**召回阶段**
就剔除——发生在
入册之前，根本进不了 trace，因此 outcome 不设独立值，`n_recall` 计的是
**过滤后在册数**；该过滤后续上移召回侧。漏检交叉的「未召回」
（`lost_at = "unrecalled"`）语义随之覆盖来源目录剔除：不在 trace 候选
= 召回就没捞到（含目录剔除），不再细分。`lost_at` 口径：产出但名次 ≥ K →
`kept_below_k`（管线无罪、排序不力——报告重设计新增档，不依赖 trace，名次
自计分清单可算）；未产出且在候选 → outcome 原样透传（`gate`/
`unmountable`/`m_cap`/`unmentioned`）；`kept` 却未产出属数据不自洽
（kept 必产出），防御性回 None；trace 缺失 → None「暂无」——**没数据 ≠
没召回**，不得与 `unrecalled` 混淆。

**三处落盘，原始输出走独立文件与专用端点**。① `progress.jsonl` 每片完成
锁内追加的增量行：成功片带 `trace` 键；② `raw_results.json` 终态正典行：
成功片行带 `trace` 键（None 才省略——消费方以**键存在性**区分「无追踪」
与「追踪为空」），原始输出不进此文件、不进 API 载荷；③
`llm_raw/{tt}.json` 每片独立文件（池线程落盘，不持锁）：`raw_rows()` 即
批次行加 `content` = 成功份全文。tt 写盘前过白名单 `_TT_FILENAME_RE`
（`^[A-Za-z0-9_-]{1,64}$`），不过则跳过 raw 文件（trace 照常落行，宁缺
勿险）——路径穿越/空串/怪字符进不了文件名。读取走专用下载端点
`GET /api/v1/eval/closed/runs/{run_id}/movies/{tt}/llm-raw`（仅 admin，
FileResponse 直下；run 目录越界 / tt 不过白名单 / tt 不在 raw 行或文件
不存在，三重守卫任一不过 404——404 是既定语义不是异常，写侧本就跳过
非法 tt 与失败片）。

**重试批次只存成功份（已拍板）**。每批解析成功才 `note_batch` 一次，
`raw` = **最终成功那次**输出的全文；`parse_retried` 布尔如实记录首败重调
过。首败原文仅存前 400 字截断摘录于 producer 的 warning 日志
（`last_raw[:400]`），不落任何产物——对账以成功份为准，排查勿去日志找
全文。

**老 run 全链路「暂无」**。trace 是 2026-11-26 起的新增键：老 run 的
raw 行无 `trace` 键 → 摘要 `funnel`、明细 `trace`、`lost_at` 全 None
（键恒在，通用纪律第 1 条），llm-raw 端点 404，前端渲染说明文案。失败片
同理：失败 attempt 的采集器整体丢弃（半截追踪不落），`trace=None`——
「暂无」不是「漏斗为空」。

**snapshot / raw_rows 形状**。`snapshot()` 深拷贝出 dict，候选行序 =
召回批次序，批次行不带 `content`；`raw_rows()` 专供 llm_raw 文件落盘：

```json
{
  "max_tags": 40,
  "candidates": [
    {"tag_id": "tag_001", "tag_name": "功夫", "dir_id": "dir-action",
     "recall": 0.82, "batch": 0, "outcome": "kept",
     "applicability": 4, "sf": 0.91}
  ],
  "batches": [
    {"dir_id": "dir-action", "batch": 0, "n": 12, "parse_retried": false}
  ],
  "fabricated": ["tag_999"]
}
```

`batch` = 目录内批次序（切片起点 ÷ 批大小）；`fabricated` 按判定出现
次序累积、不去重。漏斗十键计数（全 int）：`n_recall`（在册候选数）、
`n_mentioned`（`applicability` 非 None 的候选数——模型给了适用度才算
提及）、`n_kept`/`n_gate`/`n_unmountable`/`n_m_cap`（四类 outcome 各自
计数，`unmentioned` 不单设键 = n_recall − 其余四类）、`n_fabricated`、
`n_batches`、`parse_retries`（批次里 `parse_retried` 真值计数）、
`max_tags`（策略原值 M）。


---

## 2. 三条通用纪律

1. **`None` ≠ 0**。算不出就报"暂无"并排除在聚合外。把无样本、分母为 0、
   算不出 当作 0，是评测代码最常见的错误来源，且会让结论方向反转。
2. **换口径必须换组**。不同嵌入模型、不同 LLM、不同轮数的分数不可直接比较，
   只在自己这一组内部做前后回归。
3. **消融只改一个字段**。改两处之后无论结果如何都无法归因，实验等于白跑。
