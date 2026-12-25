"""联网搜索模式的 LLM 输出解析：单目录任务的 `{"tags": [...]}` 契约。

v2 重构：每个 `dir_online` 目录独立一次 LLM 调用，输出统一为单键
`tags` 数组；元素形态由任务类型决定（producer 传不同的校验词表）：

- **分类任务**：`{"tag_id": ..., "reason": ...}`，tag_id 必须命中该
  目录的候选词表；
- **新词任务**：`{"name": ..., "reason": ...}`，名称走宽松校验
  （长度 ≤ 200、非占位词、去重），不再强制含年份/届次数字。

契约宽松的原因与之前一致——输出是"候选清单"而非逐标签评分：

- 结构性问题（非 JSON、顶层不是对象、tags 不是数组）抛
  `LLMParseError`，由 producer 走一次带纠正提示的重试；
- 单条畸形元素（缺键、类型不对、名称过长/占位、tag_id 不在词表、
  重名/重复）**降级丢弃**并告警——一条坏数据不该毁掉整轮。

v6 增量（关键字检索 + 引用取证）：关键字生成分支的 `keywords` 清洗
（`parse_websearch_keywords`），标签归纳分支的 `tag_id + tag_name +
reason` 逐条校验（`parse_websearch_summary`，引用先于去重名额）——
校验不过的标签不再只计数，而是带着原因（`CAUSE_*`）进 `dropped`，
供审计与评测漏斗展示；引用写法变体归一在 `extract_citations`。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from tagplatform.services.generation.closed.parse import (
    LLMParseError,
    _strip_code_fence,
)
from tagplatform.services.tags.library import TagDef, is_placeholder

logger = logging.getLogger(__name__)

#: 标签全称长度上限：审核端 `_MODIFY_MAX_LEN = 200` 拦长度，源头先按住，
#: 免得产出一条到了审核界面必被拒的候选。
MAX_NAME_CHARS = 200
_MAX_REASON_CHARS = 200

# ---- v6 关键字生成分支 ----

#: 最多保留的检索关键字数（prompt 约束 2-5 个，解析侧兜底）
MAX_KEYWORDS = 5

#: 单个关键字长度上限：超长视为长句，直接丢弃
MAX_KEYWORD_CHARS = 30

# ---- v6 标签归纳分支 ----

#: 归纳 reason 落库截断长度（引用提取用模型给出的完整 reason）
MAX_SUMMARY_REASON_CHARS = 500

#: 过滤原因（目录审计 dropped[].cause / 评测漏斗文案）
CAUSE_FORMAT = "格式错误"
CAUSE_TAG_ID = "tag_id 不在目录标签清单"
CAUSE_NAME = "名称不合法"
CAUSE_DUPLICATE = "重复"
CAUSE_CITATION = "未引用有效资料"

#: 引用写法：`[3]`、`[3,5]`、`[3，5]`、`【3】`、`[ 3，5 ]` 都算（要求闭合
#: 括号）；编号是否落在资料范围内由调用方按 hit_count 判断
_CITATION_RE = re.compile(r"[\[【]\s*(\d+(?:\s*[,，]\s*\d+)*)\s*[\]】]")

#: 关键字黑名单（2026-12-18 用户拍板）：提名/入围/候选类关键字会把提名
#: 名单页拉进检索资料（获奖口径只认实际获奖），清洗阶段确定性丢弃——
#: prompt 规则层的同款约束挡不住模型偶尔照写，这里是兜底
_BANNED_KEYWORD_RE = re.compile(
    r"提名|入围|候选|nomination|nominated", re.IGNORECASE)

#: 泛化值 tag_name 的尾部括号附注（如「第45届奥斯卡金像奖最佳影片
#: （Best Motion Picture of the Year，《教父》，制片人…）」→「第45届
#: 奥斯卡金像奖最佳影片」）：prompt 规则层已约束不写附注，模型偶尔照写
#: 时解析侧确定性剥除（全角（）/半角()，可多段连续剥；中缀括号如机构
#: 缩写保留不动）——与 `_BANNED_KEYWORD_RE` 同款「prompt 规则 + 解析
#: 兜底」双保险
_TRAILING_PAREN_RE = re.compile(r"[\(（][^()（）]*[\)）]\s*$")

__all__ = [
    "MAX_NAME_CHARS",
    "MAX_KEYWORDS",
    "MAX_KEYWORD_CHARS",
    "MAX_SUMMARY_REASON_CHARS",
    "CAUSE_FORMAT",
    "CAUSE_TAG_ID",
    "CAUSE_NAME",
    "CAUSE_DUPLICATE",
    "CAUSE_CITATION",
    "CatalogItem",
    "NewTagItem",
    "WebSearchDirOutput",
    "SummaryTag",
    "DroppedTag",
    "WebSearchSummaryOutput",
    "normalize_name",
    "strip_trailing_parenthetical",
    "parse_websearch_output",
    "parse_websearch_keywords",
    "parse_websearch_summary",
    "extract_citations",
]


@dataclass(frozen=True)
class NewTagItem:
    """一条新词候选（库外，`origin="generated"`）。"""

    name: str
    reason: str = ""


@dataclass(frozen=True)
class CatalogItem:
    """一条分类命中（库内既有标签，`origin="catalog"`）。"""

    tag: TagDef
    reason: str = ""


@dataclass(frozen=True)
class WebSearchDirOutput:
    """单目录一次解析结果（允许为空）。"""

    new_tags: tuple[NewTagItem, ...] = ()
    catalog_tags: tuple[CatalogItem, ...] = ()
    dropped: int = field(default=0)

    @property
    def empty(self) -> bool:
        return not self.new_tags and not self.catalog_tags


def normalize_name(name: str) -> str:
    """名称归一（去首尾空白、压缩内部空白）——用于去重，不用于落库。"""
    return " ".join(name.split())


def strip_trailing_parenthetical(name: str) -> str:
    """剥掉泛化值 tag_name 尾部的括号附注段（`_TRAILING_PAREN_RE`）。

    只剥尾部（中缀括号如机构缩写保留）；全角/半角、多段连续剥并去首尾
    空白。prompt 规则层已约束 tag_name 不写附注，这里是确定性兜底（与
    `_BANNED_KEYWORD_RE` 同款双保险）；剥空返回空串，由调用方按
    `CAUSE_NAME` 丢弃。
    """
    while True:
        stripped = _TRAILING_PAREN_RE.sub("", name).rstrip()
        if stripped == name:
            return stripped
        name = stripped


def _load_object(content: str) -> dict:
    """剥围栏 → json.loads → 顶层对象；模型把对象塞进单元素数组时拆包。"""
    try:
        data = json.loads(_strip_code_fence(content))
    except json.JSONDecodeError as exc:
        raise LLMParseError(f"LLM 输出不是合法 JSON: {exc}") from None
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
        data = data[0]
    if not isinstance(data, dict):
        raise LLMParseError(
            f"LLM 输出不是 JSON 对象（{type(data).__name__}），"
            "本模式要求 {tags: [...]}")
    return data


def _rows(data: dict) -> list:
    """取候选行；缺键 = 无产出，存在但不是数组则视为结构不符。"""
    if "tags" not in data:
        return []
    value = data["tags"]
    if value is None:
        return []
    if not isinstance(value, list):
        raise LLMParseError(
            f"LLM 输出的 tags 不是 JSON 数组（{type(value).__name__}）")
    return value


def _reason(raw: object) -> str:
    return str(raw or "").strip()[:_MAX_REASON_CHARS]


def _valid_new_name(name: str) -> str | None:
    """校验并返回可落库的新词名；不合格返回 None（调用方丢弃并计数）。"""
    if not name:
        return None
    if len(name) > MAX_NAME_CHARS:
        return None
    if is_placeholder(name):
        return None
    return name


def parse_websearch_output(
    content: str,
    *,
    catalog_by_id: Mapping[str, TagDef] | None = None,
) -> WebSearchDirOutput:
    """解析单目录任务的候选行；单条不合格降级丢弃，结构不符抛 LLMParseError。

    `catalog_by_id` 非空 → 按分类契约（tag_id）校验；为空 → 按新词契约
    （name）校验。两类候选不同时出现，调用方按任务类型传参。
    """
    data = _load_object(content)
    rows = _rows(data)

    if catalog_by_id is not None:
        catalog: list[CatalogItem] = []
        seen_ids: set[str] = set()
        dropped = 0
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                logger.warning("联网搜索：分类第 %d 条不是对象，丢弃", index)
                dropped += 1
                continue
            tag_id = str(row.get("tag_id") or "").strip()
            tag = catalog_by_id.get(tag_id)
            if tag is None:
                logger.warning(
                    "联网搜索：分类第 %d 条的 tag_id 不在候选词表里，丢弃：%r",
                    index, tag_id)
                dropped += 1
                continue
            if tag.tag_id in seen_ids:
                dropped += 1
                continue
            seen_ids.add(tag.tag_id)
            catalog.append(CatalogItem(tag=tag, reason=_reason(row.get("reason"))))
        return WebSearchDirOutput(catalog_tags=tuple(catalog), dropped=dropped)

    new_tags: list[NewTagItem] = []
    seen: set[str] = set()
    dropped = 0
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            logger.warning("联网搜索：新词第 %d 条不是对象，丢弃", index)
            dropped += 1
            continue
        name = _valid_new_name(normalize_name(str(row.get("name") or "")))
        if name is None:
            logger.warning(
                "联网搜索：新词第 %d 条名称不合格（空名/占位/超过 %d 字）：%r",
                index, MAX_NAME_CHARS, row.get("name"))
            dropped += 1
            continue
        key = name.casefold()
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        new_tags.append(NewTagItem(name=name, reason=_reason(row.get("reason"))))
    return WebSearchDirOutput(new_tags=tuple(new_tags), dropped=dropped)


# ---- v6：关键字生成分支的解析 ----


def parse_websearch_keywords(content: str) -> tuple[str, ...]:
    """解析关键字生成分支的 `{"keywords": [...]}`，清洗后最多 5 个。

    清洗口径（设计 §3.1 + 2026-12-18 提名词禁令）：去首尾空白、去空、按
    casefold 去重、丢弃超过 `MAX_KEYWORD_CHARS` 字的（长句）、**丢弃含
    「提名/入围/候选/nomination/nominated」的黑名单词**（提名类关键字把
    提名名单页拉进资料——获奖口径只认实际获奖，dddd 实测 12 个获奖 FP
    多源于此），最多保留 `MAX_KEYWORDS` 个。结构性问题（非 JSON 对象、
    keywords 不是数组）抛 `LLMParseError`，由 producer 走纠正重试；缺键
    与 null 视为无产出（空元组）。
    """
    data = _load_object(content)
    if "keywords" not in data:
        return ()
    value = data["keywords"]
    if value is None:
        return ()
    if not isinstance(value, list):
        raise LLMParseError(
            f"LLM 输出的 keywords 不是 JSON 数组（{type(value).__name__}）")
    keywords: list[str] = []
    seen: set[str] = set()
    for raw in value:
        keyword = str(raw or "").strip()
        if not keyword or len(keyword) > MAX_KEYWORD_CHARS:
            continue
        if _BANNED_KEYWORD_RE.search(keyword):
            continue
        key = keyword.casefold()
        if key in seen:
            continue
        seen.add(key)
        keywords.append(keyword)
        if len(keywords) >= MAX_KEYWORDS:
            break
    return tuple(keywords)


# ---- v6：标签归纳分支的解析与校验 ----


@dataclass(frozen=True)
class SummaryTag:
    """一条通过校验的归纳标签。

    固定值标签：`name` 是库内名称，`tag` 即该标签；泛化值标签：`tag` 是
    泛化标签（类别），`name` 是模型给出的实际值（去首尾空白的原串）。
    `refs` 是完整 reason 里按出现顺序去重后的资料编号。
    """

    tag: TagDef
    name: str
    reason: str = ""
    refs: tuple[int, ...] = ()


@dataclass(frozen=True)
class DroppedTag:
    """一条被过滤的归纳标签（`cause` 取 `CAUSE_*` 常量，进审计与漏斗）。"""

    tag_id: str
    tag_name: str
    reason: str = ""
    cause: str = ""


@dataclass(frozen=True)
class WebSearchSummaryOutput:
    """单目录一次归纳解析结果（kept 与 dropped 均允许为空）。"""

    kept: tuple[SummaryTag, ...] = ()
    dropped: tuple[DroppedTag, ...] = ()


def extract_citations(reason: str) -> tuple[int, ...]:
    """提取 reason 里的资料编号（`[3]`、`[3,5]`、`【3】`等写法，见
    `_CITATION_RE`），按出现顺序去重；编号有效性由调用方判断。"""
    refs: list[int] = []
    for match in _CITATION_RE.finditer(reason):
        for part in re.split(r"[，,]", match.group(1)):
            ref = int(part.strip())
            if ref not in refs:
                refs.append(ref)
    return tuple(refs)


def _summarize_row(
    row: object,
    *,
    tags_by_id: Mapping[str, TagDef],
    hit_count: int,
    seen_fixed: set[str],
    seen_values: dict[str, set[str]],
) -> SummaryTag | DroppedTag:
    """对一条归纳行依次检查，通过返回 `SummaryTag`，否则返回 `DroppedTag`
    （步骤与原因见 `parse_websearch_summary`）。"""
    tag_id = row.get("tag_id") if isinstance(row, dict) else None
    tag_name = row.get("tag_name") if isinstance(row, dict) else None
    reason_raw = row.get("reason") if isinstance(row, dict) else None
    tag_id = tag_id.strip() if isinstance(tag_id, str) else ""
    tag_name = tag_name.strip() if isinstance(tag_name, str) else ""
    reason = (reason_raw.strip()[:MAX_SUMMARY_REASON_CHARS]
              if isinstance(reason_raw, str) else "")

    def drop(cause: str) -> DroppedTag:
        return DroppedTag(tag_id=tag_id, tag_name=tag_name,
                          reason=reason, cause=cause)

    # 1. 格式：是对象且 tag_id / tag_name / reason 都是非空字符串
    if not (tag_id and tag_name and reason):
        return drop(CAUSE_FORMAT)
    # 2. tag_id 在目录标签清单里
    tag = tags_by_id.get(tag_id)
    if tag is None:
        return drop(CAUSE_TAG_ID)
    # 3. 类型规则：固定值名称统一写成库内名称；泛化值校验实际值
    #    （剥附注后非空、不超过 MAX_NAME_CHARS 字、不是占位词、不等于
    #    泛化标签名）；尾部括号附注（prompt 规则层已约束、模型偶尔照写）
    #    确定性剥除（中缀括号保留）——剥空或剥完等于泛化标签名即名称
    #    不合法
    if tag.tag_type == "val_generalized":
        name = strip_trailing_parenthetical(tag_name)
        if (not name or len(name) > MAX_NAME_CHARS or is_placeholder(name)
                or name == tag.tag_name):
            return drop(CAUSE_NAME)
    else:
        name = tag.tag_name
    # 4. 引用：完整 reason 里至少一个编号落在 1..hit_count
    refs = extract_citations(reason_raw)
    if not any(1 <= ref <= hit_count for ref in refs):
        return drop(CAUSE_CITATION)
    # 5. 去重：**只有通过引用校验的行才占据去重名额**（2026-12-17
    #    ruling）——引用无效的行被过滤后，后续同名行仍可凭有效引用
    #    产出；否则一条「忘写引用」的坏行会把后面带证据的好行挡成重复
    if tag.tag_type == "val_generalized":
        values = seen_values.setdefault(tag.dir_id, set())
        key = normalize_name(name).casefold()
        if key in values:
            return drop(CAUSE_DUPLICATE)
        values.add(key)
    else:
        # 固定值按 tag_id 去重（2026-12-23 用户口径：多项有据时逐项
        # 分别输出——同一 tag_id 只收一条，不同 tag_id 都可产出）；引用
        # 校验先于占位，坏行不占名额（与泛化值口径对称）
        if tag.tag_id in seen_fixed:
            return drop(CAUSE_DUPLICATE)
        seen_fixed.add(tag.tag_id)
    return SummaryTag(tag=tag, name=name, reason=reason, refs=refs)


def parse_websearch_summary(
    content: str,
    *,
    tags_by_id: Mapping[str, TagDef],
    hit_count: int,
    prior_kept: tuple[SummaryTag, ...] = (),
) -> WebSearchSummaryOutput:
    """解析归纳分支的 `{"tags": [...]}`；单条不合格按序过滤并记原因。

    每条依次检查，任一步不过即进 `dropped`（记录该步原因，后续步骤
    不再做）：

    1. 是对象且 `tag_id`/`tag_name`/`reason` 都是非空字符串 → 否则
       `CAUSE_FORMAT`；
    2. `tag_id` 在 `tags_by_id` 里 → 否则 `CAUSE_TAG_ID`；
    3. 类型规则：泛化值校验名称（先剥尾部括号附注——prompt 规则层已
       约束不写附注，模型偶尔照写时解析侧确定性剥除；非空、不超过
       `MAX_NAME_CHARS` 字、不是占位词、不等于泛化标签名 →
       `CAUSE_NAME`）；固定值名称统一写成库内名称；
    4. 引用里至少有一个编号落在 1..hit_count → 否则 `CAUSE_CITATION`；
    5. 去重（只在通过引用校验后执行）：**固定值同一 tag_id 只收一条**
       （2026-12-23 用户口径：多项有据时逐项分别输出，不同 tag_id 都可
       产出）；泛化值同一目录内按空白归一名一条
       （`CAUSE_DUPLICATE`），实际值保留去首尾空白的原串。

    结构性问题（非 JSON 对象、tags 不是数组）抛 `LLMParseError`，缺键与
    null 视为无产出。引用提取用模型给出的完整 reason；存入
    `SummaryTag.reason` 时截到 `MAX_SUMMARY_REASON_CHARS` 字。

    `prior_kept`：引用补救重交轮（producer 检测到 `CAUSE_CITATION` 后
    让模型补写 [n] 再交一次）传入首次交稿的 kept——其去重名额沿用首轮
    状态，补救轮里重复输出首轮已产出的行按 `CAUSE_DUPLICATE` 过滤，
    只有新行（补写了引用的原被滤行）可产出。
    """
    rows = _rows(_load_object(content))
    kept: list[SummaryTag] = []
    dropped: list[DroppedTag] = []
    seen_fixed: set[str] = set()
    seen_values: dict[str, set[str]] = {}  # dir_id -> 归一名（casefold）集合
    for item in prior_kept:
        if item.tag.tag_type == "val_generalized":
            seen_values.setdefault(item.tag.dir_id, set()).add(
                normalize_name(item.name).casefold())
        else:
            seen_fixed.add(item.tag.tag_id)
    for row in rows:
        outcome = _summarize_row(row, tags_by_id=tags_by_id,
                                 hit_count=hit_count, seen_fixed=seen_fixed,
                                 seen_values=seen_values)
        if isinstance(outcome, DroppedTag):
            dropped.append(outcome)
        else:
            kept.append(outcome)
    return WebSearchSummaryOutput(kept=tuple(kept), dropped=tuple(dropped))
