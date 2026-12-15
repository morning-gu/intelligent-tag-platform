"""LLM 输出解析：模式 A（封闭提取）的 JSON 契约校验（Task 5）。

client 层只管传输不做解析（client.py 的分工承诺），本模块把 LLM 文本
解析为受校验的元素列表：
- parse_closed_output（模式 A）：顶层必须恰为 {"tags": [...]}（v3 起键控
  契约，2026-12-12）——"tags" 为选中标签数组、可为空（本批均不适用）；
  v4 起元素形状为 {tag_id, applicability:{score,reason}, strengths:{content,
  scene,frame}}——strengths 三模态节各含 1–5 分的 score 与场景键控的
  evidences map（scene_id → 证据文字，2026-12 多模态融合评分）。
- parse_unified_output（scorer 拆分新臂，Phase 1+2，2026-12-15）：平契约
  {"tags": [{tag_id, score, reason}]}，relevance 与各证据腿 scorer 共用
  （docs/2026-12-14-closed-scorer-refactor-design.md §4；2026-12-15 拍板
  §0-1 全量打分）。与 v4 的分野：score 越界钳位而非拒绝；输出 tag_id 集
  必须恰等于输入候选清单（缺失/未知/元素级重复均拒）。v4 臂退役前两把
  尺子并存，互不触碰。

v3→v4 缘由（2026-12-13 实锤，run-20261212-100914-a02b +
run-20261213-010217-68c6：52/300 批次失败）——spec
docs/superpowers/specs/2026-12-13-closed-v4-contract-design.md：
- v3 四层深 + "evidence" 一词三层三义（tag.evidence 对象 /
  modality.evidences 数组 / entry.evidence 字符串）+ 三模态节三份同构
  子结构平行复写——元素边界滑倒（33/52）与嵌套重复键（2/52）的结构
  性根因。v4 拍平为 strengths + evidences 场景 map，键名去撞（evidence
  只剩 producer 挂载层的 Evidence 概念）。
- 三处长期补丁随结构删除（spec D5）：元素级 evidences 别名兜底、节级
  单数 evidence 别名兜底、证据条目裸字符串降级——map 结构下三者形态
  不存在，旧形态输出按缺键响亮拒绝走 v7 重试。
- applicability 收紧为对象：score（1–5）+ reason（必填非空，spec D2），
  供 Cver 核验材料贯通。
- v3.1 重复键钩子原样保留（spec D6，2026-12-13）：任意层对象内重复键
  拒绝——v4 下 evidences map 的 scene 键重复天然落网。

v3 键控收紧的缘由（2026-12-11 评测实锤，run-20261211-120540-0ce3）：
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

任何结构偏离抛 LLMParseError，消息含首个坏元素位置（0 起下标）；解析
重试的编排归任务 8 执行器，本模块不做重试。
分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

import json
import re

# 模型随机加的 markdown 代码围栏：```json\n...\n``` 或裸 ```（2026-11-20
# 生产实测：Qwen3.8-27B temperature=0.7 下同 payload 一次裸 JSON、一次带
# 围栏，裸 json.loads 在首字符反引号上抛 "char 0"）。非贪婪 + $ 锚定保证
# 只剥首尾整圈围栏，JSON 字符串内部出现的 ``` 不受影响。
_FENCE_RE = re.compile(r"^```[\w-]*[ \t]*\n?(.*?)\n?[ \t]*```[ \t]*$", re.S)


class LLMParseError(Exception):
    """LLM 输出结构不符合契约（非 JSON / 非数组 / 缺键 / 分值越界）。"""


# 模式 A 输出契约（v4，2026-12-13）：顶层元素三键——tag_id、
# applicability（{score, reason} 对象）与 strengths（content/scene/frame
# 三模态节，每节 {score, evidences 场景 map}）。多出的键容忍（v3 同口径）。
_CLOSED_REQUIRED = ("tag_id", "applicability", "strengths")
# 三个模态节的固定顺序（与 settings.closed_evi_weights 权重顺序一致）
_CLOSED_MODALITIES = ("content", "scene", "frame")
# 两栏契约（消融无帧档，2027-01）：content/scene 两节，frame 节既不
# 要求也不拒绝（模型惯性输出 frame 节时容忍多余节，不因档位差异
# 白白触发一次重试）。
_CLOSED_MODALITIES_NO_FRAME = ("content", "scene")

# 平契约（scorer 拆分，2026-12-15）：元素三键平铺，无嵌套模态节。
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


def _check_five_point_score(item: dict, key: str, index: int,
                            label: str = "") -> None:
    """key 须为 1–5 整数（bool 是 int 子类，显式排除）。

    label 为错误消息里的路径前缀（如 "applicability." /
    "strengths.scene."）——四个打分位置共用本函数，消息需自带定位。
    """
    value = item[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad_element(index, f"{label}{key} 不是整数")
    if not 1 <= value <= 5:
        raise _bad_element(index, f"{label}{key} 越界 [1,5]: {value}")


def _validate_closed_items(data: list,
                          modalities: tuple[str, ...] = _CLOSED_MODALITIES,
                          ) -> list[dict]:
    """逐元素校验 v4 契约：{tag_id, applicability, strengths} 三键齐全。

    顶层元素：tag_id（str|int→str，非空）、applicability 对象（score
    1–5 整数 + reason 非空字符串，spec D2）、strengths 对象（content/
    scene/frame 三模态节，每节 score 1–5 + evidences 场景 map：键为
    非空字符串、值为非空字符串；空 map 合法 = 该模态无条目，spec D3）。
    三处 v3 宽容兜底（元素级 evidences 别名、节级单数 evidence 别名、
    裸字符串条目降级）随结构删除（spec D5）——旧形态按缺键响亮拒绝，
    交给 v7 重试；多出的键容忍（v3 同口径）。

    modalities（消融档位联动，2027-01 远端合入）：默认三节=现行为
    （全量档）；两栏档传 ("content","scene")——strengths 缺 frame 节
    不再报错，额外出现的 frame 节按「容忍多余节」处理（多余节不校验、
    生产器展平与打分按档位过滤，不进证据汇总与 Sevi）。
    """
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise _bad_element(index, f"元素不是对象（{type(item).__name__}）")
        missing = [key for key in _CLOSED_REQUIRED if key not in item]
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
        applicability = item["applicability"]
        if not isinstance(applicability, dict):
            raise _bad_element(index, "applicability 不是对象")
        if "score" not in applicability:
            raise _bad_element(index, "applicability 缺少键: ['score']")
        _check_five_point_score(applicability, "score", index,
                                label="applicability.")
        if "reason" not in applicability:
            raise _bad_element(index, "applicability 缺少键: ['reason']")
        reason = applicability["reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise _bad_element(index, "applicability.reason 不是非空字符串")
        strengths = item["strengths"]
        if not isinstance(strengths, dict):
            raise _bad_element(index, "strengths 不是对象")
        for modality in modalities:
            if modality not in strengths:
                raise _bad_element(index, f"strengths 缺少模态节: {modality}")
            section = strengths[modality]
            if not isinstance(section, dict):
                raise _bad_element(
                    index, f"strengths.{modality} 不是对象"
                    f"（{type(section).__name__}）")
            _check_five_point_score(section, "score", index,
                                    label=f"strengths.{modality}.")
            if "evidences" not in section:
                raise _bad_element(
                    index, f"strengths.{modality} 缺少键: ['evidences']")
            evidences = section["evidences"]
            if not isinstance(evidences, dict):
                raise _bad_element(
                    index, f"strengths.{modality}.evidences 不是对象")
            for scene_id, text in evidences.items():
                if not isinstance(scene_id, str) or not scene_id.strip():
                    raise _bad_element(
                        index,
                        f"strengths.{modality}.evidences 键 {scene_id!r}"
                        " 不是非空字符串")
                if not isinstance(text, str) or not text.strip():
                    raise _bad_element(
                        index,
                        f"strengths.{modality}.evidences 键 {scene_id!r} 的值"
                        "不是非空字符串")
    return data


def parse_closed_output(content: str,
                       modalities: tuple[str, ...] = _CLOSED_MODALITIES,
                       ) -> list[dict]:
    """模式 A 解析：键控契约（恰含 "tags" 键）+ 元素级 v4 契约校验。

    modalities（消融档位联动，2027-01 远端合入）：默认三节=现行为；
    两栏档（"frame" not in spec.input_modalities）由生产器传
    _CLOSED_MODALITIES_NO_FRAME——strengths 缺 frame 节合法、多余
    frame 节容忍。
    """
    return _validate_closed_items(_parse_keyed_tags(content),
                                  modalities=modalities)


def _validate_unified_items(items: list, candidate_ids: list[str],
                            require_scene_ref: bool = False) -> list[dict]:
    """逐元素校验平契约：{tag_id, score, reason} 三键齐全 + 全量覆盖。

    元素：tag_id（str|int→str，非空——v4 同款转换就地写回）、score
    （bool 排除、必须 int；越界**钳位**到 [1,5] 而非拒绝——拍板 1 全量
    打分契约下，为一次越界分值丢掉整批判定再走重试不划算，与 v4
    _check_five_point_score 的严格口径有意分野）、reason（非空 str）。
    require_scene_ref 时 score>=3 的 reason 须匹配 _SCENE_REF_RE
    （设计 §4.2 第 5 步，内容级/角色级证据腿的前置）。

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
        if (require_scene_ref and score >= 3
                and not _SCENE_REF_RE.search(reason)):
            raise _bad_element(
                index, f"reason 未引用场景（score>=3 须含 scene_id，如"
                f" scene_001）: {reason!r}")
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


def parse_unified_output(content: str, candidate_ids: list[str],
                         *, require_scene_ref: bool = False) -> list[dict]:
    """平契约解析：键控顶层 + 元素三键平铺 + 全量打分完整性校验。

    scorer 拆分（docs/2026-12-14-closed-scorer-refactor-design.md §4；
    2026-12-15 拍板 §0-1）后 relevance 与各证据腿 scorer 共用的输出
    契约：顶层复用 _parse_keyed_tags（剥围栏 + 拒重复键 + 恰含 "tags"
    键——与 v4 同一把尺子），元素 {tag_id, score, reason} 平铺无嵌套。
    每个候选 tag_id 恰好产出一个元素（见 _validate_unified_items）；
    candidate_ids 为空且输出空数组合法。require_scene_ref=True 用于
    内容级/角色级（设计 §4.2 第 5 步）：score>=3 的 reason 须引用
    scene_id，Task 7 Evidence 提取（拍板 §0-7）据此同源取证据。
    """
    return _validate_unified_items(_parse_keyed_tags(content),
                                   candidate_ids,
                                   require_scene_ref=require_scene_ref)
