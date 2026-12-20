"""闭环评测「整库直选」对照分支测试（设计稿
docs/superpowers/specs/2026-12-20-closed-direct-select-design.md）。

Task 1 追加（输出解析 + 提示词常量 + MockLLM 分支）：
- parse_direct_output：保持模型输出顺序；数量不等于 K、tag_id 不在标签库
  （回填后）、tag_id 重复、reason 为空——全部违规收集后一次抛出，消息
  带元素位置（1 起）；顶层复用键控契约（恰含 tags 键、拒重复键、剥围栏）；
- 名称回填：模型把标签名/别名写进 tag_id 时按 build_name_index 回填
  （试打 7 次调用里出现 2 次），一个键对应多个标签时不回填；
- DIRECT_* 常量：文案含 {k} 占位符，JSON 示例花括号经同一次 format
  反转义；
- MockLLM 直选分支：识别直选提示词，从标签块按哈希升序选 K 个，理由带
  正文里存在的 scene_id；手抄节头的漂移锁（沿 _SCORER_MODALITY_LEGS 先例）。
"""

import json
import logging

import pytest

from tagplatform.capabilities.llm.mock import MockLLMClient
from tagplatform.capabilities.prompts.templates import (
    DIRECT_CONTENT_HEADER, DIRECT_FORMAT, DIRECT_GOAL, DIRECT_PROMPT_VERSION,
    DIRECT_RETRY_TAIL, DIRECT_STAND, DIRECT_STAND_HEADER)
from tagplatform.services.generation.closed.parse import (
    LLMParseError, build_name_index, parse_direct_output)

IDS = [str(i) for i in range(1, 13)]


def _body(ids, reason="依据"):
    """直选输出的合规体：每个 id 一个元素，reason 同文。"""
    return json.dumps(
        {"tags": [{"tag_id": i, "reason": reason} for i in ids]},
        ensure_ascii=False)


def test_parse_direct_output_keeps_model_order():
    out = parse_direct_output(_body(["3", "1", "2"]), IDS, 3)
    assert [item["tag_id"] for item in out] == ["3", "1", "2"]
    assert out[0]["reason"] == "依据"


def test_parse_direct_output_rejects_wrong_count():
    with pytest.raises(LLMParseError, match="元素数量为 2，应为 3"):
        parse_direct_output(_body(["1", "2"]), IDS, 3)


def test_parse_direct_output_reports_every_violation():
    body = json.dumps({"tags": [
        {"tag_id": "1", "reason": "a"}, {"tag_id": "1", "reason": "b"},
        {"tag_id": "zz", "reason": " "}]})
    with pytest.raises(LLMParseError) as exc:
        parse_direct_output(body, IDS, 3)
    message = str(exc.value)
    assert "tag_id 重复: '1'" in message
    assert "第 3 个元素的 tag_id 'zz' 不在标签库" in message
    assert "第 3 个元素的 reason 为空" in message


def test_parse_direct_output_backfills_name_and_alias():  # Review Focus 1
    index = build_name_index([
        ("10", "19th century", ("十九世纪",)), ("11", "Crime", ()),
        ("12", "crime fiction", ())])
    out = parse_direct_output(
        _body(["19th century", "crime", "1"]), ["1", "10", "11", "12"], 3, index)
    assert [item["tag_id"] for item in out] == ["10", "11", "1"]


def test_parse_direct_output_ambiguous_name_not_backfilled():  # Review Focus 2
    index = build_name_index([("1", "dup", ()), ("2", "dup", ())])
    with pytest.raises(LLMParseError, match="'dup' 不在标签库"):
        parse_direct_output(_body(["dup", "3", "4"]), ["1", "2", "3", "4"], 3,
                            index)


def test_parse_direct_output_accepts_int_ids_and_fence():
    raw = json.dumps({"tags": [{"tag_id": 1, "reason": "r"},
                               {"tag_id": 2, "reason": "r"},
                               {"tag_id": 3, "reason": "r"}]})
    out = parse_direct_output(f"```json\n{raw}\n```", IDS, 3)
    assert [item["tag_id"] for item in out] == ["1", "2", "3"]


def test_parse_direct_output_rejects_extra_top_level_key():
    with pytest.raises(LLMParseError):
        parse_direct_output('{"tags": [], "thought": "x"}', IDS, 3)


def test_direct_format_unescapes_braces_and_k():
    text = DIRECT_FORMAT.format(k=10)
    assert ('{"tags": [{"tag_id": "529", "reason": "一句话说明依据"}, ...]}'
            in text)
    assert "恰好包含 10 个元素" in text and "{k}" not in text
    assert DIRECT_PROMPT_VERSION == "direct-1"


def _direct_prompt(tags_block, material, k):
    """按设计稿的节序手拼直选提示词（Task 2 的组装器尚未存在）。"""
    return "\n\n".join([
        "# 目标\n" + DIRECT_GOAL.format(k=k),
        DIRECT_STAND_HEADER + "\n" + DIRECT_STAND.format(k=k),
        "# 标签列表\n" + tags_block,
        DIRECT_CONTENT_HEADER + "\n" + material,
        "# 输出要求\n" + DIRECT_FORMAT.format(k=k)])


_MATERIAL = ("- scene_001 [120000-180000] 两名人物在仓库中争执\n"
             "  台词：角色A（愤怒）：你为什么要背叛我？\n"
             "- scene_002 [200000-260000] 角色A独自在雨夜街头徘徊\n")
_BLOCK = ("- tag_id：101 标签名称：happy\n  标签描述：快乐\n"
          "- tag_id：102 标签名称：sad\n  标签描述：悲伤\n"
          "- tag_id：103 标签名称：tense\n  标签描述：紧张\n")


def test_mock_direct_output_picks_k_and_cites_scene():
    text = _direct_prompt(_BLOCK, _MATERIAL, 2)
    out = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    items = json.loads(out.content)["tags"]
    assert len(items) == 2 and {i["tag_id"] for i in items} <= {"101", "102", "103"}
    assert all("scene_00" in i["reason"] for i in items)
    assert parse_direct_output(out.content, ["101", "102", "103"], 2) == items


def test_mock_direct_output_deterministic():
    text = _direct_prompt(_BLOCK, _MATERIAL, 2)
    first = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    again = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    assert first.content == again.content


def test_mock_direct_headers_match_templates():
    """手抄节头的漂移锁（沿 _SCORER_MODALITY_LEGS 先例）。"""
    from tagplatform.capabilities.llm import mock
    assert mock._DIRECT_STAND_HEADER == DIRECT_STAND_HEADER
    assert mock._DIRECT_CONTENT_HEADER == DIRECT_CONTENT_HEADER


# ---- 以下为简报用例之外的补充（设计稿「验证」清单与简报步骤里点到、
# 上面用例未覆盖的行为） ----

def test_parse_direct_output_rejects_duplicate_key():
    with pytest.raises(LLMParseError, match="重复键"):
        parse_direct_output(
            '{"tags": [], "tags": []}', IDS, 0)


def test_parse_direct_output_reports_malformed_elements():
    """元素形态偏离（非对象/缺键/类型错）同样是 LLMParseError，不是
    AttributeError/TypeError——上层按 LLMParseError 走重试。"""
    body = json.dumps({"tags": [
        ["1", "r"], {"reason": "r"}, {"tag_id": None, "reason": "r"},
        {"tag_id": 1, "reason": 5}]})
    with pytest.raises(LLMParseError) as exc:
        parse_direct_output(body, ["1", "2"], 4)
    message = str(exc.value)
    assert "第 1 个元素非法：不是对象（list）" in message
    assert "第 2 个元素非法：缺少 tag_id 键" in message
    assert "第 3 个元素非法：tag_id 不是字符串或整数（NoneType）" in message
    assert "第 4 个元素非法：reason 不是字符串（int）" in message


def test_build_name_index_normalizes_keys():
    """键 = 去首尾空白 + 连续空白折叠 + casefold；空白名称不收录；一个键
    对应多个 tag_id 时不收录（同一标签的名称与别名同键不受影响）。"""
    index = build_name_index([
        ("1", "Film  Noir", (" 黑色\n电影 ", "")),
        ("2", "film noir", ()),
        ("3", "Crime", ("crime", "犯罪"))])
    assert index == {"黑色 电影": "1", "crime": "3", "犯罪": "3"}


def test_parse_direct_output_logs_backfill_count(caplog):
    index = build_name_index([("10", "19th century", ()), ("11", "Crime", ())])
    logger_name = "tagplatform.services.generation.closed.parse"
    with caplog.at_level(logging.INFO, logger=logger_name):
        parse_direct_output(
            _body(["19th century", "crime", "1"]), ["1", "10", "11"], 3, index)
        parse_direct_output(_body(["1", "10", "11"]), ["1", "10", "11"], 3, index)
    records = [r for r in caplog.records
               if r.name == logger_name and r.levelno == logging.INFO]
    assert len(records) == 1 and "2 个" in records[0].getMessage()


def test_direct_retry_tail_formats_k():
    text = DIRECT_RETRY_TAIL.format(k=10)
    assert "tags 恰好包含 10 个元素" in text and "{k}" not in text
    # 尾段以句号起头：拼在上一次的错误消息之后读作「…应为 3。请重新输出：…」
    assert ("元素数量为 2，应为 3" + DIRECT_RETRY_TAIL.format(k=3)
            ).startswith("元素数量为 2，应为 3。请重新输出：")


def test_mock_direct_output_ranks_by_hash():
    """选取规则钉住：按 _hash_unit(f"direct|{run_id}|{tag_id}") 升序取前
    K 个——输出顺序即 mock 的「相关程度从高到低」。"""
    from tagplatform.capabilities.llm.mock import _hash_unit
    text = _direct_prompt(_BLOCK, _MATERIAL, 2)
    out = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    picked = [i["tag_id"] for i in json.loads(out.content)["tags"]]
    expected = sorted(["101", "102", "103"],
                      key=lambda t: _hash_unit(f"direct|r1|{t}"))[:2]
    assert picked == expected


def test_mock_direct_output_without_scene_omits_parenthesis():
    text = _direct_prompt(_BLOCK, "- 人物：角色A\n", 3)
    out = MockLLMClient().complete([{"role": "user", "content": text}], "r1")
    items = json.loads(out.content)["tags"]
    assert len(items) == 3
    assert all(i["reason"] == f"mock 直选理由：{i['tag_id']}" for i in items)
    assert parse_direct_output(out.content, ["101", "102", "103"], 3) == items
