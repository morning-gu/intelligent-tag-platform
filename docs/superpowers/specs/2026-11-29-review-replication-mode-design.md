# 复判模式设计：同一输入两模型对照（评审归一 v2）

日期：2026-11-29 ｜ 状态：已批准（用户终审通过） ｜ 分支：feat/open-eval-review-unification（基 2f0ba4c）

## 意图与动机

v14（评审归一）交付后，用户进一步拍板：开放评测的评审阶段从「独立盲评最终产出」改为
**「同一份输入换模型复判」**——B（复判模型）拿到与生产 judge（A）**逐字节相同的请求**，
对 A 放行的条目重判一遍，报告出两模型的判决/分数对照。配套：输出协议精简为
**逐维 {score, reason}**（value 一条总结 reason），去掉顶层 quote/scenes/confidence/reason。

三个动因：
1. **模型对照**：后续 B 换 deepseek 后，「同一任务两个模型」的一致率/分歧方向是干净的
   模型间读数（当前同模下退化为复读，banner 警示保留）；
2. **协议瘦身**：每条判决输出 ~830 → ~400 字符（无 quote/scenes/confidence + JSON 脚手架减半）；
3. **架构收敛**：评审侧特有代码（整片批策略/盲评协议/上下文块/单条复试）全部退役，
   B 成为与 A 完全同构的调用——同一 builder、同一策略、同一后处理，只换 client。

## 用户拍板记录（2026-11-29 对话）

1. 条目表**不含生成侧 reason**（两测全盲，A 生产 judge 也失去定位线索）；
2. B 只评 **A 放行的**（幸存者，~10-15 条/片 → B 每片 1 批 1 次调用；一致矩阵两格，
   错杀方向不测——维持原设计范围）；
3. 同模型时**照跑**（保留同模 banner，不拒绝起跑）；
4. B 暂同模（qwen3.8-27b），**后续换 deepseek**（配置机制不动，部署侧换）；
5. 输出协议：**逐维 reason**，无顶层 quote/scenes/confidence/reason；**value 用一条
   总结 reason**（盖三个方向分）。

## 目标

1. A 与 B 共用**同一个消息 builder、同一条目表、同一输出协议、同一解析、同一裁决复算、
   同一批策略**——唯一差异是 client（模型端点）与消费方；
2. 输出协议 v15/v16 精简落地（逐维 {score,reason} + value 三方向裸分 + 一条 value 总结）；
3. 报告改「一致率对照」头条 + 产品子集通过率；
4. 证据核验层整体退役（见口径变更）。

## 非目标

- 不做错杀方向测量（B 不评被 A 淘汰者——维持拍板 2）；
- 不动数据集根/在跑 run（开放项，另行处置）；
- 不引入 deepseek 配置（部署侧动作，代码只保证机制）；
- 生成协议（一/二阶段）不动。

## 统一设计

### 1. 统一请求（A/B 逐字节相同，B 只换 client）

```
user 消息（单条；两测同构）：
  [统一 header：影视标签评估员，对待评估条目逐一评分，原样返回 id]
  ## 影片内容
    render_content(script + dialogue)
  ## 待评估条目（JSON 数组，≤20 条/批）
    [{ "id": "c000001", "name": "悬疑紧张", "desc": "以悬疑气氛为主的…",
       "level": "scene", "target_type": "content",
       "dir_path": "内容类标签/氛围", "dir_description": "…",
       "scene_ids": ["scene_001"] }]
  [UNIFIED_EVALUATION_CRITERIA]
  [VERDICT_OUTPUT_SPEC v2（扁平逐维协议 + 示例）]
```

- **条目表字段**（9 个）：id/name/desc/level/target_type/dir_path/dir_description/scene_ids。
  **无 reason**（拍板 1）。judge 旧候选行格式（`- {tag}｜{dimension}｜〔marks〕释义…`）与
  目录定义块**退役**——目录信息内嵌条目表（多目录候选取首个挂载目录，audit 记 dir_ids 全集）。
- **批次策略**：两侧同为 max_batch_size=20、match_by_name=True、预算 2n+2、
  split_on_missing=False（judge 策略）——评审侧整片批/单条复试策略退役。
- **消息结构**：统一单条 user 消息（judge 现状；评审侧 system+user 退役，REVIEW_PROMPT
  常量退化为 JUDGE_TEMPLATE 同源组装）。

### 2. 输出协议 v15/v16（扁平逐维）

```json
{"verdicts": [{
  "id": "c000001",
  "relevance": {"score": 4, "reason": "简短理由"},
  "semantics": {"score": 3, "reason": "简短理由"},
  "value": {"presentation": 3, "search": 4, "recommendation": 2,
            "reason": "三方向一条总结理由"}
}]}
```

- null 纪律不变：relevance/semantics 显式 null = 无法判断（reason 写明缺什么）；
  value 三方向 0-4 整数不收 null。
- 容错：解析器继续容忍旧 v14 嵌套形状（value 三方向 {score,reason}）与裸分——平滑过渡。

### 3. 证据核验层退役（口径变更核心）

输出无 quote/scenes → `finalize_verdict` 的 quote 逐字核验与场景计数核验**失去输入，
整体退役**：
- verify_fail / 压 1 / `_DROP_QUOTE_FAIL` 专属淘汰原因退役；
- **原口径变更 #3（生产过滤收紧）撤销**：生产闸门回到纯三下限 + belt 两闸
  （`_evidence_for` 的证据回落生成侧 candidate.scenes 重新成为唯一证据源）；
- 报告明细的证据场景列（evidence_scene_ids）/评审摘录列（quote）/confidence 退役
  （证据场景可回落生成侧场景展示）；
- semantics 缺释义→null 规则**两侧统一关闭**（B 复判 A 的候选字段，A 关则 B 关——
  has_desc 参数退役）；
- `verdict_pass` 三下限复算**不变**（两侧同一函数——裁决一致性保持）。

### 4. B 的样本与请求重建

- B 评 **A 放行条目**（拍板 2）：produce 落盘的 audit 需新增 **judge 载荷**
  （A 实际送审的候选字段全集：id/name/desc/level/target_type/dir_path/dir_description/
  scene_ids——现 merged 审计行缺 desc/tag_kind/dir 解析，需补记），评测从
  accepted（A 放行）行取 candidate_id 子集重建条目表，**保证 B 与 A 逐字节同输入**
  （含 desc 用 A 所见的生成侧释义，不用终态库释义——避免换变量）。
- 行对齐：B 的判决按 candidate_id 直接对 A 的 verdict 行（现 judge_reference 按
  (tag_name, origin, target_type, target_id) 元组映射可简化为 candidate_id 直连）。

### 5. 后处理与行回填（引擎统一收口）

`finalize_verdict` 瘦身为：value 三方向聚合（`aggregate_value_score`）+ 派生顶层
reason（各维 reason 拼接——报告理由列数据源）。核验/缺释义规则/verify_fail 全删。
B 行回填：三维 {score,reason} + value 块 + derived pass + evaluated；
失败行：三维 {score:None, reason:错误串}、pass None、evaluated False（现契约）。

### 6. 报告

- **头条：一致率对照**（拍板 2 两格矩阵）：
  - `denominator` = B 判到的 A 放行条目（A 判决按构造恒在）；
  - `both_pass` / `a_pass_b_fail`（B 分歧）；`b_null`（B 无法判断）单列（None≠0）；
  - `disagreement_rate` = a_pass_b_fail / denominator；
  - `axis_delta` 逐维 {mean_abs, exact_rate, n}（value 维用聚合分对拍）；
- **产品子集**：`b_pass_rate_on_a_passed` = 旧「评审通过率」语义（新词/命中分开）；
- 行级：review 字段 = B 判决；agreement 键 = both_pass / a_pass_b_fail / b_null；
- `meta.review.pass_mode` → `"agreement"`；`prompt_version` → v15；
- 漏斗/funnel 不变；schema_version → 5（旧 v4 报告惰性升级沿用复算路径，legacy
  banner 照旧）；
- 同模 banner 保留（文案点明本模式同模下退化为复读对照）。

### 7. mock 与测试

- `_judge_output` / `_quality_output` 统一新协议形状（id + 三维 {score,reason} +
  value 三方向裸分 + value 一条 reason；无 quote/scenes/confidence/pass）；
- 两侧测试统一到新协议；trace 键族不变；`verdicts.py` 引擎批策略测试改单策略。

## 口径变更声明 v2（替换 v14 的四条，写进 eval.md）

1. 评审 = 复判（同输入换模型）：通过率语义 = **B 眼中产品过线率**；头条指标改一致率；
2. **证据核验退役**：quote/场景计数/压 1/专属淘汰原因全撤——生产过滤回到纯三下限 +
   belt 闸（**撤销原口径变更 #3**，生产闸门回到宽松）；
3. 生产 judge 协议变化：失去生成侧 reason 定位线索、目录块改条目表内嵌、输出逐维扁平
   ——**judge 分数分布可能与 v14 有漂移，新旧 run/漏斗不可横比**（通用纪律 2）；
4. 评审侧「独立盲评产品」语义退役（由 b_pass_rate 子集顶替）；同模下一致率读数为
   复读噪声，换独立模型后才有效。

## 风险与开放项

- **A 失去 reason 定位线索**：judge 的 relevance 评分可能变保守/变散（生成理由原本是
  定位线索）——上线后首个 run 对比 verdicts 分布；
- 输出仍 ~400 字符/条：速度收益 ÷2（相对 v14）；**速度主因仍是数据集根**（V1=123 场/片
  vs V2=13 场/片）——开放项未拍板；
- 在跑 run-20261129-100850-d017（V1 慢速）处置未定；
- judge 载荷落盘让 audit/<tt>.json 变大（~每候选 200 字节 × 候选数）。

## 评审问答定稿（builder check 四问，2026-11-29；均同样可否决）

1. **rereview 路线**：已拍板（2026-11-29）——**(b) 从子 run 复制进来的 audit/ 里的 judge 载荷
   重建 B 的条目表**；v15 之后的新 run 可重评，旧 run 无 judge 载荷按「缺材料需重跑」
   先例报错（不静默换口径）；
2. **same_model 比较基准改 B vs A（judge 模型）**：复读语义要求比 judge 模型而非生成主模型——
   `review_calibre.same_model` 与 banner 文案改「评审与 judge 复用同一模型」。部署事实备案：
   当前服务器 .env 已把 `TAGPLT_MTG_JUDGE_MODEL` 覆写为 qwen3.8-27b（settings 默认
   deepseek-v4.1-flash 仅是未部署缺省）——故现状 A=qwen、B 回落=qwen（同模复读，符合
   预期）；B 换 deepseek 后 A/B 即跨模型；
3. **legacy 升级缺 judge_reference 行**：保留 `no_judge_reference` 可见第四计数（None≠0
   纪律）——v15 新 run 按构造恒 0，旧 run 升级后如实非 0，不折进 b_null、不静默出分母；
4. **命中行口径**：B 判 A 所见候选（替换前的生成名+生成释义）**有意**——复判的「同一份
   输入」语义即候选级；报告命中行明细同时展示终态库内名与「复判针对候选」说明，
   `b_pass_rate` 命中子集口径 = 候选级（eval.md 写明）。

## 留给实现的

- judge 载荷的落盘键形与 accepted 行 join 方式；
- 条目表 builder 的落点（prompts.py 统一函数）与旧 candidate_line 退役路径；
- 报告 consistency 键族迁移（三桶 → 两格+null 桶）与前端一致性段适配；
- mock 确定性采样细节与测试改造清单。
