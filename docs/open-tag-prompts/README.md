# 开放生成提示词样本

当前完整模板位于 [open_generation.py](../../src/tagplatform/capabilities/prompts/open_generation.py) 和 [open_review.py](../../src/tagplatform/capabilities/prompts/open_review.py)。注册表按闭环、开放生成和开放评审分组。

生产提交按阶段采集首个成功调用。前缀包括 `stage1`、`stage2`、`web_derived`、`web_generic`、`web_bind`、`judge`、`semantic_dedup` 和 `verify`。只有实际调用的阶段才有样本。多片并发时各阶段的样本可能来自不同影片。

- `*_template.json` 保存系统模板。
- `*_example.json` 保存调用标识、模型和完整消息。
- `*_result.txt` 保存模型原始输出。

默认输出到本目录，设置 `TAGPLT_MTG_PROMPT_SAMPLE_DIR` 可调整路径，设为空则关闭。样本可能含影片素材和标签库内容，仅保存在本地。子目录 `scoring/` 是历史实验原文归档，当前服务不加载归档模板。
