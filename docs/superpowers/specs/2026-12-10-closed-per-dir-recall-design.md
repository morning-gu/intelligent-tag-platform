# 闭环分目录召回与预算方案设计（producer v10）

日期：2026-12-10。状态：待用户评审。

## 意图与动机

闭环分类链路的召回从「全局 top-k 余弦」改为「按目录预算分配」：每个参与
打分的目录获得保底 + 随规模阶梯增长的召回名额（`C_i`），目录内按余弦取
top `C_i`；打分批次按文档均衡分配；选择阶段从「凡有召回的组都保底」收紧
为「组内最高 Sf 超阈值 Z 的有效目录才保底」。旧全局召回路径以设置开关
保留，供同代码 A/B。

为什么：

- **目录饥饿**：现状全局 top-50（`recall.py:46`，`recall_top_k_per_type=50`）
  一把排序，大目录可占满席位，小目录零候选——选择层的每组保底只对
  「有召回的组」生效（`producer.py:249`），零召回目录永无出场机会；
- **成本与 K 解耦**：召回量 50 与输出上限 M 无关，批大小默认 1 →
  每候选一次 LLM 调用。dev 库实测（8 个非空参与目录 / 221 标签）：
  新方案 ΣC_i=100、**20 个打分批/片**，现状最多 **50 次调用/片**；
- **目录多样性前移**：每个非空目录保底 `min(G·B_0, T_D, N_i)` 条候选
  （B_0=2，小目录底座 10 条）。

## 已裁决（用户拍板 2026-12-10）

| # | 裁决 |
|---|------|
| 1 | 文档的「相关性分数」即 Sf（复合分公式 0.2/0.5/0.3 不变） |
| 2 | 默认值：K=10、R=5、G=5、T_D=50、Z=0.5 |
| 3 | 门控机制保留（applicability ≥ 4） |
| 4 | 只针对 content 粒度标签执行 |
| 5 | 分类只针对 dir_static / dir_dynamic 目录执行 |
| 6 | 未使用的变量（Y、N_S）不新增 |
| 7 | 允许实际召回总数超过预期总数 T |
| 8 | K 即 `policy.max_tags`，默认 30 → 10；评测输出降至 ≤10/片，R@20 与 K=15/20 档位退化为实际 R@10，报告档位调整另立任务 |
| 9 | Z=0.5 按文档：组内最高 Sf > Z 的目录才有保底资格 |
| 10 | 加开关保留旧全局召回路径（A/B 用） |
| 11 | D = **非空**参与目录数：N_i=0 的目录不进 P/D/N，不稀释其他目录的保底（dev 库 D=13→8，B_0=1→2，小目录 C_i 底座 10） |
| 12 | `prompt_version` 不动（模板未变，遵守 producer.py「版本=模板代次」口径）；评测 meta.json **增记 `closed_recall_mode`**（additive），A/B 两臂事后可辨；生产任务不加字段（settings 走 .env，git 即版本） |

## 方案选择（approaches）

**开关语义**——三选一，选「只切召回策略」：

1. **只切召回（选定）**：`closed_recall_mode = global | per_dir` 只决定
   候选从哪来；分批（G=5）、选择（Z 有效目录保底）、K=10 对两个模式
   **无条件生效**。A/B 是单变量实验，正好隔离召回策略的贡献；代价是
   global 模式不再是历史行为的逐字节复现（批大小与选择口径随新默认走）。
2. 整包切换（召回+分批+选择随开关全切）：global 模式字节级保真，但 A/B
   有多变量混杂，且选择层要维护两套。
3. 双 producer（新 mode）：装配层改动大，无对应收益。

**G 的落点**——复用 `closed_batch_size`（默认 1→5），不新增配置：文档把
G 同时用作召回阶梯步长（`λG`）与打分批上限，是同一旋钮；两模式共享，
A/B 两侧成本行为一致。

**K 的外溢消解**：`GenerationPolicy.max_tags` 默认 30→10 后，websearch
模式把该字段当「奖项条数上限」（`websearch/producer.py:273`，注释称
默认 30 够用）会被殃及。websearch producer 改钉模块常量 30（该字段前端
本就不暴露、无人覆盖），一行消除外溢。

## 公式与口径

**参与集合 P**（per_dir 模式的预算与过滤口径）：

```
P = policy.dir_ids 范围（含子目录）
    ∩ dir_type ∈ {dir_static, dir_dynamic}
    ∩ applicable_scope = content
    ∩ N_i > 0（N_i = 该目录索引可用标签数：非 deprecated、非
      placeholder——与 library_index 的过滤同口径 library.py:469，
      C_i 是召回上限，须对着真实可召回池封顶）
N = Σ N_i（P 内索引可用标签数）    D = |P|（非空参与目录数）
```

N_i=0 的目录（含全部标签 deprecated/placeholder 的目录）不进 P——不占
预算份额、不稀释其他目录的保底（裁决 11）。global 模式的参与集合维持
现状（全范围召回 + 事后剔 dir_asset），scope/dir_type 过滤只作用于
per_dir 模式。

**P 过滤的位置（关键）**：在 producer 内、生成腿合并**之后**执行——镜像
现有 dir_asset 事后过滤模式（`producer.py:237-239`）。生成腿映射到 P
之外的候选（asset 目录 / 非 content scope 目录）与今天 asset 目录候选
同款命运被剔除；空候选判空在合并过滤后执行（现状顺序）。
`recall_candidates_per_dir` 内部按 P 计算预算，但最终候选池由 producer
统一过 P 滤网。

**预算**（K=policy.max_tags 钳非负后参与）：

```
T   = K × R
N_R = ceil(T / D)
B_0 = max(1, ceil(N_R / G))
B_i = B_0 + floor(N_i / (λ·G))
C_i = min(G·B_i, T_D, N_i)
```

**目录内召回排序**：查询列表沿用现状（[摘要, 场景1..n, +tone]），每条
标签取跨查询最高余弦，目录内降序取 top C_i；tie-break 沿用（余弦并列
按索引序）。Semb 语义不变（候选自带该余弦进 Sf）。

**组间顺序**（per_dir 模式）：按 `library.dirs()` 库序遍历目录，组内
余弦降序。global 模式保持现状召回序。

**分批**：

- per_dir 模式：`S_i = ceil(C_i' / G)`（C_i' = 该组实际候选数——生成腿
  合并进来的候选会让组超过 C_i，属已裁决口径 7 允许的超预算），均衡
  分配：`q = floor(C_i'/S_i)`，`r = C_i' mod S_i`，前 r 批 q+1 条；
- global 模式：保持现状顺序切片（`producer.py:276`）。

**选择**（两模式同口径，无条件生效；顺序沿用现状「挂载解析在选择前」）：

```
门控 A≥4 丢弃（保留现状）→ 编造 id 剔除（保留）→ 挂载解析（content
恒成功，代码路径保留）→
有效目录 = 组内最高 Sf > Z 的组，F = 有效目录数
  F ≤ M：每个有效目录保底组内最高 Sf 一条
  F > M：按组最高 Sf 降序取前 M 个目录保底
剩余名额：其余判定按 Sf 降序补足 M − len(保底)，输出整体按 Sf 降序
```

文档阶段二「先 >Z 后 ≤Z 两档补足」与「Sf 降序补足」数学等价（同一分数
做阈值与排序键），自动满足，不单独实现。M = max(policy.max_tags, 0)
钳制语义保留。

## 配置

| 配置 | 类型/默认 | 说明 |
|------|-----------|------|
| `closed_recall_mode` | str = `"per_dir"` | `global`（旧路径）/ `per_dir`（新路径）；非法值启动即错（校验款式同 `closed_evi_weights`） |
| `closed_recall_multiplier` | int = 5 | R，召回倍数；T = K×R |
| `closed_recall_lambda` | int = 6 | λ，召回批次递增系数 |
| `closed_recall_per_dir_cap` | int = 50 | T_D，单目录召回上限 |
| `closed_selection_threshold` | float = 0.5 | Z，有效目录判定门槛（Sf 上） |
| `closed_batch_size` | 1 → 5 | G，两模式共享 |
| `GenerationPolicy.max_tags` | 30 → 10 | K；closed 语义（websearch 已解耦钉 30） |
| `recall_top_k_per_type` | 50 不变 | 仅 global 模式消费 |

校验（启动即错，款式同 `closed_evi_weights`）：`closed_recall_mode` ∈
{global, per_dir}；`closed_recall_lambda` ≥ 1（λ=0 会让
`floor(N_i/(λG))` 除零）。

## 模块改动

1. **`closed/recall.py`**：新增 `recall_candidates_per_dir(library,
   embedder, queries, *, dir_ids, k, multiplier, batch, lambda_,
   per_dir_cap) -> list[RecallCandidate]`——P 计算（含 N_i>0 过滤）+
   预算公式 + 目录内余弦排序。`library_index` 一次构建全范围索引后按
   dir 分组（嵌入成本不变）。现有 `recall_candidates` 原样保留
   （global 模式）。
2. **`closed/producer.py`**（v10 增量）：
   - 召回分支：`closed_recall_mode` 分派两条路径；tone 查询扩展与生成腿
     合并逻辑两路径共用；
   - per_dir 路径：P 过滤在合并之后执行（见「参与集合 P」节），空候选
     沿用现有 `ValueError`；
   - 均衡分批（per_dir 模式替换顺序切片）；
   - 选择改造：每组保底 → 有效目录保底（Z 判定），截断与补足逻辑结构
     不变；
   - trace 采集点不变；均衡分批下 batch 序号改为组内批序 0..S_i-1
     （global 模式维持 start//batch_size）。
3. **`settings.py`**：上表 5 个新配置 + `closed_batch_size` 默认 5 +
   mode/λ 校验。
4. **`generation/base.py`**：`max_tags` 默认 10（docstring 同步）。
5. **`generation/websearch/producer.py`**：奖项上限钉常量 30。
6. **`services/eval/service.py`**：meta.json 增记 `closed_recall_mode`
   （additive 一个键，起跑时从 settings 读；裁决 12）。
7. **前端**：`GenerationTasks.tsx` 最大标签数占位符「默认 30」→
   「默认 10」（含 3 处测试键 `GenerationTasks.test.tsx:383,393,396`、
   `api/generationRuns.ts:168` 注释）——仅提示文案，无结构改动。
8. **测试**：`test_generation_closed.py`（预算公式、均衡分批、Z 选择、
   两模式开关、空候选、K=0 钳制、生成腿超预算合并与 P 外剔除）、
   `test_closed_eval.py`（新默认干跑 + meta 的 mode 字段）、websearch
   用例（30 钉死）。MockLLM 按 tag_id 哈希采样（键 run_id），批构成
   变化不破坏确定性，断言改调用计数与选择结果。

## 边界语义

- P 为空（范围内无 static/dynamic + content + N_i>0 目录，或生成腿
  映射后仍无候选）→ 候选空 → 沿用现有显式失败（提示语不变）；
- K ≤ 0：钳 0 保留——B_0 仍为 1（max(1,…)），召回照常，选择输出空；
- T_D ≤ 0：按字面 min 语义 → C_i=0 → P 过滤后空候选失败（不做
  「≤0 视为不限」的特殊分支）；
- Sf 并列：沿用稳定排序（先出现者胜）；
- 挂载：per_dir 模式下全部候选恒为 content scope，`resolve_mount` 恒
  成功；代码路径原样保留（scope 兜底分支仍在，global 模式可命中）。

## 影响面

- **闭环评测**：干跑经 `load_assembly_context("closed")` 走默认
  policy → M=10，每片输出 ≤10 条；报告 K 档位 (10,15,20) 与 R@20 退化
  为实际 R@10——已裁决接受，档位调整另立任务；评测代码仅 meta 增记
  `closed_recall_mode` 一键（裁决 12）；
- **A/B 手册**：同库同数据集，`closed_recall_mode=global` 与
  `per_dir` 各跑一次，其余配置相同；两臂靠 meta.json 的 mode 字段
  事后可辨；
- **前端/漏斗 UI**：trace 形状不变（批次数变少、批内标签变多）；
  生成任务表单改一处占位提示文案（「默认 30」→「默认 10」）；
- **旧数据**：历史 run 的报告读取不受影响（报告与管线解耦）；
  `prompt_version` 保持 "2" 不变（裁决 12）。

## 留给 builder

- 均衡分批的批序号在 trace/llm_raw 目录名里的具体呈现（批序 0..S_i-1）；
- settings 校验异常的具体类型与文案（沿用 `closed_evi_weights` 款式）；
- 生成腿映射候选加入 per_dir 组后组大小超 C_i 的批次数重算细节；
- 存量用例的断言更新清单（调用计数、选择结果、批构成）。
