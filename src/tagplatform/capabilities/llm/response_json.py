"""开放模型响应的外层 JSON，允许附带围栏或说明文字。"""

import json
import re


def payload(raw: str):
    # 仅识别对象或对象列表的开头，跳过正文中的 [1] 等引用。
    # 首个容器不完整时直接报错，不能再向内搜索嵌套的完整子对象。
    start = re.search(r"\{|\[\s*(?=[{\]])", raw or "")
    if start is None:
        raise ValueError("响应缺少完整 JSON 对象")
    value, end = json.JSONDecoder().raw_decode(raw, start.start())
    if re.search(r"[{}\[\]]", raw[end:]):
        raise ValueError("响应包含多余的 JSON 结构")
    return value
