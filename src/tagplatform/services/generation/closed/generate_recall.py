"""ICXML 式生成召回（阶段 2.6，2026-12）：LLM 自由生成 → 语义映射回库。

ICXML（arXiv:2311.09649）的 generate+rerank 两段式：LLM 先凭世界知识
对内容自由生成标签词（不受词表限制，天然覆盖向量召回落掉的口语化/
情绪化表述），再把生成词嵌入向量、与库内标签对齐取最高余弦——映射
回库内 tag_id。本模块是向量召回（recall.py）之外的可选加法腿：
`closed_generate_recall` 开关（默认关）经 producer 合并进候选池。

阶段 2.7 扩展（badcase 驱动，131 部全量 run 6c62 根因实测）：一次
生成调用双产出——terms 之外顺路产出 tone_summary（中文基调概括），
由 producer 并入向量召回查询，补「英文内容查询 vs 中文标签索引」的
跨语言缺口（实测中文查询对中文索引余弦 0.73-0.82、英文仅 0.50-0.58）；
prompt 同时加情绪基调词配额与语义场锚例，治生成词跑偏题材维
（weird never 17 部的生成词 0/17 含怪诞语义的实测病灶）。

失败语义（与主判定批的严格语义刻意不同）：传输失败 / 解析失败 /
全部词映射不过阈值 → 返回空列表 + warning 日志，**不抛错不让任务
失败**——加法腿哑火时向量召回照常工作，闭环评测不为它多付一次重试。
解析双形态：新契约 {"terms": [...], "tone": "..."} 直接 json.loads 取两
键（tone 供向量腿查询扩展）；旧形态纯数组（MockLLM 兜底、模型偶发回
退）经本模块 _parse_legacy_array 兼容路径，元素层自做归一：字符串直接
收；对象取 tag/name/label/value 键；归一失败的元素跳过（单条坏数据
不废整批）。

count/min_cos 由 producer 从 settings 读出后传参进来——本模块自身
不 import settings（单一 monkeypatch 面：测试只 patch closed_module.
get_settings 即可控制全部三配置）。

prompt 自拼不走 render_prompt（无模板占位符，花括号红线不适用）；
节头「## 影片基调标签自由生成」在 MockLLM 中走默认空标签分支。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import json
import logging

import numpy as np

from tagplatform.services.generation.assemble import _render_content_text
from tagplatform.services.generation.base import GenerationSpec
from tagplatform.services.generation.closed.parse import (
    LLMParseError, _strip_code_fence)
from tagplatform.services.generation.closed.recall import RecallCandidate
from tagplatform.services.tags.library import TagLibrary, library_index

logger = logging.getLogger(__name__)


def _parse_legacy_array(content: str) -> list:
    """旧形态兜底解析（json.loads 后）：裸数组、单键单列表对象、空对象。

    生成腿自有契约（{"terms": [...], "tone": ...} 之外的旧形态）的兼容
    路径——与 closed 判定批的 v3 键控契约分属两个契约面（生成腿失败
    降级、不抛错，判定批严格重试）。原为 parse._parse_array 的无参
    分支，v3 收紧后私有搬入本模块。
    """
    data = json.loads(_strip_code_fence(content))
    if isinstance(data, dict):
        if not data:
            return []
        lists = [value for value in data.values() if isinstance(value, list)]
        if len(lists) == 1:
            return lists[0]
        raise LLMParseError(
            f"LLM 输出是对象但列表值数量为 {len(lists)}（键: {list(data)}）")
    if not isinstance(data, list):
        raise LLMParseError(f"LLM 输出不是 JSON 数组（{type(data).__name__}）")
    return data

_GEN_HEADER = "## 影片基调标签自由生成"

# prompt 主体（{content_text} 唯一占位符，经 str.replace 注入——输出格式
# 的 JSON 示例含字面花括号 {/}，str.format 会把它们误当占位符语法，
# 故不用 format 而用 replace；正文其余处无字面花括号）
_GEN_PROMPT = "\n".join([
    _GEN_HEADER,
    "",
    "你是一位专业影评人。阅读下方影视内容的结构化描述，凭你的影视",
    "鉴赏知识自由列出最能概括该影片基调、风格与情绪的中文标签词。",
    "要求：",
    "- 标签词简短（1-4 个词），中英文均可；",
    "- 生成 10-20 个词，按先题材风格后情绪基调排序；",
    "- 【硬性配额】至少一半必须是情绪基调词：直接描述观影感受与情绪",
    "  氛围的词（如「压抑」「治愈」「孤独」「温暖」「悲怆」「舒缓」",
    "  「阴郁」「轻快」），题材/类型/叙事手法词（如「黑帮史诗」「非",
    "  线性叙事」「太空歌剧」）不得超过一半；",
    "- 【语义场锚例】若影片基调偏怪诞/邪典，必给出「怪诞」「荒诞不经」",
    "  类词；偏哲理思辨，必给出「引人深思」「发人深省」类词；偏治愈",
    "  温暖，必给出「治愈」「温馨」类词——三类至少覆盖影片实际所属",
    "  的那类；",
    "- 覆盖情绪基调、叙事风格、题材特征等维度；",
    "- 不要复述原文词句，提炼你的专业概括。",
    "",
    "## 影视内容",
    "{content_text}",
    "",
    "## 输出格式",
    '只输出一个 JSON 对象（不要输出其他文字或 Markdown 代码块）：',
    '{"terms": ["标签词1", "标签词2", ...],',
    '"tone": "对整部影片情绪基调的一句中文概括（15-40 字，含正负情绪方向）"}',
])

# 重试提示里的 JSON 示例含字面花括号——同样不走 format（纯整段追加）
_GEN_RETRY_HINT = (
    "\n\n上一次输出无法解析：请只输出一个 JSON 对象，形如 "
    '{"terms": ["标签词1", "标签词2"], "tone": "一句基调概括"}'
    "（terms 是字符串数组、tone 是字符串），不要任何解释文字或 "
    "Markdown 代码块。"
)

# 生成词元素层的对象键名兜底（模型偶发把词包成 {"tag": "..."} 形态，
# MockLLM._open_output 的元素恰是 {"tag": ...}）
_TERM_KEYS = ("tag", "name", "label", "value")

# 生成腿批次的 trace 目录标识（真实目录 id 不含 __ 前缀，快照里天然可分）
_TRACE_DIR = "__generate"


def _extract_terms(parsed: list) -> list[str]:
    """解析数组 → 归一化标签词列表（去空/去重，保序）。

    字符串元素直接收；对象元素按 _TERM_KEYS 取词；取不出词的对象跳过
    （单条坏数据不废整批，与主解析"宽容元素层"口径一致）。tone 是
    顶层 dict 的键、不进元素层——本函数只管词归一化。
    """
    terms: list[str] = []
    seen: set[str] = set()
    for element in parsed:
        term: str | None = None
        if isinstance(element, str):
            term = element.strip()
        elif isinstance(element, dict):
            for key in _TERM_KEYS:
                value = element.get(key)
                if isinstance(value, str) and value.strip():
                    term = value.strip()
                    break
        if not term or term in seen:
            continue
        seen.add(term)
        terms.append(term)
    return terms


def _parse_gen_output(content: str) -> tuple[list, str]:
    """原始输出 → (元素列表, tone 概括)。

    新契约输出 {"terms": [...], "tone": "..."}：直接 json.loads 取两键
    （tone 缺失/非字符串 → 空串）。旧形态纯数组（含 MockLLM 兜底与
    模型偶发回退）走 _parse_legacy_array 兼容路径，tone 为空——生成腿候选
    映射照常工作，只有向量腿的 tone 扩展缺席。
    """
    try:
        data = json.loads(_strip_code_fence(content))
    except json.JSONDecodeError:
        raise LLMParseError(f"LLM 输出不是合法 JSON: {content[:80]!r}") from None
    if isinstance(data, dict) and isinstance(data.get("terms"), list) \
            and "tone" in data:
        tone = data.get("tone")
        tone = tone.strip() if isinstance(tone, str) else ""
        return data["terms"], tone
    return _parse_legacy_array(content), ""


def _generate_terms(llm, spec: GenerationSpec, trace=None
                    ) -> tuple[list[str], str, bool, str]:
    """LLM 自由生成标签词 + 基调概括：一次调用 + 一次格式重试，失败降级。

    返回 (terms, tone, parse_retried, last_content)——tone 为整片基调的
    中文一句话概括（向量腿查询扩展用），parse_retried 供 trace.note_batch
    留痕，last_content 为最后一次调用（无论成败）的原始输出。传输失败
    （resp.ok=False）不重调（client 层已有退避重试），直接降级；解析
    失败（LLMParseError 或任何结构意外）追加纠正提示重调一次，仍失败
    降级空列表 + warning。两条降级路径都只损失生成腿本身，不影响向量
    召回——这是加法腿与主判定批「解析失败抛错」语义的分界。
    trace 非空时按 recall 阶段记每次调用的 token 用量。
    """
    prompt = _GEN_PROMPT.replace(
        "{content_text}", _render_content_text(spec.content))
    last_content = ""
    for attempt in range(2):
        text = prompt if attempt == 0 else prompt + _GEN_RETRY_HINT
        resp = llm.complete([{"role": "user", "content": text}],
                            spec.run_id)
        if trace is not None:
            # 重试是真调用各计一次（usage 缺失按零 tokens 计 calls）
            trace.note_usage("recall", resp.usage)
            trace.note_timing("recall", getattr(resp, "latency_ms", None))
        if not resp.ok:
            logger.warning(
                "生成召回 LLM 调用失败（attempt=%d）：%s", attempt + 1,
                resp.raw.get("error"))
            return [], "", attempt == 1, ""
        last_content = resp.content or ""
        try:
            elements, tone = _parse_gen_output(resp.content)
            terms = _extract_terms(elements)
            if terms:
                return terms, tone, attempt == 1, last_content
            # 空数组：模型一个词都没给，同样按格式问题重调一次，
            # 末次仍空属合法降级（不是解析失败）
            logger.warning(
                "生成召回第 %d 次输出解析出 0 个标签词，原始输出前 200 "
                "字：%r", attempt + 1, last_content[:200])
        except Exception as exc:  # LLMParseError 及任何结构意外统一降级
            logger.warning(
                "生成召回第 %d 次输出解析失败：%s；原始输出前 200 字：%r",
                attempt + 1, exc, last_content[:200])
    return [], "", True, last_content


def generate_recall_candidates(
    library: TagLibrary,
    embedder,
    spec: GenerationSpec,
    llm,
    *,
    count: int,
    min_cos: float,
    trace=None,
) -> tuple[list[RecallCandidate], str]:
    """ICXML 生成腿：LLM 自由生成词 + 基调概括 → 嵌入 → 库内 top-1 余弦映射。

    - 生成词经 embedder.embed(terms, role="query") 嵌入，与
      library_index（spec.policy.dir_ids 范围）对齐，每条库标签取跨
      生成词的最高余弦；
    - 余弦 < min_cos 的标签视为映射失败丢弃；标签按余弦降序截断到
      count（count/min_cos 由 producer 从 settings 读出传入）；
    - count ≤ 0 → 直接返回 ([], "")（不发 LLM 调用，与 recall.py 的
      top_k ≤ 0 guard 对称：腿被配置成零容量时整个短路）；
    - 返回 (candidates, tone)——tone 是生成调用顺路产出的整片基调中文
      一句话概括，producer 把它并入向量腿的 query 列表治「英文查询 →
      中文索引」的跨语言余弦惩罚；生成腿无产出时 tone 为空串，向量腿
      自然回退到纯内容查询；
    - trace 非空时把本次生成调用记成一批（dir_id="__generate"、
      batch=0），原始输出经 raw_rows 进 llm_raw 落盘（snapshot.batches
      只留四键口径，n_batches 每片 +1 是已知且接受的轻微漏斗偏移）；
    - 全程失败降级空列表，不抛错（加法腿红线）。
    """
    if count <= 0:
        return [], ""
    terms, tone, retried, last_content = _generate_terms(llm, spec, trace)
    if not terms:
        return [], ""
    if trace is not None:
        trace.note_batch(_TRACE_DIR, 0, len(terms), retried, last_content)
    index = library_index(library, embedder, spec.policy.dir_ids)
    if not index:
        return [], ""
    vectors = np.asarray(
        embedder.embed(terms, role="query"), dtype=np.float32)
    if vectors.size == 0:
        return [], ""
    matrix = np.stack([tag.vector for tag in index])
    best = (matrix @ vectors.T).max(axis=1)  # 每条库标签跨生成词最高余弦

    by_id = {tag.tag_id: tag for tag in library.tags()}
    ranked = sorted(
        ((float(best[pos]), tag) for pos, tag in enumerate(index)),
        key=lambda pair: (-pair[0], pair[1].tag_id))
    picked: list[RecallCandidate] = []
    seen: set[str] = set()
    for score, tag in ranked:
        if score < min_cos or tag.tag_id in seen:
            continue
        definition = by_id.get(tag.tag_id)
        if definition is None:
            continue
        seen.add(tag.tag_id)
        picked.append(RecallCandidate(
            tag_id=definition.tag_id,
            tag_name=definition.tag_name,
            tag_type=definition.tag_type,
            description=definition.description,
            dir_id=definition.dir_id,
            scope=library.scope_of(definition.dir_id),
            score=score,
            aliases=definition.aliases,
        ))
        if len(picked) >= count:
            break
    return picked, tone
