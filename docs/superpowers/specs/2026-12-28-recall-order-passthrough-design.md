# 召回序直通对照臂（recall_order）设计稿

- 日期：2026-12-28
- 状态：已批准（对话短设计收敛，用户拍板「ok」）
- 关联：整库直选弃用期（闭环策略化 spec §8 拍板 7）；召回×排序矩阵归档（docs/close/2026-12-25-recall-rank-experiment-matrix.md）§3.1 下界表与 §5 对照缺口

## 1. 背景与动机

矩阵 30/30 归档后，对照实验的真缺口之一是「单调用基线锚」：现行直选锚（68f2/b931）混入「220 标签全库判断任务」的形式变量。召回序直通与管线共享召回腿，唯一变量是去掉排序+评分链——测的是管线增值本身。同时直选处于弃用期（下个大版本删除），需要替代锚落地后退役才有依据。

已有近似数据：65ee 召回原序直取 top-10 = 0.698/0.617/0.607（K50 池截断，离线口径）。直通臂官方化后与该行构成「覆盖导向 vs 精度导向提示词」对照对。

## 2. 目标 / 非目标

**目标**
- 排序词表新增第 4 个策略 `recall_order`（召回序直通）：零 LLM/网关排序调用，最终输出 = 召回池原序前 max_tags。
- 对照臂 run：`recall=[llm_global top_k=10]` + `ranking=[recall_order]`，131 部全量，官方 run provenance。
- 指标口径与全表可比：nDCG@10、P@10(N=3) 直接可比；P@10(θ.2)/R@10(θ.8) 以「无阈直取」语义报告（见 §4）。

**非目标**
- per_dir 召回的直通（离线下界已有：6396 目录库序 0.284/0.530/0.284）。
- `recall_order` 参与任何融合（RRF/weighted）。
- 挂载级粒度（scene/character）与直通组合——挂载打分段是独立 LLM 调用，破坏「单调用」对照语义。
- 提示词改动：llm_global 召回提示词 K 已参数化，「直接召回 10 个」= `top_k=10` 配置。

## 3. 机制设计

### 3.1 配置层（run_config.py）

- `RANK_RECALL_ORDER: str = "recall_order"` 入 `RANK_STRATEGIES` 词表。
- `RankStrategySpec` 条目仅 `type` 有效（不消费 input_domain/criterion/top_k；收尾裁定 2026-12-28：多余参数 ValueError——词表纪律「参数不得静默忽略」，防未来重构静默消费）。
- 交叉校验新增：`recall_order` 在场时与其他排序策略互斥（单独使用）；`retention=per_dir` 时拒绝（非目标）；挂载级 target_scopes 时拒绝。
- 既有校验自然覆盖：置信度开启须 relevance_est 在场（直通不含 → 拒）；weighted 融合须 ≥2 路且 relevance_est 在场（直通不满足 → 拒）。

### 3.2 编排层（producer.py `_produce_v2`）

- 直通分支（先于现有三腿分派）：`content_rows` 从 `content_pool` 按现序（召回腿输出序）建行，**sf=1.0 等分**——与直选臂「产出分数全为 1」同构的无分数语义。
- 建行配套：`verdict_by_key` 记未打分态（score=0，参照 ：642-667 无 relevance_est 路径）；trace 终态收敛 kept / m_cap（M 名外）——漏斗不变量（终评 I2）与既有路径同款。
- 输出序：sf 全 1 + 稳定排序 → 落盘序 = 池原序。retention=global 走既有 `top_select`（纯 top-M，无阈值环节）。

### 3.3 指标口径

- sf 全 1 → θ.2/θ.8 全过：P@10(θ.2)/R@10(θ.8) 数值 = 无阈 P@10/R@10。指标计算代码零改动。
- nDCG@10 读落盘序 = 池序（有效——比直选多一层信息）；P@10(N=3) 名次窗口径，与分数无关。
- report.md 说明行（仿直选 banner，report.py:66-71 模式）：「召回序直通 run：排序分数无语义（全 1），θ 列 = 无阈直取口径；输出序 = 召回池原序，nDCG 反映池序质量」。

### 3.4 留痕

- `meta_config` 照记 `ranking.strategies=[{type: recall_order}]`（v2 形状不变）；`config_from_meta` 往返还原。

## 4. 备选方案与落选理由

| 方案 | 落选理由 |
|---|---|
| 放行 `ranking.strategies=[]` 空清单 | 语义靠约定、meta 不自述；牵连「非空清单」纪律与多处校验 |
| 直通建行 sf = 召回名次分 (k−i)/k | K10 池名次分 0.9→0.0，指标侧 θ.8 静默截到前 2 名——失真 |
| K50 池直取（复用 65ee 口径） | 不测「精度导向提示词」效应；且仍是离线/截断口径，非官方 run |
| 离线口径继续算（不改管线） | 无官方 provenance，每轮手写脚本；对照锚非一等公民 |

## 5. 验收

1. 解析/校验/建行/留痕测试全绿（TDD）。
2. 对照 run 起跑成功：llm_global k10 + recall_order，131/131 succeeded。
3. 数值对账：与 65ee 下界行（同池 K50 截断）方向一致；vs REF 0.838/0.658/0.750 差距符合「远逊管线」预期；nDCG/P@10(N=3) 与全表可比。
4. 归档文档 §3.1 对照锚点表增行 + §5/§6 同步；可视化页基线表同步（untracked，不入库）。
