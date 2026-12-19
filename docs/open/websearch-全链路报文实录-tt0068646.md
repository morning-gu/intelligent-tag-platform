# 联网搜索打标全链路报文实录 —— 《教父》（tt0068646）

> 本文以平台真实影片 **《The Godfather (1972)》**（asset_id=`tt0068646`，数据取自平台资产库）为例，
> 完整记录 websearch 联网搜索打标模式**从发起请求到标签产出**每一步的真实报文。
> 全部报文来自一次真实运行（真实博查 API 检索 + 真实 LLM 调用），由传输层探针原样抓取落盘，
> **除 Authorization 密钥脱敏外，报文未做任何删节、截断或改写——实际是什么就写什么。**

- 抓包时间：2026-12-10 11:35:03
- 运行代码：分支 `feat/dir-online-dir-type`（PR #70），prompt 版本 `websearch-v2`
- 检索服务：博查 Web Search API（`https://api.bocha.cn/v1/web-search`），密钥存于 `.env`（`BOCHA_API_KEY`），文中脱敏为 `sk-ffa****b3b6`
- LLM：`Qwen3.8-27B`（OpenAI 兼容网关，stream 逐 chunk 累积）
- 任务入口：`WebSearchProducer.produce()`，`policy.search_provider=bocha`，目标为标签库中全部 `dir_online` 目录

## 0. 链路总览

| 阶段 | 调用对象 | 次数 | 结果 |
| --- | --- | --- | --- |
| 目标目录解析 | SQLite 标签库 | 1 次 | 2 个 dir_online 目录（1 个 newword + 1 个 classify） |
| 联网检索 | `POST api.bocha.cn/v1/web-search` | 4 次 | 全部 HTTP 200，去重后每目录 8 条进 prompt |
| LLM 生成 | `POST /v1/chat/completions`（Qwen3.8-27B） | 2 次（每目录 1 次） | 均正常返回，`finish_reason=stop` |
| 解析产出 | 本地解析校验 | 2 次 | 14 条标签（新词 13 + 词表分类 1），无丢弃无重试 |

代码路径：

```
WebSearchProducer.produce                 producer.py —— 主流程
 ├─ resolve_targets                      targets.py —— 取 dir_online 目录并二分任务类型
 ├─ _queries                             producer.py —— 每目录 2 条检索词
 ├─ web_search（博查工具）                search.py / bocha_search.py / _http.py —— POST api.bocha.cn
 ├─ _collect_hits                        producer.py —— 归一 / URL 去重 / 截断 / 每目录 ≤8 条
 ├─ prompt 组装（newword / classify 两版） prompts.py —— websearch-v2
 ├─ llm.complete                         llm/client.py —— OpenAI 兼容接口，stream 累积
 ├─ 响应解析与校验                        parse.py —— {"tags":[...]} 契约
 └─ 产出 ProducedTag[]                   confidence=1.0（_CONFIDENCE_WITH_HITS）
```

**任务路由规则**（[targets.py](../../src/tagplatform/services/generation/websearch/targets.py) `resolve_targets`）：

- 遍历标签库中 `dir_type=dir_online` 的目录；
- 目录下存在 `val_fixed` 标签 → **classify**：从候选清单（val_fixed 标签）中选 `tag_id`，
  类似闭环测评的分类任务，但**不做置信度计算**；
- 目录下没有 `val_fixed` 标签 → **newword**：依据联网检索资料生成新标签，搜索依据为目录描述。

本例 2 个目标目录：

| 目录 | val_fixed 候选 | 任务类型 |
| --- | --- | --- |
| 属性类标签/获奖情况/荣誉（dir_8448b9e4） | 0 | newword（生成具体奖项新标签） |
| 内容类标签/素材来源（dir_8d0dace4） | 14 | classify（从候选清单选 tag_id） |

## 1. 第 0 步：目标目录解析（resolve_targets）

从平台 SQLite 标签库读取该资产可见的全部 `dir_online` 目录及其 `val_fixed` 候选标签。
探针输出原文（目录描述即后续检索词与 prompt 的数据来源，一字未改）：

````
asset_id: tt0068646
asset.title: The Godfather (1972)
dir_online 目录数: 2

dir_id=dir_8448b9e4
dir_path=属性类标签/获奖情况/荣誉
dir_name=获奖情况/荣誉
description=用来标记该视听节目内容所获得的各类奖项/荣誉的全称，涵盖国内外省级以上、国家级协会或机构以及国际专业组织颁发的奖项。标记规则如下：a) 每项奖项/荣誉应标记其完整名称，包括颁奖机构、届次（如有）和具体奖项名称；b) 同一视听节目获得多项奖项/荣誉时，应依次标记，每项作为一条独立的标签值。示例1：电影《夺冠》的获奖情况/荣誉标签值为第33届中国电影金鸡奖最佳故事片奖。示例2：电影《寄生虫》的获奖情况/荣誉标签值为第92届奥斯卡金像奖最佳影片、第72届戛纳电影节金棕榈奖。示例3：《我，就是中国》的获奖情况/荣誉标签值为国家广播电视总局2021年度优秀网络视听作品推选活动优秀作品。
task_type=newword
候选标签数: 0

dir_id=dir_8d0dace4
dir_path=内容类标签/素材来源
dir_name=素材来源
description=该视听节目内容在创作时所基于的原始素材来源类型。标记规则如下：a) 应根据视听节目内容的实际改编来源选择对应标签；b) 原创剧本与所有改编类标签互斥，一部作品标记为原创剧本时，不应再标记其他改编来源标签；c) 改编类标签之间可多选，同一视听节目内容基于多种素材来源改编时，应依次标记所有涉及的来源类型；d) 当素材来源不属于已列出的类型时，标记为其他。示例1：电影《流浪地球》的素材来源标签为小说改编。示例2：剧集《庆余年》的素材来源标签为网络文学改编。示例3：电影《我不是药神》的素材来源标签为真实事件改编。示例4：电影《封神第一部》的素材来源标签为民间传说/神话改编。
task_type=classify
候选标签数: 14
  - tag_2ca24a0d｜原创剧本
  - tag_7cca4f99｜小说改编
  - tag_dd855b79｜网络文学改编
  - tag_540dc2b7｜漫画改编
  - tag_ce11ba19｜动画改编
  - tag_41bea296｜游戏改编
  - tag_2997eff2｜真实事件改编
  - tag_3d6e45cc｜真实人物传记改编
  - tag_9386ed95｜历史文献/史料改编
  - tag_3dee08d7｜舞台剧改编
  - tag_66829979｜音乐/歌曲衍生
  - tag_93fcd9eb｜影视作品改编
  - tag_914ed46f｜民间传说/神话改编
  - tag_a1643795｜短视频/网络视频改编
````

## 2. 第 1 步：博查联网检索（4 次调用）

### 2.1 检索词构造（producer._queries）

每个目标目录生成 2 条检索词，影片标题取自资产元数据：

1. 短词：`《{影片标题}》{目录名}`
2. 长词：`《{影片标题}》{目录名} {目录描述全文}`（搜索依据为目录的描述）

本例 4 条检索词全文见第 6 节 audit 的 `queries` 字段，其中两条短词：

- `《The Godfather (1972)》获奖情况/荣誉`
- `《The Godfather (1972)》素材来源`

两条长词即在短词后拼接完整目录描述（各约 200 字），完整原文见下方调用 #2 / #4 的请求 Body 与 audit。

### 2.2 请求构造（bocha_search._build_request）

统一请求模板（`count=6` 即 `_MAX_RESULTS_PER_QUERY`，`summary=true` 让博查返回网页摘要）：

```http
POST https://api.bocha.cn/v1/web-search
Authorization: Bearer sk-ffa****b3b6
Content-Type: application/json

{"query": "<检索词>", "count": 6, "summary": true}
```

### 2.3 调用一览

| # | 目标目录 | 检索词 | 返回 | 质量观察 |
| --- | --- | --- | --- | --- |
| 1 | 获奖情况/荣誉 | 短词（片名+目录名） | 6 条 | 命中「教父获奖全清单」（doc88）金矿页，全部奖项一页列全 |
| 2 | 获奖情况/荣誉 | 长词（含目录描述全文） | 6 条 | 词典/语法页为主，质量低 |
| 3 | 素材来源 | 短词（片名+目录名） | 6 条 | 海报页含编剧信息；剧本页明确「Based on the novel by Mario Puzo」 |
| 4 | 素材来源 | 长词（含目录描述全文） | 5 条 | 参考文献格式页/考题页，基本无关 |

### 2.4 博查调用 #1 完整报文（获奖目录 · 短检索词）

````
----- 博查调用 #1 -----
【请求】
POST https://api.bocha.cn/v1/web-search
Headers:
  Authorization: Bearer sk-ffa****b3b6
  Content-Type: application/json
Body:
{
  "query": "《The Godfather (1972)》获奖情况/荣誉",
  "count": 6,
  "summary": true
}
【响应】HTTP 200
{
  "code": 200,
  "log_id": "b365b8520d00fde6",
  "msg": null,
  "data": {
    "_type": "SearchResponse",
    "queryContext": {
      "originalQuery": "《The Godfather (1972)》获奖情况/荣誉"
    },
    "webPages": {
      "webSearchUrl": "https://bochaai.com/search?q=《The Godfather (1972)》获奖情况/荣誉",
      "totalEstimatedMatches": 10000000,
      "value": [
        {
          "id": "https://api.bochaai.com/v1/#WebPages.0",
          "name": "【精品】001教父 - 道客巴巴",
          "url": "https://www.doc88.com/p-4197040504743.html",
          "displayUrl": "https://www.doc88.com/p-4197040504743.html",
          "snippet": "【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳",
          "summary": "【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获美国国家评论协会 1972 年最佳男配角奖。 导演: (弗朗西斯· 福特· 科波拉 Francis For... 文档格式:TXT | 页数:6 | 浏览次数:3 | 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获美国国家评论协会 1972 年最佳男配角奖。 导演: (弗朗西斯· 福特· 科波拉 Francis Ford Coppola) 主演: (马龙· 白兰度 Marlon Brando) (阿尔· 帕西诺 Al Pacino) (詹姆斯· 凯恩 James Caan) (理查德· 卡斯特尔诺 Richard S. Castellano) (罗伯特· 杜瓦尔 Robert Duval",
          "siteName": "道客巴巴",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.doc88.com/p-4197040504743.html",
          "datePublished": "2014-09-24T18:15:12+08:00",
          "dateLastCrawled": "2014-09-24T18:15:12Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.1",
          "name": "历年获奖电影（Award-winning films of the year）.doc",
          "url": "https://m.book118.com/html/2017/0721/123382283.shtm",
          "displayUrl": "https://m.book118.com/html/2017/0721/123382283.shtm",
          "snippet": "历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godf",
          "summary": "历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lord of The Rings III: Return of The King 4. 8.8 The Godfather: Part II (1974) 68,829 Godfather II 5. 8.8 Shichinin no samurai (1954) 30,139 6. 8.7 Casablanca (1942) 64,227 Casablanca/north African espionage 7. 8.7 Schindler s List (1993) 94,598 Schindler List/shutras List 8.8.7 The Rings: The Fellowship of The Ring (2001) 152,097 Lord of The Rings 9. 8.7 Star Wars (1977) 130,346 Star Wars 8.7 Citizen Kane (1941) 59,486 Citizen Kane/large people The Lord of The Rings: The Two Towers (2002) 109,535 Lord of The Rings II/Lo",
          "siteName": "原创力文档",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://m.book118.com/html/2017/0721/123382283.shtm",
          "datePublished": "2017-07-21T08:00:00+08:00",
          "dateLastCrawled": "2017-07-21T08:00:00Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.2",
          "name": "历年获奖电影(Award-winning films of the year) - 道客巴巴",
          "url": "https://www.doc88.com/p-4793538702863.html",
          "displayUrl": "https://www.doc88.com/p-4793538702863.html",
          "snippet": "下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1",
          "summary": "下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lord of The Rings III: Return of The King 4. 8.8 The Godfather: Part II (1974) 68,829 Godfather II 5. 8.8 Shichinin no samurai (1954) 30,139 6. 8.7 Casablanca (1942) 64,227 Casablanca/north African espionage 7. 8.7 Schindler \"... 文档格式:DOC | 页数:21 | 浏览次数:2 | 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833",
          "siteName": "道客巴巴",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.doc88.com/p-4793538702863.html",
          "datePublished": "2017-07-21T00:12:40+08:00",
          "dateLastCrawled": "2017-07-21T00:12:40Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.3",
          "name": "The Godfather (1972) - Reference View - IMDb",
          "url": "https://www.imdb.com/title/tt0068646/reference",
          "displayUrl": "https://www.imdb.com/title/tt0068646/reference",
          "snippet": "(original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family,",
          "summary": "(original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Oscars. Another 27 wins & 31 nominations. Photos and Videos Cast verified as complete Edit Don Vito Corleone Michael Corleone Sonny Corleone Clemenza (as Richard Castellano) Capt. McCluskey Jack Woltz Kay Adams Sal Tessio Connie Corleone Rizzi Carlo Rizzi Fredo Corleone Johnny Fontane Mama Corleone Luca Brasi Paulie Gatto Moe Greene Bruno Tattaglia Theresa Hagen Philip Tattaglia Lucy Mancini Sandra Corleone Mrs. Clemenza Apollonia - Sicilian Sequence Fabrizio - Sicilian Sequence Don Tommasino - Sicilian Sequence Calo - S",
          "siteName": "IMDb",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.imdb.com/title/tt0068646/reference",
          "datePublished": null,
          "dateLastCrawled": null,
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.4",
          "name": "历年获奖电影(Award-winning films).doc",
          "url": "https://max.book118.com/html/2018/0614/172508848.shtm",
          "displayUrl": "https://max.book118.com/html/2018/0614/172508848.shtm",
          "snippet": "历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemp",
          "summary": "历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (2001) 56480 天使爱美丽 / 艾蜜莉的异想世界27. 8.5 C was a volta il West (1968) 西部往事 15910 狂沙十万里 / / 万里狂沙万里愁28. 8.5 the Silence of the Lambs)/ 火车怪客92. 8.2 the general 6365 将军号 (1927)93. 8.2 the great 9847 大独裁者 gambiensis (1940)94. 8.1 nuovo cinema paradiso (1989) 13328 天堂电影院 / 星光伴我心 / 新天堂乐园95. 8.1 wo hu cang long (2000), youve got to give 卧虎藏龙96. 8.1 donnie darko (2001)1 mononoke hime (1997) 18227 魔法公主 / 幽灵公主100. 8.1 the best years of our lives (1946) 黄金时代 / 我们生活中最美好的年代 5861101. 8.1 the sixth sense (1999) 93180 第六感 / 灵异第六感 / 鬼眼102. 8.1",
          "siteName": "原创力文档",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://max.book118.com/html/2018/0614/172508848.shtm",
          "datePublished": "2018-06-15T17:40:54+08:00",
          "dateLastCrawled": "2018-06-15T17:40:54Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.5",
          "name": "奥斯卡最佳影片你知道有哪些吗? - 今日头条",
          "url": "https://www.toutiao.com/article/7337228396919194146/",
          "displayUrl": "https://www.toutiao.com/article/7337228396919194146/",
          "snippet": "获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑",
          "summary": "获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年获奖,导演罗伯特·泽米吉斯 罗伯特·泽米吉斯执导的一部励志电影,讲述了一个智商只有75的阿拉巴马州傻瓜阿甘的传奇人生。 《飞越疯人院》(One Flew Over the C...) 1975年获奖,导演米洛斯·福曼 米洛斯·福曼执导的一部经典电影,讲述了一个反叛的疯人院病人的故事,揭示了社会制度和人性的问题。 《泰坦尼克号》(Titanic) 1997年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演詹姆斯·卡梅隆 詹姆斯·卡梅隆执导的一部史诗爱情电影,以1912年泰坦尼克号沉船事件为背景,讲述了处于不同阶层的两个人抛弃世俗的偏见坠入爱河,最终杰克把生存的机会让给了露丝的感人故事。 文章素材源自网络,如有侵权,请联系删除。",
          "siteName": "今日头条",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.toutiao.com/article/7337228396919194146/",
          "datePublished": "2024-02-19T16:56:00+08:00",
          "dateLastCrawled": "2024-02-19T16:56:00Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        }
      ],
      "someResultsRemoved": true
    },
    "images": {
      "id": null,
      "readLink": null,
      "webSearchUrl": null,
      "value": [
        {
          "webSearchUrl": null,
          "name": null,
          "thumbnailUrl": "https://view-cache.book118.com/view22/M01/1B/16/wKh2D2IgbuiAe--NAACQ5FyC8-o274.png",
          "datePublished": null,
          "contentUrl": "https://view-cache.book118.com/view22/M01/1B/16/wKh2D2IgbuiAe--NAACQ5FyC8-o274.png",
          "hostPageUrl": "https://max.book118.com/html/2018/0614/172508848.shtm",
          "contentSize": null,
          "encodingFormat": null,
          "hostPageDisplayUrl": "https://max.book118.com/html/2018/0614/172508848.shtm",
          "width": 0,
          "height": 0,
          "thumbnail": null
        },
        {
          "webSearchUrl": null,
          "name": null,
          "thumbnailUrl": "https://p3-sign.toutiaoimg.com/tos-cn-i-axegupay5k/e8219b71e9d84693aab08aca61038173~tplv-tt-origin-web:gif.jpeg?_iz=58558&from=article.pc_detail&lk3s=953192f4&x-expires=1738853594&x-signature=hPnCmGOrvtOORnC5dw%2FfqW8youE%3D",
          "datePublished": null,
          "contentUrl": "https://p3-sign.toutiaoimg.com/tos-cn-i-axegupay5k/e8219b71e9d84693aab08aca61038173~tplv-tt-origin-web:gif.jpeg?_iz=58558&from=article.pc_detail&lk3s=953192f4&x-expires=1738853594&x-signature=hPnCmGOrvtOORnC5dw%2FfqW8youE%3D",
          "hostPageUrl": "https://www.toutiao.com/article/7337228396919194146/",
          "contentSize": null,
          "encodingFormat": null,
          "hostPageDisplayUrl": "https://www.toutiao.com/article/7337228396919194146/",
          "width": 0,
          "height": 0,
          "thumbnail": null
        }
      ],
      "isFamilyFriendly": null
    },
    "videos": null
  }
}
````

### 2.5 博查调用 #2 完整报文（获奖目录 · 长检索词）

````
----- 博查调用 #2 -----
【请求】
POST https://api.bocha.cn/v1/web-search
Headers:
  Authorization: Bearer sk-ffa****b3b6
  Content-Type: application/json
Body:
{
  "query": "《The Godfather (1972)》获奖情况/荣誉 用来标记该视听节目内容所获得的各类奖项/荣誉的全称，涵盖国内外省级以上、国家级协会或机构以及国际专业组织颁发的奖项。标记规则如下：a) 每项奖项/荣誉应标记其完整名称，包括颁奖机构、届次（如有）和具体奖项名称；b) 同一视听节目获得多项奖项/荣誉时，应依次标记，每项作为一条独立的标签值。示例1：电影《夺冠》的获奖情况/荣誉标签值为第33届中国电影金鸡奖最佳故事片奖。示例2：电影《寄生虫》的获奖情况/荣誉标签值为第92届奥斯卡金像奖最佳影片、第72届戛纳电影节金棕榈奖。示例3：《我，就是中国》的获奖情况/荣誉标签值为国家广播电视总局2021年度优秀网络视听作品推选活动优秀作品。",
  "count": 6,
  "summary": true
}
【响应】HTTP 200
{
  "code": 200,
  "log_id": "70f47af3fcf73cd8",
  "msg": null,
  "data": {
    "_type": "SearchResponse",
    "queryContext": {
      "originalQuery": "《The Godfather (1972)》获奖情况/荣誉 用来标记该视听节目内容所获得的各类奖项/荣誉的全称，涵盖国内外省级以上、国家级协会或机构以及国际专业组织颁发的奖项。标记规则如下：a) 每项奖项/荣誉应标记其完整名称，包括颁奖机构、届次（如有）和具体奖项名称；b) 同一视听节目获得多项奖项/荣誉时，应依次标记，每项作为一条独立的标签值。示例1：电影《夺冠》的获奖情况/荣誉标签值为第33届中国电影金鸡奖最佳故事片奖。示例2：电影《寄生虫》的获奖情况/荣誉标签值为第92届奥斯卡金像奖最佳影片、第72届戛纳电影节金棕榈奖。示例3：《我，就是中国》的获奖情况/荣誉标签值为国家广播电视总局2021年度优秀网络视听作品推选活动优秀作品。"
    },
    "webPages": {
      "webSearchUrl": "https://bochaai.com/search?q=《The Godfather (1972)》获奖情况/荣誉 用来标记该视听节目内容所获得的各类奖项/荣誉的全称，涵盖国内外省级以上、国家级协会或机构以及国际专业组织颁发的奖项。标记规则如下：a) 每项奖项/荣誉应标记其完整名称，包括颁奖机构、届次（如有）和具体奖项名称；b) 同一视听节目获得多项奖项/荣誉时，应依次标记，每项作为一条独立的标签值。示例1：电影《夺冠》的获奖情况/荣誉标签值为第33届中国电影金鸡奖最佳故事片奖。示例2：电影《寄生虫》的获奖情况/荣誉标签值为第92届奥斯卡金像奖最佳影片、第72届戛纳电影节金棕榈奖。示例3：《我，就是中国》的获奖情况/荣誉标签值为国家广播电视总局2021年度优秀网络视听作品推选活动优秀作品。",
      "totalEstimatedMatches": 10000000,
      "value": [
        {
          "id": "https://api.bochaai.com/v1/#WebPages.0",
          "name": "academy honorary award",
          "url": "http://www.ichacha.net/academy%20honorary%20award.html",
          "displayUrl": "http://www.ichacha.net/academy honorary award.html",
          "snippet": "奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光",
          "summary": "奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名单; 奥斯卡最佳原创音乐奖; 美国电影艺术学院金像奖; 学术奖; 学院奖; 艺术成就奖 academy award for best actor  奥斯卡影帝; 奥斯卡最佳男主角奖 academy award for best actress  奥斯卡影后; 奥斯卡最佳女主角奖 academy award for best director  奥斯卡最佳导演奖 academy award for best picture  奥斯卡最佳影片奖 academy award for directing  奥斯卡最佳导演奖 academy award for literature  文学院奖 academy award-winning  奥斯卡奖获得者 academy juvenile award  青少年奖 academy special achievement award  特别成就奖(视觉效果和音响) british academy film award  英国学院电影奖 the oscar academy award  奥斯卡金像奖 academy award for animated short film  奥斯卡最佳动画短片奖",
          "siteName": "查查在线词典",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=http://www.ichacha.net/academy%20honorary%20award.html",
          "datePublished": "2024-04-07T20:54:11+08:00",
          "dateLastCrawled": "2024-04-07T20:54:11Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.1",
          "name": "影视类奖项 - 道客巴巴",
          "url": "https://www.doc88.com/p-957296105181.html",
          "displayUrl": "https://www.doc88.com/p-957296105181.html",
          "snippet": "下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学",
          "summary": "下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影等表决揭晓后进行授奖仪式。由... 文档格式:PDF | 页数:5 | 浏览次数:55 | 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影等表决揭晓后进行授奖仪式。由名演员作司仪由前奥斯卡奖获得者授奖。 欧洲电影奖European Film Awards 官方网站http://www.europeanfilmacademy.org/ 1988 年在瑞典电影大师伯格曼倡议下设立第一次颁发欧洲奥斯卡---欧洲电影奖。该奖的宗旨是永久树立欧洲各国都遵循的电影的艺术精神意在唤醒全球观众对欧洲艺术人文电影的信心及支持。原来欧洲电影奖总部一直设在德国柏林进入 9",
          "siteName": "道客巴巴",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.doc88.com/p-957296105181.html",
          "datePublished": "2012-01-04T15:38:38+08:00",
          "dateLastCrawled": "2012-01-04T15:38:38Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.2",
          "name": "三种奖----awardrewardprize区别--讲的非常细[汇编].docx-原创力文档",
          "url": "https://max.book118.com/html/2021/0220/5321230013003131.shtm",
          "displayUrl": "https://max.book118.com/html/2021/0220/5321230013003131.shtm",
          "snippet": "精品资源·有用参阅品文档收拾 | 学习参阅Summary compilationaward, reward, prize三者的含义根本相同,但在不同语境中表达的含义有所不同 award 1.指正式地或",
          "summary": "精品资源·有用参阅品文档收拾 | 学习参阅Summary compilationaward, reward, prize三者的含义根本相同,但在不同语境中表达的含义有所不同 award 1.指正式地或官方地颁布,颁布,给予; 2.也能够指法庭判决给予。【它指一种官方的奖赏行为,往往鼓舞在作业中到达成果或所提出的要求而进行一种奖赏。着重荣誉而不在乎奖品的巨细或奖金的多少。award的“奖品”是因长处奖赏或颁布的东西,】如: The school principal awarded a prize in history to the best student.校园校长将前史奖颁布最出色的学生。3.award 还可指XX奖 比方“金球奖”便是“Golden Globe Award”,不能说“Golden Globe Prize” reward“酬报,补偿,奖赏”,多指对或人的作业或服务等的酬报。如: The fireman received a reward for saving the childs life. 因救了小孩的命,消防员说到一笔奖金。 prize “奖赏,奖金,奖品”,多指在各类比赛、比赛或抽彩中所赢得的奖。【这种奖赏有的凭才能取得,有的凭命运取得。】如: Hundreds of prizes can be won in our newspaper competition. 参与咱们报纸的比赛能够赢得数以百计的奖品。如:the Nobel prize 诺贝尔奖。award (give after careful consideration, esp. officially)经细心考虑后正式的“给予,颁布(奖品等)”;作名词时表明“奖品,奖金”。A medal was awarded to him for his good conduct. 他因品行优良被颁布奖章。",
          "siteName": "原创力文档",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://max.book118.com/html/2021/0220/5321230013003131.shtm",
          "datePublished": "2021-02-23T09:42:03+08:00",
          "dateLastCrawled": "2021-02-23T09:42:03Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.3",
          "name": "三种奖----award&reward&prize区别--讲的非常细[汇编] - 豆丁网",
          "url": "https://www.docin.com/p-2616741420.html",
          "displayUrl": "https://www.docin.com/p-2616741420.html",
          "snippet": "精品资源有用参阅品文档收拾学习参阅Summarycompilationaward,reward,prize三者的含义根本相同,但在不同语境中表达的含义有所不同award1.指正式地或官方地颁布,颁布,",
          "summary": "精品资源有用参阅品文档收拾学习参阅Summarycompilationaward,reward,prize三者的含义根本相同,但在不同语境中表达的含义有所不同award1.指正式地或官方地颁布,颁布,给予;2.也能够指法庭判决给予。【它指一种官方的奖赏行为,往往鼓舞在作业中到达成果或所提出的要求而进行一种奖赏。着重荣誉而不在乎奖品的巨细或奖金的多少。award的“奖品”是因长处奖赏或颁布的东西,】如:schoolprincipalawardedbeststudent.校园校长将前史奖颁布最出色的学生。3.award还可指XX比方“金球奖”便是“GoldenGlobeAward”,不能说“GoldenGlobePrize”reward“酬报,补偿,奖赏”,多指对或人的作业或服务等的酬报。如:firemanreceivedchild'slife.因救了小孩的命,消防员说到一笔奖金。prize“奖赏,奖金,奖品”,多指在各类比赛、比赛或抽彩中所赢得的奖。【这种奖赏有的凭才能取得,有的凭命运取得。】如:Hundredsprizescanournewspapercompetition.参与咱们报纸的比赛能够赢得数以百计的奖品。Nobelprize诺贝尔奖。award(giveaftercarefulconsideration,esp.officially)经细心考虑后正式的“给予,颁布(奖品等)”;作名词时表明“奖品,奖金”。hisgoodconduct.他因品行优良被颁布奖章。Heawardedfirstprize.他取得了一等awardedscholarshipbeststudents.他们把奖学金颁布最好的学生。reward(givesth.done)因做某事给予“酬报,酬劳,奖赏”;作名词表明“酬劳,奖赏,酬报”。rewardedherherhelp.他们答谢他的协助。Any",
          "siteName": "豆丁网",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.docin.com/p-2616741420.html",
          "datePublished": "2021-03-12T08:02:59+08:00",
          "dateLastCrawled": "2021-03-12T08:02:59Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.4",
          "name": "欧路词典  英语动词变位查询 award的变位",
          "url": "http://dict.eudic.net/dicts/cg/award",
          "displayUrl": "http://dict.eudic.net/dicts/cg/award",
          "snippet": "vt. 授予;判定 n. 奖品;判决 时态: awarded, awarding, awards 名词: awarder 解析award侧重指官方或经正式研究裁决后对有功 或竞赛 所给予的奖励。 re",
          "summary": "vt. 授予;判定 n. 奖品;判决 时态: awarded, awarding, awards 名词: awarder 解析award侧重指官方或经正式研究裁决后对有功 或竞赛 所给予的奖励。 reward 指对品德高尚和勤劳的人所给予的奖励。也可指为某事付酬金。 联想词 academy award 奥斯卡金像奖;学 奖(美国电影艺术科学 颁发的年度奖项) award ceremony 颁奖仪式,颁奖典礼 arbitral award 仲裁裁决;公断书 arbitration award 仲裁裁决;公断书 special award 特别奖 contract award 合同判授 national book award (美)国家图书奖 final award 终局性仲裁裁决 grammy award 格莱美奖(美国音乐奖项) He received a posthumous award for bravery. 他表现勇敢, 死后受到了 嘉奖 。 The judge has the power to make discretionary awards . 法官有权 作出裁决,决定赔 偿额。 Four restaurants have been awarded the highest accolade of a three-star rating. 四家餐馆获授 予三 星级餐馆的最高荣誉称号。 The young policeman later received an award for bravery beyond the call of duty. 后来那个年轻的警察因超常的勇气受到了 奖励 。 Eddie was the toast of Hollywood yesterday after winning three awards for his latest fi",
          "siteName": "欧路词典",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=http://dict.eudic.net/dicts/cg/award",
          "datePublished": "2024-07-18T03:47:35+08:00",
          "dateLastCrawled": "2024-07-18T03:47:35Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.5",
          "name": "奥斯卡奖项设置-中英文.doc_淘豆网",
          "url": "https://www.taodocs.com/p-28126015.html",
          "displayUrl": "https://www.taodocs.com/p-28126015.html",
          "snippet": "文档列表 文档介绍 The Academy Award (informally known as the Oscar) is an accolade by the American Academy o",
          "summary": "文档列表 文档介绍 The Academy Award (informally known as the Oscar) is an accolade by the American Academy of Motion Picture Arts and Sciences (AMPAS) to recognize excellence of professionals in the film industry, including directors, actors, and writers. The formal ceremony at which the awards are presented is one of the most prominent award ceremonies in the world and is televised live in more than 200 countries annually. It is also the oldest award ceremony in the media; its equivalents, the Grammy Awards (for music), Emmy Awards (for television), and Tony Awards (for theatre) are modeled after the Academy. 学院奖(奥斯卡的正式名称)是由美国电影艺术与科学学院(AMPAS)为表彰电影业,包括导演,演员,作家和优秀的专业人才而设置的奖项。奖项主办的正式仪式,是世界上最突出的颁奖典礼之一,颁奖盛况每年在200多个国家直播。这也是在媒体上最古老的颁奖典礼,与其等值的格莱美奖(音乐),艾美奖(电视),托尼奖(戏剧演出)都是以它为蓝本的。 中文看最下面: Oscar Awards Curre",
          "siteName": "淘豆网",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.taodocs.com/p-28126015.html",
          "datePublished": "2015-12-11T10:17:36+08:00",
          "dateLastCrawled": "2015-12-11T10:17:36Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        }
      ],
      "someResultsRemoved": true
    },
    "images": {
      "id": null,
      "readLink": null,
      "webSearchUrl": null,
      "value": [
        {
          "webSearchUrl": null,
          "name": null,
          "thumbnailUrl": "https://view-cache.book118.com/view17/M00/2F/12/wKh2DmA0U62AOs_hAACnj2QK8Wc070.png",
          "datePublished": null,
          "contentUrl": "https://view-cache.book118.com/view17/M00/2F/12/wKh2DmA0U62AOs_hAACnj2QK8Wc070.png",
          "hostPageUrl": "https://max.book118.com/html/2021/0220/5321230013003131.shtm",
          "contentSize": null,
          "encodingFormat": null,
          "hostPageDisplayUrl": "https://max.book118.com/html/2021/0220/5321230013003131.shtm",
          "width": 0,
          "height": 0,
          "thumbnail": null
        },
        {
          "webSearchUrl": null,
          "name": null,
          "thumbnailUrl": "https://dict.eudic.net/tmp/wordimg/j6lFSMfQshTdas0RGE4@@Mwa194k=.png",
          "datePublished": null,
          "contentUrl": "https://dict.eudic.net/tmp/wordimg/j6lFSMfQshTdas0RGE4@@Mwa194k=.png",
          "hostPageUrl": "http://dict.eudic.net/dicts/cg/award",
          "contentSize": null,
          "encodingFormat": null,
          "hostPageDisplayUrl": "http://dict.eudic.net/dicts/cg/award",
          "width": 0,
          "height": 0,
          "thumbnail": null
        }
      ],
      "isFamilyFriendly": null
    },
    "videos": null
  }
}
````

### 2.6 博查调用 #3 完整报文（素材来源目录 · 短检索词）

````
----- 博查调用 #3 -----
【请求】
POST https://api.bocha.cn/v1/web-search
Headers:
  Authorization: Bearer sk-ffa****b3b6
  Content-Type: application/json
Body:
{
  "query": "《The Godfather (1972)》素材来源",
  "count": 6,
  "summary": true
}
【响应】HTTP 200
{
  "code": 200,
  "log_id": "ce3d8af12ac94aeb",
  "msg": null,
  "data": {
    "_type": "SearchResponse",
    "queryContext": {
      "originalQuery": "《The Godfather (1972)》素材来源"
    },
    "webPages": {
      "webSearchUrl": "https://bochaai.com/search?q=《The Godfather (1972)》素材来源",
      "totalEstimatedMatches": 10000000,
      "value": [
        {
          "id": "https://api.bochaai.com/v1/#WebPages.0",
          "name": "教父电影海报_教父电影海报设计_教父电影海报素材 - 海报网",
          "url": "https://banbao.chazidian.com/haibao6429/",
          "displayUrl": "https://banbao.chazidian.com/haibao6429/",
          "snippet": "教父 The Godfather (1972) 导演: 弗朗西斯·福特·科波拉 编剧: 马里奥·普佐 / 弗朗西斯·福特·科波拉 主演: 马龙·白兰度 / 阿尔·帕西诺 / 詹姆斯·凯恩 /罗伯特·杜",
          "summary": "教父 The Godfather (1972) 导演: 弗朗西斯·福特·科波拉 编剧: 马里奥·普佐 / 弗朗西斯·福特·科波拉 主演: 马龙·白兰度 / 阿尔·帕西诺 / 詹姆斯·凯恩 /罗伯特·杜瓦尔 / 黛安·基顿 类型: 剧情 / 犯罪 制片国家/地区: 美国 语言: 英语 / 意大利语 / 拉丁语 上映日期: 1972-03-15(纽约首映) / 1972-03-24(美国) 片长: 175 分钟 又名: Mario Puzo's The Godfather 教父的剧情简介 40年代的美国,“教父”维托·唐·柯里昂(马龙·白兰度 饰)是黑手党柯里昂家族的首领,带领家族从事非法的勾当,但同时他也是许多弱小平民的保护神,深得人们爱戴。 因为拒绝了毒枭索洛索的毒品交易要求,柯里昂家族和纽约其他几个黑手党家族的矛盾激化。圣诞前夕,索洛索劫持了“教父”的参谋汤姆,并派人暗杀“教父”;因为内奸的出卖,“教父”的大儿子逊尼被仇家杀害;小儿子麦克(阿尔·帕西诺 饰)也被卷了进来,失去爱妻。黑手党家族之间的矛盾越来越白热化。 年老的“教父”面对丧子之痛怎样统领全局?黑手党之间的仇杀如何落幕?谁是家族的内奸?谁又能够成为新一代的“教父”? 血雨腥风和温情脉脉,在这部里程碑式的黑帮史诗巨片里真实上演。 以上就是查字典板报网小编整理的全部内容,想要看更多精彩内容,也请大家继续支持查字典板报网。",
          "siteName": "板报网",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://banbao.chazidian.com/haibao6429/",
          "datePublished": "2016-04-12T15:55:26+08:00",
          "dateLastCrawled": "2016-04-12T15:55:26Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.1",
          "name": "godfather",
          "url": "https://www.douban.com/note/293572267/",
          "displayUrl": "https://www.douban.com/note/293572267/",
          "snippet": "THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day",
          "summary": "THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I gave her freedom, but -- I taught her never to dishonor her family. She found a boyfriend; not an Italian. She went to the movies with him; she stayed out late. I didn't protest. Two months ago, he took her for a drive, with another boyfriend. They made her drink whiskey. And then they tried to take advantage of",
          "siteName": "豆瓣",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.douban.com/note/293572267/",
          "datePublished": "2013-08-07T20:22:32+08:00",
          "dateLastCrawled": "2013-08-07T20:22:32Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.2",
          "name": "The Valachi Papers (1972) - User reviews - IMDb",
          "url": "https://www.imdb.com/title/tt0068341/reviews/",
          "displayUrl": "https://www.imdb.com/title/tt0068341/reviews/",
          "snippet": "51 reviews Hide spoilers Review One of the other reviewers to The Valachi Papers makes the suggestio",
          "summary": "51 reviews Hide spoilers Review One of the other reviewers to The Valachi Papers makes the suggestion through his review heading that \"It probably didn't help that this came out the same year as The Godfather\". Ironically the release of The Valachi Papers was brought forward to 1972 from its original 1973, to cash in on the huge publicity and general buzz The Godfather was creating world wide. Because of such an occurrence it's difficult not to compare and contrast both films, especially since their me, their main point of difference as the above reviewer again correctly points out, is that The Godfather is a fictional work, whilst Terence Young's The Valachi Papers is based on Peter Maas's non-f serving 15 years in prison with a target on his head of twenty thousand dollars by mafia capo",
          "siteName": "IMDb",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.imdb.com/title/tt0068341/reviews/",
          "datePublished": "2019-12-04T04:01:48+08:00",
          "dateLastCrawled": "2019-12-04T04:01:48Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.3",
          "name": " 电影《教父》英文剧本 - 道客巴巴 ",
          "url": "https://www.doc88.com/p-898241348442.html",
          "displayUrl": "https://www.doc88.com/p-898241348442.html",
          "snippet": "下载积分: 700 内容提示: THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Somed",
          "summary": "下载积分: 700 内容提示: THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I gave her freedom,... 文档格式:PDF | 页数:247 | 浏览次数:155 | THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the nov",
          "siteName": "道客巴巴",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.doc88.com/p-898241348442.html",
          "datePublished": "2012-09-19T19:43:34+08:00",
          "dateLastCrawled": "2012-09-19T19:43:34Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.4",
          "name": "IMDB002-DOUBAN022.教父.The.Godfather.1972.BDRip.2Audio.MiniSD-TLF",
          "url": "https://www.douban.com/note/762242766/",
          "displayUrl": "https://www.douban.com/note/762242766/",
          "snippet": "盗亦有道,出来混的总是要还的。 人脉 我能 锣鼓喧天,人山人海 美女 全家福 好莱坞 豪宅 自由女神 Johnny 开咬 喷洒 Mike在西西里岛上感觉闲着也是闲着,先把婚结了吧-_-! 西西里风情 ",
          "summary": "盗亦有道,出来混的总是要还的。 人脉 我能 锣鼓喧天,人山人海 美女 全家福 好莱坞 豪宅 自由女神 Johnny 开咬 喷洒 Mike在西西里岛上感觉闲着也是闲着,先把婚结了吧-_-! 西西里风情 婚礼 Kay 强尼喋血 汽车炸弹 美国意大利黑手党全国代表大会 躲不开爱 太子监国 教堂 Godfather 撒谎不眨眼 Don!",
          "siteName": "豆瓣",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.douban.com/note/762242766/",
          "datePublished": "2020-05-11T21:01:13+08:00",
          "dateLastCrawled": "2020-05-11T21:01:13Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.5",
          "name": " 美国经典电影《教父》英文剧本 - 道客巴巴 ",
          "url": "https://www.doc88.com/p-199104575941.html",
          "displayUrl": "https://www.doc88.com/p-199104575941.html",
          "snippet": "下载积分: 900 内容提示: 《教父》剧本 THE GODFATHER (1972) transcript includes the missing scenes found in the Epic",
          "summary": "下载积分: 900 内容提示: 《教父》剧本 THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I ... 文档格式:PDF | 页数:169 | 浏览次数:99 | 《教父》剧本 THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel b",
          "siteName": "道客巴巴",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.doc88.com/p-199104575941.html",
          "datePublished": "2012-04-22T03:06:03+08:00",
          "dateLastCrawled": "2012-04-22T03:06:03Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        }
      ],
      "someResultsRemoved": true
    },
    "images": {
      "id": null,
      "readLink": null,
      "webSearchUrl": null,
      "value": [
        {
          "webSearchUrl": null,
          "name": null,
          "thumbnailUrl": "https://banbao.chazidian.com/uploadfile/2016/0412/20160412035745213.jpg",
          "datePublished": null,
          "contentUrl": "https://banbao.chazidian.com/uploadfile/2016/0412/20160412035745213.jpg",
          "hostPageUrl": "https://banbao.chazidian.com/haibao6429/",
          "contentSize": null,
          "encodingFormat": null,
          "hostPageDisplayUrl": "https://banbao.chazidian.com/haibao6429/",
          "width": 0,
          "height": 0,
          "thumbnail": null
        },
        {
          "webSearchUrl": null,
          "name": null,
          "thumbnailUrl": "https://img1.doubanio.com/view/note/l/public/p72467619.jpg",
          "datePublished": null,
          "contentUrl": "https://img1.doubanio.com/view/note/l/public/p72467619.jpg",
          "hostPageUrl": "https://www.douban.com/note/762242766/",
          "contentSize": null,
          "encodingFormat": null,
          "hostPageDisplayUrl": "https://www.douban.com/note/762242766/",
          "width": 0,
          "height": 0,
          "thumbnail": null
        }
      ],
      "isFamilyFriendly": null
    },
    "videos": null
  }
}
````

### 2.7 博查调用 #4 完整报文（素材来源目录 · 长检索词）

````
----- 博查调用 #4 -----
【请求】
POST https://api.bocha.cn/v1/web-search
Headers:
  Authorization: Bearer sk-ffa****b3b6
  Content-Type: application/json
Body:
{
  "query": "《The Godfather (1972)》素材来源 该视听节目内容在创作时所基于的原始素材来源类型。标记规则如下：a) 应根据视听节目内容的实际改编来源选择对应标签；b) 原创剧本与所有改编类标签互斥，一部作品标记为原创剧本时，不应再标记其他改编来源标签；c) 改编类标签之间可多选，同一视听节目内容基于多种素材来源改编时，应依次标记所有涉及的来源类型；d) 当素材来源不属于已列出的类型时，标记为其他。示例1：电影《流浪地球》的素材来源标签为小说改编。示例2：剧集《庆余年》的素材来源标签为网络文学改编。示例3：电影《我不是药神》的素材来源标签为真实事件改编。示例4：电影《封神第一部》的素材来源标签为民间传说/神话改编。",
  "count": 6,
  "summary": true
}
【响应】HTTP 200
{
  "code": 200,
  "log_id": "d0e515ae74443cd8",
  "msg": null,
  "data": {
    "_type": "SearchResponse",
    "queryContext": {
      "originalQuery": "《The Godfather (1972)》素材来源 该视听节目内容在创作时所基于的原始素材来源类型。标记规则如下：a) 应根据视听节目内容的实际改编来源选择对应标签；b) 原创剧本与所有改编类标签互斥，一部作品标记为原创剧本时，不应再标记其他改编来源标签；c) 改编类标签之间可多选，同一视听节目内容基于多种素材来源改编时，应依次标记所有涉及的来源类型；d) 当素材来源不属于已列出的类型时，标记为其他。示例1：电影《流浪地球》的素材来源标签为小说改编。示例2：剧集《庆余年》的素材来源标签为网络文学改编。示例3：电影《我不是药神》的素材来源标签为真实事件改编。示例4：电影《封神第一部》的素材来源标签为民间传说/神话改编。"
    },
    "webPages": {
      "webSearchUrl": "https://bochaai.com/search?q=《The Godfather (1972)》素材来源 该视听节目内容在创作时所基于的原始素材来源类型。标记规则如下：a) 应根据视听节目内容的实际改编来源选择对应标签；b) 原创剧本与所有改编类标签互斥，一部作品标记为原创剧本时，不应再标记其他改编来源标签；c) 改编类标签之间可多选，同一视听节目内容基于多种素材来源改编时，应依次标记所有涉及的来源类型；d) 当素材来源不属于已列出的类型时，标记为其他。示例1：电影《流浪地球》的素材来源标签为小说改编。示例2：剧集《庆余年》的素材来源标签为网络文学改编。示例3：电影《我不是药神》的素材来源标签为真实事件改编。示例4：电影《封神第一部》的素材来源标签为民间传说/神话改编。",
      "totalEstimatedMatches": 10000000,
      "value": [
        {
          "id": "https://api.bochaai.com/v1/#WebPages.0",
          "name": "注明参考文件的来源.doc_淘豆网",
          "url": "https://www.taodocs.com/p-224640622.html",
          "displayUrl": "https://www.taodocs.com/p-224640622.html",
          "snippet": "文档列表 文档介绍 注明参考资料的来源(DocumentingSources)注明参考资料的来源有几个目的:一是为了避免抄袭或剽窃行为;二是可以提供资料信息,提高读者查阅效率;(notes)和写参考文",
          "summary": "文档列表 文档介绍 注明参考资料的来源(DocumentingSources)注明参考资料的来源有几个目的:一是为了避免抄袭或剽窃行为;二是可以提供资料信息,提高读者查阅效率;(notes)和写参考文献,并且要遵循MLA或APA(AmericanPsychologicalAssociation)(WritingExplanationNotes)注释的功能主要表现在两个方面:一是对论文中的某个要点、术语或观点进行进一步解释或说明,(称为ExplanationNotes).例如:文档收集自网络,仅用于个人学****论文原文)TheVolsteadActprovidedforenforcementoftheEighteenthAmendmentbyempoweringfederalagentstoprosecutebootleggersandotherviolators.1文档收集自网络,仅用于个人学****注释)1Thelaw,passedin1919,wasnamedforitssponsor,AndrewJosephVolstead,,仅用于个人学****二是引导读者参阅与论文相关的文献资料(称为ReferenceNotes),例如:(论文原文)otions.4文档收集自网络,仅用于个人学****注释)4ountofTwain’sopinionofScott,,MarkTwainasCritic(Baltimore:JohnsHopkingUP,1967)148-149文档收集自网络,仅用于个人学****从位置上看,注释可分为脚注(footnotes)和尾注(endnotes),脚注位于当页的下端,,仅用于个人学****如果是书的话,应该依次写出作者(或编者)、作品(斜体或下划线)、出版城市、出版社(简化形式)、出版年份、页码;如果是杂志中的某篇文章,则应依次写出作者、文章",
          "siteName": "淘豆网",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.taodocs.com/p-224640622.html",
          "datePublished": "2019-03-31T22:29:29+08:00",
          "dateLastCrawled": "2019-03-31T22:29:29Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.1",
          "name": "素材来源要正规,以下不允许的是?()_考题宝",
          "url": "http://www.educity.cn/souti/2abrk3zd.html",
          "displayUrl": "http://www.educity.cn/souti/2abrk3zd.html",
          "snippet": "A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 答案 查看答案 第1题 素材来源要正规,以下不",
          "summary": "A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 答案 查看答案 第1题 素材来源要正规,以下不允许的是?()(2024) A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 点击查看答案 第2题 以下满足原创标准的是?() A.模仿他人的视频剪辑思路,对同一个作品自己再剪辑一遍 B.自己制定视频主题,并收集素材,完成独创作品 C.利用他人视频素材,仅调整片段的顺序 D.下载国外视频内容,仅进行翻译、制作出字幕 点击查看答案 第3题 以下满足原创标准的是?() A.下载西瓜视频/今日头条平台内其他作者的视频,作为我自己的内容原创发布 B.下载其他平台的视频,并上传到西瓜 C.上传我自己拍摄的、我本人出镜的视频 D.将多段他人视频,拼接在一起后上传 点击查看答案 第4题 小宇经常逛一些图片的论坛,尤其是昵图网、千图网,看到合适的会进行购买下载,并使用在自己的淘宝店铺里,但是收到淘宝消息提示自己因为从这些素材网站上下载的图片涉嫌盗图,遇到这样的情况,小宇合理的做法是? A.联系素材网站,请求帮助出示原图进行举证 B.举证上传素材网站下载的截图证明,并在备注里说明自己的图片是从素材网中下载使用,帮助淘宝提供更多资料 C.自己花钱下载的图片,所以收到的举报信息是恶意的,要求淘宝撤销处罚 D.自己花钱下载的图片,不用配合举证,商品删除后再重新上架就好了 点击查看答案 第5题 以下哪种视频会被判中等警告() A.上传与房源无关的视频 B.上传经过后期PS剪辑、画面倒置的视频 C.上传与室内图不符的视频 D.上传音频与画面不一致的视频 点击查看答案 第6题 某同学要制作关于社会实践活动",
          "siteName": "希赛网",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=http://www.educity.cn/souti/2abrk3zd.html",
          "datePublished": "2024-07-10T16:54:08+08:00",
          "dateLastCrawled": "2024-07-10T16:54:08Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.2",
          "name": "动画剧本的构思ppt课件 - 豆丁网",
          "url": "https://www.docin.com/p-2722937967.html",
          "displayUrl": "https://www.docin.com/p-2722937967.html",
          "snippet": "学习目标:逐步学会用开放性思维搜集素材,构思动画剧本学习内容:1、动画剧本的选材学习建议:1、养成在平时生活中搜集、积累素材的良好习素材”一词来源于拉丁文materal,意为“物质的”,也作原料、资料",
          "summary": "学习目标:逐步学会用开放性思维搜集素材,构思动画剧本学习内容:1、动画剧本的选材学习建议:1、养成在平时生活中搜集、积累素材的良好习素材”一词来源于拉丁文materal,意为“物质的”,也作原料、资料等意的解释。作为动画剧本的“素材”是指,作者从现实生活中收集到的、未经整理加工的、感性的、分散的原始材料。这些材料为动画剧本的创作提供了基础和源泉。2.1动画剧本的素材三是文字与实物资料2.1.1素材的来源素材说到底就是我们生活的积累,可以说,素材就在我们的身边,只要大家善于发现,积极思考、主动记录、善于想象和联想,就可以形成我们素材积累的基石。个人直接的生活体验对创作十分重要如:经典戏剧《哈姆雷特》的故事植入非洲大草原的狮群,形成的动画电影《狮子王》;由《黑客帝国》的异想世界发展而来的《黑客帝国动画版》九部动画短片;现实题材《儿时的点点滴滴》改编自漫画,这些影片都是在小说、戏剧、电影等艺术作品中吸取营养,激发创作灵感。例如创作具有典型神话色彩的动画片《东方神话》时,创作人员对伏羲故里甘肃天水伏羲文化研究专家进行了深入的访谈,向他们了解有关伏羲文化的故事和传说,并在天水当地深入群众,搜寻伏羲的故事,并根据当地的古代绘画、雕塑、建筑等资料,塑造了人物和场景。第五级动画片《生活点点滴滴》又叫《岁月的童话》不是所有的素材都是可以拿来用的,所以当我们拥有一些素材时,要进行筛选,需要整理、加工、有所突破。剧作者要构建一个合理的虚构世界,并从掌握的一些“事实”或“事件”中提炼出合理的“真实”,让这种“真实”感动自己、感动别人。反面表现第10题材就是剧作者在收集整理的基础上选择、取舍、剪裁、提炼加工而在动画作品中得以采用的素材。广义的题材指剧本所反映的内容、性质和范围。因此,题材按照不同的标准分类,就有不同的分类结果。第11第五级按照时代来划分:有现实题材如韩国动画短片《父亲(Father)",
          "siteName": "豆丁网",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.docin.com/p-2722937967.html",
          "datePublished": "2021-07-28T05:05:35+08:00",
          "dateLastCrawled": "2021-07-28T05:05:35Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.3",
          "name": "素材来源要正规,以下不允许的是?()_考题宝",
          "url": "https://www.educity.cn/souti/2abrk3zd.html",
          "displayUrl": "https://www.educity.cn/souti/2abrk3zd.html",
          "snippet": "A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 答案 查看答案 第1题 素材来源要正规,以下不",
          "summary": "A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 答案 查看答案 第1题 素材来源要正规,以下不允许的是?()(2024) A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 点击查看答案 第2题 以下满足原创标准的是?() A.模仿他人的视频剪辑思路,对同一个作品自己再剪辑一遍 B.自己制定视频主题,并收集素材,完成独创作品 C.利用他人视频素材,仅调整片段的顺序 D.下载国外视频内容,仅进行翻译、制作出字幕 点击查看答案 第3题 以下满足原创标准的是?() A.下载西瓜视频/今日头条平台内其他作者的视频,作为我自己的内容原创发布 B.下载其他平台的视频,并上传到西瓜 C.上传我自己拍摄的、我本人出镜的视频 D.将多段他人视频,拼接在一起后上传 点击查看答案 第4题 小宇经常逛一些图片的论坛,尤其是昵图网、千图网,看到合适的会进行购买下载,并使用在自己的淘宝店铺里,但是收到淘宝消息提示自己因为从这些素材网站上下载的图片涉嫌盗图,遇到这样的情况,小宇合理的做法是? A.联系素材网站,请求帮助出示原图进行举证 B.举证上传素材网站下载的截图证明,并在备注里说明自己的图片是从素材网中下载使用,帮助淘宝提供更多资料 C.自己花钱下载的图片,所以收到的举报信息是恶意的,要求淘宝撤销处罚 D.自己花钱下载的图片,不用配合举证,商品删除后再重新上架就好了 点击查看答案 第5题 以下哪种视频会被判中等警告() A.上传与房源无关的视频 B.上传经过后期PS剪辑、画面倒置的视频 C.上传与室内图不符的视频 D.上传音频与画面不一致的视频 点击查看答案 第7题 以下满足原创标准的是?()",
          "siteName": "希赛网",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.educity.cn/souti/2abrk3zd.html",
          "datePublished": "2024-07-10T12:37:25+08:00",
          "dateLastCrawled": "2024-07-10T12:37:25Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        },
        {
          "id": "https://api.bochaai.com/v1/#WebPages.4",
          "name": "素材清单归集与分类标注办法 - 专题 - 产业新闻网---(中经视觉旗下重点新闻网站)",
          "url": "https://www.zgshwz.com.cn/html/2026/zhuanti_1208/109012.html",
          "displayUrl": "https://www.zgshwz.com.cn/html/2026/zhuanti_1208/109012.html",
          "snippet": "专题素材分散在采访记录、现场笔记、查阅资料和补充材料里,需要归集到一份清单上。素材清单按专题方向分组,每条注明来源环节、材料形式、主要内容要点。归集时先把散落的记录收拢齐,采访笔记、录音转写、现场照片",
          "summary": "专题素材分散在采访记录、现场笔记、查阅资料和补充材料里,需要归集到一份清单上。素材清单按专题方向分组,每条注明来源环节、材料形式、主要内容要点。归集时先把散落的记录收拢齐,采访笔记、录音转写、现场照片说明各归各位,避免写稿时东找西找。清单跟着素材增加持续更新,不是做完采访才补。材料收到一条就登记一条,时间长了再回头凭记忆补,容易漏掉细节。\n分类标注按环节进行。专题涉及的流程环节先列出来,每条素材归入对应环节;同一环节下再区分事实做法、现场细节、背景说明几类。标注写清素材可用在什么位置,是作为主干内容还是补充细节。材料之间互相矛盾的地方单独标出,留待核对后再采用;拿不准的素材先搁置,不贸然写进稿子。分类标签在全组内保持一致,不同人整理出来的材料能归到同一栏目下。\n素材保管注意完整性与可追溯。记录文件命名按专题与环节编排,存放目录分清楚;电子文件做备份,纸质笔记扫描留存。采访中得到的细节注明来自哪次采访、哪个环节,写作引用时能回溯出处。素材清单与实际材料对应得上,调取时按标注就能找到,不用逐条翻原始记录。原始记录不随意删改,修改意见另存标注,保留最初说法以便对照。\n归集过程中常见几种问题。素材只堆在一起不分类,写稿时找不到对应环节;标注过简,事后看不懂当时记的要点;重复材料没有合并,清单越积越长。做法是分类随收集随做,标注写清要点与出处;重复内容合并保留一份;过时或失效的材料从清单中移除。素材量较大时分组管理,每人整理自己采回来的部分。合并重复材料时保留信息最完整的一份,其余注明来源。\n写作前对照清单通读一遍。看各环节素材是否均衡,哪一环材料厚实、哪一环还单薄;单薄环节列入补充采集,能补的补上,补不上的在写作中不硬写。素材之间的衔接点标出来,哪些内容可以前后呼应。清单随写作进度勾选使用情况,已用、待用、弃用分别标注,避免同一段素材反复使用或遗漏。通读时把素材中口语化的表达标出",
          "siteName": "中国产业新闻网",
          "siteIcon": "https://th.bochaai.com/favicon?domain_url=https://www.zgshwz.com.cn/html/2026/zhuanti_1208/109012.html",
          "datePublished": "2026-12-08T11:24:32+08:00",
          "dateLastCrawled": "2026-12-08T11:24:32Z",
          "cachedPageUrl": null,
          "language": null,
          "isFamilyFriendly": null,
          "isNavigational": null
        }
      ],
      "someResultsRemoved": true
    },
    "images": null,
    "videos": null
  }
}
````

### 2.8 响应归一与去重

- [bocha_search.py](../../src/tagplatform/capabilities/tools/bocha_search.py) `_normalize_page`：正文优先取 `summary`，为空取 `snippet`；`dateLastCrawled` 去掉 `Z` 后缀换算 `+08:00`；
- [search.py](../../src/tagplatform/capabilities/tools/search.py)：`SearchHit.text` 截断至 600 字（`_MAX_TEXT_CHARS`），按 URL 去重；
- [producer.py](../../src/tagplatform/services/generation/websearch/producer.py) `_collect_hits`：按检索词顺序合并去重，每目录最多 8 条（`_MAX_HITS_PER_DIR`）。

本例去重结果：

- 获奖目录 8 条 = 调用 #1 的 6 条 + 调用 #2 新增 2 条（ichacha 词典、doc88 影视类奖项）；
- 素材来源目录 8 条 = 调用 #3 的 6 条 + 调用 #4 新增 2 条（淘豆网、考题宝）。

## 3. 第 2 步：LLM 生成（2 次调用）

请求经 [client.py](../../src/tagplatform/capabilities/llm/client.py) `OpenAIClient` 发出（OpenAI SDK，`stream=True` 逐 chunk 累积 content；`response_format={'type':'json_object'}`，
网关不支持时自动降级重试，本例未触发）。统一参数：`model=Qwen3.8-27B`、`temperature=0.7`、单条 user message、`max_tokens`/`extra_body` 未设置。
LLM 请求 URL 由 SDK 按配置内部构造（探针在传输层只记录了请求体）；按当前 `.env` 配置，真实端点为 `http://9.15.147.3:1080/v1/chat/completions`，
鉴权为本地网关占位 key（`Bearer local`）。网关响应中 `usage` 为空对象（未返回 token 统计）。

prompt 结构（[prompts.py](../../src/tagplatform/services/generation/websearch/prompts.py)，版本 `websearch-v2`，首行标记 `## 联网搜索标签生成`）：

```
## 联网搜索标签生成            ← WEBSEARCH_MARKER
角色两行（只依据影片名称与联网检索资料，不得编造/硬凑）
## 影片
《影片标题》
## 目标目录
目录名
目录说明：{目录描述全文}
## 联网检索资料                ← 去重后的 ≤8 条，每行：- [n] 标题｜正文（URL），正文已 600 字截断
## 标签产出规则                ← a) 名称完整可读；b) 一项事实一条；c) 无依据输出空数组
── newword 追加 ──  ## 新词生成规则 + 输出 {"tags":[{"name","reason"}]}
── classify 追加 ── ## 分类规则 + ## 候选标签清单（- 候选标签：{tag_id}｜{tag_name}）+ 输出 {"tags":[{"tag_id","reason"}]}
```

### 3.1 LLM 调用 #1 完整报文（newword · 获奖情况/荣誉）

请求 messages[0].content 即完整 prompt；响应为客户端 stream 累积后还原的完整 JSON
（`choices[0].message.content` 内是 LLM 输出的标签 JSON 原文，13 条奖项）：

````
----- LLM 调用 #1 -----
【请求】
model: Qwen3.8-27B
temperature: 0.7
response_format: {'type': 'json_object'}
extra_body: None
max_tokens: None
messages:
[
  {
    "role": "user",
    "content": "## 联网搜索标签生成\n你是影视内容标签专家。本任务只依据影片名称与联网检索资料，为指定\n标签目录产出标签。不得凭猜测编造，也不得为凑数硬凑。\n\n## 影片\n《The Godfather (1972)》\n\n## 目标目录\n获奖情况/荣誉\n\n目录说明：用来标记该视听节目内容所获得的各类奖项/荣誉的全称，涵盖国内外省级以上、国家级协会或机构以及国际专业组织颁发的奖项。标记规则如下：a) 每项奖项/荣誉应标记其完整名称，包括颁奖机构、届次（如有）和具体奖项名称；b) 同一视听节目获得多项奖项/荣誉时，应依次标记，每项作为一条独立的标签值。示例1：电影《夺冠》的获奖情况/荣誉标签值为第33届中国电影金鸡奖最佳故事片奖。示例2：电影《寄生虫》的获奖情况/荣誉标签值为第92届奥斯卡金像奖最佳影片、第72届戛纳电影节金棕榈奖。示例3：《我，就是中国》的获奖情况/荣誉标签值为国家广播电视总局2021年度优秀网络视听作品推选活动优秀作品。\n\n## 联网检索资料\n- [1] 【精品】001教父 - 道客巴巴｜【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获美国国家评论协会 1972 年最佳男配角奖。 导演: (弗朗西斯· 福特· 科波拉 Francis For... 文档格式:TXT | 页数:6 | 浏览次数:3 | 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 （https://www.doc88.com/p-4197040504743.html）\n- [2] 历年获奖电影（Award-winning films of the year）.doc｜历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lord of The Rings III: Return of The King 4. 8.8 The Godfather: Part II (1974) 68,829 Godfather II 5. 8.8 Shichinin no samurai (1954) 30,139 6. 8.7 Casablanca (1942) 64,227 Casablanca/north African espionage 7. 8.7 Schindler s List (1993) 94,598 Schindler List/shutras List 8.8.7 The Rings: The Fellowship of The Ring (2001) 1（https://m.book118.com/html/2017/0721/123382283.shtm）\n- [3] 历年获奖电影(Award-winning films of the year) - 道客巴巴｜下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lord of The Rings III: Return of The King 4. 8.8 The Godfather: Part II (1974) 68,829 Godfather II 5. 8.8 Shichinin no samurai (1954) 30,139 6. 8.7 Casablanca (1942) 64,227 Casablanca/north African espionage 7. 8.7 Schindler \"... 文档格式:DOC | 页数:21 | 浏览次数:2 | 历年获奖电影(Award-winning films of the year) Movie MDB25（https://www.doc88.com/p-4793538702863.html）\n- [4] The Godfather (1972) - Reference View - IMDb｜(original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Oscars. Another 27 wins & 31 nominations. Photos and Videos Cast verified as complete Edit Don Vito Corleone Michael Corleone Sonny Corleone Clemenza (as Richard Castellano) Capt. McCluskey Jack Woltz Kay Adams Sal Tessio Connie Corleone Rizzi Carlo Rizzi Fredo Corleone Johnny Fontane Mama Corleone Luca Brasi Paulie Gatto Mo（https://www.imdb.com/title/tt0068646/reference）\n- [5] 历年获奖电影(Award-winning films).doc｜历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (2001) 56480 天使爱美丽 / 艾蜜莉的异想世界27. 8.5 C was a volta il West (1968) 西部往事 15910 狂沙十万里 / / 万里狂沙万里愁28. 8.5 the Silence of the Lambs)/ 火车怪客92. 8.2 the general 6365 将军号 (1927)93. 8.2 the great 9847 大独裁者 gambiensis (1940)94. 8.1 nuovo cinema paradiso (1989) 13328 天堂电影院 / 星光伴我心 / 新天堂乐园95. 8.1 wo hu cang long (2000), youve got to give （https://max.book118.com/html/2018/0614/172508848.shtm）\n- [6] 奥斯卡最佳影片你知道有哪些吗? - 今日头条｜获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年获奖,导演罗伯特·泽米吉斯 罗伯特·泽米吉斯执导的一部励志电影,讲述了一个智商只有75的阿拉巴马州傻瓜阿甘的传奇人生。 《飞越疯人院》(One Flew Over the C...) 1975年获奖,导演米洛斯·福曼 米洛斯·福曼执导的一部经典电影,讲述了一个反叛的疯人院病人的故事,揭示了社会制度和人性的问题。 《泰坦尼克号》(Titanic) 1997年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演詹姆斯·卡梅隆 詹姆斯·卡梅隆执导的一部史诗爱情电影,以1912年泰坦尼克号沉船事件为背景,讲述了处于不同阶层的两个人抛弃世俗的偏见坠入爱河,最终杰克把生存的机会让给了露丝的感人故事。 文章素材源自网络,如有侵权,请联系删除。（https://www.toutiao.com/article/7337228396919194146/）\n- [7] academy honorary award｜奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名单; 奥斯卡最佳原创音乐奖; 美国电影艺术学院金像奖; 学术奖; 学院奖; 艺术成就奖 academy award for best actor  奥斯卡影帝; 奥斯卡最佳男主角奖 academy award for best actress  奥斯卡影后; 奥斯卡最佳女主角奖 academy award for best director  奥斯卡最佳导演奖 academy award for best picture  奥斯卡最佳影片奖 academy award for directing  奥斯卡最佳导演奖 academy award for literature  文学院奖 academy award-winning  奥斯卡奖获（http://www.ichacha.net/academy%20honorary%20award.html）\n- [8] 影视类奖项 - 道客巴巴｜下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影等表决揭晓后进行授奖仪式。由... 文档格式:PDF | 页数:5 | 浏览次数:55 | 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影等表决揭晓后进行授奖仪式。由名演（https://www.doc88.com/p-957296105181.html）\n\n## 标签产出规则\na) 标签名称须完整、可直接读，含必要的限定信息（机构、届次、年份等，如有）；\nb) 一项事实一条标签，多项时逐条分别输出；\nc) 检索资料里没有依据时输出空数组，不要凭空编造。\n\n## 新词生成规则\n目录下暂无既有标签，为该作品生成贴合上述目录说明的新标签；\n每条新词一个独立标签值，名称写完整（含机构、届次/年份等\n可核验信息，如有）。\n\n## 输出格式\n只输出一个 JSON 对象：\n{\"tags\": [{\"name\": \"标签全称\", \"reason\": \"一句话依据\"}]}\n没有可输出的标签用空数组。不要输出任何其他文字。"
  }
]
【响应】
{
  "choices": [
    {
      "message": {
        "content": "{\n\"tags\": [\n{\n\"name\": \"第45届奥斯卡金像奖最佳影片\",\n\"reason\": \"依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳电影大奖。\"\n},\n{\n\"name\": \"第45届奥斯卡金像奖最佳男主角\",\n\"reason\": \"依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳男演员大奖。\"\n},\n{\n\"name\": \"第45届奥斯卡金像奖最佳改编剧本\",\n\"reason\": \"依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳编剧大奖。\"\n},\n{\n\"name\": \"美国国家电影保护局1990年国家影片登记奖\",\n\"reason\": \"依据检索资料[1]，该片获美国国家电影保护局1990年国家影片登记奖。\"\n},\n{\n\"name\": \"第30届金球奖最佳剧情类电影\",\n\"reason\": \"依据检索资料[1]，该片获1973年第30届金球奖最佳电影(剧情类)大奖。\"\n},\n{\n\"name\": \"第30届金球奖最佳导演\",\n\"reason\": \"依据检索资料[1]，该片获1973年第30届金球奖最佳导演大奖。\"\n},\n{\n\"name\": \"第30届金球奖最佳编剧\",\n\"reason\": \"依据检索资料[1]，该片获1973年第30届金球奖最佳编剧大奖。\"\n},\n{\n\"name\": \"第30届金球奖最佳男主角\",\n\"reason\": \"依据检索资料[1]，该片获1973年第30届金球奖最佳男演员大奖。\"\n},\n{\n\"name\": \"第30届金球奖最佳电影歌曲\",\n\"reason\": \"依据检索资料[1]，该片获1973年第30届金球奖最佳电影歌曲大奖。\"\n},\n{\n\"name\": \"英国学院奖1973年最佳电影音乐奖\",\n\"reason\": \"依据检索资料[1]，该片获英国学院奖1973年最佳电影音乐奖。\"\n},\n{\n\"name\": \"美国影评人协会1973年最佳男演员奖\",\n\"reason\": \"依据检索资料[1]，该片获美国影评人协会1973年最佳男演员奖。\"\n},\n{\n\"name\": \"纽约影评人协会1972年最佳男配角奖\",\n\"reason\": \"依据检索资料[1]，该片获纽约影评人协会1972年最佳男配角奖。\"\n},\n{\n\"name\": \"美国国家评论协会1972年最佳男配角奖\",\n\"reason\": \"依据检索资料[1]，该片获美国国家评论协会1972年最佳男配角奖。\"\n}\n]\n}"
      },
      "finish_reason": "stop"
    }
  ],
  "usage": {},
  "model": "Qwen3.8-27B",
  "response_model": "qwen3.8-27b"
}
````

### 3.2 LLM 调用 #2 完整报文（classify · 素材来源）

与 #1 的差异：目标目录换成素材来源（目录说明不同、检索资料换成该目录的 8 条），
规则段换成分类规则 + 14 行候选标签清单，输出契约为 `tag_id`。响应命中 `tag_7cca4f99`（小说改编）：

````
----- LLM 调用 #2 -----
【请求】
model: Qwen3.8-27B
temperature: 0.7
response_format: {'type': 'json_object'}
extra_body: None
max_tokens: None
messages:
[
  {
    "role": "user",
    "content": "## 联网搜索标签生成\n你是影视内容标签专家。本任务只依据影片名称与联网检索资料，为指定\n标签目录产出标签。不得凭猜测编造，也不得为凑数硬凑。\n\n## 影片\n《The Godfather (1972)》\n\n## 目标目录\n素材来源\n\n目录说明：该视听节目内容在创作时所基于的原始素材来源类型。标记规则如下：a) 应根据视听节目内容的实际改编来源选择对应标签；b) 原创剧本与所有改编类标签互斥，一部作品标记为原创剧本时，不应再标记其他改编来源标签；c) 改编类标签之间可多选，同一视听节目内容基于多种素材来源改编时，应依次标记所有涉及的来源类型；d) 当素材来源不属于已列出的类型时，标记为其他。示例1：电影《流浪地球》的素材来源标签为小说改编。示例2：剧集《庆余年》的素材来源标签为网络文学改编。示例3：电影《我不是药神》的素材来源标签为真实事件改编。示例4：电影《封神第一部》的素材来源标签为民间传说/神话改编。\n\n## 联网检索资料\n- [1] 教父电影海报_教父电影海报设计_教父电影海报素材 - 海报网｜教父 The Godfather (1972) 导演: 弗朗西斯·福特·科波拉 编剧: 马里奥·普佐 / 弗朗西斯·福特·科波拉 主演: 马龙·白兰度 / 阿尔·帕西诺 / 詹姆斯·凯恩 /罗伯特·杜瓦尔 / 黛安·基顿 类型: 剧情 / 犯罪 制片国家/地区: 美国 语言: 英语 / 意大利语 / 拉丁语 上映日期: 1972-03-15(纽约首映) / 1972-03-24(美国) 片长: 175 分钟 又名: Mario Puzo's The Godfather 教父的剧情简介 40年代的美国,“教父”维托·唐·柯里昂(马龙·白兰度 饰)是黑手党柯里昂家族的首领,带领家族从事非法的勾当,但同时他也是许多弱小平民的保护神,深得人们爱戴。 因为拒绝了毒枭索洛索的毒品交易要求,柯里昂家族和纽约其他几个黑手党家族的矛盾激化。圣诞前夕,索洛索劫持了“教父”的参谋汤姆,并派人暗杀“教父”;因为内奸的出卖,“教父”的大儿子逊尼被仇家杀害;小儿子麦克(阿尔·帕西诺 饰)也被卷了进来,失去爱妻。黑手党家族之间的矛盾越来越白热化。 年老的“教父”面对丧子之痛怎样统领全局?黑手党之间的仇杀如何落幕?谁是家族的内奸?谁又能够成为新一代的“教父”? 血雨腥风和温情脉脉,在这部里程碑式的黑帮史诗巨片里真实上演。 以上就是查字典板报网小编整理的全部内容,想要看更多精彩内容,也请大家继续支持查字典板报网。（https://banbao.chazidian.com/haibao6429/）\n- [2] godfather｜THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I gave her freedom, but -- I taught her never to dishonor her family. She found a boyfriend; not an Italian. She we（https://www.douban.com/note/293572267/）\n- [3] The Valachi Papers (1972) - User reviews - IMDb｜51 reviews Hide spoilers Review One of the other reviewers to The Valachi Papers makes the suggestion through his review heading that \"It probably didn't help that this came out the same year as The Godfather\". Ironically the release of The Valachi Papers was brought forward to 1972 from its original 1973, to cash in on the huge publicity and general buzz The Godfather was creating world wide. Because of such an occurrence it's difficult not to compare and contrast both films, especially since their me, their main point of difference as the above reviewer again correctly points out, is that Th（https://www.imdb.com/title/tt0068341/reviews/）\n- [4] 电影《教父》英文剧本 - 道客巴巴｜下载积分: 700 内容提示: THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I gave her freedom,... 文档格式:PDF | 页数:247 | 浏览次数:155 | THE GODFATHER (1972) transcript includes the （https://www.doc88.com/p-898241348442.html）\n- [5] IMDB002-DOUBAN022.教父.The.Godfather.1972.BDRip.2Audio.MiniSD-TLF｜盗亦有道,出来混的总是要还的。 人脉 我能 锣鼓喧天,人山人海 美女 全家福 好莱坞 豪宅 自由女神 Johnny 开咬 喷洒 Mike在西西里岛上感觉闲着也是闲着,先把婚结了吧-_-! 西西里风情 婚礼 Kay 强尼喋血 汽车炸弹 美国意大利黑手党全国代表大会 躲不开爱 太子监国 教堂 Godfather 撒谎不眨眼 Don!（https://www.douban.com/note/762242766/）\n- [6] 美国经典电影《教父》英文剧本 - 道客巴巴｜下载积分: 900 内容提示: 《教父》剧本 THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I ... 文档格式:PDF | 页数:169 | 浏览次数:99 | 《教父》剧本 THE GODFATHER (1972) transcript includes the miss（https://www.doc88.com/p-199104575941.html）\n- [7] 注明参考文件的来源.doc_淘豆网｜文档列表 文档介绍 注明参考资料的来源(DocumentingSources)注明参考资料的来源有几个目的:一是为了避免抄袭或剽窃行为;二是可以提供资料信息,提高读者查阅效率;(notes)和写参考文献,并且要遵循MLA或APA(AmericanPsychologicalAssociation)(WritingExplanationNotes)注释的功能主要表现在两个方面:一是对论文中的某个要点、术语或观点进行进一步解释或说明,(称为ExplanationNotes).例如:文档收集自网络,仅用于个人学****论文原文)TheVolsteadActprovidedforenforcementoftheEighteenthAmendmentbyempoweringfederalagentstoprosecutebootleggersandotherviolators.1文档收集自网络,仅用于个人学****注释)1Thelaw,passedin1919,wasnamedforitssponsor,AndrewJosephVolstead,,仅用于个人学****二是引导读者参阅与论文相关的文献资料(称为ReferenceNotes),例如:(论文原文)otions.4文档收集自网络,仅用于个人学****注释)4ountofTwain’sopinionofScott,,MarkTwaina（https://www.taodocs.com/p-224640622.html）\n- [8] 素材来源要正规,以下不允许的是?()_考题宝｜A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 答案 查看答案 第1题 素材来源要正规,以下不允许的是?()(2024) A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 点击查看答案 第2题 以下满足原创标准的是?() A.模仿他人的视频剪辑思路,对同一个作品自己再剪辑一遍 B.自己制定视频主题,并收集素材,完成独创作品 C.利用他人视频素材,仅调整片段的顺序 D.下载国外视频内容,仅进行翻译、制作出字幕 点击查看答案 第3题 以下满足原创标准的是?() A.下载西瓜视频/今日头条平台内其他作者的视频,作为我自己的内容原创发布 B.下载其他平台的视频,并上传到西瓜 C.上传我自己拍摄的、我本人出镜的视频 D.将多段他人视频,拼接在一起后上传 点击查看答案 第4题 小宇经常逛一些图片的论坛,尤其是昵图网、千图网,看到合适的会进行购买下载,并使用在自己的淘宝店铺里,但是收到淘宝消息提示自己因为从这些素材网站上下载的图片涉嫌盗图,遇到这样的情况,小宇合理的做法是? A.联系素材网站,请求帮助出示原图进行举证 B.举证上传素材网站下载的截图证明,并在备注里说明自己的图片是从素材网中（http://www.educity.cn/souti/2abrk3zd.html）\n\n## 标签产出规则\na) 标签名称须完整、可直接读，含必要的限定信息（机构、届次、年份等，如有）；\nb) 一项事实一条标签，多项时逐条分别输出；\nc) 检索资料里没有依据时输出空数组，不要凭空编造。\n\n## 分类规则\n只能从下方候选清单里选，输出其 tag_id；清单里没有能准确描述\n该作品的候选时，tags 必须是空数组，不要新造名称。\n\n## 候选标签清单\n- 候选标签：tag_2ca24a0d｜原创剧本\n- 候选标签：tag_7cca4f99｜小说改编\n- 候选标签：tag_dd855b79｜网络文学改编\n- 候选标签：tag_540dc2b7｜漫画改编\n- 候选标签：tag_ce11ba19｜动画改编\n- 候选标签：tag_41bea296｜游戏改编\n- 候选标签：tag_2997eff2｜真实事件改编\n- 候选标签：tag_3d6e45cc｜真实人物传记改编\n- 候选标签：tag_9386ed95｜历史文献/史料改编\n- 候选标签：tag_3dee08d7｜舞台剧改编\n- 候选标签：tag_66829979｜音乐/歌曲衍生\n- 候选标签：tag_93fcd9eb｜影视作品改编\n- 候选标签：tag_914ed46f｜民间传说/神话改编\n- 候选标签：tag_a1643795｜短视频/网络视频改编\n\n## 输出格式\n只输出一个 JSON 对象：\n{\"tags\": [{\"tag_id\": \"候选清单里的 tag_id\", \"reason\": \"一句话依据\"}]}\n没有可输出的标签用空数组。不要输出任何其他文字。"
  }
]
【响应】
{
  "choices": [
    {
      "message": {
        "content": "{\"tags\": [{\"tag_id\": \"tag_7cca4f99\", \"reason\": \"剧本开头明确标注“Based on the novel by Mario Puzo”，即改编自马里奥·普佐的小说《教父》。\"}]}"
      },
      "finish_reason": "stop"
    }
  ],
  "usage": {},
  "model": "Qwen3.8-27B",
  "response_model": "qwen3.8-27b"
}
````

## 4. 第 3 步：响应解析与校验（parse.py）

[parse.py](../../src/tagplatform/services/generation/websearch/parse.py) 对每次 LLM 响应执行：

- 契约：单目录一个 JSON 对象 `{"tags":[...]}`；结构不符抛 `LLMParseError`，由 producer `_ask` 附加重试提示（`WEBSEARCH_RETRY_HINT`）最多重试 2 次——本例 2 次调用均一次解析成功（audit 中 `parse_retried=false`）；
- classify：`tag_id` 必须命中候选清单，未命中整条丢弃；
- newword：`name` ≤200 字、剔除占位文本、同名去重；
- `reason` 落库前截断 200 字（`_MAX_REASON_CHARS`，本例未触发）；
- 单条畸形丢弃并计数 `parse_dropped`（本例两次均为 0）。

LLM 原始输出全文（`llm_raw`）与解析统计见第 6 节 audit 各目录条目。

## 5. 第 4 步：最终产出（14 条 ProducedTag）

字段语义（[base.py](../../src/tagplatform/services/generation/base.py)）：

- `origin=generated`：联网搜索新生成；
- `tag_id`：classify 命中时为词表 id；newword 为 `null`（落库后生成新 id）；
- `candidate_description`：即 LLM 给出的一句话依据（reason）；
- `confidence=1.0`：`_CONFIDENCE_WITH_HITS`——联网有命中即满置信，**本模式不做置信度计算**；`relevance_score`/`candidate_type` 为 `null`；
- `evidence`：该目录全部检索命中，`scene_id=web:n`，`description` 为 `《影片》— 正文` 截断 300 字（`_MAX_EVIDENCE_CHARS`），带 `url`。

产出概览：

| # | 目录 | 任务 | 标签 | tag_id | confidence |
| --- | --- | --- | --- | --- | --- |
| 1 | 属性类标签/获奖情况/荣誉 | newword | 第45届奥斯卡金像奖最佳影片 | `null（新词）` | 1.0 |
| 2 | 属性类标签/获奖情况/荣誉 | newword | 第45届奥斯卡金像奖最佳男主角 | `null（新词）` | 1.0 |
| 3 | 属性类标签/获奖情况/荣誉 | newword | 第45届奥斯卡金像奖最佳改编剧本 | `null（新词）` | 1.0 |
| 4 | 属性类标签/获奖情况/荣誉 | newword | 美国国家电影保护局1990年国家影片登记奖 | `null（新词）` | 1.0 |
| 5 | 属性类标签/获奖情况/荣誉 | newword | 第30届金球奖最佳剧情类电影 | `null（新词）` | 1.0 |
| 6 | 属性类标签/获奖情况/荣誉 | newword | 第30届金球奖最佳导演 | `null（新词）` | 1.0 |
| 7 | 属性类标签/获奖情况/荣誉 | newword | 第30届金球奖最佳编剧 | `null（新词）` | 1.0 |
| 8 | 属性类标签/获奖情况/荣誉 | newword | 第30届金球奖最佳男主角 | `null（新词）` | 1.0 |
| 9 | 属性类标签/获奖情况/荣誉 | newword | 第30届金球奖最佳电影歌曲 | `null（新词）` | 1.0 |
| 10 | 属性类标签/获奖情况/荣誉 | newword | 英国学院奖1973年最佳电影音乐奖 | `null（新词）` | 1.0 |
| 11 | 属性类标签/获奖情况/荣誉 | newword | 美国影评人协会1973年最佳男演员奖 | `null（新词）` | 1.0 |
| 12 | 属性类标签/获奖情况/荣誉 | newword | 纽约影评人协会1972年最佳男配角奖 | `null（新词）` | 1.0 |
| 13 | 属性类标签/获奖情况/荣誉 | newword | 美国国家评论协会1972年最佳男配角奖 | `null（新词）` | 1.0 |
| 14 | 内容类标签/素材来源 | classify | 小说改编 | `tag_7cca4f99` | 1.0 |

### 5.1 产出报文原文（14 条，未删节）

探针输出的最终 `ProducedTag` 序列化结果，逐条原文：

````json
----- 产出 #1 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "第45届奥斯卡金像奖最佳影片",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳电影大奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳电影大奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #2 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "第45届奥斯卡金像奖最佳男主角",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳男演员大奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳男演员大奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #3 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "第45届奥斯卡金像奖最佳改编剧本",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳编剧大奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳编剧大奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #4 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "美国国家电影保护局1990年国家影片登记奖",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获美国国家电影保护局1990年国家影片登记奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获美国国家电影保护局1990年国家影片登记奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #5 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "第30届金球奖最佳剧情类电影",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获1973年第30届金球奖最佳电影(剧情类)大奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获1973年第30届金球奖最佳电影(剧情类)大奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #6 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "第30届金球奖最佳导演",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获1973年第30届金球奖最佳导演大奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获1973年第30届金球奖最佳导演大奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #7 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "第30届金球奖最佳编剧",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获1973年第30届金球奖最佳编剧大奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获1973年第30届金球奖最佳编剧大奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #8 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "第30届金球奖最佳男主角",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获1973年第30届金球奖最佳男演员大奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获1973年第30届金球奖最佳男演员大奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #9 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "第30届金球奖最佳电影歌曲",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获1973年第30届金球奖最佳电影歌曲大奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获1973年第30届金球奖最佳电影歌曲大奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #10 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "英国学院奖1973年最佳电影音乐奖",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获英国学院奖1973年最佳电影音乐奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获英国学院奖1973年最佳电影音乐奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #11 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "美国影评人协会1973年最佳男演员奖",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获美国影评人协会1973年最佳男演员奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获美国影评人协会1973年最佳男演员奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #12 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "纽约影评人协会1972年最佳男配角奖",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获纽约影评人协会1972年最佳男配角奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获纽约影评人协会1972年最佳男配角奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #13 -----
{
  "origin": "generated",
  "tag_id": null,
  "tag_name": "美国国家评论协会1972年最佳男配角奖",
  "candidate_type": null,
  "candidate_description": "依据检索资料[1]，该片获美国国家评论协会1972年最佳男配角奖。",
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:1",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获",
      "url": "https://www.doc88.com/p-4197040504743.html"
    },
    {
      "scene_id": "web:2",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lo",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm"
    },
    {
      "scene_id": "web:3",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of",
      "url": "https://www.doc88.com/p-4793538702863.html"
    },
    {
      "scene_id": "web:4",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— (original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Os",
      "url": "https://www.imdb.com/title/tt0068646/reference"
    },
    {
      "scene_id": "web:5",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (20",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm"
    },
    {
      "scene_id": "web:6",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年",
      "url": "https://www.toutiao.com/article/7337228396919194146/"
    },
    {
      "scene_id": "web:7",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html"
    },
    {
      "scene_id": "web:8",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影",
      "url": "https://www.doc88.com/p-957296105181.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8448b9e4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "依据检索资料[1]，该片获美国国家评论协会1972年最佳男配角奖。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

````json
----- 产出 #14 -----
{
  "origin": "catalog",
  "tag_id": "tag_7cca4f99",
  "tag_name": "小说改编",
  "candidate_type": null,
  "candidate_description": null,
  "relevance_score": null,
  "confidence": 1.0,
  "evidence": [
    {
      "scene_id": "web:9",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 教父 The Godfather (1972) 导演: 弗朗西斯·福特·科波拉 编剧: 马里奥·普佐 / 弗朗西斯·福特·科波拉 主演: 马龙·白兰度 / 阿尔·帕西诺 / 詹姆斯·凯恩 /罗伯特·杜瓦尔 / 黛安·基顿 类型: 剧情 / 犯罪 制片国家/地区: 美国 语言: 英语 / 意大利语 / 拉丁语 上映日期: 1972-03-15(纽约首映) / 1972-03-24(美国) 片长: 175 分钟 又名: Mario Puzo's The Godfather 教父的剧情简介 40年代的美国,“教父”维托·唐·柯里昂(马龙·白兰度 饰)是",
      "url": "https://banbao.chazidian.com/haibao6429/"
    },
    {
      "scene_id": "web:10",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLA",
      "url": "https://www.douban.com/note/293572267/"
    },
    {
      "scene_id": "web:11",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 51 reviews Hide spoilers Review One of the other reviewers to The Valachi Papers makes the suggestion through his review heading that \"It probably didn't help that this came out the same year as The Godfather\". Ironically the release of The Valachi Papers was brought forward ",
      "url": "https://www.imdb.com/title/tt0068341/reviews/"
    },
    {
      "scene_id": "web:12",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 700 内容提示: THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puz",
      "url": "https://www.doc88.com/p-898241348442.html"
    },
    {
      "scene_id": "web:13",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 盗亦有道,出来混的总是要还的。 人脉 我能 锣鼓喧天,人山人海 美女 全家福 好莱坞 豪宅 自由女神 Johnny 开咬 喷洒 Mike在西西里岛上感觉闲着也是闲着,先把婚结了吧-_-! 西西里风情 婚礼 Kay 强尼喋血 汽车炸弹 美国意大利黑手党全国代表大会 躲不开爱 太子监国 教堂 Godfather 撒谎不眨眼 Don!",
      "url": "https://www.douban.com/note/762242766/"
    },
    {
      "scene_id": "web:14",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 下载积分: 900 内容提示: 《教父》剧本 THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Ma",
      "url": "https://www.doc88.com/p-199104575941.html"
    },
    {
      "scene_id": "web:15",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— 文档列表 文档介绍 注明参考资料的来源(DocumentingSources)注明参考资料的来源有几个目的:一是为了避免抄袭或剽窃行为;二是可以提供资料信息,提高读者查阅效率;(notes)和写参考文献,并且要遵循MLA或APA(AmericanPsychologicalAssociation)(WritingExplanationNotes)注释的功能主要表现在两个方面:一是对论文中的某个要点、术语或观点进行进一步解释或说明,(称为ExplanationNotes).例如:文档收集自网络,仅用于个人学****论文原文)TheVolsteadAc",
      "url": "https://www.taodocs.com/p-224640622.html"
    },
    {
      "scene_id": "web:16",
      "start_ms": 0,
      "end_ms": 0,
      "description": "《The Godfather (1972)》— A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 答案 查看答案 第1题 素材来源要正规,以下不允许的是?()(2024) A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 点击查看答案 第2题 以下满足原创标准的是?() A.模仿他人的视频剪辑思路,对同一个作品自己再剪辑一遍 B.自己制定视频主题,并收集素材,完成独创作品 C.利用他人视频",
      "url": "http://www.educity.cn/souti/2abrk3zd.html"
    }
  ],
  "level": "film",
  "dir_id": "dir_8d0dace4",
  "target_type": "content",
  "target_id": "tt0068646",
  "alias_name": null,
  "generation_reason": "剧本开头明确标注“Based on the novel by Mario Puzo”，即改编自马里奥·普佐的小说《教父》。",
  "evidence_scores": null,
  "candidate_sources": [],
  "web_memes": []
}
````

## 6. audit 完整原文

`WebSearchProducer` 写入 `audit_out` 的完整 audit JSON（含 4 条检索词全文、全部命中、每目录的 `llm_raw` 原始输出与解析统计）：

````json
{
  "mode": "websearch",
  "asset_id": "tt0068646",
  "title": "The Godfather (1972)",
  "provider": "bocha",
  "prompt_version": "websearch-v2",
  "skipped_reason": "",
  "target_dir_count": 2,
  "catalog_count": 1,
  "new_tag_count": 13,
  "queries": [
    "《The Godfather (1972)》获奖情况/荣誉",
    "《The Godfather (1972)》获奖情况/荣誉 用来标记该视听节目内容所获得的各类奖项/荣誉的全称，涵盖国内外省级以上、国家级协会或机构以及国际专业组织颁发的奖项。标记规则如下：a) 每项奖项/荣誉应标记其完整名称，包括颁奖机构、届次（如有）和具体奖项名称；b) 同一视听节目获得多项奖项/荣誉时，应依次标记，每项作为一条独立的标签值。示例1：电影《夺冠》的获奖情况/荣誉标签值为第33届中国电影金鸡奖最佳故事片奖。示例2：电影《寄生虫》的获奖情况/荣誉标签值为第92届奥斯卡金像奖最佳影片、第72届戛纳电影节金棕榈奖。示例3：《我，就是中国》的获奖情况/荣誉标签值为国家广播电视总局2021年度优秀网络视听作品推选活动优秀作品。",
    "《The Godfather (1972)》素材来源",
    "《The Godfather (1972)》素材来源 该视听节目内容在创作时所基于的原始素材来源类型。标记规则如下：a) 应根据视听节目内容的实际改编来源选择对应标签；b) 原创剧本与所有改编类标签互斥，一部作品标记为原创剧本时，不应再标记其他改编来源标签；c) 改编类标签之间可多选，同一视听节目内容基于多种素材来源改编时，应依次标记所有涉及的来源类型；d) 当素材来源不属于已列出的类型时，标记为其他。示例1：电影《流浪地球》的素材来源标签为小说改编。示例2：剧集《庆余年》的素材来源标签为网络文学改编。示例3：电影《我不是药神》的素材来源标签为真实事件改编。示例4：电影《封神第一部》的素材来源标签为民间传说/神话改编。"
  ],
  "search_error": "",
  "hits": [
    {
      "title": "【精品】001教父 - 道客巴巴",
      "url": "https://www.doc88.com/p-4197040504743.html",
      "text": "【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获美国国家评论协会 1972 年最佳男配角奖。 导演: (弗朗西斯· 福特· 科波拉 Francis For... 文档格式:TXT | 页数:6 | 浏览次数:3 | 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 "
    },
    {
      "title": "历年获奖电影（Award-winning films of the year）.doc",
      "url": "https://m.book118.com/html/2017/0721/123382283.shtm",
      "text": "历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lord of The Rings III: Return of The King 4. 8.8 The Godfather: Part II (1974) 68,829 Godfather II 5. 8.8 Shichinin no samurai (1954) 30,139 6. 8.7 Casablanca (1942) 64,227 Casablanca/north African espionage 7. 8.7 Schindler s List (1993) 94,598 Schindler List/shutras List 8.8.7 The Rings: The Fellowship of The Ring (2001) 1"
    },
    {
      "title": "历年获奖电影(Award-winning films of the year) - 道客巴巴",
      "url": "https://www.doc88.com/p-4793538702863.html",
      "text": "下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lord of The Rings III: Return of The King 4. 8.8 The Godfather: Part II (1974) 68,829 Godfather II 5. 8.8 Shichinin no samurai (1954) 30,139 6. 8.7 Casablanca (1942) 64,227 Casablanca/north African espionage 7. 8.7 Schindler \"... 文档格式:DOC | 页数:21 | 浏览次数:2 | 历年获奖电影(Award-winning films of the year) Movie MDB25"
    },
    {
      "title": "The Godfather (1972) - Reference View - IMDb",
      "url": "https://www.imdb.com/title/tt0068646/reference",
      "text": "(original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Oscars. Another 27 wins & 31 nominations. Photos and Videos Cast verified as complete Edit Don Vito Corleone Michael Corleone Sonny Corleone Clemenza (as Richard Castellano) Capt. McCluskey Jack Woltz Kay Adams Sal Tessio Connie Corleone Rizzi Carlo Rizzi Fredo Corleone Johnny Fontane Mama Corleone Luca Brasi Paulie Gatto Mo"
    },
    {
      "title": "历年获奖电影(Award-winning films).doc",
      "url": "https://max.book118.com/html/2018/0614/172508848.shtm",
      "text": "历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (2001) 56480 天使爱美丽 / 艾蜜莉的异想世界27. 8.5 C was a volta il West (1968) 西部往事 15910 狂沙十万里 / / 万里狂沙万里愁28. 8.5 the Silence of the Lambs)/ 火车怪客92. 8.2 the general 6365 将军号 (1927)93. 8.2 the great 9847 大独裁者 gambiensis (1940)94. 8.1 nuovo cinema paradiso (1989) 13328 天堂电影院 / 星光伴我心 / 新天堂乐园95. 8.1 wo hu cang long (2000), youve got to give "
    },
    {
      "title": "奥斯卡最佳影片你知道有哪些吗? - 今日头条",
      "url": "https://www.toutiao.com/article/7337228396919194146/",
      "text": "获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年获奖,导演罗伯特·泽米吉斯 罗伯特·泽米吉斯执导的一部励志电影,讲述了一个智商只有75的阿拉巴马州傻瓜阿甘的传奇人生。 《飞越疯人院》(One Flew Over the C...) 1975年获奖,导演米洛斯·福曼 米洛斯·福曼执导的一部经典电影,讲述了一个反叛的疯人院病人的故事,揭示了社会制度和人性的问题。 《泰坦尼克号》(Titanic) 1997年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演詹姆斯·卡梅隆 詹姆斯·卡梅隆执导的一部史诗爱情电影,以1912年泰坦尼克号沉船事件为背景,讲述了处于不同阶层的两个人抛弃世俗的偏见坠入爱河,最终杰克把生存的机会让给了露丝的感人故事。 文章素材源自网络,如有侵权,请联系删除。"
    },
    {
      "title": "academy honorary award",
      "url": "http://www.ichacha.net/academy%20honorary%20award.html",
      "text": "奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名单; 奥斯卡最佳原创音乐奖; 美国电影艺术学院金像奖; 学术奖; 学院奖; 艺术成就奖 academy award for best actor  奥斯卡影帝; 奥斯卡最佳男主角奖 academy award for best actress  奥斯卡影后; 奥斯卡最佳女主角奖 academy award for best director  奥斯卡最佳导演奖 academy award for best picture  奥斯卡最佳影片奖 academy award for directing  奥斯卡最佳导演奖 academy award for literature  文学院奖 academy award-winning  奥斯卡奖获"
    },
    {
      "title": "影视类奖项 - 道客巴巴",
      "url": "https://www.doc88.com/p-957296105181.html",
      "text": "下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影等表决揭晓后进行授奖仪式。由... 文档格式:PDF | 页数:5 | 浏览次数:55 | 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影等表决揭晓后进行授奖仪式。由名演"
    },
    {
      "title": "教父电影海报_教父电影海报设计_教父电影海报素材 - 海报网",
      "url": "https://banbao.chazidian.com/haibao6429/",
      "text": "教父 The Godfather (1972) 导演: 弗朗西斯·福特·科波拉 编剧: 马里奥·普佐 / 弗朗西斯·福特·科波拉 主演: 马龙·白兰度 / 阿尔·帕西诺 / 詹姆斯·凯恩 /罗伯特·杜瓦尔 / 黛安·基顿 类型: 剧情 / 犯罪 制片国家/地区: 美国 语言: 英语 / 意大利语 / 拉丁语 上映日期: 1972-03-15(纽约首映) / 1972-03-24(美国) 片长: 175 分钟 又名: Mario Puzo's The Godfather 教父的剧情简介 40年代的美国,“教父”维托·唐·柯里昂(马龙·白兰度 饰)是黑手党柯里昂家族的首领,带领家族从事非法的勾当,但同时他也是许多弱小平民的保护神,深得人们爱戴。 因为拒绝了毒枭索洛索的毒品交易要求,柯里昂家族和纽约其他几个黑手党家族的矛盾激化。圣诞前夕,索洛索劫持了“教父”的参谋汤姆,并派人暗杀“教父”;因为内奸的出卖,“教父”的大儿子逊尼被仇家杀害;小儿子麦克(阿尔·帕西诺 饰)也被卷了进来,失去爱妻。黑手党家族之间的矛盾越来越白热化。 年老的“教父”面对丧子之痛怎样统领全局?黑手党之间的仇杀如何落幕?谁是家族的内奸?谁又能够成为新一代的“教父”? 血雨腥风和温情脉脉,在这部里程碑式的黑帮史诗巨片里真实上演。 以上就是查字典板报网小编整理的全部内容,想要看更多精彩内容,也请大家继续支持查字典板报网。"
    },
    {
      "title": "godfather",
      "url": "https://www.douban.com/note/293572267/",
      "text": "THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I gave her freedom, but -- I taught her never to dishonor her family. She found a boyfriend; not an Italian. She we"
    },
    {
      "title": "The Valachi Papers (1972) - User reviews - IMDb",
      "url": "https://www.imdb.com/title/tt0068341/reviews/",
      "text": "51 reviews Hide spoilers Review One of the other reviewers to The Valachi Papers makes the suggestion through his review heading that \"It probably didn't help that this came out the same year as The Godfather\". Ironically the release of The Valachi Papers was brought forward to 1972 from its original 1973, to cash in on the huge publicity and general buzz The Godfather was creating world wide. Because of such an occurrence it's difficult not to compare and contrast both films, especially since their me, their main point of difference as the above reviewer again correctly points out, is that Th"
    },
    {
      "title": "电影《教父》英文剧本 - 道客巴巴",
      "url": "https://www.doc88.com/p-898241348442.html",
      "text": "下载积分: 700 内容提示: THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I gave her freedom,... 文档格式:PDF | 页数:247 | 浏览次数:155 | THE GODFATHER (1972) transcript includes the "
    },
    {
      "title": "IMDB002-DOUBAN022.教父.The.Godfather.1972.BDRip.2Audio.MiniSD-TLF",
      "url": "https://www.douban.com/note/762242766/",
      "text": "盗亦有道,出来混的总是要还的。 人脉 我能 锣鼓喧天,人山人海 美女 全家福 好莱坞 豪宅 自由女神 Johnny 开咬 喷洒 Mike在西西里岛上感觉闲着也是闲着,先把婚结了吧-_-! 西西里风情 婚礼 Kay 强尼喋血 汽车炸弹 美国意大利黑手党全国代表大会 躲不开爱 太子监国 教堂 Godfather 撒谎不眨眼 Don!"
    },
    {
      "title": "美国经典电影《教父》英文剧本 - 道客巴巴",
      "url": "https://www.doc88.com/p-199104575941.html",
      "text": "下载积分: 900 内容提示: 《教父》剧本 THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I ... 文档格式:PDF | 页数:169 | 浏览次数:99 | 《教父》剧本 THE GODFATHER (1972) transcript includes the miss"
    },
    {
      "title": "注明参考文件的来源.doc_淘豆网",
      "url": "https://www.taodocs.com/p-224640622.html",
      "text": "文档列表 文档介绍 注明参考资料的来源(DocumentingSources)注明参考资料的来源有几个目的:一是为了避免抄袭或剽窃行为;二是可以提供资料信息,提高读者查阅效率;(notes)和写参考文献,并且要遵循MLA或APA(AmericanPsychologicalAssociation)(WritingExplanationNotes)注释的功能主要表现在两个方面:一是对论文中的某个要点、术语或观点进行进一步解释或说明,(称为ExplanationNotes).例如:文档收集自网络,仅用于个人学****论文原文)TheVolsteadActprovidedforenforcementoftheEighteenthAmendmentbyempoweringfederalagentstoprosecutebootleggersandotherviolators.1文档收集自网络,仅用于个人学****注释)1Thelaw,passedin1919,wasnamedforitssponsor,AndrewJosephVolstead,,仅用于个人学****二是引导读者参阅与论文相关的文献资料(称为ReferenceNotes),例如:(论文原文)otions.4文档收集自网络,仅用于个人学****注释)4ountofTwain’sopinionofScott,,MarkTwaina"
    },
    {
      "title": "素材来源要正规,以下不允许的是?()_考题宝",
      "url": "http://www.educity.cn/souti/2abrk3zd.html",
      "text": "A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 答案 查看答案 第1题 素材来源要正规,以下不允许的是?()(2024) A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 点击查看答案 第2题 以下满足原创标准的是?() A.模仿他人的视频剪辑思路,对同一个作品自己再剪辑一遍 B.自己制定视频主题,并收集素材,完成独创作品 C.利用他人视频素材,仅调整片段的顺序 D.下载国外视频内容,仅进行翻译、制作出字幕 点击查看答案 第3题 以下满足原创标准的是?() A.下载西瓜视频/今日头条平台内其他作者的视频,作为我自己的内容原创发布 B.下载其他平台的视频,并上传到西瓜 C.上传我自己拍摄的、我本人出镜的视频 D.将多段他人视频,拼接在一起后上传 点击查看答案 第4题 小宇经常逛一些图片的论坛,尤其是昵图网、千图网,看到合适的会进行购买下载,并使用在自己的淘宝店铺里,但是收到淘宝消息提示自己因为从这些素材网站上下载的图片涉嫌盗图,遇到这样的情况,小宇合理的做法是? A.联系素材网站,请求帮助出示原图进行举证 B.举证上传素材网站下载的截图证明,并在备注里说明自己的图片是从素材网中"
    }
  ],
  "directories": [
    {
      "dir_id": "dir_8448b9e4",
      "dir_name": "获奖情况/荣誉",
      "dir_path": "属性类标签/获奖情况/荣誉",
      "task_type": "newword",
      "description": "用来标记该视听节目内容所获得的各类奖项/荣誉的全称，涵盖国内外省级以上、国家级协会或机构以及国际专业组织颁发的奖项。标记规则如下：a) 每项奖项/荣誉应标记其完整名称，包括颁奖机构、届次（如有）和具体奖项名称；b) 同一视听节目获得多项奖项/荣誉时，应依次标记，每项作为一条独立的标签值。示例1：电影《夺冠》的获奖情况/荣誉标签值为第33届中国电影金鸡奖最佳故事片奖。示例2：电影《寄生虫》的获奖情况/荣誉标签值为第92届奥斯卡金像奖最佳影片、第72届戛纳电影节金棕榈奖。示例3：《我，就是中国》的获奖情况/荣誉标签值为国家广播电视总局2021年度优秀网络视听作品推选活动优秀作品。",
      "queries": [
        "《The Godfather (1972)》获奖情况/荣誉",
        "《The Godfather (1972)》获奖情况/荣誉 用来标记该视听节目内容所获得的各类奖项/荣誉的全称，涵盖国内外省级以上、国家级协会或机构以及国际专业组织颁发的奖项。标记规则如下：a) 每项奖项/荣誉应标记其完整名称，包括颁奖机构、届次（如有）和具体奖项名称；b) 同一视听节目获得多项奖项/荣誉时，应依次标记，每项作为一条独立的标签值。示例1：电影《夺冠》的获奖情况/荣誉标签值为第33届中国电影金鸡奖最佳故事片奖。示例2：电影《寄生虫》的获奖情况/荣誉标签值为第92届奥斯卡金像奖最佳影片、第72届戛纳电影节金棕榈奖。示例3：《我，就是中国》的获奖情况/荣誉标签值为国家广播电视总局2021年度优秀网络视听作品推选活动优秀作品。"
      ],
      "query_count": 2,
      "search_error": "",
      "hit_count": 8,
      "hits": [
        {
          "title": "【精品】001教父 - 道客巴巴",
          "url": "https://www.doc88.com/p-4197040504743.html",
          "text": "【精品】001教父 下载积分: 580 内容提示: 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 年最佳男配角奖。 获美国国家评论协会 1972 年最佳男配角奖。 导演: (弗朗西斯· 福特· 科波拉 Francis For... 文档格式:TXT | 页数:6 | 浏览次数:3 | 第1名教父 The Godfather 1972 IMDb 评分 9. 1/10 获奖: 获1973 年第 45 届奥斯卡奖 11 项提名, 和最佳电影、 最佳男演员、 最佳编剧三项大奖。 获美国国家电影保护局 1990 年国家影片登记奖。 获1973 年第 30 届金球奖最佳电影(剧情类)、 最佳导演、 最佳编剧、 最佳男演员、 最佳电影歌曲 5 项大奖。 获英国学院奖 1973 年最佳电影音乐奖。 获美国影评人协会 1973 年最佳男演员奖。 获纽约影评人协会 1972 "
        },
        {
          "title": "历年获奖电影（Award-winning films of the year）.doc",
          "url": "https://m.book118.com/html/2017/0721/123382283.shtm",
          "text": "历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lord of The Rings III: Return of The King 4. 8.8 The Godfather: Part II (1974) 68,829 Godfather II 5. 8.8 Shichinin no samurai (1954) 30,139 6. 8.7 Casablanca (1942) 64,227 Casablanca/north African espionage 7. 8.7 Schindler s List (1993) 94,598 Schindler List/shutras List 8.8.7 The Rings: The Fellowship of The Ring (2001) 1"
        },
        {
          "title": "历年获奖电影(Award-winning films of the year) - 道客巴巴",
          "url": "https://www.doc88.com/p-4793538702863.html",
          "text": "下载积分: 2000 内容提示: 历年获奖电影(Award-winning films of the year) Movie MDB250 strong 1. 9.0 The Godfather (1972) 117,111 Godfather 2. 8.9 The Shawshank Redemption (1994) 143,145 Shawshank Redemption/stimulation 1995 / month black height 3. The Return of The King (2003) 96,833 Lord of The Rings III/Lord of The Rings III: Return of The King 4. 8.8 The Godfather: Part II (1974) 68,829 Godfather II 5. 8.8 Shichinin no samurai (1954) 30,139 6. 8.7 Casablanca (1942) 64,227 Casablanca/north African espionage 7. 8.7 Schindler \"... 文档格式:DOC | 页数:21 | 浏览次数:2 | 历年获奖电影(Award-winning films of the year) Movie MDB25"
        },
        {
          "title": "The Godfather (1972) - Reference View - IMDb",
          "url": "https://www.imdb.com/title/tt0068646/reference",
          "text": "(original title) R 2h 55min Rate Error: please try again. Don Vito Corleone, head of a mafia family, decides to hand over his empire to his youngest son Michael. However, his decision unintentionally puts the lives of his loved ones in grave danger. Director: Awards: Won 3 Oscars. Another 27 wins & 31 nominations. Photos and Videos Cast verified as complete Edit Don Vito Corleone Michael Corleone Sonny Corleone Clemenza (as Richard Castellano) Capt. McCluskey Jack Woltz Kay Adams Sal Tessio Connie Corleone Rizzi Carlo Rizzi Fredo Corleone Johnny Fontane Mama Corleone Luca Brasi Paulie Gatto Mo"
        },
        {
          "title": "历年获奖电影(Award-winning films).doc",
          "url": "https://max.book118.com/html/2018/0614/172508848.shtm",
          "text": "历年获奖电影(Award-winning films)电影mdb250强1. 9.0 The Godfather (1972) 117111 教父2. 8.9 The Shawshank Redemption (1994) 143145 肖申克的救赎 / 刺激1995 / 月黑风高3. 9 The Lord of the Rings: The Return of the King (2003): bia (1962) 阿拉伯的劳伦斯 / 沙漠枭雄 3081226. 8.5 fabuleux destin D Amelie Poulain, (2001) 56480 天使爱美丽 / 艾蜜莉的异想世界27. 8.5 C was a volta il West (1968) 西部往事 15910 狂沙十万里 / / 万里狂沙万里愁28. 8.5 the Silence of the Lambs)/ 火车怪客92. 8.2 the general 6365 将军号 (1927)93. 8.2 the great 9847 大独裁者 gambiensis (1940)94. 8.1 nuovo cinema paradiso (1989) 13328 天堂电影院 / 星光伴我心 / 新天堂乐园95. 8.1 wo hu cang long (2000), youve got to give "
        },
        {
          "title": "奥斯卡最佳影片你知道有哪些吗? - 今日头条",
          "url": "https://www.toutiao.com/article/7337228396919194146/",
          "text": "获奖影片年份及导演信息 《教父》(The Godfather) 1972年获奖,导演弗朗西斯·福特·科波拉 由弗朗西斯·福特·科波拉执导的黑帮经典电影,以维托·唐·柯里昂家族的发展过程为背景,展现了黑帮势力的兴衰历程。 《西区故事》(West Side Story) 1961年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演罗伯特·怀斯和杰罗姆·罗宾斯 罗伯特·怀斯和杰罗姆·罗宾斯执导的一部经典歌舞电影,讲述了20世纪50年代纽约西区两大帮派间的争斗,以及玛丽亚和托尼的爱情故事。 《阿甘正传》(Forrest Gump) 1994年获奖,导演罗伯特·泽米吉斯 罗伯特·泽米吉斯执导的一部励志电影,讲述了一个智商只有75的阿拉巴马州傻瓜阿甘的传奇人生。 《飞越疯人院》(One Flew Over the C...) 1975年获奖,导演米洛斯·福曼 米洛斯·福曼执导的一部经典电影,讲述了一个反叛的疯人院病人的故事,揭示了社会制度和人性的问题。 《泰坦尼克号》(Titanic) 1997年获奖(注:实际上该片获得的是奥斯卡最佳影片奖等多项大奖),导演詹姆斯·卡梅隆 詹姆斯·卡梅隆执导的一部史诗爱情电影,以1912年泰坦尼克号沉船事件为背景,讲述了处于不同阶层的两个人抛弃世俗的偏见坠入爱河,最终杰克把生存的机会让给了露丝的感人故事。 文章素材源自网络,如有侵权,请联系删除。"
        },
        {
          "title": "academy honorary award",
          "url": "http://www.ichacha.net/academy%20honorary%20award.html",
          "text": "奥斯卡荣誉奖 奥斯卡终身成就奖 荣誉奖\nacademy  n. 1.学会,研究院,学术协会,文艺协会。 2.中等学 ... honorary  adj. 1.名誉的,名誉上的;义务的。 2.荣誉的,光 ... award  vt. 1.授与,给与;奖与。 2.断与,判归。 短语和 ... honorary academy award  终身成就奖; 终生成就奖 honorary award  荣誉奖 asa honorary award  阿莎荣誉奖 academy award  (美国)电影艺术与科学学会年度奖; 奥斯卡奖; 奥斯卡金像奖获奖名单; 奥斯卡最佳原创音乐奖; 美国电影艺术学院金像奖; 学术奖; 学院奖; 艺术成就奖 academy award for best actor  奥斯卡影帝; 奥斯卡最佳男主角奖 academy award for best actress  奥斯卡影后; 奥斯卡最佳女主角奖 academy award for best director  奥斯卡最佳导演奖 academy award for best picture  奥斯卡最佳影片奖 academy award for directing  奥斯卡最佳导演奖 academy award for literature  文学院奖 academy award-winning  奥斯卡奖获"
        },
        {
          "title": "影视类奖项 - 道客巴巴",
          "url": "https://www.doc88.com/p-957296105181.html",
          "text": "下载积分: 700 内容提示: 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影等表决揭晓后进行授奖仪式。由... 文档格式:PDF | 页数:5 | 浏览次数:55 | 美国奥斯卡电影金像奖Academy Awards 官方网站http://www.oscar.com/ 当前世界上影响最大、历史最悠久的电影奖由美国电影艺术与科学院颁发。主要项目最佳影片奖最佳女演员和男演员奖最佳导演奖。其他还有最佳摄影、美工、服装设计、原剧本、改编剧本、改编配乐、剪辑、视觉效果、作曲、音响奖。此外还颁发一些特别荣誉奖。 每次竞选都分两个阶段 提名和投票阶段。 投票由电影艺术与科学院的三千余会员进行。他们从集体投票中选出最佳影片 然后分门别类按专业选举最佳演员、 导演、 编剧、 摄影等表决揭晓后进行授奖仪式。由名演"
        }
      ],
      "catalog_count": 0,
      "new_tag_count": 13,
      "tag_count": 13,
      "skipped_reason": "",
      "dir_error": "",
      "llm_raw": "{\n\"tags\": [\n{\n\"name\": \"第45届奥斯卡金像奖最佳影片\",\n\"reason\": \"依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳电影大奖。\"\n},\n{\n\"name\": \"第45届奥斯卡金像奖最佳男主角\",\n\"reason\": \"依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳男演员大奖。\"\n},\n{\n\"name\": \"第45届奥斯卡金像奖最佳改编剧本\",\n\"reason\": \"依据检索资料[1]，该片获1973年第45届奥斯卡奖最佳编剧大奖。\"\n},\n{\n\"name\": \"美国国家电影保护局1990年国家影片登记奖\",\n\"reason\": \"依据检索资料[1]，该片获美国国家电影保护局1990年国家影片登记奖。\"\n},\n{\n\"name\": \"第30届金球奖最佳剧情类电影\",\n\"reason\": \"依据检索资料[1]，该片获1973年第30届金球奖最佳电影(剧情类)大奖。\"\n},\n{\n\"name\": \"第30届金球奖最佳导演\",\n\"reason\": \"依据检索资料[1]，该片获1973年第30届金球奖最佳导演大奖。\"\n},\n{\n\"name\": \"第30届金球奖最佳编剧\",\n\"reason\": \"依据检索资料[1]，该片获1973年第30届金球奖最佳编剧大奖。\"\n},\n{\n\"name\": \"第30届金球奖最佳男主角\",\n\"reason\": \"依据检索资料[1]，该片获1973年第30届金球奖最佳男演员大奖。\"\n},\n{\n\"name\": \"第30届金球奖最佳电影歌曲\",\n\"reason\": \"依据检索资料[1]，该片获1973年第30届金球奖最佳电影歌曲大奖。\"\n},\n{\n\"name\": \"英国学院奖1973年最佳电影音乐奖\",\n\"reason\": \"依据检索资料[1]，该片获英国学院奖1973年最佳电影音乐奖。\"\n},\n{\n\"name\": \"美国影评人协会1973年最佳男演员奖\",\n\"reason\": \"依据检索资料[1]，该片获美国影评人协会1973年最佳男演员奖。\"\n},\n{\n\"name\": \"纽约影评人协会1972年最佳男配角奖\",\n\"reason\": \"依据检索资料[1]，该片获纽约影评人协会1972年最佳男配角奖。\"\n},\n{\n\"name\": \"美国国家评论协会1972年最佳男配角奖\",\n\"reason\": \"依据检索资料[1]，该片获美国国家评论协会1972年最佳男配角奖。\"\n}\n]\n}",
      "parse_dropped": 0,
      "parse_retried": false
    },
    {
      "dir_id": "dir_8d0dace4",
      "dir_name": "素材来源",
      "dir_path": "内容类标签/素材来源",
      "task_type": "classify",
      "description": "该视听节目内容在创作时所基于的原始素材来源类型。标记规则如下：a) 应根据视听节目内容的实际改编来源选择对应标签；b) 原创剧本与所有改编类标签互斥，一部作品标记为原创剧本时，不应再标记其他改编来源标签；c) 改编类标签之间可多选，同一视听节目内容基于多种素材来源改编时，应依次标记所有涉及的来源类型；d) 当素材来源不属于已列出的类型时，标记为其他。示例1：电影《流浪地球》的素材来源标签为小说改编。示例2：剧集《庆余年》的素材来源标签为网络文学改编。示例3：电影《我不是药神》的素材来源标签为真实事件改编。示例4：电影《封神第一部》的素材来源标签为民间传说/神话改编。",
      "queries": [
        "《The Godfather (1972)》素材来源",
        "《The Godfather (1972)》素材来源 该视听节目内容在创作时所基于的原始素材来源类型。标记规则如下：a) 应根据视听节目内容的实际改编来源选择对应标签；b) 原创剧本与所有改编类标签互斥，一部作品标记为原创剧本时，不应再标记其他改编来源标签；c) 改编类标签之间可多选，同一视听节目内容基于多种素材来源改编时，应依次标记所有涉及的来源类型；d) 当素材来源不属于已列出的类型时，标记为其他。示例1：电影《流浪地球》的素材来源标签为小说改编。示例2：剧集《庆余年》的素材来源标签为网络文学改编。示例3：电影《我不是药神》的素材来源标签为真实事件改编。示例4：电影《封神第一部》的素材来源标签为民间传说/神话改编。"
      ],
      "query_count": 2,
      "search_error": "",
      "hit_count": 8,
      "hits": [
        {
          "title": "教父电影海报_教父电影海报设计_教父电影海报素材 - 海报网",
          "url": "https://banbao.chazidian.com/haibao6429/",
          "text": "教父 The Godfather (1972) 导演: 弗朗西斯·福特·科波拉 编剧: 马里奥·普佐 / 弗朗西斯·福特·科波拉 主演: 马龙·白兰度 / 阿尔·帕西诺 / 詹姆斯·凯恩 /罗伯特·杜瓦尔 / 黛安·基顿 类型: 剧情 / 犯罪 制片国家/地区: 美国 语言: 英语 / 意大利语 / 拉丁语 上映日期: 1972-03-15(纽约首映) / 1972-03-24(美国) 片长: 175 分钟 又名: Mario Puzo's The Godfather 教父的剧情简介 40年代的美国,“教父”维托·唐·柯里昂(马龙·白兰度 饰)是黑手党柯里昂家族的首领,带领家族从事非法的勾当,但同时他也是许多弱小平民的保护神,深得人们爱戴。 因为拒绝了毒枭索洛索的毒品交易要求,柯里昂家族和纽约其他几个黑手党家族的矛盾激化。圣诞前夕,索洛索劫持了“教父”的参谋汤姆,并派人暗杀“教父”;因为内奸的出卖,“教父”的大儿子逊尼被仇家杀害;小儿子麦克(阿尔·帕西诺 饰)也被卷了进来,失去爱妻。黑手党家族之间的矛盾越来越白热化。 年老的“教父”面对丧子之痛怎样统领全局?黑手党之间的仇杀如何落幕?谁是家族的内奸?谁又能够成为新一代的“教父”? 血雨腥风和温情脉脉,在这部里程碑式的黑帮史诗巨片里真实上演。 以上就是查字典板报网小编整理的全部内容,想要看更多精彩内容,也请大家继续支持查字典板报网。"
        },
        {
          "title": "godfather",
          "url": "https://www.douban.com/note/293572267/",
          "text": "THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I gave her freedom, but -- I taught her never to dishonor her family. She found a boyfriend; not an Italian. She we"
        },
        {
          "title": "The Valachi Papers (1972) - User reviews - IMDb",
          "url": "https://www.imdb.com/title/tt0068341/reviews/",
          "text": "51 reviews Hide spoilers Review One of the other reviewers to The Valachi Papers makes the suggestion through his review heading that \"It probably didn't help that this came out the same year as The Godfather\". Ironically the release of The Valachi Papers was brought forward to 1972 from its original 1973, to cash in on the huge publicity and general buzz The Godfather was creating world wide. Because of such an occurrence it's difficult not to compare and contrast both films, especially since their me, their main point of difference as the above reviewer again correctly points out, is that Th"
        },
        {
          "title": "电影《教父》英文剧本 - 道客巴巴",
          "url": "https://www.doc88.com/p-898241348442.html",
          "text": "下载积分: 700 内容提示: THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I gave her freedom,... 文档格式:PDF | 页数:247 | 浏览次数:155 | THE GODFATHER (1972) transcript includes the "
        },
        {
          "title": "IMDB002-DOUBAN022.教父.The.Godfather.1972.BDRip.2Audio.MiniSD-TLF",
          "url": "https://www.douban.com/note/762242766/",
          "text": "盗亦有道,出来混的总是要还的。 人脉 我能 锣鼓喧天,人山人海 美女 全家福 好莱坞 豪宅 自由女神 Johnny 开咬 喷洒 Mike在西西里岛上感觉闲着也是闲着,先把婚结了吧-_-! 西西里风情 婚礼 Kay 强尼喋血 汽车炸弹 美国意大利黑手党全国代表大会 躲不开爱 太子监国 教堂 Godfather 撒谎不眨眼 Don!"
        },
        {
          "title": "美国经典电影《教父》英文剧本 - 道客巴巴",
          "url": "https://www.doc88.com/p-199104575941.html",
          "text": "下载积分: 900 内容提示: 《教父》剧本 THE GODFATHER (1972) transcript includes the missing scenes found in the Epic. Someday, and that day may never come, it will include the scenes from the Saga and Trilogy as well. Screenplay by Mario Puzo and Francis Ford Coppola Based on the novel by Mario Puzo. FADE FROM BLACK: Int. of Don Corleone's home office -day BONASERA (seated in front of the Don's desk, facing the camera) I believe in America. America has made my fortune. And I raised my daughter in the American fashion. I ... 文档格式:PDF | 页数:169 | 浏览次数:99 | 《教父》剧本 THE GODFATHER (1972) transcript includes the miss"
        },
        {
          "title": "注明参考文件的来源.doc_淘豆网",
          "url": "https://www.taodocs.com/p-224640622.html",
          "text": "文档列表 文档介绍 注明参考资料的来源(DocumentingSources)注明参考资料的来源有几个目的:一是为了避免抄袭或剽窃行为;二是可以提供资料信息,提高读者查阅效率;(notes)和写参考文献,并且要遵循MLA或APA(AmericanPsychologicalAssociation)(WritingExplanationNotes)注释的功能主要表现在两个方面:一是对论文中的某个要点、术语或观点进行进一步解释或说明,(称为ExplanationNotes).例如:文档收集自网络,仅用于个人学****论文原文)TheVolsteadActprovidedforenforcementoftheEighteenthAmendmentbyempoweringfederalagentstoprosecutebootleggersandotherviolators.1文档收集自网络,仅用于个人学****注释)1Thelaw,passedin1919,wasnamedforitssponsor,AndrewJosephVolstead,,仅用于个人学****二是引导读者参阅与论文相关的文献资料(称为ReferenceNotes),例如:(论文原文)otions.4文档收集自网络,仅用于个人学****注释)4ountofTwain’sopinionofScott,,MarkTwaina"
        },
        {
          "title": "素材来源要正规,以下不允许的是?()_考题宝",
          "url": "http://www.educity.cn/souti/2abrk3zd.html",
          "text": "A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 答案 查看答案 第1题 素材来源要正规,以下不允许的是?()(2024) A.下载其他剪辑人员的视频素材直接上传或者稍加修改上传 B.搬运大小杨哥大号的视频 C.下载官方系统网盘里面的视频进行创作 D.自己拍摄产品测评视频上传 点击查看答案 第2题 以下满足原创标准的是?() A.模仿他人的视频剪辑思路,对同一个作品自己再剪辑一遍 B.自己制定视频主题,并收集素材,完成独创作品 C.利用他人视频素材,仅调整片段的顺序 D.下载国外视频内容,仅进行翻译、制作出字幕 点击查看答案 第3题 以下满足原创标准的是?() A.下载西瓜视频/今日头条平台内其他作者的视频,作为我自己的内容原创发布 B.下载其他平台的视频,并上传到西瓜 C.上传我自己拍摄的、我本人出镜的视频 D.将多段他人视频,拼接在一起后上传 点击查看答案 第4题 小宇经常逛一些图片的论坛,尤其是昵图网、千图网,看到合适的会进行购买下载,并使用在自己的淘宝店铺里,但是收到淘宝消息提示自己因为从这些素材网站上下载的图片涉嫌盗图,遇到这样的情况,小宇合理的做法是? A.联系素材网站,请求帮助出示原图进行举证 B.举证上传素材网站下载的截图证明,并在备注里说明自己的图片是从素材网中"
        }
      ],
      "catalog_count": 1,
      "new_tag_count": 0,
      "tag_count": 1,
      "skipped_reason": "",
      "dir_error": "",
      "llm_raw": "{\"tags\": [{\"tag_id\": \"tag_7cca4f99\", \"reason\": \"剧本开头明确标注“Based on the novel by Mario Puzo”，即改编自马里奥·普佐的小说《教父》。\"}]}",
      "parse_dropped": 0,
      "parse_retried": false
    }
  ],
  "directory_paths": {
    "dir_8448b9e4": "属性类标签/获奖情况/荣誉",
    "dir_8d0dace4": "内容类标签/素材来源"
  }
}
````

## 附录 A：报文抓取方法（如何拿到以上原文）

- 博查：在 producer 模块命名空间替换 `build_web_search_tool`，注入包装了真实 httpx 传输
  （`_http.build_http_transport`）的 capturing transport，记录请求 URL / 脱敏 Headers / Body / 状态码 / 响应 JSON 全文；
- LLM：包装 `OpenAIClient._build_transport` 返回的 transport，记录请求 payload（model/messages/temperature/response_format 等）
  与 stream 累积完成后的完整响应 dict；
- Authorization 脱敏：`key[:6] + "****" + key[-4:]`，真实密钥只在 `.env`，不落盘；
- 实跑入口：`GenerationSpec(task_id="probe-websearch", asset_id="tt0068646", policy=GenerationPolicy(search_provider="bocha"))`
  → `WebSearchProducer().produce(...)`，真实网络、真实 LLM、平台真实标签库；
- 原始抓包文件：`.probe10_out.txt`（220,828 字节，UTF-8），本文所有报文均由该文件原文切分组装。

## 附录 B：涉及代码文件索引

| 文件 | 职责 |
| --- | --- |
| [producer.py](../../src/tagplatform/services/generation/websearch/producer.py) | 检索/LLM 主流程（`_queries`、`_collect_hits`、`_ask`、`_process_directory`） |
| [prompts.py](../../src/tagplatform/services/generation/websearch/prompts.py) | prompt 组装（newword/classify 两版，`websearch-v2`） |
| [targets.py](../../src/tagplatform/services/generation/websearch/targets.py) | `resolve_targets` 目录二分（val_fixed → classify / 否则 newword） |
| [parse.py](../../src/tagplatform/services/generation/websearch/parse.py) | `{"tags":[...]}` 契约解析与校验 |
| [bocha_search.py](../../src/tagplatform/capabilities/tools/bocha_search.py) | 博查 API 请求构造与响应归一 |
| [search.py](../../src/tagplatform/capabilities/tools/search.py) | `SearchHit` 归一（600 字截断、URL 去重） |
| [_http.py](../../src/tagplatform/capabilities/tools/_http.py) | 同步 httpx POST 传输 |
| [client.py](../../src/tagplatform/capabilities/llm/client.py) | `OpenAIClient`（stream 累积、json_object 降级） |
| [base.py](../../src/tagplatform/services/generation/base.py) | `GenerationSpec`/`GenerationPolicy`/`ProducedTag`/`Evidence` 定义 |
