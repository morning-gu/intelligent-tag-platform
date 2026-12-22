# The Godfather (1972) 联网搜索打标任务完整调用流程实录（function calling / tools）

> **任务**：对《教父 The Godfather》(1972) 执行一次完整真实的联网搜索打标任务（function calling 智能体流）
> **运行时间**：总耗时 10.64 秒（真实 LLM + 真实博查/百度搜索）
> **交付说明**：博查/百度搜索以 OpenAI function calling 的 **tools** 传给模型，**检索时机与检索词完全由模型自主决定**。共 2 轮 LLM 调用——第 1 轮模型自主**并行**发起 2 个工具调用（博查 + 百度各一），producer 本地执行搜索并以 `role=tool` 消息回填命中资料，第 2 轮模型基于 12 条命中资料交稿，产出 1 条标签。
> **数据与密钥**：所有报文均为真实捕获（Authorization 头已脱敏）；本任务使用内存库，不写任何业务库表。

---

## 1. 任务配置

### 1.1 资产内容（Content）

| 字段        | 值                                                                                                                                            |
| ----------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| asset_id    | `movie_godfather`                                                                                                                           |
| asset_type  | `movie`                                                                                                                                     |
| title       | 教父 The Godfather                                                                                                                            |
| duration_ms | 10500000（175 分钟）                                                                                                                          |
| summary     | 1972 年美国黑帮题材剧情片，弗朗西斯·福特·科波拉执导，马里奥·普佐与科波拉编剧，改编自普佐 1969 年同名小说，马龙·白兰度与阿尔·帕西诺主演。 |
| characters  | 维托·柯里昂（家族首领）、迈克尔·柯里昂（幼子，继任家族首领）                                                                                |

### 1.2 标签库（内存 SQLite，4 目录 + 5 标签）

```
属性类标签 (dir_static)
└── 获奖情况/荣誉 (dir_online)          ← 目录下无标签
内容类标签 (dir_static)
└── 素材来源 (dir_online)               ← 5 个固定值标签
    ├── tag_novel  小说改编   val_fixed  改编自既有小说
    ├── tag_orig   原创剧本   val_fixed  原创剧本
    ├── tag_adapt  改编       val_fixed  改编自既有作品
    ├── tag_script 剧本改编   val_fixed  改编自既有剧本或文学作品
    └── tag_sequel 翻拍       val_fixed  翻拍自既有影片
```

只有 `dir_online` 目录参与联网搜索（[targets.py resolve_targets](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/targets.py:109)）：本轮目标目录 2 个。

### 1.3 策略与设置（生效值快照）

| 配置                         | 值                                                                                                                                  | 来源                                                                                                            |
| ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| `websearch_flow`           | **v7**（function calling 智能体）                                                                                             | [GenerationPolicy](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/base.py) |
| `websearch_keyword_source` | custom（检索词由模型在 tool_calls 里自主生成）                                                                                      | policy 默认                                                                                                     |
| `search_provider`          | bocha                                                                                                                               | policy 默认                                                                                                     |
| `llm_model`                | qwen3.8-max                                                                                                                         | `TAGPLT_LLM_MODEL`                                                                                            |
| LLM 端点                     | `https://st8tp3ajl0df3n8b8l8qu.apigateway-cn-beijing.volceapi.com/v1`（火山引擎 API 网关，OpenAI 兼容，支持 tools + tool_choice） | `OPENAI_BASE_URL`                                                                                             |
| `llm_temperature`          | 0.7                                                                                                                                 | settings 默认                                                                                                   |
| `search_include_sites`     | baidu.com,baike.sogou.com,douban.com,1905.com,zh.wikipedia.org                                                                      | `TAGPLT_SEARCH_INCLUDE_SITES`                                                                                 |
| `http_timeout`             | 15s                                                                                                                                 | settings 默认                                                                                                   |

> 运行前对该网关做过 function calling 探测：`qwen3.8-max`、`deepseek-v4-pro`、`glm-5.3` 均返回 200 且 `finish_reason="tool_calls"`（返回含真实 query 的工具调用）；`kimi-k3` 因拒绝 `temperature=0.7`（只允许 1）排除。

---

## 2. 智能体调用链与真实时间线

```
producer.produce(spec, llm, embedder)                    producer.py:780
  ├─ _client(settings, llm, flow="v7")                   producer.py:340   v7 → 换装 FC 客户端
  │    tools = [bocha_search, baidu_search schema]（prompts.py:175/201）
  │    tool_choice = "auto"，无 response_format（FC 语义）
  └─ for target in targets:
       └─ _process_directory_v7(...)                     producer.py:1150  智能体循环（≤ MAX_TOOL_ROUNDS_V7=5 轮）
            ├─ 获奖情况/荣誉：目录下没有标签 → 前置跳过（零网络调用）
            └─ 素材来源：
                 ├─ 轮 1 LLM：messages=[user 初始 prompt]
                 │    响应 finish_reason=tool_calls → 模型自主生成 2 个并行 tool_call
                 ├─ _v7_execute_tool(...)                producer.py:529   producer 本地执行两个工具
                 │    ├─ bocha_search → POST https://api.bocha.cn/v1/web-search          6 命中 [1]-[6]
                 │    └─ baidu_search → POST https://qianfan.baidubce.com/v2/ai_search/web_search  6 命中 [7]-[12]
                 ├─ 命中资料行以 role=tool 消息回填（编号跨工具续号：[1]-[6] 博查，[7]-[12] 百度）
                 └─ 轮 2 LLM：messages=[user, assistant(tool_calls), tool, tool]
                      响应 finish_reason=stop → 解析 JSON 产出标签
```

时间线（捕获的真实调用序列）：

| # | 类型      | 目标                                                                 | 耗时    | 结果                                |
| - | --------- | -------------------------------------------------------------------- | ------- | ----------------------------------- |
| 1 | HTTP POST | `…volceapi.com/v1/chat/completions`（火山网关）                   | 4169 ms | finish=tool_calls，2 个并行工具调用 |
| 2 | HTTP POST | `https://api.bocha.cn/v1/web-search`（博查）                       | 744 ms  | 200，6 命中（[1]-[6]）              |
| 3 | HTTP POST | `https://qianfan.baidubce.com/v2/ai_search/web_search`（百度千帆） | 1278 ms | 200，6 命中（[7]-[12]）             |
| 4 | HTTP POST | `…volceapi.com/v1/chat/completions`（火山网关）                   | 3408 ms | finish=stop，交稿（产出 1 条标签）  |

「获奖情况/荣誉」目录前置跳过（目录下没有标签，零网络调用）；全任务网络调用共 4 次（2 轮 LLM + 2 次搜索），总耗时 10638 ms。

## 3. 调用①（轮 1 LLM）：模型自主决定检索

`build_websearch_agent_messages`（[prompts.py:250](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/prompts.py:250)）拼装初始 prompt（982 字符：影片信息 + 目录标签清单 + 工具使用规则 + 归纳规则 + 输出格式）。FC 客户端 `_call`（[client.py:303](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/capabilities/llm/client.py:303)）带 `tools`+`tool_choice="auto"` 且**不带 `response_format`**（json_object 会把端点锁进纯 JSON 输出，与工具调用轮互斥）。

**HTTP 请求报文**（4169 ms，OpenAI 兼容 `/chat/completions`）：

```json
POST https://st8tp3ajl0df3n8b8l8qu.apigateway-cn-beijing.volceapi.com/v1/chat/completions
Content-Type: application/json
Authorization: Bearer ***REDACTED(36 chars)

{
  "model": "qwen3.8-max",
  "temperature": 0.7,
  "stream": true,
  "tool_choice": "auto",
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
    },
    {
      "type": "function",
      "function": {
        "name": "baidu_search",
        "description": "百度联网搜索：按查询词检索网页，返回标题、正文摘要与链接。",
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
  "messages": [
    {
      "role": "user",
      "content": "## 联网搜索智能体\n你是影视内容标签专家。你可以调用搜索工具核实资料，为指定标签\n目录产出标签。只依据检索到的资料产出，不得凭猜测编造，也不得为\n凑数硬凑。\n\n## 影片\n《教父 The Godfather》\n\n## 目标目录\n素材来源\n\n目录说明：影片素材来源与改编类型（小说改编、原创剧本、翻拍等）\n\n## 目录标签清单\n- 标签：tag_novel｜小说改编｜val_fixed｜改编自既有小说\n- 标签：tag_orig｜原创剧本｜val_fixed｜原创剧本\n- 标签：tag_adapt｜改编｜val_fixed｜改编自既有作品\n- 标签：tag_script｜剧本改编｜val_fixed｜改编自既有剧本或文学作品\n- 标签：tag_sequel｜翻拍｜val_fixed｜翻拍自既有影片\n\n## 工具使用规则\na) 需要事实依据时调用搜索工具核实（如本片的获奖情况、来源渠道、\n主创名单等）；资料里没有依据的标签不要产出；\nb) 检索词贴合要核实的方向（如「片名+奖项名+获奖名单」），一次一个方向，最多 5 轮；\nc) 资料足够或没有可核实的方向时，停止调用工具，直接按输出格式交稿；交稿后再调用工具无效。\n\n## 归纳规则\na) 只依据检索资料，资料里没有依据时输出空数组，不要凭空编造；\nb) 一项事实一条标签，多项时逐条分别输出；\nc) 固定值标签：tag_id 取自清单，tag_name 写该标签的名称，整个目录最多输出一条固定值标签（互斥分类取最贴切的一个，不要多条并列）；\nd) 泛化值标签：tag_id 取自清单（表示类别），tag_name 写实际值全称，按该标签描述的要求写全（含届次、机构、奖项名等，如有）；同一个 tag_id 可以输出多条；不能把泛化标签本身的名称当作 tag_name；\ne) reason 用一句话说明依据，并以 [n] 的形式引用支持该标签的资料编号，可引用多个；只写依据本身，不要把「修正思考」等推理过程写进 reason。\n\n## 输出格式\n只输出一个 JSON 对象：\n{\"tags\": [{\"tag_id\": \"标签清单里的 tag_id\", \"tag_name\": \"标签名称\", \"reason\": \"一句话依据，引用 [n]\"}]}\n没有可输出的标签用空数组。不要输出任何其他文字。"
    }
  ]
}
```

> 报文口径：`tools`/`tool_choice` 经 extra_body 顶层合并（OpenAI SDK 把 extra_body 键提升为 HTTP JSON 顶层字段），故在 HTTP JSON 顶层；`stream=true` + 客户端逐 chunk 累积（`_drain_stream`）。

**HTTP 响应报文**（200，finish_reason=tool_calls，SSE 累积后）：

```json
{
  "model": "qwen3.8-max",
  "choices": [
    {
      "finish_reason": "tool_calls",
      "message": {
        "role": "assistant",
        "content": "",
        "tool_calls": [
          {
            "id": "call_58e5173f6ac4410a9b191701",
            "type": "function",
            "function": {
              "name": "bocha_search",
              "arguments": "{\"max_results\": 6, \"query\": \"教父 The Godfather 1972 改编自 马里奥·普佐 同名小说\"}"
            }
          },
          {
            "id": "call_73b3249d23984231b99cb20b",
            "type": "function",
            "function": {
              "name": "baidu_search",
              "arguments": "{\"max_results\": 6, \"query\": \"教父 电影 改编自 小说 马里奥·普佐 剧本\"}"
            }
          }
        ]
      }
    }
  ],
  "usage": { "prompt_tokens": 1077, "completion_tokens": 134, "total_tokens": 1211, "completion_tokens_details": { "reasoning_tokens": 20 } }
}
```

关键观察：

- **检索时机与检索词完全由模型自主决定**——初始 prompt 里没有任何检索词，两条 query 都是模型根据「目录说明 + 标签清单」自行拟定的；
- 模型一次**并行**发起了 2 个 tool_call（OpenAI 并行函数调用）：博查、百度两个工具各一条，而不是串行等待；
- `finish_reason="tool_calls"`（而非 stop）触发 producer 的工具执行回填循环（[\_process_directory_v7](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/producer.py:1150)）。

## 4. 调用②（工具执行 1）：博查 web-search

producer 收到 tool_calls 后本地执行工具（[\_v7_execute_tool](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/producer.py:529)），按 arguments 直接调用博查 Web Search（工具 schema 只对应 web-search 端点）。

**HTTP 请求报文**（744 ms）：

```json
POST https://api.bocha.cn/v1/web-search
Authorization: Bearer ***REDACTED(35 chars)
Content-Type: application/json

{
  "query": "教父 The Godfather 1972 改编自 马里奥·普佐 同名小说",
  "count": 6,
  "include": "baidu.com|baike.sogou.com|douban.com|1905.com|zh.wikipedia.org",
  "summary": true
}
```

> `query`/`count` 来自模型 arguments 原样传入；`include` 站点限定仍由 `TAGPLT_SEARCH_INCLUDE_SITES` 注入。

**HTTP 响应报文**（HTTP 200，code=200，`data.webPages.value` 6 条，节选）：

```json
{
  "code": 200,
  "log_id": "f040780f4b596e1b",
  "data": {
    "_type": "SearchResponse",
    "queryContext": { "originalQuery": "教父 The Godfather 1972 改编自 马里奥·普佐 同名小说" },
    "webPages": {
      "totalEstimatedMatches": 10000000,
      "value": [
        {
          "name": "教父 - 搜狗百科",
          "url": "http://baike.sogou.com/v55354.htm?fromTitle=%E6%95%99%E7%88%B6",
          "summary": "《教父》(The Godfather)是由弗朗西斯·福特·科波拉执导,马里奥·普佐、弗朗西斯·福特·科波拉担任编剧…该片改编自马里奥·普佐的同名小说…",
          "siteName": "搜狗百科"
        },
        { "name": "教父", "url": "https://www.douban.com/note/86248198/", "…": "…" },
        { "name": "教父", "url": "https://baike.sogou.com/lemma/ShowInnerLink.htm?lemmaId=55354", "…": "…" },
        { "name": "1972年弗朗西斯·福特·科波拉执导的电影", "url": "https://baike.sogou.com/m/fullLemma?lid=55354", "…": "…" },
        { "name": "教父(1972年弗朗西斯·福特·科波拉执导的电影) - 搜狗百科", "url": "http://baike.sogou.com/v55354.htm?fromTitle=%E3%80%8A%E6%95%99%E7%88%B6%E3%80%8B", "…": "…" },
        { "name": "教父-电影网", "url": "https://www.1905.com/mdb/film/47590/", "…": "…" }
      ]
    }
  }
}
```

6 条命中编号 **[1]-[6]**，序列化为资料行（`标题｜摘要（URL）`）填入 tool 消息（全文 3768 字符见捕获 JSON）。

## 5. 调用③（工具执行 2）：百度千帆 web_search

第二个 tool_call 执行百度搜索工具（[baidu_search.py](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/capabilities/tools/baidu_search.py)），请求体为千帆 AI Search 的 messages 格式（与博查的扁平参数格式不同）：

**HTTP 请求报文**（1278 ms）：

```json
POST https://qianfan.baidubce.com/v2/ai_search/web_search
Authorization: Bearer ***REDACTED(75 chars)
Content-Type: application/json

{
  "messages": [
    { "content": "教父 电影 改编自 小说 马里奥·普佐 剧本", "role": "user" }
  ],
  "search_source": "baidu_search_v2",
  "edition": "standard",
  "resource_type_filter": [
    { "type": "web", "top_k": 6 }
  ],
  "search_filter": {
    "match": {
      "site": ["baidu.com", "baike.sogou.com", "douban.com", "1905.com", "zh.wikipedia.org"]
    }
  }
}
```

> `top_k` 来自模型 arguments 的 `max_results=6`；`search_filter.match.site` 站点白名单同样来自 `TAGPLT_SEARCH_INCLUDE_SITES`。

**HTTP 响应报文**（HTTP 200，`references` 6 条，节选）：

```json
{
  "request_id": "dec32235-a52a-4281-9b8c-9234d0695f88",
  "references": [
    {
      "title": "文艺品评|黑帮题材经典电影《教父》全维度信息解析",
      "url": "https://baijiahao.baidu.com/s?id=1844225449839308886&wfr=spider&for=pc",
      "content": "一、改编来源:从小说到影像的 \"去芜存菁\" 《教父》改编自美国作家马里奥・普佐(Mario Puzo)的同名小说《教父》(The Godfather),该小说于 1969 年出版,上市后迅速登上《纽约时报》畅销书榜榜首,全球销量超 2000 万册。…普佐本人参与了电影剧本的创作,与科波拉共同打磨台词与情节…",
      "type": "web",
      "website": "baijiahao.baidu.com"
    },
    { "title": "一部通俗小说,是如何变成影史上的不朽杰作的?", "url": "https://baijiahao.baidu.com/s?id=1734619875221296262&wfr=spider&for=pc", "…": "…" },
    { "title": "《教父》是怎样拍成的?", "url": "http://baijiahao.baidu.com/s?id=1652161031396178885&wfr=spider&for=pc", "…": "…" },
    { "title": "1970年代好莱坞有个怪事,票房毒药和跑龙套的凑一块拍黑帮片,最后竟成了影史第一", "url": "https://baijiahao.baidu.com/s?id=1865815651461827321&wfr=spider&for=pc", "…": "…" },
    { "title": "《教父》有多严谨?从混混到boss都能找到原型,怪不得能成为经典", "url": "https://baijiahao.baidu.com/s?id=1671517957051732268&wfr=spider&for=pc", "…": "…" },
    { "title": "80万人打出9.3!封神50年的《教父》,被300多部电影\"抄袭\"", "url": "https://baijiahao.baidu.com/s?id=1728243728270560386&wfr=spider&for=pc", "…": "…" }
  ]
}
```

6 条命中编号 **[7]-[12]**（跨工具续号，不与博查的 [1]-[6] 重复），序列化为资料行填入第二条 tool 消息（全文 2812 字符见捕获 JSON）。两个搜索工具（博查、百度）在本轮均被模型真实调用。

## 6. 调用④（轮 2 LLM）：工具结果回填与交稿

producer 把第 1 轮的 assistant 消息（含 tool_calls）与两条工具结果以 `role=tool` 消息追加进消息数组，发起第 2 轮调用（[\_process_directory_v7](/C:/Users/admin/Desktop/intelligent-tag-platform/src/tagplatform/services/generation/websearch/producer.py:1150)）。每条 tool 消息通过 `tool_call_id` 与对应 tool_call 关联——这是 OpenAI function calling 协议的标准回填形态：

**HTTP 请求报文**（3408 ms，messages 为 4 条消息数组）：

```json
POST https://st8tp3ajl0df3n8b8l8qu.apigateway-cn-beijing.volceapi.com/v1/chat/completions
Content-Type: application/json
Authorization: Bearer ***REDACTED(36 chars)

{
  "model": "qwen3.8-max",
  "temperature": 0.7,
  "stream": true,
  "tool_choice": "auto",
  "tools": [ /* 与轮 1 相同：bocha_search + baidu_search 两个 schema */ ],
  "messages": [
    {
      "role": "user",
      "content": "## 联网搜索智能体\n……（与轮 1 相同的 982 字符初始 prompt，全文见捕获 JSON）"
    },
    {
      "role": "assistant",
      "content": "",
      "tool_calls": [
        {
          "id": "call_58e5173f6ac4410a9b191701",
          "type": "function",
          "function": { "name": "bocha_search", "arguments": "{\"max_results\": 6, \"query\": \"教父 The Godfather 1972 改编自 马里奥·普佐 同名小说\"}" }
        },
        {
          "id": "call_73b3249d23984231b99cb20b",
          "type": "function",
          "function": { "name": "baidu_search", "arguments": "{\"max_results\": 6, \"query\": \"教父 电影 改编自 小说 马里奥·普佐 剧本\"}" }
        }
      ]
    },
    {
      "role": "tool",
      "tool_call_id": "call_58e5173f6ac4410a9b191701",
      "content": "- [1] 教父 - 搜狗百科｜《教父》(The Godfather)是由弗朗西斯·福特·科波拉执导,马里奥·普佐、弗朗西斯·福特·科波拉担任编剧…该片改编自马里奥·普佐的同名小说…（http://baike.sogou.com/v55354.htm?fromTitle=%E6%95%99%E7%88%B6）\n- [2] 教父｜……\n- [3] 教父｜……\n- [4] 1972年弗朗西斯·福特·科波拉执导的电影｜……\n- [5] 教父(1972年弗朗西斯·福特·科波拉执导的电影) - 搜狗百科｜……\n- [6] 教父-电影网｜……"
    },
    {
      "role": "tool",
      "tool_call_id": "call_73b3249d23984231b99cb20b",
      "content": "- [7] 文艺品评|黑帮题材经典电影《教父》全维度信息解析｜一、改编来源:从小说到影像的 \"去芜存菁\" 《教父》改编自美国作家马里奥・普佐(Mario Puzo)的同名小说《教父》(The Godfather),该小说于 1969 年出版……普佐本人参与了电影剧本的创作,与科波拉共同打磨台词与情节…（https://baijiahao.baidu.com/s?id=1844225449839308886&wfr=spider&for=pc）\n- [8] 一部通俗小说,是如何变成影史上的不朽杰作的?｜……\n- [9] 《教父》是怎样拍成的?｜……\n- [10] 1970年代好莱坞有个怪事,票房毒药和跑龙套的凑一块拍黑帮片,最后竟成了影史第一｜……\n- [11] 《教父》有多严谨?从混混到boss都能找到原型,怪不得能成为经典｜……\n- [12] 80万人打出9.3!封神50年的《教父》,被300多部电影\"抄袭\"｜……"
    }
  ]
}
```

> 两条 tool 消息 content 全文分别为 3768 / 2812 字符（博查 6 条 + 百度 6 条资料行，节选如上，全文见捕获 JSON）；资料行编号 [1]-[6]、[7]-[12] 在目录内**跨工具续号**，保证交稿 reason 的 [n] 引用全局唯一。

**HTTP 响应报文**（200，finish_reason=stop——模型判断资料已足够，不再调用工具，直接交稿）：

```json
{
  "model": "qwen3.8-max",
  "choices": [
    {
      "finish_reason": "stop",
      "message": {
        "role": "assistant",
        "content": "{\"tags\": [{\"tag_id\": \"tag_novel\", \"tag_name\": \"小说改编\", \"reason\": \"该片改编自马里奥·普佐1969年出版的同名小说《教父》，并由普佐与科波拉共同执笔改编剧本 [1][6][7]\"}]}"
      }
    }
  ],
  "usage": { "prompt_tokens": 5482, "completion_tokens": 114, "total_tokens": 5596, "prompt_tokens_details": { "cached_tokens": 1024 }, "completion_tokens_details": { "reasoning_tokens": 46 } }
}
```

## 7. 产出与审计汇总

**最终产出标签**（引用过滤后 reason 引用 [1][6][7] → 证据保留对应 3 条）：

```json
[
  {
    "dir_id": "dir_source",
    "tag_id": "tag_novel",
    "tag_name": "小说改编",
    "tag_type": "val_fixed",
    "origin": "catalog",
    "generation_reason": "该片改编自马里奥·普佐1969年出版的同名小说《教父》，并由普佐与科波拉共同执笔改编剧本 [1][6][7]",
    "evidence": [
      {
        "url": "http://baike.sogou.com/v55354.htm?fromTitle=%E6%95%99%E7%88%B6",
        "description": "《教父 The Godfather》— 《教父》(The Godfather)是由弗朗西斯·福特·科波拉执导,马里奥·普佐、弗朗西斯·福特·科波拉担任编剧…该片改编自马里奥·普佐的同名小说…（搜狗百科词条摘要，节选，全文见捕获 JSON）"
      },
      {
        "url": "https://www.1905.com/mdb/film/47590/",
        "description": "《教父 The Godfather》— | 教父 9.2 The Godfather Mario Puzo's The Godfather (1972) 1972年03月24日 (美国) | 2小时55分钟…《教父》根据马里奥·普佐于1969年出版的同名小说改编而成…（1905 电影网页摘要，节选，全文见捕获 JSON）"
      },
      {
        "url": "https://baijiahao.baidu.com/s?id=1844225449839308886&wfr=spider&for=pc",
        "description": "《教父 The Godfather》— 一、改编来源:从小说到影像的 \"去芜存菁\" 《教父》改编自美国作家马里奥・普佐(Mario Puzo)的同名小说《教父》(The Godfather),该小说于 1969 年出版……（百家号文章摘要，节选，全文见捕获 JSON）"
      }
    ]
  }
]
```

**审计汇总**（audit 字段，「素材来源」目录条目）：

| 字段                           | 值                                                     |
| ------------------------------ | ------------------------------------------------------ |
| task_type                      | summary                                                |
| queries                        | 2 条（均由模型在 tool_calls 里自主生成，非定制检索词） |
| tool_rounds / tool_round_count | 2 轮（bocha_search 6 新命中 + baidu_search 6 新命中）  |
| hit_count                      | 12（博查 [1]-[6] + 百度 [7]-[12]）                     |
| tags_raw_count / dropped       | 1 / 0                                                  |
| parse_retried                  | false（一次解析成功）                                  |
| catalog_count / new_tag_count  | 1 / 0                                                  |
| dir_error / search_error       | 空 / 空                                                |
| elapsed_ms                     | 10641（目录级）；全任务 10638                          |

---

## 8. 捕获产物索引

| 文件                                    | 内容                                                                                                               |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| `godfather-websearch-v7-capture.json` | 本次完整真实运行的 LLM/搜索报文捕获（本文档全程数据源：时间线、两轮 LLM 请求/响应、博查/百度搜索报文、审计与产出） |

---

*本报告由真实运行捕获生成；LLM 网关为火山引擎 API 网关（qwen3.8-max，OpenAI 兼容 function calling）；搜索工具为博查 web-search 与百度千帆 ai_search，均由模型自主调用。所有密钥已脱敏。*
