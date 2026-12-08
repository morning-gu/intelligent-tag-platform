"""内容 JSON 形态判别与读取测试（2026-11 立项，Task 8 修剪）。

数据层重构 Task 8：DB 资产存储链（POST /content/import 入库模板形态 +
GET /assets/{id}/content 读回）随媒体/导入链下线，原三个 API 往返用例
删除；保留的纯函数契约：

- `is_upstream_shape`：两种形态与空场景的判定；
- `load_content`：上游模板形态 → 平台内部 ContentJSON（description →
  summary、start_ms/end_ms → time_range、事件参与人情绪回填），平台
  内部形态直接可解析——数据集 content.json 的读入口
  （`dataset.load_dataset_content`）与生成/评测链共用这一份转换。
"""

import json

from tagplatform.services.content.content_io import is_upstream_shape, load_content
from tagplatform.schemas import parse_content

TEMPLATE = {
    "schema_version": "1.0",
    "asset": {"asset_id": "movie_tt1", "asset_type": "movie", "title": "片名",
              "duration_ms": 1000, "video_uri": None, "language": "en"},
    "content": {
        "description": "整片剧情",
        "characters": [{"character_id": "character_001", "name": "张三",
                        "aliases": [], "description": "由 李四 饰演"}],
        "scenes": [{
            "scene_id": "s1", "start_ms": 0, "end_ms": 1000,
            "description": "场景描述", "virtual_time": None, "location": None,
            "character_ids": ["character_001"],
            "events": [{"event_id": "e1", "description": "事件",
                        "participant_ids": [{"character_id": "character_001",
                                             "emotion": [{"name": "愤怒",
                                                          "code": "ANGER"}]}]}],
            "emotion": [{"name": "紧张压迫", "code": "TENSE_OPPRESSIVE"}],
            "dialogues": [{"dialogue_id": "d1", "speaker_id": "character_001",
                           "speaker_name": "张三", "text": "你好",
                           "start_ms": 0, "end_ms": 100}],
            "audio_events": [],
        }],
    },
}


def test_shape_detection():
    assert is_upstream_shape(TEMPLATE) is True
    assert is_upstream_shape({"content": {"summary": "x", "scenes": []}}) is False
    assert is_upstream_shape({"content": {"description": "x", "scenes": []}}) is True
    assert is_upstream_shape({"content": {"description": "x", "scenes": [
        {"start_ms": 0, "end_ms": 1}]}}) is True
    assert is_upstream_shape({}) is False


def test_load_content_round_trip():
    """上游模板形态 → 内部 ContentJSON（description→summary、情绪回填）。"""
    content = load_content(json.dumps(TEMPLATE, ensure_ascii=False))
    assert content.content.summary == "整片剧情"
    assert content.content.scenes[0].scene_id == "s1"
    assert content.content.scenes[0].time_range.start_ms == 0
    assert content.content.scenes[0].time_range.end_ms == 1000
    assert content.content.characters[0].description == "由 李四 饰演"
    # 事件参与人情绪（上游形态挂在 participant 上）回填到场景级人物情绪
    assert content.content.scenes[0].character_emotions[0].emotion == "愤怒"


def test_load_content_internal_shape_direct():
    """平台内部形态直接可解析（历史数据不需迁移）。"""
    internal = parse_content({"schema_version": "1.0",
                              "asset": {"asset_id": "a", "asset_type": "movie",
                                        "title": "t"},
                              "content": {"summary": "s", "scenes": []},
                              "metadata": {"source": "platform",
                                           "recognition_status": "completed"}})
    assert internal.content.summary == "s"
    assert load_content(json.dumps({"schema_version": "1.0",
                                    "asset": {"asset_id": "a",
                                              "asset_type": "movie",
                                              "title": "t"},
                                    "content": {"summary": "s",
                                                "scenes": []},
                                    "metadata": {"source": "platform",
                                                 "recognition_status":
                                                     "completed"}})).content.summary == "s"
