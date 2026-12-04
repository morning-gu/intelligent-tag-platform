"""联网搜索生成（模式 C）子包：targets / prompts / parse / producer。

四个模块按数据流相邻：targets 从标签库解出两个落点（奖项目录、素材来源
词表）；prompts 把片名、检索资料与两个落点的词表拼成一段 user 消息；
parse 把模型输出拆回两类候选；producer 串起"检索 → 抽取 → ProducedTag"。
prompts 与 parse 互为协议（含伪 LLM 分流标志与候选行格式），改动需同改
两侧。导入 `producer` 即注册 websearch 生成器。
"""