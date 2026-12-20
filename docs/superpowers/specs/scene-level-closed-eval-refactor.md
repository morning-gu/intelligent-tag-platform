# 场景级闭环评测改造方案

> 拍板记录（2026-12-20 讨论定稿）：
> 1. 种子 GT 纳入本轮：5-10 部片小规模种子 GT 与评测机器一起做（§3.3）。
> 2. 第一期实现 `GenerationSpec.eval_scene_ids` 评测过滤（§4.1），`ignored_scene_instances` 随之退役。
> 3. 角色 GT 只标表序前 10（落在角色级 doc §3.1）。
> 4. scene 先行走完整四阶段，character 第二轮复用泛化。
> 5. 随机基线沿用解析式，不采样（§4.4）。
>
> 基线：当前闭环评测代码支持 `content / scene / character` 三种生成粒度；场景级生成已按“每场景 Top 2”执行。本文只讨论参与打标场景内的标签评测，不引入高光场景识别，也不评估“该场景是否应该打标”。

## 1. 目标与边界

### 目标

1. 支持场景级 GT 数据集：`movieId + sceneId + tagId + relevance`。
2. 场景级评测单元从“影片”下沉为“影片 × 场景”。
3. 保留每场景 Top 2 的产品口径，主指标为 `P@2 / R@2 / nDCG@2 / HitRate@2`。
4. 复用现有闭环生成链路、LLM 调用、trace、raw_results 和报告落盘机制。
5. 前端在同一闭环评测页中按 run 的 `evaluation_scope` 展示内容级或场景级报告。

### 非目标

1. 不判断场景是否为高光场景。
2. 不评估场景选择质量，即不计算“应该打标的场景有多少被选中”。
3. 不把场景标签聚合回影片级后再评测；这会丢失位置信息。
4. 第一阶段不改动场景级 Top 2 选择算法。

## 2. 当前代码基线

| 能力 | 当前实现 | 对场景级评测的影响 |
|---|---|---|
| GT 读取 | `dataset.py` 只识别 `movieId,tagId,relevance` | 需要新增四列场景 GT 读取 |
| 报告样本 | `ClosedSample` 以影片为单位 | 需要按 `(movieId, sceneId)` 构造样本 |
| 生成粒度 | `ProducedTag.target_type/target_id` 已支持场景实例 | 可直接复用产出结构 |
| 场景选择 | `anchor_top_select` 每场景 Top 2 | 指标 K 应固定为 2 |
| 单片明细 | `movie_breakdown` 对同标签多实例做代表制 | 场景级不能使用代表制，需按场景实例保留 |
| 前端 | 闭环页已有 `target_scopes` 多选和报告/明细组件 | 可扩展为场景报告视图 |

需要注意的现状风险：当前 `report.assemble_report` 构造内容级样本时未过滤 `target_type == "content"`。如果一次 run 同时勾选 content 和 scene，场景实例可能混入内容级 `ranked`。改造时必须先修正内容级报告的过滤边界。

## 3. 数据契约

### 3.1 场景级 GT 文件

新增场景级 GT CSV，建议放在现有数据集根的 `gt/` 目录：

```text
movieId,sceneId,tagId,relevance
tt0000001,scene_001,t1,1.0
tt0000001,scene_001,t2,0.8
tt0000001,scene_004,t1,0.9
tt0000002,scene_002,t3,1.0
```

读取结果：

```python
{
    "tt0000001": {
        "scene_001": {"t1": 1.0, "t2": 0.8},
        "scene_004": {"t1": 0.9},
    },
    "tt0000002": {
        "scene_002": {"t3": 1.0},
    },
}
```

规则：

1. `sceneId` 必须能在对应影片的 `content.content.scenes[].scene_id` 中找到（注意嵌套层级：顶层是 `content` 键）。
2. 同一 `(movieId, sceneId, tagId)` 重复时，后写覆盖前写，并在读取报告中计数。
3. `relevance` 仍使用 0-1 分数；若是人工 0/1 标注，相关门槛取 1。
4. GT 中出现的 `(movieId, sceneId)` 就是参与评测的场景集合，非 GT 场景不参与指标。
5. `tagId` 与场景级标签库（`docs/tags/movietags-gyt360-scene.xlsx`，53 个稳定唯一 tag_id，2026-12-20 跨加载核验）绑定——GT 的 tag 命名空间就是该库的 tag_id，换库即换 GT。

### 3.2 数据集扫描

新增 `scan_scene_datasets(root)`，与现有 `scan_datasets` 并列：

| 字段 | content 数据集 | scene 数据集 |
|---|---|---|
| `id` | 文件名去 `.csv` | 文件名去 `.csv` |
| `scope` | `content` | `scene` |
| `n_movies` | GT 影片数 | GT 影片数 |
| `n_scenes` | `null` | GT 场景数 |
| `n_tags` | GT 标签数 | GT 标签数 |
| `usable_movies` | 有 content.json 的影片数 | 有 content.json 的影片数 |

前端数据集列表增加 `scope` 与 `n_scenes`。选择 scene 数据集时自动把打标粒度设为 `["scene"]`。

### 3.3 种子 GT 制作（拍板 1：本轮一起做）

评测机器做完没有 GT 就是空转，本轮附带一份小规模种子 GT 验证全链路。

范围与形态：

1. 5-10 部片，从 preset30 的 usable 片中选（与既有闭环评测同源，便于后续对照扩量）。
2. 产出 `gt/scene-seed.csv`，四列 `movieId,sceneId,tagId,relevance`（§3.1 同款契约）。
3. relevance 用人工 0/1（相关 = 1，不相关不写行）；主门槛 θ=1（§4.4 的 0/1 档）。

标注规范：

1. 只标高光场景：叙事变化、观众情绪回报、表现记忆点三类至少占其一；平场不标。
2. `tagId` 取 `docs/tags/movietags-gyt360-scene.xlsx` 的稳定 tag_id。
3. `sceneId` 必须在该片 `content.content.scenes[]` 中存在。
4. 每场景标签数宁缺毋滥；预期每片 2-5 个参与场景。

流程（默认决定，可改）：

1. LLM 预标：基于 content.json 的场景描述 + 台词，按场景逐个提名候选标签。不跑系统打标链路——GT 与系统产出同源会使指标失真。
2. 人工逐行复核：对照场景描述/台词（必要时看片段）确认或剔除，定稿 relevance。
3. 复核后 CSV 落 `data/MovieTags/gt/scene-seed.csv`（GT 不入 git，与联网 GT 口径一致）。
4. 预标脚本按可复用维护脚本口径放 `scripts/`（扩量时复用），不配 pytest 用例。

## 4. 后端评测逻辑

### 4.1 总体流程

场景级 run 保持现有 `ClosedEvalService` 生命周期：

```text
读取 scene GT
→ 选片
→ 加载标签库并校验 scene 标签交集
→ build_spec(target_scopes=["scene"], eval_scene_ids=GT 场景)
→ producer 只对 GT 场景打标
→ raw_results 写盘
→ assemble_scene_report
→ report.json / report.md / metrics.csv
```

拍板 2：本期实现 `GenerationSpec.eval_scene_ids` 评测过滤（frozenset，None = 不过滤，生产链零变化）。依据是场景打分的独立性：场景池逐场景独立打分、`select_mount_rows` 按挂载点分组独立截断，过滤 GT 外场景不改变 GT 场景的任何产出，指标无偏、纯省成本（场景中位 10 个/片、最大 58，而 GT 每片通常只覆盖 2-5 个场景）。实现要点：

1. producer 的场景池遍历只走 `eval_scene_ids` 内的场景；`_scene_ids(content)` 的挂载解析映射保持全量（只过滤打分池，不过滤证据映射）。
2. 过滤后非 GT 场景零产出，`ignored_scene_instances` 恒 0，字段从报告结构中删除（§4.6）。
3. 本轮 scene-only：库只含 scene scope 目录，角色池天然为空，过滤不涉及角色池；character 轮若加 `eval_character_ids` 同款处理。

### 4.2 起跑校验

新增校验：

1. scene GT 必须与 `target_scopes=["scene"]` 搭配。
2. 标签库必须包含 scene scope 目录，且 `GT 标签 ∩ 库内 scene 标签` 非空。
3. 每部选中影片至少有一个 GT 场景能匹配 content.json 中的 `scene_id`。
4. `preset30 / all / custom` 仍按影片选择；场景不单独选片。

meta 新增留痕：

```json
{
  "evaluation_scope": "scene",
  "dataset": {
    "n_rows": 120,
    "n_movies": 30,
    "n_scenes": 86,
    "gt_sha8": "xxxxxxxx"
  },
  "target_scopes": ["scene"]
}
```

### 4.3 场景样本构造

对每个参与场景 `s = (tt, scene_id)`：

```text
ranked_s =
    produced 中 target_type == "scene"
    and target_id == scene_id
    and tag_id in scene_tag_universe
    的行，按 sf 降序，取前 2

relevance_s =
    scene_gt[tt][scene_id] ∩ scene_tag_universe

system_scores_s =
    {tag_id: sf}
```

约束：

1. 不做跨场景去重；同一标签出现在多个场景是合法多实例。
2. 不做同标签代表制；每个场景独立计分。
3. 产出不足 2 条时仍按固定分母 2 计算 `P@2`。
4. GT 非空但系统无产出时，该场景 `P@2 / R@2 / nDCG@2 / HitRate@2` 记 0。
5. GT 与标签库零交集的场景为无效场景，不进平均，只计入 `invalid_scenes`。

### 4.4 指标口径

主 K 为 2，诊断 K 可加 1：

| 指标 | 公式 | 说明 |
|---|---|---|
| `P@2` | `hits / 2` | 固定分母，短产出罚分 |
| `R@2` | `hits / |rel_s|` | 该场景 GT 被覆盖比例 |
| `nDCG@2` | 现有 `ndcg_at_k` 原语 | 区分 Top 1 与 Top 2 排序 |
| `HitRate@2` | Top 2 至少命中一个相关标签则 1，否则 0 | 适合稀疏 GT |

相关门槛建议：

1. 分级 GT：主看 `θ=0.8`，辅助看 `θ=0.5`。
2. 0/1 GT：`θ=1`。

聚合口径：

1. 主口径：场景宏平均，每个参与场景权重相同。
2. 辅助口径：先按影片求场景均值，再跨影片宏平均，用于观察单片场景数是否主导结果。
3. 失败影片的场景不进入平均，计入 `failed_scenes`。

基线（拍板 5：随机基线沿用解析式，与内容级同款、免采样可复现）：

1. 随机基线：复用 `random_precision_recall` 解析期望（E[P]=r/n、E[R]=min(k,n)/n），逐场景算好宏平均，不采样。**n = 随机抽样池 = 库场景标签全集**（拍板 2026-12-21：示例 run 实测 0/1「只写相关行」GT 下逐场景 n=|relevance|=r 使 E[P] 恒 1.0 退化，分母改抽样池后恢复信息量；服务侧传库 scene 粒度标签数，直调缺省回落 |tag_universe|）。
2. 先验基线：按全数据集场景 GT 标签均值或频率排序，每个场景取全局 Top 2，用于检验模型是否具备场景定位能力；只作报告参照行（禁先验纪律：数据集统计量不入系统侧）。

### 4.5 场景漏斗与归因

现有 trace 候选行已带：

```text
tag_id, target_type, target_id, outcome, applicability, sf
```

场景级漏斗按 `(target_type="scene", target_id=scene_id)` 过滤：

| 漏斗项 | 含义 |
|---|---|
| `n_recall` | 该场景召回候选数 |
| `n_mentioned` | 模型给过适用度的候选数 |
| `n_kept` | 最终保留数 |
| `n_gate` | 门控丢弃数 |
| `n_m_cap` | 场景 Top 2 截断数 |
| `kept_below_k` | 产出过但不在 Top 2 |

注意：现有 `_outcome_by_tag` 按 `tag_id` 聚合，场景级必须改为按 `(tag_id, target_type, target_id)` 聚合，否则同一标签在不同场景的结局会互相覆盖。

### 4.6 报告结构

`report.json` 使用独立 schema，不与内容级 schema 混排：

```json
{
  "schema": 3,
  "evaluation_scope": "scene",
  "banner": null,
  "warning": null,
  "sample_accounting": {
    "movies": {"total": 30, "ok": 29, "failed": 1},
    "scenes": {
      "total": 86,
      "valid": 82,
      "invalid": 4,
      "no_output": 9,
      "failed_scenes": 3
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
scene,0.8,2,precision,0.71,...
scene,0.8,2,recall,0.64,...
scene,0.8,2,ndcg,0.68,...
scene,0.8,2,hit_rate,0.82,...
```

### 4.7 raw_results 结构

场景级 `raw_results.json` 仍按影片一行，但 `gt` 改为嵌套结构：

```json
{
  "tt": "tt0000001",
  "title": "A Movie",
  "ok": true,
  "produced": [
    {
      "tag_id": "t1",
      "tag_name": "告白时刻",
      "sf": 0.91,
      "target_type": "scene",
      "target_id": "scene_001",
      "evidence": []
    }
  ],
  "gt": {
    "scene_001": {"t1": 1.0, "t2": 0.8},
    "scene_004": {"t1": 0.9}
  },
  "trace": {}
}
```

## 5. API 设计

### 5.1 数据集列表

现有端点扩展返回：

```json
{
  "id": "scene-silver",
  "scope": "scene",
  "n_movies": 30,
  "n_scenes": 86,
  "n_tags": 52,
  "usable_movies": 30
}
```

### 5.2 场景摘要

新增：

```http
GET /api/v1/eval/closed/runs/{run_id}/scenes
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
      "scene_id": "scene_001",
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

### 5.3 场景明细

新增：

```http
GET /api/v1/eval/closed/runs/{run_id}/movies/{tt}/scenes/{scene_id}
```

响应包含：

1. 场景元信息：`scene_id`、时间区间、描述。
2. Top 2 产出：标签、`sf`、GT 分、命中、证据。
3. 漏检：相关但不在 Top 2 的标签。
4. 空间外：不在 scene GT 标签宇宙中的产出。
5. 场景 trace：按该场景过滤后的候选结局。

### 5.4 历史摘要

`RunSummaryOut` 增加可选场景指标：

```text
evaluation_scope
p2
r2
ndcg2
hit2
```

内容级 run 的这些字段为 `null`；场景级 run 的 `p10/r10/...` 为 `null`。

## 6. 前端展示设计

### 6.1 起跑表单

现有闭环评测页新增数据集 scope 联动：

1. 数据集 Select 的 option 显示 `内容级` / `场景级` 标签。
2. 选择场景级数据集后：
   - `targetScopes` 自动设为 `["scene"]`。
   - 粒度 Checkbox 禁用或只保留 `scene`。
   - 表单提示显示“该数据集包含 N 个参与评测场景”。
3. 选择内容级数据集后保持现有行为，默认 `["content"]`。

### 6.2 历史列表

历史 run 表新增“评测粒度”列：

| 评测粒度 | 展示指标 |
|---|---|
| 内容级 | 现有 `P@10 / R@10 / nDCG@10` |
| 场景级 | `P@2 / R@2 / nDCG@2 / HitRate@2` |

### 6.3 场景报告页

`ClosedEvalReport` 根据 `report.evaluation_scope` 分发：

1. `content`：继续渲染现有 `ClosedEvalReport`。
2. `scene`：渲染新增 `ClosedEvalSceneReport`。

`ClosedEvalSceneReport` 结构：

1. 顶部口径条：
   - K 固定为 2，可切换诊断 K=1。
   - θ 只保留场景档位。
2. 四个 KPI 卡：
   - `P@2`
   - `R@2`
   - `nDCG@2`
   - `HitRate@2`
3. 样本核算：
   - 影片数、参与场景数、有效场景数、无产出场景数、无效场景数。
4. 基线对照：
   - 系统、随机、先验。
5. 场景宏平均与影片宏平均对照。
6. 场景诊断表：
   - 影片、场景 ID、相关标签数、产出数、P/R/nDCG/HitRate。
   - 支持按影片、场景 ID、指标排序和筛选。
7. 场景详情抽屉：
   - 场景时间区间与描述。
   - Top 2 产出表。
   - 漏检表。
   - 场景漏斗与候选踪迹。
   - LLM 原始输出下载。

### 6.4 场景诊断表列

| 列 | 说明 |
|---|---|
| 影片 | title + tt |
| 场景 | scene_id，可复制 |
| 相关标签 | `n_relevant` |
| 产出 | `n_produced` |
| P@2 | 主指标 |
| R@2 | 主指标 |
| nDCG@2 | 排序质量 |
| Hit@2 | 是否至少命中一个 |
| 状态 | 正常 / 无产出 / 无效 / 所属影片失败 |

### 6.5 场景详情抽屉

Top 2 产出表：

| 列 | 说明 |
|---|---|
| 排名 | 1 / 2 |
| 标签 | tag_name，缺省 tag_id |
| Sf | 系统分数 |
| GT 分 | 场景级 GT 原分 |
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

即使本次不做场景级，也建议先修复：

```text
assemble_report 只把 target_type == "content" 的 produced 行
放入内容级 ClosedSample
```

如果允许多粒度 run，同标签多实例不能直接进入内容级 `ranked`。内容级计分应沿用现有“代表制”：同 `tag_id` 取最高 `sf` 的 content 实例。

### 7.2 老数据兼容

1. 老 content run 无 `evaluation_scope`，读侧默认 `content`。
2. 老 report schema 仍按现有逻辑渲染。
3. scene 端点对 content run 返回 400，提示“该 run 不是场景级评测”。
4. 场景级 run 的 `/movies` 端点可以保留为影片级汇总，但前端场景诊断优先使用 `/scenes`。

## 8. 实施拆解

### Phase 1：评测口径修正

1. `report.assemble_report` 过滤 `target_type == "content"`。
2. 为多粒度产出补内容级去重测试。
3. 确认现有 content 指标不变。

### Phase 2：场景数据集、评测过滤与报告

1. 新增 scene GT 读取与扫描（四列表头互斥判别，与 content/websearch 同款手法）。
2. `GenerationSpec.eval_scene_ids` 字段 + producer 场景池过滤（§4.1）。
3. 新增 scene report 纯函数（schema 3 独立结构；`HitRate@2` 新原语进 closed_ranking）。
4. `ClosedEvalService.start` 支持 scene GT（scope 校验、交集校验、每片 GT 场景匹配校验）。
5. `raw_results.json` 写入嵌套 scene GT。
6. 落盘 `report.json / report.md / metrics.csv`。
7. 种子 GT 制作（§3.3）：预标脚本 + 人工复核，产出 `gt/scene-seed.csv`。

### Phase 3：场景读侧 API

1. 新增 `/scenes` 摘要端点。
2. 新增场景明细端点。
3. 历史摘要增加场景指标。
4. 更新 API 测试。

### Phase 4：前端

1. 扩展 `DatasetInfo` 与起跑表单联动。
2. 新增场景报告类型和 API 函数。
3. 新增 `ClosedEvalSceneReport`。
4. 新增 `ClosedEvalSceneTable` 与详情抽屉。
5. 历史列表增加评测粒度和场景指标。

## 9. 测试清单

### 后端

1. scene GT 解析：
   - 四列合法。
   - 缺列、非法分数、未知 scene_id 拒绝或计无效。
2. scene dataset 扫描：
   - content 与 scene 数据集并列展示。
   - 畸形文件跳过。
3. scene report：
   - Top 2 固定截断。
   - 无产出场景记 0。
   - GT 零交集场景不入平均。
   - 同标签跨场景不去重。
   - 场景宏平均与影片宏平均正确。
4. eval_scene_ids 过滤（拍板 2）：
   - 非 GT 场景不进入场景池（零候选、零打分）。
   - GT 场景的产出与全量打标时一致（过滤独立性）。
   - None = 不过滤，生产链行为不变。
5. trace：
   - 按 `(tag_id, target_type, target_id)` 聚合。
   - `m_cap` 与 `kept_below_k` 区分正确。
6. service：
   - scene GT + `target_scopes=["scene"]` 起跑成功。
   - scope 不匹配报 400。
   - 库与 GT 零交集报 400。
7. API：
   - `/scenes` 摘要。
   - 场景明细。
   - content run 访问 scene 端点返回 400。

### 前端

1. 数据集选择后自动锁定场景粒度。
2. 历史列表按 scope 展示不同指标。
3. 场景报告四个 KPI 与后端 report 对齐。
4. 场景诊断表排序与筛选。
5. 场景详情抽屉展示 Top 2、漏检和 trace。
6. 老 content run 不出现场景报告入口。

## 10. 推荐验收标准

1. 内容级既有 run 的报告指标与改造前一致。
2. 场景级 run 的每个计分样本都能追溯到 `(movieId, sceneId)`。
3. 每场景最多参与指标计算的产出数为 2。
4. 同一标签出现在多个场景时不被去重。
5. 非 GT 场景无打标产出（eval_scene_ids 过滤生效）。
6. 种子 GT（`gt/scene-seed.csv`）起跑全链路成功并产出报告。
7. 前端能从 run 摘要进入场景报告，并下钻到单个场景的 Top 2、漏检和 trace。
