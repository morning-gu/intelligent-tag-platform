"""closed scorer 拆分（Phase 1+2）测试：平契约解析 parse_unified_output。

覆盖契约（docs/2026-12-14-closed-scorer-refactor-design.md §4，2026-12-15
拍板 §0-1 全量打分）：
- 平契约元素三键 {tag_id, score, reason}：tag_id int 自动转 str、score
  1-5（bool/非整数拒绝、越界钳位）、reason 非空；
- 完整性：输出 tag_id 集恰等于候选清单——缺失/未知/元素级重复均抛
  LLMParseError；空候选 + 空数组合法；
- require_scene_ref：score>=3 的 reason 须匹配 scene_id 正则；
- 围栏剥离与键控顶层（复用 v4 同一把尺子）。
"""

import pytest

from tagplatform.services.generation.closed.parse import (
    LLMParseError, parse_unified_output)

def _ok(content, ids, **kw):
    return parse_unified_output(content, ids, **kw)

def test_happy_path_full_coverage():
    out = _ok('{"tags": [{"tag_id": "529", "score": 4, "reason": "scene_003 冲突"}]}',
              ["529"])
    assert out == [{"tag_id": "529", "score": 4, "reason": "scene_003 冲突"}]

def test_int_tag_id_coerced():
    out = _ok('{"tags": [{"tag_id": 571, "score": 2, "reason": "弱关联"}]}', ["571"])
    assert out[0]["tag_id"] == "571"

def test_score_clamped():
    out = _ok('{"tags": [{"tag_id": "1", "score": 7, "reason": "x"},'
              '{"tag_id": "2", "score": 0, "reason": "x"}]}', ["1", "2"])
    assert [e["score"] for e in out] == [5, 1]

def test_bool_score_rejected():
    with pytest.raises(LLMParseError):
        _ok('{"tags": [{"tag_id": "1", "score": true, "reason": "x"}]}', ["1"])

def test_missing_tag_id_rejected():  # 完整性（拍板 1）
    with pytest.raises(LLMParseError, match="未覆盖|缺失"):
        _ok('{"tags": [{"tag_id": "1", "score": 3, "reason": "x"}]}', ["1", "2"])

def test_unknown_tag_id_rejected():
    with pytest.raises(LLMParseError):
        _ok('{"tags": [{"tag_id": "9", "score": 3, "reason": "x"}]}', ["1"])

def test_duplicate_tag_id_rejected():  # Review Focus 2
    body = '{"tags": [{"tag_id": "1", "score": 3, "reason": "x"},' \
           '{"tag_id": "1", "score": 4, "reason": "y"}]}'
    with pytest.raises(LLMParseError):
        _ok(body, ["1"])

def test_bare_object_rejected():  # Review Focus 1
    with pytest.raises(LLMParseError):
        _ok("{}", ["1"])

def test_empty_candidates_allows_empty_array():
    assert _ok('{"tags": []}', []) == []

def test_scene_ref_required_when_score_ge_3():
    with pytest.raises(LLMParseError, match="scene"):
        _ok('{"tags": [{"tag_id": "1", "score": 3, "reason": "无引用"}]}',
            ["1"], require_scene_ref=True)

def test_scene_ref_not_required_when_score_lt_3():
    out = _ok('{"tags": [{"tag_id": "1", "score": 2, "reason": "弱"}]}',
              ["1"], require_scene_ref=True)
    assert out[0]["score"] == 2

def test_fence_stripped():
    out = _ok('```json\n{"tags": [{"tag_id": "1", "score": 3, "reason": "scene_001"}]}\n```',
              ["1"], require_scene_ref=True)
    assert out[0]["tag_id"] == "1"
