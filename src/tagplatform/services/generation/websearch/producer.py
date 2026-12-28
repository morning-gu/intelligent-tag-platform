"""联网搜索模式 producer：逐 `dir_online` 目录一次检索 + 一次 LLM。

用户口径（v2 重构）：

- **落点**：遍历标签库里所有 `dir_type=dir_online` 的目录（不再按
  「获奖情况/荣誉」「素材来源」名称硬编码）；库里的旧硬编码目录需要用户
  在标签库管理里手动改成 `dir_online` 类型后才会参与本模式；
- **每目录独立一次「检索 + LLM 调用」**（per_dir 粒度）：单目录失败
  （零命中、LLM 异常、解析失败）只跳该目录，不牵连其他目录；
- **任务二分**（见 `targets.py`）：目录有可用标签 → 分类任务，输出
  `tag_id`，产出行 `origin="catalog"`（从候选清单选既有标签，无置信度
  计算）；目录无可用标签 → 新词任务，凭检索资料产库外新词，产出行
  `origin="generated"`；
- **搜索依据为目录名**（v4 口径）：每目录一条检索词 = 《片名》+ 目录名
  （曾带 `site:` 前缀，博查实测忽略该语法、原样进索引反把非百度域资料
  当命中，2026-12-18 删除；站点限定走 `settings.search_include_sites`
  的 include 通道）；目录描述只进 prompt 作标记口径（v3 曾把全量描述拼进
  检索词，超长指令式查询把引擎排序带偏到描述的题材域，本片资料被
  挤出前排）；
- **站点限定**（v5）：`settings.search_include_sites`（`|`/`,` 分隔多
  域）经 `web_search(include=...)` 透传——博查收 `include` 字符串、
  百度收 `sites` 列表。注意博查索引无 baidu.com 系页面，限定百度域
  必然零命中（探针实测）；
- **二跳检索**（v5）：首轮 LLM 产出含届次/年份数字的奖项名 → 用
  「《片名》+奖项名+获奖名单」再检索一轮枚举页（如 1905.com 的完整
  奖项对照页），合并证据后带「逐项枚举核对」提示重问一次 LLM。治的
  是「摘要页省略细分获奖项」型漏检（摘要常只写『最佳导演等奖项』，
  细分项被省略）；二跳失败降级沿用首轮结果；
- **新词校验放宽**：长度 ≤ 200、非占位词、去重（不再强制含年份/届次
  数字——写清届次/年份已在 prompt 规则层引导，落库前不再拦截）。

**v6 流程**（`policy.websearch_flow == "v6"`，2026-12-17 设计 §3；打标
任务恒走 v6，v5 只作联网评测对照基线）：逐目录四步——固定值标签按
tag_id 去重（2026-12-23 用户口径：多项有据时逐项分别产出，同一 tag_id
只收一条），

1. **取关键字**：定制（`keyword_source="custom"`）复用 v5 首跳检索词；
   生成（`"generated"`）先单独调一次模型（解析两次失败或清洗后空清单
   记「关键字生成失败」跳过该目录，不回落定制检索词），检索词为
   《片名》+关键字逐条、一条关键字检索一次、不加 `site:` 前缀；
2. **检索**：复用 `_collect_hits`，每目录截 12 条（`_MAX_HITS_PER_DIR_V6`）；
3. **标签归纳**：一次模型调用（结构错误带纠正提示重试一次），词表用
   `target.all_tags`（固定值 + 泛化值都进清单）；
4. **引用过滤**：`parse_websearch_summary` 逐条校验，被过滤标签带原因
   进目录审计 `dropped`；通过行产出 `origin="catalog"` 的 `ProducedTag`
   （`tag_type` 随库内标签：固定值/泛化值），**证据只取该标签引用的
   资料**（`SummaryTag.refs` 落在 1..len(hits) 的编号），证据卡号沿用
   v5 的「目录内资料序号」全局递增口径，跨标签不重号；
5. **二跳检索**（v6·定制，2026-12-18 补齐）：归纳产出含届次/年份数字的
   实际值 → 按「《片名》+实际值+获奖名单」再检索一轮枚举页，合并证据
   带「逐项枚举核对」提示重问一次归纳，产出与首轮**合并去重**（union
   只增不减，`_refine_summary_second_hop`，与 v5 二跳同构同降级口径）。
   生成模式查询已奖项定向、百科直连命中不跳。治的是定制单条首跳查询
   下「摘要页省略细分获奖项」型漏检（12-18 对照实测：v5 二跳贡献获奖
   净增 12 条命中）。

资产级审计 `prompt_version` 取 `flow_prompt_version(policy)`，并新增
`flow` 字段留痕流程版本。

审计（`audit_out`）：`directories` per-dir 数组（每目录的检索词/命中/
llm_raw/parse_dropped 等）+ 整资产级 `directory_paths`（目录 id → 路径串，
与 closed 模式 `_write_closed_audit` 同构，get_run_results 兜底兼容）。

失败语义：库不可用 / 无 dir_online 目录 / 片名为空 → 整资产告警 +
空列表（"生成不出来不算失败"）；单目录的零命中（零网络跳过、检索失败、
零结果）只跳该目录；单目录 LLM 调用失败抛 RuntimeError、两次解析失败抛
LLMParseError——由本 produce 的 per_dir 兜底捕获降级为该目录零产出
（告警留痕 audit），**不再让整个任务失败**（v1 是整任务失败，v2 按目录
隔离）。

不复用 closed/open 的引擎流水线：open 产出新词是「库内既有目录里挑
描述嵌入近邻」，而本模式的核心恰是**把库外信息搬进库**（联网检索证据 +
生成新词），两段的输入输出语义不同。落地三件套仍走同一套正典
（Spec/Library/ProducedTag/score 落库）。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import json
import logging
import re
import time

from tagplatform.capabilities.llm import OpenAIClient
from tagplatform.capabilities.tools.bocha_search import make_bocha_search_tool
from tagplatform.capabilities.tools.douban_awards import make_douban_awards_tool
from tagplatform.capabilities.tools.search import (
    SearchHit,
    _split_include,
    build_web_search_tool,
    web_search,
    _normalize_items,
)
from tagplatform.capabilities.tools.mediawiki_search import make_mediawiki_search_tool
from tagplatform.services.generation.base import (
    Evidence,
    GenerationPolicy,
    GenerationSpec,
    ProducedTag,
    register_producer,
)
from tagplatform.services.generation.closed.parse import LLMParseError
from tagplatform.services.generation.websearch import baike_direct
from tagplatform.services.generation.websearch.parse import (
    CAUSE_CITATION,
    WebSearchDirOutput,
    WebSearchSummaryOutput,
    normalize_name,
    parse_websearch_keywords,
    parse_websearch_output,
    parse_websearch_summary,
)
from tagplatform.services.generation.websearch.prompts import (
    BAIDU_SEARCH_TOOL_SCHEMA,
    BOCHA_SEARCH_TOOL_SCHEMA,
    DOUBAN_AWARDS_TOOL_SCHEMA,
    MAX_TOOL_ROUNDS_V7,
    WIKIPEDIA_SEARCH_TOOL_SCHEMA,
    WEBSEARCH_CITATION_RETRY_HINT,
    WEBSEARCH_KEYWORD_RETRY_HINT,
    WEBSEARCH_PROMPT_VERSION,
    WEBSEARCH_RETRY_HINT,
    WEBSEARCH_SUMMARY_RETRY_HINT,
    WEBSEARCH_V6_PROMPT_VERSION,
    WEBSEARCH_V7_FORCE_FINALIZE_HINT,
    WEBSEARCH_V7_NO_TOOLS_RETRY_HINT,
    WEBSEARCH_V7_PROMPT_VERSION,
    _hit_line,
    build_websearch_agent_messages,
    build_websearch_classify_prompt,
    build_websearch_keyword_prompt,
    build_websearch_newword_prompt,
    build_websearch_summary_prompt,
)
from tagplatform.services.generation.websearch.targets import (
    WebSearchDirTarget,
    resolve_targets,
)
from tagplatform.settings import Settings, get_settings

logger = logging.getLogger(__name__)

#: 每条检索词的单次返回条数
_MAX_RESULTS_PER_QUERY = 6
#: 单目录进 prompt 的检索资料上限（再多的片段只会淹没片名与规则）
_MAX_HITS_PER_DIR = 8
#: v6 单目录进归纳 prompt 的检索资料上限（引用取证按标签还原证据，
#: 资料多些不淹没片名，放宽到 12）
_MAX_HITS_PER_DIR_V6 = 12
#: 证据卡描述长度上限（审核抽屉里一行内可读）
_MAX_EVIDENCE_CHARS = 300
#: v7 各供应商的工具 schema（`_client` 换装下发用）：bocha/baidu/
#: wikipedia 各自独立 schema，多选时并列下发。与 `_v7_tools` 的注册
#: 口径同源。豆瓣是独立增益腿（`_V7_DOUBAN_TOOL_SCHEMA`，不占供应商位）。
_V7_PROVIDER_TOOL_SCHEMA = {
    "bocha": BOCHA_SEARCH_TOOL_SCHEMA,
    "baidu": BAIDU_SEARCH_TOOL_SCHEMA,
    "wikipedia": WIKIPEDIA_SEARCH_TOOL_SCHEMA,
}
#: v7 的豆瓣获奖页直查 schema（增益腿，与供应商 schema 并列下发；由
#: settings.douban_awards_enabled 控制是否下发）
_V7_DOUBAN_TOOL_SCHEMA = DOUBAN_AWARDS_TOOL_SCHEMA
#: 置信度：本模式无置信度计算（分类从候选清单选取、新词凭检索资料
#: 置信度：本模式无置信度计算（分类从候选清单选取、新词凭检索资料
#: 生成），命中检索资料即依据充分，统一给上档 1.0，避免下游 confidence
#: 门槛误杀。
_CONFIDENCE_WITH_HITS = 1.0

#: 新词条数上限（v10 起与 policy.max_tags 解耦钉常量 30：closed 的 K
#: 语义回归 closed 不再外溢到本模式；字段前端本就不暴露，30 维持既有
#: 默认上限不变）
_NEW_TAG_CAP = 30

__all__ = ["WebSearchProducer", "flow_prompt_version"]


def flow_prompt_version(policy: GenerationPolicy) -> str:
    """按流程开关取口径版本：v7 记 `websearch-v7`、v6 记 `websearch-v6`，
    其余（v5）记 v5 版本。

    落 generation_task.prompt_version / 审计与评测 meta（历史结果按版本
    区分口径，v5/v6/v7 的产出形态不同，指标不可混算）。
    """
    if policy.websearch_flow == "v7":
        return WEBSEARCH_V7_PROMPT_VERSION
    return (WEBSEARCH_V6_PROMPT_VERSION if policy.websearch_flow == "v6"
            else WEBSEARCH_PROMPT_VERSION)


def _queries(title: str, target: WebSearchDirTarget) -> tuple[str, ...]:
    """单目录检索词（v4 起不带描述）：《片名》+ 目录名。

    描述只进 prompt（目录说明节），不进检索词——超长指令式查询会把
    搜索引擎的相关性排序带偏到「目录描述的题材域」（如奖项科普页），
    本片资料被挤出前排（20 轮实测：教父带描述 6/6 命中全是奖项百科页、
    0 条本片资料；仅目录名 4/6 命中为本片获奖资料）。

    曾带的 `site:baike.baidu.com` 前缀已删（2026-12-18）：博查实测忽略
    该语法，前缀原样进索引反而污染查询（证据页全是新浪/搜狐等非百度域）。
    """
    return (f"《{title}》{target.dir_name}",)


def _ai_query(title: str, target: WebSearchDirTarget) -> str:
    """AI Search 腿的检索提示词：《片名》+ 目录名 + 目录描述。

    描述只进 AI 提示词、不进 web 检索词（`_queries` 保持 v4 口径）——
    AI Search 是答案生成语义，描述给模型划清「找什么方向的本片资料」；
    网页搜索引擎的相关性排序则会把长指令式查询带偏到题材域（见
    `_queries` 的实测记录）。
    """
    query = f"《{title}》{target.dir_name}"
    if target.description:
        query = f"{query} {target.description}"
    return query


def _v6_queries(title: str, target: WebSearchDirTarget,
                keywords: tuple[str, ...]) -> tuple[str, ...]:
    """v6 单目录检索词：定制复用 v5 首跳，生成按《片名》+关键字逐条。

    `keywords` 为空 = 定制模式（`keyword_source="custom"`，检索词与 v5
    相同）；生成模式的检索词是《片名》+关键字、一条关键字检索一次、
    不加 `site:` 前缀（关键字本身已贴合目录资料方向，见设计 §3.1）。
    生成模式由调用方保证 keywords 非空——空清单已在关键字阶段按
    「关键字生成失败」跳过该目录（ruling R5：不回落定制检索词）。
    """
    if not keywords:
        return _queries(title, target)
    return tuple(f"《{title}》{keyword}" for keyword in keywords)


#: 二跳检索词上限：首轮产出含届次/年份的奖项通常 1–8 条，超过说明
#: LLM 在罗列获奖名单整页（而非本片获奖），逐条二跳不再有增益
_MAX_SECOND_HOP_QUERIES = 4


def _second_hop_queries(title: str, names: tuple[str, ...]) -> tuple[str, ...]:
    """二跳检索词：《片名》+ 奖项名 + 获奖名单。

    v5 口径：首轮 LLM 产出的奖项名含届次/年份（如「第30届金球奖最佳
    剧情」），说明资料里已有线索但被「获奖名单」摘要页省略了细分项——
    用奖项名+「获奖名单」再检索一轮可稳定拉到枚举页（如 1905.com 的
    完整奖项对照页，含最佳导演/编剧/配乐等全部细分项）。不带届次/
    年份的名称（如「模拟来源」）检索词过于泛化，跳过。
    """
    queries: list[str] = []
    for name in names[:_MAX_SECOND_HOP_QUERIES]:
        if _EDITION_YEAR_RE.search(name):
            queries.append(f"《{title}》{name} 获奖名单")
    return tuple(queries)


#: 届次/年份数字模式：第33届 / 2020年 / 第58届 等含数字的届次或年份表达
_EDITION_YEAR_RE = re.compile(r"(第[0-9〇一二三四五六七八九十百千]+届|[12][0-9]{3}年)")


def _merge_summary_outputs(
        first: WebSearchSummaryOutput,
        refined: WebSearchSummaryOutput) -> WebSearchSummaryOutput:
    """二跳产出与首轮合并（union 语义，只增不减）。

    去重键与 `parse_websearch_summary` 同款：**固定值同一 tag_id 只收
    一条**（2026-12-23 用户口径）、泛化值按空白归一名（casefold）一条；
    先到先得——首轮条目保留，refined 只补新条目。二跳重问是整体重采样，
    可能比首轮更差，替换语义（v5 同款）在 2026-12-18 844c 对照里实测丢 9 条
    已命中项，合并保证首轮命中不回退。`dropped` 取两侧并集（审计口径）。
    两侧 refs 各自对本轮资料编号有效，首轮资料在合并资料池中位置不变
    （`_dedupe` 保序），无需重映射。
    """
    kept = list(first.kept)
    seen_fixed = {t.tag.tag_id for t in kept if t.tag.tag_type == "val_fixed"}
    seen_values = {normalize_name(t.name).casefold() for t in kept
                   if t.tag.tag_type == "val_generalized"}
    for item in refined.kept:
        if item.tag.tag_type == "val_fixed":
            if item.tag.tag_id in seen_fixed:
                continue
            seen_fixed.add(item.tag.tag_id)
        else:
            key = normalize_name(item.name).casefold()
            if key in seen_values:
                continue
            seen_values.add(key)
        kept.append(item)
    return WebSearchSummaryOutput(
        kept=tuple(kept),
        dropped=tuple(first.dropped) + tuple(refined.dropped))


def _dedupe(hits: list[SearchHit]) -> list[SearchHit]:
    """跨检索词去重（同 url 视为同一条；无 url 时用标题+正文做键）。"""
    seen: set[str] = set()
    kept: list[SearchHit] = []
    for hit in hits:
        key = hit.url or f"{hit.title}\n{hit.text}"
        if key in seen:
            continue
        seen.add(key)
        kept.append(hit)
    return kept


def _evidence(title: str, hits: list[SearchHit], start_index: int) -> list[Evidence]:
    """检索资料 → 证据卡（`web:{序号}` 前缀按资产内全局递增；`url` 随行
    携带来源链接——审核抽屉/评测报告据此渲染可点的证据出处）。"""
    return [
        Evidence(
            scene_id=f"web:{start_index + index}",
            start_ms=0,
            end_ms=0,
            description=f"《{title}》— {hit.text}"[:_MAX_EVIDENCE_CHARS],
            url=hit.url or None,
        )
        for index, hit in enumerate(hits, 1)
    ]


def _cited_evidence(title: str, hits: list[SearchHit], refs: tuple[int, ...],
                    start_index: int) -> list[Evidence]:
    """归纳标签的证据卡：只取它引用的资料，不是目录全部资料（v6 §3.4）。

    `refs` 是 `SummaryTag.refs`（完整 reason 按出现顺序去重的编号）；落在
    1..len(hits) 之外的编号（模型引了不存在的资料）不产出证据卡。卡号
    沿用 v5 的「目录内资料序号」全局递增口径——引用第 ref 条资料的标签
    拿到 `web:{start_index + ref}`，同一条资料在任何标签里卡号一致、
    跨标签不重号；列表按引用出现顺序排列。
    """
    evidence: list[Evidence] = []
    for ref in refs:
        if 1 <= ref <= len(hits):
            evidence.extend(_evidence(title, hits[ref - 1:ref],
                                      start_index + ref - 1))
    return evidence


class WebSearchProducer:
    """联网搜索生成：片名 → 逐目录检索 → LLM 抽取 → ProducedTag。"""

    mode = "websearch"
    builds_prompt = True
    # 任务级 prompt_version 兜底（tasks/runner.py 起跑时读 producer 类属
    # 性落 meta）：打标任务恒走 v6（编排层 422 拒绝其他取值），故记默认
    # 流程的版本号；v5 评测对照的版本随 meta["prompt"] 由评测侧按
    # flow_prompt_version(policy) 另行落痕。
    prompt_version = flow_prompt_version(GenerationPolicy())

    def __init__(self, *, search_transport=None,
                 settings: Settings | None = None) -> None:
        # search_transport：搜索工具 HTTP 传输注入（测试零网络）；生产留空
        self._search_transport = search_transport
        # settings：run 级副本（评测/测试用），None 时回落 get_settings()
        self._settings = settings

    # ------------------------------------------------------------- 外部依赖

    def _client(self, settings: Settings, llm, flow: str = "",
                provider: str = "", providers: list[str] | None = None):
        """按流程/配置换装子客户端：v7 → function calling 客户端，配置了
        websearch_llm_tools → 带内置工具的客户端，其余复用传入 llm。

        v7（function calling 智能体）：镜像主 LLM 参数构造 OpenAIClient，
        `tools` = 选中供应商们的 function schema（`providers` 来自
        `spec.policy.search_providers`，多选并列下发；`provider` 是
        `spec.policy.search_provider` 的单供应商回落口径——providers
        未传时只用它，保持打标任务/旧评测零变化）、`tool_choice="auto"`
        ——何时检索、搜什么由模型自主决定（client._call 在
        tools+tool_choice 同设时进入 FC 语义，强制不带 response_format）。
        schema 下发与 `_v7_tools` 注册同口径：选中家 key 缺失时该家
        schema 不下发——工具表为空时目录在 `_process_directory_v7` 侧
        跳过留痕，不静默回退另一家。豆瓣获奖页直查（douban）在勾选且
        `settings.douban_awards_enabled` 开启时与供应商 schema 并列下发。

        内置工具入口（v5/v6）：未配置 websearch_llm_tools 时复用传入
        llm——零行为变化；配置了则镜像主 LLM 参数构造 OpenAIClient（经
        extra_body 顶层下发 tools），不设 max_tokens（内置联网搜索的推理
        轮次不可预估，硬卡会掐断检索中途）。

        两条路径 mock / zero_network 都复用传入 llm（v7 的 mock 路径由
        MockLLMClient 的 v7 分支驱动工具循环）。v7 换装只针对真实
        OpenAIClient——生产链 produce 收到的 llm 恒为 make_llm_client
        产物；其余替身（测试桩自带工具循环语义）原样复用。inflight_sem
        经 getattr 继承，与 open/open_websearch 子客户端同款。
        """
        if settings.use_mock_llm or getattr(llm, "zero_network", False):
            return llm
        if flow == "v7" and isinstance(llm, OpenAIClient):
            selected = list(providers) if providers else [provider]
            schemas = []
            for p in selected:
                schema = _V7_PROVIDER_TOOL_SCHEMA.get(p)
                if schema is None:
                    # douban 不在供应商表（独立增益腿，由勾选+开关门控，
                    # 拼装在 _v7_tools 侧同口径处理）；未知供应商仅留痕
                    logger.warning(
                        "联网搜索 v7：供应商 %r 无 function 工具 schema，"
                        "不下发该家工具", p)
                    continue
                if p == "bocha" and not (
                        settings.bocha_search_api_key or "").strip():
                    continue
                if p == "baidu" and not (
                        settings.baidu_search_api_key or "").strip():
                    continue
                schemas.append(schema)
            if settings.douban_awards_enabled and (
                    "douban" in selected if providers else True):
                schemas.append(_V7_DOUBAN_TOOL_SCHEMA)
            if not schemas:
                logger.warning(
                    "联网搜索 v7：选中供应商 %s 均无可用 function 工具"
                    " schema，不下发工具", selected)
                return llm
            return OpenAIClient(
                model=settings.llm_model,
                base_url_env=settings.llm_base_url_env,
                api_key_env=settings.llm_api_key_env,
                temperature=settings.llm_temperature,
                request_interval=settings.llm_request_interval,
                connect_timeout=settings.llm_connect_timeout,
                read_timeout=settings.llm_read_timeout,
                call_timeout=settings.llm_call_timeout,
                max_retries=settings.llm_max_retries,
                extra_body=dict(settings.llm_extra_body)
                if settings.llm_extra_body else None,
                inflight_sem=getattr(llm, "inflight_sem", None),
                tools=schemas,
                tool_choice="auto")
        if not settings.websearch_llm_tools:
            return llm
        return OpenAIClient(
            model=settings.llm_model,
            base_url_env=settings.llm_base_url_env,
            api_key_env=settings.llm_api_key_env,
            temperature=settings.llm_temperature,
            request_interval=settings.llm_request_interval,
            connect_timeout=settings.llm_connect_timeout,
            read_timeout=settings.llm_read_timeout,
            call_timeout=settings.llm_call_timeout,
            max_retries=settings.llm_max_retries,
            extra_body=dict(settings.llm_extra_body)
            if settings.llm_extra_body else None,
            inflight_sem=getattr(llm, "inflight_sem", None),
            tools=settings.websearch_llm_tools)

    def _collect_hits(self, settings: Settings, provider: str, title: str,
                      target: WebSearchDirTarget, llm, queries: tuple[str, ...] = (),
                      *, max_hits: int = _MAX_HITS_PER_DIR,
                      ai_query: str = "",
                      audit_entry: dict | None = None,
                      ) -> tuple[list[SearchHit], str]:
        """跑给定检索词并归一去重，返回 (hits, 失败原因)。

        `queries` 显式传入（首轮 = `_queries()`，二跳 = 奖项名枚举检索，
        v6 生成模式 =《片名》+关键字）；站点限定统一取
        `settings.search_include_sites`（空 = 不限定）；`max_hits` 截断
        进 prompt 的资料条数（v5 = 8，v6 引用取证放宽到 12）。

        双发（bocha + mode="both"，仅首轮）：`ai_query` 非空时先跑一次
        博查 AI Search（提示词 =《片名》+目录名+目录描述，生成式语义
        答案页优先），命中排在 web 命中前、合并去重；AI 腿失败降级纯
        web（错误串入返回值），二跳/百科直连不传 ai_query（纯 web）。
        """
        if getattr(llm, "zero_network", False):
            logger.info("联网搜索：零网络客户端，跳过检索（目录 %s）",
                        target.dir_name)
            return [], ""
        try:
            tool = build_web_search_tool(settings, provider,
                                         transport=self._search_transport)
        except ValueError as exc:
            raise ValueError(f"联网搜索供应商配置有误: {exc}") from None
        include = settings.search_include_sites
        collected: list[SearchHit] = []
        errors: list[str] = []
        ai_hits, ai_error = self._collect_ai_hits(
            settings, provider, target, ai_query, include, audit_entry)
        if ai_error:
            errors.append(ai_error)
        for query in queries:
            found, error = web_search(tool, query,
                                      max_results=_MAX_RESULTS_PER_QUERY,
                                      include=include)
            collected.extend(found)
            if error:
                errors.append(error)
        if ai_hits is not None:
            # 双发：AI 命中在前、web 命中在后，合并去重后截断
            collected = _dedupe(ai_hits + collected)
        return _dedupe(collected)[:max_hits], "；".join(errors)

    def _collect_ai_hits(
        self, settings: Settings, provider: str,
        target: WebSearchDirTarget, ai_query: str, include: str,
        audit_entry: dict | None = None,
    ) -> tuple[list[SearchHit] | None, str]:
        """博查 AI Search 腿（双发时跑，其余 (None, "") = 不跑）。

        直建博查工具（不经聚合——聚合会每次多打一发维基、且维基不认
        mode 参数）以 mode="ai" 执行单条查询；命中随返回值交给
        `_collect_hits` 排在 web 命中前合并去重，失败降级纯 web（错误
        串随第二个返回值并入 search_error）。成功时写审计 `ai_queries`
        （audit_entry 为 None 时跳过留痕）。
        """
        if not ai_query or provider != "bocha":
            return None, ""
        if settings.bocha_search_mode != "both":
            return None, ""
        try:
            tool = make_bocha_search_tool(
                settings.bocha_search_api_key,
                proxy=settings.http_proxy,
                verify_ssl=settings.http_verify_ssl,
                timeout=settings.http_timeout,
                default_mode="web",
                transport=self._search_transport)
        except ValueError as exc:
            logger.warning(
                "联网搜索：目录 %s AI Search 工具构造失败，降级纯 web：%s",
                target.dir_name, exc)
            return None, f"AI Search 构造失败: {exc}"
        # AI Search 与 web 腿同一口径：博查只认 `|` 分隔（`_split_include`
        # 兼容 `,` 分隔的设置值并归一），透传前统一成竖线串。
        sites = _split_include(include)
        result = tool.execute({
            "query": ai_query,
            "mode": "ai",
            "max_results": _MAX_RESULTS_PER_QUERY,
            **({"include": "|".join(sites)} if sites else {}),
        })
        if not result.ok:
            logger.warning(
                "联网搜索：目录 %s AI Search 失败，降级纯 web：%s",
                target.dir_name, result.error)
            return None, f"AI Search 失败: {result.error}"
        if audit_entry is not None:
            audit_entry["ai_queries"] = [ai_query]
        return _normalize_items(result.items), ""

    # ------------------------------------------------- v7 工具执行层

    def _v7_tools(self, settings: Settings,
                  provider: str = "",
                  providers: list[str] | None = None) -> dict[str, object]:
        """构造 v7 的 function 工具表（**只注册选中的供应商**：providers
        多选逐家注册，未传时回落 provider 单家，mode 恒 web；豆瓣获奖页
        直查为独立增益腿——None 口径按开关恒注册，多选口径按勾选+开关）。

        `providers` 来自 `spec.policy.search_providers`（多选并列注册，
        bocha/baidu/wikipedia/douban 任意组合）；`provider` 是
        `spec.policy.search_provider` 的单供应商回落（None 口径，与
        v5/v6 一致）。搜索腿经 `build_web_search_tool` 聚合：主供应商与
        维基百科双发、维基条目前置（v7 的工具执行层只传
        query/max_results/include/sites，不传 mode——聚合的 mode 限制不
        触发；run-21e5 的 Die Hard 2 / Election 两片 10 轮精准检索词全部
        落空，正是博查单腿漏掉了维基首条「改编自某某小说」的 snippet）。
        api key 缺失不注册（构造器不校验 key，缺 key 的工具执行必失败
        ——注册只会浪费模型轮次换「未配置 key」的错误回执），**不静默
        回退另一家**：返回空表由 `_process_directory_v7` 跳过目录留痕；
        其余构造失败同样不进表：模型调不到该工具时收到「工具执行失败」
        的 role=tool 回执。

        豆瓣口径按 providers 是否传入分岔：None（旧口径）时
        `settings.douban_awards_enabled` 开启即恒注册（现状行为，与供应
        商选择正交）；多选列表时按勾选（`"douban" in providers`）与开关
        双门控——未勾选不注册（显式多选 run 不默认带豆瓣）。
        wikipedia 免密钥（MediaWiki 匿名 API），勾选即注册。
        """
        tools: dict[str, object] = {}
        selected = list(providers) if providers else [provider]
        for p in selected:
            try:
                if p == "bocha":
                    if not (settings.bocha_search_api_key or "").strip():
                        raise ValueError("bocha_search_api_key 未配置")
                    tools["bocha_search"] = build_web_search_tool(
                        settings, "bocha",
                        transport=self._search_transport)
                elif p == "baidu":
                    if not (settings.baidu_search_api_key or "").strip():
                        raise ValueError("baidu_search_api_key 未配置")
                    tools["baidu_search"] = build_web_search_tool(
                        settings, "baidu",
                        transport=self._search_transport)
                elif p == "wikipedia":
                    tools["wikipedia_search"] = make_mediawiki_search_tool(
                        proxy=settings.http_proxy,
                        verify_ssl=settings.http_verify_ssl,
                        timeout=settings.http_timeout,
                        transport=self._search_transport)
                elif p == "douban":
                    if not settings.douban_awards_enabled:
                        continue
                    tools["douban_awards"] = make_douban_awards_tool()
                else:
                    raise ValueError(
                        f"供应商 {p!r} 无 v7 搜索工具"
                        "（可选：bocha/baidu/wikipedia/douban）")
            except ValueError as exc:
                logger.warning("联网搜索 v7：%s，模型无法调用搜索工具", exc)
        if not providers and settings.douban_awards_enabled:
            tools["douban_awards"] = make_douban_awards_tool()
        return tools

    def _v7_execute_tool(
        self, settings: Settings, tools: dict[str, object],
        call: dict,
    ) -> tuple[str, list[SearchHit], dict | None, str]:
        """执行单次工具调用，返回 (role=tool content, 新命中, 审计行, 检索词)。

        参数补默认：`max_results` 显式补 6（工具侧默认 10，schema 描述写
        「默认 6」，执行口径以 schema 为准）；站点限定按
        `settings.search_include_sites` 统一补（博查 `include` 竖线串、
        百度 `sites` 列表，模型不感知部署配置）。参数缺失/解析失败/
        工具名未注册/检索失败 → content 写错误回执（不抛异常，模型可换
        方向重试），审计行记 error。返回的新命中未跨调用去重（由调用方
        按目录资料池去重后赋号）。

        douban_awards 特判：参数名是 `award`（非 query）、不分页、结果为
        单条整页枚举——绕开搜索摘要口径的 800 截断（工具侧已按 6000 上
        限截断），`_MAX_HITS_PER_DIR_V6` 的 12 条上限对单条 item 无影响。
        """
        name = str(call.get("function", {}).get("name") or "")
        try:
            arguments = json.loads(call.get("function", {}).get("arguments")
                                   or "{}")
        except (TypeError, ValueError):
            arguments = None
        if not isinstance(arguments, dict):
            return (f"工具 {name} 参数解析失败，请修正后重试或直接交稿。",
                    [], {"tool": name, "query": "", "hit_count": 0,
                         "error": "arguments 不是 JSON 对象"}, "")
        tool = tools.get(name)
        if tool is None:
            known = "、".join(sorted(tools)) or "（本环境未配置任何搜索工具）"
            return (f"工具 {name} 不可用，可用工具：{known}。",
                    [], {"tool": name, "query": "", "hit_count": 0,
                         "error": "工具未注册"}, "")
        if name == "douban_awards":
            return self._v7_execute_douban(tool, arguments)
        query = str(arguments.get("query") or "").strip()
        if not query:
            return ("检索查询词为空，请修正参数后重试或直接交稿。",
                    [], {"tool": name, "query": "", "hit_count": 0,
                         "error": "query 为空"}, "")
        params: dict = {"query": query}
        # 执行口径显式补 max_results：工具侧默认 10，schema 描述「默认 6」
        try:
            max_results = int(arguments.get("max_results")
                             or _MAX_RESULTS_PER_QUERY)
        except (TypeError, ValueError):
            max_results = _MAX_RESULTS_PER_QUERY
        params["max_results"] = max_results
        sites = _split_include(settings.search_include_sites)
        if sites:
            params["include"] = "|".join(sites)
            params["sites"] = sites
        result = tool.execute(params)
        if not result.ok:
            logger.warning("联网搜索 v7：工具 %s 检索失败：%s", name, result.error)
            return (f"检索失败：{result.error}", [],
                    {"tool": name, "query": query, "hit_count": 0,
                     "error": result.error}, query)
        hits = _normalize_items(result.items)[:_MAX_HITS_PER_DIR_V6]
        return "", hits, {"tool": name, "query": query,
                          "hit_count": len(hits), "error": ""}, query

    def _v7_execute_douban(
        self, tool: object, arguments: dict,
    ) -> tuple[str, list[SearchHit], dict | None, str]:
        """douban_awards 工具执行（award 参数；单条整页枚举绕 800 截断）。

        审计行的 `query` 记 award 值（与搜索腿同字段聚合口径）；
        `_normalize_items` 的 MAX_TEXT_CHARS=800 会掐断整页枚举，这里直接
        构造 SearchHit（工具侧 content 已按 6000 上限截断）。

        模型偶发把参数名写成 `query`（与搜索腿同形，run-ee71 实测）：
        这里容错取 `award` 或 `query`，不再让一次键名笔误烧掉一轮。
        """
        award = str(arguments.get("award") or arguments.get("query")
                    or "").strip()
        if not award:
            return ("奖项名为空，请传 award（如：第42届金球奖）后重试"
                    "或直接交稿。", [], {"tool": "douban_awards", "query": "",
                                         "hit_count": 0,
                                         "error": "award 为空"}, "")
        result = tool.execute({"award": award})
        if not result.ok:
            logger.warning("联网搜索 v7：douban_awards 查询失败：%s",
                           result.error)
            return (f"获奖名单查询失败：{result.error}", [],
                    {"tool": "douban_awards", "query": award, "hit_count": 0,
                     "error": result.error}, award)
        items = result.items
        if not items:
            return ("该届获奖名单为空，请换方向核实或直接交稿。", [],
                    {"tool": "douban_awards", "query": award, "hit_count": 0,
                     "error": "无条目"}, award)
        item = items[0]
        hit = SearchHit(
            title=str(item.get("title") or ""),
            url=str(item.get("url") or ""),
            text=str(item.get("content") or ""),
            source="douban_awards")
        return "", [hit], {"tool": "douban_awards", "query": award,
                           "hit_count": 1, "error": ""}, award

    # ------------------------------------------------------------- LLM 抽取

    def _ask(self, llm, prompt: str, spec: GenerationSpec,
             target: WebSearchDirTarget,
             audit_entry: dict) -> WebSearchDirOutput:
        """单目录一次调用 + 一次带纠正提示的重试。

        返回解析结果；LLM 调用失败抛 RuntimeError、两次解析失败抛
        LLMParseError（由 produce 的 per_dir 兜底捕获降级为该目录零产出）。
        """
        catalog_by_id = (
            {tag.tag_id: tag for tag in target.tags}
            if target.is_classify else None
        )
        parse_error: Exception | None = None
        last_raw = ""
        for attempt in range(2):
            text = prompt if attempt == 0 else prompt + WEBSEARCH_RETRY_HINT
            resp = llm.complete([{"role": "user", "content": text}], spec.run_id)
            if not resp.ok:
                raise RuntimeError(
                    f"LLM 调用失败（联网搜索模式，目录 {target.dir_name}）: "
                    f"{resp.raw.get('error')}")
            try:
                output = parse_websearch_output(
                    resp.content, catalog_by_id=catalog_by_id)
                audit_entry["llm_raw"] = resp.content or ""
                audit_entry["parse_retried"] = attempt == 1
                return output
            except LLMParseError as exc:
                parse_error = exc
                last_raw = resp.content or ""
                logger.warning(
                    "联网搜索（目录 %s）第 %d 次输出解析失败：%s；原始输出前 "
                    "400 字：%r", target.dir_name, attempt + 1, exc, last_raw[:400])
        raise LLMParseError(
            f"联网搜索模式重试后仍解析失败（目录 {target.dir_name}）: "
            f"{parse_error}；最后一次原始输出前 400 字：{last_raw[:400]!r}")

    # ------------------------------------------------------- v6 模型调用

    def _ask_keywords(self, llm, prompt: str, spec: GenerationSpec,
                      target: WebSearchDirTarget) -> tuple[str, ...]:
        """v6 关键字生成：一次调用 + 一次带纠正提示的重试。

        解析失败与「清洗后空清单」同口径（ruling R5）：没给出任何可用
        关键字也算生成失败、同样带纠正提示重试一次。LLM 调用失败抛
        RuntimeError、两次尝试仍无可用关键字抛 LLMParseError——调用方
        （`_process_directory_v6`）记「关键字生成失败」并跳过该目录
        （不检索、不回落定制检索词）；LLM 调用失败沿 v5 口径交给
        per_dir 兜底记 dir_error。
        """
        parse_error: Exception | None = None
        last_raw = ""
        for attempt in range(2):
            text = prompt if attempt == 0 else prompt + WEBSEARCH_KEYWORD_RETRY_HINT
            resp = llm.complete([{"role": "user", "content": text}], spec.run_id)
            if not resp.ok:
                raise RuntimeError(
                    f"LLM 调用失败（联网搜索关键字，目录 {target.dir_name}）: "
                    f"{resp.raw.get('error')}")
            try:
                keywords = parse_websearch_keywords(resp.content)
            except LLMParseError as exc:
                keywords = ()
                parse_error = exc
            else:
                if keywords:
                    return keywords
                # 空清单与解析失败同口径（ruling R5）：清洗后没有任何
                # 可用关键字也带纠正提示重试一次，仍空则按生成失败跳过
                parse_error = LLMParseError(
                    "keywords 清洗后为空（未给出 2-5 个检索关键字）")
            last_raw = resp.content or ""
            logger.warning(
                "联网搜索 v6（目录 %s）第 %d 次关键字输出不可用：%s；"
                "原始输出前 400 字：%r", target.dir_name, attempt + 1,
                parse_error, last_raw[:400])
        raise LLMParseError(
            f"联网搜索 v6 关键字重试后仍无可用关键字（目录 {target.dir_name}）: "
            f"{parse_error}；最后一次原始输出前 400 字：{last_raw[:400]!r}")

    def _ask_summary(self, llm, prompt: str, spec: GenerationSpec,
                     target: WebSearchDirTarget, audit_entry: dict,
                     tags_by_id: dict, hit_count: int,
                     ) -> WebSearchSummaryOutput:
        """v6 标签归纳：一次调用 + 一次带纠正提示的重试（v5 `_ask` 同构）。

        返回解析结果；LLM 调用失败抛 RuntimeError、两次解析失败抛
        LLMParseError（由 produce 的 per_dir 兜底捕获降级为该目录零产出）。
        """
        parse_error: Exception | None = None
        last_raw = ""
        for attempt in range(2):
            text = prompt if attempt == 0 else prompt + WEBSEARCH_SUMMARY_RETRY_HINT
            resp = llm.complete([{"role": "user", "content": text}], spec.run_id)
            if not resp.ok:
                raise RuntimeError(
                    f"LLM 调用失败（联网搜索归纳，目录 {target.dir_name}）: "
                    f"{resp.raw.get('error')}")
            try:
                output = parse_websearch_summary(
                    resp.content, tags_by_id=tags_by_id, hit_count=hit_count)
                audit_entry["llm_raw"] = resp.content or ""
                audit_entry["parse_retried"] = attempt == 1
                return output
            except LLMParseError as exc:
                parse_error = exc
                last_raw = resp.content or ""
                logger.warning(
                    "联网搜索 v6（目录 %s）第 %d 次归纳输出解析失败：%s；"
                    "原始输出前 400 字：%r", target.dir_name, attempt + 1, exc,
                    last_raw[:400])
        raise LLMParseError(
            f"联网搜索 v6 归纳重试后仍解析失败（目录 {target.dir_name}）: "
            f"{parse_error}；最后一次原始输出前 400 字：{last_raw[:400]!r}")

    # ------------------------------------------------------------- 二跳检索

    def _refine_with_second_hop(
        self, settings: Settings, provider: str, spec: GenerationSpec,
        llm, target: WebSearchDirTarget, title: str,
        output: WebSearchDirOutput, hits: list[SearchHit],
        hit_counter: int, audit_entry: dict,
    ) -> tuple[WebSearchDirOutput, list[SearchHit], str]:
        """首轮产出含届次/年份的奖项 → 按奖项名再检索一轮，合并证据重问。

        触发条件（全部满足才跳二跳）：
        - 目录产出非空（零产出说明首轮没料，二跳无从选词）；
        - 产出名称含届次/年份数字（枚举页检索词需要锚定具体颁奖届）；
        - 二跳检索有新命中（无新证据时重问只是换一次采样，跳过）。

        新证据与首轮合并去重后重建 prompt（`enumerate_hint=True`：检索
        资料节前加「逐项枚举核对」提示行，与 mock 分流 marker 不冲突）
        再问一次 LLM，产出替换首轮结果。二跳失败（检索失败/LLM 异常）
        降级返回首轮结果——二跳是增益路径，不是正确性依赖。
        """
        names = tuple(
            item.name for item in output.new_tags) if not target.is_classify \
            else tuple(item.tag.tag_name for item in output.catalog_tags)
        hop_queries = _second_hop_queries(title, names)
        if not hop_queries:
            return output, hits, audit_entry.get("search_error", "")
        audit_entry["second_hop"] = {
            "queries": list(hop_queries),
            "query_count": len(hop_queries),
            "hit_count": 0,
            "hits": [],
            "search_error": "",
            "refined": False,
        }
        try:
            hop_hits, hop_error = self._collect_hits(
                settings, provider, title, target, llm, hop_queries)
        except Exception as exc:  # noqa: BLE001 - 二跳失败降级用首轮
            logger.warning(
                "联网搜索：目录 %s 二跳检索失败，沿用首轮结果：%s",
                target.dir_name, exc)
            audit_entry["second_hop"]["search_error"] = str(exc)
            return output, hits, audit_entry.get("search_error", "")
        audit_entry["second_hop"]["search_error"] = hop_error
        audit_entry["second_hop"]["hit_count"] = len(hop_hits)
        audit_entry["second_hop"]["hits"] = [
            {"title": hit.title, "url": hit.url or None, "text": hit.text}
            for hit in hop_hits
        ]
        merged = _dedupe(hits + hop_hits)[:_MAX_HITS_PER_DIR]
        if len(merged) <= len(hits):
            # 无新证据：重问只是换一次采样，不构成增益
            return output, hits, audit_entry.get("search_error", "")
        try:
            if target.is_classify:
                prompt = build_websearch_classify_prompt(
                    title, dir_name=target.dir_name,
                    description=target.description,
                    hits=tuple(merged), candidate_tags=target.tags,
                    enumerate_hint=True)
            else:
                prompt = build_websearch_newword_prompt(
                    title, dir_name=target.dir_name,
                    description=target.description, hits=tuple(merged),
                    enumerate_hint=True)
            refined = self._ask(llm, prompt, spec, target, audit_entry)
        except Exception as exc:  # noqa: BLE001 - 二跳 LLM 失败降级用首轮
            logger.warning(
                "联网搜索：目录 %s 二跳 LLM 失败，沿用首轮结果：%s",
                target.dir_name, exc)
            return output, hits, audit_entry.get("search_error", "")
        audit_entry["second_hop"]["refined"] = True
        audit_entry["parse_dropped"] = refined.dropped
        return refined, merged, audit_entry.get("search_error", "")

    # ------------------------------------------------------------- 主流程

    def produce(self, spec: GenerationSpec, llm, embedder,
                trace=None,
                audit_out: dict | None = None) -> list[ProducedTag]:
        """逐目录产出候选标签；trace 接受并忽略（漏斗追踪仅 closed 采集）。

        按 `spec.policy.websearch_flow` 分流：`v5` 走既有代码路径（联网
        评测对照基线），`v6` 走「关键字 → 检索 → 归纳 → 引用过滤」新
        流程（`_process_directory_v6`），`v7` 走 function calling 智能体
        （`_process_directory_v7`，检索时机与检索词由模型自主决定）。各
        流程共享目标解析（都按 `policy.dir_ids` 过滤目录范围）与 per_dir
        隔离兜底。
        """
        settings = self._settings or get_settings()
        provider = spec.policy.search_provider
        # 多选口径：policy.search_providers 显式传入时 v7 逐家下发/注册，
        # v5/v6 取第一家单发（None = 旧单供应商口径，provider 兜底）
        providers = spec.policy.search_providers or [provider]
        flow = spec.policy.websearch_flow
        # 按流程/配置换装子客户端：v7 → function calling 客户端（tools=
        # 选中供应商们的 schema 列表 + tool_choice="auto"，供应商由
        # policy.search_providers / search_provider 决定），配置了
        # websearch_llm_tools → 带内置工具的客户端，其余复用传入 llm
        # （mock / 零网络桩在 _client 内原样复用，零行为变化）；下游各
        # LLM 调用点（_ask/_ask_keywords/_ask_summary）签名不动
        llm = self._client(settings, llm, flow=flow, provider=provider,
                           providers=spec.policy.search_providers)
        title = (spec.content.asset.title or "").strip()
        if audit_out is not None:
            self._init_audit(audit_out, spec, providers, title)
        library = spec.library
        if library is None:
            logger.warning("联网搜索：标签库不可用，本轮零产出")
            if audit_out is not None:
                audit_out["skipped_reason"] = "标签库不可用"
            return []

        targets = resolve_targets(library, spec.policy.dir_ids)
        if not targets:
            logger.warning(
                "联网搜索：标签库里没有任何 dir_online 目录，本轮零产出")
            if audit_out is not None:
                audit_out["skipped_reason"] = (
                    "标签库里没有 dir_online 类型的目录，本轮零产出"
                    "（请将参与联网搜索的目录设为 dir_online 类型）")
            return []
        if audit_out is not None:
            audit_out["target_dir_count"] = len(targets)
            audit_out["directory_paths"] = {
                target.dir_id: "/".join(target.dir_path)
                for target in targets
            }

        if not title:
            logger.warning("联网搜索：资产片名为空，无法检索，本轮零产出")
            if audit_out is not None:
                audit_out["skipped_reason"] = "资产片名为空，无法检索"
            return []

        produced: list[ProducedTag] = []
        hit_counter = 0
        for target in targets:
            entry = self._dir_entry(target)
            if flow == "v7":
                # v7 目录审计条目：检索词/命中由模型在工具轮里给出（queries
                # 从轮次聚合）；无 keyword_source（模型自主检索）
                entry.update({
                    "task_type": "summary",
                    "tool_rounds": [],
                    "tags_raw_count": 0,
                    "dropped": [],
                    "elapsed_ms": 0,
                })
            elif flow == "v6":
                # v6 目录审计条目：在 v5 骨架之上补新流程字段（task_type
                # 统一记 summary——固定值/泛化值都在一次归纳里产出）
                entry.update({
                    "task_type": "summary",
                    "keyword_source": spec.policy.websearch_keyword_source,
                    "keywords": [],
                    "tags_raw_count": 0,
                    "dropped": [],
                    "elapsed_ms": 0,
                })
            if audit_out is not None:
                audit_out["directories"].append(entry)
            started = time.monotonic()
            try:
                if flow == "v7":
                    dir_produced, hits = self._process_directory_v7(
                        spec, llm, settings, target, title,
                        hit_counter, audit_entry=entry, provider=provider,
                        providers=spec.policy.search_providers)
                elif flow == "v6":
                    dir_produced, hits = self._process_directory_v6(
                        spec, llm, settings, provider, target, title,
                        hit_counter, audit_entry=entry,
                        asset_id=(spec.content.asset.asset_id or "").strip())
                else:
                    dir_produced, hits = self._process_directory(
                        spec, llm, settings, provider, target, title,
                        hit_counter, audit_entry=entry)
            except Exception as exc:  # noqa: BLE001 - per_dir 粒度：单目录失败不牵连
                logger.warning(
                    "联网搜索：目录 %s（%s）处理失败，跳过该目录：%s",
                    target.dir_name, "/".join(target.dir_path), exc)
                entry["dir_error"] = str(exc)
                dir_produced, hits = [], []
            if flow in ("v6", "v7"):
                # 单目录耗时（含跳过路径，审计面板展示慢目录）
                entry["elapsed_ms"] = int((time.monotonic() - started) * 1000)
            hit_counter += len(hits)
            produced.extend(dir_produced)
            if audit_out is not None:
                audit_out["queries"].extend(entry.get("queries", []))
                hop = entry.get("second_hop")
                if hop:
                    audit_out["queries"].extend(hop.get("queries", []))
                audit_out["hits"].extend(entry.get("hits", []))
                if hop:
                    audit_out["hits"].extend(hop.get("hits", []))
                audit_out["catalog_count"] += entry["catalog_count"]
                audit_out["new_tag_count"] += entry["new_tag_count"]

        if audit_out is not None and not produced:
            reasons = [
                f"{entry['dir_name']}: "
                f"{entry.get('dir_error') or entry.get('skipped_reason')}"
                for entry in audit_out["directories"]
                if entry.get("dir_error") or entry.get("skipped_reason")
            ]
            detail = "；".join(reasons) if reasons else "所有目录均未产出标签"
            audit_out["skipped_reason"] = f"所有目录均未产出：{detail}"
        logger.info(
            "联网搜索完成：片名《%s》provider=%s 目录 %d 个 → 分类命中 %d 条、"
            "新词 %d 条", title, "、".join(providers), len(targets),
            sum(1 for t in produced if t.origin == "catalog"),
            sum(1 for t in produced if t.origin == "generated"))
        return produced

    # ------------------------------------------------------------- 单目录子流程

    def _dir_entry(self, target: WebSearchDirTarget) -> dict:
        """单目录审计条目骨架（先落库，后续字段随流程补写）。"""
        return {
            "dir_id": target.dir_id,
            "dir_name": target.dir_name,
            "dir_path": "/".join(target.dir_path),
            "task_type": target.task_type,
            "description": target.description,
            "queries": [],
            "query_count": 0,
            "ai_queries": [],
            "search_error": "",
            "hit_count": 0,
            "hits": [],
            "catalog_count": 0,
            "new_tag_count": 0,
            "tag_count": 0,
            "skipped_reason": "",
            "dir_error": "",
            "llm_raw": "",
            "parse_dropped": 0,
            "parse_retried": False,
        }

    def _process_directory(
        self, spec: GenerationSpec, llm, settings: Settings, provider: str,
        target: WebSearchDirTarget, title: str, hit_counter: int,
        *, audit_entry: dict,
    ) -> tuple[list[ProducedTag], list[SearchHit]]:
        """处理单个目录：检索 → 拼 prompt → LLM → 解析 → 产出行。

        返回 (produced, hits)。
        """
        queries = _queries(title, target)
        audit_entry["queries"] = list(queries)
        audit_entry["query_count"] = len(queries)
        hits, search_error = self._collect_hits(
            settings, provider, title, target, llm, queries,
            ai_query=_ai_query(title, target), audit_entry=audit_entry)
        audit_entry["search_error"] = search_error
        audit_entry["hit_count"] = len(hits)
        audit_entry["hits"] = [
            {"title": hit.title, "url": hit.url or None, "text": hit.text}
            for hit in hits
        ]
        if not hits:
            # 证据口径：没有搜索 API 命中该目录就不产出——不采用 LLM 凭
            # 片名作答的结果（零网络跳过/检索失败/零结果同口径）
            if getattr(llm, "zero_network", False):
                audit_entry["skipped_reason"] = "零网络客户端跳过检索"
            elif search_error:
                audit_entry["skipped_reason"] = f"检索失败：{search_error}"
            else:
                audit_entry["skipped_reason"] = "未检索到相关资料"
            logger.warning(
                "联网搜索：目录 %s 无检索命中（provider=%s，%d 条检索词），"
                "该目录零产出", target.dir_name, provider, len(queries))
            return [], hits

        if target.is_classify:
            prompt = build_websearch_classify_prompt(
                title, dir_name=target.dir_name,
                description=target.description,
                hits=tuple(hits), candidate_tags=target.tags)
        else:
            prompt = build_websearch_newword_prompt(
                title, dir_name=target.dir_name,
                description=target.description, hits=tuple(hits))
        output = self._ask(llm, prompt, spec, target, audit_entry)
        audit_entry["parse_dropped"] = output.dropped

        # ---- 二跳检索（v5）：首轮产出含届次/年份的奖项 → 按奖项名再
        # 检索一轮枚举页，合并证据后重问一次 LLM。治的是「摘要页省略
        # 细分获奖项」型漏检（如搜狗百科摘要只写『最佳导演等奖项』）
        output, hits, search_error = self._refine_with_second_hop(
            settings, provider, spec, llm, target, title, output, hits,
            hit_counter, audit_entry)
        audit_entry["search_error"] = search_error
        audit_entry["hit_count"] = len(hits)
        audit_entry["hits"] = [
            {"title": hit.title, "url": hit.url or None, "text": hit.text}
            for hit in hits
        ]

        evidence = _evidence(title, hits, hit_counter)
        if target.is_classify:
            dir_produced = self._classify_tags(
                spec, target, output, evidence)
        else:
            new_tags = output.new_tags
            if not spec.policy.allow_new_tags:
                logger.info(
                    "联网搜索：策略禁止新词，目录 %s 跳过 %d 条新词",
                    target.dir_name, len(new_tags))
                new_tags = ()
            # 新词条数上限（v10 起与 policy.max_tags 解耦钉常量 30）：
            # max_tags 回归 closed 的 K 专属语义不再外溢；前端本就不暴露
            # 该字段，常量截断即既有默认口径
            if new_tags:
                new_tags = new_tags[:_NEW_TAG_CAP]
            dir_produced = self._new_word_tags(
                spec, target, new_tags, evidence)
        audit_entry["catalog_count"] = sum(
            1 for t in dir_produced if t.origin == "catalog")
        audit_entry["new_tag_count"] = sum(
            1 for t in dir_produced if t.origin == "generated")
        audit_entry["tag_count"] = len(dir_produced)
        return dir_produced, hits

    # --------------------------------------------------- v6 单目录子流程

    def _process_directory_v6(
        self, spec: GenerationSpec, llm, settings: Settings, provider: str,
        target: WebSearchDirTarget, title: str, hit_counter: int,
        *, audit_entry: dict, asset_id: str = "",
    ) -> tuple[list[ProducedTag], list[SearchHit]]:
        """处理单个目录（v6）：关键字 → 检索 → 归纳 → 引用过滤 → 产出行。

        与 v5 的差异（设计 §3）：
        - 词表用 `all_tags`（固定值 + 泛化值都进归纳清单）；目录一个标签
          都没有直接跳过（不检索不调模型）；
        - 生成关键字模式先调一次模型取检索词（解析两次失败或清洗后
          空清单记「关键字生成失败」跳过，不回落定制检索词）；定制模式
          复用 v5 首跳检索词；
        - 零网络客户端在关键字之前就跳过（不调模型，原因文案同 v5）；
        - 定制模式归纳后带二跳检索（`_refine_summary_second_hop`，2026-12-18
          补齐 v5 已有的召回层）：产出含届次实际值时按奖项名补搜一轮枚举
          页、合并证据重问归纳，产出与首轮合并去重（union，只增不减）；
          生成模式与百科直连命中不二跳；
        - 产出标签的证据只取它引用的资料；目录审计 `catalog_count` 记
          固定值标签数、`new_tag_count` 记泛化值标签数。

        返回 (produced, hits)。
        """
        if not target.all_tags:
            audit_entry["skipped_reason"] = "目录下没有标签"
            return [], []
        if getattr(llm, "zero_network", False):
            audit_entry["skipped_reason"] = "零网络客户端跳过检索"
            logger.info("联网搜索 v6：零网络客户端，跳过目录 %s", target.dir_name)
            return [], []

        keywords: tuple[str, ...] = ()
        if spec.policy.websearch_keyword_source == "generated":
            prompt = build_websearch_keyword_prompt(
                title, dir_name=target.dir_name,
                description=target.description, tags=target.all_tags)
            try:
                keywords = self._ask_keywords(llm, prompt, spec, target)
            except LLMParseError as exc:
                # 两次纠正重试仍无可用关键字（解析失败或清洗后空清单，
                # ruling R5）→ 该目录零产出，不检索（设计 §3.1）
                logger.warning(
                    "联网搜索 v6：目录 %s 关键字生成失败，跳过该目录：%s",
                    target.dir_name, exc)
                audit_entry["skipped_reason"] = "关键字生成失败"
                return [], []
            audit_entry["keywords"] = list(keywords)

        queries = _v6_queries(title, target, keywords)
        audit_entry["queries"] = list(queries)
        audit_entry["query_count"] = len(queries)
        # 百科直连实验（env 开关）：定制模式首跳改为直抓百科词条页，
        # 失败回落博查；映射缺该片的 tt 时同样回落
        direct_hit: SearchHit | None = None
        if (baike_direct.enabled()
                and spec.policy.websearch_keyword_source == "custom"):
            direct_hit = baike_direct.build_hit(asset_id, title,
                                                target.dir_name)
        if direct_hit is not None:
            hits, search_error = [direct_hit], ""
            audit_entry["queries"] = [f"baike直连：{direct_hit.title}"]
            audit_entry["query_count"] = 1
            audit_entry["baike_direct"] = direct_hit.url
        else:
            hits, search_error = self._collect_hits(
                settings, provider, title, target, llm, queries,
                max_hits=_MAX_HITS_PER_DIR_V6,
                ai_query=_ai_query(title, target), audit_entry=audit_entry)
        audit_entry["search_error"] = search_error
        audit_entry["hit_count"] = len(hits)
        audit_entry["hits"] = [
            {"title": hit.title, "url": hit.url or None, "text": hit.text}
            for hit in hits
        ]
        if not hits:
            # 证据口径与 v5 相同：没有搜索命中就不产出（检索失败/零结果；
            # 零网络客户端已在关键字之前跳过，不走这里）
            audit_entry["skipped_reason"] = (
                f"检索失败：{search_error}" if search_error
                else "未检索到相关资料")
            logger.warning(
                "联网搜索 v6：目录 %s 无检索命中（provider=%s，%d 条检索词），"
                "该目录零产出", target.dir_name, provider, len(queries))
            return [], hits

        prompt = build_websearch_summary_prompt(
            title, dir_name=target.dir_name, description=target.description,
            hits=hits, tags=target.all_tags)
        tags_by_id = {tag.tag_id: tag for tag in target.all_tags}
        output = self._ask_summary(llm, prompt, spec, target, audit_entry,
                                   tags_by_id, len(hits))
        # ---- 二跳检索（v6·定制）：定制首跳只有一条目录名查询，归纳产出
        # 含届次实际值时按奖项名补搜一轮枚举页重问（生成模式查询已奖项
        # 定向、百科直连命中页即完整获奖页，均不二跳）
        if (spec.policy.websearch_keyword_source == "custom"
                and direct_hit is None and output.kept):
            output, hits, search_error = self._refine_summary_second_hop(
                settings, provider, spec, llm, target, title, output, hits,
                hit_counter, audit_entry, tags_by_id)
            audit_entry["search_error"] = search_error
            audit_entry["hit_count"] = len(hits)
            audit_entry["hits"] = [
                {"title": hit.title, "url": hit.url or None, "text": hit.text}
                for hit in hits
            ]
        audit_entry["tags_raw_count"] = len(output.kept) + len(output.dropped)
        audit_entry["parse_dropped"] = len(output.dropped)
        audit_entry["dropped"] = [
            {"tag_id": item.tag_id, "tag_name": item.tag_name,
             "reason": item.reason, "cause": item.cause}
            for item in output.dropped
        ]

        dir_produced = self._summary_tags(spec, target, output, hits,
                                          hit_counter)
        audit_entry["catalog_count"] = sum(
            1 for t in dir_produced if t.tag_type == "val_fixed")
        audit_entry["new_tag_count"] = sum(
            1 for t in dir_produced if t.tag_type == "val_generalized")
        audit_entry["tag_count"] = len(dir_produced)
        return dir_produced, hits

    # --------------------------------------------------- v7 单目录子流程

    @staticmethod
    def _complete_finalize(llm, strip_finalize: bool, messages: list[dict],
                           run_id: str):
        """v7 交稿阶段 LLM 调用：strip_finalize 时按剥离工具模式请求
        （仅 OpenAIClient 支持 kwarg；mock/测试桩原签名调用）。"""
        if strip_finalize:
            return llm.complete(messages, run_id, strip_tools=True)
        return llm.complete(messages, run_id)

    def _process_directory_v7(
        self, spec: GenerationSpec, llm, settings: Settings,
        target: WebSearchDirTarget, title: str, hit_counter: int,
        *, audit_entry: dict, provider: str = "",
        providers: list[str] | None = None,
    ) -> tuple[list[ProducedTag], list[SearchHit]]:
        """处理单个目录（v7 function calling 智能体循环）。

        与 v6 的差异：检索时机与检索词由模型自主决定——初始消息不带
        资料节，模型按选中供应商们（`providers` =
        policy.search_providers 多选，未传回落 `provider` 单家口径）的
        function schema 发起
        调用，producer 本地执行工具并把命中以 `role=tool` 消息回填（资料
        行沿用 `- [n]` 编号，**编号在目录内全局递增、跨轮续号**），直到
        模型不再调工具（交稿）或轮次达到 `MAX_TOOL_ROUNDS_V7`（此时追加
        强制交稿提示再问一次）。交稿轮解析 `parse_websearch_summary`，
        失败带纠正提示以独立 user 消息追加交稿重试一次（沿 `_ask_summary`
        口径）。产出产出行/审计与 v6 相同口径。

        返回 (produced, hits)；hits = 全部轮次命中的并集（去重后）。
        """
        if not target.all_tags:
            audit_entry["skipped_reason"] = "目录下没有标签"
            return [], []
        if getattr(llm, "zero_network", False):
            audit_entry["skipped_reason"] = "零网络客户端跳过检索"
            logger.info("联网搜索 v7：零网络客户端，跳过目录 %s", target.dir_name)
            return [], []

        selected = list(providers) if providers else [provider]
        tools = self._v7_tools(settings, provider, providers)
        if not tools:
            audit_entry["skipped_reason"] = (
                f"搜索工具未配置（供应商 {'、'.join(selected)} 的 "
                "bocha_search_api_key / baidu_search_api_key 缺失或供应商"
                "无 v7 工具），无法联网核实")
            logger.warning("联网搜索 v7：目录 %s 无可用搜索工具，跳过",
                           target.dir_name)
            return [], []
        if "douban_awards" not in tools:
            # 豆瓣腿未注册（多选口径未勾选，或 settings.douban_awards_
            # enabled=False 硬禁用）：模型若按规则 b) 调 douban_awards 会收到
            # 「工具未注册」回执，可换搜索工具继续——不影响主流程
            logger.info(
                "联网搜索 v7：豆瓣获奖页工具未启用，仅供应商 %s 工具",
                "、".join(selected))

        tags_by_id = {tag.tag_id: tag for tag in target.all_tags}
        messages = build_websearch_agent_messages(
            title, dir_name=target.dir_name, description=target.description,
            tags=target.all_tags)
        hits: list[SearchHit] = []
        seen_urls: set[str] = set()
        # 审计：每轮调用的工具名/参数/命中数（queries 由轮次聚合）
        rounds: list[dict] = []

        # ---- 智能体循环：最多 MAX_TOOL_ROUNDS_V7 轮工具调用
        finalized: LLMResponse | None = None
        for round_index in range(MAX_TOOL_ROUNDS_V7):
            resp = llm.complete(messages, spec.run_id)
            if not resp.ok:
                raise RuntimeError(
                    f"LLM 调用失败（联网搜索智能体，目录 {target.dir_name}，"
                    f"第 {round_index + 1} 轮）: {resp.raw.get('error')}")
            tool_calls = resp.tool_calls or []
            if not tool_calls:
                # 模型交稿（无工具调用）：响应直接进交稿解析，不再重问
                finalized = resp
                break
            # assistant 轮回填（带 tool_calls 原样，供端点续轮）
            messages.append({
                "role": "assistant",
                "content": resp.content or "",
                "tool_calls": tool_calls,
            })
            for call in tool_calls:
                content, new_hits, round_row, query = self._v7_execute_tool(
                    settings, tools, call)
                fresh: list[SearchHit] = []
                if new_hits:
                    fresh = [h for h in new_hits
                             if (h.url or f"{h.title}\n{h.text}") not in seen_urls]
                    for hit in fresh:
                        seen_urls.add(hit.url or f"{hit.title}\n{hit.text}")
                    hits.extend(fresh)
                # 资料行编号：目录内全局递增、跨轮续号（本轮新命中接续编号）
                base = len(hits) - len(fresh)
                lines = [_hit_line(base + i, hit)
                         for i, hit in enumerate(fresh, 1)]
                round_row["new_hit_count"] = len(fresh)
                if fresh:
                    round_row["hit_lines"] = lines
                rounds.append(round_row)
                if query:
                    audit_entry["queries"].append(query)
                messages.append({
                    "role": "tool",
                    "tool_call_id": str(call.get("id") or ""),
                    "content": content if content else "\n".join(lines) or
                    "（本次检索无新命中）",
                })

        if finalized is None:
            # 轮次到上限仍想调工具：追加强制交稿提示再问一次
            messages.append({
                "role": "user",
                "content": WEBSEARCH_V7_FORCE_FINALIZE_HINT,
            })
            audit_entry["forced_finalize"] = True

        # ---- 交稿阶段工具剥离（指令遵循修复，2026-12-25 评测：23/242
        # 目录在交稿轮仍返回 tool_calls → 整目录零产出，贡献 20 个漏检）：
        # 真实 OpenAIClient 交稿请求不下发 tools/tool_choice → FC 语义关闭
        # → response_format=json_object 生效，json 语法强制输出物理阻断
        # 工具调用；网关不支持 json_object 时 complete 内建降级为无 rf
        # 重试（剥离开不依赖降级成功，探针已验证两路径均工作）。非
        # OpenAIClient 替身（mock/测试桩）不传 kwarg——它们的 complete
        # 签名无此参数，且 mock 的 v7 分支在无 tools 请求下天然走交稿语义。
        # 审计键 finalize_tools_stripped 在实际发生剥离调用时设置（循环内
        # 交稿直接复用无新调用，不设——统计只计真实剥离的请求）
        strip_finalize = isinstance(llm, OpenAIClient)

        # ---- 交稿轮（无 tool_calls 的响应）+ 解析失败重试一次 + 引用补救一次
        output = None
        parse_error: LLMParseError | None = None
        last_raw = ""
        finalize_tool_called = False
        for attempt in range(2):
            if attempt == 1:
                # 重试提示按失败原因二选一：交稿轮返回过工具调用 → 专用
                # 提示（讲明工具已禁用）；普通解析失败 → 通用纠正提示
                if finalize_tool_called:
                    messages.append({
                        "role": "user",
                        "content": WEBSEARCH_V7_NO_TOOLS_RETRY_HINT,
                    })
                else:
                    messages.append({
                        "role": "user",
                        "content": WEBSEARCH_SUMMARY_RETRY_HINT,
                    })
                audit_entry["parse_retried"] = True
                finalized = None  # 重试响应必须重新取
            if finalized is not None:
                resp = finalized
                finalized = None
            else:
                resp = self._complete_finalize(
                    llm, strip_finalize, messages, spec.run_id)
                if strip_finalize:
                    audit_entry["finalize_tools_stripped"] = True
                if not resp.ok:
                    raise RuntimeError(
                        f"LLM 调用失败（联网搜索智能体交稿，目录 "
                        f"{target.dir_name}）: {resp.raw.get('error')}")
            last_raw = resp.content or ""
            if resp.tool_calls:
                # 交稿轮还想调工具：把调用记审计但不再执行（提示词已声明
                # 「交稿后再调用工具无效」）——按解析失败走重试
                audit_entry["post_finalize_tool_calls"] = len(resp.tool_calls)
                finalize_tool_called = True
                parse_error = LLMParseError("交稿轮仍返回工具调用")
                continue
            try:
                output = parse_websearch_summary(
                    resp.content, tags_by_id=tags_by_id, hit_count=len(hits))
                break
            except LLMParseError as exc:
                parse_error = exc
                logger.warning(
                    "联网搜索 v7（目录 %s）第 %d 次交稿解析失败：%s；"
                    "原始输出前 400 字：%r", target.dir_name, attempt + 1,
                    exc, last_raw[:400])
        if output is None:
            raise LLMParseError(
                f"联网搜索 v7 交稿重试后仍解析失败（目录 {target.dir_name}）: "
                f"{parse_error}；最后一次原始输出前 400 字：{last_raw[:400]!r}")

        # ---- 引用补救（结构合法但有 CAUSE_CITATION 被过滤的行）：
        # 把首次交稿原文回填对话，追加针对性提示让模型补写 [n] 重交一次；
        # 重交结果带首次 kept 的去重状态解析（prior_kept），新 kept 直接
        # 并入产出，重复行由解析侧去重规则挡住
        if any(item.cause == CAUSE_CITATION for item in output.dropped):
            audit_entry["citation_retried"] = True
            retry_messages = list(messages) + [
                {"role": "assistant", "content": last_raw},
                {"role": "user", "content": WEBSEARCH_CITATION_RETRY_HINT},
            ]
            retry_resp = self._complete_finalize(
                llm, strip_finalize, retry_messages, spec.run_id)
            if not retry_resp.ok or retry_resp.tool_calls:
                logger.warning(
                    "联网搜索 v7（目录 %s）引用补救调用失败或返回工具"
                    "调用，保留首次交稿结果", target.dir_name)
            else:
                try:
                    retry_output = parse_websearch_summary(
                        retry_resp.content, tags_by_id=tags_by_id,
                        hit_count=len(hits), prior_kept=output.kept)
                except LLMParseError:
                    logger.warning(
                        "联网搜索 v7（目录 %s）引用补救输出解析失败，"
                        "保留首次交稿结果", target.dir_name)
                else:
                    output = WebSearchSummaryOutput(
                        kept=tuple(output.kept) + tuple(retry_output.kept),
                        dropped=tuple(output.dropped)
                        + tuple(retry_output.dropped))
                    if retry_output.kept:
                        audit_entry["citation_retry_recovered"] = len(
                            retry_output.kept)
                        last_raw = retry_resp.content or ""

        audit_entry["llm_raw"] = last_raw
        audit_entry["tool_rounds"] = rounds
        audit_entry["tool_round_count"] = len(rounds)
        audit_entry["hit_count"] = len(hits)
        audit_entry["hits"] = [
            {"title": hit.title, "url": hit.url or None, "text": hit.text}
            for hit in hits
        ]
        audit_entry["query_count"] = len(audit_entry["queries"])
        audit_entry["tags_raw_count"] = len(output.kept) + len(output.dropped)
        audit_entry["parse_dropped"] = len(output.dropped)
        audit_entry["dropped"] = [
            {"tag_id": item.tag_id, "tag_name": item.tag_name,
             "reason": item.reason, "cause": item.cause}
            for item in output.dropped
        ]

        dir_produced = self._summary_tags(spec, target, output, hits,
                                          hit_counter)
        audit_entry["catalog_count"] = sum(
            1 for t in dir_produced if t.tag_type == "val_fixed")
        audit_entry["new_tag_count"] = sum(
            1 for t in dir_produced if t.tag_type == "val_generalized")
        audit_entry["tag_count"] = len(dir_produced)
        return dir_produced, hits

    def _refine_summary_second_hop(
        self, settings: Settings, provider: str, spec: GenerationSpec,
        llm, target: WebSearchDirTarget, title: str,
        output: WebSearchSummaryOutput, hits: list[SearchHit],
        hit_counter: int, audit_entry: dict, tags_by_id: dict,
    ) -> tuple[WebSearchSummaryOutput, list[SearchHit], str]:
        """v6·定制的二跳检索（2026-12-18）：首轮归纳产出含届次/年份的
        实际值 → 按「《片名》+实际值+获奖名单」再检索一轮，合并证据后带
        「逐项枚举核对」提示重问一次归纳，产出与首轮**合并**（union，
        只增不减——`_merge_summary_outputs`）。机制与 v5
        `_refine_with_second_hop` 同构——治定制首跳单条目录名查询的
        「摘要页省略细分获奖项」型漏检（2026-12-18 对照实测：同一条首跳
        查询下 v5 的二跳贡献获奖净增 12 条命中，v6·定制缺这层是它召回
        低于 v5 的主因）。首版沿用 v5 的替换语义，844c 对照丢 9 条已命中
        项后改为合并。

        只在定制模式启用（生成模式的查询本身已按奖项定向，二跳边际收益
        低）；百科直连命中时不跳（直连页即本片完整获奖页）。触发条件/
        降级口径与 v5 一致：产出为空或实际值不含届次/年份数字不跳；二跳
        无新证据不重问；检索/LLM 失败降级沿用首轮结果。
        """
        names = tuple(item.name for item in output.kept)
        hop_queries = _second_hop_queries(title, names)
        if not hop_queries:
            return output, hits, audit_entry.get("search_error", "")
        audit_entry["second_hop"] = {
            "queries": list(hop_queries),
            "query_count": len(hop_queries),
            "hit_count": 0,
            "hits": [],
            "search_error": "",
            "refined": False,
        }
        try:
            hop_hits, hop_error = self._collect_hits(
                settings, provider, title, target, llm, hop_queries,
                max_hits=_MAX_HITS_PER_DIR_V6)
        except Exception as exc:  # noqa: BLE001 - 二跳失败降级用首轮
            logger.warning(
                "联网搜索：目录 %s 二跳检索失败，沿用首轮结果：%s",
                target.dir_name, exc)
            audit_entry["second_hop"]["search_error"] = str(exc)
            return output, hits, audit_entry.get("search_error", "")
        audit_entry["second_hop"]["search_error"] = hop_error
        audit_entry["second_hop"]["hit_count"] = len(hop_hits)
        audit_entry["second_hop"]["hits"] = [
            {"title": hit.title, "url": hit.url or None, "text": hit.text}
            for hit in hop_hits
        ]
        merged = _dedupe(hits + hop_hits)[:_MAX_HITS_PER_DIR_V6]
        if len(merged) <= len(hits):
            # 无新证据：重问只是换一次采样，不构成增益
            return output, hits, audit_entry.get("search_error", "")
        try:
            prompt = build_websearch_summary_prompt(
                title, dir_name=target.dir_name,
                description=target.description, hits=merged,
                tags=target.all_tags, enumerate_hint=True)
            refined = self._ask_summary(llm, prompt, spec, target,
                                        audit_entry, tags_by_id, len(merged))
        except Exception as exc:  # noqa: BLE001 - 二跳 LLM 失败降级用首轮
            logger.warning(
                "联网搜索：目录 %s 二跳 LLM 失败，沿用首轮结果：%s",
                target.dir_name, exc)
            return output, hits, audit_entry.get("search_error", "")
        audit_entry["second_hop"]["refined"] = True
        merged_output = _merge_summary_outputs(output, refined)
        audit_entry["second_hop"].update({
            "first_kept": len(output.kept),
            "refined_kept": len(refined.kept),
            "union_kept": len(merged_output.kept),
        })
        return merged_output, merged, audit_entry.get("search_error", "")

    def _summary_tags(
        self, spec: GenerationSpec, target: WebSearchDirTarget,
        output: WebSearchSummaryOutput, hits: list[SearchHit],
        hit_counter: int,
    ) -> list[ProducedTag]:
        """v6 归纳产出：固定值与泛化值都 `origin="catalog"`，`tag_type`
        随库内标签（泛化值的 `tag_name` 是模型给出的实际值）。"""
        library = spec.library
        produced = []
        for item in output.kept:
            tag = item.tag
            produced.append(ProducedTag(
                origin="catalog",
                tag_id=tag.tag_id,
                tag_name=item.name,
                candidate_type=None,
                candidate_description=None,
                relevance_score=None,
                confidence=_CONFIDENCE_WITH_HITS,
                evidence=_cited_evidence(
                    (spec.content.asset.title or "").strip(),
                    hits, item.refs, hit_counter),
                dir_id=target.dir_id,
                target_type=library.scope_of_tag(tag.tag_id),
                target_id=spec.asset_id,
                generation_reason=item.reason or None,
                tag_type=tag.tag_type,
            ))
        return produced

    # ------------------------------------------------------------- 产出行

    def _classify_tags(
        self, spec: GenerationSpec, target: WebSearchDirTarget,
        output: WebSearchDirOutput, evidence: list[Evidence],
    ) -> list[ProducedTag]:
        """分类命中（库内既有标签，tag_id 必填）。"""
        library = spec.library
        produced = []
        for item in output.catalog_tags:
            tag = item.tag
            produced.append(ProducedTag(
                origin="catalog",
                tag_id=tag.tag_id,
                tag_name=tag.tag_name,
                candidate_type=None,
                candidate_description=None,
                relevance_score=None,
                confidence=_CONFIDENCE_WITH_HITS,
                evidence=list(evidence),
                dir_id=tag.dir_id,
                target_type=library.scope_of_tag(tag.tag_id),
                target_id=spec.asset_id,
                generation_reason=item.reason or None,
            ))
        return produced

    def _new_word_tags(
        self, spec: GenerationSpec, target: WebSearchDirTarget,
        new_tags, evidence: list[Evidence],
    ) -> list[ProducedTag]:
        """新词产出（库外，origin="generated"）。"""
        library = spec.library
        title = (spec.content.asset.title or "").strip()
        produced = []
        for item in new_tags:
            reason = item.reason or (
                f"《{title}》{target.dir_name}，联网检索核实")
            produced.append(ProducedTag(
                origin="generated",
                tag_id=None,
                tag_name=item.name,
                candidate_type=None,
                candidate_description=reason,
                relevance_score=None,
                confidence=_CONFIDENCE_WITH_HITS,
                evidence=list(evidence),
                dir_id=target.dir_id,
                target_type=library.scope_of(target.dir_id),
                target_id=spec.asset_id,
                generation_reason=reason,
            ))
        return produced

    # ------------------------------------------------------------- 审计

    @staticmethod
    def _init_audit(audit_out: dict, spec: GenerationSpec, providers: list[str],
                    title: str) -> None:
        audit_out.update({
            "mode": "websearch",
            "asset_id": spec.asset_id,
            "title": title,
            # 供应商留痕：providers = 生效列表（多选 join 或单选回落），
            # provider = 单值口径（旧字段，兼容既有报告/审计消费面）
            "provider": "、".join(providers),
            "providers": list(providers),
            "flow": spec.policy.websearch_flow,
            "prompt_version": flow_prompt_version(spec.policy),
            "skipped_reason": "",
            "target_dir_count": 0,
            "catalog_count": 0,
            "new_tag_count": 0,
            "queries": [],
            "search_error": "",
            "hits": [],
            "directories": [],
            "directory_paths": {},
        })


register_producer(WebSearchProducer())
