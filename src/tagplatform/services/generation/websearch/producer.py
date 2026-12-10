"""联网搜索模式（websearch）：只凭片名，联网检索后产出两类标签。

调用方视角：任务 `mode="websearch"` 时执行器经 `get_producer("websearch")`
分发到本类。与 closed/open 的差别：

- **不需要识别内容**：输入只有 `MediaAsset.title`（`spec.content` 由执行器
  合成为仅有片名的空内容），因此没有任何场景证据可摘；
- **不选目录、不设上限门槛**：标签落点由标签库结构决定——奖项进
  `属性类标签 / 获奖情况/荣誉`（库外新词，`origin="generated"`），素材来源
  只在 `内容类标签 / 素材来源` 的既有词表里选（`origin="catalog"`）。两个
  目录缺失就对应零产出，绝不"另找地方放"（`targets.resolve_targets`）；
- **外部依赖是搜索 API**：供应商由 `policy.search_provider` 决定
  （`bocha` | `baidu`），出厂经 `tools.search.build_web_search_tool` 统一
  分发。零网络 LLM 替身（`llm.zero_network`）跳过检索，与检索失败、零
  结果同口径处理。

失败语义：库不可用/落点缺失/片名为空/检索无命中（零网络跳过、检索失败、
零结果）→ 告警 + 空列表（"生成不出来不算失败"），不写半截结果——**证据
只来自搜索 API 命中，不采用 LLM 凭片名作答**；LLM 调用失败抛 RuntimeError、
两次解析失败抛 LLMParseError，由执行器落任务失败（与 closed 同口径，问题
要在界面上看得见）。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import logging

from tagplatform.capabilities.tools.search import (
    SearchHit,
    build_web_search_tool,
    web_search,
)
from tagplatform.services.generation.base import (
    Evidence,
    GenerationSpec,
    ProducedTag,
    register_producer,
)
from tagplatform.services.generation.closed.parse import LLMParseError
from tagplatform.services.generation.websearch.parse import (
    SourceItem,
    WebSearchOutput,
    parse_websearch_output,
)
from tagplatform.services.generation.websearch.prompts import (
    WEBSEARCH_PROMPT_VERSION,
    WEBSEARCH_RETRY_HINT,
    build_websearch_prompt,
)
from tagplatform.services.generation.websearch.targets import (
    WebSearchTargets,
    resolve_targets,
)
from tagplatform.settings import Settings, get_settings

logger = logging.getLogger(__name__)

#: 每类检索词的单次返回条数（两条检索词，合计最多 2×N 条进 prompt）
_MAX_RESULTS_PER_QUERY = 6
#: 进 prompt 的检索资料上限（再多的片段只会淹没片名与规则）
_MAX_HITS = 8
#: 证据卡描述长度上限（审核抽屉里一行内可读）
_MAX_EVIDENCE_CHARS = 300
#: 置信度：有检索命中才有产出（证据口径），产出即有据
_CONFIDENCE_WITH_HITS = 1.0

#: 奖项条数上限（v10 起与 policy.max_tags 解耦：closed 的 K 语义不再
#: 外溢到本模式；30 维持既有默认上限不变）
_AWARD_CAP = 30

__all__ = ["WebSearchProducer"]


def _queries(title: str) -> tuple[str, ...]:
    """两条检索词：奖项一侧与来源一侧分开搜，召回率比单条混合词高。"""
    return (f"《{title}》获奖 奖项 荣誉", f"《{title}》改编自 原著 剧本来源")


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


def _evidence(title: str, hits: list[SearchHit]) -> list[Evidence]:
    """检索资料 → 证据卡（`scene_id` 用 `web:{序号}` 前缀，与本模式无场景对应；
    `url` 随行携带来源链接——审核抽屉/评测报告据此渲染可点的证据出处）。"""
    return [
        Evidence(
            scene_id=f"web:{index}",
            start_ms=0,
            end_ms=0,
            description=f"《{title}》— {hit.text}"[:_MAX_EVIDENCE_CHARS],
            url=hit.url or None,
        )
        for index, hit in enumerate(hits, 1)
    ]


class WebSearchProducer:
    """联网搜索生成：片名 → 检索 → LLM 抽取 → 两类 ProducedTag。"""

    mode = "websearch"
    builds_prompt = True
    prompt_version = WEBSEARCH_PROMPT_VERSION

    def __init__(self, *, search_transport=None,
                 settings: Settings | None = None) -> None:
        # search_transport：搜索工具 HTTP 传输注入（测试零网络）；生产留空
        self._search_transport = search_transport
        # settings：run 级副本（评测/测试用），None 时回落 get_settings()
        self._settings = settings

    # ------------------------------------------------------------- 外部依赖

    def _collect_hits(self, settings: Settings, provider: str, title: str,
                      llm) -> tuple[list[SearchHit], str]:
        """跑两条检索词并归一去重，返回 (hits, 失败原因)。"""
        if getattr(llm, "zero_network", False):
            logger.info("联网搜索：零网络客户端，跳过检索")
            return [], ""
        try:
            tool = build_web_search_tool(settings, provider,
                                        transport=self._search_transport)
        except ValueError as exc:
            raise ValueError(f"联网搜索供应商配置有误: {exc}") from None
        collected: list[SearchHit] = []
        errors: list[str] = []
        for query in _queries(title):
            found, error = web_search(tool, query,
                                      max_results=_MAX_RESULTS_PER_QUERY)
            collected.extend(found)
            if error:
                errors.append(error)
        return _dedupe(collected)[:_MAX_HITS], "；".join(errors)

    # ------------------------------------------------------------- LLM 抽取

    def _ask(self, llm, prompt: str, spec: GenerationSpec,
             targets: WebSearchTargets,
             audit_out: dict | None = None) -> WebSearchOutput:
        """调用 LLM 并把输出解析为两类候选（解析失败重调一次）。"""
        source_by_id = {tag.tag_id: tag for tag in targets.source_tags}
        parse_error: Exception | None = None
        last_raw = ""
        for attempt in range(2):
            text = prompt if attempt == 0 else prompt + WEBSEARCH_RETRY_HINT
            resp = llm.complete([{"role": "user", "content": text}], spec.run_id)
            if not resp.ok:
                raise RuntimeError(
                    f"LLM 调用失败（联网搜索模式）: {resp.raw.get('error')}")
            try:
                output = parse_websearch_output(resp.content,
                                                source_by_id=source_by_id)
                if audit_out is not None:
                    audit_out["llm_raw"] = resp.content or ""
                    audit_out["parse_retried"] = attempt == 1
                return output
            except LLMParseError as exc:
                parse_error = exc
                last_raw = resp.content or ""
                logger.warning("联网搜索第 %d 次输出解析失败：%s；原始输出前 "
                               "400 字：%r", attempt + 1, exc, last_raw[:400])
        raise LLMParseError(
            f"联网搜索模式重试后仍解析失败: {parse_error}；"
            f"最后一次原始输出前 400 字：{last_raw[:400]!r}")

    # ------------------------------------------------------------- 主流程

    def produce(self, spec: GenerationSpec, llm, embedder,
                trace=None,
                audit_out: dict | None = None) -> list[ProducedTag]:
        """产出奖项新词 + 素材来源库内命中；trace 接受并忽略（漏斗追踪仅 closed 采集）。"""
        settings = self._settings or get_settings()
        provider = spec.policy.search_provider
        title = (spec.content.asset.title or "").strip()
        if audit_out is not None:
            audit_out.update({
                "mode": "websearch",
                "asset_id": spec.asset_id,
                "title": title,
                "provider": provider,
                "queries": list(_queries(title)) if title else [],
                "search_error": "",
                "skipped_reason": "",
                "hits": [],
                "target_award_dir": None,
                "target_source_dir": None,
                "source_vocab_count": 0,
                "awards_count": 0,
                "sources_count": 0,
                "parse_dropped": 0,
                "parse_retried": False,
                "llm_raw": "",
            })
        library = spec.library
        if library is None:
            logger.warning("联网搜索：标签库不可用，本轮零产出")
            if audit_out is not None:
                audit_out["skipped_reason"] = "标签库不可用"
            return []
        targets = resolve_targets(library)
        if audit_out is not None:
            if targets.award_dir_id:
                audit_out["target_award_dir"] = "/".join(library.path_of(targets.award_dir_id))
            if targets.source_dir_id:
                audit_out["target_source_dir"] = "/".join(library.path_of(targets.source_dir_id))
            audit_out["source_vocab_count"] = len(targets.source_tags)
        if targets.empty:
            logger.warning(
                "联网搜索：标签库里没有「属性类标签/获奖情况/荣誉」，也没有"
                "「内容类标签/素材来源」的可用词，本轮零产出")
            if audit_out is not None:
                audit_out["skipped_reason"] = (
                    "标签库缺少「属性类标签/获奖情况/荣誉」及「内容类标签/素材来源」可用词"
                )
            return []
        if not title:
            logger.warning("联网搜索：资产片名为空，无法检索，本轮零产出")
            if audit_out is not None:
                audit_out["skipped_reason"] = "资产片名为空，无法检索"
            return []

        hits, search_error = self._collect_hits(settings, provider, title, llm)
        if audit_out is not None:
            audit_out["search_error"] = search_error
            audit_out["hits"] = [
                {"title": hit.title, "url": hit.url or None, "text": hit.text}
                for hit in hits
            ]
        if not hits:
            # 证据口径：没有搜索 API 命中就没有产出——不采用 LLM 凭片名
            # 作答的结果（零网络跳过/检索失败/零结果同口径，均为告警 +
            # 空列表，任务照常 succeeded）
            detail = f"，检索失败：{search_error}" if search_error else ""
            logger.warning(
                "联网搜索：无检索命中（provider=%s%s），本轮零产出",
                provider, detail)
            if audit_out is not None:
                if getattr(llm, "zero_network", False):
                    audit_out["skipped_reason"] = "零网络客户端跳过检索"
                elif search_error:
                    audit_out["skipped_reason"] = f"检索失败：{search_error}"
                else:
                    audit_out["skipped_reason"] = "未检索到相关资料"
            return []

        prompt = build_websearch_prompt(
            title,
            hits=tuple(hits),
            award_names=tuple(tag.tag_name for tag in targets.award_tags),
            source_tags=targets.source_tags,
        )
        output = self._ask(llm, prompt, spec, targets, audit_out=audit_out)

        evidence = _evidence(title, hits)
        confidence = _CONFIDENCE_WITH_HITS
        produced: list[ProducedTag] = []

        awards = output.awards
        if targets.award_dir_id is None:
            awards = ()
        elif not spec.policy.allow_new_tags:
            logger.info("联网搜索：策略禁止新词，跳过 %d 条奖项", len(awards))
            awards = ()
        # 奖项条数上限（v10 起与 policy.max_tags 解耦钉死：max_tags 回归
        # closed 的 K 专属语义不再外溢；字段前端本就不暴露，30 维持既有
        # 默认上限不变）
        if awards:
            awards = awards[:_AWARD_CAP]
        award_scope = library.scope_of(targets.award_dir_id)
        for award in awards:
            produced.append(ProducedTag(
                origin="generated",
                tag_id=None,
                tag_name=award.name,
                candidate_type=None,
                candidate_description=(
                    award.reason or f"《{title}》所获奖项/荣誉，联网检索核实"),
                relevance_score=None,
                confidence=confidence,
                evidence=list(evidence),
                dir_id=targets.award_dir_id,
                target_type=award_scope,
                target_id=spec.asset_id,
                generation_reason=award.reason or None,
            ))

        for item in output.sources:
            produced.append(self._source_tag(item, title, library,
                                            spec.asset_id, confidence,
                                            evidence))

        if audit_out is not None:
            audit_out["awards_count"] = len(awards)
            audit_out["sources_count"] = len(output.sources)
            audit_out["parse_dropped"] = output.dropped
        logger.info(
            "联网搜索完成：片名《%s》provider=%s 检索 %d 条 → 奖项 %d 条、"
            "素材来源 %d 条；解析丢弃 %d 条",
            title, provider, len(hits), len(awards), len(output.sources),
            output.dropped)
        return produced

    @staticmethod
    def _source_tag(item: SourceItem, title: str, library,
                    asset_id: str, confidence: float,
                    evidence: list[Evidence]) -> ProducedTag:
        """素材来源命中（库内既有标签，tag_id 必填）。"""
        tag = item.tag
        return ProducedTag(
            origin="catalog",
            tag_id=tag.tag_id,
            tag_name=tag.tag_name,
            candidate_type=None,
            candidate_description=None,
            relevance_score=None,
            confidence=confidence,
            evidence=list(evidence),
            dir_id=tag.dir_id,
            target_type=library.scope_of_tag(tag.tag_id),
            target_id=asset_id,
            generation_reason=item.reason or None,
        )


register_producer(WebSearchProducer())