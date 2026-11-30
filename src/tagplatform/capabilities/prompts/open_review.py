"""开放评测整片盲评提示词（与 Judge 共用统一三维评分标准）。

三维评价标准正文由 `capabilities/prompts/_evaluation.py` 统一维护，
Judge（`mtg.py`）与本模块共用同一份标准，消除两环节评价倾向分歧。
改 rubric 措辞应 bump REVIEW_PROMPT_VERSION。

分层红线：本模块纯常量，不得 import fastapi / sqlalchemy /
tagplatform.services。
"""

from tagplatform.capabilities.prompts._evaluation import (
    OPEN_SCORE_EXAMPLE as _OPEN_SCORE_EXAMPLE,
    OPEN_SCORE_FIELDS as _OPEN_SCORE_FIELDS,
    UNIFIED_EVALUATION_CRITERIA as _UNIFIED_EVALUATION_CRITERIA,
)

REVIEW_PROMPT_VERSION = "open-review-v14"

_REVIEW_HEADER = """## 标签质量评估
你是影视标签评估员。对「待评估标签」列表中的每条最终标签独立评分，原样返回每个 id。
输入字段说明：
- level 表示取证层级：film 评全片，scene 评 scene_ids 指定的来源场景；
- target_type 表示标签种类：content（内容级）、scene（场景级）、character（人物级）；
- dir_path 与 dir_description 表示该标签实际挂载的目录路径与定义（供语义准确性评估目录匹配度）。

"""

REVIEW_PROMPT = (
    _REVIEW_HEADER
    + _UNIFIED_EVALUATION_CRITERIA
    + "\n\n## 开放评测输出字段\n"
    + _OPEN_SCORE_FIELDS
    + "- evidence_scene_ids：填写实际支撑相关性结论的完整场景 ID，无引用时返回空数组。"
    "film 的 relevance ≥3 时列出至少两个独立场景。scene 只在该标签的 scene_ids 内取证。\n"
    "只输出一个 JSON 对象，每个目标 id 返回一次。例如：\n"
    '{"reviews":[{"id":"t0",'
    + _OPEN_SCORE_EXAMPLE
    + ',"evidence_scene_ids":["scene_001","scene_002"]}]}'
)

REVIEW_RETRY_HINT = (
    "\n\n上一响应缺少可用评审结果。请在 reviews 中按系统协议返回每个目标 id、"
    "relevance、semantics 和 value_scores 三个方向的评分及各自理由，以及 evidence_scene_ids。"
)
