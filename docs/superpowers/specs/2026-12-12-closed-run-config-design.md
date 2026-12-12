# 闭环评测起跑配置（per-run config）设计稿

日期：2026-12-12 · 状态：待批

## 意图与背景

闭环评测起跑仅 5 个可配项（dataset/gt_path、library_xlsx_path、movies、
concurrency、dataset_root），其余 ~20 个参数全部是进程级 `.env` 配置
（`TAGPLT_CLOSED_*`），producer/confidence 内部直读 `get_settings()`。
后果：A/B 实验要改 `.env` 重启进程，run 间不可比；meta 只留痕
`closed_recall_mode` / `closed_frame_budget` 两个键（v10/v11 裁决「其余
设置走 .env，git 即版本，不入 meta」），事后归因只能翻部署记录。

本设计把精选参数开放为**请求级 per-run 覆盖**：起跑请求按分组携带
（基础/召回/排序/置信度），run 级配置快照随 `_EvalJob` 注入管线，
meta 全量留痕生效值。

## 裁决记录（用户拍板 2026-12-12）

1. **D1 置信度链路**：评测支持 Craw 计算，但**默认 false**；未执行时
   报告 confidence 显示「暂无」（null），不再是 producer 的 Sevi 读数。
2. **D2 排序硬编码开放**：Sf 权重 a/b/c（0.2/0.5/0.3）与门控
   Sapp≥0.75 开放为可配（评测 per-run；生产链不动）。
3. **D3 开放范围**：精选子集（见下表）；λ、生成腿 count/min_cos、
   global 臂 top_k 留 `.env`（meta 留生效值）。
4. **D4 留痕口径**：请求级覆盖全量入该 run 的 meta——推翻「其余设置
   不入 meta」裁决，落**生效值全集**（请求覆盖 + 回落值）。
5. **D5 前端形态**：分组折叠（基础默认展开，其余收起），每项标注
   服务端默认值；保持 antd 默认视觉。

## 配置清单（精选子集终版）

### 召回配置（6 项可配）

| 请求字段 | 缺省（回落 settings） | 语义 |
|---|---|---|
| recall_mode | per_dir | per_dir / global（A/B 臂） |
| recall_multiplier (R) | 5 | T = K×R |
| recall_per_dir_cap (T_D) | 50 | 单目录召回上限 |
| batch_size (G) | 5 | 每批打分上限 + 预算步长 |
| frame_budget | 10 | >0 前N中帧 / 0 纯文本 / 负 头中尾全量 |
| generate_recall | false | ICXML 生成腿开关 |

不可配但留痕：λ、生成腿 count/min_cos、global 臂 top_k。

### 排序配置（6 项可配）

| 请求字段 | 缺省 | 语义 |
|---|---|---|
| max_tags (M) | 10 | 全局输出上限（经 GenerationPolicy，per_dir 预算 K 同源） |
| selection_threshold (Z) | 0.5 | 有效目录保底资格 |
| sf_weights | 0.2,0.5,0.3 | Sf = G·(a·Semb + b·Sapp + c·Sevi)（**新开**，原硬编码） |
| gate_threshold | 0.75 | 门控 G（Sapp 尺度，A≥4 等价）（**新开**，原硬编码） |
| evi_weights | 0.3,0.3,0.4 | Sevi 三模态权重（Sf 证据项 + Ccons 重评共用） |

### 置信度计算配置（4 项可配）

| 请求字段 | 缺省 | 语义 |
|---|---|---|
| enabled | **false**（评测恒定缺省，不回落 settings.closed_confidence_enabled） | Craw 总开关 |
| weights | 0.45,0.30,0.25 | Ccons/Cver/Cmod |
| variance_tolerance (b) | 0.2 | Ccons = exp(−As/b) |
| fusion_j (j) | 0.5 | Cmod = j·Cs + (1−j)·(1−Cc) |

## 方案

### A. 配置对象与注入通道

**新增 `ClosedRunConfig`**（`services/generation/closed/run_config.py`，
纯 dataclass + 权重解析函数，零 tagplatform 依赖）：

- **请求级（partial）**：API 层三分组请求模型（pydantic，`extra="forbid"`，
  全字段 `None = 未覆盖`）；
- **run 级（resolved）**：起跑时一次解析的全集快照——请求覆盖 ?? settings
  回落值，唯二例外：`confidence_enabled` 缺省 **False**（不回落
  settings.closed_confidence_enabled）；`sf_weights`/`gate_threshold` 缺省
  取常量（0.2/0.5/0.3、0.75，无 settings 字段，生产链硬编码不动）。

**注入通道：`GenerationSpec.closed_config`**（`base.py` 新增字段，缺省
`None`）：

- 评测链：`build_spec` 从 `job.config` 填入（起跑定格快照语义，与库/模板
  同口径）；
- 生产链（tasks/runner）：不传 → `None` → producer/confidence 回落
  `get_settings()`，**行为逐字节不变**（回归锚点）。

producer 内部统一读法：`cfg = spec.closed_config or _config_from_settings()`
（后者按 settings 现值构造 resolved 形态），后续全走 `cfg.X`——5 处
`get_settings()` 直读点（frame_budget / generate_recall / batch_size /
recall_mode / multiplier·cap / evi_weights / selection_threshold）收口到
一处回落。

**门控换算**：`it["applicability"] < 4` 改为 Sapp 尺度比较
`(A−1)/4 < cfg.gate_threshold`（0.75 时等价 A≥4，无整数边界漂移）。

**max_tags 走既有 policy 通道**：`service.start` 装配
`load_assembly_context("closed", policy_json=json.dumps({"max_tags": m}))`
（仿 websearch 先例）；producer 读 `spec.policy.max_tags` 零改动。

**权重串解析共用**：`run_config.parse_weight_triple(raw, name)`
（三非负数、和>0、归一化）——settings 的 `closed_evi_weight_values` /
`closed_confidence_weight_values` property 改调它（`closed/__init__.py`
零导入，settings → run_config 无循环）；编排层校验同源调用（口径单一）。

### B. 评测 worker 置信度接入

`_run_movie` produce 成功后（镜像 tasks/runner.py:286-299 的 closed 分支）：

```
if job.config.confidence_enabled:
    apply_confidence(tags, spec, title, None, llm, report_dir=run_dir/"audit")
else:
    所有 tag.confidence = None   # 「暂无」语义，与生产链开关关闭同款
```

- `apply_confidence` 读 `spec.closed_config`（None → settings 回落，生产
  链不变）；
- MD 报告落 `run_dir/audit/`（与生产链同口径；**不新增下载端点**，
  磁盘可查）；
- `_produced_rows` 的 `"confidence": float(tag.confidence or 0.0)` 改
  `tag.confidence`（None 透传 null）。读侧链路核对：
  `movie_breakdown.py:324` 已 None 安全；report.py 无 confidence 聚合；
  前端明细 `ProducedTagOut.confidence: float | None` 已 None 安全，
  渲染按 null →「暂无」（前端列渲染核对一遍）。

**语义变更声明（用户拍板：conf 列不再显示 Sevi，失败直接「暂无」）**：
评测报告 confidence 收紧为**二值语义**——

| 状态 | conf 列 |
|---|---|
| enabled=false | null「暂无」 |
| enabled=true，算出 Craw（含逐标签 partial 占位） | Craw（partial 线索在 audit MD） |
| enabled=true，`apply_confidence` 整体降级（返回空列表） | 全部 null「暂无」 |

实现：worker 在 `apply_confidence` 返回后，返回空列表或单标签
`c_raw is None` → 该行 `confidence = None`（producer 的 Sevi 原值不再
透出到评测行——区别于生产链的降级保底哲学，生产链不动）。历史 run
旧行有值照显示；新 run 语义由 `meta.config.confidence.enabled` 可辨。

### C. API 层（`api/routers/eval.py` + `orchestration/eval.py`）

```
StartRunRequest += recall: ClosedRecallConfigRequest | None
                   ranking: ClosedRankingConfigRequest | None
                   confidence: ClosedConfidenceConfigRequest | None
```

- 数值范围 pydantic 兜底（ge/le，422）；词表 Literal 兜底；
- 权重串（sf_weights / evi_weights / confidence.weights）解析校验集中在
  编排层（400 带参数名与合法格式），复用 `parse_weight_triple`；
- 编排层组装 partial `ClosedRunConfig` → `service.start(config=...)`；
- 新增 `GET /api/v1/eval/closed/config-defaults`：返回各字段当前服务端
  缺省（settings 现值 + 常量缺省 + 评测 confidence 缺省 false）——前端
  表单「默认值」角标的数据源（避免前端硬编码与 `.env` 实际值漂移）；
- 新增 `GET /api/v1/eval/closed/runs/{run_id}/config`：读 run 目录
  meta.json 的 `config` 键——结构化读走 JSON 端点的既有纪律（文件端点
  只供下载原始产物）；run 目录守卫同 `_run_dir` 模式；缺键/老 run/
  截断 → `{"config": null}`（读侧容错不 500，None≠0）。

### D. meta 留痕（D4）

`meta.config` = 生效值全集（三分组 dict，含不可配项的生效值）：

```
config: {
  recall: {mode, multiplier, per_dir_cap, batch_size, frame_budget,
           generate_recall, generate_recall_count, generate_recall_min_cos,
           recall_lambda, recall_top_k_per_type},
  ranking: {max_tags, selection_threshold, sf_weights, gate_threshold,
            evi_weights},
  confidence: {enabled, weights, variance_tolerance, fusion_j},
}
```

- 既有顶层 `closed_recall_mode` / `closed_frame_budget` 键**保留双写**
  （值与 config 内一致；无程序消费，纯留痕兼容）；
- 历史 run 无 `config` 键——`GET /runs/{run_id}/config` 回 `null`，详情
  页配置摘要按「暂无（旧 run 未留痕）」渲染，不回填。

### E. 前端（`ClosedEval.tsx` + `api/eval.ts`）

- `startRun` 请求类型扩展三可选分组；表单值过滤：仅提交用户填过的项
  （undefined 不发 → 后端回落）；
- 新建 Modal：宽度 600→720，antd `Collapse` 三面板（召回配置/排序配置/
  置信度计算配置）默认收起，基础组不动；
- 每项 `extra` 显示当前服务端默认值（来自 config-defaults 端点，加载
  失败显示「服务端默认」占位不阻塞表单）；
- 控件选型：mode=Radio.Group；数值=InputNumber；开关=Switch；三组权重
  =各三个 InputNumber（提交拼串，与后端串款式对齐）；
- 帧预算 InputNumber 的 extra 提示三态语义（>0 前N中帧 / 0 纯文本 /
  负 头中尾全量）；
- **run 详情页配置摘要**（用户拍板 Q1=b）：详情视图新增只读小节，antd
  `Descriptions` 渲染三分组（label=中文名，值含单位语义文案），数据源
  `GET /runs/{run_id}/config`；config null → 整节显示「暂无（旧 run 未
  留痕）」；起跑后即可见（meta 起跑落盘，不等终态）；
- 视觉：antd 默认蓝，无新组件库。

## 非目标

- λ、生成腿 count/min_cos、global 臂 top_k 不开 per-run；
- θ/K/N 读侧档位不动（2026-12-01「档位只设三档」裁决保留）；
- 生产生成链（tasks/runner）行为不变（closed_config=None 回落 settings，
  Sf 权重/门控仍硬编码）；
- websearch / open 评测不仿改；
- audit MD 报告不加下载端点；
- 前端不换肤、不改布局框架。

## 风险与回归

- **producer 回落改造回归面**：`closed_config=None` 时输出须与现状逐
  字节一致——既有 producer/评测测试全绿是硬门；新增对照测试（同输入
  两种读法同输出）；
- **confidence 语义变更**：新 run 旧行为对照由 `meta.config.confidence.
  enabled` 可辨；评测明细「暂无」渲染路径已有（None≠0 纪律既有）；
- **起跑校验链新增失败面**：权重串 400（错误映射集中编排层既有模式，
  不新增异常类型）。

## 测试计划

- `run_config`：解析/归一化/回落（confidence_enabled 评测缺省 false、
  sf/gate 常量缺省）单测；
- producer：closed_config=None 回归（对照旧输出）；非默认 sf_weights/
  gate_threshold 改变排序的门控单测；
- 评测 worker：enabled=false → 行 confidence null；enabled=true → Craw
  覆写（MockLLM 哈希键含 run_id，Ccons=1.0 可预期）；enabled=true 但整体
  降级（返回空）→ 全行 null（二值语义，Sevi 不透出）；
- API/编排：422（形状/范围）、400（权重串）、meta.config 全量留痕、
  config-defaults 端点、GET /runs/{run_id}/config（老 run null 容错）；
- 前端：分组渲染、默认值角标、提交载荷过滤（未填项不发）、详情页配置
  摘要（null → 暂无）。
