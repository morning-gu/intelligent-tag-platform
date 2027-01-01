"""联网搜索生成（模式 C）子包：targets / prompts / parse / strategy /
producer。

各模块按数据流相邻：targets 遍历标签库解出所有 `dir_online` 落点（固定
调用按有无可用标签二分为分类/新词任务；多轮调用用 `all_tags` 全量词
表）；prompts 把片名、检索资料与目录的候选词表拼成一段 user 消息（固
定调用分类/新词两式 + 多轮调用的智能体消息式）；parse 把模型输出拆回
候选并逐条校验；strategy 是策略词表、默认工具集与组合校验；producer
串起"检索 → 抽取 → ProducedTag"，按 `policy.websearch_strategy` 在
fixed（固定检索词单轮调用）与 multi_turn（function calling 智能体）
之间分流。prompts 与 parse 互为协议（含伪 LLM 分流标志与候选行格
式），改动需同改两侧。
导入 `producer` 即注册 websearch 生成器。
"""

from tagplatform.services.generation.websearch.producer import (
    WebSearchProducer,
    prompt_version_for,
)

__all__ = [
    "WebSearchProducer",
    "prompt_version_for",
]
