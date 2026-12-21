# 角色级闭环评测改造方案

> 拍板记录（2026-12-20）：场景级先行（分歧点 4），本 doc 为第二轮复用泛化时的蓝本；已定口径提前落文——角色 GT 只标表序前 10（§3.1）、随机基线解析式（§4.4）、稳定 tag_id 前置已解决（§2/§7.2）。角色级不加 `eval_character_ids` 过滤：GT 只标前 10 后，打标成本与 GT 天然对齐（producer 角色池恒为表序前 10）。角色级种子 GT 的范围与流程留到本轮启动时拍板。
>
> 基线：当前闭环评测代码支持 `content / scene / character` 三种生成粒度；角色级生成已按“每角色 Top 2”执行。本文只讨论参与打标角色内的标签评测，不引入角色选择、角色过滤或 TOP-10 评估。

## 1. 目标与边界

### 目标

1. 支持角色级 GT 数据集：`movieId + characterId + tagId + relevance`。
2. 角色级评测单元从“影片”下沉为“影片 × 角色”。
3. 保留每角色 Top 2 的产品口径，主指标为 `P@2 / R@2 / nDCG@2 / HitRate@2`。
4. 复用现有闭环生成链路、LLM 调用、trace、raw_results 和报告落盘机制。
5. 前端在同一闭环评测页中按 run 的 `evaluation_scope` 展示内容级或角色级报告。

### 非目标

1. 不判断角色是否应该进入打标范围。
2. 不评估 TOP-10 或角色选择质量，即不计算“应该打标的角色有多少被选中”。
3. 不把角色标签聚合回影片级后再评测；这会丢失角色实例信息。
4. 第一阶段不改动角色级 Top 2 选择算法。
5. 不新增角色名称、描述或出场次数的准入规则。

## 2. 当前代码基线

| 能力 | 当前实现 | 对角色级评测的影响 |
|---|---|---|
| GT 读取 | `dataset.py` 只识别 `movieId,tagId,relevance` | 需要新增四列角色 GT 读取 |
| 报告样本 | `ClosedSample` 以影片为单位 | 需要按 `(movieId, characterId)` 构造样本 |
| 生成粒度 | `ProducedTag.target_type/target_id` 已支持角色实例 | 可直接复用产出结构 |
| 角色选择 | `anchor_top_select` 每角色 Top 2 | 指标 K 应固定为 2 |
| 单片明细 | `movie_breakdown` 对同标签多实例做代表制 | 角色级不能使用代表制，需按角色实例保留 |
| 前端 | 闭环页已有 `target_scopes` 多选和报告/明细组件 | 可扩展为角色报告视图 |

需要注意的现状风险：

1. 当前 `report.assemble_report` 构造内容级样本时未过滤 `target_type == "content"`。如果一次 run 同时勾选 content 和 character，角色实例可能混入内容级 `ranked`。改造时必须先修正内容级报告的过滤边界。
2. ~~当前 `movietags-character.xlsx` 的 `tag_id` 为空，`library_from_xlsx` 会为缺失 ID 随机生成~~ **已解决（2026-12-20 核验）**：`docs/tags/movietags-gyt360-character.xlsx` 的 51 个 tag_id 唯一且跨加载稳定，无需补齐或改造。
3. `movie_breakdown._scoring` 的代表制会把同一标签在不同角色上的实例压缩成一条，不能用于角色级计分。

## 3. 数据契约

### 3.1 角色级 GT 文件

新增角色级 GT CSV，建议放在现有数据集根的 `gt/` 目录：

```text
movieId,characterId,tagId,relevance
tt0000001,char_001,t1,1.0
tt0000001,char_001,t2,0.8
tt0000001,char_002,t3,0.9
tt0000002,char_001,t4,1.0
```

读取结果：

```python
{
    "tt0000001": {
        "char_001": {"t1": 1.0, "t2": 0.8},
        "char_002": {"t3": 0.9},
    },
    "tt0000002": {
        "char_001": {"t4": 1.0},
    },
}
```

规则：

1. `characterId` 必须能在对应影片的 `content.content.characters[].character_id` 中找到（注意嵌套层级：顶层是 `content` 键）。
2. 同一 `(movieId, characterId, tagId)` 重复时，后写覆盖前写，并在读取报告中计数。
3. `relevance` 仍使用 0-1 分数；若是人工 0/1 标注，相关门槛取 1。
4. GT 中出现的 `(movieId, characterId)` 就是参与评测的角色集合，非 GT 角色不参与指标。
5. 可选增加 `characterName` 便于前端展示，但不参与指标计算。
6. **只标表序前 10（拍板 2026-12-20 分歧点 3）**：producer 角色锚点池 = `content.content.characters[]` 表序前 10（`_MAX_SCORING_CHARACTERS`），表序 10 之外的角色结构性无产出——标了会把打标质量测成角色选择质量（no_output 拉低指标）。GT 与该池保持一致。

### 3.2 数据集扫描

新增 `scan_character_datasets(root)`，与现有 `scan_datasets` 并列：

| 字段 | content 数据集 | character 数据集 |
|---|---|---|
| `id` | 文件名去 `.csv` | 文件名去 `.csv` |
| `scope` | `content` | `character` |
| `n_movies` | GT 影片数 | GT 影片数 |
| `n_characters` | `null` | GT 角色数 |
| `n_tags` | GT 标签数 | GT 标签数 |
| `usable_movies` | 有 content.json 的影片数 | 有 content.json 的影片数 |

前端数据集列表增加 `scope` 与 `n_characters`。选择 character 数据集时自动把打标粒度设为 `["character"]`。

## 4. 后端评测逻辑

### 4.1 总体流程

角色级 run 保持现有 `ClosedEvalService` 生命周期：

```text
读取 character GT
→ 选片
→ 加载标签库并校验 character 标签交集
→ build_spec(target_scopes=["character"])
→ producer 产出角色实例
→ raw_results 写盘
→ assemble_character_report
→ report.json / report.md / metrics.csv
```

第一期不改 producer：系统仍可对 content.json 中的角色执行打标；评测层只统计 GT 声明的参与角色。非 GT 角色上的产出不进指标，只进入 `ignored_character_instances` 计数。若后续需要降低评测成本，再为 `GenerationSpec` 增加 `eval_character_ids` 过滤。

### 4.2 起跑校验

新增校验：

1. character GT 必须与 `target_scopes=["character"]` 搭配。
2. 标签库必须包含 character scope 目录，且 `GT 标签 ∩ 库内 character 标签` 非空。
3. 每部选中影片至少有一个 GT 角色能匹配 content.json 中的 `character_id`。
4. `preset30 / all / custom` 仍按影片选择；角色不单独选片。

meta 新增留痕：

```json
{
  "evaluation_scope": "character",
  "dataset": {
    "n_rows": 120,
    "n_movies": 30,
    "n_characters": 86,
    "gt_sha8": "xxxxxxxx"
  },
  "target_scopes": ["character"]
}
```

### 4.3 角色样本构造

对每个参与角色 `c = (tt, character_id)`：

```text
ranked_c =
    produced 中 target_type == "character"
    and target_id == character_id
    and tag_id in character_tag_universe
    的行，按 sf 降序，取前 2

relevance_c =
    character_gt[tt][character_id] ∩ character_tag_universe

system_scores_c =
    {tag_id: sf}
```

约束：

1. 不做跨角色去重；同一标签出现在多个角色是合法多实例。
2. 不做同标签代表制；每个角色独立计分。
3. 产出不足 2 条时仍按固定分母 2 计算 `P@2`。
4. GT 非空但系统无产出时，该角色 `P@2 / R@2 / nDCG@2 / HitRate@2` 记 0。
5. GT 与标签库零交集的角色为无效角色，不进平均，只计入 `invalid_characters`。

### 4.4 指标口径

主 K 为 2，诊断 K 可加 1：

| 指标 | 公式 | 说明 |
|---|---|---|
| `P@2` | `hits / 2` | 固定分母，短产出罚分 |
| `R@2` | `hits / |rel_c|` | 该角色 GT 被覆盖比例 |
| `nDCG@2` | 现有 `ndcg_at_k` 原语 | 区分 Top 1 与 Top 2 排序 |
| `HitRate@2` | Top 2 至少命中一个相关标签则 1，否则 0 | 适合稀疏 GT |

相关门槛建议：

1. 分级 GT：主看 `θ=0.8`，辅助看 `θ=0.5`。
2. 0/1 GT：`θ=1`。

聚合口径：

1. 主口径：角色宏平均，每个参与角色权重相同。
2. 辅助口径：先按影片求角色均值，再跨影片宏平均，用于观察单片角色数是否主导结果。
3. 失败影片的角色不进入平均，计入 `failed_characters`。

基线（随机基线沿用解析式，与内容级同款、免采样可复现——拍板 2026-12-20 分歧点 5；**n = 随机抽样池 = 库角色标签全集**，拍板 2026-12-21 随场景级同步：0/1「只写相关行」GT 下 n=|relevance|=r 会使 E[P] 恒 1.0 退化，分母改抽样池；服务侧传库 character 粒度标签数）：

1. 随机基线：复用 `random_precision_recall` 解析期望（E[P]=r/n、E[R]=min(k,n)/n），逐角色算好宏平均，不采样。
2. 先验基线：按全数据集角色 GT 标签均值或频率排序，每个角色取全局 Top 2，用于检验模型是否具备角色定位能力；只作报告参照行（禁先验纪律：数据集统计量不入系统侧）。

### 4.5 角色漏斗与归因

现有 trace 候选行已带：

```text
tag_id, target_type, target_id, outcome, applicability, sf
```

角色级漏斗按 `(target_type="character", target_id=character_id)` 过滤：

| 漏斗项 | 含义 |
|---|---|
| `n_recall` | 该角色召回候选数 |
| `n_mentioned` | 模型给过适用度的候选数 |
| `n_kept` | 最终保留数 |
| `n_gate` | 门控丢弃数 |
| `n_m_cap` | 角色 Top 2 截断数 |
| `kept_below_k` | 产出过但不在 Top 2 |

注意：现有 `_outcome_by_tag` 按 `tag_id` 聚合，角色级必须改为按 `(tag_id, target_type, target_id)` 聚合，否则同一标签在不同角色的结局会互相覆盖。

### 4.6 报告结构

`report.json` 使用独立 schema，不与内容级 schema 混排：

```json
{
  "schema": 3,
  "evaluation_scope": "character",
  "banner": null,
  "warning": null,
  "sample_accounting": {
    "movies": {"total": 30, "ok": 29, "failed": 1},
    "characters": {
      "total": 86,
      "valid": 82,
      "invalid": 4,
      "no_output": 9,
      "failed_characters": 3,
      "ignored_character_instances": 12
    }
  },
  "grid": [
    {
      "theta": 0.8,
      "k": 2,
      "n_valid": 82,
      "precision": 0.71,
      "recall": 0.64,
      "ndcg": 0.68,
      "hit_rate": 0.82
    }
  ],
  "macro_movie": {
    "precision": 0.70,
    "recall": 0.62,
    "ndcg": 0.66,
    "hit_rate": 0.80
  },
  "baselines": {
    "random": {},
    "prior": {}
  },
  "failed_movies": []
}
```

`metrics.csv` 输出长表：

```text
section,theta,k,metric,macro,ci_low,ci_high,random_baseline
character,0.8,2,precision,0.71,...
character,0.8,2,recall,0.64,...
character,0.8,2,ndcg,0.68,...
character,0.8,2,hit_rate,0.82,...
```

### 4.7 raw_results 结构

角色级 `raw_results.json` 仍按影片一行，但 `gt` 改为嵌套结构：

```json
{
  "tt": "tt0000001",
  "title": "A Movie",
  "ok": true,
  "produced": [
    {
      "tag_id": "t1",
      "tag_name": "傲娇",
      "sf": 0.91,
      "target_type": "character",
      "target_id": "char_001",
      "evidence": []
    }
  ],
  "gt": {
    "char_001": {"t1": 1.0, "t2": 0.8},
    "char_002": {"t3": 0.9}
  },
  "trace": {}
}
```

如需前端展示角色名称，可在影片行中额外写入：

```json
"characters": {
  "char_001": {"name": "林晓", "description": "表面冷淡内心柔软"}
}
```

## 5. API 设计

### 5.1 数据集列表

现有端点扩展返回：

```json
{
  "id": "character-silver",
  "scope": "character",
  "n_movies": 30,
  "n_characters": 86,
  "n_tags": 51,
  "usable_movies": 30
}
```

### 5.2 角色摘要

新增：

```http
GET /api/v1/eval/closed/runs/{run_id}/characters
```

响应：

```json
{
  "theta": 0.8,
  "k": 2,
  "rows": [
    {
      "tt": "tt0000001",
      "title": "A Movie",
      "character_id": "char_001",
      "character_name": "林晓",
      "ok": true,
      "n_produced": 2,
      "n_relevant": 2,
      "p_at_k": 1.0,
      "r_at_k": 1.0,
      "ndcg_at_k": 1.0,
      "hit_at_k": true,
      "elapsed_ms": 1200
    }
  ]
}
```

### 5.3 角色明细

新增：

```http
GET /api/v1/eval/closed/runs/{run_id}/movies/{tt}/characters/{character_id}
```

响应包含：

1. 角色元信息：`character_id`、名称、描述。
2. Top 2 产出：标签、`sf`、GT 分、命中、证据。
3. 漏检：相关但不在 Top 2 的标签。
4. 空间外：不在 character GT 标签宇宙中的产出。
5. 角色 trace：按该角色过滤后的候选结局。

### 5.4 历史摘要

`RunSummaryOut` 增加可选角色指标：

```text
evaluation_scope
p2
r2
ndcg2
hit2
```

内容级 run 的这些字段为 `null`；角色级 run 的 `p10/r10/...` 为 `null`。

## 6. 前端展示设计

### 6.1 起跑表单

现有闭环评测页新增数据集 scope 联动：

1. 数据集 Select 的 option 显示 `内容级` / `角色级` 标签。
2. 选择角色级数据集后：
   - `targetScopes` 自动设为 `["character"]`。
   - 粒度 Checkbox 禁用或只保留 `character`。
   - 表单提示显示“该数据集包含 N 个参与评测角色”。
3. 选择内容级数据集后保持现有行为，默认 `["content"]`。

### 6.2 历史列表

历史 run 表新增“评测粒度”列：

| 评测粒度 | 展示指标 |
|---|---|
| 内容级 | 现有 `P@10 / R@10 / nDCG@10` |
| 角色级 | `P@2 / R@2 / nDCG@2 / HitRate@2` |

### 6.3 角色报告页

`ClosedEvalReport` 根据 `report.evaluation_scope` 分发：

1. `content`：继续渲染现有 `ClosedEvalReport`。
2. `character`：渲染新增 `ClosedEvalCharacterReport`。

`ClosedEvalCharacterReport` 结构：

1. 顶部口径条：
   - K 固定为 2，可切换诊断 K=1。
   - θ 只保留角色档位。
2. 四个 KPI 卡：
   - `P@2`
   - `R@2`
   - `nDCG@2`
   - `HitRate@2`
3. 样本核算：
   - 影片数、参与角色数、有效角色数、无产出角色数、无效角色数。
4. 基线对照：
   - 系统、随机、先验。
5. 角色宏平均与影片宏平均对照。
6. 角色诊断表：
   - 影片、角色、相关标签数、产出数、P/R/nDCG/HitRate。
   - 支持按影片、角色、指标排序和筛选。
7. 角色详情抽屉：
   - 角色名称与描述。
   - Top 2 产出表。
   - 漏检表。
   - 角色漏斗与候选踪迹。
   - LLM 原始输出下载。

### 6.4 角色诊断表列

| 列 | 说明 |
|---|---|
| 影片 | title + tt |
| 角色 | character_name，缺省 character_id |
| 相关标签 | `n_relevant` |
| 产出 | `n_produced` |
| P@2 | 主指标 |
| R@2 | 主指标 |
| nDCG@2 | 排序质量 |
| Hit@2 | 是否至少命中一个 |
| 状态 | 正常 / 无产出 / 无效 / 所属影片失败 |

### 6.5 角色详情抽屉

Top 2 产出表：

| 列 | 说明 |
|---|---|
| 排名 | 1 / 2 |
| 标签 | tag_name，缺省 tag_id |
| Sf | 系统分数 |
| GT 分 | 角色级 GT 原分 |
| 命中 | 是否达到 θ 门 |
| 证据 | scene_id 与时间区间 |

漏检表：

| 列 | 说明 |
|---|---|
| 标签 | 未进入 Top 2 的相关标签 |
| GT 分 | 原分 |
| 丢失环节 | gate / m_cap / kept_below_k / unrecalled |

## 7. 兼容与修复

### 7.1 内容级报告过滤

即使本次不做角色级，也建议先修复：

```text
assemble_report 只把 target_type == "content" 的 produced 行
放入内容级 ClosedSample
```

如果允许多粒度 run，同标签多实例不能直接进入内容级 `ranked`。内容级计分应沿用现有“代表制”：同 `tag_id` 取最高 `sf` 的 content 实例。

### 7.2 稳定 ID 前置条件（已解决）

角色级评测依赖两类稳定 ID：

1. `tag_id`：已解决——`docs/tags/movietags-gyt360-character.xlsx` 的 51 个 tag_id 唯一且跨加载稳定（2026-12-20 实测核验），`library_from_xlsx` 无需改造。
2. `character_id`：与 content.json 保持一致——producer 直接透传 `content.content.characters[].character_id`，天然一致。

两项均满足，不再阻塞角色级闭环评测。

### 7.3 老数据兼容

1. 老 content run 无 `evaluation_scope`，读侧默认 `content`。
2. 老 report schema 仍按现有逻辑渲染。
3. character 端点对 content run 返回 400，提示“该 run 不是角色级评测”。
4. 角色级 run 的 `/movies` 端点可以保留为影片级汇总，但前端角色诊断优先使用 `/characters`。

## 8. 实施拆解

### Phase 1：评测口径修正

1. `report.assemble_report` 过滤 `target_type == "content"`。
2. 为多粒度产出补内容级去重测试。
3. 确认现有 content 指标不变。

### Phase 2：角色数据集与报告

1. ~~补齐角色标签稳定 `tag_id`~~ 已解决（§7.2），无需改动。
2. 新增 character GT 读取与扫描。
3. 新增 character report 纯函数。
4. `ClosedEvalService.start` 支持 character GT。
5. `raw_results.json` 写入嵌套 character GT。
6. 落盘 `report.json / report.md / metrics.csv`。

### Phase 3：角色读侧 API

1. 新增 `/characters` 摘要端点。
2. 新增角色明细端点。
3. 历史摘要增加角色指标。
4. 更新 API 测试。

### Phase 4：前端

1. 扩展 `DatasetInfo` 与起跑表单联动。
2. 新增角色报告类型和 API 函数。
3. 新增 `ClosedEvalCharacterReport`。
4. 新增 `ClosedEvalCharacterTable` 与详情抽屉。
5. 历史列表增加评测粒度和角色指标。

## 9. 测试清单

### 后端

1. character GT 解析：
   - 四列合法。
   - 缺列、非法分数、未知 character_id 拒绝或计无效。
2. character dataset 扫描：
   - content 与 character 数据集并列展示。
   - 畸形文件跳过。
3. character report：
   - Top 2 固定截断。
   - 无产出角色记 0。
   - GT 零交集角色不入平均。
   - 同标签跨角色不去重。
   - 角色宏平均与影片宏平均正确。
4. trace：
   - 按 `(tag_id, target_type, target_id)` 聚合。
   - `m_cap` 与 `kept_below_k` 区分正确。
5. service：
   - character GT + `target_scopes=["character"]` 起跑成功。
   - scope 不匹配报 400。
   - 库与 GT 零交集报 400。
6. API：
   - `/characters` 摘要。
   - 角色明细。
   - content run 访问 character 端点返回 400。

### 前端

1. 数据集选择后自动锁定角色粒度。
2. 历史列表按 scope 展示不同指标。
3. 角色报告四个 KPI 与后端 report 对齐。
4. 角色诊断表排序与筛选。
5. 角色详情抽屉展示 Top 2、漏检和 trace。
6. 老 content run 不出现角色报告入口。

## 10. 推荐验收标准

1. 内容级既有 run 的报告指标与改造前一致。
2. 角色级 run 的每个计分样本都能追溯到 `(movieId, characterId)`。
3. 每角色最多参与指标计算的产出数为 2。
4. 同一标签出现在多个角色时不被去重。
5. 前端能从 run 摘要进入角色报告，并下钻到单个角色的 Top 2、漏检和 trace。
