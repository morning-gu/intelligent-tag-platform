# 标签生产提示词样本

平台按一次生产任务提交采集样本，涵盖开放生成的各个模型阶段和生产分流后的质量评估。每个阶段记录该批第一个成功返回的模型调用。一批选多部影片、逐场生成、评估拆批或发生解析重试时，每个阶段最多写一套文件。多部影片并发时，以先返回并被采集的调用为准，各阶段可能采到不同影片。手工重试任务或影片评估按新批次采集。

| 文件名前缀 | 阶段 |
| --- | --- |
| `generation_scene` | 一阶段逐场逐目录生成。样本包含当前场景的材料与单个目标目录的路径和定义。 |
| `generation_film` | 二阶段逐目录全片生成。样本包含全片材料、一阶段的逐场候选、库词提示和单个目标目录。 |
| `judge` | Judge 审核，含该批候选、影片文本和判定要求。 |
| `semantic_dedup` | 候选语义判重，含一阶段聚类代表、二阶段通过项与通过的网络热梗。 |
| `verify` | 疑似同义复核，含候选词与匹配库词。 |
| `description` | 通用释义补写，含需要补写的候选词及目录。 |
| `quality` | 分流后标签质量评估，包含影片材料及当次评估的待审和直挂快照标签。`tag-quality-v5` 对内容相关性、语义准确性和标签价值独立评分。全片价值按观影预期评分，场景价值按检索用途评分。模板同时展示关键帧与纯文本两种请求。 |

- `*_template.json` 由实际提示词构造代码填入 `{{占位符}}` 生成。生成模板展示可选提示块和关键帧结构，旧版补全模板的无目录末段指令见 `instructions_without_directory_hint`。有解析重试提示的阶段在 `retry_suffix` 中列出追加文字。
- `*_example.json` 的 `messages` 是该次调用的完整输入，包括图片的原始 data URL。`run_id` 和 `model` 用于识别样本及模型，`model: "mock-1"` 表示本地 Mock 调用。
- `*_result.txt` 保存该次模型返回的正文，保留原始格式，可能包含模型输出的 Markdown 或无效 JSON。

质量评估只采集该批第一个通过响应校验的调用。响应需完整返回本次请求中每个标签的三维评分，且标签 ID 与请求一一对应。遇到输出截断后拆批时，保存的是首个完整子批次的请求与原始响应，全部评分可在生产任务详情查看。

旧版三轮重复生成的样本使用 `generation` 前缀。两轮版本用各自的前缀独立采集，审计报告的 `runs[0].scenes` 可定位同一任务的其余场景候选。

同名文件在下一次采集到该阶段时覆盖。该批没有可采集的响应时，保留上一次的样本。例如所有候选都已有合格释义时，该批沿用上一套 `description` 样本。各阶段的样本来源可通过 `run_id` 核对。

默认写入服务工作目录下的 `docs/open-tag-prompts`。可用 `TAGPLT_MTG_PROMPT_SAMPLE_DIR` 指定其他可写目录，设为空则关闭采集。写入失败会记服务日志，生成和评估继续执行。样本可能包含影片素材或内部标签词表，默认路径下的运行文件由 Git 忽略。

## Judge 与独立复评的评分提示词

[评分提示词归档](scoring/)保存了 2026-12-03 用 MovieTagsV2 对照实跑的两版完整系统消息。开放生成 Judge 和独立复评共用同一版。

| 版本 | 系统提示词 | Judge 版本 | 独立复评版本 |
| --- | --- | --- | --- |
| G | [G-system.txt](scoring/G-system.txt)。每项先写决定评分档位的理由，再给分。 | `mtg-v27-judge-reason-first` | `open-review-v23-reason-first` |
| I（默认） | [I-system.txt](scoring/I-system.txt)。在 G 上补充 2 分与 3 分的核对规则和正反例。 | `mtg-v28-judge-scoring-examples` | `open-review-v24-scoring-examples` |

两个文件均为实跑的 `system` 消息原文，采用 UTF-8 和 LF。对照重放时，给同一份影片材料和待评标签构造请求，然后替换系统消息的正文。两版共用的请求构造器见 [build_open_scoring_messages](../../src/tagplatform/services/generation/open/mtg/prompts.py)，共用的重试提示见 [REVIEW_RETRY_HINT](../../src/tagplatform/capabilities/prompts/open_review.py)，重试时追加到用户消息。
