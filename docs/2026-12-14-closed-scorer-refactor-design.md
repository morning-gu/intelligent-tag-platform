# closed 评分架构重构：scorer 拆分 + scope 前置遍历（设计稿）

日期：2026-12-14 | 状态：已拍板（2026-12-15 七项决定见 §0，Phase 1+2 先行）| 上游：v4 契约（2026-12-13）、frame_budget（2026-12-12）、run_config（2026-12-12）

## 0. 拍板记录（2026-12-15）

1. **全量打分契约加入**：所有 scorer（relevance 与各证据腿）must-score-all——输出必须覆盖输入候选清单的全部 tag_id，parse 缺 tag_id → 确定性重试（不靠模型自觉，§4.2 第 6 步）。
2. **gate 默认 ≥4**：gate_threshold=0.75 与现状一致；0.5 档（score≥3）降为 per-run 配置臂，待新架构消融后再调整默认。
3. **视觉腿默认权重 0**：w_visual=0 时该模态**不调用模型**（腿整体跳过，含帧编码）；默认 evi_weights=(0.5, 0.5, 0.0)。开启仅当 w_visual>0 且 input_modalities 含 frame 且资产有帧。
4. **relevance 输入含台词**：数据按前端 input_modalities 档位裁剪（plot 档滤除台词、plot_dialogue 档保留——与 assemble.py 消融档位同轨）。
5. **Phase 1+2 先行**，A/B 消融后再决定 Phase 3-5；评测 run 需可配新旧 scorer 双臂（服务消融对照）。
6. **选择语义与现状一致**：per-dir 保底 + selection_threshold=0.5 + max_tags 单挂载口径不变；per-tag-cap=3 与多挂载实例口径延至 Phase 3 拍板。
7. **evidence 从 reason 正则提取**：score≥3 的 reason 须引用 scene_id（契约校验已含），每个被引用 scene_id 生成一条 Evidence（时间区间取该场景，description=reason 原文），重复去重（§5.6）。
8. **（2026-12-15 晚追加，真跑拍板方案 3）scene 引用校验软化**：§4.2 第 5 步的「score≥3 缺 scene_id 引用 → 重试」取消——run-20261215-152756-409a 实锤 Qwen3.8-27B 对氛围/风格类标签稳定写全片论述不引场景（重试也不补），硬校验成批杀片；现仅靠模板文案请求引用（best-effort），提取端对无引用 reason 产出空 Evidence（审计降级，指标与证据腿路径零影响）。模板文案强化（方案 1 的 A 部分）保留为后续可选项。
9. **（2026-12-16，Phase 5 执行）legacy 评分臂退役**——ab15 验收（131 片 v7 全量复跑 vs c8f7 全指标不显著、vs 基线增益保持）无回退后执行；Ccons 重评随行切 v5 证据腿（Sevi 方差语义不变）；旧 run（meta scorer=legacy）行内重试显式拒绝；评测请求撤 scorer 键。

## 1. 动机

当前 closed 生成评分存在四个结构性问题：

| 问题 | 根因 | 现状 |
|------|------|------|
| 模态评分无分档标准 | strengths.score 只写 1-5 整数，LLM 尺度不可比 | 跨标签 Sevi 不可比、Ccons 方差信号失真 |
| scope 后置挂载 | 所有标签混评，评完靠 resolve_mount 反查挂载点 | 角色标签在多角色场景解析不出唯一角色则丢弃 |
| 模态变体爆炸 | frame 有无导致 2 份模板 + 2 份重试 + 2 套模态元组 + 6 处条件分支 | 后续加 scope 维度将变成 6 份模板 |
| 评分互相影响 | applicability 与三模态 score 在一次调用里产出 | 锚定效应 + 光环效应，独立维度未从结构上保证 |

## 2. 架构总览

将当前 ClosedTagProducer 的单次调用拆为相关性评分 + 证据充分性评分两类 scorer，按 scope（content/scene/character）和模态（场景描述/场景台词/场景视觉）独立调用。

### 2.1 两类评分

| 评分类型 | 替代 | 作用 | 尺度 |
|---------|------|------|------|
| 内容相关性 | applicability | 逐单元门控：标签是否适用于该内容/场景/角色 | 1-5 |
| 证据充分性 | strengths 各模态 | 证据强度：各模态有多少证据支撑 | 1-5 |

### 2.2 相关性评分的两种门控模式

内容级标签采用全局门控：1 次调用，完整数据输入，判断标签是否适用于整部作品。

场景级和角色级标签采用逐单元门控：遍历场景/角色逐个评分，输入裁剪为该单元相关数据（摘要提供全局上下文），判断标签是否适用于当前场景/角色。逐单元门控的输出是每个场景/角色的独立相关性分数，过门的单元进入证据充分性评估。

| scope | 门控模式 | 遍历 | 输入 |
|-------|---------|------|------|
| content | 全局门控 | 无 | 完整数据 |
| scene | 逐场景门控 | 逐场景 | 摘要 + 角色表 + 当前场景数据 |
| character | 逐角色门控 | 逐角色 | 摘要 + 角色描述 + 该角色出场场景数据 |

### 2.3 三种 scope 的调用结构

**a. 内容级标签**（挂载在内容上，描述整部作品）

单挂载：每个标签产出 1 个实例，挂载在内容上。

| 评分 | 模态 | 遍历 | 输入 | 调用数 |
|------|------|------|------|--------|
| 相关性 | - | 无 | 完整数据 | 1 |
| 证据充分性 | 场景描述 | 无 | 全场景描述+氛围 | 1 |
| 证据充分性 | 场景台词 | 无 | 全场景台词 | 1 |
| 证据充分性 | 场景视觉 | 无 | 全场景关键帧（frame_budget 选取） | 1 |

**b. 场景级标签**（挂载在具体场景，遍历场景生成）

多挂载：同一标签可挂载在多个场景上，每个过门场景产出一个独立的标签实例，不同场景之间标签可以重复。

| 评分 | 模态 | 遍历 | 输入 | 调用数 |
|------|------|------|------|--------|
| 相关性 | - | 逐场景 | 摘要+角色表+当前场景数据 | N_scenes |
| 证据充分性 | 场景描述 | 逐过门场景 | 当前场景描述+氛围 | N_passing |
| 证据充分性 | 场景台词 | 逐过门场景 | 当前场景台词 | N_passing |
| 证据充分性 | 场景视觉 | 逐过门场景 | 当前场景关键帧 | N_passing |

N_passing = 相关性过门的场景数（relevance >= 3）。典型值 2-5（远小于 N_scenes）。
每个过门场景独立产出一个标签实例，挂载在该场景上，有独立的 Sf。

**c. 角色级标签**（挂载在具体角色，遍历角色生成）

多挂载：同一标签可挂载在多个角色上，每个过门角色产出一个独立的标签实例。

| 评分 | 模态 | 遍历 | 输入 | 调用数 |
|------|------|------|------|--------|
| 相关性 | - | 逐角色 | 摘要+角色描述+该角色出场场景数据 | N_chars |
| 证据充分性 | 场景描述 | 逐过门角色 | 该角色出场场景的描述+氛围 | N_passing |
| 证据充分性 | 场景台词 | 逐过门角色 | 该角色出场场景的台词 | N_passing |

无场景视觉模态。每个过门角色独立产出一个标签实例，挂载在该角色上，有独立的 Sf。

### 2.4 模态分解变更

| 当前模态 | 新模态 | 变化 |
|---------|--------|------|
| content（摘要） | 不单独评分 | 摘要降为所有调用的上下文，不作为独立证据模态 |
| scene（场景描述） | 场景描述模态 | 拆出台词，仅保留场景描述+氛围+地点 |
| frame（关键帧） | 场景视觉模态 | 仅改名，帧选取复用 frame_budget 逻辑 |
| -（新） | 场景台词模态 | 从 scene 模态拆出，独立评分（台词+台词情绪） |

## 3. 统一 Prompt 模板

所有 scorer 共用一份五段式模板，通过 5 个占位符注入差异化内容：

```
# 目标
{goal}
# 评分标准
{stand}
# 标签列表
{tags}
# 输入数据
{input}
# 输出要求
{format}
```

### 3.1 goal 文案（6 种）

相关性评分：
- 内容级：判断以下标签是否适用于该影视内容。这些标签用于描述整部作品的特征，请从全片视角评估标签与内容的相关程度。
- 场景级：判断以下标签是否适用于当前场景。这些标签用于描述特定场景中发生的特征，请基于当前场景的内容评估标签与该场景的相关程度。
- 角色级：判断以下标签是否适用于当前角色。这些标签用于描述特定角色的人设或性格特征，请基于当前角色的出场和表现评估标签与该角色的相关程度。

证据充分性评分：
- 内容级：从全部场景的{modality_name}中检索支持或反驳该标签的证据，评估证据的充分程度。
- 场景级：从当前场景的{modality_name}中检索支持或反驳该标签的证据，评估证据的充分程度。
- 角色级：从该角色出场场景的{modality_name}中检索支持或反驳该标签的证据，评估证据的充分程度。

### 3.2 stand 文案（2 种）

内容相关性评分标准（1-5）：
- 1 = 标签与内容完全不相关：标签描述的特征在内容中不存在
- 2 = 存在弱关联：内容中有与标签相关的对象或话题，但核心特征缺乏明确依据
- 3 = 部分符合：标签的核心概念有明确依据，但非内容的主要特征
- 4 = 高度符合：标签是内容的主要特征，具有明显的内容支撑
- 5 = 完全符合：标签是内容的核心特征，贯穿全片或构成作品核心

证据充分性评分标准（1-5）：
- 1 = 该模态无支持或反驳该标签的证据
- 2 = 仅有间接或模糊关联，证据不足以支撑判定
- 3 = 有明确证据，但非该模态的主要发现，证据较为局部
- 4 = 该模态有直接且明显的支持证据，能有效支撑标签判定
- 5 = 该模态证据充分且具有区分度，是判定该标签的核心依据

### 3.3 tags 文案

复用当前 tag_block.py 的 render_candidate_block 格式：目录头（名称+描述）+ 逐标签行（tag_id/名称/描述/别名）。按 scope 分组，每次调用只传当前 scope 的候选标签。

### 3.4 input 渲染（按 scope x 评分类型 x 模态裁剪）

相关性评分：
- 内容级：标题 + 剧情描述 + 角色表 + 场景列表（描述 + 明细行；台词随 input_modalities 档位——plot 滤除、plot_dialogue 保留，与 assemble.py 消融档位同轨）
- 场景级：标题 + 剧情描述 + 角色表 + 当前场景数据（描述+氛围+明细行，台词同档位裁剪）
- 角色级：标题 + 剧情描述 + 当前角色描述 + 该角色出场场景列表（scene_id + 描述 + 氛围 + 人物情绪）

证据充分性 - 场景描述模态：
- 内容级：内容名称 + 剧情描述 + 角色描述 + 分场景描述 + 分场景氛围
- 场景级：内容名称 + 剧情描述 + 角色描述 + 当前场景描述 + 当前场景氛围
- 角色级：内容名称 + 剧情描述 + 单角色描述 + 单角色出场场景的描述 + 氛围

证据充分性 - 场景台词模态：
- 内容级：内容名称 + 剧情描述 + 角色描述 + 分场景台词
- 场景级：内容名称 + 剧情描述 + 角色描述 + 当前场景台词
- 角色级：内容名称 + 剧情描述 + 单角色描述 + 单角色出场场景中该角色的台词

证据充分性 - 场景视觉模态：
- 内容级：内容名称 + 剧情描述 + 角色描述 + 分场景关键帧（frame_budget 选取，多模态 image_url parts）
- 场景级：内容名称 + 剧情描述 + 角色描述 + 当前场景关键帧

### 3.5 format 文案（2 种，均含全量打分约束）

内容级 + 角色级（要求引用 scene_id）：
只输出 JSON 对象，例如 {"tags": [{"tag_id": "529", "score": 4, "reason": "scene_003中角色A与B的争执直接展现冲突特征"}]}。tags 必须覆盖候选清单中的每一个标签：对每个 tag_id 都给出评分，不适用给低分，不得跳过；候选清单为空时才输出 {"tags": []}。score 为 1-5 整数。reason 非空，score>=3 时必须引用正文中已有的 scene_id。只输出 JSON。

场景级（不要求引用 scene_id）：
只输出 JSON 对象，例如 {"tags": [{"tag_id": "529", "score": 4, "reason": "场景中角色A与B的争执直接展现冲突特征"}]}。tags 必须覆盖候选清单中的每一个标签：对每个 tag_id 都给出评分，不适用给低分，不得跳过；候选清单为空时才输出 {"tags": []}。score 为 1-5 整数。reason 非空。只输出 JSON。

## 4. 输出契约

所有 scorer 输出完全同构：{"tags": [{"tag_id": "529", "score": 4, "reason": "..."}]}

### 4.1 字段约束

| 字段 | 类型 | 约束 |
|------|------|------|
| tags | array | 顶层唯一键；必须覆盖输入候选清单全部 tag_id（空数组合法当且仅当候选为空） |
| tag_id | string | 与候选清单一致；int 自动转 str |
| score | int 1-5 | bool 排除 |
| reason | string | 非空；内容级/角色级 score>=3 时须含 scene_id |

### 4.2 解析校验链（parse_unified_output）

1. 剥 markdown 围栏
2. json.loads + object_pairs_hook 拒绝重复键
3. 顶层必须恰含 tags 键
4. 逐元素：tag_id 非空 + score 钳 1-5 + reason 非空
5. 内容级/角色级：score >= 3 时 reason 须匹配 scene_id 正则，否则走重试
6. 完整性校验：输入候选清单的每个 tag_id 必须出现在 tags 中，缺失 → LLMParseError → 追加重试提示重调本批一次（v7 语义），仍失败响亮报错

### 4.3 重试提示（统一一份）

上一次输出不符合契约：顶层必须输出恰含 tags 键的 JSON 对象 {"tags": [...]}；每个元素含 tag_id（字符串）、score（1-5 整数）、reason（非空一句话理由）。tags 必须覆盖候选清单中的全部标签——对每个 tag_id 都给出评分，不适用给低分，不得跳过。不要裸数组、解释文字或 Markdown 代码块。

## 5. 评分融合

### 5.1 公式

Sf = G * (a*Semb + b*Srel + c*Sevi)

场景级/角色级标签按 tag x unit 对独立计算 Sf：每个过门单元产出一个 Sf，对应一个独立标签实例。

| 分量 | 来源 | 映射 | 默认权重 |
|------|------|------|---------|
| Semb | 向量召回余弦 | 候选自带，0-1 | a=0.2 |
| Srel | 相关性 score | (score-1)/4，0-1 | b=0.5 |
| Sevi | 证据充分性加权融合 | 见下 | c=0.3 |
| G | 门控因子 | Srel < gate_threshold（默认 0.75，score≥4）则 G=0 丢弃 | - |

门控阈值默认 0.75（score >= 4，与现状 A≥4 一致）。理由：2026-12-13 阈值扫描实证表明软化门控不兑分——A≥3 放行后 sf 的 0.5·Srel 继续把 score=3 压在池底（三指标 +0.003 量级），且降低阈值会放大证据腿调用量（更多单元过门要评）。0.5 档（score>=3，"相关性是概念判断、证据充分性才是决定性判据"的语义）保留为 per-run 配置臂（gate_threshold 可配，v12 通道已有），待新架构消融后再调整默认。

### 5.2 Srel 按 scope 计算

内容级（全局门控）：Srel = (relevance_score - 1) / 4

场景级（逐场景门控）：
Srel_scene_i = (relevance_score_i - 1) / 4
过门场景 = relevance_score >= 3 的场景，每个场景独立保留 Srel

角色级（逐角色门控）：
Srel_char_j = (relevance_score_j - 1) / 4
过门角色 = relevance_score >= 3 的角色，每个角色独立保留 Srel

### 5.3 Sevi 按 scope 计算

内容级（3 模态，权重 w_desc/w_dialogue/w_visual，默认 0.5/0.5/0.0——视觉腿默认关：**w_visual=0 时该模态不调用模型评分**，帧不编码、腿整体跳过；开启条件 = w_visual>0 且 input_modalities 含 frame 且资产有帧，权重按实际启用模态归一）：
Sevi = w_desc*(score_desc-1)/4 + w_dialogue*(score_dialogue-1)/4 + w_visual*(score_visual-1)/4

默认 0.5/0.5/0.0 的依据：去帧消融（5047 vs 基线，NDCG +2.4*，干净单变量）显示帧模态净贡献为负——视觉腿保留实现与配置位（一行开关），不默认启用。

场景级（逐过门场景独立计算，每个场景一个 Sevi）：
Sevi_scene_i = w_desc*(score_desc_i-1)/4 + w_dialogue*(score_dialogue_i-1)/4 + w_visual*(score_visual_i-1)/4
无台词场景跳过台词模态，权重按剩余模态归一。无帧场景跳过视觉模态。
每个过门场景的 Sevi 独立保留——每个场景产出一个独立的标签实例。

角色级（逐过门角色独立计算，每个角色一个 Sevi，2 模态权重归一 0.5/0.5）：
Sevi_char_j = 0.5*(score_desc_j-1)/4 + 0.5*(score_dialogue_j-1)/4
每个过门角色的 Sevi 独立保留——每个角色产出一个独立的标签实例。

### 5.4 挂载点确定

场景级和角色级标签是多挂载的：同一标签可以挂载在多个场景/角色上，每个挂载点是一个独立的标签实例。这与内容级标签（单挂载）不同。

| scope | 挂载方式 | 实例数 | 替代 |
|-------|---------|--------|------|
| content | target=asset_id | 1（单挂载） | resolve_mount（不变） |
| scene | 每个过门场景 = 一个独立标签实例的挂载点 | N_passing（多挂载） | resolve_mount（消除） |
| character | 每个过门角色 = 一个独立标签实例的挂载点 | N_passing（多挂载） | resolve_mount（消除） |

不再有 argmax 选唯一挂载点——每个过门单元都是合法的独立挂载点。resolve_mount 的后置挂载逻辑被结构化遍历取代。dropped_unmountable 从结构上消失。

### 5.5 门控与多挂载实例

逐单元门控 + 多挂载实例：

1. 逐场景/逐角色相关性评分 → 每个单元独立 score
2. 过门单元集合（relevance >= 3）进入证据充分性评估
3. 证据充分性只评过门单元（不是所有单元，也不只是最佳相关性单元）
4. 每个过门单元独立产出一个标签实例：Sf_unit = G * (a*Semb + b*Srel_unit + c*Sevi_unit)，挂载点 = 该单元

同一标签在多个过门单元上产出多个实例，每个实例有独立的 Sf 和挂载点。全局选择在所有实例上按 Sf 降序截断。

阈值 3（而非 4）的论证保留为配置臂场景：「相关性稍低但证据更强」的单元不被 miss——例：scene_003 rel=4 但证据弱，scene_007 rel=3 但证据强；阈值=3 时两者都过门，各自产出独立实例，Sf 各自计算。默认仍 4（拍板 2），多挂载档位的实际默认待 Phase 3 消融数据再拍。

### 5.6 Evidence 提取（ProducedTag.evidence 映射）

Evidence 从 reason 正则提取（拍板 7）：reason 中匹配 scene_id 模式的全部引用（与 §4.2 第 5 步同一正则），每个 scene_id 生成一条 Evidence（scene_id / start_ms / end_ms 取该场景 time_range，description = reason 原文），重复 scene_id 去重保留首个；未知 scene_id（不在正文场景表）warning + 跳过（沿用 v4 语义）。Cver 核验材料与 audit 报告直接消费该 Evidence 列表。score<3 的 reason 不强制含 scene_id（契约如此），提取可为空——空 evidence 不再影响挂载（挂载由遍历结构确定）。

## 6. 调用结构

### 6.1 完整调用序列（以 10 候选/scope, N_scenes=20, N_chars=6 为例）

1. 相关性评分
   - 内容级：1 次（完整数据，全局门控）
   - 场景级：20 次（逐场景，单场景数据，可并行）
   - 角色级：6 次（逐角色，该角色出场场景数据，可并行）
   → 输出：每个标签在每个场景/角色的相关性 score

2. 逐单元门控过滤
   - 内容级：relevance < 3 的标签丢弃
   - 场景级：relevance < 3 的标签 x 场景对丢弃
   - 角色级：relevance < 3 的标签 x 角色对丢弃
   → 典型过门率：20-40%（大部分场景/角色对某标签不相关）

3. 证据充分性评分（仅过门单元）
   - 内容级：3 次（描述/台词/视觉，可并行）
   - 场景级：N_passing(约 5-8) x 3 模态 = 15-24 次
   - 角色级：N_passing(约 2-4) x 2 模态 = 4-8 次

4. Sevi 融合 + Sf 计算（每个过门单元独立产出一个标签实例）
5. 全局选择（沿用现状语义：per-dir 保底——组内最高 Sf 严格 > selection_threshold(0.5) 的目录保底 1 条，保底间按 Sf 竞争截断，剩余判定按 Sf 降序补足 max_tags；输出整体 Sf 降序）

Phase 1+2（content 单挂载）选择语义与现状逐字节一致。多挂载实例口径（max_tags 限制实例总数、同一 tag_id 多实例各占名额、per-tag-cap 防止单标签垄断）延至 Phase 3 拍板（拍板 6）。

### 6.2 调用量对比（Phase 1+2，content-only 真实基线）

当前标签库 83 标签全部 content scope（per_dir 召回本身过滤 content 粒度目录），Phase 3 对现行评测指标零影响——场景/角色级调用结构见 §2.3，实施待消融后决定。

| 环节 | 现状（v4 单调用） | 新设计 Phase 1+2 |
|------|------------------|-----------------|
| 调用 | 10 次/片（50 候选批 5，每批全量重发 ~27k 正文） | 3 次/片（1 relevance 全候选 + desc/dialogue 两条证据腿×过门集；视觉腿默认关） |
| 总 token | ~270k/片（正文 ×10 重发） | ~45-60k/片（relevance 全文一次 + 证据腿分段材料） |
| 带图请求 | 10 次/片 | 0（视觉腿关；开启时 1 次/片） |
| 131 片 run | 1310 次调用 | ~393 次调用 |

relevance 单调用 50 候选的输出 ~1300 token JSON——长输出退化（v3.1 重复键史）由平契约 + 完整性校验 + 重试兜底；候选批大小可配（closed_relevance_batch，起步 25-50）。

### 6.3 调用量优化

- 逐单元门控前置：相关性不过门的标签 x 单元对不进证据充分性
- 跳过空模态：场景无台词则跳过台词模态；场景无帧则跳过视觉模态
- 跳过空角色：不出现在任何场景的角色不遍历

### 6.4 并行策略

- 相关性 3 个 scope：并行
- 场景级相关性逐场景：同 scope 内可并行
- 角色级相关性逐角色：同 scope 内可并行
- 内容级证据 3 模态：并行
- 场景级/角色级证据：同模态内逐单元可并行
- text-only 调用并行度高，视觉模态因图片编码串行但可缓存

## 7. 置信度环节适配（Phase 4，延后）

confidence 评测默认关（run_config.confidence_enabled=False），Phase 1+2 期间三环节不动；Ccons 逐维度×2 的成本（content 标签 8 次/标签）在实施前重估。

### 7.1 Ccons（评分一致性）

当前：复用完整 prompt 重评 2 次，测 Sevi 融合分方差。
新方案：重评相关性 + 各证据模态各 2 次，测各维度独立方差。
Ccons = exp(-As / b)，As = weighted_variance(Srel_variance, Sevi_variance_per_modality)
收益：能诊断哪个维度不稳定，而非只看整体 Sevi 方差。

### 7.2 Cver（证据核验）

Cver 独立于生成 prompt 结构，核验对象改为各 scorer 的 reason。Cver prompt 的证据条目节展示各 scorer 的 reason（作为打分依据），LLM 核验 reason 中声称的证据是否与原始资产材料相符。Rn/T/V 判定逻辑不变。

### 7.3 Cmod（跨模态一致性）

按实际模态数算两两差：
- 内容级 3 模态：d12/d13/d23，Cs=1-(d12+d13+d23)/3，Cc=max(dij)
- 角色级 2 模态：d12，Cs=1-d12，Cc=d12
- 场景级取各场景实例对应的模态分数计算
Cmod = j*Cs + (1-j)*(1-Cc)

## 8. 上下文渲染器

新增 ContextRenderer 按 scope x 评分类型 x 模态裁剪内容数据：

相关性评分渲染：
- render_relevance(content, scope, unit=None)：按 scope 裁剪
  - scope=content: 标题+摘要+角色表+场景列表（仅描述）
  - scope=scene: 标题+摘要+角色表+当前场景数据（描述+氛围+明细行），unit=Scene
  - scope=character: 标题+摘要+当前角色描述+该角色出场场景列表，unit=Character

证据充分性渲染：
- render_evidence(content, scope, modality, unit=None)：按 scope x 模态裁剪
  - scope=content: 全场景数据
  - scope=scene: unit=Scene，单场景数据
  - scope=character: unit=Character，该角色出场场景数据

角色出场场景过滤：scene.character_ids 含该角色的 character_id。无 character_ids 的老数据从 character_emotions 或 dialogues.speaker 回推（复用 mounting.py._scene_ids 逻辑）。
角色台词过滤：scene.dialogues 的 speaker/speaker_name 匹配角色名。
帧选取复用 producer._resolve_frame_parts 的 frame_budget 逻辑。

## 9. 消除的旧机制

| 旧机制 | 消除原因 |
|--------|---------|
| CLOSED_TEMPLATE_TEXT / CLOSED_TEMPLATE_NO_FRAME_TEXT | 统一模板 + input 裁剪取代 |
| CLOSED_RETRY_HINT / CLOSED_RETRY_HINT_NO_FRAME | 统一重试提示取代 |
| _CLOSED_MODALITIES / _CLOSED_MODALITIES_NO_FRAME | 模态组合运行时决定 |
| parse_closed_output + modalities 参数 | parse_unified_output 取代 |
| resolve_mount | 结构化遍历确定挂载点 |
| producer 里 6 处 no_frame 条件分支 | 不需要条件分支 |
| assemble.py 的 no_frame/include_dialogue 条件 | ContextRenderer 按需渲染 |

## 10. 实施阶段（拍板 5：Phase 1+2 先行，消融后再定 3-5）

### Phase 1：scorer 骨架 + 相关性评分
- 新增 scorer 接口（ScoringOrchestrator + RelevanceScorer）
- 新增统一模板 + goal/stand 文案（format 含全量打分约束，拍板 1）
- 新增 parse_unified_output（含完整性校验第 6 步）
- 内容级相关性（全局门控，relevance 输入含台词按 input_modalities 裁剪，拍板 4）
- run_config 双臂开关（scorer legacy/v5，服务消融对照）
- 回归门：①完整性校验生效——mock 端 100% 候选覆盖（漏打必重试）；②内容级 relevance 分数与旧 applicability 口径对齐（同候选同分数 ±1 档，抽样对拍）；③既有套件全绿（legacy 臂零行为变化）

### Phase 2：证据充分性评分（内容级）
- 新增 EvidenceScorer（desc/dialogue 腿；visual 腿实现但默认 w_visual=0 不调用，拍板 3）
- 新增 ContextRenderer（按 scope×评分类型×模态裁剪；relevance 腿按 input_modalities 裁台词）
- Sevi 融合（权重按实际启用模态归一）+ Sf 计算 + Evidence 正则提取（§5.6，拍板 7）
- 回归门：①Sf 分量重算对拍（Srel/Sevi 与 llm_raw 旧值可对账）；②reason 含 scene_id 的契约校验与 Evidence 提取闭环；③131 片真实端点 v5 臂跑通（5123 对照口径，双臂并行）

### Phase 3：证据充分性评分（场景级 + 角色级）——待消融后决定
- 场景级逐过门场景遍历 + 多挂载实例产出；角色级同理
- 回归门：场景级/角色级标签实例数 >= 旧方案（消除 dropped_unmountable）

### Phase 4：置信度适配——延后（§7）

### Phase 5：清理旧代码——已执行（2026-12-16，分支 closed-scorer-phase5；ab15 131 片 v7 复跑验收无回退后合入）
- 实际删除面：producer legacy v4 打分臂（恒走 v5 多腿路径，prompt_version 升 7）、parse_closed_output 嵌套契约解析（closed/parse.py 改版）、CLOSED_TEMPLATE_TEXT/CLOSED_TEMPLATE_NO_FRAME_TEXT 双模板常量与双 retry hint（prompts closed mode 清空）、MockLLM closed 模式 A（v4 锚点退役）、run_config scorer 双臂配置字段（字段删除、评测请求撤 scorer 键、API 收敛）。
- 随行项：Ccons 重评切 v5 证据腿（Sevi 方差语义不变）；旧 run（meta scorer=legacy）行内重试显式拒绝；前端撤评分臂单选（v5 恒走，配置组余批大小与证据权重）；eval meta 恒留痕 v5。
- resolve_mount 按原方案「或保留作 fallback」分支保留未删（src 内已无调用方）。

### 10.1 工程面清单（Phase 1+2 必改；v4 经验：这是主要工程量）

- **trace schema**：TraceCandidate 增 per-leg 分数（rel_score/evi_desc/evi_dialogue/evi_visual）；unmentioned 结局随全量打分结构性消失（resolve 的该分支退役或恒空）
- **run_config**：evi_weights 语义换轨（desc/dialogue/visual 三元组，默认 0.5/0.5/0.0）；gate_threshold 沿用 0.75；新增 relevance 批大小（closed_relevance_batch）与 scorer 双臂开关（legacy/v5）
- **MockLLM**：_closed_output 锚点重做——按腿出平契约、全量打分、reason 含 scene_id（哈希采样键与新腿结构对齐）
- **prompt_version**："4"→"5"；eval meta prompt.version 同步；前端 ClosedEvalReport 如有版本镜像同步
- **eval meta**：config 节扩腿配置（scorer 版本、evi_weights 新语义、relevance_batch）
- **Cver/Ccons/Cmod 不动**（confidence 默认关，评测无感）
