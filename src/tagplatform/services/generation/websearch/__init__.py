"""联网搜索生成（模式 C）子包：targets / prompts / parse / producer。

四个模块按数据流相邻：targets 遍历标签库解出所有 `dir_online` 落点
（按有无可用标签二分为分类/新词任务）；prompts 把片名、检索资料与
目录的候选词表拼成一段 user 消息；parse 把模型输出拆回两类候选；
producer 串起"检索 → 抽取 → ProducedTag"。prompts 与 parse 互为协议
（含伪 LLM 分流标志与候选行格式），改动需同改两侧。导入 `producer`
即注册 websearch 生成器。
"""