# 评测方法：一致性、消融与排序

本文说明五类评测的**口径**，以及为什么口径要写死。数字只有口径一致才可比较；
换模型、换轮数、换嵌入模型之后的分数不能直接对比，只能在同一口径内做回归。

评测代码分两层：

- `src/tagplatform/services/eval/` 中的纯标准库指标模块（`consistency.py` /
  `ablation.py` / `ranking.py` / `closed_ranking.py`）：仅依赖标准库
  （`math` / `random`），不 import fastapi、numpy 或业务存储模块（分层红线），
  可被脚本、测试与离线工具独立复用；同目录下的 `service.py` / `open_service.py` /
  `report.py` / `open_report.py` / `open_review.py` 为评测服务与报告层。
- `scripts/eval_*.py`：只读的报表脚本，负责取数、聚合与打印。

---

## 1. 一致性评测（`services/eval/consistency.py` + `scripts/eval_consistency.py`）

回答的问题：**同一份输入跑 N 轮，结果稳不稳？**

旧版开放式生成曾对同一影片重复运行相同提示词，一致性指标用于衡量这类历史重复采样的稳定程度。当前开放生成已改为逐目录两阶段流程（不再包含旧版重复采样分支），脚本会跳过非重复采样格式的报告；评估当前版本的稳定性需要对同一影片重复执行整个任务，再比较最终输出。

### 数据来源

直接读历史审计报告 `mtg_report_dir/<task_id>.json` 里的 `runs[*]["tags"]`
（由早期重复采样版本写入）。**离线计算，不重跑模型**：
重跑既昂贵，又每次都是新样本，反而测不出"同一设置下的稳定程度"。

### 指标

| 指标 | 含义 | 主/辅 |
|---|---|---|
| `mean_pairwise_jaccard` | 轮与轮之间标签集合两两 Jaccard 的均值 | **主** |
| `stable_share` | 所有轮次都出现的标签 / 标签并集（稳定产出率） | **主** |
| `consistency_std` | 每条标签跨轮次的**总体**标准差（ddof=0） | 辅 |
| `icc_2_1` | ICC(2,1)，单次测量的组内相关系数 | 辅 |

`stable_share` 是审核端最该关注的一条：只有稳定出现的标签才值得沉淀成库内词条，
只出现一轮的多半是这次采样的偶然产物。

### 两条必须写明的口径

**ddof=0**。`consistency_std` 用**总体**标准差，与 numpy `std(axis=1)` 一致。
3 轮时总体标准差约为样本标准差的 0.816 倍（相差 √(3/2)≈1.2247）。口径不说清楚，
同一份数据会得出两套数字。

**ICC 分母为 0 时返回 `None`，不是 `0.0`**。这是唯一有意偏离上游
（`genometag-mllm` 的 `metrics.py` 返回 `0.0`）的地方。分母为 0 意味着样本里
没有可分离的变异（全表同值，或每个受试项的各轮均值都相同），属于"算不出"，
不是"完全不一致"。记成 0 会让报表得出**相反结论**。两种退化情形：

- 全表同值 → 所有平方和为 0；
- `MSR = 0`（各行均值相同）时，`denom = MSE + k·(MSC − MSE)/n` 恰好抵消为 0。

同样地，聚合时 `_mean()` 会先滤掉 `None` 再求宏平均——把 `None` 当 0 混进去会
把"算不出"拉成"很差"。

### ICC(2,1) 公式

记号：`n` = 受试（行，一条标签或一部片），`k` = 评分者（列，第几轮）。

```
MSR = k·Σ(行均值 − 总均值)² / (n−1)
MSC = n·Σ(列均值 − 总均值)² / (k−1)
SSE = Σ(x − 总均值)² − k·Σ(行均值−总均值)² − n·Σ(列均值−总均值)²
MSE = SSE / ((n−1)(k−1))
ICC = (MSR − MSE) / (MSR + (k−1)·MSE + k·(MSC − MSE)/n)
```

分子是"受试间真实差异"，分母额外减去"评分者系统性偏移"与残差，所以某一轮
普遍打高分不会把 ICC 抬高。**单次测量**（而非平均测量）意味着它可以直接读作
"只跑一轮有多可信"。

在 0/1 存在矩阵上，ICC 会被"多数标签只出现一次"拉向负值，**只作辅助读法**，
不要与上游的电影级连续分数横向比较。

---

## 2. 消融实验（`services/eval/ablation.py` + `scripts/eval_ablation.py`）

回答的问题：**每种输入模态各值多少？**

### 纪律：只改一个因子

上游五份配置（`configs/ablation/*.yaml`）**只有一个字段不同**（`annotation.modalities`），
其余参数逐字相同。本地把这条纪律固化成代码：

1. `Variant` 只描述"改了什么"，其余参数由调用方从同一份 `Settings` 拷贝；
2. `compare()` 只吃两个变体的逐项原值，**要求同一批受试项**——缺项直接报错，
   不允许"少评几条把平均拉高"；
3. 差异用**配对 bootstrap** 判定，而不是比较两个点估计的大小。

因此消融**只允许改 `TAGPLT_MTG_MODALITIES`**，其余设置一律不动。

### 五个变体

| 变体 | 模态 | 关掉了 |
|---|---|---|
| `full` | video, script, dialogue | ——（对照组） |
| `video-only` | video | script, dialogue |
| `script-only` | script | video, dialogue |
| `dialogue-only` | dialogue | video, script |
| `video-script` | video, script | dialogue |

模态的本地映射：`video` = 场景关键帧；`script` = 摘要 + 人物 + 场景描述 +
氛围/情绪/地点/音乐；`dialogue` = 场景内的 `台词：` 行。

两点实现细节：

- 关掉 `script` 时 `render_content` 返回空串——台词离开场景上下文后无处归属，
  一并去掉；模型看不到内容缺失（提示词里不会宣告"某模态已关闭"），这与上游一致。
- 关掉 `video` 时 `build_generation_messages` **强制清空帧表**，不依赖调用方
  自觉传空——否则"传了帧但忘了清"会静默退化成 `full`。

judge 的引用核对也使用同一 `modalities` 口径：关掉台词后再拿全文去核，会把
"引用了模型没看过的台词"误判为有效。

### 差值与显著性

`compare(full, variant)` 的差值方向**固定为 `full − variant`**：

- 正数 → 全模态更好（关掉这项模态损失了性能）；
- 负数 → 该模态不但没用还在添乱；
- `p ≥ 0.05` → 分不开，不要声称"有影响"。

方向写反是这类报表最常见的误读，所以定死在代码里而不是留给调用方选。

配对 bootstrap：对逐项差值重采样 `n_resamples` 次（默认 5000），
`p = 2·min(P(均值≤0), P(均值≥0))` 并夹到 1.0，同时给出 2.5%/97.5% 分位的
95% 区间——区间宽度比 p 值更能说明"差异有多大"。样本少于 2 项时返回中性
`(0.0, 1.0, (0.0, 0.0))`，不造 p 值。

逐资产指标全部取自审计报告，不需要调模型：

- `accepted`：最终接受条数；
- `judge_pass`：judge 通过率 = 接受 / 合并候选；
- `new_ratio`：接受结果里的新词占比（衡量"是否只是复述库"）；
- `frames`：该变体实际喂了多少帧（关掉 video 应恒为 0，用来验证配置真生效）。

---

## 3. 目录归属排序评测（`services/eval/ranking.py` + `scripts/eval_dir_assignment.py`）

回答的问题：**标签自动归到哪个目录，排得准不准？**

- **NDCG@k**：分级相关度（精确目录 2 分、同父兄弟目录 1 分、其他 0 分）；
- **Precision@k / Recall@K / HitRate@k / MRR**；
- **Random Baseline**：同候选集、同相关度下均匀随机排序的解析期望值。
  **没有这条基线，绝对分数不可解读**——候选只有 3 个目录时 NDCG@5 天然就高；
- **95% 置信带**：自举得出，用来看"与随机基线是否真的分得开"；
- **不可归属率**：真实目录不可扩展的样本占比，单独报，不混进平均。

`--strict` 把所有非精确目录降为 0 分，得到"Top-1 严格准确率"；默认口径（宽松）
把同父兄弟目录算半分，衡量"大方向对不对"。

---

## 4. 闭环排序评测（`services/eval/closed_ranking.py` + 评测服务三分）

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
历史报告经 `scripts/migrate_closed_reports.py` 一次性回填（raw 自举重算三
件套，详见「报告重设计口径变更声明」）。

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
7. **历史回填迁移**：`python scripts/migrate_closed_reports.py <输出根>
   [--run RUN_ID] [--dry-run]`——raw 在场则按 raw 自举（tag 空间 = 各行
   gt 键并集，与当前标签库解耦）经同一路径重写三件套；幂等可重跑；内置
   run-20261127 的 §10 golden anchor 断言（数值偏 → 不落盘、退出非 0）；
   raw 缺失跳过不动旧件。**154.212 与 147.3 各跑一遍**；trace 不可回补
   （采集只发生在 run 当时——早于 2026-11-26 的 run 漏斗恒「暂无」）。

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

**outcome 五值；dir_asset 剔除不设独立 outcome（已拍板）**。候选结局
枚举 `kept | unmentioned | gate | unmountable | m_cap`：

| outcome | 语义 |
|---|---|
| `kept` | 最终产出（`applicability`/`sf` 随行留痕） |
| `unmentioned` | 召回在册但模型未提及（无显式上报点，快照时对结局为 None 的候选归一补齐） |
| `gate` | 适用性门控丢弃（A≤3 → Sapp=(A−1)/4 < 0.75，Sf=0 整条丢弃） |
| `unmountable` | 挂载解析失败（选择前淘汰，不占 M 名额；sf 已算出随结局留痕） |
| `m_cap` | 可挂载但被全局上限 M 截下 |

dir_asset 目录（元数据/联网搜索来源）的候选在**召回阶段**就剔除——发生在
入册之前，根本进不了 trace，因此 outcome 不设独立值，`n_recall` 计的是
**过滤后在册数**；该过滤后续上移召回侧。漏检交叉的「未召回」
（`lost_at = "unrecalled"`）语义随之覆盖 dir_asset 剔除：不在 trace 候选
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

## 5. 开放评测口径（`services/eval/open_service.py` + `open_report.py` + `open_review.py`）

回答的问题：**开放生成给一部片打的标签，复判模型（B）眼中的产品过线率多高、
与生产 judge（A）判得一致吗？新词补充了多少？**

零漂移干跑整条开放管线（`build_spec` + `OpenTagProducer.produce`，与正式
生成同一路径，只是结果不入库），评审 = **复判（评审归一 v2）**：B（复判
模型）拿与生产 judge（A）逐字节相同的请求，对 **A 放行条目**（库内命中 +
新词中 judge 放行的幸存者）重判一遍——逐维评 relevance、semantics 和 value
（0–4；relevance/semantics 允许显式 null 表示无法判断，value 三方向不收
null），只输出评分——**是否保留由程序按分数复算**。错杀方向不测（B 不评
被 A 淘汰者，维持拍板范围）。
干跑运行器在 `open_service.py`，报告组装/渲染/落盘在 `open_report.py`，
复判调用经生产 judge 与开放评测共用的统一判决引擎 `mtg/verdicts.py`
（`open_review.py` 为评审侧薄封装；报告只落
`settings.open_eval_output_root/<run_id>/`）。

**2026-11-23 口径变更**：闭环遗留的 gt 加载、θ 网格、集合准确率、nDCG、
随机/先验基线、标定（一致率 + FP/FN）整体移除（`open_ranking.py` 已删）——
开放生成没有排序真值任务，genome 相关性也不该当开放标签的质量真值。
头条指标当时改为评审通过率（新词/命中分开）与新词占比——2026-11-29 复判
口径起头条改一致率、通过率降为产品子集读数（见下方口径变更声明 v2 第 1 条）；
配三维均分/满分率/分布。开放评测报告仅在存在部分运行、同模复判或样本不足时
展示对应警示，不再附带闭环银标准 `note` 提示。

**2026-11-29 复判模式（评审归一 v2）——四条口径变更声明**（评审从「独立
盲评最终产出」改为「同一输入换模型复判」，设计文档逐字；2026-11-28 版四条
由本版替换，其中原 #3 被第 2 条撤销）：

1. 评审 = 复判（同输入换模型）：通过率语义 = **B 眼中产品过线率**；头条指标改一致率；
2. **证据核验退役**：quote/场景计数/压 1/专属淘汰原因全撤——生产过滤回到纯三下限 + belt 闸（**撤销原口径变更 #3**，生产闸门回到宽松）；
3. 生产 judge 协议变化：失去生成侧 reason 定位线索、目录块改条目表内嵌、输出逐维扁平——**judge 分数分布可能与 v14 有漂移，新旧 run/漏斗不可横比**（通用纪律 2）；
4. 评审侧「独立盲评产品」语义退役（由 b_pass_rate 子集顶替）；同模下一致率读数为复读噪声，换独立模型后才有效。

### 样本构造

- 每部 ok 片的产出计 `total_tags` / `new_ratio`（新词占比微口径 =
  新词数 / 全部产出）；**评审成功片**的产出才进通过率与三维指标分母；
- **复判样本 = A 放行子集**：B 只评 audit `judge_payload` ∩ accepted
  candidate_id 的条目（judge 放行的幸存者，~10–15 条/片 → 每片 1 批
  1 次调用为主）；全部产出行仍进报告，A 未放行的行 pass None /
  evaluated False（失败行契约「该条未进入复判评审清单」），不进通过率
  分母。命中行口径 = **候选级**（B 判 A 所见替换前的生成名 + 生成释义
  ——「同一份输入」语义即候选级；报告命中行明细同时展示终态库内名）；
- **produce 失败片不进样本**：进 `failed_movies` 单独核算
  （`sample_accounting.failed`）；
- **评审失败片契约**：produce 成功但评审失败（调用异常、一次判决都没有，
  或该片 audit 缺 `judge_payload`——旧协议 run 显式报「该 run 早于复判
  协议，无 judge 载荷，需重新起跑」，不静默落回终态标签）时**产出不作废**
  ——hits/new_words 行原样保留（review=null）、
  review_error 落 raw，该片仍计 ok；通过率/三维指标整体排除出分母
  （None≠0：不是评审 0 分），计入 `sample_accounting.review_failed`；
- 复判回复缺少条目（B 漏判）或调用失败，计入漏判或失败。有效回复中的
  null 分表示无法判断——relevance/semantics 显式 null 经 `verdict_pass`
  复算为 None，该条不进入通过率分母（None≠0）。评分覆盖率分母为全部
  产出标签。

### 复判评审口径（open-review-v15 复判协议）

B（复判模型）拿与生产 judge（A）**逐字节相同**的请求，对 **A 放行条目**
重判（提示词版本 `open-review-v15`；生产 judge 版本 `mtg-v16-replication`）。
B 与 A 同构调用——**同一评分标准、同一输出协议、同一请求 builder、同一
引擎与裁决复算，唯一差异是模型端点与样本（B 只评 A 放行者）**。统一三维
评分标准、请求模板（`VERDICT_TEMPLATE`）与判决输出协议
（`VERDICT_OUTPUT_SPEC`/`VERDICT_RETRY_HINT`）唯一权威源在
`capabilities/prompts/_evaluation.py`；条目表 builder（`judge_entry_rows`/
`render_verdict_request`）、解析（`parse_verdicts`）、终判（`finalize_verdict`）、
批编排（`run_verdicts`）与裁决复算（`verdict_pass`）同驻 `mtg/prompts.py` +
`mtg/verdicts.py`（`open_review.py` 为评审侧薄封装）。证据核验层整体退役——
`finalize_verdict` 瘦身为 value 聚合与派生顶层 reason（quote 逐字核验/场景
计数/压 1/verify_fail 全撤，见口径变更声明 v2 第 2 条）。

**统一请求（单条 user 消息，A/B 逐字节相同，B 只换 client）**：统一
header「## 标签质量评估」+ ## 影片内容（`render_content`，起跑时选择的
模态）+ ## 待评估条目（8 键条目表 JSON）+ 共享评分标准 + v2 输出规范。
条目表 8 键（逐字）：`id/name/desc/level/target_type/dir_path/dir_description/
scene_ids`——**无生成侧 reason**（两测全盲，A 也失去定位线索）；目录路径与
定义内嵌条目表（judge 旧候选行格式与目录定义块退役；多目录候选取首个挂载
目录，audit 记 dir_ids 全集）。desc 用 A 所见的生成侧释义（不用终态库释义
——避免换变量）；B 的请求视图由 audit `judge_payload`（A 实际送审的条目表
全集，随 audit/<tt>.json 落盘）按 accepted 行 candidate_id 求交集重建，
保证与 A 逐字节同输入。

**输出协议（v15/v16 扁平逐维，两侧唯一）**：模型对每个目标输出一条判决——
`id` 原样返回、relevance/semantics 各 `{"score": 0–4 或 null, "reason"}`、
value 三方向（内容呈现/内容搜索/内容推荐）裸整数 + 一条总结 `"reason"`：
`{"verdicts":[{"id","relevance":{"score","reason"},"semantics":{"score",
"reason"},"value":{"presentation","search","recommendation","reason"}}]}`——
无 quote/scenes/confidence/pass，每条 ~400 字符（v14 ~830）。null 纪律不变：
relevance/semantics 显式 null = 无法判断（reason 写明缺什么），value 三方向
不收 null。解析器容忍旧 v14 嵌套形状（value 三方向 {score,reason}、顶层
quote/scenes/confidence 多余键忽略不报错）。标签价值仍由程序按标签种类权重
聚合为保留两位小数的价值分（0–4 分布按四舍五入归档）。报告前端与
`report.md` 展示生成阶段（一阶段/二阶段）、挂载目录、挂载层级（全片级/
场景级/角色级）、生成来源与三方向价值明细；A 的分数与理由在报告审计
（judge_reference）中展示。

**批编排与裁决复算（与 judge 全同）**：策略同 judge——`max_batch_size=20`、
名称兜底开（`match_by_name=True`）、预算 `2×条目数+2`；漏判子集另起一批带
共享重试提示补试、单条漏判复试一次，评审侧旧整片批/单条复试策略退役。
每次调用的原始响应、漏判与错误进统一 trace 键族
`{batches: [{batch, attempt, targets, raw, error, missing}], errors: {id: 消息},
salvaged}`（judge 侧同族；`review/<tt>.json` 落盘结构照旧，旧 run 的旧形状
trace 由前端按键存在性容错渲染）。`verdict_pass` 三下限复算不变（rel≥3 /
sem≥3 / val≥2，`VERDICT_FLOORS` 共享——生产过滤段与报告 `_group_stats` 调
同一个函数，通过率数字与生产闸门同源）；任一轴 null → None：评测不进通过率
分母，生产按未过线淘汰；semantics 缺释义置 null 规则两侧统一关闭。通过率
统计的是复算可判条数中过线的比例；比较生成策略时一起查看每片产出量、自滤
保留率、评分覆盖率和通过条数。

**同模基准与评审参数**：`same_model` 比较基准 = 复判模型 vs **judge 模型**
（`settings.mtg_judge_model` 生效值）——A/B 同模时一致率读数为复读对照
（banner 警示；现部署 judge 即 qwen3.8-27b，B 暂同模，后续换 deepseek 只动
部署配置）。评审客户端默认 `reasoning_effort=low`、`max_tokens=8192`，同一
开放评测服务最多 4 条评审请求并行。对应环境变量为
`TAGPLT_OPEN_EVAL_REVIEW_REASONING_EFFORT`、
`TAGPLT_OPEN_EVAL_REVIEW_MAX_TOKENS`、
`TAGPLT_OPEN_EVAL_REVIEW_CONCURRENCY`（复判口径不变）。
端点不支持推理强度时设空串。
评审模型、网关环境变量名和密钥环境变量名可单独指定。空项沿用主客户端配置，
评审参数仍生效。运行元数据记录实际客户端配置与
`meta.review.pass_mode="agreement"`（复判口径标识；旧 run 为 `"threshold"`
或更早的 `"model"`）。

### 报告口径（schema 5）

- **行契约**：hits/new_words 行 = 产出字段 + `candidate_id`（复判行回填
  主键）+ `judge_reference`（A 判决三维投影——复判协议 run 优先按
  candidate_id 从 audit verdicts 直取，历史审计回落名匹配）+ 挂载字段与
  `scene_ids` + 行级一致率
  标签 `agreement`（`"both_pass" | "a_pass_b_fail" | "b_null" | null`——
  B 复算 pass 三态映射；B 漏判/评审失败 → null）+ review 6 键
  （`pass`/`relevance`/`semantics`/`value`/`reason`/`evaluated`；value
  聚合块含 `tag_kind`/`weights`/三方向明细，顶层 `reason` 为程序派生——
  各维 reason 拼接）。quote/confidence/evidence_scene_ids 键退役（旧 v4
  行读侧按键存在性容忍，前端容错渲染）。
- **通过率复算（产品子集）**：`_group_stats` 不信任行存 pass——一律按行内
  B 三维分经 `verdict_pass` 复算（新行幂等；旧 run 的行即 legacy 升级
  口径）；`passed = sum(pass is True)`、`judged = sum(pass is not None)`。
  通过率语义 = **B 眼中产品过线率**（A 放行子集上 B 复判通过率，分母只计
  B pass 非 None 的行——A 未放行的行不进分母）；`summary.b_pass_rate_on_a_passed`
  为同值别名（旧「评审通过率」语义的复判口径顶替，键名并存保持前端兼容）。
- **头条：一致率对照（summary.consistency v2，两格四计数）**：A 放行基准 ×
  B 复判——行是 A 放行子集，A pass 按构造 True，B 复算否决即分歧。四计数
  互斥响亮核算（None≠0 纪律延伸，不静默出分母）：`denominator` = B 复算
  可判且 judge_reference 三维数值齐的行，其中 B pass True 计 `both_pass`、
  False 计 `a_pass_b_fail`（分歧）；`b_null` = B 复算 None（轴 null，B
  可判性先行——缺参考也不改判此桶）；`no_judge_reference` = B 可判但缺
  judge_reference 或三维不齐的行（可见第四计数——legacy 升级如实非零，
  v15 新 run 按构造恒 0，不折进 b_null）。`disagreement_rate` =
  `a_pass_b_fail / denominator`（分母 0 → None）；`axis_delta` 逐维
  `mean_abs`/`exact_rate`/`n`（value 维 = judge_reference.value vs review
  value.score 聚合分对拍），只在两侧都有该维分的行上算。进 summary、
  `report.md` 与 `metrics.csv`（`disagreement_rate`/`both_pass`/
  `a_pass_b_fail` 行，n 对应实际分母）。
- **banner 与惰性升级**：同模复判 banner「复判与 judge 复用同一模型，一致率
  读数为复读对照，换独立模型后才有效」；旧协议 run
  （`meta.review.prompt_version` ≠ `open-review-v15`）banner「旧协议 run：
  通过率按阈值复算口径重算，与原模型保留率不可横比」；report.json 读侧发现
  schema ≠ 5 时按原始材料（meta + raw_results + audit/）惰性升级重算并重写
  三件套（升级幂等），材料缺失按无报告容错。

### 产物与重评

`produced/<tt>.json` 保存最终标签与当时的材料，`review/<tt>.json` 保存该片逐批
复判原始响应与失败原因（成功片同样保留；trace 键族照旧）——报告里只有一句
`review_error` 时，据此还原是漏字段、id 错误还是顶层结构漂移。重评接口
`POST /runs/{id}/rereview` 从原运行的完成影片和快照另存一份报告，
返回新 `run_id` 和 `source_run_id`；复判输入从复制进子 run 的
`audit/` 里的 `judge_payload` 重建（与首跑同一条 `_review_produced` 路径，
按当前 open-review-v15 复判协议执行）。audit 缺 `judge_payload` 的旧 run
（早于复判协议）**显式报错**——「原评测早于复判协议（audit 无 judge 载荷），
需重新起跑而非重评」（400，缺材料需重跑先例语义，不静默换口径）；缺少材料
快照的旧运行同样需要重新起跑。原报告和生成样本状态保留。报告接口只提供
当前格式的报告。

`GET /runs/{id}/movies/{tt}/diagnostics` 按片透出生产审计与复判现场（两份都缺
→ 404）。报告页逐片明细里的「生产审计」展开时加载，显示逐候选的三维分、目录
判决和去向（旧 run 审计的摘录/证据场景列按键存在性容错渲染）。
judge 中断时仍显示送审候选。逐次 judge 和复判评审响应可展开查看
（trace 统一键族 `{batches, errors, salvaged}`），
未完成的评审条目会列出对应的失败或预算耗尽原因。

`live.json` 在影片产出和整片复判完成时更新。前端轮询直到取得最终报告。
最终产物包括 `meta.json`、`raw_results.json`、`report.json`（schema 5）、
`report.md`、`metrics.csv`、生产 `audit/` 和评审 `review/`。CSV 中每个比例的 `n`
对应其实际分母。报告提示部分运行、同模复判复读对照、旧协议 run 与样本不足。

---

## 6. 三条通用纪律

1. **`None` ≠ 0**。算不出就报"暂无"并排除在聚合外。把无样本、分母为 0、
   算不出 当作 0，是评测代码最常见的错误来源，且会让结论方向反转。
2. **换口径必须换组**。不同嵌入模型、不同 LLM、不同轮数的分数不可直接比较，
   只在自己这一组内部做前后回归。
3. **消融只改一个字段**。改两处之后无论结果如何都无法归因，实验等于白跑。