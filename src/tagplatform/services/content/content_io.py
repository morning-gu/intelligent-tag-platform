"""内容 JSON 的读取与形态判别（跨域共享的领域工具）。

数据层重构 Task 8：DB 资产登记链（media_asset.content_json 的模板形态
存取，content_import/content_template）随内容管理切数据集浏览下线；
本模块保留的职责是**读**——`load_content()` 判别两种历史形态后返回
平台内部 `ContentJSON`（数据集 content.json 的读取入口
`dataset.load_dataset_content` 走这里；平台内部形态的旧数据同样可读，
不需要迁移）。

判别规则（两种形态的互斥特征）：
- 上游模板：`content.description` + `scenes[].start_ms`
- 平台内部：`content.summary` + `scenes[].time_range`
"""

from __future__ import annotations

import json

from tagplatform.capabilities.adapters.vision import to_content_json
from tagplatform.schemas.content import ContentJSON, parse_content
from tagplatform.schemas.upstream import parse_upstream


def is_upstream_shape(data: dict) -> bool:
    """判断一份内容 JSON 是否是上游模板形态（而不是平台内部形态）。"""
    content = data.get("content")
    if not isinstance(content, dict):
        return False
    if "description" in content and "summary" not in content:
        scenes = content.get("scenes") or []
        if not scenes:
            return True
        first = scenes[0] if isinstance(scenes[0], dict) else {}
        return "start_ms" in first and "time_range" not in first
    return False


def load_content(raw_json: str) -> ContentJSON:
    """库里存的 JSON 文本 → 平台内部 ContentJSON（两种形态都认）。"""
    data = json.loads(raw_json)
    if is_upstream_shape(data):
        return to_content_json(parse_upstream(data))
    return parse_content(data)


def dump_for_storage(data: dict) -> str:
    """把**原始**内容 JSON 序列化后入库（不做字段改名/裁剪）。"""
    return json.dumps(data, ensure_ascii=False)
