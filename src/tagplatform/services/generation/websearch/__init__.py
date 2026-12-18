"""联网搜索生成（模式 C）子包：targets / prompts / parse / producer。

四个模块按数据流相邻：targets 遍历标签库解出所有 `dir_online` 落点
（v5 按有无可用标签二分为分类/新词任务；v6 用 `all_tags` 全量词表）；
prompts 把片名、检索资料与目录的候选词表拼成一段 user 消息（v5 分类/
新词两式 + v6 关键字/归纳两式）；parse 把模型输出拆回候选并逐条校验；
producer 串起"检索 → 抽取 → ProducedTag"，按 `policy.websearch_flow`
在 v5（既有路径）与 v6（关键字检索 + 引用取证）之间分流。prompts 与
parse 互为协议（含伪 LLM 分流标志与候选行格式），改动需同改两侧。
导入 `producer` 即注册 websearch 生成器。
"""

from tagplatform.services.generation.websearch.producer import (
    WebSearchProducer,
    flow_prompt_version,
)

__all__ = [
    "WebSearchProducer",
    "flow_prompt_version",
]
