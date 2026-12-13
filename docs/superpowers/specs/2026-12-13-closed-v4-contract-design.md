# closed 输出契约 v4：结构拍平 + 去撞名 + map 化证据（设计稿）

日期：2026-12-13 ｜ 状态：已评审待实施 ｜ 上游：v3 键控契约（2026-12-12）

## 1. 动机（run-20261212-100914-a02b + run-20261213-010217-68c6 实锤）

v3 契约 4 层深，且 "evidence" 一词三层三义（`tag.evidence` 对象 / `modality.evidences` 数组 / `entry.evidence` 字符串），三模态节是 3 份同构子结构平行复写。实测失败形态（52/300 批次）：

| 形态 | 占比 | 结构性根因 |
|---|---|---|
| 元素边界滑倒：`]}}, "tag_id":`（漏 `{`） | 33/52 | 深层嵌套的闭合括号串 |
| 顶层尾随 `, "tags": []}` | 17/52 | 空选择语义与正常输出并列陈述（prompt 层） |
| 嵌套重复键（节内） | 2/52 | 三份平行复写失忆 |

另有两处**长期补丁**为结构病根作证：parse.py 的两个键名漂移别名兜底（`evidences`↔`evidence`）、728 批次历史实锤的证据条目裸字符串降级。下游承重字段只有 4 个整数（applicability + 三模态 strength）。

## 2. v4 契约（唯一合法形态）

```json
{
  "tags": [
    {
      "tag_id": "529",
      "applicability": {"score": 4, "reason": "高度符合标签定义：……"},
      "strengths": {
        "content": {"score": 4, "evidences": {"scene_002": "剧情级证据文字"}},
        "scene":   {"score": 5, "evidences": {"scene_004": "场景级证据文字", "scene_010": "……"}},
        "frame":   {"score": 4, "evidences": {"scene_007": "画面级证据文字"}}
      }
    }
  ]
}
```

## 3. 校验规则（parse 层，违反 → LLMParseError → v7 重试）

- 顶层恰含 `"tags"` 键、值为数组（v3 不变）；**任意层对象内重复键拒绝**（v3.1 钩子保留——evidences map 的 scene 键重复天然落网）
- 元素必含 `tag_id`（str|int，int 自动转 str，非空）、`applicability`、`strengths`；多出的键容忍（v3 同口径）
- `applicability`：对象，含 `score`（1–5 整数，排除 bool）与 `reason`（非空字符串，strip 后非空）——**必填**（D2）
- `strengths`：对象，必含 `content`/`scene`/`frame` 三键；每节含 `score`（1–5 整数）与 `evidences`
- `evidences`：对象（map，**键 = 正文中已有 scene_id**，D1；空对象 `{}` 合法 = 该模态无条目，D3）；键非空字符串，值非空字符串
- **删除**：元素级 `evidences` 别名兜底、节级 `evidence` 别名兜底、裸字符串证据条目降级（结构消灭，D5）

## 4. 模板配套（prompt_version 3→4，D4）

- 模板内嵌**双标签完整示例**（演示 `}, {` 元素边界与输出终止——型 1/型 2 的 prompt 解药）
- 空选择改**排他表述**：「二选一：非空数组，或恰为 {"tags": []}——不要在输出末尾追加第二个 tags 键」
- 证据上限：「每模态 evidences 至多 3 个键，选最有力的」（长输出失忆的燃料控制，D7）
- 三处模板注意 `{{ }}` 双写转义（render_prompt format 语义）
- CLOSED_RETRY_HINT 与 CONFIDENCE notes（Ccons/Cver）措辞同步到 v4 术语

## 5. 消费方映射（读点改道）

| 旧路径（v3） | 新路径（v4） | 位置 |
|---|---|---|
| `it["applicability"]`（int） | `it["applicability"]["score"]` | producer.py:460 门控、trace.resolve |
| `it["evidence"][m]["evidence_strength"]` | `it["strengths"][m]["score"]` | producer.py:490-492（Sevi）、612-615、629-631（evidence_scores）、confidence.py:400-402（Ccons 重评） |
| `it["evidence"][m]["evidences"]`（数组 of {scene_id, evidence}） | `it["strengths"][m]["evidences"]`（map sid→text，`.items()` 展开） | producer.py:526-538（Evidence 挂载锚定） |
| （无） | `it["applicability"]["reason"]` → `ProducedTag.applicability_reason`（additive 字段，默认 None）→ Cver 核验材料 | producer 第 6 步映射 + confidence._verify_evidence |

mock（capabilities/llm/mock.py `_closed_output`）同步 v4；**哈希键沿用**（`applicability|…`、`evidence_strength|modality|…`）保分数连续性与同 run_id 重调确定性（Ccons=1.0 语义）。

## 6. 决策记录（含一处修订）

- **D1（修订）**：evidences map 键 = 真实 scene_id，**不引入 "overall"**。修订原因：producer.py:518-539 的证据挂载按 `scenes_by_id` 查真实场景锚定时间区间，"overall" 键会在挂载层被静默丢弃（比 content 证据挂场景的现状语义更糟）。content 模态由模型挑最相关场景引用；未知键 → 忽略 + warning（现行语义保留）。
- D2：`reason` 必填非空；D3：空 map 合法；D4：版本跳 4（跨 run 口径切换，一次到位）
- D5：三处宽容兜底随结构删除；D6：v3.1 重复键钩子原样保留
- D7：模板示例/排他/上限见 §4；D8：reason 贯通到 Cver（ProducedTag 加字段，additive 无破坏）

## 7. 范围外（另行拍板/实施）

- v3.2 合并形态拆分恢复（确定性救回，v4 上线后按新失败率再决定）
- 生成腿（generate_recall）、mtg/open 模式、Cver 自身输出契约（modalities JSON）——均不动
- 评测端点并发调优（run 层参数，不属代码）
