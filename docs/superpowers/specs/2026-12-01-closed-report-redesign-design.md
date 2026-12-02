# 闭环评测报告重设计（θ 三档锚 + N 名次轴 + 分级 nDCG + 漏斗聚合）

日期：2026-12-01 · 状态：已批准并实施（Tasks 1-9 落地，见
docs/superpowers/plans/2026-12-01-closed-report-redesign.md；口径变更声明
见 docs/eval.md §4） · 前置讨论：brainstorming（口径研究 15+ 轮；
四项 AskUserQuestion 拍板 + 四条用户修正，见 §4）

## 1. 意图与动因

经过 15+ 轮指标口径研究（阈值真值 vs 名次真值、三档分级 nDCG、先验基线
口径反转、GT 集合选择裁定），闭环评测报告呈现定稿为：

**主口径 = θ 阈值（0.2/0.5/0.8 三档，0.5 为 genome 校准锚）+ N 名次轴
（GT top-N·K，稳健性补充）+ 分级 nDCG 双呈现（连续 + 0/1/2 三档）+
漏斗整体聚合 + 单片双门明细。**

动因：

- θ0.4/0.6 行在历轮 run 中无判别信息，退役；0.5 是 MovieLens genome 官方
  校准的「标签适用于影片」语义锚，进主网格；
- K 档 5/40 脱离产出现实（产出现测中位 16 条/片），收敛 10/15/20；
- 名次真值（top-N·K）对分数标定噪声免疫（gt 是银标准，绝对分可疑时片内
  名次更稳），作为稳健性附表；全序比较的正典工具 Spearman 已有；
- 分级 nDCG（0/1/2 线性增益）对齐平台三档惯例（不相关/有相关/高相关），
  且 (0.5,0.8) 组合具判别力（先验基线结论反转的机制所在）；
- funnel trace 已落盘（2026-11-26 设计）但只有单片视图——整体漏斗聚合
  是呈现缺口；
- 记录行/基线对照承载 双口径（阈值/名次）× 双方向（产出质量/漏检覆盖）
  的监控面板。

## 2. 目标 / 非目标 / 反目标

**目标**

- 口径层：N 系指标原语、分级 nDCG 增益、档位常量收敛
  （θ 3 档 × K 3 档 × N 3 档）；
- 起跑侧自定义档位退役（用户 spec 原话「启动阈值：档位只设置三档」）：
  POST /runs 的 thetas/ks 参数与创建表单「θ/K 档位」输入删除，档位全局
  固定；新 run meta 落固定档（worker 读 meta 的现状路径不变），旧 run
  meta 不重写；
- report.json schema 升版：θ×K 网格 9 格纯 P/R、新增 N×K 网格（双 R 列）、
  新增 nDCG 节（连续 + 三档）、baselines 扩五指标；
- 记录行五指标 + 全历史一次性回填迁移；
- 报告页 8 节 + K/θ1θ2/N 三选择器（全组合预计算，前端切换零请求）；
- 整体漏斗：读侧聚合端点（五级 + 各级丢弃数）；
- 单片明细：折叠行五指标、produced 双 hit 门、misses 一表双标记 +
  lost_at 扩枚举、单片漏斗五级点击下钻候选踪迹；
- 对账测试：单片 ↔ 网格/节零漂移扩展到 N 系与分级 nDCG。

**非目标**

- 评测执行与 trace 采集零改动（2026-11-26 设计红线：采集是纯观察者）；
- 逐 evidence 级评分细目（不落盘，llm_raw 走专用下载端点）；
- 指数增益 nDCG（2^g−1）——已否，只做线性 0/1/2；
- 覆盖分布、Spearman 两节：不动；
- θ 不支持自由输入，选择器限三档值；
- 开放评测侧：零改动。

**反目标**

- None≠0 纪律任何位置破坏（空 θ 集、IDCG=0、无 trace 老 run、旧 schema
  report.json → 一律「暂无」，不是 0）；
- 同一指标跨视图异义（记录行与基线表的 R@K(N) 必须同分母）；
- 基线对照挑数（五指标对先验会讲不同故事——连续 nDCG 系统 −1.4pt、
  三档 0.5/0.8 系统 +6.7pt——全列，口径注释说明，这正是各指标问不同
  问题的证据）。

## 3. 约束与既定事实

- `closed_ranking.py` / `movie_breakdown.py` 纯标准库红线（不 import
  fastapi/numpy/scipy）；
- 选择器全组合 = K(3) × θ 对(3) × N(3) = 27 组合，全部预计算进
  report.json；
- 确定性 tie-break 一律 (-分, tag_id)；
- 置信区间沿用 `ranking.bootstrap_ci`（2000 次、seed 20260101、95%）；
- 随机基线一律解析解不采样（`ranking.random_baseline` 已含 nDCG 解析式：
  期望 DCG = 全表均值增益 × 折扣和）；
- 先验基线 = 全局均值 gt 排序固定列表（`report.py` 现状 `_prior_ranking`），
  N 系/分级按同式逐片算；
- 两个最新 run（154.212 run-20261127、147.3 run-20261130）raw 行
  131/131 全带 trace；早于 2026-11-26 的 run 无 trace（如 147.3
  run-20261125）→ 漏斗「暂无」；
- funnel trace 不可回补（采集只能发生在 run 当时）——迁移只重算指标，
  不动 trace。

## 4. 已拍板方案选择（approaches）

| 决策点 | 选定 | 被否方案与理由 |
|---|---|---|
| R@K(N) 分母 | N×K 网格双列（R固k + R真值窗全出）；**行级**（记录行/基线表/单片折叠行）一律 交集/K（固k） | 全标准召回：记录行与 P@K(N) 近重复、监控数级降到 0.23；全固k：网格丢真值窗方向 |
| 指标深度 | 报告页全部跟随 K 选择器；记录行固定 @10 | R 固定 @10（P@20 vs R@10 跨深度对照弱化）；现状 P@10/R@20 双深度 |
| nDCG 位置 | 移出 θ×K 网格，独立第 5 节（连续+三档） | 网格保留（θ 行只换 n_valid 的「同指标多连发」） |
| 旧 run 历史 | 一次性回填迁移（按 raw 重算 report.json） | 暂无（页面多轮趋势列断档） |
| 报告页默认 θ 对 | (θ1,θ2)=(0.2,0.8)（与记录行、平台三档惯例同源） | (0.5,0.8)（分级判别力更高，但与行口径分叉） |
| 基线随机行 | 五指标全出（解析解） | 只出 P/R（现状契约） |
| 记录行构成 | 五列：P@10(θ0.2) / R@10(θ0.8) / P@10(N=3) / R@10(N=3)=交集/10 / nDCG@10三档(0.2,0.8) | 四列（无 nDCG，用户修正 2 加入）；coverage_median 退役（覆盖节已有） |

**P 分母双轨（明示的已知不对称，不隐藏）**：

- P@K(θ) 沿用平台原语 `precision_at_k`——分母固定 K（短列表罚分，
  现有 report 格值连续不变）；
- P@K(N) 按用户公式 交集 / |ranked[:K]|（系统 top-K 实际条数；ranked =
  计分清单 = produced ∩ GT 空间，与全口径「空间外条目不占坑」纪律一致，
  参考锚点 run 上库=gt 空间故与「产出数」等价）——与历轮复核数字连续
  （P@10(N=3)=0.7115 等）；若改固定 K 则与 R固k 完全相等、两列失去
  存在意义；计分清单为空的片（如 147.3 run 产出 0 条的 Ocean's Twelve）
  记 0.0——真实零产出非缺数据，与 None≠0（没数据）不冲突；
- 两者靠 (θ)/(N) 后缀区分，docs/eval.md 口径变更记录写明。

## 5. 口径定义（精确公式）

**档位常量**

- `DEFAULT_THETAS = (0.2, 0.5, 0.8)`（原 (0.2, 0.4, 0.6, 0.8)）
- `DEFAULT_KS = (10, 15, 20)`（原 (5, 10, 20, 40)）
- 新增 `NS = (1, 2, 3)`
- θ 选择器组合：(θ1,θ2) ∈ {(0.2,0.5), (0.2,0.8), (0.5,0.8)}（θ1<θ2）

**样本构造（不变）**：ranked = produced ∩ GT 空间，按 (-sf, tag_id) 序；
relevance = gt ∩ 库；系统 top-K = ranked[:K]。

**GT 侧**

- θ 集(θ) = {t : gt(t) ≥ θ}（≥ 边界，平台惯例）；
- 名次窗(K,N) = gt 降序 (-gt分, tag_id) 前 N·K 个。

**指标（宏平均 = 先逐片后平均）**

| 指标 | 公式 | 分母 | 空集处理 |
|---|---|---|---|
| P@K(θ) | \|top-K ∩ θ集\| / K | 固定 K | θ集空 → P 记 0（原语现状；网格靠 valid θ 预滤进平均） |
| R@K(θ) | \|top-K ∩ θ集\| / \|θ集\| | θ集大小 | θ集空 → None 剔除，n_valid 降 |
| P@K(N) | \|top-K ∩ 窗\| / \|top-K\| | \|ranked[:K]\|（计分清单条数） | 清单空 → 0.0（零产出，非缺数据） |
| R@K(N)·固k | \|top-K ∩ 窗\| / K | 固定 K | 恒有定义 |
| R@K(N)·真值窗 | \|top-K ∩ 窗\| / (N·K) | N·K | 恒有定义（窗恒 N·K ≤ 60 < 83） |
| nDCG@K 连续 | 现状原语（grade=gt 原分，理想=全 83 降序前 K） | — | IDCG≤0 → None 剔除 |
| nDCG@K 三档(θ1,θ2) | grade(v)=2 若 v≥θ2，1 若 v≥θ1，否则 0；增益线性 0/1/2；折损 1/log2(i+1)（i 从 1）不变；理想 = 全 83 标签分级降序前 K | — | IDCG≤0 → None 剔除（(0.5,0.8) 下 2 片） |
| Spearman | 现状原样 | — | 现状 |

**随机基线（解析解，逐片算后宏平均）**

- θ 系（现状）：E[P@K(θ)] = |θ集|/83；E[R@K(θ)] = K/83；
- N 系（新，恒常数）：E[P@K(N)] = E[R固k] = N·K/83；E[R真值窗] = K/83；
- nDCG（连续/分级同式）：E[nDCG@K] = (Σgrade/83 × Σ_{i=1..K} 1/log2(i+1))
  / IDCG@K——`ranking.random_baseline` 现成原语，relevance 需覆盖全部
  83 标签（不相关填 0）。

**记录行（固定口径，不跟选择器）**

> P@10(θ0.2) | R@10(θ0.8)（标 n_valid）| P@10(N=3) | R@10(N=3)=交集/10
> （固k）| nDCG@10 三档(0.2,0.8)

五值全部自 report.json 各节读取（θ 格 (0.2,10)/(0.8,10)、n_grid 格
(10,3)、ndcg 节 (0.2,0.8)@10）——记录行是各节的视图，不自算。

## 6. report.json schema（节级形状，键名留给 builder）

- **不动**：banner / sample_accounting / coverage / spearman /
  failed_movies / warning / calibre / note；
- **grid（θ×K，9 格）**：{theta, k, n_valid, precision, recall,
  precision_ci, recall_ci, precision_random, recall_random}——
  **ndcg/ndcg_ci 从格内退役**；
- **n_grid（新，K×N 9 格）**：{k, n, p, p_ci, r_fixk, r_fixk_ci,
  r_gtwin, r_gtwin_ci, hits（全 run 命中总数 Σ|top-K∩窗|，int——
  对账用：宏 R固k = hits/(n·K) 精确成立；前端可不出列）,
  n_valid（=ok 片数，恒满）, random{p, r_fixk, r_gtwin}}；
- **ndcg（新）**：continuous@K（K=10/15/20，带 ci/n_valid）+
  graded{lo, hi, k}（3 组合 × 3 K，带 ci/n_valid）；
- **baselines**：先验行补 n_grid 同形状 + graded nDCG 同形状；θ 网格
  先验格的 ndcg 退役对齐；随机行数据在格内/节内嵌（θ 系现状格内
  random 键），N 系/分级同法；
- **report.md / metrics.csv 随新 schema 同步重做**（三件套仍走
  write_report 同一路径）：md 渲染新节（格内 nDCG 退役后表格重排，
  现状 render 会在 ndcg 键缺失时 KeyError，必改）；metrics.csv 长表
  承载 N 系与分级行（增 n 列与 lo/hi 列）——csv 是下载交付契约，
  口径与 report.json 同源；
- **整体漏斗不入 report.json**：读侧从 raw trace 派生（单一事实源 =
  逐候选行，与 2026-11-26 漏斗设计同哲学）；
- schema 版本键递增（机制留给 builder），读侧对旧 schema 容错：
  键缺失 → None「暂无」。

**基线对照表 = 视图**：前端从 grid / n_grid / ndcg / baselines 各节
join 出 系统/先验/随机 三行 × 五指标，不落第二份聚合数据。

## 7. 读侧 API

- **记录行**（ClosedRunSummaryOut）：五指标字段（自 report.json 各节读）+
  R@10(θ0.8) 的 n_valid；coverage_median / ndcg10 / p10 / r20 旧字段退役；
- **整体漏斗（不新增端点）**：提升/扩展现有客户端聚合块
  （ClosedEvalMovieTable 内 RunFunnelSummary）为五级呈现 + 各级丢弃数
  ——十键求和减法链：召回 Σn_recall → 提及 Σn_mentioned → 门控过
  （−Σn_gate）→ 挂载过（−Σn_unmountable）→ 产出 Σn_kept（−Σn_m_cap
  截断）；数据走既有单片摘要载荷（该表同时服务报告页第 8 节与
  ClosedEval.tsx 进度明细 live 视图——同路聚合，live 视图不受损）；
  既有「每片存活率 / 合计覆盖 N/M」两统计保留；无任何片带 trace →
  整体「暂无」（None≠0）。服务端聚合端点方案已否——与客户端聚合
  并存会出现两个口径来源的「整体漏斗」；
- **单片摘要**（summarize_movies）：query 参数 k/theta1/theta2/n
  （缺省 10/0.2/0.8/3）；θ/k 校验基准从 run meta 档改为模块固定常量
  （旧 run meta 档 (0.2,0.4,0.6,0.8) 不含 0.5，按 meta 校验会让
  (0.5,0.8)/(0.2,0.5) 组合在旧 run 上误 400）；行指标扩五项
  （P@K(θ1) / R@K(θ2) / P@K(N) / R@K(N)固k / nDCG@K三档），排序键仍
  p_at_k(θ1) 升序（失败置顶、null 垫底、同分按 tt）；
- **单片明细**（breakdown_movie）：同参数；
  - produced 行 hit 扩双门：hit_theta1（gt ≥ θ1）+ hit_n（t ∈ 窗(K,N)），
    现 hit(θ_r 单门) 退役；
  - **misses 语义变更**：miss = 相关 ∧ 不在系统 top-K（原口径 =
    未产出）。θ2 门漏检 = gt≥θ2 ∧ ∉top-K；N 门漏检 = ∈窗(K,N) ∧
    ∉top-K；两门一表双标记列；
  - lost_at 扩枚举 **kept_below_k**（产出但排在 K 外：管线无罪、排序
    不力）——kept 且在漏检中出现不再回 None，明确归排序档；
  - trace 透出形状不变；
- **漏斗五级点击 → 候选踪迹**：trace candidates 已透出
  （TraceCandidateOut），前端按级过滤（召回=全部候选、提及=
  applicability≠None、门控丢弃=outcome gate、挂载丢弃=unmountable、
  截断=m_cap、产出=kept）——纯前端工作。

## 8. 前端

- **ClosedEval.tsx 历史表**：五列趋势（记录行口径，见 §5）；新建评测
  表单的「θ/K 档位」输入退役（§2 起跑侧拍板）；
- **ClosedEvalReport.tsx 重排 8 节**：
  1. **基线对照**：系统/先验/随机 × 五指标（P@K(θ1) / R@K(θ2) /
     P@K(N) / R@K(N)固k / nDCG@K三档），全跟选择器；现状「汇总五卡」
     退役并入本节（覆盖中位/Spearman 宏已有专门节）；
  2. **整体漏斗**：RunFunnelSummary 聚合块提取提升（报告页/进度明细
     两视图共用），五级计数 + 每级丢弃数；渲染沿闭环漏斗条形态
     （FunnelBars 模式），开放侧 FunnelChart.tsx 零改动；聚合视图
     不做候选下钻（单片漏斗才有踪迹）；
  3. **θ×K 网格**：9 格 P/R/n_valid（±CI）；
  4. **N×K 网格**：9 格 × P/R固k/R真值窗（±CI）；节脚注一句
     「(K=20,N=3) 真值窗 = top-60/83（宇宙 72%），解释力弱；论文引用
     口径建议 N≤2」；
  5. **nDCG 节**：连续 @K 恒显 + 三档（跟 θ1/θ2 选择器）@K；
  6. **覆盖分布**：不动；
  7. **Spearman**：不动（宏 + 每片 Collapse）；
  8. **单片明细**（ClosedEvalMovieTable）：折叠行五指标 + 现有
     spearman/n_produced/n_relevant/funnel 十键；展开 produced 表
     （标签/sf/conf/GT分/hit(θ1)/hit(N)/evidence_count；行点击展开
     完整字段组合：sf/confidence/evidence_count/applicability/recall/
     outcome——逐 evidence 细目不落盘，说明文案如实标注边界）、
     misses 一表双标记列 + lost_at、单片漏斗五级点击 → 候选踪迹表；
- **选择器**：K(10/15/20) / θ1θ2（3 组合）/ N(1/2/3)；默认
  K=10、(0.2,0.8)、N=3；全部从预计算节取值，切换零请求；
- **取格约定退役**：`pick_theta` / `pick_k` 及前端「最近有值格」逻辑
  删除（选择器直取；缺省值 0.2/0.8/10 仍作 query 参数默认保留）。

## 9. 历史回填迁移

- 一次性脚本：遍历 closed runs（154.212 与 147.3 各执行一遍）；
  raw_results.json 存在 → 按 §5 口径重算，经 write_report 同一路径
  重写三件套（report.json / report.md / metrics.csv——只重算 json 会
  造成新 json + 陈旧 md/csv 的不一致对）；raw 缺失 → 三件全保留旧
  （读侧容错 → 新字段「暂无」）；
- 重算输入自举自 raw：tag 空间 = 各行 gt 键并集（ndcg_verify.py 已
  零漂移验证的路径），与当前标签库解耦（库版本漂移不进重算口径，
  calibre 照旧标 run 时版本）；
- 脚本内置 §10 锚点断言：对 run-20261127（在场时）核对 N 系/分级
  数值后再落盘（run 缺席则跳过断言）；
- trace 不补（§3 红线）——旧 run 漏斗按 None≠0「暂无」；
- 部署顺序：后端（口径+schema+API）→ 迁移 → 前端；或同包发布、
  迁移随部署执行一次（幂等：重复执行重算同一结果）。

## 10. 测试与对账（含 golden anchors）

- 对账模式（`test_reconciliation_with_grid` 同款扩展）：
  单片五指标 ↔ n_grid / ndcg 节 / grid 格零漂移；记录行五值 ↔ 各节；
  随机基线 ↔ 解析式；
- golden anchors（run-20261127-105959-4965，154.212）：
  - N 系 @K=10：P(N=1/2/3)=0.4127/0.6008/0.7115；
    R固k=0.3947/0.5786/0.6863；R真值窗=0.3947/0.2893/0.2288；
  - @K=15：P=0.4865/0.6812/0.8126；R固k=0.4183/0.5969/0.7125；
    R真值窗=0.4183/0.2985/0.2375；
  - @K=20：P=0.5399/0.7682/0.8960；R固k=0.4084/0.5870/0.6874；
    R真值窗=0.4084/0.2935/0.2291；
  - 分级 nDCG(0.2,0.8)：@10 = 0.6596（n=131）；(0.5,0.8)：@10 =
    0.4857（n=129）；
  - 连续 nDCG@10 = 0.6457599830592667（仓库原语逐位）；
  - R@10(θ0.8) 的 n_valid = 86（45 片 θ0.8 集空）；
- 锚点验证双轨：仓库测试用合成夹具钉公式（现有 test 模式，真实 run 的
  raw 不入仓库）；真实 run 锚点由迁移脚本在服务器上断言（§9）；
- None≠0 用例：θ0.8 空集片、(0.5,0.8) IDCG=0 的 2 片、无 trace 的
  run-20261125 整体漏斗「暂无」、旧 schema report.json 读侧容错。

## 11. 留给 builder 的决定

- report.json 具体键名与嵌套形状；schema 版本机制（版本键放哪）；
- ClosedRunSummaryOut 五指标字段命名；
- 前端组件拆分与交互细节（produced 行展开形式、踪迹表分页/过滤控件）；
- 迁移脚本工程位置（scripts/ 或 deploy-remote/）与执行方式（CLI 一遍
  vs 部署钩子）；
- 单片摘要行五指标的列宽/换行呈现（五指标 + 既有四列较宽，是否分组
  表头）。
