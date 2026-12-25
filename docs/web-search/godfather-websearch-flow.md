# The Godfather (1972) 联网搜索打标任务完整调用流程实录（function calling / tools，bocha 单工具）

> **任务**：以《教父 The Godfather》(1972) 为资产，在「获奖情况/荣誉」与「素材来源」两个目录上运行联网搜索打标 v7 流程——博查 web-search 以 OpenAI function calling tool 形态传给大模型，由模型自主决定检索时机与检索词。
> **运行时间**：2026-12-22 17:19（真实运行，全部报文来自当次捕获）。
> **本版口径**（2026-12-22 代码改动后重跑）：**供应商二选一**——`policy.search_provider="bocha"` 时 v7 只注册/只下发 `bocha_search` 单工具 schema，百度腿不再同时开放给模型；泛化值标签名**不带括号附注**（prompt 规则 + 解析侧确定性剥除双保险）。本次运行全程 **0 次百度调用**。
> **交付**：两目录共产出 8 条标签（获奖 7 条泛化值 + 素材来源 1 条固定值），标签名均为干净全称。
> **数据与密钥**：全文数据源为当次运行的捕获 JSON（13 次调用逐条录制的请求/响应报文，见 [captures/godfather-websearch-v7-capture.json](./captures/godfather-websearch-v7-capture.json)）；所有 Authorization 均已脱敏（`Bearer REDACTED`），超长资料行以 `……` 截断节选，全文见捕获 JSON。

## 1. 任务配置

### 1.1 资产

| 字段        | 值                                                                                                                                            |
| ----------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| asset_id    | movie_godfather                                                                                                                               |
| asset_type  | movie                                                                                                                                         |
| title       | 教父 The Godfather                                                                                                                            |
| duration_ms | 10500000（175 分钟）                                                                                                                          |
| summary     | 1972 年美国黑帮题材剧情片，弗朗西斯·福特·科波拉执导，马里奥·普佐与科波拉编剧，改编自普佐 1969 年同名小说，马龙·白兰度与阿尔·帕西诺主演。 |
| characters  | 维托·柯里昂（柯里昂家族首领）、迈克尔·柯里昂（幼子，继任家族首领）                                                                          |
| task_id     | t-godfather-v7-rerun                                                                                                                          |

### 1.2 标签库（内存库快照，4 目录 7 标签）

```text
属性类标签 (dir_static, L1)
└── 获奖情况/荣誉 (dir_online, L2, parent=属性类标签)      ← 本次目标目录① dir_award
    ├── tag_oscar  奥斯卡金像奖  val_generalized
    └── tag_globes 金球奖      val_generalized
内容类标签 (dir_static, L1)
└── 素材来源 (dir_online, L2, parent=内容类标签)            ← 本次目标目录② dir_source
    ├── tag_novel  小说改编  val_fixed
    ├── tag_orig   原创剧本  val_fixed
    ├── tag_adapt  改编      val_fixed
    ├── tag_script 剧本改编  val_fixed
    └── tag_sequel 翻拍      val_fixed
```

> 泛化值标签（val_generalized）的 tag_name 由模型按实际获奖名写全称（一条事实一条标签），**不带括号附注**；固定值标签（val_fixed）多项都有资料依据时逐项分别产出（同一标签只产出一条，2026-12-23 口径）。

### 1.3 运行配置

| 项                                     | 值                                                                                                                         |
| -------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| LLM endpoint                           | `https://st8tp3ajl0df3n8b8l8qu.apigateway-cn-beijing.volceapi.com/v1/chat/completions`（火山引擎 API 网关，OpenAI 兼容） |
| LLM model                              | qwen3.8-max                                                                                                                |
| temperature / stream / tool_choice     | 0.7 / true / "auto"                                                                                                        |
| tools                                  | **仅 bocha_search 一个 function schema**（`policy.search_provider="bocha"` 二选一口径；baidu_search 不下发）       |
| 搜索 provider                          | bocha（**单供应商**，百度腿不注册不下发）                                                                            |
| 站点白名单 TAGPLT_SEARCH_INCLUDE_SITES | baidu.com、baike.sogou.com、douban.com、1905.com、zh.wikipedia.org（producer 注入 include，模型不感知）                    |
| HTTP timeout                           | 15.0s                                                                                                                      |
| flow / prompt_version                  | websearch v7 / websearch-v7（MAX_TOOL_ROUNDS_V7=5）                                                                        |
| websearch_keyword_source               | custom（无定制检索词，7 条 query 全部由模型在 tool_calls 里自主生成）                                                      |
| allow_new_tags                         | true（允许产出泛化值标签实例）                                                                                             |

> **报文形态**：v7 走 OpenAI SDK 的 `tools` + `tool_choice="auto"`（经 extra_body 提升为 HTTP JSON 顶层字段），无 response_format、不设 max_tokens；`stream=true` 由客户端逐 chunk 累积。

## 2. 调用链总览

13 次外部调用（6 次 LLM + 7 次搜索，**全部 bocha，0 次百度**），总耗时 51781ms ≈ 51.8s。获奖目录先行（4 轮 LLM + 6 次搜索），素材来源目录随后（2 轮 LLM + 1 次搜索）：

```text
获奖情况/荣誉 (dir_award) — 资料池 26 条（去重后）
  轮1  seq1   LLM (4577ms)  ── finish=tool_calls ── 并行 2× bocha_search
         seq2   博查 web-search (672ms)   新命中 [1]-[8]
         seq3   博查 web-search (625ms)   新命中 [9]-[13]
  轮2  seq4   LLM (6046ms)  ── finish=tool_calls ── 并行 2× bocha_search
         seq5   博查 web-search (594ms)   新命中 [14]-[16]
         seq6   博查 web-search (625ms)   新命中 [17]-[22]
  轮3  seq7   LLM (7405ms)  ── finish=tool_calls ── 并行 2× bocha_search
         seq8   博查 web-search (641ms)   0 新命中（8 页全为重复 URL）
         seq9   博查 web-search (608ms)   新命中 [23]-[26]
  轮4  seq10  LLM (18203ms) ── finish=stop ── 交稿 7 标签

素材来源 (dir_source) — 资料池 6 条
  轮1  seq11  LLM (3421ms)  ── finish=tool_calls ── 1× bocha_search
         seq12  博查 web-search (608ms)  新命中 [1]-[6]
  轮2  seq13  LLM (3078ms)  ── finish=stop ── 交稿 1 标签
```

> 两个目录的资料编号 **相互独立**（各自从 [1] 重新起号）；同一目录内编号跨轮续号（去重后新命中接续编号），保证 reason 引用 [n] 在目录内全局唯一。轮 3 的 seq8 返回 8 页但**全是已见 URL** → role=tool 回执写「（本次检索无新命中）」。

### 时间线

| seq | 类型   | 目标                      | 耗时              |
| --- | ------ | ------------------------- | ----------------- |
| 1   | llm    | volceapi chat/completions | 4577ms            |
| 2   | search | bocha web-search          | 672ms             |
| 3   | search | bocha web-search          | 625ms             |
| 4   | llm    | volceapi chat/completions | 6046ms            |
| 5   | search | bocha web-search          | 594ms             |
| 6   | search | bocha web-search          | 625ms             |
| 7   | llm    | volceapi chat/completions | 7405ms            |
| 8   | search | bocha web-search          | 641ms             |
| 9   | search | bocha web-search          | 608ms             |
| 10  | llm    | volceapi chat/completions | 18203ms           |
| 11  | llm    | volceapi chat/completions | 3421ms            |
| 12  | search | bocha web-search          | 608ms             |
| 13  | llm    | volceapi chat/completions | 3078ms            |
|     |        | **合计**            | **51781ms** |

代码路径：[producer.py produce](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/producer.py:780) → [\_process_directory_v7](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/producer.py:1150)（逐目录循环，消费 `policy.search_provider`）→ [\_v7_tools](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/producer.py:529)（**按供应商单注册**）→ [\_v7_execute_tool](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/producer.py:568)（执行 tool_call）；工具 schema 定义在 [prompts.py](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/prompts.py:175)，初始 prompt 由 [build_websearch_agent_messages](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/prompts.py:250) 构造；标签名剥括号附注的解析兜底在 [parse.py](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/parse.py:148)（`strip_trailing_parenthetical`）。

## 3. 目录①「获奖情况/荣誉」轮 1 LLM（seq1）

producer 按目录清单装配初始消息（1 条 user 消息）与**单个**工具 schema，发起第 1 轮 LLM 调用。请求体顶层字段即 OpenAI function calling 形态：`tools`（仅 bocha_search）+ `tool_choice="auto"`，模型自主决定是否调用、检索词写什么。

**HTTP 请求报文**（4577 ms，usage: prompt 955 / completion 138）：

```json
POST https://st8tp3ajl0df3n8b8l8qu.apigateway-cn-beijing.volceapi.com/v1/chat/completions
Content-Type: application/json
Authorization: Bearer REDACTED

{
  "model": "qwen3.8-max",
  "messages": [
    {
      "role": "user",
      "content": "## 联网搜索智能体\n你是影视内容标签专家。你可以调用搜索工具核实资料，为指定标签\n目录产出标签。只依据检索到的资料产出，不得凭猜测编造，也不得为\n凑数硬凑。\n\n## 影片\n《教父 The Godfather》\n\n## 目标目录\n获奖情况/荣誉\n\n目录说明：影片获得的奖项与荣誉全称（含颁奖机构、届次/年份）\n\n## 目录标签清单\n- 标签：tag_oscar｜奥斯卡金像奖｜val_generalized｜影片获得的奥斯卡金像奖各奖项全称（含届次、奖项名）\n- 标签：tag_globes｜金球奖｜val_generalized｜影片获得的金球奖各奖项全称（含届次、奖项名）\n\n## 工具使用规则\na) 需要事实依据时调用搜索工具核实（如本片的获奖情况、来源渠道、\n主创名单等）；资料里没有依据的标签不要产出；\nb) 检索词贴合要核实的方向（如「片名+奖项名+获奖名单」），一次一个方向，最多 5 轮；\nc) 资料足够或没有可核实的方向时，停止调用工具，直接按输出格式交稿；交稿后再调用工具无效。\n\n## 归纳规则\na) 只依据检索资料，资料里没有依据时输出空数组，不要凭空编造；\nb) 一项事实一条标签，多项时逐条分别输出；\nc) 固定值标签：tag_id 取自清单，tag_name 写该标签的名称，整个目录最多输出一条固定值标签（互斥分类取最贴切的一个，不要多条并列）；\nd) 泛化值标签：tag_id 取自清单（表示类别），tag_name 写实际值全称，按该标签描述的要求写全（含届次、机构、奖项名等，如有）；tag_name 本身不要加括号附注（英文原名、片名、获奖人等写进 reason）；同一个 tag_id 可以输出多条；不能把泛化标签本身的名称当作 tag_name；\ne) reason 用一句话说明依据，并以 [n] 的形式引用支持该标签的资料编号，可引用多个；只写依据本身，不要把「修正思考」等推理过程写进 reason。\n\n## 输出格式\n只输出一个 JSON 对象：\n{\"tags\": [{\"tag_id\": \"标签清单里的 tag_id\", \"tag_name\": \"标签名称\", \"reason\": \"一句话依据，引用 [n]\"}]}\n没有可输出的标签用空数组。不要输出任何其他文字。"
    }
  ],
  "temperature": 0.7,
  "stream": true,
  "tools": [
    {
      "type": "function",
      "function": {
        "name": "bocha_search",
        "description": "博查联网搜索：按查询词检索中文网页，返回标题、摘要与链接。适合核实获奖名单、新闻报道、百科词条等公开资料。",
        "parameters": {
          "type": "object",
          "properties": {
            "query": { "type": "string", "description": "检索查询词（如：片名+奖项名+获奖名单）" },
            "max_results": { "type": "integer", "minimum": 1, "maximum": 10, "description": "返回条数（默认 6）" }
          },
          "required": ["query"]
        }
      }
    }
  ],
  "tool_choice": "auto"
}
```

> 注意归纳规则 d) 的新增约束：`tag_name 本身不要加括号附注（英文原名、片名、获奖人等写进 reason）`——这是本次改动的规则层一半；解析层兜底见 §5.1。

**HTTP 响应报文**（finish_reason="tool_calls"，模型自主发起 2 个并行检索）：

```json
{
  "choices": [
    {
      "message": {
        "content": "",
        "tool_calls": [
          {
            "id": "call_4fbde4b544224f36a0f32a0c",
            "type": "function",
            "function": {
              "name": "bocha_search",
              "arguments": "{\"max_results\": 8, \"query\": \"教父 The Godfather 第45届奥斯卡金像奖 获奖名单\"}"
            }
          },
          {
            "id": "call_1a06acee4fba40e9815d433f",
            "type": "function",
            "function": {
              "name": "bocha_search",
              "arguments": "{\"max_results\": 8, \"query\": \"教父 The Godfather 金球奖 获奖 1973 剧情类最佳影片\"}"
            }
          }
        ]
      },
      "finish_reason": "tool_calls"
    }
  ],
  "usage": { "prompt_tokens": 955, "completion_tokens": 138, "total_tokens": 1093 },
  "model": "qwen3.8-max"
}
```

模型首轮即拆两个方向：奥斯卡腿（获奖名单）+ 金球腿（剧情类最佳影片），并行 2 个 tool_calls。

## 4. 轮 1 工具执行（seq2 / seq3，博查 web-search）

producer 本地按注册表执行 `bocha_search`（**只此一家，无百度腿可走**）。query/max_results 来自模型 tool_calls；`include`（站点白名单，竖线串）由 producer 按 settings 补默认，模型不感知部署配置。

**HTTP 请求报文 seq2**（672 ms）：

```json
POST https://api.bocha.cn/v1/web-search
Content-Type: application/json
Authorization: Bearer REDACTED

{
  "query": "教父 The Godfather 第45届奥斯卡金像奖 获奖名单",
  "count": 8,
  "include": "baidu.com|baike.sogou.com|douban.com|1905.com|zh.wikipedia.org",
  "summary": true
}
```

**HTTP 响应报文 seq2**（`code 200`，8 页，节选前 2 条；完整 8 条见捕获 JSON）：

```json
{
  "code": 200,
  "log_id": "d44d1a40474e954a",
  "data": {
    "webPages": {
      "value": [
        {
          "name": "第45届奥斯卡金像奖 (1973)的获奖名单",
          "url": "https://movie.douban.com/awards/Oscar/45/nominees",
          "snippet": "奥斯卡奖 Oscar 最佳影片 Best Motion Picture of the Year 教父 The Godfather 艾伯特·S·拉迪 获奖 儿子离家时 Sounder 罗伯特·B·拉德尼…",
          "summary": "奥斯卡奖 Oscar 最佳影片 Best Motion Picture of the Year 教父 The Godfather 艾伯特·S·拉迪 获奖…（完整对照表，含最佳导演/男主角/改编剧本等全部奖项行）"
        },
        {
          "name": "教父 - 搜狗百科",
          "url": "http://baike.sogou.com/v55354.htm?fromTitle=%E6%95%99%E7%88%B6",
          "snippet": "《教父》(The Godfather)是由弗朗西斯·福特·科波拉执导…1973年,获第45届奥斯卡奖最佳电影…",
          "summary": "……该片改编自马里奥·普佐的同名小说……主要奖项 第45届奥斯卡金像奖 最佳影片、最佳男主角、最佳改编剧本……"
        }
      ]
    }
  }
}
```

seq3 同构（query「教父 The Godfather 金球奖 获奖 1973 剧情类最佳影片」，625 ms，8 页）。两轮新命中合并去重：seq2 全新 8 条（编号 [1]-[8]）、seq3 新 5 条（[9]-[13]，另 3 条与首轮重复被去重）。

**role=tool 回填**（producer 把命中渲染成资料行，回填进消息序列，供下一轮 LLM 使用；节选）：

```json
[
  { "role": "assistant", "content": "", "tool_calls": [ /* 上轮 2 个调用原样 */ ] },
  {
    "role": "tool",
    "tool_call_id": "call_4fbde4b544224f36a0f32a0c",
    "content": "- [1] 第45届奥斯卡金像奖 (1973)的获奖名单｜奥斯卡奖 Oscar 最佳影片 Best Motion Picture of the Year 教父 The Godfather 艾伯特·S·拉迪 获奖……（8 条资料行 [1]-[8]）（https://movie.douban.com/awards/Oscar/45/nominees）"
  },
  {
    "role": "tool",
    "tool_call_id": "call_1a06acee4fba40e9815d433f",
    "content": "- [9] God father｜《教父》是由弗朗西斯·福特·科波拉执导,马龙·白兰度、阿尔·帕西诺等主演的黑帮电影……1973年这部电影获得了第45届奥斯卡奖最佳电影、最佳男主角、最佳改编剧本三项奖项……（5 条资料行 [9]-[13]）"
  }
]
```

> 资料行格式 `- [n] 标题｜摘要（url）`，编号在目录内**全局递增、跨轮续号**——第二轮的新命中接着 [13] 往后排。

## 5. 轮 2-3 LLM + 工具执行（seq4-seq9）

**轮 2（seq4）**：消息序列 = 初始 user + assistant(tool_calls) + 2×role=tool（4 条消息），usage: prompt 6305 / completion 269。模型继续拆两个方向补证据：

```json
"tool_calls": [
  { "id": "call_b6ff3e8dc3fd4f6ca47044e8", "type": "function", "function": {
      "name": "bocha_search",
      "arguments": "{\"max_results\": 8, \"query\": \"第45届奥斯卡金像奖 教父 最佳改编剧本 马里奥·普佐 科波拉 获奖 最佳男主角 马龙·白兰度\"}" } },
  { "id": "call_e56b858b715b448594ed2ca0", "type": "function", "function": {
      "name": "bocha_search",
      "arguments": "{\"max_results\": 8, \"query\": \"第30届金球奖 教父 获奖 最佳剧情片 最佳导演 最佳编剧 最佳原创配乐\"}" } }
]
```

seq5/seq6（博查，594/625 ms，各 8 页）→ 新命中 [14]-[16]、[17]-[22]（去重后）。

**轮 3（seq7）**：消息序列 7 条，usage: prompt 10251 / completion 422。模型再查金球细分项：

```json
"tool_calls": [
  { "id": "call_f5e67e401f51474f8af368c0", "type": "function", "function": {
      "name": "bocha_search",
      "arguments": "{\"max_results\": 8, \"query\": \"1973年第30届金球奖获奖名单 教父 最佳原创配乐 尼诺·罗塔 马龙·白兰度 最佳剧情类男主角\"}" } },
  { "id": "call_9fbf2b03007c4992aa5bd1f9", "type": "function", "function": {
      "name": "bocha_search",
      "arguments": "{\"max_results\": 8, \"query\": \"教父 1972 获奖记录 奥斯卡 11项提名 3项获奖 最佳影片 最佳男主角 最佳改编剧本\"}" } }
]
```

- seq8（博查，641 ms，8 页）→ **0 新命中**（返回的 8 页 URL 全部已见，如第30届金球奖 1905.com 页、搜狗百科教父页）→ 回执：

```json
{ "role": "tool", "tool_call_id": "call_f5e67e401f51474f8af368c0", "content": "（本次检索无新命中）" }
```

- seq9（博查，608 ms，8 页）→ 新命中 [23]-[26]（教父三部曲、科波拉词条、Francis Ford Coppola 豆瓣帖）。

## 5.1 轮 4 交稿（seq10，finish=stop）

消息序列 10 条（初始 user + 3×[assistant + 2×tool]），usage: prompt 12305 / completion 1340（reasoning_tokens 821）。模型判断证据足够，停止调工具，直接按输出格式交稿：

```json
{
  "choices": [
    {
      "message": {
        "role": "assistant",
        "content": "{\"tags\": [{\"tag_id\": \"tag_oscar\", \"tag_name\": \"第45届奥斯卡金像奖最佳影片奖\", \"reason\": \"1973年第45届奥斯卡金像奖最佳影片由《教父》（The Godfather，制片人艾伯特·S·拉迪）获得[1][2]。\"}, {\"tag_id\": \"tag_oscar\", \"tag_name\": \"第45届奥斯卡金像奖最佳男主角奖\", \"reason\": \"第45届奥斯卡金像奖最佳男主角由马龙·白兰度凭《教父》（The Godfather）获得[1][4]。\"}, {\"tag_id\": \"tag_oscar\", \"tag_name\": \"第45届奥斯卡金像奖最佳改编剧本奖\", \"reason\": \"《教父》（The Godfather）在1973年第45届奥斯卡金像奖中赢得最佳改编剧本奖，编剧为马里奥·普佐与弗朗西斯·福特·科波拉[2][15]。\"}, {\"tag_id\": \"tag_globes\", \"tag_name\": \"第30届美国电影电视金球奖最佳剧情片奖\", \"reason\": \"1973年1月28日举办的第30届美国电影电视金球奖电影类最佳剧情片由《教父》（The Godfather）获得[9][10]。\"}, {\"tag_id\": \"tag_globes\", \"tag_name\": \"第30届美国电影电视金球奖最佳导演奖\", \"reason\": \"第30届美国电影电视金球奖电影类最佳导演由弗朗西斯·福特·科波拉凭《教父》（The Godfather）获得[10][26]。\"}, {\"tag_id\": \"tag_globes\", \"tag_name\": \"第30届美国电影电视金球奖最佳编剧奖\", \"reason\": \"第30届美国电影电视金球奖电影类最佳编剧奖由《教父》（The Godfather）获得[10][26]。\"}, {\"tag_id\": \"tag_globes\", \"tag_name\": \"第30届美国电影电视金球奖最佳剧情片男主角奖\", \"reason\": \"第30届美国电影电视金球奖电影类最佳剧情片男主角由马龙·白兰度凭《教父》（The Godfather）获得[10]。\"}]}"
      },
      "finish_reason": "stop"
    }
  ],
  "usage": { "prompt_tokens": 12305, "completion_tokens": 1340, "total_tokens": 13645 },
  "model": "qwen3.8-max"
}
```

注意：模型这次交稿的 tag_name **本身已是干净全称**（`第45届奥斯卡金像奖最佳影片奖`）——英文原名/片名/获奖人都只出现在 reason 里，规则层 d) 生效。解析侧 `strip_trailing_parenthetical` 兜底在位（若模型偶尔照写附注也会被剥掉），本次无需出手。

### 交稿解析（parse_websearch_summary）

producer 用 `parse_websearch_summary` 逐条校验交稿 JSON（tags_by_id 词表 + hit_count=26）：

| 步骤                                                           | 结果               |
| -------------------------------------------------------------- | ------------------ |
| 1. 格式（tag_id/tag_name/reason 非空）                         | 7/7 通过           |
| 2. tag_id 在目录标签清单                                       | 7/7 通过           |
| 3. 泛化值名称（剥尾部括号附注→非空/长度/占位词/不等于泛化名） | 7/7 通过（无需剥） |
| 4. 引用编号落在 1..26                                          | 7/7 通过           |
| 5. 去重（泛化值按归一名）                                      | 7/7 通过           |

`parse_dropped=0`（零丢弃）、`parse_retried=False`（一次过）。

## 6. 目录②「素材来源」轮 1（seq11-seq12）

**seq11 初始 LLM**（3421 ms，usage: prompt 976 / completion 119）：同构的单 user 消息（目录说明与标签清单换成素材来源的 5 个固定值标签），tools 仍是 bocha_search 单 schema。模型发起 1 个检索：

```json
"tool_calls": [
  { "id": "call_92e6177153bc462ca366dcd8", "type": "function", "function": {
      "name": "bocha_search",
      "arguments": "{\"max_results\": 6, \"query\": \"教父 The Godfather 1972 改编自 马里奥·普佐 同名小说 编剧\"}" } }
]
```

**seq12 博查请求**（608 ms）：

```json
POST https://api.bocha.cn/v1/web-search
Authorization: Bearer REDACTED

{
  "query": "教父 The Godfather 1972 改编自 马里奥·普佐 同名小说 编剧",
  "count": 6,
  "include": "baidu.com|baike.sogou.com|douban.com|1905.com|zh.wikipedia.org",
  "summary": true
}
```

返回 6 页（搜狗百科教父词条、豆瓣影评笔记等）。role=tool 回填 [1]-[6] 资料行（[1] 搜狗百科词条摘要含「该片改编自马里奥·普佐的同名小说……主要奖项 第45届奥斯卡金像奖 最佳影片、最佳男主角、最佳改编剧本」）。

## 7. 目录②轮 2 交稿（seq13，finish=stop）

消息序列 3 条（初始 user + assistant(tool_calls) + 1×role=tool），usage: prompt 3443 / completion 100。交稿：

```json
{
  "choices": [
    {
      "message": {
        "role": "assistant",
        "content": "{\"tags\": [{\"tag_id\": \"tag_novel\", \"tag_name\": \"小说改编\", \"reason\": \"该片改编自马里奥·普佐的同名小说《教父》，由马里奥·普佐与弗朗西斯·福特·科波拉共同担任编剧 [1][2]\"}]}"
      },
      "finish_reason": "stop"
    }
  ],
  "usage": { "prompt_tokens": 3443, "completion_tokens": 100, "total_tokens": 3543 }
}
```

固定值标签互斥分类：5 个候选里模型只取最贴切的「小说改编」一条（库内名称原样作 tag_name）。解析 1/1 全通过，`parse_dropped=0`。

## 8. 产出与证据

### 8.1 产出标签（8 条）

| # | 目录          | tag_id     | tag_name（干净全称）                       | 类型            | reason 引用 |
| - | ------------- | ---------- | ------------------------------------------ | --------------- | ----------- |
| 1 | 获奖情况/荣誉 | tag_oscar  | 第45届奥斯卡金像奖最佳影片奖               | val_generalized | [1][2]      |
| 2 | 获奖情况/荣誉 | tag_oscar  | 第45届奥斯卡金像奖最佳男主角奖             | val_generalized | [1][4]      |
| 3 | 获奖情况/荣誉 | tag_oscar  | 第45届奥斯卡金像奖最佳改编剧本奖           | val_generalized | [2][15]     |
| 4 | 获奖情况/荣誉 | tag_globes | 第30届美国电影电视金球奖最佳剧情片奖       | val_generalized | [9][10]     |
| 5 | 获奖情况/荣誉 | tag_globes | 第30届美国电影电视金球奖最佳导演奖         | val_generalized | [10][26]    |
| 6 | 获奖情况/荣誉 | tag_globes | 第30届美国电影电视金球奖最佳编剧奖         | val_generalized | [10][26]    |
| 7 | 获奖情况/荣誉 | tag_globes | 第30届美国电影电视金球奖最佳剧情片男主角奖 | val_generalized | [10]        |
| 8 | 素材来源      | tag_novel  | 小说改编                                   | val_fixed       | [1][2]      |

> 全部 8 条 `origin="catalog"`（tag_id 命中库内清单，无库外新词）。标签名均为**不带括号附注的干净全称**——对比上一版双工具运行里 8 条获奖标签全部带「（Best Motion Picture of the Year，《教父》，制片人艾伯特·S·拉迪）」类附注。

### 8.2 证据卡（每条标签引用的资料 → url + 摘要节选）

| 标签                             | 证据（编号 → url）                                                                           |
| -------------------------------- | --------------------------------------------------------------------------------------------- |
| 第45届奥斯卡金像奖最佳影片奖     | [1] movie.douban.com/awards/Oscar/45/nominees；[2] baike.sogou.com/v55354.htm（教父词条）     |
| 第45届奥斯卡金像奖最佳男主角奖   | [1] 同上；[4] baike.sogou.com/baike/fullLemma.jsp?lid=12449154                                |
| 第45届奥斯卡金像奖最佳改编剧本奖 | [2] baike.sogou.com/v55354.htm；[15] movie.douban.com/review/1171321/                         |
| 第30届…金球奖最佳剧情片奖       | [9] baike.sogou.com/v12449154.htm；[10] 1905.com/mdb/film/festival/page?festivalfieldid=18767 |
| 第30届…金球奖最佳导演奖         | [10] 同上；[26] m.douban.com/group/topic/14016089/（Coppola 词条）                            |
| 第30届…金球奖最佳编剧奖         | [10] 同上；[26] 同上                                                                          |
| 第30届…金球奖最佳剧情片男主角奖 | [10] 1905.com 金球奖页                                                                        |
| 小说改编                         | [1] baike.sogou.com/v55354.htm；[2] douban.com/note/86248198/                                 |

证据卡 description 形如「《教父 The Godfather》— 奥斯卡奖 Oscar 最佳影片 Best Motion Picture of the Year 教父 The Godfather 艾伯特·S·拉迪 获奖……」（资料行 [n] 的前 300 字）。

## 9. 审计与漏斗

`audit_out`（producer 全程留痕）关键字段：

```json
{
  "flow": "v7",
  "prompt_version": "websearch-v7",
  "directories": [
    {
      "dir_name": "获奖情况/荣誉",
      "task_type": "summary",
      "queries": [ /* 6 条模型自主检索词，见 §3-5 */ ],
      "tool_rounds": [ /* 6 轮：tool=bocha_search, query, hit_count, new_hit_count */ ],
      "tool_round_count": 6,
      "hit_count": 26,
      "tags_raw_count": 7,
      "parse_dropped": 0,
      "tag_count": 7
    },
    {
      "dir_name": "素材来源",
      "queries": [ /* 1 条 */ ],
      "tool_round_count": 1,
      "hit_count": 6,
      "tags_raw_count": 1,
      "parse_dropped": 0,
      "tag_count": 1
    }
  ]
}
```

> `tool_rounds` 每轮记 `tool`/`query`/`hit_count`/`new_hit_count`（new=0 的轮次即 8 页全为重复 URL 的轮次，如 seq8）；`forced_finalize` / `parse_retried` 均未触发（4 轮内自然交稿、一次解析通过）。

## 10. Token 与耗时汇总

| 轮次             | seq | prompt          | completion     | 耗时              |
| ---------------- | --- | --------------- | -------------- | ----------------- |
| 获奖 轮1         | 1   | 955             | 138            | 4577ms            |
| 获奖 轮2         | 4   | 6305            | 269            | 6046ms            |
| 获奖 轮3         | 7   | 10251           | 422            | 7405ms            |
| 获奖 轮4（交稿） | 10  | 12305           | 1340           | 18203ms           |
| 素材 轮1         | 11  | 976             | 119            | 3421ms            |
| 素材 轮2（交稿） | 13  | 3443            | 100            | 3078ms            |
| **合计**   |     | **34235** | **2388** | **51781ms** |

> prompt_tokens 随轮次递增（955→12305）：每轮 role=tool 资料行（数千字）累积进上下文；交稿轮 completion 最大（1340，含 821 reasoning tokens 的推理 + 947 字 JSON）。

## 11. 与上一版（双工具）运行的差异

| 维度         | 上一版（2026-12-22 15:57）                 | 本版（2026-12-22 17:19）                                        |
| ------------ | ------------------------------------------ | --------------------------------------------------------------- |
| 下发工具     | bocha_search + baidu_search 两个 schema    | **仅 bocha_search 一个**（policy.search_provider 二选一） |
| 实际搜索调用 | 博查 3 次 + 百度千帆 3 次（模型混用两家）  | **博查 7 次，百度 0 次**                                  |
| LLM 调用     | 5 次                                       | 6 次                                                            |
| 泛化值标签名 | 8 条全部带括号附注（英文原名/片名/获奖人） | 7 条全部干净全称（规则 d) + 解析兜底双保险）                    |
| 产出         | 9 条（获奖 8 + 素材 1）                    | 8 条（获奖 7 + 素材 1）                                         |
| 总耗时       | 47.2s                                      | 51.8s                                                           |

产出少一条的原因：上一版混用两家工具多拉回一份金球奖原创配乐相关资料，凑出了第 8 条获奖标签；本版单工具下模型检索到的金球奖资料只覆盖 4 个细分项（最佳剧情片/导演/编剧/剧情片男主角），按「资料里没有依据的标签不要产出」的口径只交了有 [n] 证据支撑的 7 条——口径一致性的正确表现而非漏检缺陷。

## 12. 复跑方式

捕获脚本（桌面 `_godfather_v7_rerun.py`）：内存标签库 + `.env` 真实配置（火山网关 qwen3.8-max + 博查 key），`policy=GenerationPolicy(websearch_flow="v7", search_provider="bocha")`；LLM 报文经 `OpenAIClient._build_transport` 包装捕获，搜索报文经 `WebSearchProducer(search_transport=...)` 原生注入捕获。换供应商复跑：`search_provider="baidu"` 即单发 baidu_search schema（需 `TAGPLT_BAIDU_SEARCH_API_KEY`）。
