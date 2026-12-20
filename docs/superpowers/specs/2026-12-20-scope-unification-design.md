# 打标任务与闭环评测「粒度体验统一」设计（2026-12-20）

## 意图与背景

用户提出的 7 项体验优化，核心动机：**内容级是主工作面**（GT 与审核主战场），把它做成默认与首要；场景级/角色级是增量能力。三组改动：创建打标任务（默认模式 + 表单统一）、内容打标任务列表（挂载层级选择框 + 证据展示口径）、闭环评测（表单粒度选择 + 诊断页空栏隐藏）。

## 拍板记录（分歧点 → 用户拍板 2026-12-20）

1. **开放 Top-N**：开放模式内容级整体输出 Top-N；每目录上限 = `ceil(Top-N / 参与目录数)`；前端只暴露整体 Top-N 一个输入。
2. **Top-N 只控内容级**：闭环 max_tags(K) 语义收窄为内容级上限；场景级/角色级按**每挂载点最多 2** 控制（常量，不给前端输入项）。
3. **开放默认只选内容级**：接受默认行为变更（场景/角色目录退出召回）。
4. **证据页生成原因栏保留**：闭环行补 generation_reason 让原因栏点亮；证据条目正文从判定理由换成场景描述。
5. **选择框恒显示**：闭环/开放任务详情恒显示挂载层级选择框，全三级带计数（含 0），默认选中内容级。

## 评审核查后追加拍板（2026-12-20 第二轮）

6. **闭环「粒度跟随目录」联动**：闭环限定单目录、目录自带适用粒度——选中单目录后，粒度自动勾上该目录的适用粒度并锁定只读（标注「跟随所选目录」）；未选目录（全库）时粒度自由勾选。防「默认 content-only × 场景目录 → 结构性零产出」。
7. **评测指标口径维持全 GT 空间**：粒度选择只控产出侧，不改计分链；粒度进 RunConfigSummary 留痕。结构性漏检（GT 标签仅经场景/角色目录可产出的非标准库）接受，A/B 对比同口径。
8. **开放 Top-N 只绑 content 级挂载**：`mount.py` 配额计数按 `(粒度, 挂载点)` 分键，Top-N 只替换 content 级全局上限；场景/角色挂载维持现状常量（每挂载点 10、每目录 2）——拍板 2 跨模式一致。
9. **开放评测字段对齐不加 UI**：`OpenRunPolicyRequest` 同步加 `max_tags`（与打标任务共用 mount 配额机制，API 对齐）；开放评测表单不加输入项。

## Goals / Non-goals / Anti-goals

- **Goals**：上表 5 项拍板 + 7 点原始诉求全量落地。
- **Non-goals**：审核中心 / 评测明细 EvidenceCard 的证据正文同口径替换（本期仅任务详情证据抽屉）；场景/角色每挂载点上限的前端输入项；websearch 模式改动；老 run 数据迁移。
- **Anti-goals**：不引入标签基率/热门度先验（既有约束）；不改变开放「候选生产」哲学（Top-N 是用户要求的显式整体上限，非隐性截断）。

## Non-goals 补充（拍板 7）

- 评测计分链不动：gt_space / 漏检 / P@K·R@K 资格空间维持全 GT 口径，粒度只控产出侧并经 RunConfigSummary 留痕。

## 约束与兼容

- `policy.target_scopes` / `closed_config.target_scopes` 未设置 → 全三级（老 run、老客户端行为不变）；前端新建表单恒显式发送（默认 `['content']`，意图进 policy_json 留痕）。
- 测试纪律沿 PR#98 后基线：xdist、内存库、终态竞态既有模式。
- 指标口径提醒：代表制下同标签场景实例可能以更高 sf 顶掉内容实例；内容级-only 后代表恒为内容实例——与历史 run 的 A/B 对比需同口径（已在拍板 3-2 默认值下自然规避）。

## 改动清单

### 后端

**B1 闭环 producer 粒度过滤 + Top-N 收窄 + 每挂载点上限**
位置 `src/tagplatform/services/generation/closed/producer.py`（拆池 ~451-453、选择 ~694-712）：

- **effective_scopes 解析**：`closed_config.target_scopes`（评测）优先，否则 `policy.target_scopes`（生产），否则全三级。挂到拆池处：未选中的池直接为空（不评分、trace 不入册、漏斗计数自然为 0）。
- **每挂载点上限**：新模块常量 `_MAX_TAGS_PER_MOUNT = 2`。scene/character 池评分产出后按 `mount.target_id` 分组、sf 降序取前 2；超限实例 trace 结局记 `m_cap`（上限截断，复用现有词表）。
- **选择语义变更**：`global_select`（`selection.py:94`）只吃 content 行（保底计划/补足/M 截断语义不变）；scene/character 行经每挂载点上限后直接进 produced，不参与全局 K 竞争。漏斗计数自然汇总（n_kept = 三池 kept 之和；n_m_cap 含超限实例）；审计文案「上限 M=」标注为内容级。

**B2 闭环行补 generation_reason**
`producer.py:725` 附近 ProducedTag 映射：加 `generation_reason=verdict["reason"]`（与 applicability_reason 同源）。API `GenerationRunResultOut` 已透出该字段（`generation_runs.py:674`），前端生成原因列/抽屉行零改动点亮。

**B3 开放 Top-N 贯通**
`api` 层 `_OpenGenerationRunPolicy`（`generation_runs.py:95`）与 `OpenRunPolicyRequest`（`eval.py:160`，拍板 9 字段对齐）加 `max_tags: int | None = None`（ge=1）；`generation/open/mount.py`：`_MAX_CONTENT_TAGS=10` 常量改为 policy 可驱动——`policy.max_tags` 有效时全局内容级上限 = max_tags，且 `per_dir = ceil(max_tags / len(dirs))`（dirs = `target_directories` 过滤后的参与目录，`pipeline.py:113`）；未设 → 现状（全局 10 / 每目录 2）。**配额按粒度分键生效（拍板 8）**：Top-N 派生值只约束 `level=content` 的挂载计数；scene/character 挂载维持现状常量。`max_tags_per_dir` 显式值的优先级：保留现语义（`or` 兜底链不变，Top-N 派生仅在 max_tags_per_dir 未设时生效）。

**B4 评测起跑粒度贯通**
- `api/routers/eval.py` `StartRunRequest` 加 `target_scopes: list[Literal["content","scene","character"]] | None = None`（显式给出时 min_length=1）。
- `closed/run_config.py` `ClosedRunConfig` 加 `target_scopes: tuple[str, ...] | None = None` + payload 解析（pick 模式同款）；meta 快照留痕 → `RunConfigSummary` 前端透出。
- None → 全三级（老客户端兼容）；UI 恒发默认 `['content']`。

### 前端

**F1 创建打标任务弹窗**（`GenerationTasks.tsx`）
- mode `initialValue="open"` → `"closed"`（~705）。
- 闭环/开放统一两字段（两模式下均显示）：
  - 「内容级 Top-N」InputNumber：载荷 `policy.max_tags`（闭环即现 max_tags 改名收窄语义；开放走 B3 派生）；清空 → 不发（服务端默认）。extra 注明「场景/角色每挂载点最多 2」。
  - 「打标粒度」Checkbox.Group（复用 `TAG_TARGET_SCOPE_OPTIONS`）：默认 `['content']`，两模式恒发 `policy.target_scopes`。
  - **闭环「粒度跟随目录」联动（拍板 6）**：选中单目录后，粒度自动勾上该目录 `applicable_scope` 并禁用（标注「跟随所选目录」）；清空目录（全库）恢复自由勾选。
- 闭环原「最大标签数」字段被 Top-N 取代移除；min_confidence、目录选择（闭环单目录约束）、开放两开关维持现状。
- 前置：`fetchTagDirectoryOptions`（`api/directoryOptions.ts`）与 `TagNode`（`api/catalog.ts:22`）补 `applicable_scope` 透传（后端 tree 接口已返回，前端类型缺字段）。

**F2 挂载层级选择框**（`TaskTagResults.tsx:291`）
- 显示条件：`isOpen || mode === 'closed'`（websearch 维持不显示），且结果行存在 target_type。
- 默认选中 `content`；选项 = 全部层级（总数）+ 三级各自（计数含 0），序 content/scene/character。

**F3 证据抽屉场景正文换场景描述**（`TaskTagResults.tsx:378-384`）
- 闭环分支：sceneText 查得到 → 复用 `extractOpenSceneSummary`（首行剧情概括，过滤台词/元数据行，传 description=null 使场景文本优先）；查不到（老 run / 数据集根漂移）→ 回落 `ev.description`（判定理由）。开放/websearch 行为不变。
- 生成原因列/抽屉行依赖 B2 自然点亮。

**F4 评测新建表单**（`ClosedEval.tsx`）
- 基础表单区（影片集/并发度之后）加「打标粒度」Checkbox.Group，默认 `['content']`，载荷 `target_scopes`。
- `RunConfigSummary` 增加 effective scopes 展示（词表渲染 内容级/场景级/角色级）。

**F5 单片诊断页空栏隐藏**（`ClosedEvalMovieTable.tsx:481`）
- scene/character 块 `rows.length === 0` → 不渲染；content 块恒渲染兜底。Phase 3「三块独立」拍板由本项修订。

### 测试影响面

- 后端新增：粒度过滤（评测/生产两通道）、每挂载点上限与 m_cap 归类、Top-N 仅 content 语义（含开放按粒度分键的配额断言）、开放 ceil 派生（含 dirs 为空除零守卫）、StartRunRequest/ClosedRunConfig 贯通与 meta 留痕。
- 后端存量跟改：闭环全局选择相关断言（三池合流→content 单池 + mount 行直出）、漏斗计数文案。
- 前端新增：默认模式/统一字段/载荷断言；闭环粒度跟随目录联动（选中场景目录 → 粒度锁定勾选场景级）；选择框恒显+计数+默认 content；闭环场景描述渲染与回落；评测载荷 target_scopes；空栏隐藏。
- 前端存量跟改：`detail-produced-scene/character` 断言、GenerationTasks/TaskTagResults/ClosedEval 既有用例中受默认值变化影响的断言。

## 留给实现者的决策点（已按次要处理）

1. scene/char 超限实例 trace 结局用 `m_cap` 还是新增结局词——默认 `m_cap`（词表现成，语义贴合）。
2. B3 中 per_dir 派生的计算位置（pipeline._generate 内 dirs 解析后 vs mount 内）——倾向 pipeline 侧，mount 只吃参数；dirs 为空（全库无目录异常态）时 ceil 除零守卫回落现状常量。
3. F2 中老 run 无 target_type 行时选择框隐藏的判断键——用 `results` 行 target_type 可用性判断。
4. `GenerationPolicy.max_tags` 已是 `int = 10` 非 None 哨兵——开放通道区分「未填」需要 `int | None` 或独立哨兵口径，实现时保持闭环默认 10 兜底不变（评审已提示，实现者按最小侵入处理）。
