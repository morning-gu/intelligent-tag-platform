"""LLM 输出解析：模式 A（封闭提取）的 JSON 契约校验（Task 5）。

client 层只管传输不做解析（client.py 的分工承诺），本模块把 LLM 文本
解析为受校验的元素列表：
- parse_closed_output（模式 A）：顶层必须恰为 {"tags": [...]}（v3 键控
  契约，2026-12-12）——"tags" 为选中标签数组、可为空（本批均不适用）；
  元素须含 tag_id、1–5 分的 applicability，以及嵌套 evidence 对象——
  content/scene/frame 三个模态节各含 1–5 分的 evidence_strength 与
  [{scene_id, evidence}] 的 evidences 数组（2026-12 多模态融合评分）。

v3 键控收紧的缘由（2026-12-11 评测实锤，run-20261211-120540-0ce3）：
客户端 response_format=json_object 强制对象输出，与旧模板「只输出 JSON
数组」矛盾——980 个历史成功批次裸数组 0 次、单键包装 777 次（键名漂移
五种：tags 543/selected_tags 220/results 10/result 3/selected 1）、
单判定直返 79 次；端点退化时返回裸 {}（123 次）被旧「空 dict 容忍」
静默采信为「未选中任何标签」，吞掉 34% 批次判定。契约改到 json_object
可产出的唯一形态（恰含 tags 键）后，裸 {}、键名漂移、单判定直返全部
落 LLMParseError → v7 重试 → 持续失败任务响亮失败；旧「空 dict 容忍/
单列表值容忍/单元素直返兜底」三补丁分支随之删除。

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


# 模式 A 的新输出契约（2026-12 多模态融合）：顶层四键中的
# evidence_strength/evidences 合并为嵌套 evidence 对象——内含
# content/scene/frame 三个模态节，每节又含 evidence_strength（1–5）与
# evidences（[{scene_id, evidence}]）。
_CLOSED_REQUIRED = ("tag_id", "applicability", "evidence")
# 三个模态节的固定顺序（与 settings.closed_evi_weights 权重顺序一致）
_CLOSED_MODALITIES = ("content", "scene", "frame")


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
    出现 "tag_id"/"applicability"/"evidence" 键。json.loads 默认保留最后
    一个键，产物恰好是合法单标签，契约校验放行 → 静默吞判定（该 run
    50/300 批次、624 个判定只剩 525）。重复键在此响亮拒绝，交给上层
    v7 重试链重调。钩子异常直接透出 json.loads（不是 JSONDecodeError，
    不被本层 except 吞掉）。
    """
    keys = [key for key, _ in pairs]
    duplicated = sorted({key for key in keys if keys.count(key) > 1})
    if duplicated:
        raise LLMParseError(
            f"LLM 输出对象含重复键: {duplicated}——多个标签块被合并进同一"
            "个对象，每个标签须为 tags 数组的独立元素")
    return dict(pairs)


def _parse_keyed_tags(content: str) -> list:
    """json.loads → 顶层必须恰为 {"tags": [...]}（v3 键控契约）。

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


def _check_five_point_score(item: dict, key: str, index: int) -> None:
    """key 须为 1–5 整数（bool 是 int 子类，显式排除）。"""
    value = item[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad_element(index, f"{key} 不是整数")
    if not 1 <= value <= 5:
        raise _bad_element(index, f"{key} 越界 [1,5]: {value}")


def _validate_closed_items(data: list) -> list[dict]:
    """逐元素校验新闭环契约及三模态嵌套证据。

    顶层结构：{tag_id, applicability, evidence:{content,scene,frame}}，
    每个模态节 {evidence_strength: 1–5, evidences: [{scene_id, evidence}]}。
    缺任一模态节视为结构不符（触发上层重试），畸形证据条目降级丢弃
    （单条坏数据不应让整任务失败）。
    """
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise _bad_element(index, f"元素不是对象（{type(item).__name__}）")
        missing = [key for key in _CLOSED_REQUIRED if key not in item]
        if ("evidence" not in item and isinstance(item.get("evidences"), dict)):
            # 别名兜底：旧契约顶层键是复数 evidences（数组），新契约是单数
            # evidence（嵌套对象）。模型若把新嵌套结构挂在旧键名 evidences
            # 下（值为 dict），按别名归一为 evidence；值为列表是彻头彻尾的
            # 旧格式输出，新契约下仍走严格缺键报错触发重试。
            item["evidence"] = item["evidences"]
            missing = [key for key in missing if key != "evidence"]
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
        _check_five_point_score(item, "applicability", index)
        evidence = item["evidence"]
        if not isinstance(evidence, dict):
            raise _bad_element(index, "evidence 不是对象")
        for modality in _CLOSED_MODALITIES:
            if modality not in evidence:
                raise _bad_element(index, f"evidence 缺少模态节: {modality}")
            section = evidence[modality]
            if not isinstance(section, dict):
                raise _bad_element(
                    index, f"evidence.{modality} 不是对象"
                    f"（{type(section).__name__}）")
            _check_five_point_score(section, "evidence_strength", index)
            if "evidences" not in section:
                # 别名兜底（2026-11 生产实锤的键名漂移在嵌套层的对应形态）：
                # 模态节内的证据数组键偶发写成单数 evidence（与内层证据条目
                # 键同名，一字之差）。仅容忍「值为列表」的漂移并归一为
                # evidences；值为字符串等非列表仍按缺键严格拒绝——不给畸形
                # 数据静默降级的开口子。
                alias = section.get("evidence")
                if isinstance(alias, list):
                    section["evidences"] = alias
                else:
                    raise _bad_element(
                        index, f"evidence.{modality} 缺少键: ['evidences']")
            entries = section["evidences"]
            if not isinstance(entries, list):
                raise _bad_element(index, f"evidence.{modality}.evidences 不是列表")
            clean_entries: list[dict] = []
            for entry_index, entry in enumerate(entries):
                # 非对象证据项（模型偶发在数组里插裸 scene_id 字符串——728
                # 批次全量重放实锤的唯一 parse 失败模式）降级为丢弃：单条
                # 畸形不应让整任务失败，与 runner 对未知 scene_id 证据的
                # 忽略语义一致
                if not isinstance(entry, dict):
                    continue
                if "scene_id" not in entry or "evidence" not in entry:
                    raise _bad_element(
                        index,
                        f"evidence.{modality}.evidences[{entry_index}]"
                        " 缺少 scene_id/evidence")
                if not isinstance(entry["scene_id"], str) or \
                        not entry["scene_id"].strip():
                    raise _bad_element(
                        index,
                        f"evidence.{modality}.evidences[{entry_index}].scene_id"
                        " 不是非空字符串")
                if not isinstance(entry["evidence"], str) or \
                        not entry["evidence"].strip():
                    raise _bad_element(
                        index,
                        f"evidence.{modality}.evidences[{entry_index}].evidence"
                        " 不是非空字符串")
                clean_entries.append(entry)
            section["evidences"] = clean_entries
    return data


def parse_closed_output(content: str) -> list[dict]:
    """模式 A 解析：键控契约（恰含 "tags" 键）+ 元素级评分/证据契约校验。"""
    return _validate_closed_items(_parse_keyed_tags(content))
