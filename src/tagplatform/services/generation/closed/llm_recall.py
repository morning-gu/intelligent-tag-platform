"""闭环 LLM 召回两腿（无 reason 契约，闭环策略化 2026-12-23 T4）。

机制移植自 2026-12-23 无 reason 召回臂实验（131 片 127 成功、输出 −81%、
零质量损失；区间话术重试恢复 13% 首轮拒答——2 片顽固语义拒答按该片
失败处理，与其它腿一致）：
- 输出契约 = 裸 id 数组 + 区间话术（给出 {lo} 至 {k} 个、下限
  lo=ceil(0.8·k)）；reason 字段是模型按契约走的锚——召回腿去掉零质量
  损失（实验结论），重排腿不可去（分腿结论见 spec §5.5）；
- 解析宽容链（parse_id_array）：JSON 数组 / 单 list 值 dict / 键值对
  dict 按命中率取序 / 名称回填去重；
- 重试：_MAX_ATTEMPTS=2（首跑 + 1 次纠正重试，错误原文拼接
  DIRECT_RETRY_HEAD + LLM_RECALL_RETRY_TAIL）；429 错误体退避
  min(330, 65×n) 且不消耗 attempt（网关 2026-12 实锤：ok=True 的
  content 是 {"error": ...} 对象）；
- 分数：score=(k−i)/k（1 基名次，末名 0 分）——排序先后即召回分
  （spec §5.1 拍板 3）；分目录 K=n_i 由共享配额器 per_dir_budgets
  分配，dir 内 (n_i−i)/n_i。

分层红线：本模块不得 import fastapi（recall.py 同款）。
"""

from __future__ import annotations

import json
import logging
import math
import time

from tagplatform.capabilities.prompts.templates import (
    DIRECT_CONTENT_HEADER, DIRECT_GOAL, DIRECT_RETRY_HEAD, DIRECT_STAND,
    DIRECT_STAND_EMO_SYNONYM, DIRECT_STAND_HEADER, LLM_RECALL_FORMAT,
    LLM_RECALL_RETRY_TAIL)
from tagplatform.services.generation.closed.parse import (
    LLMParseError, _fold_name, _strip_code_fence, build_name_index)
from tagplatform.services.generation.closed.recall import (
    RecallCandidate, per_dir_budgets)
from tagplatform.services.generation.closed.run_config import (
    RECALL_PROMPT_DEFAULT)
from tagplatform.services.generation.closed.scorer import relevance_material
from tagplatform.services.generation.closed.tag_block import (    eligible_tags,

    group_tags_by_dir, render_multi_dir_candidate_block)
from tagplatform.services.tags.library import TagDef, TagLibrary

logger = logging.getLogger(__name__)

# trace 批次行的目录标识（LLM 召回不按真实目录分批——与 direct 的
# "direct"、生成腿的 "__generate" 同款语义）
TRACE_DIR = "llm_recall"

# 首跑 + 1 次纠正重试（spec §5.4 拍板 3；429 退避不消耗 attempt——但
# 连续 429 达 _MAX_429 次即放弃，防配额耗尽型挂死）
_MAX_ATTEMPTS = 2
_MAX_429 = 3
_SLEEP = time.sleep

# 节头沿用 2026-12-23 实验验证过的文案（131 片 127 成功——与
# direct_select 的「# 目标/# 标签列表/# 输出要求」不同，实验口径是
# 本腿的证据基准）
_GOAL_HEADER = "# 任务"
_TAGS_HEADER = "# 候选标签"
_FORMAT_HEADER = "# 输出格式"


def _resolve(tid: str, valid_ids: set[str], name_index: dict) -> str | None:
    if tid in valid_ids:
        return tid
    return name_index.get(_fold_name(tid))


def parse_id_array(raw: str, valid_ids: set[str], name_index: dict,
                   k: int, min_n: int) -> list[str]:
    """裸数组宽容解析：数组 / 单 list 值 dict / 键值对 dict（键序=相关
    度序，按命中率取键或值）/ 名称回填去重；有效数 < min_n →
    LLMParseError（触发纠正重试）。"""
    try:
        data = json.loads(_strip_code_fence(raw))
    except (ValueError, TypeError) as exc:
        raise LLMParseError(f"输出不是合法 JSON: {exc}") from None
    if isinstance(data, dict):
        lists = [value for value in data.values() if isinstance(value, list)]
        if len(lists) == 1:
            data = lists[0]
        else:
            scalars = [(key, value) for key, value in data.items()
                       if isinstance(value, (str, int))]
            keys_seq = [str(key).strip() for key, _ in scalars]
            values_seq = [str(value).strip() for _, value in scalars]
            keys_hit = sum(1 for x in keys_seq
                           if _resolve(x, valid_ids, name_index))
            values_hit = sum(1 for x in values_seq
                             if _resolve(x, valid_ids, name_index))
            if keys_hit >= values_hit and keys_hit:
                data = keys_seq
            elif values_hit:
                data = values_seq
            else:
                raise LLMParseError(
                    f"输出对象无可用 id 序列（{len(data)} 键）")
    if not isinstance(data, list):
        raise LLMParseError(f"输出不是 JSON 数组（{type(data).__name__}）")
    out: list[str] = []
    seen: set[str] = set()
    for element in data:
        tid = None
        if isinstance(element, (str, int)):
            tid = str(element).strip()
        elif isinstance(element, dict):
            for key in ("tag_id", "tag", "name", "id"):
                value = element.get(key)
                if isinstance(value, (str, int)) and str(value).strip():
                    tid = str(value).strip()
                    break
        if not tid:
            continue
        resolved = _resolve(tid, valid_ids, name_index)
        if resolved and resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    if len(out) < min_n:
        raise LLMParseError(f"仅 {len(out)} 个有效 id（要求 ≥{min_n}）")
    return out[:k]


def _error_body(text: str | None) -> str | None:
    """网关错误体识别：ok=True 的 content 是 {"error": ...}（2026-12
    实锤形态）。返回 "429" / "error"，非错误体返回 None。"""
    s = _strip_code_fence(text or "").lstrip()
    if s.startswith("{") and ('"error"' in s[:200] or '"code"' in s[:200]):
        return "429" if '"code": 429' in s[:200] else "error"
    return None


def _build_prompt(spec, tags: list[TagDef], k: int, lo: int,
                  prompt_variant: str = RECALL_PROMPT_DEFAULT) -> str:
    """五节提示词：goal/stand 原文沿用 DIRECT_*（实验口径），format 段
    换裸数组区间契约（LLM_RECALL_FORMAT）。prompt_variant=emotion_synonym
    时选择标准段换 DIRECT_STAND_EMO_SYNONYM（情感氛围近义消歧，弱模型
    提升实验 2026-12-29），其余同 REF 口径。"""
    stand = (DIRECT_STAND if prompt_variant == RECALL_PROMPT_DEFAULT
             else DIRECT_STAND_EMO_SYNONYM)
    return "\n\n".join([
        _GOAL_HEADER + "\n" + DIRECT_GOAL.format(k=k),
        DIRECT_STAND_HEADER + "\n" + stand.format(k=k),
        _TAGS_HEADER + "\n" + render_multi_dir_candidate_block(
            group_tags_by_dir(spec.library, tags)),
        DIRECT_CONTENT_HEADER + "\n" + relevance_material(spec),
        _FORMAT_HEADER + "\n" + LLM_RECALL_FORMAT.format(k=k, lo=lo),
    ])


def llm_recall_candidates(library: TagLibrary, spec, llm,
                          tags: list[TagDef], *, k: int,
                          prompt_variant: str = RECALL_PROMPT_DEFAULT,
                          trace=None) -> list[RecallCandidate]:
    """LLM 全局召回：一次调用按相关度输出 id 数组，score=(k−i)/k。

    - k 钳到 [1, len(tags)]，区间下限 lo=max(1, ceil(0.8·k))；
    - _MAX_ATTEMPTS=2：首跑 + 1 次纠正重试（错误原文回拼）；429 错误体
      退避 min(330, 65×n) 且不消耗 attempt；两轮仍不合格抛 LLMParseError；
    - trace 非空时记一批（dir_id=TRACE_DIR，parse_retried=非首轮）。
    """
    if not tags:
        raise ValueError("候选标签为空，请先导入标签库")
    k = max(1, min(int(k), len(tags)))
    lo = max(1, math.ceil(0.8 * k))
    by_id = {tag.tag_id: tag for tag in tags}
    valid_ids = set(by_id)
    name_index = build_name_index(
        (tag.tag_id, tag.tag_name, tag.aliases) for tag in tags)
    prompt = _build_prompt(spec, tags, k, lo, prompt_variant)
    attempt = 0
    n429 = 0
    last_error: str | None = None
    while attempt < _MAX_ATTEMPTS:
        if attempt == 0:
            text = prompt
        else:
            text = (prompt + DIRECT_RETRY_HEAD + str(last_error) + "。"
                    + LLM_RECALL_RETRY_TAIL.format(k=k, lo=lo))
        resp = llm.complete([{"role": "user", "content": text}],
                            spec.run_id, json_mode=False)
        if trace is not None:
            # 阶段用量（片内并发+用量统计 2026-12）：重试/429 退避轮都是
            # 真调用，各计一次（usage 缺失按零 tokens 计 calls）
            trace.note_usage("recall", resp.usage)
            trace.note_timing("recall", getattr(resp, "latency_ms", None))
        if not resp.ok:
            raise RuntimeError(
                f"LLM 调用失败（LLM 召回）: {resp.raw.get('error')}")
        kind = _error_body(resp.content)
        if kind == "429":
            n429 += 1
            if n429 > _MAX_429:
                # 配额耗尽型持续 429 不是瞬时限流：达上限放弃该片（终评
                # I3——无上限退避会让 worker 永久挂起，run 无法收敛）
                raise RuntimeError(
                    f"LLM 召回连续 429 限流超 {_MAX_429} 次（run="
                    f"{spec.run_id}），放弃该片")
            wait = min(330, 65 * n429)
            logger.warning("LLM 召回 429 限流，退避 %ds（run=%s）",
                           wait, spec.run_id)
            _SLEEP(wait)
            continue  # 限流不消耗 attempt（上限内）
        if kind is None:
            try:
                ids = parse_id_array(resp.content, valid_ids, name_index,
                                     k, lo)
                if trace is not None:
                    trace.note_batch(TRACE_DIR, 0, len(ids), attempt > 0,
                                     resp.content or "")
                return [
                    RecallCandidate(
                        tag_id=tid,
                        tag_name=by_id[tid].tag_name,
                        tag_type=by_id[tid].tag_type,
                        description=by_id[tid].description,
                        dir_id=by_id[tid].dir_id,
                        scope=library.scope_of(by_id[tid].dir_id),
                        score=(k - rank) / k,
                        aliases=by_id[tid].aliases,
                    )
                    for rank, tid in enumerate(ids, start=1)
                ]
            except LLMParseError as exc:
                last_error = str(exc)
        else:
            last_error = ("模型拒答: "
                          + _strip_code_fence(resp.content or "")
                          .lstrip()[:120])
        attempt += 1
    raise LLMParseError(
        f"LLM 召回重试 {_MAX_ATTEMPTS} 次后仍不合格: {last_error}")


def llm_recall_per_dir(library: TagLibrary, spec, llm, *, top_k: int,
                       multiplier: int, per_dir_cap: int, batch: int,
                       lambda_: int, dir_ids: list[str] | None = None,
                       trace=None) -> list[RecallCandidate]:
    """LLM 分目录召回：共享配额器（per_dir_budgets）分各 dir K=n_i，
    逐 dir 一次调用（dir 内标签子集进 prompt——目录隔离），dir 内
    score=(n_i−i)/n_i；拼接按目录库序。"""
    eligible = eligible_tags(library, dir_ids)
    if not eligible:
        # 内容级候选域为空（纯挂载粒度库）→ 腿降级空列表不抛错（镜像
        # 生成腿哑火先例；调用方 run_recall_strategies 同口径）
        return []
    tags_by_dir: dict[str, list[TagDef]] = {}
    n_by_dir: dict[str, int] = {}
    for tag in eligible:
        tags_by_dir.setdefault(tag.dir_id, []).append(tag)
        n_by_dir[tag.dir_id] = n_by_dir.get(tag.dir_id, 0) + 1
    budgets = per_dir_budgets(
        n_by_dir, k=top_k, multiplier=multiplier, batch=batch,
        lambda_=lambda_, per_dir_cap=per_dir_cap)
    out: list[RecallCandidate] = []
    for directory in library.dirs():
        tags = tags_by_dir.get(directory.dir_id)
        if not tags:
            continue
        k_dir = budgets.get(directory.dir_id, 0)
        if k_dir <= 0:
            continue
        out.extend(llm_recall_candidates(
            library, spec, llm, tags, k=k_dir, trace=trace))
    return out
