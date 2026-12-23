"""LLM 输出解析：closed 评分腿（v5 平契约）的 JSON 契约校验。

client 层只管传输不做解析（client.py 的分工承诺），本模块把 LLM 文本
解析为受校验的元素列表：
- parse_unified_output（scorer 拆分新臂，Phase 1+2，2026-12-15）：平契约
  {"tags": [{tag_id, score, reason}]}，relevance 与各证据腿 scorer 共用
  （2026-12-15 拍板
  §0-1 全量打分）。与历史口径的分野：score 越界钳位而非拒绝；输出
  tag_id 集必须恰等于输入候选清单（缺失/未知/元素级重复均拒）。
  Phase 5（2026-12-16）起是闭环多腿评分腿的解析契约；整库直选臂的
  解析契约是下方 parse_direct_output。
- parse_direct_output / build_name_index（闭环评测「整库直选」对照臂，
  2026-12-20，spec
  docs/superpowers/specs/2026-12-20-closed-direct-select-design.md）：直选
  契约 {"tags": [{tag_id, reason}]} 恰好 K 个元素、保持模型输出顺序。
  顶层与平契约同一把尺子（_parse_keyed_tags），元素校验换成「数量 = K、
  tag_id 在候选里（不在时按标签名/别名唯一回填）、不重复、reason 非空」，
  全部违规收集后一次抛出（元素位置从 1 起）。

退役注记（2026-12-16，Phase 5 Task 3）：v4 嵌套契约族
（parse_closed_output / _validate_closed_items / _check_five_point_score
/ _CLOSED_* 常量——元素 {tag_id, applicability, strengths} 三键 +
三模态节 + evidences 场景 map）随 legacy 打分臂退役删除：
producer 恒走 v5 多腿（prompt_version 7），生产链不再产生 v4 形态输出，
历史沿革（v3 四层深 → v4 拍平、三处 v3 宽容兜底随结构删除）见 git 历史。v3.1 重复键钩子（_reject_duplicate_keys）原样保留
（D6）——仍是平契约顶层的组成部分。

键控顶层的缘由（2026-12-11 评测实锤，run-20261211-120540-0ce3）：
客户端 response_format=json_object 强制对象输出，与旧模板「只输出 JSON
数组」矛盾——980 个历史成功批次裸数组 0 次、单键包装 777 次（键名漂移
五种：tags 543/selected_tags 220/results 10/result 3/selected 1）、
单判定直返 79 次；端点退化时返回裸 {}（123 次）被旧「空 dict 容忍」
静默采信为「未选中任何标签」，吞掉 34% 批次判定。契约改到 json_object
可产出的唯一形态（恰含 tags 键）后，裸 {}、键名漂移、单判定直返全部
落 LLMParseError → v7 重试 → 持续失败任务响亮失败。

模式 B（开放生成）自 2026-11 起改由 `generation/mtg/parse.py` 解析
（多轮 + 合并 + judge 的契约与本文件不同），旧 `parse_open_output` 已随
旧实现一并删除。

任何结构偏离抛 LLMParseError，消息含首个坏元素位置（0 起下标）；直选
解析收集全部违规后一次抛出（位置从 1 起——重试提示要把违规点一次
列全）。解析重试的编排归任务 8 执行器，本模块不做重试。
分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence

logger = logging.getLogger(__name__)

# 模型随机加的 markdown 代码围栏：```json\n...\n``` 或裸 ```（2026-11-20
# 生产实测：Qwen3.8-27B temperature=0.7 下同 payload 一次裸 JSON、一次带
# 围栏，裸 json.loads 在首字符反引号上抛 "char 0"）。非贪婪 + $ 锚定保证
# 只剥首尾整圈围栏，JSON 字符串内部出现的 ``` 不受影响。
_FENCE_RE = re.compile(r"^```[\w-]*[ \t]*\n?(.*?)\n?[ \t]*```[ \t]*$", re.S)


class LLMParseError(Exception):
    """LLM 输出结构不符合契约（非 JSON / 非数组 / 缺键 / 分值越界）。"""


# 平契约（scorer 拆分，2026-12-15）：元素三键平铺，无嵌套模态节。
# v4 嵌套契约常量（_CLOSED_REQUIRED/_CLOSED_MODALITIES 等）已随 legacy
# 臂退役删除（Phase 5 Task 3，2026-12-16）——见模块 docstring 退役注记。
_UNIFIED_REQUIRED = ("tag_id", "score", "reason")
# scene_id 引用正则（拍板 §0-7：evidence 从 reason 正则提取）：
# score>=3 的 reason 须引用形如 scene_003 的场景键。Task 7 的 Evidence
# 提取复用本正则同源匹配——校验放行的 reason 提取端必然提得出证据，
# 两端不会一把尺子宽一把尺子严。**不带 \b 词边界**（2026-12-15 真跑
# 实锤，run-20261215-150513-fa2f）：Python re 的 \w 含 CJK，Qwen 输出
# 「scene_010中…」在 0→中 之间无词边界，\b 会系统性误拒全部中文贴邻
# 引用；提取端对未知 scene_id 另有精确校验（查场景表跳过），此处
# 无边界放宽不引入误提。
_SCENE_REF_RE = re.compile(r"scene_\d+")


def _bad_element(index: int, reason: str) -> LLMParseError:
    """带首个坏元素位置（0 起下标）的解析错误。"""
    return LLMParseError(f"LLM 输出第 {index} 个元素非法：{reason}")


def _strip_code_fence(content: str) -> str:
    """剥掉包住整个输出的 markdown 围栏（```json ... ```），无围栏原样返回。"""
    m = _FENCE_RE.match(content.strip())
    return m.group(1).strip() if m else content


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    """object_pairs_hook：同一对象内重复键 → LLMParseError。

    2026-12-13 评测实锤（run-20261212-100914-a02b）：json_object 模式下
    Qwen 偶发把多个标签块挤进 tags 数组的同一个元素——同一对象内重复
    出现 "tag_id"/"applicability"/"strengths" 键。json.loads 默认保留最后
    一个键，产物恰好是合法单标签，契约校验放行 → 静默吞判定（该 run
    50/300 批次、624 个判定只剩 525）。重复键在此响亮拒绝，交给上层
    v7 重试链重调。钩子异常直接透出 json.loads（不是 JSONDecodeError，
    不被本层 except 吞掉）。v4 起同一把尺子天然覆盖 evidences 场景 map
    内的重复 scene 键（spec D6）。
    """
    keys = [key for key, _ in pairs]
    duplicated = sorted({key for key in keys if keys.count(key) > 1})
    if duplicated:
        raise LLMParseError(
            f"LLM 输出对象含重复键: {duplicated}——多个标签块被合并进同一"
            "个对象，每个标签须为 tags 数组的独立元素")
    return dict(pairs)


def _parse_keyed_tags(content: str) -> list:
    """json.loads → 顶层必须恰为 {"tags": [...]}（键控契约）。

    剥围栏后解析：非 dict、键集非 {"tags"}、"tags" 值非数组均抛
    LLMParseError（消息含实际形态——键名列表或类型名，重试提示据此
    纠正）；对象内重复键同样抛（v3.1，见 _reject_duplicate_keys）；
    合法时返回 tags 数组（空数组合法 = 本批均不适用）。
    """
    try:
        data = json.loads(_strip_code_fence(content),
                          object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as e:
        raise LLMParseError(f"LLM 输出不是合法 JSON: {e}") from None
    if not isinstance(data, dict) or set(data) != {"tags"}:
        shape = (f"对象，键 {sorted(data)}" if isinstance(data, dict)
                 else type(data).__name__)
        raise LLMParseError(
            'LLM 输出顶层必须是恰含 "tags" 键的 JSON 对象 '
            f'{{"tags": [...]}}（当前: {shape}）')
    items = data["tags"]
    if not isinstance(items, list):
        raise LLMParseError(
            f'"tags" 值必须是数组（当前 {type(items).__name__}）')
    return items


def _validate_unified_items(items: list, candidate_ids: list[str]) -> list[dict]:
    """逐元素校验平契约：{tag_id, score, reason} 三键齐全 + 全量覆盖。

    元素：tag_id（str|int→str，非空——数字型 id 转换就地写回）、score
    （bool 排除、必须 int；越界**钳位**到 [1,5] 而非拒绝——拍板 1 全量
    打分契约下，为一次越界分值丢掉整批判定再走重试不划算，与退役 v4
    嵌套契约的严格口径（越界即拒）有意分野）、reason（非空 str）。

    scene 引用 best-effort（2026-12-15 真跑拍板方案 3，run
    2026-12-15-152756-409a 实锤）：score>=3 的 reason 不再因缺 scene_id
    引用硬拒——Qwen3.8-27B 对氛围/风格类标签稳定写全片论述不引场景
    （重试也不补），原设计 §4.2 第 5 步的硬校验成批杀片；现仅靠模板
    文案请求引用（尽量保全审计材料），提取端（scorer.extract_evidence）
    对无引用 reason 产出空 evidence——审计降级，指标与证据腿路径零影响。

    完整性（拍板 1，设计 §4.2 第 6 步）：输出 tag_id 集必须恰等于
    set(candidate_ids)——缺失（模型跳过"不适用"标签）、未知（幻觉 id）、
    元素级重复（多个元素挤进同一 tag_id，与 _reject_duplicate_keys 的
    对象内重复键互补）均抛 LLMParseError，消息列出触犯 id，交给上层
    v7 重试；空候选 + 空数组合法（返回 []）。
    """
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise _bad_element(index, f"元素不是对象（{type(item).__name__}）")
        missing = [key for key in _UNIFIED_REQUIRED if key not in item]
        if missing:
            raise _bad_element(index, f"缺少键: {missing}")
        tag_id = item["tag_id"]
        # LLM 常把数字型 tag_id（如 571）返回为 int 而非 str，自动转换
        if isinstance(tag_id, bool) or not isinstance(tag_id, (str, int)):
            raise _bad_element(index, f"tag_id 不是字符串或整数（{type(tag_id).__name__}）")
        if isinstance(tag_id, int):
            tag_id = str(tag_id)
            item["tag_id"] = tag_id
        if not tag_id.strip():
            raise _bad_element(index, "tag_id 不是非空字符串")
        score = item["score"]
        if isinstance(score, bool) or not isinstance(score, int):
            raise _bad_element(index, "score 不是整数")
        if not 1 <= score <= 5:
            score = min(5, max(1, score))
            item["score"] = score
        reason = item["reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise _bad_element(index, "reason 不是非空字符串")
        if tag_id in seen:
            raise _bad_element(
                index, f"tag_id 重复: {tag_id!r}（每个候选恰好一个元素，"
                "不适用给低分，不得跳过）")
        seen.add(tag_id)
    missing_ids = sorted(set(candidate_ids) - seen)
    if missing_ids:
        raise LLMParseError(
            f"打分输出未覆盖候选清单——缺失 tag_id: {missing_ids}（对每个"
            " tag_id 都给出评分，不适用给低分，不得跳过）")
    unknown_ids = sorted(seen - set(candidate_ids))
    if unknown_ids:
        raise LLMParseError(
            f"打分输出含候选清单外的 tag_id: {unknown_ids}")
    return items


def parse_unified_output(content: str,
                         candidate_ids: list[str]) -> list[dict]:
    """平契约解析：键控顶层 + 元素三键平铺 + 全量打分完整性校验。

    scorer 拆分（
    2026-12-15 拍板 §0-1）后 relevance 与各证据腿 scorer 共用的输出
    契约：顶层复用 _parse_keyed_tags（剥围栏 + 拒重复键 + 恰含 "tags"
    键——历史契约同一把尺子），元素 {tag_id, score, reason} 平铺无嵌套。
    每个候选 tag_id 恰好产出一个元素（见 _validate_unified_items）；
    candidate_ids 为空且输出空数组合法。scene 引用 best-effort（拍板
    方案 3，见 _validate_unified_items docstring）——模板文案仍请求
    score>=3 引用 scene_id（Task 7 Evidence 提取据此同源取证据），
    缺引用不再拒绝。
    """
    return _validate_unified_items(_parse_keyed_tags(content),
                                   candidate_ids)


def _fold_name(value: str) -> str:
    """名称/别名的检索键：去首尾空白、连续空白折叠为单个空格、casefold。"""
    return " ".join(value.split()).casefold()


def build_name_index(
    tags: Iterable[tuple[str, str, Sequence[str]]],
) -> dict[str, str]:
    """标签名/别名 → tag_id 的回填索引（直选对照臂）。

    tags 每项为 (tag_id, 标签名, 别名序列)。键取 _fold_name 归一后的名称
    或别名（模型写进 tag_id 的值按同一规则归一后比对——忽略首尾空白与
    大小写，spec「输出契约与解析」）。一个键对应多个 tag_id（两个标签
    同名或同别名）时不收录：歧义的回填等于替模型做选择，按违规处理；
    同一标签的名称与别名归一后同键不算歧义。归一后为空串的名称/别名
    不收录（空键没有检索意义）。
    """
    owners: dict[str, set[str]] = {}
    for tag_id, name, aliases in tags:
        for key in {_fold_name(value) for value in (name, *aliases)} - {""}:
            owners.setdefault(key, set()).add(tag_id)
    return {key: next(iter(ids)) for key, ids in owners.items()
            if len(ids) == 1}


def parse_direct_output(content: str,
                        candidate_ids: Sequence[str],
                        k: int,
                        name_index: Mapping[str, str] | None = None,
                        min_count: int | None = None,
                        ) -> list[dict]:
    """直选输出解析：恰好 K 个 {tag_id, reason} 元素，保持模型输出顺序。

    `min_count`（闭环策略化 T5）：给出时数量契约放宽为区间
    [min_count, k]（LLM 重排的区间话术输出——"最多 {k} 个、至少
    {min_n} 个"），缺省 None 恒为精确 K（直选原契约，行为零变化）。

    对照臂契约（spec「输出契约与解析」）：顶层复用 _parse_keyed_tags
    （剥围栏、拒重复键、恰含 tags 键）。与评分腿平契约的分野是不打分、
    只选 K 个，校验的是「选得对」而不是「打得全」：
    - 元素数量等于 K；
    - tag_id（str|int→str）在候选里；不在时按名称索引回填——标签名或
      别名与该值一致且只对应一个标签才算成功（见 build_name_index）。
      试打实锤模型会把标签名（如 19th century）写进 tag_id 字段（7 次
      调用里 2 次），通用重试提示连败两次，回填即为此而设；
    - tag_id 不重复；
    - reason 是非空字符串。

    与评分腿「首个坏元素即抛」不同，这里收集全部违规后一次抛出
    LLMParseError（多条以「；」连接，元素位置从 1 起）：重试提示要把
    违规点一并列给模型，逐条抛会把 3 次尝试额度耗在同一种违规上。
    元素形态偏离（非对象、缺 tag_id 键、tag_id/reason 类型错）同样是
    LLMParseError——上层只按 LLMParseError 走重试。

    返回新建的 {"tag_id", "reason"} 两键元素（tag_id 为回填后的值，
    reason 为模型原文），保持模型输出顺序；模型多写的键不透出。回填
    成功的元素数大于 0 时记一条信息日志（观察模型写错 ID 的频率）。
    """
    items = _parse_keyed_tags(content)
    violations: list[str] = []
    if len(items) != k and not (
            min_count is not None and min_count <= len(items) < k):
        # 区间契约（闭环策略化 T5：重排输出 ∈ [min_count, k] 合法）；
        # 缺省 None = 精确计数（直选原契约，行为零变化）
        violations.append(
            f"元素数量为 {len(items)}，应为 {k}" if min_count is None
            else f"元素数量为 {len(items)}，应为 {min_count} 至 {k}")
    candidates = set(candidate_ids)
    seen: set[str] = set()
    backfilled = 0
    parsed: list[dict] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            violations.append(
                f"第 {index} 个元素非法：不是对象（{type(item).__name__}）")
            continue
        tag_id = item.get("tag_id")
        if isinstance(tag_id, bool) or not isinstance(tag_id, (str, int)):
            # bool 是 int 子类，str(True) 得不到任何候选，先排除
            detail = ("缺少 tag_id 键" if "tag_id" not in item else
                      f"tag_id 不是字符串或整数（{type(tag_id).__name__}）")
            violations.append(f"第 {index} 个元素非法：{detail}")
            tag_id = None
        else:
            # 去首尾空白：模型偶尔输出带空白的 id（" 10 "）——与名称回填
            # 路径（_fold_name 忽略空白）同一宽容口径，不为此烧重试额度
            tag_id = str(tag_id).strip()
            if tag_id not in candidates:
                mapped = (name_index or {}).get(_fold_name(tag_id))
                if mapped in candidates:
                    tag_id = mapped
                    backfilled += 1
                else:
                    violations.append(
                        f"第 {index} 个元素的 tag_id '{tag_id}' 不在标签库")
            if tag_id in seen:
                violations.append(f"tag_id 重复: '{tag_id}'")
            seen.add(tag_id)
        reason = item.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            empty = reason is None or isinstance(reason, str)
            violations.append(
                f"第 {index} 个元素的 reason 为空" if empty else
                f"第 {index} 个元素非法："
                f"reason 不是字符串（{type(reason).__name__}）")
            reason = None
        # 两个字段形态合规才进产出；成员/重复违规由下方统一抛出兜住
        if tag_id is not None and reason is not None:
            parsed.append({"tag_id": tag_id, "reason": reason})
    if backfilled:
        # 置于 violations 抛出之前：失败的尝试同样可能回填了部分元素，
        # 只在整体成功时记会把「模型写错 ID 的频率」少算
        logger.info("直选输出按标签名/别名回填 tag_id：%d 个元素", backfilled)
    if violations:
        raise LLMParseError("；".join(violations))
    return parsed
